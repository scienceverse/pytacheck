"""Match statistics reported ONLY in a results table's cells.

Port of ``R/match-table.R``: the table-side counterpart to
:mod:`metacheck.statout.match_reported`'s text-based matching. A table row
(``paper.table["contents"]``, parsed from Grobid's ``<table>`` -- see
:func:`metacheck.io.grobid._tei_table_contents`) has no anchor words or
sentence boundaries, so its cells are typed with a 5-tier fallback:

1. HEADER typing: ``_table_header_families()`` on the column's own label and
   explicit p-value headings shared by adjacent groups;
2. CAPTION typing: for a truly ambiguous header (blank, a bare running number,
   a dash), the table's caption keyword ("correlation", "regression", ...);
3. VALUE-SHAPE typing: a bracketed interval (``"[.16, .29]"``) is a CI whatever
   its header says (tried first);
4. ROW-AS-TEST: every typed cell of one data row is bundled into ONE test;
5. REPEATED-MATRIX fallback: in a symmetric-matrix-shaped table (numbered
   column headers, e.g. a correlation matrix) each matrix cell is its own
   single-value test.

Column indices (``col``, :func:`_table_matrix_cols`) are 1-based, as in R.
"""

from __future__ import annotations

import re
from itertools import groupby
from typing import Any

import numpy as np
import pandas as pd

from metacheck._r import grepl, regextract, strsplit, sub, trimws
from metacheck._values import as_str, is_missing

__all__: list[str] = []

_INT_MAX = 2**31 - 1


def _tolower(s: str) -> str:
    if s.isascii():
        return s.lower()
    out = []
    for c in s:
        low = c.lower()
        out.append(low if len(low) == 1 else low[0])
    return "".join(out)


def _scalar(x: Any) -> Any:
    if is_missing(x):
        return None
    if isinstance(x, np.generic):
        return x.item()
    return x


def _as_rows(content: Any) -> list[list[Any]] | None:
    """A table ``contents`` cell (R list of character vectors) as Python rows."""
    if content is None:
        return None
    if isinstance(content, np.ndarray):
        content = content.tolist()
    if not isinstance(content, list | tuple):
        return None
    rows = []
    for r in content:
        if isinstance(r, np.ndarray):
            r = r.tolist()
        if isinstance(r, str) or not isinstance(r, list | tuple):
            r = [r]
        rows.append(list(r))
    return rows


def _table_caption_family(caption: Any) -> str | None:
    """The statistic family a table's CAPTION suggests for ambiguous columns.

    Port of ``R/match-table.R::.table_caption_family()``: ``"r"`` for a
    correlation table, ``"b"`` for regression/coefficients, ``"alpha"`` for
    reliability, ``"mean"`` for descriptives; ``None`` (R ``NA``) otherwise.
    """
    if caption is None:
        caption = ""
    cap_s = as_str(caption)
    if cap_s is None:
        return None
    cap = _tolower(cap_s)
    if cap == "":
        return None
    if grepl("correlat", cap):
        return "r"
    if grepl("regression|coefficient|fixed.effect", cap):
        return "b"
    if grepl("reliabilit|cronbach|internal consist", cap):
        return "alpha"
    if grepl("descriptive|means? and standard", cap):
        return "mean"
    return None


def _table_caption(paper: Any, section_id: Any) -> str | None:
    """The caption text for a table, looked up via ``paper.text``.

    Port of ``R/match-table.R::.table_caption()``: the text rows sharing the
    table's ``section_id`` (Grobid's figDesc), pasted with spaces; ``None``
    (R ``NA``) when there is none.
    """
    if is_missing(section_id):
        return None
    txt = paper.get("text") if hasattr(paper, "get") else None
    if not isinstance(txt, pd.DataFrame) or len(txt) == 0:
        return None
    if "section_id" not in txt.columns:
        return None
    sid = txt["section_id"]
    hit = (sid == section_id).fillna(False).astype(bool) & sid.notna()
    if not hit.any():
        return None
    if "text" not in txt.columns:
        return ""  # paste(NULL, collapse = " ")
    texts = txt["text"][hit].tolist()
    return " ".join("NA" if is_missing(t) else str(t) for t in texts)


