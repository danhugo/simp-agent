"""Office files through officecli (a .NET CLI, run in the agent's env/sandbox).

Three tools, one job each:
- office_build(source): build a .pptx from a deck folder (design.xml + one XML file per slide, a small declarative
  syntax on a 1280x720 px canvas) or a .docx from a Markdown file; then check it (schema, text overflow, off-slide
  boxes) and report problems by file and element id. The source is the truth: edit it and build again.
- office_read(path, view): outline / text of any .pptx/.docx/.xlsx (also files the user brought).
- office_run(code): code mode. Runs a Python script with `office` (office_rt.py: officecli as an API, edits batched)
  in one call, then checks every file it changed and looks at the screenshots it took.
A build remembers the output's hash, so a file changed elsewhere (e.g. in PowerPoint) is not overwritten silently."""

from __future__ import annotations

import html
import json
import os
import re
import shlex
import time
import uuid
import xml.etree.ElementTree as ET

import logging

from ..agent import AgentTool
from ..ai import UserMessage
from ..coding.tools import look
from .office_layouts import LAYOUTS, THEMES, Layouts, theme_design

W, H, PT = 1280, 720, 0.75  # canvas px; 1 px = 0.75 pt (960 x 540 pt = 16:9)
CM_PX = 1 / 0.026458333  # px per cm
OUT_MAX = 12_000
PRINT_PDF = "chromium --headless --no-pdf-header-footer"  # the sandbox's chromium wrapper adds its flags
# officecli's docx HTML draws each page as a box of A4 height plus its margins (and chromium adds its own): printed as
# is, every page spills onto a blank next one. Print it on A4 with no extra margins and no forced box height.
PRINT_CSS = ("<style>@page{size:A4;margin:0}html,body{margin:0;background:#fff}.page-wrapper{padding:0!important;"
             "margin:0!important;background:none!important}.page{box-sizing:border-box;min-height:0!important;"
             "margin:0 auto!important;box-shadow:none!important}</style>")


def print_css_cmd(html: str) -> str:
    """Shell that puts PRINT_CSS into an officecli HTML file before chromium prints it."""
    return ("python3 -c " + shlex.quote("import sys; p = sys.argv[1]; s = open(p).read(); "
                                        f"open(p, 'w').write(s.replace('</head>', {PRINT_CSS!r} + '</head>', 1))") + f" {html}")
READABLE = 18  # px on the 1280x720 canvas (13.5 pt): smaller body text is not readable when presented
RUNTIME = open(os.path.join(os.path.dirname(__file__), "office_rt.py"), encoding="utf-8").read()  # copied into the env
BOOK = open(os.path.join(os.path.dirname(__file__), "office_book.py"), encoding="utf-8").read()  # `from book import Book`
# runs the agent's main.py with `office` imported; its traceback keeps main.py's own line numbers
BOOT = ("import os, runpy, office\n"
        "runpy.run_path(os.environ['OFFICE_SCRIPT'], init_globals={'office': office}, run_name='__main__')\n")
RUN_DOC = """Run a Python script that reads or edits .pptx/.docx/.xlsx files through `office` (officecli as an API), all
in one call. Use it to change a file in place (one the user brought, or one with no deck/.md source), to inspect a file
in depth, or to make files that office_build can't. Write the whole job as one script: loops, conditions, reading then
editing. Edits are queued and sent as one atomic batch (all apply or none) before the next read and at the end; every
file is closed at the end, then each changed file is checked (schema + issues) and screenshots are looked at for you.
Errors name the script line. print() what you want to see; output over 12k chars is cut.

d = office.open(path) | office.create(path, force=False)      # .pptx .docx .xlsx
Read (Python data): d.get(path='/') -> Node; d.query(selector) -> [Node]  (Node: .path .type .text .props .children,
  .set(**p) .remove()); d.view(mode, start=, end=, max_lines=, range=, cols=) -> str, mode: outline | text | annotated
  (text with element paths) | stats | forms | html; d.raw(part); d.dump(path)  (checks run for you after the script)
Edit (queued): d.add(parent, type, before=, after=, index=, **props) -> .path of the new element; d.set(path, **props);
  d.remove(path); d.move(path, to=, before=, after=, index=); d.swap(p1, p2); d.replay(batch_items); d.flush()
Low level: d.raw_set(part, xpath, action, xml); d.add_part(parent, type); d.import_csv('/Sheet1', csv, header=True);
  d.refresh(); office.merge(template, out, data_dict)
Look: d.screenshot(page=2 | grid=True | sheet='Summary' (xlsx) | range='/slide[1]/shape[@id=3]' or 'Sheet1!A1:D9'); d.export('x.html'|'x.svg', or 'x.pdf' for a .docx)
Artwork: office.art_search('fish') -> names; office.art('fish', out='/work/a/fish.svg', tint=('#9EEFBC', '#1E2A8A'))
  -> an .svg in the deck's colours (kind='icon' + color= for line icons); place with d.add(slide, 'picture', src=...)
Docs: office.help('pptx') lists elements; office.help('pptx', 'shape') gives its props; office.search('shadow', 'pptx')
Any other command: office.cli('view', 'a.pptx', 'stats')
Paths: /slide[2]/shape[@id=5], /slide[1]/table[1]/tr[2]/tc[1], /body/p[3], /Sheet1/B4. Selectors: 'shape',
'slide[2] > shape', 'shape:contains("Q3")'. Props are officecli props, values as Python (True, 12, '2cm', 'FF0000');
a dotted prop takes __: font__latin='Arial'. Look up props with office.help before guessing.
Common: pptx d.add('/', 'slide', title=...) (a new .pptx has NO slides), then 'shape', 'textbox', 'table' (rows=, cols=),
'row' (c1=, c2=), 'picture', 'chart'; docx d.add('/body', 'paragraph', text=, style=); xlsx d.set('/Sheet1/A1',
value=…) or formula='SUM(A1:A9)'.
Each call is a new process: nothing (d, variables) carries over, so open the file again. Screenshots are looked at
for you and their answer is in the result; the PNGs are temporary (pass out='/work/x.png' to keep one)."""


_log = logging.getLogger(__name__)


class SourceError(Exception):
    pass


def _num(el, attr, default=None, where=""):
    v = el.get(attr)
    if v is None:
        if default is None:
            raise SourceError(f"{where}: missing {attr}")
        return default
    try:
        return float(v)
    except ValueError:
        raise SourceError(f"{where}: {attr}={v!r} is not a number") from None


def _pt(px: float) -> str:
    return f"{round(px * PT, 2):g}pt"


