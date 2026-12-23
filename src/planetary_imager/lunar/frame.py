"""MoonFrame: where the Moon is in an image. Converts between image pixels, sky offsets and
selenographic coordinates; the result of a lunar plate solve, and what the feature labels use."""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .ephemeris import MoonView, body_to_sky, far_to_near, selen_vector, sky_to_body


@dataclass(frozen=True)
class MoonFrame:
    view: MoonView
    px_to_sky: np.ndarray  # 2x2: image px offset -> sky (east, north) arcsec
    centre: tuple[float, float]  # the Moon's centre in image px (may lie outside the image)

    def sky_of(self, x, y) -> tuple[np.ndarray, np.ndarray]:
        dx, dy = np.asarray(x, float) - self.centre[0], np.asarray(y, float) - self.centre[1]
        m = self.px_to_sky
        return m[0, 0] * dx + m[0, 1] * dy, m[1, 0] * dx + m[1, 1] * dy

    def px_of_sky(self, east, north) -> tuple[np.ndarray, np.ndarray]:
        inv = np.linalg.inv(self.px_to_sky)
        e, n = np.asarray(east, float), np.asarray(north, float)
        return self.centre[0] + inv[0, 0] * e + inv[0, 1] * n, self.centre[1] + inv[1, 0] * e + inv[1, 1] * n

    def selen_of(self, x, y) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(lat, lon, on the disk) of image pixels."""
        e, n = self.sky_of(x, y)
        v = self.view
        return sky_to_body(e / v.radius_arcsec, n / v.radius_arcsec, v.l, v.b, v.p, v.nearness)

    def px_of_selen(self, lat, lon) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(x, y, faces us) of selenographic positions."""
        s = body_to_sky(selen_vector(lat, lon), self.view.l, self.view.b, self.view.p)
        e, n, front = far_to_near(s[..., 0], s[..., 1], s[..., 2], self.view.nearness)
        r = self.view.radius_arcsec
        x, y = self.px_of_sky(e * r, n * r)
        return x, y, front

    @property
    def arcsec_per_px(self) -> float:
        return float(np.sqrt(abs(np.linalg.det(self.px_to_sky))))

    @property
    def km_per_px(self) -> float:
        return self.arcsec_per_px * self.view.km_per_arcsec

    @property
    def mirrored(self) -> bool:
        """True when the image is mirrored (east to the right with north up)."""
        return float(np.linalg.det(self.px_to_sky)) > 0

    def shifted(self, dx: float, dy: float) -> "MoonFrame":
        """The same Moon after the image content moved by (dx, dy) px (tracking between solves)."""
        return replace(self, centre=(self.centre[0] + dx, self.centre[1] + dy))

    def offset(self, ox: float, oy: float) -> "MoonFrame":
        """The same mapping for pixel coordinates counted from (ox, oy) of these (e.g. sensor -> ROI)."""
        return replace(self, centre=(self.centre[0] - ox, self.centre[1] - oy))

    def at(self, view: MoonView) -> "MoonFrame":
        """Later: the Moon turned and lit as in `view`, at the same place in the image."""
        return replace(self, view=view)
