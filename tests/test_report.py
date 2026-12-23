"""The log file, errors nobody caught, and the text of a problem report."""
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from planetary_imager import config, report  # noqa: E402


def _run(tmp_path, code):
    """The code in a program of its own (the hooks and the log are the whole process's), settings in tmp_path."""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60,
                       env={**os.environ, "PLANETARY_IMAGER_DIR": str(tmp_path), "PYTHONIOENCODING": "utf-8"})
    return r, (tmp_path / "config" / "app.log").read_text(encoding="utf-8")


def test_uncaught_errors_are_logged_and_told_once(tmp_path):
    """An error in the window's code or in a thread is in the log file, and the user hears of it once; one that comes
    back with every frame neither fills the disk nor the message list. No bug: a caught network or device error."""
    r, text = _run(tmp_path, """
import logging, sys, threading
from planetary_imager import report
report.start()
told = []
report.on_error = told.append
def broken():
    raise ValueError("bad value")
for _ in range(50):
    try:
        broken()
    except ValueError:
        sys.excepthook(*sys.exc_info())
t = threading.Thread(target=lambda: 1 / 0); t.start(); t.join()
for _ in range(50):
    try:
        raise OSError("offline")
    except OSError:
        logging.getLogger("x").exception("network")
from planetary_imager.hardware.cameras.zwo.sdk import AsiError
from planetary_imager.hardware.mount import MountError
from planetary_imager.control.mosaic import MosaicError
for e in (MountError("no cable"), AsiError("ASIGetVideoData", 5), MosaicError("is the Moon in view?")):
    try:
        raise e
    except Exception:
        logging.getLogger("x").exception("device")
logging.getLogger("x").info("the end")
print("TOLD", told)
report.stop()
""")
    assert r.returncode == 0, r.stderr
    assert text.count("ValueError: bad value") == report.MAX_SAME_ERROR and "ZeroDivisionError" in text and "the end" in text
    assert text.count("OSError: offline") == report.MAX_SAME_ERROR
    told = next(line for line in r.stdout.splitlines() if line.startswith("TOLD"))
    assert told.count("ValueError") == 1 and told.count("ZeroDivisionError") == 1 and "offline" not in told
    # nor a cable that fell out, a camera that is gone, a Moon behind clouds: the user is not asked to report them
    assert "no cable" in text and "AsiError" in text and "is the Moon in view?" in text
    assert not any(kind in told for kind in ("MountError", "AsiError", "MosaicError"))
    assert not (tmp_path / "config" / "crash.log").exists()  # it ended normally


def test_a_crash_is_noticed_at_the_next_start(tmp_path):
    r, _ = _run(tmp_path, "from planetary_imager import report; report.start(); assert not report.crashed_last_time()\n"
                          "import faulthandler; faulthandler._sigsegv()")
    assert r.returncode != 0
    _, text = _run(tmp_path, "from planetary_imager import report; report.start(); print(report.crashed_last_time())\n"
                             "report.stop()")
    assert "the program crashed the last time" in text and "_sigsegv" not in text.splitlines()[0]
    r, _ = _run(tmp_path, "from planetary_imager import report; report.start(); print(report.crashed_last_time())")
    assert r.stdout.strip().endswith("False")


def test_a_long_log_is_put_aside(tmp_path):
    config.CONFIG_DIR.mkdir(parents=True)
    p = report.log_file()
    p.write_bytes(b"x" * (report.MAX_LOG_BYTES + 1))
    f = report.open_log()
    f.write("new\n")
    f.close()
    assert p.read_text() == "new\n" and p.with_name("app.log.1").stat().st_size > report.MAX_LOG_BYTES


def test_the_report_leaves_out_the_users_name():
    home = Path.home()
    text = report.private(f"Saved {home / 'Videos' / 'a.ser'} and {str(home).replace(os.sep, '/')}/b")
    assert str(home) not in text and home.name not in text.replace("Videos", "") and "~" in text


def test_the_report_has_the_last_errors():
    config.CONFIG_DIR.mkdir(parents=True)
    old = "".join(f"2026-12-23 10:00:0{i},000 ERROR a: error {i}\nTraceback:\n" + "  line\n" * 60 + f"Bad: {i}\n"
                  for i in range(5))
    report.log_file().write_text(old + "2026-12-23 10:01:00,000 INFO a: fine\n", encoding="utf-8")
    text = report.compose(["Camera: none"], ["10:00:00  hello"])
    assert "Bad: 4" in text and "error 4" in text and "Bad: 1" not in text and "fine" not in text
    assert text.count("  line") < 100  # (long tracebacks are shortened)
    assert "Camera: none" in text and "10:00:00  hello" in text and report.update.version_text() in text


def test_issue_address():
    """GitHub's page with the text filled in; a long text is cut to what an address may hold."""
    url = report.issue_url("Ring of Saturn: ü & #1\nline 2")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert url.startswith("https://github.com/sorenmik/planetary_imager/issues/new?")
    assert q["body"] == ["Ring of Saturn: ü & #1\nline 2"]
    long = report.issue_url("start " + "é\n" * 20000)
    body = urllib.parse.parse_qs(urllib.parse.urlsplit(long).query)["body"][0]
    assert report.MAX_URL - 20 < len(long) <= report.MAX_URL and body.startswith("start é") and "clipboard" in body


def test_report_button(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui import report_dialog
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    shown, opened = [], []
    monkeypatch.setattr(report_dialog.ReportDialog, "exec", lambda self: shown.append(self))
    monkeypatch.setattr(report_dialog.QDesktopServices, "openUrl", lambda url: opened.append(bytes(url.toEncoded()).decode()))
    w = MainWindow(Settings(out_dir=str(tmp_path), observer="Ann Observer", latitude_deg=12.345, longitude_deg=67.891))
    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        # an error in a thread reaches the message list
        t = threading.Thread(target=lambda: report.on_error("ValueError in x.py, line 1: oops"))
        t.start()
        t.join()
        end = time.time() + 5
        while "oops" not in w.logbox.toPlainText() and time.time() < end:
            app.processEvents()
        assert "Something went wrong inside the program (ValueError in x.py, line 1: oops)" in w.logbox.toPlainText()
        w.report_b.click()
        text = shown[0].text.toPlainText()
        assert "Camera: ZWO ASI178MC (sim), " in text and "Telescope: 2500 mm" in text and "oops" in text
        assert "Ann" not in text and "12.3" not in text and "67.8" not in text  # neither the observer nor the site
        shown[0].text.setPlainText("Only this & that")
        shown[0].copy_b.click()
        shown[0].github_b.click()
        shown[0].folder_b.click()
        assert opened[0].endswith("body=Only%20this%20%26%20that") and opened[1].startswith("file:") and len(opened) == 2
        w.setup.report_b.click()
        assert len(shown) == 2
    finally:
        w.close()
    assert report.on_error is None


def test_messages_are_in_the_log(tmp_path, caplog):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])  # noqa: F841
    with caplog.at_level(logging.INFO):
        w = MainWindow(Settings(out_dir=str(tmp_path)))
        w.log("Saved 100 % of it")
        w.close()
    assert "Saved 100 % of it" in caplog.text
