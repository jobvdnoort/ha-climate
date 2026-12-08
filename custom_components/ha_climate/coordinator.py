"""Coordinator for HA Climate.

Combines energy statistics (degree days, baseline, savings), the night setback
with optimum start, the self-learning thermal model per room and the fireplace
detection.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import logging
from typing import Any

from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODE,
    ATTR_HVAC_MODES,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_TARGET_TEMP_STEP,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .boiler import (
    BoilerTracker,
    hours_from,
    is_cycling,
    short_runs_warning,
    minutes_from,
    pressure_status,
    summarize_day,
    valve_stats,
)
from .calculations import (
    BaselineResult,
    DayRecord,
    FireplaceDetector,
    accumulated_degree_days,
    calculate_baseline,
    corrected_heating_limit,
    daily_fixed_costs,
    describe_night,
    describe_periods,
    dew_point,
    humidity_status,
    ventilation_effect,
    loop_comfort,
    surface_humidity,
    hourly_comparison,
    hourly_profile,
    rank_rooms,
    day_fraction,
    degree_days,
    expected_gas,
    fireplace_excluded_days,
    gas_savings,
    money,
    parse_periods,
    parse_time,
    expected_return,
    GUARD_MAX_ATTEMPTS,
    GUARD_SETTLE,
    guard_action,
    restore_value,
    same_temperature,
    setback_target,
)
from .const import (
    BASELINE_MIN_DAYS,
    BASELINE_MIN_DEGREE_DAYS,
    BOILER_KEYS,
    BOILER_TRACE_HOURS,
    BOILER_TRACE_STEP,
    CONF_BOILER_AVG_RUNTIME,
    CONF_BOILER_DHW,
    CONF_BOILER_ERROR,
    CONF_BOILER_FLAME,
    CONF_BOILER_FLOW_SETPOINT,
    CONF_BOILER_FLOW_TEMP,
    CONF_BOILER_HEAT_REQUEST,
    CONF_BOILER_HOURS_TODAY,
    CONF_BOILER_MODULATION,
    CONF_BOILER_PRESSURE,
    CONF_BOILER_STARTS_TODAY,
    CONF_BASELINE_DAYS,
    CONF_COMFORT_TIME,
    CONF_PERIODS,
    CONF_DAY_TEMP,
    CONF_LOOP_TEMPS,
    CONF_OUTDOOR_HUMIDITY,
    AIRCO_SCHEDULE_LEAD,
    CONF_AIRCO_BOOST,
    CONF_AIRCO_MODE,
    CONF_AWAY_AIRCOS_OFF,
    CONF_AWAY_DELAY,
    CONF_AWAY_ENTITIES,
    CONF_AWAY_OFFSET,
    CONF_AWAY_RETURN,
    CONF_OCCUPANCY_TIMEOUT,
    CONF_PARTIAL_OFFSET,
    CONF_ROOM_OCCUPANCY,
    CONF_VACATION_TEMP,
    DEFAULT_AIRCO_BOOST,
    DEFAULT_AWAY_DELAY,
    DEFAULT_AWAY_LEAD,
    DEFAULT_AWAY_OFFSET,
    DEFAULT_AWAY_RETURN,
    DEFAULT_OCCUPANCY_TIMEOUT,
    DEFAULT_VACATION_LEAD,
    DEFAULT_VACATION_TEMP,
    DEFAULT_MANUAL_CHANGES,
    CONF_MANUAL_CHANGES,
    EVENT_MANUAL_CHANGE,
    MANUAL_CHANGE_MODES,
    HOME_STATES,
    CONF_ROOM_HUMIDITY,
    DEFAULT_F_RSI,
    HUMIDITY_HIGH,
    HUMIDITY_LOW,
    SURFACE_RH_MOLD,
    SURFACE_RH_WARNING,
    CONF_FIREPLACE_CLIMATE,
    CONF_FIREPLACE_TEMP_SENSOR,
    CONF_FIREPLACE_THRESHOLD,
    CONF_GAS_PRICE,
    CONF_DD_INDOOR_CORRECTION,
    CONF_DD_REFERENCE_TEMP,
    CONF_GAS_FIXED_COSTS,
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
    AIRCO_ACTIVE_ACTIONS,
    AIRCO_DEFAULT_COOL_TEMP,
    DEFAULT_BASELINE_DAYS,
    DEFAULT_DD_REFERENCE_TEMP,
    DEFAULT_FIXED_COSTS_UNIT,
    DEFAULT_COMFORT_TIME,
    DEFAULT_FIREPLACE_THRESHOLD,
    DEFAULT_GAS_PRICE,
    DEFAULT_HEATING_LIMIT,
    DEFAULT_NIGHT_END,
    DEFAULT_NIGHT_OFFSET,
    DEFAULT_NIGHT_START,
    DOMAIN,
    FIREPLACE_EXCLUDE_MINUTES,
    PRESENCE_EXCLUDE_MINUTES,
    FIREPLACE_HEATING_COOLDOWN,
    FIREPLACE_RISE_WINDOW,
    HEATING_ACTIONS,
    HISTORY_RETENTION_DAYS,
    HISTORY_STORAGE_KEY,
    MAX_EVENTS,
    RANKING_DAYS,
    ADVICE_CACHE,
    ADVICE_DAYS,
    STORAGE_KEY,
    STORAGE_VERSION,
    UPDATE_INTERVAL,
)
from .advice import (
    HouseInput,
    RoomInput,
    build_advice,
    summarize_setpoints,
    window_hours,
)
from .period_history import (
    PRESENCE_MODES,
    add_minutes,
    comfort_segments,
    is_comfort_event,
    presence_day_modes,
    presence_minutes,
    split_periods,
)
from .recorder_history import (
    async_backfill_observations,
    async_boiler_trace,
    async_climate_samples,
    async_room_traces,
)
from .statistics import (
    async_daily_history,
    async_first_overlap,
    async_hourly,
    async_period_value,
)
from .thermal import (
    PreheatPlan,
    RoomThermalModel,
    model_stage,
    comfort_gap,
    next_comfort_gap_start,
    setback_hours,
    night_period,
    preheat_lead,
)

_LOGGER = logging.getLogger(__name__)

type HaClimateConfigEntry = ConfigEntry[HaClimateCoordinator]


MONTHS = ("jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec")


def _float_or_none(value: Any) -> float | None:
    """Convert a state/attribute value to float."""
    if value in (None, STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _on_off(value: Any) -> bool | None:
    """Convert a binary state to bool (None when unknown)."""
    if value == STATE_ON:
        return True
    if value == STATE_OFF:
        return False
    return None


def _fmt(value: float | None) -> str:
    """Temperature as Dutch text (19,5 °C)."""
    return "–" if value is None else f"{value:.1f} °C".replace(".", ",")


def _mean(values: list[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return sum(clean) / len(clean) if clean else None


def merged_config(entry: ConfigEntry) -> dict[str, Any]:
    """Return config entry data with options applied on top."""
    return {**entry.data, **entry.options}


@dataclass(slots=True)
class RoomSchedule:
    """Effective schedule of a room."""

    start: time
    end: time
    offset: float
    day_temp: float | None
    night_temp: float | None
    comfort_time: time
    optimum_start: bool
    # Comfort periods of the day; when set they replace the night window.
    periods: tuple[tuple[time, time], ...] = ()
    # Own comfort temperature per thermostat (overrides day_temp for that loop).
    loop_temps: dict[str, float] = field(default_factory=dict)
    # °C lower while not everybody is home (0 = stays on comfort).
    partial_offset: float = 0.0

    def comfort_for(self, entity_id: str) -> float | None:
        """Comfort temperature of one loop: its own, else the room's day temperature."""
        return loop_comfort(entity_id, self.day_temp, self.loop_temps)


@dataclass(slots=True)
class EnergyData:
    """Values exposed by the sensors."""

    mean_temp_today: float | None = None
    mean_temp_yesterday: float | None = None
    degree_days_today: float | None = None
    degree_days_today_forecast: float | None = None
    degree_days_yesterday: float | None = None
    gas_today: float | None = None
    gas_yesterday: float | None = None
    expected_today: float | None = None
    expected_yesterday: float | None = None
    saved_today: float | None = None
    saved_yesterday: float | None = None
    saved_total: float | None = None
    saved_total_days: int = 0
    gas_price: float = DEFAULT_GAS_PRICE
    gas_price_source: str = "standaard"
    fixed_costs: float = 0.0  # € per day
    cost_today: float | None = None  # variable + fixed
    cost_yesterday: float | None = None


