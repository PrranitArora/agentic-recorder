// Replay viewer: plays a session back with its events drawn over the screenshots,
// so a person can see whether what was recorded matches what happened.
"use strict";

const sessionId = new URLSearchParams(location.search).get("session");
const GROUPS = [
  { key: "input", label: "Keys and mouse", types: ["key_down", "key_up", "mouse_down", "mouse_up", "scroll", "shortcut", "touchpad_gesture", "text_input", "intent_prompt"], on: true },
  { key: "focus", label: "Applications", types: ["app_focus", "window_change", "url_change"], on: true },
  { key: "label", label: "Labels", types: ["label"], on: true },
  { key: "element", label: "Elements", types: ["element"], on: true },
  { key: "status", label: "Recorder and privacy", types: ["recorder", "privacy", "marker", "system", "idle_start", "idle_end", "clipboard"], on: true },
  { key: "frame", label: "Screenshots and video", types: ["frame", "video_segment"], on: false },
  { key: "heartbeat", label: "Heartbeats", types: ["heartbeat"], on: false },
];
const APP_SLOTS = 7;
const QUIET_US = 3e6;

let R = null;            // replay payload from the server
let timeSorted = [];     // every event, in time order
let listed = [];         // the events the list shows under the current filters
let clicks = [], spans = [], gaps = [], activity = [], flagged = [];
let elementByRef = new Map(), clickFrameByRef = new Map();
let appColor = new Map(), displays = [];
let t = 0, playing = false, speed = 1, lastTick = 0, shownFrame = null, selectedSeq = null;
let windowStart = -1, windowEnd = -1;

const $ = (id) => document.getElementById(id);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// Index of the last item whose time is <= time, or -1.
function lastAtOrBefore(items, time, key) {
  let lo = 0, hi = items.length - 1, answer = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (key(items[mid]) <= time) { answer = mid; lo = mid + 1; } else { hi = mid - 1; }
  }
  return answer;
}
const evTime = (e) => e.t;

