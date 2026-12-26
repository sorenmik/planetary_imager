"""Python's garbage collection, on the window's thread only.

Python frees most objects at once. Those that point at each other in a circle (every Qt window with its slots) wait for the
garbage collector, and that runs in whatever thread happens to need it: the camera thread, the Object view's. Deleting a
Qt object there can end the program without a word, now and then and somewhere else each time. So the collector is
switched off, and a timer does its work, by Python's own limits, on the thread that owns the windows.
"""
from __future__ import annotations

import gc

from PySide6.QtCore import QCoreApplication, QObject

EVERY_MS = 200  # a collection takes 0.3 to 1.3 ms, and a full one, every few minutes, 20 to 30 ms


def collect_if_due() -> None:
    """What Python does by itself when it is switched on: the young objects often, all of them seldom."""
    due = [count > limit > 0 for count, limit in zip(gc.get_count(), gc.get_threshold())]
    if due[0]:
        gc.collect(2 if due[1] and due[2] else 1 if due[1] else 0)


class _Collector(QObject):
    def timerEvent(self, e) -> None:  # noqa: N802
        collect_if_due()


def only_on_this_thread() -> None:
    """From now on. Called on the window's thread, for each window: the first one does it."""
    app = QCoreApplication.instance()
    if app is None or getattr(app, "_collector", None) is not None:
        return
    gc.disable()
    app._collector = _Collector(app)
    app._collector.startTimer(EVERY_MS)
