"""Make the SDK zips for one camera maker from the maker's own download, and pin them in the manifest.

    python scripts/update_sdks.py zwo                   download the maker's SDK, make the zips, update the manifest
    python scripts/update_sdks.py zwo SDK.zip           use an already downloaded SDK (zip / tar, nested is fine)
    python scripts/update_sdks.py zwo --upload          also publish them: a release of the SDK repository
                                                        (needs the GitHub CLI, gh, logged in)
    python scripts/update_sdks.py --list                the makers this script knows

One zip per platform (windows-x64, linux-x64, linux-arm64, linux-armv7) holds the libraries, the maker's licence
and, on Linux, its udev rules. They are written to build/sdk_release/<vendor>-<version>/ and published as the
release "<vendor>-<version>" of https://github.com/sorenmik/planetary_imager_sdks. The manifest
(src/planetary_imager/sdk/manifest.json) then names that release, every zip and its SHA-256.

Licences: a maker's SDK is only packed when its own download contains a licence file (VendorSpec.licence), or
when --licence-file gives the maker's written permission. That text goes into every zip. Never publish a maker's
files without one of the two.

Makers in SPECS: ZWO (MIT, published) and Player One (on hold: its licence does not name redistribution
explicitly; waiting for Player One's confirmation, see VendorSpec.hold). Not here, as of December 2026, for want of such a licence:
QHYCCD (the only licence in its SDK is fxload's GPL, not the SDK's), ToupTek and the brands it builds for
(Altair, Omegon, MallinCam, RisingCam, OGMA, Bresser, Orion, TS, Meade: no licence in their downloads) and
SVBONY (no stated terms). Their cameras work with the library from the maker's own software (see the app's
Camera setup). Before adding a maker, read the licence in its own download: a licence file that merely exists
is not enough, it has to allow redistribution.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "src" / "planetary_imager" / "sdk" / "manifest.json"
OUT = ROOT / "build" / "sdk_release"
REPO = "sorenmik/planetary_imager_sdks"
UA = {"User-Agent": "Mozilla/5.0 (planetary-imager update_sdks)"}  # some makers refuse other agents


@dataclass
class VendorSpec:
    key: str
    name: str  # the maker, for the release notes
    urls: tuple[str, ...]  # the maker's own downloads (latest): one, or e.g. Windows and Linux separately
    #: regex on the unpacked files' paths; group 1 is the SDK version
    version: str
    #: platform -> [(glob of a file in the unpacked download, its name in the zip)]
    files: dict[str, list[tuple[str, str]]]
    #: globs of the maker's licence file(s) in the download; at least one must be found
    licence: list[str]
    licence_name: str  # what the licence is, for the manifest and the notes, e.g. "MIT"
    #: platform -> [(glob, name)] of other files: udev rules ...
    extra: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    homepage: str = ""
    #: why it must not be published yet (a licence that is unclear about redistribution, a question to the
    #: maker); packing and uploading are refused until it is "" or --licence-file gives written permission
    hold: str = ""


LINUX = ("linux-x64", "linux-arm64", "linux-armv7")

SPECS: dict[str, VendorSpec] = {s.key: s for s in [
    VendorSpec(
        "zwo", "ZWO", ("https://dl.zwoastro.com/software?app=DeveloperCameraSdk&platform=windows86&region=Overseas",),
        r"ASI_Windows_SDK_V([\d.]+)",
        {"windows-x64": [("*ASI_Windows_SDK*/lib/x64/ASICamera2.dll", "ASICamera2.dll")],
         "linux-x64": [("*/lib/x64/libASICamera2.so.*", "libASICamera2.so")],
         "linux-arm64": [("*/lib/armv8/libASICamera2.so.*", "libASICamera2.so")],
         "linux-armv7": [("*/lib/armv7/libASICamera2.so.*", "libASICamera2.so")]},
        ["*ASI_Windows_SDK*/license.txt"], "MIT",
        {p: [("*/lib/asi.rules", "asi.rules")] for p in LINUX},
        "https://www.zwoastro.com/software/"),
    VendorSpec(
        "playerone", "Player One Astronomy",
        ("https://player-one-astronomy.com/download/softwares/PlayerOne_Camera_SDK_Windows_V3.11.0.zip",
         "https://player-one-astronomy.com/download/softwares/PlayerOne_Camera_SDK_Linux_V3.11.0.tar.gz"),
        r"PlayerOne_Camera_SDK_Windows_V([\d.]+?)\.zip",
        {"windows-x64": [("*Windows*/lib/x64/PlayerOneCamera.dll", "PlayerOneCamera.dll")],
         "linux-x64": [("*Linux*/lib/x64/libPlayerOneCamera.so.*.*.*", "libPlayerOneCamera.so")],
         "linux-arm64": [("*Linux*/lib/arm64/libPlayerOneCamera.so.*.*.*", "libPlayerOneCamera.so")],
         "linux-armv7": [("*Linux*/lib/arm32/libPlayerOneCamera.so.*.*.*", "libPlayerOneCamera.so")]},
        ["*Windows*/license.txt"], "Player One SDK licence (use and redistribution, keep the notice)",
        {p: [("*Linux*/udev/99-player_one_astronomy.rules", "99-player_one_astronomy.rules")] for p in LINUX},
        "https://player-one-astronomy.com/service/software/",
        hold="its licence allows use 'without any restrictions' and asks for the notice in all copies, but does "
             "not say redistribution in so many words: asked Player One (support@player-one-astronomy.com) to "
             "confirm, December 2026"),
]}


# --------------------------------------------------------------------------- unpacking
def _safe_name(root: Path, name: str) -> Path:
    p = (root / name).resolve()
    if not p.is_relative_to(root.resolve()):
        raise ValueError(f"bad path in archive: {name!r}")
    return p


def unpack_all(data: bytes, name: str, root: Path, depth: int = 0) -> None:
    """Unpack an archive into root, and the archives inside it into folders named after them."""
    root.mkdir(parents=True, exist_ok=True)
    low = name.lower()
    if low.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                _safe_name(root, info.filename)
            z.extractall(root)
    elif re.search(r"\.(tar(\.(gz|bz2|xz))?|tgz|tbz2?)$", low):
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            t.extractall(root, filter="data")
    else:
        (root / name).write_bytes(data)
        return
    if depth < 3:
        for p in sorted(root.rglob("*")):
            if p.is_file() and not p.is_symlink() and re.search(r"\.(zip|tar|tgz|tbz2?|tar\.(gz|bz2|xz))$",
                                                                  p.name.lower()):
                unpack_all(p.read_bytes(), p.name, p.with_name(p.name + ".d"), depth + 1)


def find(root: Path, pattern: str) -> list[Path]:
    """Files whose path under root matches the glob (``*`` also crosses folders), symlinks left out."""
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            rel = p.relative_to(root).as_posix()
            if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(rel, "*/" + pattern):
                out.append(p)
    return out


def one(root: Path, pattern: str, what: str) -> Path:
    hits = find(root, pattern)
    if len(hits) != 1:
        raise SystemExit(f"{what}: expected one file for {pattern!r}, found {len(hits)}: "
                         + ", ".join(str(h.relative_to(root)) for h in hits[:6]))
    return hits[0]


# --------------------------------------------------------------------------- packing
def pack(spec: VendorSpec, root: Path, licence_file: Path | None) -> tuple[str, Path, dict]:
    """(version, folder of the zips, manifest entry)."""
    names = [p.relative_to(root).as_posix() for p in root.rglob("*")]
    version = next((m.group(1).rstrip(".") for n in names if (m := re.search(spec.version, n))), None)
    if not version:
        raise SystemExit(f"{spec.key}: no version found ({spec.version!r})")
    if licence_file is not None:
        lic = [(licence_file, f"LICENSE-{spec.key.upper()}.txt")]
        lic_source = f"supplied: {licence_file.name}"
    else:
        found = [p for g in spec.licence for p in find(root, g)]
        if not found:
            raise SystemExit(f"{spec.key}: the download has no licence file ({spec.licence}). Do not publish it: "
                             "ask the maker for permission and pass it with --licence-file.")
        lic = [(p, f"LICENSE-{spec.key.upper()}" + ("" if i == 0 else f"-{i}") + (p.suffix or ".txt"))
               for i, p in enumerate(found)]
        lic_source = "in the maker's download: " + ", ".join(p.relative_to(root).as_posix() for p, _ in lic)
    out = OUT / f"{spec.key}-{version}"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    platforms = {}
    for plat, wanted in spec.files.items():
        zname = f"{spec.key}-{version}-{plat}.zip"
        zpath = out / zname
        members = [(one(root, pattern, f"{spec.key} {plat}"), arc) for pattern, arc in wanted + spec.extra.get(plat, [])]
        with zipfile.ZipFile(zpath, "w") as z:
            for p, arc in members + lic:  # fixed dates: the same download always gives the same zip (and hash)
                info = zipfile.ZipInfo(arc, date_time=(2000, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                z.writestr(info, p.read_bytes(), compresslevel=9)
        data = zpath.read_bytes()
        platforms[plat] = {"asset": zname, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        print(f"  {zname}  {len(data) / 1e6:.1f} MB")
    entry = {"version": version, "tag": f"{spec.key}-{version}", "licence": spec.licence_name,
             "licence_source": lic_source, "source": spec.urls[0], "platforms": platforms}
    return version, out, entry


def write_manifest(key: str, entry: dict) -> None:
    m = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    m.setdefault("repo", REPO)
    m.setdefault("sdks", {})[key] = entry
    m["sdks"] = dict(sorted(m["sdks"].items()))
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")


def upload(spec: VendorSpec, entry: dict, folder: Path) -> None:
    gh = shutil.which("gh")
    tag = entry["tag"]
    if gh is None:
        raise SystemExit(f"gh (the GitHub CLI) is not installed: create the release {tag} on "
                         f"https://github.com/{REPO}/releases by hand and attach the files in {folder}")
    notes = (f"{spec.name} camera SDK {entry['version']}: the libraries Planetary Imager uses, unchanged, as "
             f"published by {spec.name} ({spec.homepage or spec.urls[0]}).\n\n"
             f"Licence: {entry['licence']} ({entry['licence_source']}); the licence text is in every zip.")
    files = [str(folder / p["asset"]) for p in entry["platforms"].values()]
    subprocess.run([gh, "release", "create", tag, "-R", REPO, "--title", f"{spec.name} SDK {entry['version']}",
                    "--notes", notes, *files], check=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("vendor", nargs="?")
    ap.add_argument("sources", nargs="*", help="the maker's SDK download(s) (files); default: download them")
    ap.add_argument("--licence-file", type=Path, help="the maker's written permission, when the download has "
                                                       "no licence")
    ap.add_argument("--upload", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    if args.list or not args.vendor:
        for s in SPECS.values():
            print(f"{s.key:14s} {s.name:22s} {s.licence_name[:40]:40s} {s.urls[0]}")
        return 0
    spec = SPECS.get(args.vendor)
    if spec is None:
        raise SystemExit(f"unknown maker {args.vendor!r}; --list shows them")
    if spec.hold and args.licence_file is None:
        raise SystemExit(f"{spec.name}'s SDK is on hold: {spec.hold}.\nWhen the maker allows it, clear "
                         f"VendorSpec.hold (or give its written permission with --licence-file).")
    downloads: list[tuple[bytes, str]] = []
    if args.sources:
        downloads = [(Path(f).read_bytes(), Path(f).name) for f in args.sources]
    else:
        for url in spec.urls:
            print(f"Downloading {url}")
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=600) as r:
                name = Path(urllib.request.url2pathname(r.url.split("?")[0])).name
                if not re.search(r"\.(zip|tar|tgz|gz|bz2|xz)$", name.lower()):
                    name = f"{spec.key}-sdk-{len(downloads)}.zip"
                downloads.append((r.read(), name))
    with tempfile.TemporaryDirectory(prefix=f"sdk-{spec.key}-") as tmp:
        root = Path(tmp)
        for data, name in downloads:  # each into a folder named after it: the specs' globs see that name
            unpack_all(data, name, root / (name + ".d"))
        version, folder, entry = pack(spec, root, args.licence_file)
    write_manifest(spec.key, entry)
    print(f"{spec.name} SDK {version}: zips in {folder}, manifest updated ({MANIFEST.relative_to(ROOT)})")
    if args.upload:
        upload(spec, entry, folder)
        print(f"Published as the release {entry['tag']} of {REPO}")
    else:
        print("Not published yet: run again with --upload (or attach the zips to a release by hand).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
