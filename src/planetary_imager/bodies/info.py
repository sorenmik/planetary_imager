"""What the Object view says about the body: distance, size, phase, altitude, rotation, central meridian,
the Great Red Spot, moon events, sunspot groups, and the longest capture before rotation smears detail.

The longest capture ("rotation limit"): a feature at the centre of the disk moves across the sky at
    v = omega * R * cos(B)    (arcsec per second)
omega the rotation as seen from the Earth (rad/s), R the equatorial radius (arcsec), B the latitude of the
disk's centre. Capture until it has moved by the finest detail the telescope shows:
    t = blur / v = blur * P / (pi * D * cos B)
P the rotation period, D the diameter. This is the rule of thumb attributed to P. Tanga (t = 1150 * P[h] *
blur / D, the same formula in other units) used by planetary imagers. The blur allowed is the telescope's
resolution by Dawes' limit, 116" / aperture in mm, or one pixel when a pixel is coarser. Jupiter at 45" with a
254 mm telescope: about 2 minutes. Derotation (WinJUPOS) lets one capture several times longer.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from ..lunar.ephemeris import Site
from .catalog import JUPITER_SYSTEM_II
from .ephemeris import BodyView, horizon

DAWES_ARCSEC_MM = 116.0
VENUS_CLOUDS_DAYS = 4.0  # the super-rotation of Venus' cloud tops (the planet itself turns in 243 days)

# Jupiter's Great Red Spot: System II longitude on a date and its drift (degrees per 30.44 days). It drifts
# slowly and unevenly: the program takes the current values from the internet once a day (grs_online), and
# the Setup tab lets you type your own. This is the starting point until the first answer.
GRS_DEFAULT = (91.0, "2026-06-01", 1.75)  # Sky & Telescope's assumption from JUPOS trends


def resolution_arcsec(aperture_mm: float) -> float:
    return DAWES_ARCSEC_MM / max(aperture_mm, 1.0)


def blur_allowed(aperture_mm: float, scale_arcsec_px: float | None) -> float:
    """The finest detail the setup records: Dawes' limit, or one pixel when coarser."""
    r = resolution_arcsec(aperture_mm)
    return max(r, scale_arcsec_px or 0.0)


def rotation_limit_s(bv: BodyView, blur_arcsec: float) -> float | None:
    """Seconds until a feature at the centre of the disk moves by blur_arcsec (None: the Moon, which turns
    the same face to us)."""
    if bv.body.key == "moon":
        return None
    omega = abs(bv.rotation_deg_day) * math.pi / 180.0 / 86400.0
    if bv.body.key == "venus":  # the surface is hidden: what is imaged (in UV) are clouds that go round in 4 days
        omega = 2 * math.pi / (VENUS_CLOUDS_DAYS * 86400.0)
    v = omega * bv.radius_arcsec * math.cos(math.radians(bv.sub_obs_lat_c))
    return blur_arcsec / v if v > 0 else None


def grs_longitude(when: datetime, l2: float, on: str, drift_per_month: float) -> float:
    """The Great Red Spot's System II longitude at `when`, from a known one and its drift."""
    try:
        d0 = date.fromisoformat(on)
    except ValueError:
        d0 = date.fromisoformat(GRS_DEFAULT[1])
    days = (when.date() - d0).days
    return (l2 + drift_per_month * days / 30.44) % 360.0


def grs_transits(bv: BodyView, grs_l2: float) -> tuple[datetime, datetime]:
    """(previous, next) times the Great Red Spot crosses the central meridian."""
    rate = JUPITER_SYSTEM_II[1]  # System II degrees per day (the spot drifts only a degree or two a month)
    cm2 = bv.extras["cm2"]
    ahead = (grs_l2 - cm2) % 360.0  # the CM longitude grows with time: degrees until it reaches the spot
    nxt = bv.when + timedelta(days=ahead / rate)
    prev = nxt - timedelta(days=360.0 / rate)
    return prev, nxt


def fmt_duration(s: float | None) -> str:
    if s is None:
        return "no limit"
    if s >= 3600:
        return f"{s / 3600:.1f} h" if s < 36000 else "many hours"
    if s >= 600:
        return f"{s / 60:.0f} min"
    if s >= 90:
        m, sec = divmod(int(round(s)), 60)
        return f"{m} min {sec:02d} s"
    return f"{s:.0f} s"


