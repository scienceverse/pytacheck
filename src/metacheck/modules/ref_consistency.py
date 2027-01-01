"""Reference Consistency (port of ``inst/modules/ref_consistency.R``)."""

from __future__ import annotations

import numbers
from typing import Any, Literal

import numpy as np
import pandas as pd

from metacheck.module import module

__all__ = ["ref_consistency"]

_KEYS = ["paper_id", "bib_id"]

_REPORT = {
    "yellow": (
        "At least one citation could not be linked to a bibliography entry, or at least one "
        "bibliography entry has no citation linked to it"
    ),
    "green": (
        "All cross-references were in the bibliography and bibliography entries were "
        "cross-referenced in the text"
    ),
    "na": "No bibliography entries were detected",
}

_CAVEAT = (
    "This module relies on the references and citations having been read correctly from the "
    "file. Anything it flags may be a false positive, so check it against the paper."
)


def _key_kind(s: pd.Series) -> str:
    """The vctrs type class of a join key: ``chr``, ``num``, ``lgl`` or ``unspecified``.

    vctrs checks types even for zero-row or all-NA keys (a character column of
    NAs still refuses an integer key), but R's logical ``NA`` joins anything, so
    only untyped missing values (an object column without values, an all-NaN
    numpy float column, an all-NA logical column) are "unspecified".
    """
    dt = s.dtype
    if pd.api.types.is_object_dtype(dt):
        kinds = {
            "lgl"
            if isinstance(v, bool | np.bool_)
            else "num"
            if isinstance(v, numbers.Number)
            else "chr"
            for v in s.dropna().tolist()
        }
        if not kinds:
            return "unspecified"
        return "chr" if "chr" in kinds else "num" if "num" in kinds else "lgl"
    if (
        len(s)
        and not s.notna().any()
        and (pd.api.types.is_bool_dtype(dt) or (isinstance(dt, np.dtype) and dt.kind == "f"))
    ):
        return "unspecified"  # NaN-filled or logical NA; typed string/Int64 keep their type
    if pd.api.types.is_bool_dtype(dt):
        return "lgl"
    return "num" if pd.api.types.is_numeric_dtype(dt) else "chr"


