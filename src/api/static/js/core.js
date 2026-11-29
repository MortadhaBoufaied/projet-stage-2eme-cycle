/* Shared helpers. All dynamic text goes through textContent — never innerHTML — so
   values from uploaded files cannot inject markup. */
"use strict";

const App = (() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function h(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key === "dataset") Object.assign(node.dataset, value);
      else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
      else if (key === "style" && typeof value === "object") Object.assign(node.style, value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function clear(node, ...children) { node.replaceChildren(...children.flat(Infinity).filter(Boolean)); return node; }

  function cookie(name) {
    const match = document.cookie.split("; ").find((c) => c.startsWith(name + "="));
    return match ? decodeURIComponent(match.slice(name.length + 1)) : "";
  }

  class ApiError extends Error {
    constructor(status, detail, body) { super(typeof detail === "string" ? detail : (detail && detail.message) || "Request failed"); this.status = status; this.detail = detail; this.body = body; }
  }

  async function api(path, { method = "GET", body, form, params, raw } = {}) {
    const url = new URL(path, location.origin);
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        if (v === undefined || v === null || v === "" || (Array.isArray(v) && !v.length)) continue;
        if (Array.isArray(v)) v.forEach((item) => url.searchParams.append(k, item)); else url.searchParams.set(k, v);
      }
    }
    const headers = { Accept: "application/json" };
    if (method !== "GET") headers["X-CSRF-Token"] = cookie("fin_csrf");
    let payload;
    if (form) payload = form; else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
    const response = await fetch(url, { method, headers, body: payload, credentials: "same-origin" });
    if (response.status === 401 && !path.startsWith("/api/auth/")) {
      location.href = "/login?next=" + encodeURIComponent(location.pathname);
      throw new ApiError(401, "Session expired");
    }
    if (raw) { if (!response.ok) throw new ApiError(response.status, await response.text()); return response; }
    if (response.status === 204) return null;
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new ApiError(response.status, data.detail || response.statusText, data);
    return data;
  }

  function toast(message, kind = "") {
    const box = $("#toasts");
    const node = h("div", { class: `toast ${kind}`, role: "status", text: message });
    box.append(node);
    setTimeout(() => node.remove(), kind === "error" ? 7000 : 3500);
  }

  function errorText(err) {
    if (!err) return "Something went wrong.";
    if (err.detail && typeof err.detail === "object") return err.detail.message || JSON.stringify(err.detail);
    return err.message || String(err);
  }

  // ── Formatting ──
  const nf = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
  const nf0 = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
  const fmt = {
    num: (v, digits) => (v === null || v === undefined || Number.isNaN(v) ? "—" :
      digits === undefined ? nf.format(v) : Number(v).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })),
    int: (v) => (v === null || v === undefined ? "—" : nf0.format(v)),
    pct: (v, digits = 1) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(digits)}%`),
    money: (v) => (v === null || v === undefined ? "—" : nf0.format(v)),
    date: (v) => (v ? new Date(v).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "—"),
    day: (v) => (v ? new Date(v).toLocaleDateString(undefined, { dateStyle: "medium" }) : "—"),
    task: (t) => ({ payment_risk: "Payment risk", forecast: "Forecast" }[t] || t),
  };

  function badge(value, cls) { return h("span", { class: `badge ${cls || value}`, text: value }); }

  function kpi(label, value, sub, tone) {
    return h("div", { class: `kpi${tone ? " tone-" + tone : ""}` }, h("div", { class: "label", text: label }), h("div", { class: "value", text: value }),
      sub ? h("div", { class: "sub", text: sub }) : null);
  }

  /** Render a table. columns: [{key,label,render?,class?,sortable?}] */
  function table(node, columns, rows, { empty = "Nothing to show yet.", onRow, rowClass, onSort, sort } = {}) {
    const head = h("tr", null, columns.map((c) => {
      const th = h("th", { class: c.sortable ? "sortable" : null, scope: "col" }, c.label);
      if (c.sortable && onSort) {
        if (sort && sort.key === c.key) th.append(sort.desc ? " ↓" : " ↑");
        th.addEventListener("click", () => onSort(c.key));
      }
      return th;
    }));
    const body = rows.length ? rows.map((row, index) => {
      const tr = h("tr", { class: [onRow ? "clickable" : "", rowClass ? rowClass(row) : ""].join(" ").trim() || null },
        columns.map((c) => {
          const value = c.render ? c.render(row, index) : row[c.key];
          return h("td", { class: c.class || null, title: typeof value === "string" && value.length > 40 ? value : null },
            value instanceof Node ? value : value === null || value === undefined ? "—" : String(value));
        }));
      if (onRow) tr.addEventListener("click", (e) => { if (!e.target.closest("button,a,input,select")) onRow(row, index); });
      return tr;
    }) : [h("tr", null, h("td", { colspan: columns.length, class: "empty", text: empty }))];
    clear(node, h("thead", null, head), h("tbody", null, body));
  }

  function dropzone(zone, input, onFile) {
    const pick = () => input.click();
    zone.addEventListener("click", pick);
    zone.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("over"));
    zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("over"); if (e.dataTransfer.files[0]) onFile(e.dataTransfer.files[0]); });
    input.addEventListener("change", () => { if (input.files[0]) onFile(input.files[0]); input.value = ""; });
  }

  function issues(node, report) {
    const list = (report && report.issues) || [];
    if (!list.length) { clear(node); return; }
    clear(node, h("ul", { class: "issues" }, list.map((i) => h("li", { class: i.level, text: i.message }))));
  }

  function download(url) {
    const a = h("a", { href: url, download: "" }); document.body.append(a); a.click(); a.remove();
  }

  // Shell behaviour
  function initShell() {
    const logout = $("#logout");
    if (logout) logout.addEventListener("click", async () => { await api("/api/auth/logout", { method: "POST" }).catch(() => {}); location.href = "/login"; });
    const theme = $("#theme-toggle");
    if (theme) theme.addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      try { localStorage.setItem("fin_theme", next); } catch (e) { /* ignore */ }
      document.dispatchEvent(new CustomEvent("themechange"));
    });
    const menu = $("#menu-toggle");
    if (menu) menu.addEventListener("click", () => $("#sidebar").classList.toggle("open"));
  }
  document.addEventListener("DOMContentLoaded", initShell);

  return { $, $$, h, clear, api, ApiError, toast, errorText, fmt, badge, kpi, table, dropzone, issues, download, cookie };
})();
