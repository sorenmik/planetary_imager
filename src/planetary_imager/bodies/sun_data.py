"""Today's Sun: the latest white-light image from NASA's Solar Dynamics Observatory and NOAA's list of
numbered active regions (sunspot groups).

* Image: SDO/HMI "quick-look continuum" (https://sdo.gsfc.nasa.gov/data/), 1024 x 1024 JPEG, solar north
  up and west to the right, refreshed about every 15 minutes. Its time is the server's Last-Modified time.
* Regions: NOAA Space Weather Prediction Center, solar_regions.json (https://services.swpc.noaa.gov/json/):
  number, heliographic latitude and Carrington longitude of each region, newest report.

Both are downloaded at most once an hour (only while the Sun is the chosen object) and kept in data/sun/ in the
user's folder (config.user_dir), so the last ones are still shown offline (with their age). Without them the
Object view shows a plain disk.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from ..config import user_dir

log = logging.getLogger(__name__)

SDO_URL = "https://sdo.gsfc.nasa.gov/assets/img/latest/latest_1024_HMIIF.jpg"
NOAA_URL = "https://services.swpc.noaa.gov/json/solar_regions.json"
REFRESH_S = 3600.0
TIMEOUT_S = 20.0
CREDIT = "Sun: NASA/SDO and the HMI science team (image); NOAA SWPC (active regions)."


def data_dir() -> Path:
    return user_dir() / "data" / "sun"


@dataclass(frozen=True)
class Region:
    number: int
    lat: float  # heliographic latitude, degrees
    carrington: float  # Carrington longitude, degrees
    spot_class: str
    area: int  # millionths of the hemisphere


@dataclass(frozen=True)
class SunData:
    image: np.ndarray | None  # float32 gray 0..1, solar north up
    centre: tuple[float, float]  # the disk's centre in the image (px)
    radius: float  # px
    image_time: datetime | None
    regions: tuple[Region, ...]
    regions_date: str
    profile: np.ndarray | None = None  # median brightness against radius (PROFILE_BINS from centre to limb)


def _fit_disk(gray: np.ndarray) -> tuple[tuple[float, float], float] | None:
    """Centre and radius of the solar disk in the image (the largest bright blob)."""
    m = (gray > 0.15 * float(gray.max())).astype(np.uint8)
    contours, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)
    (x, y), r = cv2.minEnclosingCircle(c)
    if r < 0.2 * min(gray.shape):
        return None
    return (float(x), float(y)), float(r)


PROFILE_BINS = 256


def radial_profile(gray: np.ndarray, centre: tuple[float, float], radius: float) -> np.ndarray:
    """Median brightness in rings from the centre to the limb: the image's own limb darkening and tone
    curve, divided out so only the spots remain."""
    h, w = gray.shape
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.hypot(xx - centre[0], yy - centre[1]) / radius
    idx = np.clip((r * PROFILE_BINS).astype(int), 0, PROFILE_BINS)
    out = np.zeros(PROFILE_BINS, np.float32)
    for k in range(PROFILE_BINS):
        v = gray[idx == k]
        out[k] = float(np.median(v)) if v.size else 0.0
    for k in range(1, PROFILE_BINS):  # the last rings may be empty or cut by the limb: keep them falling
        if out[k] <= 0:
            out[k] = out[k - 1]
    return out


def parse_regions(data: list) -> tuple[tuple[Region, ...], str]:
    """The newest report's regions from NOAA's list (it holds several days)."""
    dates = sorted({r.get("observed_date", "") for r in data if r.get("observed_date")})
    if not dates:
        return (), ""
    last = dates[-1]
    out = []
    for r in data:
        if r.get("observed_date") != last or r.get("latitude") is None or r.get("carrington_longitude") is None:
            continue
        out.append(Region(int(r["region"]), float(r["latitude"]), float(r["carrington_longitude"]),
                          r.get("spot_class") or "", int(r.get("area") or 0)))
    return tuple(sorted(out, key=lambda g: g.number)), last


def load_cached(folder: Path | None = None) -> SunData | None:
    folder = folder or data_dir()
    img_path, meta_path, reg_path = folder / "hmi.jpg", folder / "hmi.json", folder / "regions.json"
    image, centre, radius, when = None, (0.0, 0.0), 0.0, None
    if img_path.exists():
        raw = cv2.imdecode(np.fromfile(img_path, np.uint8), cv2.IMREAD_COLOR)
        if raw is not None:
            gray = raw[..., 2].astype(np.float32) * (0.6 / 255) + raw[..., 1].astype(np.float32) * (0.4 / 255)
            fit = _fit_disk(gray)
            if fit is not None:
                image, (centre, radius) = gray, fit
                try:
                    when = datetime.fromisoformat(json.loads(meta_path.read_text(encoding="utf-8"))["time"])
                except Exception:  # noqa: BLE001
                    when = datetime.fromtimestamp(img_path.stat().st_mtime, timezone.utc)
    regions, rdate = (), ""
    if reg_path.exists():
        try:
            regions, rdate = parse_regions(json.loads(reg_path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            log.warning("could not read %s", reg_path)
    if image is None and not regions:
        return None
    profile = radial_profile(image, centre, radius) if image is not None else None
    return SunData(image, centre, radius, when, regions, rdate, profile)


def _get(url: str) -> tuple[bytes, str | None]:
    req = urllib.request.Request(url, headers={"User-Agent": "planetary-imager"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return r.read(), r.headers.get("Last-Modified")


def download(folder: Path | None = None) -> None:
    """Fetch the image and the regions (raises on failure; keeps the old files then)."""
    folder = folder or data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    body, modified = _get(SDO_URL)
    if cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR) is None:
        raise OSError("SDO did not send an image")
    when = parsedate_to_datetime(modified) if modified else datetime.now(timezone.utc)
    tmp = folder / "hmi.tmp"
    tmp.write_bytes(body)
    tmp.replace(folder / "hmi.jpg")
    (folder / "hmi.json").write_text(json.dumps({"time": when.isoformat(), "source": SDO_URL}), encoding="utf-8")
    body, _ = _get(NOAA_URL)
    json.loads(body)  # (it must parse)
    tmp = folder / "regions.tmp"
    tmp.write_bytes(body)
    tmp.replace(folder / "regions.json")


class SunSource:
    """The newest SunData, refreshed in a thread at most once an hour."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder
        self._data: SunData | None = None
        self._loaded = False
        self._thread: threading.Thread | None = None
        self._last_try = 0.0
        self.error: str = ""

    def get(self) -> SunData | None:
        if not self._loaded:
            self._loaded = True
            self._data = load_cached(self.folder)
        return self._data

    def refresh(self, log_cb: Callable[[str], None] | None = None) -> None:
        """Download in the background when the cache is older than an hour (or missing)."""
        now = time.time()
        if self._thread is not None and self._thread.is_alive():
            return
        if now - self._last_try < REFRESH_S:
            return
        path = (self.folder or data_dir()) / "hmi.jpg"
        if path.exists() and now - path.stat().st_mtime < REFRESH_S:
            self._last_try = now
            return
        self._last_try = now

        def run() -> None:
            try:
                download(self.folder)
                self._data = load_cached(self.folder)
                self.error = ""
                if log_cb:
                    log_cb("The Sun: today's image (NASA SDO) and sunspot groups (NOAA) downloaded")
            except Exception as e:  # noqa: BLE001  (offline, a server down ...)
                self.error = str(e)
                log.info("Sun data: %s", e)
                if log_cb:
                    log_cb(f"The Sun: could not download today's image ({e}); "
                           + ("showing the last one" if self.get() and self.get().image is not None
                              else "showing a plain disk"))

        self._thread = threading.Thread(target=run, name="sun-data", daemon=True)
        self._thread.start()


_source: SunSource | None = None


def source() -> SunSource:
    global _source
    if _source is None:
        _source = SunSource()
    return _source
