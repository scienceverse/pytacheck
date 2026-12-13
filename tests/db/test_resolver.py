"""Tests for the optional local ``bibr-resolver`` HTTP client and DB integration."""

from __future__ import annotations

import httpx
import pandas as pd
import pytest
import respx

from metacheck import Paper
from metacheck.db import _resolver, _utils
from metacheck.db.crossref import (
    add_bib_match,
    crossref_doi,
    crossref_query,
    openalex_doi,
    openalex_query,
)
from metacheck.db.doi import doi_lookup, doi_resolves
from metacheck.utils import local_options

_BASE = "http://resolver.local:8000"

_CAND_A = {
    "source": "crossref",
    "doi": "10.1038/nphys1170",
    "id": "10.1038/nphys1170",
    "title": "Measured measurement of quantum entanglement",
    "authors": [{"given": "Alice", "family": "Smith"}, {"given": "Bob", "family": "Jones"}],
    "editors": [],
    "year": 2009,
    "container": "Nature Physics",
    "volume": "5",
    "issue": "2",
    "first_page": "110",
    "last_page": "114",
    "type": "journal-article",
    "publisher": "Springer Nature",
    "url": "https://doi.org/10.1038/nphys1170",
    "date": "2009-02-01",
}

_CAND_B = {
    "source": "crossref",
    "doi": "10.1126/science.1234567",
    "id": "10.1126/science.1234567",
    "title": "Reproducibility in psychological science",
    "authors": [{"given": "Carol", "family": "Lee"}],
    "editors": [],
    "year": 2015,
    "container": "Science",
    "volume": "349",
    "issue": "6251",
    "first_page": "aac4716",
    "last_page": None,
    "type": "journal-article",
    "publisher": "AAAS",
    "url": "https://doi.org/10.1126/science.1234567",
    "date": "2015-08-28",
}


@pytest.fixture(autouse=True)
def _reset_caps() -> None:
    _resolver._reset_capabilities()


def test_resolver_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("METACHECK_RESOLVER_URL", raising=False)
    with local_options({"metacheck.resolver.url": None}):
        assert _resolver.resolver_url() is None
        assert _resolver.resolver_works(["10.1038/nphys1170"]) == {}
        assert _resolver.resolver_search([{"title": "anything"}]) is None


def test_resolver_works_batch_endpoint() -> None:
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(f"{_BASE}/works/batch").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": {
                        "10.1038/nphys1170": _CAND_A,
                        "10.1126/science.1234567": [_CAND_B],
                    }
                },
            )
        )
        with local_options({"metacheck.resolver.url": _BASE}):
            hits = _resolver.resolver_works(["10.1038/nphys1170", "10.1126/science.1234567"])
        assert route.call_count == 1
        assert set(hits) == {"10.1038/nphys1170", "10.1126/science.1234567"}
        assert hits["10.1038/nphys1170"]["title"] == _CAND_A["title"]
        assert hits["10.1126/science.1234567"]["year"] == 2015


def test_resolver_works_falls_back_on_404_and_caches_capability() -> None:
    with respx.mock(assert_all_called=True) as mock:
        batch_route = mock.post(f"{_BASE}/works/batch").mock(return_value=httpx.Response(404))
        r_a = mock.get(f"{_BASE}/works/10.1038/nphys1170").mock(
            return_value=httpx.Response(200, json=[_CAND_A])
        )
        r_b = mock.get(f"{_BASE}/works/10.1126/science.1234567").mock(
            return_value=httpx.Response(200, json=_CAND_B)
        )
        with local_options({"metacheck.resolver.url": _BASE}):
            hits1 = _resolver.resolver_works(["10.1038/nphys1170", "10.1126/science.1234567"])
            # Second call should NOT re-probe /works/batch
            hits2 = _resolver.resolver_works(["10.1038/nphys1170", "10.1126/science.1234567"])
        assert batch_route.call_count == 1
        assert r_a.call_count == 2
        assert r_b.call_count == 2
        assert set(hits1) == set(hits2) == {"10.1038/nphys1170", "10.1126/science.1234567"}


