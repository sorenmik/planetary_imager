"""ADC helper: measures residual atmospheric dispersion, how far the blue picture of the planet is from the red one."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import cv2
import numpy as np

from .debayer import debayer, shrink
from .tracking import find_disk


@dataclass
class AdcResult:
    dx: float  # B - R, frame px (smoothed)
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


MIN_OUTLINE_PX = 10  # a smaller disk (or a star) has no outline to speak of, and no polar cap either: its centroid


def outline_shift(bgr: np.ndarray, start: tuple[float, float]) -> tuple[float, float] | None:
    """How far the planet's outline is shifted between red and blue (B - R, px), from the first guess `start`.

    The centroids are pulled by whatever is not equally bright in both colours: Mars' polar cap, and the terminator of
    Venus, Mars and Mercury (0.2-0.3″). The limb is a sharp edge at the same place in every colour. So: across the
    outline, find the steepest fall in both colours; the shift that explains the differences all round is the answer.
    Where the fall is not steep (the terminator) or does not fit the rest, it counts less or not at all."""
    half = 2 if max(bgr.shape[:2]) > 500 else 1  # a large disk has pixels to spare
    chans = []
    for ch in (0, 2):
        c = cv2.extractChannel(bgr, ch)
        if half > 1:
            c = cv2.resize(c, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
        c = cv2.GaussianBlur(c.astype(np.float32), (0, 0), 1.0)
        lo, hi = _ranks(c, 0.05, 0.995)
        if hi <= lo:
            return None
        chans.append((c - lo) / (hi - lo))
    blue, red = chans
    h, w = red.shape
    first = np.array(start, float) / half
    shift = first
    moved = cv2.warpAffine(blue, np.float32([[1, 0, -shift[0]], [0, 1, -shift[1]]]), (w, h),
                           borderMode=cv2.BORDER_REPLICATE)
    lum = (moved + red) / 2
    mask = cv2.compare(lum, 0.35, cv2.CMP_GT)
    size = math.sqrt(cv2.countNonZero(mask))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if size < MIN_OUTLINE_PX or not contours:
        return None
    pts = max(contours, key=len)[:, 0, :]
    pts = pts[np.linspace(0, len(pts) - 1, min(len(pts), 360)).astype(int)]
    # the direction outwards at each point of the outline
    lum = cv2.GaussianBlur(lum, (0, 0), max(1.0, size / 25))
    n = -np.stack([cv2.Sobel(lum, cv2.CV_32F, *d, ksize=5)[pts[:, 1], pts[:, 0]] for d in ((1, 0), (0, 1))], axis=1)
    n /= np.hypot(n[:, 0], n[:, 1])[:, None] + 1e-9
    reach = max(4.0, min(14.0, size / 4))  # px on both sides of the outline
    along = np.arange(-reach, reach + 0.01, 0.5, dtype=np.float32)
    mx, my = (pts[:, i:i + 1] + n[:, i:i + 1] * along for i in (0, 1))
    k = max(3, len(pts) // 60) | 1  # neighbours on the outline averaged, against the noise

    def edge(img: np.ndarray, d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Where the brightness falls most steeply across the outline (px), and how good an edge that is (0..1)."""
        p = cv2.remap(img, (mx + d[0]).astype(np.float32), (my + d[1]).astype(np.float32), cv2.INTER_LINEAR,
                      borderMode=cv2.BORDER_REPLICATE)
        p = cv2.blur(np.vstack([p[-k:], p, p[:k]]), (1, k))[k:-k]
        fall, at = np.maximum(p[:, :-2] - p[:, 2:], 0), along[1:-1]
        j = np.argmax(fall, axis=1)
        top = fall[np.arange(len(fall)), j]
        w = np.maximum(fall - top[:, None] / 2, 0) * (np.abs(at - at[j][:, None]) <= reach / 2)
        e = (w * at).sum(axis=1) / (w.sum(axis=1) + 1e-9)
        steep = top / (p.max(axis=1) - p.min(axis=1) + 1e-6)
        steep = steep / (np.percentile(steep, 90) + 1e-9)
        return e, np.where((np.abs(e) < 0.8 * reach) & (top > np.percentile(top, 90) / 4), steep, 0)

    er, good_r = edge(red, np.zeros(2))
    a = np.column_stack([n, np.ones(len(n))])
    for _ in range(3):
        eb, good_b = edge(blue, shift)
        good = np.minimum(np.minimum(good_b, good_r), 1)
        w0 = w = np.where(good > 0.6, good, 0) ** 2
        if np.count_nonzero(w0) < 8:
            return None
        # blue - red across the outline = shift · outwards + a little more all round (limb darkening, seeing)
        for _ in range(4):
            aw = a * w[:, None]
            x = np.linalg.solve(a.T @ aw + np.diag([1e-3, 1e-3, 1.0]) * w.sum(), aw.T @ (eb - er))
            off = np.abs(eb - er - a @ x)
            w = w0 * np.clip(1 - (off / (5 * (np.median(off[w0 > 0]) + 0.02))) ** 2, 0, 1) ** 2
        shift = shift + x[:2]
    if math.dist(shift, first) > max(4.0, size / 4):  # (it has found something else)
        return None
    return float(shift[0]) * half, float(shift[1]) * half


def dispersion_vector(raw: np.ndarray, bayer: str | None) -> tuple[float, float, tuple[float, float]] | None:
    """Single-frame (dx, dy) = blue - red in frame pixels, by the outline, or the centroids of a very small object."""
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
    # the colours are needed inside the mask only, and a little around it for the outline: demosaic just this box (at full
    # resolution, so that blue and red are measured on the same pixels)
    right, bottom = min(mask.shape[1], mx + mw + 4), min(mask.shape[0], my + mh + 4)
    mx, my = max(0, mx - 4), max(0, my - 4)
    mw, mh = right - mx, bottom - my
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
    dx, dy = outline_shift(bgr, (bx - rx, by - ry)) or (bx - rx, by - ry)
    return dx, dy, (x0 + (bx + rx) / 2, y0 + (by + ry) / 2)


class AdcAssistant:
    def __init__(self, alpha: float = 0.15) -> None:
        self.alpha = alpha
        self._v: np.ndarray | None = None
        self.best: float | None = None
        self.history: list[tuple[float, float]] = []  # (seconds since the first reading, size of the shift in px)
        self._t0 = 0.0

    def reset(self) -> None:
        self._v, self.best = None, None
        self.history.clear()

    def update(self, raw: np.ndarray, bayer: str | None, t: float | None = None) -> AdcResult | None:
        """t: when, in seconds (None: now)."""
        r = dispersion_vector(raw, bayer)
        if r is None:
            return None
        dx, dy, c = r
        v = np.array([dx, dy])
        self._v = v if self._v is None else (1 - self.alpha) * self._v + self.alpha * v
        res = AdcResult(float(self._v[0]), float(self._v[1]), dx, dy, c)
        t = time.monotonic() if t is None else t
        if not self.history:
            self._t0 = t
        self.history.append((t - self._t0, res.magnitude))
        if len(self.history) > 2000:
            del self.history[:1000]
        if len(self.history) > 10:
            self.best = res.magnitude if self.best is None else min(self.best, res.magnitude)
        return res

    @property
    def trend(self) -> float:
        """Negative = improving (magnitude falling) over the last ~30 samples."""
        h = [v for _, v in self.history[-30:]]
        if len(h) < 10:
            return 0.0
        return float(np.polyfit(np.arange(len(h)), h, 1)[0])
