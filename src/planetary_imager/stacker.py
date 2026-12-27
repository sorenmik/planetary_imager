"""Planetary Stacker, the program for the next step: where it is on this computer, which folder to open in it, and starting it.

It aligns, stacks, derotates and sharpens what this program has recorded, and takes the folder to open as its argument. It is
started as a program of its own, never through a shell: it goes on when this one is closed, and gets nothing of this one's
(no open files, no console, and none of the search paths that only the downloaded build needs for itself).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from . import config
from .update import parse_version

log = logging.getLogger(__name__)

PAGE = "https://github.com/sorenmik/planetary_stacker"
NAME = "planetary-stacker"
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")  # the folder of a night (capture.naming.capture_dir)


@dataclass(frozen=True)
class Program:
    command: tuple[str, ...]  # what to start; the folder to open comes after it
    source: Path | None = None  # its source folder, when it is run from there with this program's Python


def file_name() -> str:
    return NAME + (".exe" if sys.platform == "win32" else "")


# ------------------------------------------------------------------ where it is
def problem(path: str | Path) -> str:
    """Why the program cannot be started from this file, "" when it can (as far as that can be seen)."""
    p = Path(path)
    if not p.is_file():
        return "there is no such file"
    if p.resolve() == Path(sys.executable).resolve() or p.stem.lower().startswith("planetary-imager"):
        return "that is Planetary Imager itself"
    if p.suffix.lower() != ".exe" if sys.platform == "win32" else not os.access(p, os.X_OK):
        return "it is not a program"
    return ""


def find(chosen: str = "") -> Program | None:
    """The file the user chose, else the likely places: beside this program, and on the PATH. None: not found. (It asks the
    disk: not in the window's thread.)"""
    if chosen and not problem(chosen):
        return Program((chosen,))
    for p in _places():
        if isinstance(p, Program):
            return p
        if not problem(p):
            return Program((str(p),))
    return None


def _places() -> Iterator[Path | Program]:
    """Where it may be, the likeliest first."""
    here, exe = config.app_dir(), file_name()
    if not getattr(sys, "frozen", False):
        yield from _from_source(here.parent / "planetary_stacker")
        yield Path(sys.executable).with_name(exe)  # (both installed with the same Python)
    # a download is unpacked beside this one: planetary-stacker-0.1.0-windows-x64/. Windows' "Extract All" puts that into
    # another folder of the same name, and this program may be in such a double folder too
    around = [here.parent] + ([here.parent.parent] if here.parent.name.startswith("planetary-imager") else [])
    for folder in (f for a in around for f in _newest_first(a)):
        yield folder / exe
        yield folder / folder.name / exe
    if found := shutil.which(NAME):
        yield Path(found)


def _from_source(repo: Path) -> Iterator[Path | Program]:
    if not (repo / "src" / "planetary_stacker" / "__main__.py").is_file():
        return
    yield repo / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / file_name()
    python = Path(sys.executable)
    windowed = python.with_name("pythonw.exe")  # (python.exe would open a console)
    yield Program((str(windowed if windowed.is_file() else python), "-m", "planetary_stacker"), source=repo)


def _newest_first(folder: Path) -> list[Path]:
    """The folders that Planetary Stacker was unpacked to, the newest version first."""
    def version(p: Path) -> tuple:
        m = re.search(r"\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)[.\d]*)?", p.name)
        return parse_version(m.group().rstrip(".")) or () if m else ()

    try:
        return sorted((p for p in folder.glob(NAME + "*") if p.is_dir()), key=version, reverse=True)
    except OSError:  # (a folder that may not be read)
        return []


# ------------------------------------------------------------------ what to open
def last_night(out_dir: Path) -> Path | None:
    """The folder of the last recording, <target>/<date> in the output folder; None: there are none. (It asks the disk: not in
    the window's thread.)"""
    try:
        nights = [d for target in out_dir.iterdir() if target.is_dir() for d in target.iterdir()
                  if DATE.fullmatch(d.name) and d.is_dir()]
    except OSError:  # nothing recorded yet, or the drive is not connected
        return None
    for date in sorted({d.name for d in nights}, reverse=True):
        # several objects in one night: the one recorded last
        last = [(max(times), d) for d in nights if d.name == date and (times := [f.stat().st_mtime for f in d.glob("*.ser")])]
        if last:
            return max(last)[1]
    return None


# ------------------------------------------------------------------ starting it
def environment(program: Program) -> dict[str, str]:
    """This program's environment without what its own build has put in: Planetary Stacker would else load this program's Qt
    and other libraries (PyInstaller's manual, "Launching external programs from the frozen application")."""
    env = dict(os.environ)
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        for name in ("LD_LIBRARY_PATH", "LIBPATH", "DYLD_LIBRARY_PATH"):
            before = env.pop(name + "_ORIG", None)
            if before is not None:
                env[name] = before
        inside = Path(os.path.normcase(bundle))
        for name, value in list(env.items()):  # PATH, QT_PLUGIN_PATH ...: without the folders in the build
            parts = value.split(os.pathsep)
            own = [p for p in parts if p and Path(os.path.normcase(p)).is_relative_to(inside)]
            if own and len(own) == len(parts):
                del env[name]
            elif own:
                env[name] = os.pathsep.join(p for p in parts if p not in own)
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # a build of its own, not a helper process of this one
    if program.source is not None:
        paths = [program.source / "src", Path(__file__).resolve().parents[1]]  # (it uses this program as a library)
        env["PYTHONPATH"] = os.pathsep.join([str(p) for p in paths] + [p for p in (env.get("PYTHONPATH"),) if p])
    return env


@contextmanager
def _plain_dll_search() -> Iterator[None]:
    """A Windows build looks for libraries in its own folder first, and a program started from it takes that over."""
    if sys.platform != "win32" or not getattr(sys, "_MEIPASS", None):
        yield
        return
    import ctypes

    kernel32 = ctypes.windll.kernel32
    before = ctypes.create_unicode_buffer(32768)
    known = kernel32.GetDllDirectoryW(len(before), before)
    kernel32.SetDllDirectoryW(None)
    try:
        yield
    finally:
        kernel32.SetDllDirectoryW(before.value if known else None)


def start(program: Program, folder: Path) -> subprocess.Popen:
    """Start it with the folder. OSError when it cannot be started."""
    command = [*program.command, str(folder)]
    log.info("Starting %s", command)
    if sys.platform == "win32":
        # (no window for the console that the start script of an installed copy has)
        apart = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        apart = {"start_new_session": True}
    with _plain_dll_search():
        # in the home folder: a folder that a program was started in cannot be deleted on Windows
        return subprocess.Popen(command, env=environment(program), cwd=Path.home(), close_fds=True,  # noqa: S603
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **apart)