def test_crossref_doi_uses_resolver_even_when_public_offline_and_falls_back_on_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_utils, "online", lambda host: False)
    with respx.mock(assert_all_called=True) as mock:
        mock.post(f"{_BASE}/works/batch").mock(
            return_value=httpx.Response(200, json={"results": {"10.1038/nphys1170": _CAND_A}})
        )
        with local_options({"metacheck.resolver.url": _BASE}):
            df = crossref_doi(
                ["10.1038/nphys1170", "10.9999/missing"],
                select=("DOI", "title", "author", "container-title", "year", "page", "error"),
            )
    assert len(df) == 2
    assert df["DOI"].iloc[0] == "10.1038/nphys1170"
    assert df["title"].iloc[0] == _CAND_A["title"]
    assert int(df["year"].iloc[0]) == 2009
    assert df["page"].iloc[0] == "110-114"
    assert df["error"].iloc[1] == "offline"


def test_crossref_doi_with_abstract_bypasses_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_utils, "online", lambda host: True)
    with respx.mock(assert_all_called=True) as mock:
        cr_route = mock.get("https://api.crossref.org/works/10.1038%2Fnphys1170").mock(
            return_value=httpx.Response(
                200,
                json={
                    "status": "ok",
                    "message": {
                        "DOI": "10.1038/nphys1170",
                        "title": ["From Crossref"],
                        "abstract": "<p>Real abstract</p>",
                    },
                },
            )
        )
        with local_options({"metacheck.resolver.url": _BASE}):
            df = crossref_doi("10.1038/nphys1170", select=("DOI", "title", "abstract"))
    assert cr_route.call_count == 1
    assert df["abstract"].iloc[0] == "<p>Real abstract</p>"


def test_crossref_query_and_add_bib_match_with_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_utils, "online", lambda host: False)
    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"{_BASE}/works/10.1038/nphys1170?sources=crossref").mock(
            return_value=httpx.Response(200, json=[_CAND_A])
        )
        mock.post(f"{_BASE}/search").mock(return_value=httpx.Response(200, json=[_CAND_B]))
        bib = pd.DataFrame(
            {
                "bib_id": [1, 2],
                "doi": ["10.1038/nphys1170", None],
                "title": [
                    "Measured measurement of quantum entanglement",
                    "Reproducibility in psychological science",
                ],
                "authors": [
                    [{"given": "Alice", "family": "Smith"}],
                    [{"given": "Carol", "family": "Lee"}],
                ],
                "container": ["Nature Physics", "Science"],
                "year": [2009, 2015],
            }
        )
        paper = Paper(paper_id="p1", bib=bib)
        with local_options({"metacheck.resolver.url": _BASE}):
            matched = add_bib_match(paper, min_score=50)
    bm = matched.bib_match
    assert len(bm) == 2
    assert list(bm["doi"]) == ["10.1038/nphys1170", "10.1126/science.1234567"]
    assert list(bm["year"]) == [2009, 2015]


def test_crossref_query_degrades_gracefully_on_resolver_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_utils, "online", lambda host: True)
    with respx.mock(assert_all_called=True) as mock:
        mock.post(f"{_BASE}/search").mock(return_value=httpx.Response(503))
        cr_route = mock.get(url__startswith="https://api.crossref.org/works").mock(
            return_value=httpx.Response(
                200,
                json={
                    "status": "ok",
                    "message": {
                        "items": [
                            {
                                "DOI": "10.1126/science.1234567",
                                "score": 95.0,
                                "title": ["Reproducibility in psychological science"],
                                "type": "journal-article",
                            }
                        ]
                    },
                },
            )
        )
        with local_options({"metacheck.resolver.url": _BASE}):
            df = crossref_query(
                pd.DataFrame({"title": ["Reproducibility in psychological science"]}),
                min_score=50,
            )
    assert cr_route.call_count == 1
    assert df["DOI"].iloc[0] == "10.1126/science.1234567"


