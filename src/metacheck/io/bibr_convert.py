"""Remote bibr conversion client (port of ``R/import-bibr.R``).

``convert_bibr()`` sends documents (PDF, DOC, DOCX) to a bibr extraction
server and saves the returned bibr JSON. These kinds of server are spoken to:

* ``"surf"``: metacheck's API on SURF Research Cloud (one ``POST /convert``, PDF only, no key);
* ``"scivrs"``: the Scienceverse platform (its own ``/jobs`` queue, API key);
* ``"selfhosted"``: one synchronous ``POST /papers/extract`` to ``bibr serve``;
* ``"bibr"``: the job API of ``bibr serve`` (``POST /papers/jobs``, then
  ``GET /papers/jobs/{id}`` and ``/result``) with a bearer token, which is
  also what the hosted service (bibr-gate: the same paths, personal tokens)
  offers. Configured with ``BIBR_URL`` and ``BIBR_API_KEY``. This backend is
  pytacheck's addition (docs/UPSTREAM_ISSUES.md D59); metacheck has none.

The in-process bibr integration (no server) lives in :mod:`metacheck.io.bibr`.

Also here: the author helper ``format_bib_authors()``.
"""

from __future__ import annotations

import contextlib
import email.utils
import importlib
import json
import math
import os
import re
import time
import uuid
import warnings
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from os import PathLike
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import orjson
import pandas as pd

from metacheck._r.base import as_character
from metacheck._r.regex import grepl, gsub
from metacheck._save_path import NO_SAVE_PATH, require_save_path
from metacheck.log import logger

__all__ = ["BibrRequestError", "convert_bibr", "format_bib_authors"]

PathLikeStr = str | PathLike[str]

_BACKENDS = ("auto", "surf", "scivrs", "selfhosted", "bibr")
_OUTPUT_FORMATS = ("json", "parquet", "bibr")
_ARCHIVE_MEDIA_TYPE = "application/vnd.bibr.archive+zip"
_ARCHIVE_ACCEPT = f"{_ARCHIVE_MEDIA_TYPE}, application/json;q=0.9"
_PARQUET_ACCEPT = "application/vnd.apache.parquet"

#: metacheck's API on SURF Research Cloud (``SURF_API_URL`` overrides it)
SURF_API_URL = "https://metacheckserve.metacheck.src.surf-hosted.nl/api"

#: environment variables of the ``"bibr"`` backend (``BIBR_API_URL`` is the name bibr's own
#: example clients read; ``BIBR_URL`` wins when both are set). Only ``BIBR_URL`` steers the
#: choice of backend (``backend="auto"``, ``convert()``): ``BIBR_API_URL`` is often set for
#: other tools, and is read only once the ``"bibr"`` backend has been asked for.
BIBR_URL_ENV = ("BIBR_URL", "BIBR_API_URL")
BIBR_KEY_ENV = "BIBR_API_KEY"
_BIBR_DEFAULT_URL = "http://localhost:8000"
#: consecutive failed status polls (no answer, 502, 503, 504) before a job is given up on
_MAX_POLL_FAILURES = 5


def _na(x: Any) -> bool:
    if x is None or x is pd.NA:
        return True
    return isinstance(x, float) and math.isnan(x)


def _match_arg(value: Any, choices: Sequence[str]) -> str:
    """R's ``match.arg()`` (exact or unique partial match)."""
    from metacheck.utils import match_arg

    return match_arg(value, choices)


# httr2's status descriptions (``httr2:::http_statuses``), for resp_status_desc()
_HTTR2_STATUSES: dict[int, str] = {
    100: "Continue",
    101: "Switching Protocols",
    102: "Processing",
    103: "Early Hints",
    200: "OK",
    201: "Created",
    202: "Accepted",
    203: "Non-Authoritative Information",
    204: "No Content",
    205: "Reset Content",
    206: "Partial Content",
    207: "Multi-Status",
    208: "Already Reported",
    226: "IM Used",
    300: "Multiple Choice",
    301: "Moved Permanently",
    302: "Found",
    303: "See Other",
    304: "Not Modified",
    305: "Use Proxy",
    307: "Temporary Redirect",
    308: "Permanent Redirect",
    400: "Bad Request",
    401: "Unauthorized",
    402: "Payment Required",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    406: "Not Acceptable",
    407: "Proxy Authentication Required",
    408: "Request Timeout",
    409: "Conflict",
    410: "Gone",
    411: "Length Required",
    412: "Precondition Failed",
    413: "Payload Too Large",
    414: "URI Too Long",
    415: "Unsupported Media Type",
    416: "Range Not Satisfiable",
    417: "Expectation Failed",
    418: "I'm a teapot",
    421: "Misdirected Request",
    422: "Unprocessable Entity",
    423: "Locked",
    424: "Failed Dependency",
    425: "Too Early",
    426: "Upgrade Required",
    428: "Precondition Required",
    429: "Too Many Requests",
    451: "Unavailable For Legal Reasons",
    500: "Internal Server Error",
    501: "Not Implemented",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
    505: "HTTP Version Not Supported",
    506: "Variant Also Negotiates",
    507: "Insufficient Storage",
    508: "Loop Detected",
    510: "Not Extended",
    511: "Network Authentication Required",
}


def _status_desc(status: int) -> str | None:
    """``httr2::resp_status_desc()``: the reason phrase, ``None`` (``NA``) if unknown."""
    return _HTTR2_STATUSES.get(int(status))


def _http_error(resp: Any) -> RuntimeError:
    """httr2's error for an HTTP error status (``req_perform()`` default)."""
    desc = _status_desc(resp.status_code)
    return RuntimeError(f"HTTP {resp.status_code} {desc}." if desc else f"HTTP {resp.status_code}.")


def _url_append(api_url: str, *parts: str) -> str:
    """``httr2::req_url_path_append()``."""
    u = urlsplit(api_url)
    path = u.path.rstrip("/") + "/" + "/".join(p.strip("/") for p in parts)
    return urlunsplit((u.scheme, u.netloc, path, u.query, u.fragment))


# ---------------------------------------------------------------------------
# bibr serve and bibr-gate (backends "bibr" and "selfhosted")
# ---------------------------------------------------------------------------


