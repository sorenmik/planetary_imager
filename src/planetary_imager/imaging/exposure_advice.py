"""Exposure advice from a one-second burst: how long an exposure tonight's air allows.

The usual advice, "as short as you can", is wrong both ways: a long exposure smears the moving air, a short
one drowns faint detail in read noise, and where the balance lies depends on the wind high above and on the
target's brightness (2 to 8 times apart in simulations). The burst measures it:

1. A second or two at a short exposure T0 and the highest frame rate the region of interest allows.
2. Neighbouring frames are added up, 2, 4, 8 … at a time: each sum is what one exposure as long as its time
   span would have caught, smear included. The fine detail kept in the best quarter of the sums, against
   single frames, is the **blur curve** (detail.py measures it free of noise bias).
3. The noise of a real exposure T is read noise plus photon noise growing with T, measured at T0 and at the
   current exposure. A stack of everything recorded in a given time then has, in the fine detail,
   signal-to-noise squared proportional to

       frames per second (T) × T² × blur(T) / noise(T),

   which is worked out for each exposure the curve covers. The highest is the advice; the exposures around
   it that are not measurably lower are named with it.

The analysis is Qt-free; the Capture tab takes the frames and shows the result.
"""
from __future__ import annotations

import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import cv2
import numpy as np

from .detail import Detail, measure

KEEP = 0.25  # the share of sums (frames) a stacking program would keep
SUMS = (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64)  # frames added up for the curve
MIN_SUMS = 12  # a point of the curve needs at least this many sums
MAX_GAP_S = 0.006  # frames further apart than this (median) cannot show what the air does within an exposure
MAX_CLIPPED = 0.001  # share of the measured pixels at full scale: clipped detail and noise cannot be measured


@dataclass(frozen=True)
class BlurPoint:
    span_s: float  # the exposure the sums stand for (their time span, the last frame's exposure included)
    frames: int  # frames per sum
    power: float  # fine detail of the best sums (noise-free cross power, detail.py)
    se: float  # its standard error
    sums: int  # how many sums were measured
    detail: float = math.nan  # fine detail kept against single frames (1 = no loss); NaN when those are too noisy

    @property
    def reliable(self) -> bool:
        return self.power > SIGNIFICANT * self.se

    @property
    def per_frame(self) -> float:
        """The detail per frame added up: what one frame of the burst's exposure would hold, smear included."""
        return self.power / (self.frames * self.frames)


SIGNIFICANT = 3.0  # a point is used when its detail is this many standard errors above zero


@dataclass
class Advice:
    curve: list[BlurPoint]
    burst_exposure_s: float
    current_exposure_s: float
    fps_cap: float  # the frame rate the camera reached in the burst
    read_share: float  # the share of the noise that is read noise at the current exposure (0..1)
    snr: dict = field(default_factory=dict)  # exposure (s) -> stack signal-to-noise in fine detail, relative
    best_exposure_s: float = 0.0
    gain_vs_current: float = 1.0  # stack signal-to-noise at the best exposure / at the current one
    current_extrapolated: bool = False  # the current exposure lies beyond the measured curve
    shorter_may_help: bool = False  # the best is the shortest measured: a shorter burst could find shorter
    #: the exposures around the best whose signal-to-noise is not measurably lower (the best alone: both it)
    tie_range_s: tuple[float, float] = (0.0, 0.0)
    current_tied: bool = False  # the current exposure is not measurably worse than the best

    def summary(self) -> str:
        best, cur = self.best_exposure_s * 1e3, self.current_exposure_s * 1e3
        txt = f"Best exposure about {fmt_ms(best)}"
        lo, hi = self.tie_range_s[0] * 1e3, self.tie_range_s[1] * 1e3
        if hi > lo * 1.15:
            txt += f" ({fmt_ms(lo)} to {fmt_ms(hi)} are as good within the measurement's error)"
        if abs(best - cur) / cur < 0.15 or self.gain_vs_current < 1.05:
            txt += f": the {fmt_ms(cur)} set now is as good (within {max(0.0, self.gain_vs_current - 1) * 100:.0f} %)."
        elif self.current_tied:
            txt += f": the {fmt_ms(cur)} set now is as good within the measurement's error."
        else:
            txt += (f": about {(self.gain_vs_current - 1) * 100:.0f} % more signal-to-noise in the fine detail of "
                    f"the stack than at the {fmt_ms(cur)} set now.")
        if self.shorter_may_help:
            txt += " Shorter exposures could be better still (the burst could not measure them)."
        if self.current_extrapolated:
            txt += " (The set exposure is longer than the burst could imitate: its value is estimated.)"
        return txt


