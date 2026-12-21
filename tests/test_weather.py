"""The jet stream forecast (Open-Meteo), from a saved answer: no test goes online."""
import json
from datetime import datetime, timezone

import pytest

from planetary_imager import weather

ANSWER = json.dumps({
    "latitude": 56.0, "longitude": 10.0,
    "hourly_units": {"time": "iso8601", "wind_speed_200hPa": "m/s"},
    "hourly": {
        "time": ["2026-12-21T18:00", "2026-12-21T19:00", "2026-12-21T20:00", "2026-12-21T21:00",
                 "2026-12-21T22:00", "2026-12-21T23:00"],
        "wind_speed_200hPa": [30.1, 33.0, 41.5, 28.0, 15.2, 12.0],
        "wind_speed_250hPa": [38.4, 35.0, 39.0, 25.0, 14.0, None],
        "wind_speed_300hPa": [20.0, 22.0, 30.0, 18.0, 11.0, 13.5],
        "wind_direction_250hPa": [270, 265, 260, 255, 250, None],
    },
})


def test_parse_takes_the_fastest_level():
    fc = weather.parse(ANSWER, 56.0, 10.0, 0.0)
    assert len(fc.hours) == 6
    h = fc.hours[0]
    assert h.when == datetime(2026, 12, 21, 18, tzinfo=timezone.utc)
    assert (h.speed_ms, h.level_hpa, h.direction_deg) == (38.4, 250, 270.0)
    assert (fc.hours[2].speed_ms, fc.hours[2].level_hpa) == (41.5, 200)
    assert (fc.hours[5].speed_ms, fc.hours[5].level_hpa, fc.hours[5].direction_deg) == (13.5, 300, None)


def test_at_and_calmest():
    fc = weather.parse(ANSWER)
    t = datetime(2026, 12, 21, 19, 20, tzinfo=timezone.utc)
    assert fc.at(t).when.hour == 19
    assert fc.at(datetime(2026, 12, 22, 3, tzinfo=timezone.utc)) is None  # beyond the forecast
    assert fc.calmest(t, datetime(2026, 12, 22, 6, tzinfo=timezone.utc)).when.hour == 23
    s = weather.summary(fc, t, lambda d: d.strftime("%H:%M"))
    assert s.startswith("35 m/s now (strong") and "14 m/s at 23:00" in s


def test_verdict():
    assert weather.verdict(12).startswith("light")
    assert weather.verdict(25) == "moderate"
    assert weather.verdict(40).startswith("strong")


def test_url_rounds_the_position():
    u = weather.url_for(56.123456, 10.987654)
    assert "latitude=56.1&" in u and "longitude=11.0&" in u and "wind_speed_250hPa" in u
    assert "wind_speed_unit=ms" in u


def test_bad_answers():
    with pytest.raises(ValueError, match="no data"):
        weather.parse(json.dumps({"error": True}))
    with pytest.raises(ValueError, match="Open-Meteo: bad"):
        weather.parse(json.dumps({"error": True, "reason": "bad"}))
    with pytest.raises(ValueError, match="no wind"):
        weather.parse(json.dumps({"hourly": {"time": ["2026-12-21T18:00"]}}))


def test_no_network_in_tests():
    with pytest.raises(OSError):
        weather.fetch(56.0, 10.0)


def test_info_row():
    """The Object view's 'Jet stream' row: only with a forecast, with the source named (CC BY)."""
    from planetary_imager.bodies.ephemeris import view
    from planetary_imager.bodies.info import InfoContext, info_lines
    from planetary_imager.lunar.ephemeris import Site

    site = Site(56.0, 10.0)
    bv = view("jupiter", datetime(2026, 12, 21, 19, 20, tzinfo=timezone.utc), site)
    rows = dict(info_lines(bv, InfoContext(site, 254.0)))
    assert "Jet stream" not in rows
    rows = dict(info_lines(bv, InfoContext(site, 254.0, jet=weather.parse(ANSWER))))
    assert rows["Jet stream"].startswith("35 m/s now") and rows["Jet stream"].endswith("(Open-Meteo)")


def test_main_window_asks_only_when_turned_on(tmp_path, monkeypatch):
    """Off by default: nothing is sent. Turned on: the forecast is fetched for the site, shown on the Setup
    tab with the source named, and in the Object view's rows; turned off, it is dropped."""
    import time

    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    asked = []

    def fake_fetch(lat, lon, timeout=weather.TIMEOUT_S):
        asked.append((lat, lon))
        fc = weather.parse(ANSWER, round(lat, 1), round(lon, 1), time.time())
        from datetime import timedelta

        nearest = (datetime.now(timezone.utc) + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
        start = nearest - timedelta(hours=1)  # (the saved hours moved so that the 35 m/s one is the nearest now)
        hours = tuple(h.__class__(start + (h.when - fc.hours[0].when), h.speed_ms, h.level_hpa, h.direction_deg)
                      for h in fc.hours)
        return fc.__class__(hours, fc.lat, fc.lon, fc.fetched_at)

    monkeypatch.setattr(weather, "fetch", fake_fetch)
    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))

    def pump(sec, until=None):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            if until is not None and until():
                return
            time.sleep(0.01)

    try:
        assert not w.ctx.settings.jet_forecast and "nothing is sent" in w.setup.jet_state.text()
        pump(1.0)
        w._maybe_fetch_jet()
        assert not asked
        w.setup.jet_forecast.setChecked(True)
        pump(5, until=lambda: w.ctx.jet is not None)
        site = w.lunar_site()
        assert asked == [(site.latitude, site.longitude)]
        assert "m/s now" in w.setup.jet_state.text() and "CC BY 4.0" in w.setup.jet_state.text()
        # the position it is for, and a warning while that is the program's default
        assert "For 56.0° N, 10.0° E (Mount tab)" in w.setup.jet_site.text()
        assert "default position" in w.setup.jet_site.text()
        w.mount_panel.latitude.setValue(-33.9)  # entered on the Mount tab: no warning
        assert "For 33.9° S, 10.0° E (Mount tab)." in w.setup.jet_site.text()
        assert "default" not in w.setup.jet_site.text()
        w.mount_panel.latitude.setValue(56.0)  # (entered, even if it equals the default: still no warning)
        assert w.ctx.settings.site_set and "default" not in w.setup.jet_site.text()
        bv = w.body_view() if w.capture.body_key() else None
        if bv is None:
            w.capture.set_body("jupiter")
            bv = w.body_view()
        from planetary_imager.bodies.info import info_lines

        rows = dict(info_lines(bv, w.info_context(bv)))
        assert rows["Jet stream"].startswith("35 m/s now")
        w._maybe_fetch_jet()  # (fresh: not asked again)
        pump(0.5)
        assert len(asked) == 1
        w.setup.jet_forecast.setChecked(False)
        assert w.ctx.jet is None and "Jet stream" not in dict(info_lines(bv, w.info_context(bv)))
        w.close()
        assert w.ctx.settings.jet_forecast is False
    finally:
        w.close()
