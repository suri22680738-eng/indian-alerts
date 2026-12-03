/* Stock Intelligence - static frontend for GitHub Pages. Reads JSON exported by stockalert/export_site.py. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const app = $("#app");
const state = { summary: null, alerts: null, calendar: null, nifty: null, bySym: {}, charts: [] };

// ---------------------------------------------------------------- utils
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const isNum = (v) => typeof v === "number" && isFinite(v);
function fmt(v, d = 1, suf = "") {
  if (!isNum(v)) return "—";
  return v.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }) + suf;
}
const pct = (v, d = 1) => (isNum(v) ? `<span class="${v > 0 ? "up" : v < 0 ? "down" : ""}">${v > 0 ? "▲" : v < 0 ? "▼" : ""} ${fmt(Math.abs(v), d)}%</span>` : "—");
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const stockLink = (s) => `<a href="#/stock/${encodeURIComponent(s)}">${esc(s)}</a>`;
const scoreBar = (v) => (isNum(v) ? `<span class="bar"><i style="width:${Math.max(0, Math.min(100, v))}%"></i></span>${fmt(v, 0)}` : "—");

async function getJSON(path) {
  const r = await fetch(path, { cache: "no-cache" });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}
async function load() {
  if (!state.summary) {
    state.summary = await getJSON("data/summary.json");
    state.summary.stocks.forEach((s) => (state.bySym[s.symbol] = s));
    $("#symbols").innerHTML = state.summary.stocks.map((s) => `<option value="${esc(s.symbol)}">${esc(s.name || "")}</option>`).join("");
    $("#asof").textContent = `Data as of ${state.summary.metrics_as_of || "—"} · ${state.summary.stocks.length} stocks`;
  }
}
const tracked = () => new Set((state.summary.watchlists || []).map((w) => w.symbol));

function disposeCharts() { state.charts.forEach((c) => c.dispose()); state.charts = []; }
function chart(el, option) {
  if (!window.echarts) {  // CDN blocked/offline: keep the rest of the page working
    el.innerHTML = '<p class="muted">Charts unavailable (chart library failed to load).</p>';
    return { on() {}, dispose() {}, resize() {} };
  }
  const c = echarts.init(el, null, { renderer: "canvas" });
  const base = {
    textStyle: { fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif", color: css("--ink-2") },
    tooltip: { backgroundColor: css("--surface"), borderColor: css("--border"), textStyle: { color: css("--ink") } },
    animation: false,
  };
  c.setOption(Object.assign(base, option));
  state.charts.push(c);
  return c;
}
window.addEventListener("resize", () => state.charts.forEach((c) => c.resize()));
const axisStyle = () => ({
  axisLine: { lineStyle: { color: css("--axis") } }, axisTick: { show: false },
  axisLabel: { color: css("--ink-2") }, splitLine: { lineStyle: { color: css("--grid") } },
});

/* Sortable table. cols: [{key, label, num, render(row), sort}] */
function table(rows, cols, opts = {}) {
  const id = "t" + Math.random().toString(36).slice(2);
  const wrap = document.createElement("div");
  wrap.className = "tbl-wrap";
  let sortKey = opts.sortKey, dir = opts.dir || -1;
  function draw() {
    let data = rows.slice();
    if (sortKey) {
      const col = cols.find((c) => c.key === sortKey);
      const get = col && col.sort ? col.sort : (r) => r[sortKey];
      data.sort((a, b) => {
        const x = get(a), y = get(b);
        if (x == null && y == null) return 0;
        if (x == null) return 1;
        if (y == null) return -1;
        return (x > y ? 1 : x < y ? -1 : 0) * dir;
      });
    }
    if (opts.limit) data = data.slice(0, opts.limit);
    wrap.innerHTML = `<table id="${id}"><thead><tr>${cols.map((c) =>
      `<th class="sortable ${c.num ? "num" : ""}" data-k="${c.key}">${esc(c.label)}${sortKey === c.key ? (dir > 0 ? " ▲" : " ▼") : ""}</th>`).join("")}</tr></thead>
      <tbody>${data.map((r) => `<tr>${cols.map((c) => `<td class="${c.num ? "num" : ""} ${c.wrap ? "wrap" : ""}">${c.render ? c.render(r) : esc(r[c.key] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody></table>
      ${data.length ? "" : '<p class="muted">No rows.</p>'}`;
    wrap.querySelectorAll("th").forEach((th) => th.addEventListener("click", () => {
      const k = th.dataset.k;
      dir = sortKey === k ? -dir : -1;
      sortKey = k;
      draw();
    }));
  }
  draw();
  return wrap;
}
const numCol = (key, label, d = 1, suf = "") => ({ key, label, num: true, render: (r) => fmt(r[key], d, suf) });

function alertCard(a) {
  const nums = a.numbers && Object.keys(a.numbers).length
    ? `<div class="meta">${Object.entries(a.numbers).filter(([, v]) => v != null).map(([k, v]) => `${esc(k)}: ${esc(v)}`).join(" · ")}</div>` : "";
  return `<div class="alert ${a.priority}">
    <div class="t"><span class="badge ${a.priority}">${a.priority}</span>${a.symbol ? stockLink(a.symbol) + " · " : ""}${esc((a.title || "").replace(/^[A-Z0-9&-]+: /, ""))}</div>
    <div class="meta">${esc(a.category || "")} · ${esc(a.created_at || "")}</div>
    <div>${esc(a.why || "")}</div>${nums}${a.source ? `<div class="small"><a href="${esc(a.source)}" target="_blank" rel="noopener">Source ↗</a></div>` : ""}</div>`;
}

// ---------------------------------------------------------------- pages
async function dashboard() {
  const S = state.summary.stocks;
  state.alerts = state.alerts || (await getJSON("data/alerts.json"));
  state.calendar = state.calendar || (await getJSON("data/calendar.json"));
  const r1 = S.map((s) => s.ret_1d).filter(isNum);
  const adv = r1.filter((x) => x > 0).length, dec = r1.filter((x) => x < 0).length;
  const med = r1.length ? r1.slice().sort((a, b) => a - b)[Math.floor(r1.length / 2)] : null;
  const a200 = S.map((s) => s.above_200dma).filter(isNum);
  const day = new Date(Date.now() - 86400000).toISOString().slice(0, 10);
  const p1 = state.alerts.alerts.filter((a) => a.priority === "P1" && a.created_at >= day);
  const tr = tracked();
  app.innerHTML = `
    <h1>Dashboard</h1><p class="muted small">Universe of ${S.length} NSE stocks · updated ${esc(state.summary.generated)}</p>
    <div class="tiles">
      <div class="tile"><div class="label">Advancers / decliners</div><div class="value">${adv} / ${dec}</div></div>
      <div class="tile"><div class="label">Median move today</div><div class="value">${pct(med, 2)}</div></div>
      <div class="tile"><div class="label">P1 alerts (24h)</div><div class="value">${p1.length}</div></div>
      <div class="tile"><div class="label">Above 200-DMA</div><div class="value">${a200.length ? fmt(a200.reduce((x, y) => x + y, 0) / a200.length * 100, 0, "%") : "—"}</div></div>
    </div>
    <div class="grid g2">
      <div class="card"><h2>Today's P1 alerts</h2><div id="p1"></div></div>
      <div class="card"><h2>Watchlist</h2><div id="wl"></div><h3>Upcoming results (7 days)</h3><div id="up"></div></div>
    </div>
    <div class="card" style="margin-top:16px"><h2>Sector heatmap</h2><p class="muted small">Tile size = market cap · colour = today's move (blue up, red down, grey flat)</p><div id="heat" class="chart lg"></div></div>
    <div class="grid g2" style="margin-top:16px">
      <div class="card"><h2>Top gainers</h2><div id="gain"></div></div>
      <div class="card"><h2>Top losers</h2><div id="lose"></div></div>
    </div>`;
  const mine = p1.filter((a) => tr.has(a.symbol));
  const rest = p1.filter((a) => !tr.has(a.symbol));
  $("#p1").innerHTML = [...mine, ...rest].slice(0, 12).map(alertCard).join("") || '<p class="muted">No P1 alerts in the last 24 hours.</p>';
  const wl = S.filter((s) => tr.has(s.symbol));
  $("#wl").append(wl.length ? table(wl, [
    { key: "symbol", label: "Stock", render: (r) => stockLink(r.symbol) },
    numCol("price", "Price", 2), { key: "ret_1d", label: "1D", num: true, render: (r) => pct(r.ret_1d, 2) },
    { key: "ret_1m", label: "1M", num: true, render: (r) => pct(r.ret_1m) },
    { key: "score_overall", label: "Score", num: true, render: (r) => scoreBar(r.score_overall) },
    { key: "red_flag_count", label: "Flags", num: true, render: (r) => fmt(r.red_flag_count, 0) },
  ], { sortKey: "ret_1d" }) : Object.assign(document.createElement("p"), { className: "muted", textContent: "Add symbols to config/watchlist.csv in the repo." }));
  const today = new Date().toISOString().slice(0, 10), wk = new Date(Date.now() + 7 * 86400000).toISOString().slice(0, 10);
  const up = state.calendar.meetings.filter((m) => m.date >= today && m.date <= wk && /result/i.test((m.purpose || "") + (m.description || "")));
  $("#up").append(table(up, [{ key: "date", label: "Date" }, { key: "symbol", label: "Stock", render: (r) => stockLink(r.symbol) },
    { key: "purpose", label: "Purpose", wrap: true }], { sortKey: "date", dir: 1, limit: 30 }));
  const withRet = S.filter((s) => isNum(s.ret_1d));
  const moverCols = [{ key: "symbol", label: "Stock", render: (r) => stockLink(r.symbol) }, { key: "name", label: "Name" },
    numCol("price", "Price", 2), { key: "ret_1d", label: "1D", num: true, render: (r) => pct(r.ret_1d, 2) }];
  $("#gain").append(table(withRet.filter((s) => s.ret_1d > 0), moverCols, { sortKey: "ret_1d", dir: -1, limit: 10 }));
  $("#lose").append(table(withRet.filter((s) => s.ret_1d < 0), moverCols, { sortKey: "ret_1d", dir: 1, limit: 10 }));
  heatmap($("#heat"), S);
}

function heatmap(el, S) {
  const byInd = {};
  S.filter((s) => isNum(s.mcap_cr) && isNum(s.ret_1d)).forEach((s) => {
    const k = s.industry || "Other";
    // dark ink on pale (near-flat) tiles, white only on strongly coloured ones
    const strong = Math.abs(s.ret_1d) >= 2.5;
    (byInd[k] = byInd[k] || []).push({ name: s.symbol, value: [s.mcap_cr, s.ret_1d], full: s.name,
      label: { color: strong ? "#ffffff" : css("--ink") } });
  });
  const data = Object.entries(byInd).map(([k, ch]) => ({ name: k, children: ch }));
  const c = chart(el, {
    tooltip: { formatter: (p) => p.data && p.data.value && Array.isArray(p.data.value)
      ? `<b>${esc(p.name)}</b> ${esc(p.data.full || "")}<br>Move: ${fmt(p.data.value[1], 2, "%")}<br>Mcap: ₹${fmt(p.data.value[0], 0)} Cr` : esc(p.name) },
    visualMap: { show: false, dimension: 1, min: -4, max: 4, inRange: { color: [css("--div-neg"), css("--div-mid"), css("--div-pos")] } },
    series: [{
      type: "treemap", data, roam: false, nodeClick: false, breadcrumb: { show: false }, width: "100%", height: "100%",
      visualDimension: 1, leafDepth: 2,
      levels: [
        { itemStyle: { borderColor: css("--surface"), borderWidth: 2, gapWidth: 2 }, upperLabel: { show: true, height: 18, color: css("--ink"), backgroundColor: "transparent" } },
        { itemStyle: { borderColor: css("--surface"), borderWidth: 1, gapWidth: 1 } },
      ],
      upperLabel: { show: true, height: 18, color: css("--ink") },
      label: { show: true, formatter: (p) => `${p.name}\n${fmt(p.value[1], 1)}%`, fontSize: 11 },
    }],
  });
  c.on("click", (p) => { if (p.data && Array.isArray(p.data.value)) location.hash = `#/stock/${p.name}`; });
}

// ---------------- stock page
async function stockPage(sym, query = "") {
  const s = state.bySym[sym];
  if (!s) { app.innerHTML = `<p class="err">Unknown symbol ${esc(sym)}.</p>`; return; }
  let d = {};
  try { d = await getJSON(`data/stocks/${encodeURIComponent(sym)}.json`); } catch (e) { /* page still renders summary */ }
  const flags = s.flags || [];
  app.innerHTML = `
    <div class="row"><div><h1>${esc(s.symbol)} <span class="muted" style="font-weight:400">${esc(s.name || "")}</span></h1>
      <span class="pill">${esc(s.industry || "—")}</span> ${tracked().has(sym) ? '<span class="pill">★ Watchlist</span>' : ""}</div></div>
    <div class="tiles">
      <div class="tile"><div class="label">Price</div><div class="value">₹${fmt(s.price, 2)}</div><div class="delta">${pct(s.ret_1d, 2)} today</div></div>
      <div class="tile"><div class="label">Market cap</div><div class="value">₹${fmt(s.mcap_cr, 0)} Cr</div></div>
      <div class="tile"><div class="label">P/E (TTM)</div><div class="value">${fmt(s.pe)}</div><div class="delta">5Y median ${fmt(s.pe_5y_median)}</div></div>
      <div class="tile"><div class="label">ROCE / ROE</div><div class="value">${fmt(s.roce_pct, 1, "%")}</div><div class="delta">ROE ${fmt(s.roe_pct, 1, "%")}</div></div>
      <div class="tile"><div class="label">Overall score</div><div class="value">${fmt(s.score_overall, 0)}</div><div class="delta">0–100 vs peers</div></div>
      <div class="tile"><div class="label">Red flags</div><div class="value">${flags.length}</div></div>
    </div>
    <div class="tabs" id="tabs">${["Overview", "Forecast", "Financials", "Ownership", "News & filings", "Valuation", "Peers", "Alerts"].map((t, i) =>
      `<button data-t="${i}" class="${i ? "" : "active"}">${t}</button>`).join("")}</div>
    <div id="tab"></div>`;
  const tabs = [() => tabOverview(s, d), () => tabForecast(s, d), () => tabFin(d), () => tabOwn(d), () => tabNews(d), () => tabVal(s, d), () => tabPeers(s), () => tabAlerts(d)];
  $("#tabs").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    $("#tabs").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
    disposeCharts();
    tabs[+b.dataset.t]();
  }));
  const names = ["overview", "forecast", "financials", "ownership", "news", "valuation", "peers", "alerts"];
  const start = Math.max(0, names.indexOf(new URLSearchParams(query).get("tab") || "overview"));
  $("#tabs").querySelectorAll("button")[start].click();
}

