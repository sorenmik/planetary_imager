"""The Moon maps: those that come with the program, and their download from source: broken off, damaged, tried again,
and only for the Moon. (No test here uses the network.)"""
import io
import os
import threading
import time
import urllib.error

import cv2
import numpy as np
import pytest

from planetary_imager.lunar import maps


class Nasa:
    """Stands in for NASA's server: small maps; `cut` bytes missing at the end, or `garbage` of the right length."""

    def __init__(self):
        dem = np.random.default_rng(1).normal(size=(90, 180)).astype(np.float32)
        self.files = {maps.ALBEDO_FILE: cv2.imencode(".tif", np.full((90, 180, 3), 128, np.uint8))[1].tobytes(),
                      maps.DEM_FILE: cv2.imencode(".tif", dem)[1].tobytes()}
        self.cut, self.garbage, self.offline, self.asked = 0, False, False, []

    def __call__(self, req, timeout=None):
        name = req.full_url.rsplit("/", 1)[1]
        self.asked.append(name)
        if self.offline:
            raise urllib.error.URLError("no internet")
        body = self.files[name]
        r = io.BytesIO(b"x" * len(body) if self.garbage else body[:len(body) - self.cut])
        r.headers = {"Content-Length": str(len(body))}
        return r


@pytest.fixture
def nasa(tmp_path, monkeypatch):
    monkeypatch.setattr(maps, "data_dir", lambda: tmp_path / "lunar")
    monkeypatch.setattr(maps, "BUNDLED", tmp_path / "program" / maps.CACHE_NAME)
    monkeypatch.setattr(maps, "_damaged", set())
    monkeypatch.setattr(maps, "_maps", None)
    monkeypatch.setattr(maps, "_status", "not loaded")
    n = Nasa()
    monkeypatch.setattr(maps.urllib.request, "urlopen", n)
    return n


def _files(tmp_path):
    return sorted(p.name for p in (tmp_path / "lunar").rglob("*") if p.is_file())


def test_download(nasa, tmp_path):
    said = []
    m = maps.ensure(said.append)
    assert m is not None and maps.loaded() and said[-1] == "Moon maps ready"
    assert _files(tmp_path) == [maps.CACHE_NAME]
    assert maps.ensure() is m and len(nasa.asked) == 2  # (once)


@pytest.mark.parametrize("fault", ["cut", "garbage", "offline"])
def test_failed_download_leaves_nothing_and_works_the_next_time(nasa, tmp_path, fault):
    setattr(nasa, fault, 100 if fault == "cut" else True)
    said = []
    assert maps.ensure(said.append) is None
    assert "failed" in said[-1] and "try again" in said[-1]
    assert not maps.available() and _files(tmp_path) == []
    setattr(nasa, fault, 0)
    assert maps.ensure() is not None and _files(tmp_path) == [maps.CACHE_NAME]


@pytest.mark.parametrize("damage", ["cut", "garbage", "empty", "other file"])
def test_damaged_maps_are_downloaded_again(nasa, tmp_path, monkeypatch, damage):
    maps.ensure()
    monkeypatch.setattr(maps, "_maps", None)
    p = maps.cache_path()
    good = p.read_bytes()
    if damage == "other file":
        np.savez(p, something=np.zeros(3))
    else:
        p.write_bytes({"cut": good[:len(good) // 2], "garbage": b"x" * 1000, "empty": b""}[damage])
    assert maps.get() is None and not p.exists()
    assert maps.ensure() is not None and p.exists()


def _some_maps():
    rng = np.random.default_rng(2)
    return rng.random((90, 100)), rng.normal(0, 3, (45, 50)), 0.5, 0.25


def test_the_program_brings_its_maps(nasa, tmp_path, monkeypatch):
    """The downloaded program: no download, and exact enough (256 steps of brightness, 2 m of height)."""
    albedo, dem, ppd, dppd = _some_maps()
    maps.save(maps.BUNDLED, albedo, dem, ppd, dppd)
    a, d, p, q = maps.read(maps.BUNDLED)
    assert np.abs(a - albedo).max() <= 0.5 / 255 + 1e-6 and np.abs(d - dem).max() <= 0.001 + 1e-6
    assert (p, q) == (ppd, dppd)
    assert maps.available() and maps.ensure() is not None and not nasa.asked
    # damaged (a bad download of the program): passed over, not deleted, and NASA's are taken instead
    monkeypatch.setattr(maps, "_maps", None)
    maps.BUNDLED.write_bytes(maps.BUNDLED.read_bytes()[:5000])
    assert maps.get() is None and maps.BUNDLED.exists() and not maps.available()
    assert maps.ensure() is not None and len(nasa.asked) == 2


def test_maps_of_an_older_version_are_still_used(nasa, tmp_path):
    albedo, dem, ppd, dppd = _some_maps()
    maps.data_dir().mkdir(parents=True)
    np.savez_compressed(maps.data_dir() / maps.OLD_CACHE_NAME, albedo=albedo.astype(np.float16),
                        dem=dem.astype(np.float16), albedo_ppd=ppd, dem_ppd=dppd, lon_max=maps.LON_MAX)
    assert maps.available() and maps.ensure() is not None and not nasa.asked


@pytest.fixture
def window(tmp_path):
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    w = MainWindow(Settings(out_dir=str(tmp_path / "out")))
    yield w
    w.close()
    app.processEvents()


def test_only_the_moon_needs_the_maps_and_picking_it_tries_again(nasa, window):
    def wait():
        if window._maps_thread is not None:
            window._maps_thread.join(20)

    nasa.offline = True
    window.capture.set_body("sun")
    assert window.capture.object_type() == "surface" and window._maps_thread is None and not nasa.asked
    window.capture.set_body("moon")
    wait()
    assert len(nasa.asked) == 1 and not maps.loaded()
    nasa.offline = False
    window.capture.set_body("moon")
    wait()
    assert maps.loaded()


def test_one_download_at_a_time(nasa, window, monkeypatch):
    go, runs = threading.Event(), []
    monkeypatch.setattr(maps, "ensure", lambda say=None: runs.append(1) or go.wait(10))
    window.ensure_lunar_maps()
    window.ensure_lunar_maps()
    time.sleep(0.1)
    go.set()
    window._maps_thread.join(10)
    assert len(runs) == 1
