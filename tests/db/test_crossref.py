"""Port of metacheck tests/testthat/test-db-crossref.R (Crossref, DataCite, OpenAlex)."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pandas as pd
import pytest
import respx

import metacheck as pc
from metacheck.db import crossref as cr
from tests.db.parity_replay import paper_with_bib

LAKENS = (
    "Lakens, D., Mesquida, C., Rasti, S., & Ditroilo, M. (2024). The benefits of "
    "preregistration and Registered Reports. Evidence-Based Toxicology, 2(1)."
)
FAKE = "DeBruine, L. (2027) I haven't written this paper. Journal of Journals."


# add_bib_match -----------------------------------------------------------------


def test_add_bib_match_no_refs() -> None:
    paper = pc.test_paper("No refs")
    paper_bm = cr.add_bib_match(paper)
    assert len(paper_bm.bib) == 0
    assert paper_bm.get("bib_match") is None or len(paper_bm.bib_match) == 0


def test_add_bib_match_unmatched(apis) -> None:
    paper = paper_with_bib(
        {
            "bib_id": [1],
            "doi": [None],
            "title": ["Not a real paper"],
            "container": ["Journal of Journals"],
            "authors": ["Not A. Realname"],
        }
    )
    paper_bm = cr.add_bib_match(paper)
    assert paper_bm.bib["bib_id"].tolist() == [1]
    assert len(paper_bm.bib_match) == 0
    assert paper.get("bib_match") is None or len(paper.bib_match) == 0  # input untouched


def test_add_bib_match_invalid_doi(apis) -> None:
    paper = paper_with_bib(
        {
            "bib_id": [1],
            "doi": ["not.a.doi"],
            "title": ["Facial resemblance enhances trust"],
            "container": ["Proceedings of the Royal Society of London B"],
            "authors": ["Lisa DeBruine"],
        }
    )
    bm = cr.add_bib_match(paper).bib_match
    assert len(bm) == 1
    assert bm["doi"].tolist() == ["10.1098/rspb.2002.2034"]
    assert bm["score"].iat[0] >= 50


def test_add_bib_match_valid_doi(apis) -> None:
    paper = paper_with_bib(
        {
            "bib_id": [1],
            "doi": ["10.1098/rspb.2002.2034"],
            "title": ["Facial resemblance enhances trust"],
            "container": ["Proceedings of the Royal Society of London B"],
            "authors": ["Lisa DeBruine"],
        }
    )
    bm = cr.add_bib_match(paper).bib_match
    assert len(bm) == 1
    assert bm["doi"].tolist() == ["10.1098/rspb.2002.2034"]
    assert pd.isna(bm["score"].iat[0])
    assert list(bm.columns) == [
        "bib_id",
        "service",
        "service_id",
        "score",
        "bib_type",
        "doi",
        "title",
        "authors",
        "editors",
        "publisher",
        "year",
        "date",
        "container",
        "volume",
        "issue",
        "first_page",
        "last_page",
        "edition",
        "version",
        "url",
    ]
    assert bm["authors"].iat[0] == [{"given": "Lisa M.", "family": "DeBruine"}]


def _two_refs() -> dict[str, list]:
    return {
        "bib_id": [1, 2],
        "doi": [None, None],
        "title": ["Facial resemblance enhances trust", "Trustworthy but not Lustworthy"],
        "container": ["Proceedings of the Royal Society of London B"] * 2,
        "authors": [["Lisa DeBruine"], ["Lisa DeBruine"]],
    }


def test_add_bib_match_min_score(apis) -> None:
    paper = paper_with_bib(_two_refs())
    bm = cr.add_bib_match(paper, 0).bib_match
    assert bm["bib_id"].tolist() == [1, 2]
    assert bm["doi"].tolist() == ["10.1098/rspb.2002.2034", "10.1098/rspb.2004.3003"]
    assert bm["year"].tolist() == [2002, 2005]

    # set the threshold between the two papers
    min_score = bm["score"].mean()
    bm2 = cr.add_bib_match(paper, min_score).bib_match
    assert bm2["doi"].tolist() == ["10.1098/rspb.2002.2034"]


def test_add_bib_match_paperlist(apis) -> None:
    p1 = paper_with_bib(
        {
            "bib_id": [1, 2],
            "doi": [None, None],
            "title": ["Facial resemblance enhances trust", "Trustworthy but not Lustworthy"],
            "container": ["Proceedings of the Royal Society of London B"] * 2,
            "authors": ["Lisa DeBruine", "Lisa DeBruine"],
        },
        paper_id="p1",
    )
    p2 = paper_with_bib(
        {
            "bib_id": [1, 2],
            "doi": [None, None],
            "title": [
                "Trustworthy but not Lustworthy",
                "Equivalence Tests: A Practical Primer for t Tests, Correlations, and Meta-Analyses",
            ],
            "container": [
                "Proceedings of the Royal Society of London B",
                "Social Psychological and Personality Science",
            ],
            "authors": ["Lisa DeBruine", "Daniel Lakens"],
        },
        paper_id="p2",
    )
    out = cr.add_bib_match(pc.PaperList([p1, p2]), 0)
    assert isinstance(out, pc.PaperList)
    assert out[0].bib_match["doi"].tolist() == ["10.1098/rspb.2002.2034", "10.1098/rspb.2004.3003"]
    assert out[1].bib_match["doi"].tolist() == [
        "10.1098/rspb.2004.3003",
        "10.1177/1948550617697177",
    ]


def test_add_bib_match_demo_reproduces_bundled_bib_match(apis, demo) -> None:
    bm = cr.add_bib_match(demo).bib_match
    expected = demo.bib_match
    assert bm["doi"].tolist() == expected["doi"].tolist()
    assert bm["title"].tolist() == expected["title"].tolist()
    assert bm["authors"].tolist() == expected["authors"].tolist()


def test_add_bib_match_network_warning() -> None:
    paper = paper_with_bib(_two_refs())
    with respx.mock() as router:
        router.route().mock(return_value=httpx.Response(503))
        cr_online = cr._utils.online
        cr._utils.online = lambda *_a, **_k: True  # type: ignore[assignment]
        try:
            with pytest.warns(UserWarning, match="2 of 2 reference lookups did not complete"):
                out = cr.add_bib_match(paper)
        finally:
            cr._utils.online = cr_online  # type: ignore[assignment]
    assert len(out.bib_match) == 0


# crossref_query ----------------------------------------------------------------


def test_crossref_query_psychsci_rows(apis, psychsci_papers) -> None:
    ref = psychsci_papers[0].bib.iloc[5:7]
    obs = cr.crossref_query(ref, min_score=50)
    assert obs["title"].tolist()[0] is pd.NA or pd.isna(obs["title"].iat[0])
    assert (
        obs["title"].iat[1] == "Action mirroring and action understanding: an alternative account"
    )


def test_crossref_query(apis) -> None:
    obs = cr.crossref_query(LAKENS, min_score=50)
    assert obs["DOI"].tolist() == ["10.1080/2833373x.2024.2376046"]
    assert set(obs.columns) == {
        "ref",
        "DOI",
        "score",
        "type",
        "title",
        "author",
        "publisher",
        "container-title",
        "volume",
        "issue",
        "URL",
        "year",
    }

    obs = cr.crossref_query(FAKE, min_score=50)
    assert pd.isna(obs["DOI"].iat[0])
    assert obs["ref"].tolist() == [FAKE]

    assert set(cr.crossref_query(LAKENS, select=["DOI"]).columns) == {"ref", "DOI"}
    assert set(cr.crossref_query(LAKENS, select=["score", "title"]).columns) == {
        "ref",
        "score",
        "title",
    }

    ref = pd.DataFrame(
        {
            "authors": ["Lakens, D., Mesquida, C., Rasti, S., & Ditroilo, M."],
            "title": ["The benefits of preregistration and Registered Reports"],
            "container": ["Evidence-Based Toxicology"],
            "year": [2024],
        }
    )
    obs = cr.crossref_query(ref, select=["score", "title"])
    assert obs["title"].tolist() == ["The benefits of preregistration and Registered Reports"]

    # vectorised
    obs = cr.crossref_query([LAKENS, FAKE])
    assert obs["DOI"].tolist()[0] == "10.1080/2833373x.2024.2376046"
    assert pd.isna(obs["DOI"].iat[1])

    # encoded ( and )
    ref = (
        "Levi DM, Klein SA, Aitsebaomo AP, Mon-Williams M, Tresilian JR, Strang NC, Kochhar P, "
        "Wann JP (1985. 1998).\n\u201cImproving vision: Neural compensation for optical defocus.\u201d "
        "_Proceedings of the Royal Society B:\nBiological Sciences_, *25*, 71-77. "
        "doi:10.1016/0042-6989(85)90207\n<https://doi.org/10.1016/0042-6989(85)90207>."
    )
    assert cr.crossref_query(ref)["DOI"].tolist() == ["10.1098/rspb.1998.0266"]


def test_crossref_query_empty_and_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cr.crossref_query([]).shape == (0, 0)
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: False)
    obs = cr.crossref_query(["a", "b"])
    assert obs["error"].tolist() == ["offline", "offline"]
    assert list(obs.columns) == ["ref", "DOI", "error"]
    assert obs["ref"].tolist() == ["a", "b"]
    # a reference table gives one row per reference (metacheck 0.5.2: M-1)
    tab = cr.crossref_query(pd.DataFrame({"title": ["T1", "T2"], "authors": ["A1", "A2"]}))
    assert list(tab.columns) == ["DOI", "error"]
    assert tab["error"].tolist() == ["offline", "offline"]


def test_add_bib_match_offline_with_references_without_doi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # metacheck 0.5.2 (M-1): two or more references without a DOI stopped add_bib_match()
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: False)
    paper = pc.demopaper()
    bib = paper.bib.copy()
    bib["doi"] = pd.Series([None] * len(bib), dtype="string")
    paper.bib = bib
    obs = cr.crossref_query(paper.bib)
    assert len(obs) == len(paper.bib)
    with pytest.warns(UserWarning, match="5 of 5 reference lookups did not complete"):
        out = cr.add_bib_match(paper)
    # earlier matches are kept when nothing could be looked up
    assert out["bib_match"]["doi"].tolist() == paper.bib_match["doi"].tolist()
    assert out.bib_match.attrs["failed_bib_ids"] == paper.bib["bib_id"].tolist()
    paper.bib_match = None
    with pytest.warns(UserWarning, match="5 of 5 reference lookups did not complete"):
        out = cr.add_bib_match(paper)
    assert len(out["bib_match"]) == 0
    assert out.bib_match.attrs == {"failed_bib_ids": paper.bib["bib_id"].tolist()}


def test_add_bib_match_counts_refused_lookups_as_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    # metacheck 0.6.2.30 (#541): HTTP 429 is no answer, and the references are named
    answers = pd.DataFrame(
        {
            "DOI": ["10.1098/ok", "10.1098/refused", "10.1098/none"],
            "title": ["T", None, None],
            "error": [None, "HTTP 429", "HTTP 404"],
        }
    ).set_index("DOI", drop=False)
    monkeypatch.setattr(
        cr, "crossref_doi", lambda doi, **_k: answers.loc[list(doi)].reset_index(drop=True)
    )
    bib = pd.DataFrame(
        {
            "bib_id": [1, 2, 3],
            "doi": answers["DOI"].tolist(),
            "title": "T",
            "container": "J",
            "authors": "Smith, A",
        }
    )
    mixed = pc.test_paper("P_mixed")
    mixed.bib = bib
    refused = pc.test_paper("P_refused")
    refused.paper_id = "refused"
    refused.bib = bib.iloc[[1]].reset_index(drop=True)

    # one paper: HTTP 404 is an answer, HTTP 429 is not
    with pytest.warns(UserWarning, match="1 of 3 reference lookups did not complete"):
        out = cr.add_bib_match(mixed)
    assert out.bib_match.attrs["failed_bib_ids"] == [2]
    assert out.bib_match.attrs["looked_up"] is True

    # a list: each paper has its own
    with pytest.warns(UserWarning, match="2 of 4 reference lookups did not complete"):
        both = cr.add_bib_match(pc.PaperList([mixed, refused]))
    assert both[0].bib_match.attrs["failed_bib_ids"] == [2]
    assert both[1].bib_match.attrs["failed_bib_ids"] == [2]
    assert "looked_up" not in both[1].bib_match.attrs


def test_crossref_query_leaves_missing_fields_out_of_the_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # metacheck 0.5.2 (M-2): the text "NA" was sent as a missing title or journal
    seen: list[str] = []

    def fake_batch(urls, **kwargs):
        seen.extend(urls)
        return [None] * len(urls)

    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr("metacheck.http.batch_query", fake_batch)
    ref = pd.DataFrame(
        {
            "title": ["Faux: Simulation for Factorial Designs", None],
            "authors": ["Debruine, Lisa", "Smith, F"],
            "container": [None, "Journal of Journals"],
        }
    )
    obs = cr.crossref_query(ref)
    assert not any(re.search(r"=NA(&|$)", u) for u in seen)
    assert "query.container-title" not in seen[0]
    assert "query.title" not in seen[1]
    assert "query.author=Debruine%2C%20Lisa" in seen[0]
    assert "query.container-title=Journal%20of%20Journals" in seen[1]
    assert len(obs) == 2


def test_a_doi_given_twice_is_requested_once(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []

    def fake_batch(urls, **kwargs):
        asked.append(list(urls))
        return [None] * len(urls)

    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr("metacheck.http.batch_query", fake_batch)
    out = cr.crossref_doi(["10.1234/a", "10.1234/b", "10.1234/a"])
    assert len(asked[-1]) == 2
    assert len(out) == 3
    cr.datacite_doi(["10.1234/a", "10.1234/a"])
    assert len(asked[-1]) == 1


def test_crossref_query_throttled(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake_batch(urls, **kwargs):
        seen.update(kwargs)
        return [None] * len(urls)

    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr("metacheck.http.batch_query", fake_batch)
    obs = cr.crossref_query("x")
    assert seen["throttle_capacity"] == 3
    assert obs["error"].tolist() == ["request failed"]
    cr.crossref_doi("10.1234/x")
    assert seen["throttle_capacity"] == 10


# crossref_doi ------------------------------------------------------------------


def test_crossref_doi(apis, psychsci_papers) -> None:
    cr1 = cr.crossref_doi("10.1177/fake")
    assert cr1["DOI"].tolist() == ["10.1177/fake"]
    assert cr1["error"].tolist() == ["Not Found"]
    assert "author" not in cr1.columns

    cr1 = cr.crossref_doi("10.1177/0956797614520714")
    assert cr1["title"].tolist() == [
        "Retracted: Evil Genius? How Dishonesty Can Lead to Greater Creativity"
    ]

    dois = pc.paper_table(psychsci_papers, "info")["doi"].tolist()[:2]
    cr2 = cr.crossref_doi(dois, ["DOI", "title"])
    assert cr2["DOI"].tolist() == dois
    assert set(cr2.columns) == {"DOI", "title"}

    cr3 = cr.crossref_doi(psychsci_papers[0], ["DOI", "title"])
    assert cr3["DOI"].tolist() == dois[:1]

    cr4 = cr.crossref_doi(psychsci_papers[0:2], ["DOI", "title"])
    assert cr4["DOI"].tolist() == dois


def test_crossref_doi_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cr.crossref_doi([]).shape == (0, 0)
    na = cr.crossref_doi([None, None])
    assert list(na.columns) == ["DOI"] and len(na) == 2
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: False)
    off = cr.crossref_doi(["10.1234/a", "bad"])
    assert off["error"].tolist() == ["offline", "offline"]


def test_crossref_doi_status_not_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    with respx.mock() as router:
        router.route().mock(return_value=httpx.Response(200, json={"status": "failed", "body": {}}))
        out = cr.crossref_doi("10.1234/abc")
    assert out["error"].tolist() == ["unknown"]


def test_crossref_doi_asks_the_production_api(monkeypatch: pytest.MonkeyPatch) -> None:
    # metacheck #446: not the experimental api.labs.crossref.org mirror
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    with respx.mock() as router:
        route = router.route().mock(
            return_value=httpx.Response(200, json={"status": "ok", "message": {"DOI": "10.1234/a"}})
        )
        cr.crossref_doi("10.1234/a")
    url = str(route.calls[0].request.url)
    assert url.startswith("https://api.crossref.org/works/10.1234%2Fa?mailto=")


# DataCite ----------------------------------------------------------------------


def test_datacite_doi(apis) -> None:
    for doi in (None, []):
        info = cr.datacite_doi(doi)
        assert len(info) == 0
        assert list(info.columns) == ["service", "title", "authors", "doi"]

    info = cr.datacite_doi("10.5281/zenodo.2669586")
    assert len(info) == 1
    assert info["service"].tolist() == ["datacite"]
    assert info["title"].tolist() == ["faux: Simulation for Factorial Designs"]
    assert info["authors"].iat[0] == [{"given": "Lisa", "family": "DeBruine"}]

    info = cr.datacite_doi([None])
    assert len(info) == 1
    assert info["service"].tolist() == ["datacite"]
    assert pd.isna(info["title"].iat[0])

    info = cr.datacite_doi(["10.5281/zenodo.2669586", "10.5281/zenodo.3564348"])
    assert info["title"].tolist() == [
        "faux: Simulation for Factorial Designs",
        "Data Skills for Reproducible Science",
    ]


def test_datacite_doi_reads_the_title_fields() -> None:
    # metacheck takes unlist(x)[[1]], the first field: the title's language
    # ("en") and the container's type ("Series") in the synthetic record dc2
    from tests.db.review_helpers import call_mock

    info = call_mock("metacheck.db.crossref.datacite_doi", ["10.9999/dc1", "10.9999/dc2"])
    assert info["title"].isna().iat[0] and info["title"].iat[1] == "T2"
    assert info["container"].isna().iat[0] and info["container"].iat[1] == "S"
    assert cr._datacite_title([{"title": "Main"}, {"title": "Sub", "titleType": "Subtitle"}]) == (
        "Main"
    )
    assert cr._datacite_title({"type": "DataRepository", "identifier": "x"}) is None
    assert cr._datacite_title([]) is None


def test_datacite_doi_not_found_gets_an_na_row(apis) -> None:
    # U12: R returns NULL for the whole call when one DOI is unknown
    out = cr.datacite_doi(["10.5281/zenodo.2669586", "10.9999/none"])
    assert len(out) == 2
    assert out["doi"].iloc[0] == "10.5281/zenodo.2669586"
    assert out.iloc[1][["doi", "title"]].isna().all()


# OpenAlex ----------------------------------------------------------------------


def test_openalex_doi(apis, psychsci_papers) -> None:
    # U12: one entry per DOI (R returns just the unknown DOI's error)
    oa = cr.openalex_doi("10.1177/fake")
    assert oa == [{"DOI": "10.1177/fake", "error": "not found"}]
    oa = cr.openalex_doi(["10.1177/fake", "10.1177/0956797614520714"])
    assert oa[0] == {"DOI": "10.1177/fake", "error": "not found"}
    assert oa[1]["is_retracted"] is True
    # U13: select is applied
    oa = cr.openalex_doi("10.1177/0956797614520714", select=["title", "abstract"])
    assert list(oa[0]) == ["title", "abstract"]

    oa = cr.openalex_doi("bad.form")
    assert oa[0] == {"DOI": "bad.form", "error": "malformed"}

    oa = cr.openalex_doi("10.1177/0956797614520714")
    assert oa[0]["is_retracted"] is True
    assert oa[0]["abstract"].startswith(
        "We propose that dishonest and creative behavior have something in common"
    )
    assert oa[0]["abstract"].endswith("(Experiment 4) and moderation (Experiment 5).")

    oa = cr.openalex_doi("https://doi.org/10.1177/0956797613520608")
    assert oa[0]["id"] == "https://openalex.org/W2134722098"

    oa = cr.openalex_doi(["10.1177/0956797613520608", "10.1177/0956797614522816"])
    assert [o["id"] for o in oa] == [
        "https://openalex.org/W2134722098",
        "https://openalex.org/W2103593746",
    ]

    assert cr.openalex_doi(psychsci_papers[0])[0]["id"] == "https://openalex.org/W2134722098"
    oa = cr.openalex_doi(psychsci_papers[0:2])
    assert [o["id"] for o in oa] == [
        "https://openalex.org/W2134722098",
        "https://openalex.org/W2103593746",
    ]

    oa = cr.openalex_doi("10.1177/0956797614520714", select="is_retracted")
    assert oa[0]["is_retracted"] is True


def test_openalex_doi_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cr.openalex_doi([]) == []
    assert cr.openalex_doi([None]) == {"DOI": None}
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: False)
    assert cr.openalex_doi("10.1234/x") == {"DOI": "10.1234/x", "error": "offline"}


def test_openalex_add_abstract() -> None:
    info = {"id": "W1", "abstract_inverted_index": {"world": [1, 3], "Hello": [0], "big": [2]}}
    assert cr._openalex_add_abstract(info)["abstract"] == "Hello world big world"
    assert "abstract" not in info  # not modified in place
    assert cr._openalex_add_abstract({"id": "W2"}) == {"id": "W2"}


def test_openalex_query(apis) -> None:
    b = cr.openalex_query("Sample Size Justification", "Collabra Psychology", "Lakens, D")
    assert len(b) == 1
    assert b["display_name"].tolist() == ["Sample Size Justification"]
    assert b["doi"].tolist() == ["https://doi.org/10.1525/collabra.33267"]

    assert cr.openalex_query("Sample Size Justification") is None
    loose = cr.openalex_query("Sample Size Justification", strict=False)
    assert len(loose) == 1


def test_openalex_query_ranks_relevance_as_numbers(monkeypatch) -> None:
    # U13: R sorted relevance_score as text, so "9.5" came before "10.2"
    def work(wid: str, score: float) -> dict:
        return {
            "id": wid,
            "relevance_score": score,
            "display_name": "Same title",
            "primary_location": {"source": {"display_name": f"J{wid}"}},
            "authorships": [],
        }

    body = {"results": [work("W1", 9.5), work("W2", 10.2), work("W3", 100.0)]}
    with respx.mock() as router:
        router.route(host="api.openalex.org").mock(return_value=httpx.Response(200, json=body))
        best = cr.openalex_query("Same title", "Elsewhere", strict=False)
    assert best["id"].tolist() == ["W3"]


def test_crossref_doi_connection_failure_is_a_network_error(monkeypatch) -> None:
    # U13: R's dead inherits(resp, "error") branch gave "`resp` must be an HTTP
    # response object", which add_bib_match() never counted as a network error
    monkeypatch.setattr(cr._utils, "online", lambda url: True)
    with respx.mock() as router:
        router.route(host="api.crossref.org").mock(side_effect=httpx.ConnectError("down"))
        out = cr.crossref_doi("10.1098/rspb.2002.2034")
        paper = paper_with_bib(
            {
                "bib_id": [1],
                "doi": ["10.1098/rspb.2002.2034"],
                "title": ["Facial resemblance enhances trust"],
                "container": ["Proc R Soc B"],
                "authors": ["Lisa DeBruine"],
            }
        )
        with pytest.warns(UserWarning, match="1 of 1 reference lookups did not complete"):
            cr.add_bib_match(paper)
    assert out["DOI"].tolist() == ["10.1098/rspb.2002.2034"]
    assert out["error"].tolist() == ["connection error"]


def test_openalex_query_colon_retry() -> None:
    urls = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        if "Main%20title%20only" in str(request.url) and "subtitle" not in str(request.url):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "W1",
                            "relevance_score": 5.5,
                            "display_name": "Main title only",
                            "primary_location": {"source": {"display_name": "J"}},
                            "authorships": [{"raw_author_name": "A B"}],
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"results": []})

    with respx.mock() as router:
        router.route(host="api.openalex.org").mock(side_effect=handler)
        out = cr.openalex_query("Main title only: a subtitle", "J")
    assert len(urls) == 2
    assert out["authors"].tolist() == ["A B"]
    assert out["relevance_score"].tolist() == ["5.5"]


# .bibtype_convert / parsers ------------------------------------------------------


def test_bibtype_convert() -> None:
    types = ["book-part", "journal-article", "monograph", None, "unmatched-type"]
    assert cr._bibtype_convert(types) == ["inbook", "article", "book", None, "unmatched-type"]
    assert cr._bibtype_convert(None) is None
    assert cr._bibtype_convert("dataset") == "misc"


def test_crossref_parse_item_authors_and_year() -> None:
    item = {
        "DOI": "10.1/x",
        "title": ["T1", "T2"],
        "journal-issue": {"published-print": {"date-parts": [[1999]]}},
        "published": {"date-parts": [[2001]]},
        "author": [{"family": "Solo"}, {"given": "A.", "family": "B", "ORCID": "o"}, {"name": "X"}],
    }
    row = cr._crossref_parse_item(item)
    assert list(row.columns) == ["DOI", "title", "year", "author"]
    assert row["title"].iat[0] == "T1"
    assert row["year"].iat[0] == 1999
    assert row["author"].iat[0] == [
        {"given": None, "family": "Solo", "ORCID": None},
        {"given": "A.", "family": "B", "ORCID": "o"},
        {"given": None, "family": None, "ORCID": None},
    ]
    # U13/U12: a JSON null is dropped; a list of values, or of people, is one value
    # joined with "; " (metacheck 0.4.3.x)
    row = cr._crossref_parse_item(
        {"DOI": "x", "volume": None, "ISSN": ["1", "2"], "editor": [{"given": "E", "family": "F"}]},
        select=["DOI", "volume", "ISSN", "editor"],
    )
    assert list(row.columns) == ["DOI", "ISSN", "editor"]
    assert row["ISSN"].iat[0] == "1; 2"
    assert row["editor"].iat[0] == "E; F"


def test_crossref_query_offline_data_frame_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """U13: one row per reference (R spread a table's references over one row until 0.5.2)."""
    from metacheck.db import _utils

    monkeypatch.setattr(_utils, "online", lambda *a, **k: False)
    refs = pd.DataFrame(
        {"title": ["T1", "T2"], "author": ["A", None], "journal": ["J", "K"], "booktitle": "B"}
    )
    out = cr.crossref_query(refs)
    assert list(out.columns) == ["DOI", "error"]
    assert out["DOI"].isna().all() and out["error"].tolist() == ["offline", "offline"]
    assert cr.crossref_query(refs.iloc[0:0]).shape == (0, 0)
    # text references keep one row each
    text = cr.crossref_query(["ref one", "ref two"])
    assert text["ref"].tolist() == ["ref one", "ref two"]


# Multi-DOI batching, concurrent add_bib_match, and opt-in DOI cache -------------


def test_crossref_doi_batches_and_falls_back_on_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if request.url.path == "/works" and "filter" in request.url.params:
            flt = request.url.params["filter"]
            dois = [tok[4:] for tok in flt.split(",") if tok.startswith("doi:")]
            items = [
                {
                    "DOI": d,
                    "title": [f"Title {d}"],
                    "published": {"date-parts": [[2024]]},
                    "author": [{"given": "Ada", "family": "Lovelace"}],
                }
                for d in dois
                if d != "10.1000/missing"
            ]
            return httpx.Response(200, json={"status": "ok", "message": {"items": items}})
        if request.url.path.startswith("/works/"):
            return httpx.Response(404, text="Resource not found.")
        return httpx.Response(500)

    dois = [
        "10.1000/a",
        "10.1000/b",
        "10.1000/missing",
        "10.1000/a",
        "10.1000/c",
        "10.1000/d",
    ]
    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        out = cr.crossref_doi(dois, select=["DOI", "title", "year", "author"])

    # 1 multi-DOI filter request (omits select= when "year" is requested so
    # journal-issue is preserved without Crossref 400 validation errors) + 1 fallback
    assert len(seen_urls) == 2
    assert "filter=" in seen_urls[0]
    assert "select=" not in seen_urls[0]
    assert "/works/10.1000%2Fmissing" in seen_urls[1]
    assert out["DOI"].tolist() == dois
    assert [None if pd.isna(v) else v for v in out["title"].tolist()] == [
        "Title 10.1000/a",
        "Title 10.1000/b",
        None,
        "Title 10.1000/a",
        "Title 10.1000/c",
        "Title 10.1000/d",
    ]
    assert out["year"].iloc[0] == 2024
    assert out["error"].iloc[2] == "HTTP 404"

    # Explicit non-year selectable columns still send valid select= (>= 5 unique DOIs)
    seen_urls.clear()
    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        out_narrow = cr.crossref_doi(
            ["10.1000/a", "10.1000/b", "10.1000/c", "10.1000/d", "10.1000/e"],
            select=["DOI", "title", "author"],
        )
    assert len(seen_urls) == 1
    assert (
        "select=DOI%2Ctitle%2Cauthor" in seen_urls[0] or "select=DOI,title,author" in seen_urls[0]
    )
    assert "journal-issue" not in seen_urls[0]
    assert out_narrow["title"].tolist() == [
        "Title 10.1000/a",
        "Title 10.1000/b",
        "Title 10.1000/c",
        "Title 10.1000/d",
        "Title 10.1000/e",
    ]


def test_crossref_doi_batch_short_circuits_fallback_on_total_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_batch(urls, **kwargs):
        calls.append(list(urls))
        return [None] * len(urls)

    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr("metacheck.http.batch_query", fake_batch)
    out = cr.crossref_doi(["10.1000/a", "10.1000/b", "10.1000/c", "10.1000/d", "10.1000/e"])
    # Only the single multi-DOI batch call should have been attempted (no N fallback requests)
    assert len(calls) == 1
    assert out["error"].tolist() == ["connection error"] * 5


def test_openalex_doi_batches_and_falls_back_on_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/works" and "filter" in request.url.params:
            raw = request.url.params["filter"].split("doi:", 1)[1]
            dois = [d.removeprefix("https://doi.org/") for d in raw.split("|")]
            results = [
                {
                    "id": f"https://openalex.org/W{i}",
                    "doi": f"https://doi.org/{d}",
                    "title": f"OA {d}",
                    "is_retracted": False,
                }
                for i, d in enumerate(dois)
                if d != "10.1000/missing"
            ]
            return httpx.Response(200, json={"results": results})
        if request.url.path.startswith("/works/https://doi.org/"):
            return httpx.Response(404, json={"error": "Not found"})
        return httpx.Response(500)

    dois = ["10.1000/a", "10.1000/missing", "10.1000/b", "10.1000/c"]
    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        out = cr.openalex_doi(dois)

    assert len(seen_urls) == 2
    assert "filter=" in seen_urls[0]
    assert "10.1000%2Fmissing" in seen_urls[1]
    assert len(out) == 4
    assert [r.get("title") if isinstance(r, dict) else None for r in out] == [
        "OA 10.1000/a",
        None,
        "OA 10.1000/b",
        "OA 10.1000/c",
    ]


def test_datacite_doi_batches_and_falls_back_on_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/dois" and "ids" in request.url.params:
            dois = request.url.params["ids"].split(",")
            data = [
                {
                    "id": d,
                    "type": "dois",
                    "attributes": {
                        "doi": d,
                        "titles": [{"title": f"DC {d}"}],
                        "creators": [{"givenName": "A", "familyName": "B"}],
                        "publisher": "Zenodo",
                        "publicationYear": 2024,
                        "types": {"bibtex": "misc"},
                        "url": f"https://doi.org/{d}",
                    },
                }
                for d in dois
                if d != "10.1000/missing"
            ]
            return httpx.Response(200, json={"data": data})
        if request.url.path.startswith("/dois/"):
            return httpx.Response(404, json={"errors": [{"status": "404"}]})
        return httpx.Response(500)

    dois = ["10.1000/a", "10.1000/b", "10.1000/missing", "10.1000/c"]
    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        out = cr.datacite_doi(dois)

    assert len(seen_urls) == 2
    assert "ids=" in seen_urls[0]
    assert "/dois/10.1000/missing" in seen_urls[1]
    assert [None if pd.isna(v) else v for v in out["title"].tolist()] == [
        "DC 10.1000/a",
        "DC 10.1000/b",
        None,
        "DC 10.1000/c",
    ]


def test_add_bib_match_runs_doi_and_query_concurrently(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    barrier = threading.Barrier(2)
    paper = pc.test_paper("Hello world.")
    paper.bib = pd.DataFrame(
        {
            "paper_id": pd.Series(["p1", "p1"], dtype="string"),
            "bib_id": pd.Series([1, 2], dtype="Int64"),
            "doi": pd.Series(["10.1000/a", None], dtype="string"),
            "title": pd.Series(["Ref A", "Ref B"], dtype="string"),
            "authors": pd.Series(["Doe, J.", "Smith, A."], dtype="string"),
            "container": pd.Series(["Journal A", "Journal B"], dtype="string"),
            "year": pd.Series([2024, 2023], dtype="Int64"),
            "text": pd.Series(["Doe 2024", "Smith 2023"], dtype="string"),
        }
    )

    def fake_doi(dois, select=None, **kwargs):
        barrier.wait(timeout=5)
        return pd.DataFrame(
            {
                "DOI": pd.Series(list(dois), dtype="string"),
                "title": pd.Series(["Ref A"], dtype="string"),
            }
        )

    def fake_query(refs, **kwargs):
        barrier.wait(timeout=5)
        return pd.DataFrame(
            {
                "DOI": pd.Series(["10.1000/q"], dtype="string"),
                "title": pd.Series(["Ref B"], dtype="string"),
                "relevance_score": pd.Series(["90.0"], dtype="string"),
            }
        )

    monkeypatch.setattr(cr, "crossref_doi", fake_doi)
    monkeypatch.setattr(cr, "crossref_query", fake_query)
    out = cr.add_bib_match(paper)
    assert out.bib_match is not None
    assert len(out.bib_match) == 2


def test_doi_cache_opt_in_hits_ttl_and_clear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from metacheck.db import _cache as doi_cache
    from metacheck.utils import local_options

    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    now = [1_700_000_000.0]
    monkeypatch.setattr(doi_cache.time, "time", lambda: now[0])
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        doi = request.url.path.rsplit("/", 1)[-1].replace("%2F", "/")
        return httpx.Response(
            200,
            json={"status": "ok", "message": {"DOI": doi, "title": [f"Cached {doi}"]}},
        )

    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        # Off by default: two calls hit the network twice
        with local_options({"metacheck.doi_cache.dir": str(tmp_path)}):
            cr.crossref_doi("10.1000/x")
            cr.crossref_doi("10.1000/x")
            assert calls == 2

        # Opt-in cache: first call populates disk cache, second is a zero-network hit
        calls = 0
        with local_options({"metacheck.doi.cache": True, "metacheck.doi_cache.dir": str(tmp_path)}):
            r1 = cr.crossref_doi("10.1000/y", select=["DOI", "title"])
            r2 = cr.crossref_doi("10.1000/y", select=["DOI", "title"])
            assert calls == 1
            pd.testing.assert_frame_equal(r1, r2)

            # Expired TTL forces a refresh
            now[0] += 60.0
            with local_options({"metacheck.doi.cache_ttl": 10}):
                cr.crossref_doi("10.1000/y", select=["DOI", "title"])
            assert calls == 2

            # Clear removes both memory and on-disk entries
            doi_cache.doi_cache_clear()
            cr.crossref_doi("10.1000/y", select=["DOI", "title"])
            assert calls == 3


def test_openalex_batch_429_falls_back_to_free_single_lookups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck import http

    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/works" and "filter" in request.url.params:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "credits"})
        if request.url.path.startswith("/works/https://doi.org/"):
            doi = request.url.path.split("https://doi.org/", 1)[1].replace("%2F", "/")
            return httpx.Response(
                200, json={"doi": f"https://doi.org/{doi}", "title": f"Free {doi}"}
            )
        return httpx.Response(500)

    dois = ["10.1000/a", "10.1000/b", "10.1000/c"]
    with http.skip_on_api_limit(), respx.mock() as router:
        router.route().mock(side_effect=handler)
        out = cr.openalex_doi(dois)

    assert len(seen_urls) == 4
    assert "filter=" in seen_urls[0]
    assert [r["title"] for r in out] == ["Free 10.1000/a", "Free 10.1000/b", "Free 10.1000/c"]


def test_crossref_and_datacite_host_caps_and_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck import http

    assert http._HOST_SLOTS["api.crossref.org"] == 3
    assert http._HOST_SLOTS["api.datacite.org"] == 3

    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    seen_caps: list[float | None] = []
    orig_bq = http.batch_query

    def spy_bq(urls, *args, throttle_capacity=None, **kwargs):
        seen_caps.append(throttle_capacity)
        return [httpx.Response(200, json={"data": []}) for _ in urls]

    monkeypatch.setattr(http, "batch_query", spy_bq)
    cr.datacite_doi(["10.1000/a", "10.1000/b", "10.1000/c"])
    monkeypatch.setattr(http, "batch_query", orig_bq)
    assert seen_caps == [3, 3]


def test_datacite_query_missing_title_and_boolean_operators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.parse import unquote

    seen_urls: list[str] = []
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)

    def fake_batch(urls, **kwargs):
        seen_urls.extend(urls)
        return [
            httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=b'{"data":[{"id":"10.5281/x","attributes":{"titles":[],"publicationYear":2020,"creators":[]}}]}',
            )
        ]

    monkeypatch.setattr("metacheck.http.batch_query", fake_batch)
    dc = cr.datacite_query("To be or NOT to be")
    assert len(dc) == 1
    assert pd.isna(dc["title"].iloc[0])
    assert "NOT" not in unquote(seen_urls[0])


