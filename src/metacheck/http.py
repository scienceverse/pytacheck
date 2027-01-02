"""Shared HTTP layer (port of ``.batch_query()`` in ``R/utils.R`` and httr2 defaults).

Every network call in pytacheck goes through this module so that all
clients share:

* one pooled ``httpx.Client`` (HTTP/2, redirects followed, a descriptive
  User-Agent carrying the contact email set with :func:`metacheck.email`);
* httr2-style retries: up to 5 tries on 429/500/502/503/504 and on
  connection failures, jittered exponential backoff, ``Retry-After`` honoured;
* per-host rate-limit memory: a 429 (or any retried status that says the
  bucket is empty, ``RateLimit-Remaining: 0``) with ``RateLimit-Reset`` /
  ``X-RateLimit-Reset`` / ``Retry-After`` makes later requests to that host
  wait for the stated reset instead of rediscovering the limit; a wait of
  more than 5 s is announced;
* streamed bodies (``sink``): a download to disk goes through the same
  retries, and a connection that drops mid-body is a failed try;
* :func:`skip_on_api_limit`: give up immediately on a rate limit instead of
  waiting (metacheck's ``metacheck.skip_on_api_limit`` option);
* :func:`longest_wait`: wait at most some seconds for a host's rate limit (the
  API server uses it);
* optional token-bucket throttling per host (:class:`Throttle`);
* :func:`resp_json`: a JSON body, parsed with :func:`metacheck._json.loads`.

Set ``PYTACHECK_NO_SLEEP=1`` to disable courtesy delays and backoff sleeps
(the test suite does).
"""

from __future__ import annotations

import contextlib
import email.utils
import functools
import hashlib
import ipaddress
import math
import random
import socket
import threading
import time
import warnings
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError, as_completed
from contextvars import ContextVar, copy_context
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar, cast
from urllib.parse import urlsplit

from metacheck._env import env_get
from metacheck._logging import get_logger

if TYPE_CHECKING:
    import httpx

__all__ = [
    "RETRY_STATUSES",
    "RateLimited",
    "Throttle",
    "UnsafeURLError",
    "batch_query",
    "check_interrupt",
    "check_public_url",
    "client",
    "client_for",
    "close_client",
    "host_reset_at",
    "interruptible",
    "longest_wait",
    "rate_limit_key",
    "request",
    "resp_json",
    "safe_request",
    "skip_on_api_limit",
    "sleep",
]

LOG = get_logger("http")
RETRY_STATUSES = (429, 500, 502, 503, 504)

_client: httpx.Client | None = None
_client_h1: httpx.Client | None = None
#: Hosts that reset HTTP/2 streams when several requests share one connection (seen on OSF with
#: 4 or more at once: instant ``ReadError``). Their requests use an HTTP/1.1 client instead.
_H1_HOSTS = ("osf.io",)
_client_lock = threading.Lock()
_skip_limit: ContextVar[bool] = ContextVar("pytacheck_skip_on_api_limit", default=False)
#: The most seconds to wait for a host's rate limits (None: no limit), and, per host, the
#: latest reset that is waited for and the seconds all its waits take. Set per context by
#: :func:`longest_wait`.
_longest_wait: ContextVar[tuple[float, dict[str, tuple[float, float]], threading.Lock] | None] = (
    ContextVar("pytacheck_longest_wait", default=None)
)
#: Called before each request, each downloaded chunk and during waits; it raises to end them.
#: Set per context by :func:`interruptible`, so an application can stop one running job.
_interrupt: ContextVar[Callable[[], None] | None] = ContextVar("pytacheck_interrupt", default=None)
_host_reset: dict[str, float] = {}
_reset_lock = threading.Lock()
_host_slots: dict[str, threading.BoundedSemaphore] = {}
_slots_lock = threading.Lock()


#: Per-host concurrency caps across nested pools. Crossref enforces
#: ``x-concurrency-limit: 3`` in the polite pool; DataCite allows ~3.3 req/s
#: (1000/5min identified); OSF resets HTTP/2 connections above 4; doi.org's
#: handle proxy easily handles 16 concurrent HTTP/2 streams; other hosts
#: default to 8.
_HOST_SLOTS: dict[str, int] = {
    "api.crossref.org": 3,
    "api.datacite.org": 3,
    "api.osf.io": 4,
    "doi.org": 16,
}


@contextlib.contextmanager
def _host_slot(host: str) -> Iterator[None]:
    """Bound requests per origin across nested pools; retry sleeps hold no slot."""
    with _slots_lock:
        slots = _host_slots.get(host)
        if slots is None:
            slots = threading.BoundedSemaphore(_HOST_SLOTS.get(host, 8))
            _host_slots[host] = slots
    while not slots.acquire(timeout=0.25):
        check_interrupt()
    try:
        check_interrupt()
        yield
    finally:
        slots.release()


class _RequestMemo:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.pending: dict[str, Future[Any]] = {}
        self.pubpeer: dict[str, dict[str, Any]] = {}


