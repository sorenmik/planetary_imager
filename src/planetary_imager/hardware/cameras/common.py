"""What the drivers of the makers' video SDKs share. ZWO, Player One, SVBONY and QHY (live mode) all work the same
way: set the ROI and format while stopped, start the stream, pull frames with a timeout. ``PullVideoCamera`` does
that once; a driver only maps its SDK's calls (the ``_sdk_*`` methods)."""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from contextlib import contextmanager

import numpy as np

from ...notices import tell
from ..camera import Camera, CameraError, ControlRange, Frame, FrameQueue, Roi, shift_bayer

log = logging.getLogger(__name__)


READ_SLICE_MS = 100  # the SDK is asked for a frame for this long at a time: stop and close wait no longer
STOP_WAIT_S = 2.5  # a read that has not ended by then: the SDK hangs (longer than hangs_after_s and a new start)
HANG_TRIES = 3  # so often in a row the exposure is changed a little after a hanging read, then the camera is given up


class PullVideoCamera(Camera):
    """A camera whose SDK hands over the next frame when asked (with a timeout).

    The SDKs do not say what a frame was taken with. After a change, the frame being exposed and those waiting in the
    SDK and in the camera still have the old settings: the next ``settle_frames`` are marked as unsure
    (``Frame.roi_sure``, ``exposure_sure``). ``--camera-probe`` counts how many it really are."""

    settle_frames = 4
    #: A read is asked to wait READ_SLICE_MS. One that lasts this many seconds hangs, and the stream is stopped under
    #: it (see _watch_reads). Only for an SDK that was seen to stand that; None: a hanging read is left alone
    hangs_after_s: float | None = None

    def __init__(self) -> None:
        super().__init__()
        self._reading_since: float | None = None  # when the SDK was asked for a frame (monotonic), None between reads
        self._hung = False  # the stream was stopped under a read
        self._hangs = 0  # in a row, without a frame in between
        self._hung_at = 0  # the exposure at the first of them
        self._watch_lock = threading.Lock()  # the watcher stops the stream only under the very read that hangs
        self._watch_end: threading.Event | None = None
        self._roi_from = self._setting_from = 0  # the frames after this one (their seq) are sure again
        self._read_lock = threading.RLock()  # held during a read; taken before _lock, never after it
        self._read_break: list[None] = []  # an entry for each call that waits for the read to end
        self._caps: dict[str, ControlRange] = {}
        self._cache: dict[str, int] = {}  # exposure and gain as last set (for the frames' metadata)
        self._seq = 0
        self._open = False

    # -- what a driver supplies ---------------------------------------------------------------
    def _sdk_open(self) -> dict[str, ControlRange]:
        """Open the camera; return its controls (only those the app uses, by the shared names)."""
        raise NotImplementedError

    def _sdk_close(self) -> None:
        raise NotImplementedError

    def _sdk_get(self, name: str) -> int:
        raise NotImplementedError

    def _sdk_set(self, name: str, value: int) -> None:
        raise NotImplementedError

    def _sdk_format(self, roi: Roi, bit_depth: int) -> None:
        """Size, binning and pixel format (the stream is stopped)."""
        raise NotImplementedError

    def _sdk_start_pos(self, x: int, y: int) -> tuple[int, int] | None:
        """The ROI's start (binned pixels). May raise while streaming: the stream is then restarted.
        Returns where the camera really put it, when the SDK tells (it may round); None: where it was asked for."""
        raise NotImplementedError

    def _sdk_start(self) -> None:
        raise NotImplementedError

    def _sdk_stop(self) -> None:
        raise NotImplementedError

    def _sdk_read(self, buf: np.ndarray, wait_ms: int) -> bool:
        """Fill buf with the next frame; False when none came in wait_ms (the exposure goes on: asked again)."""
        raise NotImplementedError

    def _sdk_dropped(self) -> int:
        return 0

    #: start the stream again after a live ROI move is refused (some SDKs need a stop for any move)
    live_move = True

    @contextmanager
    def _between_reads(self):
        """Inside, no other thread is reading a frame. The SDKs' streams must not be stopped, nor their cameras
        closed, in the middle of a read: that can take the program down. A read going on is told to end."""
        self._read_break.append(None)
        try:
            free = self._read_lock.acquire(timeout=STOP_WAIT_S)
        finally:
            self._read_break.pop()
        if not free:
            raise CameraError(f"{self.info.name} does not answer: it is left as it is. Unplug it, and start the "
                              "program again if that does not help")
        try:
            yield
        finally:
            self._read_lock.release()

    def _place(self, roi: Roi) -> Roi:
        """Put the ROI's start there; returns the ROI the camera really reads."""
        at = self._sdk_start_pos(roi.x, roi.y)
        if at is None or at == (roi.x, roi.y):
            return roi
        log.info("%s: ROI start (%d, %d) asked, (%d, %d) taken", self.info.name, roi.x, roi.y, *at)
        return roi.moved(*at)

    # -- the Camera API ------------------------------------------------------------------------
    def open(self) -> None:
        with self._between_reads(), self._lock:
            self._caps = self._sdk_open()
            self._open = True
            for name in ("exposure", "gain"):
                if name in self._caps:
                    self._cache[name] = self._sdk_get(name)
            self.set_roi(self.centered_roi(640, 480), 8)

    def close(self) -> None:
        with self._between_reads(), self._lock:
            if self._running:
                self.stop()
            if self._open:
                self._sdk_close()
            self._open = False

    def controls(self) -> dict[str, ControlRange]:
        return dict(self._caps)

    def get_control(self, name: str) -> int:
        if name not in self._caps:
            raise CameraError(f"control {name} not available")
        with self._lock:
            return int(self._sdk_get(name))

    def set_control(self, name: str, value: int) -> None:
        c = self._caps.get(name)
        if c is None or not c.writable:
            raise CameraError(f"control {name} not available")
        v = c.clamp(value)
        with self._lock:
            self._sdk_set(name, v)
            if self._running and name in ("exposure", "gain") and v != self._cache.get(name):
                self._setting_from = self._seq + self.settle_frames
            self._cache[name] = v

    def set_roi(self, roi: Roi, bit_depth: int = 8) -> Roi:
        roi = self.normalize_roi(roi)
        with self._between_reads(), self._lock:
            was = self._running
            if was:
                self.stop()
            self._sdk_format(roi, 16 if bit_depth > 8 else 8)
            self._roi = roi = self._place(roi)
            self._bit_depth = 16 if bit_depth > 8 else 8
            if was:
                self.start()
            return roi

    def move_roi(self, x: int, y: int) -> Roi:
        new = self.normalize_roi(self._roi.moved(x, y))
        with self._between_reads(), self._lock:
            moved = False
            if self.live_move or not self._running:
                try:
                    new = self._place(new)
                    moved = True
                except Exception as e:  # noqa: BLE001 - the SDK refuses while streaming
                    log.info("live ROI move refused (%s), restarting the stream", e)
            if not moved:
                was = self._running
                if was:
                    self.stop()
                new = self._place(new)
                if was:
                    self.start()
            elif self._running and new != self._roi:
                self._roi_from = self._seq + self.settle_frames
            self._roi = new
            return new

    def start(self) -> None:
        with self._between_reads(), self._lock:
            self._sdk_start()
            self._roi_from = self._setting_from = self._seq  # (nothing is on its way)
            self._running = True
            if self.hangs_after_s is not None and self._watch_end is None:
                self._watch_end = threading.Event()
                threading.Thread(target=self._watch_reads, args=(self._watch_end, self.hangs_after_s),
                                 name="camera watch", daemon=True).start()

    def stop(self) -> None:
        with self._between_reads(), self._lock:
            if self._running:
                self._sdk_stop()
            self._running = False
            if self._watch_end is not None:
                self._watch_end.set()
                self._watch_end = None

    # -- a read that hangs ----------------------------------------------------------------------
    def _watch_reads(self, end: threading.Event, after_s: float) -> None:
        """(a thread of its own while the stream runs) Stops the stream under a read that does not come back: that
        ends the read. The reading thread then starts the stream again."""
        while not end.wait(0.1):
            since = self._reading_since
            if since is None or time.monotonic() - since < after_s:
                continue
            with self._watch_lock:
                if self._reading_since != since:
                    continue  # (it came back just now)
                self._hung = True
                try:
                    self._sdk_stop()
                except Exception:  # noqa: BLE001
                    log.exception("stopping the stream under a read that hangs")
            end.wait(1.0)  # (it did not help: once more)

    def _read(self, buf: np.ndarray, wait_ms: int) -> bool | None:
        """_sdk_read, watched. None: it hung, and the stream was started again with a slightly longer exposure."""
        got, error = False, None
        self._reading_since = time.monotonic()
        try:
            got = self._sdk_read(buf, wait_ms)
        except Exception as e:  # noqa: BLE001 - raised below, unless the stop under the read caused it
            error = e
        self._reading_since = None
        with self._watch_lock:  # (not before the watcher's stop is over)
            hung, self._hung = self._hung, False
        if hung:
            self._start_after_hang()
            return None
        if error is not None:
            raise error
        if got and self._hangs:
            self._hangs = 0
            self.settings_changed = True
            tell(f"{self.info.name} hung at {self._hung_at / 1000:g} ms exposure (a fault in its maker's library). The "
                 f"exposure is now {self._cache.get('exposure', 0) / 1000:g} ms, and the pictures come again")
        return got

    def _start_after_hang(self) -> None:
        """The same exposure would hang again at once (measured), one a little longer does not."""
        with self._lock:
            old = new = self._cache.get("exposure", 0)
            if not self._hangs:
                self._hung_at = old
            self._hangs += 1
            if self._hangs <= HANG_TRIES and "exposure" in self._caps:
                new = self._caps["exposure"].clamp(old * (1 + 0.01 * 3 ** (self._hangs - 1)))  # 1, 3, 9 %
                self._sdk_set("exposure", new)
                self._cache["exposure"] = new
            self._sdk_start()
            self._roi_from = self._setting_from = self._seq
        log.warning("%s: no answer from its library at %d µs; stopped, started again at %d µs", self.info.name, old, new)
        if self._hangs > HANG_TRIES:
            raise CameraError(f"{self.info.name}: its library hangs, also with other exposures")

    def dropped_frames(self) -> int:
        try:
            return self._sdk_dropped()
        except Exception:  # noqa: BLE001
            return 0

    def read_frame(self, timeout_ms: int = 1000) -> Frame | None:
        if not self._running or self._read_break:
            time.sleep(0.01)  # (also lets the call that waits have its turn)
            return None
        end = time.monotonic() + timeout_ms / 1000
        with self._read_lock:
            if not self._running:
                return None
            with self._lock:
                r, bd = self._roi, self._bit_depth
                exp, gain = self._cache.get("exposure", 0), self._cache.get("gain", 0)
                roi_from, setting_from = self._roi_from, self._setting_from
            buf = np.empty(r.w * r.h * (2 if bd == 16 else 1), np.uint8)
            while not (got := self._read(buf, max(1, min(READ_SLICE_MS, round((end - time.monotonic()) * 1000))))):
                if got is None or self._read_break or time.monotonic() >= end:
                    return None  # (after a hang the exposure is not exp any more)
        data = buf.view("<u2" if bd == 16 else np.uint8).reshape(r.h, r.w)
        self._seq += 1
        # (a change during the read is not in the label, nor in the frame: that one had begun)
        return Frame(data, r, shift_bayer(self.info.bayer, r.x * r.bin, r.y * r.bin), time.time(), self._seq, exp,
                     gain, bd, roi_sure=self._seq > roi_from, exposure_sure=self._seq > setting_from)


