"""Stopping: the mount and everything that moves it, and a recording whose camera went silent."""
import threading
import time
from datetime import datetime, timezone

import numpy as np
import pytest

from planetary_imager.capture import engine as engine_module
from planetary_imager.capture.engine import CaptureEngine, RecordSpec
from planetary_imager.control.guiding import (LET_GO_AFTER, Calibration, CalibrationError, DiskSource, LockOn,
                                              LockSettings, calibrate)
from planetary_imager.control.mosaic import MosaicRunner, MosaicSettings
from planetary_imager.hardware.camera import CameraError, Roi
from planetary_imager.hardware.lx200 import MeadeMount, ZwoAmMount
from planetary_imager.hardware.mount import MAX_OFFSET_DEG, MountError
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.onstep_server import FakeLx200Server
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.hardware.sim.synscan_server import FakeSynScanServer
from planetary_imager.hardware.synscan import SkyWatcherMount
from planetary_imager.imaging.ser import SerReader


def _mount(goto_deg_s=1.0):
    sky = SimSky("jupiter")
    sky.optics.goto_deg_s = goto_deg_s
    m = SimMount(sky, goto_error_arcsec=0)
    m.connect()
    return m


def _still(m, seconds=0.3):
    a = m.true_radec()
    time.sleep(seconds)
    b = m.true_radec()
    return abs(b[0] - a[0]) * 54000 < 1 and abs(b[1] - a[1]) * 3600 < 1


# ------------------------------------------------------------------ the mount
def test_halt_ends_a_goto_and_button_moves():
    m = _mount()
    _, dec = m.true_radec()
    m.goto_offset(0, 4 * 3600)
    m.move("E", "slew")
    time.sleep(0.3)
    assert m.is_slewing()
    assert m.halt() is None
    assert not m.is_slewing() and _still(m)
    assert m.true_radec()[1] < dec + 2  # (nowhere near the target)


def test_halt_tries_everything_and_returns_the_first_error():
    m = _mount()
    tried = []

    def abort():
        tried.append("abort")
        raise MountError("no answer")

    m.abort = abort
    m.stop = lambda direction=None: tried.append("stop")
    assert str(m.halt()) == "no answer" and tried == ["abort", "stop"]


@pytest.mark.parametrize("d_ra, d_dec", [(0, 3600 * 15), (3600 * 545, 0), (float("nan"), 0), (0, -3600 * 5.2)])
def test_a_relative_goto_too_big_to_be_right_is_refused(d_ra, d_dec):
    m = _mount()
    with pytest.raises(MountError, match="refused"):
        m.goto_offset(d_ra, d_dec)
    assert not m.is_slewing()


def test_a_relative_goto_within_the_limit_is_sky_distance():
    m = _mount()
    m._dec = 70.0  # near the pole an hour of RA is a short way on the sky
    m.goto_offset(3600 * (MAX_OFFSET_DEG + 3), 0)
    assert m.is_slewing()


@pytest.mark.parametrize("dialect, cls", [("meade", MeadeMount), ("zwo", ZwoAmMount)])
def test_abort_ends_a_long_guide_pulse(dialect, cls):
    """A Meade's is a timed move, a ZWO's is sent in pieces: nothing of it may follow the stop."""
    sim = _mount()
    srv = FakeLx200Server(sim, dialect=dialect).start()
    m = cls.tcp(srv.host, srv.port)
    m.connect()
    try:
        m.pulse_guide("N", 6000)
        time.sleep(0.2)
        assert m.halt() is None
        n = len([c for c in srv.log if c.startswith("M")])
        assert not m.is_pulse_guiding()
        time.sleep(3.2)
        assert len([c for c in srv.log if c.startswith("M")]) == n
        assert dialect == "zwo" or _still(sim)
    finally:
        m.disconnect()
        srv.close()


