import time

import numpy as np

from planetary_imager.capture.engine import CaptureEngine, RecordSpec
from planetary_imager.capture.sequencer import SequenceSpec, Sequencer
from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings
from planetary_imager.imaging.ser import SerReader


def test_record_frames(cam, tmp_path):
    eng = CaptureEngine(cam)
    eng.start()
    eng.start_recording(RecordSpec(out_dir=str(tmp_path), target="Jupiter", max_frames=20))
    t0 = time.time()
    while eng.recording and time.time() - t0 < 20:
        time.sleep(0.05)
    res = eng.last_result
    eng.stop()
    assert res.frames == 20 and res.path.exists()
    assert res.path.with_suffix(".txt").exists()
    assert res.path.name.endswith("-Jupiter.ser")
    with SerReader(res.path) as r:
        assert len(r) == 20 and r.color == "RGGB" and (r.width, r.height) == (640, 480)
        assert len(r.timestamps) == 20


def test_record_debayered_seconds(cam, tmp_path):
    eng = CaptureEngine(cam)
    eng.start()
    eng.start_recording(RecordSpec(out_dir=str(tmp_path), max_frames=None, max_seconds=0.5, debayer=True))
    time.sleep(1.5)
    assert not eng.recording
    res = eng.last_result
    eng.stop()
    with SerReader(res.path) as r:
        assert r.color == "BGR" and r.frame(0).shape == (480, 640, 3)
        assert r.timestamps[-1] - r.timestamps[0] >= 0.45


def test_stabilizer_crop_keeps_planet_centered(cam, tmp_path):
    cam.sky.manual_offset = np.array([6.0, 4.0])  # push planet off-centre
    st = Stabilizer(StabilizerSettings(crop_enabled=True, margin=64, roi_keeper=True, min_move_interval_s=0))
    eng = CaptureEngine(cam, st)
    eng.start()
    time.sleep(1.0)
    f = eng.latest()
    eng.stop()
    assert f.data.shape == (480 - 128, 640 - 128)
    ox, oy = f.meta["object"]
    assert abs(ox - (f.roi.x + f.roi.w / 2)) < 12 and abs(oy - (f.roi.y + f.roi.h / 2)) < 12
    assert st.roi_moves >= 1


def test_sequencer_repeats(cam, tmp_path):
    eng = CaptureEngine(cam)
    eng.start()
    seq = Sequencer(eng)
    seq.start(SequenceSpec(RecordSpec(out_dir=str(tmp_path), max_frames=5), repeat_count=2, interval_s=1.0))
    t0 = time.time()
    while seq.active and time.time() - t0 < 15:
        time.sleep(0.05)
    eng.stop()
    assert len(seq.results) == 2
    files = sorted(tmp_path.rglob("*.ser"))
    assert len(files) == 2
    with SerReader(files[0]) as a, SerReader(files[1]) as b:
        assert b.timestamps[0] - a.timestamps[0] >= 0.95
