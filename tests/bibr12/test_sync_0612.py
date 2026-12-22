"""Port of upstream 0.5.2.39 -> 0.6.1.2 bibr12/v13, extraction_quality, export, stats tests."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

import metacheck as pc
from metacheck.io.bibr12 import BIBR12_COLS, BIBR12_TABLES, _bibr12_doi, paper_to_bibr12
from metacheck.papers import extraction_quality
from metacheck.papers.citations import (
    _date_parts,
    expand_page_range,
    export_references,
    paper_to_bibtex,
)
from metacheck.statout.match_reported import match_reported_output
from metacheck.stats.core import _non_ref_text_rows, _paper_says_one_sided
from metacheck.text.extract import _table_split_header

FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "upstream"
    / "metacheck"
    / "tests"
    / "testthat"
    / "fixtures"
    / "bibr12"
)


def test_bibr12_always_includes_text_kind_and_v13_tables_and_strips_on_v12_write(
    tmp_path: Path,
) -> None:
    assert "kind" in BIBR12_COLS["text"]
    for tbl in ("bib_author", "equation", "stat"):
        assert tbl in BIBR12_TABLES
        assert tbl in BIBR12_COLS

    # Reading a 12.0 paper includes text.kind and empty bib_author/equation/stat tables
    p12 = pc.read(FIXTURES / "full.json")
    assert "kind" in p12.text.columns
    for tbl in ("bib_author", "equation", "stat"):
        assert tbl in p12

    # Writing back as schema 12.0 strips text.kind and v13-only tables
    out12 = paper_to_bibr12(p12, target_version="12.0")
    assert "stat" not in out12
    assert "equation" not in out12
    assert "bib_author" not in out12
    assert all("kind" not in row for row in out12["text"])


def test_bibr12_doi_cleans_and_validates() -> None:
    assert _bibr12_doi(
        ["https://doi.org/10.1234/abc.1", "doi:10.1234/abc.1.", "not-a-doi", "", None]
    ) == [
        "10.1234/abc.1",
        "10.1234/abc.1",
        None,
        None,
        None,
    ]


def test_extraction_quality_single_and_paperlist() -> None:
    p_ok = pc.demopaper()
    q_ok = extraction_quality(p_ok)
    assert len(q_ok) == 1
    assert bool(q_ok["abstained"].iloc[0]) is False
    assert bool(q_ok["incomplete"].iloc[0]) is False

    p_bad = pc.test_paper("Partial text")
    p_bad["extraction"] = {
        "producer": {"name": "bibr", "version": "0.9.3"},
        "qualification": {"status": "abstained"},
        "diagnostics": {"incomplete": True},
        "warnings": [{"code": "FRONT_MATTER_ABSTAINED", "message": "Could not parse front matter"}],
    }
    q_bad = extraction_quality(p_bad)
    assert q_bad["producer"].iloc[0] == "bibr"
    assert bool(q_bad["abstained"].iloc[0]) is True
    assert bool(q_bad["incomplete"].iloc[0]) is True
    assert int(q_bad["n_warnings"].iloc[0]) == 1
    assert "FRONT_MATTER_ABSTAINED" in str(q_bad["warnings"].iloc[0])

    pl = pc.PaperList([p_ok, p_bad])
    q_pl = extraction_quality(pl)
    assert len(q_pl) == 2
    assert [bool(x) for x in q_pl["abstained"].tolist()] == [False, True]


def test_citations_format_alias_page_range_date_clamping_and_editors_fallback(
    tmp_path: Path,
) -> None:
    # expand_page_range with empty end prefix ("S1267", "89") -> ("S1267", "S1289")
    assert expand_page_range("S1267", "89") == ("S1267", "S1289")
    assert expand_page_range("1267", "89") == ("1267", "1289")

    # _date_parts clamps month (1..12) and day (1..31)
    assert _date_parts("2020-15-99", 2020) == [2020]
    assert _date_parts("2020-05-40", 2020) == [2020, 5]
    assert _date_parts("2020-05-12", 2020) == [2020, 5, 12]

    # export_references format= alias + editors fallback from bib_match
    p = pc.Paper("cit_test")
    p["bib"] = pd.DataFrame(
        {
            "bib_id": [1],
            "bib_type": ["book_chapter"],
            "authors": ["Smith, J."],
            "editors": [None],
            "title": ["Chapter Title"],
            "container": ["Edited Book"],
            "year": [2021],
            "first_page": ["S1267"],
            "last_page": ["89"],
        }
    )
    p["bib_match"] = pd.DataFrame(
        {
            "bib_id": [1],
            "service": ["crossref"],
            "score": [0.99],
            "editors": [[{"family": "Lee", "given": "K."}]],
        }
    )
    bib = paper_to_bibtex(p, prefer="record")
    assert "editor = {Lee, K.}" in bib
    assert "pages = {S1267--S1289}" in bib

    csl_path = tmp_path / "refs.out"
    txt = export_references(p, format="csl-json", path=csl_path, prefer="record")
    parsed = json.loads(txt)
    assert len(parsed) == 1
    assert parsed[0]["page"] == "S1267-S1289"
    assert csl_path.is_file()


def test_non_ref_text_rows_and_one_sided_exclude_reference_section_and_kind() -> None:
    p = pc.test_paper(
        [
            "We tested the difference between groups, t(20) = 2.09, p = .049.",
            "Smith, J. (2020). Why one-tailed directional tests improve power.",
        ]
    )
    p["section"] = pd.DataFrame(
        {
            "section_id": [1, 2],
            "header": ["Results", "References"],
            "level": [1, 1],
            "parent_section_id": [pd.NA, pd.NA],
            "section_type": ["results", "references"],
        }
    )
    p["text"]["section_id"] = [1, 2]
    assert len(_non_ref_text_rows(p)) == 1
    assert bool(_paper_says_one_sided(p).iloc[0]) is False

    # Moving the one-sided statement into body DOES count
    p["text"].loc[0, "text"] = "All tests were one-sided."
    assert bool(_paper_says_one_sided(p).iloc[0]) is True

    # v13 text.kind == "reference" excluded even without section_type
    p2 = pc.test_paper(
        [
            "We tested the difference between groups.",
            "Doe, A. (2021). One-sided hypothesis testing.",
        ]
    )
    p2["text"]["kind"] = ["body", "reference"]
    assert len(_non_ref_text_rows(p2)) == 1
    assert bool(_paper_says_one_sided(p2).iloc[0]) is False


def test_match_reported_prefers_paper_stat_over_eq() -> None:
    p = pc.Paper("stat_pref")
    p["text"] = pd.DataFrame({"text_id": [1], "text": ["No inline text stats here."]})
    p["eq"] = pd.DataFrame(
        {
            "eq_id": [1],
            "text_id": [1],
            "grp_id": [1],
            "lhs": ["t"],
            "df": ["(10)"],
            "comp": ["="],
            "rhs": ["1.11"],
            "verbatim": ["t(10) = 1.11"],
        }
    )
    p["stat"] = pd.DataFrame(
        {
            "stat_id": [1],
            "text_id": [1],
            "grp_id": [1],
            "lhs": ["t"],
            "df": ["(20)"],
            "comp": ["="],
            "rhs": ["2.50"],
            "verbatim": ["t(20) = 2.50"],
        }
    )
    out = pd.DataFrame(
        {
            "file": ["a.txt"],
            "stat_name": ["t"],
            "value": [2.50],
            "raw_value": ["2.50"],
            "df": [20.0],
        }
    )
    res = match_reported_output(p, out)
    assert len(res) == 1
    assert "t=2.5 df=20" in str(res["reported"].iloc[0])

    # Falls back to eq when stat is empty
    p["stat"] = p["stat"].iloc[0:0]
    res_eq = match_reported_output(p, out)
    assert len(res_eq) == 1
    assert "t=1.11 df=10" in str(res_eq["reported"].iloc[0])


def test_table_split_header_respects_header_rows() -> None:
    content = [
        ["Variable", "Study 1", "Study 1", "Study 2", "Study 2"],
        ["Variable", "b", "p", "b", "p"],
        ["Age", "0.42", ".013", "0.18", ".240"],
    ]
    split = _table_split_header(content, header_rows=2)
    assert split["header"] == [
        "Variable",
        "Study 1 / b",
        "Study 1 / p",
        "Study 2 / b",
        "Study 2 / p",
    ]
    assert split["data"] == [["Age", "0.42", ".013", "0.18", ".240"]]
