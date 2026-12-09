"""Serialise extracted result tables: long table, native JSON document, files.

Port of ``R/stat-output.R``. One extraction (the list of tables returned by
:func:`~metacheck.statout.stat_tables.read_stat_tables` or
:func:`~metacheck.statout.r_output.read_r_output`) is serialised two ways:

* :func:`stat_results_long` -- one row per statistic cell, STATO-typed;
* :func:`stat_output_json` -- metacheck's native statistical-output document.

:func:`stat_output_validate` checks a document's shape and
:func:`stat_output_write` writes both views to ``<root>/statistical_output/``.
Column typing is done by
:func:`metacheck.statout.stato_map.stato_type_column`.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from metacheck._r.base import as_character, plural, trimws
from metacheck._r.regex import compile_r, grepl, gsub, regexec, sub
from metacheck._values import as_float, field, is_missing, is_true
from metacheck.statout.r_output import (
    _field_found,
    _r_names,
    _r_values,
    _RError,
    _RNamedList,
)

__all__ = [
    "stat_output_json",
    "stat_output_validate",
    "stat_output_write",
    "stat_results_long",
]

_LONG_COLUMNS = (
    "paper_id",
    "source_file",
    "test_id",
    "result_id",
    "analysis",
    "table_title",
    "row_label",
    "statistic",
    "stato_label",
    "stato_iri",
    "value",
    "model_ref",
)
_CELL_COLUMNS = (*_LONG_COLUMNS, "table_no", "row_no")
_STATO_DF = "http://purl.obolibrary.org/obo/STATO_0000069"
_UNTYPED = {"annotationValue": "", "termSource": "", "termAccession": ""}


# ---------------------------------------------------------------------------
# Small R helpers
# ---------------------------------------------------------------------------


def _paste_chr(x: Any) -> str:
    """``paste()``'s view of one value (``NA`` -> ``"NA"``)."""
    if isinstance(x, float) and math.isnan(x):
        return "NA"
    s = as_character(x)
    return "NA" if s is None else s


def _cell(x: Any) -> str | None:
    """``as.character()`` of one data-frame cell (``None`` for ``NA``)."""
    if is_missing(x):
        return None
    return as_character(x)


def _typ_get(typ: Any, key: str) -> str:
    if typ is None:
        return ""
    val = typ.get(key, "") if isinstance(typ, Mapping) else getattr(typ, key, "")
    return "" if val is None else str(val)


def _stato_type_column(header: Any, call_fn: Any = None) -> Any:
    from metacheck.statout.stato_map import stato_type_column  # type: ignore[import-not-found]

    return stato_type_column(header, call_fn)


def _ave_unique(ids: Sequence[str]) -> list[str]:
    """``stats::ave(ids, ids, FUN = ...)``: suffix ``_1, _2`` on repeated ids."""
    counts: dict[str, int] = {}
    for x in ids:
        counts[x] = counts.get(x, 0) + 1
    seen: dict[str, int] = {}
    out = []
    for x in ids:
        if counts[x] == 1:
            out.append(x)
        else:
            seen[x] = seen.get(x, 0) + 1
            out.append(f"{x}_{seen[x]}")
    return out


# ---------------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------------


def _stat_sanitize_id(x: Any) -> str | None:
    """Reduce text to one safe token (lower case, runs of ``[^a-z0-9]`` -> ``_``).

    Port of ``R/stat-output.R::.stat_sanitize_id()``. Both a leading and a
    trailing underscore are removed (R's ``sub("^_|_$", "", x)`` removes only
    the first of them: ``_abc_`` -> ``abc_``; UPSTREAM_ISSUES U138).
    """
    s = _cell(x)
    if s is None:
        return None
    s = _r_tolower(trimws(s) or "")
    s = gsub("[^a-z0-9]+", "_", s)
    return str(gsub("^_|_$", "", s))


def _r_tolower(s: str) -> str:
    """R ``tolower()``: per-character (``towlower``) mapping.

    Python's ``str.lower()`` applies Unicode's *full* case mapping, which
    turns ``"\u0130"`` (I with dot above) into two characters; R maps it to
    a plain ``"i"``.
    """
    return s.replace("\u0130", "i").lower()


def _num_or_na(x: Any) -> bool:
    return not is_missing(x)


def _tables_list(tables: Any) -> list[Any]:
    """The elements of a list of tables (a named list's values)."""
    return _r_values(tables)


