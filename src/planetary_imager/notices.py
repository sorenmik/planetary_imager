"""One line for the window's message list, from any part of the program and from any thread.

For what fails outside the program and matters to the user: a mount that refuses a GoTo, a file that cannot be
saved. Errors in the program itself have a way of their own (report.on_error), and what does no harm (no update
check while offline) is only logged.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

AGAIN_AFTER_S = 600.0  # what comes back by itself is not said again before this


class OutsideError(RuntimeError):
    """What failed is outside the program: a cable, a mount or a camera that refuses, a Moon behind clouds. Whoever
    catches it says so in plain words; it is never called an error in the program (see report._Filter)."""


_lock = threading.Lock()
_show: Callable[[str], None] | None = None
_waiting: list[str] = []  # said before there was a window
_said: dict[str, float] = {}


def tell(text: str, key: str = "") -> None:
    """Show `text` in the message list. key: only for what can come back by itself, every second perhaps (a refused
    guiding correction): one line for the same key in ten minutes. What the user asked for is answered each time."""
    now = time.monotonic()
    with _lock:
        again = bool(key) and now - _said.get(key, -AGAIN_AFTER_S) < AGAIN_AFTER_S
        if key and not again:
            _said[key] = now
        if not again and _show is None:
            _waiting.append(text)
        show = _show
    if again or show is None:
        log.warning("%s", text)
    else:  # (the message list goes to the log file as well)
        show("⚠ " + text)


def show_with(show: Callable[[str], None] | None) -> None:
    """The window is there: what was said before comes first. None: it has closed."""
    global _show
    with _lock:
        _show = show
        waiting = _waiting[:]
        _waiting.clear()
    for text in waiting if show is not None else ():
        show("⚠ " + text)


def forget() -> None:
    """As when the program starts (for the tests)."""
    global _show
    with _lock:
        _show = None
        _waiting.clear()
        _said.clear()