def fmt_ms(ms: float) -> str:
    return f"{ms:.2g} ms" if ms < 10 else f"{ms:.0f} ms"


def _measure_sums(frames: list[np.ndarray], k: int, bayer: str | None, band: tuple[float, float]) -> tuple[list[int], list[Detail]]:
    """measure() of the sums of k frames, starting every k/2 frames (overlapping sums: more of them, a smoother curve):
    where they start, and their detail. On several cores (OpenCV and NumPy let the others work meanwhile), and each sum only
    lives as long as it is measured: all together they took 700 MB for the Moon."""
    starts = list(range(0, len(frames) - k + 1, max(1, k // 2)))

    def one(i: int) -> Detail:
        if k == 1:
            return measure(frames[i], bayer, band)
        acc = frames[i].astype(np.float32)
        for f in frames[i + 1:i + k]:
            if f.dtype in (np.uint8, np.uint16):
                cv2.accumulate(f, acc)
            else:
                acc += f
        return measure(acc, bayer, band)

    with ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) - 1))) as pool:
        return starts, list(pool.map(one, starts))


def _best(ds: list[Detail], keep: float, overlap: bool) -> tuple[float, float]:
    """(mean, standard error) of the detail of the best `keep` share, chosen on the independent pixel pair (no
    selection bias). Overlapping sums share frames: their error is taken as √2 larger."""
    n = max(1, int(round(len(ds) * keep)))
    sel = [d.signal for d in sorted(ds, key=lambda d: d.rank, reverse=True)[:n]]
    se = float(np.std(sel)) / math.sqrt(len(sel)) * (math.sqrt(2) if overlap else 1.0) if len(sel) > 1 else math.inf
    return float(np.mean(sel)), se


