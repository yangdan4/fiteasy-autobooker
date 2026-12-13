"""Pydantic models shared by the bot (GitHub Actions) and the control panel."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class Preferences(BaseModel):
    """User-editable rules, stored in preferences.json on the bot-state branch.

    Edited from the control panel; the bot re-reads it every cycle.
    """

    # Master switch. False = the bot keeps running but does nothing.
    enabled: bool = True

    # "notify": email me when a better slot opens (never touches my booking).
    # "auto":   cancel-then-book the better slot automatically (and email me).
    mode: Literal["notify", "auto"] = "notify"

    # Auto mode only: detect + log, but never book/cancel.
    dry_run: bool = False
    shop_id: str = "230"

    # Only consider slots whose START time is in [earliest_time, latest_time).
    earliest_time: str = "00:00"      # HH:MM (JST)
    latest_time: str = "18:00"        # HH:MM (JST)

    # The days to watch (YYYY-MM-DD), picked on a calendar, as waitlists do ("tell me when Tue 12/15 opens"). When set,
    # only these days count and the weekday / date-range rule below is not used.
    watch_dates: list[str] = Field(default_factory=list)

    # Otherwise a repeating rule: these weekdays (0=Mon .. 6=Sun), within an optional date window (inclusive).
    date_from: Optional[str] = None   # YYYY-MM-DD
    date_to: Optional[str] = None     # YYYY-MM-DD
    allowed_weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])

    # A slot is "better" only if it starts at least this much earlier than
    # the booking you hold.
    min_improvement_minutes: int = 10

    # Ignore slots starting sooner than this (you could not make it in time).
    min_lead_minutes: int = 60

    # How many calendar weeks ahead to scan each cycle.
    weeks_to_scan: int = 3

    # --- overrides -------------------------------------------------------
    # "Keep this booking": while the reservation starting at this time
    # (YYYY-MM-DDTHH:MM) is still held, no alerts and no rebooking. Expires by
    # itself once that reservation is gone or changed.
    locked_start: Optional[str] = None

    # Mute alerts (and auto-rebooking) until this JST time (YYYY-MM-DDTHH:MM).
    snooze_until: Optional[str] = None

    # --- email -------------------------------------------------------------
    # At most one "better slot" email per cooldown, unless a newly opened slot
    # beats everything in the previous email (then it goes out immediately).
    notify_cooldown_minutes: int = 10
    max_slots_per_email: int = 6

    # Poll cadence (seconds) — a random value in [min, max] is used each cycle.
    poll_min_seconds: float = 8.0
    poll_max_seconds: float = 12.0

    @field_validator("watch_dates")
    @classmethod
    def _dates(cls, v: list[str]) -> list[str]:
        out = set()
        for d in v or []:
            try:
                out.add(date.fromisoformat(str(d)[:10]).isoformat())
            except ValueError:
                continue
        return sorted(out)

    @model_validator(mode="before")
    @classmethod
    def _short_range_is_days(cls, data):
        """Files written before watch_dates existed watched particular days with a short date window (12/15-12/15 plus
        Tue): read them as those days, so the panel shows and edits them as days. Equivalent for matching. Only files
        without the key: a weekly rule saved since then stays as it was saved."""
        if not isinstance(data, dict) or "watch_dates" in data or not (data.get("date_from") and data.get("date_to")):
            return data
        try:
            lo, hi = date.fromisoformat(str(data["date_from"])), date.fromisoformat(str(data["date_to"]))
        except ValueError:
            return data
        wd = data.get("allowed_weekdays", list(range(7)))
        picked = [(lo + timedelta(n)).isoformat() for n in range((hi - lo).days + 1) if (lo + timedelta(n)).weekday() in wd] \
            if 0 <= (hi - lo).days <= 31 else []
        return {**data, "watch_dates": picked, "date_from": None, "date_to": None} if picked else data


class Slot(BaseModel):
    """A bookable (or booked) time slot parsed from the schedule calendar."""

    start: datetime                   # naive local (JST) start time
    end: Optional[datetime] = None
    label: str = ""                   # human label, e.g. "11/18 10:00"
    slot_key: str                     # stable identity for dedupe/compare
    available: bool = True
    room: Optional[str] = None
    reservation_id: Optional[str] = None

    # How to book it:
    book_url: Optional[str] = None
    book_action: Optional[str] = None
    book_method: str = "get"
    book_payload: dict = Field(default_factory=dict)

    # How to cancel it (populated only for existing reservations):
    cancel_action: Optional[str] = None
    cancel_method: str = "get"
    cancel_payload: dict = Field(default_factory=dict)
