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


# where places on the Moon stood on the sky, seen from Greenwich on 18 March 2026, 19:12 UTC: (latitude, longitude) ->
# RA and Dec (JPL Horizons, apparent), and those of the Moon's centre
JPL_CENTRE = (354.138426898, -1.475084188)
JPL_PLACES = {(0.0, 45.0): (353.945362666, -1.548105430), (30.0, -45.0): (354.222070764, -1.293914376),
              (-43.3, -11.2): (354.220990831, -1.633420191), (0.0, 0.0): (354.110497682, -1.479487066),
              (20.0, 70.0): (353.879695056, -1.479461561)}


def test_places_are_where_jpl_sees_them():
    """The Moon is near: its middle looks larger than its edge. Drawn as if from far away, names between the two
    were up to 2.5" off."""
    v = E.moon_view(datetime(2026, 3, 18, 19, 12, tzinfo=timezone.utc), E.Site(51.5, 0.0))
    fr = MoonFrame(v, np.eye(2), (0.0, 0.0))  # px = arcsec east and north
    ra0, d0 = (math.radians(a) for a in JPL_CENTRE)
    off = []
    for (lat, lon), place in JPL_PLACES.items():
        ra, d = (math.radians(a) for a in place)
        den = math.sin(d0) * math.sin(d) + math.cos(d0) * math.cos(d) * math.cos(ra - ra0)
        e = math.cos(d) * math.sin(ra - ra0) / den
        n = (math.cos(d0) * math.sin(d) - math.sin(d0) * math.cos(d) * math.cos(ra - ra0)) / den
        x, y, front = fr.px_of_selen(lat, lon)
        assert front
        off.append((float(x) - math.degrees(e) * 3600, float(y) - math.degrees(n) * 3600))
    assert max(math.hypot(*o) for o in off) < 0.5
    # what they have in common (the Moon's place in the picture) comes from the plate solve: the rest is smaller still
    assert max(math.dist(o, np.mean(off, axis=0)) for o in off) < 0.25


def test_the_limb_is_the_edge_of_what_we_see():
    v = _view()
    r, k = v.radius_arcsec, v.nearness
    a = np.radians(np.arange(0, 360, 15))
    fr = MoonFrame(v, np.eye(2), (0.0, 0.0))
    for f, on_disk in ((0.9999, True), (1.0001, False)):
        lat, lon, on = fr.selen_of(f * r * np.cos(a), f * r * np.sin(a))
        assert (on == on_disk).all()
    lat, lon, _ = fr.selen_of(0.9999 * r * np.cos(a), 0.9999 * r * np.sin(a))
    s = E.body_to_sky(E.selen_vector(lat, lon), v.l, v.b, v.p)
    assert np.allclose(s[..., 2], k, atol=0.015)  # (a quarter of a degree in front of the edge of the half globe)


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


def test_what_is_here_and_outlines():
    inside, near = features.at(25.0, 0.0)
    names = [f.name for f, _ in inside]
    assert "Mare Imbrium" in names and names[-1] == "Mare Imbrium"  # smallest first, the mare last
    cop = features.find("Copernicus")
    inside, near = features.at(cop.lat, cop.lon)
    assert near[0].name == "Copernicus" and near[1] < 1
    # the outline: a circle of the crater's size, round near the centre of the disk
    v = E.moon_view(datetime(2026, 12, 22, 20, tzinfo=timezone.utc), E.Site(56.0, 10.0))
    scale = 0.5  # arcsec per px
    fr = MoonFrame(v, np.array([[-scale, 0], [0, -scale]]), (0.0, 0.0))
    x, y, front = features.outline(fr, cop)
    cx, cy, _ = fr.px_of_selen(cop.lat, cop.lon)
    r = np.hypot(x - cx, y - cy)
    assert front.all()
    assert r.mean() * fr.km_per_px == pytest.approx(cop.diameter_km / 2, rel=0.15)
    assert features.kinds_of(["maria"]) and features.group_of("rima") == "valleys"


