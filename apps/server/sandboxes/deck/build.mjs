// deck.jsx -> (React, then Chromium lays it out) -> officecli batch ops (JSON) + the rendered HTML.
// Usage: node build.mjs <deck.jsx> <ops.json> <deck.html>
// Pictures are cropped (object-fit: cover) or fitted (contain) and scaled to twice their shown size first, so the
// .pptx and the preview stay small (a phone photo is several MB; on a slide it needs a few hundred KB).
// The deck module: `export default function Deck() { return <>…<Slide>…</Slide>…</> }`, optional `export const css`.
import { spawnSync } from "node:child_process";
import { writeFileSync, mkdtempSync, existsSync, readFileSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { createRequire } from "node:module";
// esbuild, puppeteer-core and react live in the sandbox's node modules (NODE_PATH), which ESM imports do not search
const NODE = (process.env.NODE_PATH || "/opt/simp/node/node_modules").split(":")[0];
const need = createRequire(join(NODE, "_"));
const { build } = need("esbuild");
const puppeteer = need("puppeteer-core");
const sharp = need("sharp");

const HERE = dirname(fileURLToPath(import.meta.url));
const [src, opsOut, htmlOut] = process.argv.slice(2);
const W = 1280, H = 720, PT = 0.75;  // canvas px; 1 px = 0.75 pt (960 x 540 pt = 16:9)
const BASE = `*{box-sizing:border-box;margin:0;padding:0}body{background:#888}
.slide{width:${W}px;height:${H}px;position:relative;overflow:hidden;background:#fff;font-family:Arial,sans-serif;
font-size:24px;line-height:1.25;color:#111}
.slide *{overflow-wrap:anywhere}`;  // a long name or URL wraps inside its box instead of running off the slide

// 1. JSX -> one HTML page (React on the server side of the build, in this process)
const tmp = mkdtempSync(join(tmpdir(), "deck-"));
// a long deck comes in parts, <name>-1.jsx, <name>-2.jsx…: picked up here in order (the main file need not import
// them), and given the main file's exports and the deck components as globals (a part needs no imports either)
const srcAbs = resolve(src), base = srcAbs.replace(/\.jsx$/i, ""), mainText = readFileSync(srcAbs, "utf8");
const parts = readdirSync(dirname(srcAbs))
  .map((f) => [f, new RegExp(`^${base.split("/").pop().replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}-(\\d+)\\.jsx$`).exec(f)])
  .filter(([f, m]) => m && !mainText.includes(`./${f}`)).sort((a, b) => +a[1][1] - +b[1][1]).map(([f]) => join(dirname(srcAbs), f));
const entry = `import * as M from ${JSON.stringify(srcAbs)}; import * as R from "deck"; import "simp:globals";
${parts.map((f, i) => `import * as Q${i} from ${JSON.stringify(f)};`).join("\n")}
import { renderToStaticMarkup } from "react-dom/server"; import { createElement, Fragment } from "react";
Object.assign(globalThis, R, ${parts.map((_, i) => `Q${i}, `).join("")}M);
const missing = ${JSON.stringify(parts.map((f) => f.split("/").pop()))}.filter((f, i) => ![${parts.map((_, i) => `Q${i}`).join(", ")}][i].default);
if (missing.length) throw new Error(\`\${missing.join(", ")}: no \\\`export default function PartN() { return <>…slides…</>; }\\\`, so its slides are not in the deck\`);
const kids = [M.default, ${parts.map((_, i) => `Q${i}.default`).join(", ")}].filter(Boolean).map((C, i) => createElement(C, { key: i }));
module.exports.html = "<!doctype html><html><head><meta charset=utf-8><style>" + ${JSON.stringify(BASE)} + (M.css || "")
  + "</style></head><body>" + renderToStaticMarkup(createElement(Fragment, null, ...kids)) + "</body></html>";
module.exports.parts = ${JSON.stringify(parts.map((f) => f.split("/").pop()))};
const top = (h) => { let d = 0, n = 0; for (const m of h.matchAll(/<section\\b[^>]*>|<\\/section>/g)) { if (m[0][1] === "/") d--; else { if (d === 0 && m[0].includes("data-slide")) n++; d++; } } return n; };
module.exports.counts = kids.map((k) => top(renderToStaticMarkup(k)));`;
const bundle = join(tmp, "deck.cjs");
const fixed = [];
for (let round = 0; ; round++) try {
  await build({ stdin: { contents: entry, resolveDir: dirname(resolve(src)), loader: "jsx" }, bundle: true,
                platform: "node", format: "cjs", outfile: bundle, jsx: "automatic", logLevel: "silent",
                alias: { deck: join(HERE, "runtime.jsx") }, nodePaths: [NODE],
                plugins: [{ name: "main", setup(b) {  // a part importing the main file by any path ("../x", "./x.jsx")
                  const name = base.split("/").pop(), mine = new Set([srcAbs, ...parts]);
                  // the deck components and the main file's exports are globals before any part runs (a part may
                  // build slides at its top level)
                  b.onResolve({ filter: /^simp:globals$/ }, () => ({ path: "globals", namespace: "simp" }));
                  b.onLoad({ filter: /.*/, namespace: "simp" }, () => ({ resolveDir: dirname(srcAbs), loader: "js",
                    contents: `import * as R from "deck"; import * as M from ${JSON.stringify(srcAbs)}; Object.assign(globalThis, R, M);` }));
                  // a component declared at the top of any deck file is shared with every file (no exports needed)
                  b.onLoad({ filter: /\.jsx$/ }, (a) => mine.has(a.path) ? { loader: "jsx",
                    contents: readFileSync(a.path, "utf8").replace(/^(const|let|function)\s+([A-Z]\w*)\b/gm, "export $1 $2") } : undefined);
                  b.onResolve({ filter: /.*/ }, (a) => a.path.replace(/\.jsx$/, "").split("/").pop() === name && a.path.startsWith(".")
                    ? { path: srcAbs } : undefined);
                } }],
                loader: { ".jsx": "jsx", ".js": "jsx" } });
  break;
} catch (e) {
  // the two slips models make most, fixed in the source here so they cost no round: { } typed in JSX text,
  // and \" escapes in JSX text. esbuild stops at the first error in a file, so this repeats up to 40 times.
  const x = (e.errors || [])[0], loc = x && x.location;
  const file = loc && loc.file && resolve(loc.file);
  if (file && round < 40 && [srcAbs, ...parts].includes(file) && /Expected "}" but found|backslash in JSX/.test(x.text)) {
    const lines = readFileSync(file, "utf8").split("\n"), L = lines[loc.line - 1] ?? "";
    let out = null;
    if (/backslash/.test(x.text)) out = L.replace(/\\(["'])/g, "$1");
    else {
      const open = L.lastIndexOf("{", loc.column), close = L.indexOf("}", loc.column);
      if (open >= 0) out = L.slice(0, open) + "{'{'}" + (close > open ? L.slice(open + 1, close) + "{'}'}" + L.slice(close + 1) : L.slice(open + 1));
    }
    if (out != null && out !== L) {
      lines[loc.line - 1] = out; writeFileSync(file, lines.join("\n"));
      fixed.push(`${loc.file.split("/").pop()}:${loc.line}`); continue;
    }
  }
  const icons = (t) => {  // a react-icons name that does not exist: offer the nearest real ones
    const m = /react-icons\/(\w+)\/[^"]*" for import "(\w+)"/.exec(t);
    if (!m) return "";
    try {
      const names = Object.keys(createRequire(join(NODE, "x.js"))(`react-icons/${m[1]}`));
      const words = m[2].replace(/^[A-Z][a-z]?(?=[A-Z])/, "").split(/(?=[A-Z])/).map((w) => w.toLowerCase()).filter((w) => w.length > 2);
      const near = names.map((n) => [n, words.filter((w) => n.toLowerCase().includes(w)).length]).filter(([, k]) => k)
        .sort((x, y) => y[1] - x[1] || x[0].length - y[0].length).slice(0, 8).map(([n]) => n);
      return near.length ? ` (no such icon; in react-icons/${m[1]}: ${near.join(", ")})` : ` (no such icon in react-icons/${m[1]}: pick another)`;
    } catch { return ""; }
  };
  const hint = (t) => icons(t) || (/backslash in JSX/.test(t) ? ' (in JSX text write quotes as they are, " or \u201c\u201d; a backslash escape only works inside a {"string"})'
    : /Expected "}" but found/.test(t) ? " (a { or } in text must be written as {'{'} / {'}'}; check the braces around this line)" : "");
  const unclosed = (x) => {  // esbuild names the end of the file; the tag left open is what needs fixing
    const t = /opening "(\w+)" tag/.exec(x.text) || /closing "(\w+)" tag/.exec(x.text); const tag = t && t[1];
    if (!tag || !x.location || !/does not match|end of file before/.test(x.text)) return "";
    const lines = readFileSync(resolve(x.location.file), "utf8").split("\n"), open = [];
    lines.forEach((l, i) => { for (const m of l.matchAll(new RegExp(`<(/?)${tag}\\b[^>]*?(/?)>`, "g"))) {
      if (m[2]) continue; if (m[1]) open.pop(); else open.push(i + 1); } });
    return open.length ? ` (the <${tag}> opened on line ${open[open.length - 1]} is never closed)` : "";
  };
  console.error((e.errors || []).map((x) => `${x.location ? `${x.location.file}:${x.location.line}: ` : ""}${x.text}${hint(x.text)}${unclosed(x)}`).join("\n") || e.message);
  process.exit(2);
}
let loaded;
try {
  loaded = createRequire(import.meta.url)(bundle);
} catch (e) {
  const msg = String(e && e.message || e).split("\n")[0];
  const m = /^(\w+) is not defined/.exec(msg);
  // a lowercase {name} in text ("/users/{id}") is a path placeholder, not a variable: quote it and build again
  const round = +(process.env.DECK_FIX || 0);
  if (m && /^[a-z_]/.test(m[1]) && round < 20) {
    const re = new RegExp(`(?<![=\\w$])\\{${m[1]}\\}`, "g");
    let hit = false;
    for (const f of [srcAbs, ...parts]) {
      const t = readFileSync(f, "utf8"), u = t.replace(re, `{"{${m[1]}}"}`);
      if (u !== t) { writeFileSync(f, u); hit = true; }
    }
    if (hit) {
      const r = spawnSync(process.execPath, process.argv.slice(1), { stdio: "inherit", env: { ...process.env, DECK_FIX: String(round + 1) } });
      process.exit(r.status ?? 2);
    }
  }
  const hint = m ? ` (define ${m[1]} in ${src.split("/").pop()} with \`export const ${m[1]} = …\`: a part sees only the main file's exports and Slide, Art, Chart)`
    : /Objects are not valid as a React child/.test(msg) ? " (an object is rendered as text somewhere: render one of its fields, e.g. {item.t}, not {item})"
    : /Unterminated regular expression|Expected ";" but found/.test(msg) ? " (check the JSX just before this line: an unclosed tag or a stray / or })" : "";
  const at = /at (Part\d+|Deck|\w+) \(/.exec(String(e && e.stack || ""));
  console.error(`${at ? `in ${at[1]}: ` : ""}${msg}${hint}`);
  process.exit(2);
}
const { html, parts: partNames = [], counts = [] } = loaded;
// slides per file, so a wrong total can be fixed in the right file at once
const perFile = [["main", counts[0] ?? 0], ...partNames.map((f, i) => [f, counts[i + 1] ?? 0])].filter(([, c]) => c);
const measured = join(tmp, "measure.html");  // chromium lays out this one; htmlOut is the self-contained preview
writeFileSync(measured, html);

// 2. Chromium lays it out; read every box, text run, picture and chart with its real position
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || "/usr/local/bin/chromium",
                                         args: ["--no-sandbox", "--disable-dev-shm-usage", "--allow-file-access-from-files"] });
const page = await browser.newPage();
await page.setViewport({ width: W, height: H });
await page.goto(pathToFileURL(measured).href, { waitUntil: "load" });
await page.evaluate(() => document.fonts.ready);
// a <Slide> inside another <Slide> (a component that returns a Slide, used inside one) is content, not a new slide
const nested = await page.evaluate(() => {
  let n = 0;
  for (const el of [...document.querySelectorAll("[data-slide] [data-slide]")]) {
    el.removeAttribute("data-slide"); el.classList.remove("slide"); n++;
  }
  return n;
});
// a short bar right above or under the title is the most common AI-slide tell: drop it before anything is measured
const bars = await page.evaluate(() => {
  let n = 0;
  for (const sl of document.querySelectorAll("[data-slide]")) {
    let title = null, size = 0;
    for (const el of sl.querySelectorAll("h1,h2,h3,p,div,span")) {
      const f = parseFloat(getComputedStyle(el).fontSize);
      if (el.textContent.trim() && el.children.length === 0 && f > size) { size = f; title = el; }
    }
    if (!title) continue;
    const t = title.getBoundingClientRect();
    for (const el of sl.querySelectorAll("div,span,hr,i")) {
      if (el.textContent.trim() || el.children.length) continue;
      const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
      const filled = cs.backgroundColor !== "rgba(0, 0, 0, 0)" || parseFloat(cs.borderTopWidth) > 0;
      const near = (r.bottom <= t.top + 2 && t.top - r.bottom < 48) || (r.top >= t.bottom - 2 && r.top - t.bottom < 48);
      if (filled && r.height > 0 && r.height <= 12 && r.width <= 400 && near) { el.remove(); n++; }
    }
  }
  return n;
});
// fit: a slide whose text runs past its edges gets its text 10% smaller, once (never under 18 px), so a
// small overflow is fixed here instead of costing a rebuild; what still does not fit is reported below
const fitted = await page.evaluate((W, H) => {
  const out = {};
  for (const [n, slide] of [...document.querySelectorAll("[data-slide]")].entries()) {
    const S = slide.getBoundingClientRect();
    const over = () => [...slide.querySelectorAll("*")].some((el) => {
      if (!el.childNodes.length || ![...el.childNodes].some((c) => c.nodeType === 3 && c.textContent.trim())) return false;
      const r = el.getBoundingClientRect();
      return r.bottom - S.top > H + 1 || r.right - S.left > W + 1 || el.scrollHeight > el.clientHeight + 2 && getComputedStyle(el).overflow === "hidden";
    });
    let k = 1;
    while (over() && k > 0.95) {  // one 10% step: a bigger overflow means the slide says too much
      const texts = [...slide.querySelectorAll("*")].filter((el) => [...el.childNodes].some((c) => c.nodeType === 3 && c.textContent.trim()));
      if (texts.every((el) => parseFloat(getComputedStyle(el).fontSize) <= 18)) break;
      for (const el of texts) {
        const fs = parseFloat(getComputedStyle(el).fontSize);
        if (fs > 18) el.style.fontSize = Math.max(18, fs * 0.9) + "px";
      }
      k *= 0.9;
    }
    if (k < 1) out[n + 1] = Math.round(k * 100);
  }
  return out;
}, W, H);
const slides = await page.evaluate(() => {
  const color = (c) => {
    const m = /rgba?\(([^)]+)\)/.exec(c || "");
    if (!m) return null;
    const [r, g, b, a = "1"] = m[1].split(/[ ,/]+/).filter(Boolean);
    if (+a === 0) return null;
    return { hex: [r, g, b].map((x) => (+x).toString(16).padStart(2, "0")).join("").toUpperCase(), a: +a };
  };
  const inline = (el) => getComputedStyle(el).display.startsWith("inline") && !["IMG", "svg"].includes(el.tagName);
  const out = [];
  for (const slide of document.querySelectorAll("[data-slide]")) {
    const S = slide.getBoundingClientRect(), items = [], warn = [];
    const box = (el) => { const r = el.getBoundingClientRect(); return { x: r.left - S.left, y: r.top - S.top, w: r.width, h: r.height }; };
    const runsOf = (el) => {  // text + its inline children, each piece with its own style
      const runs = [];
      const walk = (node) => {
        for (const c of node.childNodes) {
          if (c.nodeType === 3) {
            const t = c.textContent.replace(/\s+/g, " ");
            if (!t.trim() && !runs.length) continue;
            const cs = getComputedStyle(c.parentElement);
            runs.push({ text: t, size: parseFloat(cs.fontSize), color: color(cs.color)?.hex || "000000",
                        bold: +cs.fontWeight >= 600, italic: cs.fontStyle === "italic",
                        underline: cs.textDecorationLine.includes("underline"),
                        font: cs.fontFamily.split(",")[0].replace(/["']/g, "").trim(),
                        upper: cs.textTransform === "uppercase", spacing: parseFloat(cs.letterSpacing) || 0 });
          } else if (c.nodeType === 1 && c.tagName === "BR") runs.push({ br: true });
          else if (c.nodeType === 1 && inline(c)) walk(c);
        }
      };
      walk(el);
      while (runs.length && !runs[runs.length - 1].br && !runs[runs.length - 1].text.trim()) runs.pop();
      if (runs.length && runs[runs.length - 1].text) runs[runs.length - 1].text = runs[runs.length - 1].text.trimEnd();
      if (runs.length && runs[0].text) runs[0].text = runs[0].text.trimStart();
      return runs;
    };
    const visit = (el) => {
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden" || +cs.opacity === 0) return;
      const b = box(el), id = el.getAttribute("data-src-id") || "";
      if (el !== slide) {
        if (el.dataset.chart) { items.push({ kind: "chart", ...b, spec: JSON.parse(el.dataset.chart), id }); return; }
        if (el.tagName === "IMG") { items.push({ kind: "picture", ...b, src: el.dataset.src || el.getAttribute("src"),
                                                 fit: cs.objectFit, pos: cs.objectPosition, id }); return; }
        if (el.tagName.toLowerCase() === "svg") { items.push({ kind: "svg", ...b, svg: el.outerHTML, id }); return; }
        const fill = color(cs.backgroundColor), bw = parseFloat(cs.borderTopWidth) || 0;
        if (cs.backgroundImage !== "none") warn.push(`${el.tagName.toLowerCase()}.${el.className}: background-image is not carried over (use a solid colour, or an <Art> picture)`);
        if (cs.boxShadow !== "none") warn.push(`${el.tagName.toLowerCase()}.${el.className}: box-shadow is not carried over`);
        if (fill || bw) items.push({ kind: "box", ...b, fill, border: bw ? { w: bw, c: color(cs.borderTopColor) } : null,
                                     radius: parseFloat(cs.borderTopLeftRadius) || 0, opacity: +cs.opacity, id });
      }
      const hasText = [...el.childNodes].some((c) => c.nodeType === 3 && c.textContent.trim());
      if (el !== slide && hasText && !inline(el)) {
        const pl = parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth), pt = parseFloat(cs.paddingTop) + parseFloat(cs.borderTopWidth);
        const pr = parseFloat(cs.paddingRight) + parseFloat(cs.borderRightWidth), pb = parseFloat(cs.paddingBottom) + parseFloat(cs.borderBottomWidth);
        const lh = cs.lineHeight === "normal" ? 1.2 : parseFloat(cs.lineHeight) / parseFloat(cs.fontSize);
        const bullet = el.tagName === "LI" && cs.listStyleType !== "none" ? (el.parentElement.tagName === "OL" ? "numbered" : "bullet") : null;
        items.push({ kind: "text", x: b.x + pl, y: b.y + pt, w: b.w - pl - pr, h: b.h - pt - pb, runs: runsOf(el), align: cs.textAlign,
                     valign: cs.display.includes("flex") ? ({ center: "middle", "flex-end": "bottom" }[cs.alignItems] || "top") : "top",
                     lh, bullet, id });
      }
      for (const c of el.children) if (!(hasText && inline(c))) visit(c);
    };
    visit(slide);
    out.push({ bg: color(getComputedStyle(slide).backgroundColor)?.hex, notes: slide.dataset.notes || "", items, warn });
  }
  return out;
});

// 3. officecli batch ops (the same props office_build's XML path uses)
const pt = (px) => `${Math.round(px * PT * 100) / 100}pt`;
const localPath = (p) => ((p || "").startsWith("file://") ? decodeURIComponent(p.slice(7)) : p || "");
const isSvg = (p) => /\.svg$/i.test(p);
let pics = 0;
// a raster picture as shown: cover = cropped to the box, otherwise fitted inside it (centred, aspect kept, as the
// browser drew it; PowerPoint would stretch it to the box); scaled to at most twice its shown size
async function picture(it) {
  const path = localPath(it.src);
  if (isSvg(path)) return { src: path, x: it.x, y: it.y, w: it.w, h: it.h };  // vector: as is
  const cover = it.fit === "cover", W2 = Math.max(1, Math.round(it.w * 2)), H2 = Math.max(1, Math.round(it.h * 2));
  const pos = /left/.test(it.pos) ? "left" : /right/.test(it.pos) ? "right" : /top/.test(it.pos) ? "top"
    : /bottom/.test(it.pos) ? "bottom" : "centre";
  const meta = await sharp(path).metadata();
  const png = meta.hasAlpha || meta.format === "png" || meta.format === "gif";
  let img = sharp(path).rotate();
  img = it.fit === "fill" ? img.resize({ width: W2, height: H2, fit: "fill" })
    : img.resize({ width: W2, height: H2, fit: cover ? "cover" : "inside", position: pos, withoutEnlargement: true });
  const out = join(tmp, `pic-${++pics}.${png ? "png" : "jpg"}`);
  const info = await (png ? img.png() : img.jpeg({ quality: 85, mozjpeg: true })).toFile(out);
  if (cover || it.fit === "fill") return { src: out, x: it.x, y: it.y, w: it.w, h: it.h };
  const k = Math.min(it.w / info.width, it.h / info.height), w = info.width * k, h = info.height * k;
  return { src: out, x: it.x + (it.w - w) / 2, y: it.y + (it.h - h) / 2, w, h };
}
const ops = [{ command: "set", path: "/", props: { slideWidth: pt(W), slideHeight: pt(H) } }];
const problems = new Map(), errors = [];
const warnings = { push: (m) => { const [, n, rest] = /^slide (\d+): ([\s\S]*)$/.exec(m) || [, 0, m];
  if (!problems.has(+n)) problems.set(+n, []); problems.get(+n).push(rest); } };  // grouped per slide below
for (const [i, s] of slides.entries()) {
  const n = i + 1, at = `/slide[${n}]`;
  ops.push({ command: "add", parent: "/", type: "slide", props: s.bg ? { background: "#" + s.bg } : {} });
  let k = 0;
  for (const w of s.warn) warnings.push(`slide ${n}: ${w}`);
  for (const it of s.items) {
    const sid = String(n * 1000 + ++k), geo = { x: pt(it.x), y: pt(it.y), width: pt(it.w), height: pt(it.h) };
    if (it.x < -1 || it.y < -1 || it.x + it.w > W + 1 || it.y + it.h > H + 1) {
      if (it.kind === "text") warnings.push(`slide ${n}: ~ text "${(it.runs[0]?.text || "").slice(0, 30)}" runs off the slide`);
    }
    if (it.kind === "box") {
      const props = { id: sid, name: `box${k}`, ...geo, fill: it.fill ? "#" + it.fill.hex : "none",
                      line: it.border ? `#${it.border.c?.hex || "000000"}:${Math.round(it.border.w * PT * 100) / 100}pt` : "none",
                      geometry: "rect" };
      if (it.radius) props.geometry = "roundRect", props.adj = `adj:val ${Math.round(Math.min(50000, it.radius / Math.min(it.w, it.h) * 100000))}`;
      const a = (it.fill ? it.fill.a : 1) * it.opacity;
      if (a < 1) props.opacity = String(Math.round(a * 100) / 100);
      ops.push({ command: "add", parent: at, type: "shape", props });
    } else if (it.kind === "picture") {
      if (!it.src || (localPath(it.src).startsWith("/") && !existsSync(localPath(it.src)))) {
        errors.push(`slide ${n}: picture not found: ${it.src || "(no src)"} (save it first, e.g. office.art(..., out=...))`);
        continue;
      }
      let p;
      try { p = await picture(it); } catch (e) {
        errors.push(`slide ${n}: picture ${it.src} could not be read (${e.message})`);
        continue;
      }
      ops.push({ command: "add", parent: at, type: "picture", props: { id: sid, name: `picture${k}`, src: p.src,
                 x: pt(p.x), y: pt(p.y), width: pt(p.w), height: pt(p.h) } });
    } else if (it.kind === "svg") {
      const f = join(tmp, `inline-${n}-${k}.svg`);
      writeFileSync(f, it.svg.includes("xmlns") ? it.svg : it.svg.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"'));
      ops.push({ command: "add", parent: at, type: "picture", props: { id: sid, name: `drawing${k}`, ...geo, src: f } });
    } else if (it.kind === "chart") {
      const c = it.spec, types = { donut: "doughnut" };
      const props = { id: sid, name: `chart${k}`, ...geo, chartType: types[c.type] || c.type,
                      data: (c.series || []).map((x, j) => `${String(x.name || `Series ${j + 1}`).replace(/[:;]/g, " ")}:${x.values.join(",")}`).join(";"),
                      legend: c.legend || (["pie", "doughnut", "donut"].includes(c.type) ? "right" : "none") };
      if (c.categories) props.categories = c.categories.join(",");
      const round = ["pie", "doughnut", "donut"].includes(c.type);
      if (!round && c.type !== "scatter" && !c.axis) {  // quiet frame: values on the data, no grid, no value axis
        Object.assign(props, { gridlines: "false", valaxisvisible: "false" });
        if (!c.labels) c.labels = "value";
      }
      if (c.labels && c.labels !== "none") {  // on a slice: white; beside a bar or point: the axis text colour
        props.dataLabels = c.labels;
        props.labelfont = `${Math.round(c.fontSize * PT * 10) / 10}:${round ? "FFFFFF" : (c.textColor || "#595959").replace("#", "")}`;
      }
      if (c.unknown?.length) warnings.push(`slide ${n}: <Chart> ignores ${c.unknown.join(", ")} (it takes type, categories, series, colors, legend, labels, axis, fontSize, textColor, className, style)`);
      // no colours given: the same palette the HTML preview draws with
      props.colors = (c.colors?.length ? c.colors : ["#3182F6", "#F59E0B", "#10B981", "#EF4444", "#8B5CF6", "#64748B"])
        .map((x) => x.replace("#", "")).join(",");
      const spec = `${Math.round(c.fontSize * PT * 10) / 10}:${(c.textColor || "#595959").replace("#", "")}`;
      Object.assign(props, { axisfont: spec, legendFont: spec });
      ops.push({ command: "add", parent: at, type: "chart", props });
    } else if (it.kind === "text" && it.runs.length) {
      const shape = `${at}/shape[@id=${sid}]`;
      // a little extra width: PowerPoint's text metrics differ slightly from Chromium's; never wrap earlier
      ops.push({ command: "add", parent: at, type: "shape", props: { id: sid, name: `text${k}`, x: geo.x, y: geo.y,
        width: pt(it.w * 1.03 + 2), height: geo.height, fill: "none", line: "none", margin: "0pt",
        valign: it.valign, autoFit: "none", lineSpacing: `${Math.round(it.lh * 100) / 100}x` } });
      const paras = [[]];
      for (const r of it.runs) r.br ? paras.push([]) : paras[paras.length - 1].push(r);
      const align = { start: "left", end: "right", justify: "justify" }[it.align] || it.align;
      paras.forEach((runs, p) => {
        const pp = { align: ["left", "right", "center", "justify"].includes(align) ? align : "left" };
        if (it.bullet) pp.list = it.bullet;
        ops.push({ command: "add", parent: shape, type: "paragraph", props: pp });
        for (const r of runs.length ? runs : [{ text: " ", size: 12, color: "000000" }]) {
          const rp = { text: r.upper ? r.text.toUpperCase() : r.text, size: pt(r.size), color: "#" + r.color };
          if (r.bold) rp.bold = "true";
          if (r.italic) rp.italic = "true";
          if (r.underline) rp.underline = "true";
          if (r.font) rp.font = r.font;
          if (r.spacing) rp.spacing = String(Math.round(r.spacing * PT * 100) / 100);  // points, a bare number
          ops.push({ command: "add", parent: `${shape}/paragraph[${p + 2}]`, type: "run", props: rp });
        }
      });
      ops.push({ command: "remove", path: `${shape}/paragraph[1]` });
    }
  }
  if (s.notes) ops.push({ command: "add", parent: at, type: "notes", props: { text: s.notes } });
}
// the whole slide: content that ends below the slide (the slide clips it) is the usual cause of "runs off the slide"
slides.forEach((s, i) => {
  const bottom = Math.max(0, ...s.items.filter((x) => x.kind === "text").map((x) => x.y + x.h));
  if (bottom > H + 1) warnings.push(`slide ${i + 1}: its content is ${Math.round(bottom - H)}px taller than the slide `
    + `(ends at ${Math.round(bottom)}px of ${H}): cut text, shrink sizes or gaps, or split the slide`);
});
if (!slides.length) errors.push("the deck has no slides: Deck() must return <Slide> elements (check that every part returns its slides)");
writeFileSync(opsOut, JSON.stringify(ops));
const fittedHtml = Object.keys(fitted).length || bars || nested ? "<!doctype html>" + await page.evaluate(() => document.documentElement.outerHTML) : html;
await browser.close();
writeFileSync(htmlOut, await preview(fittedHtml, slides.length));
if (nested) warnings.push(`${nested} <Slide> elements sat inside another <Slide> and were kept as that slide's content: a component used inside a Slide must not return a Slide`);
const grouped = [...problems].sort((a, b) => a[0] - b[0]).map(([n, ws]) => `${n ? `slide ${n}: ` : ""}${[...new Set(ws)].join("; ")}`);
console.log(JSON.stringify({ slides: slides.length, ops: ops.length, warnings: grouped, errors, files: perFile }));
if (errors.length) process.exit(3);

// ---- the preview: one file that shows anywhere (pictures inlined), with a small slide viewer ---------------------------
async function preview(html, count) {
  // pictures inlined, each scaled down once to at most 1600 px wide (the slide is 1280): a small page that opens fast
  const seen = new Map();
  for (const [, path] of html.matchAll(/src="file:\/\/([^"]+)"/g)) {
    if (seen.has(path)) continue;
    const p = decodeURIComponent(path);
    try {
      if (isSvg(p)) { seen.set(path, `data:image/svg+xml;base64,${readFileSync(p).toString("base64")}`); continue; }
      const m = await sharp(p).metadata(), png = m.hasAlpha || m.format === "png" || m.format === "gif";
      const img = sharp(p).rotate().resize({ width: 1600, withoutEnlargement: true });
      seen.set(path, `data:image/${png ? "png" : "jpeg"};base64,${(await (png ? img.png() : img.jpeg({ quality: 82 })).toBuffer()).toString("base64")}`);
    } catch { /* left as a file link */ }
  }
  const inlined = html.replace(/src="file:\/\/([^"]+)"/g, (m, path) => (seen.has(path) ? `src="${seen.get(path)}"` : m));
  const viewerCss = `<style>
html,body{height:100%}body.deck-ui{background:#2a2b2e;display:flex;overflow:hidden;font-family:system-ui,sans-serif}
.deck-thumbs{width:200px;flex:none;overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:10px;background:#1f2023}
.deck-thumb{position:relative;width:176px;height:99px;overflow:hidden;border-radius:6px;outline:2px solid transparent;cursor:pointer;flex:none}
.deck-thumb.on{outline-color:#6aa2ff}.deck-thumb>.slide{transform:scale(.1375)!important;transform-origin:0 0;pointer-events:none}
.deck-thumb span{position:absolute;left:6px;bottom:4px;font-size:11px;color:#fff;text-shadow:0 0 3px #000}
.deck-main{flex:1;display:flex;flex-direction:column;min-width:0}
.deck-bar{display:flex;gap:8px;align-items:center;padding:8px 12px;color:#ccc;font-size:13px}
.deck-bar button{background:#3a3b40;color:#fff;border:0;border-radius:6px;padding:6px 12px;cursor:pointer;font-size:13px}
.deck-stage{flex:1;position:relative;overflow:hidden}.deck-stage>.slide{position:absolute!important;transform-origin:0 0;box-shadow:0 8px 30px #0008}
.deck-stage>.slide:not(.on){display:none!important}
.deck-ui:fullscreen .deck-thumbs,.deck-ui:fullscreen .deck-bar,.deck-ui.presenting .deck-thumbs,.deck-ui.presenting .deck-bar{display:none}
.deck-ui:fullscreen,.deck-ui.presenting{background:#000}.deck-ui.presenting .deck-stage{cursor:pointer}
@media (max-width:900px){.deck-thumbs{width:104px;padding:8px;gap:8px}.deck-thumb{width:88px;height:49.5px}
.deck-thumb>.slide{transform:scale(.06875)!important}}
@media (max-width:520px){.deck-thumbs{display:none}}
</style>`;
  const viewerJs = `<script>(function(){
var b=document.body,s=[].slice.call(document.querySelectorAll("[data-slide]"));if(!s.length)return;
b.classList.add("deck-ui");var th=document.createElement("nav");th.className="deck-thumbs";
var main=document.createElement("div");main.className="deck-main";
main.innerHTML='<div class="deck-bar"><button data-a="prev">&lsaquo;</button><span class="deck-n"></span><button data-a="next">&rsaquo;</button><span style="flex:1"></span><button data-a="present">Present</button></div><div class="deck-stage"></div>';
var st=main.querySelector(".deck-stage"),n=main.querySelector(".deck-n"),i=0;
s.forEach(function(x,k){var t=document.createElement("div");t.className="deck-thumb";t.appendChild(x.cloneNode(true));
var l=document.createElement("span");l.textContent=k+1;t.appendChild(l);t.onclick=function(){go(k)};th.appendChild(t);st.appendChild(x)});
b.appendChild(th);b.appendChild(main);
function full(){return !!document.fullscreenElement||b.classList.contains("presenting")}
function present(){  // our own fullscreen when allowed; inside an app's frame, ask the page around it
if(b.requestFullscreen){b.requestFullscreen().catch(function(){parent.postMessage({simpDeck:"present"},"*")})}
else parent.postMessage({simpDeck:"present"},"*")}
window.addEventListener("message",function(e){var d=e.data||{};if(d.simpDeck==="presenting"){b.classList.toggle("presenting",!!d.on);fit()}});
function fit(){var r=st.getBoundingClientRect(),k=Math.min(r.width/1280,r.height/720)*(full()?1:.94);
s.forEach(function(x){x.style.transform="scale("+k+")";x.style.left=(r.width-1280*k)/2+"px";x.style.top=(r.height-720*k)/2+"px"})}
function go(k){i=Math.max(0,Math.min(s.length-1,k));s.forEach(function(x,j){x.classList.toggle("on",j===i)});
[].forEach.call(th.children,function(t,j){t.classList.toggle("on",j===i);if(j===i)t.scrollIntoView({block:"nearest"})});n.textContent=(i+1)+" / "+s.length}
main.onclick=function(e){var a=e.target.getAttribute&&e.target.getAttribute("data-a");if(a==="prev")go(i-1);if(a==="next")go(i+1);
if(a==="present")present()};
st.onclick=function(e){if(full())go(i+1)};
document.addEventListener("keydown",function(e){if(["ArrowRight","ArrowDown","PageDown"," "].indexOf(e.key)>=0){go(i+1);e.preventDefault()}
if(["ArrowLeft","ArrowUp","PageUp"].indexOf(e.key)>=0){go(i-1);e.preventDefault()}});
window.addEventListener("resize",fit);document.addEventListener("fullscreenchange",fit);go(0);fit()})();</script>`;
  return inlined.replace("<head>", `<head><meta name="simp-deck" content="${count}">`).replace("</style>", "</style>" + viewerCss)
    .replace("</body>", viewerJs + "</body>");
}
