"""Tests for metacheck.archives.dataone (port of test-archive-dataone.R, plus more)."""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck.archives.dataone import (
    _dataone_host,
    _dataone_host_regex,
    _dataone_hosts,
    _dataone_info,
    _dataone_pid,
    dataone_info,
    dataone_links,
)

# --------------------------------------------------------------------------- testthat ports


def test_dataone_pid_handles_a_doi_suffix_containing_a_further_slash() -> None:
    # Regression test upstream: PISCO (data.piscoweb.org, DOI prefix 10.6085)
    # mints PIDs whose suffix itself contains a slash.
    assert callable(_dataone_pid)
    assert _dataone_pid("https://doi.org/10.6085/AA/marine_ltm.20.1") == (
        "doi:10.6085/AA/marine_ltm.20.1"
    )
    assert _dataone_pid("10.6085/AA/marine_ltm.20.1") == "doi:10.6085/AA/marine_ltm.20.1"
    # existing single-segment-suffix shapes still work
    assert _dataone_pid("https://doi.org/10.18739/A2GT5FG86") == "doi:10.18739/A2GT5FG86"
    assert _dataone_pid("10.5063/PG1Q4B") == "doi:10.5063/PG1Q4B"
    # a "doi:" marker in a landing-page URL takes priority over the bare-DOI branch
    assert (
        _dataone_pid("https://arcticdata.io/metacat/d1/mn/v2/view/doi:10.18739/A2GT5FG86")
        == "doi:10.18739/A2GT5FG86"
    )


def test_dataone_links_recognises_the_piscoweb_host_and_its_doi_prefix() -> None:
    assert callable(dataone_links)
    pisco = [h for h in _dataone_hosts() if h["host"] == "data.piscoweb.org"]
    assert len(pisco) == 1
    assert pisco[0]["doi_prefix"] == "10.6085"

    paper = pc.test_paper(
        text=[
            "uploaded to DataONE and are accessible here: "
            "https://doi.org/10.6085/AA/marine_ltm.20.1"
        ]
    )
    links = dataone_links(paper)
    assert len(links) == 1
    assert links["dataone_host"].tolist() == ["data.piscoweb.org"]
    assert links["dataone_pid"].tolist() == ["doi:10.6085/AA/marine_ltm.20.1"]


# --------------------------------------------------------------------------- more


def test_host_regex_and_vectorisation() -> None:
    assert _dataone_host_regex().startswith(r"arcticdata\.io|knb\.ecoinformatics\.org")
    assert _dataone_host([]) == []
    assert _dataone_host(None) == []
    assert _dataone_host(["10.5063/X", "", None, "https://example.org"]) == [
        "knb.ecoinformatics.org",
        None,
        None,
        None,
    ]
    # hosts are tried in list order, name before prefix, as in metacheck: a KNB
    # page citing an Arctic Data Center DOI goes to arcticdata.io, the node that
    # registered the DOI (U40 lists this order; it is kept)
    assert _dataone_host("https://knb.ecoinformatics.org/view/doi:10.18739/X1") == "arcticdata.io"
    assert _dataone_host("https://arcticdata.io/catalog/view/doi:10.5063/X1") == "arcticdata.io"
    assert _dataone_host("https://doi.org/10.18739/X1") == "arcticdata.io"
    # the host name is matched case-sensitively
    assert _dataone_host("ARCTICDATA.IO/view/x") is None


def test_links_add_host_and_pid_columns() -> None:
    paper = pc.test_paper(
        ["Data at https://arcticdata.io/catalog/view/doi:10.18739/A2GT5FG86 and 10.5063/PG1Q4B."],
        ["https://arcticdata.io/catalog/view/doi:10.18739/A2GT5FG86/", "https://osf.io/x"],
    )
    links = dataone_links(paper)
    assert list(links.columns[-3:]) == ["dataone_url", "dataone_host", "dataone_pid"]
    # the hyperlink (trailing slash stripped) and the bare mention are one row;
    # a sentence-final "." is not part of the DOI (U40: metacheck keeps it)
    assert links["dataone_pid"].tolist() == ["doi:10.18739/A2GT5FG86", "doi:10.5063/PG1Q4B"]


def test_pid_forms() -> None:
    # U40: the marked form allows a slash in the suffix, as the bare form does
    assert (
        _dataone_pid("https://search.dataone.org/view/doi:10.6085/AA/marine_ltm.20.1")
        == "doi:10.6085/AA/marine_ltm.20.1"
    )
    assert (
        _dataone_pid("https://doi.org/10.6085/AA/marine_ltm.20.1")
        == "doi:10.6085/AA/marine_ltm.20.1"
    )
    assert _dataone_pid("doi:10.5063/PG1Q4B.") == "doi:10.5063/PG1Q4B"
    assert _dataone_pid("10.5063/PG1Q4B") == "doi:10.5063/PG1Q4B"
    none = dataone_links(pc.test_paper(["nothing"], ["https://osf.io/x"]))
    assert len(none) == 0
    assert "dataone_pid" in none.columns


