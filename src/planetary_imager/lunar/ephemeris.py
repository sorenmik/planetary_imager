"""Where the Moon is, how it is turned towards us and where the Sun shines on it.

Meeus, "Astronomical Algorithms" (2nd ed.): the Moon from ch. 47 (main terms of ELP-2000/82, about
10" in longitude), the Sun from ch. 25, nutation from ch. 22 (main terms), the librations and the
position angle of the Moon's axis from ch. 53, the topocentric place from ch. 40. Time is UT; the
difference to dynamical time (about 70 s) moves the Moon by 35" and is added as a constant.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np

MOON_RADIUS_KM = 1737.4
EARTH_RADIUS_KM = 6378.14
AU_KM = 149_597_870.7
DELTA_T_S = 70.0  # TT - UT, seconds (69 s in 2025, slowly growing)

# Meeus table 47.A: D, M, M', F, longitude (1e-6 deg), distance (1e-3 km)
_LR = [
    (0, 0, 1, 0, 6288774, -20905355), (2, 0, -1, 0, 1274027, -3699111), (2, 0, 0, 0, 658314, -2955968),
    (0, 0, 2, 0, 213618, -569925), (0, 1, 0, 0, -185116, 48888), (0, 0, 0, 2, -114332, -3149),
    (2, 0, -2, 0, 58793, 246158), (2, -1, -1, 0, 57066, -152138), (2, 0, 1, 0, 53322, -170733),
    (2, -1, 0, 0, 45758, -204586), (0, 1, -1, 0, -40923, -129620), (1, 0, 0, 0, -34720, 108743),
    (0, 1, 1, 0, -30383, 104755), (2, 0, 0, -2, 15327, 10321), (0, 0, 1, 2, -12528, 0),
    (0, 0, 1, -2, 10980, 79661), (4, 0, -1, 0, 10675, -34782), (0, 0, 3, 0, 10034, -23210),
    (4, 0, -2, 0, 8548, -21636), (2, 1, -1, 0, -7888, 24208), (2, 1, 0, 0, -6766, 30824),
    (1, 0, -1, 0, -5163, -8379), (1, 1, 0, 0, 4987, -16675), (2, -1, 1, 0, 4036, -12831),
    (2, 0, 2, 0, 3994, -10445), (4, 0, 0, 0, 3861, -11650), (2, 0, -3, 0, 3665, 14403),
    (0, 1, -2, 0, -2689, -7003), (2, 0, -1, 2, -2602, 0), (2, -1, -2, 0, 2390, 10056),
    (1, 0, 1, 0, -2348, 6322), (2, -2, 0, 0, 2236, -9884), (0, 1, 2, 0, -2120, 5751),
    (0, 2, 0, 0, -2069, 0), (2, -2, -1, 0, 2048, -4950), (2, 0, 1, -2, -1773, 4130),
    (2, 0, 0, 2, -1595, 0), (4, -1, -1, 0, 1215, -3958), (0, 0, 2, 2, -1110, 0),
    (3, 0, -1, 0, -892, 3258), (2, 1, 1, 0, -810, 2616), (4, -1, -2, 0, 759, -1897),
    (0, 2, -1, 0, -713, -2117), (2, 2, -1, 0, -700, 2354), (2, 1, -2, 0, 691, 0),
    (2, -1, 0, -2, 596, 0), (4, 0, 1, 0, 549, -1423), (0, 0, 4, 0, 537, -1117),
    (4, -1, 0, 0, 520, -1571), (1, 0, -2, 0, -487, -1739), (2, 1, 0, -2, -399, 0),
    (0, 0, 2, -2, -381, -4421), (1, 1, 1, 0, 351, 0), (3, 0, -2, 0, -340, 0),
    (4, 0, -3, 0, 330, 0), (2, -1, 2, 0, 327, 0), (0, 2, 1, 0, -323, 1165),
    (1, 1, -1, 0, 299, 0), (2, 0, 3, 0, 294, 0), (2, 0, -1, -2, 0, 8752),
]
# Meeus table 47.B: D, M, M', F, latitude (1e-6 deg)
_B = [
    (0, 0, 0, 1, 5128122), (0, 0, 1, 1, 280602), (0, 0, 1, -1, 277693), (2, 0, 0, -1, 173237),
    (2, 0, -1, 1, 55413), (2, 0, -1, -1, 46271), (2, 0, 0, 1, 32573), (0, 0, 2, 1, 17198),
    (2, 0, 1, -1, 9266), (0, 0, 2, -1, 8822), (2, -1, 0, -1, 8216), (2, 0, -2, -1, 4324),
    (2, 0, 1, 1, 4200), (2, 1, 0, -1, -3359), (2, -1, -1, 1, 2463), (2, -1, 0, 1, 2211),
    (2, -1, -1, -1, 2065), (0, 1, -1, -1, -1870), (4, 0, -1, -1, 1828), (0, 1, 0, 1, -1794),
    (0, 0, 0, 3, -1749), (0, 1, -1, 1, -1565), (1, 0, 0, 1, -1491), (0, 1, 1, 1, -1475),
    (0, 1, 1, -1, -1410), (0, 1, 0, -1, -1344), (1, 0, 0, -1, -1335), (0, 0, 3, 1, 1107),
    (4, 0, 0, -1, 1021), (4, 0, -1, 1, 833), (0, 0, 1, -3, 777), (4, 0, -2, 1, 671),
    (2, 0, 0, -3, 607), (2, 0, 2, -1, 596), (2, -1, 1, -1, 491), (2, 0, -2, 1, -451),
    (0, 0, 3, -1, 439), (2, 0, 2, 1, 422), (2, 0, -3, -1, 421), (2, 1, -1, 1, -366),
    (2, 1, 0, 1, -351), (4, 0, 0, 1, 331), (2, -1, 1, 1, 315), (2, -2, 0, -1, 302),
    (0, 0, 1, 3, -283), (2, 1, 1, -1, -229), (1, 1, 0, -1, 223), (1, 1, 0, 1, 223),
    (0, 1, -2, -1, -220), (2, 1, -1, -1, -220), (1, 0, 1, 1, -185), (2, -1, -2, -1, 181),
    (0, 1, 2, 1, -177), (4, 0, -2, -1, 176), (4, -1, -1, -1, 166), (1, 0, 1, -1, -164),
    (4, 0, 1, -1, 132), (1, 0, -1, -1, -119), (4, -1, 0, -1, 115), (2, -2, 0, 1, 107),
]

_I = math.radians(1.54242)  # inclination of the Moon's equator to the ecliptic


def julian_day(t: datetime) -> float:
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.timestamp() / 86400.0 + 2440587.5


def gmst_hours(jd_ut: float) -> float:
    """Greenwich mean sidereal time, hours (Meeus 12.4)."""
    d = jd_ut - 2451545.0
    t = d / 36525.0
    g = 280.46061837 + 360.98564736629 * d + 0.000387933 * t * t - t ** 3 / 38710000.0
    return (g % 360.0) / 15.0


def _wrap(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


@dataclass(frozen=True)
class _Fund:
    T: float
    Lp: float  # mean longitude of the Moon (deg)
    D: float  # mean elongation
    M: float  # Sun's mean anomaly
    Mp: float  # Moon's mean anomaly
    F: float  # argument of latitude
    Om: float  # longitude of the ascending node
    E: float


def _fundamentals(jde: float) -> _Fund:
    T = (jde - 2451545.0) / 36525.0
    Lp = 218.3164477 + 481267.88123421 * T - 0.0015786 * T * T + T ** 3 / 538841 - T ** 4 / 65194000
    D = 297.8501921 + 445267.1114034 * T - 0.0018819 * T * T + T ** 3 / 545868 - T ** 4 / 113065000
    M = 357.5291092 + 35999.0502909 * T - 0.0001536 * T * T + T ** 3 / 24490000
    Mp = 134.9633964 + 477198.8675055 * T + 0.0087414 * T * T + T ** 3 / 69699 - T ** 4 / 14712000
    F = 93.2720950 + 483202.0175233 * T - 0.0036539 * T * T - T ** 3 / 3526000 + T ** 4 / 863310000
    Om = 125.0445479 - 1934.1362891 * T + 0.0020754 * T * T + T ** 3 / 467441 - T ** 4 / 60616000
    E = 1 - 0.002516 * T - 0.0000074 * T * T
    return _Fund(T, Lp % 360, D % 360, M % 360, Mp % 360, F % 360, Om % 360, E)


def _nutation(f: _Fund) -> tuple[float, float]:
    """(nutation in longitude, true obliquity), degrees (Meeus ch. 22, main terms: 0.5")."""
    T = f.T
    L = math.radians(280.4665 + 36000.7698 * T)
    Lp = math.radians(f.Lp)
    Om = math.radians(f.Om)
    dpsi = (-17.20 * math.sin(Om) - 1.32 * math.sin(2 * L) - 0.23 * math.sin(2 * Lp) + 0.21 * math.sin(2 * Om)) / 3600
    deps = (9.20 * math.cos(Om) + 0.57 * math.cos(2 * L) + 0.10 * math.cos(2 * Lp) - 0.09 * math.cos(2 * Om)) / 3600
    eps0 = 23.4392911 - (46.8150 * T + 0.00059 * T * T - 0.001813 * T ** 3) / 3600
    return dpsi, eps0 + deps


def moon_geocentric(f: _Fund) -> tuple[float, float, float]:
    """Apparent geocentric ecliptic longitude, latitude (deg, without nutation) and distance (km)."""
    D, M, Mp, F = (math.radians(v) for v in (f.D, f.M, f.Mp, f.F))
    sl = sr = sb = 0.0
    for d, m, mp, ff, cl, cr in _LR:
        arg = d * D + m * M + mp * Mp + ff * F
        e = f.E ** abs(m)
        sl += cl * e * math.sin(arg)
        sr += cr * e * math.cos(arg)
    for d, m, mp, ff, cb in _B:
        sb += cb * f.E ** abs(m) * math.sin(d * D + m * M + mp * Mp + ff * F)
    T = f.T
    A1 = math.radians(119.75 + 131.849 * T)
    A2 = math.radians(53.09 + 479264.290 * T)
    A3 = math.radians(313.45 + 481266.484 * T)
    Lp = math.radians(f.Lp)
    sl += 3958 * math.sin(A1) + 1962 * math.sin(Lp - F) + 318 * math.sin(A2)
    sb += (-2235 * math.sin(Lp) + 382 * math.sin(A3) + 175 * math.sin(A1 - F) + 175 * math.sin(A1 + F)
           + 127 * math.sin(Lp - Mp) - 115 * math.sin(Lp + Mp))
    lon = f.Lp + sl / 1e6
    lat = sb / 1e6
    dist = 385000.56 + sr / 1000
    return lon % 360, lat, dist


def sun_geocentric(f: _Fund) -> tuple[float, float]:
    """Geometric ecliptic longitude of the Sun (deg, mean equinox of date) and its distance (km)."""
    T = f.T
    L0 = 280.46646 + 36000.76983 * T + 0.0003032 * T * T
    M = math.radians(357.52911 + 35999.05029 * T - 0.0001537 * T * T)
    C = ((1.914602 - 0.004817 * T - 0.000014 * T * T) * math.sin(M) + (0.019993 - 0.000101 * T) * math.sin(2 * M)
         + 0.000289 * math.sin(3 * M))
    e = 0.016708634 - 0.000042037 * T - 0.0000001267 * T * T
    nu = M + math.radians(C)
    R = 1.000001018 * (1 - e * e) / (1 + e * math.cos(nu))
    return (L0 + C) % 360, R * AU_KM


def _ecl_to_eq(lon: float, lat: float, eps: float) -> tuple[float, float]:
    lo, la, e = math.radians(lon), math.radians(lat), math.radians(eps)
    ra = math.atan2(math.sin(lo) * math.cos(e) - math.tan(la) * math.sin(e), math.cos(lo))
    dec = math.asin(math.sin(la) * math.cos(e) + math.cos(la) * math.sin(e) * math.sin(lo))
    return math.degrees(ra) % 360, math.degrees(dec)


def _eq_to_ecl(ra: float, dec: float, eps: float) -> tuple[float, float]:
    a, d, e = math.radians(ra), math.radians(dec), math.radians(eps)
    lon = math.atan2(math.sin(a) * math.cos(e) + math.tan(d) * math.sin(e), math.cos(a))
    lat = math.asin(math.sin(d) * math.cos(e) - math.cos(d) * math.sin(e) * math.sin(a))
    return math.degrees(lon) % 360, math.degrees(lat)


@dataclass(frozen=True)
class Site:
    latitude: float  # degrees, north positive
    longitude: float  # degrees, east positive
    height_m: float = 0.0


@dataclass(frozen=True)
class MoonView:
    """The Moon as seen at one moment from one place.

    l, b: selenographic longitude / latitude of the point facing the observer (total libration).
    p: position angle of the Moon's north pole, degrees from celestial north through east.
    sun_l, sun_b: the point where the Sun is overhead. radius_arcsec: apparent radius."""
    when: datetime
    l: float
    b: float
    p: float
    sun_l: float
    sun_b: float
    radius_arcsec: float
    distance_km: float
    ra: float  # apparent place of the Moon's centre, degrees
    dec: float
    phase_angle: float  # Sun-Moon-observer, degrees
    illuminated: float
    bright_limb_pa: float  # position angle of the bright limb's midpoint
    topocentric: bool
    waxing: bool = True  # the Moon east of the Sun (evening sky)

    @property
    def km_per_arcsec(self) -> float:
        return self.distance_km / 206264.806

    @property
    def nearness(self) -> float:
        """The Moon's radius over its distance (~1/221): how much nearer than its centre the point facing us is."""
        return MOON_RADIUS_KM / self.distance_km

    def observer_vector(self) -> np.ndarray:
        """Unit vector to the observer in the Moon's body frame (x: 0°/0°, y: 90° E, z: north pole)."""
        return selen_vector(self.b, self.l)

    def sun_vector(self) -> np.ndarray:
        return selen_vector(self.sun_b, self.sun_l)


def selen_vector(lat_deg, lon_deg) -> np.ndarray:
    la, lo = np.radians(lat_deg), np.radians(lon_deg)
    return np.stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)], axis=-1)


