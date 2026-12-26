"""Mount abstraction."""
from __future__ import annotations

import logging
import math
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone

from ..notices import OutsideError, tell

log = logging.getLogger(__name__)

DIRECTIONS = ("N", "S", "E", "W")
SIDEREAL_ARCSEC_PER_S = 15.041
MAX_OFFSET_DEG = 5.0  # a relative GoTo never needs more (the Moon is 0.5° wide): a bigger one is a wrong calibration
SLEW_SPEEDS = (50, 75, 100, 150, 200)  # GoTo speed choices, % of the mount's GoTo rate (OnStep's presets)
TRACK_RATES = ("sidereal", "lunar", "solar")
#: the manual N/S/E/W buttons' move rates as multiples of the sidereal rate, for mounts that take a number
#: ("guide" is the mount's guide rate)
MOVE_RATE_X = {"center": 8.0, "find": 24.0, "slew": 240.0}


class MountError(OutsideError):
    pass


def local_sidereal_time(longitude_deg: float, when: datetime | None = None) -> float:
    """Local mean sidereal time (hours) at an east-positive longitude, now or at `when` (UTC)."""
    from ..lunar.ephemeris import gmst_hours, julian_day

    return (gmst_hours(julian_day(when or datetime.now(timezone.utc))) + longitude_deg / 15.0) % 24.0


def check_direction(direction: str) -> str:
    d = str(direction).upper()
    if d not in DIRECTIONS:
        raise ValueError(f"direction {direction!r}: one of N, S, E, W")
    return d


def check_offset(d_ra_arcsec: float, d_dec_arcsec: float, dec_deg: float) -> None:
    """Refuse a relative GoTo that is too long to be meant."""
    sky = math.hypot(d_ra_arcsec * math.cos(math.radians(dec_deg)), d_dec_arcsec) / 3600.0
    if not sky <= MAX_OFFSET_DEG:  # (also refuses nan)
        raise MountError(f"refused a relative GoTo of {sky:.1f}° (the most allowed is {MAX_OFFSET_DEG:g}°)")


class Mount(ABC):
    name = "mount"
    #: guide rate as multiple of sidereal (used to convert pulse ms <-> arcsec)
    guide_rate: float = 0.5
    #: what the mount calls itself (model, firmware), filled in by connect()
    product: str = ""
    #: does a north pulse go up in Dec on both sides of the pier? True: the mount, or this driver, turns the Dec motor
    #: round after a meridian flip. False: it does not, so north is south on one of the sides. None: that depends on the
    #: mount's firmware or driver, and is learned from two calibrations (Calibration.dec_follows)
    dec_follows_sky: bool | None = None
    #: in alt-az mode, do guide pulses turn the axes (N: up, E: down in azimuth)? False: they go north and east on the
    #: sky, as far as is known
    pulses_turn_axes: bool = False
    #: the mount cannot tell how it is set up, and is driven as the Type on the Mount tab said when it was connected
    driven_as_type: bool = False

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def get_radec(self) -> tuple[float, float]:
        """(RA hours, Dec degrees)."""

    @abstractmethod
    def pulse_guide(self, direction: str, ms: int) -> None:
        """A guide pulse in a sky direction (N = Dec up, E = RA up) at the guide rate. Returns at once."""

    @abstractmethod
    def is_pulse_guiding(self) -> bool: ...

    @abstractmethod
    def goto(self, ra_h: float, dec_deg: float) -> None: ...

    @abstractmethod
    def is_slewing(self) -> bool: ...

    @abstractmethod
    def abort(self) -> None: ...

    @abstractmethod
    def set_tracking_rate(self, rate: str) -> None:
        """'sidereal' | 'lunar' | 'solar'."""

    @abstractmethod
    def move(self, direction: str, rate: str = "center") -> None:
        """Start a manual move. rate: 'guide' | 'center' | 'find' | 'slew'."""

    @abstractmethod
    def stop(self, direction: str | None = None) -> None: ...

    # -- optional (None: the mount cannot tell) ---------------------------------
    def get_sidereal_time(self) -> float | None:
        """Local sidereal time, hours."""
        return None

    def get_latitude(self) -> float | None:
        """Site latitude, degrees."""
        return None

    def get_longitude(self) -> float | None:
        """Site longitude, degrees east positive."""
        return None

    def set_site(self, latitude: float, longitude: float) -> None:
        """The Mount tab's site has changed (for drivers that work out themselves where the mount points)."""

    def get_pier_side(self) -> str | None:
        """'E' or 'W' (German equatorial), None when not known or not a German mount."""
        return None

    def get_tracking(self) -> bool | None:
        """Is the mount tracking? None when it does not say."""
        return None

    def set_tracking(self, on: bool) -> None:
        """Start or stop tracking (at the rate set with set_tracking_rate)."""
        raise MountError(f"{self.name}: tracking cannot be switched on or off from here")

    def aligned(self) -> bool | None:
        """Has the mount been aligned on the stars (else it refuses GoTos)? None when it does not say."""
        return None

    def get_alignment(self) -> str | None:
        """How the mount says it is set up: 'eq' (equatorial) or 'altaz'; None when it does not say."""
        return None

    def points_at(self, ra_h: float, dec_deg: float) -> tuple[float, bool] | None:
        """The object in the picture is here: a mount that knows only how far its motors have turned checks its own
        position by it. None: nothing to do (also for all mounts that are aligned on the sky). Else it has taken this
        position over: (how far off its own was, degrees; whether its north pulses go the other way from now on)."""
        return None

    # -- helpers -------------------------------------------------------------
    def describe(self) -> str:
        """A short name for the messages: the product if the mount told it, else the driver's name."""
        return self.product or self.name

    def wait_idle(self, timeout: float = 120.0, poll: float = 0.1) -> None:
        t0 = time.monotonic()
        while self.is_slewing() or self.is_pulse_guiding():
            if time.monotonic() - t0 > timeout:
                raise MountError(f"the mount is still moving after {timeout:.0f} s")
            time.sleep(poll)

    def set_slew_speed(self, percent: int) -> bool:
        """GoTo speed as a percentage of the mount's own GoTo rate (one of SLEW_SPEEDS). Returns False when the
        mount cannot set it."""
        return False

    def halt(self) -> Exception | None:
        """Stop everything the mount is doing: a GoTo, button moves and guide pulses. Both commands are always
        tried; returns the first error."""
        err = None
        for cmd in (self.abort, self.stop):
            try:
                cmd()
            except Exception as e:  # noqa: BLE001
                err = err or e
        return err

    def goto_offset(self, d_ra_arcsec: float, d_dec_arcsec: float) -> None:
        """GoTo relative to the current position.

        Offsets are in *coordinate* arcsec (RA: 1 s of time = 15"), not on-sky arcsec;
        callers calibrate the coordinate->pixel mapping empirically, so cos(dec) never matters.
        """
        ra, dec = self.get_radec()
        check_offset(d_ra_arcsec, d_dec_arcsec, dec)
        ra_new = (ra + d_ra_arcsec / 15.0 / 3600.0) % 24.0
        dec_new = max(-90.0, min(90.0, dec + d_dec_arcsec / 3600.0))
        self.goto(ra_new, dec_new)


