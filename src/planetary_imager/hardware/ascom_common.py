"""What ASCOM (COM drivers on Windows) and Alpaca (the same interface over HTTP) mounts share: the ITelescope
interface. Subclasses supply `_get` (a property, or a method that returns something), `_set` (a property) and
`_call` (a method), each by its ASCOM name."""
from __future__ import annotations

import logging
import threading

from ..notices import tell
from .mount import SIDEREAL_ARCSEC_PER_S, MOVE_RATE_X, Mount, MountError, PulseTimer, check_direction

log = logging.getLogger(__name__)

GUIDE_DIRECTION = {"N": 0, "S": 1, "E": 2, "W": 3}  # ASCOM GuideDirections
DRIVE_RATE = {"sidereal": 0, "lunar": 1, "solar": 2}  # ASCOM DriveRates
SIDEREAL_DEG_S = SIDEREAL_ARCSEC_PER_S / 3600.0
#: the parameters of the methods, in order (Alpaca sends them by name)
PARAMS = {"PulseGuide": ("Direction", "Duration"), "MoveAxis": ("Axis", "Rate"),
          "SlewToCoordinatesAsync": ("RightAscension", "Declination"),
          "SlewToCoordinates": ("RightAscension", "Declination"),
          "CanMoveAxis": ("Axis",), "AxisRates": ("Axis",), "AbortSlew": ()}


