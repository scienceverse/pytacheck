"""Cross-paper tables: ``paper_table()``, ``ref_table()``, ``paper_id()``."""

from __future__ import annotations

import re
import threading
from collections.abc import Sequence
from typing import Any, cast

import pandas as pd

from metacheck._r.frames import bind_rows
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
    (re.compile(r"^(partial-)?retraction"), "a retraction notice"),
    (re.compile(r"^expression-of-concern"), "an expression of concern"),
)


def _paper_notice(paper: Any) -> dict[str, str | None]:
    """Port of ``R/paper.R::.paper_notice()``: what kind of notice each paper is.

    From the article type a publisher declares (``info.article_type``): "a correction
    notice" (correction, corrigendum, erratum), "an addendum", "a retraction notice"
    or "an expression of concern"; ``None`` for an article or a paper without a
    declared type. One value per paper, keyed by paper id. Such a notice reports no
    study, so a module asking for a statement should not count its absence against it.
    """
    from metacheck.core.scope import derived_cache

    cache = derived_cache()
    nkey: Any = None
    if cache is not None:
        if isinstance(paper, Paper):
            nkey = ("_paper_notice", id(paper), paper._generation, id(paper._tables.get("info")))
        elif isinstance(paper, PaperList):
            nkey = (
                "_paper_notice",
                tuple((id(p), p._generation, id(p._tables.get("info"))) for p in paper),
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
    if not {"paper_id", "article_type"} <= set(info.columns):
        if cache is not None and nkey is not None:
            cache[nkey] = dict(out)
        return out
    types = dict(zip(info["paper_id"].tolist(), info["article_type"].tolist(), strict=True))
    for pid in out:
        t = types.get(pid)
        if t is None or t is pd.NA or (isinstance(t, float) and t != t):
            continue
        t = str(t).lower()
        for rx, kind in _NOTICE_KINDS:
            if rx.search(t):
                out[pid] = kind
    if cache is not None and nkey is not None:
        cache[nkey] = dict(out)
    return out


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


def ref_table(paper: Any) -> pd.DataFrame:
    """``ref_table()``: references with their (possibly matched) DOIs and text.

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
    """Build the references in their original row order and column types."""
    if len(as_paper_list(paper)) == 0:
        # an empty paper list has no references; metacheck's inner_join() stops
        # because its empty tables have no paper_id or text_id column (U79)
        return _empty_ref_table()
    cols = ["paper_id", "bib_id", "doi"]
    bib_orig = paper_table(paper, "bib", cols)
    # a paper whose reference list could not be read has a bib table without rows or
    # columns, and every reference module stopped at the join below
    if len(bib_orig) == 0:
        return _empty_ref_table()
    bib_match = paper_table(paper, "bib_match", cols)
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
    # Fast direct lookup when bib_match is empty and (paper_id, bib_id) keys are unique
    # and compatible dtypes — avoids two full pandas merges.
    if (
        len(bib_match) == 0
        and {"paper_id", "bib_id", "doi"} <= set(bib_orig.columns)
        and bib_all["text_id"].dtype == text_all["text_id"].dtype
        and bib_all["paper_id"].dtype == text_all["paper_id"].dtype
        and "text" in text_all.columns
    ):
        b_pids = bib_all["paper_id"].tolist()
        b_bids = bib_all["bib_id"].tolist()
        b_tids = bib_all["text_id"].tolist()
        b_dois = bib_all["doi"].tolist()
        if not any(
            v is pd.NA or v is None or (isinstance(v, float) and v != v) for v in (*b_pids, *b_bids)
        ):
            seen_bib = set(zip(b_pids, b_bids, strict=True))
            if len(seen_bib) == len(b_pids):
                text_map: dict[tuple[Any, Any], list[Any]] = {}
                for tp, tt, tx in zip(
                    text_all["paper_id"].tolist(),
                    text_all["text_id"].tolist(),
                    text_all["text"].tolist(),
                    strict=True,
                ):
                    if (
                        tp is pd.NA
                        or tt is pd.NA
                        or tp is None
                        or tt is None
                        or (isinstance(tt, float) and tt != tt)
                    ):
                        continue
                    text_map.setdefault((tp, tt), []).append(tx)
                out_p: list[Any] = []
                out_b: list[Any] = []
                out_d: list[Any] = []
                out_t: list[Any] = []
                for p_v, b_v, t_v, d_v in zip(b_pids, b_bids, b_tids, b_dois, strict=True):
                    if t_v is pd.NA or t_v is None or (isinstance(t_v, float) and t_v != t_v):
                        continue
                    matches = text_map.get((p_v, t_v))
                    if not matches:
                        continue
                    for tx in matches:
                        out_p.append(p_v)
                        out_b.append(b_v)
                        out_d.append(d_v)
                        out_t.append(tx)
                return pd.DataFrame(
                    {
                        "paper_id": pd.Series(out_p, dtype=bib_orig["paper_id"].dtype),
                        "bib_id": pd.Series(out_b, dtype=bib_orig["bib_id"].dtype),
                        "doi": pd.Series(out_d, dtype=bib_orig["doi"].dtype),
                        "text": pd.Series(out_t, dtype=text_all["text"].dtype),
                    }
                )
    ref_text = bib_all.merge(
        text_all, on=["paper_id", "text_id"], how="inner", suffixes=(".x", ".y")
    )
    ref_text = ref_text.loc[:, ["paper_id", "bib_id", "text"]]
    return bib.merge(ref_text, on=["paper_id", "bib_id"], how="inner").reset_index(drop=True)
