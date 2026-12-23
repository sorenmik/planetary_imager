"""Celestron mounts through the NexStar hand controller's serial protocol (NexStar / NexStar+ / StarSense hand
controllers, USB or the serial port at the bottom of the handset, 9600 8N1).

Celestron's own WiFi (SkyPortal, the Evolution's built-in WiFi) speaks a different, internal protocol, and the
CGX/CGX-L/CPWI path goes through Celestron's PC software: those mounts are reached through ASCOM (CPWI's driver)
instead. ``tcp()`` is only for a serial-to-network bridge (ser2net and the like) and for the simulator.

The commands (Celestron's "NexStar Communication Protocol" document, and INDI's celestron driver):

* 'Kx' echo, 'V' hand-controller version, 'm' model, 'J' alignment done, 'L' GoTo in progress, 'M' cancel GoTo.
* 'e' precise RA/Dec ("XXXXXXXX,YYYYYYYY#", fractions of a turn x 2^32), 'r' precise GoTo.
* 't' / 'T' tracking mode (0 off, 1 alt-az, 2 EQ north, 3 EQ south), 'w' site, 'p' pier side.
* 'P' passthrough to the motor controllers (16 = RA/azimuth, 17 = Dec/altitude): fixed-rate moves (36/37),
  the tracking rate (6/7), the motor firmware version (254) and timed guide pulses (0x26, firmware 6.12 on).

The replies are binary: they are read by length, never up to a '#' (which may be one of the data bytes).
"""
from __future__ import annotations

import logging
import re
import threading

from .mount import Mount, MountError, PulseTimer, check_direction, local_sidereal_time
from .transport import SerialTransport, TcpTransport, Transport

log = logging.getLogger(__name__)

AXIS_RA, AXIS_DEC = 16, 17
MODELS = {1: "GPS Series", 3: "i-Series", 4: "i-Series SE", 5: "CGE", 6: "Advanced GT", 7: "SLT", 9: "CPC",
          10: "GT", 11: "4/5 SE", 12: "6/8 SE", 13: "CGE Pro", 14: "CGEM DX", 15: "LCM", 16: "Sky Prodigy",
          17: "CPC Deluxe", 18: "GT 16", 19: "StarSeeker", 20: "Advanced VX", 21: "Cosmos", 22: "Evolution",
          23: "CGX", 24: "CGX-L"}
GEM_MODELS = {5, 6, 13, 14, 20, 23, 24}  # German equatorial mounts
#: the manual move rates as the hand controller's fixed rates 1..9 (3 = 8x, 5 = 32x sidereal, 9 = fastest)
MOVE_RATE = {"guide": 1, "center": 3, "find": 5, "slew": 9}
TRACK_RATE_CODE = {"sidereal": 0xFFFF, "solar": 0xFFFE, "lunar": 0xFFFD}
#: what a SynScan hand controller needs so that the Sky-Watcher driver can talk through it to the motors
PC_DIRECT = "on the hand controller choose Utility Function → PC Direct Mode"
REPLY_TIMEOUT = 3.5  # the hand controller can take seconds to answer while it is busy


def synscan_version(t: Transport) -> str | None:
    """The version of a SynScan hand controller (Sky-Watcher's, e.g. "4.39.05"), None for a Celestron. They speak nearly
    the same protocol, but not to the motors. To 'V' a Celestron answers two bytes, a SynScan six hex digits."""
    t.flush_input()
    t.write(b"V")
    r = t.read_exact(3, 2.0)
    if r[2:] == b"#":
        return None
    r += t.read_exact(4, 1.0)
    if not re.fullmatch(rb"[0-9A-Fa-f]{6}#", r):
        raise MountError(f"not the version of a hand controller: {r!r}")
    a, b, c = (int(r[i:i + 2], 16) for i in (0, 2, 4))
    return f"{a}.{b:02d}.{c:02d}"


def _turns(v: float) -> int:
    """A fraction of a turn as the 32-bit number the hand controller uses."""
    return int(round((v % 1.0) * 2**32)) % 2**32