class BibrRequestError(RuntimeError):
    """An HTTP error from a bibr server: ``status_code``, the server's ``detail`` text and,
    for a rate limit, the ``retry_after`` seconds it asked for."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        detail: str = "",
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail
        self.retry_after = retry_after


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _bibr_env_url() -> str:
    """The server named in ``BIBR_URL``, ``METACHECK_BIBR_URL``/``PYTACHECK_BIBR_URL``,
    or ``BIBR_API_URL``; ``""`` when none is set."""
    from metacheck._env import env_get

    for candidate in (
        _env(BIBR_URL_ENV[0]),
        (env_get("BIBR_URL") or "").strip(),
        _env(BIBR_URL_ENV[1]),
    ):
        if candidate:
            return candidate
    return ""


def _bibr_steering_url() -> str:
    """The server named in ``BIBR_URL`` (or ``METACHECK_BIBR_URL`` / ``PYTACHECK_BIBR_URL``):
    the address that picks the ``"bibr"`` backend for ``backend="auto"`` and ``convert()``
    (``BIBR_API_URL`` does not); ``""`` when unset."""
    from metacheck._env import env_get

    return _env(BIBR_URL_ENV[0]) or (env_get("BIBR_URL") or "").strip()


def _is_loopback(host: str) -> bool:
    """``localhost`` or a loopback address (``127.0.0.0/8``, ``::1``). Not ``*.localhost``: a
    resolver may send such a name anywhere, and the token would go along in clear."""
    import ipaddress

    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _may_send_token(api_url: str) -> bool:
    """A bearer token may go to https, or to http on a loopback host, and nowhere else."""
    parts = urlsplit(api_url)
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and _is_loopback(parts.hostname or "")


def _check_bibr_target(api_url: str, api_key: str | None) -> None:
    """Refuse an address that is not http(s), and a token that would cross the network in clear."""
    parts = urlsplit(api_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(
            "The bibr server address must start with http:// or https:// and name a host "
            "(set BIBR_URL, or pass api_url)."
        )
    if api_key and not _may_send_token(api_url):
        raise ValueError(
            f"Refusing to send the bibr API token over plain http to {parts.hostname}. "
            "Use an https:// address; plain http is accepted only for localhost and "
            "loopback addresses (127.0.0.1, ::1)."
        )


def _clean(text: object, limit: int = 300) -> str:
    """One printable line of at most *limit* characters (text from a server is untrusted)."""
    line = re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in str(text))).strip()
    return line if len(line) <= limit else line[: limit - 3] + "..."


def _json_object(resp: Any) -> dict[str, Any]:
    """The JSON object in a response body; ``{}`` for anything else."""
    from metacheck._json import loads

    try:
        body = loads(resp.content)
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _server_detail(resp: Any) -> str:
    """What the server said about an error: the ``detail``, ``message`` or ``error`` of a
    JSON body (bibr answers ``{"detail": ...}``; its job errors add an ``error_code``)."""
    body = _json_object(resp)
    for key in ("detail", "message", "error"):
        value = body.get(key)
        code = None
        if isinstance(value, dict):
            code = value.get("error_code")
            value = value.get("message") or value.get("detail") or value.get("error")
        if value:
            return _clean(f"{value} ({code})" if code else value)
    return ""


_HINTS: dict[int, str] = {
    400: "The server rejected the request as malformed.",
    401: "The token was rejected: it is missing, mistyped, expired or revoked. "
    "Check BIBR_API_KEY (or api_key).",
    403: "The request was refused: the token is not allowed to use this server, or a proxy "
    "in front of it blocked the request.",
    404: "Not found: the job has expired or was evicted (bibr keeps jobs for an hour by "
    "default), or BIBR_URL is not the address of the bibr API.",
    413: "The file is larger than the server accepts (bibr's limit is 50 MiB per file).",
    415: "The server does not accept this kind of file (the hosted service takes PDF files only).",
    422: "bibr could not process this document; sending the same file again fails the same way.",
    429: "The server is busy, or a quota is used up.",
    500: "The server failed while handling the request.",
    502: "The server, or the service behind it, is not available.",
    503: "The server is not available (or its job store is); try again later.",
    504: "The server timed out.",
    507: "The server has no room to store the upload.",
}


def _bibr_error(
    resp: Any,
    doing: str,
    api_key: str | None,
    *,
    retry_after: float | None = None,
    gave_up: bool = False,
) -> BibrRequestError:
    """The error for an unwanted response, in words: status, what it means, what the server said.

    *doing* completes "while ...". The token never appears in the message.
    """
    status = int(resp.status_code)
    desc = _status_desc(status)
    parts = [f"HTTP {status} {desc} while {doing}." if desc else f"HTTP {status} while {doing}."]
    if 300 <= status < 400:
        target = urlsplit(resp.headers.get("location", ""))
        shown = f"{target.scheme}://{target.hostname or ''}{target.path}" if target.scheme else ""
        parts.append(
            f"The server redirected the request{' to ' + _clean(shown, 120) if shown else ''}. "
            "pytacheck does not follow redirects here, so the token stays with the host you "
            "configured: set BIBR_URL to the address it redirects to."
        )
    elif status == 401 and not api_key:
        parts.append("No API token was sent: set BIBR_API_KEY or pass api_key.")
    elif status in _HINTS:
        parts.append(_HINTS[status])
    if gave_up and status == 429:
        parts.append(
            f"It asks to wait {retry_after:g} s, which is more than pytacheck will."
            if retry_after is not None
            else "Still busy after the allowed number of retries."
        )
    detail = _server_detail(resp)
    if detail and api_key and len(api_key) >= 8:
        detail = detail.replace(api_key, "***")
    if detail:
        parts.append(f'The server said: "{detail}".')
    return BibrRequestError(" ".join(parts), status, detail, retry_after)


def _retry_after(resp: Any) -> float | None:
    """Seconds a ``Retry-After`` header asks for (delay-seconds or an HTTP date), else ``None``."""
    value = (resp.headers.get("retry-after") or "").strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        return max(0.0, when.timestamp() - time.time())
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _zstd_available() -> bool:
    """Whether Zstandard decompression is available (stdlib 3.14, zstandard, or pyarrow)."""
    for mod_name in ("compression.zstd", "zstandard", "pyarrow"):
        try:
            importlib.import_module(mod_name)
            return True
        except ImportError:
            continue
    return False


def _decode_response_bytes(resp: Any) -> bytes:
    """Return response body bytes, transparently decoding Zstd only when still Zstd-framed."""
    body = bytes(resp.content)
    # Check actual Zstd frame magic rather than Content-Encoding alone: when optional
    # ``zstandard`` is installed, httpx already decompresses while preserving the header.
    if body[:4] == b"\x28\xb5\x2f\xfd":
        from metacheck.papers.io import _decompress_zstd_bytes

        return _decompress_zstd_bytes(body)
    return body


def _output_filename(file_path: PathLikeStr, output_format: str) -> str:
    """Derive the output filename for *file_path* in *output_format*."""
    bn = Path(file_path).name
    if output_format == "bibr":
        # Strip only the final extension when preceded by at least one character so
        # .xhtml, a..pdf, dotfiles, and extensionless names are handled without collisions.
        if "." in bn[1:]:
            stem = bn.rsplit(".", 1)[0]
        else:
            stem = bn
        return f"{stem}.bibr"
    ext = r"\.parquet" if output_format == "parquet" else r"\.json"
    return str(gsub(r"\..{1,4}$", ext, bn))


def _check_output_collisions(paths: Sequence[str], output_format: str) -> None:
    if output_format != "bibr" or len(paths) <= 1:
        return
    seen: dict[str, str] = {}
    for fp in paths:
        out_name = _output_filename(fp, output_format)
        key = out_name.lower()
        if key in seen:
            raise ValueError(
                f"Filename collision for output_format='bibr': {seen[key]!r} and {fp!r} "
                f"both map to {out_name!r}"
            )
        seen[key] = fp


def _normalize_tables(tables: Sequence[str] | str | None) -> list[str] | None:
    """Normalize *tables* into a list of table names, or ``None``."""
    if tables is None:
        return None
    if isinstance(tables, str):
        parts = [p.strip() for p in tables.split(",") if p.strip()]
    else:
        parts = [str(p).strip() for p in tables if str(p).strip()]
    return parts or None


def _result_query_url(
    base_url: str,
    *,
    tables: Sequence[str] | str | None = None,
    output_format: str = "json",
) -> str:
    """Append ``?tables=...`` and/or ``?format=parquet`` query parameters when requested.

    For ``output_format="bibr"``, negotiation uses the ``Accept`` header
    (``application/vnd.bibr.archive+zip, application/json;q=0.9``) so older
    ``bibr serve`` releases that reject ``?format=bibr`` with 400 transparently
    return JSON for lossless local archiving.
    """
    params: list[str] = []
    tbls = _normalize_tables(tables)
    if tbls:
        params.append("tables=" + quote(",".join(tbls), safe=","))
    if output_format == "parquet":
        params.append("format=parquet")
    if not params:
        return base_url
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}{'&'.join(params)}"


def _bibr_cancel(sess: _Session, job_id: str) -> None:
    """Best-effort ``DELETE /papers/jobs/{id}`` so an abandoned job releases its queue slot."""
    from metacheck import http

    url = _url_append(sess.api_url, "papers", "jobs", quote(job_id, safe=""))
    with contextlib.suppress(Exception):
        http.request(
            "DELETE",
            url,
            max_tries=1,
            retry_statuses=(),
            headers=sess.headers,
            follow_redirects=sess.follow_redirects,
            timeout=5.0,
        )


@dataclass
class _Session:
    """One document's dealings with a bibr server: address, token and the waiting budget.

    ``timeout`` is the total time (seconds) to wait for a job, back-offs included.
    ``waited`` counts requested sleeps, so the budget is exact when sleeping is switched
    off (``PYTACHECK_NO_SLEEP``); real elapsed time counts too.
    """

    api_url: str
    api_key: str | None = field(repr=False)  # a token must not turn up in a log or traceback
    timeout: float
    max_retries: int
    max_retry_wait: float
    follow_redirects: bool = True
    output_format: str = "json"
    waited: float = 0.0
    started: float = field(default_factory=time.monotonic)

    def headers_for(self, accept: str | None = None) -> dict[str, str]:
        headers = {
            "Accept": accept or "application/json",
            "Accept-Encoding": "zstd, gzip" if _zstd_available() else "gzip",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    @property
    def headers(self) -> dict[str, str]:
        return self.headers_for("application/json")

    @property
    def result_accept(self) -> str:
        if self.output_format == "parquet":
            return _PARQUET_ACCEPT
        if self.output_format == "bibr":
            return _ARCHIVE_ACCEPT
        return "application/json"

    @property
    def elapsed(self) -> float:
        return max(self.waited, time.monotonic() - self.started)

    def sleep(self, seconds: float) -> None:
        from metacheck import http

        http.sleep(seconds)
        self.waited += seconds


def _honour_host_reset(sess: _Session, url: str, doing: str) -> None:
    """Bound, and count, the wait the shared layer would do for this host on its own.

    ``metacheck.http`` remembers a 429 that any caller got from a host (the readiness probe
    retries one, for instance) and sleeps until its reset before every later request to the
    host, however far off. Here that wait gets the same limits as a ``Retry-After`` on this
    client's own requests: too long is an error, else it is slept here and used up from the
    session's budget.
    """
    from metacheck import http

    reset = http.host_reset_at(http._limited_as(urlsplit(url).hostname or "", sess.headers))
    if reset is None:
        return
    wait = max(0.0, reset - time.time())
    if wait > sess.max_retry_wait or sess.elapsed + wait > sess.timeout:
        raise BibrRequestError(
            f"HTTP 429 Too Many Requests while {doing}. The server rate-limited an earlier "
            f"request and asked to wait {wait:.0f} s more, which is more than pytacheck will.",
            429,
            "",
            wait,
        )
    sess.sleep(wait)


def _bibr_call(
    sess: _Session,
    method: str,
    url: str,
    doing: str,
    *,
    allow_no_response: bool = False,
    accept: str | None = None,
    **kwargs: Any,
) -> Any:
    """One request to a bibr server.

    A 429 is retried after the ``Retry-After`` it names (else after 1, 2, 4, ... s), at most
    ``max_retries`` times, never waiting longer than ``max_retry_wait`` for one retry nor
    past the session's ``timeout``. A 429 means nothing was done, so a retry cannot
    duplicate work. Every other status is returned as it is: the shared layer's own retries
    are switched off, because they wait out any ``Retry-After``, however long it is (and a
    reset it remembers from another caller is bounded by :func:`_honour_host_reset`).
    Returns ``None`` for no answer when *allow_no_response*, else raises.
    """
    from metacheck import http

    req_headers = sess.headers_for(accept)
    retries = 0
    while True:
        _honour_host_reset(sess, url, doing)
        resp = http.request(
            method,
            url,
            max_tries=1,
            retry_statuses=(),
            headers=req_headers,
            follow_redirects=sess.follow_redirects,
            **kwargs,
        )
        if resp is None:
            if allow_no_response:
                return None
            raise ConnectionError(f"Failed to perform HTTP request to {sess.api_url}")
        if 300 <= resp.status_code < 400 and not sess.follow_redirects:
            raise _bibr_error(resp, doing, sess.api_key)
        if resp.status_code != 429:
            return resp
        asked = _retry_after(resp)
        wait = asked if asked is not None else min(2.0**retries, 30.0)
        if (
            retries >= sess.max_retries
            or wait > sess.max_retry_wait
            or sess.elapsed + wait > sess.timeout
        ):
            raise _bibr_error(resp, doing, sess.api_key, retry_after=asked, gave_up=True)
        sess.sleep(wait)
        retries += 1


def _bibr_submit(
    sess: _Session,
    file_path: str,
    include_figures: bool,
    start_page: float | None,
    end_page: float | None,
    *,
    crossref: bool | None = None,
    consolidate: str | None = None,
    mode: str | None = None,
    refs: str | None = None,
    ref_seg: str | None = None,
    include_region_meta: bool | None = None,
    include_diagnostics: bool | None = None,
    enrich_references: bool | None = None,
    ocr_mode: str | None = None,
) -> str:
    """``POST /papers/jobs``: 202 ``{job_id, status, status_url}``. Returns the job id."""
    resp = _bibr_call(
        sess,
        "POST",
        _url_append(sess.api_url, "papers", "jobs"),
        "submitting the job",
        files=_form(
            file_path,
            include_figures,
            start_page,
            end_page,
            crossref=crossref,
            consolidate=consolidate,
            mode=mode,
            refs=refs,
            ref_seg=ref_seg,
            include_region_meta=include_region_meta,
            include_diagnostics=include_diagnostics,
            enrich_references=enrich_references,
            ocr_mode=ocr_mode,
        ),
        timeout=60,
    )
    if resp.status_code >= 400:
        raise _bibr_error(resp, "submitting the job", sess.api_key)
    job_id = _json_object(resp).get("job_id")
    if resp.status_code not in (200, 202) or not isinstance(job_id, str | int) or not job_id:
        logger("convert_bibr", "submission failed")
        raise RuntimeError(
            f"Job submission failed (HTTP {resp.status_code}): {_clean(resp.text, 200)}"
        )
    return str(job_id)


def _job_error(status: dict[str, Any]) -> str:
    """Why a job failed, from its status (``error`` holds bibr's ``{message, error_code}``
    or ``{detail}``)."""
    error = status.get("error")
    code = None
    if isinstance(error, dict):
        code = error.get("error_code") or error.get("kind")
        error = error.get("message") or error.get("detail") or error.get("error")
    text = _clean(error) if error else "unknown error"
    return f"{text} ({code})" if code else text


def _bibr_result(resp: Any, *, output_format: str = "json") -> bytes:
    """The body of a finished job's result, decoded from Zstd when needed."""
    body = _decode_response_bytes(resp)
    if output_format == "parquet":
        if body[:4] != b"PAR1":
            raise RuntimeError(
                "The bibr server answered the Parquet result request with non-Parquet bytes."
            )
        return body
    if output_format == "bibr":
        from metacheck.io.bibr_archive import is_bibr_archive

        if is_bibr_archive(body):
            return body
        try:
            parsed = orjson.loads(body)
        except Exception:
            parsed = None
        if isinstance(parsed, dict) and parsed:
            return body
        raise RuntimeError(
            "The bibr server answered the .bibr result request with neither a .bibr archive "
            "nor a paper JSON object."
        )
    try:
        parsed = orjson.loads(body)
    except Exception:
        parsed = None
    if not isinstance(parsed, dict) or not parsed:
        raise RuntimeError(
            "The bibr server answered the result request with something that is not a paper "
            "(a JSON object was expected). Is BIBR_URL the address of the bibr API?"
        )
    return body


