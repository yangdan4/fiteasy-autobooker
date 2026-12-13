"""Control panel (deployed on Render).

Password-protected FastAPI app for overriding the bot: see your booking and
open slots, swap/book/cancel instantly (it talks to FitEasy directly with its
own session), keep a booking, snooze alerts, switch mode, edit rules, and
check on / restart the GitHub Actions bot.

Freshness: the panel never shows old data as if it were current. Every view
says where it came from — the bot's last check or the panel's own live scan,
whichever is newer — and how old it is. The browser asks for a live scan
whenever the newest data is more than a couple of minutes old.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, HTTPException, Request, Response  # noqa: E402
from fastapi.responses import JSONResponse, PlainTextResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from backend.fiteasy_client import FitEasyClient, now_jst  # noqa: E402
from backend.logic import (better_slots, current_reservation, is_locked,  # noqa: E402
                           minute_key, pretty, scan_weeks, slot_ok, snoozed_until)
from backend.models import Preferences, Slot  # noqa: E402
from bot.github_state import make_store  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
PASSWORD = os.getenv("PANEL_PASSWORD", "")
SESSION_SECRET = (os.getenv("SESSION_SECRET") or secrets.token_hex(32)).encode()
COOKIE = "fe_session"
SESSION_DAYS = 180
SECURE_COOKIE = os.getenv("COOKIE_INSECURE", "") != "1"
BOT_FRESH = timedelta(minutes=8)      # bot heartbeat newer than this = healthy
STUCK_AFTER = timedelta(minutes=5)    # a run queued this long = GitHub not starting it

store = make_store()
logs: list[dict] = []
# Last live scan done by the panel itself.
cache: dict[str, Any] = {"checked_at": None, "slots": [], "reservations": []}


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
    if not os.getenv("SESSION_SECRET"):
        print("[warn] SESSION_SECRET is not set — logins won't survive a restart", flush=True)
    yield
    await client.close()
    await store.close()


app = FastAPI(title="Sauna60 control panel", lifespan=lifespan, docs_url=None,
              redoc_url=None, openapi_url=None)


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
    return exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(sig, _sign(exp))


def require_auth(request: Request) -> None:
    if not valid_session(request.cookies.get(COOKIE)):
        raise HTTPException(401, "Not logged in")


def _set_session(resp: Response) -> None:
    resp.set_cookie(COOKIE, make_session(), max_age=SESSION_DAYS * 86400, httponly=True,
                    secure=SECURE_COOKIE, samesite="lax")


@app.get("/healthz")
async def healthz() -> dict[str, bool]:
    """No login, no FitEasy call: the bot pings it to wake the panel when it emails (see notify._wake_panel)."""
    return {"ok": True}


@app.post("/api/login")
async def login(request: Request) -> Response:
    body = await request.json()
    pw = str(body.get("password", ""))
    if not PASSWORD or not hmac.compare_digest(pw.encode(), PASSWORD.encode()):
        await asyncio.sleep(1.0)
        raise HTTPException(401, "Wrong password")
    resp = JSONResponse({"ok": True})
    _set_session(resp)
    return resp


@app.post("/api/logout")
async def logout() -> Response:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


@app.middleware("http")
async def sliding_session(request: Request, call_next):
    """Renew the cookie on use, so an active device never expires."""
    resp = await call_next(request)
    if (request.url.path.startswith("/api/") and request.url.path != "/api/logout"
            and resp.status_code < 400 and valid_session(request.cookies.get(COOKIE))):
        _set_session(resp)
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


def _dt(value: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)[:19]) if value else None
    except ValueError:
        return None


def build_view(slots: list[Slot], reservations: list[Slot], prefs: Preferences,
               checked_at: Optional[str], source: str) -> dict[str, Any]:
    now = now_jst()
    current = current_reservation(reservations, now)
    better = {s.slot_key for s in better_slots(slots, current, prefs, now)}
    return {
        "source": source,
        "checked_at": checked_at,
        "current": ({"start": minute_key(current.start), "label": pretty(current.start),
                     "room": current.room} if current else None),
        "locked": is_locked(prefs, current),
        "slots": [
            {"start": minute_key(s.start), "fits": slot_ok(s, prefs, now),
             "earlier": s.slot_key in better}
            for s in sorted(slots, key=lambda s: s.start) if s.start > now
        ],
    }


def freshest_view(state: dict, prefs: Preferences) -> dict[str, Any]:
    bot_at, panel_at = _dt(state.get("last_check")), _dt(cache["checked_at"])
    if panel_at and (bot_at is None or panel_at >= bot_at):
        return build_view(cache["slots"], cache["reservations"], prefs,
                          cache["checked_at"], "panel")
    slots = [Slot.model_validate(s) for s in state.get("detected") or []]
    res = [Slot.model_validate(s) for s in state.get("reservations") or []]
    return build_view(slots, res, prefs, state.get("last_check"), "bot")


async def live_scan(prefs: Preferences) -> None:
    """Scan FitEasy now and remember the result. Caller holds fe_lock."""
    if not await client.ensure_login():
        raise HTTPException(502, "Could not log in to FitEasy")
    slots, reservations = await client.scan(max(scan_weeks(prefs, now_jst()), 3))
    cache.update(checked_at=now_jst().isoformat(timespec="seconds"),
                 slots=slots, reservations=reservations)


def bot_health(state: dict, prefs: Preferences, wf: dict) -> dict[str, Any]:
    now = now_jst()
    seen = _dt(state.get("updated_at"))
    runs = wf.get("runs") or []
    queued = [r for r in runs if r.get("status") in ("queued", "waiting", "pending")]
    running = any(r.get("status") == "in_progress" for r in runs)
    # The next run always waits queued behind the current one, so a queued run
    # only means GitHub is stuck when nothing is running.
    stuck = not running and any(
        (datetime.utcnow() - datetime.fromisoformat(r["created_at"].rstrip("Z"))) > STUCK_AFTER
        for r in queued if r.get("created_at"))
    fresh = bool(seen and now - seen < BOT_FRESH)
    if not prefs.enabled:
        status, text = "paused", "Paused: not checking, no emails"
    elif wf.get("state") and wf.get("state") != "active":
        status, text = "off", "The GitHub workflow is disabled"
    elif fresh:
        status, text = "ok", "Watching FitEasy"
    elif stuck:
        status, text = "stuck", ("GitHub isn't starting the bot's runs. Check that Actions "
                                 "is enabled in the repo settings")
    elif running or queued:
        status, text = "starting", "A bot run is starting"
    else:
        status, text = "stale", "The bot hasn't reported recently"
    return {"status": status, "text": text, "last_seen": state.get("updated_at"),
            "running": running}


# ------------------------------------------------------------------ api
@app.get("/api/status", dependencies=[Depends(require_auth)])
async def status() -> dict[str, Any]:
    prefs, state, wf = await asyncio.gather(load_prefs(), store.read_state(),
                                            store.workflow_info())
    now = now_jst()
    snooze = snoozed_until(prefs, now)
    return {
        "now": now.isoformat(timespec="seconds"),
        "preferences": prefs.model_dump(mode="json"),
        "view": freshest_view(state, prefs),
        "snoozed_until": snooze.isoformat(timespec="minutes") if snooze else None,
        "health": bot_health(state, prefs, wf),
        "bot": {
            "last_check": state.get("last_check"),
            "last_action": state.get("last_action"),
            "last_error": state.get("last_error"),
            "logs": (state.get("logs") or [])[-80:],
        },
        "workflow": wf,
        "notify": {k: v for k, v in (state.get("notify") or {}).items() if k != "notified"},
        "panel_logs": logs[-40:],
    }


@app.post("/api/scan", dependencies=[Depends(require_auth)])
async def scan_now() -> dict[str, Any]:
    prefs = await load_prefs()
    async with fe_lock:
        await live_scan(prefs)
    return {"view": freshest_view({}, prefs)}


@app.post("/api/book", dependencies=[Depends(require_auth)])
async def book(request: Request) -> dict[str, Any]:
    """Book the slot starting at `start`, cancelling your current booking first
    (FitEasy allows only one). Restores the old one if the new booking fails."""
    body = await request.json()
    start = str(body.get("start", ""))[:16]
    keep = bool(body.get("keep"))
    prefs = await load_prefs()
    async with fe_lock:
        await live_scan(prefs)
        now = now_jst()
        current = current_reservation(cache["reservations"], now)
        if current and minute_key(current.start) == start:
            ok, msg = True, f"You already have {pretty(current.start)}"
        else:
            target = next((s for s in cache["slots"] if minute_key(s.start) == start), None)
            if target is None:
                return {"ok": False, "message": f"{start[5:].replace('T', ' ')} was just "
                        "taken by someone else", "view": freshest_view({}, prefs)}
            if current is None:
                ok = await client.book(target)
                msg = f"Booked {pretty(target.start)}" if ok else "Booking failed"
            else:
                ok, managed = await client.rebook(current, target)
                if ok:
                    msg = f"Moved {pretty(current.start)} → {pretty(target.start)}"
                elif managed is not None:
                    msg = f"Couldn't get {pretty(target.start)}. You still have {pretty(managed.start)}"
                else:
                    msg = (f"Cancelled {pretty(current.start)} but couldn't book "
                           f"{pretty(target.start)} or restore it. Book a slot manually!")
        await live_scan(prefs)
    log("info" if ok else "error", f"Panel: {msg}")
    prefs = await load_prefs()   # re-read: it may have changed during the swap
    if ok and keep:
        prefs.locked_start = start
        await save_prefs(prefs, f"keep {start} (booked from panel)")
    elif ok and prefs.locked_start and prefs.locked_start[:16] != start:
        prefs.locked_start = None   # the kept booking is gone
        await save_prefs(prefs, "clear keep (booking changed)")
    return {"ok": ok, "message": msg, "view": freshest_view({}, prefs)}


@app.post("/api/cancel", dependencies=[Depends(require_auth)])
async def cancel(request: Request) -> dict[str, Any]:
    body = await request.json()
    start = str(body.get("start", ""))[:16]
    prefs = await load_prefs()
    async with fe_lock:
        await live_scan(prefs)
        target = next((r for r in cache["reservations"] if minute_key(r.start) == start), None)
        if target is None:
            return {"ok": False, "message": "That booking no longer exists",
                    "view": freshest_view({}, prefs)}
        ok = await client.cancel(target)
        await live_scan(prefs)
    msg = f"Cancelled {pretty(target.start)}" if ok else "Cancel failed. Check FitEasy"
    log("info" if ok else "error", f"Panel: {msg}")
    return {"ok": ok, "message": msg, "view": freshest_view({}, prefs)}


EDITABLE = set(Preferences.model_fields) - {"shop_id"}


@app.patch("/api/prefs", dependencies=[Depends(require_auth)])
async def patch_prefs(request: Request) -> dict[str, Any]:
    body: dict = await request.json()
    unknown = set(body) - EDITABLE
    if unknown:
        raise HTTPException(400, f"Unknown fields: {', '.join(sorted(unknown))}")
    before = (await load_prefs()).model_dump()
    try:
        prefs = Preferences.model_validate({**before, **body})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc)) from exc
    after = prefs.model_dump()
    changed = [k for k in sorted(body) if before.get(k) != after.get(k)]
    if not changed:
        return {"ok": True, "preferences": prefs.model_dump(mode="json")}
    await save_prefs(prefs, "Settings: " + ", ".join(f"{k} → {after[k]}" for k in changed))
    return {"ok": True, "preferences": prefs.model_dump(mode="json")}


@app.post("/api/snooze", dependencies=[Depends(require_auth)])
async def snooze(request: Request) -> dict[str, Any]:
    body = await request.json()
    prefs = await load_prefs()
    if body.get("hours"):
        prefs.snooze_until = minute_key(now_jst() + timedelta(hours=float(body["hours"])))
    else:
        prefs.snooze_until = str(body["until"])[:16] if body.get("until") else None
    await save_prefs(prefs, f"snooze until {prefs.snooze_until or 'off'}")
    return {"ok": True, "preferences": prefs.model_dump(mode="json")}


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
@app.api_route("/healthz", methods=["GET", "HEAD"], response_class=PlainTextResponse)
async def healthz() -> str:
    return "ok"


ASSET_VERSION = (os.getenv("RENDER_GIT_COMMIT") or str(int(time.time())))[:10]


@app.api_route("/", methods=["GET", "HEAD"])
async def index() -> Response:
    html = (STATIC / "index.html").read_text().replace("{{v}}", ASSET_VERSION)
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