def _libration(lam: float, beta: float, f: _Fund, dpsi: float) -> tuple[float, float, float, float]:
    """Total libration (l, b) for a body seen at ecliptic (lam, beta) of date, plus A and rho/sigma terms.
    Returns l, b (deg), and the physical-libration quantities needed for the position angle."""
    W = math.radians(lam - dpsi - f.Om)
    bt = math.radians(beta)
    A = math.atan2(math.sin(W) * math.cos(bt) * math.cos(_I) - math.sin(bt) * math.sin(_I),
                   math.cos(W) * math.cos(bt))
    lp = _wrap(math.degrees(A) - f.F)
    bp = math.degrees(math.asin(-math.sin(W) * math.cos(bt) * math.sin(_I) - math.sin(bt) * math.cos(_I)))
    rho, sigma, tau = _physical(f)
    lpp = -tau + (rho * math.cos(A) + sigma * math.sin(A)) * math.tan(math.radians(bp))
    bpp = sigma * math.cos(A) - rho * math.sin(A)
    return _wrap(lp + lpp), bp + bpp, rho, sigma


def _physical(f: _Fund) -> tuple[float, float, float]:
    """Physical libration terms rho, sigma, tau (deg), Meeus 53."""
    D, M, Mp, F, Om = (math.radians(v) for v in (f.D, f.M, f.Mp, f.F, f.Om))
    K1 = math.radians(119.75 + 131.849 * f.T)
    K2 = math.radians(72.56 + 20.186 * f.T)
    E = f.E
    rho = (-0.02752 * math.cos(Mp) - 0.02245 * math.sin(F) + 0.00684 * math.cos(Mp - 2 * F)
           - 0.00293 * math.cos(2 * F) - 0.00085 * math.cos(2 * F - 2 * D) - 0.00054 * math.cos(Mp - 2 * D)
           - 0.00020 * math.sin(Mp + F) - 0.00020 * math.cos(Mp + 2 * F) - 0.00020 * math.cos(Mp - F)
           + 0.00014 * math.cos(Mp + 2 * F - 2 * D))
    sigma = (-0.02816 * math.sin(Mp) + 0.02244 * math.cos(F) - 0.00682 * math.sin(Mp - 2 * F)
             - 0.00279 * math.sin(2 * F) - 0.00083 * math.sin(2 * F - 2 * D) + 0.00069 * math.sin(Mp - 2 * D)
             + 0.00040 * math.cos(Mp + F) - 0.00025 * math.sin(2 * Mp) - 0.00023 * math.sin(Mp + 2 * F)
             + 0.00020 * math.cos(Mp - F) + 0.00019 * math.sin(Mp - F) + 0.00013 * math.sin(Mp + 2 * F - 2 * D)
             - 0.00010 * math.cos(Mp - 3 * F))
    tau = (0.02520 * E * math.sin(M) + 0.00473 * math.sin(2 * Mp - 2 * F) - 0.00467 * math.sin(Mp)
           + 0.00396 * math.sin(K1) + 0.00276 * math.sin(2 * Mp - 2 * D) + 0.00196 * math.sin(Om)
           - 0.00183 * math.cos(Mp - F) + 0.00115 * math.sin(Mp - 2 * D) - 0.00096 * math.sin(Mp - D)
           + 0.00046 * math.sin(2 * F - 2 * D) - 0.00039 * math.sin(Mp - F) - 0.00032 * math.sin(Mp - M - D)
           + 0.00027 * math.sin(2 * Mp - M - 2 * D) + 0.00023 * math.sin(K2) - 0.00014 * math.sin(2 * D)
           + 0.00014 * math.cos(2 * Mp - 2 * F) - 0.00012 * math.sin(Mp - 2 * F) - 0.00012 * math.sin(2 * Mp)
           + 0.00011 * math.sin(2 * Mp - 2 * M - 2 * D))
    return rho, sigma, tau


