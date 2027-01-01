"""Tests for the ref_retraction, ref_replication and ref_miscitation modules.

Ports the corresponding blocks of metacheck's
``tests/testthat/test-module-ref.R`` and adds checks of the branches the
parity cases (``parity/cases/mod_ref_db.yaml``) compare with R.
"""

from __future__ import annotations

import warnings

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_list, module_run
from metacheck.report.blocks import ReportTable
from tests.mod_ref_db.helpers import demo_no_dois, demo_no_refs, ref_paper, report_tbl

REF_MODULES = ["ref_retraction", "ref_replication", "ref_miscitation"]


@pytest.mark.parametrize("name", REF_MODULES)
def test_module_listed(name: str) -> None:
    assert name in module_list()["name"].tolist()
    info = pc.module_info(name)
    assert info.keywords == ("reference",)
    assert info.requires == ()
    assert info.section == "reference"


# -- ref_miscitation (test-module-ref.R: "ref_miscitation") -------------------------


def test_ref_miscitation_custom_db(demo: pc.Paper) -> None:
    test_doi = "10.1037/0003-066x.54.6.408"
    db = pd.DataFrame(
        {
            "doi": [test_doi],
            "reftext": ["The full reference (this is a test)"],
            "warning": ["Lorem ipsum this is a test..."],
        }
    )
    out = module_run(demo, "ref_miscitation", db=db)
    assert out.table["doi"].iloc[0] == test_doi
    # the bib_id of the miscited reference (2 since the demo is bibr 12.x)
    assert out.summary_table[f"miscite_{test_doi}"].tolist() == [2]
    assert out.traffic_light == "yellow"


def test_ref_miscitation_all_matched_papers_reported(demo: pc.Paper) -> None:
    dois = demo.bib["doi"].dropna().unique().tolist()[:2]
    db = pd.DataFrame(
        {
            "doi": dois,
            "reftext": ["Reference A", "Reference B"],
            "warning": ["Warning A", "Warning B"],
        }
    )
    out = module_run(demo, "ref_miscitation", db=db)
    assert out.report[0].startswith("We checked 5 references with DOIs.")
    assert len(out.report) == 3


def test_ref_miscitation_default_db(demo: pc.Paper) -> None:
    out = module_run(demo, "ref_miscitation")
    assert out.traffic_light == "na"  # nothing to check (metacheck 0.4), not green
    assert (
        out.report
        == "We checked 5 references with DOIs. No citations to papers in the miscitation database were found."
    )
    assert list(out.table.columns) == [
        "paper_id",
        "bib_id",
        "doi",
        "citation",
        "reftext",
        "warning",
    ]
    assert len(out.table) == 0
    assert list(out.summary_table.columns) == ["paper_id"]


def test_ref_miscitation_instances() -> None:
    paper = ref_paper(
        ["10.1525/collabra.33267", "10.1016/j.jml.2012.11.001", "10.1371/journal.pone.0090779"],
        cites=[0, 0, [0, 1], 0, 0, 0],
    )
    out = module_run(paper, "ref_miscitation")
    assert out.traffic_light == "yellow"
    assert out.summary_text == "We found 3 commonly miscited papers among the references."
    header, first, second, third = out.report
    assert header.startswith("We checked 3 references with DOIs.")
    assert "*5 of 6 Instances:*" in first
    assert first.count("\n> ") == 5
    assert "*1 Instance:*\n\n> Body sentence 3 cites 0 and 1." in second
    # a miscited paper that is never cited in the text: right_join keeps it, and
    # metacheck quotes its missing sentence as "> NA" (U117)
    assert third.endswith("We found no sentence that cites this paper.")
    assert "> NA" not in third
    assert out.summary_table.columns.tolist() == [
        "paper_id",
        "miscite_10.1525/collabra.33267",
        "miscite_10.1016/j.jml.2012.11.001",
        "miscite_10.1371/journal.pone.0090779",
    ]


def test_ref_miscitation_duplicate_doi_first_bib_id() -> None:
    # U117: metacheck's pivot_wider() makes a list column [0, 1], with a warning
    paper = ref_paper(["10.1525/collabra.33267"] * 2, cites=[0, 1])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = module_run(paper, "ref_miscitation")
    assert out.summary_table["miscite_10.1525/collabra.33267"].tolist() == [0]


