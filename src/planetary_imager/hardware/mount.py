"""Mount abstraction."""
from __future__ import annotations

import time
from abc import ABC, abstractmethod

DIRECTIONS = ("N", "S", "E", "W")
SIDEREAL_ARCSEC_PER_S = 15.041
SLEW_SPEEDS = (50, 75, 100, 150, 200)  # GoTo speed choices, % of the mount's GoTo rate (OnStep's presets)


class MountError(RuntimeError):
    pass


class Mount(ABC):
    name = "mount"
    #: guide rate as multiple of sidereal (used to convert pulse ms <-> arcsec)
    guide_rate: float = 0.5

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def get_radec(self) -> tuple[float, float]:
        """(RA hours, Dec degrees)."""

    @abstractmethod
    def pulse_guide(self, direction: str, ms: int) -> None: ...

    @abstractmethod
    def is_pulse_guiding(self) -> bool: ...

    @abstractmethod
    def goto(self, ra_h: float, dec_deg: float) -> None: ...

    @abstractmethod
    def is_slewing(self) -> bool: ...

    @abstractmethod
    def abort(self) -> None: ...

    @abstractmethod
    def set_tracking_rate(self, rate: str) -> None:
        """'sidereal' | 'lunar' | 'solar'."""

    @abstractmethod
    def move(self, direction: str, rate: str = "center") -> None:
        """Start a manual move. rate: 'guide' | 'center' | 'find' | 'slew'."""

    @abstractmethod
    def stop(self, direction: str | None = None) -> None: ...

    # -- optional (None: the mount cannot tell) ---------------------------------
    def get_sidereal_time(self) -> float | None:
        """Local sidereal time, hours."""
        return None

    def get_latitude(self) -> float | None:
        """Site latitude, degrees."""
        return None

    def get_longitude(self) -> float | None:
        """Site longitude, degrees east positive."""
        return None

    def get_pier_side(self) -> str | None:
        """'E' or 'W' (German equatorial), None when not known or not a German mount."""
        return None

    # -- helpers -------------------------------------------------------------
    def wait_idle(self, timeout: float = 120.0, poll: float = 0.1) -> None:
        t0 = time.monotonic()
        while self.is_slewing() or self.is_pulse_guiding():
            if time.monotonic() - t0 > timeout:
                raise MountError("timeout waiting for mount")
            time.sleep(poll)

    def set_slew_speed(self, percent: int) -> bool:
        """GoTo speed as a percentage of the mount's own GoTo rate (one of SLEW_SPEEDS). Returns False when the
        mount cannot set it."""
        return False

    def goto_offset(self, d_ra_arcsec: float, d_dec_arcsec: float) -> None:
        """GoTo relative to the current position.

        Offsets are in *coordinate* arcsec (RA: 1 s of time = 15"), not on-sky arcsec;
        callers calibrate the coordinate->pixel mapping empirically, so cos(dec) never matters.
        """
        ra, dec = self.get_radec()
        ra_new = (ra + d_ra_arcsec / 15.0 / 3600.0) % 24.0
        dec_new = max(-90.0, min(90.0, dec + d_dec_arcsec / 3600.0))
        self.goto(ra_new, dec_new)
