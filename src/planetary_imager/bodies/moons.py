"""Moons of the planets: where they are next to the disk, and their shadows on it.

* Jupiter's Galilean moons: Meeus, "Astronomical Algorithms" ch. 44, the lower-accuracy method (the main
  mutual perturbations; a few hundredths of Jupiter's radius).
* The bright moons of Saturn, Uranus and Neptune: mean Keplerian orbits with turning nodes and apsides,
  fitted to JPL Horizons positions over 2024-2032 (scripts/fit_satellite_orbits.py writes data/satellites.json).

Positions are vectors in units of the planet's equatorial radius on the sky: (east, north, toward the
observer). From them: in front of or behind the disk, in the planet's shadow, and where a moon's shadow
falls on the planet.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..lunar.ephemeris import DELTA_T_S, julian_day
from .ephemeris import BodyView, view


@dataclass(frozen=True)
class Satellite:
    name: str
    pos: np.ndarray  # (east, north, toward observer), planet equatorial radii
    radius: float  # the moon's radius, planet equatorial radii
    magnitude: float  # at mean opposition (for drawing: brighter = bigger dot)
    transit: bool  # in front of the disk
    occulted: bool  # behind the disk
    eclipsed: bool  # in the planet's shadow
    shadow: np.ndarray | None  # (east, north) of its shadow on the visible disk, or None

    @property
    def visible(self) -> bool:
        return not (self.occulted or self.eclipsed)


# name, radius km, mean opposition magnitude
_GALILEAN = (("Io", 1821.6, 5.0), ("Europa", 1560.8, 5.3), ("Ganymede", 2634.1, 4.6), ("Callisto", 2410.3, 5.7))


def _galilean_u(jde: float) -> tuple[list[float], list[float]]:
    """Meeus 44 (lower accuracy): angles u from the inferior conjunction (toward the Earth) and the radii r
    (Jupiter equatorial radii) of the four moons."""
    d = jde - 2451545.0
    V = 172.74 + 0.00111588 * d
    M = 357.529 + 0.9856003 * d
    N = 20.020 + 0.0830853 * d + 0.329 * math.sin(math.radians(V))
    J = 66.115 + 0.9025179 * d - 0.329 * math.sin(math.radians(V))
    A = 1.915 * math.sin(math.radians(M)) + 0.020 * math.sin(math.radians(2 * M))
    B = 5.555 * math.sin(math.radians(N)) + 0.168 * math.sin(math.radians(2 * N))
    K = J + A - B
    R = 1.00014 - 0.01671 * math.cos(math.radians(M)) - 0.00014 * math.cos(math.radians(2 * M))
    r = 5.20872 - 0.25208 * math.cos(math.radians(N)) - 0.00611 * math.cos(math.radians(2 * N))
    delta = math.sqrt(r * r + R * R - 2 * r * R * math.cos(math.radians(K)))
    psi = math.degrees(math.asin(R / delta * math.sin(math.radians(K))))
    t = d - delta / 173.0
    base = psi - B
    u1 = 163.8069 + 203.4058646 * t + base
    u2 = 358.4140 + 101.2916335 * t + base
    u3 = 5.7176 + 50.2345180 * t + base
    u4 = 224.8092 + 21.4879800 * t + base
    G = math.radians(331.18 + 50.310482 * t)
    H = math.radians(87.45 + 21.569231 * t)
    s12, s23 = math.radians(2 * (u1 - u2)), math.radians(2 * (u2 - u3))
    u = [u1 + 0.473 * math.sin(s12), u2 + 1.065 * math.sin(s23), u3 + 0.165 * math.sin(G), u4 + 0.843 * math.sin(H)]
    rr = [5.9057 - 0.0244 * math.cos(s12), 9.3966 - 0.0882 * math.cos(s23), 14.9883 - 0.0216 * math.cos(G),
          26.3627 - 0.1939 * math.cos(H)]
    return u, rr


def _hit_ellipsoid(p: np.ndarray, d: np.ndarray, pole: np.ndarray, f: float) -> float | None:
    """Smallest t >= 0 where p + t d meets the planet (unit equatorial radius, flattening f along pole)."""
    k = 1.0 / (1.0 - f) - 1.0

    def sc(v):  # stretch along the pole so the ellipsoid becomes the unit sphere
        return v + k * (v @ pole) * pole

    ps, ds = sc(p), sc(d)
    a, b, c = ds @ ds, ps @ ds, ps @ ps - 1.0
    disc = b * b - a * c
    if disc < 0:
        return None
    sq = math.sqrt(disc)
    for t in ((-b - sq) / a, (-b + sq) / a):
        if t >= 0:
            return t
    return None


def _status(name: str, pos: np.ndarray, radius: float, mag: float, bv: BodyView) -> Satellite:
    pole = bv.pole_sky()
    f = bv.flattening
    toward = np.array([0.0, 0.0, 1.0])
    sun = bv.to_sky @ bv.sun_body  # direction to the Sun, sky coordinates
    in_front_disk = _hit_ellipsoid(pos, -toward, pole, f) is not None and pos[2] > 0
    behind = _hit_ellipsoid(pos, toward, pole, f) is not None
    eclipsed = _hit_ellipsoid(pos, sun, pole, f) is not None
    shadow = None
    t = _hit_ellipsoid(pos, -sun, pole, f)
    if t is not None:
        q = pos - t * sun  # where the shadow falls on the planet
        normal = q + ((1.0 / (1.0 - f)) ** 2 - 1.0) * (q @ pole) * pole
        if normal @ toward > 0:  # on the side facing us
            shadow = q[:2].copy()
    return Satellite(name, pos, radius, mag, in_front_disk, behind and not in_front_disk, eclipsed, shadow)


def galilean(bv: BodyView) -> list[Satellite]:
    """Io, Europa, Ganymede and Callisto for this view of Jupiter."""
    jde = julian_day(bv.when) + DELTA_T_S / 86400.0
    u, rr = _galilean_u(jde)
    pole = bv.pole_sky()
    toward = np.array([0.0, 0.0, 1.0])
    a = toward - (toward @ pole) * pole
    a /= np.linalg.norm(a)
    b = np.cross(a, pole)  # u = 90: west of the planet (checked against JPL Horizons; the sky frame is left-handed)
    out = []
    for (name, rad_km, mag), ui, ri in zip(_GALILEAN, u, rr):
        ur = math.radians(ui)
        pos = ri * (math.cos(ur) * a + math.sin(ur) * b)
        out.append(_status(name, pos, rad_km / bv.body.radius_km, mag, bv))
    return out


# --------------------------------------------------------------------------- fitted orbits (other planets)
DATA = Path(__file__).with_name("data") / "satellites.json"


@lru_cache(maxsize=1)
def _fitted() -> dict:
    try:
        return json.loads(DATA.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _kepler_pos(el: dict, jde: float) -> np.ndarray:
    """Planet-centred ICRF position (km) from a fitted orbit: a, e, i, node, peri (argument), mean anomaly
    and their rates (degrees, degrees per day)."""
    dt = jde - el["epoch"]
    a, e = el["a"], el["e"]
    i = math.radians(el["i"])
    om = math.radians(el["node"] + el["node_rate"] * dt)
    w = math.radians(el["peri"] + el["peri_rate"] * dt)
    m = math.radians((el["m0"] + el["n"] * dt) % 360.0)
    ea = m
    for _ in range(10):
        ea -= (ea - e * math.sin(ea) - m) / (1 - e * math.cos(ea))
    xp, yp = a * (math.cos(ea) - e), a * math.sqrt(1 - e * e) * math.sin(ea)
    cw, sw, co, so, ci, si = math.cos(w), math.sin(w), math.cos(om), math.sin(om), math.cos(i), math.sin(i)
    # the orbit's own frame: "i" and "node" are against the plane given by the fit's pole (the planet's
    # equator or the Laplace plane), then turned into ICRF
    v = np.array([(cw * co - sw * so * ci) * xp + (-sw * co - cw * so * ci) * yp,
                  (cw * so + sw * co * ci) * xp + (-sw * so + cw * co * ci) * yp,
                  (sw * si) * xp + (cw * si) * yp])
    return np.array(el["frame"]).T @ v


def fitted(bv: BodyView) -> list[Satellite]:
    """The fitted moons of Saturn, Uranus or Neptune for this view."""
    sats = _fitted().get(bv.body.key, [])
    if not sats:
        return []
    jde = julian_day(bv.when) + DELTA_T_S / 86400.0 - bv.light_time_s / 86400.0
    # ICRF -> sky: the columns of to_sky are the body axes; rebuild the ICRF -> sky matrix from the view
    from .ephemeris import body_rotation

    rot = body_rotation(bv.body, jde)
    icrf_to_sky = bv.to_sky @ rot
    out = []
    for el in sats:
        pos = icrf_to_sky @ _kepler_pos(el, jde) / bv.body.radius_km
        out.append(_status(el["name"], pos, el["radius_km"] / bv.body.radius_km, el["mag"], bv))
    return out


def satellites(bv: BodyView) -> list[Satellite]:
    if bv.body.key == "jupiter":
        return galilean(bv)
    if bv.body.key in ("saturn", "uranus", "neptune"):
        return fitted(bv)
    return []


# --------------------------------------------------------------------------- events (Jupiter)
@dataclass(frozen=True)
class Event:
    when: datetime
    moon: str
    what: str  # "transit starts", "shadow ends", ...


_STATES = (("transit", "transit"), ("shadow", "shadow transit"), ("occulted", "behind Jupiter"),
           ("eclipsed", "in Jupiter's shadow"))


def events(start: datetime, hours: float = 12.0, step_min: float = 2.0) -> list[Event]:
    """Transits, shadow transits, occultations and eclipses of the Galilean moons in the next `hours`
    (their starts and ends, to about the step)."""
    out: list[Event] = []
    prev = None
    n = int(hours * 60 / step_min) + 1
    for k in range(n):
        t = start + timedelta(minutes=k * step_min)
        bv = view("jupiter", t)
        now = {s.name: {"transit": s.transit, "shadow": s.shadow is not None, "occulted": s.occulted,
                        "eclipsed": s.eclipsed} for s in galilean(bv)}
        if prev is not None:
            for name, st in now.items():
                for key, label in _STATES:
                    if st[key] != prev[name][key]:
                        out.append(Event(t, name, f"{label} {'starts' if st[key] else 'ends'}"))
        prev = now
    return out