def test_ref_miscitation_counts_only_citation_xrefs(demo: pc.Paper) -> None:
    # U117: the demo's "Figure 1" xref (xref_id 1) is not a citation of bib 1
    db = pd.DataFrame({"doi": ["10.1037/0003-066x.54.6.408"], "reftext": ["R"], "warning": ["W"]})
    out = module_run(demo, "ref_miscitation", db=db)
    assert out.table["citation"].isna().tolist() == [True]
    # the uncited reference is still reported, without an "NA" quote
    assert out.report[0].startswith("We checked 5 references with DOIs.")
    assert out.report[1] == (
        "**10.1037/0003-066x.54.6.408**\n\nR\n\nW\n\nWe found no sentence that cites this paper."
    )


def test_ref_miscitation_paperlist_instances_skip_uncited_papers() -> None:
    # U117: in a paper list, the papers that list the reference without citing it
    # added "> NA" instances (metacheck: "*3 Instances:* ... > NA > NA")
    papers = pc.PaperList(
        [
            ref_paper(["10.1525/collabra.33267"], id="a", cites=[0]),
            ref_paper(["10.1525/collabra.33267"], id="b"),
            ref_paper(["10.1525/collabra.33267"], id="c"),
        ]
    )
    out = module_run(papers, "ref_miscitation")
    header, rep = out.report
    assert header.startswith("We checked 3 references with DOIs.")
    assert rep.endswith("*1 Instance:*\n\n> Body sentence 1 cites 0.")
    assert "> NA" not in rep
    assert out.summary_text == "We found 1 commonly miscited paper among the references."


def test_ref_miscitation_paperlist() -> None:
    papers = pc.PaperList(
        [
            ref_paper(["10.1525/collabra.33267"], id="p2", cites=[0]),
            ref_paper(["10.1000/x"], id="p3"),
            ref_paper(
                ["10.1016/j.jml.2012.11.001", "10.1525/collabra.33267"], id="p1", cites=[[0, 1]]
            ),
        ]
    )
    out = module_run(papers, "ref_miscitation")
    st = out.summary_table
    assert st["paper_id"].tolist() == ["p2", "p3", "p1"]
    assert st["miscite_10.1016/j.jml.2012.11.001"].tolist() == [pd.NA, pd.NA, 0]
    assert st["miscite_10.1525/collabra.33267"].tolist() == [0, pd.NA, 1]
    assert out.table["paper_id"].tolist() == ["p2", "p1", "p1"]


# -- ref_replication (test-module-ref.R: "ref_replication") -------------------------


def test_ref_replication_no_references() -> None:
    out = module_run(demo_no_refs(), "ref_replication")
    assert out.traffic_light == "na"
    assert out.table is None
    assert out.report == "We found no references with DOIs, so none could be checked against FLoRA."


def test_ref_replication_no_dois() -> None:
    out = module_run(demo_no_dois(), "ref_replication")
    assert out.traffic_light == "na"
    assert out.table is None


def test_ref_replication_demo(demo: pc.Paper) -> None:
    out = module_run(demo, "ref_replication")
    assert out.traffic_light == "info"
    assert len(out.table) == 1
    assert out.summary_text == "We found 1 replication for 1 original you cited."
    assert out.summary_table["replications"].tolist() == [1]

    out = module_run(demo, "ref_replication", show_outcomes=True)
    assert out.table["replication_outcome"].tolist() == ["failed"]
    assert out.table["replication_type"].tolist() == ["replication"]
    tbl = report_tbl(out)
    # metacheck 0.5.2: the type is in the Replication column's label, not a column of its own
    assert tbl["table"].columns.tolist() == ["Reference", "Replication", "Outcome"]
    assert tbl["colwidths"] == [0.35, 0.45, 0.2]
    assert (
        tbl["table"]["Replication"]
        .iloc[0]
        .endswith(
            "<a href='https://doi.org/10.1177/1474704919852921' target='_blank'>"
            "doi:10.1177/1474704919852921</a>"
        )
    )


