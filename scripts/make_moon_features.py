"""Build src/planetary_imager/lunar/data/moon_features.csv from the USGS Gazetteer of Planetary Nomenclature.

Download MOON_nomenclature_center_pts.zip from https://planetarynames.wr.usgs.gov/GIS_Downloads (public
domain, IAU / USGS) and run:  python scripts/make_moon_features.py path/to/MOON_nomenclature_center_pts.zip
Only names adopted by the IAU are kept.
"""
from __future__ import annotations

import csv
import struct
import sys
import zipfile
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "planetary_imager" / "lunar" / "data" / "moon_features.csv"


def read_dbf(data: bytes) -> list[dict]:
    n, header_len, rec_len = struct.unpack("<IHH", data[4:12])
    fields, p = [], 32
    while data[p] != 0x0D:
        fields.append((data[p:p + 11].split(b"\0")[0].decode(), data[p + 16]))
        p += 32
    rows, off = [], header_len
    for _ in range(n):
        rec = data[off:off + rec_len]
        off += rec_len
        if rec[:1] == b"*":  # deleted
            continue
        q, row = 1, {}
        for name, ln in fields:
            row[name] = rec[q:q + ln].decode("utf-8", "replace").strip()
            q += ln
        rows.append(row)
    return rows


def main(zip_path: str) -> None:
    z = zipfile.ZipFile(zip_path)
    rows = read_dbf(z.read("MOON_nomenclature_center_pts.dbf"))
    out = []
    for r in rows:
        if not r["approval"].startswith("Adopted"):
            continue
        lon = (float(r["center_lon"]) + 180.0) % 360.0 - 180.0
        out.append({"name": r["clean_name"] or r["name"], "type": r["type"], "code": r["code"],
                    "lat": f"{float(r['center_lat']):.4f}", "lon": f"{lon:.4f}",
                    "diameter_km": f"{float(r['diameter'] or 0):.2f}", "origin": r["origin"]})
    out.sort(key=lambda r: -float(r["diameter_km"]))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    print(f"{len(out)} features -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
