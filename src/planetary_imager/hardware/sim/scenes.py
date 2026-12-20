"""Scenes for the simulator.

Each scene is an image (float32, BGR or gray) plus its angular scale in arcsec/px; the target centre is the
image centre, north is up (row 0) and east to the right. The planets and the Sun are drawn as they look at the
simulated moment (bodies.render: phase, axis, Jupiter's Great Red Spot and moons, Saturn's rings, today's
sunspots), the Moon from NASA's maps (or a made-up one until they are downloaded), and a star for collimation.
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
    # small disks outside the image (a planet's moons): (east, north, radius) arcsec from the centre, radiance
    points: tuple = ()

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


# the planets and the Sun as they look at the simulated moment (bodies.render): electrons / s at radiance 1
BODY_FLUX = {"jupiter": 1.3e6, "saturn": 0.9e6, "mars": 1.0e6, "venus": 2.5e6, "mercury": 1.5e6,
             "uranus": 0.5e6, "neptune": 0.35e6, "sun": 1.5e6}
BODIES = tuple(BODY_FLUX)
SCENE_PX = 1100  # the planets' scenes are about this wide (px)
SUN_N = 3000  # the Sun's scene, as the Moon's


def _granulation(n: int) -> np.ndarray:
    """The Sun's granules and faculae, fixed on the scene (texture for focusing and surface tracking)."""
    return 0.035 * _noise((n, n), 7, 61, base=48, persistence=0.65)


_GRANULES: dict[int, np.ndarray] = {}


def body_scene(bv, sats, grs_l2: float, sun_data=None) -> Scene:
    """A planet (or the Sun) as seen in `bv` (bodies.ephemeris.BodyView): north up, east to the right,
    moons and their shadows included."""
    from ...bodies.render import moon_radiance, render
    from ...bodies.textures import RING_OUTER

    key = bv.body.key
    diam = bv.diameter_arcsec
    if key == "sun":
        n = SUN_N
        scale = diam * 1.04 / n
    else:
        ext = 2 * bv.radius_arcsec * (RING_OUTER * 1.06 if key == "saturn" else 1.12)
        scale = max(ext / SCENE_PX, 0.02)
        n = int(math.ceil(ext / scale)) | 1
    img = render(bv, np.array([[scale, 0.0], [0.0, -scale]]), ((n - 1) / 2, (n - 1) / 2), (n, n), sats=sats,
                 grs_l2=grs_l2, draw_moons=True, sun=sun_data)
    if key == "sun":
        if n not in _GRANULES:
            _GRANULES[n] = _granulation(n)
        img *= (1.0 + _GRANULES[n])[..., None] * (img[..., 2:3] > 0)
    # the moons beyond the image: drawn by the simulator's camera as small disks (Callisto is 26 radii out)
    half = (n - 1) / 2 * scale
    r = bv.radius_arcsec
    points = tuple((float(s.pos[0]) * r, float(s.pos[1]) * r, s.radius * r, moon_radiance(s)) for s in sats or ()
                   if not s.occulted and max(abs(s.pos[0]), abs(s.pos[1])) * r > half)
    return Scene(key, np.clip(img, 0, 1).astype(np.float32), scale, BODY_FLUX[key], diam, points)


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


def star() -> Scene:
    return Scene("star", np.zeros((1, 1), np.float32), 1.0, 4.0e7, 0.0)


# what the Simulator tab offers: the Sun, the Moon and the planets as at the simulated moment, and a star
SCENE_NAMES = ("jupiter", "saturn", "mars", "venus", "mercury", "uranus", "neptune", "moon", "sun", "star")
