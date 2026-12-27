"""The Open Science Framework (port of ``R/archive-osf.R``).

Finding OSF links in papers (:func:`osf_links`), validating IDs
(:func:`osf_check_id`), looking them up (:func:`osf_info`, :func:`osf_type`),
paging through API listings (:func:`osf_get_all_pages`), listing preprints
(:func:`osf_preprint_list`) and downloading whole projects
(:func:`osf_file_download`).

API data is kept as parsed JSON (see :mod:`metacheck.archives.osf_helpers`).
A failed listing is an empty :class:`OsfResult` whose ``osf_error`` says why
(R: an empty ``list()`` with an ``osf_error`` attribute).
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import re
import shutil
import tempfile
import threading
import time
import warnings
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from typing import Any, cast
from urllib.parse import unquote, unquote_plus

import pandas as pd

from metacheck._r import (
    bind_rows,
    grepl,
    gsub,
    plural,
    r_round,
    regextract,
    regextract_all,
    slashed,
    strsplit,
    sub,
)
from metacheck._values import is_missing
from metacheck.archives._atomic import atomic_write

__all__ = [
    "OsfResult",
    "osf_api_check",
    "osf_cache_clear",
    "osf_check_id",
    "osf_delay",
    "osf_file_download",
    "osf_get_all_pages",
    "osf_info",
    "osf_links",
    "osf_preprint_list",
    "osf_type",
]


# Session cache of what the OSF says a linked id is (_osf_lookup()), and of the field labels of a
# registration template (osf_schema_labels() in prereg_check, which may keep them here), which do
# not change. Cleared by osf_cache_clear().
_OSF_LOOKUP_CACHE: dict[str, dict[str, Any]] = {}
# When the OSF refused an id (time.monotonic()): the refusal is kept only as long as a listing,
# as a project can be made public.
_OSF_LOOKUP_REFUSED: dict[str, float] = {}
OSF_SCHEMA_CACHE: dict[str, Any] = {}


class OsfResult(list):  # type: ignore[type-arg]
    """A list of OSF API records, carrying the attributes R attaches.

    ``osf_error`` is ``"forbidden"``, ``"not_found"``, ``"gone"`` or
    ``"request_failed"`` when the listing could not be retrieved (the list is
    then empty); ``osf_incomplete`` is ``{"expected": n, "got": m}`` when the
    OSF returned fewer items than it reported.
    """

    osf_error: str | None = None
    osf_incomplete: dict[str, float] | None = None
    # the HTTP status of a refused request, for a caller that reads a 400 as an answer
    # (_osf_lookup())
    osf_status: int | None = None


def _eq(value: Any, target: Any) -> bool:
    """``value %in% target`` for one value: ``False`` (not ``NA``) when missing."""
    return not is_missing(value) and value == target


def _osf_err(x: Any) -> str | None:
    """``attr(x, "osf_error")``."""
    return getattr(x, "osf_error", None)


def _api() -> str:
    from metacheck.utils import get_option

    return str(get_option("metacheck.osf.api"))


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def _has_internet() -> bool:
    """``curl::has_internet()``: can a well-known host be resolved?"""
    from metacheck.utils import online

    return online("r-project.org", tries=1)


def osf_api_check(osf_api: str | None = None, on_error: str = "stop") -> str:
    """Port of R/archive-osf.R::osf_api_check(): check the OSF API server status.

    Returns the status description (``"OK"`` when up). When the server does
    not answer 200, *on_error* decides: ``"stop"`` raises, ``"warn"`` warns,
    ``"ignore"`` only returns the status. Without internet access the status
    is ``"no internet"``, and *on_error* applies too (metacheck returns it
    silently whatever *on_error* says: U53).
    """
    from metacheck import http
    from metacheck.archives.osf_helpers import _osf_headers
    from metacheck.log import logger
    from metacheck.utils import match_arg

    on_error = match_arg(on_error, ["stop", "warn", "ignore"])
    if osf_api is None:
        osf_api = _api()
    status_code = 0
    try:
        if not _has_internet():
            status = "no internet"
        else:
            resp = http.client().request("GET", osf_api, headers=_osf_headers()["headers"])
            status_code = resp.status_code
            status = resp.reason_phrase
    except Exception as exc:
        status = str(exc) or type(exc).__name__

    if status_code != 200:
        logger("osf_api_check", {"error": status, "code": status_code})
        msg = (
            f"The OSF API seems to be having a problem:\nError {status_code}: {status}\n"
            f"Check {osf_api}"
        )
        if on_error == "warn":
            warnings.warn(msg, stacklevel=2)
        elif on_error == "stop":
            raise RuntimeError(msg)
    return status


# ---------------------------------------------------------------------------
# links and IDs
# ---------------------------------------------------------------------------

# A view-only key after it ("osf.io/kpngh/?view_only=1e70...") is part of the link: without it the
# OSF answers "private" for a private project or registration that the key opens (#648)
# A preprint's address names its server first ("osf.io/preprints/psyarxiv/vxbd3", with a version
# "_v2"): read in full, not cut to "osf.io/preprints" (#747).
_OSF_BARE_REGEX = (
    r"(?:https?://)?osf\.io/(?:preprints/[A-Za-z]+/)?[A-Za-z0-9]+(?:_v[0-9]+)?/?"
    r"(?:\?view_only=[A-Za-z0-9]+)?"
)
# a page of the OSF's own, named without an id ("osf.io/preprints", "osf.io/registries"), is no
# project (#747)
_OSF_PAGES = (
    r"^(preprints|registries|institutions|meetings|search|dashboard|support|collections"
    r"|myprojects|login|register)$"
)


def osf_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-osf.R::osf_links(): all OSF links in a paper or paper list.

    Real hyperlinks from the ``url`` table whose ``href`` mentions
    ``osf.io``, plus bare ``osf.io/<id>`` mentions in the text; trailing
    slashes are stripped and duplicate rows dropped. The OSF URL is in the
    first (``href``) column.
    """
    from metacheck._dtypes import STRING as _STRING_DTYPE
    from metacheck.archives import _paper_urls
    from metacheck.archives.dataone import _scan_links
    from metacheck.papers.model import Paper, PaperList
    from metacheck.text.search import text_search

    urls = _paper_urls(paper).copy(deep=False)
    href: pd.Series[Any] | list[Any]
    if "href" in urls.columns:
        href = urls["href"]
    else:  # R: `urls$href` on the 0 x 0 url table of an empty paper list is NULL
        warnings.warn("Unknown or uninitialised column: `href`.", stacklevel=2)
        href = []
    if len(urls):
        urls["href"] = pd.Series(gsub(r"\s", "", href), index=urls.index, dtype=_STRING_DTYPE)
        osf = grepl(r"osf\.io", urls["href"], ignore_case=True)
        found_href = urls.loc[osf] if any(osf) else urls.iloc[0:0]
    else:
        urls["href"] = pd.Series([], index=urls.index, dtype=_STRING_DTYPE)
        found_href = urls

    if isinstance(paper, Paper | PaperList):
        other_osf = _scan_links(paper, _OSF_BARE_REGEX, ("osf.io/",))
    else:
        other = text_search(paper, _OSF_BARE_REGEX, return_="match", perl=True)
        # R: select(href = text, any_of(...)); an empty search result has no `text`
        keep = [c for c in ("text", "text_id", "paper_id") if c in other.columns]
        other_osf = other.loc[:, keep].rename(columns={"text": "href"})
    if "href" in other_osf.columns and len(other_osf):
        page = sub(r"^(?:https?://)?osf\.io/([^/?]+)/?$", r"\1", other_osf["href"], perl=True)
        page_only = grepl(_OSF_PAGES, page, ignore_case=True)
        other_osf = other_osf.loc[[not p for p in page_only]]

    out = bind_rows([found_href, other_osf])
    if len(out):
        out["href"] = pd.Series(sub("/+$", "", out["href"]), index=out.index, dtype=_STRING_DTYPE)
        return out.drop_duplicates().reset_index(drop=True)
    if "href" in out.columns and out["href"].dtype != _STRING_DTYPE:
        out["href"] = pd.Series([], index=out.index, dtype=_STRING_DTYPE)
    return out.reset_index(drop=True)


class _UrlParseError(ValueError):
    pass


def _url_parse(url: str) -> tuple[str, list[tuple[str, str]]]:
    """The parts of ``httr2::url_parse()`` (libcurl's parser) that OSF IDs need.

    Returns the (percent-decoded) path and the query parameters as
    ``(name, value)`` pairs, split the way ``curl::curl_parse_url()`` does
    (``+`` is a space; a value ends at its second ``=``); raises
    :class:`_UrlParseError` where curl refuses the URL (no scheme, no
    slashes after it, no host, a bad port).
    """
    m = regextract(r"^[A-Za-z][A-Za-z0-9+.-]*:/{1,3}", url, perl=True)
    if m is None:
        raise _UrlParseError("Failed to parse URL: Bad scheme")
    rest = url[len(m) :]
    rest = rest.split("#", 1)[0]
    cut = min((k for k in (rest.find("/"), rest.find("?")) if k >= 0), default=len(rest))
    authority, remainder = rest[:cut], rest[cut:]
    host = authority.rsplit("@", 1)[-1]
    if host.startswith("["):
        port = host.split("]", 1)[1].lstrip(":")
    else:
        host, _, port = host.partition(":")
    if host == "":
        raise _UrlParseError("Failed to parse URL: No host part in the URL")
    if port and (not port.isdigit() or int(port) > 65535):
        raise _UrlParseError(
            "Failed to parse URL: Port number was not a decimal number between 0 and 65535"
        )
    path, _, query = remainder.partition("?")
    params: list[tuple[str, str]] = []
    if query:
        # curl:::parse_query_urlencoded(): strsplit() on "&" then "=", keeping
        # only the first two pieces (so "a=b=c" is a = "b")
        for piece in query.split("&"):
            if piece == "":
                continue
            parts = piece.split("=")
            value = parts[1] if len(parts) > 1 else ""
            params.append((unquote_plus(parts[0]), unquote_plus(value)))
    return unquote(path or "/"), params


#: OSF page names that follow a project ID in a URL (osf.io/<id>/files/); five letters long
#: ones are not IDs.
_OSF_ROUTES = frozenset({"files", "forks", "links", "login", "about", "wiki"})


def _osf_check_one(osf_id: Any) -> str | None:
    from metacheck._r import as_character

    raw = as_character(osf_id) if not isinstance(osf_id, str) else osf_id
    if raw is None:
        return None
    ident: str = gsub(r"\s", "", raw).lower()
    if grepl(r"^(https?://)?(www\.)?osf\.io/?$", ident):
        return None
    try:
        if grepl(r"^[a-z0-9]{5}(_v\d+)?$", ident):
            return ident
        if grepl(r"^[a-z0-9]{5}(_v\d+)?\?view_only=.+$", ident):
            return ident
        if grepl("^[a-f0-9]{24}$", ident):
            return ident
        path, query = _url_parse(ident)
        segs = [x for x in path.split("/") if x]
        last = segs[-1:]
        # A 24-character last segment is a file id when it is hexadecimal and not a
        # registration schema (osf.io/<id>/register/<schema>) (U51)
        if (
            last
            and grepl("^[a-f0-9]{24}$", last[0])
            and (segs[-2:][0] if len(segs) >= 2 else segs[0]) != "register"
        ):
            return last[0]
        # The id is the first id-shaped segment that is not a route name: the last segment
        # made osf.io/j3gcx/files/ the id "files" (U51)
        cand = [x for x in segs if grepl(r"^[a-z0-9]{5}(_v\d+)?$", x) and x not in _OSF_ROUTES]
        if cand:
            found: str = cand[0]
            view_only = next((v for k, v in query if k == "view_only"), None)
            if view_only is not None:
                found = f"{found}?view_only={view_only}"
            return found
        raise _UrlParseError("not an OSF ID")
    except _UrlParseError:
        # a whole path segment only, and the first of several: any word after osf.io/ was
        # cut to five characters ("prereg" gave "prere"), and two ids made this fail (U51)
        matches = regextract_all(r"(?<=osf\.io/)[a-z0-9]{5}(_v\d+)?(?=[?/#]|$)", ident, perl=True)
        id5 = [m for m in matches if m not in _OSF_ROUTES]
        if id5 and len(id5[0]) in (5, 8, 9):
            return str(id5[0])
        warnings.warn(f"{ident} is not a valid OSF ID", stacklevel=3)
        return None


def osf_check_id(osf_id: Any) -> Any:
    """Port of R/archive-osf.R::osf_check_id(): valid OSF IDs, ``None`` for invalid ones.

    Accepts 5-character GUIDs (optionally versioned, ``abcde_v2``, or with a
    ``?view_only=`` token), 24-character Waterbutler IDs, and OSF URLs;
    whitespace is removed and case folded. Invalid inputs warn (except
    missing values and bare links to osf.io). A string gives a string (or
    ``None``); a sequence gives a list.
    """
    if isinstance(osf_id, str) or osf_id is None or not isinstance(osf_id, Sequence | pd.Series):
        return _osf_check_one(osf_id)
    return [_osf_check_one(x) for x in osf_id]


# ---------------------------------------------------------------------------
# listings
# ---------------------------------------------------------------------------

