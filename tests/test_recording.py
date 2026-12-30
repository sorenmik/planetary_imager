"""The pieces of a recording (capture.recording) by themselves: which frames it takes, and what one file leaves behind.
No camera, engine or waiting is needed; test_engine.py and test_recording_ends.py test the whole."""
import csv
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from planetary_imager.capture import recording
from planetary_imager.capture.recording import Recording, RecordingFile, RecordSpec
from planetary_imager.hardware.camera import Frame, Roi
from planetary_imager.imaging.ser import SerReader

T0 = 1766520000.0  # 2025-12-23 20:00:00 UTC
BIG = 10**9  # bytes of a frame: the queue then holds 8


class Camera:
    """What a recording asks of a camera."""
    lost = 0

    def __init__(self, bayer="RGGB"):
        self.info = SimpleNamespace(name="Test camera", bayer=bayer, pixel_um=2.9)

    def dropped_frames(self):
        return self.lost

    def controls(self):
        return {"offset": None, "wb_r": None, "temperature": None}

    def get_control(self, name):
        return {"offset": 8, "wb_r": 52, "temperature": -53}[name]


def frame(t, bayer="RGGB", dtype=np.uint8, roi=Roi(8, 4, 60, 40, 1)):
    return Frame(np.full((40, 60), 90, dtype), roi, bayer, T0 + t, 0, 5000, 120)


def _spec(tmp_path, **kw):
    return RecordSpec(**{"out_dir": str(tmp_path), "max_frames": None, **kw})


def _txt(path):
    return dict(line.split("=", 1) for line in path.with_suffix(".txt").read_text(encoding="utf-8").splitlines())


def _recording(spec, camera=None, times=(), frame_bytes=1):
    rec = Recording(spec, camera or Camera(), frame_bytes)
    rec.begin()
    for t in times:
        rec.take(frame(t))
    return rec


# ------------------------------------------------------------------ which frames it takes
def _queued(rec):
    """(seconds, starts a new file) of the frames in the queue, and None for the end."""
    items = [rec.q.get_nowait() for _ in range(rec.q.qsize())]
    return [None if i is None else (round(i[0].timestamp - T0, 3), i[1]) for i in items]


def test_takes_frames_between_begin_and_its_limit(tmp_path):
    rec = Recording(_spec(tmp_path, max_frames=2), Camera(), 1)
    rec.take(frame(0))  # (not begun)
    rec.begin()
    for t in (1, 2, 3):
        rec.take(frame(t))
    assert _queued(rec) == [(1, False), (2, False), None] and rec.stopping
    rec = _recording(_spec(tmp_path, max_seconds=1.0), times=(0, 0.6, 1.0, 1.4))
    assert _queued(rec) == [(0, False), (0.6, False), (1.0, False), None]


def test_ends_once_and_keeps_the_first_reason(tmp_path):
    rec = _recording(_spec(tmp_path), times=(0,))
    rec.end("the camera is gone")
    rec.end()
    rec.end("something else")
    assert _queued(rec) == [(0, False), None] and rec.why == "the camera is gone"


def test_a_cut_is_marked_on_the_next_frame_that_gets_in(tmp_path):
    rec = _recording(_spec(tmp_path, segment_s=1.0), times=(0, 0.5, 1.1, 1.9, 2.1))
    assert _queued(rec) == [(0, False), (0.5, False), (1.1, True), (1.9, False), (2.1, True)]
    # the last frame gets no file of its own: 2 s cut every second are two files
    rec = _recording(_spec(tmp_path, segment_s=1.0, max_seconds=2.0), times=(0, 0.5, 1.0, 1.5, 2.0, 2.5))
    assert _queued(rec) == [(0, False), (0.5, False), (1.0, True), (1.5, False), (2.0, False), None]
    rec = _recording(_spec(tmp_path, segment_s=1.0, max_frames=3), times=(0, 0.5, 1.0, 1.5))
    assert _queued(rec) == [(0, False), (0.5, False), (1.0, False), None]
    rec = _recording(_spec(tmp_path, max_frames=9), times=[i / 10 for i in range(10)], frame_bytes=BIG)
    assert rec.dropped == 2 and not rec.stopping  # (the queue was full: it still wants one more)
    rec = _recording(_spec(tmp_path, segment_s=1.0), times=[i / 10 for i in range(11)], frame_bytes=BIG)
    assert rec.dropped == 3 and len(_queued(rec)) == 8  # (the cut at 1.0 was one of them)
    rec.take(frame(1.1))
    assert _queued(rec) == [(1.1, True)]


