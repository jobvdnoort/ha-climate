"""HA Climate is the boss: setpoints changed elsewhere are reverted (or kept) and reported."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_mock_service,
)

from homeassistant.components.persistent_notification import (
    _async_get_or_create_notifications,
)
from homeassistant.util import dt as dt_util

DOMAIN = "ha_climate"
ROOM = {
    "id": "r1",
    "name": "Kinderkamer",
    "climates": ["climate.kinder"],
    "use_global_night": True,
    "day_temp": 19.0,
}


def _thermostat(hass, temperature: float) -> None:
    hass.states.async_set(
        "climate.kinder", "heat",
        {"temperature": temperature, "current_temperature": 17.5, "hvac_action": "idle",
         "min_temp": 7, "max_temp": 28, "friendly_name": "Kinderkamer"},
    )


async def _setup(hass, **options):
    hass.states.async_set(
        "sensor.outside", "5.0",
        {"device_class": "temperature", "unit_of_measurement": "°C", "state_class": "measurement"},
    )
    hass.states.async_set(
        "sensor.gas", "1000.0",
        {"device_class": "gas", "unit_of_measurement": "m³", "state_class": "total_increasing"},
    )
    entry = MockConfigEntry(
        domain=DOMAIN, version=1, minor_version=3,
        data={"outdoor_sensor": "sensor.outside", "gas_sensor": "sensor.gas", "heating_limit": 18.0},
        options={"rooms": [dict(ROOM)], "night_start": "21:00:00", "night_end": "06:00:00",
                 "night_offset": -1.5, **options},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _noon():
    return dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0)


@pytest.mark.usefixtures("recorder_mock")
async def test_change_elsewhere_is_reverted_and_reported(hass, ha_climate_enabled) -> None:
    """A reset to 15 °C (e.g. an ETS download) is set back to the comfort temperature."""
    _thermostat(hass, 19.0)
    calls = async_mock_service(hass, "climate", "set_temperature")
    events = async_capture_events(hass, "ha_climate_manual_change")
    entry = await _setup(hass)
    coordinator = entry.runtime_data

    await coordinator._async_tick(_noon())  # noqa: SLF001
    assert calls == []  # on the right value: nothing to do

    _thermostat(hass, 15.0)
    await coordinator._async_tick(_noon() + timedelta(minutes=1))  # noqa: SLF001
    await hass.async_block_till_done()
    assert [(c.data["entity_id"], c.data["temperature"]) for c in calls] == [("climate.kinder", 19.0)]
    assert len(events) == 1
    assert events[0].data["action"] == "reverted"
    assert events[0].data["temperature"] == 15.0
    notifications = _async_get_or_create_notifications(hass)
    assert "ha_climate_manual_climate.kinder" in notifications
    assert "teruggezet naar 19,0 °C" in notifications["ha_climate_manual_climate.kinder"]["message"]

    # The thermostat follows: nothing more to do, no new notification.
    _thermostat(hass, 19.0)
    calls.clear()
    await coordinator._async_tick(_noon() + timedelta(minutes=2))  # noqa: SLF001
    assert calls == []
    assert len(events) == 1


@pytest.mark.usefixtures("recorder_mock")
async def test_night_lowers_from_comfort_not_from_a_wrong_setpoint(
    hass, ha_climate_enabled, freezer
) -> None:
    """The setback is computed from the comfort temperature and restored in the morning."""
    _thermostat(hass, 19.0)
    calls = async_mock_service(hass, "climate", "set_temperature")
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    await coordinator._async_tick(_noon())  # noqa: SLF001

    night = _noon().replace(hour=21, minute=1)
    await coordinator._async_tick(night)  # noqa: SLF001
    await hass.async_block_till_done()
    assert [c.data["temperature"] for c in calls] == [17.5]
    _thermostat(hass, 17.5)

    # Device reset during the night: back to the night value, not left on 15 °C.
    freezer.tick(timedelta(hours=2))
    calls.clear()
    _thermostat(hass, 15.0)
    await coordinator._async_tick(night + timedelta(hours=2))  # noqa: SLF001
    await hass.async_block_till_done()
    assert [c.data["temperature"] for c in calls] == [17.5]
    _thermostat(hass, 17.5)

    # Morning: the comfort temperature comes back.
    calls.clear()
    await coordinator._async_tick(night.replace(hour=6, minute=1) + timedelta(days=1))  # noqa: SLF001
    await hass.async_block_till_done()
    assert [c.data["temperature"] for c in calls] == [19.0]


@pytest.mark.usefixtures("recorder_mock")
async def test_temporary_mode_keeps_until_next_switching_moment(hass, ha_climate_enabled) -> None:
    """With "temporary" a change elsewhere holds until the schedule switches."""
    _thermostat(hass, 19.0)
    calls = async_mock_service(hass, "climate", "set_temperature")
    events = async_capture_events(hass, "ha_climate_manual_change")
    entry = await _setup(hass, manual_changes="temporary")
    coordinator = entry.runtime_data
    room = coordinator.rooms[0]
    await coordinator._async_tick(_noon())  # noqa: SLF001

    _thermostat(hass, 21.0)
    await coordinator._async_tick(_noon() + timedelta(minutes=1))  # noqa: SLF001
    assert calls == []
    assert events[0].data["action"] == "kept"
    assert coordinator.override(room, "climate.kinder")["target"] == 21.0
    assert coordinator.desired_target(room, "climate.kinder") == 21.0

    # The night starts: lowered from the comfort temperature, the override is gone.
    await coordinator._async_tick(_noon().replace(hour=21, minute=1))  # noqa: SLF001
    await hass.async_block_till_done()
    assert [c.data["temperature"] for c in calls] == [17.5]
    assert coordinator.override(room, "climate.kinder") is None


@pytest.mark.usefixtures("recorder_mock")
async def test_doel_nu_holds_and_automatic_resyncs(hass, ha_climate_enabled, hass_ws_client) -> None:
    """Doel nu is temporary; choosing a presence mode puts everything back on the schedule."""
    _thermostat(hass, 19.0)
    calls = async_mock_service(hass, "climate", "set_temperature")
    events = async_capture_events(hass, "ha_climate_manual_change")
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "ha_climate/room/set_temperature", "room_id": "r1", "temperature": 21.0}
    )
    assert (await client.receive_json())["success"]
    _thermostat(hass, 21.0)
    calls.clear()

    await coordinator._async_tick(_noon())  # noqa: SLF001
    assert calls == []  # HA Climate's own change is not reverted
    assert events == []

    await client.send_json_auto_id({"type": "ha_climate/state"})
    state = (await client.receive_json())["result"]
    room = state["rooms"][0]
    assert room["overridden"] is True
    assert room["loops"][0]["override"]["target"] == 21.0
    assert state["settings"]["manual_changes"] == "revert"

    # "Thuis" (or Automatisch): silently back to the comfort temperature.
    await client.send_json_auto_id({"type": "ha_climate/presence/set", "mode": "home"})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert [c.data["temperature"] for c in calls] == [19.0]
    assert events == []
    assert coordinator.override(coordinator.rooms[0], "climate.kinder") is None


@pytest.mark.usefixtures("recorder_mock")
async def test_resume_and_ignore(hass, ha_climate_enabled, hass_ws_client) -> None:
    """"Terug naar schema" drops a temporary value; "ignore" leaves thermostats alone."""
    _thermostat(hass, 19.0)
    calls = async_mock_service(hass, "climate", "set_temperature")
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "ha_climate/room/set_temperature", "room_id": "r1", "temperature": 20.5}
    )
    assert (await client.receive_json())["success"]
    _thermostat(hass, 20.5)
    calls.clear()
    await client.send_json_auto_id({"type": "ha_climate/room/resume", "room_id": "r1"})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert [c.data["temperature"] for c in calls] == [19.0]

    await client.send_json_auto_id(
        {"type": "ha_climate/settings/save", "settings": {"manual_changes": "ignore"}}
    )
    assert (await client.receive_json())["success"]
    coordinator = entry.runtime_data
    assert not coordinator.guarding
    _thermostat(hass, 15.0)
    calls.clear()
    await coordinator._async_tick(_noon())  # noqa: SLF001
    assert calls == []
