/* MRI Safety Incident Monitor: static dashboard over data/incidents.json (built nightly by export/export.py). */
"use strict";

const C = { ID: 0, SRC: 1, RT: 2, IDATE: 3, YEAR: 4, RDATE: 5, CTRY: 6, MANU: 7, MRAW: 8, DEV: 9, STAT: 10,
  CAT: 11, DCLS: 12, IMPL: 13, HAZ: 14, OUT: 15, TIM: 16, SUM: 17, LINK: 18, DBID: 19, AREA: 20, STUDY: 21, TITLE: 22, LINKED: 23 };
// Scientific publications (PubMed) share the table but are not incident reports (Thomas, 2026-12-10):
// hidden by the default Record type selection, never counted in the incident tiles, drawn in their own colour.
const PUB = "Scientific Publication", PUB_SERIES = "Scientific publications";
const STUDY_ORDER = ["Case Report", "Case Series", "Clinical Study", "Phantom / Lab / Simulation Study", "Review / Guideline",
  "Other", "Not classified", "Not a publication", "Awaiting LLM analysis"];
let pubCode = -1;
// Linked records (Thomas, 2026-12-10): records that very likely describe the same incident or field action are
// counted once by default (the best record of each group that passes the filters is kept); a tick box shows all.
const TYPE_RANK = { "Incident Report": 0, "Recall / FSN": 1, "Field Safety Notice": 1, "Recall": 2, "Scientific Publication": 3 };
let groupOf = [], idIndex = new Map(), linkedHiddenN = 0;
const AWAIT = "Awaiting LLM analysis";
const MUTED = new Set([AWAIT, "No medical device", "Not classified", "Not stated", "Unknown", "No device involved",
  "No device involved (scanner only)", "No device (scanner only)", "Not a publication"]);

// Hazard identity colours: fixed order from the validated palette, greys for the non-data states.
const HAZ_ORDER = ["Malfunction", "Heating", "Mechanical (Force/Torque)", "Others", "Not classified", AWAIT];
const HAZ_COLOR = { "Malfunction": "var(--s1)", "Heating": "var(--s2)", "Mechanical (Force/Torque)": "var(--s3)",
  "Others": "var(--s4)", "Not classified": "var(--muted-1)", [AWAIT]: "var(--muted-2)", [PUB_SERIES]: "var(--pub)" };
const OUTCOME_ORDER = ["Fatal", "Irreversible Harm", "Reversible Harm", "Minor Reversible Harm", "No Harm", "Unknown", AWAIT];
const DCLASS_ORDER = ["Active Implant", "Non-Active Implant", "Active Non-Implanted", "Non-Active Non-Implanted",
  "No device (scanner only)", "Not classified", AWAIT];
// implant = two shades of blue, non-implant = two shades of aqua, so implant vs non-implant still reads at a glance
const DCLASS_COLOR = { "Active Implant": "var(--s1)", "Non-Active Implant": "var(--s1-light)",
  "Active Non-Implanted": "var(--s3)", "Non-Active Non-Implanted": "var(--s3-light)" };
const AREA_ORDER = ["Neurological", "Cardiovascular", "Hearing", "Skeletal", "Muscular", "External / Body Worn", "Other",
  "Not Stated", "No medical device", "Not classified", AWAIT];
const DCLASS_SHORT = { "Active Implant": "Active implant", "Non-Active Implant": "Non-active implant",
  "Active Non-Implanted": "Active non-implant", "Non-Active Non-Implanted": "Non-active non-implant",
  "No device (scanner only)": "No device" };
const STATUS_ORDER = ["MRI-related", "Not MRI-related"];
// Records awaiting LLM analysis are not shown in filters, charts or the list (Thomas, 2026-12-10); only their count is.
// These dimensions come from the source itself, so they also narrow that count.
const SOURCE_DIMS = new Set(["source", "type", "country", "manufacturer"]);
const isPub = r => r[C.RT] === pubCode;
let awaitingN = 0, awaitCode = -1, analysedTotal = 0;
// Tiles are relative to confirmed MRI incidents (Thomas, 2026-12-12): regulator records the LLM confirmed as
// MRI-related; linked duplicates counted once unless the tick box shows all. Publications are never incidents.
let confirmedTotal = 0, confirmedAll = 0, yesCode = -1;
// device-related vs not (Thomas, 2026-12-12): not device-related = scanner only + non-medical objects
const CAT_DEVICE = "Medical Device Incident", CAT_SCANNER = "Scanner-Based Incident Only",
  CAT_OBJECT = "Non-Medical Device Incident (External Devices)";

let regionNames = null;
try { regionNames = new Intl.DisplayNames(["en"], { type: "region" }); } catch (e) { /* old browser */ }
function countryName(code) {
  if (!/^[A-Z]{2}$/.test(code)) return code;
  if (code === "XK") return "Kosovo";
  try { return (regionNames && regionNames.of(code)) || code; } catch (e) { return code; }
}

// Filter dimensions (multi-selects). Order here = order in the filter row.
const DIMS = [
  { key: "status", label: "MRI relevance", col: C.STAT, dict: "status", order: STATUS_ORDER },
  { key: "source", label: "Source", col: C.SRC, dict: "source" },
  { key: "type", label: "Record type", col: C.RT, dict: "recordType" },
  { key: "study", label: "Study type", col: C.STUDY, dict: "studyType", order: STUDY_ORDER },
  { key: "country", label: "Country", col: C.CTRY, dict: "country", fmt: countryName, search: true },
  { key: "manufacturer", label: "Manufacturer", col: C.MANU, dict: "manufacturer", search: true },
  { key: "deviceClass", label: "Device class", col: C.DCLS, dict: "deviceClass", order: DCLASS_ORDER },
  { key: "area", label: "Area of use", col: C.AREA, dict: "area", order: AREA_ORDER },
  { key: "hazard", label: "Category", col: C.HAZ, dict: "hazard", order: HAZ_ORDER },
  { key: "outcome", label: "Outcome", col: C.OUT, dict: "outcome", order: OUTCOME_ORDER },
];
const DIM = Object.fromEntries(DIMS.map(d => [d.key, d]));

let D = null;              // loaded dataset
let hay = [];              // lowercase search text per row
const state = { sel: {}, q: "", showPending: false, showLinked: false, preset: "all", d0: "", d1: "", sort: "date", dir: -1, page: 0 };
let dkey = [], dprec = [];   // per row: comparable date (YYYY-MM-DD, missing parts = 01) and its precision (y/m/d)

// Time frame presets: from-date relative to today, open end.
const PRESETS = [
  ["all", "All time"], ["30d", "Last 30 days"], ["90d", "Last 90 days"], ["12m", "Last 12 months"],
  ["ytd", "This year"], ["3y", "Last 3 years"], ["5y", "Last 5 years"], ["10y", "Last 10 years"], ["custom", "Custom dates…"],
];
const iso = d => d.toISOString().slice(0, 10);
function presetRange(p) {
  const t = new Date(), d = new Date(Date.UTC(t.getFullYear(), t.getMonth(), t.getDate()));
  const back = { "30d": () => d.setUTCDate(d.getUTCDate() - 30), "90d": () => d.setUTCDate(d.getUTCDate() - 90),
    "12m": () => d.setUTCFullYear(d.getUTCFullYear() - 1), "3y": () => d.setUTCFullYear(d.getUTCFullYear() - 3),
    "5y": () => d.setUTCFullYear(d.getUTCFullYear() - 5), "10y": () => d.setUTCFullYear(d.getUTCFullYear() - 10),
    "ytd": () => d.setUTCMonth(0, 1) }[p];
  if (!back) return null;
  back();
  return [iso(d), ""];
}
function rowDate(r) {
  const now = new Date().getFullYear();
  for (const v of [r[C.IDATE], r[C.RDATE]]) {
    const m = /^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?/.exec(v || "");
    if (m && +m[1] >= 1980 && +m[1] <= now) return [`${m[1]}-${m[2] || "01"}-${m[3] || "01"}`, m[3] ? "d" : m[2] ? "m" : "y"];
  }
  return ["", ""];
}
let matched = [];          // indices of rows passing every filter
let dimCounts = {};        // dim key -> counts per code, with every filter except that dim
const shardCache = new Map();