def _unavailable(resp: Any) -> bool:
    """No answer, or one that says the server (or what is behind it) is briefly unavailable."""
    return resp is None or resp.status_code in (502, 503, 504)


def _bibr_await_result(
    sess: _Session,
    job_id: str,
    poll_interval: float,
    on_status: Callable[[str], None] | None = None,
    *,
    tables: Sequence[str] | str | None = None,
    output_format: str = "json",
) -> bytes:
    """Poll ``GET /papers/jobs/{id}`` (queued, running, succeeded or failed) with a growing
    delay, then fetch ``/result``. A 409 from ``/result`` means not finished yet: keep
    polling. A status poll or a result fetch that gets no answer, or a 502, 503 or 504, is
    tolerated a few times in a row (the job is done on the server: giving up on one hiccup
    would lose a paper that already counted against a quota). On timeout or interrupt, sends
    a best-effort ``DELETE /papers/jobs/{id}`` to release a still-queued slot.

    The job path is built from the job id and the configured address; the ``status_url`` in
    the server's answer is not followed, which keeps the token on the host it was meant for.

    ``on_status`` is called with the job's status (``queued``, ``running``, ...) each time it
    changes. That is all bibr's job API reports: no stage and no fraction.
    """
    job_url = _url_append(sess.api_url, "papers", "jobs", quote(job_id, safe=""))
    shown = _clean(job_id, 60)  # the id comes from the server: no control characters
    doing = f"checking job {shown}"
    fetching = f"fetching the result of job {shown}"
    delay = poll_interval
    failures = 0
    state: Any = None
    told: Any = None

    def outage(resp: Any, what: str) -> None:
        """Count one more failed request in a row; give up after too many."""
        nonlocal failures
        failures += 1
        if failures > _MAX_POLL_FAILURES:
            if resp is None:
                raise ConnectionError(f"Failed to perform HTTP request to {sess.api_url}")
            raise _bibr_error(resp, what, sess.api_key)

    try:
        while True:
            resp = _bibr_call(sess, "GET", job_url, doing, allow_no_response=True, timeout=30)
            if _unavailable(resp):
                outage(resp, doing)
            elif resp.status_code >= 400:
                raise _bibr_error(resp, doing, sess.api_key)
            else:
                status = _json_object(resp)
                state = status.get("status")
                if on_status is not None and isinstance(state, str) and state != told:
                    told = state
                    with contextlib.suppress(Exception):  # a display must not lose the job
                        on_status(state)
                if state == "failed":
                    error = _job_error(status)
                    logger("convert_bibr", {"job_id": shown, "error": error})
                    raise RuntimeError(f"Job {shown} failed: {error}")
                if state == "succeeded":
                    result_url = _result_query_url(
                        _url_append(job_url, "result"),
                        tables=tables,
                        output_format=output_format,
                    )
                    rresp = _bibr_call(
                        sess,
                        "GET",
                        result_url,
                        fetching,
                        allow_no_response=True,
                        accept=sess.result_accept,
                        timeout=300,
                    )
                    if rresp is not None and rresp.status_code == 200:
                        return _bibr_result(rresp, output_format=output_format)
                    if _unavailable(rresp):
                        outage(
                            rresp, fetching
                        )  # the failures of the polls in between do not reset it
                    elif rresp.status_code != 409:
                        raise _bibr_error(rresp, fetching, sess.api_key)
                    else:
                        failures = 0
                else:
                    failures = 0
            if sess.elapsed >= sess.timeout:
                _bibr_cancel(sess, job_id)
                logger("convert_bibr", {"job_id": shown, "error": "timeout"})
                raise TimeoutError(
                    f"Job {shown} timed out after {as_character(sess.timeout)}s "
                    f"(last status: {as_character(state) if state is not None else ''}); "
                    "cancellation was requested on the server"
                )
            # the last wait ends at the deadline, so that one final poll can still see the job done
            sess.sleep(min(delay, max(sess.timeout - sess.elapsed, 0.0)))
            delay = min(delay * 1.5, max(poll_interval, 10.0))
    except KeyboardInterrupt:
        _bibr_cancel(sess, job_id)
        raise


