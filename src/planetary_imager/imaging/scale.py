"""The real image scale (arcseconds per pixel), measured on the live image.

The scale the program uses comes from the Setup tab: focal length times the Barlow factor, and the pixel
size. A Barlow's real factor depends on how far the sensor is behind it (and an SCT's focal length on where
its mirror is focused), so it is often several percent off what is printed on it, and a wrong scale is the
most common reason a Moon plate solve fails. Two ways to measure it:

* The disk: the limb of a planet, the Sun or the whole Moon, fitted with a circle, against the body's size
  tonight (bodies.ephemeris). Only the limb counts: on a phase (Venus, Mars, the Moon) the terminator lies
  inside the circle through the limb and is left out. Many frames, so the seeing averages out.
* A Moon close-up: plate solved at many scales (lunar.solver.measure_scale); the best match gives the scale.

The result is a factor: how much longer the real focal length is than the one set (the Barlow factor to
set is the one set times it).
"""
from __future__ import annotations

import math
import time
from collections import Counter
from dataclasses import dataclass, replace
from typing import Callable

import cv2
import numpy as np

from .autoexpose import count_clipped
from .debayer import debayer, shrink
from .tracking import Disk

MIN_RADIUS_PX = 20.0  # a smaller disk: a pixel of the limb is more than the 1-2 % the measurement is for
NO_LIMB = {"saturn": "Saturn's rings hide its limb: measure on another planet or on the Moon"}
FRAMES = 30  # disk fits per measurement (the seeing moves and bends the limb from frame to frame)
SECONDS = 4.0  # ... collected for this long (slow frame rates: fewer, but at least MIN_FRAMES)
MIN_FRAMES = 5
SLOW_SECONDS = 20.0  # ... waited for at most this long (a slow computer, or exposures around a second)
MOON_FRAMES = 3  # Moon close-ups: the scale solved on this many frames
# the lit fraction of a full disk (a phase below about 4°: all of the outline is limb), and down to which
# the bright limb's direction is told from the light's centre against the outline's (fit_limb)
NEAR_FULL, FULL = 0.9, 0.999
BRIGHT_HALF_DEG = 60.0  # a phase: the limb this far either side of its middle is used (the cusps are faint)
EDGE_LEVEL = 0.25  # a ray leaves the disk after its last place this bright (of its brightest, over the sky)
EDGE_FIT_SIGMAS = 6.0  # the profile across the limb is fitted from this many blurs inside it
EDGE_WINDOW = 0.15  # ... and its steepest fall is looked for this far (of the radius) either side of it
BRIGHT_SMOOTH = 41  # rays (degrees) averaged to find the bright limb on a crescent or a half phase
MIN_ARC_DEG = 110.0  # of the limb found (a crescent shows half of it, less its faint cusps)
# the limb's blur (Gaussian sigma) at most this part of the radius, else the edge model is too rough: of a
# full disk, and of one with a phase (its limb's brightness changes along it: more is too uncertain)
MAX_BLUR, MAX_BLUR_PHASE = 0.07, 0.04
MIN_LIT = 0.2  # a thinner crescent: too little of its limb is sharp
# how close the methods come on the simulator (seeing, noise, focus), as a relative error: the spread of the
# frames alone is often far smaller. A full disk; one with a phase (a gibbous Mars up to 1 % small, a
# nearly full Jupiter more with more blur); a Moon close-up plate solved
ACCURACY, PHASE_ACCURACY, SOLVE_ACCURACY = 0.005, 0.015, 0.003


class ScaleError(ValueError):
    """The scale could not be measured on this image (the message says why, for the user)."""


@dataclass
class LimbFit:
    cx: float  # px, in the image given
    cy: float
    radius: float
    points: int  # edge points on the limb
    coverage_deg: float  # how much of the circle they cover
    rms: float  # px, of the points about the circle
    blur: float = 0.0  # px: the blur (Gaussian sigma) of the limb
    shift: float = 0.0  # px: how far outside the steepest place the limb was found (in radius)


