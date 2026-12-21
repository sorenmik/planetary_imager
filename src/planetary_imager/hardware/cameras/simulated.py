"""The simulated cameras as a backend: one entry per model of hardware/sim/camera.py, and "Custom" (the sensor
set on the Setup tab)."""
from __future__ import annotations

from ..camera import Camera, CameraError


def scan(backend, settings) -> list:
    from ..sim.camera import CUSTOM, MODELS
    from .registry import CameraRef

    return [CameraRef(backend.key, m, m) for m in [*MODELS, CUSTOM]]


def open_camera(backend, ref, settings, sky=None) -> Camera:
    from ..sim.camera import CUSTOM, MODELS, SimCamera, custom_model

    if sky is None:
        raise CameraError("the simulated camera needs a simulated sky")
    if ref.id == CUSTOM:
        return SimCamera(sky, CUSTOM, info=custom_model(settings.sim_sensor_w, settings.sim_sensor_h,
                                                        settings.sim_pixel_um, settings.sim_sensor_mono))
    if ref.id not in MODELS:
        raise CameraError(f"no simulated camera {ref.id!r}")
    return SimCamera(sky, ref.id)
