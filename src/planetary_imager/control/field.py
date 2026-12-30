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
from dataclasses import dataclass

import numpy as np

MOUNT_TYPES = {"eq": "Equatorial", "altaz": "Alt-az"}
SIDEREAL = 1.0027379  # sidereal seconds in a second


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
    return wrap180(b - a) / (2 * dh) * SIDEREAL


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


def manual_px_to_sky(north_angle_deg: float, mirrored: bool) -> np.ndarray:
    """Unit-scale image px -> sky (east, north) when the camera's orientation is set by hand: north at
    `north_angle_deg` clockwise from up on the image, east 90° counter-clockwise from it (as on the sky seen
    directly), or clockwise when a diagonal or another mirror flips the image."""
    th = math.radians(north_angle_deg)
    north = np.array([math.sin(th), -math.cos(th)])  # image x right, y down
    east = np.array([-north[1], north[0]]) if mirrored else np.array([north[1], -north[0]])
    return np.linalg.inv(np.column_stack([east, north]))


def north_angle_of(px_to_sky: np.ndarray) -> float:
    """North's angle on the image, degrees clockwise from up (the inverse of manual_px_to_sky)."""
    north = np.linalg.inv(px_to_sky)[:, 1]
    return math.degrees(math.atan2(north[0], -north[1])) % 360.0


def is_mirrored(px_to_sky: np.ndarray) -> bool:
    """The image is mirrored against the sky seen directly (north up, east left has det > 0)."""
    return float(np.linalg.det(px_to_sky)) < 0


@dataclass(frozen=True)
class Orientation:
    """How the sky lay on the picture at one moment."""

    px_to_sky: np.ndarray  # image px -> sky (east, north); its scale does not matter
    source: str  # "plate solve" (the Moon's) | "calibration" (lock-on) | "by hand" | "assumed" (nobody told)
    t: float  # when (UTC seconds, the computer's clock); 0: ever since the mount was connected


def north_lines(o: Orientation, sky: SkyAngle | None, first: float, last: float) -> dict[str, str]:
    """Where north was in a recorded file, for its .txt; first, last: the times of its first and last frame (the
    computer's clock). NorthAtEnd_deg is left out when nobody knows whether the sky turned meanwhile. TurnedOver_s: a
    meridian flip came so many seconds after the first frame."""
    lines = {} if sky is None else {"MountType": sky.mount_type}
    lines |= {"NorthFrom": o.source, "Mirrored": str(is_mirrored(o.px_to_sky))}
    then, at_first, at_last = (sky.at(t) if sky is not None else None for t in (o.t, first, last))
    known = None not in (then, at_first, at_last)
    on_sensor = np.linalg.inv(o.px_to_sky)

    def north(turned_deg: float) -> str:
        return f"{round(north_angle_of(np.linalg.inv(rotate_sky(on_sensor, turned_deg))), 2) % 360:.2f}"

    lines["NorthAtStart_deg"] = north(at_first - then if known else 0.0)
    if known or sky is not None and sky.mount_type == "eq":  # (its camera turns with the sky, whatever it answers)
        lines["NorthAtEnd_deg"] = north(at_last - then if known else 0.0)
    turned = sky.turned_over(first, last) if sky is not None else None
    if turned is not None:
        lines["TurnedOver_s"] = f"{turned - first:.1f}"
    return lines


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
        self._read_t = 0.0  # when these were read (time.time())
        #: equatorial: (since when, UTC seconds; the angle), a new one each time the telescope was found on the other side
        self._sides: list[tuple[float, float]] = []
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

    def at(self, t: float) -> float | None:
        """The angle at another time (UTC seconds, the computer's clock), the telescope following the object it is on now.
        Equatorial: on the side of the pier where it was then, as far as it was asked (before that: where it was first)."""
        now = self.read()
        if now is None:
            return None
        if self.mount_type == "eq":
            sides = self._sides
            return next((angle for since, angle in reversed(sides) if since <= t), sides[0][1]) if sides else now
        return parallactic_angle(self.hour_angle_h + (t - self._read_t) * SIDEREAL / 3600, self.dec_deg, self.latitude_used)

    def turned_over(self, first: float, last: float) -> float | None:
        """When the telescope went to the other side of the pier between these two times (a meridian flip); None: it did not,
        or the mount does not tell."""
        if self.mount_type != "eq":
            return None
        return next((since for since, _ in self._sides[1:] if first < since <= last), None)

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
                angle = 180.0 if side == "W" else 0.0
                if not self._sides or self._sides[-1][1] != angle:
                    self._sides = [*self._sides, (time.time(), angle)]  # (a new list: others read it meanwhile)
                return angle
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
        self.hour_angle_h, self._read_t = (lst - ra + 12.0) % 24.0 - 12.0, time.time()
        # (never 0: in the zenith no turn in azimuth moves the object)
        self.cos_alt = max(0.1, math.cos(math.radians(altitude(self.hour_angle_h, dec, lat))))
        return parallactic_angle(self.hour_angle_h, dec, lat)

    def _meridian(self) -> str | None:
        lst = self.mount.get_sidereal_time()
        if lst is None:
            return None
        ra, _ = self.mount.get_radec()
        return "west" if (lst - ra) % 24.0 < 12.0 else "east"