_LISTING_CACHE: dict[str, pd.DataFrame] = {}
_LISTING_TIMES: dict[str, float] = {}
_LISTING_LOCK = threading.Lock()
_LISTING_COMPLETE: ContextVar[list[bool] | None] = ContextVar("osf_listing_complete", default=None)
# the state of a recursive listing that stopped at ``max_requests`` (see osf_info)
_LISTING_PART: ContextVar[dict[str, Any] | None] = ContextVar("osf_listing_part", default=None)

# The number of OSF API pages requested in this session, increased by _osf_get_one_page().
# osf_info() compares it before and after, to keep a listing within its ``max_requests``.
_OSF_REQUESTS = [0]
_OSF_REQUESTS_LOCK = threading.Lock()


def _osf_cache_key(osf_url: Any, recursive: Any, id_col: int | str = 1) -> str:
    """Key the exact input order/columns, endpoint and authentication identity."""
    from metacheck.archives.osf_helpers import _osf_headers

    values: Any
    if isinstance(osf_url, pd.DataFrame):
        values = osf_url.to_dict("split")
        # the column by its name, so id_col = 2 and id_col = "second" ask the same question
        # (metacheck 0.5: colnames(osf_url[id_col]) in the key)
        from metacheck.archives.psycharchives import _column

        with contextlib.suppress(Exception):
            id_col = _column(osf_url, id_col)
    elif isinstance(osf_url, str) or osf_url is None:
        values = osf_url
    else:
        values = list(osf_url)
    key = repr((values, recursive, id_col, _api(), _osf_headers()["headers"]))
    return hashlib.sha256(key.encode()).hexdigest()


def _listing_ttl() -> float:
    from metacheck.utils import get_option

    value = _num(get_option("metacheck.osf.cache_ttl", 300))
    return max(0, value) if value is not None and math.isfinite(value) else 300.0


def _checked_pages(value: Any) -> Any:
    """A failed/partial traversal must not become a reusable listing."""
    complete = _LISTING_COMPLETE.get()
    if complete is not None and (
        _osf_err(value) is not None or getattr(value, "osf_incomplete", None)
    ):
        complete[0] = False
    return value


def _listing_ok(data: pd.DataFrame) -> bool:
    if len(data) == 0 or "osf_type" not in data:
        return False
    kinds = data["osf_type"].dropna().tolist()
    return bool(kinds) and all(
        k in ("nodes", "registrations", "files", "users", "preprints") for k in kinds
    )


def _public_listing(data: pd.DataFrame, osf_url: Any) -> bool:
    return (
        isinstance(osf_url, str)
        and "view_only" not in osf_url.lower()
        and "public" in data
        and len(data) > 0
        and not is_missing(data["public"].iloc[0])
        and bool(data["public"].iloc[0])
        and not (data["public"] == False).fillna(False).any()  # noqa: E712
    )


def osf_cache_clear() -> int:
    """Port of R/archive-osf.R::osf_cache_clear(): empty the session cache of OSF listings.

    Also forgets the file-server address of each file the listings named, what the OSF said each
    linked id is (:func:`_osf_lookup`) and the field labels of registration templates.

    Returns the number of cached listings removed.
    """
    from metacheck.archives.download import _OSF_FILE_SERVER_MEMO
    from metacheck.archives.osf_metadata import _OSF_LICENSE_NAMES

    with _LISTING_LOCK:
        n = len(_LISTING_CACHE)
        _LISTING_CACHE.clear()
        _LISTING_TIMES.clear()
    _OSF_FILE_SERVER_MEMO.clear()
    _OSF_LOOKUP_CACHE.clear()
    _OSF_LOOKUP_REFUSED.clear()
    with _OSF_GUID_INFO_LOCK:
        _OSF_GUID_INFO_CACHE.clear()
        _OSF_GUID_INFLIGHT.clear()
    OSF_SCHEMA_CACHE.clear()
    _OSF_LICENSE_NAMES.clear()
    return n


def _column_name(table: pd.DataFrame, id_col: int | str) -> str:
    """R ``colnames(table[id_col])``: a 1-based position or a name."""
    if isinstance(id_col, int | float) and not isinstance(id_col, bool):
        return str(table.columns[int(id_col) - 1])
    if id_col not in table.columns:
        raise KeyError(f"Can't subset columns that don't exist: {id_col}")
    return str(id_col)


def _quiet_all_pages(url: str) -> Any:
    """:func:`osf_get_all_pages` that does not mark the listing under way as incomplete.

    The walk of :func:`osf_info` asks again for what failed, so it decides itself whether the
    listing is short (:func:`_fetch_listings`).
    """
    _LISTING_COMPLETE.set(None)
    return osf_get_all_pages(url)


def _fetch_pages(urls: list[str], quiet: bool = False) -> list[Any]:
    """``lapply(urls, osf_get_all_pages)``: the answer for each of *urls*, in order.

    With *quiet*, a failed answer does not mark the listing under way as incomplete.
    """
    if not urls:
        return []
    fn = _quiet_all_pages if quiet else osf_get_all_pages
    if len(urls) == 1:
        return [copy_context().run(fn, urls[0]) if quiet else fn(urls[0])]
    with ThreadPoolExecutor(max_workers=min(4, len(urls))) as pool:
        futures = [pool.submit(copy_context().run, fn, u) for u in urls]
        return [f.result() for f in futures]


def _fetch_listings(urls: list[str]) -> OsfResult:
    """``lapply(urls, osf_get_all_pages) |> bind_rows()`` (listings only, in order)."""
    if not urls:
        return OsfResult()
    out = OsfResult()
    for page in _fetch_pages(urls):
        _checked_pages(page)
        if isinstance(page, list):
            out.extend(page)
    return out


def osf_info(
    osf_url: Any,
    id_col: int | str = 1,
    recursive: bool = False,
    pb: Any = None,
    cache: bool = False,
    max_requests: float = math.inf,
) -> pd.DataFrame:
    """Port of R/archive-osf.R::osf_info(): look up OSF IDs or URLs.

    *osf_url* is an ID/URL, a sequence of them, or a table whose *id_col*
    (R-style 1-based position, or a name) holds them; the result keeps the
    input rows (and columns) and adds the OSF information. With *recursive*,
    all components and files are listed too (appended as extra rows).
    Complete, successful listings are reused for five minutes (see
    :func:`osf_cache_clear`; ``metacheck.osf.cache`` disables reuse and
    ``metacheck.osf.cache_ttl`` sets its lifetime in seconds). With *cache*,
    complete public recursive listings are also kept on disk, alongside the
    per-ID cache. Private and view-only trees are never persisted.

    With *recursive*, *max_requests* is the largest number of requests to the OSF API for
    listing components and folders (the records of the projects themselves are not counted):
    the OSF needs one request per folder, so a project with hundreds of folders takes hundreds
    of requests. When the limit is reached the listing stops, with a warning, and the result
    has a column ``listing_cut`` (``True``): files in folders not yet opened are missing from
    it. Folders are listed level by level, so the top folders come first; a request already
    started has its retries, so the count can end a little above the limit. A listing cut
    short is kept for the session under its limit only, and with *cache* its progress is
    kept on disk: the next call goes on from there with up to *max_requests* more requests,
    until the listing is complete.

    With *recursive*, a folder or component the OSF refused or sent back short (as it does under
    load) is asked for once more, after 30 seconds; when it still fails, the result has a column
    ``listing_short`` (``True``), with a warning: files in that folder are missing from it. Such a
    listing is not kept in either cache. A project's contributors are completed (``contributors``,
    ``contributor_families`` and ``n_contributors``): the OSF names only the first 10 in its answer.
    """
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.info_cache import (
        _info_error_col,
        _repo_info_cache_get,
        _repo_info_cache_path,
        _repo_info_cache_put,
    )
    from metacheck.http import _request_session
    from metacheck.utils import get_option

    use_cache = get_option("metacheck.osf.cache", True) is True
    ttl = _listing_ttl()
    cache_key = _osf_cache_key(osf_url, recursive, id_col) if use_cache and ttl > 0 else None
    # A listing that stopped at `max_requests` is kept under a key that names the limit, so a
    # later call with another limit (osf_file_download() has none) never receives it as if it
    # were complete.
    cut_key = None if cache_key is None else f"{cache_key}::max_requests={max_requests}"
    if cache_key is not None:
        for k in (cache_key, cut_key):
            with _LISTING_LOCK:
                hit = _LISTING_CACHE.get(str(k))
                fresh = time.monotonic() - _LISTING_TIMES.get(str(k), -math.inf) < ttl
                if hit is not None and not fresh:
                    _LISTING_CACHE.pop(str(k), None)
                    _LISTING_TIMES.pop(str(k), None)
                    hit = None
            if hit is not None:
                _tick(pb, "OSF listing (cached)")
                return hit.copy()
        if cache is True and recursive is True and isinstance(osf_url, str):
            saved = _repo_info_cache_get("osf_tree", cache_key)
            if isinstance(saved, dict):
                created, data = _num(saved.get("created")), saved.get("data")
                if (
                    created is not None
                    and 0 <= time.time() - created < ttl
                    and isinstance(data, pd.DataFrame)
                    and _listing_ok(data)
                    and _public_listing(data, osf_url)
                ):
                    # a listing stored with a project's first 10 contributors only gets the full
                    # list, and is stored again with it (metacheck #682)
                    from metacheck.archives.osf_helpers import _osf_complete_table

                    done: pd.DataFrame = _osf_complete_table(data)
                    if done is not data:
                        data = done
                        _repo_info_cache_put(
                            "osf_tree", cache_key, {"created": created, "data": data}
                        )
                    with _LISTING_LOCK:
                        _LISTING_CACHE[cache_key] = data.copy()
                        _LISTING_TIMES[cache_key] = time.monotonic() - (time.time() - created)
                    # a listing stored before `error` was always a column
                    data = cast(pd.DataFrame, _info_error_col(data))
                    _tick(pb, "OSF listing (cached)")
                    return data

    # the progress of a listing a previous run stopped at its limit is kept under this key
    disk_key = (
        _osf_cache_key(osf_url, recursive, id_col)
        if cache is True and recursive is True and isinstance(osf_url, str)
        else None
    )
    complete = [True]
    part: dict[str, Any] = {"cut": False, "state": None}
    reset = _LISTING_COMPLETE.set(complete)
    reset_part = _LISTING_PART.set(part)
    try:
        with _request_session(), _spinner(pb, "OSF Retrieve") as bar:
            data = _osf_info_listing(osf_url, id_col, recursive, bar, cache, max_requests, disk_key)
    finally:
        _LISTING_COMPLETE.reset(reset)
        _LISTING_PART.reset(reset_part)
    if part["cut"]:
        if complete[0]:
            if cut_key is not None:
                with _LISTING_LOCK:
                    _LISTING_CACHE[cut_key] = data.copy()
                    _LISTING_TIMES[cut_key] = time.monotonic()
            if disk_key is not None and _public_listing(data, osf_url):
                _repo_info_cache_put("osf_listing_part", disk_key, part["state"])
    elif cache_key is not None and complete[0] and _listing_ok(data):
        with _LISTING_LOCK:
            _LISTING_CACHE[cache_key] = data.copy()
            _LISTING_TIMES[cache_key] = time.monotonic()
        if cache is True and recursive is True and _public_listing(data, osf_url):
            _repo_info_cache_put("osf_tree", cache_key, {"created": time.time(), "data": data})
    if not part["cut"] and complete[0] and disk_key is not None:
        # a listing that is complete removes the progress of an earlier, cut one
        with contextlib.suppress(OSError):
            os.unlink(_repo_info_cache_path("osf_listing_part", disk_key))
    return data


def _osf_info_listing(
    osf_url: Any,
    id_col: int | str,
    recursive: bool,
    pb: Any,
    cache: bool,
    max_requests: float = math.inf,
    disk_key: str | None = None,
) -> pd.DataFrame:
    """The body of :func:`osf_info` after the session-cache check."""
    from metacheck._r import as_character
    from metacheck.archives import _tick
    from metacheck.archives.osf_helpers import (
        _osf_info,
    )
    from metacheck.utils import left_join

    if isinstance(osf_url, pd.DataFrame):
        table = osf_url
        id_col_name = _column_name(table, id_col)
        raw_osf_urls = table[id_col_name].tolist()
    else:
        vals = [osf_url] if isinstance(osf_url, str) or osf_url is None else list(osf_url)
        uniq = list(dict.fromkeys(None if is_missing(v) else v for v in vals))
        raw_osf_urls = [as_character(v) for v in uniq if v is not None]
        id_col_name = "osf_url"
        table = pd.DataFrame({"osf_url": pd.Series(raw_osf_urls, dtype="string")})

    checked = osf_check_id(raw_osf_urls) if raw_osf_urls else []
    pairs = [(u, i) for u, i in zip(raw_osf_urls, checked, strict=True) if i is not None]
    pairs = list(dict.fromkeys((None if is_missing(u) else u, i) for u, i in pairs))
    ids = pd.DataFrame(
        {
            "osf_url": pd.Series([u for u, _ in pairs], dtype="string"),
            "osf_id": pd.Series([i for _, i in pairs], dtype="string"),
        }
    )
    valid_ids = list(dict.fromkeys(i for _, i in pairs))
    if not valid_ids:
        _tick(pb, "No valid OSF links")
        return table

    info = left_join(_osf_info(valid_ids, pb=pb, cache=cache), ids, by="osf_id")
    if "project" not in info.columns:
        info["project"] = pd.Series([None] * len(info), dtype="string")
    # `error` is always a column: NA for a link that was read
    from metacheck.archives.info_cache import _info_error_col

    info = _info_error_col(info)

    data = left_join(table, info, by={id_col_name: "osf_url"}, suffix=("", ".osf"))

    if recursive is True:
        _tick(pb, "...Main retrieval complete")
        _tick(pb, "Starting retrieval of children...")
        data = _osf_walk(data, info, pb, max_requests, disk_key)

    _tick(pb, "...OSF retrieval complete!")
    return data


