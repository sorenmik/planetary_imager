"""The Setup tab: the telescope and the camera's pixels (the image scale), how the camera is turned, Jupiter's Great Red
Spot, updates and reports."""
from __future__ import annotations

import logging
import threading
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from ...hardware.camera import BAYER_PATTERNS, sensor_text
from ..widgets import Panel, _pair_grid, _spin, tip

log = logging.getLogger(__name__)


def _open_log_folder() -> None:
    from ..report_dialog import open_log_folder

    open_log_folder()


class SetupPanel(Panel):
    title = "Setup"
    tab_tip = ("Your telescope and camera: focal length, Barlow, aperture and pixel size. Together they give the "
               "image scale (arcseconds per pixel) used by the Moon labels and plate solving, the Moon mosaic, the "
               "ADC readout and the planet rotation limit. Also: how the camera is turned (for the Object view, "
               "until lock-on is calibrated) and the longitude of Jupiter's Great Red Spot (updated from the "
               "internet once a day).")

    def __init__(self, win) -> None:
        super().__init__(win)
        s = win.ctx.settings
        lay = QVBoxLayout(self)

        g = QGroupBox("Telescope")
        self.tel_name = QLineEdit(s.telescope)
        self.tel_name.setPlaceholderText("e.g. C11, Newton 300/1500")
        self.aperture = _spin(10.0, 3000.0, s.aperture_mm, 1.0, 0, " mm")
        self.focal = _spin(50.0, 30000.0, s.focal_mm, 10.0, 0, " mm")
        self.barlow = _spin(0.2, 8.0, s.barlow or 1.0, 0.1, 3, " ×")
        self.optics_label = QLabel("")
        self.optics_label.setWordWrap(True)
        _pair_grid(g, [[("Name", self.tel_name, 2)],
                       [("Aperture", self.aperture), ("Focal length", self.focal)],
                       [("Barlow", self.barlow), (None, self.optics_label)]])
        tip(self.tel_name, "Name of the telescope, written into the recordings (SER header and the log file).")
        tip(self.aperture, "Diameter of the telescope's main mirror or lens. Gives the focal ratio; the simulator "
                           "uses it for the size of the diffraction pattern.")
        tip(self.focal, "The telescope's own (native) focal length, without Barlow or reducer: e.g. 2000 mm for a "
                        "200 mm f/10 telescope.")
        tip(self.barlow, "Barlow lens (above 1, e.g. 2 or 2.5) or focal reducer (below 1, e.g. 0.63) between "
                         "telescope and camera; 1 = none. The real factor depends on the distance to the sensor: "
                         "measure it below (Image scale → Measure), above all if a plate solve on the Moon tab "
                         "keeps failing.")
        self.tel_name.editingFinished.connect(self._name_changed)
        for w in (self.aperture, self.focal, self.barlow):
            w.valueChanged.connect(self._optics_changed)
        lay.addWidget(g)

        g = QGroupBox("Camera")
        self.cam_label = QLabel("")
        self.cam_label.setWordWrap(True)
        self.px_override = QCheckBox("Own pixel size")
        self.px_size = _spin(0.5, 30.0, s.pixel_um_override or 2.9, 0.01, 2, " µm")
        self.px_override.setChecked(s.pixel_um_override > 0)
        self.sensor = QComboBox()
        self.sensor.addItem("As the driver reports", "")
        self.sensor.addItem("Mono", "mono")
        for pat in BAYER_PATTERNS:
            self.sensor.addItem(f"Colour, {pat}", pat)
        _pair_grid(g, [[(None, self.cam_label, 2)], [(None, self.px_override), ("Pixel size", self.px_size)],
                       [("Sensor", self.sensor, 2)]])
        tip(self.sensor, "Mono or colour, and the colour camera's Bayer pattern (the colours of the sensor's "
                         "top left 2×2 pixels). Only needed if the driver reports it wrongly: a colour camera "
                         "whose preview is grey with a fine grid pattern is taken for mono (some INDI drivers), "
                         "and a wrong pattern swaps red and blue or gives a green or magenta tint (some ASCOM "
                         "drivers). Kept for this camera.")
        self.sensor.currentIndexChanged.connect(self._sensor_changed)
        tip(self.cam_label, "The connected camera, as its driver reports it.")
        tip(self.px_override, "Use this pixel size instead of the one the camera's driver reports. Only needed "
                              "if the driver reports a wrong one; not used with the simulated cameras.")
        tip(self.px_size, "Pixel size of the sensor (micrometres) to use instead of the driver's.")
        self.px_override.toggled.connect(self._pixel_changed)
        self.px_size.valueChanged.connect(self._pixel_changed)
        lay.addWidget(g)

        g = QGroupBox("Simulated camera 'Custom'")
        self.sim_w = _spin(320, 12000, s.sim_sensor_w, 8, suffix=" px")
        self.sim_h = _spin(240, 12000, s.sim_sensor_h, 2, suffix=" px")
        self.sim_px = _spin(0.5, 30.0, s.sim_pixel_um, 0.01, 2, " µm")
        self.sim_mono = QCheckBox("Mono")
        self.sim_mono.setChecked(s.sim_sensor_mono)
        note = QLabel("Choose 'Simulator Custom' as the camera; changes apply when it connects.")
        note.setWordWrap(True)
        _pair_grid(g, [[("Width", self.sim_w), ("Height", self.sim_h)],
                       [("Pixel size", self.sim_px), (None, self.sim_mono)],
                       [(None, note, 2)]])
        tip(self.sim_w, "Sensor width of the simulated 'Custom' camera, in pixels (a multiple of 8).")
        tip(self.sim_h, "Sensor height of the simulated 'Custom' camera, in pixels.")
        tip(self.sim_px, "Pixel size of the simulated 'Custom' camera. Try your own camera's sensor here.")
        tip(self.sim_mono, "A mono sensor (no colour filter) instead of a colour one. Pick the filter in front "
                           "of it on the Simulator tab.")
        for w in (self.sim_w, self.sim_h, self.sim_px):
            w.valueChanged.connect(self._sim_changed)
        self.sim_mono.toggled.connect(self._sim_changed)
        lay.addWidget(g)

        g = QGroupBox("Image scale")
        self.scale_label = QLabel("")
        self.scale_label.setWordWrap(True)
        self.scale_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.measure_b = QPushButton("Measure")
        self.use_b = QPushButton("Use")
        self.use_b.setVisible(False)
        self.measure_label = QLabel("")
        self.measure_label.setWordWrap(True)
        self.measure_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v = QVBoxLayout(g)
        v.addWidget(self.scale_label)
        row = QHBoxLayout()
        row.addWidget(self.measure_b)
        row.addWidget(self.use_b)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(self.measure_label)
        tip(self.scale_label, "What the telescope and camera give together. Planetary imagers often aim for a "
                              "focal ratio of about 3.5 to 5 times the pixel size in µm (sharper seeing allows "
                              "more).")
        tip(self.measure_b, "Measure the real image scale on the live image, for the object picked on the Capture "
                            "tab: from the size of its disk compared with its size tonight (Jupiter, Mars, Venus, "
                            "Mercury, the Sun, the whole Moon: the disk must be wholly in the frame and not "
                            "over-exposed), or for a part of the Moon by plate solving it at many scales (up to "
                            "half a minute; longer without the Mount tab's calibration). Gives the real Barlow "
                            "factor, to use if you like.")
        tip(self.use_b, "Set the Barlow factor to the measured one. The focal length stays as typed: with no "
                        "Barlow the factor then says how far the real focal length is from it (an SCT's changes "
                        "with where it is focused).")
        tip(self.measure_label, "The last measurement: how and on what, the real focal length and image scale, "
                                "and the Barlow factor they give.")
        self.measure_b.clicked.connect(self._measure_clicked)
        self.use_b.clicked.connect(self._use_measured)
        self._measuring: threading.Thread | None = None
        self._measure_stop = threading.Event()
        self._measure_state: dict = {}  # written by the measuring thread: "progress", "result", "error"
        self._measured = None  # (real effective focal length mm, ScaleResult) of the last measurement
        lay.addWidget(g)

        g = QGroupBox("Camera orientation (Object view)")
        self.view_angle = _spin(0.0, 359.0, s.view_north_angle % 360.0, 1.0, 0, " °")
        self.view_angle.setWrapping(True)
        self.view_mirror = QCheckBox("Mirrored image (diagonal or flip mirror)")
        self.view_mirror.setChecked(s.view_mirrored)
        self.view_note = QLabel("")
        self.view_note.setWordWrap(True)
        _pair_grid(g, [[("North at", self.view_angle), (None, self.view_mirror)], [(None, self.view_note, 2)]])
        tip(self.view_angle, "Where north is on the camera's image, in degrees clockwise from the top. Only used "
                             "while lock-on is not calibrated (Mount tab): the calibration measures it, and turns "
                             "the Object view with the sky. You can also drag the Object view's picture to turn "
                             "it.")
        tip(self.view_mirror, "The image is mirrored against the sky: a star diagonal or a flip mirror in front of "
                              "the camera does this. A camera straight behind a refractor, SCT or Newtonian sees "
                              "the sky turned but not mirrored. Only used while lock-on is not calibrated.")
        tip(self.view_note, "Where the Object view's orientation comes from now.")
        self.view_angle.valueChanged.connect(self._view_changed)
        self.view_mirror.toggled.connect(self._view_changed)
        lay.addWidget(g)

        g = QGroupBox("Jupiter's Great Red Spot")
        self.grs_l2 = _spin(0.0, 359.9, s.grs_l2, 1.0, 1, " °")
        self.grs_l2.setWrapping(True)
        self.grs_date = QLineEdit(s.grs_date)
        self.grs_date.setPlaceholderText("YYYY-MM-DD")
        self.grs_drift = _spin(-10.0, 10.0, s.grs_drift, 0.05, 2, " °/month")
        self.grs_note = QLabel("")
        self.grs_note.setWordWrap(True)
        self.grs_auto = QCheckBox("Update from the internet")
        self.grs_auto.setChecked(s.grs_auto)
        self.grs_now_b = QPushButton("Update now")
        _pair_grid(g, [[("Longitude (II)", self.grs_l2), ("On", self.grs_date)],
                       [("Drift", self.grs_drift), (None, self.grs_auto)],
                       [(None, self.grs_note), (None, self.grs_now_b)]])
        tip(self.grs_l2, "The Great Red Spot's longitude in System II on the date beside it. It drifts slowly and "
                         "unevenly, so it is taken from the internet once a day (see the box). To use your own "
                         "value, from JUPOS, the BAA or ALPO, type it here: that turns the updates off. Used for "
                         "the Object view and the time the spot crosses the central meridian.")
        tip(self.grs_date, "The date the longitude holds for (year-month-day).")
        tip(self.grs_drift, "How far the spot drifts in System II longitude per month (positive: toward higher "
                            "longitudes). Recently about +1.5 to +2 °/month.")
        tip(self.grs_auto, "Once a day, ask IMCCE's JGRS service (Paris Observatory, from the JUPOS "
                           "measurements) for the longitude today and the drift over the last 60 days; if it does "
                           "not answer, read the values on Sky & Telescope's transit page. Offline, the last values "
                           "are kept. Only the dates are sent. Typing a value turns this off.")
        tip(self.grs_now_b, "Ask now (and turn the updates on).")
        tip(self.grs_note, "Where the values come from, and the longitude they give for today.")
        self.grs_l2.valueChanged.connect(self._grs_changed)
        self.grs_drift.valueChanged.connect(self._grs_changed)
        self.grs_date.editingFinished.connect(self._grs_changed)
        self.grs_auto.toggled.connect(self._grs_auto_changed)
        self.grs_now_b.clicked.connect(self._grs_update_now)
        lay.addWidget(g)

        g = QGroupBox("Computer clock")
        self.clock_check = QCheckBox("Check against internet time")
        self.clock_check.setChecked(s.clock_check)
        self.clock_correct = QCheckBox("Correct the recording times")
        self.clock_correct.setChecked(s.clock_correct)
        self.clock_now_b = QPushButton("Check now")
        self.clock_state = QLabel("")
        self.clock_state.setWordWrap(True)
        _pair_grid(g, [[(None, self.clock_check), (None, self.clock_correct)],
                       [(None, self.clock_state), (None, self.clock_now_b)]])
        tip(self.clock_check, "When the program starts and every 2 hours, ask an internet time server (pool.ntp.org) "
                              "how far the computer's clock is off, and warn in the status bar from 0.5 s. WinJUPOS "
                              "combines and derotates captures by their times, and Jupiter's surface moves 0.1″ in "
                              "about 25 seconds. Only the computer's current time is sent. The error is also written "
                              "into every recording's .txt file.")
        tip(self.clock_correct, "Add the measured error to the times in every recording (the file name, the SER "
                                "timestamps and the .txt file), so they are right even when the computer's clock "
                                "is not (setting the clock itself needs administrator rights). The .txt file says "
                                "by how much the times were corrected.")
        tip(self.clock_now_b, "Ask an internet time server now.")
        tip(self.clock_state, "The computer clock's error at the last check.")
        self.clock_check.toggled.connect(self._clock_check_changed)
        self.clock_correct.toggled.connect(self._clock_correct_changed)
        self.clock_now_b.clicked.connect(lambda: self.win.check_clock(manual=True))
        lay.addWidget(g)

        g = QGroupBox("Jet stream forecast")
        self.jet_forecast = QCheckBox("Get the forecast (Open-Meteo)")
        self.jet_forecast.setChecked(s.jet_forecast)
        self.jet_now_b = QPushButton("Get now")
        self.jet_state = QLabel("")
        self.jet_state.setWordWrap(True)
        self.jet_site = QLabel("")
        self.jet_site.setWordWrap(True)
        _pair_grid(g, [[(None, self.jet_forecast), (None, self.jet_now_b)],
                       [(None, self.jet_state, 2)],
                       [(None, self.jet_site, 2)]])
        tip(self.jet_forecast, "Fast wind high up (9–12 km, where airliners fly) makes the image boil: on many "
                               "nights it decides the seeing. With this on, the program asks Open-Meteo "
                               "(open-meteo.com, free) every 3 hours for the wind there, and the Object view shows "
                               "it now and its calmest hour tonight. Under about 20 m/s it rarely spoils the "
                               "seeing; over about 35 m/s it usually does.\n"
                               "The request carries your site's latitude and longitude, rounded to 0.1° (about "
                               "10 km), and nothing else. Off until you turn it on.\n"
                               "Weather data by Open-Meteo.com, CC BY 4.0.")
        tip(self.jet_now_b, "Ask Open-Meteo now.")
        tip(self.jet_state, "The last forecast: when it was fetched and the wind now.")
        tip(self.jet_site, "The position the forecast is for: the mount's own site when the connected mount "
                           "reports one, otherwise the latitude and longitude on the Mount tab.")
        self.jet_forecast.toggled.connect(self._jet_forecast_changed)
        self.jet_now_b.clicked.connect(lambda: self.win.fetch_jet(manual=True))
        self.show_jet_state()
        self.show_jet_site()
        lay.addWidget(g)

        from ...update import version_text

        g = QGroupBox("Program")
        self.version_label = QLabel(f"Planetary Imager {version_text()}")
        self.check_updates = QCheckBox("Look for new versions")
        self.check_updates.setChecked(s.check_updates)
        self.check_now_b = QPushButton("Check now")
        self.update_state = QLabel("")
        self.update_state.setWordWrap(True)
        self.report_b = QPushButton("Report a problem")
        self.log_folder_b = QPushButton("Open log folder")
        _pair_grid(g, [[("Version", self.version_label), (None, self.check_updates)],
                       [(None, self.update_state), (None, self.check_now_b)],
                       [(None, self.report_b), (None, self.log_folder_b)]])
        tip(self.report_b, "Something wrong, missing or confusing? Opens a text to edit and post, with what the "
                           "program knows. Nothing is sent by itself.")
        tip(self.log_folder_b, "Open the folder with the log file (app.log) and the settings (settings.json).")
        self.report_b.clicked.connect(self.win.report_problem)
        self.log_folder_b.clicked.connect(_open_log_folder)
        tip(self.version_label, "The version of this program (also in the window title and in every "
                                "recording's .txt file).")
        tip(self.check_updates, "Once a day, ask GitHub whether a newer version has been released, and say so in "
                                "a bar above the live view (never during a recording). Only the release list is "
                                "read; nothing about you or your computer is sent.")
        tip(self.check_now_b, "Ask GitHub now whether a newer version has been released.")
        tip(self.update_state, "What GitHub said the last time.")
        self.check_updates.toggled.connect(self._check_updates_changed)
        self.check_now_b.clicked.connect(lambda: self.win.check_for_update(manual=True))
        lay.addWidget(g)
        lay.addStretch(1)
        self.show_update_state()
        self.show_grs_state()
        self.show_clock_state()
        self.on_connected()

    # ------------------------------------------------------------------ new versions
    def _check_updates_changed(self, on: bool) -> None:
        self.ctx.settings.check_updates = on
        if on:
            self.win.check_for_update()
        self.win._show_update_bar()

    def show_update_state(self, text: str | None = None) -> None:
        """The last answer from GitHub (or `text`, e.g. while asking)."""
        if text is None:
            from datetime import datetime

            from ... import update

            s = self.ctx.settings
            if not s.update_checked_at:
                text = "not checked yet"
            else:
                when = datetime.fromtimestamp(s.update_checked_at).strftime("%Y-%m-%d %H:%M")
                if not s.update_latest:
                    text = f"no release published yet (checked {when})"
                elif update.is_newer(s.update_latest):
                    text = f"{update.version_text(s.update_latest)} is available (checked {when})"
                else:
                    text = f"this is the newest version (checked {when})"
        self.update_state.setText(text)

    # ------------------------------------------------------------------ the computer's clock
    def _clock_check_changed(self, on: bool) -> None:
        self.ctx.settings.clock_check = on
        if on:
            self.win.check_clock()
        self.win.show_clock_warning()

    def _jet_forecast_changed(self, on: bool) -> None:
        self.ctx.settings.jet_forecast = on
        self.jet_now_b.setEnabled(on)
        if on:
            self.win.fetch_jet(manual=True)
        else:
            self.ctx.jet = None
            self.show_jet_state()
        self.show_jet_site()

    def show_jet_site(self, site=None, source: str | None = None) -> None:
        """The position the forecast is for, and a warning while it is still the program's default."""
        if not self.ctx.settings.jet_forecast:
            self.jet_site.setText("")
            return
        if site is None:
            site, source = self.win.site_and_source()
        lat, lon = site.latitude, site.longitude
        where = (f"{abs(lat):.1f}° {'N' if lat >= 0 else 'S'}, {abs(lon):.1f}° {'E' if lon >= 0 else 'W'}")
        text = f"For {where} ({'from the mount' if source == 'mount' else 'Mount tab'})."
        if self.win.site_is_default(source):
            text += (" <b>⚠ This is the program's default position, not yours: enter your site's latitude "
                     "and longitude on the Mount tab.</b>")
        self.jet_site.setText(text)

    def show_jet_state(self, text: str | None = None) -> None:
        """The last forecast (or `text`, e.g. while asking)."""
        from ... import weather

        self.jet_now_b.setEnabled(self.ctx.settings.jet_forecast)
        if text is None:
            fc = self.ctx.jet
            if not self.ctx.settings.jet_forecast:
                text = "off: nothing is sent"
            elif fc is None:
                text = "no forecast yet"
            else:
                from datetime import timezone

                from ...bodies.info import local_hm

                now = datetime.now(timezone.utc)
                when = datetime.fromtimestamp(fc.fetched_at).strftime("%H:%M")
                text = f"{weather.summary(fc, now, local_hm)} (fetched {when}). {weather.CREDIT}"
        self.jet_state.setText(text)

    def _clock_correct_changed(self, on: bool) -> None:
        self.ctx.settings.clock_correct = on
        self.win.show_clock_warning()
        self.show_clock_state()

    def show_clock_state(self, text: str | None = None) -> None:
        """The last check (or `text`, e.g. while asking)."""
        if text is None:
            c = self.ctx.clock
            if c is None:
                text = "not checked yet"
            else:
                when = datetime.fromtimestamp(c.checked_at).strftime("%H:%M")
                text = f"{c.text()} ({c.server}, {when})"
                if self.ctx.settings.clock_correct and abs(c.error_s) >= 0.001:
                    text += f"; recording times corrected by {-c.error_s:+.3f} s"
        self.clock_state.setText(text)

    # ------------------------------------------------------------------ the Object view
    def _view_changed(self, *_) -> None:
        s = self.ctx.settings
        s.view_north_angle, s.view_mirrored = self.view_angle.value(), self.view_mirror.isChecked()
        self.win.object_view_changed()

    def show_view_orientation(self) -> None:
        """The hand-set orientation changed elsewhere (dragged or mirrored in the Object view)."""
        s = self.ctx.settings
        for w, v in ((self.view_angle, round(s.view_north_angle) % 360), (self.view_mirror, s.view_mirrored)):
            w.blockSignals(True)
            w.setValue(v) if w is self.view_angle else w.setChecked(v)
            w.blockSignals(False)

    def _grs_changed(self, *_) -> None:
        from datetime import date

        s = self.ctx.settings
        text = self.grs_date.text().strip()
        try:
            date.fromisoformat(text)
        except ValueError:
            self.grs_date.setText(s.grs_date)
            text = s.grs_date
        new = (round(self.grs_l2.value(), 1), text, round(self.grs_drift.value(), 2))
        if new == (round(s.grs_l2, 1), s.grs_date, round(s.grs_drift, 2)):
            return  # (e.g. the date field left without a change)
        s.grs_l2, s.grs_date, s.grs_drift = self.grs_l2.value(), text, self.grs_drift.value()
        s.grs_source = ""  # typed in: the user's own values
        if s.grs_auto:
            s.grs_auto = False
            self.grs_auto.blockSignals(True)
            self.grs_auto.setChecked(False)
            self.grs_auto.blockSignals(False)
        if self.ctx.sky is not None:
            self.ctx.sky.grs = (s.grs_l2, s.grs_date, s.grs_drift)
        self.show_grs_state()
        self.win.object_view_changed()

    def _grs_auto_changed(self, on: bool) -> None:
        self.ctx.settings.grs_auto = on
        if on:
            self.win.update_grs(manual=True)
        else:
            self.show_grs_state()

    def _grs_update_now(self) -> None:
        if not self.grs_auto.isChecked():
            self.grs_auto.setChecked(True)  # (asks)
        else:
            self.win.update_grs(manual=True)

    def show_grs_values(self) -> None:
        """The values changed from the internet: show them (without counting it as typing)."""
        s = self.ctx.settings
        for w, v in ((self.grs_l2, s.grs_l2), (self.grs_drift, s.grs_drift)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.grs_date.setText(s.grs_date)
        self.show_grs_state()

    def show_grs_state(self, state: str | None = None) -> None:
        """Where the values come from (or `state`, e.g. while asking) and the longitude today."""
        from datetime import datetime, timezone

        s = self.ctx.settings
        if state is None:
            if s.grs_source:
                when = datetime.fromtimestamp(s.grs_checked_at).strftime("%Y-%m-%d") if s.grs_checked_at else ""
                state = f"from {s.grs_source}" + (f", {when}" if when else "")
            else:
                from ...bodies.info import GRS_DEFAULT

                state = "built-in values" if (s.grs_l2, s.grs_date, s.grs_drift) == GRS_DEFAULT else "your values"
        lon = self.win.grs_longitude(datetime.now(timezone.utc))
        self.grs_note.setText(f"{state}: today about {lon:.0f}°")

    # ------------------------------------------------------------------ measuring the image scale
    def _measure_clicked(self) -> None:
        if self._measuring is not None:
            self._measure_stop.set()  # (the button says Stop while it measures)
            return
        from ...imaging import scale as image_scale

        ctx, win = self.ctx, self.win
        eng, cam = ctx.engine, ctx.camera
        key = win.capture.body_key()
        why = (f"{ctx.no_pictures()}." if ctx.no_pictures()
               else "Pick the object at the top left first (Jupiter, Mars, Venus, the Sun, the Moon …)."
               if not key
               else "Not while the Moon mosaic runs." if ctx.mosaic is not None and ctx.mosaic.active
               else f"Not while a {ctx.flat_dark.spec.kind} is recorded." if ctx.flat_dark is not None else "")
        if why:
            self.measure_label.setText(why)
            return
        bv = win.body_view()
        moon, orientation = None, None
        if key == "moon":
            from ...lunar import maps

            win.ensure_lunar_maps()
            moon = (win.lunar_view(), maps.get() if maps.available() else None)
            orientation = win.moon.solved_orientation()
        scale = ctx.image_scale()

        def grab():
            f, raw = eng.latest_pair()
            return raw if raw is not None else f

        state = self._measure_state = {"progress": "starting", "focal": ctx.settings.effective_focal_mm}
        stop = self._measure_stop
        stop.clear()

        def run() -> None:
            try:
                state["result"] = image_scale.measure(grab, bv, scale, moon, orientation,
                                                      progress=lambda t: state.__setitem__("progress", t),
                                                      stop=stop.is_set)
            except image_scale.ScaleError as e:
                state["error"] = str(e)
            except Exception:  # noqa: BLE001
                log.exception("measuring the image scale")
                state["error"] = "failed (see the log file)"

        self._measuring = threading.Thread(target=run, name="image-scale", daemon=True)
        self._measuring.start()
        self.measure_b.setText("Stop")
        self.use_b.setVisible(False)
        self.measure_label.setText(f"Measuring on {bv.body.name} …")
        win.log(f"Measuring the image scale on {bv.body.name}")

    def _measure_tick(self) -> None:
        """Show how far the measurement is, and its result once it is done."""
        t, st = self._measuring, self._measure_state
        if t is None:
            return
        if t.is_alive():
            self.measure_label.setText(f"Measuring: {st.get('progress', '')} …")
            return
        self._measuring = None
        self.measure_b.setText("Measure")
        if "error" in st:
            msg = "stopped" if st["error"] == "stopped" else f"could not measure: {st['error']}"
            self.measure_label.setText(msg[0].upper() + msg[1:] + ".")
            self.win.log(f"Image scale: {msg}")
            return
        r = st["result"]
        self._measured = (st["focal"] * r.factor, r)
        self._show_measured(log=True)

    def _show_measured(self, log: bool = False) -> None:
        """The last measurement against the Setup tab's values now (they may have changed since)."""
        if self._measured is None:
            return
        focal, r = self._measured
        s, cam = self.ctx.settings, self.ctx.camera
        eff = s.effective_focal_mm
        barlow = focal / s.focal_mm
        off = round(focal / eff - 1, 3) + 0.0  # (+ 0.0: no "-0.0%")
        lines = [f"Measured {r.how}: real focal length {focal:.0f} mm ± {r.uncertainty:.1%}, "
                 f"{off:+.1%} from the {eff:.0f} mm set."]
        if cam is not None:
            lines[0] += f" Image scale {206.265 * cam.info.pixel_um / focal:.3f}\"/px at bin 1."
        good = 0.2 <= barlow <= 8.0
        if abs(off) <= r.uncertainty:
            lines.append(f"That agrees with the Barlow factor set ({s.barlow:.3f}×).")
        elif good:
            lines.append(f"Barlow factor {barlow:.3f}× instead of {s.barlow:.3f}×.")
        else:
            lines.append(f"That is a Barlow factor of {barlow:.2f}×, outside 0.2–8×: check the focal length.")
        self.measure_label.setText(" ".join(lines))
        self.use_b.setText(f"Use {barlow:.3f}×")
        self.use_b.setVisible(good and abs(round(barlow, 3) - s.barlow) >= 0.0005)
        if log:
            self.win.log(f"Image scale measured {r.how}: real focal length {focal:.0f} mm "
                         f"(± {r.uncertainty:.1%}), {off:+.1%} from the {eff:.0f} mm set; Barlow {barlow:.3f}×")

    def _use_measured(self) -> None:
        if self._measured is None:
            return
        barlow = round(self._measured[0] / self.ctx.settings.focal_mm, 3)
        old = self.ctx.settings.barlow
        sky = self.ctx.sky
        # the simulator: its telescope stays the same, only what the Setup tab says about it changes. (Its
        # real Barlow is set as an error against the Setup tab's: that error now shrinks to what is left)
        real = sky.optics.focal_mm * (1 + sky.optics.barlow_error_pct / 100) if sky is not None else None
        self.barlow.setValue(barlow)  # (sets it, and everything that uses the scale starts afresh)
        self.win.capture.same_telescope()  # (only its number is better known: the picture is the same)
        if sky is not None:
            sky.optics.barlow_error_pct = round((real / self.ctx.settings.effective_focal_mm - 1) * 100, 2)
            self.win.simulator.show_optics()
        self.win.log(f"Barlow factor {old:.3f}× → {barlow:.3f}×, from the measured image scale")
        self._show_measured()
        self._measured = None  # (it has done its work: what is changed from here on is another telescope or Barlow)

    # ------------------------------------------------------------------ changes
    def _name_changed(self) -> None:
        self.ctx.settings.telescope = self.tel_name.text().strip()

    def _optics_changed(self, *_) -> None:
        s = self.ctx.settings
        s.aperture_mm, s.focal_mm, s.barlow = self.aperture.value(), self.focal.value(), self.barlow.value()
        self.win.apply_optics()
        self.win.capture.optics_changed()
        self._show()
        if self._measured is not None:
            self._show_measured()
        elif self._measuring is None:
            self.measure_label.setText("")

    def _pixel_changed(self, *_) -> None:
        self.ctx.settings.pixel_um_override = self.px_size.value() if self.px_override.isChecked() else 0.0
        self.win.apply_optics()
        self._show()

    def _sensor_changed(self, _=None) -> None:
        if self._showing_sensor or self.ctx.camera is None:
            return
        key, kind = self.ctx.settings.camera_choice, self.sensor.currentData()
        if kind:
            self.ctx.settings.sensor_override[key] = kind
        else:
            self.ctx.settings.sensor_override.pop(key, None)
        self.win.apply_sensor()

    _showing_sensor = False

    def _show_sensor(self) -> None:
        """The sensor choice as it is for the connected camera."""
        cam = self.ctx.camera
        self._showing_sensor = True
        try:
            reported = "As the driver reports"
            if cam is not None:
                reported += f" ({sensor_text(cam.reported_bayer)})"
            self.sensor.setItemText(0, reported)
            kind = self.ctx.settings.sensor_override.get(self.ctx.settings.camera_choice, "") if cam else ""
            self.sensor.setCurrentIndex(max(0, self.sensor.findData(kind)))
        finally:
            self._showing_sensor = False

    def _sim_changed(self, *_) -> None:
        s = self.ctx.settings
        s.sim_sensor_w, s.sim_sensor_h, s.sim_pixel_um = int(self.sim_w.value()), int(self.sim_h.value()), \
            self.sim_px.value()
        s.sim_sensor_mono = self.sim_mono.isChecked()

    # ------------------------------------------------------------------ display
    def _is_sim(self) -> bool:
        return getattr(self.ctx.camera, "sky", None) is not None

    def on_connected(self) -> None:
        cam = self.ctx.camera
        if cam is not None and not self._is_sim() and not self.px_override.isChecked() \
                and self.ctx.driver_pixel_um > 0:
            self.px_size.blockSignals(True)
            self.px_size.setValue(self.ctx.driver_pixel_um)  # a starting point if the override is turned on
            self.px_size.blockSignals(False)
        self._show_sensor()
        self.on_tick()  # enables the controls
        self._show()

    def on_tick(self) -> None:
        busy = self.ctx.mosaic is not None and self.ctx.mosaic.active  # it plans and moves with the scale
        self.focal.setEnabled(not busy)
        self.barlow.setEnabled(not busy)
        self.use_b.setEnabled(not busy)
        self._measure_tick()
        self.px_override.setEnabled(not busy and not self._is_sim())
        self.px_size.setEnabled(self.px_override.isEnabled() and self.px_override.isChecked())
        eng = self.ctx.engine
        # (not while recording: the file's colour format is set by its first frame)
        self.sensor.setEnabled(self.ctx.camera is not None and not busy and not (eng is not None and eng.recording))
        if self.isVisible():
            self._show()  # the binning and the ROI can change
            _, source, manual = self.win.sky_orientation()
            if self.view_note.text() != source:
                self.view_note.setText(source)
            self.view_angle.setEnabled(manual)
            self.view_mirror.setEnabled(manual)

    def _show(self) -> None:
        s, cam = self.ctx.settings, self.ctx.camera
        eff = s.effective_focal_mm
        fr = eff / s.aperture_mm if s.aperture_mm > 0 else 0.0
        self.optics_label.setText(f"Effective {eff:.0f} mm, f/{fr:.1f}")
        if cam is None:
            self.cam_label.setText("No camera connected.")
            self.scale_label.setText("Connect a camera to see the image scale and field of view.")
            return
        i = cam.info
        drv = self.ctx.driver_pixel_um
        self.cam_label.setText(
            f"{i.name}: {i.max_width} × {i.max_height} px of {drv:g} µm "
            f"({i.max_width * drv / 1000:.1f} × {i.max_height * drv / 1000:.1f} mm)"
            + ("" if abs(i.pixel_um - drv) < 1e-9 else f"; using {i.pixel_um:g} µm") + f", {sensor_text(i.bayer)}")
        sc1 = cam.pixel_scale(eff) / (cam.roi.bin if cam.roi else 1)  # bin 1
        b = cam.roi.bin if cam.roi else 1
        lines = [f"{sc1:.3f}\"/px" + (f" ({sc1 * b:.3f}\"/px at bin {b})" if b > 1 else ""),
                 f"Full sensor: {i.max_width * sc1 / 60:.1f}′ × {i.max_height * sc1 / 60:.1f}′"]
        if cam.roi is not None:
            r = cam.roi
            lines.append(f"Region of interest: {r.w * b * sc1 / 60:.1f}′ × {r.h * b * sc1 / 60:.1f}′ "
                         f"({r.w} × {r.h} px)")
        lo, hi = 3.5 * i.pixel_um, 5.0 * i.pixel_um
        if fr > 0:
            verdict = ("coarser than" if fr < lo else "finer than" if fr > hi else "within") \
                + f" the usual f/{lo:.0f}–f/{hi:.0f}"
            lines.append(f"Sampling: f/{fr:.1f} with {i.pixel_um:g} µm pixels, {verdict} "
                         "(3.5–5 × the pixel size; good seeing allows finer).")
        self.scale_label.setText("\n".join(lines))