function peerPct(s, key) {
  const peers = state.summary.stocks.filter((x) => s.industry ? x.industry === s.industry : true).map((x) => x[key]).filter(isNum);
  if (!isNum(s[key]) || peers.length < 3) return null;
  return peers.filter((x) => x < s[key]).length / peers.length * 100;
}

function tabOverview(s, d) {
  const T = $("#tab");
  const flags = s.flags || [];
  const note = d.ai_note ? `<div class="card" style="margin-bottom:16px"><h2>AI note <span class="pill">${esc(d.ai_note.model || "")} · ${esc((d.ai_note.generated_at || "").slice(0, 10))}</span></h2>
      <p>${esc(d.ai_note.note)}</p>${d.ai_note.watch ? `<p class="small"><b>Watch:</b> ${esc(d.ai_note.watch)}</p>` : ""}
      <p class="small muted">Generated by ChatGPT from the data on this page — may contain mistakes; not investment advice.</p></div>` : "";
  T.innerHTML = note + `
    <div class="card"><div class="row"><h2 style="margin:0">Price</h2><span class="muted small">Close with 50 / 200-day moving averages · drag the slider to zoom</span></div>
      <div id="pc" class="chart"></div><div id="vc" class="chart xs"></div></div>
    <div class="grid g2" style="margin-top:16px">
      <div class="card"><h2>Scores</h2><p class="muted small">0–100 percentile vs industry peers</p><div id="sc" class="chart sm"></div></div>
      <div class="card"><h2>Red flags</h2>${flags.length ? `<div class="flag-box"><ul class="flags">${flags.map((f) => `<li>${esc(f)}</li>`).join("")}</ul></div>`
        : '<div class="ok-box">No red flags detected by the automated checks.</div>'}
        <h3>Quick facts</h3>
        <div class="small">52W range ₹${fmt(s.low_52w, 2)} – ₹${fmt(s.high_52w, 2)} · from high ${fmt(s.dist_52wh_pct, 1, "%")}<br>
        Returns: 1M ${pct(s.ret_1m)} · 6M ${pct(s.ret_6m)} · 12M ${pct(s.ret_12m)}<br>
        TTM revenue ₹${fmt(s.ttm_revenue_cr, 0)} Cr · TTM profit ₹${fmt(s.ttm_profit_cr, 0)} Cr</div></div>
    </div>
    <div class="grid g2" style="margin-top:16px" id="groups"></div>`;
  if (d.prices && d.prices.length) priceChart($("#pc"), $("#vc"), d.prices);
  else $("#pc").outerHTML = '<p class="muted">No price history.</p>';
  const keys = [["Quality", "score_quality"], ["Growth", "score_growth"], ["Value", "score_value"], ["Momentum", "score_momentum"],
    ["Safety", "score_safety"], ["Governance", "score_governance"], ["Sentiment", "score_sentiment"]].filter(([, k]) => isNum(s[k]));
  chart($("#sc"), {
    grid: { left: 90, right: 40, top: 6, bottom: 20 },
    xAxis: { type: "value", min: 0, max: 100, ...axisStyle() },
    yAxis: { type: "category", data: keys.map((k) => k[0]).reverse(), ...axisStyle(), splitLine: { show: false } },
    tooltip: { trigger: "item", formatter: (p) => `${p.name}: <b>${fmt(p.value, 0)}</b>` },
    series: [{ type: "bar", data: keys.map((k) => s[k[1]]).reverse(), barWidth: 12, itemStyle: { color: css("--s1"), borderRadius: [0, 4, 4, 0] },
      label: { show: true, position: "right", color: css("--ink"), formatter: (p) => fmt(p.value, 0) } }],
  });
  const G = $("#groups");
  Object.entries(state.summary.metric_groups).forEach(([g, items]) => {
    const rows = items.filter(([, k]) => isNum(s[k])).map(([lab, k, dd, suf]) => ({ m: lab, v: fmt(s[k], dd, suf), p: peerPct(s, k) }));
    if (!rows.length) return;
    const card = document.createElement("div");
    card.className = "card";
    card.innerHTML = `<h2>${esc(g)}</h2>`;
    card.append(table(rows, [{ key: "m", label: "Metric" }, { key: "v", label: "Value", num: true, sort: () => 0 },
      { key: "p", label: "Peer percentile", num: true, render: (r) => (isNum(r.p) ? scoreBar(r.p) : "—") }]));
    G.append(card);
  });
}