def _table_header_ambiguous(header: Any) -> bool:
    """Is a column header ambiguous (blank, a bare running number, a dash)?

    Port of ``R/match-table.R::.table_header_ambiguous()``.
    """
    if header is None:
        header = ""
    h_s = as_str(header)
    if h_s is None:
        return False  # nzchar(NA) is TRUE and grepl(NA) FALSE
    h = trimws(h_s)
    return h == "" or bool(grepl(r"^[0-9]+\.?$|^-+$", h))


def _last_segment(h: Any, trim: bool = False) -> str | None:
    """The last ``" / "``-joined segment (``strsplit(..., fixed = TRUE)``)."""
    s = as_str(h)
    if s is None:
        return None
    if trim:
        s = trimws(s)
    parts = strsplit(s, " / ", fixed=True)
    return parts[-1] if parts else ""


_PLAIN_COMPARISON = str.maketrans({"≤": "<", "≥": ">", "=": None})
_THEAD_RX = re.compile(r"<thead\b[^>]*>(.*?)</thead>", re.IGNORECASE | re.DOTALL)
_TR_RX = re.compile(r"<tr\b", re.IGNORECASE)
_SCHEMA_VER_RX = re.compile(r"^\s*(\d+)(?:\.(\d+))?")


def _schema_ge_126(paper: Any) -> bool:
    info = paper.get("info")
    if not isinstance(info, pd.DataFrame) or info.empty or "schema_version" not in info:
        return False
    val = info["schema_version"].iloc[0]
    if val is None or pd.isna(val):
        return False
    m = _SCHEMA_VER_RX.match(str(val))
    if m is None:
        return False
    return (int(m.group(1)), int(m.group(2) or 0)) >= (12, 6)


def _row_effective_header_depth(content: Any, depth: Any, html: Any, schema_flattened: bool) -> Any:
    """Resolve effective header depth for one table's ``contents`` grid.

    When HTML ``<tr>`` counts are present, detect whether ``contents`` is
    already flattened directly from row counts (covering bibr 12.0+ and
    protecting JATS-extras unflattened fallbacks). Fall back to numeric
    ``schema_version >= 12.6`` only when HTML is absent or uninformative.
    """
    rows = _as_rows(content)
    n_rows = len(rows) if rows is not None else 0

    raw_h: int | None = None
    if depth is not None and not isinstance(depth, bool):
        try:
            if not pd.isna(depth):
                n = int(depth)
                if n >= 1:
                    raw_h = n
        except (TypeError, ValueError):
            pass

    html_thead_h: int | None = None
    n_tr = 0
    if isinstance(html, str) and "<tr" in html.lower():
        n_tr = len(_TR_RX.findall(html))
        if "<thead" in html.lower():
            m = _THEAD_RX.search(html)
            if m is not None:
                c = len(_TR_RX.findall(m.group(1)))
                if c >= 1:
                    html_thead_h = c

    effective_raw = raw_h if raw_h is not None else (html_thead_h or 1)
    if effective_raw <= 1:
        return 1 if raw_h == 1 else depth

    if n_tr > 0 and n_rows > 0:
        if n_rows == n_tr:
            return effective_raw
        if n_rows <= n_tr - effective_raw + 1:
            return 1

    return 1 if schema_flattened else effective_raw


def _contents_header_rows(paper: Any, tables: pd.DataFrame) -> list[Any]:
    """Effective header depth per row of *tables*, aligned by position."""
    from metacheck.papers.model import PaperList

    n = len(tables)
    if n == 0:
        return []
    depths = tables["header_rows"].tolist() if "header_rows" in tables else [None] * n
    contents = tables["contents"].tolist() if "contents" in tables else [None] * n
    htmls = tables["html"].tolist() if "html" in tables else [None] * n

    if not isinstance(paper, PaperList):
        schema_flags = [_schema_ge_126(paper)] * n
    else:
        pos_flags: list[bool] = []
        for p in paper:
            pt = p.get("table")
            cnt = len(pt) if isinstance(pt, pd.DataFrame) else 0
            if cnt:
                pos_flags.extend([_schema_ge_126(p)] * cnt)
        if len(pos_flags) == n:
            schema_flags = pos_flags
        else:
            by_id = {str(p.paper_id): _schema_ge_126(p) for p in paper}
            pids = tables["paper_id"].tolist() if "paper_id" in tables else [None] * n
            schema_flags = [by_id.get(str(pid), False) for pid in pids]

    return [
        _row_effective_header_depth(ct, d, h, sf)
        for ct, d, h, sf in zip(contents, depths, htmls, schema_flags, strict=True)
    ]


