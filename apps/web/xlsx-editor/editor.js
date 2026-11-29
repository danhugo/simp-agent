// Spreadsheet editing inside the .xlsx preview (OfficeCLI's HTML, served on the preview origin).
// Built into apps/server/src/simp_server/static/xlsx-editor.js (pnpm build:xlsx-editor); the server adds it to the page
// together with the workbook's cells as JSON (#simp-cells: "Sheet!A1" -> {v, f, nf, t}).
//
// Edits stay in the page until the user saves: formulas recalculate here at once (formula.js via the formula parser),
// shown in each cell's number format (SSF); the parent app shows "N changes [Save] [Discard]" and, on Save, sends
// them in one batch that OfficeCLI writes into the file (its values are the real ones after the reload).
//
// Keys: click selects, Shift+click / Shift+arrows extend, arrows move; typing replaces, Enter/F2/double-click edits;
// Delete clears; Ctrl/Cmd+C copies, +V pastes (tab-separated, as Excel and Sheets copy), +Z undoes, +Y / Shift+Z redoes.
import { Parser } from "@fortune-sheet/formula-parser";
import SSF from "ssf";

const data = JSON.parse(document.getElementById("simp-cells")?.textContent || "{}");
const cells = data.cells || {}; // "Sheet!A1" -> {v, f, nf, t}
const td = {}; // "Sheet!A1" -> <td>
for (const el of document.querySelectorAll("td[data-path]")) {
  const k = keyOf(el.dataset.path);
  if (k) td[k] = el;
}

// OfficeCLI draws only the used range; like Excel, show empty rows and columns after it so there is room to type
// (at least 30 more rows and 6 more columns, 50 rows and 15 columns in all). Typed cells there are saved like others.
function grow(table) {
  const body = table.tBodies[0], cellsIn = body?.querySelectorAll("td[data-path]");
  if (!cellsIn?.length) return;
  const sheet = (cellsIn[0].dataset.path || "").split("/")[1];
  let rows = 0, cols = 0;
  for (const el of cellsIn) { const k = keyOf(el.dataset.path); if (k) { const p = split(k); rows = Math.max(rows, p.row); cols = Math.max(cols, p.col); } }
  const toRows = Math.max(50, rows + 30), toCols = Math.max(15, cols + 6);
  const colgroup = table.querySelector("colgroup"), head = table.tHead?.rows[0];
  for (let c = cols + 1; c <= toCols; c++) {
    if (colgroup) { const col = document.createElement("col"); col.style.width = "64pt"; colgroup.appendChild(col); }
    if (head) { const th = document.createElement("th"); th.className = "col-header"; th.textContent = colName(c); head.appendChild(th); }
  }
  const w = parseFloat(table.style.width);  // OfficeCLI fixes the table width in pt: widen it by the new columns
  if (w) table.style.width = w + 64 * (toCols - cols) + "pt";
  const cell = (r, c) => { const el = document.createElement("td"); el.dataset.path = `/${sheet}/${colName(c)}${r}`; td[join(sheet, c, r)] = el; return el; };
  for (const tr of body.rows) {
    const r = +(tr.querySelector("th.row-header")?.textContent || 0);
    if (r) for (let c = cols + 1; c <= toCols; c++) tr.appendChild(cell(r, c));
  }
  const height = body.rows[body.rows.length - 1]?.style.height || "15pt";
  for (let r = rows + 1; r <= toRows; r++) {
    const tr = document.createElement("tr"), th = document.createElement("th");
    tr.style.height = height;
    th.className = "row-header"; th.textContent = r; tr.appendChild(th);
    for (let c = 1; c <= toCols; c++) tr.appendChild(cell(r, c));
    body.appendChild(tr);
  }
}

function keyOf(path) {
  const p = (path || "").split("/");
  return p.length === 3 && /^[A-Z]+[0-9]+$/.test(p[2]) ? `${p[1]}!${p[2]}` : null;
}
const pathOf = (k) => "/" + k.replace("!", "/");
const colNum = (s) => [...s].reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0);
const colName = (n) => { let s = ""; while (n > 0) { const r = (n - 1) % 26; s = String.fromCharCode(65 + r) + s; n = (n - 1 - r) / 26; } return s; };
function split(k) { const [sheet, ref] = k.split("!"); const m = /^([A-Z]+)([0-9]+)$/.exec(ref); return { sheet, col: colNum(m[1]), row: +m[2] }; }
const join = (sheet, col, row) => `${sheet}!${colName(col)}${row}`;

