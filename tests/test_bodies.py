"""The planets, the Sun and their moons (bodies package) against JPL Horizons, the rotation limit, the Object
view's orientation and the simulator's planet scenes."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from planetary_imager.bodies import catalog, info, moons
from planetary_imager.bodies.ephemeris import view
from planetary_imager.lunar.ephemeris import Site

T1 = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
T2 = datetime(2027, 1, 11, 6, 0, tzinfo=timezone.utc)

# JPL Horizons, geocentric (500@399), apparent RA/Dec, quantities 13, 14, 15, 17, 20 (queried 2026-12-20):
# key, time, RA, Dec, diameter ", sub-observer lon, lat, sub-solar lon, lat, north pole PA, distance AU
HORIZONS = [
    ("jupiter", T1, 149.468798, 13.357989, 41.45033, 157.762601, -0.510900, 166.839823, -0.015418, 22.2137, 4.756190),
    ("jupiter", T2, 148.263427, 13.875969, 43.78584, 89.747512, -0.556105, 95.787908, -0.124640, 21.9404, 4.502498),
    ("saturn", T1, 8.341202, 0.871407, 18.08161, 333.849488, -7.559590, 328.529541, -10.808875, 3.5159, 9.191350),
    ("saturn", T2, 9.042816, 1.272314, 17.38787, 11.615791, -8.100812, 6.277075, -11.204920, 3.4536, 9.558065),
    ("mars", T1, 160.524821, 11.324202, 9.248130, 351.416089, 23.073070, 26.860937, 15.402554, 14.5777, 1.012670),
    ("mars", T2, 163.330123, 11.017882, 11.19426, 236.160431, 22.632511, 264.729006, 18.662991, 16.2599, 0.836616),
    ("venus", T1, 220.649935, -12.528117, 29.65525, 69.736084, -1.879698, 330.023719, -2.377875, 17.8414, 0.562746),
    ("venus", T2, 242.738989, -17.716709, 22.82308, 124.633598, -2.272488, 39.134300, -2.595239, 11.2008, 0.731207),
    ("uranus", T1, 60.677231, 20.559069, 3.802927, 159.898198, 73.679371, 161.955026, 74.735141, 285.5090, 18.533423),
    ("sun", T1, 267.927450, -23.423774, 1949.908, 319.611174, -1.502509, None, None, 7.9202, 0.983873),
    ("sun", T2, 292.458919, -21.832866, 1950.713, 26.556911, -4.116707, None, None, 357.2363, 0.983467),
]


def _dang(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


@pytest.mark.parametrize("row", HORIZONS, ids=lambda r: f"{r[0]}-{r[1]:%Y%m%d}")
def test_bodies_match_horizons(row):
    key, t, ra, dec, diam, slon, slat, sunlon, sunlat, pa, dist = row
    v = view(key, t)
    # positions from JPL's approximate elements (Standish): good to a few arcminutes for Saturn
    assert _dang(v.ra, ra) * math.cos(math.radians(dec)) < 0.1 and abs(v.dec - dec) < 0.1
    assert abs(v.diameter_arcsec / diam - 1) < 0.002
    assert abs(v.distance_au / dist - 1) < 0.001
    # the orientation is what the Object view is about: central meridian, tilt and the axis on the sky
    assert _dang(v.sub_obs_lon, slon) < 0.1
    assert abs(v.sub_obs_lat - slat) < 0.06
    assert _dang(v.pole_pa, pa) < 0.03
    if sunlon is not None:
        assert _dang(v.sub_sun_lon, sunlon) < 0.1 and abs(v.sub_sun_lat - sunlat) < 0.06


# Horizons quantity 6: the moon's offset from the planet, arcsec (X toward east, Y north)
GALILEAN = {T1: {"Io": (20.530, -9.352), "Europa": (-179.899, 72.863), "Ganymede": (-201.422, 81.142),
                 "Callisto": (-28.936, 6.185)},
            T2: {"Io": (-77.089, 31.928), "Europa": (36.204, -17.992), "Ganymede": (-20.072, 5.602),
                 "Callisto": (480.561, -188.499)}}
SATURN_MOONS = {T1: {"Titan": (69.682, -21.770), "Rhea": (-78.186, 4.046)},
                T2: {"Titan": (55.447, 17.254), "Rhea": (-71.152, 7.578)}}


@pytest.mark.parametrize("t", [T1, T2], ids=["dec20", "jan11"])
def test_galilean_moons_match_horizons(t):
    v = view("jupiter", t)
    got = {s.name: s.pos[:2] * v.radius_arcsec for s in moons.satellites(v)}
    for name, (x, y) in GALILEAN[t].items():
        err = math.hypot(got[name][0] - x, got[name][1] - y)
        assert err < 1.0, (name, got[name], (x, y))


@pytest.mark.parametrize("t", [T1, T2], ids=["dec20", "jan11"])
def test_saturn_moons_match_horizons(t):
    v = view("saturn", t)
    got = {s.name: s.pos[:2] * v.radius_arcsec for s in moons.satellites(v)}
    for name, (x, y) in SATURN_MOONS[t].items():
        assert math.hypot(got[name][0] - x, got[name][1] - y) < 0.3, (name, got[name], (x, y))


# transits of Jupiter's moons in February 2027: day, hour and minute when the moon first and last touches the disk (JPL
# Horizons' visibility flags)
TRANSITS = {"Io": ((1, 5, 19), (1, 7, 39)), "Europa": ((3, 3, 27), (3, 6, 23)),
            "Ganymede": ((5, 5, 29), (5, 9, 15)), "Callisto": ((16, 5, 57), (16, 10, 45))}


@pytest.mark.parametrize("name", TRANSITS)
def test_moon_transits_when_jpl_says(name):
    """The middle of the transit (JPL counts from the moon's edge, the app from its centre). Callisto and Ganymede
    were 3 to 10 minutes off."""
    first, last = (datetime(2027, 2, *x, tzinfo=timezone.utc) for x in TRANSITS[name])
    ev = moons.events(first - timedelta(hours=1), 7.0)
    start, end = (next(e.when for e in ev if e.moon == name and e.what == f"transit {w}") for w in ("starts", "ends"))
    assert first < start < end < last
    off = (start + (end - start) / 2) - (first + (last - first) / 2)
    assert abs(off) < timedelta(minutes=2.5), off


# when the Moon crosses the meridian of Greenwich (UTC, to the minute) and its altitude there (JPL Horizons)
MOON_TRANSITS = [(datetime(2027, 3, 1, 6, 50, tzinfo=timezone.utc), 9.927),
                 (datetime(2027, 3, 8, 12, 12, tzinfo=timezone.utc), 35.700),
                 (datetime(2027, 3, 15, 18, 9, tzinfo=timezone.utc), 65.693),
                 (datetime(2027, 3, 24, 1, 16, tzinfo=timezone.utc), 24.090)]


@pytest.mark.parametrize("transit, altitude", MOON_TRANSITS)
@pytest.mark.parametrize("hours", [-11, -4, 0, 9])
def test_moon_is_highest_when_jpl_says(transit, altitude, hours):
    """Asked hours before or after: the Moon moves meanwhile (it was up to half an hour and 3 degrees wrong)."""
    when, site = transit + timedelta(hours=hours), Site(51.5, 0.0)
    rows = dict(info.info_lines(view("moon", when, site), info.InfoContext(site, 200.0)))
    at = {info.local_hm(transit + timedelta(minutes=m)) for m in (-1, 0, 1)}
    text = rows["Altitude"].split("; ")[1]
    assert text.startswith(f"highest {altitude:.0f}°") and text.split(" at ")[1] in at, (text, at)


def test_moon_events_come_in_pairs():
    """Io's transit over 48 h: it starts, and ends about 2 to 2.5 hours later."""
    ev = moons.events(T1, 48.0, step_min=4.0)
    assert ev and all(a.when <= b.when for a, b in zip(ev, ev[1:]))
    starts = [e.when for e in ev if e.moon == "Io" and e.what == "transit starts"]
    ends = [e.when for e in ev if e.moon == "Io" and e.what == "transit ends"]
    assert starts and ends
    s = starts[0]
    e = min(t for t in ends if t > s)
    assert timedelta(hours=1.7) < e - s < timedelta(hours=2.6)


def test_rotation_limit_is_tangas_rule():
    """t = blur * P / (pi * D * cos B): Tanga's rule of thumb 1150 * P[h] * blur / D for Jupiter."""
    v = view("jupiter", T1)
    blur = info.blur_allowed(254.0, 0.2)
    assert blur == pytest.approx(116.0 / 254.0)
    t = info.rotation_limit_s(v, blur)
    assert t == pytest.approx(1150 * 9.925 * blur / v.diameter_arcsec, rel=0.02)
    assert 100 < t < 150  # about two minutes, as imagers know it
    # a coarse pixel limits instead of the telescope
    assert info.blur_allowed(254.0, 0.8) == 0.8
    assert info.rotation_limit_s(view("moon", T1, Site(56.0, 10.0)), blur) is None


def test_capture_warning_only_when_too_long():
    v = view("jupiter", T1)
    ctx = info.InfoContext(Site(56.0, 10.0), 254.0, 0.2, 2.4, 2500.0, capture_s=60.0)
    assert info.capture_warning(v, ctx) is None
    ctx.capture_s = 400.0
    assert "derotate" in info.capture_warning(v, ctx)
    labels = [a for a, _ in info.info_lines(v, ctx)]
    assert {"Distance", "Size", "Altitude", "Central meridian", "Longest capture", "Focal ratio"} <= set(labels)


def test_great_red_spot_crosses_the_central_meridian_on_time():
    v = view("jupiter", T1)
    grs = info.grs_longitude(T1, *info.GRS_DEFAULT)
    _, nxt = info.grs_transits(v, grs)
    assert _dang(view("jupiter", nxt).extras["cm2"], grs) < 0.5


def test_labels_sit_on_the_flattened_globe():
    """A label's point (planetographic latitude) is on the ellipsoid render() draws: Jupiter's pole at 1 - f."""
    from planetary_imager.bodies.render import sky_of_body

    v = view("jupiter", T1)
    body = v.to_sky.T  # sky -> body
    for lat in (0.0, -22.3, 60.0, 90.0):
        x, y, z = body @ sky_of_body(v, lat, 30.0)
        assert x * x + y * y + (z / (1 - v.flattening)) ** 2 == pytest.approx(1.0, abs=1e-9)
        # the surface normal there has the planetographic latitude
        if abs(lat) < 90:
            normal_lat = math.degrees(math.atan2(z / (1 - v.flattening) ** 2, math.hypot(x, y)))
            assert normal_lat == pytest.approx(lat, abs=1e-6)


def test_target_names_pick_the_body():
    assert catalog.by_name("Jupiter").key == "jupiter"
    assert catalog.by_name("jup_IR").key == "jupiter"
    assert catalog.by_name("Månen").key == "moon"
    assert catalog.by_name("Sol").key == "sun"
    assert catalog.by_name("M42") is None


# ------------------------------------------------------------------ the Object view's orientation
def test_manual_orientation_round_trip():
    from planetary_imager.gui.object_view import is_mirrored, manual_px_to_sky, north_angle_of

    np.testing.assert_allclose(manual_px_to_sky(0.0, False), [[-1, 0], [0, -1]], atol=1e-12)  # N up, E left
    for ang in (0.0, 37.0, 181.0, 300.0):
        for mir in (False, True):
            m = manual_px_to_sky(ang, mir)
            assert north_angle_of(m) == pytest.approx(ang, abs=1e-9)
            assert is_mirrored(m) == mir


def test_manual_orientation_matches_the_simulated_camera():
    """Set by hand from the simulator's true orientation, the hand-set matrix is the camera's."""
    from planetary_imager.gui.object_view import is_mirrored, manual_px_to_sky, north_angle_of
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky

    sky = SimSky("star")
    cam = SimCamera(sky, realtime=False)
    for angle in (0.0, 23.0, 140.0):
        sky.optics.camera_angle_deg = angle
        m = sky.sensor_to_sky_matrix(cam.info)
        m = m / math.sqrt(abs(np.linalg.det(m)))
        np.testing.assert_allclose(manual_px_to_sky(north_angle_of(m), is_mirrored(m)), m, atol=1e-9)


def _arrow_x(key: str, t: datetime = T1) -> float:
    """How far the Object view's rotation arrow runs along the image x (north up, east left, not mirrored)."""
    from planetary_imager.gui.object_view import manual_px_to_sky, picture

    v = view(key, t)
    state, _ = picture(v, manual_px_to_sky(0.0, False), 90.0, [])
    a, b = (state["sky_to_px"] @ state["arc"][0]), (state["sky_to_px"] @ state["arc"][-1])
    return float(b[0] - a[0])


def test_rotation_arrow_points_the_way_features_move():
    """Seen directly (east left), a prograde planet's features move from the east limb to the west: right.
    Venus turns the other way."""
    for key in ("jupiter", "mars", "saturn", "sun"):
        assert _arrow_x(key) > 0, key
    assert _arrow_x("venus") < 0


# ------------------------------------------------------------------ the simulator's planets
def test_body_scene_is_the_real_planet():
    from planetary_imager.hardware.sim.sky import SimSky

    sky = SimSky("jupiter")
    sky.live_scenes = False
    sky.set_time(T1)
    sc = sky.scene
    v = view("jupiter", sky.now())
    assert sc.name == "jupiter" and sc.image.ndim == 3
    assert sc.diameter_arcsec == pytest.approx(v.diameter_arcsec, rel=1e-3)
    # the disk fills the scene: about the planet's diameter in pixels across the middle row
    row = sc.image[sc.image.shape[0] // 2, :, 1] > 0.05
    assert row.sum() * sc.arcsec_per_px == pytest.approx(v.diameter_arcsec, rel=0.05)
    # moons beyond the scene are drawn by the camera as small disks
    assert len(sc.points) >= 2


def test_simulated_sun_without_todays_image_is_a_plain_disk():
    from planetary_imager.hardware.sim.sky import SimSky

    sky = SimSky("sun")
    sky.live_scenes = False
    sc = sky.scene
    assert sc.name == "sun" and sc.diameter_arcsec > 1900
    mid = sc.image[sc.image.shape[0] // 2, sc.image.shape[1] // 2]
    assert mid.max() > 0.8  # bright centre; the limb is darker
    edge = sc.image[sc.image.shape[0] // 2, int(sc.image.shape[1] * 0.04)]
    assert edge.max() < mid.max()


def test_noaa_regions_newest_report():
    from planetary_imager.bodies.sun_data import parse_regions

    data = [{"region": 4590, "observed_date": "2026-12-19", "latitude": 10, "carrington_longitude": 300},
            {"region": 4592, "observed_date": "2026-12-20", "latitude": -12, "carrington_longitude": 310,
             "spot_class": "Cso", "area": 120},
            {"region": 4591, "observed_date": "2026-12-20", "latitude": 8, "carrington_longitude": None}]
    regions, day = parse_regions(data)
    assert day == "2026-12-20" and [r.number for r in regions] == [4592]


# ---------------------------------------------------------------------------- the Great Red Spot, online
# IMCCE JGRS's answer on 2026-12-20 for two dates 60 days apart (trimmed to the fields used)
JGRS_ANSWER = """{"sso":{"name":"Jupiter"},"data":[
 {"Date":"2026-10-21T00:00:00.000","GRS long":101.90656703175426,"GRS lat":-22.405062},
 {"Date":"2026-12-20T00:00:00.000","GRS long":105.08995712904996,"GRS lat":-22.405062}]}"""
# the sentence on Sky & Telescope's transit page (December 2026), in its markup
ST_PAGE = ("<p><strong>Note:</strong> Local times are based on ...</p><p>These predictions assume the Red Spot "
           "will be at Jovian System II longitude 91&deg; on June 1, 2026, with a continued drift of 1.75&deg; per "
           "month, based on historical trends noted by <a href='http://jupos.org'>JUPOS</a>.</p>")


def test_grs_from_jgrs_and_sky_and_telescope():
    from planetary_imager.bodies import grs_online as g

    v = g.parse_jgrs(JGRS_ANSWER)
    assert (v.l2, v.on, v.source) == (105.1, "2026-12-20", "IMCCE (JUPOS)")
    assert v.drift == pytest.approx(3.183 / 60 * 30.44, abs=0.01)
    # across 360 -> 0 the drift stays small and positive
    wrap = JGRS_ANSWER.replace("101.90656703175426", "358.5").replace("105.08995712904996", "1.5")
    assert g.parse_jgrs(wrap).drift == pytest.approx(3.0 / 60 * 30.44, abs=0.01)
    with pytest.raises(ValueError):
        g.parse_jgrs('{"flag":-1,"message":"JGRS.ephemeris -> Bad request"}')
    with pytest.raises(ValueError):  # a jump of 90 degrees in 60 days is not believed
        g.parse_jgrs(JGRS_ANSWER.replace("105.08995712904996", "191.9"))
    s = g.parse_st(ST_PAGE)
    assert (s.l2, s.on, s.drift) == (91.0, "2026-06-01", 1.75)
    with pytest.raises(ValueError):
        g.parse_st("<p>The page was redesigned.</p>")
    # the two agree to within a few degrees today
    assert abs(info.grs_longitude(datetime(2026, 12, 20, tzinfo=timezone.utc), s.l2, s.on, s.drift) - v.l2) < 4


def test_grs_fetch_falls_back_to_sky_and_telescope(monkeypatch):
    from datetime import date

    from planetary_imager.bodies import grs_online as g

    asked = []

    def fake(url):
        asked.append(url)
        if url.startswith(g.JGRS_URL):
            raise OSError("IMCCE is down")
        return ST_PAGE.encode()

    monkeypatch.setattr(g, "_get", fake)
    v = g.fetch(date(2026, 12, 20))
    assert v.source.startswith("Sky & Telescope") and v.l2 == 91.0
    assert "-ep=2026-10-21" in asked[0] and "-nbd=2" in asked[0] and "-step=60d" in asked[0]
    monkeypatch.setattr(g, "_get", lambda url: (_ for _ in ()).throw(OSError("offline")))
    with pytest.raises(OSError, match="IMCCE.*Sky & Telescope"):
        g.fetch(date(2026, 12, 20))


@pytest.mark.parametrize("change", ["the date", "the object and back"])
def test_an_old_drawing_does_not_replace_the_new_one(monkeypatch, change):
    """The simulator draws a planet that has turned in a thread. When the date was changed meanwhile, the old drawing came
    last: Jupiter had the size of the old date for a while, and the measured image scale was 6 % wrong."""
    import threading
    from datetime import datetime, timedelta, timezone

    from planetary_imager.hardware.sim import sky as sim_sky

    draw, go_on, drawing = sim_sky.body_scene, threading.Event(), threading.Event()

    def slow(*a):
        if threading.current_thread().name == "sim-scene":
            drawing.set()
            assert go_on.wait(30)
        return draw(*a)

    sky = sim_sky.SimSky("jupiter")
    sky.set_time(datetime(2026, 12, 25, 12, tzinfo=timezone.utc))
    old = sky.scene
    monkeypatch.setattr(sim_sky, "body_scene", slow)
    sky.time_offset += timedelta(hours=1)  # it turns: drawn again in the thread
    sky._body_check = -10.0
    assert sky.scene is old and drawing.wait(30)
    if change == "the date":
        sky.set_time(datetime(2027, 2, 11, 12, tzinfo=timezone.utc))
    else:
        sky.set_scene("saturn")
        assert sky.scene.name == "saturn"
        sky.set_scene("jupiter")
    new, sky._body_check = sky.scene, float("inf")  # (not again by itself)
    go_on.set()
    sky._body_build.join(30)
    assert sky.scene is new is not old