function sma(arr, n) {
  const out = []; let sum = 0;
  arr.forEach((v, i) => { sum += v; if (i >= n) sum -= arr[i - n]; out.push(i >= n - 1 ? +(sum / n).toFixed(2) : null); });
  return out;
}
function priceChart(el, vel, prices) {
  const dates = prices.map((p) => p[0]), close = prices.map((p) => p[4]), vol = prices.map((p) => p[5]);
  const start = Math.max(0, 100 - (252 / prices.length) * 100);
  const c = chart(el, {
    grid: { left: 56, right: 16, top: 30, bottom: 50 },
    legend: { top: 0, right: 0, textStyle: { color: css("--ink-2") }, data: ["Close", "50-DMA", "200-DMA"] },
    tooltip: { trigger: "axis", axisPointer: { type: "cross", label: { backgroundColor: css("--ink-2") } },
      valueFormatter: (v) => (isNum(v) ? "₹" + fmt(v, 2) : "—") },
    xAxis: { type: "category", data: dates, boundaryGap: false, ...axisStyle(), splitLine: { show: false } },
    yAxis: { type: "value", scale: true, ...axisStyle() },
    dataZoom: [{ type: "inside", start, end: 100 }, { type: "slider", start, end: 100, height: 18, bottom: 6 }],
    series: [
      { name: "Close", type: "line", data: close, showSymbol: false, lineStyle: { width: 2, color: css("--s1") }, itemStyle: { color: css("--s1") } },
      { name: "50-DMA", type: "line", data: sma(close, 50), showSymbol: false, lineStyle: { width: 1.5, color: css("--s2") }, itemStyle: { color: css("--s2") } },
      { name: "200-DMA", type: "line", data: sma(close, 200), showSymbol: false, lineStyle: { width: 1.5, color: css("--s3") }, itemStyle: { color: css("--s3") } },
    ],
  });
  const v = chart(vel, {
    grid: { left: 56, right: 16, top: 6, bottom: 20 },
    tooltip: { trigger: "axis", valueFormatter: (x) => fmt(x, 0) },
    xAxis: { type: "category", data: dates, ...axisStyle(), axisLabel: { show: false } },
    yAxis: { type: "value", ...axisStyle(), axisLabel: { color: css("--ink-2"), formatter: (x) => (x >= 1e6 ? (x / 1e6).toFixed(0) + "M" : x >= 1e3 ? (x / 1e3).toFixed(0) + "K" : x) } },
    dataZoom: [{ type: "inside", start, end: 100 }],
    series: [{ name: "Volume", type: "bar", data: vol, itemStyle: { color: css("--axis") } }],
  });
  if (window.echarts) echarts.connect([c, v]);
}

const FIN_ORDER = ["revenue", "total_income", "other_income", "cogs", "gross_profit", "staff_cost", "sga", "total_expense", "ebitda", "depreciation",
  "ebit", "operating_income", "interest_expense", "pbt", "tax", "net_income", "eps", "total_assets", "current_assets", "cash", "receivables",
  "inventory", "ppe", "total_liabilities", "current_liabilities", "payables", "total_debt", "equity", "retained_earnings", "working_capital",
  "invested_capital", "cfo", "capex", "fcf", "dividends_paid", "shares", "gross_npa_pct", "net_npa_pct", "car_pct"];
const NOT_MONEY = new Set(["eps", "gross_npa_pct", "net_npa_pct", "car_pct"]);
function finTable(f) {
  const items = FIN_ORDER.filter((k) => f.items[k]).concat(Object.keys(f.items).filter((k) => !FIN_ORDER.includes(k)));
  const head = `<tr><th>₹ Cr</th>${f.periods.map((p) => `<th class="num">${esc(p)}</th>`).join("")}</tr>`;
  const body = items.map((k) => `<tr><td>${esc(k.replace(/_/g, " "))}${k === "shares" ? " (Cr)" : ""}</td>${f.items[k].map((v) =>
    `<td class="num">${NOT_MONEY.has(k) ? fmt(v, 2) : fmt(isNum(v) ? v / 1e7 : null, k === "shares" ? 2 : 0)}</td>`).join("")}</tr>`).join("");
  return `<div class="tbl-wrap"><table>${head}${body}</table></div>`;
}
function tabFin(d) {
  const parts = [["fin_A", "Annual (Yahoo Finance, consolidated)"], ["fin_Q", "Quarterly (Yahoo Finance)"], ["fin_QN", "Quarterly — NSE XBRL filings"]]
    .filter(([k]) => d[k]).map(([k, t]) => `<div class="card" style="margin-bottom:16px"><h2>${t}</h2>${finTable(d[k])}</div>`);
  $("#tab").innerHTML = parts.join("") || '<p class="muted">No financial statements available.</p>';
}