def _header_row_count(n_rows: int, header_rows: Any = None, html: Any = None) -> int:
    """How many leading rows of *rows* form the table header (default 1)."""
    if n_rows < 2:
        return 1
    if header_rows is not None and not isinstance(header_rows, bool):
        try:
            if not pd.isna(header_rows):
                n = int(header_rows)
                if 1 <= n < n_rows:
                    return n
        except (TypeError, ValueError):
            pass
    if isinstance(html, str) and "<thead" in html.lower():
        m = _THEAD_RX.search(html)
        if m is not None:
            n = len(_TR_RX.findall(m.group(1)))
            if 1 <= n < n_rows:
                return n
    return 1


def _split_table_header(
    rows: list[list[Any]], header_rows: Any = None, html: Any = None
) -> tuple[list[Any], list[list[Any]]]:
    """Split *rows* into ``(combined_header, data_rows)`` honoring multi-row headers.

    When *header_rows* (or ``<thead>`` in *html*) indicates 2+ header rows, each
    column combines its non-empty labels across those rows with ``" / "`` (dropping
    adjacent duplicate spanners), matching the existing ``_last_segment()`` format.
    """
    n_hdr = _header_row_count(len(rows), header_rows=header_rows, html=html)
    if n_hdr <= 1:
        return rows[0], rows[1:]
    hdr_block = rows[:n_hdr]
    w = max((len(r) for r in hdr_block), default=0)
    combined: list[Any] = []
    for col in range(w):
        parts: list[str] = []
        for r in hdr_block:
            if col >= len(r):
                continue
            raw = as_str(r[col])
            if raw is None:
                continue
            s = trimws(raw)
            if not s:
                continue
            if parts and parts[-1].lower() == s.lower():
                continue
            parts.append(s)
        combined.append(" / ".join(parts) if parts else None)
    return combined, rows[n_hdr:]


_ADJUSTED_P = r"(?:adj(?:\. ?| )|adjusted[- ])p(?:[- .]values?)?"
_P_LABEL = rf"(?:valor(?:es)?(?: de)?[- ]p|p[- ]values?|{_ADJUSTED_P})"
_P_LEAF = re.compile(_P_LABEL)
_P_PARENT = re.compile(rf"p|(?:(?:[a-z0-9-]+ )?test )?{_P_LABEL}")
_GROUP_LABEL = re.compile(r"[a-z]{3,} group|group (?:[0-9]{1,3}[a-z]?|[a-z][0-9]{0,2}|[ivx]{1,4})")
_CI_P_HEADER = re.compile(rf"(?:(?:90|95|99) ?% ?)?ci(?:[,;]| and| &)? (?:p|{_P_LABEL})")
_BOUND = r"([-–]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+))"
_CI_P_CELL = re.compile(
    rf"{_BOUND}\s*[-–—]\s*{_BOUND}\s+((?:[<>=≤≥]\s*)?(?:0?\.[0-9]+|1\.0+"
    r"|[0-9](?:\.[0-9]+)?\s*(?:[eE]|[x×]\s*10\s*\^?)\s*-\s*[0-9]+))\s*[*∗†‡]*"
)


def _ci_p_parts(cell: str) -> tuple[str, str, str] | None:
    """Split only a complete interval and a separate p-value, as printed."""
    m = _CI_P_CELL.fullmatch(cell.replace("\u2212", "-"))
    if m is None:
        return None
    lower, upper = (bound.replace("–", "-") for bound in m.group(1, 2))
    return (lower, upper, m[3]) if float(lower) <= float(upper) else None


def _heading_keys(heading: Any) -> list[str]:
    """The parts of a " / "-joined heading for comparing: lower case, single spaces, plain hyphens.

    The parts come first: the hyphen that ends "Pre- / Adj.p" does not belong to the slash.
    """
    parts = " ".join((as_str(heading) or "").lower().split()).split(" / ")
    return [re.sub(r" *[-\u2010-\u2015\u2212] *", "-", part) for part in parts]