def _align_key(x: pd.DataFrame, y: pd.DataFrame, key: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Give *key* one dtype on both sides, as a dplyr join does.

    dplyr joins integer, double and logical keys, but refuses a character key
    against a numeric or logical one (``Can't join `x$bib_id` with `y$bib_id`
    due to incompatible types.``), e.g. character ``xref_id``s.
    """
    kinds = {_key_kind(x[key]), _key_kind(y[key])}
    if "chr" in kinds and kinds & {"num", "lgl"}:
        raise TypeError(f"Can't join `x${key}` with `y${key}` due to incompatible types.")
    dx, dy = x[key].dtype, y[key].dtype
    if dx == dy:
        return x, y
    num = pd.api.types.is_numeric_dtype
    target: Literal["Float64", "Int64", "string"]
    if num(dx) and num(dy):
        target = "Float64" if "float" in str(dx).lower() or "float" in str(dy).lower() else "Int64"
    else:
        target = "string"
    x = x.assign(**{key: x[key].astype(target)})
    y = y.assign(**{key: y[key].astype(target)})
    return x, y


def _full_join(x: pd.DataFrame, y: pd.DataFrame, by: list[str]) -> tuple[pd.DataFrame, pd.Series]:
    """``dplyr::full_join()``: x's rows (with matches) then y's unmatched rows, in order.

    Also returns which rows came from *y* alone (no match in *x*).
    """
    from metacheck._r.frames import bind_rows

    for k in by:
        x, y = _align_key(x, y, k)
    left = x.merge(y, on=by, how="left", sort=False)
    matched = y.merge(x.loc[:, by].drop_duplicates(), on=by, how="left", indicator=True)
    y_only = matched.loc[matched["_merge"] == "left_only"].drop(columns="_merge")
    out = bind_rows([left, y_only])
    out = out.loc[:, list(left.columns)].reset_index(drop=True)
    from_y = pd.Series([False] * len(left) + [True] * len(y_only), dtype=bool)
    return out, from_y


def _flag_counts(table: pd.DataFrame, flag: pd.Series, papers: pd.Series) -> pd.Series:
    """``count(table, paper_id, x = flag) |> pivot_wider(...)``, keeping only ``x_TRUE``.

    Per paper: the number of flagged rows, 0 for a paper whose rows are all
    unflagged and NA for a paper with no rows (``module_run()``'s ``na_replace``
    makes it 0). metacheck's ``pivot_wider()`` makes no ``_TRUE`` column when
    no row has the flag, so the ``n_missing``/``n_extra`` columns came and went
    with the input (U115); here they are always there.
    """
    counts = flag.astype(int).groupby(table["paper_id"], sort=False, dropna=False).sum()
    values = [int(counts[p]) if p in counts.index else pd.NA for p in papers.tolist()]
    return pd.Series(values, index=papers.index, dtype="Int64")


@module(
    title="Reference Consistency",
    description="Check if all references are cited and all citations are referenced",
    details="""
        This module is currently under development and should not be relied on until we have increased the accuracy of the reference labeling while importing papers. It has a high false-positive rate because grobid (the PDF-importing tool) tends to miss some references and falsely identify some text as citations.
    """,
    keywords=["reference"],
    author=["Lisa DeBruine <lisa.debruine@glasgow.ac.uk>"],
    params={
        "paper": "a paper object or paperlist object",
        "llm": (
            "whether this check may use the language model (TRUE or FALSE); the default "
            "copies the global setting `llm_use()`. This check calls no model itself, so "
            "the value has no effect yet"
        ),
    },
)
def ref_consistency(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Port of ``inst/modules/ref_consistency.R::ref_consistency()``."""
    from metacheck._r.frames import count
    from metacheck.io.bibr12 import _bibr12_paper_ids
    from metacheck.papers.tables import (
        as_paper_list,
        empty_paper_table,
        paper_id,
        paper_table,
        ref_table,
    )
    from metacheck.report import scroll_table
    from metacheck.report.blocks import _ref_shown

    # detailed table of results ----
    refs = ref_table(paper)
    bibs = refs.loc[:, ["paper_id", "bib_id", "text"]].rename(columns={"text": "reference"})
    # one row per reference: ref_table() repeats a reference for each of its
    # bib_match rows, which inflated n_bib and n_extra (U114)
    bibs = bibs.loc[~bibs.duplicated(subset=_KEYS).to_numpy(dtype=bool)].reset_index(drop=True)
    xref_all = paper_table(paper, "xref")
    text = paper_table(paper, "text")
    if len(as_paper_list(paper)) == 0:
        # an empty paper list has no tables at all: no references, no citations
        # (metacheck stops in ref_table(), U79)
        xref_all = empty_paper_table("xref")
        text = empty_paper_table("text")
    elif len(xref_all.columns) == 0:
        # a paper list with no xref tables at all: dplyr::select() would fail on it
        raise ValueError(
            "Can't select columns that don't exist.\n✖ Column `paper_id` doesn't exist."
        )
    # bibr 12.x papers cite a reference with a "bib" xref whose target_id is
    # the bib_id (their xref_id is the row's own key)
    v12 = xref_all["paper_id"].isin(_bibr12_paper_ids(paper)).to_numpy(dtype=bool)
    if v12.any():
        xref_all = xref_all.copy()
        if v12.all():
            # R's `xref_id[v12] <- target_id[v12]` takes target_id's type
            xref_all["xref_id"] = xref_all["target_id"]
        elif xref_all["xref_id"].dtype == xref_all["target_id"].dtype:
            xref_all["xref_id"] = xref_all["xref_id"].where(~v12, xref_all["target_id"])
        else:
            # different types (R coerces both to the more general one)
            xref_all["xref_id"] = xref_all["xref_id"].astype(object)
            xref_all.loc[v12, "xref_id"] = xref_all.loc[v12, "target_id"].astype(object)
    xref_type = xref_all["xref_type"]
    # In the older formats a citation is a "bibr" xref in Grobid TEI and a "bib" xref in
    # bibr exports (whose xref_id is the bib_id); metacheck keeps only "bibr", so every
    # reference of an older bibr export was "not cross-referenced" (U207)
    is_bib = np.where(
        v12,
        xref_type.isin(["bib"]).to_numpy(dtype=bool),
        xref_type.isin(["bib", "bibr"]).to_numpy(dtype=bool),
    )
    xrefs = xref_all.loc[is_bib, ["paper_id", "xref_id", "contents", "text_id"]].rename(
        columns={"xref_id": "bib_id"}
    )
    xrefs = xrefs.reset_index(drop=True)

    # Anti-join bibs and xrefs on (paper_id, bib_id): only uncited bibs (extra)
    # and unreferenced xrefs (missing) remain, preserving bibs order then xrefs order.
    from metacheck._r.frames import bind_rows

    bibs_a, xrefs_a = bibs, xrefs
    for k in _KEYS:
        bibs_a, xrefs_a = _align_key(bibs_a, xrefs_a, k)
    bib_keys = [
        (None if pd.isna(p) else p, None if pd.isna(b) else b)
        for p, b in zip(bibs_a["paper_id"].tolist(), bibs_a["bib_id"].tolist(), strict=True)
    ]
    xref_keys = [
        (None if pd.isna(p) else p, None if pd.isna(b) else b)
        for p, b in zip(xrefs_a["paper_id"].tolist(), xrefs_a["bib_id"].tolist(), strict=True)
    ]
    xref_key_set = set(xref_keys)
    bib_key_set = set(bib_keys)
    extra_idx = [i for i, k in enumerate(bib_keys) if k not in xref_key_set]
    missing_idx = [i for i, k in enumerate(xref_keys) if k not in bib_key_set]

    extra_df = bibs_a.iloc[extra_idx].reset_index(drop=True)
    missing_df = xrefs_a.iloc[missing_idx].reset_index(drop=True)
    # 1-based row index into each paper's xrefs (matches R `xref = row_number(), .by = paper_id`)
    if len(xrefs_a):
        per_paper_row: list[int] = []
        seen_counts: dict[Any, int] = {}
        for pid_v in xrefs_a["paper_id"].tolist():
            c = seen_counts.get(pid_v, 0) + 1
            seen_counts[pid_v] = c
            per_paper_row.append(c)
        missing_xref_idx = [per_paper_row[i] for i in missing_idx]
    else:
        missing_xref_idx = []
    if len(extra_df) and len(missing_df):
        extra_df = extra_df.assign(xref=pd.Series([pd.NA] * len(extra_df), dtype="Int64"))
        missing_df = missing_df.assign(xref=pd.Series(missing_xref_idx, dtype="Int64"))
        table = bind_rows([extra_df, missing_df])
    elif len(extra_df):
        table = extra_df.copy()
        table["contents"] = pd.Series([pd.NA] * len(table), dtype=xrefs_a["contents"].dtype)
        table["text_id"] = pd.Series([pd.NA] * len(table), dtype=xrefs_a["text_id"].dtype)
        table["xref"] = pd.Series([pd.NA] * len(table), dtype="Int64")
    elif len(missing_df):
        table = missing_df.copy()
        table["reference"] = pd.Series([pd.NA] * len(table), dtype=bibs_a["reference"].dtype)
        table["xref"] = pd.Series(missing_xref_idx, dtype="Int64")
    else:
        table = pd.DataFrame(
            {
                "paper_id": pd.Series([], dtype=bibs_a["paper_id"].dtype),
                "bib_id": pd.Series([], dtype=bibs_a["bib_id"].dtype),
                "reference": pd.Series([], dtype=bibs_a["reference"].dtype),
                "contents": pd.Series([], dtype=xrefs_a["contents"].dtype),
                "text_id": pd.Series([], dtype=xrefs_a["text_id"].dtype),
                "xref": pd.Series([], dtype="Int64"),
            }
        )
    table = table.loc[
        :, ["paper_id", "bib_id", "reference", "contents", "text_id", "xref"]
    ].reset_index(drop=True)
    missing = np.array([False] * len(extra_idx) + [True] * len(missing_idx), dtype=bool)
    text = text.loc[:, ["paper_id", "text_id", "text"]]
    table, text = _align_key(table, text, "text_id")
    if len(missing_idx) and table["text_id"].notna().any():
        wanted_pids = set(table.loc[missing, "paper_id"].dropna().tolist())
        wanted_tids = set(table.loc[missing, "text_id"].dropna().tolist())
        text_sub = text.loc[
            text["paper_id"].isin(wanted_pids).to_numpy(dtype=bool)
            & text["text_id"].isin(wanted_tids).to_numpy(dtype=bool)
        ]
        table = table.merge(text_sub, on=["paper_id", "text_id"], how="left", sort=False)
    else:
        text_dtype = text["text"].dtype if "text" in text.columns else pd.StringDtype()
        table["text"] = pd.Series([pd.NA] * len(table), dtype=text_dtype)
    table = table.drop(columns="text_id")

    # Resolve unlinked citations/references by author+year or number before reporting (#716)
    from metacheck.modules._ref_unlinked import ref_unlinked

    papers_list = list(as_paper_list(paper))
    status = ["report"] * len(table)
    if len(table):
        tbl_pids = table["paper_id"].astype(str).tolist()
        for p in papers_list:
            pid_s = str(p.paper_id)
            at = [idx for idx, pv in enumerate(tbl_pids) if pv == pid_s]
            if not at:
                continue
            sub_rows = table.iloc[at].reset_index(drop=True)
            sub_miss = [bool(missing[idx]) for idx in at]
            sub_xrefs = xrefs.loc[xrefs["paper_id"].astype(str) == pid_s].reset_index(drop=True)
            sub_status = ref_unlinked(p, sub_rows, sub_miss, sub_xrefs)
            for idx, st in zip(at, sub_status, strict=True):
                status[idx] = st

    table = table.drop(columns="xref")
    matched_mask = np.array([s == "found" for s in status], dtype=bool)
    unread_mask = np.array([s == "unread" for s in status], dtype=bool)
    report_mask = np.array([s == "report" for s in status], dtype=bool)
    matched = table.loc[matched_mask].reset_index(drop=True)
    unread = table.loc[unread_mask].reset_index(drop=True)
    n_cites = int((matched_mask & missing).sum())
    n_left_out = sum(s == "not a citation" for s in status)
    table = table.loc[report_mask].reset_index(drop=True)
    missing = missing[report_mask]

    # summary_table ----
    nbibs = count(bibs, "paper_id", name="n_bib")
    nxrefs = count(xrefs, "paper_id", name="n_xrefs")
    nmatched = count(matched, "paper_id", name="n_matched")
    nunread = count(unread, "paper_id", name="n_unread")
    summary_table = pd.DataFrame({"paper_id": pd.Series(paper_id(paper), dtype="string")})
    for part in (nbibs, nxrefs):
        part = part.assign(paper_id=part["paper_id"].astype("string"))
        summary_table = summary_table.merge(part, on="paper_id", how="left", sort=False)
    is_missing = pd.Series(missing, index=table.index, dtype=bool)
    for name, flag in (
        ("n_missing", is_missing),
        ("n_extra", ~is_missing),
    ):
        summary_table[name] = _flag_counts(table, flag, summary_table["paper_id"])
    for part in (nmatched, nunread):
        part = part.assign(paper_id=part["paper_id"].astype("string"))
        summary_table = summary_table.merge(part, on="paper_id", how="left", sort=False)
    for col_z in ("n_missing", "n_extra", "n_matched", "n_unread"):
        summary_table[col_z] = summary_table[col_z].fillna(0).astype("Int64")

    # traffic light ----
    from collections.abc import Mapping

    from metacheck.papers.extraction import extraction_meta, references_incomplete

    single_incomplete = len(papers_list) == 1 and references_incomplete(papers_list[0])
    if len(bibs) == 0 or (len(table) == 0 and len(unread) == len(bibs)):
        tl = "na"
    elif len(table) > 0:
        # yellow, not red: in the Meta-Psychology run it was red for 146 of 149 papers, mostly
        # for faults of the PDF conversion (#695, point 2)
        tl = "info" if single_incomplete else "yellow"
    else:
        tl = "green"

    # report ----
    reference = _ref_shown(table["reference"], table, paper)
    report_table = pd.DataFrame(
        {
            "bib_id": table["bib_id"],
            "type": pd.Series(
                ["missing" if v else "extra" for v in missing.tolist()],
                index=table.index,
                dtype="string",
            ),
            "contents": table["contents"],
            "reference or sentence": reference.where(reference.notna(), table["text"]),
        }
    )
    notes: list[str] = []
    if len(matched) > 0:
        n_ref_m = len(matched) - n_cites
        notes.append(
            f"The link between citation and reference was not read for {n_cites} "
            f"citation{'' if n_cites == 1 else 's'} and {n_ref_m} "
            f"reference{'' if n_ref_m == 1 else 's'}, but we found the other half by authors "
            "and year, or by number; these are not listed."
        )
    if n_left_out > 0:
        notes.append(
            f"We left out {n_left_out} text{'' if n_left_out == 1 else 's'} marked as a "
            "citation: a date, a personal communication, or without a year or a number."
        )
    for p in papers_list:
        if references_incomplete(p):
            notes.append(
                "**Extraction note:** Reference extraction was flagged as incomplete; "
                "missing or uncited references may reflect extraction limits."
            )
        # Check declared info.ref_count against extracted bib rows
        info = p.get("info")
        if isinstance(info, pd.DataFrame) and "ref_count" in info.columns and len(info):
            rc = info["ref_count"].iloc[0]
            if rc is not None and not pd.isna(rc):
                declared_n = int(rc)
                extracted_n = int((bibs["paper_id"].astype(str) == str(p.paper_id)).sum())
                if declared_n > 0 and extracted_n < declared_n:
                    notes.append(
                        f"**Completeness note:** Document metadata declares {declared_n} "
                        f"references, but {extracted_n} were extracted."
                    )
        # Surface citation_linking diagnostics receipt when present (opt-in include_diagnostics)
        ext = extraction_meta(p)
        diag = ext.get("diagnostics")
        linking = diag.get("citation_linking") if isinstance(diag, Mapping) else None
        if isinstance(linking, Mapping):
            cands = linking.get("candidates")
            if isinstance(cands, list) and cands:
                rejected = [
                    c for c in cands if isinstance(c, Mapping) and c.get("accepted") is False
                ]
                if rejected:
                    reasons: dict[str, int] = {}
                    for candidate in rejected:
                        for r in candidate.get("rejection_reasons") or []:
                            reasons[str(r)] = reasons.get(str(r), 0) + 1
                    top = ", ".join(
                        f"{k} ({v})" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])[:3]
                    )
                    detail = f" (reasons: {top})" if top else ""
                    notes.append(
                        f"**Citation linking diagnostics:** {len(rejected)} of {len(cands)} "
                        f"inline citation candidate(s) were not linked to a reference{detail}."
                    )

    report_text: list[Any] = [_CAVEAT, *notes, scroll_table(report_table)]
    if len(unread) > 0:
        unread_ref = _ref_shown(unread["reference"], unread, paper)
        report_text.append(
            f"We could not check whether {len(unread)} "
            f"reference{' is' if len(unread) == 1 else 's are'} cited, because the year, or an "
            "author's name in Latin letters, was not read:"
        )
        report_text.append(
            scroll_table(pd.DataFrame({"bib_id": unread["bib_id"], "reference": unread_ref}))
        )
    if single_incomplete and tl == "info":
        summary_text = (
            "Reference extraction was incomplete; consistency mismatches may reflect extraction "
            "limits."
        )
    elif tl == "na" and len(bibs) > 0:
        summary_text = (
            "The bibliography could not be checked, because the year, or an author's name in "
            "Latin letters, was not read for any of its entries"
        )
    elif tl == "green" and len(unread) > 0:
        summary_text = (
            "All cross-references were in the bibliography and bibliography entries that could "
            "be checked were cross-referenced in the text"
        )
    else:
        summary_text = _REPORT[tl]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "report": report_text,
        "summary_text": summary_text,
    }
