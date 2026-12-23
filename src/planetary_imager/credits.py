"""Who and what Planetary Imager builds on, for the About window: the camera makers' SDKs it includes (with each
SDK's version: ToupTek asks for that, and every included maker is credited the same way), the data it downloads
and the libraries it is built with. No Qt here, so it can be tested and used without the GUI.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import app_dir
from .hardware import sdk_store
from .hardware.native import platform_tag

HOMEPAGE = "https://github.com/sorenmik/planetary_imager"
COPYRIGHT = "Copyright (c) 2026 The Planetary Imager contributors"
AUTHOR, AUTHOR_EMAIL = "Søren Mikkelsen", "smikkelsen@gmail.com"
TOUPTEK = "Hangzhou ToupTek Photonics Co., Ltd."


@dataclass(frozen=True)
class Maker:
    name: str  # the brand, as credited
    sdk: str  # what its SDK or library is called
    holder: str = ""  # the company, as it names itself (in its licence or its answer), if known
    made_by: str = ""  # who wrote it, when that is not the brand (ToupTek, for the brands' copies of its SDK)


#: every maker whose cameras the app supports with the maker's own SDK (an SDK without an entry here is credited
#: by its key)
MAKERS: dict[str, Maker] = {
    "zwo": Maker("ZWO", "ASICamera2 camera SDK", "ZWO Company"),
    "playerone": Maker("Player One Astronomy", "Player One Camera SDK (PlayerOneCamera)"),
    "qhy": Maker("QHYCCD", "QHYCCD camera SDK (qhyccd)"),
    "svbony": Maker("SVBONY", "SVBONY camera SDK (SVBCameraSDK)"),
    "toupcam": Maker("ToupTek", "ToupTek camera SDK (toupcam)", TOUPTEK),
    "altaircam": Maker("Altair Astro", "Altair camera library (altaircam)", made_by=TOUPTEK),
    "omegonprocam": Maker("Omegon", "Omegon camera library (omegonprocam)", made_by=TOUPTEK),
    "mallincam": Maker("MallinCam", "MallinCam camera library (mallincam)", made_by=TOUPTEK),
    "ogmacam": Maker("OGMA", "OGMA camera library (ogmacam)", "OGMAVision LLC", made_by=TOUPTEK),
    "bressercam": Maker("Bresser", "Bresser camera library (bressercam)", made_by=TOUPTEK),
    "nncam": Maker("RisingCam", "RisingCam camera library (nncam)", made_by=TOUPTEK),
    "starshootg": Maker("Orion", "Orion StarShoot camera library (starshootg)", made_by=TOUPTEK),
    "tscam": Maker("Teleskop-Service (TS)", "TS camera library (tscam)", made_by=TOUPTEK),
    "meadecam": Maker("Meade", "Meade camera library (meadecam)", made_by=TOUPTEK),
    "svbonycam": Maker("SVBONY", "SVBONY camera library for its ToupTek-made cameras (svbonycam)", made_by=TOUPTEK),
}


@dataclass
class SdkCredit:
    """One camera SDK included with the app."""
    vendor: str  # its key in the manifest
    maker: Maker
    version: str
    licence: str  # how it may be included: the maker's licence, or its written permission
    present: bool  # its files are here (a source checkout gets them with scripts/fetch_sdks.py)
    licence_files: list[Path] = field(default_factory=list)  # its LICENSE* files (licence, permission)
    chosen: str = ""  # another copy of the library chosen in Camera setup (this one is then not used)


def included_sdks(settings=None, manifest: dict | None = None, platform: str | None = None) -> list[SdkCredit]:
    """The camera SDKs the app includes on this platform (all the manifest pins for it), by maker's name."""
    m = manifest if manifest is not None else sdk_store.load_manifest()
    plat = platform or platform_tag()
    if not plat:
        return []
    chosen = dict(getattr(settings, "sdk_paths", None) or {})
    out = []
    for a in sdk_store.assets(m, plat):
        files = sorted(a.folder.glob("LICENSE*")) if a.folder.is_dir() else []
        out.append(SdkCredit(a.vendor, MAKERS.get(a.vendor, Maker(a.vendor, f"{a.vendor} camera SDK")), a.version,
                             str(sdk_store.for_platform(m["sdks"][a.vendor], plat).get("licence", "")), _has_library(a.folder), files,
                             chosen.get(a.vendor) or ""))
    return sorted(out, key=lambda c: (c.maker.name.lower(), c.vendor))


@dataclass
class SupportedSdk:
    """The SDK of a maker whose cameras the app supports, included or not."""
    vendor: str
    maker: Maker
    included: SdkCredit | None  # None: the library comes from the maker's own software
    where: str  # where the library is found on this computer (a path), or its file name when it is not
    how: str  # registry.library_status: "chosen", "bundled", "installed" or "missing"


def supported_sdks(settings=None) -> list[SupportedSdk]:
    """Every maker's SDK the app can use on this system (by maker's name), each with whether it is included and
    where its library is found (without loading it)."""
    from .hardware.cameras import registry

    included = {c.vendor: c for c in included_sdks(settings)}
    out, seen = [], set()
    for b in registry.BACKENDS.values():  # (not registry.backends(): the tests narrow that to the simulator)
        if not b.available() or not b.native or not b.sdk or b.sdk in seen:
            continue
        seen.add(b.sdk)
        try:
            where, how = registry.library_status(b, settings)
        except Exception:  # noqa: BLE001 - the About window never fails on one maker's library
            where, how = "", "missing"
        out.append(SupportedSdk(b.sdk, MAKERS.get(b.sdk, Maker(b.label, f"{b.sdk} camera library")),
                                included.get(b.sdk), where, how))
    return sorted(out, key=lambda s: (s.maker.name.lower(), s.vendor))


