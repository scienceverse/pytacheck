"""Match statistics reported ONLY in a results table's cells.

Port of ``R/match-table.R``: the table-side counterpart to
:mod:`metacheck.statout.match_reported`'s text-based matching. A table row
(``paper.table["contents"]``, parsed from Grobid's ``<table>`` -- see
:func:`metacheck.io.grobid._tei_table_contents`) has no anchor words or
sentence boundaries, so its cells are typed with a 5-tier fallback:

1. HEADER typing: ``_stat_family()`` on the column's own header text (the last
   ``" / "``-joined segment of a folded multi-row header);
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
from html.parser import HTMLParser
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


_P_TITLE_RX = re.compile(r"(?:p|p[-. ]?values?|sig\.?)", re.IGNORECASE)


def _table_header_family(header: list[Any]) -> list[str | None]:
    """The family of each column of a table, read from its header.

    Port of ``R/stat_helpers.R::.table_header_family()``. A header of several rows is one text,
    "title / name". The last part, the column's own name, decides; where that name is no
    statistic, a title that is nothing but the name of a p-value does ("P-value" printed over
    the columns "Cut", "Linear" and "Quad").
    """
    from metacheck.statout.match_reported import _stat_family_one

    families = [_stat_family_one(_last_segment(h)) for h in header]
    for i, h in enumerate(header):
        titles = strsplit(as_str(h) or "", " / ", fixed=True)[:-1]
        if families[i] is None and any(_P_TITLE_RX.fullmatch(trimws(t)) for t in titles):
            families[i] = "p"
    return families


_SCHEMA_VERSION_RX = re.compile(r"\d+(?:[.-]\d+)*")


def _table_contents_depths(paper: Any) -> list[Any]:
    """How many rows of each table's ``contents`` are its header, in the order of ``paper_table()``.

    Port of ``R/text-extractors.R::.table_contents_depths()``. Since export schema 12.7 bibr joins
    the header rows in the first row of ``contents`` ("Unadjusted / p"), and ``header_rows`` counts
    the rows they take in ``html``. In older files it counts rows of ``contents``. Each paper of
    a list goes by its own schema version.
    """
    from metacheck.core.doc import table_frame
    from metacheck.papers.tables import as_paper_list

    def table(p: Any, name: str) -> Any:
        # (from its JSON records while the paper has them, so that it keeps them)
        frame = table_frame(p, name)
        return p.get(name) if frame is None else frame

    depths: list[Any] = []
    for p in as_paper_list(paper):
        tables = table(p, "table")
        if not isinstance(tables, pd.DataFrame):
            continue
        if "header_rows" in tables and _joins_no_header_rows(table(p, "info")):
            depths += tables["header_rows"].tolist()
        else:
            depths += [1] * len(tables)
    return depths


def _joins_no_header_rows(info: Any) -> bool:
    """Is this the ``info`` table of an export older than schema 12.7?"""
    if not isinstance(info, pd.DataFrame) or info.empty or "schema_version" not in info:
        return False
    version = as_str(info["schema_version"].iloc[0]) or ""
    if not _SCHEMA_VERSION_RX.fullmatch(version):
        return False
    return tuple(map(int, re.split("[.-]", version))) < (12, 7)


def _table_split_header(
    rows: list[list[Any]], header_rows: Any = None
) -> tuple[list[str | None], list[list[Any]]]:
    """Split a table's rows into its header and its data rows.

    Port of ``R/text-extractors.R::.table_split_header()``. *header_rows* is how many rows are the
    header (:func:`_table_contents_depths`); a missing one is 1. The labels of a column in
    several header rows are joined with ``" / "``, without a repeat of the one above.
    """
    n = 1 if is_missing(header_rows) else int(header_rows)
    if n <= 1 or n >= len(rows):
        return [as_str(cell) for cell in rows[0]], rows[1:]
    header: list[str | None] = []
    for col in range(max(len(r) for r in rows[:n])):
        labels = [trimws(as_str(r[col]) or "") for r in rows[:n] if col < len(r)]
        header.append(" / ".join(label for label, _ in groupby(filter(None, labels))))
    return header, rows[n:]


def _table_typed_cells(
    content: Any, caption: Any, header_rows: Any = None
) -> list[list[dict[str, Any]]]:
    """Type every cell in a table's data rows (tiers 1-3).

    Port of ``R/match-table.R::.table_typed_cells()``. Returns one list per
    data row of ``col``/``family``/``name``/``value``/``dec``/``censored``
    dicts, one per cell that resolved to SOME family; untyped cells (a genuine
    label column) are dropped.
    """
    from metacheck.statout.match_reported import _norm_interval, _norm_value

    rows = _as_rows(content)
    if rows is None or len(rows) < 2:
        return []
    header, data_rows = _table_split_header(rows, header_rows)
    w = len(header)

    hdr_last = [_last_segment(h) for h in header]
    hdr_fam = _table_header_family(header)
    # an NA header segment is NOT ambiguous (nzchar(NA) is TRUE in R)
    ambiguous = [False if h is None else _table_header_ambiguous(h) for h in hdr_last]
    cap_fam = _table_caption_family(caption)

    out_rows: list[list[dict[str, Any]]] = []
    for cells in data_rows:
        n = min(len(cells), w)
        out: list[dict[str, Any]] = []
        for i in range(n):
            ci = i + 1
            raw = as_str(cells[i])
            val = None if raw is None else trimws(raw)
            if val == "":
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


def _table_matrix_cols(content: Any) -> list[int]:
    """Column indices (1-based) of a symmetric-matrix-shaped table.

    Port of ``R/match-table.R::.table_matrix_cols()``: the header columns
    whose last ``" / "`` segment is a bare running number (``"1."``,
    ``"2"``); empty unless there are at least two of them.
    """
    rows = _as_rows(content)
    if rows is None or len(rows) < 2:
        return []
    last_seg = [_last_segment(h, trim=True) for h in rows[0]]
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
    table_id: Any, content: Any, caption: Any, header_rows: Any = None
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
    header, data_rows = _table_split_header(rows, header_rows)
    matrix_cols = set(_table_matrix_cols([header, *data_rows]))
    typed = _table_typed_cells(rows, caption, header_rows)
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


class _HtmlTableParser(HTMLParser):
    """Parse HTML ``<table>`` rows, expanding ``colspan``/``rowspan`` and tracking ``<thead>``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[tuple[list[tuple[str, int, int, bool]], bool]] = []
        self._in_thead = 0
        self._in_tr = False
        self._in_cell = False
        self._cell_is_th = False
        self._cell_colspan = 1
        self._cell_rowspan = 1
        self._cell_parts: list[str] = []
        self._cur_cells: list[tuple[str, int, int, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "thead":
            self._in_thead += 1
        elif t == "tr":
            self._in_tr = True
            self._cur_cells = []
        elif t in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._cell_is_th = t == "th"
            ad = {k.lower(): v for k, v in attrs}
            self._cell_colspan = self._parse_span(ad.get("colspan"))
            self._cell_rowspan = self._parse_span(ad.get("rowspan"))
            self._cell_parts = []
        elif t == "br" and self._in_cell:
            self._cell_parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "thead":
            self._in_thead = max(0, self._in_thead - 1)
        elif t in ("td", "th") and self._in_cell:
            txt = re.sub(r"\s+", " ", "".join(self._cell_parts)).strip()
            self._cur_cells.append((txt, self._cell_colspan, self._cell_rowspan, self._cell_is_th))
            self._in_cell = False
            self._cell_parts = []
        elif t == "tr" and self._in_tr:
            if self._cur_cells:
                self.rows.append((self._cur_cells, self._in_thead > 0))
            self._in_tr = False
            self._cur_cells = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_parts.append(data)

    @staticmethod
    def _parse_span(raw: str | None) -> int:
        if raw is None:
            return 1
        try:
            v = int(raw.strip())
            return v if v >= 1 else 1
        except ValueError:
            return 1


def _table_html_contents(html: Any) -> tuple[list[list[str]], int] | None:
    """Parse an HTML ``<table>`` fragment into ``(rows, header_rows)`` when ``contents`` is empty.

    Mirrors ``R/match-table.R::.table_html_contents()``: expands ``colspan`` /
    ``rowspan`` across header and body cells, and drops repeated ``<thead>``
    rows from multi-page continued HTML tables.
    """
    if not isinstance(html, str) or "<tr" not in html.lower():
        return None
    parser = _HtmlTableParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return None
    if len(parser.rows) < 2:
        return None

    spans: dict[int, tuple[int, str]] = {}
    out_rows: list[list[str]] = []
    in_thead: list[bool] = []
    all_th: list[bool] = []
    seen_body = False

    for raw_cells, tr_thead in parser.rows:
        if tr_thead and seen_body:
            spans.clear()
            continue
        if not tr_thead:
            seen_body = True
        row: list[str] = []
        col = 0

        def _drain_spans(target_row: list[str] = row) -> None:
            nonlocal col
            while col in spans:
                rem, txt = spans[col]
                target_row.append(txt)
                if rem <= 1:
                    del spans[col]
                else:
                    spans[col] = (rem - 1, txt)
                col += 1

        _drain_spans()
        for txt, cs, rs, _ in raw_cells:
            _drain_spans()
            for off in range(cs):
                c_idx = col + off
                row.append(txt)
                if rs > 1:
                    spans[c_idx] = (rs - 1, txt)
            col += cs
        if spans:
            max_sp = max(spans)
            while col <= max_sp:
                if col in spans:
                    rem, txt = spans[col]
                    row.append(txt)
                    if rem <= 1:
                        del spans[col]
                    else:
                        spans[col] = (rem - 1, txt)
                else:
                    row.append("")
                col += 1
        out_rows.append(row)
        in_thead.append(tr_thead)
        all_th.append(all(is_th for _, _, _, is_th in raw_cells))

    if len(out_rows) < 2:
        return None
    width = max(len(r) for r in out_rows)
    if width == 0:
        return None
    out_rows = [r + [""] * (width - len(r)) for r in out_rows]

    if in_thead[0]:
        n_hdr = sum(1 for _ in next(groupby(in_thead))[1])
    elif all_th[0]:
        n_hdr = sum(1 for _ in next(groupby(all_th))[1])
    else:
        n_hdr = 1
    if n_hdr >= len(out_rows):
        n_hdr = 1
    return out_rows, n_hdr


def _table_effective_contents(
    tab: pd.DataFrame, i: int, default_depth: Any = 1
) -> tuple[list[list[Any]], Any] | None:
    """Return ``(rows, header_rows)`` for table row *i*, falling back to ``table.html``."""
    ct = tab["contents"].iloc[i] if "contents" in tab.columns else None
    rows = _as_rows(ct)
    if rows is not None and len(rows) >= 2:
        return rows, default_depth
    if "html" in tab.columns:
        parsed = _table_html_contents(tab["html"].iloc[i])
        if parsed is not None:
            html_rows, html_hdr = parsed
            depth: Any = html_hdr
            if "header_rows" in tab.columns:
                raw_hr = _scalar(tab["header_rows"].iloc[i])
                if isinstance(raw_hr, int | float) and 1 <= int(raw_hr) < len(html_rows):
                    depth = int(raw_hr)
            return html_rows, depth
    return None


def _table_numbers(tab: pd.DataFrame) -> list[int]:
    """Internal table numbers for both the text and typed views of a row.

    Keep the first use of each ID within a paper. Give missing and repeated IDs
    the first free numbers in document order, reserving even the IDs used later.
    """
    pids = tab["paper_id"].tolist() if "paper_id" in tab else [None] * len(tab)
    tids = tab["table_id"].tolist() if "table_id" in tab else [None] * len(tab)
    numbers: list[int] = []
    for _, tables in groupby(zip(pids, tids, strict=True), key=lambda pair: pair[0]):
        ids = [None if is_missing(t) else int(t) for _, t in tables]
        reserved = set(ids)
        free = (n for n in range(1, len(ids) + 1) if n not in reserved)
        seen: set[int] = set()
        for tid in ids:
            if tid is None or tid in seen:
                tid = next(free)
            numbers.append(tid)
            seen.add(tid)
    return numbers


def _table_tests(paper: Any) -> list[dict[str, Any]]:
    """Build reported-test elements from a paper's table contents (or HTML fallback).

    Port of ``R/match-table.R::.table_tests()``: for every table with parsed
    ``contents`` (or ``html`` when ``contents`` is empty), types each cell
    (header, caption, value shape), then bundles a row's typed cells into one
    test -- or, for a matrix-shaped table, each matrix cell into its own test.
    Used by :func:`~metacheck.statout.match_reported.match_reported_output` with
    ``include_tables=True``.
    """
    tab = paper.get("table") if hasattr(paper, "get") else None
    if (
        not isinstance(tab, pd.DataFrame)
        or len(tab) == 0
        or not ({"contents", "html"} & set(tab.columns))
    ):
        return []
    from metacheck.io.bibr12 import is_bibr12

    has_sid = "section_id" in tab.columns
    section_ids = tab["section_id"].tolist() if has_sid else [None] * len(tab)
    numbers = _table_numbers(tab)
    v12 = is_bibr12(paper)
    captions = tab["caption"].tolist() if "caption" in tab.columns else [None] * len(tab)
    depths = _table_contents_depths(paper)
    out: list[dict[str, Any]] = []
    for i in range(len(tab)):
        eff = _table_effective_contents(tab, i, depths[i])
        if eff is None:
            continue
        content, depth = eff
        caption = _scalar(captions[i])
        if not v12 and (caption is None or caption == "") and has_sid:
            caption = _table_caption(paper, _scalar(section_ids[i]))
        out.extend(_table_tests_one(numbers[i], content, caption, depth))
    return out
