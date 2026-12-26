"""``--camera-probe``'s checks (hardware/cameras/probe.py): they must pass a good driver and catch the faults they
are there for, an ROI start in the wrong units and right-aligned 16-bit data."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from planetary_imager.__main__ import main
from planetary_imager.hardware.camera import CameraInfo, Roi
from planetary_imager.hardware.cameras.probe import FAIL, INFO, OK, SKIP, WARN, Probe
from planetary_imager.hardware.cameras.touptek.driver import ToupCamera
from planetary_imager.hardware.cameras.zwo.driver import ZwoCamera
from planetary_imager.hardware.sim.fake_sdks import FakeAsiSdk, FakeSensor, FakeToupSdk, fake_info


class StillScene:
    """A still scene with detail everywhere (a daylight target): the level follows the exposure.

    unbinned_start: the SDK takes the ROI start in unbinned pixels, so a binned ROI reads from the wrong place.
    right_aligned: 16-bit data in the low bits, as some SDKs send it.
    cast: how bright the red, green and blue pixels see the scene. blur: how far out of focus it is, pixels.
    """

    cast = (1.0, 1.0, 1.0)
    blur = 4.0
    noise = 0.0

    def __init__(self, unbinned_start: bool = False, right_aligned: bool = False, brightness: float = 1.0) -> None:
        self.unbinned_start = unbinned_start
        self.right_aligned = right_aligned
        self.brightness = brightness
        self._full: dict[tuple[int, int, int], np.ndarray] = {}

    def _binned(self, info: CameraInfo, b: int) -> np.ndarray:
        key = (info.max_width, info.max_height, b)
        if key not in self._full:
            import cv2

            rng = np.random.default_rng(7)
            img = cv2.GaussianBlur(rng.random((info.max_height, info.max_width), dtype=np.float32), (0, 0), self.blur)
            img = (img - img.min()) / (img.max() - img.min())
            h, w = info.max_height // b * b, info.max_width // b * b
            self._full[key] = img[:h, :w].reshape(h // b, b, w // b, b).mean(axis=(1, 3))
        return self._full[key]

    def render(self, info, roi: Roi, exposure_us, gain, offset, wb_r, wb_b, bit_depth) -> np.ndarray:
        img = self._binned(info, roi.bin)
        x, y = (roi.x // roi.bin, roi.y // roi.bin) if self.unbinned_start else (roi.x, roi.y)
        level = img[y:y + roi.h, x:x + roi.w] * (exposure_us / 20000) * self.brightness
        r, g, b = self.cast
        level = level * np.tile([[r, g], [g, b]], (roi.h // 2, roi.w // 2))
        if self.noise:
            level = level + self._rng.normal(0, self.noise, level.shape)
        level = np.clip(level, 0, 1)
        if bit_depth == 8:
            return (level * 255).astype(np.uint8)
        top = (level * ((1 << info.bit_depth) - 1)).astype(np.uint16)
        return top if self.right_aligned else top << (16 - info.bit_depth)


class NoLens(StillScene):
    """A colour camera without a lens: light that changes slowly over the sensor, noise, and the red, green and blue
    pixels at levels of their own."""

    cast = (0.8, 1.0, 0.5)
    noise = 0.005
    _rng = np.random.default_rng(3)

    def _binned(self, info: CameraInfo, b: int) -> np.ndarray:
        h, w = info.max_height // b, info.max_width // b
        return 0.6 + 0.2 * np.linspace(0, 1, w)[None, :] + 0.1 * np.linspace(0, 1, h)[:, None]


class LateScene(StillScene):
    """Each picture is `late` frames old, though labelled with the ROI of now: the camera's own buffers."""

    def __init__(self, late: int = 2) -> None:
        super().__init__()
        self.late = late
        self._late: list[tuple] = []

    def render(self, info, roi: Roi, *settings) -> np.ndarray:
        if self._late and (self._late[-1][0].w, self._late[-1][0].h, self._late[-1][0].bin) != (roi.w, roi.h, roi.bin):
            self._late.clear()  # (a new size restarts the camera)
        self._late.append((roi, *settings))
        return super().render(info, *self._late.pop(0) if len(self._late) > self.late else self._late[0])