def _bibr_request_bibr(
    file_path: str,
    api_url: str,
    api_key: str | None,
    include_figures: bool,
    start_page: float | None,
    end_page: float | None,
    poll_interval: float,
    timeout: float,
    max_retries: int = 5,
    max_retry_wait: float = 120,
    on_status: Callable[[str], None] | None = None,
    *,
    crossref: bool | None = None,
    consolidate: str | None = None,
    mode: str | None = None,
    refs: str | None = None,
    ref_seg: str | None = None,
    include_region_meta: bool | None = None,
    include_diagnostics: bool | None = None,
    enrich_references: bool | None = None,
    ocr_mode: str | None = None,
    tables: Sequence[str] | str | None = None,
    output_format: str = "json",
) -> bytes:
    """The ``"bibr"`` backend: submit a job to ``bibr serve`` (or bibr-gate), poll it, get the
    result. Not a port: metacheck has no such backend."""
    sess = _Session(
        api_url,
        api_key or None,
        timeout,
        max_retries,
        max_retry_wait,
        follow_redirects=False,
        output_format=output_format,
    )
    job_id = _bibr_submit(
        sess,
        file_path,
        include_figures,
        start_page,
        end_page,
        crossref=crossref,
        consolidate=consolidate,
        mode=mode,
        refs=refs,
        ref_seg=ref_seg,
        include_region_meta=include_region_meta,
        include_diagnostics=include_diagnostics,
        enrich_references=enrich_references,
        ocr_mode=ocr_mode,
    )
    return _bibr_await_result(
        sess,
        job_id,
        poll_interval,
        on_status,
        tables=tables,
        output_format=output_format,
    )


