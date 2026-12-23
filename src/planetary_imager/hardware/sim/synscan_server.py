"""A fake Sky-Watcher motor controller (the motor controller protocol over UDP, as a SynScan WiFi adapter answers
it), backed by a SimMount: two axes with encoder counts, tracking/GoTo modes and speeds. The sky follows the
axes through EQMOD's model, so the real driver sees a consistent mount."""
from __future__ import annotations

import logging
import socket
import threading

from ..synscan import HOME, STELLAR_DAY, dec_le, enc24, model_radec, model_steps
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


class FakeSynScanServer:
    """cpr/tmr/high_ratio like an EQ6-R. `initialised=False`: as after power-on (both axes at 0x800000), with the
    telescope turned to the target by hand: the controller does not notice that."""

    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0, *, initialised: bool = True,
                 mount_code: int = 0x23, cpr: int = 0x0BB800 * 4, tmr: int = 64935, high_ratio: int = 32,
                 goto_deg_s: float | None = None) -> None:
        self.mount = mount
        mount.connect()
        mount.set_tracking(False)  # the axes below do all the moving (and the tracking)
        self.mount_code = mount_code
        self.cpr, self.tmr, self.high_ratio = cpr, tmr, high_ratio
        self.goto_deg_s = goto_deg_s
        self.south = (mount.get_latitude() or 0.0) < 0
        self.init_done = initialised
        # encoder counts that point where the simulated mount points
        ra, dec = mount.get_radec()
        s_ra, s_dec = model_steps(ra, dec, mount.get_pier_side() or "W", cpr, cpr, self._lst(), self.south)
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
                r0, d0, _ = model_radec(*before, self.cpr, self.cpr, lst, self.south)
                r1, d1, _ = model_radec(*after, self.cpr, self.cpr, lst, self.south)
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
        if ch not in "123":
            return "!3\r"
        axes = [self.axes[1], self.axes[2]] if ch == "3" else [self.axes[int(ch)]]
        ax = axes[0]
        ok = "=\r"
        if cmd == "e":
            return f"={0x03:02X}{0x10:02X}{self.mount_code:02X}\r"  # firmware 3.16
        if cmd == "a":
            return f"={enc24(self.cpr)}\r"
        if cmd == "b":
            return f"={enc24(self.tmr)}\r"
        if cmd == "g":
            return f"={self.high_ratio & 0xFF:02X}\r"
        if cmd == "j":
            return f"={enc24(int(round(ax.pos)))}\r"
        if cmd == "f":
            d1 = (1 if ax.tracking_mode else 0) | (2 if ax.ccw else 0) | (4 if ax.fast else 0)
            d2 = 1 if ax.running else 0
            d3 = 1 if self.init_done else 0
            return f"={d1:X}{d2:X}{d3:X}\r"
        if cmd == "F":
            self.init_done = True
            return ok
        if cmd == "E":
            if any(a.running for a in axes):
                return "!2\r"
            for a in axes:  # (only the count changes, not the telescope)
                new = float(dec_le(data))
                self.by_hand[0 if a is self.axes[1] else 1] += a.pos - new
                a.pos = new
            return ok
        if cmd == "G":
            if any(a.running for a in axes):
                return "!2\r"
            if len(data) != 2:
                return "!1\r"
            m, d = int(data[0], 16), int(data[1], 16)
            for a in axes:
                a.tracking_mode = bool(m & 1)
                a.fast = bool(m & 2) if a.tracking_mode else not (m & 2)
                a.ccw = bool(d & 1)
            return ok
        if cmd == "I":
            if any(a.running and a.fast for a in axes):
                return "!2\r"
            for a in axes:
                a.period = dec_le(data)
            return ok
        if cmd == "H":
            for a in axes:
                a.increment = dec_le(data)
            return ok
        if cmd in ("M", "P"):
            return ok
        if cmd == "J":
            for a in axes:
                if not a.tracking_mode:
                    a.left = float(a.increment)
                a.running = True
            return ok
        if cmd in ("K", "L"):
            for a in axes:
                a.running, a.tracking_mode = False, True
            return ok
        return "!0\r"