// ------------------------------------------------------------- preparation
function prepare() {
  // Labels are shown as rows of their own, placed where their span starts.
  const labelRows = (R.labels || []).map((label, i) => ({
    seq: -1 - i, id: null, t: label.start_mono_us, type: "label", source: "rule", app: null, title: null,
    data: label, isLabel: true,
  }));
  timeSorted = R.events.concat(labelRows).sort((a, b) => a.t - b.t || a.seq - b.seq);
  for (const e of R.events) {
    if (e.type === "element" && e.data.ref) elementByRef.set(e.data.ref, e);
    if (e.type === "frame" && e.data.trigger === "click" && e.data.ref) clickFrameByRef.set(e.data.ref, e);
    if (e.type === "recorder" && e.data.action === "session_start" && e.data.displays) displays = e.data.displays;
  }
  clicks = timeSorted.filter((e) => e.type === "mouse_down");

  // Application spans, for the timeline and its legend.
  let open = null;
  const totals = new Map(), firstSeen = [];
  for (const e of timeSorted) {
    if (e.type !== "app_focus") continue;
    if (open) { open.end = e.t; spans.push(open); }
    open = { start: e.t, end: R.duration_us, app: e.app || "unknown" };
  }
  if (open) spans.push(open);
  for (const s of spans) {
    if (!totals.has(s.app)) firstSeen.push(s.app);
    totals.set(s.app, (totals.get(s.app) || 0) + s.end - s.start);
  }
  // Colour follows the application: the busiest seven get a fixed slot, in order of first appearance.
  const top = new Set([...totals.entries()].sort((a, b) => b[1] - a[1]).slice(0, APP_SLOTS).map((x) => x[0]));
  let slot = 0;
  for (const app of firstSeen) appColor.set(app, top.has(app) ? `--series-${++slot}` : "--series-other");

  // Stretches where recording was off on purpose.
  const starts = {};
  for (const e of timeSorted) {
    const state = e.type === "privacy" ? e.data.state : (e.type === "recorder" ? e.data.action : null);
    if (state === "blocked_start") starts.blocked = e.t;
    if (state === "blocked_end" && starts.blocked !== undefined) { gaps.push({ start: starts.blocked, end: e.t, why: "A blocked application was in front: nothing was recorded" }); delete starts.blocked; }
    if (state === "pause") starts.paused = e.t;
    if (state === "resume" && starts.paused !== undefined) { gaps.push({ start: starts.paused, end: e.t, why: "Paused: nothing was recorded" }); delete starts.paused; }
    if (state === "password_field_start") starts.password = e.t;
    if (state === "password_field_end" && starts.password !== undefined) { gaps.push({ start: starts.password, end: e.t, why: "Password field: keys were not recorded", keysOnly: true }); delete starts.password; }
  }
  for (const [kind, start] of Object.entries(starts)) {
    gaps.push({ start, end: R.duration_us, keysOnly: kind === "password",
      why: kind === "paused" ? "Paused: nothing was recorded" : kind === "password" ? "Password field: keys were not recorded" : "A blocked application was in front: nothing was recorded" });
  }

  // Checks a person would otherwise have to make by eye.
  const hasFrames = R.frames.length > 0;
  for (const c of clicks) {
    const flags = [];
    const frame = clickFrameByRef.get(c.id);
    if (hasFrames && (!frame || Math.abs(frame.t - c.t) > 200000)) flags.push("no screenshot within 200 ms");
    if (frame) {
      const b = frame.data.bounds;
      if (c.data.x < b[0] || c.data.x >= b[2] || c.data.y < b[1] || c.data.y >= b[3]) flags.push("screenshot does not cover the click");
    }
    const found = elementByRef.get(c.id);
    if (found && found.data.status === "ok" && found.data.element) {
      const b = found.data.element.bounds;
      if (c.data.x < b[0] - 2 || c.data.x > b[2] + 2 || c.data.y < b[1] - 2 || c.data.y > b[3] + 2) flags.push("element box does not contain the click");
    }
    if (displays.length && !displays.some((d) => c.data.x >= d.bounds[0] && c.data.x < d.bounds[2] && c.data.y >= d.bounds[1] && c.data.y < d.bounds[3])) flags.push("click is outside every display");
    if (flags.length) { c.flags = flags; flagged.push(c); }
  }

  // Times at which something visible happens, used to skip quiet stretches.
  const quiet = new Set(["heartbeat", "idle_start", "idle_end"]);
  activity = timeSorted.filter((e) => !quiet.has(e.type)).map((e) => e.t);
  for (let i = 0; i < R.mouse.length; i += 5) activity.push(R.mouse[i][0]);
  activity.sort((a, b) => a - b);
}

// ----------------------------------------------------------------- summary
function describe(e) {
  const d = e.data;
  switch (e.type) {
    case "key_down": case "key_up": {
      if (d.key === "char") return "character key (not recorded)";
      return (d.mods && d.mods.length ? d.mods.join("+") + "+" : "") + d.key;
    }
    case "mouse_down": case "mouse_up": return `${d.button} at ${d.x}, ${d.y}`;
    case "scroll": return `${d.dy || d.dx} notch(es) at ${d.x}, ${d.y}`;
    case "shortcut": return `${d.combo} (${d.name})`;
    case "app_focus": return `${e.app || "unknown"}${e.title ? " — " + e.title : ""}`;
    case "window_change": return e.title || "(title withheld)";
    case "element": return d.element ? `${d.element.role} "${d.element.name}" (${d.query})` : `${d.query}: ${d.status}`;
    case "frame": return `${d.trigger}, ${d.width}×${d.height}`;
    case "video_segment": return `${d.action} ${d.file}` + (d.frames !== undefined ? `, ${d.frames} frames` : "");
    case "recorder": return d.action + (d.reason ? `: ${d.reason}` : "");
    case "privacy": return d.state.replace(/_/g, " ");
    case "marker": return d.kind.replace(/_/g, " ") + (d.note ? `: ${d.note}` : "");
    case "clipboard": return "content changed (" + (d.formats || []).join(", ") + ")";
    case "url_change": return d.domain;
    case "touchpad_gesture": return `${d.kind.replace(/_/g, " ")}, ${d.contacts} fingers`;
    case "text_input": return `"${d.text}" (${d.chars} characters)`;
    case "intent_prompt": return d.answer ? `"${d.answer}"` : d.outcome;
    case "heartbeat": return d.state;
    case "label": {
      const extra = d.data.goal || d.data.answer || d.data.signal || d.data.kind || (d.data.app_chain ? d.data.app_chain.join(" > ") : "") ||
        (d.data.from_app ? `${d.data.from_app} > ${d.data.to_app}` : "") || d.data.note || "";
      const seconds = (d.end_mono_us - d.start_mono_us) / 1e6;
      return `${d.type.replace(/_/g, " ")}${extra ? ": " + extra : ""}${seconds >= 1 ? ` (${fmtDuration(seconds)})` : ""}`;
    }
    case "system": return d.event;
    case "idle_start": return `idle for ${d.idle_s} s`;
    case "idle_end": return `idle ended after ${d.idle_duration_s} s`;
    default: return "";
  }
}

