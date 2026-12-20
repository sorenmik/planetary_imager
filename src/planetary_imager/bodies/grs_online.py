"""The Great Red Spot's current longitude, from the internet.

The spot drifts slowly and unevenly in Jupiter's System II, so a fixed value goes stale within months.
Planetarium programs keep a built-in value that the user corrects by hand; this asks two public sources,
at most once a day (Setup tab: "Update from the internet"):

1. IMCCE's JGRS web service (https://ssp.imcce.fr/webservices/vo-tools/jgrs): interpolates the JUPOS
   project's measurements and extrapolates from the last four. Asked for today and 60 days ago, which gives
   the longitude now and the drift.
2. If that fails: the sentence on Sky & Telescope's transit page ("These predictions assume the Red Spot will
   be at Jovian System II longitude 91° on June 1, 2026, with a continued drift of 1.75° per month"), which
   the magazine updates about once a year from JUPOS trends.

Nothing about the user is sent: the requests carry only the dates and the program's name.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

JGRS_URL = "https://ssp.imcce.fr/webservices/vo-tools/jgrs/"
ST_URL = ("https://skyandtelescope.org/stargazing-and-observing/interactive-stargazing-tools/"
          "transit-times-of-jupiters-great-red-spot/")
CHECK_EVERY_S = 24 * 3600.0  # ask at most this often after an answer
RETRY_S = 3600.0  # after a failure (offline ...), try again this much later
TIMEOUT_S = 15.0
DRIFT_DAYS = 60  # JGRS: the drift is measured over this many days
MONTH_DAYS = 30.44
MAX_DRIFT = 10.0  # degrees a month: anything faster is not believed


@dataclass(frozen=True)
class GrsValue:
    l2: float  # System II longitude, degrees
    on: str  # the date it holds for, YYYY-MM-DD
    drift: float  # degrees a month (positive: toward higher longitudes)
    source: str  # short name for the Setup tab, e.g. "IMCCE (JUPOS)"


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "planetary-imager"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return r.read()


def jgrs_url(today: date) -> str:
    start = today - timedelta(days=DRIFT_DAYS)
    q = {"q": "ephemeris", "-ep": start.isoformat(), "-nbd": "2", "-step": f"{DRIFT_DAYS}d", "-mime": "json",
         "-from": "planetary_imager"}
    return JGRS_URL + "?" + urllib.parse.urlencode(q)


def parse_jgrs(body: bytes | str) -> GrsValue:
    """JGRS's JSON answer for two dates -> the newer longitude and the drift between them (raises ValueError
    on anything else)."""
    data = json.loads(body)
    rows = data.get("data") if isinstance(data, dict) else None
    if not rows or len(rows) < 2:
        raise ValueError(f"JGRS: {data.get('message', 'no data') if isinstance(data, dict) else 'no data'}")
    pts = sorted((datetime.fromisoformat(str(r["Date"])[:19]), float(r["GRS long"])) for r in rows)
    (t0, l0), (t1, l1) = pts[0], pts[-1]
    days = (t1 - t0).total_seconds() / 86400.0
    if days < 1 or not 0.0 <= l1 <= 360.0:
        raise ValueError("JGRS: unexpected values")
    dl = (l1 - l0 + 180.0) % 360.0 - 180.0
    drift = dl / days * MONTH_DAYS
    if abs(drift) > MAX_DRIFT:
        raise ValueError(f"JGRS: drift {drift:.1f}°/month is not believable")
    return GrsValue(round(l1 % 360.0, 1), t1.date().isoformat(), round(drift, 2), "IMCCE (JUPOS)")


_ST_RE = re.compile(r"System\s+II\s+longitude\s+(\d+(?:\.\d+)?)\s*°?\s*(?:on|for)\s+"
                    r"([A-Z][a-z]+)\.?\s+(\d{1,2}),?\s+(\d{4}),?\s+with\s+a\s+(?:continued\s+)?drift\s+of\s+"
                    r"(-?\d+(?:\.\d+)?)\s*°?\s*(?:per|a|each)\s+month", re.S)
_MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                           "nov", "dec"))}


def parse_st(body: bytes | str) -> GrsValue:
    """Sky & Telescope's transit page -> the longitude, date and drift its predictions assume (raises
    ValueError if the sentence is not there)."""
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    text = re.sub(r"<[^>]+>", " ", text).replace("&deg;", "°").replace("&#176;", "°").replace("&nbsp;", " ")
    m = _ST_RE.search(text)
    if m is None:
        raise ValueError("Sky & Telescope: the longitude sentence was not found")
    month = _MONTHS.get(m.group(2)[:3].lower())
    if month is None:
        raise ValueError(f"Sky & Telescope: unknown month {m.group(2)!r}")
    on = date(int(m.group(4)), month, int(m.group(3)))
    l2, drift = float(m.group(1)), float(m.group(5))
    if not 0.0 <= l2 <= 360.0 or abs(drift) > MAX_DRIFT:
        raise ValueError("Sky & Telescope: unexpected values")
    return GrsValue(l2 % 360.0, on.isoformat(), drift, "Sky & Telescope (JUPOS)")


def fetch(today: date | None = None) -> GrsValue:
    """The current value: JGRS, else Sky & Telescope. Raises OSError when neither answers usefully."""
    today = today or datetime.now(timezone.utc).date()
    errors = []
    for name, url, parse in (("IMCCE", jgrs_url(today), parse_jgrs), ("Sky & Telescope", ST_URL, parse_st)):
        try:
            return parse(_get(url))
        except Exception as e:  # noqa: BLE001  (offline, a server down, a changed page ...)
            errors.append(f"{name}: {e}")
    raise OSError("; ".join(errors))
