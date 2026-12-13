"use strict";

/* =====================================================================
   Sauna60 control panel
   All slot times are JST wall-clock strings ("2026-12-11T14:00"), handled
   as strings so the page is right whatever timezone the phone is in.
   ===================================================================== */

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const SLOT_MIN = 60;
const STALE_MS = 2 * 60 * 1000;          // auto-check FitEasy when data is older
const RULE_FIELDS = ["earliest_time", "latest_time", "watch_dates", "date_from", "date_to", "allowed_weekdays",
  "min_improvement_minutes", "min_lead_minutes", "weeks_to_scan", "notify_cooldown_minutes", "dry_run"];

const st = {
  s: null,            // last /api/status
  view: null,         // freshest {source, checked_at, current, locked, slots}
  tab: "booking",
  week: 0,
  scanning: false,
  lastScanAt: 0,
  draft: null,        // rules being edited
  go: new URLSearchParams(location.search).get("go"),
  dayMode: "weekly",  // rules form: "dates" (specific days) or "weekly"
  stashDates: [],     // specific days kept while the form shows the weekly rule
  weekChosen: false,  // the calendar opened on the week that matters
};

/* ------------------------------------------------------------ time helpers */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pad = (n) => String(n).padStart(2, "0");
// Absolute instant for a timestamp; naive strings are JST.
function instant(s) {
  if (!s) return null;
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? s : String(s).slice(0, 19) + "+09:00");
}
function todayJST() { return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Tokyo" }).format(new Date()); }
function nowJSTKey() {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Tokyo", hourCycle: "h23",
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })
    .formatToParts(new Date()).map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;
}
const dayDate = (ds) => new Date(ds + "T00:00:00Z");
function addDays(ds, n) { const d = dayDate(ds); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }
const dow = (ds) => (dayDate(ds).getUTCDay() + 6) % 7;          // Mon = 0
const mondayOf = (ds) => addDays(ds, -dow(ds));
const md = (ds) => `${+ds.slice(5, 7)}/${+ds.slice(8, 10)}`;
const dayLabel = (ds) => `${WD[dow(ds)]} ${md(ds)}`;
const hm = (key) => key.slice(11, 16);
function endTime(key) { const m = +key.slice(11, 13) * 60 + +key.slice(14, 16) + SLOT_MIN; return `${pad(Math.floor(m / 60) % 24)}:${pad(m % 60)}`; }
const slotLabel = (key) => `${dayLabel(key.slice(0, 10))} ${hm(key)}`;
function minutesBetween(a, b) { return Math.round((instant(b) - instant(a)) / 60000); }
function humanSpan(min) {
  min = Math.abs(min);
  const d = Math.floor(min / 1440), h = Math.floor((min % 1440) / 60), m = min % 60;
  if (d) return h ? `${d}d ${h}h` : `${d} day${d > 1 ? "s" : ""}`;
  if (h) return m ? `${h}h ${m}m` : `${h} hour${h > 1 ? "s" : ""}`;
  return `${m} min`;
}
function ago(s) {
  const t = instant(s);
  if (!t) return "never";
  const m = Math.round((Date.now() - t) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  if (m < 48 * 60) return `${Math.round(m / 60)} h ago`;
  return `${Math.round(m / 1440)} days ago`;
}
function untilText(key) {
  const min = minutesBetween(nowJSTKey(), key);
  if (min < 0) return "now";
  if (min < 60 * 20) return `in ${humanSpan(min)}`;
  const days = Math.round((dayDate(key.slice(0, 10)) - dayDate(todayJST())) / 86400000);
  return days === 1 ? "tomorrow" : `in ${days} days`;
}

/* ------------------------------------------------------------ api + auth */
let loginWaiters = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function api(path, { method = "GET", body } = {}) {
  for (let attempt = 0; attempt < 4; attempt++) {
    let res;
    try {
      res = await fetch(path, {
        method, credentials: "same-origin",
        headers: body ? { "Content-Type": "application/json" } : {},
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch {
      if (attempt < 2) { await sleep(1500); continue; }
      throw new Error("Can't reach the panel. Check your connection");
    }
    if (res.status === 401 && path !== "/api/login") { await needLogin(); continue; }
    if ([502, 503, 504].includes(res.status) && attempt < 3) { await sleep(2500); continue; }  // waking / redeploying
    let data = {};
    try { data = await res.json(); } catch { /* not json */ }
    if (!res.ok) throw new Error(data.detail || `Something went wrong (${res.status})`);
    return data;
  }
  throw new Error("The panel isn't responding. Try again in a minute");
}

function needLogin() {
  return new Promise((resolve) => {
    loginWaiters.push(resolve);
    $("#loginMsg").textContent = st.s ? "Your session ended. Log in to carry on where you were." : "Log in to continue";
    $("#login").hidden = false;
    setTimeout(() => $("#pw").focus(), 50);
  });
}

$("#loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#loginErr").textContent = "";
  const btn = e.submitter || $("#loginForm button");
  btn.disabled = true;
  try {
    await api("/api/login", { method: "POST", body: { password: $("#pw").value } });
    $("#pw").value = "";
    $("#login").hidden = true;
    const waiters = loginWaiters; loginWaiters = [];
    waiters.forEach((r) => r());
  } catch (err) {
    $("#loginErr").textContent = err.message;
  } finally { btn.disabled = false; }
});

/* ------------------------------------------------------------ toast */
function toast(msg, { bad = false, ms = 3500 } = {}) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("bad", bad);
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), ms);
}
async function guard(fn, btn) {
  if (btn) btn.disabled = true;
  try { return await fn(); }
  catch (e) { toast(e.message, { bad: true, ms: 5000 }); }
  finally { if (btn) btn.disabled = false; }
}

