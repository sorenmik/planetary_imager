"""Drawn maps of the planets: what is where, not photographs.

Each map is cylindrical (longitude 0..360 left to right, latitude +90..-90 top to bottom), planetographic,
in the longitudes the planet is observed in (System II for Jupiter, System III for Saturn, west longitudes
for Mars), float32 BGR 0..1. The bands sit at their usual latitudes, the Great Red Spot at the longitude given,
Mars' dark areas where the classic maps put them and its polar caps sized for the season. Fine noise gives
the simulator's camera something to focus and track on.
"""
from __future__ import annotations

import math
from functools import lru_cache

import cv2
import numpy as np


def _periodic_noise(h: int, w: int, cells_y: int, cells_x: int, seed: int, octaves: int = 5,
                    persistence: float = 0.55) -> np.ndarray:
    """Smooth noise (mean 0, std ~0.5) that wraps around in longitude. The octaves are summed on a grid of
    about 4 px per finest cell and enlarged once (fast for big maps)."""
    rng = np.random.default_rng(seed)
    octs = [(max(2, cells_y * 2 ** o), max(2, cells_x * 2 ** o)) for o in range(octaves)]
    octs = [(cy, cx) for cy, cx in octs if cy <= h and cx <= w] or [(2, 2)]
    wh, ww = min(h, 4 * octs[-1][0]), min(w, 4 * octs[-1][1])
    out = np.zeros((wh, 3 * ww), np.float32)
    amp, total = 1.0, 0.0
    for cy, cx in octs:
        small = rng.standard_normal((cy, cx)).astype(np.float32)
        out += amp * cv2.resize(np.tile(small, (1, 3)), (3 * ww, wh), interpolation=cv2.INTER_CUBIC)
        total += amp
        amp *= persistence
    out /= max(total, 1e-6)
    if (wh, ww) == (h, w):
        return np.ascontiguousarray(out[:, w:2 * w])
    # enlarge with one period on each side, so the seam stays invisible
    big = cv2.resize(out, (3 * w, h), interpolation=cv2.INTER_CUBIC)
    return np.ascontiguousarray(big[:, w:2 * w])


def _grid(h: int, w: int) -> tuple[np.ndarray, np.ndarray]:
    lat = 90.0 - (np.arange(h, dtype=np.float32) + 0.5) * (180.0 / h)
    lon = (np.arange(w, dtype=np.float32) + 0.5) * (360.0 / w)
    return np.repeat(lat[:, None], w, axis=1), np.repeat(lon[None, :], h, axis=0)


