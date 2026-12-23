"""The LX200 command family: Meade's protocol, which OnStep, ZWO's AM mounts and many other controllers speak
with their own additions. ``Lx200Mount`` is the common part; the dialects are subclasses:

* ``OnStepMount`` (onstep.py): OnStep / OnStepX.
* ``ZwoAmMount``: ZWO AM3 / AM5 / AM7 (ZWO's mount protocol, as used by INDI's and INDIGO's drivers).
* ``MeadeMount``: Meade LX200 / Autostar and LX200-compatible controllers; only the classic commands, with
  guide pulses made of timed moves at the guide rate (older handsets have no pulse-guide command).
"""
from __future__ import annotations

import logging
import re
import threading

from .mount import Mount, MountError, PulseTimer, check_direction
from .transport import SerialTransport, TcpTransport, Transport

log = logging.getLogger(__name__)
ENCODING = "latin-1"  # every byte is a character: Meade's handsets send more than ASCII (_DEC_RE, the bars of ':D#')


# --------------------------------------------------------------------------- formatting
def format_ra(h: float) -> str:
    h %= 24
    s = int(round(h * 3600)) % 86400
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def format_dec(d: float) -> str:
    sign = "+" if d >= 0 else "-"
    s = int(round(abs(d) * 3600))
    return f"{sign}{s // 3600:02d}*{s // 60 % 60:02d}:{s % 60:02d}"


def format_ra_low(h: float) -> str:
    """Low precision (classic LX200 before :U#): HH:MM.T (tenths of a minute)."""
    t = int(round((h % 24) * 600)) % 14400
    return f"{t // 600:02d}:{t // 10 % 60:02d}.{t % 10}"


def format_dec_low(d: float) -> str:
    """Low precision: sDD*MM."""
    sign = "+" if d >= 0 else "-"
    m = int(round(abs(d) * 60))
    return f"{sign}{m // 60:02d}*{m % 60:02d}"


_RA_RE = re.compile(r"^(\d+):(\d+)(?::(\d+(?:\.\d+)?)|\.(\d))$")
#: also latitude / longitude. The byte 0xDF is Meade's degree sign (it looks like one on the handset's display)
_DEC_RE = re.compile(r"^([+-]?)(\d+)[*:\xdf°](\d+)(?:[:'](\d+(?:\.\d+)?))?$")


def parse_ra(s: str) -> float:
    m = _RA_RE.match(s.strip().rstrip("#"))
    if not m:
        raise MountError(f"bad RA {s!r}")
    h, mi = int(m[1]), int(m[2])
    sec = float(m[3]) if m[3] is not None else int(m[4]) * 6.0
    return h + mi / 60 + sec / 3600


def parse_dec(s: str) -> float:
    m = _DEC_RE.match(s.strip().rstrip("#"))
    if not m:
        raise MountError(f"bad Dec {s!r}")
    d = int(m[2]) + int(m[3]) / 60 + (float(m[4]) if m[4] else 0.0) / 3600
    return -d if m[1] == "-" else d


def is_low_precision_ra(s: str) -> bool:
    return bool(re.match(r"^\d+:\d+\.\d$", s.strip().rstrip("#")))


