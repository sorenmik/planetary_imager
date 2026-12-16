"""Bullseye view of the collimation state: where the error is now, its recent scatter, and the screws."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme

GREEN = QColor(60, 190, 90)
YELLOW = QColor(210, 190, 60)
RED = QColor(200, 70, 60)


@dataclass
class ScrewMark:
    label: str  # "#1"
    highlight: bool = False
    note: str = ""  # e.g. "⟳ 0.10 turn"
    response: tuple[float, float] | None = None  # learned effect of +1 turn, in error units


@dataclass
class TargetState:
    good: float  # inner (green) ring radius, in error units
    warn: float  # yellow ring radius
    span: float  # radius of the whole target
    unit: str = ""
    current: tuple[float, float] | None = None
    trail: list[tuple[float, float, float]] = field(default_factory=list)  # (x, y, age 0..1)
    screws: list[ScrewMark] = field(default_factory=list)
    learn_turn: float = 0.125  # response arrows are drawn for this turn


class CollimationTarget(QWidget):
    """Error vector on a bullseye. Same orientation as the live image (x right, y down)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(220, 220)
        self.state: TargetState | None = None

    def set_state(self, st: TargetState | None) -> None:
        self.state = st
        self.update()

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), theme.BG_QCOLOR)
        st = self.state
        c = QPointF(self.width() / 2, self.height() / 2)
        R = min(self.width(), self.height()) / 2 - 8
        if st is None or R < 20:
            p.setPen(QColor(150, 150, 150))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "no measurement")
            return
        k = R / st.span

        def pt(x: float, y: float) -> QPointF:
            r = math.hypot(x, y)
            if r * k > R:  # off the scale: pin to the rim
                x, y = x / r * st.span, y / r * st.span
            return QPointF(c.x() + x * k, c.y() + y * k)

        # zones: red outside, yellow, green
        p.setPen(Qt.PenStyle.NoPen)
        for rad, col in ((st.span, RED), (st.warn, YELLOW), (st.good, GREEN)):
            fill = QColor(col)
            fill.setAlpha(55)
            p.setBrush(fill)
            p.drawEllipse(c, rad * k, rad * k)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for rad, col in ((st.good, GREEN), (st.warn, YELLOW)):
            p.setPen(QPen(col, 1))
            p.drawEllipse(c, rad * k, rad * k)
        p.setPen(QPen(QColor(90, 90, 90), 1))
        p.drawEllipse(c, R, R)
        p.drawLine(c + QPointF(-R, 0), c + QPointF(R, 0))
        p.drawLine(c + QPointF(0, -R), c + QPointF(0, R))
        p.setFont(QFont(self.font().family(), 8))
        p.setPen(QColor(150, 150, 150))
        p.drawText(c + QPointF(st.good * k + 2, -3), f"{st.good * (100 if st.unit == '%' else 1):g}")
        p.drawText(c + QPointF(st.warn * k + 2, -3), f"{st.warn * (100 if st.unit == '%' else 1):g}")

        # learned screws: arrows from the centre showing what one clockwise learning turn does
        for s in st.screws:
            col = QColor(255, 220, 0) if s.highlight else QColor(180, 180, 180)
            if s.response is not None:
                v = (s.response[0] * st.learn_turn, s.response[1] * st.learn_turn)
                end = pt(*v)
                p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 150), 1.5, Qt.PenStyle.DashLine))
                p.drawLine(c, end)
                ang = math.atan2(end.y() - c.y(), end.x() - c.x())
                for da in (2.6, -2.6):
                    p.drawLine(end, end + QPointF(7 * math.cos(ang + da), 7 * math.sin(ang + da)))
                # what one clockwise turn does, and the turn to make if this screw is in the advice
                lines = [(s.label, 11, True), (s.note, 10, True)] if s.note else [(s.label + " ⟳", 11, True)]
                self._box(p, end, ang, lines, col, s.highlight, gap=4)

        # recent measurements (fading), then the current (averaged) value
        for x, y, age in st.trail:
            col = QColor(220, 220, 255, int(30 + 170 * (1 - age)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(pt(x, y), 2.2, 2.2)
        if st.current is not None:
            m = math.hypot(*st.current)
            col = GREEN if m < st.good else YELLOW if m < st.warn else RED
            q = pt(*st.current)
            p.setPen(QPen(QColor(255, 255, 255), 1.5))
            p.setBrush(col.lighter(130))
            p.drawEllipse(q, 7, 7)
            p.setPen(QPen(QColor(255, 255, 255, 120), 1))
            p.drawLine(c, q)
        p.end()

    def _box(self, p: QPainter, at: QPointF, a: float, lines: list, col: QColor, framed: bool, gap: float) -> None:
        """Text lines (text, point size, bold) in a dark box placed just beyond `at` in direction `a`."""
        fonts = []
        for t, size, bold in lines:
            f = QFont(self.font().family(), size)
            f.setBold(bold)
            fonts.append((t, f, QFontMetrics(f)))
        lines = fonts
        w = max(fm.horizontalAdvance(t) for t, _, fm in lines) + 10
        h = sum(fm.height() for _, _, fm in lines) + 4
        # on the side away from the centre, kept inside the widget
        cx = at.x() + math.cos(a) * (w / 2 + gap)
        cy = at.y() + math.sin(a) * (h / 2 + gap)
        x = max(1.0, min(self.width() - w - 1, cx - w / 2))
        y = max(1.0, min(self.height() - h - 1, cy - h / 2))
        p.setPen(QPen(col if framed else QColor(70, 70, 70), 1))
        p.setBrush(QColor(0, 0, 0, 190))
        p.drawRoundedRect(QRectF(x, y, w, h), 4, 4)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(col)
        ty = y + 2
        for t, font, fm in lines:
            p.setFont(font)
            p.drawText(QRectF(x, ty, w, fm.height()), Qt.AlignmentFlag.AlignCenter, t)
            ty += fm.height()

    def sizeHint(self):  # noqa: N802
        return QSize(300, 300)


def turn_text(turns: float) -> str:
    """'⟳ 0.10 turn (36°)' - clockwise seen from the front of the telescope; ⟲ counter-clockwise."""
    arrow = "⟳" if turns >= 0 else "⟲"
    return f"{arrow} {abs(turns):.2f} turn ({abs(turns) * 360:.0f}°)"
