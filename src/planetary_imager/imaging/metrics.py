"""Sharpness metrics and the focus assistant."""
from __future__ import annotations

import collections
import functools
import math
from dataclasses import dataclass

import cv2
import numpy as np

from .tracking import find_disk


def _region(img: np.ndarray) -> np.ndarray:
    """Crop to the object's bounding box (plus margin) if a disk is found and small."""
    d = find_disk(img)
    if d is None or d.fill > 0.5:
        return img
    x, y, w, h = d.bbox
    m = max(4, int(0.2 * max(w, h)))
    return img[max(0, y - m):y + h + m, max(0, x - m):x + w + m]


def laplacian(img: np.ndarray) -> float:
    """Variance of the Laplacian normalised by mean^2 (exposure independent)."""
    img = cv2.GaussianBlur(img, (0, 0), 0.8)  # suppress pixel noise
    lap = cv2.Laplacian(img, cv2.CV_32F, ksize=3)
    mu = float(img.mean()) + 1e-6
    return float(lap.var()) / mu**2


def brenner(img: np.ndarray) -> float:
    img = cv2.GaussianBlur(img, (0, 0), 0.8)
    d = img[:, 2:] - img[:, :-2]
    mu = float(img.mean()) + 1e-6
    return float((d * d).mean()) / mu**2


@functools.lru_cache(maxsize=8)
def _fft_band(h: int, w: int, fh: int, fw: int, lo: float, hi: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Window for an h x w image, and the [lo, hi] annulus and all-but-DC weights for its fh x fw spectrum
    (flat, one weight for the real and one for the imaginary part of every frequency)."""
    r = np.hypot(np.fft.fftfreq(fw)[None, :], np.fft.fftfreq(fh)[:, None]) / 0.5
    flat = lambda m: np.repeat(m.ravel(), 2).astype(np.float32)  # noqa: E731
    return cv2.createHanningWindow((w, h), cv2.CV_32F), flat((r > lo) & (r < hi)), flat(r > 0.01)


def fft_hf(img: np.ndarray, lo: float = 0.12, hi: float = 0.45) -> float:
    """Fraction of spectral power in the [lo, hi] x Nyquist annulus (DC excluded)."""
    h, w = img.shape
    # the planet's box has a different size every time, and odd sizes make a slow FFT: the windowed
    # image is padded with zeros to the next fast size (the same spectrum, sampled a little finer)
    fh, fw = cv2.getOptimalDFTSize(h), cv2.getOptimalDFTSize(w)
    win, band, tot = _fft_band(h, w, fh, fw, lo, hi)
    x = cv2.multiply(cv2.subtract(img, float(cv2.mean(img)[0])), win)
    x = cv2.copyMakeBorder(x, 0, fh - h, 0, fw - w, cv2.BORDER_CONSTANT, value=0)
    f = cv2.dft(x, flags=cv2.DFT_COMPLEX_OUTPUT).ravel()
    p = cv2.multiply(f, f).ravel()
    return float(p.dot(band) / (p.dot(tot) + 1e-12)) * 100


METRICS = {"laplacian": laplacian, "brenner": brenner, "fft": fft_hf}


def sharpness(lum: np.ndarray, method: str = "laplacian", crop: bool = True) -> float:
    img = _region(lum) if crop else lum
    if min(img.shape) < 8:
        return 0.0
    return METRICS[method](img.astype(np.float32, copy=False))


@dataclass
class FocusSample:
    t: float
    value: float
    smooth: float


#: "in focus" from this % of the best on: in steady focus the seeing alone moves the reading between about 80 and 100 %.
#: (Brenner changes less with the seeing, and with the focus)
GOOD_FOCUS_PCT = {"laplacian": 85, "brenner": 90, "fft": 85}


def _stretches(t: np.ndarray, so: np.ndarray, seconds: float) -> list[tuple[float, float]]:
    """From when to when it was so without a break, for at least so many seconds (and four pictures)."""
    edge = np.flatnonzero(np.diff(np.concatenate([[False], so, [False]]).astype(np.int8)))
    return [(t[a], t[b - 1]) for a, b in zip(edge[::2], edge[1::2]) if t[b - 1] - t[a] >= seconds and b - a >= 4]


class FocusAssistant:
    """Rolling sharpness history with a seeing-robust percentile curve and best-so-far memory."""

    # through focus: twice away from the best, with the best between. Away is the curve below this part of the best for this
    # long (poor seeing alone makes shorter dips), or
    FELL, FELL_S = 0.8, 1.5
    # every single picture far below it for a shorter time: after a quick turn the curve, a percentile over 1.5 s, has not
    # fallen yet. (No planet in steady focus did that in 2 minutes, also in 3" seeing; out of focus it is 0.05 to 0.15)
    FAR, FAR_S = 0.3, 0.7
    NEAR = 0.9  # and a picture as good as this is at the best

    def __init__(self, window_s: float = 1.5, percentile: float = 90.0, history_s: float = 300.0) -> None:
        self.window_s = window_s
        self.percentile = percentile
        self.history_s = history_s
        self.samples: collections.deque[FocusSample] = collections.deque()
        self._window: collections.deque[tuple[float, float]] = collections.deque()
        self.best = 0.0
        self.best_t: float | None = None
        self._since = -math.inf  # the samples from here on belong to this best
        self._through_at: float | None = None  # the best when the curve had gone through focus

    def reset_best(self) -> None:
        self.best, self.best_t = 0.0, None
        self._through_at = None
        self._since = self.samples[-1].t if self.samples else -math.inf
        self._window.clear()

    def clear(self) -> None:
        self.samples.clear()
        self._window.clear()
        self.reset_best()

    def add(self, t: float, value: float) -> FocusSample:
        self._window.append((t, value))
        while self._window and self._window[0][0] < t - self.window_s:
            self._window.popleft()
        smooth = float(np.percentile([v for _, v in self._window], self.percentile))
        s = FocusSample(t, value, smooth)
        self.samples.append(s)
        while self.samples and self.samples[0].t < t - self.history_s:
            self.samples.popleft()
        if smooth > self.best and len(self._window) >= 3:
            self.best, self.best_t = smooth, t
        return s

    def through_focus(self) -> bool:
        """The curve has risen to its best and fallen again: only then is the best known to be the focus. Before that it is
        just the best so far, and the reading is 100 % wherever the focuser stands."""
        if self._through_at is not None and self.best > 1.25 * self._through_at:
            self._through_at = None  # much better now: that was not the focus
        if self._through_at is None and self.best > 0:
            t, value, smooth = np.array([(s.t, s.value, s.smooth) for s in self.samples if s.t > self._since]).reshape(-1, 3).T
            away = _stretches(t, smooth < self.FELL * self.best, self.FELL_S) \
                + _stretches(t, value < self.FAR * self.best, self.FAR_S)
            if away:  # (not "before and after the time of the best": who starts near focus had the best at the start)
                first_end, last_start = min(b for _, b in away), max(a for a, _ in away)
                at_best = t[value >= self.NEAR * self.best]
                if ((at_best > first_end) & (at_best < last_start)).any():
                    self._through_at = self.best
        return self._through_at is not None

    @property
    def percent_of_best(self) -> float:
        if not self.samples or self.best <= 0:
            return 0.0
        return 100.0 * self.samples[-1].smooth / self.best