def _cat(*frames: Any) -> pd.DataFrame:
    """The non-empty frames bound together (an empty frame when there are none)."""
    parts = [f for f in frames if isinstance(f, pd.DataFrame) and len(f) > 0]
    return bind_rows(parts) if parts else pd.DataFrame()


def _osf_walk(
    data: pd.DataFrame,
    info: pd.DataFrame,
    pb: Any,
    max_requests: float,
    disk_key: str | None,
) -> pd.DataFrame:
    """The recursive part of :func:`osf_info`: components, providers and folders.

    Each linked node's component tree, with every component's storage providers, is first
    listed in one request per 100 components (``_osf_tree()``), instead of a ``/children/`` and
    a ``/files/`` request per component; the walk covers the nodes it could not list.

    The requests are counted (``max_requests``) and no new component tree or folder is opened
    once the limit is used up. The walk has three stages: the component tree of each linked
    node (``trees``), the components it did not cover (``components``), and the folders
    (``files``). Its progress is kept in a state dict, so a listing that stopped at the limit
    can go on where it stopped: with ``cache``, the state is stored (``osf_listing_part``) and
    the next run lists up to ``max_requests`` more, until the listing is complete.
    """
    from metacheck import http
    from metacheck.archives import _tick
    from metacheck.archives.info_cache import _repo_info_cache_get
    from metacheck.archives.osf_helpers import (
        _GITHUB_FILES_LINK,
        _osf_github_files,
        _osf_parse_response,
        _osf_tree,
    )

    n_start = _OSF_REQUESTS[0]
    cut = False
    # Every listing request made from here on is counted, and a folder that answers with a failed or
    # short page (a refusal under load) is noted (``failed_urls``): such a listing is not kept in any
    # cache, because it lacks files the project has. A folder the OSF calls not found or gone is a
    # settled answer, not a short listing; so is one it calls forbidden, except an OSF Storage folder
    # or a component listing in a project the OSF has already shown to be public, as the OSF also
    # refuses public projects for a while under load (:func:`_osf_refusable_url`). Each stage asks
    # for its failed folders once more after waiting (:func:`_osf_retry_wait`), and what still fails
    # makes the listing short (``short``, the column ``listing_short``): in a corpus run, a project's
    # listing lacked the files of two of its components after a refusal (metacheck #681), and the
    # checks reported on the rest without a word.
    failed_urls: list[str] = []
    lost_urls: list[str] = []
    is_public = "public" in info and bool((info["public"] == True).fillna(False).any())  # noqa: E712

    def budget_left() -> float:
        return max_requests - (_OSF_REQUESTS[0] - n_start)

    def fetch(urls: list[str]) -> tuple[OsfResult, list[str]]:
        """Lists *urls* in order while the limit lasts; the rows and the urls not yet asked for.

        The urls the OSF refused or answered short for are added to ``failed_urls``.
        """
        nonlocal cut
        out = OsfResult()
        done = 0
        while done < len(urls):
            room = budget_left()
            if room < 1:
                cut = True
                break
            chunk = urls[done : done + int(min(4, room))]
            for u, page in zip(chunk, _fetch_pages(chunk, quiet=True), strict=True):
                err = _osf_err(page)
                if (
                    err == "request_failed"
                    or getattr(page, "osf_incomplete", None)
                    or (err == "forbidden" and is_public and _osf_refusable_url(u))
                ):
                    failed_urls.append(u)
                else:
                    _checked_pages(page)
                if isinstance(page, list):
                    out.extend(page)
            done += len(chunk)
        return out, urls[done:]

    def retry_failed(retried: bool) -> list[str]:
        """Once per stage: wait for the OSF, then the urls it refused to ask again (else none)."""
        if cut or retried or not failed_urls:
            return []
        urls = list(dict.fromkeys(failed_urls))
        failed_urls.clear()
        wait = _osf_retry_wait()
        _tick(
            pb,
            f"Waiting {int(wait)} seconds before asking the OSF again for {len(urls)} "
            f"folder{plural(len(urls))} it refused",
        )
        http.sleep(wait)
        return urls

    def drop_seen(rows: Any, seen: Any) -> Any:
        """The rows of a folder asked for again that an answer cut short had already given."""
        if (
            not isinstance(rows, pd.DataFrame)
            or len(rows) == 0
            or "osf_id" not in rows
            or not isinstance(seen, pd.DataFrame)
            or "osf_id" not in seen
        ):
            return rows
        return rows[rows["osf_id"].isna() | ~rows["osf_id"].isin(seen["osf_id"])]

    st: Any = _repo_info_cache_get("osf_listing_part", disk_key) if disk_key is not None else None
    if isinstance(st, dict) and st.get("stage") in ("trees", "components", "files"):
        n_found = _count_files(st["files"])
        _tick(
            pb,
            f"Going on with the listing a previous run stopped ({n_found} file{plural(n_found)} so far)",
        )
    else:
        has_children = (
            ~info["children"].isna() if "children" in info else pd.Series(False, index=info.index)
        )
        containers = info[
            info["osf_type"].isin(["nodes", "registrations"])
            & has_children
            & ~info["osf_id"].isna()
        ]["osf_id"].tolist()
        st = {
            "stage": "trees",
            "trees": list(dict.fromkeys(str(i) for i in containers)),
            "child": pd.DataFrame(),
            "providers": pd.DataFrame(),
            "missing": [],
            "covered": [],
            "walked": pd.DataFrame(),
            "urls": [],
            "files": pd.DataFrame(),
        }

    if st["stage"] == "trees":
        listings: dict[str, Any] = {}
        while st["trees"]:
            if budget_left() < 1:
                cut = True
                break
            node_id = st["trees"].pop(0)
            row = info[info["osf_id"] == node_id].iloc[0]
            _tick(pb, f"Listing the components of {node_id}")
            project = row.get("project")
            tree = _osf_tree(
                str(node_id),
                row["osf_type"],
                None if is_missing(project) else project,
                listings,
            )
            if tree is None:
                continue
            st["covered"].append(str(node_id))
            st["child"] = _cat(st["child"], tree["nodes"])
            st["providers"] = _cat(st["providers"], tree["providers"])
            st["missing"] = [*st["missing"], *tree["missing"]]
        if not cut:
            st["urls"] = _non_na(info[~info["osf_id"].isin(st["covered"])], "children")
            st["stage"] = "components"

    if not cut and st["stage"] == "components":
        depth = 0
        retried = False
        while True:
            while st["urls"]:
                depth += 1
                _tick(
                    pb,
                    f"Listing components: level {depth}, {len(st['urls'])} to check "
                    f"({len(st['child'])} found so far)",
                )
                got, left = fetch(st["urls"])
                children = _osf_parse_response(got)
                if retried:
                    children = drop_seen(children, st["child"])
                if children is not None:
                    st["child"] = _cat(st["child"], children)
                    st["walked"] = _cat(st["walked"], children)
                st["urls"] = [*left, *_non_na(children, "children")]
                if cut:
                    break
            if cut:
                break
            again = retry_failed(retried)
            if not again:
                break
            st["urls"] = again
            retried = True
        # what this stage could not list, kept apart so the next stage does not ask for it again
        # as a folder
        lost_urls.extend(failed_urls)
        failed_urls.clear()
        if not cut:
            if len(st["child"]) > 0:
                n = len(st["child"])
                _tick(pb, f"Found {n} component{plural(n)}")
            # Storage providers were already listed for every node _osf_tree() covered; the
            # rest (nodes it did not cover, and file or folder links) are listed through their
            # /files/ links as before.
            uncovered = _cat(info[~info["osf_id"].isin(st["covered"])], st["walked"])
            st["urls"] = [
                *_non_na(uncovered, "files"),
                *st["missing"],
                *_non_na(st["providers"], "files"),
            ]
            st["files"] = st["providers"]
            st["stage"] = "files"

    if not cut and st["stage"] == "files":
        retried = False
        while True:
            while st["urls"]:
                # a linked GitHub repository is listed through GitHub itself (2 requests, with
                # sizes); only the add-on's top folder is matched, so when that fails it is listed
                # through the OSF in full
                for u in dict.fromkeys(st["urls"]):
                    if (m := _GITHUB_FILES_LINK.search(u)) is None:
                        continue
                    gh_rows = _osf_github_files(m.group(1))
                    if gh_rows is not None:
                        st["files"] = _cat(st["files"], gh_rows)
                        st["urls"] = [x for x in st["urls"] if x != u]
                if not st["urls"]:
                    break
                n_files = _count_files(st["files"])
                _tick(
                    pb,
                    f"Listing files: {len(st['urls'])} folder{plural(len(st['urls']))} to check "
                    f"({n_files} file{plural(n_files)} found so far)",
                )
                got, left = fetch(st["urls"])
                files = _osf_parse_response(got)
                if retried:
                    files = drop_seen(files, st["files"])
                if files is not None:
                    st["files"] = _cat(st["files"], files)
                st["urls"] = [*left, *_non_na(files, "files")]
                if cut:
                    break
            if cut:
                break
            again = retry_failed(retried)
            if not again:
                break
            st["urls"] = again
            retried = True
        lost_urls.extend(failed_urls)
        failed_urls.clear()

    # What the OSF still refused after it was asked again (#681).
    short = len(lost_urls) > 0

    # Until the files stage, the providers listed with the trees are kept in st["providers"]
    # only; they are part of what was found so far.
    found_files = st["files"] if st["stage"] == "files" else st["providers"]
    data = bind_rows([x for x in (data, st["child"], found_files) if len(x) > 0 or x is data])

    if cut:
        n_files = _count_files(found_files)
        data = data.copy()
        data["listing_cut"] = True
        _tick(
            pb,
            f"Listing stopped at the limit of {int(max_requests)} requests "
            f"({n_files} file{plural(n_files)} found)",
        )
        ids = ", ".join(dict.fromkeys(str(i) for i in info["osf_id"].dropna()))
        warnings.warn(
            f"The OSF listing of {ids} stopped at the limit of {int(max_requests)} requests "
            f"(`max_requests`), with {n_files} file{plural(n_files)} listed: files in folders "
            "not yet opened are missing from it. Raise `max_requests` to list it in full"
            + (", or run again with `cache = TRUE` to list the next part" if disk_key else "")
            + ".",
            stacklevel=3,
        )
        part = _LISTING_PART.get()
        if part is not None:
            part["cut"] = True
            part["state"] = st
    if short:
        n_files = _count_files(found_files)
        n_lost = len(set(lost_urls))
        data = data.copy()
        data["listing_short"] = True
        ids = ", ".join(dict.fromkeys(str(i) for i in info["osf_id"].dropna()))
        warnings.warn(
            f"The OSF refused part of the listing of {ids}, also when asked again "
            f"({n_lost} folder{plural(n_lost)}), with {n_files} file{plural(n_files)} listed: "
            "files in those folders are missing from it. Run again later.",
            stacklevel=3,
        )
        # a listing with a gap is kept in no cache
        flag = _LISTING_COMPLETE.get()
        if flag is not None:
            flag[0] = False
    return data


def _count_files(frame: Any) -> int:
    """The number of file rows (``kind == "file"``) in a listing."""
    if not isinstance(frame, pd.DataFrame) or "kind" not in frame:
        return 0
    return int((frame["kind"] == "file").fillna(False).sum())


def _non_na(df: pd.DataFrame | None, col: str) -> list[str]:
    if df is None or col not in df.columns:
        return []
    return [str(v) for v in df[col].tolist() if not is_missing(v)]


def osf_type(guid: Any) -> Any:
    """Port of R/archive-osf.R::osf_type(): the type of an OSF GUID.

    ``"nodes"``, ``"files"``, ``"preprints"``, ``"registrations"``,
    ``"users"``...; ``"inaccessible"`` when the ID is well-formed but the OSF refused it or does
    not have it (private, embargoed, withdrawn, deleted); ``"unreachable"`` when the request itself
    failed (no connection, a server error, too many requests), so nothing is known about the link;
    ``None`` when the input is not a valid OSF ID. A sequence gives a list.
    """
    if not isinstance(guid, str) and guid is not None and isinstance(guid, Sequence | pd.Series):
        values = list(guid)
        if not values:
            return []
        if len(values) == 1:
            return [osf_type(values[0])]
        from metacheck.utils import pb

        bar = pb(len(values), "Checking OSF Types [:bar] :current/:total :elapsedfull")
        types = []
        for g in values:
            bar.tick()
            types.append(osf_type(g))
        return types

    ident = osf_check_id(guid)
    if ident is None:
        return None
    # A view-only key goes at the end of the address, as a second query field
    # (osf_check_id() keeps it on the id: "j9sdn?view_only=...").
    key = ""
    if "view_only=" in ident:
        key = re.sub(r"^.*view_only=([^&/]*).*$", r"\1", ident, flags=re.S)
    ident = re.sub(r"[?/].*$", "", ident, flags=re.S)
    suffix = f"&view_only={key}" if key else ""
    info = osf_get_all_pages(f"{_api()}/guids/{ident}/?resolve=false{suffix}")
    # A request that failed (no connection, a server error, too many requests) says nothing about
    # the link: "inaccessible" made prereg_check call such a link private, embargoed or withdrawn
    # (metacheck #541)
    err = _osf_err(info)
    if err is not None:
        return "unreachable" if err == "request_failed" else "inaccessible"
    from metacheck.archives.osf_helpers import _get

    otype = _get(info, "relationships", "referent", "links", "related", "meta", "type")
    if otype is None or (isinstance(otype, list) and len(otype) == 0):
        return None
    return otype[0] if isinstance(otype, list) else otype