# ------------------------------------------------------------------ one file
def _file(tmp_path, camera=None, bayer="RGGB", dtype=np.uint8, **kw):
    f = frame(0, bayer, dtype)
    file = RecordingFile(_spec(tmp_path, **kw), camera or Camera(bayer), f, f.data, f.timestamp, f.timestamp)
    for t in (0, 0.5, 2.0):
        f = frame(t, bayer, dtype)
        file.write(f, f.data, f.timestamp)
    return file


def test_a_finished_file(tmp_path):
    file = _file(tmp_path, tag="R", telescope="C8", aperture_mm=203.2, extra={"Seeing": "good"}, time_correction_s=-0.25, segment_s=60)
    assert file.path.name == ".recording-1766520000.ser.part" and file.path.exists()
    file.lost = 3
    r = file.finish(segment=2)
    assert r.path == tmp_path / "Jupiter" / "2025-12-23" / "2025-12-23-2000_0-Jupiter-R.ser"
    assert (r.frames, r.dropped, r.duration_s, r.fps, r.error) == (3, 3, 2.0, 1.0, None)
    assert sorted(p.suffix for p in r.path.parent.iterdir()) == [".csv", ".ser", ".txt"]
    with SerReader(r.path) as s:
        assert len(s) == 3 and s.color == "RGGB" and s.instrument == "Test camera"
        assert [round(t - T0, 3) for t in s.timestamps] == [0, 0.5, 2.0]
    txt = _txt(r.path)
    assert txt["Frames"] == "3" and txt["Dropped"] == "3" and txt["Mid_UTC"] == "2025-12-23T20:00:01.000+00:00"
    assert txt["ROI"] == "8,4,60x40 bin1" and txt["Exposure_ms"] == "5.0" and txt["Sensor"] == "colour"
    assert txt["Segment"] == "2" and txt["SegmentLength_s"] == "60" and txt["TimeCorrection_s"] == "-0.250"
    assert txt["Telescope"] == "C8" and txt["Aperture_mm"] == "203.2"
    assert txt["Seeing"] == "good" and txt["FrameLog"] == r.path.with_suffix(".csv").name
    assert txt["offset"] == "8" and "bandwidth" not in txt  # (this camera has none)
    assert txt["Temperature_C"] == "-5.3" and txt["PixelSize_um"] == "2.9" and txt["Binning"] == "1"
    assert not {"Object", "FocalLength_mm", "ImageScale_arcsec_px"} & set(txt)  # (nobody told)


def test_what_is_left_when_the_program_dies(tmp_path, monkeypatch):
    """The settings are there from the first frame on, and the frames' times but for the last second."""
    monkeypatch.setattr("planetary_imager.capture.frame_log.SAVE_EVERY_S", 0.0)
    asked = []
    spec = _spec(tmp_path, segment_s=60.0, telescope="C8", body="jupiter",
                 setup=lambda *t: asked.append(t) or {"NorthFrom": "calibration", "NorthAtStart_deg": "12.00"})
    rec = Recording(spec, Camera(), 1)
    for t in (0, 0.5, 2.0):
        rec._write_frame(frame(t), False)
    file = rec._file
    txt = _txt(file.path.with_suffix(".txt"))
    assert file.path.with_suffix(".txt").name == ".recording-1766520000.ser.txt"  # (where Planetary Stacker looks for it)
    assert txt["Unfinished"] == "True" and txt["Exposure_ms"] == "5.0" and txt["offset"] == "8" and txt["Object"] == "jupiter"
    assert txt["Start_UTC"] == "2025-12-23T20:00:00.000+00:00" and txt["Segment"] == "1" and txt["NorthFrom"] == "calibration"
    assert not {"Frames", "FPS", "Duration_s", "Mid_UTC", "End_UTC", "Dropped"} & set(txt) and asked == [(T0, T0)]
    rows = (file.path.parent / ".recording-1766520000.csv.part").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 4 and rows[3].startswith("3,2025-12-23T20:00:02.000+00:00,2.0000,")
    last, err = rec._finish_last(file, None)  # it did not die after all: only the finished files stay
    assert err is None and sorted(p.name for p in last.path.parent.iterdir()) == [
        f"2025-12-23-2000_0-Jupiter.{e}" for e in ("csv", "ser", "txt")]
    assert "Unfinished" not in _txt(last.path) and _txt(last.path)["Frames"] == "3"
    rec = Recording(spec, Camera(), 1)
    rec._write_frame(frame(100), False)
    rec._file.abort()
    assert len(list(last.path.parent.iterdir())) == 3


