"""Fine detail and noise in a raw frame, measured without a noise bias.

Every 2 × 2 cell of a sensor holds two pixels that see the same picture with independent noise: the two
green pixels of a colour sensor, or two diagonal pixels of a mono one. Their cross-spectrum is the
picture's power spectrum, free of noise on average (the noise of one pixel has nothing in common with its
neighbour's), and each pixel's own spectrum minus the cross-spectrum is the noise. So, in a band of fine
detail:

* ``signal``: the power of the detail (cross-spectrum), unbiased however noisy the frame;
* ``noise``: the noise power in the same band, from the same frame;
* ``rank``: the power in the same band of the other two pixels of each cell (red and blue, or the other
  diagonal), with noise of its own. Choosing frames by ``rank`` and measuring them by ``signal`` keeps the
  measurement free of selection bias (a frame picked because its noise happened to look like detail). It
  is their own power, not their cross-spectrum: red and blue detail can be opposite (a red spot is bright
  in red and dark in blue), which makes the cross-spectrum negative and smaller the sharper the frame. The
  noise in the own power is about the same in every frame, so it does not change the order.

Used by the exposure advice (a fast burst: how fast the seeing blurs the detail) and the stack's S/N (how
much detail and noise each frame brings). The planet's box is cut out first, so its size is the planet's,
not the frame's.
"""
from __future__ import annotations

import functools
from dataclasses import dataclass

import cv2
import numpy as np

WAVELENGTH_UM = 0.55  # for the diffraction cutoff (a colour camera's green pixels; good enough for L)
BAND = (0.2, 0.6)  # the detail band, as fractions of the diffraction cutoff
MAX_BAND_HI = 0.42  # but never closer than this to the half-resolution grid's Nyquist (0.5 cycles/px)
DEFAULT_BAND = (0.08, 0.3)  # cycles per half-resolution pixel, when the optics are not known


@dataclass(frozen=True)
class Detail:
    signal: float  # power of the fine detail (noise-free on average; can come out slightly negative)
    noise: float  # noise power in the same band, per pixel of one half-resolution grid
    rank: float  # the band's power on the other pixel pair (independent noise), for choosing frames
    level: float  # mean pixel value in the box (ADU)


def pairs(bayer: str | None) -> tuple[tuple[tuple[int, int], tuple[int, int]], tuple[tuple[int, int], tuple[int, int]]]:
    """((measure pair), (rank pair)): each a pair of (row, col) positions in the 2 × 2 cell."""
    cells = ((0, 0), (0, 1), (1, 0), (1, 1))
    if bayer is None:
        return ((0, 0), (1, 1)), ((0, 1), (1, 0))
    greens = tuple(p for p, c in zip(cells, bayer) if c == "G")
    others = tuple(p for p, c in zip(cells, bayer) if c != "G")
    return (greens[0], greens[1]), (others[0], others[1])


def band_for(aperture_mm: float, focal_mm: float, pixel_um: float, binning: int = 1) -> tuple[float, float]:
    """The detail band in cycles per half-resolution pixel (one of the cell's pixels per 2 × 2 cell)."""
    if aperture_mm <= 0 or focal_mm <= 0 or pixel_um <= 0:
        return DEFAULT_BAND
    # diffraction cutoff: D / (lambda f) cycles per unit length on the sensor; a half-resolution pixel is
    # 2 binned pixels
    cutoff = aperture_mm / (WAVELENGTH_UM * 1e-3 * focal_mm) * (2 * pixel_um * binning * 1e-3)
    lo, hi = BAND[0] * cutoff, min(BAND[1] * cutoff, MAX_BAND_HI)
    if hi - lo < 0.04:  # very coarse sampling: the band would vanish
        lo = max(0.02, hi - 0.15)
    return lo, hi


@functools.lru_cache(maxsize=16)
def _grids(h: int, w: int, lo: float, hi: float, dy: float, dx: float):
    """Window, band mask and the phase that lines the second pixel's grid up with the first's (it sits
    (dy, dx) half-resolution pixels further on)."""
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.rfftfreq(w)[None, :]
    r = np.hypot(fx, fy)
    m = (r >= lo) & (r <= hi)
    phase = np.exp(2j * np.pi * (fy * dy + fx * dx))
    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    return win, m, phase[m], max(1, int(m.sum()))


