"""Camera abstraction shared by every camera driver (hardware/cameras/) and the simulator."""
from __future__ import annotations

import collections
import math
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace

import numpy as np

from ..notices import OutsideError

BAYER_PATTERNS = ("RGGB", "BGGR", "GRBG", "GBRG")


def sensor_text(bayer: str | None) -> str:
    """"mono" or "colour (RGGB)"."""
    return f"colour ({bayer})" if bayer else "mono"


def shift_bayer(pattern: str | None, dx: int, dy: int) -> str | None:
    """Bayer pattern seen by a window starting at (dx, dy) of a sensor with `pattern`."""
    if pattern is None:
        return None
    p = [[pattern[0], pattern[1]], [pattern[2], pattern[3]]]
    if dx % 2:
        p = [[r[1], r[0]] for r in p]
    if dy % 2:
        p = [p[1], p[0]]
    return p[0][0] + p[0][1] + p[1][0] + p[1][1]


@dataclass(frozen=True)
class Roi:
    """Region of interest in *binned* sensor pixels."""
    x: int
    y: int
    w: int
    h: int
    bin: int = 1

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    def moved(self, x: int, y: int) -> "Roi":
        return replace(self, x=x, y=y)


#: units of the "gain" control (ControlRange.unit), so auto exposure can step it in decibels
GAIN_DB10 = "0.1 dB"  # ZWO (and the simulator): one step is 0.1 dB
GAIN_PERCENT = "%"  # ToupTek family: 100 = unity, linear (200 = twice the signal)
#: decibels assumed across the whole range of a gain without a known unit (Player One, QHY, SVBONY, the fallbacks)
UNKNOWN_GAIN_SPAN_DB = 36.0


@dataclass(frozen=True)
class ControlRange:
    """One camera control. The names are shared by every driver, with these meanings:
    exposure (µs), gain (unit: GAIN_DB10, GAIN_PERCENT or the camera's own), offset (black level),
    wb_r / wb_b (white balance gains), bandwidth (USB bandwidth or speed, the camera's own scale),
    high_speed (0/1), temperature (read-only, 0.1 °C), gamma, flip."""
    name: str
    min: int
    max: int
    default: int
    writable: bool = True
    description: str = ""
    unit: str = ""
    curve_db: tuple[tuple[float, float], ...] = ()  # a gain measured on the camera: (value, dB), rising from min to max

    def clamp(self, value: float) -> int:
        return int(min(self.max, max(self.min, round(value))))

    # -- gain in decibels (auto exposure works in dB, whatever the camera's scale) ------------------------
    def to_db(self, value: float) -> float:
        if self.unit == GAIN_DB10:
            return value / 10.0
        if self.unit == GAIN_PERCENT:
            return 20.0 * math.log10(max(value, 1.0) / 100.0)
        if self.curve_db:
            return float(np.interp(value, *zip(*self.curve_db)))
        return (value - self.min) / max(1, self.max - self.min) * UNKNOWN_GAIN_SPAN_DB

    def from_db(self, db: float) -> float:
        if self.unit == GAIN_DB10:
            return db * 10.0
        if self.unit == GAIN_PERCENT:
            return 100.0 * 10 ** (db / 20.0)
        if self.curve_db:
            values, dbs = zip(*self.curve_db)
            return float(np.interp(db, dbs, values))
        return self.min + db / UNKNOWN_GAIN_SPAN_DB * (self.max - self.min)


#: what the program says of a camera with CameraInfo.usb_slow
USB_SLOW = ("a USB 3 camera, connected at USB 2 speed: large pictures come much more slowly. Push the plug in, or try "
            "another USB port or cable")


@dataclass(frozen=True)
class CameraInfo:
    name: str
    max_width: int
    max_height: int
    pixel_um: float
    is_color: bool
    bayer: str | None  # sensor bayer pattern at (0,0)
    bit_depth: int  # ADC bit depth
    bins: tuple[int, ...] = (1, 2)
    usb3: bool = True
    width_align: int = 8
    height_align: int = 2
    area_align: int = 1  # ASI120: w*h must be a multiple of 1024
    x_align: int = 2  # the ROI's start: even keeps the Bayer phase (ZWO's cameras want more)
    y_align: int = 2
    serial: str = ""  # the camera's serial number or other lasting id, "" if it has none
    usb_slow: bool = False  # a USB 3 camera on a USB 2 connection (only some makers' libraries tell)


@dataclass
class Frame:
    data: np.ndarray  # 2D raw (bayer or mono) uint8/uint16, or 3D BGR after debayer
    roi: Roi
    bayer: str | None
    timestamp: float  # UTC seconds since epoch
    seq: int
    exposure_us: int = 0
    gain: int = 0
    bit_depth: int = 8  # 8 or 16 (container)
    meta: dict = field(default_factory=dict)
    # False: it may have been taken before the last ROI move (change of exposure or gain), although it is labelled
    # with the new one: a video stream has some frames on their way (Camera.settle_frames). Fit to be looked at, not
    # to measure where something is on the sensor (how bright it is), or to be saved as taken with that exposure
    roi_sure: bool = True
    exposure_sure: bool = True

    @property
    def exposure_start(self) -> float:
        """Estimated UTC start of the exposure (timestamp is taken at frame delivery)."""
        return self.timestamp - self.exposure_us * 1e-6


class CameraError(OutsideError):
    pass


