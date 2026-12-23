"""The About window credits every camera maker whose SDK the app includes, with the SDK's version (ToupTek asks for
that; every included maker is credited the same way), and shows the licence and permission texts."""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

from planetary_imager import credits
from planetary_imager.hardware import sdk_store

ROOT = Path(__file__).resolve().parent.parent


def _manifest(*vendors, platform="windows-x64"):
    sdks = {}
    for vendor, version, licence in vendors:
        sdks[vendor] = {"version": version, "tag": f"{vendor}-{version}", "licence": licence,
                        "platforms": {platform: {"asset": f"{vendor}-{version}-{platform}.zip", "sha256": "ab" * 32,
                                                 "size": 1}}}
    return {"repo": "x/y", "sdks": sdks}


@pytest.fixture
def sdk_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(sdk_store, "SDK_DIR", tmp_path)
    return tmp_path


def test_every_included_sdk_is_credited_with_its_version(sdk_dir):
    m = _manifest(("zwo", "1.42", "MIT"), ("toupcam", "60.32549.20260908", "written permission from ToupTek"),
                  ("mallincam", "60.31839.20260627", "written permission from MallinCam"))
    m["sdks"]["qhy"] = {**_manifest(("qhy", "25.09.29", ""), platform="linux-x64")["sdks"]["qhy"]}
    got = credits.included_sdks(manifest=m, platform="windows-x64")
    assert [c.vendor for c in got] == ["mallincam", "toupcam", "zwo"]  # by maker's name; QHY: Linux only here
    lines = {c.vendor: credits.sdk_line(c) for c in got}
    assert lines["toupcam"].startswith("ToupTek: ToupTek camera SDK (toupcam) 60.32549.20260908")
    assert "Hangzhou ToupTek Photonics" in lines["toupcam"]
    # a brand's copy of ToupTek's SDK credits the brand and ToupTek
    assert lines["mallincam"].startswith("MallinCam: MallinCam camera library (mallincam) 60.31839.20260627")
    assert "made by Hangzhou ToupTek Photonics" in lines["mallincam"]
    assert lines["zwo"] == "ZWO: ASICamera2 camera SDK 1.42, (c) ZWO Company. MIT"
    assert not any(c.present for c in got)  # nothing unpacked in this folder


def test_present_licence_files_and_a_chosen_copy(sdk_dir):
    m = _manifest(("zwo", "1.42", "MIT"))
    folder = sdk_dir / "zwo" / "windows-x64"
    folder.mkdir(parents=True)
    (folder / "ASICamera2.dll").write_bytes(b"x")
    (folder / "LICENSE-ZWO.txt").write_text("Copyright (c) 2015, ZWO Company", encoding="utf-8")
    sdk_store.stamp(folder).write_text("ab" * 32)

    class S:
        sdk_paths = {"zwo": "C:/elsewhere/ASICamera2.dll"}

    (c,) = credits.included_sdks(S(), manifest=m, platform="windows-x64")
    assert c.present and [f.name for f in c.licence_files] == ["LICENSE-ZWO.txt"]
    assert c.chosen == "C:/elsewhere/ASICamera2.dll"


def test_no_sdks_on_a_platform_without_them(monkeypatch):
    monkeypatch.setattr(credits, "platform_tag", lambda: None)  # macOS, say: no camera SDKs are included
    assert credits.included_sdks(manifest=_manifest(("zwo", "1.42", "MIT"))) == []