def test_grid_lines():
    from planetary_imager.lunar import grid

    v = E.moon_view(datetime(2026, 12, 22, 20, tzinfo=timezone.utc), E.Site(56.0, 10.0))
    scale = 2 * v.radius_arcsec / 1000  # the whole disk in 1000 px
    fr = MoonFrame(v, np.array([[-scale, 0], [0, -scale]]), (600.0, 600.0))
    assert grid.auto_step(fr.km_per_px, 90) == 15  # whole Moon (1000 px): coarse
    assert grid.auto_step(0.4, 90) == 2  # zoomed in: fine
    gl = grid.lines(fr, 1200, 1200, 30)
    lats = {g.value for g in gl if g.kind == "lat"}
    lons = {g.value for g in gl if g.kind == "lon"}
    assert lats == {-60, -30, 0, 30, 60} and {-90, -60, -30, 0, 30, 60, 90} <= lons
    eq = next(g for g in gl if g.kind == "lat" and g.value == 0)
    pts = np.vstack(eq.segments)
    lat, _, on = fr.selen_of(pts[:, 0], pts[:, 1])
    assert on.all() and np.allclose(lat, 0, atol=1e-6)  # the equator's points are on the equator
    assert grid.fmt("lat", -10) == "10°S" and grid.fmt("lon", 0) == "0°"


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
def test_solver_follows_a_turned_camera_past_the_searched_range():
    """The camera was turned since the orientation was known, by more than the +-3 deg searched: the best
    angle is then the outermost tried. The search goes on outward instead of placing the image at that
    wrong angle (its centre would be off by many arcsec); much further off it refuses."""
    from planetary_imager.lunar.render import rotation
    from planetary_imager.lunar.solver import solve

    v = _view()
    m = 0.396 * rotation(20.0) @ np.diag([-1.0, -1.0])
    img = _frame_at(v, m, 300.0, -400.0)
    for off in (5.0, -5.0):
        sol = solve(img, v, maps.get(), m @ rotation(off))
        assert sol.ok, sol.message
        assert abs(sol.angle_deg + off) < 0.3
        e2, n2 = sol.frame.sky_of(1548 / 2, 1040 / 2)
        assert math.hypot(float(e2) - 300, float(n2) + 400) < 1.5
    assert not solve(img, v, maps.get(), m @ rotation(40.0)).ok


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
def test_solver_finds_small_fields():
    """640 x 480 px at 5 m of focal length show 116 x 87 km. The right place, tried at angles a degree apart, was
    taken for several places (by the Moon's centre, far outside the image), and 3 of 4 such fields were refused."""
    from planetary_imager.lunar.render import north_up, rotation
    from planetary_imager.lunar.solver import solve

    v = _view()
    m = north_up(0.0990)
    solved = 0
    fields = [(-300.0, 400.0), (350.0, 200.0), (100.0, -500.0), (-420.0, -150.0), (250.0, 560.0), (520.0, -300.0)]
    for i, (e, n) in enumerate(fields):
        sol = solve(_frame_at(v, m, e, n, 640, 480, blur=6.0, seed=i), v, maps.get(), m @ rotation(1.0))
        if sol.ok:
            e2, n2 = sol.frame.sky_of(320, 240)
            assert math.hypot(float(e2) - e, float(n2) - n) < 1.5
            solved += 1
        else:
            assert "shows only 1" in sol.message and "larger image size" in sol.message
    assert solved >= 5
    # something that is not the Moon is refused still, and the message says what to try
    rng = np.random.default_rng(3)
    junk = np.clip(rng.normal(0.3, 0.1, (480, 640)), 0, 1).astype(np.float32)
    sol = solve(junk, v, maps.get(), m)
    assert not sol.ok and sol.message.startswith("no clear match") and "larger image size" in sol.message


