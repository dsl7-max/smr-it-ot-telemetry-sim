// Citadel operator HMI console: polls /api/state, draws gauges, sends operator actions.
// No libraries, no inline script (strict CSP), nothing fetched from outside this server (air-gapped PC #3).
"use strict";

const POLL_MS = 500;
const FETCH_TIMEOUT_MS = 2000;
const SPARK_POINTS = 120; // 60 s at 2 Hz
const SETPOINT_EDIT_HOLD_MS = 15000;
const LOG_MAX = 12;

const GAUGES = [
  { tag: "REACTOR_POWER_PCT", title: "Reactor power", nominal: 100, digits: 1 },
  { tag: "CORE_TEMP_C", title: "Core outlet temp", nominal: 750, digits: 0 },
  { tag: "HE_LOOP_PRESS_BAR", title: "He loop pressure", nominal: 70, digits: 1 },
  { tag: "HE_FLOW_KGS", title: "He mass flow", nominal: 90, digits: 1 },
];

const SVG_NS = "http://www.w3.org/2000/svg";
const CX = 120, CY = 118, R = 92, START_DEG = 135, SWEEP_DEG = 270;

const $ = (id) => document.getElementById(id);
const gaugeEls = {};
const spark = { vault: [], room: [] };
let setpointEditedAt = 0;
let lastState = null;

// --- gauges -------------------------------------------------------------------------------------

function polar(fraction, radius) {
  const rad = ((START_DEG + SWEEP_DEG * fraction) * Math.PI) / 180;
  return [CX + radius * Math.cos(rad), CY + radius * Math.sin(rad)];
}