class Camera(ABC):
    """Abstract camera. Implementations must be thread-safe for control calls."""

    info: CameraInfo
    #: how many frames after a change may still have been taken before it (0: every frame's settings are known)
    settle_frames = 0
    #: the driver changed the exposure by itself: the window shows the camera's values again, and sets this back
    settings_changed = False

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._roi: Roi | None = None
        self._bit_depth = 8
        self._running = False
        self._reported_sensor: tuple[bool, str | None] | None = None  # (is_color, bayer) as the driver said

    # -- lifecycle -------------------------------------------------------
    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    # -- the sensor ------------------------------------------------------------
    def override_sensor(self, kind: str) -> None:
        """Read the frames as coming from a `kind` sensor ("mono" or a Bayer pattern at the sensor's (0, 0))
        instead of what the driver reports; "" goes back to the driver's. For drivers that report the sensor
        wrongly (an INDI camera without CCD_CFA, an ASCOM driver with wrong Bayer offsets). Call it after open():
        some drivers learn the sensor only then. Every driver takes the frames' Bayer phase from self.info, so
        this applies from the next frame on."""
        if kind and kind != "mono" and kind not in BAYER_PATTERNS:
            raise CameraError(f"unknown sensor kind {kind!r}")
        if self._reported_sensor is None:
            self._reported_sensor = (self.info.is_color, self.info.bayer)
        color, bayer = self._reported_sensor if not kind else (False, None) if kind == "mono" else (True, kind)
        if (color, bayer) != (self.info.is_color, self.info.bayer):
            self.info = replace(self.info, is_color=color, bayer=bayer)

    @property
    def reported_bayer(self) -> str | None:
        """The sensor's Bayer pattern as the driver reports it (None: mono), whatever override_sensor set."""
        return self.info.bayer if self._reported_sensor is None else self._reported_sensor[1]

    # -- controls ----------------------------------------------------------
    @abstractmethod
    def controls(self) -> dict[str, ControlRange]: ...

    @abstractmethod
    def get_control(self, name: str) -> int: ...

    @abstractmethod
    def set_control(self, name: str, value: int) -> None: ...

    # -- geometry ------------------------------------------------------------
    @property
    def roi(self) -> Roi:
        assert self._roi is not None
        return self._roi

    @property
    def bit_depth(self) -> int:
        return self._bit_depth

    def normalize_roi(self, roi: Roi) -> Roi:
        """Clamp/align an ROI to the camera's rules (even start, aligned size)."""
        info = self.info
        b = roi.bin if roi.bin in info.bins else 1
        maxw, maxh = info.max_width // b, info.max_height // b
        w = max(info.width_align, min(maxw, roi.w) // info.width_align * info.width_align)
        h = max(info.height_align, min(maxh, roi.h) // info.height_align * info.height_align)
        if info.area_align > 1:
            while (w * h) % info.area_align and h > info.height_align:
                h -= info.height_align
        return Roi(self._aligned(roi.x, maxw - w, info.x_align), self._aligned(roi.y, maxh - h, info.y_align), w, h, b)

    @staticmethod
    def _aligned(start: float, last: int, step: int) -> int:
        """The multiple of `step` nearest to `start` (of two, the lower one), from 0 to `last`. Always rounding down
        would put an area with steps of 16 beside the object it follows."""
        v = (int(np.clip(start, 0, last)) + (step - 1) // 2) // step
        return min(v, last // step) * step

    def full_roi(self, bin: int = 1) -> Roi:
        return self.normalize_roi(Roi(0, 0, self.info.max_width // bin, self.info.max_height // bin, bin))

    def centered_roi(self, w: int, h: int, cx: float | None = None, cy: float | None = None, bin: int = 1) -> Roi:
        maxw, maxh = self.info.max_width // bin, self.info.max_height // bin
        cx = maxw / 2 if cx is None else cx
        cy = maxh / 2 if cy is None else cy
        return self.normalize_roi(Roi(int(cx - w / 2), int(cy - h / 2), w, h, bin))

    @abstractmethod
    def set_roi(self, roi: Roi, bit_depth: int = 8) -> Roi:
        """Apply ROI (restarting the stream if needed). Returns the normalized ROI."""

    @abstractmethod
    def move_roi(self, x: int, y: int) -> Roi:
        """Move the ROI start while streaming. Returns the ROI actually applied."""

    # -- streaming -------------------------------------------------------
    @abstractmethod
    def start(self) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @property
    def running(self) -> bool:
        return self._running

    @abstractmethod
    def read_frame(self, timeout_ms: int = 1000) -> Frame | None:
        """The next frame; None when there is none within timeout_ms. A long exposure goes on meanwhile: ask again."""

    def dropped_frames(self) -> int:
        return 0

    def pixel_scale(self, focal_mm: float) -> float:
        """Arcsec per (binned) pixel."""
        b = self._roi.bin if self._roi else 1
        return 206.265 * self.info.pixel_um * b / focal_mm


class FrameQueue:
    """Frames handed over by a camera's own thread or callback (ToupTek, the ASCOM / Alpaca / INDI cameras),
    waiting for read_frame. Keeps the newest few; older ones count as dropped."""

    def __init__(self, depth: int = 4) -> None:
        self._q: collections.deque[Frame] = collections.deque()
        self._depth = depth
        self._cond = threading.Condition()
        self.dropped = 0
        self.error: Exception | None = None  # raised by the next get(): the camera stopped working

    def put(self, f: Frame) -> None:
        with self._cond:
            self._q.append(f)
            while len(self._q) > self._depth:
                self._q.popleft()
                self.dropped += 1
            self._cond.notify_all()

    def fail(self, e: Exception) -> None:
        with self._cond:
            self.error = e
            self._cond.notify_all()

    def get(self, timeout_s: float) -> Frame | None:
        end = time.monotonic() + timeout_s
        with self._cond:
            while not self._q:
                if self.error is not None:
                    e, self.error = self.error, None
                    raise e
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)
            return self._q.popleft()

    def clear(self) -> None:
        with self._cond:
            self._q.clear()
            self.error = None