def _bibr_bulk_convert(
    paths: Sequence[str],
    save_path: PathLikeStr,
    api_url: str,
    api_key: str | None,
    include_figures: bool,
    start_page: float | None,
    end_page: float | None,
    poll_interval: float,
    timeout: float,
    max_retries: int,
    max_retry_wait: float,
    *,
    crossref: bool | None = None,
    consolidate: str | None = None,
    mode: str | None = None,
    refs: str | None = None,
    ref_seg: str | None = None,
    include_region_meta: bool | None = None,
    include_diagnostics: bool | None = None,
    enrich_references: bool | None = None,
    ocr_mode: str | None = None,
    tables: Sequence[str] | str | None = None,
    output_format: str = "json",
    concurrency: int = 4,
) -> list[str | None]:
    """Submit multiple files to ``bibr serve`` and poll/fetch via v13 bulk endpoints.

    Uses ``POST /papers/jobs/status`` and ``POST /papers/jobs/results``, falling
    back transparently to per-job polling/fetches when a server returns 404/405.
    """
    sess = _Session(
        api_url,
        api_key or None,
        timeout,
        max_retries,
        max_retry_wait,
        follow_redirects=False,
        output_format=output_format,
    )
    tables_list = _normalize_tables(tables)

    def _submit_one(fp: str) -> tuple[str | None, Exception | None]:
        file_sess = _Session(
            api_url,
            api_key or None,
            timeout,
            max_retries,
            max_retry_wait,
            follow_redirects=False,
            output_format=output_format,
        )
        try:
            jid = _bibr_submit(
                file_sess,
                fp,
                include_figures,
                start_page,
                end_page,
                crossref=crossref,
                consolidate=consolidate,
                mode=mode,
                refs=refs,
                ref_seg=ref_seg,
                include_region_meta=include_region_meta,
                include_diagnostics=include_diagnostics,
                enrich_references=enrich_references,
                ocr_mode=ocr_mode,
            )
            return jid, None
        except Exception as exc:
            return None, exc

    job_ids: list[str | None] = [None] * len(paths)
    # Submit the first file synchronously so a bad token (401/403) fails after one request.
    first_jid, first_exc = _submit_one(paths[0])
    if isinstance(first_exc, BibrRequestError) and first_exc.status_code in (401, 403):
        raise first_exc
    if first_exc is not None:
        logger("convert_bibr", str(first_exc))
    else:
        job_ids[0] = first_jid

    if len(paths) > 1:
        max_workers = max(1, min(int(concurrency), len(paths) - 1))
        if max_workers == 1:
            for idx in range(1, len(paths)):
                jid, exc = _submit_one(paths[idx])
                if isinstance(exc, BibrRequestError) and exc.status_code in (401, 403):
                    raise exc
                if exc is not None:
                    logger("convert_bibr", str(exc))
                else:
                    job_ids[idx] = jid
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {pool.submit(_submit_one, paths[idx]): idx for idx in range(1, len(paths))}
                auth_exc: BibrRequestError | None = None
                for fut, idx in futs.items():
                    jid, exc = fut.result()
                    if isinstance(exc, BibrRequestError) and exc.status_code in (401, 403):
                        auth_exc = auth_exc or exc
                    elif exc is not None:
                        logger("convert_bibr", str(exc))
                    else:
                        job_ids[idx] = jid
                if auth_exc is not None:
                    raise auth_exc

    pending = [jid for jid in job_ids if jid is not None]
    statuses: dict[str, dict[str, Any]] = {}
    delay = poll_interval
    status_url = _url_append(api_url, "papers", "jobs", "status")
    use_bulk_status = len(pending) > 1

    try:
        while pending:
            if use_bulk_status:
                for start in range(0, len(pending), 500):
                    chunk = pending[start : start + 500]
                    resp = _bibr_call(
                        sess,
                        "POST",
                        status_url,
                        "polling bulk job statuses",
                        allow_no_response=True,
                        json={"job_ids": chunk},
                        timeout=30,
                    )
                    if resp is not None and resp.status_code in (404, 405):
                        use_bulk_status = False
                        break
                    if resp is not None and resp.status_code == 200:
                        st_body = _json_object(resp)
                        jobs_map = st_body.get("jobs") or {}
                        statuses.update(
                            {jid: st for jid, st in jobs_map.items() if isinstance(st, dict)}
                        )
                        for missing_id in st_body.get("missing") or ():
                            if isinstance(missing_id, str):
                                statuses[missing_id] = {"status": "missing"}
                    elif resp is not None and resp.status_code >= 400 and not _unavailable(resp):
                        raise _bibr_error(resp, "polling bulk job statuses", sess.api_key)
            if not use_bulk_status:
                for jid in list(pending):
                    resp = _bibr_call(
                        sess,
                        "GET",
                        _url_append(api_url, "papers", "jobs", quote(jid, safe="")),
                        f"checking job {jid}",
                        allow_no_response=True,
                        timeout=30,
                    )
                    if resp is not None and resp.status_code == 200:
                        statuses[jid] = _json_object(resp)
                    elif resp is not None and resp.status_code == 404:
                        statuses[jid] = {"status": "missing"}
            pending = [
                jid
                for jid in pending
                if statuses.get(jid, {}).get("status") not in ("succeeded", "failed", "missing")
            ]
            if not pending:
                break
            if sess.elapsed >= sess.timeout:
                for jid in pending:
                    _bibr_cancel(sess, jid)
                break
            sess.sleep(min(delay, max(sess.timeout - sess.elapsed, 0.0)))
            delay = min(delay * 1.5, max(poll_interval, 10.0))
    except KeyboardInterrupt:
        for jid in pending:
            _bibr_cancel(sess, jid)
        raise

    succeeded = [
        jid
        for jid in job_ids
        if jid is not None and statuses.get(jid, {}).get("status") == "succeeded"
    ]
    fetched: dict[str, bytes] = {}
    if len(succeeded) > 1 and output_format == "json":
        results_url = _url_append(api_url, "papers", "jobs", "results")
        for i in range(0, len(succeeded), 500):
            chunk = list(dict.fromkeys(succeeded[i : i + 500]))
            body: dict[str, Any] = {
                "job_ids": chunk,
                "format": "jsonl-zst" if _zstd_available() else "jsonl",
            }
            if tables_list:
                body["tables"] = tables_list
            rresp = _bibr_call(
                sess,
                "POST",
                results_url,
                "fetching bulk job results",
                allow_no_response=True,
                json=body,
                timeout=300,
            )
            if rresp is not None and rresp.status_code == 200:
                raw = _decode_response_bytes(rresp)
                non_empty = [line for line in raw.splitlines() if line.strip()]
                positional_ok = len(non_empty) == len(chunk)
                for idx, line in enumerate(non_empty):
                    rec = orjson.loads(line)
                    if isinstance(rec, dict) and "job_id" in rec and "result" in rec:
                        fetched[str(rec["job_id"])] = orjson.dumps(rec["result"])
                    elif positional_ok and isinstance(rec, dict):
                        fetched[chunk[idx]] = line

    out: list[str | None] = []
    for fp, opt_jid in zip(paths, job_ids, strict=True):
        if opt_jid is None or statuses.get(opt_jid, {}).get("status") != "succeeded":
            out.append(None)
            continue
        try:
            payload = fetched.get(opt_jid)
            if payload is None:
                rurl = _result_query_url(
                    _url_append(api_url, "papers", "jobs", quote(opt_jid, safe=""), "result"),
                    tables=tables,
                    output_format=output_format,
                )
                rresp = _bibr_call(
                    sess,
                    "GET",
                    rurl,
                    f"fetching job {opt_jid}",
                    accept=sess.result_accept,
                    timeout=300,
                )
                if rresp.status_code in (401, 403):
                    raise _bibr_error(rresp, f"fetching job {opt_jid}", sess.api_key)
                if rresp.status_code != 200:
                    out.append(None)
                    continue
                payload = _bibr_result(rresp, output_format=output_format)
            out.append(_bibr_save_result(payload, fp, save_path, output_format=output_format))
        except BibrRequestError as exc:
            if exc.status_code in (401, 403):
                raise
            logger("convert_bibr", str(exc))
            out.append(None)
        except Exception as exc:
            logger("convert_bibr", str(exc))
            out.append(None)
    return out


# ---------------------------------------------------------------------------
# convert_bibr()
# ---------------------------------------------------------------------------


