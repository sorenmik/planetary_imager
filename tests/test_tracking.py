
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
    assert b.shape == (225, 320) and fb == (320 / 672, 225 / 472) and np.array_equal(b, small_luma(out.data)[0])
    assert frame_small_luma(out)[0] is b
    a2, fa2 = frame_small_luma(raw)  # (one entry: the other frame's copy is made again, not mixed up)
    assert a2.shape == (240, 320) and fa2 == fa == (0.4, 0.4) and np.array_equal(a2, a)
    assert frame_small_luma(raw, 160)[0].shape == (120, 160)


def _spot(w, h, x, y, sigma, dtype="uint8"):
    """A frame with one round spot centred at (x, y) (centre of px 0 at 0.0)."""
    import numpy as np

    xs, ys = np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64)[:, None]
    g = np.exp(-((xs - x) ** 2 + (ys - y) ** 2) / (2 * sigma ** 2))
    return (g * (200 if dtype == "uint8" else 40000)).astype(dtype)


def _centroid(img):
    import numpy as np

    img = img.astype(np.float64)
    return float((img.sum(axis=0) * np.arange(img.shape[1])).sum() / img.sum()), \
        float((img.sum(axis=1) * np.arange(img.shape[0])).sum() / img.sum())


def test_small_luma_scale_is_exact_along_both_axes():
    """A place in the small copy maps back to the frame px it shows, in x and in y, whatever the sizes:
    the copy has a whole number of rows and columns, so the two scales differ and the nominal
    width / frame width fits neither (3096x2080 -> 320x215: 0.2 % off down the rows; one row less, as
    before, 0.5 %)."""
    import pytest

    from planetary_imager.imaging.tracking import frame_to_small, small_luma, small_to_frame

    for w, h, width in ((3096, 2080, 800), (3096, 2080, 320), (1281, 961, 320), (2968, 1952, 320),
                        (1001, 777, 320), (999, 333, 320), (672, 472, 320), (641, 479, 800), (300, 200, 320)):
        # far from the top left corner, where a wrong scale shows most
        x, y = 0.83 * w + 0.37, 0.81 * h - 0.29
        dtype = "uint16" if (w, width) == (3096, 320) else "uint8"
        small, sc = small_luma(_spot(w, h, x, y, max(6.0, 0.012 * w), dtype), width)
        assert small.shape[1] == min(w, width) and small.shape[0] == round(h * min(1, width / w))
        assert sc[0] == pytest.approx(min(1, width / w), rel=6e-3) and sc[1] == pytest.approx(sc[0], rel=6e-3)
        fx, fy = small_to_frame(*_centroid(small), sc)
        assert abs(fx - x) < 0.05 and abs(fy - y) < 0.05, (w, h, width, fx - x, fy - y)
        bx, by = frame_to_small(fx, fy, sc)
        assert (bx, by) == pytest.approx(_centroid(small), abs=1e-9)
        # a move of the content: small px / scale = frame px, per axis
        small2, _ = small_luma(_spot(w, h, x - 0.21 * w, y - 0.33 * h, max(6.0, 0.012 * w), dtype), width)
        (ax, ay), (cx, cy) = _centroid(small), _centroid(small2)
        assert abs((cx - ax) / sc[0] + 0.21 * w) < 0.05 and abs((cy - ay) / sc[1] + 0.33 * h) < 0.05


def test_shrink_cover_is_what_shrink_shows():
    """shrink() leaves out the rows and columns that do not fill a block: shrink_cover() says what is left."""
    import numpy as np

    from planetary_imager.imaging.debayer import shrink, shrink_cover

    assert shrink_cover(1280, 960, 320, 240) == (1280, 960)  # whole factor: nothing left out
    assert shrink_cover(3096, 2080, 800, 537) == (3096, 2080)  # factor below 4: no blocks
    assert shrink_cover(1281, 961, 320, 240) == (1280, 960)
    assert shrink_cover(2971, 1957, 320, 211) == (2968, 1956)
    img = np.zeros((1957, 2971), np.uint8)
    img[:, 2968:] = 255  # only in the part left out
    img[1956:, :] = 255
    assert float(shrink(img, 320, 211).max()) == 0.0

