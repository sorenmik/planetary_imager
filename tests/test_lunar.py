import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from planetary_imager.lunar import ephemeris as E
from planetary_imager.lunar import features, maps
from planetary_imager.lunar.frame import MoonFrame

needs_maps = pytest.mark.skipif(not maps.available(), reason="Moon maps not downloaded (data/lunar)")


def _meeus_date():
    """1992 April 12, 0h dynamical time (the worked examples 47.a and 53.a)."""
    return datetime(1992, 4, 12, tzinfo=timezone.utc) - timedelta(seconds=E.DELTA_T_S)


def test_moon_position_matches_meeus():
    f = E._fundamentals(E.julian_day(_meeus_date()) + E.DELTA_T_S / 86400)
    lon, lat, dist = E.moon_geocentric(f)
    assert lon == pytest.approx(133.162655, abs=1e-5)
    assert lat == pytest.approx(-3.229126, abs=1e-5)
    assert dist == pytest.approx(368409.7, abs=0.5)


def test_libration_and_axis_match_meeus():
    v = E.moon_view(_meeus_date())
    # example 53.a: optical -1.206 / +4.194 plus physical -0.025 / +0.006; P = 15.08; Sun at 67.89 / 1.46
    assert v.l == pytest.approx(-1.231, abs=0.003)
    assert v.b == pytest.approx(4.200, abs=0.003)
    assert v.p == pytest.approx(15.08, abs=0.01)
    assert v.sun_l == pytest.approx(67.89, abs=0.01)
    assert v.sun_b == pytest.approx(1.46, abs=0.01)


def test_topocentric_libration_differs_by_up_to_a_degree():
    t = datetime(2026, 12, 21, 20, tzinfo=timezone.utc)
    geo, topo = E.moon_view(t), E.moon_view(t, E.Site(56.0, 10.0))
    d = math.hypot(topo.l - geo.l, topo.b - geo.b)
    assert 0.1 < d < 1.1
    assert topo.distance_km < geo.distance_km  # the Moon is up: closer than from the Earth's centre


def test_sky_and_selenographic_round_trip():
    v = E.moon_view(datetime(2026, 12, 21, 20, tzinfo=timezone.utc), E.Site(56.0, 10.0))
    m = 0.4 * np.array([[-0.8, 0.6], [-0.6, -0.8]])  # some rotation, arcsec per px
    fr = MoonFrame(v, m, (1200.0, -300.0))
    lat, lon = np.array([9.62, -43.3, 16.2]), np.array([-20.08, -11.2, 59.1])  # Copernicus, Tycho, Crisium
    x, y, front = fr.px_of_selen(lat, lon)
    assert front.all()
    lat2, lon2, on = fr.selen_of(x, y)
    assert on.all() and np.allclose(lat2, lat, atol=1e-6) and np.allclose(lon2, lon, atol=1e-6)
    # Crisium is on the west of the sky (selenographic east), Copernicus / Tycho on the east
    e, _ = fr.sky_of(x, y)
    assert e[2] < 0 < e[0] and e[1] > 0


def test_feature_names():
    f = features.load()
    assert len(f) > 9000
    cop = features.find("Copernicus")
    assert cop.kind == "crater" and cop.lat == pytest.approx(9.62, abs=0.05) and 90 < cop.diameter_km < 100
    v = E.moon_view(datetime(2026, 12, 22, 20, tzinfo=timezone.utc), E.Site(56.0, 10.0))
    scale = 2 * v.radius_arcsec / 1000  # the whole disk in 1000 px
    fr = MoonFrame(v, np.array([[-scale, 0], [0, -scale]]), (600.0, 600.0))
    names = {lb.feature.name for lb in features.labels(fr, 1200, 1200, min_px=10)}
    assert {"Mare Imbrium", "Mare Crisium", "Copernicus", "Tycho", "Plato"} <= names
    assert not any(n.endswith(" A") for n in names)  # satellite craters are not in the default kinds


# ---------------------------------------------------------------------- with the NASA maps
def _view():
    return E.moon_view(datetime(2026, 12, 21, 20, tzinfo=timezone.utc), E.Site(56.0, 10.0))


def _frame_at(v, m, e, n, w=1548, h=1040, blur=2.0, seed=0):
    import cv2

    from planetary_imager.lunar.render import render

    c = np.array([w / 2, h / 2]) - np.linalg.inv(m) @ np.array([e, n])
    img = render(v, maps.get(), m, tuple(c), (h, w))
    rng = np.random.default_rng(seed)
    return cv2.GaussianBlur(img, (0, 0), blur) + rng.normal(0, 0.003, img.shape).astype(np.float32)


@needs_maps
@pytest.mark.parametrize("ang, mirror, e, n", [(20.0, False, 300.0, -400.0), (200.0, True, -500.0, 100.0),
                                               (110.0, False, 650.0, 350.0)])
