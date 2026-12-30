"""Recordings that were broken off: the program or the computer stopped while it recorded.

Such a recording keeps its first name, ``.recording-….ser.part``, and beside it lie the frame log and the settings as they were at
the first frame (``RecordingFile.begin``). `find` looks for them, `finish` gives them what the end of a recording gives: the frames'
times at the end of the file, the number of frames in its header, the WinJUPOS name, the ``.csv`` and the ``.txt``."""
from __future__ import annotations

import contextlib
import csv
import re
import struct
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from ..imaging.ser import COLOR_NAMES, HEADER_FMT, HEADER_SIZE, ticks_to_unix, unix_to_ticks
from .naming import unique, winjupos_stem, write_sidecar

RESTED_S = 60.0  # a file that was written to since then may still be recorded, by another copy of the program
LONGEST_S = 86400.0


@dataclass(frozen=True)
class Unfinished:
    path: Path
    target: str
    start: float  # its first frame, UTC seconds
    frames: int


def find(out_dir: Path) -> tuple[list[Unfinished], bool]:
    """(the recordings in <target>/<date>/ that were broken off, the oldest first; there may be more: one still changes)."""
    out, young = [], False
    for p in out_dir.glob("*/*/.recording-[0-9]*.ser*.part"):
        try:
            if abs(time.time() - p.stat().st_mtime) < RESTED_S:
                young = True
            else:
                head, n, *_ = _header(p)
                if n > 0:
                    out.append(Unfinished(p, p.parent.parent.name, _start(p, head), n))
        except (OSError, ValueError, struct.error):  # (nothing in it, or no SER file)
            continue
    return sorted(out, key=lambda u: u.start), young


def finish(path: Path) -> Path:
    """Finish one and return its new name. OSError when the disk or another program does not let it; it can be tried again then."""
    log, early = path.with_name(path.name.replace(".ser", ".csv")), path.with_suffix(".txt")
    head, n, frame, whole = _header(path)
    if n < 1:
        raise OSError(f"{path.name} holds no frame")
    end = HEADER_SIZE + n * frame
    times = _own_times(path, end, n) if whole else _logged_times(log, n)
    if times is not None:
        first, last = float(times[0]), float(times[-1])
    else:  # (nobody wrote them down: from the first frame to the last change of the file)
        first, last = _start(path, head), path.stat().st_mtime
        last = last if 0 <= last - first < LONGEST_S else first
    if not whole:
        with open(path, "r+b") as f:
            f.write(struct.pack(HEADER_FMT, *head[:7], n, *head[8:]))
            f.truncate(end)  # (half a frame)
            if times is not None:
                f.seek(end)
                f.write(np.array([unix_to_ticks(t) for t in times], "<i8").tobytes())
    info = _settings(early) or {"Camera": _text(head[9]), "Target": path.parent.parent.name, "Telescope": _text(head[10])}
    info.pop("Unfinished", None)
    done = unique(path.parent / f"{winjupos_stem(info.get('Target', ''), (first + last) / 2, info.pop('Tag', ''))}.ser")
    info["Frames"] = n
    if times is not None:
        info |= {"Duration_s": f"{last - first:.2f}", "FPS": f"{(n - 1) / (last - first):.2f}" if last > first else "0",
                 "Start_UTC": _iso(first), "Mid_UTC": _iso((first + last) / 2), "End_UTC": _iso(last)}
    if log.exists():
        _whole_lines(log)
        log.replace(done.with_suffix(".csv"))
    if done.with_suffix(".csv").exists():
        info["FrameLog"] = done.with_suffix(".csv").name
    write_sidecar(done.with_suffix(".txt"), info | {"BrokenOff": True})
    path.rename(done)  # (last: whatever goes wrong before, it is found again)
    with contextlib.suppress(OSError):
        early.unlink(missing_ok=True)
    return done


def _header(path: Path) -> tuple[tuple, int, int, bool]:
    """(the header's fields, the complete frames in the file, a frame's bytes, its frames' times are there already)."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = struct.unpack(HEADER_FMT, f.read(HEADER_SIZE))
    if head[0] != b"LUCAM-RECORDER":
        raise ValueError("not a SER file")
    planes = 3 if COLOR_NAMES.get(head[2]) in ("RGB", "BGR") else 1
    frame, said = head[4] * head[5] * planes * (1 if head[6] <= 8 else 2), head[7]
    if frame <= 0:
        raise ValueError("no size")
    if said > 0 and size == HEADER_SIZE + said * (frame + 8):  # (it was closed, and only its name is missing)
        return head, said, frame, True
    return head, (size - HEADER_SIZE) // frame, frame, False


def _start(path: Path, head: tuple) -> float:
    """The first frame's time: its second is in the file's name, the rest in the header (but not in the first second of a
    recording: until then the header has the time at which the file was made)."""
    second, exact = float(re.match(r"\.recording-(\d+)", path.name)[1]), ticks_to_unix(head[12])
    return exact if 0 <= exact - second < 1 else second


def _own_times(path: Path, at: int, n: int) -> np.ndarray:
    return np.array([ticks_to_unix(int(t)) for t in np.fromfile(path, "<i8", n, offset=at)])


def _logged_times(log: Path, n: int) -> np.ndarray | None:
    """The frames' times from the frame log. Its last second may be missing: those frames follow in the usual step."""
    known = []
    try:
        with open(log, newline="", encoding="utf-8", errors="replace") as f:
            rows = csv.reader(f)
            width = len(next(rows, []))
            for row in rows:
                if len(row) != width or row[0] != str(len(known) + 1):  # (the last line may be cut off)
                    break
                known.append(datetime.fromisoformat(row[1]).timestamp())
    except (OSError, ValueError, csv.Error):
        pass
    if len(known) < 2:
        return None
    t = np.array(known[:n])
    step = max(1e-6, float(np.median(np.diff(t)))) if len(t) > 1 else 0.0
    return np.concatenate([t, t[-1] + step * np.arange(1, n - len(t) + 1)])


def _whole_lines(log: Path) -> None:
    """Cut off a last line that was not written to its end."""
    data = log.read_bytes()
    if data and not data.endswith(b"\n"):
        log.write_bytes(data[:data.rfind(b"\n") + 1])


def _settings(early: Path) -> dict[str, str]:
    try:
        return dict(line.split("=", 1) for line in early.read_text(encoding="utf-8").splitlines() if "=" in line)
    except (OSError, UnicodeDecodeError):
        return {}


def _text(raw: bytes) -> str:
    return raw.rstrip(b"\0").decode(errors="replace")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")