function tabOwn(d) {
  const T = $("#tab");
  T.innerHTML = `<div class="grid g2"><div class="card"><h2>Promoter holding %</h2><div id="ph" class="chart sm"></div></div>
    <div class="card"><h2>Promoter pledge disclosures</h2><div id="pl"></div></div></div>
    <div class="card" style="margin-top:16px"><h2>Insider (PIT) trades</h2><div id="it"></div></div>
    <div class="card" style="margin-top:16px"><h2>Bulk / block deals</h2><div id="dl"></div></div>`;
  const sh = (d.shareholding || []).filter((r) => isNum(r.promoter_pct));
  const parseD = (x) => { const t = Date.parse(x); return isNaN(t) ? x : new Date(t).toISOString().slice(0, 10); };
  sh.sort((a, b) => (parseD(a.date) > parseD(b.date) ? 1 : -1));
  if (sh.length) chart($("#ph"), {
    grid: { left: 44, right: 16, top: 10, bottom: 30 },
    tooltip: { trigger: "axis", valueFormatter: (v) => fmt(v, 2, "%") },
    xAxis: { type: "category", data: sh.map((r) => parseD(r.date)), ...axisStyle(), splitLine: { show: false } },
    yAxis: { type: "value", scale: true, ...axisStyle() },
    series: [{ name: "Promoter %", type: "line", data: sh.map((r) => r.promoter_pct), symbolSize: 8, lineStyle: { width: 2, color: css("--s1") }, itemStyle: { color: css("--s1") } }],
  }); else $("#ph").outerHTML = '<p class="muted">No shareholding data.</p>';
  $("#pl").append(table(d.pledges || [], [{ key: "broadcast", label: "Disclosed" }, numCol("promoter_pct", "Promoter %", 2), numCol("pledged_of_promoter", "% of promoter pledged", 2), numCol("pledged_of_total", "% of total", 2)]));
  $("#it").append(table(d.insider || [], [{ key: "trade_date", label: "Date" }, { key: "person", label: "Person" }, { key: "category", label: "Category" },
    { key: "side", label: "Side" }, numCol("qty", "Qty", 0), { key: "value", label: "Value ₹", num: true, render: (r) => fmt(r.value, 0) }, { key: "mode", label: "Mode" }], { sortKey: "trade_date" }));
  $("#dl").append(table(d.deals || [], [{ key: "date", label: "Date" }, { key: "kind", label: "Type" }, { key: "client", label: "Client" }, { key: "side", label: "Side" }, numCol("qty", "Qty", 0), numCol("price", "Price", 2)], { sortKey: "date" }));
}

function tabNews(d) {
  const T = $("#tab");
  T.innerHTML = `<div class="grid g2"><div class="card"><h2>Exchange announcements</h2><div id="an"></div></div><div class="card"><h2>News</h2><div id="nw"></div></div></div>
    <div class="card" style="margin-top:16px"><h2>Credit ratings</h2><div id="cr"></div></div>`;
  const sent = (v) => (isNum(v) ? `<span class="${v > 0.05 ? "up" : v < -0.05 ? "down" : "muted"}">${fmt(v, 2)}</span>` : "—");
  $("#an").append(table(d.announcements || [], [{ key: "dt", label: "Time" }, { key: "category", label: "Filing", wrap: true,
      render: (r) => `<b>${esc(r.category)}</b>${r.ai_summary ? `<br><span class="small">${esc(r.ai_summary)}</span>` : ""}` },
    { key: "event_type", label: "Event" }, { key: "sentiment", label: "Sent.", num: true, render: (r) => sent(r.sentiment) },
    { key: "attachment", label: "", render: (r) => (r.attachment ? `<a href="${esc(r.attachment)}" target="_blank" rel="noopener">PDF ↗</a>` : "") }], { sortKey: "dt" }));
  $("#nw").append(table(d.news || [], [{ key: "published", label: "Time" }, { key: "title", label: "Headline", wrap: true, render: (r) => `<a href="${esc(r.link)}" target="_blank" rel="noopener">${esc(r.title)}</a>${r.ai_summary ? `<br><span class="small muted">${esc(r.ai_summary)}</span>` : ""}` },
    { key: "source", label: "Source" }, { key: "sentiment", label: "Sent.", num: true, render: (r) => sent(r.sentiment) }], { sortKey: "published" }));
  $("#cr").append(table(d.ratings || [], [{ key: "date", label: "Date" }, { key: "agency", label: "Agency" }, { key: "rating", label: "Rating", wrap: true }, { key: "action", label: "Action" }, { key: "outlook", label: "Outlook" }], { sortKey: "date" }));
}

function tabVal(s, d) {
  const T = $("#tab");
  T.innerHTML = `<div class="tiles">
      <div class="tile"><div class="label">P/E now</div><div class="value">${fmt(s.pe)}</div></div>
      <div class="tile"><div class="label">5Y median P/E</div><div class="value">${fmt(s.pe_5y_median)}</div><div class="delta">now ${fmt(s.pe_vs_median_pct, 0, "%")} vs median</div></div>
      <div class="tile"><div class="label">Percentile in own history</div><div class="value">${fmt(s.pe_percentile_hist, 0, "%")}</div></div>
      <div class="tile"><div class="label">Implied FCF growth</div><div class="value">${fmt(s.implied_growth_pct, 1, "%")}</div><div class="delta">reverse DCF</div></div>
    </div>
    <div class="card"><h2>Historical P/E band</h2><p class="muted small">Monthly price ÷ last reported annual EPS (known ~60 days after year-end)</p><div id="pe" class="chart"></div></div>
    <div class="card" style="margin-top:16px"><h2>Fair-value sanity checks</h2>
      <p>Graham number: <b>₹${fmt(s.graham_number, 0)}</b> (${fmt(s.graham_upside_pct, 0, "%")} vs price) ·
      DCF value (10-yr fade, 12% discount, 5% terminal): <b>₹${fmt(s.dcf_value, 0)}</b> (${fmt(s.dcf_upside_pct, 0, "%")})</p>
      <p class="muted small">Simple, transparent models — a sanity check, not a target price.</p></div>`;
  const band = (d.pe_band || []).filter((r) => isNum(r[1]));
  if (band.length < 6) { $("#pe").outerHTML = '<p class="muted">Not enough history for a P/E band.</p>'; return; }
  const vals = band.map((r) => r[1]).slice().sort((a, b) => a - b), median = vals[Math.floor(vals.length / 2)];
  chart($("#pe"), {
    grid: { left: 44, right: 70, top: 16, bottom: 30 },
    tooltip: { trigger: "axis", valueFormatter: (v) => fmt(v, 1) + "×" },
    xAxis: { type: "category", data: band.map((r) => r[0]), boundaryGap: false, ...axisStyle(), splitLine: { show: false } },
    yAxis: { type: "value", scale: true, ...axisStyle() },
    series: [{ name: "P/E", type: "line", data: band.map((r) => r[1]), showSymbol: false, lineStyle: { width: 2, color: css("--s1") }, itemStyle: { color: css("--s1") },
      markLine: { symbol: "none", lineStyle: { color: css("--ink-2"), type: "dashed" }, label: { color: css("--ink-2"), formatter: `median ${fmt(median, 1)}×` }, data: [{ yAxis: median }] } }],
  });
}

