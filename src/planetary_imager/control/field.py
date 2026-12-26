"""Field rotation: how far the sky has turned on the sensor since a calibration was made.

A calibration (lock-on axes, mosaic orientation) is a snapshot of where the sky's east and north point on
the sensor. It stays valid as long as the sky keeps its angle against the camera:

* Equatorial mount: the camera turns with the RA axis, so the angle stays put. Only a meridian flip
  changes it: the telescope goes to the other side of the pier and the camera is upside down (180°).
  Some mounts (Sky-Watcher, Meade) do not say on which side it is. Then ``SkyAngle.meridian`` tells on which side
  of the meridian the object is: a mount normally looks at the eastern sky from one side of the pier and at the
  western sky from the other, so a calibration made on the other side of the meridian is not to be trusted.
* Alt-az mount: the camera stays level with the horizon while the sky turns around the object
  (field rotation). The sky's angle against the camera is the parallactic angle: the position angle
  of the zenith, seen from the object.

``SkyAngle.read()`` gives that angle (degrees) from the mount's state. Matrices whose columns are sky
directions (east, north) on the sensor are brought up to date with ``rotate_sky(X, now - then)``.
GoTos are in sky directions on both mount types, guide pulses are not always. After a flip some mounts and drivers go on
turning the Dec motor the same way for "north" (``SkyAngle.dec_follows`` says which kind this one is), and an OnStep in
alt-az mode turns its axes: N is up and E is down in azimuth (``SkyAngle.axis_pulses``). Calibration.for_pulses follows both.
"""
from __future__ import annotations

import math
import threading
import time

import numpy as np

MOUNT_TYPES = {"eq": "Equatorial", "altaz": "Alt-az"}


def parallactic_angle(ha_h: float, dec_deg: float, lat_deg: float) -> float:
    """Position angle of the zenith seen from the object (degrees, north through east).
    0 on the meridian, positive west of it (hour angle > 0)."""
    h, d, p = math.radians(ha_h * 15.0), math.radians(dec_deg), math.radians(lat_deg)
    return math.degrees(math.atan2(math.sin(h), math.tan(p) * math.cos(d) - math.sin(d) * math.cos(h)))


def altitude(ha_h: float, dec_deg: float, lat_deg: float) -> float:
    """How high the object stands, degrees."""
    h, d, p = math.radians(ha_h * 15.0), math.radians(dec_deg), math.radians(lat_deg)
    return math.degrees(math.asin(max(-1.0, min(1.0, math.sin(p) * math.sin(d) + math.cos(p) * math.cos(d) * math.cos(h)))))


def field_rotation_rate(ha_h: float, dec_deg: float, lat_deg: float) -> float:
    """How fast the field turns on an alt-az mount, degrees per hour (numerical, sidereal hours)."""
    dh = 1 / 60
    a = parallactic_angle(ha_h - dh, dec_deg, lat_deg)
    b = parallactic_angle(ha_h + dh, dec_deg, lat_deg)
    return wrap180(b - a) / (2 * dh) * 1.0027379


def wrap180(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


def sky_turn(delta_deg: float) -> np.ndarray:
    """T(delta): turns sky (east, north) coordinates into those of a sky rotated by delta in position
    angle. If X maps sky directions onto the sensor at one time, X @ T(delta) does so after the sky has
    turned by delta against the camera."""
    t = math.radians(delta_deg)
    c, s = math.cos(t), math.sin(t)
    return np.array([[c, -s], [s, c]])


def rotate_sky(x: np.ndarray, delta_deg: float) -> np.ndarray:
    """Columns of x are what the sky's east and north do on the sensor; update them for a sky that has
    turned by delta_deg against the camera since."""
    return np.asarray(x, float) @ sky_turn(delta_deg)


def sensor_turn(east: np.ndarray, north: np.ndarray, delta_deg: float) -> np.ndarray:
    """2x2 sensor matrix K: where a sensor offset p (from the rotation centre) taken before the sky turned
    by delta_deg is found afterwards (K @ p). east / north: the sky directions on the sensor before."""
    e = np.column_stack([east, north]).astype(float)
    return e @ sky_turn(delta_deg) @ np.linalg.inv(e)


class SkyAngle:
    """Reads the sky's angle against the camera from the mount (degrees; only differences matter).

    Equatorial: 0, or 180 on the west side of the pier. Alt-az: the parallactic angle, from the mount's
    sidereal time, RA / Dec and site latitude (``latitude_deg`` when the mount does not report one).
    None when the mount cannot tell (then nothing is compensated).

    The answers are kept for max_age_s. The window has them asked for in the background sooner than that
    (refresh), so that it never waits for a slow mount itself."""

    def __init__(self, mount, mount_type: str = "eq", latitude_deg: float = 56.0, max_age_s: float = 2.0) -> None:
        self.mount, self.mount_type, self.latitude_deg = mount, mount_type, latitude_deg
        self.max_age_s = max_age_s
        self._lock = threading.Lock()
        self._cache: tuple[float, float | None] | None = None
        self.pier_side: str | None = None
        self.meridian: str | None = None  # "east" / "west": where the object is, if the pier side is not told
        #: Mount.dec_follows_sky, or what was learned about this mount
        self.dec_follows: bool | None = getattr(mount, "dec_follows_sky", None)
        self.hour_angle_h: float | None = None
        self.dec_deg: float | None = None
        self.latitude_used: float | None = None
        #: turning in azimuth moves the telescope this much less on the sky (alt-az; the last known)
        self.cos_alt = 1.0

    @property
    def axis_pulses(self) -> bool:
        """Guide pulses turn the axes of this alt-az mount (Mount.pulses_turn_axes)."""
        return self.mount_type == "altaz" and getattr(self.mount, "pulses_turn_axes", False)

    def invalidate(self) -> None:
        self._cache = None

    def read(self) -> float | None:
        return self._within(self.max_age_s)

    def refresh(self) -> None:
        """Ask again if the answers are getting old (for a background thread)."""
        self._within(0.4 * self.max_age_s)

    def _within(self, age_s: float) -> float | None:
        c = self._cache
        if c is None or time.monotonic() - c[0] >= age_s:
            with self._lock:  # (one asks; who comes meanwhile waits for that answer)
                c = self._cache
                if c is None or time.monotonic() - c[0] >= age_s:
                    try:
                        v = self._read()
                    except Exception:  # noqa: BLE001 - a mount that cannot answer just means "no compensation"
                        v = None
                    self._cache = c = (time.monotonic(), v)
        return c[1]

    def _read(self) -> float | None:
        m = self.mount
        if self.mount_type == "eq":
            side = m.get_pier_side()
            self.pier_side = side
            if side is not None:
                self.meridian = None
                return 180.0 if side == "W" else 0.0
            self.meridian = self._meridian()
            return None
        self.pier_side = self.meridian = None
        lst = m.get_sidereal_time()
        if lst is None:
            return None
        ra, dec = m.get_radec()
        self.dec_deg = dec
        lat = m.get_latitude()
        lat = self.latitude_deg if lat is None else lat
        self.latitude_used = lat
        self.hour_angle_h = (lst - ra + 12.0) % 24.0 - 12.0
        # (never 0: in the zenith no turn in azimuth moves the object)
        self.cos_alt = max(0.1, math.cos(math.radians(altitude(self.hour_angle_h, dec, lat))))
        return parallactic_angle(self.hour_angle_h, dec, lat)

    def _meridian(self) -> str | None:
        lst = self.mount.get_sidereal_time()
        if lst is None:
            return None
        ra, _ = self.mount.get_radec()
        return "west" if (lst - ra) % 24.0 < 12.0 else "east"
