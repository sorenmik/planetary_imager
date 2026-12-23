"""Make the Moon maps that go into the downloaded program: src/planetary_imager/lunar/data/moon_near_side_v3.npz.

    python scripts/make_moon_maps.py            make the file, unless it is there and in order
    python scripts/make_moon_maps.py --force    make it again

Downloads two public-domain maps from NASA (about 115 MB, see src/planetary_imager/lunar/maps.py), or uses the
ones the program has already downloaded to data/lunar. The file is not in git; scripts/make_executable.sh runs this.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from planetary_imager.lunar import maps  # noqa: E402


def main() -> int:
    out = maps.BUNDLED
    if out.exists() and "--force" not in sys.argv:
        try:
            maps.read(out)
            print(f"Moon maps: {out.name} is there ({out.stat().st_size / 1e6:.0f} MB)")
            return 0
        except Exception as e:  # noqa: BLE001
            print(f"Moon maps: {out.name} is damaged ({e}): making it again")
    out.unlink(missing_ok=True)
    raw = maps.data_dir() / "raw"
    if all((raw / n).exists() for n in (maps.ALBEDO_FILE, maps.DEM_FILE)):
        maps.build_cache(raw / maps.ALBEDO_FILE, raw / maps.DEM_FILE, out)
    else:
        if maps.ensure(print) is None:
            return 1
        maps.save(out, *maps.read(maps._files()[0]))
    maps.read(out)  # (it can be read back)
    print(f"Moon maps: made {out} ({out.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