def test_sky_watcher_goes_on_tracking_after_stop_and_disconnect():
    sim = _mount()
    srv = FakeSynScanServer(sim, goto_deg_s=2.0).start()
    m = SkyWatcherMount.udp(srv.host, srv.port, latitude=sim.sky.latitude, longitude=sim.sky.longitude,
                            lst=sim.sky.sidereal_time)
    m.connect()
    try:
        m.goto_offset(3 * 3600, 0)
        time.sleep(0.3)
        assert m.is_slewing()
        m.halt()
        m.disconnect()  # at once, as when the program is closed
        time.sleep(0.2)
        assert srv.axes[1].running and srv.axes[1].tracking_mode and not srv.axes[1].fast
        assert not srv.axes[2].running
    finally:
        srv.close()


# ------------------------------------------------------------------ what moves it
def _rig(scene, roi):
    sky = SimSky(scene, seed=5)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.set_moon_lit(0.85, 90.0)
    sky.optics.focus_pos = sky.optics.best_focus
    sky.optics.seeing_fwhm = 1.0
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    m = SimMount(sky, guide_rate=0.5)
    m.connect()
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500 if scene == "moon" else 4000)
    cam.set_control("gain", 70 if scene == "moon" else 250)
    cam.set_roi(roi)
    eng = CaptureEngine(cam)
    eng.stabilizer.s.roi_keeper = False
    eng.start()
    tap = eng.add_tap()
    assert len(tap.frames(3, timeout=90)) == 3  # (the first picture takes a while: it draws the planet or the Moon)
    eng.remove_tap(tap)
    return sky, m, cam, eng


def test_calibration_can_be_stopped():
    sky, m, cam, eng = _rig("jupiter", Roi(1048, 640, 1000, 800))
    pulses = []
    pulse = m.pulse_guide
    m.pulse_guide = lambda d, ms: (pulses.append(d), pulse(d, ms))
    stop, result = threading.Event(), []

    def run():
        try:
            calibrate(m, eng.add_tap(32), DiskSource(), step_ms=1000, stop=stop)
        except CalibrationError as e:
            result.append(str(e))

    t = threading.Thread(target=run)
    t.start()
    try:
        t0 = time.time()
        while not pulses and time.time() - t0 < 20:
            time.sleep(0.02)
        stop.set()
        m.halt()
        t.join(5)
        assert result == ["stopped"] and len(pulses) == 1
    finally:
        eng.stop()


def _corrections_until_it_lets_go(moves, noise, steps, start=(4.0, 2.0)):
    """The loop without a camera: `moves` is what a correction does to the picture (the identity: what was asked)."""
    lock = LockOn(None, None, Calibration(np.eye(2)), None, (0, 0))
    rng, at = np.random.default_rng(3), np.array(start)
    for n in range(steps):
        e = at + rng.normal(0, noise, 2)
        if np.hypot(*e) < lock.s.deadband_px:
            lock._tries.clear()
            continue
        if lock._not_helping(e):
            return n, float(np.hypot(*at))
        u = np.clip(lock.s.kp * e, -95, 95)
        lock._tries.append((e, u))
        at = at - moves @ u
    return None


@pytest.mark.parametrize("moves", [-np.eye(2), np.diag([1.0, -1.0]), np.array([[0.0, -1.0], [1.0, 0.0]])],
                         ids=["the other side of the pier", "Dec reversed", "camera turned"])
def test_lock_on_lets_go_with_a_wrong_calibration(moves):
    n, far = _corrections_until_it_lets_go(moves, 1.0, 60)
    assert LET_GO_AFTER <= n <= 12 and far < 150


def test_lock_on_is_not_fooled_by_poor_seeing():
    """Errors that grow five times in a row come by chance too: about every ten minutes here."""
    turned = np.array([[0.94, -0.34], [0.34, 0.94]])  # (a calibration 20 degrees off still works)
    for moves in (np.eye(2), turned):
        assert _corrections_until_it_lets_go(moves, 8.0, 10000) is None