def _osf_refusable_url(url: str) -> bool:
    """Port of ``.osf_refusable_url()``: can a refusal (HTTP 403) of this listing be one under load?

    In a project the OSF has shown to be public, a refusal of a component listing (``/children/``),
    a node's list of storages (``/files/``) or an OSF Storage folder is a refusal under load rather
    than a settled answer (see :func:`osf_info`). A linked storage such as Google Drive or Dropbox
    can refuse for good when its link to the account has lapsed, so its folders keep a 403 as
    settled.
    """
    url = _strip_query(url)
    return bool(grepl(r"/children/?$|/files/?$|/files/osfstorage(/[^/]*)?/?$", url))


#: answers of the OSF API worth asking again for at once: a rate limit (429), and a server error,
#: which the OSF gives under load (``.osf_is_transient()``, metacheck #681)
_OSF_TRANSIENT_STATUSES = (429, 500, 502, 503, 504)


def _osf_retry_wait() -> float:
    """Port of ``.osf_retry_wait()``: how long :func:`osf_info` waits before asking again (seconds).

    Under load the OSF refuses requests in bursts; the retries of :func:`osf_get_all_pages` (2 and 4
    seconds) fall inside such a burst, while the folder that failed in the corpus run of #681 was
    listed in full by a later run.
    """
    return 30


def _osf_max_page_size(url: str) -> str:
    """Port of R/archive-osf.R::.osf_max_page_size(): ask for 100 items per page."""
    if grepl(r"page%5Bsize%5D|page\[size\]", url):
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}page[size]=100"


def _osf_status_error(status: int) -> str | None:
    """Port of R/archive-osf.R::.osf_status_error(): HTTP status -> ``osf_error`` kind."""
    if status in (401, 403):
        return "forbidden"
    if status == 404:
        return "not_found"
    if status == 410:
        return "gone"
    if status >= 400:
        return "request_failed"
    return None


def _osf_error_result(kind: str) -> OsfResult:
    """Port of R/archive-osf.R::.osf_error_result(): an empty result carrying ``osf_error``."""
    out = OsfResult()
    out.osf_error = kind
    return out


def _strip_query(url: str) -> str:
    """R ``sub("\\?.*$", "", url)``."""
    return str(sub(r"\?.*$", "", url))


def _get_path(content: Any, *path: str) -> Any:
    from metacheck.archives.osf_helpers import _get

    return _get(content, *path)


def _num(x: Any) -> float | None:
    if isinstance(x, list):
        x = x[0] if x else None
    if x is None or isinstance(x, bool):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def osf_get_all_pages(url: str, page_end: float = math.inf) -> Any:
    """Port of R/archive-osf.R::osf_get_all_pages(): every page of an OSF API listing.

    Returns the records of a listing (an :class:`OsfResult`), or the resource
    itself (a ``dict``) for a single-resource URL. Pages after the first are
    fetched concurrently, up to page *page_end* (an absolute page number). A
    failure gives an empty :class:`OsfResult` with ``osf_error`` set; a
    listing shorter than the total the OSF reports warns and records
    ``osf_incomplete``.
    """
    from metacheck import http
    from metacheck.log import logger

    http.sleep(osf_delay() or 0)

    content = _osf_get_one_page(url)
    for attempt in (1, 2):
        err = _osf_err(content)
        if err is None or err != "request_failed":
            break
        http.sleep(2**attempt)
        content = _osf_get_one_page(url)
    if _osf_err(content) is not None:
        return _checked_pages(content)

    data = content.get("data") if isinstance(content, dict) else None
    next_url = _get_path(content, "links", "next")
    if isinstance(next_url, list):
        next_url = next_url[0] if next_url else None
    if next_url is None:
        if isinstance(data, list) or data is None or len(data) == 0:
            out = OsfResult(data if isinstance(data, list) else [])
            total1 = _num(_get_path(content, "links", "meta", "total"))
            if total1 is None:
                total1 = _num(_get_path(content, "meta", "total"))
            # the total counts the whole listing, also the pages before this one
            if total1 is not None:
                total1 -= _osf_items_before(url, content)
            if total1 is not None and math.isfinite(total1) and len(out) < total1:
                logger("osf_get_all_pages", {"url": url, "expected": total1, "got": len(out)})
                warnings.warn(
                    f"The OSF listed only {len(out)} of the {int(total1)} items it reports for "
                    f"{_strip_query(url)}. Anything not listed is not retrieved, so this "
                    "listing is incomplete. Run again (see ?osf_pat, which raises the request "
                    "limit).",
                    stacklevel=2,
                )
                out.osf_incomplete = {"expected": total1, "got": float(len(out))}
            return _checked_pages(out)
        return data

    first = list(data) if isinstance(data, list) else ([] if data is None else [data])
    found = regextract(r"(?<=page=)\d+", next_url, perl=True)
    next_page_num = float(found) if found is not None else None
    total = _num(_get_path(content, "links", "meta", "total"))
    if total is None:
        total = _num(_get_path(content, "meta", "total"))
    per_page = _num(_get_path(content, "links", "meta", "per_page"))
    if per_page is None:
        per_page = _num(_get_path(content, "meta", "per_page"))
    if next_page_num is None or total is None or per_page is None or per_page <= 0:
        # A later page that failed (after its own retries), or came back short, makes this listing
        # short too: it was dropped without the mark, so the listing looked complete (metacheck
        # #681). A short later page has already said so in its own warning.
        subdata = osf_get_all_pages(next_url, page_end)
        lost = _osf_err(subdata) is not None or not isinstance(subdata, list)
        short_later = getattr(subdata, "osf_incomplete", None) is not None
        if lost:
            subdata = []
        out = OsfResult(first + list(subdata))
        if lost or short_later:
            got = len(out)
            if lost:
                warnings.warn(
                    f"The OSF did not send every page of the listing of {_strip_query(url)} "
                    f"({got} item{plural(got)} listed). Anything not listed is not retrieved, so "
                    "this listing is incomplete. Run again (see ?osf_pat, which raises the request "
                    "limit).",
                    stacklevel=2,
                )
            out.osf_incomplete = {"expected": math.nan, "got": float(got)}
            return _checked_pages(out)
        return out

    last_page = min(math.ceil(total / per_page), page_end)
    if last_page < next_page_num:
        return OsfResult(first)

    page_urls = [
        sub(r"page=\d+", f"page={p}", next_url)
        for p in range(int(next_page_num), int(last_page) + 1)
    ]
    http.sleep(osf_delay() or 0)
    more_pages = _osf_get_pages_parallel(page_urls)
    for attempt in (1, 2):
        failed = [i for i, p in enumerate(more_pages) if _osf_err(p) is not None]
        if not failed:
            break
        http.sleep(2**attempt)
        retried = _osf_get_pages_parallel([page_urls[i] for i in failed])
        for i, page in zip(failed, retried, strict=True):
            more_pages[i] = page

    out = OsfResult(first)
    for page in more_pages:
        if _osf_err(page) is None and isinstance(page, dict):
            page_data = page.get("data")
            if isinstance(page_data, list):
                out.extend(page_data)
            elif isinstance(page_data, dict):
                out.append(page_data)

    got = len(out)
    # the pages before the first one asked for are not part of what was asked (the next page
    # follows the current one: current_page = next_page_num - 1)
    expected = min(total, per_page * page_end) - per_page * (next_page_num - 2)
    if math.isfinite(expected) and got < expected:
        logger("osf_get_all_pages", {"url": url, "expected": expected, "got": got})
        warnings.warn(
            f"The OSF listed only {got} of the {int(expected)} items it reports for "
            f"{_strip_query(url)}. Anything not listed is not retrieved, so this listing "
            "is incomplete. This usually means the OSF refused a request under load: run "
            "again (see ?osf_pat, which raises the request limit).",
            stacklevel=2,
        )
        out.osf_incomplete = {"expected": expected, "got": float(got)}
    return _checked_pages(out)


def _osf_items_before(url: str, content: Any) -> float:
    """Port of R/archive-osf.R::.osf_items_before() (metacheck 0.5).

    The number of items on the pages before the one *url* asks for (0 for page 1, or when the
    page or the page size is not known). The OSF's total counts the whole listing, so a listing
    that starts at a later page (``osf_preprint_list(page_start = 2)``) holds this many fewer.
    """
    found = regextract(r"(?<=[?&]page=)\d+", url, perl=True)
    per_page = _num(_get_path(content, "links", "meta", "per_page"))
    if per_page is None:
        per_page = _num(_get_path(content, "meta", "per_page"))
    if found is None or is_missing(found) or per_page is None:
        return 0.0
    return (float(found) - 1) * per_page


def _osf_get_one_page(url: str) -> Any:
    """Port of R/archive-osf.R::.osf_get_one_page(): fetch and parse one API page.

    Returns the parsed JSON document, or an :func:`_osf_error_result`.
    """
    from metacheck import http
    from metacheck.archives.osf_helpers import _osf_blocked, _osf_headers, _resp_body_json
    from metacheck.log import logger

    with _OSF_REQUESTS_LOCK:
        _OSF_REQUESTS[0] += 1
    try:
        resp = http.request(
            "GET",
            _osf_max_page_size(url),
            headers=_osf_headers()["headers"],
            max_tries=3,
            retry_statuses=_OSF_TRANSIENT_STATUSES,
        )
        if resp is None:
            return _osf_error_result("request_failed")
        # a request the OSF blocked (_osf_blocked()) failed; it is not an answer
        # that the folder is private
        err = "request_failed" if _osf_blocked(resp) else _osf_status_error(resp.status_code)
        if err is not None:
            logger("osf_get_all_pages", {"url": url, "status": resp.status_code})
            if resp.status_code == 429:
                from metacheck.archives.api_keys import key_limit_reached

                key_limit_reached("osf")
            out = _osf_error_result(err)
            # the status itself, for a caller that reads a 400 as an answer (_osf_lookup())
            out.osf_status = int(resp.status_code)
            return out
        return _resp_body_json(resp)
    except Exception:
        return _osf_error_result("request_failed")


def _osf_record_simplify(record: Any) -> Any:
    """Port of R/archive-osf.R::.osf_record_simplify() (metacheck 0.5, #749).

    One OSF record taken from a larger answer (a registration listed with its project) in the
    form a request for that record alone returns: without the records embedded in it. (R also
    writes it out and reads it again simplified; parsed JSON is already that form here.)
    """
    if not isinstance(record, dict):
        return record
    return {k: v for k, v in record.items() if k != "embeds"}


_OSF_GUID_INFO_CACHE: dict[str, Any] = {}
_OSF_GUID_INFLIGHT: dict[str, Future[Any]] = {}
_OSF_GUID_INFO_LOCK = threading.Lock()
_NATIVE_OSF_GET_ONE_PAGE = _osf_get_one_page


def _osf_guid_cache_key(full_id: str) -> str:
    """Auth- and endpoint-isolated key for cached OSF HTTP 200 GUID responses."""
    from metacheck.archives.osf_helpers import osf_pat
    from metacheck.utils import get_option

    base_key = str(full_id).lower()
    try:
        pat = osf_pat() or ""
    except Exception:
        pat = ""
    if isinstance(pat, str) and pat:
        auth_tag = hashlib.sha256(pat.encode("utf-8")).hexdigest()[:16]
        base_key = f"{base_key}::auth={auth_tag}"
    api = str(get_option("metacheck.osf.api", "https://api.osf.io/v2") or "").rstrip("/")
    if api and api != "https://api.osf.io/v2":
        base_key = f"{base_key}::api={api}"
    return base_key


def _osf_lookup_target_url(loc: str | None, osf_api: str) -> str | None:
    """Resolve a same-origin /guids/<id>/ 302 Location and attach combined embeds."""
    from urllib.parse import urlsplit

    if not loc or not isinstance(loc, str):
        return None
    api_p = urlsplit(osf_api)
    if not api_p.hostname:
        return None
    if loc.startswith("/"):
        port_part = f":{api_p.port}" if api_p.port else ""
        loc = f"{api_p.scheme}://{api_p.hostname}{port_part}{loc}"
    loc_p = urlsplit(loc)
    if (
        (loc_p.scheme or "").lower() != (api_p.scheme or "").lower()
        or (loc_p.hostname or "").lower() != (api_p.hostname or "").lower()
        or loc_p.port != api_p.port
    ):
        return None
    sep = "&" if "?" in loc else "?"
    path = loc_p.path or ""
    if "/nodes/" in path:
        return f"{loc}{sep}embed=registrations&embed=bibliographic_contributors"
    if "/registrations/" in path or "/preprints/" in path:
        return f"{loc}{sep}embed=bibliographic_contributors"
    # /files/ and /users/ reject embed= with HTTP 400
    return loc


