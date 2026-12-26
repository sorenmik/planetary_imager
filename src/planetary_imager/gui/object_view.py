"""The Object view: a small simulation of the planet, the Moon or the Sun being imaged, in the top right corner
of the live view, turned and mirrored as the camera shows it.

It draws the body as it looks now (bodies.render: phase, axis tilt, Jupiter's Great Red Spot and moons,
Saturn's rings, today's sunspots), its rotation axis (dashed, "N" at the north pole), an arrow along the
equator in the direction it turns, north and east, and the moons' names. Below it: the facts the Capture tab
needs (bodies.info), and a small warning when the planned capture is longer than the rotation allows.

How it is turned (MainWindow.sky_orientation): the Moon's plate solve when there is one, else the lock-on
calibration (Mount tab), else the angle and mirroring set by hand (Setup tab, or by dragging the picture).
"""
from __future__ import annotations

import html
import logging
import math
import threading
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from . import theme
from .widgets import style, tip

if TYPE_CHECKING:
    from .main_window import MainWindow

log = logging.getLogger(__name__)

CANVAS = 232  # px, the picture
COMPASS_PX = 23  # half the width of the corner (bottom left) with the north and east arrows
REFRESH_S = 2.0  # how often the picture is drawn again
EVENTS_HOURS = 12.0  # Jupiter's moon events: how far ahead they are searched
EVENTS_EVERY = timedelta(minutes=10)  # ... and how often, in the time shown (the simulator's can jump)
# the rows shown without the details (the ⓘ button shows all)
KEY_ROWS = ("Size", "Phase", "Altitude", "Central meridian", "Great Red Spot", "Libration",
            "Sunspot groups", "Longest capture", "Jet stream")


def manual_px_to_sky(north_angle_deg: float, mirrored: bool) -> np.ndarray:
    """Unit-scale image px -> sky (east, north) when the camera's orientation is set by hand: north at
    `north_angle_deg` clockwise from up on the image, east 90° counter-clockwise from it (as on the sky seen
    directly), or clockwise when a diagonal or another mirror flips the image."""
    th = math.radians(north_angle_deg)
    north = np.array([math.sin(th), -math.cos(th)])  # image x right, y down
    east = np.array([-north[1], north[0]]) if mirrored else np.array([north[1], -north[0]])
    return np.linalg.inv(np.column_stack([east, north]))


def north_angle_of(px_to_sky: np.ndarray) -> float:
    """North's angle on the image, degrees clockwise from up (the inverse of manual_px_to_sky)."""
    north = np.linalg.inv(px_to_sky)[:, 1]
    return math.degrees(math.atan2(north[0], -north[1])) % 360.0


def is_mirrored(px_to_sky: np.ndarray) -> bool:
    """The image is mirrored against the sky seen directly (north up, east left has det > 0)."""
    return float(np.linalg.det(px_to_sky)) < 0


