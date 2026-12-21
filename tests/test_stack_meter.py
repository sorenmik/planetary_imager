"""The per-frame log next to each SER file, and the stack meter."""
import csv
import math
import time

import cv2
import numpy as np

from planetary_imager.capture.frame_log import HEADER, FrameLog, frame_values
from planetary_imager.hardware.camera import Roi
from planetary_imager.imaging import detail
from planetary_imager.imaging.stack_meter import KEEP, TARGET, StackMeter


def test_frame_values_follow_sharpness_and_position():
    rng = np.random.default_rng(2)
    img = np.zeros((240, 320), np.float32)
    cv2.circle(img, (200, 100), 40, 120, -1)
    img += cv2.GaussianBlur(rng.normal(0, 30, img.shape).astype(np.float32), (0, 0), 1.0) * (img > 0)
    sharp = np.clip(img, 0, 255).astype(np.uint8)
    soft = cv2.GaussianBlur(sharp, (0, 0), 2.5)
    meta = {"object": (10 + 200.0, 20 + 100.0), "disk_r": 40.0}
    roi = Roi(10, 20, 320, 240)
    s1, x, y, lv = frame_values(sharp, meta, roi)
    s2, *_ = frame_values(soft, meta, roi)
    assert s1 > 2 * s2 and (x, y) == (200.0, 100.0) and 50 < lv < 130
    s3, x3, y3, _ = frame_values(cv2.cvtColor(sharp, cv2.COLOR_GRAY2BGR), {}, roi)  # debayered, no disk
    assert x3 is None and y3 is None and s3 > 0


def test_frame_log_rows(tmp_path):
    log = FrameLog(tmp_path / ".x.csv.part")
    t0 = 1797000000.0
    log.add(t0, (1.5, 10.0, 20.0, 99.0))
    log.add(t0 + 0.004, None)  # (the writer fell behind: time only)
    p = log.close(tmp_path / "a.csv")
    rows = list(csv.reader(p.open(encoding="utf-8")))
    assert tuple(rows[0]) == HEADER and len(rows) == 3
    assert rows[1][0] == "1" and rows[1][1].endswith("+00:00") and rows[1][3] == "1.5"
    assert rows[2][:3] == ["2", rows[2][1], "0.0040"] and rows[2][3:] == ["", "", "", ""]
    assert not (tmp_path / ".x.csv.part").exists()


def test_recording_writes_the_frame_log(cam, tmp_path):
    from planetary_imager.capture.engine import CaptureEngine, RecordSpec
    from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings

    eng = CaptureEngine(cam, Stabilizer(StabilizerSettings()))
    eng.start()
    eng.add_tap().frames(10)
    try:
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), max_frames=30, segment_s=None))
        t = time.time()
        while eng.recording and time.time() - t < 20:
            time.sleep(0.05)
        res = eng.last_result
    finally:
        eng.stop()
    rows = list(csv.DictReader(res.path.with_suffix(".csv").open(encoding="utf-8")))
    assert len(rows) == res.frames == 30
    assert all(r["sharpness"] for r in rows) and all(r["x"] for r in rows)  # the planet was found in each
    assert not list(tmp_path.rglob("*.part"))
    txt = res.path.with_suffix(".txt").read_text(encoding="utf-8")
    assert "FrameLog=" in txt


def test_stack_meter():
    m = StackMeter()
    assert m.estimate() is None
    rng = np.random.default_rng(1)
    for i in range(100):
        m.add(i * 0.1, detail.Detail(signal=2.0 + rng.normal(0, 0.1), noise=100.0, rank=float(i), level=50))
    e = m.estimate()
    assert abs(e.per_frame - 0.02) < 0.002 and e.samples == 100
    assert abs(e.snr(4000) - math.sqrt(4000 * KEEP * 0.02)) < 1.0
    assert abs(e.frames_for(TARGET) - TARGET ** 2 / (KEEP * 0.02)) / (TARGET ** 2 / (KEEP * 0.02)) < 0.15
    # the preview keeps only the last 20 s; a recording keeps everything since its start
    assert len(m._d) <= 201 and m._d[0][0] >= 9.9 - 20
    m.add(100.0, detail.Detail(1.0, 100.0, 0.0, 50))
    assert len(m._d) == 1
    m.reset(recording=True)
    for i in range(300):
        m.add(i * 0.1, detail.Detail(1.0, 100.0, 0.0, 50))
    assert len(m._d) == 300


def test_meter_text():
    from planetary_imager.imaging.stack_meter import StackEstimate, meter_text

    assert meter_text(None, 100)[1] == "none"
    assert meter_text(StackEstimate(0.0, 50), 100)[1] == "nodetail"
    e = StackEstimate(0.01, 50)  # 10² / (0.25 × 0.01) = 40 000 frames for S/N 10
    txt, state = meter_text(e, 100, limit_s=120)
    assert state == "short" and "40000 frames" in txt and "rotation limit" in txt  # 400 s > 120 s
    assert "rotation limit" not in meter_text(e, 100, limit_s=600)[0]
    txt, state = meter_text(e, 100, recorded=10000)
    assert state == "short" and "S/N 5.0" in txt and "30000 frames more" in txt
    assert meter_text(e, 100, recorded=50000)[1] == "enough"
