"""Object localisation: planetary disk centroid and lunar feature (phase-correlation) tracking."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np

from .debayer import shrink, shrink_cover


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


def _levels(img: np.ndarray) -> tuple[float, float, float]:
    """Background (5 %), peak (99.7 %) and the noise of the darker half of the image.

    They only set a threshold and an SNR test, so a large image is sampled on a grid (an odd step, so that
    raw Bayer data still gives every colour) and the three ranks come from one partial sort.
    """
    step = int(np.sqrt(img.size / 65536)) | 1
    v = img[::step, ::step].ravel() if step > 1 else img.ravel()
    n = v.size - 1
    lo, mid, hi = int(0.05 * n), n // 2, round(0.997 * n)
    v = np.partition(v, (lo, mid, hi))
    return float(v[lo]), float(v[hi]), float(np.std(v[:mid + 1])) + 1e-3


#: find_disk(): how far the object must stand above the rest, in units of the pixels' noise. Noise alone gives a patch at
#: 2 to 3 (behind clouds at a high gain); real objects are above 60, also behind clouds that take 99 % of their light
MIN_CONTRAST = 6.0


def _contrast(img: np.ndarray, patch: np.ndarray, box: tuple[int, int, int, int], area: int) -> float:
    """How far the patch (a mask in the box x, y, w, h) stands above the rest of the image, in units of the noise. That
    is taken from the difference of neighbouring pixels. (The darker half of the image tells nothing at a high gain and a
    low offset: it is all 0 there.)"""
    x, y, w, h = box
    inside = cv2.mean(img[y:y + h, x:x + w], patch)[0]
    rest = (cv2.mean(img)[0] * img.size - inside * area) / max(1, img.size - area)
    d = cv2.absdiff(img[:, 1:], img[:, :-1])
    d = cv2.min(d, 4 * cv2.mean(d)[0] + 1e-6)  # (the edge of the object is no noise)
    return (inside - rest) / (cv2.norm(d) / np.sqrt(2 * d.size) + 1e-3)


def find_disk(img: np.ndarray, min_snr: float = 8.0, min_area: int = 12) -> Disk | None:
    """Locate a bright object on dark sky by thresholded intensity-weighted moments. None when there is only noise."""
    if img.size == 0:
        return None
    small = img if img.dtype == np.float32 else img.astype(np.float32)
    bg, peak, noise = _levels(small)
    if peak - bg < min_snr * noise:
        return None
    thr = bg + 0.3 * (peak - bg)
    mask = cv2.compare(small, thr, cv2.CMP_GT)
    # labelling is the slow step: only the part of the mask that has anything in it is labelled
    mx, my, mw, mh = cv2.boundingRect(mask)
    if mw == 0:
        return None
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask[my:my + mh, mx:mx + mw], connectivity=8)
    if n <= 1:
        return None
    # largest component (ignores hot pixels and moons)
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    area = int(stats[k, cv2.CC_STAT_AREA])
    if area < min_area:
        return None
    x, y, w, h = (int(stats[k, i]) for i in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH, cv2.CC_STAT_HEIGHT))
    patch = cv2.compare(labels[y:y + h, x:x + w], k, cv2.CMP_EQ)
    x, y = x + mx, y + my
    if _contrast(small, patch, (x, y, w, h), area) < MIN_CONTRAST:
        return None
    pad = max(2, int(0.15 * max(w, h)))
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(small.shape[1], x + w + pad), min(small.shape[0], y + h + pad)
    sub = cv2.subtract(small[y0:y1, x0:x1], thr)  # (with cv2.threshold: np.clip is slow on a full frame)
    m = cv2.moments(cv2.threshold(sub, 0, 0, cv2.THRESH_TOZERO)[1])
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
    small = data.astype(np.float32) if f == 1.0 else shrink(data, max(1, round(w * f)), max(1, round(h * f)))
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
    # 2x2 means (Bayer-safe), in pixel units so the coarse threshold applies
    hh, ww = sub.shape[0] // 2, sub.shape[1] // 2
    b = cv2.resize(sub[:hh * 2, :ww * 2], (ww, hh), interpolation=cv2.INTER_AREA)
    if b.ndim == 3:
        b = b.mean(axis=2)
    b = cv2.subtract(b, thr, dtype=cv2.CV_32F)
    m = cv2.moments(cv2.threshold(b, 0, 0, cv2.THRESH_TOZERO)[1])
    if m["m00"] <= 0:
        cx, cy = (d.cx + 0.5) / sx - 0.5, (d.cy + 0.5) / sy - 0.5
    else:  # pixel (i, j) of b covers frame px x0+2j .. x0+2j+1, centre x0+2j+0.5
        cx, cy = x0 + 2 * m["m10"] / m["m00"] + 0.5, y0 + 2 * m["m01"] / m["m00"] + 0.5
    return Disk(cx, cy, d.radius / sx, (int(x / sx), int(y / sy), int(bw / sx), int(bh / sy)),
                d.bg, d.peak, d.fill)


def small_luma(data: np.ndarray, width: int = 320) -> tuple[np.ndarray, tuple[float, float]]:
    """Small float copy of a frame for whole-frame matching, and its scale (small px per frame px) along x
    and along y. Area averaging also blends the Bayer pattern into luminance.

    The two scales differ a little (up to ~0.5 %), because the copy has a whole number of rows: pixel
    centres map as frame x = (small x + 0.5) / scale[0] - 0.5 and frame y = (small y + 0.5) / scale[1] - 0.5
    (small_to_frame), and a shift of (dx, dy) small px is (dx / scale[0], dy / scale[1]) frame px."""
    h, w = data.shape[:2]
    ow, oh = max(16, min(w, width)), max(16, round(h * min(1.0, width / w)))
    small = shrink(data, ow, oh)
    if small.ndim == 3:
        small = small.mean(axis=2)
    cw, ch = shrink_cover(w, h, ow, oh)
    return small, (ow / cw, oh / ch)


def small_to_frame(x: float, y: float, scale: tuple[float, float]) -> tuple[float, float]:
    """Frame px of a place in the small copy (pixel centres at whole numbers in both)."""
    return (x + 0.5) / scale[0] - 0.5, (y + 0.5) / scale[1] - 0.5


def frame_to_small(x: float, y: float, scale: tuple[float, float]) -> tuple[float, float]:
    """Place in the small copy of a frame px."""
    return (x + 0.5) * scale[0] - 0.5, (y + 0.5) * scale[1] - 0.5


def frame_small_luma(frame, width: int = 320) -> tuple[np.ndarray, tuple[float, float]]:
    """small_luma() of a frame's data, kept with the frame (in its meta), so that everything that matches
    the same frame shrinks it once: the surface stabiliser, lock-on, the Moon tracker and the overlays
    drawn on it (different threads: all only read the copy, do not change it). A cropped frame shares the
    meta of the frame it was cut from: the entry says which data it belongs to."""
    c = frame.meta.get("small_luma")
    if c is not None and c[0] is frame.data and c[1] == width:
        return c[2], c[3]
    small, f = small_luma(frame.data, width)
    frame.meta["small_luma"] = (frame.data, width, small, f)
    return small, f


def phase_shift(a: np.ndarray, b: np.ndarray) -> tuple[float, float, float]:
    """Shift (dx, dy, response) such that b ≈ a shifted by (dx, dy)."""
    a = a.astype(np.float32) - float(a.mean())
    b = b.astype(np.float32) - float(b.mean())
    win = cv2.createHanningWindow((a.shape[1], a.shape[0]), cv2.CV_32F)
    (dx, dy), r = cv2.phaseCorrelate(a, b, win)
    return dx, dy, r


#: follow_shift(): a true match gives 0.18 (a faint Sun in 2.5" seeing) to 1, clouds and other places mostly less than
#: 0.12 (a place right next to it on the Moon up to 0.26: after a jump of a whole field, take a new reference)
FOLLOW_MIN_RESPONSE = 0.15


def follow_shift(a: np.ndarray, b: np.ndarray) -> tuple[float, float, float]:
    """phase_shift() for following a surface frame by frame, where every frame counts. cv2.phaseCorrelate takes the
    highest single pixel of the match map, and in 4-24 % of the frames of a seeing-blurred Moon or Sun a lone noise
    pixel is higher than the true peak, which is a few pixels wide. So here the peak is looked for in a smoothed
    map (2 px: with 1 px, 6 % of the frames of a faint Sun still went wrong; none with 1.5 to 3). The response is
    on another scale than phase_shift()'s: see FOLLOW_MIN_RESPONSE."""
    h, w = a.shape
    size = cv2.getOptimalDFTSize(w), cv2.getOptimalDFTSize(h)
    p = cv2.mulSpectrums(_spectrum(b, size), _spectrum(a, size), 0, conjB=True)
    p /= cv2.max(cv2.magnitude(p[..., 0], p[..., 1]), 1e-12)[..., None]
    q = cv2.dft(p, flags=cv2.DFT_INVERSE | cv2.DFT_SCALE | cv2.DFT_REAL_OUTPUT)
    cx, cy = size[0] // 2, size[1] // 2
    q = np.roll(q, (cy, cx), (0, 1))
    _, _, _, (x, y) = cv2.minMaxLoc(cv2.GaussianBlur(q, (9, 9), 2.0))
    x0, y0 = max(0, x - 2), max(0, y - 2)
    k = q[y0:y + 3, x0:x + 3]
    pos = np.maximum(k, 0.0)
    total = max(1e-9, float(pos.sum()))
    dx = x0 + float(pos.sum(0) @ np.arange(k.shape[1])) / total - cx
    dy = y0 + float(pos.sum(1) @ np.arange(k.shape[0])) / total - cy
    return dx, dy, float(k.sum())


