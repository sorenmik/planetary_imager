"""How clean the stack of a recording gets: the signal-to-noise (S/N) of its fine detail.

Each analysed frame gives its fine detail and the noise in it (detail.py, free of noise bias). A stacking
program keeps the best part of the frames (here a quarter, chosen on the independent pixel pair as
there) and averages them: the detail of the kept frames stays, their noise falls with the square root of
how many there are. So the stack's signal-to-noise in the fine detail is

    S/N = sqrt(kept frames × mean detail power / mean noise power), over the kept frames.

The frames analysed since the start of the recording stand for all the frames recorded (the preview sees
about 10 a second, the camera may take hundreds: the ratio is the same, only the count differs).

It is a number to compare captures with. There is no value to reach: how much a stack needs depends on the
object, the seeing and how hard it is sharpened, and none has been checked on real stacks.
"""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass

from .detail import Detail

KEEP = 0.25  # the share of frames a stacking program keeps
MIN_SAMPLES = 12
EVERY = 5  # a new estimate every so many samples (a long recording has thousands to sort)


@dataclass(frozen=True)
class StackEstimate:
    per_frame: float  # detail power / noise power of one kept frame
    samples: int  # frames analysed

    def snr(self, frames: int) -> float:
        """The stack's S/N of fine detail from this many recorded frames (KEEP of them kept)."""
        return math.sqrt(max(0.0, frames * KEEP * self.per_frame))


class StackMeter:
    def __init__(self) -> None:
        self._lock = threading.Lock()  # (fed by the window, read by it and by the writer of the recording)
        self.reset()

    def reset(self) -> None:
        """Start afresh, for a new recording."""
        with self._lock:
            self._d: list[Detail] = []
            self._last: StackEstimate | None = None

    def add(self, d: Detail) -> None:
        with self._lock:
            self._d.append(d)

    def estimate(self) -> StackEstimate | None:
        """None: too few frames yet. (Nothing but noise in them, out of focus: per_frame is 0.)"""
        with self._lock:
            n = len(self._d)
            if n >= MIN_SAMPLES and (self._last is None or n >= self._last.samples + EVERY):
                kept = sorted(self._d, key=lambda d: d.rank, reverse=True)[:max(1, int(round(n * KEEP)))]
                noise = sum(d.noise for d in kept)
                self._last = StackEstimate(max(0.0, sum(d.signal for d in kept) / noise) if noise > 0 else 0.0, n)
            return self._last
