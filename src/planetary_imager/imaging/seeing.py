"""Seeing in arcseconds, from how the planet's image dances.

The air bends the light of the whole telescope a little this way and that: the image moves. How far it moves
depends on the size of the steady cells of air, Fried's parameter r0, and on the aperture D. For Kolmogorov
turbulence the centroid moves, on each axis, by

    σ² = 0.17 (λ/D)² (D/r0)^(5/3)        (Tokovinin 2002, "G-tilt"; λ cancels out: the motion is achromatic)

so r0 = D (σ² / (0.17 (λ/D)²))^(−3/5), and the seeing, as the FWHM of a long exposure at 500 nm, is
0.98 λ / r0. This is the same physics as a seeing monitor (DIMM), with one aperture: the app measures the
planet's centre in every frame anyway (the stabiliser).

What it cannot tell apart, and how it is handled:

* **Drift and periodic error** of the mount are slow: a straight line is taken out of each window of a few
  seconds.
* **Wind shake and mount vibration** look like seeing and make it read worse. A sharp image with a poor
  reading means shake.
* **Long exposures** average the motion: an exposure T keeps, of the motion's variance, the share
  2/x (1 − (1 − e^(−x)) / x) with x = T / time scale (a motion that forgets itself exponentially). When
  the time scale is measured, the reading is divided by that share (at most by 3: beyond, it is too
  uncertain and the reading says so).
* **The outer scale** (the largest eddies, tens of metres) damps the motion of a large aperture a little: the
  reading is a little too good, more so for large telescopes.

The **time scale** is how long the motion takes to change: the lag at which its autocorrelation falls to 1/e.
Exposures well below it freeze the image; the exposure advice measures the same thing on the image's detail.
"""
from __future__ import annotations

import collections
import math
import threading
from dataclasses import dataclass

import numpy as np

TILT_COEF = 0.17  # one axis, G-tilt (centroid)
LAMBDA_M = 0.5e-6  # the seeing is given at 500 nm
WINDOW_S = 5.0  # each reading uses this many seconds of positions
MIN_SAMPLES = 40
MAX_FWHM = 10.0  # arcsec: worse than any night one observes in. A star out of focus (its middle jumps), or wind
MIN_SPAN_S = 2.0
STALE_S = 1.0  # no centre for so long: the planet is gone (clouds, a slew), and the last centres say nothing about now
MAX_DT_TAU_S = 0.02  # the time scale needs samples at least this close together
ARCSEC = math.pi / 180 / 3600
MIN_KEPT = 1 / 3  # the least share of the motion an exposure may keep for the reading to be corrected


@dataclass(frozen=True)
class SeeingReading:
    fwhm_arcsec: float  # seeing at 500 nm
    r0_m: float  # Fried's parameter at 500 nm
    motion_arcsec: float  # image motion, rms per axis
    tau_ms: float | None  # the motion's time scale (None: frames too far apart)
    samples: int
    averaged: bool = False  # the exposures are long for this air: the reading is too good, by an unknown amount


def seeing_from_motion(sigma_arcsec: float, aperture_m: float) -> tuple[float, float]:
    """(seeing FWHM at 500 nm in arcsec, r0 in metres) from the image motion per axis (arcsec rms)."""
    sig = sigma_arcsec * ARCSEC
    lam_d = LAMBDA_M / aperture_m
    r0 = aperture_m * (sig * sig / (TILT_COEF * lam_d * lam_d)) ** (-3 / 5)
    return 0.98 * LAMBDA_M / r0 / ARCSEC, r0


def motion_from_seeing(fwhm_arcsec: float, aperture_m: float) -> float:
    """The image motion per axis (arcsec rms) that seeing of this FWHM (at 500 nm) gives this aperture."""
    r0 = 0.98 * LAMBDA_M / (fwhm_arcsec * ARCSEC)
    lam_d = LAMBDA_M / aperture_m
    return math.sqrt(TILT_COEF) * lam_d * (aperture_m / r0) ** (5 / 6) / ARCSEC


