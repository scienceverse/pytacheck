"""Cross-paper tables: ``paper_table()``, ``ref_table()``, ``paper_id()``."""

from __future__ import annotations

import re
import threading
from collections.abc import Sequence
from typing import Any, cast

import pandas as pd

from metacheck._r.frames import bind_rows
from metacheck._values import as_float, is_missing
from metacheck.core.known_hosts import unbreak_known_hosts as _unbreak_known_hosts
from metacheck.papers.ids import resolve
from metacheck.papers.model import Paper, PaperList, is_paper_list
from metacheck.papers.schema import empty_table, records_to_frame, table_names

__all__ = ["as_paper_list", "empty_paper_table", "paper_id", "paper_table", "ref_table"]


def as_paper_list(paper: Any) -> PaperList:
    """Wrap a single paper in a :class:`PaperList`; validate the argument.

    Papers of a list that share an ID get distinct ones (F6, :func:`~metacheck.papers.ids.resolve`).
    """
    if isinstance(paper, PaperList):
        return resolve(paper, stacklevel=4)
    if isinstance(paper, Paper):
        return PaperList([paper])
    if is_paper_list(paper):
        values = paper.values() if isinstance(paper, dict) else paper
        return resolve(PaperList(values), stacklevel=4)
    raise TypeError("paper must be a paper or paperlist object.")


def _columns_of(p: Paper, table: str) -> list[str] | None:
    """Columns *table* would have for *p*, or ``None`` when it is not a table."""
    raw = p._raw_records(table)
    if raw is not None:
        return list(raw[1])
    value = p.get(table)
    if value is None and table in p:
        return [c for c, _ in _schema_cols(table)]
    if isinstance(value, pd.DataFrame):
        return list(value.columns)
    return None


def _schema_cols(table: str) -> list[tuple[str, str]]:
    """The columns of the empty table ``paper()`` creates for *table*."""
    from metacheck.papers.schema import base_table_columns

    return list(base_table_columns(table))


def paper_table(paper: Any, table: str, cols: Sequence[str] | None = None) -> pd.DataFrame:
    """Concatenate *table* across papers, adding a ``paper_id`` column.

    Equivalent to ``paper_table(paper, table, cols)``: ``paper_id`` is added
    as the last column of each paper's table (or overwritten in place when
    the table already has one), tables are row-bound with ``bind_rows``
    semantics, and ``cols`` (plus ``paper_id``) selects columns in that order.
    """
    papers = as_paper_list(paper)
    # An empty paper list has no tables to bind: its result had no columns, and joins
    # on paper_id and string functions on text stopped nearly every module (U79).
    # An empty paper's tables are typed and have no rows (the info table of an empty
    # paper has one row, which is left out: there is no paper).
    no_papers = len(papers) == 0
    if no_papers:
        from metacheck.papers.io import paper as _paper

        papers = PaperList([_paper()])

    fast = (
        len(papers) > 1
        and table in table_names()
        and all(p._raw_records(table) is not None or table not in p for p in papers)
    )
    if len(papers) == 1:
        p0 = papers[0]
        from metacheck.core.scope import derived_cache

        cache = derived_cache()
        ckey = None
        if cache is not None and not no_papers:
            ckey = (
                "_paper_table",
                id(p0),
                p0._generation,
                p0.paper_id,
                table,
                id(p0._tables.get(table)),
                p0._lazy.get(table),
            )
            hit = cache.get(ckey)
            if isinstance(hit, pd.DataFrame):
                merged = hit.copy(deep=False)
                if cols is not None:
                    wanted = [*cols, "paper_id"]
                    keep = [c for c in dict.fromkeys(wanted) if c in merged.columns]
                    merged = merged.loc[:, keep]
                return merged.reset_index(drop=True)
        merged = _one_table(p0, table)
        if table == "text" and "text" in merged.columns:
            merged = _unbreak_known_hosts(merged)
        if cache is not None and ckey is not None:
            cache[ckey] = merged
            merged = merged.copy(deep=False)
        if no_papers:
            merged = merged.iloc[0:0]
        if cols is not None:
            wanted = [*cols, "paper_id"]
            keep = [c for c in dict.fromkeys(wanted) if c in merged.columns]
            merged = merged.loc[:, keep]
        return merged.reset_index(drop=True)
    elif fast and any(p._raw_records(table) is not None for p in papers):
        merged = _fast_concat(papers, table)
    else:
        from metacheck._dtypes import STRING as _STRING_DTYPE

        frames = []
        for p in papers:
            x = p.get(table)
            if isinstance(x, pd.DataFrame):
                x = x.copy(deep=False)
                x["paper_id"] = pd.Series([p.paper_id] * len(x), index=x.index, dtype=_STRING_DTYPE)
                frames.append(x)
        merged = bind_rows(frames) if frames else pd.DataFrame()

    if no_papers:
        merged = merged.iloc[0:0]
    # the names of known sites broken by a line-end hyphen, joined (metacheck #695, point 4)
    if table == "text" and "text" in merged.columns:
        merged = _unbreak_known_hosts(merged)
    if cols is not None:
        wanted = [*cols, "paper_id"]
        keep = [c for c in dict.fromkeys(wanted) if c in merged.columns]
        merged = merged.loc[:, keep]
    return merged.reset_index(drop=True)


