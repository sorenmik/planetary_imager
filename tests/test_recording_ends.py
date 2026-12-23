"""A recording always ends: with a file that can be read when anything was saved, and with the reason."""
import errno
import gc
import time
from pathlib import Path

import numpy as np
import pytest

from planetary_imager.capture import engine as engine_module, recording
from planetary_imager.capture.engine import CaptureEngine, RecordSpec
from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings
from planetary_imager.hardware.camera import Frame, Roi
from planetary_imager.imaging.ser import HEADER_SIZE, SerReader, SerWriter


@pytest.fixture
def eng(cam):
    e = CaptureEngine(cam)
    e.start()
    e.add_tap().frames(2)
    yield e
    e.stop()


def _spec(tmp_path, **kw):
    return RecordSpec(**{"out_dir": str(tmp_path), "max_frames": None, "max_seconds": None, **kw})


class SmallDisk:
    """A file on a disk with room for `room` bytes."""

    def __init__(self, f, room):
        self.f, self.room = f, room

    def write(self, data):
        left = self.room - self.f.tell()
        if left <= 0:
            raise OSError(errno.ENOSPC, "No space left on device")
        return self.f.write(memoryview(data)[:left])

    def __getattr__(self, name):
        return getattr(self.f, name)


def _full_after(monkeypatch, frames):
    """The disk is full in the middle of the frame after so many."""
    init = SerWriter.__init__

    def on_small_disk(self, *a, **kw):
        init(self, *a, **kw)
        self._f = SmallDisk(self._f, HEADER_SIZE + int((frames + 0.5) * self._frame_bytes))

    monkeypatch.setattr(SerWriter, "__init__", on_small_disk)


def _wait(eng, seconds=15):
    t0 = time.time()
    while eng.recording and time.time() - t0 < seconds:
        time.sleep(0.02)
    assert not eng.recording
    return eng.last_result


def test_full_disk_ends_the_recording(eng, tmp_path, monkeypatch):
    _full_after(monkeypatch, 5)
    eng.start_recording(_spec(tmp_path))
    r = _wait(eng)
    assert r.frames == 5 and "No space" in r.error and r.path.suffix == ".ser"
    with SerReader(r.path) as s:
        assert len(s) == 5
    time.sleep(0.3)
    assert eng.running and eng.stop_recording() is None  # the preview goes on; Stop has nothing to wait for
    monkeypatch.undo()
    eng.start_recording(_spec(tmp_path, max_frames=5))  # and the next recording works
    r = _wait(eng)
    assert r.error is None and r.frames == 5


def test_disk_full_from_the_start_leaves_no_files(eng, tmp_path, monkeypatch):
    _full_after(monkeypatch, 0)
    eng.start_recording(_spec(tmp_path))
    r = _wait(eng)
    assert r.path is None and r.frames == 0 and "No space" in r.error
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.parametrize("held, segment_s", [(2, None), (99, None), (99, 0.3)])
def test_new_file_held_by_another_program(eng, tmp_path, monkeypatch, held, segment_s):
    """A virus scanner or a sync program has the new file open: try again, then keep it under its first name."""
    monkeypatch.setattr(recording, "RENAME_WAITS_S", (0.02, 0.02, 0.02))
    rename, tries = Path.rename, []

    def busy(self, target):
        if self.name.startswith(".recording-") and ".ser" in self.name:
            tries.append(self)
            if len(tries) <= held:
                raise PermissionError(errno.EACCES, "used by another process", str(self))
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", busy)
    eng.start_recording(_spec(tmp_path, segment_s=segment_s, max_frames=None if segment_s else 10))
    if segment_s:
        time.sleep(1.0)
        r = eng.stop_recording()
        assert len(r.segments) >= 2
    else:
        r = _wait(eng)
    if held == 2:
        assert r.error is None and r.path.suffix == ".ser"
    else:
        assert "renamed" in r.error and r.path.name.startswith(".recording-")
    for p in r.segments:
        with SerReader(p) as s:
            assert len(s) > 0


def test_file_left_behind_from_the_same_second(eng, tmp_path, monkeypatch):
    """Its name is taken: the frame log must not be written into the new video file."""
    monkeypatch.setattr(recording, "unique", lambda p: p.with_name(p.stem + "_1" + p.suffix))
    eng.start_recording(_spec(tmp_path, max_frames=5, frame_log=True))
    r = _wait(eng)
    assert r.error is None and r.frames == 5
    with SerReader(r.path) as s:
        assert len(s) == 5 and len(s.timestamps) == 5
    assert r.path.with_suffix(".csv").read_text().count("\n") >= 5


def test_refused_roi_move_does_not_end_the_recording(cam, tmp_path):
    """Seen with real cameras: a move refused once must not lose the capture."""
    st = Stabilizer(StabilizerSettings(crop_enabled=True, output=(320, 320), roi_keeper=False,
                                       min_move_interval_s=0.0))
    cam.set_roi(Roi(1200, 700, 640, 480, 1))
    refused = []

    def refuse(x, y):
        refused.append((x, y))
        raise RuntimeError("busy")

    cam.move_roi = refuse
    eng = CaptureEngine(cam, st)
    eng.start()
    try:
        eng.add_tap().frames(2)
        eng.start_recording(_spec(tmp_path))
        time.sleep(0.2)
        st.s.roi_keeper, st.s.keep_fraction = True, 0.0  # (from now on every frame asks for a move)
        t0 = time.time()
        while len(refused) < 5 and time.time() - t0 < 10:
            time.sleep(0.02)
        time.sleep(0.2)
        assert eng.recording
        r = eng.stop_recording()
    finally:
        eng.stop()
    assert len(refused) >= 5 and r.error is None and r.frames > 5
    with SerReader(r.path) as s:
        assert (s.width, s.height) == (320, 320)


def test_waiting_frames_do_not_keep_the_whole_sensor_frame():
    """The look-back and the write queue hold crops: a view would keep the frame they were cut from in memory."""
    import weakref

    class Pixels(np.ndarray):
        pass

    full = np.zeros((2080, 3096), np.uint8).view(Pixels)
    full[700:900, 1300:1500] = 200
    seen = weakref.ref(full)
    st = Stabilizer(StabilizerSettings(crop_enabled=True, output=(640, 480), roi_keeper=False))
    raw = Frame(full, Roi(0, 0, 3096, 2080), None, 0.0, 1)
    out = st.process(raw, None)
    from planetary_imager.imaging.tracking import frame_small_luma

    frame_small_luma(raw)  # (kept in the meta both share)
    kept = engine_module._light(out)
    assert "small_luma" in out.meta and "small_luma" not in kept.meta
    assert {k: v for k, v in out.meta.items() if k != "small_luma"} == kept.meta
    del full, raw, out
    gc.collect()
    assert seen() is None and kept.data.shape == (480, 640)
