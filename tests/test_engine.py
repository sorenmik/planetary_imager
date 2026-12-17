import time
from datetime import datetime, timezone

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


def _moon_drift_run(crop: bool, keeper: bool, margin: int, seconds: float, drift=(1.5, -1.0)):
    """Moon with a steady drift: how far the saved frames move (px) between the first and the last."""
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.imaging.debayer import bin2_luma
    from planetary_imager.imaging.tracking import phase_shift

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
    dx, dy, _ = phase_shift(a, b)
    return 2 * float(np.hypot(dx, dy)), st


def test_surface_stabilizer_holds_the_moon_still():
    moved_off, _ = _moon_drift_run(crop=False, keeper=False, margin=64, seconds=4)
    moved_on, st = _moon_drift_run(crop=True, keeper=False, margin=64, seconds=4)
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
