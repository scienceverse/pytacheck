"""metacheck 0.4.4.40 to 0.5.2.26: tests added to test-archive-dryad.R, test-archive-dataverse.R,
test-archive-fsd.R and test-archive-github.R, ported.
"""

from __future__ import annotations

import warnings
from typing import Any

import httpx
import pandas as pd
import pytest

from metacheck import http, utils


def _quiet(f: Any, *a: Any, **k: Any) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return f(*a, **k)


def test_info_takes_a_list_of_links_as_zenodo_info_does(monkeypatch: pytest.MonkeyPatch) -> None:
    # (A2-8) repo_check has passed a list column
    from metacheck.archives import dryad, figshare, mendeley, reshare, zenodo

    monkeypatch.setattr(http, "batch_query", lambda urls, *a, **k: [None] * len(urls))
    monkeypatch.setattr(utils, "online", lambda *a, **k: True)
    if hasattr(dryad, "_dryad_warn_if_no_key"):
        monkeypatch.setattr(dryad, "_dryad_warn_if_no_key", lambda: None)
    links = {
        zenodo.zenodo_info: ["https://zenodo.org/records/1", "https://zenodo.org/records/2"],
        reshare.reshare_info: ["854001", "854002"],
        mendeley.mendeley_info: ["abc", "abd"],
        figshare.figshare_info: ["123", "124"],
        dryad.dryad_info: ["10.5061/dryad.a", "10.5061/dryad.b"],
    }
    for f, x in links.items():
        info = _quiet(f, x)
        assert len(info) == 2, f.__name__


def test_dataverse_info_reads_the_other_hosts_when_one_host_cannot_be_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # (A2-17) only the first link's host was checked
    from metacheck.archives import download
    from metacheck.archives.dataverse import dataverse_info

    monkeypatch.setattr(utils, "online", lambda url, *a, **k: "dataverse.nl" not in str(url))
    monkeypatch.setattr(http, "batch_query", lambda urls, *a, **k: [None] * len(urls))
    urls = [
        "https://dataverse.nl/dataset.xhtml?persistentId=doi:10.34894/AAAAAA",
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/GGDUND",
    ]
    info = _quiet(dataverse_info, urls)
    assert info["dataverse_host"].tolist() == ["dataverse.nl", "dataverse.harvard.edu"]
    assert len(_quiet(dataverse_info, list(reversed(urls)))) == 2

    # no host can be found: the computer has no connection
    monkeypatch.setattr(utils, "online", lambda *a, **k: False)
    with pytest.raises(Exception, match="seems to be offline"):
        _quiet(dataverse_info, urls)
    assert download._any_host_online(["a.example.org"]) is False


def test_fsd_info_goes_on_after_a_study_it_cannot_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from lxml import etree

    from metacheck.archives import fsd

    def ddi(study_id: str) -> Any:
        if study_id == "FSD0001":
            return "unfound"
        return etree.fromstring(
            b"<codeBook><stdyDscr><citation><titlStmt><titl>Election Study</titl>"
            b"<IDNo agency='DOI'>10.60686/t-fsd2653</IDNo></titlStmt></citation>"
            b"</stdyDscr></codeBook>"
        )

    monkeypatch.setattr(utils, "online", lambda *a, **k: True)
    monkeypatch.setattr(fsd, "_fsd_ddi_xml", ddi)
    with pytest.warns(UserWarning, match="could not be found"):
        result = fsd.fsd_info(
            [
                "https://services.fsd.tuni.fi/catalogue/FSD0001",
                "https://services.fsd.tuni.fi/catalogue/FSD2653",
            ]
        )
    assert [None if pd.isna(v) else v for v in result["error"]] == ["unfound", None]
    assert [None if pd.isna(v) else v for v in result["FSD_title"]] == [None, "Election Study"]
    assert [None if pd.isna(v) else v for v in result["title"]] == [None, "Election Study"]


def test_github_files_several_names_none_of_them_a_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck.archives import github

    monkeypatch.setattr(github, "github_repo", lambda repo, *a, **k: None)
    files = github.github_files(["notarepo", "alsonot"])
    assert files.columns.tolist() == ["repo"]
    assert files["repo"].tolist() == ["notarepo", "alsonot"]


def test_github_files_checks_once_that_the_repository_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck.archives import github

    checks: list[str] = []
    listed: list[str] = []

    def repo(r: Any, *a: Any, **k: Any) -> str:
        checks.append(str(r))
        return "owner/repo"

    def entry(name: str, path: str, type_: str) -> dict[str, Any]:
        return {
            "name": name,
            "path": path,
            "type": type_,
            "size": 1,
            "download_url": f"https://raw/{path}" if type_ == "file" else None,
        }

    def perform(method: str, url: str, *a: Any, **k: Any) -> httpx.Response:
        listed.append(url)
        d = url.split("/contents/", 1)[1]
        if d == "":
            body = [entry("a", "a", "dir"), entry("b", "b", "dir"), entry("c", "c", "dir"),
                    entry("x.R", "x.R", "file")]  # fmt: skip
        elif d == "a":
            body = [entry("deep", "a/deep", "dir"), entry("y.csv", "a/y.csv", "file")]
        else:
            body = [entry("y.csv", f"{d}/y.csv", "file")]
        return httpx.Response(200, json=body, request=httpx.Request(method, url))

    monkeypatch.setattr(github, "github_repo", repo)
    monkeypatch.setattr(github, "_perform", perform)
    monkeypatch.setattr(github, "_github_config", lambda *a, **k: {})
    files = github.github_files("owner/repo", recursive=True)
    assert len(checks) == 1
    assert len(listed) == 5
    assert set(files["path"]) == {
        "a", "b", "c", "x.R", "a/deep", "a/y.csv", "a/deep/y.csv", "b/y.csv", "c/y.csv",
    }  # fmt: skip
    assert set(files["clean_repo"]) == {"owner/repo"}
    # a folder is "dir", a file without a known extension NA (A1-18b)
    t = dict(zip(files["path"], files["type"], strict=True))
    assert t["a"] == "dir"
    assert t["x.R"] == "code"
