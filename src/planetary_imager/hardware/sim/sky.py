"""SimSky: the single shared world model behind SimCamera and SimMount.

Sky frame: x = east (on-sky arcsec), y = north. Sensor frame: u right, v down (unbinned px,
origin at sensor centre). The camera is rotated by ``camera_angle_deg`` against the sky (equatorial:
against north on the east side of the pier; alt-az: against the vertical, while the sky turns by the
parallactic angle).
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import cv2
import numpy as np

from ...bodies import ephemeris as body_ephemeris
from ...bodies import moons as body_moons
from ...bodies import sun_data
from ...bodies.info import GRS_DEFAULT, grs_longitude
from ...bodies.render import MOON_COLOUR
from ...control.field import parallactic_angle
from ...imaging.moon import MoonPhase
from ...lunar import maps as lunar_maps
from ...lunar.ephemeris import MoonView, Site, moon_view, view_with_lighting
from ..camera import CameraInfo, Roi
from .scenes import BODIES, Scene, body_scene, moon, real_moon, star

if TYPE_CHECKING:
    from .mount import SimMount

QE_BGR = np.array([0.52, 1.0, 0.92], np.float32)  # ~neutral at ZWO default WB (R52/B95)
#: a mono sensor (no colour filter): every pixel collects the blue, green and red light, so it gets about three
#: times the signal of a colour sensor's green pixel
QE_MONO = np.array([0.80, 1.05, 0.95], np.float32)
BAYER_SITES = ((0, 0), (0, 1), (1, 0), (1, 1))  # (row, column) of the four letters of a Bayer pattern
SITE_MIN_SIGMA = 1.6  # blur (px) from which a quarter-size grid per Bayer site loses nothing (see _render_sites)


@dataclass(frozen=True)
class _SensorSettings:
    """What the exposure, gain, offset and bit depth do to the electrons of a pixel."""

    adu_per_e: float  # output numbers per electron
    read_noise: float  # electrons
    zero: float  # the offset, in output numbers
    top: float  # full scale, in output numbers
    dtype: type
    exp_s: float = field(compare=False)  # (empty sky looks the same at every exposure: see _sky_noise)

    @classmethod
    def of(cls, info: CameraInfo, exposure_us: int, gain: int, offset: int, bit_depth: int) -> _SensorSettings:
        out = 1 / 2 ** (info.bit_depth - 8) if bit_depth == 8 else 2 ** (16 - info.bit_depth)  # sensor ADU -> output
        electrons_per_adu = 3.2 * 10 ** (-gain / 200.0)
        return cls(adu_per_e=out / electrons_per_adu, read_noise=2.2 - 0.8 * min(1.0, gain / 300),
                   zero=offset * 4.0 * out, top=(2**info.bit_depth - 1) * out,
                   dtype=np.uint8 if bit_depth == 8 else np.uint16, exp_s=exposure_us * 1e-6)


def _white_balance(colour: str, wb_r: int, wb_b: int) -> float:
    return wb_r / 50.0 if colour == "R" else wb_b / 50.0 if colour == "B" else 1.0


@dataclass(frozen=True)
class SimFilter:
    """A filter in front of the simulated camera. The scenes have blue, green and red light only, so the infrared
    filters pass a dimmer copy of the red (the sensor is less sensitive there). Seeing is better at longer
    wavelengths (FWHM about wavelength^-0.2)."""
    bgr: tuple[float, float, float]  # how much of the scene's blue, green and red light gets through
    seeing: float = 1.0  # times the seeing FWHM
    text: str = ""


FILTERS: dict[str, SimFilter] = {
    "None": SimFilter((1.0, 1.0, 1.0), text="no filter"),
    "L": SimFilter((0.97, 0.97, 0.97), text="luminance (UV/IR cut)"),
    "R": SimFilter((0.0, 0.04, 0.95), 0.97, "red"),
    "G": SimFilter((0.05, 0.92, 0.05), text="green"),
    "B": SimFilter((0.92, 0.05, 0.0), 1.05, "blue"),
    "IR": SimFilter((0.0, 0.0, 0.45), 0.92, "infrared pass (685 nm and longer)"),
    "CH4": SimFilter((0.0, 0.0, 0.03), 0.90, "methane band (889 nm, narrow: very dim)"),
}


#: what can be over the front of the simulated telescope
FRONTS = {"open": "Nothing", "cloth": "A lit white cloth", "lid": "The lid"}
CLOTH_FLUX = 6.0e5  # electrons a second and (unbinned) pixel, of the lit cloth


@dataclass
class Optics:
    focal_mm: float = 2500.0  # what the Setup tab says (focal length times the Barlow)
    # how far the real Barlow factor is from that, in percent: the real focal length is longer by this much
    # (the image scale finer). To try measuring the scale (Setup tab) without a telescope
    barlow_error_pct: float = 0.0
    aperture_mm: float = 254.0
    seeing_fwhm: float = 1.5  # arcsec
    # how fast the seeing changes (the correlation time of the image motion and of the blur): about 5 ms under
    # a fast jet stream, 20-50 ms on a calm night. An exposure longer than this averages it: the motion during
    # the exposure smears the frame, and the lucky moments are diluted
    seeing_tau_s: float = 0.04
    focus_pos: float = 0.0  # the "focus knob"
    best_focus: float = 137.0  # hidden best position
    defocus_arcsec_per_step: float = 0.012  # blur sigma growth
    adc_dispersion: float = 1.2  # arcsec B-R separation (residual after ADC)
    adc_angle_deg: float = 90.0  # direction of B relative to R in sensor frame (90 = down)
    collimation_error: float = 0.0  # 0..0.3 (fraction of donut radius the secondary shadow is off)
    # sensor-frame direction of the error: to this side the secondary's shadow is off in a defocused star, and the flare
    # of anything in focus points to the other. (Coma of the size C throws the light of the zone r of the mirror 2 C r^2
    # to the flare's side: the ring's outer edge goes further that way than the shadow, inside and outside of focus)
    collimation_angle_deg: float = 30.0
    # hidden truth of the three secondary screws: sensor-frame direction in which one clockwise turn moves
    # the collimation error, and how far (fraction of the donut radius per turn). The app has to learn these.
    screw_angles_deg: tuple = (100.0, 220.0, 340.0)
    screw_gain_per_turn: float = 0.30
    # tilting the secondary also moves the image (as in a real SCT, you re-centre after each adjustment):
    # sensor-frame arcsec per turn, along the screw's direction
    screw_shift_arcsec_per_turn: float = 60.0
    camera_angle_deg: float = 23.0
    drift_ra: float = 0.08  # extra target drift vs mount, arcsec/s on sky (polar misalignment etc.)
    drift_dec: float = -0.05
    pe_amplitude: float = 3.0  # periodic error amplitude arcsec (RA)
    pe_period_s: float = 480.0
    # the simulated mount's GoTo: top speed at 100 % slew speed, and how fast it speeds up and slows down
    # (a real mount takes a second or two even for a small move)
    goto_deg_s: float = 2.0
    goto_accel_deg_s2: float = 0.5
    filter: str = "None"  # the filter in front of the camera (a key of FILTERS)
    clouds_pct: float = 0.0  # how much of the light clouds take away (0: a clear sky)
    front: str = "open"  # what is over the front of the telescope: a key of FRONTS
    dust: bool = False  # dust on the sensor window, and corners darker than the middle (what a flat takes out)

    @property
    def filt(self) -> SimFilter:
        return FILTERS.get(self.filter, FILTERS["None"])

    @property
    def through(self) -> tuple[float, float, float]:
        """How much of the scene's blue, green and red light reaches the camera: what clouds and filter let through."""
        clear = 1.0 - min(100.0, max(0.0, self.clouds_pct)) / 100.0
        return tuple(clear * t for t in self.filt.bgr)


