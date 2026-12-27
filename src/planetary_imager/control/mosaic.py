"""Moon mosaic: grid planner, feature-registered canvas and the automatic executor.

Coordinates: "moon px" are binned sensor pixels in the camera's axes, origin at the Moon's
centre (as initially pointed). A tile position T is where the *sensor centre* points.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

import cv2
import numpy as np

from ..capture.engine import CaptureEngine, FrameTap, RecordSpec
from ..capture.naming import capture_dir
from ..hardware.camera import Frame
from ..hardware.mount import Mount
from ..imaging.autoexpose import AutoExposure, AutoExposureSettings, ExposureLevel, measure_level
from ..imaging.debayer import bin2_luma
from ..imaging.moon import MoonPhase, SkyOrientation, lit_mask
from ..notices import OutsideError, tell
from .field import SkyAngle, sensor_turn, wrap180

if TYPE_CHECKING:
    from ..lunar.frame import MoonFrame

log = logging.getLogger(__name__)

NO_PICTURES = "no pictures from the camera"
# a tile less than this bright, against the ones around it, was taken behind clouds (the brightness of overlapping tiles
# agrees within a few % under a clear sky; half the light is one magnitude: haze, or the Moon getting low, takes less)
CLOUDED = 0.5
# tiles beside each other share at least this much of their side, whatever is asked for: over a narrower strip there are too
# few craters to join them by, and the few % that a GoTo misses by would leave a gap
MIN_OVERLAP = 0.10
TAKEN = ("done", "chained", "unverified")  # the states of a tile that is recorded, with a picture that is worth having


# --------------------------------------------------------------------------- planning
@dataclass
class Tile:
    index: int
    row: int
    col: int
    x: float  # planned centre, moon px
    y: float
    status: str = "pending"  # pending | done | chained | unverified | skipped (night, sky) | missing (behind clouds)
    mx: float | None = None  # measured centre
    my: float | None = None
    score: float | None = None
    file: str | None = None
    rotation_deg: float = 0.0  # how far the field had turned against the first tile (alt-az, meridian flip)
    # how much light came through, against the first tile (from where the tiles overlap): clouds. None: not known
    clear: float | None = None


@dataclass
class MosaicPlan:
    tiles: list[Tile]
    tile_w: int
    tile_h: int
    radius_px: float
    rows: int  # rows that have tiles
    min_overlap: float  # neighbours overlap at least this much (fraction of a tile): as asked for, but no less than MIN_OVERLAP
    overlap_range: tuple[float, float] = (0.0, 0.0)  # smallest and largest overlap of neighbours in this plan


LitTest = Callable[[np.ndarray, np.ndarray], np.ndarray]  # (x, y) moon px -> lit?


def moon_lit_test(radius_px: float, phase: MoonPhase, orient: SkyOrientation) -> LitTest:
    return lambda x, y: lit_mask(x, y, radius_px, phase, orient)


def _fit(span: float, size: float, min_overlap: float, slack: float = 0.0) -> list[float]:
    """Centres (from the middle of the span) of the fewest tiles of `size` that cover `span` with at least
    min_overlap between neighbours, spread evenly: the outer tiles end at the span's ends. `slack`: how much
    of the span may be left uncovered (split over both ends) rather than add a tile for it; the tiles then
    reach as far as they can with min_overlap."""
    need = max(size, span - slack)
    n = math.ceil((need - size) / ((1 - min_overlap) * size) - 1e-9) + 1
    if n == 1:
        return [0.0]
    used = min(span, size + (n - 1) * (1 - min_overlap) * size)
    step = (used - size) / (n - 1)
    return [-(used - size) / 2 + i * step for i in range(n)]


def plan_mosaic(moon_diam_arcsec: float, arcsec_per_px: float, tile_w: int, tile_h: int,
                min_overlap: float = 0.2, phase: MoonPhase | None = None,
                orientation: SkyOrientation | None = None, limb_margin: float = 0.0) -> MosaicPlan:
    """Tiles covering the Moon, fitted row by row: the fewest rows that span the Moon's height, and in each
    row the fewest tiles that span what the rows nearer the middle leave of the Moon there. Neighbours overlap by
    at least min_overlap (MIN_OVERLAP if that is more): wherever the Moon goes on past the edge of a tile, it goes
    on in one that shares that much of its width and height with it. With ``phase`` only the sunlit part counts:
    each row covers the pieces of sunlit Moon in it (a crescent can have two, its horns), the tiles of the top and
    bottom rows are moved in toward the light as far as their own sunlit part (and its margin) allows, and
    the rows span either the sunlit height or the whole disk, whichever needs fewer tiles. So no tile only
    grazes the limb or lies mostly on the night side.
    limb_margin: how far past the limb (and the terminator) the tiles reach, as a fraction of the tile's
    shorter side, so GoTo and plate-solving errors do not cut them off. ``orientation`` says where north and
    east are on the sensor (for the sunlit side)."""
    R = moon_diam_arcsec / arcsec_per_px / 2
    m = max(0.0, limb_margin) * min(tile_w, tile_h)
    min_overlap = max(MIN_OVERLAP, min_overlap)
    Rp = R + m  # the disk the tiles must cover
    lit: LitTest = lambda x, y: x * x + y * y <= R * R  # noqa: E731
    if phase is None:
        cells = _plan_rows(0.0, 2 * Rp, R, m, None, tile_w, tile_h, min_overlap)
    else:
        lit = moon_lit_test(R, phase, orientation or SkyOrientation())  # the real disk
        g = np.linspace(-R, R, 500)
        gx, gy = np.meshgrid(g, g)
        mask = lit(gx, gy)
        if mask.sum() < 0.001 * mask.size:  # nothing, or a few stray samples: new Moon
            return MosaicPlan([], tile_w, tile_h, R, 0, min_overlap)
        on_y = g[mask.any(axis=1)]
        y0, y1 = max(-Rp, on_y.min() - m), min(Rp, on_y.max() + m)
        # rows over the sunlit height (usually best) or over the whole disk: whichever needs fewer tiles, then
        # whichever puts more of its tiles on sunlit Moon
        best = None
        for yc, span in (((y0 + y1) / 2, y1 - y0), (0.0, 2 * Rp)):
            cells = _plan_rows(yc, span, R, m, lit, tile_w, tile_h, min_overlap)
            key = (len(cells), -_mean_lit(cells, lit, tile_w, tile_h))
            if best is None or key < best[0]:
                best = (key, cells)
        cells = best[1]
    order = _order_from_centre(cells, tile_w, tile_h, min_overlap)
    tiles = [Tile(i, r, c, x, y) for i, (r, c, x, y) in enumerate(order)]
    overlaps = [shared for _, _, shared in _seams(_centres(cells), lit, tile_w, tile_h, min_overlap)]
    rng = (min(overlaps), max(overlaps)) if overlaps else (0.0, 0.0)
    return MosaicPlan(tiles, tile_w, tile_h, R, len({r for r, _, _, _ in cells}), min_overlap, rng)


def _mean_lit(cells: list, lit: LitTest, tile_w: float, tile_h: float) -> float:
    """Mean share of the tiles that is sunlit Moon."""
    if not cells:
        return 0.0
    f = []
    for _, _, x, y in cells:
        gx, gy = np.meshgrid(np.linspace(x - tile_w / 2, x + tile_w / 2, 30),
                             np.linspace(y - tile_h / 2, y + tile_h / 2, 20))
        f.append(float(lit(gx, gy).mean()))
    return float(np.mean(f))


def _lit_runs(on: np.ndarray, xs: np.ndarray, m: float) -> list[tuple[float, float]]:
    """The separate stretches of True in `on` (sampled at xs), each widened by m; stretches whose widened
    ends meet are merged."""
    runs, start = [], None
    for i, v in enumerate(on):
        if v and start is None:
            start = i
        if start is not None and (not v or i == len(on) - 1):
            end = i if v else i - 1
            runs.append([xs[start] - m, xs[end] + m])
            start = None
    merged: list[list[float]] = []
    for a, b in runs:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def _plan_rows(yc: float, span_y: float, R: float, m: float, lit: LitTest | None, tile_w: float, tile_h: float,
               min_overlap: float) -> list:
    """Rows spanning span_y around yc, each fitted to the Moon (or its sunlit pieces) in its band: cells
    (row, col, x, y). The rows in the middle first: those further out only need what is past them."""
    Rp = R + m
    # the margin may shrink to half (each end) rather than cost a whole extra row or tile
    ys = [yc + y for y in _fit(span_y, tile_h, min_overlap, slack=m)]
    rows: dict[int, list[tuple[int, int, float, float]]] = {}
    for r in sorted(range(len(ys)), key=lambda r: abs(ys[r] - yc)):
        y = ys[r]
        prev = [t for k in (r - 1, r + 1) for t in rows.get(k, [])]  # (they cover part of this band already)
        near = max(0.0, abs(y) - tile_h / 2)  # the band's edge nearest the Moon's centre
        if near >= R:
            continue  # only the margin ring in this band: sky
        if lit is None and prev:
            near = max(near, abs(prev[0][3] + math.copysign(tile_h / 2, y - prev[0][3])))  # ... that they leave
        half = math.sqrt(max(0.0, Rp * Rp - near * near))  # the (enlarged) disk's half width in this band
        segments = [(-half, half)]
        if lit is not None:  # only the sunlit pieces not yet covered, and the margin around them
            xs = np.linspace(-half, half, 600)
            gx, gy = np.meshgrid(xs, np.linspace(y - tile_h / 2, y + tile_h / 2, 40))
            mask = lit(gx, gy)
            if mask.sum() < 0.001 * mask.size:  # nothing, or a few stray samples: night
                continue
            for _, _, px, py in prev:
                mask &= ~((np.abs(gx - px) <= tile_w / 2) & (np.abs(gy - py) <= tile_h / 2))
            on = mask.any(axis=0)
            if not on.any():
                continue  # all of it is in the rows beside already
            segments = [(max(-half, a), min(half, b)) for a, b in _lit_runs(on, xs, m)]
            # where the light goes on from a tile of those rows, the new tile must reach far enough into that one
            join, step = min_overlap * tile_w, 2 * (xs[1] - xs[0])
            for _, _, px, _ in prev:
                right, left = px + tile_w / 2, px - tile_w / 2
                segments = [(right - join if right - join < a <= right + step else a,
                             left + join if left - step <= b < left + join else b) for a, b in segments]
        fits = [[(lo + hi) / 2 + x for x in _fit(hi - lo, tile_w, min_overlap, slack=m)] for lo, hi in segments]
        rows[r] = [(r, c, x, y) for c, x in enumerate(sorted(_part(fits, segments, tile_w, min_overlap)))]
    cells = [t for r in sorted(rows) for t in rows[r]]
    ground: LitTest = lit or (lambda x, y: x * x + y * y <= R * R)
    if lit is not None:
        cells = _nudge_edge_rows(cells, lit, tile_w, tile_h, m)
        cells = _bridge(cells, ground, tile_w, tile_h, min_overlap)
    return _drop_redundant(cells, R, m, ground, tile_w, tile_h, min_overlap)


def _part(fits: list[list[float]], segments: list[tuple[float, float]], tile_w: float, min_overlap: float) -> list[float]:
    """The tiles of a row that has several pieces of sunlit Moon, each fitted for itself. Two single tiles that
    come to touch but share less than min_overlap are moved apart, each as far as it still covers its own piece."""
    for i in range(len(fits) - 1):
        a, b = fits[i], fits[i + 1]
        lack = a[-1] + tile_w - b[0]  # px they share
        if not 0 < lack < min_overlap * tile_w:
            continue
        for tiles, (lo, hi), way in ((b, segments[i + 1], 1), (a, segments[i], -1)):
            if len(tiles) == 1:
                room = lo + tile_w / 2 - tiles[0] if way > 0 else tiles[0] - (hi - tile_w / 2)
                move = min(lack, max(0.0, room))
                tiles[0] += way * move
                lack -= move
    return [x for t in fits for x in t]


# -- are neighbours joined?
def _centres(cells: list) -> np.ndarray:
    return np.array([(x, y) for _, _, x, y in cells], float).reshape(-1, 2)


def _inside(p: np.ndarray, xy: np.ndarray, size: np.ndarray) -> np.ndarray:
    """points x tiles: is the point in the tile?"""
    return (np.abs(p[:, None] - xy[None]) <= size / 2 + 1e-6 * size).all(axis=2)


def _shared(a: np.ndarray, b: np.ndarray, size: np.ndarray) -> np.ndarray:
    """a x b: the part of their side that two tiles share, the smaller one of the two directions (below 0: apart)."""
    return (1 - np.abs(a[:, None] - b[None]) / size).min(axis=2)


def _seams(xy: np.ndarray, lit: LitTest, tile_w: float, tile_h: float, min_overlap: float,
           gone: np.ndarray | None = None) -> Iterator[tuple[int, int, float]]:
    """Where the lit Moon goes on past the edge of a tile: (the tile, the one it goes on in, the overlap that joins
    them there). The overlap is what _shared tells of the two. Where tiles meet at a corner, a third one that lies
    there too can join them: then it is the smaller one of its overlaps with both. 0: a gap. gone: look only within
    the tile that was there; the rest is as it was."""
    size = np.array([tile_w, tile_h], float)
    for a in range(len(xy)) if gone is None else np.flatnonzero((np.abs(xy - gone) < size).all(axis=1)):
        near = np.flatnonzero((np.abs(xy - xy[a]) < 1.2 * size).all(axis=1))
        t = xy[near]
        mine = _shared(xy[a][None], t, size)[0]
        for axis, way in ((0, 1), (0, -1), (1, 1), (1, -1)):
            along, edge = 1 - axis, xy[a, axis] + way * size[axis] / 2
            lo, hi = xy[a, along] - size[along] / 2, xy[a, along] + size[along] / 2
            if gone is not None:
                if abs(edge - gone[axis]) > size[axis] / 2:
                    continue
                lo, hi = max(lo, gone[along] - size[along] / 2), min(hi, gone[along] + size[along] / 2)
            # places along the edge: every percent, and one between each two of the other tiles' edges, so that a
            # strip that no tile covers is found however narrow it is
            e = np.concatenate([t[:, along] - size[along] / 2, t[:, along] + size[along] / 2, [lo, hi]])
            e = np.unique(np.clip(e, lo, hi))
            u = np.concatenate([np.linspace(lo, hi, 100), (e[1:] + e[:-1]) / 2])
            q, past = np.empty((len(u), 2)), np.zeros(2)
            q[:, along], q[:, axis], past[axis] = u, edge, way * size[axis]
            q = q[lit(*q.T) & lit(*(q + 0.001 * past).T)]
            if not len(q):
                continue
            there = _inside(q + 0.001 * past, t, size)
            width = np.where(there, mine, -1.0)
            loose = width.max(axis=1) < min_overlap - 1e-6
            if loose.any():
                q, here = q[loose], np.where(_inside(q[loose], t, size), mine, -1.0)
                by_third = np.minimum(here[:, :, None], _shared(t, t, size)[None]).max(axis=1)
                w = np.where(there[loose], by_third, -1.0)
                goes_on = ~there[loose].any(axis=1)
                for f in (0.01, 0.03, 0.06, 0.1, 0.15, 0.2):  # no tile there: a gap before the next one, or the Moon's end?
                    goes_on &= lit(*(q + f * past).T)
                    w[_inside(q + f * past, t, size) & goes_on[:, None]] = 0.0
                    goes_on &= w.max(axis=1) < 0
                width[loose] = np.maximum(width[loose], w)
            best = width.argmax(axis=1)
            for b in np.unique(best):
                least = float(width[best == b, b].min())
                if least > -1e-6:  # (two that end at the same line share nothing: a gap too)
                    yield int(a), int(near[b]), max(0.0, least)


def _bridge(cells: list, lit: LitTest, tile_w: float, tile_h: float, min_overlap: float) -> list:
    """The pieces of a row are fitted for themselves, so the end of one can come to lie beside a tile of the next row
    with hardly any overlap (seldom). A tile between the two joins them."""
    cells = list(cells)
    for _ in range(20):
        xy = _centres(cells)
        loose = next(((a, b) for a, b, shared in _seams(xy, lit, tile_w, tile_h, min_overlap)
                      if shared < min_overlap - 1e-6), None)
        if loose is None:
            break
        r = cells[loose[0]][0]
        x, y = (xy[loose[0]] + xy[loose[1]]) / 2
        cells.append((r, 1 + max(c for row, c, _, _ in cells if row == r), float(x), float(y)))
    return cells


def _needed(tile: np.ndarray, others: np.ndarray, ground: LitTest, rim: np.ndarray, size: np.ndarray) -> bool:
    """Does the tile hold ground that is in none of the others? Their edges cut it into fields: each is covered or it
    is not, so no strip is too narrow to be found. rim: points of the limb, for the thin end of a horn."""
    others = others[(np.abs(others - tile) < size).all(axis=1)]
    p = rim[_inside(rim, tile[None], size)[:, 0]]
    if (~_inside(p, others, size).any(axis=1)).any():
        return True
    lo, hi = tile - size / 2, tile + size / 2
    ex, ey = (np.unique(np.concatenate([np.clip(others[:, k] + way * size[k] / 2, lo[k], hi[k]) for way in (-1, 1)]
                                       + [[lo[k], hi[k]]])) for k in (0, 1))
    x0, y0 = (g.ravel() for g in np.meshgrid(ex[:-1], ey[:-1]))
    x1, y1 = (g.ravel() for g in np.meshgrid(ex[1:], ey[1:]))
    bare = ~_inside(np.column_stack([(x0 + x1) / 2, (y0 + y1) / 2]), others, size).any(axis=1)
    bare &= (x1 - x0 > 2e-6 * size[0]) & (y1 - y0 > 2e-6 * size[1])
    x0, x1, y0, y1 = (v[bare][:, None] for v in (x0, x1, y0, y1))
    for n in (3, 16):  # (most tiles are needed, which a few points show)
        f, g = (v.ravel() for v in np.meshgrid(np.linspace(0.001, 0.999, n), np.linspace(0.001, 0.999, n)))
        if ground(x0 + f * (x1 - x0), y0 + g * (y1 - y0)).any():
            return True
    return False


def _drop_redundant(cells: list, R: float, m: float, lit: LitTest, tile_w: float, tile_h: float,
                    min_overlap: float) -> list:
    """Leave out tiles whose part of the Moon (sunlit part, with a phase), and half the margin around it, the
    other tiles cover too: e.g. a horn tip just past the row above that the row below covers anyway. But a tile that
    joins the ones around it stays: without it they must still share min_overlap wherever the Moon goes on from one to
    the other. The least sunlit tiles go first."""
    xy, size, d = _centres(cells), np.array([tile_w, tile_h], float), m / 2

    def ground(x: np.ndarray, y: np.ndarray) -> np.ndarray:  # what the tiles must still reach
        on = lit(x, y)
        for dx, dy in ((d, 0), (-d, 0), (0, d), (0, -d)) if d else ():
            on = on | lit(x + dx, y + dy)
        return on

    a = np.linspace(0, 2 * np.pi, 1440, endpoint=False)
    limb = np.column_stack([np.cos(a), np.sin(a)])
    limb = limb[lit(*(0.999 * R * limb).T)]
    rim = np.concatenate([0.999 * R * limb, (0.999 * R + d) * limb])
    gx, gy = np.meshgrid(np.linspace(-tile_w / 2, tile_w / 2, 30), np.linspace(-tile_h / 2, tile_h / 2, 30))
    keep = np.ones(len(cells), bool)
    for i in np.argsort([lit(x + gx, y + gy).sum() for x, y in xy], kind="stable"):  # the least of the Moon first
        rest = keep & (np.arange(len(cells)) != i)
        if rest.any() and not _needed(xy[i], xy[rest], ground, rim, size) and all(
                shared >= min_overlap - 1e-6
                for _, _, shared in _seams(xy[rest], lit, tile_w, tile_h, min_overlap, gone=xy[i])):
            keep = rest
    return [c for c, k in zip(cells, keep) if k]


def _nudge_edge_rows(cells: list, lit: LitTest, tile_w: float, tile_h: float, m: float) -> list:
    """Move each tile of the top and bottom rows in toward the next row, as far as its own sunlit part and
    the margin past it still allow (a tile over a thin horn of the crescent need not reach as far out as
    the row's highest light). Moving in only adds overlap with the next row, so coverage and the minimum
    overlap are kept."""
    row_y = {r: y for r, _, _, y in cells}
    rs = sorted(row_y, key=lambda r: row_y[r])
    if len(rs) < 2:
        return cells
    edges = {rs[0]: row_y[rs[1]], rs[-1]: row_y[rs[-2]]}  # edge row -> y of the row next to it
    out = []
    for r, c, x, y in cells:
        if r in edges:
            y_next = edges[r]
            gx, gy = np.meshgrid(np.linspace(x - tile_w / 2, x + tile_w / 2, 60),
                                 np.linspace(y - tile_h / 2, y + tile_h / 2, 60))
            on = lit(gx, gy)
            if on.any():
                past = m + tile_h / 59  # (the light may begin anywhere between two of the 60)
                if y_next > y:  # outer side is up (smaller y): the top edge must stay above the light + m
                    y = min(max(y, gy[on].min() - past + tile_h / 2), y_next)
                else:
                    y = max(min(y, gy[on].max() + past - tile_h / 2), y_next)
        out.append((r, c, x, y))
    return out


def _order_from_centre(cells: list, tile_w: float, tile_h: float, min_overlap: float) -> list:
    """Start at the tile nearest the centre; always continue to the nearest unvisited tile that overlaps one
    already visited, so every tile overlaps something already captured (rows need not line up)."""
    if not cells:
        return []
    reach_x, reach_y = ((1 - min_overlap) * size + 1e-6 for size in (tile_w, tile_h))

    def touch(a, b) -> bool:  # the two tiles overlap (as neighbours do, not just at a corner)
        return abs(a[2] - b[2]) <= reach_x and abs(a[3] - b[3]) <= reach_y

    left = list(cells)
    cur = min(left, key=lambda t: math.hypot(t[2], t[3]))
    out = [cur]
    left.remove(cur)
    while left:
        pool = [t for t in left if any(touch(t, v) for v in out)] or left
        nxt = min(pool, key=lambda t: (round(math.hypot((t[2] - cur[2]) / tile_w, (t[3] - cur[3]) / tile_h), 1),
                                       math.hypot(t[2], t[3])))
        out.append(nxt)
        left.remove(nxt)
        cur = nxt
    return out


# --------------------------------------------------------------------------- brightness
# (px_to_sky, centre, shape) -> image of the Moon's predicted brightness (lunar.render.render of the moment)
MoonRenderer = Callable[[np.ndarray, tuple[float, float], tuple[int, int]], np.ndarray]


def predict_tile_peaks(plan: MosaicPlan, render_moon: MoonRenderer, map_to_sky: np.ndarray,
                       size: int = 600, rim: float = 0.97, min_lit: float = 0.15) -> np.ndarray:
    """Predicted peak brightness of each tile (model units: only the ratios between tiles mean something).
    The peak is the 99.5th percentile of the tile's lit pixels, as auto exposure measures it.
    map_to_sky: moon px -> sky (east, north) arcsec, in the plan's orientation. The outermost part of the
    disk (beyond rim x the radius) is left out: the model (Lommel-Seeliger) is brightest right at the limb,
    more than the real Moon, and would pick tiles that only touch a sliver of it. Tiles with less than
    min_lit of their area on lit Moon get 0 (a field that is mostly sky is no place to set the exposure)."""
    q = size / (2.1 * plan.radius_px)  # image px per moon px
    c = (size - 1) / 2
    img = render_moon(np.asarray(map_to_sky, float) / q, (c, c), (size, size))
    yy, xx = np.ogrid[:size, :size]
    img = np.where((xx - c) ** 2 + (yy - c) ** 2 <= (rim * plan.radius_px * q) ** 2, img, 0.0)
    peaks, counts = np.zeros(len(plan.tiles)), np.zeros(len(plan.tiles))
    for i, t in enumerate(plan.tiles):
        x0, x1 = int(max(0, c + (t.x - plan.tile_w / 2) * q)), int(min(size, c + (t.x + plan.tile_w / 2) * q + 1))
        y0, y1 = int(max(0, c + (t.y - plan.tile_h / 2) * q)), int(min(size, c + (t.y + plan.tile_h / 2) * q + 1))
        lit = img[y0:y1, x0:x1]
        lit = lit[lit > 0]
        counts[i] = lit.size
        if lit.size >= 20:
            peaks[i] = float(np.percentile(lit, 99.5))
    enough = counts >= min_lit * plan.tile_w * plan.tile_h * q * q
    return np.where(enough, peaks, 0.0) if enough.any() else peaks  # (a thin crescent: every tile is a sliver)


# --------------------------------------------------------------------------- canvas
def highpass(img: np.ndarray, sigma: float = 6.0, valid: np.ndarray | None = None) -> np.ndarray:
    """Subtract the local mean; with ``valid`` the mean is mask-normalised so the mask edge
    does not create artificial structure."""
    img = img.astype(np.float32)
    if valid is None:
        return img - cv2.GaussianBlur(img, (0, 0), sigma)
    v = valid.astype(np.float32)
    num = cv2.GaussianBlur(img * v, (0, 0), sigma)
    den = cv2.GaussianBlur(v, (0, 0), sigma)
    return (img - num / np.maximum(den, 1e-3)) * v


class Canvas:
    """Downsampled mosaic in moon px * k, with weights."""

    def __init__(self, plan: MosaicPlan, k: float = 0.125, pad_px: float = 400) -> None:
        self.k = k
        half_w = max((abs(t.x) for t in plan.tiles), default=0) + plan.tile_w / 2 + pad_px
        half_h = max((abs(t.y) for t in plan.tiles), default=0) + plan.tile_h / 2 + pad_px
        self.ox, self.oy = half_w, half_h  # moon px of canvas origin offset
        self.w, self.h = int(2 * half_w * k), int(2 * half_h * k)
        self.sum = np.zeros((self.h, self.w), np.float32)
        self.wt = np.zeros((self.h, self.w), np.float32)
        self._tiles: dict[int, tuple] = {}  # what was pasted, by the tile's index

    def to_canvas(self, x: float, y: float) -> tuple[float, float]:
        return (x + self.ox) * self.k, (y + self.oy) * self.k

    def footprint(self, cx: float, cy: float, w: int, h: int) -> tuple[int, int]:
        """Top-left canvas px of a tile footprint (ds size w,h) centred at moon px (cx,cy)."""
        px, py = self.to_canvas(cx, cy)
        return int(round(px - w / 2)), int(round(py - h / 2))

    def paste(self, index: int, img_ds: np.ndarray, cx: float, cy: float, valid: np.ndarray | None = None) -> None:
        """Put tile number `index` where it belongs, averaged with the ones it overlaps. valid: 0..1 weight of each
        pixel (a turned tile has empty corners). A tile that is taken again takes the place of its first version, and
        nothing is left of that: a dim one would show as a dark rim, where the new one fades out at its edges."""
        again = index in self._tiles
        self._tiles[index] = (img_ds, cx, cy, valid)
        if not again:
            self._add(self.sum, self.wt, *self._tiles[index])
            return
        total, wt = np.zeros_like(self.sum), np.zeros_like(self.wt)  # (the window may be drawing the old ones)
        for t in self._tiles.values():
            self._add(total, wt, *t)
        self.sum, self.wt = total, wt

    def _add(self, total: np.ndarray, wt: np.ndarray, img_ds: np.ndarray, cx: float, cy: float,
             valid: np.ndarray | None) -> None:
        h, w = img_ds.shape
        x0, y0 = self.footprint(cx, cy, w, h)
        yy, xx = np.mgrid[0:h, 0:w]
        feather = np.minimum(np.minimum(xx + 1, w - xx), np.minimum(yy + 1, h - yy)).astype(np.float32)
        feather = np.clip(feather / (0.08 * min(w, h)), 0.01, 1)
        if valid is not None:
            feather = feather * valid
        cx0, cy0 = max(0, x0), max(0, y0)
        cx1, cy1 = min(self.w, x0 + w), min(self.h, y0 + h)
        if cx1 <= cx0 or cy1 <= cy0:
            return
        sl = (slice(cy0 - y0, cy1 - y0), slice(cx0 - x0, cx1 - x0))
        total[cy0:cy1, cx0:cx1] += img_ds[sl] * feather[sl]
        wt[cy0:cy1, cx0:cx1] += feather[sl]

    def image(self) -> np.ndarray:
        out = np.where(self.wt > 0, self.sum / np.maximum(self.wt, 1e-6), 0)
        return out.astype(np.float32)

    def region(self, x0: int, y0: int, w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
        img = np.zeros((h, w), np.float32)
        valid = np.zeros((h, w), np.float32)
        cx0, cy0 = max(0, x0), max(0, y0)
        cx1, cy1 = min(self.w, x0 + w), min(self.h, y0 + h)
        if cx1 > cx0 and cy1 > cy0:
            full = self.image()
            img[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0] = full[cy0:cy1, cx0:cx1]
            valid[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0] = (self.wt[cy0:cy1, cx0:cx1] > 0.2).astype(np.float32)
        return img, valid

    def to_uint8(self) -> np.ndarray:
        img = self.image()
        mx = float(np.percentile(img[self.wt > 0], 99.5)) if (self.wt > 0).any() else 1.0
        return np.clip(img / max(mx, 1e-6) * 255, 0, 255).astype(np.uint8)


@dataclass
class Registration:
    dx: float  # actual - expected, moon px
    dy: float
    score: float
    texture: float
    ok: bool
    distinct: float = 0.0  # best - second-best peak


def surface_mask(img: np.ndarray, level: float, frac: float = 0.25, margin: int = 7) -> np.ndarray:
    """1 where the image shows lit lunar surface, excluding sky, night side and a margin around
    the limb/terminator (strong, ambiguous edges that make matches slide)."""
    lit = (cv2.GaussianBlur(img.astype(np.float32), (0, 0), 3) > frac * level).astype(np.uint8)
    return cv2.erode(lit, np.ones((2 * margin + 1, 2 * margin + 1), np.uint8)).astype(np.float32)


def register(canvas: Canvas, frame_ds: np.ndarray, exp_x: float, exp_y: float, search_px: int = 48,
             min_score: float = 0.25, min_texture: float = 1.0, min_valid: int = 1500,
             min_distinct: float = 0.12, sigma: float = 3.0) -> Registration:
    """Find where frame_ds (downsampled tile) really sits on the canvas, near (exp_x, exp_y).

    texture is the high-pass RMS of the overlap in % of the surface brightness.
    """
    h, w = frame_ds.shape
    x0, y0 = canvas.footprint(exp_x, exp_y, w, h)
    templ, valid = canvas.region(x0, y0, w, h)
    valid = cv2.erode(valid, np.ones((3, 3), np.uint8))
    if valid.sum() < min_valid:
        return Registration(0, 0, 0, 0, False)
    level = float(np.percentile(templ[valid > 0], 95))
    if level <= 0:
        return Registration(0, 0, 0, 0, False)
    valid = valid * surface_mask(templ, level)
    if valid.sum() < min_valid:
        return Registration(0, 0, 0, 0, False)
    th = highpass(templ, sigma, valid=valid)
    texture = 100.0 * float(th[valid > 0].std()) / level
    if texture < min_texture:
        return Registration(0, 0, 0, texture, False)
    fh = highpass(frame_ds, sigma, valid=surface_mask(frame_ds, level, margin=3))
    m = search_px
    img = cv2.copyMakeBorder(fh, m, m, m, m, cv2.BORDER_CONSTANT, value=0)
    res = cv2.matchTemplate(img, th.astype(np.float32), cv2.TM_CCORR_NORMED, mask=valid.astype(np.float32))
    res = np.nan_to_num(res, nan=-1, posinf=-1, neginf=-1)
    # masked NCC renormalises over whatever overlap is left, so a shift that pushes most of
    # the template into the zero padding can score high by chance: weight by real overlap
    inside = cv2.copyMakeBorder(np.ones_like(fh), m, m, m, m, cv2.BORDER_CONSTANT, value=0)
    n_valid = max(1.0, float(valid.sum()))
    frac = np.clip(cv2.matchTemplate(inside, valid.astype(np.float32), cv2.TM_CCORR) / n_valid, 0, 1)
    res = res * np.sqrt(frac)
    res[frac * n_valid < min_valid] = -1
    # mild prior: large corrections need clearly better evidence than small ones
    yy, xx = np.mgrid[-m:m + 1, -m:m + 1]
    res = res - 0.1 * (xx**2 + yy**2) / (m * m)
    _, score, _, (mx, my) = cv2.minMaxLoc(res)
    # distinctiveness: best peak vs the best one outside its neighbourhood
    r2 = res.copy()
    cv2.circle(r2, (mx, my), 15, -1.0, -1)  # wider than the correlation peak (high-pass sigma 6)
    second = float(r2.max())
    distinct = float(score) - second
    on_border = mx in (0, res.shape[1] - 1) or my in (0, res.shape[0] - 1)
    # subpixel refinement (parabola)
    sx = _parabola(res, mx, my, axis=1)
    sy = _parabola(res, mx, my, axis=0)
    s = np.array([mx + sx - m, my + sy - m])
    # canvas content at template p appears at frame p + s  ->  actual footprint = expected - s
    d = -s / canvas.k
    ok = score >= min_score and distinct >= min_distinct and not on_border
    return Registration(float(d[0]), float(d[1]), float(score), texture, ok, distinct)


def _parabola(res: np.ndarray, x: int, y: int, axis: int) -> float:
    if axis == 1:
        if 0 < x < res.shape[1] - 1:
            a, b, c = res[y, x - 1], res[y, x], res[y, x + 1]
        else:
            return 0.0
    else:
        if 0 < y < res.shape[0] - 1:
            a, b, c = res[y - 1, x], res[y, x], res[y + 1, x]
        else:
            return 0.0
    den = a - 2 * b + c
    return float(0.5 * (a - c) / den) if den != 0 else 0.0


def downsample(f: Frame, k: float) -> np.ndarray:
    """The frame at k (downsampled px per frame px), exactly along both axes: the mosaic's geometry assumes
    it. For a whole-number factor (k = 0.125: 4x4 blocks of the 2x2 sums) the rows and columns that do not
    fill a block are cut off, split between both edges (the centre moves by at most half a 2x2 px, the
    same for every tile of the frame size); a frame size that divides evenly is not cut at all."""
    lum = bin2_luma(f.data)  # 0.5 scale
    f2 = k / 0.5
    n = round(1 / f2)
    if n >= 1 and abs(n * f2 - 1) < 1e-9:
        h, w = lum.shape
        ch, cw = h // n * n, w // n * n
        y0, x0 = (h - ch) // 2, (w - cw) // 2
        lum = lum[y0:y0 + ch, x0:x0 + cw]
        return cv2.resize(lum, (max(8, cw // n), max(8, ch // n)), interpolation=cv2.INTER_AREA)
    return cv2.resize(lum, (max(8, round(lum.shape[1] * f2)), max(8, round(lum.shape[0] * f2))),
                      interpolation=cv2.INTER_AREA)


def average_ds(tap: FrameTap, n: int, k: float, timeout: float = 30.0) -> tuple[np.ndarray, Frame] | None:
    """Average of the next n frames exposed entirely after this call (no frames from mid-slew)."""
    since = time.time()
    tap.clear()
    frames = tap.frames(n, timeout, since=since)
    if not frames:
        return None
    acc = np.mean([downsample(f, k) for f in frames], axis=0).astype(np.float32)
    return acc, frames[-1]


# --------------------------------------------------------------------------- executor
@dataclass
class MosaicSettings:
    moon_diam_arcsec: float = 1890.0
    min_overlap: float = 0.2  # neighbouring tiles overlap at least this much (the fit decides how much more)
    limb_margin: float = 0.10  # tiles reach this far past the limb (fraction of the tile's shorter side)
    frames_per_tile: int | None = 500
    seconds_per_tile: float | None = None
    settle_s: float = 1.5
    preview_frames: int = 6
    tolerance_frac: float = 0.05
    correct_fraction: float = 0.4  # correct when the error exceeds this fraction of the overlap
    max_corrections: int = 2
    calib_offset_arcsec: float | None = None  # None: a quarter of the field (features must stay in view)
    k: float = 0.125
    search_px: int = 48
    out_dir: str = "captures"
    debayer: bool = False
    # observer, telescope, the clock's error and its time correction for each tile's recording (the Capture
    # tab's); target, tag, limits and the debayer choice are the mosaic's own
    record_template: RecordSpec | None = None
    tracking_rate: str = "lunar"
    tracking_rate_after: str = "sidereal"  # the rate to go back to when the mosaic has ended
    phase: MoonPhase | None = None  # with a phase, only the sunlit part is covered (see skip_night)
    skip_night: bool = True
    orientation: SkyOrientation | None = None  # sensor orientation guess until the goto calibration measures it
    slew_s: float = 2.0  # typical GoTo time between neighbouring tiles (for the time estimate)
    live_solve: bool = True  # plate solve the live preview during the run (field of view and path on the map)
    live_interval_s: float = 1.0  # at most one live solve per this many seconds (none while recording)
    start_attempts: int = 3  # plate solves of the start field (fresh frames each) before the mosaic gives up
    # exposure and gain never change during the mosaic. With expose_on_brightest they are set first, by auto
    # exposure on the tile predicted to be the brightest (needs the Moon maps), so no tile is over-exposed
    expose_on_brightest: bool = True
    auto_exposure: AutoExposureSettings = field(default_factory=AutoExposureSettings)


@dataclass
class MosaicEstimate:
    tiles: int
    frames: int  # frames recorded in total
    files: int  # SER files
    bytes: int
    seconds: float
    fps: float


def estimate(plan: MosaicPlan, s: MosaicSettings, fps: float, bytes_per_frame: int) -> MosaicEstimate:
    """Frames, files, disk space and duration of a mosaic at the given frame rate (rough: slews vary)."""
    fps = max(fps, 0.1)
    n = len(plan.tiles)
    rec_s = s.frames_per_tile / fps if s.frames_per_tile else float("inf")
    if s.seconds_per_tile:
        rec_s = min(rec_s, s.seconds_per_tile)
    if not math.isfinite(rec_s):
        rec_s = 0.0
    per_frame = int(round(rec_s * fps))
    if s.frames_per_tile:
        per_frame = min(per_frame, s.frames_per_tile)
    calib = 8 * (s.slew_s + 0.2 + s.settle_s + s.preview_frames / fps + 0.3)
    return MosaicEstimate(n, per_frame * n, n if per_frame else 0, per_frame * n * bytes_per_frame,
                          calib + n * (s.slew_s + _tile_s_without_slew(s, fps, rec_s)), fps)


def _tile_s_without_slew(s: MosaicSettings, fps: float, rec_s: float) -> float:
    look = s.preview_frames / fps + 0.3  # averaged preview + registration
    return 0.2 + s.settle_s + look * 1.3 + rec_s + 0.5  # 1.3: some tiles need a correction move


def measured_slew_s(s: MosaicSettings, fps: float, tiles_s: list[float]) -> float | None:
    """What this mount really needed for a move to the next tile, from how long the tiles of a run took (None: too few):
    mounts differ by far, and the next estimate can use it."""
    if len(tiles_s) < 5:
        return None
    rec_s = min([x for x in (s.frames_per_tile / max(fps, 0.1) if s.frames_per_tile else None, s.seconds_per_tile) if x],
                default=0.0)
    return round(min(60.0, max(0.1, float(np.median(tiles_s)) - _tile_s_without_slew(s, max(fps, 0.1), rec_s))), 1)


@dataclass
class GotoCalibration:
    """Object motion (px) per coordinate arcsec: columns for +RA, +Dec."""
    G: np.ndarray
    # (cmd(2), observed(2)) of every measured GoTo, the calibration's own too: the tiles alone may lie in one row,
    # which says nothing about the other direction
    samples: list = field(default_factory=list)

    @classmethod
    def fit(cls, samples: list) -> "GotoCalibration":
        """From GoTos in at least two directions: [(commanded, observed)]."""
        cal = cls(np.eye(2))
        for cmd, obs in samples:
            cal.add_sample(cmd, obs)
        return cal

    @property
    def goto_error(self) -> float:
        """How far the measured GoTos landed from where they were sent, typically (arcsec, on each axis)."""
        if len(self.samples) < 3:
            return 0.0
        inv = np.linalg.inv(self.G)
        off = [inv @ o - c for c, o in self.samples]
        return math.sqrt(sum(float(e @ e) for e in off) / (2 * len(off) - 4))

    def command_for(self, d_px: np.ndarray) -> tuple[float, float]:
        v = np.linalg.solve(self.G, d_px)
        return float(v[0]), float(v[1])

    def add_sample(self, cmd: np.ndarray, obs: np.ndarray) -> None:
        self.samples.append((np.asarray(cmd, float), np.asarray(obs, float)))
        if len(self.samples) >= 3:
            C = np.array([s[0] for s in self.samples])
            O = np.array([s[1] for s in self.samples])
            if np.linalg.matrix_rank(C) == 2:
                G_t, *_ = np.linalg.lstsq(C, O, rcond=None)  # O = C @ G^T
                self.G = G_t.T


class MosaicRunner:
    def __init__(self, engine: CaptureEngine, mount: Mount, arcsec_per_px: float, settings: MosaicSettings,
                 log_cb: Callable[[str], None] | None = None, sky: SkyAngle | None = None,
                 solve: Callable[[np.ndarray, np.ndarray, bool], MoonFrame | None] | None = None,
                 render_moon: MoonRenderer | None = None) -> None:
        self.engine, self.mount, self.s = engine, mount, settings
        # the Moon's predicted brightness (lunar.render.render now): finds the brightest tile
        self.render_moon = render_moon
        self.brightest: int | None = None  # index of the tile the exposure was set on
        self.exposure: tuple[int, int] | None = None  # (µs, gain) used for every tile
        self.on_exposure: Callable[[int, int], None] | None = None  # the exposure was set (for the GUI)
        # lunar plate solver: (image, px_to_sky arcsec, quiet) -> where the Moon is in the image (MoonFrame), or
        # None. With it the mosaic finds where it starts on the Moon, and the live preview is solved during the
        # run (the field of view and its path on the map); without, it assumes the Moon is centred
        self.solve = solve
        self.start_offset: np.ndarray | None = None  # solved: the start field's centre from the Moon's centre (px)
        # live plate solves, in map px (the mosaic's moon px: from the Moon's centre, calibration orientation)
        self._live_lock = threading.Lock()
        self.live = None  # LiveSolver while running
        self.fov: np.ndarray | None = None  # 4x2 corners of the newest solved field
        self.fov_t = 0.0  # time.time() of that field
        self.fov_selen: tuple[float, float] | None = None  # (lat, lon) at its centre
        self.live_ok = False  # whether the newest attempt solved
        self.track: list[tuple[float, float, float]] = []  # (time, x, y) of every solved field centre
        # the sky's angle against the camera (alt-az field rotation, meridian flip): tiles are turned back
        # to the orientation the mosaic was calibrated with before they are matched and pasted
        self.sky = sky
        self._angle0: float | None = None
        self.rotation_deg = 0.0  # how far the field has turned since the calibration
        self.scale = arcsec_per_px
        self.log_cb = log_cb or (lambda m: log.info(m))
        self.orientation = settings.orientation or SkyOrientation()
        self._make_plan()
        self.cal: GotoCalibration | None = None
        self._drift = np.zeros(2)  # px the picture moved from the start to the end of the calibration
        self.current = np.zeros(2)  # measured moon-px position of the sensor centre
        self.state = "idle"
        self.current_tile: Tile | None = None
        self.todo: list[Tile] = []  # the tiles of this run (a retake: those that were missing), and how many of them
        self.tiles_s: list[float] = []  # how long each tile took
        self.n_done = 0  # it has been to
        self._t_start = 0.0  # when the mosaic was started (a retake adds to the same mosaic and files)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.on_update: Callable[[], None] | None = None
        self.out_path: Path | None = None
        self.files_prefix: Path | None = None  # <folder>/mosaic-<start time>: the run's -preview.png, -tiles.json

    def _make_plan(self) -> None:
        s, roi = self.s, self.engine.camera.roi
        phase = s.phase if s.skip_night else None
        self.plan = plan_mosaic(s.moon_diam_arcsec, self.scale, roi.w, roi.h, s.min_overlap,
                                phase=phase, orientation=self.orientation, limb_margin=s.limb_margin)
        self.canvas = Canvas(self.plan, s.k)  # verified tiles only (registration reference)
        self.canvas_all = Canvas(self.plan, s.k)  # everything captured (preview, chaining)
        self.canvas_clear = Canvas(self.plan, s.k)  # the same, each tile as bright as under the first tile's sky

    # -- control -----------------------------------------------------------------
    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="mosaic", daemon=True)
        self._thread.start()

    def missing(self) -> list[Tile]:
        """The tiles that are not there after the run: taken behind clouds, or not reached before it was stopped."""
        return [t for t in self.plan.tiles if t.status in ("missing", "pending")]

    @property
    def can_retake(self) -> bool:
        """There are tiles to take, and the run came far enough to know how."""
        return not self.active and self.cal is not None and self.exposure is not None and bool(self.missing())

    def retake(self) -> None:
        """Take the missing tiles: with the plan, the calibration, the exposure and the canvas of the mosaic they
        belong to. Only where the telescope points now is found out again (it may have moved since)."""
        if self.can_retake:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, args=(True,), name="mosaic", daemon=True)
            self._thread.start()

    def request_stop(self) -> None:
        """Stop without waiting for it. The mount is sent nowhere any more, not back to the Moon's centre either: who
        stops it wants it to stand still. (A GoTo that is under way goes on: stop the mount too.)"""
        self._stop.set()

    def stop(self) -> None:
        self.request_stop()
        self.engine.stop_recording(wait=True)
        if self._thread:
            self._thread.join(timeout=30)

    def _say(self, msg: str) -> None:
        self.log_cb(msg)

    def _notify(self) -> None:
        if self.on_update:
            try:
                self.on_update()
            except Exception:  # noqa: BLE001
                pass

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise _Stopped()

    # -- steps ---------------------------------------------------------------------
    def _goto(self, dra: float, ddec: float) -> None:
        """A relative GoTo (coordinate arcsec), until the picture is still."""
        self._check_stop()
        self.mount.goto_offset(dra, ddec)
        time.sleep(0.2)
        self.mount.wait_idle(timeout=120)
        self._sleep(self.s.settle_s)

    def _move(self, d_obj_px: np.ndarray) -> np.ndarray:
        """GoTo so the object moves by d_obj_px; returns the commanded coordinate offset."""
        cmd = np.array(self.cal.command_for(d_obj_px))
        self._goto(*cmd)
        return cmd

    def _sleep(self, s: float) -> None:
        if self._stop.wait(s):
            raise _Stopped()

    def _calibrate(self, tap: FrameTap) -> None:
        from ..imaging.tracking import phase_shift

        k, off = self.s.k, self.s.calib_offset_arcsec
        if not off:  # a quarter of the field: big enough to measure, small enough to keep features in view
            off = 0.25 * min(self.plan.tile_w, self.plan.tile_h) * self.scale
        ref = average_ds(tap, self.s.preview_frames, k)
        if ref is None:
            raise MosaicError(NO_PICTURES)
        samples: list[tuple[np.ndarray, np.ndarray]] = []
        at = np.zeros(2)  # how far the picture is from where it began (px)

        def go(cmd: np.ndarray) -> np.ndarray:
            nonlocal at
            self._goto(*cmd)
            cur = average_ds(tap, self.s.preview_frames, k)
            if cur is None:
                raise MosaicError(NO_PICTURES)
            dx, dy, resp = phase_shift(highpass(ref[0]), highpass(cur[0]))
            if resp < 0.03:
                raise MosaicError(f"calibration: no feature match (response {resp:.3f}) — is the Moon in view?")
            before, at = at, np.array([dx, dy]) / k
            samples.append((cmd, at - before))
            return at - before

        # each GoTo lands several arcsec off, so one move an axis would leave the scale and the angle a few percent
        # off, and every tile with them: there and back twice, every leg measured, and all of them fitted together
        for axis in (0, 1):
            d = np.array([off, 0.0] if axis == 0 else [0.0, off])
            go(d)
            per = float(np.hypot(*go(-2 * d))) / (2 * off)
            self._say(f"goto calibration {'RA' if axis == 0 else 'Dec'}: {per * off:.0f}px per {off:.0f}\"")
            # the picture must have moved about as far as the mount was told to (RA: less, away from the equator);
            # with a slipping clutch or a wrong scale the GoTos planned from it would go anywhere
            moved = per * self.scale
            if not (0.6 if axis else 0.5) < moved < 1.6:
                raise MosaicError(f"calibration: the picture moved {moved * 100:.0f} % of what the mount was told. Is "
                                   "the clutch tight, and are focal length and pixel size right (Setup)?")
            go(2 * d)
            go(-d)
        self.cal = GotoCalibration.fit(samples)
        self._drift = at
        ang = math.degrees(math.atan2(self.cal.G[1, 0], self.cal.G[0, 0]))
        self._say(f"goto calibration done: RA axis at {ang:.1f}° on the sensor, GoTos land about "
                  f"{self.cal.goto_error:.0f}\" off")
        self.orientation = SkyOrientation.from_object_motion(self.cal.G[:, 0], self.cal.G[:, 1])
        self._angle0 = self.sky.read() if self.sky is not None else None
        if self.s.phase is not None and self.s.skip_night:
            before = len(self.plan.tiles)
            self._make_plan()  # now with the measured orientation of the sensor
            self._say(f"plan with the measured orientation: {len(self.plan.tiles)} tiles (was {before})")

    def _run(self, again: bool = False) -> None:
        tap = self.engine.add_tap(32)
        self.state = "running"
        self.n_done, self.todo = 0, self.missing()
        placed = False  # it knows where on the Moon it is
        if not again:
            self._t_start = time.time()
        try:
            try:
                self.mount.set_tracking_rate(self.s.tracking_rate)
            except Exception:  # noqa: BLE001
                self._say("could not set tracking rate")
            if again:
                self._say(f"taking the missing tiles: {self._names(self.todo)}")
                self._same_settings()
                if self.solve is not None:  # (else it is where the run left it, as far as anyone knows)
                    self.current = self._find_start(tap, replan=False)
                placed = True
                self._start_live()
            else:
                self._say(f"plan: {len(self.plan.tiles)} tiles in {self.plan.rows} rows")
                self._usable_start_exposure(tap)
                self._calibrate(tap)
                self.current = self._find_start(tap)
                placed = True
                self._start_live()
                self._set_exposure(tap)
                self.todo = list(self.plan.tiles)  # (the plan may have been made again)
            for tile in self.todo:
                self._check_stop()
                self.current_tile = tile
                t0 = time.monotonic()
                self._do_tile(tap, tile)
                self.tiles_s.append(time.monotonic() - t0)
                self.n_done += 1
                self._notify()
            self.state = "done"
            holes = self.missing()
            self._say(f"mosaic finished, but {len(holes)} {'tile is' if len(holes) == 1 else 'tiles are'} missing "
                      f"(clouds?): {self._names(holes)}" if holes else "mosaic complete")
        except _Stopped:
            self.state = "stopped"
            self._say("mosaic stopped")
        except Exception as e:  # noqa: BLE001
            log.exception("mosaic")
            self.state = "error"
            self._say(f"mosaic error: {e}")
        finally:
            self.engine.remove_tap(tap)
            if placed and not self._stop.is_set():
                self._return_to_centre()
            if self.s.tracking_rate_after != self.s.tracking_rate:
                try:
                    self.mount.set_tracking_rate(self.s.tracking_rate_after)
                except Exception:  # noqa: BLE001 (disconnected meanwhile, or it has only one rate)
                    self._say(f"could not set the tracking rate back to {self.s.tracking_rate_after}")
            if self.live is not None:
                self.live.stop()
            self._save(self._t_start)
            self._notify()

    @staticmethod
    def _names(tiles: list[Tile]) -> str:
        """The tiles by their numbers on the map."""
        return ", ".join(str(t.index + 1) for t in tiles)

    def _same_settings(self) -> None:
        """Exposure and gain as for the other tiles."""
        cam, roi = self.engine.camera, self.engine.camera.roi
        if (roi.w, roi.h) != (self.plan.tile_w, self.plan.tile_h):
            raise MosaicError(f"the picture is {roi.w}x{roi.h} px now, the mosaic's tiles are "
                              f"{self.plan.tile_w}x{self.plan.tile_h}")
        cam.set_control("exposure", self.exposure[0])
        cam.set_control("gain", self.exposure[1])
        if self.on_exposure is not None:
            self.on_exposure(*self.exposure)

    def _sky_to_map(self) -> np.ndarray:
        """Sky (east, north) arcsec -> map px (full-sensor px, the orientation of the calibration)."""
        o = self.orientation
        return np.column_stack([o.east, o.north]) / self.scale

    def _solve_ds(self, img: np.ndarray, quiet: bool):
        """Plate solve a downsampled (s.k) frame: its MoonFrame, or None."""
        turn = self._turn_back()  # (alt-az, or after a meridian flip: the solver looks for the Moon as it lies now)
        px_to_sky = np.linalg.inv(self._sky_to_map()) @ (np.eye(2) if turn is None else turn) / self.s.k  # -> arcsec
        return self.solve(img, px_to_sky, quiet)

    def _turn_back(self) -> np.ndarray | None:
        """Frame px now -> the orientation of the calibration (field rotation since; None: none)."""
        a = self.sky.read() if self.sky is not None and self._angle0 is not None else None
        if a is None or abs(wrap180(a - self._angle0)) < 0.05:
            return None
        return np.linalg.inv(sensor_turn(self.orientation.east, self.orientation.north, wrap180(a - self._angle0)))

    def field_on_map(self, frame, shape: tuple[int, int]) -> np.ndarray:
        """Centre and the 4 corners (5x2, map px) of a solved downsampled image of `shape` (h, w). Straight
        from the image: the Moon's centre found in it, in sensor px (the tiles' coordinates), turned back
        only by the field rotation since the calibration. Not through the solver's angle, which is less
        exact than the image's own axes."""
        h, w = shape
        pts = np.array([[(w - 1) / 2, (h - 1) / 2], [-0.5, -0.5], [w - 0.5, -0.5], [w - 0.5, h - 0.5],
                        [-0.5, h - 0.5]])
        off = (pts - np.asarray(frame.centre, float)) / self.s.k
        turn = self._turn_back()
        return off if turn is None else off @ turn.T

    def _add_field(self, frame, shape: tuple[int, int], t: float) -> np.ndarray:
        pts = self.field_on_map(frame, shape)
        h, w = shape
        lat, lon, on = frame.selen_of((w - 1) / 2, (h - 1) / 2)
        with self._live_lock:
            self.fov, self.fov_t, self.live_ok = pts[1:], t, True
            self.fov_selen = (float(lat), float(lon)) if bool(on) else None
            self.track.append((t, float(pts[0, 0]), float(pts[0, 1])))
        return pts[0]

    def _find_start(self, tap: FrameTap, replan: bool = True) -> np.ndarray:
        """Where the field is on the Moon (moon px of the sensor centre), by plate solving it. Every tile is
        placed relative to this (the tiles are matched to each other, not to the Moon), so a wrong start would
        shift the whole mosaic: when it cannot be solved the mosaic stops rather than guess. The solve also
        measures the image scale; if that is off the one the optics give, the plan is made again with it (replan; not
        for a retake, which keeps the plan)."""
        if self.solve is None:  # (no Moon maps: the user was told to start at the Moon's centre)
            self._say("no plate solver: assuming the mosaic starts at the Moon's centre")
            return -self._drift  # (but for what the GoTos of the calibration left)
        frame = img = None
        for attempt in range(self.s.start_attempts):
            self._check_stop()
            got = average_ds(tap, self.s.preview_frames, self.s.k)
            if got is None:
                raise MosaicError(NO_PICTURES)
            img = got[0]
            try:
                frame = self._solve_ds(img, False)
            except Exception as e:  # noqa: BLE001
                log.exception("lunar plate solve")
                frame = None
                self._say(f"plate solve failed: {e}")
            if frame is not None:
                break
        if frame is None:
            raise MosaicError("could not find where on the Moon the telescope points (the plate solve failed "
                               f"{self.s.start_attempts} times). Check the focus and the image scale (Setup tab: "
                               "Image scale → Measure), or start from a part of the Moon with more detail")
        given = self.scale / self.s.k  # arcsec per downsampled px, as the solve was given it
        factor = math.sqrt(abs(np.linalg.det(frame.px_to_sky))) / given
        if abs(factor - 1) > 0.004 and replan:
            self.scale *= factor
            before = len(self.plan.tiles)
            self._make_plan()
            self._say(f"the image scale is {round(factor - 1, 3) + 0.0:+.1%} off the one the Setup tab gives: planned again with "
                      f"the measured scale, {len(self.plan.tiles)} tiles (was {before}). Measure it on the "
                      "Setup tab to correct it for good")
        off = self._add_field(frame, img.shape, time.time())
        self.start_offset = off
        self._say(f"start position solved: {np.hypot(*off) * self.scale / 60:.1f}′ from the Moon's centre")
        self._notify()
        return off

    def _start_live(self) -> None:
        """Plate solve the live preview for the rest of the run: the field of view and its path on the map."""
        if self.solve is None or not self.s.live_solve:
            return
        from ..lunar.live import LiveSolver

        def grab() -> np.ndarray | None:
            f = self.engine.latest()
            return downsample(f, self.s.k) if f is not None else None

        def got(res) -> None:
            if res.frame is not None:
                self._add_field(res.frame, res.shape, res.t)
            else:
                with self._live_lock:
                    self.live_ok = False
            self._notify()

        self.live = LiveSolver(grab, lambda img: self._solve_ds(img, True), got, self.s.live_interval_s,
                               paused=lambda: self.engine.recording)
        self.live.start()

    def _return_to_centre(self) -> None:
        """Point back at the Moon's centre (where the mosaic started), so the preview shows the Moon again."""
        if self.cal is None or not np.any(self.current):
            return
        try:
            dra, ddec = self.cal.command_for(self.current)  # moves the object by +current: back to the start
            self.mount.goto_offset(dra, ddec)
            time.sleep(0.2)
            self.mount.wait_idle(timeout=120)
            if self._stop.is_set():  # (on the way)
                return
            self.current = np.zeros(2)
            self._say("back at the Moon's centre")
        except Exception as e:  # noqa: BLE001
            log.exception("returning to the Moon's centre")
            if self.state != "error":  # (else the mosaic's own message has said it)
                tell(f"The mount did not go back to the Moon's centre after the mosaic: {e}")

    # -- exposure ------------------------------------------------------------------------
    def predict_peaks(self) -> np.ndarray | None:
        """Predicted peak brightness of each tile (relative), or None without the Moon model."""
        if self.render_moon is None or not self.plan.tiles:
            return None
        try:
            return predict_tile_peaks(self.plan, self.render_moon, np.linalg.inv(self._sky_to_map()))
        except Exception:  # noqa: BLE001
            log.exception("predicting the tiles' brightness")
            return None

    def _usable_start_exposure(self, tap: FrameTap) -> None:
        """Calibrating and plate solving need features: if the start field is badly over- or under-exposed,
        auto expose it first (only with expose_on_brightest: otherwise the exposure is the user's)."""
        if not self.s.expose_on_brightest:
            return
        frames = tap.frames(1, 10.0, since=time.time())
        if not frames:
            return
        lv = measure_level(frames[-1].data, frames[-1].bit_depth)
        if lv.clipped > 0.02 or lv.level < 0.1:
            self._say(f"start field {'over' if lv.clipped > 0.02 else 'under'}-exposed (level {lv.level * 100:.0f}%, "
                      f"clipped {lv.clipped * 100:.1f}%): auto exposure for the calibration first")
            self._auto_expose(tap)

    def _set_exposure(self, tap: FrameTap) -> None:
        """Fix exposure and gain for the whole mosaic: with expose_on_brightest, by auto exposure on the tile
        predicted to be the brightest (the tiles after it follow from there as usual)."""
        if self.s.expose_on_brightest:
            peaks = self.predict_peaks()
            if peaks is None or not peaks.any():
                self._say("brightest tile not known (no Moon maps): keeping the exposure as it is")
            else:
                tile = self.plan.tiles[int(np.argmax(peaks))]
                self.brightest = tile.index
                self._say(f"brightest tile: {tile.index + 1} (r{tile.row}c{tile.col}, predicted "
                          f"{peaks[tile.index] / float(np.median(peaks[peaks > 0])):.2f}× the median tile): "
                          "setting the exposure there")
                self._notify()
                target = np.array([tile.x, tile.y])
                self._move(-(target - self.current))
                self.current = target  # dead reckoning: nothing to register against yet
                lv = self._auto_expose(tap)
                if lv is not None:
                    self._say(f"auto exposure on tile {tile.index + 1}: level {lv.level * 100:.0f}%, "
                              f"clipped {lv.clipped * 100:.2f}%")
        cam = self.engine.camera
        self.exposure = (int(cam.get_control("exposure")), int(cam.get_control("gain")))
        self._say(f"exposure fixed for the whole mosaic: {self.exposure[0] / 1000:.3g} ms, gain {self.exposure[1]}")
        if self.on_exposure is not None:
            self.on_exposure(*self.exposure)

    def _auto_expose(self, tap: FrameTap, max_steps: int = 30) -> ExposureLevel | None:
        """Auto exposure on the field in view until it converges (as the Capture tab's "Auto once")."""
        cam = self.engine.camera
        ae = AutoExposure(self.s.auto_exposure)
        for _ in range(max_steps):
            self._check_stop()
            exp, gain = int(cam.get_control("exposure")), int(cam.get_control("gain"))
            frames = [f for f in tap.frames(2, 10.0, since=time.time()) if (f.exposure_us, f.gain) == (exp, gain)]
            if not frames:
                continue  # frames from before the last change
            f = frames[-1]
            ch = ae.step(f.data, f.bit_depth, exp, gain)
            if ch is None:
                break
            cam.set_control("exposure", ch[0])
            cam.set_control("gain", ch[1])
        else:
            self._say("auto exposure did not settle: using the last setting")
        return ae.last

    def _do_tile(self, tap: FrameTap, tile: Tile) -> None:
        target = np.array([tile.x, tile.y])
        cmd = self._move(-(target - self.current))
        expected_obs = -(target - self.current)
        # correct only when the error eats a large part of the overlap (coverage at risk)
        ov = self.plan.min_overlap * np.array([self.plan.tile_w, self.plan.tile_h])  # at least this much
        limit = np.maximum(self.s.correct_fraction * ov, self.s.tolerance_frac * min(self.plan.tile_w, self.plan.tile_h))
        first_tile = not (self.canvas.wt > 0).any()
        measured = target.copy()
        status = "unverified"
        pending: tuple[np.ndarray, np.ndarray] | None = None  # (error corrected for, command used)
        for attempt in range(self.s.max_corrections + 1):
            self._check_stop()
            got = average_ds(tap, self.s.preview_frames, self.s.k)
            if got is None:
                raise MosaicError(NO_PICTURES)
            img, valid = self._derotate(got[0])
            if first_tile:
                status, tile.score = "done", 1.0
                break
            reg, kind = register(self.canvas, img, target[0], target[1], self.s.search_px), "done"
            if not reg.ok and reg.texture == 0 and (self.canvas_all.wt > 0).any():
                # no verified overlap: chain onto dead-reckoned neighbours instead
                reg, kind = register(self.canvas_all, img, target[0], target[1], self.s.search_px), "chained"
            tile.score = reg.score
            if not reg.ok:
                self._say(f"tile r{tile.row}c{tile.col}: no reliable match (score {reg.score:.2f}, "
                          f"distinct {reg.distinct:.2f}, texture {reg.texture:.1f}) — dead reckoning")
                status = "unverified"
                break
            measured = target + np.array([reg.dx, reg.dy])
            err = measured - target
            if pending is not None:
                if np.hypot(*err) > 0.5 * np.hypot(*pending[0]) + 0.5 * np.hypot(*limit):
                    # the correction did not do what the two measurements imply: one of them is wrong
                    self._say(f"tile r{tile.row}c{tile.col}: inconsistent re-measurement — dead reckoning")
                    measured, status = target.copy(), "unverified"
                    break
                if kind == "done":  # the correction itself is a calibration sample
                    self.cal.add_sample(pending[1], pending[0] - err)
            elif attempt == 0 and kind == "done" and reg.score >= 0.6 and reg.distinct >= 0.15:
                # learn the true goto scale from confidently measured moves only
                obs = expected_obs - err
                if np.linalg.norm(obs - expected_obs) < 0.3 * max(1.0, float(np.linalg.norm(expected_obs))):
                    self.cal.add_sample(cmd, obs)
            status = kind
            if np.all(np.abs(err) <= limit) or attempt == self.s.max_corrections:
                break
            self._say(f"tile r{tile.row}c{tile.col}: off by {np.hypot(*err):.0f}px, correcting")
            pending = (err, self._move(err))
            measured, status = target.copy(), "unverified"
        self.current = measured
        tile.mx, tile.my = float(measured[0]), float(measured[1])
        level = float(np.percentile(img, 99.5))
        clear = 1.0 if first_tile else self._clearness(tile, img, valid, level)
        # skip tiles that show nothing at all (sky, night side). Only a safety net: the plan already leaves
        # out the night side, and lit ground near the terminator is dim (low Sun) but worth capturing
        if not first_tile and level < 0.04 * self._canvas_level():
            clouds = self._clouded(clear)
            tile.status = "missing" if clouds else "skipped"
            self._say(f"tile r{tile.row}c{tile.col}: dark, "
                      + ("though the tiles around it are not (clouds?): missing" if clouds else "skipped"))
            return
        during = self._record(tile, level)
        tile.rotation_deg = round(self.rotation_deg, 2)
        # clouds that came or went while it was recorded: what counts is what most of the recording had
        tile.clear = round(clear * during, 3) if clear is not None else None
        if self._clouded(tile.clear):
            tile.status = "missing"
            self._say(f"tile {tile.index + 1}/{len(self.plan.tiles)} r{tile.row}c{tile.col}: only "
                      f"{100 * tile.clear / self._clear_sky():.0f} % as bright as the others (clouds?): missing")
            return
        if status == "done":  # only verified positions become reference for later tiles
            self.canvas.paste(tile.index, img, measured[0], measured[1], valid)
        self.canvas_all.paste(tile.index, img, measured[0], measured[1], valid)
        self.canvas_clear.paste(tile.index, img / (clear or self._clear_sky()), measured[0], measured[1], valid)
        tile.status = status
        self._say(f"tile {tile.index + 1}/{len(self.plan.tiles)} r{tile.row}c{tile.col} {tile.status}"
                  f" (score {tile.score:.2f})")
        for t in self.plan.tiles:  # the first ones, when the clouds were there from the start and have gone
            if t.status in TAKEN and self._clouded(t.clear):
                t.status = "missing"
                self._say(f"tile {t.index + 1} is much dimmer than the tiles since (clouds?): missing")

    # -- clouds --------------------------------------------------------------------------
    def _clearness(self, tile: Tile, img: np.ndarray, valid: np.ndarray | None, level: float) -> float | None:
        """How much light comes through now, against the first tile (1: the same sky). From the lit ground that the
        tile shares with the ones it overlaps: the same ground, so it is as bright. None: nothing to tell it by."""
        h, w = img.shape
        ref, on = self.canvas_clear.region(*self.canvas_clear.footprint(tile.mx, tile.my, w, h), w, h)
        if (on > 0).any():
            top = float(np.percentile(self.canvas_clear.image()[self.canvas_clear.wt > 0.2], 99))
            lit = (on > 0) & (surface_mask(ref, top, margin=3) > 0)
            if valid is not None:
                lit &= valid > 0.99
            if lit.sum() >= 200:
                return float(np.median(img[lit]) / np.median(ref[lit]))
        # beside a missing tile, and no other: the clouds are probably still there, unless it is as bright as the others
        near = [t for t in self.plan.tiles if t is not tile and t.status == "missing"
                and abs(t.x - tile.x) < self.plan.tile_w and abs(t.y - tile.y) < self.plan.tile_h]
        return level / self._canvas_level() * self._clear_sky() if near else None

    def _clear_sky(self) -> float:
        """How much light comes through a clear sky, against the first tile: as in the clearest tiles so far. The third
        of seven or more, the second of four to six: one wrong measurement must not make clouds of all the others."""
        c = sorted((t.clear for t in self.plan.tiles if t.status in TAKEN and t.clear is not None), reverse=True)
        return c[min(2, (len(c) - 1) // 3)] if c else 1.0

    def _clouded(self, clear: float | None) -> bool:
        return clear is not None and clear < CLOUDED * self._clear_sky()

    def _derotate(self, img: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
        """Turn a (downsampled) tile back to the orientation of the calibration, about its centre, if the
        field has turned since. Returns the image and its valid area (None: untouched)."""
        a = self.sky.read() if self.sky is not None and self._angle0 is not None else None
        if a is None:
            return img, None
        d = wrap180(a - self._angle0)
        if abs(d - self.rotation_deg) > 1.0:
            self._say(f"field turned {d:+.1f}° since the calibration: tiles are turned back to match")
        self.rotation_deg = d
        if abs(d) < 0.05:
            return img, None
        k = sensor_turn(self.orientation.east, self.orientation.north, d)
        h, w = img.shape
        c = np.array([(w - 1) / 2, (h - 1) / 2])
        mat = np.hstack([k, (c - k @ c)[:, None]]).astype(np.float32)  # calibration-frame px -> frame px now
        flags = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
        out = cv2.warpAffine(img, mat, (w, h), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        valid = cv2.warpAffine(np.ones_like(img), mat, (w, h), flags=flags, borderMode=cv2.BORDER_CONSTANT,
                               borderValue=0)
        return out, valid

    def _canvas_level(self) -> float:
        valid = self.canvas.wt > 0.2
        return float(np.percentile(self.canvas.image()[valid], 99)) if valid.any() else 1.0

    def _record(self, tile: Tile, level: float = 0.0) -> float:
        """Record the tile. Returns how bright it was meanwhile, against `level` just before (the median: 0.1 when
        clouds came early on, 1 when they only passed)."""
        if not (self.s.frames_per_tile or self.s.seconds_per_tile):
            return 1.0
        done = threading.Event()
        res = {}
        base = self.s.record_template or RecordSpec()
        spec = replace(base, out_dir=self.s.out_dir, target="Moon", body="moon", tag=f"mosaic-r{tile.row:02d}c{tile.col:02d}",
                       max_frames=self.s.frames_per_tile, max_seconds=self.s.seconds_per_tile,
                       debayer=self.s.debayer,
                       extra={**base.extra, "MosaicTile": f"{tile.index + 1}/{len(self.plan.tiles)}"})
        self.engine.start_recording(spec, on_done=lambda r: (res.setdefault("r", r), done.set()))
        levels, next_look = [], time.monotonic() + 1.0
        while not done.wait(0.2):
            if self._stop.is_set():
                self.engine.stop_recording(wait=True)
                raise _Stopped()
            if level > 0 and time.monotonic() >= next_look:
                levels.append(self._level_now())
                next_look = time.monotonic() + 1.0
        if level > 0:
            levels.append(self._level_now())
        r = res.get("r")
        if r is not None and r.error:
            if not r.frames:  # (no such folder, a full disk: the next tile would fail as well)
                raise MosaicError(f"tile {tile.index + 1} could not be recorded: {r.error}")
            tell(f"The recording of mosaic tile {tile.index + 1} broke off after {r.frames} frames: {r.error}")
        if r is not None and r.path is not None:
            tile.file = str(r.path)
            self.out_path = r.path.parent
        return float(np.median(levels)) / level if levels else 1.0

    def _level_now(self) -> float:
        f = self.engine.latest()
        return float(np.percentile(downsample(f, self.s.k), 99.5)) if f is not None else 0.0

    def _save(self, t_start: float) -> None:
        try:
            d = self.out_path or capture_dir(self.s.out_dir, "Moon", t_start)  # (stopped before the first tile)
            d.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(t_start))
            self.files_prefix = d / f"mosaic-{stamp}"
            ok, png = cv2.imencode(".png", self.canvas_all.to_uint8())
            if ok:
                (d / f"mosaic-{stamp}-preview.png").write_bytes(png.tobytes())
            settings = self.s
            if settings.record_template is not None:  # (whom to ask for more lines of the .txt is no setting)
                settings = replace(settings, record_template=replace(settings.record_template, measured=None, setup=None))
            meta = {
                "started_utc": t_start, "arcsec_per_px": self.scale, "tile_w": self.plan.tile_w,
                "tile_h": self.plan.tile_h, "settings": asdict(settings),
                "exposure_us": self.exposure[0] if self.exposure else None,
                "gain": self.exposure[1] if self.exposure else None, "brightest_tile": self.brightest,
                "tiles": [asdict(t) for t in self.plan.tiles],
                # plate-solved field centres during the run: (unix time, x, y) in px from the Moon's centre
                "solved_track": [[round(t, 2), round(x, 1), round(y, 1)] for t, x, y in self.track],
            }
            (d / f"mosaic-{stamp}-tiles.json").write_text(json.dumps(meta, indent=2))
        except OSError as e:
            log.exception("saving mosaic metadata")
            tell(f"The mosaic's preview picture and list of tiles could not be saved: {e}")
        except Exception:  # noqa: BLE001
            log.exception("saving mosaic metadata")


class MosaicError(OutsideError):
    """The mosaic cannot go on; the text says why, and what to do."""


class _Stopped(Exception):
    pass
