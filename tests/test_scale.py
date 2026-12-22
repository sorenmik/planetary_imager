"""Measuring the real image scale (imaging.scale): the limb of a disk, and a Moon close-up plate solved at
many scales (lunar.solver.measure_scale)."""
import math
from datetime import datetime, timezone

import cv2
import numpy as np
import pytest

from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.imaging import scale as S
from planetary_imager.lunar import maps

needs_maps = pytest.mark.skipif(not maps.available(), reason="Moon maps not downloaded (data/lunar)")


def _disk(key: str, when: datetime, radius_px: float = 120.0, blur: float = 3.0):
    """The body as the simulator draws it, `radius_px` px in equatorial radius, blurred: (image, BodyView)."""
    from planetary_imager.bodies.render import render

    sky = SimSky(key)
    sky.set_time(when)
    bv = sky.body_view()
    sc = bv.radius_arcsec / radius_px
    n = int(bv.radius_arcsec * 2.6 / sc) | 1
    img = render(bv, np.array([[sc, 0.0], [0.0, -sc]]), ((n - 1) / 2, (n - 1) / 2), (n, n), sats=(), grs_l2=90.0)
    return cv2.GaussianBlur(img.mean(axis=2).astype(np.float32), (0, 0), blur), bv


@pytest.mark.parametrize("key, when, tol", [
    ("jupiter", datetime(2027, 2, 11, 12, tzinfo=timezone.utc), 0.005),  # at opposition: flattened 7 %
    ("mars", datetime(2027, 4, 15, tzinfo=timezone.utc), 0.015),  # gibbous (33°): the terminator left out
    ("venus", datetime(2026, 12, 5, tzinfo=timezone.utc), 0.01),  # a crescent, 31 % lit
    ("jupiter", datetime(2026, 12, 20, tzinfo=timezone.utc), 0.015),  # a 9° phase: only the bright limb
])
def test_limb_of_a_disk(key, when, tol):
    """The limb's equatorial radius, whatever the phase and the flattening: the blur moves the steepest
    place inward, the fit of the profile across the limb out again."""
    img, bv = _disk(key, when)
    fit = S.fit_limb(img, bv.illuminated, S.axis_ratio(bv))
    assert fit.radius == pytest.approx(120.0, rel=tol)
    assert fit.coverage_deg >= S.MIN_ARC_DEG
    if bv.illuminated >= S.FULL:  # a limb darkened to the edge: steepest inside it, by about half the blur
        assert fit.shift == pytest.approx(2.0, abs=0.5)
        assert fit.blur == pytest.approx(3.0, abs=0.3)


def _camera(key: str, focal: float, error_pct: float, exposure_us: int, when: datetime | None = None,
            full: bool = False):
    """The simulated camera on `key` (in focus, through a Barlow error_pct off the one set), started: the
    whole sensor, else 1024 x 768 px around the object (quicker)."""
    from planetary_imager.hardware.camera import Roi

    sky = SimSky(key, seed=4)
    if when is not None:
        sky.set_time(when)
    o = sky.optics
    o.focal_mm, o.barlow_error_pct = focal, error_pct
    o.focus_pos, o.drift_ra, o.drift_dec = o.best_focus, 0.0, 0.0
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("gain", 100)
    cam.set_control("exposure", exposure_us)
    cam.set_roi(cam.full_roi(1) if full else Roi(1036, 656, 1024, 768, 1))
    cam.start()
    return sky, cam


def test_measure_waits_for_enough_frames_on_a_slow_computer(monkeypatch):
    """Too few frames in the usual time: it goes on until there are just enough, but not for ever when the
    camera stalls, and a stop still ends it."""
    sky, cam = _camera("jupiter", 2500.0, 12.0, 4000)
    try:
        grab, bv, sc = lambda: cam.read_frame(5000), sky.body_view(), cam.pixel_scale(2500.0)
        r = S.measure(grab, bv, sc, seconds=0.0)
        assert r.frames == S.MIN_FRAMES
        assert r.factor == pytest.approx(1.12, abs=0.02)

        monkeypatch.setattr(S, "SLOW_SECONDS", 0.3)
        same = grab()
        with pytest.raises(S.ScaleError, match="too few frames"):
            S.measure(lambda: same, bv, sc, seconds=0.0)
        with pytest.raises(S.ScaleError, match="stopped"):
            S.measure(lambda: same, bv, sc, seconds=0.0, stop=lambda: True)
    finally:
        cam.stop()
        cam.close()