def test_names_follow_a_small_noisy_image():
    """The names are placed by each frame's own shift. In a small image at high gain a quarter of the frames had no
    match (a noise pixel was taken for the peak), and their names jumped."""
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.imaging.tracking import frame_small_luma
    from planetary_imager.lunar.tracker import TRACK_WIDTH, MoonTracker

    sky = SimSky("moon", seed=1)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.MOON_RATE = 0.0  # it stands still while it is solved (3 px a second, a lot on a busy computer)
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.focus_pos, sky.optics.seeing_fwhm = sky.optics.best_focus, 3.0
    sky.manual_offset = np.array([350.0, 200.0])
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 300)
    cam.set_control("gain", 350)
    cam.set_roi(Roi(1228, 800, 640, 480))
    cam.start()

    def where() -> np.ndarray:
        return np.asarray(sky.object_sensor_pos(cam.info), float)

    tr = MoonTracker(lambda: None, sky.moon_view, lambda: None, lambda: 0.2)
    f = cam.read_frame(10000)
    tr._solved = MoonFrame(sky.moon_view(), sky.sensor_to_sky_matrix(cam.info), tuple(where()))
    tr._ref, tr._ref_roi = frame_small_luma(f, TRACK_WIDTH)[0], f.roi
    missed = 0
    for i in range(40):
        sky.manual_offset = np.array([350.0 + 0.1 * i, 200.0 - 0.1 * i])
        fr = tr.frame_for(cam.read_frame(10000), fallback=False)
        if fr is None:
            missed += 1
        else:  # (the seeing moves the picture by a few arcseconds)
            assert math.dist(fr.centre, where()) < 40
    assert missed <= 1


@needs_maps
def test_solver_near_the_expected_place():
    """With the Moon's expected place (from following the image since the last solve) only that
    neighbourhood is searched. A wrong expectation must never be believed: the whole disk is searched
    then, and what is not the Moon is refused."""
    from planetary_imager.lunar.solver import solve

    v = _view()
    m = 0.396 * np.diag([-1.0, -1.0])
    img = _frame_at(v, m, 300.0, -400.0)
    whole = solve(img, v, maps.get(), m)
    assert whole.ok and not whole.near
    c, m1 = whole.frame.centre, whole.frame.px_to_sky

    def off(sol) -> float:  # px between this solve and the whole-disk one
        return math.hypot(sol.frame.centre[0] - c[0], sol.frame.centre[1] - c[1])

    sol = solve(img, v, maps.get(), m1, near=((c[0] + 6, c[1] - 4), whole.runner_up))  # the following is a bit off
    assert sol.ok and sol.near and off(sol) < 0.5
    assert sol.seconds < whole.seconds
    # the expectation is wrong (also with nothing known about the rest of the disk): found all the same
    for runner in (whole.runner_up, 0.0):
        sol = solve(img, v, maps.get(), m1, near=((c[0] + 700, c[1] - 450), runner))
        assert sol.ok and not sol.near and off(sol) < 0.5
    # the image jumped to another field while the expectation stayed
    sol = solve(_frame_at(v, m, -350.0, 250.0), v, maps.get(), m1, near=(c, whole.runner_up))
    e2, n2 = sol.frame.sky_of(1548 / 2, 1040 / 2)
    assert sol.ok and not sol.near and math.hypot(float(e2) + 350, float(n2) - 250) < 1.5
    # not the Moon at all
    rng = np.random.default_rng(3)
    junk = np.clip(rng.normal(0.3, 0.1, (1040, 1548)), 0, 1).astype(np.float32)
    assert not solve(junk, v, maps.get(), m1, near=(c, whole.runner_up)).ok