def _is_real_transport(url: str, session: httpx.Client | None = None) -> bool:
    """Return True when *url* will hit a real HTTP/loopback transport (not respx/mocks)."""
    try:
        import httpcore
        import httpx

        if request is not _NATIVE_REQUEST:
            return False
        pool_handler = getattr(httpcore.ConnectionPool, "handle_request", None)
        if pool_handler is None or not getattr(pool_handler, "__module__", "").startswith(
            "httpcore"
        ):
            return False
        handler = getattr(httpx.HTTPTransport, "handle_request", None)
        if handler is None or not getattr(handler, "__module__", "").startswith("httpx"):
            return False
        c = session if session is not None else client_for(url)
        return isinstance(getattr(c, "_transport", None), httpx.HTTPTransport)
    except Exception:
        return False


def _session_pubpeer_get(doi: str) -> dict[str, Any] | None:
    memo = _REQUEST_MEMO.get()
    if memo is None or not doi:
        return None
    k = doi.lower()
    with memo.lock:
        return memo.pubpeer.get(k)


def _session_pubpeer_put(entries: dict[str, dict[str, Any]], max_entries: int = 16384) -> None:
    memo = _REQUEST_MEMO.get()
    if memo is None or not entries:
        return
    with memo.lock:
        if len(memo.pubpeer) >= max_entries:
            memo.pubpeer.clear()
        for k, v in entries.items():
            memo.pubpeer[k.lower()] = v


_REQUEST_MEMO: ContextVar[_RequestMemo | None] = ContextVar("metacheck_request_memo", default=None)
_P = ParamSpec("_P")
_R = TypeVar("_R")


@contextlib.contextmanager
def _request_session() -> Iterator[None]:
    """Share successful metadata GET/HEAD requests within one repository listing.

    Concurrent callers of the same request share the in-flight work too. The
    key includes headers, client identity and retry arguments; bodies streamed
    to disk are never retained. Failures are removed so a later call can retry.
    """
    if _REQUEST_MEMO.get() is not None:
        yield
        return
    token = _REQUEST_MEMO.set(_RequestMemo())
    try:
        yield
    finally:
        _REQUEST_MEMO.reset(token)


#: Request kwargs that only affect pacing/retries/timeouts, not the HTTP
#: response returned for a successful 2xx GET/HEAD.
_MEMO_IGNORED_KWARGS = frozenset(
    {
        "cache",
        "throttle",
        "timeout",
        "max_tries",
        "retry_statuses",
        "is_transient",
        "retry_on_failure",
        "on_reset",
        "raise_errors",
    }
)


def _memo_key(method: str, url: str, kwargs: dict[str, Any]) -> str:
    """Canonical in-memory deduplication key for a GET/HEAD request."""
    items: list[tuple[str, Any]] = []
    for k in sorted(kwargs):
        if k in _MEMO_IGNORED_KWARGS:
            continue
        v = kwargs[k]
        if isinstance(v, dict):
            # Normalise header/param dicts so key order (and header case) do not miss the memo.
            if k == "headers":
                v = tuple(sorted((str(hk).lower(), hv) for hk, hv in v.items()))
            else:
                v = tuple(sorted((str(pk), pv) for pk, pv in v.items()))
        items.append((k, v))
    return repr((method.upper(), url, tuple(items), skipping_api_limits()))


def _memoize_requests(func: Callable[_P, _R]) -> Callable[_P, _R]:
    send = cast("Callable[..., Any]", func)

    @functools.wraps(func)
    def memoized(method: str, url: str, **kwargs: Any) -> Any:
        memo = _REQUEST_MEMO.get()
        if (
            memo is None
            or kwargs.get("cache") is False
            or method.upper() not in ("GET", "HEAD")
            or kwargs.get("sink") is not None
            or kwargs.get("resend_headers")
        ):
            return send(method, url, **kwargs)
        check_interrupt()
        # repr is used only as an in-memory key, never logged or persisted.
        key = _memo_key(method, url, kwargs)
        with memo.lock:
            future = memo.pending.get(key)
            owner = future is None
            if future is None:
                future = Future()
                memo.pending[key] = future
        if not owner:
            while True:
                check_interrupt()
                try:
                    return future.result(timeout=0.25)
                except TimeoutError:
                    if future.done():  # the request itself raised TimeoutError
                        raise
        try:
            response = send(method, url, **kwargs)
        except BaseException as exc:
            with memo.lock:
                memo.pending.pop(key, None)
            future.set_exception(exc)
            raise
        cacheable = response is not None and 200 <= response.status_code < 300
        if (
            cacheable
            and method.upper() != "HEAD"
            and _is_json_type(response.headers.get("content-type", "").split(";", 1)[0].strip())
        ):
            try:
                resp_json(response, check_type=False)
            except ValueError:
                cacheable = False  # a truncated JSON body must be requested again
        if not cacheable:
            with memo.lock:
                memo.pending.pop(key, None)
        future.set_result(response)
        return response

    return cast("Callable[_P, _R]", memoized)


@contextlib.contextmanager
def interruptible(check: Callable[[], None]) -> Iterator[None]:
    """Run a block whose requests and waits call *check*; *check* raises to end them.

    Threads started with ``copy_context()`` (as the library's own pools are) inherit it.
    """
    token = _interrupt.set(check)
    try:
        yield
    finally:
        _interrupt.reset(token)


def check_interrupt() -> None:
    """Raise what the enclosing :func:`interruptible` block's check raises (else nothing)."""
    check = _interrupt.get()
    if check is not None:
        check()


