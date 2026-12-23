import errno
import os

import numpy as np
import pytest

from planetary_imager.imaging import ser
from planetary_imager.imaging.ser import HEADER_SIZE, SerReader, SerWriter


def test_header_size():
    assert HEADER_SIZE == 178


def test_roundtrip_bayer16(tmp_path):
    p = tmp_path / "a.ser"
    rng = np.random.default_rng(0)
    frames = [rng.integers(0, 65535, (48, 64), dtype=np.uint16) for _ in range(5)]
    with SerWriter(p, 64, 48, "RGGB", 16, observer="me") as w:
        for i, f in enumerate(frames):
            w.write(f, 1_700_000_000.0 + i * 0.01)
    r = SerReader(p)
    assert (r.width, r.height, r.bit_depth, r.color, len(r)) == (64, 48, 16, "RGGB", 5)
    assert r.observer == "me"
    for i, f in enumerate(frames):
        assert np.array_equal(r.frame(i), f)
    assert abs(r.timestamps[3] - (1_700_000_000.03)) < 1e-6
    assert p.stat().st_size == 178 + 5 * 64 * 48 * 2 + 5 * 8
    r.close()


def test_roundtrip_bgr8(tmp_path):
    p = tmp_path / "b.ser"
    f = np.arange(16 * 8 * 3, dtype=np.uint8).reshape(8, 16, 3)
    with SerWriter(p, 16, 8, "BGR", 8) as w:
        w.write(f, 1.0e9)
    with SerReader(p) as r:
        assert r.color == "BGR" and np.array_equal(r.frame(0), f)


def test_file_can_be_read_while_it_is_written(tmp_path, monkeypatch):
    """The program or the computer dies while recording: the frames up to the last second are there."""
    p = tmp_path / "a.ser"
    f = np.arange(64 * 48, dtype=np.uint16).reshape(48, 64)
    w = SerWriter(p, 64, 48, "MONO", 16)
    with SerReader(p) as r:
        assert len(r) == 0
    monkeypatch.setattr(ser, "HEADER_EVERY_S", 0.0)
    for i in range(3):
        w.write(f + i, 1.7e9 + i)
    monkeypatch.setattr(ser, "HEADER_EVERY_S", 1e9)
    w.write(f, 1.7e9 + 3)
    with SerReader(p) as r:  # (not closed)
        assert len(r) == 3 and (r.width, r.height, r.bit_depth) == (64, 48, 16)
        assert np.array_equal(r.frame(2), f + 2)
    w.close()
    with SerReader(p) as r:
        assert len(r) == 4 and len(r.timestamps) == 4


class SmallDisk:
    """A file on a disk with room for `room` bytes, that takes at most 1000 bytes at a time."""

    def __init__(self, f, room):
        self.f, self.room = f, room

    def write(self, data):
        left = self.room - self.f.tell()
        if left <= 0:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return self.f.write(memoryview(data)[:min(left, 1000)])

    def __getattr__(self, name):
        return getattr(self.f, name)


def test_full_disk_keeps_the_whole_frames(tmp_path):
    p = tmp_path / "a.ser"
    f = np.arange(64 * 48, dtype=np.uint8).reshape(48, 64)
    w = SerWriter(p, 64, 48, "MONO", 8)
    w._f = SmallDisk(w._f, HEADER_SIZE + 3 * f.size + 100)  # full in the middle of the fourth frame
    for i in range(3):
        w.write(f + i, 1.7e9 + i)
    with pytest.raises(OSError):
        w.write(f, 1.7e9 + 3)
    try:  # (no room for the times either, or just enough: 100 bytes hold those of 3 frames)
        w.close()
    except OSError:
        pass
    with SerReader(p) as r:
        assert len(r) == 3 and np.array_equal(r.frame(2), f + 2)
    assert p.stat().st_size == HEADER_SIZE + 3 * f.size + 3 * 8


def test_no_room_for_the_times(tmp_path):
    p = tmp_path / "a.ser"
    f = np.zeros((48, 64), np.uint8)
    w = SerWriter(p, 64, 48, "MONO", 8)
    w._f = SmallDisk(w._f, HEADER_SIZE + 2 * f.size + 5)
    w.write(f, 1.7e9)
    w.write(f, 1.7e9 + 1)
    with pytest.raises(OSError):
        w.close()
    assert w._f.closed and p.stat().st_size == HEADER_SIZE + 2 * f.size
    with SerReader(p) as r:
        assert len(r) == 2
