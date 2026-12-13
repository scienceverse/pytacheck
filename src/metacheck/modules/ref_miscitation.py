"""Miscitation (port of ``inst/modules/ref_miscitation.R``)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck._r.base import as_character, plural
from metacheck._r.frames import bind_rows
from metacheck._values import is_missing
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty

_COLS = ["paper_id", "bib_id", "doi", "citation", "reftext", "warning"]


class _NA:
    """Hashable stand-in for a missing value (R ``unique()`` treats NAs as equal)."""

    def __repr__(self) -> str:
        return "NA"


_NA_KEY = _NA()


def _key(x: Any) -> Any:
    return _NA_KEY if is_missing(x) else x


def _chr(x: Any) -> str:
    """``sprintf("%s", x)`` / ``paste()`` of a value (``NA`` prints as ``"NA"``)."""
    if is_missing(x):
        return "NA"
    return x if isinstance(x, str) else str(as_character(x))


def _right_join(x: pd.DataFrame, y: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """``dplyr::right_join(x, y, by)``: matched rows in ``x`` order, then unmatched ``y`` rows.

    ``NA`` keys match each other (dplyr's default ``na_matches = "na"``).
    """
    inner = x.merge(y, on=by, how="inner", sort=False, suffixes=(".x", ".y"))
    keys = x.loc[:, by].drop_duplicates()
    hit = y.loc[:, by].merge(keys, on=by, how="left", sort=False, indicator=True)["_merge"]
    unmatched = y.loc[(hit != "both").to_numpy(dtype=bool)]
    return bind_rows([inner, unmatched]).loc[:, list(inner.columns)].reset_index(drop=True)


def _pivot_wider(counts: pd.DataFrame) -> pd.DataFrame:
    """``tidyr::pivot_wider(names_from = doi, values_from = bib_id, names_prefix = "miscite_")``.

    One row per ``paper_id`` and one column per DOI, both in order of first
    appearance. When a paper has several references with the same DOI, the
    cell holds the first one's ``bib_id`` (metacheck's ``pivot_wider()`` turns
    every value column into a list column, with a warning, U117).
    """
    pids = counts["paper_id"].tolist()
    dois = counts["doi"].tolist()
    bib_ids = counts["bib_id"].tolist()

    # row / column positions in order of first appearance, and the cell values
    id_pos: dict[Any, int] = {}
    id_vals: list[Any] = []
    doi_pos: dict[Any, int] = {}
    doi_vals: list[Any] = []
    cells: dict[tuple[int, int], Any] = {}
    for pid, doi, bid in zip(pids, dois, bib_ids, strict=True):
        pk, dk = _key(pid), _key(doi)
        i = id_pos.get(pk)
        if i is None:
            i = id_pos[pk] = len(id_vals)
            id_vals.append(None if is_missing(pid) else pid)
        j = doi_pos.get(dk)
        if j is None:
            j = doi_pos[dk] = len(doi_vals)
            doi_vals.append(doi)
        cells.setdefault((i, j), None if is_missing(bid) else bid)

    n = len(id_vals)
    values: list[list[Any]] = [[None] * n for _ in doi_vals]
    for (i, j), v in cells.items():
        values[j][i] = v

    # build all columns at once (one DataFrame construction, not one insert per DOI)
    columns: dict[str, Any] = {"paper_id": pd.array(id_vals, dtype="string")}
    bid_dtype: Any = counts["bib_id"].dtype
    for doi, col in zip(doi_vals, values, strict=True):
        name = "miscite_" + _chr(doi)
        try:
            columns[name] = pd.array(col, dtype=bid_dtype)
        except (TypeError, ValueError):
            columns[name] = pd.Series(col, dtype=object)
    return pd.DataFrame(columns)


def _miscite_db() -> pd.DataFrame:
    from metacheck.db.databases import miscite

    return miscite()


@module(
    title="Miscitation",
    description=(
        "Check for frequently miscited papers. This module is just a proof of concept -- the "
        "miscite database is not yet populated with real examples."
    ),
    details="""
        If you want to use your own database, create a data frame with the columns "doi", "reftext", and "warning", which will be used to match the DOI in papers (use short DOIs like xxx/1234, not https://doi.org/xxx/1234) and produce the report text.
    """,
    keywords=["reference"],
    author=["Lisa DeBruine <lisa.debruine@glasgow.ac.uk>"],
    params={
        "paper": "a paper object or paperlist object",
        "db": "the miscitation database (data frame with doi, reftext, and warning columns)",
    },
)
def ref_miscitation(paper: Any, db: pd.DataFrame | None = None) -> dict[str, Any]:
    """Port of ``inst/modules/ref_miscitation.R::ref_miscitation()``.

    ``db`` defaults to the bundled miscite database
    (``readRDS(system.file("databases/miscite.Rds", package = "metacheck"))``,
    :func:`metacheck.db.miscite`).
    """
    from metacheck.modules.ref_summary import _join_doi
    from metacheck.papers.tables import as_paper_list, empty_paper_table, paper_table

    if paper_is_empty(paper):
        return empty_input_result(paper)

    def table_of(name: str, cols: list[str] | None = None) -> pd.DataFrame:
        # an empty paper list has tables without columns, which no join accepts
        # (metacheck stops on the missing doi column, U79): use empty typed ones
        if len(as_paper_list(paper)) == 0:
            empty = empty_paper_table(name)
            return empty if cols is None else empty.loc[:, cols]
        return paper_table(paper, name, cols)

    # consolidate bib tables and filter to relevant DOI
    bibs = table_of("bib", ["paper_id", "bib_id", "doi"])
    if db is None:
        db = _miscite_db()
    elif not isinstance(db, pd.DataFrame):
        db = pd.DataFrame(db)
    # the DOIs are compared as lower-case text (U157): a database with a factor, numeric or
    # logical `doi` column is read as text, and a missing DOI matches nothing (U117)
    if "doi" not in db.columns:
        raise ValueError("Join columns in `y` must be present in the data.\n✖ Problem with `doi`.")
    if "doi" not in bibs.columns:  # e.g. a CERMINE paper's bib table has no doi
        raise ValueError("Join columns in `x` must be present in the data.\n✖ Problem with `doi`.")
    # Enrich references with matched DOIs from bib_match (e.g. bibr --crossref or
    # add_bib_match()) when bib_match carries a DOI for a reference, matching ref_table()
    # without dropping printed DOIs when a bib_match row has no DOI.
    bib_match = table_of("bib_match", ["paper_id", "bib_id", "doi"])
    if len(bib_match) > 0 and {"paper_id", "bib_id", "doi"} <= set(bib_match.columns):
        has_match_doi = (
            bib_match["doi"].notna() & (bib_match["doi"].astype("string") != "")
        ).fillna(False)
        bm = bib_match.loc[has_match_doi.to_numpy(dtype=bool), ["paper_id", "bib_id", "doi"]]
        if len(bm) > 0:
            keys = ["paper_id", "bib_id"]
            matched = bm[keys].drop_duplicates()
            anti = bibs.merge(matched, on=keys, how="left", indicator=True)
            anti = anti[anti["_merge"] == "left_only"].drop(columns="_merge")
            bibs = bind_rows([anti, bm])
            bibs = bibs.sort_values(keys, kind="stable", na_position="last").reset_index(drop=True)
    db = db.assign(
        doi=db["doi"]
        .map(lambda v: v if isinstance(v, str) or is_missing(v) else as_character(v))
        .astype("string")
    )
    # a missing or empty DOI is no DOI: metacheck's inner_join() matches an NA
    # DOI in the database to every reference without a DOI (U117); DOIs match
    # whatever their case (U157)
    has_doi = (bibs["doi"].notna() & (bibs["doi"].astype("string") != "")).fillna(False)
    bibs = (
        _join_doi(bibs.loc[has_doi.to_numpy(dtype=bool)], db)
        .drop_duplicates()
        .reset_index(drop=True)
    )

    # consolidate xrefs, filter, and expand
    xref = table_of("xref")
    # bibr 12.x papers cite a reference with a "bib" xref whose target_id is
    # the bib_id (their xref_id is the row's own key)
    _bibr12_ids: list[Any] = []
    if "paper_id" in xref.columns:
        from metacheck.io.bibr12 import _bibr12_paper_ids

        _bibr12_ids = list(_bibr12_paper_ids(paper))
        v12 = xref["paper_id"].isin(_bibr12_ids).to_numpy(dtype=bool)
        if v12.any():
            is_bib = xref["xref_type"].isin(["bib"]).to_numpy(dtype=bool)
            xref = xref.copy()
            # an xref table without target_id (built by hand) cites nothing
            if "target_id" in xref.columns:
                target = xref["target_id"].where(is_bib, pd.NA)
            else:
                target = pd.Series(pd.NA, index=xref.index, dtype=xref["xref_id"].dtype)
            xref["xref_id"] = xref["xref_id"].where(~v12, target)
    if "xref_id" not in xref.columns:
        # R: dplyr::filter(!is.na(xref_id)) on an xref table without xref_id
        raise ValueError("In argument: `!is.na(xref_id)`.")
    if len(bibs) == 0:
        cited = pd.DataFrame(
            {
                "paper_id": pd.Series([], dtype=pd.StringDtype()),
                "bib_id": pd.Series([], dtype=xref["xref_id"].dtype),
                "citation": pd.Series([], dtype=pd.StringDtype()),
            }
        )
    else:
        keep = xref["xref_id"].notna().to_numpy(dtype=bool)
        if "xref_type" in xref.columns and "paper_id" in xref.columns:
            # only citations of references: metacheck also counted footnote, figure and
            # table xrefs whose xref_id equals a bib_id (U117). Grobid uses "bibr", older
            # bibr exports "bib"; bibr 12.x papers already have NA for their non-"bib" xrefs
            is_v12 = xref["paper_id"].isin(_bibr12_ids).to_numpy(dtype=bool)
            is_bibr = xref["xref_type"].isin(["bibr", "bib"]).to_numpy(dtype=bool)
            keep = keep & (is_v12 | is_bibr)
        # Only xrefs for papers/bib_ids that matched a miscited DOI can survive _right_join.
        wanted_pids = set(bibs["paper_id"].dropna().tolist())
        if "paper_id" in xref.columns:
            keep = keep & xref["paper_id"].isin(wanted_pids).to_numpy(dtype=bool)
        xref = xref.loc[keep]
        if len(xref) == 0:
            cited = pd.DataFrame(
                {
                    "paper_id": pd.Series([], dtype=pd.StringDtype()),
                    "bib_id": pd.Series([], dtype=xref["xref_id"].dtype),
                    "citation": pd.Series([], dtype=pd.StringDtype()),
                }
            )
        else:
            text = table_of("text", ["paper_id", "text_id", "text"])
            wanted_tids = (
                set(xref["text_id"].dropna().tolist()) if "text_id" in xref.columns else set()
            )
            if wanted_tids and "text_id" in text.columns:
                text = text.loc[
                    text["paper_id"].isin(wanted_pids).to_numpy(dtype=bool)
                    & text["text_id"].isin(wanted_tids).to_numpy(dtype=bool)
                ]
            joined = xref.merge(
                text, on=["paper_id", "text_id"], how="left", sort=False, suffixes=(".x", ".y")
            )
            cited = joined.loc[:, ["paper_id", "xref_id", "text"]].set_axis(
                ["paper_id", "bib_id", "citation"], axis=1
            )
    xrefs = _right_join(cited, bibs, ["paper_id", "bib_id"]).drop_duplicates()
    xrefs = xrefs.reset_index(drop=True)

    # detailed table of results ----
    table = xrefs.loc[:, _COLS].drop_duplicates().reset_index(drop=True)

    # summary output for paperlists ----
    # one bib_id per paper and DOI (the lowest): two references with the same DOI made list
    # columns with a warning (U117); the columns follow the table's order
    counted = (
        table.groupby(["paper_id", "doi"], sort=False, dropna=False)["bib_id"]
        .min()
        .reset_index()
        .loc[:, ["paper_id", "bib_id", "doi"]]
    )
    summary_table = _pivot_wider(counted)

    # determine the traffic light ----
    # no commonly miscited paper cited: nothing to check, so "na", as ref_retraction
    # and ref_replication do
    tl = "yellow" if len(table) > 0 else "na"

    # report text for each possible traffic light ----
    report: Any
    if len(table) == 0:
        summary_text = "We detected no miscited papers"
        report = summary_text
    else:
        to_warn = xrefs.loc[:, ["doi", "warning", "reftext"]].drop_duplicates()

        n = len(table)
        summary_text = f"We found {n:d} citation{plural(n)} to papers that are commonly miscited."

        # the in-text citations of each DOI, in table order. metacheck quotes
        # every row (`xrefs$citation[xrefs$doi == warn_doi]`), so a reference
        # without an in-text citation, or whose sentence is missing, is quoted as
        # "> NA" (U117). The DOIs are never missing here: references without a
        # DOI are dropped before the join.
        cited_by_doi: dict[Any, list[Any]] = {}
        for d, c in zip(xrefs["doi"].tolist(), xrefs["citation"].tolist(), strict=True):
            quotes_of = cited_by_doi.setdefault(_key(d), [])
            if not is_missing(c):
                quotes_of.append(c)

        report = []
        for warn_doi, warning, reftext in to_warn.itertuples(index=False, name=None):
            head = f"**{_chr(warn_doi)}**\n\n{_chr(reftext)}\n\n{_chr(warning)}\n\n"
            all_instances = cited_by_doi.get(_key(warn_doi), [])
            if not all_instances:
                report.append(f"{head}*No in-text citations were detected.*")
                continue
            instances = all_instances[:5]
            n_head, n_all = len(instances), len(all_instances)
            instance_n = f"{n_head:d} of {n_all:d}" if n_head < n_all else f"{n_head:d}"
            quotes = "\n\n".join(f"> {_chr(c)}" for c in instances)
            report.append(f"{head}*{instance_n} Instance{plural(n_all)}:*\n\n{quotes}")

    # return a list ----
    return {
        "table": table,
        "summary_table": summary_table,
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
