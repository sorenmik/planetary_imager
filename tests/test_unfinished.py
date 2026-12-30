"""Recordings that were broken off are found and finished (capture/unfinished.py)."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import numpy as np
import pytest

from planetary_imager.capture import unfinished
from planetary_imager.capture.recording import Recording, RecordSpec
from planetary_imager.hardware.camera import Frame, Roi
from planetary_imager.imaging.ser import SerReader

T0 = 1766520000.0  # 2025-12-23 20:00 UTC


class Camera:
    info = SimpleNamespace(name="Test camera", pixel_um=2.9)

    def dropped_frames(self) -> int:
        return 0

    def controls(self) -> dict:
        return {}

    def get_control(self, name: str) -> int:
        return {"offset": 8}[name]


def broken_off(folder, frames: int = 20, logged: int | None = None, monkeypatch=None, tag: str = "", extra: bytes = b""):
    """A recording as it is left when the program dies. logged: so many lines are in the frame log, and a piece of the next."""
    monkeypatch.setattr("planetary_imager.capture.frame_log.SAVE_EVERY_S", 0.0)
    rec = Recording(RecordSpec(str(folder), "Jupiter", tag=tag, filter="R", body="jupiter", telescope="C8"), Camera(), 1)
    for i in range(frames):
        f = Frame(np.full((40, 60), i, np.uint8), Roi(8, 4, 60, 40, 1), "RGGB", T0 + 0.5 * i, i, 5000, 200)
        rec._write_frame(f, False)
    rec._file._ser._f.close()
    rec._file._log._f.close()
    ser = rec._file.path
    log = ser.with_name(ser.name.replace(".ser", ".csv"))
    if logged is not None:
        lines = log.read_bytes().splitlines(keepends=True)
        log.write_bytes(b"".join(lines[:1 + logged]) + lines[1 + logged][:9])
    if extra:
        with open(ser, "ab") as f:
            f.write(extra)
    for p in ser.parent.iterdir():
        os.utime(p, (T0 + 60, T0 + 60))
    return ser


def txt(path) -> dict:
    return dict(line.split("=", 1) for line in path.with_suffix(".txt").read_text(encoding="utf-8").splitlines())


def test_it_becomes_a_recording_like_any_other(tmp_path, monkeypatch):
    ser = broken_off(tmp_path, logged=16, monkeypatch=monkeypatch, extra=b"half a frame")
    found, more = unfinished.find(tmp_path)
    assert [(u.path, u.target, u.start, u.frames) for u in found] == [(ser, "Jupiter", T0, 20)] and not more
    done = unfinished.finish(ser)
    assert done == ser.parent / "2025-12-23-2000_0-Jupiter-R.ser"
    assert sorted(p.suffix for p in ser.parent.iterdir()) == [".csv", ".ser", ".txt"]
    with SerReader(done) as s:
        assert len(s) == 20 and s.color == "RGGB" and s.instrument == "Test camera"
        assert np.allclose(s.timestamps, T0 + 0.5 * np.arange(20), atol=0.001)  # (the last four in the usual step)
        assert [int(s.frame(i)[0, 0]) for i in (0, 19)] == [0, 19]
    assert os.path.getsize(done) == 178 + 20 * (2400 + 8)
    rows = done.with_suffix(".csv").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 17 and rows[-1].startswith("16,")
    t = txt(done)
    assert (t["Frames"], t["Duration_s"], t["FPS"], t["Mid_UTC"]) == ("20", "9.50", "2.00", "2025-12-23T20:00:04.750+00:00")
    assert t["Exposure_ms"] == "5.0" and t["Object"] == "jupiter" and t["offset"] == "8" and t["BrokenOff"] == "True"
    assert t["FrameLog"] == done.with_suffix(".csv").name and not {"Unfinished", "Tag"} & set(t)
    assert unfinished.find(tmp_path) == ([], False)


def test_without_its_other_files(tmp_path, monkeypatch):
    """As older versions left them: only the frames, and when the first one was."""
    ser = broken_off(tmp_path, monkeypatch=monkeypatch, tag="")
    for p in ser.parent.iterdir():
        if p != ser:
            p.unlink()
    done = unfinished.finish(ser)
    assert done.name == "2025-12-23-2000_5-Jupiter.ser"  # (until the file was last written to)
    with SerReader(done) as s:
        assert len(s) == 20 and not s.timestamps
    t = txt(done)
    assert (t["Camera"], t["Target"], t["Telescope"], t["Frames"]) == ("Test camera", "Jupiter", "C8", "20")
    assert not {"FPS", "Mid_UTC", "FrameLog"} & set(t)


def test_when_finishing_is_broken_off_too(tmp_path, monkeypatch):
    ser = broken_off(tmp_path, monkeypatch=monkeypatch)

    def held(*_a):
        raise PermissionError(13, "another program holds it")
    monkeypatch.setattr(type(ser), "rename", held)
    with pytest.raises(OSError):
        unfinished.finish(ser)
    monkeypatch.undo()
    os.utime(ser, (T0 + 60, T0 + 60))
    assert unfinished.find(tmp_path)[0][0].frames == 20
    done = unfinished.finish(ser)
    with SerReader(done) as s:
        assert len(s) == 20 and np.allclose(s.timestamps, T0 + 0.5 * np.arange(20), atol=0.001)
    assert sorted(p.name for p in ser.parent.iterdir()) == [f"2025-12-23-2000_0-Jupiter-R.{e}" for e in ("csv", "ser", "txt")]
    assert txt(done)["Exposure_ms"] == "5.0" and txt(done)["FrameLog"]


def test_what_is_left_alone(tmp_path, monkeypatch):
    ser = broken_off(tmp_path, monkeypatch=monkeypatch)
    os.utime(ser, (time.time(),) * 2)  # another copy of the program records it
    assert unfinished.find(tmp_path) == ([], True)
    (ser.parent / ".recording-1.ser.part").write_bytes(b"")
    (ser.parent / ".recording-2.ser.part").write_bytes(b"x" * 400)
    for name in (".recording-1.ser.part", ".recording-2.ser.part"):
        os.utime(ser.parent / name, (T0, T0))
    assert unfinished.find(tmp_path) == ([], True) and unfinished.find(tmp_path / "none") == ([], False)


def test_the_window_offers_it(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    ser = broken_off(tmp_path / "out", monkeypatch=monkeypatch)
    w = MainWindow(Settings(out_dir=str(tmp_path / "out")))

    def until(cond, sec=20.0):
        t = time.monotonic()
        while time.monotonic() - t < sec and not cond():
            app.processEvents()
            time.sleep(0.005)
        return cond()

    try:
        w.show()
        bar = w.unfinished_bar
        assert until(bar.isVisible) and "Jupiter, 2025-12-23 20:00 UTC, 20 frames" in bar.text.text()  # (by itself)
        monkeypatch.setattr(w, "busy", lambda: True)
        w._slow_tick()
        assert not bar.isVisible()  # (not while something records)
        monkeypatch.setattr(w, "busy", lambda: False)
        w._slow_tick()
        assert bar.isVisible()
        bar.finish_b.click()
        assert not bar.isVisible() and until(lambda: "Finished the recording that was broken off" in w.logbox.toPlainText())
        assert not ser.exists() and len(list(ser.parent.glob("2025-12-23-2000_0-Jupiter-R.*"))) == 3
    finally:
        w.close()
