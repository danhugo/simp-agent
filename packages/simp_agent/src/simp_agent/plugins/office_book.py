"""book: a spreadsheet described, not drawn (the .xlsx counterpart of a React deck).

A source `/work/<name>.xlsx.py` says what the workbook holds: sheets, labelled inputs, tables of data and formulas,
key figures and charts. `office_build` runs it; this module lays the blocks out, styles them from one theme, checks
every reference before anything is written, and writes the file through officecli in one batch (so a mistake is a
clear error with its source line, never a half-built file).

    from book import Book
    b = Book(theme="navy")
    s = b.sheet("Summary", title="Family spending 2027", note="Amounts in VND")
    s.inputs("Assumptions", {"income": ("Monthly income", 50_000_000, "money"), "target": ("Savings target", 0.2, "pct")})
    t = s.table("Months", [("Month", "text"), ("Spent", "money"), ("Saved", "money", "={$income}-{Spent}"),
                           ("Rate", "pct", "=IFERROR({Saved}/{$income},0)")],
                rows=[["Jan", 41_000_000], ["Feb", 39_500_000]], total={"Spent": "sum", "Saved": "sum", "Rate": "avg"})
    s.chart("column", t, x="Month", y=["Spent", "Saved"], title="Spent and saved by month")
    b.save()

Formulas: `{Col}` is that column's cell in the same row; `{$key}` an input; `{Table.Col}` a whole column (any sheet);
`{Table.Col.total}` its total cell. Anything else is plain Excel.
"""
from __future__ import annotations

import os
import re
import sys
import traceback

THEMES = {  # header fill, accent (key figures, the first series), soft tint (inputs, kpi cards), chart series
    "navy": ("1F3A68", "E4572E", "EEF1F7", ["1F3A68", "E4572E", "8A9BB8", "C9A227", "5B8C85"]),
    "teal": ("0A6E66", "F2B705", "E6F2F0", ["0A6E66", "F2B705", "7FB3AD", "E4572E", "3D5A80"]),
    "forest": ("14453A", "E8B04B", "E4EFEA", ["14453A", "E8B04B", "7FA394", "B5543C", "3D6B8C"]),
    "plum": ("5B2A6E", "E39B2B", "F1EAF4", ["5B2A6E", "E39B2B", "A88BB5", "3E8E7E", "C2504A"]),
    "slate": ("2F3B4C", "2E7DD7", "ECEFF3", ["2F3B4C", "2E7DD7", "93A1B3", "E0A526", "4FA37B"]),
    "oxblood": ("7A1F2B", "1F5E7A", "F4ECEA", ["7A1F2B", "1F5E7A", "C28E8E", "D9A441", "5C7A4D"]),
}
FORMATS = {
    "text": None, "int": "#,##0", "num": "#,##0.00", "money": "#,##0;(#,##0);-", "usd": "$#,##0;($#,##0);-",
    "usd2": "$#,##0.00;($#,##0.00);-", "eur": "€#,##0;(€#,##0);-", "vnd": "#,##0 \"₫\";(#,##0 \"₫\");-",
    "pct": "0.0%", "x": "0.0\"x\"", "date": "dd/mm/yyyy", "month": "mmm yyyy", "year": "0",
}
CHARTS = {"column", "bar", "line", "area", "pie", "doughnut", "scatter", "stackedColumn", "stackedBar",
          "percentStackedColumn", "combo"}
INK, MUTED, RULE, INPUT_INK = "1F2328", "6B7280", "D5D9E0", "0000FF"
GAP = 2  # empty rows between blocks
MIN_WIDTH = {"vnd": 17, "money": 15, "usd": 15, "usd2": 15, "eur": 15, "num": 13, "int": 12, "pct": 9, "x": 8,
             "date": 12, "month": 11, "year": 7}  # a numeric column fits its largest values, formulas included


class BookError(Exception):
    pass


def _line() -> str:
    """The line of the user's source that made this call, for error messages."""
    src = os.environ.get("BOOK_SOURCE", "")
    for f in reversed(traceback.extract_stack()[:-1]):
        if src and os.path.abspath(f.filename) == os.path.abspath(src) or (not src and f.filename.endswith(".xlsx.py")):
            return f"line {f.lineno}: "
    return ""


