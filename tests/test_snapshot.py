"""A snapshot: the camera's own pixels in a PNG file, whatever the screen shows, also while recording."""
import os
import time

import cv2
import numpy as np
import pytest

from planetary_imager.capture.recording import RecordSpec
from planetary_imager.capture.snapshot import save_snapshot
from planetary_imager.hardware.camera import Frame, Roi
from planetary_imager.imaging.debayer import debayer

T0 = 1766520000.0  # 2025-12-23 20:00:00 UTC
RNG = np.random.default_rng(1)


def frame(dtype=np.uint8, bayer=None, shape=(48, 64), t=T0):
    top = np.iinfo(dtype).max
    return Frame(RNG.integers(0, top, shape, dtype, endpoint=True), Roi(0, 0, shape[1], shape[0], 1), bayer, t, 1,
                 bit_depth=8 * np.dtype(dtype).itemsize)


def read(path):
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("bayer, shape", [(None, (48, 64)), ("RGGB", (48, 64)), ("GBRG", (48, 64)), (None, (48, 64, 3))])
def test_the_file_has_the_cameras_own_pixels(tmp_path, dtype, bayer, shape):
    f = frame(dtype, bayer, shape)
    before = f.data.copy()
    img = read(save_snapshot(f, RecordSpec(out_dir=str(tmp_path))))
    assert img.dtype == dtype and np.array_equal(img, debayer(f.data, bayer) if bayer else f.data)
    assert np.array_equal(f.data, before)  # (it may be in a recording's queue too)


def test_red_is_red(tmp_path):
    f = frame(np.uint8, "RGGB")
    f.data[:] = 0
    f.data[0::2, 0::2] = 200  # the red pixels
    b, g, r = read(save_snapshot(f, RecordSpec(out_dir=str(tmp_path))))[10:-10, 10:-10].reshape(-1, 3).max(axis=0)
    assert (b, g, r) == (0, 0, 200)


def test_its_name_and_folder(tmp_path):
    spec = RecordSpec(out_dir=str(tmp_path / "Billeder æøå"), target="Jupiter", tag="snapshot")
    day = tmp_path / "Billeder æøå" / "Jupiter" / "2025-12-23"
    assert save_snapshot(frame(t=T0 + 31), spec) == day / "2025-12-23-2000_5-Jupiter-snapshot.png"
    assert save_snapshot(frame(t=T0 + 32), spec) == day / "2025-12-23-2000_5-Jupiter-snapshot_1.png"  # (the same six seconds)
    spec.time_correction_s = -60.0
    assert save_snapshot(frame(t=T0 + 31), spec).name == "2025-12-23-1959_5-Jupiter-snapshot.png"
    assert len(list(day.iterdir())) == 3


def test_a_full_disk_leaves_no_half_picture(tmp_path, monkeypatch):
    from pathlib import Path

    def full(self, data):
        with open(self, "wb") as h:
            h.write(bytes(data)[:100])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", full)
    with pytest.raises(OSError, match="No space"):
        save_snapshot(frame(), RecordSpec(out_dir=str(tmp_path)))
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


# ------------------------------------------------------------------ in the window
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, seconds, until=lambda: False):
    end = time.time() + seconds
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


@pytest.fixture
def window(app, tmp_path):
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    w = MainWindow(Settings(out_dir=str(tmp_path / "out"), lookback_s=0.0))
    w.show()
    w.cam_combo.setCurrentText("Simulator ASI178MC")
    yield w
    w.close()
    pump(app, 0.1)


def connect(app, w):
    w.cam_btn.setChecked(True)
    assert pump(app, 60, lambda: w.ctx.engine.frames > 0 and not w.capture._ae_once)
    assert pump(app, 5, w.snapshot_b.isVisible)


def test_the_key_saves_what_the_camera_took_not_what_the_screen_shows(app, window, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    w = window
    said = lambda what: lambda: what in w.logbox.toPlainText()  # noqa: E731
    w.activateWindow()
    assert QTest.qWaitForWindowActive(w)
    w.view.setFocus()
    assert not w.snapshot_b.isVisible()
    QTest.keyClick(w.view, Qt.Key.Key_S)
    assert w.view.said == "Snapshot: no picture from a camera yet"
    connect(app, w)
    w.capture.target.setText("Jupiter")
    w.capture.stretch.setChecked(True)
    w.capture.gamma.setValue(200)
    w.night_b.setChecked(True)
    w.dimmer.red.setChecked(True)
    w.preview_btn.setChecked(False)  # (the last picture stays: that one is saved)
    f = w.ctx.engine.latest()
    QTest.keyClick(w.view, Qt.Key.Key_S)
    assert pump(app, 20, said("Snapshot saved: ")) and w.view.said == "Snapshot saved"
    path, = (tmp_path / "out").rglob("*.png")
    assert str(path) in w.logbox.toPlainText() and path.parent.parent.name == "Jupiter"
    assert np.array_equal(read(path), debayer(f.data, f.bayer))
    # a folder that is none
    (tmp_path / "file").write_text("not a folder")
    w.capture.out_dir.setText(str(tmp_path / "file" / "sub"))
    w.snapshot_b.click()
    assert pump(app, 20, said("⚠ The snapshot could not be saved")) and "could not be saved" in w.view.said


def test_a_snapshot_does_not_disturb_a_recording(app, window, tmp_path):
    w = window
    connect(app, w)
    w.sequence.frames.setValue(60)
    w.rec_btn.click()
    assert pump(app, 20, lambda: w.ctx.engine.recording and w.ctx.engine.record_status().get("frames", 0) > 3)
    for _ in range(3):
        w.snapshot_b.click()
    assert w.ctx.engine.recording
    assert pump(app, 60, lambda: "(60 frames" in w.logbox.toPlainText())
    assert pump(app, 20, lambda: w.logbox.toPlainText().count("Snapshot saved: ") == 3)
    out = tmp_path / "out"
    assert len(list(out.rglob("*.png"))) == 3 and len(list(out.rglob("*.ser"))) == 1
    assert w.ctx.sequencer.results[-1].error is None


def test_closing_waits_for_the_file(app, window, tmp_path, monkeypatch):
    from planetary_imager.gui import main_window

    def slow(f, spec):
        time.sleep(0.5)
        return save_snapshot(f, spec)

    monkeypatch.setattr(main_window, "save_snapshot", slow)
    connect(app, window)
    window.snapshot_b.click()
    window.close()
    path, = (tmp_path / "out").rglob("*.png")
    assert read(path) is not None
