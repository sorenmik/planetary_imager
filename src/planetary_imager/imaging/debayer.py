"""Bayer helpers. Pattern names are the sensor's 2x2 top-left block (RGGB = red at (0,0))."""
from __future__ import annotations

import cv2
import numpy as np

_TO_BGR = {
    "RGGB": cv2.COLOR_BayerRGGB2BGR,
    "BGGR": cv2.COLOR_BayerBGGR2BGR,
    "GRBG": cv2.COLOR_BayerGRBG2BGR,
    "GBRG": cv2.COLOR_BayerGBRG2BGR,
}


def debayer(raw: np.ndarray, pattern: str | None) -> np.ndarray:
    """Bilinear demosaic to BGR (same dtype). Mono/RGB input is passed through as BGR."""
    if raw.ndim == 3:
        return raw
    if not pattern:
        return cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
    return cv2.cvtColor(raw, _TO_BGR[pattern])


def bin2_luma(raw: np.ndarray) -> np.ndarray:
    """2x2 sum of a bayer/mono frame -> float32 luminance at half resolution (bayer-safe)."""
    if raw.ndim == 3:
        g = raw.astype(np.float32).sum(axis=2)
        h, w = g.shape[0] // 2 * 2, g.shape[1] // 2 * 2
        g = g[:h, :w]
    else:
        # row pairs are added while converting to float, so no full-size float copy is made (3-4x faster)
        h, w = raw.shape[0] // 2 * 2, raw.shape[1] // 2 * 2
        g = cv2.add(raw[0:h:2, :w], raw[1:h:2, :w], dtype=cv2.CV_32F)
        return g[:, 0::2] + g[:, 1::2]
    return g[0::2, 0::2] + g[0::2, 1::2] + g[1::2, 0::2] + g[1::2, 1::2]


def _shrink_blocks(sw: int, sh: int, w: int, h: int) -> int:
    """Side of the block means shrink() takes first (0: none)."""
    k = int(min(sw / w, sh / h) / 2) & ~1
    return k if k >= 2 and (sw % w or sh % h) else 0


def shrink_cover(sw: int, sh: int, w: int, h: int) -> tuple[int, int]:
    """The part (width, height from the top left corner) of an ``sw`` x ``sh`` image that shrink() spreads
    over its ``w`` x ``h`` copy. Pixel centres map as OpenCV's resize does, edge onto edge:
    x_img = (x_copy + 0.5) * cover_w / w - 0.5, and the same down the rows with their own factor."""
    k = _shrink_blocks(sw, sh, w, h)
    return (sw // k * k, sh // k * k) if k else (sw, sh)


def shrink(img: np.ndarray, w: int, h: int) -> np.ndarray:
    """Area-averaged float32 copy of ``img``, ``w`` x ``h`` px: cv2.resize(INTER_AREA), but fast.

    OpenCV's area resize is 4-10x slower for a fractional factor than for a whole one. So a frame that
    needs a fractional factor of 4 or more is first reduced to k x k block means, k an even whole number
    (each block holds every Bayer colour equally often) that leaves a factor of 2 or more for the slow
    resize, which then only sees a small image. Up to k - 1 rows and columns at the bottom and right edge
    do not fill a block and are left out: the copy shows shrink_cover() of the image, not all of it.
    """
    sh, sw = img.shape[:2]
    k = _shrink_blocks(sw, sh, w, h)
    if k:
        ch, cw = sh // k, sw // k
        # to float before the second step, so that 8-bit data is not rounded to whole numbers twice
        img = cv2.resize(img[:ch * k, :cw * k], (cw, ch), interpolation=cv2.INTER_AREA).astype(np.float32)
    return cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32, copy=False)


def luma(frame_data: np.ndarray, max_side: int = 0) -> tuple[np.ndarray, float]:
    """Luminance (float32) for analysis, optionally downsampled so the long side <= max_side.

    Returns (image, scale) where scale = analysis px per frame px.
    """
    img = bin2_luma(frame_data)
    scale = 0.5
    if max_side and max(img.shape) > max_side:
        f = max_side / max(img.shape)
        img = cv2.resize(img, (max(1, int(img.shape[1] * f)), max(1, int(img.shape[0] * f))), interpolation=cv2.INTER_AREA)
        scale *= f
    return img, scale

