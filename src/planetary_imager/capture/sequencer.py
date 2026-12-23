"""Sequencer: N frames / T seconds per capture, repeated every X seconds (start-to-start)."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable

from .engine import CaptureEngine, RecordResult, RecordSpec

log = logging.getLogger(__name__)


@dataclass
class SequenceSpec:
    record: RecordSpec
    repeat_count: int = 1  # 0 = until stopped
    interval_s: float | None = None  # start-to-start; None = back-to-back


class Sequencer:
    def __init__(self, engine: CaptureEngine) -> None:
        self.engine = engine
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state = "idle"  # idle | recording | waiting
        self.index = 0
        self.next_start: float | None = None
        self.results: list[RecordResult] = []
        self.on_change: Callable[[], None] | None = None

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, spec: SequenceSpec) -> None:
        if self.active:
            raise RuntimeError("sequence already running")
        if not spec.record.max_frames and not spec.record.max_seconds and not spec.record.segment_s:
            raise ValueError("set a frame count or a duration")  # (cut into segments, it can run until stopped)
        self._stop.clear()
        self.results = []
        self.index = 0
        self._thread = threading.Thread(target=self._run, args=(spec,), name="sequencer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.engine.stop_recording(wait=True)
        if self._thread:
            self._thread.join(timeout=10)
        self._set("idle")

    def _set(self, state: str) -> None:
        self.state = state
        if self.on_change:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001
                pass

    def _run(self, spec: SequenceSpec) -> None:
        try:
            while not self._stop.is_set():
                t_start = time.monotonic()
                self.index += 1
                done = threading.Event()
                total = spec.repeat_count or "∞"
                tag = spec.record.tag
                rs = replace(spec.record, extra={**spec.record.extra, "Sequence": f"{self.index}/{total}"}, tag=tag)
                self._set("recording")
                self.engine.start_recording(rs, on_done=lambda r: (self.results.append(r), done.set()))
                while not done.wait(0.1):
                    if self._stop.is_set():
                        self.engine.stop_recording(wait=True)
                        return
                if self.results[-1].error and not self.results[-1].frames:
                    break  # nothing could be saved (no such folder, a full disk): the next would fail as well
                if spec.repeat_count and self.index >= spec.repeat_count:
                    break
                if spec.interval_s:
                    self.next_start = t_start + spec.interval_s
                    self._set("waiting")
                    while time.monotonic() < self.next_start:
                        if self._stop.wait(min(0.2, max(0.0, self.next_start - time.monotonic()))):
                            return
        except Exception as e:  # noqa: BLE001
            log.exception("sequencer")
            self.results.append(RecordResult(None, 0, 0, 0.0, 0.0, aborted=True, error=str(e)))
        finally:
            self.next_start = None
            self._set("idle")
