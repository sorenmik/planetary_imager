"""One recording, from its frames to its files.

``Recording.take`` (acquisition thread) queues the frames; ``Recording.write`` (writer thread) saves them. Each file
is a ``RecordingFile``: a SER file with its frame log (.csv) and its settings (.txt). A recording is one file, or several
when it is cut at the rotation limit (``RecordSpec.segment_s``).
"""
from __future__ import annotations

import contextlib
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .. import __version__
from ..hardware.camera import Camera, Frame, Roi
from ..imaging.debayer import debayer
from ..imaging.ser import SerWriter
from ..notices import tell
from .frame_log import FrameLog, cut_text, frame_values
from .naming import capture_dir, unique, winjupos_stem, write_sidecar

log = logging.getLogger(__name__)

# lines of the .txt that nobody knows while it is still recording
KNOWN_LATER = ("Frames", "Dropped", "Duration_s", "FPS", "Mid_UTC", "End_UTC", "ROIMoves", "TurnedOver_s", "FrameLog")
RENAME_WAITS_S = (0.2, 0.5, 1.0, 2.0)  # a virus scanner or a sync program may hold a new file for a moment


@dataclass
class RecordSpec:
    out_dir: str = "captures"
    target: str = "Jupiter"
    tag: str = ""
    filter: str = ""  # in front of the camera, for the file's name and the .txt ("R"); "": none, or nobody told
    max_frames: int | None = 1000
    max_seconds: float | None = None
    debayer: bool = False
    observer: str = ""
    telescope: str = ""
    aperture_mm: float = 0.0  # for the .txt; 0: not known
    focal_mm: float = 0.0  # at the sensor, for the .txt and its image scale; 0: not known
    body: str = ""  # the object as bodies.catalog calls it, for the .txt ("target" is free text); "": none of these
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
    # the good moment that made you press it is in the file. The capture's limits count these frames too, and at most half
    # of a capture comes from before Record
    lookback_s: float = 0.0
    # asked for more lines of the .txt when a file is finished, in the writer thread: (the time of the recording's first
    # frame as in CaptureEngine.record_status, the file's frames) -> {name: value}
    measured: Callable[[float, int], dict] | None = None
    # asked for lines about the file's own time, in the same way: (its first frame's time, its last one's; both by the
    # computer's clock, not corrected) -> {name: value}
    setup: Callable[[float, float], dict] | None = None
    kind: str = "light"  # "light": pictures of the object; "flat" | "dark": frames to correct those with (flat_dark)

    @property
    def ending(self) -> str:
        """What follows the target in the file's name: "R", "R-flat"."""
        return "-".join(x for x in (self.filter, self.tag) if x)


@dataclass(frozen=True)
class Taken:
    """How frames were taken: what a flat and a dark must have in common with the pictures they are for."""

    roi: Roi  # the part of the sensor in the first frame's picture
    exposure_us: int
    gain: int
    bit_depth: int
    debayered: bool = False
    moves: int = 0  # how often that part moved on the sensor during the recording (ROI following, software stabilising)
    controls: dict = field(default_factory=dict)  # offset and white balance, of a camera that has them


@dataclass
class RecordResult:
    path: Path | None
    frames: int
    dropped: int
    duration_s: float
    fps: float
    error: str | None = None
    segments: list = field(default_factory=list)  # every file of a capture cut into segments, in order
    before_s: float = 0.0  # how much of it is from before Record (the look-back buffer)
    taken: Taken | None = None


