"""The log file, and the text of a problem report.

Everything the program logs goes to ``config/app.log`` (config.CONFIG_DIR): its messages, errors nobody caught
(in the window and in threads) and, after a crash inside a library, where every thread was. "Report a problem"
puts the end of it into a text that the user reads, edits and posts; the program itself sends nothing.
"""
from __future__ import annotations

import faulthandler
import logging
import os
import platform
import re
import sys
import threading
import traceback
import urllib.parse
from pathlib import Path
from typing import Callable

from . import config, update
from .notices import OutsideError

log = logging.getLogger(__name__)

NEW_ISSUE_URL = f"https://github.com/{update.REPO}/issues/new"
MAX_LOG_BYTES = 2_000_000  # a longer log is put aside as app.log.1 at the next start
MAX_RECORDS = 50_000  # per start, and
MAX_SAME_ERROR = 10  # per place in the code: an error that repeats with every frame must not fill the disk
MAX_URL = 7000  # GitHub refuses longer addresses (about 8 kB)
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

#: called with one line about an error inside the program, from any thread, once for each place in the code (the
#: main window shows it). Not for an OSError or an OutsideError that was caught: a missing file, a network that is
#: down or a cable that fell out is not a bug
on_error: Callable[[str], None] | None = None

_errors: dict[tuple, int] = {}  # (kind, file, line) -> how often it was logged
_crash_file = None
_last_crash = ""


# ------------------------------------------------------------------ the log file
def log_file() -> Path:
    return config.CONFIG_DIR / "app.log"


def open_log():
    """The log file, open for writing at its end; None when it cannot be written."""
    p = log_file()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > MAX_LOG_BYTES:
            p.replace(p.with_name("app.log.1"))
    except OSError:
        pass  # (another running copy has it open: go on in the same file)
    try:
        return open(p, "a", encoding="utf-8", buffering=1)
    except OSError:
        return None


def start(verbose: bool = False) -> None:
    """Log to the terminal (if there is one) and to the file, and catch what nobody else does."""
    streams = [sys.stderr]
    if getattr(sys.stderr, "name", None) != str(log_file()):  # (else it is the log file: packaging/entry.py)
        streams.append(open_log())
    log_filter = _Filter()
    handlers = [logging.StreamHandler(s) for s in streams if s is not None]
    for h in handlers:
        h.addFilter(log_filter)
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format=FORMAT, handlers=handlers)
    log.info("Planetary Imager %s, %s", update.version_text(), system_text())
    sys.excepthook = _uncaught
    threading.excepthook = lambda a: _uncaught(a.exc_type, a.exc_value, a.exc_traceback)
    _watch_for_crashes()


class _Filter(logging.Filter):
    """What goes into the log: everything, but not the same error thousands of times. Tells on_error about a new one."""

    def __init__(self) -> None:
        super().__init__()
        self.left = MAX_RECORDS

    def filter(self, record) -> bool:
        ok = getattr(record, "wanted", None)
        if ok is None:  # (every handler asks: decided by the first)
            ok = record.wanted = self._wanted(record)
        return ok

    def _wanted(self, record) -> bool:
        self.left -= 1
        if self.left <= 0:
            return False
        if record.levelno < logging.ERROR or not record.exc_info or record.exc_info[0] is None:
            return True
        kind, value, tb = record.exc_info
        frames = traceback.extract_tb(tb)
        own = [f for f in frames if "planetary_imager" in f.filename] or frames
        name, line = (Path(own[-1].filename).name, own[-1].lineno) if own else ("?", 0)
        n = _errors[kind, name, line] = _errors.get((kind, name, line), 0) + 1
        if n == 1 and on_error is not None and (record.levelno > logging.ERROR or not issubclass(kind, (OSError, OutsideError))):
            try:
                on_error(f"{kind.__name__} in {name}, line {line}: {value}")
            except Exception:  # noqa: BLE001  (the window is gone)
                pass
        return n <= MAX_SAME_ERROR


def _uncaught(kind, value, tb) -> None:
    if kind is not None and not issubclass(kind, (KeyboardInterrupt, SystemExit)):
        log.critical("not caught", exc_info=(kind, value, tb))


def _watch_for_crashes() -> None:
    """A crash inside a library ends the program at once: faulthandler then writes where every thread was. The file is
    deleted when the program ends normally (stop()), so one with text in it is from a crash."""
    global _crash_file, _last_crash
    p = config.CONFIG_DIR / "crash.log"
    try:
        _last_crash = p.read_text(encoding="utf-8", errors="replace").strip() if p.exists() else ""
        if _last_crash:
            log.error("the program crashed the last time:\n%s", _last_crash)
        _crash_file = open(p, "w", encoding="utf-8")  # noqa: SIM115
        faulthandler.enable(_crash_file)
    except OSError:
        _crash_file = None


def crashed_last_time() -> bool:
    return bool(_last_crash)


def stop() -> None:
    """The program ends normally."""
    global _crash_file
    if _crash_file is None:
        return
    faulthandler.disable()
    _crash_file.close()
    _crash_file = None
    try:
        (config.CONFIG_DIR / "crash.log").unlink(missing_ok=True)
    except OSError:
        pass


# ------------------------------------------------------------------ the report
def system_text() -> str:
    kind = "downloaded program" if getattr(sys, "frozen", False) else "from source"
    return (f"{kind}, {platform.system()} {platform.release()} ({platform.version()}), {platform.machine()}, "
            f"{os.cpu_count()} processor cores")


def private(text: str) -> str:
    """The text without the user's name in folders: the home folder is written as ~."""
    home = str(Path.home())
    for h in {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}:
        text = re.sub(re.escape(h), "~", text, flags=re.IGNORECASE if sys.platform == "win32" else 0)
    return text


def last_errors(limit: int = 3, lines: int = 25) -> str:
    """The last errors in the log file, each with (the end of) its traceback."""
    try:
        with open(log_file(), "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - 200_000))
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    starts = r"(?m)^(?=\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+ [A-Z]+ )"
    out = []
    for record in re.split(starts, text):
        if re.match(r"\S+ \S+ (ERROR|CRITICAL) ", record):
            r = record.rstrip().splitlines()
            out.append("\n".join(r if len(r) <= lines else [r[0], "  …", *r[-(lines - 2):]]))
    return "\n".join(out[-limit:])


def compose(facts: list[str], messages: list[str]) -> str:
    """The report to edit: the questions first, then what the program knows."""
    errors = last_errors()
    parts = ["What did you do, and what happened? (Or: what is missing or confusing?)", "", "",
             "---", "Filled in by the program. Delete what you do not want to share.", "",
             f"Planetary Imager {update.version_text()}, {system_text()}", *facts, "",
             "Last messages:", "```", *messages, "```"]
    if errors:
        parts += ["", "Last errors in the log:", "```", errors, "```"]
    return private("\n".join(parts))


def issue_url(text: str) -> str:
    """GitHub's page for a new issue with the text filled in; a text too long for an address is cut (the end of the
    messages and errors matters least)."""
    def url(t: str) -> str:
        return NEW_ISSUE_URL + "?" + urllib.parse.urlencode({"body": t}, quote_via=urllib.parse.quote)

    if len(url(text)) <= MAX_URL:
        return url(text)
    note = "\n…\n```\n(Cut here: the whole text is on your clipboard. Paste it over this one.)"
    lo, hi = 0, len(text)
    while lo < hi:  # the longest beginning that fits
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if len(url(text[:mid] + note)) <= MAX_URL else (lo, mid - 1)
    return url(text[:lo] + note)
