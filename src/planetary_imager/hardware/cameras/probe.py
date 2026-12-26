"""A real camera's first test: the numbers the fake SDKs cannot give.

``planetary-imager --camera-probe <kind>`` opens a camera and checks, with numbers:

* the identity and controls the driver reports;
* an exposure that gives a usable picture (the later checks need light and detail);
* the 16-bit data's alignment: on the same scene, 16 bit must read the same fraction of full scale as 8 bit
  (right-aligned data reads 1/16 or 1/4 of it);
* the frame rate and the dropped frames at a few ROI sizes, 8 and 16 bit, binned;
* how many frames after a change of the exposure or an ROI move still show the old one (the program leaves out
  the first few: ``Camera.settle_frames``);
* ROI moves, at every binning: how long until the frames have the new ROI, and whether the read-out area is
  where the app asked for it (each ROI frame is found again in a full frame of the same scene, so an SDK that
  takes the start in other units, unbinned for a binned ROI say, shows up as an offset);
* stopping and starting again.

It works in daylight: aim the camera, with its lens or telescope, at something still and far away with detail
in it (a roof, a tree line, an aerial). The report is plain text, made to paste into an issue.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from ..camera import USB_SLOW, Camera, Frame, Roi

OK, WARN, FAIL, INFO, SKIP = "OK", "WARN", "FAIL", "INFO", "SKIP"
STALE_FRAMES = 4  # after an ROI move: the last of this many is judged


@dataclass
class Check:
    name: str
    status: str  # OK, WARN, FAIL, INFO or SKIP
    detail: str

    def line(self) -> str:
        pad = " " * 17
        text = self.detail.replace("\n", "\n" + pad)
        return f"[{self.status:4s}] {self.name:10s} {text}"


class Probe:
    """Runs the checks on an opened camera; `checks` holds the results in order."""

    #: how long each frame-rate measurement runs, seconds
    rate_s = 4.0
    #: longest wait for a frame with a moved ROI, seconds
    move_timeout_s = 5.0
    #: an ROI frame found this far (binned pixels) from where it was asked for still counts as in place: the
    #: scene moves a little between frames (seeing, heat shimmer, wind). The faults this is for, a start taken
    #: in other units or ignored, are off by far more.
    move_tolerance = 12
    #: found elsewhere, the match must be this much better than any other place further than this many pixels away.
    #: A smooth picture (no lens, out of focus) and a pattern that repeats fit nearly as well in many places.
    clear_by, clear_of = 0.05, 32

    def __init__(self, cam: Camera, say: Callable[[str], None] = print, quick: bool = False) -> None:
        self.cam = cam
        self.say = say
        self.checks: list[Check] = []
        self.exposure: int | None = None  # µs, the one that gives a usable picture
        if quick:
            self.rate_s = 1.0

    # ------------------------------------------------------------------ running
    def run(self) -> list[Check]:
        for step in (self.identity, self.controls, self.settle_exposure, self.alignment, self.frame_rates,
                     self.change_delay, self.roi_moves, self.restart):
            try:
                step()
            except Exception as e:  # one failing step must not hide the others
                self.add(step.__name__.replace("_", " "), FAIL, f"{type(e).__name__}: {e}")
                try:
                    if self.cam.running:
                        self.cam.stop()
                except Exception:
                    pass
        if self.cam.running:
            self.cam.stop()
        return self.checks

    def add(self, name: str, status: str, detail: str) -> None:
        c = Check(name, status, detail)
        self.checks.append(c)
        self.say(c.line())

    def summary(self) -> str:
        n = {s: sum(c.status == s for c in self.checks) for s in (OK, WARN, FAIL, SKIP)}
        return f"{n[OK]} OK, {n[WARN]} to look at, {n[FAIL]} failed, {n[SKIP]} not judged"

    # ------------------------------------------------------------------ helpers
    def _stream(self, roi: Roi, bits: int, exposure: int | None = None) -> Roi:
        cam = self.cam
        if cam.running:
            cam.stop()
        if exposure is not None and "exposure" in cam.controls():
            cam.set_control("exposure", exposure)
        roi = cam.set_roi(roi, bits)
        cam.start()
        return roi

    def _frames(self, n: int, roi: Roi | None = None, exposure: int | None = None,
                timeout_s: float = 10.0, unsure: bool = False) -> list[Frame]:
        """The next n frames (with this ROI and exposure, when given: older ones still on their way are left out;
        unsure: also those that may be from before the change)."""
        out: list[Frame] = []
        end = time.monotonic() + timeout_s + (exposure or 0) * (n + self.cam.settle_frames) / 1e6
        while len(out) < n and time.monotonic() < end:
            f = self.cam.read_frame(2000)
            if f is None or not (unsure or f.roi_sure and f.exposure_sure):
                continue
            if roi is not None and f.roi != roi:
                continue
            if exposure is not None and f.exposure_us and f.exposure_us != exposure:
                continue
            out.append(f)
        return out

    @staticmethod
    def _level(frames: list[Frame]) -> float:
        """The mean as a fraction of full scale (raw data, 8 or 16 bit)."""
        full = 255.0 if frames[0].data.dtype == np.uint8 else 65535.0
        return float(np.mean([f.data.mean() for f in frames])) / full

    @staticmethod
    def _without_mosaic(img: np.ndarray) -> np.ndarray:
        """A raw picture with its four kinds of pixels (R, G, G, B) brought to the same mean. A colour camera's grid of
        them is the same everywhere: with it, a picture without any detail matches at every even place (0.97 on an
        ASI178MC without a lens)."""
        out = img.astype(np.float32)
        mean = out.mean()
        for y, x in ((0, 0), (0, 1), (1, 0), (1, 1)):
            out[y::2, x::2] *= mean / max(float(out[y::2, x::2].mean()), 1e-3)
        return out

    def _test_roi(self, bin: int = 1) -> Roi:
        return self.cam.centered_roi(640, 480, bin=bin)

    # ------------------------------------------------------------------ the checks
    def identity(self) -> None:
        i = self.cam.info
        kind = f"colour {i.bayer}" if i.is_color else "mono"
        self.add("Camera", INFO, f"{i.name}: {i.max_width} x {i.max_height}, {i.pixel_um:g} µm, {kind}, "
                                 f"{i.bit_depth}-bit ADC, bins {', '.join(map(str, i.bins))}"
                                 + (f", serial {i.serial}" if i.serial else ""))
        if i.max_width <= 0 or i.max_height <= 0 or i.pixel_um <= 0:
            self.add("Camera", FAIL, "the sensor size or pixel size is missing")
        if i.usb_slow:
            self.add("Camera", WARN, USB_SLOW)

    def controls(self) -> None:
        lines, bad = [], []
        for c in self.cam.controls().values():
            try:
                value = self.cam.get_control(c.name)
            except Exception as e:
                value = "?"
                bad.append(f"{c.name}: {e}")
            unit = f" {c.unit}" if c.unit else ""
            lines.append(f"{c.name:12s} {c.min}..{c.max}{unit}, now {value}" + ("" if c.writable else " (read only)"))
        self.add("Controls", INFO, "\n".join(lines) or "none")
        for name in ("exposure", "gain"):
            if name not in self.cam.controls():
                self.add("Controls", FAIL, f"no {name} control")
        if bad:
            self.add("Controls", WARN, "could not be read: " + "; ".join(bad))

    def settle_exposure(self) -> None:
        """An exposure that puts the picture's mean at about 30 % of full scale, at 8 bit."""
        ctr = self.cam.controls().get("exposure")
        if ctr is None:
            return
        top = min(ctr.max, 200_000)
        exp = ctr.clamp(5000)
        roi = self._stream(self._test_roi(), 8)
        level = 0.0
        for _ in range(8):
            self.cam.set_control("exposure", exp)
            frames = self._frames(2, roi, exp)
            if not frames:
                raise RuntimeError(f"no frames at {exp / 1000:g} ms")
            level = self._level(frames[-1:])
            if 0.15 <= level <= 0.5:
                break
            new = ctr.clamp(min(top, max(ctr.min, exp * 0.3 / max(level, 0.002))))
            if new == exp:
                break
            exp = new
        self.cam.stop()
        self.exposure = exp
        text = f"{exp / 1000:g} ms gives a mean of {level:.0%} of full scale (8 bit, 640 x 480)"
        if level < 0.05:
            self.add("Exposure", WARN, text + ": too dark to judge the 16-bit alignment and the ROI moves; "
                                              "aim at something bright with detail in it")
        elif level > 0.9:
            self.add("Exposure", WARN, text + ": too bright even at the shortest exposure")
        else:
            self.add("Exposure", OK, text)

    def alignment(self) -> None:
        i = self.cam.info
        if i.bit_depth <= 8:
            self.add("16 bit", SKIP, "an 8-bit ADC: no 16-bit mode to check")
            return
        roi = self._stream(self._test_roi(), 8, self.exposure)
        f8 = self._frames(3, roi, self.exposure)
        roi = self._stream(self._test_roi(), 16, self.exposure)
        f16 = self._frames(3, roi, self.exposure)
        self.cam.stop()
        if not f8 or not f16:
            self.add("16 bit", FAIL, f"no frames ({len(f8)} at 8 bit, {len(f16)} at 16 bit)")
            return
        if f8[0].data.dtype != np.uint8 or f16[0].data.dtype != np.uint16:
            self.add("16 bit", FAIL, f"frames are {f8[0].data.dtype} at 8 bit and {f16[0].data.dtype} at 16 bit")
            return
        l8, l16 = self._level(f8), self._level(f16)
        pad = max(0, 16 - i.bit_depth)
        low = float(np.mean((f16[-1].data & ((1 << pad) - 1)) != 0)) if pad else 0.0
        text = (f"8 bit reads {l8:.1%} of full scale, 16 bit {l16:.1%}; "
                f"{low:.0%} of the 16-bit pixels use the low {pad} bits")
        if l8 < 0.03:
            self.add("16 bit", SKIP, text + ": too dark to judge")
        elif 0.75 <= l16 / l8 <= 1.33:
            self.add("16 bit", OK, text)
        elif pad and 0.6 <= (l16 / l8) * (1 << pad) <= 1.6:
            self.add("16 bit", FAIL, text + f": the 16-bit data is right-aligned (1/{1 << pad} of 8 bit); "
                                             "report it with the camera's model")
        else:
            self.add("16 bit", WARN, text + ": the two should be about equal")

    def frame_rates(self) -> None:
        cam, i = self.cam, self.cam.info
        ctr = cam.controls().get("exposure")
        short = ctr.clamp(1000) if ctr else None
        tests = [("full", cam.full_roi(), 8), ("640x480", self._test_roi(), 8)]
        if i.bit_depth > 8:
            tests.append(("640x480", self._test_roi(), 16))
        tests.append(("320x240", cam.centered_roi(320, 240), 8))
        tests += [(f"full bin {b}", cam.full_roi(b), 8) for b in i.bins if b > 1]
        lines, warn = [], []
        for label, roi, bits in tests:
            roi = self._stream(roi, bits, short)
            self._frames(2, roi)  # the first frames after a start are often slow
            d0, t0 = cam.dropped_frames(), time.monotonic()
            n, bad = 0, ""
            while time.monotonic() - t0 < self.rate_s:
                f = cam.read_frame(2000)
                if f is None:
                    continue
                n += 1
                want = np.uint8 if bits == 8 else np.uint16
                if f.data.shape[:2] != (roi.h, roi.w) or f.data.dtype != want:
                    bad = f"frames are {f.data.shape[1]} x {f.data.shape[0]} {f.data.dtype}"
            dt = time.monotonic() - t0
            dropped = cam.dropped_frames() - d0
            lines.append(f"{label:12s} {roi.w:5d} x {roi.h:<5d} {bits:2d} bit  {n / dt:6.1f} fps, "
                         f"dropped {dropped}" + (f"  WRONG: {bad}" if bad else ""))
            if bad:
                self.add("Frame rate", FAIL, f"{label} {bits} bit: asked for {roi.w} x {roi.h}, {bad}")
            if n == 0:
                self.add("Frame rate", FAIL, f"{label} {bits} bit: no frames in {dt:.0f} s")
            if dropped:
                warn.append(f"{label} {bits} bit")
        cam.stop()
        expo = f" at {short / 1000:g} ms" if short else ""
        self.add("Frame rate", WARN if warn else OK, f"exposure{expo}:\n" + "\n".join(lines)
                 + (f"\nframes dropped at {', '.join(warn)}: try a lower USB bandwidth" if warn else ""))

    CHANGES = 4  # measured for the exposure and for the ROI
    LOOKED_AT = 8  # frames after each change

    def change_delay(self) -> None:
        cam, ctr = self.cam, self.cam.controls().get("exposure")
        roi = self._stream(cam.centered_roi(320, 240), 8, self.exposure)
        lines, worst = [], 0
        try:
            other = ctr.clamp((self.exposure or 0) / 3) if ctr is not None else 0
            pictures = []
            for e in (self.exposure, other):
                if e:
                    cam.set_control("exposure", e)
                    pictures.append(self._settled(roi, e))
            if len(pictures) == 2 and pictures[0].mean() > max(8.0, 1.5 * pictures[1].mean()):
                n = self._old_frames((self.exposure, other), [p.mean() for p in pictures],
                                     lambda e: cam.set_control("exposure", e), lambda f: f.exposure_us,
                                     lambda f, level: abs(f.data.mean() - level))
                lines.append(f"after a change of the exposure {self._count(n)} still show the old one")
                worst = n
            if self.exposure:
                cam.set_control("exposure", self.exposure)
            here = cam.roi
            places = [here, cam.normalize_roi(here.moved(here.x + 64, here.y + 48))]
            pictures = []
            for p in places:
                cam.move_roi(p.x, p.y)
                pictures.append(self._settled(p, self.exposure))
            again = self._settled(places[1], self.exposure)
            noise = float(np.abs(again - pictures[1]).mean())
            if np.abs(pictures[0] - pictures[1]).mean() > max(2.0, 3 * noise):
                n = self._old_frames(places, pictures, lambda p: cam.move_roi(p.x, p.y), lambda f: f.roi,
                                     lambda f, picture: np.abs(f.data - picture).mean())
                lines.append(f"after an ROI move {self._count(n)} still show the old place")
                worst = max(worst, n)
        finally:
            cam.stop()
        left_out = f"the program leaves out the first {cam.settle_frames}" if cam.settle_frames \
            else "the program trusts every frame's label"
        if not lines:
            self.add("Delay", SKIP, "how long a change takes to show could not be judged: too dark, or too plain a scene")
        elif worst > cam.settle_frames:
            self.add("Delay", FAIL, "\n".join(lines) + f"\n{left_out}: too few, report it with the camera's model")
        else:
            self.add("Delay", OK, "\n".join(lines) + f"\n{left_out}")

    def _settled(self, roi: Roi, exposure: int | None) -> np.ndarray:
        """The mean picture once no frame from before the last change can be left."""
        frames = self._frames(self.LOOKED_AT + 2, roi, exposure, unsure=True)
        if not frames:
            raise RuntimeError("no frames")
        return np.mean([f.data.astype(np.float32) for f in frames[-2:]], axis=0)

    def _count(self, n: int) -> str:
        return f"{'at least' if n >= self.LOOKED_AT else 'up to'} {n} frame{'s' * (n != 1)}"

    def _old_frames(self, settings, pictures, change, label, distance) -> int:
        """Change between two settings a few times; the most frames in a row that are labelled with the new one
        but look like the picture of the old one."""
        most = 0
        for i in range(self.CHANGES):
            new, old = i % 2, 1 - i % 2  # (it stands at the second one when this is called)
            change(settings[new])
            for k, f in enumerate(self._frames(self.LOOKED_AT, unsure=True)):
                if label(f) == settings[new] and distance(f, pictures[old]) < distance(f, pictures[new]):
                    most = max(most, k + 1)
        return most

    def roi_moves(self) -> None:
        for b in self.cam.info.bins:
            self._roi_moves(b)

    def _find(self, ref: np.ndarray, x: float, y: float, waits: list[float]) -> tuple[Roi, int, int, float] | None:
        """Move the ROI there and find its frame again in `ref`: the ROI that the driver says, how far from it the
        frame really comes from (binned pixels), and how well it matches. None: it could not be judged."""
        import cv2

        t0 = time.monotonic()
        moved = self.cam.move_roi(int(x), int(y))
        self._frames(1, moved, timeout_s=self.move_timeout_s, unsure=True)
        waits.append(time.monotonic() - t0)
        # the first ones may still show the old place: read before the move, and labelled with the new ROI
        got = self._frames(STALE_FRAMES, moved, timeout_s=self.move_timeout_s)
        if not got:
            raise RuntimeError(f"no frame with the moved ROI ({moved.x}, {moved.y}) within {self.move_timeout_s:g} s")
        tpl = self._without_mosaic(got[-1].data)
        if tpl.std() < 1.5:  # a flat patch (sky, a wall): nothing to find it by
            return None
        res = cv2.matchTemplate(ref, tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, (fx, fy) = cv2.minMaxLoc(res)
        if score < 0.6:
            return None
        dx, dy = fx - moved.x, fy - moved.y
        if max(abs(dx), abs(dy)) > self.move_tolerance:
            n = self.clear_of
            res[max(0, fy - n):fy + n + 1, max(0, fx - n):fx + n + 1] = -1
            if res.max() > score - self.clear_by:
                return None
        return moved, dx, dy, score

    def _full_picture(self, b: int) -> np.ndarray | None:
        """The whole sensor, to find the ROIs' frames in."""
        full = self._stream(self.cam.full_roi(b), 8, self.exposure)
        frames = self._frames(2, full, self.exposure, timeout_s=20)
        return self._without_mosaic(np.mean([f.data.astype(np.float32) for f in frames], axis=0)) if frames else None

    def _always_off(self, b: int, moves: list[tuple[Roi, int, int, float]]) -> tuple[Roi, int, int] | None:
        """A move that ends a little beside its place in the same way every time: the sensor is read in coarser steps
        than the driver knows. (What the scene does by itself, wind and shimmer, is another shift each time.)"""
        beside = sorted((m for m in moves if max(abs(m[1]), abs(m[2])) >= 2), key=lambda m: -max(abs(m[1]), abs(m[2])))
        ref = self._full_picture(b) if beside else None  # (a new one: a gust during the first would be in all of them)
        if ref is None:
            return None
        self._stream(self.cam.centered_roi(320, 240, bin=b), 8, self.exposure)
        for at, dx, dy, _ in beside[:2]:
            for _ in range(3):
                self._frames(1, self.cam.move_roi(0, 0), timeout_s=self.move_timeout_s)
                again = self._find(ref, at.x, at.y, [])
                if (again is None or again[0] != at or max(abs(again[1]), abs(again[2])) < 2
                        or max(abs(again[1] - dx), abs(again[2] - dy)) > 1):  # (binned, it is not a whole pixel)
                    break
            else:
                return at, dx, dy
        return None

    def _roi_moves(self, b: int) -> None:
        cam = self.cam
        name = f"ROI bin {b}"
        ref = self._full_picture(b)
        if ref is None:
            self.add(name, FAIL, "no full frame")
            return
        roi = self._stream(cam.centered_roi(320, 240, bin=b), 8, self.exposure)
        if not self._frames(1, roi, timeout_s=10):
            self.add(name, FAIL, "no frames at 320 x 240")
            return
        maxw, maxh = cam.info.max_width // b, cam.info.max_height // b
        targets = [(maxw * fx - roi.w / 2, maxh * fy - roi.h / 2) for fx, fy in
                   ((0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75), (0.5, 0.5))]
        targets.append((targets[-1][0] + 41, targets[-1][1] + 31))  # odd: the start is aligned again
        waits: list[float] = []
        try:
            moves = [m for x, y in targets if (m := self._find(ref, x, y, waits)) is not None]
            off = [m for m in moves if max(abs(m[1]), abs(m[2])) > self.move_tolerance]
            beside = None if off else self._always_off(b, moves)
        except RuntimeError as e:
            self.add(name, FAIL, str(e))
            return
        finally:
            cam.stop()
        unjudged = len(targets) - len(moves)
        lines = [f"asked ({m.x}, {m.y}), found at ({m.x + dx}, {m.y + dy}), match {score:.2f}"
                 for m, dx, dy, score in moves]
        timing = f"a move takes {np.mean(waits) * 1000:.0f} ms on average, {max(waits) * 1000:.0f} ms at most"
        where = "\n".join(lines)
        if off:
            m, dx, dy, _ = off[0]
            self.add(name, FAIL, f"the read-out area is not where the app asked: off by ({dx}, {dy}) binned pixels "
                                 f"at ({m.x}, {m.y}); {len(off)} of {len(lines)} moves\n{where}\n{timing}")
        elif beside:
            m, dx, dy = beside
            self.add(name, WARN, f"the read-out area is a little beside the place that the driver says, in the same way "
                                 f"each time: by ({dx}, {dy}) binned pixels at ({m.x}, {m.y})\n{where}\n{timing}")
        elif not lines:
            self.add(name, SKIP, f"{timing}; where the frames came from could not be judged: aim at a still "
                                 "scene with detail across the whole field, with a lens or telescope and in focus")
        else:
            self.add(name, WARN if max(waits) > 2 else OK,
                     f"{len(lines)} moves landed where asked (within {self.move_tolerance} pixels)"
                     + (f" ({unjudged} not judged: flat or changing)" if unjudged else "")
                     + f"; {timing}\n{where}" + ("\nslow: is the stream restarted for every move?"
                                                   if max(waits) > 2 else ""))

    def restart(self) -> None:
        roi = self._stream(self._test_roi(), 8, self.exposure)
        waits = []
        for _ in range(3):
            self.cam.stop()
            t0 = time.monotonic()
            self.cam.start()
            if not self._frames(1, roi, timeout_s=10):
                self.add("Restart", FAIL, "no frames after stopping and starting again")
                self.cam.stop()
                return
            waits.append(time.monotonic() - t0)
        self.cam.stop()
        self.add("Restart", OK, f"3 stops and starts; the first frame after a start takes up to "
                                f"{max(waits) * 1000:.0f} ms")