def _osf_fetch_guid_combined(osf_id: str, view_only: str = "") -> tuple[Any, Any]:
    """Fetch a single OSF GUID via 302 Location + combined embeds, deduplicating in-flight calls.

    Returns ``(response_or_none, parsed_json_or_error_or_none)``. Returns ``(None, None)``
    when the server did not redirect (caller falls back to legacy ``/guids/?embed=``).
    """
    from metacheck import http
    from metacheck.archives.osf_helpers import _osf_blocked, _osf_headers, _resp_body_json
    from metacheck.utils import get_option

    full_id = f"{osf_id}?view_only={view_only}" if view_only else osf_id
    gkey = _osf_guid_cache_key(full_id)
    use_cache = get_option("metacheck.osf.cache", True) is True

    if use_cache:
        with _OSF_GUID_INFO_LOCK:
            cached_resp = _OSF_GUID_INFO_CACHE.get(gkey)
            if cached_resp is not None:
                with contextlib.suppress(Exception):
                    return cached_resp, _resp_body_json(cached_resp)
            inflight = _OSF_GUID_INFLIGHT.get(gkey)
            if inflight is None:
                fut: Future[Any] = Future()
                _OSF_GUID_INFLIGHT[gkey] = fut
                owner = True
            else:
                fut = inflight
                owner = False
        if not owner:
            return cast("tuple[Any, Any]", fut.result())
    else:
        fut = Future()
        owner = True

    result: tuple[Any, Any] = (None, None)
    try:
        osf_api = _api().rstrip("/")
        q = f"?view_only={view_only}" if view_only else ""
        hdrs = _osf_headers()["headers"]
        r1 = http.request(
            "GET",
            f"{osf_api}/guids/{osf_id}/{q}",
            headers=hdrs,
            follow_redirects=False,
            max_tries=3,
            retry_statuses=_OSF_TRANSIENT_STATUSES,
        )
        if r1 is None:
            result = (None, _osf_error_result("request_failed"))
        elif r1.status_code in (301, 302, 303, 307, 308):
            target = _osf_lookup_target_url(r1.headers.get("location"), osf_api)
            if target is not None:
                r2 = http.request(
                    "GET",
                    target,
                    headers=hdrs,
                    max_tries=3,
                    retry_statuses=_OSF_TRANSIENT_STATUSES,
                )
                if r2 is None:
                    result = (None, _osf_error_result("request_failed"))
                else:
                    err2 = (
                        "request_failed" if _osf_blocked(r2) else _osf_status_error(r2.status_code)
                    )
                    if err2 is not None:
                        if r2.status_code == 429:
                            from metacheck.archives.api_keys import key_limit_reached

                            key_limit_reached("osf")
                        out_err = _osf_error_result(err2)
                        out_err.osf_status = int(r2.status_code)
                        result = (r2, out_err)
                    else:
                        parsed = _resp_body_json(r2)
                        if use_cache:
                            with _OSF_GUID_INFO_LOCK:
                                _OSF_GUID_INFO_CACHE[gkey] = r2
                        result = (r2, parsed)
        elif r1.status_code != 200:
            err1 = "request_failed" if _osf_blocked(r1) else _osf_status_error(r1.status_code)
            if err1 is not None:
                if r1.status_code == 429:
                    from metacheck.archives.api_keys import key_limit_reached

                    key_limit_reached("osf")
                out_err = _osf_error_result(err1)
                out_err.osf_status = int(r1.status_code)
                result = (r1, out_err)
    except Exception:
        result = (None, _osf_error_result("request_failed"))
    finally:
        if use_cache and owner:
            with _OSF_GUID_INFO_LOCK:
                _OSF_GUID_INFLIGHT.pop(gkey, None)
            if not fut.done():
                fut.set_result(result)
    return result


def _osf_lookup(guid: Any) -> dict[str, Any]:
    """Port of R/archive-osf.R::.osf_lookup() (metacheck 0.5, #749): what a linked OSF id is,
    with its registrations, in one request.

    ``guids/<id>/?embed=registrations`` answers with the record the id stands for and, for a
    project, the registrations made from it with their full records: a registration needs one
    request (not one for its type and one for its record), and a project's registrations cost
    no further request. A project with more registrations than the answer embeds is asked once
    more for the list. Answers are kept for the session (:func:`osf_cache_clear`, option
    ``metacheck.osf.cache``), apart for each token and view-only key, as they see different
    projects; a refusal is kept for ``metacheck.osf.cache_ttl`` seconds, and an answer the OSF
    did not give is not kept.

    Returns ``{"type", "info", "registrations"}``: *type* as :func:`osf_type` gives it
    ("registrations", "nodes", "files", ..., "inaccessible", "unreachable", or ``None`` for no
    valid id); *info* the record of a registration; *registrations* the records of the
    registrations made from a project.
    """
    from metacheck import http
    from metacheck.utils import get_option

    def answer(type_: Any, info: Any = None, registrations: Any = None) -> dict[str, Any]:
        return {"type": type_, "info": info, "registrations": registrations or []}

    checked = osf_check_id(guid)
    if isinstance(checked, list):
        if len(checked) != 1:
            return answer(None)
        checked = checked[0]
    if is_missing(checked) or not isinstance(checked, str):
        return answer(None)
    key = (
        re.sub(r"^.*view_only=([^&/]*).*$", r"\1", checked, flags=re.S)
        if "view_only=" in checked
        else ""
    )
    osf_id = re.sub(r"[?/].*$", "", checked, flags=re.S)
    cache_key = _osf_guid_cache_key(f"{osf_id}|{key}")
    use_cache = get_option("metacheck.osf.cache", True) is True
    kept = _OSF_LOOKUP_CACHE.get(cache_key) if use_cache else None
    if kept is not None and (
        kept["type"] != "inaccessible"
        or time.monotonic() - _OSF_LOOKUP_REFUSED.get(cache_key, -math.inf) < _listing_ttl()
    ):
        return kept
    osf_api = _api()
    # a public registration is in the online snapshot of the OSF's
    # registrations: read from there, the OSF is not asked (a link with a
    # view-only key is to something that is not public)
    if not key:
        info = _osf_snapshot_registration(osf_id)
        if info is not None:
            out = answer("registrations", info)
            if use_cache:
                _OSF_LOOKUP_CACHE[cache_key] = out
            return out
    view = f"&view_only={key}" if key else ""

    def get_raw(url: str) -> Any:
        http.sleep(osf_delay() or 0)
        content = _osf_get_one_page(url)
        # a failed request is tried again, as osf_get_all_pages() does; not a request the OSF
        # calls wrong (400), which will not change
        for attempt in (1, 2):
            if _osf_err(content) != "request_failed" or getattr(content, "osf_status", None) == 400:
                break
            http.sleep(2**attempt)
            content = _osf_get_one_page(url)
        return content

    content: Any = None
    if (
        _osf_get_one_page is _NATIVE_OSF_GET_ONE_PAGE
        and (osf_delay() or 0) <= 0
        and http._is_real_transport(osf_api)
    ):
        _, combined = _osf_fetch_guid_combined(osf_id, key)
        if combined is not None:
            content = combined
    if content is None:
        content = get_raw(f"{osf_api}/guids/{osf_id}/?embed=registrations{view}")
    err = _osf_err(content)
    # A file or a preprint has no registrations, and the OSF calls the request wrong (400): such
    # a link is asked for its type alone, as before.
    if getattr(content, "osf_status", None) == 400:
        type_ = osf_type(guid)
        if isinstance(type_, list):
            type_ = type_[0] if type_ else None
        if type_ not in ("registrations", "nodes", "unreachable"):
            out = answer(type_)
            if use_cache:
                _OSF_LOOKUP_CACHE[cache_key] = out
                if type_ == "inaccessible":
                    _OSF_LOOKUP_REFUSED[cache_key] = time.monotonic()
            return out
        return answer("unreachable")
    # a failed request says nothing about the link (#541), and is asked again the next time
    if err == "request_failed":
        return answer("unreachable")
    if err is not None:
        out = answer("inaccessible")
    else:
        data = content.get("data") if isinstance(content, dict) else None
        type_ = data.get("type") if isinstance(data, dict) else None
        if type_ is None or type_ == []:
            type_ = None
        out = answer(type_)
        if type_ == "registrations":
            out["info"] = _osf_record_simplify(data)
        if type_ == "nodes" and isinstance(data, dict):
            embedded = _get_path(data, "embeds", "registrations") or {}
            regs = embedded.get("data") if isinstance(embedded, dict) else None
            regs = list(regs) if isinstance(regs, list) else []
            total = _num(_get_path(embedded, "links", "meta", "total"))
            if total is None:
                total = _num(_get_path(embedded, "meta", "total"))
            if total is None:
                total = float(len(regs))
            if total > len(regs):
                more = get_raw(f"{osf_api}/nodes/{osf_id}/registrations/{re.sub('^&', '?', view)}")
                more_data = more.get("data") if isinstance(more, dict) else None
                if (
                    _osf_err(more) is None
                    and isinstance(more_data, list)
                    and len(more_data) > len(regs)
                ):
                    regs = more_data
            out["registrations"] = [_osf_record_simplify(r) for r in regs]
    if use_cache:
        _OSF_LOOKUP_CACHE[cache_key] = out
        if out["type"] == "inaccessible":
            _OSF_LOOKUP_REFUSED[cache_key] = time.monotonic()
    return out


_OSF_SNAPSHOT_COLS = (
    "id",
    "title",
    "template_name",
    "template_id",
    "status",
    "listed_by_osf",
    "date_created",
    "date_modified",
    "date_registered",
    "embargo_end_date",
    "ia_url",
    "responses_json",
)


def _osf_snapshot_registration(osf_id: Any) -> dict[str, Any] | None:
    """Port of ``R/archive-osf.R::.osf_snapshot_registration()``.

    Looks up a public registration in the online snapshot of the OSF's
    registrations and returns it in the form :func:`_osf_lookup` gets from
    the OSF, or ``None`` when the id is not in the snapshot.
    """
    from metacheck import _json
    from metacheck.prereg.readers import _prereg_snapshot_online

    if not isinstance(osf_id, str):
        return None
    ident = osf_id.lower()
    if not re.fullmatch(r"[a-z0-9]{5}", ident):
        return None
    try:
        hits = _prereg_snapshot_online(
            "osf",
            [ident],
            lambda xs: [None if is_missing(x) else str(x).lower() for x in xs],
            _OSF_SNAPSHOT_COLS,
            file_columns=_OSF_SNAPSHOT_COLS,
        )
        row = hits.get(ident)
    except Exception:
        return None
    if row is None or len(row) != 1:
        return None
    listed = row["listed_by_osf"].iloc[0] if "listed_by_osf" in row.columns else None
    if listed is False or (not is_missing(listed) and bool(listed) is False):
        return None

    def item(name: str) -> str | None:
        if name not in row.columns:
            return None
        v = row[name].iloc[0]
        if v is None or is_missing(v):
            return None
        return str(v)

    resp_raw = item("responses_json")
    try:
        responses: Any = {} if resp_raw is None else _json.loads(resp_raw)
    except Exception:
        return None
    schema_id = item("template_id")
    if responses is None or schema_id is None:
        return None
    return {
        "id": item("id"),
        "type": "registrations",
        "attributes": {
            "title": item("title"),
            "registration_supplement": item("template_name"),
            "date_created": item("date_created"),
            "date_modified": item("date_modified"),
            "date_registered": item("date_registered"),
            "embargo_end_date": item("embargo_end_date"),
            "ia_url": item("ia_url"),
            "withdrawn": item("status") == "withdrawn",
            "registration_responses": responses,
        },
        "relationships": {
            "registration_schema": {
                "data": {"id": schema_id, "type": "registration-schemas"},
                "links": {
                    "related": {
                        "href": f"{_api()}/schemas/registrations/{schema_id}/",
                    }
                },
            }
        },
    }


def _osf_snapshot_schema(schema_id: Any) -> dict[str, Any] | None:
    """Port of ``R/archive-osf.R::.osf_snapshot_schema()``.

    Returns the schema of an OSF registration template (``blocks`` or
    ``pages``) from the online snapshot's ``osf_templates`` table, or ``None``.
    """
    from metacheck import _json
    from metacheck.prereg.readers import _prereg_snapshot_table

    if not isinstance(schema_id, str) or not schema_id:
        return None
    try:
        tab = _prereg_snapshot_table("osf_templates")
    except Exception:
        return None
    if tab is None or not {"template_id", "schema_json"} <= set(tab.columns):
        return None
    tids = tab["template_id"].tolist()
    idx: int | None = None
    for i, tid in enumerate(tids):
        if not is_missing(tid) and str(tid) == schema_id:
            idx = i
            break
    if idx is None:
        return None
    raw = tab["schema_json"].iloc[idx]
    if raw is None or is_missing(raw):
        return None
    try:
        parsed = _json.loads(str(raw))
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _osf_get_pages_parallel(urls: Sequence[str]) -> list[Any]:
    """Port of R/archive-osf.R::.osf_get_pages_parallel(): several pages concurrently."""
    urls = list(urls)
    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=min(10, len(urls))) as pool:
        futures = [pool.submit(copy_context().run, _osf_get_one_page, u) for u in urls]
        return [f.result() for f in futures]