def test_lock_on_lets_go_before_the_object_is_gone():
    sky, m, cam, eng = _rig("jupiter", Roi(548, 340, 2000, 1400))
    pulses = []
    pulse = m.pulse_guide
    m.pulse_guide = lambda d, ms: (pulses.append((d, ms)), pulse(d, ms))
    try:
        a = cam.pixel_scale(sky.optics.focal_mm)
        px_per_ms = 0.5 * 15.041 / a / 1000
        right = np.linalg.solve(sky.sensor_to_sky_matrix(cam.info), -np.eye(2))
        right = right / np.hypot(*right) * px_per_ms
        lock = LockOn(eng, m, Calibration(-right), DiskSource(), (cam.info.max_width / 2 + 15, cam.info.max_height / 2),
                      LockSettings(interval_s=0.1))
        lock.start()
        lock._thread.join(120)
        assert not lock.active and lock.state == "let go" and "Calibrate again" in lock.why
        assert len(lock.history) <= 12 and np.hypot(*lock.error_px) < 400
        n = len(pulses)
        time.sleep(0.5)
        assert len(pulses) == n and _still(m)
    finally:
        eng.stop()


def test_lock_on_stops_at_once():
    """Unlock held up the window until the average of a second was full."""
    sky, m, cam, eng = _rig("jupiter", Roi(1228, 800, 640, 480))
    lock = LockOn(eng, m, Calibration(np.eye(2) * 0.05), DiskSource(), (1548, 1040), LockSettings(interval_s=5.0))
    lock.start()
    try:
        time.sleep(0.5)
        t = time.monotonic()
        lock.stop()
        assert time.monotonic() - t < 0.6 and not lock.active and not lock.history
    finally:
        eng.stop()


def test_lock_on_waits_behind_clouds():
    """At a high gain it followed the noise: errors of 200 px, and the mount moved."""
    sky, m, cam, eng = _rig("jupiter", Roi(1228, 800, 640, 480))
    cam.set_control("gain", 510)
    sky.optics.clouds_pct = 90.0
    pulses = []
    m.pulse_guide = lambda d, ms: pulses.append((d, ms))

    def until(what, timeout=30):
        t0 = time.time()
        while not what() and time.time() - t0 < timeout:
            time.sleep(0.02)
        assert what(), lock.state

    lock = LockOn(eng, m, Calibration(np.eye(2) * 0.05), DiskSource(), (1548, 1040),
                  LockSettings(interval_s=0.1, deadband_px=30, lost_timeout_s=0.5))
    assert np.isnan(lock.rms_px)
    lock.history = [(time.time(), 200.0, 0.0)]  # on the way to the target: not how well it holds
    lock.start()
    try:
        until(lambda: lock.state == "locked")
        assert lock.rms_px < 30
        sky.optics.clouds_pct = 100.0
        until(lambda: lock.lost)
        n, seen = len(pulses), len(lock.history)
        time.sleep(2.0)
        assert lock.state == "lost" and (len(pulses), len(lock.history)) == (n, seen)
        sky.optics.clouds_pct = 90.0
        until(lambda: lock.state == "locked" and not lock.lost)
    finally:
        lock.stop()
        eng.stop()


def _mosaic(m, eng, cam, sky, tmp_path, logs):
    s = MosaicSettings(frames_per_tile=3, settle_s=0.1, preview_frames=2, out_dir=str(tmp_path), min_overlap=0.25)
    return MosaicRunner(eng, m, cam.pixel_scale(sky.optics.focal_mm), s, log_cb=logs.append)


def test_a_mosaic_stopped_before_its_first_tile_saves_in_the_moons_folder(tmp_path):
    """Its map landed beside the folders of the objects."""
    sky, m, cam, eng = _rig("moon", Roi(0, 0, 1548, 1040, 2))
    run = _mosaic(m, eng, cam, sky, tmp_path, [])
    try:
        run.start()
        time.sleep(0.5)
        run.stop()
        assert run.state == "stopped" and run.out_path is None
        day = tmp_path / "Moon" / f"{datetime.now(timezone.utc):%Y-%m-%d}"
        assert run.files_prefix.parent == day and [p.name for p in tmp_path.iterdir()] == ["Moon"]
        assert {p.suffix for p in day.iterdir()} == {".png", ".json"}
    finally:
        eng.stop()


