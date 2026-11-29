/* Minimal SVG charts (no third-party library, CSP-friendly). */
"use strict";

const Charts = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const s = (tag, attrs = {}) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); return n; };
  const short = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });

  function ticks(min, max, count = 5) {
    if (min === max) { max = min + 1; }
    const step = Math.pow(10, Math.floor(Math.log10((max - min) / count)));
    const nice = [1, 2, 5, 10].map((m) => m * step).find((m) => (max - min) / m <= count) || step * 10;
    const out = [];
    const end = Math.ceil(max / nice) * nice;
    for (let v = Math.floor(min / nice) * nice; v <= end + nice * 0.001; v += nice) out.push(v);
    return out;
  }

  /** Line chart. series: [{key, cls, label}], band: {lower, upper} keys. */
  function line(container, points, series, band) {
    container.replaceChildren();
    if (!points.length) { container.append(Object.assign(document.createElement("p"), { className: "muted", textContent: "No dated records to chart." })); return; }
    const W = Math.max(container.clientWidth || 640, 320), H = 280, P = { l: 52, r: 12, t: 12, b: 28 };
    const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Forecast chart" });
    const values = [];
    points.forEach((p) => { series.forEach((se) => p[se.key] != null && values.push(p[se.key])); if (band && p[band.upper] != null) values.push(p[band.upper], p[band.lower]); });
    const yt = ticks(Math.min(0, ...values), Math.max(...values));
    const y0 = yt[0], y1 = yt[yt.length - 1];
    const x = (i) => P.l + (i / Math.max(points.length - 1, 1)) * (W - P.l - P.r);
    const y = (v) => H - P.b - ((v - y0) / (y1 - y0 || 1)) * (H - P.t - P.b);
    yt.forEach((v) => {
      svg.append(s("line", { class: "grid-line", x1: P.l, x2: W - P.r, y1: y(v), y2: y(v) }));
      const t = s("text", { x: P.l - 8, y: y(v) + 4, "text-anchor": "end" }); t.textContent = short.format(v); svg.append(t);
    });
    const step = Math.max(1, Math.ceil(points.length / 7));
    points.forEach((p, i) => { if (i % step === 0) { const t = s("text", { x: x(i), y: H - 8, "text-anchor": "middle" }); t.textContent = p.date.slice(5); svg.append(t); } });
    if (band) {
      const idx = points.map((p, i) => [p, i]).filter(([p]) => p[band.upper] != null);
      if (idx.length) {
        const d = idx.map(([p, i], k) => `${k ? "L" : "M"}${x(i)},${y(p[band.upper])}`).join("") +
          idx.slice().reverse().map(([p, i]) => `L${x(i)},${y(p[band.lower])}`).join("") + "Z";
        svg.append(s("path", { class: "band", d }));
      }
    }
    series.forEach((se) => {
      let d = "", open = false;
      points.forEach((p, i) => { const v = p[se.key]; if (v == null) { open = false; return; } d += `${open ? "L" : "M"}${x(i)},${y(v)}`; open = true; });
      if (d) svg.append(s("path", { class: se.cls, d }));
    });
    container.append(svg);
    const legend = document.createElement("div"); legend.className = "legend";
    series.forEach((se) => { const span = document.createElement("span"); const i = document.createElement("i"); i.className = "sw-" + se.cls; span.append(i, se.label); legend.append(span); });
    if (band) { const span = document.createElement("span"); const i = document.createElement("i"); i.className = "sw-band"; span.append(i, "95% band"); legend.append(span); }
    container.append(legend);
  }

  /** Histogram of risk scores coloured by tier thresholds. */
  function histogram(container, bins, thresholds) {
    container.replaceChildren();
    const W = Math.max(container.clientWidth || 520, 300), H = 240, P = { l: 40, r: 10, t: 10, b: 28 };
    const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Risk score distribution" });
    const max = Math.max(1, ...bins.map((b) => b.count));
    const yt = ticks(0, max, 4);
    const top = yt[yt.length - 1];
    const bw = (W - P.l - P.r) / bins.length;
    const y = (v) => H - P.b - (v / top) * (H - P.t - P.b);
    yt.forEach((v) => { svg.append(s("line", { class: "grid-line", x1: P.l, x2: W - P.r, y1: y(v), y2: y(v) })); const t = s("text", { x: P.l - 6, y: y(v) + 4, "text-anchor": "end" }); t.textContent = short.format(v); svg.append(t); });
    bins.forEach((b, i) => {
      const mid = (b.from + b.to) / 2;
      const tone = mid >= thresholds.high ? "high" : mid >= thresholds.medium ? "med" : "low";
      const rect = s("rect", { class: `bar-rect ${tone}`, x: P.l + i * bw + 2, y: y(b.count), width: Math.max(bw - 4, 1), height: H - P.b - y(b.count), rx: 2 });
      const title = s("title"); title.textContent = `${Math.round(b.from * 100)}–${Math.round(b.to * 100)}%: ${b.count}`; rect.append(title);
      svg.append(rect);
      const t = s("text", { x: P.l + i * bw + bw / 2, y: H - 8, "text-anchor": "middle" }); t.textContent = `${Math.round(b.from * 100)}%`; svg.append(t);
    });
    container.append(svg);
  }

  return { line, histogram };
})();
