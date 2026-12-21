"""Planetary auto exposure: short exposure first (freeze seeing), then just enough gain."""
from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from ..hardware.camera import GAIN_DB10, ControlRange


CLIP_LEVEL = 0.985  # a pixel at or above this fraction of full scale counts as clipped (over-exposed)


def full_scale(bit_depth: int) -> float:
    return 255.0 if bit_depth == 8 else 65535.0


def count_clipped(data: np.ndarray, bit_depth: int) -> int:
    """How many pixel values of the frame are clipped (every value: a colour frame counts each channel)."""
    # (OpenCV: no full-size bool array; a colour frame's rows are read as one row of all its values)
    if data.ndim == 3:
        data = data.reshape(data.shape[0], -1)
    return cv2.countNonZero(cv2.compare(data, math.ceil(CLIP_LEVEL * full_scale(bit_depth)), cv2.CMP_GE))


@dataclass
class AutoExposureSettings:
    target: float = 0.75  # histogram peak level as fraction of full scale
    max_exposure_us: int = 10_000
    min_exposure_us: int = 50
    min_gain: int = 0
    max_gain: int = 450
    #: the camera's gain control: its unit turns gain steps into decibels (None: ZWO-like 0.1 dB steps)
    gain_range: ControlRange | None = None
    clip_limit: float = 0.002  # fraction of object pixels allowed at saturation
    tolerance: float = 0.06  # |ln factor| considered converged
    damping: float = 0.7  # apply factor**damping per step
    #: keep the exposure as it is and set only the gain (the exposure was chosen, e.g. by the exposure advice)
    fixed_exposure: bool = False


@dataclass
class ExposureLevel:
    level: float  # bright-pixel percentile / full scale
    clipped: float  # fraction of object pixels saturated


def measure_level(data: np.ndarray, bit_depth: int) -> ExposureLevel:
    maxv = full_scale(bit_depth)
    v = data.ravel()
    if v.size > 400_000:
        v = v[:: v.size // 200_000]
    med = float(np.median(v))
    bright = v[v > med * 1.5 + 0.02 * maxv]
    if bright.size < 50:
        bright = v
    p = float(np.percentile(bright, 99.5))
    clipped = float((bright >= CLIP_LEVEL * maxv).sum()) / max(1, bright.size)
    return ExposureLevel(p / maxv, clipped)


class AutoExposure:
    def __init__(self, settings: AutoExposureSettings | None = None) -> None:
        self.s = settings or AutoExposureSettings()
        self.converged = False
        self.last: ExposureLevel | None = None
        #: "top" / "bottom" when the level is off but the gain (and, unless the exposure is fixed, the
        #: exposure) can go no further that way; None otherwise
        self.limited: str | None = None

    def step(self, data: np.ndarray, bit_depth: int, exposure_us: int, gain: int) -> tuple[int, int] | None:
        """Returns new (exposure_us, gain) or None if no change is needed."""
        s = self.s
        lv = measure_level(data, bit_depth)
        self.last = lv
        self.limited = None
        if lv.clipped > s.clip_limit:
            f = 0.6
        else:
            f = s.target / max(lv.level, 1e-3)
        f = float(np.clip(f, 0.2, 5.0))
        if abs(math.log(f)) < s.tolerance:
            self.converged = True
            return None
        self.converged = False
        f = f**s.damping
        gr = s.gain_range or ControlRange("gain", s.min_gain, s.max_gain, s.min_gain, unit=GAIN_DB10)
        exp, g = float(exposure_us), gr.to_db(float(gain))  # the gain in dB from here on
        lo, hi = gr.to_db(float(s.min_gain)), gr.to_db(float(s.max_gain))
        if s.fixed_exposure:  # the exposure stays: the gain does it all (also beyond the maximum exposure)
            new_exp = exp
            new_g = min(hi, max(lo, g + 20 * math.log10(f)))
        elif f > 1:
            new_exp = min(float(s.max_exposure_us), exp * f)
            new_exp = max(new_exp, exp)  # never shorten when too dark
            rem = f * exp / new_exp
            new_g = max(g, min(hi, g + 20 * math.log10(rem)))
        else:
            new_g = max(lo, g + 20 * math.log10(f))
            rem = f / 10 ** ((new_g - g) / 20)
            new_exp = max(float(s.min_exposure_us), exp * rem)
        # if the exposure is above the user's max, pull it down and compensate with gain
        if not s.fixed_exposure and new_exp > s.max_exposure_us:
            comp = new_exp / s.max_exposure_us
            new_exp = s.max_exposure_us
            new_g = min(hi, new_g + 20 * math.log10(comp))
        new_g = min(float(s.max_gain), max(float(s.min_gain), gr.from_db(new_g)))
        ne, ng = int(round(new_exp)), int(round(new_g))
        if f > 1 and ng >= s.max_gain and (s.fixed_exposure or ne >= s.max_exposure_us):
            self.limited = "top"
        elif f < 1 and ng <= s.min_gain and (s.fixed_exposure or ne <= s.min_exposure_us):
            self.limited = "bottom"
        if ne == exposure_us and ng == gain:
            self.converged = True  # (as far as it can go: see limited)
            return None
        return ne, ng
