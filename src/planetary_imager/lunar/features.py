"""Named lunar features (IAU / USGS Gazetteer of Planetary Nomenclature, public domain) and which of them
are in an image. This is the backend for the live label overlay.

Typical live use: solve a frame now and then (solver.solve, up to ~0.5 s, in a thread), follow the image's
shift between solves (MoonFrame.shifted, from the stabiliser's phase correlation), and ask labels() for
what to draw on each displayed frame.
"""
from __future__ import annotations

import csv
import difflib
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from .frame import MoonFrame

CSV = Path(__file__).with_name("data") / "moon_features.csv"

# Gazetteer type codes -> short kinds used for filtering and styling
KINDS = {
    "AA": "crater", "SF": "satellite crater", "ME": "mare", "OC": "mare", "LC": "lacus", "SI": "sinus",
    "PA": "palus", "MO": "mons", "DO": "dorsum", "RI": "rima", "CA": "catena", "VA": "vallis",
    "RU": "rupes", "PR": "promontorium", "PL": "planitia", "AL": "albedo", "ST": "landing site",
    "LF": "astronaut name",
}
# what an observer usually wants labelled, roughly by importance
DEFAULT_KINDS = ("mare", "lacus", "sinus", "palus", "crater", "mons", "vallis", "rupes", "rima", "dorsum",
                 "promontorium", "catena", "planitia", "landing site")


@dataclass(frozen=True)
class Feature:
    name: str
    kind: str
    lat: float
    lon: float
    diameter_km: float
    origin: str


@dataclass(frozen=True)
class Label:
    feature: Feature
    x: float  # image px
    y: float
    radius_px: float  # half the feature's size on the image
    lit: bool  # the Sun is up at the feature's centre