@needs_maps
@pytest.mark.parametrize("focal, sensor", [
    (2500.0, None),  # the ASI178MC at 2500 mm
    (1200.0, (1936, 1096, 2.9)),  # another telescope and a custom sensor (as set on the Setup tab)
    (5000.0, None),  # a 2x Barlow: a field of 5'
])
def test_solver_on_the_simulated_camera(focal, sensor):
    """The simulator shows the real Moon: a solve of its frame finds the true place, whatever the telescope
    and camera, as long as the scale the solver is given is the one of the setup."""
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import CUSTOM, SimCamera, custom_model
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.lunar.solver import solve

    sky = SimSky("moon", seed=4)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.optics.focal_mm = focal
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.MOON_RATE = 0.0  # it stands still while it is solved (3 px a second, a lot on a busy computer)
    sky.optics.focus_pos = sky.optics.best_focus
    sky.manual_offset = np.array([350.0, -250.0]) * min(1.0, 2500.0 / focal)  # off the Moon's centre (E, N)
    if sensor is None:
        cam = SimCamera(sky, realtime=False)
    else:
        cam = SimCamera(sky, CUSTOM, realtime=False, info=custom_model(*sensor))
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.set_roi(cam.full_roi(2))
    cam.start()
    f = cam.read_frame(10000)
    img = f.data.astype(np.float32)
    m = sky.sensor_to_sky_matrix(cam.info) * 2  # arcsec per binned px
    assert math.sqrt(abs(np.linalg.det(m))) == pytest.approx(cam.pixel_scale(focal))
    sol = solve(img, sky.moon_view(), maps.get(), m)
    assert sol.ok, sol.message
    truth = sky.object_sensor_pos(cam.info) / 2  # the Moon's centre in binned px
    assert math.hypot(sol.frame.centre[0] - truth[0], sol.frame.centre[1] - truth[1]) < 8


def _label_error(sol, sky, cam, k) -> float:
    """Worst distance (full-res sensor px) between where a solve puts the image centre and corners on the
    sky and where they really are: how far off its labels are."""
    from planetary_imager.imaging.tracking import small_to_frame

    mt = sky.sensor_to_sky_matrix(cam.info)
    scale = math.sqrt(abs(np.linalg.det(mt)))
    worst = 0.0
    for u, v in ((0.5, 0.5), (0, 0), (1, 0), (0, 1), (1, 1)):
        xs, ys = u * (cam.info.max_width * k[0] - 1), v * (cam.info.max_height * k[1] - 1)
        fx, fy = small_to_frame(xs, ys, k)
        true = sky.pointing() + mt @ np.array([fx - cam.info.max_width / 2, fy - cam.info.max_height / 2])
        got = np.array([float(a) for a in sol.frame.sky_of(xs, ys)])
        worst = max(worst, float(np.hypot(*(got - true))) / scale)
    return worst


@needs_maps
@pytest.mark.parametrize("err_pct, offset", [
    (2.5, (0.0, 0.0)), (-2.5, (-450.0, 450.0)),  # a Barlow a little off: the scale is measured and used
    (10.0, (0.0, 902.0)), (10.0, (-902.0, 0.0)),  # far off, at the limb: once placed ~60" or ~170" wrong
])
def test_solver_checks_the_image_scale(err_pct, offset):
    """The scale given is off (the real Barlow factor is not the one set). The solver's search accepts a
    field up to ~3 % off the scale, but placed wrongly; near the limb even at 10 % off, as the limb's curved
    edge matches at any scale. The scale check after the solve finds the real scale and solves again there,
    and what is inside the limb has to match too: the result is right, or refused, never wrong."""
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.imaging.tracking import small_luma
    from planetary_imager.lunar.solver import solve

    sky = SimSky("moon", seed=1)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.optics.focal_mm = 2742.5
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.MOON_RATE = 0.0  # it stands still while it is solved (3 px a second, a lot on a busy computer)
    sky.optics.focus_pos = sky.optics.best_focus
    sky.manual_offset = np.array(offset)
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.set_roi(cam.full_roi(1))
    cam.start()
    f = cam.read_frame(10000)
    img, k = small_luma(f.data.astype(np.float32), 800)
    believed = sky.sensor_to_sky_matrix(cam.info) * (1 + err_pct / 100)  # the scale the app works with
    sol = solve(img, sky.moon_view(), maps.get(), believed @ np.diag([1 / k[0], 1 / k[1]]))
    if abs(err_pct) < 3:
        assert sol.ok, sol.message
        assert sol.scale_factor == pytest.approx(1 / (1 + err_pct / 100), abs=0.004)
        assert "image scale" in sol.message
    if sol.ok:
        assert _label_error(sol, sky, cam, k) < 20  # px (3.6")
        assert sol.inside_score is None or sol.inside_score > 0.5


