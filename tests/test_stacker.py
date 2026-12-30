"""Open in Planetary Stacker: finding the program, the folder it opens, how it is started (never here: a stand-in is), and the
button on the Capture tab."""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from planetary_imager import config, stacker

REAL_START = stacker.start  # (conftest replaces it in every test: the tests start no other program)
EXE = stacker.file_name()


def program(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    path.chmod(0o755)
    return path


@pytest.fixture
def here(tmp_path, monkeypatch):
    """This program as a download in a folder of its own, with nothing beside it and nothing on the PATH."""
    app = tmp_path / "programs" / "planetary-imager-0.1.0-windows-x64"
    app.mkdir(parents=True)
    monkeypatch.setattr(config, "app_dir", lambda: app)
    monkeypatch.setattr(stacker.sys, "frozen", True, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.chdir(tmp_path)
    return app


# ------------------------------------------------------------------ where it is
def test_found_beside_the_download_the_newest_version(here):
    assert stacker.find() is None
    for v in ("0.9.0", "0.10.0-beta.2", "0.2.0"):
        program(here.parent / f"planetary-stacker-{v}-windows-x64" / EXE)
    program(here.parent / "planetary-stacker" / EXE)  # (one that does not tell its version: only if there is no other)
    (here.parent / "planetary-stacker-9.0.0-windows-x64").mkdir()  # (an empty folder)
    assert stacker.find().command == (str(here.parent / "planetary-stacker-0.10.0-beta.2-windows-x64" / EXE),)


def test_found_in_the_double_folder_that_windows_unpacks_to(here, monkeypatch):
    name = "planetary-stacker-0.1.0-windows-x64"
    exe = program(here.parent / name / name / EXE)
    assert stacker.find().command == (str(exe),)
    monkeypatch.setattr(config, "app_dir", lambda: here / here.name)  # and this program in one too
    assert stacker.find().command == (str(exe),)


def test_found_on_the_path_last(here, tmp_path):
    exe = program(tmp_path / "bin" / EXE)
    assert os.path.normcase(stacker.find().command[0]) == os.path.normcase(exe)
    beside = program(here.parent / "planetary-stacker" / EXE)
    assert stacker.find().command == (str(beside),)


def test_the_file_the_user_chose_comes_first(here, tmp_path):
    beside = program(here.parent / "planetary-stacker" / EXE)
    own = program(tmp_path / "elsewhere" / EXE)
    assert stacker.find(str(own)).command == (str(own),)
    own.unlink()  # (deleted, or its drive is not connected)
    assert stacker.find(str(own)).command == (str(beside),)


def test_what_is_not_the_program(tmp_path):
    assert stacker.problem(tmp_path / EXE) == "there is no such file"
    assert stacker.problem(sys.executable) == "that is Planetary Imager itself"
    assert stacker.problem(program(tmp_path / EXE.replace("stacker", "imager"))) == "that is Planetary Imager itself"
    text = tmp_path / "README.txt"
    text.write_text("read me")
    text.chmod(0o644)
    assert stacker.problem(text) == "it is not a program"
    assert stacker.problem(program(tmp_path / EXE)) == ""


def test_from_source_the_folder_beside_this_one(tmp_path, monkeypatch):
    """With this program's Python, as scripts/py.sh does over there; with its own environment, once it has one."""
    monkeypatch.setattr(config, "app_dir", lambda: tmp_path / "planetary_imager")
    monkeypatch.setattr(stacker.sys, "executable", str(tmp_path / "python" / "python.exe"))
    monkeypatch.setenv("PATH", "")
    monkeypatch.chdir(tmp_path)
    assert stacker.find() is None
    repo = tmp_path / "planetary_stacker"
    program(repo / "src" / "planetary_stacker" / "__main__.py")
    p = stacker.find()
    assert p.command == (str(tmp_path / "python" / "python.exe"), "-m", "planetary_stacker") and p.source == repo
    monkeypatch.setenv("PYTHONPATH", "mine")
    src = Path(stacker.__file__).resolve().parents[1]
    assert stacker.environment(p)["PYTHONPATH"].split(os.pathsep) == [str(repo / "src"), str(src), "mine"]
    program(tmp_path / "python" / "pythonw.exe")  # (no console on Windows)
    assert stacker.find().command[0] == str(tmp_path / "python" / "pythonw.exe")
    own = program(repo / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / EXE)
    assert stacker.find() == stacker.Program((str(own),))


# ------------------------------------------------------------------ what to open
def test_the_night_of_the_last_recording(tmp_path):
    assert stacker.last_night(tmp_path / "nothing yet") is None
    assert stacker.last_night(tmp_path) is None

    def recording(folder: str, hm: str) -> Path:
        f = tmp_path / folder / f"{Path(folder).name}-{hm}_4-x.ser"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"")
        os.utime(f, (9000.0, 9000.0))  # (a copy: the time in its name counts)
        return f.parent

    recording("Jupiter/2026-12-25", "2112")
    first = recording("Moon/2026-12-26", "2050")
    recording("Moon/2026-12-26", "2110")
    (tmp_path / "Mars" / "2026-12-27").mkdir(parents=True)  # (no recording in it)
    recording("Jupiter/old ones", "2359")
    (tmp_path / "notes.txt").write_text("")
    assert stacker.last_night(tmp_path) == first
    recording("Moon/2026-12-27", "0130")  # the same night, after 0:00 UTC
    assert stacker.last_night(tmp_path) == tmp_path / "Moon"
    recording("Saturn/2026-12-26", "1600")  # and an object before
    assert stacker.last_night(tmp_path) == tmp_path
    last = recording("Moon/2026-12-27", "1931")  # the next evening: 18 hours later, on the same date as the night's end
    assert stacker.last_night(tmp_path) == last
    # with a simulated date the last one can have an earlier name than others
    assert stacker.last_night(tmp_path, first / "2026-12-26-2110_4-x.ser") == tmp_path
    assert stacker.last_night(tmp_path, tmp_path / "Jupiter/2026-12-25/2026-12-25-2112_4-x.ser") == tmp_path / "Jupiter/2026-12-25"
    assert stacker.last_night(tmp_path, tmp_path / "gone.ser") == last
    odd = tmp_path / "Mars" / "2026-12-28" / "2026-19-39-2561_4-Mars.ser"  # (a name without a time: the file's date)
    odd.parent.mkdir()
    odd.write_bytes(b"")
    assert stacker.last_night(tmp_path) == odd.parent


def test_a_recording_that_was_broken_off_counts_too(tmp_path):
    """It has no name yet, but the second it began in."""
    folder = tmp_path / "Mars" / "2026-12-26"
    folder.mkdir(parents=True)
    (folder / ".recording-1798322400.csv.part").write_bytes(b"")  # (22:00 UTC)
    (folder / ".recording-1798322400.ser.part").write_bytes(b"")
    assert stacker.last_night(tmp_path) == folder
    other = tmp_path / "Moon" / "2026-12-26" / "2026-12-26-2330_4-Moon.ser"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"")
    assert stacker.last_night(tmp_path) == tmp_path