/* ------------------------------------------------------------ data */
function newer(a, b) {
  if (!a) return b; if (!b) return a;
  return (instant(b.checked_at) || 0) >= (instant(a.checked_at) || 0) ? b : a;
}

async function refresh() {
  const s = await api("/api/status");
  st.s = s;
  st.view = newer(st.view, s.view);
  // lock state always follows the latest preferences
  const lock = s.preferences.locked_start;
  st.view = { ...st.view, locked: !!(lock && st.view.current && st.view.current.start === lock.slice(0, 16)) };
  if (!isDirty()) resetDraft();
  render();
  autoScan();
  if (st.go) handleDeepLink();
}

function viewAgeMs() { const t = instant(st.view && st.view.checked_at); return t ? Date.now() - t : Infinity; }

function autoScan() {
  if (st.scanning || document.hidden) return;
  if (viewAgeMs() > STALE_MS && Date.now() - st.lastScanAt > 60000) scan();
}

async function scan({ quiet = true } = {}) {
  if (st.scanning) return;
  st.scanning = true; st.lastScanAt = Date.now();
  renderFresh();
  try {
    const r = await api("/api/scan", { method: "POST" });
    applyView(r.view);
    if (!quiet) toast("Up to date");
  } catch (e) {
    toast(e.message, { bad: true });
  } finally {
    st.scanning = false;
    renderFresh();
  }
}

function applyView(v) {
  const lock = st.s && st.s.preferences.locked_start;
  st.view = { ...v, locked: !!(lock && v.current && v.current.start === lock.slice(0, 16)) };
  render();
}

async function patchPrefs(body, msg) {
  const r = await api("/api/prefs", { method: "PATCH", body });
  st.s.preferences = r.preferences;
  if (msg) toast(msg);
  applyView(st.view);
  refresh().catch(() => {});
}

/* ------------------------------------------------------------ render */
function render() {
  if (!st.s || !st.view) return;
  renderFresh();
  renderHealth();
  renderBooking();
  renderCalendar();
  renderAlerts();
  renderActivity();
}

function renderFresh() {
  const b = $("#freshBtn");
  b.classList.toggle("busy", st.scanning);
  if (st.scanning) { $("#freshText").textContent = "Checking FitEasy…"; b.classList.remove("stale"); return; }
  if (!st.view) return;
  b.classList.toggle("stale", viewAgeMs() > STALE_MS);
  $("#freshText").textContent = st.view.checked_at ? `Updated ${ago(st.view.checked_at)}` : "Not checked yet";
}

function healthLevel(h) {
  return { ok: "ok", starting: "warn", paused: "off", stale: "warn", stuck: "bad", off: "bad" }[h.status] || "warn";
}

function renderHealth() {
  const h = st.s.health, lvl = healthLevel(h);
  const dot = $("#healthDot");
  dot.className = "dot " + (lvl === "bad" ? "bad" : lvl === "warn" ? "warn" : "");
  let html = "";
  if (h.status === "stuck" || h.status === "off" || (h.status === "stale" && st.s.preferences.enabled)) {
    html = `<div class="banner ${lvl === "bad" ? "bad" : ""}"><div><b>The bot isn't checking right now</b>${esc(h.text)}. ` +
      `You won't get alerts until it runs. <a href="#activity">Details</a></div></div>`;
  }
  $("#healthBanner").innerHTML = st.tab === "activity" ? "" : html;
}

const upcoming = (dates) => (dates || []).filter((d) => d >= todayJST());
function daysText(dates, max = 3) {
  const L = dates.map(dayLabel);
  return L.length <= max ? L.join(", ") : `${L.slice(0, max).join(", ")} +${L.length - max} more`;
}

function rulesSummary(p, holding = true) {
  const parts = [];
  const days = p.allowed_weekdays || [];
  if ((p.watch_dates || []).length) {
    const up = upcoming(p.watch_dates);
    parts.push(up.length ? daysText(up) : "no days left");
  } else if (days.length && days.length < 7) {
    const wk = [0, 1, 2, 3, 4].every((d) => days.includes(d)) && days.length === 5;
    const we = days.length === 2 && days.includes(5) && days.includes(6);
    parts.push(wk ? "Weekdays" : we ? "Weekends" : days.map((d) => WD[d]).join(", ") + (days.length === 1 ? " only" : ""));
  }
  const from = p.earliest_time && p.earliest_time !== "00:00" ? p.earliest_time : null;
  const to = p.latest_time && p.latest_time < "23:59" ? p.latest_time : null;
  if (from && to) parts.push(`starting ${from}–${to}`);
  else if (to) parts.push(`starting before ${to}`);
  else if (from) parts.push(`starting after ${from}`);
  if (!(p.watch_dates || []).length && (p.date_from || p.date_to)) parts.push(`${p.date_from ? md(p.date_from) : "now"}–${p.date_to ? md(p.date_to) : "…"}`);
  if (holding && p.min_improvement_minutes > 0) parts.push(`≥ ${p.min_improvement_minutes} min earlier`);   // only means something with a booking
  return parts.length ? parts.join(" · ") : "Any time";
}

