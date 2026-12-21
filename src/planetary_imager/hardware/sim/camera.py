"""Simulated ZWO-like cameras, colour and mono, rendering from a SimSky."""
from __future__ import annotations

import time

from ..camera import GAIN_DB10, Camera, CameraError, CameraInfo, ControlRange, Frame, Roi, shift_bayer
from .sky import SimSky

MODELS = {
    "ASI178MC": CameraInfo("ZWO ASI178MC (sim)", 3096, 2080, 2.4, True, "RGGB", 14, (1, 2, 3, 4)),
    "ASI120MC": CameraInfo("ZWO ASI120MC-S (sim)", 1280, 960, 3.75, True, "GRBG", 12, (1, 2), usb3=False,
                           area_align=1024),
    "ASI533MC": CameraInfo("ZWO ASI533MC (sim)", 3008, 3008, 3.76, True, "RGGB", 14, (1, 2, 3, 4)),
    "ASI462MM": CameraInfo("ZWO ASI462MM (sim)", 1936, 1096, 2.9, False, None, 12, (1, 2, 3, 4)),
    "ASI174MM": CameraInfo("ZWO ASI174MM (sim)", 1936, 1216, 5.86, False, None, 12, (1, 2, 3, 4)),
}
CUSTOM = "Custom"  # any sensor: custom_model() from the settings (Setup tab)


def custom_model(width: int, height: int, pixel_um: float, mono: bool = False) -> CameraInfo:
    """A simulated camera with the given sensor (width a multiple of 8, height of 2, as the ZWO SDK wants),
    colour (RGGB) or mono."""
    w, h = max(64, int(width) // 8 * 8), max(64, int(height) // 2 * 2)
    return CameraInfo(f"Custom {w}×{h} {pixel_um:g} µm{' mono' if mono else ''} (sim)", w, h, float(pixel_um),
                      not mono, None if mono else "RGGB", 14, (1, 2, 3, 4))


_CONTROLS = {
    "gain": ControlRange("gain", 0, 510, 200, description="Gain (0.1 dB)", unit=GAIN_DB10),
    "exposure": ControlRange("exposure", 32, 2_000_000_000, 10_000, description="Exposure (µs)", unit="µs"),
    "offset": ControlRange("offset", 0, 600, 10, description="Offset"),
    "wb_r": ControlRange("wb_r", 1, 99, 52, description="White balance red"),
    "wb_b": ControlRange("wb_b", 1, 99, 95, description="White balance blue"),
    "bandwidth": ControlRange("bandwidth", 40, 100, 80, description="USB bandwidth %", unit="%"),
    "high_speed": ControlRange("high_speed", 0, 1, 0, description="High speed mode"),
    "gamma": ControlRange("gamma", 1, 100, 50, description="Gamma"),
    "temperature": ControlRange("temperature", -500, 1000, 0, writable=False, description="Sensor temp (0.1 °C)"),
}


class SimCamera(Camera):
    def __init__(self, sky: SimSky, model: str = "ASI178MC", realtime: bool = True,
                 info: CameraInfo | None = None) -> None:
        """model: a key of MODELS, or any name with info given (e.g. CUSTOM with custom_model())."""
        super().__init__()
        self.sky = sky
        self.info = info if info is not None else MODELS[model]
        # the sensor as it is (what is rendered): self.info may be changed later (override_sensor) to read
        # the frames differently, as with a real camera whose driver reports the wrong sensor
        self.sensor = self.info
        self.realtime = realtime
        # a mono camera has no white balance (ZWO's mono cameras do not list it)
        self._controls = {k: c for k, c in _CONTROLS.items() if self.info.is_color or k not in ("wb_r", "wb_b")}
        self._values = {k: c.default for k, c in self._controls.items()}
        self._seq = 0
        self._next_t = 0.0
        self._open = False
        self._roi = self.centered_roi(640, 480)

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self.stop()
        self._open = False

    def controls(self) -> dict[str, ControlRange]:
        return dict(self._controls)

    def get_control(self, name: str) -> int:
        if name == "temperature":
            return 215 + int(self.sky.rng.integers(-3, 4))
        if name not in self._values:
            raise CameraError(f"control {name} not available")
        return self._values[name]

    def set_control(self, name: str, value: int) -> None:
        c = self._controls.get(name)
        if c is None or not c.writable:
            raise CameraError(f"control {name} not writable")
        with self._lock:
            self._values[name] = int(min(c.max, max(c.min, value)))

    def set_roi(self, roi: Roi, bit_depth: int = 8) -> Roi:
        with self._lock:
            self._roi = self.normalize_roi(roi)
            self._bit_depth = 16 if bit_depth > 8 else 8
            return self._roi

    def move_roi(self, x: int, y: int) -> Roi:
        with self._lock:
            self._roi = self.normalize_roi(self._roi.moved(x, y))
            return self._roi

    def start(self) -> None:
        if not self._open:
            raise CameraError("camera not open")
        self._running = True
        self._next_t = time.monotonic()

    def stop(self) -> None:
        self._running = False

    def frame_period(self) -> float:
        """Seconds per frame: max(exposure, readout) like a USB3 rolling-shutter CMOS."""
        r = self._roi
        row_us = 7.5 if self.info.usb3 else 30.0
        row_us *= 2 if self._bit_depth == 16 else 1
        row_us *= 100 / max(40, self._values["bandwidth"]) * 0.8
        if self._values["high_speed"]:
            row_us *= 0.7
        readout = r.h * row_us * 1e-6 * (r.w / self.info.max_width * 0.6 + 0.4)
        return max(self._values["exposure"] * 1e-6, readout)

    def read_frame(self, timeout_ms: int = 1000) -> Frame | None:
        if not self._running:
            return None
        with self._lock:
            roi, bd = self._roi, self._bit_depth
            v = dict(self._values)
            period = self.frame_period()
        if self.realtime:
            now = time.monotonic()
            wait = self._next_t - now
            if wait > timeout_ms / 1000:
                time.sleep(timeout_ms / 1000)
                return None
            if wait > 0:
                time.sleep(wait)
            self._next_t = max(self._next_t + period, time.monotonic() - period)
        t_start = time.time()  # the scene is sampled at render start = exposure start
        data = self.sky.render(self.sensor, roi, v["exposure"], v["gain"], v["offset"], v.get("wb_r", 50),
                               v.get("wb_b", 50), bd)
        self._seq += 1
        return Frame(data, roi, shift_bayer(self.info.bayer, roi.x * roi.bin, roi.y * roi.bin),
                     t_start + v["exposure"] * 1e-6, self._seq, v["exposure"], v["gain"], bd)