class ExposureLoopCamera(Camera):
    """A camera that takes single exposures (the ASCOM, Alpaca and INDI cameras): a thread of its own exposes one
    frame after the other with the ROI of the moment and queues them for read_frame. A driver supplies the
    ``_dev_*`` methods and ``_expose``; the exposure time is kept here and given to each exposure."""

    def __init__(self) -> None:
        super().__init__()
        self._caps: dict[str, ControlRange] = {}
        self._exposure_us = 10_000
        self._gain = 0
        self._queue = FrameQueue(2)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._seq = 0

    # -- what a driver supplies ---------------------------------------------------------------
    def _dev_open(self) -> dict[str, ControlRange]:
        """Connect; set self.info; return the controls other than exposure, plus "exposure" with its range."""
        raise NotImplementedError

    def _dev_close(self) -> None:
        raise NotImplementedError

    def _dev_get(self, name: str) -> int:
        raise NotImplementedError

    def _dev_set(self, name: str, value: int) -> None:
        raise NotImplementedError

    def _expose(self, roi: Roi, exposure_us: int, stop: threading.Event) -> np.ndarray | None:
        """One exposure of roi: (h, w) uint16 with the ADC's bits at the top; None when stopped meanwhile."""
        raise NotImplementedError

    # -- the Camera API ------------------------------------------------------------------------
    def open(self) -> None:
        with self._lock:
            self._caps = self._dev_open()
            e = self._caps["exposure"]
            self._exposure_us = e.clamp(e.default or 10_000)
            if "gain" in self._caps:
                self._gain = self._dev_get("gain")
            self.set_roi(self.centered_roi(640, 480), 8)

    def close(self) -> None:
        self.stop()
        with self._lock:
            self._dev_close()

    def controls(self) -> dict[str, ControlRange]:
        return dict(self._caps)

    def get_control(self, name: str) -> int:
        if name not in self._caps:
            raise CameraError(f"control {name} not available")
        if name == "exposure":
            return self._exposure_us
        with self._lock:
            return int(self._dev_get(name))

    def set_control(self, name: str, value: int) -> None:
        c = self._caps.get(name)
        if c is None or not c.writable:
            raise CameraError(f"control {name} not available")
        v = c.clamp(value)
        if name == "exposure":
            self._exposure_us = v
            return
        with self._lock:
            self._dev_set(name, v)
            if name == "gain":
                self._gain = v

    def set_roi(self, roi: Roi, bit_depth: int = 8) -> Roi:
        roi = self.normalize_roi(roi)
        with self._lock:
            self._roi = roi
            self._bit_depth = 16 if bit_depth > 8 else 8
            self._queue.clear()
        return roi

    def move_roi(self, x: int, y: int) -> Roi:
        return self.set_roi(self._roi.moved(x, y), self._bit_depth)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if self._stop_event.is_set():
                    raise CameraError(f"{self.info.name} is still busy with the last exposure")
                return
            self._stop_event.clear()
            self._queue.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name=f"exposures-{self.info.name}")
            self._running = True
            self._thread.start()

    def stop(self) -> None:
        t = self._thread
        self._stop_event.set()
        self._running = False
        if t is not None:
            t.join(10.0)
            if t.is_alive():  # in the middle of a call to the driver: the camera is not closed under it
                raise CameraError(f"{self.info.name} does not answer: it is left as it is")
        self._thread = None

    def dropped_frames(self) -> int:
        return self._queue.dropped

    def read_frame(self, timeout_ms: int = 1000) -> Frame | None:
        if not self._running:
            time.sleep(0.01)
            return None
        return self._queue.get(timeout_ms / 1000)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                roi, bd, exp, gain = self._roi, self._bit_depth, self._exposure_us, self._gain
            try:
                data = self._expose(roi, exp, self._stop_event)
            except Exception as e:  # noqa: BLE001 - reported by the next read_frame
                log.warning("%s: exposure failed: %s", self.info.name, e)
                self._queue.fail(e if isinstance(e, CameraError) else CameraError(str(e)))
                self._stop_event.wait(1.0)
                continue
            if data is None or data.shape != (roi.h, roi.w):
                continue
            if bd == 8:
                data = (data >> 8).astype(np.uint8)
            self._seq += 1
            self._queue.put(Frame(data, roi, shift_bayer(self.info.bayer, roi.x * roi.bin, roi.y * roi.bin),
                                  time.time(), self._seq, exp, gain, bd))


