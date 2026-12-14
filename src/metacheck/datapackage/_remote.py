"""A data package named by a link: find the repository, download its archive, open it.

``pytacheck package https://github.com/owner/repo`` and the app's one input box take the link
of a public repository on GitHub, GitLab, OSF or Zenodo (see :func:`parse_link`) and check what
is in it, as for an archive someone uploaded. The link is turned into the address of the
repository's own archive (GitHub's zipball, GitLab's ``archive.zip``, OSF's
storage zip, Zenodo's ``files-archive``, falling back to Zenodo's file listing when
``files-archive`` answers 403) and that one file is downloaded, so what happens next is
what happens to any archive: :func:`~metacheck.datapackage.open_package` unpacks it under its
limits.

Where a link leads is what a person types, which on a shared server is anyone, so the fetch
is careful about it (:func:`fetch_archive`, :func:`fetch_archive_info`):

* only these hosts are asked for a package, never an address the link names beyond them;
* every request, and every redirect it is sent on, is https on the default port, to a host on
  that repository kind's allowlist (:data:`ALLOWED_HOSTS`), to a name (not an address) that
  resolves to public addresses only: no address of this machine, of a private network (a
  tailnet included), or of a cloud's metadata service. Without an HTTPS proxy, the TCP
  connection goes to an address that passed the check (keeping TLS SNI and the ``Host``
  header; the name's next address when one cannot be connected to), so a second lookup cannot
  send it elsewhere. When an HTTPS proxy is configured (and the host is not one it is bypassed
  for) the connection goes through that proxy, named to the client explicitly, and the proxy
  decides where it goes: the addresses are not looked up here (the host allowlist still applies);
* a response must be an archive: it is stopped past ``max_bytes`` (counted as it arrives, not
  only as announced), past ``timeout`` seconds (the name lookups, connecting, the waits before
  another try, the headers and the body included: no wait is set longer than the time left,
  and the TLS connections are shut down at the deadline whatever they wait for), if it is a
  web page, or if it comes compressed in transit (``Accept-Encoding: identity`` is sent).
  Behind a configured proxy the deadline holds less strictly: the proxy's answer to
  ``CONNECT``, and with an ``https://`` proxy the whole tunnelled connection, are not shut
  down at the deadline, only limited read by read (each read at most the time left);
* a token on this computer (``GITHUB_PAT_GITHUB_COM``, ``GITLAB_PAT``, ``OSF_PAT``, or git's
  credentials for GitHub) is sent to the host's own API only and, with ``credentials=False``
  (a shared server must), not at all, so that a link cannot be used to read a private
  repository with the server's token.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urljoin, urlsplit

from metacheck.datapackage._open import (
    ARCHIVE_SUFFIXES,
    OpenedPackage,
    PackageError,
    _safe_relpath,
    _size,
    open_package,
)

if TYPE_CHECKING:
    import httpx

__all__ = [
    "ALLOWED_HOSTS",
    "FOURTU_MAX_FILES",
    "MAX_DOWNLOAD",
    "SUPPORTED",
    "ZENODO_MAX_FILES",
    "FetchedArchive",
    "RepositoryLink",
    "fetch_archive",
    "fetch_archive_info",
    "is_link",
    "open_link",
    "parse_link",
]

#: The most that is downloaded for one link (the archive, before it is unpacked).
MAX_DOWNLOAD = 5 * 1024**3
#: Seconds one download may take, and redirects it may be sent on.
TIMEOUT = 900.0
MAX_REDIRECTS = 5
#: Seconds a host name's lookup may take (less when the download's deadline is nearer).
LOOKUP_SECONDS = 20.0
#: Seconds one read of a connection may wait, and one connection may take to be set up (each
#: less when the download's deadline is nearer)
_READ_SECONDS = 60.0
_CONNECT_SECONDS = 20.0
#: Maximum number of files downloaded in the Zenodo per-file fallback.
ZENODO_MAX_FILES = 50
#: Maximum number of files downloaded for a multi-file 4TU.ResearchData dataset.
FOURTU_MAX_FILES = 50
#: Maximum bytes read for a Zenodo file-listing JSON response.
_ZENODO_LISTING_MAX_BYTES = 10 * 1024 * 1024
#: Maximum bytes read for a 4TU.ResearchData metadata or handle JSON response.
_FOURTU_LISTING_MAX_BYTES = 10 * 1024 * 1024
#: The statuses that are tried again (with the server's ``Retry-After`` when it gives one), and how often.
RETRY_STATUSES = (429, 500, 502, 503, 504)
#: bytes between two progress reports of a download
_TICK_BYTES = 1 << 20
TRIES = 3

SUPPORTED = "GitHub, GitLab, OSF, Zenodo or 4TU.ResearchData"
HELP = (
    "Give the link of a public repository on GitHub, GitLab, OSF, Zenodo or 4TU.ResearchData, "
    "for example https://github.com/owner/repo, https://zenodo.org/records/1234567 or "
    "https://data.4tu.nl/datasets/<uuid>."
)

#: host -> repository kind
HOSTS = {
    "github.com": "github",
    "www.github.com": "github",
    "gitlab.com": "gitlab",
    "www.gitlab.com": "gitlab",
    "osf.io": "osf",
    "www.osf.io": "osf",
    "zenodo.org": "zenodo",
    "www.zenodo.org": "zenodo",
    "data.4tu.nl": "4tu",
    "www.data.4tu.nl": "4tu",
    "doi.org": "doi",
    "dx.doi.org": "doi",
}
NAMES = {
    "github": "GitHub",
    "gitlab": "GitLab",
    "osf": "OSF",
    "zenodo": "Zenodo",
    "4tu": "4TU.ResearchData",
}
#: the host of each kind's API, the only one a token is sent to
API_HOSTS = {
    "github": "api.github.com",
    "gitlab": "gitlab.com",
    "osf": "files.osf.io",
    "zenodo": "zenodo.org",
    "4tu": "data.4tu.nl",
}
#: Per-kind host allowlist for initial requests and every redirect hop.
#: Exact hostnames match as written; a leading dot (``".example.com"``) matches subdomains only.
ALLOWED_HOSTS: dict[str, tuple[str, ...]] = {
    "github": (
        "github.com",
        "www.github.com",
        "api.github.com",
        "codeload.github.com",
        ".githubusercontent.com",
    ),
    "gitlab": ("gitlab.com", "www.gitlab.com"),
    # OSF serves a file's download link (osf.io/download/<id>) from object storage under its
    # own namespace, one host per storage region (United States, Germany, Australia, Canada)
    "osf": (
        "osf.io",
        ".osf.io",
        "idvyorynw6xy.compat.objectstorage.us-ashburn-1.oraclecloud.com",
        "idvyorynw6xy.compat.objectstorage.eu-frankfurt-1.oraclecloud.com",
        "idvyorynw6xy.compat.objectstorage.ap-sydney-1.oraclecloud.com",
        "idvyorynw6xy.compat.objectstorage.ca-montreal-1.oraclecloud.com",
    ),
    "zenodo": ("zenodo.org", ".zenodo.org"),
    "4tu": ("data.4tu.nl", "www.data.4tu.nl", ".data.4tu.nl"),
}

_PART = re.compile(r"[A-Za-z0-9_.-]+")
_OSF_GUID = re.compile(r"[a-z0-9]{5}")
#: first parts of an osf.io path that are not a project
_OSF_PAGES = {
    "preprints",
    "registries",
    "meetings",
    "search",
    "dashboard",
    "myprojects",
    "quickfiles",
    "institutions",
    "user",
    "profile",
    "login",
    "settings",
    "support",
    "my-projects",
}
_ZENODO_DOI = re.compile(r"10\.5281/zenodo\.(\d+)", re.IGNORECASE)
_ZENODO_FILES_ARCHIVE = re.compile(r"^https://zenodo\.org/api/records/(\d+)/files-archive$")
_FOURTU_UUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)
_FOURTU_LEGACY_DOI = re.compile(
    r"10\.4121/uuid:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:\.v(\d+))?",
    re.IGNORECASE,
)
_FOURTU_DOI = re.compile(
    r"10\.4121/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\d+)(?:\.v(\d+))?",
    re.IGNORECASE,
)
_FOURTU_ARTICLE_TYPE = re.compile(r"[A-Za-z_]+")
_FOURTU_ARTICLE_API = re.compile(
    r"^https://data\.4tu\.nl/v2/articles/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\d+)"
    r"(?:/versions/(\d+))?$",
    re.IGNORECASE,
)
_FOURTU_HANDLE_API = re.compile(
    r"^https://doi\.org/api/handles/"
    r"10\.4121%2Fuuid%3A([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"\?type=URL$",
    re.IGNORECASE,
)
_FOURTU_HANDLE_TARGET_ARTICLE = re.compile(
    r"^https?://(?:www\.)?data\.4tu\.nl/articles/"
    r"(?:_/|[A-Za-z_]+/[^/?#\s]+/)?(\d+)(?:/(\d+))?/?$",
    re.IGNORECASE,
)
_FOURTU_HANDLE_TARGET_DATASET = re.compile(
    r"^https?://(?:www\.)?data\.4tu\.nl/datasets/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:/(\d+))?/?$",
    re.IGNORECASE,
)
_FOURTU_DOI_VERSION = re.compile(r"\.v(\d+)$", re.IGNORECASE)
_MD5_HEX = re.compile(r"^[0-9a-f]{32}$")
_HTML_EXTS = (".html", ".htm", ".xhtml")
_GITHUB_CODELOAD_REF = re.compile(
    r"^/[^/]+/[^/]+/(?:legacy\.(?:zip|tar\.gz)|zip|tar\.gz)/(?:refs/(?:heads|tags)/)?(.+)$"
)
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_DOI = re.compile(r"10\.\d{4,9}/\S+")
_PAGE = {"text/html", "application/xhtml+xml"}


@dataclass(frozen=True)
class RepositoryLink:
    """A repository found in a link: where its page is and where its archive is downloaded from."""

    kind: str  # "github", "gitlab", "osf", "zenodo" or "4tu"
    url: str  # the link, as https
    name: str  # a name for the package: the repository's, or the archive file's
    archive_url: str
    #: sent along with the first request when the person has a token for the host
    headers: dict[str, str] = field(default_factory=dict)
    #: branch, tag or commit ref when known from the link
    ref: str | None = None

    @property
    def host_name(self) -> str:
        return NAMES[self.kind]


@dataclass(frozen=True)
class FetchedArchive:
    """A downloaded repository archive and metadata learned during the fetch."""

    path: Path
    link: RepositoryLink
    size: int
    ref: str | None = None
    #: non-None (e.g. 50) when a per-file fallback capped the record's file list
    truncated_files: int | None = None
    #: branch, tag, commit or version originally asked for in the link
    requested_ref: str | None = None
    #: total files declared in remote record metadata when a per-file manifest was read
    declared_files: int | None = None
    #: files actually downloaded when assembling a multi-file archive
    fetched_files: int | None = None
    #: remote entries that could not be downloaded (for example link-only items)
    skipped_remote: tuple[str, ...] = ()


# -- reading the link ---------------------------------------------------------------------


def is_link(text: object) -> bool:
    """Whether *text* is a web address (``http://`` or ``https://``), as opposed to a path."""
    return isinstance(text, str) and re.match(r"\s*https?://", text, re.IGNORECASE) is not None


def _normalise(text: str) -> str:
    """The link as typed or pasted, as an address: quotes and angle brackets off, a scheme on."""
    link = text.strip().strip("<>\"'").strip()
    if link.lower().startswith("doi:"):
        link = link[4:].strip()
    if _DOI.match(link):
        return "https://doi.org/" + link
    if link and not _SCHEME.match(link):
        link = "https://" + link
    return link


def parse_link(text: str) -> RepositoryLink:
    """The repository that the link *text* names.

    Accepts a link to a repository (``github.com/owner/repo``, with ``/tree/<branch or tag>``
    for a version other than the default), a GitLab project (``gitlab.com/group/project``,
    subgroups too), an OSF project (``osf.io/abcde``), a Zenodo record (``zenodo.org/records/<id>``,
    or its DOI, ``10.5281/zenodo.<id>``, as a link or on its own) and a direct link to an archive
    (``.zip``, ``.tar.gz`` ...) on one of these hosts. The scheme may be left out. Raises
    :class:`~metacheck.datapackage.PackageError`, with a message for the person, for anything else.
    """
    link = _normalise(text if isinstance(text, str) else "")
    if not link:
        raise PackageError(f"There is no link to check. {HELP}", code="refused_link")
    if any(ch.isspace() for ch in link):
        raise PackageError(f"That is not a link: it has spaces in it. {HELP}", code="refused_link")
    try:
        parts = urlsplit(link)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        raise PackageError(f"That is not a link. {HELP}", code="refused_link") from None
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise PackageError(f"That is not a web link. {HELP}", code="refused_link")
    if parts.username is not None or parts.password is not None or port not in (None, 80, 443):
        raise PackageError(
            f"A link with a login or a port number is not supported. {HELP}", code="refused_link"
        )
    kind = HOSTS.get(host)
    if kind is None:
        raise PackageError(
            f"That host is not a repository this can fetch from. {HELP}", code="refused_link"
        )
    segments = [seg for seg in parts.path.split("/") if seg]
    page = f"https://{host}{parts.path}" + (f"?{parts.query}" if parts.query else "")
    if kind == "doi":
        doi_path = "/".join(segments)
        found = _ZENODO_DOI.fullmatch(doi_path)
        if found is not None:
            return _zenodo(found.group(1))
        found_legacy_4tu = _FOURTU_LEGACY_DOI.fullmatch(doi_path)
        if found_legacy_4tu is not None:
            return _fourtu_legacy_uuid(found_legacy_4tu.group(1), found_legacy_4tu.group(2))
        found_4tu = _FOURTU_DOI.fullmatch(doi_path)
        if found_4tu is not None:
            return _fourtu(found_4tu.group(1), found_4tu.group(2))
        raise PackageError(
            "Only a Zenodo DOI (10.5281/zenodo.<number>) or 4TU.ResearchData DOI "
            "(10.4121/...) can be followed from here. "
            f"For another DOI, give the link of the repository itself. {HELP}",
            code="refused_link",
        )
    builders = {
        "github": _github,
        "gitlab": _gitlab,
        "osf": _osf,
        "zenodo": _zenodo_link,
        "4tu": _fourtu_link,
    }
    return builders[kind](segments, page)


def _direct(kind: str, segments: list[str], page: str) -> RepositoryLink | None:
    """A link to an archive file on the host (a release asset, ``archive.zip``): the file itself."""
    last = segments[-1].lower() if segments else ""
    suffix = next(
        (s for s in sorted(ARCHIVE_SUFFIXES, key=len, reverse=True) if last.endswith(s)), ""
    )
    if not suffix:
        return None
    deeper = {
        "github": len(segments) >= 4 and segments[2] in ("archive", "releases", "raw"),
        "gitlab": "-" in segments and "archive" in segments,
        "zenodo": "files" in segments or "record" in segments or "records" in segments,
        "osf": False,
        "4tu": len(segments) >= 2 and segments[0] in ("file", "ndownloader"),
    }
    if not deeper[kind]:
        return None
    name = segments[-1][: -len(suffix)] or segments[-1]
    return RepositoryLink(kind, page, _clean_name(name), page)


def _clean_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")[:80] or "package"


def _github(segments: list[str], page: str) -> RepositoryLink:
    direct = _direct("github", segments, page)
    if direct is not None:
        return direct
    if len(segments) < 2:
        raise PackageError(
            "A GitHub link needs the owner and the repository, like https://github.com/owner/repo.",
            code="refused_link",
        )
    owner, repo = segments[0], re.sub(r"\.git$", "", segments[1])
    if not (_PART.fullmatch(owner) and _PART.fullmatch(repo)):
        raise PackageError(
            f"That is not the link of a GitHub repository. {HELP}", code="refused_link"
        )
    rest = segments[2:]
    if rest[:1] == ["blob"]:
        raise PackageError(
            "That is the link of one file. Give the repository's own link, "
            "like https://github.com/owner/repo.",
            code="refused_link",
        )
    ref = ""
    if rest[:1] == ["tree"] and len(rest) > 1:
        ref = "/".join(rest[1:])
    elif rest[:2] == ["releases", "tag"] and len(rest) > 2:
        ref = "/".join(rest[2:])
    elif rest[:1] == ["commit"] and len(rest) == 2:
        ref = rest[1]
    url = f"https://api.github.com/repos/{owner}/{repo}/zipball"
    if ref:
        url += "/" + quote(ref, safe="/")
    return RepositoryLink(
        "github", f"https://github.com/{owner}/{repo}", repo, url, ref=ref or None
    )


def _gitlab(segments: list[str], page: str) -> RepositoryLink:
    direct = _direct("gitlab", segments, page)
    if direct is not None:
        return direct
    ref = ""
    if "-" in segments:
        at = segments.index("-")
        after = segments[at + 1 :]
        segments = segments[:at]
        if after[:1] == ["tree"] and len(after) > 1:
            ref = "/".join(after[1:])
    path = [re.sub(r"\.git$", "", seg) for seg in segments]
    if len(path) < 2 or not all(_PART.fullmatch(seg) for seg in path):
        raise PackageError(
            "A GitLab link needs the group and the project, like https://gitlab.com/group/project.",
            code="refused_link",
        )
    project = "/".join(path)
    url = f"https://gitlab.com/api/v4/projects/{quote(project, safe='')}/repository/archive.zip"
    if ref:
        url += "?sha=" + quote(ref, safe="")
    return RepositoryLink("gitlab", f"https://gitlab.com/{project}", path[-1], url, ref=ref or None)


def _osf(segments: list[str], page: str) -> RepositoryLink:
    first = segments[0].lower() if segments else ""
    if first == "download" and len(segments) > 1 and _OSF_GUID.fullmatch(segments[1].lower()):
        return RepositoryLink("osf", page, f"osf-{segments[1].lower()}", page)  # a file's own link
    if not _OSF_GUID.fullmatch(first) or first in _OSF_PAGES:
        raise PackageError(
            "An OSF link is the address of a project, like https://osf.io/abcde (five letters or "
            "digits). A preprint, a user or a search page cannot be checked.",
            code="refused_link",
        )
    url = f"https://files.osf.io/v1/resources/{first}/providers/osfstorage/?zip="
    return RepositoryLink("osf", f"https://osf.io/{first}", f"osf-{first}", url)


def _zenodo(record: str) -> RepositoryLink:
    url = f"https://zenodo.org/api/records/{record}/files-archive"
    return RepositoryLink("zenodo", f"https://zenodo.org/records/{record}", f"zenodo-{record}", url)


def _zenodo_link(segments: list[str], page: str) -> RepositoryLink:
    direct = _direct("zenodo", segments, page)
    if direct is not None:
        return direct
    if segments[:1] in (["records"], ["record"]) and len(segments) > 1 and segments[1].isdigit():
        return _zenodo(segments[1])
    if segments[:2] == ["api", "records"] and len(segments) > 2 and segments[2].isdigit():
        return _zenodo(segments[2])
    if segments[:1] == ["doi"]:
        found = _ZENODO_DOI.fullmatch("/".join(segments[1:]))
        if found:
            return _zenodo(found.group(1))
    raise PackageError(
        "A Zenodo link is the address of a published record, like https://zenodo.org/records/1234567. "
        "A draft or a community page cannot be checked.",
        code="refused_link",
    )


def _is_ascii_digits(text: str) -> bool:
    return bool(text) and text.isascii() and text.isdigit()


def _looks_like_html_page(head: bytes) -> bool:
    prefix = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return prefix.startswith((b"<!doctype html", b"<html"))


def _fourtu_version(version: str | None) -> str | None:
    if version is None:
        return None
    ver = version.strip()
    if not _is_ascii_digits(ver) or int(ver) <= 0:
        raise PackageError(
            "A 4TU.ResearchData version must be a positive number.", code="refused_link"
        )
    return str(int(ver))


def _fourtu(article_id: str, version: str | None = None) -> RepositoryLink:
    ident = article_id.lower()
    ver = _fourtu_version(version)
    api_url = f"https://data.4tu.nl/v2/articles/{ident}"
    if ver is not None:
        api_url += f"/versions/{ver}"
    if _FOURTU_UUID.fullmatch(ident):
        page = f"https://data.4tu.nl/datasets/{ident}" + (f"/{ver}" if ver else "")
    else:
        page = f"https://data.4tu.nl/articles/_/{ident}" + (f"/{ver}" if ver else "")
    return RepositoryLink(
        "4tu", page, _clean_name(f"4tu-{ident}"), api_url, ref=f"v{ver}" if ver else None
    )


def _fourtu_legacy_uuid(uuid_value: str, version: str | None = None) -> RepositoryLink:
    """Legacy ``10.4121/uuid:<uuid>`` DOI: resolved via doi.org's handle API before v2 fetch."""
    ident = uuid_value.lower()
    ver = _fourtu_version(version)
    handle = quote(f"10.4121/uuid:{ident}", safe="")
    api_url = f"https://doi.org/api/handles/{handle}?type=URL"
    page = f"https://doi.org/10.4121/uuid:{ident}" + (f".v{ver}" if ver else "")
    return RepositoryLink(
        "4tu", page, _clean_name(f"4tu-{ident}"), api_url, ref=f"v{ver}" if ver else None
    )


def _fourtu_link(segments: list[str], page: str) -> RepositoryLink:
    direct = _direct("4tu", segments, page)
    if direct is not None:
        return direct
    if (
        segments[:1] == ["datasets"]
        and len(segments) in (2, 3)
        and _FOURTU_UUID.fullmatch(segments[1])
    ):
        if len(segments) == 2:
            return _fourtu(segments[1])
        if _is_ascii_digits(segments[2]):
            return _fourtu(segments[1], segments[2])
    if segments[:2] == ["v2", "articles"] and len(segments) in (3, 5):
        ident = segments[2]
        if _is_ascii_digits(ident) or _FOURTU_UUID.fullmatch(ident):
            if len(segments) == 3:
                return _fourtu(ident)
            if segments[3] == "versions" and _is_ascii_digits(segments[4]):
                return _fourtu(ident, segments[4])
    if segments[:1] == ["articles"]:
        if len(segments) == 2 and _is_ascii_digits(segments[1]):
            return _fourtu(segments[1])
        if len(segments) == 3 and _is_ascii_digits(segments[1]) and _is_ascii_digits(segments[2]):
            return _fourtu(segments[1], segments[2])
        if len(segments) == 3 and segments[1] == "_" and _is_ascii_digits(segments[2]):
            return _fourtu(segments[2])
        if (
            len(segments) == 4
            and segments[1] == "_"
            and _is_ascii_digits(segments[2])
            and _is_ascii_digits(segments[3])
        ):
            return _fourtu(segments[2], segments[3])
        if (
            len(segments) == 4
            and segments[1] != "_"
            and _FOURTU_ARTICLE_TYPE.fullmatch(segments[1])
            and _is_ascii_digits(segments[3])
        ):
            return _fourtu(segments[3])
        if (
            len(segments) == 5
            and segments[1] != "_"
            and _FOURTU_ARTICLE_TYPE.fullmatch(segments[1])
            and _is_ascii_digits(segments[3])
            and _is_ascii_digits(segments[4])
        ):
            return _fourtu(segments[3], segments[4])
    if segments[:1] == ["doi"]:
        doi_path = "/".join(segments[1:])
        found_legacy = _FOURTU_LEGACY_DOI.fullmatch(doi_path)
        if found_legacy is not None:
            return _fourtu_legacy_uuid(found_legacy.group(1), found_legacy.group(2))
        found = _FOURTU_DOI.fullmatch(doi_path)
        if found is not None:
            return _fourtu(found.group(1), found.group(2))
    raise PackageError(
        "A 4TU.ResearchData link is the address of a published dataset or article, like "
        "https://data.4tu.nl/datasets/<uuid> or https://doi.org/10.4121/<id>.",
        code="refused_link",
    )


# -- a link is only followed to where a link may lead ----------------------------------------


def _proxy() -> str | None:
    """The proxy that https connections go through (``HTTPS_PROXY``, ``ALL_PROXY``, or the
    system's setting, as urllib reads them), as a URL; ``None`` when there is none."""
    proxies = urllib.request.getproxies()
    proxy = proxies.get("https") or proxies.get("all")
    if not proxy:
        return None
    return proxy if "://" in proxy else f"http://{proxy}"


def _proxied(host: str) -> bool:
    """Whether a proxy sets up the connection to *host* (then the proxy decides where it goes).

    This alone decides it: the client of proxied hops is given the proxy explicitly and reads
    nothing from the environment (see :func:`_proxied_client`), so a host that is not proxied
    here is never sent to the proxy, and one that is never bypasses it.
    """
    return _proxy() is not None and not urllib.request.proxy_bypass(host)


def _host_allowed(host: str, kind: str, *, rules: tuple[str, ...] | None = None) -> bool:
    """Whether *host* is on the allowlist for repository *kind* (or explicit *rules*)."""
    allow = ALLOWED_HOSTS.get(kind, ()) if rules is None else rules
    for rule in allow:
        if rule.startswith("."):
            if host.endswith(rule) and len(host) > len(rule):
                return True
        elif host == rule:
            return True
    return False


#: IPv6 ranges that carry an IPv4 address in their last 32 bits (NAT64's well-known prefix, the
#: IPv4-translated form of stateless translation and the deprecated IPv4-compatible form): the
#: address is as public as the IPv4 one inside
_EMBEDS_IPV4 = (
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("::ffff:0:0:0/96"),
    ipaddress.IPv6Network("::/96"),
)
#: deprecated site-local IPv6 (a private network's, never globally routed)
_SITE_LOCAL = ipaddress.IPv6Network("fec0::/10")


def _public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _SITE_LOCAL:
            return False
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif any(ip in net for net in _EMBEDS_IPV4):
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFF_FFFF)
    return ip.is_global and not ip.is_multicast


