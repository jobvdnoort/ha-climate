"""Constants for the HA Climate integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "ha_climate"
NAME: Final = "HA Climate"
# Version of the code that is running (kept equal to manifest.json and the
# panel). Loaded once at start, so the panel can tell when Home Assistant still
# runs an older version after an update and needs a restart.
VERSION: Final = "2.14.0"

# --- Configuration keys -----------------------------------------------------
CONF_OUTDOOR_SENSOR: Final = "outdoor_sensor"
# Optional outdoor humidity sensor (ventilation advice per room).
CONF_OUTDOOR_HUMIDITY: Final = "outdoor_humidity_sensor"
CONF_GAS_SENSOR: Final = "gas_sensor"
CONF_GAS_PRICE: Final = "gas_price"
CONF_GAS_PRICE_ENTITY: Final = "gas_price_entity"
CONF_GAS_FIXED_COSTS: Final = "gas_fixed_costs"
CONF_GAS_FIXED_COSTS_UNIT: Final = "gas_fixed_costs_unit"  # "month" or "day"
CONF_SAVINGS_START: Final = "savings_start"
CONF_DD_INDOOR_CORRECTION: Final = "degree_day_indoor_correction"
# Comfort temperature the baseline period was heated to (reference of the correction).
CONF_DD_REFERENCE_TEMP: Final = "degree_day_reference_temp"
CONF_HEATING_LIMIT: Final = "heating_limit"
CONF_BASELINE_DAYS: Final = "baseline_days"

CONF_NIGHT_START: Final = "night_start"
CONF_NIGHT_END: Final = "night_end"
CONF_NIGHT_OFFSET: Final = "night_offset"

CONF_ROOMS: Final = "rooms"
CONF_ROOM_ID: Final = "id"
CONF_ROOM_NAME: Final = "name"
CONF_ROOM_CLIMATES: Final = "climates"
CONF_ROOM_AIRCOS: Final = "aircos"
# Optional valve position / actuator sensors (0-100 %) of the floor heating loops.
CONF_ROOM_VALVES: Final = "valves"
CONF_ROOM_USE_GLOBAL: Final = "use_global_night"
CONF_ROOM_SELECT: Final = "room"
CONF_DAY_TEMP: Final = "day_temp"
# Optional comfort (day) temperature per thermostat: {"climate.x": 20.5}.
# Overrides the room's day temperature for that loop.
CONF_LOOP_TEMPS: Final = "loop_temps"
# Optional humidity sensors of a room; without them the humidity attribute of
# the thermostats (current_humidity) is used when available.
CONF_ROOM_HUMIDITY: Final = "humidity_sensors"
CONF_NIGHT_TEMP: Final = "night_temp"
CONF_COMFORT_TIME: Final = "comfort_time"
CONF_OPTIMUM_START: Final = "optimum_start"
# Optional comfort periods of a day: [{"start": "06:30:00", "end": "07:30:00"}, ...].
# Outside these periods the room is lowered (replaces the night window).
CONF_PERIODS: Final = "periods"
MAX_PERIODS: Final = 6

# Airco control per room: "manual" (not controlled), "schedule" (on during the
# comfort periods) or "presence" (on while someone is there).
CONF_AIRCO_MODE: Final = "airco_mode"
AIRCO_MODES: Final = ("manual", "schedule", "presence")
# Optional occupancy sensors of a room (motion / occupancy / presence / door).
CONF_ROOM_OCCUPANCY: Final = "occupancy_sensors"
CONF_OCCUPANCY_TIMEOUT: Final = "occupancy_timeout"  # minutes without presence
CONF_AIRCO_BOOST: Final = "airco_boost"  # hours an airco stays on after "Ik ben er"
DEFAULT_OCCUPANCY_TIMEOUT: Final = 30
DEFAULT_AIRCO_BOOST: Final = 2.0
# An airco in schedule mode switches on this long before a comfort period.
AIRCO_SCHEDULE_LEAD: Final = 30  # minutes

# Away / vacation.
CONF_AWAY_ENTITIES: Final = "away_entities"  # person / device_tracker / binary_sensor …
CONF_AWAY_DELAY: Final = "away_delay"  # minutes everybody must be gone
CONF_AWAY_OFFSET: Final = "away_offset"  # °C relative to comfort while away
CONF_VACATION_TEMP: Final = "vacation_temp"  # °C during a vacation
CONF_AWAY_AIRCOS_OFF: Final = "away_aircos_off"
# Time somebody is normally home again after everybody left ("" = no time):
# the setback ends early enough to be warm by then. Longer absences: vacation.
CONF_AWAY_RETURN: Final = "away_return"
# Per room: °C lower while not everybody is home (0 = stay on comfort).
CONF_PARTIAL_OFFSET: Final = "partial_offset"
DEFAULT_AWAY_DELAY: Final = 60
DEFAULT_AWAY_OFFSET: Final = -2.0
DEFAULT_VACATION_TEMP: Final = 15.0
DEFAULT_AWAY_RETURN: Final = "17:00:00"
# Warm-up lead when the room model cannot estimate one yet.
DEFAULT_AWAY_LEAD: Final = timedelta(hours=2)
DEFAULT_VACATION_LEAD: Final = timedelta(hours=6)
HOME_STATES: Final = frozenset({"home", "on"})

# What happens when a thermostat setpoint is changed outside HA Climate (another
# card, an automation, the KNX bus, a device reset): "revert" (HA Climate is the
# boss: set it back and notify), "temporary" (keep it until the next switching
# moment and notify) or "ignore" (old behaviour: a manual change wins).
CONF_MANUAL_CHANGES: Final = "manual_changes"
MANUAL_CHANGE_MODES: Final = ("revert", "temporary", "ignore")
DEFAULT_MANUAL_CHANGES: Final = "revert"
# Fired on the bus when a thermostat was changed outside HA Climate.
EVENT_MANUAL_CHANGE: Final = f"{DOMAIN}_manual_change"

CONF_FIREPLACE_CLIMATE: Final = "fireplace_climate"
CONF_FIREPLACE_TEMP_SENSOR: Final = "fireplace_temp_sensor"
CONF_FIREPLACE_THRESHOLD: Final = "fireplace_threshold"

# Optional boiler (OpenTherm) entities.
CONF_BOILER_FLAME: Final = "boiler_flame"
CONF_BOILER_HEAT_REQUEST: Final = "boiler_heat_request"
CONF_BOILER_DHW: Final = "boiler_dhw"
CONF_BOILER_MODULATION: Final = "boiler_modulation"
CONF_BOILER_FLOW_TEMP: Final = "boiler_flow_temp"
CONF_BOILER_FLOW_SETPOINT: Final = "boiler_flow_setpoint"
CONF_BOILER_PRESSURE: Final = "boiler_pressure"
CONF_BOILER_ERROR: Final = "boiler_error"
CONF_BOILER_STARTS_TODAY: Final = "boiler_starts_today"
CONF_BOILER_HOURS_TODAY: Final = "boiler_hours_today"
CONF_BOILER_AVG_RUNTIME: Final = "boiler_avg_runtime"
BOILER_KEYS: Final = (
    CONF_BOILER_FLAME,
    CONF_BOILER_HEAT_REQUEST,
    CONF_BOILER_DHW,
    CONF_BOILER_MODULATION,
    CONF_BOILER_FLOW_TEMP,
    CONF_BOILER_FLOW_SETPOINT,
    CONF_BOILER_PRESSURE,
    CONF_BOILER_ERROR,
    CONF_BOILER_STARTS_TODAY,
    CONF_BOILER_HOURS_TODAY,
    CONF_BOILER_AVG_RUNTIME,
)
BOILER_BINARY_KEYS: Final = (CONF_BOILER_FLAME, CONF_BOILER_HEAT_REQUEST, CONF_BOILER_DHW)

# --- Defaults ---------------------------------------------------------------
DEFAULT_HEATING_LIMIT: Final = 18.0
DEFAULT_DD_REFERENCE_TEMP: Final = 20.0
# 0 = use all history since both sensors have data.
DEFAULT_BASELINE_DAYS: Final = 0
DEFAULT_NIGHT_START: Final = "22:00:00"
DEFAULT_NIGHT_END: Final = "06:30:00"
DEFAULT_NIGHT_OFFSET: Final = -2.0
DEFAULT_FIREPLACE_THRESHOLD: Final = 0.5
DEFAULT_COMFORT_TIME: Final = "07:00:00"
DEFAULT_FIXED_COSTS_UNIT: Final = "month"
# Share of time heating is evaluated over this period for the room ranking.
RANKING_DAYS: Final = 7
ADVICE_DAYS: Final = 10  # days of setpoints and gas the advice is based on
ADVICE_CACHE: Final = timedelta(minutes=10)
MAX_EVENTS: Final = 2000
AIRCO_ACTIVE_ACTIONS: Final = frozenset({"heating", "cooling", "preheating"})
AIRCO_DEFAULT_COOL_TEMP: Final = 22.0
# Used for the euro savings when no gas price is configured (NL 2026, incl. taxes).
DEFAULT_GAS_PRICE: Final = 1.40

# --- Tuning -----------------------------------------------------------------
UPDATE_INTERVAL: Final = timedelta(minutes=5)
# Window in which a temperature rise is evaluated for fireplace detection.
FIREPLACE_RISE_WINDOW: Final = timedelta(minutes=60)
# A rise only counts if the floor heating did not heat during this period
# (floor heating keeps warming the room for a while after it stops).
FIREPLACE_HEATING_COOLDOWN: Final = timedelta(minutes=60)
# A day is excluded from the baseline when the fireplace burned at least this long.
FIREPLACE_EXCLUDE_MINUTES: Final = 30
# A day with partly home / away / vacation by hand for at least this long is
# measured apart from the setting periods.
PRESENCE_EXCLUDE_MINUTES: Final = 60
# Days with fewer degree days are ignored for the baseline (mostly hot water usage).
BASELINE_MIN_DEGREE_DAYS: Final = 1.0
# Minimum number of usable days before a baseline is considered valid.
BASELINE_MIN_DAYS: Final = 7

# Window and resolution of the boiler chart.
BOILER_TRACE_HOURS: Final = 24
BOILER_TRACE_STEP: Final = timedelta(minutes=5)

# --- Storage ----------------------------------------------------------------
STORAGE_VERSION: Final = 1
STORAGE_KEY: Final = f"{DOMAIN}.storage"
HISTORY_STORAGE_KEY: Final = f"{DOMAIN}.history"
# Number of days kept in the persisted day-based history.
HISTORY_RETENTION_DAYS: Final = 800

# --- Frontend panel ---------------------------------------------------------
PANEL_URL_PATH: Final = "ha-climate"
PANEL_COMPONENT: Final = "ha-climate-panel"
PANEL_STATIC_URL: Final = "/ha_climate_static"
PANEL_ICON: Final = "mdi:thermostat"
PANEL_TITLE: Final = "HA Climate"

# --- Services ---------------------------------------------------------------
SERVICE_RECALCULATE_BASELINE: Final = "recalculate_baseline"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"

# Humidity: comfortable band and the surface humidity at which mould can grow
# (ISO 13788: 80 % at the coldest surface for several days).
HUMIDITY_LOW: Final = 40.0
HUMIDITY_HIGH: Final = 60.0
SURFACE_RH_WARNING: Final = 70.0
SURFACE_RH_MOLD: Final = 80.0
# Temperature factor of a typical outside wall / corner (0.65 = Dutch minimum
# for new buildings, older houses are often lower near thermal bridges).
DEFAULT_F_RSI: Final = 0.7
# Room traces for the panel (sparklines and room detail chart).
TRACE_MAX_HOURS: Final = 168

HEATING_ACTIONS: Final = frozenset({"heating", "preheating"})
