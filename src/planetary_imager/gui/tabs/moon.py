"""The Moon tab: the names of lunar features on the live preview, and Go to one of them."""
from __future__ import annotations

import threading
import time

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSlider, QVBoxLayout,
    QWidget,
)

from .. import theme
from ..widgets import Panel, _pair_grid, fmt_selen, style, tip

MOON_GROUPS = {  # features.GROUPS key -> (check box text, label colour, tooltip)
    "maria": ("Maria, lakes, bays, marshes", QColor(130, 200, 255),
              "The dark plains: Mare, Oceanus, Lacus, Sinus, Palus (and the few named albedo features)."),
    "craters": ("Craters", QColor(255, 236, 160), "Named craters (about 1,600). Outlines show their rims."),
    "mountains": ("Mountains and capes", QColor(255, 170, 90), "Mons / Montes and Promontorium."),
    "valleys": ("Valleys, rilles, ridges, scarps", QColor(140, 230, 150),
                "Vallis, Rima (rilles), Dorsum (wrinkle ridges), Rupes (scarps) and Catena (crater chains)."),
    "landing sites": ("Landing sites", QColor(255, 100, 210),
                      "Named landing sites (Apollo, Luna, Surveyor …), and the small craters named by the astronauts around them."),
    "satellite craters": ("Lettered craters (thousands)", QColor(205, 195, 160),
                          "The ~7,000 lettered satellite craters (Copernicus A …). Only useful at high magnification and "
                          "density; otherwise they crowd out the named features."),
}
# density 1..10 -> (most labels, smallest feature labelled in screen px)
MOON_DENSITY = [(4, 80), (6, 60), (9, 46), (13, 36), (18, 28), (25, 22), (35, 17), (50, 13), (70, 10), (100, 7),
                (140, 5), (200, 4)]
GRID_COLOUR = QColor(150, 210, 230, 120)
GRID_MAIN = QColor(170, 235, 255, 210)  # the equator and the 0° meridian

CALLOUT_S = 20.0  # how long the box with what was right-clicked stays on the picture


