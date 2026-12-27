"""User settings persisted as JSON, and the folders the program writes to.

The downloaded program (PyInstaller build) writes nothing next to itself, so a new version finds the settings
of the old one and an old version can be deleted without losing anything:

  <user folder>/config/settings.json    Windows: %LOCALAPPDATA%\\Planetary Imager, Linux: ~/.local/share/planetary-imager
  <user folder>/data/                   today's Sun, Moon maps
  Videos/Planetary Imager/              recordings (<target>/<date>/)

Running from source, all of it stays in the repository: config/, data/ and images/.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .notices import tell

log = logging.getLogger(__name__)


def app_dir() -> Path:
    """Folder of the executable, or the repository root when running from source."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    root = Path(__file__).resolve().parents[2]  # src/planetary_imager/config.py -> repo root
    if (root / "pyproject.toml").is_file():
        return root
    return Path.cwd()  # installed as a package: use the folder it is started from


def user_dir() -> Path:
    """The folder for settings, the log file and downloaded data. PLANETARY_IMAGER_DIR chooses another one (a
    second set of settings, or a program that carries its settings along on a USB stick)."""
    own = os.environ.get("PLANETARY_IMAGER_DIR")
    if own:
        return Path(own).expanduser().absolute()
    if not getattr(sys, "frozen", False):
        return app_dir()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "Planetary Imager"
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else Path.home() / ".local" / "share") / "planetary-imager"