class Design:
    def __init__(self, text: str):
        try:
            root = ET.fromstring(text)
        except ET.ParseError as e:
            raise SourceError(f"design.xml: {e}") from None
        if root.tag != "design":
            raise SourceError("design.xml: the root element must be <design>")
        if root.get("theme"):  # a built-in theme; <color>/<font> children override its entries
            if root.get("theme") not in THEMES:
                raise SourceError(f"design.xml: unknown theme {root.get('theme')!r} (have: {', '.join(THEMES)})")
            own, root = list(root), ET.fromstring(theme_design(root.get("theme")))
            for c in own:  # an override changes only the attributes it gives (a font keeps its size)
                old = next((o for o in root if (o.tag, o.get("name")) == (c.tag, c.get("name"))), None)
                if old is None:
                    root.append(c)
                else:
                    old.attrib.update(c.attrib)
        self.colors = {c.get("name"): c.get("value") for c in root.iter("color")}
        self.fonts = {f.get("name"): (f.get("family"), float(f.get("size") or 18)) for f in root.iter("font")}

    def color(self, v: str | None, where: str) -> str | None:
        if v is None or v == "none":
            return v
        if v.startswith("#"):
            if not re.fullmatch(r"#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", v):
                raise SourceError(f"{where}: bad color {v!r} (use #RRGGBB, #RRGGBBAA or a design.xml name)")
            return v.upper()
        if v not in self.colors:
            raise SourceError(f"{where}: unknown color {v!r} (design.xml has: {', '.join(self.colors) or 'none'})")
        return self.colors[v].upper()

    def font(self, v: str | None, where: str) -> tuple[str | None, float]:
        if v is None:
            return self.fonts.get("body", (None, 18))
        if v in self.fonts:
            return self.fonts[v]
        if re.fullmatch(r"[a-z][a-z0-9-]*", v):
            raise SourceError(f"{where}: unknown font {v!r} (design.xml has: {', '.join(self.fonts) or 'none'})")
        return v, 18  # a literal family


GEOMETRY = {"rect": "rect", "ellipse": "ellipse", "triangle": "triangle", "diamond": "diamond", "arrow": "rightArrow",
            "chevron": "chevron", "star": "star5", "hexagon": "hexagon", "pentagon": "pentagon", "parallelogram": "parallelogram"}
CHARTS = {"bar": "bar", "column": "column", "line": "line", "area": "area", "pie": "pie", "donut": "doughnut", "scatter": "scatter"}
INLINE = {"strong": {"bold": "true"}, "em": {"italic": "true"}, "u": {"underline": "true"}, "span": {}}