def _one_table(p: Paper, table: str) -> pd.DataFrame:
    """*table* of one paper plus ``paper_id``: from the typed columns of its JSON
    records while it has them (its table is not built), else its own table as a
    copy-on-write view."""
    from metacheck._dtypes import STRING as _STRING_DTYPE
    from metacheck.core.doc import table_frame  # the core imports papers.model

    fast = table_frame(p, table)
    if fast is not None:
        return fast
    x = p.get(table)
    if not isinstance(x, pd.DataFrame):
        return pd.DataFrame()
    if x.columns.is_unique:
        cols: dict[str, Any] = {c: x[c] for c in x.columns if c != "paper_id"}
        cols["paper_id"] = pd.Series([p.paper_id] * len(x), index=x.index, dtype=_STRING_DTYPE)
        return pd.DataFrame(cols, index=x.index)
    x = x.copy(deep=False)
    x["paper_id"] = pd.Series([p.paper_id] * len(x), index=x.index, dtype=_STRING_DTYPE)
    return x


def _fast_concat(papers: PaperList, table: str) -> pd.DataFrame:
    """Build the concatenated table straight from each paper's JSON records."""
    order: dict[str, None] = {}
    records: list[dict[str, Any]] = []
    empty_schema = False
    for p in papers:
        raw = p._raw_records(table)
        if raw is None:
            if table in p:
                empty_schema = True
                for c, _ in _schema_cols(table):
                    order.setdefault(c, None)
                order.setdefault("paper_id", None)
            continue
        recs, columns = raw
        for c in columns:
            order.setdefault(c, None)
        order.setdefault("paper_id", None)
        pid = p.paper_id
        for r in recs:
            row = dict(r)
            row["paper_id"] = pid
            records.append(row)
    if not records and empty_schema:
        from metacheck._dtypes import STRING as _STRING_DTYPE

        frame = empty_table(table)
        frame["paper_id"] = pd.Series([], dtype=_STRING_DTYPE)
        return frame.loc[:, list(order)]
    from metacheck._dtypes import STRING as _STRING_DTYPE

    frame = records_to_frame(table, records, list(order))
    frame["paper_id"] = frame["paper_id"].astype(_STRING_DTYPE)
    return frame


def paper_id(paper: Any) -> list[str]:
    """IDs of the papers (``paper_id()``): each paper's own ID.

    A paper (or every paper of a list) with a valid ``paper_id`` (a non-empty
    string) gives that ID once. Otherwise the IDs come from the ``info``
    tables, ``paper_table(paper, "info", "paper_id")``, once per row; only the
    rows are counted (building the table costs more than every module's use of
    it). metacheck 0.3 always took them from the info tables, so a paper whose
    info table has no rows had no ID (U102).
    """
    papers = as_paper_list(paper)
    if len(papers) > 0 and all(_valid_id(p.paper_id) for p in papers):
        return [str(p.paper_id) for p in papers]
    ids: list[str] = []
    for p in papers:
        rows = _info_rows(p)
        if rows is None or not isinstance(p.paper_id, str):
            return _paper_id_table(paper)
        ids += [p.paper_id] * rows
    return ids


def _paper_links(paper: Any) -> pd.DataFrame:
    """Port of ``R/paper.R::.paper_links()``: the links marked in a paper.

    The url table with the address first and without ``url_id``, ``start`` and
    ``end``, for the functions that look for links to one site (``osf_links()``, ...).
    Those three columns differ between a marked link and the same address found in
    the text, so a link that is both was listed twice; and with ``url_id`` first, a
    function reading the address from the first column read the row number.
    """
    return paper_table(paper, "url", ["href", "link_text", "text_id"])


