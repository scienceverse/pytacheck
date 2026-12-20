"""data_check helpers, part 2: columns, codebooks and labels.

Port of ``R/data_check_helpers.R`` from ``data_col_type()`` through
``match_column_labels()`` (the section before ``data_check_scale_values()``):

* column typing and summary statistics -- :func:`data_col_type`,
  :func:`data_col_stats`;
* name / label normalisation -- :func:`normalize_varname`,
  :func:`normalize_label`;
* codebook parsing -- :func:`parse_codebook` (structured CSV/TSV/Excel/ODS,
  JSON, markdown pipe tables, haven / JASP / jamovi embedded labels, Qualtrics
  ``.qsf`` via :func:`parse_qsf`, and plain-text extraction of docx / pdf /
  rtf / odt for the LLM tier);
* value labels and missing-value schemes (DDI code lists serialised as JSON);
* OpenScales scale codes and reference-instrument lookups (``.osd_*``,
  ``.scale_*``);
* :func:`match_column_labels` -- attaching codebook definitions to data
  columns (rules only; the LLM tiers live in the codebook_check module).

The private helpers keep their R names with a leading underscore (``.x`` ->
``_x``); every one is importable from this module.
"""

from __future__ import annotations

import datetime as dt
import functools
import importlib
import json
import math
import re
from collections.abc import Sequence
from typing import Any, cast

import numpy as np
import pandas as pd

from metacheck._r.base import trimws
from metacheck._r.regex import grepl, gsub, regexec, regextract, sub
from metacheck._values import as_float
from metacheck.datacheck._columns_codebook import (
    _extract_json_codebook,
    _extract_markdown_codebook,
    _extract_rich_text,
    _extract_spreadsheet_codebook,
    _json_field,
    _json_value_labels,
    _pdf_codebook_lines,
    _strip_rtf,
    parse_codebook,
)
from metacheck.datacheck._columns_labels import (
    _cb_is_definition_line,
    _chr,
    _chr_vec,
    _decode_value_labels,
    _empty_codebook_vars,
    _encode_missing_values,
    _encode_value_labels,
    _extract_codebook_positional,
    _extract_haven_labels,
    _extract_structured_codebook,
    _find_codebook_cols,
    _find_coding_instruction_col,
    _find_missing_value_col,
    _find_question_col,
    _find_value_label_col,
    _haven_value_labels,
    _looks_like_freetext_labels,
    _looks_like_varnames,
    _looks_like_wording,
    _missing_from_value_labels,
    _na,
    _normalize_header,
    _parse_value_label_text,
    _stem_words,
    _tolower,
    _toupper,
    _vec,
    _vl_is_numeric,
    _vl_split_pairs,
    normalize_label,
    normalize_varname,
)
from metacheck.datacheck._columns_qsf import (
    _qsf_export_col,
    _qsf_option_display,
    _qsf_strip_html,
    _qsf_value_labels,
    parse_lss,
    parse_qsf,
)

__all__ = [
    "data_col_stats",
    "data_col_type",
    "match_column_labels",
    "normalize_label",
    "normalize_varname",
    "parse_codebook",
    "parse_lss",
    "parse_qsf",
]

# re-exported private helpers (R internals), importable from this module
_REEXPORTED = (
    _cb_is_definition_line, _decode_value_labels, _empty_codebook_vars, _encode_missing_values,
    _encode_value_labels, _extract_codebook_positional, _extract_haven_labels,
    _extract_json_codebook, _extract_markdown_codebook, _extract_rich_text,
    _extract_spreadsheet_codebook, _extract_structured_codebook, _find_codebook_cols,
    _find_coding_instruction_col, _find_missing_value_col, _find_question_col,
    _find_value_label_col, _haven_value_labels, _json_field, _json_value_labels,
    _looks_like_freetext_labels, _looks_like_varnames, _looks_like_wording,
    _missing_from_value_labels, _normalize_header, _parse_value_label_text,
    _pdf_codebook_lines, _qsf_export_col, _qsf_option_display, _qsf_strip_html,
    _qsf_value_labels, _stem_words, _strip_rtf, _vl_is_numeric, _vl_split_pairs,
)  # fmt: skip

#: R: .data_missing_sentinels -- conventional numeric codes that disguise
#: missingness (used by data_check_scale_values()).
_DATA_MISSING_SENTINELS: tuple[float, ...] = (
    97, 98, 99, 997, 998, 999, 9997, 9998, 9999, 99997, 99998, 99999,
    88, 888, 8888, 88888, 77, 777, 7777, 77777,
    999999, 888888, 777777, 99999999,
    -99, -999,
)  # fmt: skip

# -----------------------------------------------------------------------------
# Column typing
# -----------------------------------------------------------------------------

_ID_PAT = (
    "(?i)("
    "^(participant|subject|subj|respondent|pp|ppt|pid|sub)$"
    "|^id$"
    r"|[_\-\.](id|number|num|nr|no|code)$"
    "|^(subjectid|subjectnumber|responseid|recordid|participantid|"
    "subjectno|subjectnum|subjectcode|participantno|participantnum)$"
    r"|^sub[_\-]\d"
    r"|^(participant|subject|subj|pp|sub)[_\-]?\d+$"
    ")"
)


_NUMBER_TYPES = (int, float, np.integer, np.floating)


def _is_numeric_vector(values: Any) -> bool:
    """R ``is.numeric()`` of a column (integer / double, not logical / factor)."""
    if isinstance(values, pd.Series | pd.Index | np.ndarray):
        dtype = values.dtype
        if (
            isinstance(dtype, pd.CategoricalDtype)
            or pd.api.types.is_bool_dtype(dtype)
            or pd.api.types.is_complex_dtype(dtype)
        ):
            return False
        if pd.api.types.is_numeric_dtype(dtype):
            return True
        if not pd.api.types.is_object_dtype(dtype):
            return False  # string, datetime, ... columns
        vals = values.tolist()
    else:
        vals = _vec(values)
    seen = False
    for v in vals:
        if _na(v):
            continue
        if not isinstance(v, _NUMBER_TYPES) or isinstance(v, bool | np.bool_):
            return False
        seen = True
    # an all-NA vector is logical in R unless it holds a double NaN
    return seen or any(isinstance(v, float) for v in vals)


def _values_list(values: Any) -> list[Any]:
    """An R vector as a list with ``None`` for NA (a factor gives its labels)."""
    if isinstance(values, pd.Series) and isinstance(values.dtype, pd.CategoricalDtype):
        return [None if _na(v) else str(v) for v in values.astype(object).tolist()]
    if isinstance(values, np.ndarray):
        return [None if _na(v) else v for v in values.tolist()]
    return _vec(values)


def _double_array(values: Any) -> np.ndarray | None:
    """``as.double(values)`` (``NaN`` = NA) when *values* is an R numeric vector.

    ``None`` for anything ``is.numeric()`` rejects (character, logical, factor,
    dates, lists), which then takes the generic element-wise path.
    """
    if isinstance(values, pd.Series | pd.Index | np.ndarray):
        if values.ndim != 1:
            return None
        dtype = values.dtype
        if (
            isinstance(dtype, pd.CategoricalDtype)
            or pd.api.types.is_bool_dtype(dtype)
            or pd.api.types.is_complex_dtype(dtype)
        ):
            return None
        if pd.api.types.is_numeric_dtype(dtype):
            if isinstance(values, np.ndarray):
                return values.astype("float64")
            return values.to_numpy(dtype="float64", na_value=np.nan)
    if isinstance(values, list):
        kinds = set(map(type, values))
        if kinds <= _PLAIN_NUMBER_TYPES and kinds & {int, float}:
            return pd.Series(values, dtype="float64").to_numpy()
    if not _is_numeric_vector(values):
        return None
    return np.array([np.nan if _na(v) else float(v) for v in _values_list(values)], dtype="float64")


_PLAIN_NUMBER_TYPES = frozenset({int, float, type(None)})


def _unique_doubles(x: np.ndarray) -> np.ndarray:
    """R ``unique()`` of doubles without NA, in order of appearance (``-0`` is ``0``)."""
    return pd.unique(x + 0.0)


def _unique_key(v: Any) -> Any:
    if isinstance(v, bool | np.bool_):
        return ("lgl", bool(v))
    if isinstance(v, int | float | np.integer | np.floating):
        return float(v)
    return v


def _n_unique(vals: Sequence[Any]) -> int:
    if set(map(type, vals)) <= {str}:
        return len(set(vals))
    return len({_unique_key(v) for v in vals})


def _unique(vals: Sequence[Any]) -> list[Any]:
    if set(map(type, vals)) <= {str}:
        return list(dict.fromkeys(vals))
    seen: dict[Any, Any] = {}
    for v in vals:
        seen.setdefault(_unique_key(v), v)
    return list(seen.values())


_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _strptime_ymd(s: str, sep: str) -> bool:
    """Does R's ``strptime(s, "%Y<sep>%m<sep>%d")`` give a valid date?"""
    n = len(s)
    i = 0

    def number(lo: int, hi: int, width: int) -> int | None:
        nonlocal i
        while i < n and s[i] == " ":
            i += 1
        if i >= n or not ("0" <= s[i] <= "9"):
            return None
        val = 0
        k = 0
        while k < width and i < n and "0" <= s[i] <= "9":
            val = val * 10 + ord(s[i]) - 48
            i += 1
            k += 1
        return val if lo <= val <= hi else None

    y = number(0, 9999, 4)
    if y is None or i >= n or s[i] != sep:
        return False
    i += 1
    m = number(1, 12, 2)
    if m is None or i >= n or s[i] != sep:
        return False
    i += 1
    d = number(1, 31, 2)
    if d is None:
        return False
    leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    return d <= (29 if m == 2 and leap else _DAYS[m - 1])