def test_ref_replication_both_types_and_links() -> None:
    paper = ref_paper(["10.1126/science.1239918", "10.1093/qje/qjac034"])
    out = module_run(paper, "ref_replication")
    assert (
        out.summary_text == "We found 6 replications and 1 reproduction for 2 originals you cited."
    )
    col = report_tbl(out)["table"]["Replication/Reproduction"].tolist()
    assert all(c.startswith(("<b>[Replication]</b> ", "<b>[Reproduction]</b> ")) for c in col)
    # a replication without a DOI links to its URL
    url_only = out.table["replication_doi"].isna().to_numpy()
    assert url_only.any()
    for c, url in zip(
        [c for c, u in zip(col, url_only, strict=True) if u],
        out.table.loc[url_only, "replication_url"],
        strict=True,
    ):
        assert f"<a href='{url}' target='_blank'>" in c


def test_ref_replication_reproductions_only() -> None:
    out = module_run(ref_paper(["10.1038/s41562-023-01655-0"]), "ref_replication")
    assert out.summary_text == "We found 1 reproduction for 1 original you cited."
    assert report_tbl(out)["table"].columns.tolist() == ["Reference", "Reproduction"]


def test_ref_replication_trailing_url_removed() -> None:
    out = module_run(ref_paper(["10.1016/j.biopsycho.2018.08.007"]), "ref_replication")
    ref = out.table["replication_ref"].iloc[0]
    assert ref.endswith("Retrieved from")
    assert "https://purl.utwente.nl/essays/100571" in report_tbl(out)["table"].iloc[0, 1]


def test_ref_replication_already_cited() -> None:
    out = module_run(
        ref_paper(["10.1037/0003-066x.54.6.408", "10.1177/1474704919852921"]), "ref_replication"
    )
    assert out.traffic_light == "na"
    assert len(out.table) == 0
    assert out.report == (
        "We checked 2 references with DOIs. We found no replications or reproductions "
        "in the FLoRA database to add for the originals you cited."
    )
    # U116: only the paper's own references count (metacheck compares with every
    # paper of a list, so "rep" citing the replication hid it from "orig")
    papers = pc.PaperList(
        [
            ref_paper(["10.1037/0003-066x.54.6.408"], id="orig"),
            ref_paper(["10.1177/1474704919852921"], id="rep"),
        ]
    )
    out = module_run(papers, "ref_replication")
    assert out.traffic_light == "info"
    assert out.summary_table["replications"].tolist() == [1, 0]
    assert out.table["replication_doi"].str.lower().tolist() == ["10.1177/1474704919852921"]


# -- ref_retraction (test-module-ref.R: "ref_retraction") ---------------------------


def test_ref_retraction_no_references() -> None:
    out = module_run(demo_no_refs(), "ref_retraction")
    assert out.traffic_light == "na"
    assert out.table is None


def test_ref_retraction_no_dois() -> None:
    out = module_run(demo_no_dois(), "ref_retraction")
    assert out.traffic_light == "na"
    assert out.table is None


def test_ref_retraction_demo(demo: pc.Paper) -> None:
    out = module_run(demo, "ref_retraction")
    assert out.traffic_light == "info"
    assert len(out.table) == 1
    assert out.table["retractionwatch"].tolist() == ["Retraction"]
    assert out.table.columns.tolist() == [
        "paper_id",
        "bib_id",
        "doi",
        "text",
        "retractionwatch",
        "retraction_date",
        "notice_after_paper",
    ]
    assert out.summary_table["retractionwatch"].tolist() == [1]
    assert out.na_replace == 0
    text, table = out.report
    assert text.startswith("We checked 5 references with DOIs. You cited 1 article in the")
    assert isinstance(table, ReportTable)
    assert table.data.columns.tolist() == ["Reference", "RW Type", "Notice date"]