_NOTICE_KINDS = (
    (re.compile(r"^(correction|corrigend|errat)"), "a correction notice"),
    (re.compile(r"^addend"), "an addendum"),
    (re.compile(r"^(partial[-_])?retraction"), "a retraction notice"),
    (re.compile(r"^expression[-_]of[-_]concern"), "an expression of concern"),
)

_RELATED_NOTICE_KINDS = {
    "corrects": "a correction notice",
    "retracts": "a retraction notice",
    "expression_of_concern_for": "an expression of concern",
}


def _match_notice_kind(value: Any) -> str | None:
    if value is None or value is pd.NA or (isinstance(value, float) and value != value):
        return None
    t = str(value).strip().lower()
    if not t:
        return None
    for rx, kind in _NOTICE_KINDS:
        if rx.search(t):
            return kind
    return None


def _paper_notice(paper: Any) -> dict[str, str | None]:
    """Port of ``R/paper.R::.paper_notice()``: what kind of notice each paper is.

    Checks ``info.article_type`` (publisher XML) first, then ``related``
    (``corrects``/``retracts``/``expression_of_concern_for``) when
    ``article_type`` is absent. Returns "a correction notice", "an addendum",
    "a retraction notice", "an expression of concern", or ``None`` per paper ID.
    notice", "an expression of concern", or ``None`` per paper ID.
    """
    from metacheck.core.scope import derived_cache

    cache = derived_cache()
    nkey: Any = None
    if cache is not None:
        if isinstance(paper, Paper):
            nkey = (
                "_paper_notice",
                id(paper),
                paper._generation,
                id(paper._tables.get("info")),
                id(paper._tables.get("related")),
            )
        elif isinstance(paper, PaperList):
            nkey = (
                "_paper_notice",
                tuple(
                    (
                        id(p),
                        p._generation,
                        id(p._tables.get("info")),
                        id(p._tables.get("related")),
                    )
                    for p in paper
                ),
            )
        if nkey is not None:
            hit = cache.get(nkey)
            if isinstance(hit, dict):
                return dict(hit)

    ids = paper_id(paper)
    out: dict[str, str | None] = dict.fromkeys(ids)
    try:
        info = paper_table(paper, "info")
    except (TypeError, ValueError, KeyError):
        return out
    if {"paper_id", "article_type"} <= set(info.columns):
        types = dict(zip(info["paper_id"].tolist(), info["article_type"].tolist(), strict=True))
        for pid in out:
            kind = _match_notice_kind(types.get(pid))
            if kind is not None:
                out[pid] = kind

    # Fallback for PDFs / bibr papers without publisher article_type:
    # check related(corrects/retracts/expression_of_concern_for). Note: bibr's
    # classifier info.paper_type is handled separately by modules._paper_type (D85)
    # so open_practices/ethics_check keep distinct wording for non-research paper types.
    if any(v is None for v in out.values()):
        for p in as_paper_list(paper):
            pid = str(p.paper_id)
            if pid not in out or out[pid] is not None:
                continue
            rel = p.get("related")
            if isinstance(rel, pd.DataFrame) and "relation" in rel.columns and len(rel):
                for r in rel["relation"].tolist():
                    if isinstance(r, str) and r.lower() in _RELATED_NOTICE_KINDS:
                        out[pid] = _RELATED_NOTICE_KINDS[r.lower()]
                        break

    if cache is not None and nkey is not None:
        cache[nkey] = dict(out)
    return out


def _best_info_match_row(paper: Any) -> dict[str, Any] | None:
    """Return the best ``info_match`` row of a single ``Paper``, or ``None``.

    Prefers ``service == "crossref"`` when present, then highest ``score``.
    """
    if not isinstance(paper, Paper):
        return None
    im = paper.get("info_match")
    if not isinstance(im, pd.DataFrame) or len(im) == 0:
        return None
    rows = im.to_dict("records")

    def _rank(row: dict[Any, Any]) -> tuple[int, float]:
        svc = row.get("service")
        is_cr = 1 if isinstance(svc, str) and svc.lower() == "crossref" else 0
        sc = row.get("score")
        score = float(sc) if isinstance(sc, int | float) and not pd.isna(sc) else -1.0
        return (is_cr, score)

    best = max(rows, key=_rank)
    return {str(k): v for k, v in best.items()}


