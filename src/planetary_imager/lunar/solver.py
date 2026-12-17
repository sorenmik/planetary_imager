"""Lunar plate solving: find where an image of (part of) the Moon is, by matching it against the Moon
rendered for that moment (NASA LRO albedo and LOLA terrain, real libration and lighting).

What is known up front makes this a small search: the time (so the libration, the axis angle and the
terminator), the pixel scale (focal length and camera), and usually the image's orientation and mirroring
(the mount calibration). Left to find: where the frame is on the disk and a few degrees of rotation.
Without a known orientation every angle and both mirrorings are tried (slower).

The image and the rendering are band-passed (craters and terrain, not overall brightness) and the image
is slid over the whole rendered disk (normalised cross-correlation). The best place has to beat the
next-best clearly, else the solve is refused rather than guessed. The winner is refined at twice the
resolution in position and angle.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

from .ephemeris import MoonView
from .frame import MoonFrame
from .maps import LunarMaps
from .render import render

log = logging.getLogger(__name__)


@dataclass
class SolveSettings:
    km_per_px: float = 2.0  # working resolution of the coarse search (the reference maps hold ~1.3 km/px)
    max_template: int = 520  # longest side of the image at the working resolution (else coarser)
    angle_range_deg: float = 3.0  # with a known orientation: search +- this
    angle_step_deg: float = 1.0
    blind_step_deg: float = 4.0  # unknown orientation: all angles at this step, both mirrorings
    min_score: float = 0.25  # normalised correlation of the band-passed images
    min_margin: float = 0.06  # how much the best place must beat the best elsewhere
    min_texture: float = 0.15  # fraction of the image that must show lit surface


@dataclass
class Solution:
    ok: bool
    frame: MoonFrame | None = None  # image px <-> sky <-> selenographic (in the coordinates of the input)
    score: float = 0.0
    runner_up: float = 0.0
    angle_deg: float = 0.0  # rotation found relative to the given orientation
    mirrored: bool = False  # whether the mirroring had to be swapped
    seconds: float = 0.0
    message: str = ""
    candidates: list = field(default_factory=list)  # (score, angle, mirror) of the coarse search, best first

    @property
    def centre_selen(self) -> tuple[float, float] | None:
        """Selenographic (lat, lon) at the image centre (set by solve())."""
        return getattr(self, "_centre_selen", None)


def bandpass(img: np.ndarray, small: float = 1.0, large: float = 6.0) -> np.ndarray:
    a = img.astype(np.float32)
    return cv2.GaussianBlur(a, (0, 0), small) - cv2.GaussianBlur(a, (0, 0), large)


def _rot_about(img: np.ndarray, centre: tuple[float, float], deg: float, mirror: bool) -> np.ndarray:
    """dst(p) = src(c + R(deg) * F * (p - c)), F = flip x when mirror: the reference seen through a
    px_to_sky of M @ R(deg) @ F."""
    t = math.radians(deg)
    r = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    if mirror:
        r = r @ np.diag([-1.0, 1.0])
    c = np.asarray(centre, float)
    a = np.hstack([r, (c - r @ c)[:, None]]).astype(np.float32)
    return cv2.warpAffine(img, a, (img.shape[1], img.shape[0]), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def _wrap180(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


def _parabola(b0: float, b1: float, b2: float) -> float:
    """Offset (in steps, -1..1) of the top of a parabola through three equally spaced values."""
    den = b0 - 2 * b1 + b2
    return float(np.clip(0.5 * (b0 - b2) / den, -1, 1)) if den < 0 else 0.0


def _turned(m: np.ndarray, deg: float, mirror: bool) -> np.ndarray:
    """px_to_sky after turning the image by deg (and mirroring it): m @ R(deg) @ F."""
    t = math.radians(deg)
    r = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return m @ (r @ np.diag([-1.0, 1.0]) if mirror else r)


def _peaks(res: np.ndarray, excl: tuple[int, int]) -> tuple[float, tuple[int, int], float]:
    """Best value and place, and the best value outside a window around it."""
    _, best, _, loc = cv2.minMaxLoc(res)
    r2 = res.copy()
    x, y = loc
    r2[max(0, y - excl[1]):y + excl[1] + 1, max(0, x - excl[0]):x + excl[0] + 1] = -1
    _, second, _, _ = cv2.minMaxLoc(r2)
    return float(best), loc, float(second)


def _subpixel(res: np.ndarray, loc: tuple[int, int]) -> tuple[float, float]:
    x, y = loc
    dx = dy = 0.0
    if 0 < x < res.shape[1] - 1:
        a, b, c = res[y, x - 1], res[y, x], res[y, x + 1]
        d = a - 2 * b + c
        dx = 0.5 * (a - c) / d if d < 0 else 0.0
    if 0 < y < res.shape[0] - 1:
        a, b, c = res[y - 1, x], res[y, x], res[y + 1, x]
        d = a - 2 * b + c
        dy = 0.5 * (a - c) / d if d < 0 else 0.0
    return x + float(np.clip(dx, -1, 1)), y + float(np.clip(dy, -1, 1))


class _Search:
    """Reference and template at one resolution. near: (centre of the Moon in image px, margin in image px)
    renders only the part of the disk around that place (for the refinement)."""

    def __init__(self, img: np.ndarray, view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray, k: float,
                 near: tuple[tuple[float, float], float] | None = None) -> None:
        self.k = k  # working px per image px
        self.m = px_to_sky / k  # arcsec per working px
        h, w = img.shape
        self.tw, self.th = max(8, int(round(w * k))), max(8, int(round(h * k)))
        small = cv2.resize(img.astype(np.float32), (self.tw, self.th), interpolation=cv2.INTER_AREA)
        self.templ = bandpass(small)
        lit = small > 0.15 * float(np.percentile(small, 99.5))
        self.texture = float(lit.mean())
        if near is None:
            # the whole disk, padded so the image may hang over the limb by up to half its size
            r_px = view.radius_arcsec / math.sqrt(abs(np.linalg.det(self.m)))
            side = int(2 * r_px + max(self.tw, self.th) + 8)
            self.c = ((side - 1) / 2, (side - 1) / 2)
            shape = (side, side)
        else:
            # a window around the image's expected place; the Moon's centre may lie far outside it
            (cx, cy), margin = near
            mw = int(round(margin * k))
            shape = (self.th + 2 * mw, self.tw + 2 * mw)
            self.c = ((cx + 0.5) * k - 0.5 + mw, (cy + 0.5) * k - 0.5 + mw)
        ref = bandpass(render(view, maps, self.m, self.c, shape))  # (turning commutes with the band-pass)
        # faint fixed noise where the reference is blank (sky, night side), else normalised correlation
        # finds "perfect" matches there
        sd = float(ref[ref != 0].std()) if np.any(ref) else 1.0
        rng = np.random.default_rng(0)
        self.noise = (0.05 * sd * rng.standard_normal(ref.shape)).astype(np.float32)
        self.ref = ref + self.noise
        self._ones = np.ones(ref.shape, np.float32)

    def match(self, deg: float, mirror: bool) -> tuple[float, tuple[float, float], float, np.ndarray]:
        ref = _rot_about(self.ref, self.c, deg, mirror)
        if abs(_wrap180(deg)) > 1e-6 or mirror:  # the corners turned in from outside are blank: noise there too
            gone = _rot_about(self._ones, self.c, deg, mirror) < 0.5
            ref[gone] = self.noise[gone]
        res = cv2.matchTemplate(ref, self.templ, cv2.TM_CCOEFF_NORMED)
        # a (near) perfect score only comes from a flat window (division by ~0), never from real terrain
        res = np.nan_to_num(res, nan=-1.0)
        res[res > 0.995] = -1.0
        best, loc, second = _peaks(res, (max(4, self.tw // 4), max(4, self.th // 4)))
        return best, _subpixel(res, loc), second, res

    def centre_in_image(self, top_left: tuple[float, float], deg: float, mirror: bool) -> tuple[float, float]:
        """The Moon's centre in input-image px, from the template's top-left in the (turned) reference.
        Turning about the reference centre keeps the Moon's centre at self.c."""
        cx = (self.c[0] - top_left[0] + 0.5) / self.k - 0.5
        cy = (self.c[1] - top_left[1] + 0.5) / self.k - 0.5
        return cx, cy


