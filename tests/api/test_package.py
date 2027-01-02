"""POST /package/check: a data package sent as an archive or as a repository link."""

from __future__ import annotations

import asyncio
import dataclasses
import io
import logging
import socket
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

pytest.importorskip("fastapi")
import respx
from fastapi.testclient import TestClient

from metacheck import http
from metacheck.api.app import create_app
from metacheck.app import package as hosted_package
from metacheck.datapackage import ZENODO_MAX_FILES, PackageError

KEY = "k" * 32
AUTH = {"Authorization": f"Bearer {KEY}"}
PUBLIC = "140.82.112.3"
GITHUB_API = "https://api.github.com/repos/o/repo/zipball"
CODELOAD = "https://codeload.github.com/o/repo/legacy.zip/refs/heads/main"
PACKAGE = {
    "study/README.md": "# Study\n\nA small study of reaction times.\n",
    "study/data/results.csv": "id,score\n1,0.5\n2,0.7\n",
}
CHECKS = {"package_files", "package_structure", "package_docs", "package_pii"}


def zip_bytes(members: dict[str, str] = PACKAGE) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return buffer.getvalue()


def upload(data: bytes, name: str = "study.zip") -> dict[str, Any]:
    return {"file": (name, data, "application/zip")}


def _pinned(router: respx.MockRouter, url: str, ip: str = PUBLIC) -> respx.Route:
    parts = urlsplit(url)
    host = parts.hostname or ""
    pinned_host = f"[{ip}]" if ":" in ip else ip
    return router.get(parts._replace(netloc=pinned_host).geturl(), headers__contains={"host": host})


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No name is looked up: a test that reaches for the network fails here."""

    def refuse(host: str, *args: Any, **kwargs: Any) -> None:
        raise OSError(f"the tests do not reach {host}")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("PYTACHECK_API_KEY", raising=False)
    monkeypatch.delenv("METACHECK_API_KEY", raising=False)
    return TestClient(create_app())


@pytest.fixture
def fetch_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A server that fetches links (``METACHECK_PACKAGE_FETCH=on``), with the API key that
    route needs, and a client that sends it."""
    monkeypatch.setenv("METACHECK_PACKAGE_FETCH", "on")
    monkeypatch.setenv("METACHECK_API_KEY", KEY)
    monkeypatch.delenv("PYTACHECK_API_KEY", raising=False)
    return TestClient(create_app(), headers=AUTH)


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The temporary folder of this process. Nothing is left in it after a request."""
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def hermetic_link(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A public address for every name, no proxy, and a fresh HTTP client, for a mocked fetch."""
    for name in (
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
        "HTTP_PROXY",
        "http_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("GITHUB_PAT_GITHUB_COM", "ghp_this_servers_own_token")

    def lookup(host: str, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    http.close_client()
    yield
    http.close_client()


def test_an_archive_is_checked_and_answered(client: TestClient, scratch: Path) -> None:
    r = client.post("/package/check", files=upload(zip_bytes()))
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "study"
    assert body["engine"] == "python"
    assert body["engine_build"]["r_version"] is None
    assert body["engine_build"]["isolated"] is False
    assert {row["check"] for row in body["checks"]} >= CHECKS
    assert all(set(row) == {"check", "status", "result"} for row in body["checks"])
    assert {row["check"]: row["status"] for row in body["checks"]}["package_files"] == "green"
    assert "<html" in body["report_html"]
    # data_check names the package by its local folder in the report: that folder must not
    # reach the answer, and the folders the upload and the unpacking used are removed. The
    # report is read decoded: a Windows path is escaped in the raw JSON, which would hide it
    report = body["report_html"]
    assert str(scratch) not in report
    assert "metacheck-package-" not in report
    assert list(scratch.iterdir()) == []


def test_a_tar_gz_with_latin_1_names_is_checked(client: TestClient) -> None:
    buffer = io.BytesIO()
    with tarfile.open(
        fileobj=buffer, mode="w:gz", format=tarfile.GNU_FORMAT, encoding="latin-1"
    ) as tf:
        for name, text in {"README.md": "# Study\n", "données.csv": "id,score\n1,0.5\n"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(text)
            tf.addfile(info, io.BytesIO(text.encode()))
    quiet = TestClient(client.app, raise_server_exceptions=False)
    r = quiet.post("/package/check", files=upload(buffer.getvalue(), "study.tar.gz"))
    assert r.status_code == 200, r.text
    assert "données.csv" in r.json()["report_html"]


def test_the_checks_run_under_the_hosted_limits_and_without_a_token(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import metacheck.datapackage as datapackage

    seen: dict[str, Any] = {}
    real = datapackage.check_package

    def spy(target: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(target, **kwargs)

    monkeypatch.setattr(datapackage, "check_package", spy)
    assert client.post("/package/check", files=upload(zip_bytes())).status_code == 200
    limits = hosted_package.HOSTED
    assert seen["max_bytes"] == limits.unpacked
    assert seen["max_files"] == limits.files
    assert seen["max_ratio"] == limits.ratio
    assert seen["max_depth"] == limits.depth
    assert seen["max_download"] == limits.download
    assert seen["download_timeout"] == limits.download_seconds
    assert seen["credentials"] is False
    # the concepts come from rules: a shared server downloads no classifier model
    assert seen["args"] == {"data_check": {"concepts": "rules"}}


@pytest.mark.parametrize(
    "text",
    [
        "https://example.com/owner/repo",
        "https://localhost/owner/repo",
        "https://user:secret@github.com/owner/repo",
        "https://github.com:8443/owner/repo",
        "/etc/passwd",
        "file:///etc/passwd",
    ],
)
def test_a_link_to_a_host_that_is_not_allowed_is_refused(client: TestClient, text: str) -> None:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        r = client.post("/package/check", data={"link": text})
    assert r.status_code == 400
    body = r.json()
    assert isinstance(body["error"], str) and body["error"]
    assert body["code"] == "refused_link"
    if text.startswith("http"):
        assert text not in body["error"]
    assert router.calls.call_count == 0  # refused before anything is fetched


def test_a_link_to_a_repository_is_fetched_and_checked(
    client: TestClient, scratch: Path, hermetic_link: None
) -> None:
    with respx.mock(assert_all_called=False) as router:
        api = _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        _pinned(router, CODELOAD).respond(
            200, content=zip_bytes(), headers={"content-type": "application/zip"}
        )
        r = client.post("/package/check", data={"link": "https://github.com/o/repo"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "repo"
    assert {row["check"] for row in body["checks"]} >= CHECKS
    assert "authorization" not in api.calls[0].request.headers  # no token of this server
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(
    ("files", "data"),
    [
        (
            [
                ("file", ("a.zip", zip_bytes(), "application/zip")),
                ("file", ("b.zip", zip_bytes(), "application/zip")),
            ],
            None,
        ),
        (None, {"link": ["https://github.com/o/repo", "https://github.com/o/other"]}),
        (None, {"file": "not an upload"}),
    ],
)
def test_one_file_or_one_link_at_a_time(
    client: TestClient, files: Any, data: dict[str, Any] | None
) -> None:
    r = client.post("/package/check", files=files, data=data)
    assert r.status_code == 400
    assert r.json()["error"]


def test_a_blank_link_next_to_a_file_is_ignored(client: TestClient) -> None:
    r = client.post("/package/check", files=upload(zip_bytes()), data={"link": "   "})
    assert r.status_code == 200


def test_a_blank_link_on_its_own_is_neither(client: TestClient) -> None:
    r = client.post("/package/check", data={"link": "   "})
    assert r.status_code == 400
    assert "'file'" in r.json()["error"]


def test_a_request_with_both_says_so(client: TestClient) -> None:
    r = client.post(
        "/package/check",
        files=upload(zip_bytes()),
        data={"link": "https://github.com/o/repo"},
    )
    assert r.status_code == 400
    assert r.json() == {"error": "Give a file or a link, not both.", "code": "invalid_request"}


def test_a_request_with_neither_says_so(client: TestClient) -> None:
    r = client.post("/package/check")
    assert r.status_code == 400
    assert "'file'" in r.json()["error"] and "'link'" in r.json()["error"]


@pytest.mark.parametrize("size", [1000, 1001])
def test_an_archive_over_the_hosted_byte_limit_is_413(
    client: TestClient, scratch: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    # the limit is lowered to 1000 bytes here, rather than uploading 50 MB
    small = dataclasses.replace(hosted_package.HOSTED, download=1000)
    monkeypatch.setattr(hosted_package, "HOSTED", small)
    r = client.post("/package/check", files=upload(b"x" * size))
    if size == 1000:  # exactly the limit is not over it: it reaches the archive check
        assert r.status_code == 400
        assert "cannot be read as an archive" in r.json()["error"]
    else:
        assert r.status_code == 413
        assert r.json()["error"] == "The package is bigger than the 1,000 bytes this server checks."
    assert list(scratch.iterdir()) == []


def test_a_body_far_over_the_limit_is_refused_before_it_is_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = dataclasses.replace(hosted_package.HOSTED, download=1000)
    monkeypatch.setattr(hosted_package, "HOSTED", small)
    r = client.post("/package/check", files=upload(b"x" * 1_100_000))
    assert r.status_code == 413
    assert r.json()["error"].startswith("The package is bigger than")


def test_a_key_is_needed_when_one_is_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTACHECK_API_KEY", KEY)
    c = TestClient(create_app())
    assert c.post("/package/check", files=upload(zip_bytes())).status_code == 401
    r = c.post(
        "/package/check",
        files=upload(zip_bytes()),
        headers={"Authorization": f"Bearer {KEY}"},
    )
    assert r.status_code == 200


def test_a_package_error_is_400_with_its_message(
    client: TestClient, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(target: Any, **kwargs: Any) -> None:
        raise PackageError("The archive holds more than 20,000 files", code="unpack_limit")

    monkeypatch.setattr("metacheck.datapackage.check_package", refuse)
    r = client.post("/package/check", files=upload(zip_bytes()))
    assert r.status_code == 400
    assert r.json() == {
        "error": "The archive holds more than 20,000 files",
        "code": "unpack_limit",
    }
    assert list(scratch.iterdir()) == []


def test_a_long_package_error_is_cut_to_300_characters(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(target: Any, **kwargs: Any) -> None:
        raise PackageError("x" * 1000)

    monkeypatch.setattr("metacheck.datapackage.check_package", refuse)
    r = client.post("/package/check", files=upload(zip_bytes()))
    assert r.status_code == 400
    assert len(r.json()["error"]) == 300
    assert r.json()["code"]


def test_a_package_error_that_names_the_upload_folder_gives_a_fixed_message(
    client: TestClient, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(target: Any, **kwargs: Any) -> None:
        raise PackageError(f"No folder or archive found at {target}", code="not_found")

    monkeypatch.setattr("metacheck.datapackage.check_package", refuse)
    r = client.post("/package/check", files=upload(zip_bytes()))
    assert r.status_code == 400
    assert r.json() == {
        "error": "The archive could not be opened as a data package.",
        "code": "not_found",
    }
    assert str(scratch) not in r.text
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(
    ("data", "name", "message"),
    [
        (b"not a zip at all", "study.zip", "cannot be read as an archive"),
        (zip_bytes(), "paper.pdf", "neither a folder nor an archive"),
    ],
    ids=["not-a-zip", "pdf-name"],
)
def test_an_archive_that_cannot_be_opened_is_400(
    client: TestClient, scratch: Path, data: bytes, name: str, message: str
) -> None:
    r = client.post("/package/check", files=upload(data, name))
    assert r.status_code == 400
    assert message in r.json()["error"]
    assert list(scratch.iterdir()) == []


def test_an_unexpected_exception_is_500_with_a_fixed_message(
    client: TestClient,
    scratch: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(target: Any, **kwargs: Any) -> None:
        raise RuntimeError("secret detail /srv/keys/platform.env")

    monkeypatch.setattr("metacheck.datapackage.check_package", broken)
    with caplog.at_level(logging.DEBUG):
        r = client.post("/package/check", files=upload(zip_bytes()))
    assert r.status_code == 500
    assert r.json() == {"error": "The package could not be checked."}
    assert "RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text and "/srv/keys" not in caplog.text
    assert list(scratch.iterdir()) == []


def test_the_report_is_empty_when_it_cannot_be_rendered(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import metacheck.report.report as report

    def fail(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("no template")

    monkeypatch.setattr(report, "render_module_outputs", fail)
    r = client.post("/package/check", files=upload(zip_bytes()))
    assert r.status_code == 200
    assert r.json()["report_html"] == ""
    assert {row["check"] for row in r.json()["checks"]} >= CHECKS


# -- what a package's names and contents may do in the report ------------------------------

#: a package whose codebook's descriptions hold markup
MARKUP_CODEBOOK = {
    **PACKAGE,
    "study/data/codebook.csv": (
        "variable,description\n"
        "id,<b onmouseover=alert(1)>participant</b>\n"
        'score,<a href="javascript:alert(2)">the score</a>\n'
    ),
}


@pytest.fixture
def layout(request: pytest.FixtureRequest) -> str:
    """Set the type of report for one test: the checklist (the default) or the full report."""
    from metacheck.report.blocks import report_type

    return report_type(request.param)


#: the two layouts, each with the scripts of its own page
LAYOUTS = pytest.mark.parametrize(
    ("layout", "scripts"), [("checklist", 0), ("full", 1)], indirect=["layout"]
)


@LAYOUTS
@pytest.mark.usefixtures("layout")
def test_a_codebooks_markup_is_shown_not_run_in_the_report(
    client: TestClient, scripts: int
) -> None:
    from tests.report.page_safety import look

    r = client.post("/package/check", files=upload(zip_bytes(MARKUP_CODEBOOK)))
    assert r.status_code == 200
    page = look(r.json()["report_html"])
    assert page.problems == []
    assert page.scripts == scripts
    assert "<b onmouseover=alert(1)>participant" in page.text


@pytest.mark.skipif(sys.platform == "win32", reason='a Windows file name cannot hold < > or "')
@LAYOUTS
@pytest.mark.usefixtures("layout")
def test_file_names_with_markup_are_shown_not_run_in_the_report(
    client: TestClient, scripts: int
) -> None:
    from tests.report.page_safety import look

    members = {
        **MARKUP_CODEBOOK,
        "study/data/<img src=x onerror=alert(3)>.csv": "id\n1\n",
        "study/data/[x]{onclick=alert(4)}.csv": "id\n1\n",
    }
    r = client.post("/package/check", files=upload(zip_bytes(members)))
    assert r.status_code == 200
    page = look(r.json()["report_html"])
    assert page.problems == []
    assert page.scripts == scripts
    assert "<img src=x onerror=alert(3)>.csv" in page.text


#: a package whose data files each get a tab of the report
TABBED = {
    **PACKAGE,
    "study/data/a.csv": "id\n1\n",
    "study/data/b.csv": "id\n1\n",
    "study/data/c.csv": "id\n1\n",
}


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows file name cannot hold < or >")
@pytest.mark.parametrize(
    "name",
    [
        "<b>x.csv",
        "<i>x.csv",
        "<b style=color:transparent>x.csv",
        "<a href=http:evil.example>LOGIN HERE.csv",
        "![i](http:evil.example).csv",
    ],
)
@pytest.mark.parametrize("layout", ["checklist", "full"], indirect=True)
def test_markup_left_open_in_a_file_name_does_not_take_in_the_report(
    client: TestClient, name: str, layout: str
) -> None:
    from tests.report.page_safety import look, tabsets, wrapped

    def report(extra: str) -> str:
        members = {**TABBED, f"study/data/{extra}": "id\n1\n"}
        r = client.post("/package/check", files=upload(zip_bytes(members)))
        assert r.status_code == 200
        return str(r.json()["report_html"])

    benign = report("x.csv")
    html = report(name)
    # the tabs and panes the page's script finds are those of a package without the markup,
    # and no tab or table is inside an element the name opened
    assert tabsets(html) == tabsets(benign)
    assert bool(tabsets(html)) == (layout == "full")  # the checklist has headings for tabs
    assert wrapped(html) == wrapped(benign) == 0
    page = look(html)
    assert page.problems == []  # nothing loads: a markdown image is text too
    assert name in page.text


# -- METACHECK_PACKAGE_LINKS=off -----------------------------------------------------------------


@pytest.mark.parametrize("value", ["off", "OFF", "false", "0", "no"])
def test_package_links_off_refuses_links_on_check_but_allows_uploads(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.delenv("PYTACHECK_API_KEY", raising=False)
    monkeypatch.delenv("METACHECK_API_KEY", raising=False)
    monkeypatch.setenv("METACHECK_PACKAGE_LINKS", value)
    c = TestClient(create_app())
    secret_link = "https://github.com/secret-org/secret-repo"
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        r = c.post("/package/check", data={"link": secret_link})
        r_engine = c.post("/package/check", data={"link": secret_link, "engine": "r"})
    assert router.calls.call_count == 0
    for resp in (r, r_engine):
        assert resp.status_code == 400
        body = resp.json()
        assert body["code"] == "refused_link"
        assert secret_link not in body["error"]
    # archive uploads still succeed
    up = c.post("/package/check", files=upload(zip_bytes()))
    assert up.status_code == 200
    assert up.json()["name"] == "study"


# -- POST /package/fetch -------------------------------------------------------------------------


def test_package_fetch_returns_archive_bytes_and_source_headers(
    fetch_client: TestClient, scratch: Path, hermetic_link: None
) -> None:
    client = fetch_client
    payload = zip_bytes()
    with respx.mock(assert_all_called=False) as router:
        api = _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        _pinned(router, CODELOAD).respond(
            200, content=payload, headers={"content-type": "application/zip"}
        )
        r = client.post("/package/fetch", data={"link": "https://github.com/o/repo"})
    assert r.status_code == 200, r.text
    assert r.content == payload
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["x-package-name"] == "repo"
    assert r.headers["x-package-host"] == "github"
    assert r.headers["x-package-canonical-link"] == "https://github.com/o/repo"
    assert r.headers["x-package-ref"] == "main"
    assert r.headers["x-package-size"] == str(len(payload))
    assert r.headers["x-package-filename"] == "repo.zip"
    assert "x-package-truncated-files" not in r.headers
    assert "authorization" not in api.calls[0].request.headers
    assert list(scratch.iterdir()) == []


def test_package_fetch_reports_explicit_ref_and_omits_ref_when_unknown(
    fetch_client: TestClient, hermetic_link: None
) -> None:
    client = fetch_client
    payload = zip_bytes()
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, "https://api.github.com/repos/o/repo/zipball/v2.0").respond(
            200, content=payload
        )
        r_gh = client.post("/package/fetch", data={"link": "https://github.com/o/repo/tree/v2.0"})
    assert r_gh.status_code == 200
    assert r_gh.headers["x-package-ref"] == "v2.0"

    with respx.mock(assert_all_called=False) as router:
        _pinned(
            router, "https://files.osf.io/v1/resources/abc12/providers/osfstorage/?zip="
        ).respond(200, content=payload)
        r_osf = client.post("/package/fetch", data={"link": "https://osf.io/abc12/"})
    assert r_osf.status_code == 200
    assert r_osf.headers["x-package-host"] == "osf"
    assert r_osf.headers["x-package-canonical-link"] == "https://osf.io/abc12"
    assert "x-package-ref" not in r_osf.headers


def test_package_fetch_zenodo_fallback_sets_truncated_header(
    fetch_client: TestClient, scratch: Path, hermetic_link: None
) -> None:
    client = fetch_client
    archive_url = "https://zenodo.org/api/records/555/files-archive"
    files_url = "https://zenodo.org/api/records/555/files"
    entries = [
        {
            "key": f"f{i:02d}.txt",
            "size": 3,
            "links": {"content": f"https://zenodo.org/api/records/555/files/f{i:02d}.txt/content"},
        }
        for i in range(ZENODO_MAX_FILES + 3)
    ]
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(200, json={"entries": entries})
        for i in range(ZENODO_MAX_FILES):
            _pinned(router, entries[i]["links"]["content"]).respond(200, content=b"abc")
        r = client.post("/package/fetch", data={"link": "https://zenodo.org/records/555"})
    assert r.status_code == 200, r.text
    assert r.headers["x-package-host"] == "zenodo"
    assert r.headers["x-package-canonical-link"] == "https://zenodo.org/records/555"
    assert r.headers["x-package-filename"] == "zenodo-555.zip"
    assert r.headers["x-package-truncated-files"] == str(ZENODO_MAX_FILES)
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert len(zf.namelist()) == ZENODO_MAX_FILES
    assert list(scratch.iterdir()) == []


def test_package_fetch_scratch_is_removed_when_the_body_is_never_sent(tmp_path: Path) -> None:
    import asyncio

    from starlette.requests import ClientDisconnect

    from metacheck.api import app as app_module

    folder = tmp_path / "pytacheck-fetch-x"
    folder.mkdir()
    archive = folder / "repo.zip"
    archive.write_bytes(zip_bytes())
    released: list[str] = []
    response = app_module._ScratchFileResponse(
        archive,
        str(folder),
        media_type="application/zip",
        headers={},
        release=lambda: released.append("slot"),
    )

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        raise OSError("the client is gone")  # before the first byte of the body

    scope = {"type": "http", "method": "POST", "asgi": {"version": "3.0", "spec_version": "2.4"}}
    with pytest.raises((OSError, ClientDisconnect)):  # Starlette may say it in its own words
        asyncio.run(response(scope, receive, send))
    assert not folder.exists()
    assert released == ["slot"]  # the request's slot is given back with the scratch copy


def test_package_fetch_never_unpacks_the_archive(
    fetch_client: TestClient, monkeypatch: pytest.MonkeyPatch, hermetic_link: None
) -> None:
    client = fetch_client
    import metacheck.datapackage._open as open_mod

    def forbid_unpack(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("/package/fetch must never unpack archives")

    monkeypatch.setattr(open_mod, "unpack_package", forbid_unpack)
    monkeypatch.setattr(open_mod, "open_package", forbid_unpack)
    # a zip bomb still downloads cleanly through /package/fetch without unpacking
    bomb = zip_bytes({"repo/zeros.bin": "\0" * (20 * 1024 * 1024)})
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(200, content=bomb)
        r = client.post("/package/fetch", data={"link": "https://github.com/o/repo"})
    assert r.status_code == 200
    assert r.content == bomb


def test_package_fetch_requires_auth_and_works_when_package_links_off(
    monkeypatch: pytest.MonkeyPatch, hermetic_link: None
) -> None:
    monkeypatch.setenv("PYTACHECK_API_KEY", KEY)
    monkeypatch.setenv("METACHECK_PACKAGE_LINKS", "off")
    monkeypatch.setenv("METACHECK_PACKAGE_FETCH", "on")
    c = TestClient(create_app())
    assert c.post("/package/fetch", data={"link": "https://github.com/o/repo"}).status_code == 401
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(200, content=zip_bytes())
        r = c.post(
            "/package/fetch",
            data={"link": "https://github.com/o/repo"},
            headers={"Authorization": f"Bearer {KEY}"},
        )
    assert r.status_code == 200


def test_package_fetch_honors_max_checks_semaphore(
    monkeypatch: pytest.MonkeyPatch, hermetic_link: None
) -> None:
    monkeypatch.setenv("METACHECK_API_KEY", KEY)
    monkeypatch.setenv("METACHECK_PACKAGE_FETCH", "on")
    monkeypatch.setenv("PYTACHECK_API_MAX_CHECKS", "1")
    app = create_app()
    assert app.state.max_checks == 1

    import metacheck.datapackage._remote as remote

    active = 0
    peak = 0
    lock = threading.Lock()
    real_fetch = remote.fetch_archive_info

    def tracked(*args: Any, **kwargs: Any) -> Any:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.15)
        try:
            return real_fetch(*args, **kwargs)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(remote, "fetch_archive_info", tracked)
    payload = zip_bytes()
    results: list[int] = []
    with respx.mock(assert_all_called=False) as router, TestClient(app, headers=AUTH) as c:
        _pinned(router, GITHUB_API).respond(200, content=payload)

        def call() -> None:
            r = c.post("/package/fetch", data={"link": "https://github.com/o/repo"})
            results.append(r.status_code)

        t1, t2 = threading.Thread(target=call), threading.Thread(target=call)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
    assert results == [200, 200]
    assert peak == 1


def test_package_fetch_stops_on_client_disconnect(
    scratch: Path, monkeypatch: pytest.MonkeyPatch, hermetic_link: None
) -> None:
    monkeypatch.setenv("METACHECK_API_KEY", KEY)
    monkeypatch.setenv("METACHECK_PACKAGE_FETCH", "on")
    app = create_app()

    started = threading.Event()
    sent: list[int] = []

    def slow_stream() -> Iterator[bytes]:  # 4 seconds in all
        started.set()
        for i in range(40):
            sent.append(i)
            yield b"PK\x03\x04" + b"\0" * 1024
            time.sleep(0.1)

    async def run_asgi() -> tuple[int | None, bytes]:
        body = b"link=https%3A%2F%2Fgithub.com%2Fo%2Frepo"
        sent_body = False
        disconnect = asyncio.Event()

        async def receive() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        status_seen: int | None = None
        chunks = bytearray()

        async def send(msg: dict[str, Any]) -> None:
            nonlocal status_seen
            if msg["type"] == "http.response.start":
                status_seen = msg["status"]
            elif msg["type"] == "http.response.body":
                chunks.extend(msg.get("body", b""))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/package/fetch",
            "raw_path": b"/package/fetch",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/x-www-form-urlencoded"),
                (b"content-length", str(len(body)).encode()),
                (b"authorization", f"Bearer {KEY}".encode()),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }

        async def trigger_disconnect() -> None:
            while not started.is_set():
                await asyncio.sleep(0.05)
            disconnect.set()

        with respx.mock(assert_all_called=False) as router:
            _pinned(router, GITHUB_API).respond(200, content=slow_stream())
            task = asyncio.create_task(app(scope, receive, send))
            trig = asyncio.create_task(trigger_disconnect())
            await asyncio.wait_for(task, timeout=5.0)
            await trig
        return status_seen, bytes(chunks)

    status, _raw = asyncio.run(run_asgi())
    assert status == 503
    assert len(sent) < 40  # stopped while the body was still arriving
    assert list(scratch.iterdir()) == []


# -- classified 400 error codes and no link.url leak across both routes --------------------------


@pytest.mark.parametrize("route", ["/package/fetch", "/package/check"])
@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("not_found", "not_found"),
        ("private", "private"),
        ("too_large", "too_large"),
        ("not_archive", "not_archive"),
        ("host_limit", "host_limit"),
        ("unreachable", "unreachable"),
        ("refused_link_bad_host", "refused_link"),
        ("refused_link_redirect", "refused_link"),
    ],
)
def test_classified_400_codes_and_no_link_leak_on_both_routes(
    client: TestClient,
    fetch_client: TestClient,
    hermetic_link: None,
    caplog: pytest.LogCaptureFixture,
    route: str,
    scenario: str,
    expected_code: str,
) -> None:
    secret_repo = "https://github.com/private-org-xyz/secret-study-999"
    api_url = "https://api.github.com/repos/private-org-xyz/secret-study-999/zipball"
    link = (
        "https://evil-host-999.example/secret-path"
        if scenario == "refused_link_bad_host"
        else secret_repo
    )

    with (
        caplog.at_level(logging.DEBUG, logger="pytacheck"),
        respx.mock(assert_all_called=False) as router,
    ):
        if scenario == "not_found":
            _pinned(router, api_url).respond(404)
        elif scenario == "private":
            _pinned(router, api_url).respond(403)
        elif scenario == "too_large":
            _pinned(router, api_url).respond(
                200, content=b"PK\x03\x04", headers={"content-length": str(10**12)}
            )
        elif scenario == "not_archive":
            _pinned(router, api_url).respond(
                200, content=b"<html>nope</html>", headers={"content-type": "text/html"}
            )
        elif scenario == "host_limit":
            _pinned(router, api_url).respond(403, headers={"x-ratelimit-remaining": "0"})
        elif scenario == "unreachable":
            _pinned(router, api_url).mock(side_effect=httpx.ConnectError("down"))
        elif scenario == "refused_link_redirect":
            _pinned(router, api_url).respond(
                302, headers={"location": "https://evil.example/archive.zip"}
            )
        r = (fetch_client if route == "/package/fetch" else client).post(route, data={"link": link})

    assert r.status_code == 400, r.text
    body = r.json()
    assert body["code"] == expected_code
    assert body["error"]
    assert "private-org-xyz" not in body["error"]
    assert "secret-study-999" not in body["error"]
    assert "evil-host-999" not in body["error"]
    assert "private-org-xyz" not in caplog.text
    assert "secret-study-999" not in caplog.text
    assert "evil-host-999" not in caplog.text


def test_unpack_limit_code_on_package_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = dataclasses.replace(hosted_package.HOSTED, files=1)
    monkeypatch.setattr(hosted_package, "HOSTED", small)
    r = client.post("/package/check", files=upload(zip_bytes()))
    assert r.status_code == 400
    assert r.json()["code"] == "unpack_limit"


@pytest.mark.parametrize(
    "data",
    [
        None,
        {"link": "   "},
        {"link": ["https://github.com/o/a", "https://github.com/o/b"]},
    ],
)
def test_package_fetch_invalid_form_inputs_return_invalid_request(
    fetch_client: TestClient, data: dict[str, Any] | None
) -> None:
    r = fetch_client.post("/package/fetch", data=data)
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"
    assert r.json()["error"]


# -- METACHECK_PACKAGE_FETCH and the API key -------------------------------------------------------


@pytest.mark.parametrize("value", [None, "off", "0", "false", "no", "sometimes"])
def test_package_fetch_does_not_exist_unless_switched_on(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    monkeypatch.setenv("METACHECK_API_KEY", KEY)
    if value is None:
        monkeypatch.delenv("METACHECK_PACKAGE_FETCH", raising=False)
    else:
        monkeypatch.setenv("METACHECK_PACKAGE_FETCH", value)
    c = TestClient(create_app(), headers=AUTH)
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        r = c.post("/package/fetch", data={"link": "https://github.com/o/repo"})
    assert r.status_code == 404
    assert router.calls.call_count == 0
    assert c.post("/package/check", files=upload(zip_bytes())).status_code == 200


def test_package_fetch_is_refused_on_a_server_without_an_api_key(
    monkeypatch: pytest.MonkeyPatch, hermetic_link: None
) -> None:
    monkeypatch.delenv("PYTACHECK_API_KEY", raising=False)
    monkeypatch.delenv("METACHECK_API_KEY", raising=False)
    monkeypatch.setenv("METACHECK_PACKAGE_FETCH", "on")
    c = TestClient(create_app())
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        r = c.post("/package/fetch", data={"link": "https://github.com/o/repo"})
    assert r.status_code == 503
    assert r.json()["code"] == "no_api_key"
    assert router.calls.call_count == 0  # nothing was downloaded


def test_package_fetch_only_serves_the_fetch_and_health_routes(
    monkeypatch: pytest.MonkeyPatch, hermetic_link: None
) -> None:
    monkeypatch.setenv("METACHECK_API_KEY", KEY)
    monkeypatch.setenv("METACHECK_PACKAGE_FETCH", "only")
    c = TestClient(create_app())
    assert c.get("/health").status_code == 200
    # without the key every other path is refused as before, so it learns nothing
    assert c.post("/package/check", files=upload(zip_bytes())).status_code == 401
    for method, path in (("POST", "/package/check"), ("GET", "/paper/modules"), ("GET", "/docs")):
        assert c.request(method, path, headers=AUTH).status_code == 404, path
    payload = zip_bytes()  # once: a zip made in another second differs in its stamps
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(200, content=payload)
        r = c.post("/package/fetch", data={"link": "https://github.com/o/repo"}, headers=AUTH)
    assert r.status_code == 200
    assert r.content == payload


def test_package_fetch_slot_is_given_back_by_the_response_once_it_has_ended(
    monkeypatch: pytest.MonkeyPatch, hermetic_link: None
) -> None:
    from metacheck.api import app as app_module

    monkeypatch.setenv("METACHECK_API_KEY", KEY)
    monkeypatch.setenv("METACHECK_PACKAGE_FETCH", "on")
    monkeypatch.setenv("PYTACHECK_API_MAX_CHECKS", "1")
    held_while_sending: list[bool] = []
    slots: list[asyncio.Semaphore] = []

    class Watching(app_module._ScratchFileResponse):
        def __init__(self, *args: Any, release: Any = None, **kwargs: Any) -> None:
            super().__init__(*args, release=release, **kwargs)
            # the request's slot: the semaphore the release callback gives back
            cells = [cell.cell_contents for cell in release.__closure__ or ()]
            slots.extend(c for c in cells if isinstance(c, asyncio.Semaphore))

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            held_while_sending.append(slots[-1].locked())
            await super().__call__(scope, receive, send)

    monkeypatch.setattr(app_module, "_ScratchFileResponse", Watching)
    with respx.mock(assert_all_called=False) as router, TestClient(create_app(), headers=AUTH) as c:
        _pinned(router, GITHUB_API).respond(200, content=zip_bytes())
        for _ in range(2):  # a second request gets the one slot: it was given back
            r = c.post("/package/fetch", data={"link": "https://github.com/o/repo"})
            assert r.status_code == 200
    assert held_while_sending == [True, True]  # held while the answer was sent
    assert len(slots) == 2 and not slots[-1].locked()  # and given back after it


def test_package_fetch_keeps_the_link_out_of_a_refusal(
    fetch_client: TestClient, monkeypatch: pytest.MonkeyPatch, scratch: Path
) -> None:
    import metacheck.datapackage._remote as remote

    link = "https://github.com/hidden-owner-77/hidden-repo-77"
    archive_url = "https://api.github.com/repos/hidden-owner-77/hidden-repo-77/zipball"

    def refuse(found: Any, *_args: Any, **_kwargs: Any) -> Any:
        raise PackageError(f"Nothing at {found.archive_url} (from {link})", code="not_found")

    monkeypatch.setattr(remote, "fetch_archive_info", refuse)
    r = fetch_client.post("/package/fetch", data={"link": link})
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == "not_found"
    assert "hidden-owner-77" not in body["error"] and "hidden-repo-77" not in body["error"]
    assert archive_url not in body["error"]
    assert list(scratch.iterdir()) == []


def test_header_values_lose_line_breaks_and_control_characters() -> None:
    from metacheck.api.app import _header_value

    assert _header_value("repo\r\nX-Injected: 1") == "repoX-Injected: 1"
    assert _header_value("a\x00b\tc\x1b[31md\x7fe\u00e9f") == "abc[31mdef"


def test_package_fetch_headers_carry_no_line_breaks_from_the_repository(
    fetch_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import metacheck.datapackage._remote as remote
    from metacheck.datapackage import RepositoryLink

    def fetched(found: Any, folder: Any, **_kwargs: Any) -> Any:
        path = Path(folder) / "repo.zip"
        path.write_bytes(zip_bytes())
        named = RepositoryLink(
            "github",
            "https://github.com/o/repo\r\nX-Injected: link",
            "repo\r\nX-Injected: name",
            found.archive_url,
        )
        return remote.FetchedArchive(
            path=path, link=named, size=path.stat().st_size, ref="main\nX-Injected: ref"
        )

    monkeypatch.setattr(remote, "fetch_archive_info", fetched)
    r = fetch_client.post("/package/fetch", data={"link": "https://github.com/o/repo"})
    assert r.status_code == 200
    assert "x-injected" not in r.headers
    assert r.headers["x-package-name"] == "repoX-Injected: name"
    assert r.headers["x-package-ref"] == "mainX-Injected: ref"
    assert r.headers["x-package-canonical-link"] == "https://github.com/o/repoX-Injected: link"
