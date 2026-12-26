"""Flats and darks: short recordings that a stacking program corrects the pictures with. They are only recorded here, never
applied.

A flat is a picture of an evenly lit surface: it shows what the telescope and the camera add by themselves (the shadows of
dust, darker corners, rings). A dark is taken with the telescope covered: hot pixels and the sensor's glow. Both must show
the same pixels of the sensor as the pictures they are for, with the same binning, bit depth and gain; a dark also needs
their exposure (``recording.Taken``).

``FlatDarkRun`` sets the camera so, finds the exposure (flat) or waits until the picture is dark (dark), records, and puts
everything back as it was.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

import cv2
import numpy as np

from ..hardware.camera import Frame
from ..imaging.autoexpose import count_clipped, full_scale
from .engine import CaptureEngine
from .recording import RecordResult, RecordSpec, Taken

log = logging.getLogger(__name__)

BLOCKS = (16, 12)  # the picture is looked at in this many parts, across and down

FLAT_LEVEL = 0.55  # the mean of the brightest colour, as a share of full scale ...
FLAT_PEAK = 0.80  # ... unless its brightest part (with dark corners: the middle) would be above this
FLAT_LEVEL_MIN = 0.30  # darker than this at the longest exposure: too little light
FLAT_LONGEST_US = 1_000_000  # (500 frames of a second are eight minutes already)
FLAT_DARKEST = 0.20  # a part darker than this share of the brightest one: that is no evenly lit surface
FLAT_STRUCTURE = 0.04  # more unevenness than this besides the smooth fall to the corners: craters, perhaps
FLICKER = 0.02  # the brightness changes more than this from frame to frame: a flickering lamp

DARK_LEVEL = 0.15  # the offset alone is well below this
DARK_SPREAD = 0.004  # no part of the picture is brighter than the others by more than this, or than noise explains
DARK_FRAMES, DARK_S = 5, 1.0  # dark for so many frames and so long: the cover is on, and the hand is off it

LOOK_FRAMES = 4  # one look at the brightness


class FlatDarkError(Exception):
    """Why there is no flat or dark, for the user."""


class _Stopped(Exception):
    pass


def _colours(f: Frame) -> list[np.ndarray]:
    """The picture of each colour of the sensor (both greens), as shares of full scale."""
    d = f.data
    if d.ndim == 3:
        planes = cv2.split(d)
    elif f.bayer:
        planes = [d[dy::2, dx::2] for dy in (0, 1) for dx in (0, 1)]
    else:
        planes = [d]
    return [np.multiply(p, 1 / full_scale(f.bit_depth), dtype=np.float32) for p in planes]


def blocks(f: Frame) -> np.ndarray:
    """How bright each part of the picture is, for each colour, as a share of full scale: (colours, rows, columns)."""
    return np.stack([cv2.resize(p, BLOCKS, interpolation=cv2.INTER_AREA) for p in _colours(f)])


@dataclass(frozen=True)
class Light:
    """How the picture of a flat is lit: its brightest colour, as shares of full scale."""

    level: float  # the mean
    peak: float  # the brightest part
    darkest: float  # the darkest part, as a share of the brightest
    structure: float  # what is left of the unevenness without the smooth part of it, as a share of the mean
    clipped: float  # the share of pixels at full scale

    @classmethod
    def of(cls, frames: list[Frame]) -> Light:
        all_colours = np.mean([blocks(f) for f in frames], axis=0)
        b = all_colours[int(np.argmax(all_colours.mean(axis=(1, 2))))].astype(np.float64)
        mean, peak = float(b.mean()), float(b.max())
        y, x = np.mgrid[-1:1:b.shape[0] * 1j, -1:1:b.shape[1] * 1j]
        a = np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], axis=-1).reshape(-1, 6)
        rest = b.ravel() - a @ np.linalg.lstsq(a, b.ravel(), rcond=None)[0]
        return cls(mean, peak, float(b.min()) / max(peak, 1e-6), float(rest.std()) / max(mean, 1e-6),
                   max(count_clipped(f.data, f.bit_depth) / f.data.size for f in frames))

    def factor(self) -> float:
        """How much longer the exposure should be."""
        if self.clipped > 0.005 or self.peak > 0.95:  # (nobody knows by how much it is too bright)
            return 0.25 if self.level > 0.9 else 0.6
        return min(FLAT_LEVEL / max(self.level, 0.01), FLAT_PEAK / max(self.peak, 0.01))


def is_dark(f: Frame) -> bool:
    """Nothing but the offset, noise and hot pixels: no part of the picture stands out."""
    for p in _colours(f):
        p = cv2.medianBlur(p, 3)  # (without single hot pixels: one of them can brighten a whole part)
        b = cv2.resize(p, BLOCKS, interpolation=cv2.INTER_AREA)
        middle = float(np.median(b))
        noise = float(np.std(p[::3, 3::3] - p[::3, :-3:3])) / math.sqrt(2)  # (of a pixel; the blur links the nearest ones)
        of_a_part = noise * 3 / math.sqrt(p.size / b.size)
        if middle > DARK_LEVEL or float(b.max()) - middle > max(DARK_SPREAD, 5 * of_a_part):
            return False
    return True


def taken_now(engine: CaptureEngine) -> Taken:
    """How a recording started now would be taken."""
    cam = engine.camera
    there = cam.controls()
    return Taken(cam.roi, int(cam.get_control("exposure")), int(cam.get_control("gain")) if "gain" in there else 0,
                 16 if cam.bit_depth > 8 else 8,
                 controls={k: int(cam.get_control(k)) for k in ("offset", "wb_r", "wb_b") if k in there})


class FlatDarkRun:
    """One flat or dark, in a thread of its own."""

    def __init__(self, engine: CaptureEngine, spec: RecordSpec, like: Taken,
                 on_exposure: Callable[[int, int], None] | None = None, on_end: Callable[[], None] | None = None,
                 uneven_ok: bool = False) -> None:
        """spec: the recording to make (its kind says which); like: how the pictures it is for were taken. on_exposure: told
        the exposure (µs) and gain set; on_end: called when it has ended, and the camera is as it was. uneven_ok: record a
        flat also when the picture has detail in it (else it ends with `uneven`): the user says it is dust and rings."""
        self.engine, self.spec, self.like = engine, spec, like
        self.on_exposure, self.on_end = on_exposure, on_end
        self.phase = "preparing"  # preparing | exposure | covering | recording | done
        self.notes: list[str] = []  # what the user should know about the light, although it was recorded
        self.exposure_us = like.exposure_us
        self.result: RecordResult | None = None
        self.error: str | None = None
        self.stopped = False
        self.uneven_ok, self.uneven = uneven_ok, False
        self._stop, self._go = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"record-{spec.kind}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    @property
    def active(self) -> bool:
        return self._thread.is_alive()

    def go(self) -> None:
        """Do not wait any longer for a dark picture: the telescope is covered."""
        self._go.set()

    def stop(self, wait: bool = False) -> None:
        """What is recorded so far is kept."""
        self._stop.set()
        if wait and self.active:
            self._thread.join(timeout=30)

    # -- the thread --------------------------------------------------------------------
    def _run(self) -> None:
        try:
            with self._camera_as_then():
                if self.spec.kind == "flat":
                    self._find_exposure()
                else:
                    self._wait_until_dark()
                self._record()
        except _Stopped:
            self.stopped = True
        except FlatDarkError as e:
            self.error = str(e)
        except Exception as e:  # noqa: BLE001
            log.exception("recording a %s", self.spec.kind)
            self.error = str(e) or type(e).__name__
        self.phase = "done"
        if self.on_end is not None:
            self.on_end()

    @contextmanager
    def _camera_as_then(self):
        """The camera set as for the pictures this is for, the picture held still on the sensor; afterwards as it was."""
        eng, cam, like = self.engine, self.engine.camera, self.like
        there = cam.controls()
        wanted = {"gain": like.gain, **like.controls, "exposure": like.exposure_us}
        before = {k: int(cam.get_control(k)) for k in wanted if k in there and there[k].writable}
        roi, depth = cam.roi, cam.bit_depth
        st = eng.stabilizer.s
        held = st.crop_enabled, st.roi_keeper, st.output
        self._tap = eng.add_tap(maxlen=LOOK_FRAMES)
        try:
            st.crop_enabled, st.roi_keeper, st.output = False, False, None
            if (cam.roi, cam.bit_depth) != (like.roi, like.bit_depth):
                got = eng.set_roi(like.roi, like.bit_depth)
                if (got.w, got.h, got.bin) != (like.roi.w, like.roi.h, like.roi.bin):
                    raise FlatDarkError(f"the camera cannot read just the {like.roi.w}×{like.roi.h} pixels of that recording")
            for k in before:
                if before[k] != wanted[k]:
                    eng.set_control(k, there[k].clamp(wanted[k]))
            self._tell_exposure()
            yield
        finally:
            eng.remove_tap(self._tap)
            st.crop_enabled, st.roi_keeper, st.output = held
            for k, v in before.items():
                try:
                    if int(cam.get_control(k)) != v:
                        eng.set_control(k, v)
                except Exception:  # noqa: BLE001 (unplugged, perhaps)
                    log.exception("setting %s back", k)
            try:
                if (cam.roi, cam.bit_depth) != (roi, depth):
                    eng.set_roi(roi, depth)
                self._tell_exposure()
            except Exception:  # noqa: BLE001
                log.exception("setting the image area back")

    def _tell_exposure(self) -> None:
        cam = self.engine.camera
        self.exposure_us = int(cam.get_control("exposure"))
        if self.on_exposure is not None:
            self.on_exposure(self.exposure_us, int(cam.get_control("gain")) if "gain" in cam.controls() else 0)

    def _next(self, since: float) -> Frame:
        """The next picture whose exposure began after `since` (UTC), with the camera as it is set now."""
        cam = self.engine.camera
        want = int(cam.get_control("exposure"))
        end = time.monotonic() + 10.0 + 4e-6 * want
        while time.monotonic() < end:
            if self._stop.is_set():
                raise _Stopped
            if not self.engine.running:
                raise FlatDarkError("the preview was stopped")
            f = self._tap.get(0.2)
            if f is not None and f.exposure_start >= since and f.roi_sure and f.exposure_sure and f.exposure_us == want:
                return f
        raise FlatDarkError("no pictures from the camera")

    # -- a flat ------------------------------------------------------------------------
    def _find_exposure(self) -> None:
        self.phase = "exposure"
        cam = self.engine.camera
        r = cam.controls()["exposure"]
        longest = min(r.max, max(FLAT_LONGEST_US, self.like.exposure_us))
        for i in range(20):
            now, since = int(cam.get_control("exposure")), time.time()
            light = Light.of([self._next(since) for _ in range(LOOK_FRAMES)])
            f = light.factor()
            new = r.clamp(min(longest, now * f))
            if abs(math.log(f)) < (0.1 if i < 8 else 0.35) or new == now:  # (it never settles under a flickering lamp)
                break
            self.engine.set_control("exposure", new)
            self._tell_exposure()
            if self.exposure_us == now:  # (the camera's steps are coarser)
                break
        else:
            raise FlatDarkError("the light changes all the time: no exposure fits")
        shown = f"{now / 1000:.3g} ms"
        if light.darkest < FLAT_DARKEST:
            raise FlatDarkError("part of the picture is dark: this is no evenly lit surface. Spread the light over the whole "
                                "telescope (a white cloth or clear film over its front), then try again")
        if f > 1 and light.level < FLAT_LEVEL_MIN:
            raise FlatDarkError(f"too dark for a flat, even at {shown}: more light, or a thinner cloth")
        if f < 1 and (light.clipped > 0.005 or light.peak > 0.95):
            raise FlatDarkError(f"too bright for a flat, even at {shown}: less light, or another layer of cloth")
        if light.structure > FLAT_STRUCTURE:
            if not self.uneven_ok:  # (gigabytes of the bare Moon were recorded, and only then it was said)
                self.uneven = True
                raise FlatDarkError("the picture is uneven in detail. Craters or sunspots do not belong in a flat: spread the "
                                    "light (a white cloth or clear film over the front of the telescope). If it is only dust "
                                    "and rings, press Record flat once more")
            self.notes.append("The picture is uneven in detail. Dust and rings belong in a flat; craters or sunspots do "
                              "not: look at the preview, and spread the light more if you see any")
        n = max(3, min(12, int(2e6 / max(1, now))))
        levels = [float(blocks(self._next(0.0)).mean()) for _ in range(n)]
        if np.std(levels) > FLICKER * np.mean(levels):
            self.notes.append("The light flickers. Dim it, or add a layer of cloth: a longer exposure evens it out")

    # -- a dark ------------------------------------------------------------------------
    def _wait_until_dark(self) -> None:
        self.phase = "covering"
        since, n, dark_since = time.time(), 0, 0.0
        while not self._go.is_set():
            if is_dark(self._next(since)):
                n += 1
                dark_since = dark_since or time.monotonic()
                if n >= DARK_FRAMES and time.monotonic() - dark_since >= DARK_S:
                    return
            else:
                n, dark_since = 0, 0.0

    # -- both --------------------------------------------------------------------------
    def _record(self) -> None:
        self.phase = "recording"
        done = threading.Event()
        self.engine.start_recording(self.spec, on_done=lambda _r: done.set())
        while not done.wait(0.1):
            if self._stop.is_set():
                self.stopped = True
                self.engine.stop_recording(wait=True)
        self.result = self.engine.last_result
        self.error = self.result.error
