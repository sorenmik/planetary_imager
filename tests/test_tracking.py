
from planetary_imager.hardware.sim import scenes
from planetary_imager.imaging.tracking import FeatureTracker, find_disk, phase_shift


def _moon_patch(dx=0, dy=0):
    img = scenes.moon().image
    return img[1200 + dy:1712 + dy, 1500 + dx:2012 + dx].copy()


def test_phase_shift_sign():
    a = _moon_patch()
    b = _moon_patch(-7, 4)  # content moves +7 in x, -4 in y
    dx, dy, r = phase_shift(a, b)
    assert abs(dx - 7) < 0.5 and abs(dy + 4) < 0.5


def test_feature_tracker():
    t = FeatureTracker(128)
    assert t.set_reference(_moon_patch(), 256, 256)
    pos = t.update(_moon_patch(-20, 15))
    assert pos is not None
    assert abs(pos[0] - 276) < 1 and abs(pos[1] - 241) < 1


def test_find_disk(cam):
    from planetary_imager.imaging.debayer import bin2_luma

    f = cam.read_frame()
    d = find_disk(bin2_luma(f.data))
    exp = cam.sky.object_sensor_pos(cam.info)
    assert d is not None
    # frame px = 2*c + 0.5 ; sensor = roi + frame
    assert abs(cam.roi.x + 2 * d.cx + 0.5 - exp[0]) < 10
    assert abs(cam.roi.y + 2 * d.cy + 0.5 - exp[1]) < 10
