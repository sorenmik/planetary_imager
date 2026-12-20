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


def test_clipped_pixels_are_counted_and_striped_in_the_preview():
    """Clipped pixels are counted on the frame's own values, and the preview stripes them: even a single one in
    a frame that is shown scaled down, but never what only the stretch or gamma made white."""
    from planetary_imager.gui.live_view import ZEBRA_BGR, preview_bgr
    from planetary_imager.hardware.camera import Frame, Roi
    from planetary_imager.imaging.autoexpose import count_clipped

    rng = np.random.default_rng(1)
    d = rng.integers(1000, 30000, (1200, 1600), dtype=np.uint16)
    fr = Frame(d, Roi(0, 0, 1600, 1200, 1), "RGGB", 0.0, 0)
    info = {}
    img, _ = preview_bgr(fr, 400, stretch=True, gamma=2.0, mark_clipped=True, info=info)
    assert not info["clipped"] and count_clipped(d, 16) == 0
    assert not np.all(img == np.array(ZEBRA_BGR, np.uint8), axis=2).any()  # stretched to white, not clipped
    d2 = d.copy()
    d2[600:640, 800:840] = 65535  # a clipped patch ...
    d2[100, 100] = 65535  # ... and one lone pixel
    assert count_clipped(d2, 16) == 40 * 40 + 1
    for phase in (0, 3):
        info = {}
        img, scale = preview_bgr(Frame(d2, fr.roi, "RGGB", 0.0, 0), 400, mark_clipped=True, phase=phase,
                                 info=info)
        zebra = np.all(img == np.array(ZEBRA_BGR, np.uint8), axis=2)
        assert info["clipped"] and zebra.any()
        py, px = int(620 * scale), int(820 * scale)
        assert zebra[py - 4:py + 5, px - 4:px + 5].any() and not zebra[py - 4:py + 5, px - 4:px + 5].all()
        assert not zebra[: int(300 * scale), int(600 * scale):].any()  # nothing elsewhere
    # the lone pixel's preview pixel is striped (as the stripes move past, one phase colours it)
    lone = []
    for phase in range(8):
        img, scale = preview_bgr(Frame(d2, fr.roi, "RGGB", 0.0, 0), 400, mark_clipped=True, phase=phase)
        lone.append(bool(np.all(img[int(100 * scale), int(100 * scale)] == ZEBRA_BGR)))
    assert any(lone) and not all(lone)
    plain, _ = preview_bgr(Frame(d2, fr.roi, "RGGB", 0.0, 0), 400)  # off: untouched
    assert not np.all(plain == np.array(ZEBRA_BGR, np.uint8), axis=2).any()
    assert count_clipped(np.full((4, 4), 252, np.uint8), 8) == 16 and count_clipped(np.full((4, 4), 250, np.uint8), 8) == 0