function earlierSlots() { return st.view.slots.filter((s) => s.earlier); }

function renderBooking() {
  const v = st.view, cur = v.current, p = st.s.preferences;
  const hero = $("#hero");
  if (cur) {
    hero.innerHTML = `
      <div class="eyebrow">Your booking</div>
      <div class="hero-date">${esc(dayLabel(cur.start.slice(0, 10)))}</div>
      <div class="hero-time">${esc(hm(cur.start))}–${esc(endTime(cur.start))}</div>
      <div class="hero-sub">${esc(untilText(cur.start))}${cur.room ? ` · Room ${esc(cur.room)}` : ""}</div>
      <div class="keep">
        <label class="switch"><input type="checkbox" id="keepSwitch" ${v.locked ? "checked" : ""}><i></i>Keep this time</label>
        <p class="keep-help">${v.locked ? "No alerts or swaps while you hold this booking." : "You'll hear about earlier times. Turn on to stop that for this booking."}</p>
      </div>
      <div class="actions">
        <button class="btn" type="button" data-goto="calendar">Change time</button>
        <button class="btn danger" type="button" id="cancelBtn">Cancel booking</button>
      </div>`;
  } else {
    hero.innerHTML = `
      <div class="eyebrow">Your booking</div>
      <div class="hero-empty">No booking</div>
      <div class="hero-sub">${(p.watch_dates || []).length && upcoming(p.watch_dates).length
        ? `You'll get an email when a time on ${esc(daysText(upcoming(p.watch_dates)))} opens.`
        : "Pick a time, or get an email when one that fits your rules opens."}</div>
      <div class="actions"><button class="btn primary" type="button" data-goto="calendar">Pick a time</button></div>`;
  }

  const list = earlierSlots();
  $("#listTitle").textContent = cur ? "Earlier times" : "Times that fit your rules";
  let html;
  const watched = p.watch_dates || [], left = upcoming(watched);
  if (watched.length && !left.length) {
    html = `<div class="item empty warn-text">The days you were watching have passed, so nothing will match.
      <a href="#alerts">Pick new days</a></div>`;
  } else if (!list.length) {
    const why = !p.enabled ? "Alerts are paused." : (v.locked ? "You're keeping this booking, so no alerts." : "You'll get an email the moment one opens.");
    const what = cur ? "Nothing earlier right now." : left.length ? `Nothing open on ${daysText(left)} yet.` : "Nothing that fits right now.";
    html = `<div class="item empty">${esc(what)} ${why}</div>`;
  } else {
    html = list.slice(0, 6).map((s) => {
      const gain = cur ? `${humanSpan(minutesBetween(s.start, cur.start))} earlier` : untilText(s.start);
      return `<div class="item"><div class="main"><div class="t">${esc(slotLabel(s.start))}</div>
        <div class="s ${cur ? "good" : ""}">${esc(gain)}</div></div>
        <button class="btn primary small" type="button" data-slot="${esc(s.start)}">${cur ? "Swap" : "Book"}</button></div>`;
    }).join("");
    if (list.length > 6) html += `<button class="item more" type="button" data-goto="calendar">See all ${list.length} in the calendar</button>`;
  }
  $("#earlierList").innerHTML = html;
  $("#rulesLine").innerHTML = `${cur ? "Earlier than your booking, on" : "Watching"}: <b>${esc(rulesSummary(p, !!cur))}</b> · <a href="#alerts">Edit</a>`;

  const mode = !p.enabled ? "off" : p.mode;
  const snooze = st.s.snoozed_until;
  const [dotCls, title, sub] = mode === "off" ? ["off", "Paused", "Not checking or emailing"]
    : snooze ? ["warn", `Snoozed until ${slotLabel(snooze)}`, "No emails until then"]
    : mode === "auto" ? ["warn", p.dry_run ? "Auto-swap (dry run)" : "Auto-swap on", "The bot moves your booking by itself"]
    : ["", "Email alerts on", `Emails go to you when ${cur ? "an earlier time" : "a time you're watching"} opens${st.s.notify.email_configured === false ? " (email not set up!)" : ""}`];
  $("#alertsSummary").innerHTML = `<span class="status-dot ${dotCls}"></span><div class="main"><b>${esc(title)}</b><div class="s" style="color:var(--muted);font-size:13px">${esc(sub)}</div></div><span class="chev">›</span>`;
}

function calendarModel() {
  const slots = st.view.slots, cur = st.view.current;
  const today = todayJST(), thisMon = mondayOf(today);
  const keys = slots.map((s) => s.start).concat(cur ? [cur.start] : []);
  const lastDay = keys.length ? keys.reduce((a, b) => (a > b ? a : b)).slice(0, 10) : today;
  const weeks = Math.max(1, Math.floor((dayDate(mondayOf(lastDay)) - dayDate(thisMon)) / (7 * 86400000)) + 1);
  const times = [...new Set(keys.map(hm))].sort();
  return { today, thisMon, weeks, times };
}

function firstUsefulWeek(m) {
  // the week of the first watched day, else of the first time that fits: an empty "this week" (Sunday evening,
  // everything past) hides what the user is looking for
  const w = upcoming(st.s.preferences.watch_dates)[0] || (st.view.slots.find((s) => s.fits) || {}).start;
  return w ? Math.floor((dayDate(mondayOf(w.slice(0, 10))) - dayDate(m.thisMon)) / (7 * 86400000)) : 0;
}

function renderCalendar() {
  const m = calendarModel();
  if (!st.weekChosen && st.view.slots.length) { st.week = firstUsefulWeek(m); st.weekChosen = true; }
  st.week = Math.min(Math.max(0, st.week), m.weeks - 1);
  const mon = addDays(m.thisMon, st.week * 7), sun = addDays(mon, 6);
  $("#weekTitle").textContent = `${md(mon)} – ${md(sun)}${st.week === 0 ? " · this week" : ""}`;
  $("#weekPrev").disabled = st.week === 0;
  $("#weekNext").disabled = st.week >= m.weeks - 1;
  const onlyFit = $("#onlyFit").checked;
  const bySlot = new Map(st.view.slots.map((s) => [s.start, s]));
  const mine = st.view.current && st.view.current.start;
  const nowKey = nowJSTKey();
  const watched = new Set(st.s.preferences.watch_dates || []);
  $("#lgBetter").textContent = st.view.current ? "Earlier" : "Fits your rules";

  let html = `<div></div>`;
  for (let i = 0; i < 7; i++) {
    const d = addDays(mon, i), on = watched.has(d), past = d < m.today;
    html += `<button type="button" class="dh ${d === m.today ? "today" : ""} ${past ? "past" : ""} ${on ? "watched" : ""}" data-watch="${d}"
      aria-pressed="${on}" aria-label="${esc(dayLabel(d))}${on ? ", watched" : ""}" ${past ? "disabled" : ""}>${WD[i]}<b>${+d.slice(8, 10)}</b><i class="bell" aria-hidden="true"></i></button>`;
  }
  if (!m.times.length) {
    $("#cal").innerHTML = html;
    $("#calHint").textContent = "No open times found. Tap Updated… at the top to check FitEasy again.";
    return;
  }
  for (const t of m.times) {
    html += `<div class="tm">${t}</div>`;
    for (let i = 0; i < 7; i++) {
      const key = `${addDays(mon, i)}T${t}`;
      const s = bySlot.get(key);
      if (key === mine) html += `<button class="c mine" type="button" data-slot="${key}" aria-label="Your booking ${esc(slotLabel(key))}">✓</button>`;
      else if (s && (s.fits || !onlyFit)) {
        const cls = s.earlier ? "earlier" : s.fits ? "open" : "outside";
        const what = s.earlier ? (mine ? "earlier" : "fits your rules") : s.fits ? "open" : "outside your rules";
        html += `<button class="c ${cls} ${s.earlier && mine ? "up" : ""}" type="button" data-slot="${key}" aria-label="${esc(slotLabel(key))}, ${what}"></button>`;
      } else html += `<div class="c ${key < nowKey ? "" : "none"}"></div>`;
    }
  }
  $("#cal").innerHTML = html;
  const open = st.view.slots.length;
  $("#calHint").textContent = `${open} open time${open === 1 ? "" : "s"} over the next ${m.weeks} week${m.weeks === 1 ? "" : "s"}. Tap one to book or swap.`;
}

function pickRules(p) { const o = {}; RULE_FIELDS.forEach((k) => { o[k] = Array.isArray(p[k]) ? [...p[k]] : p[k]; }); return o; }
const modeOf = (p) => ((p.watch_dates || []).length ? "dates" : "weekly");
function resetDraft() {
  st.draft = pickRules(st.s.preferences);
  st.dayMode = modeOf(st.draft);
  st.stashDates = [];
}
function isDirty() {
  if (!st.draft || !st.s) return false;
  return st.dayMode !== modeOf(st.s.preferences) || JSON.stringify(st.draft) !== JSON.stringify(pickRules(st.s.preferences));
}

// The days the rules can match from today on (time of day aside), so an impossible rule shows before it is saved
function matchDays(d) {
  const today = todayJST(), n = Math.max(1, d.weeks_to_scan || 3) * 7, out = [];
  if (st.dayMode === "dates") return upcoming(d.watch_dates);
  for (let i = 0; i < n; i++) {
    const day = addDays(today, i);
    if (!d.allowed_weekdays.includes(dow(day))) continue;
    if (d.date_from && day < d.date_from) continue;
    if (d.date_to && day > d.date_to) continue;
    out.push(day);
  }
  return out;
}

function timeText(d) {
  const from = d.earliest_time && d.earliest_time !== "00:00" ? d.earliest_time : null;
  const to = d.latest_time && d.latest_time < "23:59" ? d.latest_time : null;
  return from && to ? `starting ${from}–${to}` : to ? `starting before ${to}` : from ? `starting after ${from}` : "any time of day";
}

function renderPicker(d) {
  const today = todayJST(), mon = mondayOf(today), weeks = Math.max(1, d.weeks_to_scan || 3);
  const open = new Set(((st.view && st.view.slots) || []).map((s) => s.start.slice(0, 10)));
  let html = WD.map((w) => `<span class="ph">${w.slice(0, 2)}</span>`).join("");
  for (let i = 0; i < weeks * 7; i++) {
    const day = addDays(mon, i), past = day < today, on = d.watch_dates.includes(day);
    const label = +day.slice(8, 10) === 1 || i === 0 ? `<small>${+day.slice(5, 7)}月</small>` : "";
    html += `<button type="button" class="pd ${on ? "on" : ""} ${open.has(day) ? "has" : ""}" data-pick="${day}" aria-pressed="${on}"
      aria-label="${esc(dayLabel(day))}${open.has(day) ? ", has open times" : ""}" ${past ? "disabled" : ""}>${label}${+day.slice(8, 10)}</button>`;
  }
  $("#picker").innerHTML = html;
}

(function fillHourSelects() {
  const hours = Array.from({ length: 24 }, (_, h) => `${pad(h)}:00`);
  $("#f-from").innerHTML = `<option value="00:00">Any time</option>` + hours.slice(1).map((h) => `<option value="${h}">${h}</option>`).join("");
  $("#f-to").innerHTML = hours.slice(1).map((h) => `<option value="${h}">${h}</option>`).join("") + `<option value="23:59">Any time</option>`;
})();

function ensureOption(sel, value) {
  if (value && ![...sel.options].some((o) => o.value === value)) sel.add(new Option(value, value));
}

function renderAlerts() {
  const p = st.s.preferences;
  const mode = !p.enabled ? "off" : p.mode;
  $$("#modeOptions .option").forEach((o) => o.classList.toggle("on", o.dataset.mode === mode));
  const sn = st.s.snoozed_until;
  $("#snoozeText").textContent = sn ? `Snoozed until ${slotLabel(sn)}` : "Not snoozed. Alerts go out as soon as a time opens.";
  $("#snoozeOff").hidden = !sn;

  // rules form ← draft (don't clobber a field being typed in)
  const f = $("#rules"), d = st.draft;
  ensureOption(f.earliest_time, d.earliest_time);
  ensureOption(f.latest_time, d.latest_time);
  for (const k of ["earliest_time", "latest_time", "min_improvement_minutes", "min_lead_minutes", "weeks_to_scan", "notify_cooldown_minutes", "date_from", "date_to"]) {
    if (document.activeElement !== f[k]) f[k].value = d[k] ?? "";
  }
  f.dry_run.checked = !!d.dry_run;
  $$("[data-daymode]").forEach((b) => { const on = b.dataset.daymode === st.dayMode; b.classList.toggle("on", on); b.setAttribute("aria-checked", on); });
  $("#pickDates").hidden = st.dayMode !== "dates";
  $("#pickWeekly").hidden = st.dayMode !== "weekly";
  renderPicker(d);
  $("#days").innerHTML = WD.map((w, i) => `<button type="button" class="${d.allowed_weekdays.includes(i) ? "on" : ""}" data-day="${i}" aria-pressed="${d.allowed_weekdays.includes(i)}">${w.slice(0, 2)}</button>`).join("");
  renderMatches();
  $("#savebar").hidden = !isDirty();
}

function renderMatches() {
  const d = st.draft, days = matchDays(d), el = $("#matches");
  el.classList.toggle("warn-text", !days.length);
  el.textContent = !days.length
    ? (st.dayMode === "dates" ? "Pick at least one day." : "No day matches these days and dates, so you would never hear of a time.")
    : `Watching ${days.length === 1 ? "" : days.length + " days: "}${daysText(days, 4)}, ${timeText(d)}.`;
}

function renderActivity() {
  const h = st.s.health, wf = st.s.workflow, lvl = healthLevel(h);
  const wfOn = wf.state === "active";
  const stuckHelp = h.status === "stuck"
    ? `<p class="hint" style="margin:10px 0 0">On GitHub, open <a href="https://github.com/yangdan4/fiteasy-autobooker/settings/actions" target="_blank" rel="noopener">Settings → Actions</a> and make sure Actions are allowed.</p>` : "";
  $("#botCard").innerHTML = `
    <div class="bot-head"><span class="status-dot ${lvl === "ok" ? "" : lvl}"></span><b>${esc(h.text)}</b></div>
    <div class="bot-meta">Last report ${esc(ago(h.last_seen))}${h.running ? " · running now" : ""}</div>
    ${st.s.bot.last_action ? `<p class="bot-action">${esc(st.s.bot.last_action)}</p>` : ""}
    ${stuckHelp}
    <div class="bot-ctl">
      <label class="switch"><input type="checkbox" id="wfSwitch" ${wfOn ? "checked" : ""}><i></i>Runs nonstop on GitHub</label>
      <button class="btn small" type="button" id="runNow">Run now</button>
    </div>`;

  const hist = ((st.s.notify && st.s.notify.history) || []).slice().reverse();
  const notConfigured = st.s.notify && st.s.notify.email_configured === false;
  $("#emailList").innerHTML = (notConfigured ? `<div class="item empty" style="color:var(--warn)">Email isn't set up. Run scripts/setup-secrets.sh.</div>` : "") +
    (hist.length ? hist.slice(0, 20).map((e) => `<div class="item"><div class="main"><div class="t" style="font-size:14px">${esc(e.subject)}</div>
      <div class="s">${esc(ago(e.at))}${e.ok ? "" : ` · <span style="color:var(--danger)">failed: ${esc(e.error || "")}</span>`}</div></div></div>`).join("")
      : `<div class="item empty">No emails yet.</div>`);

  const logs = [...(st.s.bot.logs || []).map((l) => ({ ...l, src: "bot" })), ...(st.s.panel_logs || []).map((l) => ({ ...l, src: "panel" }))]
    .sort((a, b) => (instant(a.ts) < instant(b.ts) ? 1 : -1)).slice(0, 150);
  $("#log").innerHTML = logs.length ? logs.map((l) =>
    `<li class="${esc(l.level)}"><span class="src">${esc(l.ts.slice(5, 16).replace("T", " "))} ${l.src}</span> ${esc(l.message)}</li>`
  ).join("") : `<li class="src">Nothing yet.</li>`;
}

