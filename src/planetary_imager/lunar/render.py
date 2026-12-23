"""Render the Moon as it looks at a moment: LRO albedo, terrain slopes from LOLA, lit by the real Sun
(Lommel-Seeliger, the usual law for the Moon), seen from the observer with the libration of the moment.

Cast shadows are not modelled: near the terminator a crater shows its sunlit and its shaded wall but not
the long shadow it throws. Enough to recognise the terrain, not a photorealistic picture.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .ephemeris import MoonView, selen_vector
from .maps import LON_MAX, LunarMaps


def shade(view: MoonView, maps: LunarMaps, east: np.ndarray, north: np.ndarray) -> np.ndarray:
    """Brightness at sky offsets east / north (arcsec from the Moon's centre); 0 off the disk."""
    # (float32 and plain components throughout: this is most of the time of a plate solve's rendering)
    f = np.float32
    pr, lr, br = math.radians(view.p), math.radians(view.l), math.radians(view.b)
    cp, sp, cl, sl, cb, sb = (f(v) for v in (math.cos(pr), math.sin(pr), math.cos(lr), math.sin(lr),
                                             math.cos(br), math.sin(br)))
    ir = f(1.0 / view.radius_arcsec)
    e, n = np.asarray(east, f) * ir, np.asarray(north, f) * ir
    # as ephemeris.sky_to_body: (xp, yp, zp) toward increasing longitude, the Moon's north, the observer
    xp = n * sp - e * cp
    yp = e * sp + n * cp
    r2 = xp * xp + yp * yp
    on = r2 < 1.0
    zp = np.sqrt(np.maximum(f(1.0) - r2, f(0.0)))
    # ephemeris.near_to_far (its c is 1 here: 17 m at most)
    near = f(view.nearness)
    s = f(1.0) - near * zp
    xp, yp, zp = xp * s, yp * s, zp + near * r2
    xr = zp * cb - yp * sb  # toward the meridian facing the observer
    uz = np.clip(yp * cb + zp * sb, f(-1.0), f(1.0))  # (ux, uy, uz): the surface point, body frame
    ux = xr * cl - xp * sl
    uy = xr * sl + xp * cl
    # map pixels (LunarMaps.to_px; no wrap-around: the longitude is within 90 deg of the libration's but
    # for a sliver past a pole, where the maps end either way)
    k = f(math.degrees(1.0) * maps.ppd)
    mx = np.arctan2(xp, xr) * k + f((view.l + LON_MAX) * maps.ppd - 0.5)
    my = np.arcsin(uz) * -k + f(90.0 * maps.ppd - 0.5)
    a = cv2.remap(maps.albedo, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    se = cv2.remap(maps.slope_e, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    sn = cv2.remap(maps.slope_n, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    np.clip(se, f(-1.5), f(1.5), out=se)
    np.clip(sn, f(-1.5), f(1.5), out=sn)
    cla = np.sqrt(np.maximum(f(1.0) - uz * uz, f(1e-12)))

    def toward(v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """v . up, and v . (the terrain's normal, not normalised: up - se * east - sn * north)."""
        v0, v1, v2 = (f(x) for x in v)
        h = ux * v0 + uy * v1
        up = h + uz * v2
        return up, up - se * ((ux * v1 - uy * v0) / cla) - sn * (cla * v2 - uz * h / cla)

    up_s, mu0 = toward(view.sun_vector())
    _, mu = toward(view.observer_vector())
    np.maximum(mu0, f(0.0), out=mu0)
    # (the normal's length cancels in mu0 / (mu0 + mu); only the floor of mu needs it)
    np.maximum(mu, f(1e-3) * np.sqrt(se * se + sn * sn + f(1.0)), out=mu)
    out = a * mu0 / (mu0 + mu)
    # (the terminator itself follows the sphere: no light past it)
    out[~((mu0 > 0) & (up_s > f(-0.01)) & on)] = 0.0
    return out


def render(view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray, centre: tuple[float, float],
           shape: tuple[int, int], chunk: int = 64) -> np.ndarray:
    """An image (h, w) of the Moon: pixel (x, y) shows the sky at px_to_sky @ (x - cx, y - cy) arcsec
    (east, north) from the Moon's centre."""
    h, w = shape
    m = np.asarray(px_to_sky, np.float64)
    out = np.zeros((h, w), np.float32)
    # only rows / columns that can touch the disk
    r = view.radius_arcsec
    inv = np.linalg.inv(m)
    ext = np.abs(inv) @ np.array([r, r]) * 1.01  # bounding box of the disk in pixels
    y0, y1 = max(0, int(centre[1] - ext[1]) - 1), min(h, int(centre[1] + ext[1]) + 2)
    x0, x1 = max(0, int(centre[0] - ext[0]) - 1), min(w, int(centre[0] + ext[0]) + 2)
    if y1 <= y0 or x1 <= x0:
        return out
    m = m.astype(np.float32)
    xs = np.arange(x0, x1, dtype=np.float32) - np.float32(centre[0])
    for ya in range(y0, y1, chunk):  # (small chunks: the work stays in the processor's cache)
        yb = min(y1, ya + chunk)
        ys = (np.arange(ya, yb, dtype=np.float32) - np.float32(centre[1]))[:, None]
        out[ya:yb, x0:x1] = shade(view, maps, m[0, 0] * xs + m[0, 1] * ys, m[1, 0] * xs + m[1, 1] * ys)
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