def osf_delay(delay: float | None = None) -> float:
    """Port of R/archive-osf.R::osf_delay(): get or set the wait (seconds) before OSF calls."""
    from metacheck.utils import get_option, options

    if delay is None:
        return get_option("metacheck.osf.delay")  # type: ignore[no-any-return]
    if isinstance(delay, bool) or not isinstance(delay, int | float):
        raise ValueError(
            "set osf_delay with a numeric value for the number of seconds to wait between OSF calls"
        )
    options({"metacheck.osf.delay": delay})
    return delay


# ---------------------------------------------------------------------------
# preprints
# ---------------------------------------------------------------------------


def _as_list(x: Any) -> list[Any]:
    if x is None:
        return []
    if isinstance(x, str) or not isinstance(x, Sequence):
        return [x]
    return list(x)


def osf_preprint_list(
    provider: Any = None,
    date_created: Any = None,
    date_modified: Any = None,
    page_start: int = 1,
    page_end: int | None = None,
) -> pd.DataFrame:
    """Port of R/archive-osf.R::osf_preprint_list(): list OSF preprints.

    Filters by *provider* (e.g. ``"psyarxiv"``) and by a single date or a
    ``[min, max]`` range for *date_created* / *date_modified*; reads pages
    *page_start* to *page_end* (default: just *page_start*) of 10 entries.
    """
    from metacheck._r import as_character
    from metacheck.archives.osf_helpers import _osf_preprint_data

    if page_end is None:
        page_end = page_start
    filters = [f"page={as_character(page_start)}"]
    if provider is not None:
        filters.append("filter[provider]=" + ",".join(str(p) for p in _as_list(provider)))
    for name, value in (("date_created", date_created), ("date_modified", date_modified)):
        values = [str(v) for v in _as_list(value)]
        if len(values) == 1:
            filters.append(f"filter[{name}]={values[0]}")
        elif len(values) == 2:
            filters.append(f"filter[{name}][gte]={min(values)}")
            filters.append(f"filter[{name}][lte]={max(values)}")
    url = f"{_api()}/preprints/?" + "&".join(filters)
    pp = osf_get_all_pages(url, page_end=page_end)
    return _osf_preprint_data(pp)


# ---------------------------------------------------------------------------
# downloading
# ---------------------------------------------------------------------------

_MB = 1024 * 1024


def _cap_helpers() -> tuple[Any, Any, Any]:
    """``.cap_report()``, ``.cap_size_str()`` (R/cap-prompt.R) and ``.cap_num()``."""
    from metacheck.report.blocks import _cap_num

    _cap_size_str: Callable[[float | None], str]
    cap_report: Callable[[str], None]
    try:
        from metacheck.llm.cap_prompt import _cap_size_str, cap_report
    except ImportError:
        _cap_size_str, cap_report = _cap_size_str_local, _cap_report_local
    return cap_report, _cap_size_str, _cap_num


def _cap_report_local(message: str) -> None:
    from metacheck.archives import _message

    _message(message)
    warnings.warn(message, stacklevel=3)


def _cap_size_str_local(nbytes: float | None) -> str:
    if nbytes is None or nbytes != nbytes:
        return "unknown size"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 1 if nbytes <= 0 else min(len(units), 1 + math.floor(math.log(nbytes, 1024)))
    return f"{nbytes / 1024 ** (i - 1):.1f} {units[i - 1]}"


class _MaxFileSizeExceeded(Exception):
    """A streamed body grew past its byte limit (curl's ``maxfilesize_large``)."""


def _stream_to_file(
    url: str,
    path: str,
    timeout_s: float = 1800,
    max_tries: int = 5,
    max_bytes: float = math.inf,
) -> int:
    """GET *url* straight to *path* through :func:`metacheck.http.request`; returns the status.

    Retried as every storage request is (R's ``.storage_is_transient()``: 403,
    429, 5xx and connection failures), and the status of the last answer is
    returned: the body is written to *path* (a temporary file moved onto it
    once complete) unless that answer is one still being retried when the tries
    ran out. Raises the last connection error when every try failed to connect.
    A finite *max_bytes* stops the transfer once more bytes than that arrive (or
    at once when the Content-Length says so), raising
    :class:`_MaxFileSizeExceeded` with nothing left at *path*; a connection
    error is then not retried, since each retry would download up to the limit
    again (R: ``req_retry(retry_on_failure = !is.finite(max_bytes))`` with
    ``req_options(maxfilesize_large =)``).
    """
    from metacheck import http
    from metacheck.archives.download import _storage_is_transient
    from metacheck.archives.osf_helpers import _osf_headers

    limited = math.isfinite(max_bytes)

    def write(resp: Any) -> None:
        declared = resp.headers.get("content-length")
        if limited and declared and declared.isdigit() and int(declared) > max_bytes:
            raise _MaxFileSizeExceeded("Maximum file size exceeded")
        with atomic_write(path) as fh:
            written = 0
            for chunk in resp.iter_bytes():
                written += len(chunk)
                if limited and written > max_bytes:
                    raise _MaxFileSizeExceeded("Maximum file size exceeded")
                fh.write(chunk)

    resp = http.request(
        "GET",
        url,
        headers=_osf_headers()["headers"],
        timeout=timeout_s,
        max_tries=max_tries,
        is_transient=_storage_is_transient,
        retry_on_failure=not limited,
        sink=write,
        raise_errors=True,
    )
    if resp is None:  # raise_errors makes this impossible
        raise OSError(f"no response from {url}")
    return int(resp.status_code)


def _osf_prepare_save_paths(
    files: pd.DataFrame,
    contents: pd.DataFrame,
    osf_id: str,
    max_folder_length: float,
    ignore_folder_structure: bool,
) -> pd.DataFrame:
    """Where each listed file is saved, below the project folder (R: nested helper)."""
    from metacheck.utils import path_sanitize

    files = files.copy()
    c_ids = contents["osf_id"].tolist()
    c_project = contents["project"].tolist() if "project" in contents else [None] * len(contents)
    c_name = contents["name"].tolist() if "name" in contents else [None] * len(contents)
    rows_by_id: dict[Any, list[int]] = {}
    for k, cid in enumerate(c_ids):
        rows_by_id.setdefault(cid, []).append(k)

    parent_folders: list[str] = []
    for last_parent in files["project"].tolist() if "project" in files else [None] * len(files):
        chain: list[int] = []
        while not is_missing(last_parent) and last_parent != osf_id:
            hits = rows_by_id.get(last_parent, [])
            if not hits:
                break
            chain.extend(hits)
            last_parent = c_project[chain[-1]]
            if last_parent is not None and is_missing(last_parent):
                last_parent = None
        if not chain:
            chain = list(rows_by_id.get(osf_id, []))
        names = [c_name[k] for k in reversed(chain)]
        sanitized = path_sanitize(names) if names else []
        parent_folders.append("/".join("NA" if s is None else s for s in sanitized))

    paths = files["path"].tolist()
    in_path = [
        (f"/{folder}/" in ("NA" if is_missing(p) else str(p)))
        and ("NA" if is_missing(p) else str(p)).find(f"/{folder}/") == 0
        for folder, p in zip(parent_folders, paths, strict=True)
    ]
    if in_path and all(in_path):
        parent_folders = [""] * len(files)

    providers = files["provider"].tolist()
    save = [
        f"{'NA' if is_missing(prov) else prov}{'/' if folder else ''}{folder}{'NA' if is_missing(p) else p}"
        for prov, folder, p in zip(providers, parent_folders, paths, strict=True)
    ]

    if max_folder_length < math.inf:
        hacky = "--replace-this--"
        width = int(max_folder_length)
        new_save = []
        for sp in save:
            fp = sp + hacky if sp.endswith("/") else sp
            parts = strsplit(_r_dirname(fp), "/", fixed=True)
            trimmed = "/".join(part[:width] for part in parts)
            new_save.append(f"{trimmed}/{_r_basename(fp)}".replace(hacky, ""))
        if any(a != b for a, b in zip(new_save, save, strict=True)):
            warnings.warn(
                "Some folder names were truncated to max_folder_length = "
                f"{_r_num(max_folder_length)} characters",
                stacklevel=3,
            )
        save = new_save

    kind = files["kind"].tolist()
    to_copy = [i for i, k in enumerate(kind) if _eq(k, "file")]
    if ignore_folder_structure and to_copy:
        names = files["name"].tolist()
        ids = files["osf_id"].tolist()
        flat = path_sanitize([names[i] for i in to_copy], keep_sep=False)
        seen: set[Any] = set()
        for pos, i in enumerate(to_copy):
            value = flat[pos]
            if value in seen:
                value = f"{'NA' if is_missing(ids[i]) else ids[i]}-{'NA' if is_missing(names[i]) else names[i]}"
            else:
                seen.add(value)
            save[i] = value
    files["save_path"] = pd.Series(save, index=files.index, dtype="string")
    return files


def _r_dirname(path: str) -> str:
    """R ``dirname()``: trailing slashes dropped, ``"."`` without a slash (on
    Windows ``"\\"`` separates too, and the result has ``"/"``)."""
    if path == "":
        return ""
    stripped = slashed(path).rstrip("/")
    if stripped == "":
        return "/"
    head, sep, _ = stripped.rpartition("/")
    if not sep:
        return "."
    head = head.rstrip("/")
    return head if head else "/"


def _r_basename(path: str) -> str:
    """R ``basename()`` on Unix: the part after the last slash, trailing slashes dropped."""
    return slashed(path).rstrip("/").rpartition("/")[2]


def _r_num(x: float) -> str:
    from metacheck._r import as_character

    return as_character(float(x)) or "NA"


def _osf_zip_url(node: str) -> str:
    return f"https://files.osf.io/v1/resources/{node}/providers/osfstorage/?zip="


def _remove_file(path: str) -> None:
    """R ``unlink(path)``: remove a file if it is there."""
    with contextlib.suppress(OSError):
        os.remove(path)


def _osf_download_zip(
    zip_url: str,
    zip_path: str,
    zip_size: float = math.nan,
    timeout_s: float = 1800,
    max_bytes: float = math.inf,
) -> str:
    """Stream one Waterbutler archive to disk, reporting each stage.

    Port of ``.osf_download_zip()`` (R/archive-osf.R). The OSF never reports an
    archive's size, so *zip_size* is the size its files are listed at, and the
    budget is enforced while the bytes arrive: past *max_bytes* the transfer
    stops and an error says the archive exceeded the budget. A failed or
    refused download leaves no file at *zip_path*.
    """
    import time

    from metacheck.archives import _message
    from metacheck.report.blocks import _cap_num

    t0 = time.monotonic()
    size = (
        f"files listed at {zip_size / 1024**2:.1f} MB"
        if math.isfinite(zip_size)
        else "unknown size"
    )
    _message(f"[zip] requesting archive: {zip_url} ({size})")
    _message(
        "[zip] OSF builds the archive server-side first; for a large repo this can take "
        "several minutes before download starts. Streaming to:"
    )
    _message("[zip]   ", zip_path)
    try:
        status = _stream_to_file(zip_url, zip_path, timeout_s=timeout_s, max_bytes=max_bytes)
    except Exception as exc:
        elapsed = _r_num(r_round(time.monotonic() - t0, 1))
        _remove_file(zip_path)
        if isinstance(exc, _MaxFileSizeExceeded):
            left = _cap_num(float(r_round(max_bytes / 1024**2, 1)))
            _message(
                f"[zip] STOPPED after {elapsed}s: the archive grew past the {left} MB left "
                "in the budget"
            )
            raise RuntimeError(
                f"OSF zip archive for {zip_url} exceeded the download budget"
            ) from exc
        _message(f"[zip] FAILED after {elapsed}s: {exc}")
        raise RuntimeError(f"OSF zip download failed for {zip_url}") from exc
    elapsed = _r_num(r_round(time.monotonic() - t0, 1))
    if status != 200:
        _remove_file(zip_path)  # an error page, not an archive
        _message(f"[zip] FAILED after {elapsed}s: HTTP {status}")
        raise RuntimeError(f"OSF zip download failed for {zip_url} (HTTP {status})")
    got = os.path.getsize(zip_path) if os.path.exists(zip_path) else 0
    _message(
        f"[zip] downloaded {got / 1024**2:.1f} MB in {elapsed}s -> {os.path.basename(zip_path)}"
    )
    return zip_path


def _copy_file(src: str, dest: str, overwrite: bool = False) -> bool:
    """R ``file.copy(from, to)``: FALSE when *dest* exists (unless *overwrite*)."""
    if not os.path.exists(src) or (os.path.exists(dest) and not overwrite):
        return False
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    try:
        shutil.copyfile(src, dest)
    except OSError:
        return False
    return True


