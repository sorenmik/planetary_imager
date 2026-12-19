
from planetary_imager.hardware.sim import scenes
from planetary_imager.imaging.tracking import find_disk, phase_shift


def _moon_patch(dx=0, dy=0):
    img = scenes.moon().image
    return img[1200 + dy:1712 + dy, 1500 + dx:2012 + dx].copy()


def test_phase_shift_sign():
    a = _moon_patch()
    b = _moon_patch(-7, 4)  # content moves +7 in x, -4 in y
    dx, dy, r = phase_shift(a, b)
    assert abs(dx - 7) < 0.5 and abs(dy + 4) < 0.5


def test_find_disk(cam):
    from planetary_imager.imaging.debayer import bin2_luma

    f = cam.read_frame()
    d = find_disk(bin2_luma(f.data))
    exp = cam.sky.object_sensor_pos(cam.info)
    assert d is not None
    # frame px = 2*c + 0.5 ; sensor = roi + frame
    assert abs(cam.roi.x + 2 * d.cx + 0.5 - exp[0]) < 10
    assert abs(cam.roi.y + 2 * d.cy + 0.5 - exp[1]) < 10


def test_frame_small_luma_is_shared_per_frame():
    """The small copy is made once per frame, and the stabiliser's cropped frame (same meta) gets its own."""
    import numpy as np

    from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings
    from planetary_imager.hardware.camera import Frame, Roi
    from planetary_imager.imaging.tracking import frame_small_luma, small_luma

    raw = Frame((scenes.moon().image[1000:1600, 1200:2000] * 200).astype(np.uint8), Roi(0, 0, 800, 600), None, 0.0, 1)
    st = Stabilizer(StabilizerSettings(crop_enabled=True, margin=64, mode="surface", roi_keeper=False))
    out = st.process(raw, None)
    assert out.meta is raw.meta and out.data.shape == (472, 672)
    a, fa = frame_small_luma(raw)
    assert a is st._ref and a is frame_small_luma(raw)[0]  # the copy the stabiliser made
    b, fb = frame_small_luma(out)
    assert b.shape == (224, 320) and fb == 320 / 672 and np.array_equal(b, small_luma(out.data)[0])
    assert frame_small_luma(out)[0] is b
    a2, fa2 = frame_small_luma(raw)  # (one entry: the other frame's copy is made again, not mixed up)
    assert a2.shape == (240, 320) and fa2 == fa == 0.4 and np.array_equal(a2, a)
    assert frame_small_luma(raw, 160)[0].shape == (120, 160)
