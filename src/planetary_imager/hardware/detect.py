"""Find my mount: which mounts can be reached from here, and how. Runs only when the user asks (it sends a few
harmless "who are you?" commands to every serial port, the mounts' usual WiFi addresses, Alpaca's discovery and a
local INDI server), all at once in threads, in a few seconds.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .connections import KINDS
from .mount import MountError
from .nexstar import PC_DIRECT, synscan_version
from .transport import SerialTransport, TcpTransport, Transport, UdpTransport

log = logging.getLogger(__name__)

#: the mounts' own WiFi networks: (kind, link, host, port)
NETWORK_TARGETS = [
    ("OnStep", "tcp", "192.168.0.1", 9999),
    ("ZWO AM", "tcp", "192.168.4.1", 4030),
    ("iOptron", "tcp", "10.10.100.254", 8899),
    ("Sky-Watcher", "udp", "192.168.4.1", 11880),
    ("Sky-Watcher", "udp", "127.0.0.1", 11880),  # the SynScan app on this computer
]


@dataclass
class Found:
    kind: str
    params: dict
    label: str  # what to show: the mount and where it is

    def full_params(self) -> dict:
        return {**KINDS[self.kind].defaults, **self.params}


# --------------------------------------------------------------------------- the questions
def _ask(t: Transport, data: bytes, term: bytes, timeout: float) -> bytes:
    t.flush_input()
    t.write(data)
    try:
        return t.read_until(term, timeout)
    except MountError:
        return b""


def ask_celestron(t: Transport) -> tuple[str, str] | None:
    """(kind, product) of a hand controller: a Celestron's, or a Sky-Watcher's (SynScan), which echoes too."""
    t.flush_input()
    t.write(b"Kx")
    try:
        if t.read_exact(2, 0.8) != b"x#":
            return None
        synscan = synscan_version(t)
    except MountError:
        return None
    if synscan is not None:
        return "Sky-Watcher", f"SynScan hand controller ({PC_DIRECT})"
    return "Celestron", "Celestron hand controller"


def ask_skywatcher(t: Transport) -> str | None:
    r = _ask(t, b":e1\r", b"\r", 0.8).strip()
    if not re.fullmatch(rb"=[0-9A-Fa-f]{6}", r):
        return None
    code = int(r[5:7], 16)
    from .synscan import MODELS

    if code >= 0x80:
        return f"Sky-Watcher alt-az mount (code 0x{code:02X}): use ASCOM or INDI"
    return f"Sky-Watcher {MODELS.get(code, f'mount code 0x{code:02X}')}"


def ask_lx200(t: Transport) -> tuple[str, str] | None:
    """(kind, product) of an LX200-family controller."""
    time.sleep(0.15)  # a stray reply to an earlier question ('0' for an unknown command) comes first
    r = _ask(t, b"#:GVP#", b"#", 0.8).decode("ascii", "replace").strip("#").strip()
    if r:
        if "On-Step" in r or "OnStep" in r:
            return "OnStep", r
        if re.match(r"^AM\d", r):
            return "ZWO AM", f"ZWO {r}"
        if r.isprintable():
            return "Meade / LX200", r
    t.flush_input()
    t.write(b"\x06")
    try:
        a = t.read(1, 0.6)
    except MountError:
        a = b""
    if a and a in b"APLGD":
        return "Meade / LX200", "LX200 controller"
    return None


def ask_ioptron(t: Transport) -> str | None:
    t.flush_input()
    t.write(b":MountInfo#")
    try:
        r = t.read_exact(4, 0.8).decode("ascii", "replace")
    except MountError:
        return None
    if not r.isdigit():
        return None
    from .ioptron import MODELS

    return f"iOptron {MODELS.get(r, 'model ' + r)}"


# --------------------------------------------------------------------------- serial ports
def serial_ports() -> list[tuple[str, str]]:
    """(port, description) of the serial ports, without Bluetooth ones (asking those hangs for long)."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    out = []
    for p in list_ports.comports():
        text = f"{p.description or ''} {p.hwid or ''}"
        if "bluetooth" in text.lower() or "BTHENUM" in text.upper():
            continue
        out.append((p.device, p.description or p.device))
    return sorted(out)


