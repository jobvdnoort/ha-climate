"""Comfort changes and presence days from the event log end up in the setting periods."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from pytest_homeassistant_custom_component.common import async_mock_service
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from homeassistant.util import dt as dt_util

from .test_control import ROOM, _states
from .test_history import _import

DOMAIN = "ha_climate"


@pytest.mark.usefixtures("recorder_mock")
async def test_old_history_is_rebuilt_from_events(hass, ha_climate_enabled, hass_ws_client) -> None:
    """Periods stored by an older version are split at a comfort change; partly home days apart."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    _states(hass)
    async_mock_service(hass, "climate", "set_temperature")
    _import(hass, temp_days=30, gas_days=30)
    await async_wait_recording_done(hass)
    entry = MockConfigEntry(
        domain=DOMAIN, version=1, minor_version=3,
        data={"outdoor_sensor": "sensor.outside", "gas_sensor": "sensor.gas", "heating_limit": 18.0},
        options={"rooms": [{**ROOM, "day_temp": 19.5}], "night_start": "22:00:00",
                 "night_end": "06:30:00", "night_offset": -2.0},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    await coordinator.async_recalculate()
    client = await hass_ws_client(hass)
    today = dt_util.now().date()
    start = today - timedelta(days=10)
    await client.send_json_auto_id(
        {"type": "ha_climate/settings/save", "settings": {"savings_start": start.isoformat()}}
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    await coordinator.async_recalculate_baseline()

    def local(day, hour):
        return dt_util.as_local(
            datetime.combine(day, time(hour), dt_util.get_default_time_zone())
        ).isoformat()

    # What an older version stored: one period without comfort, and only events.
    history = coordinator._history  # noqa: SLF001
    period = history["periods"][-1]
    old_key = {k: v for k, v in period["key"].items() if k != "comfort"}
    history["periods"] = [{"start": start.isoformat(), "key": old_key, "text": "oud", "settings": {}}]
    history.pop("presence_minutes", None)
    history.pop("periods_backup", None)
    history["events"] += [
        {"ts": local(today - timedelta(days=4), 9), "type": "settings", "room": None,
         "text": "Comforttemperatuur −0,5 °C (1 kamer)"},
        {"ts": local(today - timedelta(days=2), 8), "type": "settings", "room": None,
         "text": "Deels thuis ingeschakeld"},
    ]
    await coordinator._history_store.async_save(history)  # noqa: SLF001

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    history = coordinator._history  # noqa: SLF001
    assert history["periods_backup"][0]["text"] == "oud"  # nothing is lost

    periods = coordinator.setting_periods()
    assert [p["start"] for p in periods] == [
        start.isoformat(), (today - timedelta(days=4)).isoformat()
    ]
    assert periods[0]["text"] == "Nachtverlaging -2,0 °C, 22:00–06:30 · comfort 20,0 °C"
    assert periods[0]["days"] == 6
    assert periods[1]["text"] == "Nachtverlaging -2,0 °C, 22:00–06:30 · comfort 19,5 °C"
    assert periods[1]["current"] is True
    # 4 full days, one of them partly home: measured apart.
    assert periods[1]["days"] == 3
    assert periods[1]["presence_days"] == {"partial": 1}
    presence = coordinator.presence_periods()
    assert presence[0]["mode"] == "partial"
    assert presence[0]["dates"] == [(today - timedelta(days=2)).isoformat()]
    assert presence[0]["days"] == 1

    # The migration runs once: reloading keeps the same periods.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert [p["start"] for p in entry.runtime_data.setting_periods()] == [p["start"] for p in periods]

    # A new comfort change starts a new period and is shown in the state.
    await client.send_json_auto_id({"type": "ha_climate/comfort/shift", "delta": -0.5})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    stored = coordinator._history["periods"]  # noqa: SLF001
    assert stored[-1]["text"].endswith("comfort 19,0 °C")
    assert len(stored) == 3

    # Partly home by hand is counted per minute from now on.
    await client.send_json_auto_id({"type": "ha_climate/presence/set", "mode": "partial"})
    msg = await client.receive_json()
    assert msg["success"], msg
    coordinator._track_presence_minute(dt_util.now())  # noqa: SLF001
    assert coordinator._history["presence_minutes"][today.isoformat()]["partial"] >= 1  # noqa: SLF001

    await client.send_json_auto_id({"type": "ha_climate/state"})
    state = (await client.receive_json())["result"]
    assert state["presence_periods"][0]["mode"] == "partial"
