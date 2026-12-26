"""Capture engine: acquisition thread, stabiliser, frame taps, and the look-back frames a recording starts with (the
recording itself: ``recording``)."""
from __future__ import annotations

import collections
import itertools
import logging
import math
import queue
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from typing import Callable

import numpy as np

from ..hardware.camera import Camera, Frame, Roi
from ..imaging.seeing import STALE_S, SeeingMonitor, SeeingReading
from .recording import Recording, RecordResult, RecordSpec
from .stabilizer import Stabilizer

log = logging.getLogger(__name__)

LOOKBACK_MAX_BYTES = 512 * 1024 * 1024  # the look-back buffer never holds more than this


# one wait for the next frame: a new image size, Record or Disconnect waits this long at most, not for the end of a
# long exposure (which goes on)
READ_WAIT_MS = 100
SILENT_AFTER_S = 3.0  # no frame for this long: say so (later for long exposures or a slow camera, see _check_silence)
STALLED_AFTER_S = 10.0  # ... and for this long: the recording ends, so that its file is finished


class FrameTap:
    """A bounded per-consumer queue of processed frames."""

    def __init__(self, maxlen: int = 8) -> None:
        self._q: collections.deque[Frame] = collections.deque(maxlen=maxlen)
        self._cv = threading.Condition()

    def push(self, f: Frame) -> None:
        with self._cv:
            self._q.append(f)
            self._cv.notify_all()

    def get(self, timeout: float = 2.0) -> Frame | None:
        with self._cv:
            if not self._q and not self._cv.wait_for(lambda: bool(self._q), timeout):
                return None
            return self._q.popleft()

    def clear(self) -> None:
        with self._cv:
            self._q.clear()

    def frames(self, n: int, timeout: float = 10.0, since: float | None = None) -> list[Frame]:
        """Next n frames; with ``since`` (UTC) only frames whose exposure started after it, and whose ROI and
        exposure are known."""
        out: list[Frame] = []
        t_end = time.monotonic() + timeout
        while len(out) < n and time.monotonic() < t_end:
            f = self.get(max(0.01, t_end - time.monotonic()))
            if f is not None and (since is None
                                  or f.exposure_start >= since and f.roi_sure and f.exposure_sure):
                out.append(f)
        return out