function tabPeers(s) {
  const peers = state.summary.stocks.filter((x) => (s.industry ? x.industry === s.industry : true));
  const T = $("#tab");
  T.innerHTML = `<div class="card"><h2>Peers — ${esc(s.industry || "universe")}</h2><div id="pt"></div></div>`;
  $("#pt").append(table(peers, [{ key: "symbol", label: "Stock", render: (r) => (r.symbol === s.symbol ? `<b>${stockLink(r.symbol)}</b>` : stockLink(r.symbol)) },
    { key: "name", label: "Name" }, numCol("mcap_cr", "Mcap ₹Cr", 0), numCol("pe", "P/E"), numCol("pb", "P/B", 2), numCol("roce_pct", "ROCE %"), numCol("roe_pct", "ROE %"),
    numCol("rev_cagr_3y_pct", "Sales CAGR 3Y %"), numCol("debt_equity", "D/E", 2),
    { key: "score_quality", label: "Quality", num: true, render: (r) => scoreBar(r.score_quality) },
    { key: "score_value", label: "Value", num: true, render: (r) => scoreBar(r.score_value) },
    { key: "score_overall", label: "Overall", num: true, render: (r) => scoreBar(r.score_overall) }], { sortKey: "mcap_cr", limit: 40 }));
}
function tabAlerts(d) {
  $("#tab").innerHTML = (d.alerts || []).map(alertCard).join("") || '<p class="muted">No alerts in the last 6 months.</p>';
}

// ---------------- valuation zone (neutral wording: this public page does not say buy or sell)
const sgn = (v) => (isNum(v) ? (v > 0 ? "+" : "") + fmt(v, 0, "%") : "—");
function zoneCard(z) {
  if (!z) return "";
  const lo = Math.min(z.lower_level, z.price) * 0.85, hi = Math.max(z.upper_level, z.price) * 1.12;
  const pos = (v) => Math.max(0, Math.min(100, (v - lo) / (hi - lo) * 100));
  const a = pos(z.lower_level), b = pos(z.upper_level), p = pos(z.price), mid = pos(z.value_mid);
  const cls = { below: "z-below", within: "z-within", above: "z-above", cheap_low_quality: "z-warn" }[z.zone] || "z-within";
  return `<div class="card" style="margin-bottom:16px">
    <div class="row"><h2 style="margin:0">Valuation zone</h2><span class="zone-pill ${cls}">${esc(z.label)}</span>
      <span class="pill">confidence: ${esc(z.confidence)}</span><span class="pill">${z.methods} valuation method${z.methods > 1 ? "s" : ""}</span></div>
    <div class="zonebar" role="img" aria-label="Price ₹${fmt(z.price, 0)} versus value range ₹${fmt(z.lower_level, 0)} to ₹${fmt(z.upper_level, 0)}">
      <div class="seg z-below" style="left:0;width:${a}%"></div>
      <div class="seg z-within" style="left:${a}%;width:${b - a}%"></div>
      <div class="seg z-above" style="left:${b}%;width:${100 - b}%"></div>
      <div class="tick" style="left:${mid}%" title="Middle of value range"></div>
      <div class="marker" style="left:${p}%"><span>Price ₹${fmt(z.price, 0)}</span></div>
    </div>
    <div class="zonelegend">
      <span>Below range · under ₹${fmt(z.lower_level, 0)} (${sgn(z.distance_to_lower_pct)} from price)</span>
      <span>Value range middle ₹${fmt(z.value_mid, 0)}</span>
      <span>Above range · over ₹${fmt(z.upper_level, 0)} (${sgn(z.distance_to_upper_pct)} from price)</span>
    </div>
    <ul class="flags small" style="margin-top:10px">${(z.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
    <p class="small muted">The lower level is the value range minus a ${fmt(z.margin_of_safety_pct, 0)}% margin of safety and needs quality ≥ 55 with no serious red flags.
      Zones describe valuation only — they are not a recommendation to buy or sell.</p></div>`;
}

// ---------------- forecast tab (Quant blueprint Section 12)
function tabForecast(s, d) {
  const T = $("#tab");
  if (!d.forecast) { T.innerHTML = '<p class="muted">No forecast yet - generated by the daily run.</p>'; return; }
  let hz = Object.keys(d.forecast).includes("30d") ? "30d" : Object.keys(d.forecast)[0];
  function draw() {
    disposeCharts();
    const f = d.forecast[hz], mc = f.mc, r = f.risk || {};
    const chg = (x) => (x / f.price - 1) * 100;
    T.innerHTML = zoneCard(d.zones) + `
      <div class="row"><span class="muted">Horizon</span>${Object.keys(d.forecast).map((h) => `<button class="${h === hz ? "" : "ghost"} hz" data-h="${h}">${h === "30d" ? "30 days" : "90 days"}</button>`).join("")}
        <span class="pill">as of ${esc(f.as_of)}</span><span class="pill">${esc(f.method)}</span></div>
      <div class="tiles">
        <div class="tile"><div class="label">Expected return</div><div class="value">${pct(f.expected_return_pct)}</div><div class="delta">vs Nifty ${fmt(f.expected_excess_pct, 1, "%")}</div></div>
        <div class="tile"><div class="label">Median price</div><div class="value">₹${fmt(mc.p50, 2)}</div><div class="delta">${pct(chg(mc.p50))}</div></div>
        <div class="tile"><div class="label">Likely range (10th–90th)</div><div class="value" style="font-size:18px">₹${fmt(mc.p10, 0)} – ₹${fmt(mc.p90, 0)}</div><div class="delta">${fmt(chg(mc.p10), 0, "%")} to ${fmt(chg(mc.p90), 0, "%")}</div></div>
        <div class="tile"><div class="label">Probability of a gain</div><div class="value">${fmt(mc.p_gain * 100, 0, "%")}</div><div class="delta">${isNum(f.p_outperform) ? "Beat Nifty: " + fmt(f.p_outperform * 100, 0, "%") : "Loss &gt; 10%: " + fmt(mc.p_loss_10 * 100, 0, "%")}</div></div>
        <div class="tile"><div class="label">Downside risk (95%)</div><div class="value">${fmt(mc.var95_pct, 1, "%")}</div><div class="delta">VaR · average tail loss (CVaR) ${fmt(mc.cvar95_pct, 1, "%")}</div></div>
      </div>
      <div class="grid g2">
        <div class="card"><h2>Distribution of simulated returns</h2><p class="muted small">10,000 Monte Carlo paths · ${esc(f.vol_model)} volatility ${fmt(f.vol_annual_pct, 0, "%")} a year · blue = gain, red = loss</p><div id="dist" class="chart sm"></div></div>
        <div class="card"><h2>Scenarios</h2><div id="scen"></div>
          <h3>What drives the model's view</h3><div id="drv"></div></div>
      </div>
      <div class="grid g2" style="margin-top:16px">
        <div class="card"><h2>Valuation range per method</h2><p class="muted small">Bar = low–high fair value, dot = mid, dashed line = current price</p><div id="valc" class="chart sm"></div><div id="valt"></div></div>
        <div class="card"><h2>Risk (last 12 months)</h2><div id="risk"></div></div>
      </div>
      <div class="card" style="margin-top:16px"><h2>Model transparency</h2>
        <p class="small">${f.model.validated ? "Model" : "Best candidate model"}: <b>${esc(f.model.name || "none")}</b> · ${f.model.validated ? `<span class="up">validated out-of-sample</span> (rank IC ${fmt(f.model.mean_ic, 3)})` : '<span class="down">no ML model passed validation for this horizon</span> — the forecast uses a statistical drift only'} · trained ${esc(f.model.trained || "—")} · beta ${fmt(f.beta, 2)}.
        See <a href="#/models">Models</a> for accuracy and calibration.</p>
        <p class="small muted">A distribution, not a promise. Built from ~5 years of free data on today's Nifty 500 (survivorship bias: failed companies are missing). Not investment advice.</p></div>`;
    T.querySelectorAll(".hz").forEach((b) => b.addEventListener("click", () => { hz = b.dataset.h; draw(); }));
    const edges = mc.hist_edges, mids = mc.hist.map((_, i) => (edges[i] + edges[i + 1]) / 2);
    const total = mc.hist.reduce((a, b) => a + b, 0) || 1;
    chart($("#dist"), {
      grid: { left: 16, right: 16, top: 10, bottom: 34 },
      tooltip: { trigger: "item", formatter: (p) => `${fmt(edges[p.dataIndex], 1)}% to ${fmt(edges[p.dataIndex + 1], 1)}%: <b>${fmt(p.value / total * 100, 1)}%</b> of paths` },
      xAxis: { type: "category", data: mids.map((m) => fmt(m, 0) + "%"), ...axisStyle(), splitLine: { show: false } },
      yAxis: { type: "value", ...axisStyle(), axisLabel: { show: false }, splitLine: { show: false } },
      series: [{ type: "bar", barCategoryGap: "8%", data: mc.hist.map((v, i) => ({ value: v, itemStyle: { color: mids[i] >= 0 ? css("--div-pos") : css("--div-neg"), borderRadius: [3, 3, 0, 0] } })) }],
    });
    $("#scen").append(table(["bull", "base", "bear"].map((k) => ({ k, ...f.scenarios[k] })), [
      { key: "k", label: "Case", render: (r) => `<b>${r.k[0].toUpperCase() + r.k.slice(1)}</b>` }, numCol("price", "Price ₹", 2),
      { key: "return_pct", label: "Return", num: true, render: (r) => pct(r.return_pct) }, { key: "assumption", label: "Assumption", wrap: true }]));
    $("#drv").innerHTML = (f.drivers || []).length && f.model.validated
      ? `<ul class="flags">${f.drivers.map(([n, v]) => `<li>${esc(n)} <span class="${v > 0 ? "up" : "down"}">${v > 0 ? "▲ pushes the forecast up" : "▼ pushes the forecast down"}</span></li>`).join("")}</ul>`
      : '<p class="muted small">No validated ML model for this horizon, so no model drivers are shown.</p>';
    const val = Object.entries(f.valuation || {});
    if (val.length) {
      chart($("#valc"), {
        grid: { left: 130, right: 30, top: 24, bottom: 24 },
        tooltip: { trigger: "item", formatter: (p) => { const v = f.valuation[p.name]; return v ? `<b>${esc(p.name)}</b><br>₹${fmt(v[0], 0)} – ₹${fmt(v[2], 0)} (mid ₹${fmt(v[1], 0)})` : ""; } },
        xAxis: { type: "value", scale: true, ...axisStyle() },
        yAxis: { type: "category", data: val.map((v) => v[0]), ...axisStyle(), splitLine: { show: false } },
        series: [
          { type: "bar", stack: "r", data: val.map((v) => v[1][0]), itemStyle: { color: "transparent" }, silent: true, tooltip: { show: false } },
          { type: "bar", stack: "r", barWidth: 10, data: val.map((v) => v[1][2] - v[1][0]), itemStyle: { color: css("--s1"), opacity: 0.35, borderRadius: 4 },
            markLine: { symbol: "none", lineStyle: { color: css("--ink"), type: "dashed" }, label: { formatter: `price ₹${fmt(f.price, 0)}`, color: css("--ink-2") }, data: [{ xAxis: f.price }] } },
          { type: "scatter", data: val.map((v) => v[1][1]), symbolSize: 10, itemStyle: { color: css("--s1"), borderColor: css("--surface"), borderWidth: 2 } },
        ],
      });
      $("#valt").append(table(val.map(([k, v]) => ({ k, lo: v[0], mid: v[1], hi: v[2], note: v[3] })), [{ key: "k", label: "Method" },
        numCol("lo", "Low ₹", 0), numCol("mid", "Mid ₹", 0), numCol("hi", "High ₹", 0), { key: "note", label: "Assumptions", wrap: true }]));
    } else $("#valc").outerHTML = '<p class="muted">Not enough data for valuation ranges.</p>';
    const R = [["Annual return", r.ann_return_pct, 1, "%"], ["Volatility", r.ann_vol_pct, 1, "%"], ["Sharpe ratio", r.sharpe, 2, ""], ["Sortino ratio", r.sortino, 2, ""],
      ["Max drawdown", r.max_drawdown_pct, 1, "%"], ["1-day VaR 95%", r.var95_1d_pct, 2, "%"], ["1-day CVaR 95%", r.cvar95_1d_pct, 2, "%"],
      ["Beta vs Nifty", r.beta_1y, 2, ""], ["Treynor ratio", r.treynor, 3, ""], ["Information ratio", r.information_ratio, 2, ""]];
    $("#risk").append(table(R.map(([m, v, dd, suf]) => ({ m, v: fmt(v, dd, suf) })), [{ key: "m", label: "Measure" }, { key: "v", label: "Value", num: true, sort: () => 0 }]));
  }
  draw();
}

