"""Tests for #529 (ref_accuracy), #719 (funding_check), and #571 (affiliation_check)."""

from __future__ import annotations

import pandas as pd

from metacheck import module_run
from metacheck import test_paper as make_test_paper


def test_ref_accuracy_counts_crossref_as_no_doi_and_na_when_zero_checked() -> None:
    paper = make_test_paper(
        text=[
            "See Smith (2020) and Jones (2021).",
            "Smith, A. (2020). Study one. Journal A.",
            "Jones, B. (2021). Study two. Journal B.",
        ]
    )
    paper.bib = pd.DataFrame(
        {
            "bib_id": pd.Series([1, 2], dtype="Int64"),
            "text_id": pd.Series([2, 3], dtype="Int64"),
            "doi": pd.Series([None, None], dtype="string"),
            "title": pd.Series(["Study one", "Study two"], dtype="string"),
            "year": pd.Series([2020, 2021], dtype="Int64"),
            "authors": pd.Series(["Smith, A.", "Jones, B."], dtype="string"),
            "container": pd.Series(["Journal A", "Journal B"], dtype="string"),
        }
    )
    paper.bib_match = pd.DataFrame(
        {
            "bib_id": pd.Series([1, 2], dtype="Int64"),
            "doi": pd.Series(["10.1234/smith2020", None], dtype="string"),
            "title": pd.Series(["Study one", None], dtype="string"),
            "year": pd.Series([2020, pd.NA], dtype="Int64"),
            "container": pd.Series(["Journal A", None], dtype="string"),
            "score": pd.Series([120.0, pd.NA], dtype="Float64"),
            "authors": pd.Series(
                [pd.DataFrame({"family": ["Smith"], "given": ["A."]}), None], dtype=object
            ),
        }
    )
    res = module_run(paper, "ref_accuracy")
    assert res.traffic_light == "na"
    assert int(res.summary_table.iloc[0]["refs_checked"]) == 0
    assert int(res.summary_table.iloc[0]["no_doi"]) == 2
    assert int(res.summary_table.iloc[0]["crossref_matched"]) == 1
    assert "CrossRef found a candidate DOI for 1" in res.summary_text
    assert "10.1234/smith2020" in "\n".join(str(b) for b in res.report)


def test_funding_check_719_fixes() -> None:
    p1 = make_test_paper(text=["There is no funding."])
    assert module_run(p1, "funding_check").traffic_light == "green"

    p2 = make_test_paper(
        text=[
            "Author contributions: Conceptualization: A.B.; Funding acquisition: C.D.; Writing: A.B."
        ]
    )
    assert module_run(p2, "funding_check").traffic_light == "red"

    p3 = make_test_paper(text=["None."])
    p3.section = pd.DataFrame(
        {
            "section_id": pd.Series([1], dtype="Int64"),
            "header": pd.Series(["Funding"], dtype="string"),
            "level": pd.Series([1], dtype="Int64"),
            "section_type": pd.Series(["funding"], dtype="string"),
        }
    )
    p3.text["section_id"] = pd.Series([1], dtype="Int64")
    r3 = module_run(p3, "funding_check")
    assert r3.traffic_light == "green"
    assert "Funding None" in str(r3.table.iloc[0]["text"])

    p4 = make_test_paper(
        text=["This replication study supports the main conclusions of the paper."]
    )
    assert module_run(p4, "funding_check", overinclusive=True).traffic_light == "red"
