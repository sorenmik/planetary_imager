"""The seeing monitor: seeing in arcseconds from the planet's image motion."""
import math
from types import SimpleNamespace

import numpy as np
import pytest

from planetary_imager.imaging.seeing import SeeingMonitor, motion_from_seeing, seeing_from_motion


def test_motion_and_seeing_are_inverse():
    for fwhm in (0.8, 1.5, 3.0):
        sig = motion_from_seeing(fwhm, 0.254)
        assert seeing_from_motion(sig, 0.254)[0] == pytest.approx(fwhm)
    # 1.5" seeing on a 254 mm telescope moves the image by about half an arcsecond per axis, r0 about 7 cm
    assert motion_from_seeing(1.5, 0.254) == pytest.approx(0.506, abs=0.01)
    assert seeing_from_motion(0.506, 0.254)[1] == pytest.approx(0.0674, abs=0.001)
    # a larger telescope sees less motion for the same seeing
    assert motion_from_seeing(1.5, 0.5) < motion_from_seeing(1.5, 0.254)


def ou_track(sigma_px: float, tau_s: float, fps: float, seconds: float, drift=(0.0, 0.0), seed=1):
    rng = np.random.default_rng(seed)
    dt = 1 / fps
    a = math.exp(-dt / tau_s)
    p = np.zeros(2)
    out = []
    for i in range(int(seconds * fps)):
        p = a * p + math.sqrt(1 - a * a) * sigma_px * rng.standard_normal(2)
        out.append((1797000000.0 + i * dt, 400 + p[0] + drift[0] * i * dt, 300 + p[1] + drift[1] * i * dt))
    return out


@pytest.mark.parametrize("fwhm", [1.0, 2.0])
def test_reading_recovers_the_seeing_through_drift(fwhm):
    scale = 0.1  # arcsec per pixel
    sig_px = motion_from_seeing(fwhm, 0.254) / scale
    m = SeeingMonitor(window_s=5.0)
    for t, x, y in ou_track(sig_px, 0.03, 200, 6, drift=(3.0, -2.0)):  # the mount drifts 3 px/s
        m.add(t, x, y)
    r = m.reading(scale, 254)
    assert r is not None and r.samples > 900
    assert r.fwhm_arcsec == pytest.approx(fwhm, rel=0.15)
    assert r.tau_ms == pytest.approx(30, rel=0.35)


def test_no_reading_without_enough_data_or_after_a_jump():
    m = SeeingMonitor()
    assert m.reading(0.1, 254) is None
    track = ou_track(4.0, 0.03, 100, 3)
    for t, x, y in track[:20]:
        m.add(t, x, y)
    assert m.reading(0.1, 254) is None  # too few
    for t, x, y in track[20:]:
        m.add(t, x, y)
    assert m.reading(None, 254) is None  # no image scale
    assert m.reading(0.1, 254) is not None
    t, x, y = track[-1]
    m.add(t + 0.01, x + 200, y)  # the ROI or the mount moved the image
    assert m.reading(0.1, 254) is None


def test_what_no_night_is_like_is_no_seeing():
    """A star out of focus: its middle jumps about, and it said "seeing 13.9″"."""
    m = SeeingMonitor(window_s=5.0)
    for t, x, y in ou_track(motion_from_seeing(14.0, 0.254) / 0.1, 0.03, 200, 6):
        m.add(t, x, y)
    assert m.reading(0.1, 254.0) is None and m.reading(0.01, 254.0) is not None  # (the same at a finer scale: 1")


def test_slow_frames_give_no_time_scale():
    m = SeeingMonitor()
    for t, x, y in ou_track(4.0, 0.03, 20, 5):
        m.add(t, x, y)
    r = m.reading(0.1, 254)
    assert r is not None and r.tau_ms is None


def test_long_exposures_are_corrected_or_flagged():
    from planetary_imager.imaging.seeing import kept_share

    assert kept_share(0.0, 0.03) == 1.0
    assert kept_share(0.003, 0.03) == pytest.approx(0.968, abs=0.003)  # x = 0.1: almost all kept
    assert kept_share(0.3, 0.03) < 0.2
    scale = 0.1
    track = ou_track(motion_from_seeing(1.5, 0.254) / scale, 0.03, 200, 6)
    m = SeeingMonitor()
    for t, x, y in track:
        m.add(t, x, y)
    short = m.reading(scale, 254, exposure_s=0.0)
    corrected = m.reading(scale, 254, exposure_s=0.01)
    assert corrected.fwhm_arcsec > short.fwhm_arcsec and not corrected.averaged
    assert m.reading(scale, 254, exposure_s=0.2).averaged


