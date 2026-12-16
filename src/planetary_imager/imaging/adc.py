"""ADC helper: measures residual atmospheric dispersion as the blue-minus-red centroid vector."""
from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from .debayer import bin2_luma, debayer
from .tracking import find_disk


@dataclass
class AdcResult:
    dx: float  # B - R centroid, frame px (smoothed)
    dy: float
    raw_dx: float
    raw_dy: float
    center: tuple[float, float]  # object centre in frame px

    @property
    def magnitude(self) -> float:
        return math.hypot(self.dx, self.dy)

    @property
    def angle_deg(self) -> float:
        return math.degrees(math.atan2(self.dy, self.dx))


def dispersion_vector(raw: np.ndarray, bayer: str | None) -> tuple[float, float, tuple[float, float]] | None:
    """Single-frame (dx, dy) = centroid_B - centroid_R in frame pixels."""
    lum = bin2_luma(raw)
    d = find_disk(lum)
    if d is None or d.fill > 0.6:
        return None
    x, y, w, h = d.bbox
    m = max(4, int(0.35 * max(w, h)))
    x0, y0 = max(0, (x - m) * 2) & ~1, max(0, (y - m) * 2) & ~1
    x1, y1 = min(raw.shape[1], (x + w + m) * 2), min(raw.shape[0], (y + h + m) * 2)
    sub = raw[y0:y1, x0:x1]
    bgr = debayer(sub, bayer).astype(np.float32)
    lumf = bgr.sum(axis=2)
    bg = np.percentile(lumf, 5)
    pk = np.percentile(lumf, 99.5)
    mask = (lumf > bg + 0.1 * (pk - bg)).astype(np.uint8)
    mask = cv2.dilate(mask, np.ones((7, 7), np.uint8)).astype(bool)
    cents = []
    for ch in (0, 2):  # B, R
        c = bgr[..., ch]
        c = np.clip(c - np.percentile(c, 5), 0, None) * mask
        mo = cv2.moments(c)
        if mo["m00"] <= 0:
            return None
        cents.append((mo["m10"] / mo["m00"], mo["m01"] / mo["m00"]))
    (bx, by), (rx, ry) = cents
    return bx - rx, by - ry, (x0 + (bx + rx) / 2, y0 + (by + ry) / 2)


class AdcAssistant:
    def __init__(self, alpha: float = 0.15) -> None:
        self.alpha = alpha
        self._v: np.ndarray | None = None
        self.best: float | None = None
        self.history: list[float] = []

    def reset(self) -> None:
        self._v, self.best = None, None
        self.history.clear()

    def update(self, raw: np.ndarray, bayer: str | None) -> AdcResult | None:
        r = dispersion_vector(raw, bayer)
        if r is None:
            return None
        dx, dy, c = r
        v = np.array([dx, dy])
        self._v = v if self._v is None else (1 - self.alpha) * self._v + self.alpha * v
        res = AdcResult(float(self._v[0]), float(self._v[1]), dx, dy, c)
        self.history.append(res.magnitude)
        if len(self.history) > 2000:
            del self.history[:1000]
        if len(self.history) > 10:
            self.best = res.magnitude if self.best is None else min(self.best, res.magnitude)
        return res

    @property
    def trend(self) -> float:
        """Negative = improving (magnitude falling) over the last ~30 samples."""
        h = self.history[-30:]
        if len(h) < 10:
            return 0.0
        return float(np.polyfit(np.arange(len(h)), h, 1)[0])
