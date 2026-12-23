"""Fetch the licence texts that the libraries' own packages leave out, into packaging/licences/.

    python scripts/update_licences.py

Most Python packages bring their licence, and scripts/third_party_notices.py takes it from there. These do not:

  qt.txt        Qt and Qt for Python: LGPL v3 with the GPL v3 it refers to (their wheels hold only the commercial one),
                and the notices of the third-party code inside Qt (its qt_attribution.json files)
  python.txt    the libraries in Python's own downloads (OpenSSL, libffi, expat, zlib ...), xz and Zstandard
  icu.txt       ICU, which the Linux wheels of Qt bring along
  pyserial.txt  pySerial

The files are in git. Run this again when Qt or Python goes to a new version (the build warns about it): it takes
the texts for the versions installed in .venv, from the projects' own repositories.
"""
from __future__ import annotations

import concurrent.futures
import json
import platform
import posixpath
import sys
import urllib.request
from importlib import metadata
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "packaging" / "licences"
RAW = "https://raw.githubusercontent.com"
#: the Qt repositories whose libraries or plugins go into the build
QT_REPOS = ("qtbase", "qtsvg", "qtimageformats")
#: attributions that no program built with Qt contains (Qt's build system, other systems, its tests)
QT_LEAVE_OUT = {"android-native-style", "android-gradle-wrapper", "cocoa-platform-plugin", "dejayvu", "sqlite",
                "cmake-runcmake-test-modules", "qeventdispatcher_cf"}
RULE = "-" * 78


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310 - fixed https addresses
        return r.read()


def text(url: str) -> str:
    return get(url).decode("utf-8", errors="replace").replace("\r\n", "\n").strip("\n")


def as_list(v) -> list:
    return v if isinstance(v, list) else [v] if v else []


def qt_attributions(repo: str, tag: str) -> list[tuple[dict, list[str]]]:
    """(attribution, addresses of its licence texts) of the third-party code in one of Qt's repositories."""
    tree = json.loads(get(f"https://api.github.com/repos/qt/{repo}/git/trees/{tag}?recursive=1"))
    if tree.get("truncated"):
        raise SystemExit(f"{repo}: the list of files is cut short")
    paths = {e["path"] for e in tree["tree"]}
    base = f"{RAW}/qt/{repo}/{tag}/"
    files = sorted(p for p in paths if p.endswith("/qt_attribution.json") and not p.startswith(("tests/", "cmake/")))
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        texts = list(pool.map(lambda p: get(base + p), files))
    out = []
    for path, raw in zip(files, texts, strict=True):
        for a in as_list(json.loads(raw, strict=False)):
            if a["Id"] in QT_LEAVE_OUT or "libs" not in a.get("QtParts", ["libs"]):
                continue
            own = [posixpath.normpath(posixpath.join(posixpath.dirname(path), f))
                   for f in as_list(a.get("LicenseFile")) + as_list(a.get("LicenseFiles"))]
            if not own:  # no file of its own: the licence's general text
                own = [f"LICENSES/{n}.txt" for n in a["LicenseId"].replace("(", " ").replace(")", " ").split()
                       if n not in ("AND", "OR", "WITH")]
            missing = [f for f in own if f not in paths]
            if missing:
                raise SystemExit(f"{repo} {tag}: {a['Id']}: no such licence file: {', '.join(missing)}")
            out.append((a, [base + f for f in own]))
    return out


def qt(version: str) -> str:
    tag = f"v{version}"
    found = [a for repo in QT_REPOS for a in qt_attributions(repo, tag)]
    urls = sorted({u for _, us in found for u in us})
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        texts = dict(zip(urls, pool.map(text, urls), strict=True))
    groups: dict[tuple[str, ...], list[dict]] = {}  # the same licence text: printed once, under all its names
    for a, us in found:
        groups.setdefault(tuple(dict.fromkeys(texts[u] for u in us)), []).append(a)
    lic = f"{RAW}/qt/qtbase/{tag}/LICENSES"
    parts = [f"Qt {version}", "",
             "Planetary Imager uses Qt and Qt for Python (PySide6, Shiboken) under the GNU Lesser General Public "
             "License,\nversion 3. They are unchanged, as published by The Qt Company:\n",
             f"  Qt's source code:             https://download.qt.io/archive/qt/{version.rsplit('.', 1)[0]}/{version}/",
             f"  Qt for Python's source code:  https://download.qt.io/official_releases/QtForPython/pyside6/"
             f"PySide6-{version}-src/\n",
             "Copyright (C) The Qt Company Ltd. and other contributors.\n",
             "You may replace them with your own build of the same version: they are separate files in the program's\n"
             "folder (_internal/PySide6 and _internal/shiboken6). Planetary Imager's own source code, with the script\n"
             "that builds the program, is at https://github.com/sorenmik/planetary_imager.\n",
             RULE, "", text(f"{lic}/LGPL-3.0-only.txt"), "", RULE, "", text(f"{lic}/GPL-3.0-only.txt"), "", RULE, "",
             "Third-party code inside Qt", ""]
    for body, attributions in groups.items():
        parts.append(RULE)
        for a in attributions:
            c = "\n    ".join(x.strip() for x in "\n".join(as_list(a.get("Copyright"))).splitlines() if x.strip())
            parts.append(f"{a['Name']} ({a['License']})" + (f"\n    {c}" if c else ""))
        parts += ["", "\n\n".join(body), ""]
    return "\n".join(parts)


def python(version: str) -> str:
    return "\n".join([
        f"Python {version}: the software it includes (from its documentation, Doc/license.rst)", "",
        text(f"{RAW}/python/cpython/v{version}/Doc/license.rst"), "", RULE, "XZ Utils (liblzma, in _lzma)", "",
        text(f"{RAW}/tukaani-project/xz/v5.8.1/COPYING"), "", RULE, "Zstandard (in _zstd)", "",
        text(f"{RAW}/facebook/zstd/v1.5.7/LICENSE"), ""])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    jobs = {"qt.txt": lambda: qt(metadata.version("PySide6")),
            "python.txt": lambda: python(platform.python_version()),
            "icu.txt": lambda: text(f"{RAW}/unicode-org/icu/release-73-2/icu4c/LICENSE") + "\n",
            "pyserial.txt": lambda: text(f"{RAW}/pyserial/pyserial/v3.5/LICENSE.txt") + "\n"}
    for name, make in jobs.items():
        body = make()
        (OUT / name).write_text(body, encoding="utf-8", newline="\n")
        print(f"{name}: {len(body) / 1000:.0f} kB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