def test_datacite_query_empty_creators_and_malformed_hits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = (
        b'{"data":['
        b'  "not-an-object",'
        b'  {"id":"10.57647/j.jrs.2024.1401.07","attributes":{'
        b'    "titles":[{"title":"Example Study"}],'
        b'    "publicationYear":2024,'
        b'    "types":{"resourceTypeGeneral":"JournalArticle"},'
        b'    "creators":['
        b'      {"affiliation":[],"nameIdentifiers":[]},'
        b'      {"familyName":"Smith","givenName":"Ada"},'
        b'      {"name":"Open Science Consortium"}'
        b"    ]"
        b"  }}"
        b"]}"
    )
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "metacheck.http.batch_query",
        lambda urls, **kwargs: [
            httpx.Response(200, headers={"content-type": "application/json"}, content=payload)
        ],
    )
    dc = cr.datacite_query("Example Study")
    assert len(dc) == 1
    assert dc["doi"].iloc[0] == "10.57647/j.jrs.2024.1401.07"
    assert dc["authors"].iloc[0] == "; Smith, Ada; Open Science Consortium"


def test_doi_csl_null_date_parts_and_empty_author_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = (
        b'{"DOI":"10.5281/x","title":"T","issued":{"date-parts":[[null]]},'
        b'"author":[{"given":[],"family":[]},{"literal":"Org"}]}'
    )
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "metacheck.http.batch_query",
        lambda urls, **kwargs: [
            httpx.Response(
                200,
                headers={"content-type": "application/vnd.citationstyles.csl+json"},
                content=payload,
            )
        ],
    )
    res = cr.doi_csl("10.5281/x")
    assert res["title"].iloc[0] == "T"
    assert pd.isna(res["year"].iloc[0])
    auths = res["authors"].iloc[0]
    assert len(auths) == 2
    assert pd.isna(auths["family"].iloc[0])
    assert auths["family"].iloc[1] == "Org"