def test_mosaic_stopped_without_going_back(tmp_path):
    """However it is stopped: it used to drive back to the Moon's centre with the Mosaic tab's own Stop."""
    sky, m, cam, eng = _rig("moon", Roi(0, 0, 1548, 1040, 2))
    gotos, logs = [], []
    goto = m.goto
    m.goto = lambda ra, dec: (gotos.append((ra, dec)), goto(ra, dec))
    run = _mosaic(m, eng, cam, sky, tmp_path, logs)
    try:
        run.start()
        t0 = time.time()
        while not any(t.status == "done" for t in run.plan.tiles) and time.time() - t0 < 60 and run.active:
            time.sleep(0.02)
        assert run.active, logs
        assert m._track_rate == "lunar"
        run.request_stop()
        m.halt()
        n = len(gotos)
        run.stop()
        assert run.state == "stopped" and len(gotos) <= n + 1 and not any("centre" in x for x in logs[-2:])
        assert not run.active
        assert m._track_rate == "sidereal"  # (back to the Mount tab's: a planet would drift away at the Moon's)
    finally:
        eng.stop()


@pytest.mark.parametrize("slip", [0.05, 2.5])
def test_mosaic_refuses_a_calibration_that_cannot_be_right(tmp_path, slip):
    """A slipping clutch (or a wrong focal length): the picture does not move as far as the mount was told."""
    sky, m, cam, eng = _rig("moon", Roi(0, 0, 1548, 1040, 2))
    logs = []
    goto = m.goto

    def slipping(ra, dec):
        ra0, dec0 = m.true_radec()
        goto(ra0 + (ra - ra0) * slip, dec0 + (dec - dec0) * slip)

    m.goto = slipping
    run = _mosaic(m, eng, cam, sky, tmp_path, logs)
    run.s.calib_offset_arcsec = 60.0
    try:
        run.start()
        run._thread.join(60)
        assert run.state == "error" and any("of what the mount was told" in x for x in logs), logs
    finally:
        eng.stop()


# ------------------------------------------------------------------ the camera
class Unplugged(SimCamera):
    gone = False

    def read_frame(self, timeout_ms=1000):
        if self.gone:
            time.sleep(0.02)
            if self.gone == "error":
                raise CameraError("the camera was removed")
            return None
        return super().read_frame(timeout_ms)


@pytest.mark.parametrize("how", ["silent", "error"])
def test_recording_ends_when_the_camera_goes_silent(sky, tmp_path, monkeypatch, how):
    monkeypatch.setattr(engine_module, "SILENT_AFTER_S", 0.5)
    monkeypatch.setattr(engine_module, "STALLED_AFTER_S", 2.5)
    cam = Unplugged(sky, realtime=False)
    cam.open()
    eng = CaptureEngine(cam)
    eng.start()
    try:
        done = threading.Event()
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), max_frames=None, max_seconds=3600.0),
                            on_done=lambda r: done.set())
        t0 = time.time()
        while eng.record_status().get("frames", 0) < 5 and time.time() - t0 < 20:
            time.sleep(0.02)
        assert eng.silent_s == 0
        cam.gone = how
        t0 = time.time()
        while not eng.silent_s and time.time() - t0 < 10:
            time.sleep(0.02)
        assert eng.silent_s and eng.fps == 0 and eng.recording  # first only said, the camera may come back
        assert done.wait(20)
        r = eng.last_result
        assert "no pictures from the camera" in r.error and r.frames >= 5
        with SerReader(r.path) as ser:
            assert ser.frame_count == r.frames
        assert (eng.error == "the camera was removed") == (how == "error")
        cam.gone = False
        t0 = time.time()
        while eng.silent_s and time.time() - t0 < 10:
            time.sleep(0.02)
        assert eng.silent_s == 0 and eng.error is None
    finally:
        eng.stop()
        cam.close()


def test_dropped_frames_count_from_the_start_of_the_recording(cam, tmp_path):
    lost = [100]  # during the preview, before Record
    cam.dropped_frames = lambda: lost[0]
    eng = CaptureEngine(cam)
    eng.start()
    try:
        eng.add_tap().frames(2)
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), max_frames=None, max_seconds=None))
        time.sleep(0.3)
        lost[0] += 7
        r = eng.stop_recording()
    finally:
        eng.stop()
    assert r.dropped == 7
    assert "Dropped=7" in r.path.with_suffix(".txt").read_text(encoding="utf-8").replace(" ", "")
