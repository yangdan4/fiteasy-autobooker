"""Tests for slot selection and email de-duplication."""
import asyncio
from datetime import datetime, timedelta

from backend.logic import better_slots, current_reservation, is_locked, snoozed_until
from backend.models import Preferences, Slot
from backend.notify import Notifier

NOW = datetime(2026, 12, 4, 9, 0)


def slot(day: int, hour: int, res: bool = False) -> Slot:
    start = datetime(2026, 12, day, hour, 0)
    return Slot(start=start, label=start.isoformat(),
                slot_key=f"res-{day}{hour}" if res else start.isoformat(),
                available=not res, reservation_id=f"{day}{hour}" if res else None)


class FakeMailer:
    configured = True

    def __init__(self, fail: bool = False):
        self.sent: list[str] = []
        self.fail = fail

    async def send(self, subject, text, html_body):
        if self.fail:
            raise OSError("smtp down")
        self.sent.append(subject)


def run(coro):
    return asyncio.run(coro)


def notifier(mailer=None, saved=None):
    return Notifier(saved, mailer=mailer or FakeMailer(), panel_url="https://p.example")


def step(n: Notifier, slots, current, prefs, now):
    cands = better_slots(slots, current, prefs, now)
    new = n.pick_new(cands, current, prefs, now)
    if new:
        run(n.send_better(new, cands, current, prefs, now))
    return new


def test_rules_and_better():
    prefs = Preferences(latest_time="18:00", min_lead_minutes=60)
    cur = slot(10, 15, res=True)
    slots = [slot(4, 9), slot(4, 12), slot(5, 19), slot(6, 10), slot(10, 15), slot(12, 10)]
    got = [s.start.day * 100 + s.start.hour for s in better_slots(slots, cur, prefs, NOW)]
    # 4th 09:00 too soon (lead), 5th 19:00 too late, 10th 15:00 not earlier, 12th later
    assert got == [412, 610]


def test_each_slot_emailed_once_even_if_it_flickers():
    prefs = Preferences(notify_cooldown_minutes=0)
    m = FakeMailer()
    n = notifier(m)
    cur = slot(10, 15, res=True)
    a = slot(6, 10)
    assert step(n, [a], cur, prefs, NOW)
    assert len(m.sent) == 1
    step(n, [], cur, prefs, NOW + timedelta(minutes=1))           # closes
    step(n, [a], cur, prefs, NOW + timedelta(minutes=2))          # re-opens
    step(n, [a], cur, prefs, NOW + timedelta(minutes=3))
    assert len(m.sent) == 1


def test_memory_survives_new_run():
    prefs = Preferences(notify_cooldown_minutes=0)
    m = FakeMailer()
    n = notifier(m)
    cur = slot(10, 15, res=True)
    step(n, [slot(6, 10)], cur, prefs, NOW)
    saved = n.to_dict()                       # persisted to state.json
    m2 = FakeMailer()
    n2 = notifier(m2, saved)                  # next Actions run
    step(n2, [slot(6, 10)], cur, prefs, NOW + timedelta(minutes=6))
    assert m2.sent == []


def test_cooldown_batches_but_earlier_slot_goes_out_immediately():
    prefs = Preferences(notify_cooldown_minutes=10)
    m = FakeMailer()
    n = notifier(m)
    cur = slot(10, 15, res=True)
    step(n, [slot(7, 10)], cur, prefs, NOW)
    # later-than-last-email slot inside cooldown: held back
    assert step(n, [slot(7, 10), slot(8, 10)], cur, prefs, NOW + timedelta(minutes=2)) == []
    # an even earlier slot beats the last email: sent now
    assert step(n, [slot(6, 10), slot(7, 10), slot(8, 10)], cur, prefs,
                NOW + timedelta(minutes=3))
    assert len(m.sent) == 2
    # 8th 10:00 was included in that batch, so nothing more
    assert step(n, [slot(6, 10), slot(7, 10), slot(8, 10)], cur, prefs,
                NOW + timedelta(minutes=20)) == []
    assert len(m.sent) == 2


def test_held_back_slot_sent_after_cooldown():
    prefs = Preferences(notify_cooldown_minutes=10)
    m = FakeMailer()
    n = notifier(m)
    cur = slot(10, 15, res=True)
    step(n, [slot(7, 10)], cur, prefs, NOW)
    step(n, [slot(7, 10), slot(8, 10)], cur, prefs, NOW + timedelta(minutes=2))
    step(n, [slot(7, 10), slot(8, 10)], cur, prefs, NOW + timedelta(minutes=11))
    assert len(m.sent) == 2


def test_no_booking_only_announces_improvements():
    prefs = Preferences(notify_cooldown_minutes=0)
    m = FakeMailer()
    n = notifier(m)
    step(n, [slot(6, 10), slot(8, 10)], None, prefs, NOW)
    assert len(m.sent) == 1
    step(n, [slot(6, 10), slot(8, 10), slot(9, 10)], None, prefs, NOW + timedelta(minutes=1))
    assert len(m.sent) == 1                  # 9th is later than the open 6th
    step(n, [slot(5, 10), slot(6, 10), slot(8, 10), slot(9, 10)], None, prefs,
         NOW + timedelta(minutes=2))
    assert len(m.sent) == 2                  # 5th beats everything


def test_failed_send_is_retried_not_marked():
    prefs = Preferences(notify_cooldown_minutes=0)
    m = FakeMailer(fail=True)
    n = notifier(m)
    cur = slot(10, 15, res=True)
    step(n, [slot(6, 10)], cur, prefs, NOW)
    assert not n.notified and n.history[-1]["ok"] is False
    m.fail = False
    step(n, [slot(6, 10)], cur, prefs, NOW + timedelta(minutes=1))   # backoff
    assert m.sent == []
    step(n, [slot(6, 10)], cur, prefs, NOW + timedelta(minutes=3))
    assert len(m.sent) == 1


def test_expired_entries_pruned():
    prefs = Preferences(notify_cooldown_minutes=0)
    n = notifier()
    cur = slot(10, 15, res=True)
    step(n, [slot(6, 10)], cur, prefs, NOW)
    n.prune(datetime(2026, 12, 7))
    assert n.notified == {}


def test_lock_and_snooze():
    cur = slot(10, 15, res=True)
    assert is_locked(Preferences(locked_start="2026-12-10T15:00"), cur)
    assert not is_locked(Preferences(locked_start="2026-12-09T15:00"), cur)
    assert not is_locked(Preferences(locked_start="2026-12-10T15:00"), None)
    assert snoozed_until(Preferences(snooze_until="2026-12-04T10:00"), NOW)
    assert not snoozed_until(Preferences(snooze_until="2026-12-04T08:00"), NOW)


def test_current_reservation_skips_past():
    past, nxt = slot(3, 10, res=True), slot(10, 15, res=True)
    assert current_reservation([past, nxt], NOW) is nxt
    assert current_reservation([past], NOW) is None
