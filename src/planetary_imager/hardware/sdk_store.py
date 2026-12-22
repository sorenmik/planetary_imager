"""The camera makers' SDK libraries: which version of each the app uses, and getting them.

The libraries are not kept in this repository. Each SDK version is a release of
https://github.com/sorenmik/planetary_imager_sdks with one zip per platform (the libraries, the maker's licence
and, on Linux, its udev rules). ``sdk/manifest.json`` (in this package, committed) pins the version, the zip's
name and its SHA-256 for every vendor and platform; ``fetch()`` downloads a zip, checks the hash and unpacks it
into ``sdk/<vendor>/<platform>/``, where ``hardware.native`` finds it. The release builds include those
folders; a source checkout gets them with ``scripts/fetch_sdks.py`` (``scripts/run.sh`` does it for you).

``scripts/update_sdks.py`` makes the zips from a maker's own download and writes the manifest.
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .native import SDK_DIR, platform_tag

MANIFEST = SDK_DIR / "manifest.json"
USER_AGENT = "planetary-imager-sdk-fetch"


@dataclass(frozen=True)
class Asset:
    vendor: str
    version: str
    platform: str
    name: str  # the zip's file name in the release
    sha256: str
    size: int
    url: str

    @property
    def folder(self) -> Path:
        return SDK_DIR / self.vendor / self.platform


def load_manifest(path: Path = MANIFEST) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"repo": "", "sdks": {}}


#: what a platform may pin for itself, when its library is another version than the vendor's other platforms'
#: (SVBONY's svbonycam: Windows from SVBONY's driver, Linux from INDI)
PER_PLATFORM = ("version", "tag", "licence", "licence_source", "source")


def for_platform(sdk: dict, platform: str) -> dict:
    """A vendor's manifest entry as it applies on `platform`: its own version, release, licence and source if
    it has them, else the vendor's."""
    a = sdk.get("platforms", {}).get(platform, {})
    return {**sdk, **{k: a[k] for k in PER_PLATFORM if k in a}}


def assets(manifest: dict | None = None, platform: str | None = None) -> list[Asset]:
    """Every zip of the manifest (only those for `platform`, if given)."""
    m = manifest if manifest is not None else load_manifest()
    repo = m.get("repo", "")
    out = []
    for vendor, sdk in sorted(m.get("sdks", {}).items()):
        for plat, a in sorted(sdk.get("platforms", {}).items()):
            if platform is not None and plat != platform:
                continue
            e = for_platform(sdk, plat)
            url = f"https://github.com/{repo}/releases/download/{e['tag']}/{a['asset']}"
            out.append(Asset(vendor, e["version"], plat, a["asset"], a["sha256"], int(a["size"]), url))
    return out


def stamp(folder: Path) -> Path:
    return folder / ".sha256"


def is_current(a: Asset) -> bool:
    """Is this zip already unpacked in its folder (the same one: its hash is noted there)?"""
    try:
        return stamp(a.folder).read_text().strip() == a.sha256
    except OSError:
        return False


def download(a: Asset, timeout: float = 120.0) -> bytes:
    req = urllib.request.Request(a.url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - a fixed https URL
        data = r.read()
    got = hashlib.sha256(data).hexdigest()
    if got != a.sha256:
        raise ValueError(f"{a.name}: SHA-256 {got} is not the manifest's {a.sha256}")
    return data


def unpack(a: Asset, data: bytes) -> None:
    """Replace the vendor's folder for this platform with the zip's contents."""
    folder = a.folder
    tmp = folder.with_name(folder.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            target = (tmp / info.filename).resolve()
            if not target.is_relative_to(tmp.resolve()):  # never write outside the folder
                raise ValueError(f"{a.name}: bad path {info.filename!r} in the zip")
        z.extractall(tmp)
    stamp(tmp).write_text(a.sha256 + "\n")
    if folder.exists():
        try:
            shutil.rmtree(folder)
        except PermissionError as e:  # Windows: a library in it is loaded (the app, or a test, is running)
            shutil.rmtree(tmp, ignore_errors=True)
            raise PermissionError(f"{folder} is in use: close Planetary Imager (and anything else using the "
                                  f"{a.vendor} library) and try again") from e
    tmp.rename(folder)


def fetch(platform: str | None = None, vendors: list[str] | None = None, force: bool = False,
          say=print) -> list[Asset]:
    """Download and unpack what is missing or out of date for `platform` (default: this computer's).
    Returns the assets fetched."""
    platform = platform or platform_tag()
    done = []
    for a in assets(platform=platform):
        if vendors and a.vendor not in vendors:
            continue
        if not force and is_current(a):
            continue
        say(f"{a.vendor} {a.version} {a.platform}: downloading {a.name} ({a.size / 1e6:.1f} MB)")
        unpack(a, download(a))
        done.append(a)
    return done


def missing(platform: str | None = None) -> list[Asset]:
    """The manifest's zips for `platform` that are not (or not in this version) unpacked."""
    return [a for a in assets(platform=platform or platform_tag()) if not is_current(a)]


def licences() -> list[tuple[str, str, Path]]:
    """(vendor, version, licence file) of every SDK that is here, for the About box and the notices."""
    out = []
    m = load_manifest()
    for vendor, sdk in sorted(m.get("sdks", {}).items()):
        tag = platform_tag()
        folder = SDK_DIR / vendor / tag if tag else None
        if folder is None or not folder.is_dir():
            continue
        for f in sorted(folder.glob("LICENSE*")):
            out.append((vendor, for_platform(sdk, tag)["version"], f))
    return out
