"""A refused request is not a missing record (#974; port of test-http-and-fields.R, 0.6.2.30)."""

from __future__ import annotations

import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest
import respx

from metacheck import http
from metacheck import test_paper as make_paper
from metacheck.archives import zenodo
from metacheck.archives.ckan import ckan_info
from metacheck.archives.cran import cran_info
from metacheck.archives.dataone import dataone_info
from metacheck.archives.dataverse import dataverse_info
from metacheck.archives.dryad import dryad_info
from metacheck.archives.dspace7 import _dspace7_info
from metacheck.archives.figshare import figshare_info
from metacheck.archives.fourtu import researchdata4tu_info
from metacheck.archives.fsd import _fsd_info
from metacheck.archives.github import github_repo, github_tree_files
from metacheck.archives.gitlab import gitlab_tree_files
from metacheck.archives.ldbase import _ldbase_info
from metacheck.archives.link_versions import (
    _repo_link_exists,
    _repo_link_same_key,
    _repo_links_tidy,
)
from metacheck.archives.mendeley import mendeley_info
from metacheck.archives.psycharchives import _psycharchives_info
from metacheck.archives.reshare import reshare_info
from metacheck.archives.seq import _seq_fetch
from metacheck.archives.zenodo import zenodo_info
from metacheck.db.crossref import openalex_doi
from metacheck.db.doi import doi_resolves
from metacheck.prereg.aea import _aea_fetch
from metacheck.prereg.ctis import _ctis_fetch
from metacheck.prereg.drks import _drks_fetch
from metacheck.utils import local_options

UUID = "0a1b2c3d-1111-4222-8333-444455556666"
READ: dict[str, Callable[[], pd.DataFrame]] = {
    "zenodo": lambda: zenodo_info("https://zenodo.org/records/8416391"),
    "figshare": lambda: figshare_info("https://doi.org/10.6084/m9.figshare.1008334"),
    "fourtu": lambda: researchdata4tu_info("https://doi.org/10.4121/21257379"),
    "dryad": lambda: dryad_info("https://doi.org/10.5061/dryad.9ghx3ffmz"),
    "dataverse": lambda: dataverse_info("https://doi.org/10.7910/DVN/8KH0GB"),
    "mendeley": lambda: mendeley_info("https://doi.org/10.17632/vjtxybrc28"),
    "reshare": lambda: reshare_info("https://reshare.ukdataservice.ac.uk/854321"),
    "dataone": lambda: dataone_info("https://doi.org/10.18739/A2HM52K9N"),
    "ckan": lambda: ckan_info("https://data.cnra.ca.gov/dataset/statewide-crop-mapping"),
    "dspace7 uuid": lambda: _dspace7_info("conservancy.umn.edu", uuid=UUID),
    "dspace7 handle": lambda: _dspace7_info("conservancy.umn.edu", handle="11299/208294"),
    "psycharchives": lambda: _psycharchives_info(
        "https://www.psycharchives.org/handle/20.500.12034/17526"
    ),
    "fsd": lambda: _fsd_info("https://services.fsd.tuni.fi/catalogue/FSD2653"),
    "ldbase": lambda: _ldbase_info(f"https://ldbase.org/datasets/{UUID}"),
    # a project has no record of its own, but its link gets the reason
    "figshare project": lambda: figshare_info("https://figshare.com/projects/some_name/12345"),
}