def _r_is_date(s: str | None) -> bool:
    """``!is.na(as.Date(s))`` for one string (errors / warnings -> ``False``)."""
    if s is None:
        return False
    return _strptime_ymd(s, "-") or _strptime_ymd(s, "/")


@functools.cache
def _strtod_fns() -> tuple[Any, Any]:
    from metacheck.datacheck._files_strtod import _is_blank_string, _strtod

    return _strtod, _is_blank_string


def _as_numeric_str(s: str | None) -> float | None:
    """R ``as.numeric()`` of one string (``None`` for NA)."""
    if s is None:
        return None
    strtod, is_blank = _strtod_fns()
    b = s.encode("utf-8", "surrogateescape")
    try:
        if is_blank(b):
            return None
        x, end = strtod(b, False)
        if x is None or not is_blank(b[end:]):
            return None
    except ValueError:
        return None
    return x  # type: ignore[no-any-return]


def _as_numeric(x: Any) -> float | None:
    """R ``as.numeric()`` of one atomic value."""
    if _na(x):
        return None
    if isinstance(x, bool | np.bool_):
        return 1.0 if x else 0.0
    if isinstance(x, int | float | np.integer | np.floating):
        return float(x)
    return _as_numeric_str(_chr(x))


def _fix_name(col_name: Any) -> Any:
    """``iconv(col_name, "latin1", "UTF-8", sub = "")`` for an invalid-UTF-8 name."""
    if isinstance(col_name, bytes):
        try:
            return col_name.decode("utf-8")
        except UnicodeDecodeError:
            return col_name.decode("latin-1")
    if isinstance(col_name, str):
        try:
            col_name.encode("utf-8")
        except UnicodeEncodeError:
            return col_name.encode("utf-8", "surrogateescape").decode("latin-1")
    return col_name


def _r_classes(values: Any, col_class: Any = None) -> list[str]:
    """The R ``class()`` recorded for a column (``[]`` when unknown).

    *col_class* wins; otherwise a Series' own ``attrs["class"]``, else its
    frame's ``attrs["col_attrs"][name]["class"]`` (pandas copies a frame's
    ``attrs`` to the columns taken from it).
    """
    cls = col_class
    if cls is None:
        attrs = getattr(values, "attrs", None)
        if isinstance(attrs, dict):
            cls = attrs.get("class")
            ca = attrs.get("col_attrs")
            name = getattr(values, "name", None)
            if cls is None and isinstance(ca, dict) and name in ca:
                cls = (ca.get(name) or {}).get("class")
    if cls is None:
        return []
    return [cls] if isinstance(cls, str) else [str(c) for c in cls]