// -------------------------------------------------------------- event list
function applyFilters() {
  const enabled = new Set(GROUPS.filter((g) => g.on).flatMap((g) => g.types));
  listed = timeSorted.filter((e) => enabled.has(e.type));
  windowStart = windowEnd = -1;
  renderList(true);
}

function renderList(force) {
  const container = $("events");
  const k = lastAtOrBefore(listed, t, evTime);
  if (force || k < windowStart + 15 || k > windowEnd - 40 || windowStart < 0) {
    windowStart = Math.max(0, k - 80);
    windowEnd = Math.min(listed.length, k + 220);
    const rows = [];
    for (let i = windowStart; i < windowEnd; i++) {
      const e = listed[i];
      const what = el("span", { class: "what", text: describe(e), title: describe(e) });
      if (e.flags) what.append(el("span", { class: "flag", text: "  ⚑ " + e.flags.join("; ") }));
      const row = el("div", { class: "ev" + (e.source === "injected" ? " injected" : ""), "data-i": i },
        el("span", { class: "time", text: fmtClock(e.t) }), el("span", { class: "type", text: e.type }), what);
      row.addEventListener("click", () => { seek(e.t); select(e); });
      rows.push(row);
    }
    if (!rows.length) rows.push(el("div", { class: "empty", style: "padding: 12px", text: "No events match these filters." }));
    container.replaceChildren(...rows);
  }
  const previous = container.querySelector(".ev.current");
  if (previous) previous.classList.remove("current");
  const current = container.querySelector(`.ev[data-i="${k}"]`);
  if (current) {
    current.classList.add("current");
    if (playing) current.scrollIntoView({ block: "nearest" });
  }
}

async function select(e) {
  selectedSeq = e.seq;
  const detail = $("detail");
  if (e.isLabel) {
    detail.replaceChildren(el("pre", { class: "mono", text: JSON.stringify(e.data, null, 2) }));
    return;
  }
  detail.replaceChildren(el("span", { class: "sub", text: "Loading…" }));
  try {
    const raw = await api(`/api/session/${sessionId}/raw?seq=${e.seq}`);
    if (selectedSeq === e.seq) detail.replaceChildren(el("pre", { class: "mono", text: JSON.stringify(raw, null, 2) }));
  } catch (error) {
    detail.replaceChildren(el("span", { text: "Could not load the event: " + error.message }));
  }
}

// ------------------------------------------------------------------- stage
function currentFrame() {
  const i = lastAtOrBefore(R.frames, t + 30000, (f) => f.t);
  return i >= 0 ? R.frames[i] : null;
}

// The video segment that covers the current time, if any.
function currentVideo() {
  const videos = R.videos || [];
  const i = lastAtOrBefore(videos, t, (v) => v.start);
  if (i < 0) return null;
  const segment = videos[i];
  const end = segment.end === null ? R.duration_us : segment.end;
  return t <= end + 2e6 ? segment : null;
}

function activeMedia() {
  const video = $("video"), image = $("frame");
  if (!video.hidden && video.videoWidth) return video;
  if (!image.hidden && image.naturalWidth) return image;
  return null;
}