def _source_prefix(source_file: Any) -> str:
    """``.stat_source_prefix(source_file)``: the id prefix of a source file, as ``paste()`` shows it.

    A missing or blank source file (``None``, ``NA`` -- the default -- or whitespace) gives the
    ``"result"`` prefix. R's ``%||%`` replaces only ``NULL``, so with its default
    ``NA_character_`` every id started ``na_`` (UPSTREAM_ISSUES U138).
    """
    missing = source_file is None or is_missing(source_file)
    if not missing and not _paste_chr(source_file).strip():
        missing = True
    return _paste_chr(_stat_sanitize_id("result" if missing else source_file))


def _stat_result_ids(tables: Sequence[Mapping[str, Any]], source_file: Any = pd.NA) -> list[str]:
    """One base (per-table) result id per table.

    Port of ``R/stat-output.R::.stat_result_ids()``:
    ``<source>_l<line>_<line_seq>``, ``<source>_t<table_index>``,
    ``<source>_<analysis>`` or ``<source>_result``; repeats get ``_1, _2``.
    *source_file* ``None`` is R's ``NULL``, ``pd.NA`` (the default) its ``NA``.
    """
    src = _source_prefix(source_file)
    locators = []
    for tb in tables:
        has_line, line = _field_found(tb, "line")
        has_ti, ti = _field_found(tb, "table_index")
        has_an, analysis = _field_found(tb, "analysis")
        if has_line and _num_or_na(line):
            has_seq, seq = _field_found(tb, "line_seq")
            seq_n = seq if has_seq else 1
            locators.append(f"l{_paste_chr(line)}_{_paste_chr(seq_n)}")
        elif has_ti and _num_or_na(ti):
            locators.append(f"t{_paste_chr(ti)}")
        elif has_an and not is_missing(analysis) and _paste_chr(analysis) != "":
            locators.append(_paste_chr(analysis))
        else:
            locators.append("result")
    return _ave_unique([f"{src}_{loc}" for loc in locators])


def _stat_test_id(
    tb: Mapping[str, Any], source_file: Any, base_id: str, row_label: str = ""
) -> str | None:
    """The test-level grouping key of one result row.

    Port of ``R/stat-output.R::.stat_test_id()``: anchored on the format's
    analysis id, else the source line (+ ``line_seq``), else the table's
    base id; the row label is appended.
    """
    aid = _field_found(tb, "analysis_id")[1]
    if isinstance(aid, list | tuple):
        aid = aid[0] if len(aid) == 1 else None
    has_line, line = _field_found(tb, "line")
    if aid is not None and not is_missing(aid) and _paste_chr(aid) != "":
        anchor = "a" + _paste_chr(aid)
    elif has_line and _num_or_na(line):
        has_seq, seq = _field_found(tb, "line_seq")
        anchor = f"l{_paste_chr(line)}_{_paste_chr(seq if has_seq else 1)}"
    else:
        # the table's base id without its source prefix, which is added below
        # (R keeps it: "odd_name_spv_odd_name_spv_t3_a", UPSTREAM_ISSUES U138)
        anchor = str(sub("_r[0-9]+$", "", base_id))
        src = _source_prefix(source_file)
        if anchor.startswith(src + "_"):
            anchor = anchor[len(src) + 1 :]
    return _stat_sanitize_id(f"{_source_prefix(source_file)}_{anchor}_{_paste_chr(row_label)}")


# ---------------------------------------------------------------------------
# Column roles
# ---------------------------------------------------------------------------

_STAT_PLACEHOLDERS = (".", "-", "—", "–", "−", "na", "nan", "null", "n/a")


def _stat_is_placeholder(x: Any) -> bool:
    """Is this cell a placeholder (``.``, a dash, ``NA`` text) rather than a value?

    Port of ``R/stat-output.R::.stat_is_placeholder()``.
    """
    s = _cell(x)
    if s is None:  # NA is not a placeholder (``!nzchar(NA)`` is FALSE)
        return False
    s = trimws(s) or ""
    return s == "" or s.lower() in _STAT_PLACEHOLDERS


_NUMLIKE = "^[<>=]?\\s*[-+]?[0-9.]+([eE][-+]?[0-9]+)?$"


