"""Make the SDK zips for one camera maker from the maker's own download, and pin them in the manifest.

    python scripts/update_sdks.py zwo                   download the maker's SDK, make the zips, update the manifest
    python scripts/update_sdks.py zwo SDK.zip           use an already downloaded SDK (zip / tar, nested is fine)
    python scripts/update_sdks.py zwo --upload          also publish them: a release of the SDK repository
                                                        (needs the GitHub CLI, gh, logged in)
    python scripts/update_sdks.py --list                the makers this script knows
    python scripts/update_sdks.py qhy --permission docs/permissions/qhy.md  pack with the maker's written permission
    python scripts/update_sdks.py --permission-template qhy                 print an empty permission file
    python scripts/update_sdks.py --check-permission docs/permissions/qhy.md qhy  check one without packing

One zip per platform (windows-x64, linux-x64, linux-arm64, linux-armv7) holds the libraries, the maker's licence
and, on Linux, its udev rules. They are written to build/sdk_release/<vendor>-<version>/ and published as the
release "<vendor>-<version>" of https://github.com/sorenmik/planetary_imager_sdks. The manifest
(src/planetary_imager/sdk/manifest.json) then names that release, every zip and its SHA-256.

Licences and permissions: a maker's SDK is packed without more only when the licence in its own download allows
redistribution, as a person has read and confirmed (VendorSpec.redistributable: ZWO's MIT licence). Every other
maker needs its written permission, kept as a permission file (the format is below and --permission-template
prints one). The permission file is private: it quotes the maker's email, which is never published (it is kept in
docs/permissions/, ignored by git). The script checks the file's fields, that it covers this maker and this SDK
version, and that it quotes the maker's own words; every zip then gets a short notice made from it (the maker,
the date and the versions covered, no email text: LICENSE-<VENDOR>-PERMISSION.txt), next to the maker's licence
if its download has one. Never publish a maker's files without one of the two.

A permission file (Markdown; the fields before the first heading, one per line):

    # Example Optics camera SDK: permission to redistribute

    Maker: Example Optics
    Vendors: example                  the keys of this script it covers, comma-separated
    Versions: all                     or the SDK versions it covers: 2.1, 2.2
    Date: 2027-01-05                  the date of the maker's answer
    From: Example Optics support (support@example.com)   a role and a company address; the file is public, so no
                                      private person's name or address
    Asked: 2026-12-21, by email       optional
    Notice: none                      optional: the notice the maker wants shown, or "none"

    ## Permission

    > Their exact words, quoted (at least one line starting with ">").

    ## Request

    What was asked (optional).

Makers in SPECS: ZWO (MIT, published), and with their written permission (December 2026, published) Player One
(its licence does not name redistribution, Player One confirmed it), ToupTek (toupcam) and MallinCam (mallincam;
ToupTek's permission does not cover the brands' copies of its SDK, so each brand gives its own). Not here: QHYCCD
(the only licence in its SDK is fxload's GPL, not the SDK's), SVBONY (no stated terms), OGMA (agreed, but
publishes no SDK download) and the other ToupTek-made brands; the state of each is kept privately
(docs/SDK-redist-licences.md, ignored by git). Their cameras work with the library from the maker's own software (see the app's Camera
setup). When a maker agrees, add its spec here (redistributable=False; a ToupTek-made brand: _touptek_spec) and
pack it with --permission. Before marking a maker redistributable, read the licence in its own download: a
licence file that merely exists is not enough, it has to allow redistribution.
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
    #: regex on the unpacked files' paths; group 1 is the SDK version (see also version_in)
    version: str
    #: platform -> [(glob of a file in the unpacked download, its name in the zip)]
    files: dict[str, list[tuple[str, str]]]
    #: globs of the maker's licence file(s) in the download; at least one must be found
    licence: list[str]
    licence_name: str  # what the licence is, for the manifest and the notes, e.g. "MIT"
    #: platform -> [(glob, name)] of other files: udev rules ...
    extra: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    homepage: str = ""
    #: the licence in the maker's own download allows redistribution, as read and confirmed by a person (an MIT
    #: licence, say); False: the maker's written permission is needed (a permission file)
    redistributable: bool = False
    #: why it must not be published yet (a licence that is unclear about redistribution, a question to the
    #: maker), shown when packing is refused for want of a permission file
    hold: str = ""
    #: (glob of a file in the download, regex on its text; group 1 is the version): for SDKs whose file names
    #: carry only a date (ToupTek's "toupcamsdk.20260908.zip" is version 60.32549.20260908, in its header)
    version_in: tuple[str, str] = ()


def _touptek_spec(key: str, name: str, url: str, homepage: str) -> VendorSpec:
    """ToupTek's SDK, or a brand's copy of it (the same layout, the brand's library name): no licence file in the
    download, so it is packed only with a permission file (ToupTek's for toupcam, each brand's for its copy)."""
    return VendorSpec(
        key, name, (url,), rf"{key}sdk\.(\d+)",
        {"windows-x64": [(f"*/win/x64/{key}.dll", f"{key}.dll")],
         "linux-x64": [(f"*/linux/x64/lib{key}.so", f"lib{key}.so")],
         "linux-arm64": [(f"*/linux/arm64/glibc/lib{key}.so", f"lib{key}.so")],
         "linux-armv7": [(f"*/linux/armhf/lib{key}.so", f"lib{key}.so")]},
        [], "written permission",
        {p: [(f"*/linux/udev/99-{key}.rules", f"99-{key}.rules")] for p in LINUX},
        homepage, version_in=(f"*/inc/{key}.h", r"Version:\s*([\d.]+)"))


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
        "https://www.zwoastro.com/software/", redistributable=True),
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
             "not say redistribution in so many words: Player One confirmed it in writing on 2026-12-22 (a "
             "permission file, kept privately)"),
    _touptek_spec("toupcam", "ToupTek", "https://www.touptek-astro.com/dl_software/toupcamsdk.20260908.zip",
                  "https://www.touptek-astro.com/"),
    _touptek_spec("mallincam", "MallinCam",
                  "https://www.mallincam.net/uploads/2/6/9/1/26913006/mallincamsdk.20260627.zip",
                  "https://www.mallincam.net/"),
]}


#: the names of makers asked for permission that have no spec yet (for --permission-template)
MAKER_NAMES = {"qhy": "QHYCCD", "svbony": "SVBONY", "toupcam": "ToupTek", "altaircam": "Altair Astro",
               "omegonprocam": "Omegon", "mallincam": "MallinCam", "ogmacam": "OGMA", "bressercam": "Bresser",
               "tscam": "Teleskop-Service", "svbonycam": "SVBONY"}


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


# --------------------------------------------------------------------------- permission files
PERMISSION_FIELDS = ("Maker", "Vendors", "Versions", "Date", "From")


@dataclass
class Permission:
    """A maker's written permission to redistribute its SDK (the file format is in this script's docstring)."""
    path: Path
    text: str
    fields: dict[str, str]
    quote: str  # the maker's words, from the Permission section

    @property
    def vendors(self) -> list[str]:
        return [v.strip().lower() for v in self.fields["Vendors"].split(",") if v.strip()]

    @property
    def versions(self) -> list[str]:
        return [v.strip() for v in self.fields["Versions"].split(",") if v.strip()]

    def covers(self, version: str) -> bool:
        return [v.lower() for v in self.versions] in (["all"], ["any"]) or version in self.versions

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.path.read_bytes()).hexdigest()


def read_permission(path: Path, vendor: str) -> Permission:
    """Read and check a permission file for `vendor` (SystemExit with what is wrong)."""
    if not path.is_file():
        raise SystemExit(f"no permission file {path}")
    text = path.read_text(encoding="utf-8")
    head, _, rest = text.partition("\n## ")
    fields = {}
    for line in head.splitlines():
        m = re.match(r"^([A-Z][A-Za-z ]*?):\s*(.*?)\s*$", line)
        if m:
            fields[m.group(1)] = m.group(2)
    problems = [f"the field {f!r} is missing or empty" for f in PERMISSION_FIELDS if not fields.get(f)]
    if fields.get("Date") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fields["Date"]):
        problems.append(f"Date is {fields['Date']!r}: write it as YYYY-MM-DD")
    section = re.search(r"^## Permission\s*$(.*?)(?=^## |\Z)", "\n## " + rest, re.M | re.S) if rest else None
    quote = "\n".join(line.lstrip("> ").rstrip() for line in (section.group(1) if section else "").splitlines()
                      if line.startswith(">")).strip()
    if not quote:
        problems.append("the '## Permission' section must quote the maker's words (lines starting with '>')")
    perm = Permission(path, text, fields, quote)
    if fields.get("Vendors") and vendor not in perm.vendors:
        problems.append(f"Vendors ({fields['Vendors']}) does not include {vendor!r}")
    if problems:
        raise SystemExit(f"{path}: not a usable permission file:\n  " + "\n  ".join(problems)
                         + "\n(--permission-template prints the format)")
    emails = sorted(set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text)))
    if emails:
        print(f"Note: {path.name} will be public and names {', '.join(emails)}: keep only company addresses, "
              "no private person's.")
    return perm


def permission_notice(spec: VendorSpec, permission: Permission) -> str:
    """The notice that goes into the zips in place of the (private) permission file: who agreed, when, and to
    which versions; any notice the maker asked for. No email text, no sender."""
    f = permission.fields
    text = (f"{spec.name} camera SDK: included with the maker's written permission\n\n"
            f"The {spec.name} libraries in this package are included, unchanged, with Planetary Imager and in its\n"
            f"SDK releases (https://github.com/{REPO}) with the written permission of\n"
            f"{f['Maker']}, given on {f['Date']} (SDK versions: {f['Versions']}).\n")
    if f.get("Notice") and f["Notice"].strip().lower() != "none":
        text += f"\nAsked by the maker: {f['Notice']}\n"
    return text


def permission_template(spec: VendorSpec) -> str:
    return f"""# {spec.name} camera SDK: permission to redistribute

