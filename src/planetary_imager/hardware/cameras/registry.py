"""The kinds of camera the app can use (backends), listing the cameras that are connected and opening one.
The GUI's camera list, ``--camera-probe`` and the tests all work from here.

A backend is a module with two functions:

* ``scan(backend, settings) -> list[CameraRef]``: the cameras of this kind that can be opened now;
* ``open_camera(backend, ref, settings, sky=None) -> Camera``: one of them, not yet opened.

Modules are imported only when used, so a missing SDK or a driver error affects only its own backend.

Settings: ``camera_choice`` is the chosen camera's key (``CameraRef.key``: backend and serial number, or the
model when the camera has no serial) and ``camera_model`` its model (some makers tell the serial number only
once the camera is open: ``remembered``), ``camera_settings[key]`` a camera's own gain, offset ...,
``sdk_paths[vendor]`` another copy of a maker's library to use, ``camera_params[backend]`` a backend's own
settings (the INDI server's address ...).
"""
from __future__ import annotations

import importlib
import logging
import sys
import threading
import time
from dataclasses import dataclass

from .. import native, sdk_store
from ..camera import Camera, CameraError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CameraRef:
    """A camera that can be opened: found by a scan, or remembered in the settings."""
    backend: str  # Backend.key
    id: str  # what the backend opens it by now: an index, a ProgID, a device number, an INDI device...
    model: str  # e.g. "ASI462MC"
    serial: str = ""  # a lasting id, if the camera has one
    where: str = ""  # shown after the name: a network address, a driver ...

    @property
    def key(self) -> str:
        """What the settings keep: lasts across sessions and USB ports."""
        return f"{self.backend}:{self.serial or self.model}"

    def matches(self, key: str) -> bool:
        """Is this the camera saved as `key`? (Also by model: older settings, a camera without a serial.)"""
        return key in (self.key, f"{self.backend}:{self.model}")


def remembered(refs: list[CameraRef], key: str, model: str = "") -> list[CameraRef]:
    """The cameras of a scan that can be the one saved as `key`, a camera of this `model`: the very one if its
    serial number is known, else those of its model (ZWO's and ToupTek's scans give no serial number)."""
    exact = [r for r in refs if r.key == key]
    if exact:
        return exact
    backend = key.partition(":")[0]
    return [r for r in refs if r.matches(key) or (model and (r.backend, r.model) == (backend, model))]


@dataclass(frozen=True)
class Backend:
    key: str  # "zwo", "altaircam" ...
    label: str  # the maker, shown before the model: "ZWO", "Altair" ...
    module: str  # the driver module, relative to this package: ".zwo"
    sdk: str | None = None  # the maker's library: its key in the SDK manifest and in settings.sdk_paths
    systems: tuple[str, ...] = ("win32", "linux")
    blurb: str = ""
    native: bool = True  # False: a general interface (ASCOM, Alpaca, INDI), listed after the makers

    def available(self) -> bool:
        return any(sys.platform.startswith(s) for s in self.systems)

    def driver(self):
        return importlib.import_module(self.module, __package__)


def _touptek(key: str, label: str, blurb: str = "") -> Backend:
    return Backend(key, label, ".touptek", key, blurb=blurb or f"{label} cameras (ToupTek's SDK, {key} library).")


BACKENDS: dict[str, Backend] = {b.key: b for b in [
    Backend("sim", "Simulator", ".simulated", None, ("win32", "linux", "darwin"),
            "A simulated camera looking at a simulated sky: works without any hardware."),
    Backend("zwo", "ZWO", ".zwo", "zwo", blurb="ZWO ASI cameras (ZWO's ASICamera2 SDK)."),
    Backend("playerone", "Player One", ".playerone", "playerone",
            blurb="Player One Astronomy cameras (PlayerOneCamera SDK)."),
    Backend("qhy", "QHY", ".qhy", "qhy", blurb="QHYCCD cameras in live (video) mode (qhyccd SDK)."),
    Backend("svbony", "SVBONY", ".svbony", "svbony", blurb="SVBONY cameras (SVBCameraSDK): SV105, SV305, SV405 …"),
    _touptek("toupcam", "ToupTek"),
    _touptek("altaircam", "Altair"),
    _touptek("bressercam", "Bresser"),
    _touptek("mallincam", "MallinCam"),
    _touptek("nncam", "RisingCam"),
    _touptek("ogmacam", "OGMA"),
    _touptek("omegonprocam", "Omegon"),
    _touptek("starshootg", "Orion"),
    _touptek("tscam", "TS"),
    _touptek("meadecam", "Meade"),
    _touptek("svbonycam", "SVBONY", "SVBONY's ToupTek-made cameras (svbonycam library), e.g. the SC571CC and SC715C."),
    Backend("ascom", "ASCOM", ".ascom_camera", None, ("win32",),
            "Any camera with an ASCOM driver (Windows). Slower than the makers' own SDKs: single exposures, "
            "no video stream.", native=False),
    Backend("alpaca", "Alpaca", ".alpaca_camera", None, ("win32", "linux", "darwin"),
            "A camera served over the network by ASCOM Alpaca. Single exposures, no video stream.", native=False),
    Backend("indi", "INDI", ".indi_camera", None, ("win32", "linux", "darwin"),
            "A camera on a running INDI server (this computer or another one). Single exposures, no video "
            "stream.", native=False),
]}


def backends() -> list[Backend]:
    return [b for b in BACKENDS.values() if b.available()]


def label(ref: CameraRef) -> str:
    b = BACKENDS.get(ref.backend)
    text = f"{b.label if b else ref.backend} {ref.model}"
    return f"{text} ({ref.where})" if ref.where else text


