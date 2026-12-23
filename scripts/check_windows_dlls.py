"""Windows: make the build complete, so that it runs on a computer without Microsoft's C++ runtime installed.

    python scripts/check_windows_dlls.py dist/planetary-imager

A camera maker's library may need a file of Microsoft's runtime (SVBONY's: vcomp140.dll) that is in the build, but in
another library's folder, where Windows looks only by luck: a copy goes next to the camera library. Then every .exe,
.dll and .pyd in the build is read: each file it needs must be in the build or be part of Windows itself.
Most developers' computers have the runtime installed, so a missing file does not show when the program is tried there.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

#: not part of Windows, although an installed program has usually put them in System32
RUNTIME = re.compile(r"(vcruntime|msvcp|msvcr|vcomp|vccorlib|vcamp|concrt|mfc|atl)\d+[^/\\]*\.dll$", re.I)
#: Windows' own names for its interfaces: no files
VIRTUAL = ("api-ms-win-", "ext-ms-")


def needs(path: Path) -> set[str]:
    """The names (lower case) of the DLLs that a program or library loads at its start or on first use."""
    import pefile

    pe = pefile.PE(str(path), fast_load=True)
    try:
        pe.parse_data_directories([pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                                   pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
        found = getattr(pe, "DIRECTORY_ENTRY_IMPORT", []) + getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])
        return {e.dll.decode(errors="replace").lower() for e in found}
    finally:
        pe.close()


def binaries(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.suffix.lower() in (".exe", ".dll", ".pyd"))


def complete(dist: Path, system: Path) -> tuple[list[str], list[str]]:
    """(what was copied, what is missing). ``system``: Windows' System32."""
    inner = dist / "_internal"
    files = binaries(dist)
    by_name: dict[str, list[Path]] = {}
    for p in files:
        by_name.setdefault(p.name.lower(), []).append(p)
    copied, missing = [], []
    for p in files:
        camera_library = p.is_relative_to(inner / "planetary_imager" / "sdk")
        for name in sorted(needs(p)):
            if name.startswith(VIRTUAL):
                continue
            there = by_name.get(name, [])
            if camera_library and there and not any(q.parent in (p.parent, inner) for q in there):
                shutil.copy2(there[0], p.parent / name)
                copied.append(f"{name} -> {p.parent.relative_to(dist)}")
                there.append(p.parent / name)
            if not there and (RUNTIME.match(name) or not (system / name).exists()):
                missing.append(f"{p.relative_to(dist)} needs {name}")
    return copied, missing


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    copied, missing = complete(Path(sys.argv[1]), Path(os.environ["SystemRoot"]) / "System32")
    for c in copied:
        print(f"    {c}")
    for m in missing:
        print(f"not in the build and not part of Windows: {m}", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