function fitOverlay() {
  const canvas = $("overlay"), stage = $("stage"), media = activeMedia();
  if (!media) { canvas.width = canvas.height = 0; return; }
  const box = media.getBoundingClientRect(), outer = stage.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  canvas.style.left = (box.left - outer.left) + "px";
  canvas.style.top = (box.top - outer.top) + "px";
  canvas.style.width = box.width + "px";
  canvas.style.height = box.height + "px";
  canvas.width = Math.round(box.width * ratio);
  canvas.height = Math.round(box.height * ratio);
}

function drawStage() {
  const video = $("video"), image = $("frame"), blank = $("blank");
  const segment = currentVideo();
  let shown = null;
  if (segment) {
    // Video: let it play at the chosen speed and only correct it when it drifts.
    if (video.dataset.file !== segment.file) {
      video.dataset.file = segment.file;
      video.src = `/api/session/${sessionId}/${segment.file}`;
    }
    const wasHidden = video.hidden;
    video.hidden = false; image.hidden = true; blank.hidden = true;
    const wanted = Math.max(0, (t - segment.start) / 1e6);
    if (video.readyState >= 1) {
      if (playing) {
        video.playbackRate = speed;
        if (video.paused) video.play().catch(() => {});
        if (Math.abs(video.currentTime - wanted) > 0.35) video.currentTime = wanted;
      } else {
        if (!video.paused) video.pause();
        if (Math.abs(video.currentTime - wanted) > 0.02) video.currentTime = wanted;
      }
    }
    if (wasHidden) fitOverlay();
    shown = segment;
  } else {
    if (!video.paused) video.pause();
    const wasHidden = video.hidden;
    video.hidden = true;
    const frame = currentFrame();
    if (!frame) {
      image.hidden = true;
      blank.hidden = false;
      blank.textContent = (R.frames.length || (R.videos || []).length)
        ? "Nothing was captured on screen at this point in the session." : "This session has no screenshots or video.";
    } else if (frame !== shownFrame || wasHidden) {
      blank.hidden = true;
      image.hidden = false;
      image.src = `/api/session/${sessionId}/${frame.file.replace("frames/", "frame/")}`;
    }
    shown = frame;
  }
  shownFrame = shown;
  drawOverlay(shown);
}

