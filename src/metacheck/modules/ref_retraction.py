"""RetractionWatch (port of ``inst/modules/ref_retraction.R``)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck._r.base import plural
from metacheck._values import is_missing
from metacheck.module import module
from metacheck.report import scroll_table

_NO_REFS = {"traffic_light": "na", "summary_text": "We found no references with DOIs."}


def _refs_with_doi(paper: Any) -> tuple[pd.DataFrame, int, str]:
    """The references with a DOI, the number of all references, and the failed searches' text."""
    from metacheck.papers.tables import ref_table
    from metacheck.report.blocks import _ref_lookup_failed_text

    refs = ref_table(paper)
    n_refs = len(refs.loc[:, ["paper_id", "bib_id"]].drop_duplicates())
    doi = refs["doi"]
    keep = (doi.notna() & (doi != "")).fillna(False).to_numpy(dtype=bool)
    failed_text = _ref_lookup_failed_text(paper, refs)
    return refs.loc[keep].reset_index(drop=True), n_refs, failed_text


def _rw_entries(dois: pd.Series) -> pd.DataFrame:
    """The RetractionWatch rows of *dois*, one per DOI whatever its case.

    RetractionWatch joins the notices of one DOI with ``;`` ("Retraction;Expression
    of concern") and stores each notice's date in ``retraction_date``. A few DOIs
    appear under two spellings with a notice each (10.1212/wnl.57.3.445: Retraction,
    10.1212/WNL.57.3.445: Expression of concern); their notices are joined with their
    dates, keeping the earliest date for any repeated nature and ordering notices by
    date (earliest first, undated last; #716).
    """
    from metacheck.db.retractionwatch import rw_rows

    hits = rw_rows(dois.tolist())
    if len(hits) == 0:
        return pd.DataFrame(
            {
                "doi": pd.array([], dtype="string"),
                "retractionwatch": pd.array([], dtype="string"),
                "retraction_date": pd.array([], dtype="string"),
            }
        )

    has_date = "retraction_date" in hits.columns
    hit_dois = hits["doi"].tolist()
    hit_kinds = hits["retractionwatch"].tolist()
    hit_dates = hits["retraction_date"].tolist() if has_date else [""] * len(hits)

    notices: list[tuple[str, str, str]] = []
    for d, raw_kind, raw_date in zip(hit_dois, hit_kinds, hit_dates, strict=True):
        if is_missing(d) or is_missing(raw_kind):
            continue
        k_str = str(raw_kind)
        if not k_str:
            continue
        kinds = k_str.split(";")
        d_str = "" if is_missing(raw_date) else str(raw_date)
        dates = d_str.split(";")
        if len(dates) < len(kinds):
            dates.extend([""] * (len(kinds) - len(dates)))
        for kind, date in zip(kinds, dates[: len(kinds)], strict=True):
            notices.append((str(d), kind, date))

    notices.sort(key=lambda row: (row[2] == "", row[2]))

    seen: set[tuple[str, str]] = set()
    by_doi: dict[str, tuple[list[str], list[str]]] = {}
    for doi_key, kind, date in notices:
        pair = (doi_key, kind)
        if pair in seen:
            continue
        seen.add(pair)
        ks, ds = by_doi.setdefault(doi_key, ([], []))
        ks.append(kind)
        ds.append(date)

    return pd.DataFrame(
        {
            "doi": pd.array(list(by_doi), dtype="string"),
            "retractionwatch": pd.array([";".join(v[0]) for v in by_doi.values()], dtype="string"),
            "retraction_date": pd.array([";".join(v[1]) for v in by_doi.values()], dtype="string"),
        }
    )


def _summarise_by_paper(table: pd.DataFrame, values: pd.Series, name: str) -> pd.DataFrame:
    """``dplyr::summarise(table, .by = "paper_id", <name> = sum(values))``.

    Groups keep their order of first appearance; the result is an integer column.
    """
    sums = values.groupby(table["paper_id"], sort=False, dropna=False).sum()
    return pd.DataFrame(
        {
            "paper_id": pd.array(list(sums.index), dtype="string"),
            name: pd.array([int(v) for v in sums.tolist()], dtype="Int64"),
        }
    )


