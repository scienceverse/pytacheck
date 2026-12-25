"""OSF API helpers (port of ``R/archive-osf-helpers.R``).

OSF API responses are kept as parsed JSON: a single resource is a ``dict``
and a listing a list of resource dicts (R keeps the ``jsonlite``-simplified
data frame). The ``_osf_*_data()`` functions reproduce R's column semantics
over such records, including how ``a %||% b`` behaves on a simplified
listing: a field counts as present when *any* record in the listing has it.
"""

from __future__ import annotations

import os
import re
import warnings
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import pandas as pd

from metacheck._r import bind_rows, grepl
from metacheck._values import is_missing

if TYPE_CHECKING:
    import httpx

__all__ = ["osf_pat", "osf_user_projects"]

# pandas dtypes of the columns the OSF helpers build (R: chr / lgl / int / dbl)
_DTYPES: dict[str, str] = {
    "osf_id": "string",
    "name": "string",
    "description": "string",
    "osf_type": "string",
    "public": "boolean",
    "category": "string",
    "template": "string",
    "registration": "boolean",
    "preprint": "boolean",
    "self": "string",
    "children": "string",
    "files": "string",
    "parent": "string",
    "project": "string",
    "provider": "string",
    "kind": "string",
    "filetype": "string",
    "size": "float64",
    "downloads": "Int64",
    "path": "string",
    "download_url": "string",
    "doi": "string",
    "version": "Int64",
    "is_published": "boolean",
    "date_created": "string",
    "date_modified": "string",
    "date_registered": "string",
    "contributors": "string",
    "contributor_orcids": "string",
    "contributor_families": "string",
    "n_contributors": "Int64",
    "license_id": "string",
    "primary_file": "string",
    "orcid": "string",
    "osf_url": "string",
}


# ---------------------------------------------------------------------------
# record helpers
# ---------------------------------------------------------------------------


def _get(rec: Any, *path: str) -> Any:
    """``rec$a$b$c`` on parsed JSON (``None`` when any step is missing)."""
    cur = rec
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
        if cur is None:
            return None
    return cur


def _is_scalar(x: Any) -> bool:
    return isinstance(x, str | int | float | bool)


def _scalar(x: Any) -> Any:
    if isinstance(x, list | tuple):
        return x[0] if len(x) == 1 else (x or None)
    return x


def _records(data: Any) -> list[dict[str, Any]]:
    if data is None:
        return []
    if isinstance(data, dict):
        return [data] if data else []
    return [r for r in data if isinstance(r, dict)]


class _Cols:
    """Column extraction with ``%||%`` evaluated as R sees the data.

    Names are matched exactly (R's ``$`` also takes a unique prefix, so
    metacheck reads ``relationships$root`` from ``root_folder`` when there is
    no ``root``: U52). A single
    resource is a named list: ``x$a$b`` is ``NULL`` when any step is missing
    or JSON ``null``. A listing is a jsonlite data frame: a column exists
    when *any* record has the key (even with a ``null`` value, which becomes
    ``NA``), and ``$`` into a nested column whose values are all
    ``null``/scalars (an atomic vector, not a data frame) is an R error.
    """

    def __init__(
        self,
        records: list[dict[str, Any]],
        context: list[dict[str, Any]] | None = None,
        listing: bool = True,
    ):
        self.records = records
        self.context = records if context is None else context
        self.listing = listing

    def resolve(self, path: Sequence[str]) -> tuple[str, ...] | None:
        """The concrete keys ``x$p1$p2...`` selects, or ``None`` when it is ``NULL``."""
        keys: list[str] = []
        if not self.listing:
            cur: Any = self.context[0] if self.context else None
            for name in path:
                if cur is None or isinstance(cur, list):
                    return None
                if not isinstance(cur, dict):
                    raise TypeError("$ operator is invalid for atomic vectors")
                if name not in cur:
                    return None
                keys.append(name)
                cur = cur[name]
            return None if cur is None else tuple(keys)
        level: list[Any] = list(self.context)
        for depth, name in enumerate(path):
            if depth > 0 and not any(isinstance(v, dict) for v in level):
                # `$name` on a column that is not a data frame
                if all(v is None or _is_scalar(v) for v in level):
                    raise TypeError("$ operator is invalid for atomic vectors")
                return None  # a list column: `$` gives NULL
            parents = [v for v in level if isinstance(v, dict)]
            if not any(name in v for v in parents):
                return None
            keys.append(name)
            level = [v.get(name) for v in parents]
        return tuple(keys)

    def present(self, path: Sequence[str]) -> bool:
        return self.resolve(path) is not None

    def values(self, path: Sequence[str]) -> list[Any] | None:
        """``x$path`` for every record (``None`` where missing), or ``None`` if ``NULL``."""
        keys = self.resolve(path)
        if keys is None:
            return None
        return [_get(r, *keys) for r in self.records]

    def first(self, *paths: Sequence[str], default: Any = None, drop: bool = False) -> Any:
        """``x$p1 %||% x$p2 %||% default``; with *drop*, ``None`` when all are absent."""
        for path in paths:
            vals = self.values(path)
            if vals is not None:
                return [_scalar(v) for v in vals]
        if drop:
            return None
        return [default] * len(self.records)


def _frame(columns: dict[str, Any], n: int) -> pd.DataFrame:
    """A data frame with R's column types; ``None`` columns are dropped (R ``data.frame(x = NULL)``)."""
    out: dict[str, pd.Series] = {}
    for name, values in columns.items():
        if values is None:
            continue
        if not isinstance(values, list):
            values = [values] * n
        dtype = _DTYPES.get(name, object)
        vals = [
            None if (v is not None and not isinstance(v, list | dict) and is_missing(v)) else v
            for v in values
        ]
        if dtype == "string":
            vals = [None if v is None else (v if isinstance(v, str) else _as_chr(v)) for v in vals]
        elif dtype in ("float64", "Int64"):
            vals = [_as_num(v) for v in vals]
        elif dtype == "boolean":
            vals = [None if v is None else bool(v) for v in vals]
        try:
            out[name] = pd.Series(vals, dtype=dtype)
        except (TypeError, ValueError):
            out[name] = pd.Series(vals, dtype=object)
    return pd.DataFrame(out, index=pd.RangeIndex(n))


def _as_chr(v: Any) -> str:
    from metacheck._r import as_character

    return as_character(v) or "NA"


def _as_num(v: Any) -> Any:
    if v is None or isinstance(v, bool):
        return None if v is None else int(v)
    if isinstance(v, int | float):
        return v
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# httr2's parse_content_type() pattern (type, subtype, suffix)
_CONTENT_TYPE = (
    r"^(application|audio|font|example|image|message|model|multipart|text|video)/"
    r"((?:(?:vnd|prs|x)\.)?(?:[^+;])+)(?:\+((?:[^;])+))?(?:;((?:.)+))?$"
)


def _resp_body_json(resp: httpx.Response) -> Any:
    """``httr2::resp_body_json(resp)``: the body parsed as jsonlite parses it; raises on failure.

    The media type (in any case) must be ``application/json`` or carry a
    ``+json`` suffix (``application/vnd.api+json``); anything else raises. The body is read as
    ``resp_body_string(resp, "UTF-8")`` does, whatever charset the response
    names: up to the first NUL byte, and bytes that are not valid UTF-8 give
    ``NA``, which jsonlite refuses. The text is then parsed by
    :func:`_from_json`.
    """
    from metacheck._r import regexec

    header = resp.headers.get("content-type")
    media = None if header is None else header.split(";", 1)[0].strip()
    # media types are case-insensitive (RFC 9110): httr2's check is not, so a
    # server answering "Application/JSON" makes it raise (U152)
    m = regexec(_CONTENT_TYPE, media.lower(), perl=True) if media is not None else []
    base = f"{m[1]}/{m[2]}" if m else ""
    suffix = (m[3] or "") if m else ""
    if base != "application/json" and suffix != "json":
        shown = "NA" if media is None else media
        raise ValueError(
            f'Unexpected content type "{shown}".\n'
            '* Expecting type "application/json" or suffix "json".'
        )
    content = resp.content
    if not content:
        raise ValueError("Can't retrieve empty body.")
    try:
        text = content.split(b"\x00", 1)[0].decode("utf-8")
    except UnicodeDecodeError:  # R: iconv() gives NA, and fromJSON(NA) fails
        raise ValueError("missing value where TRUE/FALSE needed") from None
    return _from_json(text)