@needs_maps
@pytest.mark.parametrize("err_pct", [0.0, 3.0])
def test_mosaic_finds_where_it_starts(tmp_path, err_pct):
    import time

    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.control.field import SkyAngle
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
    sky.optics.barlow_error_pct = err_pct  # the real Barlow a little stronger than the one set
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
                           solve=lambda img, m, quiet: solve(img, sky.moon_view(), maps.get(), m).frame,
                           sky=SkyAngle(mount, "eq", max_age_s=0.0))
        run._calibrate(tap)
        tiles = len(run.plan.tiles)
        off = run._find_start(tap)
        truth = (np.array([cam.info.max_width, cam.info.max_height]) / 2 - sky.object_sensor_pos(cam.info)) / 2
        assert run.start_offset is not None
        # the solve measured the real scale, and the plan is made with it (the Moon is bigger on the sensor)
        # (within 0.6 %: the simulated seeing runs on the wall clock, and on a busy computer the solve's
        # frames see more of it)
        assert run.scale == pytest.approx(scale / (1 + err_pct / 100), rel=0.006)
        if err_pct:
            assert len(run.plan.tiles) >= tiles
        # the Moon's centre is ~1200 px outside the image: a few tenths of a degree in the solved angle move it
        # by ~10 px. Plenty for the mosaic, which needs the start to well within a tile's overlap (~390 px)
        assert math.hypot(*(off - truth)) < 20  # binned px (8")
        assert len(run.track) == 1 and run.fov is not None  # the start field is on the map
        # the live solver follows the field as the mount moves
        run._start_live()
        mount.goto_offset(-300.0 / math.cos(math.radians(sky.TARGET_DEC0)), 200.0)
        mount.wait_idle()
        t_moved = time.time()
        t0 = time.time()
        while time.time() - t0 < 30 and not (run.track and run.track[-1][0] > t_moved + 1.0):
            time.sleep(0.1)
        run.live.stop()
        assert run.track[-1][0] > t_moved, "no live solve after the move"
        truth2 = (np.array([cam.info.max_width, cam.info.max_height]) / 2 - sky.object_sensor_pos(cam.info)) / 2
        assert math.hypot(*(np.array(run.track[-1][1:]) - truth2)) < 20
        assert math.hypot(*(truth2 - truth)) > 100  # it really moved
        # turned over on the pier (before a retake of missing tiles): the picture is upside down, the place the same
        sky.flip()
        time.sleep(0.5)
        off = run._find_start(tap, replan=False)
        truth3 = (np.array([cam.info.max_width, cam.info.max_height]) / 2 - sky.object_sensor_pos(cam.info)) / 2
        assert math.hypot(*(off + truth3)) < 20  # (as the camera was at the calibration: 180° from now)
        # where it starts cannot be solved: it stops, rather than assume the Moon's centre (every tile is
        # placed relative to the start, so a wrong start shifts the whole mosaic)
        run.solve = lambda img, m, quiet: None
        run.s.start_attempts = 2
        with pytest.raises(RuntimeError, match="could not find where on the Moon"):
            run._find_start(tap)
    finally:
        eng.stop()


