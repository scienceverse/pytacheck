"""Source-format detection and header repair (private; see :mod:`metacheck.datacheck.checks`).

Port of the Qualtrics, "leading metadata-row / offset-header repair" and
trial-level (Behaverse / Inquisit / jsPsych / PsychoPy / E-Prime) sections of
``R/data_check_helpers.R``.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

import pandas as pd

from metacheck._r.regex import grepl, regexec
from metacheck._values import as_float
from metacheck.datacheck._kinds import TEXT, WS, as_text, kind, row_texts

__all__ = [
    "_QUALTRICS_META_COLS",
    "_as_num_safe",
    "_bh_is_trial_level_file",
    "_detect_header_row",
    "_eprime_is_export",
    "_is_junk_above_header",
    "_is_placeholder_name",
    "_numeric_col_fraction",
    "_qualtrics_col_stem",
    "_qualtrics_is_display_order",
    "_qualtrics_is_header_row",
    "_qualtrics_key",
    "_qualtrics_tag_cols",
    "_row_duplication",
    "data_check_is_behaverse",
    "data_check_is_inquisit",
    "data_check_is_jspsych",
    "data_check_is_psychopy",
    "data_check_is_qualtrics",
    "data_promote_header_row",
    "data_strip_qualtrics_header",
]

#: R: .qualtrics_meta_cols -- reserved Qualtrics metadata column keys -> tag
_QUALTRICS_META_COLS: dict[str, str] = {
    "startdate": "qualtrics_start",
    "enddate": "qualtrics_end",
    "status": "qualtrics_status",
    "ipaddress": "qualtrics_ip",
    "progress": "qualtrics_progress",
    "durationinseconds": "qualtrics_duration",
    "finished": "qualtrics_finished",
    "recordeddate": "qualtrics_recorded",
    "responseid": "qualtrics_responseid",
    "recipientlastname": "qualtrics_recipient",
    "recipientfirstname": "qualtrics_recipient",
    "recipientemail": "qualtrics_email",
    "externaldatareference": "qualtrics_externalref",
    "externalreference": "qualtrics_externalref",
    "locationlatitude": "qualtrics_lat",
    "locationlongitude": "qualtrics_lon",
    "distributionchannel": "qualtrics_channel",
    "userlanguage": "qualtrics_language",
}


def _key(nm: str | None) -> str | None:
    if nm is None:
        return None
    low = nm.lower()
    return "".join(c for c in low if "a" <= c <= "z" or "0" <= c <= "9")


def _qualtrics_key(nm: Any) -> Any:
    """``gsub("[^a-z0-9]", "", tolower(nm))``: a name's Qualtrics lookup key.

    Port of ``R/data_check_helpers.R::.qualtrics_key()`` (vectorised: a
    string gives a string, a vector a list).
    """
    if isinstance(nm, str) or nm is None:
        return _key(nm)
    return [_key(s) for s in as_text(nm)]


def _qualtrics_tag_cols(col_names: Any) -> list[str | None]:
    """The Qualtrics metadata tag of each column name (``None`` when not metadata).

    Port of ``R/data_check_helpers.R::.qualtrics_tag_cols()``.
    """
    return [
        None if k is None else _QUALTRICS_META_COLS.get(k) for k in map(_key, as_text(col_names))
    ]


def _qualtrics_col_stem(nm: Any) -> str | None:
    """The scale-block stem of a ``<stem>_<int>`` Qualtrics column (``TIPI_1`` -> ``TIPI``).

    Port of ``R/data_check_helpers.R::.qualtrics_col_stem()``; ``None`` for
    metadata columns and names whose stem has fewer than two letters.
    """
    if nm is not None and not isinstance(nm, str):
        v = as_text(nm)
        if len(v) > 1:  # `is.na(nm) || ...` on a vector
            raise ValueError(f"'length = {len(v)}' in coercion to 'logical(1)'")
        nm = v[0] if v else None
    if nm is None or nm == "":
        return None
    if _qualtrics_tag_cols([nm])[0] is not None:
        return None
    m = regexec("^(.*[A-Za-z].*)_([0-9]+)$", nm)
    if len(m) != 3:
        return None
    stem: str = m[1]
    if sum(1 for c in stem if "A" <= c <= "Z" or "a" <= c <= "z") < 2:
        return None
    return stem


def _qualtrics_is_display_order(col_names: Any) -> list[bool]:
    """Which columns are Qualtrics display-order (``<Question>_DO_...``) metadata?

    Port of ``R/data_check_helpers.R::.qualtrics_is_display_order()``.
    """
    return list(grepl(r"_DO(_|$)", as_text(col_names), perl=True))


def _col_by_name(df: pd.DataFrame, name: str) -> pd.Series:
    """``df[[name]]`` (the first column of that name)."""
    pos = [j for j, c in enumerate(df.columns) if c == name]
    return df.iloc[:, pos[0]]


def data_check_is_qualtrics(df: Any, min_meta: int = 4) -> bool:
    """Detect whether a data frame is a Qualtrics survey export.

    Port of ``R/data_check_helpers.R::data_check_is_qualtrics()``: at least
    *min_meta* distinct reserved metadata columns, or two plus a
    ``ResponseId`` column of ``R_...`` ids or a leftover ``ImportId`` cell.
    """
    if df is None or df.shape[1] == 0:
        return False
    names = [str(c) for c in df.columns]
    tags = _qualtrics_tag_cols(names)
    n_meta = len({t for t in tags if t is not None})
    if n_meta >= min_meta:
        return True
    if n_meta >= 2:
        rid = [nm for nm in names if _key(nm) == "responseid"]
        if rid:
            v = [s for s in as_text(_col_by_name(df, rid[0])) if s is not None and s != ""]
            if v and sum(grepl("^R_[A-Za-z0-9]{6,}$", v)) / len(v) >= 0.5:
                return True
        for j in range(df.shape[1]):
            if any(s is not None and "ImportId" in s for s in as_text(df.iloc[:3, j])):
                return True
    return False


def _qualtrics_is_header_row(row_vals: Any) -> bool:
    """Is a row a Qualtrics secondary-header row (question text or ``ImportId`` JSON)?

    Port of ``R/data_check_helpers.R::.qualtrics_is_header_row()``.
    """
    vals = [t for s in as_text(row_vals) if s is not None and (t := s.strip(WS)) != ""]
    if not vals:
        return False
    if any("ImportId" in s for s in vals):
        return True
    n_meta = sum(1 for s in vals if _key(s) in _QUALTRICS_META_COLS)
    return n_meta >= 4 if len(vals) >= 4 else n_meta == len(vals)


def _is_character_column(col: pd.Series) -> bool:
    return kind(col) == TEXT


def _numeric_column(values: list[str | None]) -> pd.Series:
    return pd.Series(
        [f if (f := as_float(v)) is not None else float("nan") for v in values],
        dtype="float64",
    )


def data_strip_qualtrics_header(df: Any, max_strip: int = 2) -> Any:
    """Strip Qualtrics secondary-header rows and re-type the columns.

    Port of ``R/data_check_helpers.R::data_strip_qualtrics_header()``: drops
    leading rows that look like Qualtrics header rows (at most *max_strip*)
    and turns character columns that are now fully numeric into numbers.
    Returns a new data frame (the input is not modified).
    """
    if df is None or len(df) == 0:
        return df
    n_scan = min(int(max_strip), len(df))
    if n_scan < 0:  # seq_len() of a negative number
        raise ValueError("argument must be coercible to non-negative integer")
    rows = row_texts(df, n_scan)
    drop = 0
    for i in range(n_scan):
        if _qualtrics_is_header_row(rows[i]):
            drop = i + 1
        else:
            break
    if drop == 0:
        return df
    out = df.iloc[drop:].reset_index(drop=True)
    return _retype_numeric(out)


def _retype_numeric(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce character columns whose non-blank values all parse as numbers."""
    cols: dict[int, pd.Series] = {}
    for j in range(df.shape[1]):
        col = df.iloc[:, j]
        if not _is_character_column(col):
            continue
        v = [None if s is None else s.strip(WS) for s in as_text(col)]
        nonempty = [s for s in v if s is not None and s != ""]
        if not nonempty:
            continue
        if all((f := as_float(s)) is not None and f == f for s in nonempty):
            cols[j] = _numeric_column(v)
    if not cols:
        return df
    out = df.copy(deep=False)
    for j, s in cols.items():
        s.index = out.index
        out.isetitem(j, s)  # type: ignore[arg-type]  # stubs omit Series
    return out