for (const table of document.querySelectorAll("table")) grow(table);

// ---- values and recalculation ----
function raw(c) { // a stored value as the formula engine wants it
  if (!c || c.v === undefined || c.v === "") return null;
  if (c.t === "Number" || c.t === "Date") { const n = Number(c.v); return Number.isFinite(n) ? n : c.v; }
  if (c.t === "Boolean") return c.v === "1" || c.v === "true" || c.v === true;
  return c.v;
}
let memo = {}, stack = new Set();
const parser = new Parser();
parser.on("callCellValue", (ref, opts, done) => done(valueOf(join(ref.sheetName || opts.sheet, ref.column.index + 1, ref.row.index + 1))));
parser.on("callRangeValue", (a, b, opts, done) => {
  const sheet = a.sheetName || opts.sheet, out = [];
  for (let r = a.row.index + 1; r <= b.row.index + 1; r++) {
    const row = [];
    for (let c = a.column.index + 1; c <= b.column.index + 1; c++) row.push(valueOf(join(sheet, c, r)));
    out.push(row);
  }
  done(out);
});
function valueOf(k) {
  const c = cells[k];
  if (!c || !c.f) return raw(c);
  if (k in memo) return memo[k];
  if (stack.has(k)) return (memo[k] = "#REF!");
  stack.add(k);
  const { result, error } = parser.parse(c.f, { sheet: k.split("!")[0] });
  stack.delete(k);
  return (memo[k] = error || result);
}
function show(k, value) {
  const el = td[k];
  if (!el) return;
  const c = cells[k] || {};
  let text = value == null ? "" : String(value);
  if (typeof value === "number" && c.nf && c.nf !== "General") {
    try { text = SSF.format(c.nf, value); } catch { /* keep plain */ }
  } else if (typeof value === "number") text = String(Math.round(value * 1e10) / 1e10);
  if (typeof value === "boolean") text = value ? "TRUE" : "FALSE";
  const span = el.querySelector(".cell-text") || el;
  if (span.textContent !== text) span.textContent = text;
  if (c.f) el.dataset.formula = "=" + c.f; else delete el.dataset.formula;
}
function recalc(changed) {
  memo = {};
  for (const k of changed) show(k, valueOf(k));
  for (const k in cells) if (cells[k].f) show(k, valueOf(k));
}

// ---- edits, undo ----
const pending = {}; // "Sheet!A1" -> text as typed (value, =formula, or "" to clear)
const undo = [], redo = [];
function parse(text, before) { // typed text -> a cell
  const t = text.trim(), nf = before?.nf;
  if (!t) return { nf, t: "String", v: "" };
  if (t.startsWith("=")) return { nf, t: "Number", f: t.slice(1) };
  const num = t.replace(/^(-?)\$?/, "$1").replace(/,(?=\d{3}\b)/g, "");
  if (/^-?\d+(\.\d+)?%$/.test(num)) return { nf: nf || "0%", t: "Number", v: String(parseFloat(num) / 100) };
  if (/^-?\d+(\.\d+)?$/.test(num)) return { nf, t: "Number", v: num };
  return { nf, t: "String", v: t };
}
function textOf(k) { const c = cells[k]; return !c ? "" : c.f ? "=" + c.f : (c.v ?? ""); }
function snapshot(k) { return { cell: cells[k] ? { ...cells[k] } : null, text: k in pending ? pending[k] : undefined }; }
function put(k, st) { // put a cell back as a snapshot had it
  if (st.cell) cells[k] = { ...st.cell }; else delete cells[k];
  if (st.text === undefined) { delete pending[k]; td[k]?.classList.remove("simp-dirty"); }
  else { pending[k] = st.text; td[k]?.classList.add("simp-dirty"); }
}
function apply(changes) { // changes: [{k, text}]; one undo step
  if (!changes.length) return;
  const step = changes.map(({ k }) => ({ k, before: snapshot(k) }));
  for (const { k, text } of changes) {
    cells[k] = parse(text, cells[k]);
    pending[k] = text.trim();
    td[k]?.classList.add("simp-dirty");
  }
  step.forEach((s) => (s.after = snapshot(s.k)));
  undo.push(step); redo.length = 0;
  recalc(step.map((s) => s.k));
  tell();
}
function travel(from, to, side) { // undo: side "before"; redo: side "after"
  const step = from.pop();
  if (!step) return;
  for (const s of step) if (s.dim) putSize(s.dim, s[side]); else put(s.k, s[side]);
  to.push(step);
  recalc(step.filter((s) => s.k).map((s) => s.k));
  tell();
}
function tell() {
  const list = Object.entries(pending).map(([k, text]) => ({ cell: pathOf(k), text }));
  for (const [d, pt] of Object.entries(sizes)) {
    const [sheet, what] = d.split("!"), [kind, id] = what.split(":");
    list.push(kind === "col" ? { cell: `/${sheet}/col[${id}]`, width: pt } : { cell: `/${sheet}/row[${id}]`, height: pt });
  }
  parent.postMessage({ simpEdits: list }, "*");
}