def _stat_is_label_col(header: Any, values: Any, role: Mapping[str, Any] | None = None) -> bool:
    """Is this result-table column a row label (vs a statistic)?

    Port of ``R/stat-output.R::.stat_is_label_col()``: a declared role wins;
    a header that types to a known statistic is a statistic; otherwise a
    column is a label when fewer than half its non-placeholder cells look
    numeric.
    """
    if role is not None:
        # as.character(role$x %||% ""): a present None is NA, and nzchar(NA)
        # is TRUE, so an NA format declares a statistic.
        ty_found, ty_v = _field_found(role, "type")
        fm_found, fm_v = _field_found(role, "format")
        ty = (trimws(_paste_chr(ty_v)) or "").lower() if ty_found else ""
        fm = (trimws(_paste_chr(fm_v)) or "").lower() if fm_found else ""
        if fm:
            return False
        if ty in ("number", "integer"):
            return False
        if ty == "text":
            return True
    h = (trimws("" if header is None else _paste_chr(header)) or "").lower()
    if values is None:
        vals: list[str | None] = []
    else:
        seq = values.tolist() if isinstance(values, pd.Series) else list(values)
        vals = [None if (c := _cell(v)) is None else trimws(c) for v in seq]
    vals = [v for v in vals if not _stat_is_placeholder(v)]
    if h and _typ_get(_stato_type_column(h), "termSource") != "":
        return False
    if not vals:
        return True
    r1 = compile_r(_NUMLIKE)
    r2 = compile_r("(?i)^[-+]?inf$", perl=True)
    r3 = compile_r("^[<>]\\s*[.0-9]")
    numlike = [v is not None and bool(r1.search(v) or r2.search(v) or r3.search(v)) for v in vals]
    return sum(numlike) / len(numlike) < 0.5


def _split_combined_df(val: Any, typ: Any) -> list[dict[str, Any]] | None:
    """Split a combined ``"2, 560"`` df cell into df1/df2.

    Port of ``R/stat-output.R::.split_combined_df()``; ``None`` unless the
    column typed to plain df and both halves are numbers.
    """
    if typ is None or _typ_get(typ, "termAccession") != _STATO_DF:
        return None
    if val is None:
        return None
    m = regexec("^([0-9.]+)\\s*,\\s*([0-9.]+)$", val)
    if len(m) != 3:
        return None
    if as_float(m[1]) is None or as_float(m[2]) is None:
        return None
    return [
        {"name": "df1", "value": m[1], "typ": _stato_type_column("df1")},
        {"name": "df2", "value": m[2], "typ": _stato_type_column("df2")},
    ]


def _col_roles(df: pd.DataFrame) -> Mapping[str, Any]:
    roles = df.attrs.get("col_roles") if hasattr(df, "attrs") else None
    return roles if isinstance(roles, Mapping) else {}


def _frame_columns(df: pd.DataFrame) -> list[list[Any]]:
    """The cells of *df*, column by column, with ``None`` for every NA."""
    if df.shape[1] == 0:
        return []
    arr = df.to_numpy(dtype=object, na_value=None)  # type: ignore[arg-type]  # stubs reject None
    return [arr[:, j].tolist() for j in range(arr.shape[1])]


def _label_flags(df: pd.DataFrame, columns: list[list[Any]]) -> list[bool]:
    headers = [str(c) for c in df.columns]
    roles = _col_roles(df)
    return [
        _stat_is_label_col(h, columns[c], roles.get(h) if h != "" else None)
        for c, h in enumerate(headers)
    ]


def _frame_column(values: list[Any]) -> pd.Series:
    """One output column with the R vector type of its values.

    Everything is character except a non-character ``paper_id`` /
    ``source_file`` argument, which R's ``data.frame()`` keeps as a
    logical / integer / double column (``write.csv()`` then leaves it
    unquoted).
    """
    import numpy as np

    present = [v for v in values if v is not None]
    if all(isinstance(v, str) for v in present):
        return pd.Series(values, dtype="string")
    if all(isinstance(v, bool | np.bool_) for v in present):
        return pd.Series(values, dtype="boolean")
    if all(isinstance(v, int | np.integer) and not isinstance(v, bool) for v in present):
        return pd.Series(values, dtype="Int64")
    if all(isinstance(v, int | float | np.number) and not isinstance(v, bool) for v in present):
        return pd.Series([np.nan if v is None else float(v) for v in values], dtype="float64")
    return pd.Series(values, dtype=object)


# ---------------------------------------------------------------------------
# stat_results_long()
# ---------------------------------------------------------------------------


def stat_results_long(
    tables: Sequence[Mapping[str, Any]] | None,
    paper_id: Any = None,
    source_file: Any = pd.NA,
) -> pd.DataFrame:
    """Flatten extracted result tables into one long data frame.

    Port of ``R/stat-output.R::stat_results_long()``: one row per
    (analysis, table, result row, statistic) cell with columns
    ``paper_id``, ``source_file``, ``test_id``, ``result_id``, ``analysis``,
    ``table_title``, ``row_label``, ``statistic``, ``stato_label``,
    ``stato_iri``, ``value`` and ``model_ref``. ``test_id`` is shared by the
    values of one analysis that a paper reports together; ``model_ref`` is the
    name of the fitted model an R statement worked on, where known. The values of
    one row share everything of their ``result_id`` before the trailing
    ``_<statistic>``, which is the ``result_id`` of the row in
    :func:`stat_output_json`; a cell with two degrees of freedom (``"2, 560"``)
    gives two rows, ``..._df_df1`` and ``..._df_df2``. Empty frame (same columns)
    when there is nothing to flatten. *source_file* defaults to ``pd.NA``
    (R's ``NA_character_``); with ``None`` (R's ``NULL``) the rows have no
    ``source_file`` column. *paper_id* ``None`` is ``NA``.
    """
    cells = _stat_results_cells(tables, paper_id, source_file)
    return cells.drop(columns=["table_no", "row_no"])


