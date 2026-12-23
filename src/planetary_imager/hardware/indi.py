"""INDI mounts: a small INDI client (the XML protocol over TCP, port 7624) and the Mount API on top of an INDI
telescope driver. The app can start and stop the INDI server itself (``indiserver`` with the chosen driver),
so the user only picks the mount; the server can also be another computer (a Raspberry Pi with Astroberry,
StellarMate...), which works from Windows too.

INDI itself is the user's to install (Linux: one package); ``install_hint()`` tells how for their system.
"""
from __future__ import annotations

import logging
import re
import shutil
import socket
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import quoteattr, escape

from .mount import Mount, MountError, PulseTimer, check_direction, local_sidereal_time

log = logging.getLogger(__name__)

DEFAULT_PORT = 7624
TELESCOPE_INTERFACE = 1  # DRIVER_INFO / DRIVER_INTERFACE bit
#: telescope drivers that come with INDI (shown when the system's driver list cannot be read)
KNOWN_DRIVERS = [
    ("Telescope Simulator", "indi_simulator_telescope"),
    ("EQMod Mount (Sky-Watcher)", "indi_eqmod_telescope"),
    ("SynScan hand controller", "indi_synscan_telescope"),
    ("Sky-Watcher Alt-Az (AZ-GTi, Virtuoso)", "indi_skywatcherAltAzMount"),
    ("Celestron", "indi_celestron_gps"),
    ("iOptron v3", "indi_ioptronv3_telescope"),
    ("ZWO AM5", "indi_lx200am5"),
    ("LX200 OnStep", "indi_lx200_OnStep"),
    ("LX200 GPS / Autostar II", "indi_lx200gps"),
    ("LX200 Autostar", "indi_lx200autostar"),
    ("LX200 Classic", "indi_lx200classic"),
    ("LX200 Basic", "indi_lx200basic"),
    ("LX200 Gemini", "indi_lx200gemini"),
    ("LX200 10micron", "indi_lx200_10micron"),
    ("Astro-Physics GTO", "indi_lx200ap_v2"),
    ("Pegasus NYX-101", "indi_lx200_pegasus_nyx101"),
]


# --------------------------------------------------------------------------- the INDI client
def parse_number(text: str) -> float:
    """INDI numbers: plain, or sexagesimal with ':', ' ' or ';' ("12:30:00" -> 12.5)."""
    t = (text or "").strip()
    try:
        return float(t)
    except ValueError:
        pass
    parts = [p for p in re.split(r"[:; ]+", t) if p]
    if not parts:
        raise MountError(f"bad INDI number {text!r}")
    neg = parts[0].startswith("-")
    try:
        v = sum(abs(float(p)) / 60 ** i for i, p in enumerate(parts))
    except ValueError as e:
        raise MountError(f"bad INDI number {text!r}") from e
    return -v if neg else v


@dataclass
class Blob:
    format: str  # ".fits", ".fits.z" ...
    data: bytes


def _blob_bytes(text: str) -> bytes:
    import base64
    import binascii

    try:
        return base64.b64decode("".join(text.split()))
    except (binascii.Error, ValueError):
        return b""


@dataclass
class Prop:
    device: str
    name: str
    kind: str  # Number | Switch | Text | Light | BLOB
    state: str = "Idle"
    rule: str = ""
    perm: str = ""
    order: list[str] = field(default_factory=list)
    values: dict[str, object] = field(default_factory=dict)
    ranges: dict[str, tuple[float, float, float]] = field(default_factory=dict)  # numbers: (min, max, step)
    seq: int = 0  # how many times the server has sent it (a new image is a new BLOB)
    busy_at: float = 0.0  # when the server last said Busy (time.monotonic), not when we wrote to it
    alert_at: float = 0.0  # and Alert


