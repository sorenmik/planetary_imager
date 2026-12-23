"""Where a planet (or the Sun) is and how it is turned towards us at a given moment.

* Positions: JPL's "Keplerian Elements for Approximate Positions of the Major Planets" (E. M. Standish,
  table 1, valid 1800-2050): heliocentric orbits on the J2000 ecliptic, corrected for light time. A few
  arcminutes for Jupiter and Saturn, better for the others: plenty for how a planet looks, its altitude and
  the time it crosses the meridian.
* Orientation: the IAU axes and prime meridians (catalog.py). From them, and the directions to the observer
  and to the Sun, come the position angle of the axis, the sub-observer and sub-solar points, the phase and
  the central meridian longitude. Vectors are in ICRF (J2000); the sky directions (north, east) are those of
  the equator of date, as a mount shows them.
* Magnitudes: the classic formulas (Explanatory Supplement 1992 / Meeus ch. 41).

The Moon comes from lunar.ephemeris and is wrapped in the same BodyView here. Checked against JPL Horizons
(tests/test_bodies.py).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

import numpy as np

from ..lunar.ephemeris import DELTA_T_S, Site, gmst_hours, julian_day
from .catalog import AU_KM, BODIES, JUPITER_SYSTEM_I, JUPITER_SYSTEM_II, Body

C_KM_S = 299_792.458
SIDEREAL_RATE = 1.00273790935  # sidereal hours per hour
EPS_J2000 = math.radians(23.43928)

# JPL table 1: a (au), e, I (deg), L (deg), long. perihelion (deg), long. node (deg), and their rates per century
_ELEMENTS = {
    "mercury": ((0.38709927, 0.20563593, 7.00497902, 252.25032350, 77.45779628, 48.33076593),
                (0.00000037, 0.00001906, -0.00594749, 149472.67411175, 0.16047689, -0.12534081)),
    "venus": ((0.72333566, 0.00677672, 3.39467605, 181.97909950, 131.60246718, 76.67984255),
              (0.00000390, -0.00004107, -0.00078890, 58517.81538729, 0.00268329, -0.27769418)),
    "earth": ((1.00000261, 0.01671123, -0.00001531, 100.46457166, 102.93768193, 0.0),
              (0.00000562, -0.00004392, -0.01294668, 35999.37244981, 0.32327364, 0.0)),
    "mars": ((1.52371034, 0.09339410, 1.84969142, -4.55343205, -23.94362959, 49.55953891),
             (0.00001847, 0.00007882, -0.00813131, 19140.30268499, 0.44441088, -0.29257343)),
    "jupiter": ((5.20288700, 0.04838624, 1.30439695, 34.39644051, 14.72847983, 100.47390909),
                (-0.00011607, -0.00013253, -0.00183714, 3034.74612775, 0.21252668, 0.20469106)),
    "saturn": ((9.53667594, 0.05386179, 2.48599187, 49.95424423, 92.59887831, 113.66242448),
               (-0.00125060, -0.00050991, 0.00193609, 1222.49362201, -0.41897216, -0.28867794)),
    "uranus": ((19.18916464, 0.04725744, 0.77263783, 313.23810451, 170.95427630, 74.01692503),
               (-0.00196176, -0.00004397, -0.00242939, 428.48202785, 0.40805281, 0.04240589)),
    "neptune": ((30.06992276, 0.00859048, 1.77004347, -55.12002969, 44.96476227, 131.78422574),
                (0.00026291, 0.00005105, 0.00035372, 218.45945325, -0.32241464, -0.00508664)),
}


def _kepler(m: float, e: float) -> float:
    ea = m + e * math.sin(m)
    for _ in range(12):
        d = (ea - e * math.sin(ea) - m) / (1 - e * math.cos(ea))
        ea -= d
        if abs(d) < 1e-12:
            break
    return ea


def heliocentric(key: str, jde: float) -> np.ndarray:
    """Heliocentric position (au) in ICRF (J2000 equator) of a planet, "earth" (the Earth-Moon barycentre)
    or "sun" (the origin)."""
    if key == "sun":
        return np.zeros(3)
    el, rate = _ELEMENTS[key]
    T = (jde - 2451545.0) / 36525.0
    a, e, inc, L, varpi, node = (v + r * T for v, r in zip(el, rate))
    w = math.radians(varpi - node)
    m = math.radians((L - varpi + 180.0) % 360.0 - 180.0)
    ea = _kepler(m, e)
    xp = a * (math.cos(ea) - e)
    yp = a * math.sqrt(1 - e * e) * math.sin(ea)
    om, i = math.radians(node), math.radians(inc)
    cw, sw, co, so, ci, si = math.cos(w), math.sin(w), math.cos(om), math.sin(om), math.cos(i), math.sin(i)
    x = (cw * co - sw * so * ci) * xp + (-sw * co - cw * so * ci) * yp
    y = (cw * so + sw * co * ci) * xp + (-sw * so + cw * co * ci) * yp
    z = (sw * si) * xp + (cw * si) * yp
    ce, se = math.cos(EPS_J2000), math.sin(EPS_J2000)
    return np.array([x, y * ce - z * se, y * se + z * ce])


def precession(jde: float) -> np.ndarray:
    """3x3 matrix: J2000 equatorial vector -> mean equator and equinox of date (Meeus 21.2)."""
    T = (jde - 2451545.0) / 36525.0
    zeta = math.radians((2306.2181 * T + 0.30188 * T * T + 0.017998 * T ** 3) / 3600)
    z = math.radians((2306.2181 * T + 1.09468 * T * T + 0.018203 * T ** 3) / 3600)
    th = math.radians((2004.3109 * T - 0.42665 * T * T - 0.041833 * T ** 3) / 3600)
    # Meeus 21.2: the vector is turned by zeta about z, by theta about y, by z about z (rz below turns a vector
    # counter-clockwise by its angle, ry by -theta about y as Meeus' formulae have it)
    def rz(a):
        return np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])

    ry = np.array([[math.cos(th), 0, -math.sin(th)], [0, 1, 0], [math.sin(th), 0, math.cos(th)]])
    return rz(z) @ ry @ rz(zeta)


def _frame(a: float) -> np.ndarray:
    """Passive rotation about z by a degrees (the frame turns)."""
    c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
    return np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]])


def _frame_x(a: float) -> np.ndarray:
    c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
    return np.array([[1, 0, 0], [0, c, s], [0, -s, c]])


def body_rotation(body: Body, jde_body: float) -> np.ndarray:
    """3x3 matrix ICRF -> the body-fixed frame (x: prime meridian, z: north pole) at the body's time."""
    d = jde_body - 2451545.0
    a0, d0 = body.pole(d / 36525.0)
    return _frame(body.w(d)) @ _frame_x(90.0 - d0) @ _frame(90.0 + a0)


