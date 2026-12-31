"""The Simulator tab: the simulated sky and optics."""
from __future__ import annotations

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateTimeEdit, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QSlider,
    QVBoxLayout,
)

from ...hardware.sim.scenes import SCENE_NAMES
from .. import theme
from ..widgets import Panel, tip


class SimulatorPanel(Panel):
    title = "Simulator"
    tab_tip = "Controls for the simulated sky and optics (only active with the simulated camera)."
    SLIDER_TIPS = {
        "goto_deg_s": "Top speed of the simulated mount's GoTo at 100 % (the GoTo speed on the Mount tab scales "
                      "it). Real mounts reach about 1-5 °/s.",
        "goto_accel_deg_s2": "How fast the simulated mount speeds up and slows down in a GoTo. This is what makes "
                             "short moves (Moon mosaic tiles) take a second or two, as on a real mount.",
        "focus_pos": "Simulated focuser. 0 = perfect focus. Turn it to practise with the Focus tab.",
        "seeing_fwhm": "Atmospheric seeing (blur) in arcseconds: about 1\" is good, 3\" is poor.",
        "seeing_tau_s": "How fast the seeing changes, in milliseconds: about 5 ms under a fast jet stream, 20–50 "
                        "ms on a calm night. Exposures longer than this smear the image (the image moves during "
                        "them) and dilute the lucky moments. Try the exposure advice on the Capture tab.",
        "clouds_pct": "How much of the light clouds take away. Pull it up while a Moon mosaic runs: the tiles taken "
                      "behind clouds are missing at the end, and the mosaic offers to take them again.",
        "adc_dispersion": "Simulated atmospheric dispersion (blue-red separation). Practise with the ADC tab.",
        "adc_angle_deg": "Direction of the simulated dispersion in the image.",
        "collimation_error": "Simulated miscollimation (coma). 0 = perfectly collimated. "
                             "Practise with the Collimation tab.",
        "collimation_angle_deg": "Direction of the simulated miscollimation: to this side the shadow is off in a defocused "
                                 "star. In focus the flare points to the other side, as in a real telescope.",
        "drift_ra": "Simulated tracking error in RA. Lock-on (Mount tab) should cancel it.",
        "drift_dec": "Simulated tracking error in Dec. Lock-on (Mount tab) should cancel it.",
        "camera_angle_deg": "Rotation of the camera in the focuser: against north (equatorial, east side of the "
                            "pier) or against the vertical (alt-az). Calibrate lock-on again after turning it.",
        "barlow_error_pct": "How far the simulated telescope's real Barlow factor is from the one on the Setup "
                            "tab, in percent (positive: a longer focal length, a finer image scale). Practise "
                            "measuring the image scale (Setup tab); with a wrong scale the Moon solves fail.\n"
                            "Using the measured Barlow factor (Setup tab) leaves the simulated telescope as it is: "
                            "this then goes back to about 0.",
    }

    def __init__(self, win) -> None:
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.note = QLabel("Simulator controls (active when the simulated camera is connected). "
                           "The focus knob replaces your hand on the focuser.")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.sliders = {}
        # grouped by what they simulate: the sky, the air, the telescope, its collimation and the mount
        g = QGroupBox("Sky")
        f = QFormLayout(g)
        self.scene = QComboBox()
        self.scene.addItems(list(SCENE_NAMES))
        self.scene.setCurrentText(win.ctx.settings.sim_scene)
        f.addRow("Scene", self.scene)
        from ...hardware.sim.sky import FILTERS, FRONTS

        self.filter = QComboBox()
        for key, flt in FILTERS.items():
            self.filter.addItem(key if key == "None" else f"{key}: {flt.text}", key)
        i = self.filter.findData(win.ctx.settings.sim_filter)
        self.filter.setCurrentIndex(max(0, i))
        tip(self.filter, "The filter in front of the simulated camera. With a mono camera (e.g. 'Simulator "
                         "ASI462MM') this is how a planet is imaged in colour: one recording each through R, G "
                         "and B. Infrared and methane pass only a little light (raise the exposure or gain); "
                         "seeing is a little better at longer wavelengths.")
        self.filter.currentIndexChanged.connect(self._filter)
        f.addRow("Filter", self.filter)
        self._sim_when = None  # local datetime picked for the simulator; None = the real time
        self.sim_time = QDateTimeEdit(QDateTime.currentDateTime())
        self.sim_time.setCalendarPopup(True)
        self.sim_time.setDisplayFormat("yyyy-MM-dd HH:mm")
        tip(self.sim_time, "Date and time of the simulated sky. The Moon's phase, size and lit side follow it, "
                           "and the planets' turn, phase and moons (the object is assumed to be up). The clock "
                           "runs on from the moment picked. The Moon mosaic tab and the Object view use it.")
        self.sim_time.dateTimeChanged.connect(self._sim_time)
        self.now_b = QPushButton("Now")
        tip(self.now_b, "Go back to the real date and time.")
        self.now_b.clicked.connect(self._sim_now)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.sim_time, 1)
        row.addWidget(self.now_b)
        f.addRow("Date / time", row)
        lay.addWidget(g)

        g = QGroupBox("Atmosphere")
        f = QFormLayout(g)
        self._slider(f, "seeing_fwhm", "Seeing FWHM (\")", 3, 50, 10)
        self._slider(f, "seeing_tau_s", "Seeing time scale (ms)", 2, 100, 1000)
        self._slider(f, "clouds_pct", "Clouds (%)", 0, 100, 1)
        self._slider(f, "adc_dispersion", "Dispersion B−R (\")", 0, 50, 10)
        self._slider(f, "adc_angle_deg", "Dispersion angle (°)", 0, 359, 1)
        lay.addWidget(g)

        g = QGroupBox("Telescope and camera")
        f = QFormLayout(g)
        self._slider(f, "focus_pos", "Focus knob", -600, 800, 1)
        self._slider(f, "barlow_error_pct", "Real Barlow off by (%)", -30, 30, 1)
        self._slider(f, "camera_angle_deg", "Camera rotation (°)", 0, 359, 1)
        self.front = QComboBox()
        for key, name in FRONTS.items():
            self.front.addItem(name, key)
        tip(self.front, "What is over the front of the simulated telescope. Practise with the Flats and darks tab: a lit white "
                        "cloth for a flat, the lid for a dark.")
        self.front.currentIndexChanged.connect(lambda _: self._optic("front", self.front.currentData()))
        f.addRow("Over the front", self.front)
        self.dust = QCheckBox("Dust on the sensor")
        tip(self.dust, "Shadows of dust, and corners darker than the middle: what a flat takes out. They stay in the same place "
                       "on the sensor while the object moves.")
        self.dust.toggled.connect(lambda on: self._optic("dust", on))
        f.addRow(self.dust)
        lay.addWidget(g)

        # collimation: the error itself, and the secondary screws to practise taking it out (and the screw
        # learning) without a telescope
        g = QGroupBox("Collimation")
        v = QVBoxLayout(g)
        f = QFormLayout()
        self._slider(f, "collimation_error", "Collimation error (%)", 0, 30, 100)
        self._slider(f, "collimation_angle_deg", "Collimation angle (°)", 0, 359, 1)
        v.addLayout(f)
        v.addWidget(QLabel("Secondary screws (seen from the front)"))
        grid = QGridLayout()
        grid.setVerticalSpacing(6)
        # column headers: the turn direction (big symbol, then the words) over its two buttons
        for col, name, words in ((1, "turn_ccw", "counter-clockwise"), (3, "turn_cw", "clockwise")):
            s = QLabel()
            s.setPixmap(QIcon(theme.icon(name)).pixmap(32, 32))  # drawn icon: exact size, no font gaps
            s.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
            w = QLabel(words)
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            for lab in (s, w):
                tip(lab, f"The two buttons below turn the simulated screw {words} (seen from the front of the "
                         "telescope).")
            grid.addWidget(s, 0, col, 1, 2)
            grid.addWidget(w, 1, col, 1, 2)
        for i in range(3):
            grid.addWidget(QLabel(f"#{i + 1}"), i + 2, 0)
            for j, (txt, turns) in enumerate((("⅛ turn", -0.125), ("1/32 turn", -1 / 32), ("1/32 turn", 1 / 32),
                                              ("⅛ turn", 0.125))):
                b = QPushButton(txt)
                way = "clockwise" if turns > 0 else "counter-clockwise"
                b.setAccessibleName(f"Turn simulated screw {i + 1} {way} {abs(turns):g} turn")
                tip(b, f"Turn simulated screw #{i + 1} {way} by {abs(turns):g} turn "
                       f"(as seen from the front of the telescope).")
                b.clicked.connect(lambda _=False, i=i, t=turns: self._turn(i, t))
                grid.addWidget(b, i + 2, j + 1)
        v.addLayout(grid)
        lay.addWidget(g)

        g = QGroupBox("Mount")
        f = QFormLayout(g)
        self.mount_info = QLabel("")
        self.mount_info.setWordWrap(True)
        self.flip_b = QPushButton("Meridian flip")
        self.flip_b.clicked.connect(self._flip)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.mount_info, 1)
        row.addWidget(self.flip_b)
        f.addRow("Type", row)
        tip(self.mount_info, "The simulated mount is of the type chosen on the Mount tab, at its latitude. "
                             "Alt-az: the field turns with the parallactic angle, set by the date and time "
                             "(move the time an hour on to see it).")
        tip(self.flip_b, "Equatorial: move the telescope to the other side of the pier. The image turns 180°; "
                         "lock-on and the mosaic should keep working without a new calibration.")
        self._slider(f, "drift_ra", "Drift RA (\"/s)", -100, 100, 100)
        self._slider(f, "drift_dec", "Drift Dec (\"/s)", -100, 100, 100)
        self._slider(f, "goto_deg_s", "GoTo top speed (°/s)", 1, 60, 10)
        self._slider(f, "goto_accel_deg_s2", "GoTo acceleration (°/s²)", 1, 50, 10)
        lay.addWidget(g)
        lay.addStretch(1)
        tip(self.scene, "Object shown by the simulated camera: the planets and the Sun as they look at the "
                        "simulated date and time (moons, the Great Red Spot, today's sunspots once downloaded), "
                        "the Moon, or a star for practising collimation.\nFollows the object picked on the "
                        "Capture tab.")
        self.scene.currentTextChanged.connect(self._scene)
        self.on_connected()

    def _slider(self, f: QFormLayout, key: str, label: str, lo: int, hi: int, scale: float) -> None:
        """A row of `f`: a slider for the simulated optics' `key` (its value × scale) and the value shown."""
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(lo, hi)
        val = QLabel("")
        val.setMinimumWidth(48)
        row = QHBoxLayout()
        row.addWidget(s)
        row.addWidget(val)
        f.addRow(label, row)
        s.valueChanged.connect(lambda v, k=key, sc=scale, lb=val: self._set(k, v / sc, lb))
        self.sliders[key] = (s, scale, val)
        tip(s, self.SLIDER_TIPS[key])
        s.setAccessibleName(label)

    def on_connected(self) -> None:
        sky = self.ctx.sky
        self.setEnabled(sky is not None)
        if sky is None:
            return
        sky.set_time(self._sim_when)
        sky.optics.front, sky.optics.dust = self.front.currentData(), self.dust.isChecked()
        self.win.apply_mount_type()
        self.show_optics()

    def show_optics(self) -> None:
        """The sliders as the simulated optics are now."""
        sky = self.ctx.sky
        if sky is None:
            return
        for key, (s, scale, lb) in self.sliders.items():
            s.blockSignals(True)
            s.setValue(int(round(getattr(sky.optics, key) * scale)))
            s.blockSignals(False)
            lb.setText(self._shown(key, getattr(sky.optics, key)))

    def _optic(self, key: str, v) -> None:
        if self.ctx.sky is not None:
            setattr(self.ctx.sky.optics, key, v)

    @staticmethod
    def _shown(key: str, v: float) -> str:
        return f"{v * 1000:g}" if key == "seeing_tau_s" else f"{v:g}"  # (kept in seconds, shown in ms)

    def _set(self, key: str, v: float, lb: QLabel) -> None:
        sky = self.ctx.sky
        if sky is not None:
            setattr(sky.optics, key, v)
            lb.setText(self._shown(key, v))

    def _turn(self, index: int, turns: float) -> None:
        sky = self.ctx.sky
        if sky is None:
            return
        sky.turn_screw(index, turns)
        self.on_connected()  # show the new collimation error / angle on the sliders

    def on_tick(self) -> None:
        sky = self.ctx.sky
        if sky is None:
            return
        ra, dec = sky.target_radec()
        if sky.mount_type == "altaz":
            from ...control.field import field_rotation_rate

            ha = sky.hour_angle()
            self.mount_info.setText(f"Alt-az at {sky.latitude:.1f}°: hour angle {ha:+.1f} h, field turned "
                                    f"{sky.field_angle():+.1f}°, {field_rotation_rate(ha, dec, sky.latitude):+.1f}°/h")
        else:
            self.mount_info.setText(f"Equatorial, telescope on the {'east' if sky.pier_side == 'E' else 'west'} "
                                    "side of the pier")
        self.flip_b.setEnabled(sky.mount_type == "eq")

    def _flip(self) -> None:
        sky = self.ctx.sky
        if sky is not None:
            sky.flip()
            sa = self.ctx.sky_angle
            if sa is not None:
                sa.invalidate()
            self.win.log(f"Simulator: meridian flip, telescope now on the "
                         f"{'east' if sky.pier_side == 'E' else 'west'} side of the pier")
            self.on_tick()

    def _sim_time(self, qdt: QDateTime) -> None:
        self._sim_when = qdt.toPython().astimezone()  # the picker shows local time
        self._apply_time()

    def _sim_now(self) -> None:
        self._sim_when = None
        self.sim_time.blockSignals(True)
        self.sim_time.setDateTime(QDateTime.currentDateTime())
        self.sim_time.blockSignals(False)
        self._apply_time()

    def _apply_time(self) -> None:
        sky = self.ctx.sky
        if sky is not None:
            sky.set_time(self._sim_when)
        if self.ctx.sky_angle is not None:
            self.ctx.sky_angle.invalidate()
        self.win.mosaic.plan_changed()
        self.win.object_view_changed()

    def _filter(self, _=None) -> None:
        key = self.filter.currentData()
        self.ctx.settings.sim_filter = key
        if self.ctx.sky is not None:
            self.ctx.sky.optics.filter = key
            self.win.capture.simulated_filter(key)
            self.win.log(f"Simulator filter: {key}")

    def show_scene(self, name: str) -> None:
        """Show `name` as the scene without acting on it (the Capture tab's object changed)."""
        self.scene.blockSignals(True)
        self.scene.setCurrentText(name)
        self.scene.blockSignals(False)

    def _scene(self, name: str) -> None:
        if why := self.win.capture.object_locked():
            self.win.log(f"Scene not changed: {why}")
            self.show_scene(self.ctx.settings.sim_scene)
            return
        sky = self.ctx.sky
        self.ctx.settings.sim_scene = name
        if sky is not None:
            sky.set_scene(name)
            self.win.log(f"Simulator scene: {name}")
        # the Capture tab's object follows (a star: generic)
        self.win.capture.set_body("" if name == "star" else name, announce=False, follow_sim=False)
        if name == "moon":
            self.win.ensure_lunar_maps()
