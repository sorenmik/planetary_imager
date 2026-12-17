"""Render the Moon as it looks at a moment: LRO albedo, terrain slopes from LOLA, lit by the real Sun
(Lommel-Seeliger, the usual law for the Moon), seen from the observer with the libration of the moment.

Cast shadows are not modelled: near the terminator a crater shows its sunlit and its shaded wall but not
the long shadow it throws. Enough to recognise the terrain, not a photorealistic picture.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .ephemeris import MoonView, selen_vector, sky_to_body
from .maps import LunarMaps


def shade(view: MoonView, maps: LunarMaps, east: np.ndarray, north: np.ndarray) -> np.ndarray:
    """Brightness at sky offsets east / north (arcsec from the Moon's centre); 0 off the disk."""
    r = view.radius_arcsec
    lat, lon, on = sky_to_body(east / r, north / r, view.l, view.b, view.p)
    mx, my = maps.to_px(lat, lon)
    mx, my = mx.astype(np.float32), my.astype(np.float32)
    a = cv2.remap(maps.albedo, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    se = cv2.remap(maps.slope_e, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    sn = cv2.remap(maps.slope_n, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    la, lo = np.radians(lat).astype(np.float32), np.radians(lon).astype(np.float32)
    cla, sla, clo, slo = np.cos(la), np.sin(la), np.cos(lo), np.sin(lo)
    up = np.stack([cla * clo, cla * slo, sla], axis=-1)
    e_hat = np.stack([-slo, clo, np.zeros_like(slo)], axis=-1)
    n_hat = np.stack([-sla * clo, -sla * slo, cla], axis=-1)
    se, sn = np.clip(se, -1.5, 1.5)[..., None], np.clip(sn, -1.5, 1.5)[..., None]
    nrm = up - se * e_hat - sn * n_hat
    nrm /= np.linalg.norm(nrm, axis=-1, keepdims=True)
    s = view.sun_vector().astype(np.float32)
    o = view.observer_vector().astype(np.float32)
    mu0 = np.clip(nrm @ s, 0.0, None)
    mu = np.clip(nrm @ o, 1e-3, None)
    sphere_lit = up @ s > -0.01  # (the terminator itself follows the sphere: no light past it)
    out = np.where((mu0 > 0) & sphere_lit & on, a * mu0 / (mu0 + mu), 0.0)
    return out.astype(np.float32)


def render(view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray, centre: tuple[float, float],
           shape: tuple[int, int], chunk: int = 256) -> np.ndarray:
    """An image (h, w) of the Moon: pixel (x, y) shows the sky at px_to_sky @ (x - cx, y - cy) arcsec
    (east, north) from the Moon's centre."""
    h, w = shape
    m = np.asarray(px_to_sky, np.float64)
    out = np.zeros((h, w), np.float32)
    xs = np.arange(w, dtype=np.float32) - np.float32(centre[0])
    # only rows / columns that can touch the disk
    r = view.radius_arcsec
    inv = np.linalg.inv(m)
    ext = np.abs(inv) @ np.array([r, r]) * 1.01  # bounding box of the disk in pixels
    y0, y1 = max(0, int(centre[1] - ext[1]) - 1), min(h, int(centre[1] + ext[1]) + 2)
    x0, x1 = max(0, int(centre[0] - ext[0]) - 1), min(w, int(centre[0] + ext[0]) + 2)
    if y1 <= y0 or x1 <= x0:
        return out
    xs = xs[x0:x1]
    for ya in range(y0, y1, chunk):
        yb = min(y1, ya + chunk)
        ys = np.arange(ya, yb, dtype=np.float32) - np.float32(centre[1])
        gx, gy = np.meshgrid(xs, ys)
        east = (m[0, 0] * gx + m[0, 1] * gy).astype(np.float32)
        north = (m[1, 0] * gx + m[1, 1] * gy).astype(np.float32)
        out[ya:yb, x0:x1] = shade(view, maps, east, north)
    return out


def lit_fraction_check(view: MoonView) -> float:
    """Lit fraction of the disk implied by the view's Sun (for tests)."""
    return (1 + float(selen_vector(view.sun_b, view.sun_l) @ view.observer_vector())) / 2


def scale_for(view: MoonView, km_per_px: float) -> float:
    """Arcsec per pixel for a given ground resolution at the disk centre."""
    return km_per_px / view.km_per_arcsec


def north_up(arcsec_per_px: float, mirror: bool = False) -> np.ndarray:
    """px_to_sky for a north-up, east-left image (x right, y down); mirror: east right."""
    return np.array([[arcsec_per_px if mirror else -arcsec_per_px, 0.0], [0.0, -arcsec_per_px]])


def rotation(deg: float) -> np.ndarray:
    t = math.radians(deg)
    return np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
