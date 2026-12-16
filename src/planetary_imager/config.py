"""User settings persisted as JSON in ~/.planetary_imager/settings.json."""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)
CONFIG_DIR = Path.home() / ".planetary_imager"


@dataclass
class Settings:
    focal_mm: float = 2500.0
    aperture_mm: float = 254.0
    telescope: str = "Meade 10in SCT"
    observer: str = ""
    out_dir: str = str(Path.home() / "PlanetaryCaptures")
    target: str = "Jupiter"
    zwo_lib: str = ""
    onstep_port: str = "COM3"
    onstep_baud: int = 9600
    onstep_host: str = "192.168.0.1"
    onstep_tcp_port: int = 9999
    guide_rate: float = 0.5
    camera_choice: str = "Simulator ASI178MC"
    mount_choice: str = "Simulator"
    sim_scene: str = "jupiter"
    debayer_on_save: bool = False
    max_frames: int = 3000
    max_seconds: float = 0.0
    repeat_count: int = 1
    interval_s: float = 0.0
    ae_max_exposure_ms: float = 10.0
    ae_target: float = 0.75
    moon_diam_arcmin: float = 31.5
    mosaic_overlap: float = 0.25
    mosaic_frames: int = 300
    adc_always_arrow: bool = False  # draw the ADC dispersion arrow on the preview whatever tab is open
    # learned per screw: change of the donut error vector (fraction of radius) per clockwise turn
    collimation_screw_response: list = field(default_factory=list)
    collimation_learn_turn: float = 0.125  # turn used while learning (1/8)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or CONFIG_DIR / "settings.json"
        s = cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            names = {f.name for f in fields(cls)}
            for k, v in data.items():
                if k in names:
                    setattr(s, k, v)
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("could not read settings")
        return s

    def save(self, path: Path | None = None) -> None:
        path = path or CONFIG_DIR / "settings.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            log.exception("could not save settings")