def test_private_info_parses_eml(mock_api: object) -> None:
    info = _dataone_info("doi:10.18739/A2GT5FG86", host="arcticdata.io")
    assert list(info.columns) == [
        "dataone_host", "dataone_pid", "title", "doi", "publication_date", "authors",
        "license", "files",
    ]  # fmt: skip
    assert info["title"].iloc[0] == "Soil temperature, Utqiagvik, Alaska, 2015-2020"
    # U40: a missing name part is left out (metacheck: "NA Smith"), and an
    # organisation-only creator is named by its organisation (metacheck: "NA NA")
    assert info["authors"].iloc[0] == [
        "Jane Doe",
        "Smith",
        "National Snow and Ice Data Center",
        "Blank Org",
        None,
    ]
    assert info["license"].iloc[0].startswith("This work is dedicated")
    files = info["files"].iloc[0]
    assert files[0] == {"key": "soil_temp.csv", "size": 20480.0, "pid": "urn%3Auuid%3Aabc-123"}
    assert files[1]["key"] == "readme.txt" and math.isnan(files[1]["size"])
    assert files[2] == {"key": None, "size": 1000.0, "pid": None}


def test_private_info_entities_without_physical(mock_api: object) -> None:
    # metacheck #434: an entity listed without <physical> is still a file: its
    # entityName, the pid from a urn-uuid- id, the size from a HEAD request
    info = _dataone_info("doi:10.5063/NOPHYS", host="knb.ecoinformatics.org")
    files = info["files"].iloc[0]
    assert [f["key"] for f in files] == [
        "table.csv", "script.R", "shapes.zip", "notes.txt", "raster.tif"
    ]  # fmt: skip
    assert files[1] == {
        "key": "script.R",
        "size": 4096.0,
        "pid": "urn:uuid:11111111-2222-3333-4444-555555555555",
    }
    # the HEAD answers 404: no size
    assert files[2]["pid"] == "urn:uuid:66666666-7777-8888-9999-000000000000"
    assert math.isnan(files[2]["size"])
    # no urn-uuid- id: no pid and no request
    assert files[3]["pid"] is None and math.isnan(files[3]["size"])
    assert files[4]["pid"] is None


def test_object_size(serve: object) -> None:
    import httpx

    from metacheck.archives.dataone import _dataone_object_size

    base = "https://knb.ecoinformatics.org/knb/d1/mn/v2/object/"
    requests = serve(  # type: ignore[operator]
        {
            base + "urn%3Auuid%3Aa": httpx.Response(200, headers={"Content-Length": "123"}),
            base + "urn%3Auuid%3Ab": httpx.Response(200, headers={"Content-Length": "n/a"}),
        }
    )
    assert _dataone_object_size("knb.ecoinformatics.org", "/knb/d1/mn/v2/", "urn:uuid:a") == 123.0
    assert math.isnan(
        _dataone_object_size("knb.ecoinformatics.org", "/knb/d1/mn/v2/", "urn:uuid:b")
    )
    assert math.isnan(
        _dataone_object_size("knb.ecoinformatics.org", "/knb/d1/mn/v2/", "urn:uuid:c")
    )
    assert {r.method for r in requests} == {"HEAD"}


def test_knb_docids_and_view_urls() -> None:
    # metacheck #435: KNB's #view/ URLs and a bare legacy docid (knb.<n>.<rev>)
    urls = [
        "https://knb.ecoinformatics.org/#view/doi:10.5063/F1Z60M87",
        "https://knb.ecoinformatics.org/catalog/view/doi:10.5063/F1Z60M87",
        "knb.1404.1",
        "knb.1404",
    ]
    assert _dataone_host(urls) == ["knb.ecoinformatics.org"] * 3 + [None]
    assert _dataone_pid(urls) == ["doi:10.5063/F1Z60M87"] * 2 + ["knb.1404.1", None]
    paper = pc.test_paper(["The legacy package knb.1404.1 and not knb.1404."], [])
    links = dataone_links(paper)
    assert links["href"].tolist() == ["knb.1404.1"]
    assert links["dataone_pid"].tolist() == ["knb.1404.1"]