// ---- column widths and row heights: drag a header's edge (double-click it to fit the contents) ----
const sizes = {}; // "Sheet!col:C" / "Sheet!row:5" -> "96pt", changed and not saved yet
const dims = {}; // the same keys -> {el (<col> or <tr>), table, fit()}
function sizeOf(d) { const x = dims[d]; return { css: d.includes("!col:") ? x.el.style.width : x.el.style.height, pt: sizes[d] }; }
function putSize(d, st) {
  const x = dims[d];
  if (!x) return;
  if (d.includes("!col:")) {
    const before = x.el.getBoundingClientRect().width;
    x.el.style.width = st.css;
    widen(x.table, x.el.getBoundingClientRect().width - before);
  } else x.el.style.height = st.css;
  if (st.pt === undefined) delete sizes[d]; else sizes[d] = st.pt;
}
function widen(table, px) { const w = table.getBoundingClientRect().width; table.style.width = w + px + "px"; }
function resized(d, before) { // a drag ended: one undo step, and the size goes with the next save
  const px = d.includes("!col:") ? dims[d].el.getBoundingClientRect().width : dims[d].el.getBoundingClientRect().height;
  sizes[d] = Math.round(px * 0.75 * 10) / 10 + "pt";
  undo.push([{ dim: d, before, after: sizeOf(d) }]); redo.length = 0;
  tell();
}
function headers(table) { // which <col> and <tr> each header edge resizes
  const sheet = (table.querySelector("td[data-path]")?.dataset.path || "").split("/")[1];
  if (!sheet) return;
  const cols = [...(table.querySelector("colgroup")?.children || [])].slice(1);  // the first is the row numbers'
  [...(table.tHead?.rows[0]?.querySelectorAll("th.col-header") || [])].forEach((th, i) => {
    if (cols[i]) dims[`${sheet}!col:${th.textContent.trim()}`] = { el: cols[i], table, th };
  });
  for (const tr of table.tBodies[0]?.rows || []) {
    const th = tr.querySelector("th.row-header");
    if (th) dims[`${sheet}!row:${th.textContent.trim()}`] = { el: tr, table, th };
  }
}
const EDGE = 5;
function edgeOf(e) { // the header edge under the pointer: its dims key, or null. Near a header's far edge it is
  // that header's; near its near edge, the previous one's (both sides of a line grab it, as in Excel)
  const th = e.target.closest?.("th.col-header,th.row-header");
  if (!th) return null;
  const r = th.getBoundingClientRect(), col = th.classList.contains("col-header");
  const far = col ? r.right - e.clientX : r.bottom - e.clientY, near = col ? e.clientX - r.left : e.clientY - r.top;
  let target = far <= EDGE ? th : near <= EDGE ? (col ? th.previousElementSibling : th.parentElement.previousElementSibling?.querySelector("th.row-header")) : null;
  if (!target || !target.matches?.("th.col-header,th.row-header")) return null;
  return Object.keys(dims).find((d) => dims[d].th === target) || null;
}
let dragging = false;
function cursor(kind) { // "col" / "row" / "": the resize cursor everywhere (the headers' own cursor must not win)
  const html = document.documentElement;
  html.classList.toggle("simp-col-resize", kind === "col");
  html.classList.toggle("simp-row-resize", kind === "row");
}
let edgeTh = null;
function mark(th) { if (edgeTh !== th) { edgeTh?.classList.remove("simp-edge"); edgeTh = th; th?.classList.add("simp-edge"); } }
document.addEventListener("mousemove", (e) => {
  if (dragging) return;
  const d = edgeOf(e);
  cursor(d ? (d.includes("!col:") ? "col" : "row") : "");
  mark(d ? dims[d].th : null);
});
document.addEventListener("mousedown", (e) => {
  const d = edgeOf(e);
  if (!d) return;
  e.preventDefault(); e.stopImmediatePropagation();
  const x = dims[d], col = d.includes("!col:"), start = col ? e.clientX : e.clientY, before = sizeOf(d);
  const from = col ? x.el.getBoundingClientRect().width : x.el.getBoundingClientRect().height;
  const tableFrom = x.table.getBoundingClientRect().width;
  dragging = true;
  const onMove = (m) => {
    const size = Math.max(col ? 16 : 10, from + (col ? m.clientX : m.clientY) - start);
    if (col) { x.el.style.width = size + "px"; x.table.style.width = tableFrom + size - from + "px"; }
    else x.el.style.height = size + "px";
  };
  const onUp = () => {
    removeEventListener("mousemove", onMove); removeEventListener("mouseup", onUp);
    dragging = false; cursor(""); mark(null);
    if (sizeOf(d).css !== before.css) resized(d, before);
  };
  addEventListener("mousemove", onMove); addEventListener("mouseup", onUp);
}, true);
document.addEventListener("dblclick", (e) => {  // fit the column / row to its contents
  const d = edgeOf(e);
  if (!d) return;
  e.stopImmediatePropagation();
  const x = dims[d], col = d.includes("!col:"), id = d.split(":")[1], sheet = d.split("!")[0], before = sizeOf(d);
  let need = col ? 24 : 12;
  for (const k in td) {
    const p = split(k);
    if (p.sheet !== sheet || (col ? colName(p.col) !== id : String(p.row) !== id)) continue;
    const el = td[k], span = el.querySelector(".cell-text,.spill-text") || el;
    need = Math.max(need, col ? span.scrollWidth + 10 : span.scrollHeight + 4);
  }
  if (col) { const from = x.el.getBoundingClientRect().width; x.el.style.width = need + "px"; widen(x.table, need - from); }
  else x.el.style.height = need + "px";
  if (sizeOf(d).css !== before.css) resized(d, before);
}, true);

