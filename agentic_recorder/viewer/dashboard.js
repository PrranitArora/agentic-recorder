// Dashboard: is the recorder working, and what has it recorded?
"use strict";

const INPUT_SERIES = [
  { key: "keys", name: "Keys", color: "var(--series-1)" },
  { key: "clicks", name: "Clicks", color: "var(--series-2)" },
  { key: "scrolls", name: "Scrolls", color: "var(--series-3)" },
];
const MOVE_SERIES = [{ key: "moves", name: "Pointer samples", color: "var(--series-1)" }];
const STATE_BADGE = {
  recording: ["good", "Recording"], idle: ["good", "Away: waiting for you, checking less often"],
  paused: ["warning", "Paused"], blocked: ["neutral", "Not recording: blocked application in front"],
  locked: ["neutral", "Not recording: screen locked"], stopped: ["critical", "Stopped"],
  "not running": ["critical", "Recorder is not running"],
};
let status = null;
const verifyCache = new Map();

// ---------------------------------------------------------------- charts
function minuteLabel(epochSeconds) {
  return new Date(epochSeconds * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

function roundedTop(x, y, w, h, r) {
  r = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}
function roundedRight(x, y, w, h, r) {
  r = Math.min(r, h / 2, w);
  return `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`;
}

function drawColumns(container, rows, series) {
  const width = Math.max(320, container.clientWidth);
  const margin = { top: 8, right: 8, bottom: 22, left: 40 };
  const plotH = 160, plotW = width - margin.left - margin.right;
  const total = (row) => series.reduce((sum, s) => sum + row[s.key], 0);
  const yMax = niceMax(Math.max(...rows.map(total), 1));
  const y = (v) => margin.top + plotH - (v / yMax) * plotH;
  const band = plotW / rows.length;
  const barW = Math.max(2, Math.min(24, band - 2));
  const root = svg("svg", { viewBox: `0 0 ${width} ${plotH + margin.top + margin.bottom}`, role: "img",
    "aria-label": series.map((s) => s.name).join(", ") + " per minute for the last 60 minutes" });
  root.style.height = (plotH + margin.top + margin.bottom) + "px";

  for (const tick of [0, yMax / 2, yMax]) {
    root.append(svg("line", { x1: margin.left, x2: width - margin.right, y1: y(tick), y2: y(tick),
      stroke: tick === 0 ? "var(--axis)" : "var(--grid)", "stroke-width": 1 }));
    const label = svg("text", { x: margin.left - 6, y: y(tick) + 4, "text-anchor": "end" });
    label.textContent = fmtInt(tick);
    root.append(label);
  }
  rows.forEach((row, i) => {
    const x = margin.left + i * band + (band - barW) / 2;
    let base = 0;
    const present = series.filter((s) => row[s.key] > 0);
    present.forEach((s, index) => {
      const y0 = y(base), y1 = y(base + row[s.key]);
      base += row[s.key];
      // A 2px surface gap separates stacked segments; the top segment has the rounded data-end.
      const gap = index === 0 ? 0 : 2;
      const h = Math.max(1, y0 - y1 - gap);
      const isTop = index === present.length - 1;
      const mark = isTop ? svg("path", { d: roundedTop(x, y1, barW, h, 4) })
        : svg("rect", { x, y: y1, width: barW, height: h });
      mark.setAttribute("fill", s.color);
      root.append(mark);
    });
    if (i % 10 === 0 || i === rows.length - 1) {
      const label = svg("text", { x: margin.left + i * band + band / 2, y: margin.top + plotH + 15,
        "text-anchor": i === rows.length - 1 ? "end" : "middle" });
      label.textContent = minuteLabel(row.minute);
      root.append(label);
    }
    // The whole column is the hover and focus target, not just the painted bar.
    const hit = svg("rect", { class: "hit", x: margin.left + i * band, y: margin.top, width: band, height: plotH,
      tabindex: 0, "aria-label": minuteLabel(row.minute) + ": " + series.map((s) => row[s.key] + " " + s.name).join(", ") });
    const show = (event) => {
      const box = hit.getBoundingClientRect();
      tooltip.show(event.clientX || box.left + box.width / 2, event.clientY || box.top,
        minuteLabel(row.minute), series.map((s) => ({ color: s.color, value: fmtInt(row[s.key]), name: s.name })));
    };
    hit.addEventListener("pointermove", show);
    hit.addEventListener("focus", show);
    hit.addEventListener("pointerleave", tooltip.hide);
    hit.addEventListener("blur", tooltip.hide);
    root.append(hit);
  });
  container.replaceChildren(root);
}

function drawRankedBars(container, rows) {
  if (!rows.length) {
    container.replaceChildren(el("div", { class: "empty", text: "No input recorded in the last 24 hours." }));
    return;
  }
  const width = Math.max(320, container.clientWidth);
  const labelW = Math.min(190, width * 0.38), valueW = 78, rowH = 28, barH = 16;
  const plotW = width - labelW - valueW;
  const max = Math.max(...rows.map((r) => r.seconds));
  const root = svg("svg", { viewBox: `0 0 ${width} ${rows.length * rowH + 4}`, role: "img",
    "aria-label": "Active time by application, largest first" });
  root.style.height = (rows.length * rowH + 4) + "px";
  root.append(svg("line", { x1: labelW, x2: labelW, y1: 0, y2: rows.length * rowH, stroke: "var(--axis)", "stroke-width": 1 }));
  rows.forEach((row, i) => {
    const yTop = i * rowH + (rowH - barH) / 2;
    const w = Math.max(2, (row.seconds / max) * plotW);
    const name = svg("text", { x: labelW - 8, y: i * rowH + rowH / 2 + 4, "text-anchor": "end" });
    name.textContent = row.app.length > 26 ? row.app.slice(0, 25) + "…" : row.app;
    const bar = svg("path", { d: roundedRight(labelW, yTop, w, barH, 4), fill: "var(--series-1)" });
    const value = svg("text", { class: "value-label", x: labelW + w + 6, y: i * rowH + rowH / 2 + 4 });
    value.textContent = fmtDuration(row.seconds);
    const hit = svg("rect", { class: "hit", x: 0, y: i * rowH, width, height: rowH, tabindex: 0,
      "aria-label": row.app + ": " + fmtDuration(row.seconds) });
    const show = (event) => {
      const box = hit.getBoundingClientRect();
      tooltip.show(event.clientX || box.left + labelW, event.clientY || box.top, row.app,
        [{ color: "var(--series-1)", value: fmtDuration(row.seconds), name: "active" }]);
    };
    hit.addEventListener("pointermove", show);
    hit.addEventListener("focus", show);
    hit.addEventListener("pointerleave", tooltip.hide);
    hit.addEventListener("blur", tooltip.hide);
    root.append(name, bar, value, hit);
  });
  container.replaceChildren(root);
}

function fillTable(container, headers, rows) {
  const table = el("table", {}, el("thead", {}, el("tr", {}, ...headers.map((h) => el("th", { class: h.num ? "num" : "", text: h.label })))));
  const body = el("tbody");
  for (const row of rows) body.append(el("tr", {}, ...row.map((cell, i) => el("td", { class: headers[i].num ? "num" : "", text: cell }))));
  table.append(body);
  container.replaceChildren(table);
}

function wireToggle(buttonId, chartId, tableId) {
  const button = document.getElementById(buttonId);
  button.addEventListener("click", () => {
    const chart = document.getElementById(chartId), table = document.getElementById(tableId);
    const showTable = table.hidden;
    table.hidden = !showTable;
    chart.hidden = showTable;
    button.textContent = showTable ? "Show as chart" : "Show as table";
  });
}

// ---------------------------------------------------------------- sections
function renderStatus(s) {
  status = s;
  const [level, label] = STATE_BADGE[s.state] || ["neutral", s.state];
  document.getElementById("state").replaceChildren(statusBadge(level, label));
  const live = Boolean(s.controllable);
  for (const id of ["btn-pause", "btn-task-start", "btn-task-end", "btn-mistake", "btn-delete", "btn-stop"]) {
    document.getElementById(id).disabled = !live;
  }
  document.getElementById("btn-pause").textContent = s.state === "paused" ? "Resume" : "Pause";

  const warnings = (s.warnings || []).slice();
  if (!live) warnings.unshift("The recorder is not running, so nothing is being captured. Start it with: agentic-recorder start");
  document.getElementById("warnings").hidden = warnings.length === 0;
  document.getElementById("warning-list").replaceChildren(...warnings.map((w) => el("li", { text: w })));

  const lastAge = s.last_event_utc ? (Date.now() - new Date(s.last_event_utc).getTime()) / 1000 : null;
  const tiles = [
    ["Last event written", lastAge === null ? "none" : fmtDuration(lastAge) + " ago", s.last_event_utc ? localTime(s.last_event_utc) : ""],
    ["Events this session", fmtInt(s.session_events), s.session_id || "no open session"],
    ["Screenshots saved", fmtInt(s.frames_saved), (s.frames_enabled === false ? "suspended" : fmtInt(s.frames_skipped) + " skipped as unchanged or late")],
    ["Video frames", s.video && s.video.enabled ? fmtInt(s.video.frames) : "off",
      s.video && s.video.enabled ? (s.video.last_frame_age_s === null ? "no frame yet" : "last frame " + fmtDuration(s.video.last_frame_age_s) + " ago; only changes are recorded") : (s.video && s.video.error ? "unavailable" : "")],
    ["Application in front", s.app || "unknown", s.password_field ? "password field: keys not recorded" : (s.blocked_reason ? "blocked: nothing recorded" : "")],
    ["Storage used", fmtBytes(s.storage_used_bytes), fmtBytes(s.storage_free_bytes) + " free on disk"],
  ];
  const grid = document.getElementById("tiles");
  grid.replaceChildren();
  const hooks = el("div", { class: "tile" }, el("div", { class: "label", text: "Input hooks" }),
    el("div", { class: "value small" }, live ? statusBadge(s.hooks_ok && s.sensor_alive ? "good" : "critical",
      s.hooks_ok && s.sensor_alive ? "Installed" : "Not installed") : statusBadge("neutral", "Unknown")),
    el("div", { class: "note", text: live && s.sensor ? "slowest callback " + fmtInt(s.sensor.max_cb_us || 0) + " µs" : "" }));
  grid.append(hooks);
  const elements = el("div", { class: "tile" }, el("div", { class: "label", text: "Interface elements" }),
    el("div", { class: "value small" }, live ? statusBadge(s.elements_available ? "good" : "warning",
      s.elements_available ? "Available" : "Unavailable") : statusBadge("neutral", "Unknown")),
    el("div", { class: "note", text: s.device_type ? "Device type: " + s.device_type : "" }));
  for (const [label, value, note] of tiles) {
    grid.append(el("div", { class: "tile" }, el("div", { class: "label", text: label }),
      el("div", { class: "value" + (String(value).length > 12 ? " small" : ""), text: value }), el("div", { class: "note", text: note })));
  }
  grid.append(elements);
}

function renderOverview(o) {
  document.getElementById("input-legend").replaceChildren(...INPUT_SERIES.map((s) => {
    const swatch = el("span", { class: "swatch" });
    swatch.style.background = s.color;
    return el("span", { class: "key" }, swatch, s.name);
  }));
  drawColumns(document.getElementById("input-chart"), o.timeline, INPUT_SERIES);
  drawColumns(document.getElementById("move-chart"), o.timeline, MOVE_SERIES);
  drawRankedBars(document.getElementById("app-chart"), o.apps);
  const recent = o.timeline.slice().reverse();
  fillTable(document.getElementById("input-table"),
    [{ label: "Minute" }, { label: "Keys", num: true }, { label: "Clicks", num: true }, { label: "Scrolls", num: true }],
    recent.map((r) => [minuteLabel(r.minute), fmtInt(r.keys), fmtInt(r.clicks), fmtInt(r.scrolls)]));
  fillTable(document.getElementById("move-table"), [{ label: "Minute" }, { label: "Pointer samples", num: true }],
    recent.map((r) => [minuteLabel(r.minute), fmtInt(r.moves)]));
  fillTable(document.getElementById("app-table"), [{ label: "Application" }, { label: "Active time", num: true }],
    o.apps.map((a) => [a.app, fmtDuration(a.seconds)]));
  const types = Object.entries(o.types);
  if (types.length) {
    fillTable(document.getElementById("types"), [{ label: "Event type" }, { label: "Count", num: true }],
      types.map(([name, count]) => [name, fmtInt(count)]));
  } else {
    document.getElementById("types").replaceChildren(el("div", { class: "empty", text: "Nothing recorded yet." }));
  }
}

function verifyCell(session) {
  const cell = el("td");
  const key = session.session_id + ":" + session.events_total + ":" + session.open;
  const draw = (report) => {
    const [level, label] = VERIFY_BADGE[report.status];
    const problems = report.checks.filter((c) => c.status !== "pass");
    const details = el("details", { class: "checks" }, el("summary", {}, statusBadge(level, label)),
      el("ul", {}, ...(problems.length ? problems : report.checks).map((c) => el("li", { text: c.name + ": " + c.detail }))));
    cell.replaceChildren(details);
  };
  if (verifyCache.has(key)) { draw(verifyCache.get(key)); return cell; }
  const button = el("button", { text: "Check", onclick: async () => {
    button.disabled = true;
    button.textContent = "Checking…";
    try {
      const report = await api(`/api/session/${session.session_id}/verify`);
      verifyCache.set(key, report);
      draw(report);
    } catch (error) { cell.replaceChildren(el("span", { text: "Could not check: " + error.message })); }
  } });
  cell.append(button);
  return cell;
}

function renderSessions(sessions) {
  const container = document.getElementById("sessions");
  if (!sessions.length) {
    container.replaceChildren(el("div", { class: "empty", text: "No sessions recorded yet." }));
    return;
  }
  const head = el("thead", {}, el("tr", {}, ...["Session", "Started", "Length", "Events", "Screenshots", "Ended", "Check", ""]
    .map((h, i) => el("th", { class: i === 3 || i === 4 ? "num" : "", text: h }))));
  const body = el("tbody");
  for (const s of sessions) {
    const seconds = (new Date(s.end_utc) - new Date(s.start_utc)) / 1000;
    body.append(el("tr", {},
      el("td", { class: "mono", text: s.session_id }),
      el("td", { text: localTime(s.start_utc) }),
      el("td", { text: fmtDuration(seconds) }),
      el("td", { class: "num", text: fmtInt(s.events_total) }),
      el("td", { class: "num", text: fmtInt(s.frames_total) }),
      el("td", { text: s.open ? "still open" : (s.end_reason || "") }),
      verifyCell(s),
      el("td", {}, el("a", { href: "/replay?session=" + encodeURIComponent(s.session_id), text: "Replay" }))));
  }
  container.replaceChildren(el("table", {}, head, body));
}

// ---------------------------------------------------------------- wiring
async function control(payload, confirmText) {
  if (confirmText && !confirm(confirmText)) return;
  try { await api("/api/control", payload); } catch (error) { alert("That did not work: " + error.message); }
  refreshStatus();
}
document.getElementById("btn-pause").addEventListener("click", () =>
  control({ action: status && status.state === "paused" ? "resume" : "pause", by: "dashboard" }));
document.getElementById("btn-task-start").addEventListener("click", () => control({ action: "mark", kind: "task_start" }));
document.getElementById("btn-task-end").addEventListener("click", () => control({ action: "mark", kind: "task_end" }));
document.getElementById("btn-mistake").addEventListener("click", () => control({ action: "mark", kind: "mistake" }));
document.getElementById("btn-delete").addEventListener("click", () =>
  control({ action: "delete_last", minutes: 10 }, "Delete the last 10 minutes of this session from disk? This cannot be undone."));
document.getElementById("btn-stop").addEventListener("click", () =>
  control({ action: "stop" }, "Stop the recorder? Nothing will be captured until it is started again."));
wireToggle("input-toggle", "input-chart", "input-table");
wireToggle("move-toggle", "move-chart", "move-table");
wireToggle("app-toggle", "app-chart", "app-table");

async function refreshStatus() {
  try { renderStatus(await api("/api/status")); }
  catch (error) { renderStatus({ state: "not running", warnings: ["Cannot reach the recorder: " + error.message] }); }
}
let lastOverview = null;
async function refreshOverview() {
  try { lastOverview = await api("/api/overview"); renderOverview(lastOverview); } catch (error) { /* keep the previous render */ }
}
let lastSessionsKey = "";
async function refreshSessions() {
  try {
    const sessions = await api("/api/sessions");
    // Redraw only when something changed, so an open check result is not collapsed.
    const key = JSON.stringify(sessions.map((s) => [s.session_id, s.events_total, s.open]));
    if (key !== lastSessionsKey) { lastSessionsKey = key; renderSessions(sessions); }
  } catch (error) { /* keep the previous render */ }
}
addEventListener("resize", () => { if (lastOverview) renderOverview(lastOverview); });
refreshStatus(); refreshOverview(); refreshSessions();
setInterval(refreshStatus, 2000);
setInterval(refreshOverview, 10000);
setInterval(refreshSessions, 20000);