def _table_header_families(header: list[Any]) -> list[str | None]:
    """Keep general statistic matching on the leaf. Parent labels may contain prose.

    Only inherit an explicit p-value heading when it spans adjacent group columns with at
    least two different labels, none of which names a statistic itself. Preserve the original
    header for display and matching.
    """
    from metacheck.statout.match_reported import _stat_family_one

    families: list[str | None] = []
    labels: list[str] = []
    shared: list[tuple[str, ...] | None] = []  # the p-value heading a group column stands under
    for cell in header:
        family = _stat_family_one((as_str(cell) or "").rpartition(" / ")[2])
        *parents, label = _heading_keys(cell)
        if _CI_P_HEADER.fullmatch(label):
            family = "ci_p"  # Internal only. The cell must confirm both statistics.
        elif _P_LEAF.fullmatch(label):
            family = "p"
        group = family is None and parents and _GROUP_LABEL.fullmatch(label)
        families.append(family)
        labels.append(label)
        shared.append(tuple(parents) if group and _P_PARENT.fullmatch(parents[-1]) else None)
    start = 0
    for parent, run in groupby(shared):
        end = start + len(list(run))
        if parent and len(set(labels[start:end])) > 1:
            families[start:end] = ["p"] * (end - start)
        start = end
    return families


def _panel_header(header: list[Any], spanners: list[Any], leaves: list[Any]) -> list[Any] | None:
    """The header of a later panel whose *leaves* repeat every label of *header*, in any order.

    *spanners* is the row above. A column without a spanner has a blank or its own label there.
    At least two different spanners must cover two or more columns each.
    """
    if not len(spanners) == len(leaves) == len(header):
        return None
    keys = [_heading_keys(leaf)[-1] for leaf in leaves[1:]]
    if sorted(keys) != sorted(_heading_keys(h)[-1] for h in header[1:]):
        return None
    above = [" / ".join(_heading_keys(s)) for s in spanners[1:]]
    above = ["" if s == key else s for s, key in zip(above, keys, strict=True)]
    runs = [(s, len(list(run))) for s, run in groupby(above) if s]
    if not all(any(ch.isalpha() for ch in s) for s, _ in runs):
        return None
    if len({s for s, columns in runs if columns > 1}) < 2:
        return None
    names = [(as_str(leaf) or "").strip() for leaf in leaves[1:]]
    groups = [
        (as_str(s) or "").strip() if key else "" for s, key in zip(spanners[1:], above, strict=True)
    ]
    # a blank first heading keeps the row labels' own: blank would be typed by the caption
    first = leaves[0] if _heading_keys(leaves[0]) != [""] else header[0]
    return [first, *(f"{g} / {n}" if g else n for g, n in zip(groups, names, strict=True))]


def _table_row_headers(
    header: list[Any], data: list[list[Any]]
) -> list[tuple[list[Any], list[str | None]] | None]:
    """The header in force at each data row, or None for a row that is itself a heading.

    A later panel can print the same statistics in another order under new spanners. Its two
    heading rows hold no values. Row positions stay as printed.
    """
    families = _table_header_families(header)
    repeats = sum(family in ("p", "ci_p") for family in families[1:]) > 1
    out: list[tuple[list[Any], list[str | None]] | None] = []
    for i, row in enumerate(data):
        panel = _panel_header(header, data[i - 1], row) if repeats and i else None
        if panel is None:
            out.append((header, families))
        else:
            header, families = panel, _table_header_families(panel)
            out[-1:] = [None, None]
    return out


