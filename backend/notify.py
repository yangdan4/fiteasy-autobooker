"""Email alerts with de-duplication.

The bot keeps a small memory in state.json (bot-state branch) of every slot it
has already emailed about, so each opening is announced exactly once — even if
the slot flickers closed/open again, or a later Actions run starts fresh.
Entries are dropped once the slot's start time has passed.
"""
from __future__ import annotations

import asyncio
import html
import os
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Callable, Optional
from urllib.parse import quote

from .logic import minute_key, pretty
from .models import Preferences, Slot

HISTORY_MAX = 40
FAILURE_BACKOFF = timedelta(minutes=2)


class Mailer:
    """SMTP sender configured from env (works with a Gmail app password)."""

    def __init__(self) -> None:
        self.host = os.getenv("SMTP_HOST") or "smtp.gmail.com"
        self.port = int(os.getenv("SMTP_PORT") or "465")
        self.user = os.getenv("SMTP_USER", "")
        self.password = os.getenv("SMTP_PASSWORD", "")
        self.to = os.getenv("NOTIFY_TO") or self.user
        self.sender = os.getenv("NOTIFY_FROM") or self.user

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password and self.to)

    def _send_sync(self, subject: str, text: str, html_body: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = f"Sauna60 bot <{self.sender}>"
        msg["To"] = self.to
        msg.set_content(text)
        msg.add_alternative(html_body, subtype="html")
        ctx = ssl.create_default_context()
        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port, context=ctx, timeout=30) as s:
                s.login(self.user, self.password)
                s.send_message(msg)
        else:
            with smtplib.SMTP(self.host, self.port, timeout=30) as s:
                s.starttls(context=ctx)
                s.login(self.user, self.password)
                s.send_message(msg)

    async def send(self, subject: str, text: str, html_body: str) -> None:
        await asyncio.to_thread(self._send_sync, subject, text, html_body)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat(timespec="seconds") if dt else None