# --------------------------------------------------------------------------- driver
class Lx200Mount(Mount):
    name = "LX200"
    default_baud = 9600
    default_tcp_port = 9999
    #: guide pulses: ':Mg<d><ms>#' (True) or timed moves at the guide rate (False)
    pulse_command = True
    #: longest pulse the mount takes in one command (longer ones are sent in pieces)
    max_pulse_ms = 9999
    pulse_digits = 4
    rate_cmds = {"guide": ":RG#", "center": ":RC#", "find": ":RM#", "slew": ":RS#"}
    track_cmds = {"sidereal": ":TQ#", "lunar": ":TL#", "solar": ":TS#"}
    #: ':Gm#' tells the pier side
    has_pier_side = True

    def __init__(self, transport_factory, guide_rate: float = 0.5) -> None:
        self._factory = transport_factory
        self._t: Transport | None = None
        self._lock = threading.RLock()
        self.guide_rate = guide_rate
        self._pulses = PulseTimer()
        self.product = ""
        self.high_precision = True

    @classmethod
    def serial(cls, port: str, baud: int | None = None, **kw):
        b = cls.default_baud if baud is None else baud
        return cls(lambda: SerialTransport(port, b), **kw)

    @classmethod
    def tcp(cls, host: str, port: int | None = None, **kw):
        p = cls.default_tcp_port if port is None else port
        return cls(lambda: TcpTransport(host, p), **kw)

    # -- low level ---------------------------------------------------------------
    def command(self, cmd: str, reply: str | None = None, timeout: float = 2.0) -> str:
        """reply: None (no reply), 'hash' (#-terminated), 'char' (single char)."""
        with self._lock:
            if self._t is None:
                raise MountError("not connected")
            self._t.flush_input()
            self._t.write(cmd.encode("ascii"))
            if reply is None:
                return ""
            if reply == "char":
                c = self._t.read(1, timeout)
                if not c:
                    raise MountError(f"the mount does not answer (no reply to {cmd})")
                return c.decode(ENCODING)
            return self._t.read_until(b"#", timeout).decode(ENCODING)[:-1]

    def _rest(self, timeout: float = 0.5) -> str:
        """The rest of a reply up to '#' (after a first character that said 'error'), or '' if none comes."""
        with self._lock:
            try:
                return self._t.read_until(b"#", timeout).decode(ENCODING)[:-1] if self._t else ""
            except MountError:
                return ""

    # -- Mount API -----------------------------------------------------------------
    def connect(self) -> None:
        with self._lock:
            self._t = self._factory()
            try:
                self._identify()
            except Exception:
                self.disconnect()
                raise
            log.info("connected to %s", self.product)

    def _identify(self) -> None:
        self.product = self.command(":GVP#", "hash")

    def disconnect(self) -> None:
        self._pulses.cancel()
        with self._lock:
            if self._t:
                self._t.close()
            self._t = None

    def get_radec(self) -> tuple[float, float]:
        return parse_ra(self.command(":GR#", "hash")), parse_dec(self.command(":GD#", "hash"))

    def get_sidereal_time(self) -> float | None:
        try:
            return parse_ra(self.command(":GS#", "hash"))
        except MountError:
            return None

    def get_latitude(self) -> float | None:
        try:
            return parse_dec(self.command(":Gt#", "hash"))
        except MountError:
            return None

    def get_longitude(self) -> float | None:
        """LX200 counts longitude west-positive (sDDD*MM); returned east-positive."""
        try:
            return -parse_dec(self.command(":Gg#", "hash"))
        except MountError:
            return None

    def get_pier_side(self) -> str | None:
        if not self.has_pier_side:
            return None
        try:
            r = self.command(":Gm#", "hash").strip()
        except MountError:
            return None
        return r if r in ("E", "W") else None

    def pulse_guide(self, direction: str, ms: int) -> None:
        d = check_direction(direction)
        ms = int(max(1, ms))
        axis = "ra" if d in "EW" else "dec"
        if not self.pulse_command:  # a timed move at the guide rate
            self.command(self.rate_cmds["guide"])
            self.command(f":M{d.lower()}#")
            self._pulses.start(axis, ms, lambda: self.command(f":Q{d.lower()}#"))
            return
        pieces = []
        left = ms
        while left > 0:
            pieces.append(min(left, self.max_pulse_ms))
            left -= pieces[-1]
        self._send_pulse(d, pieces[0])
        steps, at = [], 0
        for a, b in zip(pieces, pieces[1:]):  # the next piece when the previous one ends
            at += a
            steps.append((at, lambda b=b: self._send_pulse(d, b)))
        self._pulses.start(axis, ms, lambda: None, steps=steps)

    def _send_pulse(self, d: str, ms: int) -> None:
        self.command(f":Mg{d.lower()}{ms:0{self.pulse_digits}d}#")

    def is_pulse_guiding(self) -> bool:
        return self._pulses.active()

    def _set_target(self, ra_h: float, dec_deg: float) -> None:
        ra = format_ra(ra_h) if self.high_precision else format_ra_low(ra_h)
        dec = format_dec(dec_deg) if self.high_precision else format_dec_low(dec_deg)
        r = self.command(f":Sr{ra}#", "char")
        if r != "1":
            raise MountError(f"RA rejected{self._why(r)}")
        r = self.command(f":Sd{dec}#", "char")
        if r != "1":
            raise MountError(f"Dec rejected{self._why(r)}")

    def _why(self, first: str) -> str:
        return ""

    def goto(self, ra_h: float, dec_deg: float) -> None:
        self._set_target(ra_h, dec_deg)
        r = self.command(":MS#", "char")
        if r != "0":
            raise MountError(f"goto refused (code {r})")

    def is_slewing(self) -> bool:
        return self.command(":D#", "hash").strip() != ""

    def abort(self) -> None:
        self._pulses.cancel()  # (the rest of a long pulse; a timed move's end is this very command)
        self.command(":Q#")

    def set_tracking_rate(self, rate: str) -> None:
        self.command(self.track_cmds[rate])

    def move(self, direction: str, rate: str = "center") -> None:
        d = check_direction(direction)
        self.command(self.rate_cmds[rate])
        self.command(f":M{d.lower()}#")

    def stop(self, direction: str | None = None) -> None:
        self.command(":Q#" if direction is None else f":Q{check_direction(direction).lower()}#")

    def _status(self) -> str:
        return self.command(":GU#", "hash")


