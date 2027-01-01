"""Funders and a license that only the record bibr matched to a paper knows (#861).

Ports the ``(#861)`` tests of metacheck's ``tests/testthat/test-bibr-integration.R``.
``bibr_13_0_matched.json`` is its fixture ``v13_full.json``. In Python ``use_bibr`` is on by
default.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc

FIXTURE = Path(__file__).parent / "fixtures" / "bibr_13_0_matched.json"
NSF = "National Science Foundation"


def _export(paper_id: str = "demo", **match: Any) -> pc.Paper:
    """The paper as bibr exports it, with the columns *match* of its matched record changed."""
    p = pc.read(FIXTURE)
    p.paper_id = paper_id
    _match(p, **match)
    return p


def _match(p: pc.Paper, **values: Any) -> None:
    for column, value in values.items():
        p.info_match[column] = pd.Series([value] * len(p.info_match), dtype=object)


def _paper(paper_id: str = "demo", **match: Any) -> pc.Paper:
    """The same paper with its funding and license on the matched record only."""
    p = _export(paper_id, **match)
    p.funding = p.funding.iloc[0:0]
    for column in ("funding_statement", "license", "license_url", "license_spdx"):
        p.info[column] = pd.Series([None] * len(p.info), dtype="string")
    return p


def _funding(papers: Any, **kwargs: Any) -> Any:
    return pc.module_run(papers, "funding_check", **kwargs)


def _license(papers: Any) -> Any:
    return pc.module_run(papers, "license_check")


def _text(mo: Any) -> str:
    return " ".join([mo.report] if isinstance(mo.report, str) else [str(r) for r in mo.report])


@pytest.mark.parametrize(
    "score", [0.30, 0.90, 0.9899, 1.0001, 99, None, float("nan"), float("inf"), "1", True]
)
def test_weak_missing_or_invalid_matches_are_ignored(score: Any) -> None:
    p = _paper(score=score)
    funding = _funding(p)
    assert funding.traffic_light == "red"
    assert len(funding.matched_funders) == 0
    assert _license(p).traffic_light == "na"


def test_a_match_without_a_score_is_ignored() -> None:
    p = _paper()
    p.info_match = p.info_match.drop(columns="score")
    assert len(_funding(p).matched_funders) == 0
    assert _license(p).traffic_light == "na"


def test_even_a_score_of_1_requires_the_doi_of_the_paper() -> None:
    def paper(paper_id: str, own_doi: str | None, **match: Any) -> pc.Paper:
        p = _paper(paper_id, score=1.0, **match)
        p.info["doi"] = pd.Series([own_doi], dtype="string")
        return p

    papers = pc.PaperList(
        [
            paper("other", "10.1234/other"),
            paper("demo", "https://doi.org/10.1234/DEMO"),
            paper("missing", "10.1234/demo", doi=None),
            paper("unknown", None),
            paper("malformed", "unknown", doi="unknown"),
        ]
    )
    assert _funding(papers).matched_funders["paper_id"].tolist() == ["demo"]
    assert _license(papers).table["paper_id"].tolist() == ["demo"]


def test_a_matched_record_gives_context_but_no_declaration() -> None:
    p = _paper()
    off = _funding(p, use_bibr=False)
    assert off.traffic_light == "red"
    assert len(off.matched_funders) == 0
    assert NSF not in _text(off)

    on = _funding(p)
    assert on.traffic_light == "red"
    row = on.summary_table.iloc[0]
    assert not row["funding_found"]
    assert pd.isna(row["funding_source"])
    assert (row["funder_n"], row["award_n"]) == (0, 0)
    assert len(on.funders) == 0
    assert on.matched_funders.to_dict("list") == {
        "paper_id": ["demo"],
        "service": ["crossref"],
        "score": [0.99],
        "funder": [NSF],
        "funder_doi": ["10.13039/100000001"],
        "award_ids": [["12345"]],
    }
    assert "matched" in _text(on)
    assert "Crossref" in _text(on)


def test_the_document_comes_before_the_version_of_record() -> None:
    p = _paper()
    p.info["license_url"] = pd.Series(["https://example.org/rights"], dtype="string")
    p.text.loc[0, "text"] = "This preprint is licensed under CC BY-NC-ND 4.0."
    res = _license(p)
    assert res.traffic_light == "yellow"
    row = res.table.iloc[0]
    assert (row["license"], row["found_by"]) == ("CC-BY-NC-ND-4.0", "text")
    assert pd.isna(row["license_url"])

    p = _paper()
    p.text.loc[0, "text"] = "All rights reserved."
    row = _license(p).table.iloc[0]
    assert (row["license_kind"], row["found_by"]) == ("restricted", "text")
    assert pd.isna(row["license"])
    p.info["license_spdx"] = pd.Series(["CC0-1.0"], dtype="string")
    row = _license(p).table.iloc[0]
    assert (row["license"], row["found_by"]) == ("CC0-1.0", "bibr")


def _two_matches(paper_id: str) -> pc.Paper:
    """A paper whose better record (by score) comes last."""
    p = _paper(paper_id, score=1.0, license_spdx=None)  # its license URL is used
    other = _paper().info_match.copy()
    funder = copy.deepcopy(other["funder"].iloc[0])
    funder[0]["name"] = "Other funder"
    other["funder"] = pd.Series([funder], dtype=object)
    for column, value in (("service", "openalex"), ("license_spdx", "CC0-1.0")):
        other[column] = value
    other["license_url"] = None
    p.info_match = pd.DataFrame(
        {c: [*other[c].tolist(), *p.info_match[c].tolist()] for c in other.columns}
    )
    return p


def test_the_best_usable_match_of_each_paper() -> None:
    text = _two_matches("text")
    text.text.loc[0, "text"] = "This research received no external funding."
    p = _two_matches("demo")
    papers = pc.PaperList([p, _export("declared"), text])
    funding = _funding(papers)
    assert funding.summary_table["funding_found"].tolist() == [False, True, True]
    assert funding.funders["funder"].tolist() == ["NSF"]
    assert funding.matched_funders["paper_id"].tolist() == ["demo"]
    assert funding.matched_funders["funder"].tolist() == [NSF]

    res = _license(p)
    assert res.table[["license", "found_by"]].values.tolist() == [["CC-BY-4.0", "match"]]
    assert res.traffic_light == "info"
    assert "matched record" in _text(res)
    assert "matched record" in res.summary_text
    licenses = _license(papers)
    assert licenses.table["found_by"].tolist() == ["match", "bibr", "match"]
    assert licenses.summary_table["found_by"].tolist() == ["match", "bibr", "match"]
    assert "matched record" in _text(licenses)
    assert "open license was found in 1 of 3 papers" in licenses.summary_text
    assert "2 papers" in licenses.summary_text


def test_a_matched_license_is_informational_even_when_restricted() -> None:
    p = _paper(license_spdx="CC-BY-NC-ND-4.0")
    p.info_match = p.info_match.drop(columns="license_url")
    res = _license(p)
    assert res.traffic_light == "info"
    assert res.summary_table["found_by"].tolist() == ["match"]
    assert not res.summary_table["open"].iloc[0]
    assert "CC-BY-NC-ND-4.0" in _text(res)


def test_matches_stay_with_their_own_paper() -> None:
    other = _paper("other", year="2026")  # an integer in the other export
    other.info["doi"] = pd.Series(["10.1234/other"], dtype="string")
    plain = pc.test_paper(["An article with no matches."])
    papers = pc.PaperList([other, _paper(), plain])
    assert _funding(papers).matched_funders["paper_id"].tolist() == ["demo"]
    licenses = _license(papers)
    assert licenses.table["paper_id"].tolist() == ["demo"]
    assert "No license was found for 2 papers" in _text(licenses)


def test_notices_and_declared_statements_have_no_matched_funders() -> None:
    notice = _paper("notice")
    notice.info["article_type"] = pd.Series(["correction"], dtype="string")
    declared = _paper("declared")
    declared.info["funding_statement"] = pd.Series(["None."], dtype="string")
    res = _funding(pc.PaperList([notice, declared]))
    assert res.summary_table["funding_found"].tolist() == [False, True]
    assert len(res.matched_funders) == 0
    assert NSF not in _text(res)


def test_incomplete_fields_leave_the_other_data_usable() -> None:
    funders = [
        {"name": NSF, "funder_doi": [], "award": ["12345"]},
        {"name": ["one", "two"]},
    ]
    p = _paper(funder=funders, license_spdx=[])
    p.info_match = p.info_match.drop(columns="service")
    matched = _funding(p).matched_funders
    assert matched["funder"].tolist() == [NSF]
    assert matched[["funder_doi", "service"]].isna().all(axis=None)
    assert _license(p).table["license"].tolist() == ["CC-BY-4.0"]


def test_a_record_without_usable_data_leaves_the_next_match() -> None:
    funders = [{"name": NSF}, {"name": "Wellcome Trust", "award": ["WT-99"]}]
    p = _paper(service="openalex", funder=funders)
    empty = _paper(
        score=1.0, funder=[{"name": " "}], license_spdx=None, license_url=None
    ).info_match
    p.info_match = pd.DataFrame(
        {c: [*empty[c].tolist(), *p.info_match[c].tolist()] for c in empty.columns}
    )
    res = _funding(p)
    assert res.matched_funders["funder"].tolist() == [NSF, "Wellcome Trust"]
    assert res.matched_funders["award_ids"].tolist()[1] == ["WT-99"]
    assert "OpenAlex" in _text(res)
    assert _license(p).table["license"].tolist() == ["CC-BY-4.0"]
