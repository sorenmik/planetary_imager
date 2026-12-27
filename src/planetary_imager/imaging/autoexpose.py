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
    min_exposure_us: int = 50  # (the camera's own shortest one: asking for less changes nothing)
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
    found: bool = True  # False: a dark picture in which nothing stands out from the noise


MIN_BRIGHT_SHARE = 2.5e-4  # of the frame: fewer bright pixels than this are not "the object" of a full frame
SMALL_OBJECT_PX = 20_000  # an object of fewer pixels: lone hot pixels would count, so they are left out


def measure_level(data: np.ndarray, bit_depth: int) -> ExposureLevel:
    """How bright the object is: the 99.5 % level of its pixels, and the share of them that is clipped.

    Every pixel counts (a histogram is cheap): a star or Uranus is a few hundred of the millions of pixels of
    a whole sensor, and missing it reads as "too dark", which burns it out. On dark sky the object is what
    stands out from the sky and its noise. When it fills the frame (the Moon, the Sun) it is the brighter part
    of the frame, or all of it when nothing stands out.
    """
    maxv = full_scale(bit_depth)
    img = data.reshape(data.shape[0], -1)  # (a colour frame: its values side by side)
    bins = 256 if bit_depth == 8 else 4096
    width = (maxv + 1) / bins  # pixel values per bin
    total = np.cumsum(cv2.calcHist([img], [0], None, [bins], [0, maxv + 1]), dtype=np.float64)
    n = total[-1]

    def rank(q: float, first: int = 0) -> float:
        """The pixel value at share q of the pixels in the bins from `first` on."""
        below = total[first - 1] if first else 0.0
        return min(bins - 1, int(np.searchsorted(total, below + q * (n - below)))) * width

    med, p84 = rank(0.5), rank(0.84)
    thr = med * 1.5 + 0.02 * maxv
    dark_sky = med < 0.1 * maxv and p84 < thr
    if dark_sky:  # p84 - med is the noise of the sky: at 5 times that no sky is left, even in millions of pixels
        thr = max(thr, med + 5 * (p84 - med))
    first = min(bins - 1, int(thr / width) + 1)
    count = n - total[first - 1]
    if dark_sky and count < SMALL_OBJECT_PX:
        obj = _compact(img, first * width, data.shape[2] if data.ndim == 3 else 1) if count else np.empty(0)
        if obj.size >= 4:
            return ExposureLevel(float(np.percentile(obj, 99.5)) / maxv,
                                 int(np.count_nonzero(obj >= CLIP_LEVEL * maxv)) / obj.size)
        count = 0  # (hot pixels only)
    found = not dark_sky or count > 0
    if count < max(50.0, MIN_BRIGHT_SHARE * n):
        first, count = 0, n
    clip = math.ceil(CLIP_LEVEL * maxv / width)
    return ExposureLevel(rank(0.995, first) / maxv, float(n - total[clip - 1]) / count, found)


def _compact(img: np.ndarray, thr: float, channels: int) -> np.ndarray:
    """The pixels at or above thr that have others like them close by: not the lone hot pixels of the sensor."""
    mask = cv2.compare(img, math.ceil(thr), cv2.CMP_GE)
    x, y = cv2.findNonZero(mask).reshape(-1, 2).T
    near = np.zeros(x.size, np.int32)  # how many in 5x5 px, itself included
    for dy in range(-2, 3):
        row = y + dy
        for dx in range(-2 * channels, 2 * channels + 1, channels):
            col = x + dx
            inside = (row >= 0) & (row < mask.shape[0]) & (col >= 0) & (col < mask.shape[1])
            near[inside] += mask[row[inside], col[inside]] > 0
    return img[y, x][near >= 3]


class AutoExposure:
    def __init__(self, settings: AutoExposureSettings | None = None) -> None:
        self.s = settings or AutoExposureSettings()
        self.converged = False
        self.last: ExposureLevel | None = None
        #: "top" / "bottom" when the level is off but the gain (and, unless the exposure is fixed, the
        #: exposure) can go no further that way; None otherwise
        self.limited: str | None = None
        self.gone = False  # nothing is seen any more, and hold keeps the setting (see step)
        self._seen = False  # there was something in the picture
        self._asked: tuple[int, int, bool] | None = None  # the setting it was called with, and "brighter?"
        self._refused = 0  # calls in a row that found the camera where it was, although a change was asked for

    def step(self, data: np.ndarray, bit_depth: int, exposure_us: int, gain: int,
             hold: bool = False, there: bool = True) -> tuple[int, int] | None:
        """Returns new (exposure_us, gain) or None if no change is needed. hold: when what was in the picture is gone
        (clouds, or it drifted out), leave everything as it is; an empty picture would end at the highest gain. there:
        False when what is seen is known not to be the object, only a moon of the planet."""
        s = self.s
        lv = measure_level(data, bit_depth)
        self.last = lv
        self.limited = None
        self.gone = hold and self._seen and not (lv.found and there)
        self._seen |= lv.found
        if self.gone:
            self.converged = False
            return None
        if lv.clipped > s.clip_limit:
            f = 0.6
        else:
            f = s.target / max(lv.level, 1e-3)
        f = float(np.clip(f, 0.2, 5.0))
        if abs(math.log(f)) < s.tolerance:
            self.converged = True
            return None
        self.converged = False
        self._refused = self._refused + 1 if self._asked == (exposure_us, gain, f > 1) else 0
        self._asked = None
        if self._refused >= 2:  # the camera goes no further that way, whatever its stated range says
            self.converged = True
            if abs(math.log(f)) > 0.25:  # (else it is just the camera's coarse steps)
                self.limited = "top" if f > 1 else "bottom"
            self._asked = exposure_us, gain, f > 1
            return None
        f = f**s.damping
        longest = max(s.max_exposure_us, s.min_exposure_us)
        gr = s.gain_range or ControlRange("gain", s.min_gain, s.max_gain, s.min_gain, unit=GAIN_DB10)
        exp, g = float(exposure_us), gr.to_db(float(gain))  # the gain in dB from here on
        lo, hi = gr.to_db(float(s.min_gain)), gr.to_db(float(s.max_gain))
        if s.fixed_exposure:  # the exposure stays: the gain does it all (also beyond the maximum exposure)
            new_exp = exp
            new_g = min(hi, max(lo, g + 20 * math.log10(f)))
        elif f > 1:
            new_exp = min(float(longest), exp * f)
            new_exp = max(new_exp, exp)  # never shorten when too dark
            rem = f * exp / new_exp
            new_g = max(g, min(hi, g + 20 * math.log10(rem)))
        else:
            new_g = max(lo, g + 20 * math.log10(f))
            rem = f / 10 ** ((new_g - g) / 20)
            new_exp = max(float(s.min_exposure_us), exp * rem)
        # if the exposure is above the user's max, pull it down and compensate with gain
        if not s.fixed_exposure and new_exp > longest:
            comp = new_exp / longest
            new_exp = longest
            new_g = min(hi, new_g + 20 * math.log10(comp))
        new_g = min(float(s.max_gain), max(float(s.min_gain), gr.from_db(new_g)))
        ne, ng = int(round(new_exp)), int(round(new_g))
        if f > 1 and ng >= s.max_gain and (s.fixed_exposure or ne >= longest):
            self.limited = "top"
        elif f < 1 and ng <= s.min_gain and (s.fixed_exposure or ne <= s.min_exposure_us):
            self.limited = "bottom"
        if ne == exposure_us and ng == gain:
            self.converged = True  # (as far as it can go: see limited)
            return None
        self._asked = exposure_us, gain, f > 1
        return ne, ng