class CaptureEngine:
    def __init__(self, camera: Camera, stabilizer: Stabilizer | None = None) -> None:
        self.camera = camera
        self.stabilizer = stabilizer or Stabilizer()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._latest: Frame | None = None
        self._latest_raw: Frame | None = None
        self._latest_lock = threading.Lock()
        self._taps: list[FrameTap] = []
        self._calls: queue.Queue = queue.Queue()
        self._new_object = False  # see new_object()
        self._rec: Recording | None = None
        self._rec_lock = threading.Lock()
        self.recordings = 0  # of the object, started so far (the window remembers what each was taken with)
        self.fps = 0.0
        self.frames = 0
        self._last_frame_t: float | None = None
        self.last_result: RecordResult | None = None
        self.last_light: tuple[RecordSpec, RecordResult] | None = None  # the last recording of an object: no flat, no dark
        self.error: str | None = None  # why the camera's last read failed
        self.silent_s = 0.0  # no frame for this long although one was due (0: all is well)
        self._interval_s = 0.0  # between the last two frames
        self._wait_from = 0.0  # when the first frame was asked for (monotonic)
        # the planet's centre in every frame, for the seeing reading (imaging.seeing)
        self.seeing = SeeingMonitor()
        # the look-back buffer: the last lookback_s seconds of frames while not recording (0: off), at most
        # LOOKBACK_MAX_BYTES; touched only by the acquisition thread
        self.lookback_s = 0.0
        self._lookback: collections.deque[Frame] = collections.deque()
        self._lookback_bytes = 0
        self._lookback_span = 0.0

    # -- thread control --------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self.camera.start()
        self._stop.clear()
        self._last_frame_t, self._wait_from, self._interval_s = None, time.monotonic(), 0.0
        self.silent_s, self.error = 0.0, None
        self._thread = threading.Thread(target=self._acquire_loop, name="acquire", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.stop_recording()
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None
        try:
            self.camera.stop()
        except Exception:  # noqa: BLE001
            log.exception("camera stop")

    def call(self, fn: Callable, *args, **kw):
        """Run fn in the acquisition thread between frames (or directly if not running)."""
        if not self.running or threading.current_thread() is self._thread:
            return fn(*args, **kw)
        fut: Future = Future()
        self._calls.put((fut, fn, args, kw))
        return fut.result(timeout=10)

    # -- camera helpers ----------------------------------------------------------
    def set_control(self, name: str, value: int) -> None:
        self.camera.set_control(name, value)

    def set_roi(self, roi: Roi, bit_depth: int | None = None) -> Roi:
        if self.recording:
            raise RuntimeError("cannot change ROI while recording")
        bd = self.camera.bit_depth if bit_depth is None else bit_depth
        return self.call(self._set_roi_now, roi, bd)

    def new_object(self) -> None:
        """The pictures show another object from now on: forget where the last one was (before the next frame is
        read; this does not wait for it)."""
        self._new_object = True

    def _set_roi_now(self, roi: Roi, bd: int) -> Roi:
        was = self.camera.running
        if was:
            self.camera.stop()
        r = self.camera.set_roi(roi, bd)
        if was:
            self.camera.start()
        self.stabilizer.reset()
        self.seeing.clear()
        self._clear_lookback()
        return r

    # -- taps / preview ------------------------------------------------------------
    def add_tap(self, maxlen: int = 8) -> FrameTap:
        t = FrameTap(maxlen)
        self._taps.append(t)
        return t

    def remove_tap(self, tap: FrameTap) -> None:
        if tap in self._taps:
            self._taps.remove(tap)

    def latest(self) -> Frame | None:
        """Newest frame as recorded (software-cropped when stabilising)."""
        with self._latest_lock:
            return self._latest

    def latest_pair(self) -> tuple[Frame | None, Frame | None]:
        """(recorded frame, full frame read from the sensor) of the newest frame; identical without cropping."""
        with self._latest_lock:
            return self._latest, self._latest_raw

    # -- recording -------------------------------------------------------------------
    @property
    def recording(self) -> bool:
        """True from start_recording until the SER file is finalised."""
        return self._rec is not None

    def record_status(self) -> dict:
        r = self._rec
        if r is None:
            return {}
        el = (r.last_t - r.first_t) if r.first_t and r.last_t else 0.0
        return {"frames": r.enqueued, "dropped": r.dropped, "elapsed": el, "queue": r.q.qsize() / r.q.maxsize,
                "segments": list(r.saved), "bytes": r.enqueued * r.frame_bytes, "before": r.before_s,
                "start": r.first_t,
                "in_file": r.last_t - r.cut_t if el else 0.0, "ending": r.stopping, "spec": r.spec}

    def start_recording(self, spec: RecordSpec, on_done: Callable[[RecordResult], None] | None = None) -> None:
        with self._rec_lock:
            if self._rec is not None:
                raise RuntimeError("already recording")
            roi = self.camera.roi
            w, h = self.stabilizer.output_size(roi)
            bpp = 2 if self.camera.bit_depth > 8 else 1
            rgb = spec.debayer and self.camera.info.bayer is not None  # a mono camera has nothing to debayer
            rec = Recording(spec, self.camera, w * h * bpp * (3 if rgb else 1))
            th = threading.Thread(target=self._write_recording, args=(rec, on_done), name="ser-writer", daemon=True)
            self._rec = rec
            th.start()
        # in the acquisition thread, between two frames: the look-back frames go first, in order, and the next
        # frame read follows them, so none is lost or written twice
        try:
            self.call(self._begin, rec)
        except Exception:
            rec.end()
            raise
        if spec.kind == "light":
            self.recordings += 1

    def _begin(self, rec: Recording) -> None:
        lb = self._lookback
        self._clear_lookback()
        rec.begin()
        s = rec.spec
        if s.lookback_s > 0 and lb:
            # at most half of a short capture: else it would end at once, with nothing from after Record
            since = lb[-1].timestamp - min(s.lookback_s, s.max_seconds / 2 if s.max_seconds else math.inf)
            keep = list(itertools.takewhile(lambda f: f.timestamp >= since, reversed(lb)))
            if s.max_frames:
                del keep[s.max_frames // 2:]
            if keep:
                rec.before_s = keep[0].timestamp - keep[-1].timestamp
            for f in reversed(keep):
                self._enqueue(f)

    @staticmethod
    def _frame_bytes(f: Frame) -> int:
        """Memory a frame keeps (a view keeps the whole array it was cut from)."""
        base = f.data.base if isinstance(f.data.base, np.ndarray) else f.data
        return int(base.nbytes)

    def _clear_lookback(self) -> None:
        self._lookback = collections.deque()
        self._lookback_bytes = 0
        self._lookback_span = 0.0

    def _keep_for_lookback(self, f: Frame) -> None:
        rec = self._rec
        if self.lookback_s <= 0 or (rec is not None and rec.open):
            if self._lookback:
                self._clear_lookback()
            return
        if self._lookback and _taken_with(self._lookback[-1]) != _taken_with(f):
            self._clear_lookback()  # (one file, one image size, exposure and gain)
        lb = self._lookback
        lb.append(_light(f))
        self._lookback_bytes += self._frame_bytes(f)
        while lb and (lb[0].timestamp < f.timestamp - self.lookback_s or self._lookback_bytes > LOOKBACK_MAX_BYTES):
            self._lookback_bytes -= self._frame_bytes(lb.popleft())
        self._lookback_span = lb[-1].timestamp - lb[0].timestamp if lb else 0.0

    @property
    def frame_interval_s(self) -> float:
        """The time between the last two frames."""
        return self._interval_s

    def lookback_status(self) -> tuple[float, int]:
        """(seconds, bytes) the look-back buffer holds now (numbers kept by the acquisition thread). Since the last change
        of image size, exposure or gain, and since the last recording."""
        return self._lookback_span, self._lookback_bytes

    def seeing_now(self, scale_arcsec_px: float | None, aperture_mm: float) -> SeeingReading | None:
        """The seeing of the last seconds. None while the newest frames show no planet (clouds) or no frames come: the
        centres kept are old then, and good seeing would stay on the screen for ever."""
        f, t = self.latest(), self._last_frame_t
        if f is None or t is None or not self.running or time.monotonic() - t > STALE_S:
            return None
        return self.seeing.reading(scale_arcsec_px, aperture_mm, f.exposure_us * 1e-6, now=f.timestamp)

    def stop_recording(self, wait: bool = True) -> RecordResult | None:
        rec = self._rec
        if rec is None:
            return None
        rec.end()
        if wait:
            rec.done.wait(timeout=60)
        return rec.result

    def _enqueue(self, f: Frame) -> None:
        rec = self._rec
        if rec is not None:
            rec.take(_light(f))

    def _write_recording(self, rec: Recording, on_done: Callable[[RecordResult], None] | None) -> None:
        """The writer thread."""
        rec.result = self.last_result = rec.write()
        if rec.spec.kind == "light" and rec.result.taken is not None:
            self.last_light = rec.spec, rec.result
        with self._rec_lock:
            if self._rec is rec:
                self._rec = None
        rec.done.set()
        if on_done:
            try:
                on_done(rec.result)
            except Exception:  # noqa: BLE001
                log.exception("record callback")

    # -- acquisition -----------------------------------------------------------------
    def _check_silence(self) -> None:
        """The camera sends nothing (unplugged, stalled): show it, and later end a running recording."""
        since = time.monotonic() - (self._last_frame_t or self._wait_from)
        if since < SILENT_AFTER_S:
            return
        exposure = self._latest_raw.exposure_us if self._latest_raw is not None else 0
        try:
            exposure = max(exposure, self.camera.get_control("exposure"))
        except Exception:  # noqa: BLE001
            pass
        # (two exposures and the reading, or several times what a frame took until now: ASCOM cameras are slow)
        limit = max(SILENT_AFTER_S, 2e-6 * exposure + 2.0, 4 * self._interval_s)
        if since < limit:
            return
        self.silent_s, self.fps = since, 0.0
        rec = self._rec
        if rec is not None and rec.open and not rec.stopping and since > max(STALLED_AFTER_S, 2 * limit):
            rec.end(f"no pictures from the camera for {since:.0f} s")

    def _acquire_loop(self) -> None:
        while not self._stop.is_set():
            while not self._calls.empty():
                fut, fn, args, kw = self._calls.get_nowait()
                try:
                    fut.set_result(fn(*args, **kw))
                except Exception as e:  # noqa: BLE001
                    fut.set_exception(e)
            if self._new_object:
                self._new_object = False
                self.stabilizer.reset()
                self.seeing.clear()
            try:
                f = self.camera.read_frame(timeout_ms=READ_WAIT_MS)
            except Exception as e:  # noqa: BLE001
                if str(e) != self.error:  # (once, not 5 times a second while the camera is unplugged)
                    log.exception("read_frame")
                self.error = str(e)
                self._check_silence()
                time.sleep(0.2)
                continue
            if f is None:
                self._check_silence()
                continue
            self.silent_s, self.error = 0.0, None
            now = time.monotonic()
            if self._last_frame_t is not None:
                dt = self._interval_s = now - self._last_frame_t
                if dt > 0:
                    self.fps = 0.9 * self.fps + 0.1 / dt if self.fps else 1 / dt
            self._last_frame_t = now
            self.frames += 1
            raw = f
            try:
                f = self.stabilizer.process(f, self.camera)
            except Exception:  # noqa: BLE001
                log.exception("stabilizer")
            if "object" in f.meta and f.roi_sure:  # (else the planet seems to jump by as much as the ROI moved)
                self.seeing.add(f.timestamp, *f.meta["object"])
            if f.exposure_sure:  # (else a file would begin with frames of another exposure than it says)
                self._enqueue(f)
                self._keep_for_lookback(f)
            with self._latest_lock:
                self._latest = f
                self._latest_raw = raw
            for t in list(self._taps):
                t.push(f)
        # flush pending calls so callers never hang
        while not self._calls.empty():
            fut, fn, args, kw = self._calls.get_nowait()
            try:
                fut.set_result(fn(*args, **kw))
            except Exception as e:  # noqa: BLE001
                fut.set_exception(e)


def _taken_with(f: Frame) -> tuple:
    """What must stay the same within one file."""
    return f.data.shape, f.data.dtype, f.bayer, f.exposure_us, f.gain


def _light(f: Frame) -> Frame:
    """The frame without the small copy for the surface match in its meta, which would keep the whole sensor frame in
    memory for as long as the frame waits (in the look-back or the record queue)."""
    meta = dict(f.meta)  # (copied in one go: other threads add to it)
    meta.pop("small_luma", None)
    return replace(f, meta=meta)
