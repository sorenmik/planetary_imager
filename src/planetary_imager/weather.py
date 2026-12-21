"""Tonight's wind high above the site: the jet stream, from Open-Meteo.

Fast wind at the height where airliners fly (200-300 hPa, 9-12 km) is the main cause of poor seeing on many
nights: it carries the small eddies past the telescope quickly, so the image boils. It is the first thing
experienced planetary imagers look up, and the exposure advice shows its effect: under a fast jet stream
the best exposure is shorter.

Open-Meteo (https://open-meteo.com) gives hourly forecasts of the wind at those levels, free, without a
key, under CC BY 4.0 (the app names it where it shows the data). The request carries the site's position,
rounded to 0.1° (about 10 km), and nothing else; it is only made when the user has turned the forecast on.

The verdict is a rule of thumb used by imagers, not a seeing forecast: under about 20 m/s the jet stream
rarely spoils the seeing; over about 35 m/s it usually does. Low-level wind, the ground and the telescope's
own heat matter too.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

URL = "https://api.open-meteo.com/v1/forecast"
LEVELS_HPA = (200, 250, 300)
TIMEOUT_S = 15.0
CHECK_EVERY_S = 3 * 3600.0  # a new forecast every 3 hours while the program runs
RETRY_S = 1800.0  # after a failure
CALM_MS = 20.0
STRONG_MS = 35.0
CREDIT = "Weather data by Open-Meteo.com (CC BY 4.0)"


@dataclass(frozen=True)
class JetHour:
    when: datetime  # UTC
    speed_ms: float  # the fastest of the levels
    level_hpa: int  # where it is fastest
    direction_deg: float | None  # where it blows from, at 250 hPa


@dataclass(frozen=True)
class JetForecast:
    hours: tuple[JetHour, ...]
    lat: float
    lon: float
    fetched_at: float  # time.time()

    def at(self, when: datetime) -> JetHour | None:
        """The hour nearest `when` (within 90 minutes)."""
        best = min(self.hours, key=lambda h: abs((h.when - when).total_seconds()), default=None)
        if best is None or abs((best.when - when).total_seconds()) > 5400:
            return None
        return best

    def calmest(self, start: datetime, end: datetime) -> JetHour | None:
        """The hour with the slowest jet stream between start and end."""
        hs = [h for h in self.hours if start <= h.when <= end]
        return min(hs, key=lambda h: h.speed_ms, default=None)


def verdict(speed_ms: float) -> str:
    if speed_ms < CALM_MS:
        return "light: rarely spoils the seeing"
    if speed_ms < STRONG_MS:
        return "moderate"
    return "strong: the seeing is usually poor"


def url_for(lat: float, lon: float) -> str:
    q = {"latitude": f"{lat:.1f}", "longitude": f"{lon:.1f}",
         "hourly": ",".join([f"wind_speed_{p}hPa" for p in LEVELS_HPA] + ["wind_direction_250hPa"]),
         "wind_speed_unit": "ms", "forecast_days": "2", "timezone": "UTC"}
    return URL + "?" + urllib.parse.urlencode(q)


def parse(body: bytes | str, lat: float = 0.0, lon: float = 0.0, fetched_at: float = 0.0) -> JetForecast:
    """Open-Meteo's answer -> JetForecast (raises ValueError on anything else)."""
    data = json.loads(body)
    h = data.get("hourly") if isinstance(data, dict) else None
    if not h or "time" not in h:
        raise ValueError(f"Open-Meteo: {data.get('reason', 'no data') if isinstance(data, dict) else 'no data'}")
    hours = []
    dirs = h.get("wind_direction_250hPa") or [None] * len(h["time"])
    for i, t in enumerate(h["time"]):
        speeds = [(h.get(f"wind_speed_{p}hPa") or [None] * len(h["time"]))[i] for p in LEVELS_HPA]
        known = [(s, p) for s, p in zip(speeds, LEVELS_HPA) if s is not None]
        if not known:
            continue
        s, p = max(known)
        when = datetime.fromisoformat(t).replace(tzinfo=timezone.utc)
        hours.append(JetHour(when, float(s), p, None if dirs[i] is None else float(dirs[i])))
    if not hours:
        raise ValueError("Open-Meteo: no wind values")
    return JetForecast(tuple(hours), lat, lon, fetched_at)


def fetch(lat: float, lon: float, timeout: float = TIMEOUT_S) -> JetForecast:
    import time

    req = urllib.request.Request(url_for(lat, lon), headers={"User-Agent": "planetary-imager"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return parse(body, round(lat, 1), round(lon, 1), time.time())


def summary(fc: JetForecast, now: datetime, local_hm) -> str:
    """"18 m/s now (light: …); calmest tonight 12 m/s at 23:00" (local_hm formats a UTC time)."""
    cur = fc.at(now)
    if cur is None:
        return "no forecast for now"
    txt = f"{cur.speed_ms:.0f} m/s now ({verdict(cur.speed_ms)})"
    best = fc.calmest(now, now + timedelta(hours=12))
    if best is not None and best.speed_ms < cur.speed_ms - 3:
        txt += f"; {best.speed_ms:.0f} m/s at {local_hm(best.when)}"
    return txt
