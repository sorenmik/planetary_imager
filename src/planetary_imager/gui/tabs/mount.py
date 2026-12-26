"""The Mount tab: moving the mount by hand, its calibration, lock-on, and centring a clicked spot."""
from __future__ import annotations

import html
import math
import threading
import time
from dataclasses import replace

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from .. import theme
from ..widgets import Panel, _pair_grid, _spin, box_plot, style, tip

LOST_AGAIN_S = 60.0  # broken clouds: that lock-on lost the object is told at most this often
NO_ANSWER_S = 5.0  # a mount silent for so long, and asked three times or more, has lost its cable or its power

OBJECT_RATE = {"sun": "solar", "moon": "lunar"}  # the tracking rate of an object; the others: sidereal


class _CompactPlot(pg.PlotWidget):
    """A plot that asks for less height than pyqtgraph's 483 px. The tab's scroll area sizes the page from the
    preferred heights (its wrapped labels make it height-for-width), so a tall plot forces a scrollbar; this
    one still grows into any spare room."""

    def sizeHint(self) -> QSize:
        return QSize(400, 220)


def fmt_radec(ra_h: float, dec_deg: float) -> str:
    """As e.g. RA 05h 12m 03s, Dec +21° 04′ 10″."""
    from ...hardware.lx200 import format_dec, format_ra

    h, m, s = format_ra(ra_h).split(":")
    d, rest = format_dec(dec_deg).split("*")
    return f"RA {h}h {m}m {s}s, Dec {d}° {rest.replace(':', '′ ')}″"