def test_ref_retraction_paperlist_order() -> None:
    papers = pc.PaperList(
        [
            ref_paper(["10.3390/nano14090769"], id="b"),
            ref_paper(["10.1000/x"], id="c"),
            ref_paper(["10.1371/journal.ppat.1000066", "10.1016/j.ejogrb.2018.03.041"], id="a"),
        ]
    )
    out = module_run(papers, "ref_retraction")
    assert out.summary_text == "You cited 3 articles in the RetractionWatch database."
    assert out.summary_table["paper_id"].tolist() == ["b", "c", "a"]
    assert out.summary_table["retractionwatch"].tolist() == [1, 0, 2]
    assert out.table["paper_id"].tolist() == ["b", "a", "a"]
    has_dates = "retraction_date" in pc.retractionwatch().columns
    assert out.table["retractionwatch"].tolist() == [
        "Correction",
        "Expression of concern;Retraction" if has_dates else "Retraction;Expression of concern",
        "Expression of concern",
    ]


def test_ref_retraction_no_hits() -> None:
    out = module_run(ref_paper(["10.1000/not.in.rw", None, ""]), "ref_retraction")
    assert out.traffic_light == "na"
    assert out.report == (
        "We checked 1 of 3 references; 2 had no DOI. "
        "No citations to articles in the RetractionWatch database were found."
    )


def test_ref_replication_no_hits_singular() -> None:
    out = module_run(ref_paper(["10.1000/not.in.flora"]), "ref_replication")
    assert out.traffic_light == "na"
    # U82: metacheck says "1 references"
    assert out.report == (
        "We checked 1 reference with a DOI. "
        "No citations to original studies in the FLoRA database were found."
    )


# -- all three -----------------------------------------------------------------------


@pytest.mark.parametrize("name", REF_MODULES)
def test_paperlist_equals_single_papers(name: str, psychsci: pc.PaperList) -> None:
    """Like ref_consistency's iteration test: a paper list gives the rows of its papers."""
    papers = pc.PaperList([*psychsci, pc.demopaper()])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        whole = module_run(papers, name).table
        parts = [module_run(p, name).table for p in papers]
    parts = [p for p in parts if p is not None]
    expected = pd.concat(parts, ignore_index=True) if parts else None
    if whole is None or expected is None:
        assert whole is None and expected is None
        return
    pd.testing.assert_frame_equal(
        whole.reset_index(drop=True), expected, check_dtype=False, check_index_type=False
    )


@pytest.mark.parametrize("name", REF_MODULES)
def test_does_not_mutate_paper(name: str) -> None:
    paper = ref_paper(
        ["10.1177/0956797614520714", "10.1037/0003-066x.54.6.408", "10.1525/collabra.33267"],
        cites=[0, [1, 2]],
    )
    before = paper.copy()
    module_run(paper, name)
    assert paper == before


@pytest.mark.parametrize("name", REF_MODULES)
def test_test_paper(name: str) -> None:
    out = module_run(pc.test_paper(["No references here."]), name)
    assert out.traffic_light == "na"
    if name == "ref_miscitation":
        assert out.summary_text == "No citations to papers in the miscitation database were found."
    elif name == "ref_replication":
        assert out.summary_text == (
            "We found no references with DOIs, so none could be checked against FLoRA."
        )
    else:
        assert out.summary_text == "We found no references with DOIs."


# -- tools::toTitleCase() (used for the replication/reproduction labels) -------------

TITLE_CASE = [
    ("replication", "Replication"),
    ("reproduction", "Reproduction"),
    ("a replication of the thing", "a Replication of the Thing"),
    ("the art of war: a history", "The Art of War: a History"),
    ('"quoted words" in text', '"Quoted Words" in Text'),
    ("'single' quotes here", "'single' Quotes Here"),
    ("well-known self-test of the method", "Well-Known Self-Test of the Method"),
    ("HTML and LaTeX in U.S. data", "HTML and LaTeX in U.S. Data"),
    ("using ggplot2 for the analysis", "using ggplot2 for the Analysis"),
    ("mixed CASE words like iPhone and eBay", "Mixed CASE Words Like iPhone and eBay"),
    ("from here to there - and back", "From Here to There - and Back"),
    ("x", "x"),
    ("  leading and trailing  ", "  Leading and Trailing  "),
    ("one/two (three) four", "One/Two (Three) Four"),
    ("title: the subtitle", "Title: The Subtitle"),
    ("title - and more", "Title - and more"),
    ("it is what it is", "it is What it is"),
    (None, None),
    ("", ""),
]