def _stat_results_cells(
    tables: Sequence[Mapping[str, Any]] | None,
    paper_id: Any = None,
    source_file: Any = pd.NA,
) -> pd.DataFrame:
    """The rows of :func:`stat_results_long` with two more columns.

    Port of ``R/stat-output.R::.stat_results_cells()``: ``table_no``, the (1-based)
    position of the value's table in *tables*, and ``row_no``, the row of that table
    the value stands in. :func:`stat_output_json` needs them to put each value back
    under its table and row; both functions take their values from here, so that
    the two forms of one extraction cannot differ.
    """
    rows: dict[str, list[Any]] = {c: [] for c in _CELL_COLUMNS}
    if tables:
        tables = _tables_list(tables)
        base_ids = _stat_result_ids(tables, source_file)
        for ti, tb in enumerate(tables):
            _long_rows(tb, base_ids[ti], paper_id, source_file, rows, ti + 1)
    out = pd.DataFrame({c: _frame_column(v) for c, v in rows.items()})
    if source_file is None and len(out):
        # the rows are built as lists, and a NULL element of a list is no column
        out = out.drop(columns=["source_file"])
    return out


_ROW_NO_HEADER = "^(V[0-9]+|X[0-9]*|\\.\\.\\.[0-9]+|rownames?|row|)$"
_NO_NAME_HEADER = "^(V[0-9]+|\\s*[<>]?\\s*-?[0-9][0-9.]*(e[-+]?[0-9]+)?\\s*)$"


def _is_row_number_column(header: str, cells: Sequence[Any], n: int) -> bool:
    """Is a column only the row number (1, 2, ...), under a default name? (#648)"""
    if not grepl(_ROW_NO_HEADER, [trimws(header) or ""])[0]:
        return False
    for k, c in enumerate(cells):
        txt = _cell(c)
        v = None if txt is None else as_float(trimws(txt))
        if v is None or v != k + 1:
            return False
    return len(cells) == n


