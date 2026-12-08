"""WebSocket API used by the HA Climate sidebar panel."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import date
import logging
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .calculations import parse_periods, parse_time, shift_comfort
from .const import (
    CONF_PERIODS,
    MAX_PERIODS,
    BOILER_BINARY_KEYS,
    BOILER_KEYS,
    CONF_BASELINE_DAYS,
    CONF_COMFORT_TIME,
    CONF_DAY_TEMP,
    CONF_LOOP_TEMPS,
    CONF_ROOM_HUMIDITY,
    CONF_OUTDOOR_HUMIDITY,
    TRACE_MAX_HOURS,
    VERSION,
    AIRCO_MODES,
    CONF_AIRCO_BOOST,
    CONF_AIRCO_MODE,
    CONF_AWAY_AIRCOS_OFF,
    CONF_MANUAL_CHANGES,
    DEFAULT_MANUAL_CHANGES,
    MANUAL_CHANGE_MODES,
    CONF_AWAY_DELAY,
    CONF_AWAY_ENTITIES,
    CONF_AWAY_OFFSET,
    CONF_AWAY_RETURN,
    CONF_OCCUPANCY_TIMEOUT,
    CONF_ROOM_OCCUPANCY,
    CONF_PARTIAL_OFFSET,
    CONF_VACATION_TEMP,
    DEFAULT_AWAY_DELAY,
    DEFAULT_AWAY_OFFSET,
    DEFAULT_AWAY_RETURN,
    DEFAULT_VACATION_TEMP,
    CONF_FIREPLACE_CLIMATE,
    CONF_FIREPLACE_TEMP_SENSOR,
    CONF_FIREPLACE_THRESHOLD,
    CONF_GAS_PRICE,
    CONF_GAS_FIXED_COSTS,
    CONF_DD_INDOOR_CORRECTION,
    CONF_DD_REFERENCE_TEMP,
    CONF_GAS_FIXED_COSTS_UNIT,
    CONF_GAS_PRICE_ENTITY,
    CONF_GAS_SENSOR,
    CONF_HEATING_LIMIT,
    CONF_NIGHT_END,
    CONF_NIGHT_OFFSET,
    CONF_NIGHT_START,
    CONF_NIGHT_TEMP,
    CONF_OPTIMUM_START,
    CONF_OUTDOOR_SENSOR,
    CONF_ROOM_AIRCOS,
    CONF_ROOM_CLIMATES,
    CONF_ROOM_ID,
    CONF_ROOM_NAME,
    CONF_ROOM_USE_GLOBAL,
    CONF_ROOM_VALVES,
    CONF_ROOMS,
    CONF_SAVINGS_START,
    DEFAULT_BASELINE_DAYS,
    DEFAULT_DD_REFERENCE_TEMP,
    DEFAULT_COMFORT_TIME,
    DEFAULT_FIXED_COSTS_UNIT,
    DEFAULT_FIREPLACE_THRESHOLD,
    DEFAULT_GAS_PRICE,
    DEFAULT_HEATING_LIMIT,
    DEFAULT_NIGHT_END,
    DEFAULT_NIGHT_OFFSET,
    DEFAULT_NIGHT_START,
    DOMAIN,
)
from .coordinator import HaClimateConfigEntry, HaClimateCoordinator

_LOGGER = logging.getLogger(__name__)

RELOAD_TIMEOUT = 30

SETTING_KEYS = (
    CONF_OUTDOOR_SENSOR,
    CONF_AWAY_ENTITIES,
    CONF_AWAY_DELAY,
    CONF_AWAY_OFFSET,
    CONF_AWAY_RETURN,
    CONF_VACATION_TEMP,
    CONF_AWAY_AIRCOS_OFF,
    CONF_OUTDOOR_HUMIDITY,
    CONF_GAS_SENSOR,
    CONF_GAS_PRICE,
    CONF_GAS_FIXED_COSTS,
    CONF_GAS_FIXED_COSTS_UNIT,
    CONF_GAS_PRICE_ENTITY,
    CONF_HEATING_LIMIT,
    CONF_BASELINE_DAYS,
    CONF_SAVINGS_START,
    CONF_DD_INDOOR_CORRECTION,
    CONF_DD_REFERENCE_TEMP,
    CONF_NIGHT_START,
    CONF_NIGHT_END,
    CONF_NIGHT_OFFSET,
    CONF_FIREPLACE_CLIMATE,
    CONF_FIREPLACE_TEMP_SENSOR,
    CONF_FIREPLACE_THRESHOLD,
    CONF_MANUAL_CHANGES,
    *BOILER_KEYS,
)
ROOM_KEYS = (
    CONF_ROOM_NAME,
    CONF_ROOM_CLIMATES,
    CONF_ROOM_AIRCOS,
    CONF_ROOM_VALVES,
    CONF_ROOM_USE_GLOBAL,
    CONF_NIGHT_START,
    CONF_NIGHT_END,
    CONF_NIGHT_OFFSET,
    CONF_DAY_TEMP,
    CONF_NIGHT_TEMP,
    CONF_COMFORT_TIME,
    CONF_OPTIMUM_START,
    CONF_PERIODS,
    CONF_LOOP_TEMPS,
    CONF_ROOM_HUMIDITY,
    CONF_AIRCO_MODE,
    CONF_ROOM_OCCUPANCY,
    CONF_OCCUPANCY_TIMEOUT,
    CONF_AIRCO_BOOST,
    CONF_PARTIAL_OFFSET,
)


def _time(value: Any) -> str:
    """Validate a time and normalize it to HH:MM:SS."""
    try:
        return parse_time(str(value)).strftime("%H:%M:%S")
    except (TypeError, ValueError) as err:
        raise vol.Invalid(f"invalid time: {value}") from err


def _date(value: Any) -> str:
    """Validate an ISO date (YYYY-MM-DD)."""
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError as err:
        raise vol.Invalid(f"invalid date: {value}") from err


_TEMP = vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=5, max=30)))
_ENTITY = vol.Any(None, "", vol.Match(r"^[a-z0-9_]+\.[a-z0-9_]+$"))
_SENSOR = vol.Any(None, "", vol.Match(r"^sensor\.[a-z0-9_]+$"))
_BINARY = vol.Any(None, "", vol.Match(r"^binary_sensor\.[a-z0-9_]+$"))

_LOOP_TEMPS = vol.Schema({vol.Match(r"^climate\.[a-z0-9_]+$"): _TEMP})

ROOM_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_ROOM_ID): str,
        vol.Optional(CONF_ROOM_NAME): vol.All(str, vol.Strip, vol.Length(min=1, max=64)),
        vol.Optional(CONF_ROOM_CLIMATES): [vol.Match(r"^climate\.[a-z0-9_]+$")],
        vol.Optional(CONF_ROOM_AIRCOS): [vol.Match(r"^climate\.[a-z0-9_]+$")],
        vol.Optional(CONF_ROOM_VALVES): [vol.Match(r"^sensor\.[a-z0-9_]+$")],
        vol.Optional(CONF_ROOM_USE_GLOBAL): bool,
        vol.Optional(CONF_NIGHT_START): _time,
        vol.Optional(CONF_NIGHT_END): _time,
        vol.Optional(CONF_NIGHT_OFFSET): vol.All(vol.Coerce(float), vol.Range(min=-10, max=0)),
        vol.Optional(CONF_DAY_TEMP): _TEMP,
        vol.Optional(CONF_NIGHT_TEMP): _TEMP,
        vol.Optional(CONF_LOOP_TEMPS): _LOOP_TEMPS,
        vol.Optional(CONF_ROOM_HUMIDITY): [vol.Match(r"^sensor\.[a-z0-9_]+$")],
        vol.Optional(CONF_AIRCO_MODE): vol.In(AIRCO_MODES),
        vol.Optional(CONF_PARTIAL_OFFSET): vol.All(vol.Coerce(float), vol.Range(min=-5, max=0)),
        vol.Optional(CONF_ROOM_OCCUPANCY): [vol.Match(r"^(binary_sensor|input_boolean)\.[a-z0-9_]+$")],
        vol.Optional(CONF_OCCUPANCY_TIMEOUT): vol.All(vol.Coerce(int), vol.Range(min=1, max=720)),
        vol.Optional(CONF_AIRCO_BOOST): vol.All(vol.Coerce(float), vol.Range(min=0.25, max=24)),
        vol.Optional(CONF_COMFORT_TIME): _time,
        vol.Optional(CONF_OPTIMUM_START): bool,
        vol.Optional(CONF_PERIODS): vol.All(
            [vol.Schema({vol.Required("start"): _time, vol.Required("end"): _time})],
            vol.Length(max=MAX_PERIODS),
        ),
    }
)

SETTINGS_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_OUTDOOR_SENSOR): vol.Match(r"^sensor\.[a-z0-9_]+$"),
        vol.Optional(CONF_OUTDOOR_HUMIDITY): _SENSOR,
        vol.Optional(CONF_AWAY_ENTITIES): [
            vol.Match(r"^(person|device_tracker|binary_sensor|input_boolean|group)\.[a-z0-9_]+$")
        ],
        vol.Optional(CONF_AWAY_DELAY): vol.All(vol.Coerce(int), vol.Range(min=0, max=1440)),
        vol.Optional(CONF_AWAY_OFFSET): vol.All(vol.Coerce(float), vol.Range(min=-10, max=0)),
        vol.Optional(CONF_VACATION_TEMP): vol.All(vol.Coerce(float), vol.Range(min=5, max=25)),
        vol.Optional(CONF_AWAY_RETURN): vol.Any("", _time),
        vol.Optional(CONF_AWAY_AIRCOS_OFF): bool,
        vol.Optional(CONF_MANUAL_CHANGES): vol.In(MANUAL_CHANGE_MODES),
        vol.Optional(CONF_GAS_SENSOR): vol.Match(r"^sensor\.[a-z0-9_]+$"),
        vol.Optional(CONF_GAS_PRICE): vol.Any(
            None, vol.All(vol.Coerce(float), vol.Range(min=0, max=10))
        ),
        vol.Optional(CONF_GAS_PRICE_ENTITY): _ENTITY,
        vol.Optional(CONF_HEATING_LIMIT): vol.All(vol.Coerce(float), vol.Range(min=10, max=25)),
        vol.Optional(CONF_BASELINE_DAYS): vol.All(vol.Coerce(int), vol.Range(min=0, max=3650)),
        vol.Optional(CONF_GAS_FIXED_COSTS): vol.Any(
            None, vol.All(vol.Coerce(float), vol.Range(min=0, max=500))
        ),
        vol.Optional(CONF_GAS_FIXED_COSTS_UNIT): vol.In(["month", "day"]),
        vol.Optional(CONF_SAVINGS_START): vol.Any(None, "", _date),
        vol.Optional(CONF_DD_INDOOR_CORRECTION): bool,
        vol.Optional(CONF_DD_REFERENCE_TEMP): vol.All(
            vol.Coerce(float), vol.Range(min=15, max=25)
        ),
        vol.Optional(CONF_NIGHT_START): _time,
        vol.Optional(CONF_NIGHT_END): _time,
        vol.Optional(CONF_NIGHT_OFFSET): vol.All(vol.Coerce(float), vol.Range(min=-10, max=0)),
        vol.Optional(CONF_FIREPLACE_CLIMATE): _ENTITY,
        vol.Optional(CONF_FIREPLACE_TEMP_SENSOR): _ENTITY,
        vol.Optional(CONF_FIREPLACE_THRESHOLD): vol.All(
            vol.Coerce(float), vol.Range(min=0.1, max=5)
        ),
        **{
            vol.Optional(key): _BINARY if key in BOILER_BINARY_KEYS else _SENSOR
            for key in BOILER_KEYS
        },
    }
)


@callback
def async_register_websocket_api(hass: HomeAssistant) -> None:
    """Register all commands."""
    for command in (
        ws_state,
        ws_export,
        ws_set_room_temperature,
        ws_airco,
        ws_advice,
        ws_fireplace_clear,
        ws_history,
        ws_boiler_trace,
        ws_hourly,
        ws_save_room,
        ws_delete_room,
        ws_save_settings,
        ws_set_master,
        ws_set_room_enabled,
        ws_reset_model,
        ws_recalculate_baseline,
        ws_room_trace,
        ws_comfort_set,
        ws_comfort_shift,
        ws_presence,
        ws_airco_presence,
        ws_resume_schedule,
    ):
        websocket_api.async_register_command(hass, command)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _entry(hass: HomeAssistant, entry_id: str | None) -> HaClimateConfigEntry | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED and entry_id in (None, entry.entry_id):
            return entry
    return None


def _with_entry(func):
    """Resolve the config entry or send an error."""

    async def wrapper(hass, connection, msg):
        entry = _entry(hass, msg.get("entry_id"))
        if entry is None:
            connection.send_error(msg["id"], "not_found", "HA Climate is not loaded")
            return
        await func(hass, connection, msg, entry)

    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    return wrapper


async def _async_update_options(
    hass: HomeAssistant, entry: HaClimateConfigEntry, options: dict[str, Any]
) -> HaClimateCoordinator:
    """Store new options and wait until the entry has been reloaded."""
    old = entry.runtime_data
    if not hass.config_entries.async_update_entry(entry, options=options):
        # Nothing changed, so there is no reload to wait for.
        return old
    async with asyncio.timeout(RELOAD_TIMEOUT):
        while not (
            entry.state is ConfigEntryState.LOADED
            and getattr(entry, "runtime_data", None) is not old
        ):
            await asyncio.sleep(0.05)
    return entry.runtime_data


def _round(value: float | None, digits: int = 3) -> float | None:
    return round(value, digits) if value is not None else None


def _room_payload(coordinator: HaClimateCoordinator, room: dict[str, Any]) -> dict[str, Any]:
    room_id = room[CONF_ROOM_ID]
    schedule = coordinator.schedule(room)
    measured = coordinator.room_measurements(room)
    estimate = coordinator.model(room_id).estimate
    outside = coordinator.outdoor_temperature()
    inside = measured["current_temperature"]
    delta_t = inside - outside if inside is not None and outside is not None else None
    next_start = coordinator.next_heating_start(room)
    plan = coordinator.preheat_plan(room)
    humidity = coordinator.humidity_info(room, measured)
    guarding = coordinator.guarding
    for loop in measured["loops"]:
        loop["comfort"] = _round(schedule.comfort_for(loop["entity_id"]), 2)
        loop["own_comfort"] = schedule.loop_temps.get(loop["entity_id"])
        override = coordinator.override(room, loop["entity_id"]) if guarding else None
        loop["override"] = (
            {"target": override["target"], "by": override.get("by"), "since": override.get("since")}
            if override
            else None
        )
        loop["desired"] = _round(
            coordinator.desired_target(room, loop["entity_id"]) if guarding else None, 2
        )
    return {
        "id": room_id,
        "name": room[CONF_ROOM_NAME],
        "climates": room.get(CONF_ROOM_CLIMATES, []),
        "config": {key: room.get(key) for key in ROOM_KEYS},
        "schedule": {
            "night_start": schedule.start.strftime("%H:%M"),
            "night_end": schedule.end.strftime("%H:%M"),
            "night_offset": schedule.offset,
            "day_temp": schedule.day_temp,
            "night_temp": schedule.night_temp,
            "comfort_time": schedule.comfort_time.strftime("%H:%M"),
            "optimum_start": schedule.optimum_start,
            "periods": [
                {"start": a.strftime("%H:%M"), "end": b.strftime("%H:%M")}
                for a, b in schedule.periods
            ],
        },
        "enabled": coordinator.room_enabled(room_id),
        "overridden": any(loop["override"] for loop in measured["loops"]),
        "setback_active": coordinator.room_setback_active(room_id),
        "status": coordinator.room_status(room),
        "has_fireplace": coordinator.room_has_fireplace(room),
        "current_temperature": _round(inside, 2),
        "target_temperature": _round(measured["target_temperature"], 2),
        "comfort_temperature": _round(coordinator.comfort_temperature(room), 2),
        "heating": measured["heating"],
        "humidity": _round(humidity["humidity"], 1),
        "humidity_info": {
            "dew_point": _round(humidity["dew_point"], 1),
            "wall_temperature": _round(humidity["wall_temperature"], 1),
            "surface_humidity": _round(humidity["surface_humidity"], 0),
            "status": humidity["status"],
            "source": humidity["source"],
            "ventilation": {
                key: _round(value, 1) if isinstance(value, float) else value
                for key, value in humidity["ventilation"].items()
            }
            if humidity["ventilation"]
            else None,
        },
        "loops": measured["loops"],
        "aircos": measured["aircos"],
        "valves": measured["valves"],
        "valve": _round(measured["valve"], 1),
        "valve_max": _round(measured["valve_max"], 1),
        "airco_active": measured["airco_active"],
        "airco_control": coordinator.airco_status(room) if measured["aircos"] else None,
        "occupancy": room.get(CONF_ROOM_OCCUPANCY) or [],
        "model": {
            "cooling_coefficient": _round(estimate.cooling_coefficient, 4),
            "heating_power": _round(estimate.heating_power),
            "cooling_rate": _round(estimate.cooling_rate(delta_t)),
            "heating_rate": _round(estimate.heating_rate(delta_t)),
            "cooling_confidence": estimate.cooling_confidence,
            "heating_confidence": estimate.heating_confidence,
            "confidence": estimate.confidence,
            "observations": estimate.observations,
            "delta_t": _round(delta_t, 2),
        },
        "model_status": coordinator.model_status(room_id),
        "preheat": {
            "next_heating_start": next_start.isoformat() if next_start else None,
            "lead_minutes": round(plan.lead.total_seconds() / 60) if plan else None,
            "method": plan.method if plan else None,
        },
    }


# ---------------------------------------------------------------------------
# Read commands
# ---------------------------------------------------------------------------
@websocket_api.websocket_command(
    {vol.Required("type"): "ha_climate/state", vol.Optional("entry_id"): str}
)
@websocket_api.async_response
@_with_entry
async def ws_state(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Return everything the panel needs."""
    coordinator = entry.runtime_data
    cfg = coordinator.config
    baseline = coordinator.baseline
    detector = coordinator.fireplace
    settings = {key: cfg.get(key) for key in SETTING_KEYS}
    settings.setdefault(CONF_HEATING_LIMIT, DEFAULT_HEATING_LIMIT)
    for key, default in (
        (CONF_HEATING_LIMIT, DEFAULT_HEATING_LIMIT),
        (CONF_BASELINE_DAYS, DEFAULT_BASELINE_DAYS),
        (CONF_NIGHT_START, DEFAULT_NIGHT_START),
        (CONF_NIGHT_END, DEFAULT_NIGHT_END),
        (CONF_NIGHT_OFFSET, DEFAULT_NIGHT_OFFSET),
        (CONF_FIREPLACE_THRESHOLD, DEFAULT_FIREPLACE_THRESHOLD),
        (CONF_GAS_FIXED_COSTS, 0.0),
        (CONF_GAS_FIXED_COSTS_UNIT, DEFAULT_FIXED_COSTS_UNIT),
        (CONF_DD_INDOOR_CORRECTION, False),
        (CONF_DD_REFERENCE_TEMP, DEFAULT_DD_REFERENCE_TEMP),
        (CONF_AWAY_ENTITIES, []),
        (CONF_AWAY_DELAY, DEFAULT_AWAY_DELAY),
        (CONF_AWAY_OFFSET, DEFAULT_AWAY_OFFSET),
        (CONF_VACATION_TEMP, DEFAULT_VACATION_TEMP),
        (CONF_AWAY_RETURN, DEFAULT_AWAY_RETURN),
        (CONF_AWAY_AIRCOS_OFF, True),
        (CONF_MANUAL_CHANGES, DEFAULT_MANUAL_CHANGES),
    ):
        if settings.get(key) is None:
            settings[key] = default
    connection.send_result(
        msg["id"],
        {
            "entry_id": entry.entry_id,
            "version": VERSION,
            "is_admin": connection.user.is_admin,
            "settings": settings,
            "defaults": {
                "gas_price": DEFAULT_GAS_PRICE,
                "comfort_time": DEFAULT_COMFORT_TIME[:5],
            },
            "master": coordinator.master_enabled,
            "outdoor_temperature": coordinator.outdoor_temperature(),
            "outdoor_humidity": coordinator.outdoor_humidity(),
            "presence": coordinator.presence(),
            "energy": asdict(coordinator.data) if coordinator.data else None,
            "baseline": {
                "m3_per_degree_day": baseline.m3_per_degree_day if baseline else None,
                "days_used": baseline.days_used if baseline else 0,
                "reliable": bool(baseline and baseline.reliable),
                "excluded_fireplace": baseline.excluded_fireplace if baseline else 0,
                "excluded_setback": baseline.excluded_setback if baseline else 0,
                "excluded_warm": baseline.excluded_warm if baseline else 0,
                "excluded_invalid": baseline.excluded_invalid if baseline else 0,
                "first_day": baseline.first_day.isoformat()
                if baseline and baseline.first_day
                else None,
                "last_day": baseline.last_day.isoformat()
                if baseline and baseline.last_day
                else None,
                **coordinator.baseline_info(),
                "updated": coordinator.baseline_updated.isoformat()
                if coordinator.baseline_updated
                else None,
            },
            "fireplace": {
                "configured": coordinator.fireplace_configured,
                "active": detector.active,
                "delta_to_target": _round(detector.delta_to_target, 2),
                "rise": _round(detector.rise, 2),
                "minutes_today": coordinator.fireplace_minutes_today(),
                "recent": coordinator.fireplace_recent(),
            },
            "boiler": coordinator.boiler_status(),
            "rooms": [_room_payload(coordinator, room) for room in coordinator.rooms],
            "ranking": coordinator.room_ranking(),
            "periods": coordinator.setting_periods(),
            "presence_periods": coordinator.presence_periods(),
            "now": dt_util.now().isoformat(),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/history",
        vol.Optional("entry_id"): str,
        vol.Optional("days", default=60): vol.All(vol.Coerce(int), vol.Range(min=1, max=1095)),
    }
)
@websocket_api.async_response
@_with_entry
async def ws_history(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Return per-day analytics."""
    rows = await entry.runtime_data.async_history(msg["days"])
    connection.send_result(msg["id"], {"days": rows})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/hourly",
        vol.Optional("entry_id"): str,
        vol.Optional("day"): _date,
    }
)
@websocket_api.async_response
@_with_entry
async def ws_hourly(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Gas per hour vs. expected: savings during the setback and the reheat cost."""
    day = date.fromisoformat(msg["day"]) if msg.get("day") else dt_util.now().date()
    try:
        result = await entry.runtime_data.async_hourly(day)
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Reading hourly statistics failed")
        result = {"hours": [], "summary": None}
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {vol.Required("type"): "ha_climate/boiler/trace", vol.Optional("entry_id"): str}
)
@websocket_api.async_response
@_with_entry
async def ws_boiler_trace(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Return the last 24 h of the boiler sensors (5 minute grid)."""
    coordinator = entry.runtime_data
    if not coordinator.boiler_configured:
        connection.send_result(msg["id"], {"points": []})
        return
    try:
        points = await coordinator.async_boiler_trace()
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Reading boiler history failed")
        points = []
    connection.send_result(msg["id"], {"points": points})


# ---------------------------------------------------------------------------
# Write commands (admin only)
# ---------------------------------------------------------------------------
def _validate_room(
    rooms: list[dict[str, Any]], room: dict[str, Any], room_id: str | None
) -> str | None:
    name = room.get(CONF_ROOM_NAME, "").strip()
    if not name:
        return "Geef de ruimte een naam."
    if any(
        r[CONF_ROOM_NAME].casefold() == name.casefold() and r[CONF_ROOM_ID] != room_id
        for r in rooms
    ):
        return "Er bestaat al een ruimte met deze naam."
    climates = room.get(CONF_ROOM_CLIMATES) or []
    if not climates and not room.get(CONF_ROOM_AIRCOS):
        return "Kies minimaal één vloerverwarmingslus of airco."
    periods = room.get(CONF_PERIODS) or []
    if any(p["start"] == p["end"] for p in periods):
        return "Een comfortblok moet een begin- en eindtijd hebben die verschillen."
    if periods and len(parse_periods(periods)) != len(periods):
        return "Een comfortblok is ongeldig."
    used = {
        entity
        for r in rooms
        if r[CONF_ROOM_ID] != room_id
        for entity in r.get(CONF_ROOM_CLIMATES, [])
    }
    if used & set(climates):
        return "Een van deze lussen is al aan een andere ruimte gekoppeld."
    aircos = set(room.get(CONF_ROOM_AIRCOS) or [])
    used_any = {
        entity
        for r in rooms
        if r[CONF_ROOM_ID] != room_id
        for key in (CONF_ROOM_CLIMATES, CONF_ROOM_AIRCOS)
        for entity in r.get(key, [])
    }
    if aircos & (used_any | set(climates)):
        return "Een airco is al als lus of in een andere kamer gekoppeld."
    valves = set(room.get(CONF_ROOM_VALVES) or [])
    used_valves = {
        entity
        for r in rooms
        if r[CONF_ROOM_ID] != room_id
        for entity in r.get(CONF_ROOM_VALVES, [])
    }
    if valves & used_valves:
        return "Een klepstand-sensor is al aan een andere ruimte gekoppeld."
    return _validate_comfort(room)


def _validate_comfort(room: dict[str, Any]) -> str | None:
    day, night = room.get(CONF_DAY_TEMP), room.get(CONF_NIGHT_TEMP)
    if day is not None and night is not None and night >= day:
        return "De nachttemperatuur moet lager zijn dan de dagtemperatuur."
    own = [v for v in (room.get(CONF_LOOP_TEMPS) or {}).values() if v is not None]
    if night is not None and any(night >= v for v in own):
        return "De nachttemperatuur moet lager zijn dan de comforttemperatuur van elke thermostaat."
    return None


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/room/save",
        vol.Optional("entry_id"): str,
        vol.Required("room"): ROOM_SCHEMA,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_save_room(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Create or update a room (partial updates are allowed)."""
    data: dict[str, Any] = dict(msg["room"])
    rooms = [dict(r) for r in entry.runtime_data.rooms]
    room_id = data.pop(CONF_ROOM_ID, None)
    if room_id is not None:
        current = next((r for r in rooms if r[CONF_ROOM_ID] == room_id), None)
        if current is None:
            connection.send_error(msg["id"], "not_found", "Ruimte niet gevonden")
            return
        merged = {**current, **data}
    else:
        room_id = uuid.uuid4().hex[:8]
        merged = {
            CONF_ROOM_ID: room_id,
            CONF_ROOM_USE_GLOBAL: True,
            CONF_COMFORT_TIME: DEFAULT_COMFORT_TIME,
            CONF_OPTIMUM_START: False,
            **data,
        }
        current = None
    if error := _validate_room(rooms, merged, room_id):
        connection.send_error(msg["id"], "invalid", error)
        return
    if current is None:
        rooms.append(merged)
    else:
        current.clear()
        current.update(merged)
    coordinator = await _async_update_options(
        hass, entry, {**entry.options, CONF_ROOMS: rooms}
    )
    if (room := coordinator.room(room_id)) is not None:
        await coordinator.async_apply_day_temperature(room)
    connection.send_result(msg["id"], {"room_id": room_id})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/room/delete",
        vol.Optional("entry_id"): str,
        vol.Required("room_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_delete_room(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Delete a room; lowered loops are restored by the coordinator."""
    rooms = [r for r in entry.runtime_data.rooms if r[CONF_ROOM_ID] != msg["room_id"]]
    await _async_update_options(hass, entry, {**entry.options, CONF_ROOMS: rooms})
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/settings/save",
        vol.Optional("entry_id"): str,
        vol.Required("settings"): SETTINGS_SCHEMA,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_save_settings(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Save general, night and fireplace settings."""
    options = dict(entry.options)
    for key, value in msg["settings"].items():
        if value in (None, ""):
            options.pop(key, None)
            if key in entry.data and key not in (CONF_OUTDOOR_SENSOR, CONF_GAS_SENSOR):
                options[key] = None
        else:
            options[key] = value
    merged = {**entry.data, **options}
    if merged.get(CONF_OUTDOOR_SENSOR) == merged.get(CONF_GAS_SENSOR):
        connection.send_error(
            msg["id"], "invalid", "Buitentemperatuur en gas moeten verschillend zijn."
        )
        return
    await _async_update_options(hass, entry, options)
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/master/set",
        vol.Optional("entry_id"): str,
        vol.Required("enabled"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_set_master(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Switch the night setback for all thermostats."""
    await entry.runtime_data.async_set_master(msg["enabled"])
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/room/enable",
        vol.Optional("entry_id"): str,
        vol.Required("room_id"): str,
        vol.Required("enabled"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_set_room_enabled(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Switch the night setback of one room."""
    await entry.runtime_data.async_set_room(msg["room_id"], msg["enabled"])
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/model/reset",
        vol.Optional("entry_id"): str,
        vol.Required("room_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_reset_model(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Forget the learned thermal model of a room."""
    entry.runtime_data.reset_model(msg["room_id"])
    entry.runtime_data.async_update_listeners()
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command(
    {vol.Required("type"): "ha_climate/baseline/recalculate", vol.Optional("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_recalculate_baseline(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Recalculate the baseline."""
    coordinator = entry.runtime_data
    await coordinator.async_recalculate()
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command(
    {vol.Required("type"): "ha_climate/export", vol.Optional("entry_id"): str}
)
@websocket_api.async_response
@_with_entry
async def ws_export(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Return all permanently stored days for the CSV export."""
    coordinator = entry.runtime_data
    connection.send_result(
        msg["id"],
        {
            "days": coordinator.export_rows(),
            "gas_price": coordinator.data.gas_price if coordinator.data else None,
            "baseline": coordinator.effective_baseline,
        },
    )


def _room_or_error(connection, msg, coordinator: HaClimateCoordinator):
    room = coordinator.room(msg["room_id"])
    if room is None:
        connection.send_error(msg["id"], "not_found", "Ruimte niet gevonden")
    return room


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/room/set_temperature",
        vol.Optional("entry_id"): str,
        vol.Required("room_id"): str,
        vol.Required("temperature"): vol.All(vol.Coerce(float), vol.Range(min=5, max=30)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_set_room_temperature(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Set all floor heating loops of a room at once."""
    coordinator = entry.runtime_data
    if (room := _room_or_error(connection, msg, coordinator)) is None:
        return
    changed = await coordinator.async_set_room_temperature(room, msg["temperature"])
    connection.send_result(msg["id"], {"entities": changed})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/airco",
        vol.Optional("entry_id"): str,
        vol.Required("room_id"): str,
        vol.Optional("mode"): vol.In(["off", "cool", "boost"]),
        vol.Optional("temperature"): vol.All(vol.Coerce(float), vol.Range(min=10, max=32)),
        vol.Optional("entity_ids"): [str],
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_airco(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Control the aircos of a room (separate from the floor heating)."""
    coordinator = entry.runtime_data
    if (room := _room_or_error(connection, msg, coordinator)) is None:
        return
    if "mode" not in msg and "temperature" not in msg:
        connection.send_error(msg["id"], "invalid", "Geef een modus of temperatuur op")
        return
    try:
        await coordinator.async_airco(
            room, msg.get("mode"), msg.get("temperature"), msg.get("entity_ids")
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/advice",
        vol.Optional("entry_id"): str,
        vol.Optional("refresh", default=False): bool,
    }
)
@websocket_api.async_response
@_with_entry
async def ws_advice(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Saving tips based on the last days and the learned room models."""
    try:
        result = await entry.runtime_data.async_advice(force=msg["refresh"])
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Building the advice failed")
        connection.send_error(msg["id"], "failed", "Tips konden niet worden berekend")
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/fireplace/clear",
        vol.Optional("entry_id"): str,
        vol.Required("day"): _date,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_fireplace_clear(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Forget the fireplace minutes of a day that was detected wrongly."""
    entry.runtime_data.clear_fireplace_day(date.fromisoformat(msg["day"]))
    connection.send_result(msg["id"], {})


# ---------------------------------------------------------------------------
# Room history and comfort temperatures
# ---------------------------------------------------------------------------
@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/room/trace",
        vol.Optional("entry_id"): str,
        vol.Optional("hours", default=6): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=TRACE_MAX_HOURS)
        ),
        vol.Optional("room_ids"): [str],
    }
)
@websocket_api.async_response
@_with_entry
async def ws_room_trace(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Temperature, target, heating and humidity of the rooms over the last hours."""
    try:
        result = await entry.runtime_data.async_room_traces(msg["hours"], msg.get("room_ids"))
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Reading the room history failed")
        connection.send_error(msg["id"], "failed", "Historie kon niet worden gelezen")
        return
    connection.send_result(msg["id"], result)


def _fmt_temp(value: float | None) -> str:
    return "volgt thermostaat" if value is None else f"{value:.1f}".replace(".", ",") + " °C"


async def _async_save_comfort(
    hass: HomeAssistant,
    connection,
    msg: dict[str, Any],
    entry: HaClimateConfigEntry,
    updates: dict[str, dict[str, Any]],
    describe,
) -> None:
    """Store new comfort temperatures for several rooms and apply them at once."""
    rooms = [dict(r) for r in entry.runtime_data.rooms]
    changed: list[str] = []
    for room in rooms:
        update = updates.get(room[CONF_ROOM_ID])
        if update is None:
            continue
        merged = {**room, **update}
        if not merged.get(CONF_LOOP_TEMPS):
            merged.pop(CONF_LOOP_TEMPS, None)
        if error := _validate_comfort(merged):
            connection.send_error(msg["id"], "invalid", f"{room[CONF_ROOM_NAME]}: {error}")
            return
        if merged != room:
            room.clear()
            room.update(merged)
            changed.append(room[CONF_ROOM_ID])
    if not changed:
        connection.send_result(msg["id"], {"rooms": []})
        return
    coordinator = await _async_update_options(
        hass, entry, {**entry.options, CONF_ROOMS: rooms}
    )
    for room_id in changed:
        if (room := coordinator.room(room_id)) is not None:
            await coordinator.async_apply_day_temperature(room)
    coordinator.log_event("settings", describe(coordinator, changed))
    coordinator.async_update_listeners()
    connection.send_result(msg["id"], {"rooms": changed})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/comfort/set",
        vol.Optional("entry_id"): str,
        vol.Required("room_id"): str,
        vol.Optional(CONF_DAY_TEMP): _TEMP,
        vol.Optional(CONF_LOOP_TEMPS): _LOOP_TEMPS,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_comfort_set(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Set the comfort temperature of a room and/or of single thermostats.

    ``loop_temps`` is merged: a value of None removes the thermostat's own
    temperature (it then follows the room again).
    """
    coordinator = entry.runtime_data
    if (room := _room_or_error(connection, msg, coordinator)) is None:
        return
    update: dict[str, Any] = {}
    if CONF_DAY_TEMP in msg:
        update[CONF_DAY_TEMP] = msg[CONF_DAY_TEMP]
    if CONF_LOOP_TEMPS in msg:
        loops = dict(room.get(CONF_LOOP_TEMPS) or {})
        for entity_id, value in msg[CONF_LOOP_TEMPS].items():
            if entity_id not in room.get(CONF_ROOM_CLIMATES, []):
                connection.send_error(msg["id"], "invalid", f"{entity_id} hoort niet bij deze kamer")
                return
            if value is None:
                loops.pop(entity_id, None)
            else:
                loops[entity_id] = value
        update[CONF_LOOP_TEMPS] = loops

    def describe(coord: HaClimateCoordinator, _changed: list[str]) -> str:
        new = coord.room(room[CONF_ROOM_ID]) or room
        text = f"Comforttemperatuur {new[CONF_ROOM_NAME]}: {_fmt_temp(new.get(CONF_DAY_TEMP))}"
        own = new.get(CONF_LOOP_TEMPS) or {}
        if own:
            text += f" ({len(own)} thermostaat{'en' if len(own) != 1 else ''} eigen waarde)"
        return text

    await _async_save_comfort(hass, connection, msg, entry, {room[CONF_ROOM_ID]: update}, describe)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/comfort/shift",
        vol.Optional("entry_id"): str,
        vol.Required("delta"): vol.All(vol.Coerce(float), vol.Range(min=-5, max=5)),
        vol.Optional("room_ids"): [str],
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_comfort_shift(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Make every (or the chosen) room(s) warmer or cooler by ``delta`` °C."""
    coordinator = entry.runtime_data
    delta = msg["delta"]
    wanted = msg.get("room_ids")
    updates: dict[str, dict[str, Any]] = {}
    for room in coordinator.rooms:
        if wanted is not None and room[CONF_ROOM_ID] not in wanted:
            continue
        own = room.get(CONF_LOOP_TEMPS) or {}
        following = [
            coordinator.comfort_target(e)
            for e in room.get(CONF_ROOM_CLIMATES, [])
            if own.get(e) is None
        ]
        known = [v for v in following if v is not None]
        if not room.get(CONF_ROOM_CLIMATES):  # airco-only room
            known = [v for v in [coordinator.comfort_temperature(room)] if v is not None]
        day, loops = shift_comfort(
            room.get(CONF_DAY_TEMP),
            own,
            round(sum(known) / len(known), 1) if known else None,
            delta,
        )
        if day is None and not loops:
            continue  # no thermostat value known (all unavailable)
        updates[room[CONF_ROOM_ID]] = {CONF_DAY_TEMP: day, CONF_LOOP_TEMPS: loops}
    if not updates:
        connection.send_error(msg["id"], "invalid", "Geen kamers met een bekende comforttemperatuur")
        return
    sign = "+" if delta > 0 else "−"

    def describe(_coord: HaClimateCoordinator, changed: list[str]) -> str:
        amount = f"{abs(delta):.1f}".replace(".", ",")
        return f"Comforttemperatuur {sign}{amount} °C ({len(changed)} kamer{'s' if len(changed) != 1 else ''})"

    await _async_save_comfort(hass, connection, msg, entry, updates, describe)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/presence/set",
        vol.Optional("entry_id"): str,
        vol.Required("mode"): vol.In(["auto", "home", "away", "vacation", "partial"]),
        vol.Optional("until"): vol.Any(None, str),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_presence(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Home / away / vacation by hand, or back to automatic."""
    until = None
    if msg.get("until"):
        until = dt_util.parse_datetime(msg["until"])
        if until is None:
            connection.send_error(msg["id"], "invalid", "Ongeldige datum/tijd")
            return
        if until.tzinfo is None:
            until = until.replace(tzinfo=dt_util.get_default_time_zone())
        if until <= dt_util.now():
            connection.send_error(msg["id"], "invalid", "Kies een moment in de toekomst")
            return
    if msg["mode"] == "vacation" and until is None:
        connection.send_error(msg["id"], "invalid", "Kies tot wanneer de vakantie duurt")
        return
    await entry.runtime_data.async_set_presence(msg["mode"], until)
    connection.send_result(msg["id"], entry.runtime_data.presence())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/airco/presence",
        vol.Optional("entry_id"): str,
        vol.Required("room_id"): str,
        vol.Required("hours"): vol.All(vol.Coerce(float), vol.Range(min=0, max=24)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_airco_presence(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """"Ik ben er": run the aircos of a room for some hours (0 = off)."""
    coordinator = entry.runtime_data
    if (room := _room_or_error(connection, msg, coordinator)) is None:
        return
    if not room.get(CONF_ROOM_AIRCOS):
        connection.send_error(msg["id"], "invalid", "Deze kamer heeft geen airco")
        return
    await coordinator.async_airco_presence(room, msg["hours"])
    connection.send_result(msg["id"], coordinator.airco_status(room))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "ha_climate/room/resume",
        vol.Optional("entry_id"): str,
        vol.Optional("room_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@_with_entry
async def ws_resume_schedule(hass, connection, msg, entry: HaClimateConfigEntry) -> None:
    """Drop temporary setpoints of a room (or all rooms): back to the schedule."""
    coordinator = entry.runtime_data
    room = None
    if "room_id" in msg and (room := _room_or_error(connection, msg, coordinator)) is None:
        return
    await coordinator.async_resume_schedule(room)
    coordinator.log_event(
        "settings",
        f"{room[CONF_ROOM_NAME]}: terug naar het schema" if room else "Alle kamers terug naar het schema",
        room[CONF_ROOM_ID] if room else None,
    )
    connection.send_result(msg["id"], {})
