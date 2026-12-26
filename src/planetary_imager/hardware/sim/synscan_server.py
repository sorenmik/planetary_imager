"""A fake Sky-Watcher motor controller (the motor controller protocol over UDP, as a SynScan WiFi adapter answers
it), backed by a SimMount: two axes with encoder counts, tracking/GoTo modes and speeds. The sky follows the
axes through EQMOD's model, or as azimuth and altitude (``altaz``), so the real driver sees a consistent mount."""
from __future__ import annotations

import logging
import socket
import threading

from ..synscan import HOME, STELLAR_DAY, dec_le, enc24, model_radec, model_steps
from ..synscan_altaz import altaz_of, radec_of, wrap180
from .mount import SimMount

log = logging.getLogger(__name__)


class _Axis:
    def __init__(self, pos: float) -> None:
        self.pos = pos
        self.running = False
        self.tracking_mode = True
        self.fast = False
        self.ccw = False
        self.period = 0
        self.increment = 0
        self.left = 0.0
        self.brake: list[float] | None = None  # stopping: [speed now, how much slower each second] (steps/s)


#: stopping, as measured on an AZ-GTi: from 240x sidereal it takes half a second, and the axis runs on for 900"
BRAKE_X_S = 480.0  # so much slower each second (x sidereal)
BRAKE_MAX_S = 0.5


#: a real AZ-GTi (motor controller 3.40)
AZ_GTI = dict(mount_code=0xA5, features=0x8009, cpr=2073600, tmr=16000000, high_ratio=1, tells_fast=False)


