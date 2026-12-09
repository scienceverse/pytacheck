"""Tests for metacheck.archives.dataverse (port of tests/testthat/test-archive-dataverse.R, plus more).

Where the R tests mock ``.batch_query()`` or httr2's request functions, these
serve the same payloads over mocked HTTP (respx); where they mock
``.dataverse_info()`` / ``.dataverse_zip_members()``, these monkeypatch the
Python functions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest

import metacheck as pc
from metacheck.archives import dataverse
from metacheck.archives import download as _download
from metacheck.archives.dataverse import (
    DATAVERSE_HOSTS,
    _dataverse_headers,
    _dataverse_host_from_doi,
    _dataverse_info,
    _dataverse_parse,
    _url_decode,
    dataverse_file_download,
    dataverse_info,
    dataverse_links,
    dataverse_pat,
)
from metacheck.archives.download import _archive_verify_downloads

API = "https://dataverse.harvard.edu/api/datasets/:persistentId/?persistentId=doi:"


def test_dataverse_links() -> None:
    with pytest.raises(TypeError):
        dataverse_links()  # type: ignore[call-arg]
    paper = pc.test_paper(
        url=[
            "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/ABC123",
            "https://dataverse.nl/dataset.xhtml?persistentId=doi:10.34894/XYZ999",
            "https://osf.io/abcde",
        ]
    )
    links = dataverse_links(paper)
    assert len(links) == 2
    assert links["href"].tolist() == [
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/ABC123",
        "https://dataverse.nl/dataset.xhtml?persistentId=doi:10.34894/XYZ999",
    ]
    assert links["dataverse_host"].tolist() == ["dataverse.harvard.edu", "dataverse.nl"]
    assert links["dataverse_doi"].tolist() == ["10.7910/DVN/ABC123", "10.34894/XYZ999"]


def test_dataverse_parse() -> None:
    parsed = _dataverse_parse(
        [
            "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/ABC123",
            "https://dataverse.nl/dataset.xhtml?persistentId=doi:10.34894/XYZ999",
            "https://dataverse.harvard.edu/dataset.xhtml?id=12345",
            "https://notdataverse.com/foo",
            None,
        ]
    )
    assert parsed["host"].tolist()[:3] == [
        "dataverse.harvard.edu",
        "dataverse.nl",
        "dataverse.harvard.edu",
    ]
    assert parsed["host"].isna().tolist()[3:] == [True, True]
    assert parsed["doi"].tolist()[:2] == ["10.7910/DVN/ABC123", "10.34894/XYZ999"]
    assert parsed["doi"].isna().tolist()[2:] == [True, True, True]
    assert len(_dataverse_parse([])) == 0


def _dataset_json() -> dict[str, Any]:
    return {
        "status": "OK",
        "data": {
            "persistentUrl": "https://doi.org/10.7910/DVN/ABC123",
            "publicationDate": "2020-01-01",
            "latestVersion": {
                "releaseTime": "2020-01-01T00:00:00Z",
                "lastUpdateTime": "2020-01-02T00:00:00Z",
                "license": {"name": "CC0 1.0"},
                "metadataBlocks": {
                    "citation": {
                        "fields": [
                            {"typeName": "title", "value": "Example Dataset"},
                            {
                                "typeName": "author",
                                "value": [{"authorName": {"value": "Doe, Jane"}}],
                            },
                        ]
                    }
                },
                "files": [
                    {
                        "label": "data.csv",
                        "dataFile": {
                            "id": 999,
                            "filename": "data.csv",
                            "filesize": 1234,
                            "checksum": {"type": "MD5", "value": "abc123"},
                        },
                    }
                ],
            },
        },
    }


def test_private_dataverse_info(serve: Any) -> None:
    seen = serve({API + "10.7910/DVN/ABC123": httpx.Response(200, json=_dataset_json())})
    info = _dataverse_info("dataverse.harvard.edu", "10.7910/DVN/ABC123")
    assert info["dataverse_host"].tolist() == ["dataverse.harvard.edu"]
    assert info["dataverse_doi"].tolist() == ["10.7910/DVN/ABC123"]
    assert info["title"].tolist() == ["Example Dataset"]
    assert info["license"].tolist() == ["CC0 1.0"]
    assert info["authors"].iloc[0] == ["Doe, Jane"]
    assert len(info["files"].iloc[0]) == 1
    assert info["publication_date"].tolist() == ["2020-01-01T00:00:00Z"]
    assert seen[0].headers["User-Agent"] == "metacheck"


def test_private_dataverse_info_not_found(serve: Any) -> None:
    serve({})
    with pytest.warns(UserWarning, match="could not be found"):
        info = _dataverse_info("dataverse.harvard.edu", "10.7910/DVN/NOPE")
    assert info["error"].tolist() == ["unfound"]


def test_dataverse_links_bare_doi_without_host() -> None:
    paper = pc.test_paper(
        [
            "Data are available on the CIRAD Dataverse: https://doi.org/10.18167/DVN1/T0DMFJ.",
            "Also see https://doi.org/10.9999/unrelated123 for something unrelated.",
        ]
    )
    links = dataverse_links(paper)
    assert len(links) == 1
    assert links["dataverse_host"].tolist() == ["dataverse.cirad.fr"]
    assert links["dataverse_doi"].tolist() == ["10.18167/DVN1/T0DMFJ"]


def test_dataverse_host_from_doi_verified_prefix_only() -> None:
    assert _dataverse_host_from_doi("10.18167/DVN1/T0DMFJ") == "dataverse.cirad.fr"
    assert _dataverse_host_from_doi("10.7910/DVN/ABC123") == "dataverse.harvard.edu"
    assert _dataverse_host_from_doi("10.9999/unrelated123") is None


def test_dataverse_info_on_its_own_links_for_an_unfound_doi(serve: Any, online: None) -> None:
    serve({})
    paper = pc.test_paper(
        url=["https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/NOPE"]
    )
    links = dataverse_links(paper)
    with pytest.warns(UserWarning):
        info = dataverse_info(links)
    assert info["error"].tolist() == ["unfound"]
    assert "dataverse_host.x" not in info.columns


def test_dataverse_pat_per_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck import utils
    from metacheck.archives import api_keys

    monkeypatch.setattr(api_keys, "key_check_request", lambda url, headers: True)

    monkeypatch.setenv("DATAVERSE_PAT_DATAVERSE_HARVARD_EDU", "")
    monkeypatch.setenv("DATAVERSE_PAT_DATAVERSE_NL", "")
    with utils.local_options(
        {
            "metacheck.dataverse.pat.DATAVERSE_HARVARD_EDU": None,
            "metacheck.dataverse.pat.DATAVERSE_NL": None,
        }
    ):
        assert dataverse_pat("dataverse.harvard.edu") == ""
        dataverse_pat("dataverse.harvard.edu", "hvd-token")
        assert dataverse_pat("dataverse.harvard.edu") == "hvd-token"
        assert dataverse_pat("dataverse.nl") == ""
        with pytest.raises(ValueError):
            dataverse_pat("dataverse.harvard.edu", 123)  # type: ignore[arg-type]
        spec = _dataverse_headers({"url": "https://DATAVERSE.harvard.edu/api/x", "headers": {}})
        assert spec["headers"]["X-Dataverse-key"] == "hvd-token"
        spec = _dataverse_headers({"url": "https://dataverse.nl/api/x", "headers": {}})
        assert "X-Dataverse-key" not in spec["headers"]


def _mock_info(files: list[dict[str, Any]]) -> Any:
    def fake(host: str, doi: str, pb: Any = None) -> pd.DataFrame:
        col = pd.Series([None], dtype=object)
        col.iloc[0] = files
        return pd.DataFrame({"dataverse_host": [host], "dataverse_doi": [doi], "files": col})

    return fake


def test_dataverse_file_download(
    monkeypatch: pytest.MonkeyPatch, serve: Any, tmp_path: Path
) -> None:
    assert dataverse_file_download(None, None) is None
    assert dataverse_file_download([None], [None]) is None

    monkeypatch.setattr(
        dataverse,
        "_dataverse_info",
        _mock_info(
            [
                {
                    "label": "small.csv",
                    "dataFile": {
                        "id": 1,
                        "filename": "small.csv",
                        "filesize": 100,
                        "checksum": {"type": "MD5", "value": "small"},
                    },
                },
                {
                    "label": "big.bin",
                    "dataFile": {
                        "id": 2,
                        "filename": "big.bin",
                        "filesize": 12 * 1024 * 1024,
                        "checksum": {"type": "MD5", "value": "big"},
                    },
                },
            ]
        ),
    )
    serve({})  # small.csv has no network target: its download fails
    with pytest.warns(UserWarning, match="did not arrive intact"):
        dl = dataverse_file_download(
            "dataverse.harvard.edu",
            "10.7910/DVN/ABC123",
            download_to=str(tmp_path),
            max_file_size=10,
        )
    # the omitted big.bin stays in the table, not downloaded (U36)
    assert dl is not None and len(dl) == 2
    assert dl["dataverse_doi"].tolist() == ["10.7910/DVN/ABC123"] * 2
    assert dl["key"].tolist() == ["small.csv", "big.bin"]
    assert dl["downloaded"].tolist() == [False, False]
    assert dl["path"].isna().all()
    folder = tmp_path / "10.7910_DVN_ABC123"
    assert folder.is_dir()
    assert list(folder.iterdir()) == []

    # vectorised: each dataset warns separately
    with pytest.warns(UserWarning, match="did not arrive intact") as record:
        dl2 = dataverse_file_download(
            host=["dataverse.harvard.edu", "dataverse.nl"],
            doi=["10.7910/DVN/ABC123", "10.34894/XYZ999"],
            download_to=str(tmp_path),
            max_file_size=10,
        )
    assert all("did not arrive intact" in str(w.message) for w in record)
    assert dl2 is not None
    assert set(dl2["dataverse_doi"]) == {"10.7910/DVN/ABC123", "10.34894/XYZ999"}
    assert not dl2["downloaded"].any()

    # successful download path
    body = b"x,y\n1,2\n"
    monkeypatch.setattr(
        dataverse,
        "_dataverse_info",
        _mock_info(
            [
                {
                    "label": "ok.csv",
                    "dataFile": {
                        "id": 3,
                        "filename": "ok.csv",
                        "filesize": len(body),
                        "checksum": {"type": "MD5", "value": "notreal"},
                    },
                }
            ]
        ),
    )
    serve(
        {"https://dataverse.harvard.edu/api/access/datafile/3": httpx.Response(200, content=body)}
    )
    ok_dir = tmp_path / "ok"
    ok_dir.mkdir()
    dl_ok = dataverse_file_download(
        "dataverse.harvard.edu", "10.7910/DVN/OK000", download_to=str(ok_dir), max_file_size=10
    )
    assert dl_ok is not None and len(dl_ok) == 1
    assert dl_ok["downloaded"].tolist() == [True]
    assert (ok_dir / "10.7910_DVN_OK000" / "ok.csv").read_bytes() == body


def _zip_dataset() -> Any:
    return _mock_info(
        [
            {
                "label": "bundle.zip",
                "dataFile": {
                    "id": 4,
                    "filename": "bundle.zip",
                    "filesize": 130 * 1024 * 1024,
                    "checksum": {"type": "MD5", "value": "zzz"},
                },
            }
        ]
    )


def test_dataverse_file_download_extracts_wanted_members(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    requested: list[str] = []

    def fake_members(
        url: str, dest: str, keep_types: Any, max_file_size: Any, size: Any = None
    ) -> pd.DataFrame:
        requested.append(url)
        assert keep_types == "data"
        Path(dest, "study.csv").write_text("id,x\n1,2\n")
        return pd.DataFrame(
            {"name": ["study.csv"], "path": [f"{dest}/study.csv"], "size": [9.0], "ok": [True]}
        )

    monkeypatch.setattr(dataverse, "_dataverse_info", _zip_dataset())
    monkeypatch.setattr(_download, "_archive_zip_members", fake_members)
    dl = dataverse_file_download(
        "dataverse.harvard.edu",
        "10.7910/DVN/ZIP001",
        download_to=str(tmp_path),
        unzip_types="data",
        max_file_size=10,
    )
    assert dl is not None and len(dl) == 1
    assert dl["key"].tolist() == ["bundle.zip"]
    assert dl["downloaded"].tolist() == [True]
    assert dl["extracted"].tolist() == [1]
    assert requested == ["https://dataverse.harvard.edu/api/access/datafile/4"]
    assert (tmp_path / "10.7910_DVN_ZIP001" / "study.csv").exists()
    assert pd.isna(dl["size_on_disk"].iloc[0])


def test_dataverse_file_download_falls_back_to_whole_zip(
    monkeypatch: pytest.MonkeyPatch, serve: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(dataverse, "_dataverse_info", _zip_dataset())
    monkeypatch.setattr(_download, "_archive_zip_members", lambda *a, **k: None)
    serve(
        {
            "https://dataverse.harvard.edu/api/access/datafile/4": httpx.Response(
                200, content=b"PK-not-a-real-zip"
            )
        }
    )
    with pytest.warns(UserWarning):
        dl = dataverse_file_download(
            "dataverse.harvard.edu",
            "10.7910/DVN/ZIP002",
            download_to=str(tmp_path),
            unzip_types="data",
            max_file_size=10,
        )
    assert dl is not None
    assert pd.isna(dl["extracted"].iloc[0])
    assert (tmp_path / "10.7910_DVN_ZIP002" / "bundle.zip").exists()
    assert dl["downloaded"].tolist() == [False]  # the size does not match


def test_unzip_types_leaves_datasets_without_a_zip_unchanged(
    monkeypatch: pytest.MonkeyPatch, serve: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        dataverse,
        "_dataverse_info",
        _mock_info(
            [
                {
                    "label": "plain.csv",
                    "dataFile": {"id": 5, "filename": "plain.csv", "filesize": 8, "checksum": None},
                }
            ]
        ),
    )
    serve(
        {
            "https://dataverse.harvard.edu/api/access/datafile/5": httpx.Response(
                200, content=b"x,y\n1,2\n"
            )
        }
    )
    dl = dataverse_file_download(
        "dataverse.harvard.edu",
        "10.7910/DVN/PLAIN01",
        download_to=str(tmp_path),
        unzip_types="data",
    )
    assert dl is not None
    assert dl["downloaded"].tolist() == [True]
    assert pd.isna(dl["extracted"].iloc[0])
    assert (tmp_path / "10.7910_DVN_PLAIN01" / "plain.csv").exists()


# --------------------------------------------------------------------------- more


def test_allowlists_are_complete() -> None:
    assert len(DATAVERSE_HOSTS) == 169
    assert len(set(DATAVERSE_HOSTS)) == 169
    assert all(h in DATAVERSE_HOSTS for h in dataverse.DATAVERSE_DOI_PREFIX_HOSTS)


def test_dataverse_parse_matches_each_url_on_its_own() -> None:
    # U31: metacheck assigns vectorised regmatches() results in order, so a URL
    # without a host name took the next URL's host (dataverse.harvard.edu,
    # dataverse.nl, dataverse.nl here); each URL gets its own host
    parsed = _dataverse_parse(
        [
            "https://doi.org/10.18167/DVN1/T0DMFJ",
            "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/X",
            "https://dataverse.nl/x",
        ]
    )
    assert parsed["host"].tolist() == [
        "dataverse.cirad.fr",
        "dataverse.harvard.edu",
        "dataverse.nl",
    ]
    assert parsed["doi"].fillna("NA").tolist() == ["10.18167/DVN1/T0DMFJ", "10.7910/DVN/X", "NA"]


def test_dataverse_host_is_not_the_start_of_a_longer_host() -> None:
    # dataverse.no is not dataverse.northwestern.edu (metacheck's host regex has
    # no boundary): that URL falls back to its DOI prefix's host
    parsed = _dataverse_parse(
        [
            "https://dataverse.northwestern.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/X",
            "https://dataverse.no/dataset.xhtml?persistentId=doi:10.18710/ABC",
            "https://agh.rodbuk.pl/dataset.xhtml?persistentId=doi:10.58032/AGH/X",
            "https://dataverse.harvard.edu.",
        ]
    )
    assert parsed["host"].tolist() == [
        "dataverse.harvard.edu",
        "dataverse.no",
        "agh.rodbuk.pl",
        "dataverse.harvard.edu",
    ]


def test_figshare_dois_are_not_dataverse_links() -> None:
    # U32: metacheck lists Figshare's prefix 10.6084 under dataverse.no
    parsed = _dataverse_parse(["https://doi.org/10.6084/m9.figshare.10744937"])
    assert parsed["host"].isna().all()
    paper = pc.test_paper(
        ["Data: https://doi.org/10.6084/m9.figshare.10744937 and doi:10.18710/ABCDEF."]
    )
    links = dataverse_links(paper)
    assert links["dataverse_host"].tolist() == ["dataverse.no"]
    assert links["dataverse_doi"].tolist() == ["10.18710/ABCDEF"]


def test_url_decode_matches_r() -> None:
    assert _url_decode("a%2Fb%3a") == "a/b:"
    assert _url_decode("a+b") == "a+b"
    # a "%" that starts no two-digit hexadecimal code is kept as written (U39)
    assert _url_decode("%4g") == "%4g"
    assert _url_decode("abc%") == "abc%"
    assert _url_decode("a%2") == "a%2"


def test_dataverse_info_found_and_offline(mock_api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    info = dataverse_info(
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/ABC123"
    )
    assert info["title"].tolist() == ["Example Dataset"]
    assert info["authors"].iloc[0] == ["Doe, Jane", None]
    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: False)
    with pytest.raises(ConnectionError, match=r"dataverse\.harvard\.edu seems to be offline"):
        dataverse_info("https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/X")
    # nothing valid: no network check at all
    out = dataverse_info("https://osf.io/abcde")
    assert out.columns.tolist() == ["dataverse_url", "dataverse_host", "dataverse_doi"]


def test_dataverse_info_reads_an_old_string_license(mock_api: Any) -> None:
    # U34: older installations give the licence as a plain string, which
    # metacheck's `license$name` fails on (aborting the whole call)
    out = dataverse_info("https://dataverse.no/dataset.xhtml?persistentId=doi:10.18710/OLDLIC")
    assert out["license"].tolist() == ["CC0"]
    assert "error" not in out.columns or out["error"].isna().all()


def test_dataverse_info_fetches_a_dataset_once_per_dataset(mock_api: Any) -> None:
    # U35: the same dataset with and without a trailing "." is one request and
    # one row per URL (metacheck: two requests, four rows)
    urls = [
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/ABC123",
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/ABC123.",
    ]
    out = dataverse_info(urls)
    assert out["dataverse_url"].tolist() == urls
    assert out["dataverse_doi"].tolist() == ["10.7910/DVN/ABC123"] * 2


def test_dataverse_verify_downloads_only_hashes_md5(tmp_path: Path) -> None:
    (tmp_path / "a.csv").write_bytes(b"x,y\n")
    files = pd.DataFrame(
        {
            "path": ["a.csv", "a.csv", "missing.csv"],
            "size": [4.0, 4.0, 1.0],
            "checksum": ["ffffffffffffffffffffffffffffffff"] * 3,
            "checksum_type": ["sha-1", "md5", "md5"],
            "downloaded": [True, True, True],
        }
    )
    out = _archive_verify_downloads(files, str(tmp_path))
    assert out["downloaded"].tolist() == [True, False, False]
    assert out["checksum_ok"].isna().tolist() == [True, False, True]


# ---------------------------------------------------------------- review round 2


def test_dataverse_parse_invalid_utf8_escape_is_no_doi() -> None:
    # U39: a persistentId decoding to invalid UTF-8 is no DOI, and the call goes on for the
    # other URLs; "%00" cannot be decoded, so the value is kept as written
    urls = [
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/Y",
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/X%FF",
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/Z%00Q",
    ]
    out = _dataverse_parse(urls)
    assert out["doi"].fillna("NA").tolist() == ["10.7910/DVN/Y", "NA", "10.7910/DVN/Z%00Q"]
    assert out["host"].tolist() == ["dataverse.harvard.edu"] * 3
    # valid multi-byte escapes decode normally
    out = _dataverse_parse(
        ["https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/X%E2%80%93."]
    )
    assert out["doi"].tolist() == ["10.7910/DVN/X–"]


def test_links_on_an_empty_paper_list() -> None:
    # the columns of a non-empty table, in the same order (text_search() of an
    # empty paper list is a typed empty text table, U79)
    out = dataverse_links(pc.PaperList([]))
    assert out.columns.tolist() == [
        "href",
        "link_text",
        "text_id",
        "paper_id",
        "dataverse_url",
        "dataverse_host",
        "dataverse_doi",
    ]
    assert len(out) == 0


def test_file_download_keeps_an_empty_file(mock_api: Any, tmp_path: Path) -> None:
    # U36: a zero-byte file is a file; metacheck's resp_body_raw() refuses the
    # empty body outside its tryCatch(), aborting the whole download
    out = dataverse_file_download(
        "dataverse.harvard.edu", "10.7910/DVN/EMPTY", download_to=str(tmp_path)
    )
    assert out is not None
    assert out["key"].tolist() == ["a.csv", "empty.txt"]
    assert out["downloaded"].tolist() == [True, True]
    assert out["size_on_disk"].tolist()[1] == 0
    assert (tmp_path / "10.7910_DVN_EMPTY" / "empty.txt").read_bytes() == b""


def test_one_element_json_arrays_become_list_cells(mock_api: Any) -> None:
    out = dataverse_info(
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/LISTS"
    )
    assert out["title"].iloc[0] == ["Listed"]
    assert out["doi"].iloc[0] == ["https://doi.org/10.7910/DVN/LISTS"]
    assert out["publication_date"].iloc[0] == ["2020-01-01"]


def test_cell_follows_r_replacement_rules() -> None:
    from metacheck.archives.dataverse import _field_cell as _cell

    assert _cell({"name": "x"}).iloc[0] == ["x"]  # R keeps the element, not the object
    assert _cell([{"k": 1}]).iloc[0] == {"k": 1}
    with pytest.raises(ValueError, match="replacement has 2 rows, data has 1"):
        _cell(["a", "b"])


def test_is_true_is_r_in_true() -> None:
    """R `x %in% TRUE`: only TRUE, a number equal to 1 and the string "TRUE" match."""
    import numpy as np

    from metacheck.archives.dataverse import _is_true

    for x in (True, np.True_, 1, 1.0, np.int64(1), "TRUE"):
        assert _is_true(x), x
    for x in (False, None, pd.NA, float("nan"), 0, 2, "FALSE", "T", "true", [True]):
        assert not _is_true(x), x


# --------------------------------------------------------------------------- shared DOI prefixes


def _redirects(serve: Any, doi: str, target: str) -> list[httpx.Request]:
    """Register *doi* to *target* in doi.org's handle API (the landing page is never asked)."""
    return serve(  # type: ignore[no-any-return]
        {
            _handle_api(doi): httpx.Response(
                200,
                json={
                    "responseCode": 1,
                    "values": [{"index": 1, "type": "URL", "data": {"value": target}}],
                },
            ),
        }
    )


