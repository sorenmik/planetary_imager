"""Finding and loading the camera makers' native libraries (their SDKs), for every camera driver.

Where a library is looked for, in this order:

1. the file chosen in the settings (``sdk_paths[vendor]``), then the vendor's environment variable
   (e.g. ``ZWO_ASI_LIB``);
2. the copy that comes with the app: ``planetary_imager/sdk/<vendor>/<platform>/``. A source checkout gets it
   with ``scripts/fetch_sdks.py``; the release builds include it (see ``hardware/sdk_store.py``);
3. the folders the maker's own software installs it in (e.g. AltairCapture's), and next to the executable;
4. the system's own search (Windows: PATH; Linux: ldconfig, /usr/local/lib, /usr/lib).

The first one that loads is used. ``LibraryNotFound`` lists every place tried and why it failed.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import platform
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SDK_DIR = Path(__file__).resolve().parent.parent / "sdk"


class LibraryNotFound(OSError):
    pass


def platform_tag(system: str | None = None, machine: str | None = None) -> str | None:
    """windows-x64, linux-x64, linux-arm64, linux-armv7, macos-x64 or macos-arm64; None for anything else."""
    system = system or sys.platform
    m = (machine or platform.machine()).lower()
    arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(m)
    if arch is None and m.startswith("armv7"):
        arch = "armv7"
    if arch is None:
        return None
    if system.startswith("win"):
        os_name = "windows"
    elif system.startswith("linux"):
        os_name = "linux"
    elif system == "darwin":
        os_name = "macos"
    else:
        return None
    return f"{os_name}-{arch}"


@dataclass(frozen=True)
class LibSpec:
    """One native library of a camera maker's SDK."""
    vendor: str  # its key in the SDK manifest (sdk/manifest.json) and in settings.sdk_paths, e.g. "zwo"
    windows: str  # file name on Windows, e.g. "ASICamera2.dll"
    linux: str  # file name on Linux, e.g. "libASICamera2.so"
    macos: str = ""
    env: str = ""  # environment variable that can name the file, e.g. "ZWO_ASI_LIB"
    #: Windows folders the maker's own software installs the library in (environment variables are expanded)
    windows_dirs: tuple[str, ...] = ()
    linux_dirs: tuple[str, ...] = ()
    #: Linux libraries that this one uses without naming them as needed: loaded before it, or Linux refuses it
    linux_needs: tuple[str, ...] = ()

    def filename(self, system: str | None = None) -> str:
        system = system or sys.platform
        if system.startswith("win"):
            return self.windows
        if system == "darwin":
            return self.macos or self.linux.replace(".so", ".dylib")
        return self.linux

    def bundled(self) -> Path | None:
        """The copy that comes with the app for this computer, if it is there."""
        tag = platform_tag()
        if tag is None:
            return None
        p = SDK_DIR / self.vendor / tag / self.filename()
        return p if p.is_file() else None

    def candidates(self, override: str | None = None) -> list[str]:
        name = self.filename()
        out: list[str] = []
        for p in (override, os.environ.get(self.env) if self.env else None):
            if p:
                out.append(p)
        b = self.bundled()
        if b is not None:
            out.append(str(b))
        dirs = self.windows_dirs if sys.platform.startswith("win") else self.linux_dirs
        for d in dirs:
            p = Path(os.path.expandvars(d)) / name
            if "%" not in str(p) and p.is_file():
                out.append(str(p))
        if getattr(sys, "frozen", False):
            out.append(os.path.join(os.path.dirname(sys.executable), name))
        if not sys.platform.startswith("win"):
            stem = name[3:] if name.startswith("lib") else name
            found = ctypes.util.find_library(stem.split(".")[0])
            if found:
                out.append(found)
            out += [f"/usr/local/lib/{name}", f"/usr/lib/{name}"]
        out.append(name)  # the system's own search
        seen: set[str] = set()
        return [c for c in out if not (c in seen or seen.add(c))]


_dll_dirs: dict[str, object] = {}  # Windows: folders added to the DLL search (kept open)


def why(e: OSError) -> str:
    """Why a library did not load. In a finished build PyInstaller's own error says "not found" whatever the reason
    is; the system's error is its cause."""
    return str(e.__cause__ or e)


def load_file(spec: LibSpec, path: str) -> ctypes.CDLL:
    """This very file (or name), with what it needs around it. Raises OSError."""
    if os.path.isabs(path) and sys.platform.startswith("win"):
        folder = os.path.dirname(path)
        # libraries next to it (QHY's tbb.dll and ftd2xx.dll) are found there
        if folder not in _dll_dirs and os.path.isdir(folder):
            try:
                _dll_dirs[folder] = os.add_dll_directory(folder)
            except OSError:
                pass
    if sys.platform.startswith("linux"):
        for name in spec.linux_needs:
            try:
                ctypes.CDLL(name, mode=ctypes.RTLD_GLOBAL)  # (global: its functions are there for the next library)
            except OSError as e:
                log.info("%s, which the %s library needs, did not load: %s", name, spec.vendor, why(e))
    return ctypes.CDLL(path)


def load(spec: LibSpec, override: str | None = None) -> tuple[ctypes.CDLL, str]:
    """(the library, the path it was loaded from). Raises LibraryNotFound."""
    errors = []
    for cand in spec.candidates(override):
        try:
            lib = load_file(spec, cand)
        except OSError as e:
            errors.append(f"{cand}: {why(e)}")
            continue
        log.info("%s SDK library: %s", spec.vendor, cand)
        return lib, cand
    raise LibraryNotFound(f"the {spec.vendor} camera library ({spec.filename()}) was not found:\n"
                          + "\n".join(errors))