def sdk_name(m: Maker) -> str:
    """A maker's SDK without a version: "Altair camera library (altaircam), made by Hangzhou ToupTek …"."""
    if m.made_by:
        return f"{m.sdk}, made by {m.made_by}" + (f" for {m.holder}" if m.holder else "")
    return m.sdk + (f", (c) {m.holder}" if m.holder else "")


NOT_INCLUDED = ("Not included with Planetary Imager. Its cameras use the copy of this library that {maker}'s own "
                "software installs (or the one chosen in Camera setup), under {maker}'s own licence terms, which "
                "come with that software.")


def _has_library(folder: Path) -> bool:
    """Are the SDK's libraries in its folder? (Not only its licence, notes or udev rules; a built app may not
    carry the hash stamp that sdk_store.is_current checks.)"""
    if not folder.is_dir():
        return False
    return any(f.is_file() and not f.name.startswith(("LICENSE", ".")) and f.suffix != ".rules"
               for f in folder.iterdir())


def sdk_detail(c: SdkCredit) -> str:
    """An included SDK, after its maker's name: "ASICamera2 camera SDK 1.42, (c) ZWO Company. MIT"."""
    text = sdk_name(c.maker).replace(c.maker.sdk, f"{c.maker.sdk} {c.version}", 1)
    if not c.licence:
        return text
    return text + ("" if text.endswith(".") else ".") + f" {c.licence[:1].upper()}{c.licence[1:]}"


def sdk_line(c: SdkCredit) -> str:
    """One included SDK as a line of text: "ZWO: ASICamera2 camera SDK 1.42, (c) ZWO Company. MIT"."""
    return f"{c.maker.name}: {sdk_detail(c)}"


def data_credits() -> list[str]:
    """The data the app brings along or downloads, as its sources ask to be credited."""
    from . import weather
    from .bodies import sun_data
    from .lunar import maps

    return [maps.CREDIT, sun_data.CREDIT, weather.CREDIT]


def built_with() -> list[tuple[str, str, str]]:
    """(name, version, licence) of the main libraries the app runs on; the version is "" when unknown."""
    import platform as _platform
    import sys

    def version(module: str) -> str:
        try:
            return str(__import__(module).__version__)
        except Exception:  # noqa: BLE001 - not installed, or no version: shown without one
            return ""

    rows = [("Python", _platform.python_version(), "PSF License"),
            ("Qt", _qt_version(), "LGPL v3"),
            ("Qt for Python (PySide6)", version("PySide6"), "LGPL v3"),
            ("NumPy", version("numpy"), "BSD"),
            ("OpenCV", version("cv2"), "Apache 2.0"),
            ("pyqtgraph", version("pyqtgraph"), "MIT"),
            ("pySerial", version("serial"), "BSD")]
    if sys.platform.startswith("win"):
        rows.append(("pywin32", "", "PSF License"))
    return rows


def _qt_version() -> str:
    try:
        from PySide6.QtCore import qVersion

        return qVersion()
    except Exception:  # noqa: BLE001
        return ""


def app_licence() -> str:
    """The text of the app's own licence (LICENSE in a source checkout, LICENSE.txt next to the program)."""
    for name in ("LICENSE", "LICENSE.txt"):
        p = app_dir() / name
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace").strip()
    return f"MIT License\n\n{COPYRIGHT}\n\nThe full text: {HOMEPAGE}/blob/main/LICENSE"


def library_licences() -> list[tuple[str, str]]:
    """(title, licence texts) of the libraries inside the downloaded program (Qt, Python, OpenCV ...), from the
    THIRD-PARTY-NOTICES.txt next to it (written by scripts/third_party_notices.py). Empty in a source checkout,
    which contains none of them: there they are separate Python packages, each with its own licence."""
    p = app_dir() / "THIRD-PARTY-NOTICES.txt"
    if not p.is_file():
        return []
    rule = re.escape("=" * 78)
    parts = re.split(rf"^{rule}\n(.+)\n{rule}\n", p.read_text(encoding="utf-8", errors="replace"), flags=re.M)
    return [(t, b.strip()) for t, b in zip(parts[1::2], parts[2::2], strict=True)
            if not re.match(r"\w+ SDK ", t)]  # (the camera SDKs have their own entries)


def licence_texts(settings=None) -> list[tuple[str, str]]:
    """(title, text) of every licence to show: the app's, each included SDK's licence and permission files, a note
    for every other supported maker's SDK (not included: the maker's own terms apply), then the libraries'."""
    out = [("Planetary Imager", app_licence())]
    for c in included_sdks(settings):
        for f in c.licence_files:
            kind = "written permission" if "PERMISSION" in f.name.upper() else "licence"
            out.append((f"{c.maker.name} {c.maker.sdk} {c.version}: {kind}",
                        f.read_text(encoding="utf-8", errors="replace").strip()))
    for s in supported_sdks(settings):
        if s.included is None:
            out.append((f"{s.maker.name} {s.maker.sdk}: not included", NOT_INCLUDED.format(maker=s.maker.name)))
    return out + library_licences()
