"""Capture engine: acquisition thread, stabiliser, frame taps and the SER writer thread."""
from __future__ import annotations

import collections
import itertools
import logging
import queue
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

import numpy as np

from .. import __version__
from ..hardware.camera import Camera, Frame, Roi
from ..imaging.debayer import debayer
from ..imaging.seeing import SeeingMonitor
from ..imaging.ser import SerWriter
from ..notices import tell
from .frame_log import FrameLog, frame_values
from .naming import capture_dir, unique, winjupos_stem, write_sidecar
from .stabilizer import Stabilizer

log = logging.getLogger(__name__)

LOOKBACK_MAX_BYTES = 512 * 1024 * 1024  # the look-back buffer never holds more than this


@dataclass
class RecordSpec:
    out_dir: str = "captures"
    target: str = "Jupiter"
    tag: str = ""
    max_frames: int | None = 1000
    max_seconds: float | None = None
    debayer: bool = False
    observer: str = ""
    telescope: str = ""
    extra: dict = field(default_factory=dict)
    # added to every time written (SER timestamps, file name, .txt): the computer clock's measured error with
    # the sign turned (clock.ClockCheck), when the user asked for the times to be corrected
    time_correction_s: float = 0.0
    # cut the capture into files of at most this many seconds (the rotation limit: each file can be stacked
    # as it is, and WinJUPOS derotates them together). No frame is lost between two files; the capture's own
    # limits (max_frames, max_seconds) count the whole capture
    segment_s: float | None = None
    frame_log: bool = True  # a .csv beside each SER file: every frame's time, sharpness, position, brightness
    # start the file with the frames of this many seconds before Record (CaptureEngine.lookback_s keeps them):
    # the good moment that made you press it is in the file. The capture's limits count these frames too
    lookback_s: float = 0.0


@dataclass
class RecordResult:
    path: Path | None
    frames: int
    dropped: int
    duration_s: float
    fps: float
    error: str | None = None
    segments: list = field(default_factory=list)  # every file of a capture cut into segments, in order


# one wait for the next frame: a new image size, Record or Disconnect waits this long at most, not for the end of a
# long exposure (which goes on)
READ_WAIT_MS = 100
SILENT_AFTER_S = 3.0  # no frame for this long: say so (later for long exposures or a slow camera, see _check_silence)
RENAME_WAITS_S = (0.2, 0.5, 1.0, 2.0)  # a virus scanner or a sync program may hold a new file for a moment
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