// ------------------------------------------------------------------ helpers
const SVGNS = "http://www.w3.org/2000/svg";
function h(tag, attrs, ...kids) {
  const el = tag.startsWith("svg:") ? document.createElementNS(SVGNS, tag.slice(4)) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}
const fmt = n => n.toLocaleString("en-US");
const pct = (a, b) => b ? `${a < b ? Math.min(99, Math.round(100 * a / b)) : 100}%` : "0%";
function compact(n) { return n >= 10000 ? `${Math.round(n / 1000)}K` : fmt(n); }
function niceStep(max, target = 4) {
  const raw = max / target, p = Math.pow(10, Math.floor(Math.log10(raw || 1)));
  for (const m of [1, 2, 2.5, 5, 10]) if (raw <= m * p) return m * p;
  return 10 * p;
}
function label(dim, code) { const v = D.dicts[dim.dict][code]; return dim.fmt ? dim.fmt(v) : v; }
function codeOf(dict, value) { return D.dicts[dict].indexOf(value); }

// ------------------------------------------------------------------ load
async function load() {
  const res = await fetch("data/incidents.json", { cache: "no-cache" });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  D = await res.json();
  if (!D.dicts.studyType) { D.dicts.studyType = ["Not a publication"]; for (const r of D.rows) r[C.STUDY] = 0; }
  pubCode = codeOf("recordType", PUB);
  buildGroups();
  for (const r of D.rows) { const [k, p] = rowDate(r); dkey.push(k); dprec.push(p); }
  awaitCode = codeOf("status", AWAIT);
  analysedTotal = D.rows.reduce((n, r) => n + (r[C.STAT] !== awaitCode), 0);
  yesCode = codeOf("status", "MRI-related");
  { const groups = new Set();
    D.rows.forEach((r, i) => {
      if (r[C.STAT] !== yesCode || isPub(r)) return;
      confirmedAll++;
      if (groupOf[i] >= 0) groups.add(groupOf[i]); else confirmedTotal++;
    });
    confirmedTotal += groups.size; }
  hay = D.rows.map(r => [r[C.ID], r[C.DEV], r[C.MRAW], D.dicts.manufacturer[r[C.MANU]], r[C.SUM], r[C.DBID], r[C.TITLE]]
    .filter(Boolean).join(" \u0001 ").toLowerCase());
  const exported = new Date(D.exported);
  document.getElementById("asof").textContent =
    `${fmt(D.rows.reduce((n, r) => n + !isPub(r), 0))} records from ${D.dicts.source.filter(s => !/\(literature\)$/.test(s)).length} regulator databases`
    + (pubCode >= 0 ? ` · ${fmt(D.rows.reduce((n, r) => n + isPub(r), 0))} scientific publications (kept separate)` : "")
    + ` · data updated ${exported.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })}`;
  document.getElementById("footMeta").textContent = `Data export: ${D.exported}.`;
  for (const d of DIMS) state.sel[d.key] = new Set();
  readHash(true);
  buildFilters();
  buildLayout();
  update();
  const id = new URLSearchParams(location.hash.slice(1)).get("id");
  if (id) { const i = D.rows.findIndex(r => r[C.ID] === id); if (i >= 0) openDetail(i); }
}

function buildGroups() {
  // union-find over linked ids; group id = index of the root row
  D.rows.forEach((r, i) => idIndex.set(r[C.ID], i));
  const parent = D.rows.map((_, i) => i);
  const find = i => { while (parent[i] !== i) { parent[i] = parent[parent[i]]; i = parent[i]; } return i; };
  D.rows.forEach((r, i) => { for (const id of r[C.LINKED] || []) { const j = idIndex.get(id); if (j != null) parent[find(i)] = find(j); } });
  groupOf = D.rows.map((r, i) => (r[C.LINKED] && r[C.LINKED].length ? find(i) : -1));
}
function rankOf(i) {
  const r = D.rows[i], t = TYPE_RANK[D.dicts.recordType[r[C.RT]]];
  return [t == null ? 9 : t, r[C.RDATE] || "9999", r[C.ID]];
}
function better(a, b) {   // true if row a should represent the group instead of row b
  const x = rankOf(a), y = rankOf(b);
  for (let k = 0; k < 3; k++) if (x[k] !== y[k]) return x[k] < y[k];
  return false;
}

// ------------------------------------------------------------------ URL state
function writeHash() {
  const p = new URLSearchParams();
  if (state.q) p.set("q", state.q);
  if (state.showPending) p.set("pending", "1");
  if (state.showLinked) p.set("linked", "1");
  if (state.preset !== "all" && state.preset !== "custom") p.set("time", state.preset);
  else if (state.preset === "custom") { if (state.d0) p.set("from", state.d0); if (state.d1) p.set("to", state.d1); }
  for (const d of DIMS) {
    const s = state.sel[d.key];
    if (isDefault(d.key, s)) continue;
    if (s.size === 0 && defaultSel(d.key).size) { p.set(d.key, "all"); continue; }
    if (s.size) p.set(d.key, [...s].map(c => D.dicts[d.dict][c]).join("|"));
  }
  const id = new URLSearchParams(location.hash.slice(1)).get("id");
  if (id) p.set("id", id);
  history.replaceState(null, "", p.toString() ? `#${p}` : location.pathname + location.search);
}
function defaultStatus() {
  return new Set(["MRI-related"].map(v => codeOf("status", v)).filter(c => c >= 0));
}
function defaultType() {   // every record type except scientific publications
  return pubCode < 0 ? new Set() : new Set(D.dicts.recordType.map((_, c) => c).filter(c => c !== pubCode));
}
function defaultSel(key) { return key === "status" ? defaultStatus() : key === "type" ? defaultType() : new Set(); }
function isDefault(key, s) { const d = defaultSel(key); return d.size > 0 && s.size === d.size && [...d].every(c => s.has(c)); }
function isDefaultStatus(s) { return isDefault("status", s); }
function readHash(initial) {
  const p = new URLSearchParams(location.hash.slice(1));
  state.q = p.get("q") || "";
  state.showPending = p.get("pending") === "1";
  state.showLinked = p.get("linked") === "1";
  const tp = p.get("time"), f = p.get("from") || "", to = p.get("to") || "";
  const okDate = v => /^\d{4}(-\d{2}-\d{2})?$/.test(v) ? (v.length === 4 ? null : v) : "";
  if (tp && presetRange(tp)) { state.preset = tp; [state.d0, state.d1] = presetRange(tp); }
  else if (f || to) {
    state.preset = "custom";
    // year-only values (old links: from=2015&to=2020) become whole years
    state.d0 = okDate(f) === null ? `${f}-01-01` : okDate(f);
    state.d1 = okDate(to) === null ? `${to}-12-31` : okDate(to);
  } else { state.preset = "all"; state.d0 = state.d1 = ""; }
  for (const d of DIMS) {
    const v = p.get(d.key);
    state.sel[d.key] = new Set();
    if (!v) { state.sel[d.key] = defaultSel(d.key); continue; }
    if (!v || v === "all") continue;
    for (const name of v.split("|")) { const c = codeOf(d.dict, name); if (c >= 0) state.sel[d.key].add(c); }
  }
  if (initial) document.getElementById("q").value = state.q;
}

