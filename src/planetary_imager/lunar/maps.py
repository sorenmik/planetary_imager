"""NASA reference maps of the Moon, reduced to the side facing the Earth. The downloaded program brings them along
(scripts/make_moon_maps.py makes the file for the build); from source they are downloaded once and cached.

Source: NASA Scientific Visualization Studio, "CGI Moon Kit" (https://svs.gsfc.nasa.gov/4720), public
domain: the LROC WAC colour mosaic (NASA/GSFC/Arizona State University) and the LOLA elevation model
(NASA/GSFC), both simple cylindrical maps centred on 0° longitude.

The file (``moon_near_side_v3.npz``, 21 MB: beside the feature names in ``lunar/data``, or in ``data/lunar`` of
config.user_dir) keeps longitudes -100..100° (the near side plus the libration zone): the albedo at 22.76 px/deg
(about 1.3 km/px) in 256 steps, and the elevation at 16 px/deg (about 1.9 km/px) in steps of 2 m, both as PNG.
The downloads (about 115 MB) are deleted once it is made.
"""
from __future__ import annotations

import logging
import math
import threading
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from ..config import user_dir

log = logging.getLogger(__name__)

SVS = "https://assets.science.nasa.gov/content/dam/science/cds/svs/a000000/a004700/a004720/"
ALBEDO_FILE = "lroc_color_poles_8k.tif"  # 8192 x 4096 RGB, 48 MB
DEM_FILE = "ldem_16.tif"  # 5760 x 2880 float32, km above 1737.4 km, 63 MB
LON_MAX = 100.0  # cached longitudes: -LON_MAX..LON_MAX
CACHE_NAME = "moon_near_side_v3.npz"  # (v3: as PNG, half the size of v2)
OLD_CACHE_NAME = "moon_near_side_v2.npz"  # made by older versions, still read
BUNDLED = Path(__file__).parent / "data" / CACHE_NAME  # comes with the downloaded program
DEM_STEP_KM = 0.002
CREDIT = ("Moon: NASA's Scientific Visualization Studio, CGI Moon Kit; LROC WAC mosaic NASA/GSFC/Arizona State "
          "University; LOLA elevation NASA/GSFC. Names: IAU/USGS Gazetteer of Planetary Nomenclature.")


def data_dir() -> Path:
    return user_dir() / "data" / "lunar"


@dataclass
class LunarMaps:
    """Cylindrical maps of longitudes -LON_MAX..LON_MAX (west to east), latitudes 90..-90 (top to bottom).

    albedo: relative reflectance, 0..1. slope_e / slope_n: terrain slopes (dh / ground distance) toward the
    east and the north, on the albedo's grid."""
    albedo: np.ndarray
    slope_e: np.ndarray
    slope_n: np.ndarray
    ppd: float  # pixels per degree

    def to_px(self, lat, lon) -> tuple[np.ndarray, np.ndarray]:
        """Map pixel coordinates (float, for cv2.remap) of selenographic positions."""
        x = (np.asarray(lon) + LON_MAX) * self.ppd - 0.5
        y = (90.0 - np.asarray(lat)) * self.ppd - 0.5
        return x, y

    @property
    def km_per_px(self) -> float:
        return math.radians(1.0) * 1737.4 / self.ppd


_lock = threading.Lock()
_maps: LunarMaps | None = None
_status = "not loaded"


def status() -> str:
    return _status


def cache_path() -> Path:
    """Where the maps are kept when they are downloaded."""
    return data_dir() / CACHE_NAME


_damaged: set[Path] = set()  # (the program's own file is not deleted, only passed over)


def _files() -> list[Path]:
    return [p for p in (BUNDLED, cache_path(), data_dir() / OLD_CACHE_NAME) if p not in _damaged and p.exists()]


def available() -> bool:
    return _maps is not None or bool(_files())


def loaded() -> bool:
    return _maps is not None


def get() -> LunarMaps | None:
    """The maps, loaded on first use; None while there are none yet."""
    global _maps, _status
    if _maps is not None:
        return _maps
    with _lock:
        for p in _files() if _maps is None else ():
            try:
                _maps = _load(p)
                _status = "ready"
                break
            except Exception as e:  # noqa: BLE001
                log.exception("loading the Moon maps")
                _status = f"could not load the Moon maps: {e}"
                if isinstance(e, (zipfile.BadZipFile, KeyError, ValueError, EOFError, zlib.error)):
                    # damaged: it would fail at every start. Without it they are downloaded again
                    _damaged.add(p)
                    if p != BUNDLED:
                        try:
                            p.unlink(missing_ok=True)
                            _damaged.discard(p)
                        except OSError:
                            log.exception("deleting the damaged Moon maps")
    return _maps


def ensure(progress: Callable[[str], None] | None = None) -> LunarMaps | None:
    """Download and build the cache if needed (blocking; run it in a thread), then load the maps."""
    global _status
    say = progress or (lambda m: log.info(m))
    if get() is not None:
        return _maps
    d = data_dir()
    raw = d / "raw"
    try:
        raw.mkdir(parents=True, exist_ok=True)
        for name in (ALBEDO_FILE, DEM_FILE):
            dst = raw / name
            if not dst.exists():
                _status = f"downloading {name}"
                say(f"Moon maps: downloading {name} from NASA (once)…")
                _download(SVS + name, dst, say)
        _status = "building the cache"
        say("Moon maps: preparing the near side…")
        build_cache(raw / ALBEDO_FILE, raw / DEM_FILE, cache_path())
        for name in (ALBEDO_FILE, DEM_FILE):
            (raw / name).unlink(missing_ok=True)
        say("Moon maps ready")
    except Exception as e:  # noqa: BLE001
        log.exception("Moon maps")
        _status = f"Moon maps failed: {e}"
        say(_status + ". Pick the Moon on the Capture tab to try again")
        return None
    return get()


