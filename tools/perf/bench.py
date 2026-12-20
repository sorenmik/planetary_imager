"""CPU benchmark of the expensive per-frame / background features, on simulator frames.

Mirrors the app's call paths:
  stabilizer : Stabilizer.process (acquisition thread, every frame)
  focus      : luma(f.data, 700) + sharpness(lum, metric)   (GUI thread, <=15 Hz)
  adc        : AdcAssistant.update(f.data, f.bayer)          (GUI thread, <=15 Hz)
  labels     : MoonTracker.frame_for(f) + features.labels()  (GUI thread, every preview frame)
  follow     : MoonTracker._follow (tracker thread, 8 Hz)
  solve      : small_luma(f.data, 800) + solver.solve        (tracker thread, every 10 s)
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from datetime import datetime, timezone

import cv2
import numpy as np

from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings
from planetary_imager.hardware.camera import Frame, Roi
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.imaging.adc import AdcAssistant
from planetary_imager.imaging.debayer import luma
from planetary_imager.imaging.metrics import sharpness
from planetary_imager.imaging.tracking import phase_shift, small_luma
from planetary_imager.lunar import features as F
from planetary_imager.lunar import maps
from planetary_imager.lunar.solver import solve

N_FRAMES = 6


def small(data, width):
    """small_luma() with its scale along x and y (older checkouts return one number for both)."""
    img, k = small_luma(data, width)
    return img, ((float(k), float(k)) if np.isscalar(k) else (float(k[0]), float(k[1])))


def timeit(fn, frames, reps=3):
    ts = []
    for _ in range(reps):
        for f in frames:
            t = time.perf_counter()
            fn(f)
            ts.append((time.perf_counter() - t) * 1000)
    ts = np.array(ts)
    return float(np.median(ts)), float(np.percentile(ts, 95))


def make_cam(scene, focal, roi_wh, bit_depth=8, offset=(0.0, 0.0)):
    sky = SimSky(scene, seed=4)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.optics.focal_mm = focal
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.focus_pos = sky.optics.best_focus
    sky.manual_offset = np.array(offset)
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500 if scene == "moon" else 6000)
    cam.set_control("gain", 70 if scene == "moon" else 250)
    roi = cam.full_roi() if roi_wh == "full" else cam.centered_roi(*roi_wh)
    cam.set_roi(roi, bit_depth)
    cam.start()
    return sky, cam


def grab(cam, n=N_FRAMES):
    return [cam.read_frame(10000) for _ in range(n)]


def row(*cols):
    print(" | ".join(str(c) for c in cols), flush=True)


ROIS = [(320, 240), (640, 480), (1280, 960), (1920, 1080), "full"]


def roi_name(r):
    return "3096x2080" if r == "full" else f"{r[0]}x{r[1]}"


def bench_planet(focals):
    print("\n## Planet (Jupiter): stabilizer (planet mode, crop on), focus, ADC  [ms median / p95]")
    row("focal", "ROI", "disk px", "stab", "focus lap", "focus brenner", "focus fft", "adc")
    for focal in focals:
        for r in ROIS:
            sky, cam = make_cam("jupiter", focal, r)
            frames = grab(cam)
            disk = 45.0 / sky.pixel_scale(cam.info)
            st = Stabilizer(StabilizerSettings(crop_enabled=True, margin=64, mode="planet", roi_keeper=False))
            stab = timeit(lambda f: st.process(f, None), frames)
            foc = {m: timeit(lambda f, m=m: sharpness(luma(f.data, 700)[0], m), frames) for m in ("laplacian", "brenner", "fft")}
            adc = AdcAssistant()
            ad = timeit(lambda f: adc.update(f.data, f.bayer), frames)
            fmt = lambda t: f"{t[0]:.1f} / {t[1]:.1f}"
            row(focal, roi_name(r), f"{disk:.0f}", fmt(stab), fmt(foc["laplacian"]), fmt(foc["brenner"]), fmt(foc["fft"]), fmt(ad))
            cam.close()


def bench_moon(focals, do_blind):
    mp = maps.get()
    if mp is None:
        print("no Moon maps: skipping Moon")
        return
    print("\n## Moon: stabilizer (surface), focus, labels per frame, follow, plate solve  [ms]")
    row("focal", "ROI", "km/px", "field arcmin", "stab", "focus lap", "focus fft", "follow",
        "labels(frame_for+labels) / n", "solve known (s)", "solve blind (s)", "solve ok/score")
    for focal in focals:
        for r in ROIS:
            off = np.array([350.0, -250.0]) * min(1.0, 2500.0 / focal)
            sky, cam = make_cam("moon", focal, r, offset=tuple(off))
            frames = grab(cam)
            view = sky.moon_view()
            scale = cam.pixel_scale(focal)
            km = scale * view.km_per_arcsec
            fld = max(cam.roi.w, cam.roi.h) * scale / 60
            st = Stabilizer(StabilizerSettings(crop_enabled=True, margin=64, mode="surface", roi_keeper=False))
            stab = timeit(lambda f: st.process(f, None), frames)
            foc_l = timeit(lambda f: sharpness(luma(f.data, 700)[0], "laplacian"), frames)
            foc_f = timeit(lambda f: sharpness(luma(f.data, 700)[0], "fft"), frames)
            # plate solve, as MoonTracker._solve does
            f0 = frames[0]
            m = sky.sensor_to_sky_matrix(cam.info)  # sensor px (bin 1) -> sky
            img, k = small(f0.data, 800)  # k: small px per frame px, along x and y
            m_small = m @ np.diag([1 / k[0], 1 / k[1]])  # as MoonTracker._solve
            t = time.perf_counter()
            sol = solve(img, view, mp, m_small, known_orientation=True)
            t_known = time.perf_counter() - t
            t_blind = float("nan")
            if do_blind:
                t = time.perf_counter()
                solve(img, view, mp, np.array([[-scale, 0.0], [0.0, -scale]]) @ np.diag([1 / k[0], 1 / k[1]]),
                      known_orientation=False)
                t_blind = time.perf_counter() - t
            # follow + labels per frame (needs a solved frame; else use the truth-free solved one if ok)
            ref, sc = small(f0.data, 320)
            follow = timeit(lambda f: phase_shift(ref, small(f.data, 320)[0]), frames)
            lab = ("-", 0)
            if sol.ok:
                fr = sol.frame
                cx, cy = (fr.centre[0] + 0.5) / k[0] - 0.5, (fr.centre[1] + 0.5) / k[1] - 0.5
                solved = type(fr)(fr.view, fr.px_to_sky @ np.diag(k), (cx + f0.roi.x, cy + f0.roi.y))
                s_screen = 1200 / cam.roi.w  # preview ~1200 px wide
                n_max, min_screen = 25, 22  # density 6 (default-ish)
                kinds = F.kinds_of(F.DEFAULT_GROUPS)
                nlab = [0]

                def label_frame(f):
                    sm, scl = small(f.data, 320)
                    dx, dy, rr = phase_shift(ref, sm)
                    fr2 = solved.shifted(dx / scl[0], dy / scl[1])
                    loc = fr2.offset(f.roi.x, f.roi.y)
                    labs = F.labels(loc, f.roi.w, f.roi.h, min_px=min_screen / s_screen, kinds=kinds)[:n_max]
                    nlab[0] = len(labs)
                t_lab = timeit(label_frame, frames)
                t_only = timeit(lambda f: F.labels(solved.offset(f.roi.x, f.roi.y), f.roi.w, f.roi.h,
                                                   min_px=min_screen / s_screen, kinds=kinds), frames)
                lab = (f"{t_lab[0]:.1f} (labels() alone {t_only[0]:.1f})", nlab[0])
            fmt = lambda t: f"{t[0]:.1f} / {t[1]:.1f}"
            row(focal, roi_name(r), f"{km:.2f}", f"{fld:.0f}", fmt(stab), fmt(foc_l), fmt(foc_f), fmt(follow),
                f"{lab[0]} / {lab[1]}", f"{t_known:.2f}", f"{t_blind:.1f}", f"{sol.ok} {sol.score:.2f}")
            cam.close()


def profile_solve(focal, r):
    import cProfile
    import pstats
    mp = maps.get()
    off = np.array([350.0, -250.0]) * min(1.0, 2500.0 / focal)
    sky, cam = make_cam("moon", focal, r, offset=tuple(off))
    f0 = grab(cam, 1)[0]
    img, k = small(f0.data, 800)
    m = sky.sensor_to_sky_matrix(cam.info) @ np.diag([1 / k[0], 1 / k[1]])
    pr = cProfile.Profile()
    pr.enable()
    sol = solve(img, sky.moon_view(), mp, m, known_orientation=True)
    pr.disable()
    print(f"\n## Profile: solve known orientation, focal {focal}, ROI {roi_name(r)}: {sol.seconds:.2f} s ok={sol.ok}")
    pstats.Stats(pr).sort_stats("tottime").print_stats(12)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, default=-1)
    ap.add_argument("--part", default="all")
    ap.add_argument("--blind", action="store_true")
    a = ap.parse_args()
    if a.threads >= 0:
        cv2.setNumThreads(a.threads)
    print(f"cv2 {cv2.__version__} threads={cv2.getNumThreads()} numpy {np.__version__} python {sys.version.split()[0]}")
    if a.part in ("all", "planet"):
        bench_planet([2500, 5000, 8000])
    if a.part in ("all", "moon"):
        bench_moon([600, 1200, 2500, 5000], a.blind)
    if a.part in ("all", "profile"):
        profile_solve(2500, "full")
        profile_solve(600, "full")