def test_simulated_seeing_reads_back():
    """The engine feeds every frame's disk centre to the monitor; on the simulator (whose image motion is
    Kolmogorov's for its aperture) the reading comes back close to the seeing set."""
    import time

    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky

    sky = SimSky("jupiter", seed=3)
    o = sky.optics
    o.focus_pos, o.seeing_fwhm, o.seeing_tau_s = o.best_focus, 2.0, 0.01
    cam = SimCamera(sky, "ASI120MC", realtime=True)
    cam.open()
    cam.set_control("exposure", 3000)
    cam.set_control("gain", 0)
    eng = CaptureEngine(cam)
    eng.start()
    try:
        assert len(eng.add_tap().frames(3, timeout=60)) == 3
        eng.set_roi(Roi(320, 240, 640, 480, 1))
        came = every_picture(eng)
        time.sleep(5.5)
        r = eng.seeing.reading(cam.pixel_scale(o.focal_mm), o.aperture_mm, 0.003)
    finally:
        eng.stop()
        cam.close()
    assert r is not None and r.fwhm_arcsec == pytest.approx(2.0, rel=0.2)
    gap = float(np.median(np.diff(came)))
    if gap < 0.008:
        assert r.tau_ms == pytest.approx(10, rel=0.4)
    else:  # a busy computer gives too few pictures a second to see the air change every 10 ms, and it says so
        assert r.tau_ms is None or r.tau_ms == pytest.approx(10, rel=1.0), gap


def test_the_trigger_wants_the_seeing_to_stay_good():
    from planetary_imager.capture.sequencer import SeeingTrigger

    now = [2.0]
    t = SeeingTrigger(lambda: now[0], limit=1.5, hold_s=3)

    def look(at, seeing):
        now[0] = seeing
        return t.look(at)

    assert not look(0, 2.0) and not look(1, 1.4) and not look(3.9, 1.4)  # good for 2.9 s
    assert not look(4, 1.6)  # a worse moment: it starts again
    assert not look(5, 1.4) and not look(7, None)  # and so it does when the planet is lost
    assert not look(8, 1.54) and t.good_since == 8  # (shown as 1.5″, so it counts as 1.5″)
    assert look(11, 1.4)
    t.begin()  # the next capture waits anew
    assert not t.look(20)
    t.limit, t.hold_s = 1.3, 1  # changed while it waits
    assert not t.look(30) and t.good_since is None
    t.limit = 1.4
    assert not t.look(31) and t.look(32)
    t.begin()
    t.on = False
    assert t.look(40)


def test_no_reading_from_before_the_planet_was_lost():
    """Clouds hide the planet: no new centres come, and the last ones must not go on as the seeing of now."""
    m = SeeingMonitor()
    rng = np.random.default_rng(1)
    for i in range(300):
        m.add(1000 + i * 0.01, *rng.normal(300, 0.5, 2))
    assert m.reading(0.2, 254, now=1003.1) is not None
    assert m.reading(0.2, 254, now=1004.5) is None


def test_clouds_and_a_silent_camera_end_the_reading(sky, monkeypatch):
    import time

    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.hardware.sim.camera import SimCamera

    cam = SimCamera(sky, "ASI120MC", realtime=True)
    cam.open()
    cam.set_control("exposure", 3000)
    eng = CaptureEngine(cam)
    assert eng.seeing_now(0.3, 254) is None
    eng.start()

    def wait(cond, s=10.0):
        t = time.monotonic()
        while not cond() and time.monotonic() - t < s:
            time.sleep(0.05)
        return cond()

    try:
        assert wait(lambda: eng.seeing_now(0.3, 254) is not None)
        sky.optics.clouds_pct = 100.0
        assert wait(lambda: eng.seeing_now(0.3, 254) is None, 4)
        sky.optics.clouds_pct = 0.0
        assert wait(lambda: eng.seeing_now(0.3, 254) is not None)
        monkeypatch.setattr(cam, "read_frame", lambda timeout_ms=0: time.sleep(0.05))  # unplugged
        assert wait(lambda: eng.seeing_now(0.3, 254) is None, 4)
    finally:
        eng.stop()
        cam.close()
    assert eng.seeing_now(0.3, 254) is None


def every_picture(eng) -> list[float]:
    """The times of all the pictures that the engine gets from now on, to compare a file with."""
    came: list[float] = []
    eng._taps.append(SimpleNamespace(push=lambda f: came.append(f.timestamp)))
    return came


def nothing_missing(came: list[float], ts: list[float], before_s: float, lookback_s: float) -> bool:
    """The file has every picture from its first one on, and that is the first of the last lookback_s seconds before Record
    (before_s: how much of it is from the buffer)."""
    i = next(i for i, t in enumerate(came) if t > ts[0] - 1e-5)
    assert came[i:i + len(ts)] == pytest.approx(ts, rel=0, abs=1e-5)
    return i > 0 and came[i - 1] < ts[0] + before_s - lookback_s + 0.011 and 0 < before_s <= lookback_s


def _record(eng, tmp_path, lookback_s):
    import time

    from planetary_imager.capture.engine import RecordSpec
    from planetary_imager.imaging.ser import SerReader

    t_press = time.time()
    eng.start_recording(RecordSpec(out_dir=str(tmp_path / str(lookback_s)), max_frames=None, max_seconds=None,
                                   lookback_s=lookback_s, frame_log=False))
    time.sleep(0.5)
    res = eng.stop_recording()
    with SerReader(res.path) as r:
        ts = list(r.timestamps)
    return t_press, ts, res