_AT = [""]  # the source line being laid out (set per block), so errors point at the block, not at save()


def _fail(msg: str):
    raise BookError((_AT[0] or _line()) + msg)


def col_name(i: int) -> str:  # 0 -> A
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _q(sheet: str) -> str:
    return "'" + sheet.replace("'", "''") + "'"


class Table:
    def __init__(self, sheet: "Sheet", name: str, columns: list, rows: list, total: dict | None, note: str | None,
                 title: str | None = None):
        if not name or re.search(r"[.{}]", str(name)):
            _fail(f"table name {name!r}: no '.', '{{' or '}}' (it is used in formulas as {{{name}.Column}})")
        self.sheet, self.name, self.note, self.title = sheet, name, note, title
        self.cols = []
        for c in columns:
            c = (c,) if isinstance(c, str) else tuple(c)
            if not 1 <= len(c) <= 3:
                _fail(f"table {name}: a column is (header, kind) or (header, kind, \"=formula\"), got {c!r}")
            head, kind, formula = c[0], (c[1] if len(c) > 1 else "text"), (c[2] if len(c) > 2 else None)
            if kind not in FORMATS:
                _fail(f"table {name}, column {head!r}: kind {kind!r} is not one of {', '.join(FORMATS)}")
            if formula is not None and not str(formula).startswith("="):
                _fail(f"table {name}, column {head!r}: a formula starts with '='")
            self.cols.append((str(head), kind, formula))
        heads = [h for h, _, _ in self.cols]
        if len(set(heads)) != len(heads):
            _fail(f"table {name}: two columns have the same header")
        # a row gives a value for every column (None where a formula column computes it), or only for the
        # columns without a formula, in order; either way it is stored full width
        given = [k for k, (_, _, f) in enumerate(self.cols) if f is None]
        self.rows = []
        for i, r in enumerate(rows):
            r = list(r)
            if len(r) == len(self.cols):
                self.rows.append(r)
            elif len(r) == len(given):
                full = [None] * len(self.cols)
                for k, v in zip(given, r):
                    full[k] = v
                self.rows.append(full)
            else:
                _fail(f"table {name}, row {i + 1}: {len(r)} values; give {len(self.cols)} (every column) or "
                      f"{len(given)} (the columns without a formula: {', '.join(self.cols[k][0] for k in given)})")
        self.total = dict(total or {})
        for h, how in self.total.items():
            if h not in heads:
                _fail(f"table {name}: total for {h!r}, which is not a column ({', '.join(heads)})")
            if how not in ("sum", "avg", "min", "max", "count") and not str(how).startswith("="):
                _fail(f"table {name}: total {how!r} for {h!r}: sum, avg, min, max, count or \"=formula\"")
        self.top = self.left = 0  # set by the layout

    # positions (after layout)
    @property
    def head_row(self) -> int:  # 1-based: the title row and note row when given, then the header
        return self.top + 1 + (1 if self.title else 0) + (1 if self.note else 0)

    def first_row(self) -> int:
        return self.head_row + 1

    def last_row(self) -> int:
        return self.head_row + len(self.rows)

    def total_row(self) -> int | None:
        return self.last_row() + 1 if self.total else None

    def height(self) -> int:
        return (1 if self.title else 0) + (1 if self.note else 0) + 1 + len(self.rows) + (1 if self.total else 0)

    def col(self, head: str) -> str:
        for i, (h, _, _) in enumerate(self.cols):
            if h == head:
                return col_name(self.left + i)
        _fail(f"table {self.name} has no column {head!r} ({', '.join(h for h, _, _ in self.cols)})")