def test_to_title_case_matches_r() -> None:
    """Outputs recorded from R 4.5.3 ``tools::toTitleCase()``."""
    from metacheck.modules.ref_replication import _to_title_case

    inputs = [i for i, _ in TITLE_CASE]
    assert _to_title_case(inputs) == [o for _, o in TITLE_CASE]


# -- review: db key types, NA-DOI instances, R errors, scaling ------------------------


def test_ref_miscitation_nan_db_matches_nothing() -> None:
    # an all-NaN (float64) doi column is R's logical NA column; U117: a missing
    # DOI matches no reference (metacheck joins it to the references without a DOI)
    paper = ref_paper([None, "10.1000/x"], cites=[0, 1, 0])
    db = pd.DataFrame({"doi": [float("nan")], "reftext": ["r"], "warning": ["w"]})
    out = module_run(paper, "ref_miscitation", db=db)
    assert out.traffic_light == "na"
    assert out.summary_table.columns.tolist() == ["paper_id"]
    assert db["doi"].dtype == "float64"  # the input is not modified


@pytest.mark.parametrize(
    "doi", [pd.Series([], dtype="float64"), pd.Series([1.0]), pd.Series([1], dtype="Int64")]
)
def test_ref_miscitation_non_text_db_doi(doi: pd.Series) -> None:
    # metacheck 0.4 compares the DOIs as lower-case text (U157), so a numeric or integer
    # column is read as text and matches nothing (0.3: "Can't join `x$doi` with `y$doi`
    # due to incompatible types.")
    paper = ref_paper(["10.1000/x"], cites=[0])
    db = pd.DataFrame({"doi": doi, "reftext": ["r"] * len(doi), "warning": ["w"] * len(doi)})
    out = module_run(paper, "ref_miscitation", db=db)
    assert out.traffic_light == "na"
    assert len(out.table) == 0


def test_ref_miscitation_factor_db() -> None:
    paper = ref_paper(["10.1000/y", "10.1000/x"], cites=[0, 1, 1])
    db = pd.DataFrame(
        {
            "doi": pd.Categorical(["10.1000/x", "10.1000/y"]),
            "reftext": ["a", "b"],
            "warning": ["1", "2"],
        }
    )
    out = module_run(paper, "ref_miscitation", db=db)
    assert out.table["doi"].tolist() == ["10.1000/y", "10.1000/x", "10.1000/x"]


def test_ref_miscitation_na_doi_rows_are_not_instances() -> None:
    # U117: metacheck matches the database's NA DOI to the reference without a
    # DOI, whose citations then show up as NA instances of every DOI
    paper = ref_paper([None, "10.1000/x", "10.1000/a"], cites=[1, 0, 1, 0, 2, 1, 1, 0, 1])
    db = pd.DataFrame(
        {
            "doi": ["10.1000/x", None, "10.1000/a"],
            "reftext": ["RX", "RN", "RA"],
            "warning": ["WX", "WN", "WA"],
        }
    )
    header, x, a = module_run(paper, "ref_miscitation", db=db).report
    assert header.startswith("We checked 2 of 3 references; 1 had no DOI.")
    assert x.endswith(
        "*5 Instances:*\n\n> Body sentence 1 cites 1.\n\n> Body sentence 3 cites 1.\n\n"
        "> Body sentence 6 cites 1.\n\n> Body sentence 7 cites 1.\n\n> Body sentence 9 cites 1."
    )
    assert a.endswith("*1 Instance:*\n\n> Body sentence 5 cites 2.")


def _naive_instances(xrefs: pd.DataFrame, warn_doi: str) -> list[object]:
    """The in-text citations of *warn_doi*, element by element (no missing ones)."""
    return [
        c
        for d, c in zip(xrefs["doi"], xrefs["citation"], strict=True)
        if not pd.isna(d) and d == warn_doi and not pd.isna(c)
    ]