def test_the_filter_in_the_targets_name(tmp_path):
    for k, name in enumerate(("jup_R", "jup_G", "jup_B")):
        f = tmp_path / name / "2026-12-26" / f"2026-12-26-211{k}_4-{name}.ser"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"")
    assert stacker.last_night(tmp_path) == tmp_path


# ------------------------------------------------------------------ starting it
def test_started_as_a_program_of_its_own(monkeypatch, tmp_path):
    """No shell, the folder as one argument whatever is in its name, no open files or console of this program, and not in a
    folder that it would hold on to."""
    made = []
    monkeypatch.setattr(stacker, "subprocess", SimpleNamespace(
        Popen=lambda *a, **k: made.append((a, k)), DEVNULL=subprocess.DEVNULL,
        CREATE_NO_WINDOW=0x08000000, CREATE_NEW_PROCESS_GROUP=0x200))
    folder = tmp_path / "Søren & co; $(x) \"q\"" / "2026-12-26"
    REAL_START(stacker.Program(("stacker.exe",)), folder)
    (args, kw), = made
    assert args == (["stacker.exe", str(folder)],) and not kw.get("shell")
    assert kw["close_fds"] and kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    assert kw["cwd"] == Path.home() and kw["env"] == dict(os.environ)
    if sys.platform == "win32":
        assert kw["creationflags"] == 0x08000200
    else:
        assert kw["start_new_session"]