// ------------------------------------------------------------------ filtering
function compute() {
  const rows = D.rows, q = state.q.trim().toLowerCase(), terms = q ? q.split(/\s+/) : [];
  const active = DIMS.filter(d => state.sel[d.key].size);
  dimCounts = Object.fromEntries(DIMS.map(d => [d.key, new Array(D.dicts[d.dict].length).fill(0)]));
  matched = []; awaitingN = 0;
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    const pending = r[C.STAT] === awaitCode;
    if (state.d0 || state.d1) {
      const k = dkey[i];
      if (!k || (state.d0 && k < state.d0) || (state.d1 && k > state.d1)) continue;
    }
    if (terms.length) { const s = hay[i]; if (!terms.every(t => s.includes(t))) continue; }
    if (pending && !state.showPending) {
      if (active.every(d => !SOURCE_DIMS.has(d.key) || state.sel[d.key].has(r[d.col]))) awaitingN++;
      continue;
    }
    let fails = 0, failed = null;
    for (const d of active) {
      if (pending && d.key === "status") continue;   // the MRI relevance filter applies to analysed records only
      if (!state.sel[d.key].has(r[d.col])) { fails++; failed = d; if (fails > 1) break; }
    }
    if (fails === 0) {
      matched.push(i);
      if (pending) awaitingN++;
      for (const d of DIMS) dimCounts[d.key][r[d.col]]++;
    } else if (fails === 1) {
      dimCounts[failed.key][r[failed.col]]++;
    }
  }
  // linked records: keep one record per group among the matched rows, unless the tick box shows all
  linkedHiddenN = 0;
  if (!state.showLinked) {
    const best = new Map();
    for (const i of matched) { const g = groupOf[i]; if (g >= 0 && (!best.has(g) || better(i, best.get(g)))) best.set(g, i); }
    if (best.size) {
      matched = matched.filter(i => {
        const g = groupOf[i];
        if (g < 0 || best.get(g) === i) return true;
        linkedHiddenN++;
        if (rows[i][C.STAT] === awaitCode) awaitingN--;
        for (const d of DIMS) dimCounts[d.key][rows[i][d.col]]--;
        return false;
      });
    }
  }
}

function sortMatched() {
  const rows = D.rows, dir = state.dir;
  const key = {
    date: r => r[C.IDATE] || r[C.RDATE] || "",
    source: r => D.dicts.source[r[C.SRC]],
    country: r => countryName(D.dicts.country[r[C.CTRY]]),
    outcome: r => { const i = OUTCOME_ORDER.indexOf(D.dicts.outcome[r[C.OUT]]); return i < 0 ? 99 : i; },
  }[state.sort];
  matched.sort((a, b) => {
    const ka = key(rows[a]), kb = key(rows[b]);
    return ka < kb ? -dir : ka > kb ? dir : a - b;
  });
}

// ------------------------------------------------------------------ filter UI
const msEls = {};
let syncTime = () => {};
function buildFilters() {
  const bar = document.getElementById("filters"), reset = document.getElementById("reset");
  // time frame: preset list + custom from/to dates
  const sel = h("select", { id: "preset", "aria-label": "Time frame" }, PRESETS.map(([v, t]) => h("option", { value: v, text: t })));
  const from = h("input", { type: "date", id: "d0", "aria-label": "From date", min: "1980-01-01" });
  const to = h("input", { type: "date", id: "d1", "aria-label": "To date", min: "1980-01-01" });
  const custom = h("span", { class: "custom" }, from, "–", to);
  const sync = () => {
    sel.value = state.preset; from.value = state.d0; to.value = state.d1;
    custom.hidden = state.preset !== "custom";
    document.getElementById("years").classList.toggle("active", state.preset !== "all");
  };
  sel.addEventListener("change", () => {
    state.preset = sel.value;
    if (sel.value === "all") state.d0 = state.d1 = "";
    else if (sel.value !== "custom") [state.d0, state.d1] = presetRange(sel.value);
    sync(); state.page = 0; update();
    if (sel.value === "custom") from.focus();
  });
  for (const [el, k] of [[from, "d0"], [to, "d1"]]) el.addEventListener("change", () => { state[k] = el.value || ""; state.page = 0; update(); });
  syncTime = sync;
  document.getElementById("years").append("Time frame", sel, custom);
  sync();

  for (const d of DIMS) {
    const det = h("details", { class: "ms" });
    const sum = h("summary", {});
    const panel = h("div", { class: "panel" });
    det.append(sum, panel);
    det.addEventListener("toggle", () => {
      if (det.open) { for (const o of Object.values(msEls)) if (o.det !== det) o.det.open = false; renderPanel(d); }
    });
    bar.insertBefore(det, reset);
    msEls[d.key] = { det, sum, panel, filter: "" };
  }
  document.addEventListener("click", e => {
    for (const o of Object.values(msEls)) if (o.det.open && !o.det.contains(e.target)) o.det.open = false;
  });
  let t;
  document.getElementById("q").addEventListener("input", e => {
    clearTimeout(t); t = setTimeout(() => { state.q = e.target.value; state.page = 0; update(); }, 200);
  });
  reset.addEventListener("click", () => {
    state.q = ""; state.preset = "all"; state.d0 = state.d1 = ""; state.page = 0;
    document.getElementById("q").value = ""; syncTime();
    for (const d of DIMS) state.sel[d.key] = defaultSel(d.key);
    update();
  });
}

function dimCodes(d) {
  const n = D.dicts[d.dict].length, codes = [...Array(n).keys()].filter(c => state.showPending ? d.key !== "status" || D.dicts[d.dict][c] !== AWAIT : D.dicts[d.dict][c] !== AWAIT);
  if (d.order) return codes.sort((a, b) => idx(d.order, D.dicts[d.dict][a]) - idx(d.order, D.dicts[d.dict][b]));
  const cnt = dimCounts[d.key];
  return codes.sort((a, b) => (MUTED.has(D.dicts[d.dict][a]) - MUTED.has(D.dicts[d.dict][b])) || cnt[b] - cnt[a]
    || label(d, a).localeCompare(label(d, b)));
}
function idx(arr, v) { const i = arr.indexOf(v); return i < 0 ? arr.length : i; }

function renderPanel(d) {
  const o = msEls[d.key], panel = o.panel, sel = state.sel[d.key], cnt = dimCounts[d.key];
  panel.replaceChildren();
  if (d.search) {
    const inp = h("input", { type: "search", placeholder: `Find ${d.label.toLowerCase()}`, value: o.filter });
    inp.addEventListener("input", () => { o.filter = inp.value; renderOptions(d, list); });
    panel.append(inp);
    setTimeout(() => inp.focus(), 0);
  }
  panel.append(h("div", { class: "actions" },
    h("button", { type: "button", text: "Clear", onclick: () => { sel.clear(); state.page = 0; update(); renderPanel(d); } }),
    h("span", { text: sel.size ? `${sel.size} selected` : "All" })));
  const list = h("div", {});
  panel.append(list);
  renderOptions(d, list);
}
function renderOptions(d, list) {
  const o = msEls[d.key], sel = state.sel[d.key], cnt = dimCounts[d.key], f = o.filter.toLowerCase();
  list.replaceChildren();
  let shown = 0;
  for (const c of dimCodes(d)) {
    const name = label(d, c);
    if (f && !name.toLowerCase().includes(f)) continue;
    if (!sel.has(c) && cnt[c] === 0 && d.search && !f) continue;   // long lists: hide empty options
    if (++shown > 300) break;
    const cb = h("input", { type: "checkbox" });
    cb.checked = sel.has(c);
    cb.addEventListener("change", () => { cb.checked ? sel.add(c) : sel.delete(c); state.page = 0; update(); });
    list.append(h("label", { class: cnt[c] ? "" : "zero" }, cb, h("span", { text: name }), h("span", { class: "n", text: fmt(cnt[c]) })));
  }
  if (!shown) list.append(h("div", { class: "hint", text: "No matches" }));
}
function renderSummaries() {
  for (const d of DIMS) {
    const o = msEls[d.key], sel = state.sel[d.key];
    let txt;
    if (d.key === "status" && isDefaultStatus(sel)) txt = "MRI-related";
    else if (d.key === "type" && isDefault("type", sel)) txt = "Regulator records";
    else if (!sel.size) txt = "All";
    else if (sel.size === 1) txt = label(d, [...sel][0]);
    else txt = `${sel.size} selected`;
    o.sum.textContent = `${d.label}: ${txt}`;
    o.det.classList.toggle("active", sel.size > 0 && !isDefault(d.key, sel));
    if (o.det.open) { const list = o.panel.lastChild; if (list) renderOptions(d, list); }
  }
}
function toggleSel(dimKey, code, only) {
  const s = state.sel[dimKey];
  if (only) { const was = s.size === 1 && s.has(code); s.clear(); if (!was) s.add(code); }
  else s.has(code) ? s.delete(code) : s.add(code);
  state.page = 0;
  update();
}