class AscomLikeMount(Mount):
    """The Mount API on top of ASCOM's ITelescope (V3)."""

    name = "ASCOM"

    def __init__(self, guide_rate: float = 0.5) -> None:
        self.guide_rate = guide_rate
        self.product = ""
        self._pulses = PulseTimer()
        self._lock = threading.RLock()
        self.can = {}
        self._max_rate = [0.0, 0.0]  # deg/s, from AxisRates
        self._slew_thread: threading.Thread | None = None
        self._stops = 0  # how often a move was stopped or the mount disconnected: what fails after that is no news

    # -- what the subclasses supply ------------------------------------------------
    def _get(self, name: str, *args):
        raise NotImplementedError

    def _set(self, name: str, value) -> None:
        raise NotImplementedError

    def _call(self, name: str, *args):
        raise NotImplementedError

    def _open(self) -> None:
        """Reach the driver (before Connected = True)."""

    def _close(self) -> None:
        """Let go of the driver (after Connected = False)."""

    # -- helpers --------------------------------------------------------------------
    def _try(self, name: str, *args, default=None):
        try:
            return self._get(name, *args)
        except MountError:
            return default

    def _rates(self, axis: int) -> float:
        """The fastest MoveAxis rate of an axis (deg/s), 0 when the driver gives none."""
        try:
            rates = self._get("AxisRates", axis)
        except MountError:
            return 0.0
        best = 0.0
        for r in rates or []:
            try:
                best = max(best, float(r["Maximum"] if isinstance(r, dict) else r.Maximum))
            except (KeyError, AttributeError, TypeError, ValueError):
                pass
        return best

    # -- Mount API ----------------------------------------------------------------------
    def connect(self) -> None:
        self._open()
        try:
            self._set("Connected", True)
            if not self._get("Connected"):
                raise MountError("the driver did not connect")
            name = self._try("Name", default="") or ""
            desc = self._try("Description", default="") or ""
            self.product = str(desc or name or self.name).strip()
            for cap in ("CanPulseGuide", "CanSlewAsync", "CanSlew", "CanSetTracking", "CanSetPierSide",
                        "CanSetGuideRates"):
                self.can[cap] = bool(self._try(cap, default=False))
            for axis in (0, 1):
                self.can[f"CanMoveAxis{axis}"] = bool(self._try("CanMoveAxis", axis, default=False))
                self._max_rate[axis] = self._rates(axis) if self.can[f"CanMoveAxis{axis}"] else 0.0
            g = self._try("GuideRateRightAscension", default=None)
            try:
                if g is not None and float(g) > 0:
                    self.guide_rate = float(g) / SIDEREAL_DEG_S
            except (TypeError, ValueError):
                pass
            if not self.can["CanPulseGuide"]:
                log.warning("%s cannot pulse-guide: lock-on uses slow moves instead", self.product)
        except Exception:
            self.disconnect()
            raise
        log.info("connected to %s", self.product)

    def disconnect(self) -> None:
        self._stops += 1
        self._pulses.cancel()
        try:
            self._set("Connected", False)
        except MountError:
            pass
        finally:
            self._close()

    def get_radec(self) -> tuple[float, float]:
        return float(self._get("RightAscension")) % 24.0, float(self._get("Declination"))

    def get_sidereal_time(self) -> float | None:
        v = self._try("SiderealTime")
        return None if v is None else float(v) % 24.0

    def get_latitude(self) -> float | None:
        v = self._try("SiteLatitude")
        return None if v is None else float(v)

    def get_longitude(self) -> float | None:
        v = self._try("SiteLongitude")  # ASCOM: east positive
        return None if v is None else float(v)

    def get_pier_side(self) -> str | None:
        v = self._try("SideOfPier")
        return {0: "E", 1: "W"}.get(int(v)) if v is not None else None

    def get_alignment(self) -> str | None:
        v = self._try("AlignmentMode")
        return None if v is None else {0: "altaz", 1: "eq", 2: "eq"}.get(int(v))

    def get_tracking(self) -> bool | None:
        v = self._try("Tracking")
        return None if v is None else bool(v)

    def set_tracking(self, on: bool) -> None:
        if not self.can.get("CanSetTracking"):
            raise MountError("this driver cannot switch tracking on or off")
        self._set("Tracking", bool(on))

    def pulse_guide(self, direction: str, ms: int) -> None:
        d = check_direction(direction)
        ms = int(max(1, ms))
        axis = "ra" if d in "EW" else "dec"
        if self.can.get("CanPulseGuide"):
            self._pulse(GUIDE_DIRECTION[d], ms)
            self._pulses.start(axis, ms, lambda: None)
            return
        # no PulseGuide: a timed move at the guide rate
        self._move_axis(d, self.guide_rate * SIDEREAL_DEG_S)
        self._pulses.start(axis, ms, lambda: self._call("MoveAxis", 0 if d in "EW" else 1, 0.0))

    def _pulse(self, direction: int, ms: int) -> None:
        """PulseGuide without waiting for it (some drivers only return when the pulse is over)."""
        stops = self._stops

        def run() -> None:
            try:
                self._call("PulseGuide", direction, ms)
            except MountError as e:
                self._failed("a guiding correction", e, stops, key="guiding correction")

        threading.Thread(target=run, daemon=True, name="ascom-pulse").start()

    def is_pulse_guiding(self) -> bool:
        if self._pulses.active():
            return True
        if self.can.get("CanPulseGuide"):
            return bool(self._try("IsPulseGuiding", default=False))
        return False

    def goto(self, ra_h: float, dec_deg: float) -> None:
        if self.can.get("CanSetTracking") and not self._try("Tracking", default=True):
            self._set("Tracking", True)  # ASCOM slews only while tracking
        ra, dec = ra_h % 24.0, max(-90.0, min(90.0, dec_deg))
        if self.can.get("CanSlewAsync"):
            self._call("SlewToCoordinatesAsync", ra, dec)
        elif self.can.get("CanSlew"):
            self._slew_sync(ra, dec)
        else:
            raise MountError("this driver cannot slew")

    def _slew_sync(self, ra: float, dec: float) -> None:
        """A driver that only slews synchronously: in the background, so goto() returns at once."""
        stops = self._stops

        def run() -> None:
            try:
                self._call("SlewToCoordinates", ra, dec)
            except MountError as e:
                self._failed("the GoTo", e, stops)

        self._slew_thread = threading.Thread(target=run, daemon=True, name="ascom-slew")
        self._slew_thread.start()

    def is_slewing(self) -> bool:
        t = self._slew_thread
        if t is not None and t.is_alive():
            return True
        return bool(self._get("Slewing"))

    def _failed(self, what: str, e: MountError, stops: int, key: str = "") -> None:
        """A move in the background failed: who asked for it does not wait for it, and would not hear of it."""
        if self._stops != stops:  # (stopped meanwhile: some drivers call that an error)
            log.info("%s: %s, stopped: %s", self.describe(), what, e)
        else:
            tell(f"{self.describe()} did not carry out {what}: {e}", key)

    def abort(self) -> None:
        self._stops += 1
        self._pulses.cancel()
        self._call("AbortSlew")

    def set_tracking_rate(self, rate: str) -> None:
        self._set("TrackingRate", DRIVE_RATE[rate])

    def _move_axis(self, d: str, deg_s: float) -> None:
        axis = 0 if d in "EW" else 1
        if not self.can.get(f"CanMoveAxis{axis}"):
            raise MountError("this driver cannot move the mount by hand")
        top = self._max_rate[axis]
        if top > 0:
            deg_s = min(deg_s, top)
        # ASCOM leaves the sign to the driver: + is taken as east (RA up) and north (Dec up)
        self._call("MoveAxis", axis, deg_s if d in "EN" else -deg_s)

    def move(self, direction: str, rate: str = "center") -> None:
        d = check_direction(direction)
        x = self.guide_rate if rate == "guide" else MOVE_RATE_X[rate]
        self._move_axis(d, x * SIDEREAL_DEG_S)

    def stop(self, direction: str | None = None) -> None:
        axes = (0, 1) if direction is None else ((0,) if check_direction(direction) in "EW" else (1,))
        for axis in axes:
            if self.can.get(f"CanMoveAxis{axis}"):
                self._call("MoveAxis", axis, 0.0)