/* ------------------------------------------------------------ tabs */
function setTab(tab) {
  if (!["booking", "calendar", "alerts", "activity"].includes(tab)) tab = "booking";
  st.tab = tab;
  $$(".tab").forEach((s) => s.classList.toggle("on", s.id === `tab-${tab}`));
  $$("#tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
  if (st.s) renderHealth();
  window.scrollTo({ top: 0 });
}
window.addEventListener("hashchange", () => setTab(location.hash.slice(1)));

/* ------------------------------------------------------------ sheet */
function openSheet(html) {
  const d = $("#sheet");
  $("#sheetBody").innerHTML = html;
  if (!d.open) d.showModal();
}
function closeSheet() { const d = $("#sheet"); if (d.open) d.close(); }
$("#sheet").addEventListener("click", (e) => { if (e.target.id === "sheet" && !$("#sheet").dataset.busy) closeSheet(); });
$("#sheet").addEventListener("cancel", (e) => { if ($("#sheet").dataset.busy) e.preventDefault(); });

function slotSheet(key) {
  const v = st.view, cur = v.current, s = v.slots.find((x) => x.start === key);
  if (cur && cur.start === key) return bookingSheet();
  if (!s) { toast(`${slotLabel(key)} isn't open any more`, { bad: true }); return; }
  let ctx = "", ctxCls = "";
  if (cur) {
    const diff = minutesBetween(key, cur.start);
    ctx = diff > 0 ? `${humanSpan(diff)} earlier than your booking` : `${humanSpan(-diff)} later than your booking`;
    ctxCls = diff > 0 ? "good" : "warn";
  }
  if (!s.fits) { ctx = (ctx ? ctx + " · " : "") + "outside your rules"; ctxCls = "warn"; }
  // Picked an earlier, fitting time → keep alerts for even earlier.
  // Picked a time yourself (later / outside rules) → keep it by default.
  const keepDefault = !s.earlier;
  openSheet(`
    <h2>${esc(dayLabel(key.slice(0, 10)))} · ${esc(hm(key))}–${esc(endTime(key))}</h2>
    ${ctx ? `<p class="ctx ${ctxCls}">${esc(ctx)}</p>` : ""}
    <p class="note">${cur ? `Your booking ${esc(slotLabel(cur.start))} is cancelled first (FitEasy allows one). If this time can't be booked, your old one is booked again.`
      : "This makes a real reservation. FitEasy's no-show penalty applies."}</p>
    <label class="switch"><input type="checkbox" id="sheetKeep" ${keepDefault ? "checked" : ""}><i></i>Keep this time (stop alerts for it)</label>
    <div class="btns">
      <button class="btn ghost" type="button" data-close>Close</button>
      <button class="btn primary" type="button" id="sheetGo">${cur ? "Swap" : "Book"} to ${esc(hm(key))}</button>
    </div>`);
  $("#sheetGo").onclick = () => runAction(`${cur ? "Swapping" : "Booking"}…`, () =>
    api("/api/book", { method: "POST", body: { start: key, keep: $("#sheetKeep").checked } }));
}

function bookingSheet() {
  const cur = st.view.current;
  openSheet(`
    <h2>${esc(dayLabel(cur.start.slice(0, 10)))} · ${esc(hm(cur.start))}–${esc(endTime(cur.start))}</h2>
    <p class="ctx good">This is your booking</p>
    <label class="switch"><input type="checkbox" id="sheetLock" ${st.view.locked ? "checked" : ""}><i></i>Keep this time</label>
    <div class="btns">
      <button class="btn ghost" type="button" data-close>Close</button>
      <button class="btn danger-solid" type="button" id="sheetCancel">Cancel booking</button>
    </div>`);
  $("#sheetLock").onchange = (e) => guard(() => setKeep(e.target.checked));
  $("#sheetCancel").onclick = () => cancelFlow();
}

function cancelFlow() {
  const cur = st.view.current;
  openSheet(`
    <h2>Cancel ${esc(slotLabel(cur.start))}?</h2>
    <p class="note">The reservation is cancelled on FitEasy. You can't undo this, and the time may be taken by someone else.</p>
    <div class="btns">
      <button class="btn ghost" type="button" data-close>Keep booking</button>
      <button class="btn danger-solid" type="button" id="sheetGo">Cancel it</button>
    </div>`);
  $("#sheetGo").onclick = () => runAction("Cancelling…", () => api("/api/cancel", { method: "POST", body: { start: cur.start } }));
}

async function runAction(busyText, fn) {
  const d = $("#sheet");
  d.dataset.busy = "1";
  $("#sheetBody").innerHTML = `<div class="result"><span class="spinner"></span>${esc(busyText)} Takes about 10 seconds, keep this open.</div>`;
  try {
    const r = await fn();
    if (r.view) applyView(r.view);
    delete d.dataset.busy;
    $("#sheetBody").innerHTML = `<div class="result ${r.ok ? "" : "bad"}">${r.ok ? "✓" : "✕"} ${esc(r.message)}</div>
      <div class="btns"><button class="btn ${r.ok ? "primary" : ""}" type="button" data-close>Done</button></div>`;
    if (r.ok) setTimeout(closeSheet, 2200);
    refresh().catch(() => {});
  } catch (e) {
    delete d.dataset.busy;
    $("#sheetBody").innerHTML = `<div class="result bad">✕ ${esc(e.message)}</div>
      <p class="note">Check the Booking tab to see where things stand.</p>
      <div class="btns"><button class="btn" type="button" data-close>Close</button></div>`;
    scan();
  }
}

async function handleDeepLink() {
  // From an email: show the time at once (the booking itself re-checks FitEasy first), then check in the background
  // and say so if it is gone. Waiting for the check first cost ~10 s while someone else could take the time.
  const key = st.go.slice(0, 16);
  st.go = null;
  history.replaceState(null, "", location.pathname + location.hash);
  setTab("booking");
  st.sheetKey = key;
  if (st.view.slots.some((s) => s.start === key)) slotSheet(key);
  else openSheet(`<h2>${esc(dayLabel(key.slice(0, 10)))} · ${esc(hm(key))}–${esc(endTime(key))}</h2>
    <div class="result"><span class="spinner"></span>Checking it's still open…</div>`);
  if (viewAgeMs() > 60000) {
    await scan();
    if (st.sheetKey !== key || !$("#sheet").open || $("#sheet").dataset.busy) return;
    if (st.view.slots.some((s) => s.start === key)) { if (!$("#sheetGo")) slotSheet(key); }
    else openSheet(`<h2>${esc(slotLabel(key))} is gone</h2>
      <p class="note">Someone else booked it. You'll get another email when a time that fits opens.</p>
      <div class="btns"><button class="btn primary" type="button" data-close>OK</button></div>`);
  }
}

/* ------------------------------------------------------------ actions */
async function setKeep(on) {
  const cur = st.view.current;
  await patchPrefs({ locked_start: on && cur ? cur.start : null },
    on ? `Keeping ${slotLabel(cur.start)}` : "Alerts back on for this booking");
}

async function setMode(mode) {
  if (mode === "off") return patchPrefs({ enabled: false }, "Paused");
  if (mode === "auto" && st.s.preferences.mode !== "auto") {
    openSheet(`<h2>Swap automatically?</h2>
      <p class="note">The bot will cancel your booking and grab an earlier time by itself, without asking. Turn on “Keep this time” to protect a booking.</p>
      <div class="btns"><button class="btn ghost" type="button" data-close>Not now</button><button class="btn primary" type="button" id="sheetGo">Turn on</button></div>`);
    $("#sheetGo").onclick = () => { closeSheet(); guard(() => patchPrefs({ enabled: true, mode: "auto" }, "Auto-swap on")); };
    return;
  }
  await patchPrefs({ enabled: true, mode }, mode === "auto" ? "Auto-swap on" : "Email alerts on");
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-daymode],[data-pick],[data-watch]");
  if (!b) return;
  if (b.dataset.daymode && b.dataset.daymode !== st.dayMode) {
    if (b.dataset.daymode === "weekly") { st.stashDates = st.draft.watch_dates; st.draft.watch_dates = []; }
    else st.draft.watch_dates = st.stashDates.length ? st.stashDates : [];
    st.dayMode = b.dataset.daymode;
    renderAlerts();
  } else if (b.dataset.pick) {
    const d = b.dataset.pick, w = st.draft.watch_dates;
    st.draft.watch_dates = w.includes(d) ? w.filter((x) => x !== d) : [...w, d].sort();
    renderAlerts();
  } else if (b.dataset.watch) guard(() => toggleWatch(b.dataset.watch), b);
});