class Sheet:
    def __init__(self, book: "Book", name: str, title: str | None, note: str | None):
        if not name or len(name) > 31 or re.search(r"[\[\]:*?/\\]", name):
            _fail(f"sheet name {name!r}: 1-31 characters, none of [ ] : * ? / \\")
        self.book, self.name, self.title, self.note = book, name, title, note
        self.blocks: list = []

    def inputs(self, caption: str, items: dict) -> dict:
        """Labelled input cells (blue text on a tint): {key: (label, value, kind)}. Formulas use them as {$key}."""
        block = {"type": "inputs", "caption": caption, "items": []}
        for key, v in items.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                _fail(f"input key {key!r}: letters, digits and _ only")
            if key in self.book.inputs:
                _fail(f"input {key!r} is defined twice")
            label, value, kind = (tuple(v) + ("num",))[:3] if len(v) == 2 else tuple(v)
            if kind not in FORMATS:
                _fail(f"input {key!r}: kind {kind!r} is not one of {', '.join(FORMATS)}")
            block["items"].append((key, label, value, kind))
            self.book.inputs[key] = (self, None)  # the cell comes from the layout
        block["line"] = _line()
        self.blocks.append(block)
        return {k: k for k in items}

    def table(self, name: str, columns: list, rows: list = (), total: dict | None = None, note: str | None = None,
              title: str | None = None) -> Table:
        if name in self.book.tables:
            _fail(f"table {name!r} is defined twice")
        t = Table(self, name, columns, rows, total, note, title)
        self.book.tables[name] = t
        self.blocks.append({"type": "table", "table": t, "line": _line()})
        return t

    def kpis(self, items: list) -> None:
        """Key figures in a row of cards: [(label, "=formula" or value, kind)]."""
        if not 1 <= len(items) <= 6:
            _fail("kpis: 1 to 6 figures in a row")
        for it in items:
            if len(it) != 3 or it[2] not in FORMATS:
                _fail(f"kpis: each figure is (label, value or \"=formula\", kind), got {it!r}")
        self.blocks.append({"type": "kpis", "items": list(items), "line": _line()})

    def chart(self, kind: str, table: Table, x: str, y: list | str, title: str | None = None, labels: bool = False) -> None:
        if kind not in CHARTS:
            _fail(f"chart kind {kind!r}: one of {', '.join(sorted(CHARTS))}")
        if isinstance(table, str):
            table = self.book.tables.get(table) or _fail(f"chart: no table {table!r} ({', '.join(self.book.tables)})")
        if not isinstance(table, Table):
            _fail("chart: pass the table that s.table(...) returned, or its name")
        y = [y] if isinstance(y, str) else list(y)
        idx = [table.cols.index(next(c for c in table.cols if c[0] == h)) if any(c[0] == h for c in table.cols)
               else _fail(f"chart: table {table.name} has no column {h!r}") for h in [x, *y]]
        ys = idx[1:]
        if ys != list(range(ys[0], ys[0] + len(ys))):
            _fail(f"chart: the y columns {y} must sit next to each other in table {table.name}, in that order")
        if kind in ("pie", "doughnut") and len(ys) != 1:
            _fail("chart: a pie shows one y column")
        self.blocks.append({"type": "chart", "kind": kind, "table": table, "x": idx[0], "y": ys, "title": title,
                            "labels": labels, "line": _line()})