def test_doi_resolves_and_doi_lookup_use_resolver_with_fallback() -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.post(f"{_BASE}/works/batch").mock(
            return_value=httpx.Response(200, json={"results": {"10.1038/nphys1170": _CAND_A}})
        )
        handle_route = mock.get("https://doi.org/api/handles/10.9999%2Funknown?type=URL").mock(
            return_value=httpx.Response(200, json={"responseCode": 100})
        )
        csl_route = mock.get("https://doi.org/10.9999%2Funknown").mock(
            return_value=httpx.Response(404)
        )
        with local_options({"metacheck.resolver.url": _BASE}):
            resolved = doi_resolves(["10.1038/nphys1170", "10.9999/unknown"])
            looked = doi_lookup(["10.1038/nphys1170", "10.9999/unknown"])
    assert resolved == [True, False]
    assert handle_route.call_count == 1
    assert csl_route.call_count == 1
    assert looked is not None
    assert looked["title"].iloc[0] == _CAND_A["title"]
    assert looked["first_page"].iloc[0] == "110"
    assert looked["last_page"].iloc[0] == "114"
    assert looked["author"].iloc[0] == "Smith, Alice; Jones, Bob"
    assert pd.isna(looked["title"].iloc[1])


def test_default_crossref_doi_uses_resolver_instead_of_bypassing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_utils, "online", lambda host: False)
    cand_with_abs = {**_CAND_A, "abstract": "<p>Resolver abstract</p>"}
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get(f"{_BASE}/works/10.1038/nphys1170?sources=crossref").mock(
            return_value=httpx.Response(200, json=[cand_with_abs])
        )
        with local_options({"metacheck.resolver.url": _BASE}):
            # Default select=CROSSREF_DOI_SELECT now uses bibr-resolver
            df = crossref_doi("10.1038/nphys1170")
    assert route.call_count == 1
    assert df["DOI"].iloc[0] == "10.1038/nphys1170"
    assert df["title"].iloc[0] == _CAND_A["title"]
    assert df["abstract"].iloc[0] == "<p>Resolver abstract</p>"


def test_openalex_doi_and_openalex_query_use_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_utils, "online", lambda host: False)
    oa_cand = {
        **_CAND_A,
        "source": "openalex",
        "id": "W2091234567",
    }
    with respx.mock(assert_all_called=True) as mock:
        works_route = mock.post(f"{_BASE}/works/batch").mock(
            return_value=httpx.Response(200, json={"results": {"10.1038/nphys1170": [oa_cand]}})
        )
        search_route = mock.post(f"{_BASE}/search").mock(
            return_value=httpx.Response(200, json=[oa_cand])
        )
        with local_options({"metacheck.resolver.url": _BASE}):
            oa_res = openalex_doi(
                ["10.1038/nphys1170", "10.9999/missing"],
                select=("id", "doi", "display_name", "publication_year", "primary_location"),
            )
            q_res = openalex_query(
                "Measured measurement of quantum entanglement", source="Nature Physics"
            )
    assert works_route.call_count == 1
    assert search_route.call_count == 1
    assert oa_res[0]["id"] == "https://openalex.org/W2091234567"
    assert oa_res[0]["doi"] == "https://doi.org/10.1038/nphys1170"
    assert oa_res[0]["display_name"] == _CAND_A["title"]
    assert oa_res[0]["publication_year"] == 2009
    assert oa_res[1]["error"] == "offline"
    assert q_res is not None
    assert len(q_res) == 1
    assert q_res["doi"].iloc[0] == "https://doi.org/10.1038/nphys1170"
    assert q_res["source"].iloc[0] == "Nature Physics"
    assert bool(q_res["title_match"].iloc[0]) is True
    assert bool(q_res["source_match"].iloc[0]) is True