# -- offset-header repair -------------------------------------------------------------


def _as_num_safe(x: Any) -> list[float | None]:
    """``as.numeric(iconv(x, to = "UTF-8", sub = ""))`` (NaN for ``"NaN"``).

    Port of ``R/data_check_helpers.R::.as_num_safe()``.
    """
    out: list[float | None] = []
    for s in as_text(x):
        if s is not None:
            try:
                s.encode("utf-8")
            except UnicodeEncodeError:
                s = s.encode("utf-8", "surrogateescape").decode("utf-8", "ignore")
        out.append(as_float(s))
    return out


_PLACEHOLDER_RES = (
    (r"^.*\.\.\.\d+$", False),
    (r"^(V\d+|X(\.\d+)?|col_\d+)$", False),
    (r"^Unnamed:?\.?\s*\d+$", True),
)


def _is_placeholder_name(x: Any) -> list[bool]:
    """Which names are reader-invented placeholders (``...N``, ``V3``, ``Unnamed: 2``, blank)?

    Port of ``R/data_check_helpers.R::.is_placeholder_name()``.
    """
    vals = [None if s is None else s.strip(WS) for s in as_text(x)]
    out = [s == "" for s in vals]
    for rx, ic in _PLACEHOLDER_RES:
        hits = grepl(rx, vals, ignore_case=ic)
        out = [a or bool(b) for a, b in zip(out, hits, strict=True)]
    return out