def _handle_api(doi: str) -> str:
    return "https://doi.org/api/handles/" + doi.replace("/", "%2F") + "?type=URL"


def test_phys_techsciences_and_figshare_prefixes() -> None:
    hosts = dataverse.DATAVERSE_DOI_PREFIX_HOSTS
    assert hosts["phys-techsciences.datastations.nl"] == ("10.17026",)
    assert not any("10.6084" in p for p in hosts.values())  # Figshare's prefix (U32)
    assert dataverse._prefix_hosts()["10.17026"] == (
        "archaeology.datastations.nl",
        "phys-techsciences.datastations.nl",
        "lifesciences.datastations.nl",
        "ssh.datastations.nl",
    )


def test_host_from_doi_resolves_a_shared_prefix(serve: Any) -> None:
    doi = "10.17026/PT/ABC123"
    target = "https://phys-techsciences.datastations.nl/dataset.xhtml?persistentId=doi:" + doi
    requests = _redirects(serve, doi, target)
    # a prefix with one host needs no lookup
    assert _dataverse_host_from_doi(["10.7910/DVN/X", doi, None]) == [
        "dataverse.harvard.edu",
        "phys-techsciences.datastations.nl",
        None,
    ]
    assert [str(r.url) for r in requests] == [_handle_api(doi)]
    # remembered for the session, in any case (DOIs are case-insensitive)
    assert _dataverse_host_from_doi(doi.lower()) == "phys-techsciences.datastations.nl"
    assert len(requests) == 1