@lru_cache(maxsize=1)
def load() -> tuple[Feature, ...]:
    out = []
    with open(CSV, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            out.append(Feature(r["name"], KINDS.get(r["code"], r["code"].lower()), float(r["lat"]), float(r["lon"]),
                               float(r["diameter_km"]), r["origin"]))
    return tuple(out)


@lru_cache(maxsize=1)
def _arrays() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    f = load()
    return (np.array([x.lat for x in f]), np.array([x.lon for x in f]), np.array([x.diameter_km for x in f]))


def _apollo(number: int, lat: float, lon: float, lander: str) -> Feature:
    return Feature(f"Apollo {number}", "landing site", lat, lon, 1.0, f"The landing site of the lunar module {lander}")


#: The Gazetteer has only the features around them (selenographic, from the pictures of the Lunar Reconnaissance Orbiter)
APOLLO = (_apollo(11, 0.6742, 23.4731, "Eagle"), _apollo(12, -3.0124, -23.4216, "Intrepid"),
          _apollo(14, -3.6459, -17.4719, "Antares"), _apollo(15, 26.1324, 3.6333, "Falcon"),
          _apollo(16, -8.9734, 15.5011, "Orion"), _apollo(17, 20.1911, 30.7723, "Challenger"))


def find(name: str) -> Feature | None:
    """The feature with exactly this name (in small or capital letters)."""
    key = name.strip().lower()
    return next((f for f in APOLLO + load() if f.name.lower() == key), None)


def _sound(name: str) -> str:
    """A name as it sounds, roughly: Kopernikus and Copernicus are the same, and so are Tyco and Tycho."""
    s = "".join(c for c in unicodedata.normalize("NFKD", name.lower()) if c.isalnum())
    for a, b in (("sch", "sh"), ("ph", "f"), ("th", "t"), ("ch", "c"), ("ck", "c"), ("qu", "cv"), ("k", "c"), ("q", "c"),
                 ("z", "c"), ("y", "i"), ("j", "i"), ("w", "v"), ("ae", "e"), ("ai", "e"), ("oe", "e"), ("ø", "o"), ("æ", "e")):
        s = s.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", s)


@lru_cache(maxsize=1)
def _sounds() -> dict[str, Feature]:
    """The biggest feature for each sound. (Without the lettered craters: "Plato B" is not a spelling of Plato.)"""
    out: dict[str, Feature] = {}
    for f in APOLLO + tuple(sorted(load(), key=lambda f: -f.diameter_km)):
        if f.kind != "satellite crater":
            out.setdefault(_sound(f.name), f)
    return out


def guess(name: str) -> Feature | None:
    """The feature that is probably meant by a name that no feature has: spelt as in another language, or a letter wrong."""
    key, sounds = _sound(name), _sounds()
    if len(key) < 4:
        return None
    if key in sounds:
        return sounds[key]
    close = difflib.get_close_matches(key, sounds, n=1, cutoff=0.8)
    return sounds[close[0]] if close else None


def labels(frame: MoonFrame, width: int, height: int, min_px: float = 12.0, kinds=DEFAULT_KINDS,
           lit_only: bool = False, margin_px: float = 0.0) -> list[Label]:
    """Features whose centre is in the image (width x height px, the frame's pixel coordinates) and that
    are at least min_px across there, biggest first."""
    lat, lon, diam = _arrays()
    x, y, front = frame.px_of_selen(lat, lon)
    px = diam / frame.km_per_px
    ok = front & (px >= min_px) & (x >= -margin_px) & (x < width + margin_px) & (y >= -margin_px) & \
        (y < height + margin_px)
    feats = load()
    kinds = set(kinds) if kinds is not None else None
    sun = frame.view.sun_vector()
    from .ephemeris import selen_vector

    out = []
    for i in np.flatnonzero(ok):
        f = feats[i]
        if kinds is not None and f.kind not in kinds:
            continue
        lit = bool(selen_vector(f.lat, f.lon) @ sun > 0)
        if lit_only and not lit:
            continue
        out.append(Label(f, float(x[i]), float(y[i]), float(px[i]) / 2, lit))
    out.sort(key=lambda lb: -lb.feature.diameter_km)
    return out


# label groups (Moon tab): group -> kinds. Order = how they are listed.
GROUPS = {
    "maria": ("mare", "lacus", "sinus", "palus", "planitia", "albedo"),
    "craters": ("crater",),
    "satellite craters": ("satellite crater",),
    "mountains": ("mons", "promontorium"),
    "valleys": ("vallis", "rima", "dorsum", "rupes", "catena"),
    "landing sites": ("landing site", "astronaut name"),
}
DEFAULT_GROUPS = ("maria", "craters", "mountains", "valleys", "landing sites")


def kinds_of(groups) -> tuple[str, ...]:
    return tuple(k for g in groups for k in GROUPS.get(g, ()))


def group_of(kind: str) -> str:
    return next((g for g, ks in GROUPS.items() if kind in ks), "craters")


def names() -> list[str]:
    """Every feature name, for completion."""
    return [f.name for f in APOLLO + load()]


def outline(frame: MoonFrame, feature: Feature, n: int = 36) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The feature's rim as a circle on the sphere (its diameter), in the frame's px: (x, y, faces us).
    Near the limb it is seen at an angle, as an ellipse."""
    from .ephemeris import MOON_RADIUS_KM, selen_vector

    c = selen_vector(feature.lat, feature.lon)
    a = min(0.5 * feature.diameter_km / MOON_RADIUS_KM, 1.2)  # angular radius (rad)
    # two directions perpendicular to the centre on the sphere
    up = np.array([0.0, 0.0, 1.0]) if abs(c[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    u = np.cross(c, up)
    u /= np.linalg.norm(u)
    v = np.cross(c, u)
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    p = np.cos(a) * c + np.sin(a) * (np.cos(t)[:, None] * u + np.sin(t)[:, None] * v)
    lat = np.degrees(np.arcsin(np.clip(p[:, 2], -1, 1)))
    lon = np.degrees(np.arctan2(p[:, 1], p[:, 0]))
    return frame.px_of_selen(lat, lon)


def at(lat: float, lon: float) -> tuple[list[tuple[Feature, float]], tuple[Feature, float] | None]:
    """What is at a selenographic point: the named features whose rim contains it, smallest first (lettered
    satellite craters included), and the nearest feature centre. Distances in km from the centres."""
    from .ephemeris import MOON_RADIUS_KM, selen_vector

    la, lo, d = _arrays()
    if not len(d):
        return [], None
    p = selen_vector(lat, lon)
    dist = np.arccos(np.clip(selen_vector(la, lo) @ p, -1, 1)) * MOON_RADIUS_KM
    feats = load()
    inside = sorted(np.flatnonzero(dist <= d / 2), key=lambda i: d[i])
    i = int(np.argmin(dist))
    return [(feats[j], float(dist[j])) for j in inside], (feats[i], float(dist[i]))