def _is_num_ok(s: str) -> bool:
    """``_as_num_safe(s)`` is a number (not NA or NaN), for one string, without a Series."""
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        s = s.encode("utf-8", "surrogateescape").decode("utf-8", "ignore")
    f = as_float(s)
    return f is not None and f == f


def _numeric_col_fraction_rows(rows: list[list[str | None]], ncols: int) -> float:
    """``.numeric_col_fraction()`` of the frame built from *rows* (padded to *ncols*)."""
    if ncols == 0 or not rows:
        return 0
    ok = 0
    for j in range(ncols):
        v = [s.strip(WS) if j < len(r) and (s := r[j]) is not None else None for r in rows]
        v2 = [s for s in v if s is not None and s != ""]
        if v2 and all(_is_num_ok(s) for s in v2):
            ok += 1
    return ok / ncols


def _numeric_col_fraction(df: Any) -> float:
    """Fraction of columns whose non-empty cells are all numeric.

    Port of ``R/data_check_helpers.R::.numeric_col_fraction()``.
    """
    if df is None or df.shape[1] == 0 or len(df) == 0:
        return 0
    ok = []
    for j in range(df.shape[1]):
        v = [s for t in as_text(df.iloc[:, j]) if t is not None and (s := t.strip(WS)) != ""]
        ok.append(bool(v) and all(_is_num_ok(s) for s in v))
    return sum(ok) / len(ok)


def _row_duplication(vals: Any) -> float:
    """Fraction of a row's non-empty cells that repeat another cell of the row.

    Port of ``R/data_check_helpers.R::.row_duplication()``.
    """
    v = [s for t in as_text(vals) if t is not None and (s := t.strip(WS)) != ""]
    if not v:
        return 0
    return 1 - len(set(v)) / len(v)


def _mean(flags: list[bool]) -> float:
    return sum(flags) / len(flags) if flags else float("nan")