class Book:
    def __init__(self, theme: str = "navy", font: str = "Calibri"):
        if theme not in THEMES:
            _fail(f"theme {theme!r}: one of {', '.join(THEMES)}")
        self.theme, self.font = THEMES[theme], font
        self.sheets: list[Sheet] = []
        self.tables: dict[str, Table] = {}
        self.inputs: dict[str, tuple] = {}

    def sheet(self, name: str, title: str | None = None, note: str | None = None) -> Sheet:
        if any(s.name == name for s in self.sheets):
            _fail(f"sheet {name!r} is defined twice")
        s = Sheet(self, name, title, note)
        self.sheets.append(s)
        return s

    # ---- layout: blocks stack down column A; a chart sits to the right of the block before it
    def _layout(self) -> None:
        for s in self.sheets:
            row = 1 + (1 if s.title else 0) + (1 if s.note else 0)
            row = row + 1 if row > 1 else row
            s.widths = {}
            right_free = None  # (row, col) where a chart can go beside the last table
            for b in s.blocks:
                if b["type"] == "chart":
                    t = b["table"]
                    beside = t.sheet is s and right_free and right_free[2] is t
                    if beside:
                        b["at"] = (right_free[0], right_free[1])
                        right_free = None
                    else:
                        b["at"] = (row, 0)
                        row += 16 + GAP
                    continue
                b["top"] = row
                if b["type"] == "inputs":
                    for i, (key, *_rest) in enumerate(b["items"]):
                        self.inputs[key] = (s, f"$B${row + 1 + i}")
                    h, w = 1 + len(b["items"]), 2
                elif b["type"] == "kpis":
                    h, w = 2, 2 * len(b["items"])
                else:
                    t = b["table"]
                    t.top, t.left = row - 1, 0
                    h, w = t.height(), len(t.cols)
                    right_free = (row, w + 1, t)
                row += h + GAP

    # ---- formulas
    def _formula(self, f: str, table: Table | None, r: int | None, where: str) -> str:
        def sub(m):
            ref = m.group(1).strip()
            if ref.startswith("$"):
                if ref[1:] not in self.inputs:
                    _fail(f"{where}: no input {{{ref}}} ({', '.join('$' + k for k in self.inputs) or 'none defined'})")
                s, cell = self.inputs[ref[1:]]
                here = table.sheet if table else None
                return cell if s is here else f"{_q(s.name)}!{cell}"
            if ref == "row":  # the row's number in its table: 1, 2, 3…
                if table is None or r is None:
                    _fail(f"{where}: {{row}} only works inside a table column")
                return str(r - table.first_row() + 1)
            if ref.startswith("prev:"):  # the same column one row up: running totals, balances, growth
                if table is None or r is None:
                    _fail(f"{where}: {{{ref}}} only works inside a table column")
                c = table.col(ref[5:].strip())
                if r == table.first_row():
                    _fail(f"{where}: {{{ref}}} has no row above in the first row; give the first row this column's "
                          "starting value (a row may give a value or its own formula for a formula column)")
                return f"{c}{r - 1}"
            parts = ref.split(".")
            if len(parts) == 1:
                if table is None or r is None:
                    _fail(f"{where}: {{{ref}}} means a cell in the same row, which only works inside a table column")
                return f"{table.col(ref)}{r}"
            tname, chead = parts[0], parts[1]
            t = self.tables.get(tname) or _fail(f"{where}: no table {tname!r} ({', '.join(self.tables)})")
            c = t.col(chead)
            pre = "" if table is not None and t.sheet is table.sheet else f"{_q(t.sheet.name)}!"
            if len(parts) == 3 and parts[2] == "total":
                if not t.total_row():
                    _fail(f"{where}: table {tname} has no total row (add total={{...}})")
                return f"{pre}${c}${t.total_row()}"
            if len(parts) != 2:
                _fail(f"{where}: {{{ref}}} is not {{Column}}, {{$input}}, {{Table.Column}} or {{Table.Column.total}}")
            return f"{pre}${c}${t.first_row()}:${c}${t.last_row()}"
        bare = re.search(r"(?<![{\w])\$([A-Za-z_]\w*)", re.sub(r'"[^"]*"', "", f))
        if bare and not re.fullmatch(r"[A-Z]{1,3}", bare.group(1)):
            _fail(f"{where}: ${bare.group(1)} needs braces: {{${bare.group(1)}}}")
        out = re.sub(r"\{([^{}]+)\}", sub, f[1:] if f.startswith("=") else f)
        if "{" in out or "}" in out:
            _fail(f"{where}: a {{reference}} it could not read in {f!r}")
        return out

    def _ops(self) -> list:
        head, accent, tint, series = self.theme
        ops = []

        def cell(s, ref, **p):
            p.setdefault("font.name", self.font)
            if isinstance(p.get("value"), float) and p["value"].is_integer():
                p["value"] = int(p["value"])
            ops.append(("set", f"/{s.name}/{ref}", {k: v for k, v in p.items() if v is not None}))

        def value(v, kind):
            if isinstance(v, str) and v.startswith("="):
                return None
            return v

        def width(s, c, text, kind):
            s.widths[c] = max(s.widths.get(c, 8), MIN_WIDTH.get(kind, 8))
            n = len(str(text)) if kind == "text" or isinstance(text, str) else len(f"{text:,.2f}") if isinstance(text, (int, float)) else 10
            s.widths[c] = max(s.widths.get(c, 8), min(48, n + 3))

        for si, s in enumerate(self.sheets):
            ops.append(("set", f"/Sheet1", {"name": s.name}) if si == 0 else ("add", "/", "sheet", {"name": s.name}))
            ops.append(("set", f"/{s.name}", {"gridlines": "false"}))
            if s.title:
                cell(s, "A1", value=s.title, **{"font.bold": True, "font.size": 18, "font.color": head})
            if s.note:
                cell(s, f"A{2 if s.title else 1}", value=s.note, **{"font.color": MUTED, "font.italic": True})
            freeze = None
            for b in s.blocks:
                _AT[0] = b.get("line", "")
                if b["type"] == "inputs":
                    r = b["top"]
                    cell(s, f"A{r}", value=b["caption"], **{"font.bold": True, "font.size": 12, "font.color": head})
                    for i, (key, label, v, kind) in enumerate(b["items"]):
                        rr = r + 1 + i
                        cell(s, f"A{rr}", value=label, **{"font.color": INK})
                        formula = self._formula(v, None, None, f"input {key}") if isinstance(v, str) and v.startswith("=") else None
                        cell(s, f"B{rr}", value=None if formula else v, formula=formula, numberformat=FORMATS[kind],
                             fill=tint, **{"font.color": INPUT_INK, "alignment.horizontal": "right"})
                        width(s, "A", label, "text"); width(s, "B", v, kind)
                elif b["type"] == "kpis":
                    r = b["top"]
                    for i, (label, v, kind) in enumerate(b["items"]):
                        c1, c2 = col_name(2 * i), col_name(2 * i + 1)
                        f = self._formula(v, None, None, f"kpi {label!r}") if isinstance(v, str) and v.startswith("=") else None
                        cell(s, f"{c1}{r}", value=label, merge=f"{c1}{r}:{c2}{r}", fill=tint,
                             **{"font.color": MUTED, "font.size": 10})
                        cell(s, f"{c1}{r + 1}", value=None if f else v, formula=f, numberformat=FORMATS[kind],
                             merge=f"{c1}{r + 1}:{c2}{r + 1}", fill=tint,
                             **{"font.bold": True, "font.size": 20, "font.color": head, "alignment.horizontal": "left"})
                        width(s, c1, "x" * 9, "text"); width(s, c2, "x" * 9, "text")
                elif b["type"] == "table":
                    t = b["table"]
                    r0 = b["top"]
                    if t.title:
                        cell(s, f"A{r0}", value=t.title, **{"font.bold": True, "font.size": 12, "font.color": head})
                    if t.note:
                        cell(s, f"A{r0 + (1 if t.title else 0)}", value=t.note, **{"font.color": MUTED, "font.italic": True})
                    hr = t.head_row
                    if freeze is None and r0 <= 6:
                        freeze = f"A{hr + 1}"
                    for j, (h, kind, f) in enumerate(t.cols):
                        c = col_name(j)
                        cell(s, f"{c}{hr}", value=h, fill=head, **{"font.bold": True, "font.color": "FFFFFF",
                             "alignment.horizontal": "left" if kind == "text" else "right", "alignment.wrapText": True})
                        width(s, c, h, "text")
                        for i, row in enumerate(t.rows):
                            rr = t.first_row() + i
                            v = row[j]
                            src = v if isinstance(v, str) and v.startswith("=") else f if v is None and f else None
                            formula = self._formula(src, t, rr, f"table {t.name}, row {i + 1}, column {h!r}") if src else None
                            cell(s, f"{c}{rr}", value=None if formula else v, formula=formula,
                                 numberformat=FORMATS[kind], **{"border.bottom": "thin", "border.color": RULE,
                                 "font.color": INK, "alignment.horizontal": None if kind != "text" else "left"})
                            width(s, c, v if formula is None and v is not None else "", kind)
                        tr = t.total_row()
                        if tr:
                            how = t.total.get(h)
                            fn = {"sum": "SUM", "avg": "AVERAGE", "min": "MIN", "max": "MAX", "count": "COUNTA"}
                            rng = f"{c}{t.first_row()}:{c}{t.last_row()}"
                            formula = (f"{fn[how]}({rng})" if how in fn else
                                       self._formula(how, t, tr, f"table {t.name}, total of {h!r}") if how else None)
                            cell(s, f"{c}{tr}", value=("Total" if j == 0 and not how else None), formula=formula,
                                 numberformat=FORMATS[kind], **{"font.bold": True, "border.top": "thin",
                                 "border.color": head, "font.color": INK})
                elif b["type"] == "chart":
                    t, (r, c0) = b["table"], b["at"]
                    xs, ys = b["x"], b["y"]
                    sheetq = _q(t.sheet.name)
                    xc, y0, y1 = col_name(xs), col_name(ys[0]), col_name(ys[-1])
                    data = f"{sheetq}!${y0}${t.head_row}:${y1}${t.last_row()}"
                    cats = f"{sheetq}!${xc}${t.first_row()}:${xc}${t.last_row()}"
                    anchor = f"{col_name(c0)}{r}:{col_name(c0 + 8)}{r + 15}"
                    p = {"chartType": b["kind"], "dataRange": data, "categories": cats, "anchor": anchor,
                         "title": b["title"] or "none", "legend": "bottom" if len(ys) > 1 or b["kind"] in ("pie", "doughnut") else "none",
                         "colors": ",".join(series[:max(len(ys), 5)]) if b["kind"] not in ("pie", "doughnut") else ",".join(series),
                         "gridlines": "true" if b["kind"] not in ("pie", "doughnut") else None}
                    if b["labels"]:
                        p["dataLabels"] = "percent" if b["kind"] in ("pie", "doughnut") else "value"
                    ops.append(("add", f"/{s.name}", "chart", {k: v for k, v in p.items() if v is not None}))
            for c, w in s.widths.items():
                ops.append(("set", f"/{s.name}/col[{c}]", {"width": w}))
            if freeze:
                ops.append(("set", f"/{s.name}", {"freeze": freeze}))
        return ops

    def save(self, path: str | None = None) -> None:
        if not self.sheets:
            _fail("the book has no sheets: add one with b.sheet(\"Name\")")
        out = path or os.environ.get("OUT") or _fail("save(path): no OUT set")
        self._layout()
        ops = self._ops()
        _AT[0] = ""
        import office  # the officecli runtime (office_rt.py)
        d = office.create(out, force=True)
        for op in ops:
            if op[0] == "set":
                d.set(op[1], **op[2])
            else:
                d.add(op[1], op[2], **op[3])
        d.flush()
        for _ in range(2):  # numbers wider than their column show as ####: widen to what officecli measured
            wide = {}
            for i in d.issues():
                m = re.search(r"widen column ([A-Z]+) to at least (\d+)", str(i.get("suggestion", "")))
                if i.get("subtype") == "numeric_overflow" and m:
                    sheet = str(i.get("path", "/")).split("/")[1]
                    key = (sheet, m.group(1))
                    wide[key] = max(wide.get(key, 0), int(m.group(2)) + 1)
            if not wide:
                break
            for (sheet, c), w in wide.items():
                d.set(f"/{sheet}/col[{c}]", width=w)
            d.flush()
        d.close()
        print(f"book: {len(self.sheets)} sheets, {len(self.tables)} tables, {sum(len(t.rows) for t in self.tables.values())} data rows")


def main():  # python book.py source.xlsx.py: run a source, errors as one clean line
    src = sys.argv[1]
    os.environ["BOOK_SOURCE"] = src
    code = compile(open(src, encoding="utf-8").read(), src, "exec")
    import book  # the module the source imports (this file may be running as __main__)
    try:
        exec(code, {"__name__": "__main__", "__file__": src})
    except book.BookError as e:
        print(f"Not built: {e}")
        sys.exit(2)


if __name__ == "__main__":
    main()
