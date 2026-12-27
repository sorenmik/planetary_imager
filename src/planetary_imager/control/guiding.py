"""Mount lock-on: calibration and closed-loop centring via pulse guiding."""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable

import numpy as np

from ..capture.engine import CaptureEngine, FrameTap
from ..capture.planet_watch import sides_cut
from ..hardware.camera import Frame
from ..hardware.mount import Mount, MountError
from ..imaging.debayer import luma
from ..imaging.tracking import FOLLOW_MIN_RESPONSE, Disk, alike, find_disk, follow_shift, frame_small_luma
from ..notices import OutsideError, tell
from .field import SkyAngle, rotate_sky, wrap180

log = logging.getLogger(__name__)


MIN_COMMON_PX = 40  # (of the small copy, 320 px wide) that two pictures must share to be matched after a GoTo
LOOK_PX = 800  # long side of the copy that closer_look() searches
MIN_ALIKE = 0.45  # and how much those parts must be alike (tracking.alike)


# --------------------------------------------------------------------------- position sources
def closer_look(f: Frame) -> Disk | None:
    """The bright object in a frame (px of the frame), looked for on a larger copy than the stabiliser's, which every frame
    gets. It takes a few times as long, and finds smaller ones."""
    lum, (sx, sy) = luma(f.data, max_side=LOOK_PX)
    d = find_disk(lum)
    if d is None:
        return None
    x, y, w, h = d.bbox
    return replace(d, cx=(d.cx + 0.5) / sx - 0.5, cy=(d.cy + 0.5) / sy - 0.5, radius=d.radius / sx,
                   bbox=(int(x / sx), int(y / sy), math.ceil(w / sx), math.ceil(h / sy)))


def _too_small(d: Disk, f: Frame) -> bool:
    """For the planet that was seen before (capture.planet_watch.PlanetSize)."""
    return max(d.bbox[2:]) < f.meta.get("least_size", 0.0)


def planet_missing(f: Frame, seen_with: tuple[int, int] | None) -> bool:
    """The planet was seen before, and is not in this picture: nothing is, or only something too small, one of its moons.
    seen_with: the exposure and gain it was last seen with. With others it may only be too dark."""
    if "object" in f.meta or not f.meta.get("least_size"):
        return False
    d = closer_look(f)
    return (f.exposure_us, f.gain) == seen_with if d is None else _too_small(d, f)


class PositionSource:
    """Turns frames into an object position in binned sensor pixels."""
    cut: list[str] = []  # the edges of the picture it was cut off at in the latest frame: then this is not its middle

    def position(self, f: Frame) -> tuple[float, float] | None:
        raise NotImplementedError


class DiskSource(PositionSource):
    def position(self, f: Frame) -> tuple[float, float] | None:
        if "object" in f.meta:
            self.cut = f.meta.get("disk_cut", [])
            return f.meta["object"]
        d = closer_look(f)
        if d is None or d.fill > 0.5 or _too_small(d, f):
            return None
        self.cut = sides_cut(d.bbox, (0, 0, f.roi.w, f.roi.h), 0.5 * max(f.roi.w, f.roi.h) / LOOK_PX)
        return f.roi.x + d.cx, f.roi.y + d.cy