def test_resolve_doi_host_falls_back_to_the_first_candidate(serve: Any) -> None:
    requests = serve({})  # every request is a 404 at doi.org itself
    assert _dataverse_host_from_doi("10.17026/SS/Q1") == "archaeology.datastations.nl"
    # not a definite answer: asked again next time
    assert _dataverse_host_from_doi("10.17026/SS/Q1") == "archaeology.datastations.nl"
    assert len(requests) == 2


def test_resolve_doi_host_connection_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck import http

    monkeypatch.setattr(http, "request", lambda *a, **k: None)
    assert (
        dataverse._dataverse_resolve_doi_host(
            "10.17026/x", ["ssh.datastations.nl", "archaeology.datastations.nl"]
        )
        == "ssh.datastations.nl"
    )


def test_resolve_doi_host_compares_host_names(serve: Any) -> None:
    # U211: metacheck takes the first candidate named anywhere in the URL, so
    # rodbuk.pl (listed first) wins for a dataset on uj.rodbuk.pl
    doi = "10.26106/abc"
    _redirects(serve, doi, "https://uj.rodbuk.pl/dataset.xhtml?persistentId=doi:" + doi)
    assert dataverse._prefix_hosts()["10.26106"] == ("rodbuk.pl", "uj.rodbuk.pl")
    assert _dataverse_host_from_doi(doi) == "uj.rodbuk.pl"
    doi2 = "10.26106/def"
    _redirects(serve, doi2, "https://WWW.rodbuk.pl/dataset.xhtml?persistentId=doi:" + doi2)
    assert _dataverse_host_from_doi(doi2) == "rodbuk.pl"
    # a host named only in the query string is not the dataset's host
    doi3 = "10.17026/q"
    _redirects(serve, doi3, "https://example.org/landing?from=ssh.datastations.nl")
    assert _dataverse_host_from_doi(doi3) == "archaeology.datastations.nl"


