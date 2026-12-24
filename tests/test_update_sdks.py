"""scripts/update_sdks.py: a maker's SDK is packed only with a licence that allows redistribution or with the
maker's written permission (a permission file). The permission file stays private (it quotes the maker's
email): the zips, the release notes and the manifest only name the maker, the date and the versions."""
from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("update_sdks",
                                               Path(__file__).resolve().parent.parent / "scripts" / "update_sdks.py")
upd = importlib.util.module_from_spec(_spec)
sys.modules["update_sdks"] = upd  # its dataclasses look it up
_spec.loader.exec_module(upd)

@pytest.fixture(autouse=True)
def _no_real_output(tmp_path, monkeypatch):
    """No test writes into build/sdk_release or the real manifest: a zip packed there could be uploaded."""
    monkeypatch.setattr(upd, "OUT", tmp_path / "out")
    monkeypatch.setattr(upd, "MANIFEST", tmp_path / "manifest.json")


GOOD = """# Acme camera SDK: permission to redistribute

Maker: Acme Optics
Vendors: acme, acmebrand
Versions: 2.1, 2.2
Date: 2027-01-05
From: Acme support (support@acme.example)
Asked: 2026-12-21, by email
Notice: none

## Permission

> Yes, you may include our SDK with your program
> and in your GitHub releases.

## Request

To include the Acme library, unchanged.
"""


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "acme.md"
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


def _spec_acme(redistributable: bool = False) -> "upd.VendorSpec":
    return upd.VendorSpec("acme", "Acme Optics", ("https://acme.example/sdk.zip",), r"AcmeSDK_V([\d.]+)",
                          {"windows-x64": [("*/x64/acme.dll", "acme.dll")]}, ["*/licence.txt"], "Acme licence",
                          redistributable=redistributable)


def _download(tmp_path: Path, version: str = "2.2", licence: bool = False) -> Path:
    root = tmp_path / "dl"
    sdk = root / f"AcmeSDK_V{version}" / "x64"
    sdk.mkdir(parents=True)
    (sdk / "acme.dll").write_bytes(b"MZ fake library")
    if licence:
        (root / f"AcmeSDK_V{version}" / "licence.txt").write_text("MIT", encoding="utf-8")
    return root


def test_read_permission(tmp_path, capsys):
    perm = upd.read_permission(_write(tmp_path, GOOD), "acmebrand")
    assert perm.fields["Maker"] == "Acme Optics" and perm.vendors == ["acme", "acmebrand"]
    assert perm.quote == "Yes, you may include our SDK with your program\nand in your GitHub releases."
    assert perm.covers("2.2") and not perm.covers("2.3")
    assert "support@acme.example" not in capsys.readouterr().out  # the file is private: nothing to warn about


@pytest.mark.parametrize("change, why", [
    (("Maker: Acme Optics\n", ""), "'Maker'"),
    (("Date: 2027-01-05", "Date: 5 January 2027"), "YYYY-MM-DD"),
    (("Vendors: acme, acmebrand", "Vendors: other"), "does not include 'acme'"),
    (("> Yes, you may include our SDK with your program\n> and in your GitHub releases.\n", "They said yes.\n"),
     "quote the maker's words"),
])
def test_read_permission_refuses_an_incomplete_file(tmp_path, change, why):
    with pytest.raises(SystemExit, match=why):
        upd.read_permission(_write(tmp_path, GOOD.replace(*change)), "acme")


def test_the_template_must_be_filled_in(tmp_path):
    text = upd.permission_template(_spec_acme())
    with pytest.raises(SystemExit, match="YYYY-MM-DD"):
        upd.read_permission(_write(tmp_path, text), "acme")
    filled = text.replace("Date: YYYY-MM-DD", "Date: 2027-01-05").replace(
        "> Paste the sentences", "> We allow it. Paste the sentences")
    assert upd.read_permission(_write(tmp_path, filled), "acme").fields["Versions"] == "all"


