"""Has the planet left the picture, or is it being cut off at its edge? Told from the pictures' own detections (Qt-free).

A recording goes on without the planet, and nobody at the telescope looks at the screen. So the state only changes when it has
lasted: seeing, one bad picture and a planet that only touches the edge now and then must not raise an alarm.
"""
from __future__ import annotations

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


class PlanetWatch:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Another object, or the watching starts again: it is missed only after it was seen."""
        self.state = ""  # "" | "cut" | "gone"
        self.sides: list[str] = []  # where it is cut off, or where it was when it was last seen
        self._armed = False
        self._setting: object = None
        self._seen_since: float | None = None
        self._missing_since: float | None = None
        self._cut_since: float | None = None
        self._whole_since: float | None = None

    def look(self, now: float, sides: Iterable[str] | None, setting: object = None) -> str:
        """The next picture: the edges the object is cut off at (none: it is whole), None when it is not seen. setting:
        exposure and gain; when they were changed and it is not seen since, that is why, and no alarm. Returns what has just
        become so: "cut", "gone", "back" (after "gone"), or ""."""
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

    def _not_seen(self, now: float, setting: object) -> str:
        self._seen_since = None
        if not self._armed or self.state == "gone":
            return ""
        if setting != self._setting:
            self.reset()
            return ""
        self._missing_since = now if self._missing_since is None else self._missing_since
        if now - self._missing_since < GONE_S:
            return ""
        self.state = "gone"
        return "gone"