def test_lookback_starts_the_file_before_record(cam, tmp_path):
    """With a look-back buffer, the file starts that many seconds before Record and runs on without a gap or
    a repeated frame; without it, it starts at Record."""
    import time

    from planetary_imager.capture.engine import CaptureEngine

    eng = CaptureEngine(cam)
    eng.lookback_s = 1.0
    eng.start()
    try:
        came = every_picture(eng)
        eng.add_tap().frames(3)
        time.sleep(1.5)
        span, size = eng.lookback_status()
        assert 0.5 < span <= 1.0 and size > 0
        t_press, ts, res = _record(eng, tmp_path, 1.0)
        assert nothing_missing(came, ts, res.before_s, 1.0)
        assert res.frames == len(ts) and ts[0] + res.before_s > t_press - 0.5 and ts[-1] > t_press
        assert f"LookBack_s={res.before_s:.2f}" in res.path.with_suffix(".txt").read_text()
        assert eng.lookback_status()[1] == 0 or not eng.recording  # (emptied into the file)
        time.sleep(0.3)
        t_press, ts, res = _record(eng, tmp_path, 0.0)
        assert ts[0] >= t_press - 0.05
        assert res.before_s == 0 and "LookBack" not in res.path.with_suffix(".txt").read_text()
    finally:
        eng.stop()


@pytest.mark.parametrize("limit", [{"max_seconds": 1.0, "max_frames": None}, {"max_seconds": None, "max_frames": 60}])
def test_a_capture_shorter_than_the_buffer_goes_on_after_record(cam, tmp_path, limit):
    """It took the oldest frames in the buffer and ended at once, with nothing from after Record."""
    import threading
    import time

    from planetary_imager.capture.engine import CaptureEngine, RecordSpec
    from planetary_imager.imaging.ser import SerReader

    eng = CaptureEngine(cam)
    eng.lookback_s = 6.0  # (room for more than half of the 60 pictures, on a slow computer too)
    eng.start()
    try:
        came = every_picture(eng)
        assert len(eng.add_tap().frames(60, timeout=40)) == 60
        t0 = time.time()
        while eng.lookback_status()[0] < 0.6 and time.time() - t0 < 10:
            time.sleep(0.02)
        done, got = threading.Event(), []
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), lookback_s=6.0, **limit),
                            on_done=lambda r: (got.append(r), done.set()))
        t_begun = time.time()
        assert done.wait(20)
    finally:
        eng.stop()
    with SerReader(got[0].path) as r:
        ts = list(r.timestamps)
    pressed = ts[0] + got[0].before_s  # the last picture from the buffer
    assert ts[0] < pressed < ts[-1] and pressed < t_begun + 0.1
    if limit["max_frames"]:  # half of them are from the buffer
        assert len(ts) == 60 and sum(t < pressed + 1e-5 for t in ts) == 30
        assert nothing_missing(came, ts, got[0].before_s, got[0].before_s)
    else:  # half of the second
        assert nothing_missing(came, ts, got[0].before_s, 0.5)


def test_lookback_memory_is_capped(cam, monkeypatch):
    import time

    from planetary_imager.capture import engine as engine_mod

    monkeypatch.setattr(engine_mod, "LOOKBACK_MAX_BYTES", 2_000_000)
    eng = engine_mod.CaptureEngine(cam)
    eng.lookback_s = 30.0
    eng.start()
    try:
        eng.add_tap().frames(3)
        time.sleep(1.0)
        span, size = eng.lookback_status()
        assert 0 < size <= 2_000_000
    finally:
        eng.stop()


@pytest.mark.parametrize("control, value", [("exposure", 8000), ("gain", 100)])
def test_lookback_leaves_out_frames_with_older_settings(cam, tmp_path, control, value):
    """The exposure or gain was changed a moment before Record: the file starts at the change."""
    import time

    from planetary_imager.capture.engine import CaptureEngine

    eng = CaptureEngine(cam)
    eng.lookback_s = 5.0
    kept = []
    enqueue = eng._enqueue

    def seen(f):
        if eng.recording:
            kept.append((f.exposure_us, f.gain))
        enqueue(f)

    eng._enqueue = seen
    eng.start()
    try:
        eng.add_tap().frames(3)
        time.sleep(0.6)
        cam.set_control(control, value)
        t_change = time.time()
        time.sleep(0.6)
        assert eng.lookback_status()[0] < time.time() - t_change + 0.05  # (it says what a recording would get)
        t_press, ts, res = _record(eng, tmp_path, 5.0)
    finally:
        eng.stop()
    assert len(set(kept)) == 1 and value in kept[0]
    assert ts[0] >= t_change - 0.05 and t_press - ts[0] > 0.3  # (but the frames since the change are in it)
    assert f"{cam.get_control('exposure') / 1000}" in res.path.with_suffix(".txt").read_text()
