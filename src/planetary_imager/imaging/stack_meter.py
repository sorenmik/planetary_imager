"""How much fine detail the stack of a recording will show above its noise: the stack meter.

Each analysed frame gives its fine detail and the noise in it (detail.py, free of noise bias). A stacking
program keeps the best part of the frames (here a quarter, chosen on the independent pixel pair as
there) and averages them: the detail of the kept frames stays, their noise falls with the square root of
how many there are. So the stack's signal-to-noise in the fine detail is

    S/N = sqrt(kept frames × mean detail power / mean noise power), over the kept frames.

While recording, the frames analysed since the start stand for all the frames recorded (the preview sees
about 10 a second, the camera may take hundreds: the ratio is the same, only the count differs). Before
recording, the last 20 seconds of the preview say how long a capture needs to reach a given S/N.

TARGET is a rule of thumb, not a measured limit: below about 10 in this band the finest detail is lost in
the noise once the stack is sharpened (wavelets raise both together). Compare captures and nights with
the number rather than trusting the threshold.
"""
from __future__ import annotations

import collections
import math
from dataclasses import dataclass

from .detail import Detail

KEEP = 0.25  # the share of frames a stacking program keeps
TARGET = 10.0  # S/N of the fine detail in the stack: rule of thumb for "enough"
MIN_SAMPLES = 12
WINDOW_S = 20.0  # preview: the frames of this many seconds


@dataclass(frozen=True)
class StackEstimate:
    per_frame: float  # detail power / noise power of one kept frame
    samples: int  # frames analysed

    def snr(self, frames: int) -> float:
        """The stack's S/N of fine detail from this many recorded frames (KEEP of them kept)."""
        return math.sqrt(max(0.0, frames * KEEP * self.per_frame))

    def frames_for(self, snr: float = TARGET) -> float:
        """Recorded frames needed for this S/N (inf when the frames show no detail)."""
        return snr * snr / (KEEP * self.per_frame) if self.per_frame > 0 else math.inf


class StackMeter:
    def __init__(self, window_s: float = WINDOW_S) -> None:
        self.window_s = window_s
        self._d: collections.deque[tuple[float, Detail]] = collections.deque()
        self.recording = False

    def reset(self, recording: bool = False) -> None:
        """Start afresh: for a new recording (keep every sample until the next reset) or the preview."""
        self._d.clear()
        self.recording = recording

    def add(self, t: float, d: Detail) -> None:
        self._d.append((t, d))
        if not self.recording:
            while self._d and self._d[0][0] < t - self.window_s:
                self._d.popleft()

    def estimate(self) -> StackEstimate | None:
        if len(self._d) < MIN_SAMPLES:
            return None
        ds = sorted((d for _, d in self._d), key=lambda d: d.rank, reverse=True)
        kept = ds[:max(1, int(round(len(ds) * KEEP)))]
        s = sum(d.signal for d in kept) / len(kept)
        n = sum(d.noise for d in kept) / len(kept)
        if n <= 0:
            return None
        return StackEstimate(max(0.0, s / n), len(ds))


def _dur(s: float) -> str:
    from ..bodies.info import fmt_duration

    return f"{s:.1f} s" if s < 10 else fmt_duration(s)


def meter_text(est: StackEstimate | None, fps: float, recorded: int | None = None,
               limit_s: float | None = None, target: float = TARGET, clipped: bool = False) -> tuple[str, str]:
    """What the meter says, and its state: "none" (nothing measured yet), "short" (more frames needed),
    "enough", "nodetail" or "clipped".

    ``recorded``: frames recorded in this file so far (None before recording); ``limit_s``: the longest
    file the object's rotation allows (None: no limit).
    """
    if clipped:
        return "Over-exposed: burnt-out parts have no detail. Shorten the exposure or lower the gain.", "clipped"
    if est is None:
        return ("Measuring…" if recorded is None else "Measuring this capture…"), "none"
    if est.per_frame <= 0 or not math.isfinite(est.frames_for(target)):
        return "No fine detail above the noise: check the focus, the exposure and the seeing.", "nodetail"
    need = est.frames_for(target)
    if recorded is not None:
        snr = est.snr(recorded)
        txt = f"Fine detail in the stack so far: S/N {snr:.1f} (aim {target:g}) from {recorded} frames."
        if snr >= target:
            return txt + " Enough.", "enough"
        more = need - recorded
        txt += f" About {more:.0f} frames more" + (f", {_dur(more / fps)}." if fps > 0.5 else ".")
        return txt, "short"
    txt = f"For S/N {target:g} in the fine detail the stack needs about {need:.0f} frames"
    if fps <= 0.5:
        return txt + ".", "short"
    t = need / fps
    txt += f": {_dur(t)} at {fps:.0f} fps."
    if limit_s is not None and t > limit_s:
        txt += (f" That is longer than the rotation limit ({_dur(limit_s)}): cut the capture into files "
                f"(Files above) and let WinJUPOS derotate and add up their stacks.")
    return txt, "short"