def _long_rows(
    tb: Mapping[str, Any],
    base_id: str,
    paper_id: Any,
    source_file: Any,
    rows: dict[str, list[Any]],
    table_no: int = 1,
) -> None:
    df = _field_found(tb, "data")[1]
    if df is None or not isinstance(df, pd.DataFrame) or len(df) == 0 or df.shape[1] == 0:
        return
    if is_true(_field_found(tb, "is_chart")[1]):
        return
    headers = [str(c) for c in df.columns]
    columns = _frame_columns(df)
    is_label = _label_flags(df, columns)
    label_cols = [i for i, lab in enumerate(is_label) if lab]
    stat_cols = [i for i, lab in enumerate(is_label) if not lab]
    # A column that is only the row number, under a default name (V1, X, ...1, rownames): a
    # printed data frame or data.table numbers its rows so, and "V1 = 1, 2, 3" was the most
    # common name in the corpus runs' stored output, 1,467 values (#648)
    is_row_no = [_is_row_number_column(headers[i], columns[i], len(df)) for i in stat_cols]
    stat_cols = [i for i, rn in zip(stat_cols, is_row_no, strict=True) if not rn]
    if not stat_cols:
        return

    call_fn = _field_found(tb, "call_fn")[1]
    typ_cache: dict[str, Any] = {}

    def header_typ(h: str) -> Any:
        if h not in typ_cache:
            typ_cache[h] = _stato_type_column(h, call_fn)
        return typ_cache[h]

    # What a column header says it holds: a statistic the vocabulary knows (typed), or nothing.
    # A header that is itself a number ("0.61", "<2e-16", a value of the row above taken as the
    # header, as in the HTML of knitr::kable() tables) or no header at all (V3, V7) says
    # nothing, so an untyped value under it is no result (metacheck 0.4.4.8, #648)
    # An .spv table names each statistic in a cell of a label column and has one generic
    # "value" column; both .spv readers give it the attribute spv_row_dims, and that is the
    # sign of this shape. `syntax` is no sign of it: the Stata and Mplus readers set it too,
    # and their tables name each statistic in a column header (metacheck S-2).
    is_spv = "spv_row_dims" in df.attrs
    typed_col = [_typ_get(header_typ(headers[i]), "termSource") != "" for i in stat_cols]
    no_name = [bool(grepl(_NO_NAME_HEADER, headers[i], ignore_case=True)) for i in stat_cols]
    # A printed data frame numbers its rows, a result table labels each row with what it is
    # about; a numbered table of more than 20 rows in which no column names a statistic is a
    # listing of data (an .spv table has one generic "value" column instead)
    if not is_spv and any(is_row_no) and len(df) > 20 and not any(typed_col):
        return
    stat_cols = [
        i for i, t, nn in zip(stat_cols, typed_col, no_name, strict=True) if t or not nn or is_spv
    ]
    if not stat_cols:
        return

    stats_col: int | None = None
    if is_spv:
        exact = [c for c in label_cols if (trimws(headers[c]) or "").lower() == "statistics"]
        stats_col = exact[0] if exact else None
    row_label_cols = (
        [c for c in label_cols if c != stats_col]
        if is_spv and stats_col is not None
        else label_cols
    )

    analysis = _field_found(tb, "analysis")[1]
    title = _field_found(tb, "title")[1]
    model_ref = _field_found(tb, "model_ref")[1]
    stat_slugs = _ave_unique([_paste_chr(_stat_sanitize_id(headers[c])) for c in stat_cols])

    def add(
        test_id: Any, result_id: Any, row_label: str, statistic: Any, typ: Any, value: Any
    ) -> None:
        rows["table_no"].append(table_no)
        rows["row_no"].append(ri + 1)
        rows["paper_id"].append(paper_id)
        rows["source_file"].append(None if is_missing(source_file) else source_file)
        rows["test_id"].append(test_id)
        rows["result_id"].append(result_id)
        rows["analysis"].append(analysis)
        rows["table_title"].append(title)
        rows["row_label"].append(row_label)
        rows["statistic"].append(statistic)
        rows["stato_label"].append(_typ_get(typ, "annotationValue"))
        rows["stato_iri"].append(_typ_get(typ, "termAccession"))
        rows["value"].append(value)
        rows["model_ref"].append(model_ref)

    ws = compile_r("\\s+")
    for ri in range(len(df)):
        parts = [_paste_chr(trimws(_cell(columns[c][ri]))) for c in row_label_cols]
        row_label = trimws(ws.sub(" ", " ".join(parts))) or ""
        row_id = f"{base_id}_r{ri + 1}"
        test_id: Any = None
        test_id_done = False
        for si, ci in enumerate(stat_cols):
            c = _cell(columns[ci][ri])
            val = None if c is None else trimws(c)
            if _stat_is_placeholder(val):
                continue
            if is_spv:
                stat_name: Any = (
                    trimws(_cell(columns[stats_col][ri])) if stats_col is not None else headers[ci]
                )
                if stats_col is not None:
                    from metacheck.statout.stato_map import (  # type: ignore[import-not-found]
                        _spv_stato_type_label,
                    )

                    typ = _spv_stato_type_label(stat_name)
                else:
                    typ = _UNTYPED
            else:
                stat_name = headers[ci]
                typ = header_typ(headers[ci])
            if (
                _typ_get(typ, "termSource") == ""
                and ("" if analysis is None else analysis) == "Correlation of Fixed Effects"
            ):
                typ = {
                    "annotationValue": "Pearson's correlation coefficient",
                    "termSource": "STATO",
                    "termAccession": "http://purl.obolibrary.org/obo/STATO_0000280",
                }
            if not test_id_done:
                test_id = _stat_test_id(tb, source_file, base_id, row_label)
                test_id_done = True
            combined = _split_combined_df(val, typ)
            if combined is not None:
                for cd in combined:
                    add(
                        test_id,
                        _stat_sanitize_id(f"{row_id}_{stat_slugs[si]}_{cd['name']}"),
                        row_label,
                        cd["name"],
                        cd["typ"],
                        cd["value"],
                    )
                continue
            add(
                test_id,
                _stat_sanitize_id(f"{row_id}_{stat_slugs[si]}"),
                row_label,
                stat_name,
                typ,
                val,
            )


# ---------------------------------------------------------------------------
# stat_output_json()
# ---------------------------------------------------------------------------


def _source_format(source_file: Any) -> str:
    # grepl(pattern, source_file %||% ""): FALSE for NA, "" for NULL
    if is_missing(source_file):
        return "unknown"
    sf = source_file
    for pat, fmt in (
        ("\\.omv$", "jamovi"),
        ("\\.jasp$", "JASP"),
        ("\\.spv$", "SPSS"),
        ("\\.smcl$", "Stata"),
        ("\\.out$", "Mplus"),
        ("\\.[rR]$", "R"),
    ):
        if grepl(pat, sf, ignore_case=True):
            return fmt
    return "unknown"


