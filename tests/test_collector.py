"""Garbage is collected on the window's thread only: a Qt object deleted on another one can end the program."""
import gc
import os
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from planetary_imager.hardware.cameras.common import pointer

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class Circle:
    """Garbage that says on which thread it was collected."""
    where: list = []

    def __init__(self) -> None:
        self.me = self

    def __del__(self) -> None:
        Circle.where.append(threading.current_thread())


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_only_the_windows_thread_collects(app):
    from planetary_imager.gui import collector

    collector.only_on_this_thread()
    collector.only_on_this_thread()  # (each window asks for it)
    assert not gc.isenabled()
    Circle.where = []
    n = gc.get_threshold()[0] * 3

    def work():
        for _ in range(n):
            Circle()

    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert not Circle.where
    end = time.time() + 20
    while len(Circle.where) < n and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert len(Circle.where) == n and set(Circle.where) == {threading.current_thread()}


def test_old_garbage_is_collected_too(monkeypatch):
    from planetary_imager.gui import collector

    asked = []
    for count in ((10, 11, 11), (2001, 0, 0), (2001, 11, 3), (2001, 11, 11), (2001, 3, 11)):
        monkeypatch.setattr(collector, "gc", SimpleNamespace(
            collect=asked.append, get_threshold=lambda: (2000, 10, 10), get_count=lambda count=count: count))
        collector.collect_if_due()
    assert asked == [0, 1, 2, 0]


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_reading_a_picture_leaves_no_garbage(dtype):
    """Every picture was kept in memory until the next collection."""
    import ctypes

    on = gc.isenabled()
    gc.disable()
    try:
        gc.collect()
        for _ in range(100):
            buf = np.zeros(50, dtype)
            ctypes.memmove(pointer(buf), bytes(range(50)), 50)
            assert buf.view(np.uint8)[:50].tolist() == list(range(50))
            del buf
        assert gc.collect() == 0
    finally:
        if on:
            gc.enable()
