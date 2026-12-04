"use strict";

const $ = (id) => document.getElementById(id);
const WD = ["月 Mon", "火 Tue", "水 Wed", "木 Thu", "金 Fri", "土 Sat", "日 Sun"];
let S = null;          // last /api/status
let live = null;       // last /api/scan (fresher than the bot's view)
let fetchedAt = 0;     // ms when S arrived
let rulesDirty = false;
let weekdays = new Set();
let pendingGo = new URLSearchParams(location.search).get("go");

/* ------------------------------------------------------------ utils */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 401 && path !== "/api/login") { showLogin(); throw new Error("Not logged in"); }
  let data = {};
  try { data = await res.json(); } catch { /* empty */ }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function toast(msg, ms = 3500) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("show"), ms);
}

const parse = (s) => (s ? new Date(String(s).slice(0, 19)) : null);  // naive JST strings
function serverNow() {
  const base = parse(S && S.now);
  return base ? new Date(base.getTime() + (Date.now() - fetchedAt)) : new Date();
}
function ago(s) {
  const d = parse(s);
  if (!d) return "never";
  const m = Math.round((serverNow() - d) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  if (m < 48 * 60) return `${Math.round(m / 60)} h ago`;
  return `${Math.round(m / 1440)} days ago`;
}
function gain(fromStart, toStart) {
  const m = Math.round((parse(fromStart) - parse(toStart)) / 60000);
  if (m <= 0) return "";
  const d = Math.floor(m / 1440), h = Math.floor((m % 1440) / 60), mm = m % 60;
  return [d && `${d}d`, h && `${h}h`, !d && mm && `${mm}m`].filter(Boolean).join(" ") + " earlier";
}
function pretty(s) {
  const d = parse(s);
  if (!d) return "—";
  return `${d.getMonth() + 1}/${d.getDate()}(${"日月火水木金土"[d.getDay()]}) ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

async function busy(btn, fn) {
  if (btn) btn.disabled = true;
  try { return await fn(); }
  catch (e) { toast(e.message || String(e), 5000); }
  finally { if (btn) btn.disabled = false; }
}

function confirmDialog({ title, body, ok = "Confirm", keep = false, danger = false }) {
  return new Promise((resolve) => {
    const d = $("confirm");
    $("cTitle").textContent = title;
    $("cBody").textContent = body;
    $("cOk").textContent = ok;
    $("cOk").className = "btn " + (danger ? "danger-ghost" : "primary");
    $("cKeepRow").classList.toggle("hidden", !keep);
    $("cKeep").checked = false;
    d.onclose = () => resolve(d.returnValue === "ok" ? { keep: $("cKeep").checked } : null);
    d.returnValue = "";
    d.showModal();
  });
}

/* ------------------------------------------------------------ auth */
function showLogin() {
  $("app").classList.add("hidden");
  $("login").classList.remove("hidden");
  $("pw").focus();
}
$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("loginErr").textContent = "";
  try {
    await api("/api/login", { method: "POST", body: { password: $("pw").value } });
    $("login").classList.add("hidden");
    $("pw").value = "";
    await load();
  } catch (err) { $("loginErr").textContent = err.message; }
});
$("logout").addEventListener("click", async (e) => {
  e.preventDefault();
  await api("/api/logout", { method: "POST" });
  showLogin();
});

/* ------------------------------------------------------------ data */
async function load() {
  S = await api("/api/status");
  fetchedAt = Date.now();
  // A live scan is only preferred while it's newer than the bot's last check.
  if (live && S.bot.last_check && parse(S.bot.last_check) > parse(live.checked_at)) live = null;
  $("app").classList.remove("hidden");
  render();
  if (pendingGo) { const go = pendingGo; pendingGo = null; history.replaceState(null, "", "/"); await goTo(go); }
}

function view() {
  const v = live
    ? { current: live.current, slots: live.slots, src: `live scan ${ago(live.checked_at)}` }
    : { current: S.current, slots: S.slots, src: `bot check ${ago(S.bot.last_check)}` };
  const lock = S.preferences.locked_start;
  v.locked = !!(lock && v.current && v.current.start === lock.slice(0, 16));
  return v;
}

/* ------------------------------------------------------------ render */
function render() {
  const p = S.preferences, v = view();
  const wfOn = S.workflow.state === "active";
  const botAgeMin = S.bot.updated_at ? (serverNow() - parse(S.bot.updated_at)) / 60000 : Infinity;
  const emailOk = S.notify && S.notify.email_configured;
  const mode = !p.enabled ? "off" : p.mode;

  // chips
  const chips = [];
  chips.push(mode === "off" ? ["Paused", "warn"] : mode === "auto" ? [p.dry_run ? "Auto-swap (dry run)" : "Auto-swap", "warn"] : ["Email alerts", "ok"]);
  chips.push(!wfOn ? ["Bot disabled", "bad"] : botAgeMin < 12 ? ["Bot live", "ok"] : [`Bot idle ${ago(S.bot.updated_at)}`, "warn"]);
  if (S.snoozed_until) chips.push([`Snoozed → ${pretty(S.snoozed_until)}`, "warn"]);
  if (v.locked) chips.push(["Booking kept", "ok"]);
  $("chips").innerHTML = chips.map(([t, c]) => `<span class="chip ${c}">${esc(t)}</span>`).join("");

  // banners
  const b = [];
  if (!wfOn && mode !== "off") b.push(["bad", `The GitHub bot is <b>disabled</b>, so nothing is being checked. <a href="#" data-act="wf-on">Enable it</a>`]);
  else if (wfOn && botAgeMin > 20) b.push(["warn", `The bot last reported ${esc(ago(S.bot.updated_at))}. GitHub's scheduler can lag; <a href="#" data-act="run">run it now</a>.`]);
  if (mode === "notify" && S.notify && S.notify.email_configured === false) b.push(["warn", "Email isn't set up yet (add the SMTP_USER / SMTP_PASSWORD secrets), so alerts are only logged."]);
  if (S.bot.last_error && botAgeMin < 30) b.push(["bad", `Bot error: ${esc(S.bot.last_error)}`]);
  $("banners").innerHTML = b.map(([c, h]) => `<div class="banner ${c}">${h}</div>`).join("");

  // current booking
  const cur = v.current;
  $("curSource").textContent = v.src;
  $("current").innerHTML = cur
    ? `${esc(cur.label)}<span class="sub">${cur.room ? `Room ${esc(cur.room)} · ` : ""}${v.locked ? "kept: no alerts or swaps for this booking" : "alerts on for anything earlier"}</span>`
    : `No booking<span class="sub">You'll be told about the earliest slot that fits your rules</span>`;
  $("lockBtn").classList.toggle("hidden", !cur);
  $("cancelBtn").classList.toggle("hidden", !cur);
  $("lockBtn").textContent = v.locked ? "✓ Keeping this one" : "Keep this one";
  $("lockBtn").classList.toggle("on", !!v.locked);

  // better slots
  const better = v.slots.filter((s) => s.better);
  $("scanInfo").textContent = `${better.length} better slot${better.length === 1 ? "" : "s"} · from ${v.src}`;
  $("better").innerHTML = better.length
    ? better.slice(0, 12).map((s) => `<li><span><span class="t">${esc(s.label)}</span>${cur ? `<span class="gain">${esc(gain(cur.start, s.start))}</span>` : ""}</span>
        <button class="btn small primary" data-book="${esc(s.start)}">${cur ? "Swap" : "Book"}</button></li>`).join("")
    : `<li class="empty">Nothing better right now.</li>`;

  renderAllSlots();

  // mode
  document.querySelectorAll("#modeSeg button").forEach((x) => x.classList.toggle("on", x.dataset.mode === mode));
  $("modeHelp").textContent = {
    notify: "You get one email per newly opened better slot, with a button to swap. Your booking is never changed for you.",
    auto: "The bot cancels your booking and grabs the better slot by itself, then emails you." + (p.dry_run ? " (Dry run: it only logs.)" : ""),
    off: "The bot checks nothing and sends no emails.",
  }[mode];
  $("snoozeInfo").textContent = S.snoozed_until ? `Alerts snoozed until ${pretty(S.snoozed_until)}` : "Alerts are on";

  renderRules(p);

  // bot
  $("botSeen").textContent = `last report ${ago(S.bot.updated_at)}`;
  $("botAction").textContent = S.bot.last_action || "—";
  $("wfToggle").textContent = wfOn ? "Disable GitHub bot" : "Enable GitHub bot";
  $("runs").innerHTML = (S.workflow.runs || []).map((r) =>
    `<li><a href="${esc(r.html_url)}" target="_blank">${esc(r.event)}</a> · ${esc(ago((r.created_at || "").replace("Z", "")))}${""} · ${esc(r.conclusion || r.status)}</li>`).join("");

  // emails
  const hist = ((S.notify && S.notify.history) || []).slice().reverse();
  $("emails").innerHTML = hist.length
    ? hist.slice(0, 15).map((h) => `<li>${esc(pretty(h.at))} · ${h.ok ? "" : '<span class="fail">failed · </span>'}${esc(h.subject)}</li>`).join("")
    : `<li class="empty">No emails yet.</li>`;

  // logs
  const all = [...(S.bot.logs || []).map((l) => ({ ...l, src: "bot" })), ...(S.panel_logs || []).map((l) => ({ ...l, src: "panel" }))]
    .sort((a, b) => (a.ts < b.ts ? 1 : -1)).slice(0, 120);
  $("logs").innerHTML = all.map((l) => `<li class="${esc(l.level)}">${esc(l.ts.slice(5, 16).replace("T", " "))} [${l.src}] ${esc(l.message)}</li>`).join("");
}

function renderAllSlots() {
  const v = view(), only = $("onlyOk").checked;
  const byDay = new Map();
  v.slots.filter((s) => !only || s.ok).forEach((s) => {
    const day = s.start.slice(0, 10);
    if (!byDay.has(day)) byDay.set(day, []);
    byDay.get(day).push(s);
  });
  $("allSlots").innerHTML = byDay.size
    ? [...byDay.entries()].map(([day, list]) => `<div class="day"><div class="dlabel">${esc(pretty(day + "T00:00").split(" ")[0])}</div><div class="times">${
        list.map((s) => `<button class="tchip ${s.better ? "better" : ""} ${s.ok ? "" : "no"}" data-book="${esc(s.start)}">${esc(s.start.slice(11, 16))}</button>`).join("")}</div></div>`).join("")
    : `<p class="empty">No open slots${only ? " matching your rules" : ""}.</p>`;
}

function renderRules(p) {
  if (rulesDirty) return;
  const f = $("rules");
  for (const k of ["earliest_time", "latest_time", "min_improvement_minutes", "min_lead_minutes", "weeks_to_scan", "notify_cooldown_minutes"]) f[k].value = p[k] ?? "";
  f.date_from.value = p.date_from || "";
  f.date_to.value = p.date_to || "";
  f.dry_run.checked = !!p.dry_run;
  $("dryRunRow").classList.toggle("hidden", p.mode !== "auto");
  weekdays = new Set(p.allowed_weekdays);
  $("weekdays").innerHTML = WD.map((w, i) => `<span class="wd ${weekdays.has(i) ? "on" : ""}" data-wd="${i}">${w.split(" ")[0]}</span>`).join("");
}

/* ------------------------------------------------------------ actions */
async function bookSlot(start) {
  const v = view();
  const cur = v.current;
  const label = pretty(start);
  const res = await confirmDialog(cur
    ? { title: `Swap to ${label}?`, body: `Your booking ${cur.label} is cancelled first (FitEasy allows only one). If ${label} can't be booked, your old slot is booked again.`, ok: "Swap", keep: true }
    : { title: `Book ${label}?`, body: "This makes a real reservation (FitEasy's no-show penalty applies).", ok: "Book", keep: true });
  if (!res) return;
  toast("Working… (this takes ~10 s)", 15000);
  const r = await api("/api/book", { method: "POST", body: { start, keep: res.keep } });
  toast(r.message, 6000);
  live = null;
  await scan(null, true);
  await load();
}

async function goTo(start) {
  let s = view().slots.find((x) => x.start === start);
  if (!s) { await scan(null, true); s = view().slots.find((x) => x.start === start); }
  if (!s) { toast(`${pretty(start)} is no longer available`, 6000); return; }
  await bookSlot(start);
}

async function scan(btn, quiet) {
  await busy(btn, async () => {
    if (!quiet) toast("Scanning FitEasy…");
    live = await api("/api/scan", { method: "POST" });
    render();
    if (!quiet) toast("Up to date");
  });
}

async function patchPrefs(body, msg) {
  const r = await api("/api/prefs", { method: "PATCH", body });
  S.preferences = r.preferences;
  toast(msg || "Saved. The bot picks it up within ~10 s");
  await load();
}

document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-book],[data-act],[data-wd]");
  if (!t) return;
  if (t.dataset.book) { e.preventDefault(); busy(t, () => bookSlot(t.dataset.book)); }
  else if (t.dataset.wd) {
    const i = +t.dataset.wd;
    weekdays.has(i) ? weekdays.delete(i) : weekdays.add(i);
    t.classList.toggle("on");
    rulesDirty = true;
  } else if (t.dataset.act === "wf-on") { e.preventDefault(); busy(null, () => setWorkflow(true)); }
  else if (t.dataset.act === "run") { e.preventDefault(); busy(null, runNow); }
});