def _topocentric(ra: float, dec: float, dist_km: float, jd_ut: float, site: Site) -> tuple[float, float, float]:
    """Topocentric RA, Dec (deg) and distance (km), Meeus ch. 40 (rigorous vector form)."""
    phi = math.radians(site.latitude)
    u = math.atan(0.99664719 * math.tan(phi))
    h = site.height_m / 6378140.0
    rs = 0.99664719 * math.sin(u) + h * math.sin(phi)  # rho sin phi'
    rc = math.cos(u) + h * math.cos(phi)  # rho cos phi'
    lst = math.radians(gmst_hours(jd_ut) * 15.0 + site.longitude)
    a, d = math.radians(ra), math.radians(dec)
    x = dist_km * math.cos(d) * math.cos(a) - EARTH_RADIUS_KM * rc * math.cos(lst)
    y = dist_km * math.cos(d) * math.sin(a) - EARTH_RADIUS_KM * rc * math.sin(lst)
    z = dist_km * math.sin(d) - EARTH_RADIUS_KM * rs
    r = math.sqrt(x * x + y * y + z * z)
    return math.degrees(math.atan2(y, x)) % 360, math.degrees(math.asin(z / r)), r


def moon_view(when: datetime | None = None, site: Site | None = None) -> MoonView:
    """The Moon at `when` (UT; default now) as seen from `site` (None: from the Earth's centre)."""
    when = when or datetime.now(timezone.utc)
    jd = julian_day(when)
    f = _fundamentals(jd + DELTA_T_S / 86400.0)
    dpsi, eps = _nutation(f)
    lam, beta, dist = moon_geocentric(f)
    lam_app = lam + dpsi
    ra, dec = _ecl_to_eq(lam_app, beta, eps)
    if site is not None:
        ra, dec, dist = _topocentric(ra, dec, dist, jd, site)
        lam_app, beta = _eq_to_ecl(ra, dec, eps)  # topocentric librations: the same formulas from here
    l, b, rho, sigma = _libration(lam_app, beta, f, dpsi)
    # position angle of the axis (Meeus 53)
    V = math.radians(f.Om + dpsi) + math.radians(sigma) / math.sin(_I)
    X = math.sin(_I + math.radians(rho)) * math.sin(V)
    Y = (math.sin(_I + math.radians(rho)) * math.cos(V) * math.cos(math.radians(eps))
         - math.cos(_I + math.radians(rho)) * math.sin(math.radians(eps)))
    om = math.atan2(X, Y)
    p = math.degrees(math.asin(max(-1.0, min(1.0, math.hypot(X, Y) * math.cos(math.radians(ra) - om)
                                             / math.cos(math.radians(b))))))
    # the Sun: selenographic position of the subsolar point (Meeus 53, heliocentric longitude/latitude)
    lsun, rsun = sun_geocentric(f)
    lsun_app = lsun - 0.00569 - 0.00478 * math.sin(math.radians(f.Om))
    lam_h = lsun_app + 180 + dist / rsun * 57.296 * math.cos(math.radians(beta)) * math.sin(math.radians(lsun_app - lam_app))
    beta_h = dist / rsun * beta
    sl, sb, _, _ = _libration(lam_h, beta_h, f, dpsi)
    # phase: angle Sun-Moon-observer, from the body-frame vectors
    obs, sun = selen_vector(b, l), selen_vector(sb, sl)
    i = math.degrees(math.acos(float(np.clip(obs @ sun, -1, 1))))
    k = (1 + math.cos(math.radians(i))) / 2
    # bright limb: direction of the Sun projected on the sky, from the view geometry
    se, sn, _ = body_to_sky(sun[None, :], l, b, p)[0]
    chi = math.degrees(math.atan2(se, sn)) % 360
    radius = math.degrees(math.asin(MOON_RADIUS_KM / dist)) * 3600
    waxing = math.sin(math.radians(lam_app - lsun_app)) > 0
    return MoonView(when, l, b, p, _wrap(sl), sb, radius, dist, ra, dec, i, k, chi, site is not None, waxing)


