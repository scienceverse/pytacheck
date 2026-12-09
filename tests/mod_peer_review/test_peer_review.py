"""Port of tests/testthat/test-module-peer_review.R (metacheck 0.5.2)."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck.db.peer_review import crossref_peer_reviews
from metacheck.modules import peer_review as PR
from tests.httpmock import UPSTREAM_TESTS, replay

MOCKS = Path(__file__).resolve().parent / "mocks"


def fmt(name: str) -> Path:
    return UPSTREAM_TESTS / "fixtures" / "formats" / name


def _paper(text: list[str], pid: str, doi: str | None = None) -> pc.Paper:
    p = pc.test_paper(text)
    p.paper_id = pid
    info = p.info.copy()
    info["paper_id"] = pid
    if doi is not None:
        info["doi"] = pd.array([doi], dtype="string")
    p.info = info
    return p


def test_the_reviews_a_publishers_xml_prints() -> None:
    mo = pc.module_run(pc.read(fmt("jats_cases.xml")), "peer_review", lookup=False)
    assert mo.traffic_light == "info"
    t = mo.table
    assert t["review_type"].tolist() == ["referee_report", "author_response"]
    assert t["reviewer"].tolist()[0] == "Rita Reviewer"
    assert pd.isna(t["reviewer"].iloc[1])
    assert t["where"].tolist() == [
        "https://doi.org/10.1234/jtc.2026.001.r001",
        "in the article's XML",
    ]
    assert t["has_text"].all()
    rt = mo["review_text"]
    assert rt.loc[rt["review_id"] == 1, "text"].tolist() == ["The reviewer liked it."]
    st = mo.summary_table
    assert st["peer_review_open"].tolist() == [True]
    assert (st["review_n"].iloc[0], st["review_text_n"].iloc[0]) == (2, 2)
    # each review with its text is in a box that folds out
    report = [x for x in mo["report"] if isinstance(x, str)]
    assert sum("callout-note" in x for x in report) == 2
    assert any("We changed the analysis." in x for x in report)
    assert mo.summary_text.startswith(
        "The peer review of this article is public: we found 2 documents, 2 with their text"
    )


def test_the_report_has_a_row_per_address() -> None:
    # one document: its kind; several: counted by kind, in the order given
    assert PR._count(["referee_report"]) == "Reviewer report"
    assert (
        PR._count(["referee_report", "decision_letter", "referee_report", "history", "history"])
        == "2 reviewer reports, 1 decision letter, 2 peer review histories"
    )

    docs = pd.DataFrame(
        {
            "paper_id": "p",
            "review_id": [1, 2, 3, 4],
            "review_type": [
                "referee_report",
                "decision_letter",
                "author_response",
                "decision_letter",
            ],
            "stage": "pre-publication",
            "round": [1, 1, 2, 2],
            "date": ["2025-01-10", "2025-01-20", "2025-03-01", "2025-03-15"],
            "reviewer": ["Rita Reviewer", None, None, None],
            "title": None,
            "doi": None,
            "where": "https://www.webofscience.com/api/gateway/wos/peer-review/10.1234/X",
            "source": "crossref",
            "has_text": False,
        }
    )
    texts = pd.DataFrame({"paper_id": [], "review_id": [], "paragraph_id": [], "text": []})
    found = {
        "docs": docs,
        "texts": texts,
        "pubpeer": {"n": 2, "url": "https://pubpeer.com/publications/ABC"},
        "not_asked": [],
    }
    with mock.patch.object(PR, "_peer_review_of", return_value=found):
        mo = PR.peer_review(pc.test_paper(["This article was peer reviewed."]), lookup=False)
    assert len(mo["table"]) == 4
    assert mo["summary_text"] == (
        "The peer review of this article is public: we found 4 documents. "
        "PubPeer has 2 comments on it."
    )
    shown = next(x for x in mo["report"] if not isinstance(x, str)).data
    assert shown["Documents"].tolist() == [
        "1 reviewer report, 2 decision letters, 1 author response"
    ]
    assert shown["Round"].tolist() == ["1 to 2"]
    assert shown["Date"].tolist() == ["2025-01-10 to 2025-03-15"]
    rep = "\n".join(x for x in mo["report"] if isinstance(x, str))
    assert "These reviews are on Web of Science" in rep
    assert "pubpeer.com/publications/ABC" in rep


def test_a_link_to_the_peer_review_history() -> None:
    # Wiley: the XML links to the history, and a sentence gives the same link
    mo = pc.module_run(pc.read(fmt("wiley_cases.xml")), "peer_review", lookup=False)
    assert mo.table["review_type"].tolist() == ["history"]
    assert mo.table["where"].tolist() == ["https://publons.com/publon/10.1111/tst.10101"]
    assert not mo.table["has_text"].any()
    assert any(isinstance(x, str) and "Web of Science" in x for x in mo["report"])

    # a sentence that says where the reports are, in a paper without metadata
    p = pc.test_paper(
        [
            "The peer review reports for this article are available at https://example.org/reviews/12.",
            "We thank two reviewers for their comments.",
        ]
    )
    mo = pc.module_run(p, "peer_review", lookup=False)
    assert mo.table["where"].tolist() == ["https://example.org/reviews/12"]
    assert mo.table["source"].tolist() == ["text"]


def test_nothing_found() -> None:
    mo = pc.module_run(
        pc.test_paper(["This article was peer reviewed."]), "peer_review", lookup=False
    )
    assert mo.traffic_light == "na"
    assert mo.summary_table["peer_review_open"].tolist() == [False]
    assert len(mo.table) == 0
    # a paper list: a row per paper
    both = pc.read([fmt("jats_cases.xml"), fmt("wiley_cases.xml")])
    mo = pc.module_run(both, "peer_review", lookup=False)
    assert mo.summary_table["review_n"].tolist() == [2, 1]
    assert "2 of 2 papers have public peer review" in mo.summary_text


def test_crossref_peer_reviews_replayed() -> None:
    # testthat asks Crossref itself; here the synthetic recordings stand in
    with replay(MOCKS):
        cr = crossref_peer_reviews("10.1234/Test.0001")
        # the article's own record lists a review in capitals that the search did not find
        assert cr["doi"].tolist() == [
            "10.1234/test.0001.r1",
            "10.1234/test.0001.r1b",
            "10.1234/test.0001.d1",
            "10.1234/test.0001.r2",
        ]
        assert cr["review_type"].tolist() == [
            "referee_report",
            "referee_report",
            "decision_letter",
            "author_response",
        ]
        assert cr["reviewer"].iloc[0] == "Rita Reviewer"
        assert pd.isna(cr["reviewer"].iloc[1])  # "Anonymous"
        assert cr["round"].tolist() == [1, 1, 1, 2]
        assert crossref_peer_reviews("10.1234/nocrossref") is None
    assert len(crossref_peer_reviews(None)) == 0


@pytest.mark.network
def test_crossref_peer_reviews_online() -> None:
    cr = crossref_peer_reviews("10.7554/eLife.80984")
    if cr is None:
        pytest.skip("Crossref did not answer")
    assert {"decision_letter", "author_response"} <= set(cr["review_type"])
    assert cr["doi"].str.match(r"^10\.7554/elife\.80984\.sa").all()
    rs = crossref_peer_reviews("10.1098/rsob.210098")
    if rs is None:
        pytest.skip("Crossref did not answer")
    assert len(rs) >= 5
    assert rs["url"].str.contains("publons.com|webofscience.com").all()
    lower = crossref_peer_reviews("10.7554/elife.80984")
    if lower is None:
        pytest.skip("Crossref did not answer")
    assert lower["doi"].tolist() == cr["doi"].tolist()


def _pubpeer_stub(calls: list[int]):
    def stub(doi):
        calls.append(1)
        dois = doi if isinstance(doi, list) else [doi]
        second = [d.lower() == "10.1234/abc2" for d in dois]
        return pd.DataFrame(
            {
                "doi": dois,
                "total_comments": [3.0 if s else 0.0 for s in second],
                "url": [("https://pubpeer.com/publications/ABC2" if s else None) for s in second],
                "users": [("statcheck, A Person" if s else None) for s in second],
            }
        )

    return stub


def test_peer_review_asks_pubpeer_once_for_a_list_of_papers() -> None:
    calls: list[int] = []
    papers = [
        _paper(["This article was peer reviewed."], f"p{j}", f"10.1234/ABC{j}") for j in range(1, 6)
    ]
    papers[4] = _paper(["This article was peer reviewed."], "p5")
    with (
        mock.patch("metacheck.db.pubpeer.pubpeer_comments", _pubpeer_stub(calls)),
        mock.patch("metacheck.db.peer_review.crossref_peer_reviews", lambda *a: pd.DataFrame()),
        mock.patch("metacheck.db.peer_review._europepmc_peer_reviews", lambda *a: None),
    ):
        mo = pc.module_run(pc.PaperList(papers), "peer_review")
        assert len(calls) == 1
        # each paper gets its own answer; Statcheck's comment is not counted
        st = mo.summary_table
        assert st["pubpeer_comments"].tolist()[:4] == [0, 2, 0, 0]
        assert pd.isna(st["pubpeer_comments"].iloc[4])
        assert st["pubpeer_url"].iloc[1] == "https://pubpeer.com/publications/ABC2"
        assert st["pubpeer_url"].drop(index=1).isna().all()

        # one paper: one request, as before
        calls.clear()
        mo = pc.module_run(papers[1], "peer_review")
        assert len(calls) == 1
        assert mo.summary_table["pubpeer_comments"].tolist() == [2]


def test_peer_review_says_so_when_pubpeer_does_not_answer() -> None:
    p = _paper(["This article was peer reviewed."], "p1", "10.1234/abc1")
    with (
        mock.patch("metacheck.db.pubpeer.pubpeer_comments", lambda doi: None),
        mock.patch("metacheck.db.peer_review.crossref_peer_reviews", lambda *a: pd.DataFrame()),
        mock.patch("metacheck.db.peer_review._europepmc_peer_reviews", lambda *a: None),
    ):
        mo = pc.module_run(p, "peer_review")
    assert mo.traffic_light == "fail"
    assert "PubPeer" in mo.summary_text


def test_a_review_in_europe_pmcs_xml_is_not_listed_twice() -> None:
    # (E-4) Europe PMC gives a sub-article a <front> with its own <article-meta>
    p = pc.read(fmt("europepmc_cases.xml"))
    assert p["review"]["doi"].tolist() == [f"10.7554/elife.00001.sa{i}" for i in range(3)]
    cr = pd.DataFrame(
        {
            "article_doi": "10.7554/elife.00001",
            "doi": [f"10.7554/elife.00001.sa{i}" for i in range(3)],
            "review_type": ["editor_report", "decision_letter", "author_response"],
            "stage": "pre-publication",
            "round": 1,
            "date": "2023-01-13",
            "reviewer": None,
            "title": None,
            "url": None,
        }
    )
    with (
        mock.patch(
            "metacheck.db.pubpeer.pubpeer_comments",
            lambda doi: pd.DataFrame(
                {"doi": doi, "total_comments": 0.0, "url": None, "users": None}
            ),
        ),
        mock.patch("metacheck.db.peer_review.crossref_peer_reviews", lambda *a: cr),
        mock.patch("metacheck.db.peer_review._europepmc_peer_reviews", lambda *a: None),
    ):
        mo = pc.module_run(p, "peer_review")
    assert len(mo.table) == 3
    assert mo.table["source"].tolist() == ["xml, crossref"] * 3
    assert "we found 3 documents, 3 with their text" in mo.summary_text