// ------------------------------------------------------------------ layout
const cards = {};
function buildLayout() {
  const main = document.getElementById("main");
  main.replaceChildren();
  main.append(h("div", { class: "notice", id: "notice", hidden: true }));
  main.append(h("div", { class: "tiles", id: "tiles" }));
  const grid = h("div", { class: "grid" });
  main.append(grid);
  const add = (key, title, hint, wide) => {
    const body = h("div", { class: "body" });
    const tog = h("button", { class: "toggle", type: "button", text: "Table" });
    const card = h("section", { class: `card${wide ? " wide" : ""}`, "aria-label": title },
      h("div", { class: "card-head" }, h("h2", { text: title }), tog), h("p", { class: "hint", text: hint }), body);
    cards[key] = { card, body, table: false, tog };
    tog.addEventListener("click", () => { cards[key].table = !cards[key].table; tog.textContent = cards[key].table ? "Chart" : "Table"; renderCharts(); });
    grid.append(card);
  };
  add("years", "Records per year, by category", "", true);
  add("deviceClass", "Device class", "Active / non-active, implant / non-implant (EU MDR definitions). Click a bar to filter.");
  add("area", "Area of use", "Body system the involved device is used in; Hearing = hearing implant systems, External / Body Worn = devices the patient wears (insulin pumps, CGMs, hearing aids, patches). Combine with Device class, e.g. Active implant + Hearing.");
  add("hazard", "Category", "What happened to or with the device. Click a bar to filter.");
  add("outcome", "Patient outcome", "As stated or inferred from the report text.");
  add("source", "Source database", "Field safety notices and incident reports by regulator; PubMed for scientific publications.");
  add("study", "Scientific publications by study type", "Shown only when publications are selected (Record type). Studies and case reports, not regulator reports.");
  add("country", "Top countries", "Country where the event happened, or of the reporter.", true);
  const list = h("section", { class: "card wide list", id: "list", "aria-label": "Incident list" });
  main.append(list);
  let rt;
  window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(renderCharts, 150); });
}

function update() {
  compute();
  sortMatched();
  renderSummaries();
  renderTiles();
  renderCharts();
  renderList();
  writeHash();
}

function renderTiles() {
  const rows = D.rows, out = D.dicts.outcome, cat = D.dicts.category;
  let yes = 0, notYes = 0, serious = 0, device = 0, scanner = 0, object = 0, pubs = 0, pubYes = 0, pubCases = 0, pubDevice = 0;
  for (const i of matched) {
    const r = rows[i], c = cat[r[C.CAT]];
    if (isPub(r)) {   // publications never count as incidents
      pubs++;
      if (r[C.STAT] === yesCode) pubYes++;
      if (/^Case (Report|Series)$/.test(D.dicts.studyType[r[C.STUDY]])) pubCases++;
      if (c === CAT_DEVICE) pubDevice++;
      continue;
    }
    if (r[C.STAT] !== yesCode) { notYes++; continue; }   // tiles count confirmed MRI incidents only
    yes++;
    const o = out[r[C.OUT]];
    if (o === "Fatal" || o === "Irreversible Harm") serious++;
    if (c === CAT_DEVICE) device++;
    else if (c === CAT_SCANNER) scanner++;
    else if (c === CAT_OBJECT) object++;
  }
  // every tile: count + percentage (Thomas, 2026-12-10)
  const tile = (lab, val, of, sub, hero) => h("div", { class: `tile${hero ? " hero" : ""}` },
    h("div", { class: "label", text: lab }),
    h("div", { class: "value" }, fmt(val), h("span", { class: "pct", text: pct(val, of) })),
    sub ? h("div", { class: "sub", text: sub }) : null);
  const base = state.showPending ? rows.length : analysedTotal;
  if (pubs && pubs === matched.length) { document.getElementById("tiles").replaceChildren(
    tile("Scientific publications shown", pubs, base, `of ${fmt(base)} ${state.showPending ? "records in the database" : "analysed records"}; studies, not incident reports`, true),
    tile("About MRI safety", pubYes, pubs, "of publications shown"),
    tile("About a medical device", pubDevice, pubs, "of publications shown (implants, pumps, monitors ...)"),
    tile("Published clinical cases", pubCases, pubs, "of publications shown (case reports and series)"));
    document.getElementById("tiles").classList.remove("split");
  } else {
    const total = state.showLinked ? confirmedAll : confirmedTotal;
    const extra = [notYes ? `${fmt(notYes)} not MRI-related records` : "", pubs ? `${fmt(pubs)} scientific publications` : ""]
      .filter(Boolean).join(" and ");
    const nonDevice = scanner + object, unclassified = yes - device - nonDevice;
    const seg = (n, cls, title) => n ? h("span", { class: cls, style: `flex-grow:${n}`, title }) : null;
    const split = h("div", { class: "tile split-tile" },
      h("div", { class: "label", text: "Device-related vs not device-related" }),
      h("div", { class: "value split-values" },
        h("span", { class: "dot dev" }), h("span", { text: pct(device, yes) }), h("span", { class: "pct", text: "device" }),
        h("span", { class: "dot nondev" }), h("span", { text: pct(nonDevice, yes) }), h("span", { class: "pct", text: "no device" })),
      h("div", { class: "splitbar", role: "img",
        "aria-label": `${pct(device, yes)} device-related, ${pct(nonDevice, yes)} not device-related` },
        seg(device, "dev", `Device-related: ${fmt(device)}`), seg(nonDevice, "nondev", `Not device-related: ${fmt(nonDevice)}`),
        seg(unclassified, "uncl", `Not classified: ${fmt(unclassified)}`)),
      h("div", { class: "sub", text: `of confirmed MRI incidents shown: ${fmt(device)} with a medical device other than the scanner; ` +
        `${fmt(nonDevice)} without (${fmt(scanner)} scanner only, ${fmt(object)} non-medical objects)` +
        (unclassified ? `; ${fmt(unclassified)} not classified` : "") }));
    document.getElementById("tiles").replaceChildren(
      tile("Confirmed MRI incidents shown", yes, total,
        `of ${fmt(total)} confirmed MRI incidents in the database (regulator records the LLM confirmed as MRI-related)` +
        (extra ? `; ${extra} shown but not counted` : ""), true),
      split,
      tile("Fatal or irreversible harm", serious, yes, "of confirmed MRI incidents shown"));
    document.getElementById("tiles").classList.add("split");
  }
  const n = document.getElementById("notice");
  const cb = h("input", { type: "checkbox", id: "showPending" });
  cb.checked = state.showPending;
  cb.addEventListener("change", () => { state.showPending = cb.checked; state.page = 0; update(); });
  const text = state.showPending
    ? [h("b", { text: `${fmt(awaitingN)} of the records shown are awaiting LLM analysis.` }),
       " They are keyword matches: some are not MRI incidents, and their device class, category and outcome are not known yet."]
    : [h("b", { text: `${fmt(awaitingN)} further records are awaiting LLM analysis` }),
       " and are not shown. They appear here once analysed; the analysis runs every night."];
  n.hidden = false;
  const kids = [h("div", {}, ...text), h("label", { class: "pending-toggle" }, cb, " Also show records not yet analysed by the LLM")];
  const nLinked = linkedHiddenN + (state.showLinked ? matched.reduce((n, i) => n + (groupOf[i] >= 0), 0) : 0);
  if (nLinked || state.showLinked) {
    const lb = h("input", { type: "checkbox", id: "showLinked" });
    lb.checked = state.showLinked;
    lb.addEventListener("change", () => { state.showLinked = lb.checked; state.page = 0; update(); });
    kids.push(h("div", { class: "linknote" },
      state.showLinked
        ? [h("span", { class: "linkbadge", text: "Linked" }), h("b", { text: ` ${fmt(nLinked)} of the records shown are linked` }),
           " to another record that very likely describes the same incident or field action (e.g. the same notice published by two regulators). They are all counted now."]
        : [h("span", { class: "linkbadge", text: "Linked" }), h("b", { text: ` ${fmt(linkedHiddenN)} linked duplicate records are not counted.` }),
           " They very likely describe the same incident or field action as a record shown (checked strictly: any doubt keeps records separate)."],
      h("label", { class: "pending-toggle" }, lb, " Also show linked duplicate records")));
  }
  if (pubCode >= 0) {
    const t = state.sel.type, included = t.size === 0 || t.has(pubCode);
    const pb = h("input", { type: "checkbox", id: "showPubs" });
    pb.checked = included;
    pb.addEventListener("change", () => {
      if (pb.checked) { if (t.size) t.add(pubCode); }
      else if (t.size === 0 || (t.size === 1 && t.has(pubCode))) state.sel.type = defaultType();
      else t.delete(pubCode);
      state.page = 0; update();
    });
    const onlyPubs = () => { state.sel.type = new Set([pubCode]); state.page = 0; update(); };
    const hidden = included ? 0 : dimCounts.type[pubCode] || 0;
    kids.push(h("div", { class: "pubnote" }, h("span", { class: "pubbadge", text: "Scientific" }),
      included
        ? [h("b", { text: ` ${fmt(pubs)} scientific publications are included.` }),
           " They are studies, case reports, reviews and conference abstracts (PubMed, ISMRM), not regulator reports: they are never added to the incident tiles, are drawn in purple, and a published case may also appear as a regulator report."]
        : [h("b", { text: ` ${fmt(hidden)} matching scientific publications` }), " (PubMed, ISMRM) are kept separate from the incident data and not shown. ",
           h("button", { type: "button", class: "linkbtn", onclick: onlyPubs, text: "Show publications only" }), "."],
      h("label", { class: "pending-toggle" }, pb, " Also show scientific publications")));
  }
  n.replaceChildren(...kids);
}