def _make_unique(names: Sequence[str], sep: str = "_") -> list[str]:
    """R ``make.unique(names, sep)``: the second of two equal names gets ``sep`` and 1, ..."""
    seen = set(names)
    count: dict[str, int] = {}
    out: list[str] = []
    for nm in names:
        if nm not in count:
            count[nm] = 0
            out.append(nm)
            continue
        while True:
            count[nm] += 1
            cand = f"{nm}{sep}{count[nm]}"
            if cand not in seen:
                break
        seen.add(cand)
        out.append(cand)
    return out


def stat_output_json(
    tables: Sequence[Mapping[str, Any]] | None,
    paper_id: Any = "metacheck",
    source_file: Any = pd.NA,
) -> dict[str, Any] | None:
    """Serialise result tables as a structured statistical-output document.

    Port of ``R/stat-output.R::stat_output_json()``. Returns a dict with
    ``schema``, ``schema_version``, ``paper_id``, ``source_file``,
    ``source_format`` and ``analyses``: one ``{"analysis", "table_title",
    "results"}`` per result table, where each result is one row of the table,
    ``{"result_id", "test_id", "row_label", "values"}``. The document holds the rows
    of :func:`stat_results_long`, put back under their table and row: each value is
    ``{"result_id", "statistic", "value", "value_text", "stato_label", "stato_iri"}``
    (``value_text`` is the long table's ``value``; ``value`` is that text as a
    number when it is a finite one, else the text), named by the part of its
    ``result_id`` after the row's id (``t``, ``df_df1``, ``estimate_2``; ``v``
    without one). A table or column that :func:`stat_results_long` leaves out (a
    chart, a listing of numbered data rows, a column without a header) is not in
    the document either. ``None`` when there are no such rows. *source_file*
    ``pd.NA`` (the default, R's ``NA_character_``) gives ``NA_`` ids and ``None``
    (R's ``NULL``) ``result_`` ids; the document holds ``None`` for both (JSON
    ``null``).
    """
    if not tables:
        return None
    tables = _tables_list(tables)
    # The values are the rows of stat_results_long(), so this document and the long
    # table hold the same results under the same ids (metacheck S-14).
    cells = _stat_results_cells(tables, paper_id, source_file)
    if not len(cells):
        return None
    source_format = _source_format(source_file)
    base_ids = _stat_result_ids(tables, source_file)

    def col(name: str) -> list[Any]:
        return cells[name].astype(object).where(cells[name].notna(), None).tolist()

    table_no = cells["table_no"].astype(int).tolist()
    row_no = cells["row_no"].astype(int).tolist()
    result_id, statistic, value = col("result_id"), col("statistic"), col("value")
    stato_label, stato_iri = col("stato_label"), col("stato_iri")
    test_id, row_label = col("test_id"), col("row_label")
    analysis, table_title = col("analysis"), col("table_title")

    by_table: dict[int, dict[int, list[int]]] = {}
    for i, (ti, ri) in enumerate(zip(table_no, row_no, strict=True)):
        by_table.setdefault(ti, {}).setdefault(ri, []).append(i)

    analyses: list[dict[str, Any]] = []
    for ti, by_row in by_table.items():
        results: list[dict[str, Any]] = []
        for ri, idx in by_row.items():
            # the id of the row: every value's result_id begins with it
            row_id = _stat_sanitize_id(f"{base_ids[ti - 1]}_r{ri}") or ""
            entries = []
            keys = []
            for i in idx:
                val = value[i]
                num = as_float(val)
                entries.append(
                    {
                        "result_id": result_id[i],
                        "statistic": statistic[i],
                        # the number when finite; otherwise the text as written (JSON has
                        # no Inf/NaN, and "< .001" stays a string)
                        "value": val if num is None or not math.isfinite(num) else num,
                        # the value as the output wrote it ("0.050", not 0.05)
                        "value_text": val,
                        "stato_label": stato_label[i],
                        "stato_iri": stato_iri[i],
                    }
                )
                rid = result_id[i] or ""
                key = rid[len(row_id) + 1 :] if rid.startswith(row_id + "_") else ""
                keys.append(key or "v")
            results.append(
                {
                    "result_id": row_id,
                    # Which ANALYSIS this result belongs to: results sharing a test_id
                    # are reported together in a paper (see _stat_test_id()).
                    "test_id": test_id[idx[0]],
                    "row_label": row_label[idx[0]],
                    "values": dict(zip(_make_unique(keys), entries, strict=True)),
                }
            )
        first = next(iter(by_row.values()))[0]
        analyses.append(
            {
                "analysis": analysis[first],
                "table_title": table_title[first],
                "results": results,
            }
        )
    return {
        "schema": "metacheck-statistical-output",
        "schema_version": "1.0",
        "paper_id": paper_id,
        "source_file": None if is_missing(source_file) else source_file,
        "source_format": source_format,
        "analyses": analyses,
    }


