// Helpers shared by the dashboard and the replay viewer.
"use strict";

// The token arrives once in the URL; the server turns it into a cookie. Remove it
// from the address bar so it is not left in history or shared by accident.
(function stripToken() {
  const url = new URL(location.href);
  if (url.searchParams.has("token")) {
    url.searchParams.delete("token");
    history.replaceState(null, "", url.pathname + (url.search || ""));
  }
})();

async function api(path, body) {
  const options = body === undefined
    ? { credentials: "same-origin" }
    : { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
  return data;
}

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== null && value !== undefined) node.setAttribute(key, value);
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

const SVG_NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) node.setAttribute(key, value);
  return node;
}

function fmtInt(n) { return (n || 0).toLocaleString("en-US"); }
function fmtBytes(n) {
  if (!n) return "0 MB";
  if (n >= 1e9) return (n / 1e9).toFixed(2) + " GB";
  return (n / 1e6).toFixed(n < 1e7 ? 1 : 0) + " MB";
}
function fmtDuration(seconds) {
  seconds = Math.max(0, Math.round(seconds));
  const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
  if (h) return h + " h " + m + " min";
  if (m) return m + " min " + s + " s";
  return s + " s";
}
function fmtClock(us) {
  const total = Math.max(0, us) / 1e6;
  const m = Math.floor(total / 60), s = total - m * 60;
  return String(m).padStart(2, "0") + ":" + s.toFixed(1).padStart(4, "0");
}
function localTime(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" });
}
function statusBadge(level, label) {
  return el("span", { class: "status " + level, text: label });
}
const VERIFY_BADGE = { pass: ["good", "Pass"], warn: ["warning", "Warnings"], fail: ["critical", "Fail"] };

// One tooltip element shared by every chart on the page.
const tooltip = (function () {
  let node = null;
  function ensure() {
    if (!node) { node = el("div", { class: "tooltip", role: "status" }); document.body.append(node); }
    return node;
  }
  return {
    show(x, y, title, rows) {
      const tip = ensure();
      tip.replaceChildren(el("div", { class: "t-title", text: title }));
      for (const row of rows) {
        const key = el("span", { class: "t-key" });
        if (row.color) key.style.background = row.color;
        tip.append(el("div", { class: "t-row" }, key,
          el("span", { class: "t-value", text: row.value }), el("span", { class: "t-name", text: row.name })));
      }
      tip.style.display = "block";
      const rect = tip.getBoundingClientRect();
      tip.style.left = Math.min(x + 14, innerWidth - rect.width - 8) + "px";
      tip.style.top = Math.max(8, y - rect.height - 10) + "px";
    },
    hide() { if (node) node.style.display = "none"; },
  };
})();

function niceMax(value) {
  if (value <= 5) return 5;
  const power = Math.pow(10, Math.floor(Math.log10(value)));
  for (const step of [1, 2, 2.5, 5, 10]) if (value <= step * power) return step * power;
  return 10 * power;
}
