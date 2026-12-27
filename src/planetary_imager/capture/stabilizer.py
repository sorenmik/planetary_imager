"""Keeps the object still: software crop every frame + hardware ROI recentring.

Two modes:
* planet: follow the centre of the planet's disk (found in every frame).
* surface (Moon, Sun): the frame is full of surface, there is no disk to find. Each frame is matched
  against a reference frame (phase correlation on a small copy) and the crop follows the measured shift,
  so the same craters stay in the same place.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace

import numpy as np

from ..hardware.camera import Camera, Frame, Roi, shift_bayer
from ..imaging.tracking import FOLLOW_MIN_RESPONSE, follow_shift, frame_small_luma, locate_disk
from ..notices import tell
from .planet_watch import PlanetSize, sides_cut

log = logging.getLogger(__name__)

SURFACE_WIDTH = 320  # width of the small copy used for surface matching (px)
SURFACE_MIN_RESPONSE = FOLLOW_MIN_RESPONSE  # phase-correlation peak below this: no reliable match (cloud, blur)
SURFACE_GOOD_RESPONSE = 0.3  # above this the match is solid (shown as "good")
SURFACE_RESET_S = 3.0  # no reliable match for this long: start again from a new reference
COARSE = 128  # long side of the small copy the planet is looked for in (px): one for every frame, so it must be quick
KEEPER_MATCH_S = 0.12  # only the ROI keeper needs the match (at most 2 moves a second): no need for every frame


@dataclass
class StabilizerSettings:
    crop_enabled: bool = False
    margin: int = 64  # capture ROI = output + 2*margin (each side)
    # size of the saved (cropped) frame; None = capture ROI minus the margin on each side
    output: tuple[int, int] | None = None
    roi_keeper: bool = True
    keep_fraction: float = 0.25  # move ROI when offset > this fraction of the available slack
    min_move_interval_s: float = 0.5
    mode: str = "planet"  # "planet" or "surface"


class Stabilizer:
    def __init__(self, settings: StabilizerSettings | None = None) -> None:
        self.s = settings or StabilizerSettings()
        self._last_move = 0.0
        self._last_match = 0.0
        self._last_xy: tuple[int, int] | None = None
        self.roi_moves = 0
        # surface mode: small reference image, the frame centre it was taken at and when matching last worked
        self._ref: np.ndarray | None = None
        self._ref_setting: tuple | None = None  # the (exposure, gain) the reference was taken with
        self._last_good = 0.0
        self.surface_response = 0.0  # last phase-correlation peak (match quality, for display/tests)
        self.size = PlanetSize()  # planet mode: a moon is not taken for the planet
        self.paused = False  # surface mode: while the mount moves the field on purpose (centring, calibration)

    def pause(self, on: bool) -> None:
        """Surface mode: stop holding the field while the mount moves it on purpose; on resume, hold the
        field seen then (new reference)."""
        self.paused = on
        if not on:
            self.reset()

    def reset(self) -> None:
        """Forget the crop position and the surface reference (new ROI, mode change, ...)."""
        self._last_xy = None
        self._ref = None

    def output_size(self, capture_roi: Roi) -> tuple[int, int]:
        if not self.s.crop_enabled:
            return capture_roi.w, capture_roi.h
        if self.s.output is not None:
            # the size the user asked for, independent of the margin (never larger than what is read)
            w, h = min(self.s.output[0], capture_roi.w), min(self.s.output[1], capture_roi.h)
        else:
            w, h = capture_roi.w - 2 * self.s.margin, capture_roi.h - 2 * self.s.margin
        return max(16, w // 8 * 8), max(16, h // 2 * 2)

    def _track_surface(self, frame: Frame) -> tuple[float, float] | None:
        """Where the reference frame's centre is now (frame px), or None without a reliable match."""
        small, f = frame_small_luma(frame, SURFACE_WIDTH)
        roi = frame.roi
        now = time.monotonic()
        setting = frame.exposure_us, frame.gain
        dx = dy = r = 0.0
        if self._ref is not None and self._ref.shape == small.shape:
            dx, dy, r = follow_shift(self._ref, small)
            if setting != self._ref_setting and not r >= SURFACE_GOOD_RESPONSE:
                self._ref = None  # another exposure (the old one was perhaps burnt out): only a solid match counts
        if self._ref is None or self._ref.shape != small.shape:
            self._ref, self._last_good = small, now
            self._ref_setting = setting if frame.exposure_sure else None  # (None: only a solid match counts)
            self.surface_response = 1.0
            return roi.w / 2, roi.h / 2  # the reference defines the spot to hold still
        self.surface_response = max(0.0, r) if np.isfinite(r) else 0.0  # (below 0 the legend reads "paused")
        if not (np.isfinite(r) and np.isfinite(dx) and np.isfinite(dy)) or r < SURFACE_MIN_RESPONSE:
            if now - self._last_good > SURFACE_RESET_S:
                self._ref = None  # lost for a while (clouds, a slew): hold the field seen next instead
            return None
        self._last_good = now
        # the content moved by (dx, dy) small px since the reference; ROI moves of the keeper are included,
        # because they shift the content in the frame too
        return roi.w / 2 + dx / f[0], roi.h / 2 + dy / f[1]

    def process(self, frame: Frame, camera: Camera | None) -> Frame:
        data = frame.data
        roi = frame.roi
        px = py = None
        if self.s.mode == "surface":
            if self.paused:
                px, py = roi.w / 2, roi.h / 2  # plain centre crop, no ROI moves
                frame.meta["surface_match"] = -1.0  # (legend: paused)
            elif not self.s.crop_enabled and time.monotonic() - self._last_match < KEEPER_MATCH_S:
                frame.meta["surface_match"] = self.surface_response
            elif self.s.crop_enabled or self.s.roi_keeper:  # nothing to do otherwise: save the time
                self._last_match = time.monotonic()
                pos = self._track_surface(frame)
                frame.meta["surface_match"] = self.surface_response  # for the live view's legend
                if pos is not None:
                    px, py = pos
                    self._maybe_move_roi(frame, px, py, camera)
        else:
            disk = locate_disk(data, coarse=COARSE)  # runs for every frame in the acquisition thread: keep it cheap
            cut = [] if disk is None else sides_cut(disk.bbox, (0, 0, roi.w, roi.h), 0.5 * max(roi.w, roi.h) / COARSE)
            if disk is not None and disk.fill < 0.5 and self._is_planet(disk.bbox, not cut, roi):
                px, py = disk.cx, disk.cy  # frame px
                frame.meta["object"] = (roi.x + px, roi.y + py)  # binned sensor px
                frame.meta["disk_r"] = disk.radius
                x, y, bw, bh = disk.bbox
                frame.meta["disk_box"] = (roi.x + x, roi.y + y, bw, bh)
                frame.meta["disk_cut"] = cut  # (at the edges of what is read, not of the crop)
                self._maybe_move_roi(frame, px, py, camera)
            frame.meta["least_size"] = self.size.least / roi.bin  # for those who look closer (guiding.DiskSource)
        if not self.s.crop_enabled:
            return frame
        w, h = self.output_size(roi)
        if px is None:
            if self._last_xy is None:
                x0, y0 = (roi.w - w) // 2 & ~1, (roi.h - h) // 2 & ~1
            else:
                x0, y0 = self._last_xy
        else:
            x0 = int(round(px - w / 2)) & ~1
            y0 = int(round(py - h / 2)) & ~1
        x0 = max(0, min(roi.w - w, x0)) & ~1
        y0 = max(0, min(roi.h - h, y0)) & ~1
        self._last_xy = (x0, y0)
        # (a copy: a view would keep the whole sensor frame in memory for as long as the crop waits to be saved)
        cropped = data[y0:y0 + h, x0:x0 + w].copy()
        return replace(frame, data=cropped, roi=Roi(roi.x + x0, roi.y + y0, w, h, roi.bin),
                       bayer=shift_bayer(frame.bayer, x0, y0), meta=frame.meta)

    def _is_planet(self, box: tuple[int, int, int, int], whole: bool, roi: Roi) -> bool:
        return self.size.is_planet(max(box[2:]) * roi.bin, whole, time.monotonic())

    def _maybe_move_roi(self, frame: Frame, px: float, py: float, camera: Camera | None) -> None:
        if not self.s.roi_keeper or camera is None or not frame.roi_sure:
            return  # (a frame from before the last move: the object is no longer there in the ROI)
        roi = frame.roi
        now = time.monotonic()
        if now - self._last_move < self.s.min_move_interval_s:
            return
        if self.s.crop_enabled:
            slack_x, slack_y = self.s.margin, self.s.margin
        else:
            slack_x, slack_y = roi.w / 2, roi.h / 2
        dx, dy = px - roi.w / 2, py - roi.h / 2
        if abs(dx) > self.s.keep_fraction * slack_x or abs(dy) > self.s.keep_fraction * slack_y:
            nx, ny = int(round(roi.x + dx)) & ~1, int(round(roi.y + dy)) & ~1
            self._last_move = now
            try:
                new = camera.move_roi(nx, ny)
            except Exception as e:  # noqa: BLE001 (one refused move must not end the recording: the next may work)
                log.exception("moving the ROI")
                tell(f"The camera did not move its image area after the object: {e}", key="moving the ROI")
                return
            if (new.x, new.y) != (roi.x, roi.y):
                self.roi_moves += 1
                self._last_xy = None
