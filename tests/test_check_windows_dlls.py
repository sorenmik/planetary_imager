"""scripts/check_windows_dlls.py: the build runs on a Windows without Microsoft's C++ runtime installed."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "check_windows_dlls", Path(__file__).resolve().parents[1] / "scripts" / "check_windows_dlls.py")
cwd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cwd)
SDK = "_internal/planetary_imager/sdk/svbony/windows-x64"


@pytest.fixture
def build(tmp_path, monkeypatch):
    """build(needs): a build with those files, each needing the files named; returns (dist, system32)."""
    system = tmp_path / "System32"
    system.mkdir()
    for n in ("kernel32.dll", "vcomp140.dll", "mfc140u.dll"):  # (the last two: installed by some other program)
        (system / n).write_bytes(b"x")

    def make(needs):
        dist = tmp_path / "dist"
        for f in needs:
            (dist / f).parent.mkdir(parents=True, exist_ok=True)
            (dist / f).write_bytes(f.encode())
        monkeypatch.setattr(cwd, "needs", lambda p: set(needs.get(p.relative_to(dist).as_posix(), ())))
        return dist, system

    return make


def test_a_camera_library_gets_the_runtime_file_next_to_it(build):
    dist, system = build({"planetary-imager.exe": ["kernel32.dll", "api-ms-win-crt-runtime-l1-1-0.dll"],
                          "_internal/VCRUNTIME140.dll": [], "_internal/shiboken6/VCOMP140.DLL": ["vcruntime140.dll"],
                          f"{SDK}/SVBCameraSDK.dll": ["vcomp140.dll", "vcruntime140.dll", "kernel32.dll"]})
    copied, missing = cwd.complete(dist, system)
    assert not missing
    assert (dist / SDK / "vcomp140.dll").read_bytes() == b"_internal/shiboken6/VCOMP140.DLL"
    assert len(copied) == 1  # vcruntime140.dll is in _internal, where Windows finds it
    assert cwd.complete(dist, system) == ([], [])  # again: nothing left to do


def test_runtime_files_are_missing_even_if_this_computer_has_them(build):
    dist, system = build({"_internal/pythonwin/win32ui.pyd": ["mfc140u.dll", "kernel32.dll"],
                          f"{SDK}/SVBCameraSDK.dll": ["vcomp140.dll"], "_internal/x.dll": ["other.dll"]})
    _, missing = cwd.complete(dist, system)
    assert len(missing) == 3
    for n in ("mfc140u.dll", "vcomp140.dll", "other.dll"):
        assert any(m.endswith(f"needs {n}") for m in missing), n
