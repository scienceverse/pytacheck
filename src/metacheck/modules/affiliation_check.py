"""Affiliation Check (port of ``inst/modules/affiliation_check.R``)."""

from __future__ import annotations

import contextlib
from typing import Any

import pandas as pd

from metacheck._values import is_missing
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty

__all__ = ["affiliation_check"]


def _fmt_name(row: Any, index: int) -> str:
    giv = getattr(row, "given", None)
    fam = getattr(row, "family", None)
    lit = getattr(row, "literal", None)
    if isinstance(fam, str) and fam.strip():
        parts = [giv.strip()] if isinstance(giv, str) and giv.strip() else []
        parts.append(fam.strip())
        return " ".join(parts)
    if isinstance(lit, str) and lit.strip():
        return lit.strip()
    return f"Author {index}"


def _fmt_aff(row: Any) -> str:
    txt = getattr(row, "text", None)
    if isinstance(txt, str) and txt.strip():
        return txt.strip()
    inst = getattr(row, "institution", None)
    if isinstance(inst, str) and inst.strip():
        return inst.strip()
    return ""


def _int_list(val: Any) -> list[int]:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return []
    if isinstance(val, int | float):
        return [int(val)]
    if isinstance(val, str):
        return [int(val)] if val.strip().isdigit() else []
    out: list[int] = []
    try:
        for item in val:
            if item is not None and not is_missing(item):
                with contextlib.suppress(ValueError, TypeError):
                    out.append(int(item))
    except TypeError:
        return []
    return out


