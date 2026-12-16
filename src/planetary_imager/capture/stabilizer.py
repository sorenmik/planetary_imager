"""Keeps the planet centred: software crop every frame + hardware ROI recentring."""
from __future__ import annotations

import time
from dataclasses import dataclass, replace

from ..hardware.camera import Camera, Frame, Roi, shift_bayer
from ..imaging.debayer import luma
from ..imaging.tracking import find_disk


@dataclass
class StabilizerSettings:
    crop_enabled: bool = False
    margin: int = 64  # capture ROI = output + 2*margin (each side)
    # size of the saved (cropped) frame; None = capture ROI minus the margin on each side
    output: tuple[int, int] | None = None
    roi_keeper: bool = True
    keep_fraction: float = 0.25  # move ROI when offset > this fraction of the available slack
    min_move_interval_s: float = 0.5


class Stabilizer:
    def __init__(self, settings: StabilizerSettings | None = None) -> None:
        self.s = settings or StabilizerSettings()
        self._last_move = 0.0
        self._last_xy: tuple[int, int] | None = None
        self.roi_moves = 0

    def output_size(self, capture_roi: Roi) -> tuple[int, int]:
        if not self.s.crop_enabled:
            return capture_roi.w, capture_roi.h
        if self.s.output is not None:
            # the size the user asked for, independent of the margin (never larger than what is read)
            w, h = min(self.s.output[0], capture_roi.w), min(self.s.output[1], capture_roi.h)
        else:
            w, h = capture_roi.w - 2 * self.s.margin, capture_roi.h - 2 * self.s.margin
        return max(16, w // 8 * 8), max(16, h // 2 * 2)

    def process(self, frame: Frame, camera: Camera | None) -> Frame:
        data = frame.data
        lum, sc = luma(data, max_side=800)
        disk = find_disk(lum)
        roi = frame.roi
        if disk is not None and disk.fill < 0.5:
            px, py = (disk.cx + 0.5) / sc - 0.5, (disk.cy + 0.5) / sc - 0.5  # frame px
            frame.meta["object"] = (roi.x + px, roi.y + py)  # binned sensor px
            frame.meta["disk_r"] = disk.radius / sc
            self._maybe_move_roi(frame, px, py, camera)
        else:
            px = py = None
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
        cropped = data[y0:y0 + h, x0:x0 + w]
        return replace(frame, data=cropped, roi=Roi(roi.x + x0, roi.y + y0, w, h, roi.bin),
                       bayer=shift_bayer(frame.bayer, x0, y0), meta=frame.meta)

    def _maybe_move_roi(self, frame: Frame, px: float, py: float, camera: Camera | None) -> None:
        if not self.s.roi_keeper or camera is None:
            return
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
            new = camera.move_roi(nx, ny)
            if (new.x, new.y) != (roi.x, roi.y):
                self.roi_moves += 1
                self._last_xy = None
            self._last_move = now