def blur_curve(frames: list[np.ndarray], times: list[float], exposure_s: float, bayer: str | None,
               band: tuple[float, float], box: tuple[int, int, int, int] | None = None,
               keep: float = KEEP, single: list[Detail] | None = None) -> list[BlurPoint]:
    """The blur curve of a burst: raw frames (same size, exposure and gain) and their timestamps. Every point,
    reliable or not (BlurPoint.reliable). Raises ValueError when the burst cannot give one (too few frames,
    too slow, no detail at all)."""
    if len(frames) < 2 * MIN_SUMS:
        raise ValueError(f"only {len(frames)} frames in the burst")
    t = np.asarray(times, dtype=float)
    gap = float(np.median(np.diff(t)))
    if gap > max(MAX_GAP_S, 2.5 * exposure_s):
        raise ValueError(f"the camera delivered only {1 / gap:.0f} frames/s: a burst needs frames close together "
                         "(make the region of interest smaller)")
    if box is not None:
        x, y, w, h = box
        frames = [f[y:y + h, x:x + w] for f in frames]
    p1, se1 = _best(single or _measure_sums(frames, 1, bayer, band)[1], keep, False)
    base = p1 if p1 > SIGNIFICANT * se1 else math.nan
    curve = [BlurPoint(exposure_s, 1, p1, se1, len(frames), 1.0 if base == base else math.nan)]
    for k in SUMS[1:]:
        if len(range(0, len(frames) - k + 1, max(1, k // 2))) < MIN_SUMS:
            break
        starts, sums = _measure_sums(frames, k, bayer, band)
        pk, sek = _best(sums, keep, True)
        span = float(np.median([t[i + k - 1] - t[i] for i in starts])) + exposure_s
        curve.append(BlurPoint(span, k, pk, sek, len(sums), pk / (k * k * base)))
    if not any(p.reliable for p in curve):
        raise ValueError("no fine detail found in the burst (focus, clouds, or the object too faint?)")
    return curve


def _interp(points: list[BlurPoint], t: float) -> tuple[float, bool]:
    """Detail per frame (BlurPoint.per_frame) at exposure t, log-log between the points, the last two carried
    on beyond (never rising). (value, extrapolated)."""
    xs = np.log([p.span_s for p in points])
    ys = np.log([max(p.per_frame, 1e-30) for p in points])
    lt = math.log(t)
    if lt <= xs[-1]:
        return float(np.exp(np.interp(lt, xs, ys))), False
    if len(xs) < 2:
        return float(np.exp(ys[-1])), True
    slope = min(0.0, (ys[-1] - ys[-2]) / max(1e-9, xs[-1] - xs[-2]))
    return float(np.exp(ys[-1] + slope * (lt - xs[-1]))), True


def noise_model(burst: tuple[float, float], current: tuple[float, float]) -> tuple[float, float]:
    """(read, photon per second) noise power from (exposure s, noise) at two exposures: noise(T) = a + b T.
    With one exposure only, or nonsense, all of it is taken as photon noise."""
    (t0, n0), (t1, n1) = burst, current
    if abs(t1 - t0) < 1e-6 or n0 <= 0 or n1 <= 0:
        n = max(n0, n1, 1e-12)
        return 0.0, n / max(t0, t1)
    b = (n1 - n0) / (t1 - t0)
    a = n0 - b * t0
    if a < 0:  # photon noise only
        return 0.0, max(n0 / t0, n1 / t1)
    if b < 0:  # read noise only (a faint target at high gain)
        return (n0 + n1) / 2, 0.0
    return a, b


def advise(curve: list[BlurPoint], current_exposure_s: float, fps_cap: float,
           noise: tuple[float, float]) -> Advice:
    """The exposure with the most signal-to-noise in the fine detail of a stack of a given time. A real
    exposure T holds (T / T0)² times the detail per frame of the sums standing for it (BlurPoint.per_frame),
    with noise a + b T; a stack of what is recorded in a given time has frames-per-second times that ratio as
    its signal-to-noise squared. Only reliable points count."""
    pts = [p for p in curve if p.reliable]
    if not pts:
        raise ValueError("no reliable point in the curve")
    a, b = noise
    t0 = curve[0].span_s
    nz = lambda t: a + b * t  # noqa: E731
    merit = lambda t, g: min(fps_cap, 1.0 / t) * g * (t / t0) ** 2 / max(nz(t), 1e-30)  # noqa: E731
    snr = {p.span_s: math.sqrt(max(0.0, merit(p.span_s, p.per_frame))) for p in pts}
    g_cur, extra = _interp(pts, current_exposure_s)
    cur = math.sqrt(merit(current_exposure_s, g_cur))
    best = max(snr, key=snr.get)
    ref = max(cur, 1e-30)
    shortest = pts[0].span_s
    adv = Advice(curve, t0, current_exposure_s, fps_cap, a / max(nz(current_exposure_s), 1e-30),
                 {t: v / ref for t, v in snr.items()}, best, snr[best] / ref, extra,
                 shorter_may_help=best == shortest == t0 and len(pts) > 1 and snr[t0] > 1.02 * snr[pts[1].span_s])
    # The best is the highest of a dozen noisy points: say which others are not measurably lower. A point's
    # signal-to-noise is the root of its detail, so its relative error is half the detail's; a difference
    # within one standard error of its own (the points taken as independent) is a tie.
    err = {p.span_s: snr[p.span_s] * p.se / (2 * p.power) for p in pts}
    tied = lambda v, e: snr[best] - v <= math.hypot(err[best], e)  # noqa: E731
    spans = [p.span_s for p in pts]
    i = j = spans.index(best)
    while i > 0 and tied(snr[spans[i - 1]], err[spans[i - 1]]):
        i -= 1
    while j < len(spans) - 1 and tied(snr[spans[j + 1]], err[spans[j + 1]]):
        j += 1
    adv.tie_range_s = (spans[i], spans[j])
    near = min(spans, key=lambda t: abs(math.log(t / current_exposure_s)))  # (its error stands for Tc's)
    adv.current_tied = tied(cur, cur * err[near] / max(snr[near], 1e-30))
    if cur > snr[best]:  # the set exposure is between the points and better than them all
        adv.best_exposure_s, adv.gain_vs_current = current_exposure_s, 1.0
    return adv


def burst_exposure_us(current_us: int, min_us: int) -> int:
    """The burst's exposure: a quarter of the current one, at most 2 ms, at least the camera's shortest."""
    return int(max(min_us, min(2000, current_us / 4)))


class BurstError(RuntimeError):
    pass


def _frame_box(f, band_box_side: int = 512) -> tuple[int, int, int, int]:
    """The part of a frame to measure: around the planet when the stabiliser found its disk."""
    from .detail import planet_box

    centre = radius = None
    if "object" in f.meta and f.meta.get("disk_r"):
        ox, oy = f.meta["object"]
        centre, radius = (ox - f.roi.x, oy - f.roi.y), f.meta["disk_r"]
    return planet_box(f.data, centre, radius, band_box_side)


def burst_exposures_us(current_us: int, min_us: int) -> list[int]:
    """The burst exposures to try in turn: short first; longer ones when a short burst shows no measurable
    detail (a faint object), the set exposure itself last."""
    out = []
    for t in (burst_exposure_us(current_us, min_us), current_us / 2, current_us):
        t = int(max(min_us, t))
        if t not in out and t <= current_us:
            out.append(t)
    return out


def run_burst(engine, camera, band: tuple[float, float], current_s: float = 1.0, burst_s: float = 2.0,
              max_frames: int = 800, progress=None, stop=None) -> Advice:
    """Record a burst on the running camera and advise: frames at the current exposure (for the noise),
    then up to `burst_s` seconds at the burst exposure (longer ones in turn if the object is too faint for
    it); the exposure is set back afterwards. Never while recording (the caller checks). Raises BurstError
    with a reason."""
    from .autoexpose import count_clipped

    say = progress or (lambda _t: None)
    stopped = stop or (lambda: False)
    cur_us = int(camera.get_control("exposure"))
    ctr = camera.controls().get("exposure")
    tap = engine.add_tap(maxlen=256)
    box = None
    bit_depth = 8

    def take(exp_us: int, seconds: float, limit: int, since: float) -> tuple[list, list]:
        nonlocal box, bit_depth
        crops, times = [], []
        t_end = None
        while len(crops) < limit:
            if stopped():
                raise BurstError("stopped")
            f = tap.get(timeout=2.0)
            if f is None:
                raise BurstError("no frames from the camera")
            if f.exposure_us != exp_us or f.exposure_start < since or not f.exposure_sure or f.data.ndim != 2:
                continue
            if box is None:
                box, bit_depth = _frame_box(f), f.bit_depth
            x, y, w, h = box
            if f.data.shape[0] < y + h or f.data.shape[1] < x + w:
                continue  # (the region of interest changed)
            crops.append(np.array(f.data[y:y + h, x:x + w]))
            times.append(f.timestamp)
            if t_end is None:
                t_end = f.timestamp + seconds
            elif f.timestamp >= t_end:
                break
        return crops, times

    try:
        say("frames at the set exposure")
        cur, _ = take(cur_us, current_s, 60, time.time())
        bayer = engine.latest().bayer if engine.latest() is not None else None
        if len(cur) < 3:
            raise BurstError("too few frames at the set exposure")
        if np.mean([count_clipped(f, bit_depth) / f.size for f in cur[:10]]) > MAX_CLIPPED:
            raise BurstError("the object is over-exposed at the set exposure: lower the exposure or the gain until "
                             "nothing is clipped, then measure (clipped detail cannot be measured)")
        n_cur = float(np.mean([d.noise for d in _measure_sums(cur, 1, bayer, band)[1]]))
        why = ""
        for t0_us in burst_exposures_us(cur_us, ctr.min if ctr else 32):
            say(f"burst at {fmt_ms(t0_us / 1000)}")
            camera.set_control("exposure", t0_us)
            frames, times = take(t0_us, burst_s, max_frames, time.time())
            camera.set_control("exposure", cur_us)
            say("measuring")
            single = _measure_sums(frames, 1, bayer, band)[1]
            try:
                curve = blur_curve(frames, times, t0_us * 1e-6, bayer, band, single=single)
            except ValueError as e:
                why = str(e)
                if "no fine detail" in why:
                    continue  # too faint for this exposure: a longer burst
                raise BurstError(why) from None
            n_burst = float(np.mean([d.noise for d in single]))
            fps = (len(times) - 1) / max(1e-6, times[-1] - times[0])
            try:
                return advise(curve, cur_us * 1e-6, fps,
                              noise_model((t0_us * 1e-6, n_burst), (cur_us * 1e-6, n_cur)))
            except ValueError as e:
                raise BurstError(str(e)) from None
        raise BurstError(why or "no burst could be measured")
    finally:
        try:
            camera.set_control("exposure", cur_us)
        finally:
            engine.remove_tap(tap)