def recordings_dir() -> Path:
    """The default folder for recordings: "Planetary Imager" in the user's Videos folder, or in the home folder
    when OneDrive copies Videos to the internet (a night is many gigabytes). From source: images/."""
    if not getattr(sys, "frozen", False):
        return app_dir() / "images"
    try:
        from PySide6.QtCore import QStandardPaths

        videos = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation) or "Videos")
    except ImportError:
        videos = Path("Videos")
    clouds = [Path(os.environ[k]) for k in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer") if os.environ.get(k)]
    if not videos.is_absolute() or any(videos.is_relative_to(c) for c in clouds):
        videos = Path.home()
    return videos / "Planetary Imager"


CONFIG_DIR = user_dir() / "config"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
# where older versions kept them, read once: next to the program, and before that in the home folder
LEGACY_SETTINGS_FILES = [app_dir() / "config" / "settings.json", Path.home() / ".planetary_imager" / "settings.json"]
LEGACY_OUT_DIR = str(Path.home() / "PlanetaryCaptures")
DEFAULT_OUT_DIR = "images" if app_dir() == recordings_dir().parent else str(recordings_dir())


def resolve_out_dir(text: str) -> Path:
    """Output folder as an absolute path; a relative one is taken next to the default folder."""
    p = Path(text.strip() or DEFAULT_OUT_DIR).expanduser()
    return p if p.is_absolute() else recordings_dir().parent / p


def _temp_dir() -> Path:
    return Path(tempfile.gettempdir()).resolve()


def out_dir_problem(folder: Path) -> str:
    """What is wrong with the output folder, "" when recordings can go there. (It asks the disk: a network drive that is gone
    takes its time, so not in the window's thread.) The folder is not made: only the first recording does that."""
    there = folder
    while not there.exists():
        if there.parent == there:
            return f"{there} is not there. Is the drive connected?"
        there = there.parent
    if not there.is_dir():
        return f"{there} is a file, not a folder"
    try:
        with tempfile.TemporaryFile(dir=there):
            pass
    except OSError as e:
        return f"it may not be written to ({e.strerror or e})"
    temp = _temp_dir()
    if folder.resolve() == temp or temp in folder.resolve().parents:
        return "it is in the computer's folder for temporary files, which are deleted now and then"
    return ""


@dataclass
class Settings:
    # optics (Setup tab). Everything that converts pixels to arcseconds uses effective_focal_mm.
    focal_mm: float = 2500.0  # the telescope's native focal length
    barlow: float = 1.0  # Barlow (>1) or focal reducer (<1) factor
    aperture_mm: float = 254.0
    telescope: str = ""  # name for the recordings' metadata, e.g. "C11" or "Newton 300/1500"
    pixel_um_override: float = 0.0  # real camera: pixel size to use instead of the driver's; 0 = the driver's
    # the "Simulator Custom" camera: any sensor
    sim_sensor_w: int = 1936
    sim_sensor_h: int = 1096
    sim_pixel_um: float = 2.9
    sim_sensor_mono: bool = False
    observer: str = ""
    out_dir: str = DEFAULT_OUT_DIR
    stacker_path: str = ""  # Planetary Stacker's program file, once the user chose one ("": looked for, see stacker.py)
    target: str = "Jupiter"
    object_type: str = "planet"  # "planet" (follow the disk) or "surface" (Moon, Sun: follow surface features)
    # the object imaged (bodies.catalog key, e.g. "jupiter"): its Object view and facts.
    # "" = generic (no Object view); None = from the target name (a body's name picks the body)
    target_body: str | None = None
    object_view: bool = True  # show the Object view in the corner of the preview
    object_view_details: bool = False  # all the facts below the picture (else the main ones)
    # how the sky lies on the sensor when nothing better is known (no lock-on calibration, no solved Moon):
    # north's angle on the image (degrees clockwise from up) and whether a diagonal or mirror flips the image
    view_north_angle: float = 0.0
    view_mirrored: bool = False
    # Jupiter's Great Red Spot: System II longitude on a date, and its drift (degrees per month)
    grs_l2: float = 91.0
    grs_date: str = "2026-06-01"
    grs_drift: float = 1.75
    grs_auto: bool = True  # take the values from the internet once a day (bodies.grs_online); off once edited
    grs_source: str = ""  # where the values came from, e.g. "IMCCE (JUPOS)" ("": the built-in or typed ones)
    grs_checked_at: float = 0.0  # time.time() of the last answer
    zwo_lib: str = ""  # older settings: the ZWO library's path (read once into sdk_paths["zwo"])
    # the OnStep connection before the mount connection window (read once, into mount_params["OnStep"])
    onstep_port: str = "COM3"
    onstep_baud: int = 9600
    onstep_host: str = "192.168.0.1"
    onstep_tcp_port: int = 9999
    guide_rate: float = 0.5
    camera_choice: str = "sim:ASI178MC"  # the camera's key (hardware.cameras.registry.CameraRef.key)
    camera_model: str = ""  # ... and its model: some cameras tell their serial number only once they are open
    sdk_paths: dict = field(default_factory=dict)  # per maker (SDK key): another copy of its library to use
    camera_params: dict = field(default_factory=dict)  # per kind of camera: its own settings (INDI server ...)
    camera_scan_skip: list = field(default_factory=list)  # kinds of camera not looked for (registry keys)
    # per camera (CameraRef.key): its sensor when the driver reports a wrong one: "mono" or a Bayer pattern
    sensor_override: dict = field(default_factory=dict)
    mount_choice: str = "Simulator"  # a kind of mount (hardware.connections.KINDS)
    mount_params: dict = field(default_factory=dict)  # per kind: its port, address, driver... (connections)
    mount_recent: list = field(default_factory=list)  # the kinds set up or used, most recent first (the list)
    sim_scene: str = "jupiter"
    sim_filter: str = "None"  # the filter in front of the simulated camera (hardware.sim.sky.FILTERS)
    debayer_on_save: bool = False
    max_frames: int = 0
    max_seconds: float = 0.0
    seconds_auto: bool = True  # each capture is as long as the object's rotation allows (max_seconds follows it)
    lookback_s: float = 10.0  # start each recording this many seconds back (engine's buffer, at most 512 MB)
    # Record waits until the seeing is this good (arcsec FWHM) for so many seconds, before each capture
    seeing_trigger: bool = False
    seeing_limit: float = 1.5
    seeing_hold_s: float = 3.0
    repeat_count: int = 1
    interval_s: float = 0.0
    # cut each capture into files: "off", "rotation" (at the object's rotation limit) or "fixed" (split_seconds)
    split_mode: str = "off"
    split_seconds: float = 120.0
    #: how long a move to the next tile of a Moon mosaic takes, by kind of mount (s): measured in the last one
    mosaic_slew_s: dict = field(default_factory=lambda: {"Simulator": 0.2})
    end_sound: bool = True  # a sound when a recording (or the Moon mosaic) has ended by itself
    frame_log: bool = True  # a .csv beside each SER file: every frame's time, sharpness, position, brightness
    ae_max_exposure_ms: float = 10.0
    ae_target: float = 0.75
    moon_diam_arcmin: float = 31.5
    moon_diam_auto: bool = True  # diameter from tonight's distance of the Moon
    mosaic_skip_night: bool = True  # leave out tiles that are entirely on the night side
    mosaic_overlap: float = 0.20  # minimum overlap of neighbouring tiles (the fit may give more)
    mosaic_limb_margin: float = 0.10  # how far tiles reach past the limb, fraction of the tile's shorter side
    mosaic_frames: int = 300
    mosaic_seconds: float = 0.0
    mosaic_expose_brightest: bool = True  # set the (fixed) exposure on the brightest tile first
    flat_dark_frames: int = 500  # of a flat or a dark
    adc_always_arrow: bool = False  # draw the ADC dispersion arrow on the preview whatever tab is open

    # camera controls, pushed to the camera on connect (without one: the camera keeps its own value). The exposure
    # means the same on every camera; the others are kept per camera (CameraRef.key): gain, offset, wb_r, wb_b,
    # bandwidth, high_speed
    exposure_ms: float | None = None
    camera_settings: dict = field(default_factory=dict)
    # what each object was last recorded with, per camera and telescope (capture.object_memory), the newest last
    object_settings: list = field(default_factory=list)
    # older settings: one set of controls for all cameras (read once into camera_settings)
    controls_backend: str = ""
    gain: int | None = None
    offset: int | None = None
    wb_r: int | None = None
    wb_b: int | None = None
    bandwidth: int | None = None
    high_speed: bool | None = None

    bit_depth: int = 8
    # region of interest last applied (None = camera default) and stabilising
    roi_size: str | None = None
    binning: int = 1
    crop_enabled: bool = False
    crop_margin: int = 64
    roi_keeper: bool = True
    show_margin: bool = True
    # preview display
    stretch: bool = False
    gamma: float = 1.0
    show_legend: bool = True
    view_zoom: float | str = "fit"  # the live view's zoom: "fit" or percent of the camera's pixels
    night_mode: bool = False  # all but the live view in red (gui/night.py)
    night_preview: int = 50  # percent: how bright the live picture is shown in night mode
    night_red: bool = False  # the live picture in red too
    mark_clipped: bool = True  # stripes over over-exposed areas in the live view
    # other tabs
    focus_metric: str = "laplacian"
    mount_rate: str = "center"
    mount_type: str = "eq"  # "eq" (equatorial) | "altaz": what turns the field on the sensor (control/field.py)
    latitude_deg: float = 56.0  # site latitude, used when the mount does not report one (alt-az)
    slew_percent: int = 100  # GoTo speed, % of the mount's own GoTo rate (hardware.mount.SLEW_SPEEDS)
    longitude_deg: float = 10.0  # site longitude, east positive (the Moon's libration seen from here)
    site_set: bool = False  # the latitude / longitude were entered on the Mount tab (not just the defaults)
    lock_where: int = 0  # 0 sensor centre, 1 where it is now
    # Moon tab: live feature labels on the preview
    moon_labels: bool = False
    moon_groups: list = field(default_factory=lambda: ["maria", "craters", "mountains", "valleys", "landing sites"])
    moon_density: int = 5  # 1 (a few big ones) .. 10 (many)
    moon_outlines: bool = True
    moon_lit_only: bool = False
    moon_grid: bool = False  # latitude / longitude lines
    moon_grid_step: float = 0.0  # degrees; 0 = automatic (from the image scale)
    lock_kp: float = 0.7
    lock_deadband_px: float = 3.0
    collimation_mode: int = 0
    collimation_auto: bool = True  # the method follows the object and the picture

    # mount axis calibration (lock-on): J in object px per ms of pulse at bin 1, columns +E, +N.
    # Valid for the camera/mount it was made with, as long as the camera is not rotated.
    guide_cal_j: list | None = None
    guide_cal_camera: str = ""
    guide_cal_mount: str = ""
    guide_cal_time: str = ""
    guide_cal_sky_angle: float | None = None  # the sky's angle against the camera at calibration (field.SkyAngle)
    guide_cal_mount_type: str = ""
    guide_cal_meridian: str = ""  # "east" / "west" of the meridian, for a mount that does not tell its pier side
    guide_cal_north: bool | None = None  # did the mount's own Dec go up with the +N pulses (guiding.Calibration.north)
    # per mount (kind and what it calls itself): do its north pulses go north on both sides of the pier? Learned from two
    # calibrations (guiding.Calibration.dec_follows), for mounts whose driver does not know it
    guide_dec_follows: dict = field(default_factory=dict)

    # new versions (update.py): ask GitHub at most once a day; the answer is kept for the next starts
    check_updates: bool = True
    update_checked_at: float = 0.0  # time.time() of the last answer from GitHub
    update_latest: str = ""  # the newest released version then, e.g. "0.2.0"
    update_latest_url: str = ""  # its release page
    update_skip: str = ""  # "Skip this version": no reminder for this one

    # the computer's clock (clock.py): checked against an internet time server at the start and every 2 hours;
    # clock_correct: add the measured error (sign turned) to every recording's times
    clock_check: bool = True
    clock_correct: bool = False
    # the jet stream forecast from Open-Meteo (weather.py): off until the user turns it on, because the request
    # carries the site's position (rounded to 0.1°)
    jet_forecast: bool = False

    # learned per screw: change of the donut error vector (fraction of radius) per clockwise turn
    collimation_screw_response: list = field(default_factory=list)
    collimation_learn_turn: float = 0.125  # turn used while learning (1/8)

    @property
    def effective_focal_mm(self) -> float:
        """Focal length at the sensor: the telescope's times the Barlow / reducer factor."""
        return self.focal_mm * (self.barlow or 1.0)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        s = cls()
        if path is None:
            path = SETTINGS_FILE
            old = next((p for p in LEGACY_SETTINGS_FILES if p.exists()), None)
            if not path.exists() and old is not None:
                log.info("Taking over the settings from %s (now in %s)", old, path)
                path = old
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            names = {f.name for f in fields(cls)}
            for k, v in data.items():
                if k in names:
                    setattr(s, k, v)
            if "seconds_auto" not in data and "max_frames" in data:  # before there was a length from the rotation limit
                s.seconds_auto = (s.max_frames, s.max_seconds) == (3000, 0)  # (the old default: nothing was chosen)
                if s.seconds_auto:
                    s.max_frames = 0
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001
            log.exception("could not read settings")
            tell(f"Your settings could not be read, so the program starts with the standard ones: {e}")
        if s.out_dir in (LEGACY_OUT_DIR, "images", ""):  # an old default: the new one
            s.out_dir = DEFAULT_OUT_DIR
        from .hardware.connections import migrate

        migrate(s)  # the older mount choices ("OnStep (USB serial)"...) to the kinds of mount
        from .hardware.cameras.registry import migrate as migrate_cameras

        migrate_cameras(s)  # "ZWO #0 ASI462MC" -> "zwo:ASI462MC", zwo_lib -> sdk_paths["zwo"]
        return s

    def save(self, path: Path | None = None) -> None:
        path = path or SETTINGS_FILE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
            tmp.replace(path)  # never leave a half-written settings file behind
        except OSError as e:
            log.exception("could not save settings to %s", path)
            _not_saved(e)
        except Exception:  # noqa: BLE001
            log.exception("could not save settings to %s", path)


def _not_saved(e: OSError) -> None:
    tell(f"Your settings cannot be saved, so the program will not remember them: {e}", key="settings")


def check_saving() -> None:
    """Tell at the start when the settings cannot be saved: they are saved when the window closes, and then nobody
    reads the message list any more."""
    probe = SETTINGS_FILE.with_suffix(".check")
    try:
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("can the settings be saved here?", encoding="utf-8")
        probe.unlink()
        if SETTINGS_FILE.exists():
            open(SETTINGS_FILE, "r+", encoding="utf-8").close()  # (may be read-only; this changes nothing)
    except OSError as e:
        _not_saved(e)
