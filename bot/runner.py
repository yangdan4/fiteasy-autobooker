"""GitHub Actions entrypoint.

Runs one ~RUN_SECONDS session: logs in once, then polls the Narimasu sauna60
calendar every ~10s. Depending on preferences.json it either

  * mode "notify" (default): emails you when a better slot opens — each slot
    is announced once (memory kept in state.json on the bot-state branch), or
  * mode "auto": cancel-then-books the better slot itself and emails you.

Overrides from the control panel are honoured every cycle: pause, "keep this
booking" lock, and snooze. Status + logs go to the bot-state branch.
"""
from __future__ import annotations

import asyncio
import os
import random
import time
from datetime import datetime
from typing import Optional

from backend.fiteasy_client import FitEasyClient, now_jst
from backend.logic import (better_slots, current_reservation, is_locked, pretty,
                           scan_weeks, snoozed_until)
from backend.models import Preferences, Slot
from backend.notify import Notifier
from bot.github_state import make_store

RUN_SECONDS = int(os.getenv("RUN_SECONDS", "270"))
STATE_WRITE_EVERY = 45.0


class Runner:
    def __init__(self) -> None:
        self.logs: list[dict] = []
        self.client = FitEasyClient(log=self.log)
        self.store = make_store()
        self.notifier: Optional[Notifier] = None
        self.last_action = ""
        self.last_error: Optional[str] = None
        self.login_failures = 0
        self.run_started = now_jst()
        self.view: dict = {"slots": [], "reservations": [], "current": None, "candidates": []}

    def log(self, level: str, message: str) -> None:
        ts = now_jst().isoformat(timespec="seconds")
        self.logs.append({"ts": ts, "level": level, "message": message})
        self.logs = self.logs[-200:]
        if level == "error":
            self.last_error = message
        print(f"[{level}] {message}", flush=True)

    def _dump(self, s: Optional[Slot]) -> Optional[dict]:
        return s.model_dump(mode="json") if s else None

    async def write_state(self, prefs: Preferences) -> None:
        now = now_jst()
        current = self.view["current"]
        snooze = snoozed_until(prefs, now)
        state = {
            "logged_in": self.client.logged_in,
            "running": True,
            "updated_at": now.isoformat(timespec="seconds"),
            "run_started_at": self.run_started.isoformat(timespec="seconds"),
            "run_seconds": RUN_SECONDS,
            "current": self._dump(current),
            "reservations": [self._dump(r) for r in self.view["reservations"]],
            "detected": [self._dump(s) for s in self.view["slots"]],
            "candidates": [self._dump(s) for s in self.view["candidates"][:20]],
            "locked": is_locked(prefs, current),
            "snoozed_until": snooze.isoformat(timespec="minutes") if snooze else None,
            "last_check": self.view.get("checked_at"),
            "last_action": self.last_action,
            "last_error": self.last_error,
            "preferences": prefs.model_dump(mode="json"),
            "notify": self.notifier.to_dict() if self.notifier else {},
            "logs": self.logs[-120:],
        }
        try:
            await self.store.write_state(state)
            if self.notifier:
                self.notifier.dirty = False
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] state write failed: {exc}", flush=True)

    # ------------------------------------------------------------------ cycle
    async def cycle(self, prefs: Preferences) -> None:
        assert self.notifier is not None
        now = now_jst()
        if not await self.client.ensure_login():
            self.login_failures += 1
            self.last_action = "Login failed"
            if self.login_failures >= 3:
                await self.notifier.send_alert(
                    "login", now, "Sauna60 bot: cannot log in to FitEasy",
                    "The bot failed to log in 3 times in a row. Check the "
                    "FITEASY_EMAIL / FITEASY_PASSWORD secrets.")
            return
        self.login_failures = 0

        slots, reservations = await self.client.scan(scan_weeks(prefs, now_jst()))
        now = now_jst()
        current = current_reservation(reservations, now)
        candidates = better_slots(slots, current, prefs, now)
        self.view = {"slots": slots, "reservations": reservations, "current": current,
                     "candidates": candidates, "checked_at": now.isoformat(timespec="seconds")}
        have = pretty(current.start) if current else "nothing"

        if is_locked(prefs, current):
            self.last_action = f"Keeping {have} (locked) — {len(candidates)} better open"
            return
        snooze = snoozed_until(prefs, now)
        if snooze:
            self.last_action = f"Snoozed until {pretty(snooze)} — {len(candidates)} better open"
            return
        if not candidates:
            self.last_action = f"Holding {have}; nothing better ({len(slots)} open)"
            return

        if prefs.mode == "notify":
            new = self.notifier.pick_new(candidates, current, prefs, now)
            if new:
                await self.notifier.send_better(new, candidates, current, prefs, now)
            self.last_action = (f"Holding {have}; {len(candidates)} better open, "
                                f"best {pretty(candidates[0].start)}")
        else:
            await self._auto(current, candidates[0], prefs, now)

    async def _auto(self, current: Optional[Slot], best: Slot, prefs: Preferences,
                    now: datetime) -> None:
        assert self.notifier is not None
        if prefs.dry_run:
            verb = f"rebook {pretty(current.start)} → " if current else "book "
            self.last_action = f"[DRY RUN] would {verb}{pretty(best.start)}"
            self.log("info", self.last_action)
            return
        if current is None:
            ok = await self.client.book(best)
            self.last_action = f"{'Booked' if ok else 'Booking failed:'} {pretty(best.start)}"
            if ok:
                await self.notifier.send_event(
                    now, f"Sauna60: booked {pretty(best.start)}",
                    f"Auto mode booked {pretty(best.start)} for you.")
            return
        msg = f"{pretty(current.start)} → {pretty(best.start)}"
        improved, managed = await self.client.rebook(current, best)
        if improved:
            self.last_action = f"Rebooked {msg}"
            await self.notifier.send_event(
                now, f"Sauna60: moved to {pretty(best.start)}",
                f"Auto mode moved your booking {msg}.")
        elif managed is not None:
            self.last_action = f"Rebook failed, kept {pretty(managed.start)} ({msg})"
        else:
            self.last_action = f"Rebook failed, NO active reservation ({msg})"
            await self.notifier.send_event(
                now, "Sauna60: rebook failed — you have no booking",
                f"Tried {msg}: cancelled the old slot but could not book the new one "
                "or restore the old one. Book manually from the panel.")

    # -------------------------------------------------------------------- run
    async def read_prefs(self) -> Preferences:
        try:
            return Preferences.model_validate(await self.store.read_prefs())
        except Exception as exc:  # noqa: BLE001
            self.log("error", f"Bad preferences.json, using defaults: {exc}")
            return Preferences()

    async def run(self) -> None:
        await self.store.ensure_state_branch()
        prev = await self.store.read_state()
        self.notifier = Notifier(prev.get("notify"), log=self.log)

        start = time.time()
        last_write = 0.0
        prefs = Preferences()
        while time.time() - start < RUN_SECONDS:
            prefs = await self.read_prefs()
            if prefs.enabled:
                try:
                    await self.cycle(prefs)
                except Exception as exc:  # noqa: BLE001
                    self.log("error", f"Cycle error: {exc}")
            else:
                self.last_action = "Paused"

            if self.notifier.dirty or time.time() - last_write > STATE_WRITE_EVERY:
                await self.write_state(prefs)
                last_write = time.time()

            delay = random.uniform(max(2.0, prefs.poll_min_seconds),
                                   max(2.5, prefs.poll_max_seconds))
            await asyncio.sleep(delay)

        await self.write_state(prefs)
        await self.client.close()
        await self.store.close()


if __name__ == "__main__":
    asyncio.run(Runner().run())