def sleep(seconds: float) -> None:
    """``Sys.sleep()`` that the test suite can switch off (``PYTACHECK_NO_SLEEP``).

    Inside :func:`interruptible` it wakes every quarter second to look for an interrupt.
    """
    if seconds > 0 and not env_get("NO_SLEEP"):
        if _interrupt.get() is None:
            time.sleep(seconds)
            return
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            check_interrupt()
            time.sleep(min(left, 0.25))
        check_interrupt()


def _user_agent() -> str:
    from metacheck._version import __version__
    from metacheck.config import email

    contact = email()
    mail = f"; mailto:{contact}" if contact else ""
    return f"pytacheck/{__version__} (+https://github.com/scienceverse/pytacheck{mail})"


def client() -> httpx.Client:
    """The shared, pooled HTTP client (created on first use)."""
    global _client
    with _client_lock:
        if _client is None or _client.is_closed:
            import httpx

            _client = httpx.Client(
                http2=True,
                follow_redirects=True,
                timeout=httpx.Timeout(60.0, connect=20.0),
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
                headers={"User-Agent": _user_agent()},
            )
        return _client


def client_for(url: str) -> httpx.Client:
    """The shared client for *url*: HTTP/1.1 for the hosts in ``_H1_HOSTS``, else :func:`client`."""
    global _client_h1
    host = urlsplit(url).hostname or ""
    if not any(host == h or host.endswith(f".{h}") for h in _H1_HOSTS):
        return client()
    with _client_lock:
        if _client_h1 is None or _client_h1.is_closed:
            import httpx

            _client_h1 = httpx.Client(
                http2=False,
                follow_redirects=True,
                timeout=httpx.Timeout(60.0, connect=20.0),
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
                headers={"User-Agent": _user_agent()},
            )
        return _client_h1


def close_client() -> None:
    """Close the shared clients (new ones are created on next use)."""
    global _client, _client_h1
    with _client_lock:
        for c in (_client, _client_h1):
            if c is not None:
                c.close()
        _client = _client_h1 = None


@contextlib.contextmanager
def skip_on_api_limit(enabled: bool = True) -> Iterator[None]:
    """Within this block, a rate-limited request returns at once instead of waiting."""
    token = _skip_limit.set(enabled)
    try:
        yield
    finally:
        _skip_limit.reset(token)


def skipping_api_limits() -> bool:
    """Whether :func:`skip_on_api_limit` is active."""
    return _skip_limit.get()


@contextlib.contextmanager
def longest_wait(seconds: float) -> Iterator[None]:
    """Within this block, a host's rate limits are waited for at most *seconds* in all; a reset
    that needs more ends the request at once, as under :func:`skip_on_api_limit`."""
    token = _longest_wait.set((seconds, {}, threading.Lock()))
    try:
        yield
    finally:
        _longest_wait.reset(token)


def _max_retry_wait() -> float:
    """Port of ``.max_retry_wait()``: the longest wait, in seconds, that a service may ask for.

    OpenAlex, whose budget starts again at midnight UTC, can ask for hours, and a run stood still
    for that time without a message. ``options(metacheck.max_retry_wait = )``, 300 by default.
    """
    from metacheck._values import as_float
    from metacheck.utils import get_option

    wait = as_float(get_option("metacheck.max_retry_wait", 300))
    return 300.0 if wait is None or math.isnan(wait) or wait < 0 else wait


#: the hosts that asked for a longer wait, with the time at which it ends, so that the message is
#: given once and not for every request
_LONG_WAIT_TOLD: dict[str, float] = {}


def skips_wait(host: str, reset: float, most: float = math.inf) -> bool:
    """Whether a request to *host* gives up instead of waiting until *reset* (epoch seconds).

    Without :func:`skip_on_api_limit` and :func:`longest_wait`, a wait of over *most* seconds is
    not waited for, and a message says so, once for each host until its wait is over.
    """
    if skipping_api_limits():
        return True
    limit = _longest_wait.get()
    if limit is None:
        now = time.time()
        if reset - now <= most:
            return False
        if _LONG_WAIT_TOLD.get(host, 0.0) < now:
            _LONG_WAIT_TOLD[host] = reset
            from metacheck.utils import message

            message(
                f"{host} refused a request and asks to wait {_format_wait_duration(reset - now)}; "
                "not waited for, so this information is missing (to wait up to n seconds, set "
                "options(metacheck.max_retry_wait = n))."
            )
        return True
    most, waits, lock = limit
    announce = False
    with lock:
        latest, waited = waits.get(host, (0.0, 0.0))
        # what this reset adds to the waits that are under way or done
        more = reset - max(latest, time.time())
        if more <= 0:
            return False
        if waited + more <= most:
            waits[host] = (reset, waited + more)
            return False
        if waited < math.inf:  # said once: a check can ask for many links of one host
            waits[host] = (latest, math.inf)
            announce = True
    if announce:
        _announce_no_wait(host, reset, most)
    return True


def _parse_reset(resp: httpx.Response) -> float | None:
    """Absolute time (epoch seconds) at which a rate-limited host resets."""
    now = time.time()
    for name in ("RateLimit-Reset", "X-RateLimit-Reset", "Retry-After"):
        value = resp.headers.get(name)
        if not value:
            continue
        value = value.strip()
        try:
            number = float(value)
        except ValueError:
            parsed = email.utils.parsedate_to_datetime(value) if name == "Retry-After" else None
            if parsed is not None:
                return parsed.timestamp()
            continue
        # epoch timestamps are large; small numbers are delta-seconds
        return number if number > 1e9 else now + number
    return None