def test_info_queries_a_dataset_once_when_two_urls_name_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # dataverse_links() gives the dataset.xhtml link and the bare DOI inside
    # it; metacheck fetched the dataset once per URL until 0.3.3 (pytacheck
    # since U35)
    calls: list[str] = []

    def one(host: str, doi: str, pb: Any = None) -> pd.DataFrame:
        calls.append(f"{host} {doi}")
        return pd.DataFrame({"dataverse_host": [host], "dataverse_doi": [doi], "title": ["T"]})

    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: True)
    monkeypatch.setattr(dataverse, "_dataverse_info", one)
    paper = pc.test_paper(
        "Data: https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/SVVULN"
    )
    links = dataverse.dataverse_links(paper)
    assert len(links) == 2
    info = dataverse.dataverse_info(links)
    assert calls == ["dataverse.harvard.edu 10.7910/DVN/SVVULN"]
    assert info["title"].tolist() == ["T", "T"]


def test_a_file_dataverse_converted_is_taken_as_it_was_uploaded() -> None:
    # the listing's checksum is the original's, and /api/access/datafile/<id> sends the
    # converted .tab, so every such file failed the checksum (metacheck #582)
    from metacheck.archives.dataverse import _dataverse_file_entry

    plain = {
        "label": "analysis.R",
        "dataFile": {"id": 1, "filename": "analysis.R", "filesize": 120},
    }
    e = _dataverse_file_entry(plain, "dv.example.org")
    assert e["name"] == "analysis.R"
    assert e["size"] == 120
    assert e["url"] == "https://dv.example.org/api/access/datafile/1"

    conv = {
        "label": "Study 1.tab",
        "dataFile": {
            "id": 2,
            "filename": "Study 1.tab",
            "filesize": 900,
            "originalFileFormat": "application/x-spss-sav",
            "originalFileName": "study1.sav",
            "originalFileSize": 1000,
        },
    }
    e = _dataverse_file_entry(conv, "dv.example.org")
    assert e["name"] == "Study 1.sav"  # the listed name, the original's extension
    assert e["size"] == 1000  # the original's size
    assert e["url"] == "https://dv.example.org/api/access/datafile/2?format=original"

    # converted, but the original's name and size are not given
    bare = {
        "label": "x.tab",
        "dataFile": {
            "id": 3,
            "filename": "x.tab",
            "filesize": 50,
            "originalFileFormat": "application/x-stata",
            "originalFileName": [],
            "originalFileSize": [],
        },
    }
    e = _dataverse_file_entry(bare, "dv.example.org")
    assert e["name"] == "x.tab"
    assert pd.isna(e["size"])  # not the converted file's size
    assert e["url"].endswith("format=original")