def probe_serial(port: str, desc: str = "", opener=SerialTransport) -> Found | None:
    where = f"{port}" + (f" ({desc})" if desc and desc != port else "")
    try:
        t = opener(port, 9600)
    except MountError as e:
        log.info("find mount: %s: %s", port, e)
        return None
    try:
        hc = ask_celestron(t)
        if hc:
            return Found(hc[0], {"link": "serial", "port": port, "baud": 9600}, f"{hc[1]} on {where}")
        sw = ask_skywatcher(t)
        if sw:
            return Found("Sky-Watcher", {"link": "serial", "port": port, "baud": 9600}, f"{sw} on {where}")
        lx = ask_lx200(t)
        if lx:
            return Found(lx[0], {"link": "serial", "port": port, "baud": 9600}, f"{lx[1]} on {where}")
    finally:
        t.close()
    try:
        t = opener(port, 115200)
    except MountError:
        return None
    try:
        io = ask_ioptron(t)
        if io:
            return Found("iOptron", {"link": "serial", "port": port, "baud": 115200}, f"{io} on {where}")
        sw = ask_skywatcher(t)
        if sw:
            return Found("Sky-Watcher", {"link": "serial", "port": port, "baud": 115200}, f"{sw} on {where}")
    finally:
        t.close()
    return None


# --------------------------------------------------------------------------- the network
def probe_network(kind: str, link: str, host: str, port: int) -> Found | None:
    try:
        t = TcpTransport(host, port, timeout=0.8) if link == "tcp" else UdpTransport(host, port)
    except MountError:
        return None
    try:
        if kind == "Sky-Watcher":
            what = ask_skywatcher(t)
        elif kind == "iOptron":
            what = ask_ioptron(t)
        else:  # an LX200-family controller: it says which one it is
            lx = ask_lx200(t)
            what = None
            if lx:
                kind, what = lx
    finally:
        t.close()
    if not what:
        return None
    key = "udp_port" if link == "udp" else "tcp_port"
    return Found(kind, {"link": link, "host": host, key: port}, f"{what} at {host}:{port} (WiFi)")


def probe_alpaca(targets=("255.255.255.255", "127.0.0.1"), port: int | None = None) -> list[Found]:
    from . import alpaca

    out = []
    kw = {"port": port} if port else {}
    for host, http_port in alpaca.discover(timeout=1.5, targets=targets, **kw):
        try:
            devs = alpaca.telescopes(host, http_port)
        except MountError:
            continue
        for d in devs:
            out.append(Found("Alpaca", {"host": host, "port": http_port, "device": d.number},
                             f"{d.name} (Alpaca at {host}:{http_port}, device {d.number})"))
    return out


def probe_indi(host: str = "localhost", port: int = 7624) -> list[Found]:
    from .indi import IndiClient

    try:
        c = IndiClient(host, port, timeout=0.8)
    except MountError:
        return []
    try:
        c.wait(lambda: bool(c.telescopes()), 2.0)
        return [Found("INDI", {"host": host, "port": port, "device": d, "driver": ""},
                      f"{d} (INDI server at {host}:{port})") for d in c.telescopes()]
    finally:
        c.close()


# --------------------------------------------------------------------------- all of it
def find_mounts(progress=None, *, ports: list[tuple[str, str]] | None = None, network=NETWORK_TARGETS,
                alpaca: bool = True, indi_hosts=(("localhost", 7624),)) -> list[Found]:
    """Every mount found, in the order: USB/serial, WiFi, Alpaca, INDI. progress(text) tells what is going on."""
    say = progress or (lambda text: None)
    ports = serial_ports() if ports is None else ports
    say("Looking for mounts: " + ", ".join([p for p, _ in ports] + ["WiFi", "Alpaca", "INDI"]))
    results: dict[str, list[Found]] = {"serial": [], "net": [], "alpaca": [], "indi": []}
    lock = threading.Lock()

    def add(group: str, found) -> None:
        if not found:
            return
        items = found if isinstance(found, list) else [found]
        with lock:
            results[group].extend(items)
        for f in items:
            say(f"Found: {f.label}")

    with ThreadPoolExecutor(max_workers=16, thread_name_prefix="find-mount") as ex:
        futs = [ex.submit(lambda p=p, d=d: add("serial", probe_serial(p, d))) for p, d in ports]
        futs += [ex.submit(lambda n=n: add("net", probe_network(*n))) for n in network]
        if alpaca:
            futs.append(ex.submit(lambda: add("alpaca", probe_alpaca())))
        futs += [ex.submit(lambda h=h: add("indi", probe_indi(*h))) for h in indi_hosts]
        for f in futs:
            try:
                f.result()
            except Exception:  # noqa: BLE001 - one probe failing must not stop the others
                log.exception("find mount")
    found = results["serial"] + results["net"] + results["alpaca"] + results["indi"]
    say(f"{len(found)} mount{'s' if len(found) != 1 else ''} found" if found else "No mount found")
    return found
