"""The contents of a paper's tables as text (port of ``R/table-text.R``).

The text of a paper holds each table's caption and notes, but not its cells: those stand in the
``contents`` column of its table of tables, a list of rows. This is the one place where the
cells are read, so that every check sees a table the same way:

* :func:`table_cells`: one :class:`Cell` per cell, with the heading of its column and the kind
  of statistic that heading names;
* :func:`table_lines`: one line of text per table row, in the form of the text table, which
  :func:`~metacheck.text.text_search` searches with ``tables=True``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from typing import Any

import pandas as pd

from metacheck._r.regex import compile_r
from metacheck._values import is_missing

__all__ = [
    "TABLE_LINE_BASE",
    "Cell",
    "cell_texts",
    "is_table_line",
    "table_cells",
    "table_lines",
    "with_table_lines",
]

#: The numbers of the table rows start here (:func:`table_lines`).
TABLE_LINE_BASE = 1_000_000_000
_LINES_PER_TABLE = 10_000


def is_table_line(text_id: Any) -> bool:
    """Whether a ``text_id`` is that of a table row, not of a line of the text."""
    return not is_missing(text_id) and text_id >= TABLE_LINE_BASE


def _line_table_number(text_id: int) -> int:
    """The internal table number encoded by :func:`table_lines`."""
    return (text_id - TABLE_LINE_BASE) // _LINES_PER_TABLE


@dataclass(slots=True)
class Cell:
    """One cell of a table that is not empty."""

    paper_id: Any
    table_id: Any
    text_id: Any  #: the line of the table in the text, its caption
    section_id: Any
    row: int  #: counts the rows below the header, from 1
    col: int  #: counts the columns, from 1
    header: str | None  #: the heading of the column, the parts of several rows joined with " / "
    family: str | None  #: the kind of statistic the heading names, None for a column of labels
    cell: str


_RAISED_POINT = compile_r("(?<=\\d)[\u00b7\u2022\u2219](?=\\d)", perl=True)

# A heading that gives a test statistic with its degrees of freedom, "t(48)" or "F(1, 30)".
# It is no statistic for _table_header_family(), which would leave the values below it bare.
_DF_HEADING = compile_r(
    "^\\s*(t|F|r|z|Z|[\u03c7X]\\s*[2\u00b2])\\s*\\(\\s*[0-9][0-9.,;\\s]*\\)\\s*$", perl=True
)
# How a test statistic is written in a sentence, by the kind of statistic of its column. A
# heading in words ("t-value", "F ratio", "Chi-square") is replaced by it: the functions that
# read statistics from sentences read "t = 5.25", not "t-value = 5.25".
_SYMBOL = {"t": "t", "F": "F", "z": "z", "r": "r", "chisq": "\u03c72"}

# A cell that holds one value and nothing else: a number, with a comparison before it
# ("< .001") and a marker after it ("0.29**", ".03a"). U+204E is the star of Elsevier's tables.
_COMP = "[<>=~\u2248\u2264\u2265]{1,2}"
_MARKS = "[*\u2217\u204e\u2020\u2021\u00a7a-z]*"
_SIGN = "[-+\u2212\u2013]?"
VALUE_RX = compile_r(
    f"^\\s*({_COMP})?\\s*({_SIGN}\\s*(?:\\d+\\.?\\d*|\\.\\d+)"
    "(?:\\s*(?:[eE]\\s*[-+\u2212]?\\s*\\d+|[x\u00d7]\\s*10\\s*\\^?\\s*[-\u2212]?\\s*\\d+))?)"
    f"\\s*{_MARKS}\\s*$",
    perl=True,
)
# The value of a cell in a column of p-values: a bare 0 or 1 is left out, as in such a column it
# is as often a count, and "n.s." is a p-value without a value (#736, #949).
P_VALUE_RX = compile_r(
    f"^\\s*({_COMP})?\\s*("
    "(?:0?\\.\\d+|1\\.0+|\\d\\.?\\d*\\s*(?:[eE]\\s*-\\s*\\d+|[x\u00d7]\\s*10\\s*\\^?\\s*-\\s*\\d+)|"
    f"(?i:n\\.?s\\.?)))\\s*{_MARKS}\\s*$",
    perl=True,
)
# A heading that says its values come with degrees of freedom in brackets ("t (df)"), and such a
# value: "5.25 (48)", "4.20 (1, 30)".
_NAMES_DF = compile_r("(?i)[(\\[]\\s*d\\.?f\\.?s?\\b[^)\\]]*[)\\]]\\s*$", perl=True)
_VALUE_DF = compile_r(
    f"^\\s*({_SIGN}\\s*(?:\\d+\\.?\\d*|\\.\\d+))\\s*"
    "[(\\[]\\s*(\\d+\\.?\\d*(?:\\s*[,;]\\s*\\d+\\.?\\d*)?)\\s*[)\\]]"
    f"\\s*{_MARKS}\\s*$",
    perl=True,
)
_DF_COMMA = compile_r("\\s*[,;]\\s*")
_IN_WORDS = compile_r("[[:alpha:]]{3,}|[- ]")
_LETTER = compile_r("[[:alpha:]]")
_ONE_DF = compile_r("^\\s*(\\d+\\.?\\d*)\\s*$", perl=True)
_PAIR_DF = compile_r("^\\s*(\\d+\\.?\\d*)\\s*[,;/]\\s*(\\d+\\.?\\d*)\\s*$", perl=True)
_WRITTEN = compile_r("^(\\S+) [<>=~\u2248\u2264\u2265]{1,2} ", perl=True)
# a row below a regression model that says how well it fits: "Adj R\u00b2", "Observations"
_FIT_ROW = compile_r(
    "^\\W*(?:(?:(?:adj|adjusted|pseudo|within|between|overall|mcfadden|nagelkerke)\\b['\u2019s.\\s-]*)*"
    "r\\s*[-^]?\\s*(?:2|\u00b2|sq|squared?)"
    "|f[\\s-]*(?:stat\\w*|value|test)?|aic|bic|log[\\s-]*(?:pseudo)?likelihood)\\W*$",
    ignore_case=True,
    perl=True,
)
# the number of cases it is fitted on; "N" can also be a variable with a coefficient
_COUNT_ROW = compile_r(
    "^\\W*(?:n|(?:no\\.?|number)\\s*(?:of\\s*)?obs\\w*|obs|observations?)\\W*$",
    ignore_case=True,
    perl=True,
)
_COUNT = compile_r("^[1-9](?:\\d*|\\d{0,2}(?:[., ]\\d{3})+)$", perl=True)
_ERROR_ROW = compile_r("^(error|residuals?|within)\\b", ignore_case=True)


@lru_cache(maxsize=4096)
def _heading_family(header: str | None) -> str | None:
    """The kind of statistic a heading names (``.table_heading_family()``).

    ``_table_header_family()``, and the test statistic of a heading with its degrees of freedom.
    """
    from metacheck.statout.match_table import _table_header_family

    family = _table_header_family([header])[0]
    if family is None and header is not None:
        m = _DF_HEADING.search(_last(header))
        if m is not None:
            stat = str(m.group(1))
            family = stat if stat in ("t", "F", "r") else "z" if stat in ("z", "Z") else "chisq"
    return family


def _is_fit_row(values: list[str]) -> bool:
    """Whether the cells of a row say how well a model fits, or on how many cases it is fitted."""
    label, *rest = values
    return _FIT_ROW.search(label) is not None or (
        _COUNT_ROW.search(label) is not None and all(_COUNT.search(v) for v in rest)
    )


def _last(header: str | None) -> str:
    """The last part of a heading of several rows, the column's own name."""
    return (header or "").rpartition(" / ")[2].strip(" \t\r\n")