def _fast(n: int, up: bool = False) -> int:
    """The next size with a fast Fourier transform (2, 3 and 5 as factors: 113 takes 9 times as long as 120)."""
    if up:
        return cv2.getOptimalDFTSize(n)
    while n > 8 and cv2.getOptimalDFTSize(n) != n:
        n -= 1
    return n


def planet_box(data: np.ndarray, centre: tuple[float, float] | None, radius: float | None,
               max_side: int = 512) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the part to measure, in frame pixels, even-aligned: the planet's disk with a margin,
    or the middle of the frame for the Moon and the Sun (or when no disk is known)."""
    fh, fw = data.shape[:2]
    if centre is not None and radius:
        half = int(min(max_side / 2, _fast(int(1.25 * radius + 8), up=True)))
        cx, cy = centre
    else:
        half = _fast(int(min(max_side, fw, fh) / 2))
        cx, cy = fw / 2, fh / 2
    x0 = int(max(0, min(fw - 2 * half, cx - half))) & ~1
    y0 = int(max(0, min(fh - 2 * half, cy - half))) & ~1
    return x0, y0, min(2 * half, fw - x0) & ~1, min(2 * half, fh - y0) & ~1


def disk_box(data: np.ndarray, centre: tuple[float, float] | None, radius: float | None,
             max_side: int = 512) -> tuple[int, int, int, int]:
    """Like planet_box, but a square inside the disk: the limb (a sharp edge with a great deal of fine-scale
    power that is not surface detail) stays out of the measurement. The window tapers the square's corners."""
    if centre is None or not radius or radius < 20:
        return planet_box(data, centre, radius, max_side)
    fh, fw = data.shape[:2]
    half = _fast(int(min(max_side / 2, 0.68 * radius)))
    cx, cy = centre
    x0 = int(max(0, min(fw - 2 * half, cx - half))) & ~1
    y0 = int(max(0, min(fh - 2 * half, cy - half))) & ~1
    return x0, y0, min(2 * half, fw - x0) & ~1, min(2 * half, fh - y0) & ~1


def _band(a: np.ndarray, win, m) -> np.ndarray:
    """The spectrum of a grid in the band (as np.fft.rfft2, to 1e-7, in a third to half of its time)."""
    x = cv2.multiply(cv2.subtract(a, float(cv2.mean(a)[0])), win)
    return cv2.dft(x, flags=cv2.DFT_COMPLEX_OUTPUT)[:, :a.shape[1] // 2 + 1].view(np.complex64)[..., 0][m]


def _cross(a: np.ndarray, b: np.ndarray, win, m, phase) -> tuple[float, float]:
    """(cross power, mean own power) of two grids in the band."""
    fa, fb = _band(np.ascontiguousarray(a), win, m), _band(np.ascontiguousarray(b), win, m)
    cross = float(np.mean((fa * np.conj(fb) * phase).real))
    own = float(np.mean(fa.real ** 2 + fa.imag ** 2 + fb.real ** 2 + fb.imag ** 2)) / 2
    return cross, own


def measure(data: np.ndarray, bayer: str | None, band: tuple[float, float] = DEFAULT_BAND,
            box: tuple[int, int, int, int] | None = None) -> Detail:
    """The detail and noise of one raw frame (2-D, Bayer or mono), or of a sum of frames."""
    if data.ndim != 2:
        raise ValueError("a raw (Bayer or mono) frame is needed")
    if box is not None:
        x, y, w, h = box
        data = data[y:y + h, x:x + w]
    d = data.astype(np.float32, copy=False)
    h2, w2 = d.shape[0] // 2, d.shape[1] // 2
    if h2 < 8 or w2 < 8:
        return Detail(0.0, 0.0, 0.0, float(d.mean()) if d.size else 0.0)
    (p1, p2), (q1, q2) = pairs(bayer)
    out = []
    for (r1, c1), (r2, c2) in ((p1, p2), (q1, q2)):
        a = d[r1:2 * h2:2, c1:2 * w2:2]
        b = d[r2:2 * h2:2, c2:2 * w2:2]
        win, m, phase, n = _grids(h2, w2, float(band[0]), float(band[1]), (r2 - r1) / 2, (c2 - c1) / 2)
        out.append(_cross(a, b, win, m, phase))
    (sig, own), (_, rank) = out
    return Detail(sig, max(0.0, own - sig), rank, float(cv2.mean(d)[0]))