function drawOverlay(frame) {
  const canvas = $("overlay");
  const g = canvas.getContext("2d");
  g.clearRect(0, 0, canvas.width, canvas.height);
  let notice = "";
  const gap = gaps.find((x) => !x.keysOnly && t >= x.start && t < x.end);
  if (gap) notice = gap.why;
  if (!frame || !canvas.width) { showNotice(notice); return; }

  const ratio = window.devicePixelRatio || 1;
  const b = frame.bounds, sx = canvas.width / (b[2] - b[0]), sy = canvas.height / (b[3] - b[1]);
  const inside = (x, y) => x >= b[0] && x < b[2] && y >= b[1] && y < b[3];
  const px = (x) => (x - b[0]) * sx, py = (y) => (y - b[1]) * sy;
  // Every mark is drawn twice, dark then light, so it shows on any screenshot.
  const stroke = (draw, color, width) => {
    g.lineJoin = g.lineCap = "round";
    g.strokeStyle = "rgba(0,0,0,0.6)"; g.lineWidth = (width + 2) * ratio; draw(); g.stroke();
    g.strokeStyle = color; g.lineWidth = width * ratio; draw(); g.stroke();
  };

  // Element under the most recent click.
  const ci = lastAtOrBefore(clicks, t, evTime);
  if (ci >= 0 && t - clicks[ci].t < 2.5e6) {
    const found = elementByRef.get(clicks[ci].id);
    if (found && found.data.status === "ok" && found.data.element) {
      const eb = found.data.element.bounds;
      const x0 = Math.max(0, px(eb[0])), y0 = Math.max(0, py(eb[1]));
      const x1 = Math.min(canvas.width, px(eb[2])), y1 = Math.min(canvas.height, py(eb[3]));
      if (x1 > x0 && y1 > y0) {
        stroke(() => { g.beginPath(); g.rect(x0, y0, x1 - x0, y1 - y0); }, css("--series-1"), 2);
        const text = `${found.data.element.role}${found.data.element.name ? ": " + found.data.element.name.slice(0, 60) : ""}`;
        g.font = `${12 * ratio}px system-ui, "Segoe UI", sans-serif`;
        const tw = g.measureText(text).width + 12 * ratio, th = 20 * ratio;
        const lx = Math.min(Math.max(0, x0), canvas.width - tw), ly = y0 - th - 2 * ratio >= 0 ? y0 - th - 2 * ratio : Math.min(canvas.height - th, y1 + 2 * ratio);
        g.fillStyle = "rgba(0,0,0,0.82)"; g.fillRect(lx, ly, tw, th);
        g.fillStyle = "#ffffff"; g.textBaseline = "middle"; g.fillText(text, lx + 6 * ratio, ly + th / 2);
      }
    }
  }

  // Pointer trail for the last second and a half.
  const mi = lastAtOrBefore(R.mouse, t, (m) => m[0]);
  if (mi >= 0) {
    const trail = [];
    for (let i = mi; i >= 0 && t - R.mouse[i][0] < 1.5e6; i--) if (inside(R.mouse[i][1], R.mouse[i][2])) trail.push(R.mouse[i]);
    if (trail.length > 1) {
      stroke(() => { g.beginPath(); trail.forEach((m, i) => (i ? g.lineTo(px(m[1]), py(m[2])) : g.moveTo(px(m[1]), py(m[2])))); }, "#ffffff", 2);
    }
  }

  // Where the pointer is now: the later of the last movement sample and the last click.
  let pointer = mi >= 0 ? { x: R.mouse[mi][1], y: R.mouse[mi][2], at: R.mouse[mi][0] } : null;
  if (ci >= 0 && (!pointer || clicks[ci].t > pointer.at)) pointer = { x: clicks[ci].data.x, y: clicks[ci].data.y, at: clicks[ci].t };
  if (pointer) {
    if (inside(pointer.x, pointer.y)) {
      g.beginPath(); g.arc(px(pointer.x), py(pointer.y), 6 * ratio, 0, Math.PI * 2);
      g.fillStyle = "#ffffff"; g.fill();
      g.strokeStyle = "rgba(0,0,0,0.85)"; g.lineWidth = 2 * ratio; g.stroke();
    } else if (!notice) {
      notice = "The pointer is outside the area this screenshot covers.";
    }
  }

  // Clicks in the last 900 ms: an expanding ring, labelled with the button.
  for (let i = ci; i >= 0 && t - clicks[i].t < 900000; i--) {
    const c = clicks[i];
    if (!inside(c.data.x, c.data.y)) continue;
    const age = (t - c.t) / 900000;
    g.globalAlpha = 1 - age * 0.7;
    stroke(() => { g.beginPath(); g.arc(px(c.data.x), py(c.data.y), (8 + 22 * age) * ratio, 0, Math.PI * 2); }, css("--series-2"), 3);
    g.font = `600 ${12 * ratio}px system-ui, "Segoe UI", sans-serif`;
    const label = c.data.button + " click" + (c.source === "injected" ? " (injected)" : "");
    const lw = g.measureText(label).width + 10 * ratio;
    const lx = Math.min(px(c.data.x) + 14 * ratio, canvas.width - lw), ly = Math.max(0, py(c.data.y) - 30 * ratio);
    g.fillStyle = "rgba(0,0,0,0.82)"; g.fillRect(lx, ly, lw, 18 * ratio);
    g.fillStyle = "#ffffff"; g.textBaseline = "middle"; g.fillText(label, lx + 5 * ratio, ly + 9 * ratio);
    g.globalAlpha = 1;
  }

  // A scroll in the last 600 ms: an arrow beside the pointer.
  const si = lastAtOrBefore(timeSorted, t, evTime);
  for (let i = si; i >= 0 && t - timeSorted[i].t < 600000; i--) {
    const e = timeSorted[i];
    if (e.type !== "scroll" || !inside(e.data.x, e.data.y)) continue;
    g.font = `${22 * ratio}px system-ui, sans-serif`;
    g.textBaseline = "middle";
    const arrow = e.data.dy > 0 ? "▲" : e.data.dy < 0 ? "▼" : (e.data.dx > 0 ? "▶" : "◀");
    g.lineWidth = 3 * ratio; g.strokeStyle = "rgba(0,0,0,0.8)"; g.strokeText(arrow, px(e.data.x) + 12 * ratio, py(e.data.y));
    g.fillStyle = "#ffffff"; g.fillText(arrow, px(e.data.x) + 12 * ratio, py(e.data.y));
    break;
  }
  showNotice(notice);
}