// ---------------- models page (Quant blueprint Section 9)
async function modelsPage() {
  const M = await getJSON("data/models.json");
  const H = Object.keys(M.horizons || {}).sort();
  app.innerHTML = `<h1>Model performance</h1>
    <p class="muted">Every model is tested walk-forward: trained only on the past, then scored on later months it never saw. Target = stock return minus Nifty return. Last trained ${esc(M.trained || "—")}.</p>
    ${H.length ? "" : '<p class="muted">Models are trained by the weekly run.</p>'}
    ${H.map((h) => `<div class="card" style="margin-bottom:16px"><h2>${h === "30d" ? "30-day" : "90-day"} horizon</h2><div id="mt_${h}"></div>
      <div class="grid g2" style="margin-top:12px"><div><h3>Rank IC by month (best model)</h3><div id="ic_${h}" class="chart sm"></div></div>
      <div><h3>Calibration — predicted vs actual chance of beating Nifty</h3><div id="cal_${h}" class="chart sm"></div></div></div></div>`).join("")}
    <div class="card"><h2>How to read this</h2><p class="small"><b>Rank IC</b>: correlation between the predicted and actual ranking of stocks each month (0 = no skill; 0.03–0.08 is typical of useful equity models).
      <b>t-stat</b>: is the IC reliably above zero (adjusted for overlapping 90-day windows)? <b>Hit rate</b>: share of correct "beats / lags Nifty" calls.
      <b>Top–bottom decile</b>: average excess return of the 10% highest-ranked minus the 10% lowest-ranked stocks.
      A model is used for forecasts only if IC &gt; 0.02 and t &gt; 2; otherwise the site falls back to a statistical forecast and says so.</p>
      <p class="small muted">Limits: ~5 years of free data, today's Nifty 500 only (survivorship bias), no trading costs. Past accuracy does not guarantee future accuracy.</p></div>`;
  H.forEach((h) => {
    const rows = Object.entries(M.horizons[h]).map(([m, x]) => ({ m, ...x }));
    $(`#mt_${h}`).append(table(rows, [
      { key: "m", label: "Model", render: (r) => `<b>${esc(r.m)}</b> ${r.chosen ? '<span class="pill">✓ used</span>' : ""}` },
      numCol("mean_ic", "Rank IC", 3), numCol("ic_tstat", "t-stat", 2),
      { key: "ic_positive_share", label: "Months IC>0", num: true, render: (r) => fmt(isNum(r.ic_positive_share) ? r.ic_positive_share * 100 : null, 0, "%") },
      { key: "hit_rate", label: "Hit rate", num: true, render: (r) => fmt(r.hit_rate * 100, 1, "%") },
      numCol("rmse", "RMSE %", 2), { key: "top_minus_bottom_decile", label: "Top–bottom decile", num: true, render: (r) => pct(r.top_minus_bottom_decile, 2) },
      numCol("brier", "Brier", 3), numCol("n_test_months", "Test months", 0)], { sortKey: "mean_ic" }));
    const best = rows.filter((r) => r.m !== "baseline").sort((a, b) => b.mean_ic - a.mean_ic)[0];
    if (best && best.ic_series && best.ic_series.length) chart($(`#ic_${h}`), {
      grid: { left: 44, right: 16, top: 10, bottom: 30 }, tooltip: { trigger: "axis", valueFormatter: (v) => fmt(v, 3) },
      xAxis: { type: "category", data: best.ic_series.map((x) => x[0]), ...axisStyle(), splitLine: { show: false } },
      yAxis: { type: "value", ...axisStyle() },
      series: [{ name: best.m, type: "bar", data: best.ic_series.map((x) => ({ value: x[1], itemStyle: { color: x[1] >= 0 ? css("--div-pos") : css("--div-neg") } })) }],
    });
    if (best && best.calibration && best.calibration.length) chart($(`#cal_${h}`), {
      grid: { left: 44, right: 16, top: 30, bottom: 40 }, legend: { top: 0, textStyle: { color: css("--ink-2") } },
      tooltip: { trigger: "item", formatter: (p) => (p.seriesName === "Model" ? `Predicted ${fmt(p.value[0] * 100, 0)}% → actual ${fmt(p.value[1] * 100, 0)}%` : "") },
      xAxis: { type: "value", min: 0, max: 1, name: "predicted probability", nameLocation: "middle", nameGap: 24, ...axisStyle() },
      yAxis: { type: "value", min: 0, max: 1, ...axisStyle() },
      series: [{ name: "Perfect calibration", type: "line", data: [[0, 0], [1, 1]], showSymbol: false, lineStyle: { color: css("--axis"), type: "dashed", width: 1.5 } },
        { name: "Model", type: "line", data: best.calibration.map((c) => [c[1], c[2]]), symbolSize: 9, lineStyle: { color: css("--s1"), width: 2 }, itemStyle: { color: css("--s1") } }],
    });
  });
}

