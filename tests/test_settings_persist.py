"""Settings survive a restart and a new version, calibration included; where the program keeps its files."""
import json
import os
import subprocess
import sys
from pathlib import Path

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


def test_no_test_can_reach_the_real_settings(tmp_path, monkeypatch):
    """One that undid its patches did: its window then closed and saved over the user's settings."""
    monkeypatch.undo()
    assert config.SETTINGS_FILE.is_relative_to(tmp_path)


@pytest.mark.parametrize("which", [0, 1])
def test_legacy_settings_are_migrated(tmp_path, which):
    old = config.LEGACY_SETTINGS_FILES[which]
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"target": "Mars", "out_dir": config.LEGACY_OUT_DIR}))
    s = Settings.load()
    assert s.target == "Mars"
    assert s.out_dir == "images"  # the old default is replaced by the new one
    s.target = "Venus"
    s.save()
    assert config.SETTINGS_FILE.exists() and "Mars" in old.read_text()  # (the old file is left alone)
    assert Settings.load().target == "Venus"  # from now on the new one


def _folders(tmp_path, frozen=True, **env):
    """The folders a new process works out: {name: path}. frozen: as the downloaded program."""
    prog = tmp_path / "Søren" / "planetary-imager-0.1.0" / "planetary-imager.exe"
    code = ("import sys, json\n"
            + (f"sys.frozen = True; sys.executable = {str(prog)!r}\n" if frozen else "")
            + "from planetary_imager import config as c\n"
              "from planetary_imager.lunar import maps\nfrom planetary_imager.bodies import sun_data\n"
              "print(json.dumps({'program': str(c.app_dir()), 'settings': str(c.SETTINGS_FILE), 'out': "
              "c.Settings().out_dir, 'out_full': str(c.resolve_out_dir('')), 'part': str(c.resolve_out_dir('x')), "
              "'moon': str(maps.data_dir()), 'sun': str(sun_data.data_dir())}))")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8", **env})
    assert r.returncode == 0, r.stderr
    return {k: v if k == "out" else Path(v) for k, v in json.loads(r.stdout.splitlines()[-1]).items()}


def test_the_downloaded_program_writes_nothing_next_to_itself(tmp_path):
    """A new version is unpacked to a folder of its own and the old one deleted: settings, downloads and above all
    recordings must not be in there."""
    home = tmp_path / "home"
    d = _folders(tmp_path, LOCALAPPDATA=str(home / "Local"), XDG_DATA_HOME=str(home / "share"), OneDrive="",
                 OneDriveCommercial="", OneDriveConsumer="")
    mine = home / "Local" / "Planetary Imager" if sys.platform == "win32" else home / "share" / "planetary-imager"
    assert d["settings"] == mine / "config" / "settings.json"
    assert d["moon"] == mine / "data" / "lunar" and d["sun"] == mine / "data" / "sun"
    assert d["out_full"].is_absolute() and d["out_full"].name == "Planetary Imager" and d["out"] == str(d["out_full"])
    assert d["part"] == d["out_full"].parent / "x"
    assert not any(p.is_relative_to(d["program"]) for k, p in d.items() if k not in ("program", "out"))


def test_recordings_stay_out_of_onedrive(tmp_path):
    videos = _folders(tmp_path)["out_full"].parent
    d = _folders(tmp_path, OneDrive=str(videos))
    assert d["out_full"] == Path.home() / "Planetary Imager"


def test_another_folder_can_be_chosen(tmp_path):
    for frozen in (True, False):
        d = _folders(tmp_path, frozen, PLANETARY_IMAGER_DIR=str(tmp_path / "stick"))
        assert d["settings"] == tmp_path / "stick" / "config" / "settings.json"


@pytest.mark.parametrize("saved, auto, frames", [
    ({"max_frames": 3000, "max_seconds": 0.0}, True, 0),  # the old default, never touched
    ({"max_frames": 5000, "max_seconds": 0.0}, False, 5000), ({"max_frames": 3000, "max_seconds": 90.0}, False, 3000),
    ({"max_frames": 3000, "max_seconds": 0.0, "seconds_auto": False}, False, 3000), ({}, True, 0)])
def test_a_length_that_was_chosen_stays(tmp_path, saved, auto, frames):
    """The default length of a capture comes from the rotation limit now."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    s = Settings.load(path)
    assert (s.seconds_auto, s.max_frames, s.max_seconds) == (auto, frames, saved.get("max_seconds", 0.0))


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
    assert s.camera_settings[s.camera_choice]["gain"] == 321 and s.exposure_ms == pytest.approx(7.5)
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


def test_what_is_wrong_with_an_output_folder(tmp_path, monkeypatch):
    import planetary_imager.config as config

    assert config.out_dir_problem(tmp_path) == "" and config.out_dir_problem(tmp_path / "to" / "be" / "made") == ""
    (tmp_path / "file").write_text("x")
    assert "is a file" in config.out_dir_problem(tmp_path / "file" / "sub")
    monkeypatch.setattr(config, "_temp_dir", lambda: tmp_path)
    assert "temporary files" in config.out_dir_problem(tmp_path / "sub")
    monkeypatch.setattr(config, "_temp_dir", lambda: tmp_path / "none")

    def refuse(**k):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(config.tempfile, "TemporaryFile", refuse)
    assert config.out_dir_problem(tmp_path) == "it may not be written to (Access is denied)"
    monkeypatch.undo()
    if os.name == "nt":
        gone = next(f"{c}:\\" for c in "QRSTUVWXYZ" if not os.path.exists(f"{c}:\\"))
        assert "Is the drive connected?" in config.out_dir_problem(config.Path(gone) / "Moon")