def _is_junk_above_header(
    vals: Any,
    body_numeric: float,
    max_filled: float = 0.5,
    min_dup: float = 0.6,
    min_placeholder: float = 0.5,
) -> bool:
    """Is a row junk above the real header (near-empty, a banner, or placeholders)?

    Port of ``R/data_check_helpers.R::.is_junk_above_header()``; only in the
    context of a reasonably well-typed body (*body_numeric* >= 0.3).
    """
    cells = as_text(vals)
    filled = _mean([s is not None and s.strip(WS) != "" for s in cells])
    dup = _row_duplication(cells)
    ph = _mean(_is_placeholder_name(cells))
    if body_numeric < 0.3:
        return False
    # R's `||` with NA (an empty row: mean(logical(0)) is NaN)
    if filled == filled and filled <= max_filled:
        return True
    if dup >= min_dup:
        return True
    if ph == ph and ph >= min_placeholder:
        return True
    if filled != filled or ph != ph:
        return None  # type: ignore[return-value]
    return False


_NA_LIKE = frozenset(("NA", "NAN", "NULL", "N/A", "INF", "-INF", "."))


def _detect_header_row(rows: Any, max_scan: int = 4) -> dict[str, Any]:
    """Locate the true header row of a table read WITHOUT a header.

    Port of ``R/data_check_helpers.R::.detect_header_row()``. *rows* is a list
    of character vectors (the first physical rows). Returns ``header_row``
    (the 0-based index of the header in *rows*: 0 means the first row is
    already the header -- R's ``header_row`` minus one), ``stripped`` (the rows
    above it) and ``improved`` (the body type-consistency gained). When the header
    is not the first row also ``data_row`` (0-based index of the first row of data,
    more than one below the header when rows of labels lie between) and ``names``
    (the column names put together from more than one row, else ``None``).

    Rows above the header are banners, spacers and stale headers, or titles (one
    filled cell in a table of three or more columns) and empty rows. A header of two
    rows (group labels over merged cells, names that repeat in each group: "M", "SD",
    "M", "SD") is read as one, with the group label before each repeated name
    ("Easy: M"); a row of labels between the header and the data is left out of the
    data and names a column the header leaves without a name.
    """
    none: dict[str, Any] = {"header_row": 0, "stripped": [], "improved": 0}
    orig = list(rows)
    rows = [as_text(r) for r in orig]
    n = len(rows)
    if n < 2:
        return none
    ncols = len(rows[0])
    if ncols < 2:
        return none
    scan_n = min(int(max_scan) + 1, n - 1)
    # body_numeric[h - 1] = consistency of the rows below candidate header h (1-based)
    body_numeric = [_numeric_col_fraction_rows(rows[h:n], ncols) for h in range(1, scan_n + 1)]

    # (rows are numbered from 1 below, as in R)
    def cells(r: int) -> list[str]:
        v = [None if s is None else s.strip(WS) for s in rows[r - 1]][:ncols]
        v += [None] * (ncols - len(v))
        return ["" if s is None else s for s in v]

    all_cells = [cells(r) for r in range(1, n + 1)]
    n_filled = [sum(1 for s in c if s != "") for c in all_cells]

    def filled(r: int) -> int:
        return n_filled[r - 1]

    def text_names(r: int) -> list[str]:
        v = [s for s in all_cells[r - 1] if s != "" and s.upper() not in _NA_LIKE]
        v = [s for s, p in zip(v, _is_placeholder_name(v), strict=True) if not p]
        return [s for s, f in zip(v, _as_num_safe(v), strict=True) if f is None]

    def n_numbers(r: int) -> int:
        v = [s for s in all_cells[r - 1] if s != ""]
        return sum(1 for f in _as_num_safe(v) if f is not None and f == f)

    def is_title(r: int) -> bool:
        return filled(r) == 0 or (ncols >= 3 and filled(r) <= 1)

    def is_group(r: int) -> bool:
        return filled(r) >= 2 and filled(r) / ncols <= 0.5 and len(text_names(r)) == filled(r)

    def under_groups(r: int) -> bool:
        above = [a for a in range(r - 1, 0, -1) if filled(a) > 0]
        return (
            bool(above)
            and is_group(above[0])
            and filled(r) / ncols > 0.5
            and n_numbers(r) == 0
            and len(text_names(r)) >= 2
        )

    # Walk down from the top: strip a leading row only while it is junk (a banner,
    # spacer or stale header, judged against the most consistent body further down;
    # or an empty row or a title). A row of names below a row of group labels is the
    # second row of a two-row header, not a banner.
    strip = 0
    while strip < scan_n - 1:
        r = strip + 1
        later = max(body_numeric[strip + 1 : scan_n])
        if not is_title(r):
            if under_groups(r):
                break
            junk = _is_junk_above_header(rows[r - 1], later)
            if junk is None:
                raise ValueError("missing value where TRUE/FALSE needed")
            if not junk:
                break
        strip += 1
    if strip < 1:
        return none

    # The row to promote needs real variable NAMES; a headerless numeric file has none.
    hdr = strip + 1
    if len(text_names(hdr)) < 2:
        # The names of a two-row header repeat under each group label, so the walk
        # took the row of names for a banner: the header is then the last row above
        # the data filled over more than half of the table with names only.
        full = [
            r for r in range(1, strip + 1)
            if filled(r) / ncols > 0.5 and len(text_names(r)) >= 2 and n_numbers(r) == 0
        ]  # fmt: skip
        if not full or max(full) < 2:
            return none
        hdr = max(full)
    # Above a table of text nothing but the titles shows where the header is: it may
    # not hold a number, a row must follow it, and it must name as many columns as
    # any row below it fills.
    only_titles = all(is_title(r) for r in range(1, hdr))
    numbers_below = any(b >= 0.3 for b in body_numeric[hdr - 1 : scan_n])
    if not numbers_below and (
        not only_titles
        or n_numbers(hdr) > 0
        or hdr >= n
        or filled(hdr + 1) == 0
        or filled(hdr) / ncols < 0.5
        or filled(hdr) < max(n_filled[hdr:n])
    ):
        return none

    # Only accept if the promotion did not WORSEN typing (>=, not >).
    base_numeric = body_numeric[0]
    new_numeric = body_numeric[hdr - 1]
    if new_numeric < base_numeric:
        return none

    # Rows of labels between the header and the data (question texts, units): a row
    # without a number after which more columns hold only numbers.
    data_row = hdr + 1
    while (
        data_row <= scan_n
        and data_row < n
        and filled(data_row) > 0
        and n_numbers(data_row) == 0
        and body_numeric[data_row - 1] > body_numeric[data_row - 2]
    ):
        data_row += 1
    names_row = list(all_cells[hdr - 1])
    for r in range(hdr + 1, data_row):
        names_row = [c if nm == "" and c != "" else nm for nm, c in zip(names_row, all_cells[r - 1], strict=True)]  # fmt: skip
    above = [a for a in range(hdr - 1, 0, -1) if filled(a) > 0]
    composed = data_row > hdr + 1
    # A header of more than two rows: a column without a name takes the nearest
    # label above it in its own column (a title names no column).
    for r in (a for a in above if filled(a) >= 2):
        up = [nm == "" and c != "" for nm, c in zip(names_row, all_cells[r - 1], strict=True)]
        if any(up):
            names_row = [c if u else nm for nm, c, u in zip(names_row, all_cells[r - 1], up, strict=True)]  # fmt: skip
            composed = True
    # A row of group labels directly above the header: each label stands over the
    # columns up to the next one, and is put before a name that occurs more than once.
    if above and is_group(above[0]):
        group = all_cells[above[0] - 1]
        spread = list(group)
        for j in range(1, len(spread)):
            if spread[j] == "":
                spread[j] = spread[j - 1]
        counts = Counter(names_row)
        twice = [
            nm != "" and nm != g and s != "" and counts[nm] > 1
            for nm, g, s in zip(names_row, group, spread, strict=True)
        ]
        names_row = [f"{s}: {nm}" if t else nm for nm, s, t in zip(names_row, spread, twice, strict=True)]  # fmt: skip
        composed = composed or any(twice)

    return {
        "header_row": hdr - 1,
        "stripped": orig[: hdr - 1],  # R returns the rows as given
        "improved": new_numeric - base_numeric,
        "data_row": data_row - 1,
        "names": names_row if composed else None,
    }