class SurfaceSource(PositionSource):
    """Moon / Sun lock: the whole frame is matched against a reference frame (phase correlation on a
    small copy, as the surface stabiliser does), so every crater in view helps and no single feature can
    be lost. Reports where a chosen point of the surface is now (binned sensor px): by default the
    reference frame's centre, i.e. "hold this field"."""

    def __init__(self, width: int = 320, min_response: float = FOLLOW_MIN_RESPONSE) -> None:
        self.width, self.min_response = width, min_response
        self._ref: np.ndarray | None = None
        self._ref_roi = None
        self.point = (0.0, 0.0)  # the surface point reported, in sensor px at reference time
        self.motion = (0.0, 0.0)  # how far the surface has moved on the sensor since the reference
        self.response = 0.0

    def set_reference(self, f: Frame, point: tuple[float, float] | None = None) -> None:
        self._ref, _ = frame_small_luma(f, self.width)
        self._ref_roi = f.roi
        self.point = point if point is not None else (f.roi.x + f.roi.w / 2, f.roi.y + f.roi.h / 2)
        self.motion = (0.0, 0.0)
        self.response = 1.0

    def aim(self, x: float, y: float) -> None:
        """Report this surface point from now on (sensor px as seen in the latest frames)."""
        self.point = (x - self.motion[0], y - self.motion[1])

    def jumped(self, f: Frame, by: tuple[float, float]) -> bool:
        """After a GoTo that should have moved the picture by about `by` px: find how far it really did, and go on from
        this frame. Only what both pictures should have in common is matched: after a click in a corner that is a
        quarter of them, and the match of the whole frames ends at half a frame. False: it is not there."""
        ref, ref_roi, point, motion = self._ref, self._ref_roi, self.point, self.motion
        if ref is None:
            return False
        small, sc = frame_small_luma(f, self.width)
        if small.shape != ref.shape:
            return False
        h, w = ref.shape
        ix = round((motion[0] + by[0] - f.roi.x + ref_roi.x) * sc[0])
        iy = round((motion[1] + by[1] - f.roi.y + ref_roi.y) * sc[1])
        cw, ch = w - abs(ix), h - abs(iy)
        if min(cw, ch) < MIN_COMMON_PX:
            return False
        x, y = max(0, ix), max(0, iy)
        dx, dy, r = follow_shift(ref[y - iy:y - iy + ch, x - ix:x - ix + cw], small[y:y + ch, x:x + cw])
        if not (np.isfinite(dx) and np.isfinite(dy) and r >= self.min_response) \
                or alike(ref, small, ix + dx, iy + dy) < MIN_ALIKE:
            return False
        self.set_reference(f, (point[0] + (ix + dx) / sc[0] + f.roi.x - ref_roi.x,
                               point[1] + (iy + dy) / sc[1] + f.roi.y - ref_roi.y))
        return True

    def _match(self, f: Frame) -> tuple[tuple[float, float], float] | None:
        """(motion since the reference, response), without changing any state (safe from any thread)."""
        ref, ref_roi = self._ref, self._ref_roi
        if ref is None:
            return None
        small, sc = frame_small_luma(f, self.width)
        if small.shape != ref.shape:
            return None  # other frame size (ROI changed): needs a new reference
        dx, dy, r = follow_shift(ref, small)
        r = r if np.isfinite(r) else 0.0
        if not (np.isfinite(dx) and np.isfinite(dy)) or r < self.min_response:
            return None
        # content moved (dx, dy) in the frame; the frame itself (ROI / crop) moved by the ROI difference
        return (dx / sc[0] + f.roi.x - ref_roi.x, dy / sc[1] + f.roi.y - ref_roi.y), r

    def locate(self, f: Frame) -> tuple[float, float] | None:
        """Where the point is in this frame, for display (does not change what lock-on uses)."""
        m = self._match(f)
        if m is None:
            return None
        return self.point[0] + m[0][0], self.point[1] + m[0][1]

    def position(self, f: Frame) -> tuple[float, float] | None:
        m = self._match(f)
        if m is None:
            self.response = 0.0
            return None
        self.motion, self.response = m
        return self.point[0] + self.motion[0], self.point[1] + self.motion[1]


def average_position(tap: FrameTap, src: PositionSource, seconds: float = 0.6, min_frames: int = 3,
                     timeout: float = 10.0,
                     on_point: Callable[[Frame, tuple[float, float]], None] | None = None,
                     stop: threading.Event | None = None) -> tuple[float, float] | None:
    """Median position of the object over the frames exposed in the next `seconds`. on_point: called with
    every frame's own position (e.g. for a live error plot). stop: give up at once (None)."""
    since = time.time()
    tap.clear()
    pts = []
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        f = tap.get(timeout=1.0 if stop is None else 0.1)
        if stop is not None and stop.is_set():
            return None
        if f is None or f.exposure_start < since or not f.roi_sure:  # skip frames exposed before/while moving
            continue
        p = src.position(f)
        if p is not None:
            pts.append(p)
            if on_point is not None:
                on_point(f, p)
        if time.monotonic() - t0 >= seconds and len(pts) >= min_frames:
            break
    if len(pts) < min_frames:
        return None
    return tuple(np.median(np.array(pts), axis=0))


# --------------------------------------------------------------------------- calibration
TURNED_ROUND = math.cos(math.radians(30))  # an axis has turned round when it is within 30° of the opposite direction