function showNotice(text) {
  const node = $("notice");
  node.textContent = text;
  node.style.display = text ? "block" : "none";
}

function drawNow() {
  const i = lastAtOrBefore(timeSorted, t, evTime);
  let app = "", title = "";
  for (let j = i; j >= 0; j--) if (timeSorted[j].app) { app = timeSorted[j].app; title = timeSorted[j].title || ""; break; }
  $("now-app").textContent = app || "No application yet";
  $("now-title").textContent = title;
  const password = gaps.find((x) => x.keysOnly && t >= x.start && t < x.end);
  $("now-state").textContent = password ? password.why : "";

  const caps = [];
  for (let j = i; j >= 0 && t - timeSorted[j].t < 3e6 && caps.length < 24; j--) {
    const e = timeSorted[j];
    if (e.type !== "key_down" || e.data.repeat) continue;
    const masked = e.data.key === "char";
    caps.unshift(el("span", { class: "cap" + (masked ? " masked" : ""), title: masked ? "A character key; its identity was not recorded" : "",
      text: masked ? "•" : describe(e) }));
  }
  $("keys").replaceChildren(...(caps.length ? caps : [el("span", { class: "hint", text: "Keys pressed appear here." })]));
  $("clock").textContent = `${fmtClock(t)} / ${fmtClock(R.duration_us)}`;
}

// ---------------------------------------------------------------- timeline
function drawTimeline(hoverX) {
  const canvas = $("timeline");
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (canvas.width !== Math.round(width * ratio)) { canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio); }
  const g = canvas.getContext("2d");
  g.setTransform(ratio, 0, 0, ratio, 0, 0);
  g.clearRect(0, 0, width, height);
  const pad = 8, plot = width - pad * 2, dur = Math.max(1, R.duration_us);
  const x = (time) => pad + (time / dur) * plot;

  // Lane 1: which application was in front.
  for (const s of spans) {
    const x0 = x(s.start), w = Math.max(1, x(s.end) - x0 - 1);
    g.fillStyle = css(appColor.get(s.app) || "--series-other");
    g.fillRect(x0, 8, w, 14);
  }
  // Lane 2: how much input there was (one neutral colour; this is context, not identity).
  const bins = Math.max(1, Math.floor(plot / 3)), counts = new Array(bins).fill(0);
  for (const e of timeSorted) {
    if (e.type === "key_down" || e.type === "mouse_down" || e.type === "scroll") counts[Math.min(bins - 1, Math.floor((e.t / dur) * bins))]++;
  }
  const peak = Math.max(1, ...counts);
  g.fillStyle = css("--text-secondary");
  counts.forEach((c, i) => { if (c) { const h = Math.max(2, (c / peak) * 24); g.fillRect(pad + i * 3, 52 - h, 2, h); } });
  g.fillStyle = css("--axis"); g.fillRect(pad, 52, plot, 1);
  // Lane 3: screenshots (ticks), markers (diamonds) and flagged clicks (triangles).
  g.fillStyle = css("--axis");
  for (const v of (R.videos || [])) g.fillRect(x(v.start), 60, Math.max(1, x(v.end === null ? R.duration_us : v.end) - x(v.start)), 2);
  for (const f of R.frames) g.fillRect(x(f.t), 58, 1, 6);
  for (const e of timeSorted) {
    if (e.type !== "marker") continue;
    const mx = x(e.t);
    g.fillStyle = css("--text-primary");
    g.beginPath(); g.moveTo(mx, 56); g.lineTo(mx + 4, 61); g.lineTo(mx, 66); g.lineTo(mx - 4, 61); g.closePath(); g.fill();
  }
  for (const label of (R.labels || [])) {
    if (label.type !== "task" && label.type !== "correction") continue;
    const x0 = x(label.start_mono_us), w = Math.max(2, x(label.end_mono_us) - x0);
    g.fillStyle = css(label.type === "task" ? "--text-primary" : "--series-2");
    g.fillRect(x0, label.type === "task" ? 68 : 65, w, 2);
  }
  g.fillStyle = css("--critical");
  for (const e of flagged) { const fx = x(e.t); g.beginPath(); g.moveTo(fx, 56); g.lineTo(fx + 5, 66); g.lineTo(fx - 5, 66); g.closePath(); g.fill(); }
  // Stretches where recording was off on purpose are washed out.
  for (const gap of gaps) {
    if (gap.keysOnly) continue;
    g.fillStyle = css("--surface-1"); g.globalAlpha = 0.72;
    g.fillRect(x(gap.start), 4, Math.max(2, x(gap.end) - x(gap.start)), 50);
    g.globalAlpha = 1;
    g.fillStyle = css("--text-secondary"); g.fillRect(x(gap.start), 4, 1, 50); g.fillRect(x(gap.end), 4, 1, 50);
  }
  // Playhead.
  g.fillStyle = css("--text-primary");
  g.fillRect(x(t) - 1, 2, 2, height - 4);
  g.beginPath(); g.arc(x(t), 4, 4, 0, Math.PI * 2); g.fill();
  if (hoverX !== undefined) { g.fillStyle = css("--text-secondary"); g.fillRect(hoverX, 2, 1, height - 4); }
}

