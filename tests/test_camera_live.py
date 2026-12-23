"""A camera whose frames take as long as their exposure (the other stand-ins answer at once): what waits for it, and
what a frame was taken with."""
import ctypes
import time
from types import SimpleNamespace

import numpy as np
import pytest

from planetary_imager.capture.engine import CaptureEngine
from planetary_imager.hardware.camera import Roi
from planetary_imager.hardware.cameras.zwo.driver import ZwoCamera
from planetary_imager.hardware.sim.fake_sdks import FakeAsiSdk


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


def test_long_exposures_still_arrive(live):
    """Longer than one wait for a frame: asked again until it is there, and nobody calls the camera silent."""
    c = live(350)
    tap = c.engine.add_tap()
    frames = tap.frames(3, timeout=5.0)
    assert [f.exposure_us for f in frames] == [350_000] * 3 and (frames[-1].data[1] == 255).all()
    assert c.engine.silent_s == 0 and c.engine.error is None