def _radec(v: np.ndarray) -> tuple[float, float]:
    return math.degrees(math.atan2(v[1], v[0])) % 360.0, math.degrees(math.asin(max(-1.0, min(1.0, v[2]))))


def _unit(v: np.ndarray) -> np.ndarray:
    return v / max(float(np.linalg.norm(v)), 1e-300)


@dataclass(frozen=True)
class BodyView:
    """A body as seen at one moment (from the Earth's centre; the Moon from the site).

    to_sky: 3x3 matrix, body-fixed vector -> (east, north, toward the observer) on the sky.
    sun_body: unit vector toward the Sun in the body-fixed frame.
    Longitudes are planetographic: they grow with time at the central meridian (west longitudes for most
    planets, east longitudes for the Sun's Carrington system, the Moon and the backward rotators).
    """
    body: Body
    when: datetime
    ra: float  # degrees, equator of date
    dec: float
    distance_au: float
    sun_distance_au: float
    light_time_s: float
    radius_arcsec: float  # equatorial
    pole_pa: float  # position angle of the north pole, degrees from celestial north through east
    sub_obs_lat: float  # planetographic latitude of the centre of the disk
    sub_obs_lat_c: float  # planetocentric (Saturn: the ring opening)
    sub_obs_lon: float  # central meridian longitude
    sub_sun_lat: float
    sub_sun_lon: float
    phase_angle: float
    illuminated: float
    bright_limb_pa: float
    elongation: float  # angle from the Sun, degrees
    magnitude: float | None
    rotation_deg_day: float  # how fast the central meridian longitude changes (as seen from here)
    to_sky: np.ndarray = field(repr=False)
    sun_body: np.ndarray = field(repr=False)
    extras: dict = field(default_factory=dict)  # body-specific: jupiter cm1/cm2, sun l0/b0, mars ls, ...

    @property
    def flattening(self) -> float:
        return self.body.flattening

    @property
    def diameter_arcsec(self) -> float:
        return 2 * self.radius_arcsec

    @property
    def polar_diameter_arcsec(self) -> float:
        # the apparent polar axis: shortened by the flattening, less so when the pole is tilted toward us
        f = self.flattening
        c = math.cos(math.radians(self.sub_obs_lat_c))
        return self.diameter_arcsec * math.sqrt((1 - f) ** 2 * c * c + (1 - c * c)) if f else self.diameter_arcsec

    def pole_sky(self) -> np.ndarray:
        """(east, north, toward observer) of the north pole, unit length."""
        return self.to_sky[:, 2]

    def km_per_arcsec(self) -> float:
        return self.distance_au * AU_KM / 206264.806