def _exhausted(resp: httpx.Response) -> bool:
    """Whether a response says the rate-limit bucket is empty (``RateLimit-Remaining: 0``)."""
    remaining = resp.headers.get("RateLimit-Remaining") or resp.headers.get("X-RateLimit-Remaining")
    try:
        return remaining is not None and float(remaining) == 0
    except ValueError:
        return False


def _format_wait_duration(seconds: float) -> str:
    """Port of ``R/repo-download.R::.format_wait_duration()``: ``47s``, ``12.3 min``, ``1.4 hours``."""
    if seconds < 60:
        return f"{math.ceil(seconds)}s"
    if seconds < 3600:
        return f"{seconds / 60:.1f} min"
    return f"{seconds / 3600:.1f} hours"


def _announce_wait(host: str, seconds: float) -> None:
    """Say, unless quiet, that a wait of over 5 s for *host*'s rate-limit reset begins."""
    if seconds > 5:
        from metacheck.utils import message

        message(
            f"Rate limit reached from {host}; waiting {_format_wait_duration(seconds)} for the "
            "host's own reset before retrying (Ctrl+C to stop, or use skip_on_api_limit = "
            "TRUE to skip this file instead of waiting)."
        )


#: the setting whose token gets a higher limit, for the hosts where one does
_TOKEN_NAMES = {"api.osf.io": "OSF_PAT", "api.github.com": "GITHUB_PAT_GITHUB_COM"}
#: the headers that hold a key for a host
_KEY_HEADERS = ("authorization", "private-token", "x-api-key", "x-dataverse-key")


def _announce_no_wait(host: str, reset: float, most: float) -> None:
    """Log that *host* is not asked because its rate limit resets too late."""
    token = _TOKEN_NAMES.get(host)
    LOG.warning(
        "Rate limit reached from %s, which resets at %s. Checks wait at most %s for it, so it is "
        "not asked again until then.%s",
        host,
        time.strftime("%H:%M:%S", time.localtime(reset)),
        _format_wait_duration(most),
        f" A token in {token} gives a higher limit." if token else "",
    )


def rate_limit_key(host: str, key: str | None = None) -> str:
    """Per-credential rate-limit bucket key for *host* (raw *host* when *key* is empty).

    Hashes *key* so distinct API keys on the same host never share rate-limit resets and raw
    secrets never appear in the reset table.
    """
    if not host or not key:
        return host
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return f"{host} {digest}"


def _limited_as(host: str, headers: Mapping[str, str] | None) -> str:
    """What a reset of *host* is kept under: the host, and the key sent to it, if any. A limit
    that was reached without a key, or with another one, says nothing about this one."""
    keys = [v for k, v in (headers or {}).items() if k.lower() in _KEY_HEADERS]
    return rate_limit_key(host, repr(keys)) if keys else host


def host_reset_at(host: str) -> float | None:
    """When a host we have been rate-limited by resets (epoch seconds), if known. For requests
    with a key, *host* is what :func:`_limited_as` gives."""
    with _reset_lock:
        reset = _host_reset.get(host)
    if reset is not None and reset <= time.time():
        with _reset_lock:
            _host_reset.pop(host, None)
        return None
    return reset


def _record_reset(host: str, reset: float) -> None:
    with _reset_lock:
        _host_reset[host] = max(reset, _host_reset.get(host, 0.0))


def _backoff(attempt: int) -> float:
    """httr2's default: a random wait between 1 and 2^attempt seconds, capped at 60."""
    return round(min(random.uniform(1, 2**attempt), 60), 1)  # noqa: S311 - jitter, not crypto


def _parse_interval_s(raw: str | None) -> float | None:
    """Parse a Crossref-style interval header (e.g. ``'1s'``, ``'500ms'``, ``'60'``)."""
    if not raw:
        return None
    s = raw.strip().lower()
    try:
        if s.endswith("ms"):
            val = float(s[:-2]) / 1000.0
        elif s.endswith("s"):
            val = float(s[:-1])
        else:
            val = float(s)
    except ValueError:
        return None
    return val if val > 0 else None