def test_pack_needs_permission_unless_the_licence_allows_it(tmp_path, monkeypatch):
    monkeypatch.setattr(upd, "OUT", tmp_path / "out")
    with pytest.raises(SystemExit, match="written permission"):
        upd.pack(_spec_acme(), _download(tmp_path, licence=True), None)
    # a licence that allows redistribution (read by a person: VendorSpec.redistributable) is enough
    version, folder, entry = upd.pack(_spec_acme(redistributable=True), _download(tmp_path / "b", licence=True), None)
    assert version == "2.2" and "permission" not in entry
    with zipfile.ZipFile(folder / "acme-2.2-windows-x64.zip") as z:
        assert sorted(z.namelist()) == ["LICENSE-ACME.txt", "acme.dll"]


def test_pack_with_permission(tmp_path, monkeypatch):
    """The zips get a notice made from the permission (maker, date, versions), never the permission file: that
    quotes the maker's email, which stays private."""
    monkeypatch.setattr(upd, "OUT", tmp_path / "out")
    perm = upd.read_permission(_write(tmp_path, GOOD.replace("Notice: none", "Notice: credit Acme in the program")),
                               "acme")
    version, folder, entry = upd.pack(_spec_acme(), _download(tmp_path), perm)
    with zipfile.ZipFile(folder / "acme-2.2-windows-x64.zip") as z:
        assert sorted(z.namelist()) == ["LICENSE-ACME-PERMISSION.txt", "acme.dll"]
        notice = z.read("LICENSE-ACME-PERMISSION.txt").decode()
    assert "written permission of\nAcme Optics, given on 2027-01-05 (SDK versions: 2.1, 2.2)" in notice
    assert "Asked by the maker: credit Acme in the program" in notice
    for private in ("Yes, you may include", "support@acme.example", "Acme support", "To include the Acme"):
        assert private not in notice
    assert not list(folder.glob("*.md"))  # nothing for the release but the zips
    assert entry["licence"] == "written permission from Acme Optics (2027-01-05)"
    assert entry["permission"] == {"maker": "Acme Optics", "date": "2027-01-05", "versions": "2.1, 2.2",
                                   "sha256": perm.sha256}
    assert "support@acme.example" not in json.dumps(entry)  # it goes into the (public) manifest


def test_upload_notes_carry_no_email(tmp_path, monkeypatch):
    perm = upd.read_permission(_write(tmp_path, GOOD), "acme")
    calls = []

    class Done:
        returncode = 1  # no release yet

    monkeypatch.setattr(upd, "_gh", lambda: "gh")
    monkeypatch.setattr(upd.subprocess, "run", lambda args, **kw: calls.append(args) or Done())
    entry = {"tag": "acme-2.2", "version": "2.2", "licence": "x", "platforms": {"windows-x64": {"asset": "a.zip"}}}
    upd.upload(_spec_acme(), entry, tmp_path, perm)
    create = next(c for c in calls if c[1:3] == ["release", "create"])
    notes = create[create.index("--notes") + 1]
    assert "Acme Optics's written permission (2027-01-05)" in notes
    assert "Yes, you may include" not in notes and "@" not in notes
    assert [a for a in create if a.endswith((".md", ".zip"))] == [str(tmp_path / "a.zip")]


def test_pack_refuses_a_version_the_permission_does_not_cover(tmp_path, monkeypatch):
    monkeypatch.setattr(upd, "OUT", tmp_path / "out")
    perm = upd.read_permission(_write(tmp_path, GOOD), "acme")
    with pytest.raises(SystemExit, match="not 3.0"):
        upd.pack(_spec_acme(), _download(tmp_path, version="3.0"), perm)


def test_only_zwo_is_packed_without_permission():
    assert [k for k, s in upd.SPECS.items() if s.redistributable] == ["zwo"]


def test_svbonycam_comes_from_indi_pinned_and_named():
    """SVBONY publishes no svbonycam SDK: its Linux builds come from INDI's repository at a fixed commit, each
    saved under its own name (the three architectures' files are all called libsvbonycam.bin)."""
    spec = upd.SPECS["svbonycam"]
    names = [u.partition("#")[2] for u in spec.urls]
    assert all(upd.INDI_COMMIT in u for u in spec.urls) and len(set(names)) == len(names) and all(names)
    assert set(spec.files) - set(spec.by_hand) == {"linux-x64", "linux-arm64", "linux-armv7"}
    assert set(spec.by_hand) == {"windows-x64"} and not spec.redistributable
    assert upd.packed_platforms(spec, None) == ["linux-x64", "linux-arm64", "linux-armv7"]


