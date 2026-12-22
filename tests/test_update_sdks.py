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
    assert "support@acme.example" in capsys.readouterr().out  # a reminder: the file will be public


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
