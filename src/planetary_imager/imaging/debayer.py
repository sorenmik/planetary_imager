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
        h, w = raw.shape[0] // 2 * 2, raw.shape[1] // 2 * 2
        g = raw[:h, :w].astype(np.float32)
    return g[0::2, 0::2] + g[0::2, 1::2] + g[1::2, 0::2] + g[1::2, 1::2]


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