def test_measure_on_the_simulated_camera():
    """Jupiter through a Barlow 12 % stronger than the one set: the measurement finds the real factor."""
    sky, cam = _camera("jupiter", 2500.0, 12.0, 4000)
    try:
        r = S.measure(lambda: cam.read_frame(5000), sky.body_view(), cam.pixel_scale(2500.0), seconds=60)
    finally:
        cam.close()
    assert r.factor == pytest.approx(1.12, rel=0.006)
    assert r.frames == S.FRAMES and "Jupiter's disk" in r.how
    assert r.scale == pytest.approx(sky.pixel_scale(cam.info), rel=0.006)
    assert r.spread < 0.002 and r.uncertainty >= S.ACCURACY


def test_what_cannot_be_measured():
    def measure(sky, cam, **kw):
        with pytest.raises(S.ScaleError) as e:
            S.measure(lambda: cam.read_frame(5000), sky.body_view(), cam.pixel_scale(2500.0), seconds=60, **kw)
        cam.close()
        return str(e.value)

    assert "rings" in measure(*_camera("saturn", 2500.0, 0.0, 4000))
    assert "over-exposed" in measure(*_camera("jupiter", 2500.0, 0.0, 60000))
    sky, cam = _camera("jupiter", 2500.0, 0.0, 4000)
    sky.optics.focus_pos += 300  # far out of focus
    assert "too blurred" in measure(sky, cam)
    sky, cam = _camera("jupiter", 2500.0, 0.0, 4000)
    from planetary_imager.hardware.camera import Roi

    cam.set_roi(Roi(1544, 1040, 640, 480, 1))  # the disk's centre at the region's corner
    assert "not wholly in the frame" in measure(sky, cam)
    assert "no frames" in str(pytest.raises(S.ScaleError, S.measure, lambda: None, sky.body_view(), 0.2).value)


@needs_maps
def test_moon_close_up_scale():
    """A Moon close-up 15 % off the scale set: no solve at that scale, but plate solved at many scales the
    best match is at the real one (with the orientation known, as from the mount calibration)."""
    from planetary_imager.imaging.tracking import small_luma
    from planetary_imager.lunar import ephemeris as E
    from planetary_imager.lunar.render import render, rotation
    from planetary_imager.lunar.solver import measure_scale, solve

    v = E.moon_view(datetime(2026, 12, 21, 20, tzinfo=timezone.utc), E.Site(56.0, 10.0))
    m = 0.396 * rotation(20.0) @ np.diag([-1.0, -1.0])
    w, h = 1548, 1040
    c = np.array([w / 2, h / 2]) - np.linalg.inv(m) @ np.array([300.0, -400.0])
    img = cv2.GaussianBlur(render(v, maps.get(), m, tuple(c), (h, w)), (0, 0), 2.0)
    small, k = small_luma(img, 800)
    given = rotation(1.5) @ m @ np.diag([1 / k[0], 1 / k[1]]) / 1.15  # the scale set: 15 % too coarse...
    assert not solve(small, v, maps.get(), given).ok  # ... too far off to solve
    r = measure_scale(small, v, maps.get(), given)
    assert r.ok, r.message
    assert r.factor == pytest.approx(1.15, rel=0.003)
    e, n = r.solution.frame.sky_of((small.shape[1] - 1) / 2, (small.shape[0] - 1) / 2)
    assert math.hypot(float(e) - 300.0, float(n) + 400.0) < 3  # and where it is


@needs_maps
def test_moon_close_up_on_the_simulated_camera():
    """The simulated Moon through a Barlow 8 % weaker than the one set, measured as the Setup tab does."""
    sky, cam = _camera("moon", 2500.0, -8.0, 2500, datetime(2026, 12, 21, 20, tzinfo=timezone.utc), full=True)
    sky.manual_offset = np.array([350.0, -250.0])
    from planetary_imager.bodies.ephemeris import view

    scale = cam.pixel_scale(2500.0)
    orientation = sky.sensor_to_sky_matrix(cam.info)  # (the turn and mirroring, as the calibration gives)
    try:
        r = S.measure(lambda: cam.read_frame(5000), view("moon", sky.now(), sky.site()), scale,
                      moon=(sky.moon_view(), maps.get()), orientation=orientation)
    finally:
        cam.close()
    assert r.factor == pytest.approx(0.92, rel=0.004)
    assert "plate solving the Moon" in r.how and r.accuracy == S.SOLVE_ACCURACY
