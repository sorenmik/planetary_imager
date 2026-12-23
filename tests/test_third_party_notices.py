"""scripts/third_party_notices.py: the licence of everything in the downloaded program."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("third_party_notices", ROOT / "scripts" / "third_party_notices.py")
tpn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tpn)


def _build(tmp_path, files=(), modules=()):
    """PyInstaller's lists of a small build: (name in the build, source)."""
    build = tmp_path / "build"
    build.mkdir(exist_ok=True)
    (build / "COLLECT-00.toc").write_text(repr(([(d, str(s), "BINARY") for d, s in files],)), encoding="utf-8")
    (build / "PYZ-00.toc").write_text(repr((str(build / "PYZ-00.pyz"), [(d, str(s), "PYMODULE") for d, s in modules])),
                                      encoding="utf-8")
    dist = tmp_path / "dist"
    for d, _ in files:
        p = dist / "_internal" / d.replace("\\", "/")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    return build, dist


def _titles(text):
    return [ln.strip() for ln in text.split("its own licence:\n\n")[1].split("\n\n")[0].splitlines()]


def test_every_part_of_the_program_with_its_licence_text(tmp_path):
    import cv2
    import numpy
    import serial

    build, dist = _build(tmp_path, [("cv2\\cv2.pyd", next(Path(cv2.__file__).parent.glob("cv2*.*"))),
                                    ("planetary_imager\\x.svg", ROOT / "src/planetary_imager/gui/icons/x.svg")],
                         [("numpy", numpy.__file__), ("serial", serial.__file__), ("json", Path(sys.base_prefix) / "json"),
                          ("setuptools._x", "-")])
    text, wrong = tpn.notices(build, dist, "no-platform")
    assert not wrong
    titles = _titles(text)
    assert [t.split()[0] for t in titles] == ["NumPy", "OpenCV", "pySerial", "Python"]
    assert f"NumPy {numpy.__version__} - BSD" in titles
    for words in ("Apache License", "Chris Liechti", "NumPy Developers", "PYTHON SOFTWARE FOUNDATION LICENSE",
                  "The OpenSSL license", "libffi", "Zstandard"):
        assert words.lower() in text.lower(), words


def test_qt_comes_with_the_lgpl_its_source_and_its_own_third_parties(tmp_path):
    pytest.importorskip("PySide6")
    import PySide6
    import shiboken6

    build, dist = _build(tmp_path, [], [("PySide6", PySide6.__file__), ("shiboken6", shiboken6.__file__)])
    text, wrong = tpn.notices(build, dist, "no-platform")
    assert not wrong
    assert len(_titles(text)) == 1  # its two packages: one entry
    for words in ("GNU LESSER GENERAL PUBLIC LICENSE", "GNU GENERAL PUBLIC LICENSE", "download.qt.io/archive/qt/",
                  "FreeType", "HarfBuzz", "libpng", "PCRE2", "libtiff", "WebP"):
        assert words in text, words
    assert "commercial licence" not in text.lower()


def test_microsofts_runtime_is_named(tmp_path):
    dll = tmp_path / "VCRUNTIME140.dll"
    dll.write_bytes(b"x")
    text, wrong = tpn.notices(*_build(tmp_path, [("VCRUNTIME140.dll", dll)]), "no-platform")
    assert not wrong and _titles(text) == ["Microsoft Visual C++ runtime"]


def test_the_build_stops_on_what_has_no_licence(tmp_path, monkeypatch, capsys):
    stray = tmp_path / "somewhere" / "stray.dll"
    stray.parent.mkdir()
    stray.write_bytes(b"x")
    build, dist = _build(tmp_path, [("stray.dll", stray)])
    out = tmp_path / "out.txt"
    monkeypatch.setattr(sys, "argv", ["x", str(build), str(dist), "no-platform", str(out)])
    assert tpn.main() == 1 and not out.exists()
    assert "stray.dll" in capsys.readouterr().err
    # a package that brings no licence text
    monkeypatch.setattr(tpn, "package_files", lambda: {stray.resolve(): "pyserial"})
    monkeypatch.setattr(tpn, "PACKAGES", {})
    assert any("no licence text: pyserial" in w for w in tpn.notices(build, dist, "no-platform")[1])


def test_the_systems_libraries_are_not_pythons():
    usr, tools = PurePosixPath("/usr"), PurePosixPath("/opt/python/3.14/x64")
    for p in ("/usr/lib/python3.14/lib-dynload/_ssl.so", "/usr/lib/x86_64-linux-gnu/libpython3.14.so.1.0"):
        assert tpn.of_python(PurePosixPath(p), usr), p
    assert not tpn.of_python(PurePosixPath("/usr/lib/x86_64-linux-gnu/libxcb-cursor.so.0.0.0"), usr)
    assert tpn.of_python(tools / "lib/libsomething.so", tools)
    assert not tpn.of_python(PurePosixPath("/usr/lib/libxcb.so.1"), tools)


def test_what_the_build_script_removed_needs_no_licence(tmp_path):
    stray = tmp_path / "stray.dll"
    stray.write_bytes(b"x")
    build, dist = _build(tmp_path, [("cv2/stray.dll", stray)])
    assert tpn.notices(build, dist, "no-platform")[1]
    (dist / "_internal/cv2/stray.dll").unlink()
    assert not tpn.notices(build, dist, "no-platform")[1]


def test_parts_of_qt_under_other_licences_stop_the_build():
    for name in ("Qt6VirtualKeyboard.dll", "qtvirtualkeyboardplugin.dll", "libQt6Charts.so.6", "Qt6Quick3D.dll"):
        assert tpn.QT_GPL_ONLY.match(name), name
    for name in ("Qt6Pdf.dll", "Qt6WebEngineCore.dll", "libQt6Qml.so.6", "Qt6Multimedia.dll"):
        assert tpn.QT_NOT_COVERED.match(name), name
    for name in ("Qt6Core.dll", "Qt6Svg.dll", "QtWidgets.pyd", "qtuiotouchplugin.dll", "libQt6WaylandClient.so.6"):
        assert not tpn.QT_GPL_ONLY.match(name) and not tpn.QT_NOT_COVERED.match(name), name
