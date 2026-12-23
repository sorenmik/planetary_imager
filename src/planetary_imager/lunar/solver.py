"""Lunar plate solving: find where an image of (part of) the Moon is, by matching it against the Moon
rendered for that moment (NASA LRO albedo and LOLA terrain, real libration and lighting).

What is known up front makes this a small search: the time (so the libration, the axis angle and the
terminator), the pixel scale (focal length and camera), and usually the image's orientation and mirroring
(the mount calibration). Left to find: where the frame is on the disk and a few degrees of rotation.
Without a known orientation every angle and both mirrorings are tried (slower).

The image and the rendering are band-passed (craters and terrain, not overall brightness) and the image
is slid over the whole rendered disk (normalised cross-correlation). The best place has to beat the
next-best clearly, else the solve is refused rather than guessed. The winner is refined at twice the
resolution in position and angle.

The rendering is kept between solves (the Moon turns and the light moves slowly), and a caller that has
followed the image since the last solve can say where the Moon is expected (`near`): then only that
neighbourhood is searched, and the whole disk only if the match there is not beyond doubt.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

import cv2
import numpy as np

from .ephemeris import MoonView
from .frame import MoonFrame
from .maps import LunarMaps
from .render import render

log = logging.getLogger(__name__)


@dataclass
class SolveSettings:
    km_per_px: float = 2.0  # working resolution of the coarse search (the reference maps hold ~1.3 km/px)
    max_template: int = 520  # longest side of the image at the working resolution (else coarser)
    angle_range_deg: float = 3.0  # with a known orientation: search +- this
    angle_step_deg: float = 1.0
    # ... and further out, a step at a time, while the best angle is the outermost tried (the camera was
    # turned since): up to this; beyond it the solve is refused rather than taken at the wrong angle
    angle_max_deg: float = 15.0
    blind_step_deg: float = 4.0  # unknown orientation: all angles at this step, both mirrorings
    min_score: float = 0.25  # normalised correlation of the band-passed images
    min_margin: float = 0.06  # how much the best place must beat the best elsewhere
    min_texture: float = 0.15  # fraction of the image that must show lit surface
    # the scale check after a solve (solve's check_scale): the match is tried at scales this far apart around
    # the place found, outward while it improves up to scale_max off the given one. A solve 3 % off the scale
    # is still accepted by the search, but placed ~15" wrong (near the limb, 10 % off: ~50"); the match
    # itself peaks sharply (about 1 % wide) at the true scale, so the place is solved again at that scale
    scale_step: float = 0.01
    scale_max: float = 0.15
    scale_tolerance: float = 0.004  # closer to the given scale than this: kept as it is
    # ... and the disk inside the limb has to match too, not only the limb's curved edge (_inside_score)
    min_inside: float = 0.3


@dataclass
class Solution:
    ok: bool
    frame: MoonFrame | None = None  # image px <-> sky <-> selenographic (in the coordinates of the input)
    score: float = 0.0
    runner_up: float = 0.0
    angle_deg: float = 0.0  # rotation found relative to the given orientation
    mirrored: bool = False  # whether the mirroring had to be swapped
    seconds: float = 0.0
    message: str = ""
    candidates: list = field(default_factory=list)  # (score, angle, mirror) of the coarse search, best first
    near: bool = False  # found by searching only around the expected place (solve's `near`)
    # the image's real scale over the one given (the scale check): 1.0 if it agreed. frame has the real one
    scale_factor: float = 1.0
    inside_score: float | None = None  # the match inside the limb (the checks; None: not checked or no room)

    @property
    def centre_selen(self) -> tuple[float, float] | None:
        """Selenographic (lat, lon) at the image centre (set by solve())."""
        return getattr(self, "_centre_selen", None)


def bandpass(img: np.ndarray, small: float = 1.0, large: float = 6.0) -> np.ndarray:
    a = img.astype(np.float32)
    return cv2.GaussianBlur(a, (0, 0), small) - cv2.GaussianBlur(a, (0, 0), large)


def _wrap180(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


def _parabola(b0: float, b1: float, b2: float) -> float:
    """Offset (in steps, -1..1) of the top of a parabola through three equally spaced values."""
    den = b0 - 2 * b1 + b2
    return float(np.clip(0.5 * (b0 - b2) / den, -1, 1)) if den < 0 else 0.0


def _turned(m: np.ndarray, deg: float, mirror: bool) -> np.ndarray:
    """px_to_sky after turning the image by deg (and mirroring it): m @ R(deg) @ F for square pixels.
    Done as the same turn on the sky, R(+-deg) @ m @ F, which is also right for an m whose px are not
    quite square (a shrunk image has a whole number of rows and columns: see small_luma)."""
    t = math.radians(deg if np.linalg.det(m) > 0 else -deg)
    r = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return r @ (m @ np.diag([-1.0, 1.0]) if mirror else m)


def _peaks(res: np.ndarray, excl: tuple[int, int]) -> tuple[float, tuple[int, int], float]:
    """Best value and place, and the best value outside a window around it."""
    _, best, _, loc = cv2.minMaxLoc(res)
    x, y = loc
    win = res[max(0, y - excl[1]):y + excl[1] + 1, max(0, x - excl[0]):x + excl[0] + 1]
    keep = win.copy()
    win[:] = -1
    _, second, _, _ = cv2.minMaxLoc(res)
    win[:] = keep
    return float(best), loc, float(second)


def _subpixel(res: np.ndarray, loc: tuple[int, int]) -> tuple[float, float]:
    x, y = loc
    dx = dy = 0.0
    if 0 < x < res.shape[1] - 1:
        a, b, c = res[y, x - 1], res[y, x], res[y, x + 1]
        d = a - 2 * b + c
        dx = 0.5 * (a - c) / d if d < 0 else 0.0
    if 0 < y < res.shape[0] - 1:
        a, b, c = res[y - 1, x], res[y, x], res[y + 1, x]
        d = a - 2 * b + c
        dy = 0.5 * (a - c) / d if d < 0 else 0.0
    return x + float(np.clip(dx, -1, 1)), y + float(np.clip(dy, -1, 1))


def _to_ref(r_px: float, view: MoonView, m: np.ndarray) -> np.ndarray:
    """2x2: px offsets from the Moon's centre in an image with px_to_sky m (arcsec, as `view` shows the
    Moon) -> in a reference of r_px px per Moon radius. (There the pole is up: east = -x, north = -y; the
    sky is turned from that by the position angle of the pole.)"""
    t = math.radians(view.p)
    r = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return -(r_px / view.radius_arcsec) * r @ m


class _Reference:
    """The Moon rendered and band-passed at one resolution (r_px: px per Moon radius), with the Moon's north
    pole up. The image's orientation, the axis' position angle and the exact apparent size come in when a
    piece is cut out (cut), so one rendering serves the solves of many minutes. box: (x0, y0, x1, y1) in px
    from the Moon's centre renders that part only (plus room for the field to drift), None the whole disk."""

    PAD = 24  # px around what is asked for: the band-pass reaches about this far

    def __init__(self, view: MoonView, maps: LunarMaps, r_px: float,
                 box: tuple[float, float, float, float] | None = None) -> None:
        self.view, self.maps, self.r_px = view, maps, r_px
        lim = int(r_px) + self.PAD  # nothing but sky beyond
        x0, y0, x1, y1 = -lim, -lim, lim, lim
        if box is not None:
            grow = self.PAD + int(max(box[2] - box[0], box[3] - box[1])) // 8
            x0, y0 = max(x0, math.floor(box[0]) - grow), max(y0, math.floor(box[1]) - grow)
            x1, y1 = min(x1, math.ceil(box[2]) + grow), min(y1, math.ceil(box[3]) + grow)
        self.origin = (x0, y0)
        # the part that is right: all but a rim at the cut edges (band-pass of a cut-off picture), and
        # everything past the edges that lie in the sky
        inf = float("inf")
        self.valid = (-inf if x0 <= -lim else x0 + self.PAD, -inf if y0 <= -lim else y0 + self.PAD,
                      inf if x1 >= lim else x1 - self.PAD, inf if y1 >= lim else y1 - self.PAD)
        s = view.radius_arcsec / r_px
        shape = (max(1, y1 - y0 + 1), max(1, x1 - x0 + 1))
        pole_up = render(replace(view, p=0.0), maps, np.array([[-s, 0.0], [0.0, -s]]), (-x0, -y0), shape)
        self.img = bandpass(pole_up)
        self.sd = float(self.img[self.img != 0].std()) if np.any(self.img) else 1.0

    def fits(self, view: MoonView, maps: LunarMaps, r_px: float,
             box: tuple[float, float, float, float] | None) -> bool:
        """Good for this view (libration within ~0.3 km on the ground, the Sun within 0.1 deg) and place?"""
        v, inf = self.view, float("inf")
        if maps is not self.maps or abs(self.r_px / r_px - 1) > 0.01 or abs(v.l - view.l) > 0.01 \
                or abs(v.b - view.b) > 0.01 or abs(_wrap180(v.sun_l - view.sun_l)) > 0.1 \
                or abs(v.sun_b - view.sun_b) > 0.1:
            return False
        x0, y0, x1, y1 = box or (-inf, -inf, inf, inf)
        f = self.r_px / r_px
        return self.valid[0] <= x0 * f and self.valid[1] <= y0 * f and x1 * f <= self.valid[2] \
            and y1 * f <= self.valid[3]

    def cut(self, view: MoonView, m: np.ndarray, centre: tuple[float, float], size: tuple[int, int]
            ) -> np.ndarray:
        """The reference as an image (w, h) with px_to_sky m and the Moon's centre at `centre` shows it,
        with faint fixed noise: where the reference is blank (sky, night side) normalised correlation
        would else find "perfect" matches."""
        a = _to_ref(self.r_px, view, m)
        t = -a @ np.asarray(centre, float) - np.asarray(self.origin, float)
        out = cv2.warpAffine(self.img, np.hstack([a, t[:, None]]), size,
                             flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_CONSTANT,
                             borderValue=0)
        n, amp = _noise(), np.float32(0.05 * self.sd)
        for y in range(0, size[1], n.shape[0]):  # (the noise repeats; added in place: these are big)
            for x in range(0, size[0], n.shape[1]):
                part = out[y:y + n.shape[0], x:x + n.shape[1]]
                part += amp * n[:part.shape[0], :part.shape[1]]
        return out