@dataclass
class ScaleResult:
    factor: float  # the real focal length over the one set (the scale set over the real one)
    spread: float  # its relative standard error from the frames, e.g. 0.003 = 0.3 %
    frames: int
    how: str  # how it was measured, for the user (e.g. "on Jupiter's disk (30 frames)")
    scale: float = 0.0  # the real arcsec per px of the frames (binned)
    accuracy: float = ACCURACY  # the method's own (relative), in these conditions

    @property
    def uncertainty(self) -> float:
        """Relative: the frames' spread and the method's own accuracy."""
        return math.hypot(self.spread, self.accuracy)


def frame_luma(data: np.ndarray, bayer: str | None) -> np.ndarray:
    """Luminance at full resolution (float32): a Bayer frame is demosaiced, not binned, so the limb keeps
    every pixel."""
    if data.ndim == 2 and not bayer:
        return data.astype(np.float32)
    bgr = debayer(data, bayer)
    return cv2.cvtColor(bgr.astype(np.float32), cv2.COLOR_BGR2GRAY)


def _circle(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    """Least-squares circle through the points: their distances from it (geometric). Started from the
    algebraic fit (x² + y² = a x + b y + c), which on a part of a circle with scattered points comes out
    too small."""
    a = np.column_stack([x, y, np.ones_like(x)])
    (p, q, c), *_ = np.linalg.lstsq(a, x * x + y * y, rcond=None)
    cx, cy = p / 2, q / 2
    r = math.sqrt(max(c + cx * cx + cy * cy, 0.0))
    for _ in range(10):  # Gauss-Newton on the distances
        dx, dy = x - cx, y - cy
        d = np.maximum(np.hypot(dx, dy), 1e-9)
        jac = np.column_stack([-dx / d, -dy / d, -np.ones_like(d)])
        step, *_ = np.linalg.lstsq(jac, -(d - r), rcond=None)
        cx, cy, r = cx + step[0], cy + step[1], r + step[2]
        if abs(step).max() < 1e-4:
            break
    return float(cx), float(cy), float(r)


def _round(x: np.ndarray, y: np.ndarray, ratio: float, psi: float) -> tuple[np.ndarray, np.ndarray]:
    """Image px -> where an ellipse of axis ratio `ratio` (minor / major), its minor axis at psi (radians
    from the x axis), is a circle of its major radius."""
    c, s = math.cos(psi), math.sin(psi)
    return s * x - c * y, (c * x + s * y) / ratio


@dataclass
class _Ellipse:
    cx: float
    cy: float
    a: float  # the major (equatorial) radius, px
    ratio: float  # minor / major (polar / equatorial)
    psi: float  # the direction of the minor axis (the pole), radians from the image's x axis

    def residuals(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """About how far (px) each point is outside the ellipse (inside: negative)."""
        u, v = _round(x - self.cx, y - self.cy, self.ratio, self.psi)
        return np.hypot(u, v) - self.a


def _ellipse(x: np.ndarray, y: np.ndarray, ratio: float, psi: float | None = None) -> _Ellipse:
    """Least-squares ellipse of a known axis ratio (a planet's apparent flattening) through the points. Its
    turn on the image is not known (how the camera is turned): searched, unless psi is given."""
    def fit(p: float) -> _Ellipse:
        u, v = _round(x, y, ratio, p)
        cu, cv, a = _circle(u, v)
        c, s = math.cos(p), math.sin(p)
        return _Ellipse(s * cu + c * ratio * cv, -c * cu + s * ratio * cv, a, ratio, p)

    if ratio > 0.998 or psi is not None:
        return fit(psi or 0.0)

    def cost(p: float) -> float:
        e = fit(p)
        return float(np.sum(e.residuals(x, y) ** 2))

    grid = np.radians(np.arange(0.0, 180.0, 4.0))
    costs = [cost(p) for p in grid]
    i = int(np.argmin(costs))
    p = float(grid[i] + _parab(costs[i - 1], costs[i], costs[(i + 1) % len(grid)]) * math.radians(4.0))
    return fit(p)


def _parab(c0: float, c1: float, c2: float) -> float:
    """Offset (in steps, -1..1) of the bottom of a parabola through three equally spaced values."""
    den = c0 - 2 * c1 + c2
    return float(np.clip(0.5 * (c0 - c2) / den, -1, 1)) if den > 0 else 0.0


def _coverage(ang: np.ndarray) -> float:
    """Degrees of the circle the angles (radians) cover: all but the largest gap between them."""
    a = np.sort(np.degrees(ang) % 360.0)
    gaps = np.diff(np.concatenate([a, a[:1] + 360.0]))
    return float(360.0 - gaps.max())


def find_body(lum: np.ndarray) -> Disk | None:
    """The bright object on dark sky in `lum` (its largest part), in its px. Unlike tracking.locate_disk
    (made to be quick on every frame, from a percentile) a small object in a big frame is found too, such
    as a crescent Venus in a whole sensor: the threshold is set from the brightest place."""
    h, w = lum.shape
    f = min(1.0, 512 / max(h, w))
    small = shrink(lum, max(1, round(w * f)), max(1, round(h * f))) if f < 1 else lum
    sm = cv2.GaussianBlur(small, (0, 0), 1.0)
    # the sky from the darkest part (the Sun or the Moon can fill most of the frame)
    lo, dark = np.percentile(sm, (2, 10))
    bg = float(lo)
    noise = float(sm[sm <= dark].std()) + 1e-3
    peak = float(sm.max())
    if peak - bg < 10 * noise:
        return None
    thr = bg + 0.25 * (peak - bg)
    n, _, stats, _ = cv2.connectedComponentsWithStats((sm > thr).astype(np.uint8), connectivity=8)
    if n <= 1:
        return None
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    x, y, bw, bh = (int(stats[k, i]) for i in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH,
                                               cv2.CC_STAT_HEIGHT))
    sx, sy = small.shape[1] / w, small.shape[0] / h
    pad = 4
    x0, y0 = max(0, int((x - pad) / sx)), max(0, int((y - pad) / sy))
    x1, y1 = min(w, int(math.ceil((x + bw + pad) / sx))), min(h, int(math.ceil((y + bh + pad) / sy)))
    sub = lum[y0:y1, x0:x1]
    mask = (sub > thr).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return None
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    part = labels == k
    m = cv2.moments(np.where(part, sub - thr, 0).astype(np.float32))
    if m["m00"] <= 0:
        return None
    bx, by, bw, bh = (int(stats[k, i]) for i in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH,
                                                 cv2.CC_STAT_HEIGHT))
    area = int(stats[k, cv2.CC_STAT_AREA])
    return Disk(x0 + m["m10"] / m["m00"], y0 + m["m01"] / m["m00"], math.sqrt(area / math.pi),
                (x0 + bx, y0 + by, bw, bh), bg, float(np.percentile(sub[part], 99)), area / lum.size)