def _dt(value: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


class Notifier:
    def __init__(
        self,
        saved: Optional[dict],
        mailer: Optional[Mailer] = None,
        panel_url: Optional[str] = None,
        log: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        saved = saved or {}
        self.notified: dict[str, dict] = dict(saved.get("notified") or {})
        self.alerts: dict[str, str] = dict(saved.get("alerts") or {})
        self.history: list[dict] = list(saved.get("history") or [])
        self.last_email_at = _dt(saved.get("last_email_at"))
        self.last_email_best = _dt(saved.get("last_email_best"))
        self.last_failure_at: Optional[datetime] = None
        self.mailer = mailer or Mailer()
        self.panel_url = (panel_url or os.getenv("PANEL_URL") or "").rstrip("/")
        self._log = log or (lambda level, msg: None)
        self._warned_unconfigured = False
        self.dirty = False  # set when memory changed and should be persisted now

    def to_dict(self) -> dict:
        return {
            "notified": self.notified,
            "alerts": self.alerts,
            "history": self.history[-HISTORY_MAX:],
            "last_email_at": _iso(self.last_email_at),
            "last_email_best": _iso(self.last_email_best),
            "email_configured": self.mailer.configured,
        }

    # ------------------------------------------------------------ memory
    def prune(self, now: datetime) -> None:
        for key, info in list(self.notified.items()):
            start = _dt(info.get("start"))
            if start is None or start < now:
                del self.notified[key]

    def was_notified(self, slot: Slot) -> bool:
        return slot.slot_key in self.notified

    def _mark(self, slots: list[Slot], now: datetime, silent: bool = False) -> None:
        for s in slots:
            self.notified[s.slot_key] = {
                "start": _iso(s.start), "at": _iso(now), **({"silent": True} if silent else {})
            }
        if slots:
            self.dirty = True

    def pick_new(
        self, candidates: list[Slot], current: Optional[Slot], prefs: Preferences,
        now: datetime,
    ) -> list[Slot]:
        """Decide which never-announced better slots to email about right now.

        Returns [] when there is nothing new, or when we are inside the
        cooldown and the new slots don't beat the last email.
        """
        self.prune(now)
        new = [c for c in candidates if c.slot_key not in self.notified]
        if not new:
            return []
        if current is None:
            # No booking held: only announce openings earlier than the best
            # slot already announced that is still open. Later ones are
            # remembered silently so they never trigger an email.
            old_open = [c for c in candidates if c.slot_key in self.notified]
            if old_open:
                baseline = min(c.start for c in old_open)
                quiet = [c for c in new if c.start >= baseline]
                self._mark(quiet, now, silent=True)
                new = [c for c in new if c.start < baseline]
                if not new:
                    return []
        if self.last_failure_at and now - self.last_failure_at < FAILURE_BACKOFF:
            return []
        cooldown = timedelta(minutes=max(0, prefs.notify_cooldown_minutes))
        in_cooldown = self.last_email_at and now - self.last_email_at < cooldown
        beats_last = self.last_email_best is None or min(
            c.start for c in new) < self.last_email_best
        if in_cooldown and not beats_last:
            return []
        return new

    # ------------------------------------------------------------ sending
    def _record(self, now: datetime, kind: str, subject: str, slots: list[str],
                ok: bool, error: Optional[str] = None) -> None:
        entry = {"at": _iso(now), "kind": kind, "subject": subject, "slots": slots, "ok": ok}
        if error:
            entry["error"] = error
        self.history.append(entry)
        self.history = self.history[-HISTORY_MAX:]
        self.dirty = True

    async def _deliver(self, now: datetime, kind: str, subject: str, text: str,
                       html_body: str, slots: list[str]) -> bool:
        if not self.mailer.configured:
            if not self._warned_unconfigured:
                self._log("warn", "Email not configured (SMTP_USER/SMTP_PASSWORD) — "
                                  f"would have sent: {subject}")
                self._warned_unconfigured = True
            return False
        self._wake_panel()
        try:
            await self.mailer.send(subject, text, html_body)
        except Exception as exc:  # noqa: BLE001
            self.last_failure_at = now
            self._record(now, kind, subject, slots, False, str(exc)[:200])
            self._log("error", f"Email failed: {exc}")
            return False
        self._record(now, kind, subject, slots, True)
        self._log("info", f"Emailed: {subject}")
        return True

    def _wake_panel(self) -> None:
        """The panel's free plan sleeps after ~15 min idle and takes 20-50 s to wake. Wake it as the email goes out, so the
        Swap link opens at once: a freed slot can be gone in that time. Fire and forget; it never delays or fails a send."""
        if not self.panel_url:
            return

        async def ping() -> None:
            try:
                import httpx
                async with httpx.AsyncClient(timeout=60) as c:
                    await c.get(f"{self.panel_url}/healthz")
            except Exception:  # noqa: BLE001
                pass
        try:
            self._wake_task = asyncio.get_running_loop().create_task(ping())   # kept, so it is not collected mid-flight
        except RuntimeError:
            pass

    def _go_link(self, slot: Slot) -> Optional[str]:
        if not self.panel_url:
            return None
        return f"{self.panel_url}/?go={quote(minute_key(slot.start))}"

    async def send_better(
        self, new: list[Slot], candidates: list[Slot], current: Optional[Slot],
        prefs: Preferences, now: datetime,
    ) -> bool:
        new = sorted(new, key=lambda s: s.start)
        show = new[: max(1, prefs.max_slots_per_email)]
        best = show[0]
        have = f" (you have {pretty(current.start)})" if current else ""
        subject = f"Sauna60: {pretty(best.start)} opened{have}"
        if len(new) > 1:
            subject = f"Sauna60: {len(new)} better slots, earliest {pretty(best.start)}{have}"
        more = len(new) - len(show)
        older = [c for c in candidates if c.slot_key in self.notified
                 and not self.notified[c.slot_key].get("silent")]

        lines = [f"Current booking: {pretty(current.start) if current else 'none'}", "",
                 "Newly opened:"]
        rows = []
        for s in show:
            link = self._go_link(s)
            lines.append(f"  • {pretty(s.start)}" + (f"  → {link}" if link else ""))
            btn = (f'<a href="{html.escape(link)}" style="background:#0f766e;color:#fff;'
                   f'padding:6px 12px;border-radius:6px;text-decoration:none;'
                   f'font-size:14px">{"Swap to this" if current else "Book this"}</a>'
                   if link else "")
            rows.append(f'<tr><td style="padding:6px 12px 6px 0;font-size:16px">'
                        f'<b>{html.escape(pretty(s.start))}</b></td><td>{btn}</td></tr>')
        if more > 0:
            lines.append(f"  … and {more} more")
            rows.append(f'<tr><td colspan="2" style="color:#666">… and {more} more</td></tr>')
        if older:
            lines += ["", "Still open (already sent): " +
                      ", ".join(pretty(c.start) for c in older[:5])]
        if self.panel_url:
            lines += ["", f"Control panel: {self.panel_url}"]
        text = "\n".join(lines)
        html_body = (
            '<div style="font-family:-apple-system,Segoe UI,sans-serif;color:#111">'
            f'<p style="margin:0 0 8px">Current booking: '
            f'<b>{html.escape(pretty(current.start)) if current else "none"}</b></p>'
            f'<p style="margin:0 0 6px">Newly opened:</p><table>{"".join(rows)}</table>'
            + (f'<p style="color:#666;font-size:13px">Still open (already sent): '
               f'{html.escape(", ".join(pretty(c.start) for c in older[:5]))}</p>'
               if older else "")
            + (f'<p><a href="{html.escape(self.panel_url)}">Open control panel</a></p>'
               if self.panel_url else "")
            + '<p style="color:#888;font-size:12px">Each slot is announced once. '
              'Tap "Keep this one" in the panel to stop alerts for your booking.</p></div>'
        )
        ok = await self._deliver(now, "better", subject, text, html_body,
                                 [pretty(s.start) for s in show])
        if ok:
            self._mark(new, now)
            self.last_email_at = now
            self.last_email_best = best.start
        return ok

    async def send_event(self, now: datetime, subject: str, text: str) -> bool:
        """One-off notice (auto-mode booking results)."""
        body = ('<div style="font-family:-apple-system,Segoe UI,sans-serif">'
                f'<p>{html.escape(text)}</p>'
                + (f'<p><a href="{html.escape(self.panel_url)}">Open control panel</a></p>'
                   if self.panel_url else "") + "</div>")
        return await self._deliver(now, "event", subject, text, body, [])

    async def send_alert(self, key: str, now: datetime, subject: str, text: str,
                         every: timedelta = timedelta(hours=12)) -> bool:
        """Rate-limited problem alert (e.g. login failing)."""
        last = _dt(self.alerts.get(key))
        if last and now - last < every:
            return False
        ok = await self.send_event(now, subject, text)
        if ok:
            self.alerts[key] = _iso(now)
        return ok