@dataclass
class ScanResult:
    cameras: list[CameraRef]
    problems: dict[str, str]  # backend key -> why it found nothing (no library, an error ...)


def scan(settings, which: list[str] | None = None, timeout: float = 10.0) -> ScanResult:
    """Every connected camera, asking all the backends at once (each in a thread, so a slow or hanging SDK only
    delays its own cameras, up to `timeout`)."""
    todo = [b for b in backends() if (which is None or b.key in which)
            and b.key not in (getattr(settings, "camera_scan_skip", None) or [])]
    found: dict[str, list[CameraRef]] = {}
    problems: dict[str, str] = {}

    def run(b: Backend) -> None:
        try:
            found[b.key] = list(b.driver().scan(b, settings))
        except Exception as e:  # noqa: BLE001 - a backend's trouble is reported, never fatal
            problems[b.key] = str(e).splitlines()[0] if str(e) else type(e).__name__
            log.info("camera scan %s: %s", b.key, e)

    threads = [threading.Thread(target=run, args=(b,), daemon=True, name=f"scan-{b.key}") for b in todo]
    for t in threads:
        t.start()
    end = time.monotonic() + timeout
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    for b, t in zip(todo, threads):
        if t.is_alive():
            problems[b.key] = "no answer in time"
    cams = [c for b in todo for c in found.get(b.key, [])]
    return ScanResult(cams, problems)


def open_camera(ref: CameraRef, settings, sky=None) -> Camera:
    b = BACKENDS.get(ref.backend)
    if b is None:
        raise CameraError(f"unknown kind of camera {ref.backend!r}")
    return b.driver().open_camera(b, ref, settings, sky)


def sdk_path(settings, vendor: str | None) -> str | None:
    """The library the user chose for this maker, if any (None: the usual search, hardware.native)."""
    if not vendor:
        return None
    return ((getattr(settings, "sdk_paths", None) or {}).get(vendor)) or None


def library(backend: Backend):
    """The maker's library this backend loads (a native.LibSpec), None for a backend without one."""
    if not backend.native or backend.sdk is None:
        return None
    if backend.module == ".touptek":
        from .touptek import sdk

        return sdk.lib_spec(backend.key)
    return importlib.import_module(backend.module + ".sdk", __package__).LIB


def try_libraries() -> dict[str, str]:
    """Load every maker's library that comes with the app on this computer: maker -> "" or why it does not load.
    (For the smoke test of a build. A camera scan only logs it, and shows no cameras of that maker.)"""
    tag, sdks = native.platform_tag(), sdk_store.load_manifest().get("sdks", {})
    out = {}
    for key in sorted(k for k, sdk in sdks.items() if tag in sdk.get("platforms", {})):
        spec = library(BACKENDS[key])
        path = spec.bundled()
        try:
            if path is None:
                raise OSError(f"{spec.filename()} is not in the program")
            native.load_file(spec, str(path))
            out[key] = ""
        except OSError as e:
            out[key] = native.why(e)
    return out


def library_status(backend: Backend, settings) -> tuple[str, str]:
    """(where the library is, how it got there: "chosen", "bundled", "installed" or "missing"), without loading
    it. "installed": found by the search (the maker's software, the system); "missing": not found."""
    import os

    spec = library(backend)
    if spec is None:
        return "", ""
    chosen = sdk_path(settings, backend.sdk)
    if chosen:
        return chosen, "chosen" if os.path.isfile(chosen) else "missing"
    b = spec.bundled()
    if b is not None:
        return str(b), "bundled"
    for c in spec.candidates():
        if os.path.isabs(c) and os.path.isfile(c):
            return c, "installed"
    return spec.filename(), "missing"


def params(settings, backend: str) -> dict:
    return dict((getattr(settings, "camera_params", None) or {}).get(backend) or {})


# --------------------------------------------------------------------------- older settings
def legacy_key(choice: str) -> str:
    """An older camera_choice ("Simulator ASI178MC", "ZWO #0 ASI462MC") as a key ("sim:ASI178MC",
    "zwo:ASI462MC"); a key stays as it is."""
    if choice.startswith("Simulator "):
        return "sim:" + choice.split()[-1]
    if choice.startswith("ZWO #"):
        parts = choice.split(maxsplit=2)
        return "zwo:" + (parts[2] if len(parts) == 3 else "")
    return choice


CONTROLS = ("gain", "offset", "wb_r", "wb_b", "bandwidth", "high_speed")  # kept per camera (settings.camera_settings)


def migrate(settings) -> None:
    """Bring older settings to the keys and the per-maker library paths."""
    settings.camera_choice = legacy_key(settings.camera_choice or "") or "sim:ASI178MC"
    if settings.camera_choice.startswith("sim:") and getattr(settings, "controls_backend", "") == "zwo":
        settings.controls_backend = "sim"  # (saved as ZWO's until 0.1.0: tried on the simulator, not for a camera)
    if getattr(settings, "controls_backend", ""):  # one set of controls for all cameras: it is the last one's
        old = {k: getattr(settings, k) for k in CONTROLS if getattr(settings, k) is not None}
        if old and settings.controls_backend == settings.camera_choice.partition(":")[0]:
            settings.camera_settings.setdefault(settings.camera_choice, old)
        settings.controls_backend = ""
        for k in CONTROLS:
            setattr(settings, k, None)
    if getattr(settings, "guide_cal_camera", ""):
        settings.guide_cal_camera = legacy_key(settings.guide_cal_camera)
    paths = dict(getattr(settings, "sdk_paths", None) or {})
    if getattr(settings, "zwo_lib", ""):
        paths.setdefault("zwo", settings.zwo_lib)
        settings.zwo_lib = ""
    settings.sdk_paths = paths