// ---------------- screener
function compileFormula(formula) {
  const A = state.summary.aliases;
  const fields = new Set(Object.keys(state.summary.stocks[0] || {}));
  let expr = formula;
  Object.keys(A).sort((a, b) => b.length - a.length).forEach((alias) => {
    const rx = new RegExp(`(?<![\\w"])${alias.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&")}(?![\\w"])`, "gi");
    expr = expr.replace(rx, `v("${A[alias]}")`);
  });
  expr = expr.split(/(v\("[a-z0-9_]+"\))/).map((part, i) => {
    if (i % 2) return part;
    return part.replace(/\bAND\b/gi, " && ").replace(/\bOR\b/gi, " || ").replace(/\bNOT\b/gi, " ! ")
      .replace(/\b([a-z_][a-z0-9_]*)\b/g, (w) => {
        if (!fields.has(w)) throw new Error(`Unknown field: ${w}`);
        return `v("${w}")`;
      })
      .replace(/(?<![<>=!])=(?!=)/g, "==");
  }).join("");
  const stripped = expr.replace(/v\("[a-z0-9_]+"\)/g, "");
  if (!/^[\s\d.()<>=!&|+\-*/]*$/.test(stripped)) throw new Error("Formula contains unsupported characters");
  // eslint-disable-next-line no-new-func
  const fn = new Function("v", `return (${expr});`);
  return (row) => fn((k) => (isNum(row[k]) ? row[k] : NaN));
}
function screener() {
  const P = state.summary.presets;
  const saved = (() => { try { return localStorage.getItem("screen") || ""; } catch (e) { return ""; } })();
  app.innerHTML = `<h1>Screener</h1>
    <div class="card"><div class="row"><label>Preset <select id="preset"><option value="">(custom)</option>${Object.keys(P).map((k) => `<option>${esc(k)}</option>`).join("")}</select></label>
      <button id="run">Run</button><button id="csv" class="ghost">Export CSV</button><span id="count" class="muted"></span></div>
      <textarea id="formula" rows="2">${esc(saved || "ROCE > 20 AND Debt/Equity < 0.5 AND Sales CAGR 3Y > 15 AND Pledge = 0")}</textarea>
      <details style="margin-top:8px"><summary>Available fields &amp; syntax</summary><p class="small">${Object.keys(state.summary.aliases).sort().map((a) => `<code>${esc(a)}</code>`).join(", ")}</p>
      <p class="small muted">Operators: &gt; &lt; &gt;= &lt;= = !=, AND, OR, NOT, parentheses. Raw metric names (e.g. roce_pct) also work. Saved screens with alerts live in the Python app / database.</p></details>
      <div id="ferr" class="err"></div></div>
    <div class="card" style="margin-top:16px"><div id="res"></div></div>`;
  let lastRows = [];
  const cols = [{ key: "symbol", label: "Stock", render: (r) => stockLink(r.symbol) }, { key: "name", label: "Name" }, { key: "industry", label: "Industry" },
    numCol("price", "Price", 2), numCol("mcap_cr", "Mcap ₹Cr", 0), numCol("pe", "P/E"), numCol("roce_pct", "ROCE %"), numCol("roe_pct", "ROE %"),
    numCol("rev_cagr_3y_pct", "Sales CAGR 3Y %"), numCol("debt_equity", "D/E", 2), numCol("pledge_pct", "Pledge %", 1), numCol("piotroski", "F-score", 0),
    numCol("red_flag_count", "Flags", 0), { key: "score_overall", label: "Overall", num: true, render: (r) => scoreBar(r.score_overall) }];
  function run() {
    const f = $("#formula").value;
    try { localStorage.setItem("screen", f); } catch (e) { /* storage unavailable */ }
    $("#ferr").textContent = "";
    try {
      const test = compileFormula(f);
      lastRows = state.summary.stocks.filter((r) => { try { return !!test(r); } catch (e) { return false; } });
      $("#count").textContent = `${lastRows.length} stocks match`;
      $("#res").innerHTML = "";
      $("#res").append(table(lastRows, cols, { sortKey: "score_overall" }));
    } catch (e) { $("#ferr").textContent = "Formula error: " + e.message; }
  }
  $("#preset").addEventListener("change", (e) => { if (P[e.target.value]) { $("#formula").value = P[e.target.value]; run(); } });
  $("#run").addEventListener("click", run);
  $("#formula").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) run(); });
  $("#csv").addEventListener("click", () => {
    const keys = ["symbol", "name", "industry", "price", "mcap_cr", "pe", "roce_pct", "roe_pct", "rev_cagr_3y_pct", "debt_equity", "pledge_pct", "piotroski", "red_flag_count", "score_overall"];
    const csv = [keys.join(",")].concat(lastRows.map((r) => keys.map((k) => JSON.stringify(r[k] ?? "")).join(","))).join("\n");
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(new Blob([csv], { type: "text/csv" })), download: "screen.csv" });
    a.click();
  });
  run();
}

// ---------------- alerts
async function alertsPage() {
  state.alerts = state.alerts || (await getJSON("data/alerts.json"));
  const all = state.alerts.alerts, cats = [...new Set(all.map((a) => a.category).filter(Boolean))].sort();
  app.innerHTML = `<h1>Alerts</h1>
    <div class="card"><div class="row">
      <label><input type="checkbox" value="P1" class="pri" checked> P1</label><label><input type="checkbox" value="P2" class="pri" checked> P2</label><label><input type="checkbox" value="P3" class="pri"> P3</label>
      <select id="cat"><option value="">All categories</option>${cats.map((c) => `<option>${esc(c)}</option>`).join("")}</select>
      <select id="days"><option value="1">Last 24 h</option><option value="7" selected>Last 7 days</option><option value="30">Last 30 days</option></select>
      <label><input type="checkbox" id="mine"> Only my watchlist</label><span id="ac" class="muted"></span></div></div>
    <div class="grid g2" style="margin-top:16px"><div id="feed"></div>
    <div><div class="card"><h2>Alert outcome tracking</h2><p class="muted small">Average price move after each type of alert — prune rules whose alerts aren't useful.</p><div id="out"></div></div></div></div>`;
  function draw() {
    const pr = new Set([...document.querySelectorAll(".pri:checked")].map((x) => x.value));
    const cat = $("#cat").value, days = +$("#days").value, mine = $("#mine").checked, tr = tracked();
    const cut = new Date(Date.now() - days * 86400000).toISOString().slice(0, 10);
    const f = all.filter((a) => pr.has(a.priority) && (!cat || a.category === cat) && a.created_at >= cut && (!mine || tr.has(a.symbol)));
    $("#ac").textContent = `${f.length} alerts`;
    $("#feed").innerHTML = f.slice(0, 150).map(alertCard).join("") || '<p class="muted">No alerts match.</p>';
  }
  app.querySelectorAll("input, select").forEach((el) => el.addEventListener("change", draw));
  draw();
  $("#out").append(state.alerts.outcomes.length ? table(state.alerts.outcomes, [{ key: "rule", label: "Rule" }, numCol("count", "Alerts", 0),
    { key: "ret_1d", label: "1D", num: true, render: (r) => pct(r.ret_1d, 2) }, { key: "ret_1m", label: "1M", num: true, render: (r) => pct(r.ret_1m) },
    { key: "ret_3m", label: "3M", num: true, render: (r) => pct(r.ret_3m) }], { sortKey: "count" })
    : Object.assign(document.createElement("p"), { className: "muted", textContent: "Outcomes appear once alerts are at least a day old." }));
}