def test_a_platform_given_by_hand_is_packed_alone(tmp_path):
    """svbonycam on Windows: its DLL comes from SVBONY's driver installer, another version than INDI's Linux
    builds. It is packed on its own, its version read from the DLL's text (the library is never loaded)."""
    spec = upd.SPECS["svbonycam"]
    root = tmp_path / "dl" / "svbonycam.dll.d"
    root.mkdir(parents=True)
    (root / "svbonycam.dll").write_bytes(b"MZ\x00\x01 junk 62.33187.20261115\x00 more")
    perm = upd.read_permission(_write(tmp_path, GOOD.replace("acme, acmebrand", "svbonycam")
                                      .replace("2.1, 2.2", "all").replace("Acme Optics", "SVBONY")),
                               "svbonycam")
    version, out, entry = upd.pack(spec, tmp_path / "dl", perm, "windows-x64")
    assert version == "62.33187.20261115" and list(entry["platforms"]) == ["windows-x64"]
    assert entry["tag"] == "svbonycam-62.33187.20261115" and "SVBONYASCOMSetup" in entry["source"]
    with zipfile.ZipFile(out / entry["platforms"]["windows-x64"]["asset"]) as z:
        assert sorted(z.namelist()) == ["LICENSE-SVBONYCAM-PERMISSION.txt", "svbonycam.dll"]
    with pytest.raises(SystemExit, match="no linux-ppc"):
        upd.packed_platforms(spec, "linux-ppc")


def _entry(version: str, plats: list[str], licence: str = "permission") -> dict:
    return {"version": version, "tag": f"cam-{version}", "licence": licence, "source": f"src-{version}",
            "platforms": {p: {"asset": f"cam-{version}-{p}.zip", "sha256": p[0] * 64, "size": 1} for p in plats},
            "permission": {"maker": "Cam", "date": "2026-12-22", "versions": "all", "sha256": "f" * 64}}


def test_merge_keeps_other_platforms_with_their_own_version():
    linux = _entry("60.1", ["linux-x64", "linux-arm64", "linux-armv7"])
    m = upd.merge_entry(linux, _entry("62.2", ["windows-x64"]))
    assert m["version"] == "60.1" and m["tag"] == "cam-60.1"  # what most platforms share
    w = m["platforms"]["windows-x64"]
    assert (w["version"], w["tag"], w["source"]) == ("62.2", "cam-62.2", "src-62.2")
    assert "version" not in m["platforms"]["linux-x64"] and list(m["platforms"])[0] == "windows-x64"
    # packing Linux again (a newer version) keeps Windows as it was
    again = upd.merge_entry(m, _entry("60.3", ["linux-x64", "linux-arm64", "linux-armv7"]))
    assert again["version"] == "60.3" and again["platforms"]["windows-x64"]["version"] == "62.2"
    # all platforms in one version again: no platform carries its own
    same = upd.merge_entry(again, _entry("62.2", ["linux-x64", "linux-arm64", "linux-armv7"]))
    assert same["version"] == "62.2" and all(set(a) == {"asset", "sha256", "size"} for a in same["platforms"].values())
    assert upd.merge_entry(None, linux) == linux


def test_store_reads_a_platforms_own_version(monkeypatch):
    from planetary_imager.hardware import sdk_store
    m = {"repo": "x/y", "sdks": {"cam": upd.merge_entry(_entry("60.1", ["linux-x64"]), _entry("62.2", ["windows-x64"]))}}
    [w] = sdk_store.assets(m, "windows-x64")
    [lx] = sdk_store.assets(m, "linux-x64")
    assert (w.version, lx.version) == ("62.2", "60.1")
    assert w.url.endswith("/cam-62.2/cam-62.2-windows-x64.zip") and lx.url.endswith("/cam-60.1/cam-60.1-linux-x64.zip")
    assert sdk_store.for_platform(m["sdks"]["cam"], "windows-x64")["source"] == "src-62.2"