def test_solver_finds_the_field(ang, mirror, e, n):
    from planetary_imager.lunar.render import rotation
    from planetary_imager.lunar.solver import solve

    v = _view()
    m = 0.396 * rotation(ang) @ np.diag([-1.0, -1.0])
    if mirror:
        m = m @ np.diag([-1.0, 1.0])
    img = _frame_at(v, m, e, n)
    sol = solve(img, v, maps.get(), m @ rotation(1.5))  # the orientation known to 1.5°
    assert sol.ok, sol.message
    e2, n2 = sol.frame.sky_of(1548 / 2, 1040 / 2)
    assert math.hypot(float(e2) - e, float(n2) - n) < 1.5  # arcsec (about 2 km)
    assert abs(sol.angle_deg + 1.5) < 0.5
    assert sol.score > 0.5 and sol.score - sol.runner_up > 0.3


@needs_maps
def test_solver_blind_and_refusal():
    from planetary_imager.lunar.render import north_up, rotation
    from planetary_imager.lunar.solver import solve

    v = _view()
    m = 0.396 * rotation(137.0) @ np.diag([1.0, -1.0])  # mirrored, turned
    img = _frame_at(v, m, -200.0, 500.0)
    sol = solve(img, v, maps.get(), north_up(0.396), known_orientation=False)
    assert sol.ok and sol.mirrored
    e2, n2 = sol.frame.sky_of(1548 / 2, 1040 / 2)
    assert math.hypot(float(e2) + 200, float(n2) - 500) < 3
    # something that is not the Moon is refused, not guessed
    rng = np.random.default_rng(3)
    junk = np.clip(rng.normal(0.3, 0.1, (1040, 1548)), 0, 1).astype(np.float32)
    assert not solve(junk, v, maps.get(), north_up(0.396)).ok


@needs_maps
def test_solver_on_the_simulated_camera():
    """The simulator shows the real Moon: a solve of its frame finds the true place."""
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.lunar.solver import solve

    sky = SimSky("moon", seed=4)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.focus_pos = sky.optics.best_focus
    sky.manual_offset = np.array([350.0, -250.0])  # pointing off the Moon's centre (arcsec E, N)
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.set_roi(Roi(0, 0, 1548, 1040, 2))
    cam.start()
    f = cam.read_frame(10000)
    img = f.data.astype(np.float32)
    m = sky.sensor_to_sky_matrix(cam.info) * 2  # arcsec per binned px
    sol = solve(img, sky.moon_view(), maps.get(), m)
    assert sol.ok, sol.message
    truth = sky.object_sensor_pos(cam.info) / 2  # the Moon's centre in binned px
    assert math.hypot(sol.frame.centre[0] - truth[0], sol.frame.centre[1] - truth[1]) < 8


@needs_maps
def test_mosaic_finds_where_it_starts(tmp_path):
    import time

    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.control.mosaic import MosaicRunner, MosaicSettings
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.mount import SimMount
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.lunar.solver import solve

    sky = SimSky("moon", seed=6)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.focus_pos = sky.optics.best_focus
    mount = SimMount(sky, guide_rate=0.5, goto_error_arcsec=2.0)
    mount.connect()
    mount.set_tracking_rate("lunar")
    mount.goto_offset(400.0 / math.cos(math.radians(sky.TARGET_DEC0)), -300.0)  # off the centre
    mount.wait_idle()
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.set_roi(Roi(0, 0, 1548, 1040, 2))
    eng = CaptureEngine(cam)
    eng.stabilizer.s.roi_keeper = False
    eng.start()
    tap = eng.add_tap(32)
    try:
        time.sleep(1.0)
        scale = cam.pixel_scale(2500.0)
        run = MosaicRunner(eng, mount, scale, MosaicSettings(frames_per_tile=None, out_dir=str(tmp_path)),
                           solve=lambda img, m, quiet: solve(img, sky.moon_view(), maps.get(), m).frame)
        run._calibrate(tap)
        off = run._find_start(tap)
        truth = (np.array([cam.info.max_width, cam.info.max_height]) / 2 - sky.object_sensor_pos(cam.info)) / 2
        assert run.start_offset is not None
        assert math.hypot(*(off - truth)) < 12  # binned px (5")
        assert len(run.track) == 1 and run.fov is not None  # the start field is on the map
        # the live solver follows the field as the mount moves
        run._start_live()
        mount.goto_offset(-300.0 / math.cos(math.radians(sky.TARGET_DEC0)), 200.0)
        mount.wait_idle()
        t_moved = time.time()
        t0 = time.time()
        while time.time() - t0 < 30 and not (run.track and run.track[-1][0] > t_moved + 0.2):
            time.sleep(0.1)
        run.live.stop()
        assert run.track[-1][0] > t_moved, "no live solve after the move"
        truth2 = (np.array([cam.info.max_width, cam.info.max_height]) / 2 - sky.object_sensor_pos(cam.info)) / 2
        assert math.hypot(*(np.array(run.track[-1][1:]) - truth2)) < 12
        assert math.hypot(*(truth2 - truth)) > 100  # it really moved
    finally:
        eng.stop()
