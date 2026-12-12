---
name: xlsx
label: Excel
description: "Create, read and edit spreadsheets (.xlsx, .csv): workbooks with formulas, formatting, charts, dashboards, data cleanup."
license: Complete terms in LICENSE.txt
version: 9
---

# Spreadsheets

A new workbook is **described, not drawn**: one source `/work/<topic>/<name>.xlsx.py` says what it holds (sheets,
inputs, tables of data and formulas, key figures, charts) and `office_build` lays it out in the house style, checks every
reference, calculates every formula and writes `/work/<topic>/<name>.xlsx`. Never style cells one by one, and never
write officecli calls for a new workbook.

## Fast path (3–5 tool calls)

1. **Content.** The user's data first (read a CSV/xlsx with pandas in the source itself); research only what the
   content needs. Plan the sheets in your head: never post the plan.
2. **Write the source**: ONE `write` of the whole `.xlsx.py` (reference below), straight to its place in /work.
   This page is the whole API: never write test sources, never build in /tmp, never probe the build. An earlier
   workbook on the same topic: make a new one unless the user asked to change that one; don't open it.
3. `office_build(source="/work/<topic>/<name>.xlsx.py")`. A mistake comes back as one line with its source line
   (`Not built: line 12: table Sales has no column 'Revnue'`): fix it with ONE `edit`, build again. Formula errors
   (`#DIV/0!`…) come back the same way.
4. **Look once**: `office_run` with `office.open(path).screenshot(sheet="<first sheet>")`. Fix real faults in ONE edit,
   build once more. No second look.
5. `present_files`, then answer in 2–3 lines (path, sheets, what it does); offer 2–3 improvements.

## The source: complete reference, there is nothing else to look up

```python
from book import Book

b = Book(theme="navy")                     # navy · teal · forest · plum · slate · oxblood (pick by topic, like a deck)
s = b.sheet("Summary", title="Sales 2026", note="Amounts in USD thousands")
s.inputs("Assumptions", {                  # labelled input cells: blue text on a tint; formulas use them as {$key}
    "growth": ("Monthly growth", 0.04, "pct"),
    "price": ("Price per seat", 30, "usd"),
})
s.kpis([("Revenue 2026", "=SUM({Months.Revenue})", "usd"),    # key figures as big cards (1–6 in a row)
        ("Best month", "=MAX({Months.Revenue})", "usd"),
        ("Avg margin", "={Months.Margin.total}", "pct")])
m = s.table("Months", [                     # name: letters/digits/_ (used in formulas); title: what the reader sees
        ("Month", "text"),
        ("Seats", "int"),
        ("Revenue", "usd", "={Seats}*{$price}"),          # a formula column: computed in every row
        ("Cost", "usd"),
        ("Margin", "pct", "=IFERROR(({Revenue}-{Cost})/{Revenue},0)")],
    rows=[["Jan", 120, 2100], ["Feb", 131, 2200]],         # values for the columns without a formula, in order
    total={"Seats": "sum", "Revenue": "sum", "Cost": "sum", "Margin": "=IFERROR(({Revenue}-{Cost})/{Revenue},0)"},
    title="Monthly results")
s.chart("column", m, x="Month", y=["Revenue", "Cost"], title="Revenue and cost by month")  # sits beside the table

d = b.sheet("Detail")                       # more sheets: same calls; cross-sheet references just work
d.table("Deals", [("Client", "text"), ("Value", "usd"), ("Share", "pct", "={Value}/{Deals.Value.total}")],
        rows=deals, total={"Value": "sum"})
b.save()
```

- **Kinds** (number formats): `text`, `int`, `num`, `money` (no symbol: name the unit in the note or header), `usd`,
  `usd2`, `eur`, `vnd`, `pct` (store fractions: 0.15 → 15.0%), `x` (multiples), `date`, `month`, `year`.
- **Formulas**: plain Excel plus references the build resolves: `{Col}` = that column in the same row,
  `{prev:Col}` = that column one row up (balances, running totals, growth), `{row}` = the row's number in its table
  (1, 2, 3…), `{$key}` = an input, `{Table.Col}` = the whole column (any sheet), `{Table.Col.total}` = its total cell.
  Any Excel function works (`XLOOKUP`, `SUMIFS`, `INDEX`…); never `OFFSET` or `INDIRECT`. A row may give its own value
  or formula for a formula column: the first row of a balance gives its start (`["Jan", 900, "={$cash0}+{Net}"]`),
  later rows leave it out and get `={prev:Cash}+{Net}`.
