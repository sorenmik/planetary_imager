"""Camera abstraction shared by the ZWO driver and the simulator."""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace

import numpy as np

BAYER_PATTERNS = ("RGGB", "BGGR", "GRBG", "GBRG")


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


@dataclass(frozen=True)
class ControlRange:
    name: str
    min: int
    max: int
    default: int
    writable: bool = True
    auto_supported: bool = False
    description: str = ""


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

    @property
    def exposure_start(self) -> float:
        """Estimated UTC start of the exposure (timestamp is taken at frame delivery)."""
        return self.timestamp - self.exposure_us * 1e-6

    @property
    def is_rgb(self) -> bool:
        return self.data.ndim == 3


class CameraError(RuntimeError):
    pass


class Camera(ABC):
    """Abstract camera. Implementations must be thread-safe for control calls."""

    info: CameraInfo

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._roi: Roi | None = None
        self._bit_depth = 8
        self._running = False

    # -- lifecycle -------------------------------------------------------
    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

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
        x = int(np.clip(roi.x, 0, maxw - w)) & ~1
        y = int(np.clip(roi.y, 0, maxh - h)) & ~1
        return Roi(x, y, w, h, b)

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
    def read_frame(self, timeout_ms: int = 1000) -> Frame | None: ...

    def dropped_frames(self) -> int:
        return 0

    def pixel_scale(self, focal_mm: float) -> float:
        """Arcsec per (binned) pixel."""
        b = self._roi.bin if self._roi else 1
        return 206.265 * self.info.pixel_um * b / focal_mm