def _download(url: str, dst: Path, say: Callable[[str], None]) -> None:
    tmp = dst.with_suffix(dst.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "planetary-imager"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as out:
        total = int(r.headers.get("Content-Length") or 0)
        done, step = 0, 0
        while chunk := r.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total and done * 4 // total > step:  # every 25 %
                step = done * 4 // total
                say(f"  {dst.name}: {done * 100 // total} %")
    if total and done != total:  # (urllib does not report a connection that broke off)
        tmp.unlink(missing_ok=True)
        raise OSError(f"the download of {dst.name} broke off at {done * 100 // total} %")
    tmp.replace(dst)


def build_cache(albedo_tif: Path, dem_tif: Path, out: Path) -> None:
    # (not cv2.imread: on Windows it cannot open a path with letters such as ø or é)
    rgb = cv2.imdecode(np.fromfile(albedo_tif, np.uint8), cv2.IMREAD_COLOR)  # BGR uint8, sRGB
    dem = cv2.imdecode(np.fromfile(dem_tif, np.uint8), cv2.IMREAD_UNCHANGED)
    if rgb is None or dem is None:
        for f in (albedo_tif, dem_tif):
            f.unlink(missing_ok=True)  # (else every later start would try the same damaged file)
        raise RuntimeError("the downloaded maps are damaged")
    # the kit's colour map is close to proportional to the albedo already (maria about half as bright as the
    # highlands, as on the real Moon); decoding it as sRGB would exaggerate that to about 1:7
    c = rgb.astype(np.float32) / 255.0
    gray = 0.0722 * c[..., 0] + 0.7152 * c[..., 1] + 0.2126 * c[..., 2]

    def crop(img: np.ndarray) -> np.ndarray:
        w = img.shape[1]
        ppd = w / 360.0
        x0, x1 = int(round((180 - LON_MAX) * ppd)), int(round((180 + LON_MAX) * ppd))
        return img[:, x0:x1]

    save(out, crop(gray), crop(dem.astype(np.float32)), gray.shape[1] / 360.0, dem.shape[1] / 360.0)


def save(out: Path, albedo: np.ndarray, dem_km: np.ndarray, albedo_ppd: float, dem_ppd: float) -> None:
    """Albedo (0..1) and elevation (km) as PNG: the albedo comes from 8-bit pictures, so 256 steps lose nothing."""
    def png(img: np.ndarray) -> np.ndarray:
        ok, data = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 9])
        if not ok:
            raise RuntimeError("could not pack the Moon maps")
        return data.ravel()

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name("building-" + out.name)
    np.savez(tmp, albedo=png(np.clip(np.rint(albedo * 255.0), 0, 255).astype(np.uint8)),
             dem=png(np.clip(np.rint(dem_km / DEM_STEP_KM) + 32768, 0, 65535).astype(np.uint16)),
             albedo_ppd=albedo_ppd, dem_ppd=dem_ppd, lon_max=LON_MAX)
    tmp.replace(out)  # (only a complete file gets the real name)


def read(path: Path) -> tuple[np.ndarray, np.ndarray, float, float]:
    """(albedo 0..1, elevation in km, pixels per degree of each) from a file of this version or the one before."""
    # (opened here: np.load leaves a file that is cut short open, and Windows then refuses to delete it)
    with open(path, "rb") as fh, np.load(fh) as z:
        albedo, dem, ppd, dppd = z["albedo"], z["dem"], float(z["albedo_ppd"]), float(z["dem_ppd"])
    if albedo.ndim == 1:
        a8, d16 = cv2.imdecode(albedo, cv2.IMREAD_UNCHANGED), cv2.imdecode(dem, cv2.IMREAD_UNCHANGED)
        if a8 is None or d16 is None:
            raise ValueError("the Moon maps are damaged")
        return a8.astype(np.float32) / 255.0, (d16.astype(np.float32) - 32768.0) * DEM_STEP_KM, ppd, dppd
    return albedo.astype(np.float32), dem.astype(np.float32), ppd, dppd


def _load(path: Path) -> LunarMaps:
    albedo, dem, ppd, dppd = read(path)
    # slopes on the elevation grid: dh/dx with x the ground distance (km) east / north
    km_deg = math.radians(1.0) * 1737.4
    h, w = dem.shape
    lat = 90.0 - (np.arange(h) + 0.5) / dppd
    coslat = np.clip(np.cos(np.radians(lat)), 0.02, None)[:, None]
    gx = cv2.Sobel(dem, cv2.CV_32F, 1, 0, ksize=3) / 8.0 * dppd / km_deg / coslat
    gy = -cv2.Sobel(dem, cv2.CV_32F, 0, 1, ksize=3) / 8.0 * dppd / km_deg  # rows run southward
    size = (albedo.shape[1], albedo.shape[0])
    se = cv2.resize(gx.astype(np.float32), size, interpolation=cv2.INTER_LINEAR)
    sn = cv2.resize(gy.astype(np.float32), size, interpolation=cv2.INTER_LINEAR)
    return LunarMaps(albedo, se, sn, ppd)
