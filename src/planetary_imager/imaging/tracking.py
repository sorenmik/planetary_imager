"""Object localisation: planetary disk centroid and lunar feature (phase-correlation) tracking."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class Disk:
    cx: float  # in the coordinates of the image given
    cy: float
    radius: float  # equivalent radius sqrt(area/pi)
    bbox: tuple[int, int, int, int]  # x, y, w, h
    bg: float
    peak: float
    fill: float  # fraction of the image covered (moon ~ 1)

    @property
    def center(self) -> tuple[float, float]:
        return self.cx, self.cy


def find_disk(img: np.ndarray, min_snr: float = 8.0, min_area: int = 12) -> Disk | None:
    """Locate a bright object on dark sky by thresholded intensity-weighted moments."""
    if img.size == 0:
        return None
    small = img if img.dtype == np.float32 else img.astype(np.float32)
    bg = float(np.percentile(small, 5))
    peak = float(np.percentile(small, 99.7))
    noise = float(np.std(small[small <= np.percentile(small, 50)])) + 1e-3
    if peak - bg < min_snr * noise:
        return None
    thr = bg + 0.3 * (peak - bg)
    mask = (small > thr).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return None
    # largest component (ignores hot pixels and moons)
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    area = int(stats[k, cv2.CC_STAT_AREA])
    if area < min_area:
        return None
    x, y, w, h = (int(stats[k, i]) for i in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH, cv2.CC_STAT_HEIGHT))
    pad = max(2, int(0.15 * max(w, h)))
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(small.shape[1], x + w + pad), min(small.shape[0], y + h + pad)
    sub = np.clip(small[y0:y1, x0:x1] - thr, 0, None)
    m = cv2.moments(sub)
    if m["m00"] <= 0:
        return None
    cx, cy = m["m10"] / m["m00"] + x0, m["m01"] / m["m00"] + y0
    return Disk(cx, cy, float(np.sqrt(area / np.pi)), (x, y, w, h), bg, peak, area / small.size)


def locate_disk(data: np.ndarray, coarse: int = 256) -> Disk | None:
    """Fast ``find_disk`` for a raw frame (Bayer, mono or BGR), in frame pixels.

    The disk is found on a small area-averaged copy (long side ``coarse`` px), then its centre is
    refined with moments on the full-resolution pixels around it only. Used for every frame in the
    acquisition thread, so it must stay cheap whatever the ROI size.
    """
    h, w = data.shape[:2]
    if h < 4 or w < 4:
        return None
    f = min(1.0, coarse / max(h, w))
    small = data if f == 1.0 else cv2.resize(data, (max(1, round(w * f)), max(1, round(h * f))),
                                                interpolation=cv2.INTER_AREA)
    small = small.astype(np.float32)
    if small.ndim == 3:
        small = small.mean(axis=2)
    sx, sy = small.shape[1] / w, small.shape[0] / h  # coarse px per frame px
    d = find_disk(small)
    if d is None:
        return None
    thr = d.bg + 0.3 * (d.peak - d.bg)  # same threshold as find_disk, in pixel-value units
    x, y, bw, bh = d.bbox
    pad = max(2, int(0.15 * max(bw, bh))) + 1
    x0 = max(0, int((x - pad) / sx)) & ~1
    y0 = max(0, int((y - pad) / sy)) & ~1
    x1 = min(w, int(np.ceil((x + bw + pad) / sx)))
    y1 = min(h, int(np.ceil((y + bh + pad) / sy)))
    sub = data[y0:y1, x0:x1]
    # 2x2 sums (Bayer-safe), back to mean pixel units so the coarse threshold applies
    hh, ww = sub.shape[0] // 2 * 2, sub.shape[1] // 2 * 2
    s = sub[:hh, :ww].astype(np.float32)
    if s.ndim == 3:
        s = s.mean(axis=2)
    b = (s[0::2, 0::2] + s[0::2, 1::2] + s[1::2, 0::2] + s[1::2, 1::2]) * 0.25
    m = cv2.moments(np.clip(b - thr, 0, None))
    if m["m00"] <= 0:
        cx, cy = (d.cx + 0.5) / sx - 0.5, (d.cy + 0.5) / sy - 0.5
    else:  # pixel (i, j) of b covers frame px x0+2j .. x0+2j+1, centre x0+2j+0.5
        cx, cy = x0 + 2 * m["m10"] / m["m00"] + 0.5, y0 + 2 * m["m01"] / m["m00"] + 0.5
    return Disk(cx, cy, d.radius / sx, (int(x / sx), int(y / sy), int(bw / sx), int(bh / sy)),
                d.bg, d.peak, d.fill)


def small_luma(data: np.ndarray, width: int = 320) -> tuple[np.ndarray, float]:
    """Small float copy of a frame for whole-frame matching, and its scale (small px per frame px).
    Area averaging also blends the Bayer pattern into luminance."""
    if data.ndim == 3:
        data = data.mean(axis=2)
    h, w = data.shape
    f = min(1.0, width / w)
    small = cv2.resize(data, (max(16, int(w * f)), max(16, int(h * f))), interpolation=cv2.INTER_AREA)
    return small.astype(np.float32), f


def phase_shift(a: np.ndarray, b: np.ndarray) -> tuple[float, float, float]:
    """Shift (dx, dy, response) such that b ≈ a shifted by (dx, dy)."""
    a = a.astype(np.float32) - float(a.mean())
    b = b.astype(np.float32) - float(b.mean())
    win = cv2.createHanningWindow((a.shape[1], a.shape[0]), cv2.CV_32F)
    (dx, dy), r = cv2.phaseCorrelate(a, b, win)
    return dx, dy, r