def test_ref_miscitation_many_citations_is_fast_and_exact() -> None:
    import random
    import time

    rng = random.Random(1)
    dois = [f"10.1000/m{i}" for i in range(400)]
    cites = [rng.randrange(400) for _ in range(4000)]
    paper = ref_paper(dois, cites=cites)
    db = pd.DataFrame({"doi": dois[::2], "reftext": ["r"] * 200, "warning": ["w"] * 200})
    start = time.perf_counter()
    out = module_run(paper, "ref_miscitation", db=db)
    assert time.perf_counter() - start < 5
    assert len(out.report) == 201
    assert out.report[0].startswith("We checked 400 references with DOIs.")
    assert out.summary_table.shape == (1, 201)
    # compare the instance counts with a naive scan of the detailed table
    table = out.table
    for doi, rep in zip(dict.fromkeys(table["doi"]), out.report[1:], strict=True):
        n = len(_naive_instances(table, doi))
        if n == 0:
            assert rep.endswith("We found no sentence that cites this paper.")
            continue
        head = min(n, 5)
        label = f"{head} of {n}" if head < n else f"{head}"
        assert f"*{label} Instance" in rep


@pytest.mark.parametrize("name", ["ref_retraction", "ref_replication"])
def test_bibr10_paper_without_bib_text_id_runs(name: str, upstream_dir) -> None:
    # metacheck 0.5.2 removed inst/demos/golden_bibr_10_2.json; ref_table() now joins a
    # bib without text_id (R stopped with "Join columns in `x` must be present")
    path = (
        upstream_dir / "tests" / "testthat" / "fixtures" / "formats" / "bibr10_to_err_is_human.json"
    )
    paper = pc.read(path)
    out = module_run(paper, name)
    assert out.traffic_light in {"na", "info", "green", "yellow", "red"}


# -- DOIs match whatever their case (U157) ------------------------------------------


def test_ref_retraction_matches_doi_case_insensitively() -> None:
    # RetractionWatch lists the retracted Wakefield et al. (1998) Lancet paper as
    # 10.1016/S0140-6736(97)11096-0; references carry lower-case DOIs
    out = module_run(ref_paper(["10.1016/s0140-6736(97)11096-0"]), "ref_retraction")
    assert out.traffic_light == "info"
    assert out.table["doi"].tolist() == ["10.1016/s0140-6736(97)11096-0"]  # the paper's own DOI
    assert out.table["retractionwatch"].tolist() == ["Correction;Retraction"]
    assert out.summary_table["retractionwatch"].tolist() == [1]


@pytest.mark.parametrize("doi", ["10.1212/WNL.57.3.445", "10.1212/wnl.57.3.445"])
def test_ref_retraction_joins_notices_of_case_variants(doi: str) -> None:
    # RetractionWatch has 10.1212/wnl.57.3.445 (Retraction) and 10.1212/WNL.57.3.445
    # (Expression of concern) as separate rows: a citation of the DOI gets both
    # notices, joined as RetractionWatch joins those of one DOI, and is one article
    out = module_run(ref_paper([doi, "10.1000/x"]), "ref_retraction")
    assert out.table["bib_id"].tolist() == [0]
    assert out.table["doi"].tolist() == [doi]
    has_dates = "retraction_date" in pc.retractionwatch().columns
    assert out.table["retractionwatch"].tolist() == [
        "Expression of concern;Retraction" if has_dates else "Retraction;Expression of concern"
    ]
    assert out.table.columns.tolist() == [
        "paper_id",
        "bib_id",
        "doi",
        "text",
        "retractionwatch",
        "retraction_date",
        "notice_after_paper",
    ]
    assert out.summary_text == "You cited 1 article in the RetractionWatch database."


def test_ref_replication_matches_doi_case_insensitively() -> None:
    from metacheck.db.replications import FLoRA

    lower = FLoRA()["doi_o"].dropna().iloc[0]
    upper = lower.upper()
    out_lower = module_run(ref_paper([lower]), "ref_replication")
    out_upper = module_run(ref_paper([upper]), "ref_replication")
    assert out_upper.traffic_light == out_lower.traffic_light == "info"
    assert len(out_upper.table) == len(out_lower.table) > 0
    assert set(out_upper.table["doi"]) == {upper}
    assert out_upper.summary_text == out_lower.summary_text