def _dust(w: int, h: int) -> np.ndarray:
    """How much light reaches each pixel of a sensor: less towards the corners, and round shadows of dust (rings, as the
    telescope's secondary mirror throws them)."""
    y, x = np.mgrid[-1:1:h * 1j, -1:1:w * 1j].astype(np.float32)
    out = 1.0 - 0.15 * (x * x + y * y)
    rng = np.random.default_rng(11)
    for _ in range(max(6, w * h // 60_000)):
        r, depth = float(rng.uniform(9, 28)), float(rng.uniform(0.08, 0.25))
        cx, cy = rng.uniform(0, w), rng.uniform(0, h)
        x0, x1 = int(max(0, cx - 2 * r)), int(min(w, cx + 2 * r))
        y0, y1 = int(max(0, cy - 2 * r)), int(min(h, cy + 2 * r))
        yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        d = np.hypot(xx - cx, yy - cy)
        ring = np.clip(r - d, 0, 1) * np.clip(d - 0.35 * r, 0, 1)
        out[y0:y1, x0:x1] *= 1 - depth * cv2.GaussianBlur(ring, (0, 0), 1.5)
    return out


def fast_blur(img: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur that stays fast for large sigma (downscale-blur-upscale)."""
    if sigma < 0.3:
        return img
    if sigma <= 4:
        return cv2.GaussianBlur(img, (0, 0), sigma)
    f = sigma / 2.0
    h, w = img.shape[:2]
    small = cv2.resize(img, (max(2, int(w / f)), max(2, int(h / f))), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), 1.8)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def shift_img(img: np.ndarray, dx: float, dy: float) -> np.ndarray:
    m = np.float32([[1, 0, dx], [0, 1, dy]])
    return cv2.warpAffine(img, m, (img.shape[1], img.shape[0]), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)


@dataclass
class _Seeing:
    tilt: np.ndarray = field(default_factory=lambda: np.zeros(2))
    fwhm: float = 1.5
    log_blur: float = 0.0  # the blur's deviation (log), correlated over seeing_tau_s
    last_t: float = 0.0


LOG_BLUR_SD = 0.25  # spread of the frame-to-frame blur (log): lucky and unlucky moments


def kept_by_mean(exposure_s: float, tau_s: float) -> float:
    """Of a stationary random motion with correlation time tau (Ornstein-Uhlenbeck), the share of its
    variance left in its average over an exposure: 1 for a short exposure, about 2 tau / T for a long one. The
    rest (1 minus this) is the smear within the exposure."""
    x = exposure_s / max(1e-6, tau_s)
    if x < 1e-4:
        return 1.0
    return 2.0 / x * (1.0 - (1.0 - math.exp(-x)) / x)


class SimSky:
    TARGET_RA0 = 5.5  # hours
    TARGET_DEC0 = 21.0  # degrees
    MOON_RATE = 0.55  # arcsec/s eastward relative to stars

    def __init__(self, scene: str = "jupiter", seed: int = 1, clock=time.monotonic) -> None:
        self.optics = Optics()
        self.clock = clock
        self.rng = np.random.default_rng(seed)
        self._noise_bank: np.ndarray | None = None  # standard normal values, drawn once (see _noise)
        self._sky_banks: dict = {}  # empty sky as recorded with the latest camera settings: see _sky_noise
        self._planes_cache: tuple | None = None  # (scene image, its B, G, R planes): see _scene_planes
        self._dust_cache: tuple | None = None  # (sensor size, how much light reaches each pixel): see _dust
        self._lock = threading.RLock()
        self._seeing = _Seeing()
        self.mount: SimMount | None = None
        self.t0 = clock()
        # how far the drift had moved the object (arcsec) when its speed was last changed, that speed ("/s), and when
        self._drift = np.zeros(2), (0.0, 0.0), self.t0
        self.scene_name = scene
        self._scene: Scene | None = None
        self._scene_key: tuple | None = None
        # the planets and the Sun turn: drawn again in a thread when they look different (False: drawn once)
        self.live_scenes = True
        self.grs = GRS_DEFAULT  # Jupiter's Great Red Spot: (System II longitude, on date, drift per month)
        self._body_build: threading.Thread | None = None
        self._body_check = 0.0
        # Moon scene: phase at now() (real time + time_offset); a number = this lit fraction (bright limb as then)
        self.moon_lit_override: float | None = None
        self.moon_limb_pa_override: float | None = None  # bright-limb position angle (tests); None = tonight's
        self.time_offset = timedelta(0)  # simulated date/time = real time + offset (the Moon is always up)
        # the simulated mount and site
        self.mount_type = "eq"  # "eq" | "altaz"
        self.latitude = 56.0  # degrees
        self.longitude = 10.0  # degrees east (for the sidereal time of the simulated date/time)
        self.pier_side = "E"  # German equatorial: "E" | "W" (flip() swaps it)
        self.manual_offset = np.zeros(2)  # pointing nudge when no mount (arcsec E,N)
        self.collimation_shift = np.zeros(2)  # image shift from secondary-screw turns (sensor-frame arcsec u,v)

    # -- scene -----------------------------------------------------------
    @property
    def scene(self) -> Scene:
        if self.scene_name == "moon" and self._scene is not None:
            t = time.monotonic()
            if t - getattr(self, "_stale_check", 0.0) > 5.0:  # the real Moon turns and its light moves slowly
                self._stale_check = t
                if self._scene_stale():
                    self._scene = None
        if self._scene is None or self._scene.name != self.scene_name:
            if self.scene_name == "moon":
                self._scene = self._moon_scene()
            elif self.scene_name in BODIES:
                key, inputs = self._body_inputs()
                self._scene, self._scene_key = body_scene(*inputs), key
            else:
                self._scene = star()
        elif self.scene_name in BODIES and self.live_scenes:
            self._refresh_body()
        return self._scene

    # -- the planets and the Sun, as at the simulated moment ------------------
    def body_view(self):
        """The simulated planet (or the Sun) as seen now (bodies.ephemeris.BodyView), None for other scenes."""
        if self.scene_name not in BODIES:
            return None
        return body_ephemeris.view(self.scene_name, self.now(), self.site())

    def _body_inputs(self) -> tuple[tuple, tuple]:
        """(key, body_scene arguments) now. The key is rounded so the scene (a second or so to draw) is drawn
        again only when it looks different: Jupiter and Mars turn half a degree in a minute or two."""
        bv = self.body_view()
        sats = body_moons.satellites(bv)
        grs = grs_longitude(bv.when, *self.grs)
        sun = sun_data.source().get() if bv.body.key == "sun" else None
        step = {"jupiter": 0.5, "mars": 0.5, "sun": 0.05}.get(bv.body.key, 2.0)
        key = (bv.body.key, round(bv.sub_obs_lon / step), round(bv.sub_obs_lat / 0.2), round(bv.pole_pa / 0.2),
               round(bv.sub_sun_lon), round(bv.sub_sun_lat / 0.5), round(math.log(bv.radius_arcsec) / 0.005),
               round(grs), None if sun is None else sun.image_time,
               tuple((s.name, round(s.pos[0] / 0.05), round(s.pos[1] / 0.05), s.visible,
                      None if s.shadow is None else (round(s.shadow[0] / 0.05), round(s.shadow[1] / 0.05)))
                     for s in sats))
        return key, (bv, sats, grs, sun)

    def _refresh_body(self) -> None:
        """Every couple of seconds: draw the planet again in a thread if it has turned (the old one is shown
        until the new one is ready)."""
        t = time.monotonic()
        if t - self._body_check < 2.0 or (self._body_build is not None and self._body_build.is_alive()):
            return
        self._body_check = t
        key, inputs = self._body_inputs()
        if key == self._scene_key:
            return
        old = self._scene

        def build() -> None:
            sc = body_scene(*inputs)
            with self._lock:
                if self._scene is old:  # (else another date or object was chosen meanwhile, and is drawn already)
                    self._scene, self._scene_key = sc, key

        self._body_build = threading.Thread(target=build, name="sim-scene", daemon=True)
        self._body_build.start()

    def _moon_scene(self) -> Scene:
        maps = lunar_maps.get()
        if maps is not None:  # the real Moon of the simulated moment
            v = self.moon_view()
            self._scene_key = self._view_key(v)
            return real_moon(v, maps)
        p = self.moon_phase()  # (the maps are not downloaded yet: the made-up Moon)
        key = (round(p.illuminated * 50) / 50, round(p.bright_limb_pa_deg / 5) * 5, round(p.diameter_arcsec / 10) * 10)
        self._scene_key = key
        return moon(*key)

    @staticmethod
    def _view_key(v: MoonView) -> tuple:
        # rounded, so the scene (about a second to build) is reused while the view hardly changes
        return ("real", round(v.l / 0.2), round(v.b / 0.2), round(v.p / 0.2), round(v.sun_l / 0.25),
                round(v.sun_b / 0.25), round(v.radius_arcsec / 4))

    def site(self) -> Site:
        return Site(self.latitude, self.longitude)

    def moon_view(self) -> MoonView:
        """The Moon as the simulated observer sees it now (at the simulated time; lighting override applied)."""
        now = self.now()
        cached = getattr(self, "_view_cache", None)
        if cached is not None and cached[0] == (now.replace(microsecond=0), self.latitude, self.longitude,
                                                self.moon_lit_override, self.moon_limb_pa_override):
            return cached[1]
        v = moon_view(now, self.site())
        if self.moon_lit_override is not None:
            pa = v.bright_limb_pa if self.moon_limb_pa_override is None else self.moon_limb_pa_override
            v = view_with_lighting(v, self.moon_lit_override, pa)
        self._view_cache = ((now.replace(microsecond=0), self.latitude, self.longitude, self.moon_lit_override,
                             self.moon_limb_pa_override), v)
        return v

    def _scene_stale(self) -> bool:
        """The real Moon has turned or the light has moved on enough to draw it again."""
        if self.scene_name != "moon" or self._scene is None or self._scene_key is None:
            return False
        if self._scene_key[0] != "real":
            return lunar_maps.get() is not None
        return self._view_key(self.moon_view()) != self._scene_key

    def now(self) -> datetime:
        """The simulated date and time (UTC). It runs on from the moment that was set."""
        return datetime.now(timezone.utc) + self.time_offset

    def set_time(self, when: datetime | None) -> None:
        """Simulate this date and time (None: the real time). The Moon's phase, the planets' turn, moons and
        sizes follow."""
        with self._lock:
            if when is not None and when.tzinfo is None:
                when = when.astimezone()  # naive = local time
            self.time_offset = timedelta(0) if when is None else when - datetime.now(timezone.utc)
            if self.scene_name == "moon" or self.scene_name in BODIES:
                self._scene = None

    def sidereal_time(self) -> float:
        """Local sidereal time (hours) at the simulated date/time and the simulated longitude."""
        d = (self.now() - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400.0
        return (18.697374558 + 24.06570982441908 * d + self.longitude / 15.0) % 24.0

    def hour_angle(self, t: float | None = None) -> float:
        """Hour angle of the target, hours (-12..12; negative east of the meridian)."""
        return (self.sidereal_time() - self.target_radec(t)[0] + 12.0) % 24.0 - 12.0

    def field_angle(self, t: float | None = None) -> float:
        """How far the sky is turned against the camera, degrees: equatorial 0 (180 after a meridian flip);
        alt-az the parallactic angle."""
        if self.mount_type == "altaz":
            return parallactic_angle(self.hour_angle(t), self.target_radec(t)[1], self.latitude)
        return 180.0 if self.pier_side == "W" else 0.0

    def flip(self) -> None:
        """Meridian flip (equatorial): the telescope goes to the other side of the pier, the camera turns 180°."""
        with self._lock:
            self.pier_side = "W" if self.pier_side == "E" else "E"

    def moon_phase(self) -> MoonPhase:
        """The phase the simulated Moon shows (at the simulated time, or the override)."""
        v = self.moon_view()
        return MoonPhase(v.illuminated, v.phase_angle, v.bright_limb_pa, 2 * v.radius_arcsec, v.waxing)

    def set_moon_lit(self, lit: float | None, limb_pa_deg: float | None = None) -> None:
        with self._lock:
            self.moon_lit_override = lit
            self.moon_limb_pa_override = limb_pa_deg
            if self.scene_name == "moon":
                self._scene = None

    def set_scene(self, name: str) -> None:
        with self._lock:
            self.scene_name = name
            self._scene = None
            self.t0 = self.clock()
            self._drift = np.zeros(2), (0.0, 0.0), self.t0
            if self.mount is not None:
                self.mount.reset_to(*self.target_radec())

    def turn_screw(self, index: int, turns: float) -> None:
        """Simulated secondary screw: + = clockwise seen from the front of the telescope."""
        o = self.optics
        with self._lock:
            ca = math.radians(o.collimation_angle_deg)
            sa = math.radians(o.screw_angles_deg[index])
            ex = o.collimation_error * math.cos(ca) + turns * o.screw_gain_per_turn * math.cos(sa)
            ey = o.collimation_error * math.sin(ca) + turns * o.screw_gain_per_turn * math.sin(sa)
            o.collimation_error = min(0.3, math.hypot(ex, ey))
            if o.collimation_error > 1e-9:
                o.collimation_angle_deg = math.degrees(math.atan2(ey, ex)) % 360
            self.collimation_shift += turns * o.screw_shift_arcsec_per_turn * np.array([math.cos(sa), math.sin(sa)])

    # -- kinematics ----------------------------------------------------
    def target_radec(self, t: float | None = None) -> tuple[float, float]:
        t = self.clock() if t is None else t
        cosd = math.cos(math.radians(self.TARGET_DEC0))
        east, north = self._drifted(t)
        if self.scene_name == "moon":
            east += self.MOON_RATE * (t - self.t0)
        return float(self.TARGET_RA0 + east / cosd / 54000.0), float(self.TARGET_DEC0 + north / 3600.0)

    def _drifted(self, t: float) -> np.ndarray:
        """How far the simulated tracking error has moved the object, arcsec. Another speed counts from when it is set: the
        object must not jump to where that speed would have brought it since the start. (Without the lock: that is taken
        while a picture is drawn, and the window asks here too.)"""
        gone, speed, since = self._drift
        now = self.optics.drift_ra, self.optics.drift_dec
        if now != speed:
            gone, speed, since = self._drift = gone + np.array(speed) * (t - since), now, t
        return gone + np.array(speed) * (t - since)

    def pointing(self, t: float | None = None) -> np.ndarray:
        """Telescope pointing minus target position, on-sky arcsec (east, north)."""
        t = self.clock() if t is None else t
        tra, tdec = self.target_radec(t)
        if self.mount is not None:
            mra, mdec = self.mount.true_radec(t)
            pe = self.optics.pe_amplitude * math.sin(2 * math.pi * (t - self.t0) / self.optics.pe_period_s)
        else:
            mra, mdec = self.TARGET_RA0, self.TARGET_DEC0
            pe = 0.0
        dra = ((mra - tra + 12) % 24 - 12) * 54000.0 * math.cos(math.radians(tdec))
        ddec = (mdec - tdec) * 3600.0
        # the secondary-screw image shift is in the sensor frame: rotate it to the sky (object moves by +shift)
        coll = self._sensor_rotation() @ self.collimation_shift
        return np.array([dra + pe, ddec]) + self.manual_offset - coll

    # -- geometry helpers -------------------------------------------------
    def pixel_scale(self, info: CameraInfo) -> float:
        """The real arcsec per (unbinned) px: at the real focal length, the Barlow's error included."""
        return 206.265 * info.pixel_um / (self.optics.focal_mm * (1 + self.optics.barlow_error_pct / 100))

    def _sensor_rotation(self) -> np.ndarray:
        """Unit-scale rotation/flip: sensor-frame direction -> sky (east, north)."""
        th = math.radians(self.optics.camera_angle_deg)
        c, s = math.cos(th), math.sin(th)
        base = np.array([[c, -s], [-s, -c]])
        # the sky turned by q against the camera: sky->sensor becomes M @ T(q), so sensor->sky T(-q) @ M^-1
        q = math.radians(self.field_angle())
        cq, sq = math.cos(q), math.sin(q)
        return np.array([[cq, sq], [-sq, cq]]) @ base

    def sensor_to_sky_matrix(self, info: CameraInfo) -> np.ndarray:
        """2x2 matrix: unbinned sensor offset (du, dv) -> sky offset (east, north) arcsec."""
        return self.pixel_scale(info) * self._sensor_rotation()

    def object_sensor_pos(self, info: CameraInfo, t: float | None = None) -> np.ndarray:
        """Where the target centre lands on the sensor (unbinned px, from sensor origin)."""
        m = self.sensor_to_sky_matrix(info)
        d = np.linalg.solve(m, -self.pointing(t))
        return d + np.array([info.max_width / 2, info.max_height / 2])

    # -- seeing --------------------------------------------------------------
    def tilt_sigma(self) -> float:
        """Image motion per axis (arcsec rms) of the simulated seeing: Kolmogorov's for this aperture (the
        seeing monitor, imaging.seeing, reads the seeing back from it)."""
        from ...imaging.seeing import motion_from_seeing

        return motion_from_seeing(max(0.05, self.optics.seeing_fwhm), self.optics.aperture_mm / 1000)

    def _step_seeing(self, t: float, exposure_s: float = 0.0) -> float:
        """Move the seeing on to time t; the extra blur (sigma, arcsec) that the motion during an exposure of
        exposure_s adds. The blur of the frame (s.fwhm) is averaged over the exposure in the same way."""
        s = self._seeing
        tau = max(1e-4, self.optics.seeing_tau_s)
        dt = max(1e-4, t - s.last_t) if s.last_t else 1.0
        a = math.exp(-dt / tau)
        sig = self.tilt_sigma()
        s.tilt = a * s.tilt + math.sqrt(1 - a * a) * sig * self.rng.standard_normal(2)
        s.log_blur = a * s.log_blur + math.sqrt(1 - a * a) * LOG_BLUR_SD * float(self.rng.standard_normal())
        kept = kept_by_mean(exposure_s, tau)
        s.fwhm = self.optics.seeing_fwhm * float(np.clip(math.exp(-0.25 + s.log_blur * math.sqrt(kept)), 0.4, 2.0))
        s.last_t = t
        return sig * math.sqrt(max(0.0, 1.0 - kept))

    # -- rendering -------------------------------------------------------------
    def render(self, info: CameraInfo, roi: Roi, exposure_us: int, gain: int, offset: int,
               wb_r: int, wb_b: int, bit_depth: int) -> np.ndarray:
        """Render a raw frame (a Bayer mosaic, or mono when info.bayer is None; uint8 or uint16)."""
        with self._lock:
            t = self.clock()
            smear = self._step_seeing(t, exposure_us * 1e-6)
            o = self.optics
            b = roi.bin
            ps = self.pixel_scale(info)
            scb = ps * b  # arcsec per binned pixel
            tilt = self._seeing.tilt.copy()
            p = self.pointing(t) + tilt
            sigma_seeing = math.hypot(self._seeing.fwhm * self.optics.filt.seeing / 2.355, smear)
            defocus = o.defocus_arcsec_per_step * abs(o.focus_pos - o.best_focus)
            if o.front != "open":  # (no sky, no object)
                light = np.full((roi.h, roi.w), 1.0 if o.front == "cloth" else 0.0, np.float32)
                planes = [light] * 3 if info.bayer else [self._mono([light] * 3)]
                return self._expose(info, self._through_dust(planes, info, roi), CLOTH_FLUX * b * b, roi, exposure_us, gain,
                                    offset, wb_r, wb_b, bit_depth)
            scene = self.scene

            m_sky = self.sensor_to_sky_matrix(info) / ps  # unit-scale rotation/flip
            ou = b * roi.x + b / 2 - info.max_width / 2
            ov = b * roi.y + b / 2 - info.max_height / 2
            ang = math.radians(o.adc_angle_deg)
            disp_px = o.adc_dispersion / scb
            # per channel sensor-frame shift (B +d/2, G 0, R -d/2)
            shifts = {0: 0.5 * disp_px, 1: 0.0, 2: -0.5 * disp_px}

            # (the colours stay three separate 2-D planes throughout, and every constant is applied in
            # _expose as one number per Bayer site: whole-frame passes over a 3-colour float image were
            # most of the time of a frame)
            if scene.is_point:
                planes = self._render_star(info, roi, scb, p, sigma_seeing, defocus, shifts, ang)
                if not info.bayer:
                    planes = [self._mono(planes)]
                scale = star().flux
            else:
                ss = scene.arcsec_per_px
                sh, sw = scene.image.shape[:2]
                wc, hc = (sw - 1) / 2, (sh - 1) / 2
                # sky = p + ps * m_sky @ (b*[u,v] + [ou,ov]); scene = [wc + e/ss, hc - n/ss]
                a = ps / ss * np.array([[1, 0], [0, -1]]) @ m_sky
                lin = a * b
                tr = np.array([wc + p[0] / ss, hc - p[1] / ss]) + a @ np.array([ou, ov])
                src = self._scene_planes(scene)
                sigma_px = math.hypot(sigma_seeing, defocus) / scb
                if info.bayer and sigma_px >= SITE_MIN_SIGMA and not o.dust:
                    return self._render_sites(info, scene, src, lin, tr, shifts, ang, sigma_px, roi, scb, p,
                                              scene.flux * (b * b), exposure_us, gain, offset, wb_r, wb_b, bit_depth)
                planes = []
                for ch in range(3):
                    sh_px = shifts[ch]
                    du, dv = sh_px * math.cos(ang), sh_px * math.sin(ang)
                    trc = tr - lin @ np.array([du, dv])
                    mat = np.hstack([lin, trc[:, None]]).astype(np.float32)
                    planes.append(cv2.warpAffine(src[ch], mat, (roi.w, roi.h),
                                                 flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                                                 borderMode=cv2.BORDER_CONSTANT, borderValue=0))
                if scene.points:
                    self._render_points(planes, scene, info, roi, scb, p, shifts, ang)
                if not info.bayer:  # (added up first, there is only one picture to blur)
                    planes = [self._mono(planes)]
                planes = [self._blurred(c, sigma_px, scb) for c in planes]
                scale = scene.flux * (b * b)
            planes = self._through_dust(planes, info, roi)
            return self._expose(info, planes, scale, roi, exposure_us, gain, offset, wb_r, wb_b, bit_depth)

    def _through_dust(self, planes: list, info: CameraInfo, roi: Roi) -> list:
        """The light that is left behind the dust and in the darker corners. They stay where they are on the sensor."""
        if not self.optics.dust:
            return planes
        size = info.max_width, info.max_height
        if self._dust_cache is None or self._dust_cache[0] != size:
            self._dust_cache = size, _dust(*size)
        b = roi.bin
        through = self._dust_cache[1][roi.y * b:(roi.y + roi.h) * b:b, roi.x * b:(roi.x + roi.w) * b:b]
        return [cv2.multiply(p, through.copy()) for p in planes]

    def _mono(self, planes) -> np.ndarray:
        """What a mono sensor collects of the three colours, through the filter in front of it."""
        e = np.zeros(planes[0].shape, np.float32)
        for plane, qe, trans in zip(planes, QE_MONO, self.optics.through):
            if qe * trans > 0:
                cv2.scaleAdd(plane, float(qe * trans), e, dst=e)
        return e

    def _flare_px(self, sigma_px: float, scb: float) -> float:
        """How far the flare (coma) of a collimation error is shifted, in binned pixels."""
        o = self.optics
        return (0.8 + 2 * o.collimation_error) / scb + sigma_px if o.collimation_error > 0 else 0.0

    def _blurred(self, img: np.ndarray, sigma_px: float, scb: float, step: int = 1) -> np.ndarray:
        """The picture through the seeing, the focus and the collimation (its error adds a flare to the opposite side).
        step: the image has every step-th pixel only."""
        o = self.optics
        img = fast_blur(img, sigma_px / step)
        if o.collimation_error > 0:
            k = min(0.6, 3.0 * o.collimation_error)
            ca = math.radians(o.collimation_angle_deg)
            L = self._flare_px(sigma_px, scb) / step
            flare = shift_img(fast_blur(img, (sigma_px + 0.6 / scb) / step), -L * math.cos(ca), -L * math.sin(ca))
            img = cv2.addWeighted(img, 1 - k, flare, k, 0)
        return img

    def _render_sites(self, info, scene, src, lin, tr, shifts, ang, sigma_px, roi, scb, p, scale, exposure_us, gain,
                      offset, wb_r, wb_b, bit_depth) -> np.ndarray:
        """A colour sensor's raw frame drawn one Bayer site at a time, each on its own quarter-size grid (every 2nd
        pixel of every 2nd row): a quarter of the pixels of each colour plane, half the blur radius, and only
        the box the object covers; the sky around it is ready-made noise. The blur must be SITE_MIN_SIGMA or
        more, or the coarser grid would show."""
        s = _SensorSettings.of(info, exposure_us, gain, offset, bit_depth)
        trans = self.optics.through
        out = np.empty((roi.h, roi.w), s.dtype)
        qw, qh = roi.w // 2, roi.h // 2
        x0, x1, y0, y1 = 0, qw, 0, qh
        if not scene.points:  # (a planet's moons may be anywhere: then the whole frame)
            sh, sw = src[0].shape
            corners = np.array([[-1, sw, sw, -1], [-1, -1, sh, sh]], float) - tr[:, None]
            cx, cy = np.linalg.solve(lin, corners) / 2  # quarter px
            pad = 2 * sigma_px + 3 + max(abs(v) for v in shifts.values()) + self._flare_px(2 * sigma_px, scb)
            x0, x1 = (int(np.clip(v, 0, qw)) for v in (cx.min() - pad, cx.max() + pad + 1))
            y0, y1 = (int(np.clip(v, 0, qh)) for v in (cy.min() - pad, cy.max() + pad + 1))
        whole = (x0, y0, x1, y1) == (0, 0, qw, qh)
        for i, (dy, dx) in enumerate(BAYER_SITES):
            c = info.bayer[i]
            ch = "BGR".index(c)
            dst = out[dy::2, dx::2]
            wb = _white_balance(c, wb_r, wb_b)
            if not whole:
                dst[...] = self._sky_noise(dst.shape, wb, s)
            if x1 <= x0 or y1 <= y0:
                continue
            sx, sy = shifts[ch] * math.cos(ang), shifts[ch] * math.sin(ang)
            at = tr + lin @ np.array([2 * x0 + dx - sx, 2 * y0 + dy - sy])
            e = cv2.warpAffine(src[ch], np.hstack([2 * lin, at[:, None]]).astype(np.float32), (x1 - x0, y1 - y0),
                               flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_CONSTANT,
                               borderValue=0)
            if scene.points:
                self._site_points(e, scene, info, roi, scb, p, sx, sy, dx, dy, ch)
            e = self._blurred(e, sigma_px, scb, step=2)
            cv2.multiply(e, float(scale * QE_BGR[ch] * trans[ch] * s.exp_s), dst=e)
            self._to_adu(e, wb, dst[y0:y1, x0:x1], s)
        return out

    def _site_points(self, e, scene, info, roi, scb, p, sx, sy, dx, dy, ch) -> None:
        """_render_points for one Bayer site's quarter-size grid."""
        for pos, r, radiance in self._point_positions(scene, info, roi, p):
            rp = max(r / scb, 0.3)
            cx, cy = (pos[0] + sx - dx) / 2, (pos[1] + sy - dy) / 2  # quarter px
            ext = int(rp / 2 + 3)
            x0, x1 = int(max(0, cx - ext)), int(min(e.shape[1], cx + ext + 1))
            y0, y1 = int(max(0, cy - ext)), int(min(e.shape[0], cy + ext + 1))
            if x1 <= x0 or y1 <= y0:
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
            d = np.hypot(xx - cx, yy - cy)
            cover = np.clip(rp / 2 - d + 0.5, 0, 1)
            if rp < 2:  # smaller than a pixel of this grid: keep the light
                cover = np.clip(1 - d, 0, 1)
                cover *= math.pi * rp * rp / 4 / max(1e-6, float(cover.sum()))
            e[y0:y1, x0:x1] += cover * radiance * float(MOON_COLOUR[ch])

    def _scene_planes(self, scene: Scene) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The scene image as three contiguous planes (B, G, R), split once per scene: a strided view of a
        colour image is copied whole by every warpAffine (the Sun's 3000 px scene: 41 -> 5 ms a frame, for
        a copy of the scene kept in memory)."""
        c = self._planes_cache
        if c is not None and c[0] is scene.image:
            return c[1]
        img = scene.image
        planes = (img, img, img) if img.ndim == 2 else tuple(cv2.split(img))
        self._planes_cache = (img, planes)
        return planes

    def _point_positions(self, scene, info, roi, p):
        """Where a planet's moons are in the frame (binned ROI px), with their radius (arcsec) and radiance."""
        m = self.sensor_to_sky_matrix(info)
        centre = np.array([info.max_width / 2, info.max_height / 2])
        for e, n, r, radiance in scene.points:
            # (binned pixel u covers sensor b*u .. b*(u+1): its centre is b*u + b/2, as in the scene warp)
            pos = (np.linalg.solve(m, np.array([e, n]) - p) + centre) / roi.bin - 0.5 - np.array([roi.x, roi.y])
            yield pos, r, radiance

    def _render_points(self, planes, scene, info, roi, scb, p, shifts, ang) -> None:
        """A planet's moons beyond the scene image: small sharp disks (blurred with the rest afterwards)."""
        for pos, r, radiance in self._point_positions(scene, info, roi, p):
            rp = max(r / scb, 0.3)
            ext = int(rp + 3)
            x0, x1 = int(max(0, pos[0] - ext)), int(min(roi.w, pos[0] + ext + 1))
            y0, y1 = int(max(0, pos[1] - ext)), int(min(roi.h, pos[1] + ext + 1))
            if x1 <= x0 or y1 <= y0:
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
            for ch in range(3):
                du, dv = shifts[ch] * math.cos(ang), shifts[ch] * math.sin(ang)
                d = np.hypot(xx - pos[0] - du, yy - pos[1] - dv)
                cover = np.clip(rp - d + 0.5, 0, 1)
                if rp < 1:  # smaller than a pixel: keep the light, spread over a pixel
                    cover = np.clip(1 - d, 0, 1) * (math.pi * rp * rp)
                planes[ch][y0:y1, x0:x1] += cover * radiance * float(MOON_COLOUR[ch])

    def _render_star(self, info, roi, scb, p, sigma_seeing, defocus, shifts, ang) -> list[np.ndarray]:
        """The star's B, G and R planes, each summing to 1 (the flux is applied in _expose)."""
        o = self.optics
        m = self.sensor_to_sky_matrix(info)
        star_unb = np.linalg.solve(m, -p) + np.array([info.max_width / 2, info.max_height / 2])
        sx = star_unb[0] / roi.bin - roi.x
        sy = star_unb[1] / roi.bin - roi.y
        R = 2.5 * defocus / scb  # donut outer radius (px)
        sig = max(0.6, sigma_seeing / scb)
        # diffraction-limited core: airy FWHM ~ 1.02 lambda/D
        airy = 1.02 * 550e-9 / (o.aperture_mm / 1000) * 206265 / 2.355 / scb
        core = math.hypot(sig, airy)
        ext = int(R + 6 * core + 6)
        x0, x1 = int(max(0, sx - ext)), int(min(roi.w, sx + ext))
        y0, y1 = int(max(0, sy - ext)), int(min(roi.h, sy + ext))
        planes = [np.zeros((roi.h, roi.w), np.float32) for _ in range(3)]
        if x1 <= x0 or y1 <= y0:
            return planes
        yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        ca = math.radians(o.collimation_angle_deg)
        for ch in range(3):
            du, dv = shifts[ch] * math.cos(ang), shifts[ch] * math.sin(ang)
            X, Y = xx - (sx + du), yy - (sy + dv)
            if R > 2 * core:
                # defocused SCT donut, secondary shadow (34 %) displaced by collimation error
                outer = np.clip(R - np.hypot(X, Y) + 0.5, 0, 1)
                ix = X - o.collimation_error * R * math.cos(ca)
                iy = Y - o.collimation_error * R * math.sin(ca)
                inner = np.clip(0.34 * R - np.hypot(ix, iy) + 0.5, 0, 1)
                pat = outer * (1 - inner)
                if o.collimation_error > 0:
                    # coma compresses the ring on the side the shadow moves to: brighter there (~3x the
                    # offset fraction per radius, from the ray-aberration magnification of coma)
                    g = 3.0 * o.collimation_error
                    pat = pat * np.clip(1 + g * (X * math.cos(ca) + Y * math.sin(ca)) / R, 0.2, None)
                pat = cv2.GaussianBlur(pat, (0, 0), core)
            else:
                pat = np.exp(-(X**2 + Y**2) / (2 * core**2))
                if o.collimation_error > 0:
                    L = (1.5 + 8 * o.collimation_error) * core
                    fx, fy = X + L * math.cos(ca), Y + L * math.sin(ca)  # (away from where the shadow goes)
                    pat += 3 * o.collimation_error * np.exp(-(fx**2 + fy**2) / (2 * (2.2 * core) ** 2))
            s = pat.sum()
            if s > 0:
                planes[ch][y0:y1, x0:x1] = pat / s
        return planes

    def _noise(self, shape: tuple[int, int]) -> np.ndarray:
        """Standard normal noise of this shape: a stretch of a bank drawn once, starting at a random place.
        Drawing 6 million values a frame took ~40 ms; this takes none. Every pixel still gets its own value
        in every frame, but two frames' noise is the same pattern shifted by a random (large) amount: fine for
        a simulator, which needs noise that looks and averages like noise."""
        n = shape[0] * shape[1]
        bank = self._noise_bank
        if bank is None or bank.size < 4 * n:
            bank = self._noise_bank = self.rng.standard_normal(max(4 * n, 1 << 22), dtype=np.float32)
        o = int(self.rng.integers(0, bank.size - n + 1))
        return bank[o:o + n].reshape(shape)

    def _expose(self, info, planes, scale, roi, exposure_us, gain, offset, wb_r, wb_b, bit_depth) -> np.ndarray:
        """The raw frame: planes (B, G, R; for a mono sensor the one from _mono; times `scale` = electrons per
        second at unit QE) through the filter (Optics.filter) and the sensor's Bayer filter, shot and read noise,
        the camera's gain and white balance, offset and bit depth.

        A colour sensor one Bayer site at a time (every 2nd pixel of every 2nd row: a contiguous quarter-size
        image of one colour), so all the constants of a site are plain numbers and every pass is over a quarter
        frame."""
        s = _SensorSettings.of(info, exposure_us, gain, offset, bit_depth)
        out = np.empty((roi.h, roi.w), s.dtype)
        trans = self.optics.through
        if not info.bayer:
            self._to_adu(cv2.multiply(planes[0], float(scale * s.exp_s)), 1.0, out, s)
            return out
        for i, (dy, dx) in enumerate(BAYER_SITES):
            c = info.bayer[i]
            ch = "BGR".index(c)
            view = planes[ch][dy::2, dx::2]
            e = np.multiply(view, np.float32(scale * QE_BGR[ch] * trans[ch] * s.exp_s),
                            out=np.empty(view.shape, np.float32))
            self._to_adu(e, _white_balance(c, wb_r, wb_b), out[dy::2, dx::2], s)
        return out

    def _to_adu(self, e: np.ndarray, wb: float, dst: np.ndarray, s: _SensorSettings) -> None:
        """Electrons e (changed) -> the camera's numbers in dst."""
        cv2.max(e, 0.0, dst=e)
        # shot noise (sqrt of the signal) and read noise together: a Gaussian with the summed variance
        sd = cv2.sqrt(cv2.add(e, s.read_noise * s.read_noise))
        cv2.add(e, cv2.multiply(sd, self._noise(e.shape), dst=sd), dst=e)
        # to ADU, with the digital white balance (applied in raw by ZWO, relative to 50), offset, clipped
        # at the sensor's full scale; then to the output's bit depth (truncated, as astype does)
        cv2.multiply(e, wb * s.adu_per_e, dst=e)
        cv2.add(e, s.zero, dst=e)
        np.clip(e, 0, s.top, out=e)
        np.copyto(dst, e, casting="unsafe")

    def _sky_noise(self, shape: tuple[int, int], wb: float, s: _SensorSettings) -> np.ndarray:
        """Empty sky (read noise only) as these camera settings record it: a stretch of a ready-made bank, as in
        _noise."""
        key = (wb, s)
        n = shape[0] * shape[1]
        bank = self._sky_banks.get(key)
        if bank is None or bank.size < 2 * n:
            if len(self._sky_banks) >= 6:  # (3 white balances for each set of settings)
                self._sky_banks.clear()
            e = np.zeros((1, max(2 * n, 1 << 20)), np.float32)
            bank = np.empty(e.shape, s.dtype)
            self._to_adu(e, wb, bank, s)
            bank = self._sky_banks[key] = bank.ravel()
        o = int(self.rng.integers(0, bank.size - n + 1))
        return bank[o:o + n].reshape(shape)
