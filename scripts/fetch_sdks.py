"""Download the camera makers' SDK libraries this version of the app uses (src/planetary_imager/sdk/manifest.json)
from https://github.com/sorenmik/planetary_imager_sdks and unpack them into src/planetary_imager/sdk/<vendor>/<platform>/.

    python scripts/fetch_sdks.py                    this computer's platform, what is missing or out of date
    python scripts/fetch_sdks.py --platform linux-arm64
    python scripts/fetch_sdks.py --all-platforms
    python scripts/fetch_sdks.py zwo qhy            only these makers
    python scripts/fetch_sdks.py --check            only say what is missing (exit 1 if anything is)

Every zip is checked against the SHA-256 in the manifest before it is unpacked. scripts/run.sh and
scripts/make_executable.sh run this for you.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from planetary_imager.hardware import sdk_store  # noqa: E402
from planetary_imager.hardware.native import platform_tag  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("vendors", nargs="*", help="only these makers (keys of the manifest)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--platform", help="e.g. windows-x64, linux-x64, linux-arm64 (default: this computer's)")
    g.add_argument("--all-platforms", action="store_true")
    ap.add_argument("--force", action="store_true", help="download again even if already there")
    ap.add_argument("--check", action="store_true", help="only report what is missing")
    args = ap.parse_args()

    manifest = sdk_store.load_manifest()
    if not manifest.get("sdks"):
        print("The SDK manifest lists no SDKs yet.")
        return 0
    plats = sorted({a.platform for a in sdk_store.assets(manifest)}) if args.all_platforms else \
        [args.platform or platform_tag()]
    if plats == [None]:
        print("This computer's platform has no SDK libraries.")
        return 0
    if args.check:
        miss = [a for p in plats for a in sdk_store.missing(p) if not args.vendors or a.vendor in args.vendors]
        for a in miss:
            print(f"missing: {a.vendor} {a.version} {a.platform}")
        return 1 if miss else 0
    n = 0
    for p in plats:
        n += len(sdk_store.fetch(p, args.vendors or None, force=args.force))
    print(f"{n} SDK zip(s) fetched" if n else "The SDK libraries are up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