def _whole(d: Disk, shape: tuple[int, ...]) -> bool:
    """The object found is not cut by the frame's edges."""
    x, y, bw, bh = d.bbox
    return x > 1 and y > 1 and x + bw < shape[1] - 1 and y + bh < shape[0] - 1


def fit_limb(lum: np.ndarray, illuminated: float = 1.0, ratio: float = 1.0, rays: int = 360) -> LimbFit:
    """The limb of the disk in `lum` (whole in the frame, on dark sky): its equatorial radius. illuminated:
    the lit fraction of the disk (a phase), for where to look; ratio: its apparent polar over equatorial
    diameter (Jupiter's poles are 7 % flatter).

    Along rays from the light's centre, the edge is where the brightness falls fastest after its highest
    point. Those edges are the limb, and on a phase also the terminator: then only the half of the outline
    around the bright limb is used. Then the profile across the limb says how far outside the steepest
    place the limb really is (_limb)."""
    d = find_body(lum)
    if d is None:
        raise ScaleError("no disk in view")
    if not _whole(d, lum.shape):
        raise ScaleError("the disk is not wholly in the frame")
    r_est = d.radius / math.sqrt(min(1.0, max(0.15, illuminated)))
    reach = (1.4 if illuminated > 0.9 else 2.2) * r_est  # from the light's centre (on a phase: off the disk's)
    step = 0.25
    r = np.arange(0.0, reach, step, dtype=np.float32)
    th = np.linspace(0.0, 2 * np.pi, rays, endpoint=False)
    cs, sn = np.cos(th).astype(np.float32)[:, None], np.sin(th).astype(np.float32)[:, None]
    img = cv2.GaussianBlur(lum, (0, 0), 0.8)
    prof = cv2.remap(img, d.cx + cs * r, d.cy + sn * r, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    level = d.peak - d.bg
    rows = np.arange(rays)
    hi = prof.max(axis=1)
    # the outermost place still well lit (dark belts and maria inside do not count), and the steepest fall
    # near it: there the ray leaves the disk
    lit = prof > (d.bg + EDGE_LEVEL * (hi - d.bg))[:, None]
    n_r = prof.shape[1]
    out = n_r - 1 - np.argmax(lit[:, ::-1], axis=1)  # the last lit sample
    grad = np.diff(prof, axis=1)
    idx = np.arange(grad.shape[1])
    win = max(4, int(EDGE_WINDOW * r_est / step))
    near = (idx[None, :] >= (out - win)[:, None]) & (idx[None, :] <= (out + win)[:, None])
    j = np.clip(np.where(near, grad, np.inf).argmin(axis=1), 1, grad.shape[1] - 2)
    beyond = np.where(idx[None, :] > j[:, None], prof[:, :-1], np.inf).min(axis=1)
    # a ray that reaches the lit disk and leaves it into the dark
    good = (hi - d.bg > 0.3 * level) & (beyond < d.bg + 0.25 * (hi - d.bg)) & (out < n_r - 4)
    g0, g1, g2 = grad[rows, j - 1], grad[rows, j], grad[rows, j + 1]
    den = g0 - 2 * g1 + g2
    off = np.where(den > 0, np.clip(0.5 * (g0 - g2) / np.where(den > 0, den, 1), -1, 1), 0.0)
    re = (j + 0.5 + off) * step  # the steepest place between samples j and j + 1
    px, py = d.cx + cs[:, 0] * re, d.cy + sn[:, 0] * re
    px, py = px[good], py[good]
    if px.size < 20:
        raise ScaleError("no clear edge around the disk (exposure too low?)")
    el = _ellipse(px, py, ratio)  # (also the turn of an oblate planet: from the whole outline)
    if illuminated >= FULL:
        keep = np.ones(px.size, bool)
    else:
        # a phase: the lit limb is half the circle, around the bright limb's direction; the rest of the
        # outline is the terminator, inside it (at 9°, Jupiter's lies 1 % inside; a gibbous Mars' 20 %).
        # That direction: where the light's centre lies off the outline's centre; on a crescent or a half
        # phase the whole outline's fit is too far off for that, and the edges nearest to the light's centre
        # say it
        if illuminated >= NEAR_FULL:
            bright = math.atan2(d.cy - el.cy, d.cx - el.cx)
        else:
            near = np.where(good, re, np.inf)
            k = np.ones(BRIGHT_SMOOTH)
            wrap = np.concatenate([near[-BRIGHT_SMOOTH:], near, near[:BRIGHT_SMOOTH]])
            mean = np.convolve(np.where(np.isfinite(wrap), wrap, 0), k, "same") / np.maximum(
                np.convolve(np.isfinite(wrap).astype(float), k, "same"), 1)
            mean = np.where(np.convolve(np.isfinite(wrap).astype(float), k, "same") > 0, mean, np.inf)
            bright = float(th[int(np.argmin(mean[BRIGHT_SMOOTH:-BRIGHT_SMOOTH]))])
        half = math.cos(math.radians(BRIGHT_HALF_DEG))
        keep = None
        for _ in range(4):
            arc = np.cos(np.arctan2(py - el.cy, px - el.cx) - bright) > half
            if keep is not None:  # (a crescent's terminator lies on the bright side too: inside the limb)
                e = el.residuals(px, py)
                ek = e[keep]
                arc &= e > np.median(ek) - max(3 * 1.4826 * float(np.median(np.abs(ek - np.median(ek)))), 1.0)
            if arc.sum() < 10:
                break
            keep = arc
            el = _ellipse(px[keep], py[keep], ratio, el.psi)
            bright = math.atan2(d.cy - el.cy, d.cx - el.cx)
        if keep is None:
            raise ScaleError("no limb found")
    arc = keep.copy()
    for _ in range(15):  # stray edges (a moon beside the planet, noise): by their distance from the ellipse
        el = _ellipse(px[keep], py[keep], ratio, el.psi)
        e = el.residuals(px, py)
        ek = e[keep]
        s = max(0.25, 1.4826 * float(np.median(np.abs(ek - np.median(ek)))))
        new = arc & (np.abs(e - np.median(ek)) < max(4 * s, 1.0))
        if np.array_equal(new, keep) or new.sum() < 10:
            break
        keep = new
    n = int(keep.sum())
    ang = np.arctan2(py[keep] - el.cy, px[keep] - el.cx)
    cover = _coverage(ang) if n else 0.0
    if n < max(40, rays // 6) or cover < MIN_ARC_DEG:
        raise ScaleError(f"too little of the limb found ({cover:.0f}° of it)")
    if el.a < MIN_RADIUS_PX:
        raise ScaleError(f"the disk is only {2 * el.a:.0f} px across: too small to measure precisely (it needs "
                         f"{2 * MIN_RADIUS_PX:.0f} px; a longer focal length or less binning)")
    el, shift, sigma = _limb(lum, el, ang, d.bg)
    return LimbFit(el.cx, el.cy, el.a, n, cover, float(np.std(e[keep])), sigma, shift)


def _edge_model(u: np.ndarray, p: np.ndarray, radius: float, h: float) -> np.ndarray:
    """The brightness across the limb (u: px outward from the steepest place, step h, at `radius` from the
    centre) of a round disk of radius `radius` + p[0], darkened toward its limb as mu^p[2], blurred by a
    Gaussian of p[1] px, at p[3] above the sky p[4].

    The blur of a round disk seen along its radius: the Gaussian's 2-D convolution in polar coordinates,
    whose kernel for r, r' >> sigma is the 1-D Gaussian weighted by sqrt(r'/r) (1 + sigma²/8rr') (the
    modified Bessel function I0's expansion). It moves a blurred limb inward by about sigma²/2R."""
    edge, sigma, k, top, sky = p
    sigma = max(sigma, 0.3)
    pad = int(math.ceil(4 * sigma / h)) + 2
    v = np.concatenate([u[0] - h * np.arange(pad, 0, -1), u, u[-1] + h * np.arange(1, pad + 1)])
    rr = (radius + v) / (radius + edge)
    mu = np.sqrt(np.clip(1 - rr * rr, 0, None))
    t = np.power(np.maximum(mu, 0.05), k)
    t *= np.clip((edge - (v - h / 2)) / h, 0, 1)  # the part of each step inside the limb: smooth in `edge`
    g = np.exp(-0.5 * ((u[:, None] - v[None, :]) / sigma) ** 2)
    g /= g.sum(axis=1, keepdims=True)
    ru, rv = np.maximum(radius + u, 1.0)[:, None], np.maximum(radius + v, 1.0)[None, :]
    g *= np.sqrt(rv / ru) * (1 + sigma * sigma / (8 * ru * rv))
    return sky + top * (g @ t)


def _limb(lum: np.ndarray, el: _Ellipse, ang: np.ndarray, bg: float) -> tuple[_Ellipse, float, float]:
    """The ellipse `el` through the steepest places of the limb, moved out to where the limb really is:
    (the ellipse, how far it was moved and the blur as a Gaussian sigma, px).

    A limb darkened disk, blurred, is steepest a little inside its limb (by about half the blur), and noise
    on a broad edge moves the steepest places found inward a little more. So the profiles across the limb
    (along rays from the centre at the angles `ang`, where the limb is), each from where `el` crosses its
    ray, are fitted, their median, with such a disk (_edge_model): how far its limb is outside `el`."""
    h = 0.25
    rad = el.a
    w_in, w_out = min(max(8.0, 0.2 * rad), 80.0), min(max(8.0, 0.12 * rad), 50.0)
    cs, sn = np.cos(ang), np.sin(ang)
    stretch = np.hypot(*_round(cs, sn, el.ratio, el.psi))  # 1 along the equator .. 1/ratio along the pole
    at = rad / stretch  # where the ellipse crosses each ray, px from its centre
    u = np.arange(-w_in, w_out, h)
    r = (at[:, None] + u[None, :]).astype(np.float32)
    prof = cv2.remap(lum, (el.cx + cs[:, None] * r).astype(np.float32), (el.cy + sn[:, None] * r).astype(np.float32),
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    stack = np.median(prof, axis=0).astype(float)
    inside = float(stack[: max(4, int(2 / h))].mean())
    p = np.array([0.0, max(1.0, 0.03 * rad), 0.5, max(inside - bg, 1e-6) * 1.2, bg])
    lo = np.array([-w_in / 2, 0.3, -0.5, 0.0, -np.inf])  # (k < 0: a brighter limb, as Venus' in a crescent)
    hi = np.array([w_out / 2, w_in / 2, 3.0, np.inf, np.inf])
    for _ in range(2):
        # then again, only near the limb: further in, the surface's markings (Jupiter's belts) would bend
        # the limb darkening fitted, and with it the edge
        part = u >= -max(EDGE_FIT_SIGMAS * (p[1] if p[1] > 0.3 else 1.0), 8.0)
        q = _fit(lambda q: _edge_model(u[part], q, rad, h) - stack[part], p, lo, hi)
        if q is None:
            raise ScaleError("the limb's profile could not be fitted")
        p = q
    edge, sigma = float(p[0]), float(p[1])
    shift = edge * float(np.mean(stretch))  # (along the rays; the major radius grows by a little more)
    return replace(el, a=rad + shift), shift, sigma


def _fit(res: Callable[[np.ndarray], np.ndarray], p: np.ndarray, lo: np.ndarray, hi: np.ndarray,
         iters: int = 60) -> np.ndarray | None:
    """Levenberg-Marquardt least squares of the residuals res(p), p kept within lo..hi."""
    lam, r = 1e-3, res(p)
    cost = float(r @ r)
    for _ in range(iters):
        jac = np.empty((r.size, p.size))
        for i in range(p.size):
            d = 1e-4 * max(1.0, abs(p[i]))
            q = p.copy()
            q[i] += d
            jac[:, i] = (res(q) - r) / d
        a, g = jac.T @ jac, jac.T @ r
        improved = False
        for _ in range(10):
            step = np.linalg.solve(a + lam * np.diag(np.diag(a) + 1e-12), -g)
            q = np.clip(p + step, lo, hi)
            rq = res(q)
            cq = float(rq @ rq)
            if cq < cost:
                p, r, done = q, rq, cost - cq < 1e-10 * cost
                cost, lam, improved = cq, lam / 3, True
                break
            lam *= 4
        if not improved or done:
            break
    return p if np.all(np.isfinite(p)) else None


def axis_ratio(bv) -> float:
    """The apparent polar over equatorial diameter of `bv` (bodies.ephemeris.BodyView)."""
    return bv.polar_diameter_arcsec / bv.diameter_arcsec


def _spread(values: list[float]) -> tuple[float, float]:
    """Median and its standard error (robust: from the median absolute deviation)."""
    v = np.asarray(values, float)
    med = float(np.median(v))
    mad = 1.4826 * float(np.median(np.abs(v - med)))
    return med, mad / math.sqrt(len(v)) if len(v) > 1 else 0.0


def _frames(grab: Callable, stop: Callable[[], bool], seconds: float, wanted: int,
            enough: Callable[[], bool] = lambda: True):
    """New frames from grab() (each once), until `wanted`, `seconds` or stop(). While not enough(), `seconds`
    stretches to SLOW_SECONDS. The binning must not change."""
    def in_time() -> bool:
        t = time.monotonic() - t0
        return t < seconds or (t < SLOW_SECONDS and not enough())

    t0, seq, bin0 = time.monotonic(), None, None
    n = 0
    while n < wanted and in_time() and not stop():
        f = grab()
        if f is None or f.seq == seq:
            time.sleep(0.01)
            continue
        seq = f.seq
        if bin0 is None:
            bin0 = f.roi.bin
        elif f.roi.bin != bin0:
            raise ScaleError("the binning changed while measuring")
        n += 1
        yield f


def measure(grab: Callable, bv, scale: float, moon=None, orientation: np.ndarray | None = None,
            progress: Callable[[str], None] = lambda text: None, stop: Callable[[], bool] = lambda: False,
            seconds: float = SECONDS) -> ScaleResult:
    """The real image scale, measured on the live frames grab() gives (hardware.camera.Frame), of the body
    in `bv` (bodies.ephemeris.BodyView, now). scale: arcsec per (binned) px from the Setup tab.

    moon: (MoonView, LunarMaps or None) for a Moon close-up, plate solved at many scales; orientation: px ->
    sky (east, north) from the mount calibration or a solve (else every angle is tried, slower).
    progress(text) says how far it is; stop() ends it (ScaleError "stopped")."""
    key = bv.body.key
    name = bv.body.name
    if key in NO_LIMB:
        raise ScaleError(NO_LIMB[key])
    if key not in ("moon", "sun") and bv.illuminated < MIN_LIT:
        raise ScaleError(f"{name} is a thin crescent ({bv.illuminated:.0%} lit): too little of its limb is sharp")
    first = grab()
    if first is None:
        raise ScaleError("no frames: start the preview")
    if key == "moon":
        lum = frame_luma(first.data, first.bayer)
        d = find_body(lum)
        if d is None or not _whole(d, lum.shape):
            return _moon_close_up(grab, scale, moon, orientation, progress, stop)
    elif key == "sun":
        name = "the Sun"
    radius, ratio = bv.radius_arcsec, axis_ratio(bv)
    phased = bv.illuminated < FULL
    max_blur = MAX_BLUR_PHASE if phased else MAX_BLUR
    radii, errors = [], []
    for f in _frames(grab, stop, seconds, FRAMES, lambda: len(radii) >= MIN_FRAMES):
        try:
            fit = fit_limb(frame_luma(f.data, f.bayer), bv.illuminated, ratio)
            if fit.blur > max_blur * fit.radius:
                raise ScaleError("the disk is too blurred for its size (seeing or focus): measure on a bigger "
                                 "image of it (a longer focal length) or in steadier air")
            if count_clipped(f.data, f.bit_depth) > 0.01 * math.pi * fit.radius ** 2 * bv.illuminated:
                raise ScaleError("the disk is over-exposed (it looks bigger than it is): lower the exposure or "
                                 "the gain")
            radii.append(fit.radius)
        except ScaleError as e:
            errors.append(str(e))
            if not radii and len(errors) >= 2 * MIN_FRAMES:
                break  # (not one good frame yet: say why now)
        progress(f"measuring the disk: {len(radii)} frames")
    if stop():
        raise ScaleError("stopped")
    if len(radii) < MIN_FRAMES:
        raise ScaleError(Counter(errors).most_common(1)[0][0] if errors else "too few frames")
    r, se = _spread(radii)
    real = radius / r
    where = "the Moon's disk" if key == "moon" else name + "'s disk"
    return ScaleResult(scale / real, se / r, len(radii), f"on {where} ({len(radii)} frames)", real,
                       PHASE_ACCURACY if phased else ACCURACY)


def _moon_close_up(grab: Callable, scale: float, moon, orientation: np.ndarray | None,
                   progress: Callable[[str], None], stop: Callable[[], bool]) -> ScaleResult:
    from ..lunar.render import north_up
    from ..lunar.solver import measure_scale, refine_scale
    from ..lunar.tracker import SOLVE_WIDTH, conformal
    from .tracking import small_luma

    view, maps = moon if moon is not None else (None, None)
    if maps is None:
        raise ScaleError("the Moon maps are not downloaded yet (needed to plate solve a part of the Moon)")
    known = orientation is not None
    m0 = conformal(np.asarray(orientation, float), scale) if known else north_up(scale)
    factors, sol = [], None
    for n, f in enumerate(_frames(grab, stop, 60.0, MOON_FRAMES)):
        img, k = small_luma(f.data, SOLVE_WIDTH)
        if sol is None:
            r = measure_scale(img, view, maps, m0 @ np.diag([1 / k[0], 1 / k[1]]), known_orientation=known,
                              progress=lambda t: progress("plate solving at many scales: " + t), stop=stop)
            if not r.ok:
                raise ScaleError("stopped" if r.message == "stopped" else f"the Moon could not be solved at any "
                                 f"scale ({r.message})")
            sol, base = r.solution, r.factor
            factors.append(r.factor)
        else:  # the same field: around the scale found
            progress(f"checking on frame {n + 1} of {MOON_FRAMES}")
            r = refine_scale(img, view, maps, sol.frame.px_to_sky, stop)
            if r.ok:
                factors.append(base * r.factor)
    if stop():
        raise ScaleError("stopped")
    if not factors:
        raise ScaleError("no frames: start the preview")
    f, se = _spread(factors)
    return ScaleResult(1 / f, se / f, len(factors), f"by plate solving the Moon ({len(factors)} frames)", scale * f,
                       SOLVE_ACCURACY)
