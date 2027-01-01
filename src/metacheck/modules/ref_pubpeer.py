"""PubPeer Comments (port of ``inst/modules/ref_pubpeer.R``)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck._r.base import plural
from metacheck.module import module

__all__ = ["ref_pubpeer"]

_NO_REFS = {"traffic_light": "na", "summary_text": "We found no references with DOIs."}
_FAILED = (
    "PubPeer could not be reached, or it answered with an error, so the references were not "
    "checked for comments."
)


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


def _commented(pp: pd.DataFrame | None) -> pd.DataFrame:
    """``pp[pp$total_comments > 0, ]``, once Statcheck's comment is taken out of the count.

    Rows where the condition is ``NA`` become all-``NA`` rows in R; their
    ``NA`` DOI can never join a reference with a DOI, so they are dropped.
    """
    if pp is None:
        # R: NULL[...] is NULL, and inner_join(bib, NULL) fails in dplyr's
        # auto_copy() (U23); the module reports the failed request instead
        raise TypeError("`x` and `y` must share the same src.")
    if "total_comments" not in pp.columns or "users" not in pp.columns:
        return pp.iloc[0:0]  # R: `NULL > 0` is logical(0), which selects no rows
    # Statcheck posted one automatic comment on each paper it scanned. Where others commented
    # too, that comment was in the count, so "excluding Statcheck" held only for papers
    # Statcheck alone commented on: 14 rows in the Meta-Psychology run (#695, point 14).
    # PubPeer gives the commenters and the total, not a count per commenter, so one comment is
    # taken off, and Statcheck off the commenters.
    pp = pp.copy()
    users = [None if pd.isna(u) else [x.strip() for x in str(u).split(",")] for u in pp["users"]]
    by_statcheck = pd.Series(
        [u is not None and "statcheck" in [x.lower() for x in u] for u in users],
        index=pp.index,
        dtype=int,
    )
    for col in ("last_comment", "notices"):
        if col not in pp.columns:
            pp[col] = pd.array([None] * len(pp), dtype="string")
    # Statcheck posted its comments in 2016, so a last comment of that year on a paper it
    # commented on can be Statcheck's: then the date is not given
    in_2016 = pp["last_comment"].astype("string").str.startswith("2016").fillna(False)
    pp["last_comment"] = pp["last_comment"].mask((by_statcheck == 1) & in_2016)
    tc = pd.to_numeric(pp["total_comments"], errors="coerce") - by_statcheck
    pp["total_comments"] = tc
    pp["users"] = pd.array(
        [
            ", ".join(x for x in u if x != "" and x.lower() != "statcheck") if u is not None else ""
            for u in users
        ],
        dtype="string",
    )
    keep = (tc > 0).fillna(False)
    out = pp.loc[keep.to_numpy(dtype=bool)]
    # pubpeer_comments() returns a row per requested DOI, so a DOI cited k times
    # joined k * k rows (U118): one row per DOI
    out = out.drop_duplicates(subset="doi").reset_index(drop=True)
    if pd.api.types.is_numeric_dtype(out["total_comments"]):
        # R: pubpeer_comments()' `total_comments[is.na(...)] <- 0` makes it a double
        out["total_comments"] = out["total_comments"].astype("float64")
    return out


def _summarise_comments(table: pd.DataFrame) -> pd.DataFrame:
    """``dplyr::summarise(table, .by = "paper_id", pubpeer_comments = sum(total_comments))``.

    Each DOI counts once per paper (a DOI in two reference entries is one work).
    """
    table = table.drop_duplicates(subset=["paper_id", "doi"])
    tc = pd.to_numeric(table["total_comments"], errors="coerce").astype("float64")
    sums = tc.groupby(table["paper_id"], sort=False, dropna=False).sum(min_count=0)
    return pd.DataFrame(
        {
            "paper_id": pd.array(list(sums.index), dtype="string"),
            "pubpeer_comments": pd.array(sums.tolist(), dtype="float64"),
        }
    )


@module(
    title="PubPeer Comments",
    description=(
        "This module checks references and warns for citations that have comments on pubpeer "
        "(excluding Statcheck comments)."
    ),
    details="""
        The PubPeer module uses the PubPeer API to check for each reference that has a DOI whether there are comments on the post-publication peer review platform. If comments are found, the report gives their number, who commented, the date of the last comment, the notices PubPeer lists for the paper (such as a retraction or an expression of concern) and a link to the comments. Comments by ‘Statcheck’ on PubPeer are ignored, see https://retractionwatch.com/2016/09/02/heres-why-more-than-50000-psychology-studies-are-about-to-have-pubpeer-entries/.

        The module requires that the reference has a DOI: the DOI in the paper's reference list, or one looked up with `add_bib_match()` before the module runs (see `ref_table()`). References without a DOI are not checked.

        For more information, see [PubPeer](https://www.pubpeer.com/static/about).
    """,
    keywords=["reference"],
    requires=["network"],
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
def ref_pubpeer(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Port of ``inst/modules/ref_pubpeer.R::ref_pubpeer()``.

    Looks up every reference with a DOI (``bib_match``-fixed, via
    ``ref_table()``) on PubPeer with ``pubpeer_comments()`` and keeps those
    with comments by someone other than Statcheck.
    """
    from metacheck.db.pubpeer import pubpeer_comments
    from metacheck.modules.ref_summary import _join
    from metacheck.report import link, scroll_table
    from metacheck.report.blocks import _ref_checked_text, _ref_shown

    # create table ----
    bib, n_refs, failed_text = _refs_with_doi(paper)

    # If there are no rows, return immediately
    if len(bib) == 0:
        return _NO_REFS | {"summary_text": _NO_REFS["summary_text"] + failed_text}

    ## join to  pubpeer ----
    found = pubpeer_comments(bib["doi"].tolist())
    if found is None:
        # a failed request (non-200) is reported, not a crash (U23)
        return {"traffic_light": "fail", "summary_text": _FAILED, "report": _FAILED}
    pp = _commented(found)
    table = _join(bib, pp, ["doi"], "inner")

    # traffic_light ----
    tl = "info" if len(table) else "na"

    # summary_table ----
    summary_table = _summarise_comments(table)

    # summary_text & report ----
    n_doi = len(bib.loc[:, ["paper_id", "bib_id"]].drop_duplicates())
    checked_text = _ref_checked_text(n_doi, n_refs)
    report: Any
    if len(table) == 0:
        summary_text = (
            "No references with comments in PubPeer were found "
            f"(comments by 'Statcheck' are not counted).{failed_text}"
        )
        report = f"{checked_text} {summary_text}"
    else:
        ## summary_text ----
        # each commented work once per paper (U118), and a reference with two matched DOIs once
        works = table.drop_duplicates(subset=["paper_id", "doi"])
        works = works.drop_duplicates(subset=["paper_id", "bib_id"])
        tc = pd.to_numeric(works["total_comments"], errors="coerce")
        n = int((tc > 0).fillna(False).sum())
        summary_text = (
            f"You cited {n:d} reference{plural(n)} with comments in PubPeer.{failed_text}"
        )

        ## report_text ----
        report_text = (
            f"{checked_text} {summary_text}\n\n"
            "PubPeer is a platform for post-publication peer review. We have filtered out "
            "PubPeer comments by 'Statcheck'. The table below links to the comments:"
        )

        ## report_table ----
        # every commented reference, with a link where PubPeer gives one
        # (metacheck leaves out references without a URL, U118)
        if "url" not in table.columns:
            table = table.assign(url=pd.Series([None] * len(table), dtype="string"))
        # who commented, so a reader can tell a discussion from a single remark (#695)
        report_table = table.loc[
            :, ["text", "total_comments", "users", "last_comment", "notices", "url"]
        ].reset_index(drop=True)
        report_table["text"] = _ref_shown(report_table["text"], table, paper)
        urls = report_table["url"].tolist()
        links = [x if isinstance(x, str) else "" for x in (link(urls, "link") if urls else [])]
        report_table["url"] = pd.array(links, dtype="string")
        # most papers have no notice: the column is shown only when one has
        no_notices = bool(report_table["notices"].isna().all())
        for col in ("last_comment", "notices"):
            report_table[col] = report_table[col].fillna("")
        report_table.columns = [
            "Reference",
            "Comments",
            "Commenters",
            "Last Comment",
            "Notices",
            "PubPeer Link",
        ]
        if no_notices:
            report_table = report_table.drop(columns="Notices")

        ## report ----
        report = [report_text, scroll_table(report_table, maxrows=10)]

    # return a list ----
    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