def _zwo(scene: StillScene) -> ZwoCamera:
    return ZwoCamera(0, asi=FakeAsiSdk([FakeSensor(fake_info("ZWO ASI462MC"), scene)]))


def _run(cam, only: str = "") -> dict[str, list]:
    """The whole probe, or only this step (after it has found its exposure)."""
    cam.open()
    try:
        probe = Probe(cam, say=lambda _: None)
        probe.rate_s = 0.2
        if only:
            probe.settle_exposure()
            getattr(probe, only)()
            checks = probe.checks
        else:
            checks = probe.run()
    finally:
        cam.close()
    out: dict[str, list] = {}
    for c in checks:
        out.setdefault(c.name, []).append(c)
    return out


def test_probe_passes_a_good_camera():
    res = _run(_zwo(StillScene()))
    assert not [c for cs in res.values() for c in cs if c.status == FAIL], res
    assert res["Exposure"][0].status == OK
    assert res["16 bit"][0].status == OK
    assert res["ROI bin 1"][0].status == OK and res["ROI bin 2"][0].status == OK
    assert "landed where asked" in res["ROI bin 2"][0].detail
    assert res["Restart"][0].status == OK
    assert res["Delay"][0].status == OK and res["Delay"][0].detail.count("up to 0 frames") == 2
    rates = res["Frame rate"][0].detail
    assert "full bin 2" in rates and "16 bit" in rates


def test_probe_says_that_the_camera_is_on_a_usb_2_connection():
    asi = FakeAsiSdk()
    asi.usb3_host = False
    checks = _run(ZwoCamera(0, asi=asi), only="identity")["Camera"]
    assert [c.status for c in checks] == [INFO, WARN] and "USB 2 speed" in checks[1].detail


def test_probe_leaves_out_frames_from_before_a_move():
    res = _run(_zwo(LateScene()))
    assert res["ROI bin 1"][0].status == OK, res["ROI bin 1"][0].detail
    assert res["ROI bin 2"][0].status == OK, res["ROI bin 2"][0].detail
    assert res["Delay"][0].status == OK and res["Delay"][0].detail.count("up to 2 frames") == 2, res["Delay"]


def test_probe_finds_a_camera_with_more_frames_on_their_way_than_the_program_leaves_out():
    late = _run(_zwo(LateScene(6)))["Delay"][0]
    assert late.status == FAIL and "up to 6 frames" in late.detail and "too few" in late.detail


def test_probe_finds_a_start_in_unbinned_pixels():
    res = _run(_zwo(StillScene(unbinned_start=True)))
    assert res["ROI bin 1"][0].status == OK  # unbinned, the two units are the same
    assert res["ROI bin 2"][0].status == FAIL
    assert "not where the app asked" in res["ROI bin 2"][0].detail


def test_probe_does_not_judge_the_place_without_a_lens():
    """It said FAIL on an ASI178MC without a lens, though every area was right: the grid of red, green and blue pixels
    looks the same everywhere."""
    res = _run(_zwo(NoLens()), only="roi_moves")
    for b in (1, 2):
        c = res[f"ROI bin {b}"][0]
        assert c.status == SKIP and "with a lens" in c.detail, c


