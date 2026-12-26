"""The Sun: the question about the solar filter, once each session, before a real camera shows it; and the warnings when
a real mount is near it."""
import os
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from planetary_imager.bodies.ephemeris import view  # noqa: E402
from planetary_imager.config import Settings  # noqa: E402
from planetary_imager.control import sun  # noqa: E402
from planetary_imager.gui import main_window  # noqa: E402
from planetary_imager.hardware.cameras import registry  # noqa: E402
from planetary_imager.hardware import mount as mounts  # noqa: E402
from planetary_imager.hardware.sim.camera import SimCamera  # noqa: E402
from planetary_imager.hardware.sim.mount import SimMount  # noqa: E402
from planetary_imager.hardware.sim.sky import SimSky  # noqa: E402
from planetary_imager.lunar.ephemeris import Site  # noqa: E402


@pytest.fixture
def make(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    windows = []
    real_open = registry.open_camera
    monkeypatch.setattr(registry, "open_camera", lambda ref, s, sky:
                        SimCamera(SimSky("sun")) if ref.backend == "zwo" else real_open(ref, s, sky))

    def window(answers, **settings):
        """A window with one "real" camera in the list; `answers` to the question, in turn."""
        w = main_window.MainWindow(Settings(out_dir=str(tmp_path), **settings))
        windows.append(w)
        w.asked = []
        monkeypatch.setattr(main_window, "ask_solar_filter", lambda parent: w.asked.append(1) or answers.pop(0))
        w._cam_refs["zwo:REAL"] = registry.CameraRef("zwo", "0", "REAL")
        w.cam_combo.addItem("Real camera", "zwo:REAL")
        return w

    yield window
    for w in windows:
        w.close()
    app.processEvents()


def pick(w, key):
    w.capture.body.setCurrentIndex(w.capture.body.findData(key))
    w.capture.body.activated.emit(w.capture.body.currentIndex())


def connect(w, key):
    w.cam_combo.setCurrentIndex(w.cam_combo.findData(key))
    w.cam_btn.setChecked(True)


def test_asked_when_the_sun_is_picked(make):
    w = make([False, True])
    connect(w, "zwo:REAL")
    pick(w, "saturn")
    assert w.ctx.camera is not None and not w.asked
    pick(w, "sun")  # no: back to what it was
    assert len(w.asked) == 1 and w.capture.body_key() == "saturn" and w.capture.target.text() == "Saturn"
    pick(w, "sun")
    assert len(w.asked) == 2 and w.capture.body_key() == "sun"
    pick(w, "moon")
    pick(w, "sun")  # once each session is enough
    assert len(w.asked) == 2 and w.capture.body_key() == "sun"


def test_asked_when_its_name_is_typed(make):
    w = make([False, True], target="Mars", target_body="mars")
    connect(w, "zwo:REAL")
    for body, text in (("mars", "Mars"), ("sun", "sun")):
        w.capture.target.setText("sun")
        w.capture.target.editingFinished.emit()
        assert w.capture.body_key() == body and w.capture.target.text() == text
    assert len(w.asked) == 2


def test_asked_before_a_camera_is_connected(make):
    """The Sun is the object already (saved, or picked without a camera): no camera without an answer."""
    w = make([False, True], target="Sun", target_body="sun", object_type="surface")
    assert not w.asked
    connect(w, "zwo:REAL")
    assert len(w.asked) == 1 and w.ctx.camera is None and not w.cam_btn.isChecked()
    assert "fit the solar filter first" in w.logbox.toPlainText()
    connect(w, "zwo:REAL")
    assert w.ctx.camera is not None and len(w.asked) == 2


def test_not_asked_in_the_simulator(make):
    w = make([])
    pick(w, "sun")
    connect(w, "sim:ASI178MC")
    pick(w, "jupiter")
    pick(w, "sun")
    assert not w.asked and w.capture.body_key() == "sun"


def test_no_is_the_safe_answer(monkeypatch):
    """Escape, Enter and the window's ✕ all mean no."""
    app = QApplication.instance() or QApplication([])  # noqa: F841
    seen = []

    def run(box):
        seen.append((box.defaultButton().text(), box.escapeButton().text(), box.informativeText()))

    monkeypatch.setattr(QMessageBox, "exec", run)
    assert main_window.ask_solar_filter(None) is False
    assert seen[0][:2] == ("No", "No") and "solar filter" in seen[0][2]
    assert main_window.ask_near_sun(None, 5.0, "Go to") is False
    assert seen[1][:2] == ("Cancel", "Cancel")


# ------------------------------------------------------------------ a mount near the Sun
class RealMount(mounts.Mount):
    """A "real" mount, pointing at (RA hours, Dec degrees)."""
    name = "Real mount"

    def __init__(self, at):
        self.at, self.gotos = at, []

    def get_radec(self):
        return self.at

    def goto(self, ra_h, dec_deg):
        self.gotos.append((ra_h, dec_deg))

    def _nothing(self, *a):
        return None

    connect = disconnect = pulse_guide = abort = set_tracking_rate = move = stop = _nothing

    def is_slewing(self):
        return False

    is_pulse_guiding = is_slewing


def _near_sun(deg):
    """RA / Dec this far north of the Sun, now."""
    sun = view("sun")
    return sun.ra / 15.0, sun.dec + deg


@pytest.fixture
def mounted(make, monkeypatch):
    app = QApplication.instance()

    def window(at, answers=(), up=True, body="", **settings):  # (body "": Generic)
        w = make([True], target_body=body, target=body.title(), **settings)
        answers = list(answers)
        w.near = []
        monkeypatch.setattr(main_window, "ask_near_sun", lambda parent, d, what: w.near.append(d) or answers.pop(0))
        monkeypatch.setattr(sun, "sun_is_up", lambda site, when=None: up)
        m = RealMount(at)
        w._mount_ready("OnStep", {}, m, None)
        t = time.monotonic()
        while w.mount_panel.radec() is None and time.monotonic() - t < 10:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        w.mount_panel.on_tick()
        return w, m

    return window


def test_separation():
    assert sun.separation_deg(10, 0, 20, 0) == pytest.approx(10)
    assert sun.separation_deg(0, 89, 180, 89) == pytest.approx(2)
    assert sun.separation_deg(359, 45, 1, 45) == pytest.approx(2 * 0.7071, abs=0.001)
    ra, dec = _near_sun(6.0)
    assert sun.sun_distance_deg(ra, dec) == pytest.approx(6.0, abs=0.01)
    # a GoTo past the Sun: the nearest it comes on the way, not at its ends
    assert sun.sun_distance_deg(ra, dec - 2, 0, -5 * 3600) < 1.0


def test_sun_is_up():
    from datetime import datetime, timezone

    site = Site(56.0, 10.0)
    assert sun.sun_is_up(site, datetime(2026, 12, 23, 11, tzinfo=timezone.utc))
    assert not sun.sun_is_up(site, datetime(2026, 12, 23, 20, tzinfo=timezone.utc))


def test_told_when_the_mount_points_near_the_sun(mounted):
    w, m = mounted(_near_sun(6.0))
    p, said = w.mount_panel, lambda: w.logbox.toPlainText().count("from the Sun. Sunlight")
    assert "6° from the Sun" in p.pos_label.text() and said() == 1
    p.on_tick()
    assert said() == 1  # once, not at every look
    p._poll = (m, "far", None, _near_sun(30.0))
    p.on_tick()
    assert "Sun" not in p.pos_label.text()
    p._poll = (m, "near", None, _near_sun(5.0))
    p.on_tick()
    assert said() == 2


def test_asked_before_a_goto_near_the_sun(mounted):
    w, _ = mounted(_near_sun(6.0), [False, True])
    assert not w.may_move_near_sun("Go to")
    assert w.near == [pytest.approx(6.0, abs=0.1)] and "Go to cancelled: the Sun is 6° away" in w.logbox.toPlainText()
    assert w.may_move_near_sun("Go to") and len(w.near) == 2
    assert w.may_move_near_sun("Go to") and len(w.near) == 2  # once for this object
    w._near_sun_ok = None
    w.mount_panel._poll = (w.ctx.mount, "", None, _near_sun(13.0))
    assert w.may_move_near_sun("Go to")  # far enough...
    with pytest.raises(IndexError):  # ...but not this one (no answer is left: it asks)
        w.may_move_near_sun("Go to", 0, -4.5 * 3600)


def test_a_thin_moon_is_near_the_sun_whatever_the_mount_says(mounted, monkeypatch):
    from dataclasses import replace

    from planetary_imager.bodies import ephemeris

    w, m = mounted((3.0, 60.0), [False], body="moon")
    real = ephemeris.view
    monkeypatch.setattr(ephemeris, "view", lambda key, *a: replace(real(key, *a), elongation=7.0) if key == "moon"
                        else real(key, *a))
    w.ctx.engine, w.ctx.camera = SimpleNamespace(running=True, recording=False), SimpleNamespace()
    w.mosaic.start()
    assert w.near == [7.0] and w.ctx.mosaic is None and "The Moon mosaic cancelled" in w.logbox.toPlainText()
    w.ctx.engine = w.ctx.camera = None


@pytest.mark.parametrize("why", ["the Sun has set", "the Sun is the object", "far away"])
def test_not_asked_without_danger(mounted, why):
    w, _ = mounted(_near_sun(40.0 if why == "far away" else 6.0), up=why != "the Sun has set", latitude_deg=50.0,
                   site_set=True, body="sun" if why == "the Sun is the object" else "")
    assert w.may_move_near_sun("Go to") and not w.near
    assert "from the Sun" not in w.mount_panel.pos_label.text()


def test_the_simulated_mount_never_asks(make):
    w = make([], target_body="venus", target="Venus")
    m = SimMount(SimSky("venus"))
    m.connect()
    m.get_radec = lambda: _near_sun(2.0)
    w._mount_ready("Simulator", {"protocol": "Direct"}, m, None)
    w.mount_panel._poll = (m, "", None, _near_sun(2.0))
    assert w.sun_distance() is None and w.may_move_near_sun("Go to")
