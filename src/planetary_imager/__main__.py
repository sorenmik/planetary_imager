"""Entry point: ``planetary-imager`` (GUI), or ``planetary-imager --fake-mount onstep 9999`` (a simulated mount
controller for trying other software)."""
from __future__ import annotations

import argparse
import sys
import time

from . import __version__, report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="planetary-imager", description="Lunar & planetary capture")
    ap.add_argument("--fake-mount", nargs=2, metavar=("KIND", "PORT"),
                    help="run only a simulated mount controller on this port (for testing other software). "
                         f"KIND: {', '.join(FAKE_MOUNTS)}")
    ap.add_argument("--fake-onstep", type=int, metavar="PORT", help="the same as --fake-mount onstep PORT")
    ap.add_argument("--camera-probe", nargs="?", const="all", metavar="KIND",
                    help="list the connected cameras (of one KIND, e.g. zwo, qhy, altaircam), then test the first "
                         "one: frame rates, 16-bit alignment, ROI moves (KIND may also be a camera's key from the "
                         "list, e.g. zwo:ASI462MC)")
    ap.add_argument("--probe-report", metavar="FILE", help="also write --camera-probe's report to FILE")
    ap.add_argument("--probe-quick", action="store_true", help="shorter frame-rate measurements")
    ap.add_argument("--zwo-probe", action="store_true", help=argparse.SUPPRESS)  # older name: --camera-probe zwo
    # the build's check: open the window, connect the simulated camera, get frames, quit (exit 0 = all well)
    ap.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--sim", action="store_true", help="start with simulated camera + mount, connected")
    mode.add_argument("--hardware", action="store_true", help="start with the first real camera connected")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    report.start(args.verbose)
    try:
        return _run(ap, args)
    finally:
        report.stop()


def _run(ap: argparse.ArgumentParser, args: argparse.Namespace) -> int:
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
        args.camera_probe = "zwo"
    if args.camera_probe:
        return _camera_probe(args.camera_probe, args.probe_report, args.probe_quick)

    import cv2
    from PySide6.QtWidgets import QApplication

    from .config import Settings
    from .gui import theme

    # OpenCV splits every small operation over all processor cores by default. The program already does its work in
    # threads of its own, and for frames of planetary size the splitting costs far more than it saves: 640 x 480 took
    # 172 % of a core instead of 84 %, a full 6-megapixel frame 371 ms of CPU instead of 110
    cv2.setNumThreads(2)
    app = QApplication(sys.argv)
    app.setApplicationName("Planetary Imager")
    theme.apply(app)  # before any window or plot is created (plots read their colours on creation)
    from .gui.main_window import MainWindow
    mode = "sim" if args.sim else "hardware" if args.hardware else None
    if args.smoke_test:
        return _smoke_test(app, MainWindow)
    w = MainWindow(Settings.load(), mode=mode)
    w.showMaximized()
    return app.exec()


def _smoke_test(app, window_class) -> int:
    """Start the GUI on a simulated camera and mount with throw-away settings; 0 when frames arrive in time."""
    from PySide6.QtCore import QTimer

    from .config import Settings
    from .hardware.cameras import registry

    try:  # the update check and the downloads need HTTPS
        import ssl  # noqa: F401
    except ImportError as e:
        print(f"smoke test: no HTTPS (ssl does not import: {e})", flush=True)
        return 1
    for b in registry.BACKENDS.values():  # every driver module is in the build (they are imported by name)
        try:
            b.driver()
        except ImportError as e:
            print(f"smoke test: the {b.key} camera driver is missing: {e}", flush=True)
            return 1
    libraries = registry.try_libraries()
    for key, problem in libraries.items():
        print(f"smoke test: the {key} camera library {'does not load: ' + problem if problem else 'loads'}", flush=True)
    if not libraries or any(libraries.values()):
        print("smoke test: the camera makers' libraries are not all there", flush=True)
        return 1
    from .gui.doc_view import DESIGN, GUIDE, docs_folder

    for name in (GUIDE, DESIGN):  # what the Help window shows
        if not (docs_folder() / name).is_file():
            print(f"smoke test: the document {name} is missing", flush=True)
            return 1
    w = window_class(Settings(), mode="sim")
    w.ctx.settings.save = lambda *a, **k: None  # never touch the real settings
    w.show()
    result = {"code": 1}
    start = time.monotonic()

    def check() -> None:
        eng = w.ctx.engine
        if eng is not None and eng.latest() is not None:
            print(f"smoke test: frames from {w.ctx.camera.info.name}", flush=True)
            result["code"] = 0
        elif time.monotonic() - start < 30:
            QTimer.singleShot(250, check)
            return
        else:
            print("smoke test: no frames in 30 s", flush=True)
        w.close()
        app.quit()

    QTimer.singleShot(500, check)
    app.exec()
    return result["code"]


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


def _camera_probe(kind: str, report: str | None = None, quick: bool = False) -> int:
    """List the cameras, then test the first (see hardware/cameras/probe.py); the report is printed, and
    written to `report` when given."""
    import platform
    from datetime import datetime, timezone

    from .config import Settings
    from .hardware.cameras import registry
    from .hardware.cameras.probe import Probe

    settings = Settings.load()
    backend = kind.split(":", 1)[0]
    if kind != "all" and backend not in registry.BACKENDS:
        print(f"unknown kind {backend!r}; one of: {', '.join(registry.BACKENDS)}")
        return 2
    res = registry.scan(settings, None if kind == "all" else [backend])
    for key, why in res.problems.items():
        print(f"  {key}: {why}")
    cams = [c for c in res.cameras if c.backend != "sim" or backend == "sim"]
    print("Cameras:", ", ".join(f"{registry.label(c)} [{c.key}]" for c in cams) or "none")
    if ":" in kind:
        cams = [c for c in cams if c.key == kind]
        if not cams:
            print(f"no camera {kind!r}: give one of the keys in [ ] above")
            return 1
    if not cams:
        return 1
    ref = cams[0]
    lines: list[str] = []

    def say(text: str) -> None:
        print(text)
        lines.append(text)

    say(f"Planetary Imager {__version__} camera probe, {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, "
        f"{platform.platform()}, Python {platform.python_version()}")
    say(f"Camera: {registry.label(ref)} [{ref.key}]")
    b = registry.BACKENDS[ref.backend]
    if registry.library(b) is not None:
        where, how = registry.library_status(b, settings)
        say(f"Library: {where} ({how})")
    sky = None
    if ref.backend == "sim":
        from .hardware.sim.sky import SimSky

        sky = SimSky()
    cam = registry.open_camera(ref, settings, sky)
    cam.open()
    try:
        probe = Probe(cam, say, quick=quick)
        probe.run()
    finally:
        cam.close()
    say(probe.summary())
    if report:
        from pathlib import Path

        Path(report).write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Report written to {report}")
    return 1 if any(c.status == "FAIL" for c in probe.checks) else 0


if __name__ == "__main__":
    sys.exit(main())
