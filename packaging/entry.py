"""PyInstaller entry point (PyInstaller needs a script, not ``-m package``)."""
import sys


def _fix_windowed_streams() -> None:
    # A windowed (no console) build has no stdout/stderr: send them to a log file instead,
    # so logging, --version and --zwo-probe output are not lost.
    if sys.stdout is None or sys.stderr is None:
        from planetary_imager.config import CONFIG_DIR

        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        f = open(CONFIG_DIR / "app.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f


if __name__ == "__main__":
    _fix_windowed_streams()
    from planetary_imager.__main__ import main

    sys.exit(main())