async function toggleWatch(day) {
  const p = st.s.preferences, w = p.watch_dates || [], on = w.includes(day);
  const next = on ? w.filter((x) => x !== day) : upcoming([...w, day]).sort();
  const wasWeekly = !w.length, clean = !isDirty();
  if (clean) { st.draft.watch_dates = next; st.dayMode = next.length ? "dates" : "weekly"; }   // the form follows, unless being edited
  await patchPrefs({ watch_dates: next }, on ? `Stopped watching ${dayLabel(day)}`
    : wasWeekly ? `Watching ${dayLabel(day)} (instead of your weekly rule)` : `Watching ${dayLabel(day)}`);
}

document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-slot],[data-goto],[data-close],[data-mode],[data-day],[data-hours],[data-tomorrow],[data-off]");
  if (!el) return;
  if (el.dataset.slot) slotSheet(el.dataset.slot);
  else if (el.dataset.goto) location.hash = el.dataset.goto;
  else if ("close" in el.dataset) closeSheet();
  else if (el.dataset.mode) guard(() => setMode(el.dataset.mode), el);
  else if (el.dataset.day) {
    const i = +el.dataset.day, days = st.draft.allowed_weekdays;
    st.draft.allowed_weekdays = days.includes(i) ? days.filter((x) => x !== i) : [...days, i].sort();
    renderAlerts();
  } else if (el.dataset.hours || el.dataset.tomorrow || el.dataset.off) {
    guard(async () => {
      let body = {};
      if (el.dataset.hours) body = { hours: +el.dataset.hours };
      else if (el.dataset.tomorrow) {
        const today = todayJST(), now = nowJSTKey();
        body = { until: `${now.slice(11, 13) >= "08" ? addDays(today, 1) : today}T08:00` };
      }
      const r = await api("/api/snooze", { method: "POST", body });
      st.s.preferences = r.preferences;
      toast(r.preferences.snooze_until ? `Snoozed until ${slotLabel(r.preferences.snooze_until)}` : "Snooze off");
      await refresh();
    }, el);
  }
});

