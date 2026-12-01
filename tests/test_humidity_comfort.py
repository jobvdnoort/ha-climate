"""Tests for humidity (dew point, surface humidity) and comfort temperature shifts."""

from __future__ import annotations

import pytest

from .conftest import calc

dew_point = calc.dew_point
humidity_status = calc.humidity_status
loop_comfort = calc.loop_comfort
shift_comfort = calc.shift_comfort
surface_humidity = calc.surface_humidity


def test_dew_point_known_values():
    assert dew_point(20.0, 50.0) == pytest.approx(9.3, abs=0.1)
    assert dew_point(20.0, 100.0) == pytest.approx(20.0, abs=0.01)
    assert dew_point(None, 50.0) is None
    assert dew_point(20.0, 0) is None


def test_surface_humidity_rises_at_cold_wall():
    wall, rh = surface_humidity(20.0, 50.0, 0.0, 0.7)
    assert wall == pytest.approx(14.0)
    assert 70 < rh < 75  # 50 % at 20 °C is ~73 % at 14 °C
    # Warm outside: no colder surface.
    assert surface_humidity(20.0, 50.0, 25.0) == (20.0, 50.0)
    assert surface_humidity(None, 50.0, 0.0) == (None, None)
    # Capped at 100 %.
    assert surface_humidity(20.0, 90.0, -10.0)[1] == 100.0


def test_humidity_status():
    assert humidity_status(None, None) is None
    assert humidity_status(35, 50) == "dry"
    assert humidity_status(50, 60) == "ok"
    assert humidity_status(65, 69) == "humid"
    assert humidity_status(55, 72) == "risk"
    assert humidity_status(55, 85) == "mold"


def test_shift_comfort_room_with_day_temp():
    assert shift_comfort(21.0, None, 21.0, -0.5) == (20.5, {})
    assert shift_comfort(21.0, {"climate.a": 19.0}, 20.0, -0.5) == (20.5, {"climate.a": 18.5})


def test_shift_comfort_room_following_thermostat():
    # No own day temperature: the current comfort temperature becomes it.
    assert shift_comfort(None, None, 20.3, -0.5) == (19.8, {})
    assert shift_comfort(None, None, None, -0.5) == (None, {})
    # Own loop temperatures shift; the loops following the room get a day temperature.
    assert shift_comfort(None, {"climate.a": 20.0}, 19.0, 0.5) == (19.5, {"climate.a": 20.5})
    # All loops have their own value: nothing follows the room.
    assert shift_comfort(None, {"climate.a": 20.0}, None, 0.5) == (None, {"climate.a": 20.5})


def test_shift_comfort_is_clamped():
    assert shift_comfort(5.2, None, None, -1.0) == (5.0, {})
    assert shift_comfort(29.8, None, None, 1.0) == (30.0, {})


def test_loop_comfort():
    assert loop_comfort("climate.a", 20.0, {"climate.a": 18.0}) == 18.0
    assert loop_comfort("climate.b", 20.0, {"climate.a": 18.0}) == 20.0
    assert loop_comfort("climate.b", None, None) is None


def test_absolute_humidity():
    assert calc.absolute_humidity(20.0, 50.0) == pytest.approx(8.6, abs=0.1)
    assert calc.absolute_humidity(0.0, 100.0) == pytest.approx(4.85, abs=0.1)
    assert calc.absolute_humidity(None, 50.0) is None


def test_ventilation_cold_wet_air_still_dries():
    # 90 % at 5 °C outside is only ~37 % once warmed to 20 °C.
    v = calc.ventilation_effect(20.0, 60.0, 5.0, 90.0)
    assert v["verdict"] == "dries"
    assert v["after"] == pytest.approx(37, abs=2)


def test_ventilation_warm_humid_air_makes_it_wetter():
    v = calc.ventilation_effect(20.0, 50.0, 24.0, 80.0)
    assert v["verdict"] == "wetter"
    assert calc.ventilation_effect(20.0, 50.0, 20.0, 52.0)["verdict"] == "neutral"
    assert calc.ventilation_effect(20.0, None, 5.0, 90.0) is None


def test_versions_match():
    """manifest.json, const.VERSION and the panel must name the same version."""
    import json
    import re

    from .conftest import PACKAGE

    manifest = json.loads((PACKAGE / "manifest.json").read_text())["version"]
    const = re.search(r'^VERSION: Final = "([^"]+)"', (PACKAGE / "const.py").read_text(), re.M)[1]
    panel = re.search(r'const PANEL_VERSION = "([^"]+)"', (PACKAGE / "frontend" / "ha-climate-panel.js").read_text())[1]
    assert manifest == const == panel