def _own_info_matches(paper: Any) -> list[dict[str, Any]]:
    """Port of ``.bibr_info_matches()``: the ``info_match`` rows that are about this very paper.

    bibr scores a successful lookup of the paper's own DOI as 1, even if the returned DOI differs,
    so both identifiers are compared (#861). The floor of 0.99 also admits the same-DOI examples in
    bibr's 12 and 13 schema fixtures. The best score comes first.
    """
    from metacheck.io.bibr12 import _bibr12_doi

    if not isinstance(paper, Paper):
        return []
    im, info = paper.get("info_match"), paper.get("info")
    if (
        not (isinstance(im, pd.DataFrame) and isinstance(info, pd.DataFrame) and len(info))
        or not {"score", "doi"} <= set(im.columns)
        or "doi" not in info.columns
    ):
        return []
    rows: list[dict[str, Any]] = [{str(k): v for k, v in r.items()} for r in im.to_dict("records")]
    own, *found = _bibr12_doi([info["doi"].iloc[0], *(r["doi"] for r in rows)])
    scores = [None if isinstance(r["score"], str | bool) else as_float(r["score"]) for r in rows]
    kept = [
        (score, row)
        for row, doi, score in zip(rows, found, scores, strict=True)
        if own is not None and doi == own and score is not None and 0.99 <= score <= 1
    ]
    return [row for _, row in sorted(kept, key=lambda k: -k[0])]


def _is_nonempty_scalar(value: Any) -> bool:
    if value is None or value is pd.NA:
        return False
    if isinstance(value, float) and value != value:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list | tuple):
        return len(value) > 0
    return True


def _paper_info_fallback(paper: Any, field: str) -> Any:
    """Read ``info.<field>`` of *paper*, falling back to ``info_match.<field>`` when absent."""
    if not isinstance(paper, Paper):
        return None
    info = paper.get("info")
    if isinstance(info, pd.DataFrame) and field in info.columns and len(info):
        val = info[field].iloc[0]
        if _is_nonempty_scalar(val):
            return val
    match = _best_info_match_row(paper)
    if match is not None and field in match and _is_nonempty_scalar(match[field]):
        return match[field]
    return None


def _paper_doi(paper: Any) -> str | None:
    """Paper DOI from ``info.doi`` or ``info_match.doi``, stripped, or ``None``."""
    val = _paper_info_fallback(paper, "doi")
    return str(val).strip() if isinstance(val, str) and val.strip() else None


def _paper_abstract(paper: Any) -> str:
    """Paper abstract from ``info.abstract`` or ``section_type == 'abstract'`` sentences."""
    if not isinstance(paper, Paper):
        return ""
    info = paper.get("info")
    if isinstance(info, pd.DataFrame) and "abstract" in info.columns and len(info):
        val = info["abstract"].iloc[0]
        if isinstance(val, str) and val.strip():
            return " ".join(val.split())
    tx = paper.get("text")
    se = paper.get("section")
    if (
        isinstance(tx, pd.DataFrame)
        and len(tx)
        and {"text", "section_id"} <= set(tx.columns)
        and isinstance(se, pd.DataFrame)
        and {"section_id", "section_type"} <= set(se.columns)
    ):
        ids = se.loc[se["section_type"] == "abstract", "section_id"].tolist()
        at = tx[tx["section_id"].isin(ids)]
        if len(at):
            if "text_id" in at.columns:
                at = at.sort_values("text_id", kind="stable", na_position="last")
            parts = [
                str(t).strip() for t in at["text"].tolist() if isinstance(t, str) and t.strip()
            ]
            return " ".join(parts)
    return ""


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _info_rows(p: Paper) -> int | None:
    """Rows of *p*'s ``info`` table (0 without one), or ``None`` if they cannot be counted."""
    raw = p._raw_records("info")
    if raw is not None:
        return len(raw[0]) if raw[1] else None
    if "info" not in p:
        return 0
    info = p.get("info")
    return len(info) if isinstance(info, pd.DataFrame) and len(info.columns) else None


def _paper_id_table(paper: Any) -> list[str]:
    info = paper_table(paper, "info", ["paper_id"])
    if "paper_id" not in info.columns:
        return []
    return [str(v) for v in info["paper_id"].tolist()]


def empty_paper_table(table: str) -> pd.DataFrame:
    """*table* with the columns of an empty paper (bibr 12.x form) and ``paper_id``, but no rows.

    What ``paper_table()`` of an empty paper list gives.
    """
    return paper_table(PaperList(), table)