def test_survey_hosts_and_prefixes_are_added_to_the_hand_written_lists() -> None:
    from metacheck.archives import _repo_tables

    hosts = dataverse.DATAVERSE_HOSTS
    # hand-written and survey hosts, each once
    for h in ("dataverse.harvard.edu", "data.indores.fr", "dataverse.geus.dk"):
        assert h in hosts
    assert len(hosts) == len(set(hosts))
    x = dataverse.DATAVERSE_DOI_PREFIX_HOSTS
    # a survey prefix of a host the hand-written table writes with "www." goes under that
    # entry, not a second one
    names = [k.removeprefix("www.") for k in x]
    assert len(names) == len(set(names))
    # never another platform's own prefix (10.6084 is Figshare's)
    prefixes = [p for v in x.values() for p in (v if isinstance(v, list | tuple) else [v])]
    assert not {"10.6084", "10.5281", "10.17605", "10.5061"} & set(prefixes)
    # every prefix is a full prefix: a table read as numbers loses a final 0 ("10.18150")
    import re

    assert all(re.fullmatch(r"10\.[0-9]{4,9}", p) for p in prefixes)
    survey = _repo_tables.dataverse_doi_prefix_hosts_survey
    assert "10.18150" in {
        p for v in survey.values() for p in (v if isinstance(v, list | tuple) else [v])
    }
    # a DOI under a survey prefix finds its host
    assert dataverse._dataverse_host_from_doi("10.48579/PRO/3LQH1M") == "data.indores.fr"