$("refresh").addEventListener("click", (e) => busy(e.currentTarget, load));
$("scanBtn").addEventListener("click", (e) => scan(e.currentTarget));
$("onlyOk").addEventListener("change", renderAllSlots);

$("lockBtn").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  const v = view();
  if (v.locked) await patchPrefs({ locked_start: null }, "Alerts back on for this booking");
  else if (v.current) await patchPrefs({ locked_start: v.current.start }, `Keeping ${v.current.label}. No alerts until it changes`);
}));

$("cancelBtn").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  const cur = view().current;
  if (!cur) return;
  const ok = await confirmDialog({ title: `Cancel ${cur.label}?`, body: "Your reservation is cancelled on FitEasy. This can't be undone.", ok: "Cancel booking", danger: true });
  if (!ok) return;
  const r = await api("/api/cancel", { method: "POST", body: { start: cur.start } });
  toast(r.message, 6000);
  live = null;
  await scan(null, true);
  await load();
}));

document.querySelectorAll("#modeSeg button").forEach((btn) => btn.addEventListener("click", () => busy(btn, async () => {
  const m = btn.dataset.mode;
  if (m === "off") return patchPrefs({ enabled: false }, "Paused");
  if (m === "auto") {
    const ok = await confirmDialog({ title: "Turn on auto-swap?", body: "The bot will cancel your booking and grab earlier slots by itself, with no confirmation. Use “Keep this one” to protect a booking.", ok: "Turn on" });
    if (!ok) return;
  }
  await patchPrefs({ enabled: true, mode: m }, m === "auto" ? "Auto-swap on" : "Email alerts on");
})));