_refs: list[_Reference] = []  # the last few renderings, newest first (a whole disk at 2 km/px is 12 MB)
_refs_lock = threading.Lock()  # (solves run in the tracker's and in the mosaic's thread)
_noise_tile: np.ndarray | None = None


def _reference(view: MoonView, maps: LunarMaps, r_px: float,
               box: tuple[float, float, float, float] | None = None) -> _Reference:
    with _refs_lock:
        for r in _refs:
            if r.fits(view, maps, r_px, box):
                _refs.remove(r)
                _refs.insert(0, r)
                return r
    r = _Reference(view, maps, r_px, box)
    with _refs_lock:
        _refs.insert(0, r)
        del _refs[4:]
    return r


def _noise() -> np.ndarray:
    """Fixed noise (the same for every solve), 1024 px square."""
    global _noise_tile
    if _noise_tile is None:
        _noise_tile = np.random.default_rng(0).standard_normal((1024, 1024), dtype=np.float32)
    return _noise_tile


class _Search:
    """The image at one working resolution, to slide over the reference."""

    def __init__(self, img: np.ndarray, view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray, k: float
                 ) -> None:
        self.view, self.maps = view, maps
        h, w = img.shape
        self.tw, self.th = max(8, int(round(w * k))), max(8, int(round(h * k)))
        self.k = k  # working px per image px, about: exactly kx along x and ky along y (whole sizes)
        self.kx, self.ky = self.tw / w, self.th / h
        self.m = px_to_sky @ np.diag([1 / self.kx, 1 / self.ky])  # arcsec per working px
        small = cv2.resize(img.astype(np.float32), (self.tw, self.th), interpolation=cv2.INTER_AREA)
        self.templ = bandpass(small)
        lit = small > 0.15 * float(np.percentile(small, 99.5))
        self.texture = float(lit.mean())
        self.r_px = view.radius_arcsec / math.sqrt(abs(np.linalg.det(self.m)))
        # the whole disk, padded so the image may hang over the limb by up to half its size
        self.side = int(2 * self.r_px + max(self.tw, self.th) + 8)

    def match(self, deg: float, mirror: bool, near: tuple[np.ndarray, float] | None = None
              ) -> tuple[float, tuple[float, float], float]:
        """The image turned by deg (and mirrored) against the reference: (best score, the Moon's centre in
        image px there, best score elsewhere).

        near None: the whole disk. near = (sky, margin): only where the image centre shows the sky offset
        `sky` (arcsec east, north of the Moon's centre), +- margin image px."""
        m = _turned(self.m, deg, mirror)
        if near is None:
            side = self.side
            c = np.array([(side - 1) / 2, (side - 1) / 2])
            size, box = (side, side), None
            excl = (max(4, self.tw // 4), max(4, self.th // 4))
        else:
            sky, margin = near
            mw = max(1, int(round(margin * self.k)))
            size = (self.tw + 2 * mw, self.th + 2 * mw)
            # the Moon's centre (maybe far outside) for this turn, the image in the middle of the window
            c = mw + np.array([(self.tw - 1) / 2, (self.th - 1) / 2]) - np.linalg.solve(m, sky)
            excl = (max(4, min(self.tw // 4, mw // 2)), max(4, min(self.th // 4, mw // 2)))
            a = _to_ref(self.r_px, self.view, m)
            corners = (np.array([[0, 0], [size[0], 0], [0, size[1]], [size[0], size[1]]]) - c) @ a.T
            box = (*corners.min(axis=0), *corners.max(axis=0))
        ref = _reference(self.view, self.maps, self.r_px, box).cut(self.view, m, c, size)
        res = cv2.matchTemplate(ref, self.templ, cv2.TM_CCOEFF_NORMED)
        # a (near) perfect score only comes from a flat window (division by ~0), never from real terrain
        cv2.patchNaNs(res, -1.0)  # (in place; np.nan_to_num also makes several full-size passes for inf)
        res[res > 0.995] = -1.0  # (+inf included)
        best, loc, second = _peaks(res, excl)
        x, y = _subpixel(res, loc)
        return best, ((c[0] - x + 0.5) / self.kx - 0.5, (c[1] - y + 0.5) / self.ky - 0.5), second

    def matches(self, trials: list[tuple[float, bool]], near: tuple[np.ndarray, float] | None = None
                ) -> list[tuple]:
        """(score, angle, mirror, Moon centre, score elsewhere) of each (angle, mirror)."""
        def one(t: tuple[float, bool]) -> tuple:
            best, centre, second = self.match(float(t[0]), t[1], near)
            return best, float(t[0]), t[1], centre, second
        if near is not None or len(trials) < 3:
            return [one(t) for t in trials]
        # whole-disk matches take up to 0.1 s each: a few side by side (OpenCV releases the GIL). Each
        # needs about 20 bytes per px of the search: not more than ~250 MB at a time
        _reference(self.view, self.maps, self.r_px)  # (rendered once, not by every thread)
        with ThreadPoolExecutor(max(1, min(4, int(12e6 / self.side ** 2)))) as ex:
            return list(ex.map(one, trials))


def _runner_up(results: list[tuple], search: _Search) -> float:
    """What the best of `results` (sorted, best first) has to beat: the best elsewhere in its own map, or
    another orientation that put the image elsewhere: its middle, that is. (The Moon's centre is no measure: it may
    be far outside a small image, and swings away when the image is turned about the same place.)"""
    mid = np.array([(search.tw - 1) / 2, (search.th - 1) / 2])

    def place(r: tuple) -> np.ndarray:  # what the image's middle shows, arcsec from the Moon's centre
        c = (np.asarray(r[3]) + 0.5) * (search.kx, search.ky) - 0.5
        return _turned(search.m, r[1], r[2]) @ (mid - c)

    _, _, mir, _, runner = results[0]
    here = place(results[0])
    reach = max(search.tw, search.th) / 4 * math.sqrt(abs(np.linalg.det(search.m)))
    for r in results[1:]:
        if r[2] != mir or math.dist(place(r), here) > reach:
            return max(runner, r[0])
    return runner


def _scale_peak(img: np.ndarray, view: MoonView, maps: LunarMaps, m: np.ndarray, k: float, deg: float,
                mirror: bool, sky_c: np.ndarray, s: SolveSettings, max_steps: int | None = None
                ) -> tuple[float | None, float]:
    """The scale (a factor on m) at which the image matches best around the place found (the image centre
    at sky offset sky_c, turned by deg), and that score; None for the factor if the best is still at the
    end of the range (up to max_steps steps, else s.scale_max). The image is shrunk by k times the factor,
    so every trial sees the reference at the same resolution (the cached rendering serves them all)."""
    step = 1 + s.scale_step
    top = max_steps if max_steps is not None else max(2, int(round(math.log(1 + s.scale_max) / math.log(step))))
    margin = 48 / k  # room for the place to move with the scale (it moved ~40 coarse px at 10 % off)
    scores: dict[int, float] = {}

    def at(j: int) -> float:
        if j not in scores:
            f = step ** j
            scores[j] = _Search(img, view, maps, m * f, k * f).match(deg, mirror, (sky_c, margin))[0]
        return scores[j]

    lo, hi = -min(2, top), min(2, top)
    for j in range(lo, hi + 1):
        at(j)
    while True:  # outward while the best is the outermost tried
        j = max(scores, key=scores.get)
        if j == hi and hi < top:
            hi += 1
            at(hi)
        elif j == lo and lo > -top:
            lo -= 1
            at(lo)
        else:
            break
    if j in (lo, hi):
        return None, scores[j]
    return step ** (j + _parabola(scores[j - 1], scores[j], scores[j + 1])), scores[j]


def _inside_score(img: np.ndarray, view: MoonView, maps: LunarMaps, frame: MoonFrame, k: float,
                  limb_px: float = 12.0) -> float | None:
    """How well the image matches the reference where it solved, on the disk only, away from the limb
    (normalised correlation of the band-passed images). The limb is a strong curved edge that matches in
    many places at many scales; what is inside has to match too. None: too little disk in view to say."""
    srch = _Search(img, view, maps, frame.px_to_sky, k)
    cx, cy = frame.centre
    c = np.array([(cx + 0.5) * srch.kx - 0.5, (cy + 0.5) * srch.ky - 0.5])  # the Moon's centre, working px
    ref = _reference(view, maps, srch.r_px).cut(view, srch.m, c, (srch.tw, srch.th))
    ys, xs = np.mgrid[0:srch.th, 0:srch.tw]
    d = np.stack([xs - c[0], ys - c[1]], axis=-1) @ srch.m.T  # arcsec from the Moon's centre
    inside = np.hypot(d[..., 0], d[..., 1]) < view.radius_arcsec * (1 - limb_px / srch.r_px)
    if inside.mean() < 0.05:
        return None
    t, r = srch.templ[inside], ref[inside]
    t, r = t - t.mean(), r - r.mean()
    den = float(np.sqrt((t * t).sum() * (r * r).sum()))
    return float((t * r).sum()) / den if den > 0 else 0.0


# an image showing less of the Moon than this along its shorter side is not always solved (90 % at 90 km, all from
# 140 km, on the simulator): a refusal then says so
SMALL_FIELD_KM = 120.0


def solve(img: np.ndarray, view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray,
          known_orientation: bool = True, settings: SolveSettings | None = None,
          near: tuple[tuple[float, float], float] | None = None, check_scale: bool = True) -> Solution:
    """Find the Moon in `img` (2-D, any brightness scale). px_to_sky: image px -> sky arcsec (east, north)
    with the best-known orientation and mirroring, at the scale the optics give (the px need not be square:
    a shrunk image's are not quite). known_orientation=False searches all angles and both mirrorings.

    near: (where the Moon's centre is expected in image px, the runner-up score of the last whole-disk
    solve of this field): from following the image since a solve with this px_to_sky. Then only the
    surroundings of that place are searched (much faster). The whole disk is searched after all unless the
    match there is as clear as a whole-disk one has to be.

    check_scale: after a solve, check that the image matches best at the scale given. If it is a little off
    (a Barlow factor not quite the one set), the image is solved again at the scale it matches best
    (Solution.scale_factor says by how much); if the best scale cannot be found, the solve is refused
    rather than placed wrongly. Off for measuring the scale (measure_scale), which wants every scale's own
    solve."""
    s = settings or SolveSettings()
    sol = _solve(img, view, maps, px_to_sky, known_orientation, s, near)
    if check_scale and sol.ok:
        sol = _check_scale(img, view, maps, px_to_sky, s, sol)
    km = view.km_per_arcsec * math.sqrt(abs(np.linalg.det(np.asarray(px_to_sky, float))))
    h, w = (n * km for n in img.shape[:2])
    if not sol.ok and min(h, w) < SMALL_FIELD_KM and not sol.message.startswith("too little"):
        sol.message += f". The image shows only {w:.0f} × {h:.0f} km of the Moon: a larger image size helps"
    return sol


def _check_scale(img: np.ndarray, view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray, s: SolveSettings,
                 sol: Solution) -> Solution:
    """The solve `sol`, if the image matches best at the scale given; solved again at the scale it does match, if
    that is a little off; or refused (see solve)."""
    t0 = time.monotonic() - sol.seconds
    m = np.asarray(px_to_sky, float)
    h, w = img.shape[:2]
    mid = np.array([(w - 1) / 2, (h - 1) / 2])
    scale = math.sqrt(abs(np.linalg.det(m)))
    k = min(1.0, scale * view.km_per_arcsec / s.km_per_px, s.max_template / max(w, h))
    def refused(message: str) -> Solution:
        return Solution(False, score=sol.score, runner_up=sol.runner_up, angle_deg=sol.angle_deg,
                        mirrored=sol.mirrored, seconds=time.monotonic() - t0, candidates=sol.candidates,
                        message=message)

    def checked(final: Solution) -> Solution:
        """The final solve, if what is inside the limb matches there too."""
        inside = _inside_score(img, view, maps, final.frame, k)
        final.inside_score = inside
        final.seconds = time.monotonic() - t0
        if inside is not None and inside < s.min_inside:
            return refused(f"no clear match inside the limb (score {inside:.2f})")
        return final

    sky_c = np.array([float(v) for v in sol.frame.sky_of(*mid)])
    f, _ = _scale_peak(img, view, maps, m, k, sol.angle_deg, sol.mirrored, sky_c, s)
    if f is None:
        return refused(f"the image scale looks more than {s.scale_max:.0%} off the one set")
    if abs(math.log(f)) < math.log(1 + s.scale_tolerance):
        return checked(sol)
    # solved again at the scale the image matches, over the whole disk: the place found at the wrong scale
    # may be off by more than a near search allows (at the limb, where the curved edge matches at any scale)
    turned = _turned(m, sol.angle_deg, sol.mirrored)
    again = _solve(img, view, maps, turned * f, True, s, None)
    f2 = None
    if again.ok:  # ... and that scale confirmed there (a step to either side)
        sky_a = np.array([float(v) for v in again.frame.sky_of(*mid)])
        f2, _ = _scale_peak(img, view, maps, turned * f, k, again.angle_deg, again.mirrored, sky_a, s, 1)
    if f2 is None or abs(math.log(f2)) > math.log(1 + s.scale_step):
        return refused(f"the image scale looks {f - 1:+.1%} off the one set, but no clear match there")
    again.scale_factor = f
    again.angle_deg += sol.angle_deg
    again.mirrored = sol.mirrored
    again.near = sol.near
    again.message = f"solved (the image scale is {f - 1:+.1%} off the one set)"
    return checked(again)


def _solve(img: np.ndarray, view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray, known_orientation: bool,
           s: SolveSettings, near: tuple[tuple[float, float], float] | None) -> Solution:
    """solve() without the scale check."""
    t0 = time.monotonic()
    m = np.asarray(px_to_sky, float)
    scale = math.sqrt(abs(np.linalg.det(m)))  # arcsec per image px
    km_img = scale * view.km_per_arcsec
    k = min(1.0, km_img / s.km_per_px)
    h, w = img.shape[:2]
    k = min(k, s.max_template / max(w, h))
    coarse = _Search(img, view, maps, m, k)
    if coarse.texture < s.min_texture:
        return Solution(False, message=f"too little lit surface in view ({coarse.texture:.0%})",
                        seconds=time.monotonic() - t0)
    mid = np.array([(w - 1) / 2, (h - 1) / 2])
    step = s.angle_step_deg
    results = []
    if near is not None and known_orientation:
        # around the expected place, at the known angle and a step to either side. Trusted only when the
        # known angle is the best, the place is well inside the window, and the match beats both the rest
        # of the window and what the whole disk had to offer elsewhere the last time (else a wrong
        # expectation could pass with the best of a few wrong places)
        margin = max(32, max(coarse.tw, coarse.th) // 4) / k
        results = coarse.matches([(0.0, False), (-step, False), (step, False)],
                                 (m @ (mid - np.asarray(near[0], float)), margin))
        runner = max(near[1], _runner_up(sorted(results, key=lambda r: -r[0]), coarse))
        best = results[0][0]
        if best < max(r[0] for r in results) or math.dist(results[0][3], near[0]) > margin / 2 \
                or best < s.min_score or best - runner < s.min_margin:
            results = []
    windowed = bool(results)
    if not windowed:
        n = int(round(s.angle_range_deg / step))
        if known_orientation:
            trials = [(i * step, False) for i in range(-n, n + 1)]
        else:  # every angle at half the resolution, then a normal search around the three best
            sweep = _Search(img, view, maps, m, k / 2)
            found = sweep.matches([(float(a), mir) for mir in (False, True)
                                   for a in np.arange(0.0, 360.0, s.blind_step_deg)])
            found.sort(key=lambda r: -r[0])
            trials = sorted({(round(a + i * step, 3) % 360, mir) for _, a, mir, *_ in found[:3]
                             for i in range(-n // 2 - 1, n // 2 + 2)})
        results = coarse.matches(trials)
        results.sort(key=lambda r: -r[0])
        if known_orientation:
            # the best angle is the outermost tried: the true one may lie beyond (the image would then be
            # placed at a wrong angle, its centre off by many arcsec): go on outward while it improves
            lo, hi, top = -n, n, int(round(s.angle_max_deg / step))
            while True:
                i = int(round(results[0][1] / step))
                if i == hi and hi < top:
                    hi += 1
                    nxt = hi
                elif i == lo and lo > -top:
                    lo -= 1
                    nxt = lo
                else:
                    break
                results = sorted(results + coarse.matches([(nxt * step, False)]), key=lambda r: -r[0])
            if abs(i) >= top:
                return Solution(False, score=results[0][0], angle_deg=results[0][1], seconds=time.monotonic() - t0,
                                message=f"orientation more than {s.angle_max_deg:.0f}° off the expected")
        runner = _runner_up(results, coarse)
    best, deg, mir, centre, _ = results[0]
    cands = [(round(r[0], 3), r[1], r[2]) for r in results[:5]]
    if best < s.min_score or best - runner < s.min_margin:
        return Solution(False, score=best, runner_up=runner, angle_deg=deg, mirrored=mir,
                        seconds=time.monotonic() - t0, candidates=cands,
                        message=f"no clear match (score {best:.2f}, next {runner:.2f})")
    # the angle between the tried ones (the peak is only about a degree wide on a big image): a parabola
    # through the neighbours, then a check at twice the resolution a quarter step around it. From here on
    # only around the place found (the image centre's place on the sky, which a turn leaves alone)
    sky_c = _turned(m, deg, mir) @ (mid - np.asarray(centre))
    def coarse_at(d: float) -> float:
        for r in results:
            if r[2] == mir and abs(_wrap180(r[1] - d)) < 1e-6:
                return r[0]
        return coarse.match(d, mir, (sky_c, 4 / k))[0]
    d0 = deg + _parabola(coarse_at(deg - step), best, coarse_at(deg + step)) * step
    deg_f, score_f = deg, best
    fine_k = min(1.0, 2 * k)
    fine = _Search(img, view, maps, m, fine_k) if fine_k > k * 1.2 else coarse
    q = step / 4
    there = (sky_c, 4 / k)  # room for the coarse position error
    tried = [fine.match(d, mir, there)[0] for d in (d0 - q, d0, d0 + q)]
    d1 = d0 + _parabola(*tried) * q
    b, c_f, _ = fine.match(d1, mir, there)
    # accept the refinement only if it puts the image centre where the coarse search did (on the sky;
    # the Moon's centre itself may be far outside the image, where a small turn moves it a lot)
    sky_f = _turned(m, d1, mir) @ (mid - np.asarray(c_f))
    if np.hypot(*(sky_f - sky_c)) < 3 * scale / k:
        centre, score_f, deg_f = c_f, b, d1
    frame = MoonFrame(view, _turned(m, deg_f, mir), (float(centre[0]), float(centre[1])))
    sol = Solution(True, frame, score_f, runner, deg_f, mir, time.monotonic() - t0, "solved", cands,
                   near=windowed)
    lat, lon, on = frame.selen_of((w - 1) / 2, (h - 1) / 2)
    sol._centre_selen = (float(lat), float(lon)) if bool(on) else None
    return sol


# --------------------------------------------------------------------------- the image scale
SCALE_COARSE = SolveSettings(km_per_px=4.0)  # coarse enough that a solve 5 % off the scale still succeeds
SCALE_COARSE_STEP = 1.05
SCALE_FINE_STEP = 1.01
SCALE_FINE_STEPS = 4  # each side of the coarse result: covers half a coarse step and more


@dataclass
class ScaleSolve:
    """The image's real scale, found by plate solving at many scales (measure_scale)."""
    ok: bool
    factor: float = 1.0  # real arcsec per px over the px_to_sky given
    solution: Solution | None = None  # the solve at that scale
    curve: list = field(default_factory=list)  # (factor, score, ok) of every solve, in the order made
    seconds: float = 0.0
    message: str = ""


def _peak(curve: list[tuple[float, float, bool]]) -> float | None:
    """The factor of the best score: a parabola through it and its neighbours (in log factor: the steps
    are equal there); None if the best is at an end."""
    pts = sorted((f, s) for f, s, _ in curve)
    i = max(range(len(pts)), key=lambda j: pts[j][1])
    if i == 0 or i == len(pts) - 1:
        return None
    (f0, s0), (f1, s1), (f2, s2) = pts[i - 1:i + 2]
    step = (math.log(f2) - math.log(f0)) / 2
    return math.exp(math.log(f1) + _parabola(s0, s1, s2) * step)


def refine_scale(img: np.ndarray, view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray,
                 stop=lambda: False) -> ScaleSolve:
    """The fine part of measure_scale: px_to_sky (orientation known, scale within ~3 %) solved at scales a
    percent apart; the best score's place, between the steps. Also for more frames of the same field."""
    t0 = time.monotonic()
    m = np.asarray(px_to_sky, float)
    curve, sols = [], {}
    for j in range(-SCALE_FINE_STEPS, SCALE_FINE_STEPS + 1):
        if stop():
            return ScaleSolve(False, curve=curve, seconds=time.monotonic() - t0, message="stopped")
        f = SCALE_FINE_STEP ** j
        sol = solve(img, view, maps, m * f, check_scale=False)
        curve.append((f, sol.score if sol.ok else 0.0, sol.ok))
        sols[f] = sol
    f = _peak(curve)
    if f is None:
        best = max(curve, key=lambda c: c[1])
        return ScaleSolve(False, best[0], sols[best[0]], curve, time.monotonic() - t0,
                          "the best match is at the end of the scales tried" if best[2] else "no clear match")
    sol = solve(img, view, maps, m * f, check_scale=False)
    if not sol.ok:
        return ScaleSolve(False, f, sol, curve, time.monotonic() - t0, sol.message)
    return ScaleSolve(True, f, sol, curve, time.monotonic() - t0, "measured")


def measure_scale(img: np.ndarray, view: MoonView, maps: LunarMaps, px_to_sky: np.ndarray,
                  known_orientation: bool = True, lo: float = 0.6, hi: float = 1.6,
                  progress=lambda text: None, stop=lambda: False) -> ScaleSolve:
    """The real image scale of a Moon image whose px_to_sky (the scale from the focal length set) may be
    off by a factor lo..hi, as with a Barlow whose real factor depends on how far the sensor is from it.

    A solve only succeeds within a few percent of the right scale, so the scale is searched: first at a
    coarse resolution (4 km/px: 5 % off still solves) at scales 5 % apart, then around the best of those
    at the solver's own resolution 1 % apart, and the best score's place found between the steps. Without
    a known orientation the coarse solves try every angle (about 0.5 s each instead of 0.1 s).
    progress(text) says how far it is; stop() ends it early."""
    t0 = time.monotonic()
    m = np.asarray(px_to_sky, float)
    n_lo = math.floor(math.log(lo) / math.log(SCALE_COARSE_STEP))
    n_hi = math.ceil(math.log(hi) / math.log(SCALE_COARSE_STEP))
    # the given scale first and then ever further from it: a known orientation is found early
    order = sorted(range(n_lo, n_hi + 1), key=lambda i: (abs(i), i))
    curve, best = [], None
    for done, i in enumerate(order):
        if stop():
            return ScaleSolve(False, curve=curve, seconds=time.monotonic() - t0, message="stopped")
        f = SCALE_COARSE_STEP ** i
        progress(f"coarse search: scale {f:.2f}× ({done + 1} of {len(order)})")
        sol = solve(img, view, maps, m * f, known_orientation=known_orientation, settings=SCALE_COARSE,
                    check_scale=False)
        if done == 0 and not sol.ok and sol.message.startswith("too little"):
            return ScaleSolve(False, curve=curve, seconds=time.monotonic() - t0, message=sol.message)
        curve.append((f, sol.score if sol.ok else 0.0, sol.ok))
        if sol.ok and (best is None or sol.score > best[1].score):
            best = (f, sol)
    if best is None:
        return ScaleSolve(False, curve=curve, seconds=time.monotonic() - t0,
                          message=f"no clear match at any scale from {lo:g}× to {hi:g}× the one set")
    f0, sol0 = best
    progress(f"fine search around {f0:.2f}×")
    # the coarse solve's turn and mirroring at the scale it was solved at (conformal: the given matrix
    # may be a little skewed, the solve only turned it)
    m0 = sol0.frame.px_to_sky
    fine = refine_scale(img, view, maps, m0, stop)
    fine.factor *= f0
    fine.curve = curve + [(f * f0, s, o) for f, s, o in fine.curve]
    fine.seconds = time.monotonic() - t0
    return fine
