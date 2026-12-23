"""The question about the solar filter: once each session, before a real camera shows the Sun."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from planetary_imager.config import Settings  # noqa: E402
from planetary_imager.gui import main_window  # noqa: E402
from planetary_imager.hardware.cameras import registry  # noqa: E402
from planetary_imager.hardware.sim.camera import SimCamera  # noqa: E402
from planetary_imager.hardware.sim.sky import SimSky  # noqa: E402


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