def alike(a: np.ndarray, b: np.ndarray, dx: float, dy: float) -> float:
    """Whether b really is a moved by (dx, dy) px: how well the details in their shared part agree (1: the same, about
    0: something else). follow_shift() always finds a shift, and between two different fields its response is no proof:
    above FOLLOW_MIN_RESPONSE in 2 % of the tries with whole frames, 40 % with parts of them. This was at most 0.37
    for 4000 wrong shifts on the Moon and the Sun, and above 0.9 for 99 % of the right ones."""
    h, w = a.shape
    ix, iy = round(dx), round(dy)
    cw, ch = w - abs(ix), h - abs(iy)
    if min(cw, ch) < 30:
        return 0.0
    x, y = max(0, ix), max(0, iy)
    p, q = _details(a)[y - iy:y - iy + ch, x - ix:x - ix + cw], _details(b)[y:y + ch, x:x + cw]
    p, q = p - p.mean(), q - q.mean()
    return float((p * q).sum() / max(1e-9, float(np.sqrt((p * p).sum() * (q * q).sum()))))


def _details(img: np.ndarray) -> np.ndarray:
    f = img.astype(np.float32)
    return cv2.GaussianBlur(f, (0, 0), 1.0) - cv2.GaussianBlur(f, (0, 0), 6.0)


@lru_cache(maxsize=4)
def _window(w: int, h: int) -> np.ndarray:
    return cv2.createHanningWindow((w, h), cv2.CV_32F)


def _spectrum(img: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    h, w = img.shape
    x = (img.astype(np.float32) - float(img.mean())) * _window(w, h)
    if size != (w, h):
        x = cv2.copyMakeBorder(x, 0, size[1] - h, 0, size[0] - w, cv2.BORDER_CONSTANT, value=0)
    return cv2.dft(x, flags=cv2.DFT_COMPLEX_OUTPUT)
