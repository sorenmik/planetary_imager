"""The Moon's phase and size for a given time (from lunar.ephemeris), the sensor's orientation on the sky,
and which part of the disk is lit."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np

MOON_RADIUS_KM = 1737.4
AU_KM = 149_597_870.7


@dataclass(frozen=True)
class MoonPhase:
    illuminated: float  # lit fraction of the disk, 0..1
    phase_angle_deg: float  # angle Sun-Moon-Earth: 0 = full, 180 = new
    bright_limb_pa_deg: float  # position angle of the bright limb's midpoint, from north through east
    diameter_arcsec: float
    waxing: bool

    def describe(self) -> str:
        if self.illuminated > 0.97:
            name = "full"
        elif self.illuminated < 0.03:
            name = "new"
        else:
            name = ("waxing " if self.waxing else "waning ") + (
                "crescent" if self.illuminated < 0.45 else "quarter" if self.illuminated < 0.55 else "gibbous")
        return f"{self.illuminated * 100:.0f}% lit, {name}, {self.diameter_arcsec / 60:.1f}′"


def moon_phase(when: datetime | None = None) -> MoonPhase:
    """The phase seen from the Earth's centre (lunar.ephemeris: Meeus ch. 47 / 53)."""
    from ..lunar.ephemeris import moon_view

    v = moon_view(when or datetime.now(timezone.utc))
    return MoonPhase(v.illuminated, v.phase_angle, v.bright_limb_pa, 2 * v.radius_arcsec, v.waxing)


@dataclass(frozen=True)
class SkyOrientation:
    """Where celestial north and east point on the sensor (unit vectors, x right, y down)."""
    north: tuple[float, float] = (0.0, -1.0)
    east: tuple[float, float] = (-1.0, 0.0)  # as seen in the sky: east to the left of north-up
    measured: bool = False

    @classmethod
    def from_object_motion(cls, per_east: np.ndarray, per_north: np.ndarray, measured: bool = True) -> "SkyOrientation":
        """From how the object moves on the sensor when the mount points further east / north
        (mount calibration columns). Pointing east moves the field east, so the object moves west."""
        e = -np.asarray(per_east, float)
        n = -np.asarray(per_north, float)
        e, n = e / max(np.hypot(*e), 1e-12), n / max(np.hypot(*n), 1e-12)
        return cls((float(n[0]), float(n[1])), (float(e[0]), float(e[1])), measured)

    def angle_deg(self) -> float:
        """Direction of north on the sensor, degrees clockwise from up."""
        return math.degrees(math.atan2(self.north[0], -self.north[1])) % 360


def lit_mask(x: np.ndarray, y: np.ndarray, radius: float, phase: MoonPhase, orient: SkyOrientation) -> np.ndarray:
    """True where sensor-frame points (x, y relative to the Moon's centre, same units as radius) show the
    sunlit part of the disk. The Moon is a sphere; a point is lit when its surface faces the Sun."""
    chi = math.radians(phase.bright_limb_pa_deg)
    n, e = np.asarray(orient.north), np.asarray(orient.east)
    b = math.cos(chi) * n + math.sin(chi) * e  # towards the bright limb, on the sensor
    b = b / max(np.hypot(*b), 1e-12)
    u = (x * b[0] + y * b[1]) / radius
    r2 = (x * x + y * y) / (radius * radius)
    i = math.radians(phase.phase_angle_deg)
    z = np.sqrt(np.clip(1 - r2, 0, None))
    return (r2 <= 1) & (u * math.sin(i) + z * math.cos(i) > 0)
