"""Has the planet left the picture, or is it being cut off at its edge? And is it the planet that is seen, or only one of its
moons? Told from the pictures' own detections (Qt-free).

A recording goes on without the planet, and nobody at the telescope looks at the screen. So the state only changes when it has
lasted: seeing, one bad picture and a planet that only touches the edge now and then must not raise an alarm.
"""
from __future__ import annotations

import math
from typing import Iterable

SURE_S = 3.0  # it was in the picture for so long: from then on it is missed
GONE_S = 2.0  # not seen for so long: it is gone (clouds, or it has left)
CUT_S = 1.0  # at the edge for so long: it is being cut off
BACK_S = 1.0  # seen, or whole, again for so long

SIDES = ("left", "right", "top", "bottom")


def sides_cut(box: tuple[float, float, float, float], frame: tuple[float, float, float, float], near: float = 0.0) -> list[str]:
    """The edges of the frame that the object's box reaches (both x, y, w, h), or comes nearer to than `near`."""
    x, y, w, h = box
    fx, fy, fw, fh = frame
    room = x - fx, fx + fw - (x + w), y - fy, fy + fh - (y + h)
    return [side for side, r in zip(SIDES, room) if r <= near]


class PlanetSize:
    """How large the planet is in the picture. When it has left, the brightest thing there is often one of its moons, and
    the stabiliser, the ROI and lock-on went after that. A moon is no noise, and behind clouds the planet can be fainter
    than a moon was. But a moon is much smaller. All sizes are the longest side of the box, in unbinned px."""
    SMALLER = 0.5  # of the planet's size: what is smaller than this is not the planet (Jupiter's moons: up to 0.17)
    GROWS_S = 3.0  # how fast the size follows a larger object: slowly, because a lit cloud is no planet
    SHRINKS_S = 0.5  # and a smaller one (it is being focused)
    LONGEST_STEP_S = 0.5  # after a pause, one picture does not count for all of it

    def __init__(self) -> None:
        self._key: object = None
        self._expected = 0.0
        self._seen = 0.0
        self._last = 0.0

    def expect(self, key: object, px: float | None) -> None:
        """Which planet it is, and how large it should be at this image scale. None: another kind of object, or not known
        which. Then every size will do."""
        if key != self._key:
            self._seen = 0.0
        self._key, self._expected = key, px or 0.0

    @property
    def least(self) -> float:
        """What is smaller is not the planet. 0: it is not known yet. (The size it should have counts too: with the size
        seen alone, a wrong one, from a lit cloud, would shut the planet out for good.)"""
        return self.SMALLER * min(self._seen, self._expected)

    def is_planet(self, size: float, whole: bool, now: float) -> bool:
        """Whether an object of this size can be the planet. If so, its size is remembered, but not a smaller one while it
        is cut off at the edge of the picture (whole: False)."""
        if size < self.least:
            return False
        dt, self._last = min(max(0.0, now - self._last), self.LONGEST_STEP_S), now
        if not self._seen:
            self._seen = size
        elif whole or size > self._seen:
            self._seen += (size - self._seen) * (1 - math.exp(-dt / (self.GROWS_S if size > self._seen else self.SHRINKS_S)))
        return True


class PlanetWatch:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Another object, or the watching starts again: it is missed only after it was seen."""
        self.state = ""  # "" | "cut" | "gone"
        self.sides: list[str] = []  # where it is cut off, or where it was when it was last seen
        self._armed = False
        self._setting: tuple[float, ...] = ()
        self._seen_since: float | None = None
        self._missing_since: float | None = None
        self._cut_since: float | None = None
        self._whole_since: float | None = None

    def look(self, now: float, sides: Iterable[str] | None, setting: tuple[float, ...] = ()) -> str:
        """The next picture: the edges the object is cut off at (none: it is whole), None when it is not seen. setting:
        exposure and gain; when one was made smaller and it is not seen since, that is why, and no alarm. (Auto exposure
        makes them larger while the planet leaves: that hides nothing.) Returns what has just become so: "cut", "gone",
        "back" (after "gone"), or ""."""
        if sides is None:
            return self._not_seen(now, setting)
        sides = list(sides)
        self._setting, self._missing_since = setting, None
        self._seen_since = now if self._seen_since is None else self._seen_since
        seen_for = now - self._seen_since
        self._armed = self._armed or seen_for >= SURE_S
        if self.state == "gone":
            if seen_for < BACK_S:
                return ""
            self.state, self.sides, self._cut_since, self._whole_since = "", [], None, None
            return "back"
        if sides:
            self.sides, self._whole_since = sides, None
            self._cut_since = now if self._cut_since is None else self._cut_since
            if self._armed and self.state != "cut" and now - self._cut_since >= CUT_S:
                self.state = "cut"
                return "cut"
            return ""
        self._cut_since = None
        self._whole_since = now if self._whole_since is None else self._whole_since
        if now - self._whole_since >= BACK_S:
            self.state, self.sides = "", []
        return ""

    def _not_seen(self, now: float, setting: tuple[float, ...]) -> str:
        self._seen_since = None
        if not self._armed or self.state == "gone":
            return ""
        if any(a < b for a, b in zip(setting, self._setting)):
            self.reset()
            return ""
        self._missing_since = now if self._missing_since is None else self._missing_since
        if now - self._missing_since < GONE_S:
            return ""
        self.state = "gone"
        return "gone"