def _make_unique(names: list[str]) -> list[str]:
    """R ``make.unique(names)`` (``sep = "."``)."""
    seen = set(names)
    first: set[str] = set()
    cnts: dict[str, int] = {}
    out = list(names)
    for i, nm in enumerate(names):
        if nm not in first:
            first.add(nm)
            continue
        cnt = cnts.get(nm, 1)
        while f"{nm}.{cnt}" in seen:
            cnt += 1
        new = f"{nm}.{cnt}"
        out[i] = new
        seen.add(new)
        cnts[nm] = cnt + 1
    return out


def _r_rows(df: pd.DataFrame, start: int) -> pd.DataFrame:
    """``df[start:nrow(df), , drop = FALSE]`` (1-based *start*, R's ``:``)."""
    n = len(df)
    idx = list(range(start, n + 1)) if start <= n else list(range(start, n - 1, -1))
    if all(1 <= i <= n for i in idx):
        return df.iloc[[i - 1 for i in idx]]
    # rows past the end are all-NA rows, as in R
    return df.reset_index(drop=True).reindex([i - 1 for i in idx])


def data_promote_header_row(df: Any, raw_rows: Any = None, max_scan: int = 4) -> dict[str, Any]:
    """Promote a mis-placed header row and drop leading metadata rows.

    Port of ``R/data_check_helpers.R::data_promote_header_row()``. *raw_rows*
    are the first rows of the file read without a header (a list of character
    vectors); without them the reader-assigned names and *df*'s first rows are
    the scan window. Returns ``{"df": ..., "promoted": n, "stripped": [...]}``
    (``promoted`` = number of metadata rows removed above the header); after a
    promotion also ``below`` (rows of labels left out between the header and the
    data) and ``composed`` (whether the names were put together from several rows).
    """
    unchanged = {"df": df, "promoted": 0, "stripped": []}
    if df is None or len(df) < 2 or df.shape[1] < 2:
        return unchanged
    use_raw = raw_rows is not None and len(raw_rows) >= 2
    if use_raw:
        rows = [as_text(r) for r in raw_rows]
    else:
        n_scan = min(int(max_scan), len(df))
        if n_scan < 0:  # seq_len() of a negative number
            raise ValueError("argument must be coercible to non-negative integer")
        header_as_row: list[str | None] = [str(c) for c in df.columns]
        rows = [header_as_row, *row_texts(df, n_scan)]
    det = _detect_header_row(rows, max_scan=max_scan)
    if det["header_row"] < 1:
        return unchanged
    hdr = det["header_row"] + 1  # R's 1-based header row
    # the rows of labels between the header and the data are left out too
    below = det.get("data_row", hdr) - hdr
    if hdr + below > len(df):
        return unchanged
    names_from = det.get("names") or rows[hdr - 1]
    new_names_raw = [None if s is None else s.strip(WS) for s in names_from]
    n_strip = len(det["stripped"])
    new_names = [
        s if s is not None and s != "" else f"V{j + 1}" for j, s in enumerate(new_names_raw)
    ]
    new_names = _make_unique(new_names)
    candidate = _r_rows(df, hdr + below)
    if len(new_names) == candidate.shape[1]:
        candidate = candidate.copy(deep=False)
        candidate.columns = pd.Index(new_names, dtype=object)
    candidate = candidate.reset_index(drop=True)
    candidate = _retype_numeric_safe(candidate)
    return {
        "df": candidate,
        "promoted": n_strip,
        "stripped": det["stripped"],
        "below": below,
        "composed": det.get("names") is not None,
    }


