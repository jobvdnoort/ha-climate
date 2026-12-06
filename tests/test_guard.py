"""Tests for the setpoint guard (HA Climate is the boss)."""

from datetime import datetime, timedelta

from .conftest import calc

NOW = datetime(2026, 12, 6, 12, 0)


def test_same_temperature_uses_half_a_step():
    assert calc.same_temperature(19.0, 19.04)
    assert not calc.same_temperature(19.0, 19.1)
    assert calc.same_temperature(19.0, 19.2, step=0.5)
    assert not calc.same_temperature(19.0, None)


def test_ok_when_on_the_desired_setpoint():
    assert calc.guard_action(19.0, 19.0, 17.5, {"value": 15.0}, NOW) == ("ok", None)


def test_sync_without_history_or_when_still_on_own_value():
    # First run: nothing known yet, set it silently.
    assert calc.guard_action(15.0, 19.0, None, None, NOW) == ("sync", None)
    # The schedule moved on (night → comfort): the thermostat still has our value.
    assert calc.guard_action(17.5, 19.0, 17.5, None, NOW) == ("sync", None)


def test_changed_elsewhere_is_reported_once_then_retried_then_given_up():
    action, guard = calc.guard_action(15.0, 19.0, 19.0, None, NOW)
    assert action == "changed"
    assert guard["value"] == 15.0 and guard["count"] == 1

    # Comes back right away: wait.
    assert calc.guard_action(15.0, 19.0, 19.0, guard, NOW + timedelta(minutes=1))[0] == "wait"

    # After the retry time: set it again without a new notification.
    action, guard = calc.guard_action(15.0, 19.0, 19.0, guard, NOW + timedelta(minutes=6))
    assert action == "retry" and guard["count"] == 2

    # Still back: give up and report it.
    action, guard = calc.guard_action(15.0, 19.0, 19.0, guard, NOW + timedelta(minutes=12))
    assert action == "give_up" and guard["count"] == 3

    # And stop trying for this value.
    assert calc.guard_action(15.0, 19.0, 19.0, guard, NOW + timedelta(hours=2))[0] == "stopped"


def test_a_new_value_is_a_new_change():
    _, guard = calc.guard_action(15.0, 19.0, 19.0, None, NOW)
    action, guard = calc.guard_action(21.0, 19.0, 19.0, guard, NOW + timedelta(minutes=1))
    assert action == "changed" and guard["value"] == 21.0