@needs_maps
def test_mosaic_sets_the_exposure_on_the_brightest_tile(tmp_path):
    """Started far over-exposed on the Moon's centre: the mosaic goes to the tile predicted to be the
    brightest, runs auto exposure there, and then takes every tile with that one exposure without clipping."""
    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.control.mosaic import MosaicRunner, MosaicSettings
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.mount import SimMount
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.imaging.autoexpose import AutoExposureSettings, measure_level
    from planetary_imager.lunar.render import render
    from planetary_imager.lunar.solver import solve

    sky = SimSky("moon", seed=7)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))  # waxing gibbous
    sky.optics.focal_mm = 1300.0  # a few tiles only
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    sky.optics.focus_pos = sky.optics.best_focus
    mount = SimMount(sky, guide_rate=0.5, goto_error_arcsec=2.0)
    mount.connect()
    mount.set_tracking_rate("lunar")
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 20000)  # far too long: the whole lit disk clips
    cam.set_control("gain", 200)
    cam.set_roi(cam.full_roi(2))
    eng = CaptureEngine(cam)
    eng.stabilizer.s.roi_keeper = False
    eng.start()
    view = sky.moon_view()
    try:
        s = MosaicSettings(frames_per_tile=2, settle_s=0.2, preview_frames=2, out_dir=str(tmp_path),
                           live_solve=False, auto_exposure=AutoExposureSettings(target=0.75, max_exposure_us=10000))
        logs = []
        run = MosaicRunner(eng, mount, cam.pixel_scale(1300.0), s, log_cb=logs.append,
                           solve=lambda img, m, quiet: solve(img, view, maps.get(), m).frame,
                           render_moon=lambda m, c, shape: render(view, maps.get(), m, c, shape))
        levels = {}
        record = run._record

        def measured(tile, *level):  # each tile's level, at the exposure it is recorded with
            f = eng.latest()
            levels[tile.index] = (measure_level(f.data, f.bit_depth), f.exposure_us, f.gain)
            return record(tile, *level)

        run._record = measured
        run.start()
        run._thread.join(timeout=600)
        assert run.state == "done", logs[-6:]
        assert run.brightest is not None and run.exposure is not None, logs
        assert run.exposure[0] < 20000  # auto exposure brought it down
        assert {(e, g) for _, e, g in levels.values()} == {run.exposure}  # one exposure for every tile
        worst = max(lv.clipped for lv, _, _ in levels.values())
        assert worst < 0.01, (worst, logs)
        top = max(lv.level for lv, _, _ in levels.values())
        assert levels[run.brightest][0].level >= 0.85 * top  # the prediction picked (one of) the brightest
        assert any("brightest tile" in m for m in logs)
    finally:
        eng.stop()


@needs_maps
def test_tracker_on_a_small_field():
    """The live label backend: a 640x480 field (2'), orientation unknown (blind solve), then following a
    move of the field without a new solve."""
    import time

    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.lunar.tracker import MoonTracker

    sky = SimSky("moon", seed=4)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.MOON_RATE = 0.0  # it stands still while it is solved (3 px a second, a lot on a busy computer)
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    sky.optics.focus_pos = sky.optics.best_focus
    sky.manual_offset = np.array([350.0, -250.0])
    cam = SimCamera(sky)
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.set_roi(Roi(1200, 800, 640, 480, 1))
    eng = CaptureEngine(cam)
    eng.stabilizer.s.roi_keeper = False
    eng.start()
    tr = MoonTracker(eng.latest, sky.moon_view, maps.get, lambda: cam.pixel_scale(2500.0), solve_every_s=600)
    tr.start()
    try:
        t0 = time.time()
        while tr.frame is None and time.time() - t0 < 60:
            time.sleep(0.2)
        assert tr.frame is not None, tr.status

        def err() -> float:
            """Distance (px) between the tracker's Moon centre and the true one, averaged over ~1.2 s. The
            tracker follows the seeing's image motion (here ~3 px rms per axis, new in every frame), which
            the truth does not have: single instants are 3-10 px off however good the solve is. Its mean
            (the tracker updates at 8 Hz: ten samples) leaves the solve's own error, 0-4 px in 100 runs."""
            d = []
            for _ in range(10):
                truth = sky.object_sensor_pos(cam.info)  # the Moon's centre, sensor px
                c = tr.frame.centre
                d.append((c[0] - truth[0], c[1] - truth[1]))
                time.sleep(1 / tr.track_hz)
            return math.hypot(*np.mean(d, axis=0))

        assert err() < 8  # px (1.6")
        sky.manual_offset = np.array([330.0, -235.0])  # ~25": ~120 px
        time.sleep(1.5)
        assert tr.tracking and tr.solves == 1
        assert err() < 8
    finally:
        tr.stop(wait=True)
        eng.stop()
        cam.close()