def _smooth(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def _band(lat: np.ndarray, lo: float, hi: float, edge: float) -> np.ndarray:
    return _smooth(lo - edge, lo + edge, lat) * (1.0 - _smooth(hi - edge, hi + edge, lat))


def _dlon(lon: np.ndarray, centre: float) -> np.ndarray:
    return (lon - centre + 180.0) % 360.0 - 180.0


def _blob(lat, lon, c_lat, c_lon, s_lat, s_lon) -> np.ndarray:
    return np.exp(-0.5 * (((lat - c_lat) / s_lat) ** 2 + (_dlon(lon, c_lon) / s_lon) ** 2))


def _mix(img: np.ndarray, col, amount: np.ndarray) -> None:
    a = np.clip(amount, 0.0, 1.0)[..., None]
    img *= 1.0 - a
    img += a * np.asarray(col, np.float32)


def _local(img: np.ndarray, lat: np.ndarray, lon: np.ndarray, c_lat: float, c_lon: float, r_lat: float,
           r_lon: float, col, amount) -> None:
    """_mix on the patch c_lat +- r_lat, c_lon +- r_lon only (a small feature: no pass over the whole map).
    amount(lat, lon) gives the mix on the patch."""
    h, w = img.shape[:2]
    r0 = max(0, int((90.0 - (c_lat + r_lat)) / 180.0 * h))
    r1 = min(h, int((90.0 - (c_lat - r_lat)) / 180.0 * h) + 2)
    cols = np.arange(int((c_lon - r_lon) / 360.0 * w) - 1, int((c_lon + r_lon) / 360.0 * w) + 2) % w
    if r1 <= r0:
        return
    ix = np.ix_(np.arange(r0, r1), cols)
    sub = img[ix]
    _mix(sub, col, amount(lat[ix], lon[ix]))
    img[ix] = sub


# --------------------------------------------------------------------------- Jupiter (System II)
# (south, north) edges of the dark belts, planetographic latitude, and how dark they are
JUPITER_BELTS = (
    ("NNTB", 35.0, 38.0, 0.45), ("NTB", 24.0, 30.0, 0.55), ("NEB", 7.0, 18.0, 1.0),
    ("SEB", -20.0, -7.0, 0.9), ("STB", -33.0, -27.0, 0.6), ("SSTB", -41.0, -37.0, 0.4),
)
GRS_LAT = -22.3  # the Great Red Spot's planetographic latitude
GRS_HALF = (7.0, 4.8)  # its half-length in longitude and half-width in latitude, degrees


@lru_cache(maxsize=2)
def jupiter(grs_l2: float, w: int = 2048) -> np.ndarray:
    h = w // 2
    lat, lon = _grid(h, w)
    wig = _periodic_noise(h, w, 16, 12, 101, 4)
    tex = _periodic_noise(h, w, 48, 8, 102, 5)  # streaks along the bands
    fine = _periodic_noise(h, w, 128, 48, 103, 3)
    lw = lat + 0.9 * wig
    belt = np.zeros_like(lat)
    for _, lo, hi, k in JUPITER_BELTS:
        belt = np.maximum(belt, k * _band(lw, lo, hi, 1.0))
    belt = np.clip(belt * (0.88 + 0.22 * tex), 0, 1)
    zone = np.array([0.78, 0.89, 0.96], np.float32)
    dark = np.array([0.34, 0.47, 0.66], np.float32)
    img = zone + (dark - zone) * belt[..., None]
    _mix(img, (0.62, 0.80, 0.93), 0.5 * _band(lw, -6.0, 6.0, 1.5))  # the equatorial zone: a little ochre
    _mix(img, (0.52, 0.56, 0.62), 0.75 * _smooth(42.0, 62.0, np.abs(lat)))  # grey polar regions
    rng = np.random.default_rng(7)
    for c in rng.uniform(0, 360, 11):  # festoons: dark blue-grey plumes from the NEB into the EZ
        def plume(la, lo, c=c):
            t = np.clip(_dlon(lo, c) / 9.0, -0.3, 1.3)
            return (0.6 * np.exp(-0.5 * ((la - (7.0 - 6.0 * t)) / 0.9) ** 2)
                    * np.exp(-0.5 * (_dlon(lo, c + 4.5) / 6.0) ** 2))
        _local(img, lat, lon, 4.0, c + 4.5, 8.0, 20.0, (0.50, 0.50, 0.52), plume)
    for c in rng.uniform(0, 360, 4):  # barges: small dark red ovals in the NEB
        _local(img, lat, lon, 16.5, c, 5.0, 8.0, (0.25, 0.32, 0.55),
               lambda la, lo, c=c: 0.9 * _blob(la, lo, 16.5, c, 1.0, 1.8))
    for c in rng.uniform(0, 360, 6):  # white ovals in the far south
        _local(img, lat, lon, -40.0, c, 5.0, 7.0, (0.92, 0.94, 0.96),
               lambda la, lo, c=c: 0.8 * _blob(la, lo, -40.0, c, 1.1, 1.6))
    # the Great Red Spot in its hollow
    def grs_d(la, lo):
        return np.sqrt((_dlon(lo, grs_l2) / GRS_HALF[0]) ** 2 + ((la - GRS_LAT) / GRS_HALF[1]) ** 2)
    win = (GRS_LAT, grs_l2, GRS_HALF[1] * 2, GRS_HALF[0] * 2)
    _local(img, lat, lon, *win, (0.80, 0.90, 0.96), lambda la, lo: 1.0 - _smooth(1.0, 1.6, grs_d(la, lo)))
    _local(img, lat, lon, *win, (0.30, 0.42, 0.80), lambda la, lo: 1.0 - _smooth(0.85, 1.05, grs_d(la, lo)))
    _local(img, lat, lon, *win, (0.42, 0.55, 0.86), lambda la, lo: 0.5 * (1.0 - _smooth(0.0, 0.5, grs_d(la, lo))))
    img *= (1.0 + 0.08 * fine)[..., None]
    return np.clip(img, 0, 1).astype(np.float32)


# --------------------------------------------------------------------------- Saturn (System III)
@lru_cache(maxsize=1)
def saturn(w: int = 1536) -> np.ndarray:
    h = w // 2
    lat, lon = _grid(h, w)
    wig = _periodic_noise(h, w, 20, 8, 201, 4)
    fine = _periodic_noise(h, w, 96, 96, 202, 3)
    lw = lat + 1.0 * wig
    zone = np.array([0.60, 0.80, 0.91], np.float32)
    img = np.tile(zone, (h, w, 1))
    for lo, hi, k in ((8.0, 20.0, 0.30), (-20.0, -8.0, 0.30), (30.0, 40.0, 0.25), (-40.0, -30.0, 0.25),
                      (52.0, 60.0, 0.25), (-60.0, -52.0, 0.25)):
        _mix(img, (0.44, 0.60, 0.74), k * _band(lw, lo, hi, 1.5))
    _mix(img, (0.62, 0.64, 0.62), 0.65 * _smooth(64.0, 76.0, np.abs(lat)))  # grey-blue polar regions
    # the hexagon around the north pole (78 deg N)
    colat = 90.0 - lat
    th = np.radians(lon)
    hexr = 12.0 * math.cos(math.radians(30.0)) / np.cos(((th % (np.pi / 3)) - np.pi / 6))
    _mix(img, (0.48, 0.52, 0.55), 0.6 * np.exp(-0.5 * ((colat - hexr) / 0.8) ** 2) * (lat > 0))
    img *= (1.0 + 0.06 * fine)[..., None]
    return np.clip(img, 0, 1).astype(np.float32)


# the rings: (inner, outer radius in Saturn equatorial radii, optical depth, brightness)
SATURN_RINGS = (
    ("C", 1.239, 1.527, 0.10, 0.35), ("B", 1.527, 1.950, 1.8, 1.0), ("Cassini division", 1.950, 2.025, 0.12, 0.30),
    ("A", 2.025, 2.212, 0.6, 0.80), ("Encke gap", 2.212, 2.218, 0.0, 0.0), ("A", 2.218, 2.270, 0.5, 0.75),
)
RING_OUTER = 2.27


def ring_profile(rho: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(optical depth, brightness) of Saturn's rings at radii rho (equatorial radii)."""
    tau = np.zeros_like(rho, np.float32)
    bright = np.zeros_like(rho, np.float32)
    for _, a, b, t, br in SATURN_RINGS:
        m = (rho >= a) & (rho < b)
        tau[m], bright[m] = t, br
    inb = (rho >= 1.527) & (rho < 1.950)  # the B ring is brightest in its outer half
    bright[inb] *= 0.8 + 0.2 * np.clip((rho[inb] - 1.527) / 0.3, 0, 1)
    return tau, bright


RING_COLOUR = np.array([0.66, 0.80, 0.88], np.float32)


# --------------------------------------------------------------------------- Mars (west longitudes)
# classic albedo features: name, latitude, west longitude, extent in latitude and longitude (sigma, deg),
# darkness (negative: brighter than the deserts)
MARS_FEATURES = (
    ("Syrtis Major", 6.0, 289.0, 7.0, 9.0, 1.0), ("Syrtis Major", 16.0, 293.0, 4.5, 5.0, 0.8),
    ("Sinus Sabaeus", -8.0, 335.0, 3.5, 16.0, 0.85), ("Sinus Meridiani", -4.0, 2.0, 3.5, 7.0, 0.9),
    ("Margaritifer Sinus", -10.0, 25.0, 6.0, 5.0, 0.6), ("Mare Erythraeum", -26.0, 40.0, 8.0, 14.0, 0.7),
    ("Aurorae Sinus", -14.0, 50.0, 4.0, 6.0, 0.55), ("Solis Lacus", -27.0, 88.0, 4.0, 6.0, 0.75),
    ("Mare Sirenum", -30.0, 155.0, 6.0, 17.0, 0.8), ("Mare Cimmerium", -22.0, 212.0, 6.0, 20.0, 0.8),
    ("Mare Tyrrhenum", -15.0, 255.0, 6.0, 14.0, 0.8), ("Mare Acidalium", 45.0, 30.0, 8.0, 13.0, 0.9),
    ("Utopia", 47.0, 250.0, 9.0, 18.0, 0.65), ("Mare Australe", -62.0, 0.0, 5.0, 180.0, 0.35),
    ("Hellas", -42.0, 290.0, 9.0, 11.0, -0.7), ("Argyre", -50.0, 43.0, 5.0, 6.0, -0.45),
    ("Elysium", 24.0, 212.0, 8.0, 10.0, -0.35), ("Tharsis", 2.0, 110.0, 14.0, 20.0, -0.3),
)


def mars_cap_edges(ls: float) -> tuple[float, float]:
    """Latitudes (deg, north and south) down to which the polar caps reach at the season Ls."""
    def edge(l: float, residual: float) -> float:
        # winter cap ~ 58 deg, shrinking through spring to the residual cap in summer, a hood again in autumn
        pts = ((0, 62.0), (60, 72.0), (90, residual), (170, residual), (200, 60.0), (270, 57.0), (360, 62.0))
        for (a, va), (b, vb) in zip(pts, pts[1:]):
            if a <= l <= b:
                return va + (vb - va) * (l - a) / (b - a)
        return 62.0

    return edge(ls % 360.0, 84.0), edge((ls + 180.0) % 360.0, 86.5)


@lru_cache(maxsize=2)
def mars(ls_rounded: float, w: int = 1536) -> np.ndarray:
    h = w // 2
    lat, lon = _grid(h, w)
    nz = _periodic_noise(h, w, 18, 36, 301, 5)
    fine = _periodic_noise(h, w, 96, 192, 302, 2)
    d = np.zeros_like(lat)
    for _, la, lo, sla, slo, k in MARS_FEATURES:  # each on its own patch (3 sigma)
        r0 = max(0, int((90.0 - (la + 3 * sla)) / 180.0 * h))
        r1 = min(h, int((90.0 - (la - 3 * sla)) / 180.0 * h) + 2)
        half = min(180.0, 3 * slo)
        cols = np.unique(np.arange(int((lo - half) / 360.0 * w) - 1, int((lo + half) / 360.0 * w) + 2) % w)
        ix = np.ix_(np.arange(r0, r1), cols)
        d[ix] += k * _blob(lat[ix], lon[ix], la, lo, sla, slo)
    d = d * (0.85 + 0.3 * nz) + 0.06 * nz
    img = np.tile(np.array([0.26, 0.47, 0.82], np.float32), (h, w, 1))
    _mix(img, (0.22, 0.28, 0.40), 0.8 * np.clip(d, 0, 1.0))
    _mix(img, (0.50, 0.66, 0.90), 0.6 * np.clip(-d, 0, 1))
    n_edge, s_edge = mars_cap_edges(ls_rounded)
    jag = 1.5 * _periodic_noise(h, w, 8, 16, 303, 3)
    _mix(img, (0.96, 0.97, 0.98), _smooth(n_edge - 1.0, n_edge + 1.0, lat + jag))
    _mix(img, (0.96, 0.97, 0.98), _smooth(s_edge - 1.0, s_edge + 1.0, -lat + jag))
    img *= (1.0 + 0.04 * fine)[..., None]
    return np.clip(img, 0, 1).astype(np.float32)


# --------------------------------------------------------------------------- the others
@lru_cache(maxsize=4)
def plain(key: str, bright_pole: int = 0, w: int = 1024) -> np.ndarray:
    """Venus, Mercury, Uranus, Neptune: their colour, faint markings; bright_pole +1 / -1 brightens the
    north / south polar region (Uranus' sunlit pole)."""
    h = w // 2
    lat, lon = _grid(h, w)
    nz = _periodic_noise(h, w, 10, 20, {"venus": 401, "mercury": 402, "uranus": 403}.get(key, 404), 6)
    if key == "venus":
        base, k = (0.72, 0.89, 0.96), 0.04
    elif key == "mercury":
        base, k = (0.52, 0.58, 0.64), 0.18
    elif key == "uranus":
        base, k = (0.84, 0.82, 0.64), 0.015
    else:  # neptune
        base, k = (0.86, 0.58, 0.34), 0.04
    img = np.tile(np.array(base, np.float32), (h, w, 1)) * (1.0 + k * nz)[..., None]
    if key == "neptune":
        _mix(img, (0.74, 0.46, 0.26), 0.2 * _band(lat + nz, -30.0, -18.0, 3.0))
    if bright_pole:
        _mix(img, (0.92, 0.92, 0.84), 0.45 * _smooth(55.0, 75.0, bright_pole * lat))
    return np.clip(img, 0, 1).astype(np.float32)
