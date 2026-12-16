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