document.addEventListener("change", (e) => {
  if (e.target.id === "keepSwitch") guard(() => setKeep(e.target.checked));
  else if (e.target.id === "wfSwitch") {
    const on = e.target.checked;
    guard(async () => {
      const r = await api("/api/workflow", { method: "POST", body: { enabled: on } });
      st.s.workflow = r.workflow;
      toast(on ? "Scheduled runs on" : "Scheduled runs off. The bot won't check until you turn this back on");
      await refresh();
    });
  } else if (e.target.id === "onlyFit") renderCalendar();
});

document.addEventListener("click", (e) => {
  if (e.target.id === "runNow") guard(async () => {
    await api("/api/workflow", { method: "POST", body: { action: "run" } });
    toast("Run requested. GitHub starts it within a minute or two");
    setTimeout(() => refresh().catch(() => {}), 15000);
  }, e.target);
  else if (e.target.id === "cancelBtn") { cancelFlow(); }
});

$("#rules").addEventListener("input", (e) => {
  const k = e.target.name;
  if (!k) return;
  if (e.target.type === "checkbox") st.draft[k] = e.target.checked;
  else if (e.target.type === "number") st.draft[k] = e.target.value === "" ? 0 : +e.target.value;
  else if (k === "date_from" || k === "date_to") st.draft[k] = e.target.value || null;
  else st.draft[k] = e.target.value;
  renderMatches();
  $("#savebar").hidden = !isDirty();
});
$("#discardBtn").addEventListener("click", () => { resetDraft(); renderAlerts(); });
$("#saveBtn").addEventListener("click", (e) => guard(async () => {
  const d = st.draft;
  if (d.earliest_time && d.latest_time && d.earliest_time >= d.latest_time) throw new Error("The start window is empty: the first time must be before the second");
  if (st.dayMode === "dates" && !upcoming(d.watch_dates).length) throw new Error("Pick at least one day to watch");
  if (st.dayMode === "weekly" && !d.allowed_weekdays.length) throw new Error("Pick at least one day");
  if (d.date_from && d.date_to && d.date_from > d.date_to) throw new Error("The date range is backwards");
  if (!matchDays(d).length) throw new Error("No day matches these days and dates");
  const body = { ...d, weeks_to_scan: Math.min(8, Math.max(1, d.weeks_to_scan || 3)) };
  if (st.dayMode === "dates") Object.assign(body, { watch_dates: upcoming(d.watch_dates), date_from: null, date_to: null });
  else body.watch_dates = [];
  await patchPrefs(body, "Saved. The bot uses it within ~10 s");
  resetDraft();
  renderAlerts();
}, e.currentTarget));

$("#weekPrev").addEventListener("click", () => { st.week--; renderCalendar(); });
$("#weekNext").addEventListener("click", () => { st.week++; renderCalendar(); });
$("#freshBtn").addEventListener("click", () => scan({ quiet: false }));
$("#logout").addEventListener("click", async (e) => {
  e.preventDefault();
  await api("/api/logout", { method: "POST" });
  location.reload();
});
$("#alertsSummary").addEventListener("click", () => { location.hash = "alerts"; });

/* ------------------------------------------------------------ boot */
setTab(location.hash.slice(1));
refresh().catch((e) => toast(e.message, { bad: true, ms: 6000 }));
setInterval(() => {
  if (document.hidden || $("#sheet").open || !$("#login").hidden) return;
  refresh().catch(() => {});
}, 30000);
setInterval(renderFresh, 15000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && st.s && $("#login").hidden) refresh().catch(() => {});
});
