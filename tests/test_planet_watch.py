"""The planet leaves the picture, or is cut off at its edge: told once it is so, and not for every wobble."""
from planetary_imager.capture.planet_watch import PlanetWatch, sides_cut


def run(watch, seconds, sides, t0, setting=1, fps=10):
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
    said, t = run(w, 10, None, t, setting=2)  # too short an exposure to see it
    assert said == [] and w.state == ""
    _, t = run(w, 5, [], t, setting=2)
    assert run(w, 5, None, t, setting=2)[0] == ["gone"]
