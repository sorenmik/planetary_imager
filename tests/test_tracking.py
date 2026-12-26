
import cv2
import numpy as np
import pytest

from planetary_imager.hardware.sim import scenes
from planetary_imager.imaging.tracking import FOLLOW_MIN_RESPONSE, find_disk, follow_shift, locate_disk, phase_shift


def _moon_patch(dx=0, dy=0):
    img = scenes.moon().image
    return img[1200 + dy:1712 + dy, 1500 + dx:2012 + dx].copy()


def test_phase_shift_sign():
    a = _moon_patch()
    b = _moon_patch(-7, 4)  # content moves +7 in x, -4 in y
    dx, dy, r = phase_shift(a, b)
    assert abs(dx - 7) < 0.5 and abs(dy + 4) < 0.5


@pytest.mark.parametrize("scene, roi", [("moon", (250, 1150)), ("sun", (1228, 800))])
def test_every_blurred_frame_of_a_surface_is_followed(scene, roi):
    """In poor seeing phase_shift() takes a noise pixel for the match in 5-24 % of the frames (the crop jumps)."""
    from datetime import datetime, timezone

    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.imaging.tracking import frame_small_luma

    clock = [100.0]
    sky = SimSky(scene, seed=3, clock=lambda: clock[0])
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    if scene == "moon":
        sky.set_moon_lit(0.85, 90.0)
    sky.optics.focus_pos, sky.optics.seeing_fwhm = sky.optics.best_focus, 2.2
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 4000)
    cam.set_control("gain", 70)
    cam.set_roi(Roi(*roi, 640, 480, 1))
    cam.start()
    small = []
    for _ in range(80):
        clock[0] += 0.03
        small.append(frame_small_luma(cam.read_frame(), 320)[0])
    cam.close()
    found = [follow_shift(small[0], s) for s in small[1:]]
    assert min(r for _, _, r in found) > FOLLOW_MIN_RESPONSE
    assert max(np.hypot(dx, dy) for dx, dy, _ in found) < 25  # (the seeing's motion; a noise pixel is anywhere)
    noise = np.random.default_rng(1).normal(small[0].mean(), small[0].std(), small[0].shape).astype(np.float32)
    assert follow_shift(small[0], noise)[2] < FOLLOW_MIN_RESPONSE


def test_follow_shift_sign_and_flat_pictures():
    dx, dy, r = follow_shift(_moon_patch(), _moon_patch(-7, 4))  # content moves +7 in x, -4 in y
    assert abs(dx - 7) < 0.5 and abs(dy + 4) < 0.5 and r > 0.3
    flat = np.full((240, 320), 40.0, np.float32)
    assert follow_shift(flat, flat)[2] < FOLLOW_MIN_RESPONSE  # (clouds)


def test_find_disk(cam):
    from planetary_imager.imaging.debayer import bin2_luma

    f = cam.read_frame()
    d = find_disk(bin2_luma(f.data))
    exp = cam.sky.object_sensor_pos(cam.info)
    assert d is not None
    # frame px = 2*c + 0.5 ; sensor = roi + frame
    assert abs(cam.roi.x + 2 * d.cx + 0.5 - exp[0]) < 10
    assert abs(cam.roi.y + 2 * d.cy + 0.5 - exp[1]) < 10


@pytest.mark.parametrize("gain", [510, 400, 300])
def test_noise_is_no_planet(sky, cam, gain):
    """Behind clouds at a high gain a patch of noise was taken for the planet, and lock-on moved the mount after it."""
    from planetary_imager.imaging.debayer import luma

    cam.set_control("exposure", 10000)
    cam.set_control("gain", gain)
    sky.optics.clouds_pct = 100.0
    for _ in range(4):
        data = cam.read_frame().data
        assert locate_disk(data, coarse=128) is None and find_disk(luma(data, max_side=800)[0]) is None
    sky.optics.clouds_pct = 99.0  # (hardly anything left of it, but there)
    data = cam.read_frame().data
    assert locate_disk(data, coarse=128) is not None and find_disk(luma(data, max_side=800)[0]) is not None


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



