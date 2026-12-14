"""A data package named by a link: which links are understood, where a download may go, what it does."""

from __future__ import annotations

import io
import os
import socket
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
import respx

from metacheck import http
from metacheck.datapackage import (
    PACKAGE_ERROR_CODES,
    ZENODO_MAX_FILES,
    PackageError,
    check_package,
    fetch_archive,
    fetch_archive_info,
    is_link,
    open_link,
    parse_link,
)
from metacheck.datapackage import _remote as remote

PUBLIC = "140.82.112.3"


def _pinned(router: respx.MockRouter, url: str, ip: str = PUBLIC) -> respx.Route:
    """Mock a pinned GET request: URL rewritten to *ip* with ``Host`` set to the original host."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    pinned_host = f"[{ip}]" if ":" in ip else ip
    return router.get(parts._replace(netloc=pinned_host).geturl(), headers__contains={"host": host})


def _zip_bytes(members: dict[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in (
            members
            or {"repo-abc123/README.md": "# Study\n", "repo-abc123/data/a.csv": "a,b\n1,2\n"}
        ).items():
            zf.writestr(name, text)
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def hermetic(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No proxy (so that the address check is the one that runs), a public address for every
    name unless a test says otherwise, no token, and a fresh HTTP client under respx."""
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
    monkeypatch.delenv("GITHUB_PAT_GITHUB_COM", raising=False)
    monkeypatch.delenv("GITLAB_PAT", raising=False)
    monkeypatch.delenv("OSF_PAT", raising=False)
    monkeypatch.delenv("RESEARCHDATA4TU_PAT", raising=False)
    monkeypatch.setattr("metacheck.archives.github._TOKEN_CACHE", {"token": None})
    monkeypatch.setattr(socket, "getaddrinfo", lookup({}))
    http.close_client()
    yield
    http.close_client()


def lookup(table: dict[str, str]) -> Any:
    """A name lookup that answers from *table*, and with a public address for any other name."""

    def getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        address = table.get(host, PUBLIC)
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (address, 443))]

    return getaddrinfo


# -- reading a link -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind", "name", "archive"),
    [
        (
            "https://github.com/scienceverse/example-study",
            "github",
            "example-study",
            "https://api.github.com/repos/scienceverse/example-study/zipball",
        ),
        (
            "github.com/scienceverse/example-study.git",
            "github",
            "example-study",
            "https://api.github.com/repos/scienceverse/example-study/zipball",
        ),
        (
            "  <https://www.github.com/o/r/>  ",
            "github",
            "r",
            "https://api.github.com/repos/o/r/zipball",
        ),
        (
            "https://github.com/o/r/tree/v1.2",
            "github",
            "r",
            "https://api.github.com/repos/o/r/zipball/v1.2",
        ),
        (
            "https://github.com/o/r/tree/feature/new-data",
            "github",
            "r",
            "https://api.github.com/repos/o/r/zipball/feature/new-data",
        ),
        (
            "https://github.com/o/r/releases/tag/v3",
            "github",
            "r",
            "https://api.github.com/repos/o/r/zipball/v3",
        ),
        (
            "https://github.com/o/r/commit/0123abc",
            "github",
            "r",
            "https://api.github.com/repos/o/r/zipball/0123abc",
        ),
        (
            "https://github.com/o/r/issues/3",
            "github",
            "r",
            "https://api.github.com/repos/o/r/zipball",
        ),
        (
            "https://github.com/o/r/archive/refs/heads/main.zip",
            "github",
            "main",
            "https://github.com/o/r/archive/refs/heads/main.zip",
        ),
        (
            "https://github.com/o/r/releases/download/v1/data-v1.tar.gz",
            "github",
            "data-v1",
            "https://github.com/o/r/releases/download/v1/data-v1.tar.gz",
        ),
        (
            "https://gitlab.com/group/project",
            "gitlab",
            "project",
            "https://gitlab.com/api/v4/projects/group%2Fproject/repository/archive.zip",
        ),
        (
            "https://gitlab.com/group/sub/project.git",
            "gitlab",
            "project",
            "https://gitlab.com/api/v4/projects/group%2Fsub%2Fproject/repository/archive.zip",
        ),
        (
            "https://gitlab.com/group/project/-/tree/release/1.0",
            "gitlab",
            "project",
            "https://gitlab.com/api/v4/projects/group%2Fproject/repository/archive.zip?sha=release%2F1.0",
        ),
        (
            "https://gitlab.com/group/project/-/issues",
            "gitlab",
            "project",
            "https://gitlab.com/api/v4/projects/group%2Fproject/repository/archive.zip",
        ),
        (
            "https://osf.io/abc12/",
            "osf",
            "osf-abc12",
            "https://files.osf.io/v1/resources/abc12/providers/osfstorage/?zip=",
        ),
        (
            "osf.io/ABC12/files/osfstorage",
            "osf",
            "osf-abc12",
            "https://files.osf.io/v1/resources/abc12/providers/osfstorage/?zip=",
        ),
        (
            "https://zenodo.org/records/1234567",
            "zenodo",
            "zenodo-1234567",
            "https://zenodo.org/api/records/1234567/files-archive",
        ),
        (
            "https://zenodo.org/record/1234567#files",
            "zenodo",
            "zenodo-1234567",
            "https://zenodo.org/api/records/1234567/files-archive",
        ),
        (
            "https://zenodo.org/doi/10.5281/zenodo.1234567",
            "zenodo",
            "zenodo-1234567",
            "https://zenodo.org/api/records/1234567/files-archive",
        ),
        (
            "https://doi.org/10.5281/zenodo.7654321",
            "zenodo",
            "zenodo-7654321",
            "https://zenodo.org/api/records/7654321/files-archive",
        ),
        (
            "10.5281/zenodo.7654321",
            "zenodo",
            "zenodo-7654321",
            "https://zenodo.org/api/records/7654321/files-archive",
        ),
        (
            "doi:10.5281/ZENODO.7654321",
            "zenodo",
            "zenodo-7654321",
            "https://zenodo.org/api/records/7654321/files-archive",
        ),
        (
            "https://zenodo.org/records/123/files/study_data.zip?download=1",
            "zenodo",
            "study_data",
            "https://zenodo.org/records/123/files/study_data.zip?download=1",
        ),
    ],
)
def test_the_links_that_are_understood(
    text: str, kind: str, name: str, archive: str | None
) -> None:
    link = parse_link(text)
    assert (link.kind, link.name, link.archive_url) == (kind, name, archive)
    assert link.url.startswith("https://")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "no link"),
        ("my data", "spaces"),
        ("https://example.com/o/r", "not a repository this can fetch from"),
        ("https://github.com.evil.example/o/r", "not a repository this can fetch from"),
        ("https://evil.example/github.com/o/r", "not a repository this can fetch from"),
        ("https://user:pw@github.com/o/r", "login or a port"),
        ("https://github.com:8443/o/r", "login or a port"),
        ("https://127.0.0.1/o/r", "not a repository this can fetch from"),
        ("ftp://github.com/o/r", "not a web link"),
        ("https://github.com/secretorg", "owner and the repository"),
        ("https://github.com/o/r/blob/main/data.csv", "one file"),
        ("https://gitlab.com/onlyone", "group and the project"),
        ("https://osf.io/preprints/psyarxiv/abcde", "address of a project"),
        ("https://osf.io/search?q=x", "address of a project"),
        ("https://zenodo.org/communities/x", "published record"),
        ("https://zenodo.org/deposit/123", "published record"),
        ("https://doi.org/10.1000/xyz", "Zenodo DOI"),
    ],
)
def test_the_links_that_are_refused_say_why(text: str, message: str) -> None:
    with pytest.raises(PackageError, match=message) as exc_info:
        parse_link(text)
    assert exc_info.value.code == "refused_link"
    if text.startswith("http"):
        assert text not in str(exc_info.value)