def test_doi_ra_matches_by_identifier_and_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = (
        b'[{"DOI":"10.1037/B","RA":"DataCite"},'
        b'{"DOI":"10.1037/GONE","status":"DOI does not exist"},'
        b'{"DOI":"10.1037/A","RA":"Crossref"}]'
    )
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)
    with respx.mock() as router:
        router.route(host="doi.org").mock(
            return_value=httpx.Response(
                200, headers={"content-type": "application/json"}, content=payload
            )
        )
        out = cr.doi_ra(["10.1037/a", "10.1037/omitted", "10.1037/gone", "10.1037/b"])
    assert [None if pd.isna(v) else v for v in out["ra"].tolist()] == [
        "Crossref",
        None,
        None,
        "DataCite",
    ]
    assert [None if pd.isna(v) else bool(v) for v in out["exists"].tolist()] == [
        True,
        None,
        False,
        True,
    ]

    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: False)
    off = cr.doi_ra(["10.1037/a", "10.1037/b"])
    assert len(off) == 2
    assert off["exists"].isna().all()


def test_crossref_query_parse_skips_null_score_sibling() -> None:
    items = [
        {"DOI": "10.1/bad", "title": ["Bad"], "score": [None]},
        {
            "DOI": "10.1/ok",
            "title": ["Good Paper"],
            "score": 95,
            "author": [{"given": "Ada", "family": "Lovelace"}],
        },
    ]
    out = cr._crossref_query_parse(items, select=["DOI", "title", "score", "author"], min_score=0)
    assert out["DOI"].tolist() == ["10.1/ok"]
    assert out["title"].tolist() == ["Good Paper"]


def test_crossref_doi_score_disables_batching(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_urls: list[str] = []
    monkeypatch.setattr(cr._utils, "online", lambda *_a, **_k: True)

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        doi = request.url.path.split("/works/", 1)[1].replace("%2F", "/")
        return httpx.Response(
            200, json={"status": "ok", "message": {"DOI": doi, "title": [f"T {doi}"], "score": 1.0}}
        )

    dois = [f"10.1000/d{i}" for i in range(6)]
    with respx.mock() as router:
        router.route(host="api.crossref.org").mock(side_effect=handler)
        out = cr.crossref_doi(dois, select=["DOI", "title", "score"])
    assert len(seen_urls) == 6
    assert all("filter=" not in u for u in seen_urls)
    assert out["DOI"].tolist() == dois