// ------------------------------------------------------------------ tooltip
const tip = () => document.getElementById("tip");
function showTip(e, title, rows) {
  const t = tip();
  t.replaceChildren(h("div", { class: "t", text: title }),
    ...rows.map(([color, val, name]) => h("div", { class: "r" },
      color ? h("span", { class: "k", style: `background:${color}` }) : null, h("b", { text: val }), h("span", { text: name }))));
  t.style.display = "block";
  let x, y;
  if (e.clientX != null && e.type !== "focus") { x = e.clientX; y = e.clientY; }
  else { const b = e.target.getBoundingClientRect(); x = b.right; y = b.top; }
  const w = t.offsetWidth, ht = t.offsetHeight;
  t.style.left = `${Math.min(x + 14, innerWidth - w - 8)}px`;
  t.style.top = `${Math.max(8, Math.min(y - ht - 10, innerHeight - ht - 8))}px`;
}
function hideTip() { tip().style.display = "none"; }

// ------------------------------------------------------------------ charts
function renderCharts() {
  if (!D) return;
  renderYears();
  const dims = { deviceClass: "deviceClass", area: "area", hazard: "hazard", outcome: "outcome", source: "source", study: "study", country: "country" };
  let pubsShown = 0;
  for (const i of matched) if (isPub(D.rows[i])) pubsShown++;
  for (const [card, dk] of Object.entries(dims)) {
    const d = DIM[dk], cnt = dimCounts[dk];
    if (card === "study") { cards.study.card.hidden = !pubsShown; if (!pubsShown) continue; }
    // no empty slot in the 2-column grid: Source database spans the row when the study-type chart is hidden
    if (card === "source") cards.source.card.classList.toggle("wide", !pubsShown);
    let codes = dimCodes(d).filter(c => cnt[c] > 0 || state.sel[dk].has(c));
    let other = 0;
    const top = card === "country" || card === "manufacturer" ? 12 : 99;
    if (codes.length > top) { for (const c of codes.slice(top)) other += cnt[c]; codes = codes.slice(0, top); }
    const items = codes.map(c => ({ code: c, name: label(d, c), value: cnt[c],
      color: dk === "study" && !MUTED.has(D.dicts.studyType[c]) && D.dicts.studyType[c] !== AWAIT ? "var(--pub)"
        : dk === "source" && /^PubMed/.test(D.dicts.source[c]) ? "var(--pub)"
        : dk === "type" && c === pubCode ? "var(--pub)"
        : dk === "hazard" ? HAZ_COLOR[D.dicts.hazard[c]] : dk === "deviceClass" && DCLASS_COLOR[D.dicts.deviceClass[c]] ? DCLASS_COLOR[D.dicts.deviceClass[c]] : (D.dicts[d.dict][c] === AWAIT ? "var(--muted-2)" : MUTED.has(D.dicts[d.dict][c]) ? "var(--muted-1)" : "var(--s1)") }));
    if (other) items.push({ code: null, name: `Other ${dk === "country" ? "countries" : "manufacturers"}`, value: other, color: "var(--muted-1)" });
    const c = cards[card];
    const total = items.reduce((a, it) => a + it.value, 0);
    for (const it of items) it.share = total ? 100 * it.value / total : 0;
    const totalLine = h("p", { class: "total", text: card === "study" ? `Total: ${fmt(total)} publications`
      : `Total: ${fmt(total)} records${pubsShown && card !== "source" ? ` (incl. ${fmt(pubsShown)} scientific publications)` : ""}` });
    if (c.table) c.body.replaceChildren(totalLine, itemsTable(d.label, items));
    else c.body.replaceChildren(totalLine, barChart(c.body.clientWidth || 500, items, dk, dk === "deviceClass" ? areaSplit : null));
  }
}

function areaSplit(item) {
  // tooltip: area-of-use split within this device class (on the bars' basis: all filters except device class)
  if (item.code == null) return [];
  const counts = new Map(), saved = state.sel.deviceClass;
  for (const i of matchedExcept("deviceClass")) if (D.rows[i][C.DCLS] === item.code) {
    const a = D.dicts.area[D.rows[i][C.AREA]]; counts.set(a, (counts.get(a) || 0) + 1);
  }
  return AREA_ORDER.filter(a => counts.get(a)).map(a => [null, fmt(counts.get(a)), a]);
}
function matchedExcept(dimKey) {
  // rows passing every filter except one dimension (recomputed on demand for tooltips)
  if (!state.sel[dimKey].size) return matched;
  const saved = state.sel[dimKey]; state.sel[dimKey] = new Set();
  const keep = matched, keepCounts = dimCounts, keepAw = awaitingN;
  compute(); const out = matched;
  matched = keep; dimCounts = keepCounts; awaitingN = keepAw; state.sel[dimKey] = saved;
  return out;
}
function shareText(v) { return v > 0 && v < 1 ? "<1%" : `${v.toFixed(v >= 10 || v === 0 ? 0 : 1)}%`; }
function itemsTable(head, items) {
  const tb = h("tbody", {}, items.map(it => h("tr", {}, h("td", { text: it.name }), h("td", { class: "num", text: fmt(it.value) }),
    h("td", { class: "num", text: shareText(it.share) }))));
  return h("table", { class: "chart-table" }, h("thead", {}, h("tr", {}, h("th", { text: head }), h("th", { class: "num", text: "Records" }),
    h("th", { class: "num", text: "Share" }))), tb);
}

