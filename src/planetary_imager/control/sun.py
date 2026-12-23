"""How near the Sun the telescope is, or comes on a relative GoTo.

Sunlight in a telescope without a filter destroys the camera and blinds whoever looks through it. The program moves
the mount by at most 5° at a time (mount.MAX_OFFSET_DEG), so it can only come near the Sun from near the Sun:
Mercury, Venus or a thin Moon in daylight. What the mount does on the way is its own business: at a meridian flip it
swings right across the sky, and nothing here can tell."""
from __future__ import annotations

import math
from datetime import datetime, timezone

NEAR_SUN_DEG = 10.0  # nearer than this: ask before a GoTo, and say so


def separation_deg(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    """The angle between two places in the sky (all in degrees)."""
    a, b, d = math.radians(dec1), math.radians(dec2), math.radians(ra2 - ra1)
    h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(d / 2) ** 2
    return math.degrees(2 * math.asin(min(1.0, math.sqrt(h))))


def sun_distance_deg(ra_h: float, dec_deg: float, d_ra_arcsec: float = 0.0, d_dec_arcsec: float = 0.0,
                     when: datetime | None = None) -> float:
    """How far from the Sun a mount pointing at (ra_h, dec_deg) is; with a relative GoTo (coordinate arcsec, as
    Mount.goto_offset takes them): the nearest it comes on a straight way there."""
    from ..bodies.ephemeris import view

    sun = view("sun", when or datetime.now(timezone.utc))
    steps = 10 if d_ra_arcsec or d_dec_arcsec else 0
    return min(separation_deg(ra_h * 15.0 + d_ra_arcsec / 3600.0 * i / max(1, steps),
                              dec_deg + d_dec_arcsec / 3600.0 * i / max(1, steps), sun.ra, sun.dec)
               for i in range(steps + 1))


def sun_is_up(site, when: datetime | None = None) -> bool:
    from ..bodies.ephemeris import horizon, view

    when = when or datetime.now(timezone.utc)
    sun = view("sun", when)
    return horizon(sun.ra, sun.dec, when, site).altitude > -1.0  # (its edge, and the air lifts it by half a degree)
