"""OnStep / OnStepX mount driver using the LX200 command dialect over serial or TCP."""
from __future__ import annotations

import logging
import re
import socket
import threading
import time

from .mount import Mount, MountError

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- transports
class Transport:
    def write(self, data: bytes) -> None: ...
    def read(self, n: int, timeout: float) -> bytes: ...
    def flush_input(self) -> None: ...
    def close(self) -> None: ...

    def read_until(self, term: bytes = b"#", timeout: float = 2.0) -> bytes:
        buf = b""
        t_end = time.monotonic() + timeout
        while time.monotonic() < t_end:
            c = self.read(1, max(0.01, t_end - time.monotonic()))
            if not c:
                continue
            buf += c
            if buf.endswith(term):
                return buf
        raise MountError(f"timeout waiting for reply (got {buf!r})")


class SerialTransport(Transport):
    def __init__(self, port: str, baud: int = 9600) -> None:
        import serial  # pyserial

        self._s = serial.Serial(port, baud, timeout=0.05)

    def write(self, data: bytes) -> None:
        self._s.write(data)

    def read(self, n: int, timeout: float) -> bytes:
        self._s.timeout = timeout
        return self._s.read(n)

    def flush_input(self) -> None:
        self._s.reset_input_buffer()

    def close(self) -> None:
        self._s.close()


class TcpTransport(Transport):
    def __init__(self, host: str, port: int = 9999, timeout: float = 3.0) -> None:
        self._s = socket.create_connection((host, port), timeout=timeout)
        self._s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def write(self, data: bytes) -> None:
        self._s.sendall(data)

    def read(self, n: int, timeout: float) -> bytes:
        self._s.settimeout(timeout)
        try:
            return self._s.recv(n)
        except (socket.timeout, TimeoutError):
            return b""

    def flush_input(self) -> None:
        self._s.setblocking(False)
        try:
            while self._s.recv(4096):
                pass
        except (BlockingIOError, OSError):
            pass
        finally:
            self._s.setblocking(True)

    def close(self) -> None:
        self._s.close()


# --------------------------------------------------------------------------- formatting
def format_ra(h: float) -> str:
    h %= 24
    s = int(round(h * 3600)) % 86400
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def format_dec(d: float) -> str:
    sign = "+" if d >= 0 else "-"
    s = int(round(abs(d) * 3600))
    return f"{sign}{s // 3600:02d}*{s // 60 % 60:02d}:{s % 60:02d}"


_RA_RE = re.compile(r"^(\d+):(\d+)(?::(\d+(?:\.\d+)?)|\.(\d))$")
_DEC_RE = re.compile(r"^([+-]?)(\d+)[*:\xdf°](\d+)(?:[:'](\d+(?:\.\d+)?))?$")  # also latitude / longitude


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


# --------------------------------------------------------------------------- driver
class OnStepMount(Mount):
    name = "OnStep"

    def __init__(self, transport_factory, guide_rate: float = 0.5) -> None:
        self._factory = transport_factory
        self._t: Transport | None = None
        self._lock = threading.RLock()
        self.guide_rate = guide_rate
        self._pulse_end = {"ra": 0.0, "dec": 0.0}
        self.product = ""

    @classmethod
    def serial(cls, port: str, baud: int = 9600, **kw) -> "OnStepMount":
        return cls(lambda: SerialTransport(port, baud), **kw)

    @classmethod
    def tcp(cls, host: str, port: int = 9999, **kw) -> "OnStepMount":
        return cls(lambda: TcpTransport(host, port), **kw)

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
                    raise MountError(f"no reply to {cmd}")
                return c.decode("ascii", "replace")
            return self._t.read_until(b"#", timeout).decode("ascii", "replace")[:-1]

    # -- Mount API -----------------------------------------------------------------
    def connect(self) -> None:
        with self._lock:
            self._t = self._factory()
            try:
                self.product = self.command(":GVP#", "hash")
            except MountError:
                self.disconnect()
                raise
            log.info("connected to %s", self.product)

    def disconnect(self) -> None:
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
        try:
            r = self.command(":Gm#", "hash").strip()
        except MountError:
            return None
        return r if r in ("E", "W") else None

    def pulse_guide(self, direction: str, ms: int) -> None:
        direction = direction.upper()
        if direction not in "NSEW" or len(direction) != 1:
            raise ValueError(direction)
        ms = int(max(1, min(16000, ms)))
        self.command(f":Mg{direction.lower()}{ms:04d}#")
        axis = "ra" if direction in "EW" else "dec"
        self._pulse_end[axis] = time.monotonic() + ms / 1000

    def is_pulse_guiding(self) -> bool:
        return max(self._pulse_end.values()) > time.monotonic()

    def goto(self, ra_h: float, dec_deg: float) -> None:
        if self.command(f":Sr{format_ra(ra_h)}#", "char") != "1":
            raise MountError("RA rejected")
        if self.command(f":Sd{format_dec(dec_deg)}#", "char") != "1":
            raise MountError("Dec rejected")
        r = self.command(":MS#", "char")
        if r != "0":
            raise MountError(f"goto refused (code {r})")

    def is_slewing(self) -> bool:
        return self.command(":D#", "hash") != ""

    def abort(self) -> None:
        self.command(":Q#")

    def set_tracking_rate(self, rate: str) -> None:
        self.command({"sidereal": ":TQ#", "lunar": ":TL#", "solar": ":TS#"}[rate])

    # OnStep's GoTo rate presets (:SX93,n#): 1 = 200 % ... 5 = 50 % of the configured rate
    _SLEW_PRESET = {200: 1, 150: 2, 100: 3, 75: 4, 50: 5}

    def set_slew_speed(self, percent: int) -> bool:
        n = self._SLEW_PRESET.get(int(percent))
        if n is None:
            raise ValueError(f"slew speed {percent} %: one of {sorted(self._SLEW_PRESET)}")
        try:
            return self.command(f":SX93,{n}#", "char") == "1"
        except MountError:
            return False

    def move(self, direction: str, rate: str = "center") -> None:
        self.command({"guide": ":RG#", "center": ":RC#", "find": ":RM#", "slew": ":RS#"}[rate])
        self.command(f":M{direction.lower()}#")

    def stop(self, direction: str | None = None) -> None:
        self.command(":Q#" if direction is None else f":Q{direction.lower()}#")