$("snoozeRow").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  busy(b, async () => {
    let body = {};
    if (b.dataset.hours) body = { hours: +b.dataset.hours };
    else if (b.dataset.tomorrow) {
      const n = serverNow();
      const t = new Date(n.getFullYear(), n.getMonth(), n.getDate() + (n.getHours() >= 8 ? 1 : 0), 8, 0);
      body = { until: `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, "0")}-${String(t.getDate()).padStart(2, "0")}T08:00` };
    }
    const r = await api("/api/snooze", { method: "POST", body });
    toast(r.snooze_until ? `Snoozed until ${pretty(r.snooze_until)}` : "Alerts on");
    await load();
  });
});

$("rules").addEventListener("input", () => { rulesDirty = true; });
$("rules").addEventListener("submit", (e) => {
  e.preventDefault();
  const f = e.currentTarget;
  busy(f.querySelector("button[type=submit]"), async () => {
    const body = {
      earliest_time: f.earliest_time.value || "00:00",
      latest_time: f.latest_time.value || "23:59",
      date_from: f.date_from.value || null,
      date_to: f.date_to.value || null,
      allowed_weekdays: [...weekdays].sort(),
      min_improvement_minutes: +f.min_improvement_minutes.value || 0,
      min_lead_minutes: +f.min_lead_minutes.value || 0,
      weeks_to_scan: Math.min(8, Math.max(1, +f.weeks_to_scan.value || 3)),
      notify_cooldown_minutes: +f.notify_cooldown_minutes.value || 0,
      dry_run: f.dry_run.checked,
    };
    rulesDirty = false;
    await patchPrefs(body, "Rules saved");
  });
});

async function setWorkflow(enabled) {
  const r = await api("/api/workflow", { method: "POST", body: { enabled } });
  S.workflow = r.workflow;
  toast(enabled ? "GitHub bot enabled" : "GitHub bot disabled");
  render();
}
async function runNow() {
  await api("/api/workflow", { method: "POST", body: { action: "run" } });
  toast("Run requested. It starts in about a minute");
}
$("wfToggle").addEventListener("click", (e) => busy(e.currentTarget, () => setWorkflow(S.workflow.state !== "active")));
$("runNow").addEventListener("click", (e) => busy(e.currentTarget, runNow));

/* ------------------------------------------------------------ boot */
setInterval(() => { if (!document.hidden && S && !$("confirm").open) load().catch(() => {}); }, 30000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && S) load().catch(() => {}); });
load().catch(() => {});
