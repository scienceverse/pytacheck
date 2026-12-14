"""4TU.ResearchData link parsing and fetching through the shared download pipeline."""

from __future__ import annotations

import hashlib
import io
import socket
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import respx

from metacheck import http
from metacheck.datapackage import (
    FOURTU_MAX_FILES,
    PackageError,
    fetch_archive_info,
    open_link,
    parse_link,
)
from metacheck.datapackage import _remote as remote
from metacheck.utils import local_options

PUBLIC = "145.94.234.10"
UUID_MAIN = "decee3aa-f7e7-4cbe-b320-15c0d3fc8504"
UUID_LEGACY = "04b25e70-ca3e-489f-9510-36385c1a4104"
UUID_BARE = "ce413614-1c82-4e81-90c0-323aa7d2fabd"


def _pinned(router: respx.MockRouter, url: str, ip: str = PUBLIC) -> respx.Route:
    parts = urlsplit(url)
    host = parts.hostname or ""
    pinned_host = f"[{ip}]" if ":" in ip else ip
    return router.get(parts._replace(netloc=pinned_host).geturl(), headers__contains={"host": host})


def _zip_bytes(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return buf.getvalue()


def _md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


@pytest.fixture(autouse=True)
def hermetic(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in (
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
        "HTTP_PROXY",
        "http_proxy",
        "RESEARCHDATA4TU_PAT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "")

    def getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    http.close_client()
    with local_options({"metacheck.researchdata4tu.pat": None}):
        yield
    http.close_client()


@pytest.mark.parametrize(
    ("text", "archive_url", "ref"),
    [
        (
            f"https://data.4tu.nl/datasets/{UUID_MAIN}",
            f"https://data.4tu.nl/v2/articles/{UUID_MAIN}",
            None,
        ),
        (
            f"https://data.4tu.nl/datasets/{UUID_MAIN}/2",
            f"https://data.4tu.nl/v2/articles/{UUID_MAIN}/versions/2",
            "v2",
        ),
        (
            "https://data.4tu.nl/articles/16766929",
            "https://data.4tu.nl/v2/articles/16766929",
            None,
        ),
        (
            "https://data.4tu.nl/articles/16766929/2",
            "https://data.4tu.nl/v2/articles/16766929/versions/2",
            "v2",
        ),
        (
            "https://data.4tu.nl/articles/_/16766929",
            "https://data.4tu.nl/v2/articles/16766929",
            None,
        ),
        (
            # Version 100 must not be mistaken for an article ID by digit length.
            "https://data.4tu.nl/articles/_/16766929/100",
            "https://data.4tu.nl/v2/articles/16766929/versions/100",
            "v100",
        ),
        (
            "https://data.4tu.nl/articles/dataset/Some_title/16766929",
            "https://data.4tu.nl/v2/articles/16766929",
            None,
        ),
        (
            "https://data.4tu.nl/articles/dataset/2020/16766929/2",
            "https://data.4tu.nl/v2/articles/16766929/versions/2",
            "v2",
        ),
        (
            "https://data.4tu.nl/articles/software/my_tool/16766929/1",
            "https://data.4tu.nl/v2/articles/16766929/versions/1",
            "v1",
        ),
        (
            "https://data.4tu.nl/v2/articles/16766929/versions/3",
            "https://data.4tu.nl/v2/articles/16766929/versions/3",
            "v3",
        ),
        (
            "https://doi.org/10.4121/16766929.v2",
            "https://data.4tu.nl/v2/articles/16766929/versions/2",
            "v2",
        ),
        (
            "10.4121/16766929.v2",
            "https://data.4tu.nl/v2/articles/16766929/versions/2",
            "v2",
        ),
        (
            f"doi:10.4121/{UUID_BARE}",
            f"https://data.4tu.nl/v2/articles/{UUID_BARE}",
            None,
        ),
        (
            f"10.4121/{UUID_BARE}.v1",
            f"https://data.4tu.nl/v2/articles/{UUID_BARE}/versions/1",
            "v1",
        ),
        (
            f"https://doi.org/10.4121/uuid:{UUID_LEGACY}",
            f"https://doi.org/api/handles/10.4121%2Fuuid%3A{UUID_LEGACY}?type=URL",
            None,
        ),
        (
            f"https://data.4tu.nl/doi/10.4121/uuid:{UUID_LEGACY}",
            f"https://doi.org/api/handles/10.4121%2Fuuid%3A{UUID_LEGACY}?type=URL",
            None,
        ),
        (
            f"https://data.4tu.nl/file/{UUID_MAIN}/bundle.zip",
            f"https://data.4tu.nl/file/{UUID_MAIN}/bundle.zip",
            None,
        ),
    ],
)
def test_parse_fourtu_links_and_versions(text: str, archive_url: str, ref: str | None) -> None:
    link = parse_link(text)
    assert link.kind == "4tu"
    assert link.host_name == "4TU.ResearchData"
    assert link.archive_url == archive_url
    assert link.ref == ref


@pytest.mark.parametrize(
    "bad",
    [
        "https://data.4tu.nl/search?q=wind",
        "https://data.4tu.nl/datasets/not-a-uuid",
        f"https://data.4tu.nl/datasets/{UUID_MAIN}/edit",
        f"https://data.4tu.nl/my/datasets/{UUID_MAIN}/edit",
        "https://data.4tu.nl/articles/dataset/2020",
        "https://data.4tu.nl/articles/_/some_title/16766929",
        "https://doi.org/10.4121/16766929.v0",
        f"https://data.4tu.nl/datasets/{UUID_MAIN}/0",
        "https://data.4tu.nl/articles/16766929/²",
        f"https://data.4tu.nl/datasets/{UUID_MAIN}/²",
    ],
)
def test_refused_fourtu_links(bad: str) -> None:
    with pytest.raises(PackageError) as exc_info:
        parse_link(bad)
    assert exc_info.value.code == "refused_link"


def test_real_tue_oversized_4tu_record_fails_before_download(tmp_path: Path) -> None:
    """Reproduces the TU/e 2.89 GB 4TU dataset: fails fast as too_large, never downloads."""
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_MAIN}"
    file_url = f"https://data.4tu.nl/file/{UUID_MAIN}/f1111111-1111-1111-1111-111111111111"
    payload = {
        "id": None,
        "uuid": UUID_MAIN,
        "title": "Experimental data for the publication: Electric Forces on Conducting Spheres",
        "doi": f"10.4121/{UUID_MAIN}.v1",
        "version": 1,
        "is_embargoed": False,
        "is_confidential": False,
        "is_metadata_record": False,
        "files": [
            {
                "uuid": "f1111111-1111-1111-1111-111111111111",
                "name": "20260304 conducting sphere in high-voltage gaps.zip",
                "size": 2_888_401_416,
                "is_link_only": False,
                "is_incomplete": False,
                "download_url": file_url,
            }
        ],
    }
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(200, json=payload)
        dl = _pinned(router, file_url).respond(200, content=b"PK\x03\x04")
        with pytest.raises(PackageError, match="more than") as exc_info:
            fetch_archive_info(
                parse_link(f"https://data.4tu.nl/datasets/{UUID_MAIN}"),
                tmp_path,
                max_bytes=500 * 1024 * 1024,
            )
    assert exc_info.value.code == "too_large"
    assert not dl.called
    assert list(tmp_path.iterdir()) == []


def test_fourtu_single_archive_streams_directly_and_verifies_md5(tmp_path: Path) -> None:
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    file_url = f"https://data.4tu.nl/file/{UUID_BARE}/f001"
    archive = _zip_bytes({"README.md": "# Study\n", "data/raw.csv": "x\n1\n"})
    payload = {
        "uuid": UUID_BARE,
        "version": 2,
        "doi": f"10.4121/{UUID_BARE}.v2",
        "files": [
            {
                "name": "package.zip",
                "size": len(archive),
                "is_link_only": False,
                "download_url": file_url,
                "computed_md5": _md5(archive),
            }
        ],
    }
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(200, json=payload)
        _pinned(router, file_url).respond(
            200, content=archive, headers={"content-type": "application/zip"}
        )
        with open_link(f"https://data.4tu.nl/datasets/{UUID_BARE}") as pkg:
            prov = pkg.provenance()
            assert prov.repository_kind == "4tu"
            assert prov.resolved_ref == "v2"
            assert prov.requested_ref is None
            assert prov.declared_files == 1
            assert prov.fetched_files == 1
            assert prov.incomplete is False
            assert sorted(pkg.files()["rel"]) == ["README.md", "data/raw.csv"]

    # Checksum mismatch fails cleanly.
    payload["files"][0]["computed_md5"] = "0" * 32
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(200, json=payload)
        _pinned(router, file_url).respond(
            200, content=archive, headers={"content-type": "application/zip"}
        )
        with pytest.raises(PackageError, match="checksum") as exc_info:
            fetch_archive_info(parse_link(f"https://data.4tu.nl/datasets/{UUID_BARE}"), tmp_path)
    assert exc_info.value.code == "unreachable"
    assert list(tmp_path.iterdir()) == []


def test_fourtu_multifile_handles_skipped_entries_collisions_html_and_caller_dir(
    tmp_path: Path,
) -> None:
    # A pre-existing directory named fourtu-staging must never be touched or removed.
    existing = tmp_path / "fourtu-staging"
    existing.mkdir()
    sentinel = existing / "keep.txt"
    sentinel.write_text("do not delete", encoding="utf-8")

    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    u1 = f"https://data.4tu.nl/file/{UUID_BARE}/1"
    u2 = f"https://data.4tu.nl/file/{UUID_BARE}/2"
    u3 = f"https://data.4tu.nl/file/{UUID_BARE}/3"
    u4 = f"https://data.4tu.nl/file/{UUID_BARE}/4"
    b1, b2, b3, b4 = b"# Study\n", b"a\n1\n", b"a\n2\n", b"<html><body>Report</body></html>"
    payload = {
        "uuid": UUID_BARE,
        "doi": f"10.4121/{UUID_BARE}.v3",
        "files": [
            {
                "name": "README.md",
                "size": "not-a-number",
                "download_url": u1,
                "computed_md5": _md5(b1),
            },
            {"name": "data.csv", "size": len(b2), "download_url": u2, "computed_md5": _md5(b2)},
            {"name": "data.csv", "size": len(b3), "download_url": u3, "computed_md5": _md5(b3)},
            {"name": "report.html", "size": len(b4), "download_url": u4, "computed_md5": _md5(b4)},
            {"name": "external.mp4", "is_link_only": True, "download_url": "https://example.com/v"},
            {
                "name": "uploading.bin",
                "is_incomplete": True,
                "download_url": f"https://data.4tu.nl/file/{UUID_BARE}/6",
            },
        ],
    }
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(200, json=payload)
        _pinned(router, u1).respond(200, content=b1)
        _pinned(router, u2).respond(200, content=b2)
        _pinned(router, u3).respond(200, content=b3)
        _pinned(router, u4).respond(200, content=b4, headers={"content-type": "text/html"})
        fetched = fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)

    assert sentinel.read_text(encoding="utf-8") == "do not delete"
    assert fetched.ref == "v3"
    assert fetched.declared_files == 6
    assert fetched.fetched_files == 4
    assert fetched.truncated_files is None
    assert fetched.skipped_remote == (
        "external.mp4 (external link only)",
        "uploading.bin (incomplete on repository)",
    )
    with zipfile.ZipFile(fetched.path) as zf:
        assert sorted(zf.namelist()) == ["README.md", "data.csv", "data_2.csv", "report.html"]


def test_fourtu_multifile_rejects_html_error_page_for_non_html_file(tmp_path: Path) -> None:
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    u1 = f"https://data.4tu.nl/file/{UUID_BARE}/1"
    payload = {
        "uuid": UUID_BARE,
        "version": 1,
        "files": [{"name": "data.csv", "size": 20, "download_url": u1}],
    }
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(200, json=payload)
        _pinned(router, u1).respond(
            200,
            content=b"<html><body>502 Bad Gateway</body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
        )
        with pytest.raises(PackageError, match="web page") as exc_info:
            fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)
    assert exc_info.value.code == "not_archive"
    assert list(tmp_path.iterdir()) == []