# yajl (jsonlite 2.0.0) reads what json.loads() refuses or reads differently:
# comments between tokens (an unterminated ``/*`` runs to the end), \v and \f
# as whitespace, an escaped NUL (ends the string), a high surrogate escape
# (combined with any following \u escape, else "?"). Strings are matched
# first so that comment markers inside them are kept.
_JSON_TOKENS = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|/\*.*?(?:\*/|\Z)|//[^\n]*|[\v\f]', re.S)
_JSON_ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|.)", re.S)
_JSON_SPECIAL = re.compile(r"\\u(?:[dD][89abAB]|0000)")
_INT_MAX = 2147483647


def _from_json(text: str) -> Any:
    """``jsonlite::fromJSON(text, simplifyVector = FALSE)``; raises what jsonlite refuses.

    As yajl does, a leading byte-order mark is dropped with a warning,
    ``NaN`` and ``Infinity`` are refused, comments are skipped, integers
    outside R's integer range become doubles and an escaped NUL ends its
    string. jsonlite keeps both values of a repeated key, of which ``$``
    finds the first: the first is the one kept here.
    """
    if text.startswith("\ufeff"):
        warnings.warn("JSON string contains (illegal) UTF8 byte-order-mark!", stacklevel=3)
        text = text[1:]
    if _JSON_SPECIAL.search(text) is None:
        try:  # plain JSON: no comments, yajl-only whitespace or odd escapes
            return _json_loads(text)
        except (ValueError, RecursionError):
            pass
    nul = False

    def token(m: re.Match[str]) -> str:
        nonlocal nul
        tok = m.group(0)
        if tok[0] != '"':
            return " "
        if "\\u" not in tok:
            return tok
        body, has_nul = _yajl_escapes(tok[1:-1])
        nul = nul or has_nul
        return f'"{body}"'

    value = _json_loads(_JSON_TOKENS.sub(token, text))
    return _cut_nul(value) if nul else value


