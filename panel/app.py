"""Control panel (deployed on Render).

A small password-protected FastAPI app that lets you override the bot:
see your booking + better slots, swap/book/cancel instantly (it talks to
FitEasy directly with its own session), lock the booking you want to keep,
snooze alerts, switch notify/auto mode, edit rules, and pause/resume the
GitHub Actions bot. Preferences are written to preferences.json in the repo,
which the bot re-reads every ~10s.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, HTTPException, Request, Response  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from backend.fiteasy_client import FitEasyClient, now_jst  # noqa: E402
from backend.logic import (better_slots, current_reservation, is_locked,  # noqa: E402
                           minute_key, pretty, slot_ok, snoozed_until)
from backend.models import Preferences, Slot  # noqa: E402
from bot.github_state import make_store  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
PASSWORD = os.getenv("PANEL_PASSWORD", "")
SESSION_SECRET = (os.getenv("SESSION_SECRET") or secrets.token_hex(32)).encode()
COOKIE = "fe_session"
SESSION_DAYS = 90
SECURE_COOKIE = os.getenv("COOKIE_INSECURE", "") != "1"

store = make_store()
logs: list[dict] = []


def log(level: str, message: str) -> None:
    logs.append({"ts": now_jst().isoformat(timespec="seconds"), "level": level,
                 "message": message})
    del logs[:-100]
    print(f"[{level}] {message}", flush=True)


client = FitEasyClient(log=log)
fe_lock = asyncio.Lock()   # one FitEasy operation at a time


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not PASSWORD:
        print("[warn] PANEL_PASSWORD is not set — the panel will refuse logins", flush=True)
    yield
    await client.close()
    await store.close()


app = FastAPI(title="Sauna60 control panel", lifespan=lifespan, docs_url=None,
              redoc_url=None)


# ------------------------------------------------------------------ auth
def _sign(payload: str) -> str:
    return hmac.new(SESSION_SECRET, payload.encode(), hashlib.sha256).hexdigest()


def make_session() -> str:
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    return f"{exp}.{_sign(exp)}"


def valid_session(value: Optional[str]) -> bool:
    if not value or "." not in value:
        return False
    exp, sig = value.split(".", 1)
    return hmac.compare_digest(sig, _sign(exp)) and exp.isdigit() and int(exp) > time.time()


def require_auth(request: Request) -> None:
    if not valid_session(request.cookies.get(COOKIE)):
        raise HTTPException(401, "Not logged in")


@app.post("/api/login")
async def login(request: Request) -> Response:
    body = await request.json()
    pw = str(body.get("password", ""))
    if not PASSWORD or not hmac.compare_digest(pw.encode(), PASSWORD.encode()):
        await asyncio.sleep(1.0)
        raise HTTPException(401, "Wrong password")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, make_session(), max_age=SESSION_DAYS * 86400, httponly=True,
                    secure=SECURE_COOKIE, samesite="lax")
    return resp


@app.post("/api/logout")
async def logout() -> Response:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


# ------------------------------------------------------------------ helpers
async def load_prefs() -> Preferences:
    try:
        return Preferences.model_validate(await store.read_prefs())
    except Exception:  # noqa: BLE001
        return Preferences()


async def save_prefs(prefs: Preferences, message: str) -> None:
    await store.write_prefs(prefs.model_dump(mode="json"), message)
    log("info", message)


def slot_view(s: Slot, prefs: Preferences, current: Optional[Slot], now) -> dict:
    cands = {c.slot_key for c in better_slots([s], current, prefs, now)}
    return {
        "start": minute_key(s.start), "label": pretty(s.start), "room": s.room,
        "ok": slot_ok(s, prefs, now), "better": s.slot_key in cands,
    }


def res_view(r: Optional[Slot]) -> Optional[dict]:
    if r is None:
        return None
    return {"start": minute_key(r.start), "label": pretty(r.start), "room": r.room,
            "reservation_id": r.reservation_id}


async def live_scan(prefs: Preferences, weeks: Optional[int] = None):
    if not await client.ensure_login():
        raise HTTPException(502, "Could not log in to FitEasy")
    return await client.scan(weeks or prefs.weeks_to_scan)


# ------------------------------------------------------------------ api
@app.get("/api/status", dependencies=[Depends(require_auth)])
async def status() -> dict[str, Any]:
    prefs, state, wf = await asyncio.gather(load_prefs(), store.read_state(),
                                            store.workflow_info())
    now = now_jst()
    current = Slot.model_validate(state["current"]) if state.get("current") else None
    detected = [Slot.model_validate(s) for s in state.get("detected") or []]
    return {
        "now": now.isoformat(timespec="seconds"),
        "preferences": prefs.model_dump(mode="json"),
        "workflow": wf,
        "bot": {
            "updated_at": state.get("updated_at"),
            "last_check": state.get("last_check"),
            "last_action": state.get("last_action"),
            "last_error": state.get("last_error"),
            "logged_in": state.get("logged_in"),
            "logs": (state.get("logs") or [])[-60:],
        },
        "current": res_view(current),
        "locked": is_locked(prefs, current),
        "snoozed_until": (s.isoformat(timespec="minutes")
                          if (s := snoozed_until(prefs, now)) else None),
        "slots": [slot_view(s, prefs, current, now) for s in detected if s.start > now],
        "notify": {k: v for k, v in (state.get("notify") or {}).items() if k != "notified"},
        "panel_logs": logs[-30:],
        "source": "bot",
    }


@app.post("/api/scan", dependencies=[Depends(require_auth)])
async def scan_now() -> dict[str, Any]:
    prefs = await load_prefs()
    async with fe_lock:
        slots, reservations = await live_scan(prefs)
    now = now_jst()
    current = current_reservation(reservations, now)
    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "current": res_view(current),
        "locked": is_locked(prefs, current),
        "slots": [slot_view(s, prefs, current, now) for s in slots if s.start > now],
        "source": "live",
    }


@app.post("/api/book", dependencies=[Depends(require_auth)])
async def book(request: Request) -> dict[str, Any]:
    """Book the slot starting at `start` — cancelling your current booking first
    (FitEasy allows only one). Restores the old one if the new booking fails."""
    body = await request.json()
    start = str(body.get("start", ""))[:16]
    keep = bool(body.get("keep"))
    prefs = await load_prefs()
    async with fe_lock:
        weeks = max(prefs.weeks_to_scan, 3)
        slots, reservations = await live_scan(prefs, weeks)
        now = now_jst()
        current = current_reservation(reservations, now)
        if current and minute_key(current.start) == start:
            return {"ok": True, "message": f"You already have {pretty(current.start)}",
                    "current": res_view(current)}
        target = next((s for s in slots if minute_key(s.start) == start), None)
        if target is None:
            raise HTTPException(409, "That slot is no longer available")
        if current is None:
            ok = await client.book(target)
            managed = target if ok else None
            msg = f"Booked {pretty(target.start)}" if ok else "Booking failed"
        else:
            ok, managed = await client.rebook(current, target)
            if ok:
                msg = f"Moved {pretty(current.start)} → {pretty(target.start)}"
            elif managed is not None:
                msg = f"Could not get {pretty(target.start)}; still holding {pretty(managed.start)}"
            else:
                msg = (f"Cancelled {pretty(current.start)} but could not book "
                       f"{pretty(target.start)} or restore it — book manually!")
    log("info" if ok else "error", f"Panel: {msg}")
    if ok and keep:
        prefs = await load_prefs()
        prefs.locked_start = start
        await save_prefs(prefs, f"lock {start} (booked from panel)")
    return {"ok": ok, "message": msg, "current": res_view(managed)}


@app.post("/api/cancel", dependencies=[Depends(require_auth)])
async def cancel(request: Request) -> dict[str, Any]:
    body = await request.json()
    start = str(body.get("start", ""))[:16]
    prefs = await load_prefs()
    async with fe_lock:
        _, reservations = await live_scan(prefs, max(prefs.weeks_to_scan, 3))
        target = next((r for r in reservations if minute_key(r.start) == start), None)
        if target is None:
            raise HTTPException(404, "Reservation not found")
        ok = await client.cancel(target)
    msg = f"Cancelled {pretty(target.start)}" if ok else "Cancel failed"
    log("info" if ok else "error", f"Panel: {msg}")
    return {"ok": ok, "message": msg}


EDITABLE = set(Preferences.model_fields) - {"shop_id"}


@app.patch("/api/prefs", dependencies=[Depends(require_auth)])
async def patch_prefs(request: Request) -> dict[str, Any]:
    body: dict = await request.json()
    unknown = set(body) - EDITABLE
    if unknown:
        raise HTTPException(400, f"Unknown fields: {', '.join(sorted(unknown))}")
    merged = {**(await load_prefs()).model_dump(), **body}
    try:
        prefs = Preferences.model_validate(merged)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc)) from exc
    await save_prefs(prefs, "prefs: " + ", ".join(f"{k}={body[k]}" for k in sorted(body)))
    return {"ok": True, "preferences": prefs.model_dump(mode="json")}


@app.post("/api/snooze", dependencies=[Depends(require_auth)])
async def snooze(request: Request) -> dict[str, Any]:
    body = await request.json()
    prefs = await load_prefs()
    if body.get("hours"):
        until = now_jst() + timedelta(hours=float(body["hours"]))
        prefs.snooze_until = minute_key(until)
    else:
        prefs.snooze_until = str(body["until"])[:16] if body.get("until") else None
    await save_prefs(prefs, f"snooze until {prefs.snooze_until or 'off'}")
    return {"ok": True, "snooze_until": prefs.snooze_until}


@app.post("/api/workflow", dependencies=[Depends(require_auth)])
async def workflow(request: Request) -> dict[str, Any]:
    body = await request.json()
    if body.get("action") == "run":
        await store.dispatch_workflow()
        log("info", "Bot run requested")
    else:
        enabled = bool(body.get("enabled"))
        await store.set_workflow_enabled(enabled)
        log("info", f"GitHub workflow {'enabled' if enabled else 'disabled'}")
    return {"ok": True, "workflow": await store.workflow_info()}


@app.get("/api/debug/last-html", dependencies=[Depends(require_auth)],
         response_class=PlainTextResponse)
async def last_html() -> str:
    return client.last_html or "(no page fetched yet)"


# ------------------------------------------------------------------ pages
@app.get("/healthz", response_class=PlainTextResponse)
async def healthz() -> str:
    return "ok"


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