def test_fourtu_legacy_uuid_resolves_via_doi_handle_without_sending_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESEARCHDATA4TU_PAT", "secret-4tu-token")
    handle_url = f"https://doi.org/api/handles/10.4121%2Fuuid%3A{UUID_LEGACY}?type=URL"
    article_url = "https://data.4tu.nl/v2/articles/12675218/versions/1"
    file_url = "https://data.4tu.nl/file/12675218/f1"
    with respx.mock(assert_all_called=False) as router:
        handle_route = _pinned(router, handle_url).respond(
            200,
            json={
                "responseCode": 1,
                "values": [
                    {"type": "URL", "data": {"value": "https://data.4tu.nl/articles/_/12675218/1"}}
                ],
            },
        )
        api_route = _pinned(router, article_url).respond(
            200,
            json={
                "id": 12675218,
                "version": 1,
                "doi": "10.4121/12675218.v1",
                "files": [{"name": "README.md", "size": 5, "download_url": file_url}],
            },
        )
        _pinned(router, file_url).respond(200, content=b"hello")
        fetched = fetch_archive_info(
            parse_link(f"https://doi.org/10.4121/uuid:{UUID_LEGACY}"),
            tmp_path / "with_creds",
            credentials=True,
        )
        assert "authorization" not in handle_route.calls[0].request.headers
        assert api_route.calls[0].request.headers["authorization"] == "token secret-4tu-token"
        assert fetched.ref == "v1"
        assert fetched.requested_ref is None

        # Shared server (credentials=False) sends no token anywhere.
        fetch_archive_info(
            parse_link(f"https://doi.org/10.4121/uuid:{UUID_LEGACY}"),
            tmp_path / "no_creds",
            credentials=False,
        )
        assert "authorization" not in api_route.calls[1].request.headers


