"""Days to watch: picked days, the reading of old short date windows, and the weekly rule."""
from datetime import datetime

from backend.logic import better_slots, slot_ok
from backend.models import Preferences, Slot

NOW = datetime(2026, 12, 13, 20, 0)   # a Sunday evening


def at(day: int, hour: int) -> Slot:
    start = datetime(2026, 12, day, hour, 0)
    return Slot(start=start, label=start.isoformat(), slot_key=start.isoformat())


def test_watched_days_only():
    p = Preferences(watch_dates=["2026-12-15", "2026-12-18"], latest_time="18:00")
    assert slot_ok(at(15, 11), p, NOW)
    assert slot_ok(at(18, 17), p, NOW)
    assert not slot_ok(at(16, 11), p, NOW)          # not a watched day
    assert not slot_ok(at(15, 19), p, NOW)          # the time window still applies
    assert [s.start.day for s in better_slots([at(14, 11), at(15, 11), at(16, 11)], None, p, NOW)] == [15]


def test_watched_days_ignore_the_weekday_rule():
    p = Preferences(watch_dates=["2026-12-15"], allowed_weekdays=[5, 6])   # a Tuesday, though weekdays say weekend
    assert slot_ok(at(15, 11), p, NOW)


def test_watch_dates_cleaned():
    p = Preferences(watch_dates=["2026-12-18", "nonsense", "2026-12-15", "2026-12-18"])
    assert p.watch_dates == ["2026-12-15", "2026-12-18"]


def test_old_short_window_reads_as_days():
    # what preferences.json held before: "Tue 12/15" as a one-day window plus Tuesday
    p = Preferences.model_validate({"date_from": "2026-12-15", "date_to": "2026-12-15", "allowed_weekdays": [1]})
    assert p.watch_dates == ["2026-12-15"] and p.date_from is None and p.date_to is None
    # a week's window with two weekdays becomes those two days
    p = Preferences.model_validate({"date_from": "2026-12-14", "date_to": "2026-12-20", "allowed_weekdays": [1, 4]})
    assert p.watch_dates == ["2026-12-15", "2026-12-18"]


def test_conversion_matches_the_same_slots():
    old = {"date_from": "2026-12-14", "date_to": "2026-12-20", "allowed_weekdays": [1, 4], "latest_time": "18:00"}
    new = Preferences.model_validate(old)
    rule = Preferences.model_validate({**old, "watch_dates": []})   # the same rule, kept as a rule
    slots = [at(d, h) for d in range(14, 22) for h in (10, 13, 17, 19)]
    assert [s.slot_key for s in slots if slot_ok(s, new, NOW)] == [s.slot_key for s in slots if slot_ok(s, rule, NOW)]


def test_long_window_and_saved_rules_stay_rules():
    p = Preferences.model_validate({"date_from": "2026-12-01", "date_to": "2027-03-01", "allowed_weekdays": [1]})
    assert p.watch_dates == [] and p.date_from == "2026-12-01"
    # a file saved since watch_dates exists is read exactly as saved
    p = Preferences.model_validate({"watch_dates": [], "date_from": "2026-12-15", "date_to": "2026-12-15", "allowed_weekdays": [1]})
    assert p.watch_dates == [] and p.date_from == "2026-12-15"
    # a window whose weekdays never occur is left alone (nothing to convert to)
    p = Preferences.model_validate({"date_from": "2026-12-15", "date_to": "2026-12-15", "allowed_weekdays": [0]})
    assert p.watch_dates == [] and p.date_from == "2026-12-15"


def test_saved_round_trip_keeps_days():
    p = Preferences(watch_dates=["2026-12-15"])
    again = Preferences.model_validate_json(p.model_dump_json())
    assert again.watch_dates == ["2026-12-15"] and slot_ok(at(15, 11), again, NOW)


def test_scan_reaches_the_last_watched_day():
    from backend.logic import scan_weeks
    assert scan_weeks(Preferences(), NOW) == 3
    # 1/8 is 26 days after Sun 12/13: three weeks and five days, plus a week to spare
    assert scan_weeks(Preferences(watch_dates=["2026-12-15", "2027-01-08"]), NOW) == 5
    assert scan_weeks(Preferences(watch_dates=["2027-06-01"]), NOW) == 8
