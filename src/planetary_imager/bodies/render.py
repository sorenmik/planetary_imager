"""Draw a body as it looks now, turned and mirrored like the camera's image.

render() takes a BodyView, the camera's pixel -> sky mapping (px_to_sky, arcsec per pixel, the same
convention as lunar.render) and the place of the centre, and ray-traces the flattened globe: each pixel's
point on the surface gives the map colour (textures.py), lit by the Sun (Minnaert's law, so the phase and
the darker limb come out right). Saturn gets its rings, with the globe's shadow on them and theirs on the
globe; moons cast their shadows and can be drawn as small disks. The Moon uses the NASA maps (lunar.render),
the Sun today's SDO image (sun_data.py), re-projected for the Sun's rotation since it was taken.
"""
from __future__ import annotations

import math
from datetime import datetime

import cv2
import numpy as np

from . import textures
from .ephemeris import BodyView, view as body_view
from .moons import Satellite

# Minnaert exponents (1 = Lambert; lower: flatter, as the cloud tops of the gas giants)
_MINNAERT = {"mercury": 0.65, "venus": 0.62, "mars": 0.80, "jupiter": 0.88, "saturn": 0.90, "uranus": 0.90,
             "neptune": 0.90}
SUN_LIMB_DARKENING = 0.62  # I(mu) = 1 - u (1 - mu), white light


def texture_for(bv: BodyView, grs_l2: float) -> tuple[np.ndarray | None, float]:
    """(map, longitude offset): the map and what to add to the view's longitudes to index it."""
    key = bv.body.key
    if key == "jupiter":
        cm1, cm2, cm3 = bv.extras["cm1"], bv.extras["cm2"], bv.extras["cm3"]
        return textures.jupiter(round(grs_l2 * 2) / 2), cm2 - cm3  # the map is in System II
    if key == "saturn":
        return textures.saturn(), 0.0
    if key == "mars":
        return textures.mars(round(bv.extras.get("ls", 0.0) / 5) * 5.0), 0.0
    if key in ("venus", "mercury", "neptune"):
        return textures.plain(key), 0.0
    if key == "uranus":
        return textures.plain(key, 1 if bv.sub_sun_lat > 0 else -1), 0.0
    return None, 0.0


def _sky_grid(px_to_sky: np.ndarray, centre: tuple[float, float], shape: tuple[int, int], r_arcsec: float):
    h, w = shape
    m = np.asarray(px_to_sky, np.float64) / r_arcsec
    xs = np.arange(w, dtype=np.float32) - np.float32(centre[0])
    ys = (np.arange(h, dtype=np.float32) - np.float32(centre[1]))[:, None]
    e = (np.float32(m[0, 0]) * xs + np.float32(m[0, 1]) * ys).astype(np.float32)
    n = (np.float32(m[1, 0]) * xs + np.float32(m[1, 1]) * ys).astype(np.float32)
    return e, n


def render(bv: BodyView, px_to_sky: np.ndarray, centre: tuple[float, float], shape: tuple[int, int],
           sats: list[Satellite] | None = None, grs_l2: float = 91.0, draw_moons: bool = False,
           supersample: int = 1, sun=None, moon_maps=None) -> np.ndarray:
    """A float32 BGR image (h, w, 3), 0..1, black sky. sun: sun_data.SunData (the Sun); moon_maps:
    lunar.maps.LunarMaps (the Moon)."""
    if supersample > 1:
        s = supersample
        h, w = shape
        big = render(bv, np.asarray(px_to_sky) / s, (centre[0] * s + (s - 1) / 2, centre[1] * s + (s - 1) / 2),
                     (h * s, w * s), sats, grs_l2, draw_moons, 1, sun, moon_maps)
        return cv2.resize(big, (w, h), interpolation=cv2.INTER_AREA)
    key = bv.body.key
    if key == "moon":
        return _moon(bv, px_to_sky, centre, shape, moon_maps)
    if key == "sun":
        return _sun(bv, px_to_sky, centre, shape, sun)
    return _planet(bv, px_to_sky, centre, shape, sats or [], grs_l2, draw_moons)