class Recording:
    def __init__(self, spec: RecordSpec, camera: Camera, frame_bytes: int) -> None:
        self.spec, self.camera, self.frame_bytes = spec, camera, frame_bytes
        self.q: queue.Queue = queue.Queue(maxsize=max(8, int(1.0e9 / max(1, frame_bytes))))
        self.done = threading.Event()
        self.result: RecordResult | None = None
        # the acquisition thread's: see begin() and take()
        self.open = False
        self.stopping = False
        self.why: str | None = None  # it was ended for this reason, before its time
        self.enqueued = 0
        self.dropped = 0  # the write queue was full
        self.first_t: float | None = None
        self.last_t: float | None = None
        self.cut_t = 0.0  # the first frame of the current file
        self.before_s = 0.0  # it starts this long before Record (set before its first frame)
        self._cut = False  # the next frame queued starts a new file
        self._end_lock = threading.Lock()
        # the writer thread's
        self.saved: list[RecordResult] = []  # the files finished so far, when it is cut into several
        self._file: RecordingFile | None = None
        self._start = 0.0  # the first frame of the whole recording
        self._written = 0
        self._taken: Taken | None = None
        self._at = (0, 0)  # where the last frame written was on the sensor
        self._late: str | None = None  # what went wrong with a file finished on the way
        self._dropped_told = 0  # how many of self.dropped the files have in their counts
        self._camera_count = 0  # the camera's own count of lost frames, when last asked
        self._camera_lost = 0  # ... and how many of them were lost in this recording

    # -- the acquisition thread --------------------------------------------------------
    def begin(self) -> None:
        """Take the frames from now on."""
        self._camera_count = self.camera.dropped_frames()  # (it counts since the preview began)
        self.open = True

    def take(self, f: Frame) -> None:
        """Queue the next frame, and end the recording when that was the last one it wants."""
        if self.stopping or not self.open:
            return
        s = self.spec
        if self.first_t is None:
            self.first_t = self.cut_t = f.timestamp
        over = bool(s.max_seconds) and f.timestamp - self.first_t >= s.max_seconds
        last = over or bool(s.max_frames) and self.enqueued + 1 >= s.max_frames
        if s.segment_s and f.timestamp - self.cut_t >= s.segment_s and not last:  # (no file for one last frame)
            self.cut_t = f.timestamp
            self._cut = True
        self.last_t = f.timestamp
        try:
            self.q.put_nowait((f, self._cut))
            self.enqueued += 1
            self._cut = False
        except queue.Full:
            self.dropped += 1  # (a pending cut waits for the next frame that gets in)
        if over or (s.max_frames and self.enqueued >= s.max_frames):
            self.end()

    def end(self, why: str | None = None) -> None:
        """No more frames (from any thread); those that wait are still written. why: it was not meant to end yet."""
        with self._end_lock:
            if self.stopping:
                return
            self.stopping, self.why = True, why
        self.q.put(None)

    # -- the writer thread -------------------------------------------------------------
    def write(self) -> RecordResult:
        """Write the frames until the recording ends. It always ends with a result, whatever goes wrong."""
        err = None
        try:
            while (item := self.q.get()) is not None:
                self._write_frame(*item)
        except Exception as e:  # noqa: BLE001
            log.exception("writer")
            err = str(e)
            self._refuse()
        err = err or self._late or self.why
        last = None
        if self._file is not None:
            last, err = self._finish_last(self._file, err)
        return self._summary(last, err)

    def _write_frame(self, f: Frame, cut: bool) -> None:
        if cut and self._file is not None:
            self._finish_segment(self._file)
        data = f.data
        if self.spec.debayer and data.ndim == 2 and f.bayer:  # (mono frames stay as they are)
            data = debayer(data, f.bayer)
        ts = f.timestamp + self.spec.time_correction_s
        if not self._written:
            self._start = ts
        if self._file is None:
            self._file = RecordingFile(self.spec, self.camera, f, data, ts, self._start)
            if not self._written and self.before_s:
                self._file.settings["LookBack_s"] = f"{self.before_s:.2f}"
            self._file.begin(self._asked(self.spec.setup, f.timestamp, f.timestamp),
                             len(self.saved) + 1 if self.spec.segment_s else None)
        at = f.roi.x, f.roi.y
        if self._taken is None:
            self._taken = Taken(f.roi, f.exposure_us, f.gain, 16 if data.dtype == np.uint16 else 8, data.ndim == 3)
        elif at != self._at:
            self._taken = replace(self._taken, moves=self._taken.moves + 1)
        self._at = at
        # (measured for the frame log only while the writer keeps up)
        self._file.write(f, data, ts, measure=self.q.qsize() <= self.q.maxsize // 2)
        self._written += 1

    def _refuse(self) -> None:
        """After an error: nothing more is queued, as nobody would take it out again."""
        with self._end_lock:
            self.stopping = True
        while not self.q.empty():
            self.q.get_nowait()

    def _finish_segment(self, file: RecordingFile) -> None:
        """The recording goes on in a new file."""
        self._count_lost(file)
        self._add_measured(file)
        self.saved.append(file.finish(segment=len(self.saved) + 1))
        self._late = self._late or self.saved[-1].error  # (told at the end: the frames go on meanwhile)
        self._file = None

    def _finish_last(self, file: RecordingFile, err: str | None) -> tuple[RecordResult | None, str | None]:
        """(the last file, or None when not one frame could be written: that leaves nothing behind; the error)."""
        try:
            if not file.frames:
                file.abort()
                return None, err
            self._count_lost(file)
            self._add_measured(file)
            part = file.finish(err, len(self.saved) + 1 if self.spec.segment_s else None)
        except Exception as e:  # noqa: BLE001 (a recording that cannot be finished must still end)
            log.exception("closing the recording")
            err = err or str(e)
            if not file.frames:
                return None, err
            part = RecordResult(file.path, file.frames, file.lost, file.last - file.first, 0.0, error=err)
        return part, err or part.error

    def _count_lost(self, file: RecordingFile) -> None:
        """Give the file the frames lost since this was last called: the write queue was full, or the camera says so.
        (Those lost while a file is closed belong to the next one: its frames wait in the queue.)"""
        dropped, count = self.dropped, self.camera.dropped_frames()
        lost = max(0, count - self._camera_count)  # (less: the camera was restarted and counts from 0 again)
        file.lost += dropped - self._dropped_told + lost
        self._dropped_told, self._camera_count, self._camera_lost = dropped, count, self._camera_lost + lost

    def _add_measured(self, file: RecordingFile) -> None:
        spec, by_clock = self.spec, self.spec.time_correction_s
        file.settings |= self._asked(spec.setup, file.first - by_clock, file.last - by_clock)
        file.settings |= self._asked(spec.measured, self.first_t, file.frames)

    @staticmethod
    def _asked(ask: Callable[..., dict] | None, *args) -> dict:
        try:
            return ask(*args) if ask is not None else {}
        except Exception:  # noqa: BLE001 (a line in the .txt is never worth losing the recording)
            log.exception("lines for the .txt")
            return {}

    def _summary(self, last: RecordResult | None, err: str | None) -> RecordResult:
        """The whole recording; last: its last file, if it could be finished."""
        dropped = self.dropped + self._camera_lost
        if last is None:
            return RecordResult(None, self._written, dropped, 0.0, 0.0, error=err, segments=[r.path for r in self.saved])
        if self.spec.segment_s:
            self.saved.append(last)
        dur = max(1e-6, self._file.last - self._start)
        return RecordResult(last.path, self._written, dropped, dur, _fps(self._written, dur), error=err,
                            segments=[r.path for r in self.saved] or [last.path], before_s=self.before_s,
                            taken=replace(self._taken, controls=self._file.controls))


class RecordingFile:
    """One SER file and its frame log. While it is written its name is .recording-….ser.part."""

    def __init__(self, spec: RecordSpec, camera: Camera, f: Frame, data: np.ndarray, ts: float, start: float) -> None:
        """f: the first frame; data: its pixels as they are saved; ts: its time; start: the time of the whole
        recording's first frame, which chooses the folder."""
        self.spec, self.camera = spec, camera
        self.frames = 0
        self.lost = 0  # frames that should have been in it (Recording._count_lost)
        self.first = self.last = ts
        self.controls: dict = {}  # offset and white balance, asked for when it is finished
        self._at, self._moves = (f.roi.x, f.roi.y), 0
        self.settings = {"Exposure_ms": f.exposure_us / 1000, "Gain": f.gain,
                         "ROI": f"{f.roi.x},{f.roi.y},{f.roi.w}x{f.roi.h} bin{f.roi.bin}",
                         "Sensor": "colour" if f.bayer else "mono", "Bayer": f.bayer or "-", "Debayered": data.ndim == 3,
                         "PixelSize_um": f"{camera.info.pixel_um:g}", "Binning": f.roi.bin}
        if spec.focal_mm:
            self.settings |= {"FocalLength_mm": f"{spec.focal_mm:g}", "ImageScale_arcsec_px":
                              f"{206.265 * camera.info.pixel_um * f.roi.bin / spec.focal_mm:.5g}"}
        self.path = unique(capture_dir(spec.out_dir, spec.target, start) / f".recording-{int(ts)}.ser.part")
        self._ser = SerWriter(self.path, data.shape[1], data.shape[0], "BGR" if data.ndim == 3 else (f.bayer or "MONO"),
                              16 if data.dtype == np.uint16 else 8, observer=spec.observer,
                              instrument=camera.info.name, telescope=spec.telescope)
        self._early = self.path.with_suffix(".txt")  # see begin()
        self._log: FrameLog | None = None
        if spec.frame_log:
            try:
                # (".ser" alone: next to a file left behind from the same second the name ends in .ser_1.part)
                self._log = FrameLog(self.path.with_name(self.path.name.replace(".ser", ".csv")))
            except Exception:
                with contextlib.suppress(OSError):
                    self._ser.abort()
                raise

    def begin(self, lines: dict, segment: int | None = None) -> None:
        """Write what is known at the start beside it (.recording-….ser.txt): when the program dies before `finish`, this is all
        that tells how the frames were taken. lines: more of them; segment: its number in the capture."""
        try:
            info = {k: v for k, v in (self._info(segment) | lines).items() if k not in KNOWN_LATER}
            tag = {"Tag": self.spec.ending} if self.spec.ending else {}  # (later it is in the file's name)
            write_sidecar(self._early, info | tag | {"Unfinished": True})
        except Exception:  # noqa: BLE001 (never worth losing the recording: if that has the same trouble, it is told then)
            log.warning("the settings at the start of %s", self.path, exc_info=True)

    def write(self, f: Frame, data: np.ndarray, ts: float, measure: bool = True) -> None:
        self._ser.write(data, ts)
        if self._log is not None:
            values, cut = None, ""
            try:
                cut = cut_text(f.meta, f.roi)
                if measure:
                    values = frame_values(f.data, f.meta, f.roi)
            except Exception:  # noqa: BLE001 (a log row is never worth losing the recording)
                log.debug("frame values", exc_info=True)
            self._log.add(ts, values, f.roi, cut)
        self.last = ts
        self.frames += 1
        if (f.roi.x, f.roi.y) != self._at:
            self._at, self._moves = (f.roi.x, f.roi.y), self._moves + 1

    def abort(self) -> None:
        """Close and delete it."""
        with contextlib.suppress(OSError):
            self._early.unlink(missing_ok=True)
        self._ser.abort()
        if self._log is not None:
            self._log.abort()

    def finish(self, err: str | None = None, segment: int | None = None) -> RecordResult:
        """Close it and give it its WinJUPOS name (from its own mid time), with the frame log and the .txt file beside
        it. err: why the recording broke off; segment: its number in the capture."""
        try:
            self._ser.close()
        except OSError as e:  # (a full disk: the frames are there, only their times are missing)
            log.exception("closing %s", self.path)
            err = err or str(e)
        problem = self._rename()
        err = err or problem
        self._finish_log()
        if self._write_txt(self._info(segment), quiet=err is not None) and self._early != self.path.with_suffix(".txt"):
            with contextlib.suppress(OSError):
                self._early.unlink(missing_ok=True)
        dur = max(1e-6, self.last - self.first)
        return RecordResult(self.path, self.frames, self.lost, dur, _fps(self.frames, dur), error=err)

    def _rename(self) -> str | None:
        """What went wrong, if the file must keep its first name."""
        path = unique(self.path.parent / (winjupos_stem(self.spec.target, (self.first + self.last) / 2, self.spec.ending)
                                          + ".ser"))
        for wait in (*RENAME_WAITS_S, None):
            try:
                self.path.rename(path)
                self.path = path
                return None
            except PermissionError as e:
                if wait is None:
                    log.exception("renaming %s", self.path)
                    return f"the file could not be renamed ({e})"
                time.sleep(wait)

    def _finish_log(self) -> None:
        if self._log is None:
            return
        try:
            self._log.close(self.path.with_suffix(".csv"))
        except OSError as e:
            log.exception("frame log")
            tell(f"The frame log (.csv) of {self.path.name} could not be saved: {e}")
            self._log.abort()
            self._log = None

    def _info(self, segment: int | None) -> dict:
        """The .txt file's lines."""
        spec, dur = self.spec, max(1e-6, self.last - self.first)
        info = {"Camera": self.camera.info.name, "Target": spec.target,
                **({"Object": spec.body} if spec.body else {}), **({"Filter": spec.filter} if spec.filter else {}),
                "Frames": self.frames, "Dropped": self.lost,
                "Duration_s": f"{dur:.2f}", "FPS": f"{_fps(self.frames, dur):.2f}" if self.frames > 1 else "0",
                "Start_UTC": _iso(self.first), "Mid_UTC": _iso((self.first + self.last) / 2), "End_UTC": _iso(self.last),
                **self.settings, "ROIMoves": self._moves, "BitDepth": self._ser.bit_depth, "Telescope": spec.telescope,
                **({"Aperture_mm": f"{spec.aperture_mm:g}"} if spec.aperture_mm else {}),
                "Software": f"Planetary Imager {__version__}", **spec.extra}
        if spec.kind != "light":
            info["Kind"] = spec.kind
        if segment is not None:
            info |= {"Segment": segment, "SegmentLength_s": f"{spec.segment_s:g}"}
        if spec.time_correction_s:
            info["TimeCorrection_s"] = f"{spec.time_correction_s:+.3f}"
        if self._log is not None:
            info["FrameLog"] = self.path.with_suffix(".csv").name
        for k in ("offset", "wb_r", "wb_b", "bandwidth", "high_speed"):
            with contextlib.suppress(Exception):
                info[k] = self.camera.get_control(k)
        with contextlib.suppress(Exception):
            if "temperature" in self.camera.controls():
                info["Temperature_C"] = f"{self.camera.get_control('temperature') / 10:.1f}"
        self.controls = {k: info[k] for k in ("offset", "wb_r", "wb_b") if k in info}
        return info

    def _write_txt(self, info: dict, quiet: bool) -> bool:
        """Was it written? quiet: the recording has a fault that is told anyway."""
        try:
            write_sidecar(self.path.with_suffix(".txt"), info)
            return True
        except OSError as e:
            log.exception("sidecar")
            if not quiet:
                tell(f"The recording {self.path.name} is fine, but its .txt file (the settings it was made with) could "
                     f"not be saved: {e}")
            return False


def _fps(frames: int, seconds: float) -> float:
    return (frames - 1) / seconds if frames > 1 else 0.0


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")