class MountPanel(Panel):
    title = "Mount"
    tab_tip = "Manual mount control and lock-on (keep the object centred with the mount)."

    def __init__(self, win) -> None:
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.pos_label = QLabel("not connected")
        lay.addWidget(self.pos_label)
        from ...control.field import MOUNT_TYPES

        s = win.ctx.settings
        g = QGroupBox("Mount")
        grid = QGridLayout(g)
        self.mount_type = QComboBox()
        for key, name in MOUNT_TYPES.items():
            self.mount_type.addItem(name, key)
        self.mount_type.setCurrentIndex(max(0, self.mount_type.findData(s.mount_type)))
        self.latitude = _spin(-90.0, 90.0, s.latitude_deg, 0.5, 1, "°")
        self.longitude = _spin(-180.0, 180.0, s.longitude_deg, 0.5, 1, "°")
        self.field_label = QLabel("")
        self.field_label.setWordWrap(True)
        grid.addWidget(tip(QLabel("Type"), "How the mount moves the telescope."), 0, 0)
        grid.addWidget(self.mount_type, 0, 1)
        grid.addWidget(tip(QLabel("Latitude"), "Latitude of your site."), 1, 0)
        grid.addWidget(self.latitude, 1, 1)
        grid.addWidget(tip(QLabel("Longitude"), "Longitude of your site, east positive."), 1, 2)
        grid.addWidget(self.longitude, 1, 3)
        from ...hardware.mount import SLEW_SPEEDS

        self.slew = QComboBox()
        for pct in SLEW_SPEEDS:
            self.slew.addItem(f"{pct} %" + (" (mount default)" if pct == 100 else ""), pct)
        self.slew.setCurrentIndex(max(0, self.slew.findData(s.slew_percent)))
        grid.addWidget(tip(QLabel("GoTo speed"), "How fast GoTo moves (Moon mosaic tiles, centring)."), 0, 2)
        grid.addWidget(self.slew, 0, 3)
        grid.addWidget(self.field_label, 2, 0, 1, 4)
        tip(self.slew, "GoTo speed as a share of the mount's own GoTo rate (OnStep's slew-rate presets). "
                       "Slower GoTos shake the telescope less, so the image settles sooner after a move "
                       "between Moon mosaic tiles; the simulated mount follows it too. Other mounts keep "
                       "the GoTo speed set on the mount (hand controller or its app).")
        self.slew.currentIndexChanged.connect(self._slew_changed)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        tip(self.mount_type, "Equatorial: the camera turns with the RA axis, so the sky keeps its angle on the "
                             "sensor, except after a meridian flip (180°). The flip is read from the mount and "
                             "the calibration is turned with it (some mounts need a new one after the first flip).\n"
                             "Alt-az: the camera stays level with the horizon and the sky slowly turns on the "
                             "sensor (field rotation). It is calculated from the mount's position and time, and "
                             "the calibration and the Moon mosaic are turned with it.\n"
                             "Changing the type needs a new calibration.")
        tip(self.latitude, "Latitude of your site (north positive). Used for the field rotation on an alt-az "
                           "mount and for the Moon's libration, when the mount does not report its site.")
        tip(self.longitude, "Longitude of your site (east positive). With the latitude it gives the Moon's "
                            "libration as seen from here (lunar plate solving and feature names), when the "
                            "mount does not report its site.")
        self.longitude.valueChanged.connect(self._longitude_changed)
        tip(self.field_label, "How the sky is turned against the camera now, and how far it has turned since "
                              "the calibration (this is compensated).")
        self.mount_type.currentIndexChanged.connect(self._mount_type_changed)
        self.latitude.valueChanged.connect(self._latitude_changed)
        lay.addWidget(g)
        g = QGroupBox("Manual")
        grid = QGridLayout(g)
        self.rate = QComboBox()
        self.rate.addItems(["guide", "center", "find", "slew"])
        self.rate.setCurrentText(s.mount_rate)
        names = {"N": "north", "S": "south", "E": "east", "W": "west"}
        for txt, d, r, c in (("N", "N", 0, 1), ("W", "W", 1, 0), ("E", "E", 1, 2), ("S", "S", 2, 1)):
            b = QPushButton(txt)
            b.setFixedSize(44, 32)
            b.setAccessibleName(f"Move {names[d]}")
            tip(b, f"Move the mount {names[d]} while the button is held down, at the selected rate.")
            b.pressed.connect(lambda d=d: self._move(d))
            b.released.connect(lambda d=d: self._stop(d))
            grid.addWidget(b, r, c)
        stop = QPushButton("■")
        stop.setFixedSize(44, 32)
        stop.setAccessibleName("Stop mount")
        tip(stop, "Stop the mount: a GoTo, button moves, lock-on, a calibration and a mosaic. The mount stays where "
                  "it is and goes on tracking.")
        stop.clicked.connect(lambda: self.stop_everything())
        grid.addWidget(stop, 1, 1)
        tip(self.rate, "Speed of the N/S/E/W buttons: guide (slowest, for fine centring), center, find, "
                       "slew (fastest).")
        grid.addWidget(tip(QLabel("Rate"), "Speed of the N/S/E/W buttons."), 0, 3)
        grid.addWidget(self.rate, 0, 4)
        self.track = QComboBox()
        self.track.addItems(["sidereal", "lunar", "solar"])
        self.track.currentTextChanged.connect(self._track)
        self._rate_for: str | None = None  # the object the rate was last set for
        self.rate_for_object()  # (the object of the last session)
        tip(self.track, "Tracking rate of the mount: sidereal for stars and planets, lunar for the Moon, "
                        "solar for the Sun.")
        grid.addWidget(tip(QLabel("Tracking"), "Tracking rate of the mount."), 1, 3)
        grid.addWidget(self.track, 1, 4)
        self.track_on = QCheckBox("Tracking on")
        self.track_on.setEnabled(False)
        tip(self.track_on, "Is the mount tracking? Untick to stop it (the sky then drifts through the view), "
                           "tick to start it again. Shows the mount's own state; greyed out when the mount "
                           "cannot tell or switch it.")
        self.track_on.clicked.connect(self._tracking_clicked)
        grid.addWidget(self.track_on, 2, 3, 1, 2)
        lay.addWidget(g)
        self._sun_told = False  # the message that the telescope is near the Sun
        self._poll = None  # the position read in the background: (mount, text, tracking, (RA, Dec)) of the last answer
        self._polling = False
        self._no_answer: list[float] = []  # when the mount was asked in vain, since its last answer
        self._no_answer_told = False

        g = QGroupBox("Lock-on (keep object centred with the mount)")
        self.track_label = QLabel("")
        self.track_label.setWordWrap(True)
        self.cal_b = QPushButton("Calibrate")
        self.cal_b.setMinimumWidth(110)
        self.cal_info = QLabel("not calibrated")
        self.cal_info.setWordWrap(True)
        self.cal_info.setTextFormat(Qt.TextFormat.RichText)
        self.where = QComboBox()
        self.where.addItems(["Sensor centre", "Where it is now"])
        self.lock_b = QPushButton("Lock")
        self.lock_b.setCheckable(True)
        self.lock_b.setMinimumSize(140, 30)
        self.lock_b.setStyleSheet(theme.action_button_stylesheet())
        self.kp = _spin(0.1, 1.0, s.lock_kp, 0.05, 2)
        self.deadband = _spin(0.5, 50, s.lock_deadband_px, 0.5, 1, " px")
        self.where.setCurrentIndex(s.lock_where if 0 <= s.lock_where < self.where.count() else 0)
        self.err = QLabel("off")
        style(self.err, "lockState", f"color: {theme.MUTED};")
        cal_row = style(QWidget(), "lockCalRow", "background: transparent;")  # the result and its button
        h = QHBoxLayout(cal_row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.cal_info, 1)
        h.addWidget(self.cal_b, 0, Qt.AlignmentFlag.AlignTop)
        lock_row = QHBoxLayout()  # the main action, with its state beside it
        lock_row.setContentsMargins(0, 6, 0, 0)
        lock_row.addWidget(self.lock_b)
        lock_row.addSpacing(10)
        lock_row.addWidget(self.err, 1)
        grid = _pair_grid(g, [[("Follows", self.track_label, 2)],
                              [("Calibration", cal_row, 2)],
                              [("Hold at", self.where), ("Gain (Kp)", self.kp)],
                              [(None, QHBoxLayout()), ("Deadband", self.deadband)],  # (empty: paints nothing)
                              [(None, lock_row, 2)]])
        grid.setVerticalSpacing(6)
        grid.itemAtPosition(1, 0).widget().setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        lay.addWidget(g)
        self.plot = _CompactPlot()
        self.plot.setMinimumHeight(160)
        self.plot.setLabel("left", "error", "px")
        self.plot.setLabel("bottom", "time", "s")
        box_plot(self.plot)
        self.plot.addLegend()
        self.plot.setMouseEnabled(x=False, y=False)  # y range is managed (always symmetric about 0)
        # 0 = on target: the goal, drawn as a distinct line (as on the ADC plot)
        self.zero_line = pg.InfiniteLine(pos=0, angle=0, movable=False,
                                         pen=pg.mkPen((90, 220, 120), width=2, style=Qt.PenStyle.DashLine),
                                         label="0 = on target",
                                         labelOpts={"position": 0.97, "color": (90, 220, 120), "anchors": [(1, 1), (1, 1)]})
        self.plot.addItem(self.zero_line)
        self.plot.setYRange(-5, 5, padding=0)
        # every frame's error (faint), and the averaged errors the lock-on acts on (dots)
        self.ex_fast = self.plot.plot(pen=pg.mkPen((255, 100, 100, 110), width=1))
        self.ey_fast = self.plot.plot(pen=pg.mkPen((100, 160, 255, 110), width=1))
        self.ex = self.plot.plot(pen=None, symbol="o", symbolSize=6, symbolPen=None,
                                 symbolBrush=(255, 100, 100), name="x")
        self.ey = self.plot.plot(pen=None, symbol="o", symbolSize=6, symbolPen=None,
                                 symbolBrush=(100, 160, 255), name="y")

        lay.addWidget(self.plot, 1)
        self.cal_b.clicked.connect(self.calibrate)
        self.lock_b.toggled.connect(self.toggle_lock)
        self._centring = None  # one-off LockOn that brings a clicked spot to the centre
        self._cal_stop = threading.Event()  # ends a running calibration
        self._cal_thread: threading.Thread | None = None
        self._cal_restored = False  # the calibration comes from the settings, not from this session
        self._lost_told: float | None = None  # when it was told that lock-on lost the object, until it sees it again
        self._lost_last = -LOST_AGAIN_S
        self._reaiming = False  # a clicked spot is on its way to the centre (stabiliser paused)
        self._spot = ("", 0.0)  # that spot, for the messages, and when it was clicked
        tip(self.pos_label, "Mount position (RA / Dec) as reported by the mount.")
        tip(self.track_label, "What lock-on follows, set by Follow on the Capture tab:\n"
                              "Planet: the planet's disk, found automatically.\n"
                              "Surface (Moon, Sun): the whole field, matched frame by frame. Click a spot in "
                              "the live view to bring it to the centre.")
        tip(self.cal_b, "Learn how mount moves show up on the sensor: each axis is nudged a little while the object "
                        "is watched.\nKept for later sessions; needed again after rotating the camera in the "
                        "focuser. Field rotation (alt-az) and meridian flips (equatorial) are compensated, if "
                        "the mount tells its pier side. With some mounts the first flip needs one more calibration: "
                        "it tells whether the mount's north and south change places.")
        tip(self.cal_info, "Calibration result: camera angle of the RA axis, speed of each axis in pixels per "
                           "second, and how far from 90° the two axes are.")
        tip(self.where, "Sensor centre: bring the object to the middle of the sensor and hold it there.\n"
                        "Where it is now: hold the object at its current position.")
        tip(self.kp, "How strongly each correction reacts: the fraction of the error corrected per step.\n"
                     "Lower it if the object swings back and forth; raise it if it lags behind.")
        tip(self.deadband, "Errors smaller than this are ignored, so the mount is not nudged by seeing jitter.")
        tip(self.lock_b, "Start or stop lock-on: the mount is nudged to keep the object (green +) on the target "
                         "(blue ○). Calibrate first.")
        tip(self.err, "Lock-on state, current error and RMS error in pixels.")
        tip(self.plot, "Lock-on error over time: x (red) and y (blue), in pixels. The thin lines are every "
                       "frame's own error (seeing jitter, and the correction pulses acting); the dots are the "
                       "averaged errors the lock-on corrects (about one a second).")

    def _mount(self):
        m = self.ctx.mount
        if m is None:
            self.win.log("Connect a mount first")
        return m

    def _move(self, d: str) -> None:
        m = self._mount()
        if m:
            try:
                m.move(d, self.rate.currentText())
            except Exception as e:  # noqa: BLE001
                self.win.log(f"move: {e}")

    def _stop(self, d) -> None:
        m = self.ctx.mount
        if m:
            try:
                m.stop(d)
            except Exception as e:  # noqa: BLE001
                self.win.log(f"stop: {e}")

    def free_for(self, what: str) -> bool:
        """Ask this before anything moves the mount by itself: a mosaic, a Go to and a calibration have it to
        themselves. False: `what` has to wait, and the user has been told."""
        mosaic, cal = self.ctx.mosaic, self._cal_thread
        busy = ("the Moon mosaic runs" if mosaic is not None and mosaic.active else
                "Go to moves the mount" if self.win.moon.going() else
                "the mount is being calibrated" if cal is not None and cal.is_alive() else
                f"a {self.ctx.flat_dark.spec.kind} is recorded" if self.ctx.flat_dark is not None else None)
        if busy is not None:
            self.win.log(f"{what}: not while {busy}")
        return busy is None

    def let_go(self) -> None:
        """End lock-on and the centring of a clicked spot (also the one a Go to ends with): something else moves the
        mount from now on."""
        self.win.moon.forget_goto()
        if self.ctx.lock:
            self.lock_b.setChecked(False)
        if self._centring is not None:
            self._centring.stop()
            self._centring = None
        if self._reaiming:
            self._resume_stabiliser()

    def stop_everything(self, wait: bool = False) -> None:
        """Stop the mount and everything in the program that moves it. `wait`: until all of it has ended."""
        if self.ctx.mount is None:
            return
        finish = self.halt_all()
        self.win.log("Mount stopped")
        if wait:
            finish()
        else:  # (a mosaic in the middle of a plate solve needs seconds: not in the window's thread)
            threading.Thread(target=finish, name="mount-stop", daemon=True).start()

    def halt_all(self):
        """Stop the connected mount now, and tell everything that moves it to stop. Returns a function that waits until all of
        it has ended: it can take seconds, so it is not for the window's thread."""
        m = self.ctx.mount
        lock, mosaic, movers = self.ctx.lock, self.ctx.mosaic, []
        # first nothing new may be sent, then the mount stops
        self._cal_stop.set()
        if self.win.moon.going():
            movers.append(self.win.moon.wait_for_goto)
        self.win.moon.stop_goto()
        for lk in (lock, self._centring):
            if lk is not None:
                lk.request_stop()
                movers.append(lk.stop)
        if mosaic is not None and mosaic.active:
            mosaic.request_stop()
            movers.append(mosaic.stop)
        errors = [m.halt()]

        def finish() -> None:
            for stop in movers:
                stop()
            if movers:
                errors.append(m.halt())  # (a move that one of them had just begun)
            if lock is not None:
                self.win.bridge.post(lambda: self.ctx.lock is lock and self.lock_b.setChecked(False))
            err = next((e for e in errors if e is not None), None)
            if err is not None:
                self.win.log_threadsafe(f"⚠ The mount did not confirm the stop: {err}. If it still moves, switch off "
                                        "its power.")

        return finish

    def _track(self, rate: str) -> bool:
        m = self.ctx.mount
        if m:
            try:
                m.set_tracking_rate(rate)
            except Exception as e:  # noqa: BLE001
                self.win.log(f"tracking: {e}")
                return False
        return True

    def rate_for_object(self) -> None:
        """Another object was picked: the Sun and the Moon move against the stars, so they have their own tracking rates
        (the Sun drifts by 2.5″ a minute at the sidereal rate, the Moon by its own width an hour). Once for each
        object: a rate chosen by hand afterwards stays."""
        key = self.win.capture.body_key()
        mosaic = self.ctx.mosaic
        if key == self._rate_for or mosaic is not None and mosaic.active:  # (a mosaic sets its own)
            return
        self._rate_for = key
        rate = OBJECT_RATE.get(key, "sidereal")
        if rate == self.track.currentText():
            return
        self.track.blockSignals(True)
        self.track.setCurrentText(rate)
        self.track.blockSignals(False)
        self._send_object_rate()

    def _send_object_rate(self) -> None:
        rate = self.track.currentText()
        if self.ctx.mount is not None and self._track(rate):
            self.win.log(f"The mount tracks at the {rate} rate now, for {self.win.capture.body.currentText()}"
                         if self.win.capture.body_key() else f"The mount tracks at the {rate} rate now")

    def _tracking_clicked(self, on: bool) -> None:
        m = self._mount()
        if m is None:
            self.track_on.setChecked(False)
            return
        try:
            m.set_tracking(on)
            self.win.log("Tracking on" if on else "Tracking off")
        except Exception as e:  # noqa: BLE001
            self.win.log(f"tracking: {e}")
            self.track_on.setChecked(not on)

    def mount_connected(self, m) -> None:
        """A mount was connected (m) or disconnected (None)."""
        self._poll = None
        self._no_answer, self._no_answer_told = [], False
        if m is None:
            self.track_on.setEnabled(False)
            self.track_on.setChecked(False)
            self.pos_label.setText("not connected")
            return
        if self.track.currentText() != "sidereal":  # (the usual one: the mount's own setting is left as it is)
            self._send_object_rate()
        try:
            t = m.get_tracking()
        except Exception:  # noqa: BLE001
            t = None
        self.track_on.setChecked(bool(t))
        self.track_on.setEnabled(t is not None)

    def _read_position(self, m) -> None:
        """In the background: a slow mount (network, ASCOM) must not hold up the window."""
        from ...hardware.lx200 import format_dec, format_ra

        at = None
        try:
            at = ra, dec = m.get_radec()
            text = f"{m.describe()}  RA {format_ra(ra)}  Dec {format_dec(dec)}"
            self._answered(m)
        except Exception as e:  # noqa: BLE001
            text = f"mount error: {e}"
            self._answered(m, e)
        try:
            tracking = m.get_tracking()
        except Exception:  # noqa: BLE001
            tracking = None
        sky = self.ctx.sky_angle
        if sky is not None and sky.mount is m:
            sky.refresh()
        self.win.read_mount_site(m)
        self._poll = (m, text, tracking, at)
        self._polling = False

    def _answered(self, m, e: Exception | None = None) -> None:
        """The mount told its position, or did not (e): say so once when it stays silent, and when it is back."""
        if m is not self.ctx.mount:
            return  # (disconnected meanwhile)
        if e is None:
            if self._no_answer_told:
                self.win.log_threadsafe("The mount answers again")
            self._no_answer, self._no_answer_told = [], False
            return
        now = time.monotonic()
        self._no_answer = [*self._no_answer[:9], now]
        if not self._no_answer_told and len(self._no_answer) >= 3 and now - self._no_answer[0] >= NO_ANSWER_S:
            self._no_answer_told = True
            why = "" if "does not answer" in str(e) else f" ({e})"
            self.win.log_threadsafe("⚠ The mount does not answer. Check its cable and its power, then disconnect and "
                                    f"connect it again{why}")

    def radec(self) -> tuple[float, float] | None:
        """Where the mount said it points when it was last asked (RA hours, Dec degrees), half a second or so ago."""
        poll = self._poll
        return poll[3] if poll is not None and poll[0] is self.ctx.mount else None

    def _watch_sun(self) -> str:
        """Near the Sun: a message once, and a note beside the position for as long as it is so."""
        from ...control.sun import NEAR_SUN_DEG

        d = self.win.sun_distance()
        if d is None or d >= NEAR_SUN_DEG:
            if d is None or d > NEAR_SUN_DEG + 2:
                self._sun_told = False
            return ""
        if not self._sun_told:
            self._sun_told = True
            self.win.log(f"⚠ The mount says it points only {d:.0f}° from the Sun. Sunlight in the telescope destroys "
                         "the camera, and blinds anybody who looks through it")
        return f"  ⚠ {d:.0f}° from the Sun"

    def _surface(self) -> bool:
        return self.win.capture.object_type() == "surface"

    def _mount_type_changed(self) -> None:
        s = self.ctx.settings
        kind = self.mount_type.currentData()
        if kind == s.mount_type:
            return
        s.mount_type = kind
        self.win.apply_mount_type()
        m = self.ctx.mount
        if m is not None and m.driven_as_type and m.get_alignment() != kind:
            self.win.log(f"{m.describe()} is still driven as before: disconnect the mount and connect it again")
        if self.ctx.calibration is not None:
            if self.ctx.lock:
                self.lock_b.setChecked(False)
            self.ctx.calibration = None
            self.cal_info.setText("not calibrated (the mount type changed)")
            self.win.log("Mount type changed: calibrate lock-on again")

    def _slew_changed(self) -> None:
        self.ctx.settings.slew_percent = int(self.slew.currentData())
        self.win.apply_slew_speed()

    def _longitude_changed(self, v: float) -> None:
        self.ctx.settings.longitude_deg = v
        self.ctx.settings.site_set = True
        self.win.apply_mount_type()

    def _latitude_changed(self, v: float) -> None:
        self.ctx.settings.latitude_deg = v
        self.ctx.settings.site_set = True
        self.win.apply_mount_type()

    def _update_field(self) -> None:
        from ...control.field import field_rotation_rate

        sky = self.win.ctx.sky_angle
        if sky is None:
            self.field_label.setText("")
            return
        a = sky.read()
        cal = self.ctx.calibration
        turned = cal.turned_by(a) if cal is not None else 0.0
        if a is None and sky.mount_type == "altaz":
            self.field_label.setText("The mount does not report its sidereal time: field rotation is not "
                                     "compensated.")
            return
        if sky.mount_type == "eq":
            side = {"E": "east", "W": "west"}.get(sky.pier_side or "")
            txt = f"Telescope on the {side} side of the pier." if side else "Pier side not reported."
            if cal is not None and cal.flip_unknown(sky):
                txt += " It has changed sides since the calibration: calibrate again."
            elif cal is not None and cal.other_side(sky):
                txt += f" The calibration was made {cal.meridian} of the meridian: calibrate again."
            elif abs(turned) > 90:
                txt += " Meridian flip since the calibration: " + (
                    "its RA axis is turned round (this mount's Dec needs no change)." if sky.dec_follows is False
                    else "its axes are turned 180°.")
        else:
            rate = field_rotation_rate(sky.hour_angle_h, sky.dec_deg, sky.latitude_used)
            txt = f"Hour angle {sky.hour_angle_h:+.1f} h: the field turns {rate:+.1f}°/h."
            if cal is not None and cal.sky_angle is not None:
                txt += f" Turned {turned:+.1f}° since the calibration (compensated)."
        self.field_label.setText(txt)

    def update_track_mode(self) -> None:
        """As Follow on the Capture tab says."""
        if self._surface():
            self.track_label.setText("Whole field (Object: Surface). Click a spot in the live view to "
                                     "centre it.")
            self.where.setCurrentIndex(1)  # the field is held where it is
            self.where.setEnabled(False)
        else:
            self.track_label.setText("Planet disk (Object: Planet)")
            self.where.setEnabled(True)
            self.where.setCurrentIndex(self.ctx.settings.lock_where)

    def _source(self):
        from ...control.guiding import DiskSource, SurfaceSource

        if not self._surface():
            return DiskSource()
        f = self.ctx.engine.latest() if self.ctx.engine else None
        if f is None:
            self.win.log("No image yet")
            return None
        if not f.roi_sure:  # (it would be held off by as much as the area read has just moved)
            self.win.log("The area read from the sensor has just moved: try again in a moment")
            return None
        src = SurfaceSource()
        src.set_reference(f)
        return src

    def calibration_fits(self) -> bool:
        """Before the calibration is used to move the mount: False (and a message) when it was made on the other side
        of the pier. A mount that says on which side it is needs no new one, once it is known what its pulses do after
        a flip: the calibration is turned."""
        cal, sky = self.ctx.calibration, self.ctx.sky_angle
        if cal is None or not cal.other_side(sky):
            return True
        if cal.flip_unknown(sky):
            self.win.log("⚠ Calibrate again (Mount tab): the telescope has changed sides of the pier since the "
                         "calibration. With some mounts north and south change places then, with others they do not. The new "
                         "calibration tells which kind yours is, for the next time")
            return False
        self.win.log(f"⚠ Calibrate again (Mount tab): the object is {sky.meridian} of the meridian now, and the "
                     f"calibration was made {cal.meridian} of it. This mount does not say on which side of the pier "
                     "the telescope is; if it has changed sides, lock-on would push the wrong way")
        return False

    _spot_name = "the clicked spot"  # what is being centred, for the messages

    def picked(self, x: float, y: float, what: str = "the clicked spot") -> None:
        """Click in the live view (Surface): bring that spot to the centre of the field. With lock-on
        running it is held there afterwards; otherwise the mount stops once it is centred."""
        from ...bodies.info import fmt_angle_size
        from ...control.guiding import LockOn, LockSettings, SurfaceSource

        if not self._surface():
            return
        m, eng, cal, cam = self.ctx.mount, self.ctx.engine, self.ctx.calibration, self.ctx.camera
        if m is None or eng is None or cam is None:
            self.win.log("Connect a mount to centre a clicked spot")
            return
        if cal is None:
            self.win.log("Calibrate (Mount tab) to centre a clicked spot")
            return
        self.tell_position()
        cal = self.ctx.calibration
        if self.ctx.lock is None and not self.calibration_fits():
            return
        if not self.free_for("Centring the spot"):
            return
        if eng.recording:
            self.win.log("Stop recording before centring a spot (the frames would jump)")
            return
        lk = self.ctx.lock or self._centring
        if lk is not None and lk.active and lk.state == "moving":
            self.win.log("The mount is still on its way: click again when it has arrived")
            return
        centre = (cam.roi.x + cam.roi.w / 2, cam.roi.y + cam.roi.h / 2)
        d_px = np.array([centre[0] - x, centre[1] - y])
        way, note = self._way_to(d_px)
        if way is not None and not self.win.may_move_near_sun("Centring the spot"):
            return
        place, sky = self.win.moon.place_of(x, y), self._px_to_sky()
        away = f"{fmt_angle_size(float(np.hypot(*(sky @ d_px))))} away" if sky is not None else ""
        where = ", ".join(t for t in (place, away) if t)
        note = (f": {where}" if where else "") + note
        # the stabiliser holds the current field; while the mount moves it on purpose it must let go,
        # and afterwards hold the new field (see on_tick)
        eng.stabilizer.pause(True)
        self._reaiming = True
        self._spot = (place, time.monotonic())
        self._spot_name = what
        lk = self.ctx.lock
        if lk is not None and isinstance(lk.src, SurfaceSource):
            lk.target = np.array(centre)
            lk.aim(x, y, way)
            self.win.log(f"Lock-on: centring {what}" + note)
            return
        if self._centring is not None:
            self._centring.stop()
        src = self._source()
        if src is None:
            return
        self._centring = LockOn(eng, m, cal, src, centre, LockSettings(kp=self.kp.value(), interval_s=0.5,
                                                                       deadband_px=max(3.0, self.deadband.value()),
                                                                       once=True), sky=self.ctx.sky_angle)
        self._centring.aim(x, y, way)
        self._centring.start()
        self.win.log(f"Centring {what}" + note)

    def _spot_title(self) -> str:
        name = self._spot_name.removeprefix("the ")
        return name[0].upper() + name[1:]

    def _arrived(self) -> str:
        """For the messages: the clicked spot, how long it took, and where the mount says it points now."""
        place, t0 = self._spot
        at = self.radec()
        return (f": {place + ', ' if place else ''}after {time.monotonic() - t0:.0f} s"
                + (f". The mount is at {fmt_radec(*at)}" if at is not None else ""))

    def _px_to_sky(self) -> np.ndarray | None:
        """2x2, px -> arcsec on the sky: the Moon tab's plate solve, or else the scale by the telescope on the Setup
        tab (then only lengths count, not directions)."""
        solved, scale = self._solved(), self.ctx.image_scale()
        return solved if solved is not None else np.eye(2) * scale if scale else None

    def _solved(self) -> np.ndarray | None:
        tr = self.win.moon.tracker
        return tr.frame.px_to_sky if tr is not None and tr.frame is not None else None

    def _way_to(self, d_px: np.ndarray) -> tuple[np.ndarray | None, str]:
        """How a GoTo moves the object (Calibration.px_per_arcsec), or None when pulses must do for the way d_px; and
        what to say about it."""
        from ...control.guiding import LockSettings

        cal, sa = self.ctx.calibration, self.ctx.sky_angle
        sky = self._px_to_sky()
        if sky is None or max(np.abs(cal.for_pulses(sa).pulses_for(d_px))) <= LockSettings().max_pulse_ms:
            return None, ""
        cal = cal.at(sa.read()) if sa is not None else cal
        if self.goto_may_flip():
            return None, (". Slowly, with small corrections: a GoTo this close to the meridian could turn the telescope "
                          "over to the other side of the pier")
        solved = self._solved()
        if cal.north_is_up(solved) is None and sa is not None and sa.dec_follows is not True:
            return None, (". Slowly, with small corrections: with this mount it is not known which way a GoTo would go in "
                          "north–south. Calibrate again (Mount tab); on the Moon, the labels (Moon tab) tell it too")
        return cal.px_per_arcsec(sky, self.declination(), solved is not None), ""

    def declination(self) -> float:
        """The mount's, for how much sky a move in RA is; the object's own when the mount's cannot be right (it is not
        aligned). The Moon is never beyond 29°, the planets hardly further."""
        at = self.radec()
        if at is not None and abs(at[1]) < 35:
            return at[1]
        return self.win.body_view().dec if self.win.capture.body_key() else 0.0

    def goto_may_flip(self, within_h: float = 0.1) -> bool:
        """Whether even a small GoTo could take the telescope to the other side of the pier, now or in the next within_h
        hours: an equatorial mount that has tracked the object to the meridian, or past it, does that at its next GoTo."""
        from ...hardware.mount import local_sidereal_time

        sa = self.ctx.sky_angle
        if sa is None or sa.mount_type != "eq" or self.ctx.sky is not None:  # (the simulated one stays where it is)
            return False
        at = self.radec()
        ra_h = self.win.body_view().ra / 15 if self.win.capture.body_key() else at[0] if at is not None else None
        if ra_h is None:
            return True
        ha = (local_sidereal_time(self.win.lunar_site().longitude) - ra_h + 12.0) % 24.0 - 12.0
        if ha < -within_h:
            return False
        if ha < 0.1 or sa.pier_side is None:
            return ha < 1.0  # (a mount that does not tell its side has changed it by then: few track on for longer)
        return sa.pier_side == "W"  # still looking from the west side, as at the eastern sky

    def calibrate(self) -> None:
        from ...control.guiding import calibrate

        if why := self.ctx.no_pictures():
            self.win.log(f"Calibrate: {why[0].lower() + why[1:]}")
            return
        m, eng = self._mount(), self.ctx.engine
        if m is None:
            return
        if not self.free_for("Calibrate"):
            return
        self.let_go()
        surface = self._surface()
        if surface:
            eng.stabilizer.pause(True)  # the stabiliser would hold the field the pulses are meant to move
        src = self._source()
        if src is None:
            eng.stabilizer.pause(False)
            return
        self.cal_b.setEnabled(False)
        self.cal_info.setText("calibrating…")
        self.win.log(f"Calibrating: the mount moves {'the field' if surface else 'the planet'} a little east and west, then north "
                     "and south. This takes about half a minute")
        before = self.ctx.calibration
        stop = self._cal_stop = threading.Event()

        def run():
            tap = eng.add_tap(32)
            try:
                cal = calibrate(m, tap, src, log_cb=self.win.log_threadsafe, sky=self.ctx.sky_angle, stop=stop)
                self.win.bridge.post(lambda: self._calibrated(before, cal))
            except Exception as e:  # noqa: BLE001
                self.win.log_threadsafe(f"Calibration failed: {e}")
                self.win.bridge.post(lambda: self.cal_info.setText("failed"))
            finally:
                eng.remove_tap(tap)
                if surface:
                    eng.stabilizer.pause(False)
                self.win.bridge.post(lambda: self.cal_b.setEnabled(True))

        self._cal_thread = threading.Thread(target=run, name="calibrate", daemon=True)
        self._cal_thread.start()

    def _calibrated(self, before, cal) -> None:
        self.ctx.calibration, self._cal_restored = cal, False
        self.tell_position()  # (now it is certain that the object is in the picture)
        cal = self.ctx.calibration
        self._show_cal(cal)
        self._learn_dec(before, cal)
        self._store_cal(cal)
        self.win.log("Calibrated. Now press Lock to hold " + ("the field" if self._surface() else "the planet") + " in place")

    def tell_position(self) -> None:
        """The picked object is in the picture, so the telescope points at it: a mount that does not know that it was
        turned by hand (Sky-Watcher) takes its position from this. Call it before the calibration is used."""
        from ...control.guiding import DiskSource

        ctx = self.ctx
        m, f = ctx.mount, ctx.engine.latest() if ctx.engine is not None else None
        if (m is None or f is None or ctx.lock is not None or not self.win.capture.body_key()
                or not (self._surface() or DiskSource().position(f) is not None)):
            return
        at, name = self.win.body_view(), self.win.capture.body.currentText()
        cal, sky = ctx.calibration, ctx.sky_angle
        # pulses that turn the axes go on moving the picture as measured, wherever the mount thinks it points
        axes = cal.for_pulses(sky) if cal is not None and sky is not None and sky.axis_pulses else None
        try:
            res = m.points_at(at.ra / 15.0, at.dec)
        except Exception as e:  # noqa: BLE001  (what comes next tells that the mount does not answer)
            self.win.log(f"mount: {e}")
            return
        if res is None:
            return
        off, turned = res
        self.win.log(f"The mount's own position was {off:.{0 if off >= 10 else 1}f}° away from {name}, as after turning "
                     f"the telescope by hand. It counts from {name} now. (Not {name} in the picture? Choose the right "
                     "object at the top left)")
        ctx.sky_angle.invalidate()
        now = ctx.sky_angle.read()
        if cal is not None and not self._cal_restored:  # (one from another night was made with north known)
            if axes is not None:
                ctx.calibration = replace(axes, sky_angle=now).in_sky_directions(sky)
            else:
                ctx.calibration = replace(cal, J=cal.J * (1, -1) if turned else cal.J, meridian=ctx.sky_angle.meridian)

    def mount_key(self) -> str:
        """This mount, for what is remembered about it: its kind, and what it calls itself."""
        return f"{self.ctx.settings.mount_choice}: {self.ctx.mount.describe()}"

    def _learn_dec(self, before, cal) -> None:
        """After a calibration on the other side of the pier: what this mount's north pulses do after a flip."""
        sky = self.ctx.sky_angle
        if before is None or sky is None or sky.mount.dec_follows_sky is not None:
            return
        follows = cal.dec_follows(before)
        if follows is None:
            return
        if sky.dec_follows != follows:
            self.win.log("The two calibrations, one from each side of the pier, tell that this mount's north and south "
                         + ("stay as they are" if follows else "change places")
                         + " after a meridian flip. From now on a flip needs no new calibration")
        sky.dec_follows = self.ctx.settings.guide_dec_follows[self.mount_key()] = follows

    def _show_cal(self, cal, note: str = "") -> None:
        import html

        ra, dec = cal.px_per_s
        text = (f"RA axis at {cal.angle_deg:.0f}°, {ra:.1f} / {dec:.1f} px/s, axes "
                f"{cal.orthogonality_error_deg:.1f}° from square")
        if note:
            text = (html.escape(text) + f"<br><span style='color:{theme.MUTED}; font-size:8pt'>"
                    + html.escape(note) + "</span>")
        self.cal_info.setText(text)

    def _bin(self) -> int:
        cam = self.ctx.camera
        return cam.roi.bin if cam is not None else 1

    def _store_cal(self, cal) -> None:
        """Save the axis calibration at once (in bin-1 pixels), for the next session."""
        s = self.ctx.settings
        s.guide_cal_j = (cal.J * self._bin()).tolist()
        s.guide_cal_camera, s.guide_cal_mount = s.camera_choice, s.mount_choice
        s.guide_cal_time = time.strftime("%Y-%m-%d %H:%M")
        s.guide_cal_sky_angle, s.guide_cal_mount_type = cal.sky_angle, s.mount_type
        s.guide_cal_meridian, s.guide_cal_north = cal.meridian or "", cal.north
        self.win.save_settings()

    def restore_calibration(self) -> None:
        """On mount connect: reuse the saved axis calibration if it was made with this camera and mount."""
        from ...control.guiding import Calibration

        s = self.ctx.settings
        if not s.guide_cal_j or s.guide_cal_camera != s.camera_choice or s.guide_cal_mount != s.mount_choice \
                or (s.guide_cal_mount_type or "eq") != s.mount_type:
            self.cal_info.setText("not calibrated")
            return
        angle = s.guide_cal_sky_angle if s.guide_cal_mount_type else None  # (older saves: no angle)
        cal = Calibration(np.array(s.guide_cal_j, dtype=float) / self._bin(), angle, s.guide_cal_meridian or None,
                          s.guide_cal_north)
        self.ctx.calibration, self._cal_restored = cal, True
        self._show_cal(cal, f"Saved {s.guide_cal_time}. Calibrate again if the camera was turned in the "
                            "focuser" + (", or if the telescope is on the other side of the pier now."
                                         if s.mount_type == "eq" and cal.sky_angle is None else "."))
        self.win.log(f"Lock-on calibration from {s.guide_cal_time} restored")

    def forget_calibration_display(self) -> None:
        self.cal_info.setText("not calibrated")

    def store_settings(self, s) -> None:
        s.mount_rate = self.rate.currentText()
        if self.where.isEnabled():  # (Surface forces "where it is now" without changing the choice)
            s.lock_where = self.where.currentIndex()
        s.lock_kp, s.lock_deadband_px = self.kp.value(), self.deadband.value()

    def _resume_stabiliser(self) -> None:
        self._reaiming = False
        eng = self.ctx.engine
        if eng is not None:
            eng.stabilizer.pause(False)  # hold the field as it is now

    def toggle_lock(self, on: bool) -> None:
        from ...control.guiding import LockOn, LockSettings

        if not on:
            if self._reaiming:
                self._resume_stabiliser()
            if self.ctx.lock:
                self.ctx.lock.stop()
            self.ctx.lock = None
            self.lock_b.setText("Lock")
            if self._centring is None:
                self.err.setText("off")
            self.update_track_mode()  # the Object switch may have changed while locked
            return
        if not self.free_for("Lock-on"):
            self.lock_b.setChecked(False)
            return
        if self._centring is not None:  # a lock replaces a running "centre the clicked spot"
            self._centring.stop()
            self._centring = None
        m, eng = self._mount(), self.ctx.engine
        if m is None or eng is None or self.ctx.calibration is None:
            self.win.log("Calibrate first")
            self.lock_b.setChecked(False)
            return
        self.tell_position()
        cal = self.ctx.calibration
        if not self.calibration_fits():
            self.lock_b.setChecked(False)
            return
        src = self._source()
        if src is None:
            self.lock_b.setChecked(False)
            return
        cam = self.ctx.camera
        if self.where.currentIndex() == 0:
            b = cam.roi.bin
            target = (cam.info.max_width / b / 2, cam.info.max_height / b / 2)
        else:
            f = eng.latest()
            p = src.position(f) if f else None
            if p is None:
                self.win.log("Object not found")
                self.lock_b.setChecked(False)
                return
            target = p
        self.ctx.lock = LockOn(eng, m, cal, src, target, LockSettings(kp=self.kp.value(),
                                                                       deadband_px=self.deadband.value()),
                               sky=self.ctx.sky_angle)
        self.ctx.lock.start()
        self.lock_b.setText("Unlock")

    def on_tick(self) -> None:
        m = self.ctx.mount
        if m is not None:
            poll = self._poll
            if poll is not None and poll[0] is m:
                self.pos_label.setText(poll[1] + self._watch_sun())
                if poll[2] is not None and not self.track_on.isDown():
                    self.track_on.setEnabled(True)
                    self.track_on.setChecked(poll[2])
            if not self._polling:
                self._polling = True
                threading.Thread(target=self._read_position, args=(m,), daemon=True, name="mount-position").start()
        self._update_field()
        c = self._centring
        if c is not None and not c.active:
            self.win.log(f"{self._spot_title()} centred" + self._arrived() if c.state == "centred" else
                         f"⚠ Centring stopped: {c.why}" if c.why else f"Centring stopped ({c.state})")
            self._centring = None
        lk = self.ctx.lock
        if lk is not None and not lk.active and lk.why:  # it ended by itself
            what = "let go" if lk.state == "let go" else "stopped"
            self.win.log(f"⚠ Lock-on {what}: {lk.why}")
            self.lock_b.setChecked(False)
            self.err.setText(f"{what} (see the messages)")
        if self._reaiming:
            lock = self.ctx.lock
            if self._centring is None and (lock is None or lock.state == "locked"):  # the spot has arrived
                if lock is not None:
                    self.win.log(f"Lock-on: {self._spot_name.removeprefix('the ')} centred" + self._arrived())
                self._resume_stabiliser()
        self._tell_lost()
        lk = self.ctx.lock or self._centring
        if lk is not None and lk.state == "lost":
            self.err.setText("lost: waiting until it is seen again")
        elif lk is not None:
            e = lk.error_px
            rms = lk.rms_px
            self.err.setText(f"{lk.state}" + (f"  ·  error {math.hypot(*e):.1f} px" if e is not None else "")
                             + (f"  ·  rms {rms:.1f} px" if rms == rms else ""))
        self._update_plot()

    def _tell_lost(self) -> None:
        """Lock-on does not see the object any more, or sees it again: that is told once, not for every cloud."""
        lk = self.ctx.lock
        what = "the planet" if self.win.capture.object_type() == "planet" else "the surface"
        now = time.monotonic()
        if lk is None or not lk.active:
            self._lost_told = None
        elif lk.lost and self._lost_told is None and now - self._lost_last >= LOST_AGAIN_S:
            self._lost_told = self._lost_last = now
            tell = self.win.log if now - self.win.planet_warned_at < 15.0 else self.win.warn  # (one sound for the same cloud)
            tell(f"Lock-on does not see {what} any more: clouds, or it has left the picture. The mount gets no "
                 "corrections until it is seen again")
        elif not lk.lost and self._lost_told is not None:
            self._lost_told = None
            self.win.log(f"Lock-on sees {what} again")

    def on_frame(self, f) -> None:
        if self.plot_due():
            self._update_plot()

    def _update_plot(self) -> None:
        lk = self.ctx.lock or self._centring
        if lk is None:
            return
        h = lk.history[-200:]
        fast = list(lk.fast)
        if not h and not fast:
            return
        t0 = h[0][0] if h else fast[0][0]
        fast = [a for a in fast if a[0] >= t0 - 2]
        self.ex.setData([a[0] - t0 for a in h], [a[1] for a in h])
        self.ey.setData([a[0] - t0 for a in h], [a[2] for a in h])
        self.ex_fast.setData([a[0] - t0 for a in fast], [a[1] for a in fast])
        self.ey_fast.setData([a[0] - t0 for a in fast], [a[2] for a in fast])
        # symmetric about 0, at least +-5 px; single wild frames (a slew) do not squash the rest
        vals = [abs(v) for a in h for v in a[1:]]
        if fast:
            vals.append(float(np.percentile(np.abs([v for a in fast for v in a[1:]]), 99)))
        top = max(5.0, max(vals) * 1.15)
        self.plot.setYRange(-top, top, padding=0)

    def overlay(self, ov, f=None) -> None:
        from ...control.guiding import SurfaceSource

        lk = self.ctx.lock or self._centring
        if lk is None:
            return
        ov.target = tuple(lk.target)
        if isinstance(lk.src, SurfaceSource):
            # located in the frame being shown (lock-on itself measures only about once a second)
            pos = lk.src.locate(f) if f is not None else None
            pos = pos or lk.position
            if pos is None:
                return
            col = QColor(255, 180, 0)
            ov.circles.append((*pos, 14, col))
            ov.add_legend("circle", col, "Lock-on: the spot being held (moves to the blue ○)"
                          if lk is self.ctx.lock else f"{self._spot_title()}, on its way to the centre (blue ○)")