def _table_typed_cells(
    content: Any,
    caption: Any,
    *,
    header_rows: Any = None,
    html: Any = None,
) -> list[list[dict[str, Any]]]:
    """Type every cell in a table's data rows (tiers 1-3).

    Port of ``R/match-table.R::.table_typed_cells()``. Returns one list per
    data row of ``col``/``family``/``name``/``value``/``dec``/``censored``
    dicts, one per cell that resolved to SOME family; untyped cells (a genuine
    label column) are dropped.
    """
    from metacheck.statout.match_reported import (
        _norm_interval,
        _norm_value,
    )

    rows = _as_rows(content)
    if rows is None or len(rows) < 2:
        return []
    header, data_rows = _split_table_header(rows, header_rows=header_rows, html=html)
    if not data_rows:
        return []
    w = len(header)

    cap_fam = _table_caption_family(caption)

    out_rows: list[list[dict[str, Any]]] = []
    previous = None
    for cells, current in zip(data_rows, _table_row_headers(header, data_rows), strict=True):
        if current is None:  # a later panel's heading
            out_rows.append([])
            continue
        header, hdr_fam = current
        if header is not previous:
            hdr_last = [_last_segment(h) for h in header]
            ambiguous = [h is not None and _table_header_ambiguous(h) for h in hdr_last]
            previous = header
        n = min(len(cells), w)
        out: list[dict[str, Any]] = []
        for i in range(n):
            ci = i + 1
            raw = as_str(cells[i])
            val = None if raw is None else trimws(raw)
            if not val:
                continue
            if hdr_fam[i] == "ci_p" and (parts := _ci_p_parts(val)):
                for family, token in zip(("ci_lower", "ci_upper", "p"), parts, strict=True):
                    # _norm_value() reads "<" and ">" only
                    number = _norm_value(token.translate(_PLAIN_COMPARISON))
                    out.append(
                        {
                            "col": ci,
                            "family": family,
                            "name": header[i] if family == "p" else family,
                            "value": number["num"],
                            "dec": number["dec"],
                            "censored": number["censored"],
                        }
                    )
                continue
            # Tier 3 (value-shape) first: a bracketed CI is unambiguous.
            ivl = _norm_interval(val)
            if ivl is not None:
                lo, hi = ivl["lo"], ivl["hi"]
                out.append(
                    {
                        "col": ci,
                        "family": "ci_lower",
                        "name": "ci_lower",
                        "value": lo["num"],
                        "dec": lo["dec"],
                        "censored": "",
                    }
                )
                out.append(
                    {
                        "col": ci,
                        "family": "ci_upper",
                        "name": "ci_upper",
                        "value": hi["num"],
                        "dec": hi["dec"],
                        "censored": "",
                    }
                )
                continue
            if hdr_fam[i] == "ci_p":
                continue
            if hdr_fam[i] is not None:
                fam = hdr_fam[i]
            elif ambiguous[i]:
                fam = cap_fam
            else:
                continue
            if fam is None:
                continue
            # A cell must look like an actual VALUE, not merely start with a digit.
            # (the true minus sign and the en dash count as a sign: a cell that began
            # with one was dropped here, although _norm_value() reads it)
            if val is None or not grepl("^[<>]?\\s*[-+\u2212\u2013]?[0-9.]", val):
                continue
            nv = _norm_value(val)
            if nv["num"] is None:
                continue
            # Reject "4. Neuroticism"-shaped cells: a numeric prefix followed
            # by a word.
            stripped = sub(r"^[<>]?\s*", "", val)
            consumed = regextract("^[-+\u2212\u2013]?[0-9.,]+", stripped) or ""
            remainder = stripped[len(consumed) :]
            if trimws(remainder) != "" and grepl("[a-zA-Z]{2,}", remainder):
                continue
            out.append(
                {
                    "col": ci,
                    "family": fam,
                    "name": header[i] if not ambiguous[i] else fam,
                    "value": nv["num"],
                    "dec": nv["dec"],
                    "censored": nv["censored"],
                }
            )
        out_rows.append(out)
    return out_rows


def _table_matrix_cols(content: Any, *, header_rows: Any = None, html: Any = None) -> list[int]:
    """Column indices (1-based) of a symmetric-matrix-shaped table.

    Port of ``R/match-table.R::.table_matrix_cols()``: the header columns
    whose last ``" / "`` segment is a bare running number (``"1."``,
    ``"2"``); empty unless there are at least two of them.
    """
    rows = _as_rows(content)
    if rows is None or len(rows) < 2:
        return []
    header, _ = _split_table_header(rows, header_rows=header_rows, html=html)
    last_seg = [_last_segment(h, trim=True) for h in header]
    num_cols = [i + 1 for i, s in enumerate(last_seg) if s is not None and grepl(r"^[0-9]+\.?$", s)]
    if len(num_cols) < 2:
        return []
    return num_cols


def _neg_id(x: Any) -> Any:
    """``-(x)`` with R integer overflow (-> NA) for integer inputs."""
    if x is None:
        return None
    if isinstance(x, int) and abs(x) > _INT_MAX:
        return None
    return -x