def test_nothing_of_this_programs_build_is_handed_on(monkeypatch, tmp_path):
    """From the download: PyInstaller's bootloader and its Qt hook point these at the build's own folder."""
    bundle = tmp_path / "planetary-imager" / "_internal"
    other = str(tmp_path / "tools")
    monkeypatch.setattr(stacker.sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join([str(bundle), other]))
    monkeypatch.setenv("QT_PLUGIN_PATH", str(bundle / "PySide6" / "plugins"))
    monkeypatch.setenv("QML2_IMPORT_PATH", os.pathsep.join([str(bundle / "a"), str(bundle / "b")]))
    monkeypatch.setenv("LD_LIBRARY_PATH", os.pathsep.join([str(bundle), "/opt/lib"]))
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/lib")
    monkeypatch.setenv("PLANETARY_IMAGER_DIR", other)
    env = stacker.environment(stacker.Program(("x",)))
    assert env["PATH"] == other and env["LD_LIBRARY_PATH"] == "/opt/lib" and "LD_LIBRARY_PATH_ORIG" not in env
    assert "QT_PLUGIN_PATH" not in env and "QML2_IMPORT_PATH" not in env
    assert env["PLANETARY_IMAGER_DIR"] == other and env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG")  # there was none before the build set it
    monkeypatch.setenv("LD_LIBRARY_PATH", str(bundle))
    assert "LD_LIBRARY_PATH" not in stacker.environment(stacker.Program(("x",)))
    assert os.environ["QT_PLUGIN_PATH"]  # this program keeps its own


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' search path for libraries")
def test_the_search_path_for_libraries_is_put_back(monkeypatch, tmp_path):
    import ctypes

    def now() -> str:
        text = ctypes.create_unicode_buffer(1000)
        return text.value if ctypes.windll.kernel32.GetDllDirectoryW(len(text), text) else ""

    before = now()
    seen = []
    monkeypatch.setattr(stacker.sys, "_MEIPASS", str(tmp_path), raising=False)
    try:
        ctypes.windll.kernel32.SetDllDirectoryW(str(tmp_path))
        with pytest.raises(OSError), stacker._plain_dll_search():
            seen.append(now())
            raise OSError("not started")
        assert seen == [""] and now() == str(tmp_path)
    finally:
        ctypes.windll.kernel32.SetDllDirectoryW(before or None)


# ------------------------------------------------------------------ the button
@pytest.fixture
def win(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path / "out")))

    def until(cond, sec=20.0):
        t = time.monotonic()
        while time.monotonic() - t < sec and not cond():
            app.processEvents()
            time.sleep(0.005)
        return cond()

    w.until = until
    yield w
    w.close()


def _recorded(tmp_path) -> Path:
    night = tmp_path / "out" / "Jupiter" / "2026-12-26"
    night.mkdir(parents=True)
    (night / "2026-12-26-2112_4-Jupiter.ser").write_bytes(b"")
    return night


