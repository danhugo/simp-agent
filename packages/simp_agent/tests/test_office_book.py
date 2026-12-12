"""The declarative workbook (office_book): layout, formula references and errors, without officecli."""

import importlib.util
from pathlib import Path

import pytest

_p = Path(__file__).parents[1] / "src/simp_agent/plugins/office_book.py"
_spec = importlib.util.spec_from_file_location("book", _p)
book = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(book)


def _model():
    b = book.Book()
    s = b.sheet("Sum", title="T")
    s.inputs("In", {"price": ("Price", 30, "usd")})
    t = s.table("M", [("Month", "text"), ("Seats", "int"), ("Rev", "usd", "={Seats}*{$price}"),
                      ("Cash", "usd", "={prev:Cash}+{Rev}"), ("No", "int", "={row}")],
                rows=[["Jan", 1, None, "={Rev}", None], ["Feb", 2]], total={"Rev": "sum"})
    return b, s, t


def test_formula_references_resolve():
    b, s, t = _model()
    b._layout()
    r = t.first_row()
    assert b._formula("={Seats}*{$price}", t, r, "x").startswith(f"{t.col('Seats')}{r}*")
    assert b._formula("={prev:Cash}+{Rev}", t, r + 1, "x") == f"{t.col('Cash')}{r}+{t.col('Rev')}{r + 1}"
    assert b._formula("={row}", t, r + 1, "x") == "2"
    assert b._formula("=SUM({M.Rev})", None, None, "x") == f"SUM('Sum'!${t.col('Rev')}${r}:${t.col('Rev')}${r + 1})"
    assert str(t.total_row()) in b._formula("={M.Rev.total}", None, None, "x")


@pytest.mark.parametrize("f, msg", [
    ("={Nope}", "Nope"),
    ("={prev:Cash}", "row above"),
    ("=$price*2", "needs braces"),
    ("={X.Rev}", "X"),
])
def test_formula_errors_are_clear(f, msg):
    b, s, t = _model()
    b._layout()
    with pytest.raises(book.BookError, match=msg):
        b._formula(f, t, t.first_row(), "here")


def test_dollar_cell_refs_and_strings_are_fine():
    b, s, t = _model()
    b._layout()
    assert b._formula('=$A$1&"$x"', t, t.first_row(), "x") == '$A$1&"$x"'


def test_chart_needs_adjacent_columns_and_accepts_a_name():
    b, s, t = _model()
    s.chart("column", "M", x="Month", y=["Seats", "Rev"])
    with pytest.raises(book.BookError, match="next to each other"):
        s.chart("column", t, x="Month", y=["Seats", "Cash"])


def test_ops_build():
    b, s, t = _model()
    b._layout()
    assert len(b._ops()) > 10