def _retype_numeric_safe(df: pd.DataFrame) -> pd.DataFrame:
    """The re-coercion loop of ``data_promote_header_row()`` (``.as_num_safe()``)."""
    cols: dict[int, pd.Series] = {}
    for j in range(df.shape[1]):
        col = df.iloc[:, j]
        if not _is_character_column(col):
            continue
        v = [None if s is None else s.strip(WS) for s in as_text(col)]
        ne = [s for s in v if s is not None and s != ""]
        if not ne:
            continue
        if all(f is not None and f == f for f in _as_num_safe(ne)):
            nums = _as_num_safe(v)
            cols[j] = pd.Series([float("nan") if f is None else f for f in nums], dtype="float64")
    if not cols:
        return df
    out = df.copy(deep=False)
    for j, s in cols.items():
        s.index = out.index
        out.isetitem(j, s)  # type: ignore[arg-type]  # stubs omit Series
    return out


# -- trial-level formats ----------------------------------------------------------------


def _eprime_is_export(path: Any) -> bool:
    """Does a file's content look like an E-Prime text export?

    Port of ``R/data_check_helpers.R::.eprime_is_export()``.
    """
    from metacheck.datacheck.files import text_peek

    head_lines = text_peek(path, n=30)
    if not head_lines:
        return False
    if any(grepl(r"^\*\*\*\s*Header Start", head_lines)):
        return True
    return any(grepl("^(Experiment|Subject):", head_lines)) and any(
        grepl("^LevelName:", head_lines)
    )


