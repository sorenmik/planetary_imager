import time
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np

from planetary_imager.capture.engine import CaptureEngine, RecordSpec
from planetary_imager.capture.sequencer import SeeingTrigger, SequenceSpec, Sequencer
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
    eng.add_tap().frames(3)  # (the simulator's first frames are slow on a slow computer)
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
    eng.add_tap().frames(3)  # (the simulator's first frames are slow on a slow computer)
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
    eng.add_tap().frames(3)  # (the simulator's first frames are slow: a recording starts with the next frame)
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
        # it waited (5 frames take 0.1 s). Not exactly 1 s: on a busy computer the first one begins a little late
        assert b.timestamps[0] - a.timestamps[0] >= 0.5
    txt = [dict(line.split("=", 1) for line in f.with_suffix(".txt").read_text(encoding="utf-8").splitlines()) for f in files]
    assert [t["Sequence"] for t in txt] == ["1/2", "2/2"] and {t["SequenceInterval_s"] for t in txt} == {"1"}
    assert len({t["SequenceStart_UTC"] for t in txt}) == 1 and txt[0]["SequenceStart_UTC"] <= txt[0]["Start_UTC"]


def _moon_drift_run(crop: bool, keeper: bool, margin: int, seconds: float, drift=(1.5, -1.0)):
    """Moon with a steady drift: how far the saved frames move (px) between the first and the last."""
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.imaging.debayer import bin2_luma
    from planetary_imager.imaging.tracking import follow_shift

    sky = SimSky("moon", seed=2)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))  # a fixed moment: the same real Moon every run
    sky.set_moon_lit(0.85, 90.0)
    sky.optics.focus_pos = sky.optics.best_focus
    sky.optics.seeing_fwhm = 0.8
    sky.optics.drift_ra, sky.optics.drift_dec = drift
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 8000)
    cam.set_control("gain", 70)
    # cratered highland on the lit surface of the real Moon at the fixed moment, away from the limb
    cam.set_roi(Roi(250, 1150, 512 + 2 * margin, 384 + 2 * margin, 1))
    st = Stabilizer(StabilizerSettings(crop_enabled=crop, margin=margin, output=(512, 384), roi_keeper=keeper,
                                       min_move_interval_s=0.2, mode="surface"))
    eng = CaptureEngine(cam, st)
    eng.start()
    try:
        t0 = time.time()
        while eng.latest() is None and time.time() - t0 < 30:  # the simulated Moon takes a moment to build
            time.sleep(0.05)
        time.sleep(0.5)
        first = eng.latest()
        time.sleep(seconds)
        last = eng.latest()
    finally:
        eng.stop()
        cam.close()
    a, b = bin2_luma(first.data), bin2_luma(last.data)
    dx, dy, r = follow_shift(a, b)
    assert r > 0.3, r  # (a solid match: else the shift means nothing)
    return 2 * float(np.hypot(dx, dy)), st


def test_surface_stabilizer_holds_the_moon_still():
    # (a margin of 128 px lasts for 14 s of this drift: on a busy computer the 4 s take longer)
    moved_off, _ = _moon_drift_run(crop=False, keeper=False, margin=128, seconds=4)
    moved_on, st = _moon_drift_run(crop=True, keeper=False, margin=128, seconds=4)
    assert moved_off > 15  # the drift is really there
    assert moved_on < 3, (moved_on, st.surface_response)


def test_surface_roi_follow_keeps_the_same_field():
    """The drift is far larger than the crop margin: only moving the ROI keeps the craters in place."""
    moved, st = _moon_drift_run(crop=True, keeper=True, margin=24, seconds=5, drift=(3.0, -2.0))
    assert st.roi_moves >= 1
    assert moved < 4, (moved, st.surface_response)


def test_surface_stabilizer_lets_go_while_paused():
    """While the mount moves the field on purpose the crop stays centred; afterwards the new field is held."""
    from planetary_imager.hardware.camera import Frame, Roi
    from planetary_imager.hardware.sim import scenes

    img = (scenes.moon(0.85, 90.0).image * 255).astype(np.uint8)

    def frame(dx, dy):  # 448x368 read-out; the surface moved by (dx, dy)
        y0, x0 = 1200 - dy, 1400 - dx
        return Frame(img[y0:y0 + 368, x0:x0 + 448].copy(), Roi(100, 100, 448, 368, 1), "RGGB", 0.0, 0, {})

    st = Stabilizer(StabilizerSettings(crop_enabled=True, margin=64, output=(320, 240), roi_keeper=False,
                                       mode="surface"))
    st.process(frame(0, 0), None)  # reference
    assert st.process(frame(20, -10), None).roi.x - 100 == 64 + 20  # held: the crop follows the surface
    st.pause(True)
    assert st.process(frame(40, -20), None).roi.x - 100 == 64  # paused: plain centre crop
    st.pause(False)
    assert st.process(frame(40, -20), None).roi.x - 100 == 64  # the field seen now is the new reference
    assert st.process(frame(50, -20), None).roi.x - 100 == 64 + 10


