"""Non-Commercial and Archival Repository Check (port of ``inst/modules/archival_check.R``)."""

from __future__ import annotations

import contextlib
import re
from typing import Any

import pandas as pd

from metacheck.archives.archival import repo_archival_info
from metacheck.module import get_prev_outputs, module
from metacheck.modules._empty import empty_input_result, paper_is_empty

__all__ = ["archival_check"]


@module(
    title="Non-Commercial and Archival Repository Check",
    description=(
        "Assess whether linked research repositories are non-commercial and meet "
        "long-term archival standards (persistent identifiers and preservation)."
    ),
    details="""
        Evaluates repository links found in the manuscript — either from a preceding
        `repo_check` run (`get_prev_outputs("repo_check", "ownership")`) or directly via
        `_repository_links()` and `file_share_links()` — using `repo_archival_info()`
        (metacheck #571).

        When chained after `repo_check`, focuses on the paper's own deposits
        (`ownership == "own_this"`) when any exist, and always includes any file-sharing
        links (Google Drive, Dropbox, OneDrive, etc.).
    """,
    keywords=["results"],
    author=["Jakub Werner"],
    params={
        "paper": "a paper object or paperlist object",
        "require_non_commercial": (
            "if True (default), require non-commercial governance (excludes commercial hosts "
            "such as GitHub, Figshare, Mendeley Data, and file-sharing services)"
        ),
        "require_archival": (
            "if True (default), require long-term archival preservation / immutability "
            "(excludes mutable GitHub/GitLab repos, unfrozen OSF projects, ResearchBox, "
            "and file-sharing services)"
        ),
    },
)
def archival_check(
    paper: Any,
    require_non_commercial: bool = True,
    require_archival: bool = True,
) -> dict[str, Any]:
    """Assess repository governance (non-commercial) and archival preservation suitability."""
    from metacheck._r.base import plural
    from metacheck.archives.file_share import file_share_links
    from metacheck.modules._repo_check import _repository_links
    from metacheck.papers.tables import paper_id
    from metacheck.report import scroll_table

    if paper_is_empty(paper):
        return empty_input_result(paper)

    ids = [str(i) for i in paper_id(paper)]
    prev_own = get_prev_outputs("repo_check", "ownership")

    link_rows: list[tuple[str, str, str]] = []
    if (
        isinstance(prev_own, pd.DataFrame)
        and len(prev_own) > 0
        and {"paper_id", "repo_url", "repo_type"} <= set(prev_own.columns)
    ):
        sub = prev_own
        if "ownership" in sub.columns:
            own_this = sub["ownership"].astype(str) == "own_this"
            if bool(own_this.any()):
                sub = sub[own_this]
            else:
                sub = sub[~sub["ownership"].astype(str).isin({"not_data", "preregistration"})]
        link_rows.extend(
            (
                str(getattr(row, "paper_id", "")),
                str(getattr(row, "repo_url", "")),
                str(getattr(row, "repo_type", "")),
            )
            for row in sub.itertuples(index=False)
        )
    else:
        found: dict[str, pd.DataFrame] = {}
        with contextlib.suppress(Exception):
            found = _repository_links(paper, except_=("handle",))
        for nm, df in found.items():
            if not isinstance(df, pd.DataFrame) or len(df) == 0:
                continue
            if not {"paper_id", "href"} <= set(df.columns):
                continue
            has_rt = "repo_type" in df.columns
            for row in df.itertuples(index=False):
                rt = str(getattr(row, "repo_type", nm)) if has_rt else nm
                link_rows.append(
                    (str(getattr(row, "paper_id", "")), str(getattr(row, "href", "")), rt)
                )

    with contextlib.suppress(Exception):
        fs = file_share_links(paper)
        if isinstance(fs, pd.DataFrame) and len(fs) > 0 and {"paper_id", "href"} <= set(fs.columns):
            link_rows.extend(
                (
                    str(getattr(row, "paper_id", "")),
                    str(getattr(row, "href", "")),
                    "file_share",
                )
                for row in fs.itertuples(index=False)
            )

    if not link_rows:
        table = pd.DataFrame(
            {
                "paper_id": pd.Series([], dtype="string"),
                "repo_url": pd.Series([], dtype="string"),
                "repo_type": pd.Series([], dtype="string"),
                "governance": pd.Series([], dtype="string"),
                "archival": pd.Series([], dtype="boolean"),
                "meets_standards": pd.Series([], dtype="boolean"),
                "archival_note": pd.Series([], dtype="string"),
            }
        )
        summary_table = pd.DataFrame(
            {
                "paper_id": pd.Series(ids, dtype="string"),
                "n_repos": pd.Series([0] * len(ids), dtype="Int64"),
                "n_non_commercial": pd.Series([0] * len(ids), dtype="Int64"),
                "n_archival": pd.Series([0] * len(ids), dtype="Int64"),
                "n_meets_standards": pd.Series([0] * len(ids), dtype="Int64"),
                "all_meet_standards": pd.Series([pd.NA] * len(ids), dtype="boolean"),
            }
        )
        msg = "No repository or file-sharing links were found to assess for archival compliance."
        return {
            "table": table,
            "summary_table": summary_table,
            "na_replace": {
                "n_repos": 0,
                "n_non_commercial": 0,
                "n_archival": 0,
                "n_meets_standards": 0,
            },
            "traffic_light": "na",
            "summary_text": msg,
            "report": msg,
        }

    # Deduplicate by (paper_id, normalized URL)
    seen: set[tuple[str, str]] = set()
    deduped: list[tuple[str, str, str]] = []
    for pid, url, rt in link_rows:
        key = (pid, re.sub(r"/+$", "", url.strip()).lower())
        if key in seen:
            continue
        seen.add(key)
        deduped.append((pid, url, rt))

    pids = [r[0] for r in deduped]
    urls = [r[1] for r in deduped]
    rts = [r[2] for r in deduped]
    info = repo_archival_info(rts, urls)

    ok_nc = (
        info["governance"].astype(str) == "non_commercial"
        if require_non_commercial
        else pd.Series([True] * len(info), dtype="boolean")
    )
    ok_ar = (
        info["archival"].fillna(False).astype(bool)
        if require_archival
        else pd.Series([True] * len(info), dtype="boolean")
    )
    meets = (ok_nc.astype(bool) & ok_ar.astype(bool)).astype("boolean")

    table = pd.DataFrame(
        {
            "paper_id": pd.Series(pids, dtype="string"),
            "repo_url": info["repo_url"],
            "repo_type": info["repo_type"],
            "governance": info["governance"],
            "archival": info["archival"],
            "meets_standards": meets,
            "archival_note": info["archival_note"],
        }
    )

    sum_rows: list[dict[str, Any]] = []
    for pid in ids:
        sub = table[table["paper_id"].astype(str) == pid]
        n_r = len(sub)
        n_nc = int((sub["governance"].astype(str) == "non_commercial").sum())
        n_ar = int(sub["archival"].fillna(False).astype(bool).sum())
        n_ok = int(sub["meets_standards"].fillna(False).astype(bool).sum())
        sum_rows.append(
            {
                "paper_id": pid,
                "n_repos": n_r,
                "n_non_commercial": n_nc,
                "n_archival": n_ar,
                "n_meets_standards": n_ok,
                "all_meet_standards": pd.NA if n_r == 0 else (n_ok == n_r),
            }
        )
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in sum_rows], dtype="string"),
            "n_repos": pd.Series([r["n_repos"] for r in sum_rows], dtype="Int64"),
            "n_non_commercial": pd.Series([r["n_non_commercial"] for r in sum_rows], dtype="Int64"),
            "n_archival": pd.Series([r["n_archival"] for r in sum_rows], dtype="Int64"),
            "n_meets_standards": pd.Series(
                [r["n_meets_standards"] for r in sum_rows], dtype="Int64"
            ),
            "all_meet_standards": pd.Series(
                [r["all_meet_standards"] for r in sum_rows], dtype="boolean"
            ),
        }
    )

    n_tot = len(table)
    n_ok_tot = int(table["meets_standards"].fillna(False).astype(bool).sum())
    n_bad_tot = n_tot - n_ok_tot

    if require_non_commercial and require_archival:
        criteria_lbl = "non-commercial and long-term archival"
    elif require_non_commercial:
        criteria_lbl = "non-commercial"
    elif require_archival:
        criteria_lbl = "long-term archival"
    else:
        criteria_lbl = "repository"

    if n_bad_tot == 0:
        tl = "green"
        summary_text = (
            f"All {n_tot} linked repositor{plural(n_tot, 'y', 'ies')} "
            f"meet{'s' if n_tot == 1 else ''} {criteria_lbl} standards."
        )
    elif n_ok_tot > 0:
        tl = "yellow"
        summary_text = (
            f"{n_ok_tot} of {n_tot} linked repositor{plural(n_tot, 'y', 'ies')} meet "
            f"{criteria_lbl} standards ({n_bad_tot} do{'es' if n_bad_tot == 1 else ''} not)."
        )
    else:
        tl = "red"
        summary_text = (
            f"None of the {n_tot} linked repositor{plural(n_tot, 'y', 'ies')} meet "
            f"{criteria_lbl} standards. Consider archiving materials in a non-commercial "
            "archival repository such as Zenodo, PsychArchives, or 4TU.ResearchData."
        )

    report: Any = [
        summary_text,
        scroll_table(
            table[
                [
                    "repo_url",
                    "repo_type",
                    "governance",
                    "archival",
                    "meets_standards",
                    "archival_note",
                ]
            ],
            maxrows=15,
        ),
    ]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {
            "n_repos": 0,
            "n_non_commercial": 0,
            "n_archival": 0,
            "n_meets_standards": 0,
        },
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
