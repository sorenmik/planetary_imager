"""Collimation analysis: defocused donut, in-focus star symmetry and planet-limb hint.

All functions take a float32 luminance image (e.g. ``debayer.bin2_luma``) and return
vectors in that image's pixel frame (x right, y down; angles in degrees, atan2(y, x)).

Coma shows on opposite sides: a defocused star's shadow is off to one side, and in focus the flare points to the
other. The functions say what they see; the Collimation tab turns the flare round, so that every method gives the
same error for the same telescope.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .tracking import find_disk


def _percentiles(img: np.ndarray, *qs: float) -> list[float]:
    """np.percentile(img, q) for each q, the same numbers, without sorting the whole image (that was half
    the time of an analysis on a full frame): a grid sample brackets each rank, and only the pixels inside
    the bracket are sorted. (Exact, not sampled: the donut's threshold, and so its rim, depends on the 99.8 %
    level, which a sample of the image only estimates.)"""
    n = img.size
    step = int(np.sqrt(n / 65536)) | 1
    if step == 1:
        return [float(np.percentile(img, q)) for q in qs]  # (one q at a time: an array of qs rounds otherwise)
    flat = img.reshape(-1)
    s = np.sort(img[::step, ::step].ravel())
    out = []
    for q in qs:
        # between the k-th and (k+1)-th smallest, at t, with numpy's own arithmetic (so: the same numbers)
        f = q / 100
        pos = n * f + (1 + f * -1) - 1
        k = min(max(math.floor(pos), 0), n - 1)
        k1, t = min(k + 1, n - 1), pos - math.floor(pos)
        j, d = int(f * (s.size - 1)), max(64, s.size // 100)
        lo, hi = s[max(0, j - d)], s[min(s.size - 1, j + d + 1)]
        below = cv2.countNonZero(cv2.compare(img, float(lo), cv2.CMP_LT))
        sub = flat[(flat >= lo) & (flat <= hi)]
        if not below <= k <= k1 < below + sub.size:  # (the sample missed: sort it all)
            out.append(float(np.percentile(img, q)))
            continue
        v = np.partition(sub, (k - below, k1 - below))
        a, b = v[k - below], v[k1 - below]
        out.append(float(a + (b - a) * v.dtype.type(t) if t < 0.5 else b - (b - a) * v.dtype.type(1 - t)))
    return out


# --------------------------------------------------------------------------- donut
@dataclass
class DonutResult:
    outer: tuple[float, float]
    outer_r: float
    inner: tuple[float, float]
    inner_r: float
    # brightness slope across the ring, (b, c) / a of a plane I = a + b x + c y fitted with x, y in units of
    # the outer radius (method used for LSST donut checks). With coma the ring is compressed - thinner and
    # brighter - on the side the shadow is offset toward, so this points the same way as ``offset``.
    tilt: tuple[float, float] = (0.0, 0.0)

    @property
    def offset(self) -> tuple[float, float]:
        return self.inner[0] - self.outer[0], self.inner[1] - self.outer[1]

    @property
    def offset_vec(self) -> tuple[float, float]:
        """Shadow offset as a vector in units of the outer radius."""
        ox, oy = self.offset
        return ox / self.outer_r, oy / self.outer_r

    @property
    def offset_frac(self) -> float:
        """Shadow offset as a fraction of the outer radius (goal < 0.02)."""
        return math.hypot(*self.offset) / self.outer_r

    @property
    def angle_deg(self) -> float:
        return math.degrees(math.atan2(self.offset[1], self.offset[0]))


# The ring is cut out twice. First at a low level, as the thin side of the ring can be several times dimmer than the
# bright one (a large error): at one level for the whole ring the dim side would be cut away, and the error read too
# small. Then at this part of the brightness the ring has *there*, so that both sides lose the same.
_FIRST_LEVELS = (0.12, 0.2, 0.35)  # of the brightest; a higher one when light in the shadow closes the hole
_EDGE_LEVEL = 0.4


def _cut_ring(mask: np.ndarray):
    """The largest thing in a mask, if it is a ring: its pixels (ys, xs), centre and radius, and its hole's centre and radius."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if n <= 1:
        return None
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    # the rest needs only the ring's box (a few % of a frame), with a rim so the contours see it whole; the
    # shadow lies inside the ring, so the opening below sees all of it too. Positions in the box: + (x0, y0)
    x, y, w, h = (int(stats[k, i]) for i in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH,
                                              cv2.CC_STAT_HEIGHT))
    x0, y0 = max(0, x - 2), max(0, y - 2)
    ring = (labels[y0:y + h + 2, x0:x + w + 2] == k).astype(np.uint8)
    contours, _ = cv2.findContours(ring, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    outer = max(contours, key=cv2.contourArea)
    filled = np.zeros_like(ring)
    cv2.drawContours(filled, [outer], -1, 1, -1)
    mo = cv2.moments(filled, binaryImage=True)
    if mo["m00"] < 50:
        return None
    hole = filled & (1 - ring)
    hole = cv2.morphologyEx(hole, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n2, l2, s2, _ = cv2.connectedComponentsWithStats(hole)
    if n2 <= 1:
        return None
    k2 = 1 + int(np.argmax(s2[1:, cv2.CC_STAT_AREA]))
    mh = cv2.moments((l2 == k2).astype(np.uint8), binaryImage=True)
    if mh["m00"] < 10:
        return None
    ys, xs = np.nonzero(ring)
    return ((ys + y0, xs + x0), (mo["m10"] / mo["m00"] + x0, mo["m01"] / mo["m00"] + y0), math.sqrt(mo["m00"] / math.pi),
            (mh["m10"] / mh["m00"] + x0, mh["m01"] / mh["m00"] + y0), math.sqrt(mh["m00"] / math.pi))


def _ring_slope(lum: np.ndarray, bg: float, ring) -> tuple[float, float, float]:
    """The plane a + b x + c y through the ring's brightness, x and y from its centre in units of its radius. (Fitted on
    the raw image: the blur would smear the edges.)"""
    (ys, xs), (cx, cy), r = ring[:3]
    A = np.column_stack([np.ones(len(xs)), (xs - cx) / r, (ys - cy) / r])
    (a, b, c), *_ = np.linalg.lstsq(A, lum[ys, xs].astype(np.float64) - bg, rcond=None)
    return float(a), float(b), float(c)


def analyze_donut(lum: np.ndarray) -> DonutResult | None:
    img = cv2.GaussianBlur(lum.astype(np.float32), (0, 0), 1.0)
    bg, mid, pk = _percentiles(img, 10, 50, 99.8)
    if pk - bg <= 0:
        return None
    floor = 6 * (mid - bg) / 1.28  # the sky's noise (its 10 % and 50 % levels are 1.28 sigma apart)
    ring = None
    for level in _FIRST_LEVELS:
        ring = _cut_ring(cv2.compare(img, bg + max(level * (pk - bg), min(floor, 0.35 * (pk - bg))), cv2.CMP_GT))
        if ring is not None and ring[4] > 0.1 * ring[2]:
            break
    if ring is None:
        return None
    a, b, c = _ring_slope(lum, bg, ring)
    if a > 0:
        # again, at a part of the brightness the ring has there
        (cx, cy), r = ring[1], ring[2]
        x0, y0 = max(0, int(cx - 1.4 * r) - 3), max(0, int(cy - 1.4 * r) - 3)
        box = img[y0:int(cy + 1.4 * r) + 4, x0:int(cx + 1.4 * r) + 4]
        yy, xx = np.ogrid[y0:y0 + box.shape[0], x0:x0 + box.shape[1]]
        there = np.maximum(a + b * (xx - cx) / r + c * (yy - cy) / r, 0.1 * a)
        again = _cut_ring((box - bg > np.maximum(_EDGE_LEVEL * there, min(floor, 0.35 * a))).astype(np.uint8))
        if again is not None:
            (ys, xs), (ox, oy), r, (ix, iy), ri = again
            ring = (ys + y0, xs + x0), (ox + x0, oy + y0), r, (ix + x0, iy + y0), ri
            a, b, c = _ring_slope(lum, bg, ring)
    tilt = (b / a, c / a) if a > 0 else (0.0, 0.0)
    return DonutResult(ring[1], ring[2], ring[3], ring[4], tilt)


def star_kind(lum: np.ndarray, max_star_px: float) -> str | None:
    """What the picture shows, to choose the method: "donut" (a star far out of focus), "star" (one in focus, at most
    max_star_px wide), or None: a planet, clouds, nothing. Saturn has dark gaps too, but not in its middle."""
    d = analyze_donut(lum)
    if d is not None and d.outer_r >= 8 and d.offset_frac < 0.35 and 0.1 < d.inner_r / d.outer_r < 0.8:
        return "donut"
    v = cv2.GaussianBlur(lum.astype(np.float32), (0, 0), 1.0)
    bg = _percentiles(v, 50)[0]
    noise = 1.5 * _percentiles(cv2.absdiff(v, bg), 50)[0]
    top = float(v.max()) - bg
    if top < max(10 * noise, 3.0):
        return None
    # Mars' polar cap is so bright that only the cap is above half of the maximum: look at a lower level too
    if 2 * math.sqrt(cv2.countNonZero(cv2.compare(v, bg + 0.2 * top, cv2.CMP_GT)) / math.pi) > 1.7 * max_star_px:
        return None
    s = analyze_star(lum)
    return "star" if s is not None and s.fwhm <= max_star_px else None


def tilt_agreement(offset_vec: tuple[float, float], tilt: tuple[float, float],
                   min_tilt: float = 0.03) -> str:
    """Cross-check of the two donut measurements: 'agrees', 'disagrees' or 'too small to tell'."""
    if math.hypot(*tilt) < min_tilt or math.hypot(*offset_vec) < 0.005:
        return "too small to tell"
    d = math.degrees(math.atan2(tilt[1], tilt[0]) - math.atan2(offset_vec[1], offset_vec[0]))
    d = (d + 180) % 360 - 180
    return "agrees" if abs(d) < 45 else "disagrees"


# --------------------------------------------------------------------------- screw model
@dataclass
class ScrewModel:
    """What each collimation screw does: the change of the error vector per turn (clockwise seen from the
    front of the telescope = positive), learned by turning each screw a known amount.

    Error vectors are in the image frame, in the units of the measurement (donut: fraction of the radius).
    """

    responses: list[tuple[float, float]]

    @property
    def ok(self) -> bool:
        """Learned responses must span the plane (otherwise the error cannot be corrected)."""
        if len(self.responses) < 2:
            return False
        D = np.array(self.responses, float).T  # 2 x n
        s = np.linalg.svd(D, compute_uv=False)
        return bool(s[-1] > 0.15 * s[0] and s[0] > 0)

    def recommend(self, error: tuple[float, float], max_screws: int = 2) -> list[tuple[int, float]]:
        """Turns (screw index, turns; + = clockwise) that bring ``error`` to zero.

        Uses two screws (the pair needing the least turning). Two of three are always enough for a 2-D
        error; CCD Inspector does the same to reduce the risk of loosening the secondary.
        """
        e = np.array(error, float)
        R = [np.array(r, float) for r in self.responses]
        best: tuple[float, list[tuple[int, float]]] | None = None
        n = len(R)
        if max_screws >= 2:
            for i in range(n):
                for j in range(i + 1, n):
                    M = np.column_stack([R[i], R[j]])
                    if abs(np.linalg.det(M)) < 1e-9:
                        continue
                    t = np.linalg.solve(M, -e)
                    cost = float(np.abs(t).sum())
                    if best is None or cost < best[0]:
                        best = (cost, [(i, float(t[0])), (j, float(t[1]))])
        if best is None:  # fall back to least-squares over all screws
            D = np.column_stack(R)
            t = -np.linalg.pinv(D) @ e
            return [(k, float(v)) for k, v in enumerate(t)]
        return [(k, v) for k, v in best[1] if abs(v) > 1e-4]


# --------------------------------------------------------------------------- in-focus star
@dataclass
class StarSymmetry:
    peak: tuple[float, float]
    fwhm: float
    vector: tuple[float, float]  # ring centroid - core, in units of FWHM: where the flare points

    @property
    def magnitude(self) -> float:
        return math.hypot(*self.vector)

    @property
    def angle_deg(self) -> float:
        return math.degrees(math.atan2(self.vector[1], self.vector[0]))


def analyze_star(lum: np.ndarray) -> StarSymmetry | None:
    img = lum if lum.dtype == np.float32 else lum.astype(np.float32)
    bg = _percentiles(img, 50)[0]  # (the median)
    img = cv2.max(cv2.subtract(img, bg), 0.0)
    sm = cv2.GaussianBlur(img, (0, 0), 1.0)
    _, mx, _, (px, py) = cv2.minMaxLoc(sm)
    if mx <= 0:
        return None
    # core centroid in a small box
    r0 = 3
    y0, x0 = max(0, py - r0), max(0, px - r0)
    core = img[y0:py + r0 + 1, x0:px + r0 + 1]
    mc = cv2.moments(core)
    if mc["m00"] <= 0:
        return None
    cx, cy = mc["m10"] / mc["m00"] + x0, mc["m01"] / mc["m00"] + y0
    half = cv2.countNonZero(cv2.compare(sm, mx / 2, cv2.CMP_GT))
    fwhm = max(1.0, 2 * math.sqrt(half / math.pi))
    R = int(5 * fwhm) + 3
    yy, xx = np.mgrid[-R:R + 1, -R:R + 1]
    rr = np.hypot(xx, yy)
    ys, xs = int(round(cy)) - R, int(round(cx)) - R
    if ys < 0 or xs < 0 or ys + 2 * R + 1 > img.shape[0] or xs + 2 * R + 1 > img.shape[1]:
        return None
    sub = img[ys:ys + 2 * R + 1, xs:xs + 2 * R + 1]
    ringw = sub * ((rr > 0.75 * fwhm) & (rr < 4 * fwhm))
    s = ringw.sum()
    if s <= 0:
        return None
    gx = (ringw * (xx + xs + R)).sum() / s - cx
    gy = (ringw * (yy + ys + R)).sum() / s - cy
    return StarSymmetry((cx, cy), fwhm, (gx / fwhm, gy / fwhm))


# --------------------------------------------------------------------------- planet limb
@dataclass
class LimbHint:
    angle_deg: float  # direction of the softer/flared limb (coma direction)
    strength: float  # b/a of w(theta) = a + b cos(theta - phi)
    flare: float  # b: how much wider the limb is there, px (seeing and focus change a, and leave this)
    confidence: float  # 0..1 from the stability of phi across sub-batches
    widths: np.ndarray  # mean edge width per angle
    angles_deg: np.ndarray
    frames: int


LIMB_CLIP = 0.35  # profiles are clipped at this fraction of the disk's interior brightness


def limb_widths(lum: np.ndarray, n_angles: int = 36) -> np.ndarray | None:
    """Outer limb fall-off width (px) along radial rays, measured on a clipped profile.

    Coma moves part of the light toward one side: there the limb gets a faint outer *tail*, while on
    the opposite side a dimmer *shelf* appears just inside the edge (the light that moved inward). A
    plain 50 % -> 10 % width sees both and comes out nearly symmetric. Clipping each profile at
    ``LIMB_CLIP`` × the interior brightness (as a saturated image would) hides the inner shelf and keeps
    the outer tail, so the one-sided width works at any exposure. Seeing broadens all sides alike.
    """
    d = find_disk(lum)
    if d is None or d.fill > 0.5 or d.radius < 12:
        return None
    img = cv2.GaussianBlur(lum.astype(np.float32), (0, 0), 0.7)
    R = d.radius
    step = 0.25
    rs = np.arange(0.4 * R, 1.6 * R, step, dtype=np.float32)
    th = np.radians(np.arange(n_angles) * 360.0 / n_angles).astype(np.float32)
    mx = (d.cx + np.cos(th)[:, None] * rs[None, :]).astype(np.float32)
    my = (d.cy + np.sin(th)[:, None] * rs[None, :]).astype(np.float32)
    prof = cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    inner = (rs >= 0.45 * R) & (rs <= 0.75 * R)  # interior reference, clear of the limb and any shelf
    out = np.full(n_angles, np.nan, np.float32)
    bg = d.bg
    for i, p in enumerate(prof):
        q = p - bg
        ref = float(np.median(q[inner]))
        if ref <= 0:
            continue
        q = np.minimum(q, LIMB_CLIP * ref) / (LIMB_CLIP * ref)
        top = np.where(q >= 0.999)[0]
        if not len(top):
            continue
        tail = q[top[-1]:]  # from the outer end of the (clipped) plateau
        i5 = np.where(tail <= 0.5)[0]
        i1 = np.where(tail <= 0.1)[0]
        if not len(i5) or not len(i1):
            continue
        out[i] = (i1[0] - i5[0]) * step
    return out


@dataclass
class LimbAnalyzer:
    """Accumulates limb widths over the sharpest frames and fits the one-sided (coma) term."""

    n_angles: int = 36
    keep_fraction: float = 0.15
    _rows: list[tuple[float, np.ndarray]] = field(default_factory=list)

    def reset(self) -> None:
        self._rows.clear()

    def add(self, lum: np.ndarray, sharpness: float) -> None:
        w = limb_widths(lum, self.n_angles)
        if w is not None and np.isfinite(w).sum() > self.n_angles * 0.7:
            self._rows.append((sharpness, w))

    @property
    def count(self) -> int:
        return len(self._rows)

    def _fit(self, rows: list[np.ndarray]) -> tuple[float, float, float, np.ndarray]:
        all_ = np.vstack(rows)
        n = np.isfinite(all_).sum(axis=0)
        W = np.where(n > 0, np.nansum(all_, axis=0) / np.maximum(n, 1), np.nan)
        th = np.radians(np.arange(self.n_angles) * 360.0 / self.n_angles)
        A = np.column_stack([np.ones(self.n_angles), np.cos(th), np.sin(th)])
        seen = ok = np.isfinite(W)
        for _ in range(6):
            abc, *_ = np.linalg.lstsq(A[ok], W[ok], rcond=None)
            # once more without the places that do not belong to the limb: Saturn's rings, a moon beside it
            off = np.abs(W - A @ abc)
            near = seen & (off < max(0.15 * np.median(W[seen]), 4.4 * np.median(off[ok])))
            if (near == ok).all() or near.sum() < self.n_angles / 2:
                break
            ok = near
        a, b, c = abc
        return float(a), float(b), float(c), W

    def result(self) -> LimbHint | None:
        if len(self._rows) < 10:
            return None
        rows = sorted(self._rows, key=lambda r: -r[0])
        keep = [w for _, w in rows[: max(10, int(len(rows) * self.keep_fraction))]]
        a, b, c, W = self._fit(keep)
        phi = math.atan2(c, b)
        # stability: fit sub-batches
        k = 4
        phis = []
        for i in range(k):
            sub = keep[i::k]
            if len(sub) >= 2:
                _, bb, cc, _ = self._fit(sub)
                phis.append(math.atan2(cc, bb))
        R = abs(np.mean(np.exp(1j * np.array(phis)))) if phis else 0.0
        return LimbHint(math.degrees(phi), math.hypot(b, c) / max(a, 1e-6), math.hypot(b, c), float(R), W,
                        np.arange(self.n_angles) * 360.0 / self.n_angles, len(keep))
