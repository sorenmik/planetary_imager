import numpy as np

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
