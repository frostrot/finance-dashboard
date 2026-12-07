"use strict";
// API base: same origin when served by the backend; set window.FINBOARD_API (see config.js) to point elsewhere.
const API = (window.FINBOARD_API || "").replace(/\/$/, "");
// ---------------------------------------------------------------- helpers
const $ = (s, r = document) => r.querySelector(s);
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return el;
}
const NS = "http://www.w3.org/2000/svg";
function s(tag, attrs) { const el = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v); return el; }
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

function inr(v, dp) {
  if (v == null || isNaN(v)) return "—";
  const a = Math.abs(v), sg = v < 0 ? "−" : "";
  if (a >= 1e7) return `${sg}₹${(a / 1e7).toFixed(dp ?? 2)} Cr`;
  if (a >= 1e5) return `${sg}₹${(a / 1e5).toFixed(dp ?? 2)} L`;
  if (a >= 1e3) return `${sg}₹${(a / 1e3).toFixed(dp ?? 1)}k`;
  return `${sg}₹${a.toFixed(0)}`;
}
const when = ts => { const d = new Date(ts.length > 10 ? ts : ts + "T00:00:00"), t = new Date();
  const day = d.toDateString() === t.toDateString() ? "today" : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
  return ts.length > 10 && !ts.endsWith("T00:00:00") ? `${day} ${d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false })}` : day; };
const full = v => v == null ? "—" : (v < 0 ? "−" : "") + "₹" + Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 });
const pct = (v, dp = 1) => v == null || isNaN(v) ? "—" : `${(v * 100).toFixed(dp)}%`;
const signed = (v, f = inr) => v == null ? "—" : Math.abs(v) < 0.5 ? f(0) : (v > 0 ? "+" : "") + f(v);
const cls = v => v == null ? "" : v >= 0 ? "up" : "down";
const num = (v, dp = 2) => v == null ? "—" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: dp });

// Asset class -> fixed categorical slot (colour follows the entity, never rank)
const SLOT = { "Mutual Funds": 1, "Stocks": 2, "US Stocks": 3, "Crypto": 4, "Gold": 5, "Gold Scheme": 5, "PPF": 6, "Unlisted": 7, "Cash": 8, "NPS": 6, "EPF": 6, "P2P Lending": 7 };
const color = k => `var(--s${SLOT[k] || 7})`;
const ORDER = Object.keys(SLOT);

// ---------------------------------------------------------------- generic table
function table(cols, rows, opts = {}) {
  let sortKey = opts.sort, dir = opts.dir || -1;
  const wrap = h("div");
  function draw() {
    const rs = [...rows];
    if (sortKey) { const c = cols.find(c => c.key === sortKey); rs.sort((a, b) => { const x = c.sortv ? c.sortv(a) : a[sortKey], y = c.sortv ? c.sortv(b) : b[sortKey]; return (x > y ? 1 : x < y ? -1 : 0) * dir; }); }
    const t = h("table", {},
      h("thead", {}, h("tr", {}, cols.map(c => h("th", { class: (c.num ? "num " : "") + (opts.sortable ? "sortable" : ""),
        onclick: opts.sortable ? () => { dir = sortKey === c.key ? -dir : -1; sortKey = c.key; draw(); } : null },
        c.label + (sortKey === c.key && opts.sortable ? (dir < 0 ? " ↓" : " ↑") : ""))))),
      h("tbody", {}, rs.map(r => h("tr", {}, cols.map(c => { const v = c.fmt ? c.fmt(r) : r[c.key]; return h("td", { class: (c.num ? "num " : "") + (c.cls ? c.cls(r) : "") }, v); })))));
    wrap.replaceChildren(t);
  }
  draw();
  if (!rows.length) wrap.replaceChildren(h("div", { class: "empty" }, opts.empty || "Nothing yet."));
  return wrap;
}

// chart card with a table-view twin
function withTable(chartEl, tableEl) {
  const box = h("div");
  const tv = h("div", { class: "tablewrap", hidden: true }, tableEl);
  const btn = h("button", { class: "linkbtn", onclick: () => { tv.hidden = !tv.hidden; chartEl.hidden = !tv.hidden; btn.textContent = tv.hidden ? "Show as table" : "Show as chart"; } }, "Show as table");
  box.append(chartEl, tv, h("div", { style: "margin-top:8px" }, btn));
  return box;
}

// ---------------------------------------------------------------- tooltip
function tipFor(container) {
  const tip = h("div", { class: "ttip" });
  container.append(tip);
  return {
    show(x, y, title, rows) {
      tip.replaceChildren(h("div", { class: "t" }, title), ...rows.map(r =>
        h("div", { class: "r" }, h("span", {}, r.color ? h("i", { style: `background:${r.color}` }) : null, r.label), h("b", {}, r.value))));
      tip.style.display = "block";
      const cw = container.clientWidth, tw = tip.offsetWidth;
      tip.style.left = Math.min(Math.max(0, x + 14), cw - tw) + "px";
      tip.style.top = Math.max(0, y - 10) + "px";
    },
    hide() { tip.style.display = "none"; }
  };
}

function niceTicks(max, n = 4) {
  if (max <= 0) return [0];
  const raw = max / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  const out = []; for (let v = 0; v <= max + step * 0.001; v += step) out.push(v);
  if (out[out.length - 1] < max) out.push(out[out.length - 1] + step);
  return out;
}

// ---------------------------------------------------------------- stacked area + line
function stackedArea(rows, keys, line, height = 300) {
  const el = h("div", { class: "chart" });
  const W = 800, H = height, m = { l: 56, r: 14, t: 8, b: 26 };
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Net worth over time, stacked by asset class" });
  const n = rows.length;
  if (n < 2) { el.append(h("div", { class: "empty" }, "Not enough history yet.")); return el; }
  const tot = r => keys.reduce((a, k) => a + (r.classes[k] || 0), 0);
  const maxV = Math.max(...rows.map(r => Math.max(tot(r), line ? r[line] || 0 : 0)));
  const ticks = niceTicks(maxV);
  const top = ticks[ticks.length - 1];
  const t0 = new Date(rows[0].date).getTime(), t1 = new Date(rows[n - 1].date).getTime();
  const X = d => m.l + (new Date(d).getTime() - t0) / Math.max(1, t1 - t0) * (W - m.l - m.r);
  const Y = v => H - m.b - v / top * (H - m.t - m.b);
  for (const t of ticks) {
    svg.append(s("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), stroke: t === 0 ? css("--axis") : css("--grid"), "stroke-width": 1 }));
    const tx = s("text", { x: m.l - 8, y: Y(t) + 4, "text-anchor": "end" }); tx.textContent = inr(t, 1); svg.append(tx);
  }
  // x ticks: years
  const y0 = new Date(rows[0].date).getFullYear(), y1 = new Date(rows[n - 1].date).getFullYear();
  const span = (t1 - t0) / 864e5;
  if (span > 500) for (let y = y0 + 1; y <= y1; y++) { const tx = s("text", { x: X(`${y}-01-01`), y: H - 6, "text-anchor": "middle" }); tx.textContent = y; svg.append(tx); }
  else { for (let i = 0; i < n; i += Math.ceil(n / 6)) { const tx = s("text", { x: X(rows[i].date), y: H - 6, "text-anchor": "middle" }); tx.textContent = new Date(rows[i].date).toLocaleDateString("en-IN", { month: "short", year: "2-digit" }); svg.append(tx); } }
  // stacked bands, bottom->top in fixed order
  const base = rows.map(() => 0);
  keys.forEach(k => {
    const upper = rows.map((r, i) => base[i] + (r.classes[k] || 0));
    let d = rows.map((r, i) => `${i ? "L" : "M"}${X(r.date).toFixed(1)},${Y(upper[i]).toFixed(1)}`).join("");
    for (let i = n - 1; i >= 0; i--) d += `L${X(rows[i].date).toFixed(1)},${Y(base[i]).toFixed(1)}`;
    svg.append(s("path", { d: d + "Z", fill: color(k), "fill-opacity": 0.85, stroke: css("--surface"), "stroke-width": 1 }));
    upper.forEach((v, i) => base[i] = v);
  });
  if (line) {
    const d = rows.map((r, i) => `${i ? "L" : "M"}${X(r.date).toFixed(1)},${Y(r[line] || 0).toFixed(1)}`).join("");
    svg.append(s("path", { d, fill: "none", stroke: css("--surface"), "stroke-width": 4, "stroke-linejoin": "round" }));
    svg.append(s("path", { d, fill: "none", stroke: css("--ink"), "stroke-width": 2, "stroke-linejoin": "round" }));
  }
  // endpoint direct label (total)
  const last = rows[n - 1];
  const lt = s("text", { x: W - m.r, y: Y(tot(last)) - 8, "text-anchor": "end", style: `fill:${css("--ink")};font-weight:600;font-size:12px` }); lt.textContent = inr(tot(last)); svg.append(lt);
  // crosshair
  const cross = s("line", { y1: m.t, y2: H - m.b, stroke: css("--ink-2"), "stroke-width": 1, visibility: "hidden" });
  svg.append(cross);
  const hit = s("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent", tabindex: 0 });
  svg.append(hit);
  el.append(svg);
  const tip = tipFor(el);
  let fi = n - 1;
  const showAt = i => {
    const r = rows[i]; const px = X(r.date);
    cross.setAttribute("x1", px); cross.setAttribute("x2", px); cross.setAttribute("visibility", "visible");
    const scale = el.clientWidth / W;
    const items = [...keys].reverse().filter(k => r.classes[k]).map(k => ({ label: k, value: inr(r.classes[k]), color: color(k) }));
    items.unshift({ label: "Total", value: inr(tot(r)) });
    if (line) items.push({ label: "Invested", value: inr(r[line]), color: css("--ink") });
    tip.show(px * scale, 10, new Date(r.date).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }), items);
  };
  hit.addEventListener("pointermove", e => {
    const b = svg.getBoundingClientRect(); const x = (e.clientX - b.left) / b.width * W;
    let best = 0, bd = 1e9; rows.forEach((r, i) => { const d = Math.abs(X(r.date) - x); if (d < bd) { bd = d; best = i; } });
    fi = best; showAt(best);
  });
  hit.addEventListener("pointerleave", () => { tip.hide(); cross.setAttribute("visibility", "hidden"); });
  hit.addEventListener("focus", () => showAt(fi));
  hit.addEventListener("blur", () => { tip.hide(); cross.setAttribute("visibility", "hidden"); });
  hit.addEventListener("keydown", e => { if (e.key === "ArrowLeft") fi = Math.max(0, fi - 1); else if (e.key === "ArrowRight") fi = Math.min(n - 1, fi + 1); else return; e.preventDefault(); showAt(fi); });
  return el;
}

