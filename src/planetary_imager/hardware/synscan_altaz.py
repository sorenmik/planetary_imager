"""Sky-Watcher alt-az mounts (AZ-GTi on a level tripod, AZ-GTe, Virtuoso, the GoTo Dobsons) through the same motor
controller protocol as the equatorial ones (synscan.py).

These motor controllers only turn their axes. Where the telescope points and how it follows the sky is worked out by
whoever drives them: the SynScan app or hand controller, INDI, or this driver.

* Axis 1 is the azimuth: 0x800000 is north, counting up turns to the east (clockwise, seen from above). Axis 2 is the
  altitude: 0x800000 is level, counting up goes up. That is how the SynScan app and INDI count too.
* A controller that was just switched on is taken to be level and to point north. A rough set-up, or a telescope turned
  by hand, is put right when the picked object is in the picture (``points_at``).
* Tracking: both axes run at speeds that change all the time, so a thread sets them anew twice a second (``_steer``). It
  aims at a place on the sky and also makes up for what the axes are off. This works only while the program is
  connected: ``disconnect`` stops both axes, as they would otherwise go on at their last speed for ever.
* Buttons and guide pulses turn the axes: N is up, S down, W to the right (azimuth up), E to the left.
"""
from __future__ import annotations

import logging
import math
import threading

from ..notices import tell
from .mount import MOVE_RATE_X, SIDEREAL_ARCSEC_PER_S, MountError, check_direction, check_offset
from .synscan import ALT_AZ, HOME, NEAR_POLE_DEG, STELLAR_DAY, SkyWatcherMount

log = logging.getLogger(__name__)

#: made as equatorial mounts, but they can be set up as alt-az ones (INDI's list): AZ-EQ6, AZ-EQ5, AZ-EQ6 Pro, Waves
BOTH_WAYS = (0x05, 0x06, 0x22, 0x44, 0x45)
STEER_S = 0.5  # how often the speeds of the axes are set anew
CATCH_UP_S = 2.0  # what the axes are off is made up for in about this time
CATCH_UP_X = 8.0  # but not faster than this (x sidereal)
MAX_X = 100.0  # near the zenith the azimuth would have to turn without limit
TURNED_DEG = 0.25  # so far off at once: it was turned by hand (a mount with encoders notices that). It stays there
SET_UP_DEG = 0.5  # so far from the object in the picture, the position is taken from the object


