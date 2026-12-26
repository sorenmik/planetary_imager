"""Sky-Watcher equatorial mounts through the motor controller protocol (Sky-Watcher's "Motor Controller Command
Set"), the protocol EQMOD and the SynScan app use: EQ3/EQ5/HEQ5/EQ6/EQ6-R/EQ8/AZ-EQ5/AZ-EQ6/Star Adventurer GTi...

Links: the mount's USB port or an EQDIR cable (9600 baud; the newer built-in USB ports use 115200: both are
tried), a SynScan hand controller in PC-direct mode, or WiFi (UDP port 11880; a SynScan WiFi adapter or a WiFi
mount is at 192.168.4.1, and the SynScan app on the same PC answers on 127.0.0.1).

The motor controller knows only axis positions (encoder steps), not the sky. The sky position comes from EQMOD's
model: right after power-on the mount is in its home position (counterweight down, pointing at the pole), where
the RA axis is at 0x800000 and the Dec axis at 0x800000 + a quarter turn. When the controller has not been set up
yet, connecting sets it up that way (as EQMOD does). It is wrong when the telescope was turned by hand with the clutches
open, or when other software counts from another start. So the app's moves, all relative, are made in turns of the axes
(``goto_offset``), and once the picked object is in the picture its position is taken over (``points_at``). Which way the
Dec motor turns for north changes with the pier side, and that comes from the model too (``_north``). The pier side is not
reported (it is not known reliably): after a meridian flip done with another program, calibrate the lock-on again.

Alt-az mounts are driven by SkyWatcherAltAzMount (synscan_altaz.py). An AZ-GTi can stand level or on a wedge, and does not
say which: the Type on the Mount tab decides (connections.make_mount).

Framing: ':' + command + axis ('1' RA, '2' Dec; '3', both, is not understood by all mounts) + data + CR; reply '=' +
data + CR, or '!' + error code + CR. Numbers are hex, least significant byte first (0x123456 is sent as "563412").
"""
from __future__ import annotations

import logging
import math
import threading
import time

from ..notices import tell
from .mount import MOVE_RATE_X, Mount, MountError, PulseTimer, check_direction, check_offset, local_sidereal_time
from .transport import SerialTransport, Transport, UdpTransport

log = logging.getLogger(__name__)

STELLAR_DAY = 86164.098903691  # seconds
LOWSPEED_MAX = 128.0  # x sidereal: faster moves run in the controller's high-speed mode
HOME = 0x800000
TRACK_X = {"sidereal": 1.0, "lunar": 14.511415 / 15.041067179, "solar": 15.0 / 15.041067179}
ERRORS = {0: "unknown command", 1: "command length error", 2: "motor not stopped", 3: "invalid character",
          4: "not initialised", 5: "driver sleeping", 7: "PEC training running", 8: "no valid PEC data"}
MODELS = {0x00: "EQ6", 0x01: "HEQ5", 0x02: "EQ5", 0x03: "EQ3", 0x04: "EQ8", 0x05: "AZ-EQ6", 0x06: "AZ-EQ5",
          0x0A: "Star Adventurer", 0x0C: "Star Adventurer GTi", 0x20: "EQ8-R", 0x22: "AZ-EQ6", 0x23: "EQ6-R",
          0x31: "EQ5 Pro", 0x44: "Wave 100i", 0x45: "Wave 150i", 0x80: "GT", 0x81: "MF", 0x82: "114GT", 0x90: "Dobson",
          0xA2: "AZ-GTe", 0xA5: "AZ-GTi"}
ALT_AZ = 0x80  # the codes from here on are made as alt-az mounts
F_AZ_EQ = 0x08  # a feature: it can also stand on a wedge, as an equatorial mount (INDI's isAZEQ)
BAUDS = (9600, 115200)
NEAR_POLE_DEG = 80.0  # beyond this Dec the side of the pier is not taken from the model (see _north)
TURNED_BY_HAND_DEG = 20.0  # so far from the object in the picture, the position is not just a rough alignment


def enc24(v: int) -> str:
    v &= 0xFFFFFF
    return f"{v & 0xFF:02X}{(v >> 8) & 0xFF:02X}{(v >> 16) & 0xFF:02X}"


def dec_le(s: str) -> int:
    """A little-endian hex number ("563412" -> 0x123456)."""
    if not s or len(s) % 2 or any(c not in "0123456789ABCDEFabcdef" for c in s):
        raise MountError(f"bad number {s!r}")
    return int("".join(s[i:i + 2] for i in range(len(s) - 2, -1, -2)), 16)