# --------------------------------------------------------------------------- view geometry
def body_to_sky(v: np.ndarray, l: float, b: float, p: float) -> np.ndarray:
    """Body-frame unit vectors (..., 3) -> (east, north, toward observer) in units of the Moon's radius.
    East / north are on the sky (east to the left in a north-up view)."""
    lr, br, pr = math.radians(l), math.radians(b), math.radians(p)
    # rotate so the sub-observer point is at +z: x' toward increasing selenographic longitude, y' to the
    # Moon's north, z' toward the observer
    cl, sl = math.cos(lr), math.sin(lr)
    xr = v[..., 0] * cl + v[..., 1] * sl  # component toward lon = l
    yr = -v[..., 0] * sl + v[..., 1] * cl  # toward lon = l + 90
    z = v[..., 2]
    xp = yr
    yp = math.cos(br) * z - math.sin(br) * xr
    zp = math.sin(br) * z + math.cos(br) * xr
    # increasing selenographic longitude points to the sky's west; the pole is at position angle p
    cp, sp = math.cos(pr), math.sin(pr)
    east = -xp * cp + yp * sp
    north = xp * sp + yp * cp
    return np.stack([east, north, zp], axis=-1)


def sky_to_body(east: np.ndarray, north: np.ndarray, l: float, b: float, p: float, k: float = 0.0
                ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Sky offsets (in units of the Moon's radius) -> selenographic (lat, lon) in degrees and a mask of
    points on the disk. k: MoonView.nearness (0: seen from infinitely far away)."""
    pr, lr, br = math.radians(p), math.radians(l), math.radians(b)
    cp, sp = math.cos(pr), math.sin(pr)
    xp = -east * cp + north * sp
    yp = east * sp + north * cp
    on = xp * xp + yp * yp < 1.0
    xp, yp, zp = near_to_far(xp, yp, k)
    lat = np.degrees(np.arcsin(np.clip(yp * math.cos(br) + zp * math.sin(br), -1, 1)))
    lon = np.degrees(lr + np.arctan2(xp, zp * math.cos(br) - yp * math.sin(br)))
    lon = (lon + 180.0) % 360.0 - 180.0
    return lat, lon, on


# The Moon is near enough that what lies in the middle of the disk, up to 1738 km nearer than its centre, looks
# larger than what lies at the limb: seen as if from infinitely far away, places in between are up to 2.5" off.
# x, y: offsets from the Moon's centre on the sky in units of its apparent radius (so 1 at the limb); X, Y, Z: the
# point of the surface in units of the Moon's radius, Z toward the observer. k: MoonView.nearness.
def near_to_far(x: np.ndarray, y: np.ndarray, k: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(X, Y, Z) of what is seen at (x, y) on the disk (outside it: nothing that means anything)."""
    q2 = x * x + y * y
    w = np.sqrt(np.maximum(1.0 - q2, 0.0))  # where the line of sight meets the globe, from its closest point
    c = np.sqrt(np.maximum(1.0 - k * k * q2, 0.0))  # (its angle to the line to the centre: 0.99999 at least)
    f = c - k * w
    return x * f, y * f, w * c + k * q2


def far_to_near(x: np.ndarray, y: np.ndarray, z: np.ndarray, k: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(x, y) on the sky of the surface point (X, Y, Z), and whether it faces us: near_to_far() the other way."""
    f = 1.0 / np.sqrt((1.0 - k * z) ** 2 + k * k * (x * x + y * y))
    return x * f, y * f, z > k


def view_with_lighting(view: MoonView, illuminated: float, bright_limb_pa: float) -> MoonView:
    """The same view with the Sun moved so the disk shows this lit fraction, bright limb at this position
    angle (for practising and tests)."""
    k = min(1.0, max(0.0, illuminated))
    i = math.acos(2 * k - 1)
    chi = math.radians(bright_limb_pa)
    s_sky = np.array([math.sin(i) * math.sin(chi), math.sin(i) * math.cos(chi), math.cos(i)])
    # invert body_to_sky for one vector: build the 3x3 matrix from the basis vectors
    basis = body_to_sky(np.eye(3), view.l, view.b, view.p)  # rows: images of x, y, z
    v = basis @ s_sky  # orthonormal: the inverse is the transpose
    sb = math.degrees(math.asin(max(-1.0, min(1.0, float(v[2])))))
    sl = math.degrees(math.atan2(float(v[1]), float(v[0])))
    from dataclasses import replace

    return replace(view, sun_l=sl, sun_b=sb, phase_angle=math.degrees(i), illuminated=k,
                   bright_limb_pa=bright_limb_pa % 360)