class Deck:
    """XML sources -> officecli batch ops. ids maps (slide number, shape id) -> 'file #element' for problem reports."""

    def __init__(self, design: Design):
        self.d, self.ops, self.ids, self.errors, self.warnings, self.total = design, list(), dict(), list(), list(), 0

    def slide(self, n: int, fname: str, text: str) -> None:
        try:
            root = ET.fromstring(text)
        except ET.ParseError as e:
            self.errors.append(f"{fname}: {e}")
            return
        unescape(root)
        if root.tag != "slide":
            self.errors.append(f"{fname}: the root element must be <slide>")
            return
        if root.get("layout"):
            try:
                gen = Layouts(self.d.colors).build(root, n, self.total)
            except (ValueError, SourceError) as e:
                self.errors.append(f"{fname}: {e}")
                return
            root = ET.Element("slide")
            root.extend(gen)
            self._readable(fname, gen)
        bg = root.find("background")
        try:
            props = {"background": self.d.color(bg.get("color"), f"{fname} <background>")} if bg is not None else {}
        except SourceError as e:
            self.errors.append(str(e))
            props = {}
        self.ops.append({"command": "add", "parent": "/", "type": "slide", "props": props})
        for k, el in enumerate(e for e in root if e.tag != "background"):
            sid = n * 1000 + k + 1
            name = el.get("id") or f"{el.tag}{k + 1}"
            where = f"{fname} <{el.tag} id={name}>"
            self.ids[(n, sid)] = f"{fname} #{name}"
            try:
                getattr(self, "_" + el.tag, self._unknown)(n, sid, name, el, where)
            except SourceError as e:
                self.errors.append(str(e))

    def _readable(self, fname: str, gen: list) -> None:
        """A layout shrinks text to fit its box; below READABLE px it is too small to read from a seat."""
        for el in gen:
            if el.tag not in ("text", "table") or el.get("font") == "caption":
                continue
            size = float(el.get("size") or READABLE)
            if size < READABLE:
                cut = round(100 * (1 - (size / READABLE) ** 2))
                self.warnings.append(f"{fname} #{el.get('id') or el.tag}: text shrank to {size:g}px to fit (readable: "
                                     f"{READABLE:g}px+). Cut its words by about {max(cut, 10)}% or split the slide")

    def _unknown(self, n, sid, name, el, where):
        raise SourceError(f"{where}: unknown element (use text, shape, image, chart, table)")

    def _box(self, el, where, line=False, bleed=False) -> dict:
        """bleed: a decoration (image, shape) may run off the slide edge, as long as part of it is on the slide."""
        x, y = _num(el, "x", 0, where), _num(el, "y", 0, where)
        w, h = _num(el, "width", where=where), _num(el, "height", where=where)
        if bleed:
            if x >= W or y >= H or x + w <= 0 or y + h <= 0:
                raise SourceError(f"{where}: box {x:g},{y:g} {w:g}x{h:g} is entirely off the {W}x{H} canvas")
        elif not line and (x < 0 or y < 0 or x + w > W + 0.5 or y + h > H + 0.5):
            raise SourceError(f"{where}: box {x:g},{y:g} {w:g}x{h:g} leaves the {W}x{H} canvas")
        p = {"x": _pt(x), "y": _pt(y), "width": _pt(w), "height": _pt(h)}
        if el.get("rotation"):
            p["rotation"] = el.get("rotation")
        return p

    def _text(self, n, sid, name, el, where):
        family, size = self.d.font(el.get("font"), where)
        size = _num(el, "size", size, where)
        base = {"size": _pt(size), "color": self.d.color(el.get("color"), where) or "#000000"}
        if family:
            base["font"] = family
        if el.get("bold") == "true":
            base["bold"] = "true"
        props = {"id": str(sid), "name": name, **self._box(el, where), "fill": self.d.color(el.get("fill"), where) or "none",
                 "line": "none", "margin": _pt(_num(el, "padding", 0, where)),
                 "valign": {"middle": "middle", "bottom": "bottom"}.get(el.get("anchor"), "top"),
                 "autoFit": "normal" if el.get("autofit") == "shrink" else "none"}
        if el.get("line-height"):
            props["lineSpacing"] = f"{_num(el, 'line-height', where=where):g}x"
        self.ops.append({"command": "add", "parent": f"/slide[{n}]", "type": "shape", "props": props})
        shape = f"/slide[{n}]/shape[@id={sid}]"
        paras = self._paragraphs(el, base, el.get("align"), where)
        if not paras:
            raise SourceError(f"{where}: no text")
        if el.get("space-after"):
            for pprops, _ in paras:
                pprops["spaceAfter"] = _pt(_num(el, "space-after", where=where))
        for i, (pprops, runs) in enumerate(paras):
            self.ops.append({"command": "add", "parent": shape, "type": "paragraph", "props": pprops})
            for r in runs:  # +2: a new shape starts with one empty paragraph (removed below)
                self.ops.append({"command": "add", "parent": f"{shape}/paragraph[{i + 2}]", "type": "run", "props": r})
        self.ops.append({"command": "remove", "path": f"{shape}/paragraph[1]"})

    def _paragraphs(self, el, base, align, where) -> list:
        blocks = [c for c in el if c.tag in ("p", "ul", "ol")]
        if not blocks:
            return [({"align": align or "left"}, self._runs(el, base, where))]
        out = list()
        for b in blocks:
            if b.tag == "p":
                out.append(({"align": b.get("align") or align or "left"}, self._runs(b, base, where)))
            else:
                self._list(b, base, align, where, 0, out)
        return [(p, r) for p, r in out if r]

    def _list(self, lst, base, align, where, level, out):
        for li in lst.findall("li"):
            nested = [c for c in li if c.tag in ("ul", "ol")]
            for c in nested:
                li.remove(c)
            props = {"align": align or "left", "list": "numbered" if lst.tag == "ol" else (lst.get("bullet") or "bullet"),
                     "marginLeft": f"{round(base_pt(base) * (1.2 + 1.2 * level), 1):g}pt",
                     "indent": f"-{round(base_pt(base) * 1.2, 1):g}pt"}
            if level:
                props["level"] = str(level)
            out.append((props, self._runs(li, base, where)))
            for c in nested:
                self._list(c, base, align, where, level + 1, out)

    def _runs(self, el, base, where) -> list:
        runs = list()

        def walk(node, style):
            if node.text:
                runs.append({**style, "text": node.text})
            for c in node:
                if c.tag not in INLINE:
                    raise SourceError(f"{where}: <{c.tag}> is not allowed inside text (use strong, em, u, span)")
                s = {**style, **INLINE[c.tag]}
                if c.get("color"):
                    s["color"] = self.d.color(c.get("color"), where)
                if c.get("size"):
                    s["size"] = _pt(_num(c, "size", where=where))
                if c.get("font"):
                    s["font"] = self.d.font(c.get("font"), where)[0]
                walk(c, s)
                if c.tail:
                    runs.append({**style, "text": c.tail})

        walk(el, base)
        runs = [r for r in runs if r["text"].strip() or len(runs) > 1]
        if runs:  # layout whitespace of the XML is not text
            runs[0]["text"] = runs[0]["text"].lstrip()
            runs[-1]["text"] = runs[-1]["text"].rstrip()
        return [r for r in runs if r["text"]]

    def _shape(self, n, sid, name, el, where):
        kind = el.get("type") or "rect"
        stroke = self.d.color(el.get("stroke"), where)
        sw = _num(el, "stroke-width", 1, where)
        if kind == "line":
            props = {"id": str(sid), "name": name, **self._box(el, where, line=True),
                     "color": stroke or "#000000", "lineWidth": _pt(sw)}
            if el.get("arrow-end") == "arrow":
                props["tailEnd"] = "triangle"
            self.ops.append({"command": "add", "parent": f"/slide[{n}]", "type": "connector", "props": props})
            return
        if kind not in GEOMETRY:
            raise SourceError(f"{where}: unknown shape type {kind!r} (have line, {', '.join(GEOMETRY)})")
        fill = self.d.color(el.get("fill"), where)
        if fill is None:
            raise SourceError(f"{where}: fill is required (a color, or none)")
        props = {"id": str(sid), "name": name, **self._box(el, where, bleed=True), "geometry": GEOMETRY[kind], "fill": fill,
                 "line": f"{stroke}:{round(sw * PT, 2):g}" if stroke else "none"}
        if kind == "rect" and el.get("corner-radius"):
            r = _num(el, "corner-radius", where=where)
            short = min(_num(el, "width", where=where), _num(el, "height", where=where)) or 1
            props["geometry"], props["adj"] = "roundRect", f"adj:val {int(min(50000, r / short * 100000))}"
        if el.get("opacity"):
            props["opacity"] = el.get("opacity")
        self.ops.append({"command": "add", "parent": f"/slide[{n}]", "type": "shape", "props": props})

    def _image(self, n, sid, name, el, where):
        src = el.get("src") or ""
        if not src.startswith(("/", "http://", "https://")):
            raise SourceError(f"{where}: src must be an absolute path or an http(s) URL")
        self.ops.append({"command": "add", "parent": f"/slide[{n}]", "type": "picture",
                         "props": {"id": str(sid), "name": name, **self._box(el, where, bleed=True), "src": src}})

    def _chart(self, n, sid, name, el, where):
        kind = el.get("type") or ""
        if kind not in CHARTS:
            raise SourceError(f"{where}: chart type must be one of {', '.join(CHARTS)}")
        cats = [c.strip() for c in (el.get("categories") or "").split(",") if c.strip()]
        series = el.findall("series")
        if not series:
            raise SourceError(f"{where}: needs at least one <series values=...>")
        data = list()
        for i, s in enumerate(series):
            vals = [v.strip() for v in (s.get("values") or "").split(",") if v.strip()]
            if cats and len(vals) != len(cats):
                raise SourceError(f"{where}: series {i + 1} has {len(vals)} values for {len(cats)} categories")
            try:
                [float(v) for v in vals]
            except ValueError:
                raise SourceError(f"{where}: series values must be plain numbers") from None
            data.append(f"{(s.get('name') or f'Series {i + 1}').replace(':', ' ').replace(';', ' ')}:{','.join(vals)}")
        colors = [self.d.color(c.strip(), where) for c in (el.get("color") or "").split(",") if c.strip()]
        props = {"id": str(sid), "name": name, **self._box(el, where), "chartType": CHARTS[kind], "data": ";".join(data),
                 "legend": el.get("legend") or ("right" if kind in ("pie", "donut") else "none")}
        if cats:
            props["categories"] = ",".join(cats)
        if colors:
            props["colors"] = ",".join(c.lstrip("#")[:6] for c in colors)
        family, size = self.d.font(el.get("font"), where)
        size = _num(el, "size", size, where)
        tc = (self.d.color(el.get("text-color"), where) or "#595959").lstrip("#")[:6]
        spec = f"{round(size * PT, 1):g}:{tc}" + (f":{family}" if family else "")
        props.update({"axisfont": spec, "legendFont": spec, "gridlines": el.get("gridlines") or "E6E6E6:0.5"})
        if el.get("data-labels") == "true":
            props["dataLabels"] = "percent" if kind in ("pie", "donut") else "value"
            props["labelfont"] = spec
        self.ops.append({"command": "add", "parent": f"/slide[{n}]", "type": "chart", "props": props})

    def _table(self, n, sid, name, el, where):
        rows = [[(td.text or "").strip() for td in tr.findall("td")] for tr in el.findall("tr")]
        if not rows or not rows[0]:
            raise SourceError(f"{where}: needs <tr><td>…</td></tr> rows")
        cols = len(rows[0])
        if any(len(r) != cols for r in rows):
            raise SourceError(f"{where}: every row needs {cols} cells")
        q = lambda s: '"' + s.replace('"', '""') + '"' if any(c in s for c in ',;"') else s  # noqa: E731
        family, size = self.d.font(el.get("font"), where)
        size = _num(el, "size", size, where)
        props = {"id": str(sid), "name": name, **self._box(el, where), "data": ";".join(",".join(q(c) for c in r) for r in rows),
                 "style": "none"}
        if el.get("header-fill"):
            props["headerFill"] = self.d.color(el.get("header-fill"), where)
        if el.get("fill"):
            props["bodyFill"] = self.d.color(el.get("fill"), where)
        if el.get("columns"):
            ws = [float(w) for w in el.get("columns").split(",")]
            total = sum(ws) or 1
            props["colWidths"] = ",".join(_pt(_num(el, "width", where=where) * w / total) for w in ws)
        self.ops.append({"command": "add", "parent": f"/slide[{n}]", "type": "table", "props": props})
        pad = _pt(_num(el, "padding", 8, where))
        cell = {"size": _pt(size), "color": self.d.color(el.get("color"), where) or "#000000", "valign": "middle",
                "padding.left": pad, "padding.right": pad}
        if family:
            cell["font"] = family
        head = {**cell, "bold": "true", **({"color": self.d.color(el.get("header-color"), where)} if el.get("header-color") else {})}
        for r in range(len(rows)):
            for c in range(cols):
                self.ops.append({"command": "set", "path": f"/slide[{n}]/table[@id={sid}]/tr[{r + 1}]/tc[{c + 1}]",
                                 "props": head if r == 0 else cell})