function timelineTime(event) {
  const canvas = $("timeline"), box = canvas.getBoundingClientRect();
  const fraction = Math.min(1, Math.max(0, (event.clientX - box.left - 8) / (box.width - 16)));
  return fraction * R.duration_us;
}

// ----------------------------------------------------------------- control
function render() { drawStage(); drawNow(); drawTimeline(); renderList(false); }

function seek(time) {
  t = Math.min(Math.max(0, time), R.duration_us);
  render();
}

function setPlaying(value) {
  playing = value;
  $("play").textContent = playing ? "Pause" : "Play";
  if (playing) {
    if (t >= R.duration_us) t = 0;
    lastTick = performance.now();
    requestAnimationFrame(tick);
  }
}

function tick(now) {
  if (!playing) return;
  t += (now - lastTick) * 1000 * speed;
  lastTick = now;
  if ($("skip-gaps").checked) {
    const i = lastAtOrBefore(activity, t, (v) => v);
    const next = activity[i + 1];
    if (next !== undefined && next - t > QUIET_US && (i < 0 || t - activity[i] > 1e6)) t = next - 0.5e6;
  }
  if (t >= R.duration_us) { t = R.duration_us; render(); setPlaying(false); return; }
  render();
  requestAnimationFrame(tick);
}

function step(direction) {
  const steppable = listed.filter((e) => e.type !== "key_up" && e.type !== "mouse_up");
  const i = lastAtOrBefore(steppable, t, evTime);
  const target = direction > 0 ? steppable.find((e) => e.t > t) : steppable[(i >= 0 && steppable[i].t === t) ? i - 1 : i];
  if (target) { seek(target.t); select(target); }
}