class FakeSynScanServer:
    """cpr/tmr/high_ratio like an EQ6-R. `initialised=False`: as after power-on (both axes at 0x800000), with the
    telescope turned to the target by hand: the controller does not notice that."""

    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0, *, initialised: bool = True,
                 mount_code: int = 0x23, cpr: int = 0x0BB800 * 4, tmr: int = 64935, high_ratio: int = 32,
                 goto_deg_s: float | None = None, tells_fast: bool = True, features: int = 0,
                 altaz: bool = False) -> None:
        self.mount = mount
        mount.connect()
        mount.set_tracking(False)  # the axes below do all the moving (and the tracking)
        self.mount_code, self.features = mount_code, features
        self.cpr, self.tmr, self.high_ratio = cpr, tmr, high_ratio
        self.goto_deg_s = goto_deg_s
        self.tells_fast = tells_fast  # (an AZ-GTi does not say that it runs in its high-speed mode)
        self.south = (mount.get_latitude() or 0.0) < 0
        self.init_done = [initialised, initialised]
        self.altaz = altaz
        s_ra, s_dec = self._steps()
        self.axes = {1: _Axis(s_ra), 2: _Axis(s_dec)} if initialised else {1: _Axis(HOME), 2: _Axis(HOME)}
        #: what the counts leave out, as somebody turned the telescope by hand
        self.by_hand = [s_ra - self.axes[1].pos, s_dec - self.axes[2].pos]
        self._lock = threading.RLock()
        self._t = mount.sky.clock()
        self.log: list[str] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind((host, port))
        self.host, self.port = self._sock.getsockname()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True, name="fake-synscan")
        self._ticker = threading.Thread(target=self._tick, daemon=True, name="fake-synscan-axes")

    def _lst(self) -> float:
        return self.mount.sky.sidereal_time()

    def _steps(self) -> tuple[float, float]:
        """The encoder counts that point where the simulated mount points."""
        (ra, dec), cpr = self.mount.get_radec(), self.cpr
        if self.altaz:
            az, alt = altaz_of(ra, dec, self._lst(), self.mount.get_latitude())
            return HOME + wrap180(az) / 360.0 * cpr, HOME + alt / 360.0 * cpr
        return model_steps(ra, dec, self.mount.get_pier_side() or "W", cpr, cpr, self._lst(), self.south)

    def turned_by_hand(self) -> None:
        """The simulated mount was put somewhere else, or the clock: the axes follow, their counts do not."""
        with self._lock:
            self.by_hand = [s - ax.pos for s, ax in zip(self._steps(), self.axes.values())]

    def start(self) -> "FakeSynScanServer":
        self._thread.start()
        self._ticker.start()
        return self

    def close(self) -> None:
        self._stop.set()
        self._sock.close()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._sock.recvfrom(256)
            except OSError:
                return
            reply = self.handle(data.decode("ascii", "replace"))
            if reply is not None:
                try:
                    self._sock.sendto(reply.encode("ascii"), addr)
                except OSError:
                    return

    def _tick(self) -> None:
        while not self._stop.wait(0.02):
            self.advance()

    # -- the axes -----------------------------------------------------------------------
    def _speed(self, ax: _Axis) -> float:
        """Steps per second."""
        if ax.tracking_mode:
            return self.tmr / max(1, ax.period) * (self.high_ratio if ax.fast else 1)
        if ax.fast:
            deg_s = self.goto_deg_s or self.mount.sky.optics.goto_deg_s
            return deg_s / 360.0 * self.cpr
        return self.tmr / max(1, ax.period) if ax.period else 64.0 * self.cpr / STELLAR_DAY

    def _where(self) -> tuple[float, float]:
        """Where the axes really are (steps)."""
        return self.axes[1].pos + self.by_hand[0], self.axes[2].pos + self.by_hand[1]

    def _radec(self, s1: float, s2: float, lst: float) -> tuple[float, float]:
        """Where the telescope looks with its axes there."""
        if self.altaz:
            return radec_of((s1 - HOME) / self.cpr * 360.0, (s2 - HOME) / self.cpr * 360.0, lst,
                            self.mount.get_latitude())
        return model_radec(s1, s2, self.cpr, self.cpr, lst, self.south)[:2]

    def advance(self) -> None:
        with self._lock:
            t = self.mount.sky.clock()
            dt, self._t = t - self._t, t
            if dt <= 0:
                return
            before = self._where()
            for ax in self.axes.values():
                if not ax.running:
                    continue
                sign = -1.0 if ax.ccw else 1.0
                if ax.brake is not None:
                    v, a = ax.brake
                    s = min(dt, v / a)
                    ax.pos += sign * (v - a * s / 2) * s
                    ax.brake[0] = v - a * s
                    if s < dt:
                        ax.running, ax.tracking_mode, ax.ccw, ax.fast, ax.brake = False, True, False, False, None
                    continue
                step = self._speed(ax) * dt
                if not ax.tracking_mode:
                    step = min(step, ax.left)
                    ax.left -= step
                    if ax.left <= 0:
                        ax.running, ax.tracking_mode = False, True
                ax.pos += sign * step
            after = self._where()
            if after != before:
                lst = self._lst()
                (r0, d0), (r1, d1) = self._radec(*before, lst), self._radec(*after, lst)
                self.mount.nudge(((r1 - r0 + 12.0) % 24.0 - 12.0) * 54000.0, (d1 - d0) * 3600.0)

    # -- the commands ---------------------------------------------------------------------
    def handle(self, raw: str) -> str | None:
        raw = raw.strip()
        if raw.count(":") > 1:  # a second ':' starts the command again
            raw = raw[raw.rindex(":"):]
        if not raw.startswith(":") or len(raw) < 3:
            return "!3\r"
        cmd, ch, data = raw[1], raw[2], raw[3:]
        self.log.append(raw[1:])
        self.advance()
        with self._lock:
            try:
                return self._handle(cmd, ch, data)
            except (ValueError, KeyError):
                return "!3\r"

    def _handle(self, cmd: str, ch: str, data: str) -> str:
        if ch not in "12":  # (an AZ-GTi does not know '3', for both axes, though the protocol has it)
            return "!0\r"
        ax = self.axes[int(ch)]
        ok = "=\r"
        if cmd == "e":
            return f"={0x03:02X}{0x10:02X}{self.mount_code:02X}\r"  # firmware 3.16
        if cmd == "q":  # its features, for the newer ones
            return f"={enc24(self.features)}\r" if self.features and data == "010000" else "!0\r"
        if cmd == "a":
            return f"={enc24(self.cpr)}\r"
        if cmd == "b":
            return f"={enc24(self.tmr)}\r"
        if cmd == "g":
            return f"={self.high_ratio & 0xFF:02X}\r"
        if cmd == "j":
            return f"={enc24(int(round(ax.pos)))}\r"
        if cmd == "f":
            if ax.brake is not None:  # it looks like tracking then: the direction is gone before the axis stands still
                d1 = 1
            else:
                d1 = (1 if ax.tracking_mode else 0) | (2 if ax.ccw else 0) | (4 if ax.fast and self.tells_fast else 0)
            d2 = 1 if ax.running else 0
            d3 = 1 if self.init_done[int(ch) - 1] else 0
            return f"={d1:X}{d2:X}{d3:X}\r"
        if cmd == "F":
            self.init_done[int(ch) - 1] = True
            return ok
        if cmd == "E":
            if ax.running:
                return "!2\r"
            new = float(dec_le(data))  # (only the count changes, not the telescope)
            self.by_hand[int(ch) - 1] += ax.pos - new
            ax.pos = new
            return ok
        if cmd == "G":
            if ax.running:
                return "!2\r"
            if len(data) != 2:
                return "!1\r"
            m, d = int(data[0], 16), int(data[1], 16)
            ax.tracking_mode = bool(m & 1)
            ax.fast = bool(m & 2) if ax.tracking_mode else not (m & 2)
            ax.ccw = bool(d & 1)
            return ok
        if cmd == "I":
            if ax.running and ax.fast and ax.brake is None:
                return "!2\r"
            ax.period = dec_le(data)
            if ax.brake is not None:  # it does not stop then: it goes on at this speed, the way it was going
                ax.brake, ax.tracking_mode, ax.fast = None, True, False
            return ok
        if cmd == "H":
            ax.increment = dec_le(data)
            return ok
        if cmd in ("M", "P"):
            return ok
        if cmd == "J":
            if not ax.tracking_mode:
                ax.left = float(ax.increment)
            ax.running = True
            return ok
        if cmd in ("K", "L"):
            if ax.running and ax.brake is None:
                v = self._speed(ax)
                ax.brake = [v, max(v / BRAKE_MAX_S, BRAKE_X_S * self.cpr / STELLAR_DAY)]
            return ok
        return "!0\r"
