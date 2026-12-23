"""Moon map of the mosaic tab: tonight's phase with the planned tiles on top, and the captured mosaic."""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from ..imaging.moon import MoonPhase, SkyOrientation, lit_mask
from . import theme

# tile outline / fill per status
STATUS_STYLE = {
    "pending": (QColor(255, 138, 0, 200), None),
    "done": (QColor(90, 200, 120), QColor(90, 200, 120, 45)),
    "chained": (QColor(110, 170, 255), QColor(110, 170, 255, 45)),
    "unverified": (QColor(255, 210, 70), QColor(255, 210, 70, 45)),
    "skipped": (QColor(120, 120, 120), QColor(120, 120, 120, 60)),
    "missing": (QColor(255, 90, 74), QColor(255, 90, 74, 60)),
}
LIT = np.array([205, 200, 192], np.float32)  # RGB of the sunlit surface
NIGHT = np.array([34, 34, 38], np.float32)
LIVE = QColor(255, 80, 220)  # the live plate-solved field of view and its path
OVERLAP = QColor(40, 220, 190, 85)  # where neighbouring tiles overlap


def overlap_path(rects: list[QRectF]) -> QPainterPath:
    """The area covered by two or more of the rectangles, as one path (filled once, also where three or four
    tiles meet)."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    for i, a in enumerate(rects):
        for b in rects[i + 1:]:
            c = a.intersected(b)
            if c.width() > 0 and c.height() > 0:
                path.addRect(c)
    return path.simplified()


class MoonMapView(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.plan = None
        self.phase: MoonPhase | None = None
        self.orient = SkyOrientation()
        self.current: int | None = None  # index of the tile being taken
        self.brightest: int | None = None  # index of the tile predicted to be the brightest (☀)
        self.mosaic: tuple[QImage, QRectF] | None = None  # captured image and its rect in moon px
        self._disk_key = None
        self._disk: QImage | None = None
        self.fov: np.ndarray | None = None  # 4x2 corners (moon px) of the newest plate-solved field
        self.track: np.ndarray | None = None  # Nx2 solved field centres (moon px), oldest first
        self.fov_fresh = False

    def set_live(self, fov: np.ndarray | None, track: np.ndarray | None, fresh: bool = False) -> None:
        """The live plate-solved field of view (solid when just solved, dashed when it is the last known
        one) and the path its centre took."""
        self.fov, self.track, self.fov_fresh = fov, track, fresh
        self.update()

    def set_plan(self, plan, phase: MoonPhase | None, orient: SkyOrientation, current: int | None = None) -> None:
        self.plan, self.phase, self.orient, self.current = plan, phase, orient, current
        self.update()

    def set_mosaic(self, img8: np.ndarray | None, valid: np.ndarray | None = None,
                   rect: QRectF | None = None) -> None:
        """Captured mosaic (uint8 gray) drawn where ``valid``, over ``rect`` (moon px)."""
        if img8 is None or rect is None:
            self.mosaic = None
        else:
            h, w = img8.shape
            rgba = np.empty((h, w, 4), np.uint8)
            rgba[..., :3] = img8[..., None]
            rgba[..., 3] = np.where(valid, 255, 0) if valid is not None else 255
            self.mosaic = (QImage(rgba.data, w, h, 4 * w, QImage.Format.Format_RGBA8888).copy(), rect)
        self.update()

    # ----------------------------------------------------------------------- drawing
    def _disk_image(self, size: int) -> QImage | None:
        """The Moon at tonight's phase, as seen on the sensor (size x size px)."""
        if self.phase is None:
            return None
        key = (size, self.phase, self.orient)
        if key != self._disk_key:
            c = (size - 1) / 2
            y, x = np.mgrid[0:size, 0:size].astype(np.float32) - c
            r = size / 2
            lit = lit_mask(x, y, r, self.phase, self.orient)
            mu = np.sqrt(np.clip(1 - (x * x + y * y) / (r * r), 0, 1))
            inside = (x * x + y * y) <= r * r
            shade = (0.55 + 0.45 * mu ** 0.5)[..., None]
            rgb = np.where(lit[..., None], LIT * shade, NIGHT)
            rgba = np.zeros((size, size, 4), np.uint8)
            rgba[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
            rgba[..., 3] = np.where(inside, 255, 0)
            self._disk = QImage(rgba.data, size, size, 4 * size, QImage.Format.Format_RGBA8888).copy()
            self._disk_key = key
        return self._disk

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        self._paint(p, self.width(), self.height())
        p.end()

    def to_image(self, width: int = 900, height: int = 900, scale: float = 2.0) -> QImage:
        """The map as it is drawn on screen, as an image (width x height logical px, scale x as many pixels:
        the same look as on screen, sharp)."""
        img = QImage(int(width * scale), int(height * scale), QImage.Format.Format_RGB32)
        img.setDevicePixelRatio(scale)
        p = QPainter(img)
        p.setFont(self.font())
        self._paint(p, width, height)
        p.end()
        return img

    def extent(self) -> tuple[float, float]:
        """Half width and half height (moon px) of what the map shows: the Moon and every tile."""
        plan = self.plan
        tiles = plan.tiles
        hw = max([abs(t.x) + plan.tile_w / 2 for t in tiles] + [plan.radius_px]) * 1.04
        hh = max([abs(t.y) + plan.tile_h / 2 for t in tiles] + [plan.radius_px]) * 1.04
        return hw, hh

    def _paint(self, p: QPainter, W: int, H: int) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(QRectF(0, 0, W, H), theme.BG_QCOLOR)
        plan = self.plan
        if plan is None:
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRectF(0, 0, W, H), Qt.AlignmentFlag.AlignCenter, "Connect a camera to see the plan")
            return
        R = plan.radius_px
        hw, hh = self.extent()
        s = min(W / (2 * hw), H / (2 * hh))
        cx, cy = W / 2, H / 2

        def to_screen(x: float, y: float) -> QPointF:
            return QPointF(cx + x * s, cy + y * s)

        def rect(x: float, y: float, w: float, h: float) -> QRectF:
            return QRectF(cx + (x - w / 2) * s, cy + (y - h / 2) * s, w * s, h * s)

        # the Moon at tonight's phase
        d = max(16, int(2 * R * s))
        disk = self._disk_image(min(d, 900))
        if disk is not None:
            p.drawImage(rect(0, 0, 2 * R, 2 * R), disk)
        else:
            p.setPen(QPen(QColor(theme.MUTED), 1))
            p.drawEllipse(to_screen(0, 0), R * s, R * s)
        # what has been captured so far
        if self.mosaic is not None:
            img, r = self.mosaic
            p.drawImage(QRectF(cx + r.x() * s, cy + r.y() * s, r.width() * s, r.height() * s), img)
        # tiles
        small = plan.tile_w * s < 22
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, min(11.0, plan.tile_h * s / 5.0)))
        font.setBold(True)
        rects = [rect(t.mx if t.mx is not None else t.x, t.my if t.my is not None else t.y, plan.tile_w,
                      plan.tile_h) for t in plan.tiles]  # where each tile is (measured once it is taken)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(OVERLAP)
        p.drawPath(overlap_path(rects))
        for t, r in zip(plan.tiles, rects):
            pen_c, fill = STATUS_STYLE.get(t.status, STATUS_STYLE["pending"])
            p.setPen(QPen(pen_c, 1))
            p.setBrush(fill if fill is not None else Qt.BrushStyle.NoBrush)
            p.drawRect(r)
        if not small:  # after all the fills, so no tile covers another's number
            for t, r in zip(plan.tiles, rects):
                pen_c = STATUS_STYLE.get(t.status, STATUS_STYLE["pending"])[0]
                _draw_label(p, font, r.center(), str(t.index + 1), pen_c)
        if self.brightest is not None and 0 <= self.brightest < len(plan.tiles):
            r = rects[self.brightest]
            rad = max(3.0, min(9.0, 0.12 * min(r.width(), r.height())))
            c = r.center()  # just left of the tile's number, on its line: always inside the tile
            gap = 0.5 * QFontMetricsF(font).horizontalAdvance(str(self.brightest + 1)) + 1.8 * rad if not small else 0
            _draw_sun(p, QPointF(c.x() - gap, c.y()), rad)
        if self.current is not None and 0 <= self.current < len(plan.tiles):
            t = plan.tiles[self.current]
            p.setPen(QPen(QColor(theme.ORANGE_HI), 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect(t.x, t.y, plan.tile_w, plan.tile_h))
        self._draw_live(p, to_screen)
        self._draw_compass(p)

    def _draw_live(self, p: QPainter, to_screen) -> None:
        if self.track is not None and len(self.track):
            pts = [to_screen(float(x), float(y)) for x, y in self.track]
            path = QColor(LIVE)
            path.setAlpha(200)
            p.setPen(QPen(path, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(QPolygonF(pts))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(path)
            for q in pts:
                p.drawEllipse(q, 2.0, 2.0)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(LIVE, 1.5))
            p.drawEllipse(pts[0], 5.0, 5.0)  # where the run started
        if self.fov is not None:
            pen = QPen(LIVE, 2.5 if self.fov_fresh else 1.5)
            if not self.fov_fresh:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(QColor(255, 80, 220, 35) if self.fov_fresh else Qt.BrushStyle.NoBrush)
            p.drawPolygon(QPolygonF([to_screen(float(x), float(y)) for x, y in self.fov]))
            p.setBrush(Qt.BrushStyle.NoBrush)

    def _draw_compass(self, p: QPainter) -> None:
        o = QPointF(44, 40)
        L = 20
        col = QColor(theme.TEXT if self.orient.measured else theme.MUTED)
        for v, name in ((self.orient.north, "N"), (self.orient.east, "E")):
            tip = QPointF(o.x() + v[0] * L, o.y() + v[1] * L)
            p.setPen(QPen(col, 1.5))
            p.drawLine(o, tip)
            lab = QPointF(o.x() + v[0] * (L + 9) - 4, o.y() + v[1] * (L + 9) + 5)
            p.drawText(lab, name)
        if not self.orient.measured:
            p.setPen(QColor(theme.MUTED))
            p.drawText(QPointF(14, 88), "assumed")


def _draw_label(p: QPainter, font: QFont, c: QPointF, text: str, color: QColor) -> None:
    """Text centred on c, in color with a dark outline: readable on the lit Moon and on the night side."""
    fm = QFontMetricsF(font)
    path = QPainterPath()
    path.addText(c.x() - fm.horizontalAdvance(text) / 2, c.y() + (fm.ascent() - fm.descent()) / 2, font, text)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(0, 0, 0, 210), max(2.0, font.pointSizeF() / 4), Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(path)
    solid = QColor(color)
    solid.setAlpha(255)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(solid)
    p.drawPath(path)
    p.setBrush(Qt.BrushStyle.NoBrush)


def _draw_sun(p: QPainter, c: QPointF, rad: float) -> None:
    """A small sun (disk and eight rays): marks the brightest tile."""
    col = QColor(255, 225, 90)
    halo = QPen(QColor(0, 0, 0, 200), max(1.0, rad / 4) + 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    for pen in (halo, QPen(col, max(1.0, rad / 4), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)):
        _sun_shape(p, c, rad, pen, pen.color())
    p.setBrush(Qt.BrushStyle.NoBrush)


def _sun_shape(p: QPainter, c: QPointF, rad: float, pen: QPen, col: QColor) -> None:
    p.setPen(pen)
    p.setBrush(col)
    p.drawEllipse(c, rad * 0.55, rad * 0.55)
    for i in range(8):
        a = i * math.pi / 4
        p.drawLine(QPointF(c.x() + 0.8 * rad * math.cos(a), c.y() + 0.8 * rad * math.sin(a)),
                   QPointF(c.x() + 1.4 * rad * math.cos(a), c.y() + 1.4 * rad * math.sin(a)))
    p.setBrush(Qt.BrushStyle.NoBrush)


def mosaic_rect(canvas) -> QRectF:
    """Rect (moon px) covered by a mosaic Canvas image."""
    return QRectF(-canvas.ox, -canvas.oy, canvas.w / canvas.k, canvas.h / canvas.k)


def fmt_duration(sec: float) -> str:
    if sec < 90:
        return f"{sec:.0f} s"
    m = sec / 60
    if m < 90:
        return f"{m:.0f} min"
    return f"{int(m // 60)} h {int(round(m % 60)):02d} min"


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"