class MoonPanel(Panel):
    title = "Moon"
    tab_tip = "Names of lunar features on the live preview: the video is plate solved against a map of the Moon."

    def __init__(self, win) -> None:
        super().__init__(win)
        from PySide6.QtWidgets import QCompleter

        from ...lunar import features

        s = win.ctx.settings
        self.tracker = None
        self._tracker_engine = None
        self._margin_shown = True  # copy of the Capture tab's "show margin" (read by the tracker thread)
        self.target = None  # features.Feature searched for
        self._refine_after: float | None = None  # Go to done at this time.time(): centre precisely once solved
        self._goto_thread: threading.Thread | None = None
        self._goto_stop = threading.Event()  # ends a running Go to
        self.info: tuple | None = None  # (lat, lon or None, sx, sy, lines, monotonic time) of the last click
        lay = QVBoxLayout(self)

        g = QGroupBox("Feature labels")
        self.on = QCheckBox("Show labels on the preview")
        self.on.setChecked(s.moon_labels)
        self.density = QSlider(Qt.Orientation.Horizontal)
        self.density.setRange(1, len(MOON_DENSITY))
        self.density.setValue(int(np.clip(s.moon_density, 1, len(MOON_DENSITY))))
        self.density_val = QLabel("")
        self.density_val.setMinimumWidth(90)
        drow = QHBoxLayout()
        drow.addWidget(self.density, 1)
        drow.addWidget(self.density_val)
        dw = QWidget()
        dw.setLayout(drow)
        drow.setContentsMargins(0, 0, 0, 0)
        self.outlines = QCheckBox("Crater outlines")
        self.outlines.setChecked(s.moon_outlines)
        self.lit_only = QCheckBox("Lit side only")
        self.lit_only.setChecked(s.moon_lit_only)
        self.grid = QCheckBox("Latitude / longitude lines")
        self.grid.setChecked(s.moon_grid)
        self.grid_step = QComboBox()
        self.grid_step.addItem("automatic", 0.0)
        from ...lunar.grid import STEPS

        for st in STEPS:
            self.grid_step.addItem(f"every {st:g}°", st)
        self.grid_step.setCurrentIndex(max(0, self.grid_step.findData(float(s.moon_grid_step))))
        _pair_grid(g, [[(None, self.on), (None, self.lit_only)],
                       [("Density", dw), (None, self.outlines)],
                       [(None, self.grid), ("Spacing", self.grid_step)]])
        lay.addWidget(g)

        g = QGroupBox("What to label")
        grid = QGridLayout(g)
        self.groups = {}
        for i, (key, (text, col, hint)) in enumerate(MOON_GROUPS.items()):
            cb = QCheckBox(text)
            tip(cb, hint)
            cb.setChecked(key in s.moon_groups)
            style(cb, f"moonGroup{i}", f"color: {col.name()};")
            cb.toggled.connect(self._save)
            grid.addWidget(cb, i // 2, i % 2)
            self.groups[key] = cb
        lay.addWidget(g)

        g = QGroupBox("Find a feature")
        grid = QGridLayout(g)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Name, e.g. Plato")
        comp = QCompleter(sorted(set(features.names())), self.find)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        self.find.setCompleter(comp)
        comp.activated.connect(self._find)
        self.find.returnPressed.connect(lambda: self._find(self.find.text()))
        self.goto_b = QPushButton("Go to")
        self.clear_b = QPushButton("Clear")
        self.find_info = QLabel("")
        self.find_info.setWordWrap(True)
        grid.addWidget(self.find, 0, 0)
        grid.addWidget(self.goto_b, 0, 1)
        grid.addWidget(self.clear_b, 0, 2)
        grid.addWidget(self.find_info, 1, 0, 1, 3)
        grid.setColumnStretch(0, 1)
        lay.addWidget(g)
        self.goto_b.clicked.connect(self.goto_target)
        self.clear_b.clicked.connect(self._clear_target)

        hint = QLabel("Right-click the preview to read more about a spot: its lunar latitude and longitude, the "
                      "Sun's height there and the named features at it. (Left-click centres the spot, as "
                      "always in Surface mode.)")
        hint.setWordWrap(True)
        style(hint, "moonHint", f"color: {theme.MUTED};")
        lay.addWidget(hint)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.click_info = QLabel("")
        self.click_info.setWordWrap(True)
        self.click_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.click_info)
        lay.addStretch(1)

        for w in (self.on, self.outlines, self.lit_only, self.grid):
            w.toggled.connect(self._save)
        self.grid_step.currentIndexChanged.connect(self._save)
        self.density.valueChanged.connect(self._save)
        tip(self.grid, "Draw lines of selenographic latitude and longitude, labelled; the equator and the 0° "
                       "meridian brighter.")
        tip(self.grid_step, "Degrees between the lines. Automatic: as fine as possible with the lines at least "
                            "~90 screen px apart (1° when zoomed in, up to 30° for the whole Moon).")
        self.on.toggled.connect(lambda _=False: self.on_tick())
        tip(self.on, "Plate solve the live video against a map of the Moon (every ~10 s, in the background) and "
                     "write the names of the features in view on the preview. Between solves the labels follow "
                     "the image. Needs the right focal length (Setup tab).")
        tip(self.density, "How many labels: few (only the biggest features) to many (smaller ones too). The "
                          "biggest features always come first; labels that would overlap are left out.")
        tip(self.outlines, "Draw the rim of each labelled crater (its real size; seen at an angle near the limb).")
        tip(self.lit_only, "Leave out features on the night side (keeps the earthshine side clean).")
        tip(self.find, "Type a feature's name (any of the 9,000 IAU names). In view it is marked in white; "
                       "elsewhere an arrow at the edge points to it.")
        tip(self.goto_b, "Move the mount so the feature comes to the centre of the field (needs the Mount tab "
                         "calibration). The labels are solved again on arrival.")
        tip(self.clear_b, "Stop marking the feature.")
        tip(self.status, "The plate solve behind the labels: where the field is on the Moon and how sure it is.")
        self._show_density()

    # ------------------------------------------------------------------ settings
    def _save(self, *_) -> None:
        s = self.ctx.settings
        s.moon_labels = self.on.isChecked()
        s.moon_density = self.density.value()
        s.moon_outlines = self.outlines.isChecked()
        s.moon_lit_only = self.lit_only.isChecked()
        s.moon_grid = self.grid.isChecked()
        s.moon_grid_step = float(self.grid_step.currentData())
        s.moon_groups = [k for k, cb in self.groups.items() if cb.isChecked()]
        self._show_density()

    def _show_density(self) -> None:
        n, _ = MOON_DENSITY[self.density.value() - 1]
        self.density_val.setText(f"up to {n} labels")

    # ------------------------------------------------------------------ the tracker
    def _orientation(self):
        """Sensor px -> sky arcsec from the mount calibration (turned with the sky since), or None."""
        from ...imaging.moon import SkyOrientation

        cal, cam = self.ctx.calibration, self.ctx.camera
        if cal is None or cam is None:
            return None
        sa = self.ctx.sky_angle
        cal = cal.at(sa.read()) if sa is not None else cal
        o = SkyOrientation.from_object_motion(*cal.on_sky().T)
        p = np.column_stack([o.east, o.north]) / cam.pixel_scale(self.ctx.settings.effective_focal_mm)
        return np.linalg.inv(p)

    def solved_orientation(self):
        """Sensor px -> sky arcsec: the orientation of the labels' last solve if recent, else the mount
        calibration's, else None (its scale is not to be trusted: only its turn and mirroring)."""
        from ...lunar.tracker import REUSE_ORIENTATION_S

        tr = self.tracker
        fr = tr.frame if tr is not None else None
        if fr is not None and time.time() - tr.t_solved < REUSE_ORIENTATION_S:
            return fr.px_to_sky
        return self._orientation()

    def _start_tracker(self) -> None:
        from ...lunar import maps
        from ...lunar.tracker import MoonTracker

        eng, cam = self.ctx.engine, self.ctx.camera
        self.win.ensure_lunar_maps()
        self.tracker = MoonTracker(self._shown_kind, self.win.lunar_view, maps.get,
                                   lambda: cam.pixel_scale(self.ctx.settings.effective_focal_mm), self._orientation,
                                   paused=lambda: eng.recording)
        self._tracker_engine = eng
        self.tracker.start()

    def _shown_kind(self):
        """The newest frame of the kind the preview shows: the full read-out while stabilising with the
        margin shown, else the (cropped) frame (the labels are matched against the frame being shown)."""
        eng = self.ctx.engine
        if eng is None:
            return None
        f, raw = eng.latest_pair()
        return raw if raw is not None and raw is not f and self._margin_shown else f

    def _stop_tracker(self) -> None:
        if self.tracker is not None:
            self.tracker.stop()
        self.tracker, self._tracker_engine = None, None

    def on_connected(self) -> None:
        self._stop_tracker()  # a new camera: solve afresh
        self.on_tick()

    def _clicked_in_view(self) -> bool:
        """Is what was right-clicked still in the picture? (Else the text would be about some other place.)"""
        tr, cam = self.tracker, self.ctx.camera
        lat, lon, *_, t0 = self.info
        if tr is None or cam is None or lat is None:  # (None: beside the Moon)
            return tr is not None and time.monotonic() - t0 < CALLOUT_S
        if tr.frame is None:
            return True  # (being solved again)
        x, y, front = tr.frame.px_of_selen(lat, lon)
        r = cam.roi
        return bool(front) and r.x <= float(x) < r.x + r.w and r.y <= float(y) < r.y + r.h

    @staticmethod
    def _solved(tr) -> str:
        """When the last solve was. (t_solved 0: a Go to has ended, and the new field is not solved yet.)"""
        return f"solved {time.time() - tr.t_solved:.0f} s ago" if tr.t_solved else "solving the new field"

    def on_tick(self) -> None:
        eng = self.ctx.engine
        self._margin_shown = self.win.capture.show_margin.isChecked()
        # (Planet mode: not the Moon's surface; nothing to solve, and the last solve's labels must go)
        surface = self.win.capture.object_type() == "surface"
        want = self.on.isChecked() and eng is not None and eng.running and surface
        if want and (self.tracker is None or self._tracker_engine is not eng):
            self._stop_tracker()
            self._start_tracker()
        elif not want and self.tracker is not None:
            self._stop_tracker()
        tr = self.tracker
        if self.info is not None and not self._clicked_in_view():
            self.info = None
            self.click_info.setText("")
        if tr is None:
            self.status.setText("Labels off." if not self.on.isChecked()
                                else "Labels pause in Planet mode (Capture → Follow)." if not surface
                                else "Start the preview to see labels." if eng is not None
                                else "Connect a camera to see labels.")
        else:
            fr = tr.frame
            where = self._field_centre(fr)
            txt = f"Plate solve: {tr.status}."
            if fr is not None:
                txt += (f"\nField centre {where}, {fr.km_per_px:.2f} km/px. "
                        f"{self._solved(tr).capitalize()}"
                        + ("; following the image." if tr.tracking else "; lost the field, solving again."))
            off = getattr(tr, "scale_off", None)
            if fr is not None and off is not None:
                txt += (f"\nThe image scale is {abs(off):.1%} {'coarser' if off > 0 else 'finer'} than the Setup tab "
                        "gives (the Barlow factor is off?). The labels use the measured scale; measure it on the "
                        "Setup tab (Image scale → Measure) so the mosaic and everything else use it too.")
            if tr.fails_in_row >= 3 and (tr.last_message.startswith("no clear match")
                                         or "image scale" in tr.last_message):
                txt += ("\nThe solves keep failing. If the Barlow factor is off, so is the image scale the "
                        "solve needs: measure it on the Setup tab (Image scale → Measure).")
            self.status.setText(txt)
        self._update_find_info()
        self._refine_goto()

    def _refine_goto(self) -> None:
        """After a Go to (open loop, ~10-20" off): once the new field is solved, centre the feature with
        the closed-loop click-to-centre (Surface mode)."""
        t0, tr, t, cam = self._refine_after, self.tracker, self.target, self.ctx.camera
        if t0 is None or tr is None or t is None or cam is None:
            return
        if time.time() - t0 > 60:
            self._refine_after = None
            return
        if tr.t_solved <= t0 or not tr.tracking:
            return
        self._refine_after = None
        tx, ty, front = tr.frame.px_of_selen(t.lat, t.lon)
        r = cam.roi
        if bool(front) and r.x <= float(tx) < r.x + r.w and r.y <= float(ty) < r.y + r.h \
                and self.win.capture.object_type() == "surface":
            self.win.mount_panel.picked(float(tx), float(ty), t.name)

    def _field_centre(self, fr) -> str:
        cam = self.ctx.camera
        if fr is None or cam is None:
            return "?"
        r = cam.roi
        lat, lon, on = fr.selen_of(r.x + r.w / 2, r.y + r.h / 2)
        return fmt_selen((float(lat), float(lon))) if bool(on) else "off the Moon"

    # ------------------------------------------------------------------ preview overlay
    def overlay(self, ov, f) -> None:
        """Labels for the frame being shown (f: its ROI gives the sensor position)."""
        from ...lunar import features as F

        tr = self.tracker
        if tr is None or f is None:
            return
        fr = tr.frame_for(f, fallback=False)  # matched to this very frame: the labels stay on the image
        if tr.frame is None:
            ov.texts.append(f"Moon: {tr.status}")
            return
        if fr is None or not tr.tracking:  # this frame does not match the solved field (slew, clouds, …)
            ov.texts.append(f"Moon: lost the field, solving again ({tr.status})")
            return
        r = f.roi
        local = fr.offset(r.x, r.y)  # frame px of the shown frame
        s = max(1e-6, self.win.view._geometry()[0])  # screen px per frame px
        n_max, min_screen = MOON_DENSITY[self.density.value() - 1]
        groups = [k for k, cb in self.groups.items() if cb.isChecked()]
        labs = F.labels(local, r.w, r.h, min_px=min_screen / s, kinds=F.kinds_of(groups),
                        lit_only=self.lit_only.isChecked())[:n_max]
        # the feature searched for first, so it always gets its label
        t = self.target
        if t is not None:
            tx, ty, front = fr.px_of_selen(t.lat, t.lon)
            tx, ty, front = float(tx), float(ty), bool(front)
            inside = front and r.x <= tx < r.x + r.w and r.y <= ty < r.y + r.h
            white = QColor(255, 255, 255)
            if inside:
                x, y, fr_ok = F.outline(fr, t)
                if fr_ok.all():
                    ov.polys.append((np.column_stack([x, y]), white, True))
                ov.circles.append((tx, ty, 6 / s, white))
                ov.labels.append((tx, ty - 14 / s, t.name, white, True))
            elif front:
                cx, cy = r.x + r.w / 2, r.y + r.h / 2
                d = np.array([tx - cx, ty - cy])
                arcmin = float(np.hypot(*(fr.px_to_sky @ d))) / 60
                L = 0.35 * min(r.w, r.h)
                v = d / max(np.hypot(*d), 1e-9) * L
                ov.arrows.append((cx, cy, float(v[0]), float(v[1]), white, f"{t.name} {arcmin:.0f}′"))
        for lb in labs:
            f_ = lb.feature
            if t is not None and f_.name == t.name:
                continue
            g = F.group_of(f_.kind)
            col = QColor(MOON_GROUPS[g][1])
            if not lb.lit:
                col.setAlpha(140)
            sx, sy = lb.x + r.x, lb.y + r.y
            strong = g == "maria"
            if g == "landing sites":
                ov.circles.append((sx, sy, 4 / s, col))
                sy -= 12 / s  # the name above the marker
            elif self.outlines.isChecked() and g in ("craters", "satellite craters") and lb.radius_px * s >= 6:
                x, y, ok = F.outline(local, f_)
                if ok.all():
                    edge = QColor(col)
                    edge.setAlpha(110 if lb.lit else 70)
                    ov.polys.append((np.column_stack([x + r.x, y + r.y]), edge, True))
            ov.labels.append((sx, sy, f_.name, col, strong))
        if self.grid.isChecked():
            self._grid_overlay(ov, local, r, s)
        ov.texts.append(f"Moon: {self._field_centre(fr)} · {fr.km_per_px:.2f} km/px · {self._solved(tr)}")
        if self.info is not None:
            lat, lon, sx, sy, lines, t0 = self.info
            if lat is not None:  # stays on the clicked ground when the field moves
                x, y, front = fr.px_of_selen(lat, lon)
                sx, sy = float(x), float(y)
                if not bool(front):
                    sx = None
            if sx is not None and time.monotonic() - t0 < CALLOUT_S and r.x <= sx < r.x + r.w and r.y <= sy < r.y + r.h:
                ov.callout = (sx, sy, lines)

    def _grid_overlay(self, ov, local, r, s: float) -> None:
        """Latitude / longitude lines with their values at the left (parallels) and top (meridians) edge.
        Drawn under the feature labels: their labels come last, so feature names win any overlap."""
        from ...lunar import grid as G

        step = float(self.grid_step.currentData()) or G.auto_step(local.km_per_px, 90 / s)
        inset = 34 / s  # labels this far inside the edge (frame px)
        for gl in G.lines(local, r.w, r.h, step):
            main = abs(gl.value) < 1e-6
            col = GRID_MAIN if main else GRID_COLOUR
            best = None
            for seg in gl.segments:
                ov.polys.append((seg + np.array([r.x, r.y]), col, False, 1.6 if main else 1.0))
                ok = (seg[:, 0] >= inset) & (seg[:, 0] < r.w - inset) & (seg[:, 1] >= inset) & (seg[:, 1] < r.h - inset)
                if ok.any():
                    pts = seg[ok]
                    p = pts[np.argmin(pts[:, 0] if gl.kind == "lat" else pts[:, 1])]
                    key = p[0] if gl.kind == "lat" else p[1]
                    if best is None or key < best[0]:
                        best = (key, p)
            if best is not None:
                lab = QColor(col)
                lab.setAlpha(230)
                ov.labels.append((best[1][0] + r.x, best[1][1] + r.y, G.fmt(gl.kind, gl.value), lab, False))

    # ------------------------------------------------------------------ right-click: what is there
    def place_of(self, x: float, y: float) -> str:
        """A spot in the preview (sensor px) for the messages: "9.6°N 20.1°W (Copernicus)". Empty when that is not
        known: the labels are off, this picture is not solved, or the spot is beside the Moon."""
        from ...lunar import features as F

        fr = self.tracker.frame_for(self.win.view._frame, fallback=False) if self.tracker is not None else None
        if fr is None:
            return ""
        lat, lon, on = fr.selen_of(x, y)
        if not bool(on):
            return ""
        inside, near = F.at(float(lat), float(lon))
        name = inside[0][0].name if inside else f"near {near[0].name}" if near is not None else ""
        return fmt_selen((float(lat), float(lon))) + (f" ({name})" if name else "")

    def info_at(self, x: float, y: float) -> None:
        """Right-click on the preview (sensor px): the lunar position and the named features there."""
        from ...lunar import features as F
        from ...lunar.ephemeris import selen_vector

        if self.tracker is None:
            self.win.log("Turn on the labels on the Moon tab to see what is at a spot")
            return
        fr = self.tracker.frame_for(self.win.view._frame, fallback=False)  # the frame that was clicked on
        if fr is None:
            self.win.log("Moon: not plate solved yet" if self.tracker.frame is None
                         else "Moon: this image does not match the solved field (it moved?): try again in a moment")
            return
        lat, lon, on = fr.selen_of(x, y)
        if not bool(on):
            lines = ["Off the Moon"]
            lat = lon = None
        else:
            lat, lon = float(lat), float(lon)
            sun = float(np.degrees(np.arcsin(np.clip(selen_vector(lat, lon) @ fr.view.sun_vector(), -1, 1))))
            lines = [fmt_selen((lat, lon)) + (f" · Sun {sun:.0f}° up" if sun > 0 else " · night side")]
            inside, near = F.at(lat, lon)
            if inside:
                small = inside[0][0]
                lines.append(f"{small.name} ({small.kind}, {small.diameter_km:.0f} km)")
                if small.origin:
                    o = small.origin if len(small.origin) <= 70 else small.origin[:68] + "…"
                    lines.append(f"Named after: {o}")
                if len(inside) > 1:
                    big = inside[-1][0]
                    lines.append(f"In {big.name} ({big.kind}, {big.diameter_km:.0f} km)")
            elif near is not None:
                lines.append(f"Near {near[0].name} ({near[0].kind}), {near[1]:.0f} km away")
        self.info = (lat, lon, x, y, lines, time.monotonic())
        self.click_info.setText("Right-clicked: " + " · ".join(lines))

    # ------------------------------------------------------------------ find / go to
    _guessed = ""  # what was typed, when no feature has that name and the target is the nearest one

    def _find(self, text: str) -> None:
        from ...lunar import features as F

        self._guessed = ""
        f = F.find(text)
        if f is None and (f := F.guess(text)) is not None:
            self._guessed = text.strip()
            self.find.setText(f.name)
        self.target = f
        if f is None:
            self.find_info.setText(f"No feature called “{text.strip()}”.")
            return
        self._update_find_info()

    def _clear_target(self) -> None:
        self.target = None
        self.find.clear()
        self.find_info.setText("")

    def _update_find_info(self) -> None:
        t = self.target
        if t is None:
            return
        size = f", {t.diameter_km:.0f} km" if t.kind != "landing site" else ""
        desc = f"{t.name}: {t.kind}{size}, at {fmt_selen((t.lat, t.lon))}."
        if self._guessed:
            desc = f"No “{self._guessed}”: did you mean this one? " + desc
        fr = self.tracker.frame if self.tracker is not None else None
        cam = self.ctx.camera
        if fr is not None and cam is not None:
            tx, ty, front = fr.px_of_selen(t.lat, t.lon)
            r = cam.roi
            if not bool(front):
                desc += " On the far side right now (not visible from Earth)."
            elif r.x <= float(tx) < r.x + r.w and r.y <= float(ty) < r.y + r.h:
                desc += " In view (white)."
            else:
                d = np.array([float(tx) - (r.x + r.w / 2), float(ty) - (r.y + r.h / 2)])
                desc += f" {np.hypot(*(fr.px_to_sky @ d)) / 60:.0f}′ from the field centre (arrow)."
        if t.origin:
            desc += f" Named after: {t.origin}"
        self.find_info.setText(desc)

    def going(self) -> bool:
        """Whether Go to moves the mount now."""
        return self._goto_thread is not None and self._goto_thread.is_alive()

    def forget_goto(self) -> None:
        """No centring any more after the last Go to."""
        self._refine_after = None

    def stop_goto(self) -> None:
        """The mount was stopped: end a running Go to, and do not centre anything after one that has arrived."""
        self._goto_stop.set()
        self.forget_goto()

    def wait_for_goto(self) -> None:
        if self._goto_thread is not None:
            self._goto_thread.join(timeout=5)

    def goto_target(self) -> None:
        """Move the mount so the searched feature comes to the field centre (open loop: which way from the mount
        calibration, how far and which way north is from the plate solve); the labels solve again once the field is still."""
        typed = self.find.text().strip()
        if typed and (self.target is None or self.target.name != typed):
            self._find(typed)  # (typed without pressing Enter)
            if self._guessed and self.target is not None:  # (a guess does not move the mount)
                self.win.log(f"Moon: no feature called “{typed}”. If you mean {self.target.name}, press Go to again")
                return
        t, m, cam = self.target, self.ctx.mount, self.ctx.camera
        fr = self.tracker.frame if self.tracker is not None else None
        if t is None:
            self.win.log(f"Moon: no feature called “{typed}”" if typed else "Moon: find a feature first")
            return
        if m is None or self.ctx.calibration is None:
            self.win.log("Moon: Go to needs a connected mount and the Mount tab calibration")
            return
        self.win.mount_panel.tell_position()
        if not self.win.mount_panel.calibration_fits():
            return
        if not self.win.mount_panel.free_for("Go to"):
            return
        if fr is None or cam is None or not self.tracker.t_solved:  # (0: still the field before the last Go to)
            self.win.log("Moon: not plate solved yet")
            return
        if self.ctx.engine is not None and self.ctx.engine.recording:
            self.win.log("Moon: stop recording before moving the mount")
            return
        tx, ty, front = fr.px_of_selen(t.lat, t.lon)
        if not bool(front):
            self.win.log(f"Moon: {t.name} is on the far side right now")
            return
        r = cam.roi
        d = np.array([r.x + r.w / 2 - float(tx), r.y + r.h / 2 - float(ty)])  # the object must move by this
        sa = self.ctx.sky_angle
        cal = self.ctx.calibration
        cal = cal.at(sa.read()) if sa is not None else cal
        cmd = np.linalg.solve(cal.px_per_arcsec(fr.px_to_sky, self.win.mount_panel.declination(), solved=True), d)
        if (not self.win.may_move_near_sun("Go to", float(cmd[0]), float(cmd[1]))
                or not self.win.may_move_at_meridian("Go to", "A click on the Moon in the live view does not do this: "
                                                              "there it moves with small corrections.")):
            return
        self.win.mount_panel.let_go()
        eng = self.ctx.engine
        if eng is not None:
            eng.stabilizer.pause(True)  # let the field move; the stabiliser holds the new one afterwards

        stop = self._goto_stop = threading.Event()

        def run() -> None:
            failed = None
            try:
                m.goto_offset(float(cmd[0]), float(cmd[1]))
                if stop.is_set():  # pressed while the mount was being told to go
                    m.halt()
                stop.wait(0.2)
                m.wait_idle(timeout=120)  # (soon over when the mount was stopped)
                stop.wait(1.0)
            except Exception as e:  # noqa: BLE001
                failed = e
            finally:
                if eng is not None:
                    eng.stabilizer.pause(False)  # (and hold the field seen now)
            arrived = time.time()
            if self.tracker is not None:
                self.tracker.t_solved = 0.0  # solve the new field now
            self.win.bridge.post(lambda: ended(failed, arrived))

        def ended(failed: Exception | None, arrived: float) -> None:  # (in the window's thread, as the stop button)
            if stop.is_set():
                self.win.log(f"Moon: stopped on the way to {t.name}")
            elif failed is not None:
                self.win.log(f"Moon: Go to failed: {failed}")
            else:
                self.win.log(f"Moon: at {t.name}")
                self._refine_after = arrived

        self._goto_thread = threading.Thread(target=run, name="moon-goto", daemon=True)
        self._goto_thread.start()
        self.win.log(f"Moon: moving to {t.name} ({np.hypot(*(fr.px_to_sky @ d)) / 60:.0f}′)")