def convert_bibr(
    file_path: PathLikeStr | Sequence[PathLikeStr],
    save_path: PathLikeStr = NO_SAVE_PATH,
    backend: str = "auto",
    api_key: str | None = None,
    api_url: str | None = None,
    include_figures: bool = False,
    start_page: float = 1,
    end_page: float = math.inf,
    poll_interval: float = 2,
    timeout: float = 600,
    max_retries: int = 5,
    max_retry_wait: float = 120,
    on_status: Callable[[str], None] | None = None,
    *,
    crossref: bool | None = None,
    consolidate: str | None = None,
    mode: str | None = None,
    refs: str | None = None,
    ref_seg: str | None = None,
    include_region_meta: bool | None = None,
    include_diagnostics: bool | None = None,
    enrich_references: bool | None = None,
    ocr_mode: str | None = None,
    tables: Sequence[str] | str | None = None,
    output_format: str = "json",
    bulk: bool = True,
    concurrency: int = 4,
) -> Any:
    """Port of ``R/import-bibr.R::convert_bibr()``: convert documents with a bibr server.

    There is no default ``save_path`` (the folder to write the JSON to).

    ``backend`` names the kind of server:

    * ``"surf"``: metacheck's API on SURF Research Cloud (``SURF_API_URL`` or
      ``https://metacheckserve.metacheck.src.surf-hosted.nl/api``), which needs no key and
      converts PDF files only (at most 50 MB), always whole and without figures, so
      ``include_figures``, ``start_page`` and ``end_page`` do not apply;
    * ``"scivrs"``: the Scienceverse platform (its ``/jobs`` queue, ``api_key`` or
      ``SCIVRS_API_KEY``; default ``https://platform.metacheck.app``);
    * ``"selfhosted"``: one synchronous ``POST /papers/extract`` to a ``bibr serve``
      (default ``http://localhost:8000``), with a bearer token when ``api_key`` (or
      ``BIBR_API_KEY``) is set;
    * ``"bibr"``: the job API of ``bibr serve`` and of the hosted service in front of it
      (bibr-gate): ``POST /papers/jobs``, poll ``/papers/jobs/{id}``, fetch ``/result``.
      Address and token come from ``api_url``/``api_key`` or ``BIBR_URL``/``BIBR_API_KEY``
      (default address ``http://localhost:8000``, no token; ``BIBR_API_URL`` is read here
      too, after ``BIBR_URL``). A token is never sent over plain http, except to localhost
      and loopback addresses (127.0.0.1, ::1). ``poll_interval`` must be positive.

    ``backend="auto"`` uses ``"bibr"`` when ``BIBR_URL`` is set and no ``api_url`` is given,
    or when ``BIBR_API_KEY`` is the only key there is (no ``api_key`` argument, no
    ``SCIVRS_API_KEY``); else ``"scivrs"`` when an API key is given or ``SCIVRS_API_KEY``
    is set; else ``"selfhosted"`` when an ``api_url`` is given or ``BIBR_API_URL`` is set;
    else ``"surf"``. ``BIBR_API_URL`` alone does not pick the ``"bibr"`` backend.

    A 429 answer (``"bibr"`` and ``"selfhosted"``) is retried after its ``Retry-After``
    seconds, up to ``max_retries`` times and never waiting more than ``max_retry_wait``
    seconds for one retry; ``timeout`` (seconds) bounds the whole wait for a job.

    ``on_status`` (``"bibr"`` backend only) is called with the status of the job each time
    it changes (``queued``, ``running``, ...), for a display of what the server is doing.
    The job API reports nothing finer, so no progress is made up from it.

    Pages are 1-based; ``end_page=math.inf`` means all pages. Returns the saved JSON
    path, or a list of paths (``None`` for failures) for several files or a directory;
    a 401 or 403 (a token every later file would be refused with) stops a list at once.
    """
    backend = _match_arg(backend, _BACKENDS)
    output_format = _match_arg(output_format, _OUTPUT_FORMATS)
    if output_format == "bibr" and _normalize_tables(tables):
        raise ValueError("tables projection cannot be combined with output_format='bibr'")
    # before any file is sent to a server: there is no default folder
    require_save_path(save_path)
    env_key = os.environ.get("SCIVRS_API_KEY", "")
    if backend == "auto":
        backend = _auto_backend(api_key, api_url, env_key)

    if backend == "surf" and (include_figures is True or start_page > 1 or math.isfinite(end_page)):
        warnings.warn(
            "The SURF API converts whole PDFs without figures; "
            "include_figures, start_page and end_page are not used.",
            stacklevel=2,
        )

    if backend == "scivrs" and api_key is None:
        api_key = env_key
        if not api_key:
            raise ValueError(
                "API key not set. Set the SCIVRS_API_KEY environment variable or pass "
                "api_key directly."
            )
    elif backend in ("bibr", "selfhosted") and api_key is None:
        api_key = _env(BIBR_KEY_ENV) or None

    if api_url is None:
        if backend == "surf":
            api_url = _surf_api_url()
        elif backend == "scivrs":
            api_url = "https://platform.metacheck.app"
        elif backend == "bibr":
            api_url = _bibr_env_url() or _BIBR_DEFAULT_URL
        else:
            api_url = _BIBR_DEFAULT_URL
    # once, before any file: a list would otherwise log the same refusal for each file
    if backend == "bibr" or (backend == "selfhosted" and api_key):
        _check_bibr_target(api_url, api_key)
    if backend == "bibr" and not 0 < poll_interval < math.inf:  # NaN fails this too
        raise ValueError(
            "poll_interval must be a positive number of seconds (0 would poll the server in "
            f"a tight loop), not {poll_interval!r}."
        )
    if output_format == "bibr" and backend in ("surf", "scivrs") and not _zstd_available():
        raise RuntimeError(
            "output_format='bibr' with this backend requires local Zstandard compression "
            "(Python 3.14 stdlib compression.zstd, zstandard, or pyarrow)."
        )

    paths: list[str] = (
        [os.fspath(file_path)]
        if isinstance(file_path, str | PathLike)
        else [os.fspath(f) for f in file_path]
    )
    if len(paths) == 1 and Path(paths[0]).is_dir():
        from metacheck.io._files import list_files

        pat = (
            r"\.(docx?|pdf|x?html?|epub|nxml)$"
            if backend in ("bibr", "selfhosted")
            else r"\.(docx?|pdf)$"
        )
        paths = list_files(paths[0], pat, ignore_case=True)

    _check_output_collisions(paths, output_format)

    if len(paths) > 1:
        zb_start_b: float | None = start_page - 1 if start_page > 1 else None
        zb_end_b: float | None = end_page - 1 if math.isfinite(end_page) else None
        if bulk and backend == "bibr":
            return _bibr_bulk_convert(
                paths,
                save_path,
                api_url,
                api_key,
                include_figures,
                zb_start_b,
                zb_end_b,
                poll_interval,
                timeout,
                max_retries,
                max_retry_wait,
                crossref=crossref,
                consolidate=consolidate,
                mode=mode,
                refs=refs,
                ref_seg=ref_seg,
                include_region_meta=include_region_meta,
                include_diagnostics=include_diagnostics,
                enrich_references=enrich_references,
                ocr_mode=ocr_mode,
                tables=tables,
                output_format=output_format,
                concurrency=concurrency,
            )
        out: list[Any] = []
        for fp in paths:
            try:
                out.append(
                    convert_bibr(
                        fp,
                        save_path=save_path,
                        backend=backend,
                        api_key=api_key,
                        api_url=api_url,
                        include_figures=include_figures,
                        start_page=start_page,
                        end_page=end_page,
                        poll_interval=poll_interval,
                        timeout=timeout,
                        max_retries=max_retries,
                        max_retry_wait=max_retry_wait,
                        on_status=on_status,
                        crossref=crossref,
                        consolidate=consolidate,
                        mode=mode,
                        refs=refs,
                        ref_seg=ref_seg,
                        include_region_meta=include_region_meta,
                        include_diagnostics=include_diagnostics,
                        enrich_references=enrich_references,
                        ocr_mode=ocr_mode,
                        tables=tables,
                        output_format=output_format,
                        bulk=bulk,
                        concurrency=concurrency,
                    )
                )
            except BibrRequestError as exc:
                if exc.status_code in (401, 403):
                    raise
                logger("convert_bibr", str(exc))
                out.append(None)
            except Exception as exc:
                logger("convert_bibr", str(exc))
                out.append(None)
        return out

    # zero-based page values (None = omit from the request)
    zb_start: float | None = start_page - 1 if start_page > 1 else None
    zb_end: float | None = end_page - 1 if math.isfinite(end_page) else None

    if backend == "surf":
        contents = _bibr_request_surf(paths[0], api_url, timeout)
    elif backend == "scivrs":
        contents = _bibr_request_scivrs(
            paths[0],
            api_url,
            str(api_key),
            include_figures,
            zb_start,
            zb_end,
            poll_interval,
            timeout,
        )
    elif backend == "bibr":
        contents = _bibr_request_bibr(
            paths[0],
            api_url,
            api_key,
            include_figures,
            zb_start,
            zb_end,
            poll_interval,
            timeout,
            max_retries,
            max_retry_wait,
            on_status,
            crossref=crossref,
            consolidate=consolidate,
            mode=mode,
            refs=refs,
            ref_seg=ref_seg,
            include_region_meta=include_region_meta,
            include_diagnostics=include_diagnostics,
            enrich_references=enrich_references,
            ocr_mode=ocr_mode,
            tables=tables,
            output_format=output_format,
        )
    else:
        contents = _bibr_request_selfhosted(
            paths[0],
            api_url,
            include_figures,
            zb_start,
            zb_end,
            api_key=api_key,
            timeout=timeout,
            max_retries=max_retries,
            max_retry_wait=max_retry_wait,
            crossref=crossref,
            consolidate=consolidate,
            mode=mode,
            refs=refs,
            ref_seg=ref_seg,
            include_region_meta=include_region_meta,
            include_diagnostics=include_diagnostics,
            enrich_references=enrich_references,
            ocr_mode=ocr_mode,
            tables=tables,
            output_format=output_format,
        )
    return _bibr_save_result(contents, paths[0], save_path, output_format=output_format)


def _auto_backend(api_key: str | None, api_url: str | None, env_key: str) -> str:
    """The ``backend="auto"`` choice (see :func:`convert_bibr`). Arguments beat the
    environment: a ``BIBR_*`` variable picks ``"bibr"`` only for what was not passed, and a
    ``BIBR_API_KEY`` alone does not take over from a ``SCIVRS_API_KEY``, which chose the
    platform before the ``"bibr"`` backend existed."""
    if api_url is None and (
        _bibr_steering_url() or (api_key is None and not env_key and _env(BIBR_KEY_ENV))
    ):
        return "bibr"
    if api_key is not None or env_key:
        return "scivrs"
    # a bibr address means a self-hosted bibr (as convert() passes for a local bibr); otherwise SURF
    return "selfhosted" if api_url is not None or _env("BIBR_API_URL") else "surf"