Maker: {spec.name}
Vendors: {spec.key}
Versions: all
Date: YYYY-MM-DD
From: {spec.name} support (support@...)
Asked: YYYY-MM-DD, by email
Notice: none

## Permission

> Paste the sentences from the maker's answer that give the permission, word for word.

## Request

What was asked: to include the {spec.name} camera library, unchanged, with Planetary Imager (free, open
source) and in the release files of https://github.com/{REPO}, on Windows x64 and Linux x64, arm64 and armv7.
"""


# --------------------------------------------------------------------------- packing
def pack(spec: VendorSpec, root: Path, permission: Permission | None) -> tuple[str, Path, dict]:
    """(version, folder of the zips, manifest entry)."""
    names = [p.relative_to(root).as_posix() for p in root.rglob("*")]
    version = None
    if spec.version_in:
        glob, rx = spec.version_in
        m = re.search(rx, one(root, glob, f"{spec.key} version").read_text(encoding="utf-8", errors="replace"))
        version = m.group(1).rstrip(".") if m else None
    version = version or next((m.group(1).rstrip(".") for n in names if (m := re.search(spec.version, n))), None)
    if not version:
        raise SystemExit(f"{spec.key}: no version found ({spec.version!r})")
    found = [p for g in spec.licence for p in find(root, g)]
    lic = [(p, f"LICENSE-{spec.key.upper()}" + ("" if i == 0 else f"-{i}") + (p.suffix or ".txt"))
           for i, p in enumerate(found)]
    if permission is not None:
        if not permission.covers(version):
            raise SystemExit(f"{permission.path} covers {spec.name} SDK versions {', '.join(permission.versions)}, "
                             f"not {version}: ask {spec.name} again, or pin the version that is covered")
        lic_source = (f"written permission from {permission.fields['Maker']}, {permission.fields['Date']} "
                      "(kept privately by the maintainer)")
    elif spec.redistributable and found:
        lic_source = "in the maker's download: " + ", ".join(p.relative_to(root).as_posix() for p, _ in lic)
    elif spec.redistributable:
        raise SystemExit(f"{spec.key}: the download has no licence file ({spec.licence}) any more. Do not publish "
                         "it: read what the maker's new download says first.")
    else:
        raise SystemExit(f"{spec.key}: needs the maker's written permission (--permission)")
    out = OUT / f"{spec.key}-{version}"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    if permission is not None:
        # a notice, not the permission file: that quotes the maker's email, which stays private. The name starts
        # with LICENSE: the build's notices and the About window collect LICENSE* files
        notice = out / f"LICENSE-{spec.key.upper()}-PERMISSION.txt"
        notice.write_text(permission_notice(spec, permission), encoding="utf-8", newline="\n")
        lic.append((notice, notice.name))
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
    entry = {"version": version, "tag": f"{spec.key}-{version}",
             "licence": spec.licence_name if permission is None else
             f"written permission from {permission.fields['Maker']} ({permission.fields['Date']})",
             "licence_source": lic_source, "source": spec.urls[0], "platforms": platforms}
    if permission is not None:
        # no sender and no text: the permission file stays private (its hash shows which one it was)
        entry["permission"] = {"maker": permission.fields["Maker"], "date": permission.fields["Date"],
                               "versions": permission.fields["Versions"], "sha256": permission.sha256}
    return version, out, entry


def write_manifest(key: str, entry: dict) -> None:
    m = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    m.setdefault("repo", REPO)
    m.setdefault("sdks", {})[key] = entry
    m["sdks"] = dict(sorted(m["sdks"].items()))
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")


def _gh() -> str:
    gh = shutil.which("gh") or next((str(p) for p in (Path(r"C:\Program Files\GitHub CLI\gh.exe"),) if p.is_file()),
                                    None)
    if gh is None:
        raise SystemExit("gh (the GitHub CLI) is not installed")
    return gh


def upload(spec: VendorSpec, entry: dict, folder: Path, permission: Permission | None = None) -> None:
    """Create the release (or, if it is there, replace its zips and notes). The notes and the zips never carry
    a maker's email: a permission is named by the maker and its date only."""
    tag = entry["tag"]
    try:
        gh = _gh()
    except SystemExit:
        raise SystemExit(f"gh (the GitHub CLI) is not installed: create the release {tag} on "
                         f"https://github.com/{REPO}/releases by hand and attach the files in {folder}")
    notes = (f"{spec.name} camera SDK {entry['version']}: the libraries Planetary Imager uses, unchanged, as "
             f"published by {spec.name} ({spec.homepage or spec.urls[0]}).")
    if permission is not None:
        notes += (f"\n\nIncluded with {permission.fields['Maker']}'s written permission "
                  f"({permission.fields['Date']}).")
    else:
        notes += f"\n\nLicence: {entry['licence']}; the licence text is in every zip."
    files = [str(folder / p["asset"]) for p in entry["platforms"].values()]
    exists = subprocess.run([gh, "release", "view", tag, "-R", REPO], capture_output=True).returncode == 0
    if exists:
        subprocess.run([gh, "release", "upload", tag, "-R", REPO, "--clobber", *files], check=True)
        subprocess.run([gh, "release", "edit", tag, "-R", REPO, "--notes", notes], check=True, capture_output=True)
    else:
        subprocess.run([gh, "release", "create", tag, "-R", REPO, "--title", f"{spec.name} SDK {entry['version']}",
                        "--notes", notes, *files], check=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("vendor", nargs="?")
    ap.add_argument("sources", nargs="*", help="the maker's SDK download(s) (files); default: download them")
    ap.add_argument("--permission", type=Path, metavar="FILE",
                    help="the maker's written permission (a permission file, see above)")
    ap.add_argument("--permission-template", metavar="VENDOR", help="print an empty permission file for VENDOR")
    ap.add_argument("--check-permission", type=Path, metavar="FILE",
                    help="check a permission file for the vendor given, without packing")
    ap.add_argument("--upload", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    if args.permission_template:
        key = args.permission_template
        spec = SPECS.get(key) or VendorSpec(key, MAKER_NAMES.get(key, key), ("",), "", {}, [], "")
        sys.stdout.write(permission_template(spec))
        return 0
    if args.list or not args.vendor:
        for s in SPECS.values():
            basis = "licence allows it" if s.redistributable else "needs permission"
            print(f"{s.key:14s} {s.name:22s} {basis:18s} {s.urls[0]}")
        return 0
    if args.check_permission:
        perm = read_permission(args.check_permission, args.vendor)
        print(f"{args.check_permission}: {perm.fields['Maker']}, {perm.fields['Date']}, from {perm.fields['From']}; "
              f"covers {', '.join(perm.vendors)}, versions {perm.fields['Versions']}")
        return 0
    spec = SPECS.get(args.vendor)
    if spec is None:
        raise SystemExit(f"unknown maker {args.vendor!r}; --list shows them")
    permission = read_permission(args.permission, spec.key) if args.permission else None
    if permission is None and not spec.redistributable:
        why = f"\nOn hold: {spec.hold}." if spec.hold else ""
        raise SystemExit(f"{spec.name}'s licence does not plainly allow redistribution, so its SDK needs "
                         f"{spec.name}'s written permission: save it as a permission file (--permission-template "
                         f"{spec.key} prints one) and give it with --permission.{why}")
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
        version, folder, entry = pack(spec, root, permission)
    write_manifest(spec.key, entry)
    print(f"{spec.name} SDK {version}: zips in {folder}, manifest updated ({MANIFEST.relative_to(ROOT)})")
    if args.upload:
        upload(spec, entry, folder, permission)
        print(f"Published as the release {entry['tag']} of {REPO}")
    else:
        print("Not published yet: run again with --upload (or attach the zips to a release by hand).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
