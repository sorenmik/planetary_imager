"""Cameras with an ASCOM driver (Windows, COM), chosen from the installed ASCOM camera drivers. Every call runs on
the driver's own thread (``ascom._ComWorker``), as COM wants."""
from __future__ import annotations

import numpy as np

from ..ascom import _ComWorker, drivers
from ..camera import CameraError
from ..mount import MountError
from .ascom_like import AscomLikeCamera


class AscomCamera(AscomLikeCamera):
    def __init__(self, prog_id: str, name: str = "", create=None) -> None:
        super().__init__(name or prog_id)
        self.prog_id = prog_id
        self._create = create
        self._com: _ComWorker | None = None

    def _call(self, fn, timeout: float = 30.0):
        if self._com is None:
            raise CameraError(f"{self.prog_id} is not open")
        try:
            return self._com.call(fn, timeout)
        except MountError as e:
            raise CameraError(str(e)) from e

    def _connect(self, on: bool) -> None:
        if on:
            try:
                self._com = _ComWorker(self.prog_id, self._create)
            except MountError as e:
                raise CameraError(str(e)) from e
            self._put("Connected", True)
        elif self._com is not None:
            try:
                self._put("Connected", False)
            finally:
                self._com.close()
                self._com = None

    def _get(self, prop: str):
        return self._call(lambda o: getattr(o, prop))

    def _put(self, prop: str, value) -> None:
        self._call(lambda o: setattr(o, prop, value))

    def _start_exposure(self, seconds: float) -> None:
        self._call(lambda o: o.StartExposure(seconds, True))

    def _abort(self) -> None:
        self._call(lambda o: o.AbortExposure())

    def _image(self, w: int, h: int) -> np.ndarray:
        arr = self._call(lambda o: o.ImageArray, timeout=120.0)
        return np.asarray(arr, dtype=np.int64).T  # [x][y] -> rows


def scan(backend, settings) -> list:
    from .registry import CameraRef

    return [CameraRef(backend.key, prog_id, name, prog_id) for prog_id, name in drivers("Camera")]


def open_camera(backend, ref, settings, sky=None):
    return AscomCamera(ref.id, ref.model)