function barChart(width, items, dimKey, extraTip) {
  const rowH = 28, barH = 14, labW = Math.min(220, Math.max(110, width * 0.38)), valW = 104;
  const plotW = Math.max(60, width - labW - valW);
  const max = Math.max(1, ...items.map(i => i.value));
  const H = items.length * rowH + 4;
  const svg = h("svg:svg", { width, height: H, viewBox: `0 0 ${width} ${H}`, role: "img", "aria-label": items.map(i => `${i.name}: ${i.value}`).join("; ") });
  const sel = state.sel[dimKey], anySel = sel && sel.size > 0;
  svg.append(h("svg:line", { class: "base", x1: labW, x2: labW, y1: 0, y2: H }));
  items.forEach((it, k) => {
    const y = k * rowH, w = Math.max(it.value ? 2 : 0, plotW * it.value / max), by = y + (rowH - barH) / 2;
    const isSel = it.code != null && sel.has(it.code);
    const g = h("svg:g", { class: `row${isSel ? " sel" : ""}`, opacity: anySel && !isSel ? 0.45 : 1 });
    let name = it.name, maxChars = Math.floor((labW - 10) / 6.6);
    if (name.length > maxChars) name = name.slice(0, maxChars - 1) + "…";
    g.append(h("svg:text", { class: "lbl", x: labW - 8, y: y + rowH / 2 + 4, "text-anchor": "end" }, h("svg:title", { text: it.name }), name));
    const r = Math.min(4, w);
    if (w > 0) g.append(h("svg:path", { class: "bar", style: `fill:${it.color}`,
      d: `M${labW},${by}h${w - r}a${r},${r} 0 0 1 ${r},${r}v${barH - 2 * r}a${r},${r} 0 0 1 -${r},${r}h-${w - r}z` }));
    g.append(h("svg:text", { x: labW + w + 6, y: y + rowH / 2 + 4 }, h("svg:tspan", { class: "lbl", text: fmt(it.value) }), h("svg:tspan", { dx: 6, text: shareText(it.share) })));
    const hit = h("svg:rect", { class: "hit", x: 0, y, width, height: rowH, tabindex: it.code != null ? 0 : null, role: it.code != null ? "button" : null,
      "aria-label": `${it.name}: ${fmt(it.value)} records${it.code != null ? ". Press to filter" : ""}` });
    const tipRows = () => [[it.color, fmt(it.value), `records (${shareText(it.share)})`], ...(extraTip ? extraTip(it) : [])];
    hit.addEventListener("pointermove", e => showTip(e, it.name, tipRows()));
    hit.addEventListener("focus", e => showTip(e, it.name, tipRows()));
    hit.addEventListener("pointerleave", hideTip);
    hit.addEventListener("blur", hideTip);
    if (it.code != null) {
      if (dimKey === "hazard" || dimKey === "deviceClass" || dimKey === "area" || dimKey === "outcome") hit.style.cursor = "pointer";
      hit.addEventListener("click", e => { hideTip(); toggleSel(dimKey, it.code, !(e.ctrlKey || e.metaKey || e.shiftKey)); });
      hit.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggleSel(dimKey, it.code, true); } });
    }
    g.append(hit);
    svg.append(g);
  });
  return svg;
}

function renderYears() {
  const c = cards.years, rows = D.rows, hz = D.dicts.hazard;
  // bucket span: months when the visible time frame is 3 years or shorter, else years
  let lo = state.d0, hi = state.d1 || iso(new Date());
  if (!lo) { let m = "9999"; for (const i of matched) if (dkey[i] && dkey[i] < m) m = dkey[i]; lo = m === "9999" ? hi : m; }
  const spanMonths = (+hi.slice(0, 4) - +lo.slice(0, 4)) * 12 + (+hi.slice(5, 7) - +lo.slice(5, 7)) + 1;
  const monthly = !!state.d0 && spanMonths <= 36;
  const by = new Map();
  let undated = 0;
  for (const i of matched) {
    const k0 = dkey[i];
    if (!k0 || (monthly && dprec[i] === "y")) { undated++; continue; }
    const b = monthly ? k0.slice(0, 7) : +k0.slice(0, 4);
    if (!by.has(b)) by.set(b, {});
    const o = by.get(b), k = isPub(rows[i]) ? PUB_SERIES : hz[rows[i][C.HAZ]];
    o[k] = (o[k] || 0) + 1;
  }
  const series = [...HAZ_ORDER, PUB_SERIES].filter(s => [...by.values()].some(o => o[s]));
  const buckets = [];
  if (monthly) {
    let y = +lo.slice(0, 4), m = +lo.slice(5, 7);
    const ey = +hi.slice(0, 4), em = +hi.slice(5, 7);
    while (y < ey || (y === ey && m <= em)) { buckets.push(`${y}-${String(m).padStart(2, "0")}`); if (++m > 12) { m = 1; y++; } }
  } else {
    const ks = [...by.keys()];
    const y0 = state.d0 ? +state.d0.slice(0, 4) : (ks.length ? Math.min(...ks) : 2000);
    const y1 = state.d1 ? +state.d1.slice(0, 4) : (ks.length ? Math.max(...ks) : new Date().getFullYear());
    for (let y = y0; y <= y1; y++) buckets.push(y);
  }
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const bLabel = b => monthly ? `${MON[+b.slice(5, 7) - 1]} ${b.slice(0, 4)}` : String(b);
  const h2 = c.card.querySelector("h2"), hint = c.card.querySelector(".hint");
  h2.textContent = monthly ? "Records per month, by category" : "Records per year, by category";
  hint.textContent = `Date of the event (else the date reported; publications: date published).${monthly ? "" : " Click a year to zoom into it."} Click a legend entry to filter by category.`;
  const legend = h("div", { class: "legend" }, series.map(s => {
    if (s === PUB_SERIES) return h("button", { type: "button", title: "Scientific publications are not incident reports: shown as their own series",
      onclick: () => { state.sel.type = new Set([pubCode]); state.page = 0; update(); } },
      h("span", { class: "sw", style: `background:${HAZ_COLOR[s]}` }), `${s} (not incidents)`);
    const code = codeOf("hazard", s), sel = state.sel.hazard, off = sel.size && !sel.has(code);
    return h("button", { type: "button", class: off ? "off" : "", "aria-pressed": sel.has(code) ? "true" : "false",
      onclick: e => toggleSel("hazard", code, !(e.ctrlKey || e.metaKey || e.shiftKey)) },
      h("span", { class: "sw", style: `background:${HAZ_COLOR[s]}` }), s);
  }));
  const note = undated ? h("p", { class: "hint", text: monthly
    ? `${fmt(undated)} records with only a year (or no date) are not shown in this monthly chart.`
    : `${fmt(undated)} records without a usable date are not shown in this chart.` }) : null;
  if (c.table) {
    const thead = h("tr", {}, h("th", { text: monthly ? "Month" : "Year" }), series.map(s => h("th", { class: "num", text: s })), h("th", { class: "num", text: "Total" }));
    const body = buckets.map(b => { const o = by.get(b) || {}; const tot = series.reduce((a, s) => a + (o[s] || 0), 0);
      return h("tr", {}, h("td", { text: bLabel(b) }), series.map(s => h("td", { class: "num", text: fmt(o[s] || 0) })), h("td", { class: "num", text: fmt(tot) })); });
    c.body.replaceChildren(...[legend, h("div", { style: "max-height:420px;overflow:auto" }, h("table", { class: "chart-table" }, h("thead", {}, thead), h("tbody", {}, body))), note].filter(Boolean));
    return;
  }
  const W = c.body.clientWidth || 900, H = 260, padL = 48, padR = 8, padT = 10, padB = 24;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const totals = buckets.map(b => { const o = by.get(b) || {}; return series.reduce((a, s) => a + (o[s] || 0), 0); });
  const max = Math.max(1, ...totals), step = niceStep(max), top = Math.ceil(max / step) * step;
  const band = plotW / Math.max(1, buckets.length), bw = Math.max(2, Math.min(24, band * 0.72));
  const svg = h("svg:svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": `Records per ${monthly ? "month" : "year"} from ${bLabel(buckets[0])} to ${bLabel(buckets[buckets.length - 1])}; peak ${fmt(max)}. Use the Table button for values.` });
  for (let v = 0; v <= top + 1e-9; v += step) {
    const y = padT + plotH - plotH * v / top;
    svg.append(h("svg:line", { class: v === 0 ? "base" : "grid", x1: padL, x2: W - padR, y1: y, y2: y }));
    svg.append(h("svg:text", { x: padL - 6, y: y + 4, "text-anchor": "end", text: compact(v) }));
  }
  const labelEvery = monthly ? ([1, 2, 3, 6, 12].find(n => band * n >= 52) || 12) : ([1, 2, 5, 10, 20].find(n => band * n >= 34) || 20);
  buckets.forEach((b, k) => {
    const cx = padL + band * k + band / 2, o = by.get(b) || {};
    const show = monthly ? (+b.slice(5, 7) - 1) % labelEvery === 0 : b % labelEvery === 0;
    if (show) svg.append(h("svg:text", { x: cx, y: H - 6, "text-anchor": "middle", text: monthly && labelEvery === 12 ? b.slice(0, 4) : bLabel(b) }));
    let acc = 0;
    const visible = series.filter(s => o[s]);
    visible.forEach((s, si) => {
      const v = o[s], y = padT + plotH - plotH * (acc + v) / top, hgt = plotH * v / top;
      acc += v;
      const isTop = si === visible.length - 1, gap = si > 0 ? 2 : 0;   // 2px surface gap between segments
      const hh = Math.max(0.5, hgt - gap);
      const x = cx - bw / 2, r = isTop ? Math.min(4, hh, bw / 2) : 0;
      svg.append(h("svg:path", { style: `fill:${HAZ_COLOR[s]}`,
        d: `M${x},${y + hh}v${-(hh - r)}a${r},${r} 0 0 1 ${r},${-r}h${bw - 2 * r}a${r},${r} 0 0 1 ${r},${r}v${hh - r}z` }));
    });
    const hit = h("svg:rect", { class: "hit", x: padL + band * k, y: padT, width: band, height: plotH, tabindex: 0,
      "aria-label": `${bLabel(b)}: ${fmt(totals[k])} records${monthly ? "" : ". Press to zoom into this year"}` });
    const tipRows = () => [...series.slice().reverse().filter(s => o[s]).map(s => [HAZ_COLOR[s], fmt(o[s]), s]), [null, fmt(totals[k]), "total"]];
    const cross = h("svg:line", { class: "base", x1: cx, x2: cx, y1: padT, y2: padT + plotH, opacity: 0 });
    svg.append(cross);
    hit.addEventListener("pointermove", e => { cross.setAttribute("opacity", 1); showTip(e, bLabel(b), tipRows()); });
    hit.addEventListener("focus", e => { cross.setAttribute("opacity", 1); showTip(e, bLabel(b), tipRows()); });
    const off = () => { cross.setAttribute("opacity", 0); hideTip(); };
    hit.addEventListener("pointerleave", off); hit.addEventListener("blur", off);
    if (!monthly) {
      const zoom = () => { hideTip(); state.preset = "custom"; state.d0 = `${b}-01-01`; state.d1 = `${b}-12-31`; syncTime(); state.page = 0; update(); };
      hit.style.cursor = "pointer";
      hit.addEventListener("click", zoom);
      hit.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); zoom(); } });
    }
    svg.append(hit);
  });
  c.body.replaceChildren(...[legend, svg, note].filter(Boolean));
}

