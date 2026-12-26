"""The start screen: the simulator with one press, or the camera that is plugged in."""
import os
import time
from dataclasses import replace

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

    def open_camera(ref, s, sky):
        if ref.backend != "zwo":
            return real_open(ref, s, sky)
        cam = SimCamera(SimSky("jupiter"))
        cam.info = replace(cam.info, serial="1f2e" + ref.id)  # (ZWO: known only now, not in the scan)
        return cam

    monkeypatch.setattr(registry, "scan", scan)
    monkeypatch.setattr(registry, "open_camera", open_camera)

    def window(*cameras, before=(), settings=None, **kw):
        """cameras: plugged in after the start; before: already there. settings: the ones of an earlier window."""
        plugged[:] = [registry.CameraRef("zwo", str(i), m) for i, m in enumerate(before)]
        w = MainWindow(settings or Settings(out_dir=str(tmp_path), **kw))
        windows.append(w)
        w.resize(2200, 1000)  # (the tests have a wide font)
        w.show()
        pump(app, 5, lambda: not w._scanning)
        if cameras:
            plugged[:] = [registry.CameraRef("zwo", str(i), m) for i, m in enumerate(cameras)]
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


def test_the_camera_used_the_last_time_is_chosen_after_a_restart(app, make):
    """ZWO's scan tells no serial number: the camera saved by its serial was never found again, and the list
    went back to the simulator."""
    w = make(before=["ASI120MM", "ASI462MC"])
    assert w.select_camera("zwo:ASI462MC")
    w.cam_btn.setChecked(True)
    s = w.ctx.settings
    assert (s.camera_choice, s.camera_model) == ("zwo:1f2e1", "ASI462MC")
    w.close()
    again = make(before=["ASI120MM", "ASI462MC"], settings=s)
    assert again.cam_combo.currentData() == "zwo:ASI462MC" and again.ctx.camera is None
    again.start_view.camera_b.click()  # two cameras, and it knows which
    assert pump(app, 5, lambda: again.ctx.camera is not None)
    assert s.camera_choice == "zwo:1f2e1"
    again.close()
    other = make(before=["ASI120MM"], settings=s)  # it is not plugged in: not taken for the other one
    assert other.cam_combo.currentData().startswith("sim:") and other._cam_wanted == "zwo:1f2e1"
    assert other.select_camera("sim:ASI120MC") and not other._cam_wanted  # another one picked: no longer waited for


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


@pytest.mark.parametrize("slow", [False, True])
def test_a_usb3_camera_on_a_usb2_connection_is_told(app, make, monkeypatch, slow):
    """An ASI178MC gave 5 pictures a second instead of 25, and nothing said why."""
    w = make(before=["ASI178MC"])
    opened = registry.open_camera

    def open_camera(ref, s, sky):
        cam = opened(ref, s, sky)
        cam.info = replace(cam.info, usb_slow=slow)
        return cam

    monkeypatch.setattr(registry, "open_camera", open_camera)
    assert w.select_camera("zwo:ASI178MC")
    w.cam_btn.setChecked(True)
    assert w.ctx.camera is not None
    assert ("a USB 3 camera, connected at USB 2 speed" in w.logbox.toPlainText()) is slow