def _qhy_download(root: Path) -> Path:
    """A stand-in for QHYCCD's four downloads, as unpacked: what the spec takes from each."""
    win = root / "sdk_WinMix_25.09.29.zip.d" / "pkg_win" / "x64"
    win.mkdir(parents=True)
    for n in ("qhyccd.dll", "tbb.dll", "ftd2xx.dll", "winusb.dll"):
        (win / n).write_bytes(b"MZ " + n.encode())
    for d in ("sdk_linux64", "sdk_Arm64", "sdk_arm32"):
        base = root / f"{d}_25.09.29.tgz.d" / f"{d}_25.09.29"
        for rel, data in {"usr/local/lib/libqhyccd.so.25.9.29.10": b"ELF lib", "usr/local/lib/libqhyccd.a": b"ar",
                          "etc/udev/rules.d/85-qhyccd.rules": b"rules", "sbin/fxload": b"ELF fxload",
                          "lib/firmware/qhy/QHY5III462.img": b"fw1", "lib/firmware/qhy/QHY5II.HEX": b"fw2",
                          "usr/local/fx3load/COPYING": b"GNU GENERAL PUBLIC LICENSE", "usr/local/fx3load/main.c": b"c",
                          "usr/local/testapp/demo.cpp": b"demo"}.items():
            (base / rel).parent.mkdir(parents=True, exist_ok=True)
            (base / rel).write_bytes(data)
    return root


def test_qhy_takes_the_library_and_on_linux_its_firmware_and_fxload(tmp_path):
    """QHY on Windows: qhyccd.dll alone (it needs only Windows). On Linux a QHY camera starts only once its
    firmware is loaded by QHYCCD's udev rules and fxload, so those go in too, with fxload's GPL source and
    licence; the demos and the static library do not."""
    spec = upd.SPECS["qhy"]
    perm = upd.read_permission(_write(tmp_path, GOOD.replace("acme, acmebrand", "qhy").replace("2.1, 2.2", "all")
                                      .replace("Acme Optics", "QHYCCD")), "qhy")
    version, out, entry = upd.pack(spec, _qhy_download(tmp_path / "dl"), perm)
    assert version == "25.09.29" and list(entry["platforms"]) == ["windows-x64", "linux-x64", "linux-arm64",
                                                                   "linux-armv7"]
    with zipfile.ZipFile(out / "qhy-25.09.29-windows-x64.zip") as z:
        assert sorted(z.namelist()) == ["LICENSE-QHY-PERMISSION.txt", "qhyccd.dll"]
    with zipfile.ZipFile(out / "qhy-25.09.29-linux-arm64.zip") as z:
        assert sorted(z.namelist()) == [
            "85-qhyccd.rules", "LICENSE-QHY-PERMISSION.txt", "LICENSE-QHY-fxload-GPL.txt",
            "firmware/qhy/QHY5II.HEX", "firmware/qhy/QHY5III462.img", "fxload/fxload", "fxload/src/COPYING",
            "fxload/src/main.c", "libqhyccd.so"]
        notice = z.read("LICENSE-QHY-PERMISSION.txt").decode()
    assert "GNU General Public License" in notice and "fxload/src/" in notice and "@" not in notice


def test_a_folder_in_a_spec_needs_files(tmp_path):
    spec = _spec_acme(redistributable=True)
    spec.extra = {"windows-x64": [("*/firmware/*", "firmware/")]}
    with pytest.raises(SystemExit, match="no files"):
        upd.pack(spec, _download(tmp_path, licence=True), None)


def test_install_udev_script_parses():
    """The Linux download's install-udev.sh (rules, and QHY's firmware and fxload) is valid shell."""
    import shutil
    import subprocess
    script = Path(__file__).resolve().parent.parent / "scripts" / "install-udev.sh"
    text = script.read_text(encoding="utf-8")
    assert "/lib/firmware/qhy" in text and "/sbin/fxload" in text and "udev/qhy" in text
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("no sh here")
    subprocess.run([sh, "-n", str(script)], check=True)