class _Canvas(QWidget):
    """The picture and what is drawn on it; drag to turn it (orientation set by hand)."""

    def __init__(self, owner: "ObjectView") -> None:
        super().__init__(owner)
        self.owner = owner
        self.setFixedSize(CANVAS, CANVAS)
        self.pixmap: QPixmap | None = None
        self.state: dict | None = None  # what the pixmap shows (matrices, overlays)
        self.drag_from: float | None = None
        self.drag_deg = 0.0
        self.setMouseTracking(False)

    # -- dragging (only while the orientation is set by hand) ----------------------------
    def _angle(self, pos) -> float:
        c = CANVAS / 2
        return math.degrees(math.atan2(pos.y() - c, pos.x() - c))

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.owner.manual and e.button() == Qt.MouseButton.LeftButton:
            self.drag_from = self._angle(e.position())
            self.drag_deg = 0.0
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self.drag_from is not None:
            self.drag_deg = (self._angle(e.position()) - self.drag_from + 180.0) % 360.0 - 180.0
            self.update()

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if self.drag_from is not None:
            d, self.drag_from, self.drag_deg = self.drag_deg, None, 0.0
            self.setCursor(Qt.CursorShape.OpenHandCursor if self.owner.manual else Qt.CursorShape.ArrowCursor)
            if abs(d) > 0.2:
                self.owner.turn_by(d)

    # -- painting ------------------------------------------------------------------------------
    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0))
        st = self.state
        if self.pixmap is None or st is None:
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "drawing …")
            return
        c = CANVAS / 2
        if self.drag_deg:  # turning by hand: turn what is shown at once, draw it again on release
            p.translate(c, c)
            p.rotate(self.drag_deg)
            p.translate(-c, -c)
        p.drawPixmap(0, 0, self.pixmap)
        sky_to_px = st["sky_to_px"]  # radii (east, north) -> canvas offset from the centre

        def at(e_n) -> QPointF:
            d = sky_to_px @ np.asarray(e_n, float)
            return QPointF(c + d[0], c + d[1])

        # rotation axis: dashed, through the globe, "N" at the north pole
        pole = st["pole"]
        if pole is not None:
            pen = QPen(QColor(255, 138, 0, 220), 1.4, Qt.PenStyle.DashLine)
            p.setPen(pen)
            edge = st["edge"]  # the canvas' half width, in radii
            p.drawLine(at(-min(1.22, edge - 0.15) * pole[:2]), at(min(1.22, edge - 0.15) * pole[:2]))
            p.setPen(QColor(theme.ORANGE_HI))
            q = at(min(1.33, edge - 0.06) * pole[:2])
            p.setFont(QFont(p.font().family(), 8, QFont.Weight.Bold))
            p.drawText(QRectF(q.x() - 8, q.y() - 8, 16, 16), Qt.AlignmentFlag.AlignCenter, "N")
        # direction of rotation: an arrow along the equator, in front of the globe
        arc = st["arc"]
        if arc is not None:
            pts = [at(a) for a in arc]
            path = QPainterPath(pts[0])
            for q in pts[1:]:
                path.lineTo(q)
            p.setPen(QPen(QColor(255, 200, 80, 230), 1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            a, b = pts[-2], pts[-1]
            ang = math.atan2(b.y() - a.y(), b.x() - a.x())
            head = QPolygonF([b, QPointF(b.x() - 8 * math.cos(ang - 0.45), b.y() - 8 * math.sin(ang - 0.45)),
                              QPointF(b.x() - 8 * math.cos(ang + 0.45), b.y() - 8 * math.sin(ang + 0.45))])
            p.setBrush(QColor(255, 200, 80, 230))
            p.drawPolygon(head)
            p.setBrush(Qt.BrushStyle.NoBrush)
        # labels: moons, sunspot groups, the Great Red Spot, Mars' features (moved down or up a line when
        # they would cover one already written)
        p.setFont(QFont(p.font().family(), 7))
        fm = p.fontMetrics()
        compass = QRectF(0, CANVAS - 2 * COMPASS_PX, 2 * COMPASS_PX, 2 * COMPASS_PX)
        placed: list[QRectF] = [compass]

        def write(x: float, y: float, text: str) -> None:
            r = QRectF(x, y - fm.ascent(), fm.horizontalAdvance(text), fm.height())
            step = fm.height() if y < CANVAS - 2 * fm.height() and not r.intersects(compass) else -fm.height()
            for _ in range(8):
                if not any(r.intersects(o) for o in placed):
                    break
                r.translate(0, step)
            placed.append(r)
            pen = p.pen()
            p.setPen(QColor(0, 0, 0, 200))  # a shadow: readable on a bright disk too
            p.drawText(QPointF(r.x() + 1, r.y() + fm.ascent() + 1), text)
            p.setPen(pen)
            p.drawText(QPointF(r.x(), r.y() + fm.ascent()), text)

        for lab in st["labels"]:
            q = at(lab["en"])
            inside = 4 <= q.x() <= CANVAS - 4 and 4 <= q.y() <= CANVAS - 4
            col = QColor(lab.get("colour", "#dddddd"))
            p.setPen(col)
            if inside:
                if lab.get("dot"):
                    p.setBrush(col if lab.get("lit", True) else Qt.BrushStyle.NoBrush)
                    p.drawEllipse(q, 1.8, 1.8)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                write(q.x() + 4, q.y() - 3, lab["text"])
            elif lab.get("dot"):  # a moon off the picture: a mark at the edge, pointing to it
                dx, dy = q.x() - c, q.y() - c
                k = (c - 7) / max(abs(dx), abs(dy), 1e-6)
                ex, ey = c + dx * k, c + dy * k
                ang = math.atan2(dy, dx)
                tri = QPolygonF([QPointF(ex + 5 * math.cos(ang), ey + 5 * math.sin(ang)),
                                 QPointF(ex + 4 * math.cos(ang + 2.4), ey + 4 * math.sin(ang + 2.4)),
                                 QPointF(ex + 4 * math.cos(ang - 2.4), ey + 4 * math.sin(ang - 2.4))])
                p.setBrush(col)
                p.drawPolygon(tri)
                p.setBrush(Qt.BrushStyle.NoBrush)
                tx = ex - 6 - fm.horizontalAdvance(lab["text"]) if dx > 0 else ex + 6
                ty = ey + (10 if dy < 0 else -4)
                write(min(max(tx, 2), CANVAS - 2 - fm.horizontalAdvance(lab["text"])), min(max(ty, 10), CANVAS - 3),
                      lab["text"])
        if self.drag_deg:
            p.resetTransform()
        # north and east (they turn with the picture: drawn from the matrix, after the drag)
        m = st["sky_unit_to_px"]
        if self.drag_deg:
            r = math.radians(self.drag_deg)
            m = np.array([[math.cos(r), -math.sin(r)], [math.sin(r), math.cos(r)]]) @ m
        o = QPointF(COMPASS_PX - 1, CANVAS - COMPASS_PX + 1)
        p.setFont(QFont(p.font().family(), 7, QFont.Weight.Bold))
        for vec, name in (((0.0, 1.0), "N"), ((1.0, 0.0), "E")):
            d = m @ np.array(vec) * 14
            end = QPointF(o.x() + d[0], o.y() + d[1])
            p.setPen(QPen(QColor(theme.MUTED), 1.2))
            p.drawLine(o, end)
            q = QPointF(o.x() + d[0] * 1.45, o.y() + d[1] * 1.45)
            p.drawText(QRectF(q.x() - 6, q.y() - 6, 12, 12), Qt.AlignmentFlag.AlignCenter, name)


class ObjectView(QFrame):
    """The inset. MainWindow calls refresh() from its slow timer; the picture is drawn in a thread."""

    def __init__(self, view: QWidget, win: "MainWindow") -> None:
        super().__init__(view)
        self.win = win
        self.view = view
        style(self, "objectView", f"background: rgba(10, 10, 12, 225); border: 1px solid {theme.BORDER}; "
                                  "border-radius: 4px;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 6)
        lay.setSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(2)
        self.title = QLabel("")
        style(self.title, "objectViewTitle", f"color: {theme.ORANGE}; font-weight: bold; border: none;")
        self.title.setCursor(Qt.CursorShape.PointingHandCursor)
        tip(self.title, "The object and the time the picture is drawn for. Click to fold the Object view up to "
                        "this line, or to open it again.")
        self._title_text = ""
        head.addWidget(self.title, 1)
        self.info_b = self._button("ⓘ", "Object view details",
                                   "Show all the facts about the object (distance, brightness, the axis, moons' "
                                   "events …), or only the main ones.", checkable=True)
        self.mirror_b = self._button("⇋", "Mirror the Object view",
                                     "Mirror the picture: for a diagonal or another mirror in the light path, "
                                     "which flips the image. Only while the orientation is set by hand (without "
                                     "a lock-on calibration, which knows it).")
        self.collapse_b = self._button("–", "Collapse the Object view",
                                       "Fold the Object view up to its title bar, or open it again.")
        for b in (self.info_b, self.mirror_b, self.collapse_b):
            head.addWidget(b)
        lay.addLayout(head)
        self.canvas = _Canvas(self)
        tip(self.canvas, "The object as it looks now, turned and mirrored like the camera shows it. Dashed: its "
                         "rotation axis (N = north pole). Arrow: the way it turns (features move this way). "
                         "N and E: north and east on the sky.\nWithout a lock-on calibration, drag to turn it "
                         "to match the image.")
        lay.addWidget(self.canvas, 0, Qt.AlignmentFlag.AlignHCenter)
        self.facts = QLabel("")
        self.facts.setWordWrap(True)
        self.facts.setTextFormat(Qt.TextFormat.RichText)
        self.facts.setFixedWidth(CANVAS)
        style(self.facts, "objectViewFacts", "color: #e8e2dc; font-size: 8pt; border: none;")
        tip(self.facts, "Facts about the object now, for this telescope and camera. 'Longest capture': how long "
                        "a capture can be before the rotation moves detail by the finest the telescope resolves "
                        "(see the user guide for how it is worked out).")
        lay.addWidget(self.facts)
        self.warn = QLabel("")
        self.warn.setWordWrap(True)
        self.warn.setFixedWidth(CANVAS)
        style(self.warn, "objectViewWarn", f"color: {theme.ORANGE}; font-size: 8pt; border: none;")
        tip(self.warn, "The capture planned on the Sequence tab is longer than the rotation allows: detail will "
                       "smear when stacking. Shorten it, or derotate the videos in WinJUPOS before stacking.")
        lay.addWidget(self.warn)
        self.source = QLabel("")
        self.source.setWordWrap(True)
        self.source.setFixedWidth(CANVAS)
        style(self.source, "objectViewSource", f"color: {theme.MUTED}; font-size: 7pt; border: none;")
        tip(self.source, "Where the picture's orientation comes from: the Moon's plate solve, the lock-on "
                         "calibration (Mount tab), or the angle set by hand (Setup tab, or drag the picture).")
        lay.addWidget(self.source)
        s = win.ctx.settings
        self.info_b.setChecked(s.object_view_details)
        self.info_b.toggled.connect(self._details)
        self.mirror_b.clicked.connect(self._mirror)
        self.collapse_b.clicked.connect(lambda: self.set_collapsed(not self.collapsed))
        self.collapsed = False
        self.setFixedWidth(CANVAS + 14)
        self.set_collapsed(False)  # open at every start
        self.title.installEventFilter(self)
        self.manual = False
        self._busy = False
        self._last = 0.0
        self._events: list | None = None
        self._events_from: datetime | None = None  # the time shown when they were searched
        self._events_busy = False
        self._bv = None
        view.installEventFilter(self)
        self.hide()

    def _button(self, text: str, name: str, help_text: str, checkable: bool = False) -> QToolButton:
        b = QToolButton(self)
        style(b, "objectView" + "".join(w.title() for w in name.split()[:2]),
              f"padding: 0; border: none; color: {theme.MUTED}; font-size: 11pt;")
        b.setText(text)
        b.setCheckable(checkable)
        b.setAutoRaise(True)
        b.setFixedSize(20, 20)
        b.setAccessibleName(name)
        tip(b, help_text)
        return b

    # -- placement -------------------------------------------------------------------------------
    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if obj is self.view and e.type() == e.Type.Resize:
            self._place()
        elif obj is self.title and e.type() == e.Type.MouseButtonPress \
                and e.button() == Qt.MouseButton.LeftButton:
            self.set_collapsed(not self.collapsed)
            return True
        return False

    def _set_title(self, text: str) -> None:
        self._title_text = text
        self.title.setText(("▸ " if self.collapsed else "▾ ") + text)

    def _place(self) -> None:
        self.adjustSize()
        self.move(self.view.width() - self.width() - 8, 8)

    def set_collapsed(self, on: bool) -> None:
        self.collapsed = on
        for w in (self.canvas, self.facts, self.warn, self.source):
            w.setVisible(not on and (w is not self.warn or bool(self.warn.text())))
        self.collapse_b.setText("+" if on else "–")
        self.collapse_b.setAccessibleName("Open the Object view" if on else "Collapse the Object view")
        self._set_title(self._title_text)
        self._place()

    def _details(self, on: bool) -> None:
        self.win.ctx.settings.object_view_details = on
        self._facts_from(self._bv)

    def _mirror(self) -> None:
        if not self.manual:
            self.win.log("Object view: the lock-on calibration (or the Moon's solve) says how the image is "
                         "mirrored; the mirror button is for the orientation set by hand")
            return
        s = self.win.ctx.settings
        s.view_mirrored = not s.view_mirrored
        self.win.setup.show_view_orientation()
        self.refresh(force=True)

    def turn_by(self, deg: float) -> None:
        """Dragged: turn the hand-set orientation by deg clockwise on the screen."""
        s = self.win.ctx.settings
        s.view_north_angle = (s.view_north_angle + deg) % 360.0
        self.win.setup.show_view_orientation()
        self.refresh(force=True)

    # -- drawing ----------------------------------------------------------------------------
    def refresh(self, force: bool = False) -> None:
        """Show or hide the view; draw it again every couple of seconds (in a thread)."""
        win = self.win
        key = win.capture.body_key()
        want = bool(key) and win.capture.object_view.isChecked()
        if not want:
            if self.isVisible():
                self.hide()
            return
        if not self.isVisible():
            self.show()
            self.raise_()
            self._place()
            force = True
        now = time.monotonic()
        if self._busy or (not force and now - self._last < REFRESH_S):
            return
        self._last = now
        try:
            bv = win.body_view()
        except Exception as e:  # noqa: BLE001
            self._set_title(f"{key}: {e}")
            return
        orient, source, manual = win.sky_orientation()
        self.manual = manual
        self.mirror_b.setEnabled(manual)
        self.canvas.setCursor(Qt.CursorShape.OpenHandCursor if manual else Qt.CursorShape.ArrowCursor)
        self._set_title(f"{bv.body.name} — {bv.when.astimezone():%H:%M}")
        self.source.setText(source)
        if getattr(self, "_source_manual", None) != manual:  # (orange while the orientation is only a guess)
            self._source_manual = manual
            style(self.source, "objectViewSource", f"color: {theme.ORANGE if manual else theme.MUTED}; "
                                                   "font-size: 7pt; border: none;")
        self._bv = bv
        self._facts_from(bv)
        self._maybe_events(bv)
        self._busy = True
        args = (bv, orient, win.grs_longitude(bv.when) if bv.body.key == "jupiter" else 0.0)
        threading.Thread(target=self._draw, args=args, name="object-view", daemon=True).start()

    def _draw(self, bv, orient: np.ndarray, grs: float) -> None:
        from ..bodies import moons, sun_data

        try:
            state, img = picture(bv, orient, grs, moons.satellites(bv),
                                 sun_data.source().get() if bv.body.key == "sun" else None, self._moon_maps(bv))
        except Exception:  # noqa: BLE001
            log.exception("Object view")
            state, img = None, None

        def done() -> None:
            self._busy = False
            if img is None:
                return
            rgb = np.ascontiguousarray((np.clip(img[..., ::-1], 0, 1) * 255).astype(np.uint8))
            q = QImage(rgb.data, CANVAS, CANVAS, 3 * CANVAS, QImage.Format.Format_RGB888).copy()
            self.canvas.pixmap = QPixmap.fromImage(q)
            self.canvas.state = state
            self.canvas.update()

        self.win.bridge.post(done)

    @staticmethod
    def _moon_maps(bv):
        if bv.body.key != "moon":
            return None
        from ..lunar import maps

        return maps.get()

    def _maybe_events(self, bv) -> None:
        """Jupiter's moons: transits, shadows, eclipses and occultations in the next 12 hours (searched in a
        thread every 10 minutes, and at once when the simulated time was changed)."""
        if bv.body.key != "jupiter" or self._events_busy:
            return
        if self._events_from is not None and timedelta(0) <= bv.when - self._events_from < EVENTS_EVERY:
            return
        self._events_busy = True

        def run() -> None:
            from ..bodies.moons import events

            try:
                ev = events(bv.when, EVENTS_HOURS)
            except Exception:  # noqa: BLE001
                log.exception("Jupiter's moon events")
                ev = []

            def done() -> None:
                self._events, self._events_from, self._events_busy = ev, bv.when, False
                self._facts_from(self._bv)

            self.win.bridge.post(done)

        threading.Thread(target=run, name="moon-events", daemon=True).start()

    def _next_events(self, bv) -> list | None:
        """The events still to come at the time shown; None while they are being searched for that time."""
        t0 = self._events_from
        if bv.body.key != "jupiter" or t0 is None or not t0 <= bv.when < t0 + timedelta(hours=EVENTS_HOURS):
            return None
        return [e for e in self._events if e.when >= bv.when]

    def _facts_from(self, bv) -> None:
        if bv is None:
            return
        from ..bodies.info import capture_warning, info_lines

        ctx = self.win.info_context(bv, self._next_events(bv))
        rows = info_lines(bv, ctx)
        if not self.info_b.isChecked():
            rows = [r for r in rows if r[0] in KEY_ROWS]
        self.facts.setText("<table cellspacing='0' cellpadding='0'>" + "".join(
            f"<tr><td style='color:{theme.MUTED}; padding-right:6px' valign='top'>{html.escape(a)}</td>"
            + f"<td>{html.escape(b)}</td></tr>" for a, b in rows) + "</table>")
        w = capture_warning(bv, ctx)
        self.warn.setText(w or "")
        self.warn.setVisible(bool(w) and not self.collapsed)
        self._place()


# --------------------------------------------------------------------------- the picture (any thread)
def picture(bv, orient: np.ndarray, grs_l2: float, sats, sun=None, moon_maps=None) -> tuple[dict, np.ndarray]:
    """(overlay state, BGR float image CANVAS x CANVAS): the body turned by `orient` (unit-scale image px ->
    sky), its axis, the direction it turns and the labels."""
    from ..bodies.render import render, sky_of_body
    from ..bodies.textures import GRS_LAT, MARS_FEATURES, RING_OUTER

    key = bv.body.key
    r = bv.radius_arcsec
    extent = 2 * r * (RING_OUTER * 1.08 if key == "saturn" else 1.45 if key not in ("sun", "moon") else 1.2)
    scale = extent / CANVAS  # arcsec per canvas px
    u = np.asarray(orient, float)
    u = u / math.sqrt(abs(np.linalg.det(u)))
    px_to_sky = scale * u
    c = (CANVAS - 1) / 2
    img = render(bv, px_to_sky, (c, c), (CANVAS, CANVAS), sats=sats, grs_l2=grs_l2, draw_moons=False,
                 supersample=2, sun=sun, moon_maps=moon_maps)
    sky_to_px = np.linalg.inv(px_to_sky) * r  # radii -> canvas px
    pole = bv.pole_sky()
    arc = None
    if key != "moon":  # (the Moon turns once a month, keeping its face to us)
        bt = bv.to_sky.T
        o_b = bt[:, 2]  # toward us, in the body frame
        phi0 = math.atan2(o_b[1], o_b[0])
        sign = 1.0 if bv.body.prograde else -1.0
        rad = RING_OUTER * 1.04 if key == "saturn" else 1.16
        arc = [(bv.to_sky @ np.array([rad * math.cos(f), rad * math.sin(f), 0.0]))[:2]
               for f in phi0 + sign * np.radians(np.linspace(-55, 55, 23))]
    labels: list[dict] = []
    for s in sats:
        if s.occulted:
            continue
        labels.append({"en": (s.pos[0], s.pos[1]), "text": s.name, "dot": True, "lit": not s.eclipsed,
                       "colour": "#cfe3ff"})
    if key == "jupiter":
        lon_e = -(grs_l2 - (bv.extras["cm2"] - bv.extras["cm3"]))  # System II -> III, west -> east
        p = sky_of_body(bv, GRS_LAT, lon_e)
        if p[2] > 0.25:
            labels.append({"en": (p[0], p[1]), "text": "GRS", "colour": "#ffb37a"})
    elif key == "mars":
        seen = set()
        for name, la, lo, sla, slo, k in MARS_FEATURES:
            if name in seen or k < 0.75 and k > 0 or abs(la) > 55:
                continue
            seen.add(name)
            p = sky_of_body(bv, la, -lo)
            if p[2] > 0.45:
                labels.append({"en": (p[0], p[1]), "text": name, "colour": "#ffd0a0"})
    elif key == "sun" and sun is not None:
        for reg in sun.regions:
            p = sky_of_body(bv, reg.lat, reg.carrington)
            if p[2] > 0.1:
                labels.append({"en": (p[0], p[1]), "text": str(reg.number), "colour": "#ffb000"})
    state = {"sky_to_px": sky_to_px, "sky_unit_to_px": np.linalg.inv(u), "pole": pole, "arc": arc,
             "labels": labels, "edge": extent / (2 * r)}
    return state, img