@module(
    title="RetractionWatch",
    description=(
        "This module checks references and warns for citations in the RetractionWatch Database."
    ),
    details="""
        The RetractionWatch Check module compares the reference list against studies in the RetractionWatch database based on the DOI. If a study in the database is found, a reminder is provided that the study was retracted, has an expression of concern, or a correction.

        The module requires that the reference has a DOI: the DOI in the paper's reference list, or one looked up with `add_bib_match()` before the module runs (see `ref_table()`). References without a DOI are not checked.

        It is possible the authors are already aware that a study was retracted, but the module can't evaluate this.

        The table gives the date of each notice (`retraction_date`, in the order of the notices in `retractionwatch`). For a paper with a publication date (`published_date` in `info`), `notice_after_paper` says whether every notice of a reference is dated after it: the authors could not have known of such a notice when they wrote the paper.

        The database can be manually updated with the rw_update function. For more information, see https://gitlab.com/crossref/retraction-watch-data.
    """,
    keywords=["reference"],
    author=[
        "Daniel Lakens <D.Lakens@tue.nl>",
        "Lisa DeBruine <lisa.debruine@glasgow.ac.uk>",
    ],
    params={
        "paper": "a paper object or paperlist object",
        "llm": (
            "whether this check may use the language model (TRUE or FALSE); the default "
            "copies the global setting `llm_use()`. This check calls no model itself, so "
            "the value has no effect yet"
        ),
    },
)
def ref_retraction(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Port of ``inst/modules/ref_retraction.R::ref_retraction()``.

    Joins the paper's references (with their ``bib_match``-fixed DOIs, via
    ``ref_table()``) to the RetractionWatch database on the DOI, ignoring
    its case.
    """
    from metacheck.modules.ref_summary import _join_doi
    from metacheck.papers.tables import paper_table
    from metacheck.report.blocks import _ref_checked_text, _ref_shown

    # table ----
    bib, n_refs, failed_text = _refs_with_doi(paper)

    # If there are no rows, return immediately
    if len(bib) == 0:
        return _NO_REFS | {"summary_text": _NO_REFS["summary_text"] + failed_text}

    ## join to rw table (dplyr::inner_join keeps bib's order), ignoring the case
    ## of DOIs: metacheck's exact join missed the RetractionWatch DOIs with
    ## capitals, about a fifth of them (U157)
    table = _join_doi(bib, _rw_entries(bib["doi"]))

    # Exclude target DOIs that this paper itself is a notice for (related table:
    # retracts / corrects / expression_of_concern_for).
    from metacheck.papers.extraction import enrichment_incomplete
    from metacheck.papers.tables import as_paper_list

    notice_targets: dict[str, set[str]] = {}
    partial_enrichment = False
    for p in as_paper_list(paper):
        if enrichment_incomplete(p):
            partial_enrichment = True
        rel = p.get("related")
        if isinstance(rel, pd.DataFrame) and {"relation", "doi"} <= set(rel.columns):
            for r_kind, r_doi in zip(rel["relation"].tolist(), rel["doi"].tolist(), strict=True):
                if (
                    isinstance(r_kind, str)
                    and r_kind.lower() in ("retracts", "corrects", "expression_of_concern_for")
                    and isinstance(r_doi, str)
                    and r_doi.strip()
                ):
                    notice_targets.setdefault(str(p.paper_id), set()).add(r_doi.strip().lower())
    if notice_targets and len(table):
        keep = [
            not (isinstance(d, str) and d.strip().lower() in notice_targets.get(str(pid), ()))
            for pid, d in zip(table["paper_id"].tolist(), table["doi"].tolist(), strict=True)
        ]
        table = table.loc[keep].reset_index(drop=True)

    # whether every notice of a reference is dated after the paper's own
    # publication date, so that the authors could not have known of it; NA when
    # the paper has no publication date (a manuscript) or a notice has no date.
    # The dates are compared as far as the paper's date goes: a paper of "2021"
    # and a notice of 2021-11-03 are of the same year, so not later (#716)
    own = paper_table(paper, "info", ["doi", "published_date"])
    pub_dates = (
        own["published_date"].tolist() if "published_date" in own.columns else [None] * len(own)
    )
    own_date_map: dict[Any, str | None] = {}
    for pid, pd_val in zip(own["paper_id"].tolist(), pub_dates, strict=True):
        if pid not in own_date_map:
            own_date_map[pid] = None if is_missing(pd_val) else str(pd_val)

    notice_after: list[bool | None] = []
    rd_vals = (
        table["retraction_date"].tolist()
        if "retraction_date" in table.columns
        else [None] * len(table)
    )
    for pid, rd in zip(table["paper_id"].tolist(), rd_vals, strict=True):
        od = own_date_map.get(pid)
        if od is None or not od or is_missing(rd):
            notice_after.append(None)
            continue
        dates = str(rd).split(";")
        if not dates or any(not d for d in dates):
            notice_after.append(None)
            continue
        n_chars = len(od)
        notice_after.append(all(d[:n_chars] > od for d in dates))
    table["notice_after_paper"] = pd.array(notice_after, dtype="boolean")

    # traffic_light ----
    tl = "info" if len(table) else "na"

    # summary_table ----
    summary_table = _summarise_by_paper(table, table["retractionwatch"].notna(), "retractionwatch")

    # summary_text & report ----
    n_doi = len(bib.loc[:, ["paper_id", "bib_id"]].drop_duplicates())
    checked_text = _ref_checked_text(n_doi, n_refs)
    enr_note = (
        "\n\n**Note:** External reference enrichment was incomplete; references without DOIs "
        "could not be checked against RetractionWatch."
        if partial_enrichment
        else ""
    )
    report: Any
    if len(table) == 0:
        summary_text = (
            f"No citations to articles in the RetractionWatch database were found.{failed_text}"
        )
        report = f"{checked_text} {summary_text}{enr_note}"
    else:
        n_articles = len({str(d).lower() for d in table["doi"].tolist() if not is_missing(d)})
        summary_text = (
            f"You cited {n_articles:d} article{plural(n_articles)} in the RetractionWatch "
            f"database.{failed_text}"
        )
        report_text = (
            f"{checked_text} {summary_text}\n\n"
            "Check if you are aware of the retraction, correction, expression of concern, or "
            "reinstatement for each reference, and consider whether it still supports your "
            f"claims.{enr_note}"
        )
        n_after = int(table["notice_after_paper"].fillna(False).sum())
        if n_after > 0:
            report_text += (
                f"\n\nFor {n_after:d} reference{plural(n_after)} every notice is dated after your "
                "paper was published. A notice dated after your paper could not have been known "
                "to you."
            )
        report_table = table.loc[:, ["text", "retractionwatch", "retraction_date"]].copy()
        report_table["text"] = _ref_shown(table["text"], table, paper)
        report_table["retraction_date"] = report_table["retraction_date"].str.replace(
            ";", "; ", regex=False
        )
        report_table = report_table.set_axis(["Reference", "RW Type", "Notice date"], axis=1)
        report = [report_text, scroll_table(report_table)]

    # return a list ----
    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