class _Recording:
    def __init__(self, spec: RecordSpec, on_done: Callable[[RecordResult], None] | None, frame_bytes: int) -> None:
        self.spec = spec
        self.on_done = on_done
        self.q: queue.Queue = queue.Queue(maxsize=max(8, int(1.0e9 / max(1, frame_bytes))))
        self.enqueued = 0
        self.dropped = 0  # the write queue was full
        self.camera_dropped = 0  # the camera's own count when the current file began
        self.camera_lost = 0  # ... and the frames it lost in the files finished so far
        self.why: str | None = None  # it was ended for this reason, before its time
        self.first_t: float | None = None
        self.last_t: float | None = None
        self.seg_first_t: float | None = None  # the first frame of the current segment
        self.split_pending = False  # the next frame queued starts a new file
        self.saved: list[RecordResult] = []  # the segments finished so far (segment_s)
        self.stopping = False
        # set in the acquisition thread once the look-back frames are queued: frames before it are not recorded
        self.open = False
        self.done = threading.Event()
        self.result: RecordResult | None = None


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
        self._rec: _Recording | None = None
        self._rec_lock = threading.Lock()
        self.fps = 0.0
        self.frames = 0
        self._last_frame_t: float | None = None
        self.last_result: RecordResult | None = None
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
                "segments": list(r.saved)}

    def start_recording(self, spec: RecordSpec, on_done: Callable[[RecordResult], None] | None = None) -> None:
        with self._rec_lock:
            if self._rec is not None:
                raise RuntimeError("already recording")
            roi = self.camera.roi
            w, h = self.stabilizer.output_size(roi)
            bpp = 2 if self.camera.bit_depth > 8 else 1
            rgb = spec.debayer and self.camera.info.bayer is not None  # a mono camera has nothing to debayer
            rec = _Recording(spec, on_done, w * h * bpp * (3 if rgb else 1))
            th = threading.Thread(target=self._writer_loop, args=(rec,), name="ser-writer", daemon=True)
            self._rec = rec
            th.start()
        # in the acquisition thread, between two frames: the look-back frames go first, in order, and the next
        # frame read follows them, so none is lost or written twice
        try:
            self.call(self._begin, rec)
        except Exception:
            self._end_recording(rec)
            raise

    def _begin(self, rec: _Recording) -> None:
        lb = self._lookback
        self._clear_lookback()
        rec.camera_dropped = self.camera.dropped_frames()  # (it counts since the preview began)
        rec.open = True
        if rec.spec.lookback_s > 0 and lb:
            since, now = lb[-1].timestamp - rec.spec.lookback_s, _taken_with(lb[-1])
            keep = list(itertools.takewhile(lambda f: f.timestamp >= since and _taken_with(f) == now, reversed(lb)))
            for f in reversed(keep):  # (back to the last change of image size, exposure or gain, no further)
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
        lb = self._lookback
        lb.append(_light(f))
        self._lookback_bytes += self._frame_bytes(f)
        while lb and (lb[0].timestamp < f.timestamp - self.lookback_s or self._lookback_bytes > LOOKBACK_MAX_BYTES):
            self._lookback_bytes -= self._frame_bytes(lb.popleft())
        self._lookback_span = lb[-1].timestamp - lb[0].timestamp if lb else 0.0

    def lookback_status(self) -> tuple[float, int]:
        """(seconds, bytes) the look-back buffer holds now (numbers kept by the acquisition thread)."""
        return self._lookback_span, self._lookback_bytes

    def stop_recording(self, wait: bool = True) -> RecordResult | None:
        rec = self._rec
        if rec is None:
            return None
        self._end_recording(rec)
        if wait:
            rec.done.wait(timeout=60)
        return rec.result

    def _end_recording(self, rec: _Recording) -> None:
        with self._rec_lock:
            if rec.stopping:
                return
            rec.stopping = True
        rec.q.put(None)

    def _enqueue(self, f: Frame) -> None:
        rec = self._rec
        if rec is None or rec.stopping or not rec.open:
            return
        s = rec.spec
        if rec.first_t is None:
            rec.first_t = rec.seg_first_t = f.timestamp
        elif s.segment_s and f.timestamp - rec.seg_first_t >= s.segment_s:
            rec.seg_first_t = f.timestamp
            rec.split_pending = True
        rec.last_t = f.timestamp
        try:
            rec.q.put_nowait((_light(f), rec.split_pending))
            rec.enqueued += 1
            rec.split_pending = False
        except queue.Full:
            rec.dropped += 1  # (a pending split waits for the next frame that gets in)
        if (s.max_frames and rec.enqueued >= s.max_frames) or (
            s.max_seconds and f.timestamp - rec.first_t >= s.max_seconds):
            self._end_recording(rec)

    def _writer_loop(self, rec: _Recording) -> None:
        writer: SerWriter | None = None
        flog: FrameLog | None = None
        tmp: Path | None = None
        first = last = start = None
        n = total = 0
        meta: dict = {}
        err = late = None
        drop0 = 0  # rec.dropped when the current file was started
        segmented = bool(rec.spec.segment_s)
        try:
            while True:
                item = rec.q.get()
                if item is None:
                    break
                f, split = item
                if split and writer is not None:
                    rec.saved.append(self._finish_file(rec, writer, tmp, first, last, n, meta,
                                                       rec.dropped - drop0, None, len(rec.saved) + 1, flog))
                    late = late or rec.saved[-1].error  # (reported at the end: the frames go on meanwhile)
                    writer, flog, n, drop0 = None, None, 0, rec.dropped
                data = f.data
                if rec.spec.debayer and data.ndim == 2 and f.bayer:  # (mono frames stay as they are)
                    data = debayer(data, f.bayer)
                ts = f.timestamp + rec.spec.time_correction_s
                if writer is None:
                    d = capture_dir(rec.spec.out_dir, rec.spec.target, start if start is not None else ts)
                    tmp = unique(d / f".recording-{int(ts)}.ser.part")
                    color = "BGR" if data.ndim == 3 else (f.bayer or "MONO")
                    writer = SerWriter(tmp, data.shape[1], data.shape[0], color, 16 if data.dtype == np.uint16 else 8,
                                       observer=rec.spec.observer, instrument=getattr(self.camera.info, "name", ""),
                                       telescope=rec.spec.telescope)
                    if rec.spec.frame_log:
                        # (".ser" alone: next to a file left behind from the same second the name ends in .ser_1.part)
                        flog = FrameLog(tmp.with_name(tmp.name.replace(".ser", ".csv")))
                    first = ts
                    if start is None:
                        start = ts
                    meta = {"exposure_ms": f.exposure_us / 1000, "gain": f.gain, "roi": f.roi, "bayer": f.bayer,
                            "debayered": data.ndim == 3}
                writer.write(data, ts)
                if flog is not None:  # (measurements only while the writer keeps up)
                    values = None
                    if rec.q.qsize() <= rec.q.maxsize // 2:
                        try:
                            values = frame_values(f.data, f.meta, f.roi)
                        except Exception:  # noqa: BLE001 (a log row is never worth losing the recording)
                            log.debug("frame values", exc_info=True)
                    flog.add(ts, values)
                last = ts
                n += 1
                total += 1
        except Exception as e:  # noqa: BLE001
            log.exception("writer")
            err = str(e)
            with self._rec_lock:
                rec.stopping = True  # nothing more is queued: nobody would take it out again
            # drain so the acquirer never blocks
            while not rec.q.empty():
                rec.q.get_nowait()
        err = err or late or rec.why
        part = None
        if writer is not None:
            try:
                if n:
                    part = self._finish_file(rec, writer, tmp, first, last, n, meta, rec.dropped - drop0, err,
                                             len(rec.saved) + 1 if segmented else None, flog)
                else:  # not one frame could be written: leave nothing behind
                    writer.abort()
                    if flog is not None:
                        flog.abort()
            except Exception as e:  # noqa: BLE001 (a recording that cannot be finished must still end)
                log.exception("closing the recording")
                err = err or str(e)
                if n:
                    part = RecordResult(tmp, n, rec.dropped - drop0, last - first, 0.0, error=err)
        if part is not None:
            err = err or part.error
            if segmented:
                rec.saved.append(part)
            files = [r.path for r in rec.saved] if segmented else [part.path]
            dur = max(1e-6, last - start)
            res = RecordResult(part.path, total, rec.dropped + rec.camera_lost, dur,
                               (total - 1) / dur if total > 1 else 0.0, error=err, segments=files)
        else:
            res = RecordResult(None, total, rec.dropped + rec.camera_lost, 0.0, 0.0, error=err,
                               segments=[r.path for r in rec.saved])
        rec.result = res
        self.last_result = res
        with self._rec_lock:
            if self._rec is rec:
                self._rec = None
        rec.done.set()
        if rec.on_done:
            try:
                rec.on_done(res)
            except Exception:  # noqa: BLE001
                log.exception("record callback")

    def _finish_file(self, rec: _Recording, writer: SerWriter, tmp: Path, first: float, last: float, n: int,
                     meta: dict, dropped: int, err: str | None, segment: int | None,
                     flog: FrameLog | None = None) -> RecordResult:
        """Close one SER file: its WinJUPOS name (from its own mid time), its .txt file and its frame log."""
        try:
            writer.close()
        except OSError as e:  # (a full disk: the frames are there, only their times are missing)
            log.exception("closing %s", tmp)
            err = err or str(e)
        count = self.camera.dropped_frames()
        lost = max(0, count - rec.camera_dropped)  # (less: the camera was restarted and counts from 0 again)
        rec.camera_dropped, rec.camera_lost = count, rec.camera_lost + lost
        dropped += lost
        mid = (first + last) / 2
        path = unique(tmp.parent / (winjupos_stem(rec.spec.target, mid, rec.spec.tag) + ".ser"))
        for wait in (*RENAME_WAITS_S, None):
            try:
                tmp.rename(path)
                break
            except PermissionError as e:
                if wait is None:
                    log.exception("renaming %s", tmp)
                    err, path = err or f"the file could not be renamed ({e})", tmp
                    break
                time.sleep(wait)
        if flog is not None:
            try:
                flog.close(path.with_suffix(".csv"))
            except OSError as e:
                log.exception("frame log")
                tell(f"The frame log (.csv) of {path.name} could not be saved: {e}")
                flog.abort()
                flog = None
        dur = max(1e-6, last - first)
        info = {
            "Camera": self.camera.info.name, "Target": rec.spec.target, "Frames": n,
            "Dropped": dropped, "Duration_s": f"{dur:.2f}",
            "FPS": f"{(n - 1) / dur:.2f}" if n > 1 else "0", "Start_UTC": _iso(first), "Mid_UTC": _iso(mid),
            "End_UTC": _iso(last), "Exposure_ms": meta["exposure_ms"], "Gain": meta["gain"],
            "ROI": f"{meta['roi'].x},{meta['roi'].y},{meta['roi'].w}x{meta['roi'].h} bin{meta['roi'].bin}",
            "Sensor": "colour" if meta["bayer"] else "mono", "Bayer": meta["bayer"] or "-",
            "Debayered": meta["debayered"], "BitDepth": writer.bit_depth,
            "Telescope": rec.spec.telescope, "Software": f"Planetary Imager {__version__}",
            **{k: v for k, v in rec.spec.extra.items()},
        }
        if segment is not None:
            info["Segment"] = segment
            info["SegmentLength_s"] = f"{rec.spec.segment_s:g}"
        if rec.spec.time_correction_s:
            info["TimeCorrection_s"] = f"{rec.spec.time_correction_s:+.3f}"
        if flog is not None:
            info["FrameLog"] = path.with_suffix(".csv").name
        for k in ("offset", "wb_r", "wb_b", "bandwidth", "high_speed"):
            try:
                info[k] = self.camera.get_control(k)
            except Exception:  # noqa: BLE001
                pass
        try:
            write_sidecar(path.with_suffix(".txt"), info)
        except OSError as e:
            log.exception("sidecar")
            if err is None:
                tell(f"The recording {path.name} is fine, but its .txt file (the settings it was made with) could not "
                     f"be saved: {e}")
        return RecordResult(path, n, dropped, dur, (n - 1) / dur if n > 1 else 0.0, error=err)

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
            rec.why = f"no pictures from the camera for {since:.0f} s"
            self._end_recording(rec)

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


def _iso(t: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")