def test_what_is_a_link() -> None:
    assert is_link("https://github.com/o/r") and is_link("  HTTP://x.org")
    assert not is_link("github.com/o/r") and not is_link("/home/me/data") and not is_link(None)
    assert not is_link(Path("https://x"))


# -- where a download may go ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com/x",  # not https
        "https://api.github.com:8443/x",  # not the default port
        "https://user@api.github.com/x",
        "https://127.0.0.1/x",  # an address, not a name
        "https://[::1]/x",
        "https://localhost/x",
        "https://db.internal/x",
        "https://printer.local/x",
        "https://169.254.169.254/latest/meta-data",
    ],
)
def test_a_hop_to_somewhere_that_is_not_a_repository_host_is_refused(url: str) -> None:
    with pytest.raises(PackageError, match="not allowed to fetch from") as exc_info:
        remote._check_hop(url, "github")
    assert exc_info.value.code == "refused_link"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.9",
        "192.168.1.1",
        "169.254.169.254",  # a cloud's metadata service
        "100.64.1.2",  # a tailnet or carrier-grade address
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fc00::5",
        "::ffff:10.0.0.1",  # a private address in IPv6's clothes
        "224.0.0.1",
    ],
)
def test_a_name_that_resolves_to_a_private_address_is_refused(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lookup({"codeload.github.com": address}))
    with pytest.raises(PackageError, match="not allowed to fetch from") as exc_info:
        remote._check_hop("https://codeload.github.com/o/r/zip/main", "github")
    assert exc_info.value.code == "refused_link"