def model_radec(s_ra: float, s_dec: float, cpr_ra: float, cpr_dec: float, lst: float,
                south: bool = False) -> tuple[float, float, str]:
    """EQMOD's encoders -> (RA hours, Dec degrees, pier side 'E'/'W')."""
    r = ((HOME - s_ra) / cpr_ra * 24.0) % 24.0
    hours = ((24.0 - r) + 6.0) % 24.0 if south else (r + 6.0) % 24.0
    d = ((s_dec - HOME) / cpr_dec * 360.0) % 360.0
    if south:
        d = (360.0 - d) % 360.0
    ra = (hours + lst) % 24.0
    if not south:
        east = 90.0 < d <= 270.0
        if east:
            ra -= 12.0
    else:
        east = d <= 90.0 or d > 270.0
        if east:
            ra += 12.0
    if d >= 270.0:
        dec = d - 360.0
    elif 90.0 <= d < 270.0:
        dec = 180.0 - d
    else:
        dec = d
    return ra % 24.0, dec, "E" if east else "W"


def model_steps(ra: float, dec: float, pier: str, cpr_ra: float, cpr_dec: float, lst: float,
                south: bool = False) -> tuple[float, float]:
    """The inverse of model_radec: the encoder steps that point at (ra, dec) on pier side `pier`."""
    east = pier == "E"
    if not south:
        hours = (ra - lst + (12.0 if east else 0.0)) % 24.0
        r = (hours - 6.0) % 24.0
        d = (180.0 - dec) if east else dec % 360.0
    else:
        hours = (ra - lst - (12.0 if east else 0.0)) % 24.0
        r = (24.0 - (hours - 6.0)) % 24.0
        d_n = (180.0 - dec) % 360.0 if not east else dec % 360.0
        d = (360.0 - d_n) % 360.0
    return HOME - r / 24.0 * cpr_ra, HOME + (d % 360.0) / 360.0 * cpr_dec


def _hand_controller(t: Transport) -> bool:
    """Whether a hand controller answers here itself (it is not in PC Direct mode)."""
    try:
        t.flush_input()
        t.write(b"Kx")
        return t.read_exact(2, 0.8) == b"x#"
    except MountError:
        return False


class _Status:
    def __init__(self, s: str) -> None:
        if len(s) != 3 or any(c not in "0123456789ABCDEFabcdef" for c in s):
            raise MountError(f"bad status {s!r}")
        d1, d2, d3 = (int(c, 16) for c in s)
        self.tracking_mode = bool(d1 & 1)
        self.ccw = bool(d1 & 2)
        self.fast = bool(d1 & 4)
        self.running = bool(d2 & 1)
        self.blocked = bool(d2 & 2)
        self.init_done = bool(d3 & 1)