def test_settings_that_cannot_be_written_at_the_start_do_not_stop_it(tmp_path, monkeypatch):
    def full(*_a):
        raise OSError(28, "No space left on device")
    rec = Recording(_spec(tmp_path), Camera(), 1)
    monkeypatch.setattr("planetary_imager.capture.recording.write_sidecar", full)
    rec._write_frame(frame(0), False)
    monkeypatch.undo()
    assert rec._finish_last(rec._file, None)[1] is None


def test_the_image_scale_counts_the_binning(tmp_path):
    spec, f = _spec(tmp_path, focal_mm=6250.0, body="jupiter"), frame(0, roi=Roi(8, 4, 60, 40, 2))
    file = RecordingFile(spec, Camera(), f, f.data, f.timestamp, f.timestamp)
    file.write(f, f.data, f.timestamp)
    txt = _txt(file.finish().path)
    assert txt["Object"] == "jupiter" and txt["FocalLength_mm"] == "6250" and txt["Binning"] == "2"
    assert float(txt["ImageScale_arcsec_px"]) == pytest.approx(2 * 206.265 * 2.9 / 6250, rel=1e-4)


def test_the_frame_log_tells_where_the_image_area_was(tmp_path):
    rec = Recording(_spec(tmp_path), Camera(), 1)
    rec.begin()
    for i, x in enumerate((8, 8, 24)):
        rec.take(frame(i, roi=Roi(x, 4, 60, 40, 1)))
    rec.end()
    res = rec.write()
    with open(res.path.with_suffix(".csv"), encoding="utf-8", newline="") as f:
        assert [(r["frame"], r["roi_x"], r["roi_y"]) for r in csv.DictReader(f)] == [("1", "8", "4"), ("2", "8", "4"), ("3", "24", "4")]
    assert _txt(res.path)["ROIMoves"] == "1"


def test_the_frame_log_tells_when_the_planet_is_cut_off(tmp_path, monkeypatch):
    from planetary_imager.capture.frame_log import cut_text

    rec = Recording(_spec(tmp_path), Camera(), 1)
    rec.begin()
    seen = [{"object": (38, 24), "disk_r": 8, "disk_box": (30, 16, 16, 16), "disk_cut": []},  # whole
            {"object": (12, 10), "disk_r": 8, "disk_box": (8, 4, 12, 14), "disk_cut": ["left", "top"]}, {}, {"object": (1, 1), "disk_box": 5}]
    for i, meta in enumerate(seen):
        f = frame(i, roi=Roi(8, 4, 60, 40, 1))
        f.meta.update(meta)
        rec.take(f)
    rec.end()
    res = rec.write()
    with open(res.path.with_suffix(".csv"), encoding="utf-8", newline="") as f:
        assert [r["cut"] for r in csv.DictReader(f)] == ["no", "left+top", "", ""]  # (the last: damaged, and still recorded)
    assert res.frames == 4 and res.error is None
    # whole on the sensor, but the crop is too small for it
    assert cut_text({"disk_box": (30, 16, 16, 16), "disk_cut": []}, Roi(20, 10, 20, 40, 1)) == "right"
    assert cut_text({"disk_box": (30, 16, 16, 16), "disk_cut": []}, Roi(30, 16, 16, 16, 1)) == "no"


def test_a_mono_file_of_16_bits_without_frame_log(tmp_path):
    r = _file(tmp_path, bayer=None, dtype=np.uint16, frame_log=False).finish()
    txt = _txt(r.path)
    assert (txt["Sensor"], txt["Bayer"], txt["BitDepth"]) == ("mono", "-", "16") and "FrameLog" not in txt
    assert not r.path.with_suffix(".csv").exists()