def test_fourtu_legacy_handle_redirect_off_doi_org_is_refused(tmp_path: Path) -> None:
    handle_url = f"https://doi.org/api/handles/10.4121%2Fuuid%3A{UUID_LEGACY}?type=URL"
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, handle_url).respond(302, headers={"location": "https://example.com/x"})
        other = router.get("https://example.com/x").respond(200, json={"responseCode": 1})
        with pytest.raises(PackageError, match="not allowed to fetch from") as exc_info:
            fetch_archive_info(parse_link(f"10.4121/uuid:{UUID_LEGACY}"), tmp_path)
    assert exc_info.value.code == "refused_link"
    assert not other.called


def test_fourtu_pinned_version_not_found_and_mismatch_fail_explicitly(tmp_path: Path) -> None:
    v2_url = "https://data.4tu.nl/v2/articles/16766929/versions/2"
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, v2_url).respond(404)
        with pytest.raises(PackageError, match="version v2") as exc_info:
            fetch_archive_info(parse_link("10.4121/16766929.v2"), tmp_path)
    assert exc_info.value.code == "not_found"

    with respx.mock(assert_all_called=False) as router:
        _pinned(router, v2_url).respond(
            200,
            json={
                "id": 16766929,
                "version": 1,
                "files": [{"name": "a.csv", "download_url": "https://data.4tu.nl/file/1/1"}],
            },
        )
        with pytest.raises(PackageError, match="v1 instead of requested version v2") as exc_info:
            fetch_archive_info(parse_link("10.4121/16766929.v2"), tmp_path)
    assert exc_info.value.code == "not_found"