def solve(img: np.ndarray, view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray,
          known_orientation: bool = True, settings: SolveSettings | None = None) -> Solution:
    """Find the Moon in `img` (2-D, any brightness scale). px_to_sky: image px -> sky arcsec (east, north)
    with the best-known orientation and mirroring; its scale must be right. known_orientation=False searches
    all angles and both mirrorings."""
    s = settings or SolveSettings()
    t0 = time.monotonic()
    m = np.asarray(px_to_sky, float)
    scale = math.sqrt(abs(np.linalg.det(m)))  # arcsec per image px
    km_img = scale * view.km_per_arcsec
    k = min(1.0, km_img / s.km_per_px)
    h, w = img.shape[:2]
    k = min(k, s.max_template / max(w, h))
    coarse = _Search(img, view, maps, m, k)
    if coarse.texture < s.min_texture:
        return Solution(False, message=f"too little lit surface in view ({coarse.texture:.0%})",
                        seconds=time.monotonic() - t0)
    n = int(round(s.angle_range_deg / s.angle_step_deg))
    if known_orientation:
        trials = [(i * s.angle_step_deg, False) for i in range(-n, n + 1)]
    else:  # every angle at half the resolution, then a normal search around the three best
        sweep = _Search(img, view, maps, m, k / 2)
        found = []
        for mir in (False, True):
            for a in np.arange(0.0, 360.0, s.blind_step_deg):
                found.append((sweep.match(float(a), mir)[0], float(a), mir))
        found.sort(key=lambda r: -r[0])
        trials = sorted({(round(a + i * s.angle_step_deg, 3) % 360, mir) for _, a, mir in found[:3]
                         for i in range(-n // 2 - 1, n // 2 + 2)})
    results = []
    for deg, mir in trials:
        best, loc, second, _ = coarse.match(float(deg), mir)
        results.append((best, float(deg), mir, loc, second))
    results.sort(key=lambda r: -r[0])
    best, deg, mir, loc, second = results[0]
    # the runner-up: the best elsewhere in the same map, or another orientation that put the image elsewhere
    runner = second
    cpos = np.array(coarse.centre_in_image(loc, deg, mir))
    for r in results[1:]:
        other = np.array(coarse.centre_in_image(r[3], r[1], r[2]))
        far = np.hypot(*(other - cpos)) * coarse.k > max(coarse.tw, coarse.th) / 4
        if far or r[2] != mir:
            runner = max(runner, r[0])
            break
    cands = [(round(r[0], 3), r[1], r[2]) for r in results[:5]]
    if best < s.min_score or best - runner < s.min_margin:
        return Solution(False, score=best, runner_up=runner, angle_deg=deg, mirrored=mir,
                        seconds=time.monotonic() - t0, candidates=cands,
                        message=f"no clear match (score {best:.2f}, next {runner:.2f})")
    # the angle between the tried ones (the peak is only about a degree wide on a big image): a parabola
    # through the neighbours, then a check at twice the resolution a quarter step around it
    step = s.angle_step_deg
    def coarse_at(d: float) -> float:
        for r in results:
            if r[2] == mir and abs(_wrap180(r[1] - d)) < 1e-6:
                return r[0]
        return coarse.match(d, mir)[0]
    d0 = deg + _parabola(coarse_at(deg - step), best, coarse_at(deg + step)) * step
    centre = coarse.centre_in_image(loc, deg, mir)
    deg_f, score_f = deg, best
    fine_k = min(1.0, 2 * k)
    # room for the coarse position error and for what turning by a step moves the window
    fine = _Search(img, view, maps, m, fine_k, near=(centre, 4 / k + 0.08 * max(w, h))) if fine_k > k * 1.2 \
        else coarse
    q = step / 4
    tried = [fine.match(d, mir)[0] for d in (d0 - q, d0, d0 + q)]
    d1 = d0 + _parabola(*tried) * q
    b, lc, _, _ = fine.match(d1, mir)
    # accept the refinement only if it puts the image centre where the coarse search did (on the sky;
    # the Moon's centre itself may be far outside the image, where a small turn moves it a lot)
    c_f = fine.centre_in_image(lc, d1, mir)
    mid = np.array([(w - 1) / 2, (h - 1) / 2])
    sky_c = _turned(m, deg, mir) @ (mid - np.asarray(centre))
    sky_f = _turned(m, d1, mir) @ (mid - np.asarray(c_f))
    if np.hypot(*(sky_f - sky_c)) < 3 * scale / k:
        centre, score_f, deg_f = c_f, b, d1
    frame = MoonFrame(view, _turned(m, deg_f, mir), (float(centre[0]), float(centre[1])))
    sol = Solution(True, frame, score_f, runner, deg_f, mir, time.monotonic() - t0, "solved", cands)
    lat, lon, on = frame.selen_of((w - 1) / 2, (h - 1) / 2)
    sol._centre_selen = (float(lat), float(lon)) if bool(on) else None
    return sol