def _json_loads(text: str) -> Any:
    import json

    def constant(name: str) -> Any:  # yajl's lexical error (the first line of it)
        if name.startswith("-"):
            raise ValueError(
                "lexical error: malformed number, a digit is required after the minus sign."
            )
        raise ValueError("lexical error: invalid char in json text.")

    def parse_int(s: str) -> int | float:
        v = int(s)
        return v if -_INT_MAX <= v <= _INT_MAX else float(s)

    def first_wins(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k not in out:
                out[k] = v
        return out

    return json.loads(
        text, parse_constant=constant, parse_int=parse_int, object_pairs_hook=first_wins
    )


def _yajl_escapes(body: str) -> tuple[str, bool]:
    """A string token's ``\\u`` escapes rewritten as yajl decodes them.

    Returns the body (still JSON-escaped) and whether it holds a NUL.
    """
    out: list[str] = []
    nul = False
    pos = 0
    skip_to = -1
    for m in _JSON_ESCAPE.finditer(body):
        if m.start() < skip_to or m.group(1) is None:
            continue
        cp = int(m.group(1), 16)
        out.append(body[pos : m.start()])
        end = m.end()
        if cp & 0xFC00 == 0xD800:
            nxt = re.match(r"\\u([0-9a-fA-F]{4})", body[end:])
            if nxt is None:
                out.append("?")
            else:  # yajl combines it with any \u escape, low surrogate or not
                low = int(nxt.group(1), 16)
                cp = ((cp & 0x3F) << 10) | ((((cp >> 6) & 0xF) + 1) << 16) | (low & 0x3FF)
                end += nxt.end()
                cp -= 0x10000
                out.append(f"\\u{0xD800 + (cp >> 10):04x}\\u{0xDC00 + (cp & 0x3FF):04x}")
        else:
            nul = nul or cp == 0
            out.append(m.group(0))
        pos = skip_to = end
    out.append(body[pos:])
    return "".join(out), nul


def _cut_nul(x: Any) -> Any:
    """Strings of parsed JSON ended at their first NUL, as R's strings are."""
    if isinstance(x, str):
        return x.split("\x00", 1)[0]
    if isinstance(x, list):
        return [_cut_nul(v) for v in x]
    if isinstance(x, dict):
        out: dict[str, Any] = {}
        for k, v in x.items():
            key = k.split("\x00", 1)[0]
            if key not in out:
                out[key] = _cut_nul(v)
        return out
    return x


def _data_of(body: Any) -> Any:
    """R ``body$data`` on a parsed JSON body (``NULL`` unless it is an object)."""
    return body.get("data") if isinstance(body, dict) else None


# ---------------------------------------------------------------------------
# authentication
# ---------------------------------------------------------------------------


def _osf_headers(req: dict[str, Any] | None = None, pat: str | None = None) -> dict[str, Any]:
    """Port of R/archive-osf-helpers.R::.osf_headers(): add OSF headers to a request.

    *req* is a request spec as used by :func:`metacheck.http.batch_query`
    (``{"method", "url", "headers", ...}``); a new spec is returned with
    ``Accept: application/vnd.api+json`` and, when a token is set (*pat*,
    default :func:`osf_pat`, left out when the OSF refuses it),
    ``Authorization: Bearer``. No ``User-Agent`` of our own is set: since
    24 December 2026 the OSF refuses (403) every request whose User-Agent
    contains ``"metacheck"``.
    Usable directly as ``batch_query(..., req_func=_osf_headers)``.
    """
    spec = dict(req or {})
    headers = dict(spec.get("headers") or {})
    # No User-Agent of our own: since 24 December 2026 the OSF refuses (403)
    # every request whose User-Agent contains "metacheck", a block the OSF
    # says starts by itself after many downloads; the HTTP client's default is sent.
    headers["Accept"] = "application/vnd.api+json"
    if pat is None:
        # the token set by osf_pat(), left out when the OSF refuses it (see api_key_status())
        from metacheck.archives.api_keys import key_use

        token = key_use("osf", osf_pat(), _osf_key_check)
    else:
        token = pat
    if token:
        headers["Authorization"] = f"Bearer {token}"
    spec["headers"] = headers
    return spec


def osf_pat(pat: str | None = None) -> str:
    """Port of R/archive-osf-helpers.R::osf_pat(): get or set the OSF personal access token.

    Without an argument, returns the token set for this session, else the
    ``OSF_PAT`` environment variable (``""`` when neither is set). With a
    string, sets it for the rest of the session. Create a token (scope
    ``osf.full_read``) at https://osf.io/settings/tokens.
    """
    from metacheck.utils import get_option, options

    if pat is None:
        value = get_option("metacheck.osf.pat")
        return value if value is not None else os.environ.get("OSF_PAT", "")
    if not isinstance(pat, str):
        raise ValueError("Set osf_pat with a single string containing your OSF token")
    options({"metacheck.osf.pat": pat})
    return pat


def _osf_key_check(key: str) -> bool | None:
    """A key the OSF refuses answers 401 even for a public preprint (the one
    :func:`_osf_pat_validate` also uses)."""
    from metacheck.archives.api_keys import key_check_request

    return key_check_request(
        "https://api.osf.io/v2/preprints/khbvy/",
        {"Authorization": f"Bearer {key}", "Accept": "application/vnd.api+json"},
    )


def _osf_pat_validate(osf_pat: str | None = None) -> bool:
    """Port of R/archive-osf-helpers.R::.osf_pat_validate(): is ``OSF_PAT`` usable?

    Fetches a public preprint anonymously and with the token; a token that is
    refused (401/403) where anonymous access works is cleared from
    ``OSF_PAT`` for this session, with a warning. Each request is tried twice
    at most, 15 seconds each: a slow OSF must not make a valid token look
    unverifiable.
    """
    from metacheck import http
    from metacheck.utils import online

    token = os.environ.get("OSF_PAT", "") if osf_pat is None else osf_pat
    if token == "":
        return False
    if not online("api.osf.io"):
        return False
    probe = "https://api.osf.io/v2/preprints/khbvy/"
    # no User-Agent of our own, as in _osf_headers()
    headers = {"Accept": "application/vnd.api+json"}

    def status(extra: dict[str, str]) -> int | None:
        try:
            # bounded, so an unresponsive OSF cannot hang the caller, but long
            # enough for a slow one (single requests of 6-15 s were seen)
            resp = http.request(
                "GET", probe, headers={**headers, **extra}, max_tries=2, timeout=15.0
            )
        except Exception:
            return None
        return None if resp is None else resp.status_code

    if status({}) != 200:
        warnings.warn(
            "The OSF_PAT could not be validated because the test file is not available; "
            "the OSF may be down.",
            stacklevel=2,
        )
        return False
    sc_auth = status({"Authorization": f"Bearer {token}"})
    from metacheck.archives.api_keys import key_problem_record, key_remember

    if sc_auth == 200:
        # remembered, so _osf_headers() does not check the key a second time
        key_remember("osf", token, True)
        return True
    if sc_auth in (401, 403):
        # remembered, so _osf_headers() leaves this token out
        key_remember("osf", token, False)
        if token == os.environ.get("OSF_PAT", ""):
            # unset PAT if invalid
            key_problem_record("osf", "rejected", source="server")
            warnings.warn(
                "The current OSF_PAT blocks access to public files. Clearing OSF_PAT for this "
                "session. Update or remove it in .Renviron.",
                stacklevel=2,
            )
            os.environ["OSF_PAT"] = ""
        else:
            # A token given directly (such as one typed in the app) is not the one in the
            # environment: clearing OSF_PAT here removed a working token for the session.
            warnings.warn(
                "This OSF token blocks access to public files, so it is not used.", stacklevel=2
            )
    return False


# ---------------------------------------------------------------------------
# lookups
# ---------------------------------------------------------------------------


def _osf_info(osf_id: Any, pb: Any = None, cache: bool = False) -> pd.DataFrame:
    """Port of R/archive-osf-helpers.R::.osf_info(): look up OSF IDs or URLs.

    One API request per valid ID (5-character GUIDs and view-only links via
    ``/guids/``, anything else via ``/files/``), in batches. Rows come back
    GUIDs first, then file IDs, then invalid inputs (``osf_type = "invalid"``).
    With *cache*, per-ID results are reused from the on-disk listing cache.
    """
    from metacheck.archives import _spinner

    with _spinner(pb) as bar:
        return _osf_info_ids(osf_id, bar, cache)


def _osf_info_ids(osf_id: Any, pb: Any, cache: bool) -> pd.DataFrame:
    """The body of :func:`_osf_info` (R: after ``pb`` is set up)."""
    from metacheck import http
    from metacheck.archives.info_cache import (
        _repo_info_cache_get,
        _repo_info_cache_put,
        _repo_info_ok,
    )
    from metacheck.archives.osf import osf_check_id
    from metacheck.utils import get_option

    ids = [osf_id] if isinstance(osf_id, str) or osf_id is None else list(osf_id)
    valid = list(osf_check_id(ids)) if ids else []

    if all(v is None for v in valid):
        return _frame({"osf_id": ids, "osf_type": "invalid"}, len(ids))

    osf_api = get_option("metacheck.osf.api")
    # a versioned GUID (abcde_v1) is a GUID too (metacheck sends it to /files/: U52)
    is_guid = [v is not None and bool(grepl(r"^[a-z0-9]{5}(_v\d+)?$", v)) for v in valid]
    is_vo = [v is not None and bool(grepl(r"/?\?\s*view_only=", v)) for v in valid]
    guid_ids = [v for v, g, o in zip(valid, is_guid, is_vo, strict=True) if g or o]
    wb_ids = [
        v
        for v, g, o in zip(valid, is_guid, is_vo, strict=True)
        if not g and not o and v is not None
    ]
    # The contributors come in the same answer (embed=bibliographic_contributors): they tell
    # a paper's own project from one it reuses, at no extra request.
    guid_urls = [
        f"{osf_api}/guids/{g}{'&' if '?' in g else '?'}embed=bibliographic_contributors"
        for g in guid_ids
    ]
    all_urls = guid_urls + [f"{osf_api}/files/{w}" for w in wb_ids]
    all_ids = guid_ids + wb_ids

    results: list[pd.DataFrame | None] = [None] * len(all_ids)
    need_fetch = [True] * len(all_ids)
    if cache is True:
        for i, ident in enumerate(all_ids):
            hit = _repo_info_cache_get("osf", ident)
            # a project, registration or preprint stored before its contributors or licence number
            # were read is asked for again; so is a refusal (401/403, "private"), which is not kept
            # any more
            if isinstance(hit, pd.DataFrame):
                kinds = set(hit["osf_type"].dropna()) if "osf_type" in hit else set()
                if (
                    kinds & {"nodes", "registrations", "preprints"}
                    and ("contributors" not in hit or "license_id" not in hit)
                ) or "private" in kinds:
                    hit = None
            if hit is not None:
                results[i] = hit
                need_fetch[i] = False

    # Reuse HTTP 200 GUID responses already fetched by prereg_check (_osf_lookup())
    # or an earlier call in this session, cutting OSF API quota burn in half.
    import contextlib

    from metacheck.archives.osf import (
        _OSF_GUID_INFO_CACHE,
        _OSF_GUID_INFO_LOCK,
        _osf_fetch_guid_combined,
        _osf_guid_cache_key,
    )

    use_osf_cache = get_option("metacheck.osf.cache", True) is True
    seeded_idx: list[int] = []
    if use_osf_cache:
        for i in range(len(all_ids)):
            if not need_fetch[i]:
                continue
            gkey = _osf_guid_cache_key(all_ids[i])
            with _OSF_GUID_INFO_LOCK:
                cached_resp = _OSF_GUID_INFO_CACHE.get(gkey)
            if cached_resp is not None:
                with contextlib.suppress(Exception):
                    results[i] = _osf_parse_response(cached_resp, pb=pb, osf_id=all_ids[i])
                    need_fetch[i] = False
                    seeded_idx.append(i)

    # If a real HTTP transport is active and prereg_check may run concurrently in the
    # DAG on the same GUIDs, fetch uncached 5-char GUIDs through the shared combined
    # resolver so prereg_check and repo_check coalesce in-flight into ONE OSF fetch.
    fetch_idx = [i for i, need in enumerate(need_fetch) if need]
    if fetch_idx and use_osf_cache and http._is_real_transport(str(osf_api)):
        guid_set = set(guid_ids)
        guid_fetch = [i for i in fetch_idx if all_ids[i] in guid_set]
        if guid_fetch:
            from metacheck.archives._parallel import map_ordered

            def _resolve_one(idx: int) -> tuple[int, Any]:
                ident = all_ids[idx]
                vo = (
                    re.sub(r"^.*view_only=([^&/]*).*$", r"\1", ident, flags=re.S)
                    if "view_only=" in ident
                    else ""
                )
                bare = re.sub(r"[?/].*$", "", ident, flags=re.S)
                resp, _ = _osf_fetch_guid_combined(bare, vo)
                return idx, resp

            resolved = map_ordered(_resolve_one, guid_fetch, workers=min(4, len(guid_fetch)))
            for idx, resp in resolved:
                if resp is not None:
                    with contextlib.suppress(Exception):
                        results[idx] = _osf_parse_response(resp, pb=pb, osf_id=all_ids[idx])
                        need_fetch[idx] = False
                        seeded_idx.append(idx)

    fetch_idx = [i for i, need in enumerate(need_fetch) if need]
    if fetch_idx:
        resps = http.batch_query(
            [all_urls[i] for i in fetch_idx],
            msg="OSF Info",
            req_func=_osf_headers,
            throttle_capacity=5,
            throttle_fill_time_s=1,
        )
        # An OSF item without contributors (a single file) cannot have them added: the OSF
        # refuses the whole request (HTTP 400, "not embeddable"), and every link to a file was
        # reported as not found (metacheck #672). Such an item is asked for again without
        # them, one extra request for each.
        refused = [k for k, r in enumerate(resps) if _osf_embed_refused(r)]
        if refused:
            again = http.batch_query(
                [
                    re.sub(r"[?&]embed=bibliographic_contributors$", "", all_urls[fetch_idx[k]])
                    for k in refused
                ],
                msg="OSF Info",
                req_func=_osf_headers,
                throttle_capacity=5,
                throttle_fill_time_s=1,
            )
            for k, r in zip(refused, again, strict=True):
                resps[k] = r
        for i, resp in zip(fetch_idx, resps, strict=True):
            ident = all_ids[i]
            if use_osf_cache and resp is not None and getattr(resp, "status_code", None) == 200:
                with _OSF_GUID_INFO_LOCK:
                    _OSF_GUID_INFO_CACHE[_osf_guid_cache_key(ident)] = resp
            try:
                results[i] = _osf_parse_response(resp, pb=pb, osf_id=ident)
            except Exception:
                results[i] = _frame({"osf_id": [ident], "osf_type": "error"}, 1)

    # a record with more contributors than the OSF named in its answer gets the full list, also
    # one kept in the cache (metacheck #682)
    completed = _osf_complete_contributors(list(results))
    changed = [i for i in range(len(results)) if completed[i] is not results[i]]
    results = completed

    # A refusal (401/403, read as "private") is not kept: the OSF also refuses public projects for
    # a while, and a kept refusal made a paper's own project look empty in every later run.
    if cache is True:
        for i in sorted(set(fetch_idx) | set(seeded_idx) | set(changed)):
            r_i = results[i]
            if _repo_info_ok(r_i) and not (
                r_i is not None and "osf_type" in r_i and (r_i["osf_type"] == "private").any()
            ):
                _repo_info_cache_put("osf", all_ids[i], r_i)

    info_table = bind_rows(results)
    if len(info_table) != len(all_ids):
        # R: `info_table$osf_id <- all_ids`
        n = len(all_ids)
        raise ValueError(
            f"replacement has {n} row{'' if n == 1 else 's'}, data has {len(info_table)}"
        )
    info_table = info_table.copy()
    info_table["osf_id"] = pd.Series(all_ids, dtype="string")

    invalid = [o for o, v in zip(ids, valid, strict=True) if v is None]
    if invalid:
        info_table = bind_rows(
            [info_table, _frame({"osf_id": invalid, "osf_type": "invalid"}, len(invalid))]
        )
    return info_table


def _osf_errors(resp: Any) -> list[Any] | None:
    """Port of ``R/archive-osf-helpers.R::.osf_errors()``: the errors in an OSF API answer that
    is not a success (the body's ``errors``, each with a ``detail`` and a ``source``), or ``None``
    when the body has none or cannot be read."""
    if resp is None or not hasattr(resp, "status_code"):
        return None
    try:
        body = _resp_body_json(resp)
    except Exception:
        return None
    errors = body.get("errors") if isinstance(body, dict) else None
    return errors if isinstance(errors, list) else None


def _osf_error_detail(resp: Any) -> str:
    """Port of ``R/archive-osf-helpers.R::.osf_error_detail()``: the OSF's own reason in an
    answer that is not a success, as one text, or ``""``."""
    out: list[str] = []
    for e in _osf_errors(resp) or []:
        d = e.get("detail") if isinstance(e, dict) else None
        text = (
            d
            if isinstance(d, str)
            else (d[0] if isinstance(d, list) and d and isinstance(d[0], str) else "")
        )
        if text and text not in out:
            out.append(text)
    return "; ".join(out)


def _osf_embed_refused(resp: Any) -> bool:
    """Port of ``R/archive-osf-helpers.R::.osf_embed_refused()``: whether the OSF refused a
    request because of its ``embed`` parameter (HTTP 400 with an error whose source is
    ``embed``): an item without contributors, such as a single file, cannot have them added
    (metacheck #672)."""
    if resp is None or not hasattr(resp, "status_code") or resp.status_code != 400:
        return False
    for e in _osf_errors(resp) or []:
        src = e.get("source") if isinstance(e, dict) else None
        if isinstance(src, dict) and src.get("parameter") == "embed":
            return True
    return False


# The reason given for an item whose request the OSF blocked (_osf_blocked());
# "did not answer", as for a server error, so that it is read as worth trying
# again later
_OSF_BLOCKED_REASON = (
    "the OSF API did not answer: it blocked the request (HTTP 403, without the reason it gives "
    "for a private item), as it does after many requests; try again later"
)


def _osf_blocked(resp: Any) -> bool:
    """Port of ``R/archive-osf-helpers.R::.osf_blocked()``: whether an OSF refusal (HTTP 401 or
    403) is a block of the request, not the OSF API's answer about the item.

    The API answers a private, embargoed or withdrawn item, and a refused token, with its list of
    errors (``{"errors": [{"detail": ...}]}``). When the OSF blocks a client, as it did from
    24 December 2026 for every request whose User-Agent contained ``"metacheck"`` after many
    downloads, it answers ``{"code": "403", "message": "Forbidden", "RequestId": ...}``, without
    that list (both checked 2026-12-25). Such a refusal says nothing about the item: it was
    reported as ``"private"``, also for public projects (PsyArXiv pzmer_v1, osf.io/us4mb).
    """
    if resp is None or isinstance(resp, BaseException):
        return False
    sc = getattr(resp, "status_code", None)
    if sc not in (401, 403):
        return False
    try:
        body = _resp_body_json(resp)
    except Exception:
        return False
    # an empty or unreadable answer is not taken for a block: only the answer seen is
    return isinstance(body, dict) and body.get("code") is not None and body.get("errors") is None


def _osf_parse_response(
    resp: httpx.Response | list[Any] | dict[str, Any] | None,
    pb: Any = None,  # noqa: ARG001 - R signature (progress bar)
    osf_id: str | None = None,
) -> pd.DataFrame | None:
    """Port of R/archive-osf-helpers.R::.osf_parse_response(): API data -> a table.

    *resp* is an HTTP response, or already-fetched records (a listing from
    :func:`~metacheck.archives.osf.osf_get_all_pages`). Error statuses give a
    one-row table typed ``private`` (401/403), ``too many requests`` (429),
    ``unfound`` (others, with a warning), each with the reason in ``error`` (a
    server error is typed ``error``). An empty listing gives ``None``.
    """
    ident = osf_id
    single = False
    if isinstance(resp, list) and getattr(resp, "osf_error", None) is None:
        # R: a listing arrives as a (possibly empty) data frame
        all_data: Any = resp
        if len(all_data) == 0:
            return None
    elif isinstance(resp, list | dict):
        # R: a single resource (a named list) or a failed listing (an empty
        # list() carrying osf_error) is not a data frame, so it is treated as
        # an httr2 response and httr2::resp_status() rejects it
        what = "an empty list" if len(resp) == 0 else "a list"
        raise TypeError(f"`resp` must be an HTTP response object, not {what}.")
    else:
        if resp is None or not hasattr(resp, "status_code"):
            raise TypeError("`resp` must be an HTTP response object")
        sc = resp.status_code
        if sc == 200:
            content = _resp_body_json(resp)
            all_data = content.get("data") if isinstance(content, dict) else None
            single = isinstance(all_data, dict)
        elif sc in (401, 403) and _osf_blocked(resp):
            who = "An OSF resource" if ident is None else ident
            warnings.warn(f"{who}: {_OSF_BLOCKED_REASON}", stacklevel=2)
            return _frame(
                {"osf_id": [ident], "osf_type": "error", "error": _OSF_BLOCKED_REASON},
                1,
            )
        elif sc in (401, 403):
            return _frame({"osf_id": [ident], "osf_type": "private", "public": False}, 1)
        elif sc == 400:
            # The OSF refused the request itself, which says nothing about whether the item
            # exists: it was reported as "not found" (metacheck #672)
            detail = _osf_error_detail(resp)
            what = "An OSF resource" if ident is None else ident
            tail = f": {detail}" if detail else ""
            warnings.warn(f"{what}: the OSF refused the request (HTTP 400){tail}", stacklevel=2)
            return _frame(
                {
                    "osf_id": [ident],
                    "osf_type": "error",
                    "error": f"the OSF refused the request (HTTP 400){tail}",
                },
                1,
            )
        elif sc == 429:
            # The OSF sends no time at which its limit ends (100 requests per hour without
            # a key, 10,000 per day with one), so an hour is assumed. `error` marks the row
            # as a failed lookup, so repo_check reports it and the listing cache does not
            # keep it (_repo_info_ok, #501).
            from metacheck.archives.api_keys import key_limit_reached

            limit = key_limit_reached("osf")
            warnings.warn(limit, stacklevel=2)
            return _frame({"osf_id": [ident], "osf_type": "too many requests", "error": limit}, 1)
        elif sc >= 500:
            # The OSF API is down or overloaded: that says nothing about whether the project
            # exists, so it is not reported as "could not be found" (#501).
            who = "An OSF resource" if ident is None else ident
            warnings.warn(
                f"{who}: the OSF API did not answer (HTTP {sc}); the OSF may be down. "
                "Try again later.",
                stacklevel=2,
            )
            return _frame(
                {
                    "osf_id": [ident],
                    "osf_type": "error",
                    "error": f"the OSF API did not answer (HTTP {sc})",
                },
                1,
            )
        else:
            who = "An OSF resource" if ident is None else ident
            if sc == 410:
                msg = (
                    f"{who} has been deleted or withdrawn from the OSF (HTTP 410), so its "
                    "files cannot be downloaded."
                )
            else:
                see = "" if ident is None else f" and that you can see it at https://osf.io/{ident}"
                msg = (
                    f"{who} could not be found on the OSF (HTTP {sc}). Check the ID is spelled "
                    f"correctly{see}. A private project needs an OSF token; see ?osf_pat"
                )
            warnings.warn(msg, stacklevel=2)
            reason = (
                "deleted or withdrawn from the OSF (HTTP 410)"
                if sc == 410
                else f"not found on the OSF (HTTP {sc})"
            )
            return _frame({"osf_id": [ident], "osf_type": "unfound", "error": reason}, 1)

    records = [all_data] if single else _records(all_data)
    if not records:
        return pd.DataFrame()

    builders = {
        "nodes": _osf_node_data,
        "files": _osf_file_data,
        "preprints": _osf_preprint_data,
        "registrations": _osf_reg_data,
        "users": _osf_user_data,
    }
    # R: lapply(seq_along(all_data$id), ...) -- no `id` at all means no rows
    if not any(r.get("id") is not None if single else "id" in r for r in records):
        return pd.DataFrame()
    type_column = single or any("type" in r for r in records)

    frames: list[pd.DataFrame] = []
    i = 0
    while i < len(records):
        otype = records[i].get("type")
        if otype is None:
            # R: `if (osf_type == "nodes")` with NULL (no type) or NA (a listing
            # where other records have one)
            raise TypeError(
                "missing value where TRUE/FALSE needed"
                if type_column and not single
                else "argument is of length zero"
            )
        j = i + 1
        while j < len(records) and records[j].get("type") == otype:
            j += 1
        run = records[i:j]
        build = builders.get(otype) if isinstance(otype, str) else None
        if build is None:
            for rec in run:
                # the record's own id (metacheck uses the osf_id argument, NA for
                # a listing: U52)
                rid = rec.get("id")
                rid = ident if not isinstance(rid, str) else rid
                warnings.warn(
                    f"{'NA' if rid is None else rid} has unknown type: {otype}", stacklevel=2
                )
                frames.append(_frame({"osf_id": [rid], "osf_type": "unknown"}, 1))
        else:
            data: Any = run[0] if single else run
            if build is _osf_file_data:
                frames.append(_osf_file_data(data, _context=records))
            else:
                frames.append(build(data, _context=records))
        i = j
    return bind_rows(frames)


# ---------------------------------------------------------------------------
# listing a component tree in few requests
# ---------------------------------------------------------------------------


def _side_listing(url: str) -> Any:
    """``osf_get_all_pages(url)`` for a shortcut that falls back when it fails.

    The result never marks the surrounding :func:`~metacheck.archives.osf.osf_info`
    listing as incomplete (a failed shortcut is not a failed listing: the old
    route lists the same items); ``None`` when the request raises.
    """
    from metacheck.archives.osf import _LISTING_COMPLETE, osf_get_all_pages

    token = _LISTING_COMPLETE.set(None)
    try:
        return osf_get_all_pages(url)
    except Exception:
        return None
    finally:
        _LISTING_COMPLETE.reset(token)


def _osf_tree(
    osf_id: str, osf_type: Any, root: Any, listings: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """The components below an OSF node and every node's storage providers, in few requests.

    Port of R/archive-osf-helpers.R::.osf_tree(). Walking the tree node by node
    costs two requests per component (its ``/children/`` and its ``/files/``);
    ``/<osf_type>/?filter[root]=<root>&embed=files`` lists every component of the
    project *root*, at every depth, 100 per page, each with its storage providers
    embedded. Only *osf_id* and the nodes below it (followed through each node's
    parent) are kept. This listing leaves out a private component that the
    token's owner can see without being a contributor to it, which is not part
    of what a paper shares with its readers.

    An embedded provider list holds only its first page (10 providers): a node
    with more, or whose embed failed, has its ``/files/`` link returned in
    ``missing``, to be listed the old way. *listings* keeps the listing of each
    project for the caller's next node in the same project.

    Returns ``{"nodes": parsed components below osf_id (or None), "providers":
    parsed provider rows of osf_id and those components (or None), "missing":
    files links}``, or ``None`` when the tree cannot be listed like this
    (request failed, listing incomplete, *osf_id* not in it): the caller then
    walks it node by node.
    """
    from metacheck.archives.osf import _api

    if osf_type not in ("nodes", "registrations") or not isinstance(root, str) or not root:
        return None
    if "view_only" in osf_id:
        return None  # a view-only link's token would not reach the listing
    url = f"{_api()}/{osf_type}/?filter[root]={root}&embed=files"
    if listings is not None and url in listings:
        records = listings[url]
    else:
        records = _side_listing(url)
        if listings is not None:
            listings[url] = records
    if (
        not isinstance(records, list)
        or getattr(records, "osf_error", None) is not None
        or getattr(records, "osf_incomplete", None)
        or not records
    ):
        return None
    records = _records(records)
    if not any(r.get("id") == osf_id for r in records):
        return None

    # osf_id and everything below it
    parent = {
        r["id"]: _get(r, "relationships", "parent", "data", "id")
        for r in records
        if isinstance(r.get("id"), str)
    }
    keep = {osf_id}
    frontier = {osf_id}
    while frontier:
        frontier = {i for i, p in parent.items() if p in frontier and i not in keep}
        keep |= frontier
    sub = [r for r in records if r.get("id") in keep]
    below = [r for r in sub if r.get("id") != osf_id]

    providers: list[dict[str, Any]] = []
    missing: list[str] = []
    for rec in sub:
        emb = _get(rec, "embeds", "files")
        data = _get(emb, "data")
        total = _get(emb, "links", "meta", "total")
        if isinstance(data, list) and data and (not isinstance(total, int) or len(data) >= total):
            providers.extend(d for d in data if isinstance(d, dict))
        else:
            # no embed, an embed error, or more providers than its first page held
            link = _get(rec, "relationships", "files", "links", "related", "href")
            if isinstance(link, str):
                missing.append(link)
    return {
        "nodes": _osf_parse_response(below) if below else None,
        "providers": _osf_parse_response(providers) if providers else None,
        "missing": missing,
    }


#: an OSF node's files link for its GitHub add-on's top folder
_GITHUB_FILES_LINK = re.compile(r"/nodes/([a-z0-9]+)/files/github/?$")


def _osf_github_files(node: str) -> pd.DataFrame | None:
    """A GitHub repository linked to an OSF node, listed through GitHub itself.

    Port of R/archive-osf-helpers.R::.osf_github_files(). Through the OSF, a
    linked repository is listed one folder per (slow) proxied request, without
    file sizes; :func:`~metacheck.archives.github.github_tree_files` lists it in
    two requests, with sizes. The node's ``/addons/github/`` settings name the
    repository (``owner/repo:``). The rows are shaped like
    :func:`_osf_file_data`'s, folders first, with download links on
    raw.githubusercontent.com; each ``osf_id`` is a made-up
    ``<node>-github-<n>`` (only the OSF's proxy assigns real ones), unique and
    safe as a file name.

    ``None`` whenever this route cannot be used (no GitHub settings, a branch
    other than the default, a repository GitHub does not list, such as a
    private one the OSF shows through its owner's account): the caller then
    lists it through the OSF.
    """
    from metacheck.archives.github import github_tree_files
    from metacheck.archives.osf import _api
    from metacheck.fileinfo.category import filetype

    addon = _side_listing(f"{_api()}/nodes/{node}/addons/github/")
    folder_id = _get(addon, "attributes", "folder_id") if isinstance(addon, dict) else None
    if not isinstance(folder_id, str) or not folder_id:
        return None
    repo, _, branch = folder_id.partition(":")
    if branch or not re.fullmatch(r"[^/\s]+/[^/\s]+", repo):
        return None
    try:
        gh = github_tree_files(repo)
    except Exception:
        return None
    files = gh.get("files")
    if (
        gh.get("gated")
        or not isinstance(files, pd.DataFrame)
        or len(files) == 0
        or not {"name", "path", "download_url", "size"} <= set(files.columns)
    ):
        return None

    names = [str(n) for n in files["name"].tolist()]
    paths = [str(p) for p in files["path"].tolist()]
    dirs: list[str] = []
    for p in paths:
        parts = p.split("/")
        dirs.extend("/".join(parts[:k]) for k in range(1, len(parts)))
    dirs = list(dict.fromkeys(dirs))

    def rows(kind: str, ids: list[str], names: list[str], paths: list[str], **cols: Any) -> Any:
        n = len(ids)
        na = [None] * n
        return _frame(
            {
                "osf_id": ids,
                "name": names,
                "description": na,
                "provider": "github",
                "osf_type": "files",
                "kind": kind,
                "filetype": cols.get("filetype", na),
                "public": na,
                "category": na,
                "size": cols.get("size", na),
                "downloads": na,
                "path": paths,
                "self": na,
                "files": na,
                "download_url": cols.get("download_url", na),
                "parent": node,
                "project": node,
            },
            n,
        )

    folders = rows(
        "folder",
        [f"{node}-github-dir-{k}" for k in range(1, len(dirs) + 1)],
        [d.rpartition("/")[2] for d in dirs],
        [f"/{d}/" for d in dirs],
    )
    file_rows = rows(
        "file",
        [f"{node}-github-{k}" for k in range(1, len(paths) + 1)],
        names,
        [f"/{p}" for p in paths],
        filetype=filetype(names).tolist(),
        size=files["size"].tolist(),
        download_url=files["download_url"].tolist(),
    )
    return bind_rows([folders, file_rows])


# ---------------------------------------------------------------------------
# structuring API data
# ---------------------------------------------------------------------------


def _osf_contributors(
    recs: list[dict[str, Any]],
) -> tuple[list[str | None], list[str | None], list[str | None], list[int | None]]:
    """Port of ``.osf_contributors()``: each record's contributors, ORCID iDs, family names and count.

    The bibliographic contributors OSF lists in a node's, registration's or preprint's
    citation, as ``"Name; Name"`` and ``"id; id"``. ``.osf_info()`` asks for them in the
    request it makes anyway (``?embed=bibliographic_contributors``); they tell a paper's
    own project from one it reuses. ``None`` (``NA``) where the answer holds none (a
    listing of child nodes, or an answer from before they were asked for). Also their family
    names, as ``"Family; Family"``, which the OSF keeps apart from their given names (a
    contributor without one gets the family part of the full name), and how many contributors
    there are in all: the OSF names only the first 10 in this answer (metacheck 0.4.4.25, #682).
    """
    from metacheck.archives.ownership import _own_person_family
    from metacheck.utils import _meta_orcids

    names: list[str | None] = []
    orcids: list[str | None] = []
    families: list[str | None] = []
    totals: list[int | None] = []
    for rec in recs:
        users = _get(rec, "embeds", "bibliographic_contributors", "data")
        if not isinstance(users, list) or not users:
            names.append(None)
            orcids.append(None)
            families.append(None)
            totals.append(None)
            continue
        nm: list[str] = []
        fm: list[str | None] = []
        orc: list[str] = []
        for u in users:
            att = _get(u, "embeds", "users", "data", "attributes")
            if not isinstance(att, dict):
                continue
            full = att.get("full_name")
            if isinstance(full, str) and full:
                nm.append(full)
                fam = att.get("family_name")
                fm.append(fam if isinstance(fam, str) else None)
            social = att.get("social")
            o = social.get("orcid") if isinstance(social, dict) else None
            if o is not None:
                orc.append(o if isinstance(o, str) else str(o))
        # a contributor without a family name of its own: the family part of the full name
        fam_out: list[str] = []
        for q, f in zip(nm, fm, strict=True):
            if f is None or not f.strip():
                f = " ".join(_own_person_family(q))
            f = f.strip()
            if f:
                fam_out.append(f)
        names.append("; ".join(dict.fromkeys(nm)) if nm else None)
        orcids.append(_meta_orcids(orc))
        families.append("; ".join(dict.fromkeys(fam_out)) if fam_out else None)
        total = _get(rec, "embeds", "bibliographic_contributors", "links", "meta", "total")
        if isinstance(total, list):
            total = total[0] if total else None
        try:
            totals.append(int(total) if total is not None and not isinstance(total, bool) else None)
        except (TypeError, ValueError):
            totals.append(None)
    return names, orcids, families, totals


def _osf_complete_contributors(rows: list[Any]) -> list[Any]:
    """Port of ``.osf_complete_contributors()``: the full list of contributors of a cut-short record.

    The OSF names only the first 10 contributors of a project, registration or preprint in its
    answer (metacheck #682). A record with more gets the full list, one request each (up to 100
    names): cut short, the list could not show that a project the paper reuses was made by others
    (osf.io/xv5rp: 10 of 11 named). A record stored before the count was kept, naming exactly 10,
    is completed the same way. *rows* is a list of parsed records (one-row data frames, as
    :func:`_osf_info`'s batch builds them); a failed request leaves a record as it was.
    """
    from metacheck.archives import osf as _osf
    from metacheck.utils import get_option

    kinds = {"nodes", "registrations", "preprints"}
    idx: list[int] = []
    for i, r in enumerate(rows):
        if (
            not isinstance(r, pd.DataFrame)
            or len(r) != 1
            or "osf_type" not in r
            or r["osf_type"].iloc[0] not in kinds
            or "contributors" not in r
            or is_missing(r["contributors"].iloc[0])
        ):
            continue
        n_named = len(str(r["contributors"].iloc[0]).split(";"))
        n_all = None
        if "n_contributors" in r and not is_missing(r["n_contributors"].iloc[0]):
            n_all = int(r["n_contributors"].iloc[0])
        if (n_named == 10) if n_all is None else (n_named < n_all):
            idx.append(i)
    if not idx:
        return rows
    osf_api = get_option("metacheck.osf.api")
    urls = [
        f"{osf_api}/{rows[i]['osf_type'].iloc[0]}/{rows[i]['osf_id'].iloc[0]}"
        "/bibliographic_contributors/?page[size]=100"
        for i in idx
    ]
    pages = _osf._osf_get_pages_parallel(urls)
    out = list(rows)
    for k, i in enumerate(idx):
        p = pages[k]
        if not isinstance(p, dict) or not p.get("data"):
            continue
        cb = _osf_contributors(
            [
                {
                    "embeds": {
                        "bibliographic_contributors": {"data": p["data"], "links": p.get("links")}
                    }
                }
            ]
        )
        if cb[0][0] is None:
            continue
        r = rows[i].copy()
        r["contributors"] = pd.Series([cb[0][0]], dtype="string", index=r.index)
        r["contributor_orcids"] = pd.Series([cb[1][0]], dtype="string", index=r.index)
        r["contributor_families"] = pd.Series([cb[2][0]], dtype="string", index=r.index)
        if cb[3][0] is not None:
            r["n_contributors"] = pd.Series([cb[3][0]], dtype="Int64", index=r.index)
        out[i] = r
    return out


def _osf_complete_table(tbl: Any) -> Any:
    """Port of ``.osf_complete_table()``: :func:`_osf_complete_contributors` for a whole listing.

    ``osf_info()``'s table (one row per project, component and file), as it keeps it in the lasting
    cache: the rows of projects, registrations and preprints whose list of contributors was cut
    short get the full list.
    """
    if (
        not isinstance(tbl, pd.DataFrame)
        or len(tbl) == 0
        or "osf_type" not in tbl
        or "contributors" not in tbl
    ):
        return tbl
    pos = [
        k
        for k, t in enumerate(tbl["osf_type"].tolist())
        if t in ("nodes", "registrations", "preprints")
    ]
    if not pos:
        return tbl
    rows = [tbl.iloc[[k]] for k in pos]
    done = _osf_complete_contributors(rows)
    changed = [j for j in range(len(rows)) if done[j] is not rows[j]]
    if not changed:
        return tbl
    tbl = tbl.copy()
    for col, dtype in (
        ("contributor_orcids", "string"),
        ("contributor_families", "string"),
        ("n_contributors", "Int64"),
    ):
        if col not in tbl:
            tbl[col] = pd.Series([pd.NA] * len(tbl), dtype=dtype, index=tbl.index)
    for j in changed:
        for col in ("contributors", "contributor_orcids", "contributor_families", "n_contributors"):
            if col in done[j]:
                tbl.iloc[pos[j], tbl.columns.get_loc(col)] = done[j][col].iloc[0]
    return tbl


def _osf_node_data(data: Any, _context: list[dict[str, Any]] | None = None) -> pd.DataFrame:
    """Port of R/archive-osf-helpers.R::.osf_node_data(): node records -> a table."""
    from metacheck.archives.osf_metadata import _osf_license_id

    recs = _records(data)
    if not recs:
        return pd.DataFrame()
    c = _Cols(recs, _context, listing=not isinstance(data, dict))
    cb = _osf_contributors(recs)
    return _frame(
        {
            "osf_id": c.first(("id",)),
            "name": c.first(("attributes", "title")),
            "description": c.first(("attributes", "description")),
            "osf_type": c.first(("type",)),
            "public": c.first(("attributes", "public")),
            "category": c.first(("attributes", "category")),
            "registration": c.first(("attributes", "registration")),
            "preprint": c.first(("attributes", "preprint")),
            "self": c.first(("links", "self")),
            "children": c.first(("relationships", "children", "links", "related", "href")),
            "files": c.first(("relationships", "files", "links", "related", "href")),
            "parent": c.first(("relationships", "parent", "data", "id")),
            "project": c.first(("relationships", "root", "data", "id")),
            # in the same response; repo_check keeps them, to tell a paper's own
            # project from an older one it reuses
            "date_created": c.first(("attributes", "date_created")),
            "date_modified": c.first(("attributes", "date_modified")),
            "contributors": cb[0],
            "contributor_orcids": cb[1],
            "contributor_families": cb[2],
            "n_contributors": cb[3],
            # the licence's number (_osf_license_id()), which repo_check names
            "license_id": [_osf_license_id(r) for r in recs],
        },
        len(recs),
    )


def _osf_file_data(
    data: Any,
    _context: list[dict[str, Any]] | None = None,
) -> pd.DataFrame:
    """Port of R/archive-osf-helpers.R::.osf_file_data(): file/folder records -> a table.

    Guesses ``filetype`` from each file's extension, names unnamed folders
    after their provider, and gives provider root folders their root-folder
    ID. (Called on several records at once, metacheck names *every* unnamed
    row after its provider once any folder is present: U52.)
    """
    recs = _records(data)
    if not recs:
        return pd.DataFrame()
    c = _Cols(recs, _context, listing=not isinstance(data, dict))
    n = len(recs)
    cols: dict[str, Any] = {
        "osf_id": c.first(("id",)),
        "name": c.first(("attributes", "name")),
        "description": c.first(("attributes", "description")),
        "provider": c.first(("attributes", "provider")),
        "osf_type": c.first(("type",)),
        "kind": c.first(("attributes", "kind")),
        "filetype": [None] * n,
        "public": c.first(("attributes", "public")),
        "category": c.first(("attributes", "category")),
        "size": c.first(("attributes", "size")),
        "downloads": c.first(("attributes", "extra", "downloads")),
        "path": c.first(("attributes", "materialized_path"), ("attributes", "path")),
        "self": c.first(("links", "self")),
        "files": c.first(("relationships", "files", "links", "related", "href")),
        "download_url": c.first(("links", "download")),
        "parent": c.first(
            ("relationships", "parent_folder", "data", "id"),
            ("relationships", "target", "data", "id"),
        ),
        "project": c.first(
            ("relationships", "target", "data", "id"), ("relationships", "root", "data", "id")
        ),
    }
    kind = cols["kind"]
    is_file = [k == "file" for k in kind]
    if any(is_file):
        from metacheck.fileinfo.category import filetype

        names = [nm for nm, f in zip(cols["name"], is_file, strict=True) if f]
        types = list(filetype(names))
        it = iter(types)
        cols["filetype"] = [next(it) if f else None for f in is_file]

    # each OSF Storage file's own file server, so a later read of it skips the request to osf.io
    # that only redirects there; its address ends in the file's own path ("/<id>")
    from metacheck.archives.download import _osf_file_server_remember

    own = []
    for i, rec in enumerate(recs):
        server = _get(rec, "links", "upload")
        att_path = _get(rec, "attributes", "path")
        if (
            kind[i] == "file"
            and cols["provider"][i] == "osfstorage"
            and isinstance(server, str)
            and isinstance(att_path, str)
            and server.endswith(att_path)
        ):
            own.append(i)
    if own:
        _osf_file_server_remember(
            [cols["download_url"][i] for i in own], [_get(recs[i], "links", "upload") for i in own]
        )

    folders = [i for i, k in enumerate(kind) if k == "folder"]
    if folders:
        name = list(cols["name"])
        provider = cols["provider"]
        for i in folders:
            if name[i] is None:
                name[i] = provider[i]
        cols["name"] = name
        root_ids = c.values(("relationships", "root_folder", "data", "id"))
        if root_ids is not None:
            osf_ids = list(cols["osf_id"])
            for i in folders:
                if root_ids[i] is not None:
                    osf_ids[i] = root_ids[i]
            cols["osf_id"] = osf_ids
    return _frame(cols, n)


def _osf_preprint_data(data: Any, _context: list[dict[str, Any]] | None = None) -> pd.DataFrame:
    """Port of R/archive-osf-helpers.R::.osf_preprint_data(): preprint records -> a table."""
    from metacheck.archives.osf_metadata import _osf_license_id

    recs = _records(data)
    if not recs:
        return pd.DataFrame()
    c = _Cols(recs, _context, listing=not isinstance(data, dict))
    cb = _osf_contributors(recs)
    return _frame(
        {
            "osf_id": c.first(("id",)),
            "name": c.first(("attributes", "title"), drop=True),
            "description": c.first(("attributes", "description")),
            "osf_type": c.first(("type",)),
            "provider": c.first(("relationships", "provider", "data", "id"), drop=True),
            "public": c.first(("attributes", "public")),
            "doi": c.first(("attributes", "doi")),
            "version": c.first(("attributes", "version")),
            "is_published": c.first(("attributes", "is_published")),
            "date_created": c.first(("attributes", "date_created")),
            "date_modified": c.first(("attributes", "date_modified")),
            "self": c.first(("links", "self")),
            "parent": c.first(("relationships", "node", "data", "id")),
            "project": c.first(("relationships", "root", "data", "id")),
            "primary_file": c.first(("relationships", "primary_file", "links", "related", "href")),
            "contributors": cb[0],
            "contributor_orcids": cb[1],
            "contributor_families": cb[2],
            "n_contributors": cb[3],
            # the licence's number (_osf_license_id()), which repo_check names
            "license_id": [_osf_license_id(r) for r in recs],
        },
        len(recs),
    )


def _osf_reg_data(data: Any, _context: list[dict[str, Any]] | None = None) -> pd.DataFrame:
    """Port of R/archive-osf-helpers.R::.osf_reg_data(): registration records -> a table."""
    from metacheck.archives.osf_metadata import _osf_license_id

    recs = _records(data)
    if not recs:
        return pd.DataFrame()
    c = _Cols(recs, _context, listing=not isinstance(data, dict))
    cb = _osf_contributors(recs)
    return _frame(
        {
            "osf_id": c.first(("id",)),
            "name": c.first(("attributes", "title")),
            "osf_type": c.first(("type",)),
            "category": "registration",
            # the registration's template ("OSF Preregistration", "Open-Ended
            # Registration", ...), which tells a preregistration from a frozen copy of
            # files (metacheck #747)
            "template": c.first(("attributes", "registration_supplement")),
            "registration": c.first(("attributes", "registration")),
            "preprint": c.first(("attributes", "preprint")),
            "self": c.first(("links", "self")),
            "children": c.first(("relationships", "children", "links", "related", "href")),
            "files": c.first(("relationships", "files", "links", "related", "href")),
            "parent": c.first(("relationships", "registered_from", "data", "id")),
            "project": c.first(("relationships", "root", "data", "id")),
            "description": c.first(("attributes", "description")),
            "date_created": c.first(("attributes", "date_created")),
            "date_registered": c.first(("attributes", "date_registered")),
            "contributors": cb[0],
            "contributor_orcids": cb[1],
            "contributor_families": cb[2],
            "n_contributors": cb[3],
            # the licence's number (_osf_license_id()), which repo_check names
            "license_id": [_osf_license_id(r) for r in recs],
        },
        len(recs),
    )


def _osf_user_data(data: Any, _context: list[dict[str, Any]] | None = None) -> pd.DataFrame:
    """Port of R/archive-osf-helpers.R::.osf_user_data(): user records -> a table."""
    recs = _records(data)
    if not recs:
        return pd.DataFrame()
    c = _Cols(recs, _context, listing=not isinstance(data, dict))
    return _frame(
        {
            "osf_id": c.first(("id",)),
            "name": c.first(("attributes", "full_name")),
            "osf_type": c.first(("type",)),
            "public": True,
            "orcid": c.first(("attributes", "social", "orcid")),
            "self": c.first(("links", "self")),
        },
        len(recs),
    )


# ---------------------------------------------------------------------------
# users and their projects
# ---------------------------------------------------------------------------


def _empty_projects() -> pd.DataFrame:
    return _frame({"osf_id": [], "name": [], "category": [], "public": [], "osf_url": []}, 0)


def osf_user_projects(user_id: Any, pb: Any = None) -> pd.DataFrame:
    """Port of R/archive-osf-helpers.R::osf_user_projects(): a user's projects.

    Lists every node the user contributes to and reduces components to the
    project that contains them. Returns ``osf_id``, ``name``, ``category``,
    ``public`` and ``osf_url``, one row per project (zero rows when nothing
    could be listed). Pass the table (or a filtered subset) to
    :func:`~metacheck.archives.osf.osf_file_download`.
    """
    from metacheck import http
    from metacheck.archives.osf import _osf_err, osf_check_id, osf_get_all_pages
    from metacheck.utils import get_option

    ids = [user_id] if isinstance(user_id, str) or user_id is None else list(user_id)
    checked = list(dict.fromkeys(v for v in (osf_check_id(ids) if ids else []) if v is not None))
    if not checked:
        return _empty_projects()

    osf_api = get_option("metacheck.osf.api")
    nodes = osf_get_all_pages(f"{osf_api}/users/{checked[0]}/nodes/")
    if _osf_err(nodes) is not None or len(nodes) == 0:
        return _empty_projects()

    info = _osf_parse_response(nodes, pb=pb)
    if info is None or len(info) == 0:
        return _empty_projects()

    osf_ids = info["osf_id"].tolist()
    project = info["project"].tolist() if "project" in info else [None] * len(info)
    root = [o if is_missing(p) else p for p, o in zip(project, osf_ids, strict=True)]
    root = [None if is_missing(r) else r for r in root]

    own = [
        i
        for i, (o, r) in enumerate(zip(osf_ids, root, strict=True))
        if not is_missing(o) and o == r
    ]
    own_ids = [osf_ids[i] for i in own]
    missing_root = [r for r in dict.fromkeys(r for r in root if r is not None) if r not in own_ids]

    def col(name: str) -> list[Any]:
        if name not in info:
            return [None] * len(own)
        values = info[name].tolist()
        return [None if is_missing(values[i]) else values[i] for i in own]

    out_ids = own_ids + missing_root
    names = col("name") + [None] * len(missing_root)
    cats = col("category") + [None] * len(missing_root)
    public = col("public") + [None] * len(missing_root)

    keep: list[int] = []
    seen: set[str] = set()
    for i, o in enumerate(out_ids):
        if is_missing(o) or o in seen:
            continue
        seen.add(o)
        keep.append(i)
    out_ids = [out_ids[i] for i in keep]
    names = [names[i] for i in keep]
    cats = [cats[i] for i in keep]
    public = [public[i] for i in keep]

    unnamed = [i for i, nm in enumerate(names) if nm is None]
    if unnamed:
        urls = [f"{osf_api}/nodes/{out_ids[i]}/" for i in unnamed]
        resps = http.batch_query(
            urls,
            msg=None,
            req_func=_osf_headers,
            throttle_capacity=5,
            throttle_fill_time_s=1,
        )
        for i, resp in zip(unnamed, resps, strict=True):
            if resp is None:
                continue
            if resp.status_code != 200:
                # 401/403 means the project exists but this token cannot read it,
                # unless the OSF blocked the request (_osf_blocked())
                if resp.status_code in (401, 403) and not _osf_blocked(resp):
                    public[i] = False
                continue
            try:
                body = _resp_body_json(resp)
            except Exception:  # R: tryCatch(..., error = \(e) NULL) -> next
                body = None
            if body is None:
                continue
            att = _get(_data_of(body), "attributes") or {}
            names[i] = att.get("title")
            cats[i] = att.get("category")
            public[i] = att.get("public")

    return _frame(
        {
            "osf_id": out_ids,
            "name": names,
            "category": cats,
            "public": public,
            "osf_url": [f"https://osf.io/{o}" for o in out_ids],
        },
        len(out_ids),
    )


def _osf_user_nodes(user_id: Any, pb: Any = None) -> list[str]:
    """Port of R/archive-osf-helpers.R::.osf_user_nodes(): a user's project IDs."""
    return [str(x) for x in osf_user_projects(user_id, pb=pb)["osf_id"].tolist()]


def _osf_expand_user_ids(osf_id: Sequence[str], pb: Any = None) -> list[str]:
    """Port of R/archive-osf-helpers.R::.osf_expand_user_ids(): users -> their projects.

    Any 5-character ID that the OSF reports as a *user* is replaced by that
    user's projects; everything else passes through, in order, then the
    expansions are appended and duplicates dropped.
    """
    from metacheck._r import plural
    from metacheck.archives import _message
    from metacheck.archives.osf import osf_type

    ids = list(osf_id)
    if not ids:
        return ids
    could = [len(x) == 5 and not grepl("view_only=", x) for x in ids]
    if not any(could):
        return ids
    candidates = [x for x, c in zip(ids, could, strict=True) if c]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        types = osf_type(candidates)
    types = [types] if isinstance(types, str) or types is None else list(types)
    user_ids = [x for x, t in zip(candidates, types, strict=True) if t is not None and t == "users"]
    if not user_ids:
        return ids

    expanded: list[str] = []
    for uid in user_ids:
        projects = _osf_user_nodes(uid, pb=pb)
        if not projects:
            warnings.warn(
                f"OSF user {uid} has no projects that could be listed. Private projects need "
                "an OSF token; see ?osf_pat",
                stacklevel=2,
            )
            continue
        _message(f"OSF user {uid} has {len(projects)} project{plural(len(projects))} to download")
        expanded.extend(projects)
    combined = [x for x in ids if x not in user_ids] + expanded
    return list(dict.fromkeys(combined))


def _osf_verify_downloads(
    ret: pd.DataFrame | None, download_to: str, check_size: Any = True
) -> pd.DataFrame | None:
    """Port of R/archive-osf-helpers.R::.osf_verify_downloads(): check files on disk.

    Sets ``downloaded`` to whether each row's ``path`` (under *download_to*)
    is a file on disk and, where *check_size* is true for the row and the OSF
    reported a ``size``, has that size; adds ``size_on_disk``.
    """
    if ret is None or len(ret) == 0:
        return ret
    ret = ret.copy()
    n = len(ret)
    if "path" not in ret.columns:
        ret["size_on_disk"] = pd.Series([float("nan")] * n, dtype="float64", index=ret.index)
        ret["downloaded"] = pd.Series([False] * n, dtype="boolean", index=ret.index)
        return ret

    paths = ret["path"].tolist()
    has_path = [not is_missing(p) for p in paths]
    # R file.path(): a plain "/" join (a path starting with "/" is not absolute here)
    full = [f"{download_to}/{p}" if h else None for p, h in zip(paths, has_path, strict=True)]
    on_disk = [f is not None and os.path.exists(f) and not os.path.isdir(f) for f in full]
    size_on_disk = [
        float(os.path.getsize(f)) if d and f is not None else float("nan")
        for f, d in zip(full, on_disk, strict=True)
    ]
    ret["size_on_disk"] = pd.Series(size_on_disk, dtype="float64", index=ret.index)
    ok = [d and s == s for d, s in zip(on_disk, size_on_disk, strict=True)]

    checks = check_size if isinstance(check_size, list | tuple) else [check_size]
    checks = [checks[i % len(checks)] for i in range(n)] if checks else [None] * n
    check = [c is True or (c is not None and not is_missing(c) and bool(c)) for c in checks]
    if any(check):
        if "size" in ret.columns:
            expected = pd.to_numeric(ret["size"], errors="coerce").astype("float64").tolist()
        else:
            expected = [float("nan")] * n
        matches = [e != e or s == e for e, s in zip(expected, size_on_disk, strict=True)]
        ok = [o and (not c or m) for o, c, m in zip(ok, check, matches, strict=True)]

    from metacheck.archives.dataverse import _is_true

    if "downloaded" not in ret.columns:
        # R: `ret$downloaded <- ok & ret$downloaded %in% TRUE` is a length-0 value
        raise ValueError(f"replacement has 0 rows, data has {n}")
    prev = ret["downloaded"].tolist()
    ret["downloaded"] = pd.Series(
        [o and _is_true(p) for o, p in zip(ok, prev, strict=True)],
        dtype="boolean",
        index=ret.index,
    )
    return ret


def _osf_parent_project(osf_id: str) -> str | None:
    """Port of R/archive-osf-helpers.R::.osf_parent_project(): the top-level project of an ID."""
    from metacheck.archives.osf import osf_check_id
    from metacheck.log import logger

    valid_id = osf_check_id(osf_id)
    if valid_id is None:
        return None
    obj = _osf_info(valid_id)
    if obj["osf_type"].iloc[0] == "error":
        logger(".osf_parent_project", {"error": "osf error"})
        return None
    if "project" in obj.columns and not is_missing(obj["project"].iloc[0]):
        return str(obj["project"].iloc[0])
    if "parent" not in obj.columns or is_missing(obj["parent"].iloc[0]):
        return osf_id
    return _osf_parent_project(str(obj["parent"].iloc[0]))
