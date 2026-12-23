"""The start screen: the simulator with one press, or the camera that is plugged in."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from planetary_imager.config import Settings  # noqa: E402
from planetary_imager.gui.main_window import MainWindow  # noqa: E402
from planetary_imager.hardware.cameras import registry  # noqa: E402
from planetary_imager.hardware.sim.camera import SimCamera  # noqa: E402
from planetary_imager.hardware.sim.sky import SimSky  # noqa: E402


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make(app, tmp_path, monkeypatch):
    windows = []
    plugged = []  # the "real" cameras there are
    real_scan, real_open = registry.scan, registry.open_camera

    def scan(settings, which=None, timeout=10.0):
        res = real_scan(settings, ["sim"] if which and "sim" in which else [])
        if not which or "sim" not in which:
            res.cameras = list(plugged)
        return res

    monkeypatch.setattr(registry, "scan", scan)
    monkeypatch.setattr(registry, "open_camera", lambda ref, s, sky:
                        SimCamera(SimSky("jupiter")) if ref.backend == "zwo" else real_open(ref, s, sky))

    def window(*cameras, **settings):
        w = MainWindow(Settings(out_dir=str(tmp_path), **settings))
        windows.append(w)
        w.resize(2200, 1000)  # (the tests have a wide font)
        w.show()
        pump(app, 5, lambda: not w._scanning)
        plugged[:] = [registry.CameraRef("zwo", str(i), m) for i, m in enumerate(cameras)]  # (plugged in after the start)
        return w

    yield window
    for w in windows:
        w.close()
    app.processEvents()


def pump(app, sec, until):
    end = time.time() + sec
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    return until()


def test_simulator_with_one_press(app, make):
    w = make(camera_choice="zwo:GONE", mount_choice="OnStep")
    assert w.start_view.isVisible()
    # it covers neither itself nor the Object view
    assert w.view.rect().contains(w.start_view.geometry())
    assert not w.start_view.geometry().intersects(w.object_view.geometry())
    w.start_view.sim_b.click()
    assert w.ctx.sky is not None and w.ctx.mount is not None and not w.start_view.isVisible()
    assert w.mount_combo.currentData() == "Simulator" and "This is the simulator" in w.logbox.toPlainText()
    assert pump(app, 10, lambda: w.view._frame is not None)
    w.cam_btn.setChecked(False)  # without a camera it is back, and the old picture is gone
    assert w.start_view.isVisible() and w.view._frame is None


def test_my_camera(app, make):
    w = make()
    w.start_view.camera_b.click()
    assert "Looking" in w.start_view.state.text()
    assert pump(app, 5, lambda: "No camera found" in w.start_view.state.text())
    assert w.ctx.camera is None and w.start_view.setup_b.isVisible()


def test_the_only_camera_is_connected(app, make):
    w = make("ASI120MM")
    w.start_view.camera_b.click()
    assert pump(app, 5, lambda: w.ctx.camera is not None)
    assert w.cam_combo.currentData() == "zwo:ASI120MM" and w.ctx.sky is None and not w.start_view.isVisible()


def test_with_several_cameras_the_last_one_used_or_a_choice(app, make):
    w = make("ASI120MM", "ASI462MC")
    w.start_view.camera_b.click()
    assert pump(app, 5, lambda: "2 cameras found" in w.start_view.state.text())
    assert w.ctx.camera is None
    w.cam_combo.hidePopup()
    w.ctx.settings.camera_choice = "zwo:ASI462MC"
    w.start_view.camera_b.click()
    assert pump(app, 5, lambda: w.ctx.camera is not None)
    assert w.cam_combo.currentData() == "zwo:ASI462MC"
