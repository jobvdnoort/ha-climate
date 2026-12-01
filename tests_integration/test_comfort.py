"""Comfort temperatures per room/thermostat, shifting all rooms and room traces."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

DOMAIN = "ha_climate"

ROOMS = [
    {"id": "r1", "name": "Woonkamer", "climates": ["climate.loop1", "climate.loop2"], "use_global_night": True},
    {"id": "r2", "name": "Slaapkamer", "climates": ["climate.bed"], "use_global_night": True, "day_temp": 19.0},
]


def _states(hass) -> None:
    hass.states.async_set(
        "sensor.outside", "5.0",
        {"device_class": "temperature", "unit_of_measurement": "°C", "state_class": "measurement"},
    )
    hass.states.async_set(
        "sensor.gas", "1000.0",
        {"device_class": "gas", "unit_of_measurement": "m³", "state_class": "total_increasing"},
    )
    for entity_id, temp in (("climate.loop1", 20.0), ("climate.loop2", 21.0), ("climate.bed", 19.0)):
        hass.states.async_set(
            entity_id, "heat",
            {"temperature": temp, "current_temperature": 19.5, "hvac_action": "idle",
             "current_humidity": 55, "min_temp": 5, "max_temp": 28},
        )


@pytest.mark.usefixtures("recorder_mock")
async def test_comfort_set_and_shift(hass, ha_climate_enabled, hass_ws_client) -> None:
    _states(hass)
    calls = async_mock_service(hass, "climate", "set_temperature")
    entry = MockConfigEntry(
        domain=DOMAIN, version=1, minor_version=3,
        data={"outdoor_sensor": "sensor.outside", "gas_sensor": "sensor.gas", "heating_limit": 18.0},
        options={"rooms": [dict(r) for r in ROOMS], "night_start": "22:00:00",
                 "night_end": "06:30:00", "night_offset": -2.0},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    # No setback during the test, whatever the time of day.
    await client.send_json_auto_id({"type": "ha_climate/master/set", "enabled": False})
    assert (await client.receive_json())["success"]

    # Humidity comes from the thermostats; dew point and wall estimate are derived.
    await client.send_json_auto_id({"type": "ha_climate/state"})
    room = (await client.receive_json())["result"]["rooms"][0]
    assert room["humidity"] == 55
    assert room["humidity_info"]["dew_point"] == pytest.approx(10.2, abs=0.2)
    assert room["humidity_info"]["status"] in ("ok", "risk", "mold")
    assert room["humidity_info"]["ventilation"] is None  # no outdoor humidity sensor yet

    # Outdoor humidity sensor: ventilation advice per room.
    hass.states.async_set("sensor.outside_rh", "90", {"device_class": "humidity", "unit_of_measurement": "%"})
    await client.send_json_auto_id(
        {"type": "ha_climate/settings/save", "settings": {"outdoor_humidity_sensor": "sensor.outside_rh"}}
    )
    assert (await client.receive_json())["success"]
    await client.send_json_auto_id({"type": "ha_climate/state"})
    result = (await client.receive_json())["result"]
    assert result["outdoor_humidity"] == 90
    assert result["settings"]["outdoor_humidity_sensor"] == "sensor.outside_rh"
    assert result["rooms"][0]["humidity_info"]["ventilation"]["verdict"] == "dries"

    # Own comfort temperature for one thermostat.
    calls.clear()
    await client.send_json_auto_id(
        {"type": "ha_climate/comfort/set", "room_id": "r1", "loop_temps": {"climate.loop2": 21.5}}
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    await hass.async_block_till_done()
    assert {c.data["entity_id"]: c.data["temperature"] for c in calls} == {"climate.loop2": 21.5}
    room = entry.runtime_data.room("r1")
    assert room["loop_temps"] == {"climate.loop2": 21.5}

    # A thermostat outside the room is refused.
    await client.send_json_auto_id(
        {"type": "ha_climate/comfort/set", "room_id": "r1", "loop_temps": {"climate.bed": 18}}
    )
    assert not (await client.receive_json())["success"]

    # Everything 0.5 °C lower: r1 gets a day temperature (its thermostat value − 0.5,
    # loop1 is the only one following the room) and its own loop shifts too; r2 shifts.
    hass.states.async_set("climate.loop2", "heat", {"temperature": 21.5, "current_temperature": 19.5, "hvac_action": "idle"})
    calls.clear()
    await client.send_json_auto_id({"type": "ha_climate/comfort/shift", "delta": -0.5})
    msg = await client.receive_json()
    assert msg["success"], msg
    assert sorted(msg["result"]["rooms"]) == ["r1", "r2"]
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert coordinator.room("r2")["day_temp"] == 18.5
    assert coordinator.room("r1")["loop_temps"] == {"climate.loop2": 21.0}
    assert coordinator.room("r1")["day_temp"] is not None
    set_to = {c.data["entity_id"]: c.data["temperature"] for c in calls}
    assert set_to["climate.bed"] == 18.5
    assert set_to["climate.loop2"] == 21.0

    # Removing the own value makes the thermostat follow the room again.
    await client.send_json_auto_id(
        {"type": "ha_climate/comfort/set", "room_id": "r1", "loop_temps": {"climate.loop2": None}}
    )
    assert (await client.receive_json())["success"]
    assert "loop_temps" not in entry.runtime_data.room("r1")

    # Night temperature must stay below every comfort temperature.
    await client.send_json_auto_id(
        {"type": "ha_climate/room/save", "room": {"id": "r2", "night_temp": 18.0}}
    )
    assert (await client.receive_json())["success"]
    await client.send_json_auto_id({"type": "ha_climate/comfort/set", "room_id": "r2", "day_temp": 17.5})
    assert not (await client.receive_json())["success"]

    # Room traces (empty recorder history is fine).
    await client.send_json_auto_id({"type": "ha_climate/room/trace", "hours": 6})
    msg = await client.receive_json()
    assert msg["success"], msg
    assert set(msg["result"]["rooms"]) == {"r1", "r2"}
    assert msg["result"]["step_minutes"] == 5