def _form(
    file_path: str,
    include_figures: bool,
    start_page: float | None,
    end_page: float | None,
    *,
    crossref: bool | None = None,
    consolidate: str | None = None,
    mode: str | None = None,
    refs: str | None = None,
    ref_seg: str | None = None,
    include_region_meta: bool | None = None,
    include_diagnostics: bool | None = None,
    enrich_references: bool | None = None,
    ocr_mode: str | None = None,
) -> list[tuple[str, Any]]:
    fields: list[tuple[str, Any]] = [
        ("file", (Path(file_path).name, Path(file_path).read_bytes())),
        ("include_figures", (None, str(bool(include_figures)).lower())),
    ]
    if start_page is not None:
        fields.append(("start_page", (None, as_character(start_page))))
    if end_page is not None:
        fields.append(("end_page", (None, as_character(end_page))))
    if crossref is not None:
        fields.append(("crossref", (None, str(bool(crossref)).lower())))
    if consolidate is not None:
        fields.append(("consolidate", (None, str(consolidate))))
    if mode is not None:
        fields.append(("mode", (None, str(mode))))
    if refs is not None:
        fields.append(("refs", (None, str(refs))))
    if ref_seg is not None:
        fields.append(("ref_seg", (None, str(ref_seg))))
    if include_region_meta is not None:
        fields.append(("include_region_meta", (None, str(bool(include_region_meta)).lower())))
    if include_diagnostics is not None:
        fields.append(("include_diagnostics", (None, str(bool(include_diagnostics)).lower())))
    if enrich_references is not None:
        fields.append(("enrich_references", (None, str(bool(enrich_references)).lower())))
    if ocr_mode is not None and str(ocr_mode).strip():
        fields.append(("ocr_mode", (None, str(ocr_mode).strip())))
    return fields


def _bibr_request_scivrs(
    file_path: str,
    api_url: str,
    api_key: str,
    include_figures: bool,
    start_page: float | None,
    end_page: float | None,
    poll_interval: float,
    timeout: float,
) -> bytes:
    """Port of ``R/import-bibr.R::.bibr_request_scivrs()``: submit a job and poll it."""
    from metacheck import http

    auth = {"Authorization": f"Bearer {api_key}"}
    resp = http.request(
        "POST",
        _url_append(api_url, "jobs"),
        max_tries=1,
        headers=auth,
        files=_form(file_path, include_figures, start_page, end_page),
        timeout=60,
    )
    if resp is None:
        raise ConnectionError(f"Failed to perform HTTP request to {api_url}")
    if resp.status_code >= 400:
        raise _http_error(resp)
    if resp.status_code != 200:
        logger("convert_bibr", "submission failed")
        raise RuntimeError(f"Job submission failed (HTTP {resp.status_code}): {resp.text}")
    job_id = resp.json().get("job_id")

    status_url = f"{api_url}/jobs/{job_id}"
    elapsed = 0.0
    while True:
        http.sleep(poll_interval)
        elapsed += poll_interval
        sresp = http.request("GET", status_url, max_tries=1, headers=auth, timeout=30)
        if sresp is None:
            raise ConnectionError(f"Failed to perform HTTP request to {status_url}")
        if sresp.status_code >= 400:
            raise _http_error(sresp)
        status = sresp.json()
        state = status.get("status")
        if state == "complete":
            break
        if state == "failed":
            err = status.get("stage")
            if err is None:  # status$stage %||% "unknown error"
                err = "unknown error"
            logger("convert_bibr", {"job_id": job_id, "error": err})
            raise RuntimeError(f"Job {job_id} failed: {err}")
        if elapsed >= timeout:
            logger("convert_bibr", {"job_id": job_id, "error": "timeout"})
            raise TimeoutError(
                f"Job {job_id} timed out after {as_character(timeout)}s "
                f"(last status: {as_character(state) if state is not None else ''})"
            )

    rresp = http.request(
        "GET",
        _url_append(api_url, "jobs", str(job_id), "result"),
        max_tries=1,
        headers=auth,
        timeout=120,
    )
    if rresp is None:
        raise ConnectionError(f"Failed to perform HTTP request to {api_url}")
    if rresp.status_code >= 400:
        raise _http_error(rresp)
    if rresp.status_code != 200:
        logger("convert_bibr", "download failed")
        raise RuntimeError(f"Result download failed (HTTP {rresp.status_code})")
    return rresp.content


def _bibr_request_selfhosted(
    file_path: str,
    api_url: str,
    include_figures: bool,
    start_page: float | None,
    end_page: float | None,
    *,
    api_key: str | None = None,
    timeout: float = 600,
    max_retries: int = 5,
    max_retry_wait: float = 120,
    crossref: bool | None = None,
    consolidate: str | None = None,
    mode: str | None = None,
    refs: str | None = None,
    ref_seg: str | None = None,
    include_region_meta: bool | None = None,
    include_diagnostics: bool | None = None,
    enrich_references: bool | None = None,
    ocr_mode: str | None = None,
    tables: Sequence[str] | str | None = None,
    output_format: str = "json",
) -> bytes:
    """Port of ``R/import-bibr.R::.bibr_request_selfhosted()``: one direct extraction.

    Sends ``Authorization: Bearer`` when *api_key* is given (a ``bibr serve`` with
    ``AUTH_API_KEY`` answers 401 without it; metacheck sends none) and waits out a 429
    (upload admission limit) as the ``"bibr"`` backend does.
    """
    sess = _Session(
        api_url,
        api_key or None,
        timeout,
        max_retries,
        max_retry_wait,
        output_format=output_format,
    )
    url = _result_query_url(
        _url_append(api_url, "papers", "extract"),
        tables=tables,
        output_format=output_format,
    )
    resp = _bibr_call(
        sess,
        "POST",
        url,
        "extracting the paper",
        accept=sess.result_accept,
        files=_form(
            file_path,
            include_figures,
            start_page,
            end_page,
            crossref=crossref,
            consolidate=consolidate,
            mode=mode,
            refs=refs,
            ref_seg=ref_seg,
            include_region_meta=include_region_meta,
            include_diagnostics=include_diagnostics,
            enrich_references=enrich_references,
            ocr_mode=ocr_mode,
        ),
        timeout=300,
    )
    if resp.status_code >= 400:
        raise _bibr_error(resp, "extracting the paper", sess.api_key)
    if resp.status_code != 200:
        msg = _status_desc(resp.status_code) or "NA"
        raise RuntimeError(f"Bibr request failed with status code: {resp.status_code}\n{msg}")
    if output_format in ("parquet", "bibr"):
        return _bibr_result(resp, output_format=output_format)
    return _decode_response_bytes(resp)


def _surf_api_url() -> str:
    """The address of metacheck's API on SURF Research Cloud (``.surf_api_url()``): the
    ``SURF_API_URL`` environment variable, when it is not empty."""
    return os.environ.get("SURF_API_URL", "") or SURF_API_URL


def _surf_isalive(api_url: str | None = None, error: bool = True) -> bool:
    """Port of ``R/import-bibr.R::.surf_isalive()``: can metacheck's API on SURF Research
    Cloud convert PDFs?

    Its ``/health`` endpoint answers with ``status`` ``"ok"``, ``bibr`` true when the server's
    bibr is ready, and ``grobid`` ``"local"`` when the server has a Grobid of its own. Its
    ``/convert`` uses that Grobid when bibr is not ready or fails, so the server can convert a
    PDF when either one is there.
    """
    from metacheck import http

    if api_url is None:
        api_url = _surf_api_url()
    failure = None
    try:
        resp = http.request(
            "GET",
            _url_append(api_url, "health"),
            max_tries=3,
            retry_statuses=(429, 503),
            timeout=15,
        )
    except Exception as exc:
        resp, failure = None, str(exc)
    if resp is None:
        if error:
            raise ConnectionError(
                "Connection to the SURF API failed. Please check your connection or the URL: "
                f"{api_url} ({failure or 'Could not connect to server'})"
            )
        return False

    status = resp.status_code
    body = _json_object(resp)
    ready = (
        status == 200
        and body.get("status") == "ok"
        and (body.get("bibr") is True or body.get("grobid") == "local")
    )
    if not ready and error:
        why = (
            f" (HTTP {status})"
            if status != 200
            else " (its bibr is not ready and it has no GROBID of its own)"
        )
        raise RuntimeError(f"The SURF API on {api_url} cannot convert PDFs at the moment{why}")
    return ready


