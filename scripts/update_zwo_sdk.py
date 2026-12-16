"""Download ZWO's ASI camera SDK and copy the runtime libraries into the package.

    python scripts/update_zwo_sdk.py             latest SDK from ZWO's download page
    python scripts/update_zwo_sdk.py SDK.zip     use an already downloaded ASI_Camera_SDK.zip

The libraries go to src/planetary_imager/hardware/zwo/sdk/<os>-<arch>/ and are committed, so
the program finds them without any setup. The SDK is MIT-licensed by ZWO; its licence text is
copied next to the libraries (LICENSE-ZWO.txt) and must stay with them.
"""
from __future__ import annotations

import io
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

URL = "https://dl.zwoastro.com/software?app=DeveloperCameraSdk&platform=windows86&region=Overseas"
DEST = Path(__file__).resolve().parent.parent / "src" / "planetary_imager" / "hardware" / "zwo" / "sdk"

# folder in the Windows zip / Linux tarball -> our folder
WINDOWS = {"lib/x64/ASICamera2.dll": "windows-x64/ASICamera2.dll"}
LINUX = {"x64": "linux-x64", "armv8": "linux-arm64", "armv7": "linux-armv7"}


def main() -> int:
    if len(sys.argv) > 1:
        data = Path(sys.argv[1]).read_bytes()
    else:
        print(f"Downloading {URL}")
        # ZWO's download server refuses requests without a browser-like User-Agent
        req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=300) as r:
            data = r.read()
    outer = zipfile.ZipFile(io.BytesIO(data))
    names = outer.namelist()
    win_name = next(n for n in names if re.search(r"ASI_Windows_SDK_V[\d.]+\.zip$", n))
    lin_name = next(n for n in names if re.search(r"ASI_linux_mac_SDK_V[\d.]+\.tar\.bz2$", n))
    version = re.search(r"V([\d.]+)\.zip$", win_name).group(1)

    if DEST.exists():
        shutil.rmtree(DEST)
    DEST.mkdir(parents=True)

    win = zipfile.ZipFile(io.BytesIO(outer.read(win_name)))
    root = next(n for n in win.namelist() if n.endswith("license.txt")).rsplit("license.txt", 1)[0]
    (DEST / "LICENSE-ZWO.txt").write_bytes(win.read(root + "license.txt"))
    for src, dst in WINDOWS.items():
        out = DEST / dst
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(win.read(root + src))

    tar = tarfile.open(fileobj=io.BytesIO(outer.read(lin_name)))
    top = tar.getnames()[0].split("/")[0]
    for arch, dst in LINUX.items():
        # the real file is libASICamera2.so.<version>; libASICamera2.so is only a symlink to it
        member = tar.getmember(f"{top}/lib/{arch}/libASICamera2.so.{version}")
        out = DEST / dst / "libASICamera2.so"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(tar.extractfile(member).read())
    (DEST / "asi.rules").write_bytes(tar.extractfile(f"{top}/lib/asi.rules").read())
    (DEST / "VERSION").write_text(version + "\n")

    print(f"ZWO ASI SDK {version} -> {DEST}")
    for p in sorted(DEST.rglob("*")):
        if p.is_file():
            print(f"  {p.relative_to(DEST)}  ({p.stat().st_size // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
