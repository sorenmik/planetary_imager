"""Settings survive a restart: config/settings.json next to the program, calibration included."""
import json
import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from planetary_imager import config  # noqa: E402
from planetary_imager.config import Settings, resolve_out_dir  # noqa: E402


def test_default_out_dir_is_images_next_to_program():
    s = Settings()
    assert s.out_dir == "images"
    assert resolve_out_dir(s.out_dir) == config.app_dir() / "images"
    assert resolve_out_dir("/abs/path").is_absolute()


def test_legacy_settings_are_migrated(tmp_path):
    config.LEGACY_SETTINGS_FILE.parent.mkdir(parents=True)
    config.LEGACY_SETTINGS_FILE.write_text(json.dumps({"target": "Mars", "out_dir": config.LEGACY_OUT_DIR}))
    s = Settings.load()
    assert s.target == "Mars"
    assert s.out_dir == "images"  # the old default is replaced by the new one
    s.save()
    assert config.SETTINGS_FILE.exists()


def test_window_settings_round_trip(qapp_or_skip):
    from planetary_imager.control.guiding import Calibration
    from planetary_imager.gui.main_window import MainWindow

    w = MainWindow(Settings.load(), mode=None)
    w.cam_btn.setChecked(True)  # simulator camera
    w.preview_btn.setChecked(False)
    cp = w.capture
    cp.gain.setValue(321)
    cp.exp.setValue(7.5)
    cp.roi_combo.setCurrentText("320x240")
    cp.apply_roi()
    cp.stretch.setChecked(True)
    cp.target.setText("Saturn")
    w.mount_panel.kp.setValue(0.4)
    w.mount_btn.setChecked(True)  # simulator mount
    cal = Calibration(np.array([[0.01, -0.002], [0.003, 0.011]]))
    w.mount_panel._store_cal(cal)  # as after a calibration run
    w.focus.metric_combo.setCurrentText("fft")
    w.tabs.setCurrentWidget(w._scroll[w.focus])
    w.close()

    s = Settings.load()
    assert s.gain == 321 and s.exposure_ms == pytest.approx(7.5)
    assert s.roi_size == "320x240" and s.stretch and s.target == "Saturn"
    assert s.lock_kp == pytest.approx(0.4) and s.focus_metric == "fft"

    w2 = MainWindow(s, mode=None)
    assert w2.capture.stretch.isChecked() and w2.view.stretch
    assert w2._panel_at(w2.tabs.currentIndex()) is w2.capture  # always opens on the Capture tab
    w2.cam_btn.setChecked(True)
    w2.preview_btn.setChecked(False)
    cam = w2.ctx.camera
    assert cam.get_control("gain") == 321
    assert cam.roi.w == 320 and cam.roi.h == 240
    w2.mount_btn.setChecked(True)
    assert w2.ctx.calibration is not None
    np.testing.assert_allclose(w2.ctx.calibration.J, cal.J)
    w2.close()


@pytest.fixture
def qapp_or_skip():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])