// ---------------------------------------------------------------- grouped bars
function groupedBars(cats, series, height = 260, fmt = inr) {
  const el = h("div", { class: "chart" });
  const W = 800, H = height, m = { l: 56, r: 10, t: 8, b: 26 };
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
  const maxV = Math.max(1, ...series.flatMap(sr => sr.values));
  const ticks = niceTicks(maxV), top = ticks[ticks.length - 1];
  const Y = v => H - m.b - Math.max(0, v) / top * (H - m.t - m.b);
  for (const t of ticks) {
    svg.append(s("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), stroke: t === 0 ? css("--axis") : css("--grid") }));
    const tx = s("text", { x: m.l - 8, y: Y(t) + 4, "text-anchor": "end" }); tx.textContent = fmt(t); svg.append(tx);
  }
  const band = (W - m.l - m.r) / cats.length, gap = 2;
  const bw = Math.min(22, (band * 0.7 - gap * (series.length - 1)) / series.length);
  const tip = tipFor(el);
  cats.forEach((c, i) => {
    const gx = m.l + i * band + (band - (bw * series.length + gap * (series.length - 1))) / 2;
    series.forEach((sr, j) => {
      const v = sr.values[i] || 0, x = gx + j * (bw + gap), y = Y(v), hgt = H - m.b - y;
      if (hgt > 0.5) {
        const r = Math.min(4, bw / 2, hgt);
        svg.append(s("path", { d: `M${x},${H - m.b}V${y + r}Q${x},${y} ${x + r},${y}H${x + bw - r}Q${x + bw},${y} ${x + bw},${y + r}V${H - m.b}Z`, fill: sr.color, "pointer-events": "none" }));
      }
    });
    const hit = s("rect", { x: m.l + i * band, y: m.t, width: band, height: H - m.t - m.b, fill: "transparent", tabindex: 0 });
    const show = () => { const sc = el.clientWidth / W; hit.setAttribute("fill", css("--grid")); hit.setAttribute("fill-opacity", ".35");
      tip.show((m.l + (i + 0.5) * band) * sc, 10, c.label, series.map(sr => ({ label: sr.label, value: fmt(sr.values[i]), color: sr.color }))); };
    const hide = () => { hit.setAttribute("fill", "transparent"); tip.hide(); };
    hit.addEventListener("pointerenter", show); hit.addEventListener("focus", show);
    hit.addEventListener("pointerleave", hide); hit.addEventListener("blur", hide);
    svg.insertBefore(hit, svg.firstChild.nextSibling);
    if (cats.length <= 12 || i % Math.ceil(cats.length / 9) === 0) { const tx = s("text", { x: m.l + (i + 0.5) * band, y: H - 6, "text-anchor": "middle" }); tx.textContent = c.short; svg.append(tx); }
  });
  el.append(svg);
  return el;
}

// ---------------------------------------------------------------- simple line (single series)
function lineChart(points, height = 260, fmt = v => pct(v, 0)) {
  const el = h("div", { class: "chart" });
  const W = 400, H = height, m = { l: 40, r: 10, t: 10, b: 26 };
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
  const vals = points.map(p => p.v).filter(v => v != null);
  if (vals.length < 2) { el.append(h("div", { class: "empty" }, "Needs at least two months of income data.")); return el; }
  const lo = Math.min(0, ...vals), hi = Math.max(0.5, ...vals);
  const Y = v => H - m.b - (v - lo) / (hi - lo) * (H - m.t - m.b);
  const X = i => m.l + i / Math.max(1, points.length - 1) * (W - m.l - m.r);
  [lo, 0, hi / 2, hi].filter((v, i, a) => a.indexOf(v) === i).forEach(t => {
    svg.append(s("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), stroke: t === 0 ? css("--axis") : css("--grid") }));
    const tx = s("text", { x: m.l - 6, y: Y(t) + 4, "text-anchor": "end" }); tx.textContent = fmt(t); svg.append(tx);
  });
  let d = "", pen = false;
  points.forEach((p, i) => { if (p.v == null) { pen = false; return; } d += `${pen ? "L" : "M"}${X(i)},${Y(p.v)}`; pen = true; });
  svg.append(s("path", { d, fill: "none", stroke: css("--s1"), "stroke-width": 2, "stroke-linejoin": "round" }));
  points.forEach((p, i) => { if (i % Math.ceil(points.length / 6) === 0) { const tx = s("text", { x: X(i), y: H - 6, "text-anchor": "middle" }); tx.textContent = p.short; svg.append(tx); } });
  const dot = s("circle", { r: 4, fill: css("--s1"), stroke: css("--surface"), "stroke-width": 2, visibility: "hidden" });
  svg.append(dot);
  const hit = s("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" }); svg.append(hit);
  el.append(svg);
  const tip = tipFor(el);
  hit.addEventListener("pointermove", e => {
    const b = svg.getBoundingClientRect(); const x = (e.clientX - b.left) / b.width * W;
    const i = Math.max(0, Math.min(points.length - 1, Math.round((x - m.l) / (W - m.l - m.r) * (points.length - 1))));
    const p = points[i]; if (p.v == null) return;
    dot.setAttribute("cx", X(i)); dot.setAttribute("cy", Y(p.v)); dot.setAttribute("visibility", "visible");
    tip.show(X(i) * el.clientWidth / W, 10, p.label, [{ label: "Savings rate", value: fmt(p.v), color: css("--s1") }]);
  });
  hit.addEventListener("pointerleave", () => { tip.hide(); dot.setAttribute("visibility", "hidden"); });
  return el;
}

// ---------------------------------------------------------------- horizontal bar rows
function barRows(items, { fmt = inr, colorOf, max } = {}) {
  const M = max || Math.max(1, ...items.map(i => Math.max(i.value, i.target || 0)));
  if (!items.length) return h("div", { class: "empty" }, "Nothing yet.");
  return h("div", { class: "rows" }, items.map(i => h("div", { class: "brow" + (i.over ? " over" : ""), title: i.title || "" },
    h("div", { class: "lab" }, colorOf ? h("span", { class: "sw", style: `background:${colorOf(i)}` }) : null, i.label),
    h("div", { class: "track" },
      h("div", { class: "bar", style: `width:${(i.value / M * 100).toFixed(2)}%;${colorOf && !i.over ? `background:${colorOf(i)}` : ""}` }),
      i.target != null ? h("div", { class: "tick", style: `left:calc(${(i.target / M * 100).toFixed(2)}% - 1px)` }) : null),
    h("div", { class: "val" }, i.valLabel || fmt(i.value)))));
}

// donut: share of each class, centre shows the biggest (used by the Midnight theme)
function donut(items) {
  const R = 52, C = 2 * Math.PI * R, svg = s("svg", { viewBox: "0 0 140 140", role: "img", "aria-label": "Allocation", style: "width:100%;max-width:190px;display:block;margin:0 auto" });
  svg.append(s("circle", { cx: 70, cy: 70, r: R, fill: "none", stroke: "var(--grid)", "stroke-width": 16 }));
  let off = 0; const tot = items.reduce((a, i) => a + Math.max(i.value, 0), 0) || 1;
  for (const i of items) { const len = Math.max(i.value, 0) / tot * C;
    const c = s("circle", { cx: 70, cy: 70, r: R, fill: "none", stroke: color(i.label), "stroke-width": 16, "stroke-dasharray": `${Math.max(len - 2, 0)} ${C}`, "stroke-dashoffset": -off, transform: "rotate(-90 70 70)" });
    c.append(s("title", {})); c.firstChild.textContent = `${i.label}: ${pct(i.value / tot, 0)} · ${inr(i.amount)}`; svg.append(c); off += len; }
  const top = [...items].sort((a, b) => b.value - a.value)[0];
  const t1 = s("text", { x: 70, y: 70, "text-anchor": "middle", "font-size": 22, "font-weight": 600, fill: "var(--ink)" }); t1.textContent = top ? pct(top.value / tot, 0) : "—";
  const t2 = s("text", { x: 70, y: 88, "text-anchor": "middle", "font-size": 9.5, fill: "var(--ink-2)" }); t2.textContent = top ? top.label : "";
  svg.append(t1, t2);
  return h("div", {}, svg, h("div", { class: "comp-legend", style: "justify-content:center" }, items.map(i => h("span", {}, h("i", { style: `background:${color(i.label)}` }), i.label, " ", h("b", {}, pct(i.value / tot, 0))))));
}

// ---------------------------------------------------------------- net worth header: sparkline + composition
function sparkline(rows, key = "value") {
  const W = 400, H = 84, pad = 6;
  const el = h("figure", { class: "spark", id: "spark", "aria-label": "Investments over the last 90 days" });
  if (rows.length < 2) { el.append(h("div", { class: "empty", style: "padding:20px 0" }, "Not enough history yet.")); return el; }
  const t0 = new Date(rows[0].date).getTime(), t1 = new Date(rows.at(-1).date).getTime();
  const vs = rows.map(r => r[key] || 0), lo = Math.min(...vs), hi = Math.max(...vs), span = Math.max(1, hi - lo);
  const X = d => pad + (new Date(d).getTime() - t0) / Math.max(1, t1 - t0) * (W - 2 * pad);
  const Y = v => H - pad - (v - lo) / span * (H - 2 * pad);
  const line = rows.map((r, i) => `${i ? "L" : "M"}${X(r.date).toFixed(1)},${Y(r[key] || 0).toFixed(1)}`).join("");
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img" });
  svg.append(s("path", { d: `${line}L${X(rows.at(-1).date)},${H}L${X(rows[0].date)},${H}Z`, fill: css("--accent"), "fill-opacity": 0.12 }));
  svg.append(s("path", { d: line, fill: "none", stroke: css("--accent"), "stroke-width": 2, "stroke-linejoin": "round", "vector-effect": "non-scaling-stroke" }));
  el.append(svg, h("figcaption", {}, h("span", {}, "Investments · " + new Date(rows[0].date).toLocaleDateString("en-IN", { day: "numeric", month: "short" })), h("span", {}, "today " + inr(vs.at(-1)))));
  return el;
}

function composition(p, { cash = true } = {}) {
  // what net worth is made of: cash + each investment class, with card dues as the one deduction
  const parts = [...(cash && p.cash > 0 ? [{ label: "Cash", value: p.cash, color: "var(--s8)" }] : []),
    ...[...p.classes].filter(c => c.value > 0).sort((a, b) => ORDER.indexOf(a.class) - ORDER.indexOf(b.class)).map(c => ({ label: c.class, value: c.value, color: color(c.class) }))];
  const total = parts.reduce((a, x) => a + x.value, 0) || 1;
  const bar = h("div", { class: "comp", role: "img", "aria-label": "Net worth composition: " + parts.map(x => `${x.label} ${pct(x.value / total, 0)}`).join(", ") },
    parts.map(x => h("div", { style: `flex:${x.value};background:${x.color}`, title: `${x.label} ${inr(x.value)} (${pct(x.value / total, 0)})` })));
  const legend = h("div", { class: "comp-legend" }, parts.map(x => h("span", {}, h("i", { style: `background:${x.color}` }), x.label, " ", h("b", {}, inr(x.value)), ` ${pct(x.value / total, 0)}`)),
    cash && p.card_due ? h("span", { class: "neg" }, "less card dues ", h("b", {}, inr(p.card_due))) : null);
  return [bar, legend];
}

// ---------------------------------------------------------------- data quality: how far each number can be trusted
const ageDays = ts => ts ? (Date.now() - new Date(ts.length > 10 ? ts : ts + "T00:00:00").getTime()) / 864e5 : Infinity;
function dataQuality(d) {
  const p = d.portfolio, cf = d.cashflow, hl = d.health, out = [];
  const add = (status, label, detail, hint) => out.push({ status, label, detail, hint });
  for (const a of hl.expected_accounts || []) {
    const days = ageDays(a.last_ts);
    if (!a.txns) add("bad", a.label, "no data", "No transaction from this account has ever been read. Add its e-statement or turn on its alerts.");
    else add(days <= 3 ? "ok" : days <= 14 ? "warn" : "bad", a.label, days < 1 ? "today" : `${Math.floor(days)}d ago`, `Latest transaction ${(a.last_ts || "").slice(0, 10)} · ${a.txns} read`);
  }
  const cards = cf.accounts.filter(a => a.account_type === "card" && !a.stale);
  if (cards.length) { const last = Math.min(...cards.map(a => ageDays(a.ts))); add(last <= 7 ? "ok" : "warn", "Credit cards", `${cards.length} active · ${last < 1 ? "today" : Math.floor(last) + "d ago"}`, cards.map(c => c.account).join(", ")); }
  const sms = hl.sms_messages ?? (hl.coverage || []).filter(c => c.channel === "sms").reduce((a, c) => a + c.messages, 0);
  add(sms ? "ok" : "bad", "SMS", sms ? `${num(sms, 0)} texts` : "not reading", sms ? "Bank and card texts read from Messages" : "Turn on Text Message Forwarding and give the dashboard's Python Full Disk Access (README step 6)");
  const mAge = hl.gmail_last_sync ? (Date.now() - new Date(hl.gmail_last_sync)) / 6e4 : Infinity;
  add(!hl.gmail_configured ? "bad" : mAge < 30 ? "ok" : mAge < 180 ? "warn" : "bad", "Email sync", !hl.gmail_configured ? "not connected" : mAge < 1 ? "just now" : mAge < 90 ? `${Math.round(mAge)} min ago` : `${Math.round(mAge / 60)} h ago`);
  const held = k => p.classes.some(c => c.class === k && c.value > 0);
  const kinds = new Set((hl.documents || []).map(x => x.kind));
  if (held("Mutual Funds")) add(kinds.has("cas_mf") ? "ok" : "warn", "Mutual funds", kinds.has("cas_mf") ? "CAS verified" : "no CAS yet", "Request a detailed CAMS + KFintech CAS (README step 7): it is the record of every unit you own");
  if (held("Stocks")) { const rc = hl.reconciliation, rows = rc && rc.rows || []; const bad = rows.filter(r => !r.ok).length;
    add(rows.length && !bad ? "ok" : "warn", "Indian stocks", rows.length ? (bad ? `${bad} mismatch${bad > 1 ? "es" : ""}` : "matches depository") : "no depository CAS", "Checked against the NSDL/CDSL statement"); }
  if (held("US Stocks")) add("warn", "US stocks", "order emails only", "Built from INDmoney buy/sell emails. Nothing independent to verify it against yet");
  if (hl.failed_documents) add("warn", "Documents", `${num(hl.failed_documents, 0)} won't open`, "PDFs whose password finboard could not work out. See Pipeline");
  if (hl.unparsed_count) add("info", "Not understood", `${num(hl.unparsed_count, 0)} messages`, "Emails and texts from finance senders that no parser reads. Most are marketing. See Pipeline");
  add(hl.latest_price_date === new Date().toISOString().slice(0, 10) ? "ok" : "warn", "Prices", hl.latest_price_date || "—");
  return out;
}
function renderDQ(d) {
  const items = dataQuality(d), scored = items.filter(i => i.status !== "info"), ok = scored.filter(i => i.status === "ok").length;
  const ICON = { ok: "✓", warn: "!", bad: "✕", info: "i" };
  const bad = scored.length - ok;
  $("#dq").replaceChildren(fold("dq", [h("span", { class: "badge " + (bad ? "info" : "ok") }, `${ok}/${scored.length}`), h("span", { class: "ft" }, "Data quality"),
    h("span", { class: "fs" }, bad ? `${bad} source${bad > 1 ? "s" : ""} need${bad > 1 ? "" : "s"} attention` : "all sources verified")],
    h("div", { class: "dq-chips" }, items.map(i => h("button", { class: "dq-chip " + i.status, title: i.hint || "", "aria-label": `${i.label}: ${i.detail}. ${i.hint || ""}`,
      onclick: () => document.querySelector('#tabs [data-tab="health"]').click() },
      h("span", { class: "ic", "aria-hidden": "true" }, ICON[i.status]), h("span", {}, i.label), i.detail ? h("span", { class: "d" }, i.detail) : null)))));
}

// ---------------------------------------------------------------- monthly cash flow: income up, spending + investing down
function cashflowBars(rows, height = 300, flows = {}) {
  const el = h("div", { class: "chart" });
  if (!rows.length) { el.append(h("div", { class: "empty" }, "No monthly data yet.")); return el; }
  const W = 800, H = height, m = { l: 56, r: 10, t: 12, b: 28 };
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Monthly income, spending and investing" });
  const pos = Math.max(1, ...rows.map(r => r.income)), neg = Math.max(1, ...rows.map(r => r.spend + Math.max(0, r.invested)));
  const step = niceTicks(Math.max(pos, neg), 3)[1] || 1;
  const up = Math.ceil(pos / step) * step, dn = Math.ceil(neg / step) * step;
  const unit = (H - m.t - m.b) / (up + dn), Y = v => m.t + (up - v) * unit;
  const ticks = []; for (let v = -dn; v <= up + 1e-6; v += step) ticks.push(v);
  for (const t of ticks) {
    svg.append(s("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), stroke: t === 0 ? css("--axis") : css("--grid"), "stroke-width": t === 0 ? 1.5 : 1 }));
    const tx = s("text", { x: m.l - 8, y: Y(t) + 4, "text-anchor": "end" });
    tx.textContent = t === 0 ? "0" : inr(Math.abs(t), 2).replace(/(\.\d*?)0+(?= |$|k)/, "$1").replace(/\.(?= |$|k)/, ""); svg.append(tx);   // ₹2.50 L -> ₹2.5 L
  }
  const band = (W - m.l - m.r) / rows.length, bw = Math.min(34, band * 0.62), tip = tipFor(el);
  const nowM = new Date().toISOString().slice(0, 7);
  rows.forEach((r, i) => {
    const cx = m.l + (i + 0.5) * band, x = cx - bw / 2, partial = r.month === nowM, g = s("g", { class: partial ? "partial" : "" });
    const rect = (y0, y1, fill, round) => { const y = Math.min(y0, y1), hgt = Math.abs(y1 - y0); if (hgt < 0.5) return;
      const rr = Math.min(4, bw / 2, hgt); const top = round === "top";
      g.append(s("path", { class: "swatch", fill, "pointer-events": "none", d: top
        ? `M${x},${y + hgt}V${y + rr}Q${x},${y} ${x + rr},${y}H${x + bw - rr}Q${x + bw},${y} ${x + bw},${y + rr}V${y + hgt}Z`
        : round === "bottom" ? `M${x},${y}H${x + bw}V${y + hgt - rr}Q${x + bw},${y + hgt} ${x + bw - rr},${y + hgt}H${x + rr}Q${x},${y + hgt} ${x},${y + hgt - rr}Z`
        : `M${x},${y}H${x + bw}V${y + hgt}H${x}Z` })); };
    const inv = Math.max(0, r.invested), sp = r.spend;
    rect(Y(0), Y(r.income), "var(--s3)", "top");                              // income, above the line
    rect(Y(0), Y(-sp), "var(--s2)", inv ? "" : "bottom");                     // spending, first below
    rect(Y(-sp), Y(-sp - inv), "var(--s1)", "bottom");                        // investing, stacked under it
    const saved = r.income - r.spend;
    g.append(s("path", { class: "net", d: `M${cx},${Y(saved) - 6}L${cx + 6},${Y(saved)}L${cx},${Y(saved) + 6}L${cx - 6},${Y(saved)}Z`, "pointer-events": "none" }));
    svg.append(g);
    const hit = s("rect", { x: m.l + i * band, y: m.t, width: band, height: H - m.t - m.b, fill: "transparent", tabindex: 0 });
    const label = new Date(r.month + "-01").toLocaleDateString("en-IN", { month: "long", year: "numeric" }) + (partial ? " (so far)" : "");
    const show = () => { hit.setAttribute("fill", css("--grid")); hit.setAttribute("fill-opacity", ".35");
      tip.show(cx * el.clientWidth / W, 6, label, [
        { label: "Income", value: inr(r.income), color: css("--s3") }, { label: "Spending", value: inr(r.spend), color: css("--s2") },
        { label: "Invested", value: inr(inv), color: css("--s1") }, { label: "Saved", value: signed(saved), color: css("--ink") },
        { label: "Savings rate", value: r.income ? pct(saved / r.income, 0) : "—" },
        ...(flows[r.month] && flows[r.month].moved_out ? [{ label: "Moved between own accounts (not counted)", value: inr(flows[r.month].moved_out) }] : []),
        ...(flows[r.month] && flows[r.month].card_bills ? [{ label: "Card bills paid (not counted)", value: inr(flows[r.month].card_bills) }] : [])]); };
    const hide = () => { hit.setAttribute("fill", "transparent"); tip.hide(); };
    hit.addEventListener("pointerenter", show); hit.addEventListener("focus", show); hit.addEventListener("pointerleave", hide); hit.addEventListener("blur", hide);
    svg.append(hit);
    const tx = s("text", { x: cx, y: H - 8, "text-anchor": "middle", class: "mlabel" + (partial ? " cur" : "") });
    tx.textContent = new Date(r.month + "-01").toLocaleDateString("en-IN", { month: "short" }) + (r.month.endsWith("-01") || i === 0 ? " ’" + r.month.slice(2, 4) : ""); svg.append(tx);
  });
  el.append(svg);
  return el;
}

// ---------------------------------------------------------------- sense checks: numbers that do not add up, explained
// collapsible block; open/closed is remembered per key
function fold(key, summary, body) {
  const d = h("details", { class: "fold" }, h("summary", {}, summary, h("span", { class: "chev", "aria-hidden": "true" }, "›")), h("div", { class: "foldbody" }, body));
  d.open = store.get("fold:" + key, false);
  d.addEventListener("toggle", () => store.set("fold:" + key, d.open));
  return d;
}
function chk(c) {
  const hasBody = (c.evidence && c.evidence.length) || c.hint;
  const head = [h("span", { class: "ic", "aria-hidden": "true" }, c.level === "info" ? "i" : "!"),
    h("div", {}, h("div", { class: "t" }, c.title), h("div", { class: "w" }, c.why)), hasBody ? h("span", { class: "more" }) : null];
  if (!hasBody) return h("div", { class: "chk " + c.level }, h("div", { class: "sum" }, head));
  return h("details", { class: "chk " + c.level }, h("summary", {}, head), h("div", { class: "body" },
    c.evidence && c.evidence.length ? h("div", { class: "ev" }, c.evidence.map(e => h("div", {}, h("span", {}, e.label, e.sub ? h("small", {}, e.sub) : null), h("b", {}, typeof e.value === "number" ? full(e.value) : e.value)))) : null,
    c.hint ? h("div", { class: "hint" }, c.hint) : null));
}
function renderSense(d) {
  const all = d.sense || [], hot = all.filter(c => c.level !== "info");
  $("#attn").classList.add("attn");
  $("#attn").replaceChildren(...(hot.length ? [fold("attn", [h("span", { class: "badge warn" }, hot.length), h("span", { class: "ft" }, "Needs your attention"),
    h("span", { class: "fs" }, hot[0].title)], hot.slice(0, 4).map(chk))] : []));
  for (const [id, tab] of [["#cfsense", "cash"], ["#invsense", "invest"], ["#hsense", "health"]]) {
    const el = $(id); el.classList.add("attn");
    el.replaceChildren(...all.filter(c => c.tab === tab).map(chk));
  }
}

// ---------------------------------------------------------------- where the money went: one month, every movement
let XM = null;
function renderExplain(d) {
  const cf = d.cashflow, fl = Object.fromEntries((d.flows || []).map(f => [f.month, f]));
  const months = cf.series.filter(x => x.income || x.spend || x.invested).slice(-8).map(x => x.month);
  if (!months.length) { $("#explain").replaceChildren(h("div", { class: "empty" }, "No transactions yet.")); return; }
  if (!months.includes(XM)) {          // open on the latest month that is mostly over: the first days of a month tell you little
    const cur = new Date().toISOString().slice(0, 7);
    XM = months.at(-1) === cur && new Date().getDate() < 10 && months.length > 1 ? months.at(-2) : months.at(-1);
  }
  $("#xmonths").replaceChildren(...months.map(m => h("button", { class: "chip", "aria-pressed": XM === m ? "true" : "false", onclick: () => { XM = m; renderExplain(d); } },
    new Date(m + "-01").toLocaleDateString("en-IN", { month: "short", year: m.endsWith("-01") ? "2-digit" : undefined }))));
  const sr = cf.series.find(x => x.month === XM) || {}, f = fl[XM] || {};
  const income = sr.income || 0, spent = sr.spend || 0, invested = f.invested || 0, left = income - spent - invested;
  const partial = XM === new Date().toISOString().slice(0, 7);
  const rows = [
    { l: "Money in", sub: `${f.income_n || 0} credit${f.income_n === 1 ? "" : "s"}: salary and anything else that arrived`, v: income, c: "var(--s3)" },
    { l: "Spent", sub: "purchases and payments, after refunds", v: -spent, c: "var(--s2)" },
    { l: "Sent to investing", sub: `${f.invested_n || 0} payment${f.invested_n === 1 ? "" : "s"} to brokers, funds and schemes`, v: -invested, c: "var(--s1)" },
    { l: partial ? "Left so far this month" : "Left in your accounts", v: left, c: left >= 0 ? "var(--good)" : "var(--crit)", total: true },
    { sep: "Not counted, on purpose" },
    { l: "Moved between your own accounts", sub: "one account to another: not income, not spending", v: f.moved_out || 0, excl: true },
    { l: "Credit card bills paid", sub: "the purchases are already in Spent, so the bill is not counted again", v: f.card_bills || 0, excl: true },
  ].filter(r => r.sep || r.total || Math.abs(r.v) > 0);
  const M = Math.max(1, ...rows.filter(r => !r.sep).map(r => Math.abs(r.v)));
  $("#explain").replaceChildren(h("div", { class: "xrows" }, rows.map(r => r.sep ? h("div", { class: "xsep" }, r.sep) :
    h("div", { class: "xrow" + (r.excl ? " excl" : "") + (r.total ? " total" : "") },
      h("div", { class: "xl" }, r.l, r.sub ? h("small", {}, r.sub) : null),
      h("div", { class: "xtrack" }, h("div", { class: "xbar", style: `width:${(Math.abs(r.v) / M * 100).toFixed(1)}%;${r.excl ? "" : `background:${r.c}`}` })),
      h("div", { class: "xv" }, (r.v < 0 ? "−" : r.excl || r.total && r.v < 0 ? "" : "") + full(Math.abs(r.v)).replace("−", ""))))));
}

// ---------------------------------------------------------------- do next: the data-quality gaps, worst first
function renderNext(d) {
  const rank = { bad: 0, warn: 1 };
  const todo = dataQuality(d).filter(i => rank[i.status] !== undefined).sort((a, b) => rank[a.status] - rank[b.status]);
  $("#nextsteps").replaceChildren(todo.length ? h("div", { class: "todo" }, todo.map((i, k) => h("div", {},
    h("span", { class: "n " + i.status }, k + 1), h("div", {}, h("b", {}, i.label), h("span", { class: "muted" }, " · " + i.detail), i.hint ? h("p", {}, i.hint) : null))))
    : h("div", { class: "empty" }, "Everything is verified. Nothing to do."));
}

// ---------------------------------------------------------------- render
const store = { get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} } };
let GR = store.get("range", "12");                       // one global range: months, or "all"
const grMonths = () => GR === "all" ? 120 : +GR;
let DATA = null, CLSF = "All", unbilled = 0, HQ = "", TXA = "All", TXC = "All";

function render() {
  const d = DATA, p = d.portfolio, cf = d.cashflow, hl = d.health;
  // status
  const age = (Date.now() - new Date(d.generated).getTime()) / 60000;
  $("#status").textContent = `Updated ${new Date(d.generated).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })} · prices ${hl.latest_price_date || "—"}` + (hl.gmail_last_sync ? ` · mail ${new Date(hl.gmail_last_sync).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}` : " · mail not connected");
  $("#dot").classList.toggle("stale", !hl.gmail_configured || hl.failures.some(f => (Date.now() - new Date(f.finished)) < 36e5));

  // hero
  $("#nw").textContent = inr(p.net_worth);
  // last 30 days: how much of the change is new money and how much is the market
  const ago = new Date(Date.now() - 30 * 864e5).toISOString().slice(0, 10);
  const base = [...d.history].reverse().find(r => r.date <= ago && r.invested != null);
  if (base) {
    const dv = p.investments - base.value, added = p.invested - base.invested, mkt = dv - added;
    $("#nwday").replaceChildren(h("span", { class: cls(dv) }, `${signed(dv)} in 30 days`),
      h("span", { class: "muted" }, ` · ${inr(added)} added, `), h("span", { class: cls(mkt) }, `${signed(mkt)} market`));
  } else $("#nwday").replaceChildren(h("span", { class: cls(p.day_change) }, `${signed(p.day_change)} today`));
  $("#nwsplit").replaceChildren(`${signed(p.day_change)} today · total gain ${signed(p.gain)} (${pct(p.gain_pct)}) · investments ${inr(p.investments)} · cash ${inr(p.cash)}`);
  const cut90 = new Date(Date.now() - 90 * 864e5).toISOString().slice(0, 10);
  $("#spark").replaceWith(sparkline(d.history.filter(r => r.date >= cut90)));
  $("#comp").replaceChildren(...composition(p));
  renderDQ(d);
  renderSense(d);
  const hot = (d.sense || []).filter(c => c.level !== "info"), sa = $("#sidealert");
  sa.hidden = !hot.length;
  sa.replaceChildren(h("b", {}, `${hot.length} to review`), "numbers that may not be right");
  sa.onclick = () => { document.querySelector('#tabs [data-tab="overview"]').click(); $("#attn").scrollIntoView({ behavior: "smooth", block: "start" }); };
  renderExplain(d);
  renderNext(d);
  // monthly cash flow (income / spending / investing)
  const cfs = cf.series.filter(x => x.income || x.spend || x.invested).slice(-grMonths());
  const cfT = table([{ key: "month", label: "Month" }, { key: "income", label: "Income", num: true, fmt: r => full(r.income) }, { key: "spend", label: "Spending", num: true, fmt: r => full(r.spend) },
    { key: "invested", label: "Invested", num: true, fmt: r => full(r.invested) }, { key: "savings", label: "Saved", num: true, fmt: r => signed(r.savings, full), cls: r => cls(r.savings) },
    { key: "savings_rate", label: "Rate", num: true, fmt: r => pct(r.savings_rate, 0) }], [...cfs].reverse());
  $("#cfmonthly").replaceChildren(h("div", { class: "legend" }, [["Income", "s3"], ["Spending", "s2"], ["Invested", "s1"]].map(([l, c]) => h("span", {}, h("i", { style: `background:var(--${c})` }), l)), h("span", {}, "◆ Saved")),
    cf.txn_count ? withTable(cashflowBars(cfs, 300, Object.fromEntries((d.flows || []).map(f => [f.month, f]))), cfT) : h("div", { class: "empty" }, "No bank or card transactions yet."));
  const tile = (l, v, n, c) => h("div", { class: "tile" }, h("div", { class: "label" }, l), h("div", { class: "v " + (c || "") }, v), n ? h("div", { class: "n" }, n) : null);
  $("#tiles").replaceChildren(
    tile("Portfolio XIRR", pct(p.xirr), "annualised, all cash flows"),
    tile("Capital invested", inr(p.invested), "cost basis of open positions"),
    tile("Unrealised gain", signed(p.gain), pct(p.gain_pct) + " on cost", cls(p.gain)),
    tile("Savings rate · 12m", pct(cf.savings_rate_12m, 0), cf.window_12m ? `${cf.window_12m}${cf.stale ? " · no recent alerts" : ""}` : "connect Gmail to track"),
    tile("Cash runway", cf.runway_months ? `${cf.runway_months.toFixed(1)} mo` : "—", cf.avg_monthly_spend ? `at ${inr(cf.avg_monthly_spend)}/mo spend` : "needs bank alerts"),
    tile("Tax if sold today", inr(p.tax_if_sold_today), `₹${(p.ltcg_exemption_left / 1e5).toFixed(2)}L LTCG exemption left`),
  );

  // range: the global selector drives every chart
  const cutoff = GR === "all" ? "0000" : new Date(Date.now() - grMonths() * 30.5 * 864e5).toISOString().slice(0, 10);
  const hist = d.history.filter(r => r.date >= cutoff);
  const keys = ORDER.filter(k => hist.some(r => r.classes[k]));
  const legend = h("div", { class: "legend" }, keys.map(k => h("span", {}, h("i", { style: `background:${color(k)}` }), k)), h("span", {}, h("i", { class: "line", style: `background:var(--ink)` }), "Invested"));
  const ht = table([{ key: "date", label: "Date" }, ...keys.map(k => ({ key: k, label: k, num: true, fmt: r => inr(r.classes[k]) })), { key: "value", label: "Total", num: true, fmt: r => inr(r.value) }, { key: "invested", label: "Invested", num: true, fmt: r => inr(r.invested) }], [...hist].reverse().filter((_, i) => i % 4 === 0));
  $("#nwchart").replaceChildren(legend, withTable(stackedArea(hist, keys, "invested"), ht));

  // allocation
  const al = [...p.allocation].sort((a, b) => ORDER.indexOf(a.class) - ORDER.indexOf(b.class));
  if (PREF.theme === "violet") $("#alloc").replaceChildren(donut(al.filter(a => a.pct >= 0.005).map(a => ({ label: a.class, value: a.pct, amount: a.value })))); else
  $("#alloc").replaceChildren(barRows(al.map(a => ({ label: a.class, value: a.pct, target: a.target, valLabel: `${pct(a.pct, 0)}${a.target != null ? ` / ${pct(a.target, 0)}` : ""}`, title: inr(a.value) })), { colorOf: i => color(i.label), max: Math.max(...al.map(a => Math.max(a.pct, a.target || 0))) * 1.05 }));

  // insights
  const ins = [...p.insights];
  if (cf.anomalies.length) ins.push({ level: "warn", text: `${cf.anomalies.length} unusually large spend(s) in the last 30 days. See Cash flow.` });
  if (cf.this_month.budget_total && cf.this_month.projected_spend > cf.this_month.budget_total) ins.push({ level: "warn", text: `On pace to spend ${inr(cf.this_month.projected_spend)} this month, above your ${inr(cf.this_month.budget_total)} budget.` });
  $("#insights").replaceChildren(...(ins.length ? ins.map(i => h("div", { class: "ins " + i.level }, h("div", { class: "ic", "aria-label": i.level }, i.level === "warn" ? "!" : i.level === "tip" ? "₹" : "i"), h("div", {}, i.text))) : [h("div", { class: "empty" }, "No insights yet.")]));

  // this month
  const tm = cf.this_month;
  $("#monthsum").replaceChildren(cf.txn_count ? h("div", { class: "tiles" },
    tile("Income", inr(tm.income)), tile("Spent", inr(tm.spend), `projected ${inr(tm.projected_spend)}`),
    tile("Invested", inr((cf.series.at(-1) || {}).invested), "from trade ledger")) :
    h("div", { class: "empty" }, "No bank or card transactions yet. Connect Gmail (see README) and this fills in automatically."));

  renderInvest(p);
  renderCash(cf);
  renderHealth(hl);
}

function renderInvest(p) {
  $("#invbig").textContent = inr(p.investments);
  $("#invdelta").replaceChildren(h("span", { class: cls(p.gain) }, `${signed(p.gain)} (${pct(p.gain_pct)}) on ${inr(p.invested)} invested`),
    h("span", { class: "muted" }, ` · XIRR ${pct(p.xirr)} · ${signed(p.day_change)} today`));
  $("#invcomp").replaceChildren(...composition(p, { cash: false }));
  $("#classes").replaceChildren(table([
    { key: "class", label: "Class", fmt: r => h("span", {}, h("span", { class: "sw", style: `background:${color(r.class)}` }), r.class) },
    { key: "invested", label: "Invested", num: true, fmt: r => full(r.invested) },
    { key: "value", label: "Current", num: true, fmt: r => full(r.value) },
    { key: "gain", label: "Gain", num: true, fmt: r => signed(r.gain, full), cls: r => cls(r.gain) },
    { key: "gain_pct", label: "Abs. return", num: true, fmt: r => pct(r.gain_pct), cls: r => cls(r.gain_pct) },
    { key: "xirr", label: "XIRR", num: true, fmt: r => { const age = Math.max(0, ...p.holdings.filter(x => x.class === r.class).map(x => x.held_days || 0)); return age >= 180 ? pct(r.xirr) : h("span", { class: "muted", title: "Held under 6 months: annualising a short period is misleading" }, "—"); }, cls: r => { const age = Math.max(0, ...p.holdings.filter(x => x.class === r.class).map(x => x.held_days || 0)); return age >= 180 ? cls(r.xirr) : ""; } },
    { key: "day_change", label: "Today", num: true, fmt: r => signed(r.day_change), cls: r => cls(r.day_change) },
    { key: "share", label: "Share", num: true, fmt: r => pct(r.value / p.investments) },
  ], p.classes));

  const classes = ["All", ...ORDER.filter(k => p.holdings.some(x => x.class === k))];
  $("#clsfilter").replaceChildren(...classes.map(k => h("button", { class: "chip", "aria-pressed": CLSF === k ? "true" : "false", onclick: () => { CLSF = k; renderInvest(p); } }, k)));
  const hq = $("#hsearch"); if (hq.value !== HQ) hq.value = HQ;
  hq.oninput = () => { HQ = hq.value; renderInvest(p); hq.focus(); };
  const hs = p.holdings.filter(x => (CLSF === "All" || x.class === CLSF) && (!HQ || (x.asset + " " + x.platform).toLowerCase().includes(HQ.toLowerCase())));
  $("#holdings").replaceChildren(table([
    { key: "asset", label: "Holding", fmt: r => h("span", {}, h("span", { class: "sw", style: `background:${color(r.class)}` }), r.asset, r.stale ? h("span", { class: "pill", style: "margin-left:6px" }, "stale price") : null) },
    { key: "platform", label: "Platform", fmt: r => h("span", { class: "pill" }, r.platform) },
    { key: "units", label: "Units", num: true, fmt: r => r.class === "PPF" ? "—" : num(r.units, 3) },
    { key: "avg_cost", label: "Avg cost", num: true, fmt: r => r.class === "PPF" ? "—" : num(r.avg_cost) },
    { key: "price", label: "Price", num: true, fmt: r => r.price == null ? "—" : num(r.price) },
    { key: "invested", label: "Invested", num: true, fmt: r => full(r.invested) },
    { key: "value", label: "Value", num: true, fmt: r => full(r.value) },
    { key: "gain", label: "Gain", num: true, fmt: r => signed(r.gain, full), cls: r => cls(r.gain) },
    { key: "gain_pct", label: "%", num: true, fmt: r => pct(r.gain_pct), cls: r => cls(r.gain_pct) },
    { key: "xirr", label: "XIRR", num: true, fmt: r => (r.held_days || 0) >= 180 ? pct(r.xirr) : h("span", { class: "muted", title: "Held under 6 months: annualising a short period is misleading" }, "—"), cls: r => (r.held_days || 0) >= 180 ? cls(r.xirr) : "" },
    { key: "day_change", label: "Today", num: true, fmt: r => signed(r.day_change), cls: r => cls(r.day_change) },
    { key: "weight", label: "Weight", num: true, sortv: r => r.value, fmt: r => pct(r.value / p.investments) },
    { key: "lt_gain", label: "LT / ST gain", num: true, fmt: r => h("span", { class: "muted" }, `${inr(r.lt_gain)} / ${inr(r.st_gain)}`) },
  ], hs, { sortable: true, sort: "value" }));

  $("#platforms").replaceChildren(barRows(p.platforms.map(x => ({ label: x.platform, value: x.value }))));
  $("#realized").replaceChildren(table([
    { key: "fy", label: "FY" },
    { key: "st", label: "Short-term", num: true, fmt: r => signed(r.st), cls: r => cls(r.st) },
    { key: "lt", label: "Long-term", num: true, fmt: r => signed(r.lt), cls: r => cls(r.lt) },
    { key: "proceeds", label: "Sold", num: true, fmt: r => inr(r.proceeds) },
  ], [...p.realized].reverse(), { empty: "No sales yet." }));
  const st = p.holdings.reduce((a, x) => a + Math.max(0, x.st_gain), 0), lt = p.holdings.reduce((a, x) => a + Math.max(0, x.lt_gain), 0);
  $("#tax").replaceChildren(h("div", { class: "big", style: "font-size:30px" }, inr(p.tax_if_sold_today)),
    h("div", { class: "rows", style: "margin-top:12px" },
      h("div", { class: "brow" }, h("div", {}, "Long-term gains"), h("div"), h("div", { class: "val" }, inr(lt))),
      h("div", { class: "brow" }, h("div", {}, "Short-term gains"), h("div"), h("div", { class: "val" }, inr(st))),
      h("div", { class: "brow" }, h("div", {}, "LTCG exemption left"), h("div"), h("div", { class: "val" }, inr(p.ltcg_exemption_left)))));
}

function renderCash(cf) {
  const tile = (l, v, n, c) => h("div", { class: "tile" }, h("div", { class: "label" }, l), h("div", { class: "v " + (c || "") }, v), n ? h("div", { class: "n" }, n) : null);
  const last12 = cf.series.slice(-13, -1);
  $("#cftiles").replaceChildren(
    (() => {
      const lv = cf.live || {}, est = cf.accounts.some(x => x.account_type === "bank" && !x.stale && x.anchor && x.anchor.txns_since);
      const note = (lv.cash_as_of ? `live · as of ${when(lv.cash_as_of)}` : "") +
        (lv.cash_stale ? ` · incl. ${inr(lv.cash_stale)} in inactive accounts` : "");
      return tile(est ? "Cash in bank (est.)" : "Cash in bank", full(cf.cash), note); })(),
    (() => { const lv = cf.live || {}; unbilled = lv.card_unbilled || 0;
      return tile("Card dues · outstanding", full(lv.card_outstanding),
        `${inr(lv.card_billed)} billed + ${inr(lv.card_unbilled)} unbilled` + (lv.card_as_of ? ` · as of ${when(lv.card_as_of)}` : "")); })(),
    tile("Income · last 12m", inr(cf.income_12m), cf.window_12m ? `rolling · ${new Date(cf.window_12m.slice(0, 10)).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })} → ${when(cf.window_12m.slice(-10))}` : null),
    tile("Spending · last 12m", inr(cf.spend_12m), `${inr(cf.spend_12m / 12)}/mo avg · rolling to ${cf.window_12m ? when(cf.window_12m.slice(-10)) : "—"}`),
    tile("Savings rate · 12m", pct(cf.savings_rate_12m, 0), cf.stale ? `latest alert ${(cf.last_txn || "").slice(0, 10)}` : null, cls(cf.savings_rate_12m)),
    tile(cf.stale ? `Spent in ${cf.this_month.month}` : "Spent this month", inr(cf.this_month.spend), cf.stale ? "latest month with alerts" : `on pace for ${inr(cf.this_month.projected_spend)}`));
  const none = !cf.txn_count;
  $("#cfempty").hidden = !none; $("#cfbody").hidden = none;
  if (none) {
    $("#cfempty").replaceChildren(h("div", {}, h("b", {}, "No transactions yet. "), "This tab fills itself once Gmail is connected: ICICI, Axis and IDFC First debit/credit/card alerts are parsed every 15 minutes."), h("div", { style: "margin-top:8px" }, "Setup: ", h("code", {}, "~/finance-dashboard/README.md")));
    return;
  }
  const ser = cf.series.filter(x => x.income || x.spend || x.invested).slice(-Math.max(grMonths(), 6));      // two years: the full history made the axis unreadable
  const cats = ser.map(x => ({ label: new Date(x.month + "-01").toLocaleDateString("en-IN", { month: "long", year: "numeric" }), short: new Date(x.month + "-01").toLocaleDateString("en-IN", { month: "short" }) }));
  const io = groupedBars(cats, [
    { label: "Income", color: "var(--s3)", values: ser.map(x => x.income) },
    { label: "Spending", color: "var(--s2)", values: ser.map(x => x.spend) },
    { label: "Invested", color: "var(--s1)", values: ser.map(x => Math.max(0, x.invested)) }]);
  const ioT = table([{ key: "month", label: "Month" }, { key: "income", label: "Income", num: true, fmt: r => full(r.income) }, { key: "spend", label: "Spending", num: true, fmt: r => full(r.spend) }, { key: "savings", label: "Saved", num: true, fmt: r => signed(r.savings, full), cls: r => cls(r.savings) }, { key: "invested", label: "Invested", num: true, fmt: r => full(r.invested) }, { key: "savings_rate", label: "Rate", num: true, fmt: r => pct(r.savings_rate, 0) }], [...ser].reverse());
  $("#iochart").replaceChildren(h("div", { class: "legend" }, ["Income:s3", "Spending:s2", "Invested:s1"].map(x => { const [l, c] = x.split(":"); return h("span", {}, h("i", { style: `background:var(--${c})` }), l); })), withTable(io, ioT));
  $("#srchart").replaceChildren(lineChart(ser.map((x, i) => ({ v: x.savings_rate, label: cats[i].label, short: cats[i].short }))));

  $("#cats").replaceChildren(barRows(cf.categories.filter(c => c.this_month || c.budget).map(c => {
    const target = c.budget ?? c.avg_3m;
    return { label: c.category, value: c.this_month, target, over: c.budget != null && c.this_month > c.budget, valLabel: inr(c.this_month) + (c.budget != null && c.this_month > c.budget ? " ▲ over" : ""), title: `${c.budget != null ? "Budget" : "3-mo avg"} ${inr(target)}` };
  })));
  $("#accts").replaceChildren(table([
    { key: "account", label: "Account" },
    { key: "account_type", label: "Type", fmt: r => h("span", { class: "pill" }, r.account_type === "card" ? "Credit card" : "Bank") },
    { key: "balance", label: "Balance / due", num: true, fmt: r => r.account_type === "card" ? h("span", {}, full(r.billed || 0), h("span", { class: "muted" }, ` + ${inr(r.unbilled || 0)} unbilled`)) : full(r.balance) },
    { key: "ts", label: "As of", fmt: r => h("span", { class: "muted" }, (r.ts || "").slice(0, 10), r.stale ? h("span", { class: "pill", style: "margin-left:6px" }, "stale") : null) }], cf.accounts));
  $("#byacct").replaceChildren(barRows(cf.by_account.map(x => ({ label: x.account, value: x.spend }))));
  $("#merchants").replaceChildren(table([{ key: "merchant", label: "Merchant" }, { key: "count", label: "Txns", num: true }, { key: "total", label: "Total", num: true, fmt: r => full(r.total) }], cf.top_merchants));
  $("#recurring").replaceChildren(table([{ key: "merchant", label: "Merchant" }, { key: "period", label: "Every", fmt: r => h("span", { class: "pill" }, r.period) }, { key: "amount", label: "Amount", num: true, fmt: r => full(r.amount) }, { key: "next", label: "Next due", fmt: r => h("span", { class: "muted" }, r.next || "—") }, { key: "annual", label: "Per year", num: true, fmt: r => inr(r.annual) }], cf.recurring, { empty: "No active subscriptions detected." }));
  $("#anomalies").replaceChildren(table([{ key: "ts", label: "Date" }, { key: "merchant", label: "Merchant" }, { key: "amount", label: "Amount", num: true, fmt: r => full(r.amount) }], cf.anomalies, { empty: "Nothing unusual." }));
  const txs = cf.latest.filter(r => (TXA === "All" || r.account === TXA) && (TXC === "All" || r.category === TXC));
  const sel = (label, all, cur, set) => h("select", { "aria-label": label, onchange: e => { set(e.target.value); renderCash(cf); } },
    ["All", ...all].map(v => h("option", { value: v, selected: v === cur ? "selected" : null }, v === "All" ? label + ": all" : v)));
  $("#txf").replaceChildren(sel("Account", [...new Set(cf.latest.map(r => r.account))].sort(), TXA, v => TXA = v),
    sel("Category", [...new Set(cf.latest.map(r => r.category))].sort(), TXC, v => TXC = v));
  $("#latest").replaceChildren(table([
    { key: "ts", label: "When", fmt: r => r.ts.slice(0, 10) }, { key: "account", label: "Account" },
    { key: "merchant", label: "Merchant / note", fmt: r => r.merchant || "—" },
    { key: "category", label: "Category", fmt: r => h("span", { class: "pill" }, r.category) },
    { key: "amount", label: "Amount", num: true, fmt: r => (r.direction === "credit" ? "+" : "−") + full(r.amount) + (r.currency && r.currency !== "INR" ? ` (${r.currency} ${r.amount_orig})` : ""), cls: r => r.direction === "credit" ? "up" : "" }], txs, { sortable: true, sort: "ts" }));
}

function renderHealth(hl) {
  $("#runs").replaceChildren(table([{ key: "job", label: "Job" }, { key: "finished", label: "Last run", fmt: r => new Date(r.finished).toLocaleString("en-IN") }, { key: "ok", label: "Status", fmt: r => h("span", { class: "okbad " + (r.ok ? "ok" : "bad") }, r.ok ? "✓ ok" : "✕ failed") }], hl.runs));
  $("#sources").replaceChildren(table([{ key: "source", label: "Source" }, { key: "n", label: "Trades", num: true }, { key: "last", label: "Latest" }], hl.trade_sources));
  const rc = hl.reconciliation;
  $("#recon").replaceChildren(rc ? table([{ key: "asset", label: "Asset" }, { key: "source", label: "Statement" }, { key: "asof", label: "As of" }, { key: "source_units", label: "Statement units", num: true, fmt: r => num(r.source_units, 3) }, { key: "ledger_units", label: "Ledger units", num: true, fmt: r => num(r.ledger_units, 3) }, { key: "ok", label: "", fmt: r => h("span", { class: "okbad " + (r.ok ? "ok" : "bad") }, r.ok ? "✓ match" : "✕ mismatch") }], rc.rows, { sortable: true, sort: "ok", dir: 1 }) :
    h("div", { class: "empty" }, "No CAS statement processed yet. CAMS/KFintech/NSDL/CDSL statements emailed to you are picked up automatically."));
  $("#coverage").replaceChildren(table([{ key: "sender", label: "Sender", fmt: r => (r.channel === "sms" ? "SMS · " : "") + r.sender }, { key: "messages", label: "Messages", num: true }, { key: "produced", label: "Produced data", num: true }, { key: "not_understood", label: "Not understood", num: true, cls: r => r.not_understood ? "down" : "" }], hl.coverage || [], { empty: "Nothing captured yet." }));
  const KIND = { exchange: "Exchange trade alert", tradebook: "Broker tradebook", cas_mf: "MF registrar statement" };
  $("#documents").replaceChildren(table([{ key: "kind", label: "Document", fmt: r => (KIND[r.kind] || r.kind) + (r.docs > 1 ? ` ×${r.docs}` : "") }, { key: "date_from", label: "From" }, { key: "date_to", label: "To" }, { key: "n", label: "Trades", num: true }], hl.documents || [], { empty: "None yet. Request a CAMS + KFintech CAS (README, one-time setup)." }));
  $("#unparsed").replaceChildren(table([{ key: "received", label: "Received", fmt: r => (r.received || "").slice(0, 16).replace("T", " ") }, { key: "sender", label: "From" }, { key: "subject", label: "Subject" }], hl.unparsed, { empty: "Everything parsed." }));
  $("#fails").replaceChildren(hl.failures.length ? h("div", {}, hl.failures.map(f => h("div", { style: "margin-bottom:10px" }, h("div", { class: "muted" }, `${f.job} · ${f.finished}`), h("pre", { style: "white-space:pre-wrap;font-size:11.5px;margin:4px 0;color:var(--ink-2)" }, f.detail)))) : h("div", { class: "empty" }, "No failures."));
}

// ---------------------------------------------------------------- tabs, theme, refresh
document.querySelectorAll("#tabs button").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("#tabs button").forEach(x => x.setAttribute("aria-selected", x === b ? "true" : "false"));
  document.querySelectorAll("[data-panel]").forEach(p => p.hidden = p.dataset.panel !== b.dataset.tab);
  store.set("tab", b.dataset.tab);
  document.querySelector(".topbar").hidden = !["overview", "cash"].includes(b.dataset.tab);   // range only drives these two
  if (DATA) render();
}));
const tabBtn = store.get("tab", null); if (tabBtn) document.querySelector(`#tabs [data-tab="${tabBtn}"]`)?.click();