def _bibr_request_surf(file_path: str, api_url: str, timeout: float = 600) -> bytes:
    """Port of ``R/import-bibr.R::.bibr_request_surf()``: convert a PDF with metacheck's API on
    SURF Research Cloud.

    One call to ``/convert``, which answers once bibr is done. A refused or failed conversion
    answers with JSON holding the reason in ``error`` (400 bad upload, 413 too large, 422 bibr
    failed, 429 too many requests, 503 queue full).
    """
    from metacheck import http

    name = Path(file_path).name
    if not grepl(r"(?i)\.pdf$", file_path):
        raise ValueError(
            f"The SURF API converts only PDF files, not {name}; "
            'use backend = "scivrs" or "selfhosted" for DOC and DOCX files.'
        )
    resp = http.request(
        "POST",
        _url_append(api_url, "convert"),
        max_tries=1,
        files=[("file", (name, Path(file_path).read_bytes()))],
        timeout=timeout,
    )
    if resp is None:
        raise ConnectionError(f"Failed to perform HTTP request to {api_url}")
    status = resp.status_code
    if status != 200:
        msg = _json_object(resp).get("error")
        if msg is None:
            msg = _status_desc(status) or "NA"
        logger("convert_bibr", {"file": name, "error": msg})
        raise RuntimeError(f"The SURF API could not convert {name} (HTTP {status}): {msg}")

    # the server saves every upload as input.pdf, so bibr reports that name; put the real one
    # back
    real_name = orjson.dumps(name)
    return bytes(resp.content).replace(b'"file_name":"input.pdf"', b'"file_name":' + real_name, 1)


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    tmp = dest.parent / f".bibr-{uuid.uuid4().hex[:12]}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(tmp, flags, 0o666)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _bibr_save_result(
    contents: bytes,
    file_path: PathLikeStr,
    save_path: PathLikeStr,
    *,
    output_format: str = "json",
) -> str:
    """Port of ``R/import-bibr.R::.bibr_save_result()``: write JSON, Parquet, or ``.bibr``."""
    Path(save_path).mkdir(parents=True, exist_ok=True)
    if output_format == "bibr":
        from metacheck.io.bibr_archive import (
            is_bibr_archive,
            verify_single_paper_archive_bytes,
            write_bibr_archive,
        )

        name = _output_filename(file_path, "bibr")
        out_path = f"{os.fspath(save_path)}/{name}"
        dest = Path(out_path)
        if is_bibr_archive(contents):
            verify_single_paper_archive_bytes(contents)
            _atomic_write_bytes(dest, contents)
            return out_path
        try:
            payload = json.loads(contents.decode("utf-8"))
        except Exception as exc:
            raise ValueError(
                "Cannot save as .bibr archive: response is neither a .bibr archive nor valid JSON."
            ) from exc
        sv = payload.get("schema_version") if isinstance(payload, dict) else None
        pid = payload.get("paper_id") if isinstance(payload, dict) else None
        if (
            not isinstance(payload, dict)
            or not isinstance(sv, str)
            or not sv.startswith(("12.", "13."))
            or not isinstance(pid, str)
            or not pid
        ):
            raise ValueError(
                "Cannot save as .bibr archive: server did not return a .bibr archive or a "
                "bibr 12.x/13.x JSON export."
            )
        write_bibr_archive(payload, dest)
        return out_path
    name = _output_filename(file_path, output_format)
    out_path = f"{os.fspath(save_path)}/{name}"
    Path(out_path).write_bytes(contents)
    return out_path


def _bibr_isalive(
    api_url: str,
    api_key: str | None = "__env__",
    error: bool = True,
) -> bool:
    """Port of ``R/import-bibr.R::.bibr_isalive()``: is a bibr server up and ready?

    ``api_key`` defaults to the ``SCIVRS_API_KEY`` environment variable (an
    empty key still sends an ``Authorization`` header, as in R); ``None``
    sends none. A non-empty key is not sent over plain http to a host other than
    localhost: ``/ready`` is public, so the probe works without it.

    A 401 or 403 means the server is up but refuses the key. Ready means
    ``status == "ready"``. An anonymous ``bibr serve`` answers only that
    (``{"status": "ready"}``: ``checks`` and ``build_sha`` are for authenticated callers,
    as is the platform's ``checks.bibr``), so a ``checks.bibr`` is only held against the
    server when it is there and not ``"ok"`` (metacheck requires it).
    """
    from metacheck import http

    if api_key == "__env__":
        api_key = os.environ.get("SCIVRS_API_KEY", "")
    headers = {} if api_key is None else {"Authorization": f"Bearer {api_key}"}
    withheld = bool(api_key) and not _may_send_token(api_url)
    if withheld:
        headers = {}
    failure = None
    try:
        resp = http.request(
            "GET",
            _url_append(api_url, "ready"),
            max_tries=3,
            retry_statuses=(429, 503),
            headers=headers,
        )
    except Exception as exc:
        resp, failure = None, str(exc)
    if resp is None:
        if error:
            raise ConnectionError(
                "Connection to the BIBR server failed. Please check your connection or the "
                f"URL: {api_url} ({failure or 'Could not connect to server'})"
            )
        return False

    status = resp.status_code
    if status in (401, 403):
        # a server that refuses the key is up: the key is the problem
        if error:
            note = " (it is not sent over plain http)" if withheld else ""
            raise RuntimeError(f"The server is running, but the API key is not valid{note}")
        return False
    if status != 200:
        if error:
            raise RuntimeError(
                f"The BIBR server does not appear up and running on the URL {api_url}. "
                f"Status: {status}"
            )
        return False

    ctype = resp.headers.get("content-type")
    if ctype is None:
        raise ValueError("argument is of length zero")
    if not grepl("json", ctype):
        if error:
            raise RuntimeError("The server is running, but the API key is not valid")
        return False

    body = _json_object(resp)
    checks = body.get("checks")
    if not isinstance(checks, dict):
        checks = {}
    if body.get("status") != "ready" or checks.get("bibr", "ok") != "ok":
        if error:
            raise RuntimeError(f"The server is running, but BIBR is not ready{status}")
        return False
    return True


# ---------------------------------------------------------------------------
# authors
# ---------------------------------------------------------------------------


def _is_character(x: Any) -> bool:
    if isinstance(x, str):
        return True
    if isinstance(x, pd.Series):
        return pd.api.types.is_string_dtype(x.dtype) or all(isinstance(v, str) or _na(v) for v in x)
    if isinstance(x, list | tuple):
        return (
            len(x) > 0
            and all(isinstance(v, str) or _na(v) for v in x)
            and any(isinstance(v, str) for v in x)
        )
    return False


def _paste_na(v: Any) -> str:
    """``as.character()`` of one value as ``paste()`` writes it (``NA`` -> ``"NA"``)."""
    if _na(v):
        return "NA"
    out = as_character(v)
    return "NA" if out is None else str(out)


def _df_column(df: pd.DataFrame, name: str) -> list[Any]:
    """``df$name``: exact column, else a unique partial match (with R's warning)."""
    if name in df.columns:
        return list(df[name])
    hits = [c for c in df.columns if isinstance(c, str) and c.startswith(name)]
    if len(hits) == 1:
        warnings.warn(f"Partial match of '{name}' to '{hits[0]}' in data frame", stacklevel=3)
        return list(df[hits[0]])
    return []


def format_bib_authors(authors: Any) -> Any:
    """Port of ``R/import-bibr.R::format_bib_authors()``: authors as ``"Family, Given; ..."``.

    ``authors`` is a data frame with ``given``/``family`` columns, a
    character vector (joined with ``"; "``), or a list of those (formatted
    one by one). An empty table or ``None`` gives ``None`` (``NA``).
    """
    if isinstance(authors, list | tuple) and not _is_character(authors):
        return [format_bib_authors(a) for a in authors]
    if authors is None or (isinstance(authors, pd.DataFrame) and len(authors) == 0):
        return None
    if _is_character(authors):
        values = [authors] if isinstance(authors, str) else list(authors)
        return "; ".join(_paste_na(v) for v in values)
    if isinstance(authors, dict):
        authors = pd.DataFrame(authors)
    if not isinstance(authors, pd.DataFrame):
        raise TypeError("$ operator is invalid for atomic vectors")
    # paste(family, given, sep = ", ", collapse = "; "): a missing column is
    # a zero-length vector, which paste() recycles as ""
    family = _df_column(authors, "family")
    given = _df_column(authors, "given")
    n = max(len(family), len(given))
    if n == 0:
        return ""
    fam = [_paste_na(v) for v in family] or [""]
    giv = [_paste_na(v) for v in given] or [""]
    return "; ".join(f"{fam[i % len(fam)]}, {giv[i % len(giv)]}" for i in range(n))
