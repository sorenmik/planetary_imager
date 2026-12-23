"""SER video format (LUCAM-RECORDER), writer and reader.

Layout: 178-byte header, frames, optional trailer of int64 UTC timestamps
(.NET ticks: 100 ns since 0001-01-01). Data is little-endian; the header's LittleEndian
field is written as 0, matching FireCapture/SharpCap/AutoStakkert practice.
"""
from __future__ import annotations

import errno
import os
import struct
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HEADER_FMT = "<14s7i40s40s40sqq"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
assert HEADER_SIZE == 178

COLOR_IDS = {"MONO": 0, "RGGB": 8, "GRBG": 9, "GBRG": 10, "BGGR": 11, "RGB": 100, "BGR": 101}
COLOR_NAMES = {v: k for k, v in COLOR_IDS.items()}
_EPOCH_TICKS = 621355968000000000  # ticks at 1970-01-01


def unix_to_ticks(t: float) -> int:
    return _EPOCH_TICKS + int(round(t * 1e7))


def ticks_to_unix(ticks: int) -> float:
    return (ticks - _EPOCH_TICKS) / 1e7


HEADER_EVERY_S = 1.0  # how often the frame count in the header is brought up to date while recording


class SerWriter:
    def __init__(self, path: str | os.PathLike, width: int, height: int, color: str, bit_depth: int,
                 observer: str = "", instrument: str = "", telescope: str = "") -> None:
        if color not in COLOR_IDS:
            raise ValueError(color)
        self.path = Path(path)
        self.width, self.height, self.color = width, height, color
        self.bit_depth = bit_depth
        self.planes = 3 if color in ("RGB", "BGR") else 1
        self.bytes_pp = 1 if bit_depth <= 8 else 2
        self.observer, self.instrument, self.telescope = observer, instrument, telescope
        self.timestamps: list[int] = []
        # (unbuffered: frames are large anyway, and after a failed write on a full disk nothing is left behind in a
        # buffer that would fail again when the header is written)
        self._f = open(self.path, "wb", buffering=0)
        self._start: float | None = None
        self._put(self._header())  # (kept up to date, so the file can be read even if the program dies)
        self._header_t = time.monotonic()
        self._frame_bytes = self.width * self.height * self.planes * self.bytes_pp

    @property
    def frame_count(self) -> int:
        return len(self.timestamps)

    def _put(self, data) -> None:
        left = memoryview(data).cast("B")
        while left:
            n = self._f.write(left)  # (an unbuffered file may take less than it is given)
            if not n:
                raise OSError(errno.ENOSPC, "nothing more could be written", str(self.path))
            left = left[n:]

    def write(self, data: np.ndarray, timestamp: float) -> None:
        expect = (self.height, self.width) if self.planes == 1 else (self.height, self.width, 3)
        if data.shape != expect:
            raise ValueError(f"frame shape {data.shape} != {expect}")
        dt = np.uint8 if self.bytes_pp == 1 else np.dtype("<u2")
        if data.dtype != dt:
            data = data.astype(dt)
        if self._start is None:
            self._start = timestamp
        self._put(np.ascontiguousarray(data))  # (no copy: .tobytes() costs ~1-2 ms a frame)
        self.timestamps.append(unix_to_ticks(timestamp))
        if time.monotonic() - self._header_t > HEADER_EVERY_S:
            self._header_t = time.monotonic()
            self._f.seek(0)
            self._put(self._header())
            self._f.seek(0, os.SEEK_END)

    def _header(self) -> bytes:
        start = self._start if self._start is not None else datetime.now(timezone.utc).timestamp()
        utc = unix_to_ticks(start)
        local_offset = datetime.fromtimestamp(start).astimezone().utcoffset()
        local = utc + int(local_offset.total_seconds() * 1e7) if local_offset else utc
        return struct.pack(
            HEADER_FMT, b"LUCAM-RECORDER", 0, COLOR_IDS[self.color], 0, self.width, self.height,
            self.bit_depth, self.frame_count, self.observer.encode()[:40], self.instrument.encode()[:40],
            self.telescope.encode()[:40], local, utc,
        )

    def close(self) -> None:
        if self._f.closed:
            return
        end = HEADER_SIZE + self.frame_count * self._frame_bytes
        try:
            # the header first: it needs no new space, so a full disk still leaves a file that can be read (the
            # frame times at the end are optional in SER). Half a frame written before an error is cut off
            self._f.seek(0)
            self._put(self._header())
            self._f.seek(end)
            self._f.truncate()
            if self.timestamps:
                try:
                    self._put(np.asarray(self.timestamps, "<i8"))
                except OSError:
                    self._f.seek(end)
                    self._f.truncate()
                    raise
        finally:
            self._f.close()

    def abort(self) -> None:
        """Close and delete the file."""
        self._f.close()
        self.path.unlink(missing_ok=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class SerReader:
    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        self._f = open(self.path, "rb")
        h = struct.unpack(HEADER_FMT, self._f.read(HEADER_SIZE))
        if h[0] != b"LUCAM-RECORDER":
            raise ValueError("not a SER file")
        self.color = COLOR_NAMES.get(h[2], "MONO")
        self.width, self.height, self.bit_depth, self.frame_count = h[4], h[5], h[6], h[7]
        self.observer = h[8].rstrip(b"\0").decode(errors="replace")
        self.instrument = h[9].rstrip(b"\0").decode(errors="replace")
        self.telescope = h[10].rstrip(b"\0").decode(errors="replace")
        self.date_utc = ticks_to_unix(h[12]) if h[12] else None
        self.planes = 3 if self.color in ("RGB", "BGR") else 1
        self.bytes_pp = 1 if self.bit_depth <= 8 else 2
        self.frame_bytes = self.width * self.height * self.planes * self.bytes_pp
        self.timestamps: list[float] = []
        size = os.path.getsize(self.path)
        trailer = HEADER_SIZE + self.frame_count * self.frame_bytes
        if size >= trailer + 8 * self.frame_count and self.frame_count:
            self._f.seek(trailer)
            self.timestamps = [ticks_to_unix(int(t)) for t in np.frombuffer(self._f.read(8 * self.frame_count), "<i8")]

    def __len__(self) -> int:
        return self.frame_count

    def frame(self, i: int) -> np.ndarray:
        if not 0 <= i < self.frame_count:
            raise IndexError(i)
        self._f.seek(HEADER_SIZE + i * self.frame_bytes)
        buf = self._f.read(self.frame_bytes)
        dt = np.uint8 if self.bytes_pp == 1 else np.dtype("<u2")
        shape = (self.height, self.width) if self.planes == 1 else (self.height, self.width, 3)
        return np.frombuffer(buf, dt).reshape(shape)

    def close(self) -> None:
        self._f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