class ZwoAmMount(Lx200Mount):
    """ZWO AM3 / AM5 / AM7 over USB or WiFi (TCP port 4030, the mount's own network at 192.168.4.1)."""

    name = "ZWO AM"
    default_tcp_port = 4030
    max_pulse_ms = 9999
    rate_cmds = {"guide": ":R1#", "center": ":R4#", "find": ":R7#", "slew": ":R9#"}
    # the mount's error replies 'e<n>#' (from INDIGO's AM driver)
    ERRORS = {1: "value out of range", 2: "bad format", 3: "mount not initialised", 4: "mount is moving",
              5: "target below the horizon", 6: "target below the altitude limit",
              7: "time and place not set", 8: "meridian reached, tracking stopped",
              9: "target on the other side of the meridian", 10: "altitude inverted",
              11: "sync near the pole refused", 12: "sync too far from the current position",
              13: "target above the altitude limit"}

    def _identify(self) -> None:
        p = self.command(":GVP#", "hash")
        if not re.match(r"^AM\d", p):
            raise MountError(f"not a ZWO AM mount (it says {p!r})")
        try:
            fw = self.command(":GV#", "hash")
        except MountError:
            fw = ""
        self.product = f"ZWO {p}" + (f" (firmware {fw})" if fw else "")
        try:
            g = float(self.command(":Ggr#", "hash"))
            if 0.05 <= g <= 1.0:
                self.guide_rate = g
        except (MountError, ValueError):
            pass

    def _why(self, first: str) -> str:
        if first != "e":
            return f" ({first!r})"
        code = self._rest()
        try:
            return f": {self.ERRORS.get(int(code), 'error ' + code)}"
        except ValueError:
            return f" (e{code})"

    def goto(self, ra_h: float, dec_deg: float) -> None:
        self._set_target(ra_h, dec_deg)
        r = self.command(":MS#", "char")
        if r != "0":
            raise MountError(f"goto refused{self._why(r)}")

    def is_slewing(self) -> bool:
        if "N" in self._status():  # 'N': no GoTo running
            return False
        try:  # a parked mount reports no 'N' either (INDIGO's note)
            return not self.command(":Gps#", "hash").startswith("2")
        except MountError:
            return True

    def get_tracking(self) -> bool | None:
        try:
            return "n" not in self._status()
        except MountError:
            return None

    def set_tracking(self, on: bool) -> None:
        r = self.command(":Te#" if on else ":Td#", "char")
        if r != "1":
            raise MountError(f"tracking {'on' if on else 'off'} refused{self._why(r)}")

    def get_alignment(self) -> str | None:
        try:
            st = self._status()
        except MountError:
            return None
        return "altaz" if "Z" in st else "eq" if "G" in st else None


class MeadeMount(Lx200Mount):
    """Meade LX200 / Autostar and LX200-compatible controllers (classic commands only)."""

    name = "LX200"
    pulse_command = False
    has_pier_side = False

    def _identify(self) -> None:
        a = self.command("\x06", "char")  # ACK: the alignment mode, 'A' (alt-az), 'P' (polar), 'L' (land) ...
        if a not in "APLGD":
            raise MountError(f"no LX200 reply to ACK (got {a!r})")
        self._mode = a
        try:
            self.product = self.command(":GVP#", "hash", timeout=1.0) or "LX200"
        except MountError:
            self.product = "LX200"
        # coordinates in high precision (HH:MM:SS) if the handset can: ':U#' toggles it
        r = self.command(":GR#", "hash")
        if is_low_precision_ra(r):
            self.command(":U#")
            r = self.command(":GR#", "hash")
        self.high_precision = not is_low_precision_ra(r)

    def goto(self, ra_h: float, dec_deg: float) -> None:
        self._set_target(ra_h, dec_deg)
        r = self.command(":MS#", "char")
        if r != "0":
            why = self._rest()  # '1<message>#' (below the horizon), '2<message>#'
            raise MountError(f"goto refused: {why.strip() or 'code ' + r}")

    def get_alignment(self) -> str | None:
        return {"A": "altaz", "P": "eq"}.get(getattr(self, "_mode", ""))