class Throttle:
    """A token bucket shared by all requests to a host (``httr2::req_throttle``).

    Reserves slots smoothly without thundering-herd wakeups, and adapts gently
    downward when a server advertises a lower rate or nearly empty bucket via
    standard ``RateLimit-*`` / ``X-Rate-Limit-*`` headers.
    """

    def __init__(self, capacity: float, fill_time_s: float = 1.0) -> None:
        self.rate = capacity / fill_time_s
        self.capacity = capacity
        self._host_rate: dict[str, float] = {}
        self._tokens: dict[str, float] = {}
        self._stamp: dict[str, float] = {}
        self._lock = threading.Lock()

    def _rate_for(self, host: str) -> float:
        return self._host_rate.get(host, self.rate)

    def acquire(self, host: str) -> None:
        with self._lock:
            now = time.monotonic()
            rate = self._rate_for(host)
            tokens = self._tokens.get(host, self.capacity)
            tokens = min(self.capacity, tokens + (now - self._stamp.get(host, now)) * rate)
            self._stamp[host] = now
            tokens -= 1.0
            self._tokens[host] = tokens
            wait = 0.0 if tokens >= 0.0 else (-tokens) / rate
        if wait > 0.0:
            target = now + wait
            try:
                while True:
                    sleep(wait)
                    if env_get("NO_SLEEP"):
                        return
                    wait = target - time.monotonic()
                    if wait <= 0.0:
                        return
            except BaseException:
                with self._lock:
                    self._tokens[host] = min(self.capacity, self._tokens.get(host, 0.0) + 1.0)
                raise

    def observe(self, host: str, resp: httpx.Response) -> None:
        """Use response rate-limit headers to pace down smoothly before hitting 429."""
        headers = resp.headers
        # Crossref-style advertised rate: X-Rate-Limit-Limit + X-Rate-Limit-Interval
        lim_raw = headers.get("X-Rate-Limit-Limit")
        int_raw = headers.get("X-Rate-Limit-Interval")
        if lim_raw and int_raw:
            try:
                lim = float(lim_raw.strip())
            except ValueError:
                lim = 0.0
            interval = _parse_interval_s(int_raw)
            if lim > 0 and interval is not None:
                advertised = lim / interval
                with self._lock:
                    # Never exceed the caller's configured ceiling; only slow down if tighter.
                    if advertised < self._rate_for(host):
                        self._host_rate[host] = max(0.1, advertised)
                        now = time.monotonic()
                        cur = self._tokens.get(host, self.capacity)
                        self._stamp.setdefault(host, now)
                        self._tokens[host] = min(cur, lim)
        # Standard remaining-bucket hint: if only 0-1 requests remain before reset, drain tokens
        rem_raw = headers.get("RateLimit-Remaining") or headers.get("X-RateLimit-Remaining")
        if rem_raw is not None:
            try:
                remaining = float(rem_raw.strip())
            except ValueError:
                return
            if remaining <= 1.0:
                reset = _parse_reset(resp)
                if reset is not None:
                    delta = reset - time.time()
                    if 0.0 < delta <= 30.0:
                        with self._lock:
                            rate = self._rate_for(host)
                            needed = -delta * rate
                            now = time.monotonic()
                            cur = self._tokens.get(host, self.capacity)
                            cur = min(
                                self.capacity,
                                cur + (now - self._stamp.get(host, now)) * rate,
                            )
                            self._stamp[host] = now
                            self._tokens[host] = min(cur, needed)


class RateLimited(Exception):
    """:func:`request` (with ``raise_errors``) gave up before sending anything.

    The host is known to be rate-limited and :func:`skip_on_api_limit` is active.
    """


class UnsafeURLError(ValueError):
    """A URL points to (or redirects/resolves to) a private, loopback, link-local or local host."""


#: IPv6 prefixes that embed an IPv4 address in their low 32 bits
_EMBEDS_IPV4 = (
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("::ffff:0:0:0/96"),
    ipaddress.IPv6Network("::/96"),
)
#: deprecated site-local IPv6 (never globally routed)
_SITE_LOCAL = ipaddress.IPv6Network("fec0::/10")