def to_top_bits(image: np.ndarray, max_adu: int) -> np.ndarray:
    """Pixel values 0…max_adu as uint16 with their bits at the top (a 12-bit 4095 becomes 65520)."""
    bits = max(1, min(16, int(max_adu).bit_length()))
    img = np.clip(image, 0, (1 << bits) - 1).astype(np.uint16)
    return img << (16 - bits) if bits < 16 else img


class Align16:
    """Puts 16-bit frames into the shared form: the ADC's bits at the top (a 12-bit camera gives multiples of 16).
    Some SDKs send them right-aligned (0…4095) or switch between versions; the first frame with any signal tells
    which: right-aligned data has values in the low bits that left-aligned data never has."""

    def __init__(self, bits: int, name: str = "") -> None:
        self.bits = bits
        self.name = name
        self.shift: int | None = 0 if bits >= 16 else None

    def reset(self) -> None:
        self.shift = 0 if self.bits >= 16 else None

    def apply(self, src: np.ndarray, dst: np.ndarray) -> None:
        if self.shift is None and src.any():
            low = (1 << (16 - self.bits)) - 1
            self.shift = 16 - self.bits if (src & low).any() else 0
            log.info("%s: 16-bit data is %s-aligned", self.name, "right" if self.shift else "left")
        if self.shift:
            np.left_shift(src, self.shift, out=dst)
        elif dst is not src:
            dst[:] = src


def pointer(buf: np.ndarray):
    """buf's memory as the unsigned char * the SDKs take. (Not buf.ctypes.data_as: its pointer points at itself in a circle,
    so every picture stayed in memory until the next garbage collection, and made it run on the camera thread.)"""
    return ctypes.byref(ctypes.c_ubyte.from_buffer(buf))


def text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace").strip()