class SkyWatcherMount(Mount):
    name = "Sky-Watcher"
    dec_follows_sky = True  # (_north)
    driven_as_type = True

    def set_site(self, latitude: float, longitude: float) -> None:
        self._lat, self._lon = latitude, longitude

    def __init__(self, transport_factory, guide_rate: float = 0.5, latitude: float = 56.0,
                 longitude: float = 10.0, lst=None) -> None:
        self._factory = transport_factory
        self._t: Transport | None = None
        self._lock = threading.RLock()
        self.guide_rate = guide_rate
        self._lat = latitude
        self._lon = longitude
        self._lst_fn = lst  # a different clock for the sidereal time (the simulator's)
        self._pulses = PulseTimer()
        self._resume_thread: threading.Thread | None = None
        self.product = ""
        self.cpr = [0, 0]
        self.tmr = 0
        self.high_ratio = [1, 1]
        self._track_x = TRACK_X["sidereal"]
        self._tracking = True
        self._dec_up = 0  # +1 / -1: see _north (0: not looked yet)
        self._by_hand = [0.0, 0.0]  # steps the axes were turned without the motors: see points_at
        self._goto_thread: threading.Thread | None = None
        self._abort = threading.Event()
        #: axes that were told to stop, and were not seen standing still since. Their status is not to be trusted: it
        #: says "tracking" and no longer in which direction, while a fast move still slows down for half a second. Given
        #: a new speed then, the axis does not stop: it goes on the way it was going (seen on an AZ-GTi)
        self._braking: set[int] = set()
        self._fast = [False, False]  # what the axes were last started with (not every mount tells: _Status.fast)
        self._started = 0  # how often the RA axis was given something else to do (_resume_tracking)

    @property
    def south(self) -> bool:
        return self._lat < 0

    @classmethod
    def serial(cls, port: str, baud: int | None = None, **kw):
        def open_() -> Transport:
            from .nexstar import PC_DIRECT

            last: Exception | None = None
            for b in ((baud,) if baud else BAUDS):
                t = SerialTransport(port, b)
                try:
                    t.flush_input()
                    t.write(b":e1\r")
                    if t.read_until(b"\r", 1.0).startswith(b"="):
                        return t
                except MountError as e:
                    last = e
                    if b == BAUDS[0] and _hand_controller(t):
                        t.close()
                        raise MountError(f"a hand controller answers on {port}, but it does not pass the commands on to "
                                         f"the motors: {PC_DIRECT}") from None
                t.close()
            raise MountError(f"no Sky-Watcher motor controller on {port}" + (f" ({last})" if last else ""))

        return cls(open_, **kw)

    @classmethod
    def udp(cls, host: str, port: int = 11880, **kw):
        return cls(lambda: UdpTransport(host, port), **kw)

    # -- low level ---------------------------------------------------------------
    def command(self, cmd: str, axis: int | str, data: str = "", timeout: float = 1.5) -> str:
        msg = f":{cmd}{axis}{data}\r".encode("ascii")
        with self._lock:
            if self._t is None:
                raise MountError("not connected")
            for attempt in range(2):  # UDP can lose a datagram: one retry
                self._t.flush_input()
                self._t.write(msg)
                try:
                    r = self._t.read_until(b"\r", timeout).decode("ascii", "replace").strip()
                    break
                except MountError:
                    if attempt:
                        raise MountError(f"the mount does not answer (no reply to :{cmd}{axis})") from None
        if r.startswith("="):
            return r[1:]
        if r.startswith("!"):
            try:
                code = int(r[1:] or "0", 16)
            except ValueError:
                code = -1
            raise MountError(f":{cmd}{axis} refused: {ERRORS.get(code, 'error ' + r[1:])}")
        raise MountError(f"bad reply to :{cmd}{axis}: {r!r}")

    def _status(self, axis: int) -> _Status:
        return _Status(self.command("f", axis))

    def _position(self, axis: int) -> int:
        return dec_le(self.command("j", axis))

    def _period(self, axis: int, rate_x: float) -> int:
        """The step period for `rate_x` x sidereal (timer ticks per step; per high-speed step when fast)."""
        p = STELLAR_DAY * self.tmr / self.cpr[axis - 1] / rate_x
        if rate_x > LOWSPEED_MAX:
            p *= self.high_ratio[axis - 1]
        return max(1, min(0xFFFFFF, int(round(p))))

    def _north(self) -> int:
        """+1 when the Dec motor counts up towards north, -1 when it counts down: with the telescope on the east side of
        the pier it hangs the other way round. Close to the pole the last answer holds: there it changes, and a mount
        that was just switched on stands exactly on the border."""
        _, dec, pier = model_radec(HOME, self._axes()[1], self.cpr[0], self.cpr[1], 0.0, self.south)
        if not self._dec_up or abs(dec) < NEAR_POLE_DEG:
            self._dec_up = 1 if pier == "W" else -1
        return self._dec_up

    def _brake(self, axis: int) -> None:
        """Stop `axis`. It stands still a moment later (_standstill)."""
        with self._lock:
            self._braking.add(axis)
            self.command("K", axis)

    def _standstill(self, axis: int, timeout: float = 20.0) -> None:
        """Wait until `axis`, told to stop, does not move any more."""
        t0 = time.monotonic()
        while True:
            with self._lock:
                if not self._status(axis).running:
                    self._braking.discard(axis)
                    return
            if time.monotonic() - t0 > timeout:
                raise MountError(f"axis {axis} does not stop")
            time.sleep(0.05)

    def _stop_wait(self, axis: int, timeout: float = 20.0) -> None:
        self._brake(axis)
        self._standstill(axis, timeout)

    def _start(self, axis: int, *, fast: bool) -> None:
        """Start `axis`, which stands still and was told how fast or how far."""
        self.command("J", axis)
        self._braking.discard(axis)
        self._fast[axis - 1] = fast

    def _run(self, axis: int, rate_x: float) -> None:
        """Run `axis` at a signed rate (x sidereal), or stop it at 0. RA: + is west. Dec: + counts up (see _north)."""
        with self._lock:
            if axis == 1:
                self._started += 1
            if abs(rate_x) < 1e-6:
                self._brake(axis)
                return
            fast = abs(rate_x) > LOWSPEED_MAX
            d = "0" if (rate_x > 0) != (axis == 1 and self.south) else "1"  # '0' counts up; west counts down in the south
            st = self._status(axis)
            if st.running:
                same = (axis not in self._braking and st.tracking_mode and not self._runs_fast(axis, st) and not fast
                        and st.ccw == (d == "1"))
                if same:  # a slow move in the same direction: change the speed on the fly
                    self.command("I", axis, enc24(self._period(axis, abs(rate_x))))
                    return
                self._stop_wait(axis)
            self.command("G", axis, ("3" if fast else "1") + d)
            self.command("I", axis, enc24(self._period(axis, abs(rate_x))))
            self._start(axis, fast=fast)

    def _runs_fast(self, axis: int, st: _Status) -> bool:
        return st.fast or self._fast[axis - 1]

    def _track(self) -> None:
        """Back to tracking (or stand still with tracking off)."""
        self._run(1, self._track_x if self._tracking else 0.0)

    def _lst(self) -> float:
        return float(self._lst_fn()) if self._lst_fn else local_sidereal_time(self._lon)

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

    def _features(self) -> int:
        try:
            return dec_le(self.command("q", 1, "010000"))
        except MountError:  # (older ones do not know the question)
            return 0

    def _check_kind(self, code: int, model: str) -> None:
        """Refuse a mount that cannot be driven like this."""
        if code < ALT_AZ:
            return
        if not self._features() & F_AZ_EQ:
            raise MountError(f"this Sky-Watcher {model} is an alt-az mount, but the Mount tab says Equatorial: choose "
                             "Type: Alt-az there, and connect again")
        tell(f"The {model} does not say how it is set up. The Mount tab says Equatorial, so it is driven as standing on a "
             "wedge, with its first axis pointing at the pole. Does it stand level on a tripod? Then choose Type: Alt-az "
             "there, and connect again", key="skywatcher type")

    def _identify(self) -> None:
        v = dec_le(self.command("e", 1))
        version = ((v & 0xFF) << 16) | (v & 0xFF00) | ((v >> 16) & 0xFF)
        code = version & 0xFF
        fw = f"{(version >> 16) & 0xFF}.{(version >> 8) & 0xFF:02d}"
        model = MODELS.get(code, f"mount code 0x{code:02X}")
        self._check_kind(code, model)
        self.cpr = [dec_le(self.command("a", 1)), dec_le(self.command("a", 2))]
        self.tmr = dec_le(self.command("b", 1))
        if not all(self.cpr) or not self.tmr:
            raise MountError("the motor controller reports no gear data")
        for i, axis in enumerate((1, 2)):
            try:
                self.high_ratio[i] = max(1, dec_le(self.command("g", axis)))
            except MountError:
                self.high_ratio[i] = 1
        self.product = f"Sky-Watcher {model} (motor controller {fw})"
        if not (self._status(1).init_done and self._status(2).init_done):  # a fresh controller: it stands at home
            for axis in (1, 2):
                if self._status(axis).running:
                    self._stop_wait(axis)
            for axis, at in enumerate(self._home(), 1):
                self.command("E", axis, enc24(at))
            for axis in (1, 2):  # (one by one: an AZ-GTi refuses "both", '3')
                self.command("F", axis)
            log.info("%s: set up at the home position", self.product)
        self._begin()

    def _home(self) -> tuple[int, int]:
        """Where the axes are right after power-on: counterweight down, pointing at the pole (as EQMOD has it)."""
        return HOME, HOME + self.cpr[1] // 4

    def _begin(self) -> None:
        """Connected: track the sky, unless it does so already."""
        if not self._status(1).running:
            self._tracking = True
            self._track()
            log.info("%s: sidereal tracking started", self.product)

    def disconnect(self) -> None:
        self._abort.set()
        self._pulses.cancel()
        t = self._resume_thread
        if t is not None:
            t.join(5.0)  # (stopped a moment ago: the mount goes on tracking the sky after the program is closed)
        with self._lock:
            if self._t:
                self._t.close()
            self._t = None

    def _axes(self) -> tuple[float, float]:
        """Where the axes are (steps, RA and Dec), in EQMOD's model."""
        return self._position(1) + self._by_hand[0], self._position(2) + self._by_hand[1]

    def _model(self) -> tuple[float, float, str]:
        return model_radec(*self._axes(), self.cpr[0], self.cpr[1], self._lst(), self.south)

    def points_at(self, ra_h: float, dec_deg: float) -> tuple[float, bool] | None:
        """The controller does not notice a telescope turned by hand, as people do after switching the mount on: it
        still believes in the pole. The side of the pier is then the usual one: a telescope looks east from the west
        side, and west from the east side."""
        ra, dec, _ = self._model()
        a, b, d = math.radians(dec), math.radians(dec_deg), math.radians((ra - ra_h) * 15.0)
        cos = math.sin(a) * math.sin(b) + math.cos(a) * math.cos(b) * math.cos(d)
        off = math.degrees(math.acos(max(-1.0, min(1.0, cos))))
        if off < TURNED_BY_HAND_DEG or self.is_slewing():
            return None
        before, lst = self._north(), self._lst()
        side = "E" if (lst - ra_h) % 24.0 < 12.0 else "W"
        should = model_steps(ra_h, dec_deg, side, self.cpr[0], self.cpr[1], lst, self.south)
        self._by_hand = [should[0] - self._position(1), should[1] - self._position(2)]
        log.info("%s: the position was %.0f° off; taken from the object (telescope on the %s side)", self.product, off, side)
        return off, self._north() != before

    def get_radec(self) -> tuple[float, float]:
        ra, dec, _ = self._model()
        return ra, dec

    def get_sidereal_time(self) -> float | None:
        return self._lst()

    def get_latitude(self) -> float | None:
        return self._lat

    def get_longitude(self) -> float | None:
        return self._lon

    def get_alignment(self) -> str | None:
        return "eq"

    # -- guiding -----------------------------------------------------------------
    def pulse_guide(self, direction: str, ms: int) -> None:
        d = check_direction(direction)
        ms = int(max(1, ms))
        g = self.guide_rate
        if d in "EW":
            base = self._track_x if self._tracking else 0.0
            self._run(1, base + g if d == "W" else base - g)
            self._pulses.start("ra", ms, self._track)
        else:
            self._run(2, (g if d == "N" else -g) * self._north())
            self._pulses.start("dec", ms, lambda: self._brake(2))

    def is_pulse_guiding(self) -> bool:
        return self._pulses.active()

    # -- GoTo -----------------------------------------------------------------------
    def goto(self, ra_h: float, dec_deg: float) -> None:
        ra, dec, pier = self._model()
        d_dec = max(-89.9, min(89.9, dec_deg)) - dec
        self._goto_by((ra_h - ra + 12.0) % 24.0 - 12.0, d_dec if pier == "W" else -d_dec)

    def goto_offset(self, d_ra_arcsec: float, d_dec_arcsec: float) -> None:
        """In turns of the axes, without the way over RA and Dec: that is not possible at the pole, where the model puts
        a mount that was switched on and then turned by hand."""
        dec = self.get_radec()[1]
        check_offset(d_ra_arcsec, d_dec_arcsec, dec if abs(dec) < NEAR_POLE_DEG else 0.0)
        self._goto_by(d_ra_arcsec / 54000.0, d_dec_arcsec / 3600.0 * self._north())

    def _goto_by(self, d_ra_h: float, d_dec_deg: float) -> None:
        """Turn the axes: by hours of RA (from where the sky is then), and by degrees of the Dec axis, + counts up."""
        if self.is_slewing():  # a new target: end the running GoTo (its axes are stopped by the new one)
            self._abort.set()
            self._join_goto()
        self._abort.clear()
        self._pulses.cancel()
        target = (self._ra_axis() + d_ra_h, self._position(2) + d_dec_deg / 360.0 * self.cpr[1])
        self._start_goto_axes(*target)  # the first leg now, so is_slewing() is right at once
        t = threading.Thread(target=self._goto_run, args=target, daemon=True, name="skywatcher-goto")
        self._goto_thread = t
        t.start()

    def _join_goto(self) -> None:
        t = self._goto_thread
        if t is not None and t is not threading.current_thread():
            t.join(30.0)

    def _goto_axis(self, axis: int, steps: float) -> None:
        n = int(round(abs(steps)))
        if n < 1:
            return
        margin = 640.0 * self.cpr[axis - 1] / STELLAR_DAY  # INDI's rule: short moves at low speed
        slow = n < margin
        with self._lock:
            if self._abort.is_set():  # (stopped between the two axes)
                return
            if axis == 1:
                self._started += 1
            if self._status(axis).running:
                self._stop_wait(axis)
            self.command("G", axis, ("2" if slow else "0") + ("0" if steps > 0 else "1"))  # '0': counting up
            self.command("H", axis, enc24(n))
            self.command("M", axis, enc24(min(n, 200 if slow else 3200)))
            if slow:
                self.command("I", axis, enc24(self._period(axis, 64.0)))
            self._start(axis, fast=not slow)

    def _ra_axis(self) -> float:
        """The RA axis as hours of RA, wherever the Dec axis is (at the pole RA jumps by 12 h)."""
        return model_radec(self._position(1), HOME, self.cpr[0], self.cpr[1], self._lst(), self.south)[0]

    def _start_goto_axes(self, ra_axis_h: float, s_dec: float) -> bool:
        """Start both axes towards the target (_ra_axis, Dec count). False: they are there already (within 1")."""
        d_ra = (ra_axis_h - self._ra_axis() + 12.0) % 24.0 - 12.0
        d_dec = s_dec - self._position(2)
        if math.hypot(d_ra * 54000.0, d_dec / self.cpr[1] * 1296000.0) < 1.0:
            return False
        self._goto_axis(1, d_ra * (1.0 if self.south else -1.0) * self.cpr[0] / 24.0)
        self._goto_axis(2, d_dec)
        return True

    def _goto_run(self, ra_axis_h: float, s_dec: float) -> None:
        try:
            for leg in range(3):  # the sky moves on while the RA axis slews: two short legs fix that
                if leg and not self._start_goto_axes(ra_axis_h, s_dec):
                    break
                while not self._abort.is_set():  # until neither axis runs a GoTo (RA may still track)
                    if not any(st.running and not st.tracking_mode for st in (self._status(1), self._status(2))):
                        break
                    time.sleep(0.05)
                if self._abort.is_set():
                    return
            self._track()
        except MountError as e:
            log.exception("Sky-Watcher GoTo")
            if not self._abort.is_set():
                tell(f"{self.describe()} did not carry out the GoTo: {e}")
            try:
                self._track()
            except MountError:
                pass
        finally:
            if self._goto_thread is threading.current_thread():
                self._goto_thread = None

    def is_slewing(self) -> bool:
        t = self._goto_thread
        return t is not None and t.is_alive()

    def abort(self) -> None:
        self._abort.set()
        self._pulses.cancel()
        self._brake(1)
        self._brake(2)
        self._resume_tracking()

    def _resume_tracking(self) -> None:
        """Track again once the RA axis, told to stop, stands still (slowing down from a fast move takes a moment)."""
        self._started += 1
        n = self._started

        def resume() -> None:
            try:
                self._join_goto()
                self._standstill(1)
                with self._lock:
                    if self._started == n:  # (else it has something else to do by now, or another one waits here)
                        self._track()
            except MountError as e:
                if self._started != n:  # (that one tells it, if it does not work either)
                    return
                log.exception("Sky-Watcher: tracking after a stop")
                tell(f"{self.describe()} does not track again after the stop ({e}). Switch Tracking on, on the Mount "
                     "tab")

        self._resume_thread = threading.Thread(target=resume, daemon=True, name="skywatcher-resume")
        self._resume_thread.start()

    # -- tracking and manual moves ---------------------------------------------------
    def set_tracking_rate(self, rate: str) -> None:
        self._track_x = TRACK_X[rate]
        if self._tracking and not self.is_slewing():
            self._track()

    def get_tracking(self) -> bool | None:
        return self._tracking

    def set_tracking(self, on: bool) -> None:
        self._tracking = bool(on)
        if not self.is_slewing():
            self._track()

    def move(self, direction: str, rate: str = "center") -> None:
        d = check_direction(direction)
        x = self.guide_rate if rate == "guide" else MOVE_RATE_X[rate]
        if d in "EW":
            base = self._track_x if self._tracking else 0.0
            self._run(1, base + x if d == "W" else base - x)
        else:
            self._run(2, (x if d == "N" else -x) * self._north())

    def stop(self, direction: str | None = None) -> None:
        axes = (1, 2) if direction is None else ((1,) if check_direction(direction) in "EW" else (2,))
        if 2 in axes:
            self._brake(2)
        if 1 in axes:
            st = self._status(1)
            if st.running and (1 in self._braking or self._runs_fast(1, st) or not st.tracking_mode):
                self._brake(1)
                self._resume_tracking()
            else:
                self._track()