def _table_tests_one(
    table_id: Any,
    content: Any,
    caption: Any,
    *,
    header_rows: Any = None,
    html: Any = None,
) -> list[dict[str, Any]]:
    """Build ``match_reported_output()``'s test shape from ONE table.

    Port of ``R/match-table.R::.table_tests_one()``: tier 4 (a data row's
    non-matrix cells as one test, ``text_id = -(table_id * 1000000 + row)``)
    plus tier 5 (each matrix cell its own single-value test,
    ``text_id = -(table_id * 1000000 + row * 1000 + i)``); ``grp_id`` is 1.
    """
    rows = _as_rows(content)
    if rows is None or len(rows) < 2:
        return []
    matrix_cols = set(_table_matrix_cols(rows, header_rows=header_rows, html=html))
    typed = _table_typed_cells(rows, caption, header_rows=header_rows, html=html)
    tid_base = _scalar(table_id)
    tests: list[dict[str, Any]] = []
    for ri, comps in enumerate(typed, start=1):
        if not comps:
            continue
        tid = None if tid_base is None else _neg_id(tid_base * 1000000 + ri)
        in_matrix = [c["col"] in matrix_cols for c in comps]
        row_comps = [c for c, m in zip(comps, in_matrix, strict=True) if not m]
        matrix_comps = [c for c, m in zip(comps, in_matrix, strict=True) if m]
        if row_comps:
            tests.append(
                {
                    "text_id": tid,
                    "grp_id": 1,
                    "components": [{k: v for k, v in c.items() if k != "col"} for c in row_comps],
                }
            )
        for mi, c in enumerate(matrix_comps, start=1):
            mtid = None if tid_base is None else _neg_id(tid_base * 1000000 + ri * 1000 + mi)
            tests.append(
                {
                    "text_id": mtid,
                    "grp_id": 1,
                    "components": [{k: v for k, v in c.items() if k != "col"}],
                }
            )
    return tests


def _table_tests(paper: Any) -> list[dict[str, Any]]:
    """Build reported-test elements from a paper's table contents.

    Port of ``R/match-table.R::.table_tests()``: for every table with parsed
    ``contents``, types each cell (header, caption, value shape), then bundles
    a row's typed cells into one test -- or, for a matrix-shaped table, each
    matrix cell into its own test. Used by
    :func:`~metacheck.statout.match_reported.match_reported_output` with
    ``include_tables=True``.
    """
    tab = paper.get("table") if hasattr(paper, "get") else None
    if not isinstance(tab, pd.DataFrame) or len(tab) == 0 or "contents" not in tab.columns:
        return []
    from metacheck.io.bibr12 import is_bibr12

    contents = tab["contents"].tolist()
    has_sid = "section_id" in tab.columns
    has_tid = "table_id" in tab.columns
    section_ids = tab["section_id"].tolist() if has_sid else [None] * len(tab)
    # a table without a table_id is numbered by its position (R's -(NULL *
    # 1000000L + ri) is integer(0), which fails match_reported_output(); U142)
    table_ids = tab["table_id"].tolist() if has_tid else list(range(1, len(tab) + 1))
    # The table's own caption. Older papers from Grobid have no caption
    # column: their caption is the text rows sharing the table's section_id
    # (Grobid's figDesc); R reads only those text rows for any paper that is
    # not bibr 12.x, ignoring a caption column the table has (U143). In a
    # 12.x paper section_id is the section the table is printed in, so the
    # caption column is the only source. Without a section_id column the
    # caption is unknown (R fails, dropping every table test; U142).
    v12 = is_bibr12(paper)
    captions = tab["caption"].tolist() if "caption" in tab.columns else [None] * len(tab)
    header_rows_col = _contents_header_rows(paper, tab)
    html_col = tab["html"].tolist() if "html" in tab.columns else [None] * len(tab)
    out: list[dict[str, Any]] = []
    for i in range(len(tab)):
        content = contents[i]
        if content is None:
            continue
        caption = _scalar(captions[i])
        if not v12 and (caption is None or caption == "") and has_sid:
            caption = _table_caption(paper, _scalar(section_ids[i]))
        out.extend(
            _table_tests_one(
                table_ids[i],
                content,
                caption,
                header_rows=_scalar(header_rows_col[i]),
                html=_scalar(html_col[i]),
            )
        )
    return out
