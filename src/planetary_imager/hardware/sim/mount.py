"""Simulated mount coupled to a SimSky (equatorial or alt-az: see SimSky.mount_type)."""
from __future__ import annotations

import math
import threading

from ...control.field import altitude, parallactic_angle
from ..mount import MOVE_RATE_X, SIDEREAL_ARCSEC_PER_S, Mount, MountError
from .sky import SimSky

RATES = {"guide": None, **MOVE_RATE_X}  # x sidereal (guide uses guide_rate)
# GoTo speed and acceleration: sky.optics.goto_deg_s / goto_accel_deg_s2 (Simulator tab) x the slew speed %


class SimMount(Mount):
    name = "Simulated mount"
    dec_follows_sky = True

    def __init__(self, sky: SimSky, guide_rate: float = 0.5, goto_error_arcsec: float = 8.0) -> None:
        self.sky = sky
        self.guide_rate = guide_rate
        self.goto_error_arcsec = goto_error_arcsec
        self._lock = threading.RLock()
        self._connected = False
        ra, dec = sky.target_radec()
        self._ra, self._dec = ra, dec  # hours, degrees (mount coordinates, sidereal-tracked)
        self._t = sky.clock()
        self._vel = [0.0, 0.0]  # coordinate arcsec/s (RA, Dec) from manual moves
        self._pulses: dict[str, float] = {}  # axis -> end time
        self._pulse_vel = [0.0, 0.0]
        self._slew: tuple[float, float] | None = None
        self._slew_v = 0.0  # current GoTo speed, arcsec/s
        self.slew_ended = -math.inf  # when the last GoTo arrived, or was stopped (sky.clock)
        self.slew_percent = 100
        self._track_rate = "sidereal"
        self.dec_backlash_arcsec = 0.0  # Dec stands still for this long a way after it turned round
        self._dec_slack = 0.0  # where in that way it is (0: goes south at once)
        self.tracking = True  # off: the telescope stands still and the sky runs west through the view
        self.product = "Simulated mount"
        self.commands: list[str] = []  # log for tests
        sky.mount = self

    def reset_to(self, ra: float, dec: float) -> None:
        with self._lock:
            self._ra, self._dec, self._t = ra, dec, self.sky.clock()
            self._slew, self._slew_v = None, 0.0

    # -- integration ---------------------------------------------------------
    def _advance(self, t: float) -> None:
        dt = t - self._t
        if dt <= 0:
            return
        by = [v * dt for v in self._vel]  # manual moves
        # pulses (may end inside dt)
        for axis in (0, 1):
            v = self._pulse_vel[axis]
            if v:
                end = self._pulses.get("ra" if axis == 0 else "dec", t)
                d = max(0.0, min(t, end) - self._t)
                by[axis] += v * d
                if end <= t:
                    self._pulse_vel[axis] = 0.0
        if self.pulses_turn_axes and self.sky.mount_type == "altaz" and any(by):
            by = self._by_axes(*by)
        self._apply(0, by[0])
        self._apply(1, by[1])
        if not self.tracking:  # the telescope stands still: its RA grows with the sidereal time
            self._apply(0, SIDEREAL_ARCSEC_PER_S * dt)
        # tracking rate offset: lunar tracking follows the moon eastward motion
        elif self._track_rate == "lunar":
            cosd = math.cos(math.radians(self._dec))
            self._apply(0, SimSky.MOON_RATE / cosd * dt)
        # slew: speed up, cruise, slow down (in small steps, however long dt is)
        if self._slew is not None:
            o = self.sky.optics
            f = self.slew_percent / 100
            vmax = max(1.0, o.goto_deg_s * 3600 * f)  # arcsec/s
            # like OnStep, which speeds up over a fixed distance: a slower GoTo also speeds up more gently
            acc = max(1.0, o.goto_accel_deg_s2 * 3600 * f * f)
            left = dt
            while left > 0 and self._slew is not None:
                h = min(left, 0.01)
                left -= h
                tra, tdec = self._slew
                dra = ((tra - self._ra + 12) % 24 - 12) * 54000.0
                ddec = (tdec - self._dec) * 3600.0
                dist = math.hypot(dra, ddec)
                self._slew_v = min(vmax, self._slew_v + acc * h, math.sqrt(2 * acc * dist) + acc * h)
                step = self._slew_v * h
                if dist <= max(step, 0.05):
                    self._ra, self._dec = tra, tdec
                    self._slew, self._slew_v = None, 0.0
                    self.slew_ended = t - left
                else:
                    self._apply(0, dra / dist * step)
                    self._apply(1, ddec / dist * step)
        self._t = t

    def _by_axes(self, down_az: float, up: float) -> tuple[float, float]:
        """What a turn of the alt-az axes (arcsec) does in RA and Dec."""
        ha, lat = (self.sky.sidereal_time() - self._ra + 12.0) % 24.0 - 12.0, self.sky.latitude
        q = math.radians(parallactic_angle(ha, self._dec, lat))
        left = down_az * math.cos(math.radians(altitude(ha, self._dec, lat)))
        east, north = left * math.cos(q) + up * math.sin(q), up * math.cos(q) - left * math.sin(q)
        return east / math.cos(math.radians(self._dec)), north

    def _apply(self, axis: int, coord_arcsec: float) -> None:
        if axis == 0:
            self._ra = (self._ra + coord_arcsec / 54000.0) % 24
        else:
            at = self._dec_slack + coord_arcsec
            self._dec_slack = max(0.0, min(self.dec_backlash_arcsec, at))
            self._dec = max(-90.0, min(90.0, self._dec + (at - self._dec_slack) / 3600.0))

    def true_radec(self, t: float | None = None) -> tuple[float, float]:
        with self._lock:
            self._advance(self.sky.clock() if t is None else t)
            return self._ra, self._dec

    # -- Mount API -----------------------------------------------------------------
    def connect(self) -> None:
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False

    def _check(self) -> None:
        if not self._connected:
            raise MountError("not connected")

    def get_radec(self) -> tuple[float, float]:
        self._check()
        return self.true_radec()

    def get_sidereal_time(self) -> float | None:
        self._check()
        return self.sky.sidereal_time()

    def get_latitude(self) -> float | None:
        self._check()
        return self.sky.latitude

    def get_longitude(self) -> float | None:
        self._check()
        return self.sky.longitude

    def get_pier_side(self) -> str | None:
        self._check()
        return self.sky.pier_side if self.sky.mount_type == "eq" else None

    def pulse_guide(self, direction: str, ms: int) -> None:
        self._check()
        with self._lock:
            now = self.sky.clock()
            self._advance(now)
            self.commands.append(f"pulse {direction} {ms}")
            v = self.guide_rate * SIDEREAL_ARCSEC_PER_S
            if direction in "EW":
                self._pulse_vel[0] = v if direction == "E" else -v
                self._pulses["ra"] = now + ms / 1000
            else:
                self._pulse_vel[1] = v if direction == "N" else -v
                self._pulses["dec"] = now + ms / 1000

    def is_pulse_guiding(self) -> bool:
        with self._lock:
            now = self.sky.clock()
            self._advance(now)
            return any(v and self._pulses.get(k, 0) > now for k, v in zip(("ra", "dec"), self._pulse_vel))

    def goto(self, ra_h: float, dec_deg: float) -> None:
        self._check()
        with self._lock:
            self._advance(self.sky.clock())
            self.commands.append(f"goto {ra_h:.6f} {dec_deg:.5f}")
            err = self.sky.rng.normal(0, self.goto_error_arcsec, 2)
            self._slew = (ra_h + err[0] / 54000.0, dec_deg + err[1] / 3600.0)

    def set_slew_speed(self, percent: int) -> bool:
        with self._lock:
            self._advance(self.sky.clock())
            self.slew_percent = int(percent)
        return True

    def is_slewing(self) -> bool:
        with self._lock:
            self._advance(self.sky.clock())
            return self._slew is not None or any(self._vel)

    def abort(self) -> None:
        with self._lock:
            self._advance(self.sky.clock())
            if self._slew is not None:
                self.slew_ended = self._t
            self._slew, self._slew_v = None, 0.0
            self._vel = [0.0, 0.0]

    def set_tracking_rate(self, rate: str) -> None:
        with self._lock:
            self._advance(self.sky.clock())
            self._track_rate = rate

    def get_tracking(self) -> bool | None:
        return self.tracking

    def set_tracking(self, on: bool) -> None:
        with self._lock:
            self._advance(self.sky.clock())
            self.tracking = bool(on)

    def get_alignment(self) -> str | None:
        return self.sky.mount_type

    def nudge(self, d_ra_arcsec: float, d_dec_arcsec: float) -> None:
        """Move the pointing at once by coordinate arcsec (for fake motor controllers that keep their own axes)."""
        with self._lock:
            self._advance(self.sky.clock())
            self._apply(0, d_ra_arcsec)
            self._apply(1, d_dec_arcsec)

    def move(self, direction: str, rate: str = "center") -> None:
        mult = self.guide_rate if RATES.get(rate) is None else RATES[rate]
        self.move_x(direction, mult)

    def move_x(self, direction: str, mult: float) -> None:
        """Start a manual move at `mult` x the sidereal rate."""
        self._check()
        with self._lock:
            self._advance(self.sky.clock())
            v = mult * SIDEREAL_ARCSEC_PER_S
            if direction in "EW":
                self._vel[0] = v if direction == "E" else -v
            else:
                self._vel[1] = v if direction == "N" else -v

    def stop(self, direction: str | None = None) -> None:
        with self._lock:
            self._advance(self.sky.clock())
            if direction is None or direction in "EW":
                self._vel[0] = 0.0
            if direction is None or direction in "NS":
                self._vel[1] = 0.0