def _magnitude(key: str, r: float, delta: float, i: float, ring_b: float = 0.0) -> float | None:
    lg = 5 * math.log10(r * delta)
    if key == "mercury":
        return -0.42 + lg + 0.0380 * i - 0.000273 * i * i + 0.000002 * i ** 3
    if key == "venus":
        return -4.40 + lg + 0.0009 * i + 0.000239 * i * i - 0.00000065 * i ** 3
    if key == "mars":
        return -1.52 + lg + 0.016 * i
    if key == "jupiter":
        return -9.40 + lg + 0.005 * i
    if key == "saturn":
        sb = math.sin(math.radians(abs(ring_b)))
        return -8.88 + lg + 0.044 * i - 2.60 * sb + 1.25 * sb * sb
    if key == "uranus":
        return -7.19 + lg
    if key == "neptune":
        return -6.87 + lg
    if key == "sun":
        return -26.74 + 5 * math.log10(delta)
    return None


def _geometry(body: Body, jde: float):
    """Light-time corrected geometry: (geocentric unit vector ICRF, distance au, light time s, heliocentric
    position of the body at its time, the Earth's position, the body's time)."""
    earth = heliocentric("earth", jde)
    tau = 0.0
    for _ in range(3):
        p = heliocentric(body.key, jde - tau)
        g = p - earth
        dist = float(np.linalg.norm(g))
        tau = dist * AU_KM / C_KM_S / 86400.0
    return g / dist, dist, tau * 86400.0, p, earth, jde - tau


def _planetographic(body: Body, v_body: np.ndarray) -> tuple[float, float, float]:
    """(planetographic latitude, planetocentric latitude, planetographic longitude) of a body-frame
    direction."""
    lat_c = math.degrees(math.asin(max(-1.0, min(1.0, float(v_body[2])))))
    f = body.flattening
    lat_g = math.degrees(math.atan(math.tan(math.radians(lat_c)) / (1 - f) ** 2)) if abs(lat_c) < 89.999 else lat_c
    lon_e = math.degrees(math.atan2(float(v_body[1]), float(v_body[0])))
    east = (not body.prograde) or body.key in ("sun", "moon")
    lon = lon_e % 360.0 if east else (-lon_e) % 360.0
    return lat_g, lat_c, lon


def _sub_obs_lon(body: Body, jde: float) -> float:
    u, _, _, _, _, jb = _geometry(body, jde)
    return _planetographic(body, body_rotation(body, jb) @ -u)[2]


def view(key: str, when: datetime | None = None, site: Site | None = None) -> BodyView:
    """The body `key` (catalog.BODIES) at `when` (UTC; default now). The site matters for the Moon only."""
    when = when or datetime.now(timezone.utc)
    body = BODIES[key]
    if key == "moon":
        return _moon(when, site)
    jde = julian_day(when) + DELTA_T_S / 86400.0
    u, dist, lt, p, earth, jb = _geometry(body, jde)
    pm = precession(jde)
    ra, dec = _radec(pm @ u)
    zd = pm.T @ np.array([0.0, 0.0, 1.0])  # the celestial pole of date, in J2000 coordinates
    north = _unit(zd - (zd @ u) * u)
    east = np.cross(north, u)
    obs = -u
    rot = body_rotation(body, jb)
    to_sky = np.vstack([east, north, obs]) @ rot.T
    pole = rot.T @ np.array([0.0, 0.0, 1.0])
    pa = math.degrees(math.atan2(east @ pole, north @ pole)) % 360.0
    o_b = rot @ obs
    lat_g, lat_c, lon = _planetographic(body, o_b)
    r_sun = float(np.linalg.norm(p))
    s = -p / r_sun if r_sun > 0 else obs  # the Sun itself: "lit" from the front
    s_b = rot @ s
    slat_g, slat_c, slon = _planetographic(body, s_b)
    cos_i = float(np.clip(obs @ s, -1, 1))
    phase = math.degrees(math.acos(cos_i))
    limb = math.degrees(math.atan2(east @ s, north @ s)) % 360.0 if r_sun > 0 else 0.0
    sun_dir = _unit(-earth)
    elong = math.degrees(math.acos(float(np.clip(u @ sun_dir, -1, 1)))) if key != "sun" else 0.0
    radius = math.degrees(math.asin(min(1.0, body.radius_km / (dist * AU_KM)))) * 3600.0
    dlon = (_sub_obs_lon(body, jde + 1 / 24) - lon + 180.0) % 360.0 - 180.0
    extras: dict = {}
    if key == "jupiter":
        d = jb - 2451545.0
        w3 = body.w(d)
        for name, (w0, rate) in (("cm1", JUPITER_SYSTEM_I), ("cm2", JUPITER_SYSTEM_II)):
            extras[name] = (lon + (w0 + rate * d) - w3) % 360.0
        extras["cm3"] = lon
    elif key == "saturn":
        extras["ring_b"] = lat_c
        extras["ring_b_sun"] = slat_c
    elif key == "mars":
        extras["ls"] = _mars_ls(rot, p, jb)
    elif key == "sun":
        extras["l0"], extras["b0"], extras["p"] = lon, lat_g, pa
    mag = _magnitude(key, r_sun if r_sun > 0 else 1.0, dist, phase, lat_c)
    return BodyView(body, when, ra, dec, dist, r_sun, lt, radius, pa, lat_g, lat_c, lon, slat_g, slon, phase,
                    (1 + cos_i) / 2, limb, elong, mag, dlon * 24.0, to_sky, s_b, extras)


