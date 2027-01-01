"""Tests for #786 unknown DOI / DataCite reverse lookup."""

from __future__ import annotations

import respx

from metacheck import http
from metacheck import test_paper as make_test_paper
from metacheck.archives.repo_kind import (
    _DOI_CACHE,
    datacite_related_deposits,
    unknown_doi_links,
)


def test_unknown_doi_links_routes_dataset_and_skips_publication() -> None:
    paper = make_test_paper(
        text=[
            "Data are available at https://doi.org/10.20350/digitalCSIC/13825.",
            "Also citing an article https://doi.org/10.1234/journal.article.1.",
        ]
    )
    paper.info["doi"] = "10.1063/5.0325415"
    _DOI_CACHE.clear()
    http.close_client()
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.datacite.org/dois/10.20350/digitalcsic/13825").respond(
            200,
            json={
                "data": {
                    "attributes": {
                        "url": "https://digital.csic.es/handle/10261/12345",
                        "types": {"resourceTypeGeneral": "Dataset"},
                    }
                }
            },
        )
        router.get("https://api.datacite.org/dois/10.1234/journal.article.1").respond(
            200,
            json={
                "data": {
                    "attributes": {
                        "url": "https://publisher.example/paper",
                        "types": {"resourceTypeGeneral": "JournalArticle"},
                    }
                }
            },
        )
        found = unknown_doi_links(paper)
    http.close_client()
    assert len(found) == 1
    assert "digital.csic.es" in str(found.iloc[0]["href"])
    assert str(found.iloc[0]["doi"]) == "10.20350/digitalcsic/13825"


def test_datacite_related_deposits_finds_figshare_deposit() -> None:
    paper = make_test_paper(text=["Data availability statement in references."])
    paper.info["doi"] = "10.1063/5.0325415"
    http.close_client()
    with respx.mock(assert_all_called=False) as router:
        router.get(url__startswith="https://api.datacite.org/dois?query=").respond(
            200,
            json={
                "data": [
                    {
                        "id": "10.60893/figshare.jcp.32060235",
                        "attributes": {
                            "types": {"resourceTypeGeneral": "Dataset"},
                            "titles": [{"title": "Supplementary Information"}],
                            "url": "https://figshare.com/articles/dataset/Supplementary/32060235",
                        },
                    }
                ]
            },
        )
        found = datacite_related_deposits(paper)
    http.close_client()
    assert len(found) == 1
    assert str(found.iloc[0]["deposit_doi"]) == "10.60893/figshare.jcp.32060235"
    assert str(found.iloc[0]["repo_type"]) == "figshare"