@pytest.mark.parametrize(
    ("payload", "expected_code", "match"),
    [
        ({"status": "maintenance"}, "unreachable", "maintenance"),
        ({"embargo_type": "article", "embargo_date": "2030-01-01"}, "private", "embargoed"),
        ({"is_embargoed": True, "files": []}, "private", "embargoed"),
        ({"is_confidential": True, "files": []}, "private", "embargoed"),
        ({"is_metadata_record": True, "files": []}, "not_archive", "metadata-only"),
        ({"files": []}, "not_archive", "no files"),
        ({"files": [{"name": "ext", "is_link_only": True}]}, "not_archive", "no downloadable"),
    ],
)
def test_fourtu_special_states_raise_typed_errors(
    payload: dict[str, Any], expected_code: str, match: str, tmp_path: Path
) -> None:
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(200, json=payload)
        with pytest.raises(PackageError, match=match) as exc_info:
            fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)
    assert exc_info.value.code == expected_code
    assert list(tmp_path.iterdir()) == []


def test_fourtu_expired_embargo_with_files_succeeds(tmp_path: Path) -> None:
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    file_url = f"https://data.4tu.nl/file/{UUID_BARE}/1"
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(
            200,
            json={
                "is_embargoed": False,
                "embargo_type": "file",
                "version": 1,
                "files": [{"name": "a.txt", "size": 3, "download_url": file_url}],
            },
        )
        _pinned(router, file_url).respond(200, content=b"abc")
        fetched = fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)
    assert fetched.path.is_file() and fetched.fetched_files == 1


def test_fourtu_caps_file_count_and_reports_truncation(tmp_path: Path) -> None:
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    files = [
        {
            "name": f"f{i:03d}.txt",
            "size": 4,
            "download_url": f"https://data.4tu.nl/file/{UUID_BARE}/f{i:03d}",
        }
        for i in range(FOURTU_MAX_FILES + 3)
    ]
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(200, json={"version": 1, "files": files})
        for i in range(FOURTU_MAX_FILES):
            _pinned(router, files[i]["download_url"]).respond(200, content=b"data")
        extra = _pinned(router, files[FOURTU_MAX_FILES]["download_url"]).respond(
            200, content=b"never"
        )
        fetched = fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)
    assert not extra.called
    assert fetched.truncated_files == FOURTU_MAX_FILES
    assert fetched.declared_files == FOURTU_MAX_FILES + 3
    assert fetched.fetched_files == FOURTU_MAX_FILES