def osf_file_download(
    osf_id: Any,
    download_to: str = ".",
    max_file_size: float | None = None,
    max_download_size: float | None = None,
    max_folder_length: float = math.inf,
    ignore_folder_structure: bool = False,
    mode: str = "all",
    unzip: bool = True,
    metadata: bool = True,
    osf_pat: str | None = None,
    pb: Any = None,
) -> pd.DataFrame | None:
    """Port of R/archive-osf.R::osf_file_download(): download OSF projects.

    Each project is saved in its own folder (named after its ID) under
    *download_to*; downloading again resumes into the same folder. A user ID
    downloads every project the user contributes to; a table with an
    ``osf_id`` column (e.g. from :func:`osf_user_projects`) downloads those.

    *mode*: ``"all"`` (default) takes one archive per component without
    listing files (one row per node); ``"select"`` lists every file, applies
    *max_file_size* / *max_download_size* (MB) and verifies each download
    (one row per file); ``"zip"`` lists files but transports whole nodes as
    archives (kept, or unpacked with *unzip*); ``"files"`` is an old name for
    ``"select"``. With *metadata*, wikis, the activity log and descriptive
    metadata are written to ``_osf_metadata``. *osf_pat* sets the OSF token
    for the session.

    Note: metacheck's ``mode = "files"`` falls through every branch and
    downloads nothing (its alias line maps ``"select"`` to itself); pytacheck
    treats ``"files"`` as ``"select"``, as documented.
    """
    from metacheck.archives import _spinner
    from metacheck.archives.osf_helpers import osf_pat as _set_pat
    from metacheck.utils import match_arg

    mode = match_arg(mode, ["all", "select", "files", "zip"])
    if mode == "files":
        mode = "select"
    if max_download_size is None:
        max_download_size = math.inf
    if max_file_size is None:
        max_file_size = math.inf
    if osf_pat is not None:
        _set_pat(osf_pat)

    if isinstance(osf_id, pd.DataFrame):
        id_cols = [c for c in ("osf_id", "osf_project", "id") if c in osf_id.columns]
        if not id_cols:
            raise ValueError(
                "`osf_id` is a data frame with no `osf_id` column. Pass the table from "
                "osf_user_projects(), or a vector of IDs."
            )
        osf_id = osf_id[id_cols[0]].tolist()

    raw = [osf_id] if isinstance(osf_id, str) or osf_id is None else list(osf_id)
    ids = list(dict.fromkeys(v for v in osf_check_id(raw) if v is not None)) if raw else []
    if not ids:
        return None

    with _spinner(pb, "OSF File Download") as bar:
        return _osf_file_download_ids(
            ids,
            download_to=download_to,
            max_file_size=max_file_size,
            max_download_size=max_download_size,
            max_folder_length=max_folder_length,
            ignore_folder_structure=ignore_folder_structure,
            mode=mode,
            unzip=unzip,
            metadata=metadata,
            pb=bar,
        )


def _osf_file_download_ids(
    ids: list[str],
    download_to: str,
    max_file_size: float,
    max_download_size: float,
    max_folder_length: float,
    ignore_folder_structure: bool,
    mode: str,
    unzip: bool,
    metadata: bool,
    pb: Any,
) -> pd.DataFrame | None:
    """The body of :func:`osf_file_download` once the IDs are checked."""
    from metacheck.archives import _message, _tick
    from metacheck.archives.osf_helpers import _osf_expand_user_ids, _osf_verify_downloads
    from metacheck.log import logger
    from metacheck.utils import left_join

    ids = _osf_expand_user_ids(ids, pb=pb)
    if not ids:
        return None

    if len(ids) > 1:
        _tick(pb, f"Starting downloads for {len(ids)} OSF projects...\n")
        results: list[pd.DataFrame | None] = []
        for x in ids:
            try:
                results.append(
                    osf_file_download(
                        osf_id=x,
                        download_to=download_to,
                        max_file_size=max_file_size,
                        max_download_size=max_download_size,
                        max_folder_length=max_folder_length,
                        ignore_folder_structure=ignore_folder_structure,
                        mode=mode,
                        unzip=unzip,
                        metadata=metadata,
                    )
                )
            except Exception as exc:
                warnings.warn(f"{x} resulted in an error:\n  {exc}\n", stacklevel=2)
        _tick(pb, f"...Completed downloads for {len(ids)} OSF projects")
        return bind_rows(results)

    osf_id = ids[0]

    if mode == "all":
        from metacheck.archives.osf_all import _osf_download_all

        return _osf_download_all(osf_id, download_to, metadata=metadata, pb=pb)

    cap_report, cap_size_str, cap_num = _cap_helpers()

    _tick(pb, f"Starting retrieval for {osf_id}")
    contents = osf_info(osf_id, recursive=True, pb=pb)
    cols = [
        c
        for c in (
            "osf_id",
            "name",
            "provider",
            "path",
            "kind",
            "size",
            "download_url",
            "parent",
            "project",
        )
        if c in contents.columns
    ]
    is_files = (
        (contents["osf_type"] == "files").fillna(False).astype(bool)
        if "osf_type" in contents
        else pd.Series(False, index=contents.index)
    )
    files = contents.loc[is_files, cols].reset_index(drop=True)

    def kind_is_file(df: pd.DataFrame) -> list[bool]:
        return [_eq(k, "file") for k in df["kind"].tolist()] if "kind" in df else [False] * len(df)

    file_mask = kind_is_file(files)
    n_f = sum(file_mask)
    if n_f > 0:
        sizes: pd.Series[Any] | list[Any] = (
            pd.to_numeric(files["size"], errors="coerce")[file_mask] if "size" in files else []
        )
        total_bytes = float(pd.Series(sizes, dtype="float64").sum(skipna=True))
        _message(f"{osf_id}: {n_f} file{plural(n_f)}, {cap_size_str(total_bytes)} to download")

    if len(files) == 0:
        types = contents["osf_type"].tolist() if "osf_type" in contents else []
        unreadable = [t for t in types if t in ("unfound", "private", "error", "invalid")]
        if unreadable:
            why = unreadable[0]
            reason = {
                "unfound": f"no such project on the OSF. Check the ID at https://osf.io/{osf_id}",
                "private": "this project is private and your token cannot read it. See ?osf_pat",
                "invalid": "not a valid OSF ID",
            }.get(why, "the OSF could not be reached for this project")
            _message(f"{osf_id}: {reason}. Nothing was downloaded.")
        else:
            _tick(pb, f"- {osf_id} contained no files")
        return None

    size_num = (
        pd.to_numeric(files["size"], errors="coerce")
        if "size" in files
        else pd.Series(math.nan, index=files.index)
    )

    # restrict file size
    if mode == "select" and math.isfinite(max_file_size) and max_file_size > 0:
        too_big = [i for i, s in enumerate(size_num.tolist()) if s == s and s > max_file_size * _MB]
        if too_big:
            names = files["name"].tolist()
            big_sizes = [size_num.iloc[i] for i in too_big]
            largest = sorted(zip(too_big, big_sizes, strict=True), key=lambda t: -t[1])[0][0]
            n_big = len(too_big)
            _message(
                f"{n_big} file{plural(n_big)} in {osf_id} exceeded the {cap_num(max_file_size)} "
                f"MB per-file limit and {'was' if n_big == 1 else 'were'} skipped (the rest of "
                f"the repository was downloaded). Largest: {names[largest]} "
                # rounded up to 0.1 MB: rounded to whole MB, a 1.4 MB file over a 1 MB limit read
                # "(1 MB)" (#699)
                f"({cap_num(math.ceil(max(big_sizes) / _MB * 10) / 10)} MB). Raise max_file_size "
                "to include them."
            )
            files = files.drop(index=too_big).reset_index(drop=True)
            size_num = size_num.drop(index=too_big).reset_index(drop=True)

    # restrict total download size
    repo_total_mb = float(size_num.sum(skipna=True)) / _MB
    if mode == "select" and math.isfinite(max_download_size) and repo_total_mb > max_download_size:
        need_total = math.ceil(repo_total_mb)
        cap_report(
            f"Repository {osf_id} was not downloaded: its {len(files)} file{plural(len(files))} "
            f"total {cap_num(need_total)} MB, over the {cap_num(max_download_size)} MB "
            f"per-repository limit. Set `max_download_size >= {cap_num(need_total)}` to "
            "download it."
        )
        files = files.iloc[0:0]

    # set up download directory
    download_to = _normalize(download_to)
    if os.path.isdir(download_to):
        download_to = os.path.join(download_to, osf_id).replace("\\", "/")
    resuming = os.path.isdir(download_to)
    os.makedirs(download_to, exist_ok=True)
    _tick(
        pb,
        f"- Adding to existing directory {download_to}"
        if resuming
        else f"- Created directory {download_to}",
    )

    files_to_copy: list[int] = []
    # osf_ids of files left out because they did not fit in the budget
    # (mode = "zip"); reported with attempted = FALSE
    budget_skipped: list[Any] = []
    file_rows = [i for i, f in enumerate(kind_is_file(files)) if f]
    tmp_dirs: list[str] = []
    try:
        if file_rows and mode == "select":
            temppath = tempfile.mkdtemp()
            tmp_dirs.append(temppath)
            files_to_download = list(file_rows)
            files = _osf_prepare_save_paths(
                files, contents, osf_id, max_folder_length, ignore_folder_structure
            )
            providers = files["provider"].tolist()
            save_paths = files["save_path"].tolist()
            sizes = pd.to_numeric(files["size"], errors="coerce").tolist()
            if resuming and files_to_download:
                already: list[bool] = []
                for i in files_to_download:
                    on_disk = os.path.join(download_to, save_paths[i])
                    trust = is_missing(providers[i]) or str(providers[i]).lower() == "osfstorage"
                    have = os.path.exists(on_disk) and not os.path.isdir(on_disk)
                    exp = sizes[i]
                    right = (not trust) or exp != exp or (have and os.path.getsize(on_disk) == exp)
                    already.append(have and right)
                n_have = sum(already)
                if n_have:
                    n_dl = len(files_to_download)
                    _message(
                        f"{n_have} of {n_dl} file{plural(n_dl)} from {osf_id} "
                        f"{'is' if n_have == 1 else 'are'} already on disk and "
                        f"{'was' if n_have == 1 else 'were'} not downloaded again."
                    )
                    files_to_copy.extend(
                        i for i, a in zip(files_to_download, already, strict=True) if a
                    )
                    files_to_download = [
                        i for i, a in zip(files_to_download, already, strict=True) if not a
                    ]

            _tick(pb, "Downloading files")
            dl_urls = [files["download_url"].iloc[i] for i in files_to_download]
            ids_col = files["osf_id"].tolist()
            dests = [os.path.join(temppath, str(ids_col[i])) for i in files_to_download]
            expected = [
                sizes[i]
                if (is_missing(providers[i]) or str(providers[i]).lower() == "osfstorage")
                else math.nan
                for i in files_to_download
            ]
            errs: list[Any] = []
            if dl_urls:
                from metacheck.archives.download import _download_many_parallel

                errs = list(_download_many_parallel(dl_urls, dests, expected))
            failed_j = [j for j, e in enumerate(errs) if not is_missing(e)]
            for j in failed_j:
                logger("osf_file_download", {"error": errs[j], "url": dl_urls[j]})
            if failed_j:
                n_dl = len(files_to_download)
                first = failed_j[0]
                _message(
                    f"{len(failed_j)} of {n_dl} file{plural(n_dl)} from {osf_id} failed to "
                    f"download after retries (e.g. {os.path.basename(str(dl_urls[first]))}: "
                    f"{errs[first]})."
                )
                if any("not authorised" in str(errs[j]) for j in failed_j):
                    warnings.warn(
                        f"{osf_id} is private and its files could not be downloaded without an "
                        "authorised OSF token. The listing shows the files because listings are "
                        "authorised, but the file downloads were refused. Set a token with "
                        'osf_pat("your-token") or OSF_PAT in .Renviron, then run this again. '
                        "See ?osf_pat",
                        stacklevel=2,
                    )
            _tick(pb, "Setting up file structure")
            for i in files_to_download:
                src = os.path.join(temppath, str(ids_col[i]))
                dest = os.path.join(download_to, save_paths[i])
                if os.path.exists(src):
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    _copy_file(src, dest)
                files_to_copy.append(i)
        elif file_rows and mode == "zip":
            files_to_copy, files, budget_skipped = _osf_zip_mode(
                files,
                contents,
                osf_id,
                download_to,
                max_download_size,
                max_folder_length,
                ignore_folder_structure,
                unzip,
                pb,
                tmp_dirs,
                cap_report,
                cap_num,
            )
    finally:
        for d in tmp_dirs:
            shutil.rmtree(d, ignore_errors=True)

    # return table
    folder = os.path.basename(download_to)
    kind_all = (
        [_eq(k, "file") for k in contents["kind"].tolist()]
        if "kind" in contents
        else [False] * len(contents)
    )
    ret_cols = ["osf_id", "name", "filetype", "size", "downloads", "provider"]
    ret = contents.loc[kind_all, [c for c in ret_cols if c in contents.columns]].reset_index(
        drop=True
    )
    ret.insert(0, "folder", pd.Series([folder] * len(ret), dtype="string"))
    n_file_rows = sum(kind_is_file(files))

    def joined(rows: list[int]) -> pd.DataFrame:
        copied = pd.DataFrame(
            {
                "osf_id": files["osf_id"].iloc[rows].tolist(),  # type: ignore[call-overload]  # stubs lack list[int] iloc
                "path": pd.Series(files["save_path"].iloc[rows].tolist(), dtype="string"),  # type: ignore[call-overload]  # stubs lack list[int] iloc
                "downloaded": pd.Series([True] * len(rows), dtype="boolean"),
            }
        ).astype({"osf_id": "string"})
        out = left_join(ret, copied, by="osf_id")
        out["downloaded"] = out["downloaded"].fillna(False).astype("boolean")
        return out

    if mode == "select" and files_to_copy:
        ret = joined(files_to_copy)
    elif mode == "zip" and n_file_rows > 0:
        if files_to_copy:
            ret = joined(files_to_copy)
        else:
            ret["path"] = pd.Series([None] * len(ret), dtype="string")
            ret["downloaded"] = pd.Series([False] * len(ret), dtype="boolean")
    else:
        # a project with folders but no files gives a zero-row table (metacheck's
        # `ret$downloaded <- FALSE` fails on it: U53)
        ret["downloaded"] = pd.Series([False] * len(ret), dtype="boolean")

    ret["download_path"] = pd.Series([download_to] * len(ret), dtype="string")
    ret["osf_project"] = pd.Series([osf_id] * len(ret), dtype="string")
    ret["osf_url"] = pd.Series([f"https://osf.io/{osf_id}"] * len(ret), dtype="string")

    if metadata is True:
        from metacheck.archives.osf_metadata import _osf_metadata_download

        try:
            _osf_metadata_download(osf_id, download_to, pb=pb)
        except Exception as exc:
            logger(".osf_metadata_download", {"osf_id": osf_id, "error": str(exc)})
            _message(
                f"Could not retrieve metadata for {osf_id} ({exc}); its files were downloaded."
            )

    check_size = [True] * len(ret)
    if mode == "zip" and unzip is not True and "path" in ret.columns:
        for i, p in enumerate(ret["path"].tolist()):
            if not is_missing(p) and str(p).endswith(".zip"):
                check_size[i] = False
    if "provider" in ret.columns:
        for i, prov in enumerate(ret["provider"].tolist()):
            if not (is_missing(prov) or str(prov).lower() == "osfstorage"):
                check_size[i] = False
    ret = cast("pd.DataFrame", _osf_verify_downloads(ret, download_to, check_size=check_size))

    # a file left out because it did not fit in the zip-mode budget was not
    # attempted either (R: `!(ret$osf_id %in% budget_skipped)`)
    planned = set(files["osf_id"].tolist()) if "osf_id" in files else set()
    planned -= set(budget_skipped)
    ret["attempted"] = pd.Series([o in planned for o in ret["osf_id"].tolist()], dtype="boolean")
    downloaded = [bool(d) for d in ret["downloaded"].fillna(False).tolist()] if len(ret) else []
    attempted = [bool(a) for a in ret["attempted"].tolist()] if len(ret) else []
    n_ok = sum(downloaded)
    failed = [i for i, (d, a) in enumerate(zip(downloaded, attempted, strict=True)) if not d and a]
    if failed:
        sizes_ret = (
            pd.to_numeric(ret["size"], errors="coerce").tolist()
            if "size" in ret
            else [0] * len(ret)
        )
        worst = sorted(
            failed, key=lambda i: -(sizes_ret[i] if sizes_ret[i] == sizes_ret[i] else -math.inf)
        )
        names = ret["name"].tolist()
        n_att = sum(attempted)
        warnings.warn(
            f"{len(failed)} of {n_att} file{plural(n_att)} from {osf_id} did not arrive on disk "
            f"(e.g. {', '.join(str(names[i]) for i in worst[:3])}). The returned table marks "
            f"{'it' if len(failed) == 1 else 'them'} downloaded = FALSE. Rerun to try again.",
            stacklevel=2,
        )
    n_skipped = len(attempted) - sum(attempted)
    skipped = f" ({n_skipped} skipped by the size limits)" if n_skipped > 0 else ""
    _tick(pb, f"{n_ok} of {sum(attempted)} files verified on disk{skipped}")
    return ret