def unescape(root: ET.Element) -> None:
    """Models often escape twice (&amp;amp; shows as "&amp;" on the slide): decode leftover entities once."""
    for el in root.iter():
        if el.text and "&" in el.text:
            el.text = html.unescape(el.text)
        if el.tail and "&" in el.tail:
            el.tail = html.unescape(el.tail)
        for k, v in el.attrib.items():
            if "&" in v:
                el.attrib[k] = html.unescape(v)


def parse_deck(design_text: str, slides: list[tuple[str, str]]) -> Deck:
    try:
        deck = Deck(Design(design_text))
    except SourceError as e:
        deck = Deck.__new__(Deck)
        deck.ops, deck.ids, deck.errors, deck.warnings = list(), dict(), [str(e)], list()
        return deck
    deck.ops.append({"command": "set", "path": "/", "props": {"slideWidth": _pt(W), "slideHeight": _pt(H)}})
    deck.total = len(slides)
    for n, (fname, text) in enumerate(slides, 1):
        deck.slide(n, fname, text)
    return deck


# officecli also reports house-style opinions; they are not defects of a generated file
# (an .svg picture is measured by its 1x1 png fallback, so "stretched: source 1x1px" is not a defect either)
NOT_PROBLEMS = re.compile(r"first-line indent|widow|orphan|Empty paragraph|source 1x1px", re.I)
ISSUE = re.compile(r"\[\w+\]\s+/slide\[(\d+)\]/\w+\[@id=(\d+)\][^:]*:\s*(.*)")


def explain(issues: str, ids: dict) -> list[str]:
    """officecli `view issues` lines -> 'file #element: problem' (sizes in px, like the source)."""
    out = list()
    for line in issues.splitlines():
        if NOT_PROBLEMS.search(line):
            continue
        m = ISSUE.search(line)
        if not m:
            if re.match(r"\s*\[\w+\]", line):
                out.append(line.strip())
            continue
        msg = re.sub(r"suggest\.height=([\d.]+)cm", lambda g: f"needs height ≈ {float(g.group(1)) * CM_PX:.0f}px", m.group(3))
        where = ids.get((int(m.group(1)), int(m.group(2)))) or f"/slide[{m.group(1)}]/shape[@id={m.group(2)}]"
        out.append(f"{where}: {msg}")
    return out


THEME_KEYS = ("preset", "heading-font", "body-font", "cjk-font", "primary", "accent", "ink", "body-size", "line-spacing",
              "margins")
# named looks, the same names as the deck themes: `theme: paper` in the front matter (keys may still override)
DOC_THEMES = {
    "paper": {"heading-font": "Georgia", "body-font": "Calibri", "primary": "#1E2761", "accent": "#C2410C", "ink": "#1F2328"},
    "signal": {"heading-font": "Segoe UI", "body-font": "Calibri", "primary": "#0A6E66", "accent": "#B7791F", "ink": "#0E1A26"},
    "bottle": {"heading-font": "Cambria", "body-font": "Calibri", "primary": "#14453A", "accent": "#A86B1D", "ink": "#10201B"},
    "oxblood": {"heading-font": "Palatino Linotype", "body-font": "Calibri", "primary": "#7A1F2B", "accent": "#1F5E7A",
                "ink": "#221614"},
    "cobalt": {"heading-font": "Arial", "body-font": "Arial", "primary": "#1B2CC1", "accent": "#C2410C", "ink": "#10153A"},
    "coral": {"heading-font": "Segoe UI", "body-font": "Calibri", "primary": "#B4232A", "accent": "#2F3C7E", "ink": "#1F1A33"},
    "clay": {"heading-font": "Georgia", "body-font": "Corbel", "primary": "#8C3B22", "accent": "#3D6B5A", "ink": "#2B211B"},
}
DOC_DEFAULT = "paper"


# a style's shading lands on its runs (a fill behind the words only): move the Callout's to the paragraph (a box)
CALLOUT_FILL = r"""
import re, sys, zipfile, shutil
p = sys.argv[1]
z = zipfile.ZipFile(p)
items = {i: z.read(i) for i in z.namelist()}
z.close()
x = items["word/styles.xml"].decode()
i = x.find('w:styleId="Callout"')
if i >= 0:
    j = x.find("</w:style>", i)
    st = x[i:j]
    m = re.search(r"<w:shd [^>]*/>", st)
    if m:
        st = st.replace(m.group(0), "", 1).replace("</w:pBdr>", "</w:pBdr>" + m.group(0), 1)
        x = x[:i] + st + x[j:]
        items["word/styles.xml"] = x.encode()
        with zipfile.ZipFile(p + ".tmp", "w", zipfile.ZIP_DEFLATED) as o:
            for k, v in items.items():
                o.writestr(k, v)
        shutil.move(p + ".tmp", p)
"""


def _tint(hexc: str, k: float = 0.9) -> str:
    """hexc mixed with white (k = share of white): the soft fill behind a call-out."""
    r, g, b = (int(hexc[i:i + 2], 16) for i in (1, 3, 5))
    return "#{:02X}{:02X}{:02X}".format(*(round(c + (255 - c) * k) for c in (r, g, b)))


def cjk_font(text: str) -> str | None:
    """The font Word should use for Korean / Japanese / Chinese text in this document, from the script it contains
    (Office's own: on every Windows and Mac with Office); None when there is none. Without it Word picks the
    reference document's East-Asian slot, which may lack the script."""
    if re.search(r"[\uac00-\ud7a3\u1100-\u11ff\u3130-\u318f]", text):
        return "Malgun Gothic"
    if re.search(r"[\u3040-\u30ff]", text):
        return "Yu Gothic"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "Microsoft YaHei"
    return None