@module(
    title="Affiliation Check",
    description="Check whether every listed author has an institutional affiliation in the manuscript metadata.",
    details="""
        Inspects the `author` and `affiliation` tables of a paper (as extracted by `bibr`, GROBID,
        or publisher JATS/XML). For each listed author, checks whether at least one institutional
        affiliation is linked via `affiliation$author_ids` (or `author$affiliation` when present)
        and reports any authors without an affiliation, as well as ROR identifiers when available.

        If affiliations are present in the document metadata but not linked to individual authors
        via `author_ids`, the module reports them and returns a yellow light so an editor can
        confirm that every author is covered.
    """,
    keywords=["general"],
    author=["Jakub Werner"],
    params={"paper": "a paper object or paperlist object"},
)
def affiliation_check(paper: Any) -> dict[str, Any]:
    """Check whether every listed author has an institutional affiliation."""
    from metacheck._r.base import plural
    from metacheck.papers.tables import paper_id, paper_table
    from metacheck.report import scroll_table

    if paper_is_empty(paper):
        return empty_input_result(paper)

    ids = [str(i) for i in paper_id(paper)]
    au: pd.DataFrame | None = None
    aff: pd.DataFrame | None = None
    with contextlib.suppress(Exception):
        au = paper_table(paper, "author")
    with contextlib.suppress(Exception):
        aff = paper_table(paper, "affiliation")

    rows: list[dict[str, Any]] = []
    sum_rows: list[dict[str, Any]] = []

    for pid in ids:
        au_p = (
            au[au["paper_id"].astype(str) == pid]
            if isinstance(au, pd.DataFrame) and len(au) and "paper_id" in au.columns
            else (au if isinstance(au, pd.DataFrame) and len(au) else None)
        )
        aff_p = (
            aff[aff["paper_id"].astype(str) == pid]
            if isinstance(aff, pd.DataFrame) and len(aff) and "paper_id" in aff.columns
            else (aff if isinstance(aff, pd.DataFrame) and len(aff) else None)
        )
        n_au = len(au_p) if au_p is not None else 0
        n_aff = len(aff_p) if aff_p is not None else 0

        if n_au == 0:
            sum_rows.append(
                {
                    "paper_id": pid,
                    "n_authors": 0,
                    "n_affiliations": n_aff,
                    "n_with_affiliation": 0,
                    "n_missing_affiliation": 0,
                    "all_affiliated": pd.NA,
                }
            )
            continue

        assert au_p is not None
        aff_records = list(aff_p.itertuples(index=False)) if aff_p is not None else []
        has_author_ids = bool(
            aff_p is not None
            and "author_ids" in aff_p.columns
            and any(_int_list(getattr(r, "author_ids", None)) for r in aff_records)
        )
        has_direct_col = bool(
            "affiliation" in au_p.columns
            and any(isinstance(v, str) and v.strip() for v in au_p["affiliation"].tolist())
        )
        unlinked = bool(
            n_aff > 0
            and not has_author_ids
            and not has_direct_col
            and any(_fmt_aff(r) for r in aff_records)
        )

        n_with = 0
        for idx, arow in enumerate(au_p.itertuples(index=False), start=1):
            raw_aid = getattr(arow, "author_id", idx)
            aid = idx if raw_aid is None or is_missing(raw_aid) else int(raw_aid)
            name = _fmt_name(arow, idx)
            matched_affs: list[str] = []
            matched_rors: list[str] = []

            if has_author_ids:
                for frow in aff_records:
                    if aid in _int_list(getattr(frow, "author_ids", None)):
                        lbl = _fmt_aff(frow)
                        if lbl and lbl not in matched_affs:
                            matched_affs.append(lbl)
                        ror = getattr(frow, "ror", None)
                        if isinstance(ror, str) and ror.strip() and ror.strip() not in matched_rors:
                            matched_rors.append(ror.strip())

            if not matched_affs and has_direct_col:
                direct = getattr(arow, "affiliation", None)
                if isinstance(direct, str) and direct.strip():
                    matched_affs.append(direct.strip())

            has_one = len(matched_affs) > 0
            if has_one:
                n_with += 1

            rows.append(
                {
                    "paper_id": pid,
                    "author_id": aid,
                    "author": name,
                    "affiliation": "; ".join(matched_affs) if has_one else None,
                    "ror": "; ".join(matched_rors) if matched_rors else None,
                    "has_affiliation": has_one,
                    "unlinked_affiliations": unlinked,
                }
            )

        sum_rows.append(
            {
                "paper_id": pid,
                "n_authors": n_au,
                "n_affiliations": n_aff,
                "n_with_affiliation": n_with,
                "n_missing_affiliation": n_au - n_with,
                "all_affiliated": pd.NA if unlinked else (n_with == n_au),
            }
        )

    table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in rows], dtype="string"),
            "author_id": pd.Series([r["author_id"] for r in rows], dtype="Int64"),
            "author": pd.Series([r["author"] for r in rows], dtype="string"),
            "affiliation": pd.Series([r["affiliation"] for r in rows], dtype="string"),
            "ror": pd.Series([r["ror"] for r in rows], dtype="string"),
            "has_affiliation": pd.Series([r["has_affiliation"] for r in rows], dtype="boolean"),
            "unlinked_affiliations": pd.Series(
                [r["unlinked_affiliations"] for r in rows], dtype="boolean"
            ),
        }
    )
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in sum_rows], dtype="string"),
            "n_authors": pd.Series([r["n_authors"] for r in sum_rows], dtype="Int64"),
            "n_affiliations": pd.Series([r["n_affiliations"] for r in sum_rows], dtype="Int64"),
            "n_with_affiliation": pd.Series(
                [r["n_with_affiliation"] for r in sum_rows], dtype="Int64"
            ),
            "n_missing_affiliation": pd.Series(
                [r["n_missing_affiliation"] for r in sum_rows], dtype="Int64"
            ),
            "all_affiliated": pd.Series([r["all_affiliated"] for r in sum_rows], dtype="boolean"),
        }
    )

    total_au = int(summary_table["n_authors"].sum()) if len(summary_table) else 0
    total_with = int(summary_table["n_with_affiliation"].sum()) if len(summary_table) else 0
    total_aff = int(summary_table["n_affiliations"].sum()) if len(summary_table) else 0
    has_unlinked = bool(table["unlinked_affiliations"].fillna(False).any()) if len(table) else False

    if total_au == 0:
        tl = "na"
        summary_text = (
            "No author metadata was found in the paper, so affiliations could not be checked."
        )
        report: Any = summary_text
    elif total_with == total_au:
        tl = "green"
        summary_text = (
            f"All {total_au} author{plural(total_au)} have a listed institutional affiliation."
        )
        report = [summary_text, scroll_table(table[["author", "affiliation", "ror"]], maxrows=10)]
    elif total_with == 0 and total_aff == 0:
        tl = "red"
        summary_text = (
            f"No institutional affiliations were found for any of the "
            f"{total_au} author{plural(total_au)}."
        )
        report = [
            summary_text,
            "Check that institutional affiliations are provided for every author on the title page.",
            scroll_table(table[["author", "has_affiliation"]], maxrows=10),
        ]
    elif has_unlinked and total_with == 0:
        tl = "yellow"
        summary_text = (
            f"Found {total_aff} affiliation{plural(total_aff)} for {total_au} "
            f"author{plural(total_au)}, but they are not linked to individual authors; "
            "verify by hand."
        )
        report = summary_text
    else:
        tl = "yellow"
        missing_au = [
            str(a)
            for a, ok in zip(table["author"], table["has_affiliation"].fillna(False), strict=True)
            if not ok
        ]
        summary_text = (
            f"{total_with} of {total_au} author{plural(total_au)} have a linked affiliation; "
            f"{len(missing_au)} missing ({', '.join(missing_au[:5])})."
        )
        report = [
            summary_text,
            scroll_table(table[["author", "affiliation", "has_affiliation"]], maxrows=10),
        ]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {
            "n_authors": 0,
            "n_affiliations": 0,
            "n_with_affiliation": 0,
            "n_missing_affiliation": 0,
        },
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