@pytest.fixture(autouse=True)
def _every_host_is_online(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setattr("metacheck.utils.online", lambda *_, **__: True)
    with local_options({"metacheck.repo_info_cache.dir": str(tmp_path)}):
        yield


@contextmanager
def answering(answer: int | httpx.Response | Exception | Callable[..., Any]) -> Iterator[None]:
    """Every request gets this *answer*; no warning is shown."""
    with respx.mock(assert_all_called=False) as router, warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if isinstance(answer, int):
            router.route().respond(answer)
        elif isinstance(answer, httpx.Response):
            router.route().mock(return_value=answer)
        else:
            router.route().mock(side_effect=answer)
        yield


def test_the_reason_and_its_warning() -> None:
    assert http.unread_reason(None) == "unreachable"
    for status, reason in ((404, "unfound"), (410, "unfound"), (403, "HTTP 403")):
        assert http.unread_reason(httpx.Response(status)) == reason
    assert http.unread_reason(httpx.Response(400)) == "HTTP 400"
    assert http.unread_reason(httpx.Response(400), gone=(400,)) == "unfound"
    for args, said in (
        (("unfound", "Dryad"), "x could not be found on Dryad"),
        (("unreachable",), "x could not be read: the archive did not answer"),
        (("HTTP 403", "Dryad"), "Dryad answered HTTP 403"),
    ):
        with pytest.warns(UserWarning, match=said):
            http.unread_warning("x", *args)


@pytest.mark.parametrize("name", READ)
def test_an_archive_that_refuses_or_does_not_answer_says_nothing_about_a_record(name: str) -> None:
    for answer, expected in (
        (404, "unfound"),
        (403, "HTTP 403"),
        (500, "HTTP 500"),
        (httpx.ConnectError("no connection"), "unreachable"),
    ):
        with answering(answer):
            assert READ[name]()["error"].tolist() == [expected]


def test_eprints_answers_401_for_a_deposit_that_does_not_exist() -> None:
    with answering(401):
        x = reshare_info("https://reshare.ukdataservice.ac.uk/854321")
    assert x["error"].tolist() == ["unfound"]


def test_cran_and_the_sequence_archives() -> None:
    for status, expected in ((404, "unfound"), (403, "unreachable")):
        with answering(status):
            x = cran_info("https://CRAN.R-project.org/package=lme4")
            assert x["error"].tolist() == [expected]
            fetched = _seq_fetch("https://www.ebi.ac.uk/x")
            assert fetched["unreachable"] is (expected == "unreachable")


def test_a_github_or_gitlab_repository_that_cannot_be_listed_is_not_called_invalid() -> None:
    gitlab = "https://gitlab.com/grp/proj"
    with answering(404):
        gh, gl = github_tree_files("owner/repo"), gitlab_tree_files(gitlab)
    assert gh["reason"] == "invalid or inaccessible GitHub repository"
    assert gl["reason"] == "invalid or inaccessible GitLab repository"
    with answering(403):
        gh, gl = github_tree_files("owner/repo"), gitlab_tree_files(gitlab)
    assert gh["gated"] and gh["reason"] == "GitHub answered HTTP 403"
    assert gl["gated"] and gl["reason"] == "GitLab answered HTTP 403"
    with answering(httpx.ConnectError("no connection")):
        gh, gl = github_tree_files("owner/repo"), gitlab_tree_files(gitlab)
    assert gh["reason"] == "GitHub did not answer"
    assert gl["reason"] == "GitLab did not answer"

    with respx.mock as router:
        router.route().respond(503)
        with pytest.warns(UserWarning, match=r"github.com answered HTTP 503"):
            assert github_repo("owner/repo") is None

    # a GitLab file list that is refused is not an empty one
    def tree_refused(request: httpx.Request) -> httpx.Response:
        if "/tree" in request.url.path:
            return httpx.Response(403)
        return httpx.Response(200, json={"default_branch": "main"})

    with answering(tree_refused):
        assert gitlab_tree_files(gitlab)["gated"]


@pytest.mark.parametrize("host", ["github", "gitlab"])
def test_a_link_does_not_exist_only_when_the_website_says_so(host: str) -> None:
    for status, exists in ((200, True), (404, False), (503, None)):
        with answering(status):
            assert _repo_link_exists(f"https://{host}.com/owner/repo", host) is exists


def test_a_doi_does_not_exist_only_when_the_service_says_so() -> None:
    for status, resolves, error in (
        (404, False, "not found"),
        (403, None, "HTTP 403"),
        (500, None, "HTTP 500"),
    ):
        with answering(status):
            assert doi_resolves("10.1038/a") is resolves
            assert openalex_doi("10.1038/a")[0]["error"] == error


def test_a_registrys_page_without_a_registration() -> None:
    def page(text: str, fetch: Callable[[], Any]) -> Any:
        html = f"<html><body><p>{text}</p></body></html>"
        with answering(httpx.Response(200, html=html)):
            return fetch()

    def aea() -> Any:
        return _aea_fetch("AEARCTR-9999999")

    def drks() -> Any:
        return _drks_fetch("DRKS99999999")

    assert page("Trial not found.", aea) == "not found on the AEA RCT Registry"
    assert "without a registration" in page("Maintenance", aea)
    missing = 'No study data for the given DRKS ID "DRKS99999999" found.'
    assert page(missing, drks) == "not found on DRKS"
    assert "without a registration" in page("Maintenance", drks)
    assert "could not be read" in page("Maintenance", lambda: _ctis_fetch("2023-599999-99-00"))
    with answering(httpx.Response(200, json={})):
        assert _ctis_fetch("2023-599999-99-00") == "not found on CTIS"


# -- long waits --------------------------------------------------------------------


def test_a_request_is_not_tried_again_when_the_service_asks_for_a_long_wait(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept: list[float] = []
    monkeypatch.setattr(http, "sleep", slept.append)

    def ask(host: str, wait: str, **kw: Any) -> tuple[int, str]:
        """The status a request to *host* ends with, and what was said."""
        http._host_reset.clear()
        answers = [httpx.Response(429, headers={"Retry-After": wait}), httpx.Response(200)]
        with respx.mock as router:
            router.get(f"https://{host}/x").mock(side_effect=answers)
            resp = http.request("GET", f"https://{host}/x", cache=False, **kw)
        assert resp is not None
        return resp.status_code, capsys.readouterr().err

    # up to 5 minutes is waited out
    monkeypatch.setattr(time, "time", lambda: 1_790_000_000.0)
    http._host_reset.clear()
    assert ask("short.example.org", "300")[0] in (200, 429)
    # longer is not, with one message for each service
    status, said = ask("long.example.org", "13604")
    assert status == 429
    assert "long.example.org refused a request and asks to wait 3.8 hours" in said
    assert ask("long.example.org", "13604") == (429, "")
    assert "other.example.org" in ask("other.example.org", "13604")[1]


def test_the_longest_wait_can_be_set() -> None:
    soon = time.time() + 1000
    assert http.skips_wait("a.example.org", soon, http._max_retry_wait())
    with local_options({"metacheck.max_retry_wait": 20000}):
        assert not http.skips_wait("b.example.org", soon, http._max_retry_wait())
    # a value that is no number of seconds is not used
    with local_options({"metacheck.max_retry_wait": "x"}):
        assert http._max_retry_wait() == 300


# -- a Zenodo draft shared for review -----------------------------------------------

TOKEN = "eyJhbGci.eyJpZCI6IjQ0.Ab-c_d"
DRAFT = f"https://zenodo.org/records/25298245?preview=1&token={TOKEN}"
API = "https://zenodo.org/api/records"


@pytest.fixture(autouse=True)
def _no_draft_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zenodo, "_DRAFT_TOKENS", {})


def test_a_zenodo_draft_shared_for_review_is_read_with_its_token() -> None:
    for url, token in (
        (DRAFT, TOKEN),
        (DRAFT.replace("&", "&amp;"), TOKEN),
        ("https://zenodo.org/records/25298245", None),
        ("https://data.caltech.edu/records/x?token=abc", None),
        (None, None),
    ):
        assert zenodo._zenodo_draft_token(url) == token
    assert zenodo._zenodo_id(DRAFT) == "25298245"

    content = f"{API}/25298245/draft/files/trials.csv/content"
    file = {"id": "f1", "key": "trials.csv", "size": 8, "links": {"self": content}}
    record = {"id": 25298245, "metadata": {"title": "Data and code"}, "files": [file]}
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        draft = "/draft" in request.url.path and "25298245" in request.url.path
        return httpx.Response(200, json=record) if draft else httpx.Response(404)

    # the link with the token and the record's address alone: one lookup, of the draft, for both
    with answering(answer):
        info = zenodo_info([DRAFT, "https://zenodo.org/records/25298245"], cache=True)
    assert asked == [f"{API}/25298245/draft?token={TOKEN}"]
    assert info["title"].tolist() == ["Data and code"] * 2
    # a file's address is kept without the token, which the download adds
    assert info["files"][0][0]["links"]["self"] == content
    assert zenodo._DRAFT_TOKENS["25298245"] == TOKEN
    # a draft is not stored, as it can still change
    with answering(answer):
        zenodo_info(DRAFT, cache=True)
    assert len(asked) == 2

    # a draft link that no longer opens it: the record itself is asked for
    asked.clear()
    with answering(answer):
        gone = zenodo._zenodo_info(f"https://zenodo.org/records/999?preview=1&token={TOKEN}")
    assert asked == [f"{API}/999/draft?token={TOKEN}", f"{API}/999"]
    assert gone["error"].tolist() == ["unfound"]


def test_a_zenodo_record_with_and_without_a_drafts_token_is_one_repository() -> None:
    urls = [DRAFT, "zenodo.org/records/25298245", "https://zenodo.org/records/25298246"]
    same = _repo_link_same_key(urls)
    assert same[0] == same[1] != same[2]
    repos = pd.DataFrame({"paper_id": "p", "repo_type": "zenodo", "repo_url": urls})
    tidy = _repo_links_tidy(repos, make_paper("Data: zenodo.org/records/25298245"))
    assert tidy["repo_url"].tolist() == [urls[0], urls[2]]