def test_fourtu_metadata_response_is_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote, "_FOURTU_LISTING_MAX_BYTES", 500)
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    big = {"version": 1, "description": "x" * 1000, "files": []}
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(200, json=big)
        with pytest.raises(PackageError, match="file listing that is too large") as exc_info:
            fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)
    assert exc_info.value.code == "too_large"
    assert list(tmp_path.iterdir()) == []


def test_fourtu_works_through_package_fetch_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    from metacheck.api.app import create_app

    api_key = "k" * 40
    monkeypatch.setenv("METACHECK_PACKAGE_FETCH", "on")
    monkeypatch.setenv("METACHECK_API_KEY", api_key)
    monkeypatch.delenv("PYTACHECK_API_KEY", raising=False)
    monkeypatch.setenv("RESEARCHDATA4TU_PAT", "server-secret-must-not-leak")

    api_url = "https://data.4tu.nl/v2/articles/16766929/versions/2"
    file_url = "https://data.4tu.nl/file/16766929/f1"
    body = b"col\n1\n"
    app = create_app()
    with respx.mock(assert_all_called=False) as router:
        api_route = _pinned(router, api_url).respond(
            200,
            json={
                "id": 16766929,
                "version": 2,
                "doi": "10.4121/16766929.v2",
                "files": [
                    {
                        "name": "data.csv",
                        "size": len(body),
                        "download_url": file_url,
                        "computed_md5": _md5(body),
                    }
                ],
            },
        )
        _pinned(router, file_url).respond(200, content=body)
        with TestClient(app) as client:
            resp = client.post(
                "/package/fetch",
                headers={"Authorization": f"Bearer {api_key}"},
                data={"link": "https://doi.org/10.4121/16766929.v2"},
            )
    assert resp.status_code == 200
    assert resp.headers["x-package-host"] == "4tu"
    assert resp.headers["x-package-ref"] == "v2"
    assert "authorization" not in api_route.calls[0].request.headers
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        assert zf.namelist() == ["data.csv"]
        assert zf.read("data.csv") == body


@pytest.mark.parametrize("status", [204, 206])
def test_fourtu_rejects_non_200_file_responses(status: int, tmp_path: Path) -> None:
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    u1 = f"https://data.4tu.nl/file/{UUID_BARE}/1"
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(
            200,
            json={"version": 1, "files": [{"name": "a.csv", "size": 5, "download_url": u1}]},
        )
        _pinned(router, u1).respond(status, content=b"" if status == 204 else b"part")
        with pytest.raises(PackageError, match=str(status)) as exc_info:
            fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)
    assert exc_info.value.code == "unreachable"
    assert list(tmp_path.iterdir()) == []


def test_fourtu_rejects_disguised_html_octet_stream_and_supports_zip64(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api_url = f"https://data.4tu.nl/v2/articles/{UUID_BARE}"
    u1 = f"https://data.4tu.nl/file/{UUID_BARE}/1"

    def split_html() -> Iterator[bytes]:
        yield b"  <"
        yield b"html><body>Sign in</body></html>"

    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(
            200,
            json={"version": 1, "files": [{"name": "a.csv", "download_url": u1}]},
        )
        _pinned(router, u1).respond(
            200, content=split_html(), headers={"content-type": "application/octet-stream"}
        )
        with pytest.raises(PackageError, match="web page") as exc_info:
            fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)
    assert exc_info.value.code == "not_archive"
    assert list(tmp_path.iterdir()) == []

    # force_zip64=True prevents RuntimeError when member exceeds ZIP64_LIMIT.
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 4)
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, api_url).respond(
            200,
            json={"version": 1, "files": [{"name": "a.csv", "download_url": u1}]},
        )
        _pinned(router, u1).respond(200, content=b"col1,col2\n1,2\n")
        fetched = fetch_archive_info(parse_link(f"10.4121/{UUID_BARE}"), tmp_path)
    with zipfile.ZipFile(fetched.path) as zf:
        assert zf.read("a.csv") == b"col1,col2\n1,2\n"
