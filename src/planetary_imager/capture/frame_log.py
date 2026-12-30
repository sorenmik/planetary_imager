"""A per-frame log next to each SER file: time, sharpness, position and brightness of every frame.

``2026-12-21-2112_4-Jupiter.csv`` beside ``2026-12-21-2112_4-Jupiter.ser``, one row per frame in the same order:

    frame,utc,t_s,sharpness,x,y,level,roi_x,roi_y,cut

* ``frame``: 1-based, as stacking programs number them;
* ``utc``: the frame's time as written into the SER file; ``t_s``: seconds since the first frame;
* ``sharpness``: variance of the Laplacian over the mean squared, on a half-size copy of the planet's
  box (of the whole frame for the Moon and the Sun): high when the seeing was steady. Only comparable
  within one file;
* ``x``, ``y``: the planet's centre in the frame, pixels (empty when no disk was found);
* ``level``: mean brightness of the box (ADU): drops when cloud passes;
* ``roi_x``, ``roi_y``: where the frame's top left corner was on the sensor (binned pixels). It moves when the
  image area follows the planet: hot pixels and dust stay on the sensor, so this tells where they are in each frame;
* ``cut``: ``no`` when the whole planet is in the frame, else the edges that cut it off (``left``, ``left+top``). Empty when no
  disk was found: with a ``sharpness`` in the same row the planet was not seen, without one nobody looked.

It shows how the seeing went through the capture without opening the video, and lets a later tool pick its
best part. The values are worked out in the writer thread; when it falls behind (the write buffer more than
half full) a row keeps its time and place and leaves the measurements empty rather than slow the recording down.
"""
from __future__ import annotations

import csv
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from .planet_watch import sides_cut

SAVE_EVERY_S = 1.0
HEADER = ("frame", "utc", "t_s", "sharpness", "x", "y", "level", "roi_x", "roi_y", "cut")


def frame_values(data: np.ndarray, meta: dict, roi) -> tuple[float, float | None, float | None, float]:
    """(sharpness, x, y, level) of one recorded frame (raw Bayer, mono or debayered)."""
    x = y = None
    box = data
    if "object" in meta:
        ox, oy = meta["object"]
        x, y = ox - roi.x, oy - roi.y
        r = meta.get("disk_r") or 0
        if r:
            h, w = data.shape[:2]
            m = int(1.2 * r) + 4
            x0, y0 = max(0, int(x) - m) & ~1, max(0, int(y) - m) & ~1
            box = data[y0:min(h, int(y) + m), x0:min(w, int(x) + m)]
    if box.ndim == 3:
        box = cv2.cvtColor(box, cv2.COLOR_BGR2GRAY)
    if min(box.shape[:2]) < 8:
        return 0.0, x, y, float(box.mean()) if box.size else 0.0
    # half size (a Bayer cell becomes one pixel: no colour pattern in the sharpness)
    small = cv2.resize(box, (box.shape[1] // 2, box.shape[0] // 2), interpolation=cv2.INTER_AREA).astype(np.float32)
    mu = float(small.mean()) + 1e-6
    lap = cv2.Laplacian(small, cv2.CV_32F, ksize=3)
    return float(lap.var()) / (mu * mu), x, y, mu


def cut_text(meta: dict, roi) -> str:
    """At which edges of the recorded frame the planet is cut off, "no" when it is whole, "" when none was found."""
    if "disk_box" not in meta:
        return ""
    # (disk_cut: at the edges of what the camera read. A crop can cut it off, too)
    sides = dict.fromkeys([*meta.get("disk_cut", ()), *sides_cut(meta["disk_box"], (roi.x, roi.y, roi.w, roi.h), -0.5)])
    return "+".join(sides) or "no"


class FrameLog:
    """Rows written as frames are written to the SER file; renamed with it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._f = open(path, "w", newline="", encoding="utf-8")
        self._w = csv.writer(self._f)
        self._w.writerow(HEADER)
        self._t0: float | None = None
        self._saved_t = time.monotonic()
        self.n = 0

    def add(self, ts: float, values: tuple | None, roi, cut: str = "") -> None:
        if self._t0 is None:
            self._t0 = ts
        self.n += 1
        utc = datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")
        row = [self.n, utc, f"{ts - self._t0:.4f}"]
        if values is None:
            row += ["", "", "", ""]
        else:
            sh, x, y, lv = values
            row += [f"{sh:.6g}", "" if x is None else f"{x:.1f}", "" if y is None else f"{y:.1f}", f"{lv:.1f}"]
        self._w.writerow([*row, roi.x, roi.y, cut])
        if time.monotonic() - self._saved_t > SAVE_EVERY_S:  # (what is still in the buffer is lost when the program dies)
            self._saved_t = time.monotonic()
            self._f.flush()

    def abort(self) -> None:
        """Close and delete the file. One that cannot be deleted stays: that is no reason to call a recording failed."""
        for step in (self._f.close, lambda: self.path.unlink(missing_ok=True)):
            try:
                step()
            except OSError:  # (a full disk; a virus scanner that holds the file)
                pass

    def close(self, final: Path | None = None) -> Path:
        self._f.close()
        if final is not None and final != self.path:
            self.path.replace(final)
            self.path = final
        return self.path
