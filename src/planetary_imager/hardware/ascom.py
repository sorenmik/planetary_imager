"""ASCOM mounts on Windows: the mount's ASCOM driver (COM), chosen with ASCOM's own Chooser.

The ASCOM Platform and the mount's driver are installed by the user (they are other people's software and need
administrator rights). The app helps: it tells whether the Platform is there, lists the installed mount drivers,
and can download the latest ASCOM Platform installer from the ASCOM Initiative's GitHub releases and start it
(Windows then asks for permission, as for any installer). It never installs anything without being asked.

COM objects belong to the thread that made them, so every call to the driver runs on one worker thread of its
own (which also handles the Windows messages some drivers need).
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import logging
import os
import queue
import re
import sys
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .ascom_common import AscomLikeMount
from .mount import MountError

log = logging.getLogger(__name__)

PLATFORM_RELEASES_API = "https://api.github.com/repos/ASCOMInitiative/ASCOMPlatform/releases/latest"
PLATFORM_PAGE = "https://ascom-standards.org/Downloads/Index.htm"
DRIVERS_PAGE = "https://ascom-standards.org/Downloads/ScopeDrivers.htm"
SIMULATOR_PROG_ID = "ASCOM.Simulator.Telescope"


def available() -> bool:
    return sys.platform == "win32"


# --------------------------------------------------------------------------- what is installed
def _hklm32(path: str):
    import winreg

    return winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY)


def platform_installed() -> bool:
    """Is the ASCOM Platform installed (its Chooser registered)?"""
    if not available():
        return False
    import winreg

    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "ASCOM.Utilities.Chooser"))
        return True
    except OSError:
        pass
    try:
        winreg.CloseKey(_hklm32(r"SOFTWARE\ASCOM\Platform"))
        return True
    except OSError:
        return False


def telescope_drivers() -> list[tuple[str, str]]:
    """(ProgID, name) of the installed ASCOM mount drivers."""
    return drivers("Telescope")


def drivers(kind: str) -> list[tuple[str, str]]:
    """(ProgID, name) of the installed ASCOM drivers of one kind ("Telescope", "Camera" ...)."""
    if not available():
        return []
    import winreg

    out = []
    try:
        key = _hklm32(rf"SOFTWARE\ASCOM\{kind} Drivers")
    except OSError:
        return []
    with key:
        i = 0
        while True:
            try:
                prog_id = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            name = prog_id
            try:
                with winreg.OpenKey(key, prog_id) as sub:
                    name = str(winreg.QueryValueEx(sub, "")[0] or prog_id)
            except OSError:
                pass
            out.append((prog_id, name))
    return sorted(out, key=lambda p: p[1].lower())


def choose(current: str = "") -> str:
    """ASCOM's Chooser for mounts (its own window). The chosen driver's ProgID, '' when cancelled."""
    if not platform_installed():
        raise MountError("the ASCOM Platform is not installed")
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        chooser = win32com.client.Dispatch("ASCOM.Utilities.Chooser")
        chooser.DeviceType = "Telescope"
        return str(chooser.Choose(current or "") or "")
    except Exception as e:  # noqa: BLE001 - COM errors
        raise MountError(f"the ASCOM Chooser failed: {_com_text(e)}") from e


def setup_dialog(prog_id: str) -> None:
    """The driver's own setup window (COM port, site...), as the Chooser's Properties button shows it."""
    w = _ComWorker(prog_id)
    try:
        w.call(lambda o: o.SetupDialog(), timeout=3600)
    finally:
        w.close()


# --------------------------------------------------------------------------- the Platform installer
@dataclass
class PlatformRelease:
    version: str
    asset: str
    url: str
    size: int
    sha256: str | None
    page: str


def latest_platform(timeout: float = 10.0, url: str = PLATFORM_RELEASES_API) -> PlatformRelease:
    """The newest ASCOM Platform installer published by the ASCOM Initiative on GitHub."""
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "planetary-imager"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed https URL
        data = json.loads(r.read().decode("utf-8"))
    for a in data.get("assets") or []:
        name = str(a.get("name") or "")
        if re.fullmatch(r"ASCOMPlatform[\w.\-]*\.exe", name, re.IGNORECASE) and "developer" not in name.lower():
            digest = str(a.get("digest") or "")
            sha = digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else None
            return PlatformRelease(str(data.get("tag_name") or name), name, str(a["browser_download_url"]),
                                   int(a.get("size") or 0), sha, str(data.get("html_url") or PLATFORM_PAGE))
    raise MountError("the latest ASCOM release has no Platform installer: get it from " + PLATFORM_PAGE)


def download_platform(rel: PlatformRelease, progress=None, cancel: threading.Event | None = None,
                      folder: Path | None = None) -> Path:
    """Download the installer (progress(done_bytes, total_bytes)); checks its SHA-256 when GitHub gives one."""
    if not rel.url.startswith("https://github.com/") and not rel.url.startswith("https://objects.githubusercontent"):
        raise MountError(f"unexpected download address {rel.url}")
    folder = Path(folder or tempfile.mkdtemp(prefix="ascom-platform-"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / Path(rel.asset).name
    h = hashlib.sha256()
    req = urllib.request.Request(rel.url, headers={"User-Agent": "planetary-imager"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r, open(path, "wb") as f:  # noqa: S310
            total = int(r.headers.get("Content-Length") or rel.size or 0)
            done = 0
            while True:
                if cancel is not None and cancel.is_set():
                    raise MountError("download cancelled")
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except BaseException:
        path.unlink(missing_ok=True)  # no half installer left behind
        raise
    if rel.sha256 and h.hexdigest().lower() != rel.sha256:
        path.unlink(missing_ok=True)
        raise MountError("the downloaded installer is damaged (its checksum does not match): try again")
    return path


def run_installer(path: Path) -> None:
    """Start the installer the normal way (Windows asks for administrator permission)."""
    os.startfile(str(path))  # noqa: S606 - the user asked for it


# --------------------------------------------------------------------------- the driver
def _com_text(e: Exception) -> str:
    args = getattr(e, "args", ())
    if len(args) >= 3 and isinstance(args[2], tuple) and len(args[2]) >= 3 and args[2][2]:
        return str(args[2][2]).strip()  # the driver's own message
    if len(args) >= 2 and isinstance(args[1], str):
        return args[1]
    return str(e)


class _ComWorker:
    """One thread that owns the COM object and runs every call on it."""

    def __init__(self, prog_id: str, create=None) -> None:
        self.prog_id = prog_id
        self._create = create
        self._q: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._error: Exception | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"ascom-{prog_id}")
        self._thread.start()
        if not self._ready.wait(60):
            raise MountError(f"{prog_id}: the driver does not start")
        if self._error is not None:
            raise MountError(f"cannot load the ASCOM driver {prog_id}: {_com_text(self._error)}. If the driver "
                             "is installed, it may be 32-bit only: ask its maker for a 64-bit (AnyCPU) "
                             "version, or use it through Alpaca (ASCOM Remote)") from self._error

    def _run(self) -> None:
        pythoncom = None
        try:
            import pythoncom  # noqa: F811
        except ImportError:
            pass
        if pythoncom is not None:
            pythoncom.CoInitialize()
        obj = None
        try:
            if self._create is not None:
                obj = self._create()
            else:
                import win32com.client

                obj = win32com.client.Dispatch(self.prog_id)
        except Exception as e:  # noqa: BLE001
            self._error = e
            self._ready.set()
            if pythoncom is not None:
                pythoncom.CoUninitialize()
            return
        self._ready.set()
        while True:
            try:
                item = self._q.get(timeout=0.05)
            except queue.Empty:
                if pythoncom is not None:
                    pythoncom.PumpWaitingMessages()
                continue
            if item is None:
                break
            fn, fut = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(obj))
            except Exception as e:  # noqa: BLE001
                fut.set_exception(e)
        obj = None  # noqa: F841 - release it on this thread
        if pythoncom is not None:
            pythoncom.CoUninitialize()

    def call(self, fn, timeout: float = 30.0):
        if not self._thread.is_alive():
            raise MountError("the ASCOM driver is closed")
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._q.put((fn, fut))
        try:
            return fut.result(timeout)
        except concurrent.futures.TimeoutError as e:
            raise MountError(f"{self.prog_id} does not answer") from e
        except MountError:
            raise
        except Exception as e:  # noqa: BLE001 - COM errors from the driver
            raise MountError(_com_text(e)) from e

    def close(self) -> None:
        self._q.put(None)
        self._thread.join(5.0)


class AscomMount(AscomLikeMount):
    name = "ASCOM"

    def __init__(self, prog_id: str, guide_rate: float = 0.5, create=None) -> None:
        super().__init__(guide_rate)
        if not prog_id:
            raise MountError("choose an ASCOM driver first")
        self.prog_id = prog_id
        self._create = create  # tests: a stand-in for the COM object
        self._w: _ComWorker | None = None

    def _open(self) -> None:
        if self._create is None and not platform_installed():
            raise MountError("the ASCOM Platform is not installed")
        self._w = _ComWorker(self.prog_id, self._create)

    def _close(self) -> None:
        if self._w is not None:
            self._w.close()
        self._w = None

    def _worker(self) -> _ComWorker:
        if self._w is None:
            raise MountError("not connected")
        return self._w

    def _get(self, name: str, *args):
        if name == "AxisRates":  # a COM collection: read it on the driver's thread
            return self._worker().call(lambda o: [{"Minimum": float(r.Minimum), "Maximum": float(r.Maximum)}
                                                  for r in o.AxisRates(*args)])
        if args:
            return self._worker().call(lambda o: getattr(o, name)(*args))
        return self._worker().call(lambda o: getattr(o, name))

    def _set(self, name: str, value) -> None:
        self._worker().call(lambda o: setattr(o, name, value), timeout=60.0)

    def _call(self, name: str, *args):
        timeout = 300.0 if name in ("SlewToCoordinates", "PulseGuide") else 30.0
        return self._worker().call(lambda o: getattr(o, name)(*args), timeout=timeout)