class IndiClient:
    def __init__(self, host: str = "localhost", port: int = DEFAULT_PORT, timeout: float = 5.0) -> None:
        try:
            self._s = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            raise MountError(f"no INDI server at {host}:{port}: {e}") from e
        self._s.settimeout(None)
        self.host, self.port = host, port
        self.props: dict[tuple[str, str], Prop] = {}
        self.messages: list[tuple[str, str]] = []
        self._cond = threading.Condition()
        self._wlock = threading.Lock()
        self._closed = False
        self._parser = ET.XMLPullParser(events=("start", "end"))
        self._parser.feed(b"<indi>")  # the stream has no root element: give it one
        self._depth = 0
        self._thread = threading.Thread(target=self._read, daemon=True, name="indi-client")
        self._thread.start()
        self.send('<getProperties version="1.7"/>')

    def close(self) -> None:
        self._closed = True
        try:
            self._s.close()
        except OSError:
            pass
        with self._cond:
            self._cond.notify_all()

    @property
    def alive(self) -> bool:
        return not self._closed and self._thread.is_alive()

    def send(self, xml: str) -> None:
        with self._wlock:
            try:
                self._s.sendall(xml.encode("utf-8"))
            except OSError as e:
                raise MountError(f"INDI server connection lost: {e}") from e

    def _read(self) -> None:
        while not self._closed:
            try:
                data = self._s.recv(65536)
            except OSError:
                break
            if not data:
                break
            try:
                self._parser.feed(data)
                for event, el in self._parser.read_events():
                    if event == "start":
                        self._depth += 1
                    else:
                        self._depth -= 1
                        if self._depth == 1:
                            self._handle(el)
                            el.clear()
            except ET.ParseError:
                log.exception("INDI: bad XML from the server")
                break
        self._closed = True
        with self._cond:
            self._cond.notify_all()

    def _handle(self, el: ET.Element) -> None:
        tag = el.tag
        dev, name = el.get("device", ""), el.get("name", "")
        msg = el.get("message")
        with self._cond:
            if msg:
                self.messages.append((dev, msg))
                del self.messages[:-200]
                log.info("INDI %s: %s", dev or "server", msg)
            m = re.fullmatch(r"(def|set)(Number|Switch|Text|Light|BLOB)Vector", tag)
            if m:
                key = (dev, name)
                p = self.props.get(key)
                if m[1] == "def" or p is None:
                    p = Prop(dev, name, m[2], rule=el.get("rule", ""), perm=el.get("perm", ""))
                    self.props[key] = p
                if el.get("state"):
                    p.state = el.get("state")
                    if p.state == "Busy":
                        p.busy_at = time.monotonic()
                    elif p.state == "Alert":
                        p.alert_at = time.monotonic()
                p.seq += 1
                for child in el:
                    ename = child.get("name", "")
                    text = (child.text or "").strip()
                    if ename not in p.order:
                        p.order.append(ename)
                    if p.kind == "Number":
                        try:
                            p.values[ename] = parse_number(text)
                        except MountError:
                            pass
                        if m[1] == "def":
                            try:
                                p.ranges[ename] = tuple(parse_number(child.get(k, "0"))  # type: ignore[assignment]
                                                        for k in ("min", "max", "step"))
                            except MountError:
                                pass
                    elif p.kind == "BLOB":
                        p.values[ename] = Blob(child.get("format", ""), _blob_bytes(text))
                    elif p.kind == "Switch":
                        p.values[ename] = text == "On"
                    else:
                        p.values[ename] = text
            elif tag == "delProperty":
                if name:
                    self.props.pop((dev, name), None)
                else:
                    for k in [k for k in self.props if k[0] == dev]:
                        del self.props[k]
            self._cond.notify_all()

    # -- reading ------------------------------------------------------------------------
    def prop(self, device: str, name: str) -> Prop | None:
        with self._cond:
            return self.props.get((device, name))

    def devices(self) -> list[str]:
        with self._cond:
            return sorted({d for d, _ in self.props})

    def telescopes(self) -> list[str]:
        """The devices that are mounts (their driver says so, or they have coordinates)."""
        out = []
        for d in self.devices():
            info = self.prop(d, "DRIVER_INFO")
            iface = info.values.get("DRIVER_INTERFACE") if info else None
            try:
                is_scope = int(str(iface)) & TELESCOPE_INTERFACE if iface not in (None, "") else False
            except ValueError:
                is_scope = False
            if is_scope or self.prop(d, "EQUATORIAL_EOD_COORD") is not None:
                out.append(d)
        return out

    def wait(self, predicate, timeout: float) -> bool:
        end = time.monotonic() + timeout
        with self._cond:
            while not predicate():
                left = end - time.monotonic()
                if left <= 0 or self._closed:
                    return bool(predicate())
                self._cond.wait(min(left, 0.25))
        return True

    # -- writing ------------------------------------------------------------------------
    def set_switch(self, device: str, name: str, on: list[str], off: list[str] | None = None) -> None:
        """Switch the elements `on` on (and, for a one-of-many switch, the others off)."""
        p = self.prop(device, name)
        if p is None:
            raise MountError(f"{device} has no {name}")
        if off is None:
            off = [e for e in p.order if e not in on] if p.rule == "OneOfMany" else []
        items = "".join(f"<oneSwitch name={quoteattr(e)}>{'On' if e in on else 'Off'}</oneSwitch>"
                        for e in list(on) + [e for e in off if e not in on])
        with self._cond:
            p.state = "Busy"
        self.send(f"<newSwitchVector device={quoteattr(device)} name={quoteattr(name)}>{items}</newSwitchVector>")

    def set_number(self, device: str, name: str, values: dict[str, float]) -> None:
        p = self.prop(device, name)
        if p is None:
            raise MountError(f"{device} has no {name}")
        items = "".join(f"<oneNumber name={quoteattr(k)}>{v:.8g}</oneNumber>" for k, v in values.items())
        with self._cond:
            p.state = "Busy"
        self.send(f"<newNumberVector device={quoteattr(device)} name={quoteattr(name)}>{items}</newNumberVector>")

    def enable_blobs(self, device: str, mode: str = "Also") -> None:
        """Have the server send this device's BLOBs (images) too ("Also"), or not ("Never")."""
        self.send(f"<enableBLOB device={quoteattr(device)}>{mode}</enableBLOB>")

    def set_text(self, device: str, name: str, values: dict[str, str]) -> None:
        p = self.prop(device, name)
        if p is None:
            raise MountError(f"{device} has no {name}")
        items = "".join(f"<oneText name={quoteattr(k)}>{escape(v)}</oneText>" for k, v in values.items())
        self.send(f"<newTextVector device={quoteattr(device)} name={quoteattr(name)}>{items}</newTextVector>")

    def last_message(self, device: str) -> str:
        with self._cond:
            for d, m in reversed(self.messages):
                if d == device:
                    return m
        return ""


