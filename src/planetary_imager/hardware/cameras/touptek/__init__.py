"""Cameras made by ToupTek, under every brand (Altair, Omegon, MallinCam, RisingCam, OGMA, Bresser, Orion, TS,
Meade, SVBONY's SC571CC / SC715C …): ``sdk`` (one ctypes binding for all the brands' libraries) and ``driver``."""
from .driver import ToupCamera, open_camera, scan  # noqa: F401