def table_cells(paper: Any) -> list[Cell]:
    """The cells of the tables of a paper or a list of papers that are not empty.

    Port of ``.table_cells()``. A table without contents, or with a header only, has no cells
    here.
    """
    return [cell for _, cells in _cells_by_table(paper) for cell in cells]


def _cells_by_table(paper: Any) -> Iterator[tuple[int, list[Cell]]]:
    """Keep distinct tables separate even when their source IDs coincide."""
    from metacheck.papers.model import Paper, PaperList
    from metacheck.papers.tables import paper_table
    from metacheck.statout.match_table import (
        _table_contents_depths,
        _table_effective_contents,
        _table_numbers,
        _table_split_header,
    )

    if not isinstance(paper, Paper | PaperList):
        return
    tb = paper_table(paper, "table")
    # (a paper read before 12.x has no contents for its tables)
    if not len(tb) or not {"contents", "html"} & set(tb.columns):
        return

    def column(name: str) -> list[Any]:
        if name not in tb.columns:
            return [None] * len(tb)
        return [None if is_missing(v) else v for v in tb[name].tolist()]

    numbers = _table_numbers(tb)
    for i_table, (depth, pid, table_id, text_id, section_id) in enumerate(
        zip(
            _table_contents_depths(paper),
            column("paper_id"),
            column("table_id"),
            column("text_id"),
            column("section_id"),
            strict=True,
        )
    ):
        effective = _table_effective_contents(tb, i_table, depth)
        if effective is None:
            continue
        rows, depth = effective
        header, data = _table_split_header(rows, depth)
        families = [_heading_family(h) for h in header]
        out: list[Cell] = []
        for i, cells in enumerate(data, start=1):
            for k, value in enumerate(cells):
                cell = "" if is_missing(value) else str(value).strip(" \t\r\n")
                if not cell:
                    continue
                if not cell.isascii():
                    # a raised dot between two digits is a decimal point
                    cell = _RAISED_POINT.sub(".", cell)
                known = k < len(header)
                out.append(
                    Cell(
                        pid,
                        table_id,
                        text_id,
                        section_id,
                        i,
                        k + 1,
                        header[k] if known else None,
                        families[k] if known else None,
                        cell,
                    )
                )
        yield numbers[i_table], out