def test_an_aborted_file_leaves_nothing(tmp_path):
    _file(tmp_path).abort()
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_a_file_whose_frame_log_cannot_be_opened_leaves_nothing(tmp_path, monkeypatch):
    def full(*a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recording, "FrameLog", full)
    with pytest.raises(OSError, match="No space"):
        _file(tmp_path)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


# ------------------------------------------------------------------ the whole
def test_what_was_measured_goes_into_the_txt_of_each_file(tmp_path):
    asked = []

    def measured(start, frames):
        asked.append((start - T0, frames))
        return {"StackSNR": f"{frames}.5"}

    rec = _recording(_spec(tmp_path, segment_s=1.0, measured=measured), times=(0, 0.4, 0.8, 1.2, 1.6))
    rec.end()
    res = rec.write()
    assert [_txt(p)["StackSNR"] for p in res.segments] == ["3.5", "2.5"] and asked == [(0, 3), (0, 2)]

    def fails(start, frames):
        raise RuntimeError("no number")

    rec = _recording(_spec(tmp_path, measured=fails), times=(5, 6))
    rec.end()
    res = rec.write()
    assert res.error is None and res.frames == 2 and "StackSNR" not in _txt(res.path)


def test_each_file_is_asked_about_with_its_own_times(tmp_path):
    """By the computer's clock, as the mount and the window keep them, also when the times written are corrected."""
    asked = []

    def setup(first, last):
        asked.append((round(first - T0, 3), round(last - T0, 3)))
        return {"NorthAtStart_deg": len(asked)}

    rec = _recording(_spec(tmp_path, segment_s=1.0, setup=setup, time_correction_s=-30.0), times=(0, 0.4, 0.8, 1.2, 1.6))
    rec.end()
    res = rec.write()
    # (at the start of each file too: see what_is_left_when_the_program_dies)
    assert asked == [(0, 0), (0, 0.8), (1.2, 1.2), (1.2, 1.6)]
    assert [_txt(p)["NorthAtStart_deg"] for p in res.segments] == ["2", "4"]


def test_a_recording_cut_into_files(tmp_path):
    rec = _recording(_spec(tmp_path, segment_s=1.0), times=[i * 0.3 for i in range(10)])
    rec.end()
    r = rec.write()
    assert r.error is None and r.frames == 10 and [s.frames for s in rec.saved] == [4, 4, 2]
    assert r.segments == [s.path for s in rec.saved] and r.path == r.segments[-1] and r.duration_s == pytest.approx(2.7)


def test_frames_lost_while_a_file_is_closed_are_counted(tmp_path, monkeypatch):
    """A virus scanner can hold the finished file for seconds. What the full queue and the camera lost meanwhile was
    in the total, but in no file's .txt."""
    camera = Camera()
    rec = _recording(_spec(tmp_path, segment_s=1.0), camera, times=(0, 0.5, 1.0), frame_bytes=BIG)
    rename = RecordingFile._rename

    def slow(self):
        if not rec.saved and not rec.stopping:
            for i in range(20):  # (8 of them fit in the queue)
                rec.take(frame(1.01 + i / 100))
            camera.lost = 5
            threading.Thread(target=rec.end).start()  # (it waits for room in the queue)
        return rename(self)

    monkeypatch.setattr(RecordingFile, "_rename", slow)
    r = rec.write()
    assert [s.frames for s in rec.saved] == [2, 9] and r.dropped == 12 + 5
    assert [s.dropped for s in rec.saved] == [0, 17]
    assert [_txt(p)["Dropped"] for p in r.segments] == ["0", "17"]


@pytest.mark.parametrize("step", ["_rename", "_info", "write"])
def test_it_ends_with_a_result_whatever_goes_wrong(tmp_path, monkeypatch, step):
    real = RecordingFile.write

    def broken(self, *a, **kw):
        if step == "write" and self.frames < 2:
            return real(self, *a, **kw)
        raise RuntimeError("broken")

    monkeypatch.setattr(RecordingFile, step, broken)
    rec = _recording(_spec(tmp_path), times=(0, 1, 2, 3))
    rec.end()
    r = rec.write()
    assert r.error == "broken" and r.frames == (2 if step == "write" else 4) and r.path.exists()
    rec.take(frame(4))
    assert rec.q.empty()  # (nobody would take it out again)