def _hms_character(secs: list[float | None]) -> list[str | None]:
    """``as.character()`` of an ``hms`` vector (``hms:::format_hms()``).

    ``[-]HH:MM:SS`` with the hours padded to a common width and, when any
    value has a fraction of a second, a common number of decimals (at most 6).
    """
    tps = 1_000_000  # hms' TICS_PER_SECOND
    parts: list[tuple[bool, int, int, int, float] | None] = []
    for v in secs:
        if v is None:
            parts.append(None)
            continue
        x = v * tps
        xr = round(x)
        a = abs(xr)
        tics = float(a % tps)
        if tics == 0 and xr != x:
            tics = 0.25  # fake_zero: a fraction that rounds away still shows decimals
        parts.append((xr < 0, a // (3600 * tps), a // (60 * tps) % 60, a // tps % 60, tics))
    present = [q for q in parts if q is not None]
    if not present:
        return [None] * len(secs)

    def decimals(t: float) -> int:  # nchar(format(t, digits = 7)) - 2
        txt = f"{float(f'{t / tps:.7g}'):.15f}".rstrip("0")
        return max(len(txt.split(".")[1]), 0) if "." in txt else 0

    digits = max(min(max(decimals(q[4]) for q in present), 6), 0)
    hours = [f"{q[1]:02d}" for q in present]
    width = max(len(h) for h in hours)
    out: list[str | None] = []
    for q in parts:
        if q is None:
            out.append(None)
            continue
        frac = f"{q[4] / tps:.{digits}f}"[1:] if digits else ""
        sign = "-" if q[0] else ""
        out.append(f"{sign}{f'{q[1]:02d}'.rjust(width)}:{q[2]:02d}:{q[3]:02d}{frac}")
    return out


def _classed_values(values: Any, col_class: Any = None) -> Any:
    """*values* as R sees them when its class makes ``is.numeric()`` ``FALSE``.

    ``hms``/``difftime`` (and ``Date``/``POSIXct`` kept as numbers) are not
    numeric in R, and ``as.character()`` gives ``"01:02:03"``, the plain
    number, or the date; such a column is returned as those strings (``None``
    for NA), which is how every rule after ``is.numeric()`` sees it. Other
    columns are returned unchanged.
    """
    classes = _r_classes(values, col_class)
    if not classes or not {"hms", "difftime", "Date", "POSIXct"} & set(classes):
        return values
    arr = _double_array(values)
    if arr is None:  # already dates / datetimes / text
        return values
    nums: list[float | None] = [None if math.isnan(v) else float(v) for v in arr.tolist()]
    if "hms" in classes:
        return _hms_character(nums)
    if "difftime" in classes:
        return [None if v is None else _chr(v) for v in nums]
    if "Date" in classes:
        import datetime as dt

        epoch = dt.date(1970, 1, 1)
        return [None if v is None else _chr(epoch + dt.timedelta(days=math.floor(v))) for v in nums]
    return [None if v is None else _chr(pd.Timestamp(v, unit="s")) for v in nums]


def data_col_type(col_name: Any, values: Any, col_class: Any = None) -> dict[str, Any]:
    """Classify a single data column by rule.

    Port of ``R/data_check_helpers.R::data_col_type()``. Rule order: all-NA ->
    empty; ID name pattern -> id; 1 unique -> constant; 2 unique -> binary;
    date-parseable -> date; long strings -> text; numeric -> continuous (or an
    ambiguous integer column); comma-decimal -> continuous variants.

    Returns a dict with ``col_type`` (``None`` when only the LLM could decide),
    ``ambiguous``, ``numeric_values`` (the numeric values for stats, or
    ``None``), ``n_coerced`` and ``is_numeric``. *col_class* is the column's R
    ``class()`` (by default read from the Series' ``attrs``): ``hms`` and
    ``difftime`` columns are not numeric in R and are typed from their text.
    """
    col_name = _fix_name(col_name)
    values = _classed_values(values, col_class)

    def out(col_type: str | None, ambiguous: bool = False, numeric_values: Any = None,
            n_coerced: int | None = None, is_numeric: bool = False) -> dict[str, Any]:  # fmt: skip
        return {"col_type": col_type, "ambiguous": ambiguous, "numeric_values": numeric_values,
                "n_coerced": n_coerced, "is_numeric": is_numeric}  # fmt: skip

    arr = _double_array(values)  # None unless is.numeric(values)
    vals: list[Any] = []
    x_nona: list[Any] = []
    all_str = False
    if arr is not None:
        x = arr[~np.isnan(arr)]
        n_nona = int(x.size)
        if n_nona == 0:
            return out("empty")
        uniq_d = _unique_doubles(x)
        n_unique = len(uniq_d)
        char_sample = [_chr(float(v)) for v in uniq_d[:20]]
    elif isinstance(values, pd.Series) and (
        isinstance(values.dtype, pd.BooleanDtype) or values.dtype == np.dtype(bool)
    ):
        na_mask = values.isna().to_numpy(dtype=bool)
        n_nona = int(len(values) - int(na_mask.sum()))
        if n_nona == 0:
            return out("empty")
        valid_b = values.to_numpy(dtype=bool, na_value=False)[~na_mask]
        first_b = bool(valid_b[0])
        has_both = bool(np.any(valid_b != first_b))
        n_unique = 2 if has_both else 1
        char_sample = (
            (["TRUE", "FALSE"] if first_b else ["FALSE", "TRUE"])
            if has_both
            else (["TRUE"] if first_b else ["FALSE"])
        )
        # Reconstruct vals/x_nona only if needed past the id/constant/binary checks (never for bool).
    elif isinstance(values, pd.Series) and isinstance(values.dtype, pd.StringDtype):
        vals = values.to_numpy(dtype=object, na_value=None).tolist()  # type: ignore[call-overload]
        x_nona = [v for v in vals if v is not None]
        n_nona = len(x_nona)
        if n_nona == 0:
            return out("empty")
        uniq = list(dict.fromkeys(x_nona))
        n_unique = len(uniq)
        char_sample = uniq[:20]
        all_str = True
    else:
        raw_vals = _values_list(values)
        # Fast path when every non-None cell is already an exact str or dt.date
        if all(type(v) is str or v is None for v in raw_vals):
            vals = raw_vals
            x_nona = [v for v in vals if v is not None]
            n_nona = len(x_nona)
            if n_nona == 0:
                return out("empty")
            uniq = list(dict.fromkeys(x_nona))
            n_unique = len(uniq)
            char_sample = uniq[:20]
            all_str = True
        elif all(type(v) is dt.date or v is None for v in raw_vals):
            vals = raw_vals
            x_nona = [v for v in vals if v is not None]
            n_nona = len(x_nona)
            if n_nona == 0:
                return out("empty")
            uniq = list(dict.fromkeys(x_nona))
            n_unique = len(uniq)
            char_sample = [v.isoformat() for v in uniq[:20]]
        else:
            vals = [None if _na(v) else v for v in raw_vals]
            x_nona = [v for v in vals if v is not None]
            n_nona = len(x_nona)
            if n_nona == 0:
                return out("empty")
            uniq = _unique(x_nona)
            n_unique = len(uniq)
            char_sample = [_chr(v) for v in uniq[:20]]
    name = _chr(col_name) if not isinstance(col_name, list | tuple) else _chr(col_name[0])
    # The words of a name are also separated by a space or by a capital letter
    # after a small letter or digit ("Response ID", "subjID", "workerId").
    if grepl(_ID_PAT, name, perl=True) or grepl(_ID_PAT, _id_name(name), perl=True):
        return out("id")
    if n_unique == 1:
        return out("constant")
    if n_unique == 2:
        return out("binary")
    # as.Date() reads only year-month-day and year/month/day: only values written
    # that way are asked
    n_date_ok = sum(_r_is_date(v) for v in char_sample if v is not None and _DATE_LIKE.match(v))
    if n_date_ok / len(char_sample) >= 0.70:
        return out("date")
    if arr is not None:
        # as.character() of a double has at most 22 characters, so the
        # median-nchar > 40 "text" rule can never fire for a numeric column.
        if bool(np.any(x != np.floor(x))) or n_unique > 20:
            return out("continuous", numeric_values=values)
        return out(None, ambiguous=True, numeric_values=values, is_numeric=True)
    strs: list[str] = x_nona if all_str else [_chr(v) for v in x_nona]  # type: ignore[misc]
    if float(np.median([len(s) for s in strs])) > 40:
        return out("text")
    # the values as numbers, worked out once for the whole column
    num_vec = _parse_comma_texts(
        vals if all_str else [None if v is None else _chr(v) for v in vals]
    )
    x_sub = [f for v, f in zip(vals, num_vec, strict=True) if v is not None]
    n_na_sub = sum(v is None or math.isnan(v) for v in x_sub)
    pct_ok = (n_nona - n_na_sub) / n_nona
    if pct_ok >= 0.80:
        col_type = "continuous_comma_decimal" if pct_ok >= 0.95 else "continuous_outliers_excluded"
        return out(
            col_type,
            numeric_values=[math.nan if v is None else v for v in num_vec],
            n_coerced=n_na_sub,
        )
    return out(None, ambiguous=True)


#: a value written as year-month-day or year/month/day (what as.Date() reads)
_DATE_LIKE = re.compile(r"^[ \t\r\n]*[0-9]{1,4}[-/][0-9]{1,2}[-/][0-9]{1,2}")
#: "1,200,000" and "3,400.50": commas that can only separate thousands
_GROUPED_RE = re.compile(r"^-?[0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?$")
_GROUPED_SURE_RE = re.compile(r",.*[,.]")


def _id_name(name: str | None) -> str | None:
    """A column name with its words joined by ``_`` where a space or a capital letter
    after a small letter or digit separates them (``"subjID"`` -> ``"subj_ID"``)."""
    if name is None:
        return None
    return re.sub(r"\s+", "_", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name.strip(" \t\r\n")))


def _parse_comma_texts(texts: Sequence[str | None]) -> list[float | None]:
    """Port of ``.parse_comma_numeric()`` for a column as text (``None`` = NA).

    ``as.numeric(gsub(",", ".", x))``, except that when one value of the column shows
    that its commas separate thousands (``"1,200,000"``, ``"3,400.50"``) the commas of
    every such grouped value are removed instead (``"12,500"`` is then 12500).
    """
    uniq = [s for s in dict.fromkeys(texts) if s is not None]
    grouped = {s for s in uniq if _GROUPED_RE.match(s)}
    thousands = any(_GROUPED_SURE_RE.search(s) for s in grouped)
    conv: dict[str, float | None] = {}
    for s in uniq:
        t = s.replace(",", "") if thousands and s in grouped else s
        conv[s] = _as_numeric_str(t.replace(",", "."))
    return [None if s is None else conv[s] for s in texts]


def _comma_numeric() -> Any:
    """``as.numeric(gsub(",", ".", s, fixed = TRUE))`` of one string, memoised per call site."""
    cache: dict[str, float | None] = {}

    def conv(s: str | None) -> float | None:
        if s is None:
            return None
        try:
            return cache[s]
        except KeyError:
            v = cache[s] = _as_numeric_str(s.replace(",", "."))
            return v

    return conv


# -----------------------------------------------------------------------------
# Column statistics
# -----------------------------------------------------------------------------

_STAT_COLS = ("mean", "sd", "se", "median", "min", "max", "range", "p25", "p75", "iqr",
              "skewness", "kurtosis")  # fmt: skip


def _stats_row(n: Any, n_missing: Any, n_unique: Any, **stats: float) -> dict[str, Any]:
    """One ``data_col_stats()`` row: the counts, then every statistic (NaN when absent)."""
    return {
        "n": n,
        "n_missing": n_missing,
        "n_unique": n_unique,
        **{k: stats.get(k, math.nan) for k in _STAT_COLS},
    }


def _stats_frame(rows: Sequence[dict[str, Any]]) -> pd.DataFrame:
    """The ``data_col_stats()`` rows *rows* as one frame (``Int64`` counts, double statistics)."""
    data: dict[str, pd.Series] = {
        k: pd.Series([r[k] for r in rows], dtype="Int64") for k in ("n", "n_missing", "n_unique")
    }
    for k in _STAT_COLS:
        data[k] = pd.Series([r[k] for r in rows], dtype="float64")
    for k in ("whole", "all_different", "equal_counts"):
        data[k] = pd.Series([r.get(k) for r in rows], dtype="boolean")
    data["mode"] = pd.Series([r.get("mode") for r in rows], dtype="string")
    data["mode_n"] = pd.Series([r.get("mode_n") for r in rows], dtype="Int64")
    for k in ("value_counts", "ordered_text"):
        data[k] = pd.Series([r.get(k) for r in rows], dtype="string")
    return pd.DataFrame(data)


_LD = np.longdouble  # R's LDOUBLE accumulator (80-bit extended on x86-64)


def _ld_sum(x: np.ndarray) -> Any:
    """A sequential (left-to-right) sum in long double, as R's C loops accumulate."""
    if x.size == 0:
        return _LD(0)
    return np.cumsum(x, dtype=_LD)[-1]


def _r_mean(x: np.ndarray) -> float:
    """R's ``mean()`` of a double vector without NA (``summary.c``).

    A long-double sum divided by n, then (when finite) a long-double
    correction pass ``s += sum(x - s) / n``.
    """
    n = x.size
    with np.errstate(all="ignore"):
        s = _ld_sum(x) / n
        if np.isfinite(np.float64(s)):
            s = s + _ld_sum(x.astype(_LD) - s) / n
        return float(np.float64(s))


def _r_var(x: np.ndarray, *, mean: float | None = None) -> float:
    """``stats::var(x)`` of a double vector without NA (``cov.c``, n > 1).

    The mean as ``mean()`` computes it, then the long-double sum of the
    long-double squared deviations, divided by ``n - 1``.
    """
    xm = _LD(_r_mean(x) if mean is None else mean)
    with np.errstate(all="ignore"):
        d = x.astype(_LD) - xm
        return float(np.float64(_ld_sum(d * d) / (x.size - 1)))


def _r_pow(x: Any, y: int) -> Any:
    """R's ``x^y`` for doubles (``R_pow()``: ``powl`` / integer multiply rounded to double)."""
    with np.errstate(all="ignore"):
        x_ld = np.asarray(x, dtype="float64").astype(_LD)
        if y == 2:
            return (x_ld * x_ld).astype("float64")
        if y == 3:
            return (x_ld * x_ld * x_ld).astype("float64")
        if y == 4:
            x2 = x_ld * x_ld
            return (x2 * x2).astype("float64")
        return np.power(x_ld, y).astype("float64")


def _r_quantile7(x: np.ndarray, prob: float) -> float:
    """``stats::quantile(x, prob, type = 7)`` of a *sorted* (or partitioned) vector without NA."""
    n = x.size
    index = 1 + max(n - 1, 0) * prob
    lo = math.floor(index)
    hi = math.ceil(index)
    qs = float(x[lo - 1])
    xhi = float(x[hi - 1])
    if index > lo and xhi != qs:
        h = index - lo
        qs = (1 - h) * qs + h * xhi
    return qs


def _r_median(xs: np.ndarray) -> float:
    """``stats::median()`` of a *sorted* vector without NA (even n: ``mean()`` of the middle two)."""
    n = xs.size
    half = (n + 1) // 2
    if n % 2 == 1:
        return float(xs[half - 1])
    return _r_mean(xs[half - 1 : half + 1])


def _numeric_summary(x: np.ndarray) -> dict[str, float]:
    """The statistics of ``data_col_stats()`` for a non-empty double vector without NA."""
    n = x.size
    if n <= 256:
        xs = np.sort(x)
    else:
        # Only min, max, p25, median and p75 positions are read: O(n) partition
        # puts the exact same values at every queried index as a full sort.
        idx25 = 1 + (n - 1) * 0.25
        idx75 = 1 + (n - 1) * 0.75
        half = (n + 1) // 2
        kth_set = {
            0,
            n - 1,
            math.floor(idx25) - 1,
            math.ceil(idx25) - 1,
            half - 1,
            math.floor(idx75) - 1,
            math.ceil(idx75) - 1,
        }
        if n % 2 == 0:
            kth_set.add(half)
        xs = np.partition(x, sorted(kth_set))
    mn = _r_mean(x)
    s = math.sqrt(_r_var(x, mean=mn)) if n > 1 else math.nan
    p25 = _r_quantile7(xs, 0.25)
    p75 = _r_quantile7(xs, 0.75)
    with np.errstate(all="ignore"):
        d = x - mn
        stats: dict[str, float] = {
            "mean": mn,
            "sd": s,
            "se": s / math.sqrt(n) if not math.isnan(s) else math.nan,
            "median": _r_median(xs),
            "min": float(xs[0]),
            "max": float(xs[-1]),
            "range": float(np.float64(xs[-1]) - np.float64(xs[0])),
            "p25": p25,
            "p75": p75,
            "iqr": float(np.float64(p75) - np.float64(p25)),
            "skewness": math.nan,
            "kurtosis": math.nan,
        }
        if n > 2 and not math.isnan(s) and s > 0:
            d_ld = d.astype(_LD)
            d2 = d_ld * d_ld
            s_ld = _LD(s)
            s2 = s_ld * s_ld
            stats["skewness"] = float(
                np.float64(_r_mean((d2 * d_ld).astype("float64")))
                / np.float64((s2 * s_ld).astype("float64"))
            )
            if n > 3:
                stats["kurtosis"] = float(
                    np.float64(_r_mean((d2 * d2).astype("float64")))
                    / np.float64((s2 * s2).astype("float64"))
                    - 3
                )
    return stats


_ATOMIC_EXACT = frozenset((str, int, float, bool, dt.date, dt.datetime, type(None)))


def _is_non_atomic(x: Any) -> bool:
    if isinstance(x, pd.DataFrame):
        return True
    if isinstance(x, np.ndarray):
        return x.ndim > 1
    if isinstance(x, pd.Series):
        if x.dtype != np.dtype(object):
            return False
        for v in x.tolist():
            if type(v) in _ATOMIC_EXACT:
                continue
            if isinstance(v, list | tuple | dict | np.ndarray | pd.DataFrame):
                return True
        return False
    if isinstance(x, list | tuple):
        return any(
            type(v) not in _ATOMIC_EXACT
            and isinstance(v, list | tuple | dict | np.ndarray | pd.DataFrame)
            for v in x
        )
    return isinstance(x, dict)


def _numeric_values(x: Any) -> list[float | None]:
    """``as.numeric(x)`` of a vector (factor -> codes, strings parsed)."""
    if isinstance(x, pd.Series) and isinstance(x.dtype, pd.CategoricalDtype):
        return [None if c < 0 else float(c + 1) for c in x.cat.codes.tolist()]
    return [_as_numeric(v) for v in _vec(x)]


#: R: .value_counts_max / .value_counts_nchar
_VALUE_COUNTS_MAX = 20
_VALUE_COUNTS_NCHAR = 40

#: R: .ordered_neutral_re / .ordered_series_re
_ORDERED_NEUTRAL_RE = (
    "^(neutral|neither.*|undecided|prefer not to (say|answer)|don.?t know|"
    "do not know|not sure|unsure|n/?a|none|unknown|other|not applicable|"
    "no answer|)$"
)
_ORDERED_SERIES_RE = (
    r"\b(agree|disagree)\b",
    r"\b(never|rarely|seldom|sometimes|occasionally|often|frequently|usually|always"
    r"|most of the time|every day|daily|weekly|monthly|yearly|once|twice"
    r"|every time|each time|all the time|hardly ever|half the time|most times"
    r"|some of the time|none of the time|constantly|regularly)\b",
    r"\b(not at all|a little|slightly|somewhat|moderately|quite a bit|very much|extremely"
    r"|a lot|completely)\b",
    r"\b(satisfied|dissatisfied)\b",
    r"\b(likely|unlikely)\b",
    r"^(very )?(poor|fair|good|bad|excellent)$",
    r"^(very )?(low|medium|moderate|high)$",
)

#: R: .ordered_word_rank -- place of each answer word on its scale, from low to high
_ORDERED_WORD_RANK: dict[str, float] = {
    # frequency
    "never": 0.0,
    "none of the time": 0.0,
    "almost never": 1.0,
    "hardly ever": 1.0,
    "rarely": 1.0,
    "seldom": 1.0,
    "occasionally": 2.0,
    "sometimes": 2.0,
    "some of the time": 2.0,
    "half the time": 3.0,
    "often": 4.0,
    "frequently": 4.0,
    "regularly": 4.0,
    "usually": 5.0,
    "most of the time": 5.0,
    "most times": 5.0,
    "almost always": 6.0,
    "always": 7.0,
    "every time": 7.0,
    "each time": 7.0,
    "all the time": 7.0,
    "constantly": 7.0,
    # intensity
    "not at all": 0.0,
    "a little": 1.0,
    "a little bit": 1.0,
    "slightly": 1.0,
    "somewhat": 2.0,
    "moderately": 2.0,
    "quite a bit": 3.0,
    "a lot": 3.0,
    "very much": 4.0,
    "extremely": 4.0,
    "completely": 4.0,
    # quality and amount
    "very poor": 0.0,
    "very bad": 0.0,
    "poor": 1.0,
    "bad": 1.0,
    "fair": 2.0,
    "good": 3.0,
    "very good": 4.0,
    "excellent": 5.0,
    "very low": 0.0,
    "low": 1.0,
    "medium": 2.0,
    "moderate": 2.0,
    "high": 3.0,
    "very high": 4.0,
}

_BI_ORDERED_RE = (
    r"^(strongly |completely |totally |very |extremely )?"
    r"(somewhat |slightly |mildly |moderately |mostly |partly |a little )?"
    r"(agree|disagree|satisfied|dissatisfied|likely|unlikely)$"
)
_NEG_ORDERED_RE = r"^not (at all )?(agree|satisfied|likely|concerned|happy|important)$"


def _col_ordered_rank(u: Sequence[str | None], kind: str | None) -> list[float] | None:
    """Rank the distinct values of an ordered text column from low to high.

    Port of ``R/data-columns.R::.col_ordered_rank()``: returns one number per value
    (``math.inf`` for neutral/after-scale answers), or ``None`` when any value cannot
    be placed or two values share the same rank.
    """
    try:
        v = [
            sub(r"[.!]+$", "", sub(r"^[-0-9]+[.):]?\s+", "", s)).strip(" \t\r\n")
            for s in (
                gsub('^"|"$', "", (t or "").strip(" \t\r\n")).strip(" \t\r\n").lower() for t in u
            )
        ]
        neutral = [bool(grepl(_ORDERED_NEUTRAL_RE, s, perl=True)) for s in v]
        rank: list[float | None] = [None] * len(v)
        if kind == "ranges of numbers":
            num_re = r"\d[\d,]*(\.\d+)?"
            extracted = regextract(num_re, v, perl=True)
            for i, s in enumerate(v):
                hit = extracted[i]
                if hit is None:
                    continue
                val = as_float(hit.replace(",", ""))
                if val is None or math.isnan(val):
                    continue
                below = bool(
                    grepl(r"^(<|under|below|less than|fewer than|up to|unter|weniger als)", s)
                )
                above = bool(
                    grepl(r"^(>|over|above|more than|mehr als)|\+|or (more|older|above|over)", s)
                )
                rank[i] = val - 0.5 * below + 0.5 * above
        elif kind == "ordered answer words":
            is_bi = [False] * len(v)
            for i, s in enumerate(v):
                m = regexec(_BI_ORDERED_RE, s)
                if len(m) == 4:
                    is_bi[i] = True
                    pos = m[3] in ("agree", "satisfied", "likely")
                    step = 3.0 if m[1] else (1.0 if m[2] else 2.0)
                    rank[i] = 3.0 + step if pos else 3.0 - step
            # "not at all satisfied", "not likely": the low end of the scale
            for i, s in enumerate(v):
                if rank[i] is None:
                    m = regexec(_NEG_ORDERED_RE, s)
                    if len(m) == 3:
                        rank[i] = 0.0 if m[1] else 1.0
            if any(is_bi):
                for i, s in enumerate(v):
                    if grepl(r"^(neutral|neither.*|undecided)$", s):
                        rank[i] = 3.0
            for i, s in enumerate(v):
                if rank[i] is None and not neutral[i]:
                    rank[i] = _ORDERED_WORD_RANK.get(s)
            # "No, never", "Yes, always": the answer after the yes or no
            for i, s in enumerate(v):
                if rank[i] is None and not neutral[i]:
                    rank[i] = _ORDERED_WORD_RANK.get(sub(r"^(no|yes),?\s+", "", s))
        else:
            return None
        for i in range(len(v)):
            if rank[i] is None and neutral[i]:
                rank[i] = math.inf
        if any(r is None for r in rank):
            return None
        out = [float(r) for r in rank if r is not None]
        placed = [r for r in out if math.isfinite(r)]
        if len(placed) < 3 or len(set(placed)) != len(placed):
            return None
        return out
    except Exception:
        return None


# a number, with a currency sign before it or a unit after it
_ORD_NUM = r"[^\s\w.,<>=+-]?\s?\d[\d,.]*\s?[%k]?"
_ORD_TWO_RE = r"^\D{0,3}(" + _ORD_NUM + r")\s?(-|\p{Pd}|to|bis)\s?\D{0,3}(" + _ORD_NUM + ")"
_ORD_RANGE_RE = (
    "^(" + _ORD_NUM + r"\s?(-|\p{Pd}|to|bis)\s?" + _ORD_NUM
    + "|" + _ORD_NUM + r"\s?\+"
    + r"|(<|>|<=|>=|under|over|below|above|less than|more than|fewer than|"
    + r"at least|up to|unter|mehr als|weniger als)\s?" + _ORD_NUM
    + "|" + _ORD_NUM + r"\s?(or|and|oder|und)\s?(more|less|older|younger|above|"
    + "below|over|under|mehr|weniger)"
    + r")(\s?[a-z.]+){0,3}$"
)  # fmt: skip
_ORD_PLAIN_RE = "^" + _ORD_NUM + r"(\s?[a-z.]+){0,2}$"


def _col_ordered_text(u: Sequence[str | None]) -> str | None:
    """Are the distinct text values of a column ordered answers?

    Port of ``.col_ordered_text()``: ``"ranges of numbers"`` (``"18-29"``, ``"65+"``),
    ``"ordered answer words"`` (one series of English answers, such as "strongly
    disagree" to "strongly agree") or ``None``. Neutral answers ("other", "n/a")
    are left out; at least three values must remain.
    """
    v = [s.strip(" \t\r\n") for s in (gsub('^"|"$', "", (t or "").strip(" \t\r\n")) for t in u)]
    v = [s.lower() for s in v]
    v = [s for s in v if not grepl(_ORDERED_NEUTRAL_RE, s, perl=True)]
    if len(v) < 3:
        return None
    is_range = [bool(grepl(_ORD_RANGE_RE, s, perl=True)) for s in v]
    plain = [bool(grepl(_ORD_PLAIN_RE, s, perl=True)) for s in v]
    # the ranges of a scale do not overlap ("18-25", "26-35"); codes written as
    # two numbers do ("1545-7885" and "1549-1676", ISSNs, were taken for ranges)
    two = [m for m in (regexec(_ORD_TWO_RE, s, perl=True) for s in v) if len(m) >= 4]
    if two:
        lo_vals = [as_float(re.sub(r"[^0-9.]", "", m[1])) for m in two]
        hi_vals = [as_float(re.sub(r"[^0-9.]", "", m[-1])) for m in two]
        if any(x is None or math.isnan(x) for x in lo_vals) or any(
            x is None or math.isnan(x) for x in hi_vals
        ):
            is_range = [False] * len(v)
        else:
            lo_f = [float(x) for x in lo_vals if x is not None]
            hi_f = [float(x) for x in hi_vals if x is not None]
            order = sorted(range(len(lo_f)), key=lambda i: lo_f[i])
            if any(hi_f[i] < lo_f[i] for i in range(len(lo_f))) or (
                len(order) > 1
                and any(hi_f[order[i]] > lo_f[order[i + 1]] for i in range(len(order) - 1))
            ):
                is_range = [False] * len(v)
    if sum(is_range) >= 2 and all(r or p for r, p in zip(is_range, plain, strict=True)):
        return "ranges of numbers"
    # (a number before the answer, "1. Agree", is not part of the answer)
    w = [sub(r"^[-0-9]+[.):]?\s+", "", s) for s in v]
    w = [s for s in w if not grepl(_ORDERED_NEUTRAL_RE, s, perl=True)]
    if len(w) < 3:
        return None
    for rx in _ORDERED_SERIES_RE:
        if all(grepl(rx, s, perl=True) for s in w):
            return "ordered answer words"
    return None


def _plain_number(x: Any) -> bool:
    """R ``.plain_number()``: a column of numbers without a class of its own."""
    return _double_array(x) is not None and not _r_classes(x)


_NO_FACTS: dict[str, Any] = {
    "whole": None,
    "all_different": None,
    "equal_counts": None,
    "mode": None,
    "mode_n": None,
    "value_counts": None,
    "ordered_text": None,
}


def _col_value_facts(x_raw: Any, counts: bool = True, x_for_stats: Any = None) -> dict[str, Any]:
    """What can be said of a column's values without interpreting them.

    Port of ``.col_value_facts()``: ``whole`` (every number is whole; ``None``
    without numbers), ``all_different``, ``equal_counts``, the ``mode`` and
    ``mode_n``, and ``value_counts`` (each value with its frequency, as JSON: numbers
    in ascending order, other values from the most to the least frequent) for a
    column of at most 20 distinct values; ``ordered_text`` (see
    :func:`_col_ordered_text`). The values of a column with *counts* ``False``, of
    one in which every value differs and of free text are not copied.
    """
    out = dict(_NO_FACTS)
    if x_raw is None or _is_non_atomic(x_raw):
        return out
    plain = _plain_number(x_raw)
    if plain:
        arr = cast(np.ndarray, _double_array(x_raw))
        vals = arr[~np.isnan(arr)] + 0.0
        if vals.size == 0:
            return out
        codes, uniq = pd.factorize(vals)
        u_text: list[str] | None = None
        num = vals[np.isfinite(vals)]
    else:
        texts = [s for s in _texts_of(x_raw) if s is not None]
        if not texts:
            return out
        codes, uniq = pd.factorize(np.array(texts, dtype=object))
        u_text = [str(s) for s in uniq]
        if x_for_stats is None:
            num = np.array([], dtype="float64")
        else:
            nv = np.array(
                [math.nan if v is None else v for v in _numeric_values(x_for_stats)],
                dtype="float64",
            )
            num = nv[np.isfinite(nv)]
    n = len(codes)
    k = len(uniq)
    cnt = np.bincount(codes, minlength=k)
    out["whole"] = bool(np.all(num == np.floor(num))) if num.size else None
    out["all_different"] = k == n and n > 1
    out["equal_counts"] = bool(k > 1 and cnt[0] > 1 and np.all(cnt == cnt[0]))
    if not counts or out["all_different"]:
        return out
    if not plain:
        lens = sorted(len(s) for s in np.asarray(texts, dtype=object))
        if float(np.median(lens)) > _VALUE_COUNTS_NCHAR:
            return out
    top = int(np.argmax(cnt))
    if k > _VALUE_COUNTS_MAX:
        mode_s = u_text[top] if u_text is not None else _double_texts_of([uniq[top]])[0]
        out["mode"] = mode_s[:_VALUE_COUNTS_NCHAR]
        out["mode_n"] = int(cnt[top])
        return out
    u_txt = u_text if u_text is not None else _double_texts_of(uniq)
    out["mode"] = u_txt[top][:_VALUE_COUNTS_NCHAR]
    out["mode_n"] = int(cnt[top])
    if not plain and k >= 3:
        out["ordered_text"] = _col_ordered_text(u_txt)
    # numbers in ascending order, ordered answers in the order of their scale
    # (from "never" to "every time"), other values from the most to the least
    # frequent; neutral answers after the scale, by frequency
    rank = (
        _col_ordered_rank(u_txt, out["ordered_text"]) if out["ordered_text"] is not None else None
    )
    if num.size == n and k > 1:
        keys = list(uniq.astype("float64")) if plain else _parse_comma_texts(u_txt)
        ord_ = sorted(range(k), key=lambda i: (keys[i] is None or keys[i] != keys[i], keys[i] or 0))
    elif rank is not None:
        ord_ = sorted(range(k), key=lambda i: (rank[i], -cnt[i]))
    else:
        ord_ = sorted(range(k), key=lambda i: -cnt[i])
    agg: dict[str, int] = {}
    for i in ord_:
        key = u_txt[i][:_VALUE_COUNTS_NCHAR] or "(blank)"
        agg[key] = agg.get(key, 0) + int(cnt[i])
    out["value_counts"] = json.dumps(agg, ensure_ascii=False, separators=(",", ":"))
    return out


def _texts_of(x: Any) -> list[str | None]:
    """``as.character(x)`` of a column (``None`` = NA)."""
    from metacheck.datacheck._kinds import as_text

    return as_text(x if not isinstance(x, list | tuple) else pd.Series(list(x), dtype=object))


def _double_texts_of(u: Any) -> list[str]:
    from metacheck.datacheck._kinds import as_text

    return [s or "" for s in as_text(pd.Series(np.asarray(u, dtype="float64")))]


def data_col_stats(x_for_stats: Any, x_raw: Any, counts: bool = True) -> pd.DataFrame:
    """Summary statistics for a column.

    Port of ``R/data_check_helpers.R::data_col_stats()``: a one-row data frame
    of ``n``, ``n_missing``, ``n_unique``, mean, sd (n - 1), se, median,
    min / max / range, the type-7 quartiles, IQR, skewness and excess kurtosis
    (only when *x_for_stats* holds numbers), then the facts about the values of
    *x_raw*: ``whole``, ``all_different``, ``equal_counts``, ``mode``, ``mode_n``,
    ``value_counts`` (JSON, at most 20 distinct values) and ``ordered_text``.
    *counts* ``False`` (an identifier, free text) keeps the values out of it.
    A nested (data-frame / matrix / list) column gets counts only. The
    arithmetic follows R's (long-double accumulation, ``powl``), so the
    statistics agree with R to the last bit on the same platform.
    """
    return _stats_frame([_col_stats(x_for_stats, x_raw, counts)])


def _col_stats(x_for_stats: Any, x_raw: Any, counts: bool = True) -> dict[str, Any]:
    """:func:`data_col_stats` as a dict (one row); :func:`_stats_frame` stacks them."""
    row = _col_numbers(x_for_stats, x_raw)
    row.update(_col_value_facts(x_raw, counts, x_for_stats))
    return row


def _col_numbers(x_for_stats: Any, x_raw: Any) -> dict[str, Any]:
    """The counts and numeric statistics of :func:`data_col_stats` (R: ``.data_col_numbers()``)."""
    if _is_non_atomic(x_raw):
        n_val = x_raw.shape[0] if isinstance(x_raw, np.ndarray) else len(x_raw)
        return _stats_row(n_val, 0, None)
    raw_arr = _double_array(x_raw)
    if raw_arr is not None:
        raw_na = np.isnan(raw_arr)
        n_raw, n_raw_na = int(raw_arr.size), int(raw_na.sum())
        n_unique_val = len(_unique_doubles(raw_arr[~raw_na]))
    elif isinstance(x_raw, pd.Series) and (
        isinstance(x_raw.dtype, pd.BooleanDtype) or x_raw.dtype == np.dtype(bool)
    ):
        na_mask = x_raw.isna().to_numpy(dtype=bool)
        n_raw = len(x_raw)
        n_raw_na = int(na_mask.sum())
        if n_raw == n_raw_na:
            n_unique_val = 0
        else:
            valid_b = x_raw.to_numpy(dtype=bool, na_value=False)[~na_mask]
            n_unique_val = 2 if bool(np.any(valid_b != valid_b[0])) else 1
    elif isinstance(x_raw, pd.Series) and isinstance(x_raw.dtype, pd.StringDtype):
        n_raw = len(x_raw)
        n_raw_na = int(x_raw.isna().sum())
        n_unique_val = int(x_raw.nunique(dropna=True))
    else:
        raw = _values_list(x_raw)
        if all(type(v) is str or v is None for v in raw) or all(
            type(v) is dt.date or v is None for v in raw
        ):
            n_raw = len(raw)
            non_na = [v for v in raw if v is not None]
            n_raw_na = n_raw - len(non_na)
            n_unique_val = len(set(non_na))
        else:
            nas = [_na(v) for v in raw]
            n_raw, n_raw_na = len(raw), sum(nas)
            n_unique_val = _n_unique([v for v, m in zip(raw, nas, strict=True) if not m])
    if x_for_stats is None:
        return _stats_row(n_raw - n_raw_na, n_raw_na, n_unique_val)
    xs_arr = _double_array(x_for_stats)
    if xs_arr is not None:
        miss = np.isnan(xs_arr)
        n_miss = int(miss.sum())
        x = xs_arr[~miss]
    else:
        nums = _numeric_values(x_for_stats)
        x = np.array([v for v in nums if v is not None and not math.isnan(v)], dtype="float64")
        n_miss = sum(_na(v) for v in _values_list(x_for_stats))
    n = int(x.size)
    if n == 0:
        return _stats_row(0, n_miss, n_unique_val)
    return _stats_row(n, n_miss, n_unique_val, **_numeric_summary(x))


# -----------------------------------------------------------------------------
# OpenScales codes and reference instruments
# -----------------------------------------------------------------------------


def _osd_slug(name: Any = None, prefix: Any = None, max_chars: int = 60) -> str | None:
    """Port of ``.osd_slug()``: a lowercase, underscore-joined slug (file name + code)."""
    if name is not None and not _na(name) and _chr(name) != "":
        x = name
    else:
        x = "" if prefix is None else prefix
    s = _chr(x)
    if s is None:  # R: nchar(NA) > max_chars inside if()
        raise ValueError("missing value where TRUE/FALSE needed")
    s = _tolower(gsub("[^A-Za-z0-9]+", "_", s))
    s = gsub("^_+|_+$", "", s)
    if s == "":
        return "scale"
    if len(s) > max_chars:
        trunc = s[:max_chars]
        at = _first_pos("_[^_]*$", trunc)
        if at > 1:
            trunc = trunc[: at - 1]
        s = gsub("_+$", "", trunc)
    return "scale" if s == "" else s


def _first_pos(pattern: str, s: str) -> int:
    """1-based start of R ``regexpr(pattern, s)`` (``-1`` when no match)."""
    from metacheck._r.regex import gregexpr_all

    spans = gregexpr_all(pattern, s)
    return spans[0][0] if spans else -1


def _osd_safe_code(x: Any, max_chars: int = 40) -> str | None:
    """Port of ``.osd_safe_code()``: an OSD-valid code (A-Z, 0-9 and hyphens)."""
    s = _chr("" if x is None else x)
    if s is None:  # R: nchar(NA) > max_chars inside if()
        raise ValueError("missing value where TRUE/FALSE needed")
    s = _toupper(gsub("[^A-Za-z0-9]+", "-", s))
    s = gsub("^-+|-+$", "", s)
    if s == "":
        return "SCALE"
    if len(s) > max_chars:
        trunc = s[:max_chars]
        at = _first_pos("-[^-]*$", trunc)
        if at > 1:
            trunc = trunc[: at - 1]
        s = gsub("-+$", "", trunc)
    return "SCALE" if s == "" else s


_PROVENANCE = {
    "dictionary": "Matched a known instrument in metacheck's scale dictionary (OpenScales-derived or curated).",
    "topic": "Named after what the paper says the items measure (a topic, such as a construct or a condition), NOT a recognised instrument: the name has no word for a kind of instrument and is not in metacheck's lists.",
    "self_generated": "This label was GENERATED BY metacheck from the item wording. It is NOT a recognised named instrument, only metacheck's inference of what the items measure.",
    "column_names": "Named from the words its column names begin with: what the items measure, NOT a recognised instrument, and not checked against the paper.",
    "unnamed_block": "A set of columns detected in the data as the items of one scale, but NOT named: neither a known instrument nor a construct metacheck could infer from the available text. Recorded for its structure (items + response scale) only.",
    "manuscript": "A named instrument identified from the manuscript text but not present in the OpenScales registry.",
}  # fmt: skip


def _dict_rows(dict_: Any, scale: Any) -> list[int]:
    """``which(.scale_name_keys_of(dict$name) == .scale_name_key(scale))`` (0-based)."""
    if dict_ is None or _na(scale):
        return []
    from metacheck.datacheck.scale_names import _scale_name_key, _scale_name_keys_of

    names = _chr_vec(dict_["name"]) if "name" in dict_ else []
    if not names:
        return []
    target = _scale_name_key(_chr(scale))
    if target is None:
        return []
    keys = _scale_name_keys_of(names)
    return [i for i, k in enumerate(keys) if k is not None and k == target]


def _osd_code_and_provenance(scale: Any, prefix: Any, scale_source: Any, dict: Any) -> Any:
    """Port of ``.osd_code_and_provenance()``: OSD code, reference code and provenance.

    *dict* is the scale dictionary (a data frame with ``name`` and ``code``).
    Returns ``{"code", "ref_code", "source", "provenance"}``.
    """
    src = "" if scale_source is None else scale_source
    in_dict = False
    if not _na(scale) and _chr(scale) != "":
        in_dict = bool(_dict_rows(dict, scale))
    code = _osd_slug(name=scale, prefix=prefix)
    ref_code = _scale_ref_code(scale, dict)
    if in_dict:
        source = "dictionary"
    elif src == "topic":
        source, ref_code = "topic", None
    elif src == "self_generated":
        source, ref_code = "self_generated", None
    elif src == "column_names":
        source, ref_code = "column_names", None
    elif src == "unnamed_block" or _na(scale) or _chr(scale) == "":
        source, ref_code = "unnamed_block", None
    else:
        source = "manuscript"
    return {"code": code, "ref_code": ref_code, "source": source, "provenance": _PROVENANCE[source]}


@functools.cache
def _scale_ref_data() -> dict[str, Any]:
    """Port of ``.scale_ref_data()``: the OpenScales item-level reference datasets."""

    def get_ds(nm: str) -> Any:
        try:
            mod = importlib.import_module("metacheck.datacheck.scale_items")
        except ImportError:  # pragma: no cover
            return None
        obj = getattr(mod, nm, None)
        return obj() if callable(obj) else obj

    return {
        "meta": get_ds("scale_meta"),
        "items": get_ds("scale_items"),
        "scoring": get_ds("scale_scoring"),
    }


def _scale_ref_code(scale: Any, dict: Any) -> str | None:
    """Port of ``.scale_ref_code()``: the OpenScales code of a dictionary scale, or ``None``."""
    if scale is None or isinstance(scale, list | tuple) or _na(scale) or _chr(scale) == "":
        return None
    rows = _dict_rows(dict, scale)
    if not rows:
        return None
    code = _chr(_chr_vec(dict["code"])[rows[0]])
    if code is None or code == "":
        return None
    ref = _scale_ref_data()["meta"]
    if ref is None or code not in set(_chr_vec(ref["code"])):
        return None
    return code


def _scale_reference(code: Any) -> dict[str, Any] | None:
    """Port of ``.scale_reference()``: registry record, items and scoring of a code."""
    if code is None or isinstance(code, list | tuple) or _na(code) or _chr(code) == "":
        return None
    d = _scale_ref_data()
    if d["meta"] is None or d["items"] is None:
        return None
    meta = d["meta"]
    m = meta[[c == code for c in _chr_vec(meta["code"])]]
    if len(m) == 0:
        return None
    items = d["items"][[c == code for c in _chr_vec(d["items"]["code"])]]
    if len(items) == 0:
        return None
    scoring = d["scoring"]
    if scoring is not None:
        scoring = scoring[[c == code for c in _chr_vec(scoring["code"])]]
    return {"meta": m.iloc[:1], "items": items, "scoring": scoring}


def _item_text_key(x: Any) -> Any:
    """Port of ``.item_text_key()``: normalised item wording for comparison."""
    vals = _chr_vec("" if x is None else x)
    out: list[str | None] = []
    for v in vals:
        if v is None:
            out.append(None)
            continue
        v = gsub("<[^>]*>", " ", v)
        v = _tolower(v)
        v = gsub(r"n't\b", " not", v)
        v = gsub("[^a-z0-9]+", " ", v)
        out.append(trimws(gsub(r"\s+", " ", v)))
    if isinstance(x, str) or x is None:
        return out[0]
    return out


def _scale_match_items(wording: Any, reference: Any) -> pd.DataFrame | None:
    """Match a block's item wording against a reference instrument.

    Port of ``.scale_match_items()``. *wording* maps column name -> item text
    (R's named character vector); *reference* is a
    :func:`_scale_reference` result. Unmatched columns get ``ref_reverse`` NA.
    """
    if reference is None or wording is None or not len(wording):
        return None
    pairs = [(k, _chr(v)) for k, v in dict(wording).items()]
    pairs = [(k, v) for k, v in pairs if v is not None and v != ""]
    if not pairs:
        return None
    items = reference["items"]
    ref_key = _item_text_key(_chr_vec(items["text"]))
    counts: dict[Any, int] = {}
    for k in ref_key:
        counts[k] = counts.get(k, 0) + 1
    ref_key = [None if counts[k] > 1 else k for k in ref_key]
    pos: dict[str, int] = {}
    for i, k in enumerate(ref_key):
        if k is not None:
            pos.setdefault(k, i)
    idx = [pos.get(k) for k in _item_text_key([v for _, v in pairs])]

    def pick(col: str) -> pd.Series:
        s = items[col].reset_index(drop=True)
        vals = [None if i is None else s.iloc[i] for i in idx]
        dtype = s.dtype if not pd.api.types.is_integer_dtype(s.dtype) else "Int64"
        if pd.api.types.is_bool_dtype(s.dtype):
            dtype = "boolean"
        try:
            return pd.Series(vals, dtype=dtype)
        except (TypeError, ValueError):
            return pd.Series(vals, dtype=object)

    return pd.DataFrame(
        {
            "column_name": pd.Series([k for k, _ in pairs], dtype="string"),
            "ref_item_id": pick("item_id"),
            "ref_text": pick("text"),
            "ref_reverse": pick("reverse"),
            "ref_dimension": pick("dimension"),
        }
    )


# -----------------------------------------------------------------------------
# Experiment groups and column-label matching
# -----------------------------------------------------------------------------


def _infer_group_one(s: Any) -> str | None:
    if _na(s):
        return None
    t = _chr(s)
    if t is None or trimws(t) == "":
        return None
    t = trimws(t)
    m = regextract(r"(?i)pilot\s*(\d+[a-z]?)", t, perl=True)
    if m is not None and m != "":
        return "pilot" + _tolower(cast(str, sub(r"(?i)pilot\s*", "", m, perl=True)))
    m = regextract(r"(?i)(experiment|study)\s*(\d+[a-z]?)", t, perl=True)
    if m is not None and m != "":
        return "ex" + _tolower(cast(str, sub(r"(?i)(experiment|study)\s*", "", m, perl=True)))
    return None


def _infer_group(context_str: Any) -> list[str | None]:
    """Port of ``.infer_group()``: "Experiment 1" -> "ex1", "Pilot 2" -> "pilot2"."""
    return [_infer_group_one(v) for v in _vec(context_str)]


def _column(df: pd.DataFrame, name: str) -> list[Any] | None:
    """``df$name`` as a list (``None`` when the column is absent)."""
    if name not in df.columns:
        return None
    from metacheck.datacheck._columns_labels import _col

    return [None if _na(v) else v for v in _col(df, name).tolist()]


def _paste_unique(values: list[Any] | None) -> str:
    """``paste(unique(x), collapse = " | ")`` (``NA`` -> ``"NA"``)."""
    if values is None:
        return ""
    return " | ".join("NA" if v is None else _chr(v) for v in _unique(values))  # type: ignore[misc]


def _which_max_nchar(labels: list[Any]) -> int | None:
    best: int | None = None
    best_n = -1
    for i, v in enumerate(labels):
        if v is None:
            continue
        n = len(_chr(v))  # type: ignore[arg-type]
        if n > best_n:
            best, best_n = i, n
    return best


# "V1-V10", "V1-10", "Q3 – Q7", "1-5": a prefix, the first number, then the last
# number with the prefix optionally repeated (metacheck's U58 fix of the pattern).
_RANGE_RE = re.compile(r"^([A-Za-z]*)\s*([0-9]+)\s*[-–]\s*(?:\1)?([0-9]+)$")
_QSF_PARADATA_RE = r"_(First\.Click|Last\.Click|Page\.Submit|Click\.Count)$"


def _as_int_str(s: str) -> int | None:
    v = _as_numeric_str(s)
    if v is None or math.isnan(v) or v >= 2147483648 or v <= -2147483649:
        return None
    return int(v)


def _expand_ranges(
    cb: pd.DataFrame, keep_names: set[str] | frozenset[str] = frozenset()
) -> pd.DataFrame:
    """Expand range notation ("V1-V10") into one codebook row per variable.

    A range whose own normalised name is in *keep_names* (a data column is
    literally called e.g. ``T1-T2``) is a variable, not a range, and is kept.
    A variable the codebook also defines on a row of its own (in the same
    paper, and unscoped or in the range's own group) keeps that definition:
    the range does not add a second one for it (which would make the item's
    own label and the range's group label a conflict). An item row of another
    study group does not stop the range from defining the item for its own.
    """
    var = _chr_vec(cb["codebook_variable"]) if "codebook_variable" in cb.columns else []
    pids = _chr_vec(cb["paper_id"]) if "paper_id" in cb.columns else [None] * len(var)
    grps = _chr_vec(cb["group"]) if "group" in cb.columns else [None] * len(var)
    ranges: dict[int, re.Match[str]] = {}
    for i, v in enumerate(var):
        m = None if v is None else _RANGE_RE.match(v)
        if m is not None and normalize_varname([v])[0] not in keep_names:
            ranges[i] = m
    norm = normalize_varname(var) if var else []
    explicit = {
        (pids[i], grps[i], nv) for i, nv in enumerate(norm) if i not in ranges and nv is not None
    }
    expanded: list[pd.DataFrame] = []
    for i, m in ranges.items():
        prefix, start, end = m.group(1), _as_int_str(m.group(2)), _as_int_str(m.group(3))
        if start is None or end is None or start > end:
            continue
        new = [f"{prefix}{nn}" for nn in range(start, end + 1)]
        new = [
            nm
            for nm, nv in zip(new, normalize_varname(new), strict=True)
            if (pids[i], grps[i], nv) not in explicit and (pids[i], None, nv) not in explicit
        ]
        if not new:
            continue
        row = cb.iloc[[i] * len(new)].copy()
        row["codebook_variable"] = pd.Series(
            new, index=row.index, dtype=cb["codebook_variable"].dtype
        )
        expanded.append(row)
    if not expanded:
        return cb
    keep = cb.drop(index=cb.index[list(ranges)])
    return pd.concat([keep, *expanded], ignore_index=True)


def match_column_labels(
    columns_df: pd.DataFrame | None, codebook_vars_df: pd.DataFrame | None
) -> pd.DataFrame:
    """Match data columns against codebook variable definitions (rules only).

    Port of ``R/data_check_helpers.R::match_column_labels()``. For each column
    of *columns_df* (``paper_id``, ``source_file``, ``column_name``, optional
    ``group`` / ``experiment_group``), finds the codebook variables of the same
    paper whose normalised name matches, honouring experiment-group scoping;
    several definitions are resolved by haven priority, then rule-based label
    equivalence (:func:`normalize_label`), else flagged
    ``conflicting_definition``. Unlabelled columns then get the question-level
    label of a Qualtrics ``.qsf`` question whose export tag prefixes the
    column name (paradata timing columns excluded).

    A column whose group is ``NA`` takes only unscoped definitions; when
    there are none, group-scoped ones make it ``ambiguous_experiment``. A
    definition without a label does not label the column (its value labels and
    other properties are still carried). The result
    always has one row per column and all 14 columns: an absent
    ``paper_id`` / ``source_file`` / ``column_name`` is ``NA``, and ``None``
    or a zero-row *columns_df* gives zero rows (R fails on all of these).
    """
    if columns_df is None:
        columns_df = pd.DataFrame()
    n = len(columns_df)
    group_col = (
        _column(columns_df, "group")
        if "group" in columns_df.columns
        else _column(columns_df, "experiment_group")
        if "experiment_group" in columns_df.columns
        else [None] * n
    )
    col_group: list[Any] = group_col if group_col is not None else [None] * n
    paper = _column(columns_df, "paper_id")
    colname = _column(columns_df, "column_name")

    def frame(status: list[str], label: list[Any], cbk: list[Any], src: list[Any],
              method: list[Any], vl: list[Any], mv: list[Any], q: list[Any], ci: list[Any],
              sg: list[Any]) -> pd.DataFrame:  # fmt: skip
        data: dict[str, pd.Series] = {}
        for nm in ("paper_id", "source_file", "column_name"):
            data[nm] = (
                columns_df[nm].reset_index(drop=True)
                if nm in columns_df.columns
                else pd.Series([None] * n, dtype="string")
            )
        gser = (
            columns_df["group"] if "group" in columns_df.columns
            else columns_df["experiment_group"] if "experiment_group" in columns_df.columns
            else None
        )  # fmt: skip
        data["group"] = (
            gser.reset_index(drop=True)
            if gser is not None
            else pd.Series([None] * n, dtype="string")
        )
        for nm, vals in (("label", label), ("codebook_variable", cbk), ("label_source", src),
                         ("label_status", status), ("label_method", method),
                         ("value_labels", vl), ("missing_values", mv), ("question", q),
                         ("coding_instructions", ci), ("scale_group", sg)):  # fmt: skip
            data[nm] = pd.Series([_chr(v) for v in vals], dtype="string")
        return pd.DataFrame(data)

    na_n: list[Any] = [None] * n
    if n == 0 or codebook_vars_df is None or len(codebook_vars_df) == 0:
        return frame(["unlabelled"] * n, na_n, na_n, na_n, na_n, na_n, na_n, na_n, na_n, na_n)

    norm_col = normalize_varname([_chr(v) for v in (colname or [None] * n)])
    cb = _expand_ranges(codebook_vars_df, keep_names={v for v in norm_col if v is not None})
    cb = cb.reset_index(drop=True)
    norm_var = (
        normalize_varname(_chr_vec(cb["codebook_variable"]))
        if "codebook_variable" in cb.columns
        else []
    )
    ncb = len(cb)

    def cbcol(name: str) -> list[Any] | None:
        return _column(cb, name)

    cb_group = cbcol("group")
    cb_label = cbcol("label")  # None when absent: R's df$label is NULL
    cb_var = cbcol("codebook_variable") or [None] * ncb
    cb_src = cbcol("codebook_source")
    cb_method = cbcol("parse_method")
    label_out: list[Any] = [None] * n
    cbk_out: list[Any] = [None] * n
    src_out: list[Any] = [None] * n
    method_out: list[Any] = [None] * n
    status_out = ["unlabelled"] * n
    vl_out: list[Any] = [None] * n
    mv_out: list[Any] = [None] * n
    q_out: list[Any] = [None] * n
    ci_out: list[Any] = [None] * n
    sg_out: list[Any] = [None] * n
    carry = {nm: cbcol(nm) for nm in ("value_labels", "missing_values", "question",
                                      "coding_instructions", "scale_group")}  # fmt: skip

    col_paper = paper if paper is not None else [None] * n
    var_paper = cbcol("paper_id") if "paper_id" in cb.columns else None
    by_name: dict[Any, list[int]] = {}
    for k, nv in enumerate(norm_var):
        if nv is None:
            continue
        # files checked without a paper have paper_id NA on both sides, and NA == NA matched
        # nothing: no codebook ever labelled a column of a local folder (#651); an NA id is
        # the same id as another NA (.same_id())
        key = (
            (nv, None if var_paper[k] is None else _chr(var_paper[k]))
            if var_paper is not None
            else nv
        )
        by_name.setdefault(key, []).append(k)

    def first_present(rows: list[int | None], name: str) -> Any:
        vals = carry.get(name)
        if vals is None:
            return None
        for r in rows:
            v = None if r is None else vals[r]
            if v is not None and _chr(v) != "":
                return _chr(v)
        return None

    for i in range(n):
        if norm_col[i] is None:
            continue
        if var_paper is not None:
            name_idx = by_name.get(
                (norm_col[i], None if col_paper[i] is None else _chr(col_paper[i])), []
            )
        else:
            name_idx = by_name.get(norm_col[i], [])
        if not name_idx:
            continue
        cg = col_group[i]
        if cb_group is None:
            continue
        scoped = [k for k in name_idx if cb_group[k] is not None]
        unscoped = [k for k in name_idx if cb_group[k] is None]
        # a column of unknown group: no scoped definition is its own
        if cg is None:
            same_group: list[int | None] = []
            other_scoped: list[int | None] = list(scoped)
        else:
            cgs = _chr(cg)
            same_group = [k for k in scoped if _chr(cb_group[k]) == cgs]
            other_scoped = [k for k in scoped if _chr(cb_group[k]) != cgs]
        applicable: list[int | None] = [*unscoped, *same_group]

        def get(vals: list[Any] | None, rows: list[int | None]) -> list[Any]:
            return [None if r is None or vals is None else vals[r] for r in rows]

        # A codebook row without a label (a .jasp/.omv column read with haven that
        # has no variable label) does not label the column: it stays unlabelled
        # here so a later source can label it. Its value labels and other
        # properties still count (below). All-empty labels stopped codebook_check
        # with "replacement has length zero" (metacheck #520).
        def with_label(rows: list[int | None]) -> list[int | None]:
            if cb_label is None:
                return []
            return [
                r for r in rows
                if r is not None and cb_label[r] is not None and (_chr(cb_label[r]) or "").strip()
            ]  # fmt: skip

        labelled_rows = with_label(applicable)
        other_labelled = with_label(other_scoped)

        if not applicable:
            if other_labelled:
                status_out[i] = "ambiguous_experiment"
                label_out[i] = _paste_unique(get(cb_label, other_labelled))
                cbk_out[i] = _paste_unique(get(cb_var, other_labelled))
                src_out[i] = _paste_unique(
                    get(cb_src, other_labelled) if cb_src is not None else None
                )
            continue
        labels = get(cb_label, labelled_rows)
        distinct = _unique(labels)
        srcs = get(cb_src, labelled_rows) if cb_src is not None else None
        if len(distinct) > 1:
            haven_rows = (
                [r for r in labelled_rows if r is not None and cb_method is not None
                 and cb_method[r] is not None and _chr(cb_method[r]) == "haven"]
                if cb_method is not None else []
            )  # fmt: skip
            norm_labels = normalize_label([_chr(v) for v in distinct])
            if haven_rows:
                hl = get(cb_label, haven_rows)  # type: ignore[arg-type]
                w = _which_max_nchar(hl)
                status_out[i] = "labelled"
                label_out[i] = None if w is None else hl[w]
                cbk_out[i] = get(cb_var, haven_rows[:1])[0]  # type: ignore[arg-type]
                src_out[i] = _paste_unique(
                    get(cb_src, haven_rows) if cb_src is not None else None  # type: ignore[arg-type]
                )
                method_out[i] = "haven_priority"
            elif len(set(norm_labels)) == 1:
                w = _which_max_nchar(distinct)
                status_out[i] = "labelled"
                label_out[i] = None if w is None else distinct[w]
                cbk_out[i] = get(cb_var, labelled_rows[:1])[0]
                src_out[i] = _paste_unique(srcs)
                method_out[i] = "merged_rules"
            else:
                status_out[i] = "conflicting_definition"
                label_out[i] = " | ".join("NA" if v is None else _chr(v) for v in distinct)  # type: ignore[misc]
                cbk_out[i] = _paste_unique(get(cb_var, labelled_rows))
                src_out[i] = _paste_unique(srcs)
        elif len(distinct) == 1:
            status_out[i] = "labelled"
            label_out[i] = distinct[0]
            cbk_out[i] = get(cb_var, labelled_rows[:1])[0]
            src_out[i] = _paste_unique(srcs)
        vl_out[i] = first_present(applicable, "value_labels")
        mv_out[i] = first_present(applicable, "missing_values")
        q_out[i] = first_present(applicable, "question")
        ci_out[i] = first_present(applicable, "coding_instructions")
        sg_out[i] = first_present(applicable, "scale_group")

    # -- deterministic survey-file (.qsf / .lss) question-tag fallback ---------
    # the codebook rows that carry the question tag of a survey file
    sg_all = carry["scale_group"]
    qsf_rows: list[int] = []
    if sg_all is not None and "question" in cb.columns:
        keep = (
            [m is not None and _chr(m) in ("qsf", "lss") for m in cb_method]
            if cb_method is not None else [True] * ncb
        )  # fmt: skip
        qsf_rows = [
            k for k, (kp, g) in enumerate(zip(keep, sg_all, strict=True))
            if kp and _chr(g) is not None and _chr(g) != ""
        ]  # fmt: skip
    if qsf_rows:
        sg_chr = [_chr(g) for g in sg_all]  # type: ignore[union-attr]
        cb_q = carry["question"] or [None] * ncb
        cb_vl = carry["value_labels"]

        def same_paper(k: int, i: int) -> bool:
            if var_paper is None:
                return True
            a, b = var_paper[k], col_paper[i]
            return (a is None and b is None) or (
                a is not None and b is not None and _chr(a) == _chr(b)
            )

        for i in [k for k in range(n) if status_out[k] == "unlabelled"]:
            # an absent or NA column name cannot carry a question tag
            cn = None if colname is None else _chr(colname[i])
            if cn is None or grepl(_QSF_PARADATA_RE, cn, perl=True, ignore_case=True):
                continue
            # only the survey files of the column's own paper: the question "Q5"
            # of another paper labelled this paper's column "Q5_1"
            tags = [
                t for k in qsf_rows
                if same_paper(k, i) and (cn.startswith(f"{(t := cast(str, sg_chr[k]))}_") or cn == t)
            ]  # fmt: skip
            if not tags:
                continue
            # the longest tag is the most specific question; the first codebook
            # row of that tag carries the question wording and the value labels
            best = max(tags, key=len)
            r = next(k for k in range(ncb) if sg_chr[k] == best and same_paper(k, i))
            # A LimeSurvey column that is not named as the survey names it was
            # renamed by the authors, who often recode it as well, so the question
            # is given but not the coded answers.
            from_lss = cb_method is not None and _chr(cb_method[r]) == "lss"
            status_out[i] = "labelled"
            label_out[i] = cb_q[r]
            cbk_out[i] = sg_chr[r]
            src_out[i] = cb_src[r] if cb_src is not None else None
            method_out[i] = "lss_question_tag" if from_lss else "qsf_question_tag"
            vl_out[i] = None if from_lss or cb_vl is None else cb_vl[r]
            q_out[i] = cb_q[r]
            sg_out[i] = sg_chr[r]

    method_out = [
        "rules" if s == "labelled" and m is None else m
        for s, m in zip(status_out, method_out, strict=True)
    ]
    return frame(
        status_out, label_out, cbk_out, src_out, method_out, vl_out, mv_out, q_out, ci_out, sg_out
    )


# -----------------------------------------------------------------------------
# Scale typos (used by data_check_scale_values)
# -----------------------------------------------------------------------------


def _scale_typo_of(v: Any, lo: float, hi: float) -> float | int | None:
    """Could an out-of-scale value be a keying typo of an in-scale value?

    Port of ``.scale_typo_of()``: the most plausible intended value inside
    ``[lo, hi]`` (a repeated / doubled digit, a dropped or added minus, an
    extra leading digit), or ``None``. The digits of a whole number are its
    plain decimal digits whether it is an integer or a double (R takes a
    double's digits from ``as.character()``, which writes ``1e5`` as
    ``"1e+05"`` and so "finds" a typo of 5 in 100000).
    """
    if _na(v):
        return None
    is_int = isinstance(v, int | np.integer) and not isinstance(v, bool | np.bool_)
    v = int(v) if is_int else float(v)
    # (v %in% lo:hi wrote out every whole number in the range)
    if lo <= v <= hi and (v - lo) == round(v - lo):
        return None
    cand: list[float | int | None] = []
    av = abs(v)
    if is_int or (math.isfinite(v) and v == _r_round0(v)):
        s = str(int(av))
        if len(s) >= 2:
            cand += [_as_int_str(c) for c in s]
            cand += [_as_int_str(s[1:]), _as_int_str(s[:-1])]
    cand.append(-v)
    uniq: list[float | int] = []
    for c in cand:
        if c is not None and not _na(c) and c not in uniq:
            uniq.append(c if is_int else float(c))
    inside = [c for c in uniq if lo <= c <= hi]
    if not inside:
        return None
    target = av % 10 if is_int else math.fmod(av, 10)
    best = min(range(len(inside)), key=lambda k: (abs(inside[k] - target), k))
    return inside[best]


def _r_round0(x: float) -> float:
    from metacheck._r.base import r_round

    return float(r_round(x, 0))