def _normalize(path: str) -> str:
    """R ``normalizePath(path, winslash = "/", mustWork = FALSE)``.

    An existing path is made absolute (symlinks resolved); a path that does
    not exist yet comes back unchanged apart from ``~`` expansion, relative
    or not, as R returns it.
    """
    path = os.path.expanduser(str(path))
    if os.path.exists(path):
        return os.path.realpath(path).replace("\\", "/")
    return path


def _osf_zip_mode(
    files: pd.DataFrame,
    contents: pd.DataFrame,
    osf_id: str,
    download_to: str,
    max_download_size: float,
    max_folder_length: float,
    ignore_folder_structure: bool,
    unzip: bool,
    pb: Any,
    tmp_dirs: list[str],
    cap_report: Any,
    cap_num: Any,
) -> tuple[list[int], pd.DataFrame, list[Any]]:
    """``mode = "zip"``: one archive per node owning osfstorage files, the rest singly.

    The zip-mode branch of ``osf_file_download()`` (R/archive-osf.R).
    *max_download_size* is a budget for the whole project, shared by the
    archives and the files downloaded one by one: a node whose listed files do
    not fit in what is left is not archived, and the files left over are
    fetched smallest first, as many as fit (one with no listed size is left out
    while a limit is set). Returns the row numbers accounted for, *files* with
    ``save_path``, and the ``osf_id`` of the files left out by the budget.
    """
    from metacheck.archives import _message, _tick
    from metacheck.utils import path_sanitize

    kinds = files["kind"].tolist()
    provs = [None if is_missing(p) else str(p).lower() for p in files["provider"].tolist()]
    projects = files["project"].tolist() if "project" in files else [None] * len(files)
    is_file = [_eq(k, "file") for k in kinds]
    zip_nodes = list(
        dict.fromkeys(
            p
            for p, f, pv in zip(projects, is_file, provs, strict=True)
            if f and pv == "osfstorage" and not is_missing(p)
        )
    )
    other_idx = [
        i for i, (f, pv) in enumerate(zip(is_file, provs, strict=True)) if f and pv != "osfstorage"
    ]
    if other_idx:
        raw_provs = files["provider"].tolist()
        others = list(
            dict.fromkeys(
                "NA" if is_missing(raw_provs[i]) else str(raw_provs[i]) for i in other_idx
            )
        )
        n = len(other_idx)
        _message(
            f"[zip] {n} file{plural(n)} on {', '.join(others)} cannot be in an OSF archive (the "
            f"?zip= endpoint covers osfstorage only); downloading {'it' if n == 1 else 'them'} "
            "individually."
        )
    if len(zip_nodes) > 1:
        _message(
            f"[zip] osfstorage files belong to {len(zip_nodes)} nodes; requesting one archive per node."
        )

    files = _osf_prepare_save_paths(
        files, contents, osf_id, max_folder_length, ignore_folder_structure
    )
    save = files["save_path"].tolist()
    copied_rows: list[int] = []
    budget_skipped: list[Any] = []
    budget = max_download_size * _MB if math.isfinite(max_download_size) else math.inf
    used = 0.0
    sizes = pd.to_numeric(files["size"], errors="coerce").tolist()
    for node in zip_nodes:
        node_idx = [
            i
            for i, (f, p, pv) in enumerate(zip(is_file, projects, provs, strict=True))
            if f and _eq(p, node) and pv == "osfstorage"
        ]
        if not node_idx:
            continue
        zip_url = _osf_zip_url(node)
        # the OSF never reports an archive's size, so it is estimated from the
        # listed file sizes (a zip is compressed: normally smaller than this)
        zip_size = float(sum(x for x in (sizes[i] for i in node_idx) if x == x))
        _message(f"[zip] {node}: {len(node_idx)} file(s), {zip_size / _MB:.1f} MB listed")
        if used + zip_size > budget:
            _message(
                f"[zip] {node}: its files total {cap_num(float(r_round(zip_size / _MB, 1)))} MB, "
                f"more than the {cap_num(float(r_round((budget - used) / _MB, 1)))} MB left of "
                f"the {cap_num(max_download_size)} MB per-repository limit; they are downloaded "
                "individually below, as many as fit in the limit."
            )
            continue
        zip_name = f"{path_sanitize(node, keep_sep=False)}.zip"
        zip_path = os.path.join(download_to, zip_name)
        _tick(pb, f"Downloading zip archive for {node}")
        try:
            _osf_download_zip(zip_url, zip_path, zip_size=zip_size, max_bytes=budget - used)
        except Exception as exc:
            _message(
                f"[zip] {node}: archive download failed ({exc}); its files are downloaded "
                "individually below."
            )
            continue
        used += os.path.getsize(zip_path) if os.path.exists(zip_path) else 0
        if unzip is True:
            unzip_dir = tempfile.mkdtemp(prefix="osf-zip-")
            tmp_dirs.append(unzip_dir)
            # A name in the old DOS characters (CP437, as the OSF stores an accented letter)
            # stopped a whole-zip utils::unzip() on Windows, and with it the whole download
            # (#680); _unzip_all() takes such a member out. A member it cannot unpack is
            # downloaded individually below, with the rest of the files the archive did not
            # deliver.
            from metacheck.archives.zip_peek import _unzip_all, _unzip_failed_note

            unpacked = _unzip_all(zip_path, unzip_dir)
            note = (
                "the archive could not be read"
                if unpacked is None
                else _unzip_failed_note(unpacked, zip_name)
            )
            if note is not None:
                _message(f"[zip] {node}: {note}; downloaded individually below.")
            paths = files["path"].tolist()
            copied = []
            for i in node_idx:
                rel = sub("^/+", "", "NA" if is_missing(paths[i]) else str(paths[i]))
                src = os.path.join(unzip_dir, rel)
                # a file whose name not every system allows was unpacked under another name
                # (_archive_disk_path(), metacheck #752)
                if not os.path.exists(src):
                    from metacheck.utils import _portable_path

                    src = os.path.join(unzip_dir, _portable_path([rel])[0] or rel)
                if not os.path.exists(src):
                    continue
                dest = os.path.join(download_to, save[i])
                _copy_file(src, dest, overwrite=True)
                copied.append(i)
            copied_rows.extend(copied)
            _message(f"[zip] {node}: relocated {len(copied)} of {len(node_idx)} file(s)")
            os.remove(zip_path)
            shutil.rmtree(unzip_dir, ignore_errors=True)
        else:
            for i in node_idx:
                save[i] = zip_name
            copied_rows.extend(node_idx)
    files["save_path"] = pd.Series(save, index=files.index, dtype="string")

    left = [i for i, f in enumerate(is_file) if f and i not in set(copied_rows)]
    if left:
        _tick(pb, f"Downloading {len(left)} remaining file{plural(len(left))} individually")
        urls = files["download_url"].tolist()
        ids = files["osf_id"].tolist()
        wanted = [i for i in left if not is_missing(urls[i]) and str(urls[i]) != ""]
        if math.isfinite(budget) and wanted:
            # only as many as fit in what is left of the budget, smallest
            # first; a file with no listed size cannot be counted against it
            ord_ = sorted(wanted, key=lambda i: (sizes[i] != sizes[i], sizes[i]))
            fits: list[int] = []
            dropped: list[int] = []
            total = 0.0
            for i in ord_:
                total = total + sizes[i] if sizes[i] == sizes[i] else math.inf
                (fits if total <= budget - used else dropped).append(i)
            if dropped:
                budget_skipped.extend(ids[i] for i in dropped)
                listed = sum(sizes[i] for i in wanted if sizes[i] == sizes[i])
                need_total = math.ceil((used + listed) / _MB)
                n = len(dropped)
                # metacheck calls `cap_report()` here, which no longer exists
                # (renamed `.cap_report()`), so it stops with an error: U209
                cap_report(
                    f"{n} file{plural(n)} in {osf_id} did not fit in the "
                    f"{cap_num(max_download_size)} MB per-repository limit and "
                    f"{'was' if n == 1 else 'were'} not downloaded. Set "
                    f"`max_download_size >= {cap_num(need_total)}` to download "
                    f"{'it' if n == 1 else 'them'}."
                )
            wanted = fits
        if wanted:
            from metacheck.archives.download import _download_many_parallel

            temppath2 = tempfile.mkdtemp()
            tmp_dirs.append(temppath2)
            dests = [os.path.join(temppath2, str(ids[i])) for i in wanted]
            expected2 = [sizes[i] if provs[i] in ("osfstorage", None) else math.nan for i in wanted]
            errs = list(_download_many_parallel([urls[i] for i in wanted], dests, expected2))
            fetched = [i for i, e in zip(wanted, errs, strict=True) if is_missing(e)]
            copied_rows.extend(
                i
                for i in fetched
                if _copy_file(
                    os.path.join(temppath2, str(ids[i])),
                    os.path.join(download_to, save[i]),
                    overwrite=True,
                )
            )
            nfail = len(wanted) - len(fetched)
            if nfail > 0:
                _message(
                    f"[zip] {nfail} of {len(wanted)} individually-downloaded "
                    f"file{plural(len(wanted))} failed."
                )
    return copied_rows, files, budget_skipped