_BH_SNIFF_EXTS = ("csv", "tsv", "dat", "iqdat", "txt")


def _file_ext(path: str) -> str:
    """``tools::file_ext(path)`` (``""`` for a path that is not valid UTF-8)."""
    from metacheck.datacheck._strings import file_ext1

    return file_ext1(path)


_JSON_TEXT_RE = re.compile(rb'^\s*(\[\s*\{|\{\s*")')


def _text_holds_json(paths: Sequence[Any]) -> list[bool]:
    """Which delimited-text files (.txt, .csv, .tsv, .dat) hold JSON, not a table.

    Port of ``.text_holds_json()``: a jsPsych result saved as .txt read as a table was
    a one-row table of thousands of columns. Only the first 256 bytes are read.
    """
    out: list[bool] = []
    for p in paths:
        ok = False
        if p is not None and isinstance(p, str | os.PathLike):
            ext = _file_ext(os.fspath(p)).lower()
            if ext in ("txt", "csv", "tsv", "dat") and os.path.exists(p):
                try:
                    with open(p, "rb") as fh:
                        b = fh.read(256)
                except OSError:
                    b = b""
                if b.startswith(b"\xef\xbb\xbf"):
                    b = b[3:]
                ok = _JSON_TEXT_RE.match(b.replace(b"\x00", b"")) is not None
        out.append(ok)
    return out


def _bh_is_trial_level_file(path: Any) -> bool:
    """Is a file a trial-level format (Behaverse / Inquisit / E-Prime / jsPsych)?

    Port of ``R/data_check_helpers.R::.bh_is_trial_level_file()``: E-Prime by
    content, delimited text by a one-row header read.
    """
    if isinstance(path, list | tuple):  # a character vector: only a single path
        if len(path) != 1:
            return False
        path = path[0]
    if path is None:
        return False
    p = os.fspath(path)
    if not os.path.exists(p):
        return False
    ext = _file_ext(p).lower()
    if ext in ("txt", "edat", "edat2") and _eprime_is_export(p):
        return True
    if ext not in _BH_SNIFF_EXTS:
        return False
    from metacheck.datacheck.files import _is_one_line_text

    if _is_one_line_text(p):  # one long text, no table (#908)
        return False
    # The detectors only read the column NAMES, so only the header line is read and split
    # (read.csv(nrows = 1) took time quadratic in the number of columns when the names are long,
    # 1.5 hours for one table of 12,110 columns with 250-character names; metacheck #477). A first
    # line that is blank has no names, so such a file is not trial-level.
    try:
        # the separator found most often in the header line: a .tsv or a semicolon-separated
        # .csv was split at commas, into one field
        fields = _header_fields(p, "\t" if ext == "iqdat" else None)
    except Exception:
        return False
    if not fields:
        return False
    hdr = pd.DataFrame([[None] * len(fields)], columns=pd.Index(fields, dtype=object))
    return data_check_is_behaverse(hdr) or data_check_is_inquisit(hdr) or data_check_is_jspsych(hdr)


#: How much of a file the header sniff reads. ``read.csv(nrows = 1)`` only
#: looks at the header and the first data line, so a prefix cut at a line end
#: gives the same result as the whole file.
_SNIFF_BYTES = 1 << 20