class HaClimateCoordinator(DataUpdateCoordinator[EnergyData]):
    """Central coordinator of the integration."""

    config_entry: HaClimateConfigEntry

    def __init__(self, hass: HomeAssistant, entry: HaClimateConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}"
        )
        self._stored: dict[str, Any] = {}
        # Permanent history (daily degree days/gas and all thermal observations).
        self._history_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{HISTORY_STORAGE_KEY}.{entry.entry_id}"
        )
        self._history: dict[str, Any] = {}
        self._recalculate_lock = asyncio.Lock()
        self._unsub: list[CALLBACK_TYPE] = []
        self._setback_lock = asyncio.Lock()
        self._left_at: dict[str, datetime] = {}
        # Per room: the return moment it started warming up for. Once started
        # it keeps warming, even when the shrinking lead would lower it again.
        self._warmup_for: dict[str, datetime] = {}
        # Deviations being handled per thermostat (see guard_action).
        self._guards: dict[str, dict[str, Any]] = {}
        # When HA Climate last set each thermostat (the state may follow later).
        self._written_at: dict[str, datetime] = {}
        # Last moment each occupancy sensor was seen "on" (since this start).
        self._occupied_at: dict[str, datetime] = {}
        self.baseline: BaselineResult | None = None
        self._profile_cache: tuple[tuple, tuple[list[float], int] | None] | None = None
        self.baseline_updated: datetime | None = None
        self.models: dict[str, RoomThermalModel] = {}
        self.plans: dict[str, dict[str, Any]] = {}
        self._advice: tuple[datetime, dict[str, Any]] | None = None
        self.fireplace = FireplaceDetector(
            threshold=float(
                self.config.get(CONF_FIREPLACE_THRESHOLD, DEFAULT_FIREPLACE_THRESHOLD)
            ),
            rise_window=FIREPLACE_RISE_WINDOW,
            heating_cooldown=FIREPLACE_HEATING_COOLDOWN,
        )
        self.boiler = BoilerTracker(track_flame=bool(self.config.get(CONF_BOILER_FLAME)))

    # ------------------------------------------------------------------
    # Configuration helpers
    # ------------------------------------------------------------------
    @property
    def config(self) -> dict[str, Any]:
        """Return the merged configuration."""
        return merged_config(self.config_entry)

    @property
    def heating_limit(self) -> float:
        """Return the heating limit (stookgrens)."""
        return float(self.config.get(CONF_HEATING_LIMIT, DEFAULT_HEATING_LIMIT))

    @property
    def rooms(self) -> list[dict[str, Any]]:
        """Return the configured rooms."""
        return list(self.config.get(CONF_ROOMS, []))

    @property
    def floor_rooms(self) -> list[dict[str, Any]]:
        """Rooms with floor heating loops (airco-only rooms have none)."""
        return [room for room in self.rooms if room.get(CONF_ROOM_CLIMATES)]

    def room(self, room_id: str) -> dict[str, Any] | None:
        """Return a room by id."""
        return next((r for r in self.rooms if r[CONF_ROOM_ID] == room_id), None)

    @property
    def fireplace_configured(self) -> bool:
        """Return whether a fireplace thermostat is configured."""
        return bool(self.config.get(CONF_FIREPLACE_CLIMATE))

    # ---- boiler (optional) --------------------------------------------
    @property
    def boiler_configured(self) -> bool:
        """Return whether any boiler (OpenTherm) entity is configured."""
        return any(self.config.get(key) for key in BOILER_KEYS)

    def _state_value(self, key: str) -> Any:
        if not (entity_id := self.config.get(key)):
            return None
        state = self.hass.states.get(entity_id)
        return state.state if state is not None else None

    def _boiler_float(self, key: str) -> float | None:
        return _float_or_none(self._state_value(key))

    def _boiler_bool(self, key: str) -> bool | None:
        return _on_off(self._state_value(key))

    def _boiler_unit(self, key: str) -> str | None:
        if not (entity_id := self.config.get(key)):
            return None
        state = self.hass.states.get(entity_id)
        return state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if state else None

    def schedule(self, room: dict[str, Any]) -> RoomSchedule:
        """Return the effective schedule of a room."""
        cfg = self.config
        source = cfg if room.get(CONF_ROOM_USE_GLOBAL, True) else room
        return RoomSchedule(
            start=parse_time(source.get(CONF_NIGHT_START) or DEFAULT_NIGHT_START),
            end=parse_time(source.get(CONF_NIGHT_END) or DEFAULT_NIGHT_END),
            offset=float(source.get(CONF_NIGHT_OFFSET, DEFAULT_NIGHT_OFFSET)),
            day_temp=_float_or_none(room.get(CONF_DAY_TEMP)),
            night_temp=_float_or_none(room.get(CONF_NIGHT_TEMP)),
            comfort_time=parse_time(room.get(CONF_COMFORT_TIME) or DEFAULT_COMFORT_TIME),
            optimum_start=bool(room.get(CONF_OPTIMUM_START, False)),
            periods=parse_periods(room.get(CONF_PERIODS)),
            loop_temps={
                entity_id: float(value)
                for entity_id, value in (room.get(CONF_LOOP_TEMPS) or {}).items()
                if value is not None and entity_id in room.get(CONF_ROOM_CLIMATES, [])
            },
            partial_offset=float(room.get(CONF_PARTIAL_OFFSET) or 0.0),
        )

    # Backwards compatible name used by entities.
    night_settings = schedule

    def outdoor_temperature(self) -> float | None:
        """Return the current outdoor temperature."""
        state = self.hass.states.get(self.config[CONF_OUTDOOR_SENSOR])
        return _float_or_none(state.state) if state else None

    def outdoor_humidity(self) -> float | None:
        """Return the outdoor relative humidity (when a sensor is configured)."""
        entity_id = self.config.get(CONF_OUTDOOR_HUMIDITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        return _float_or_none(state.state) if state else None

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    async def async_load(self) -> None:
        """Load persisted state."""
        stored = await self._store.async_load() or {}
        stored.setdefault("master", True)
        stored.setdefault("room_enabled", {})
        stored.setdefault("room_state", {})
        stored.setdefault("fireplace_minutes", {})
        stored.setdefault("setback_dates", [])
        stored.setdefault("savings", {})
        stored.setdefault("savings_offset", 0.0)
        stored.setdefault("meter_start", {})
        stored.setdefault("baseline", None)
        # Away / vacation override: {"mode": "home"|"away"|"vacation", "until": iso|None}
        stored.setdefault("presence", None)
        # Airco control per room: {"desired": bool|None, "until": iso|None}
        stored.setdefault("airco", {})
        # Guard: last setpoint HA Climate set or accepted per thermostat, and
        # temporary manual setpoints {"climate.x": {"target", "mode", "since", "by"}}.
        stored.setdefault("known", {})
        stored.setdefault("overrides", {})
        stored.setdefault(
            "installed_on",
            min([*stored["savings"].keys(), dt_util.now().date().isoformat()]),
        )
        self._stored = stored
        if (cached := stored.get("baseline")) is not None:
            self.baseline = _baseline_from_dict(cached)
            self.baseline_updated = dt_util.parse_datetime(cached.get("updated", ""))
        history = await self._history_store.async_load() or {}
        history.setdefault("days", {})
        history.setdefault("models", {})
        history.setdefault("overlap_start", None)
        # day -> [Σ measured, n, Σ target, n, Σ comfort, n]
        history.setdefault("indoor", {})
        history.setdefault("events", [])  # [{"ts", "type", "room", "text"}]
        history.setdefault("boiler", {})  # {"days": {day: {...}}}
        # Setting periods: [{"start", "key", "text", "settings", "predicted"}]
        history.setdefault("periods", [])
        self.boiler = BoilerTracker.from_dict(
            history["boiler"], track_flame=bool(self.config.get(CONF_BOILER_FLAME))
        )
        # Older versions could "freeze" the baseline. The baseline is now
        # always learned from the days before the savings start, which keeps
        # it fixed by itself.
        stored.pop("frozen_baseline", None)
        stored.setdefault("night_signature", None)
        # Migrate models from the old single storage file. The history is
        # written right away, before the old copy can disappear from storage.
        legacy_models = stored.pop("models", None)
        self._history = history
        if legacy_models:
            for room_id, model in legacy_models.items():
                history["models"].setdefault(room_id, model)
            await self._history_store.async_save(history)
        for room in self.rooms:
            self.models[room[CONF_ROOM_ID]] = RoomThermalModel.from_dict(
                history["models"].get(room[CONF_ROOM_ID])
            )
        self._log_night_setting_changes()
        self._migrate_history_from_events()
        self._track_period()

    # ------------------------------------------------------------------
    # Event log (kept permanently in the history store)
    # ------------------------------------------------------------------
    def log_event(
        self, kind: str, text: str, room_id: str | None = None, when: datetime | None = None
    ) -> None:
        """Store an event that is shown in the charts and the CSV export."""
        events: list[dict[str, Any]] = self._history["events"]
        events.append(
            {
                "ts": (when or dt_util.now()).isoformat(),
                "type": kind,
                "room": room_id,
                "text": text,
            }
        )
        del events[:-MAX_EVENTS]
        self._async_save_history()

    def events_by_day(self) -> dict[str, list[dict[str, Any]]]:
        """Events grouped by local date."""
        result: dict[str, list[dict[str, Any]]] = {}
        for event in self._history["events"]:
            moment = dt_util.parse_datetime(event["ts"])
            if moment is None:
                continue
            result.setdefault(dt_util.as_local(moment).date().isoformat(), []).append(event)
        return result

    def _night_description(self, room: dict[str, Any] | None = None) -> str:
        if room is None:
            cfg = self.config
            return describe_night(
                str(cfg.get(CONF_NIGHT_START) or DEFAULT_NIGHT_START),
                str(cfg.get(CONF_NIGHT_END) or DEFAULT_NIGHT_END),
                float(cfg.get(CONF_NIGHT_OFFSET, DEFAULT_NIGHT_OFFSET)),
            )
        schedule = self.schedule(room)
        if schedule.periods:
            text = describe_periods(schedule.periods, schedule.offset, schedule.night_temp)
            return f"{text}, optimum start" if schedule.optimum_start else text
        end = schedule.comfort_time if schedule.optimum_start else schedule.end
        text = describe_night(
            schedule.start.strftime("%H:%M"),
            end.strftime("%H:%M"),
            schedule.offset,
            schedule.night_temp,
        )
        return f"{text}, optimum start" if schedule.optimum_start else text

    def _log_night_setting_changes(self) -> None:
        """Compare the night settings with the last known ones (any source)."""
        signature = {"global": self._night_description()}
        names = {}
        for room in self.floor_rooms:
            signature[room[CONF_ROOM_ID]] = self._night_description(room)
            names[room[CONF_ROOM_ID]] = room[CONF_ROOM_NAME]
        previous = self._stored.get("night_signature")
        self._stored["night_signature"] = signature
        if previous is None:
            return
        if previous != signature:
            self._async_save()
        if previous.get("global") != signature["global"]:
            self.log_event(
                "settings", f"Nachtverlaging aangepast: {signature['global']}"
            )
        for room_id, text in signature.items():
            if room_id == "global" or previous.get(room_id) == text:
                continue
            verb = "ingesteld" if room_id not in previous else "aangepast"
            self.log_event(
                "settings", f"Nachtverlaging {names[room_id]} {verb}: {text}", room_id
            )

    # ------------------------------------------------------------------
    # Setting periods: what did each night setting achieve?
    # ------------------------------------------------------------------
    def _comfort_key(self) -> dict[str, Any]:
        """Configured comfort temperatures (only plain dicts: compared after a JSON round trip)."""
        rooms: dict[str, Any] = {}
        values: list[float] = []
        for room in self.rooms:
            day = _float_or_none(room.get(CONF_DAY_TEMP))
            loops = {
                entity_id: round(float(value), 2)
                for entity_id, value in sorted((room.get(CONF_LOOP_TEMPS) or {}).items())
                if value is not None
            }
            if day is None and not loops:
                continue
            rooms[room[CONF_ROOM_ID]] = {
                "day": round(day, 2) if day is not None else None,
                "loops": loops,
            }
            own = [day] if day is not None else list(loops.values())
            values.append(sum(own) / len(own))
        avg = round(sum(values) / len(values), 2) if values else None
        return {"rooms": rooms, "avg": avg, "count": len(values)}

    def _setting_key(self) -> dict[str, Any]:
        rooms = {
            room[CONF_ROOM_ID]: (
                self._night_description(room) if self.room_enabled(room[CONF_ROOM_ID]) else "uit"
            )
            for room in self.floor_rooms
        }
        return {
            "master": self.master_enabled,
            "global": self._night_description(),
            "rooms": rooms,
            "comfort": self._comfort_key(),
        }

    def _setting_text(self, key: dict[str, Any]) -> str:
        if not key["master"]:
            text = "Nachtverlaging uit"
        else:
            names = {room[CONF_ROOM_ID]: room[CONF_ROOM_NAME] for room in self.rooms}
            text = f"Nachtverlaging {key['global']}"
            other = [
                f"{names.get(room_id, room_id)}: {desc}"
                for room_id, desc in key["rooms"].items()
                if desc != key["global"]
            ]
            if other:
                text = f"{text} ({'; '.join(other)})"
        comfort = key.get("comfort") or {}
        if comfort.get("avg") is not None:
            label = "comfort gem." if (comfort.get("count") or 0) > 1 else "comfort"
            text += f" · {label} {comfort['avg']:.1f} °C".replace(".", ",")
        elif comfort.get("until"):
            text += " · comfort van vóór de wijziging"
        return text

    def _comfort_history_key(
        self, segment: dict[str, Any], following: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Comfort part of the key of a reconstructed (earlier) comfort segment."""
        if segment["last"]:
            return self._comfort_key()
        count = self._comfort_key()["count"]
        return {
            "rooms": None,
            "avg": segment["avg"],
            "count": count,
            "until": following["from"].isoformat() if following and following["from"] else None,
        }

    def _local_events(self) -> list[tuple[datetime, str]]:
        result = []
        for event in self._history["events"]:
            moment = dt_util.parse_datetime(event.get("ts") or "")
            if moment is not None:
                result.append((dt_util.as_local(moment), str(event.get("text") or "")))
        return result

    def _migrate_history_from_events(self) -> None:
        """Older versions only logged comfort and presence changes as events.

        The stored periods are split where the comfort temperature changed and
        the minutes of partly home / away / vacation by hand are counted per
        day. Nothing is removed: the old periods are kept as a backup.
        """
        history = self._history
        changed = False
        periods = history["periods"]
        if periods and any("comfort" not in p["key"] for p in periods):
            history.setdefault("periods_backup", [dict(p) for p in periods])
            start = date.fromisoformat(periods[0]["start"])
            changes = [
                (moment, text)
                for moment, text in self._local_events()
                if is_comfort_event(text) and moment.date() >= start - timedelta(days=1)
            ]
            segments = comfort_segments(changes, self._comfort_key()["avg"])
            new = split_periods(periods, segments, self._comfort_history_key)
            for period in new:
                period["text"] = self._setting_text(period["key"])
            history["periods"] = new
            changed = True
        if "presence_minutes" not in history:
            history["presence_minutes"] = presence_minutes(self._local_events(), dt_util.now())
            changed = True
        if changed:
            self._async_save_history()

    def _track_presence_minute(self, now: datetime) -> None:
        """Count the minutes of partly home / away / vacation chosen by hand."""
        override = self._stored.get("presence")
        if not override or override.get("mode") not in PRESENCE_MODES:
            return
        add_minutes(
            self._history.setdefault("presence_minutes", {}),
            override["mode"],
            now,
            now + timedelta(minutes=1),
        )
        if now.minute % 15 == 0:
            self._async_save_history()

    def presence_days(self) -> dict[date, str]:
        """Days with partly home / away / vacation by hand (measured apart)."""
        return presence_day_modes(
            self._history.get("presence_minutes", {}), PRESENCE_EXCLUDE_MINUTES
        )

    def _track_period(self, now: datetime | None = None) -> None:
        """Start a new setting period when the night settings changed.

        A change in the afternoon or evening mainly affects the next day (the
        night and the morning reheat), so it counts from the next day.
        """
        now = dt_util.as_local(now or dt_util.now())
        key = self._setting_key()
        cfg = self.config
        entry = {
            "key": key,
            "text": self._setting_text(key),
            "settings": {
                "master": key["master"],
                "night_start": str(cfg.get(CONF_NIGHT_START) or DEFAULT_NIGHT_START)[:5],
                "night_end": str(cfg.get(CONF_NIGHT_END) or DEFAULT_NIGHT_END)[:5],
                "night_offset": float(cfg.get(CONF_NIGHT_OFFSET, DEFAULT_NIGHT_OFFSET)),
                "comfort_avg": key["comfort"]["avg"],
            },
        }
        periods: list[dict[str, Any]] = self._history["periods"]
        if periods and periods[-1]["key"] == key:
            return
        effective = now.date() if now.hour < 12 else now.date() + timedelta(days=1)
        if not periods:
            effective = min(effective, self._measurement_start())
        elif len(periods) > 1 and periods[-1]["start"] >= effective.isoformat():
            # Changed again before the previous change took effect.
            periods.pop()
            if periods and periods[-1]["key"] == key:
                self._async_save_history()
                return
        periods.append({"start": effective.isoformat(), **entry})
        self._async_save_history()

    def _measured_rows(self) -> list[dict[str, Any]]:
        today = dt_util.now().date()
        start = self._measurement_start()
        return [
            r
            for r in self._day_rows(self._stored_records(start, today), include_today=False)
            if r["gas"] is not None and r["expected"] is not None
        ]

    @staticmethod
    def _result(rows: list[dict[str, Any]]) -> dict[str, Any]:
        expected = sum(r["expected"] for r in rows)
        actual = sum(r["gas"] for r in rows)
        return {
            "days": len(rows),
            "expected": expected,
            "actual": actual,
            "saved": expected - actual,
            "fraction": (expected - actual) / expected if expected > 0 else None,
            "per_day": (expected - actual) / len(rows) if rows else None,
        }

    def setting_periods(self) -> list[dict[str, Any]]:
        """Measured result of every setting period since the savings start.

        Days with the fireplace and days with partly home / away / vacation by
        hand are not normal days for a setting: they are left out (the
        presence days are measured apart, see ``presence_periods``).
        """
        periods = self._history.get("periods", [])
        if not periods:
            return []
        start = self._measurement_start()
        fireplace_days, _ = self._excluded_days()
        presence_days = self.presence_days()
        rows = self._measured_rows()
        result = []
        for index, period in enumerate(periods):
            begin = date.fromisoformat(period["start"])
            if index == 0:
                # Days before the first tracked change had that same setting.
                begin = min(begin, start)
            end = (
                date.fromisoformat(periods[index + 1]["start"])
                if index + 1 < len(periods)
                else None
            )
            if end is not None and end <= start:
                continue  # entirely before the measurement
            in_period = [
                r
                for r in rows
                if begin <= date.fromisoformat(r["date"])
                and (end is None or date.fromisoformat(r["date"]) < end)
            ]
            fireplace = [r for r in in_period if date.fromisoformat(r["date"]) in fireplace_days]
            presence: dict[str, int] = {}
            used = []
            for r in in_period:
                day = date.fromisoformat(r["date"])
                if day in fireplace_days:
                    continue
                if (mode := presence_days.get(day)) is not None:
                    presence[mode] = presence.get(mode, 0) + 1
                    continue
                used.append(r)
            result.append(
                {
                    "start": max(begin, start).isoformat(),
                    "end": (end - timedelta(days=1)).isoformat() if end else None,
                    "current": end is None,
                    "text": period["text"],
                    "settings": period.get("settings"),
                    "predicted": period.get("predicted"),
                    "fireplace_days": len(fireplace),
                    "presence_days": presence,
                    **self._result(used),
                }
            )
        return result

    def presence_periods(self) -> list[dict[str, Any]]:
        """Measured result of the days with partly home / away / vacation by hand."""
        presence_days = self.presence_days()
        if not presence_days:
            return []
        fireplace_days, _ = self._excluded_days()
        rows = [
            r
            for r in self._measured_rows()
            if (day := date.fromisoformat(r["date"])) in presence_days
            and day not in fireplace_days
        ]
        texts = {
            "partial": "Deels thuis (knop)",
            "away": "Afwezig (handmatig)",
            "vacation": "Vakantie",
        }
        result = []
        for mode in PRESENCE_MODES:
            own = [r for r in rows if presence_days[date.fromisoformat(r["date"])] == mode]
            if not own:
                continue
            result.append(
                {
                    "mode": mode,
                    "text": texts[mode],
                    "dates": [r["date"] for r in own],
                    **self._result(own),
                }
            )
        return result

    @callback
    def _async_save(self) -> None:
        """Schedule a save of the persisted state."""
        self._prune_history()
        self._store.async_delay_save(self._data_to_save, 10)

    def _data_to_save(self) -> dict[str, Any]:
        return self._stored

    @callback
    def _async_save_history(self) -> None:
        """Schedule a save of the permanent history (written less often)."""
        self._history_store.async_delay_save(self._history_to_save, 60)

    def _history_to_save(self) -> dict[str, Any]:
        # Models of rooms that were removed are kept, so re-adding a room with
        # the same id (or restoring a backup) does not lose what was learned.
        self._history["models"].update(
            {room_id: model.as_dict() for room_id, model in self.models.items()}
        )
        if self.boiler.days:
            self.boiler.prune(
                (dt_util.now().date() - timedelta(days=HISTORY_RETENTION_DAYS)).isoformat()
            )
            self._history["boiler"] = self.boiler.as_dict()
        return self._history

    def _prune_history(self) -> None:
        cutoff = (dt_util.now().date() - timedelta(days=HISTORY_RETENTION_DAYS)).isoformat()
        for key in ("fireplace_minutes", "meter_start"):
            self._stored[key] = {
                day: value for day, value in self._stored[key].items() if day >= cutoff
            }
        self._stored["setback_dates"] = sorted(
            day for day in set(self._stored["setback_dates"]) if day >= cutoff
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @callback
    def async_start(self) -> None:
        """Start listeners and timers."""
        self._unsub.append(
            async_track_time_change(self.hass, self._async_tick, second=0)
        )
        # Recalculate the baseline every night, after the day statistics are compiled.
        self._unsub.append(
            async_track_time_change(
                self.hass, self._async_nightly_baseline, hour=0, minute=20, second=30
            )
        )
        tracked = [
            entity
            for entity in (
                self.config.get(CONF_FIREPLACE_CLIMATE),
                self.config.get(CONF_FIREPLACE_TEMP_SENSOR),
            )
            if entity
        ]
        if tracked:
            self._unsub.append(
                async_track_state_change_event(
                    self.hass, tracked, self._async_fireplace_state_changed
                )
            )
        boiler_tracked = [
            entity
            for entity in (self.config.get(CONF_BOILER_FLAME), self.config.get(CONF_BOILER_DHW))
            if entity
        ]
        if boiler_tracked:
            # Burner starts are counted on every change, not only once a minute.
            self._unsub.append(
                async_track_state_change_event(
                    self.hass, boiler_tracked, self._async_boiler_state_changed
                )
            )
        occupancy = list({e for room in self.rooms for e in room.get(CONF_ROOM_OCCUPANCY) or []})
        if occupancy:
            self._unsub.append(
                async_track_state_change_event(self.hass, occupancy, self._async_occupancy_changed)
            )
        self._unsub.append(async_at_started(self.hass, self._async_started))

    async def _async_started(self, _hass: HomeAssistant) -> None:
        """Run once Home Assistant has fully started."""
        await self.async_recalculate_baseline()
        # New rooms (or a first start) learn right away from recorder history.
        pending = [
            room[CONF_ROOM_ID]
            for room in self.floor_rooms
            if not self.model(room[CONF_ROOM_ID]).backfill
        ]
        if pending:
            await self.async_backfill_thermal(pending)
        await self._async_tick(dt_util.now())
        # Sensors may not have had a state yet during the first refresh.
        await self.async_request_refresh()

    @callback
    def async_stop(self) -> None:
        """Stop listeners and timers."""
        while self._unsub:
            self._unsub.pop()()

    async def async_shutdown(self) -> None:
        """Flush state on shutdown."""
        self.async_stop()
        await self._store.async_save(self._data_to_save())
        await self._history_store.async_save(self._history_to_save())
        await super().async_shutdown()

    # ------------------------------------------------------------------
    # Switch state
    # ------------------------------------------------------------------
    @property
    def master_enabled(self) -> bool:
        """Return whether the night setback is enabled for all thermostats."""
        return bool(self._stored.get("master", True))

    def room_enabled(self, room_id: str) -> bool:
        """Return whether the night setback is enabled for a room."""
        return bool(self._stored["room_enabled"].get(room_id, True))

    def room_setback_active(self, room_id: str) -> bool:
        """Return whether the night setback is currently applied in a room."""
        return bool(self._stored["room_state"].get(room_id, {}).get("active"))

    async def async_set_master(self, enabled: bool) -> None:
        """Enable/disable the night setback for all thermostats."""
        if self._stored.get("master", True) != enabled:
            self.log_event(
                "master",
                f"Nachtverlaging {'aan' if enabled else 'uit'} (alle thermostaten, "
                f"{self._night_description()})",
            )
        self._stored["master"] = enabled
        self._async_save()
        self._track_period()
        await self._async_evaluate_setback(dt_util.now())
        self.async_update_listeners()

    async def async_set_room(self, room_id: str, enabled: bool) -> None:
        """Enable/disable the night setback for a single room."""
        if self.room_enabled(room_id) != enabled and (room := self.room(room_id)):
            self.log_event(
                "room",
                f"Nachtverlaging {room[CONF_ROOM_NAME]} {'aan' if enabled else 'uit'}"
                f" ({self._night_description(room)})",
                room_id,
            )
        self._stored["room_enabled"][room_id] = enabled
        self._async_save()
        self._track_period()
        await self._async_evaluate_setback(dt_util.now())
        self.async_update_listeners()

    # ------------------------------------------------------------------
    # Periodic tick (every minute)
    # ------------------------------------------------------------------
    async def _async_tick(self, now: datetime, resync: bool = False) -> None:
        """Evaluate fireplace, thermal model, night setback and the setpoint guard."""
        now = dt_util.as_local(now)
        if self.fireplace_configured:
            self._evaluate_fireplace(now)
            if self.fireplace.active:
                day = now.date().isoformat()
                minutes = self._stored["fireplace_minutes"]
                minutes[day] = minutes.get(day, 0) + 1
                self._async_save()
        if self.boiler_configured:
            self._track_boiler(now, sample=True)
        self._learn(now)
        await self._async_evaluate_setback(now)
        await self._async_guard(now, resync=resync)
        self._track_presence_minute(now)
        await self._async_evaluate_aircos(now)
        self.async_update_listeners()

    # ------------------------------------------------------------------
    # Boiler (OpenTherm)
    # ------------------------------------------------------------------
    @callback
    def _async_boiler_state_changed(self, event: Event) -> None:
        self._track_boiler(dt_util.as_local(event.time_fired))

    def _track_boiler(self, now: datetime, sample: bool = False) -> None:
        """Follow the burner/DHW status and keep the daily statistics."""
        now = dt_util.as_local(now)
        self.boiler.update(
            now, self._boiler_bool(CONF_BOILER_FLAME), self._boiler_bool(CONF_BOILER_DHW)
        )
        if not sample:
            return
        self.boiler.sample(
            now,
            self._boiler_float(CONF_BOILER_FLOW_TEMP),
            self._boiler_float(CONF_BOILER_MODULATION),
        )
        record = self.boiler.day(now.date().isoformat())
        external = self._boiler_external()
        for key, value in (
            ("ext_starts", external["starts"]),
            ("ext_hours", external["burn_hours"]),
            ("ext_avg", external["avg_run_minutes"]),
        ):
            if value is not None:
                record[key] = value
        # Minute counters change constantly; the delayed save batches them.
        if now.minute % 15 == 0:
            self._async_save_history()

    def _boiler_external(self) -> dict[str, float | None]:
        """Values of the boiler's own counters (optional entities)."""
        return {
            "starts": self._boiler_float(CONF_BOILER_STARTS_TODAY),
            "burn_hours": hours_from(
                self._boiler_float(CONF_BOILER_HOURS_TODAY),
                self._boiler_unit(CONF_BOILER_HOURS_TODAY),
            ),
            "avg_run_minutes": minutes_from(
                self._boiler_float(CONF_BOILER_AVG_RUNTIME),
                self._boiler_unit(CONF_BOILER_AVG_RUNTIME),
            ),
        }

    def boiler_day(self, day: date) -> dict[str, Any]:
        """KPIs of one day (own tracking, the boiler's counters win)."""
        return summarize_day(self.boiler.days.get(day.isoformat()))

    def boiler_status(self) -> dict[str, Any] | None:
        """Live status and today's KPIs (None when no boiler is configured)."""
        if not self.boiler_configured:
            return None
        cfg = self.config
        now = dt_util.now()
        today = self.boiler_day(now.date())
        pressure = self._boiler_float(CONF_BOILER_PRESSURE)
        error = self._state_value(CONF_BOILER_ERROR)
        if error in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            error = None
        valves = [
            m["valve_max"]
            for room in self.rooms
            if (m := self.room_measurements(room))["valve_max"] is not None
        ]
        return {
            "entities": {key: cfg.get(key) for key in BOILER_KEYS},
            "flame": self._boiler_bool(CONF_BOILER_FLAME),
            "heat_request": self._boiler_bool(CONF_BOILER_HEAT_REQUEST),
            "dhw": self._boiler_bool(CONF_BOILER_DHW),
            "modulation": self._boiler_float(CONF_BOILER_MODULATION),
            "flow_temperature": self._boiler_float(CONF_BOILER_FLOW_TEMP),
            "flow_setpoint": self._boiler_float(CONF_BOILER_FLOW_SETPOINT),
            "pressure": pressure,
            "pressure_status": pressure_status(pressure),
            "error": error,
            "current_run_minutes": self.boiler.current_run_minutes(now),
            "max_valve": max(valves) if valves else None,
            "today": today,
            "cycling": is_cycling(today["starts"], today["avg_run_minutes"]),
            "short_runs_warning": short_runs_warning(today["short_runs"], today["runs"]),
            "tracking_flame": bool(cfg.get(CONF_BOILER_FLAME)),
        }

    async def async_boiler_trace(self) -> list[dict[str, Any]]:
        """Last 24 h of flow temperature, setpoint, modulation and max valve."""
        cfg = self.config
        numeric = {
            column: cfg[key]
            for column, key in (
                ("flow", CONF_BOILER_FLOW_TEMP),
                ("setpoint", CONF_BOILER_FLOW_SETPOINT),
                ("modulation", CONF_BOILER_MODULATION),
            )
            if cfg.get(key)
        }
        binary = {
            column: cfg[key]
            for column, key in (("flame", CONF_BOILER_FLAME), ("dhw", CONF_BOILER_DHW))
            if cfg.get(key)
        }
        valves = [v for room in self.rooms for v in room.get(CONF_ROOM_VALVES, [])]
        return await async_boiler_trace(
            self.hass, numeric, binary, valves, BOILER_TRACE_HOURS, BOILER_TRACE_STEP
        )

    async def async_room_traces(
        self, hours: int, room_ids: list[str] | None = None
    ) -> dict[str, Any]:
        """History of temperature, target, heating and humidity per room."""
        rooms = {
            room[CONF_ROOM_ID]: {
                "climates": list(room.get(CONF_ROOM_CLIMATES, [])),
                "humidity": list(room.get(CONF_ROOM_HUMIDITY) or []),
            }
            for room in self.rooms
            if room_ids is None or room[CONF_ROOM_ID] in room_ids
        }
        return await async_room_traces(
            self.hass,
            rooms,
            self.config.get(CONF_OUTDOOR_SENSOR),
            hours,
            self.config.get(CONF_OUTDOOR_HUMIDITY),
        )

    async def _async_nightly_baseline(self, _now: datetime) -> None:
        await self.async_recalculate_baseline()
        await self.async_request_refresh()

    # ------------------------------------------------------------------
    # Room measurements
    # ------------------------------------------------------------------
    def _climate_info(self, entity_id: str) -> dict[str, Any]:
        state = self.hass.states.get(entity_id)
        if state is None:
            return {"entity_id": entity_id, "available": False}
        return {
            "entity_id": entity_id,
            "name": state.attributes.get("friendly_name", entity_id),
            "available": state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN),
            "hvac_mode": state.state,
            "hvac_modes": list(state.attributes.get(ATTR_HVAC_MODES) or []),
            "hvac_action": state.attributes.get(ATTR_HVAC_ACTION),
            "current_temperature": _float_or_none(
                state.attributes.get(ATTR_CURRENT_TEMPERATURE)
            ),
            "target_temperature": _float_or_none(state.attributes.get(ATTR_TEMPERATURE)),
            "current_humidity": _float_or_none(state.attributes.get("current_humidity")),
            "min_temp": _float_or_none(state.attributes.get(ATTR_MIN_TEMP)),
            "max_temp": _float_or_none(state.attributes.get(ATTR_MAX_TEMP)),
            "step": _float_or_none(state.attributes.get(ATTR_TARGET_TEMP_STEP)),
        }

    def room_measurements(self, room: dict[str, Any]) -> dict[str, Any]:
        """Return the live measurements of the loops (and aircos) in a room."""
        loops = [self._climate_info(e) for e in room.get(CONF_ROOM_CLIMATES, [])]
        aircos = [self._climate_info(e) for e in room.get(CONF_ROOM_AIRCOS, [])]
        available = [loop for loop in loops if loop.get("available")]
        actions = [loop["hvac_action"] for loop in available if loop.get("hvac_action")]
        valves = []
        for entity_id in room.get(CONF_ROOM_VALVES, []):
            state = self.hass.states.get(entity_id)
            valves.append(
                {
                    "entity_id": entity_id,
                    "name": state.attributes.get("friendly_name", entity_id) if state else entity_id,
                    "position": _float_or_none(state.state) if state else None,
                }
            )
        valve_mean, valve_max = valve_stats([v["position"] for v in valves])
        humidity = self.room_humidity(room, loops)
        return {
            "humidity": humidity,
            "loops": loops,
            "aircos": aircos,
            "valves": valves,
            "valve": valve_mean,
            "valve_max": valve_max,
            "current_temperature": _mean([loop["current_temperature"] for loop in available])
            if available
            else _mean([a.get("current_temperature") for a in aircos if a.get("available")]),
            "target_temperature": _mean([loop["target_temperature"] for loop in available])
            if available
            else _mean([a.get("target_temperature") for a in aircos if a.get("available")]),
            "heating": (any(a in HEATING_ACTIONS for a in actions) if actions else None)
            if loops
            else any(a.get("hvac_action") in HEATING_ACTIONS for a in aircos),
            "airco_active": self._airco_active(aircos),
        }

    def room_humidity(
        self, room: dict[str, Any], loops: list[dict[str, Any]] | None = None
    ) -> float | None:
        """Relative humidity of a room: its humidity sensors, else the thermostats."""
        values = []
        for entity_id in room.get(CONF_ROOM_HUMIDITY) or []:
            state = self.hass.states.get(entity_id)
            if state is not None:
                values.append(_float_or_none(state.state))
        mean = _mean(values)
        if mean is not None:
            return mean
        if loops is None:
            loops = [self._climate_info(e) for e in room.get(CONF_ROOM_CLIMATES, [])]
        return _mean([loop.get("current_humidity") for loop in loops if loop.get("available")])

    def humidity_info(self, room: dict[str, Any], measured: dict[str, Any]) -> dict[str, Any]:
        """Dew point, estimated wall surface humidity and a mould risk status."""
        humidity = measured.get("humidity")
        inside = measured.get("current_temperature")
        outdoor = self.outdoor_temperature()
        wall, surface = surface_humidity(inside, humidity, outdoor, DEFAULT_F_RSI)
        ventilation = ventilation_effect(inside, humidity, outdoor, self.outdoor_humidity())
        return {
            "humidity": humidity,
            "dew_point": dew_point(inside, humidity),
            "wall_temperature": wall,
            "surface_humidity": surface,
            "status": humidity_status(
                humidity, surface, HUMIDITY_LOW, HUMIDITY_HIGH, SURFACE_RH_WARNING, SURFACE_RH_MOLD
            ),
            "source": "sensor" if room.get(CONF_ROOM_HUMIDITY) else "thermostat",
            "ventilation": ventilation,
        }

    @staticmethod
    def _airco_active(aircos: list[dict[str, Any]]) -> bool:
        """An airco that heats or cools disturbs the floor heating model."""
        for airco in aircos:
            if not airco.get("available"):
                continue
            action = airco.get("hvac_action")
            if action in AIRCO_ACTIVE_ACTIONS:
                return True
            if action is None and airco.get("hvac_mode") not in (HVACMode.OFF, None):
                # Without hvac_action an airco that is switched on counts as active.
                return True
        return False

    def room_has_fireplace(self, room: dict[str, Any]) -> bool:
        """Return whether the fireplace thermostat belongs to this room."""
        return self.config.get(CONF_FIREPLACE_CLIMATE) in room.get(CONF_ROOM_CLIMATES, [])

    # ------------------------------------------------------------------
    # Thermal model
    # ------------------------------------------------------------------
    def model(self, room_id: str) -> RoomThermalModel:
        """Return (and create) the thermal model of a room."""
        return self.models.setdefault(room_id, RoomThermalModel())

    def _learn(self, now: datetime) -> None:
        outside = self.outdoor_temperature()
        learned = False
        indoor: list[float] = []
        targets: list[float] = []
        comforts: list[float] = []
        for room in self.floor_rooms:
            measured = self.room_measurements(room)
            if measured["current_temperature"] is not None:
                indoor.append(measured["current_temperature"])
            if measured["target_temperature"] is not None:
                targets.append(measured["target_temperature"])
            if (comfort := self.comfort_temperature(room, measured)) is not None:
                comforts.append(comfort)
            valid = not (
                (self.room_has_fireplace(room) and self.fireplace.active)
                or measured["airco_active"]
            )
            # With valve sensors the mean opening is the heating intensity.
            heating = (
                measured["valve"] / 100 if measured["valve"] is not None else measured["heating"]
            )
            if self.model(room[CONF_ROOM_ID]).add_sample(
                now, measured["current_temperature"], outside, heating, valid
            ):
                learned = True
        if indoor or targets or comforts:
            day = now.date().isoformat()
            log = self._history["indoor"].setdefault(day, [0.0, 0, 0.0, 0, 0.0, 0])
            if len(log) < 6:  # logged by an older version
                log.extend([0.0, 0])
            if indoor:
                log[0] = round(log[0] + sum(indoor) / len(indoor), 3)
                log[1] += 1
            if targets:
                log[2] = round(log[2] + sum(targets) / len(targets), 3)
                log[3] += 1
            if comforts:
                # Day temperature, without the night setback.
                log[4] = round(log[4] + sum(comforts) / len(comforts), 3)
                log[5] += 1
            # Minute counters change constantly; the delayed save batches them.
            learned = learned or now.minute % 15 == 0
        if learned:
            self._async_save_history()

    def reset_model(self, room_id: str) -> None:
        """Forget what was learned for a room."""
        self.model(room_id).reset()
        self._async_save_history()

    def comfort_temperature(
        self, room: dict[str, Any], measured: dict[str, Any] | None = None
    ) -> float | None:
        """Return the temperature the room should have during the day."""
        schedule = self.schedule(room)
        if schedule.loop_temps:
            own = _mean([schedule.comfort_for(e) for e in room.get(CONF_ROOM_CLIMATES, [])])
            if own is not None:
                return own
        if schedule.day_temp is not None:
            return schedule.day_temp
        state = self._stored["room_state"].get(room[CONF_ROOM_ID], {})
        if state.get("active") and state.get("entities"):
            return _mean([v["original"] for v in state["entities"].values()])
        return (measured or self.room_measurements(room))["target_temperature"]

    def preheat_plan(self, room: dict[str, Any]) -> PreheatPlan | None:
        """Return the optimum start plan for a room under current conditions."""
        target = self.comfort_temperature(room)
        if target is None:
            return None
        return preheat_lead(
            self.room_measurements(room)["current_temperature"],
            target,
            self.outdoor_temperature(),
            self.model(room[CONF_ROOM_ID]).estimate,
        )

    # ------------------------------------------------------------------
    # Night setback & optimum start
    # ------------------------------------------------------------------
    def _night_window(
        self, room: dict[str, Any], now: datetime, record: bool = True
    ) -> tuple[datetime, datetime, datetime]:
        """Return (setback start, restore moment, comfort moment) for the current window.

        Without comfort periods this is the night; with comfort periods it is
        the gap between the previous and the next comfort period.
        """
        schedule = self.schedule(room)
        if schedule.periods:
            gap = comfort_gap(now, schedule.periods)
            if gap is None:  # comfort all day: an empty window
                return now, now, now
            window_start, window_end = gap
            comfort = window_end
        else:
            window_start, window_end = night_period(now, schedule.start, schedule.end)
            if schedule.optimum_start:
                _, comfort = night_period(now, schedule.start, schedule.comfort_time)
            else:
                comfort = window_end
        if not schedule.optimum_start:
            return window_start, window_end, window_end
        plan = self.preheat_plan(room)
        restore_at = max(window_start, comfort - plan.lead) if plan else window_end
        if record:
            self.plans[room[CONF_ROOM_ID]] = {
                "comfort_at": comfort.isoformat(),
                "heating_start": restore_at.isoformat(),
                "lead_minutes": round(plan.lead.total_seconds() / 60) if plan else None,
                "method": plan.method if plan else "geen doeltemperatuur",
                "confidence": self.model(room[CONF_ROOM_ID]).estimate.confidence,
            }
        return window_start, restore_at, comfort

    def next_heating_start(self, room: dict[str, Any]) -> datetime | None:
        """Return the (planned) optimum start moment of the next comfort period."""
        schedule = self.schedule(room)
        if not schedule.optimum_start:
            return None
        now = dt_util.now()
        window_start, restore_at, comfort = self._night_window(room, now, record=False)
        if comfort <= now:  # this window is over: plan for the next one
            if schedule.periods:
                probe = next_comfort_gap_start(now, schedule.periods)
                if probe is None:
                    return None
            else:
                probe = window_start + timedelta(days=1)
            _, restore_at, _ = self._night_window(room, probe, record=False)
        return restore_at

    async def _async_evaluate_setback(self, now: datetime) -> None:
        """Apply or restore the night setback for every room."""
        async with self._setback_lock:
            await self._async_evaluate_setback_locked(dt_util.as_local(now))

    async def _async_evaluate_setback_locked(self, now: datetime) -> None:
        room_state: dict[str, Any] = self._stored["room_state"]
        configured = {room[CONF_ROOM_ID]: room for room in self.rooms}
        changed = False

        # Rooms that were removed from the configuration while lowered.
        for room_id in [rid for rid in room_state if rid not in configured]:
            if room_state[room_id].get("active"):
                await self._async_restore_room(room_state[room_id], None)
            room_state.pop(room_id)
            changed = True

        presence = self.presence(now)
        for room_id, room in configured.items():
            if not room.get(CONF_ROOM_CLIMATES):
                continue  # airco-only room: see _async_evaluate_aircos
            schedule = self.schedule(room)
            window_start, restore_at, _ = self._night_window(room, now)
            state = room_state.setdefault(
                room_id, {"active": False, "entities": {}, "restored_at": None}
            )
            restored_at = dt_util.parse_datetime(state.get("restored_at") or "")
            already_restored = restored_at is not None and restored_at >= window_start
            switches_on = self.master_enabled and self.room_enabled(room_id)
            night = (
                switches_on
                and window_start <= now < restore_at
                and not already_restored
            )
            away = self._room_away(room, presence, now)
            mode = "+".join(m for m in ("night" if night else "", away or "") if m)
            if mode and not state["active"]:
                await self._async_apply_room(room, schedule, state, mode)
                changed = True
            elif mode and state.get("mode", "night") != mode:
                await self._async_reapply_room(room, schedule, state, mode)
                changed = True
            elif not mode and state["active"]:
                by_schedule = "night" in state.get("mode", "night")
                await self._async_restore_room(state, schedule)
                if switches_on and by_schedule:
                    # Restored by the schedule: do not lower again this night.
                    state["restored_at"] = now.isoformat()
                changed = True
            if state["active"] and "night" in state.get("mode", "night"):
                day = now.date().isoformat()
                if day not in self._stored["setback_dates"]:
                    self._stored["setback_dates"].append(day)
                    changed = True

        if changed:
            self._async_save()

    def _lowered_target(
        self, schedule: RoomSchedule, attributes: dict[str, Any], original: float, mode: str
    ) -> float:
        """Target of a loop while lowered for the night, away and/or a vacation."""
        min_temp = _float_or_none(attributes.get(ATTR_MIN_TEMP))
        step = _float_or_none(attributes.get(ATTR_TARGET_TEMP_STEP))
        targets = []
        if "night" in mode:
            if schedule.night_temp is not None:
                targets.append(
                    max(schedule.night_temp, min_temp) if min_temp is not None else schedule.night_temp
                )
            else:
                targets.append(setback_target(original, schedule.offset, min_temp, step))
        if "vacation" in mode:
            vacation = float(self.config.get(CONF_VACATION_TEMP) or DEFAULT_VACATION_TEMP)
            targets.append(max(vacation, min_temp) if min_temp is not None else vacation)
        elif "away" in mode:
            offset = float(self.config.get(CONF_AWAY_OFFSET, DEFAULT_AWAY_OFFSET))
            targets.append(setback_target(original, offset, min_temp, step))
        elif "partial" in mode and schedule.partial_offset < 0:
            targets.append(setback_target(original, schedule.partial_offset, min_temp, step))
        return min(targets) if targets else original

    async def _async_reapply_room(
        self, room: dict[str, Any], schedule: RoomSchedule, state: dict[str, Any], mode: str
    ) -> None:
        """Change the reason of a running setback (e.g. night → away + night)."""
        for entity_id, values in state.get("entities", {}).items():
            climate = self.hass.states.get(entity_id)
            if climate is None or climate.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            current = _float_or_none(climate.attributes.get(ATTR_TEMPERATURE))
            if current is not None and abs(current - values["applied"]) > 0.05:
                continue  # changed by hand: the manual setting wins
            target = min(
                self._lowered_target(schedule, climate.attributes, values["original"], mode),
                values["original"],
            )
            if target != current and await self._async_set_temperature(entity_id, target):
                values["applied"] = target
        state["mode"] = mode

    async def _async_apply_room(
        self,
        room: dict[str, Any],
        schedule: RoomSchedule,
        state: dict[str, Any],
        mode: str = "night",
    ) -> None:
        """Lower the target temperature of all loops in a room."""
        entities: dict[str, dict[str, float]] = {}
        for entity_id in room.get(CONF_ROOM_CLIMATES, []):
            climate = self.hass.states.get(entity_id)
            if climate is None or climate.state in (
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
                HVACMode.OFF,
            ):
                continue
            original = _float_or_none(climate.attributes.get(ATTR_TEMPERATURE))
            if self.guarding and (comfort := schedule.comfort_for(entity_id)) is not None:
                # HA Climate is the boss: lower from the comfort temperature,
                # not from whatever the thermostat happens to be on.
                original = comfort
            if original is None:
                continue
            target = self._lowered_target(schedule, climate.attributes, original, mode)
            if target >= original:
                # Already at or below the night temperature: nothing to lower.
                entities[entity_id] = {"original": original, "applied": original}
                continue
            if await self._async_set_temperature(entity_id, target):
                entities[entity_id] = {"original": original, "applied": target}
        # Only mark as active when something was handled, otherwise retry next tick.
        state["active"] = bool(entities)
        state["entities"] = entities
        state["mode"] = mode
        _LOGGER.debug("Night setback applied in %s: %s", room.get(CONF_ROOM_NAME), entities)

    async def _async_restore_room(
        self, state: dict[str, Any], schedule: RoomSchedule | None
    ) -> None:
        """Restore the comfort temperature of all loops in a room."""
        for entity_id, values in state.get("entities", {}).items():
            climate = self.hass.states.get(entity_id)
            if climate is None or climate.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            own = schedule.comfort_for(entity_id) if schedule is not None else None
            comfort = own if own is not None else values["original"]
            target = restore_value(
                _float_or_none(climate.attributes.get(ATTR_TEMPERATURE)),
                values["applied"],
                comfort,
            )
            if target is not None and target != _float_or_none(
                climate.attributes.get(ATTR_TEMPERATURE)
            ):
                await self._async_set_temperature(entity_id, target)
        state["active"] = False
        state["entities"] = {}

    async def _async_set_temperature(self, entity_id: str, temperature: float) -> bool:
        try:
            await self.hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_SET_TEMPERATURE,
                {ATTR_ENTITY_ID: entity_id, ATTR_TEMPERATURE: temperature},
                blocking=True,
            )
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.warning("Could not set %s to %.1f °C: %s", entity_id, temperature, err)
            return False
        self._remember(entity_id, temperature)
        self._written_at[entity_id] = dt_util.utcnow()
        return True

    def _remember(self, entity_id: str, temperature: float) -> None:
        """Remember the setpoint HA Climate set or accepted on a thermostat."""
        known: dict[str, float] = self._stored.setdefault("known", {})
        if known.get(entity_id) != temperature:
            known[entity_id] = temperature
            self._async_save()

    async def async_apply_day_temperature(self, room: dict[str, Any]) -> None:
        """Apply the comfort temperature(s) of a room right away.

        Outside the setback every loop is set to its comfort temperature. While
        the room is lowered, the restore value is updated and a relative
        setback follows the new comfort temperature, so the change also counts
        tonight (a loop that was changed by hand during the night is left alone).
        """
        schedule = self.schedule(room)
        if schedule.day_temp is None and not schedule.loop_temps:
            return
        # A new comfort temperature replaces a temporary setpoint of the room.
        overrides: dict[str, Any] = self._stored.setdefault("overrides", {})
        if any(overrides.pop(e, None) for e in room.get(CONF_ROOM_CLIMATES, [])):
            self._async_save()
        state = self._stored["room_state"].get(room[CONF_ROOM_ID], {})
        if state.get("active"):
            await self._async_update_lowered(room, schedule, state)
            if self.guarding:
                await self._async_guard(dt_util.now(), resync=True)
            return
        for entity_id in room.get(CONF_ROOM_CLIMATES, []):
            comfort = schedule.comfort_for(entity_id)
            climate = self.hass.states.get(entity_id)
            if comfort is None or climate is None or climate.state in (
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
                HVACMode.OFF,
            ):
                continue
            if _float_or_none(climate.attributes.get(ATTR_TEMPERATURE)) != comfort:
                await self._async_set_temperature(entity_id, comfort)

    async def _async_update_lowered(
        self, room: dict[str, Any], schedule: RoomSchedule, state: dict[str, Any]
    ) -> None:
        """Move a running setback along with a new comfort temperature."""
        changed = False
        for entity_id, values in state.get("entities", {}).items():
            comfort = schedule.comfort_for(entity_id)
            climate = self.hass.states.get(entity_id)
            if comfort is None or climate is None or comfort == values["original"]:
                continue
            current = _float_or_none(climate.attributes.get(ATTR_TEMPERATURE))
            if current is not None and abs(current - values["applied"]) > 0.05:
                continue  # changed by hand tonight: the manual setting wins
            applied = min(
                self._lowered_target(
                    schedule, climate.attributes, comfort, state.get("mode", "night")
                ),
                comfort,
            )
            if applied != current and not await self._async_set_temperature(entity_id, applied):
                continue
            values["original"] = comfort
            values["applied"] = applied
            changed = True
        if changed:
            self._async_save()

    # ------------------------------------------------------------------
    # HA Climate is the boss: guard the thermostat setpoints
    # ------------------------------------------------------------------
    @property
    def manual_changes(self) -> str:
        """What happens with a setpoint changed outside HA Climate."""
        value = self.config.get(CONF_MANUAL_CHANGES) or DEFAULT_MANUAL_CHANGES
        return value if value in MANUAL_CHANGE_MODES else DEFAULT_MANUAL_CHANGES

    @property
    def guarding(self) -> bool:
        """Whether HA Climate keeps the thermostats on its own setpoints."""
        return self.manual_changes != "ignore"

    def room_mode(self, room: dict[str, Any]) -> str:
        """Current switching state of a room: "comfort" or the setback mode."""
        state = self._stored["room_state"].get(room[CONF_ROOM_ID], {})
        return state.get("mode", "night") if state.get("active") else "comfort"

    def scheduled_target(
        self, room: dict[str, Any], entity_id: str, schedule: RoomSchedule | None = None
    ) -> float | None:
        """Setpoint a loop should have now by the schedule (None: no comfort known)."""
        schedule = schedule or self.schedule(room)
        comfort = schedule.comfort_for(entity_id)
        climate = self.hass.states.get(entity_id)
        if comfort is None or climate is None:
            return None
        attributes = climate.attributes
        state = self._stored["room_state"].get(room[CONF_ROOM_ID], {})
        target = comfort
        if state.get("active"):
            target = min(
                self._lowered_target(schedule, attributes, comfort, state.get("mode", "night")),
                comfort,
            )
        if (low := _float_or_none(attributes.get(ATTR_MIN_TEMP))) is not None:
            target = max(target, low)
        if (high := _float_or_none(attributes.get(ATTR_MAX_TEMP))) is not None:
            target = min(target, high)
        return target

    def override(self, room: dict[str, Any], entity_id: str) -> dict[str, Any] | None:
        """The temporary setpoint of a loop, while it still applies."""
        override = self._stored.get("overrides", {}).get(entity_id)
        if override is None or override.get("mode") != self.room_mode(room):
            return None
        return override

    def desired_target(self, room: dict[str, Any], entity_id: str) -> float | None:
        """Setpoint HA Climate wants on a loop right now."""
        if (override := self.override(room, entity_id)) is not None:
            return override["target"]
        return self.scheduled_target(room, entity_id)

    def _set_override(
        self, room: dict[str, Any], entity_id: str, target: float, by: str
    ) -> None:
        """Keep a setpoint until the next switching moment of the room."""
        scheduled = self.scheduled_target(room, entity_id)
        overrides: dict[str, Any] = self._stored.setdefault("overrides", {})
        if scheduled is None or same_temperature(target, scheduled):
            overrides.pop(entity_id, None)
        else:
            overrides[entity_id] = {
                "target": target,
                "mode": self.room_mode(room),
                "since": dt_util.now().isoformat(),
                "by": by,
            }
        self._async_save()

    async def async_resume_schedule(self, room: dict[str, Any] | None = None) -> None:
        """Drop temporary setpoints and put the thermostats back on the schedule."""
        overrides: dict[str, Any] = self._stored.setdefault("overrides", {})
        entities = room.get(CONF_ROOM_CLIMATES, []) if room else list(overrides)
        for entity_id in entities:
            overrides.pop(entity_id, None)
            self._guards.pop(entity_id, None)
        if room is None:
            self._guards.clear()
        self._async_save()
        await self._async_guard(dt_util.now(), resync=True)
        self.async_update_listeners()

    async def _async_guard(self, now: datetime, resync: bool = False) -> None:
        """Keep every floor heating loop on the setpoint HA Climate wants.

        A setpoint changed elsewhere (another card, an automation, the bus or a
        device reset) is set back, or kept until the next switching moment, and
        reported. ``resync`` sets everything back silently (e.g. after choosing
        "Automatisch").
        """
        if not self.guarding:
            return
        async with self._setback_lock:
            await self._async_guard_locked(dt_util.as_local(now), resync)

    async def _async_guard_locked(self, now: datetime, resync: bool) -> None:
        overrides: dict[str, Any] = self._stored.setdefault("overrides", {})
        known: dict[str, float] = self._stored.setdefault("known", {})
        changed = False
        for room in self.floor_rooms:
            schedule = self.schedule(room)
            mode = self.room_mode(room)
            state = self._stored["room_state"].get(room[CONF_ROOM_ID], {})
            for entity_id in room.get(CONF_ROOM_CLIMATES, []):
                override = overrides.get(entity_id)
                if override is not None and override.get("mode") != mode:
                    overrides.pop(entity_id)  # next switching moment: back to the schedule
                    override = None
                    changed = True
                climate = self.hass.states.get(entity_id)
                if climate is None or climate.state in (
                    STATE_UNAVAILABLE,
                    STATE_UNKNOWN,
                    HVACMode.OFF,
                ):
                    continue
                current = _float_or_none(climate.attributes.get(ATTR_TEMPERATURE))
                scheduled = self.scheduled_target(room, entity_id, schedule)
                if current is None or scheduled is None:
                    continue
                if state.get("active"):
                    # Keep the setback bookkeeping in line, so the morning
                    # restores the comfort temperature.
                    entry = {"original": schedule.comfort_for(entity_id), "applied": scheduled}
                    if state.setdefault("entities", {}).get(entity_id) != entry:
                        state["entities"][entity_id] = entry
                        changed = True
                desired = override["target"] if override else scheduled
                step = _float_or_none(climate.attributes.get(ATTR_TARGET_TEMP_STEP))
                written = self._written_at.get(entity_id)
                if (
                    not resync
                    and written is not None
                    and dt_util.utcnow() - written < GUARD_SETTLE
                    and not same_temperature(current, desired, step)
                ):
                    continue  # just set: give the thermostat time to report it
                action, guard = guard_action(
                    current, desired, known.get(entity_id), self._guards.get(entity_id), now, step
                )
                if resync and action != "ok":
                    action, guard = "sync", None
                if guard is None:
                    self._guards.pop(entity_id, None)
                else:
                    self._guards[entity_id] = guard
                if action == "ok":
                    if not same_temperature(known.get(entity_id), current, step):
                        self._remember(entity_id, current)
                elif action in ("sync", "retry"):
                    await self._async_set_temperature(entity_id, desired)
                elif action == "changed":
                    if self.manual_changes == "temporary":
                        overrides[entity_id] = {
                            "target": current,
                            "mode": mode,
                            "since": now.isoformat(),
                            "by": "extern",
                        }
                        self._remember(entity_id, current)
                        self._guards.pop(entity_id, None)
                        changed = True
                    else:
                        await self._async_set_temperature(entity_id, desired)
                    await self._async_report_change(room, climate, current, desired)
                elif action == "give_up":
                    await self._async_report_change(room, climate, current, desired, failed=True)
        if changed:
            self._async_save()

    async def _async_report_change(
        self,
        room: dict[str, Any],
        climate: Any,
        current: float,
        desired: float,
        failed: bool = False,
    ) -> None:
        """Notify that a thermostat was changed outside HA Climate."""
        entity_id = climate.entity_id
        name = climate.attributes.get("friendly_name", entity_id)
        who = "buiten HA Climate (een andere kaart, automatisering, de thermostaat of de bus)"
        user_id = climate.context.user_id if climate.context else None
        if user_id and (user := await self.hass.auth.async_get_user(user_id)):
            who = f"door {user.name} buiten HA Climate"
        kept = self.manual_changes == "temporary" and not failed
        if failed:
            outcome = (
                f"HA Climate heeft {GUARD_MAX_ATTEMPTS - 1}× geprobeerd hem terug te zetten naar "
                f"{_fmt(desired)}, maar de thermostaat springt steeds terug. Controleer de "
                "thermostaat of de actor (bijv. een setpoint die na een reset of "
                "ETS-download wordt overschreven)."
            )
        elif kept:
            outcome = (
                f"De waarde blijft staan tot het volgende schakelmoment; daarna volgt "
                f"{room[CONF_ROOM_NAME]} weer het schema."
            )
        else:
            outcome = f"HA Climate heeft hem teruggezet naar {_fmt(desired)}."
        message = (
            f"**{name}** ({room[CONF_ROOM_NAME]}) is {who} op {_fmt(current)} gezet. {outcome}"
        )
        persistent_notification.async_create(
            self.hass,
            message,
            title="HA Climate: thermostaat handmatig gewijzigd",
            notification_id=f"{DOMAIN}_manual_{entity_id}",
        )
        self.log_event(
            "manual",
            f"{name}: {_fmt(current)} {who}"
            + (" – terugzetten lukt niet" if failed else " – aangehouden" if kept else f" – teruggezet naar {_fmt(desired)}"),
            room[CONF_ROOM_ID],
        )
        self.hass.bus.async_fire(
            EVENT_MANUAL_CHANGE,
            {
                "entity_id": entity_id,
                "room_id": room[CONF_ROOM_ID],
                "room": room[CONF_ROOM_NAME],
                "temperature": current,
                "desired": desired,
                "action": "failed" if failed else "kept" if kept else "reverted",
                "user_id": user_id,
            },
        )

    def comfort_overview(self) -> list[dict[str, Any]]:
        """Comfort temperature of every room and thermostat (for the panel)."""
        result = []
        for room in self.rooms:
            schedule = self.schedule(room)
            loops = []
            for entity_id in room.get(CONF_ROOM_CLIMATES, []):
                info = self._climate_info(entity_id)
                loops.append(
                    {
                        "entity_id": entity_id,
                        "name": info.get("name", entity_id),
                        "own": schedule.loop_temps.get(entity_id),
                        "comfort": schedule.comfort_for(entity_id)
                        if schedule.comfort_for(entity_id) is not None
                        else self.comfort_target(entity_id),
                        "target": info.get("target_temperature"),
                        "step": info.get("step"),
                    }
                )
            result.append(
                {
                    "room_id": room[CONF_ROOM_ID],
                    "day_temp": schedule.day_temp,
                    "comfort": self.comfort_temperature(room),
                    "loops": loops,
                }
            )
        return result

    async def async_set_room_temperature(self, room: dict[str, Any], temperature: float) -> list[str]:
        """Set all floor heating loops of a room to one temperature."""
        changed = []
        for entity_id in room.get(CONF_ROOM_CLIMATES, []):
            info = self._climate_info(entity_id)
            if not info.get("available") or info.get("hvac_mode") == HVACMode.OFF:
                continue
            target = temperature
            if info.get("min_temp") is not None:
                target = max(target, info["min_temp"])
            if info.get("max_temp") is not None:
                target = min(target, info["max_temp"])
            if await self._async_set_temperature(entity_id, target):
                changed.append(entity_id)
                if self.guarding:
                    # A change in HA Climate itself holds until the next switching moment.
                    self._set_override(room, entity_id, target, "ha_climate")
        self.async_update_listeners()
        return changed

    async def async_airco(
        self,
        room: dict[str, Any],
        mode: str | None = None,
        temperature: float | None = None,
        entity_ids: list[str] | None = None,
    ) -> None:
        """Control the aircos of a room: mode off/cool/boost and/or temperature."""
        aircos = [
            e for e in room.get(CONF_ROOM_AIRCOS, []) if entity_ids is None or e in entity_ids
        ]
        if not aircos:
            raise HomeAssistantError("Deze kamer heeft geen airco")
        comfort = self.comfort_temperature(room)
        for entity_id in aircos:
            info = self._climate_info(entity_id)
            modes = info.get("hvac_modes") or []
            target = temperature
            if mode == "off":
                await self._async_call_climate(
                    SERVICE_SET_HVAC_MODE, entity_id, {ATTR_HVAC_MODE: HVACMode.OFF}
                )
                continue
            if mode == "cool":
                if modes and HVACMode.COOL not in modes:
                    raise HomeAssistantError(f"{entity_id} kan niet koelen")
                await self._async_call_climate(
                    SERVICE_SET_HVAC_MODE, entity_id, {ATTR_HVAC_MODE: HVACMode.COOL}
                )
                if target is None and info.get("target_temperature") is None:
                    target = AIRCO_DEFAULT_COOL_TEMP
            elif mode == "boost":
                if modes and HVACMode.HEAT not in modes:
                    raise HomeAssistantError(f"{entity_id} kan niet verwarmen")
                await self._async_call_climate(
                    SERVICE_SET_HVAC_MODE, entity_id, {ATTR_HVAC_MODE: HVACMode.HEAT}
                )
                if target is None:
                    # Quickly heat to the room's comfort temperature (+0.5 °C margin).
                    target = (comfort or info.get("target_temperature") or 21.0) + 0.5
            if target is not None:
                await self._async_call_climate(
                    SERVICE_SET_TEMPERATURE, entity_id, {ATTR_TEMPERATURE: target}
                )
        self.async_update_listeners()

    async def _async_call_climate(
        self, service: str, entity_id: str, data: dict[str, Any]
    ) -> None:
        await self.hass.services.async_call(
            CLIMATE_DOMAIN, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
        )

    def comfort_target(self, entity_id: str) -> float | None:
        """Return the comfort target of a loop (the original one during setback)."""
        for state in self._stored["room_state"].values():
            if state.get("active") and entity_id in state.get("entities", {}):
                return state["entities"][entity_id]["original"]
        climate = self.hass.states.get(entity_id)
        if climate is None:
            return None
        return _float_or_none(climate.attributes.get(ATTR_TEMPERATURE))

    def room_status(self, room: dict[str, Any]) -> str:
        """Return a single status for a room."""
        room_id = room[CONF_ROOM_ID]
        measured = self.room_measurements(room)
        if not measured["loops"]:
            return self._airco_room_status(room, measured)
        if not any(loop.get("available") for loop in measured["loops"]):
            return "unavailable"
        if self.room_has_fireplace(room) and self.fireplace.active:
            return "fireplace"
        state = self._stored["room_state"].get(room_id, {})
        if state.get("active"):
            mode = state.get("mode", "night")
            if "vacation" in mode:
                return "vacation"
            if "away" in mode:
                return "away"
            return "partial" if mode == "partial" else "setback"
        now = dt_util.now()
        back = self._presence_back(self.presence(now))
        if back is not None and now < back:
            return "preheating"  # warming up for whoever comes home
        restored_at = dt_util.parse_datetime(state.get("restored_at") or "")
        schedule = self.schedule(room)
        if schedule.optimum_start and restored_at is not None:
            now = dt_util.now()
            window_start, _, comfort = self._night_window(room, now, record=False)
            if window_start <= restored_at <= now < comfort:
                return "preheating"
        if measured["heating"]:
            return "heating"
        if all(loop.get("hvac_mode") == HVACMode.OFF for loop in measured["loops"]):
            return "off"
        return "idle"

    # ------------------------------------------------------------------
    # Away / vacation
    # ------------------------------------------------------------------
    def presence(self, now: datetime | None = None) -> dict[str, Any]:
        """Return whether the house is home, partly home, away or on vacation, and why.

        Automatically the house is only home or away: away when every chosen
        person / tracker has been away for at least the delay, so a short walk
        with the dog does not lower anything. Unknown or unavailable trackers
        count as home (better warm than cold).

        By hand: home, away, vacation (until a moment) or partly home. Partly
        home ends by itself as soon as somebody else comes home, and at
        midnight; when everybody leaves it still becomes away after the delay.
        """
        now = now or dt_util.now()
        people = self._people()
        auto = self._auto_presence(people, now)
        override = self._stored.get("presence")
        if override:
            until = dt_util.parse_datetime(override.get("until") or "")
            home_now = sum(1 for p in people if p["home"])
            ended = until is not None and until <= now
            if override["mode"] == "partial" and home_now > override.get("home_count", home_now):
                ended = True
                self.log_event("settings", "Deels thuis beëindigd: er kwam iemand thuis")
            if ended:
                self._stored["presence"] = override = None
                self._async_save()
        if not override:
            return self._with_return(auto)
        if override["mode"] == "partial" and auto["mode"] == "away":
            return self._with_return({**auto, "partial": True})
        return {
            **auto,
            "mode": override["mode"],
            "source": "manual",
            "until": override.get("until"),
            "since": override.get("since"),
            "away_at": auto["away_at"] if override["mode"] == "partial" else None,
            "return_at": None,
        }

    def _with_return(self, presence: dict[str, Any]) -> dict[str, Any]:
        """Add when somebody is expected home again while everybody is away.

        Everybody gone automatically is a working day or an afternoon out:
        somebody is home again at the usual return time (longer absences use
        vacation), so the house is warm by then instead of only after arrival.
        """
        presence["return_at"] = None
        value = self.config.get(CONF_AWAY_RETURN, DEFAULT_AWAY_RETURN)
        since = dt_util.parse_datetime(presence.get("since") or "")
        if presence["mode"] == "away" and value and since is not None:
            presence["return_at"] = expected_return(
                dt_util.as_local(since), parse_time(value)
            ).isoformat()
        return presence

    def _auto_presence(self, people: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
        result = {"mode": "home", "source": "auto" if people else "none", "until": None,
                  "since": None, "away_at": None, "people": people}
        # When each person left, kept while they move between zones (work → shop).
        for p in people:
            if p["home"]:
                self._left_at.pop(p["entity_id"], None)
            else:
                self._left_at.setdefault(
                    p["entity_id"], dt_util.parse_datetime(p["since"] or "") or now
                )
        if not people or any(p["home"] for p in people):
            return result
        delay = timedelta(minutes=float(self.config.get(CONF_AWAY_DELAY, DEFAULT_AWAY_DELAY)))
        # The delay counts from the last person who left.
        since = max(self._left_at[p["entity_id"]] for p in people)
        result["since"] = since.isoformat()
        if now - since >= delay:
            result["mode"] = "away"
        else:
            result["away_at"] = (since + delay).isoformat()
        return result

    def _people(self) -> list[dict[str, Any]]:
        people = []
        for entity_id in self.config.get(CONF_AWAY_ENTITIES) or []:
            state = self.hass.states.get(entity_id)
            value = state.state if state else None
            people.append(
                {
                    "entity_id": entity_id,
                    "name": state.attributes.get("friendly_name", entity_id) if state else entity_id,
                    "state": value,
                    # Unknown counts as home: never lower because a tracker is offline.
                    "home": value is None or value in HOME_STATES or value in (STATE_UNAVAILABLE, STATE_UNKNOWN),
                    "since": state.last_changed.isoformat() if state else None,
                }
            )
        return people

    async def async_set_presence(self, mode: str, until: datetime | None = None) -> None:
        """Choose home / away / vacation by hand, or "auto" to follow the trackers."""
        if mode == "auto":
            self._stored["presence"] = None
        else:
            now = dt_util.now()
            if mode == "partial" and until is None:
                # Partly home is for today: it never lingers into the next day.
                until = dt_util.start_of_local_day(now) + timedelta(days=1)
            self._stored["presence"] = {
                "mode": mode,
                "until": until.isoformat() if until else None,
                "since": now.isoformat(),
                # Partly home ends when more people are home than now.
                "home_count": sum(1 for p in self._people() if p["home"]),
            }
        self.log_event(
            "settings",
            {"auto": "Aanwezigheid: automatisch", "home": "Aanwezigheid: thuis",
             "away": "Afwezig ingeschakeld", "vacation": "Vakantie ingeschakeld",
             "partial": "Deels thuis ingeschakeld"}[mode]
            + (f" tot {dt_util.as_local(until).strftime('%d-%m %H:%M')}" if until and mode != "partial" else ""),
        )
        # Choosing a mode by hand puts every thermostat back on the schedule.
        self._stored["overrides"] = {}
        self._guards.clear()
        self._async_save()
        await self._async_tick(dt_util.now(), resync=True)

    def _room_away(self, room: dict[str, Any], presence: dict[str, Any], now: datetime) -> str | None:
        """"away", "vacation" or None for one room (a vacation ends early enough to warm up)."""
        mode = presence["mode"]
        if mode == "partial":
            return "partial" if self.schedule(room).partial_offset < 0 else None
        if mode not in ("away", "vacation"):
            return None
        back = self._presence_back(presence)
        if back is None:
            return mode
        room_id = room[CONF_ROOM_ID]
        if self._warmup_for.get(room_id) == back:
            return None
        plan = self.preheat_plan(room)
        default = DEFAULT_AWAY_LEAD if mode == "away" else DEFAULT_VACATION_LEAD
        lead = plan.lead if plan else default
        if now < back - lead:
            return mode
        self._warmup_for[room_id] = back
        return None

    @staticmethod
    def _presence_back(presence: dict[str, Any]) -> datetime | None:
        """When somebody is expected home: the usual return time or the chosen end."""
        if presence["mode"] not in ("away", "vacation"):
            return None
        return dt_util.parse_datetime(presence.get("return_at") or presence.get("until") or "")

    # ------------------------------------------------------------------
    # Aircos: schedule / presence control
    # ------------------------------------------------------------------
    def occupied(self, room: dict[str, Any], now: datetime | None = None) -> bool | None:
        """Someone is in the room: a sensor is on, or was on within the timeout.

        None when the room has no occupancy sensors.
        """
        sensors = room.get(CONF_ROOM_OCCUPANCY) or []
        if not sensors:
            return None
        now = now or dt_util.now()
        timeout = timedelta(minutes=float(room.get(CONF_OCCUPANCY_TIMEOUT) or DEFAULT_OCCUPANCY_TIMEOUT))
        for entity_id in sensors:
            state = self.hass.states.get(entity_id)
            if state is not None and state.state == STATE_ON:
                return True
            seen = self._occupied_at.get(entity_id)
            if seen is not None and now - seen < timeout:
                return True
        return False

    @callback
    def _async_occupancy_changed(self, event: Event) -> None:
        """Remember when a sensor was last on (it may switch off right after)."""
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if (old is not None and old.state == STATE_ON) or (new is not None and new.state == STATE_ON):
            self._occupied_at[event.data["entity_id"]] = dt_util.utcnow()

    def airco_status(self, room: dict[str, Any]) -> dict[str, Any]:
        """Control state of a room's aircos for the panel."""
        stored = self._stored["airco"].get(room[CONF_ROOM_ID], {})
        return {
            "mode": room.get(CONF_AIRCO_MODE) or "manual",
            "on": stored.get("desired"),
            "until": stored.get("until"),
            "occupied": self.occupied(room),
            "boost_hours": float(room.get(CONF_AIRCO_BOOST) or DEFAULT_AIRCO_BOOST),
        }

    def _airco_comfort_now(self, room: dict[str, Any], now: datetime) -> bool:
        """In schedule mode: is it (almost) a comfort period?"""
        window_start, _, comfort = self._night_window(room, now, record=False)
        switch_on = comfort - timedelta(minutes=AIRCO_SCHEDULE_LEAD)
        return not (window_start <= now < switch_on)

    def _airco_room_status(self, room: dict[str, Any], measured: dict[str, Any]) -> str:
        aircos = [a for a in measured["aircos"] if a.get("available")]
        if not aircos:
            return "unavailable"
        if any(a.get("hvac_action") in HEATING_ACTIONS for a in aircos):
            return "heating"
        if any(a.get("hvac_action") == "cooling" for a in aircos):
            return "cooling"
        if all(a.get("hvac_mode") == HVACMode.OFF for a in aircos):
            presence = self.presence()
            return presence["mode"] if presence["mode"] in ("away", "vacation") else "off"
        return "idle"

    async def async_airco_presence(self, room: dict[str, Any], hours: float) -> None:
        """"Ik ben er": keep the aircos on for some hours (0 = switch off now)."""
        state = self._stored["airco"].setdefault(room[CONF_ROOM_ID], {"desired": None, "until": None})
        now = dt_util.now()
        state["until"] = (now + timedelta(hours=hours)).isoformat() if hours > 0 else None
        if hours <= 0:
            # Switched off by hand: ignore the occupancy sensor for a while.
            timeout = float(room.get(CONF_OCCUPANCY_TIMEOUT) or DEFAULT_OCCUPANCY_TIMEOUT)
            state["stopped"] = now.isoformat()
            state["quiet_until"] = (now + timedelta(minutes=timeout)).isoformat()
        self._async_save()
        await self._async_evaluate_aircos(now)
        self.async_update_listeners()

    async def _async_evaluate_aircos(self, now: datetime) -> None:
        """Switch aircos on/off for rooms in schedule or presence mode.

        Only changes are acted on, so a hand-made change stays until the next
        change. An airco switched on by hand in a controlled room counts as
        "Ik ben er" and goes off again once nobody is there.
        """
        presence = self.presence(now)["mode"]
        away = presence in ("away", "vacation")
        changed = False
        for room in self.rooms:
            aircos = room.get(CONF_ROOM_AIRCOS) or []
            if not aircos:
                continue
            room_id = room[CONF_ROOM_ID]
            state = self._stored["airco"].setdefault(room_id, {"desired": None, "until": None})
            infos = [self._climate_info(e) for e in aircos]
            running = any(
                i.get("available") and i.get("hvac_mode") not in (HVACMode.OFF, None) for i in infos
            )
            mode = room.get(CONF_AIRCO_MODE) or "manual"
            if mode == "manual" or not self.room_enabled(room_id):
                if away and self.config.get(CONF_AWAY_AIRCOS_OFF, True):
                    if running and not state.get("away_off"):
                        await self._async_airco_switch(room, infos, False)
                        self.log_event("airco", f"Airco {room[CONF_ROOM_NAME]} uit: iedereen weg", room_id)
                    state["away_off"] = True
                else:
                    state["away_off"] = False
                continue
            until = dt_util.parse_datetime(state.get("until") or "")
            if until is not None and until <= now:
                state["until"] = until = None
                changed = True
            stopped = dt_util.parse_datetime(state.pop("stopped", None) or "")
            quiet = dt_util.parse_datetime(state.get("quiet_until") or "")
            if quiet is not None and quiet <= now:
                state.pop("quiet_until", None)
                quiet = None
            if mode == "presence":
                want = (quiet is None and bool(self.occupied(room, now))) or until is not None
                if stopped is not None:
                    want = False
            else:
                want = self._airco_comfort_now(room, now) or until is not None
            want = want and not away
            if running and not want and not state.get("desired") and stopped is None and not away:
                # Switched on by hand: let it run, but switch it off when nobody is there.
                boost = float(room.get(CONF_AIRCO_BOOST) or DEFAULT_AIRCO_BOOST)
                state["until"] = (now + timedelta(hours=boost)).isoformat()
                state["desired"] = True
                changed = True
                continue
            if want != state.get("desired") or (stopped is not None and running):
                await self._async_airco_switch(room, infos, want)
                state["desired"] = want
                changed = True
        if changed:
            self._async_save()

    async def _async_airco_switch(
        self, room: dict[str, Any], infos: list[dict[str, Any]], on: bool
    ) -> None:
        """Switch aircos off, or on to heat to the comfort temperature (heating season only)."""
        if on:
            outside = self.outdoor_temperature()
            if outside is not None and outside >= self.heating_limit:
                return  # no heating needed; cooling stays a manual choice
            target = self.comfort_temperature(room)
        for info in infos:
            if not info.get("available"):
                continue
            entity_id = info["entity_id"]
            try:
                if not on:
                    if info.get("hvac_mode") != HVACMode.OFF:
                        await self._async_call_climate(
                            SERVICE_SET_HVAC_MODE, entity_id, {ATTR_HVAC_MODE: HVACMode.OFF}
                        )
                    continue
                modes = info.get("hvac_modes") or []
                if modes and HVACMode.HEAT not in modes:
                    continue
                if info.get("hvac_mode") != HVACMode.HEAT:
                    await self._async_call_climate(
                        SERVICE_SET_HVAC_MODE, entity_id, {ATTR_HVAC_MODE: HVACMode.HEAT}
                    )
                temp = target if target is not None else info.get("target_temperature") or 20.0
                await self._async_call_climate(
                    SERVICE_SET_TEMPERATURE, entity_id, {ATTR_TEMPERATURE: temp}
                )
            except (HomeAssistantError, ValueError) as err:
                _LOGGER.warning("Could not switch airco %s: %s", entity_id, err)

    # ------------------------------------------------------------------
    # Fireplace
    # ------------------------------------------------------------------
    @callback
    def _async_fireplace_state_changed(self, _event: Event) -> None:
        self._evaluate_fireplace(dt_util.now())
        self.async_update_listeners()

    def _evaluate_fireplace(self, now: datetime) -> None:
        entity_id = self.config.get(CONF_FIREPLACE_CLIMATE)
        if not entity_id:
            return
        climate = self.hass.states.get(entity_id)
        if climate is None:
            self.fireplace.update(now, None, None, None)
            return
        current = _float_or_none(climate.attributes.get(ATTR_CURRENT_TEMPERATURE))
        if (sensor_id := self.config.get(CONF_FIREPLACE_TEMP_SENSOR)) and (
            sensor := self.hass.states.get(sensor_id)
        ):
            current = _float_or_none(sensor.state)
        self.fireplace.update(
            now,
            current,
            self.comfort_target(entity_id),
            climate.attributes.get(ATTR_HVAC_ACTION),
        )

    def fireplace_minutes_today(self) -> int:
        """Return the number of minutes the fireplace burned today."""
        return int(self._stored["fireplace_minutes"].get(dt_util.now().date().isoformat(), 0))

    def fireplace_recent(self, days: int = 7) -> dict[str, int]:
        """Fireplace minutes of the last days (only days with minutes)."""
        cutoff = (dt_util.now().date() - timedelta(days=days)).isoformat()
        return {
            day: int(minutes)
            for day, minutes in sorted(self._stored["fireplace_minutes"].items())
            if day > cutoff and minutes
        }

    def clear_fireplace_day(self, day: date) -> None:
        """Forget a wrongly detected fireplace day (e.g. after a lower setpoint)."""
        self._stored["fireplace_minutes"].pop(day.isoformat(), None)
        if day == dt_util.now().date():
            self.fireplace.reset()
        self._advice = None
        self._async_save()
        self.async_update_listeners()

    # ------------------------------------------------------------------
    # Baseline & history
    # ------------------------------------------------------------------
    def _excluded_days(self) -> tuple[set[date], set[date]]:
        return (
            fireplace_excluded_days(
                self._stored["fireplace_minutes"], FIREPLACE_EXCLUDE_MINUTES
            ),
            {date.fromisoformat(d) for d in self._stored["setback_dates"]},
        )

    # ---- permanent daily store -------------------------------------
    def _store_records(self, records: list[DayRecord]) -> int:
        """Merge daily statistics into the permanent store; returns new days."""
        days: dict[str, list[float | None]] = self._history["days"]
        new = 0
        for record in records:
            key = record.day.isoformat()
            old = days.get(key, [None, None])
            mean = record.mean_temperature if record.mean_temperature is not None else old[0]
            gas = record.gas if record.gas is not None else old[1]
            value = [
                round(mean, 3) if mean is not None else None,
                round(gas, 4) if gas is not None else None,
            ]
            if key not in days:
                new += 1
            if days.get(key) != value:
                days[key] = value
        if records:
            self._async_save_history()
        return new

    def _stored_records(self, start: date, end: date) -> list[DayRecord]:
        """Daily records from the permanent store for start ≤ day < end."""
        records = []
        for key, (mean, gas) in sorted(self._history["days"].items()):
            day = date.fromisoformat(key)
            if start <= day < end:
                records.append(DayRecord(day=day, mean_temperature=mean, gas=gas))
        return records

    async def _async_sync_days(self, days: int | None = None, start: datetime | None = None) -> None:
        """Copy daily statistics from the recorder into the permanent store."""
        cfg = self.config
        records = await async_daily_history(
            self.hass, cfg[CONF_OUTDOOR_SENSOR], cfg[CONF_GAS_SENSOR], days=days, start=start
        )
        self._store_records(records)

    @property
    def overlap_start(self) -> date | None:
        """First day on which both the outdoor and the gas sensor have data."""
        value = self._history.get("overlap_start")
        return date.fromisoformat(value) if value else None

    # ---- recalculation ---------------------------------------------
    async def async_recalculate(self) -> BaselineResult | None:
        """Full recalculation: gas baseline from LTS and thermal backfill."""
        async with self._recalculate_lock:
            result = await self.async_recalculate_baseline(full=True)
            await self.async_backfill_thermal()
        await self.async_request_refresh()
        return result

    async def async_recalculate_baseline(self, full: bool = False) -> BaselineResult | None:
        """Recalculate the baseline from all stored days since the sensor overlap.

        With ``full`` (or when nothing is stored yet) the complete long-term
        statistics history is read from the first day both sensors have data;
        otherwise only the last few days are synced into the permanent store.
        """
        cfg = self.config
        today = dt_util.now().date()
        try:
            if full or not self._history["days"] or self.overlap_start is None:
                overlap = await async_first_overlap(
                    self.hass, cfg[CONF_OUTDOOR_SENSOR], cfg[CONF_GAS_SENSOR]
                )
                if overlap is not None:
                    self._history["overlap_start"] = overlap.date().isoformat()
                    await self._async_sync_days(start=overlap)
            else:
                await self._async_sync_days(days=7)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Reading long-term statistics failed")

        # Days before the overlap can exist in the store (from earlier
        # versions); the baseline only uses days where both sensors had data.
        start = self.overlap_start or (
            min((date.fromisoformat(d) for d in self._history["days"]), default=today)
        )
        # Only days before the savings start count: the baseline describes the
        # house *before* the measures, so it stays fixed once measuring starts.
        end = self.baseline_end
        window = int(cfg.get(CONF_BASELINE_DAYS) or DEFAULT_BASELINE_DAYS)
        if window > 0:
            start = max(start, end - timedelta(days=window))
        records = self._stored_records(start, end)

        fireplace_days, setback_days = self._excluded_days()
        result = calculate_baseline(
            records,
            heating_limit=self.heating_limit,
            fireplace_days=fireplace_days,
            setback_days=setback_days,
            min_degree_days=BASELINE_MIN_DEGREE_DAYS,
            min_days=BASELINE_MIN_DAYS,
            limits=self._limits(records),
        )
        previous = self.baseline
        if result.reliable or previous is None or not previous.reliable:
            # Keep a previous reliable baseline when too few clean days remain
            # (e.g. when the night setback has been running for a long time).
            self.baseline = result if result.is_valid or previous is None else previous
            self.baseline_updated = dt_util.now()
            self._stored["baseline"] = {
                **_baseline_to_dict(self.baseline),
                "updated": self.baseline_updated.isoformat(),
                "window_start": start.isoformat(),
                "days_available": len(records),
            }
        else:
            _LOGGER.info(
                "Only %s usable days found, keeping previous baseline", result.days_used
            )
        self._backfill_savings(self._stored_records(self._measurement_start(), today))
        self._async_save()
        _LOGGER.debug("Baseline: %s", self.baseline)
        self.async_update_listeners()
        return self.baseline

    # ---- baseline & savings period -----------------------------------
    @property
    def baseline_end(self) -> date:
        """First day that is *not* part of the baseline (the savings start)."""
        today = dt_util.now().date()
        start = self.savings_start
        return min(start, today) if start is not None else today

    @property
    def effective_baseline(self) -> float | None:
        """Baseline used for the expected gas usage."""
        return self.baseline.m3_per_degree_day if self.baseline else None

    @property
    def savings_start(self) -> date | None:
        """First day of the savings measurement (configurable)."""
        value = self.config.get(CONF_SAVINGS_START)
        if not value:
            return None
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None

    def _measurement_start(self) -> date:
        """Savings are counted from the configured start (or installation)."""
        return self.savings_start or date.fromisoformat(self._stored["installed_on"])

    @property
    def indoor_correction(self) -> bool:
        """Whether degree days are corrected for the indoor target temperature."""
        return bool(self.config.get(CONF_DD_INDOOR_CORRECTION, False))

    @property
    def reference_temperature(self) -> float:
        """Comfort temperature of the baseline period (reference of the correction)."""
        value = _float_or_none(self.config.get(CONF_DD_REFERENCE_TEMP))
        return value if value is not None else DEFAULT_DD_REFERENCE_TEMP

    def indoor_day(self, day: date) -> tuple[float | None, float | None]:
        """Mean measured and target indoor temperature of a day."""
        log = self._history["indoor"].get(day.isoformat())
        if not log:
            return None, None
        measured = log[0] / log[1] if log[1] else None
        target = log[2] / log[3] if log[3] else None
        return measured, target

    def comfort_day(self, day: date) -> float | None:
        """Mean comfort (day) temperature of a day, without the night setback."""
        log = self._history["indoor"].get(day.isoformat())
        if not log or len(log) < 6 or not log[5]:
            return None
        return log[4] / log[5]

    def heating_limit_for(self, day: date) -> float:
        """Heating limit of a day, corrected for the comfort temperature if enabled.

        Days without a logged comfort temperature (e.g. before installation)
        count as heated to the reference temperature, i.e. they are not shifted,
        so the baseline period and later days use the same rule.
        """
        if not self.indoor_correction:
            return self.heating_limit
        return corrected_heating_limit(
            self.heating_limit, self.comfort_day(day), self.reference_temperature
        )

    def _limits(self, records: list[DayRecord]) -> dict[date, float] | None:
        if not self.indoor_correction:
            return None
        return {r.day: self.heating_limit_for(r.day) for r in records}

    def baseline_info(self) -> dict[str, Any]:
        """Describe the period the baseline is based on."""
        stored = self._stored.get("baseline") or {}
        return {
            "overlap_start": self._history.get("overlap_start"),
            "window_start": stored.get("window_start"),
            "days_available": stored.get("days_available"),
            "days_stored": len(self._history["days"]),
            "effective": self.effective_baseline,
            "baseline_end": self.baseline_end.isoformat(),
            "savings_start": self.savings_start.isoformat() if self.savings_start else None,
            "measurement_start": self._measurement_start().isoformat(),
            "indoor_correction": self.indoor_correction,
            "reference_temperature": self.reference_temperature,
        }

    def _fireplace_entity_id(self) -> str | None:
        registry = er.async_get(self.hass)
        return registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{self.config_entry.entry_id}_fireplace_active"
        )

    async def async_backfill_thermal(self, room_ids: list[str] | None = None) -> None:
        """Learn from the recorder history of the rooms' climate entities."""
        outdoor = self.config[CONF_OUTDOOR_SENSOR]
        for room in self.floor_rooms:
            room_id = room[CONF_ROOM_ID]
            if room_ids is not None and room_id not in room_ids:
                continue
            fireplace = self._fireplace_entity_id() if self.room_has_fireplace(room) else None
            try:
                observations, summary = await async_backfill_observations(
                    self.hass,
                    room.get(CONF_ROOM_CLIMATES, []),
                    outdoor,
                    fireplace,
                    aircos=room.get(CONF_ROOM_AIRCOS, []),
                    valves=room.get(CONF_ROOM_VALVES, []),
                )
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Reading recorder history for %s failed", room[CONF_ROOM_NAME])
                continue
            model = self.model(room_id)
            summary["new"] = model.merge(observations)
            model.backfill = summary
            _LOGGER.debug(
                "Backfill %s: %s windows, %s new", room[CONF_ROOM_NAME],
                summary.get("windows", 0), summary["new"],
            )
        self._async_save_history()
        self.async_update_listeners()

    def model_status(self, room_id: str) -> dict[str, Any]:
        """Return the learning status of a room's model."""
        model = self.model(room_id)
        estimate = model.estimate
        summary = model.summary()
        return {
            **summary,
            "stage": model_stage(estimate, summary["data_points"]),
            "confidence": estimate.confidence,
            "cooling_confidence": estimate.cooling_confidence,
            "heating_confidence": estimate.heating_confidence,
            "cooling_coefficient": estimate.cooling_coefficient,
            "heating_power": estimate.heating_power,
            "time_constant": estimate.time_constant,
            "backfill": model.backfill,
        }

    def _backfill_savings(self, records: list[DayRecord]) -> None:
        """Store the savings of every completed day since installation."""
        baseline = self.effective_baseline
        if baseline is None:
            return
        start = self._measurement_start()
        today = dt_util.now().date()
        for record in records:
            if record.day < start or record.day >= today:
                continue
            saved = gas_savings(
                expected_gas(
                    baseline,
                    degree_days(record.mean_temperature, self.heating_limit_for(record.day)),
                ),
                record.gas,
            )
            if saved is not None:
                self._stored["savings"][record.day.isoformat()] = saved

    def gas_cost(self, gas: float | None, price: float, fixed: float) -> float | None:
        """Total gas costs of a day: variable usage plus fixed delivery costs."""
        if gas is None:
            return None
        return gas * price + fixed

    def _day_rows(self, records: list[DayRecord], include_today: bool) -> list[dict[str, Any]]:
        """Per-day analytics rows (charts and CSV export)."""
        today = dt_util.now().date()
        baseline = self.effective_baseline
        fireplace_days, setback_days = self._excluded_days()
        events = self.events_by_day()
        price = self.data.gas_price if self.data else self._gas_price()[0]
        fixed = self.data.fixed_costs if self.data else self._fixed_costs()
        start = self._measurement_start()
        rows: list[dict[str, Any]] = []
        cumulative = 0.0
        boiler = self.boiler_configured

        def row(day: date, mean, dd, gas, expected, saved, **extra) -> dict[str, Any]:
            nonlocal cumulative
            counting = day >= start
            if counting:
                cumulative += saved or 0.0
            indoor, target = self.indoor_day(day)
            return {
                "date": day.isoformat(),
                "mean_temperature": mean,
                "indoor_temperature": indoor,
                "indoor_target": target,
                "indoor_comfort": self.comfort_day(day),
                "heating_limit": self.heating_limit_for(day),
                "degree_days": dd,
                "gas": gas,
                "expected": expected,
                "saved": saved,
                "saved_eur": money(saved, price),
                "cumulative_saved": cumulative if counting else None,
                "cumulative_saved_eur": cumulative * price if counting else None,
                "cost_variable": money(gas, price),
                "cost_fixed": fixed if gas is not None else None,
                "cost": self.gas_cost(gas, price, fixed),
                "fireplace": day in fireplace_days,
                "fireplace_minutes": int(
                    self._stored["fireplace_minutes"].get(day.isoformat(), 0)
                ),
                "setback": day in setback_days,
                "events": [
                    {"time": e["ts"], "type": e["type"], "text": e["text"]}
                    for e in events.get(day.isoformat(), [])
                ],
                **({"boiler": self.boiler_day(day)} if boiler else {}),
                **extra,
            }

        for record in records:
            dd = degree_days(record.mean_temperature, self.heating_limit_for(record.day))
            expected = expected_gas(baseline, dd)
            rows.append(
                row(record.day, record.mean_temperature, dd, record.gas, expected,
                    gas_savings(expected, record.gas))
            )
        if include_today and self.data is not None:
            rows.append(
                row(
                    today,
                    self.data.mean_temp_today,
                    self.data.degree_days_today,
                    self.data.gas_today,
                    self.data.expected_today,
                    self.data.saved_today,
                    partial=True,
                )
            )
            rows[-1]["fireplace"] = self.fireplace_minutes_today() >= FIREPLACE_EXCLUDE_MINUTES
        return rows

    async def async_history(self, days: int) -> list[dict[str, Any]]:
        """Return per-day analytics for the panel (oldest first, today last)."""
        today = dt_util.now().date()
        try:
            await self._async_sync_days(days=days)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Could not sync recent statistics", exc_info=True)
        return self._day_rows(
            self._stored_records(today - timedelta(days=days), today), include_today=True
        )

    def lowered_share(self, moment: datetime) -> float:
        """Share of the loops lowered at ``moment`` according to the current schedules.

        Only days on which the setback was actually active count.
        """
        moment = dt_util.as_local(moment)
        if moment.date().isoformat() not in self._stored["setback_dates"]:
            return 0.0
        total = lowered = 0
        for room in self.floor_rooms:
            weight = max(1, len(room.get(CONF_ROOM_CLIMATES, [])))
            total += weight
            if not self.room_enabled(room[CONF_ROOM_ID]):
                continue
            schedule = self.schedule(room)
            if schedule.periods:
                gap = comfort_gap(moment, schedule.periods)
                active = gap is not None and gap[0] <= moment < gap[1]
            else:
                start, end = night_period(moment, schedule.start, schedule.end)
                active = start <= moment < end
            if active:
                lowered += weight
        return lowered / total if total else 0.0

    async def async_hourly(self, day: date) -> dict[str, Any]:
        """Gas per hour vs. expected, from the previous noon until the end of ``day``.

        Shows what a setback saves during the night and what the reheat costs.
        """
        baseline = self.effective_baseline
        start = dt_util.start_of_local_day(day) - timedelta(hours=12)
        end = min(dt_util.start_of_local_day(day + timedelta(days=1)), dt_util.now())
        if baseline is None or end <= start:
            return {"hours": [], "summary": None, "baseline": baseline}
        cfg = self.config
        hours = await async_hourly(
            self.hass, cfg[CONF_OUTDOOR_SENSOR], cfg[CONF_GAS_SENSOR], start, end
        )
        try:
            learned = await self._async_hourly_profile()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Could not learn the hourly profile", exc_info=True)
            learned = None
        profile, profile_days = learned if learned else (None, 0)

        def day_temperature(value: date) -> float | None:
            record = self._history["days"].get(value.isoformat())
            return record[0] if record and value < dt_util.now().date() else None

        # Half past the hour: whether the hour was (mostly) lowered.
        result = hourly_comparison(
            hours,
            baseline,
            self.heating_limit_for,
            lambda hour: self.lowered_share(hour + timedelta(minutes=30)),
            profile=profile,
            day_temperature=day_temperature,
        )
        return {
            **result,
            "baseline": baseline,
            "day": day.isoformat(),
            "profile_days": profile_days,
        }

    async def _async_hourly_profile(self) -> tuple[list[float], int] | None:
        """How the house spread its gas over the day before the measurement.

        Learned from the hourly statistics of the baseline period (at most the
        last 90 days of it), without setback and fireplace days; cached until
        the baseline period changes.
        """
        b = self.baseline
        if b is None or b.first_day is None or b.last_day is None:
            return None
        first = max(b.first_day, b.last_day - timedelta(days=90))
        fireplace, setback = self._excluded_days()
        key = (first, b.last_day, self.heating_limit, self.indoor_correction)
        if self._profile_cache is not None and self._profile_cache[0] == key:
            return self._profile_cache[1]
        cfg = self.config
        hours = await async_hourly(
            self.hass,
            cfg[CONF_OUTDOOR_SENSOR],
            cfg[CONF_GAS_SENSOR],
            dt_util.start_of_local_day(first),
            dt_util.start_of_local_day(b.last_day + timedelta(days=1)),
        )
        result = hourly_profile(hours, self.heating_limit_for, fireplace | setback)
        self._profile_cache = (key, result)
        return result

    def export_rows(self) -> list[dict[str, Any]]:
        """All permanently stored days (for the CSV export)."""
        today = dt_util.now().date()
        start = min(
            (date.fromisoformat(d) for d in self._history["days"]), default=today
        )
        return self._day_rows(self._stored_records(start, today), include_today=True)

    # ---- room ranking -------------------------------------------------
    def room_ranking(self, days: int = RANKING_DAYS) -> list[dict[str, Any]]:
        """Rank rooms from least to most efficient (heat loss and heating share)."""
        cutoff = int((dt_util.utcnow() - timedelta(days=days)).timestamp())
        values = []
        info = {}
        for room in self.floor_rooms:
            room_id = room[CONF_ROOM_ID]
            model = self.model(room_id)
            recent = [o for o in model.observations if o.start >= cutoff]
            duty = sum(o.duty for o in recent) / len(recent) if recent else None
            values.append((room_id, model.estimate.cooling_coefficient, duty))
            info[room_id] = {"name": room[CONF_ROOM_NAME], "windows": len(recent)}
        return [
            {
                "room_id": r.room_id,
                "name": info[r.room_id]["name"],
                "rank": r.rank,
                "heat_loss": r.heat_loss,
                "duty": r.duty,
                "score": r.score,
                "label": r.label,
                "tags": r.tags,
                "windows": info[r.room_id]["windows"],
                "days": days,
            }
            for r in rank_rooms(values)
        ]

    # ---- saving advice --------------------------------------------------
    async def async_advice(self, force: bool = False) -> dict[str, Any]:
        """Tips with an estimated saving, based on the last days and the models."""
        now = dt_util.now()
        if (
            not force
            and self._advice is not None
            and now - self._advice[0] < ADVICE_CACHE
        ):
            return self._advice[1]
        today = now.date()
        records = [
            r
            for r in self._stored_records(today - timedelta(days=ADVICE_DAYS), today)
            if r.mean_temperature is not None
        ]
        outdoor = (
            sum(r.mean_temperature for r in records) / len(records) if records else None
        )
        if outdoor is None:
            outdoor = self.outdoor_temperature()
        heating_gas = None
        if records and self.effective_baseline is not None:
            dd = [
                degree_days(r.mean_temperature, self.heating_limit_for(r.day))
                for r in records
            ]
            heating_gas = self.effective_baseline * sum(dd) / len(dd)

        # Measured since the savings start (complete days, without fireplace).
        fireplace_days, _ = self._excluded_days()
        measured = [
            row
            for row in self._day_rows(
                self._stored_records(self._measurement_start(), today), include_today=False
            )
            if row["gas"] is not None
            and row["expected"] is not None
            and date.fromisoformat(row["date"]) not in fireplace_days
        ]

        # Setpoints of the last days from the recorder.
        climates = [e for room in self.rooms for e in room.get(CONF_ROOM_CLIMATES, [])]
        try:
            samples = await async_climate_samples(self.hass, climates, ADVICE_DAYS)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Reading climate history for the advice failed", exc_info=True)
            samples = {}
        end = dt_util.utcnow()
        start = end - timedelta(days=ADVICE_DAYS)
        ranking = {r["room_id"]: r["label"] for r in self.room_ranking()}
        rooms = []
        for room in self.floor_rooms:
            room_id = room[CONF_ROOM_ID]
            schedule = self.schedule(room)
            series = [samples[e] for e in room.get(CONF_ROOM_CLIMATES, []) if samples.get(e)]
            summary = await self.hass.async_add_executor_job(
                lambda series=series, schedule=schedule: summarize_setpoints(
                    series, start, end, schedule.start, schedule.end,
                    to_local=dt_util.as_local,
                )
            )
            measured_now = self.room_measurements(room)
            day_target = summary["day"]
            if day_target is None:
                day_target = self.comfort_temperature(room, measured_now)
            inside = summary["measured"]
            if inside is None:
                inside = measured_now["current_temperature"]
            estimate = self.model(room_id).estimate
            delta = inside - outdoor if inside is not None and outdoor is not None else None
            offset = schedule.offset
            if schedule.night_temp is not None and day_target is not None:
                offset = min(0.0, schedule.night_temp - day_target)
            rooms.append(
                RoomInput(
                    room_id=room_id,
                    name=room[CONF_ROOM_NAME],
                    weight=max(1, len(room.get(CONF_ROOM_CLIMATES, []))),
                    day_target=day_target,
                    night_target=summary["night"],
                    measured=inside,
                    cooling=estimate.cooling_coefficient,
                    heat_rate=estimate.heating_rate(delta),
                    confidence=estimate.confidence,
                    setback_enabled=self.room_enabled(room_id),
                    night_hours=(
                        setback_hours(schedule.periods)
                        if schedule.periods
                        else window_hours(schedule.start, schedule.end)
                    ),
                    offset=offset,
                    uses_global=room.get(CONF_ROOM_USE_GLOBAL, True),
                    optimum_start=schedule.optimum_start,
                    label=ranking.get(room_id),
                )
            )
        cfg = self.config
        boiler = self.boiler_status() if self.boiler_configured else None
        periods = self.setting_periods()
        for period in periods:
            day = date.fromisoformat(period["start"])
            period["start_label"] = f"{day.day} {MONTHS[day.month - 1]}"
        known = [p for p in periods[:-1] if p["predicted"] is not None and p["days"]]
        house = HouseInput(
            outdoor_mean=outdoor,
            heating_gas_per_day=heating_gas,
            gas_price=self.data.gas_price if self.data else self._gas_price()[0],
            days=len(records),
            measured_days=len(measured),
            measured_expected=sum(r["expected"] for r in measured),
            measured_actual=sum(r["gas"] for r in measured),
            master_enabled=self.master_enabled,
            global_offset=float(cfg.get(CONF_NIGHT_OFFSET, DEFAULT_NIGHT_OFFSET)),
            global_hours=window_hours(
                parse_time(cfg.get(CONF_NIGHT_START) or DEFAULT_NIGHT_START),
                parse_time(cfg.get(CONF_NIGHT_END) or DEFAULT_NIGHT_END),
            ),
            boiler_cycling=bool(boiler and boiler.get("cycling")),
            predicted_saving_known=sum(p["predicted"] * p["expected"] for p in known),
            expected_unknown=sum(r["expected"] for r in measured)
            - sum(p["expected"] for p in known),
            periods=periods,
        )
        result = build_advice(rooms, house)
        result["periods"] = periods
        # Remember what the model predicted for the current setting, so the
        # measurement of this period can calibrate later advice.
        stored = self._history["periods"]
        predicted = result["basis"]["predicted_fraction"]
        if stored and stored[-1].get("predicted") != round(predicted, 4):
            stored[-1]["predicted"] = round(predicted, 4)
            self._async_save_history()
        result["basis"]["measurement_start"] = self._measurement_start().isoformat()
        result["basis"]["generated"] = now.isoformat()
        self._advice = (now, result)
        return result

    # ------------------------------------------------------------------
    # Savings total (restored by the sensor via RestoreEntity)
    # ------------------------------------------------------------------
    def restore_saved_total(self, value: float | None) -> None:
        """Seed the cumulative savings when the storage was lost."""
        if value is None or self._stored["savings"] or self._stored["savings_offset"]:
            return
        self._stored["savings_offset"] = value
        self._async_save()

    def _saved_total(self, saved_today: float | None) -> tuple[float | None, int]:
        today = dt_util.now().date().isoformat()
        start = self._measurement_start().isoformat()
        completed = {
            d: v for d, v in self._stored["savings"].items() if start <= d < today
        }
        offset = float(self._stored["savings_offset"])
        if not completed and saved_today is None and not offset:
            return None, 0
        return offset + sum(completed.values()) + (saved_today or 0.0), len(completed)

    # ------------------------------------------------------------------
    # Energy data (DataUpdateCoordinator)
    # ------------------------------------------------------------------
    def _gas_price(self) -> tuple[float, str]:
        cfg = self.config
        if entity_id := cfg.get(CONF_GAS_PRICE_ENTITY):
            state = self.hass.states.get(entity_id)
            if state is not None and (price := _float_or_none(state.state)) is not None:
                return price, "entiteit"
        if (price := _float_or_none(cfg.get(CONF_GAS_PRICE))) is not None:
            return price, "vast"
        return DEFAULT_GAS_PRICE, "standaard"

    def _fixed_costs(self) -> float:
        """Fixed gas delivery costs in € per day (0 when not set)."""
        return daily_fixed_costs(
            _float_or_none(self.config.get(CONF_GAS_FIXED_COSTS)),
            self.config.get(CONF_GAS_FIXED_COSTS_UNIT) or DEFAULT_FIXED_COSTS_UNIT,
        )

    async def _async_gas_today(self, start: datetime, now: datetime) -> float | None:
        """Gas used today; falls back to the meter reading stored at midnight."""
        gas_id = self.config[CONF_GAS_SENSOR]
        value = await async_period_value(self.hass, gas_id, start, now, "change")
        reading = None
        if (state := self.hass.states.get(gas_id)) is not None:
            reading = _float_or_none(state.state)
        day = now.date().isoformat()
        if reading is not None and day not in self._stored["meter_start"]:
            self._stored["meter_start"][day] = reading
            self._async_save()
        if value is None and reading is not None:
            value = max(0.0, reading - self._stored["meter_start"][day])
        return value

    async def _async_update_data(self) -> EnergyData:
        cfg = self.config
        now = dt_util.now()
        today = dt_util.start_of_local_day()
        yesterday = today - timedelta(days=1)
        temp_id = cfg[CONF_OUTDOOR_SENSOR]
        gas_id = cfg[CONF_GAS_SENSOR]
        price, source = self._gas_price()
        data = EnergyData(
            gas_price=price, gas_price_source=source, fixed_costs=self._fixed_costs()
        )

        data.mean_temp_today = await async_period_value(
            self.hass, temp_id, today, now, "mean"
        )
        if data.mean_temp_today is None:
            data.mean_temp_today = self.outdoor_temperature()
        data.mean_temp_yesterday = await async_period_value(
            self.hass, temp_id, yesterday, today, "mean"
        )
        data.gas_today = await self._async_gas_today(today, now)
        data.gas_yesterday = await async_period_value(
            self.hass, gas_id, yesterday, today, "change"
        )

        limit_today = self.heating_limit_for(today.date())
        data.degree_days_today = accumulated_degree_days(
            data.mean_temp_today, limit_today, day_fraction(now)
        )
        data.degree_days_today_forecast = degree_days(data.mean_temp_today, limit_today)
        data.degree_days_yesterday = degree_days(
            data.mean_temp_yesterday, self.heating_limit_for(yesterday.date())
        )

        baseline = self.effective_baseline
        data.expected_today = expected_gas(baseline, data.degree_days_today)
        data.expected_yesterday = expected_gas(baseline, data.degree_days_yesterday)
        data.saved_today = gas_savings(data.expected_today, data.gas_today)
        data.saved_yesterday = gas_savings(data.expected_yesterday, data.gas_yesterday)

        yesterday_key = yesterday.date().isoformat()
        if (
            data.saved_yesterday is not None
            and yesterday_key >= self._measurement_start().isoformat()
            and self._stored["savings"].get(yesterday_key) != data.saved_yesterday
        ):
            self._stored["savings"][yesterday_key] = data.saved_yesterday
            self._async_save()
        data.saved_total, data.saved_total_days = self._saved_total(data.saved_today)
        data.cost_today = self.gas_cost(data.gas_today, price, data.fixed_costs)
        data.cost_yesterday = self.gas_cost(data.gas_yesterday, price, data.fixed_costs)

        # Keep yesterday permanently (also after the recorder purged its states).
        if data.mean_temp_yesterday is not None or data.gas_yesterday is not None:
            key = yesterday.date().isoformat()
            if key not in self._history["days"] or None in self._history["days"][key]:
                self._store_records(
                    [DayRecord(yesterday.date(), data.mean_temp_yesterday, data.gas_yesterday)]
                )
        return data

    def to_euro(self, volume: float | None) -> float | None:
        """Convert m³ to euro using the current (or default) gas price."""
        price = self.data.gas_price if self.data else self._gas_price()[0]
        return money(volume, price)