// ------------------------------------------------------------------ list
const PAGE = 25;
function renderList() {
  const el = document.getElementById("list"), rows = D.rows, pages = Math.max(1, Math.ceil(matched.length / PAGE));
  state.page = Math.min(state.page, pages - 1);
  const sortBtn = (key, text) => h("button", { type: "button", onclick: () => {
    if (state.sort === key) state.dir = -state.dir; else { state.sort = key; state.dir = key === "date" ? -1 : 1; }
    state.page = 0; sortMatched(); renderList();
  } }, text + (state.sort === key ? (state.dir < 0 ? " ↓" : " ↑") : ""));
  const head = h("tr", {}, h("th", {}, sortBtn("date", "Date")), h("th", { text: "Device · manufacturer · summary" }),
    h("th", { class: "col-hide" }, sortBtn("source", "Source")), h("th", { class: "col-hide" }, sortBtn("country", "Country")),
    h("th", { class: "col-hide", text: "Device class" }), h("th", { class: "col-hide", text: "Area" }), h("th", { text: "Category" }), h("th", { class: "col-hide" }, sortBtn("outcome", "Outcome")));
  const body = h("tbody", {});
  for (const i of matched.slice(state.page * PAGE, state.page * PAGE + PAGE)) {
    const r = rows[i];
    const pill = (v) => h("span", { class: `pill${v === AWAIT ? " await" : ""}`, text: v === AWAIT ? "Awaiting LLM" : v });
    const manu = D.dicts.manufacturer[r[C.MANU]];
    if (isPub(r)) {
      const st = D.dicts.studyType[r[C.STUDY]];
      body.append(h("tr", { class: "pub", tabindex: 0, onclick: () => openDetail(i), onkeydown: e => { if (e.key === "Enter") openDetail(i); } },
        h("td", { class: "date", text: r[C.IDATE] || r[C.RDATE] || "–" }),
        h("td", {}, h("div", { class: "dev" }, h("span", { class: "pubbadge", text: st === AWAIT ? "Scientific" : `Scientific · ${st}` }), " ", r[C.TITLE] || "Untitled publication"),
          h("div", { class: "man" }, [r[C.DEV], MUTED.has(manu) ? null : manu].filter(Boolean).join(" · ") || "Device not stated",
            r[C.LINKED] ? h("span", { class: "linkbadge small", text: `Linked ${r[C.LINKED].length + 1}` }) : null),
          r[C.SUM] ? h("div", { class: "summ", text: r[C.SUM] }) : null),
        h("td", { class: "col-hide", text: D.dicts.source[r[C.SRC]] }),
        h("td", { class: "col-hide", text: countryName(D.dicts.country[r[C.CTRY]]) }),
        h("td", { class: "col-hide" }, pill(DCLASS_SHORT[D.dicts.deviceClass[r[C.DCLS]]] || D.dicts.deviceClass[r[C.DCLS]])),
        h("td", { class: "col-hide" }, pill(D.dicts.area[r[C.AREA]])),
        h("td", {}, pill(D.dicts.hazard[r[C.HAZ]])),
        h("td", { class: "col-hide" }, pill(D.dicts.outcome[r[C.OUT]]))));
      continue;
    }
    const tr = h("tr", { tabindex: 0, onclick: () => openDetail(i), onkeydown: e => { if (e.key === "Enter") openDetail(i); } },
      h("td", { class: "date", text: r[C.IDATE] || r[C.RDATE] || "–" }),
      h("td", {}, h("div", { class: "dev", text: r[C.DEV] || "Device not stated" }),
        h("div", { class: "man" }, `${manu}${r[C.MRAW] && r[C.MRAW].toLowerCase() !== manu.toLowerCase() && !MUTED.has(manu) ? ` (${r[C.MRAW]})` : ""} · ${D.dicts.recordType[r[C.RT]]}`,
          r[C.LINKED] ? h("span", { class: "linkbadge small", title: "Very likely the same incident or field action as another record", text: `Linked ${r[C.LINKED].length + 1}` }) : null),
        r[C.SUM] ? h("div", { class: "summ", text: r[C.SUM] }) : null),
      h("td", { class: "col-hide", text: D.dicts.source[r[C.SRC]] }),
      h("td", { class: "col-hide", text: countryName(D.dicts.country[r[C.CTRY]]) }),
      h("td", { class: "col-hide" }, pill(DCLASS_SHORT[D.dicts.deviceClass[r[C.DCLS]]] || D.dicts.deviceClass[r[C.DCLS]])),
      h("td", { class: "col-hide" }, pill(D.dicts.area[r[C.AREA]])),
      h("td", {}, pill(D.dicts.hazard[r[C.HAZ]])),
      h("td", { class: "col-hide" }, pill(D.dicts.outcome[r[C.OUT]])));
    body.append(tr);
  }
  const pager = h("div", { class: "pager" },
    h("span", { text: matched.length ? `${fmt(state.page * PAGE + 1)}–${fmt(Math.min(matched.length, (state.page + 1) * PAGE))} of ${fmt(matched.length)} records` : "No records match these filters." }),
    h("span", {},
      h("button", { type: "button", disabled: state.page === 0 ? "" : null, onclick: () => { state.page--; renderList(); } }, "Previous"), " ",
      h("button", { type: "button", disabled: state.page >= pages - 1 ? "" : null, onclick: () => { state.page++; renderList(); } }, "Next")));
  el.replaceChildren(h("div", { class: "card-head" }, h("h2", { text: "Records" })),
    h("p", { class: "hint", text: "Newest first. Click a row for the summary, all fields and the original report. Scientific publications are marked in purple." }),
    h("div", { style: "overflow-x:auto" }, h("table", {}, h("thead", {}, head), body)), pager);
}