def test_probe_does_not_judge_the_place_by_a_pattern_that_repeats():
    """A wall of bricks or a blind, and a start in the wrong units: the place found is one of many that fit."""
    scene = StillScene(unbinned_start=True)
    scene._binned = lambda info, b: np.tile(
        np.random.default_rng(5).random((40, 40)), (info.max_height // b // 40 + 1, info.max_width // b // 40 + 1))
    assert _run(_zwo(scene), only="roi_moves")["ROI bin 2"][0].status == SKIP


@pytest.mark.parametrize("wrong", [False, True])
def test_probe_judges_the_place_with_a_colour_cast_and_out_of_focus(wrong):
    scene = StillScene(unbinned_start=wrong, brightness=1.5)
    scene.cast, scene.blur = (0.8, 1.0, 0.5), 15.0
    res = _run(_zwo(scene), only="roi_moves")
    assert res["ROI bin 1"][0].status == OK, res["ROI bin 1"][0].detail
    c = res["ROI bin 2"][0]
    assert c.status == (FAIL if wrong else OK) and ("not where" in c.detail) == wrong, c


def test_probe_finds_a_sensor_read_in_coarser_steps_than_the_driver_knows():
    """The ASI533MC: up to 12 pixels off, and ZWO's library does not tell. The probe took that for the scene's own
    movement."""
    asi = FakeAsiSdk([FakeSensor(fake_info("ZWO ASI533MC"), StillScene())])
    asi.sensor_step = 16
    cam = ZwoCamera(0, asi=asi)
    assert _run(cam, only="roi_moves")["ROI bin 1"][0].status == OK  # (the driver knows the 16)
    cam.info = replace(cam.info, x_align=4)
    c = _run(cam, only="roi_moves")["ROI bin 1"][0]
    assert c.status == WARN and "in the same way each time: by (-12, 0)" in c.detail, c


def test_probe_leaves_the_scenes_own_movement_out():
    """Wind and shimmer: a few pixels, another way each time."""
    class Wind(StillScene):
        rng = np.random.default_rng(11)

        def render(self, info, roi: Roi, *settings) -> np.ndarray:
            if roi.x or roi.y:  # (the full sensor stays: there is no more of the scene)
                dx, dy = self.rng.integers(-4, 5, 2)
                roi = roi.moved(roi.x + int(dx), roi.y + int(dy))
            return super().render(info, roi, *settings)

    for c in (v[0] for k, v in _run(_zwo(Wind()), only="roi_moves").items() if k.startswith("ROI")):
        assert c.status == OK, c


def test_probe_finds_right_aligned_16_bit():
    res = _run(_zwo(StillScene(right_aligned=True)))
    c = res["16 bit"][0]
    assert c.status == FAIL and "right-aligned" in c.detail


def test_probe_touptek_corrects_right_aligned_16_bit():
    """The ToupTek driver shifts right-aligned 16-bit data up itself (Align16): the probe then sees it right."""
    toup = FakeToupSdk([FakeSensor(fake_info("Altair GPCAM3 224C", bits=12), StillScene(right_aligned=True))])
    dev = toup.enum()[0]
    res = _run(ToupCamera(dev, "altaircam", toup=toup))
    assert res["16 bit"][0].status == OK, res["16 bit"][0].detail


def test_probe_says_when_too_dark_to_judge():
    res = _run(_zwo(StillScene(brightness=1e-4)))
    assert "too dark" in res["Exposure"][0].detail
    assert res["16 bit"][0].status == SKIP


def test_camera_probe_command_writes_a_report(tmp_path, capsys):
    report = tmp_path / "probe.txt"
    assert main(["--camera-probe", "sim:ASI462MM", "--probe-quick", "--probe-report", str(report)]) == 0
    text = report.read_text(encoding="utf-8")
    assert "camera probe" in text and "Camera: Simulator ASI462MM" in text
    assert "Frame rate" in text and "Restart" in text and " OK, " in text


def test_camera_probe_command_unknown_camera(capsys):
    assert main(["--camera-probe", "sim:NoSuchCamera"]) == 1
    assert "no camera 'sim:NoSuchCamera'" in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["nosuchkind", "nosuchkind:X"])
def test_camera_probe_command_unknown_kind(kind, capsys):
    assert main(["--camera-probe", kind]) == 2
