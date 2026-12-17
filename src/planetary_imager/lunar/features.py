"""Named lunar features (IAU / USGS Gazetteer of Planetary Nomenclature, public domain) and which of them
are in an image. This is the backend for the live label overlay.

Typical live use: solve a frame now and then (solver.solve, ~1-2 s, in a thread), follow the image's
shift between solves (MoonFrame.shifted, from the stabiliser's phase correlation), and ask labels() for
what to draw on each displayed frame.
"""
from __future__ import annotations

import csv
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


def find(name: str) -> Feature | None:
    key = name.strip().lower()
    return next((f for f in load() if f.name.lower() == key), None)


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
