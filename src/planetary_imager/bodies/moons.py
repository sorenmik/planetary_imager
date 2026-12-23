"""Moons of the planets: where they are next to the disk, and their shadows on it.

The bright moons of Jupiter, Saturn, Uranus and Neptune: mean Keplerian orbits with turning nodes and apsides,
fitted to JPL Horizons positions over 2022-2034 (scripts/fit_satellite_orbits.py writes data/satellites.json).
Io's and Europa's pericentres turn with their pull on each other, so the ellipse takes that in too. Jupiter's
moons are within 0.03 radii of Jupiter (their events: a minute or two, 5 at most).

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


# --------------------------------------------------------------------------- fitted orbits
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


def satellites(bv: BodyView) -> list[Satellite]:
    """The planet's bright moons for this view (none for the other bodies)."""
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


# --------------------------------------------------------------------------- events (Jupiter)
@dataclass(frozen=True)
class Event:
    when: datetime
    moon: str
    what: str  # "transit starts", "shadow ends", ...


_STATES = (("transit", "transit"), ("shadow", "shadow transit"), ("occulted", "behind Jupiter"),
           ("eclipsed", "in Jupiter's shadow"))


def _states(t: datetime) -> dict[str, dict[str, bool]]:
    return {s.name: {"transit": s.transit, "shadow": s.shadow is not None, "occulted": s.occulted,
                     "eclipsed": s.eclipsed} for s in satellites(view("jupiter", t))}


def events(start: datetime, hours: float = 12.0, step_min: float = 4.0) -> list[Event]:
    """Transits, shadow transits, occultations and eclipses of the Galilean moons in the next `hours`: when
    the moon's (or its shadow's) centre crosses the edge. Looked for in steps, then halved down to seconds."""
    out: list[Event] = []
    prev, t0 = None, start
    for k in range(int(math.ceil(hours * 60 / step_min)) + 1):
        t = start + timedelta(minutes=k * step_min)
        now = _states(t)
        for name in now if prev is not None else ():
            for key, label in _STATES:
                if now[name][key] == prev[name][key]:
                    continue
                a, b = t0, t
                while b - a > timedelta(seconds=10):
                    m = a + (b - a) / 2
                    a, b = (a, m) if _states(m)[name][key] == now[name][key] else (m, b)
                out.append(Event(b, name, f"{label} {'starts' if now[name][key] else 'ends'}"))
        prev, t0 = now, t
    return sorted(out, key=lambda e: e.when)
