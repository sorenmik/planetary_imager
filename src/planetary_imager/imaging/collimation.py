"""SCT collimation analysis: defocused donut, in-focus star symmetry and planet-limb hint.

All functions take a float32 luminance image (e.g. ``debayer.bin2_luma``) and return
vectors in that image's pixel frame (x right, y down; angles in degrees, atan2(y, x)).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .tracking import find_disk


# --------------------------------------------------------------------------- donut
@dataclass
class DonutResult:
    outer: tuple[float, float]
    outer_r: float
    inner: tuple[float, float]
    inner_r: float

    @property
    def offset(self) -> tuple[float, float]:
        return self.inner[0] - self.outer[0], self.inner[1] - self.outer[1]

    @property
    def offset_frac(self) -> float:
        """Shadow offset as a fraction of the outer radius (goal < 0.02)."""
        return math.hypot(*self.offset) / self.outer_r

    @property
    def angle_deg(self) -> float:
        return math.degrees(math.atan2(self.offset[1], self.offset[0]))


def analyze_donut(lum: np.ndarray) -> DonutResult | None:
    img = cv2.GaussianBlur(lum.astype(np.float32), (0, 0), 1.0)
    bg = float(np.percentile(img, 10))
    pk = float(np.percentile(img, 99.8))
    if pk - bg <= 0:
        return None
    mask = (img > bg + 0.35 * (pk - bg)).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if n <= 1:
        return None
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    ring = (labels == k).astype(np.uint8)
    contours, _ = cv2.findContours(ring, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    outer = max(contours, key=cv2.contourArea)
    filled = np.zeros_like(ring)
    cv2.drawContours(filled, [outer], -1, 1, -1)
    mo = cv2.moments(filled, binaryImage=True)
    if mo["m00"] < 50:
        return None
    ocx, ocy = mo["m10"] / mo["m00"], mo["m01"] / mo["m00"]
    orad = math.sqrt(mo["m00"] / math.pi)
    hole = (filled & (1 - ring)).astype(np.uint8)
    hole = cv2.morphologyEx(hole, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n2, l2, s2, _ = cv2.connectedComponentsWithStats(hole)
    if n2 <= 1:
        return None
    k2 = 1 + int(np.argmax(s2[1:, cv2.CC_STAT_AREA]))
    mh = cv2.moments((l2 == k2).astype(np.uint8), binaryImage=True)
    if mh["m00"] < 10:
        return None
    return DonutResult((ocx, ocy), orad, (mh["m10"] / mh["m00"], mh["m01"] / mh["m00"]), math.sqrt(mh["m00"] / math.pi))


# --------------------------------------------------------------------------- in-focus star
@dataclass
class StarSymmetry:
    peak: tuple[float, float]
    fwhm: float
    vector: tuple[float, float]  # ring centroid - core, in units of FWHM

    @property
    def magnitude(self) -> float:
        return math.hypot(*self.vector)

    @property
    def angle_deg(self) -> float:
        return math.degrees(math.atan2(self.vector[1], self.vector[0]))


def analyze_star(lum: np.ndarray) -> StarSymmetry | None:
    img = lum.astype(np.float32)
    bg = float(np.median(img))
    img = np.clip(img - bg, 0, None)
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
    half = (sm > mx / 2).sum()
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
    confidence: float  # 0..1 from the stability of phi across sub-batches
    widths: np.ndarray  # mean edge width per angle
    angles_deg: np.ndarray
    frames: int


def limb_widths(lum: np.ndarray, n_angles: int = 36) -> np.ndarray | None:
    """Outer limb fall-off width (50 % -> 10 % of the local edge brightness, px) along radial rays.

    The outer half of the edge is dominated by the PSF; a comatic flare stretches it on one
    side only, while seeing broadens all sides alike.
    """
    d = find_disk(lum)
    if d is None or d.fill > 0.5 or d.radius < 12:
        return None
    img = cv2.GaussianBlur(lum.astype(np.float32), (0, 0), 0.7)
    R = d.radius
    step = 0.25
    rs = np.arange(0.6 * R, 1.6 * R, step, dtype=np.float32)
    th = np.radians(np.arange(n_angles) * 360.0 / n_angles).astype(np.float32)
    mx = (d.cx + np.cos(th)[:, None] * rs[None, :]).astype(np.float32)
    my = (d.cy + np.sin(th)[:, None] * rs[None, :]).astype(np.float32)
    prof = cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    out = np.full(n_angles, np.nan, np.float32)
    bg = d.bg
    for i, p in enumerate(prof):
        q = p - bg
        ipk = int(np.argmax(q))
        edge = float(q[ipk])
        if edge <= 0:
            continue
        q = q / edge
        tail = q[ipk:]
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
        W = np.nanmean(np.vstack(rows), axis=0)
        th = np.radians(np.arange(self.n_angles) * 360.0 / self.n_angles)
        ok = np.isfinite(W)
        A = np.column_stack([np.ones(ok.sum()), np.cos(th[ok]), np.sin(th[ok])])
        (a, b, c), *_ = np.linalg.lstsq(A, W[ok], rcond=None)
        return a, b, c, W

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
        return LimbHint(math.degrees(phi), math.hypot(b, c) / max(a, 1e-6), float(R), W,
                        np.arange(self.n_angles) * 360.0 / self.n_angles, len(keep))
