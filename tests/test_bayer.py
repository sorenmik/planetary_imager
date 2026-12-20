import numpy as np
import pytest

from planetary_imager.hardware.camera import shift_bayer
from planetary_imager.imaging.debayer import debayer


def test_shift_bayer():
    assert shift_bayer("RGGB", 0, 0) == "RGGB"
    assert shift_bayer("RGGB", 1, 0) == "GRBG"
    assert shift_bayer("RGGB", 0, 1) == "GBRG"
    assert shift_bayer("RGGB", 1, 1) == "BGGR"
    assert shift_bayer("RGGB", 2, 4) == "RGGB"


@pytest.mark.parametrize("pattern", ["RGGB", "BGGR", "GRBG", "GBRG"])
def test_debayer_red(pattern):
    raw = np.zeros((8, 8), np.uint8)
    for dy in (0, 1):
        for dx in (0, 1):
            if pattern[dy * 2 + dx] == "R":
                raw[dy::2, dx::2] = 200
    bgr = debayer(raw, pattern)
    assert bgr[4, 4, 2] == 200 and bgr[4, 4, 0] == 0 and bgr[4, 4, 1] == 0


def _preview_reference(d, bayer, max_side, stretch, gamma):
    """The live preview written plainly in numpy (what preview_bgr computes faster with OpenCV)."""
    import cv2

    if d.dtype == np.uint16:
        d = (d >> 8).astype(np.uint8)
    h, w = d.shape[0] // 2 * 2, d.shape[1] // 2 * 2
    planes = {}
    for i, (dy, dx) in enumerate(((0, 0), (0, 1), (1, 0), (1, 1))):
        planes.setdefault(bayer[i], []).append(d[dy:h:2, dx:w:2].astype(np.uint16))
    g = (planes["G"][0] + planes["G"][1]) // 2
    img = np.dstack([planes["B"][0], g, planes["R"][0]]).astype(np.uint8)
    if max(img.shape[:2]) > max_side:
        f = max_side / max(img.shape[:2])
        img = cv2.resize(img, (int(img.shape[1] * f), int(img.shape[0] * f)), interpolation=cv2.INTER_AREA)
    if stretch:
        lo, hi = np.percentile(img, (0.5, 99.9))
        img = np.clip((img.astype(np.float32) - lo) * (255.0 / max(1.0, hi - lo)), 0, 255).astype(np.uint8)
    if gamma != 1.0:
        img = cv2.LUT(img, (np.linspace(0, 1, 256) ** (1 / gamma) * 255).astype(np.uint8))
    return img


@pytest.mark.parametrize("pattern", ["RGGB", "BGGR", "GRBG", "GBRG"])
@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_preview_superpixel_matches_reference(pattern, dtype):
    from planetary_imager.gui.live_view import preview_bgr
    from planetary_imager.hardware.camera import Frame, Roi

    rng = np.random.default_rng(1)
    hi = 255 if dtype == np.uint8 else 65535
    for shape in ((480, 640), (241, 321)):  # (odd sizes: the last row / column is left out)
        d = rng.integers(0, hi + 1, shape, dtype=dtype)
        fr = Frame(d, Roi(0, 0, shape[1], shape[0], 1), pattern, 0.0, 0)
        for max_side, stretch, gamma in ((300, False, 1.0), (200, True, 1.0), (300, True, 0.6), (100, False, 2.2)):
            img, scale = preview_bgr(fr, max_side, stretch, gamma)
            assert np.array_equal(img, _preview_reference(d, pattern, max_side, stretch, gamma))