def cell_texts(cells: Iterable[Cell]) -> list[str]:
    """Each cell as it is written in a line of text (port of ``.table_cell_text()``).

    A cell that holds one value, below a heading that names a statistic, is written as in a
    sentence: "p < .001" in a column headed "p" (or "Sig."), "β = 0.29" in a column headed "β".
    The name is the last part of the heading. A test statistic headed in words has its symbol, a
    heading with degrees of freedom is kept ("t(48) = 5.25"), and a value with its degrees of
    freedom in brackets below a heading that says so ("t (df)") is written "t(48) = 5.25".
    Every other cell is written as it stands.
    """
    return [_cell_text(c) for c in cells]


def _cell_text(c: Cell) -> str:
    if c.family is None:
        return c.cell
    symbol = _SYMBOL.get(c.family)
    if (
        symbol is not None
        and _NAMES_DF.search(c.header or "") is not None
        and (m := _VALUE_DF.search(c.cell)) is not None
    ):
        return f"{symbol}({_DF_COMMA.sub(', ', m.group(2))}) = {m.group(1)}"
    if c.family == "p":
        name, m = "p", P_VALUE_RX.search(c.cell)
    else:
        name, m = _last(c.header), VALUE_RX.search(c.cell)
        if symbol is not None and _IN_WORDS.search(name) and not _DF_HEADING.search(name):
            name = symbol
    if m is None or not name:
        return c.cell
    return f"{name} {m.group(1) or '='} {m.group(2)}"


def _join_df(cells: list[Cell], texts: list[str]) -> set[int]:
    """Join degrees of freedom in a cell of their own to the test of their row, in *texts*.

    Port of ``.table_join_df()``, for the cells of one table: "t = 0.70" and "df = 262.99" are
    written "t(262.99) = 0.70", and the cell of the degrees of freedom is left out of the line.
    Returns the positions left out. A test is joined only when the row leaves no doubt:

    * a t or chi-squared test takes one value, an F test two: a cell with a pair ("1, 30"), two
      cells, or one cell and the degrees of freedom of the "Error" (or "Residuals", "Within")
      row below it in the same column;
    * one test in the row takes the cells of the row; several tests take them in the order of
      the columns, when there is one cell for each test.
    """
    is_df = [c.family in ("df", "df1", "df2") for c in cells]
    if not any(is_df):
        return set()
    is_test = [
        c.family in ("t", "F", "chisq")
        and VALUE_RX.search(c.cell) is not None
        and _DF_HEADING.search(_last(c.header)) is None
        and _WRITTEN.search(t) is not None
        for c, t in zip(cells, texts, strict=True)
    ]
    if not any(is_test):
        return set()
    # the "Error" rows of the table: their degrees of freedom, by column
    error_rows = {c.row for c in cells if c.col == 1 and _ERROR_ROW.search(c.cell)}
    errors = [
        c
        for c, d in zip(cells, is_df, strict=True)
        if d and c.row in error_rows and _ONE_DF.search(c.cell)
    ]
    left_out: set[int] = set()
    for _, group in groupby(range(len(cells)), key=lambda i: cells[i].row):
        row = list(group)
        tests = [i for i in row if is_test[i]]
        dfs = [i for i in row if is_df[i]]
        if not tests or not dfs:
            continue
        pairs = [_PAIR_DF.search(cells[i].cell) for i in dfs]
        singles = [_ONE_DF.search(cells[i].cell) is not None for i in dfs]
        if not all(s or p for s, p in zip(singles, pairs, strict=True)):
            continue
        values = [
            f"{p.group(1)}, {p.group(2)}" if p else cells[i].cell.strip(" \t\r\n")
            for i, p in zip(dfs, pairs, strict=True)
        ]
        is_f = [cells[i].family == "F" for i in tests]
        joined: list[str] | None = None
        if len(tests) == len(dfs) and (
            (not any(is_f) and all(singles)) or (all(is_f) and all(pairs))
        ):
            joined = values  # one cell for each test
        elif len(tests) == 1 and is_f[0] and len(dfs) == 2 and all(singles):
            # numerator and denominator in two cells; "df2" before "df1" is turned
            if [cells[i].family for i in dfs] == ["df2", "df1"]:
                values.reverse()
            joined = [", ".join(values)]
        elif len(tests) == 1 and is_f[0] and len(dfs) == 1 and singles[0]:
            at = cells[dfs[0]]
            below = [e for e in errors if e.col == at.col and e.row > at.row]
            if below:
                error = min(below, key=lambda e: e.row).cell.strip(" \t\r\n")
                joined = [f"{values[0]}, {error}"]
        if joined is None:
            continue
        for i, df in zip(tests, joined, strict=True):
            name, _, rest = texts[i].partition(" ")
            texts[i] = f"{name}({df}) {rest}"
        left_out.update(dfs)
    return left_out