# ---------------------------------------------------------------------------
# stat_output_validate()
# ---------------------------------------------------------------------------


def _is_list(x: Any) -> bool:
    return isinstance(x, list | tuple | Mapping)


def _r_length(x: Any) -> int:
    if x is None:
        return 0
    if isinstance(x, _RNamedList):
        return len(x.pairs)
    if isinstance(x, list | tuple | Mapping):
        return len(x)
    return 1


def _elt(x: Any, key: str) -> tuple[bool, Any]:
    """``x$key`` for validation: ``(is_null, value)``.

    A ``None`` read from JSON is R's ``NULL``; in a document built in Python
    (e.g. by :func:`stat_output_json`) it stands for ``NA``, which is not
    ``NULL`` (R's ``list(analysis = NA_character_)``).
    """
    found, val = _field_found(x, key)
    if not found:
        return True, None
    if val is None:
        return isinstance(x, _RNamedList), None
    return False, val


def _sprintf_s(x: Any) -> str:
    """``sprintf("%s", x)`` of a scalar (``NA`` -> ``"NA"``)."""
    if isinstance(x, list | tuple | Mapping):
        vals = _r_values(x)
        x = vals[0] if vals else ""
    return _paste_chr(x)


def _parse_json_doc(doc: str | os.PathLike[str]) -> Any:
    """``jsonlite::fromJSON(if (file.exists(doc)) doc else <the JSON text doc>)``.

    A string that is not an existing file is parsed as JSON text, as
    metacheck intends; its ``textConnection()`` cannot be read by jsonlite
    ("can only read from a binary connection"), so every JSON string was
    reported as invalid JSON (UPSTREAM_ISSUES U136).
    """
    from metacheck.statout.stat_tables import _parse_json_text, _read_json

    if os.path.exists(doc):
        return _read_json(doc)
    if not isinstance(doc, str):
        raise ValueError(f"no such file: {os.fspath(doc)}")
    return _parse_json_text(doc)


def _invalid_json() -> dict[str, Any]:
    return {
        "valid": False,
        "issues": ["Input is not valid JSON."],
        "summary": {"n_errors": 1, "n_analyses": 0, "n_results": 0},
    }


def stat_output_validate(doc: Any) -> dict[str, Any]:
    """Validate a statistical-output document's native shape.

    Port of ``R/stat-output.R::stat_output_validate()``. *doc* is a document
    (as from :func:`stat_output_json`), a JSON string or a path to a JSON
    file (a file holding JSON ``null`` is reported as invalid JSON).
    Members are matched by their exact name (the first of duplicated names);
    a scalar where an object belongs raises, as in metacheck. Returns
    ``{"valid", "issues", "summary": {"n_errors", "n_analyses", "n_results"}}``.
    """
    if isinstance(doc, str | os.PathLike):
        try:
            parsed = _parse_json_doc(doc)
        except (ValueError, OSError, UnicodeDecodeError):
            return _invalid_json()
        if parsed is None:
            return _invalid_json()
        doc = parsed

    issues: list[str] = []
    required_top = [
        "schema",
        "schema_version",
        "paper_id",
        "source_file",
        "source_format",
        "analyses",
    ]
    names = set(_r_names(doc))
    missing_top = [k for k in required_top if k not in names]
    if missing_top:
        issues.append(
            f"Document missing top-level field{plural(len(missing_top))}: {', '.join(missing_top)}."
        )

    is_null, analyses = _elt(doc, "analyses")
    if is_null:
        analyses = []
    elif analyses is None:  # NA in a Python-built document
        issues.append("`analyses` must be a list.")
        raise _RError("$ operator is invalid for atomic vectors")
    if not _is_list(analyses):
        issues.append("`analyses` must be a list.")

    n_results = 0
    for a in _r_values(analyses):
        if _elt(a, "analysis")[0]:
            issues.append("An analysis entry is missing `analysis`.")
        is_null, results = _elt(a, "results")
        if is_null:
            results = []
        if not _is_list(results) or not _r_length(results):
            issues.append("An analysis entry has no `results`.")
            continue
        for r in _r_values(results):
            n_results += 1
            rid_null, rid = _elt(r, "result_id")
            if rid_null or (rid is not None and _sprintf_s(rid) == ""):
                issues.append("A result is missing `result_id`.")
            rid_s = "?" if rid_null else _sprintf_s(rid)
            is_null, values = _elt(r, "values")
            if is_null:
                values = []
            if not _is_list(values) or not _r_length(values):
                issues.append(f'Result "{rid_s}" has no `values`.')
                continue
            for vn in _r_names(values):
                entry = values.get(vn) if isinstance(values, Mapping) and vn != "" else None
                if _elt(entry, "value")[0]:
                    issues.append(f'Result "{rid_s}": value "{vn}" is missing `value`.')

    return {
        "valid": not issues,
        "issues": issues,
        "summary": {
            "n_errors": len(issues),
            "n_analyses": _r_length(analyses),
            "n_results": n_results,
        },
    }