def doc_theme(md: str) -> dict:
    """The `theme:` block of a Markdown file's YAML front matter (flat keys, one per line, or `theme: {k: v, ...}`)."""
    m = re.match(r"---\n(.*?)\n---", md, re.S)
    if not m:
        return {}
    lines, out, inside = m.group(1).splitlines(), {}, False
    for line in lines:
        named = re.match(r"theme:\s*[\"']?([A-Za-z]+)[\"']?\s*(#.*)?$", line)
        if named:
            return {"preset": named.group(1)}
        flow = re.match(r"theme:\s*\{(.*)\}\s*$", line)
        if flow:
            for kv in re.split(r",\s*(?=[\w-]+\s*:)", flow.group(1)):
                k, _, v = kv.partition(":")
                out[k.strip()] = v.strip().strip("\"'")
            return out
        if re.match(r"theme:\s*$", line):
            inside = True
            continue
        if inside:
            kv = re.match(r"\s+([\w-]+)\s*:\s*(.*?)\s*$", line)
            if not kv:
                break
            out[kv.group(1)] = kv.group(2).strip("\"'")
    return out


def theme_ops(t: dict) -> tuple[list, list[str]]:
    """officecli ops restyling reference.docx; second item: what is wrong with the theme."""
    bad = [f"unknown theme key {k!r} (have: {', '.join(THEME_KEYS)})" for k in t if k not in THEME_KEYS]
    preset = t.get("preset") or DOC_DEFAULT
    if preset not in DOC_THEMES:
        bad.append(f"theme {preset!r}: one of {', '.join(DOC_THEMES)}")
        preset = DOC_DEFAULT
    t = {**DOC_THEMES[preset], **{k: v for k, v in t.items() if k != "preset"}}
    hexc = lambda k: t.get(k) if re.fullmatch(r"#[0-9A-Fa-f]{6}", t.get(k, "#000000")) else bad.append(f"{k}: use #RRGGBB")  # noqa: E731
    for k in ("primary", "accent", "ink"):
        if k in t:
            hexc(k)
    try:
        size = float(t["body-size"]) if "body-size" in t else None
        lsp = float(t["line-spacing"]) if "line-spacing" in t else None
        margin = float(str(t["margins"]).removesuffix("cm")) if "margins" in t else None
    except ValueError:
        bad.append("body-size, line-spacing and margins are numbers (margins in cm)")
        size = lsp = margin = None
    ops = []

    def style(sid, **props):
        props = {k: v for k, v in props.items() if v is not None}
        if props:
            ops.append({"command": "set", "path": f"/styles/{sid}", "props": props})
    body = dict(font=t.get("body-font"), color=t.get("ink"), size=f"{size:g}pt" if size else None)
    body["font.ea"] = t.get("cjk-font")
    for sid in ("Normal", "BodyText", "FirstParagraph", "Compact"):
        style(sid, **body, lineSpacing=f"{lsp:g}x" if lsp and sid != "Compact" else None)
    scale = {"Title": 2.4, "Subtitle": 1.4, "Heading1": 1.9, "Heading2": 1.5, "Heading3": 1.25}
    for sid, k in scale.items():
        color = t.get("accent") if sid in ("Heading3", "Subtitle") and t.get("accent") else t.get("primary")
        style(sid, font=t.get("heading-font"), color=color, size=f"{size * k:.0f}pt" if size else None,
              **{"font.ea": t.get("cjk-font")})
    style("Hyperlink", color=t.get("accent") or t.get("primary"))
    for sid in ("Title", "Subtitle", "Author", "Date"):  # a title block set left, like the headings under it
        style(sid, align="left")
    # design blocks, used from Markdown as ::: {custom-style="Callout"} … :::
    if not bad:
        prim, acc = t["primary"], t.get("accent") or t["primary"]
        body_pt = size or 11
        blocks = {
            "Callout": dict(basedOn="BodyText", shading=_tint(prim, 0.92), color=t.get("ink"), spaceBefore="10pt",
                            spaceAfter="10pt", **{"font": t.get("body-font")}),
            "Key Figure": dict(basedOn="BodyText", bold=True, color=prim, size=f"{body_pt * 2.2:.0f}pt",
                               spaceBefore="8pt", spaceAfter="0pt", keepNext=True, font=t.get("heading-font")),
            "Lead": dict(basedOn="BodyText", color=t.get("ink"), size=f"{body_pt * 1.25:.0f}pt", spaceBefore="18pt", spaceAfter="12pt",
                         font=t.get("heading-font")),
        }
        for name, props in blocks.items():
            sid = name.replace(" ", "")
            ops.append({"command": "add", "parent": "/styles", "type": "style",
                        "props": {"id": sid, "name": name, "type": "paragraph", "customStyle": True,
                                  **{k: v for k, v in props.items() if v is not None}}})
        ops.append({"command": "set", "path": "/styles/Callout",
                    "props": {"pbdr.left": f"single;24;{acc[1:]}", "pbdr.top": f"single;4;{_tint(prim, 0.92)[1:]}",
                              "pbdr.bottom": f"single;4;{_tint(prim, 0.92)[1:]}"}})
    if margin:
        ops.append({"command": "set", "path": "/section[1]", "props": {f"margin{s}": f"{margin:g}cm" for s in ("Top", "Bottom", "Left", "Right")}})
    return ops, bad


def base_pt(style: dict) -> float:
    return float(style["size"].rstrip("pt"))


def _tidy(out: str, run: str) -> str:
    """Traceback lines of the runtime and runpy are noise: keep main.py's frames and the error."""
    keep, skip = list(), False
    for line in out.splitlines():
        if line.startswith('  File "'):
            skip = f"{run}/main.py" not in line
            if not skip:
                line = line.replace(f"{run}/", "")
        elif not line.startswith("    "):
            skip = False
        if not skip:
            keep.append(line)
    return "\n".join(keep)


def _clip(s: str) -> str:
    return s if len(s) <= OUT_MAX else s[:OUT_MAX] + f"\n[… {len(s) - OUT_MAX} more chars]"