def _mars_ls(rot: np.ndarray, p: np.ndarray, jb: float) -> float:
    """Areocentric longitude of the Sun (Mars' season: 0 = northern spring, 90 summer, 180 autumn, 270 winter)."""
    n_orb = _unit(np.cross(p, heliocentric("mars", jb + 1.0)))
    pole = rot.T @ np.array([0.0, 0.0, 1.0])
    gamma = _unit(np.cross(pole, n_orb))  # Mars' vernal equinox: where the Sun crosses its equator going north
    s = -_unit(p)
    return math.degrees(math.atan2(np.cross(n_orb, gamma) @ s, gamma @ s)) % 360.0


def _moon(when: datetime, site: Site | None) -> BodyView:
    from ..lunar.ephemeris import body_to_sky, moon_view

    v = moon_view(when, site)
    to_sky = body_to_sky(np.eye(3), v.l, v.b, v.p).T  # columns: images of the body axes
    s_b = v.sun_vector()
    dist_au = v.distance_km / AU_KM
    earth = heliocentric("earth", julian_day(when) + DELTA_T_S / 86400.0)
    v2 = moon_view(when + timedelta(hours=1), site)
    dl = (v2.l - v.l + 180.0) % 360.0 - 180.0
    # elongation from the phase: the Sun is far, so elongation ~ 180 - phase angle
    elong = 180.0 - v.phase_angle
    mag = -12.73 + 0.026 * v.phase_angle + 4e-9 * v.phase_angle ** 4  # Allen
    return BodyView(BODIES["moon"], when, v.ra, v.dec, dist_au, float(np.linalg.norm(earth)), dist_au * AU_KM / C_KM_S,
                    v.radius_arcsec, v.p % 360.0, v.b, v.b, v.l % 360.0, v.sun_b, v.sun_l % 360.0, v.phase_angle,
                    v.illuminated, v.bright_limb_pa, elong, mag, dl * 24.0, to_sky, s_b,
                    {"waxing": v.waxing, "libration_l": v.l, "libration_b": v.b, "moon_view": v})


# --------------------------------------------------------------------------- the sky above the site
@dataclass(frozen=True)
class Horizon:
    altitude: float  # degrees, now (no refraction)
    azimuth: float  # degrees from north through east
    transit: datetime  # the nearest meridian crossing (UTC): the object is highest there
    transit_altitude: float
    up: bool  # above the horizon now


def horizon(ra: float, dec: float, when: datetime, site: Site,
            place: Callable[[datetime], tuple[float, float]] | None = None) -> Horizon:
    """Altitude and azimuth now, and the nearest time the object crosses the meridian (south for the north).

    place(time) -> (ra, dec): for an object that moves among the stars. The Moon moves by half a degree an hour, so
    from where it is now its meridian crossing would come out up to half an hour wrong, and its altitude there 3°."""
    ha = math.radians(_hour_angle(ra, when, site) * 15.0)
    phi, d = math.radians(site.latitude), math.radians(dec)
    sa = math.sin(phi) * math.sin(d) + math.cos(phi) * math.cos(d) * math.cos(ha)
    alt = math.degrees(math.asin(max(-1.0, min(1.0, sa))))
    az = math.degrees(math.atan2(-math.cos(d) * math.sin(ha),
                                 math.sin(d) * math.cos(phi) - math.cos(d) * math.sin(phi) * math.cos(ha))) % 360.0
    transit = when - timedelta(hours=math.degrees(ha) / 15.0 / SIDEREAL_RATE)
    for _ in range(3 if place is not None else 0):  # (each round leaves 4 % of the Moon's error: under a second)
        ra, dec = place(transit)
        transit -= timedelta(hours=_hour_angle(ra, transit, site) / SIDEREAL_RATE)
    return Horizon(alt, az, transit, 90.0 - abs(site.latitude - dec), alt > 0)


def _hour_angle(ra: float, when: datetime, site: Site) -> float:
    """Sidereal hours since the object crossed the meridian (-12 to 12)."""
    return (gmst_hours(julian_day(when)) + (site.longitude - ra) / 15.0 + 12.0) % 24.0 - 12.0