// ------------------------------------------------------------------ detail
async function shard(n) {
  if (!shardCache.has(n)) shardCache.set(n, fetch(`data/text/${String(n).padStart(4, "0")}.json`).then(r => r.json()));
  return shardCache.get(n);
}
async function openDetail(i) {
  const r = D.rows[i], dlg = document.getElementById("detail"), body = document.getElementById("dBody");
  const src = D.dicts.source[r[C.SRC]], isPmda = /JAMDER/.test(src), pub = isPub(r);
  document.getElementById("dTitle").textContent = pub ? (r[C.TITLE] || "Untitled publication") : (r[C.DEV] || "Device not stated");
  dlg.classList.toggle("pub", pub);
  document.getElementById("dSrc").textContent = `${src} · ${D.dicts.recordType[r[C.RT]]} · ${r[C.DBID] || r[C.ID]}`;
  const summary = r[C.SUM]
    ? h("p", { class: "summary", text: r[C.SUM] })
    : h("p", { class: "summary await", text: D.dicts.status[r[C.STAT]] === AWAIT
      ? "Awaiting LLM analysis: no summary yet. The original text is below." : "No summary for this record (coded data without text)." });
  const dl = h("dl", {});
  const row = (k, v, flag) => { if (v == null || v === "" || v === "n/a" || v === "Not stated" && !flag) return;
    if (flag === "n/a") flag = null; dl.append(h("dt", { text: k }), h("dd", {}, String(v), flag ? h("span", { class: "srcflag", text: flag }) : null)); };
  const links = h("div", {});
  if (r[C.LINK]) {
    links.append(h("a", { class: "btn", href: r[C.LINK], target: "_blank", rel: "noopener noreferrer", text: pub ? "Open on PubMed ↗" : "Open original report ↗" }));
    if (isPmda) links.append(h("p", { class: "hint", text: "PMDA has no page per case; the link opens the JAMDER search. Use the fiscal year and device name to find it." }));
  }
  const pre = h("pre", { text: "Loading original text…" });
  const rat = h("div", {});
  const linked = h("div", {});
  if (r[C.LINKED]) {
    const ul = h("ul", { class: "linked" });
    for (const id of r[C.LINKED]) {
      const j = idIndex.get(id), o = j != null ? D.rows[j] : null;
      ul.append(h("li", {}, o
        ? h("a", { href: "#", onclick: e => { e.preventDefault(); openDetail(j); } },
            `${D.dicts.source[o[C.SRC]]} · ${D.dicts.recordType[o[C.RT]]} · ${o[C.DBID] || id}${o[C.RDATE] ? ` (${o[C.RDATE]})` : ""}`)
        : `${id} (not in this export)`));
    }
    linked.append(h("div", { class: "linkbox" }, h("h4", {}, h("span", { class: "linkbadge", text: "Linked" }), " Very likely the same incident or field action as"), ul,
      h("p", { class: "hint", id: "linkWhy", text: "" })));
  }
  const pubWarn = pub ? h("p", { class: "pubnote" }, h("span", { class: "pubbadge", text: "Scientific" }),
    " A scientific publication, not a regulator incident report. It is not counted in the incident figures; the event it describes may also be in a regulator database.") : null;
  body.replaceChildren(...[pubWarn, summary, links, linked, dl, rat, h("h4", { text: pub ? "Abstract and bibliographic data (the full text is not stored)" : "Original report text (unchanged)" }), pre,
    h("p", { class: "cite", text: pub
      ? "Source: PubMed (US National Library of Medicine). Where the paper is open access, the LLM read the full text from PubMed Central. Classifications are automated (LLM) and may be wrong; the paper is the reference."
      : isPmda
      ? "Source: PMDA JAMDER, medical device malfunction report database of the Pharmaceuticals and Medical Devices Agency (Japan)."
      : `Source: ${src}. Classifications are automated (LLM) and may be wrong; the original report is the reference.` })].filter(Boolean));
  const fill = (x) => {
    if (pub) {
      row("Study type", D.dicts.studyType[r[C.STUDY]]);
      row("Authors", x && x.authors);
      row("Journal", x && x.journal);
      row("Published", r[C.RDATE]);
      if (x && x.doi) { dl.append(h("dt", { text: "DOI" }), h("dd", {}, h("a", { href: `https://doi.org/${x.doi}`, target: "_blank", rel: "noopener noreferrer", text: x.doi }))); }
      row("LLM read", x && x.text_basis);
      row("Clinical event date", r[C.IDATE] && x && x.incident_date_source !== "Report date" ? r[C.IDATE] : null, x && x.incident_date_source);
    } else {
    row("Event date", r[C.IDATE], x && x.incident_date_source);
    row("Date reported", r[C.RDATE]);
    }
    row("Country", countryName(D.dicts.country[r[C.CTRY]]), x && x.country_source);
    row("Manufacturer (involved device)", D.dicts.manufacturer[r[C.MANU]], x && x.manufacturer_source);
    if (r[C.MRAW]) row("Manufacturer as named", r[C.MRAW]);
    row("Device as reported", x && x.reported_device);
    row("Device code", x && x.device_code !== "Not Stated" ? x.device_code : null);
    row(pub ? "Publication type" : "Source event type", x && x.reported_event_type);
    if (x && x.record_type && x.record_type !== D.dicts.recordType[r[C.RT]] && !pub) row("Record type in database", x.record_type);
    row("MRI relevance", D.dicts.status[r[C.STAT]]);
    row("Incident class", D.dicts.category[r[C.CAT]]);
    row("Device class", D.dicts.deviceClass[r[C.DCLS]], x && x.device_class_source);
    row("Area of use", D.dicts.area[r[C.AREA]], x && x.area_of_use_source);
    row("Category", D.dicts.hazard[r[C.HAZ]]);
    row("Patient outcome", D.dicts.outcome[r[C.OUT]], x && x.patient_outcome_source);
    row("Timing", D.dicts.timing[r[C.TIM]]);
    if (x) { row("Field strength", x.field_strength_tesla !== "Not Stated" ? x.field_strength_tesla : null); row("Body region", x.body_region !== "Not Stated" ? x.body_region : null);
      row("Database", x.database_name); row("Analysed by", x.llm_model ? `${x.llm_model}${x.llm_analysed_at ? `, ${x.llm_analysed_at.slice(0, 10)}` : ""}` : null); }
    row("Record ID", r[C.ID]);
  };
  const p = new URLSearchParams(location.hash.slice(1)); p.set("id", r[C.ID]); history.replaceState(null, "", `#${p}`);
  if (!dlg.open) dlg.showModal();
  try {
    const s = await shard(Math.floor(i / D.shard));
    const [text, rationale, extras] = s[i % D.shard] || [];
    fill(extras || {});
    const why = document.getElementById("linkWhy");
    if (why && extras && extras.linked_rationale) why.textContent = `Why (LLM, strict check): ${extras.linked_rationale.split(" || ").join(" · ")}`;
    if (rationale) rat.replaceChildren(h("h4", { text: "Why the LLM classified it this way" }), h("p", { text: rationale }));
    pre.textContent = text || "No original text stored for this record (coded data or scanned letter).";
  } catch (e) {
    fill(null);
    pre.textContent = "Could not load the original text.";
  }
}
function closeDetail() {
  document.getElementById("detail").close();
}

// ------------------------------------------------------------------ theme
function initTheme() {
  const btn = document.getElementById("themeBtn"), modes = ["auto", "light", "dark"];
  let m = localStorage.getItem("theme") || "auto";
  const apply = () => {
    if (m === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.setAttribute("data-theme", m);
    btn.textContent = `Theme: ${m}`;
  };
  btn.addEventListener("click", () => { m = modes[(modes.indexOf(m) + 1) % 3]; localStorage.setItem("theme", m); apply(); });
  apply();
}

document.getElementById("dClose").addEventListener("click", closeDetail);
document.getElementById("detail").addEventListener("close", () => {
  const p = new URLSearchParams(location.hash.slice(1)); p.delete("id");
  history.replaceState(null, "", p.toString() ? `#${p}` : location.pathname + location.search);
});
document.getElementById("detail").addEventListener("click", e => { if (e.target.id === "detail") closeDetail(); });
initTheme();
load().catch(err => {
  document.getElementById("loading").textContent = `Could not load the data (${err.message}).`;
});