class PulseTimer:
    """Ends timed actions per axis ('ra' / 'dec') in a background thread: for mounts whose guide pulses are made
    of a start command, a wait and a stop command (or are sent in pieces). One action per axis at a time: a new
    one replaces the old (its end action is not run, the new start takes over the axis)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timers: dict[str, threading.Timer] = {}
        self._ends: dict[str, float] = {}

    def start(self, axis: str, ms: float, end, *, steps: list[tuple[float, object]] | None = None) -> None:
        """Run `end()` after `ms` milliseconds on `axis` (and the (delay ms, fn) `steps` before it, in order)."""
        with self._lock:
            old = self._timers.pop(axis, None)
            if old is not None:
                old.cancel()
            self._ends[axis] = time.monotonic() + ms / 1000.0
            chain = list(steps or []) + [(ms, end)]
            self._schedule(axis, chain, 0.0)

    def _schedule(self, axis: str, chain: list, done_ms: float) -> None:
        delay_ms, fn = chain[0]
        t = threading.Timer(max(0.0, (delay_ms - done_ms) / 1000.0), self._fire, args=(axis, chain, delay_ms))
        t.daemon = True
        self._timers[axis] = t
        t.start()

    def _fire(self, axis: str, chain: list, at_ms: float) -> None:
        with self._lock:
            if self._timers.get(axis) is not threading.current_thread():
                return  # replaced meanwhile
        _, fn = chain[0]
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            log.exception("timed mount action")
            tell(f"The mount did not confirm the end of a small move ({e}). If it still moves, switch off its power",
                 key="timed mount action")
        with self._lock:
            if self._timers.get(axis) is not threading.current_thread():
                return
            if len(chain) > 1:
                self._schedule(axis, chain[1:], at_ms)
            else:
                self._timers.pop(axis, None)
                self._ends.pop(axis, None)

    def active(self, axis: str | None = None) -> bool:
        with self._lock:
            now = time.monotonic()
            keys = [axis] if axis else list(self._ends)
            return any(self._ends.get(k, 0.0) > now or k in self._timers for k in keys)

    def cancel(self, axis: str | None = None) -> None:
        """Forget pending actions (without running them)."""
        with self._lock:
            for k in ([axis] if axis else list(self._timers)):
                t = self._timers.pop(k, None)
                if t is not None:
                    t.cancel()
                self._ends.pop(k, None)