def test_the_button_opens_the_last_night(win, tmp_path, monkeypatch):
    started, ended = [], threading.Event()
    monkeypatch.setattr(stacker, "find", lambda chosen: stacker.Program(("the stacker", chosen)))
    monkeypatch.setattr(stacker, "start", lambda p, folder: started.append((p.command, folder)) or SimpleNamespace(
        wait=lambda: ended.wait(20) and 0))
    b, text = win.capture.stacker_b, win.logbox.toPlainText
    b.click()
    assert win.until(lambda: "there are no recordings in" in text() and b.isEnabled()) and not started
    night = _recorded(tmp_path)
    b.click()
    assert not b.isEnabled()  # (once is enough)
    assert win.until(lambda: "Opened in Planetary Stacker" in text() and b.isEnabled())
    assert started == [(("the stacker", ""), night)]
    # it has that night open already: a second window only when that is wanted
    b.click()
    assert win.until(lambda: f"has {night} open already" in text() and b.isEnabled()) and len(started) == 1
    b.click()
    assert win.until(lambda: len(started) == 2 and b.isEnabled())
    ended.set()
    assert win.until(lambda: not win.capture._stacker_has)
    b.click()
    assert win.until(lambda: len(started) == 3 and b.isEnabled()) and text().count("open already") == 1

    # it could not be started, or ended at once
    def refused(p, folder):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(stacker, "start", refused)
    b.click()
    assert win.until(lambda: "could not be started: Access is denied (the stacker)" in text() and b.isEnabled())
    monkeypatch.setattr(stacker, "start", lambda p, folder: SimpleNamespace(wait=lambda: 127))
    b.click()
    assert win.until(lambda: "ended at once (code 127)" in text())


def test_the_button_waits_for_a_recording(win, tmp_path, monkeypatch):
    _recorded(tmp_path)
    started = []
    monkeypatch.setattr(stacker, "find", lambda chosen: stacker.Program(("the stacker",)))
    monkeypatch.setattr(stacker, "start", lambda *a: started.append(a) or SimpleNamespace(wait=lambda: 0))
    monkeypatch.setattr(win, "busy", lambda: True)
    win.capture.stacker_b.click()
    assert "not while something records" in win.logbox.toPlainText() and win.capture.stacker_b.isEnabled()
    monkeypatch.setattr(win, "busy", lambda: False)
    win.capture.stacker_b.click()
    monkeypatch.setattr(win, "busy", lambda: True)  # Record, while the disk was still asked
    assert win.until(win.capture.stacker_b.isEnabled)
    assert not started


def test_not_found_it_is_asked_for_once(win, tmp_path, monkeypatch):
    """The file is chosen, remembered in the settings file, and opened with; the wrong file is not taken."""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from planetary_imager.config import Settings
    from planetary_imager.gui.tabs import capture

    night, own = _recorded(tmp_path), program(tmp_path / "somewhere" / EXE)
    asked, picked, warned, started = [], [str(tmp_path / "no such file"), str(own)], [], []
    monkeypatch.setattr(stacker, "_places", lambda: iter(()))
    monkeypatch.setattr(capture, "ask_stacker", lambda parent: asked.append(1) or len(asked) > 1)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (picked.pop(0), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: warned.append(text))
    monkeypatch.setattr(stacker, "start", lambda p, folder: started.append((p.command, folder)) or SimpleNamespace(
        wait=lambda: 0))
    b = win.capture.stacker_b
    b.click()  # Cancel
    assert win.until(lambda: len(asked) == 1 and b.isEnabled()) and len(picked) == 2
    b.click()  # the wrong file
    assert win.until(lambda: warned) and "there is no such file" in warned[0] and not started
    b.click()
    assert win.until(lambda: started)
    assert started == [((str(own),), night)] and Settings.load().stacker_path == str(own)
    assert win.until(b.isEnabled)
    b.click()  # and from now on it is known
    assert win.until(lambda: len(started) == 2) and len(asked) == 3


def test_the_question_tells_where_to_get_it(win, monkeypatch):
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QMessageBox

    from planetary_imager.gui.tabs import capture

    opened, press = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))

    def answer(box):
        assert "https://github.com/sorenmik/planetary_stacker" in box.informativeText()
        next(b for b in box.buttons() if press[0] in b.text()).click()

    monkeypatch.setattr(QMessageBox, "exec", answer)
    for text, yes, pages in (("Cancel", False, 0), ("web page", False, 1), ("Choose", True, 1)):
        press[:] = [text]
        assert capture.ask_stacker(win) is yes and len(opened) == pages
    assert opened == [stacker.PAGE]