def _lookup(host: str, deadline: float | None = None) -> list[Any]:
    """``socket.getaddrinfo(host, 443)``, given up on after :data:`LOOKUP_SECONDS` or at
    *deadline* (``OSError``), and watching for a stop meanwhile.

    The lookup runs in a daemon thread of its own: one the system's resolver keeps waiting is
    left to the resolver's own time limit, holding nothing, while the download returns on time.
    """
    from metacheck import http

    found: list[Any] = []
    failed: list[Exception] = []
    done = threading.Event()

    def run() -> None:
        try:
            found.extend(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except Exception as exc:  # a lookup error of any kind is "could not look it up"
            failed.append(exc)
        finally:
            done.set()

    threading.Thread(target=run, name="pytacheck-lookup", daemon=True).start()
    end = time.monotonic() + LOOKUP_SECONDS
    if deadline is not None:
        end = min(end, deadline)
    while not done.wait(max(0.0, min(0.25, end - time.monotonic()))):
        http.check_interrupt()
        if time.monotonic() >= end:
            raise OSError("the name lookup took too long")
    if failed:
        raise OSError("the name could not be looked up") from failed[0]
    return found


class _Unresolved(PackageError):
    """The name of a hop could not be looked up (tried again, like a connection that failed)."""


def _check_hop(url: str, kind: str, *, allowlist: bool = True) -> str | None:
    """Validate an address a download may be sent to, returning a validated IP to pin or ``None``.

    The first of :func:`_hop_addresses`, for a caller that only needs the check and connects
    by name itself (``None`` when a proxy sets up the connection). A name that cannot be looked
    up, or not within :data:`LOOKUP_SECONDS`, is not let through unchecked: that raises
    :class:`~metacheck.datapackage.PackageError` with ``code="unreachable"``, since the
    caller's own lookup could find what this one did not. ``allowlist=False`` skips the host
    allowlist (and nothing else): for a caller whose host is a setting, such as the PsyArXiv
    download, which still needs a public https name.
    """
    found = _hop_addresses(url, kind, allowlist=allowlist)
    return None if found is None else found[0]


def _hop_addresses(
    url: str,
    kind: str,
    *,
    allowlist: bool = True,
    allowed_hosts: tuple[str, ...] | None = None,
    deadline: float | None = None,
) -> list[str] | None:
    """Validate an address a download may be sent to, returning the validated IPs to pin.

    Every hop must be https on port 443, to a hostname on :data:`ALLOWED_HOSTS` for *kind*
    (never an IP literal or local name). When no HTTPS/ALL proxy applies to the host, DNS is
    resolved here and every returned address must be globally routable (non-multicast); all of
    them are returned, in the resolver's order, so the caller can pin the connection to one and
    try the next when it cannot connect (as a socket connect without pinning does). When a proxy
    applies, ``None`` is returned so httpx connects through the proxy. The lookup is given up
    on at *deadline* (or after :data:`LOOKUP_SECONDS`) like one that failed.
    """
    where = NAMES.get(kind, "the repository")
    refusal = PackageError(
        f"The link from {where} leads somewhere this is not allowed to fetch from",
        code="refused_link",
    )
    try:
        parts = urlsplit(url)
        raw_host = (parts.hostname or "").lower().rstrip(".")
        host = raw_host.encode("idna").decode("ascii") if raw_host else ""
        port = parts.port
    except (ValueError, UnicodeError):
        raise refusal from None
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise refusal
    if port not in (None, 443):
        raise refusal
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(host)  # an address in place of a name
        raise refusal
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise refusal
    if allowlist and not _host_allowed(host, kind, rules=allowed_hosts):
        raise refusal
    if _proxied(host):
        return None
    try:
        infos = _lookup(host, deadline)
    except OSError:
        raise _Unresolved(
            f"Could not reach {where}. Check the internet connection and try again.",
            code="unreachable",
        ) from None
    found = list(dict.fromkeys(str(info[4][0]) for info in infos))
    if not found or not all(_public(address) for address in found):
        raise refusal
    return list(dict.fromkeys(address.split("%", 1)[0] for address in found))


def _pin_url(url: str, address: str) -> tuple[str, str]:
    """Rewrite *url* to connect directly to *address*, returning ``(pinned_url, host)``."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".").encode("idna").decode("ascii")
    pinned_host = f"[{address}]" if ":" in address else address
    return parts._replace(netloc=pinned_host).geturl(), host


def _ref_from_url(url: str, kind: str) -> str | None:
    """Extract a branch, tag or commit ref from a redirect URL when the host names it."""
    if kind == "github":
        parts = urlsplit(url)
        if (parts.hostname or "").lower() == "codeload.github.com":
            found = _GITHUB_CODELOAD_REF.match(parts.path)
            if found:
                ref = found.group(1).strip("/")
                return ref or None
    return None


# -- the download ---------------------------------------------------------------------------


def _tokens(link: RepositoryLink) -> dict[str, str]:
    """The headers that carry the token for the host, if there is one: the one set for this
    session (``api_keys_use()``, as a hosted job sets a visitor's own), else this computer's."""
    try:
        if link.kind == "github":
            from metacheck.archives.api_keys import github_pat

            token = github_pat() or ""
            return {"Authorization": f"token {token}"} if token else {}
        if link.kind == "gitlab":
            from metacheck.archives.gitlab import gitlab_pat

            pat = str(gitlab_pat() or "")
            return {"PRIVATE-TOKEN": pat} if pat else {}
        if link.kind == "osf":
            from metacheck.archives.osf_helpers import osf_pat

            osf = osf_pat()
            return {"Authorization": f"Bearer {osf}"} if osf else {}
        if link.kind == "4tu":
            from metacheck.archives.fourtu import researchdata4tu_pat

            fourtu = researchdata4tu_pat()
            return {"Authorization": f"token {fourtu}"} if fourtu else {}
    except Exception:
        return {}
    return {}


def _ratelimit_remaining(resp: httpx.Response) -> str | None:
    value = resp.headers.get("x-ratelimit-remaining") or resp.headers.get("ratelimit-remaining")
    return str(value) if value is not None else None


def _rate_limited(resp: httpx.Response) -> bool:
    """Whether *resp* says the host's limit on requests is used up: a 429, no requests remaining,
    or a 403 that says when to try again (GitHub's secondary limit has ``Retry-After`` and
    no count of what remains)."""
    status = resp.status_code
    return (
        status == 429
        or (status in (401, 403) and _ratelimit_remaining(resp) == "0")
        or (status == 403 and "retry-after" in resp.headers)
    )


def _failure(link: RepositoryLink, resp: httpx.Response, credentials: bool) -> PackageError:
    where = link.host_name
    status = resp.status_code
    if status in (404, 410):
        return PackageError(
            f"{where} did not find the repository. Check the link, and that the repository is public.",
            code="not_found",
        )
    if _rate_limited(resp):
        tip = (
            ""
            if not credentials
            else f" Setting a token for {where} on this computer lifts the limit."
        )
        return PackageError(
            f"{where}'s limit on requests is used up. Try again in a while.{tip}",
            code="host_limit",
        )
    if status in (401, 403):
        return PackageError(
            f"{where} did not let this fetch the repository: it is private, or needs a login. "
            "Only public repositories can be checked from a link; download it and give the archive.",
            code="private",
        )
    return PackageError(
        f"{where} did not answer well ({status}). Try again in a few minutes.",
        code="unreachable",
    )


def _too_long() -> PackageError:
    return PackageError(
        "The download took too long, so it was stopped. Try again later.", code="unreachable"
    )


def _left(deadline: float) -> float:
    """Seconds left before *deadline* (0 once it has passed)."""
    return max(0.0, deadline - time.monotonic())


def _timeouts(deadline: float) -> httpx.Timeout:
    """One request's time limits: the clients' own, none of them longer than the time left.

    The watchdog reaches a connection from its TLS handshake on, so this is what holds the TCP
    connect (to the host, or to a proxy) and a proxy's answer that does not come to the deadline.
    """
    import httpx

    left = _left(deadline)
    if left <= 0:
        raise _too_long()
    return httpx.Timeout(min(_READ_SECONDS, left), connect=min(_CONNECT_SECONDS, left))


def _check_encoding(resp: httpx.Response, host_name: str) -> None:
    """Refuse a body compressed in transit (``identity`` was asked for): it would be expanded in
    memory before it is counted."""
    encoding = resp.headers.get("content-encoding", "").strip().lower()
    if encoding not in ("", "identity"):
        raise PackageError(
            f"{host_name} sent the download compressed in transit, which is not taken from a "
            "link. Download it yourself and give the archive.",
            code="not_archive",
        )


def _suffix(head: bytes, ustar: bytes) -> str | None:
    """The archive name ending for a file by what it starts with, or ``None`` if it is no archive."""
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return ".zip"
    if head[:2] == b"\x1f\x8b":
        return ".tar.gz"
    if head[:3] == b"BZh":
        return ".tar.bz2"
    if head[:6] == b"\xfd7zXZ\x00":
        return ".tar.xz"
    if ustar[:5] == b"ustar":
        return ".tar"
    return None


def _open_response(
    url: str,
    link: RepositoryLink,
    *,
    accept: str,
    credentials: bool,
    deadline: float,
    pinned_client: httpx.Client,
    proxied_client: httpx.Client | None,
    allowed_hosts: tuple[str, ...] | None = None,
) -> tuple[httpx.Response, str | None]:
    """Send GET to *url*, validating every hop, pinning IP when unproxied, and retrying 429/5xx.

    The caller owns the returned open streaming response and must close it. Every hop asks for
    the body as it is (``Accept-Encoding: identity``), so what is counted is what is kept.
    """
    import httpx

    from metacheck import http

    plain = {"Accept": accept, "Accept-Encoding": "identity"}
    headers = dict(plain)
    if credentials and urlsplit(url).hostname == API_HOSTS.get(link.kind):
        headers = {**headers, **_tokens(link)}  # to the host's own API, never beyond it
    redirects = 0
    attempt = 1
    detected_ref: str | None = link.ref
    while True:
        http.check_interrupt()
        if time.monotonic() >= deadline:
            raise _too_long()
        resp: httpx.Response | None = None
        try:
            addresses = _hop_addresses(
                url, link.kind, allowed_hosts=allowed_hosts, deadline=deadline
            )
            if addresses is not None:
                resp = _send_pinned(pinned_client, url, addresses, headers, deadline)
            else:
                if proxied_client is None:  # the proxy settings changed during the download
                    raise _Unresolved(
                        f"Could not reach {link.host_name}. Try again.", code="unreachable"
                    )
                request = proxied_client.build_request(
                    "GET", url, headers=headers, timeout=_timeouts(deadline)
                )
                resp = proxied_client.send(request, stream=True, follow_redirects=False)
            status = resp.status_code
            if resp.is_redirect and resp.headers.get("location"):
                location = resp.headers["location"]
                resp.close()
                resp = None
                redirects += 1
                if redirects > MAX_REDIRECTS:
                    raise PackageError(
                        f"{link.host_name} sent this fetch round in circles", code="unreachable"
                    )
                url = urljoin(url, location)
                if detected_ref is None:
                    detected_ref = _ref_from_url(url, link.kind)
                headers = dict(plain)  # a token goes to the host's own API only
                continue
            if status in RETRY_STATUSES and attempt < TRIES:
                wait = _retry_after(resp)
                resp.close()
                resp = None
                attempt += 1
                http.sleep(min(wait, _left(deadline)))  # the next try is not past the deadline
                continue
            return resp, detected_ref
        except (httpx.TransportError, httpx.TimeoutException, _Unresolved):
            if resp is not None:
                resp.close()
            if time.monotonic() >= deadline:  # the watchdog shut the connection down
                raise _too_long() from None
            if attempt >= TRIES:
                raise PackageError(
                    f"Could not reach {link.host_name}. Check the internet connection and try again.",
                    code="unreachable",
                ) from None
            attempt += 1
            http.sleep(min(2.0 * attempt, _left(deadline)))
        except BaseException:
            if resp is not None:
                resp.close()
            raise


def _send_pinned(
    client: httpx.Client,
    url: str,
    addresses: list[str],
    headers: dict[str, str],
    deadline: float,
) -> httpx.Response:
    """GET *url* over a connection to one of *addresses*, keeping its name for ``Host`` and SNI.

    An address that cannot be connected to (no route over IPv6, say) hands on to the next one,
    in the resolver's order; the last one's failure is raised.
    """
    import httpx

    for index, address in enumerate(addresses):
        pinned_url, host = _pin_url(url, address)
        request = client.build_request(
            "GET",
            pinned_url,
            headers={**headers, "Host": host},
            extensions={"sni_hostname": host},
            timeout=_timeouts(deadline),
        )
        try:
            return client.send(request, stream=True, follow_redirects=False)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if index == len(addresses) - 1 or time.monotonic() > deadline:
                raise
    raise AssertionError("unreachable: addresses is never empty")


def _ssl_context() -> ssl.SSLContext:
    """The usual certificates, with the settings the shared client reads from the environment
    (``SSL_CERT_FILE``, ``SSL_CERT_DIR``), read here explicitly for clients that trust nothing
    else from it."""
    import httpx

    return httpx.create_ssl_context(trust_env=True)


def _pinned_client(context: ssl.SSLContext | None = None) -> httpx.Client:
    """The client for pinned hops: no proxy, no kept connections, the usual certificates.

    ``trust_env=False`` keeps proxies out (a pinned hop is one no proxy applies to), so the
    certificates come from :func:`_ssl_context` (or *context*, one made by it). Keep-alive is
    off, so two names that share an address never share a TLS session.
    """
    import httpx

    from metacheck import http

    return httpx.Client(
        http2=False,
        follow_redirects=False,
        trust_env=False,
        verify=context if context is not None else _ssl_context(),
        timeout=httpx.Timeout(_READ_SECONDS, connect=_CONNECT_SECONDS),
        limits=httpx.Limits(max_keepalive_connections=0),
        headers={"User-Agent": http._user_agent()},
    )


def _proxied_client(proxy: str, context: ssl.SSLContext) -> httpx.Client:
    """The client for hops a proxy sets up: through *proxy*, named explicitly.

    ``trust_env=False``: httpx does not choose by the proxy settings itself (it reads
    ``NO_PROXY`` otherwise than :func:`_proxied` does), so a hop goes through the proxy exactly
    when :func:`_proxied` says so, and has its addresses checked here exactly when not.
    """
    import httpx

    from metacheck import http

    return httpx.Client(
        proxy=proxy,
        http2=False,
        follow_redirects=False,
        trust_env=False,
        verify=context,
        timeout=httpx.Timeout(_READ_SECONDS, connect=_CONNECT_SECONDS),
        limits=httpx.Limits(max_keepalive_connections=0),
        headers={"User-Agent": http._user_agent()},
    )


def _shut(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):  # already closed
        socket.socket.shutdown(sock, socket.SHUT_RDWR)


class _Watchdog:
    """Shut down a download's connections at its deadline, whatever they are waiting for.

    A read timeout counts one read, so a host that sends a byte at a time (of the headers, say)
    could hold a download open for ever; the deadline is checked between reads as well, but only
    this reaches a read that waits. Each TLS connection of the download is watched from its
    handshake on (:meth:`ssl_context`); a shut-down connection fails its read at once, and one
    whose handshake starts after the deadline is shut down then. What comes before the
    handshake (the TCP connect, a proxy's answer to ``CONNECT``) has the request's own time
    limits instead, none longer than the time left (:func:`_timeouts`). A connection tunnelled
    through an ``https://`` proxy is not watched: its TLS runs over the proxy's own connection.
    """

    def __init__(self, deadline: float) -> None:
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self.fired = False
        self._deadline = deadline
        self._timer: threading.Timer | None = None

    def __enter__(self) -> _Watchdog:
        self._timer = threading.Timer(max(0.0, self._deadline - time.monotonic()), self._fire)
        self._timer.daemon = True
        self._timer.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.cancel()

    def watch(self, sock: socket.socket) -> None:
        with self._lock:
            if not self.fired:
                self._sockets.append(sock)
                return
        _shut(sock)

    def _fire(self) -> None:
        with self._lock:
            self.fired = True
            sockets, self._sockets = self._sockets, []
        for sock in sockets:
            _shut(sock)

    def cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        with self._lock:
            self._sockets.clear()

    def ssl_context(self) -> ssl.SSLContext:
        """:func:`_ssl_context`, whose connections this watches."""
        context = _ssl_context()
        watchdog = self

        class _Watched(ssl.SSLSocket):
            def do_handshake(self, block: bool = False) -> None:
                watchdog.watch(self)
                super().do_handshake(block)

        context.sslsocket_class = _Watched
        return context


def _read_json_capped(resp: httpx.Response, max_bytes: int, deadline: float, host_name: str) -> Any:
    """Read a JSON response body up to *max_bytes* within *deadline*."""
    from metacheck import http

    _check_encoding(resp, host_name)
    buf = bytearray()
    for chunk in resp.iter_bytes():
        http.check_interrupt()
        if time.monotonic() > deadline:
            raise _too_long()
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise PackageError(
                f"{host_name} returned a file listing that is too large to read.",
                code="too_large",
            )
    try:
        return json.loads(buf.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise PackageError(
            f"{host_name} did not return a readable file listing.", code="unreachable"
        ) from None


def _parse_zenodo_entries(payload: Any, record_id: str) -> list[tuple[str, str, int | None]]:
    """Extract ``(key, download_url, size)`` entries from a Zenodo files or record JSON payload."""
    if isinstance(payload, dict):
        access = payload.get("access")
        if isinstance(access, dict) and access.get("files") == "restricted":
            raise PackageError(
                "Zenodo did not let this fetch the repository: it is private, or needs a login. "
                "Only public repositories can be checked from a link; download it and give the archive.",
                code="private",
            )
        if payload.get("enabled") is False:
            raise PackageError(
                "Zenodo did not let this fetch the repository: it is private, or needs a login. "
                "Only public repositories can be checked from a link; download it and give the archive.",
                code="private",
            )
        raw_files: Any = None
        if "entries" in payload:
            raw_files = payload["entries"]
        elif "files" in payload:
            files_obj = payload["files"]
            if isinstance(files_obj, dict):
                if files_obj.get("enabled") is False:
                    raise PackageError(
                        "Zenodo did not let this fetch the repository: it is private, or needs a login. "
                        "Only public repositories can be checked from a link; download it and give the archive.",
                        code="private",
                    )
                raw_files = files_obj.get("entries", files_obj)
            else:
                raw_files = files_obj
    elif isinstance(payload, list):
        raw_files = payload
    else:
        raw_files = None

    if isinstance(raw_files, dict):
        items = list(raw_files.values())
    elif isinstance(raw_files, list):
        items = raw_files
    else:
        items = []

    entries: list[tuple[str, str, int | None]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = item.get("key") or item.get("filename")
        if not isinstance(key, str) or not key.strip():
            continue
        raw_links = item.get("links")
        links_obj: dict[str, Any] = raw_links if isinstance(raw_links, dict) else {}
        file_url = links_obj.get("content") or links_obj.get("download") or links_obj.get("self")
        if not isinstance(file_url, str) or not file_url.strip():
            file_url = (
                f"https://zenodo.org/api/records/{record_id}/files/{quote(key, safe='/')}/content"
            )
        raw_size = item.get("size") if "size" in item else item.get("filesize")
        size = raw_size if isinstance(raw_size, int) and not isinstance(raw_size, bool) else None
        entries.append((key, file_url, size))
    return entries


def _unique_member(key: str, idx: int, seen: set[str]) -> str:
    """A safe, unique relative POSIX path for a Zenodo file inside the assembled zip."""
    rel = _safe_relpath(key)
    if rel is None:
        base = _clean_name(key.replace("\\", "/").rsplit("/", 1)[-1])
        rel = base or f"file_{idx}"
    candidate = rel
    n = 2
    while candidate in seen:
        stem, dot, ext = rel.rpartition(".")
        candidate = f"{stem}_{n}.{ext}" if dot and stem else f"{rel}_{n}"
        n += 1
    seen.add(candidate)
    return candidate


def _fetch_zenodo_files(
    link: RepositoryLink,
    record_id: str,
    folder: Path,
    part: Path,
    *,
    max_bytes: int,
    deadline: float,
    credentials: bool,
    tick: Callable[[float, str], None],
    pinned_client: httpx.Client,
    proxied_client: httpx.Client | None,
) -> FetchedArchive:
    """Fallback when Zenodo's ``files-archive`` returns 403: list and download files into a zip."""
    from metacheck import http

    listing_urls = (
        f"https://zenodo.org/api/records/{record_id}/files",
        f"https://zenodo.org/api/records/{record_id}",
    )
    payload: Any = None
    for i, listing_url in enumerate(listing_urls):
        resp, _ = _open_response(
            listing_url,
            link,
            accept="application/json",
            credentials=credentials,
            deadline=deadline,
            pinned_client=pinned_client,
            proxied_client=proxied_client,
        )
        try:
            status = resp.status_code
            if status in (404, 405) and i + 1 < len(listing_urls):
                continue
            if status >= 400:
                raise _failure(link, resp, credentials)
            payload = _read_json_capped(
                resp, min(max_bytes, _ZENODO_LISTING_MAX_BYTES), deadline, link.host_name
            )
            break
        finally:
            resp.close()

    entries = _parse_zenodo_entries(payload, record_id)
    if not entries:
        raise PackageError("Zenodo record has no files to download.", code="not_archive")

    truncated_files = ZENODO_MAX_FILES if len(entries) > ZENODO_MAX_FILES else None
    selected = entries[:ZENODO_MAX_FILES]

    announced_total = sum(s for _, _, s in selected if s is not None and s > 0)
    if announced_total > max_bytes:
        raise PackageError(
            f"The download is {_size(announced_total)}, more than the {_size(max_bytes)} "
            "this takes from a link. Download it yourself and give the archive.",
            code="too_large",
        )

    written = 0
    seen: set[str] = set()
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
            for idx, (key, file_url, _hint) in enumerate(selected, 1):
                http.check_interrupt()
                if time.monotonic() > deadline:
                    raise _too_long()
                member = _unique_member(key, idx, seen)
                resp, _ = _open_response(
                    file_url,
                    link,
                    accept="*/*",
                    credentials=credentials,
                    deadline=deadline,
                    pinned_client=pinned_client,
                    proxied_client=proxied_client,
                )
                try:
                    if resp.status_code >= 400:
                        raise _failure(link, resp, credentials)
                    _check_encoding(resp, link.host_name)
                    announced = resp.headers.get("content-length", "")
                    if announced.isdigit() and written + int(announced) > max_bytes:
                        raise PackageError(
                            f"The download is {_size(written + int(announced))}, more than the "
                            f"{_size(max_bytes)} this takes from a link. Download it yourself "
                            "and give the archive.",
                            code="too_large",
                        )
                    with zf.open(member, "w") as out:
                        reported = written
                        for chunk in resp.iter_bytes():  # as it arrives (see _stream)
                            http.check_interrupt()
                            written += len(chunk)
                            if written > max_bytes:
                                raise PackageError(
                                    f"The download is bigger than the {_size(max_bytes)} this "
                                    "takes from a link. Download it yourself and give the archive.",
                                    code="too_large",
                                )
                            if time.monotonic() > deadline:
                                raise _too_long()
                            out.write(chunk)
                            if written - reported >= _TICK_BYTES:
                                reported = written
                                tick(
                                    idx / len(selected),
                                    f"Downloading file {idx} of {len(selected)} ({_size(written)})",
                                )
                        tick(
                            idx / len(selected),
                            f"Downloading file {idx} of {len(selected)} ({_size(written)})",
                        )
                finally:
                    resp.close()
    except BaseException:
        part.unlink(missing_ok=True)
        raise

    target = folder / f"{link.name}.zip"
    part.replace(target)
    return FetchedArchive(
        path=target,
        link=link,
        size=target.stat().st_size,
        ref=None,
        truncated_files=truncated_files,
        requested_ref=link.ref,
        declared_files=len(entries),
        fetched_files=len(selected),
    )


def _resolve_fourtu_legacy_uuid(
    link: RepositoryLink,
    *,
    max_bytes: int,
    deadline: float,
    pinned_client: httpx.Client,
    proxied_client: httpx.Client | None,
) -> tuple[str, str | None]:
    """Resolve a legacy ``10.4121/uuid:<uuid>`` DOI through doi.org's handle API.

    Returns ``(article_id, registered_version)`` where *article_id* is the numeric article ID or
    dataset UUID accepted by ``data.4tu.nl/v2/articles/<id>``.
    """
    resp, _ = _open_response(
        link.archive_url,
        link,
        accept="application/json",
        credentials=False,
        deadline=deadline,
        pinned_client=pinned_client,
        proxied_client=proxied_client,
        allowed_hosts=("doi.org",),
    )
    try:
        if resp.status_code in (404, 410):
            raise PackageError(
                "4TU.ResearchData did not find the repository. "
                "Check the link, and that the repository is public.",
                code="not_found",
            )
        if resp.status_code >= 400:
            raise _failure(link, resp, credentials=False)
        if resp.status_code != 200:
            raise PackageError(
                f"doi.org did not answer well ({resp.status_code}). Try again in a few minutes.",
                code="unreachable",
            )
        payload = _read_json_capped(
            resp, min(max_bytes, _FOURTU_LISTING_MAX_BYTES), deadline, "doi.org"
        )
    finally:
        resp.close()

    if not isinstance(payload, dict):
        raise PackageError(
            "Could not resolve this legacy 4TU.ResearchData DOI to a dataset record.",
            code="unreachable",
        )
    response_code = payload.get("responseCode")
    if response_code == 100:
        raise PackageError(
            "4TU.ResearchData did not find the repository. "
            "Check the link, and that the repository is public.",
            code="not_found",
        )
    if response_code != 1:
        raise PackageError(
            "Could not resolve this legacy 4TU.ResearchData DOI to a dataset record.",
            code="unreachable",
        )
    values = payload.get("values")
    if isinstance(values, list):
        for entry in values:
            if not isinstance(entry, dict) or str(entry.get("type") or "").upper() != "URL":
                continue
            data = entry.get("data")
            target = data.get("value") if isinstance(data, dict) else None
            if not isinstance(target, str):
                continue
            cleaned = target.strip()
            for pattern in (_FOURTU_HANDLE_TARGET_ARTICLE, _FOURTU_HANDLE_TARGET_DATASET):
                matched = pattern.fullmatch(cleaned)
                if matched is not None:
                    return matched.group(1).lower(), matched.group(2)
    raise PackageError(
        "Could not resolve this legacy 4TU.ResearchData DOI to a 4TU.ResearchData dataset.",
        code="not_found",
    )


def _fourtu_resolved_version(payload: dict[str, Any], queried_version: str | None) -> str | None:
    raw_ver = payload.get("version")
    if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) and raw_ver > 0:
        return f"v{raw_ver}"
    if isinstance(raw_ver, str) and _is_ascii_digits(raw_ver.strip()) and int(raw_ver.strip()) > 0:
        return f"v{int(raw_ver.strip())}"
    doi = payload.get("doi")
    if isinstance(doi, str):
        matched = _FOURTU_DOI_VERSION.search(doi.strip())
        if matched is not None and int(matched.group(1)) > 0:
            return f"v{int(matched.group(1))}"
    if queried_version is not None:
        return f"v{int(queried_version)}"
    return None


def _parse_fourtu_manifest(
    payload: Any,
    *,
    requested_ref: str | None,
    queried_version: str | None,
) -> tuple[
    list[tuple[str, str, int | None, str | None]],
    int,
    tuple[str, ...],
    str | None,
]:
    """Validate a 4TU.ResearchData article JSON record and extract downloadable files."""
    if not isinstance(payload, dict):
        raise PackageError(
            "4TU.ResearchData did not return a readable dataset record.", code="unreachable"
        )
    if str(payload.get("status") or "").strip().lower() == "maintenance":
        raise PackageError(
            "4TU.ResearchData is currently in maintenance mode. Try again later.",
            code="unreachable",
        )
    if (
        payload.get("is_embargoed") is True
        or payload.get("is_confidential") is True
        or (bool(payload.get("embargo_type")) and "files" not in payload)
    ):
        raise PackageError(
            "4TU.ResearchData did not let this fetch the repository: it is embargoed or "
            "restricted. Only public repositories can be checked from a link; download it "
            "and give the archive.",
            code="private",
        )

    resolved_ref = _fourtu_resolved_version(payload, queried_version)
    if requested_ref is not None and resolved_ref is not None and resolved_ref != requested_ref:
        raise PackageError(
            f"4TU.ResearchData returned {resolved_ref} instead of requested version "
            f"{requested_ref}.",
            code="not_found",
        )

    raw_files = payload.get("files")
    items = raw_files if isinstance(raw_files, list) else []
    declared_files = 0
    downloadable: list[tuple[str, str, int | None, str | None]] = []
    skipped_remote: list[str] = []

    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        declared_files += 1
        raw_name = item.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else f"file_{idx}"
        if item.get("is_link_only") is True:
            skipped_remote.append(f"{name} (external link only)")
            continue
        if item.get("is_incomplete") is True:
            skipped_remote.append(f"{name} (incomplete on repository)")
            continue
        dl_url = item.get("download_url")
        if not isinstance(dl_url, str) or not dl_url.strip():
            skipped_remote.append(f"{name} (no download URL)")
            continue
        raw_size = item.get("size")
        size = (
            raw_size
            if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size >= 0
            else None
        )
        raw_md5 = item.get("computed_md5")
        md5_str = raw_md5.strip().lower() if isinstance(raw_md5, str) else ""
        expected_md5 = md5_str if _MD5_HEX.fullmatch(md5_str) else None
        downloadable.append((name, dl_url.strip(), size, expected_md5))

    if payload.get("is_metadata_record") is True and not downloadable:
        raise PackageError(
            "4TU.ResearchData record is metadata-only and has no files to download.",
            code="not_archive",
        )
    if declared_files == 0:
        raise PackageError("4TU.ResearchData record has no files to download.", code="not_archive")
    if not downloadable:
        raise PackageError(
            "4TU.ResearchData record has no downloadable files (only external links or "
            "incomplete entries).",
            code="not_archive",
        )

    return downloadable, declared_files, tuple(skipped_remote), resolved_ref


def _fetch_fourtu(
    link: RepositoryLink,
    folder: Path,
    part: Path,
    *,
    max_bytes: int,
    deadline: float,
    credentials: bool,
    tick: Callable[[float, str], None],
    pinned_client: httpx.Client,
    proxied_client: httpx.Client | None,
) -> FetchedArchive:
    """Fetch a 4TU.ResearchData dataset using Djehuty's Figshare-compatible v2 API."""
    from metacheck import http

    requested_ref = link.ref
    queried_version: str | None = None
    article_url = link.archive_url

    if _FOURTU_HANDLE_API.fullmatch(article_url):
        resolved_id, registered_ver = _resolve_fourtu_legacy_uuid(
            link,
            max_bytes=max_bytes,
            deadline=deadline,
            pinned_client=pinned_client,
            proxied_client=proxied_client,
        )
        queried_version = requested_ref.lstrip("v") if requested_ref else registered_ver
        article_url = f"https://data.4tu.nl/v2/articles/{resolved_id}"
        if queried_version is not None:
            article_url += f"/versions/{int(queried_version)}"
    else:
        matched_api = _FOURTU_ARTICLE_API.fullmatch(article_url)
        if matched_api is not None:
            queried_version = matched_api.group(2)

    resp, _ = _open_response(
        article_url,
        link,
        accept="application/json",
        credentials=credentials,
        deadline=deadline,
        pinned_client=pinned_client,
        proxied_client=proxied_client,
    )
    try:
        if resp.status_code in (404, 410) and requested_ref is not None:
            raise PackageError(
                f"4TU.ResearchData did not find version {requested_ref} of this dataset. "
                "Check the link and version number.",
                code="not_found",
            )
        if resp.status_code >= 400:
            raise _failure(link, resp, credentials)
        if resp.status_code != 200:
            raise PackageError(
                f"{link.host_name} did not answer well ({resp.status_code}). "
                "Try again in a few minutes.",
                code="unreachable",
            )
        payload = _read_json_capped(
            resp, min(max_bytes, _FOURTU_LISTING_MAX_BYTES), deadline, link.host_name
        )
    finally:
        resp.close()

    downloadable, declared_files, skipped_remote, resolved_ref = _parse_fourtu_manifest(
        payload,
        requested_ref=requested_ref,
        queried_version=queried_version,
    )

    truncated_files = FOURTU_MAX_FILES if len(downloadable) > FOURTU_MAX_FILES else None
    selected = downloadable[:FOURTU_MAX_FILES]

    announced_total = sum(s for _, _, s, _ in selected if s is not None and s > 0)
    if announced_total > max_bytes:
        raise PackageError(
            f"The download is {_size(announced_total)}, more than the {_size(max_bytes)} "
            "this takes from a link. Download it yourself and give the archive.",
            code="too_large",
        )

    # Single archive file: stream directly without double-wrapping in another zip.
    if (
        len(selected) == 1
        and truncated_files is None
        and any(selected[0][0].lower().endswith(s) for s in ARCHIVE_SUFFIXES)
    ):
        _name, file_url, _hint, expected_md5 = selected[0]
        resp, _ = _open_response(
            file_url,
            link,
            accept="*/*",
            credentials=credentials,
            deadline=deadline,
            pinned_client=pinned_client,
            proxied_client=proxied_client,
        )
        try:
            if resp.status_code >= 400:
                raise _failure(link, resp, credentials)
            if resp.status_code != 200:
                raise PackageError(
                    f"{link.host_name} did not answer well ({resp.status_code}). "
                    "Try again in a few minutes.",
                    code="unreachable",
                )
            _check_encoding(resp, link.host_name)
            media = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media in _PAGE:
                raise PackageError(
                    f"{link.host_name} gave a web page, not an archive. {HELP}",
                    code="not_archive",
                )
            announced = resp.headers.get("content-length", "")
            if _is_ascii_digits(announced) and int(announced) > max_bytes:
                raise PackageError(
                    f"The download is {_size(int(announced))}, more than the {_size(max_bytes)} "
                    "this takes from a link. Download it yourself and give the archive.",
                    code="too_large",
                )
            _stream(
                resp,
                part,
                max_bytes,
                deadline,
                announced,
                tick,
                expected_md5=expected_md5,
                host_name=link.host_name,
            )
        finally:
            resp.close()

        with open(part, "rb") as fh:
            head = fh.read(8)
            fh.seek(257)
            ustar = fh.read(8)
        suffix = _suffix(head, ustar)
        if suffix is None:
            part.unlink(missing_ok=True)
            raise PackageError(
                f"{link.host_name} did not give an archive (a zip or tar file). {HELP}",
                code="not_archive",
            )
        target = folder / f"{link.name}{suffix}"
        part.replace(target)
        return FetchedArchive(
            path=target,
            link=link,
            size=target.stat().st_size,
            ref=resolved_ref,
            truncated_files=None,
            requested_ref=requested_ref,
            declared_files=declared_files,
            fetched_files=1,
            skipped_remote=skipped_remote,
        )

    written = 0
    seen: set[str] = set()
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, (name, file_url, _hint, expected_md5) in enumerate(selected, 1):
            http.check_interrupt()
            if time.monotonic() > deadline:
                raise _too_long()
            member = _unique_member(name, idx, seen)
            resp, _ = _open_response(
                file_url,
                link,
                accept="*/*",
                credentials=credentials,
                deadline=deadline,
                pinned_client=pinned_client,
                proxied_client=proxied_client,
            )
            try:
                if resp.status_code >= 400:
                    raise _failure(link, resp, credentials)
                if resp.status_code != 200:
                    raise PackageError(
                        f"{link.host_name} did not answer well ({resp.status_code}). "
                        "Try again in a few minutes.",
                        code="unreachable",
                    )
                _check_encoding(resp, link.host_name)
                media = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                is_html_file = name.lower().endswith(_HTML_EXTS)
                if media in _PAGE and not is_html_file:
                    raise PackageError(
                        f"{link.host_name} gave a web page instead of a dataset file. {HELP}",
                        code="not_archive",
                    )
                announced = resp.headers.get("content-length", "")
                if _is_ascii_digits(announced) and written + int(announced) > max_bytes:
                    raise PackageError(
                        f"The download is {_size(written + int(announced))}, more than the "
                        f"{_size(max_bytes)} this takes from a link. Download it yourself "
                        "and give the archive.",
                        code="too_large",
                    )
                digest = hashlib.md5(usedforsecurity=False) if expected_md5 else None
                sniff = bytearray()
                sniff_checked = is_html_file
                with zf.open(member, "w", force_zip64=True) as out:
                    reported = written
                    for chunk in resp.iter_bytes():
                        http.check_interrupt()
                        written += len(chunk)
                        if written > max_bytes:
                            raise PackageError(
                                f"The download is bigger than the {_size(max_bytes)} this "
                                "takes from a link. Download it yourself and give the archive.",
                                code="too_large",
                            )
                        if time.monotonic() > deadline:
                            raise _too_long()
                        if not sniff_checked:
                            sniff.extend(chunk[: 512 - len(sniff)])
                            if len(sniff) >= 64:
                                sniff_checked = True
                                if _looks_like_html_page(bytes(sniff)):
                                    raise PackageError(
                                        f"{link.host_name} gave a web page instead of a dataset "
                                        f"file. {HELP}",
                                        code="not_archive",
                                    )
                        if digest is not None:
                            digest.update(chunk)
                        out.write(chunk)
                        if written - reported >= _TICK_BYTES:
                            reported = written
                            tick(
                                idx / len(selected),
                                f"Downloading file {idx} of {len(selected)} ({_size(written)})",
                            )
                    if not sniff_checked and _looks_like_html_page(bytes(sniff)):
                        raise PackageError(
                            f"{link.host_name} gave a web page instead of a dataset file. {HELP}",
                            code="not_archive",
                        )
                    if digest is not None and digest.hexdigest().lower() != expected_md5:
                        raise PackageError(
                            f"A file from {link.host_name} did not match its expected checksum. "
                            "Try again later.",
                            code="unreachable",
                        )
                    tick(
                        idx / len(selected),
                        f"Downloading file {idx} of {len(selected)} ({_size(written)})",
                    )
            finally:
                resp.close()

    target = folder / f"{link.name}.zip"
    part.replace(target)
    return FetchedArchive(
        path=target,
        link=link,
        size=target.stat().st_size,
        ref=resolved_ref,
        truncated_files=truncated_files,
        requested_ref=requested_ref,
        declared_files=declared_files,
        fetched_files=len(selected),
        skipped_remote=skipped_remote,
    )


def fetch_archive_info(
    link: RepositoryLink,
    folder: str | os.PathLike[str],
    *,
    max_bytes: int = MAX_DOWNLOAD,
    timeout: float = TIMEOUT,
    credentials: bool = True,
    progress: Callable[[float, str], None] | None = None,
) -> FetchedArchive:
    """Download the archive of *link* into *folder* and return its path and metadata.

    Raises :class:`~metacheck.datapackage.PackageError` (with ``code`` set) when the
    repository is not found or is private, the host does not answer, the answer is not an
    archive, or it is bigger than *max_bytes* or takes longer than *timeout* seconds. See the
    module's description for the precautions. ``credentials=False`` sends no token (a shared
    server's must not be used for what a visitor typed).
    """
    import httpx

    tick = progress or (lambda _fraction, _text: None)
    dest = Path(folder)
    dest.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".download-", suffix=".part", dir=dest)
    os.close(fd)
    part = Path(tmp_name)
    deadline = time.monotonic() + timeout
    watchdog = _Watchdog(deadline)
    context = watchdog.ssl_context()
    proxy = _proxy()
    # Unproxied hops pin the TCP connection to a validated IP with explicit Host and TLS SNI;
    # proxied ones go through the proxy, named explicitly.
    try:
        with (
            watchdog,
            _pinned_client(context) as pinned_client,
            _proxied_client(proxy, context)
            if proxy
            else contextlib.nullcontext() as proxied_client,
        ):
            if link.kind == "4tu" and (
                _FOURTU_ARTICLE_API.fullmatch(link.archive_url)
                or _FOURTU_HANDLE_API.fullmatch(link.archive_url)
            ):
                try:
                    return _fetch_fourtu(
                        link,
                        dest,
                        part,
                        max_bytes=max_bytes,
                        deadline=deadline,
                        credentials=credentials,
                        tick=tick,
                        pinned_client=pinned_client,
                        proxied_client=proxied_client,
                    )
                except (httpx.TransportError, httpx.TimeoutException):
                    if time.monotonic() >= deadline:  # the watchdog shut the connection down
                        raise _too_long() from None
                    raise PackageError(
                        f"Could not reach {link.host_name}. Check the internet connection and try again.",
                        code="unreachable",
                    ) from None

            resp, detected_ref = _open_response(
                link.archive_url,
                link,
                accept="*/*",
                credentials=credentials,
                deadline=deadline,
                pinned_client=pinned_client,
                proxied_client=proxied_client,
            )
            fallback_record: str | None = None
            try:
                status = resp.status_code
                # a 403 that is the host's limit on requests is reported as one, not worked round
                if status == 403 and not _rate_limited(resp):
                    matched = _ZENODO_FILES_ARCHIVE.fullmatch(link.archive_url)
                    if matched is not None:
                        fallback_record = matched.group(1)
                if fallback_record is None:
                    if status >= 400:
                        raise _failure(link, resp, credentials)
                    _check_encoding(resp, link.host_name)
                    media = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if media in _PAGE:
                        raise PackageError(
                            f"{link.host_name} gave a web page, not an archive. {HELP}",
                            code="not_archive",
                        )
                    announced = resp.headers.get("content-length", "")
                    if announced.isdigit() and int(announced) > max_bytes:
                        raise PackageError(
                            f"The download is {_size(int(announced))}, more than the {_size(max_bytes)} "
                            "this takes from a link. Download it yourself and give the archive.",
                            code="too_large",
                        )
                    try:
                        _stream(resp, part, max_bytes, deadline, announced, tick)
                    except (httpx.TransportError, httpx.TimeoutException):
                        if time.monotonic() >= deadline:  # the watchdog shut the connection down
                            raise _too_long() from None
                        raise PackageError(
                            f"Could not reach {link.host_name}. Check the internet connection and try again.",
                            code="unreachable",
                        ) from None
            finally:
                resp.close()

            if fallback_record is not None:
                try:
                    return _fetch_zenodo_files(
                        link,
                        fallback_record,
                        dest,
                        part,
                        max_bytes=max_bytes,
                        deadline=deadline,
                        credentials=credentials,
                        tick=tick,
                        pinned_client=pinned_client,
                        proxied_client=proxied_client,
                    )
                except (httpx.TransportError, httpx.TimeoutException):
                    # a connection lost while a listing or a file was being read
                    if time.monotonic() >= deadline:  # the watchdog shut the connection down
                        raise _too_long() from None
                    raise PackageError(
                        f"Could not reach {link.host_name}. Check the internet connection and try again.",
                        code="unreachable",
                    ) from None

        with open(part, "rb") as fh:
            head = fh.read(8)
            fh.seek(257)
            ustar = fh.read(8)
        suffix = _suffix(head, ustar)
        if suffix is None:
            raise PackageError(
                f"{link.host_name} did not give an archive (a zip or tar file). {HELP}",
                code="not_archive",
            )
        target = dest / f"{link.name}{suffix}"
        part.replace(target)
        return FetchedArchive(
            path=target,
            link=link,
            size=target.stat().st_size,
            ref=detected_ref,
            truncated_files=None,
            requested_ref=link.ref,
        )
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def fetch_archive(
    link: RepositoryLink,
    folder: str | os.PathLike[str],
    *,
    max_bytes: int = MAX_DOWNLOAD,
    timeout: float = TIMEOUT,
    credentials: bool = True,
    progress: Callable[[float, str], None] | None = None,
) -> Path:
    """Download the archive of *link* into *folder*; the path of the file, named for the package.

    See :func:`fetch_archive_info` for details and metadata.
    """
    return fetch_archive_info(
        link,
        folder,
        max_bytes=max_bytes,
        timeout=timeout,
        credentials=credentials,
        progress=progress,
    ).path


def _retry_after(resp: httpx.Response) -> float:
    """Seconds to wait before another try: the server's ``Retry-After`` (at most 30), else 2."""
    raw = resp.headers.get("retry-after", "")
    return min(float(raw), 30.0) if raw.replace(".", "", 1).isdigit() else 2.0


def _stream(
    resp: httpx.Response,
    part: Path,
    max_bytes: int,
    deadline: float,
    announced: str,
    tick: Callable[[float, str], None],
    *,
    expected_md5: str | None = None,
    host_name: str = "the repository",
) -> None:
    """Write the body to *part*, counting what arrives (the announced size may be a lie)."""
    from metacheck import http

    written = reported = 0
    total = int(announced) if announced.isdigit() else 0
    digest = hashlib.md5(usedforsecurity=False) if expected_md5 else None

    def report() -> None:
        # the share of the announced size; 0.0 when the host announced none
        tick(min(1.0, written / total) if total else 0.0, f"Downloading ({_size(written)})")

    with open(part, "wb") as out:
        # read as it arrives, not in pieces of a MiB: a stop or the deadline is seen at once
        for chunk in resp.iter_bytes():
            http.check_interrupt()
            written += len(chunk)
            if written > max_bytes:
                raise PackageError(
                    f"The download is bigger than the {_size(max_bytes)} this takes from a link. "
                    "Download it yourself and give the archive.",
                    code="too_large",
                )
            if time.monotonic() > deadline:
                raise _too_long()
            if digest is not None:
                digest.update(chunk)
            out.write(chunk)
            if written - reported >= _TICK_BYTES:
                reported = written
                report()
    if digest is not None and digest.hexdigest().lower() != expected_md5:
        raise PackageError(
            f"The archive from {host_name} did not match its expected checksum. Try again later.",
            code="unreachable",
        )
    if written > reported:
        report()


@contextlib.contextmanager
def open_link(
    link: str | RepositoryLink,
    *,
    max_download: int = MAX_DOWNLOAD,
    timeout: float = TIMEOUT,
    credentials: bool = True,
    progress: Callable[[float, str], None] | None = None,
    **limits: Any,
) -> Iterator[OpenedPackage]:
    """Download the repository at *link* and open it as a data package.

    As :func:`~metacheck.datapackage.open_package`, for the archive that
    :func:`fetch_archive` downloads (at most *max_download* bytes, in *timeout* seconds); the
    downloaded file is removed when the ``with`` block ends, and ``limits`` (``max_bytes``,
    ``max_files``, ``max_ratio``, ``max_depth``) are those of the unpacking.
    The package is named for the repository and its ``source`` is the link.
    """
    found = parse_link(link) if isinstance(link, str) else link
    folder = Path(tempfile.mkdtemp(prefix="metacheck-link-"))
    try:
        fetched = fetch_archive_info(
            found,
            folder,
            max_bytes=max_download,
            timeout=timeout,
            credentials=credentials,
            progress=progress,
        )
        if progress:
            progress(0.0, "Unpacking the archive")
        with open_package(fetched.path, **limits) as opened:
            opened.source = found.url
            opened.label = found.name
            opened.remote = True
            opened.repository_kind = found.kind
            opened.requested_ref = fetched.requested_ref or found.ref
            opened.resolved_ref = fetched.ref
            opened.archive_size = fetched.size
            opened.declared_files = fetched.declared_files
            opened.fetched_files = fetched.fetched_files
            opened.truncated_files = fetched.truncated_files
            opened.skipped_remote = fetched.skipped_remote
            opened._cache.pop("provenance", None)
            yield opened
    finally:
        shutil.rmtree(folder, ignore_errors=True)