@dataclass
class Calibration:
    J: np.ndarray  # 2x2, columns: object px per ms of +E pulse, per ms of +N pulse (see in_sky_directions, for_pulses)
    sky_angle: float | None = None  # the sky's angle against the camera when measured (see field.SkyAngle)
    meridian: str | None = None  # where the object was then, if the mount does not tell its pier side (SkyAngle)
    north: bool | None = None  # did the mount's own Dec go up with the +N pulses? None: it did not tell

    def at(self, sky_angle: float | None) -> "Calibration":
        """This calibration for a sky now at sky_angle (field rotation on alt-az, meridian flip)."""
        if sky_angle is None or self.sky_angle is None:
            return self
        return replace(self, J=rotate_sky(self.J, sky_angle - self.sky_angle), sky_angle=sky_angle)

    def flipped(self, sky: SkyAngle | None) -> bool:
        """The mount says that the telescope is on the other side of the pier now."""
        return sky is not None and sky.mount_type == "eq" and abs(self.turned_by(sky.read())) > 90

    def flip_unknown(self, sky: SkyAngle | None) -> bool:
        """It is, and nobody knows whether this mount's north pulses still go north."""
        return self.flipped(sky) and sky.dec_follows is None

    def other_side(self, sky: SkyAngle | None) -> bool:
        """Made with the telescope on the other side of the pier, as far as one can tell from a mount that does not
        say, or on a mount of which it is not known what its pulses do after a flip: a new calibration is needed."""
        return (sky is not None and None not in (self.meridian, sky.meridian) and self.meridian != sky.meridian
                or self.flip_unknown(sky))

    def in_sky_directions(self, sky: SkyAngle | None) -> "Calibration":
        """Just measured, and the pulses turned the axes of an alt-az mount: what pulses to the east and north of the sky
        would do. That turns with the sky, and tells the Moon labels, the mosaic and GoTos how the picture lies."""
        if sky is None or not sky.axis_pulses or self.sky_angle is None:
            return self
        return replace(self, J=rotate_sky(self.J / (sky.cos_alt, 1.0), self.sky_angle), north=True)

    def for_pulses(self, sky: SkyAngle | None) -> "Calibration":
        """What guide pulses do now. `at` turns both axes with the picture. But when the mount goes on turning its Dec
        motor the same way after a flip, north is south now: the picture is turned too, so Dec stays as it was. And the
        camera of an alt-az mount turns with the axes: pulses that turn these always move the object the same way."""
        if sky is None:
            return self
        now = self.at(sky.read())
        if sky.axis_pulses and self.sky_angle is not None:  # (in_sky_directions, back)
            return replace(self, J=rotate_sky(self.J, -self.sky_angle) * (sky.cos_alt, 1.0), sky_angle=None)
        if sky.dec_follows is False and self.flipped(sky):
            now.J[:, 1] = self.J[:, 1]
        return now

    def dec_follows(self, before: "Calibration") -> bool | None:
        """Do this mount's north pulses go north on both sides of the pier? Two calibrations tell, `before` from the
        other side: the picture has turned by 180°, so RA must have turned round, and Dec too if they do. None: they are
        not from two sides, or the camera was turned in between."""
        if self.sky_angle is None or before.sky_angle is None or abs(self.turned_by(before.sky_angle)) <= 90:
            return None
        ra, dec = np.sum(self.J / np.hypot(*self.J) * before.J / np.hypot(*before.J), axis=0)  # cosines
        if ra > -TURNED_ROUND or abs(dec) < TURNED_ROUND:
            return None
        return bool(dec < 0)

    def north_is_up(self, solved: np.ndarray | None = None) -> bool | None:
        """Did the +N pulses go north, as a GoTo up in Dec does? On some mounts they go south on one side of the pier. A
        plate solve tells it (solved: its image px -> sky arcsec), else the mount's own Dec did. None: not known. A solve
        in which RA does not lie as in the calibration (from before a flip, or the camera was turned) tells nothing."""
        if solved is not None:
            goto = -np.linalg.inv(np.asarray(solved, float))  # (the object goes the other way than the telescope)
            ra, dec = np.sum(self.J / np.hypot(*self.J) * goto / np.hypot(*goto), axis=0)  # cosines
            if ra > TURNED_ROUND and abs(dec) > TURNED_ROUND:
                return bool(dec > 0)
        return self.north

    def on_sky(self, solved: np.ndarray | None = None) -> np.ndarray:
        """J in the directions of the sky, which are those of GoTos: the second column is north, whatever this mount's
        north pulses do."""
        return self.J * (1, -1) if self.north_is_up(solved) is False else self.J

    def turned_by(self, sky_angle: float | None) -> float:
        """How far the sky has turned since the calibration, degrees (0 when unknown)."""
        if sky_angle is None or self.sky_angle is None:
            return 0.0
        return wrap180(sky_angle - self.sky_angle)

    @property
    def angle_deg(self) -> float:
        return math.degrees(math.atan2(self.J[1, 0], self.J[0, 0]))

    @property
    def orthogonality_error_deg(self) -> float:
        a = math.atan2(self.J[1, 0], self.J[0, 0])
        b = math.atan2(self.J[1, 1], self.J[0, 1])
        d = abs((math.degrees(b - a) + 180) % 360 - 180)
        return abs(90 - d)

    @property
    def px_per_s(self) -> tuple[float, float]:
        return float(np.hypot(*self.J[:, 0]) * 1000), float(np.hypot(*self.J[:, 1]) * 1000)

    def px_per_arcsec(self, px_to_sky: np.ndarray, dec_deg: float, solved: bool = False) -> np.ndarray:
        """2x2, columns: how far the object moves (px) for a GoTo of one arcsec in RA and in Dec. The calibration gives
        only the directions. The distances come from the image scale (px_to_sky: image px -> sky arcsec): how fast a pulse
        moves a mount is the mount's own setting, and OnStep and Meade do not tell it. solved: px_to_sky is from a plate
        solve, so it also tells which way north is."""
        u = self.on_sky(px_to_sky if solved else None)
        u = u / np.hypot(*u)
        per_sky_arcsec = u / np.hypot(*(np.asarray(px_to_sky, float) @ u))
        return per_sky_arcsec * (math.cos(math.radians(dec_deg)), 1.0)  # (away from the equator RA is less sky)

    def pulses_for(self, d_px: np.ndarray) -> tuple[float, float]:
        ms = np.linalg.solve(self.J, d_px)
        return float(ms[0]), float(ms[1])


