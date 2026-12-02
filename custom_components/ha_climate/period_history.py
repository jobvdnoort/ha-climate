"""Rebuild setting history from the event log (pure functions, no Home Assistant).

Older versions only started a new setting period when the night setback
changed. Comfort temperatures and the manual presence buttons (partly home,
away, vacation) were only written to the event log. These helpers turn those
events into comfort segments and presence minutes per day, so the measurement
can take them into account afterwards.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import re
from typing import Any

# Manual presence modes that make a day "not normal".
PRESENCE_MODES = ("partial", "away", "vacation")

_SHIFT_RE = re.compile(r"^Comforttemperatuur ([+−-])(\d+(?:[.,]\d+)?) °C \(")
_UNTIL_RE = re.compile(r" tot (\d{2})-(\d{2}) (\d{2}):(\d{2})")
_PRESENCE_START = {
    "Deels thuis ingeschakeld": "partial",
    "Afwezig ingeschakeld": "away",
    "Vakantie ingeschakeld": "vacation",
}
_PRESENCE_OTHER = ("Aanwezigheid:", "Deels thuis beëindigd")


def effective_date(moment: datetime) -> date:
    """A change after 12:00 mainly affects the next day."""
    return moment.date() if moment.hour < 12 else moment.date() + timedelta(days=1)


def comfort_delta(text: str) -> float | None:
    """The °C of a "Comforttemperatuur −0,5 °C (5 kamers)" event, else None."""
    match = _SHIFT_RE.match(text)
    if not match:
        return None
    value = float(match.group(2).replace(",", "."))
    return value if match.group(1) == "+" else -value


def is_comfort_event(text: str) -> bool:
    return text.startswith("Comforttemperatuur")


def comfort_segments(
    changes: list[tuple[datetime, str]], current: float | None
) -> list[dict[str, Any]]:
    """Comfort segments from comfort change events (local times, any order).

    Returns ``[{"from": date | None, "avg": float | None, "last": bool}]`` in
    time order. The first segment has ``from`` None (it applies before every
    change). The average before a change is reconstructed by undoing the
    shift; a change without a known shift makes the earlier average unknown.
    """
    changes = sorted(changes, key=lambda c: c[0])
    segments: list[dict[str, Any]] = [{"from": None, "avg": current, "last": True}]
    avg = current
    for moment, text in reversed(changes):
        delta = comfort_delta(text)
        avg = round(avg - delta, 2) if avg is not None and delta is not None else None
        segments[0]["from"] = effective_date(moment)
        segments.insert(0, {"from": None, "avg": avg, "last": False})
    # Several changes taking effect on the same day: the last one counts.
    result: list[dict[str, Any]] = []
    for segment in segments:
        if result and segment["from"] is not None and result[-1]["from"] == segment["from"]:
            result[-1] = segment
        else:
            result.append(segment)
    return result


def split_periods(
    periods: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    comfort_key,
) -> list[dict[str, Any]]:
    """Split the stored setting periods at the comfort segment boundaries.

    ``comfort_key(segment, next_segment)`` returns the "comfort" part of the
    period key for a segment. Every returned period is a copy; the input is
    not changed.
    """
    if not periods:
        return []
    first = periods[0]["start"]
    boundaries = {p["start"] for p in periods}
    boundaries |= {
        s["from"].isoformat() for s in segments if s["from"] is not None and s["from"].isoformat() > first
    }
    result: list[dict[str, Any]] = []
    for day in sorted(boundaries):
        base = [p for p in periods if p["start"] <= day][-1]
        index = max(
            i for i, s in enumerate(segments) if s["from"] is None or s["from"].isoformat() <= day
        )
        segment = segments[index]
        following = segments[index + 1] if index + 1 < len(segments) else None
        key = {**base["key"], "comfort": comfort_key(segment, following)}
        settings = {**(base.get("settings") or {}), "comfort_avg": segment["avg"]}
        result.append({**base, "start": day, "key": key, "settings": settings})
    return result


def _parse_until(text: str, start: datetime) -> datetime | None:
    match = _UNTIL_RE.search(text)
    if not match:
        return None
    day, month, hour, minute = (int(g) for g in match.groups())
    for year in (start.year, start.year + 1):
        try:
            moment = start.replace(year=year, month=month, day=day, hour=hour, minute=minute,
                                   second=0, microsecond=0)
        except ValueError:
            continue
        if moment > start:
            return moment
    return None


def presence_minutes(
    events: list[tuple[datetime, str]], now: datetime
) -> dict[str, dict[str, int]]:
    """Minutes per day and manual presence mode, from the presence events."""
    relevant = sorted(
        (
            (moment, text)
            for moment, text in events
            if any(text.startswith(p) for p in (*_PRESENCE_START, *_PRESENCE_OTHER))
        ),
        key=lambda e: e[0],
    )
    result: dict[str, dict[str, int]] = {}
    for index, (moment, text) in enumerate(relevant):
        mode = next((m for prefix, m in _PRESENCE_START.items() if text.startswith(prefix)), None)
        if mode is None:
            continue
        end = relevant[index + 1][0] if index + 1 < len(relevant) else now
        if mode == "partial":
            # Partly home always ends at midnight.
            end = min(end, datetime.combine(moment.date() + timedelta(days=1), time(), moment.tzinfo))
        elif (until := _parse_until(text, moment)) is not None:
            end = min(end, until)
        add_minutes(result, mode, moment, min(end, now))
    return result


def add_minutes(
    result: dict[str, dict[str, int]], mode: str, start: datetime, end: datetime
) -> None:
    """Add the minutes of [start, end) to ``result``, split per local day."""
    while start < end:
        midnight = datetime.combine(start.date() + timedelta(days=1), time(), start.tzinfo)
        stop = min(end, midnight)
        minutes = int((stop - start).total_seconds() // 60)
        if minutes > 0:
            day = result.setdefault(start.date().isoformat(), {})
            day[mode] = day.get(mode, 0) + minutes
        start = stop


def presence_day_modes(
    minutes: dict[str, dict[str, int]], threshold: int
) -> dict[date, str]:
    """Days on which a manual presence mode was on for at least ``threshold`` minutes."""
    result: dict[date, str] = {}
    for day, modes in minutes.items():
        if not modes:
            continue
        mode, value = max(modes.items(), key=lambda m: m[1])
        if value >= threshold:
            result[date.fromisoformat(day)] = mode
    return result
