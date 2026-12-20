"""The bodies the Object view knows: sizes, rotation and the IAU orientation of their axes.

Rotation elements: IAU Working Group on Cartographic Coordinates and Rotational Elements (Archinal et al.
2018, "Report of the IAU WGCCRE: 2015"), the main terms. They give the direction of the north pole (alpha0,
delta0 in ICRF, degrees) and the angle W of the prime meridian (degrees), with d = days and T = Julian
centuries of 36525 days from J2000.0 (TDB). Jupiter's Systems I and II (cloud rotation of the equatorial and
the other latitudes) are the traditional ones used by WinJUPOS and the BAA.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

AU_KM = 149_597_870.7


@dataclass(frozen=True)
class Body:
    key: str  # "jupiter"
    name: str  # "Jupiter"
    radius_km: float  # equatorial
    polar_km: float
    kind: str  # "planet" | "sun" | "moon"
    pole: Callable[[float], tuple[float, float]]  # T -> (alpha0, delta0) degrees
    w: Callable[[float], float]  # d -> W degrees
    rotation: str  # how the rotation is described in the info, e.g. "9 h 55 m 30 s (System III)"
    surface: bool  # the frame is full of surface at typical focal lengths (Moon, Sun) -> Object: Surface

    @property
    def flattening(self) -> float:
        return 1.0 - self.polar_km / self.radius_km

    @property
    def prograde(self) -> bool:
        return self.w_rate() > 0  # W grows with time

    def w_rate(self) -> float:
        """Rotation of the prime meridian, degrees per day (negative: retrograde)."""
        return (self.w(10.0) - self.w(0.0)) / 10.0


def _const(a: float, d: float):
    return lambda T: (a, d)


def _neptune_pole(T: float) -> tuple[float, float]:
    n = math.radians(357.85 + 52.316 * T)
    return 299.36 + 0.70 * math.sin(n), 43.46 - 0.51 * math.cos(n)


def _neptune_w(d: float) -> float:
    n = math.radians(357.85 + 52.316 * d / 36525.0)
    return 249.978 + 541.1397757 * d - 0.48 * math.sin(n)


BODIES: dict[str, Body] = {b.key: b for b in (
    Body("sun", "Sun", 695_700.0, 695_700.0, "sun", _const(286.13, 63.87), lambda d: 84.176 + 14.1844000 * d,
         "25.4 days (Carrington; the equator turns in about 25 days, the poles in about 34)", True),
    Body("moon", "Moon", 1737.4, 1737.4, "moon", _const(269.9949, 66.5392), lambda d: 38.3213 + 13.17635815 * d,
         "27.3 days (it always turns the same face to the Earth)", True),
    Body("mercury", "Mercury", 2440.53, 2438.26, "planet", lambda T: (281.0103 - 0.0328 * T, 61.4155 - 0.0049 * T),
         lambda d: 329.5988 + 6.1385108 * d, "58.6 days", False),
    Body("venus", "Venus", 6051.8, 6051.8, "planet", _const(272.76, 67.16), lambda d: 160.20 - 1.4813688 * d,
         "243 days, backwards (the clouds circle in about 4 days)", False),
    Body("mars", "Mars", 3396.19, 3376.20, "planet", lambda T: (317.68143 - 0.1061 * T, 52.88650 - 0.0609 * T),
         lambda d: 176.630 + 350.89198226 * d, "24 h 37 m 23 s", False),
    Body("jupiter", "Jupiter", 71_492.0, 66_854.0, "planet",
         lambda T: (268.056595 - 0.006499 * T, 64.495303 + 0.002413 * T), lambda d: 284.95 + 870.5360000 * d,
         "9 h 50 m 30 s (System I, equator), 9 h 55 m 41 s (System II)", False),
    Body("saturn", "Saturn", 60_268.0, 54_364.0, "planet", lambda T: (40.589 - 0.036 * T, 83.537 - 0.004 * T),
         lambda d: 38.90 + 810.7939024 * d, "10 h 39 m 22 s (System III)", False),
    Body("uranus", "Uranus", 25_559.0, 24_973.0, "planet", _const(257.311, -15.175),
         lambda d: 203.81 - 501.1600928 * d, "17 h 14 m, backwards", False),
    Body("neptune", "Neptune", 24_764.0, 24_341.0, "planet", _neptune_pole, _neptune_w, "16 h 6 m", False),
)}

# the order of the Capture tab's Object list
ORDER = ("sun", "moon", "mercury", "venus", "mars", "jupiter", "saturn", "uranus", "neptune")

# Jupiter's cloud systems (degrees, d = days from J2000 TDB); System III is the IAU W above
JUPITER_SYSTEM_I = (67.1, 877.900)
JUPITER_SYSTEM_II = (43.3, 870.270)


def by_name(text: str) -> Body | None:
    """The body a target name means ("Jupiter", "jup", "the moon", "Måne", "Sol"), or None."""
    t = text.strip().lower()
    if not t:
        return None
    aliases = {"luna": "moon", "måne": "moon", "månen": "moon", "lunar": "moon", "sol": "sun", "solen": "sun",
               "solar": "sun", "merkur": "mercury", "jup": "jupiter", "sat": "saturn"}
    for word in t.replace("-", " ").replace("_", " ").split():
        if word in BODIES:
            return BODIES[word]
        if word in aliases:
            return BODIES[aliases[word]]
    for key, b in BODIES.items():
        if t.startswith(key):
            return b
    return None