def test_private_info_errors(mock_api: object) -> None:
    assert _dataone_info("doi:1/x", host="example.org")["error"].iloc[0] == "unknown_host"
    for pid in ("doi:10.5063/NOTEML", "doi:10.5063/BROKEN"):
        got = _dataone_info(pid, host="knb.ecoinformatics.org")
        assert got["error"].iloc[0] == "unsupported_metadata_format"
    with pytest.warns(UserWarning, match="could not be found on arcticdata.io"):
        got = _dataone_info("doi:10.18739/MISSING", host="arcticdata.io")
    assert got["error"].iloc[0] == "unfound"


def test_info_joins_results_back(mock_api: object) -> None:
    with pytest.warns(UserWarning):
        info = dataone_info(["10.18739/A2GT5FG86", "10.18739/MISSING", "https://example.org", None])
    assert info["dataone_url"].tolist() == [
        "10.18739/A2GT5FG86",
        "10.18739/MISSING",
        "https://example.org",
    ]
    assert info["error"].isna().tolist() == [True, False, True]
    assert pd.isna(info["dataone_host"].iloc[2])


def test_info_table_with_a_missing_url(mock_api: object) -> None:
    # U33: metacheck fails ("row names contain missing values")
    out = dataone_info(pd.DataFrame({"u": ["10.18739/A2GT5FG86", None]}))
    assert out["dataone_pid"].tolist()[0] == "doi:10.18739/A2GT5FG86"
    assert pd.isna(out["dataone_pid"].iloc[1])


def test_info_fetches_a_dataset_once(mock_api: object) -> None:
    # U35: two URLs for one dataset are one request and one row each
    urls = ["10.18739/A2GT5FG86", "https://doi.org/10.18739/A2GT5FG86."]
    out = dataone_info(urls)
    assert out["dataone_url"].tolist() == urls
    assert out["dataone_pid"].tolist() == ["doi:10.18739/A2GT5FG86"] * 2


def test_info_uses_the_listing_cache(mock_api: object) -> None:
    first = dataone_info("10.18739/A2GT5FG86", cache=True)
    from tests.httpmock import replay

    with replay("apis_papers_empty"):
        again = dataone_info("10.18739/A2GT5FG86", cache=True)
    assert again["title"].tolist() == first["title"].tolist()


def test_info_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: False)
    # the hosts that are asked are checked, not dataone.org (metacheck 0.5)
    with pytest.raises(ConnectionError, match=r"arcticdata\.io seems to be offline"):
        dataone_info("10.18739/A2GT5FG86")
    # nothing valid: no connectivity check needed
    assert len(dataone_info("https://example.org")) == 1


def test_package_sizes_come_from_one_solr_query(serve: object) -> None:
    # metacheck 0.3.3: the sizes the EML does not give come from one Solr query
    # on the member node; a file the query does not answer for gets the HEAD
    import httpx

    from metacheck.archives.dataone import _dataone_info, _dataone_package_sizes

    api = "https://knb.ecoinformatics.org/knb/d1/mn/v2/"
    solr = (
        api + "query/solr/?q=isDocumentedBy%3A%22doi%3A10.5063%2FNOPHYS%22"
        "&fl=id,fileName,size&rows=1000&wt=json"
    )
    eml = Path(__file__).parent / "mocks/knb.ecoinformatics.org/knb/d1/mn/v2/object"
    requests = serve(  # type: ignore[operator]
        {
            api + "object/doi%3A10.5063%2FNOPHYS": httpx.Response(
                200, content=(eml / "doi%3A10.5063%2FNOPHYS.xml").read_bytes()
            ),
            solr: httpx.Response(
                200,
                json={
                    "response": {
                        "docs": [
                            {"id": "doi:10.5063/NOPHYS", "size": 9000},
                            {
                                "id": "urn:uuid:11111111-2222-3333-4444-555555555555",
                                "fileName": "script.R",
                                "size": 213713,
                            },
                        ]
                    }
                },
            ),
            api + "object/urn%3Auuid%3A66666666-7777-8888-9999-000000000000": httpx.Response(
                200, headers={"Content-Length": "77"}
            ),
        }
    )
    files = _dataone_info("doi:10.5063/NOPHYS", host="knb.ecoinformatics.org")["files"].iloc[0]
    assert files[1]["size"] == 213713.0
    assert files[2]["size"] == 77.0  # not in the Solr answer: HEAD
    assert [(r.method, str(r.url)) for r in requests[1:]] == [
        ("GET", solr),
        ("HEAD", api + "object/urn%3Auuid%3A66666666-7777-8888-9999-000000000000"),
    ]
    # a node without the endpoint: no sizes, and the caller falls back
    assert _dataone_package_sizes("knb.ecoinformatics.org", "/knb/d1/mn/v2/", "doi:x") == {}
