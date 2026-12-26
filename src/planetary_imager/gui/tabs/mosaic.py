"""The Moon mosaic tab: the plan, start and stop, and the map of what is done."""
from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime

import numpy as np
from PySide6.QtWidgets import QCheckBox, QGroupBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from ...config import resolve_out_dir
from ...control.mosaic import measured_slew_s
from ...hardware.mount import TRACK_RATES
from ..widgets import Panel, _pair_grid, _spin, fmt_selen, style, tip
from .sequence import fmt_duration_s

MOSAIC_TAKES_H = 0.5  # hours: the Moon may come to the meridian while it runs


class MosaicPanel(Panel):
    title = "Moon mosaic"
    tab_tip = "Automatic Moon mosaic: the mount visits a grid of tiles and records each one."

    def __init__(self, win) -> None:
        super().__init__(win)
        from ..moon_map import MoonMapView

        s = win.ctx.settings
        lay = QVBoxLayout(self)
        g = QGroupBox("Plan")
        self.diam = _spin(29.0, 34.5, s.moon_diam_arcmin, 0.1, 1, "′")
        self.diam_auto = QCheckBox("From the Moon's distance")
        self.diam_auto.setChecked(s.moon_diam_auto)
        self.overlap = _spin(10, 50, int(s.mosaic_overlap * 100), 5, suffix=" %")
        self.limb_margin = _spin(0, 100, int(round(s.mosaic_limb_margin * 100)), 5, suffix=" %")
        self.skip_night = QCheckBox("Skip the night side")
        self.skip_night.setChecked(s.mosaic_skip_night)
        self.frames = _spin(0, 100000, s.mosaic_frames, 100)
        self.seconds = _spin(0, 600, s.mosaic_seconds, 5, 1, " s")
        self.seconds.setSpecialValueText("off")
        self.expose_brightest = QCheckBox("Set the exposure on the brightest tile first")
        self.expose_brightest.setChecked(s.mosaic_expose_brightest)
        self.phase_label = QLabel("")
        self.phase_label.setWordWrap(True)
        self.plan = QLabel("")
        self.plan.setWordWrap(True)
        style(self.plan, "mosaicStats", "font-weight: bold;")
        _pair_grid(g, [[("Moon diameter", self.diam), (None, self.diam_auto)],
                       [("Minimum overlap", self.overlap), (None, self.skip_night)],
                       [("Past the limb", self.limb_margin), (None, QLabel(""))],
                       [("Frames per tile", self.frames), ("or seconds", self.seconds)],
                       [(None, self.expose_brightest, 2)],
                       [(None, self.phase_label, 2)],
                       [(None, self.plan, 2)]])
        lay.addWidget(g)
        howto = QLabel("Point at the Moon (any part of it), then Start. The mosaic uses the full sensor "
                       "(your ROI comes back afterwards). The mount is calibrated with small GoTo moves, the "
                       "field is plate solved against a map of the Moon to find where it starts, then each tile "
                       "is placed by matching lunar features with the tiles already taken. "
                       "Tracking is set to lunar.")
        howto.setWordWrap(True)
        lay.addWidget(howto)
        row = QHBoxLayout()
        self.start_b = QPushButton("Start mosaic")
        self.stop_b = QPushButton("Stop")
        row.addWidget(self.start_b)
        row.addWidget(self.stop_b)
        lay.addLayout(row)
        self.retake_b = QPushButton("")  # only there when tiles are missing after a run
        self.retake_b.hide()
        lay.addWidget(self.retake_b)
        self.map = MoonMapView()
        lay.addWidget(self.map, 1)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumHeight(120)
        lay.addWidget(self.logbox)
        self.start_b.clicked.connect(self.start)
        self.stop_b.clicked.connect(self.stop)
        self.retake_b.clicked.connect(self.retake)
        for w in (self.diam, self.overlap, self.limb_margin, self.frames, self.seconds):
            w.valueChanged.connect(self.update_plan)
        for w in (self.diam_auto, self.skip_night, self.expose_brightest):
            w.toggled.connect(self.update_plan)
        self.diam_auto.toggled.connect(lambda on: self.diam.setEnabled(not on))
        self.diam.setEnabled(not s.moon_diam_auto)
        self._dirty = False
        self._made_with: tuple = ()  # what the running (or last) mosaic needs to be the same for a retake
        self._restore: tuple | None = None  # (ROI, bit depth, crop, follow, output) to put back after the run
        self._save_map_pending = False
        self._error = False
        self._t_start = 0.0
        self._last_estimate = 0.0
        tip(self.diam, "Apparent diameter of the Moon, 29.3′ to 34.1′ depending on its distance. "
                       "Used to plan the grid of tiles.")
        tip(self.diam_auto, "Calculate the diameter from the Moon's distance right now.")
        tip(self.overlap, "Neighbouring tiles overlap at least this much. Each row is fitted to the Moon's "
                          "width there (only its sunlit part, with 'Skip the night side'), with the fewest tiles "
                          "that keep this overlap, so the actual overlap is often more (shown in the plan).\n"
                          "More overlap = more tiles, but more shared features for placing the tiles and easier "
                          "stitching. Below about 15 % placing the tiles gets unreliable.")
        tip(self.limb_margin, "How far the outer tiles reach past the Moon's limb, as a share of a tile's "
                              "shorter side. GoTo and plate-solving errors move the tiles a little: without this "
                              "margin a tile that just grazes the limb can cut it off. At least half of it is "
                              "always kept; the rest only where it does not cost another tile.\nMore = more "
                              "tiles; 0 = tiles end at the limb.")
        tip(self.skip_night, "Cover only the sunlit part of the Moon (from tonight's phase), plus the 'past the "
                             "limb' margin at the terminator.\nTurn off to capture the earthshine too.")
        tip(self.expose_brightest, "Exposure and gain are the same for every tile (one exposure stitches "
                                   "evenly), so the brightest tile decides them. With this on, the mosaic first "
                                   "goes to the tile predicted to be the brightest (NASA Moon maps lit by tonight's "
                                   "Sun; marked ☀ on the map), runs Auto exposure there with the Capture tab's "
                                   "target level and limits, and keeps that for all tiles.\n"
                                   "Off: the exposure set now is used for all tiles.")
        tip(self.frames, "Frames recorded per tile. 0 = use only the time limit.")
        tip(self.seconds, "Maximum seconds recorded per tile. 'off' = use only the frame limit.")
        tip(self.phase_label, "Tonight's Moon, and how the sensor is oriented on the sky (north/east arrows on "
                              "the map). The orientation comes from the Mount tab calibration if there is one; "
                              "the mosaic measures it itself at the start.")
        tip(self.plan, "What the mosaic will produce: tiles, frames, SER files, disk space and roughly how "
                       "long it takes at the current frame rate (estimated for the full sensor).")
        tip(self.start_b, "Switch to the full sensor, calibrate the mount with small GoTo moves, then visit "
                          "every tile, place it precisely by matching lunar features, and record one SER file "
                          "per tile.")
        tip(self.stop_b, "Stop the mosaic. The mount stops where it is and goes on tracking. Tiles recorded so far are "
                         "kept.")
        tip(self.retake_b, "Take only the tiles that are missing (red on the map): those behind clouds, much dimmer than "
                           "the tiles around them, and those that were not reached before a Stop. With the same "
                           "exposure and settings, into the same mosaic. Point at any part of the Moon first.\n"
                           "A dim recording of such a tile is kept too: use the newer file.")
        tip(self.map, "Tonight's Moon as the camera will see it, with the planned tiles in capture order.\n"
                      "Orange: planned. Green: placed by feature matching. Blue: placed via a neighbour. "
                      "Yellow: position not verified. Grey: skipped (dark). Red: missing (clouds). "
                      "Teal: where neighbouring tiles overlap. ☀: the tile predicted to be the brightest.\n"
                      "The captured mosaic is drawn in as the tiles come in.\n"
                      "Magenta: the camera's field of view, plate solved from the live video against a map of "
                      "the Moon (dashed: the last solved one, e.g. while the mount moves), and the path it "
                      "took since the start (circle).")
        tip(self.logbox, "Mosaic progress: each tile's position, match quality and file.")

    # ------------------------------------------------------------------ planning
    def _phase(self):
        """Tonight's Moon (or the simulated Moon's phase when the simulator is connected)."""
        from ...imaging.moon import moon_phase

        sky = self.ctx.sky
        return sky.moon_phase() if sky is not None and hasattr(sky, "moon_phase") else moon_phase()

    def _orientation_guess(self):
        from ...imaging.moon import SkyOrientation

        cal = self.ctx.calibration
        if cal is not None:
            sky = self.ctx.sky_angle
            cal = cal.at(sky.read()) if sky is not None else cal  # turned with the sky since (alt-az, flip)
            return SkyOrientation.from_object_motion(*cal.on_sky().T), "from the Mount tab calibration"
        return SkyOrientation(), "assumed north up (calibrate on the Mount tab, or the mosaic measures it)"

    def _full_roi(self):
        cam = self.ctx.camera
        return cam.full_roi(cam.roi.bin) if cam is not None else None

    def _fps_full(self) -> float:
        """Frame rate to expect on the full sensor: the current rate scaled by the pixel count (read-out and
        USB bound), never faster than the exposure allows."""
        cam, eng = self.ctx.camera, self.ctx.engine
        exp_s = max(1e-5, self.win.capture.exp.value() / 1000)
        fps = eng.fps if eng is not None and eng.running else 0.0
        full, roi = self._full_roi(), cam.roi
        if fps and (roi.w, roi.h) != (full.w, full.h):
            fps *= (roi.w * roi.h) / (full.w * full.h)
        return min(fps, 1 / exp_s) if fps else 1 / exp_s

    def _settings(self, phase, orient):
        from ...control.mosaic import MosaicSettings

        cp = self.win.capture
        after = self.win.mount_panel.track.currentText()  # (the rate the Mount tab shows)
        known = self.ctx.settings.mosaic_slew_s.get(self.ctx.settings.mount_choice)  # (from the last mosaic with it)
        return MosaicSettings(**({"slew_s": known} if known else {}),
                              tracking_rate_after=after if after in TRACK_RATES else "sidereal",
                              moon_diam_arcsec=self.diam.value() * 60, min_overlap=self.overlap.value() / 100,
                              limb_margin=self.limb_margin.value() / 100,
                              frames_per_tile=self.frames.value() or None,
                              seconds_per_tile=self.seconds.value() or None,
                              out_dir=str(resolve_out_dir(cp.out_dir.text())), debayer=cp.debayer_on(),
                              phase=phase, skip_night=self.skip_night.isChecked(), orientation=orient,
                              expose_on_brightest=self.expose_brightest.isChecked(),
                              auto_exposure=cp._ae_settings(), record_template=replace(
                                  cp.record_spec(None, None), lookback_s=0.0, measured=None))

    def _render_moon(self):
        """The Moon's predicted brightness now (lunar.render.render), or None without the Moon maps."""
        from ...lunar import maps
        from ...lunar.render import render

        if not maps.available():
            return None
        view = self.win.lunar_view()
        return lambda px_to_sky, centre, shape: render(view, maps.get(), px_to_sky, centre, shape)

    def _brightest(self, plan, scale: float, orient) -> tuple[int, float] | None:
        """Before the run: (index, peak relative to the median tile) of the tile predicted to be the brightest."""
        from ...control.mosaic import predict_tile_peaks

        rm = self._render_moon()
        if rm is None or not plan.tiles:
            return None
        sky_to_map = np.column_stack([orient.east, orient.north]) / scale
        try:
            peaks = predict_tile_peaks(plan, rm, np.linalg.inv(sky_to_map))
        except Exception:  # noqa: BLE001
            return None
        if not peaks.any():
            return None
        i = int(np.argmax(peaks))
        return i, float(peaks[i] / np.median(peaks[peaks > 0]))

    _plan_due = True  # the plan is of something else than what is set now

    def plan_changed(self) -> None:
        """The telescope, the camera or the time changed. A plan is up to half a second of work in the window's thread, so
        it is made when the tab is seen."""
        self._plan_due = True
        if self.isVisible():
            self.update_plan()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if self._plan_due:
            self.update_plan()

    def update_plan(self) -> None:
        from ...control.mosaic import estimate, plan_mosaic
        from ..moon_map import fmt_bytes, fmt_duration

        phase = self._phase()
        if self.diam_auto.isChecked():
            self.diam.blockSignals(True)
            self.diam.setValue(round(phase.diameter_arcsec / 60, 1))
            self.diam.blockSignals(False)
        run = self.ctx.mosaic
        if run is not None and run.active:
            return  # the running mosaic owns the map and the stats
        self._plan_due = False
        orient, source = self._orientation_guess()
        sky = self.ctx.sky
        now = sky.now().astimezone() if sky is not None else datetime.now().astimezone()
        when = now.strftime("%H:%M" if now.date() == datetime.now().date() else "%Y-%m-%d %H:%M")
        self.phase_label.setText(f"Moon at {when}: {phase.describe()}. Orientation {source}.")
        cam = self.ctx.camera
        if cam is None:
            self.plan.setText("Connect a camera to see the plan.")
            self.map.set_plan(None, phase, orient)
            return
        full = self._full_roi()
        scale = cam.pixel_scale(self.ctx.settings.effective_focal_mm)
        s = self._settings(phase, orient)
        p = plan_mosaic(s.moon_diam_arcsec, scale, full.w, full.h, s.min_overlap,
                        phase=phase if s.skip_night else None, orientation=orient, limb_margin=s.limb_margin)
        fps = self._fps_full()
        bpf = full.w * full.h * (2 if self.win.capture.bits.currentIndex() == 1 else 1) * (3 if s.debayer else 1)
        e = estimate(p, s, fps, bpf)
        self._last_estimate = time.monotonic()
        self.map.brightest = None
        if not p.tiles:
            self.plan.setText("Nothing to capture: the Moon is (almost) new. Turn off 'Skip the night side' "
                              "for earthshine.")
        else:
            lo, hi = (round(v * 100) for v in p.overlap_range)
            ov = f" · overlap {lo}\u00a0%" if lo == hi else f" · overlap {lo}–{hi}\u00a0%"
            night = " (sunlit part)" if s.skip_night and s.phase is not None else ""
            br = self._brightest(p, scale, orient)
            if br is None:
                bright = ("\nBrightest tile: needs the Moon maps (Moon tab)" if self.expose_brightest.isChecked()
                          else "")
            else:
                bright = f"\nBrightest tile: {br[0] + 1} (predicted {br[1]:.2f}× the median tile)"
            self.plan.setText(
                f"{e.tiles} tiles{night} of {full.w}×{full.h} px = {full.w * scale / 60:.1f}′×{full.h * scale / 60:.1f}′"
                f" in {p.rows} rows{ov if e.tiles > 1 else ''}\n"
                f"{e.frames:,} frames in {e.files} SER files · {fmt_bytes(e.bytes)} · "
                f"≈ {fmt_duration(e.seconds)} at ~{e.fps:.0f} fps" + bright)
            self.map.brightest = br[0] if br is not None else None
        self._error = False
        style(self.plan, "mosaicStats", "font-weight: bold;")
        self.map.set_plan(p, phase, orient)
        self.map.set_mosaic(None)
        self.map.set_live(None, None)

    def on_connected(self) -> None:
        self.plan_changed()

    def _log(self, msg: str) -> None:
        def show() -> None:
            self.logbox.appendPlainText(msg)
            if msg.startswith(("mosaic error", "mosaic finished, but")):
                self.win.log(msg)
                self._error = msg.startswith("mosaic error")
        self.win.bridge.post(show)

    # ------------------------------------------------------------------ run
    def _may_start(self) -> bool:
        """Whether a mosaic (or a retake) can start now; the Messages list says why not."""
        ctx = self.ctx
        if why := ctx.no_pictures() or ("Connect a mount first" if ctx.mount is None else ""):
            self.win.log(f"Moon mosaic: {why[0].lower() + why[1:]}")
            return False
        if ctx.mosaic and ctx.mosaic.active:
            return False
        if ctx.engine.recording or (ctx.sequencer is not None and ctx.sequencer.active):
            self.win.log("Moon mosaic: stop the recording first")
            return False
        if ctx.flat_dark is not None:
            self.win.log(f"Moon mosaic: not while a {ctx.flat_dark.spec.kind} is recorded")
            return False
        if self.win.capture.measuring():
            self.win.log("Moon mosaic: wait until the best exposure is measured (Capture tab)")
            return False
        return (self.win.mount_panel.free_for("Moon mosaic") and self.win.may_move_near_sun("The Moon mosaic")
                and self.win.may_move_at_meridian("The Moon mosaic", "Or start it when the Moon is well past the "
                                                  "meridian, and the telescope on the other side.", MOSAIC_TAKES_H))

    def _take_over(self) -> bool:
        """The mount and the camera are the mosaic's now: lock-on lets go, and the camera gives its full sensor."""
        eng, cam = self.ctx.engine, self.ctx.camera
        self.win.mount_panel.let_go()
        if self.win.capture.body_key() == "moon":
            self.win.mount_panel.tell_position()
        # the full sensor, without software stabilising or ROI following (they would move the tiles)
        st = eng.stabilizer.s
        bd = 16 if self.win.capture.bits.currentIndex() == 1 else 8
        self._restore = (cam.roi, bd, st.crop_enabled, st.roi_keeper, st.output)
        st.crop_enabled, st.roi_keeper, st.output = False, False, None
        full = self._full_roi()
        if (cam.roi.x, cam.roi.y, cam.roi.w, cam.roi.h) != (full.x, full.y, full.w, full.h):
            try:
                eng.set_roi(full, bd)
                self.win.log(f"Moon mosaic: full sensor {full.w}x{full.h} bin{full.bin}")
            except Exception as e:  # noqa: BLE001
                self.win.log(f"Moon mosaic: could not switch to the full sensor: {e}")
                self._restore_camera()
                return False
        return True

    def _setup_now(self) -> tuple:
        """The equipment and settings that all tiles of a mosaic must share."""
        ctx = self.ctx
        full = self._full_roi()
        return (ctx.engine, ctx.mount, full.w, full.h, full.bin, self.win.capture.bits.currentIndex(),
                round(ctx.camera.pixel_scale(ctx.settings.effective_focal_mm), 4))

    _fps_run = 30.0  # the frame rate when the last mosaic began

    def _begin(self) -> None:
        self._error = False
        self._fps_run = self._fps_full()
        self._t_start = time.monotonic()
        self._dirty = True

    def start(self) -> None:
        from ...control.mosaic import MosaicRunner

        if not self._may_start():
            return
        ctx = self.ctx
        eng, cam = ctx.engine, ctx.camera
        phase = self._phase()
        orient, _ = self._orientation_guess()
        if not self._take_over():
            return
        ms = self._settings(phase, orient)
        from ...lunar import maps

        solve = self._solve if maps.get() is not None else None
        if solve is None:
            self.win.log("Moon mosaic: the Moon maps are not downloaded yet, so it cannot plate solve where it "
                         "starts: it assumes the field is centred on the Moon")
        run = MosaicRunner(eng, ctx.mount, cam.pixel_scale(ctx.settings.effective_focal_mm), ms, self._log,
                           sky=ctx.sky_angle, solve=solve, render_moon=self._render_moon())
        if not run.plan.tiles:
            self.win.log("Moon mosaic: nothing to capture (new Moon)")
            self._restore_camera()
            return
        run.on_update = lambda: setattr(self, "_dirty", True)
        run.on_exposure = lambda e, g: self.win.bridge.post(lambda: self.win.capture.show_exposure(e, g))
        ctx.mosaic = run
        self._made_with = self._setup_now()
        self.logbox.clear()
        self.win.log(f"Moon mosaic started: {len(run.plan.tiles)} tiles")
        run.start()
        self._begin()
        self._show_buttons(run)

    def retake(self) -> None:
        """Take the tiles that are missing in the last mosaic."""
        run = self.ctx.mosaic
        if run is None or not run.can_retake or not self._may_start():
            return
        if self._setup_now() != self._made_with:
            self.win.log("Moon mosaic: the missing tiles need the same camera, binning, bit depth and image scale as the "
                         "other tiles. Set them back, or start a new mosaic")
            return
        if not self._take_over():
            return
        now = self._settings(run.s.phase, run.orientation)  # (what may have changed without harm)
        run.s = replace(run.s, record_template=now.record_template, tracking_rate_after=now.tracking_rate_after)
        n = len(run.missing())
        self.win.log(f"Moon mosaic: taking {n} missing tile{'s' if n > 1 else ''}")
        run.retake()
        self._begin()
        self._show_buttons(run)

    def _solve(self, img, px_to_sky, quiet: bool = False):
        """Lunar plate solve (runs in the mosaic thread, or quietly in the live solver's)."""
        from ...lunar import maps
        from ...lunar.solver import solve
        from ...lunar.tracker import conformal

        m = maps.get()
        if m is None:
            if not quiet:
                self._log("Moon maps not downloaded yet: cannot plate solve")
            return None
        # (the measured orientation is a little skewed: the solver would keep that in its result)
        sol = solve(img, self.win.lunar_view(), m, conformal(px_to_sky))
        if not quiet:
            self._log(f"plate solve: {sol.message} (score {sol.score:.2f} vs {sol.runner_up:.2f}, "
                      f"{sol.seconds:.1f} s)" + (f", field centre at {fmt_selen(sol.centre_selen)}"
                                                  if sol.ok and sol.centre_selen else ""))
        return sol.frame if sol.ok else None

    def stop(self) -> None:
        """Stop, and the mount stays where it is, as with ■ on the Mount tab: also in the middle of a GoTo."""
        if self.ctx.mosaic is not None and self.ctx.mosaic.active:
            self.win.mount_panel.stop_everything()

    def roi_before(self):
        """The image area set by the user: while a mosaic runs, the one it will put back."""
        return self._restore[0] if self._restore is not None else self.ctx.camera.roi

    def _restore_camera(self) -> None:
        """Put the ROI and the stabiliser back as they were before the mosaic."""
        if self._restore is None:
            return
        roi, bd, crop, follow, output = self._restore
        self._restore = None
        eng = self.ctx.engine
        if eng is None:
            return
        st = eng.stabilizer.s
        st.crop_enabled, st.roi_keeper, st.output = crop, follow, output
        try:
            if (eng.camera.roi.x, eng.camera.roi.y, eng.camera.roi.w, eng.camera.roi.h) != (roi.x, roi.y, roi.w, roi.h):
                eng.set_roi(roi, bd)
                self.win.log(f"ROI back to {roi.w}x{roi.h} bin{roi.bin}")
        except Exception as e:  # noqa: BLE001
            self.win.log(f"Could not restore the ROI: {e}")

    def bar_state(self):
        """For the bar under the live view: how far the running mosaic is."""
        from ..moon_map import fmt_duration
        from ..record_bar import BarState

        run = self.ctx.mosaic
        done, n = run.n_done, len(run.todo)
        if not n:
            return BarState("recording", "● Moon mosaic: getting ready", "", 0.0)
        left = (f"≈ {fmt_duration((time.monotonic() - self._t_start) / done * (n - done))} left" if done else "")
        return BarState("recording", f"● Moon mosaic  {done / n * 100:.0f} %   {done} of {n} tiles done", left, done / n)

    def on_tick(self) -> None:
        from ..moon_map import fmt_duration, mosaic_rect

        run = self.ctx.mosaic
        self._show_buttons(run)
        if run is None or run.state == "idle":
            # the frame rate (and the Moon) change slowly; a new plan is 0.25 s of work, so only while it shows
            if self.isVisible() and time.monotonic() - self._last_estimate > 5:
                self.update_plan()
            return
        if not run.active and self._restore is not None:
            if run.state != "stopped":
                self.win.end_sound()
            self._tell_end(run)
            self._restore_camera()
            self._dirty = True
            self._save_map_pending = True  # once the map shows the final state (below)
        if not self._dirty:
            return
        self._dirty = False
        tiles = run.plan.tiles
        cur = tiles.index(run.current_tile) if run.active and run.current_tile in tiles else None
        self.map.brightest = run.brightest
        self.map.set_plan(run.plan, run.s.phase, run.orientation, cur)
        with run._live_lock:
            fov, fov_t, ok, where = run.fov, run.fov_t, run.live_ok, run.fov_selen
            track = np.array([(x, y) for _, x, y in run.track]) if run.track else None
        live = run.live is not None and run.live.running
        fresh = live and ok and time.time() - fov_t < 5
        self.map.set_live(fov, track, fresh)
        c = run.canvas_all
        if (c.wt > 0).any():
            self.map.set_mosaic(c.to_uint8(), c.wt > 0.2, mosaic_rect(c))
        done, holes = run.n_done, len(run.missing())
        txt = f"{run.state}: {done}/{len(run.todo)} tiles"
        if not run.active and run.state == "done" and holes:
            txt += f" · {holes} missing (clouds?)"
        if run.active and done:
            per = (time.monotonic() - self._t_start) / done
            txt += f" · ≈ {fmt_duration(per * (len(run.todo) - done))} left"
        elif not run.active:
            txt += f" · took {fmt_duration(time.monotonic() - self._t_start)}"
        if live and fov is not None:
            txt += f"\nlive plate solve: {fmt_selen(where) if where else 'off the disk'}"
            if not fresh:  # slewing (blurred) or a failed solve: the field shown is the last solved one
                txt += f" ({time.time() - fov_t:.0f} s ago)"
        elif live:
            txt += "\nlive plate solve: not solved yet"
        self.plan.setText(txt)
        red = run.state == "error" or self._error
        style(self.plan, "mosaicStats", "font-weight: bold;" + (" color: #ff5a4a;" if red else ""))
        if self._save_map_pending and not run.active:
            self._save_map_pending = False
            self._save_map(run)

    def _tell_end(self, run) -> None:
        """In the window's messages: this tab may not be the one in view. (Missing tiles and errors are told by _log.)"""
        slew = measured_slew_s(run.s, self._fps_run, run.tiles_s)
        if slew is not None and self.ctx.mount is not None:
            self.ctx.settings.mosaic_slew_s[self.ctx.settings.mount_choice] = slew
        took, n = fmt_duration_s(time.monotonic() - self._t_start), len(run.todo)
        where = run.files_prefix.parent if run.files_prefix is not None else None
        saved = f". It is in {where}" if where is not None and run.n_done else ""
        if run.state == "done" and not run.missing():
            self.win.log(f"Moon mosaic complete: {n} tiles in {took}{saved}")
        elif run.state == "stopped":
            self.win.log(f"Moon mosaic stopped after {run.n_done} of {n} tiles{saved}" if run.n_done else
                         "Moon mosaic stopped before the first tile")

    def _show_buttons(self, run) -> None:
        active = run is not None and run.active
        self.start_b.setEnabled(not active)
        self.stop_b.setEnabled(active)
        there = (run is not None and run.state != "idle" and run.can_retake
                 and self._made_with[:2] == (self.ctx.engine, self.ctx.mount))
        if there:
            n = len(run.missing())
            self.retake_b.setText(f"Take the {n} missing tiles" if n > 1 else "Take the missing tile")
        self.retake_b.setVisible(there)

    def _save_map(self, run) -> None:
        """The planner map as it looks at the end of the run (tiles, their status, the captured preview, the
        plate-solved path) as <prefix>-map.png next to the run's other files."""
        if run.files_prefix is None or self.map.plan is None:
            return
        path = run.files_prefix.with_name(run.files_prefix.name + "-map.png")
        hw, hh = self.map.extent()
        h = 900
        w = int(round(h * hw / hh))  # the shape of the map's content (the on-screen shape has empty sides)
        if self.map.to_image(w, h).save(str(path)):
            self._log(f"map saved: {path}")
        else:
            self._log(f"could not save the map: {path}")
