"""Procedural, deterministic scenes for the simulator.

Each scene is an image (float32, BGR or gray) plus its angular scale in arcsec/px;
the target centre is the image centre, north is up (row 0).
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import math

import cv2
import numpy as np


@dataclass
class Scene:
    name: str
    image: np.ndarray  # float32, HxW or HxWx3 (BGR), radiance 0..1
    arcsec_per_px: float
    flux: float  # electrons / s for radiance 1 at unit QE
    diameter_arcsec: float  # nominal object size

    @property
    def is_point(self) -> bool:
        return self.name == "star"


def _noise(shape: tuple[int, int], octaves: int, seed: int, base: int = 4, persistence: float = 0.55) -> np.ndarray:
    rng = np.random.default_rng(seed)
    h, w = shape
    out = np.zeros(shape, np.float32)
    amp, total = 1.0, 0.0
    for o in range(octaves):
        n = base * 2**o
        small = rng.standard_normal((max(2, n * h // max(h, w)), max(2, n * w // max(h, w)))).astype(np.float32)
        out += amp * cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)
        total += amp
        amp *= persistence
    out /= total
    return out


def _disk_coords(n: int, radius_px: float, flattening: float = 0.0):
    y, x = np.mgrid[0:n, 0:n].astype(np.float32)
    c = (n - 1) / 2
    xn = (x - c) / radius_px
    yn = (y - c) / (radius_px * (1 - flattening))
    r2 = xn**2 + yn**2
    return xn, yn, r2


def _edge_alpha(r2: np.ndarray, radius_px: float) -> np.ndarray:
    r = np.sqrt(r2)
    return np.clip((1 - r) * radius_px + 0.5, 0, 1).astype(np.float32)


@lru_cache(maxsize=None)
def jupiter() -> Scene:
    n, scale, diam = 1200, 0.06, 45.0
    rad = diam / 2 / scale
    xn, yn, r2 = _disk_coords(n, rad, 0.065)
    inside = r2 < 1
    mu = np.sqrt(np.clip(1 - r2, 0, 1))
    lat = yn
    turb = _noise((n, n), 6, 11, base=6)
    band = (
        0.5
        + 0.22 * np.sin(lat * 9.5 + 0.6 * turb + 0.3)
        + 0.10 * np.sin(lat * 23 + 1.2 * turb)
        + 0.05 * _noise((n, n), 7, 12, base=16)
    )
    band = np.clip(band, 0, 1)
    # colours: light zones cream, belts brown (BGR)
    zone = np.array([0.80, 0.92, 0.98], np.float32)
    belt = np.array([0.35, 0.50, 0.68], np.float32)
    img = belt + (zone - belt) * band[..., None]
    # Great red spot
    gx, gy = xn - 0.35, yn - 0.38
    grs = np.exp(-((gx / 0.16) ** 2 + (gy / 0.08) ** 2))
    img = img * (1 - 0.6 * grs[..., None]) + 0.6 * grs[..., None] * np.array([0.35, 0.45, 0.85], np.float32)
    img *= (0.25 + 0.75 * mu**0.6)[..., None]
    img *= _edge_alpha(r2, rad)[..., None]
    img[~inside] *= 0
    return Scene("jupiter", img.astype(np.float32), scale, 1.3e6, diam)


@lru_cache(maxsize=None)
def saturn() -> Scene:
    n, scale, globe = 1200, 0.05, 18.0
    rad = globe / 2 / scale
    xn, yn, r2 = _disk_coords(n, rad, 0.098)
    mu = np.sqrt(np.clip(1 - r2, 0, 1))
    turb = _noise((n, n), 5, 21, base=6)
    band = np.clip(0.6 + 0.15 * np.sin(yn * 12 + 0.4 * turb), 0, 1)
    body = np.array([0.55, 0.78, 0.92], np.float32) * (band * (0.3 + 0.7 * mu**0.5))[..., None]
    body *= _edge_alpha(r2, rad)[..., None]
    # rings (tilt ~ 20 deg)
    y, x = np.mgrid[0:n, 0:n].astype(np.float32)
    c = (n - 1) / 2
    tilt = np.sin(np.radians(20))
    rx = (x - c) / rad
    ry = (y - c) / (rad * tilt)
    rr = np.sqrt(rx**2 + ry**2)
    ring = np.zeros_like(rr)
    ring += ((rr > 1.24) & (rr < 1.53)) * 0.35  # C/B
    ring += ((rr > 1.53) & (rr < 1.95)) * 0.85  # B
    ring += ((rr > 2.03) & (rr < 2.27)) * 0.6  # A (Cassini gap 1.95-2.03)
    ring = cv2.GaussianBlur(ring, (0, 0), 1.0)
    ring_col = np.array([0.6, 0.78, 0.88], np.float32) * ring[..., None]
    # globe occludes rings behind (upper half, ry<0), rings occlude globe in front
    behind = (ry < 0) & (r2 < 1)
    ring_col[behind] = 0
    front = (ry >= 0) & (ring > 0.05)
    img = body.copy()
    img[front] = 0
    img += ring_col
    return Scene("saturn", img.astype(np.float32), scale, 0.7e6, 42.0)


@lru_cache(maxsize=None)
def mars() -> Scene:
    n, scale, diam = 800, 0.04, 16.0
    rad = diam / 2 / scale
    xn, yn, r2 = _disk_coords(n, rad)
    mu = np.sqrt(np.clip(1 - r2, 0, 1))
    marks = _noise((n, n), 6, 31, base=5)
    albedo = np.clip(0.75 + 0.25 * np.tanh(marks * 2.5), 0.35, 1)
    img = np.array([0.30, 0.48, 0.90], np.float32) * albedo[..., None]
    cap = np.exp(-(((yn + 0.92) / 0.12) ** 2)) * (np.abs(xn) < 0.45)
    img = img * (1 - cap[..., None]) + cap[..., None] * np.array([0.95, 0.97, 0.98], np.float32)
    img *= (0.45 + 0.55 * mu**0.4)[..., None]
    img *= _edge_alpha(r2, rad)[..., None]
    return Scene("mars", img.astype(np.float32), scale, 0.9e6, diam)


MOON_N = 3000  # scene size (px); the disk fills 1/1.04 of it


@lru_cache(maxsize=1)
def _moon_surface() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Albedo and height slopes of the simulated Moon (the slow part, independent of the phase)."""
    n = MOON_N
    maria = _noise((n, n), 4, 41, base=3, persistence=0.6)
    mare = cv2.GaussianBlur((maria > 0.12).astype(np.float32), (0, 0), 10)
    albedo = 0.78 - 0.32 * mare + 0.05 * _noise((n, n), 8, 42, base=8, persistence=0.7)
    # height field: crater = parabolic bowl + raised rim; small craters dominate (power law)
    hgt = 1.5 * _noise((n, n), 8, 44, base=12, persistence=0.7)
    rng = np.random.default_rng(43)
    ncr = 9000
    radii = np.clip(1.5 * (1 - rng.uniform(0, 1, ncr)) ** (-1 / 1.7), 1.5, 120).astype(np.float32)
    radii[mare[(rng.uniform(0, n - 1, ncr)).astype(int), (rng.uniform(0, n - 1, ncr)).astype(int)] > 0.5] *= 0.6
    for r in radii:
        cx, cy = rng.uniform(0, n), rng.uniform(0, n)
        ext = int(r * 1.8) + 2
        x0, x1 = max(0, int(cx) - ext), min(n, int(cx) + ext)
        y0, y1 = max(0, int(cy) - ext), min(n, int(cy) + ext)
        if x1 <= x0 or y1 <= y0:
            continue
        yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / r
        prof = np.where(d < 1, 0.45 * r * (d * d - 1), 0) + 0.12 * r * np.exp(-(((d - 1) / 0.22) ** 2))
        hgt[y0:y1, x0:x1] = np.where(d < 1, np.minimum(hgt[y0:y1, x0:x1], 0) * 0.3 + prof, hgt[y0:y1, x0:x1] + prof)
        if r > 6:  # bright ejecta / rim albedo
            albedo[y0:y1, x0:x1] += 0.06 * np.exp(-(((d - 1.05) / 0.3) ** 2))
    gx = cv2.Sobel(hgt, cv2.CV_32F, 1, 0, ksize=3) / 8
    gy = cv2.Sobel(hgt, cv2.CV_32F, 0, 1, ksize=3) / 8
    return albedo, gx, gy