// ---- selection ----
let anchor = null, head = null, box = null;
const sel = () => {
  if (!anchor) return [];
  const a = split(anchor), b = split(head || anchor), out = [];
  for (let r = Math.min(a.row, b.row); r <= Math.max(a.row, b.row); r++)
    for (let c = Math.min(a.col, b.col); c <= Math.max(a.col, b.col); c++) out.push(join(a.sheet, c, r));
  return out;
};
function paint() {
  for (const el of document.querySelectorAll(".simp-sel,.simp-range")) el.classList.remove("simp-sel", "simp-range");
  for (const k of sel()) td[k]?.classList.add("simp-range");
  td[head || anchor]?.classList.add("simp-sel");
  td[head || anchor]?.scrollIntoView({ block: "nearest", inline: "nearest" });
}
function select(k, extend = false) {
  if (!td[k]) return;
  if (extend && anchor) head = k; else { anchor = k; head = null; }
  paint();
}
function move(k, dr, dc) {
  const { sheet, col, row } = split(k);
  const n = join(sheet, Math.max(1, col + dc), Math.max(1, row + dr));
  return td[n] ? n : k;
}

// ---- editor box ----
function close() { if (box) { const b = box; box = null; b.remove(); } }
function edit(k, start) {
  close();
  select(k);
  const el = td[k], r = el.getBoundingClientRect();
  box = document.createElement("input");
  box.className = "simp-cell-input";
  box.value = start ?? (k in pending ? pending[k] : textOf(k) || (el.querySelector(".cell-text") || el).textContent.trim());
  Object.assign(box.style, { left: r.left + scrollX + "px", top: r.top + scrollY + "px",
    width: Math.max(r.width, 140) + "px", height: Math.max(r.height, 24) + "px" });
  document.body.appendChild(box);
  box.focus();
  if (start == null) box.select(); else box.setSelectionRange(box.value.length, box.value.length);
  box.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Escape") { close(); e.preventDefault(); return; }
    if (e.key !== "Enter" && e.key !== "Tab") return;
    const text = box.value;
    close();
    apply([{ k, text }]);
    select(move(k, e.key === "Enter" ? (e.shiftKey ? -1 : 1) : 0, e.key === "Tab" ? (e.shiftKey ? -1 : 1) : 0));
    e.preventDefault();
  });
  box.addEventListener("blur", () => setTimeout(() => { if (box) { const text = box.value; close(); if (text !== (k in pending ? pending[k] : textOf(k))) apply([{ k, text }]); } }, 0));
}

