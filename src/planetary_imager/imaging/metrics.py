"""Sharpness metrics and the focus assistant."""
from __future__ import annotations

import collections
import functools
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


class FocusAssistant:
    """Rolling sharpness history with a seeing-robust percentile curve and best-so-far memory."""

    def __init__(self, window_s: float = 1.5, percentile: float = 90.0, history_s: float = 300.0) -> None:
        self.window_s = window_s
        self.percentile = percentile
        self.history_s = history_s
        self.samples: collections.deque[FocusSample] = collections.deque()
        self._window: collections.deque[tuple[float, float]] = collections.deque()
        self.best = 0.0
        self.best_t: float | None = None

    def reset_best(self) -> None:
        self.best, self.best_t = 0.0, None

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

    @property
    def percent_of_best(self) -> float:
        if not self.samples or self.best <= 0:
            return 0.0
        return 100.0 * self.samples[-1].smooth / self.best
