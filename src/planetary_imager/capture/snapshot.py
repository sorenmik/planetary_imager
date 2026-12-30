"""One picture as a PNG file, beside the recordings of the same object and day."""
from __future__ import annotations

import contextlib
from pathlib import Path

import cv2

from ..hardware.camera import Frame
from ..imaging.debayer import debayer
from .naming import capture_dir, unique, winjupos_stem
from .recording import RecordSpec


def save_snapshot(f: Frame, spec: RecordSpec) -> Path:
    """Save the frame's own pixels, 8 or 16 bits as they came from the camera, in colour from a colour camera. PNG loses
    nothing; it is not compressed, which takes two to three times as long (a recording may be running)."""
    data = debayer(f.data, f.bayer) if f.data.ndim == 2 and f.bayer else f.data
    ok, png = cv2.imencode(".png", data, [cv2.IMWRITE_PNG_COMPRESSION, 0])
    if not ok:
        raise ValueError("the picture could not be made into a PNG file")
    ts = f.timestamp + spec.time_correction_s
    path = unique(capture_dir(spec.out_dir, spec.target, ts) / f"{winjupos_stem(spec.target, ts, spec.ending)}.png")
    try:
        path.write_bytes(png)  # (not cv2.imwrite: on Windows it cannot write to a folder like "Billeder æøå")
    except OSError:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)  # (a full disk: half a picture is none)
        raise
    return path
