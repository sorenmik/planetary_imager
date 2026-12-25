"""What each object was last recorded with: exposure, gain, image size, binning and bit depth.

One memory per object, camera and telescope (its focal length at the sensor, Barlow included, and its aperture). It is
written when a recording starts, so values used only to find the planet or to focus are never remembered, and read when
the object is picked, the camera is connected or the telescope changes (CapturePanel). There is nothing to manage: a
remembered value is only a good start, auto exposure does the rest.

The memories are plain dicts in Settings.object_settings, the newest last.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, fields

SAME_OPTICS = 1.10  # up to this ratio it is the same telescope: a Barlow factor corrected by a measurement


def same_optics(a: tuple[float, float], b: tuple[float, float]) -> bool:
    """(focal length at the sensor, aperture) in mm: the same telescope and Barlow?"""
    return all(min(x, y) > 0 and max(x, y) / min(x, y) <= SAME_OPTICS for x, y in zip(a, b))


def optics_text(optics: tuple[float, float]) -> str:
    focal, aperture = optics
    return f"{focal:.0f} mm" + (f" f/{focal / aperture:.1f}" if aperture > 0 else "")


@dataclass
class ObjectMemory:
    camera: str  # CameraRef.key
    body: str  # bodies.catalog key
    focal_mm: float  # at the sensor
    aperture_mm: float
    exposure_ms: float
    gain: int | None  # None: a camera without a gain setting
    roi_size: str  # as in the Capture tab's list: "640x480", "Full"
    binning: int = 1
    bit_depth: int = 8
    date: str = ""  # of the recording, YYYY-MM-DD

    @property
    def optics(self) -> tuple[float, float]:
        return self.focal_mm, self.aperture_mm

    def text(self) -> str:
        """E.g. "5 ms, gain 300, 640x480"."""
        parts = [f"{self.exposure_ms:.4g} ms"]
        if self.gain is not None:
            parts.append(f"gain {self.gain}")
        parts.append("full sensor" if self.roi_size == "Full" else self.roi_size)
        if self.binning > 1:
            parts.append(f"bin {self.binning}")
        if self.bit_depth > 8:
            parts.append(f"{self.bit_depth} bit")
        return ", ".join(parts)

    def when(self, today: dt.date | None = None) -> str:
        """E.g. " on 12 December" (with the year when it is another one), "" when not known."""
        try:
            d = dt.date.fromisoformat(self.date)
        except ValueError:
            return ""
        return f" on {d.day} {d:%B}" + (f" {d.year}" if d.year != (today or dt.date.today()).year else "")


def _read(entry) -> ObjectMemory | None:
    """A memory from the settings file; None for one that cannot be used (edited by hand, another version's)."""
    try:
        names = {f.name for f in fields(ObjectMemory)}
        m = ObjectMemory(**{k: v for k, v in entry.items() if k in names})
        m.focal_mm, m.aperture_mm, m.exposure_ms = float(m.focal_mm), float(m.aperture_mm), float(m.exposure_ms)
        m.gain = None if m.gain is None else int(m.gain)
        m.roi_size, m.binning, m.bit_depth, m.date = str(m.roi_size), int(m.binning), int(m.bit_depth), str(m.date)
        return m
    except (AttributeError, TypeError, ValueError):
        return None


def remember(memories: list, new: ObjectMemory) -> bool:
    """Keep `new` instead of the one for the same object, camera and telescope. False: it was there already."""
    if asdict(new) in memories[-1:]:
        return False
    memories[:] = [e for e in memories if not ((m := _read(e)) is not None and (m.camera, m.body) == (new.camera, new.body)
                                               and same_optics(m.optics, new.optics))]
    memories.append(asdict(new))
    return True


def recall(memories: list, camera: str, body: str, optics: tuple[float, float]) -> ObjectMemory | None:
    """The object's last recording with this camera: with this telescope, else with the one used last (compare
    `optics`). None: never recorded with this camera."""
    mine = [m for e in reversed(memories) if (m := _read(e)) is not None and (m.camera, m.body) == (camera, body)]
    return next((m for m in mine if same_optics(m.optics, optics)), mine[0] if mine else None)
