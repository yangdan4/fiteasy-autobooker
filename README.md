# FitEasy Sauna60 watcher ♨

Watches the **Narimasu (成増) Sauna60 room** calendar and **emails you when a
better (earlier) slot opens** than the one you hold. You decide: tap **Swap to
this** in the email and the control panel does the cancel-then-book for you.
An opt-in **auto-swap** mode still exists if you want the bot to act by itself.

| Piece | Where | What it does |
|---|---|---|
| Bot | GitHub Actions (`bot/runner.py`, `.github/workflows/bot.yml`) | runs nonstop, polls every ~10 s, emails you, or auto-swaps |
| Control panel | Render (`panel/`, `render.yaml`) | see/override everything from your phone |
| Rules | `preferences.json` on the `bot-state` branch | written by the panel, re-read by the bot every cycle (kept off `main`, so a settings change never redeploys the panel) |
| Live state | `state.json` on the `bot-state` branch | status, logs, email memory |

## Email alerts — no repeats

- Each opened slot is announced **once**. The bot remembers announced slots in
  `state.json`, so a slot that flickers closed/open, or a new Actions run, never
  re-sends it. Entries are forgotten after the slot's time passes.
- Several slots opening together come in **one email** (up to 6 listed).
- **Cooldown** (default 10 min): at most one email per cooldown, *except* when a
  newly opened slot beats everything in the last email; that one goes out at once.
- With **no booking**, you're told about the earliest fitting slot, then only
  about slots earlier than that one.
- A failed send is retried (after 2 min) rather than marked as sent.
- If login breaks (password changed), you get one alert per 12 h.

## The panel

Four tabs (bottom bar on a phone, top on a computer):

- **Booking**: your booking, a **Keep this time** switch (no alerts or swaps
  for it; it clears itself when the booking changes), earlier times with
  one-tap **Swap**, and what is being watched ("Watching: Tue 12/15 · starting
  before 18:00"), or a warning when the watched days have passed.
- **Calendar**: week grid like FitEasy's, opening on the week that has your
  watched days or fitting times. Yours ✓, earlier ↑ (with a booking; without
  one these are "fits your rules"), open, and dashed = open but outside your
  rules. **Tap a day at the top to watch it** (a bell marks it). Tap any time to book or swap. Swapping
  cancels first (FitEasy allows one) and **re-books the old slot if the new one
  fails**. Picking a time yourself (later or outside your rules) offers to keep
  it, so alerts don't nag you about it.
- **Alerts**: Email me / Swap automatically / Pause, snooze, and what to watch
  for: a start-time window plus **Days to watch**, either **Specific days**
  (tap them on a month strip; past days drop off) or **Every week** (weekdays,
  optionally between two dates). A line under it says which days that matches,
  and a rule that can never match cannot be saved. Settings saved before
  "specific days" existed with a date window of up to a month (e.g. 12/15–12/15
  plus Tuesday) are read as those days.
- **Activity**: whether the bot is actually running (and why not), emails
  sent, and the log.

The header shows how fresh the data is. When it's older than 2 minutes, the
panel checks FitEasy itself. If your login expires mid-action, you log in on
top of the page and the action carries on.

Email links open the panel at that slot with a confirm button (links are
never acted on by just opening them, so mail scanners can't book anything).

## Setup

The panel is deployed at **https://sauna60-panel.onrender.com** (Render
service `srv-dcb762jrjlhs73c99920`). Secrets are set by one script you run
yourself. It prompts for them with hidden input, sends a test email, then
stores everything in GitHub and Render and starts a bot run:

```bash
./scripts/setup-secrets.sh
```

**Forgot or leaked the panel password?**

```bash
./scripts/reset-panel-password.sh             # type a new one
./scripts/reset-panel-password.sh --generate  # random one, copied to clipboard
```

It updates Render and your local `.env` and redeploys the panel (~2 min). It
asks whether to log out other devices (default: no). Logins last 180 days and
renew while you use the panel; re-running the setup script keeps you logged in.

The manual equivalent is below.

### 1. Email (GitHub secrets for the bot)

Use a Gmail **app password** (Google Account → Security → 2-Step Verification →
App passwords):

```bash
gh secret set SMTP_USER       # your Gmail address
gh secret set SMTP_PASSWORD   # the 16-char app password
gh secret set NOTIFY_TO       # optional, defaults to SMTP_USER
```

Other SMTP providers work too: also set `SMTP_HOST` / `SMTP_PORT` in the workflow.

### 2. Control panel on Render

1. Create a **fine-grained GitHub token** (Settings → Developer settings →
   Fine-grained tokens), *Only select repositories* → this repo, permissions
   **Contents: Read and write** and **Actions: Read and write**.
2. On Render: **New → Blueprint** → pick this repo. It reads `render.yaml` and
   asks for `PANEL_PASSWORD` (your choice), `GH_TOKEN` (step 1),
   `FITEASY_EMAIL`, `FITEASY_PASSWORD`.
3. Tell the bot where the panel lives, so emails get swap buttons:
   ```bash
   gh variable set PANEL_URL --body https://<your-service>.onrender.com
   ```

The free Render plan sleeps after ~15 min idle; the first visit then takes
~30–50 s to wake. Polling runs on GitHub, so the sleep doesn't matter for alerts,
and the bot wakes the panel (`GET /healthz`, no login) as it sends each email, so
the Swap link in it opens at once. The link shows the time straight away and
checks it is still open in the background; booking re-checks FitEasy anyway.

### 3. Bot

Each run polls for ~50 min, and queues the next run as soon as it starts, so
the bot runs back to back with no gap. (GitHub's own cron is best effort; a
`*/5` schedule was firing only every 8–12 h, so the cron is now just a
watchdog that restarts the chain if it breaks.) Turn it off with the panel's
switch or `gh workflow disable bot.yml`; that stops the chain after the
current run. *Pause* in the panel keeps it running but idle. Public repos get
unlimited Actions minutes. *Run now* in the panel restarts it immediately.

## Local development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q tests

# Panel against local files instead of GitHub:
LOCAL_STATE_DIR=data/local COOKIE_INSECURE=1 PANEL_PASSWORD=dev \
  .venv/bin/uvicorn panel.app:app --reload --port 8765
# Bot once against the same files (notify mode never touches your booking):
LOCAL_STATE_DIR=data/local RUN_SECONDS=20 .venv/bin/python -m bot.runner
```

FitEasy credentials come from `.env` (see `.env.example`).

## How booking works

FitEasy is a server-rendered Laravel site (plain HTTP, no headless browser). It
allows **one active reservation**, so moving is always **cancel-then-book**;
if the new booking fails, the client immediately re-grabs the original slot.
After every book/cancel it re-scans to confirm the result rather than trusting
the response page.

## Notes

- This repo is **public**, so `state.json` (your booking time, email subjects)
  is publicly readable. Credentials are only in secrets/env vars.
- `docs/` is the old GitHub Pages dashboard, superseded by the panel.
