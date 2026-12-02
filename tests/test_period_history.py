"""Rebuilding comfort periods and presence days from the event log."""

from datetime import date, datetime, timedelta, timezone

from .conftest import period_history as ph

TZ = timezone(timedelta(hours=1))


def at(day: int, hour: int, minute: int = 0, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=TZ)


def test_comfort_delta() -> None:
    assert ph.comfort_delta("Comforttemperatuur −0,5 °C (5 kamers)") == -0.5
    assert ph.comfort_delta("Comforttemperatuur +1,0 °C (1 kamer)") == 1.0
    assert ph.comfort_delta("Comforttemperatuur Woonkamer: 20,5 °C") is None


def test_comfort_segments_undo_the_shift() -> None:
    segments = ph.comfort_segments(
        [(at(29, 20), "Comforttemperatuur −0,5 °C (5 kamers)")], 19.8
    )
    assert segments == [
        {"from": None, "avg": 20.3, "last": False},
        {"from": date(2026, 11, 30), "avg": 19.8, "last": True},
    ]


def test_comfort_segments_unknown_before_a_single_room_change() -> None:
    segments = ph.comfort_segments(
        [
            (at(28, 9), "Comforttemperatuur Woonkamer: 20,5 °C"),
            (at(29, 9), "Comforttemperatuur −0,5 °C (5 kamers)"),
        ],
        19.8,
    )
    assert [s["avg"] for s in segments] == [None, 20.3, 19.8]


def test_comfort_changes_on_the_same_day_count_once() -> None:
    segments = ph.comfort_segments(
        [
            (at(29, 9), "Comforttemperatuur −0,5 °C (5 kamers)"),
            (at(29, 10), "Comforttemperatuur −0,5 °C (5 kamers)"),
        ],
        19.0,
    )
    assert [(s["from"], s["avg"]) for s in segments] == [(None, 20.0), (date(2026, 11, 29), 19.0)]


def test_split_periods_at_comfort_changes() -> None:
    periods = [
        {"start": "2026-11-26", "key": {"global": "uit"}, "text": "a", "settings": {}},
        {"start": "2026-11-28", "key": {"global": "-1,5"}, "text": "b", "settings": {}, "predicted": 0.1},
    ]
    segments = ph.comfort_segments([(at(29, 20), "Comforttemperatuur −0,5 °C (5 kamers)")], 19.8)
    new = ph.split_periods(periods, segments, lambda s, nxt: {"avg": s["avg"]})
    assert [(p["start"], p["key"]["global"], p["key"]["comfort"]["avg"]) for p in new] == [
        ("2026-11-26", "uit", 20.3),
        ("2026-11-28", "-1,5", 20.3),
        ("2026-11-30", "-1,5", 19.8),
    ]
    assert new[2]["predicted"] == 0.1
    assert new[2]["settings"]["comfort_avg"] == 19.8
    assert "comfort" not in periods[1]["key"]  # input untouched


def test_comfort_change_before_the_first_period() -> None:
    periods = [{"start": "2026-11-26", "key": {}, "text": "a"}]
    segments = ph.comfort_segments([(at(20, 9), "Comforttemperatuur −0,5 °C (5 kamers)")], 19.8)
    new = ph.split_periods(periods, segments, lambda s, nxt: {"avg": s["avg"]})
    assert [(p["start"], p["key"]["comfort"]["avg"]) for p in new] == [("2026-11-26", 19.8)]


def test_presence_minutes_partial_ends_at_midnight() -> None:
    minutes = ph.presence_minutes(
        [(at(1, 18, month=12), "Deels thuis ingeschakeld")], at(2, 10, month=12)
    )
    assert minutes == {"2026-12-01": {"partial": 360}}


def test_presence_minutes_ends_at_next_presence_event_and_now() -> None:
    minutes = ph.presence_minutes(
        [
            (at(1, 8, month=12), "Deels thuis ingeschakeld"),
            (at(1, 12, month=12), "Deels thuis beëindigd: er kwam iemand thuis"),
            (at(2, 9, month=12), "Deels thuis ingeschakeld"),
            (at(2, 9, month=12), "Nachtverlaging aangepast: x"),
        ],
        at(2, 11, month=12),
    )
    assert minutes == {"2026-12-01": {"partial": 240}, "2026-12-02": {"partial": 120}}


def test_presence_minutes_vacation_until() -> None:
    minutes = ph.presence_minutes(
        [(at(30, 22), "Vakantie ingeschakeld tot 02-12 06:00")], at(5, 0, month=12)
    )
    assert minutes == {
        "2026-11-30": {"vacation": 120},
        "2026-12-01": {"vacation": 1440},
        "2026-12-02": {"vacation": 360},
    }


def test_presence_day_modes_threshold() -> None:
    days = ph.presence_day_modes(
        {"2026-12-01": {"partial": 300, "away": 30}, "2026-12-02": {"partial": 20}}, 60
    )
    assert days == {date(2026, 12, 1): "partial"}