@needs_maps
def test_tracker_after_big_moves():
    """Mosaic steps and Go to move the field by most of the frame. Phase correlation is circular: after a
    move of 80 % of the frame it can report -20 % with a weak response, which once put the labels a whole
    frame off until the next solve (none while recording). Now the field is either followed right or lost
    (labels hidden, solved again); and a move of more than a quarter of the frame is solved at once."""
    import time

    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.lunar.tracker import MoonTracker

    sky = SimSky("moon", seed=1)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.MOON_RATE = 0.0  # it stands still while it is solved (3 px a second, a lot on a busy computer)
    sky.optics.focal_mm = 2742.5
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    sky.optics.focus_pos = sky.optics.best_focus
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.set_roi(cam.full_roi(2))
    cam.start()
    scale = cam.pixel_scale(2742.5)  # arcsec per binned px
    w_sky, h_sky = cam.roi.w * scale, cam.roi.h * scale
    m = sky.sensor_to_sky_matrix(cam.info) * 2
    try:
        tr = MoonTracker(lambda: cam.read_frame(10000), sky.moon_view, maps.get, lambda: scale,
                         orientation=lambda: m, solve_every_s=600)

        def err() -> float:  # the tracker's Moon centre against the true one, binned px
            truth = sky.object_sensor_pos(cam.info) / 2
            return math.hypot(tr.frame.centre[0] - truth[0], tr.frame.centre[1] - truth[1])

        for start in ((501.0, 301.0), (-401.0, -501.0), (0.0, 0.0)):
            sky.manual_offset = np.array(start)
            tr.reset()
            tr.step()
            assert tr.frame is not None and err() < 10, tr.status
            for de, dn in ((0.8 * w_sky, 0.0), (0.0, 0.8 * h_sky), (-0.55 * w_sky, 0.0)):
                sky.manual_offset = np.array(start) + (de, dn)
                solves = tr.solves
                tr.t_tracked = time.time()  # (as if the last frame matched: a lost field is not solved yet)
                tr.step()
                if tr.solves == solves:  # not solved again: then it must not follow a wrong shift
                    assert not tr._followed or err() < 15, (start, de, dn, err())
                else:
                    assert err() < 10, tr.status
                sky.manual_offset = np.array(start)
                tr.reset()
                tr.step()
        # a move of a third of the frame: followed (a strong match) and the new field solved at once
        sky.manual_offset = np.array((0.0, 0.0))
        tr.reset()
        tr.step()
        solves = tr.solves
        sky.manual_offset = np.array((0.33 * w_sky, 0.0))
        tr.step()
        assert tr.solves == solves + 1 and err() < 10, tr.status
    finally:
        cam.close()


def test_conformal_keeps_turn_and_mirroring_only():
    from planetary_imager.lunar.tracker import conformal

    t = math.radians(23.0)
    rot = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    for mirror in (np.eye(2), np.diag([-1.0, 1.0])):
        true = 0.2 * rot @ mirror
        skewed = true @ np.array([[1.0, 0.1], [0.0, 1.0]])  # a calibration whose axes are 6 deg off square
        c = conformal(skewed, 0.2)
        assert np.allclose(c.T @ c, 0.04 * np.eye(2))  # no skew, the given scale
        assert np.sign(np.linalg.det(c)) == np.sign(np.linalg.det(true))
        assert abs(math.degrees(math.atan2(c[1, 0], c[0, 0]) - math.atan2(true[1, 0], true[0, 0]))) < 3.5