def _is_public_ip(address: str) -> bool:
    """Whether *address* is globally routable (blocking loopback, private, link-local,
    cloud-metadata, multicast, unspecified and reserved ranges)."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _SITE_LOCAL:
            return False
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None:
            ip = ip.sixtofour
        elif ip.teredo is not None:
            return _is_public_ip(str(ip.teredo[0])) and _is_public_ip(str(ip.teredo[1]))
        elif any(ip in net for net in _EMBEDS_IPV4):
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFF_FFFF)
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_unspecified
        and not ip.is_reserved
    )


def _parse_ip_literal(host: str) -> str | None:
    """Parse *host* as an IPv4/IPv6 literal (including decimal/hex/octal IPv4), else ``None``."""
    bare = host.split("%", 1)[0]
    try:
        return str(ipaddress.ip_address(bare))
    except ValueError:
        pass
    try:
        return socket.inet_ntoa(socket.inet_aton(bare))
    except OSError:
        return None


def check_public_url(
    url: str, *, resolve: bool = True, allow_unresolved_mock: bool = False
) -> None:
    """Raise :class:`UnsafeURLError` unless *url* is an ``http``/``https`` URL on a public host.

    Blocks loopback, private, link-local / cloud-metadata, multicast, unspecified, reserved IPs,
    and ``localhost`` / ``.local`` / ``.internal`` hostnames. When *resolve* is true, resolves
    hostnames via :func:`socket.getaddrinfo` and validates every returned IP address.
    """
    try:
        parts = urlsplit(str(url))
        scheme = parts.scheme.lower()
        raw_host = (parts.hostname or "").lower().rstrip(".")
        host = raw_host.encode("idna").decode("ascii") if raw_host else ""
        port = parts.port
    except (ValueError, UnicodeError):
        raise UnsafeURLError(f"Invalid URL: {url}") from None
    if scheme not in ("http", "https") or not host:
        raise UnsafeURLError(f"Refused non-HTTP(S) or hostless URL: {url}")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise UnsafeURLError(f"Refused local URL: {url}")
    ip_lit = _parse_ip_literal(host)
    if ip_lit is not None:
        if not _is_public_ip(ip_lit):
            raise UnsafeURLError(f"Refused private or non-public IP URL: {url}")
        return
    if not resolve:
        return
    try:
        infos = socket.getaddrinfo(
            host, port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM
        )
    except OSError as exc:
        if allow_unresolved_mock:
            return
        raise UnsafeURLError(f"Could not resolve host for URL: {url}") from exc
    if not infos:
        raise UnsafeURLError(f"Host resolved to no addresses for URL: {url}")
    for info in infos:
        addr = str(info[4][0])
        if not _is_public_ip(addr):
            raise UnsafeURLError(
                f"Refused URL resolving to private or non-public address ({addr}): {url}"
            )


def _send(
    session: httpx.Client,
    method: str,
    url: str,
    kwargs: dict[str, Any],
    *,
    stream: bool,
    resend_headers: bool,
    block_private: bool = False,
    resolve_dns: bool = True,
) -> httpx.Response:
    """One request. With *stream* the body is left unread; with *resend_headers* every
    redirect hop is sent the original headers, a token included (httpx drops
    ``Authorization`` when a redirect leaves the origin); with *block_private* every hop
    and redirect target is validated with :func:`check_public_url` before sending."""
    if not stream and not block_private:
        return session.request(method, url, **kwargs)
    kwargs = dict(kwargs)
    follow = kwargs.pop("follow_redirects", True)
    auth = {"auth": kwargs.pop("auth")} if "auth" in kwargs else {}
    req = session.build_request(method, url, **kwargs)
    hop_kwargs = {k: v for k, v in kwargs.items() if k != "params"}
    for hop in range(20):
        check_interrupt()
        if block_private:
            check_public_url(str(req.url), resolve=resolve_dns)
        resp = session.send(
            req,
            stream=stream or block_private,
            follow_redirects=follow and not resend_headers and not block_private,
            **auth,
        )
        should_step = (
            (resend_headers or block_private)
            and follow
            and resp.is_redirect
            and resp.next_request is not None
            and hop < 19
        )
        if not should_step:
            if block_private and not stream:
                try:
                    resp.read()
                finally:
                    resp.close()
            return resp
        next_req = resp.next_request
        assert next_req is not None
        next_url = str(next_req.url)
        resp.close()
        if block_private:
            check_public_url(next_url, resolve=resolve_dns)
        if resend_headers:
            if resp.status_code == 303:
                method = "GET"
            req = session.build_request(method, next_url, **hop_kwargs)
        else:
            req = next_req
    return resp


@_memoize_requests
def request(
    method: str,
    url: str,
    *,
    max_tries: int = 5,
    retry_statuses: Sequence[int] = RETRY_STATUSES,
    is_transient: Callable[[httpx.Response], bool] | None = None,
    retry_on_failure: bool = True,
    throttle: Throttle | None = None,
    http: httpx.Client | None = None,
    sink: Callable[[httpx.Response], None] | None = None,
    resend_headers: bool = False,
    block_private: bool = False,
    raise_errors: bool = False,
    on_reset: Callable[[str, float], None] | None = None,
    long_waits: bool = False,
    backoff: Callable[[int], float] | None = None,
    cache: bool = True,
    **kwargs: Any,
) -> httpx.Response | None:
    """Send a request with metacheck's retry policy.

    Returns the final response (including error statuses, which are not
    raised), or ``None`` after a connection-level failure on every try, or
    when the host is known to be rate-limited and :func:`skip_on_api_limit`
    is active (or the reset is later than :func:`longest_wait` allows). ``kwargs`` go to
    :meth:`httpx.Client.request`. A wait of over 5 minutes (``options(metacheck.max_retry_wait)``)
    is not waited for, unless *long_waits* (a file download): the refusal is then the answer.

    A response is retried when its status is in *retry_statuses*, or, with
    *is_transient*, when that function says so (it replaces the list). A
    connection failure is retried too, unless *retry_on_failure* is false
    (httr2's ``req_retry(retry_on_failure =)``). *backoff* gives the seconds to wait
    after try *n* (default: :func:`_backoff`). A 429, or a retried status
    that says the bucket is empty (GitHub answers 403), makes the host's
    stated reset the wait, remembered for every later request to the host;
    under :func:`skip_on_api_limit` it ends the request at once.

    With *sink* the body is streamed: once a response is not one to retry,
    ``sink(response)`` reads it (``iter_bytes()``; or not at all, to leave an
    unwanted body unread). A connection that drops while it does is a failed
    try like any other, so *sink* must start over on a new try (a download
    writes to a temporary file, as
    :func:`metacheck.archives._atomic.atomic_write` does); any other
    exception it raises ends the request. The returned response is closed
    and its body not kept unless *sink* read it; a response that is retried
    or given up on is closed unread. *resend_headers* sends every redirect
    hop the original headers (an OSF or Zenodo token goes on to their storage
    hosts).

    *on_reset* is called with the host and the epoch seconds of a reset the host
    announces (a 429, or an exhausted bucket), as soon as it is learned.

    With *raise_errors* a connection failure on the last try raises its
    :mod:`httpx` exception, and a request that is not sent because the host is
    known to be rate-limited raises :class:`RateLimited`, instead of
    returning ``None``.
    """
    import httpx

    del cache  # consumed by _memoize_requests wrapper
    wait = backoff or _backoff
    host = urlsplit(url).hostname or ""
    limited = _limited_as(host, kwargs.get("headers"))
    session = http or client_for(url)
    # Only perform live DNS resolution when using a real network transport; offline
    # mock/replay transports (respx, parity harness) still enforce scheme, local-name,
    # and IP-literal checks on every hop without leaking real DNS lookups.
    resolve_dns = _is_real_transport(url, session) if block_private else False
    if block_private:
        check_public_url(url, resolve=resolve_dns)
    stream = sink is not None or resend_headers
    retry = is_transient or (lambda r: r.status_code in retry_statuses)
    most = math.inf if long_waits else _max_retry_wait()
    resp: httpx.Response | None = None
    attempt = 0
    while attempt < max_tries:
        check_interrupt()
        reset = host_reset_at(limited)
        if reset is not None:
            if skips_wait(host, reset, most):
                if resp is None and raise_errors:
                    raise RateLimited(f"{host} is rate-limited and waiting was skipped")
                return resp
            _announce_wait(host, reset - time.time())
            sleep(reset - time.time())
        if throttle is not None:
            throttle.acquire(host)
        response_reset = None
        try:
            with _host_slot(host):
                # A request ahead of this one may have exhausted the quota while
                # it waited for a slot. Wait outside the slot, without spending
                # a retry attempt. NO_SLEEP retains the test suite's time bypass.
                queued_reset = host_reset_at(limited)
                if (
                    env_get("NO_SLEEP")
                    and queued_reset is not None
                    and not skips_wait(host, queued_reset, most)
                ):
                    queued_reset = None
                if queued_reset is None:
                    attempt += 1
                    resp = _send(
                        session,
                        method,
                        url,
                        kwargs,
                        stream=stream,
                        resend_headers=resend_headers,
                        block_private=block_private,
                        resolve_dns=resolve_dns,
                    )
                    if throttle is not None:
                        throttle.observe(host, resp)
                    if not retry(resp):
                        try:
                            if sink is not None:
                                sink(resp)
                            elif stream:
                                resp.read()
                        finally:
                            if stream:
                                resp.close()
                        return resp
                    if resp.status_code == 429 or _exhausted(resp):
                        response_reset = _parse_reset(resp)
                        if response_reset is not None:
                            # publish before releasing the slot
                            _record_reset(limited, response_reset)
                            if on_reset is not None:
                                on_reset(host, response_reset)
        except (httpx.TransportError, httpx.TimeoutException):
            if attempt == max_tries or not retry_on_failure:
                if raise_errors:
                    raise
                return None
            sleep(wait(attempt))
            continue
        if queued_reset is not None:
            if skips_wait(host, queued_reset, most):
                if resp is None and raise_errors:
                    raise RateLimited(f"{host} is rate-limited and waiting was skipped")
                return resp
            _announce_wait(host, queued_reset - time.time())
            sleep(queued_reset - time.time())
            continue
        assert resp is not None  # a wire attempt completed; queued waits continued above
        if stream:
            resp.close()
        if (resp.status_code == 429 or _exhausted(resp)) and skipping_api_limits():
            return resp
        if attempt == max_tries:
            return resp
        if response_reset is None:  # a remembered reset is waited for at the top
            sleep(wait(attempt))
    return resp


_NATIVE_REQUEST = request


def safe_request(method: str, url: str, **kwargs: Any) -> httpx.Response | None:
    """Like :func:`request`, with SSRF protection (``block_private=True``) on initial URL
    and every redirect hop. For untrusted URLs extracted from papers and supplements."""
    return request(method, url, block_private=True, **kwargs)


def unread_reason(resp: httpx.Response | None, gone: Collection[int] = (404, 410)) -> str:
    """Why a record could not be read, from the archive's answer (port of ``.unread_reason()``).

    ``"unfound"`` when the archive says that it has no such record (a status in *gone*),
    ``"unreachable"`` when there was no answer, and otherwise the status (``"HTTP 403"``), because
    an archive that refuses a request or is out of order says nothing about the record. All of
    these were ``"unfound"``: with Harvard Dataverse offline (December 2026, every request answered
    403 by its status page) each of its datasets was reported as one that could not be found
    (metacheck #974).
    """
    if resp is None:
        return "unreachable"
    return "unfound" if resp.status_code in gone else f"HTTP {resp.status_code}"


def unread_warning(what: str, reason: str, where: str | None = None, stacklevel: int = 2) -> None:
    """The warning that goes with :func:`unread_reason` (port of ``.unread_warning()``).

    *what* names the record and *where* the archive.
    """
    archive = where if where is not None else "the archive"
    if reason == "unfound":
        text = " could not be found" + (f" on {where}" if where is not None else "")
    elif reason == "unreachable":
        text = f" could not be read: {archive} did not answer"
    elif reason == "parse_error":
        text = f" could not be read: the answer of {archive} was not in the expected form"
    else:
        text = (
            f" could not be read: {archive} answered {reason}, which does not mean that the "
            "record does not exist"
        )
    warnings.warn(f"{what}{text}", stacklevel=stacklevel + 1)


def _is_json_type(media_type: str) -> bool:
    """``application/json`` or a ``+json`` suffix (``application/vnd.api+json``), in any case."""
    kind, _, subtype = media_type.lower().partition("/")
    return bool(kind) and ((kind, subtype) == ("application", "json") or subtype.endswith("+json"))


def resp_json(resp: httpx.Response, *, check_type: bool = True) -> Any:
    """The JSON body of a response (httr2's ``resp_body_json()``).

    With *check_type*, the media type must be ``application/json`` or end in
    ``+json`` (compared case-insensitively, as media types are). The body is
    read as UTF-8 by :func:`metacheck._json.loads`. Raises ``ValueError`` for
    another media type, an empty body or invalid JSON.
    """
    from metacheck._json import loads

    if check_type:
        media_type = resp.headers.get("content-type", "").split(";", 1)[0].strip()
        if not _is_json_type(media_type):
            got = f"content type {media_type!r}" if media_type else "no content type"
            raise ValueError(f"Expected a JSON response{_from(resp)}, got {got}.")
    if not resp.content:
        raise ValueError(f"The response{_from(resp)} has an empty body.")
    return loads(resp.content)


def _from(resp: httpx.Response) -> str:
    try:
        return f" from {resp.request.url}"
    except RuntimeError:  # a response built without a request
        return ""


def batch_query(
    urls: Sequence[str],
    batch_size: int = 5,
    msg: str | None = "Batch Query",
    delay: float = 0.5,
    accept: str = "application/json",
    req_func: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    throttle_capacity: float | None = None,
    throttle_fill_time_s: float = 1.0,
    timeout_s: float = 60,
    max_tries: int = 5,
) -> list[httpx.Response | None]:
    """``.batch_query()``: GET many URLs politely; results align with *urls*.

    Requests run in batches of *batch_size* (concurrently within a batch,
    with a courtesy *delay* between batches, none after the last). ``req_func`` may modify the
    request arguments (``{"method", "url", "headers", ...}``), e.g. to add
    authentication. Invalid URLs warn and give ``None``.
    """
    if not urls:
        return []
    throttle = Throttle(throttle_capacity, throttle_fill_time_s) if throttle_capacity else None
    specs: list[dict[str, Any] | None] = []
    for url in urls:
        parts = urlsplit(str(url))
        if parts.scheme not in ("http", "https") or not parts.netloc:
            warnings.warn(f"Bad URL: {url}", stacklevel=2)
            specs.append(None)
            continue
        spec: dict[str, Any] = {
            "method": "GET",
            "url": str(url),
            "headers": {"Accept": accept},
            "timeout": timeout_s,
            "max_tries": max_tries,
        }
        specs.append(req_func(spec) if req_func else spec)

    def run(spec: dict[str, Any] | None) -> httpx.Response | None:
        if spec is None:
            return None
        spec = dict(spec)
        return request(spec.pop("method"), spec.pop("url"), throttle=throttle, **spec)

    results: list[httpx.Response | None] = [None] * len(specs)
    progress = _progress(len(specs), msg)
    # Sliding-window pool when paced by a token bucket (Throttle) or delay <= 0:
    # avoids wave barriers (head-of-line blocking on stragglers), avoids double
    # sleeping on throttled calls, and caps thread count on huge batch_size values
    # (e.g. doi_resolves passes batch_size=500). When throttle is None and delay > 0,
    # keep explicit chunk-by-chunk courtesy delays between batches.
    if throttle is not None or delay <= 0:
        valid_idx = [i for i, sp in enumerate(specs) if sp is not None]
        invalid_n = len(specs) - len(valid_idx)
        if invalid_n:
            progress(invalid_n)
        if not valid_idx:
            return results
        target_workers = (
            max(1, math.ceil(throttle_capacity))
            if throttle_capacity is not None
            else max(1, batch_size)
        )
        max_workers = max(1, min(len(valid_idx), target_workers, 32))
        if max_workers == 1:
            for i in valid_idx:
                results[i] = run(specs[i])
                progress(1)
            return results
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = {pool.submit(copy_context().run, run, specs[i]): i for i in valid_idx}
            for fut in as_completed(futs):
                results[futs[fut]] = fut.result()
                progress(1)
        return results

    with ThreadPoolExecutor(max_workers=max(1, min(batch_size, 32))) as pool:
        for start in range(0, len(specs), batch_size):
            idx = list(range(start, min(start + batch_size, len(specs))))
            ctx = [copy_context() for _ in idx]
            futures = [pool.submit(c.run, run, specs[i]) for c, i in zip(ctx, idx, strict=True)]
            for i, fut in zip(idx, futures, strict=True):
                results[i] = fut.result()
            progress(len(idx))
            # between batches only: nothing follows the last one to pace, and
            # a single-URL lookup (every *_info() record) would wait for nothing
            if start + batch_size < len(specs):
                sleep(delay)
    return results


def _progress(total: int, msg: str | None) -> Callable[[int], None]:
    from metacheck.config import verbose

    if msg is None or not verbose() or total < 2:
        return lambda _n: None
    from rich.progress import Progress

    bar = Progress(transient=True)
    task = bar.add_task(msg, total=total)
    bar.start()
    done = 0

    def tick(n: int) -> None:
        nonlocal done
        done += n
        bar.update(task, advance=n)
        if done >= total:
            bar.stop()

    return tick