# --------------------------------------------------------------------------- the INDI server
def indiserver_path() -> str | None:
    return shutil.which("indiserver")


def installed_drivers() -> list[tuple[str, str]]:
    """(label, driver program) of the INDI mount drivers on this computer, from INDI's driver lists."""
    out: dict[str, str] = {}
    for folder in (Path("/usr/share/indi"), Path("/usr/local/share/indi")):
        for xml in sorted(folder.glob("*.xml")) if folder.is_dir() else []:
            try:
                root = ET.parse(xml).getroot()
            except (ET.ParseError, OSError):
                continue
            for group in root.iter("devGroup"):
                if group.get("group", "").lower() != "telescopes":
                    continue
                for dev in group.iter("device"):
                    drv = dev.find("driver")
                    if drv is not None and (drv.text or "").strip():
                        out.setdefault((drv.text or "").strip(), dev.get("label") or drv.text.strip())
    if not out:
        for label, prog in KNOWN_DRIVERS:
            if shutil.which(prog):
                out[prog] = label
    return sorted(((label, prog) for prog, label in out.items()), key=lambda p: p[0].lower())


class IndiServer:
    """An ``indiserver`` the app started (and stops again) with one driver."""

    def __init__(self, driver: str, port: int = DEFAULT_PORT) -> None:
        exe = indiserver_path()
        if exe is None:
            raise MountError("INDI is not installed (no 'indiserver')")
        if not re.fullmatch(r"[\w.+\-]+", driver or ""):
            raise MountError(f"bad INDI driver name {driver!r}")
        self.port = port
        self._p = subprocess.Popen([exe, "-p", str(port), driver], stdout=subprocess.DEVNULL,  # noqa: S603
                                   stderr=subprocess.PIPE, text=True, errors="replace")
        self._tail: list[str] = []
        threading.Thread(target=self._drain, daemon=True, name="indiserver-log").start()
        end = time.monotonic() + 10.0
        while time.monotonic() < end:
            if self._p.poll() is not None:
                raise MountError(f"indiserver stopped: {' '.join(self._tail[-3:]) or 'no reason given'}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
                return
            except OSError:
                time.sleep(0.2)
        self.stop()
        raise MountError("indiserver does not start")

    def _drain(self) -> None:
        for line in self._p.stderr:
            line = line.rstrip()
            self._tail.append(line)
            del self._tail[:-50]
            log.debug("indiserver: %s", line)

    def stop(self) -> None:
        if self._p.poll() is None:
            self._p.terminate()
            try:
                self._p.wait(5.0)
            except subprocess.TimeoutExpired:
                self._p.kill()


def _os_release() -> dict[str, str]:
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


@dataclass
class InstallHint:
    command: str  # to copy into a terminal ('' when there is none)
    note: str
    pkexec: list[str] | None = None  # a command the app can run itself (the system asks for the password)


def install_hint(os_release: dict[str, str] | None = None, platform: str | None = None) -> InstallHint:
    """How to install INDI on this computer."""
    import sys

    plat = platform or sys.platform
    if not plat.startswith("linux"):
        return InstallHint("", "INDI runs on Linux and macOS. On Windows use ASCOM, or connect to an INDI server "
                               "on another computer (a Raspberry Pi with Astroberry or StellarMate, say).")
    rel = os_release if os_release is not None else _os_release()
    ids = {rel.get("ID", "").lower(), *rel.get("ID_LIKE", "").lower().split()}
    if "ubuntu" in ids:
        return InstallHint("sudo add-apt-repository ppa:mutlaqja/ppa && sudo apt update && sudo apt install indi-full",
                           "INDI's own package source has the newest drivers. Ubuntu's packages also work: "
                           "the button installs them (indi-bin).",
                           ["pkexec", "apt-get", "install", "-y", "indi-bin"] if shutil.which("pkexec") else None)
    if "debian" in ids or "raspbian" in ids:
        return InstallHint("sudo apt install indi-bin", "",
                           ["pkexec", "apt-get", "install", "-y", "indi-bin"] if shutil.which("pkexec") else None)
    if "fedora" in ids or "rhel" in ids:
        return InstallHint("sudo dnf install libindi", "")
    if "arch" in ids or "manjaro" in ids:
        return InstallHint("sudo pacman -S libindi", "")
    if "opensuse" in ids or "suse" in ids:
        return InstallHint("sudo zypper install libindi", "")
    return InstallHint("", "Install INDI with your system's package manager (the package is usually called "
                           "indi-bin or libindi), or see https://indilib.org/get-indi.html")


# --------------------------------------------------------------------------- the mount
GOTO_ANSWER_S = 5.0  # a driver says "Busy" when it starts a GoTo; one that has not by now does not say it


class IndiMount(Mount):
    name = "INDI"

    def __init__(self, host: str = "localhost", port: int = DEFAULT_PORT, device: str = "", driver: str = "",
                 device_port: str = "", guide_rate: float = 0.5) -> None:
        self.host, self.port = host or "localhost", int(port or DEFAULT_PORT)
        self.device = device
        self.driver = driver  # start this driver in our own indiserver (only for a server on this computer)
        self.device_port = device_port  # the serial port / address for the driver's DEVICE_PORT, if given
        self.guide_rate = guide_rate
        self.product = ""
        self._c: IndiClient | None = None
        self._server: IndiServer | None = None
        self._pulses = PulseTimer()
        self._goto_at = 0.0
        self._goto_heard = True  # the driver has answered the last GoTo
        self._was_alert = False

    # -- plumbing -------------------------------------------------------------------
    def _client(self) -> IndiClient:
        if self._c is None or not self._c.alive:
            raise MountError("the INDI server connection is lost")
        return self._c

    def _p(self, name: str) -> Prop | None:
        return self._client().prop(self.device, name)

    def _num(self, name: str, element: str) -> float | None:
        p = self._p(name)
        v = p.values.get(element) if p else None
        return float(v) if isinstance(v, (int, float)) else None

    def _on(self, name: str) -> list[str]:
        p = self._p(name)
        return [k for k, v in p.values.items() if v is True] if p else []

    def _switch(self, name: str, element: str) -> None:
        self._client().set_switch(self.device, name, [element])

    # -- Mount API ----------------------------------------------------------------------
    def connect(self) -> None:
        if self.driver and self.host in ("localhost", "127.0.0.1", "::1"):
            try:
                socket.create_connection((self.host, self.port), timeout=0.3).close()
                log.info("an INDI server already runs on port %d: using it", self.port)
            except OSError:
                self._server = IndiServer(self.driver, self.port)
        try:
            self._c = IndiClient(self.host, self.port)
            c = self._c
            if not c.wait(lambda: (self.device and c.prop(self.device, "CONNECTION")) or
                          (not self.device and c.telescopes()), 15.0):
                raise MountError(f"no mount on the INDI server {self.host}:{self.port}" +
                                 (f" called {self.device!r}" if self.device else ""))
            if not self.device:
                self.device = c.telescopes()[0]
            if self.device_port and c.prop(self.device, "DEVICE_PORT"):
                c.set_text(self.device, "DEVICE_PORT", {"PORT": self.device_port})
            if "CONNECT" not in self._on("CONNECTION"):
                c.set_switch(self.device, "CONNECTION", ["CONNECT"])

            def done() -> bool:
                p = c.prop(self.device, "CONNECTION")
                return p is not None and (p.state == "Alert" or (p.values.get("CONNECT") is True and
                                                                  p.state in ("Ok", "Idle")))

            c.wait(done, 30.0)
            p = c.prop(self.device, "CONNECTION")
            if p is None or p.values.get("CONNECT") is not True or p.state == "Alert":
                why = c.last_message(self.device)
                raise MountError(f"{self.device} did not connect" + (f": {why}" if why else ""))
            c.wait(lambda: c.prop(self.device, "EQUATORIAL_EOD_COORD") is not None, 10.0)
            if self._p("EQUATORIAL_EOD_COORD") is None:
                raise MountError(f"{self.device} has no coordinates: is it a mount?")
            g = self._num("GUIDE_RATE", "GUIDE_RATE_WE")
            if g and 0.0 < g <= 1.0:
                self.guide_rate = g
            info = self._p("DRIVER_INFO")
            drv = str(info.values.get("DRIVER_NAME", "")) if info else ""
            self.product = self.device + (f" (INDI {drv})" if drv and drv != self.device else " (INDI)")
        except Exception:
            self.disconnect()
            raise
        log.info("connected to %s", self.product)

    def disconnect(self) -> None:
        self._pulses.cancel()
        c, self._c = self._c, None
        if c is not None:
            try:
                if self._server is not None and self.device:
                    c.set_switch(self.device, "CONNECTION", ["DISCONNECT"])
                    time.sleep(0.2)
            except MountError:
                pass
            c.close()
        if self._server is not None:
            self._server.stop()
            self._server = None

    def get_radec(self) -> tuple[float, float]:
        ra, dec = self._num("EQUATORIAL_EOD_COORD", "RA"), self._num("EQUATORIAL_EOD_COORD", "DEC")
        if ra is None or dec is None:
            raise MountError("the mount gives no coordinates")
        return ra % 24.0, dec

    def get_latitude(self) -> float | None:
        return self._num("GEOGRAPHIC_COORD", "LAT")

    def get_longitude(self) -> float | None:
        v = self._num("GEOGRAPHIC_COORD", "LONG")  # INDI: 0..360 east
        return None if v is None else (v + 180.0) % 360.0 - 180.0

    def get_sidereal_time(self) -> float | None:
        v = self._num("TIME_LST", "LST")
        if v is not None:
            return v % 24.0
        lon = self.get_longitude()
        return None if lon is None else local_sidereal_time(lon)

    def get_pier_side(self) -> str | None:
        on = self._on("TELESCOPE_PIER_SIDE")
        return "W" if "PIER_WEST" in on else "E" if "PIER_EAST" in on else None

    def get_alignment(self) -> str | None:
        for name in ("TELESCOPE_MOUNT_TYPE", "MOUNT_TYPE"):
            for e in self._on(name):
                if "ALTAZ" in e.upper():
                    return "altaz"
                if "EQ" in e.upper():
                    return "eq"
        return None

    def get_tracking(self) -> bool | None:
        on = self._on("TELESCOPE_TRACK_STATE")
        return True if "TRACK_ON" in on else False if "TRACK_OFF" in on else None

    def set_tracking(self, on: bool) -> None:
        if self._p("TELESCOPE_TRACK_STATE") is None:
            raise MountError("this INDI driver cannot switch tracking on or off")
        self._switch("TELESCOPE_TRACK_STATE", "TRACK_ON" if on else "TRACK_OFF")

    def pulse_guide(self, direction: str, ms: int) -> None:
        d = check_direction(direction)
        ms = int(max(1, ms))
        name = "TELESCOPE_TIMED_GUIDE_NS" if d in "NS" else "TELESCOPE_TIMED_GUIDE_WE"
        if self._p(name) is None:
            raise MountError("this INDI driver cannot pulse-guide")
        vals = {"N": {"TIMED_GUIDE_N": ms, "TIMED_GUIDE_S": 0}, "S": {"TIMED_GUIDE_N": 0, "TIMED_GUIDE_S": ms},
                "W": {"TIMED_GUIDE_W": ms, "TIMED_GUIDE_E": 0}, "E": {"TIMED_GUIDE_W": 0, "TIMED_GUIDE_E": ms}}[d]
        self._client().set_number(self.device, name, vals)
        self._pulses.start("ra" if d in "EW" else "dec", ms, lambda: None)

    def is_pulse_guiding(self) -> bool:
        if self._pulses.active():
            return True
        return any((p := self._p(n)) is not None and p.state == "Busy"
                   for n in ("TELESCOPE_TIMED_GUIDE_NS", "TELESCOPE_TIMED_GUIDE_WE"))

    def goto(self, ra_h: float, dec_deg: float) -> None:
        c = self._client()
        if c.prop(self.device, "ON_COORD_SET") is not None:
            self._switch("ON_COORD_SET", "TRACK")
        p = c.prop(self.device, "EQUATORIAL_EOD_COORD")
        self._was_alert = p is not None and p.state == "Alert"
        self._goto_at, self._goto_heard = time.monotonic(), False
        c.set_number(self.device, "EQUATORIAL_EOD_COORD", {"RA": ra_h % 24.0, "DEC": max(-90.0, min(90.0, dec_deg))})

    def is_slewing(self) -> bool:
        p = self._p("EQUATORIAL_EOD_COORD")
        if p is None:
            return False
        if not self._goto_heard:
            # the driver reports its position all the time: a report that was on its way when the GoTo was sent says "Ok"
            # (or "Alert" from the GoTo before), and that is not the end of this one
            if not (p.busy_at >= self._goto_at or time.monotonic() - self._goto_at > GOTO_ANSWER_S
                    or p.alert_at >= self._goto_at and not self._was_alert):
                return True
            self._goto_heard = True
        # (a refusal is said once: the next position report says "Ok" again)
        if (p.state == "Alert" or p.alert_at >= self._goto_at) and time.monotonic() - self._goto_at < 60:
            self._goto_at = 0.0
            why = self._client().last_message(self.device)
            raise MountError("GoTo failed" + (f": {why}" if why else ""))
        return p.state == "Busy"

    def abort(self) -> None:
        self._pulses.cancel()
        self._goto_heard, self._goto_at = True, 0.0  # (nothing more to wait for)
        if self._p("TELESCOPE_ABORT_MOTION") is not None:
            self._switch("TELESCOPE_ABORT_MOTION", "ABORT")

    def set_tracking_rate(self, rate: str) -> None:
        if self._p("TELESCOPE_TRACK_MODE") is None:
            raise MountError("this INDI driver has no tracking rates")
        self._switch("TELESCOPE_TRACK_MODE", {"sidereal": "TRACK_SIDEREAL", "lunar": "TRACK_LUNAR",
                                              "solar": "TRACK_SOLAR"}[rate])

    def _slew_rate(self, rate: str) -> None:
        p = self._p("TELESCOPE_SLEW_RATE")
        if p is None or not p.order:
            return
        n = len(p.order)  # the drivers name their rates differently: pick by position, slowest first
        i = {"guide": 0, "center": round((n - 1) / 3), "find": round(2 * (n - 1) / 3), "slew": n - 1}[rate]
        self._switch("TELESCOPE_SLEW_RATE", p.order[max(0, min(n - 1, i))])

    def move(self, direction: str, rate: str = "center") -> None:
        d = check_direction(direction)
        self._slew_rate(rate)
        if d in "NS":
            self._client().set_switch(self.device, "TELESCOPE_MOTION_NS",
                                      ["MOTION_NORTH" if d == "N" else "MOTION_SOUTH"])
        else:
            self._client().set_switch(self.device, "TELESCOPE_MOTION_WE",
                                      ["MOTION_WEST" if d == "W" else "MOTION_EAST"])

    def stop(self, direction: str | None = None) -> None:
        names = (["TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE"] if direction is None else
                 ["TELESCOPE_MOTION_WE"] if check_direction(direction) in "EW" else ["TELESCOPE_MOTION_NS"])
        for n in names:
            p = self._p(n)
            if p is not None:
                self._client().set_switch(self.device, n, [], off=list(p.order))
