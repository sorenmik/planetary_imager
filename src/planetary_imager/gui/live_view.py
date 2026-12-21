"""Live view widget: fast preview with overlays, zoom and click-to-pick."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from ..hardware.camera import Frame
from ..imaging.autoexpose import CLIP_LEVEL
from . import theme

CLIP_8 = math.ceil(CLIP_LEVEL * 255)  # clipped, in the 8-bit values the preview works with
ZEBRA_BGR = (110, 50, 255)  # the stripes over clipped areas (a hot red, unlike any planet or the crosshair)
ZEBRA_PERIOD = 8  # preview px from one stripe to the next (half of it coloured)
COL_CLIPPED = QColor(ZEBRA_BGR[2], ZEBRA_BGR[1], ZEBRA_BGR[0])


_THIRD = (np.arange(256) // 3).astype(np.uint8)  # the image between the stripes
_stripes: np.ndarray | None = None  # 255 on a stripe: ((x + y) % ZEBRA_PERIOD) < ZEBRA_PERIOD / 2


def _clipped_mask(img: np.ndarray) -> np.ndarray | None:
    """255 where any channel of the 8-bit BGR (or grey) image is clipped, else 0; None when nothing is."""
    if cv2.minMaxLoc(img.reshape(img.shape[0], -1))[1] < CLIP_8:
        return None
    # (one pass: inRange marks the pixels whose every channel is below the clip level)
    if img.ndim == 2:
        return cv2.bitwise_not(cv2.inRange(img, 0, CLIP_8 - 1))
    return cv2.bitwise_not(cv2.inRange(img, (0, 0, 0), (CLIP_8 - 1,) * 3))


def _stripe_pattern(h: int, w: int, shift: int) -> np.ndarray:
    """The stripes of an h x w area whose top left (x + y + phase) is `shift` (mod ZEBRA_PERIOD): a view of
    a pattern made once (it only depends on x + y)."""
    global _stripes
    s = _stripes
    if s is None or s.shape[0] < h or s.shape[1] < w + ZEBRA_PERIOD:
        hh, ww = max(h, 0 if s is None else s.shape[0]), max(w + ZEBRA_PERIOD, 0 if s is None else s.shape[1])
        s = np.where((np.arange(hh)[:, None] + np.arange(ww)[None, :]) % ZEBRA_PERIOD < ZEBRA_PERIOD // 2,
                     np.uint8(255), np.uint8(0))
        _stripes = s
    return s[:h, shift:shift + w]


def _zebra(img: np.ndarray, mask: np.ndarray, phase: int) -> None:
    """Diagonal stripes over the clipped areas (in place): coloured stripes with the image darkened between
    them, so they stand out on any colour; `phase` moves them along."""
    # (OpenCV masks: numpy's boolean indexing cost ~20 ms when most of a preview is clipped)
    x, y, w, h = cv2.boundingRect(mask)
    if w == 0:
        return
    m = cv2.threshold(mask[y:y + h, x:x + w], 0, 255, cv2.THRESH_BINARY)[1]
    on = cv2.bitwise_and(m, _stripe_pattern(h, w, (x + y + phase) % ZEBRA_PERIOD))
    off = cv2.bitwise_xor(m, on)
    roi = img[y:y + h, x:x + w]  # (a view: the copies below write into img)
    cv2.copyTo(cv2.LUT(roi, _THIRD), off, roi)
    colour = np.empty_like(roi)
    colour[:] = ZEBRA_BGR
    cv2.copyTo(colour, on, roi)


def preview_bgr(frame: Frame, max_side: int, stretch: bool = False, gamma: float = 1.0,
                mark_clipped: bool = False, phase: int = 0, info: dict | None = None) -> tuple[np.ndarray, float]:
    """Fast colour preview. Returns (uint8 BGR image, scale = preview px per frame px). With mark_clipped,
    clipped (over-exposed) areas get moving stripes; they are found before the stretch and gamma, on the
    frame's own values, and a single clipped pixel still shows when the preview is scaled down. `info`, if
    given, gets "clipped": whether any was marked."""
    # (OpenCV throughout: numpy's element-wise passes over a 6 Mpx frame, and its strided reads of every
    # other pixel, cost several times as much; this runs on the GUI thread for every displayed frame)
    d = frame.data
    if d.dtype == np.uint16:  # the top 8 bits (the offset makes OpenCV's rounding equal d >> 8)
        d = cv2.convertScaleAbs(d, alpha=1 / 256, beta=-0.498)
    if d.ndim == 3:
        img, scale = d, 1.0
    elif frame.bayer and max(d.shape) > max_side:
        # superpixel debayer at half resolution (cheap, no interpolation). Each row pair read as a
        # 2-channel image: its channels are the two Bayer columns, so cv2.split separates the planes
        h2, w2 = d.shape[0] // 2, d.shape[1] // 2
        q = d[:2 * h2, :2 * w2]
        q = (q if q.flags.c_contiguous else np.ascontiguousarray(q)).reshape(h2, 2, w2, 2)
        planes = {}
        for i, plane in enumerate((*cv2.split(np.ascontiguousarray(q[:, 0])),
                                   *cv2.split(np.ascontiguousarray(q[:, 1])))):
            planes.setdefault(frame.bayer[i], []).append(plane)
        # the greens' mean rounded down (-0.25: OpenCV rounds the halves to even)
        g = cv2.addWeighted(planes["G"][0], 0.5, planes["G"][1], 0.5, -0.25)
        img = cv2.merge([planes["B"][0], g, planes["R"][0]])
        scale = 0.5
    elif frame.bayer:
        from ..imaging.debayer import debayer

        img, scale = debayer(d, frame.bayer), 1.0
    else:  # mono: grey until it is small (turned into BGR at the end: a third of the work before that)
        img, scale = d, 1.0
    clipped = _clipped_mask(img) if mark_clipped else None
    if max(img.shape[:2]) > max_side:
        f = max_side / max(img.shape[:2])
        size = (int(img.shape[1] * f), int(img.shape[0] * f))
        img = cv2.resize(img, size, interpolation=cv2.INTER_AREA)
        if clipped is not None:  # any clipped pixel under a preview pixel marks it
            clipped = cv2.resize(clipped, size, interpolation=cv2.INTER_AREA)
        scale *= f
    # stretch and gamma as one table over the 256 levels (the image is 8-bit by now)
    lut = None
    if stretch:
        lo, hi = _percentiles(img, (0.5, 99.9))
        lut = np.clip((np.arange(256, dtype=np.float64) - lo) * (255.0 / max(1.0, hi - lo)), 0, 255
                      ).astype(np.uint8)
    if gamma != 1.0:
        g = (np.linspace(0, 1, 256) ** (1 / gamma) * 255).astype(np.uint8)
        lut = g if lut is None else g[lut]
    if lut is not None:
        img = cv2.LUT(img, lut)
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    img = np.ascontiguousarray(img)
    if clipped is not None:
        if not img.flags.writeable or img is frame.data:
            img = img.copy()
        _zebra(img, clipped, phase)
    if info is not None:
        info["clipped"] = clipped is not None
    return img, scale


def _percentiles(img: np.ndarray, qs: tuple[float, ...]) -> list[float]:
    """np.percentile(img, qs) of a uint8 image, from its histogram (no sort: ~0.5 ms instead of ~20)."""
    hist = cv2.calcHist([img.reshape(-1, 1)], [0], None, [256], [0, 256]).ravel()
    cum = np.cumsum(hist, dtype=np.int64)
    n = int(cum[-1])
    out = []
    for q in qs:
        pos = q / 100 * (n - 1)  # as numpy's default ("linear"): between the order statistics around pos
        k = int(math.floor(pos))
        a, b = np.searchsorted(cum, [k, min(k + 1, n - 1)], side="right")
        out.append(float(a + (b - a) * (pos - k)))
    return out


@dataclass
class Overlays:
    crosshair: bool = True
    marker: tuple[float, float] | None = None  # sensor px
    target: tuple[float, float] | None = None  # sensor px (lock target)
    arrows: list = field(default_factory=list)  # (sx, sy, vx, vy, QColor, label) in sensor px
    circles: list = field(default_factory=list)  # (sx, sy, r, QColor)
    texts: list = field(default_factory=list)  # strings, top-left
    crop_box: tuple[float, float, int, int] | None = None  # saved area (x, y, w, h) in sensor px
    # extra legend entries for circles/arrows: (symbol, QColor, text), symbol in {"circle", "arrow"}
    legend: list = field(default_factory=list)
    # named features (Moon tab): (sx, sy, text, QColor, bold) in sensor px, most important first; a label
    # that would overlap one already drawn is left out
    labels: list = field(default_factory=list)
    polys: list = field(default_factory=list)  # (Nx2 sensor px, QColor, closed[, width]) outlines and lines
    callout: tuple | None = None  # (sx, sy, [lines]): info box pointing at a spot

    def add_legend(self, symbol: str, color: QColor, text: str) -> None:
        if all(t != text for _, _, t in self.legend):
            self.legend.append((symbol, color, text))


# colours of the standard markers (shared by the drawing code and the legend)
COL_CROSSHAIR = QColor(255, 60, 60, 160)
COL_OBJECT = QColor(60, 255, 120)
COL_TARGET = QColor(80, 200, 255)
COL_CROP = QColor(255, 255, 255, 200)
COL_READOUT = QColor(65, 65, 65)  # dark grey: marks the edge without drawing attention


class LiveView(QWidget):
    clicked = Signal(float, float)  # left click, sensor (binned) px
    right_clicked = Signal(float, float)  # right click, sensor (binned) px

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(480, 360)
        self.setMouseTracking(True)
        self._qimg: QImage | None = None
        self._buf: np.ndarray | None = None
        self._frame: Frame | None = None
        self._pscale = 1.0
        self.zoom = 1.0
        self.overlays = Overlays()
        self.stretch = False
        self.gamma = 1.0
        self.show_legend = True
        self.mark_clipped = True  # stripes over over-exposed areas
        self.has_clipped = False  # the shown frame has some
        self._target_rect = QRectF()

    def set_frame(self, frame: Frame) -> None:
        side = int(max(self.width(), self.height()) * self.zoom * self.devicePixelRatioF())
        phase = -int(time.monotonic() * 16) % ZEBRA_PERIOD  # the stripes crawl along (about 2 per second)
        info: dict = {}
        img, sc = preview_bgr(frame, max(256, side), self.stretch, self.gamma, self.mark_clipped, phase, info)
        self.has_clipped = info.get("clipped", False)
        self._buf = img
        h, w = img.shape[:2]
        self._qimg = QImage(img.data, w, h, 3 * w, QImage.Format.Format_BGR888)
        self._frame = frame
        self._pscale = sc
        self.update()

    # -- coordinate helpers (frame px <-> widget) ---------------------------------
    def _geometry(self) -> tuple[float, float, float]:
        """(scale widget px per frame px, offset x, offset y)."""
        f = self._frame
        if f is None:
            return 1.0, 0.0, 0.0
        fw, fh = f.data.shape[1], f.data.shape[0]
        s = min(self.width() / fw, self.height() / fh) * self.zoom
        cb = self.overlays.crop_box
        if cb is not None:
            # stabilised view: keep the saved area fixed in the middle of the widget and let the
            # full read frame move behind it (its edges show how much of the margin is used)
            cx = cb[0] - f.roi.x + cb[2] / 2
            cy = cb[1] - f.roi.y + cb[3] / 2
            return s, self.width() / 2 - cx * s, self.height() / 2 - cy * s
        ox = (self.width() - fw * s) / 2
        oy = (self.height() - fh * s) / 2
        return s, ox, oy

    def sensor_to_widget(self, x: float, y: float) -> QPointF:
        s, ox, oy = self._geometry()
        r = self._frame.roi
        return QPointF(ox + (x - r.x + 0.5) * s, oy + (y - r.y + 0.5) * s)

    def wheelEvent(self, e) -> None:  # noqa: N802
        self.zoom = float(np.clip(self.zoom * (1.25 if e.angleDelta().y() > 0 else 0.8), 1.0, 8.0))
        self.update()

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802
        self.zoom = 1.0
        self.update()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        button = e.button()
        if self._frame is None or button not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            return
        s, ox, oy = self._geometry()
        fx, fy = (e.position().x() - ox) / s - 0.5, (e.position().y() - oy) / s - 0.5
        r = self._frame.roi
        if 0 <= fx < r.w and 0 <= fy < r.h:
            sig = self.clicked if button == Qt.MouseButton.LeftButton else self.right_clicked
            sig.emit(r.x + fx, r.y + fy)

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), theme.BG_QCOLOR)
        if self._qimg is None or self._frame is None:
            p.setPen(QColor(150, 150, 150))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No image — connect a camera and start preview")
            return
        s, ox, oy = self._geometry()
        fw, fh = self._frame.data.shape[1], self._frame.data.shape[0]
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, s < 2)
        p.drawImage(QRectF(ox, oy, fw * s, fh * s), self._qimg)
        o = self.overlays
        legend = []  # (symbol, colour, text), in drawing order
        if o.crop_box:
            # dim the margin (read but not saved) and outline the saved area
            bx, by, bw, bh = o.crop_box
            tl = self.sensor_to_widget(bx - 0.5, by - 0.5)
            box = QRectF(tl.x(), tl.y(), bw * s, bh * s)
            img = QRectF(ox, oy, fw * s, fh * s)
            shade = QColor(0, 0, 0, 110)
            p.fillRect(QRectF(img.left(), img.top(), img.width(), max(0.0, box.top() - img.top())), shade)
            p.fillRect(QRectF(img.left(), box.bottom(), img.width(), max(0.0, img.bottom() - box.bottom())), shade)
            p.fillRect(QRectF(img.left(), box.top(), max(0.0, box.left() - img.left()), box.height()), shade)
            p.fillRect(QRectF(box.right(), box.top(), max(0.0, img.right() - box.right()), box.height()), shade)
            p.setPen(QPen(COL_CROP, 1.5))
            p.drawRect(box)
            legend.append(("box", COL_CROP, f"Saved area {bw}×{bh} (outside: crop margin, read but not saved)"))
        # dashed outline of the full read-out image (inset half a pen so it stays visible at the widget edge)
        p.setPen(QPen(COL_READOUT, 1, Qt.PenStyle.DashLine))
        p.drawRect(QRectF(ox + 0.5, oy + 0.5, fw * s - 1, fh * s - 1))
        legend.append(("dashbox", COL_READOUT, f"Read-out image {fw}×{fh}"))
        if o.crosshair:
            p.setPen(QPen(COL_CROSSHAIR, 1, Qt.PenStyle.DashLine))
            if o.crop_box:  # centre of the saved frame (fixed on screen)
                cx, cy = self.width() / 2, self.height() / 2
            else:
                cx, cy = ox + fw * s / 2, oy + fh * s / 2
            p.drawLine(QPointF(cx, oy), QPointF(cx, oy + fh * s))
            p.drawLine(QPointF(ox, cy), QPointF(ox + fw * s, cy))
            legend.append(("dash", COL_CROSSHAIR, "Centre of saved frame" if o.crop_box else "Frame centre"))
        if o.target:
            q = self.sensor_to_widget(*o.target)
            p.setPen(QPen(COL_TARGET, 1.5))
            p.drawEllipse(q, 10, 10)
            legend.append(("ring", COL_TARGET, "Lock-on target (mount keeps the object here)"))
        if o.marker:
            q = self.sensor_to_widget(*o.marker)
            p.setPen(QPen(COL_OBJECT, 2))
            p.drawLine(q + QPointF(-8, 0), q + QPointF(8, 0))
            p.drawLine(q + QPointF(0, -8), q + QPointF(0, 8))
            legend.append(("plus", COL_OBJECT, "Detected planet centre"))
        if self.has_clipped:
            legend.append(("zebra", COL_CLIPPED, "Clipped (over-exposed): no detail left here"))
        legend += o.legend
        for sx, sy, r, col in o.circles:
            p.setPen(QPen(col, 1.5))
            p.drawEllipse(self.sensor_to_widget(sx, sy), r * s, r * s)
        for sx, sy, vx, vy, col, label in o.arrows:
            a = self.sensor_to_widget(sx, sy)
            b = a + QPointF(vx * s, vy * s)
            p.setPen(QPen(col, 2.5))
            p.drawLine(a, b)
            ang = math.atan2(vy, vx)
            for da in (2.6, -2.6):
                p.drawLine(b, b + QPointF(10 * math.cos(ang + da), 10 * math.sin(ang + da)))
            if label:
                p.drawText(b + QPointF(6, -6), label)
        self._draw_features(p, o)
        if o.texts:
            p.setFont(QFont("Consolas", 10))
            y = 18
            for t in o.texts:
                p.setPen(QColor(0, 0, 0, 200))
                p.drawText(QPointF(11, y + 1), t)
                p.setPen(QColor(235, 235, 120))
                p.drawText(QPointF(10, y), t)
                y += 16
        if self.show_legend and legend:
            self._draw_legend(p, legend)
        if self.zoom > 1:
            p.setPen(QColor(200, 200, 200))
            p.drawText(QPointF(self.width() - 60, self.height() - 10), f"{self.zoom:.1f}×")

    def _draw_features(self, p: QPainter, o: Overlays) -> None:
        """Feature outlines, labels (no overlaps; the first ones win) and the info callout."""
        if not (o.polys or o.labels or o.callout):
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        view = QRectF(self.rect())
        sc, ox, oy = self._geometry()
        img = QRectF(ox, oy, self._frame.data.shape[1] * sc, self._frame.data.shape[0] * sc)
        p.save()
        p.setClipRect(img.intersected(view))  # lines (grid) end at the image's edge
        for item in o.polys:
            pts, col, closed = item[:3]
            poly = QPolygonF([self.sensor_to_widget(float(x), float(y)) for x, y in pts])
            if not poly.boundingRect().intersects(view):
                continue
            p.setPen(QPen(col, item[3] if len(item) > 3 else 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            if closed:
                p.drawPolygon(poly)
            else:
                p.drawPolyline(poly)
        p.restore()
        font = QFont(self.font().family(), 9)
        bold = QFont(font)
        bold.setBold(True)
        taken: list[QRectF] = []
        for sx, sy, text, col, strong in o.labels:
            q = self.sensor_to_widget(sx, sy)
            p.setFont(bold if strong else font)
            fm = p.fontMetrics()
            w, h = fm.horizontalAdvance(text), fm.height()
            r = QRectF(q.x() - w / 2, q.y() - h / 2, w, h)
            if not view.contains(r) or any(r.adjusted(-3, -1, 3, 1).intersects(t) for t in taken):
                continue
            taken.append(r)
            base = QPointF(r.left(), r.top() + fm.ascent())
            p.setPen(QColor(0, 0, 0, 210))  # halo: readable on bright ground
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                p.drawText(base + QPointF(dx, dy), text)
            p.setPen(col)
            p.drawText(base, text)
        if o.callout:
            sx, sy, lines = o.callout
            q = self.sensor_to_widget(sx, sy)
            p.setPen(QPen(QColor(255, 255, 255), 1.5))
            p.drawEllipse(q, 5, 5)
            p.setFont(font)
            fm = p.fontMetrics()
            w = max(fm.horizontalAdvance(t) for t in lines) + 12
            h = fm.height() * len(lines) + 8
            x = q.x() + 12 if q.x() + 12 + w < self.width() else q.x() - 12 - w
            y = min(max(4.0, q.y() - h / 2), self.height() - h - 4)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(QRectF(x, y, w, h), 4, 4)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for i, t in enumerate(lines):
                p.setPen(QColor(255, 255, 255) if i == 0 else QColor(215, 215, 215))
                p.drawText(QPointF(x + 6, y + 4 + fm.ascent() + i * fm.height()), t)

    def _draw_legend(self, p: QPainter, items: list) -> None:
        """Small key in the bottom-left corner explaining the markers currently drawn."""
        p.setFont(QFont(self.font().family(), 9))
        fm = p.fontMetrics()
        row, sym, pad = max(16, fm.height() + 2), 22, 6
        w = sym + max(fm.horizontalAdvance(t) for _, _, t in items) + 2 * pad
        h = row * len(items) + 2 * pad
        x0, y0 = 8, self.height() - h - 8
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 160))
        p.drawRoundedRect(QRectF(x0, y0, w, h), 4, 4)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for i, (symbol, col, text) in enumerate(items):
            c = QPointF(x0 + pad + sym / 2 - 2, y0 + pad + row * i + row / 2)
            if symbol == "dash":
                p.setPen(QPen(col, 1, Qt.PenStyle.DashLine))
                p.drawLine(c + QPointF(-8, 0), c + QPointF(8, 0))
            elif symbol == "plus":
                p.setPen(QPen(col, 2))
                p.drawLine(c + QPointF(-6, 0), c + QPointF(6, 0))
                p.drawLine(c + QPointF(0, -6), c + QPointF(0, 6))
            elif symbol == "box":
                p.setPen(QPen(col, 1.5))
                p.drawRect(QRectF(c.x() - 8, c.y() - 5, 16, 10))
            elif symbol == "zebra":
                r = QRectF(c.x() - 8, c.y() - 5, 16, 10)
                p.save()
                p.setClipRect(r)
                p.fillRect(r, QColor(40, 40, 40))
                p.setPen(QPen(col, 2.5))
                for k in range(-12, 18, 5):
                    p.drawLine(QPointF(r.left() + k, r.bottom()), QPointF(r.left() + k + 10, r.top()))
                p.restore()
            elif symbol == "dashbox":
                p.setPen(QPen(col, 1, Qt.PenStyle.DashLine))
                p.drawRect(QRectF(c.x() - 8, c.y() - 5, 16, 10))
            elif symbol == "dot":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawEllipse(c, 5, 5)
                p.setBrush(Qt.BrushStyle.NoBrush)
            elif symbol in ("ring", "circle"):
                p.setPen(QPen(col, 1.5))
                p.drawEllipse(c, 6, 6)
            elif symbol == "arrow":
                p.setPen(QPen(col, 2))
                p.drawLine(c + QPointF(-8, 0), c + QPointF(8, 0))
                p.drawLine(c + QPointF(8, 0), c + QPointF(4, -4))
                p.drawLine(c + QPointF(8, 0), c + QPointF(4, 4))
            p.setPen(QColor(225, 225, 225))
            p.drawText(QPointF(x0 + pad + sym, c.y() + fm.ascent() / 2 - 1), text)
