"""Write THIRD-PARTY-NOTICES.txt for a build: the licence of everything the build contains that is not our own.

    python scripts/third_party_notices.py BUILD_DIR DIST_DIR PLATFORM OUT

BUILD_DIR is PyInstaller's work folder (build/planetary-imager): its .toc files name every file and Python module it
put in, and where each came from. Every one is traced to the Python package, to Python itself, to Microsoft's C++
runtime or (Linux) to the system's package it belongs to, and that one's licence texts are added. DIST_DIR is the
finished program: what the build script has removed from it needs no licence.

The build stops when something in it has no licence text here, comes from an unknown place, or is a part of Qt that
is only free under the GPL. Texts the packages leave out are in packaging/licences/ (update_licences.py).
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections import defaultdict
from importlib import metadata
from pathlib import Path, PurePath

ROOT = Path(__file__).resolve().parents[1]
TEXTS = ROOT / "packaging" / "licences"
RULE = "=" * 78
LICENCE_FILE = re.compile(r"licen[cs]e|copying|copyright|notice", re.I)
MICROSOFT = re.compile(r"(vcruntime|msvcp|vcomp|concrt|ucrtbase|api-ms-win)[^/]*\.dll$", re.I)
#: parts of Qt that must not go in as it is: only free under the GPL (https://doc.qt.io/qt-6/qtmodules.html) ...
QT_GPL_ONLY = re.compile(r"(lib)?Qt6?(Charts|DataVisualization|Graphs|VirtualKeyboard|Quick3D|QuickTimeline|Lottie|"
                         r"NetworkAuth|HttpServer|Grpc|Protobuf|CoAp|Mqtt|ShaderTools)", re.I)
#: ... or with third-party code (Chromium, PDFium, FFmpeg, Qt Quick's) whose licences qt.txt does not hold
QT_NOT_COVERED = re.compile(r"(lib)?Qt6?(WebEngine|WebView|Pdf|Multimedia|SpatialAudio|Quick|Qml|3D)", re.I)
QT = "Qt and Qt for Python (PySide6)"
#: package -> (name, licence, its texts in packaging/licences, or None: the package's own files)
PACKAGES = {
    "pyside6": (QT, "LGPL v3", "qt.txt"),  # (with all its parts: package_files)
    "numpy": ("NumPy", "BSD", None), "opencv-python-headless": ("OpenCV", "Apache 2.0", None),
    "pyqtgraph": ("pyqtgraph", "MIT", None), "pyserial": ("pySerial", "BSD", "pyserial.txt"),
    "pywin32": ("pywin32", "PSF License", None),
    "pyinstaller": ("PyInstaller (the program's starter)", "GPL v2 with an exception for the programs it makes", None),
    "pyinstaller-hooks-contrib": ("PyInstaller's start-up code for the libraries", "Apache 2.0", None),
    "colorama": ("colorama", "BSD", None),
}


def toc_entries(path: Path) -> list[tuple[str, str]]:
    """(name in the build, source file) of everything a PyInstaller .toc file lists."""
    out = []

    def walk(x) -> None:
        if isinstance(x, tuple) and len(x) == 3 and all(isinstance(i, str) for i in x):
            if x[2] not in ("SYMLINK", "OPTION"):  # (a link to another entry)
                out.append((x[0].replace("\\", "/"), x[1]))
        elif isinstance(x, list | tuple):
            for i in x:
                walk(i)

    walk(ast.literal_eval(path.read_text(encoding="utf-8")))
    return out


def package_files() -> dict[Path, str]:
    """Every installed file -> the (normalised) name of the package it belongs to."""
    out = {}
    for d in metadata.distributions():
        name = re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower()
        if name.startswith("pyside6") or name == "shiboken6":
            name = "pyside6"  # one Qt, in several packages
        for f in d.files or ():
            out[Path(d.locate_file(f)).resolve()] = name
    return out


def linux_package(path: Path) -> tuple[str, str] | None:
    """(package, its copyright file's text) of a library taken from the Linux system."""
    real = path.resolve()
    tries = dict.fromkeys(str(p) for q in (path, real) for p in (q, Path("/usr") / str(q).lstrip("/"),
                                                               Path(re.sub("^/usr/", "/", str(q)))))
    for t in tries:
        try:
            r = subprocess.run(["dpkg", "-S", t], capture_output=True, text=True, timeout=60)
        except OSError:
            return None  # not a Debian or Ubuntu system
        if r.returncode == 0:
            name = r.stdout.split(":")[0].split(",")[0].strip()
            f = Path("/usr/share/doc") / name / "copyright"
            if f.is_file():
                return name, f.read_text(encoding="utf-8", errors="replace").strip()
    return None


def package_texts(name: str, in_build: set[Path]) -> list[str]:
    """The licence texts a package brings: in its metadata folder, and beside its files that are in the build."""
    d = metadata.distribution(name)
    out: dict[str, None] = {}
    for f in d.files or ():
        p = Path(d.locate_file(f)).resolve()
        if not LICENCE_FILE.search(f.name) or f.suffix in (".py", ".pyc", ".pyi") or not p.is_file():
            continue
        if ".dist-info" in str(f) and "adodbapi" not in str(f) or p in in_build:  # (adodbapi: not in the program)
            out[p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip()] = None
    return list(out)


def python_text() -> str:
    for p in (Path(sys.base_prefix) / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE",
              Path(sys.base_prefix) / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "LICENSE.txt"):
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace").strip()
    raise SystemExit(f"no licence text of Python in {sys.base_prefix}")


def of_python(p: PurePath, base_prefix: PurePath) -> bool:
    """Is it a file of Python itself? (Linux's own Python lies in /usr, together with everything else.)"""
    if not p.is_relative_to(base_prefix):
        return False
    return base_prefix.as_posix() not in ("/usr", "/usr/local") or any(
        part.startswith(("python", "libpython")) for part in p.relative_to(base_prefix).parts)


def sort_out(entries, dist: Path, packages: dict[Path, str], base_prefix: Path, own: list[Path]):
    """What the build contains: ({package: files}, Python?, Microsoft?, {system library}, [from an unknown place])."""
    used, system, unknown = defaultdict(set), set(), []
    has_python = has_microsoft = False
    for dest, src in entries:
        if not src or src == "-":  # a folder without code, an option
            continue
        p = Path(src).resolve()
        if "." in dest.rsplit("/", 1)[-1] and "/" in dest and not any(
                f.exists() for f in (dist / "_internal" / dest, dist / dest)) and p.suffix not in (".py", ".pyc"):
            continue  # removed again by the build script
        if MICROSOFT.search(p.name):
            has_microsoft = True
        elif p in packages:
            used[packages[p]].add(p)
        elif of_python(p, base_prefix):
            has_python = True
        elif any(p.is_relative_to(o) for o in own) and "site-packages" not in p.parts:
            pass  # our own files, and the camera SDKs (sdk_parts)
        elif p.parts[:2] in (("/", "usr"), ("/", "lib"), ("/", "lib64")):
            system.add(p)
        else:
            unknown.append(f"{dest} ({src})")
    return used, has_python, has_microsoft, system, unknown


def sdk_parts(plat: str) -> list[tuple[str, str]]:
    """(title, licence texts) of every camera SDK in the build."""
    sdk = ROOT / "src" / "planetary_imager" / "sdk"
    manifest = json.loads((sdk / "manifest.json").read_text(encoding="utf-8"))
    out = []
    for vendor, e in sorted(manifest.get("sdks", {}).items()):
        folder = sdk / vendor / plat
        if not folder.is_dir():
            continue
        # a platform may pin its own version, licence and source (see sdk_store.for_platform)
        e = {**e, **{k: v for k, v in e.get("platforms", {}).get(plat, {}).items()
                     if k in ("version", "tag", "licence", "licence_source", "source")}}
        texts = [p.read_text(encoding="utf-8", errors="replace").strip() for p in sorted(folder.glob("LICENSE*"))]
        out.append((f"{vendor} SDK {e['version']} - {e['licence']} ({e['source']})", "\n\n".join(texts)))
    return out


def notices(build: Path, dist: Path, plat: str) -> tuple[str, list[str]]:
    """(the text of THIRD-PARTY-NOTICES.txt, what is wrong)."""
    entries = [e for f in ("COLLECT-00.toc", "PYZ-00.toc", "PKG-00.toc") if (build / f).exists()
               for e in toc_entries(build / f)]
    used, has_python, has_microsoft, system, unknown = sort_out(
        entries, dist, package_files(), Path(sys.base_prefix).resolve(), [ROOT])
    wrong = [f"from an unknown place: {u}" for u in unknown]
    parts: dict[str, str] = {}
    for title, body in sdk_parts(plat):
        parts[title] = body
        if not body:
            wrong.append(f"no licence text: {title}")
    libraries: dict[str, str] = {}
    for name in sorted(used):
        shown, licence, file = PACKAGES.get(name, (name, metadata.metadata(name).get("License-Expression") or "", None))
        texts = [(TEXTS / file).read_text(encoding="utf-8").strip()] if file else package_texts(name, used[name])
        title = f"{shown} {metadata.version(name)}" + (f" - {licence}" if licence else "")
        if not texts:
            wrong.append(f"no licence text: {title}")
        libraries[title] = f"\n\n{'-' * 78}\n\n".join(texts)
        if shown == QT:
            for p in sorted(used[name]):
                if QT_GPL_ONLY.match(p.name):
                    wrong.append(f"only free under the GPL: {p.name}")
                elif QT_NOT_COVERED.match(p.name):
                    wrong.append(f"its third-party licences are not in packaging/licences/qt.txt: {p.name}")
            version = metadata.version(name)
            if not texts[0].startswith(f"Qt {version}\n"):
                print(f"warning: packaging/licences/qt.txt is not for Qt {version}: run scripts/update_licences.py")
            if any(p.name.startswith("libicu") for p in used[name]):
                libraries["ICU - Unicode License"] = (TEXTS / "icu.txt").read_text(encoding="utf-8").strip()
    if has_python:
        libraries[f"Python {sys.version.split()[0]} - PSF License"] = (
            python_text() + f"\n\n{'-' * 78}\n\n" + (TEXTS / "python.txt").read_text(encoding="utf-8").strip())
    if has_microsoft:
        libraries["Microsoft Visual C++ runtime"] = (TEXTS / "microsoft.txt").read_text(encoding="utf-8").strip()
    for p in sorted(system):
        found = linux_package(p)
        if found is None:
            wrong.append(f"no licence text: the system's library {p}")
        else:
            libraries[f"{found[0]} (from the Linux system)"] = found[1]
    parts |= dict(sorted(libraries.items(), key=lambda kv: kv[0].lower()))
    head = ("Planetary Imager is free software under the MIT licence (LICENSE.txt). It includes the camera makers' SDK\n"
            "libraries and the software listed here, unchanged, each under its own licence:\n\n"
            + "\n".join(f"  {t}" for t in parts) + "\n")
    return head + "".join(f"\n{RULE}\n{t}\n{RULE}\n\n{b}\n" for t, b in parts.items()), wrong


def main() -> int:
    if len(sys.argv) != 5:
        print(__doc__)
        return 2
    body, wrong = notices(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
    for w in wrong:
        print(f"third-party notices: {w}", file=sys.stderr)
    if wrong:
        return 1
    Path(sys.argv[4]).write_text(body, encoding="utf-8")
    print(f"Third-party notices: {body.count(RULE) // 2} parts, {len(body) / 1000:.0f} kB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