def _baseline_to_dict(result: BaselineResult) -> dict[str, Any]:
    return {
        "m3_per_degree_day": result.m3_per_degree_day,
        "days_used": result.days_used,
        "total_gas": result.total_gas,
        "total_degree_days": result.total_degree_days,
        "excluded_fireplace": result.excluded_fireplace,
        "excluded_setback": result.excluded_setback,
        "excluded_invalid": result.excluded_invalid,
        "excluded_warm": result.excluded_warm,
        "first_day": result.first_day.isoformat() if result.first_day else None,
        "last_day": result.last_day.isoformat() if result.last_day else None,
        "reliable": result.reliable,
    }


def _baseline_from_dict(data: dict[str, Any]) -> BaselineResult:
    return BaselineResult(
        m3_per_degree_day=data.get("m3_per_degree_day"),
        days_used=data.get("days_used", 0),
        total_gas=data.get("total_gas", 0.0),
        total_degree_days=data.get("total_degree_days", 0.0),
        excluded_fireplace=data.get("excluded_fireplace", 0),
        excluded_setback=data.get("excluded_setback", 0),
        excluded_invalid=data.get("excluded_invalid", 0),
        excluded_warm=data.get("excluded_warm", 0),
        first_day=date.fromisoformat(data["first_day"]) if data.get("first_day") else None,
        last_day=date.fromisoformat(data["last_day"]) if data.get("last_day") else None,
        reliable=data.get("reliable", data.get("days_used", 0) >= BASELINE_MIN_DAYS),
    )


async def async_restore_all(hass: HomeAssistant, entry_id: str) -> None:
    """Restore all lowered thermostats (used when the entry is removed)."""
    store: Store[dict[str, Any]] = Store(
        hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry_id}"
    )
    stored = await store.async_load() or {}
    for state in stored.get("room_state", {}).values():
        if not state.get("active"):
            continue
        for entity_id, values in state.get("entities", {}).items():
            climate = hass.states.get(entity_id)
            if climate is None:
                continue
            target = restore_value(
                _float_or_none(climate.attributes.get(ATTR_TEMPERATURE)),
                values["applied"],
                values["original"],
            )
            if target is None:
                continue
            try:
                await hass.services.async_call(
                    CLIMATE_DOMAIN,
                    SERVICE_SET_TEMPERATURE,
                    {ATTR_ENTITY_ID: entity_id, ATTR_TEMPERATURE: target},
                    blocking=True,
                )
            except HomeAssistantError:
                _LOGGER.warning("Could not restore %s", entity_id)
    await store.async_remove()
