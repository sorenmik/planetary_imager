"""Render a fixed set of simulator frames (with ground truth) once, so every code version is checked on the
very same pixels. Output: tools/perf/data/*.pkl (~600 MB, not in git)"""
from __future__ import annotations

import pickle
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky

OUT = Path(__file__).with_name("data")
WHEN = datetime(2026, 12, 21, 20, tzinfo=timezone.utc)


def rig(scene, focal, roi, bits=8, seeing=1.0, offset=(0.0, 0.0), seed=4):
    sky = SimSky(scene, seed=seed)
    sky.set_time(WHEN)
    o = sky.optics
    o.focal_mm = focal
    o.drift_ra = o.drift_dec = 0.0
    o.focus_pos = o.best_focus
    o.seeing_fwhm = seeing
    sky.manual_offset = np.array(offset, float)
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500 if scene == "moon" else 6000)
    cam.set_control("gain", 70 if scene == "moon" else 250)
    cam.set_roi(cam.full_roi() if roi == "full" else cam.centered_roi(*roi), bits)
    cam.start()
    return sky, cam


def roi_t(r):
    return (r.x, r.y, r.w, r.h, r.bin)


def truth_of_last_frame(sky, info) -> np.ndarray:
    """Where the target's centre is in the frame just rendered, sensor px with pixel centres at whole numbers:
    at the moment it was rendered and with that frame's seeing tilt (SimSky.object_sensor_pos has neither,
    and counts from the sensor's edge: the simulator draws pixel i at i + 0.5)."""
    s = sky._seeing
    m = sky.sensor_to_sky_matrix(info)
    d = np.linalg.solve(m, -(sky.pointing(s.last_t) + s.tilt))
    return d + np.array([info.max_width / 2, info.max_height / 2]) - 0.5


def frame_rec(sky, cam):
    f = cam.read_frame(10000)
    assert f.roi.bin == 1  # (truth_of_last_frame is for unbinned frames)
    t = truth_of_last_frame(sky, cam.info)
    return dict(data=f.data, roi=roi_t(f.roi), bayer=f.bayer, bit_depth=f.bit_depth, seq=f.seq,
                truth=(float(t[0]), float(t[1])))


def name(focal, roi, bits):
    r = "full" if roi == "full" else f"{roi[0]}x{roi[1]}"
    return f"{focal}mm_{r}_{bits}bit"


def planet():
    cases = []
    for focal in (2500, 5000, 8000):
        for roi in ((640, 480), (1920, 1080), "full"):
            for bits in (8, 16):
                sky, cam = rig("jupiter", focal, roi, bits)
                o = sky.optics
                cases.append(dict(name=name(focal, roi, bits), focal=focal,
                                  adc_truth=(o.adc_dispersion, o.adc_angle_deg),
                                  frames=[frame_rec(sky, cam) for _ in range(2)]))
                cam.close()
    return cases


def sweeps():
    out = []
    for scene, focal, roi, bits, offs in (
            ("jupiter", 5000, (1280, 960), 8, (-400, -200, -100, -50, 0, 50, 100, 200, 400)),
            ("jupiter", 8000, "full", 16, (-300, -100, 0, 100, 300)),
            ("moon", 2500, (1920, 1080), 8, (-400, -200, -100, -50, 0, 50, 100, 200, 400))):
        sky, cam = rig(scene, focal, roi, bits, seeing=0.8)
        pts = []
        for off in offs:
            sky.optics.focus_pos = sky.optics.best_focus + off
            pts.append(dict(offset=off, frames=[frame_rec(sky, cam) for _ in range(2)]))
        out.append(dict(name=f"{scene}_{name(focal, roi, bits)}", points=pts))
        cam.close()
    return out


def surface():
    """Moon frames with known shifts (sensor px) against the first one."""
    out = []
    for focal, roi, bits in ((600, (1280, 960), 8), (600, "full", 8), (2500, (1280, 960), 8),
                             (2500, "full", 16), (5000, (1920, 1080), 8), (5000, "full", 8)):
        off0 = np.array([350.0, -250.0]) * min(1.0, 2500.0 / focal)
        sky, cam = rig("moon", focal, roi, bits, seeing=0.6, offset=off0)
        M = sky.sensor_to_sky_matrix(cam.info)
        frames = []
        for s in ((0, 0), (0, 0), (5, 3), (-20, 12), (45, -30)):  # wanted content shift, sensor px
            sky.manual_offset = off0 - M @ np.array(s, float)  # object moves by -inv(M) @ d(pointing)
            frames.append(frame_rec(sky, cam))
        out.append(dict(name=name(focal, roi, bits), focal=focal, frames=frames))
        cam.close()
    return out


def solves():
    """Plate-solve sequences: f0 (first solve), f1 small move (followed, then solved with a prior),
    f2 a big jump (~4 arcmin: the follow loses it, the solve must still find it)."""
    out = []
    for focal, roi, bits in ((600, (1280, 960), 8), (600, "full", 8), (1200, (1280, 960), 8), (1200, "full", 8),
                             (2500, (1280, 960), 8), (2500, "full", 8), (2500, "full", 16),
                             (5000, (1920, 1080), 8), (5000, "full", 8)):
        off0 = np.array([350.0, -250.0]) * min(1.0, 2500.0 / focal)
        sky, cam = rig("moon", focal, roi, bits, seeing=1.0, offset=off0)
        M = sky.sensor_to_sky_matrix(cam.info)
        f0 = frame_rec(sky, cam)
        sky.manual_offset = off0 + np.array([12.0, -8.0]) * min(1.0, 2500.0 / focal) * 2
        f1 = frame_rec(sky, cam)
        sky.manual_offset = off0 + np.array([-200.0, 150.0])
        f2 = frame_rec(sky, cam)
        out.append(dict(name=name(focal, roi, bits), focal=focal, M=M, view=sky.moon_view(),
                        scale=cam.pixel_scale(focal), frames=[f0, f1, f2]))
        cam.close()
    return out


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for nm, fn in (("planet", planet), ("sweeps", sweeps), ("surface", surface), ("solves", solves)):
        d = fn()
        with open(OUT / f"{nm}.pkl", "wb") as fh:
            pickle.dump(d, fh, protocol=pickle.HIGHEST_PROTOCOL)
        print(nm, "done", flush=True)