def test_capture_cut_into_segments_loses_no_frame(cam, tmp_path):
    """A capture cut into files of 0.3 s: several files, each named by its own mid time, no frame lost or
    repeated between them, and the capture's own limit counts the whole capture."""
    from planetary_imager.imaging.ser import SerReader

    eng = CaptureEngine(cam)
    eng.start()
    eng.add_tap().frames(10)  # (the simulator's first frame comes before it has drawn the planet: wait)
    every: list[float] = []  # the times of all the frames there are
    eng._taps.append(SimpleNamespace(push=lambda f: every.append(f.timestamp)))
    try:
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), target="Jupiter", max_frames=None, max_seconds=1.0,
                                       segment_s=0.3))
        t0 = time.time()
        while eng.recording and time.time() - t0 < 20:
            time.sleep(0.05)
        res = eng.last_result
    finally:
        eng.stop()
    assert 3 <= len(res.segments) <= 5 and res.path == res.segments[-1]
    assert len(set(p.name for p in res.segments)) == len(res.segments)
    times = []
    for i, p in enumerate(res.segments, 1):
        with SerReader(p) as r:
            ts = list(r.timestamps)
        assert len(ts) >= 2
        if i < len(res.segments):
            assert ts[-1] - ts[0] < 0.3 + 0.1
        times.extend(ts)
        txt = p.with_suffix(".txt").read_text(encoding="utf-8")
        assert f"Segment={i}\n" in txt and "SegmentLength_s=0.3" in txt
    assert sum(1 for _ in times) == res.frames
    assert (np.diff(times) > 0).all()  # in order, none twice
    came = [t for t in every if times[0] - 1e-5 < t < times[-1] + 1e-5]
    assert len(came) == len(times) and np.allclose(came, times, rtol=0, atol=1e-5)  # and none missing between two files
    assert 0.7 <= times[-1] - times[0] <= 1.3  # (1 s, to within a frame: on a busy computer they come slowly)


def _until(cond, s=40.0):
    t = time.monotonic()
    while not cond() and time.monotonic() - t < s:
        time.sleep(0.01)
    return cond()


def test_each_capture_waits_for_good_seeing(cam, tmp_path):
    """The file begins with the look-back seconds before the start, so with the good moment that set it off."""
    from planetary_imager.imaging.ser import SerReader

    eng = CaptureEngine(cam)
    eng.lookback_s = 0.5
    eng.start()
    seq = Sequencer(eng)
    now = [2.0]
    trigger = SeeingTrigger(lambda: now[0], limit=1.5, hold_s=0.3)
    assert trigger.before_s == 5.3  # (the good seconds, and the 5 s a reading is the mean of)
    rec = RecordSpec(out_dir=str(tmp_path), max_frames=None, max_seconds=1.2, lookback_s=0.0)  # (the trigger takes its own)
    try:
        assert _until(lambda: eng.lookback_status()[0] > 0.45)  # (the simulator's first picture takes most of a second)
        seq.start(SequenceSpec(rec, repeat_count=2, trigger=trigger))
        assert _until(lambda: seq.state == "seeing")
        time.sleep(0.8)
        assert seq.active and seq.state == "seeing" and not eng.recording and not list(tmp_path.rglob("*.ser*"))
        good = time.time()
        now[0] = 1.2
        assert _until(lambda: eng.recording)
        assert time.time() - good >= 0.3
        now[0] = 2.0  # worse again: this capture goes on to its end, the next one waits
        assert _until(lambda: len(seq.results) == 1 and seq.state == "seeing")
        assert seq.index == 2 and seq.results[0].duration_s > 0.9
        time.sleep(0.3)
        assert not eng.recording
        now[0] = 1.0
        assert _until(lambda: not seq.active)
    finally:
        seq.stop()
        eng.stop()
    first, second = seq.results
    with SerReader(first.path) as r:
        assert r.timestamps[0] < good + 0.3 and first.before_s > 0.3
    txt = first.path.with_suffix(".txt").read_text(encoding="utf-8")
    assert "SeeingTrigger_arcsec=1.5\n" in txt and "SeeingTrigger_s=0.3" in txt and "SeeingAtStart_arcsec=1.20" in txt
    assert "SeeingAtStart_arcsec=1.00" in second.path.with_suffix(".txt").read_text(encoding="utf-8")


def test_stop_ends_the_waiting_and_turning_it_off_starts(cam, tmp_path):
    eng = CaptureEngine(cam)
    eng.lookback_s = 0.5
    eng.start()
    seq = Sequencer(eng)
    trigger = SeeingTrigger(lambda: None, limit=1.5, hold_s=1)
    spec = SequenceSpec(RecordSpec(out_dir=str(tmp_path), max_frames=5), trigger=trigger)
    try:
        seq.start(spec)
        assert _until(lambda: seq.state == "seeing")
        seq.stop()
        assert not seq.active and seq.told_to_stop and seq.results == [] and not list(tmp_path.rglob("*.ser*"))
        seq.start(spec)
        assert _until(lambda: seq.state == "seeing")
        trigger.on = False
        assert _until(lambda: not seq.active) and seq.results[0].frames == 5
        assert seq.results[0].before_s == 0  # started by hand: with the look back that is set, here none
    finally:
        seq.stop()
        eng.stop()
    assert "SeeingTrigger" not in seq.results[0].path.with_suffix(".txt").read_text(encoding="utf-8")


def test_cut_capture_runs_until_stopped(cam, tmp_path):
    eng = CaptureEngine(cam)
    eng.start()
    eng.add_tap().frames(10)
    seq = Sequencer(eng)
    try:
        seq.start(SequenceSpec(RecordSpec(out_dir=str(tmp_path), max_frames=None, max_seconds=None,
                                          segment_s=0.25)))
        time.sleep(1.2)
        assert eng.recording and len(eng.record_status()["segments"]) >= 2
        seq.stop()
    finally:
        eng.stop()
    r = seq.results[-1]
    assert len(r.segments) >= 3 and all(p.exists() for p in r.segments)