@lru_cache(maxsize=4)
def moon(phase_illum: float = 0.85, limb_pa_deg: float = 90.0, diam: float = 1866.0) -> Scene:
    """Gray moon with height-field craters. Lit fraction ``phase_illum``; the bright limb at position angle
    ``limb_pa_deg`` (north through east; the scene has north up and east to the right)."""
    n = MOON_N
    scale = diam * 1.04 / n  # ~0.65"/px
    rad = diam / 2 / scale
    xn, yn, r2 = _disk_coords(n, rad)
    inside = r2 < 1
    albedo, gx, gy = _moon_surface()
    # coordinates turned so +xr points to the bright limb (image y is down = south)
    ca, sa = math.cos(math.radians(limb_pa_deg)), math.sin(math.radians(limb_pa_deg))
    xr = xn * sa - yn * ca
    yr = xn * ca + yn * sa
    g_r = gx * sa - gy * ca  # height slope towards the Sun
    # sun elevation varies across the disk -> low near the terminator
    xt = 1 - 2 * phase_illum
    elev = np.clip((xr - xt * np.sqrt(np.clip(1 - yr**2, 0, 1))) * 1.2, 0.04, 1.2)
    sx, sz = np.cos(elev), np.sin(elev)
    lam = (-g_r * sx + sz) / np.sqrt(1 + gx**2 + gy**2)
    img = albedo * np.clip(lam, 0, None) / np.maximum(sz, 0.3)
    img = cv2.GaussianBlur(img.astype(np.float32), (0, 0), 0.6)
    lit = np.clip((xr - xt * np.sqrt(np.clip(1 - yr**2, 0, 1))) * 30, 0, 1)
    img *= lit * _edge_alpha(r2, rad)
    img[~inside] = 0
    return Scene("moon", np.clip(img * 0.8, 0, 1).astype(np.float32), scale, 1.5e6, diam)


def real_moon(view, maps) -> Scene:
    """The real Moon (NASA LRO maps) as seen in `view` (lunar.ephemeris.MoonView): libration, axis angle and
    lighting of the moment. North up, east to the right, like the other scenes."""
    from ...lunar.render import render

    diam = 2 * view.radius_arcsec
    n = MOON_N
    scale = diam * 1.04 / n
    img = render(view, maps, np.array([[scale, 0.0], [0.0, -scale]]), ((n - 1) / 2, (n - 1) / 2), (n, n))
    top = float(np.percentile(img[img > 0], 99.0)) if np.any(img > 0) else 1.0
    img = cv2.GaussianBlur(img, (0, 0), 0.6) * (0.95 / max(top, 1e-6))
    return Scene("moon", np.clip(img, 0, 1).astype(np.float32), scale, 1.5e6, diam)


SCENES = {"jupiter": jupiter, "saturn": saturn, "mars": mars, "moon": moon}


def get_scene(name: str) -> Scene:
    if name == "star":
        return Scene("star", np.zeros((1, 1), np.float32), 1.0, 4.0e7, 0.0)
    return SCENES[name]()