def test_luma_scale_is_exact_along_both_axes():
    """luma() (focus, collimation, planet lock-on): its 2x2 sums and resize give each axis its own scale,
    and a place in the analysis image maps back to the frame px it shows."""
    from planetary_imager.imaging.debayer import luma

    for w, h, side in ((3096, 2080, 800), (3096, 2080, 900), (1281, 961, 700), (1001, 777, 300), (640, 480, 0)):
        x, y = 0.83 * w + 0.37, 0.81 * h - 0.29
        lum, (sx, sy) = luma(_spot(w, h, x, y, max(6.0, 0.012 * w), "uint8"), side)
        assert lum.shape == (round((h // 2) * sy / 0.5), round((w // 2) * sx / 0.5))
        cx, cy = _centroid(lum)
        fx, fy = (cx + 0.5) / sx - 0.5, (cy + 0.5) / sy - 0.5
        assert abs(fx - x) < 0.05 and abs(fy - y) < 0.05, (w, h, side, fx - x, fy - y)


def test_mosaic_downsample_has_exactly_its_scale():
    """The mosaic places tiles by their centre at k = 0.125 downsampled px per frame px: a frame size that
    does not divide by 8 is cut to whole blocks, so the scale stays exact (it was stretched before)."""
    from planetary_imager.control.mosaic import downsample
    from planetary_imager.hardware.camera import Frame, Roi

    for w, h in ((3096, 2080), (4144, 2822), (1283, 967)):
        pts = [(0.2 * w + 0.3, 0.25 * h + 0.1), (0.8 * w - 0.2, 0.75 * h + 0.4)]
        found = []
        for x, y in pts:
            ds = downsample(Frame(_spot(w, h, x, y, 12.0, "uint8"), Roi(0, 0, w, h, 1), "RGGB", 0.0, 0), 0.125)
            assert ds.shape == (h // 8, w // 8)
            found.append(_centroid(ds))
        # distances between places: exactly k times the frame's, along each axis
        (ax, ay), (bx, by) = found
        assert abs((bx - ax) / 0.125 - (pts[1][0] - pts[0][0])) < 0.3
        assert abs((by - ay) / 0.125 - (pts[1][1] - pts[0][1])) < 0.3
        # where: the cut is split between both edges, so the centre moves by at most one frame px
        x0, y0 = ((w // 2) % 4) // 2, ((h // 2) % 4) // 2  # 2x2 px cut at the left / top
        assert abs(((ax + 0.5) * 4 - 0.5 + x0 + 0.5) * 2 - 0.5 - pts[0][0]) < 0.3
        assert abs(((ay + 0.5) * 4 - 0.5 + y0 + 0.5) * 2 - 0.5 - pts[0][1]) < 0.3


def test_reference_from_another_exposure_or_object():
    """The surface tracker compared the Moon with its burnt-out first picture, or with the Sun shown before it: a
    chance match moved the area read from the sensor by up to 240 px."""
    from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings
    from planetary_imager.hardware.camera import Frame, Roi

    rng = np.random.default_rng(4)
    moon, sun = (cv2.GaussianBlur(rng.normal(size=(600, 800)).astype(np.float32), (0, 0), 5) for _ in range(2))
    roi = Roi(100, 100, 640, 480, 1)

    def frame(scene, dx, exposure):
        img = scene[60:540, 80 - dx:720 - dx]
        img = np.clip(100 + img / scene.std() * 25 * exposure / 1000, 0, 255).astype(np.uint8)
        return Frame(img, roi, None, 0.0, 1, exposure_us=exposure, gain=0)

    st = Stabilizer(StabilizerSettings(mode="surface", crop_enabled=True, roi_keeper=False))
    assert st._track_surface(frame(moon, 0, 1000)) == (320, 240)
    x, y = st._track_surface(frame(moon, 12, 500))  # the same view at another exposure: still followed
    assert abs(x - 332) < 1 and abs(y - 240) < 1
    assert st._track_surface(frame(sun, 0, 1000)) is None  # no match at the same exposure: hold still
    assert st._track_surface(frame(sun, 0, 400)) == (320, 240)  # at another one: start again from here
    x, y = st._track_surface(frame(sun, -8, 400))
    assert abs(x - 312) < 1 and abs(y - 240) < 1
