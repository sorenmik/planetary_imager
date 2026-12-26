"""A camera whose frames take as long as their exposure (the other stand-ins answer at once): what waits for it, and
what a frame was taken with."""
import ctypes
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from planetary_imager import notices
from planetary_imager.capture.engine import CaptureEngine, RecordSpec
from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings
from planetary_imager.hardware.camera import CameraError, Frame, Roi
from planetary_imager.hardware.cameras import common
from planetary_imager.hardware.cameras.zwo.driver import ZwoCamera
from planetary_imager.hardware.sim.fake_sdks import FakeAsiSdk
from planetary_imager.imaging.ser import SerReader


class LiveAsiSdk(FakeAsiSdk):
    """Exposes one frame after the other while it streams, each with the settings it began with, and hands them
    over `delay` frames later. The pixels tell the exposure (their value) and the ROI's x (the first ones)."""

    def __init__(self, delay: int = 0) -> None:
        super().__init__()
        self.delay = delay
        self.reading = False
        self.touched_while_reading: list[str] = []  # calls that no SDK can stand during a read

    def _begin(self, s) -> None:
        self.since = time.monotonic()
        self.now = SimpleNamespace(roi=s.roi, exposure_us=s.exposure_us, bits=s.bit_depth)

    def start_video(self, cam_id):
        super().start_video(cam_id)
        self.pipe = []
        self._begin(self.sensors[cam_id])

    def stop_video(self, cam_id):
        if self.reading:
            self.touched_while_reading.append("stop")
        super().stop_video(cam_id)

    def close(self, cam_id):
        if self.reading:
            self.touched_while_reading.append("close")
        super().close(cam_id)

    def get_video_data(self, cam_id, buf, size, wait_ms):
        s = self._check(cam_id)
        end = time.monotonic() + wait_ms / 1000
        self.reading = True
        try:
            if self.hang(cam_id):
                return self.asi.ERR_TIMEOUT
            while True:
                if time.monotonic() >= self.since + self.now.exposure_us / 1e6:
                    n = self.now
                    img = np.full(n.roi.w * n.roi.h, min(255, n.exposure_us // 1000), np.uint8)
                    img[:2] = divmod(n.roi.x, 256)
                    self.pipe.append(img.tobytes())
                    self._begin(s)
                    if len(self.pipe) > self.delay:
                        raw = self.pipe.pop(0)
                        ctypes.memmove(buf, raw, min(size, len(raw)))
                        return 0
                elif time.monotonic() >= end:
                    return self.asi.ERR_TIMEOUT
                else:
                    time.sleep(0.001)
        finally:
            self.reading = False


@pytest.fixture
def live():
    """live(exposure_ms, delay): an engine reading such a camera."""
    engines = []

    def make(exposure_ms: float, delay: int = 0):
        sdk = LiveAsiSdk(delay)
        cam = ZwoCamera(0, asi=sdk)
        cam.open()
        cam.set_control("exposure", int(exposure_ms * 1000))
        eng = CaptureEngine(cam)
        engines.append(eng)
        eng.start()
        return SimpleNamespace(engine=eng, camera=cam, sdk=sdk)

    yield make
    for eng in engines:
        eng.stop()
        eng.camera.close()


def test_a_long_exposure_does_not_hold_the_window(live):
    """Changing the image size waited for the end of the exposure: at 1.5 s the window froze for as long."""
    c = live(3000)
    time.sleep(0.2)
    t = time.monotonic()
    c.engine.set_roi(Roi(400, 200, 320, 240))
    assert time.monotonic() - t < 1.0
    assert c.camera.roi == Roi(400, 200, 320, 240)


def test_disconnecting_waits_for_the_read_to_end(live):
    """At 7 s exposure the camera was closed in the middle of a read, after 5 s of waiting."""
    c = live(7000)
    time.sleep(0.2)
    t = time.monotonic()
    c.engine.stop()
    c.camera.close()
    assert time.monotonic() - t < 1.0
    assert c.sdk.touched_while_reading == [] and not c.sdk.opened


@pytest.mark.parametrize("call", ["stop", "close", "set_roi", "refused move_roi"])
def test_no_call_stops_the_stream_during_a_read(call):
    """Whatever thread asks for it: the read is told to end, and the call waits for that."""
    sdk = LiveAsiSdk()
    cam = ZwoCamera(0, asi=sdk)
    cam.open()
    cam.set_control("exposure", 5_000_000)
    cam.start()
    got = []
    reader = threading.Thread(target=lambda: got.append(cam.read_frame(5000)))
    reader.start()
    time.sleep(0.15)
    assert sdk.reading
    t = time.monotonic()
    if call == "set_roi":
        cam.set_roi(Roi(0, 0, 320, 240))
    elif call == "refused move_roi":
        sdk.refuse_live_move = True
        cam.move_roi(100, 100)
    else:
        getattr(cam, call)()
    assert time.monotonic() - t < 1.0 and sdk.touched_while_reading == []
    reader.join(2.0)
    assert got == [None]
    cam.close()


def test_a_camera_that_hangs_is_not_closed_under_its_read(monkeypatch):
    """Its library does not come back from a read (a bad cable): Disconnect says so instead of closing it."""
    monkeypatch.setattr(common, "STOP_WAIT_S", 0.3)
    monkeypatch.setattr(ZwoCamera, "hangs_after_s", None)  # (as the makers' whose library may not stand a stop then)
    sdk = LiveAsiSdk()
    cam = ZwoCamera(0, asi=sdk)
    cam.open()
    cam.start()
    back = threading.Event()

    def hang(cam_id, buf, size, wait_ms):
        sdk.reading = True
        back.wait(20)
        sdk.reading = False
        return sdk.asi.ERR_TIMEOUT

    sdk.get_video_data = hang
    reader = threading.Thread(target=lambda: cam.read_frame(100))
    reader.start()
    time.sleep(0.1)
    with pytest.raises(CameraError, match="does not answer"):
        cam.close()
    assert sdk.opened and sdk.touched_while_reading == []
    back.set()
    reader.join(2.0)
    cam.close()  # it came back: now it closes
    assert not sdk.opened and sdk.touched_while_reading == []


def _until(condition, timeout: float = 8.0) -> bool:
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        time.sleep(0.01)
    return bool(condition())


@pytest.fixture
def told():
    """What the window's message list would say."""
    said = []
    notices.show_with(said.append)
    return said


def test_a_read_that_hangs_is_ended_and_the_pictures_come_again(live, tmp_path, monkeypatch, told):
    """An ASI120MC at 320x240 and 16 ms: ZWO's library never came back with the next picture, and nothing told. Also in
    a recording. The same exposure hangs again after a new start, so it must become another one."""
    monkeypatch.setattr(ZwoCamera, "hangs_after_s", 0.3)
    c = live(1)
    c.sdk.hangs_at = range(16_000, 16_001)
    assert c.engine.add_tap().frames(3)
    done = []
    c.engine.start_recording(RecordSpec(out_dir=str(tmp_path), target="Test", max_seconds=2.0), done.append)
    tap = c.engine.add_tap()
    c.engine.set_control("exposure", 16_000)
    assert _until(lambda: told)
    assert len(told) == 1 and "hung at 16 ms" in told[0] and "now 16.16 ms" in told[0]
    assert c.camera.get_control("exposure") == 16_160 and c.camera.settings_changed
    seen = [f for f in tap.frames(400, timeout=1.0) if f.exposure_sure]
    assert seen[-1].exposure_us == 16_160 and {f.exposure_us for f in seen} <= {1000, 16_160}
    assert all(_truth(f)[1] == f.exposure_us // 1000 for f in seen)
    assert _until(lambda: done) and not done[0].error
    with SerReader(done[0].path) as r:
        assert {int(r.frame(i).ravel()[-1]) for i in range(len(r))} == {1, 16}  # from before it and after it


def test_a_read_that_goes_on_hanging_is_told(live, monkeypatch, told):
    """No exposure helps: that is said, the exposure is not raised for ever, and Disconnect works."""
    monkeypatch.setattr(ZwoCamera, "hangs_after_s", 0.2)
    c = live(1)
    c.sdk.hangs_at = range(5000, 10**9)
    c.engine.set_control("exposure", 10_000)
    assert _until(lambda: c.engine.error) and "hangs, also with other exposures" in c.engine.error
    time.sleep(0.8)  # (some more of them)
    assert 10_000 < c.camera.get_control("exposure") < 11_500 and not told
    c.engine.stop()
    c.camera.close()
    assert not c.sdk.opened and _until(lambda: not [t for t in threading.enumerate() if t.name == "camera watch"])


def test_the_first_picture_after_a_hang_has_the_right_label():
    sdk = LiveAsiSdk()
    cam = ZwoCamera(0, asi=sdk)
    cam.hangs_after_s = 0.3
    cam.open()
    try:
        cam.set_control("exposure", 16_000)
        sdk.hangs_at = range(16_000, 16_001)
        cam.start()
        assert cam.read_frame(5000) is None  # (that one was asked for at 16 ms)
        f = cam.read_frame(5000)
        assert f.exposure_us == 16_160 and f.exposure_sure
    finally:
        cam.close()


@pytest.mark.parametrize("call", ["stop", "close", "set_roi"])
def test_a_hang_holds_no_call(call):
    """The stream is stopped, or the camera closed, while a read hangs: the call gets its turn, and nothing is lost."""
    sdk = LiveAsiSdk()
    cam = ZwoCamera(0, asi=sdk)
    cam.hangs_after_s = 0.3
    cam.open()
    cam.set_roi(Roi(400, 200, 320, 240))
    cam.set_control("exposure", 16_000)
    sdk.hangs_at = range(16_000, 16_001)
    cam.start()
    reader = threading.Thread(target=lambda: cam.read_frame(5000))
    reader.start()
    time.sleep(0.1)
    cam.set_roi(Roi(0, 0, 320, 240)) if call == "set_roi" else getattr(cam, call)()
    reader.join(2.0)
    assert not reader.is_alive()
    if call == "set_roi":
        assert _truth(cam.read_frame())[0] == 0
    cam.close()
    assert not sdk.opened


def _truth(f) -> tuple[int, int]:
    """(ROI x, exposure in ms) the frame was really taken with."""
    v = f.data.ravel()
    return int(v[0]) * 256 + int(v[1]), int(v[-1])


def test_frames_on_their_way_are_marked():
    """Two frames wait in the camera at a change, and one is being exposed: they carry the new labels, and say
    that these are not sure. Every frame that says it is sure is labelled right."""
    cam = ZwoCamera(0, asi=LiveAsiSdk(delay=2))
    cam.open()
    try:
        cam.set_control("exposure", 3000)
        cam.set_roi(Roi(400, 200, 320, 240))
        cam.start()
        wrong = 0
        for change in (lambda: None, lambda: cam.set_control("exposure", 6000), lambda: cam.move_roi(700, 300),
                       lambda: cam.set_control("exposure", 3000), lambda: cam.move_roi(100, 100)):
            change()
            for i in range(8):
                f = cam.read_frame()
                x, ms = _truth(f)
                assert x == f.roi.x or not f.roi_sure
                assert ms * 1000 == f.exposure_us or not f.exposure_sure
                wrong += x != f.roi.x or ms * 1000 != f.exposure_us
            assert f.roi_sure and f.exposure_sure  # and it does not last
        assert wrong == 12  # (3 after each change: this camera does what the marks are for)
        f0 = f.seq
        cam.set_control("exposure", 3000)  # no change: nothing becomes unsure
        cam.move_roi(100, 100)
        f = cam.read_frame()
        assert f.seq == f0 + 1 and f.roi_sure and f.exposure_sure
        cam.set_control("exposure", 6000)
        cam.set_roi(Roi(400, 200, 320, 240))  # the stream starts again: nothing is on its way
        f = cam.read_frame()
        assert f.exposure_sure and _truth(f) == (400, 6)
    finally:
        cam.close()


@pytest.mark.parametrize("lookback_s", [0.0, 5.0])
def test_a_file_has_only_frames_of_its_own_exposure(live, tmp_path, lookback_s):
    """Record right after a change of the exposure: the frames still on their way are not saved."""
    c = live(10, delay=2)
    c.engine.lookback_s = lookback_s
    tap = c.engine.add_tap()
    tap.frames(5)
    c.engine.set_control("exposure", 20_000)
    if lookback_s:
        time.sleep(0.2)
    done = []
    c.engine.start_recording(RecordSpec(out_dir=str(tmp_path), target="Test", max_frames=12, lookback_s=lookback_s),
                             done.append)
    end = time.monotonic() + 5
    while not done and time.monotonic() < end:
        time.sleep(0.01)
    with SerReader(done[0].path) as r:
        assert len(r) == 12 and {int(r.frame(i).ravel()[-1]) for i in range(12)} == {20}


def test_the_roi_is_not_moved_twice_for_one_drift():
    """A frame from before the move still shows the object off the middle: the next move waits for a sure one."""
    moves = []
    cam = SimpleNamespace(move_roi=lambda x, y: moves.append((x, y)) or Roi(x, y, 320, 240))
    st = Stabilizer(StabilizerSettings(min_move_interval_s=0.0))
    data = np.full((240, 320), 10, np.uint8)
    data[20:60, 240:280] = 200
    f = Frame(data, Roi(400, 200, 320, 240), None, time.time(), 1, 10_000, 100)
    st.process(f, cam)
    assert len(moves) == 1 and moves[0][0] > 450
    now_at = Roi(*moves[0], 320, 240)
    st.process(Frame(data, now_at, None, time.time(), 2, 10_000, 100, roi_sure=False), cam)
    assert len(moves) == 1
    st.process(Frame(data, now_at, None, time.time(), 3, 10_000, 100), cam)
    assert len(moves) == 2


def test_long_exposures_still_arrive(live):
    """Longer than one wait for a frame: asked again until it is there, and nobody calls the camera silent."""
    c = live(350)
    tap = c.engine.add_tap()
    frames = tap.frames(3, timeout=5.0)
    assert [f.exposure_us for f in frames] == [350_000] * 3 and (frames[-1].data[1] == 255).all()
    assert c.engine.silent_s == 0 and c.engine.error is None