def _ellipsoid_t(p0x, p0y, p0z, v, k2: float):
    """Ray p0 + t v against x^2 + y^2 + k2 z^2 = 1: (discriminant, t of the near side)."""
    a = v[0] * v[0] + v[1] * v[1] + k2 * v[2] * v[2]
    b = p0x * v[0] + p0y * v[1] + k2 * p0z * v[2]
    c = p0x * p0x + p0y * p0y + k2 * p0z * p0z - 1.0
    disc = b * b - a * c
    t = (-b + np.sqrt(np.maximum(disc, 0.0))) / a
    return disc / a, t


def _planet(bv: BodyView, px_to_sky, centre, shape, sats, grs_l2, draw_moons) -> np.ndarray:
    h, w = shape
    f32 = np.float32
    r_px = bv.radius_arcsec / math.sqrt(abs(np.linalg.det(np.asarray(px_to_sky, float))))
    e, n = _sky_grid(px_to_sky, centre, shape, bv.radius_arcsec)
    bt = bv.to_sky.T.astype(np.float64)  # sky -> body
    k = 1.0 / (1.0 - bv.flattening)
    k2 = k * k
    p0x = f32(bt[0, 0]) * e + f32(bt[0, 1]) * n
    p0y = f32(bt[1, 0]) * e + f32(bt[1, 1]) * n
    p0z = f32(bt[2, 0]) * e + f32(bt[2, 1]) * n
    v = bt[:, 2]  # toward the observer, body frame
    disc, t = _ellipsoid_t(p0x, p0y, p0z, v, k2)
    alpha = np.clip(disc * (0.5 * r_px) + 0.5, 0.0, 1.0).astype(f32)  # soft limb, about one pixel
    px, py, pz = p0x + t * f32(v[0]), p0y + t * f32(v[1]), p0z + t * f32(v[2])
    nx, ny, nz = px, py, pz * f32(k2)
    nl = np.sqrt(nx * nx + ny * ny + nz * nz) + f32(1e-12)
    nx, ny, nz = nx / nl, ny / nl, nz / nl
    s = bv.sun_body
    mu0 = nx * f32(s[0]) + ny * f32(s[1]) + nz * f32(s[2])
    mu = np.maximum(nx * f32(v[0]) + ny * f32(v[1]) + nz * f32(v[2]), f32(0.02))
    kk = _MINNAERT.get(bv.body.key, 0.85)
    light = np.where(mu0 > 0, np.power(np.maximum(mu0, f32(1e-6)), f32(kk)) * np.power(mu, f32(kk - 1.0)), f32(0.0))
    # surface colour from the map
    tex, lon_off = texture_for(bv, grs_l2)
    lat = np.degrees(np.arcsin(np.clip(nz, -1.0, 1.0)))
    lon_e = np.degrees(np.arctan2(py, px))
    east = (not bv.body.prograde)
    lon = (lon_e if east else -lon_e) + f32(lon_off)
    th, tw = tex.shape[:2]
    mx = ((lon % 360.0) * (tw / 360.0) - 0.5).astype(f32)
    my = ((90.0 - lat) * (th / 180.0) - 0.5).astype(f32)
    col = cv2.remap(tex, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
    globe = col * light[..., None]
    # moons' shadows on the globe
    for sat in sats:
        m_b = bt @ sat.pos
        dx, dy, dz = f32(m_b[0]) - px, f32(m_b[1]) - py, f32(m_b[2]) - pz
        along = dx * f32(s[0]) + dy * f32(s[1]) + dz * f32(s[2])
        perp = np.sqrt(np.maximum(dx * dx + dy * dy + dz * dz - along * along, 0.0))
        rad = max(sat.radius, 0.6 / max(r_px, 1e-6))  # at least about a pixel
        dark = (1.0 - _smoothstep(rad * 0.75, rad * 1.25, perp)) * (along > 0)
        globe *= (1.0 - 0.95 * dark)[..., None]
    hit = disc > -2.0 / max(r_px, 1.0)
    img = np.where(hit[..., None], globe * alpha[..., None], f32(0.0))
    if bv.body.key == "saturn":
        img = _rings(img, alpha, hit, t, p0x, p0y, p0z, px, py, pz, v, s, k2, light, col)
    if draw_moons:
        _draw_moons(img, sats, e, n, bv)
    return np.clip(img, 0, 1).astype(f32)


def _smoothstep(a: float, b: float, x: np.ndarray) -> np.ndarray:
    tt = np.clip((x - a) / (b - a), 0.0, 1.0)
    return tt * tt * (3 - 2 * tt)


def _rings(img, alpha, hit, t, p0x, p0y, p0z, px, py, pz, v, s, k2, light, col) -> np.ndarray:
    f32 = np.float32
    vz, sz = float(v[2]), float(s[2])
    if abs(vz) < 1e-4:  # edge-on: the rings are a line too thin to draw
        return img
    tr = -p0z / f32(vz)
    rx, ry = p0x + tr * f32(v[0]), p0y + tr * f32(v[1])
    rho = np.sqrt(rx * rx + ry * ry)
    tau, bright = textures.ring_profile(rho)
    opacity = 1.0 - np.exp(-tau / f32(abs(vz)))
    lit_side = (vz > 0) == (sz > 0)
    if abs(sz) < 1e-4:
        ring_light = np.zeros_like(rho)
    elif lit_side:
        ring_light = bright * (1.0 - np.exp(-tau / f32(abs(sz)))) / f32(1.0 - math.exp(-1.8 / max(abs(sz), 1e-3)))
        ring_light = np.minimum(ring_light, bright)
    else:  # the unlit face: only light scattered through
        ring_light = 0.12 * bright * np.exp(-tau) * (1.0 - np.exp(-tau / f32(abs(sz))))
    # the globe's shadow on the rings
    a = s[0] * s[0] + s[1] * s[1] + k2 * s[2] * s[2]
    b = rx * f32(s[0]) + ry * f32(s[1])
    c = rx * rx + ry * ry - 1.0
    dsc = b * b - a * c
    shadowed = (dsc > 0) & ((-b + np.sqrt(np.maximum(dsc, 0))) > 0)
    ring_light = np.where(shadowed, ring_light * 0.04, ring_light)
    ring_col = textures.RING_COLOUR * ring_light[..., None]
    # the rings' shadow on the globe
    if abs(sz) > 1e-4:
        ts = -pz / f32(sz)
        qx, qy = px + ts * f32(s[0]), py + ts * f32(s[1])
        tq, _ = textures.ring_profile(np.sqrt(qx * qx + qy * qy))
        on_globe = hit & (ts > 0)
        trans = np.where(on_globe, np.exp(-tq / f32(abs(sz))), 1.0).astype(f32)
        img = img * trans[..., None]
    front = (~hit) | (tr > t)
    op = (opacity * front)[..., None]
    return img * (1.0 - op) + ring_col * op


MOON_COLOUR = np.array([0.70, 0.85, 0.95], np.float32)  # BGR, times moon_radiance


def moon_radiance(sat: Satellite) -> float:
    """How bright a moon's disk is drawn (the planet's disk is about 0.6-1)."""
    return 0.02 if sat.eclipsed else (0.75 if sat.name in ("Io", "Europa") else 0.55)


def _draw_moons(img: np.ndarray, sats: list[Satellite], e: np.ndarray, n: np.ndarray, bv: BodyView) -> None:
    """Small disks for the moons (the simulator's camera sees them)."""
    for sat in sats:
        if sat.occulted:
            continue
        d2 = (e - np.float32(sat.pos[0])) ** 2 + (n - np.float32(sat.pos[1])) ** 2
        r = max(sat.radius, 1e-6)
        m = d2 < (r * 1.5) ** 2
        if not m.any():
            continue
        cover = np.clip((r - np.sqrt(d2[m])) / max(r * 0.3, 1e-6) + 0.5, 0, 1)
        colour = MOON_COLOUR * moon_radiance(sat)
        img[m] = img[m] * (1 - cover[:, None]) + colour * cover[:, None]


# --------------------------------------------------------------------------- the Moon
def _moon(bv: BodyView, px_to_sky, centre, shape, maps) -> np.ndarray:
    mv = bv.extras.get("moon_view")
    if maps is not None and mv is not None:
        from ..lunar.render import render as lunar_render

        g = lunar_render(mv, maps, px_to_sky, centre, shape)
        top = float(np.percentile(g[g > 0], 99.5)) if np.any(g > 0) else 1.0
        g = np.clip(g / max(top, 1e-6), 0, 1)
        return np.dstack([g * 0.92, g * 0.96, g]).astype(np.float32)
    # without the maps: a plain sphere, lit as tonight
    h, w = shape
    e, n = _sky_grid(px_to_sky, centre, shape, bv.radius_arcsec)
    r2 = e * e + n * n
    z = np.sqrt(np.clip(1 - r2, 0, None))
    sun = bv.to_sky @ bv.sun_body
    mu0 = e * sun[0] + n * sun[1] + z * sun[2]
    g = np.where((r2 < 1) & (mu0 > 0), mu0 / (mu0 + z + 1e-3) * 1.6, 0.0).astype(np.float32)
    return np.dstack([g * 0.55, g * 0.57, g * 0.6]).astype(np.float32)


# --------------------------------------------------------------------------- the Sun
def sun_grid_body(bv: BodyView, e: np.ndarray, n: np.ndarray):
    """Body-frame unit vectors of the visible hemisphere at sky offsets (radii), and the mask of the disk."""
    r2 = e * e + n * n
    on = r2 < 1.0
    z = np.sqrt(np.clip(1.0 - r2, 0.0, None))
    bt = bv.to_sky.T
    vx = bt[0, 0] * e + bt[0, 1] * n + bt[0, 2] * z
    vy = bt[1, 0] * e + bt[1, 1] * n + bt[1, 2] * z
    vz = bt[2, 0] * e + bt[2, 1] * n + bt[2, 2] * z
    return vx, vy, vz, z, on


def _sun(bv: BodyView, px_to_sky, centre, shape, sun) -> np.ndarray:
    f32 = np.float32
    e, n = _sky_grid(px_to_sky, centre, shape, bv.radius_arcsec)
    vx, vy, vz, mu, on = sun_grid_body(bv, e, n)
    r2 = e * e + n * n
    r_px = bv.radius_arcsec / math.sqrt(abs(np.linalg.det(np.asarray(px_to_sky, float))))
    edge = np.clip((1.0 - np.sqrt(r2)) * r_px + 0.5, 0, 1).astype(f32)
    ld = (1.0 - SUN_LIMB_DARKENING * (1.0 - mu)).astype(f32)
    g = ld.copy()
    if sun is not None and sun.image is not None and sun.image_time is not None:
        # the image's Sun, turned to now: each point of the surface we see, where was it in the image?
        then = body_view("sun", sun.image_time)
        s = then.to_sky @ np.stack([vx.ravel(), vy.ravel(), vz.ravel()])  # sky (east, north, toward) then
        se, sn, st = (a.reshape(e.shape) for a in s)
        # SDO: solar north up, west (sky) to the right; turn the sky offsets by the Sun's axis angle then
        pr = math.radians(then.pole_pa)
        x_w = -se * math.cos(pr) + sn * math.sin(pr)  # toward solar west
        y_n = se * math.sin(pr) + sn * math.cos(pr)  # toward solar north
        (cx, cy), rad = sun.centre, sun.radius
        mx = (cx + x_w * rad).astype(f32)
        my = (cy - y_n * rad).astype(f32)
        sampled = cv2.remap(sun.image, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        # the image has its own limb darkening and tone curve: divide them out (its radial profile), keep the
        # spots and faculae, and darken the limb our way
        prof = sun.profile
        r_img = np.sqrt(x_w * x_w + y_n * y_n)
        expect = prof[np.clip((r_img * len(prof)).astype(int), 0, len(prof) - 1)]
        rel = np.clip(sampled / np.maximum(expect, 1e-3), 0.0, 1.4)
        # (near the image's limb, or behind it then, the image tells nothing: fade to a plain surface)
        wgt = _smoothstep(0.08, 0.25, st) * (1.0 - _smoothstep(0.95, 0.99, r_img)) * (expect > 0.05)
        g = ld * (1.0 + wgt * (rel - 1.0)).astype(f32)
    g = g * on * edge
    return np.dstack([g * 0.86, g * 0.95, g]).astype(np.float32)


def sky_of_body(bv: BodyView, lat: float, lon: float) -> np.ndarray:
    """(east, north, toward) in equatorial radii of a point on the surface: planetographic latitude, longitude
    east in the body frame. On the flattened globe, where render() draws it."""
    q = 1.0 - bv.flattening
    lc = math.atan(q * q * math.tan(math.radians(lat))) if abs(lat) < 90 else math.radians(lat)  # planetocentric
    lo = math.radians(lon)
    r = 1.0 / math.sqrt(math.cos(lc) ** 2 + (math.sin(lc) / q) ** 2)  # the ellipsoid's radius there
    return bv.to_sky @ (r * np.array([math.cos(lc) * math.cos(lo), math.cos(lc) * math.sin(lo), math.sin(lc)]))


def when_text(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M UTC")