# ---------------------------------------------------------------------------
# stat_output_write()
# ---------------------------------------------------------------------------


def _json_num(x: float) -> str:
    """jsonlite's ``digits = NA`` number format (``%.15g``)."""
    if math.isnan(x):
        return '"NaN"'
    if math.isinf(x):
        return '"Inf"' if x > 0 else '"-Inf"'
    return f"{x:.15g}"


def _json_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _to_json_pretty(x: Any, indent: int = 0) -> str:
    """``jsonlite::toJSON(x, auto_unbox = TRUE, pretty = TRUE, null = "null", digits = NA)``."""
    pad = "  " * indent
    inner = "  " * (indent + 1)
    if x is None or x is pd.NA:
        return "null"
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, int):
        return str(x)
    if isinstance(x, float):
        return '"NA"' if math.isnan(x) else _json_num(x)
    if isinstance(x, str):
        return _json_str(x)
    if isinstance(x, Mapping):
        if not x:
            return "{}"
        items = [
            f"{inner}{_json_str(str(k))}: {_to_json_pretty(v, indent + 1)}" for k, v in x.items()
        ]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(x, list | tuple):
        if not x:
            return "[]"
        if all(v is None or isinstance(v, str | int | float | bool) for v in x):
            return "[" + ", ".join(_to_json_pretty(v, indent) for v in x) + "]"
        items = [f"{inner}{_to_json_pretty(v, indent + 1)}" for v in x]
        return "[\n" + ",\n".join(items) + "\n" + pad + "]"
    return _json_str(str(x))


def _csv_field(x: Any, quote: bool) -> str:
    if is_missing(x):
        return ""
    if isinstance(x, bool):
        return "TRUE" if x else "FALSE"
    if not quote:
        return as_character(x) or ""
    s = str(x)
    return '"' + s.replace('"', '""') + '"'


def _write_csv(df: pd.DataFrame, path: Path) -> None:
    """``utils::write.csv(df, path, row.names = FALSE, na = "")``."""
    quoted = []
    for c in range(df.shape[1]):
        col = df.iloc[:, c]
        numeric = pd.api.types.is_numeric_dtype(col.dtype) and not pd.api.types.is_bool_dtype(
            col.dtype
        )
        is_bool = pd.api.types.is_bool_dtype(col.dtype)
        quoted.append(not (numeric or is_bool))
    lines = [",".join('"' + str(c).replace('"', '""') + '"' for c in df.columns)]
    cols = [df.iloc[:, c].tolist() for c in range(df.shape[1])]
    lines.extend(
        ",".join(_csv_field(cols[c][i], quoted[c]) for c in range(len(cols)))
        for i in range(len(df))
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def stat_output_write(
    stat_output: Sequence[Mapping[str, Any]] | None, root: str | os.PathLike[str]
) -> str | None:
    """Write extracted statistical output to ``<root>/statistical_output/``.

    Port of ``R/stat-output.R::stat_output_write()``: one combined
    ``results_long.csv`` (every element's ``long`` table stacked) and one
    ``<codename>.statistical_output.json`` per element with a ``json``
    document. Returns the folder path, or ``None`` when nothing is written.
    """
    from metacheck._r.frames import bind_rows

    if not stat_output:
        return None
    stat_output = _r_values(stat_output)
    longs = [
        s
        for s in stat_output
        if isinstance(field(s, "long"), pd.DataFrame) and len(field(s, "long")) > 0
    ]
    jsons = [s for s in stat_output if field(s, "json") is not None]
    if not longs and not jsons:
        return None

    out_dir = Path(root) / "statistical_output"
    out_dir.mkdir(parents=True, exist_ok=True)

    if longs:
        combined = bind_rows([field(s, "long") for s in longs])
        _write_csv(combined, out_dir / "results_long.csv")

    for s in jsons:
        file = field(s, "file")  # None: NULL -> "result"; NA -> "NA"
        base = (
            "NA"
            if is_missing(file) and file is not None
            else os.path.basename("result" if file is None else str(file))
        )
        fn = sub("[.][^.]+$", "", base)
        json_path = out_dir / f"{fn}.statistical_output.json"
        json_path.write_text(_to_json_pretty(field(s, "json")) + "\n", encoding="utf-8")

    return str(out_dir)