class CelestronMount(Mount):
    name = "Celestron"
    dec_follows_sky = True  # (_dec_sign: the motor controllers themselves do not know the side)

    def __init__(self, transport_factory, guide_rate: float = 0.5) -> None:
        self._factory = transport_factory
        self._t: Transport | None = None
        self._lock = threading.RLock()
        self.guide_rate = guide_rate
        self._pulses = PulseTimer()
        self.product = ""
        self.model = 0
        self.hc_version = (0, 0)
        self.aux_guide = False  # timed guide pulses in the motor controllers (firmware 6.12 on)
        self._track_mode = 0
        self._lat: float | None = None
        self._lon: float | None = None

    @classmethod
    def serial(cls, port: str, baud: int | None = None, **kw):
        return cls(lambda: SerialTransport(port, baud or 9600), **kw)

    @classmethod
    def tcp(cls, host: str, port: int, **kw):
        return cls(lambda: TcpTransport(host, port), **kw)

    # -- low level ---------------------------------------------------------------
    def command(self, cmd: bytes, n: int, timeout: float = REPLY_TIMEOUT) -> bytes:
        """Send `cmd`, read `n` data bytes and the closing '#'; returns the data bytes."""
        with self._lock:
            if self._t is None:
                raise MountError("not connected")
            self._t.flush_input()
            self._t.write(cmd)
            r = self._t.read_exact(n + 1, timeout)
            if r[-1:] != b"#":
                # a passthrough the motor controller did not answer: one more byte before the '#'
                self._t.read(1, 0.5)
                raise MountError(f"no answer to {cmd[:1]!r} (got {r!r})")
            return r[:-1]

    def passthrough(self, axis: int, msg: int, data: bytes = b"", n: int = 0) -> bytes:
        body = bytes(data[:3]) + bytes(3 - len(data[:3]))
        return self.command(bytes([ord("P"), len(data) + 1, axis, msg]) + body + bytes([n]), n)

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
        if self.command(b"Kx", 1, timeout=2.0) != b"x":
            raise MountError("no reply from a Celestron hand controller")
        synscan = synscan_version(self._t)
        if synscan is not None:
            raise MountError(f"this is a SynScan hand controller (version {synscan}) of a Sky-Watcher mount, not a "
                             f"Celestron. Choose Sky-Watcher in Mount setup (⚙), and {PC_DIRECT}")
        v = self.command(b"V", 2)
        self.hc_version = (v[0], v[1])
        try:
            self.model = self.command(b"m", 1)[0]
        except MountError:
            self.model = 0
        self.product = (f"Celestron {MODELS.get(self.model, f'model {self.model}')}"
                        f" (hand controller {v[0]}.{v[1]})")
        try:
            self._track_mode = self.command(b"t", 1)[0]
        except MountError:
            self._track_mode = 0
        self._read_site()
        self.aux_guide = all(self._motor_version(a) >= (6, 12) for a in (AXIS_RA, AXIS_DEC))

    def _motor_version(self, axis: int) -> tuple[int, int]:
        try:
            r = self.passthrough(axis, 254, n=2)
            return r[0], r[1]
        except MountError:
            return 0, 0

    def _read_site(self) -> None:
        try:
            w = self.command(b"w", 8)
        except MountError:
            return
        lat = w[0] + w[1] / 60 + w[2] / 3600
        lon = w[4] + w[5] / 60 + w[6] / 3600
        self._lat = -lat if w[3] else lat
        self._lon = -lon if w[7] else lon

    def aligned(self) -> bool | None:
        try:
            return self.command(b"J", 1)[0] == 1
        except MountError:
            return None

    def disconnect(self) -> None:
        self._pulses.cancel()
        with self._lock:
            if self._t:
                self._t.close()
            self._t = None

    def get_radec(self) -> tuple[float, float]:
        r = self.command(b"e", 17).decode("ascii", "replace")
        try:
            a, b = (int(x, 16) / 2**32 for x in r.split(","))
        except ValueError as e:
            raise MountError(f"bad position {r!r}") from e
        dec = b * 360.0
        return (a * 24.0) % 24.0, dec - 360.0 if dec > 180.0 else dec

    def get_latitude(self) -> float | None:
        return self._lat

    def get_longitude(self) -> float | None:
        return self._lon

    def get_sidereal_time(self) -> float | None:
        return None if self._lon is None else local_sidereal_time(self._lon)

    def get_pier_side(self) -> str | None:
        """'p' answers on German mounts with hand-controller firmware 4.15 on. Celestron's letter is the opposite
        of the pier side (INDI's mapping); old firmware (to 5.24) has it backwards in the south."""
        if self.model not in GEM_MODELS or self.hc_version < (4, 15):
            return None
        try:
            r = self.command(b"p", 1).decode("ascii", "replace")
        except MountError:
            return None
        if r not in ("E", "W"):
            return None
        side = "E" if r == "W" else "W"
        if (self._lat or 0.0) < 0 and self.hc_version <= (5, 24):
            side = "W" if side == "E" else "E"
        return side

    def _dec_sign(self, d: str) -> int:
        """+1 when the Dec motor's positive direction moves the telescope `d` ('N' / 'S'): it turns over with
        the pier side on a German mount."""
        s = 1 if d == "N" else -1
        return -s if self.get_pier_side() == "E" else s

    def _axis_dir(self, d: str) -> tuple[int, int]:
        """(axis, +1 / -1) for a sky direction: west and north are the motors' positive directions."""
        if d in "EW":
            return AXIS_RA, 1 if d == "W" else -1
        return AXIS_DEC, self._dec_sign(d)

    def pulse_guide(self, direction: str, ms: int) -> None:
        d = check_direction(direction)
        ms = int(max(1, ms))
        axis, sign = self._axis_dir(d)
        name = "ra" if axis == AXIS_RA else "dec"
        if self.aux_guide:  # the motor controller times the pulse (at most 2.55 s per command)
            rate = max(1, min(100, int(round(self.guide_rate * 100))))
            pieces, left = [], ms
            while left > 0:
                pieces.append(min(left, 2550))
                left -= pieces[-1]

            def send(p: int) -> None:
                self.passthrough(axis, 0x26, bytes([(sign * rate) & 0xFF, max(1, int(round(p / 10)))]))

            send(pieces[0])
            steps, at = [], 0
            for a, b in zip(pieces, pieces[1:]):
                at += a
                steps.append((at, lambda b=b: send(b)))
            self._pulses.start(name, ms, lambda: None, steps=steps)
            return
        # older motor firmware: the slowest fixed-rate move, added to tracking, for the pulse's length
        self.passthrough(axis, 36 if sign > 0 else 37, bytes([MOVE_RATE["guide"]]))
        self._pulses.start(name, ms, lambda: self.passthrough(axis, 36, bytes([0])))

    def is_pulse_guiding(self) -> bool:
        return self._pulses.active()

    def goto(self, ra_h: float, dec_deg: float) -> None:
        if self.command(b"J", 1)[0] != 1:  # (not aligned(): without an answer the cable is to blame)
            raise MountError("the mount is not aligned: do the hand controller's alignment first")
        self.command(f"r{_turns(ra_h / 24.0):08X},{_turns(dec_deg / 360.0):08X}".encode("ascii"), 0)

    def is_slewing(self) -> bool:
        return self.command(b"L", 1) == b"1"

    def abort(self) -> None:
        self._pulses.cancel()
        self.command(b"M", 0)
        for axis in (AXIS_RA, AXIS_DEC):
            self.passthrough(axis, 36, bytes([0]))

    def set_tracking_rate(self, rate: str) -> None:
        if self._track_mode == 1:  # alt-az: both axes turn, at speeds that only the hand controller works out
            raise MountError(f"set the {rate} rate on the hand controller (Menu → Tracking → Rate): in alt-az mode it "
                             "cannot be set from here")
        code = TRACK_RATE_CODE[rate]
        msg = 7 if (self._lat or 0.0) < 0 else 6  # EQ south / EQ north
        self.passthrough(AXIS_RA, msg, bytes([code >> 8, code & 0xFF]))

    def get_tracking(self) -> bool | None:
        try:
            self._track_mode = self.command(b"t", 1)[0]
        except MountError:
            return None
        return self._track_mode != 0

    def set_tracking(self, on: bool) -> None:
        if not on:
            mode = 0
        elif self._track_mode:
            mode = self._track_mode
        elif self.model in GEM_MODELS:
            mode = 3 if (self._lat or 0.0) < 0 else 2
        else:
            mode = 1
        self.command(b"T" + bytes([mode]), 0)
        if mode:
            self._track_mode = mode

    def get_alignment(self) -> str | None:
        if self._track_mode == 1:
            return "altaz"
        if self._track_mode in (2, 3) or self.model in GEM_MODELS:
            return "eq"
        return None

    def move(self, direction: str, rate: str = "center") -> None:
        d = check_direction(direction)
        axis, sign = self._axis_dir(d)
        self.passthrough(axis, 36 if sign > 0 else 37, bytes([MOVE_RATE[rate]]))

    def stop(self, direction: str | None = None) -> None:
        axes = [AXIS_RA, AXIS_DEC] if direction is None else (
            [AXIS_RA] if check_direction(direction) in "EW" else [AXIS_DEC])
        for axis in axes:
            self.passthrough(axis, 36, bytes([0]))
