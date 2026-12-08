"""Away / vacation and airco control per room."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from homeassistant.util import dt as dt_util

DOMAIN = "ha_climate"

ROOMS = [
    {"id": "r1", "name": "Woonkamer", "climates": ["climate.loop1"], "use_global_night": True,
     "partial_offset": -1.0},
    {"id": "r2", "name": "Zolder", "climates": [], "aircos": ["climate.zolder"],
     "airco_mode": "presence", "occupancy_sensors": ["binary_sensor.zolder_motion"],
     "occupancy_timeout": 30, "airco_boost": 2, "day_temp": 20.0},
    {"id": "r3", "name": "Kantoor", "climates": [], "aircos": ["climate.kantoor"]},
]


def _states(hass) -> None:
    hass.states.async_set("sensor.outside", "5.0", {"device_class": "temperature", "unit_of_measurement": "°C", "state_class": "measurement"})
    hass.states.async_set("sensor.gas", "1000.0", {"device_class": "gas", "unit_of_measurement": "m³", "state_class": "total_increasing"})
    hass.states.async_set("climate.loop1", "heat", {"temperature": 21.0, "current_temperature": 20.5, "hvac_action": "idle", "min_temp": 5})
    for airco in ("climate.zolder", "climate.kantoor"):
        hass.states.async_set(airco, "off", {"temperature": 19.0, "current_temperature": 17.0, "hvac_action": "off", "hvac_modes": ["off", "heat", "cool"]})
    hass.states.async_set("binary_sensor.zolder_motion", "off")
    hass.states.async_set("person.a", "home")
    hass.states.async_set("person.b", "home")


async def _setup(hass, away_return: str = ""):
    entry = MockConfigEntry(
        domain=DOMAIN, version=1, minor_version=3,
        data={"outdoor_sensor": "sensor.outside", "gas_sensor": "sensor.gas", "heating_limit": 18.0},
        options={"rooms": [dict(r) for r in ROOMS], "night_start": "22:00:00", "night_end": "06:30:00",
                 "night_offset": -2.0, "away_entities": ["person.a", "person.b"], "away_delay": 60,
                 "away_offset": -3.0, "vacation_temp": 15.0, "away_return": away_return},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("recorder_mock")
async def test_away_after_delay_and_vacation(hass, ha_climate_enabled, hass_ws_client) -> None:
    _states(hass)
    temps = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_hvac_mode")
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "ha_climate/master/set", "enabled": False})
    assert (await client.receive_json())["success"]
    now = dt_util.now()

    def set_loop(temp):
        hass.states.async_set("climate.loop1", "heat", {"temperature": temp, "current_temperature": 20.5, "hvac_action": "idle", "min_temp": 5})

    # One person leaves: automatically that is still just "home".
    hass.states.async_set("person.a", "not_home")
    temps.clear()
    await coordinator._async_tick(now + timedelta(minutes=120))  # noqa: SLF001
    assert coordinator.presence(now + timedelta(minutes=120))["mode"] == "home"
    assert temps == []

    # "Deels thuis" by hand: the living room may be 1 °C cooler.
    await client.send_json_auto_id({"type": "ha_climate/presence/set", "mode": "partial"})
    msg = await client.receive_json()
    assert msg["success"], msg
    assert msg["result"]["mode"] == "partial"
    assert msg["result"]["until"] is not None  # ends at midnight at the latest
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.loop1": 20.0}
    assert coordinator.room_status(coordinator.room("r1")) == "partial"
    set_loop(20.0)

    # I go for a run: still partly home during the delay, then away (21 − 3).
    hass.states.async_set("person.b", "not_home")
    presence = coordinator.presence(dt_util.now() + timedelta(minutes=30))
    assert presence["mode"] == "partial" and presence["away_at"] is not None
    temps.clear()
    await coordinator._async_tick(dt_util.now() + timedelta(minutes=61))  # noqa: SLF001
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.loop1": 18.0}
    assert coordinator.room_status(coordinator.room("r1")) == "away"
    set_loop(18.0)

    # Back from the run: partly home again.
    hass.states.async_set("person.b", "home")
    temps.clear()
    await coordinator._async_tick(dt_util.now())  # noqa: SLF001
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.loop1": 20.0}
    set_loop(20.0)

    # The partner comes home: partly home ends by itself, back to comfort.
    hass.states.async_set("person.a", "home")
    temps.clear()
    await coordinator._async_tick(dt_util.now())  # noqa: SLF001
    assert coordinator.presence()["mode"] == "home"
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.loop1": 21.0}
    set_loop(21.0)

    # Both gone: away only after the delay; an unavailable tracker counts as home.
    hass.states.async_set("person.a", "not_home")
    hass.states.async_set("person.b", "not_home")
    coordinator._left_at.clear()  # noqa: SLF001
    presence = coordinator.presence(dt_util.now() + timedelta(minutes=30))
    assert presence["mode"] == "home" and presence["away_at"] is not None
    assert coordinator.presence(dt_util.now() + timedelta(minutes=61))["mode"] == "away"
    hass.states.async_set("person.b", "unavailable")
    assert coordinator.presence(dt_util.now() + timedelta(minutes=61))["mode"] == "home"

    # Vacation by hand: 15 °C.
    hass.states.async_set("climate.loop1", "heat", {"temperature": 21.0, "current_temperature": 20.5, "hvac_action": "idle", "min_temp": 5})
    temps.clear()
    until = (dt_util.now() + timedelta(days=7)).isoformat()
    await client.send_json_auto_id({"type": "ha_climate/presence/set", "mode": "vacation", "until": until})
    msg = await client.receive_json()
    assert msg["success"], msg
    assert msg["result"]["mode"] == "vacation"
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.loop1": 15.0}
    # Vacation needs an end; a past moment is refused.
    await client.send_json_auto_id({"type": "ha_climate/presence/set", "mode": "vacation"})
    assert not (await client.receive_json())["success"]
    await client.send_json_auto_id({"type": "ha_climate/presence/set", "mode": "auto"})
    assert (await client.receive_json())["success"]


@pytest.mark.usefixtures("recorder_mock")
async def test_away_warms_up_for_return_time(hass, ha_climate_enabled, hass_ws_client) -> None:
    """Everybody away for the day: warm again by the usual return time."""
    _states(hass)
    temps = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_hvac_mode")
    start = dt_util.now()
    back = (start + timedelta(hours=8)).replace(second=0, microsecond=0)
    entry = await _setup(hass, back.strftime("%H:%M:%S"))
    coordinator = entry.runtime_data
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "ha_climate/master/set", "enabled": False})
    assert (await client.receive_json())["success"]
    room = coordinator.room("r1")

    hass.states.async_set("person.a", "not_home")
    hass.states.async_set("person.b", "not_home")
    left = dt_util.as_local(hass.states.get("person.b").last_changed)
    presence = coordinator.presence(left + timedelta(minutes=61))
    assert presence["mode"] == "away"
    assert dt_util.parse_datetime(presence["return_at"]) == back

    # During the day: lowered (21 − 3).
    temps.clear()
    await coordinator._async_tick(left + timedelta(minutes=61))  # noqa: SLF001
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.loop1": 18.0}
    hass.states.async_set("climate.loop1", "heat", {"temperature": 18.0, "current_temperature": 18.5, "hvac_action": "idle", "min_temp": 5})

    # Early enough before the return time: back to comfort, shown as preheating.
    lead = coordinator.preheat_plan(room).lead
    temps.clear()
    await coordinator._async_tick(back - lead - timedelta(minutes=5))  # noqa: SLF001
    assert temps == []
    await coordinator._async_tick(back - lead + timedelta(minutes=1))  # noqa: SLF001
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.loop1": 21.0}
    hass.states.async_set("climate.loop1", "heat", {"temperature": 21.0, "current_temperature": 20.9, "hvac_action": "heating", "min_temp": 5})

    # Warmer now (a shorter lead), still nobody home: it keeps warming up.
    temps.clear()
    await coordinator._async_tick(back - lead + timedelta(minutes=2))  # noqa: SLF001
    assert temps == []

    # Leaving in the evening: lowered again, warm the next day at the return time.
    presence = coordinator._with_return(  # noqa: SLF001
        {"mode": "away", "since": (back + timedelta(hours=2)).isoformat()}
    )
    assert dt_util.parse_datetime(presence["return_at"]) == back + timedelta(days=1)


@pytest.mark.usefixtures("recorder_mock")
async def test_airco_presence_room(hass, ha_climate_enabled, hass_ws_client) -> None:
    _states(hass)
    async_mock_service(hass, "climate", "set_temperature")
    modes = async_mock_service(hass, "climate", "set_hvac_mode")
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    client = await hass_ws_client(hass)

    # Airco-only rooms are allowed and show the airco temperature.
    await client.send_json_auto_id({"type": "ha_climate/state"})
    rooms = {r["id"]: r for r in (await client.receive_json())["result"]["rooms"]}
    assert rooms["r2"]["current_temperature"] == 17.0
    assert rooms["r2"]["airco_control"]["mode"] == "presence"
    assert rooms["r3"]["airco_control"]["mode"] == "manual"

    # Motion: the airco heats to the comfort temperature.
    modes.clear()
    hass.states.async_set("binary_sensor.zolder_motion", "on")
    await coordinator._async_tick(dt_util.now())  # noqa: SLF001
    assert [(c.data["entity_id"], c.data["hvac_mode"]) for c in modes] == [("climate.zolder", "heat")]

    # Nobody for longer than the timeout: off.
    hass.states.async_set("climate.zolder", "heat", {"temperature": 20.0, "current_temperature": 19.0, "hvac_action": "heating", "hvac_modes": ["off", "heat", "cool"]})
    hass.states.async_set("binary_sensor.zolder_motion", "off")
    modes.clear()
    await coordinator._async_tick(dt_util.now() + timedelta(minutes=31))  # noqa: SLF001
    assert [(c.data["entity_id"], c.data["hvac_mode"]) for c in modes] == [("climate.zolder", "off")]

    # "Ik ben er" without motion: on for the chosen hours, then off.
    hass.states.async_set("climate.zolder", "off", {"temperature": 20.0, "current_temperature": 18.0, "hvac_action": "off", "hvac_modes": ["off", "heat", "cool"]})
    modes.clear()
    await client.send_json_auto_id({"type": "ha_climate/airco/presence", "room_id": "r2", "hours": 1})
    msg = await client.receive_json()
    assert msg["success"], msg
    assert msg["result"]["until"] is not None
    assert [c.data["hvac_mode"] for c in modes] == ["heat"]

    # A manual-mode airco (Kantoor) switched on by hand is turned off when everyone leaves.
    hass.states.async_set("climate.kantoor", "heat", {"temperature": 21.0, "current_temperature": 19.0, "hvac_action": "heating", "hvac_modes": ["off", "heat"]})
    await client.send_json_auto_id({"type": "ha_climate/presence/set", "mode": "away"})
    assert (await client.receive_json())["success"]
    assert ("climate.kantoor", "off") in [(c.data["entity_id"], c.data["hvac_mode"]) for c in modes]