_LINE_COLUMNS = (
    ("text", "string"),
    ("text_id", "Int64"),
    ("paragraph_id", "Int64"),
    ("section_id", "Int64"),
    ("paper_id", "string"),
    ("place", "string"),
    ("table_id", "Int64"),
    ("table_row", "Int64"),
    ("table_text_id", "Int64"),
    ("cells", "string"),
)


def table_lines(paper: Any) -> pd.DataFrame:
    """The tables of a paper or a list of papers as lines of text, one per row below the header.

    Port of ``.table_lines()``. The cells of a row are joined with ", ", each as
    :func:`cell_texts` writes it, and degrees of freedom in a cell of their own are joined to
    their test, so that a row reads as a sentence reports its statistics ("Conflict, β = 0.29,
    t = 5.25, p < .001").

    In a row that says how well a model fits ("Adj R\u00b2", "Observations") the values belong to the
    label of the row, not to the heading of their column, and stand without a name (metacheck reads
    the R\u00b2 in the column "t" as a t value).

    ``text_id`` is a number that no line of the text has: 1,000,000,000 + table_id * 10,000 +
    row. A missing or repeated ID gets a free number for this calculation only. The source
    ``table_id`` stays as supplied.
    Rows after the 9,999th of a table are left out. ``paragraph_id`` is the same number: a row is
    a paragraph of its own. ``table_text_id`` is the line of the caption and ``cells`` the row as
    it stands in the table, its cells joined with " | ".
    """
    lines: list[tuple[Any, ...]] = []
    for number, group in _cells_by_table(paper):
        cells = [c for c in group if c.row < _LINES_PER_TABLE]
        texts = cell_texts(cells)
        left_out = _join_df(cells, texts)
        base = TABLE_LINE_BASE + number * _LINES_PER_TABLE
        at = 0
        for row, members in groupby(cells, key=lambda c: c.row):
            row_cells = list(members)
            places = range(at, at + len(row_cells))
            at += len(row_cells)
            values = [c.cell for c in row_cells]
            # a heading across the table stands in every cell of its row: it is written once
            across = (
                len(values) > 1
                and len(set(values)) == 1
                and _LETTER.search(values[0]) is not None
                and VALUE_RX.search(values[0]) is None
            )
            fit = row_cells[0].col == 1 and _is_fit_row(values)
            kept = [
                values[k] if fit else texts[i]
                for k, i in enumerate(places)
                if i not in left_out and not (across and k > 0)
            ]
            lines.append(
                (
                    ", ".join(kept),
                    base + row,
                    base + row,
                    row_cells[0].section_id,
                    row_cells[0].paper_id,
                    "table_cell",
                    row_cells[0].table_id,
                    row,
                    row_cells[0].text_id,
                    " | ".join(values),
                )
            )
    columns = list(zip(*lines, strict=True)) if lines else [()] * len(_LINE_COLUMNS)
    return pd.DataFrame(
        {
            name: pd.Series(list(values), dtype=dtype)
            for (name, dtype), values in zip(_LINE_COLUMNS, columns, strict=True)
        }
    )


def with_table_lines(
    text: pd.DataFrame, paper: Any, sections: Callable[[], pd.DataFrame]
) -> pd.DataFrame:
    """The sentence table *text* of a paper or a paper list, followed by the rows of its tables.

    The result has two more columns: ``place`` and ``table_id`` (:func:`table_lines`).
    *sections* gives ``paper_table(paper, "section")``, for the section a table is printed in.
    """
    from metacheck._r.frames import bind_rows
    from metacheck.core.doc import merge_sections
    from metacheck.text.extract import _p_place

    out = text.copy(deep=False)
    out["place"] = pd.Series(_p_place(text, paper), index=text.index, dtype="string")
    out["table_id"] = pd.Series([pd.NA] * len(text), index=text.index, dtype="Int64")
    lines = table_lines(paper)
    if not len(lines):
        return out
    lines = merge_sections(lines.drop(columns=["table_row", "table_text_id", "cells"]), sections)
    return bind_rows([out, lines]).reset_index(drop=True)
