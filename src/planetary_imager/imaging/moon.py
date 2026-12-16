"""The Moon's phase and size for a given time, and which part of the disk is lit.

Low-precision geocentric positions (Meeus, "Astronomical Algorithms", ch. 25 and 47, main terms only):
the Moon to about 0.3°, the Sun to 0.01°. Enough for the phase, the direction of the bright limb and the
apparent diameter (topocentric effects, up to 1.5 % in size, are ignored).
"""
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


def _julian_day(t: datetime) -> float:
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.timestamp() / 86400.0 + 2440587.5


def _radec(lon_deg: float, lat_deg: float, eps_deg: float) -> tuple[float, float]:
    lo, la, e = (math.radians(v) for v in (lon_deg, lat_deg, eps_deg))
    ra = math.atan2(math.sin(lo) * math.cos(e) - math.tan(la) * math.sin(e), math.cos(lo))
    dec = math.asin(math.sin(la) * math.cos(e) + math.cos(la) * math.sin(e) * math.sin(lo))
    return ra, dec


def moon_phase(when: datetime | None = None) -> MoonPhase:
    t = when or datetime.now(timezone.utc)
    T = (_julian_day(t) - 2451545.0) / 36525.0
    # Sun
    M = 357.52911 + 35999.05029 * T
    L0 = 280.46646 + 36000.76983 * T
    Mr = math.radians(M)
    C = (1.914602 - 0.004817 * T) * math.sin(Mr) + 0.019993 * math.sin(2 * Mr) + 0.000289 * math.sin(3 * Mr)
    lon_sun = L0 + C
    e = 0.016708634 - 0.000042037 * T
    nu = Mr + math.radians(C)
    r_sun_km = 1.000001018 * (1 - e * e) / (1 + e * math.cos(nu)) * AU_KM
    # Moon (largest periodic terms)
    Lp = 218.3164477 + 481267.88123421 * T
    D = math.radians(297.8501921 + 445267.1114034 * T)
    Mp = math.radians(134.9633964 + 477198.8675055 * T)
    F = math.radians(93.2720950 + 483202.0175233 * T)
    lon_moon = Lp + (6.288774 * math.sin(Mp) + 1.274027 * math.sin(2 * D - Mp) + 0.658314 * math.sin(2 * D)
                     + 0.213618 * math.sin(2 * Mp) - 0.185116 * math.sin(Mr) - 0.114332 * math.sin(2 * F)
                     + 0.058793 * math.sin(2 * D - 2 * Mp) + 0.057066 * math.sin(2 * D - Mr - Mp)
                     + 0.053322 * math.sin(2 * D + Mp) + 0.045758 * math.sin(2 * D - Mr))
    lat_moon = (5.128122 * math.sin(F) + 0.280602 * math.sin(Mp + F) + 0.277693 * math.sin(Mp - F)
                + 0.173237 * math.sin(2 * D - F) + 0.055413 * math.sin(2 * D - Mp + F)
                + 0.046271 * math.sin(2 * D - Mp - F))
    dist_km = 385000.56 - (20905.355 * math.cos(Mp) + 3699.111 * math.cos(2 * D - Mp)
                           + 2955.968 * math.cos(2 * D) + 569.925 * math.cos(2 * Mp))
    eps = 23.439291 - 0.0130042 * T
    a_s, d_s = _radec(lon_sun, 0.0, eps)
    a_m, d_m = _radec(lon_moon, lat_moon, eps)
    # elongation and phase angle
    cos_psi = math.sin(d_s) * math.sin(d_m) + math.cos(d_s) * math.cos(d_m) * math.cos(a_s - a_m)
    psi = math.acos(max(-1.0, min(1.0, cos_psi)))
    i = math.atan2(r_sun_km * math.sin(psi), dist_km - r_sun_km * math.cos(psi))
    k = (1 + math.cos(i)) / 2
    chi = math.atan2(math.cos(d_s) * math.sin(a_s - a_m),
                     math.sin(d_s) * math.cos(d_m) - math.cos(d_s) * math.sin(d_m) * math.cos(a_s - a_m))
    waxing = math.sin(math.radians(lon_moon - lon_sun)) > 0  # Moon east of the Sun
    diam = 2 * math.degrees(math.asin(MOON_RADIUS_KM / dist_km)) * 3600
    return MoonPhase(k, math.degrees(i), math.degrees(chi) % 360, diam, waxing)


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