class Office:
    """The office_* tools. Needs `officecli` on the env's PATH (the sandbox template installs it)."""

    name = "office"

    def __init__(self, docx_reference: str | None = None, deck_dir: str = "/opt/simp/deck"):
        """docx_reference: pandoc --reference-doc (the house style). deck_dir: build.mjs + runtime.jsx for .jsx decks."""
        self.docx_reference, self.deck_dir = docx_reference, deck_dir

    def setup(self, api, config: dict) -> None:
        s = {"type": "string"}
        api.register_tool(AgentTool(
            "office_build", "Build an office file from its source, then check it: a React deck (.jsx: components + CSS, "
            "laid out by a browser) → .pptx and a .html preview; a deck folder (design.xml + one .xml per slide) → .pptx; "
            "a .md file → .docx; a workbook source (.xlsx.py, `from book import Book`) → .xlsx. Returns the output path "
            "and every problem (file #element: what is wrong). Fix the source and build again; never edit the built file "
            "by hand.",
            {"type": "object", "properties": {
                "source": {**s, "description": ".jsx (/work/q3.jsx → /work/q3.pptx), deck folder (/work/q3.deck → /work/q3.pptx), .md (→ .docx) or .xlsx.py (/work/q3.xlsx.py → /work/q3.xlsx)"},
                "overwrite": {"type": "boolean", "description": "replace an output that was changed outside the source"},
                "slides": {"type": "integer", "description": "a deck: the number of slides the user asked for (checked)"}},
             "required": ["source"]}, self._build))
        api.register_tool(AgentTool(
            "office_read", "Look inside a .pptx/.docx/.xlsx (any, also one the user brought): outline (structure), text, "
            "annotated (text with element paths for office_run). Checking is not needed: office_build and office_run "
            "already check what they make and report the real problems.",
            {"type": "object", "properties": {"path": s, "view": {"type": "string",
                                                                  "enum": ["outline", "text", "annotated"]}},
             "required": ["path"]}, self._read, parallel=True))
        api.register_tool(AgentTool("office_run", RUN_DOC, {"type": "object", "properties": {
            "code": {**s, "description": "Python script; `office` is already imported"},
            "look": {**s, "description": "question for the screenshots the script took (default: describe and find faults)"},
            "timeout": {"type": "integer", "description": "seconds, default 180"}},
            "required": ["code"]}, self._run))

    async def _sh(self, ctx, cmd: str, timeout: float = 180) -> tuple[int | None, str]:
        return await ctx.env.exec(cmd, ctx.cwd, timeout, ctx.cancel)

    async def _hash(self, ctx, path: str) -> str:
        code, out = await self._sh(ctx, f"sha256sum {shlex.quote(path)} 2>/dev/null | cut -c1-64", 30)
        return out.strip()

    async def _check(self, ctx, out: str) -> tuple[str, str]:
        q = shlex.quote(out)
        _, valid = await self._sh(ctx, f"officecli validate {q} 2>&1 | tail -20")
        _, issues = await self._sh(ctx, f"officecli view {q} issues 2>&1 | head -60")
        return valid.strip(), issues.strip()

    async def _build(self, args, ctx) -> str:
        src = os.path.join(ctx.cwd, args["source"]).rstrip("/")
        low = src.lower()
        kind = "docx" if low.endswith(".md") else "xlsx" if low.endswith(".xlsx.py") else "pptx"
        jsx = low.endswith(".jsx")
        out = {"docx": src[:-3] + ".docx", "xlsx": src[:-3],
               "pptx": src[:-4] + ".pptx" if jsx else re.sub(r"\.deck$", "", src) + ".pptx"}[kind]
        stamp = os.path.join(os.path.dirname(src), f".{os.path.basename(src)}.built")
        old = await self._hash(ctx, out)
        if old and not args.get("overwrite"):
            try:
                known = (await ctx.env.read_file(stamp)).strip()
            except Exception:
                known = ""
            if old != known:
                return (f"{out} exists and was not built from this source (or was changed after the last build, e.g. in "
                        "PowerPoint/Word/Excel). Edit it in place with office_run, or build again with overwrite=true.")
        if kind == "xlsx" and src.startswith("/tmp/"):
            return ("Not built: build workbooks in /work only. The skill page is the whole book API: write the "
                    "real source in its folder there and build that; no test sources.")
        if jsx:
            return await self._build_jsx(ctx, src, out, stamp, args.get("slides"))
        tmp = f"/tmp/office-{uuid.uuid4().hex[:8]}"
        made, ids, deck_warnings = f"{tmp}.{kind}", dict(), list()
        if kind == "docx":
            refdoc = self.docx_reference
            md = await ctx.env.read_file(src)
            theme = doc_theme(md)
            if "cjk-font" not in theme and (cjk := cjk_font(md)):  # Korean etc.: a font Word has for that script
                theme["cjk-font"] = cjk
            if refdoc:  # the house style in the .md's theme (a named look, plus any fonts, colours, sizes, margins)
                refdoc, bad = await self._theme_reference(ctx, theme, f"{tmp}-ref.docx")
                if bad:
                    return "Not built; fix the theme in the front matter:\n" + "\n".join(f"- {b}" for b in bad)
            ref = f" --reference-doc={shlex.quote(refdoc)}" if refdoc else ""
            cmd = f"cd {shlex.quote(os.path.dirname(src))} && pandoc {shlex.quote(src)} -o {made}{ref} 2>&1"
        elif kind == "xlsx":
            # a workbook source: `from book import Book` (described sheets, tables, charts) or plain `office` calls
            await ctx.env.write_file(f"{tmp}-rt/office.py", RUNTIME)
            await ctx.env.write_file(f"{tmp}-rt/book.py", BOOK)
            cmd = (f"cd {shlex.quote(os.path.dirname(src))} && OUT={made} PYTHONPATH={tmp}-rt "
                   f"python {tmp}-rt/book.py {shlex.quote(src)} > {tmp}.log 2>&1; c=$?; tail -30 {tmp}.log; "
                   f"rm -rf {tmp}-rt {tmp}.log; [ $c = 0 ] || exit $c")
            cmd += f" && test -f {made} || {{ echo 'the script did not save to OUT'; exit 1; }}"
            # officecli evaluates formulas and stores their values when it writes the file; a throwaway cell makes it
            # write (viewers that don't calculate then show numbers). Errors come back from `view issues` below.
            cmd += (f" && echo '[{{\"command\":\"set\",\"path\":\"/sheet[1]/XFD1\",\"props\":{{\"value\":\"x\"}}}},"
                    f"{{\"command\":\"remove\",\"path\":\"/sheet[1]/XFD1\"}}]' | officecli batch {made} >/dev/null"
                    f" && officecli close {made} >/dev/null")
        else:
            entries = sorted(e["name"] for e in await ctx.env.list(src) if not e["is_dir"] and e["name"].endswith(".xml"))
            if "design.xml" not in entries:
                return f"{src} has no design.xml (colors and fonts); write it first."
            slides = [(f, await ctx.env.read_file(f"{src}/{f}")) for f in entries if f != "design.xml"]
            if not slides:
                return f"{src} has no slide files (e.g. 01-cover.xml)."
            deck = parse_deck(await ctx.env.read_file(f"{src}/design.xml"), slides)
            if deck.errors:
                return "Not built; fix the source:\n" + "\n".join(f"- {e}" for e in deck.errors)
            ids, deck_warnings = deck.ids, deck.warnings
            await ctx.env.write_file(f"{tmp}.json", json.dumps(deck.ops, ensure_ascii=False))
            cmd = (f"officecli create {made} >/dev/null && officecli batch {made} --input {tmp}.json --json "
                   f"> {tmp}.result.json; officecli close {made} >/dev/null")
        code, log = await self._sh(ctx, cmd)
        if code != 0:
            return f"Build failed (exit {code}):\n{_clip(log.strip())}"
        if kind == "pptx":  # one failed edit rolls the whole batch back: an empty file, so say which and why
            try:
                result = json.loads(await ctx.env.read_file(f"{tmp}.result.json"))
                bad = [r for r in (result.get("data") or {}).get("results", []) if not r.get("success")]
            except Exception as e:
                bad = [{"error": f"could not read the build result ({e})"}]
            if bad:
                def where(r):
                    p = (r.get("item") or {}).get("props", {})
                    sid = p.get("id")
                    if sid and sid.isdigit():
                        return ids.get((int(sid) // 1000, int(sid))) or f"slide {int(sid) // 1000} #{p.get('name', sid)}"
                    return (r.get("item") or {}).get("parent", "")
                lines = list(dict.fromkeys(f"- {where(r)}: {r.get('error', 'failed')}" for r in bad))
                return f"Not built: {len(bad)} edits failed, so none were applied; fix the source:\n" + "\n".join(lines[:15])
        valid, issues = await self._check(ctx, made)
        # a resident officecli may still hold the old file in memory: close it so later reads see the new one
        await self._sh(ctx, f"officecli close {shlex.quote(out)} >/dev/null 2>&1; mv -f {made} {shlex.quote(out)}; "
                            f"officecli close {made} >/dev/null 2>&1; rm -f {tmp}.json {tmp}.result.json", 30)
        await ctx.env.write_file(stamp, await self._hash(ctx, out))
        problems = explain(issues, ids) + (deck_warnings if kind == "pptx" else [])
        if "passed" not in valid.lower():
            problems.insert(0, f"schema: {valid}")
        what = f" ({len({n for n, _ in ids})} slides)" if kind == "pptx" else ""
        if kind == "docx":  # pages: officecli's HTML printed by chromium (Word's may differ by a page), kept as the
            pdf = src[:-3] + ".pdf"  # page-by-page preview beside the .md and .docx
            _, pages = await self._sh(ctx, f"officecli view {shlex.quote(out)} html -o {tmp}.html >/dev/null 2>&1 && "
                                           f"{print_css_cmd(tmp + '.html')} && "
                                           f"{PRINT_PDF} --print-to-pdf={tmp}.pdf file://{tmp}.html >/dev/null 2>&1; "
                                           f"pdfinfo {tmp}.pdf 2>/dev/null | awk '/^Pages:/{{print $2}}'; "
                                           f"mv -f {tmp}.pdf {shlex.quote(pdf)} 2>/dev/null; rm -f {tmp}.html {tmp}-ref.docx", 120)
            _, words = await self._sh(ctx, f"pandoc -t plain {shlex.quote(src)} 2>/dev/null | wc -w", 60)
            if pages.strip().isdigit() and words.strip().isdigit():
                p, w = int(pages.strip()), int(words.strip())
                what = (f" (about {p} pages, {w} words, so about {w // max(p, 1)} words a page here; to change the length, "
                        f"cut or add words once by that ratio; preview {pdf})")
        if not problems:
            return f"Built {out}{what}. No problems found."
        return f"Built {out}{what}, with problems to fix in the source:\n" + "\n".join(f"- {p}" for p in problems)

    MAX_DECK_BUILDS = 5  # per deck and turn: 1-2 builds for the parts + at most 3 fix rounds; the user can ask for more

    @staticmethod
    def _stop(ctx, out: str) -> None:
        """A hidden user turn after the build limit: tool results alone did not stop models from building again."""
        stopped = ctx.state.setdefault("deck_stopped", set())
        if out not in stopped:
            stopped.add(out)
            ctx.messages.append(UserMessage(
                f"(automatic) Stop working on {out}: no more builds or edits. Show it with present_files and reply with, "
                "in a short list, what could still be improved.", meta=True))

    async def _build_jsx(self, ctx, src: str, out: str, stamp: str, want: int | None = None) -> str:
        """React deck: build.mjs lays it out in chromium (pictures cropped and scaled to their shown size) and writes
        officecli ops; then the .pptx, its schema check, the move into place and the new hash, all in ONE sandbox call
        (each call is a round trip to the sandbox). No `view issues`: chromium already measured every text box."""
        q, html = shlex.quote, src[:-4] + ".html"
        builds = ctx.state.setdefault("deck_builds", {})
        asked = ctx.state.setdefault("deck_want", {})  # the count asked only grows within a turn
        if want:
            want = asked[out] = max(int(want), asked.get(out, 0))
        else:
            want = asked.get(out)
        last = ctx.state.setdefault("deck_slides", {})
        if out in last:
            ctx.state.setdefault("deck_done", {})[out] = not want or last[out] >= int(want)
        tries = ctx.state.setdefault("deck_tries", {})
        tries[out] = tries.get(out, 0) + 1
        done = ctx.state.setdefault("deck_done", {}).get(out, False)  # the count asked for was reached (or none asked)
        if tries[out] > 8 and done:  # failed builds cost a round too: past 8 tries, stop at the last good full deck
            self._stop(ctx, out)
            return (f"Not built: {out} has been tried {tries[out] - 1} times this turn. Answer the user now with the "
                    "last built file and say what is still wrong.")
        if tries[out] > 12:  # even unfinished: a dozen tries means it is stuck; stop with what exists
            self._stop(ctx, out)
            return (f"Not built: {out} has been tried {tries[out] - 1} times this turn. Stop and tell the user what "
                    "is built and what is still wrong.")
        if builds.get(out, 0) >= self.MAX_DECK_BUILDS and done:
            self._stop(ctx, out)
            return (f"Not built: {out} was already built {builds[out]} times this turn. It is the result: answer the user "
                    "now with it, and list what could still be improved.")
        tmp = f"/tmp/office-{uuid.uuid4().hex[:8]}"
        # each officecli call starts .NET (~1-4 s): copy a blank deck made once, and validate only until a full deck passed
        checked = ctx.state.setdefault("deck_valid", {}).get(out)
        validate = "echo passed" if checked else f"officecli validate {tmp}.pptx 2>&1 | tail -20"
        cmd = (f"test -f {q(src)} || {{ echo '{{\"slides\":0,\"errors\":[\"{src} does not exist yet: write it first\"]}}'; exit 0; }}; "
               f"T0=$(date +%s%N); cd {q(os.path.dirname(src))} && node {q(self.deck_dir)}/build.mjs {q(src)} {tmp}.json {q(html)} > {tmp}.log 2>&1; "
               f"rc=$?; T1=$(date +%s%N); tail -40 {tmp}.log; if [ $rc = 0 ]; then {{ [ -s /tmp/.blank.pptx ] || officecli create /tmp/.blank.pptx >/dev/null; }} && "
               f"cp /tmp/.blank.pptx {tmp}.pptx && "
               f"officecli batch {tmp}.pptx --input {tmp}.json --json > {tmp}.result.json; officecli close {tmp}.pptx >/dev/null; T2=$(date +%s%N); "
               f"echo @@RESULT; cat {tmp}.result.json; echo @@VALID; {validate}; T3=$(date +%s%N); "
               f"echo \"@@TIME node=$(( (T1-T0)/1000000 )) officecli=$(( (T2-T1)/1000000 )) validate=$(( (T3-T2)/1000000 ))\"; "
               f"officecli close {tmp}.pptx >/dev/null 2>&1; officecli close {q(out)} >/dev/null 2>&1; "
               f"mv -f {tmp}.pptx {q(out)} && echo @@HASH && sha256sum {q(out)} | cut -c1-64; fi; "
               f"rm -f {tmp}.log {tmp}.json {tmp}.result.json")
        t0 = time.monotonic()
        _, log = await self._sh(ctx, cmd, 300)
        m = re.search(r"@@TIME [^\n]*", log)
        _log.info("deck build %s: total=%dms %s", out, (time.monotonic() - t0) * 1000, m.group(0)[7:] if m else "")
        log = re.sub(r"@@TIME [^\n]*\n?", "", log)
        head, _, rest = log.partition("@@RESULT")
        result, _, rest = rest.partition("@@VALID")
        valid, _, digest = rest.partition("@@HASH")
        lines = head.strip().splitlines()
        try:
            summary = json.loads(lines[-1])
        except (ValueError, IndexError):
            return f"Not built; fix the source:\n{_clip(head.strip())}"
        if summary.get("errors"):
            return "Not built; fix the source:\n" + "\n".join(f"- {e}" for e in summary["errors"])
        try:  # one failed edit rolls the whole batch back: an empty file, so say which and why
            bad = [r for r in (json.loads(result).get("data") or {}).get("results", []) if not r.get("success")]
        except ValueError:
            bad = [{"error": f"could not read the build result: {result.strip()[:300]}"}]
        if bad:
            lines = list(dict.fromkeys(f"- {(r.get('item') or {}).get('parent', '')}: {r.get('error', 'failed')}" for r in bad))
            return f"Not built: {len(bad)} edits failed, so none were applied:\n" + "\n".join(lines[:15])
        if not digest.strip():
            return f"Build failed:\n{_clip(log.strip())}"
        await ctx.env.write_file(stamp, digest.strip())
        builds[out] = builds.get(out, 0) + 1
        ctx.state["deck_done"][out] = not want or summary["slides"] >= int(want)
        # "~ " marks advice (dense text, small type, a label above the title): shown once, on the first build of the
        # full deck, so it costs one polishing round at most; real problems (overflow, count, schema) always show
        advised = ctx.state.setdefault("deck_advised", {})
        show = ctx.state["deck_done"][out] and not advised.get(out)
        if show:
            advised[out] = True
        problems = []
        for line in summary.get("warnings", []):
            head, _, body = line.partition(": ") if line.startswith("slide ") else ("", "", line)
            segs = [x[2:] if x.startswith("~ ") else x for x in body.split("; ") if show or not x.startswith("~ ")]
            if segs:
                problems.append((f"{head}: " if head else "") + "; ".join(segs))
        ctx.state["deck_slides"][out] = summary["slides"]
        if ctx.state["deck_done"][out] and (not valid.strip() or "passed" in valid.lower()):
            ctx.state.setdefault("deck_valid", {})[out] = True
        files = ", ".join(f"{f} {c}" for f, c in summary.get("files") or [])
        if want and summary["slides"] > int(want):  # fewer is only "so far" while parts are still being written
            problems.insert(0, f"slide count: {summary['slides']}, the user asked for {want}: remove "
                               f"{summary['slides'] - int(want)} in ONE edit (slides per file: {files})")
        if valid.strip() and "passed" not in valid.lower():
            problems.insert(0, f"schema: {valid.strip()}")
        what = (f" ({summary['slides']} slides" + (f" of {want} asked: write the remaining parts" if want and summary["slides"] < int(want) else "")
                + f"); preview {html}")
        if builds[out] >= self.MAX_DECK_BUILDS and ctx.state["deck_done"][out]:
            self._stop(ctx, out)
        if builds[out] >= 3:  # polishing rounds cost minutes; the user can ask for more
            what += (f". This is build {builds[out]} of this deck: unless a part is still unwritten, answer the user "
                     "now with this file and offer what could be improved")
        if not problems:
            show = (f" When you are done, show it with present_files(paths=[\"{out}\"]) and answer in a sentence or two."
                    if ctx.state["deck_done"][out] else "")
            return f"Built {out}{what}. No problems found.{show}"
        return (f"Built {out}{what}, with problems to fix in the source (one line per slide; fix them all in one edit, "
                f"then build once more):\n" + "\n".join(f"- {p}" for p in problems))

    async def _theme_reference(self, ctx, theme: dict, path: str) -> tuple[str, list[str]]:
        """A copy of the house reference.docx with the theme's fonts, colours, sizes and margins (officecli styles)."""
        ops, bad = theme_ops(theme)
        if bad:
            return "", bad
        await ctx.env.write_file(f"{path}.json", json.dumps(ops))
        q = shlex.quote
        code, log = await self._sh(ctx, f"cp {q(self.docx_reference)} {q(path)} && officecli batch {q(path)} --input "
                                        f"{q(path)}.json 2>&1 | tail -3; officecli close {q(path)} >/dev/null 2>&1; rm -f {q(path)}.json; "
                                        f"python3 -c {q(CALLOUT_FILL)} {q(path)}", 60)
        if "failed" in log and "0 failed" not in log:
            return "", [f"the theme could not be applied: {log.strip()[-300:]}"]
        return path, []

    async def _read(self, args, ctx) -> str:
        view = args.get("view") or "outline"
        if view not in ("outline", "text", "annotated"):  # issues: estimates (text overflow) that sent agents chasing ghosts
            return ("Use outline, text or annotated. There is no separate check: office_build and office_run already "
                    "check what they make and report the real problems; none reported means none to fix.")
        path = shlex.quote(os.path.join(ctx.cwd, args["path"]))
        code, out = await self._sh(ctx, f"officecli view {path} {view} 2>&1", 120)
        return _clip(out.strip() or f"(exit {code}, no output)")

    async def _run(self, args, ctx) -> str:
        run = f"/tmp/office-run-{uuid.uuid4().hex[:8]}"
        await ctx.env.write_file(f"{run}/office.py", RUNTIME)
        await ctx.env.write_file(f"{run}/main.py", args["code"])
        await ctx.env.write_file(f"{run}/boot.py", BOOT)
        q = shlex.quote(run)
        code, out = await self._sh(ctx, f"OFFICE_RUN_DIR={q} OFFICE_SCRIPT={q}/main.py PYTHONPATH={q} "
                                        f"python {q}/boot.py 2>&1",
                                   min(int(args.get("timeout") or 180), 600))
        try:
            state = json.loads(await ctx.env.read_file(f"{run}/state.json"))
        except Exception:
            state = {}
        parts = [_clip(_tidy(out.strip(), run)) or "(no output)"]
        if code not in (0, None):
            parts.append(f"(exit {code})")
        if state.get("warnings"):
            parts.append("officecli warnings:\n" + "\n".join(f"- {w}" for w in state["warnings"]))
        for path in state.get("changed", []):
            valid, issues = await self._check(ctx, path)
            problems = explain(issues, {})
            if "passed" not in valid.lower():
                problems.insert(0, f"schema: {valid}")
            rel = os.path.relpath(path, ctx.cwd) if path.startswith(ctx.cwd) else path
            parts.append(f"Check {rel}: " + ("no problems." if not problems else "\n" + "\n".join(f"- {p}" for p in problems)))
        if state.get("images"):
            looks = ctx.state.get("deck_looks", 0)
            if looks >= 1:  # one look per turn: a second one cost a minute and found little new
                parts.append("Not shown: you already looked once this turn. Answer the user now with the file.")
            else:
                ctx.state["deck_looks"] = looks + 1
                parts.append(await look(state["images"], args.get("look"), ctx))
        await self._sh(ctx, f"rm -rf {q}", 30)
        return "\n\n".join(parts)