function wire() {
  $("play").addEventListener("click", () => setPlaying(!playing));
  $("prev").addEventListener("click", () => step(-1));
  $("next").addEventListener("click", () => step(1));
  $("next-app").addEventListener("click", () => { const e = timeSorted.find((x) => x.type === "app_focus" && x.t > t); if (e) { seek(e.t); select(e); } });
  $("next-flag").addEventListener("click", () => { const e = flagged.find((x) => x.t > t) || flagged[0]; if (e) { seek(e.t); select(e); } });
  $("speed").addEventListener("change", (event) => { speed = Number(event.target.value); });
  $("frame").addEventListener("load", () => { fitOverlay(); drawOverlay(shownFrame); });
  for (const name of ["loadedmetadata", "loadeddata", "seeked"]) {
    $("video").addEventListener(name, () => { fitOverlay(); drawOverlay(shownFrame); });
  }
  addEventListener("resize", () => { fitOverlay(); render(); });

  const timeline = $("timeline");
  let dragging = false;
  timeline.addEventListener("pointerdown", (event) => { dragging = true; timeline.setPointerCapture(event.pointerId); seek(timelineTime(event)); });
  timeline.addEventListener("pointermove", (event) => {
    if (dragging) { seek(timelineTime(event)); return; }
    const time = timelineTime(event);
    const span = spans.find((s) => time >= s.start && time < s.end);
    drawTimeline(event.clientX - timeline.getBoundingClientRect().left);
    tooltip.show(event.clientX, event.clientY - 6, fmtClock(time),
      span ? [{ color: css(appColor.get(span.app) || "--series-other"), value: span.app, name: "in front" }] : []);
  });
  timeline.addEventListener("pointerup", () => { dragging = false; });
  timeline.addEventListener("pointerleave", () => { tooltip.hide(); drawTimeline(); });
  addEventListener("keydown", (event) => {
    if (["INPUT", "SELECT", "BUTTON"].includes(event.target.tagName)) return;
    if (event.key === " ") { event.preventDefault(); setPlaying(!playing); }
    if (event.key === "ArrowRight") { event.preventDefault(); step(1); }
    if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); }
  });

  $("filters").replaceChildren(...GROUPS.map((group) => {
    const box = el("input", { type: "checkbox" });
    box.checked = group.on;
    box.addEventListener("change", () => { group.on = box.checked; applyFilters(); });
    return el("label", {}, box, " " + group.label);
  }));

  // Legend for the application lane: a swatch and a name, so colour is never the only cue.
  const legend = $("app-legend");
  const shown = [...appColor.entries()].filter(([, slot]) => slot !== "--series-other");
  for (const [app, slot] of shown) {
    const swatch = el("span", { class: "swatch" });
    swatch.style.background = css(slot);
    legend.append(el("span", { class: "key" }, swatch, app));
  }
  if (appColor.size > shown.length) {
    const swatch = el("span", { class: "swatch" });
    swatch.style.background = css("--series-other");
    legend.append(el("span", { class: "key" }, swatch, "Other applications"));
  }
}

async function main() {
  if (!sessionId) { $("blank").textContent = "No session chosen. Open one from the dashboard."; return; }
  try {
    R = await api(`/api/session/${encodeURIComponent(sessionId)}/replay`);
  } catch (error) {
    $("blank").textContent = "Could not load the session: " + error.message;
    return;
  }
  $("session-name").textContent = "Replay: " + R.manifest.session_id;
  $("session-range").textContent = `${localTime(R.manifest.start_utc)}, ${fmtDuration(R.duration_us / 1e6)}, ${fmtInt(R.events.length)} events, ${fmtInt(R.mouse.length)} pointer samples, ${fmtInt(R.frames.length)} screenshots, ${fmtInt((R.videos || []).length)} video segment${(R.videos || []).length === 1 ? "" : "s"}`;
  prepare();
  wire();
  $("flag-summary").replaceChildren(flagged.length
    ? statusBadge("warning", `${flagged.length} flagged click${flagged.length === 1 ? "" : "s"}`)
    : statusBadge("good", "No flagged clicks"));
  $("next-flag").disabled = flagged.length === 0;
  applyFilters();
  // Start at the first screenshot, so the stage is not empty.
  const firstVisual = Math.min(R.frames.length ? R.frames[0].t : Infinity, (R.videos || []).length ? R.videos[0].start : Infinity);
  // "?t=12.5" opens the session at that many seconds in, so a moment can be linked to.
  const linked = Number(new URLSearchParams(location.search).get("t"));
  if (Number.isFinite(linked) && linked > 0) seek(linked * 1e6);
  else seek(Number.isFinite(firstVisual) ? Math.max(0, firstVisual) : 0);
  api(`/api/session/${sessionId}/verify`).then((report) => {
    const [level, label] = VERIFY_BADGE[report.status];
    const badge = statusBadge(level, "Verifier: " + label);
    badge.title = report.checks.filter((c) => c.status !== "pass").map((c) => c.name + ": " + c.detail).join("\n") || "Every check passed.";
    $("verify").replaceChildren(badge);
  }).catch(() => {});
}
main();