def test_ref_replication_already_cited_ignores_case() -> None:
    from metacheck.db.replications import FLoRA

    flora = FLoRA()
    row = flora.loc[flora["doi_r"].notna() & (flora["doi_r"] != "")].iloc[0]
    others = flora.loc[flora["doi_o"] == row["doi_o"], "doi_r"].dropna().str.lower()
    out = module_run(ref_paper([row["doi_o"], row["doi_r"].upper()]), "ref_replication")
    shown = set() if out.table is None else set(out.table["replication_doi"].str.lower())
    assert row["doi_r"].lower() not in shown
    assert shown <= set(others)


def test_ref_miscitation_matches_doi_case_insensitively() -> None:
    db = pd.DataFrame({"doi": ["10.1000/ABC"], "reftext": ["Ref"], "warning": ["Careful"]})
    out = module_run(ref_paper(["10.1000/abc"], cites=[0]), "ref_miscitation", db=db)
    assert out.traffic_light == "yellow"
    assert out.table["doi"].tolist() == ["10.1000/abc"]


# -- publication-date comparisons (#716) --------------------------------------------


def test_ref_retraction_gives_notice_dates_and_after_paper_flag() -> None:
    """Port of test-module-ref.R: ref_retraction gives the date of each notice (#716)."""
    import datetime as dt

    from metacheck.db import databases

    if "retraction_date" not in pc.retractionwatch().columns:
        # Provide a 3-column user copy with Wakefield's exact notices/dates
        # until the bundled retractionwatch.json.gz is regenerated from R.
        rw_3col = pd.DataFrame(
            {
                "doi": pd.array(["10.1016/S0140-6736(97)11096-0"], dtype="string"),
                "retractionwatch": pd.array(["Correction;Retraction"], dtype="string"),
                "retraction_date": pd.array(["2004-03-06;2010-02-06"], dtype="string"),
            }
        )
        databases.write_database(
            rw_3col,
            databases.user_database_path("retractionwatch"),
            "retractionwatch",
            dt.date.today() + dt.timedelta(days=365),
        )

    p = ref_paper(["10.1016/s0140-6736(97)11096-0"])
    # a manuscript has no publication date
    mo = module_run(p, "ref_retraction")
    assert mo.table["retractionwatch"].tolist() == ["Correction;Retraction"]
    assert mo.table["retraction_date"].tolist() == ["2004-03-06;2010-02-06"]
    assert pd.isna(mo.table["notice_after_paper"].iloc[0])
    rep_text, rep_tbl = mo.report
    assert rep_tbl.data.columns.tolist() == ["Reference", "RW Type", "Notice date"]
    assert rep_tbl.data["Notice date"].tolist() == ["2004-03-06; 2010-02-06"]
    assert "could not have been known" not in rep_text

    # published before the first notice: the authors could not know of either
    p_before = ref_paper(["10.1016/s0140-6736(97)11096-0"])
    p_before.info = p_before.info.assign(published_date=pd.array(["2003-05-01"], dtype="string"))
    mo = module_run(p_before, "ref_retraction")
    assert bool(mo.table["notice_after_paper"].iloc[0]) is True
    assert "could not have been known" in mo.report[0]

    # published between the two notices, or in the year of the first
    for pub in ("2006", "2004"):
        p_later = ref_paper(["10.1016/s0140-6736(97)11096-0"])
        p_later.info = p_later.info.assign(published_date=pd.array([pub], dtype="string"))
        mo = module_run(p_later, "ref_retraction")
        assert bool(mo.table["notice_after_paper"].iloc[0]) is False


