"""Entry point: ``planetary-imager`` (GUI) or ``planetary-imager --fake-onstep 9999``."""
from __future__ import annotations

import argparse
import logging
import sys
import time

from . import __version__


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="planetary-imager", description="Lunar & planetary capture")
    ap.add_argument("--fake-onstep", type=int, metavar="PORT",
                    help="run only a simulated OnStep controller on this TCP port (for testing other software)")
    ap.add_argument("--zwo-probe", action="store_true", help="list ZWO cameras/controls and grab 100 frames")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--sim", action="store_true", help="start with simulated camera + mount, connected")
    mode.add_argument("--hardware", action="store_true", help="start with the first ZWO camera connected")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.fake_onstep:
        from .hardware.sim.mount import SimMount
        from .hardware.sim.onstep_server import FakeOnStepServer
        from .hardware.sim.sky import SimSky

        srv = FakeOnStepServer(SimMount(SimSky()), host="0.0.0.0", port=args.fake_onstep).start()
        print(f"Fake OnStep listening on {srv.host}:{srv.port} (Ctrl+C to stop)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            srv.close()
        return 0

    if args.zwo_probe:
        return _zwo_probe()

    from PySide6.QtWidgets import QApplication

    from .config import Settings
    from .gui import theme

    app = QApplication(sys.argv)
    app.setApplicationName("Planetary Imager")
    theme.apply(app)  # before any window or plot is created (plots read their colours on creation)
    from .gui.main_window import MainWindow
    mode = "sim" if args.sim else "hardware" if args.hardware else None
    w = MainWindow(Settings.load(), mode=mode)
    w.showMaximized()
    return app.exec()


def _zwo_probe() -> int:
    from .hardware.zwo.zwo_camera import ZwoCamera, list_cameras

    cams = list_cameras()
    print("SDK cameras:", cams)
    if not cams:
        return 1
    cam = ZwoCamera(0)
    cam.open()
    print(cam.info)
    for c in cam.controls().values():
        print(f"  {c.name:12s} {c.min}..{c.max} default {c.default} writable={c.writable}")
    cam.set_control("exposure", 5000)
    cam.start()
    t0, n = time.time(), 0
    while n < 100 and time.time() - t0 < 30:
        if cam.read_frame(2000) is not None:
            n += 1
    dt = time.time() - t0
    print(f"{n} frames in {dt:.1f}s = {n / dt:.1f} fps, dropped {cam.dropped_frames()}")
    cam.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
