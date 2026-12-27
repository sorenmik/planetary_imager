"""The planet leaves the picture, or is cut off at its edge: told once it is so, and not for every wobble."""
from datetime import datetime, timezone

import numpy as np
import pytest

from planetary_imager.capture.planet_watch import PlanetSize, PlanetWatch, sides_cut


def run(watch, seconds, sides, t0, setting=(1000, 200), fps=10):
    """Feed so many seconds of the same: (events, time after them)."""
    n = round(seconds * fps)
    said = [watch.look(t0 + i / fps, sides, setting) for i in range(n)]
    return [s for s in said if s], t0 + n / fps


def test_which_edges():
    frame = (100, 200, 640, 480)
    assert sides_cut((300, 400, 100, 90), frame) == []
    assert sides_cut((100, 400, 100, 90), frame) == ["left"] and sides_cut((640, 400, 100, 90), frame) == ["right"]
    assert sides_cut((90, 190, 100, 90), frame) == ["left", "top"] and sides_cut((300, 590, 100, 90), frame) == ["bottom"]
    assert sides_cut((102, 400, 100, 90), frame) == [] and sides_cut((102, 400, 100, 90), frame, near=2.5) == ["left"]


def test_cut_off_then_gone_then_back():
    w = PlanetWatch()
    said, t = run(w, 5, [], 0.0)
    assert said == [] and w.state == ""
    said, t = run(w, 3, ["right"], t)
    assert said == ["cut"] and w.state == "cut" and w.sides == ["right"]
    said, t = run(w, 5, None, t)
    assert said == ["gone"] and w.state == "gone" and w.sides == ["right"]  # (it went out on that side)
    said, t = run(w, 3, [], t)
    assert said == ["back"] and w.state == "" and w.sides == []


def test_whole_again():
    w = PlanetWatch()
    _, t = run(w, 5, [], 0.0)
    said, t = run(w, 2, ["top"], t)
    said, t = run(w, 2, [], t)
    assert said == [] and w.state == ""
    assert run(w, 2, ["top"], t)[0] == ["cut"]  # and the next time


def test_a_wobble_is_no_alarm():
    w = PlanetWatch()
    _, t = run(w, 5, [], 0.0)
    for _ in range(20):
        for sides, s in ((["left"], 0.5), ([], 0.3), (None, 0.8), ([], 0.4)):
            said, t = run(w, s, sides, t)
            assert said == [] and w.state == ""


def test_not_missed_before_it_was_there_or_after_a_new_exposure():
    w = PlanetWatch()
    assert run(w, 10, None, 0.0)[0] == []
    _, t = run(w, 1, [], 10.0)  # (a glimpse)
    said, t = run(w, 10, None, t)
    assert said == []
    _, t = run(w, 5, [], t)
    said, t = run(w, 10, None, t, setting=(100, 200))  # too short an exposure to see it
    assert said == [] and w.state == ""
    _, t = run(w, 5, [], t, setting=(100, 200))
    assert run(w, 5, None, t, setting=(100, 260))[0] == ["gone"]  # (auto exposure made it brighter: that hides nothing)


# ------------------------------------------------------------------ the planet, or one of its moons?
def _seen(size, px, t, seconds=5.0, whole=True):
    """The same size in the pictures of some seconds; were they all taken for the planet?"""
    return all([size.is_planet(px, whole, t + i * 0.1) for i in range(int(seconds * 10))])


def test_a_moon_is_no_planet():
    s = PlanetSize()
    s.expect("jupiter", 213)
    assert s.least == 0 and s.is_planet(210, True, 0.0) and _seen(s, 210, 0.1)
    assert not s.is_planet(35, True, 6.0)  # a moon: 0.17 of it, at most
    for i, px in enumerate(range(200, 110, -10)):  # it leaves: what is left of it grows small, and is no new size
        assert s.is_planet(px, False, 7.0 + i / 10)
    assert not _seen(s, 35, 8.0, seconds=60) and s.is_planet(210, True, 70.0)  # however long only the moon is there


def test_a_planet_that_changes_its_size_stays_the_planet():
    s = PlanetSize()
    s.expect("jupiter", 213)
    assert _seen(s, 600, 0.0)  # far out of focus
    px, t = 600.0, 5.0
    while px > 210:  # and focused within two seconds
        px, t = px * 0.95, t + 0.1
        assert s.is_planet(px, True, t), px
    # a lit cloud over the whole picture, for a minute: what has the right size for the planet is it, all the same
    assert _seen(s, 640, 10.0, seconds=60) and s.is_planet(150, True, 71.0) and not s.is_planet(35, True, 71.1)


def test_every_size_will_do_for_another_or_an_unknown_object():
    s = PlanetSize()
    s.expect("jupiter", 213)
    assert _seen(s, 210, 0.0)
    s.expect("mars", 50)
    assert s.is_planet(45, True, 6.0)
    s.expect("", None)  # (Generic: Jupiter, then a star)
    assert _seen(s, 210, 7.0) and s.least == 0 and s.is_planet(20, True, 13.0)


@pytest.fixture
def left_behind():
    """Jupiter, and then only one of its moons, in the simulator's camera: (place, frame)."""
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky

    sky = SimSky(seed=5)
    sky.live_scenes = False
    sky.set_time(datetime(2026, 12, 27, 7, 22, tzinfo=timezone.utc))
    o = sky.optics
    o.drift_ra = o.drift_dec = o.pe_amplitude = 0.0  # (a little out of focus, as it starts: a blurred moon is larger)
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 8000)
    cam.set_control("gain", 250)
    cam.start()
    to_sky = sky.sensor_to_sky_matrix(cam.info)
    moon = np.linalg.solve(to_sky, sky.scene.points[0][:2])  # px from the planet

    def place(only_the_moon: bool) -> None:
        at = moon if only_the_moon else np.zeros(2)
        sky.manual_offset = sky.manual_offset + to_sky @ (sky.object_sensor_pos(cam.info) + at
                                                         - (cam.info.max_width / 2 - 100, cam.info.max_height / 2 + 50))

    return cam, place


@pytest.mark.parametrize("body, taken", [("jupiter", False), ("", True)], ids=["Jupiter", "Generic"])
def test_what_is_left_when_the_planet_has_gone(left_behind, body, taken):
    """The cross, the ROI and lock-on went to the moon that was still in the picture. (Generic can be anything, a star too:
    there the moon is followed as before.)"""
    from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings
    from planetary_imager.control.guiding import DiskSource, planet_missing

    cam, place = left_behind
    st = Stabilizer(StabilizerSettings(min_move_interval_s=0.0))
    st.size.expect(body, 213 if body else None)
    st.s.roi_keeper = False
    place(only_the_moon=False)
    for _ in range(5):
        f = st.process(cam.read_frame(), cam)
        assert "object" in f.meta and not planet_missing(f, None)
    st.s.roi_keeper = True
    place(only_the_moon=True)
    before = cam.roi
    frames = [st.process(cam.read_frame(), cam) for _ in range(8)]
    assert any("object" in f.meta for f in frames) == taken
    assert (cam.roi != before) == taken
    # lock-on looks closer than the stabiliser
    for f in frames:
        f.meta.pop("object", None)
    assert all((DiskSource().position(f) is not None) == taken and planet_missing(f, None) != taken for f in frames)
