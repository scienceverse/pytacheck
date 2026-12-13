"""The statements bibr extracts into ``info``: funding_check falls back to them (D84);
coi_check and ethics_check read them themselves, as metacheck 0.5 does."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.modules._statements import bibr_statements


def _paper(sentences: list[str], **statements: str) -> pc.Paper:
    paper = pc.test_paper(sentences)
    info = paper["info"].copy()
    for field, text in statements.items():
        info[field] = pd.array([text], dtype="string")
    paper["info"] = info
    return paper


@pytest.mark.parametrize(
    ("module", "field", "statement", "overinclusive"),
    [
        ("coi_check", "coi_statement", "The authors declare no conflict of interest.", False),
        ("coi_check", "coi_statement", "The authors declare no conflict of interest.", True),
        ("funding_check", "funding_statement", "Funded by the NSF under award 12345.", False),
        ("funding_check", "funding_statement", "Funded by the NSF under award 12345.", True),
    ],
)
def test_statement_only_in_bibr_is_found(
    module: str, field: str, statement: str, overinclusive: bool
) -> None:
    paper = _paper(["We ran a study."], **{field: statement})
    out = pc.module_run(paper, module, overinclusive=overinclusive)
    assert out.traffic_light == "green"
    assert out.table["text"].tolist() == [statement]


def test_the_expressions_come_first() -> None:
    paper = _paper(
        ["We have no known conflicts of interest.", "We report all studies."],
        coi_statement="We have no known conflicts of interest. We report all studies.",
    )
    out = pc.module_run(paper, "coi_check")
    assert out.table["text"].tolist() == ["We have no known conflicts of interest."]


def test_without_a_statement_nothing_changes() -> None:
    out = pc.module_run(pc.test_paper(["We ran a study."]), "funding_check")
    assert out.traffic_light == "red"


def test_ethics_statement_only_in_bibr() -> None:
    paper = _paper(
        ["We recruited 40 participants who gave informed consent."],
        ethics_statement="The study was approved by the local ethics board.",
    )
    out = pc.module_run(paper, "ethics_check")
    st = out.summary_table
    assert st["ethics_approved"].tolist() == [True]
    assert st["ethics_statements"].tolist() == [
        ["The study was approved by the local ethics board."]
    ]


def test_coi_declared_rows_follow_the_text_rows() -> None:
    # R: bind_rows(table, only_meta): the statements found in the text first, then the
    # declared statements of the papers the search found nothing in
    papers = pc.PaperList(
        [
            _paper(["We ran a study."], coi_statement="None declared."),
            pc.test_paper(["The authors declare no competing interests."]),
        ]
    )
    out = pc.module_run(papers, "coi_check")
    assert out.table["paper_id"].tolist() == [papers[1].paper_id, papers[0].paper_id]


def test_funding_declared_rows_follow_the_text_rows() -> None:
    # R: bind_rows(table, only_meta): text rows first, then declared statements of
    # papers the search found nothing in (matches coi_check)
    papers = pc.PaperList(
        [
            _paper(["We ran a study."], funding_statement="Funded by the NSF."),
            pc.test_paper(["This work was funded by the National Science Foundation."]),
        ]
    )
    out = pc.module_run(papers, "funding_check")
    assert out.table["paper_id"].tolist() == [papers[1].paper_id, papers[0].paper_id]


def test_funding_declared_statement_kept_with_declared_funders() -> None:
    # metacheck #819: .funding_declared_statement() includes info$funding_statement
    # when text search finds nothing, alongside any structured funders
    paper = _paper(["We ran a study."], funding_statement="Funded by the TRC, grant TRC-1.")
    paper["funding"] = pd.DataFrame(
        {"funder": ["Test Research Council"], "award_ids": [["TRC-1", "TRC-2"]]}
    )
    out = pc.module_run(paper, "funding_check")
    assert out.traffic_light == "green"
    assert out.table["text"].tolist() == ["Funded by the TRC, grant TRC-1."]
    assert out.summary_table["funding_source"].tolist() == ["metadata"]


def test_bibr_statements_collapses_whitespace() -> None:
    paper = _paper(["x"], funding_statement="Funded by\r\n the  NSF.")
    assert bibr_statements(paper, "funding_statement") == {paper.paper_id: "Funded by the NSF."}
    assert bibr_statements(paper, "coi_statement") == {}
    assert bibr_statements(pd.DataFrame({"text": ["x"]}), "coi_statement") == {}