// ---- clipboard ----
function copy(e) {
  const ks = sel();
  if (!ks.length || box) return;
  const a = split(ks[0]), b = split(ks[ks.length - 1]), rows = [];
  for (let r = a.row; r <= b.row; r++) {
    const row = [];
    for (let c = a.col; c <= b.col; c++) { const k = join(a.sheet, c, r); row.push(textOf(k) || (td[k]?.textContent || "").trim()); }
    rows.push(row.join("\t"));
  }
  e.clipboardData.setData("text/plain", rows.join("\n"));
  e.preventDefault();
}
function paste(e) {
  if (!anchor || box) return;
  const text = e.clipboardData.getData("text/plain");
  if (!text) return;
  const { sheet, col, row } = split(sel()[0] || anchor), changes = [];
  text.replace(/\r/g, "").replace(/\n$/, "").split("\n").forEach((line, i) =>
    line.split("\t").forEach((v, j) => { const k = join(sheet, col + j, row + i); if (td[k]) changes.push({ k, text: v }); }));
  if (changes.length) apply(changes);
  e.preventDefault();
}

// ---- events ----
document.addEventListener("mousedown", (e) => {
  const el = e.target.closest?.("td[data-path]");
  const k = el && keyOf(el.dataset.path);
  if (k && !box) { select(k, e.shiftKey); window.focus(); }  // no preventDefault: the frame must take the keyboard
});
document.addEventListener("dblclick", (e) => {
  const el = e.target.closest?.("td[data-path]");
  const k = el && keyOf(el.dataset.path);
  if (k) edit(k);
});
document.addEventListener("copy", copy);
document.addEventListener("paste", paste);
document.addEventListener("keydown", (e) => {  // Cmd/Ctrl+S saves, as in Excel (the app does it)
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") { parent.postMessage({ simpSave: true }, "*"); e.preventDefault(); }
}, true);
document.addEventListener("keydown", (e) => {
  if (box || !anchor) return;
  const mod = e.metaKey || e.ctrlKey, cur = head || anchor;
  if (mod && e.key.toLowerCase() === "z") { if (e.shiftKey) travel(redo, undo, "after"); else travel(undo, redo, "before"); e.preventDefault(); return; }
  if (mod && e.key.toLowerCase() === "y") { travel(redo, undo, "after"); e.preventDefault(); return; }
  if (mod || e.altKey) return;
  const mv = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[e.key];
  if (mv) { const n = move(cur, mv[0], mv[1]); if (e.shiftKey) select(n, true); else select(n); e.preventDefault(); }
  else if (e.key === "Delete" || e.key === "Backspace") { apply(sel().filter((k) => textOf(k) !== "").map((k) => ({ k, text: "" }))); e.preventDefault(); }
  else if (e.key === "Enter" || e.key === "F2") { edit(cur); e.preventDefault(); }
  else if (e.key === "Tab") { select(move(cur, 0, e.shiftKey ? -1 : 1)); e.preventDefault(); }
  else if (e.key.length === 1) { edit(cur, e.key); e.preventDefault(); }
});

// saved: the file now holds what the page shows, so keep the page (selection, scroll) and only drop the marks
window.addEventListener("message", (e) => {  // discard: undo every unsaved step here, no reload
  if (e.source !== parent || !e.data?.simpDiscard) return;
  while (undo.length) travel(undo, redo, "before");
  redo.length = 0;
  tell();
});
window.addEventListener("message", (e) => {
  if (e.source !== parent || !e.data?.simpSaved) return;
  for (const k of Object.keys(pending)) { td[k]?.classList.remove("simp-dirty"); delete pending[k]; }
  for (const d of Object.keys(sizes)) delete sizes[d];
  undo.length = 0; redo.length = 0;
  tell();
});

for (const table of document.querySelectorAll("table")) headers(table);

// the app asks for focus after it shows the sheet, or for a cell to select
const first = decodeURIComponent(location.hash.slice(1));
if (first && keyOf(first)) select(keyOf(first));
tell();
