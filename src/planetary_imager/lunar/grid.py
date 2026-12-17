"""Selenographic latitude / longitude grid in an image (for the live preview's Moon overlay)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .ephemeris import MOON_RADIUS_KM
from .frame import MoonFrame

STEPS = (1.0, 2.0, 5.0, 10.0, 15.0, 30.0)  # grid spacings to choose from (degrees)
KM_PER_DEG = np.pi * MOON_RADIUS_KM / 180  # ~30.3 km


@dataclass(frozen=True)
class GridLine:
    kind: str  # "lat" (a parallel) or "lon" (a meridian)
    value: float  # degrees
    segments: list  # Nx2 arrays of image px, the parts on the visible side


def auto_step(km_per_px: float, min_px: float) -> float:
    """The finest spacing whose lines are at least min_px apart on the image (at the disk centre)."""
    deg_px = KM_PER_DEG / km_per_px
    return next((s for s in STEPS if s * deg_px >= min_px), STEPS[-1])


def _bounds(frame: MoonFrame, width: int, height: int, step: float) -> tuple[float, float, float, float]:
    """Latitude and longitude range seen in the image (whole sphere when the limb is in view)."""
    xs, ys = np.meshgrid(np.linspace(0, width - 1, 9), np.linspace(0, height - 1, 9))
    lat, lon, on = frame.selen_of(xs.ravel(), ys.ravel())
    if not np.all(on):  # the limb is in the image: anything on the visible side may be in it
        return -90.0, 90.0, -180.0, 180.0
    m = 2 * step
    lon = np.asarray(lon, float)
    if lon.max() - lon.min() > 180:  # across the 180° meridian (far side): keep it simple
        return -90.0, 90.0, -180.0, 180.0
    return (max(-90.0, lat.min() - m), min(90.0, lat.max() + m), max(-180.0, lon.min() - m),
            min(180.0, lon.max() + m))


def lines(frame: MoonFrame, width: int, height: int, step: float, samples: int = 120) -> list[GridLine]:
    """The grid lines (every `step` degrees) that cross the image, split where they go round the limb."""
    lat0, lat1, lon0, lon1 = _bounds(frame, width, height, step)
    out = []
    pad = 0.25 * max(width, height)
    for kind, values, other in (("lat", np.arange(np.ceil(lat0 / step) * step, lat1 + 1e-9, step), (lon0, lon1)),
                                ("lon", np.arange(np.ceil(lon0 / step) * step, lon1 + 1e-9, step), (lat0, lat1))):
        t = np.linspace(other[0], other[1], samples)
        for v in values:
            if kind == "lat":
                if abs(v) >= 90:
                    continue
                x, y, front = frame.px_of_selen(np.full_like(t, v), t)
            else:
                x, y, front = frame.px_of_selen(t, np.full_like(t, v))
            near = front & (x > -pad) & (x < width + pad) & (y > -pad) & (y < height + pad)
            segs, run = [], []
            for i in range(len(t)):
                if near[i]:
                    run.append((x[i], y[i]))
                elif run:
                    segs.append(np.array(run))
                    run = []
            if run:
                segs.append(np.array(run))
            segs = [s for s in segs if len(s) > 1 and _crosses(s, width, height)]
            if segs:
                out.append(GridLine(kind, float(v), segs))
    return out


def _crosses(seg: np.ndarray, width: int, height: int) -> bool:
    x0, y0 = seg.min(axis=0)
    x1, y1 = seg.max(axis=0)
    return x1 >= 0 and y1 >= 0 and x0 < width and y0 < height


def fmt(kind: str, value: float) -> str:
    v = round(value, 1)
    if v == 0:
        return "equator" if kind == "lat" else "0°"
    if kind == "lat":
        return f"{abs(v):g}°{'N' if v > 0 else 'S'}"
    return f"{abs(v):g}°{'E' if v > 0 else 'W'}"
