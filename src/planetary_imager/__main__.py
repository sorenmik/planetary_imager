"""Entry point: ``planetary-imager`` (GUI), or ``planetary-imager --fake-mount onstep 9999`` (a simulated mount
controller for trying other software)."""
from __future__ import annotations

import argparse
import logging
import sys
import time

from . import __version__


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="planetary-imager", description="Lunar & planetary capture")
    ap.add_argument("--fake-mount", nargs=2, metavar=("KIND", "PORT"),
                    help="run only a simulated mount controller on this port (for testing other software). "
                         f"KIND: {', '.join(FAKE_MOUNTS)}")
    ap.add_argument("--fake-onstep", type=int, metavar="PORT", help="the same as --fake-mount onstep PORT")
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
        args.fake_mount = ["onstep", str(args.fake_onstep)]
    if args.fake_mount:
        kind, port = args.fake_mount
        if kind not in FAKE_MOUNTS:
            ap.error(f"--fake-mount: KIND is one of {', '.join(FAKE_MOUNTS)}")
        try:
            port_n = int(port)
        except ValueError:
            ap.error("--fake-mount: PORT is a number")
        return _fake_mount(kind, port_n)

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


FAKE_MOUNTS = ("onstep", "zwo", "meade", "celestron", "skywatcher", "ioptron", "alpaca", "indi")


def _fake_mount(kind: str, port: int) -> int:
    from .hardware.sim.mount import SimMount
    from .hardware.sim.sky import SimSky

    sim = SimMount(SimSky())
    host = "0.0.0.0"
    if kind in ("onstep", "zwo", "meade"):
        from .hardware.sim.onstep_server import FakeLx200Server

        srv = FakeLx200Server(sim, host=host, port=port, dialect=kind)
        what = "TCP port {p}"
    elif kind == "celestron":
        from .hardware.sim.nexstar_server import FakeNexStarServer

        srv = FakeNexStarServer(sim, host=host, port=port)
        what = "TCP port {p}"
    elif kind == "skywatcher":
        from .hardware.sim.synscan_server import FakeSynScanServer

        srv = FakeSynScanServer(sim, host=host, port=port)
        what = "UDP port {p}"
    elif kind == "ioptron":
        from .hardware.sim.ioptron_server import FakeIoptronServer

        srv = FakeIoptronServer(sim, host=host, port=port)
        what = "TCP port {p}"
    elif kind == "alpaca":
        from .hardware.alpaca import DISCOVERY_PORT
        from .hardware.sim.alpaca_server import FakeAlpacaServer

        try:
            srv = FakeAlpacaServer(sim, host=host, port=port, discovery_port=DISCOVERY_PORT)
            what = "HTTP port {p}, discovery on UDP " + str(DISCOVERY_PORT)
        except OSError:  # the discovery port is taken (another Alpaca server on this computer)
            srv = FakeAlpacaServer(sim, host=host, port=port, discovery_port=None)
            what = "HTTP port {p} (no discovery: UDP " + str(DISCOVERY_PORT) + " is in use)"
    else:
        from .hardware.sim.indi_server import FakeIndiServer

        srv = FakeIndiServer(sim, host=host, port=port)
        what = "TCP port {p}"
    srv.start()
    print(f"Simulated {kind} mount on {what.format(p=srv.port)} (Ctrl+C to stop)", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.close()
    return 0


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