@needs_maps
def test_tracker_with_a_skewed_mount_calibration():
    """The orientation from a mount calibration is a little skewed and turned (measured with guide pulses).
    The solve must not keep that: the names near the corners of a full frame must be where they are, not
    only the centre (it used to accept a solve at score ~0.3 with labels ~60 px off at the edges)."""
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.lunar.tracker import MoonTracker

    sky = SimSky("moon", seed=4)
    sky.set_time(datetime(2026, 12, 18, 20, tzinfo=timezone.utc))
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    sky.optics.seeing_fwhm = 0.5
    sky.optics.focus_pos = sky.optics.best_focus
    sky.manual_offset = np.array([-480.0, 200.0])
    cam = SimCamera(sky)
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.start()
    try:
        m = sky.sensor_to_sky_matrix(cam.info)
        t = math.radians(3.0)
        cal = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]]) @ m @ np.array([[1, 0.1], [0, 1]])
        frames = []

        def latest():
            frames.append(cam.read_frame(5000))
            return frames[-1]

        tr = MoonTracker(latest, sky.moon_view, maps.get, lambda: cam.pixel_scale(sky.optics.focal_mm),
                         orientation=lambda: cal)
        tr.step()
        assert tr.frame is not None, tr.status
        f = frames[-1]
        s = sky._seeing
        truth = MoonFrame(sky.moon_view(), m, tuple(np.linalg.solve(m, -(sky.pointing(s.last_t) + s.tilt))
                                                    + np.array([cam.info.max_width / 2, cam.info.max_height / 2])
                                                    - 0.5))
        w, h = f.roi.w, f.roi.h
        for x, y in ((0.1 * w, 0.1 * h), (0.9 * w, 0.1 * h), (0.1 * w, 0.9 * h), (0.9 * w, 0.9 * h)):
            lat, lon, on = truth.selen_of(x, y)
            assert on
            xs, ys, _ = tr.frame.px_of_selen(lat, lon)
            assert math.hypot(float(xs) - x, float(ys) - y) < 6, (x, y, float(xs), float(ys), tr.status)
    finally:
        cam.close()


def test_solver_turn_is_the_same_for_square_pixels_and_right_for_others():
    """_turned: for square px exactly the old m @ R @ F; for px that are not quite square (a shrunk image)
    the turn of the unshrunk image, shrunk."""
    import math

    import numpy as np

    from planetary_imager.lunar.solver import _turned

    def old(m, deg, mirror):
        t = math.radians(deg)
        r = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
        return m @ (r @ np.diag([-1.0, 1.0]) if mirror else r)

    t = math.radians(33.0)
    rot = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    k_inv = np.diag([1 / 0.2584, 1 / 0.2582])  # small px -> frame px
    for m in (0.4 * rot, 0.4 * rot @ np.diag([1.0, -1.0]), np.array([[-0.4, 0.0], [0.0, -0.4]])):
        for deg in (-3.0, 0.0, 1.5, 90.0, 200.0):
            for mirror in (False, True):
                assert np.allclose(_turned(m, deg, mirror), old(m, deg, mirror), atol=1e-12)
                assert np.allclose(_turned(m @ k_inv, deg, mirror), old(m, deg, mirror) @ k_inv, atol=1e-12)



@pytest.mark.parametrize("typed, meant", [
    ("Kopernikus", "Copernicus"), ("copernicus ", "Copernicus"), ("Tyco", "Tycho"), ("Ptolemaios", "Ptolemaeus"),
    ("Archimedis", "Archimedes"), ("Gassendy", "Gassendi"), ("Mare Imbrum", "Mare Imbrium"), ("Aristarcus", "Aristarchus"),
    ("Theophilos", "Theophilus"), ("apollo 17", "Apollo 17"), ("Apollo17", "Apollo 17"), ("Klavius", "Clavius"),
    ("Posidonios", "Posidonius"), ("Plato", "Plato"), ("Nowhere at all", None), ("xyz", None), ("", None), ("Hyginius", "Hyginus")])
def test_names_as_people_type_them(typed, meant):
    f = features.find(typed) or features.guess(typed)
    assert (f.name if f else None) == meant


def test_the_apollo_sites_are_where_their_surroundings_are():
    for site, near in (("Apollo 11", "Statio Tranquillitatis"), ("Apollo 12", "Snowman"), ("Apollo 14", "Triplet"),
                       ("Apollo 15", "Apennine Front"), ("Apollo 16", "Stone Mountain"), ("Apollo 17", "Taurus Littrow Valley")):
        a, b = features.find(site), features.find(near)
        assert abs(a.lat - b.lat) < 0.25 and abs(a.lon - b.lon) < 0.25, site
    assert "Apollo 11" in features.names() and features.find("Apollo").kind == "crater"
