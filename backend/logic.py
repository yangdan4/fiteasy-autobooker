"""Pure decision logic shared by the bot and the control panel."""
from __future__ import annotations

from datetime import datetime, timedelta
from datetime import time as dtime
from typing import Optional

from .models import Preferences, Slot

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def parse_hhmm(value: Optional[str], fallback: dtime) -> dtime:
    try:
        h, m = str(value).split(":")[:2]
        return dtime(int(h), int(m))
    except Exception:  # noqa: BLE001
        return fallback


def parse_local(value: Optional[str]) -> Optional[datetime]:
    """Parse 'YYYY-MM-DDTHH:MM[:SS]' (naive JST)."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)[:19])
    except ValueError:
        return None


def minute_key(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M")


def pretty(dt: datetime) -> str:
    """'Sat 12/5 10:00'"""
    return f"{WEEKDAYS[dt.weekday()]} {dt.month}/{dt.day} {dt:%H:%M}"


def scan_weeks(prefs: Preferences, now: datetime, cap: int = 8) -> int:
    """Weeks of the schedule to read: the setting, or as far as the last watched day (up to `cap`)."""
    weeks = prefs.weeks_to_scan
    if prefs.watch_dates:
        # counted from today with a week to spare: FitEasy's select_week does not say which weekday its weeks start on
        days = (datetime.fromisoformat(prefs.watch_dates[-1]).date() - now.date()).days
        weeks = max(weeks, days // 7 + 2)
    return max(1, min(cap, weeks))


def slot_ok(slot: Slot, prefs: Preferences, now: datetime) -> bool:
    """Does this slot satisfy the user's rules?"""
    if slot.start <= now + timedelta(minutes=max(0, prefs.min_lead_minutes)):
        return False
    earliest = parse_hhmm(prefs.earliest_time, dtime(0, 0))
    latest = parse_hhmm(prefs.latest_time, dtime(23, 59))
    if not (earliest <= slot.start.time() < latest):
        return False
    d = slot.start.date()
    if prefs.watch_dates:
        return d.isoformat() in prefs.watch_dates
    if slot.start.weekday() not in prefs.allowed_weekdays:
        return False
    lo = parse_local(f"{prefs.date_from}T00:00") if prefs.date_from else None
    hi = parse_local(f"{prefs.date_to}T00:00") if prefs.date_to else None
    if lo and d < lo.date():
        return False
    if hi and d > hi.date():
        return False
    return True


def current_reservation(reservations: list[Slot], now: datetime) -> Optional[Slot]:
    """FitEasy allows one active reservation: the earliest upcoming one."""
    upcoming = [r for r in reservations if (r.end or r.start + timedelta(hours=1)) > now]
    return min(upcoming, key=lambda r: r.start) if upcoming else None


def better_slots(
    slots: list[Slot], current: Optional[Slot], prefs: Preferences, now: datetime
) -> list[Slot]:
    """Open slots that satisfy the rules and beat the current booking."""
    ok = sorted((s for s in slots if slot_ok(s, prefs, now)), key=lambda s: s.start)
    if current is None:
        return ok
    margin = timedelta(minutes=max(0, prefs.min_improvement_minutes))
    return [s for s in ok if s.start <= current.start - margin]


def is_locked(prefs: Preferences, current: Optional[Slot]) -> bool:
    return bool(
        prefs.locked_start
        and current is not None
        and minute_key(current.start) == str(prefs.locked_start)[:16]
    )


def snoozed_until(prefs: Preferences, now: datetime) -> Optional[datetime]:
    until = parse_local(prefs.snooze_until)
    return until if until and until > now else None
