"""Where the Moon is in the live preview, all the time: the backend of the live feature labels.

A thread plate solves the newest frame every few seconds (lunar.solver) and, in between, follows the
image's shift against the solved frame (tracking.follow_shift, a few ms). The result is a MoonFrame in
sensor px (binned, as the live view's overlays), so it stays right when the ROI moves. While the following
holds, a solve only has to confirm the place it gives (~0.05 s); the whole disk is searched (~0.5 s) at the
start, when the field was lost, and once a minute.

The image orientation for the solve comes from, in order: the last solve (if recent), the mount
calibration, or nothing (then every angle and both mirrorings are searched, ~3 s, once).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import replace
from typing import Callable

import numpy as np

from ..hardware.camera import Frame
from ..imaging.tracking import (FOLLOW_MIN_RESPONSE, follow_shift, frame_small_luma, frame_to_small, small_luma,
                                small_to_frame)
from .ephemeris import MoonView
from .frame import MoonFrame
from .maps import LunarMaps

log = logging.getLogger(__name__)


def conformal(m: np.ndarray, scale: float | None = None) -> np.ndarray:
    """Only the turn and the mirroring of the 2x2 matrix m, at `scale` arcsec per px (None: m's mean scale).
    A mount calibration is measured with guide pulses or GoTos, so its axes are a little skewed and off in
    length; the solver only turns the matrix it is given and would keep that error in its result (names
    right at the centre and ever further off toward the edges), and the next solves start from that one."""
    u, sv, vt = np.linalg.svd(np.asarray(m, float))
    return (float(np.mean(sv)) if scale is None else scale) * (u @ vt)

SOLVE_WIDTH = 800  # px: the frame is shrunk to this width for the solve (the solver works at ~2 km/px)
TRACK_WIDTH = 320  # px: small copies for following the shift between solves
# The matching is circular: after a move of 80 % of the frame (a mosaic step) it can report -20 % with a
# response of up to 0.15, and the labels would sit a whole frame off. Right matches gave >= 0.21 for the usual
# small drift (640 x 480, noisy, in 5" seeing; ~0.9 at full frame). So: below MIN_RESPONSE never; below
# STRONG_RESPONSE only a shift close to the last one followed (a jump that big is a slew: solve again)
MIN_RESPONSE = FOLLOW_MIN_RESPONSE
STRONG_RESPONSE = 0.3
JUMP = 0.15  # of the frame's shorter side, from the last shift followed
# ... and never a shift of more than this much of the frame along either axis: the correlation is circular,
# so a move of 54 % of the frame was once followed as -46 % with a strong response (0.38). Moves of a
# quarter of the frame are solved again anyway (WHOLE_MOVE)
MAX_SHIFT = 0.4
# no match for this long: solve again at once. Short: after a slew (a mosaic tile, a Go to) the new field has
# to be solved before the recording starts (~2 s after the slew), as solves pause while recording
LOST_S = 0.5
REUSE_ORIENTATION_S = 300.0  # a solve this recent gives the orientation for the next one
WHOLE_EVERY_S = 60.0  # while following: search the whole disk again this often, else only around the place
WHOLE_MOVE = 0.25  # ... and when the field has moved by this much of the frame since (then also at once)


class MoonTracker:
    def __init__(self, latest: Callable[[], Frame | None], view: Callable[[], MoonView],
                 maps: Callable[[], LunarMaps | None], scale: Callable[[], float],
                 orientation: Callable[[], np.ndarray | None] = lambda: None,
                 paused: Callable[[], bool] = lambda: False,
                 solve_every_s: float = 10.0, track_hz: float = 8.0) -> None:
        """latest: newest frame. view: the Moon now. maps: the reference maps (None: not there yet).
        scale: arcsec per (binned) sensor px. orientation: sensor px -> sky (east, north) arcsec from the
        mount calibration, or None. paused: no solves (e.g. while recording; following goes on)."""
        self.latest, self.view, self.maps, self.scale = latest, view, maps, scale
        self.orientation, self.paused = orientation, paused
        self.solve_every_s, self.track_hz = solve_every_s, track_hz
        self._lock = threading.Lock()
        self._solved: MoonFrame | None = None  # sensor px, at the moment of the solve
        self._ref: np.ndarray | None = None  # small copy of the solved frame
        self._ref_roi = None
        self._shift = np.zeros(2)  # content shift since the solve, sensor px
        # the image's real scale over the one `scale` gives, as the last solve measured it (lunar.solver's
        # scale check): the next solves start from it
        self.scale_factor = 1.0
        self._followed: Frame | None = None  # the frame the last _follow() matched (None: it did not)
        # the last whole-disk solve: (time.time(), its runner-up score, the Moon's centre in frame px)
        self._whole: tuple | None = None
        self.t_solved = 0.0  # time.time() of the last good solve
        self.t_tracked = 0.0  # last frame that matched the solved one
        self.solving = False
        self.status = "starting"
        self.last_message = ""
        self.solves = self.failures = 0
        self._fails_in_row = 0
        self._next_try = 0.0  # after failed solves: wait longer and longer (a featureless or dark field)
        self._cache: tuple | None = None  # (key, MoonFrame) of the last frame_for()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- state ------------------------------------------------------------------------
    @property
    def frame(self) -> MoonFrame | None:
        """The Moon in sensor px now (None: not solved yet)."""
        with self._lock:
            if self._solved is None:
                return None
            return self._solved.shifted(*self._shift)

    def frame_for(self, f: Frame | None, fallback: bool = True) -> MoonFrame | None:
        """The Moon in sensor px for exactly this frame: its own shift against the solved frame (a few ms),
        so labels drawn on it sit still on the image even when the stabiliser holds the image still and the
        thread's own following lags behind. When the frame cannot be matched: `frame` (fallback), or None.
        Labels need fallback=False: right after a slew the thread still counts as tracking for a moment
        (LOST_S), and the last field's labels would be drawn on the new one."""
        with self._lock:
            solved, ref, roi0 = self._solved, self._ref, self._ref_roi
        if solved is None:
            return None
        if f is None or ref is None or not f.roi_sure:
            return self.frame if fallback else None
        key = (id(ref), f.seq, f.roi)
        c = self._cache
        if c is not None and c[0] == key:
            return c[1]
        small, sc = frame_small_luma(f, TRACK_WIDTH)
        if small.shape != ref.shape or f.roi.bin != roi0.bin:
            return self.frame if fallback else None
        shift = self._match(ref, small, sc, f, roi0)
        if shift is None:
            return self.frame if fallback else None
        fr = solved.shifted(*shift)
        self._cache = (key, fr)
        return fr

    def _match(self, ref: np.ndarray, small: np.ndarray, sc: tuple[float, float], f: Frame, roi0
               ) -> np.ndarray | None:
        """The content's shift (sensor px) of frame f against the solved frame, or None if the match is not
        to be trusted (see MIN_RESPONSE)."""
        dx, dy, r = follow_shift(ref, small)
        if not (np.isfinite(r) and r >= MIN_RESPONSE and np.isfinite(dx) and np.isfinite(dy)):
            return None
        if abs(dx) > MAX_SHIFT * small.shape[1] or abs(dy) > MAX_SHIFT * small.shape[0]:
            return None  # a shift s cannot be told from s - the frame's size: not trusted near half of it
        # content moved (dx, dy) in the frame; an ROI move shifts the frame itself on the sensor
        shift = np.array([dx / sc[0] + f.roi.x - roi0.x, dy / sc[1] + f.roi.y - roi0.y])
        with self._lock:
            last = self._shift.copy()
        if r < STRONG_RESPONSE and math.dist(shift, last) > JUMP * min(f.data.shape[:2]):
            return None
        return shift

    @property
    def fails_in_row(self) -> int:
        """Solves that failed since the last good one."""
        return self._fails_in_row

    @property
    def tracking(self) -> bool:
        """The current frames still match the solved field."""
        return self._solved is not None and time.time() - self.t_tracked < LOST_S

    # -- thread -----------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="moon-tracker", daemon=True)
        self._thread.start()

    def stop(self, wait: bool = False) -> None:
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(timeout=20)

    def reset(self) -> None:
        """Forget the solve (e.g. the camera was turned)."""
        with self._lock:
            self._solved, self._ref, self._whole = None, None, None

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.step()
            except Exception:  # noqa: BLE001
                log.exception("moon tracker")
                self.status = "error (see log)"
            self._stop.wait(max(0.02, 1 / self.track_hz - (time.monotonic() - t0)))

    def step(self) -> None:
        f = self.latest()
        if f is None:
            self.status = "no frames"
            return
        if not f.roi_sure:
            return  # just after an ROI move: which part of the sensor it shows is not known
        followed = self._follow(f)
        now = time.time()
        # moved far since the solve (a slew, a click to centre): solve the new field at once rather than
        # wait, the following only gets weaker from here
        with self._lock:
            moved = followed and math.hypot(*self._shift) > WHOLE_MOVE * max(f.data.shape[:2])
        due = self._solved is None or not followed and now - self.t_tracked > LOST_S \
            or now - self.t_solved > self.solve_every_s or moved
        if due and not self.paused() and now >= self._next_try:
            self._solve(f)

    # -- following the shift between solves ----------------------------------------------
    def _follow(self, f: Frame) -> bool:
        ref, roi0 = self._ref, self._ref_roi
        self._followed = None
        if ref is None:
            return False
        small, sc = frame_small_luma(f, TRACK_WIDTH)
        if small.shape != ref.shape or f.roi.bin != roi0.bin:
            return False  # other ROI size or binning: needs a new solve
        shift = self._match(ref, small, sc, f, roi0)
        if shift is None:
            return False
        with self._lock:
            self._shift = shift
        self.t_tracked = time.time()
        self._followed = f
        return True

    # -- solving ------------------------------------------------------------------------
    def _px_to_sky(self) -> tuple[np.ndarray | None, str]:
        with self._lock:
            solved = self._solved
        if solved is not None and time.time() - self.t_solved < REUSE_ORIENTATION_S and self._fails_in_row < 2:
            return solved.px_to_sky, "last solve"
        m = self.orientation()
        if m is not None and self._fails_in_row < 3:
            return conformal(np.asarray(m, float), self.scale() * self.scale_factor), "mount calibration"
        return None, "unknown"

    def _solve(self, f: Frame) -> None:
        from .solver import solve

        maps = self.maps()
        if maps is None:
            self.status = "waiting for the Moon maps"
            return
        scale = self.scale() * self.scale_factor
        m, source = self._px_to_sky()
        blind = m is None
        if blind:  # any start: the scale is what matters; all angles and mirrorings are tried
            m = np.array([[-scale, 0.0], [0.0, -scale]])
        img, k = small_luma(f.data, SOLVE_WIDTH)  # k: small px per frame px, along x and y
        self.solving = True
        self.status = "solving (orientation unknown: all angles, ~3 s)" if blind else "solving"
        # followed since a solve whose orientation is used, not long after a whole-disk solve of about
        # this field: the solver only has to look around the place the following gives
        near, whole, fr = None, self._whole, self.frame
        if source == "last solve" and self._followed is f and fr is not None and whole is not None \
                and time.time() - whole[0] < WHOLE_EVERY_S:
            c = (fr.centre[0] - f.roi.x, fr.centre[1] - f.roi.y)
            if math.dist(c, whole[2]) < WHOLE_MOVE * max(f.data.shape[:2]):
                near = (frame_to_small(*c, k), whole[1])
        try:
            sol = solve(img, self.view(), maps, m @ np.diag([1 / k[0], 1 / k[1]]), known_orientation=not blind,
                        near=near)
        finally:
            self.solving = False
        self.last_message = sol.message
        if not sol.ok:
            self.failures += 1
            self._fails_in_row += 1
            self._next_try = time.time() + min(30.0, 2.0 ** (self._fails_in_row - 1))  # 1, 2, 4 … s
            self.status = f"not solved: {sol.message}"
            return
        fr = sol.frame
        # small px -> sensor px of this frame
        cx, cy = small_to_frame(*fr.centre, k)
        cx, cy = cx + f.roi.x, cy + f.roi.y
        solved = replace(fr, px_to_sky=fr.px_to_sky @ np.diag(k), centre=(cx, cy))
        ref, _ = frame_small_luma(f, TRACK_WIDTH)
        with self._lock:
            self._solved, self._ref, self._ref_roi = solved, ref, f.roi
            self._shift = np.zeros(2)
            if not sol.near:
                self._whole = (time.time(), sol.runner_up, (cx - f.roi.x, cy - f.roi.y))
        self.t_solved = self.t_tracked = time.time()
        self.solves += 1
        self._fails_in_row = 0
        # the real scale against the one the optics give (each solve's own check measures it afresh)
        self.scale_factor = math.sqrt(abs(np.linalg.det(solved.px_to_sky))) / self.scale()
        self.status = f"solved (score {sol.score:.2f}, {sol.seconds:.1f} s, orientation from {source})"

    @property
    def scale_off(self) -> float | None:
        """How far the image's real scale is from the one the optics give (e.g. 0.03 = 3 % coarser), if the
        solves found it off by more than the solver's tolerance; else None."""
        from .solver import SolveSettings

        f = self.scale_factor
        return f - 1 if self._solved is not None and abs(math.log(f)) > math.log(1 + SolveSettings.scale_tolerance) \
            else None