def wrap180(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


def altaz_of(ra_h: float, dec_deg: float, lst_h: float, lat_deg: float) -> tuple[float, float]:
    """(azimuth from north through east, altitude), degrees."""
    h, d, p = math.radians((lst_h - ra_h) * 15.0), math.radians(dec_deg), math.radians(lat_deg)
    up = math.sin(p) * math.sin(d) + math.cos(p) * math.cos(d) * math.cos(h)
    east = -math.cos(d) * math.sin(h)
    north = math.sin(d) * math.cos(p) - math.cos(d) * math.cos(h) * math.sin(p)
    return math.degrees(math.atan2(east, north)) % 360.0, math.degrees(math.atan2(up, math.hypot(east, north)))


def radec_of(az_deg: float, alt_deg: float, lst_h: float, lat_deg: float) -> tuple[float, float]:
    """The inverse: (RA hours, Dec degrees). An altitude beyond 90° is over the top."""
    a, h, p = math.radians(az_deg), math.radians(alt_deg), math.radians(lat_deg)
    up, east, north = math.sin(h), math.cos(h) * math.sin(a), math.cos(h) * math.cos(a)
    dec = math.asin(max(-1.0, min(1.0, math.sin(p) * up + math.cos(p) * north)))
    ha = math.atan2(-east, math.cos(p) * up - math.sin(p) * north)
    return (lst_h - math.degrees(ha) / 15.0) % 24.0, math.degrees(dec)


def sky_rates(az_deg: float, alt_deg: float, lat_deg: float) -> tuple[float, float]:
    """How fast the sky moves there in azimuth and altitude (turns of the axes, x sidereal)."""
    a, h, p = math.radians(az_deg), math.radians(alt_deg), math.radians(lat_deg)
    c = math.cos(h)
    c = math.copysign(max(abs(c), 1e-6), c)
    az = math.sin(p) - math.cos(p) * math.cos(a) * math.sin(h) / c
    return max(-MAX_X, min(MAX_X, az)), math.cos(p) * math.sin(a)


class SkyWatcherAltAzMount(SkyWatcherMount):
    pulses_turn_axes = True
    south = False  # (only the RA axis of an equatorial mount turns the other way in the south)

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self._aim: tuple[float, float, float] | None = None  # RA, Dec to hold, and since when (sidereal time); None:
        #                                                      where the telescope points when it is steered next
        self._base = [0.0, 0.0]  # what the axes do to follow the sky (x sidereal)
        self._push = [0.0, 0.0]  # and what buttons and guide pulses add to that
        self._speed: list[float | None] = [None, None]  # what the axes were last told (None: not known)
        self._driver: threading.Thread | None = None
        self._end, self._wake = threading.Event(), threading.Event()

    # -- connecting ----------------------------------------------------------------
    def _check_kind(self, code: int, model: str) -> None:
        if code < ALT_AZ and code not in BOTH_WAYS:
            raise MountError(f"this Sky-Watcher {model} is an equatorial mount, but the Mount tab says Alt-az: choose "
                             "Type: Equatorial there, and connect again")
        tell(f"The {model} is driven as an alt-az mount and follows the sky only while it is connected to this program. "
             "It counts from where it stood when it was switched on: level, and pointing north. If that was only rough, "
             "choose the object and press Calibrate with it in the picture", key="skywatcher type")

    def _home(self) -> tuple[int, int]:
        return HOME, HOME

    def _begin(self) -> None:
        self._abort.clear()
        self._end, self._wake = threading.Event(), threading.Event()
        self._aim, self._push, self._speed = None, [0.0, 0.0], [None, None]
        self._driver = threading.Thread(target=self._drive, args=(self._end, self._wake), daemon=True,
                                        name="skywatcher-altaz")
        self._driver.start()

    def disconnect(self) -> None:
        self._end.set()
        self._wake.set()
        self._abort.set()
        self._pulses.cancel()
        if self._driver is not None:
            self._driver.join(5.0)
            self._driver = None
            self._join_goto()
            for axis in (1, 2):  # nobody steers them from now on
                try:
                    self._brake(axis)
                except MountError as e:
                    log.warning("%s: axis %d may still turn: %s", self.product, axis, e)
        super().disconnect()

    # -- where it points -------------------------------------------------------------
    def _where(self) -> tuple[float, float, float]:
        """Sidereal time, azimuth and altitude (degrees) now."""
        t = self._lst()
        s1, s2 = self._axes()
        t += ((self._lst() - t + 12.0) % 24.0 - 12.0) / 2.0  # (the answers came in the middle)
        return t % 24.0, (s1 - HOME) / self.cpr[0] * 360.0 % 360.0, wrap180((s2 - HOME) / self.cpr[1] * 360.0)

    def get_radec(self) -> tuple[float, float]:
        lst, az, alt = self._where()
        return radec_of(az, alt, lst, self._lat)

    def get_alignment(self) -> str | None:
        return "altaz"

    def points_at(self, ra_h: float, dec_deg: float) -> tuple[float, bool] | None:
        if self.is_slewing():
            return None
        with self._lock:
            lst, az, alt = self._where()
            to_az, to_alt = altaz_of(ra_h, dec_deg, lst, self._lat)
            a, b = math.radians(alt), math.radians(to_alt)
            cos = math.sin(a) * math.sin(b) + math.cos(a) * math.cos(b) * math.cos(math.radians(to_az - az))
            off = math.degrees(math.acos(max(-1.0, min(1.0, cos))))
            if off < SET_UP_DEG:
                return None
            self._by_hand[0] += wrap180(to_az - az) / 360.0 * self.cpr[0]
            self._by_hand[1] += (to_alt - alt) / 360.0 * self.cpr[1]
            self._aim = None
        self._wake.set()
        log.info("%s: the position was %.1f° off; taken from the object", self.product, off)
        return off, False

    # -- following the sky -------------------------------------------------------------
    def _drive(self, end: threading.Event, wake: threading.Event) -> None:
        failed = 0
        while not end.is_set():
            wake.clear()
            try:
                wait, failed = self._steer(), 0
            except MountError as e:
                failed += 1
                log.warning("%s: tracking: %s", self.product, e)
                if failed == 3 and not end.is_set():
                    tell(f"{self.describe()} does not follow the sky exactly any more: {e}. If the picture drifts away, "
                         "disconnect the mount and connect it again", key="skywatcher tracking")
                wait = 1.0
            wake.wait(wait)

    def _steer(self) -> float:
        """Set the speeds of both axes anew. Returns when to do so again (s)."""
        with self._lock:
            if self._t is None or self.is_slewing():
                return STEER_S
            for axis in tuple(self._braking):
                if self._status(axis).running:
                    return 0.05
                self._braking.discard(axis)
            lst, az, alt = self._where()
            self._base = [r * self._track_x if self._tracking else 0.0 for r in sky_rates(az, alt, self._lat)]
            off = (0.0, 0.0)
            if not self._tracking or any(self._push):
                self._aim = None
            else:
                if self._aim is not None:
                    off = self._off(lst, az, alt)
                if self._aim is None or max(map(abs, off)) > TURNED_DEG:
                    self._aim, off = (*radec_of(az, alt, lst, self._lat), lst), (0.0, 0.0)
            for i, d in enumerate(off):
                if not self._push[i]:
                    x = 0.0
                    if abs(d) > 360.0 / self.cpr[i]:  # (one step is as good as it can be read)
                        x = max(-CATCH_UP_X, min(CATCH_UP_X, d * 3600.0 / CATCH_UP_S / SIDEREAL_ARCSEC_PER_S))
                    self._give(i + 1, self._base[i] + x)
            return STEER_S

    def _track(self) -> None:
        """Follow the sky from where the telescope points now, or stand still with tracking off."""
        with self._lock:
            self._aim = None
            self._steer()

    def _off(self, lst: float, az: float, alt: float) -> tuple[float, float]:
        """How far the axes are from where they should be (degrees)."""
        ra, dec, since = self._aim
        ra += (1.0 - self._track_x) * ((lst - since + 12.0) % 24.0 - 12.0)  # (the Moon goes east among the stars)
        to_az, to_alt = altaz_of(ra, dec, lst, self._lat)
        return wrap180(to_az - az), to_alt - alt

    def _give(self, axis: int, x: float) -> None:
        """Let `axis` run at this speed (x sidereal, + is up in azimuth or altitude)."""
        slowest = STELLAR_DAY * self.tmr / self.cpr[axis - 1] / 0xFFFFFF  # (a longer step period cannot be told)
        if abs(x) < slowest / 2:
            x = 0.0
        was = self._speed[axis - 1]
        if was is not None and abs(x - was) < 1e-4:
            return
        self._speed[axis - 1] = None
        self._run(axis, x)
        self._speed[axis - 1] = x

    def _turn(self, axis: int, push: float) -> None:
        """Turn `axis` this much faster than the sky does (x sidereal). 0: only follow the sky again."""
        with self._lock:
            self._push[axis - 1], self._aim = push, None
            if not push and (axis in self._braking or self._fast[axis - 1]):  # it takes a moment to stand still
                self._speed[axis - 1] = None
                self._brake(axis)
                self._wake.set()
            else:
                self._give(axis, self._base[axis - 1] + push)

    # -- guiding and manual moves --------------------------------------------------------
    def pulse_guide(self, direction: str, ms: int) -> None:
        d = check_direction(direction)
        if self.is_slewing():
            return
        axis, key = (1, "ra") if d in "EW" else (2, "dec")
        self._turn(axis, self.guide_rate if d in "NW" else -self.guide_rate)
        self._pulses.start(key, int(max(1, ms)), lambda: self._turn(axis, 0.0))

    def move(self, direction: str, rate: str = "center") -> None:
        d = check_direction(direction)
        x = self.guide_rate if rate == "guide" else MOVE_RATE_X[rate]
        if self.is_slewing():
            self._abort.set()
            self._join_goto()
        axis = 1 if d in "EW" else 2
        self._pulses.cancel("ra" if axis == 1 else "dec")
        self._turn(axis, x if d in "NW" else -x)

    def stop(self, direction: str | None = None) -> None:
        if self.is_slewing():
            self.abort()
            return
        for axis in (1, 2) if direction is None else ((1,) if check_direction(direction) in "EW" else (2,)):
            self._turn(axis, 0.0)

    def abort(self) -> None:
        self._abort.set()
        self._pulses.cancel()
        with self._lock:
            self._aim, self._push, self._speed = None, [0.0, 0.0], [None, None]
            try:
                self._brake(1)
            finally:
                self._brake(2)
        self._wake.set()

    # -- GoTo ------------------------------------------------------------------------------
    def goto(self, ra_h: float, dec_deg: float) -> None:
        if self.is_slewing():
            self._abort.set()
            self._join_goto()
        self._abort.clear()
        self._pulses.cancel()
        with self._lock:  # (the first leg now, so is_slewing() is right at once, and nobody steers the axes meanwhile)
            self._push, self._speed = [0.0, 0.0], [None, None]
            self._aim = (ra_h % 24.0, max(-89.9, min(89.9, dec_deg)), self._lst())
            self._leg()
            self._goto_thread = threading.Thread(target=self._go, daemon=True, name="skywatcher-goto")
            self._goto_thread.start()

    def goto_offset(self, d_ra_arcsec: float, d_dec_arcsec: float) -> None:
        ra, dec = self.get_radec()
        check_offset(d_ra_arcsec, d_dec_arcsec, dec if abs(dec) < NEAR_POLE_DEG else 0.0)
        self.goto(ra + d_ra_arcsec / 54000.0, dec + d_dec_arcsec / 3600.0)

    def _leg(self) -> bool:
        """Start both axes towards the aim, the short way round. False: they are there already (within 1")."""
        with self._lock:
            if self._aim is None:  # (stopped)
                return False
            lst, az, alt = self._where()
            d_az, d_alt = self._off(lst, az, alt)
            if math.hypot(d_az * math.cos(math.radians(alt)), d_alt) * 3600.0 < 1.0:
                return False
            self._goto_axis(1, d_az / 360.0 * self.cpr[0])
            self._goto_axis(2, d_alt / 360.0 * self.cpr[1])
            return True

    def _go(self) -> None:
        try:
            for leg in range(3):  # the sky moves on meanwhile: two short legs make up for that, and _steer for the rest
                if leg and not self._leg():
                    break
                while not self._abort.wait(0.05):
                    if not any(st.running and not st.tracking_mode for st in (self._status(1), self._status(2))):
                        break
                if self._abort.is_set():
                    break
        except MountError as e:
            log.exception("Sky-Watcher GoTo")
            if not self._abort.is_set():
                tell(f"{self.describe()} did not carry out the GoTo: {e}")
        finally:
            with self._lock:
                self._speed = [None, None]
                if self._goto_thread is threading.current_thread():
                    self._goto_thread = None
            self._wake.set()