def test_two_files_with_one_name_in_different_folders_are_both_saved(
    monkeypatch: pytest.MonkeyPatch, serve: Any, tmp_path: Path
) -> None:
    """metacheck A2-4: the folder Dataverse lists (directoryLabel) is part of a file's path."""
    import hashlib

    from metacheck.archives.dataverse import _dataverse_file_entry

    def entry(file_id: int, folder: str, txt: str) -> dict[str, Any]:
        return {
            "label": "data.csv",
            "directoryLabel": folder,
            "dataFile": {
                "id": file_id,
                "filesize": len(txt),
                "checksum": {"type": "MD5", "value": hashlib.md5(txt.encode()).hexdigest()},
            },
        }

    e = _dataverse_file_entry(entry(1, "study1", "one"), "dv.example.org")
    assert e["name"] == "data.csv"
    assert e["path"] == "study1/data.csv"
    # a file without a folder: the path is the name
    e = _dataverse_file_entry({"label": "a.csv", "dataFile": {"id": 3, "filesize": 1}}, "x")
    assert e["path"] == "a.csv"

    monkeypatch.setattr(
        dataverse,
        "_dataverse_info",
        _mock_info([entry(1, "study1", "one"), entry(2, "study2", "second")]),
    )
    serve(
        {
            "https://dataverse.nl/api/access/datafile/1": httpx.Response(200, content=b"one"),
            "https://dataverse.nl/api/access/datafile/2": httpx.Response(200, content=b"second"),
        }
    )
    dl = dataverse_file_download("dataverse.nl", "10.1/X", download_to=str(tmp_path))
    assert dl is not None
    assert dl["key"].tolist() == ["study1/data.csv", "study2/data.csv"]
    assert dl["downloaded"].tolist() == [True, True]
    saved = [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()]
    assert sum(s.endswith("study1/data.csv") for s in saved) == 1
    assert sum(s.endswith("study2/data.csv") for s in saved) == 1