def test_a_name_with_one_private_address_among_public_ones_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mixed(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", mixed)
    with pytest.raises(PackageError, match="not allowed") as exc_info:
        remote._check_hop("https://zenodo.org/api/records/1/files-archive", "zenodo")
    assert exc_info.value.code == "refused_link"


def test_a_public_name_passes_and_a_proxy_decides_for_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert remote._check_hop("https://codeload.github.com/o/r/zip/main", "github") == PUBLIC
    monkeypatch.setattr(socket, "getaddrinfo", lookup({"codeload.github.com": "10.0.0.1"}))
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    # under a proxy, DNS/IP checks are skipped for allowlisted hosts so the proxy decides
    assert remote._check_hop("https://codeload.github.com/o/r/zip/main", "github") is None
    # but a host outside the allowlist or a local name is still refused even with a proxy
    with pytest.raises(PackageError) as exc_info:
        remote._check_hop("https://internal.example/x", "github")
    assert exc_info.value.code == "refused_link"
    with pytest.raises(PackageError) as exc_info:
        remote._check_hop("https://localhost/x", "github")
    assert exc_info.value.code == "refused_link"


@pytest.mark.parametrize(
    ("kind", "url"),
    [
        ("github", "https://github.com/o/r/archive/refs/heads/main.zip"),
        ("github", "https://api.github.com/repos/o/r/zipball"),
        ("github", "https://codeload.github.com/o/r/legacy.zip/refs/heads/main"),
        ("github", "https://raw.githubusercontent.com/o/r/main/data.zip"),
        ("github", "https://release-assets.githubusercontent.com/asset.tar.gz"),
        ("github", "https://objects.githubusercontent.com/obj.zip"),
        ("gitlab", "https://gitlab.com/api/v4/projects/g%2Fp/repository/archive.zip"),
        ("osf", "https://osf.io/download/abc12/"),
        ("osf", "https://files.osf.io/v1/resources/abc12/providers/osfstorage/?zip="),
        ("osf", "https://files.de-1.osf.io/v1/resources/abc12/providers/osfstorage/?zip="),
        ("zenodo", "https://zenodo.org/api/records/12345/files-archive"),
        ("zenodo", "https://files.zenodo.org/records/12345/data.zip"),
        ("4tu", "https://data.4tu.nl/v2/articles/16766929"),
        ("4tu", "https://www.data.4tu.nl/datasets/decee3aa-f7e7-4cbe-b320-15c0d3fc8504"),
        ("4tu", "https://files.data.4tu.nl/file/abc/def"),
    ],
)
def test_per_kind_allowlist_accepts_permitted_hosts(kind: str, url: str) -> None:
    assert remote._check_hop(url, kind) == PUBLIC


@pytest.mark.parametrize(
    ("kind", "url"),
    [
        ("github", "https://example.com/o/r.zip"),
        ("github", "https://gitlab.com/g/p/archive.zip"),
        ("github", "https://githubusercontent.com/o/r.zip"),  # bare apex, not subdomain
        ("github", "https://evilgithub.com/o/r.zip"),
        ("gitlab", "https://codeload.github.com/o/r/zip/main"),
        ("gitlab", "https://sub.gitlab.com/archive.zip"),
        ("osf", "https://evil-osf.io/zip"),
        ("osf", "https://zenodo.org/api/records/1/files-archive"),
        ("zenodo", "https://codeload.github.com/o/r/zip/main"),
        ("zenodo", "https://evilzenodo.org/files-archive"),
        ("4tu", "https://doi.org/api/handles/10.4121/1"),
        ("4tu", "https://4tu.nl/file/1"),
        ("4tu", "https://evil-data.4tu.nl/file/1"),
        ("4tu", "https://zenodo.org/api/records/1/files-archive"),
    ],
)
def test_per_kind_allowlist_refuses_cross_host_or_unknown_hosts(kind: str, url: str) -> None:
    with pytest.raises(PackageError, match="not allowed to fetch from") as exc_info:
        remote._check_hop(url, kind)
    assert exc_info.value.code == "refused_link"


# -- the download -------------------------------------------------------------------------------


GITHUB_API = "https://api.github.com/repos/o/repo/zipball"
CODELOAD = "https://codeload.github.com/o/repo/legacy.zip/refs/heads/main"


def _github_ok(router: respx.MockRouter, body: bytes | None = None) -> respx.Route:
    _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
    return _pinned(router, CODELOAD).respond(
        200, content=body or _zip_bytes(), headers={"content-type": "application/zip"}
    )


def test_a_repository_is_downloaded_named_for_it_and_opened(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        _github_ok(router)
        with open_link("https://github.com/o/repo") as pkg:
            assert pkg.name == "repo" and pkg.source == "https://github.com/o/repo" and pkg.remote
            assert pkg.base == "repo-abc123"  # GitHub's wrapper folder is stepped into
            assert sorted(pkg.files()["rel"]) == ["README.md", "data/a.csv"]
            download = next(iter(Path(pkg.root).parents))
    assert not download.exists()  # everything is removed again


def test_the_download_reports_the_share_it_knows_and_none_it_does_not(tmp_path: Path) -> None:
    body = _zip_bytes()
    seen: list[tuple[float, str]] = []
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        _pinned(router, CODELOAD).respond(
            200,
            content=body,
            headers={"content-type": "application/zip", "content-length": str(len(body))},
        )
        with open_link("https://github.com/o/repo", progress=lambda f, t: seen.append((f, t))):
            pass
    # the whole announced size has arrived (not a number held back or made up), then unpacking
    assert seen[0][0] == 1.0 and seen[0][1].startswith("Downloading")
    assert seen[-1] == (0.0, "Unpacking the archive")
    seen.clear()
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        _pinned(router, CODELOAD).respond(
            200, content=body, headers={"content-type": "application/zip", "content-length": "x"}
        )
        with open_link("https://github.com/o/repo", progress=lambda f, t: seen.append((f, t))):
            pass
    assert [f for f, _ in seen] == [0.0, 0.0]  # a host that announces no size gives no share


def test_the_downloaded_file_is_named_for_the_package_by_what_it_is(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        data = b"hello"
        info = tarfile.TarInfo("README.md")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with respx.mock(assert_all_called=False) as router:
        _github_ok(router, buffer.getvalue())
        saved = fetch_archive(parse_link("https://github.com/o/repo"), tmp_path / "dl")
    assert saved.name == "repo.tar.gz" and saved.parent == tmp_path / "dl"
    assert not (tmp_path / "dl" / "download.part").exists()


def test_a_token_goes_to_the_hosts_own_api_only_and_not_at_all_on_a_shared_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_PAT_GITHUB_COM", "ghp_secret")
    monkeypatch.setattr("metacheck.archives.github._TOKEN_CACHE", {})
    link = parse_link("https://github.com/o/repo")
    with respx.mock(assert_all_called=False) as router:
        api = _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        storage = _pinned(router, CODELOAD).respond(200, content=_zip_bytes())
        fetch_archive(link, tmp_path / "a")
        assert api.calls[0].request.headers["authorization"] == "token ghp_secret"
        assert "authorization" not in storage.calls[0].request.headers  # not beyond the API host
        fetch_archive(link, tmp_path / "b", credentials=False)
        assert "authorization" not in api.calls[1].request.headers


def test_a_redirect_to_a_private_address_is_not_followed(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(
            302, headers={"location": "https://169.254.169.254/latest/meta-data/"}
        )
        meta = router.get("https://169.254.169.254/latest/meta-data/").respond(200, text="secret")
        with pytest.raises(PackageError, match="not allowed to fetch from") as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
        assert exc_info.value.code == "refused_link"
        assert not meta.called


def test_a_redirect_to_a_name_that_resolves_privately_or_to_plain_http_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lookup({"codeload.github.com": "10.9.9.9"}))
    link = parse_link("https://github.com/o/repo")
    for target in (
        "https://codeload.github.com/o/repo/zip/main",
        "https://evil.example/zip",
        "https://gitlab.com/g/p/archive.zip",
        "http://codeload.github.com/o/repo",
    ):
        with respx.mock(assert_all_called=False) as router:
            _pinned(router, GITHUB_API).respond(302, headers={"location": target})
            followed = router.get(target).respond(200, content=_zip_bytes())
            with pytest.raises(PackageError, match="not allowed to fetch from") as exc_info:
                fetch_archive(link, tmp_path)
            assert exc_info.value.code == "refused_link"
            assert not followed.called


def test_a_redirect_loop_ends(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(302, headers={"location": GITHUB_API})
        with pytest.raises(PackageError, match="in circles") as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
        assert exc_info.value.code == "unreachable"


@pytest.mark.parametrize(
    ("status", "headers", "message", "code"),
    [
        (404, {}, r"GitHub did not find the repository", "not_found"),
        (410, {}, "did not find", "not_found"),
        (403, {"x-ratelimit-remaining": "0"}, "limit on requests is used up", "host_limit"),
        (429, {}, "limit on requests is used up", "host_limit"),
        (403, {}, "private, or needs a login", "private"),
        (401, {}, "private, or needs a login", "private"),
        (500, {}, r"did not answer well \(500\)", "unreachable"),
    ],
)
def test_what_the_host_says_is_said_in_plain_words(
    status: int, headers: dict[str, str], message: str, code: str, tmp_path: Path
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(status, headers=headers)
        with pytest.raises(PackageError, match=message) as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    assert exc_info.value.code == code
    assert "https://github.com/o/repo" not in str(exc_info.value)


def test_a_busy_host_is_asked_again(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        route = _pinned(router, GITHUB_API).mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(429, headers={"retry-after": "1"}),
                httpx.Response(200, content=_zip_bytes()),
            ]
        )
        saved = fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
        assert route.call_count == 3 and saved.suffix == ".zip"


def test_a_stop_is_seen_as_the_body_arrives_not_once_a_mib_has(tmp_path: Path) -> None:
    sent: list[int] = []

    def body() -> Iterator[bytes]:
        for i in range(10):
            sent.append(i)
            yield b"PK\x03\x04" + b"\0" * 1024

    class Stopped(Exception):
        pass

    def check() -> None:
        if len(sent) >= 3:
            raise Stopped

    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(
            200, content=body(), headers={"content-type": "application/zip"}
        )
        with http.interruptible(check), pytest.raises(Stopped):
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    assert len(sent) == 3  # not the whole body first
    assert list(tmp_path.iterdir()) == []


def test_a_host_that_cannot_be_reached_is_a_plain_message(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        route = _pinned(router, GITHUB_API).mock(side_effect=httpx.ConnectError("no route"))
        with pytest.raises(PackageError, match="Could not reach GitHub") as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
        assert exc_info.value.code == "unreachable"
        assert route.call_count == remote.TRIES
    assert not (tmp_path / "download.part").exists()


V6 = "2606:50c0:8000::154"


def test_an_address_that_cannot_be_connected_to_hands_on_to_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def both(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (V6, 443, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", both)
    with respx.mock(assert_all_called=False) as router:
        over_v6 = _pinned(router, GITHUB_API, V6).mock(side_effect=httpx.ConnectError("no route"))
        _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        _pinned(router, CODELOAD, V6).mock(side_effect=httpx.ConnectTimeout("no answer"))
        _pinned(router, CODELOAD).respond(
            200, content=_zip_bytes(), headers={"content-type": "application/zip"}
        )
        saved = fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    assert saved.is_file() and over_v6.call_count == 1  # one attempt, two addresses


def test_a_name_that_does_not_resolve_is_looked_up_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = lookup({})
    calls: list[str] = []

    def flaky(host: str, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        calls.append(host)
        if len(calls) == 1:
            raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
        return answers(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", flaky)
    with respx.mock(assert_all_called=False) as router:
        _github_ok(router)
        saved = fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    assert saved.is_file() and calls[:2] == ["api.github.com", "api.github.com"]

    def down(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        calls.append("down")
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    calls.clear()
    monkeypatch.setattr(socket, "getaddrinfo", down)
    with pytest.raises(PackageError, match="Could not reach GitHub") as exc_info:
        fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    assert exc_info.value.code == "unreachable" and len(calls) == remote.TRIES


def test_the_pinned_connection_trusts_the_certificates_the_environment_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # like the shared client, which reads SSL_CERT_FILE because it trusts the environment
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "no-such-bundle.pem"))
    with pytest.raises(OSError):
        remote._pinned_client()
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    remote._pinned_client().close()


def test_a_web_page_or_a_file_that_is_no_archive_is_not_taken_for_one(tmp_path: Path) -> None:
    link = parse_link("https://github.com/o/repo")
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(
            200,
            content=b"<html>Sign in</html>",
            headers={"content-type": "text/html; charset=utf-8"},
        )
        with pytest.raises(PackageError, match="a web page, not an archive") as exc_info:
            fetch_archive(link, tmp_path)
        assert exc_info.value.code == "not_archive"
        assert link.url not in str(exc_info.value)
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(200, content=b"just some text " * 100)
        with pytest.raises(PackageError, match="did not give an archive") as exc_info:
            fetch_archive(link, tmp_path)
        assert exc_info.value.code == "not_archive"
        assert link.url not in str(exc_info.value)
    assert list(tmp_path.iterdir()) == []


def test_a_download_is_stopped_at_its_limit_whatever_the_host_announces(tmp_path: Path) -> None:
    link = parse_link("https://github.com/o/repo")
    big = b"PK\x03\x04" + os.urandom(200_000)  # incompressible, so its size is its own

    def unannounced() -> Iterator[bytes]:
        yield from (big[i : i + 50_000] for i in range(0, len(big), 50_000))

    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(200, content=unannounced())  # no length is announced
        with pytest.raises(PackageError, match="bigger than the 98 KB") as exc_info:
            fetch_archive(link, tmp_path, max_bytes=100_000)
        assert exc_info.value.code == "too_large"
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(
            200, content=b"PK\x03\x04", headers={"content-length": str(10**12)}
        )  # a length is announced, and it is refused before anything is read
        with pytest.raises(PackageError, match="more than the 98 KB") as exc_info:
            fetch_archive(link, tmp_path, max_bytes=100_000)
        assert exc_info.value.code == "too_large"
    assert list(tmp_path.iterdir()) == []  # no part of it is left


def test_a_download_that_takes_too_long_is_stopped(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(200, content=_zip_bytes())
        with pytest.raises(PackageError, match="took too long") as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path, timeout=-1.0)
        assert exc_info.value.code == "unreachable"
    assert list(tmp_path.iterdir()) == []


def test_each_host_is_asked_at_its_own_address(tmp_path: Path) -> None:
    wanted = {
        "https://gitlab.com/g/p": "https://gitlab.com/api/v4/projects/g%2Fp/repository/archive.zip",
        "https://osf.io/abc12": "https://files.osf.io/v1/resources/abc12/providers/osfstorage/?zip=",
        "https://zenodo.org/records/42": "https://zenodo.org/api/records/42/files-archive",
        "https://github.com/o/r/archive/refs/heads/main.zip": "https://github.com/o/r/archive/refs/heads/main.zip",
    }
    for link, url in wanted.items():
        with respx.mock(assert_all_called=False) as router:
            route = _pinned(router, url).respond(200, content=_zip_bytes())
            saved = fetch_archive(parse_link(link), tmp_path / link.rsplit("/", 1)[-1][:6])
            assert route.called and saved.suffix == ".zip"


# -- pinned IP connections ------------------------------------------------------------------------


def test_unproxied_fetch_resolves_dns_once_per_hop_and_pins_ip_with_host_and_sni(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved: list[str] = []
    table = {"api.github.com": "140.82.112.6", "codeload.github.com": "2606:50c0:8000::154"}

    def counting_lookup(host: str, port: Any, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        resolved.append(host)
        ip = table[host]
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", counting_lookup)
    with respx.mock(assert_all_called=False) as router:
        api = _pinned(router, GITHUB_API, ip="140.82.112.6").respond(
            302, headers={"location": CODELOAD}
        )
        cdn = _pinned(router, CODELOAD, ip="2606:50c0:8000::154").respond(
            200, content=_zip_bytes(), headers={"content-type": "application/zip"}
        )
        fetched = fetch_archive_info(parse_link("https://github.com/o/repo"), tmp_path)

    assert resolved == ["api.github.com", "codeload.github.com"]
    api_req = api.calls[0].request
    assert api_req.url.host == "140.82.112.6"
    assert api_req.headers["host"] == "api.github.com"
    assert api_req.extensions["sni_hostname"] == "api.github.com"
    cdn_req = cdn.calls[0].request
    assert cdn_req.url.host == "2606:50c0:8000::154"
    assert cdn_req.headers["host"] == "codeload.github.com"
    assert cdn_req.extensions["sni_hostname"] == "codeload.github.com"
    assert fetched.ref == "main"
    assert fetched.truncated_files is None


@pytest.mark.parametrize("proxy_var", ["HTTPS_PROXY", "ALL_PROXY"])
def test_proxied_fetch_skips_pinning_and_uses_hostname_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proxy_var: str
) -> None:
    def no_dns(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("DNS should not be resolved locally when a proxy is configured")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    monkeypatch.setenv(proxy_var, "http://proxy.example:3128")
    http.close_client()
    with respx.mock(assert_all_called=False) as router:
        api = router.get(GITHUB_API).respond(302, headers={"location": CODELOAD})
        cdn = router.get(CODELOAD).respond(200, content=_zip_bytes())
        saved = fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    assert saved.suffix == ".zip"
    assert api.calls[0].request.url.host == "api.github.com"
    assert "sni_hostname" not in api.calls[0].request.extensions
    assert cdn.calls[0].request.url.host == "codeload.github.com"


# -- Zenodo per-file fallback ---------------------------------------------------------------------


def test_zenodo_403_falls_back_to_per_file_listing_and_zips(tmp_path: Path) -> None:
    archive_url = "https://zenodo.org/api/records/7655195/files-archive"
    files_url = "https://zenodo.org/api/records/7655195/files"
    f1 = "https://zenodo.org/api/records/7655195/files/README.md/content"
    f2 = "https://zenodo.org/api/records/7655195/files/data/results.csv/content"
    listing = {
        "enabled": True,
        "entries": [
            {"key": "README.md", "size": 10, "links": {"content": f1}},
            {"key": "data/results.csv", "size": 14, "links": {"content": f2}},
        ],
    }
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(200, json=listing)
        _pinned(router, f1).respond(200, content=b"# Study\n\n")
        _pinned(router, f2).respond(200, content=b"id,val\n1,2\n")
        fetched = fetch_archive_info(parse_link("https://zenodo.org/records/7655195"), tmp_path)

    assert fetched.path.name == "zenodo-7655195.zip"
    assert fetched.truncated_files is None
    assert fetched.size == fetched.path.stat().st_size
    with zipfile.ZipFile(fetched.path) as zf:
        assert sorted(zf.namelist()) == ["README.md", "data/results.csv"]
        assert zf.read("README.md") == b"# Study\n\n"
        assert zf.read("data/results.csv") == b"id,val\n1,2\n"


def test_zenodo_fallback_lost_connection_or_foreign_file_link_is_a_plain_refusal(
    tmp_path: Path,
) -> None:
    archive_url = "https://zenodo.org/api/records/7655195/files-archive"
    files_url = "https://zenodo.org/api/records/7655195/files"
    f1 = "https://zenodo.org/api/records/7655195/files/README.md/content"

    class Broken(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b"# Stu"
            raise httpx.ReadError("connection lost")

    listing = {"entries": [{"key": "README.md", "size": 10, "links": {"content": f1}}]}
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(200, json=listing)
        _pinned(router, f1).mock(return_value=httpx.Response(200, stream=Broken()))
        with pytest.raises(PackageError, match="Could not reach Zenodo") as exc_info:
            fetch_archive_info(parse_link("https://zenodo.org/records/7655195"), tmp_path)
    assert exc_info.value.code == "unreachable"
    assert list(tmp_path.iterdir()) == []

    foreign = {"entries": [{"key": "a.csv", "links": {"content": "https://example.com/a.csv"}}]}
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(200, json=foreign)
        elsewhere = router.get("https://example.com/a.csv").respond(200, content=b"a\n")
        with pytest.raises(PackageError, match="not allowed to fetch from") as exc_info:
            fetch_archive_info(parse_link("https://zenodo.org/records/7655195"), tmp_path)
    assert exc_info.value.code == "refused_link" and not elsewhere.called
    assert list(tmp_path.iterdir()) == []


def test_zenodo_403_falls_back_to_record_endpoint_when_files_404s(tmp_path: Path) -> None:
    archive_url = "https://zenodo.org/api/records/1209198/files-archive"
    files_url = "https://zenodo.org/api/records/1209198/files"
    record_url = "https://zenodo.org/api/records/1209198"
    f1 = "https://zenodo.org/api/records/1209198/files/notes.txt/content"
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(404)
        _pinned(router, record_url).respond(
            200,
            json={"files": [{"key": "notes.txt", "size": 5, "links": {"self": f1}}]},
        )
        _pinned(router, f1).respond(200, content=b"hello")
        fetched = fetch_archive_info(parse_link("https://zenodo.org/records/1209198"), tmp_path)

    with zipfile.ZipFile(fetched.path) as zf:
        assert zf.namelist() == ["notes.txt"]
        assert zf.read("notes.txt") == b"hello"


def test_zenodo_fallback_caps_at_50_files_and_sets_truncated_flag(tmp_path: Path) -> None:
    archive_url = "https://zenodo.org/api/records/999/files-archive"
    files_url = "https://zenodo.org/api/records/999/files"
    entries = [
        {
            "key": f"file_{i:03d}.txt",
            "size": 4,
            "links": {
                "content": f"https://zenodo.org/api/records/999/files/file_{i:03d}.txt/content"
            },
        }
        for i in range(ZENODO_MAX_FILES + 5)
    ]
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(200, json={"entries": entries})
        for i in range(ZENODO_MAX_FILES):
            _pinned(router, entries[i]["links"]["content"]).respond(
                200, content=f"f{i:03d}".encode()
            )
        # files beyond 50 must not be fetched
        extra = _pinned(router, entries[ZENODO_MAX_FILES]["links"]["content"]).respond(
            200, content=b"never"
        )
        fetched = fetch_archive_info(parse_link("https://zenodo.org/records/999"), tmp_path)

    assert not extra.called
    assert fetched.truncated_files == ZENODO_MAX_FILES
    with zipfile.ZipFile(fetched.path) as zf:
        assert len(zf.namelist()) == ZENODO_MAX_FILES
        assert zf.namelist()[0] == "file_000.txt"
        assert zf.namelist()[-1] == f"file_{ZENODO_MAX_FILES - 1:03d}.txt"


def test_zenodo_fallback_enforces_max_bytes_announced_and_streamed(tmp_path: Path) -> None:
    archive_url = "https://zenodo.org/api/records/888/files-archive"
    files_url = "https://zenodo.org/api/records/888/files"
    f1 = "https://zenodo.org/api/records/888/files/a.bin/content"
    f2 = "https://zenodo.org/api/records/888/files/b.bin/content"

    # announced total > max_bytes fails before downloading any file
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(
            200,
            json={
                "entries": [
                    {"key": "a.bin", "size": 600, "links": {"content": f1}},
                    {"key": "b.bin", "size": 600, "links": {"content": f2}},
                ]
            },
        )
        route_f1 = _pinned(router, f1).respond(200, content=b"x" * 600)
        with pytest.raises(PackageError, match="more than") as exc_info:
            fetch_archive_info(
                parse_link("https://zenodo.org/records/888"), tmp_path, max_bytes=1000
            )
        assert exc_info.value.code == "too_large"
        assert not route_f1.called

    # streamed total > max_bytes when sizes and content-length are omitted
    def _chunks(data: bytes) -> Iterator[bytes]:
        yield data[:300]
        yield data[300:]

    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(
            200,
            json={
                "entries": [
                    {"key": "a.bin", "links": {"content": f1}},
                    {"key": "b.bin", "links": {"content": f2}},
                ]
            },
        )
        _pinned(router, f1).respond(200, content=_chunks(b"a" * 600))
        _pinned(router, f2).respond(200, content=_chunks(b"b" * 600))
        with pytest.raises(PackageError, match="bigger than") as exc_info:
            fetch_archive_info(
                parse_link("https://zenodo.org/records/888"), tmp_path, max_bytes=1000
            )
        assert exc_info.value.code == "too_large"
    assert list(tmp_path.iterdir()) == []


def test_zenodo_403_respects_rate_limit_and_truly_private_records(tmp_path: Path) -> None:
    archive_url = "https://zenodo.org/api/records/777/files-archive"
    files_url = "https://zenodo.org/api/records/777/files"

    # rate-limited 403 -> host_limit without calling /files
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403, headers={"x-ratelimit-remaining": "0"})
        files_route = _pinned(router, files_url).respond(200, json={"entries": []})
        with pytest.raises(PackageError) as exc_info:
            fetch_archive_info(parse_link("https://zenodo.org/records/777"), tmp_path)
        assert exc_info.value.code == "host_limit"
        assert not files_route.called

    # private record -> /files also 403 -> private
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(403)
        with pytest.raises(PackageError) as exc_info:
            fetch_archive_info(parse_link("https://zenodo.org/records/777"), tmp_path)
        assert exc_info.value.code == "private"

    # restricted record payload -> private
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, archive_url).respond(403)
        _pinned(router, files_url).respond(200, json={"enabled": False, "entries": []})
        with pytest.raises(PackageError) as exc_info:
            fetch_archive_info(parse_link("https://zenodo.org/records/777"), tmp_path)
        assert exc_info.value.code == "private"


def test_package_error_codes_cover_all_eight_classifications() -> None:
    expected = {
        "not_found",
        "private",
        "too_large",
        "not_archive",
        "host_limit",
        "unreachable",
        "refused_link",
        "unpack_limit",
    }
    assert set(PACKAGE_ERROR_CODES) == expected


# -- through the checks --------------------------------------------------------------------------


def test_check_package_takes_a_link_and_the_report_names_the_link(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        _github_ok(router)
        chain = check_package("https://github.com/o/repo", modules=["datapackage::package_files"])
    assert chain.run_record.package["source"] == "https://github.com/o/repo"
    assert chain.run_record.package["name"] == "repo" and chain.run_record.package["archive"]


def test_an_offline_run_does_not_download(tmp_path: Path) -> None:
    with pytest.raises(PackageError, match="offline") as exc_info:
        check_package("https://github.com/o/repo", offline=True)
    assert exc_info.value.code == "refused_link"


def test_a_zip_bomb_behind_a_link_is_refused_like_one_that_was_uploaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.datapackage import _open

    monkeypatch.setattr(_open, "RATIO_FLOOR", 1024 * 1024)
    bomb = _zip_bytes({"repo-abc/zeros.bin": "\0" * (20 * 1024 * 1024)})
    with respx.mock(assert_all_called=False) as router:
        _github_ok(router, bomb)
        with (
            pytest.raises(PackageError, match="zip bomb") as exc_info,
            open_link("https://github.com/o/repo"),
        ):
            pass
    assert exc_info.value.code == "unpack_limit"


# -- live network tests (skipped by default in CI via -m "not network") ---------------------------


@pytest.mark.network
@pytest.mark.parametrize(
    "url",
    [
        # every link form parse_link accepts, on small public repositories
        "https://github.com/octocat/Hello-World",
        "https://github.com/octocat/Hello-World/tree/master",
        "https://github.com/octocat/Hello-World/commit/7fd1a60b01f91b314f59955a4e4d4e80d8edf11d",
        "https://github.com/sindresorhus/slugify/releases/tag/v4.0.1",
        "https://github.com/octocat/Hello-World/archive/refs/heads/master.zip",
        # a release asset and a raw file: both are redirected to *.githubusercontent.com
        "https://github.com/junegunn/fzf/releases/download/v0.75.0/fzf-0.75.0-windows_amd64.zip",
        "https://github.com/scienceverse/metacheck/raw/5cdb9d3159d505da4b681f140b36a22a7093204b/tests/testthat/fixtures/demo/folder/Archive.zip",
        "https://gitlab.com/gitlab-org/gitlab-test",
        "https://gitlab.com/gitlab-org/gitlab-test/-/tree/master",
        "https://gitlab.com/gitlab-org/security-products/tests/express-fork",  # a subgroup
        "https://gitlab.com/gitlab-org/gitlab-test/-/archive/master/gitlab-test-master.zip",
        "https://osf.io/629bx/",
        # a file's own link: OSF sends it on to its storage (in Germany, Australia, the United
        # States and Canada)
        "https://osf.io/download/6jys8/",
        "https://osf.io/download/xm5g7/",
        "https://osf.io/download/u5ykw/",
        "https://osf.io/download/48k7q/",
        "https://zenodo.org/records/17754445",
        "https://zenodo.org/record/17754445",
        "https://doi.org/10.5281/zenodo.17754445",
        "10.5281/zenodo.17754445",
        "https://zenodo.org/records/17754445/files/ResearchBox_4377.zip",
    ],
)
def test_live_links_pass_allowlist_and_download(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # restore real DNS for live network tests
    monkeypatch.undo()
    fetched = fetch_archive_info(
        parse_link(url), tmp_path, max_bytes=50 * 1024 * 1024, timeout=120.0, credentials=False
    )
    assert fetched.path.is_file() and fetched.size > 0


@pytest.mark.network
def test_live_zenodo_record_is_fetched_file_by_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Zenodo answers files-archive with 403: the record's files come one by one, as a zip
    monkeypatch.undo()
    fetched = fetch_archive_info(
        parse_link("https://zenodo.org/records/17754445"),
        tmp_path,
        max_bytes=50 * 1024 * 1024,
        timeout=120.0,
        credentials=False,
    )
    assert fetched.truncated_files is None
    with zipfile.ZipFile(fetched.path) as zf:
        assert zf.namelist() == ["ResearchBox_4377.zip"]


# -- OSF file links are sent on to OSF's own storage, and no one else's -----------------------------

OSF_HOP = "https://files.de-1.osf.io/v1/resources/629bx/providers/osfstorage/abc123"
OSF_STORAGE = "https://idvyorynw6xy.compat.objectstorage.eu-frankfurt-1.oraclecloud.com/n/osf/o/abc"


@pytest.mark.parametrize(
    ("hop", "storage"),
    [
        # one storage host per OSF region, written out here so that a typo in the allowlist shows
        (  # United States
            "https://files.osf.io/v1/resources/abcde/providers/osfstorage/abc123",
            "https://idvyorynw6xy.compat.objectstorage.us-ashburn-1.oraclecloud.com/n/osf/o/abc",
        ),
        (OSF_HOP, OSF_STORAGE),  # Germany
        (  # Australia
            "https://files.au-1.osf.io/v1/resources/abcde/providers/osfstorage/abc123",
            "https://idvyorynw6xy.compat.objectstorage.ap-sydney-1.oraclecloud.com/n/osf/o/abc",
        ),
        (  # Canada
            "https://files.ca-1.osf.io/v1/resources/abcde/providers/osfstorage/abc123",
            "https://idvyorynw6xy.compat.objectstorage.ca-montreal-1.oraclecloud.com/n/osf/o/abc",
        ),
    ],
)
def test_an_osf_file_link_is_followed_to_osf_s_storage(
    hop: str, storage: str, tmp_path: Path
) -> None:
    link = parse_link("https://osf.io/download/6jys8/")
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, "https://osf.io/download/6jys8/").respond(302, headers={"location": hop})
        _pinned(router, hop).respond(302, headers={"location": storage})
        stored = _pinned(router, storage).respond(200, content=_zip_bytes())
        fetched = fetch_archive_info(link, tmp_path)
    assert stored.called
    assert fetched.path.name == "osf-6jys8.zip"


@pytest.mark.parametrize(
    ("link", "elsewhere"),
    [
        # another tenant of the same storage service
        (
            "https://osf.io/download/6jys8/",
            "https://another0tenant.compat.objectstorage.eu-frankfurt-1.oraclecloud.com/n/x/o/y",
        ),
        # OSF's storage host as the start of a name somewhere else
        (
            "https://osf.io/download/6jys8/",
            "https://idvyorynw6xy.compat.objectstorage.eu-frankfurt-1.oraclecloud.com.example.org/o",
        ),
        # OSF's storage is OSF's: a GitHub link may not be sent there
        ("https://github.com/o/repo", OSF_STORAGE),
    ],
)
def test_object_storage_that_is_not_osf_s_own_is_refused(
    link: str, elsewhere: str, tmp_path: Path
) -> None:
    found = parse_link(link)
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, found.archive_url).respond(302, headers={"location": elsewhere})
        with pytest.raises(PackageError) as exc_info:
            fetch_archive_info(found, tmp_path)
    assert exc_info.value.code == "refused_link"


# -- the body as it is, not compressed in transit -----------------------------------------------


def test_every_hop_asks_for_the_body_as_it_is(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        api = _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        load = _pinned(router, CODELOAD).respond(
            200, content=_zip_bytes(), headers={"content-type": "application/zip"}
        )
        fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    for route in (api, load):  # the first request and the one after the redirect
        assert route.calls.last.request.headers["accept-encoding"] == "identity"


def test_a_body_compressed_in_transit_is_refused(tmp_path: Path) -> None:
    import gzip

    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(
            200, content=gzip.compress(_zip_bytes()), headers={"content-encoding": "gzip"}
        )
        with pytest.raises(PackageError, match="compressed in transit") as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    assert exc_info.value.code == "not_archive"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("compressed", ["listing", "file"])
def test_a_zenodo_listing_or_file_compressed_in_transit_is_refused(
    compressed: str, tmp_path: Path
) -> None:
    # an open record comes file by file (files-archive answers 403), each answer held to it too
    import gzip
    import json

    content = "https://zenodo.org/api/records/555/files/a.csv/content"
    listing = json.dumps({"entries": [{"key": "a.csv", "links": {"content": content}}]}).encode()
    body = b"a,b\n1,2\n"
    gzipped = {"content-encoding": "gzip"}
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, "https://zenodo.org/api/records/555/files-archive").respond(403)
        _pinned(router, "https://zenodo.org/api/records/555/files").respond(
            200,
            content=gzip.compress(listing) if compressed == "listing" else listing,
            headers={"content-type": "application/json"}
            | (gzipped if compressed == "listing" else {}),
        )
        _pinned(router, content).respond(
            200,
            content=gzip.compress(body) if compressed == "file" else body,
            headers=gzipped if compressed == "file" else {},
        )
        with pytest.raises(PackageError, match="compressed in transit") as exc_info:
            fetch_archive(parse_link("https://zenodo.org/records/555"), tmp_path)
    assert exc_info.value.code == "not_archive"
    assert list(tmp_path.iterdir()) == []


# -- which addresses are public ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("140.82.112.3", True),
        ("2606:50c0:8000::154", True),
        ("64:ff9b::8c52:7003", True),  # 140.82.112.3 through NAT64
        ("64:ff9b::a00:1", False),  # 10.0.0.1 through NAT64
        ("64:ff9b::7f00:1", False),  # 127.0.0.1 through NAT64
        ("64:ff9b::a9fe:a9fe", False),  # 169.254.169.254 through NAT64
        ("::a00:1", False),  # IPv4-compatible 10.0.0.1
        ("::7f00:1", False),
        ("::ffff:0:a00:1", False),  # IPv4-translated 10.0.0.1
        ("::ffff:0:7f00:1", False),  # IPv4-translated 127.0.0.1
        ("::ffff:0:a9fe:a9fe", False),  # IPv4-translated 169.254.169.254
        ("::ffff:0:8c52:7003", True),  # IPv4-translated 140.82.112.3
        ("::", False),
        ("::1", False),
        ("::ffff:10.0.0.1", False),
        ("fec0::1", False),  # site-local
        ("fec0:1:2::3", False),
        ("feff::1", False),
        ("10.0.0.1", False),
        ("169.254.169.254", False),
        ("not an address", False),
    ],
)
def test_public_addresses(address: str, public: bool) -> None:
    assert remote._public(address) is public


# -- the host's limit on requests ---------------------------------------------------------------


def test_a_403_that_says_when_to_try_again_is_the_host_s_limit(tmp_path: Path) -> None:
    # GitHub's secondary limit: Retry-After, and no count of the requests that remain
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(403, headers={"retry-after": "60"})
        with pytest.raises(PackageError) as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    assert exc_info.value.code == "host_limit"


def test_zenodo_s_limit_on_requests_is_reported_not_worked_round(tmp_path: Path) -> None:
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, "https://zenodo.org/api/records/555/files-archive").respond(
            403, headers={"retry-after": "60"}
        )
        listing = _pinned(router, "https://zenodo.org/api/records/555/files").respond(
            200, json={"entries": []}
        )
        with pytest.raises(PackageError) as exc_info:
            fetch_archive(parse_link("https://zenodo.org/records/555"), tmp_path)
    assert exc_info.value.code == "host_limit"
    assert not listing.called


# -- addresses and local names, whatever the allowlist ------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/x",
        "https://10.0.0.8/x",
        "https://[::1]/x",
        "https://[fd00::1]/x",
        "https://140.82.112.3/x",  # a public address is still an address, not a name
        "https://localhost/x",
        "https://LocalHost./x",
        "https://a.localhost/x",
        "https://printer.local/x",
        "https://db.internal/x",
    ],
)
def test_an_address_or_a_local_name_is_refused_before_it_is_looked_up(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_up: list[str] = []

    def answer(host: str, *_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        looked_up.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", answer)
    with pytest.raises(PackageError) as exc_info:
        remote._hop_addresses(url, "psyarxiv", allowlist=False)  # no allowlist to hide behind
    assert exc_info.value.code == "refused_link"
    assert looked_up == []


# -- Zenodo's file listing is read up to its cap ------------------------------------------------


def test_zenodo_s_file_listing_is_read_up_to_its_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert remote._ZENODO_LISTING_MAX_BYTES == 10 * 1024 * 1024
    monkeypatch.setattr(remote, "_ZENODO_LISTING_MAX_BYTES", 1000)
    entries = [
        {"key": f"f{i:03d}.txt", "size": 1, "links": {"content": f"https://zenodo.org/f/{i}"}}
        for i in range(40)
    ]
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, "https://zenodo.org/api/records/555/files-archive").respond(403)
        _pinned(router, "https://zenodo.org/api/records/555/files").respond(
            200, json={"entries": entries}
        )
        with pytest.raises(PackageError, match="file listing that is too large") as exc_info:
            # the cap holds below a download limit that is far larger
            fetch_archive(parse_link("https://zenodo.org/records/555"), tmp_path, max_bytes=1024**3)
    assert exc_info.value.code == "too_large"


# -- the deadline, while the body arrives and while a name is looked up -------------------------


class _Clock:
    """A clock for the module under test that moves only when the test moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


def _slow_body(clock: _Clock, pulled: list[int]) -> Iterator[bytes]:
    for i in range(20):  # a second of the clock for each piece
        pulled.append(i)
        clock.now += 1.0
        yield b"PK\x03\x04" + b"\0" * 100


def test_the_deadline_is_kept_while_the_body_arrives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, pulled = _Clock(), []
    monkeypatch.setattr(remote, "time", clock)
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(200, content=_slow_body(clock, pulled))
        with pytest.raises(PackageError, match="took too long") as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path, timeout=5.0)
    assert exc_info.value.code == "unreachable"
    assert len(pulled) < 20  # stopped, not read to the end


def test_the_deadline_is_kept_while_a_zenodo_file_arrives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, pulled = _Clock(), []
    monkeypatch.setattr(remote, "time", clock)
    content = "https://zenodo.org/api/records/555/files/a.csv/content"
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, "https://zenodo.org/api/records/555/files-archive").respond(403)
        _pinned(router, "https://zenodo.org/api/records/555/files").respond(
            200, json={"entries": [{"key": "a.csv", "links": {"content": content}}]}
        )
        _pinned(router, content).respond(200, content=_slow_body(clock, pulled))
        with pytest.raises(PackageError, match="took too long"):
            fetch_archive(parse_link("https://zenodo.org/records/555"), tmp_path, timeout=5.0)
    assert len(pulled) < 20


def test_a_name_lookup_that_hangs_is_given_up_at_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    let_go = threading.Event()

    def hang(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        let_go.wait(20)
        raise OSError("answered too late")

    monkeypatch.setattr(socket, "getaddrinfo", hang)
    started = time.monotonic()
    try:
        with pytest.raises(PackageError, match="took too long") as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path, timeout=0.5)
        # without a deadline, after LOOKUP_SECONDS; and the name is not let through unchecked
        monkeypatch.setattr(remote, "LOOKUP_SECONDS", 0.2)
        with pytest.raises(PackageError, match="Could not reach") as unchecked:
            remote._check_hop("https://codeload.github.com/o/r/zip/main", "github")
    finally:
        let_go.set()
    assert exc_info.value.code == "unreachable"
    assert unchecked.value.code == "unreachable"
    assert time.monotonic() - started < 10


def test_a_name_that_cannot_be_looked_up_is_not_let_through_unchecked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # for a caller that connects by name itself (the PsyArXiv download): its own lookup could
    # find what this one did not
    def down(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", down)
    with pytest.raises(PackageError, match="Could not reach") as exc_info:
        remote._check_hop("https://files.example.org/x.pdf", "psyarxiv", allowlist=False)
    assert exc_info.value.code == "unreachable"


def test_a_stop_is_seen_while_a_name_lookup_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    asked, let_go = threading.Event(), threading.Event()

    def hang(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        asked.set()
        let_go.wait(60)
        raise OSError("answered too late")

    class Stopped(Exception):
        pass

    def check() -> None:
        if asked.is_set():  # the client went away while the name was being looked up
            raise Stopped

    monkeypatch.setattr(socket, "getaddrinfo", hang)
    started = time.monotonic()
    try:
        with http.interruptible(check), pytest.raises(Stopped):
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path)
    finally:
        let_go.set()
    assert asked.is_set()
    # at once, not when the lookup is given up on (LOOKUP_SECONDS, 20 seconds)
    assert time.monotonic() - started < 8
    assert list(tmp_path.iterdir()) == []


def test_a_connection_whose_handshake_starts_after_the_deadline_is_shut_down_at_once() -> None:
    import time

    watchdog = remote._Watchdog(time.monotonic() - 1.0)
    ours, host = socket.socketpair()
    with ours, host, watchdog:
        for _ in range(1000):  # the watchdog fires on a thread of its own
            if watchdog.fired:
                break
            time.sleep(0.01)
        assert watchdog.fired
        watchdog.watch(ours)  # as the handshake of a connection set up after the deadline does
        host.settimeout(5.0)
        assert host.recv(1) == b""  # shut down, not left to wait for what the host sends


@pytest.mark.parametrize("proxy", [None, "http://proxy.example:3128"])
def test_no_wait_of_a_request_is_set_longer_than_the_time_left(
    proxy: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the watchdog reaches a connection from its TLS handshake on: the TCP connect (and a
    # proxy's answer that does not come) is held to the deadline by its own time limit
    clock = _Clock()
    monkeypatch.setattr(remote, "time", clock)
    if proxy is not None:
        monkeypatch.setenv("HTTPS_PROXY", proxy)
    timeouts: list[dict[str, float]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, content=_zip_bytes())

    with respx.mock(assert_all_called=False) as router:
        if proxy is None:
            _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
            _pinned(router, CODELOAD).mock(side_effect=answer)
        else:
            router.get(GITHUB_API).respond(302, headers={"location": CODELOAD})
            router.get(CODELOAD).mock(side_effect=answer)
        fetch_archive(parse_link("https://github.com/o/repo"), tmp_path, timeout=2.0)
    assert len(timeouts) == 1
    assert timeouts[0]["connect"] == pytest.approx(2.0)  # not the client's 20 seconds
    assert all(0 < value <= 2.0 for value in timeouts[0].values())


@pytest.mark.parametrize(
    ("answer", "left"),
    [
        # a busy host that asks for 30 seconds, 3 seconds before the deadline
        (httpx.Response(503, headers={"retry-after": "30"}), 3.0),
        # a host that cannot be connected to (the next try would be 4 seconds later)
        (httpx.ConnectError("no route"), 1.0),
    ],
)
def test_a_wait_before_another_try_ends_at_the_deadline(
    answer: httpx.Response | Exception,
    left: float,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock()
    monkeypatch.setattr(remote, "time", clock)
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(http, "sleep", sleep)
    with respx.mock(assert_all_called=False) as router:
        route = _pinned(router, GITHUB_API)
        if isinstance(answer, Exception):
            route.mock(side_effect=answer)
        else:
            route.mock(return_value=answer)
        with pytest.raises(PackageError, match="took too long") as exc_info:
            fetch_archive(parse_link("https://github.com/o/repo"), tmp_path, timeout=left)
    assert exc_info.value.code == "unreachable"
    assert waits == [pytest.approx(left)]  # up to the deadline, and no try after it
    assert route.call_count == 1