def _empty_ref_table() -> pd.DataFrame:
    """The columns and types of ``ref_table()`` with no rows."""
    from metacheck._dtypes import STRING as _STRING_DTYPE

    bib = empty_table("bib")
    return pd.DataFrame(
        {
            "paper_id": pd.Series([], dtype=_STRING_DTYPE),
            "bib_id": bib["bib_id"],
            "doi": bib["doi"],
            "text": empty_table("text")["text"],
        }
    )


_REF_TABLE_LOCK = threading.RLock()
_REF_KEYS = ["paper_id", "bib_id"]


def ref_table(paper: Any) -> pd.DataFrame:
    """``ref_table()``: references with their (possibly matched) DOIs and text.

    Every reference in the paper's bib table is kept. The ``text`` is missing for one
    without a row in the paper's text: a bibr export has no ``text_id`` for a reference
    that bibr could not match to the text. A reference with several DOIs in ``bib_match``,
    or several rows in the text, has a row for each, and one whose record in ``bib_match``
    has no DOI keeps its own.

    Internal runners reuse the joined table within their trusted scope. Outside
    a run, tables may have been edited in place, so every call rebuilds it.
    """
    from metacheck.core.scope import count, derived_cache, trusted_token, watch_paper

    token = trusted_token()
    cache = derived_cache()
    if cache is None:
        count("ref_table_builds")
        return _build_ref_table(paper)
    papers = as_paper_list(paper)
    key = ("refs", tuple(id(p) for p in papers))
    with _REF_TABLE_LOCK:
        state = tuple(_ref_key(p, token) for p in papers)
        hit = cast("tuple[Any, pd.DataFrame] | None", cache.get(key))
        if hit is not None and all(
            a[:3] == b[:3]
            and all(x[0] == y[0] and x[1] is y[1] for x, y in zip(a[3], b[3], strict=True))
            for a, b in zip(hit[0], state, strict=True)
        ):
            for p in papers:
                watch_paper(p, False)
            return hit[1].copy(deep=False)
        # Build the list as a whole, preserving its joins, ordering and common types.
        result = _build_ref_table(papers)
        count("ref_table_builds")
        cache[key] = (tuple(_ref_key(p, token) for p in papers), result)
        for p in papers:
            watch_paper(p, True)
        return result.copy(deep=False)


def _ref_key(paper: Paper, token: int | None) -> tuple[Any, ...]:
    deps = []
    for name in ("bib", "bib_match", "text"):
        value = paper._tables.get(name)
        if paper._raw_records(name) is not None:
            deps.append(("raw", paper._lazy.get(name)))
        else:
            deps.append(("table", value))
    return token, paper.paper_id, paper._generation, tuple(deps)


def _build_ref_table(paper: Any) -> pd.DataFrame:
    """Build the references in their original row order and column types.

    Every reference of the bib table is kept. One without a row in the text (its ``text_id``
    is missing, or no text row has it) gets a missing text: left out, its DOI was never checked
    and its citations were reported as missing from the bibliography (U282, in metacheck until
    0.6.1.16).
    """
    if len(as_paper_list(paper)) == 0:
        # an empty paper list has no references (U79)
        return _empty_ref_table()
    cols = ["paper_id", "bib_id", "doi"]
    bib_orig = paper_table(paper, "bib", cols)
    # a paper whose reference list could not be read has a bib table without rows or
    # columns, and every reference module stopped at the join below
    if len(bib_orig) == 0:
        return _empty_ref_table()
    bib_match = paper_table(paper, "bib_match", cols)
    if len(bib_match) and "doi" in bib_match.columns and "doi" in bib_orig.columns:
        # a matched record without a DOI (of a book, say) leaves the reference its own DOI, and
        # two services that give the same DOI are one match: metacheck lost the DOI in the
        # first case, and counted and listed the reference twice in the second
        match_doi = bib_match["doi"].astype("string").str.strip().str.lower()
        known = match_doi.notna() & (match_doi != "").fillna(False)
        again = bib_match.assign(doi=match_doi).duplicated()
        bib_match = bib_match.loc[(known & ~again).to_numpy(dtype=bool)].reset_index(drop=True)
    if len(bib_match) == 0:
        bib = bib_orig
    else:
        keys = ["paper_id", "bib_id"]
        matched = bib_match[keys].drop_duplicates()
        anti = bib_orig.merge(matched, on=keys, how="left", indicator=True)
        anti = anti[anti["_merge"] == "left_only"].drop(columns="_merge")
        bib = bind_rows([anti, bib_match])
        bib = bib.sort_values(keys, kind="stable", na_position="last").reset_index(drop=True)

    bib_all = paper_table(paper, "bib")
    text_all = paper_table(paper, "text")
    # R: dplyr::inner_join(bib, text, by = c("paper_id", "text_id")) errors when a
    # join column is missing (e.g. a bib without text_id, or no text table)
    for side, df in (("x", bib_all), ("y", text_all)):
        missing = [k for k in ("paper_id", "text_id") if k not in df.columns]
        if missing:
            problem = ", ".join(f"`{k}`" for k in missing)
            raise ValueError(
                f"Join columns in `{side}` must be present in the data.\n✖ Problem with {problem}."
            )
    table = _ref_table_by_lookup(bib, bib_all, text_all)
    return _ref_table_by_join(bib, bib_all, text_all) if table is None else table