def fmt_angle_size(arcsec: float) -> str:
    return f"{arcsec / 60:.1f}′" if arcsec >= 120 else f"{arcsec:.1f}″"


def local_hm(t: datetime) -> str:
    return t.astimezone().strftime("%H:%M")


def moon_phase_name(bv: BodyView) -> str:
    k = bv.illuminated
    if k > 0.97:
        return "full"
    if k < 0.03:
        return "new"
    w = "waxing" if bv.extras.get("waxing", True) else "waning"
    return f"{w} " + ("crescent" if k < 0.45 else "quarter" if k < 0.55 else "gibbous")


MARS_SEASONS = ("spring", "summer", "autumn", "winter")


@dataclass
class InfoContext:
    site: Site
    aperture_mm: float
    scale_arcsec_px: float | None = None  # the camera's image scale (None: no camera)
    pixel_um: float | None = None
    focal_mm: float = 0.0  # effective focal length
    capture_s: float | None = None  # the planned capture length (Sequence tab)
    grs_l2: float | None = None
    events: list | None = None  # moons.Event (Jupiter)
    sun_regions: tuple = ()
    sun_image_time: datetime | None = None
    sun_regions_date: str = ""
    jet: object | None = None  # weather.JetForecast, when the user turned the forecast on


def info_lines(bv: BodyView, ctx: InfoContext) -> list[tuple[str, str]]:
    """(label, text) rows, most useful first."""
    rows: list[tuple[str, str]] = []
    key = bv.body.key
    # distance and size
    if key == "moon":
        rows.append(("Distance", f"{bv.distance_au * 149_597_870.7:,.0f} km".replace(",", " ")))
    else:
        rows.append(("Distance", f"{bv.distance_au:.3f} AU ({bv.light_time_s / 60:.1f} light-minutes)"))
    if bv.flattening > 0.003:
        rows.append(("Size", f"{bv.diameter_arcsec:.1f}″ × {bv.polar_diameter_arcsec:.1f}″"))
    else:
        rows.append(("Size", fmt_angle_size(bv.diameter_arcsec)))
    if bv.magnitude is not None and key != "sun":
        rows.append(("Brightness", f"magnitude {bv.magnitude:+.1f}"))
    if key == "moon":
        rows.append(("Phase", f"{moon_phase_name(bv)}, {bv.illuminated * 100:.0f} % lit"))
    elif key != "sun" and bv.illuminated < 0.995:
        rows.append(("Phase", f"{bv.illuminated * 100:.0f} % lit (phase angle {bv.phase_angle:.0f}°)"))
    if key not in ("sun", "moon"):
        side = "evening" if _east_of_sun(bv) else "morning"
        rows.append(("From the Sun", f"{bv.elongation:.0f}° ({side} sky)" if bv.elongation < 170 else
                     f"{bv.elongation:.0f}° (opposite the Sun)"))
    place = None
    if key == "moon":  # (the planets and the Sun move too little to matter: 4 minutes at most, for Mercury)
        from ..lunar.ephemeris import moon_view

        def place(t: datetime) -> tuple[float, float]:
            v = moon_view(t, ctx.site)
            return v.ra, v.dec
    hz = horizon(bv.ra, bv.dec, bv.when, ctx.site, place)
    now = f"{hz.altitude:.0f}° up now" if hz.up else f"below the horizon now ({hz.altitude:.0f}°)"
    if hz.transit_altitude > 0:
        best = f"highest {hz.transit_altitude:.0f}° at {local_hm(hz.transit)}"
        rows.append(("Altitude", f"{now}; {best}"))
    else:
        rows.append(("Altitude", f"{now}; never rises here"))
    # rotation and central meridian
    rows.append(("Rotation", bv.body.rotation + ("; its cloud tops in about 4 days" if key == "venus" else "")))
    if key == "jupiter":
        cm1, cm2, cm3 = bv.extras["cm1"], bv.extras["cm2"], bv.extras["cm3"]
        rows.append(("Central meridian", f"I {cm1:.1f}°, II {cm2:.1f}°, III {cm3:.1f}°"))
        if ctx.grs_l2 is not None:
            prev, nxt = grs_transits(bv, ctx.grs_l2)
            ago = (bv.when - prev).total_seconds() / 60
            when = (f"crossed the central meridian {ago:.0f} min ago" if ago < 50 else
                    f"on the central meridian at {local_hm(nxt)}")
            rows.append(("Great Red Spot", f"System II {ctx.grs_l2:.0f}°: {when}"))
    elif key in ("mars", "saturn", "mercury", "venus", "uranus", "neptune"):
        rows.append(("Central meridian", f"{bv.sub_obs_lon:.1f}°"))
    elif key == "sun":
        rows.append(("Central meridian", f"Carrington L0 {bv.sub_obs_lon:.1f}°, B0 {bv.sub_obs_lat:+.1f}°"))
    elif key == "moon":
        lb = bv.extras.get("libration_l", 0.0)
        bb = bv.extras.get("libration_b", 0.0)
        rows.append(("Libration", f"{lb:+.1f}° in longitude, {bb:+.1f}° in latitude"))
    tilt = bv.sub_obs_lat_c  # the geometric tilt (Saturn: the rings' opening)
    toward = "north pole" if tilt >= 0 else "south pole"
    rows.append(("Axis", f"north pole at position angle {bv.pole_pa:.0f}°; {toward} tipped {abs(tilt):.1f}° "
                         "toward us"))
    if key == "saturn":
        b = bv.extras["ring_b"]
        rows.append(("Rings", f"open {abs(b):.1f}° ({'north' if b >= 0 else 'south'} face)"
                     + ("; nearly edge-on" if abs(b) < 3 else "")))
    if key == "mars":
        ls = bv.extras.get("ls", 0.0)
        season = MARS_SEASONS[int(ls // 90) % 4]
        rows.append(("Season", f"Ls {ls:.0f}°: northern {season}"))
    if key == "jupiter" and ctx.events:
        nxt = [f"{local_hm(e.when)} {e.moon} {e.what}" for e in ctx.events[:4]]
        rows.append(("Moons", "; ".join(nxt)))
    if key == "sun":
        if ctx.sun_regions:
            nums = ", ".join(str(r.number) for r in ctx.sun_regions)
            rows.append(("Sunspot groups", f"{nums} (NOAA, {ctx.sun_regions_date})"))
        if ctx.sun_image_time is not None:
            age = (bv.when - ctx.sun_image_time).total_seconds() / 3600
            rows.append(("Image", f"NASA SDO, {local_hm(ctx.sun_image_time)}"
                                  + (f" ({age:.0f} h old)" if age >= 1.5 else "")))
        else:
            rows.append(("Image", "none yet (plain disk): needs the internet once"))
    # the rotation limit
    blur = blur_allowed(ctx.aperture_mm, ctx.scale_arcsec_px)
    lim = rotation_limit_s(bv, blur)
    if lim is not None:
        rows.append(("Longest capture", f"{fmt_duration(lim)} before rotation blurs {blur:.2f}″"))
    if ctx.jet is not None:
        from ..weather import summary

        rows.append(("Jet stream", summary(ctx.jet, bv.when, local_hm) + " (Open-Meteo)"))
    if ctx.pixel_um and ctx.focal_mm and key not in ("sun", "moon"):
        f_now = ctx.focal_mm / max(ctx.aperture_mm, 1.0)
        lo, hi = 3.5 * ctx.pixel_um, 5.0 * ctx.pixel_um
        rows.append(("Focal ratio", f"f/{f_now:.1f} now; f/{lo:.0f}–{hi:.0f} suits {ctx.pixel_um:g} µm pixels"))
    return rows


def capture_warning(bv: BodyView, ctx: InfoContext) -> str | None:
    """A short warning when the planned capture is longer than the rotation allows, else None."""
    if not ctx.capture_s:
        return None
    lim = rotation_limit_s(bv, blur_allowed(ctx.aperture_mm, ctx.scale_arcsec_px))
    if lim is None or ctx.capture_s <= lim:
        return None
    return (f"The capture ({fmt_duration(ctx.capture_s)}) is longer than {fmt_duration(lim)}: detail will smear. "
            "Shorten it or derotate (WinJUPOS).")


def _east_of_sun(bv: BodyView) -> bool:
    """The body is east of the Sun (an evening object)."""
    from .ephemeris import view as body_view

    sun = body_view("sun", bv.when)
    return math.sin(math.radians(bv.ra - sun.ra)) > 0


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
