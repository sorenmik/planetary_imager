"""Sequencer: N frames / T seconds per capture, repeated every X seconds (start-to-start), each when the seeing is good if
wanted."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from ..imaging.seeing import WINDOW_S
from .engine import CaptureEngine, RecordResult, RecordSpec

log = logging.getLogger(__name__)

LOOK_EVERY_S = 0.2  # how often the seeing is looked at while a capture waits for it


class SeeingTrigger:
    """Holds a capture back until the seeing has been good for a while. The window may change limit, hold_s and on
    while a capture waits: they count at once."""

    def __init__(self, read: Callable[[], float | None], limit: float, hold_s: float, on: bool = True) -> None:
        self.read = read  # the seeing now (arcsec FWHM), None without a reading
        self.limit = limit
        self.hold_s = hold_s
        self.on = on  # False: do not wait (any longer)
        self.begin()

    @property
    def before_s(self) -> float:
        """How long before its start a capture begins, with the pictures of the look-back buffer: the good seconds it waited
        for, and the delay of the reading, which is the mean of its last WINDOW_S seconds."""
        return self.hold_s + WINDOW_S

    def begin(self) -> None:
        """A capture starts to wait."""
        self.value: float | None = None  # the last reading
        self.good_since: float | None = None  # (monotonic) the seeing is good since then

    def look(self, now: float) -> bool:
        """Read the seeing; True: start. now: time.monotonic()."""
        if not self.on:
            return True
        self.value = v = self.read()
        # rounded as it is shown: "1.0″, needs 1.0″" must not go on waiting
        if v is None or round(v, 1) > self.limit + 1e-6:
            self.good_since = None
            return False
        if self.good_since is None:
            self.good_since = now
        return now - self.good_since >= self.hold_s


@dataclass
class SequenceSpec:
    record: RecordSpec
    repeat_count: int = 1  # 0 = until stopped
    interval_s: float | None = None  # start-to-start; None = back-to-back
    trigger: SeeingTrigger | None = None  # each capture waits for good seeing


class Sequencer:
    def __init__(self, engine: CaptureEngine) -> None:
        self.engine = engine
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state = "idle"  # idle | seeing (waits for good seeing) | recording | waiting (for the next one's time)
        self.index = 0
        self.next_start: float | None = None
        self.results: list[RecordResult] = []
        self.spec: SequenceSpec | None = None  # of the running (or last) sequence

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def told_to_stop(self) -> bool:
        """It was stopped (else it ended by itself: all captures done, or a failure)."""
        return self._stop.is_set()

    def start(self, spec: SequenceSpec) -> None:
        if self.active:
            raise RuntimeError("sequence already running")

        self._stop.clear()
        self.results = []
        self.index = 0
        self.spec = spec
        self._thread = threading.Thread(target=self._run, args=(spec,), name="sequencer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.engine.stop_recording(wait=True)
        if self._thread:
            self._thread.join(timeout=10)
        self.state = "idle"

    def _wait_for_seeing(self, spec: SequenceSpec) -> RecordSpec:
        """Until the seeing is good or it is stopped. The recording to make: with the look-back the trigger needs, and what
        the .txt says about it."""
        trigger = spec.trigger
        trigger.begin()
        while not trigger.look(time.monotonic()):
            self.state = "seeing"
            if self._stop.wait(LOOK_EVERY_S):
                return spec.record
        if not trigger.on or trigger.value is None:  # (turned off meanwhile: started by hand)
            return spec.record
        return replace(spec.record, lookback_s=trigger.before_s, extra={
            **spec.record.extra, "SeeingTrigger_arcsec": f"{trigger.limit:g}", "SeeingTrigger_s": f"{trigger.hold_s:g}",
            "SeeingAtStart_arcsec": f"{trigger.value:.2f}"})

    def _run(self, spec: SequenceSpec) -> None:
        # (the same in every file of this sequence, so they can be found together again)
        began = datetime.fromtimestamp(time.time() + spec.record.time_correction_s, timezone.utc)
        about = {"SequenceStart_UTC": began.isoformat(timespec="milliseconds"),
                 **({"SequenceInterval_s": f"{spec.interval_s:g}"} if spec.interval_s else {})}
        try:
            while not self._stop.is_set():
                self.index += 1
                rec = self._wait_for_seeing(spec) if spec.trigger is not None else spec.record
                if self._stop.is_set():
                    return
                t_start = time.monotonic()
                done = threading.Event()
                total = spec.repeat_count or "∞"
                rs = replace(rec, extra={**rec.extra, "Sequence": f"{self.index}/{total}", **about})
                self.state = "recording"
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
                    self.state = "waiting"
                    while time.monotonic() < self.next_start:
                        if self._stop.wait(min(0.2, max(0.0, self.next_start - time.monotonic()))):
                            return
        except Exception as e:  # noqa: BLE001
            log.exception("sequencer")
            self.results.append(RecordResult(None, 0, 0, 0.0, 0.0, error=str(e)))
        finally:
            self.next_start = None
            self.state = "idle"