// ---------------- compare
async function compare(query) {
  const pre = (new URLSearchParams(query).get("s") || [...tracked()].slice(0, 3).join(",")).split(",").filter((s) => state.bySym[s]).slice(0, 5);
  app.innerHTML = `<h1>Compare</h1><div class="card"><div class="row">
      ${[0, 1, 2, 3, 4].map((i) => `<input class="cmp" list="symbols" placeholder="Stock ${i + 1}" value="${esc(pre[i] || "")}" style="width:150px">`).join("")}
      <button id="go">Compare</button></div></div>
    <div class="card" style="margin-top:16px"><h2>1-year performance (rebased to 100)</h2><div id="rc" class="chart"></div></div>
    <div class="card" style="margin-top:16px"><div id="ct"></div></div>`;
  $("#go").addEventListener("click", () => {
    const s = [...document.querySelectorAll(".cmp")].map((x) => x.value.trim().toUpperCase()).filter((x) => state.bySym[x]);
    location.hash = `#/compare?s=${s.join(",")}`;
  });
  if (!pre.length) return;
  const rows = [];
  Object.entries(state.summary.metric_groups).forEach(([g, items]) => items.forEach(([lab, k, dd, suf]) => {
    if (pre.some((s) => isNum(state.bySym[s][k]))) rows.push({ g, m: lab, ...Object.fromEntries(pre.map((s) => [s, fmt(state.bySym[s][k], dd, suf)])) });
  }));
  [["Quality", "score_quality"], ["Growth", "score_growth"], ["Value", "score_value"], ["Momentum", "score_momentum"], ["Safety", "score_safety"],
    ["Governance", "score_governance"], ["Overall", "score_overall"]].forEach(([lab, k]) =>
    rows.push({ g: "Scores", m: lab, ...Object.fromEntries(pre.map((s) => [s, fmt(state.bySym[s][k], 0)])) }));
  $("#ct").append(table(rows, [{ key: "g", label: "Group" }, { key: "m", label: "Metric" }, ...pre.map((s) => ({ key: s, label: s, num: true, sort: () => 0 }))]));
  const det = await Promise.all(pre.map((s) => getJSON(`data/stocks/${encodeURIComponent(s)}.json`).catch(() => ({}))));
  const cut = new Date(Date.now() - 366 * 86400000).toISOString().slice(0, 10);
  const slots = ["--s1", "--s2", "--s3", "--s4", "--s5"];
  const series = det.map((d, i) => {
    const p = (d.prices || []).filter((r) => r[0] >= cut && isNum(r[4]));
    const base = p.length ? p[0][4] : null;
    return { name: pre[i], type: "line", showSymbol: false, data: p.map((r) => [r[0], base ? +(r[4] / base * 100).toFixed(2) : null]),
      lineStyle: { width: 2, color: css(slots[i]) }, itemStyle: { color: css(slots[i]) },
      endLabel: { show: true, formatter: "{a}", color: css("--ink") }, labelLayout: { moveOverlap: "shiftY" } };
  });
  chart($("#rc"), {
    grid: { left: 44, right: 90, top: 30, bottom: 30 }, legend: { top: 0, textStyle: { color: css("--ink-2") } },
    tooltip: { trigger: "axis", valueFormatter: (v) => fmt(v, 1) },
    xAxis: { type: "time", ...axisStyle(), splitLine: { show: false } }, yAxis: { type: "value", scale: true, ...axisStyle() }, series,
  });
}

// ---------------- calendar / learn
async function calendarPage() {
  state.calendar = state.calendar || (await getJSON("data/calendar.json"));
  app.innerHTML = `<h1>Calendar</h1><div class="row"><label><input type="checkbox" id="mine"> Only my watchlist</label></div>
    <div class="grid g2"><div class="card"><h2>Board meetings / results dates</h2><div id="bm"></div></div>
    <div class="card"><h2>Dividends, splits, bonuses, buybacks</h2><div id="ca"></div></div></div>`;
  function draw() {
    const mine = $("#mine").checked, tr = tracked(), keep = (r) => !mine || tr.has(r.symbol);
    $("#bm").innerHTML = ""; $("#ca").innerHTML = "";
    $("#bm").append(table(state.calendar.meetings.filter(keep), [{ key: "date", label: "Date" }, { key: "symbol", label: "Stock", render: (r) => stockLink(r.symbol) }, { key: "purpose", label: "Purpose", wrap: true }], { sortKey: "date", dir: 1, limit: 300 }));
    $("#ca").append(table(state.calendar.actions.filter(keep), [{ key: "ex_date", label: "Ex-date" }, { key: "record_date", label: "Record" }, { key: "symbol", label: "Stock", render: (r) => stockLink(r.symbol) }, { key: "subject", label: "Action", wrap: true }], { sortKey: "ex_date", dir: 1, limit: 300 }));
  }
  $("#mine").addEventListener("change", draw);
  draw();
}
function learn() {
  const G = state.summary.glossary, F = state.summary.freshness || {};
  app.innerHTML = `<h1>Learn</h1><div class="card">${Object.entries(G).map(([k, v]) => `<p><b>${esc(k)}</b> — ${esc(v)}</p>`).join("")}</div>
    <div class="card" style="margin-top:16px"><h2>Data freshness</h2><div id="fr"></div>
    <p class="small muted">Sources (all free): NSE public APIs &amp; archives, Yahoo Finance, news RSS (Economic Times, Mint, Business Standard, Business Line, RBI, Google News). Updated automatically by GitHub Actions.</p></div>`;
  $("#fr").append(table(Object.entries(F).map(([k, v]) => ({ k, v })), [{ key: "k", label: "Source" }, { key: "v", label: "Last updated" }], { sortKey: "k", dir: 1 }));
}

// ---------------------------------------------------------------- router
async function route() {
  disposeCharts();
  const h = location.hash.replace(/^#/, "") || "/";
  const [path, query] = h.split("?");
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.getAttribute("href") === "#" + path || (path === "/" && a.getAttribute("href") === "#/")));
  try {
    await load();
    if (path.startsWith("/stock/")) await stockPage(decodeURIComponent(path.slice(7)).toUpperCase(), query || "");
    else if (path === "/screener") screener();
    else if (path === "/alerts") await alertsPage();
    else if (path === "/compare") await compare(query || "");
    else if (path === "/calendar") await calendarPage();
    else if (path === "/learn") learn();
    else if (path === "/models") await modelsPage();
    else await dashboard();
    window.scrollTo(0, 0);
  } catch (e) {
    app.innerHTML = `<p class="err">Could not load data: ${esc(e.message)}</p><p class="muted">The site data is generated by the GitHub Actions workflow; it appears after the first successful run.</p>`;
  }
}
window.addEventListener("hashchange", route);
$("#search").addEventListener("change", (e) => {
  const v = e.target.value.trim().toUpperCase();
  if (state.bySym[v]) { location.hash = `#/stock/${v}`; e.target.value = ""; }
});
(function theme() {
  let t = null;
  try { t = localStorage.getItem("theme"); } catch (e) { /* ignore */ }
  if (t) document.documentElement.dataset.theme = t;
  $("#theme").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme === "dark" || (!document.documentElement.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
    const next = dark ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch (e) { /* ignore */ }
    route();
  });
})();
route();