def test_ref_replication_leaves_out_replications_published_over_a_year_after_paper() -> None:
    """Port of test-module-ref.R: ref_replication date filter (#716)."""
    from metacheck.db.replications import FLoRA, _ref_replication_year

    fl = FLoRA()
    yr = _ref_replication_year(fl["apa_ref_r"], in_brackets=True)
    doi_o_lower = fl["doi_o"].str.lower()
    dup_o = set(doi_o_lower[doi_o_lower.duplicated()].dropna().tolist())
    chosen_doi = None
    chosen_year = None
    for idx, y in enumerate(yr):
        doi_r = fl["doi_r"].iloc[idx]
        doi_o = fl["doi_o"].iloc[idx]
        if (
            y is not None
            and pd.notna(doi_r)
            and str(doi_r) != ""
            and pd.notna(doi_o)
            and str(doi_o) != ""
            and str(doi_o).lower() not in dup_o
        ):
            chosen_doi = str(doi_o)
            chosen_year = y
            break
    assert chosen_doi is not None and chosen_year is not None

    # a manuscript without a date gets the reminder
    p = ref_paper([chosen_doi])
    assert len(module_run(p, "ref_replication").table) == 1

    # so does a paper of the year before the replication
    p_one_before = ref_paper([chosen_doi])
    p_one_before.info = p_one_before.info.assign(
        published_date=pd.array([f"{chosen_year - 1:d}-06-01"], dtype="string")
    )
    assert len(module_run(p_one_before, "ref_replication").table) == 1

    # a paper from two years before it does not, and the report says so
    p_two_before = ref_paper([chosen_doi])
    p_two_before.info = p_two_before.info.assign(
        published_date=pd.array([str(chosen_year - 2)], dtype="string")
    )
    mo = module_run(p_two_before, "ref_replication")
    assert len(mo.table) == 0
    assert "We left out 1 replication" in mo.report


def test_ref_replication_year_reads_dates_and_references() -> None:
    """Port of test-module-ref.R: .ref_replication_year (#716)."""
    from metacheck.db.replications import _ref_replication_year

    assert _ref_replication_year(["2022-01-06", "2015-05", "2005", None, "January 2020"]) == [
        2022,
        2015,
        2005,
        None,
        None,
    ]
    assert _ref_replication_year(
        [
            "Nauts, S., & Wigboldus, D. (2014). Forming impressions (1946).",
            "Open Science Collaboration (2015a, May). Estimating",
            "No year here (in press).",
        ],
        in_brackets=True,
    ) == [2014, 2015, None]


def test_ref_miscitation_uses_bib_match_doi() -> None:
    db = pd.DataFrame({"doi": ["10.1000/matched"], "reftext": ["Ref"], "warning": ["Careful"]})
    paper = ref_paper([None], cites=[0])
    paper["bib_match"] = pd.DataFrame(
        {
            "bib_id": pd.array([0], dtype="Int64"),
            "doi": pd.array(["10.1000/matched"], dtype="string"),
        }
    )
    out = module_run(paper, "ref_miscitation", db=db)
    assert out.traffic_light == "yellow"
    assert out.table["doi"].tolist() == ["10.1000/matched"]
    assert len(out.table) == 1
    assert pd.notna(out.table["citation"].iloc[0])


# -- empty paper lists (U79) --------------------------------------------------------


@pytest.mark.parametrize("name", REF_MODULES)
def test_empty_paperlist(name: str) -> None:
    out = module_run(pc.PaperList([]), name)
    assert out.summary_table.columns.tolist()[0] == "paper_id"
    assert len(out.summary_table) == 0


def test_ref_consistency_counts_bib_xrefs_of_older_bibr_exports() -> None:
    # U207: an older bibr export marks a citation "bib" (xref_id = bib_id), Grobid "bibr";
    # metacheck only read "bibr", so all references of a bibr export were never cited
    for xref_type in ("bib", "bibr"):
        paper = ref_paper(["10.1/a", "10.1/b", "10.1/c"], cites=[0, 1])
        # Give the uncited reference readable author+year columns so ref_unlinked checks it (0.6.1.34+)
        paper.bib["authors"] = pd.Series(["Alpha, A.", "Beta, B.", "Smith, A."], dtype="string")
        paper.bib["year"] = pd.Series(["2018", "2019", "2020"], dtype="string")
        # an older export: no schema 12.x, and the xref_id is the cited bib_id
        paper.info = paper.info.drop(columns="schema_version")
        paper.xref["xref_id"] = paper.xref["target_id"]
        paper.xref = paper.xref.drop(columns="target_id")
        paper.xref["xref_type"] = pd.array([xref_type] * 2, dtype="string")
        summary = module_run(paper, "ref_consistency").summary_table
        assert summary["n_bib"].tolist() == [3], xref_type
        assert summary["n_xrefs"].tolist() == [2], xref_type
        assert summary["n_extra"].tolist() == [1], xref_type  # reference 2 is not cited
        assert summary["n_missing"].tolist() == [0], xref_type