- **Roll-ups** (a yearly table from a monthly one): give the monthly table a `Year` column of plain numbers
  (`year` kind) and the summary `rows=[[2027], [2028], [2029]]` with
  `("Revenue", "usd", "=SUMIFS({Monthly.Revenue},{Monthly.Year},{Year})")`; a year-end figure:
  `=SUMIFS({Monthly.ARR},{Monthly.Year},{Year},{Monthly.Month no},12)`. Never test formulas in spare cells.
- **Headers** are short names (`Revenue`, not `Revenue ($)`): formulas use them, so put units in the table's `note`
  or the sheet's note.
- **Rows**: a value for every column (None where the formula column computes it) or only for the columns without a
  formula. Data from pandas: `rows=df[["Month", "Seats", "Cost"]].values.tolist()`.
- **Totals**: `sum`, `avg`, `min`, `max`, `count` or a formula (a ratio's total is a formula, never a sum).
- **Charts**: `column`, `bar`, `line`, `area`, `pie`, `doughnut`, `scatter`, `stackedColumn`, `stackedBar`,
  `percentStackedColumn`; `y` columns must sit next to each other in the table; `labels=True` writes the values. A chart
  right after its table sits beside it; otherwise below.
- **Layout is automatic**: blocks stack down the sheet in the order you call them, column widths fit the content,
  the header row of the first table is frozen, gridlines are off. Nothing to place or size.

## Design (every workbook)

- **Summary first** for 2+ sheets: inputs, 3–4 KPIs, the key table and one chart; detail on later sheets.
- **One chart per question**: a trend → line; 2–7 categories → column/bar; parts of a whole (≤ 6) → pie or doughnut;
  more categories → a table, not a chart.
- **Every number is a formula or a labelled input**: totals, growth, shares, margins are formulas, never values you
  computed in Python. Assumptions live in `inputs`, referenced as `{$key}`, never typed into a formula.
- **Titles say what the reader learns** ("Margin fell in Q3"), sheet names are short nouns ("Summary", "Q1"), no
  special characters. The user's language throughout.

## A workbook the user brought (edit in place)

**Read** it: `office_read(path, view="text")` or `view="outline"`. **Edit** it: ONE `office_run` script; change only
what was asked, keep its fonts, colours, input cells and formulas.

```python
d = office.open("/work/sales.xlsx")
print(d.view("text", range="Sales!A1:F12"))
d.set("/Sales/B5", value=1250, numberformat="$#,##0")
d.set("/Sales/D5", formula="B5-C5")                    # no leading =
d.add("/Sales", "chart", chartType="line", title="Revenue", dataRange="Sales!A3:B15", anchor="H3:O18")
d.screenshot(sheet="Sales")
```

Cell props: `value=`, `formula=`, `numberformat=`, `font__bold/italic/size/color`, `fill=`, `alignment__horizontal=`,
`border__all="thin"`, `merge="A1:E1"`; anything else: `print(office.help("xlsx", "<element>"))`. Import a CSV:
`d.import_csv("/Sales", "/work/data.csv", header=True)`. A clean run means the formulas evaluate, not that they are
right: print the region you changed and check the numbers. A formula "not evaluated" (a link to another file) keeps
no value until Excel opens it: tell the user.

## Financial models

Unless the user says otherwise, or the existing file already does something else.

**Color:** blue text (`0000FF`) for hardcoded inputs and scenario levers · black for formulas · green (`008000`) for
links to another sheet · red (`FF0000`) for links to another file · yellow fill (`FFFF00`) for key assumptions and
cells the user should fill in.

**Numbers:** currency `$#,##0`, with the unit named in the header (`Revenue ($mm)`) · zeros render as `-`, including
in percentages (`$#,##0;($#,##0);-`) · negatives in parentheses · percentages `0.0%`, **stored as fractions** (`0.15`
renders `15.0%`; storing `15` renders `1500.0%`) · valuation multiples `0.0x` · years as text (`"2024"`, never
`2,024`).

**Structure:** every assumption in its own labeled cell, referenced by the formulas that use it (`B5*(1+$B$6)`, never
`B5*1.05`) · formulas consistent across every projection period, since a lone edited cell mid-row is the commonest
silent error · guard denominators that can be zero.

## Dependencies

officecli (through `office_run`, `office_read`) · `pandas` for reading data (preinstalled)
