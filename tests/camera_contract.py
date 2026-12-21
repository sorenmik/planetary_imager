"""What every Camera must do, checked the same way for every driver: against a fake SDK in the tests, and against
a real camera with ``pytest tests/test_cameras.py --camera=<kind>`` (a camera of that kind plugged in)."""
from __future__ import annotations

import numpy as np

from planetary_imager.hardware.camera import Camera, Roi, shift_bayer


def _frame(cam: Camera, tries: int = 20, timeout_ms: int = 5000):
    for _ in range(tries):
        f = cam.read_frame(timeout_ms)
        if f is not None:
            return f
    raise AssertionError("no frame from the camera")


def check_camera(cam: Camera) -> None:
    """Open, controls, ROI rules, 8 and 16 bit frames with the right Bayer phase, ROI moves, close."""
    cam.open()
    try:
        info = cam.info
        assert info.max_width > 0 and info.max_height > 0 and info.pixel_um > 0
        assert 1 in info.bins
        assert (info.bayer is None) == (not info.is_color)
        ctr = cam.controls()
        assert "exposure" in ctr and "gain" in ctr
        for c in ctr.values():
            assert c.min <= c.max, c
        exp = ctr["exposure"].clamp(3000)
        cam.set_control("exposure", exp)
        assert abs(cam.get_control("exposure") - exp) <= max(2, exp // 50)
        g = ctr["gain"]
        cam.set_control("gain", g.clamp((g.min + g.max) // 2))
        # the gain's unit turns into decibels and back
        mid = (g.min + g.max) / 2
        assert abs(g.from_db(g.to_db(mid)) - mid) < 1e-6 * max(1.0, abs(mid))

        roi = cam.set_roi(cam.centered_roi(320, 240), 8)
        assert roi.w % info.width_align == 0 and roi.h % info.height_align == 0
        assert roi.x % info.x_align == 0 and roi.y % info.y_align == 0
        assert roi.x + roi.w <= info.max_width and roi.y + roi.h <= info.max_height
        assert cam.roi == roi and cam.bit_depth == 8
        cam.start()
        assert cam.running
        f = _frame(cam)
        assert f.data.shape == (roi.h, roi.w) and f.data.dtype == np.uint8
        assert f.bayer == shift_bayer(info.bayer, roi.x * roi.bin, roi.y * roi.bin)
        assert f.exposure_us == exp

        # move the ROI while streaming (by an odd number of pixels: the start is aligned again)
        moved = cam.move_roi(roi.x + 41, roi.y + 31)
        assert (moved.w, moved.h) == (roi.w, roi.h) and moved.x % info.x_align == 0
        for _ in range(4):  # frames already on their way may still have the old ROI
            f = _frame(cam)
            if f.roi == moved:
                break
        assert f.roi == moved
        assert f.bayer == shift_bayer(info.bayer, moved.x * moved.bin, moved.y * moved.bin)

        r16 = cam.set_roi(Roi(moved.x, moved.y, roi.w, roi.h), 16)  # while running: the driver restarts
        assert cam.bit_depth == 16
        for _ in range(4):
            f = _frame(cam)
            if f.data.dtype == np.uint16:
                break
        assert f.data.dtype == np.uint16 and f.data.shape == (r16.h, r16.w) and f.bit_depth == 16
        cam.stop()
        assert not cam.running
    finally:
        cam.close()
