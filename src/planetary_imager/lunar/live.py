"""Live plate solving: the newest preview frame is solved over and over in a background thread, so the
app always knows where on the Moon the camera points (the mosaic's live field of view; later the live
feature labels). One solve at a time, never more often than `interval_s`; while `paused()` is true
(e.g. recording: the field holds still and the CPU is needed) nothing is solved."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .frame import MoonFrame

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LiveResult:
    frame: MoonFrame | None  # None: this attempt did not solve
    shape: tuple[int, int]  # (h, w) of the solved image
    t: float  # time.time() when the solved image was grabbed
    seconds: float  # how long the solve took


class LiveSolver:
    def __init__(self, grab: Callable[[], np.ndarray | None], solve: Callable[[np.ndarray], MoonFrame | None],
                 on_result: Callable[[LiveResult], None] | None = None, interval_s: float = 1.0,
                 paused: Callable[[], bool] | None = None) -> None:
        self.grab, self.solve, self.on_result = grab, solve, on_result
        self.interval_s = interval_s
        self.paused = paused or (lambda: False)
        self.last: LiveResult | None = None  # the newest attempt
        self.last_ok: LiveResult | None = None  # the newest solved one
        self.attempts = self.solved = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="lunar-live-solve", daemon=True)
        self._thread.start()

    def stop(self, wait: bool = True) -> None:
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(timeout=30)

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.step()
            except Exception:  # noqa: BLE001
                log.exception("live lunar plate solve")
            self._stop.wait(max(0.05, self.interval_s - (time.monotonic() - t0)))

    def step(self) -> LiveResult | None:
        """One attempt now (also usable without the thread)."""
        if self.paused():
            return None
        t = time.time()
        img = self.grab()
        if img is None:
            return None
        t0 = time.monotonic()
        frame = self.solve(img)
        res = LiveResult(frame, img.shape[:2], t, time.monotonic() - t0)
        self.attempts += 1
        self.last = res
        if frame is not None:
            self.solved += 1
            self.last_ok = res
        if self.on_result is not None:
            self.on_result(res)
        return res