def _ref_table_by_lookup(
    bib: pd.DataFrame, bib_all: pd.DataFrame, text_all: pd.DataFrame
) -> pd.DataFrame | None:
    """The table of :func:`_ref_table_by_join` without its pandas merges.

    For tables whose IDs have the same type, when every reference has an ID; ``None`` for
    any other input.
    """
    if not (
        "bib_id" in bib.columns
        and "text" in text_all.columns
        and isinstance(text_all["text"].dtype, pd.StringDtype)
        and bib["paper_id"].dtype == bib_all["paper_id"].dtype == text_all["paper_id"].dtype
        and bib["bib_id"].dtype == bib_all["bib_id"].dtype
        and bib_all["text_id"].dtype == text_all["text_id"].dtype
    ):
        return None
    refs = list(zip(bib_all["paper_id"].tolist(), bib_all["bib_id"].tolist(), strict=True))
    if any(is_missing(v) for ref in refs for v in ref):
        return None
    lines: dict[tuple[Any, Any], list[Any]] = {}
    for pid, tid, line in zip(
        text_all["paper_id"].tolist(),
        text_all["text_id"].tolist(),
        text_all["text"].tolist(),
        strict=True,
    ):
        lines.setdefault((pid, tid), []).append(line)
    ref_text: dict[tuple[Any, Any], list[Any]] = {}
    for ref, tid in zip(refs, bib_all["text_id"].tolist(), strict=True):
        found = [] if is_missing(tid) else lines.get((ref[0], tid), [])
        ref_text.setdefault(ref, []).extend(found or [pd.NA])
    rows: list[int] = []
    texts: list[Any] = []
    for i, ref in enumerate(zip(bib["paper_id"].tolist(), bib["bib_id"].tolist(), strict=True)):
        # nothing for the matched DOI of a bib_id that is not in the reference list
        of_ref = ref_text.get(ref, [])
        rows += [i] * len(of_ref)
        texts += of_ref
    table = bib.iloc[rows].reset_index(drop=True)
    table["text"] = pd.Series(texts, dtype=text_all["text"].dtype)
    return table


def _ref_table_by_join(
    bib: pd.DataFrame, bib_all: pd.DataFrame, text_all: pd.DataFrame
) -> pd.DataFrame:
    """The references of *bib*, once for each of their rows in the text or with a missing text."""
    # a row of the text without a text_id is no reference's text, but a join matches NA with NA
    lines = text_all.dropna(subset=["text_id"]).loc[:, ["paper_id", "text_id", "text"]]
    refs = bib_all.loc[:, [*_REF_KEYS, "text_id"]]
    if refs["text_id"].isna().all():
        # a column made by hand without any value has a type that pandas does not join
        refs = refs.assign(text_id=lines["text_id"].iloc[:0].reindex(refs.index))
    # a left join keeps a reference without a row in the text
    ref_text = refs.merge(lines, on=["paper_id", "text_id"], how="left")
    # dplyr::inner_join(bib, ref_text): the matched DOI of a bib_id that is not in the reference
    # list adds no reference. pandas' own inner merge can turn the rows of a reference round
    table = bib.merge(ref_text.drop(columns="text_id"), on=_REF_KEYS, how="left", indicator=True)
    table = table.loc[(table["_merge"] == "both").to_numpy(dtype=bool)]
    return table.drop(columns="_merge").reset_index(drop=True)
