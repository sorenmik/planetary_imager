"""ADC helper: measures residual atmospheric dispersion as the blue-minus-red centroid vector."""
from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from .debayer import debayer, shrink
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


def _ranks(img: np.ndarray, *fractions: float) -> list[float]:
    """Values at the given ranks (0..1) of ``img``. They only set a background level and a threshold, so a
    large image is sampled on a grid and the ranks come from one partial sort (np.percentile sorts it all)."""
    step = int(np.sqrt(img.size / 16384)) | 1
    v = img[::step, ::step].ravel() if step > 1 else img.ravel()
    idx = [round(f * (v.size - 1)) for f in fractions]
    v = np.partition(v, idx)
    return [float(v[i]) for i in idx]


def dispersion_vector(raw: np.ndarray, bayer: str | None) -> tuple[float, float, tuple[float, float]] | None:
    """Single-frame (dx, dy) = centroid_B - centroid_R in frame pixels."""
    fh, fw = raw.shape[:2]
    if min(fh, fw) < 2:
        return None
    # where the planet is: only a box around it is needed, so a small copy of the frame will do
    f = min(1.0, 128 / max(fh, fw))
    small = shrink(raw, max(1, round(fw * f)), max(1, round(fh * f)))
    d = find_disk(small if small.ndim == 2 else small.mean(axis=2))
    if d is None or d.fill > 0.6:
        return None
    x, y, w, h = (v / f for v in d.bbox)
    m = max(8, 0.35 * max(w, h))
    x0, y0 = max(0, int(x - m)) & ~1, max(0, int(y - m)) & ~1
    x1, y1 = min(fw, math.ceil(x + w + m)), min(fh, math.ceil(y + h + m))
    sub = raw[y0:y1 - (y1 - y0) % 2, x0:x1 - (x1 - x0) % 2]  # whole 2x2 blocks
    # the planet and a little around it, from the 2x2 means (Bayer: luminance): a quarter of the pixels
    lum = cv2.resize(sub, (sub.shape[1] // 2, sub.shape[0] // 2), interpolation=cv2.INTER_AREA)
    if lum.ndim == 3:
        lum = lum.sum(axis=2, dtype=np.float32)
    bg, pk = _ranks(lum, 0.05, 0.995)
    mask = cv2.dilate(cv2.compare(lum, bg + 0.1 * (pk - bg), cv2.CMP_GT), np.ones((5, 5), np.uint8))
    mx, my, mw, mh = cv2.boundingRect(mask)
    if mw == 0:
        return None
    # the colours are needed inside the mask only: demosaic just its box (at full resolution, so that blue
    # and red are measured on the same pixels)
    x0, y0 = x0 + 2 * mx, y0 + 2 * my
    bgr = debayer(sub[2 * my:2 * (my + mh), 2 * mx:2 * (mx + mw)], bayer)
    mask = cv2.resize(mask[my:my + mh, mx:mx + mw], (2 * mw, 2 * mh), interpolation=cv2.INTER_NEAREST)
    cents = []
    for ch in (0, 2):  # B, R
        c = cv2.extractChannel(bgr, ch)
        # background off; unsigned pixels stop at 0 by themselves, and outside the mask the result is 0
        mo = cv2.moments(cv2.subtract(c, _ranks(c, 0.05)[0], mask=mask))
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