class CalibrationError(RuntimeError):
    pass


MAX_DRIFT = 0.5  # of the speed of the pulses: more than this is no drift, the mount does not track (or it was no pulse)
TELL_DRIFT = 0.15
MAX_NOT_SQUARE_DEG = 25.0  # RA and Dec are at right angles on the sky
TELL_BACKLASH_MS = 700
AXES = {"E": "East–west", "N": "North–south"}
MIN_DEC_CHANGE = 2.0  # arcsec: less in the mount's own Dec tells nothing (some give it in whole arcminutes)


@dataclass
class _Step:
    """One pulse of the calibration: its length, the time until the next position, and how far the object went."""
    ms: int
    s: float
    d: np.ndarray


def _steady(progress: list[float]) -> int:
    """The first pulses in a direction are lost while the gears turn round (backlash), and one more in part. The number of
    the first pulse that moved the telescope in full: the one after the first that did at least half as much as the
    best."""
    best = max(progress, default=0.0)
    return next((i + 1 for i, p in enumerate(progress) if p >= best / 2), len(progress))


def _went_north(decs: list[float | None]) -> bool | None:
    """The mount's own Dec (degrees) before the N pulses, after them, and after the S pulses back: did N go up?"""
    if None in decs:
        return None
    out, back = (decs[1] - decs[0]) * 3600, (decs[2] - decs[1]) * 3600
    if min(abs(out), abs(back)) < MIN_DEC_CHANGE or out * back > 0:
        return None
    return bool(out > 0)  # (asked with "is False": NumPy's own False would not do)