def kept_share(exposure_s: float, tau_s: float) -> float:
    """The share of the motion's variance an exposure of exposure_s keeps (time scale tau_s)."""
    x = exposure_s / max(1e-9, tau_s)
    if x < 1e-4:
        return 1.0
    return 2 / x * (1 - (1 - math.exp(-x)) / x)


def _time_scale(t: np.ndarray, r: np.ndarray) -> float | None:
    """Lag (s) where the autocorrelation of the residuals r (n x 2) falls to 1/e, from evenly spaced samples."""
    dt = float(np.median(np.diff(t)))
    if dt <= 0 or dt > MAX_DT_TAU_S or len(t) < 50:
        return None
    v = (r * r).sum()
    if v <= 0:
        return None
    for lag in range(1, len(t) // 4):
        c = float((r[lag:] * r[:-lag]).sum()) / v * len(t) / (len(t) - lag)
        if c < 1 / math.e:
            prev = float((r[lag - 1:] * r[:len(t) - lag + 1]).sum()) / v * len(t) / (len(t) - lag + 1) if lag > 1 else 1.0
            frac = (prev - 1 / math.e) / max(1e-9, prev - c)
            return (lag - 1 + frac) * dt
    return None


class SeeingMonitor:
    """Positions of the planet's centre in; seeing readings out (Qt-free)."""

    def __init__(self, window_s: float = WINDOW_S) -> None:
        self.window_s = window_s
        self._p: collections.deque[tuple[float, float, float]] = collections.deque()
        self._lock = threading.Lock()  # (fed by the acquisition thread, read by the GUI)

    def clear(self) -> None:
        with self._lock:
            self._p.clear()

    def add(self, t: float, x: float, y: float) -> None:
        """A centre (sensor pixels, the same frame of reference throughout) at UTC time t."""
        with self._lock:
            if self._p and t <= self._p[-1][0]:
                return
            self._p.append((t, x, y))
            while self._p and self._p[0][0] < t - self.window_s:
                self._p.popleft()

    def reading(self, scale_arcsec_px: float | None, aperture_mm: float,
                exposure_s: float = 0.0, now: float | None = None) -> SeeingReading | None:
        """The seeing from the last window_s of centres; exposure_s: the frames' exposure (to correct the
        motion it averages away); now: the time of the newest frame, to leave out centres from before the planet was
        lost."""
        with self._lock:
            if not self._p or self._p[-1][0] - self._p[0][0] < MIN_SPAN_S or len(self._p) < MIN_SAMPLES:
                return None
            if now is not None and now - self._p[-1][0] > STALE_S:
                return None
            a = np.array(self._p)
        if not scale_arcsec_px or aperture_mm <= 0:
            return None
        t, xy = a[:, 0] - a[0, 0], a[:, 1:]
        if t[-1] < MIN_SPAN_S:
            return None
        # a straight line out of each axis: the mount's drift and periodic error
        coef = np.polyfit(t, xy, 1)
        r = xy - (np.outer(t, coef[0]) + coef[1])
        # a jump (the ROI or the mount moved the image, a lost frame of the disk): no reading
        if np.abs(r).max() > 8 * max(1e-6, float(r.std())) + 3:
            return None
        var = float((r * r).mean(axis=0).mean())
        if var <= 0:
            return None
        tau = _time_scale(t, r)
        averaged = False
        if exposure_s > 0 and tau is not None:
            kept = kept_share(exposure_s, tau)
            averaged = kept < MIN_KEPT
            var /= max(MIN_KEPT, kept)
        sigma = math.sqrt(var) * scale_arcsec_px
        fwhm, r0 = seeing_from_motion(sigma, aperture_mm / 1000)
        if fwhm > MAX_FWHM:
            return None
        return SeeingReading(fwhm, r0, sigma, None if tau is None else tau * 1000, len(t), averaged)