// ---------------------------------------------------------------- view options: theme, density, widgets, range
const WIDGETS = [["attn", "Needs attention"], ["dq", "Data quality"], ["tiles", "Key numbers"], ["cash", "Monthly cash flow"],
  ["nw", "Net worth over time"], ["alloc", "Allocation vs target"], ["ins", "Insights"], ["month", "This month"]];
const DEFAULTS = { theme: "auto", dens: "cozy", order: WIDGETS.map(w => w[0]), hidden: [] };
let PREF = { ...DEFAULTS, ...store.get("prefs", {}) };
PREF.order = [...PREF.order.filter(k => WIDGETS.some(w => w[0] === k)), ...WIDGETS.map(w => w[0]).filter(k => !PREF.order.includes(k))];
function applyPrefs(rerender) {
  if (!["auto", "light", "dark", "violet"].includes(PREF.theme)) PREF.theme = "auto";   // e.g. the retired Midnight theme
  const R = document.documentElement;
  if (PREF.theme === "auto") delete R.dataset.theme; else R.dataset.theme = PREF.theme;
  R.dataset.dens = PREF.dens === "compact" ? "compact" : "cozy";
  PREF.order.forEach((k, i) => { const el = document.querySelector(`#widgets [data-w="${k}"]`); if (el) { el.style.order = i + 1; el.hidden = PREF.hidden.includes(k); } });
  store.set("prefs", PREF);
  if (rerender && DATA) render();
}
function seg(el, opts, cur, set) {
  el.replaceChildren(...opts.map(([v, l]) => h("button", { class: "chip", "aria-pressed": cur === v ? "true" : "false", onclick: () => { set(v); } }, l)));
}
function drawPrefs() {
  seg($("#pf-theme"), [["auto", "Auto"], ["light", "Light"], ["dark", "Dark"], ["violet", "Violet"]], PREF.theme, v => { PREF.theme = v; applyPrefs(true); drawPrefs(); });
  seg($("#pf-dens"), [["cozy", "Comfortable"], ["compact", "Compact"]], PREF.dens, v => { PREF.dens = v; applyPrefs(true); drawPrefs(); });
  const move = (k, dlt) => { const i = PREF.order.indexOf(k), j = i + dlt; if (j < 0 || j >= PREF.order.length) return; [PREF.order[i], PREF.order[j]] = [PREF.order[j], PREF.order[i]]; applyPrefs(); drawPrefs(); };
  $("#pf-widgets").replaceChildren(...PREF.order.map((k, i) => h("div", { class: "wrow" },
    h("label", {}, h("input", { type: "checkbox", checked: PREF.hidden.includes(k) ? null : "checked", onchange: e => { PREF.hidden = e.target.checked ? PREF.hidden.filter(x => x !== k) : [...PREF.hidden, k]; applyPrefs(); } }), WIDGETS.find(w => w[0] === k)[1]),
    h("button", { "aria-label": "Move up", disabled: i === 0 ? "disabled" : null, onclick: () => move(k, -1) }, "↑"),
    h("button", { "aria-label": "Move down", disabled: i === PREF.order.length - 1 ? "disabled" : null, onclick: () => move(k, 1) }, "↓"))));
}
function drawRange() {
  seg($("#gr"), [["3", "3M"], ["6", "6M"], ["12", "12M"], ["24", "24M"], ["all", "All"]], GR, v => { GR = v; store.set("range", v); drawRange(); if (DATA) render(); });
}
$("#prefsbtn").addEventListener("click", () => { const o = $("#prefs").hidden; $("#prefs").hidden = !o; $("#prefsbtn").setAttribute("aria-expanded", String(o)); if (o) drawPrefs(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") { $("#prefs").hidden = true; $("#prefsbtn").setAttribute("aria-expanded", "false"); } });
document.addEventListener("click", e => { if (!$("#prefs").hidden && !e.target.closest("#prefs, #prefsbtn")) { $("#prefs").hidden = true; $("#prefsbtn").setAttribute("aria-expanded", "false"); } });
$("#pf-reset").addEventListener("click", () => { PREF = { ...DEFAULTS, order: [...DEFAULTS.order], hidden: [] }; applyPrefs(true); drawPrefs(); });
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => PREF.theme === "auto" && DATA && render());
applyPrefs(false); drawRange();

async function load() {
  $("#app").classList.toggle("loading", !!DATA);
  try {
    const r = await fetch(`${API}/api/all`, { cache: "no-store" });
    DATA = await r.json();
    render();
  } catch (e) {
    $("#status").textContent = "Dashboard server unreachable. Retrying…";
    $("#dot").classList.add("stale");
  } finally { $("#app").classList.remove("loading"); }
}
load();
setInterval(load, 60000);
let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => DATA && render(), 150); });