def calibrate(mount: Mount, tap: FrameTap, src: PositionSource, step_ms: int = 1000, min_px: float = 40.0,
              max_steps: int = 15, log_cb: Callable[[str], None] | None = None,
              sky: SkyAngle | None = None, stop: threading.Event | None = None) -> Calibration:
    """Learn how the object moves on the sensor when the mount is nudged. `stop` ends it (CalibrationError).

    Each axis goes out and comes back in half steps of step_ms. Only pulses that moved the telescope in full are
    counted (_steady), and those of both ways together tell the pulses from a drift, which goes on in one direction."""
    say = log_cb or (lambda s: log.info(s))
    stop = stop or threading.Event()
    ms, longest = max(100, step_ms // 2), max_steps * step_ms

    def pulse(direction: str) -> None:
        if not stop.is_set():
            mount.pulse_guide(direction, ms)
            stop.wait(ms / 1000 + 0.05)
            mount.wait_idle(timeout=30)
        if stop.is_set():
            raise CalibrationError("stopped")

    def where(missing: str = "object lost during calibration") -> tuple[np.ndarray, float]:
        times: list[float] = []
        cuts: list[list[str]] = []

        def point(f: Frame, _p: tuple[float, float]) -> None:
            times.append(f.exposure_start)
            cuts.append(src.cut)

        p = average_position(tap, src, seconds=0.4, on_point=point, stop=stop)
        if p is None:
            raise CalibrationError("stopped" if stop.is_set() else missing)
        cut = [c for c in cuts if c]
        if len(cut) > len(cuts) / 2:  # (now and then one: the ROI follows it)
            raise CalibrationError(f"the planet is cut off at the {' and '.join(cut[-1])} edge of the picture, so how far it moves "
                                   "cannot be measured. Bring it to the middle (or choose a larger Size on the Capture tab), "
                                   "and calibrate again")
        return np.array(p), float(np.median(times))

    def own_dec() -> float | None:
        try:
            return mount.get_radec()[1]
        except Exception as e:  # noqa: BLE001  (not needed for lock-on)
            log.info("calibration: the mount did not tell its Dec: %s", e)
            return None

    def go(direction: str, progress: Callable[[_Step], float], enough: Callable[[list[_Step], int], bool]
           ) -> tuple[list[_Step], int]:
        """Pulses until it is enough: all of them, and the number of the first that counts."""
        nonlocal p, t
        steps: list[_Step] = []
        while True:
            pulse(direction)
            q, u = where()
            steps.append(_Step(ms, u - t, q - p))
            p, t = q, u
            first = _steady([progress(x) for x in steps])
            if enough(steps, first):
                return steps, first
            if len(steps) * ms >= longest:
                return steps, len(steps)

    angle = sky.read() if sky is not None else None
    meridian = sky.meridian if sky is not None else None
    cols = []
    for plus, minus in (("E", "W"), ("N", "S")):
        # how it drifts, roughly: enough to tell a pulse that moved the telescope from one that did not
        p0, t0 = where("object not found")
        stop.wait(0.5)
        p, t = where()
        rough = (p - p0) / max(t - t0, 0.1)

        def by_pulses(steps: list[_Step]) -> np.ndarray:
            return sum((x.d - rough * x.s for x in steps), np.zeros(2))

        decs = [own_dec()] if plus == "N" else []
        out, i = go(plus, lambda x: float(np.hypot(*by_pulses([x]))),
                    lambda s, n: (np.hypot(*by_pulses(s)) >= min_px and np.hypot(*by_pulses(s[n:])) >= min_px * 0.4))
        gone = by_pulses(out)
        far = float(np.hypot(*gone))
        if far < min_px * 0.5 or i == len(out):
            raise CalibrationError(f"{plus} pulses moved the object only {far:.1f}px")
        u = gone / far
        if plus == "N":
            decs.append(own_dec())
        need = far - far / (len(out) - i + 1) / 4  # (back to within a quarter of a step or so)
        back, j = go(minus, lambda x: float(-u @ by_pulses([x])),
                     lambda s, n: -u @ by_pulses(s) >= need and -u @ by_pulses(s[n:]) >= min_px * 0.4)
        if j == len(back):
            raise CalibrationError(f"{minus} pulses did not bring the object back: it went {far:.0f}px with {plus}, and "
                                   f"{max(0.0, float(-u @ by_pulses(back))):.0f}px back")
        # D = ± v ms + drift s, for the pulses that count out and back
        a = np.array([[sum(x.ms for x in out[i:]), sum(x.s for x in out[i:])],
                      [-sum(x.ms for x in back[j:]), sum(x.s for x in back[j:])]], float)
        v, drift = np.linalg.solve(a, np.array([sum(x.d for x in out[i:]), sum(x.d for x in back[j:])]))
        speed, drifts = float(np.hypot(*v)) * 1000, float(np.hypot(*drift))
        if drifts > MAX_DRIFT * speed:
            raise CalibrationError(
                f"the object moves by itself ({drifts:.0f}px/s, and {speed:.0f}px/s with the {plus} and {minus} pulses). Is "
                "the mount tracking, and nothing else moving it? Or clouds or wind disturbed it: try again")
        lost = max(0.0, sum(x.ms for x in back) - float(-u @ sum(x.d - drift * x.s for x in back)) / speed * 1000)
        log.info("calibration: %s: %.1f px in %d ms, %.1f px/s, drift %.1f px/s, %.0f ms lost turning round", plus, far,
                 sum(x.ms for x in out), speed, drifts, lost)
        say(f"{AXES[plus]} is measured: the mount moves the picture by {speed:.0f} pixels a second"
            + (f". The object drifts by {drifts:.1f} pixels a second by itself (allowed for): is the tracking rate right for it?"
               if drifts > TELL_DRIFT * speed else "")
            + (f". Turning round from {plus} to {minus} takes {lost / 1000:.1f} s of pulses (backlash, allowed for): lock-on "
               "is slower there" if lost > TELL_BACKLASH_MS else ""))
        cols.append(v)
    decs.append(own_dec())
    cal = Calibration(np.column_stack(cols), angle, meridian, _went_north(decs))
    if cal.orthogonality_error_deg > MAX_NOT_SQUARE_DEG:
        raise CalibrationError(f"RA and Dec should be at right angles, but these are {cal.orthogonality_error_deg:.0f}° off. "
                               "Wind, clouds or a cable that pulls? Try again")
    cal = cal.in_sky_directions(sky)
    log.info("calibration: camera angle %.1f°, orthogonality error %.1f°", cal.angle_deg, cal.orthogonality_error_deg)
    if cal.north is False:
        say("This mount's north pulses go south" + (" on this side of the pier" if sky is None or sky.mount_type == "eq" else "")
            + " (allowed for)")
    return cal


# --------------------------------------------------------------------------- lock-on loop
GOTO_TIMEOUT_S = 60.0
GOTO_SETTLE_S = 0.5  # a telescope shakes a moment after a GoTo
FIND_AGAIN_S = 6.0  # the spot must be found again this long after a GoTo
LET_GO_AFTER = 5  # corrections in a row that did not help (see LockOn._not_helping)
LET_GO_WHY = (f"{LET_GO_AFTER} corrections in a row did not help, the error only grew. Calibrate again: the telescope "
              "may have changed sides of the pier, or the camera was turned. Or the mount is not tracking")
FLIP_WHY = ("the telescope has changed sides of the pier, and it is not known yet whether this mount's north and south "
            "change places then. Calibrate again: that also tells it for the next time")


@dataclass
class LockSettings:
    interval_s: float = 1.0
    kp: float = 0.7
    ki: float = 0.05
    deadband_px: float = 3.0
    max_pulse_ms: int = 2500
    lost_timeout_s: float = 5.0
    once: bool = False  # stop as soon as the object is on target (centre a clicked spot, then let go)


class SpotLost(OutsideError):
    pass


class LockOn:
    def __init__(self, engine: CaptureEngine, mount: Mount, cal: Calibration, src: PositionSource,
                 target: tuple[float, float], settings: LockSettings | None = None,
                 sky: SkyAngle | None = None) -> None:
        self.engine, self.mount, self.cal, self.src = engine, mount, cal, src
        self.sky = sky  # keeps the calibration up to date when the sky turns (alt-az, meridian flip)
        self.target = np.array(target, float)
        self.s = settings or LockSettings()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._integral = np.zeros(2)
        self._goto: np.ndarray | None = None  # for the way to a new spot, see aim()
        self._new_aim = False
        self._tries: list[tuple[np.ndarray, np.ndarray]] = []  # (error, how far it was corrected) since the last lock
        self.state = "idle"  # idle | moving | correcting | locked | centred | lost | let go | error
        self.lost = False  # nothing seen for lost_timeout_s (clouds): worth telling
        self.why = ""  # why it ended by itself (let go, error)
        self.error_px: np.ndarray | None = None
        self._there_at: float | None = None  # when the object first was on the target (since lock-on or a new spot)
        self.history: list[tuple[float, float, float]] = []  # (t, ex, ey): the averaged errors acted on
        # every frame's own error (t = exposure start), also while a correction pulse moves the field:
        # for watching (seeing jitter, the pulses acting), not for steering
        self.fast: list[tuple[float, float, float]] = []
        self.last_pulses = (0.0, 0.0)
        self.position: tuple[float, float] | None = None  # last measured position of the object

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def aim(self, x: float, y: float, px_per_arcsec: np.ndarray | None = None) -> None:
        """Bring this spot of the surface (sensor px in the latest frames) to the target. px_per_arcsec
        (Calibration.px_per_arcsec): a long way is made with one GoTo, and only the rest with pulses, which take
        three seconds for 19"."""
        self.src.aim(x, y)
        self._goto, self._new_aim, self._there_at = px_per_arcsec, True, None
        self.state = "correcting"  # (not "locked" until it has measured the new error)

    def _go(self, tap: FrameTap, px_per_arcsec: np.ndarray, e: np.ndarray) -> bool:
        """Move the object by e (px) with a GoTo, and find it again. False: the mount refused it."""
        d_ra, d_dec = np.linalg.solve(px_per_arcsec, e)
        self.state = "moving"
        try:
            self.mount.goto_offset(float(d_ra), float(d_dec))
            end = time.monotonic() + GOTO_TIMEOUT_S
            self._stop.wait(0.2)
            while self.mount.is_slewing():
                if self._stop.wait(0.1):
                    self.mount.abort()
                    return True
                if time.monotonic() > end:
                    raise MountError(f"the mount is still moving after {GOTO_TIMEOUT_S:.0f} s")
        except MountError as err:
            log.warning("GoTo to a clicked spot: %s", err)
            if self._stop.is_set():
                return True
            tell(f"The mount did not carry out a GoTo to the clicked spot ({err}). It goes there with small corrections, "
                 "which takes longer", key="GoTo to a clicked spot")
            return False
        self._stop.wait(GOTO_SETTLE_S)
        self._tries.clear()
        self._integral[:] = 0
        since, t0 = time.time(), time.monotonic()
        tap.clear()
        while not self._stop.is_set():
            f = tap.get(timeout=0.5)
            if f is not None and f.exposure_start >= since and f.roi_sure:
                if self.src.jumped(f, (float(e[0]), float(e[1]))):
                    return True
                # not where it should be: it may have gone only a part of the way, or not at all
                if time.monotonic() - t0 > 1.5 and self.src.jumped(f, (0.0, 0.0)):
                    return True
            if time.monotonic() - t0 > FIND_AGAIN_S:
                raise SpotLost("the spot was not found again after the GoTo. Click again. If this happens each time, "
                               "check the image scale (Setup tab: Image scale → Measure)")
        return True

    def start(self) -> None:
        self._stop.clear()
        self._tries.clear()
        self._thread = threading.Thread(target=self._run, name="lock-on", daemon=True)
        self._thread.start()

    def request_stop(self) -> None:
        """Stop without waiting for it."""
        self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.state = "idle"

    @property
    def rms_px(self) -> float:
        """How well it holds: over the last 30 errors, without those of the way to the target. nan: not there yet."""
        h = [p for p in self.history[-30:] if self._there_at is not None and p[0] >= self._there_at]
        if not h:
            return float("nan")
        return float(np.sqrt(np.mean([ex * ex + ey * ey for _, ex, ey in h])))

    def _record(self, f: Frame, p: tuple[float, float]) -> None:
        e = self.target - np.asarray(p, float)
        self.fast.append((f.exposure_start, float(e[0]), float(e[1])))
        if len(self.fast) > 30000:
            del self.fast[:-20000]

    def _not_helping(self, e: np.ndarray) -> bool:
        """Whether the corrections push the object away (e: the error now). With a calibration from the other side of
        the pier, or a camera that was turned since, each one makes the error bigger, until the object is gone.

        Errors that grow a few times in a row are not enough to tell: in poor seeing that happens several times an
        hour. So the picture must also not have moved the way it was pushed (sum: 1 when it did all of it, 0 when it
        did nothing, -1 when it went the opposite way)."""
        t = self._tries[-LET_GO_AFTER:]
        errors = [a for a, _ in t] + [e]
        size = [float(np.hypot(*a)) for a in errors]
        if (len(t) < LET_GO_AFTER or any(b <= a for a, b in zip(size, size[1:]))
                or size[-1] - size[0] <= 3 * self.s.deadband_px):
            return False
        pushed = sum(float(u @ u) for _, u in t)
        came = sum(float((a - b) @ u) for a, b, (_, u) in zip(errors, errors[1:], t))
        return came < 0.3 * pushed

    def _watch(self, tap: FrameTap, seconds: float) -> None:
        """Wait `seconds` (a pulse is running) while still measuring every frame for the live plot."""
        end = time.monotonic() + seconds
        while not self._stop.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return
            f = tap.get(timeout=min(left, 0.2))
            if f is None or not f.roi_sure:
                continue
            try:
                p = self.src.position(f)
            except Exception:  # noqa: BLE001
                p = None
            if p is not None:
                self._record(f, p)

    def _calibration(self) -> Calibration:
        return self.cal.for_pulses(self.sky)

    def _run(self) -> None:
        tap = self.engine.add_tap(64)
        last_ok = time.monotonic()
        try:
            while not self._stop.is_set():
                self._new_aim = False
                p = average_position(tap, self.src, seconds=self.s.interval_s, timeout=self.s.interval_s * 3,
                                     on_point=self._record, stop=self._stop)
                if self._stop.is_set():
                    break
                if self._new_aim:  # (another spot was clicked meanwhile)
                    continue
                if p is None:
                    self.state = "lost"
                    if time.monotonic() - last_ok > self.s.lost_timeout_s:
                        self._integral[:] = 0
                        self.lost = True
                    continue
                last_ok, self.lost = time.monotonic(), False
                if self.cal.flip_unknown(self.sky):
                    self.state, self.why = "let go", FLIP_WHY
                    break
                self.position = p
                e = self.target - np.array(p)
                self.error_px = e
                self.history.append((time.time(), float(e[0]), float(e[1])))
                del self.history[:-600]
                if np.hypot(*e) < self.s.deadband_px:
                    self._there_at = self._there_at or self.history[-1][0]
                    self.state = "locked"
                    self._tries.clear()
                    if self.s.once:
                        self.state = "centred"
                        break
                    continue
                goto, self._goto = self._goto, None
                if goto is not None and max(np.abs(self._calibration().pulses_for(e))) > self.s.max_pulse_ms:
                    if self._go(tap, goto, e):
                        last_ok = time.monotonic()
                        continue
                if self._not_helping(e):
                    self.state, self.why = "let go", LET_GO_WHY
                    log.warning("lock-on let go; errors: %s px", [np.round(a).tolist() for a, _ in self._tries[-9:]])
                    break
                self.state = "correcting"
                self._integral = np.clip(self._integral + e, -50, 50)
                u = self.s.kp * e + self.s.ki * self._integral
                cal = self._calibration()
                ms_ra, ms_dec = cal.pulses_for(u)
                ms_ra = float(np.clip(ms_ra, -self.s.max_pulse_ms, self.s.max_pulse_ms))
                ms_dec = float(np.clip(ms_dec, -self.s.max_pulse_ms, self.s.max_pulse_ms))
                self.last_pulses = (ms_ra, ms_dec)
                self._tries.append((e, cal.J @ (ms_ra, ms_dec)))
                del self._tries[:-30]
                if self._stop.is_set():
                    break
                if abs(ms_ra) >= 10:
                    self.mount.pulse_guide("E" if ms_ra > 0 else "W", int(abs(ms_ra)))
                if abs(ms_dec) >= 10:
                    self.mount.pulse_guide("N" if ms_dec > 0 else "S", int(abs(ms_dec)))
                self._watch(tap, max(abs(ms_ra), abs(ms_dec)) / 1000 + 0.05)  # (the pulse runs meanwhile)
                self.mount.wait_idle(timeout=30)
        except Exception as e:  # noqa: BLE001
            log.exception("lock-on")
            self.state, self.why = "error", str(e) or type(e).__name__
        finally:
            self.engine.remove_tap(tap)