function arcPath(radius) {
  const [x0, y0] = polar(0, radius);
  const [x1, y1] = polar(1, radius);
  return `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${radius} ${radius} 0 1 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
}

function svgEl(name, attrs, text) {
  const el = document.createElementNS(SVG_NS, name);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  if (text !== undefined) el.textContent = text;
  return el;
}

function buildGauges() {
  const host = $("gauges");
  for (const g of GAUGES) {
    const card = document.createElement("div");
    card.className = "gauge";
    const h = document.createElement("h3");
    h.textContent = g.title;
    const tag = document.createElement("span");
    tag.className = "tagname";
    tag.textContent = g.tag;
    const svg = svgEl("svg", { viewBox: "0 0 240 200", role: "img", "aria-label": g.title });
    svg.append(svgEl("path", { d: arcPath(R), class: "track" }));
    const fill = svgEl("path", { d: arcPath(R), class: "fill", pathLength: 100, "stroke-dasharray": "0 100" });
    svg.append(fill);
    const nominal = svgEl("line", { class: "nominal" });
    svg.append(nominal);
    const value = svgEl("text", { x: CX, y: CY + 6, class: "value" }, "-");
    const unit = svgEl("text", { x: CX, y: CY + 30, class: "unit" }, "");
    const lo = svgEl("text", { x: 30, y: 196, class: "range" }, "");
    const hi = svgEl("text", { x: 210, y: 196, class: "range hi" }, "");
    svg.append(value, unit, lo, hi);
    card.append(h, tag, svg);
    host.append(card);
    gaugeEls[g.tag] = { fill, nominal, value, unit, lo, hi, spec: g, scaled: false };
  }
}

function fraction(v, low, high) {
  return Math.min(1, Math.max(0, (v - low) / (high - low)));
}

function updateGauge(tag, view) {
  const el = gaugeEls[tag];
  if (!el || !view) return;
  if (!el.scaled) {
    el.unit.textContent = view.unit;
    el.lo.textContent = String(view.low);
    el.hi.textContent = String(view.high);
    const f = fraction(el.spec.nominal, view.low, view.high);
    const [x0, y0] = polar(f, R - 13);
    const [x1, y1] = polar(f, R + 13);
    Object.entries({ x1: x0, y1: y0, x2: x1, y2: y1 }).forEach(([k, v]) => el.nominal.setAttribute(k, v.toFixed(2)));
    el.scaled = true;
  }
  if (view.value === null) {
    el.value.textContent = "-";
    el.fill.setAttribute("stroke-dasharray", "0 100");
    return;
  }
  el.value.textContent = view.value.toFixed(el.spec.digits);
  const pct = fraction(view.value, view.low, view.high) * 100;
  el.fill.setAttribute("stroke-dasharray", `${pct.toFixed(2)} 100`);
}

// --- shielding panels ---------------------------------------------------------------------------

function logWidth(v) {
  const clamped = Math.min(100, Math.max(0.1, v));
  return ((Math.log10(clamped) + 1) / 3) * 100;
}

function drawSpark(canvas, points, alarm) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * dpr)) canvas.width = Math.round(w * dpr);
  if (canvas.height !== Math.round(h * dpr)) canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = "#252c35";
  ctx.lineWidth = 1;
  ctx.strokeRect(0.5, 0.5, w - 1, h - 1);
  if (points.length < 2) return;
  let lo = Math.min(...points), hi = Math.max(...points);
  const pad = Math.max((hi - lo) * 0.15, hi * 0.05, 0.05);
  lo = Math.max(0, lo - pad);
  hi += pad;
  ctx.strokeStyle = alarm ? "#e5383b" : "#4f8fca";
  ctx.lineWidth = 2;
  ctx.beginPath();
  points.forEach((v, i) => {
    const x = (i / (SPARK_POINTS - 1)) * (w - 4) + 2;
    const y = h - 4 - ((v - lo) / (hi - lo)) * (h - 8);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();
  ctx.fillStyle = "#6b7684";
  ctx.font = "11px Consolas, monospace";
  ctx.fillText(`${hi.toFixed(2)}`, 6, 13);
  ctx.fillText(`${lo.toFixed(2)}`, 6, h - 6);
  ctx.fillText("60 s", w - 34, h - 6);
}

function updateLayer(key, view, alarm, live) {
  const valueEl = $(`${key}-value`), bar = $(`${key}-bar`);
  const layer = $(key === "vault" ? "layer-vault" : "layer-room");
  const lamp = $(`${key}-lamp`);
  layer.classList.toggle("alarm", alarm);
  lamp.className = `lamp lamp-sm ${alarm ? "lamp-alarm" : "lamp-ok"}`;
  if (!view || view.value === null) {
    valueEl.textContent = "-";
    bar.style.width = "0%";
    return;
  }
  valueEl.textContent = view.value.toFixed(2);
  bar.style.width = `${logWidth(view.value).toFixed(1)}%`;
  const series = spark[key];
  if (live) series.push(view.value); // frozen values are not trend data
  if (series.length > SPARK_POINTS) series.shift();
  drawSpark($(`${key}-spark`), series, alarm);
}

// --- banner, link status ------------------------------------------------------------------------

function setBanner(kind, text) {
  const banner = $("banner");
  banner.className = `banner banner-${kind}`;
  $("banner-text").textContent = text;
}

function updateStatus(s) {
  const lamp = $("comms-lamp");
  lamp.className = `lamp ${s.comms_ok ? "lamp-ok" : s.connected ? "lamp-warn" : "lamp-alarm"}`;
  $("comms-text").textContent = s.comms_ok ? "COMMS OK" : s.connected ? "HEARTBEAT STALLED" : "DISCONNECTED";
  $("endpoint").textContent = s.endpoint;
  $("heartbeat").textContent = s.heartbeat === null ? "-" : String(s.heartbeat);
  $("hb-age").textContent = s.heartbeat_age_s === null ? "-" : `${s.heartbeat_age_s.toFixed(1)} s`;
  document.body.classList.toggle("stale", !s.comms_ok);

  const high = s.alarms.filter((a) => a.severity === "HIGH");
  if (high.length) setBanner("alarm", s.alarms.map((a) => a.text).join("  ·  "));
  else if (s.alarms.length) setBanner("warn", s.alarms.map((a) => a.text).join("  ·  "));
  else setBanner("ok", "NO ACTIVE ALARMS");
}

function updateSetpoint(s) {
  $("sp-actual").textContent = s.setpoint_pct === null ? "-" : `${s.setpoint_pct.toFixed(1)} %`;
  const editing = Date.now() - setpointEditedAt < SETPOINT_EDIT_HOLD_MS;
  if (!editing && s.setpoint_pct !== null && document.activeElement !== $("sp-input")) {
    $("sp-slider").value = String(s.setpoint_pct);
    $("sp-input").value = String(s.setpoint_pct);
  }
  for (const id of ["sp-apply", "btn-trigger", "btn-clear"]) $(id).disabled = !s.connected;
}

function render(s) {
  lastState = s;
  updateStatus(s);
  for (const g of GAUGES) updateGauge(g.tag, s.gauges[g.tag]);
  updateLayer("vault", s.shielding.VAULT_RAD_USVH, s.fault_active, s.comms_ok);
  updateLayer("room", s.shielding.CONTROL_ROOM_RAD_USVH, false, s.comms_ok);
  $("factor").textContent = s.shielding_factor === null ? "-" : `× ${s.shielding_factor.toFixed(1)}`;
  updateSetpoint(s);
}

// --- server I/O ---------------------------------------------------------------------------------

async function fetchJson(path, options = {}) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), FETCH_TIMEOUT_MS);
  try {
    const resp = await fetch(path, { cache: "no-store", ...options, signal: ctl.signal });
    return { http: resp.status, body: await resp.json() };
  } finally {
    clearTimeout(timer);
  }
}

async function poll() {
  try {
    const { body } = await fetchJson("/api/state");
    render(body);
  } catch (err) {
    setBanner("warn", "HMI SERVER UNREACHABLE - display frozen");
    document.body.classList.add("stale");
    $("comms-lamp").className = "lamp lamp-alarm";
    $("comms-text").textContent = "NO SERVER";
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

function logAction(text, ok) {
  const li = document.createElement("li");
  li.textContent = `${new Date().toLocaleTimeString([], { hour12: false })}  ${text}`;
  if (!ok) li.className = "bad";
  const log = $("log");
  log.prepend(li);
  while (log.children.length > LOG_MAX) log.lastChild.remove();
}

async function command(path, label, payload) {
  const result = $("result");
  result.className = "result";
  result.textContent = `${label} ...`;
  let text, ok;
  try {
    const { http, body } = await fetchJson(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload ?? {}),
    });
    ok = Boolean(body.ok);
    text = `${label} -> PLC ${body.status}${body.detail ? ` (${body.detail})` : ""}${ok ? "" : ` [HTTP ${http}]`}`;
  } catch (err) {
    ok = false;
    text = `${label} -> no answer from HMI server`;
  }
  result.className = `result ${ok ? "ok" : "bad"}`;
  result.textContent = text;
  logAction(text, ok);
  return ok;
}

// --- controls -----------------------------------------------------------------------------------

function wireControls() {
  const slider = $("sp-slider"), input = $("sp-input");
  slider.addEventListener("input", () => {
    input.value = slider.value;
    setpointEditedAt = Date.now();
  });
  input.addEventListener("input", () => {
    if (input.value !== "") slider.value = input.value;
    setpointEditedAt = Date.now();
  });
  const apply = async () => {
    const pct = Number(input.value);
    if (input.value.trim() === "" || !Number.isFinite(pct)) {
      $("result").className = "result bad";
      $("result").textContent = "Enter a number for the setpoint.";
      return;
    }
    if (await command("/api/setpoint", `POWER_SETPOINT_PCT := ${pct}`, { pct })) setpointEditedAt = 0;
  };
  $("sp-apply").addEventListener("click", apply);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") apply(); });

  const dialog = $("confirm");
  $("btn-trigger").addEventListener("click", () => dialog.showModal());
  dialog.addEventListener("close", () => {
    if (dialog.returnValue === "confirm") command("/api/fault/trigger", "TriggerFault()");
  });
  $("btn-clear").addEventListener("click", () => command("/api/fault/clear", "ClearFault()"));
}

function tickClock() {
  const now = new Date();
  $("clock").textContent = now.toLocaleTimeString([], { hour12: false });
  $("date").textContent = now.toLocaleDateString([], { weekday: "short", year: "numeric", month: "short", day: "numeric" });
}

document.addEventListener("DOMContentLoaded", () => {
  buildGauges();
  wireControls();
  tickClock();
  setInterval(tickClock, 1000);
  window.addEventListener("resize", () => {
    drawSpark($("vault-spark"), spark.vault, Boolean(lastState && lastState.fault_active));
    drawSpark($("room-spark"), spark.room, false);
  });
  poll();
});