def _update_sdks():
    spec = importlib.util.spec_from_file_location("update_sdks", ROOT / "scripts" / "update_sdks.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["update_sdks"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_every_supported_maker_has_a_credit():
    """Every maker's SDK the app supports, the packing script knows or the manifest pins gets a proper credit line
    (not its key)."""
    from planetary_imager.hardware.cameras import registry

    us = _update_sdks()
    keys = (set(us.SPECS) | set(us.MAKER_NAMES) | set(json.loads(sdk_store.MANIFEST.read_text())["sdks"])
            | {b.sdk for b in registry.BACKENDS.values() if b.native and b.sdk})
    assert keys <= set(credits.MAKERS), keys - set(credits.MAKERS)


def test_supported_makers_not_included_get_a_licence_note(sdk_dir, monkeypatch):
    m = _manifest(("zwo", "1.42", "MIT"))
    monkeypatch.setattr(sdk_store, "load_manifest", lambda path=None: m)
    monkeypatch.setattr(credits, "platform_tag", lambda: "windows-x64")
    sup = {s.vendor: s for s in credits.supported_sdks()}
    assert sup["zwo"].included is not None and sup["qhy"].included is None
    assert {"qhy", "svbony", "toupcam", "altaircam", "tscam"} <= set(sup)
    titles = [t for t, _ in credits.licence_texts()]
    assert "QHYCCD QHYCCD camera SDK (qhyccd): not included" in titles
    assert not any(t.startswith("ZWO") and t.endswith("not included") for t in titles)
    text = dict(credits.licence_texts())["Altair Astro Altair camera library (altaircam): not included"]
    assert "Altair Astro's own licence terms" in text


def test_built_with_data_and_app_licence():
    names = [n for n, _, _ in credits.built_with()]
    assert {"Python", "Qt", "NumPy", "OpenCV"} <= set(names)
    assert any(t.startswith("Moon: NASA") for t in credits.data_credits())
    assert credits.app_licence().startswith("MIT License")


def test_libraries_licences_of_the_downloaded_program(tmp_path, monkeypatch):
    monkeypatch.setattr(credits, "app_dir", lambda: tmp_path)
    assert credits.library_licences() == []  # from source: separate packages, with their own licences
    rule = "=" * 78
    (tmp_path / "THIRD-PARTY-NOTICES.txt").write_text(
        f"It includes:\n\n  zwo SDK 1.42 - MIT\n  Qt 6 - LGPL v3\n\n{rule}\nzwo SDK 1.42 - MIT (zwo)\n{rule}\n\nMIT\n"
        f"\n{rule}\nQt 6 - LGPL v3\n{rule}\n\nThe LGPL\n{rule[:40]}\nmore\n", encoding="utf-8")
    assert credits.library_licences() == [("Qt 6 - LGPL v3", f"The LGPL\n{rule[:40]}\nmore")]
    assert credits.licence_texts()[-1][0] == "Qt 6 - LGPL v3"  # (the camera SDKs have their own entries)


# --------------------------------------------------------------------------- the window
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_about_window_credits_and_licences(app, sdk_dir, monkeypatch):
    from planetary_imager.gui.about_dialog import AboutDialog

    m = _manifest(("zwo", "1.42", "MIT"), ("toupcam", "60.32549.20260908", "written permission from ToupTek"))
    monkeypatch.setattr(sdk_store, "load_manifest", lambda path=None: m)
    monkeypatch.setattr(credits, "platform_tag", lambda: "windows-x64")
    folder = sdk_dir / "toupcam" / "windows-x64"
    folder.mkdir(parents=True)
    (folder / "LICENSE-TOUPCAM-PERMISSION.md").write_text("> You do not need to obtain any additional permission",
                                                         encoding="utf-8")
    d = AboutDialog(None, None)
    text = d.about.toPlainText()
    from planetary_imager import __version__

    assert f"Planetary Imager {__version__}" in text
    assert "Made by Søren Mikkelsen" in text and f"mailto:{credits.AUTHOR_EMAIL}" in d.about.toHtml()
    assert "ToupTek: ToupTek camera SDK (toupcam) 60.32549.20260908" in text
    assert "ZWO: ASICamera2 camera SDK 1.42" in text
    assert "Not downloaded yet" in text  # neither is unpacked here
    assert "Other cameras supported" in text and "QHYCCD: QHYCCD camera SDK (qhyccd)" in text
    lic = d.licences.toPlainText()
    assert lic.startswith("=" * 78 + "\nPlanetary Imager\n") and "MIT License" in lic
    assert "ToupTek ToupTek camera SDK (toupcam) 60.32549.20260908: written permission" in lic


def test_toolbar_opens_about(app, tmp_path, monkeypatch):
    from planetary_imager.config import Settings
    from planetary_imager.gui import about_dialog
    from planetary_imager.gui.main_window import MainWindow

    shown = []
    monkeypatch.setattr(about_dialog.AboutDialog, "exec", lambda self: shown.append(self) or 0)
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        assert w.about_btn.accessibleName() == "About Planetary Imager"
        w.about_btn.click()
        assert len(shown) == 1 and shown[0].windowTitle() == "About Planetary Imager"
    finally:
        w.close()