def _utf8_bom_connection(raw: bytes, complete: bool) -> bytes:
    """The bytes R reads through ``file(path, encoding = "UTF-8-BOM")``.

    The connection drops a leading byte-order mark and stops at the first
    invalid UTF-8 sequence ("invalid input found on input connection"),
    keeping what it had read up to that byte. *complete* says whether *raw*
    is the whole file (else a trailing partial line is dropped first).
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    if not complete:
        cut = max(raw.rfind(b"\n"), raw.rfind(b"\r"))
        raw = raw[: cut + 1] if cut >= 0 else raw
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raw = raw[: e.start]
    return raw


def _header_fields(path: str, sep: str | None) -> list[str]:
    """The fields of a file's first line, as R's ``scan()`` splits it.

    The line is read through ``file(path, encoding = "UTF-8-BOM")``
    (:func:`_utf8_bom_connection`): a leading byte-order mark goes, and reading stops at invalid
    UTF-8. A blank first line, or an empty file, has no fields.
    """
    import csv

    chunks: list[bytes] = []
    with open(path, "rb") as fh:
        while True:
            block = fh.read(_SNIFF_BYTES)
            if not block:
                break
            chunks.append(block)
            if b"\n" in block or b"\r" in block:
                break
    raw = _utf8_bom_connection(b"".join(chunks), complete=True)
    if not raw:
        return []
    text = raw.decode("utf-8")
    line = re.split(r"\r\n|\n|\r", text, maxsplit=1)[0]
    if line == "":
        return []
    if sep is None:
        # the most frequent of comma, tab and semicolon (the first on a tie)
        counts = [line.count(s) for s in (",", "\t", ";")]
        sep = (",", "\t", ";")[counts.index(max(counts))]
    rows = list(csv.reader([line], delimiter=sep, quotechar='"', doublequote=True))
    return rows[0] if rows else []


def _names(df: Any) -> list[str]:
    return [str(c) for c in df.columns]


_BH_CHANNELS = (
    "response_numeric",
    "response_time",
    "response_validation_time",
    "trial_index",
    "response_option_index",
    "stimulus_type",
)


def data_check_is_behaverse(df: Any) -> bool:
    """Is *df* a native Behaverse tidy (or wide-pivot) export?

    Port of ``R/data_check_helpers.R::data_check_is_behaverse()``.
    """
    if df is None or df.shape[1] == 0:
        return False
    nm = _names(df)
    if "instrument_id" in nm and any(c in nm for c in _BH_CHANNELS):
        return True
    return any(grepl("_response_numeric_i[0-9]+$", nm)) and any(
        grepl("_(response_time|trial_index)_i[0-9]+$", nm)
    )


def data_check_is_inquisit(df: Any) -> bool:
    """Is *df* a Millisecond Inquisit ``.iqdat`` export?

    Port of ``R/data_check_helpers.R::data_check_is_inquisit()``.
    """
    if df is None or df.shape[1] == 0:
        return False
    nm = {c.lower() for c in _names(df)}
    return sum(1 for c in ("subject", "blockcode", "trialcode", "latency") if c in nm) >= 3


def data_check_is_jspsych(df: Any) -> bool:
    """Is *df* a jsPsych export (``trial_type``, ``rt`` and a trial counter)?

    Port of ``R/data_check_helpers.R::data_check_is_jspsych()``.
    """
    if df is None or df.shape[1] == 0:
        return False
    nm = _names(df)
    return (
        "trial_type" in nm
        and "rt" in nm
        and any(c in nm for c in ("trial_index", "time_elapsed", "internal_node_id"))
    )


def data_check_is_psychopy(df: Any) -> bool:
    """Is *df* a PsychoPy Builder export (loop/timing suffixes or run metadata)?

    Port of ``R/data_check_helpers.R::data_check_is_psychopy()``.
    """
    if df is None or df.shape[1] == 0:
        return False
    nm = _names(df)
    return (
        any(grepl("[.]this(N|Index|RepN|TrialN)$", nm))
        or any(grepl("[.](started|stopped)$", nm))
        or any(c in nm for c in ("psychopyVersion", "frameRate", "expName"))
    )
