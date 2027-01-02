"""REST API (port of metacheck's plumber API, ``inst/plumber``).

Routes, parameters and status codes follow the plumber API:

========================  ====================================================
``GET  /health``           liveness
``GET  /paper/modules``    modules this server can run
``POST /paper/info``       info table (``fields``: comma-separated)
``POST /paper/authors``    author table
``POST /paper/references`` bibliography
``POST /paper/cross-references``  in-text cross-references
``POST /paper/search``     ``text_search()`` (``pattern`` required; ``return``,
                           ``ignore.case``, ``fixed``, ``perl`` optional)
``POST /paper/module``     run one module (``name``); ``key_github``, ``key_osf``, ``key_dryad``,
                           ``key_researchbox``, ``key_gitlab`` and ``key_openalex`` are the sender's
                           own keys, used for this request instead of the server's
``POST /paper/check``      metadata + several modules (``modules``, ``report``, ``engine``,
                           ``chain``, ``report_style``)
``POST /paper/check/batch`` batch check of multiple papers (up to 64 ``file`` uploads) run
                           as a single ``PaperList`` on the Python engine
``POST /package/check``    a data package: ``file`` (a zip or tar) or ``link`` (a repository,
                           unless ``METACHECK_PACKAGE_LINKS=off``), ``engine`` (``python`` | ``r``,
                           default ``python``), ``deadline_seconds``
``POST /package/fetch``    fetch a repository ``link`` under hosted limits without unpacking it,
                           returning the raw archive bytes and ``X-Package-*`` source headers;
                           only with ``METACHECK_PACKAGE_FETCH=on`` (or ``only``: this route
                           and ``/health``, nothing else) and an API key
``GET  /engines``          the engines, their builds and the R engine's limits (``refresh``)
========================  ====================================================

Responses are plain JSON (D79), not plumber's jsonlite encoding: scalars are
not wrapped in arrays, tables are arrays of row objects in which every column
appears (missing cells are ``null``), numbers keep full precision, and
``NaN``/``Inf`` are ``null``. An absent table is ``[]``.

Uploads are multipart ``file`` fields holding bibr JSON (max 50 MB). As a
pytacheck extension, PDF/DOCX/HTML uploads are accepted too when the
``bibr`` extra is installed (extracted in-process).

``POST /package/check`` takes exactly one of a ``file`` field (a zip or tar of a data
package) or a ``link`` field (the link of a public repository), and optional ``engine``
(``python`` or ``r``, default ``python``) and ``deadline_seconds`` fields. Under
``engine=python`` it runs the ``datapackage`` checks under the hosted limits of
``metacheck.app.package.HOSTED`` (50 MB downloaded, 1 GB unpacked, no token of this server,
concepts by rules). Under ``engine=r`` it downloads and unpacks under the same hosted limits
straight into the R run folder, runs R metacheck's repository modules
(``repo_check``, ``code_check``, ``data_check``, ``codebook_check``) in an R slot under the
same isolation, stops on client disconnect, and caps the waits for an R slot and for a free
run user (60 s each) and R timeout (``METACHECK_PACKAGE_R_TIMEOUT``, default 300 s) against
``deadline_seconds``. It answers
``name``, ``checks`` (``check``, ``status`` and ``result`` for each module), ``report_html``,
``engine`` and ``engine_build``.

Module system (pytacheck extensions): the server runs built-in modules (bare
names) and the modules of active packs (``pack::name``); it always runs with
``use(allow_local=False)`` (no ``./name.py`` files, paths or path packs) and
never installs packs. ``/paper/check`` also takes ``preset``; without
``modules`` or ``preset`` it runs the preset configured for the server
(``METACHECK_PRESET`` or ``PYTACHECK_PRESET``, or config), else ``report()``'s
default paper modules as plumber does (``modules=all`` runs every available
paper module). Parsing uploads and running modules happen off the event
loop, at most ``METACHECK_API_MAX_CHECKS`` or ``PYTACHECK_API_MAX_CHECKS``
(default: the CPU count) at a time, each request inside a run session.

Engines (pytacheck extension): ``/paper/check`` takes ``engine``: ``r`` (R metacheck's
modules, the reference, run by :mod:`metacheck.rengine` in an ``Rscript`` subprocess and
shown with pytacheck's report) or ``python`` (pytacheck's experimental port, best-effort
parity). Without it the server's default is used: ``METACHECK_API_ENGINE`` (or
``pytacheck serve --engine``), else ``python``, so a server's answers do not change
when R is installed on it. With ``r`` the
modules, the presets and the default selection are R's (no packs), the response has the
same shape, ``metacheck_version`` is R metacheck's and ``engine`` says which engine ran.
``GET /paper/modules?engine=r`` lists R's modules. A server without R refuses ``engine=r``
(and does not start with ``r`` as its default).

The R engine's runs (pytacheck extension): one R run at a time by default
(``METACHECK_API_MAX_R_RUNS``), in R slots of their own beside the checks' slots; a request
waits for an R slot at most ``METACHECK_R_SLOT_WAIT`` seconds (300) and its R run takes at
most ``METACHECK_R_TIMEOUT`` seconds (240). R stops when the client goes away, and as soon as
the server is told to stop (SIGTERM or SIGINT; no R run starts after that). Errors carry a
``code`` beside ``error``: 504 ``engine_timeout``, 503 ``engine_busy`` (no R slot or run
user came free), 503 ``engine_unavailable`` (R cannot run here, would run unisolated as
root, or another server holds every run user: :func:`metacheck.rengine.check_isolation`),
503 ``engine_stopped`` and 500
``engine_failed``. ``/paper/check`` answers ``engine_build`` (the bridge's version and
commit, R's and R metacheck's versions, metacheck's commit and whether R ran isolated);
``GET /engines`` answers the same for both engines (``refresh=1`` asks R again, in an R slot).
``engine_build`` names what R said when asked with no paper, never what a run wrote.

Access (pytacheck extension): plumber has no authentication. Set
``METACHECK_API_KEY`` or ``PYTACHECK_API_KEY`` (at least 32 characters; a shorter
one stops the server from starting) and every route except ``GET /health``
needs the header ``Authorization: Bearer <key>``. Without a key the API is open, and
``pytacheck serve`` then binds only to a loopback address unless
``--behind-authenticating-proxy`` says something in front of it authenticates.
That bind check belongs to ``pytacheck serve``; ``uvicorn`` starts the app with
whatever host it is given.

Run with ``pytacheck serve`` or ``uvicorn metacheck.api.app:create_app --factory``.
Set ``METACHECK_LLM_MODEL`` to an explicit ``ollama/``, ``lmstudio/`` or
``vllm/`` model to use a self-hosted server. With ``GEMINI_API_KEY`` or
``GOOGLE_API_KEY``, the default is ``google_gemini/gemini-3.1-flash-lite-preview``.
Both paths respect ``METACHECK_LLM_MAX_CALLS`` (default 200).
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import contextvars
import datetime as dt
import hmac
import ipaddress
import math
import os
import re
import shutil
import signal
import tempfile
import threading
import time
import uuid
import warnings
import weakref
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Any, TypeVar

import anyio
import orjson
from fastapi import FastAPI, Request
from starlette.responses import StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from metacheck._env import env_get, env_lookup, env_name, env_names
from metacheck._logging import get_logger

if TYPE_CHECKING:
    from metacheck.app.package import Limits
    from metacheck.presets import Selection
    from metacheck.rengine import REngineInfo, RRun

__all__ = [
    "API_KEY_ENV",
    "API_KEY_ENVS",
    "MAX_UPLOAD_BYTES",
    "MIN_API_KEY_LENGTH",
    "ApiConfigError",
    "api_key",
    "create_app",
    "default_engine",
    "is_loopback",
    "llm_settings",
    "max_r_runs",
    "package_fetch_mode",
    "package_links_enabled",
]

LOG = get_logger("api")
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_SOURCE_SUFFIXES = (".pdf", ".docx", ".doc", ".html", ".htm", ".xhtml", ".epub", ".nxml")
#: the variables read for the API key, in order; ``API_KEY_ENV`` is the old name
API_KEY_ENVS = env_names("API_KEY")
API_KEY_ENV = API_KEY_ENVS[-1]
MIN_API_KEY_LENGTH = 32
_OPEN_PATH = "/health"
#: Repository/package checks served by ``POST /package/check``, never exposed as paper modules.
_PACKAGE_ONLY_MODULES = frozenset({"data_check", "code_check"})
#: Default modules of ``report()`` that read data_check's results, and without it would download the
#: data files themselves: ``/paper/check`` runs them when they are named.
_DATA_FILE_MODULES = frozenset({"codebook_check", "scale_check"})
_NDJSON_MEDIA_TYPES = frozenset({"application/x-ndjson", "application/ndjson"})


class _KeyGate:
    """Requests that carry their own API keys run alone; the others run side by side.

    A sender's keys (``key_github``, ...) replace the server's for one request. The
    options that hold them belong to the whole process, so a request with keys waits
    until the running requests have finished, and no request starts while its keys
    are set; plumber, which answers one request at a time, never had this problem.
    Requests get their turn in the order they came, so a request with keys is not
    kept waiting by requests that come after it, nor the others by requests with keys.
    An R run can take minutes: while one is under way, Python's checks pass a request
    with keys, which waits for the end of the run in any case.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._queue: collections.deque[object] = collections.deque()
        self._async_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        self._readers = 0
        self._r_runs = 0
        self._writer = False

    def _notify(self) -> None:
        """Wake all synchronous and asynchronous waiters (caller holds ``self._cond``)."""
        self._cond.notify_all()
        for loop, event in self._async_waiters:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(event.set)

    def _can_start(self, turn: object, *, exclusive: bool, r: bool) -> bool:
        first = self._queue[0] is turn
        if exclusive:
            return first and not self._writer and self._readers == 0
        return not self._writer and (first or (self._r_runs > 0 and not r))

    def _wait_turn(self, may_start: Callable[[bool], bool]) -> None:
        """Wait, with the lock held, until *may_start* says so; it is told whether every
        request that came earlier has started. Looks now and then whether the client is still
        there: a request nobody waits for would hold up all that came after it."""
        from metacheck.http import check_interrupt

        turn = object()
        self._queue.append(turn)
        try:
            while not self._cond.wait_for(lambda: may_start(self._queue[0] is turn), 0.25):
                check_interrupt()
        finally:
            self._queue.remove(turn)
            self._notify()

    async def acquire_async(
        self,
        *,
        exclusive: bool = False,
        r: bool = False,
        gone: asyncio.Event | None = None,
    ) -> bool:
        """Acquire the gate from an async handler before taking a check slot or worker thread.
        Returns ``False`` when *gone* is set before the turn is granted."""
        loop = asyncio.get_running_loop()
        turn = object()
        wakeup = asyncio.Event()
        waiter = (loop, wakeup)
        acquired = False
        with self._cond:
            self._queue.append(turn)
            self._async_waiters.append(waiter)
        try:
            while True:
                with self._cond:
                    if gone is not None and gone.is_set():
                        return False
                    if self._can_start(turn, exclusive=exclusive, r=r):
                        self._queue.remove(turn)
                        if exclusive:
                            self._writer = True
                        else:
                            self._readers += 1
                            self._r_runs += r
                        acquired = True
                        self._notify()
                        return True
                    wakeup.clear()
                if gone is None:
                    await wakeup.wait()
                else:
                    wake_task = asyncio.create_task(wakeup.wait())
                    gone_task = asyncio.create_task(gone.wait())
                    try:
                        done, pending = await asyncio.wait(
                            (wake_task, gone_task), return_when=asyncio.FIRST_COMPLETED
                        )
                        for p in pending:
                            p.cancel()
                        for p in pending:
                            with contextlib.suppress(asyncio.CancelledError):
                                await p
                        if gone_task in done:
                            return False
                    except BaseException:
                        wake_task.cancel()
                        gone_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.gather(wake_task, gone_task, return_exceptions=True)
                        raise
        finally:
            with self._cond:
                if waiter in self._async_waiters:
                    self._async_waiters.remove(waiter)
                if not acquired and turn in self._queue:
                    self._queue.remove(turn)
                    self._notify()

    def release(self, *, exclusive: bool = False, r: bool = False) -> None:
        with self._cond:
            if exclusive:
                self._writer = False
            else:
                self._readers -= 1
                self._r_runs -= r
            self._notify()

    @contextlib.contextmanager
    def shared(self, *, r: bool = False) -> Iterator[None]:
        with self._cond:
            self._wait_turn(
                lambda first: not self._writer and (first or (self._r_runs > 0 and not r))
            )
            self._readers += 1
            self._r_runs += r
        try:
            yield
        finally:
            self.release(exclusive=False, r=r)

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        with self._cond:
            self._wait_turn(lambda first: first and not self._writer and self._readers == 0)
            self._writer = True
        try:
            yield
        finally:
            self.release(exclusive=True)


def _request_keys(mp: dict[str, Any]) -> dict[str, str]:
    """The sender's own keys of a form (``key_github``, ``key_osf``, ...), by service."""
    from metacheck.archives.api_keys import KEY_SERVICES

    return {s: str(mp[f"key_{s}"]) for s in KEY_SERVICES if f"key_{s}" in mp}


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        #: a machine-readable reason beside the message (``engine_timeout``, ...), or None
        self.code = code


class ApiConfigError(ValueError):
    """The server is set up in a way it refuses to run with."""


def api_key() -> str | None:
    """The API key from ``METACHECK_API_KEY`` or ``PYTACHECK_API_KEY`` (surrounding
    whitespace dropped), or ``None``.

    A key shorter than 32 characters is an error, not a reason to run open, even
    when the other variable holds a valid key: the error names the variable read.
    """
    hit = env_lookup("API_KEY")
    if hit is None:
        return None
    name, key = hit[0], hit[1].strip()
    if len(key) < MIN_API_KEY_LENGTH:
        raise ApiConfigError(
            f"{name} has {len(key)} characters; it needs at least "
            f"{MIN_API_KEY_LENGTH}. Make one with: "
            "python -c 'import secrets; print(secrets.token_urlsafe(32))'"
        )
    return key


def is_loopback(host: str) -> bool:
    """Whether a ``--host`` value only accepts connections from this machine."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:  # any other name could resolve to a public address
        return False


def available_modules() -> list[str]:
    """Module names the API accepts: every built-in paper module, then active packs' ``pack::name``.

    ``data_check`` and ``code_check`` stay strictly repository/package modules (``/package/check``).
    Local code (path packs, ``./name.py``, file paths) is never available.
    """
    from metacheck.module import _builtin_names, use

    names = [m for m in _builtin_names() if m not in _PACKAGE_ONLY_MODULES]
    try:
        from metacheck.packs.registry import active_packs

        with use(allow_local=False):
            for pack in active_packs(allow_local=False).values():
                if pack.kind != "builtin":
                    names.extend(f"{pack.name}::{m}" for m in pack.modules())
    except Exception as exc:  # a broken config must not take the API down
        LOG.warning("packs unavailable: %s", exc)
    return names


def default_engine() -> str:
    """The engine of a ``/paper/check`` that names none: ``METACHECK_API_ENGINE``, else
    ``python``. Clients such as the Platform send no engine and expect Python's results, so
    installing R on a server does not change its answers; ``pytacheck serve --engine r``
    makes R the default.

    Raises :class:`ApiConfigError` for an unknown engine, and for ``r`` named when R cannot
    run metacheck here (a server meant to run R checks should not start without them).
    """
    from metacheck.rengine import ENGINES, REngineError, info

    value = (env_get("API_ENGINE") or "python").strip().lower()
    if value not in ENGINES:
        raise ApiConfigError(f"METACHECK_API_ENGINE is {value!r}; use one of {', '.join(ENGINES)}")
    if value == "r":
        try:
            info()
        except REngineError as exc:
            raise ApiConfigError(f"The R engine is the default, but {exc}") from exc
    return value


def max_checks() -> int:
    """How many uploads are parsed / checked at once (``METACHECK_API_MAX_CHECKS``).

    ``PYTACHECK_API_MAX_CHECKS`` works too; not set, or not a positive number: the CPU count.
    """
    try:
        value = int(env_get("API_MAX_CHECKS") or 0)
    except ValueError:
        value = 0
    return value if value > 0 else (os.cpu_count() or 1)


def max_r_runs() -> int:
    """How many R runs the API makes at once (``METACHECK_API_MAX_R_RUNS``, default 1), in R
    slots of their own: an R run never takes one of the checks' slots."""
    try:
        value = int(env_get("API_MAX_R_RUNS") or 0)
    except ValueError:
        value = 0
    return value if value > 0 else 1


def package_links_enabled() -> bool:
    """Whether ``POST /package/check`` accepts ``link`` fields (``METACHECK_PACKAGE_LINKS``,
    default on). ``off``, ``0``, ``false`` or ``no`` (any case) disables links on
    ``/package/check`` so the engine accepts uploaded archives only."""
    raw = (env_get("PACKAGE_LINKS") or "").strip().lower()
    return raw not in ("off", "0", "false", "no")


def package_fetch_mode() -> str:
    """How this server offers ``POST /package/fetch`` (``METACHECK_PACKAGE_FETCH``): ``"off"``
    (the default: the route does not exist), ``"on"`` (beside every other route) or ``"only"``
    (the route and ``GET /health``, nothing else, for a server that only downloads). ``on``,
    ``1``, ``true`` and ``yes`` are on; any other value is off, with a warning."""
    raw = (env_get("PACKAGE_FETCH") or "").strip().lower()
    if raw in ("on", "1", "true", "yes"):
        return "on"
    if raw == "only":
        return "only"
    if raw not in ("", "off", "0", "false", "no"):
        LOG.warning(
            "%s=%r is not on, only or off: POST /package/fetch is off",
            env_name("PACKAGE_FETCH"),
            raw,
        )
    return "off"


def _seconds(key: str, default: float, *, zero: bool = True) -> float:
    """A number of seconds from setting *key*; *default* when it is not set, or not a number
    of seconds (0 only where *zero* allows it)."""
    raw = (env_get(key) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if not math.isfinite(value) or value < 0 or (value == 0 and not zero):
        LOG.warning("%s is not a number of seconds; %g is used", env_name(key), default)
        return default
    return value


def parse_bool(x: str | None, default: bool = True) -> bool:
    """``parse_bool()`` from the plumber helpers."""
    if x is None or not str(x).strip():
        return default
    v = str(x).strip().lower()
    if v in ("true", "t", "1", "yes", "y"):
        return True
    if v in ("false", "f", "0", "no", "n"):
        return False
    return default


def default_modules(available: Sequence[str] | None = None) -> list[str]:
    """Paper modules ``/paper/check`` runs when ``modules`` and ``preset`` are omitted:
    ``report()``'s ``DEFAULT_MODULES`` minus the package-only modules and those that read the
    data files (and restricted to *available* when provided)."""
    from metacheck.report.report import DEFAULT_MODULES

    allowed = set(available) if available is not None else set(available_modules())
    left_out = _PACKAGE_ONLY_MODULES | _DATA_FILE_MODULES
    return [m for m in DEFAULT_MODULES if m not in left_out and m in allowed]


def parse_modules(value: str | None, *, available: Sequence[str] | None = None) -> list[str]:
    """Parse the optional comma-separated ``modules`` form field.

    Defaults to ``report()``'s default paper modules (:func:`default_modules`);
    ``"all"`` (any case) selects every available paper module.
    """
    if value is not None and value != "":
        modules = [m.strip() for m in value.split(",")]
        if len(modules) == 1 and modules[0].lower() == "all":
            return list(available) if available is not None else available_modules()
        return modules
    return default_modules(available)


def info_fields(paper: Any, fields: list[str]) -> Any:
    """``info_fields()``: selected info columns (missing ones as NA) plus paper_id."""
    import pandas as pd

    from metacheck.papers.tables import paper_table

    tbl = paper_table(paper, "info")
    for col in fields:
        if col not in tbl.columns:
            tbl[col] = pd.Series([pd.NA] * len(tbl), dtype="string")
    keep = [c for c in dict.fromkeys(["paper_id", *fields]) if c in tbl.columns]
    return tbl.loc[:, keep]


def llm_settings() -> tuple[str, int] | None:
    """The model and the limit of calls that the environment sets, or ``None`` for no model.

    A self-hosted model (``ollama/``, ``lmstudio/`` or ``vllm/``) needs no key. Without one, the
    server needs a Gemini key, as in metacheck. This only reads. A setting that cannot work
    raises :class:`ApiConfigError`, so that the server does not start and fail on every paper.
    """
    from metacheck.llm._backend import vllm_url

    model = (env_get("LLM_MODEL") or "").strip()
    local = re.match(r"(?:ollama|lmstudio|vllm)/", model)
    if not (local or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        return None
    if local and not re.fullmatch(r"\S+", model[local.end() :]):
        raise ApiConfigError(
            f"{env_name('LLM_MODEL')} is {model!r}: name one model after the slash, "
            "as in ollama/qwen3.5:2b"
        )
    if model.startswith("vllm/") and not vllm_url():
        raise ApiConfigError("Set VLLM_BASE_URL to the vLLM endpoint including /v1.")
    calls = (env_get("LLM_MAX_CALLS") or "200").strip()
    if not re.fullmatch(r"[0-9]{1,9}", calls) or int(calls) < 1:
        raise ApiConfigError(
            f"{env_name('LLM_MAX_CALLS')} is {calls!r}; use a whole number of 1 or more"
        )
    return model or "google_gemini/gemini-3.1-flash-lite-preview", int(calls)


def _configure_llm() -> None:
    settings = llm_settings()
    if settings is None:
        LOG.info("No local model or Gemini key configured. LLM modules will use fallbacks.")
        return
    try:
        from metacheck.llm import llm_max_calls, llm_model, llm_use
    except ImportError:  # pragma: no cover - LLM support not installed
        LOG.warning("LLM support unavailable; LLM modules will use fallbacks")
        return
    model, calls = settings
    llm_max_calls(calls)
    llm_model(model)
    llm_use(True)
    LOG.info("LLM enabled: %s", llm_model())


_PLAIN_MODS: tuple[Any, Any, Any] | None = None


def _plain_mods() -> tuple[Any, Any, Any]:
    global _PLAIN_MODS
    if _PLAIN_MODS is None:
        import numpy as np
        import pandas as pd

        from metacheck.papers.model import Paper

        _PLAIN_MODS = (np, pd, Paper)
    return _PLAIN_MODS


def _plain_column(series: Any, pd: Any, plain_fn: Callable[[Any], Any]) -> list[Any]:
    """Convert one DataFrame column to plain JSON values without per-cell type dispatch."""
    dtype = series.dtype
    vals = series.tolist()
    if isinstance(dtype, pd.StringDtype):
        return [v if type(v) is str else None for v in vals]
    if pd.api.types.is_bool_dtype(dtype):
        return [v if type(v) is bool else None for v in vals]
    if pd.api.types.is_integer_dtype(dtype):
        return [v if type(v) is int else None for v in vals]
    if pd.api.types.is_float_dtype(dtype):
        isfinite = math.isfinite
        return [v if (type(v) is float and isfinite(v)) else None for v in vals]
    return [plain_fn(v) for v in vals]


def _plain(x: Any) -> Any:
    """*x* as plain JSON values: tables become lists of row objects with every
    column, missing values and non-finite numbers ``None``."""
    np, pd, Paper = _plain_mods()
    return _plain_val(x, np, pd, Paper)


def _plain_val(x: Any, np: Any, pd: Any, Paper: Any) -> Any:
    if x is None or type(x) is str or type(x) is bool:
        return x
    if type(x) is int:
        return x if -(2**63) <= x < 2**64 else float(x)  # orjson's integer range
    if type(x) is float:
        return x if math.isfinite(x) else None
    if isinstance(x, str | bool):
        return x
    if isinstance(x, np.generic):
        return _plain_val(x.item(), np, pd, Paper)
    if isinstance(x, int):
        return x if -(2**63) <= x < 2**64 else float(x)
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, pd.DataFrame):
        if len(x) == 0:
            return []
        cols = [str(c) for c in x.columns]
        # Preserve dict-comprehension duplicate-column semantics (last column wins).
        last_pos = {name: idx for idx, name in enumerate(cols)}
        uniq_cols = list(last_pos.keys())
        uniq_idx = list(last_pos.values())
        plain_one = lambda v: _plain_val(v, np, pd, Paper)  # noqa: E731
        col_lists = [_plain_column(x.iloc[:, idx], pd, plain_one) for idx in uniq_idx]
        return [dict(zip(uniq_cols, row, strict=True)) for row in zip(*col_lists, strict=True)]
    if isinstance(x, Paper):
        return _plain_val(x.to_dict(), np, pd, Paper)
    if isinstance(x, Mapping):
        return {str(k): _plain_val(v, np, pd, Paper) for k, v in x.items()}
    if isinstance(x, pd.Series | np.ndarray):
        return [_plain_val(v, np, pd, Paper) for v in x.tolist()]
    if isinstance(x, list | tuple | set | frozenset):
        return [_plain_val(v, np, pd, Paper) for v in x]
    if x is pd.NA or x is pd.NaT:
        return None
    if isinstance(x, dt.date | dt.time):
        return x.isoformat()
    data = getattr(x, "data", None)  # a report table block
    if isinstance(data, pd.DataFrame):
        return _plain_val(data, np, pd, Paper)
    return str(x)


def _json(content: Any, status: int = 200) -> Any:
    from fastapi.responses import Response

    return Response(
        content=orjson.dumps(_plain(content)), status_code=status, media_type="application/json"
    )


def _table(x: Any) -> Any:
    """A paper table, ``[]`` when the paper has none."""
    return [] if x is None else x


def _error(status: int, message: str, code: str | None = None) -> Any:
    body = {"error": message} if code is None else {"error": message, "code": code}
    return _json(body, status=status)


def _route_path(scope: Scope) -> str:
    """The path of a request below the app's own prefix (``root_path``), as Starlette routes it."""
    path = str(scope["path"])
    root = scope.get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root) :]
    return path


class _OnlyRoutes:
    """ASGI middleware: answer 404 to every path but *paths* (``METACHECK_PACKAGE_FETCH=only``)."""

    def __init__(self, app: ASGIApp, paths: tuple[str, ...]) -> None:
        self.app = app
        self.paths = paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "lifespan" or (kind == "http" and _route_path(scope) in self.paths):
            await self.app(scope, receive, send)
        elif kind == "http":
            await _error(404, "Not Found")(scope, receive, send)
        else:  # a websocket: refuse the handshake
            await send({"type": "websocket.close", "code": 1008})


class _BearerAuth:
    """ASGI middleware: every route but ``/health`` needs ``Authorization: Bearer <key>``."""

    def __init__(self, app: ASGIApp, key: str) -> None:
        self.app = app
        self.key = key.encode()

    def allowed(self, scope: Scope) -> bool:
        for name, value in scope["headers"]:
            if name == b"authorization":
                scheme, _, token = value.strip().partition(b" ")
                # compare_digest takes the same time wherever a guess differs
                return scheme.lower() == b"bearer" and hmac.compare_digest(token.strip(), self.key)
        return False

    @staticmethod
    def is_open(scope: Scope) -> bool:
        return _route_path(scope) == _OPEN_PATH  # behind a path prefix too

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "lifespan" or (kind == "http" and self.is_open(scope)) or self.allowed(scope):
            await self.app(scope, receive, send)
        elif kind == "http":
            # %r keeps a newline in the path from forging a log line
            LOG.warning("Rejected %s %r: missing or wrong API key", scope["method"], scope["path"])
            response = _error(
                401, "Missing or invalid API key. Send 'Authorization: Bearer <key>'."
            )
            response.headers["WWW-Authenticate"] = "Bearer"
            await response(scope, receive, send)
        else:  # a websocket: refuse the handshake
            await send({"type": "websocket.close", "code": 1008})


def _safe_upload_name(filename: str, suffix: str) -> str:
    """Sanitize an uploaded filename while preserving its stem for ``paper_id`` / ``file_name``."""
    base = Path((filename or "").replace("\\", "/")).name
    stem = Path(base).stem if base else ""
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    if not clean:
        clean = "upload"
    return f"{clean[:120]}{suffix}"


def _convert_remote_bibr(paths: Sequence[Path]) -> list[Any]:
    """Extract source document(s) via a configured remote ``bibr serve`` URL."""
    from metacheck.io.bibr_convert import _bibr_steering_url, convert_bibr
    from metacheck.papers.io import read_bibr

    if _bibr_steering_url() is None:
        raise ApiError(400, "This server cannot extract documents; upload bibr JSON instead.")
    papers: list[Any] = []
    with tempfile.TemporaryDirectory() as out_dir:
        for idx, path in enumerate(paths):
            sub_out = Path(out_dir) / str(idx)
            sub_out.mkdir()
            try:
                written = convert_bibr(path, save_path=sub_out, backend="bibr")
            except Exception as exc:
                raise ApiError(502, f"Document extraction service failed: {exc}") from exc
            if not isinstance(written, str | Path) or not Path(written).exists():
                raise ApiError(
                    502, f"Document extraction service did not return a result for {path.name}."
                )
            papers.append(read_bibr(written))
    return papers


#: bibr's codes for a document that is itself the reason why it cannot be read
_BAD_DOCUMENT = frozenset(
    {"corrupted_file", "encrypted_file", "invalid_input", "scan_needs_ocr", "unsupported_format"}
)


def _extract_failure(name: str, exc: Exception, folder: Path, request_id: str) -> ApiError:
    """The answer for a document bibr could not read: a 400 with bibr's reason when the document
    is at fault. Any other reason can be the server's (a full disk, a model that is missing) and
    name its files, so it goes to the log only, and the answer is a 500."""
    code = getattr(exc, "error_code", None)
    if code not in _BAD_DOCUMENT:
        LOG.error("Could not extract (%s)", request_id, exc_info=exc)
        return ApiError(500, f"Could not extract {name}: the extraction failed on this server.")
    LOG.warning("Could not extract (%s): %s", request_id, code)
    text = str(exc)  # names the file by its path in the temporary *folder* the upload lay in
    for path in (str(folder), str(folder.resolve())):
        text = text.replace(path + os.sep, "").replace(path, "the upload's folder")
    return ApiError(400, f"Could not extract {name}: {text}")


def _read_bibr_archive_upload(data: bytes) -> Any:
    from metacheck.io.bibr_archive import (
        ArchiveError,
        inspect_bibr_archive_bytes,
        read_bibr_archive_bytes,
    )

    try:
        insp = inspect_bibr_archive_bytes(data)
    except (ArchiveError, ValueError, OSError) as exc:
        raise ApiError(400, str(exc)) from exc
    if insp.papers != 1:
        raise ApiError(
            400,
            f"Expected a single-paper .bibr archive, got {insp.papers} papers",
        )
    if insp.raw_json_bytes > 128 * 1024 * 1024:
        raise ApiError(413, "Archive raw JSON payload exceeds API limit (128MB)")
    try:
        papers = read_bibr_archive_bytes(data)
    except (ArchiveError, ValueError, OSError) as exc:
        raise ApiError(400, str(exc)) from exc
    if len(papers) != 1:
        raise ApiError(
            400,
            f"Expected a single-paper .bibr archive, got {len(papers)} papers",
        )
    return papers[0]


def _read_upload(data: bytes, filename: str, request_id: str) -> Any:
    """``read_paper()``: parse an uploaded bibr JSON, ``.bibr`` archive, or source document via bibr."""
    import orjson

    from metacheck.io.bibr_archive import is_bibr_archive
    from metacheck.papers.io import from_bibr

    LOG.info("Reading paper: %s", request_id)
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".bibr" or is_bibr_archive(data):
        return _read_bibr_archive_upload(data)
    if suffix in _SOURCE_SUFFIXES:
        from metacheck.io.bibr import bibr_available, chew

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / _safe_upload_name(filename, suffix)
            path.write_bytes(data)
            if bibr_available():
                try:
                    return chew(path)
                except Exception as exc:
                    raise _extract_failure(filename, exc, Path(tmp), request_id) from exc
            return _convert_remote_bibr([path])[0]
    try:
        return from_bibr(orjson.loads(data))
    except (orjson.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
        raise ApiError(400, str(exc)) from exc


def _read_uploads(uploads: Sequence[tuple[bytes, str]], request_id: str) -> list[Any]:
    """Parse a batch of uploads, batching source documents into one bibr extraction call."""
    import orjson

    from metacheck.io.bibr_archive import is_bibr_archive
    from metacheck.papers.io import from_bibr

    source_items: list[tuple[int, bytes, str, str]] = []
    results: list[Any] = [None] * len(uploads)

    for idx, (data, filename) in enumerate(uploads):
        LOG.info("Reading paper: %s[%d]", request_id, idx)
        suffix = Path(filename or "").suffix.lower()
        if suffix == ".bibr" or is_bibr_archive(data):
            results[idx] = _read_bibr_archive_upload(data)
        elif suffix in _SOURCE_SUFFIXES:
            source_items.append((idx, data, filename, suffix))
        else:
            try:
                results[idx] = from_bibr(orjson.loads(data))
            except (orjson.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
                raise ApiError(400, str(exc)) from exc

    if source_items:
        from metacheck.io.bibr import _chew_batch, bibr_available

        with tempfile.TemporaryDirectory() as tmp:
            paths: list[Path] = []
            for idx, data, filename, suffix in source_items:
                # Per-index subdirectory keeps original stems even when two uploads share a name.
                subdir = Path(tmp) / str(idx)
                subdir.mkdir()
                path = subdir / _safe_upload_name(filename, suffix)
                path.write_bytes(data)
                paths.append(path)

            if bibr_available():
                outcomes = _chew_batch(paths)
                for (idx, _, filename, _), (_, outcome) in zip(source_items, outcomes, strict=True):
                    if isinstance(outcome, Exception):
                        label = filename or f"file #{idx + 1}"
                        folder = Path(tmp) / str(idx)
                        raise _extract_failure(label, outcome, folder, request_id) from outcome
                    results[idx] = outcome
            else:
                extracted = _convert_remote_bibr(paths)
                for (idx, _, _, _), paper in zip(source_items, extracted, strict=True):
                    results[idx] = paper

    return results


#: the upload a request's handler works on, as sent: ``(bytes, file name)``
_UPLOAD: contextvars.ContextVar[tuple[bytes, str]] = contextvars.ContextVar("api_upload")
#: set when the client of the request being handled went away (an R run then stops)
_STOP: contextvars.ContextVar[threading.Event] = contextvars.ContextVar("api_stop")


def _r_failure(exc: Exception, timeout: float) -> ApiError:
    """The answer for an R engine error: its status and code."""
    from metacheck import rengine

    if isinstance(exc, rengine.REngineTimeout):
        return ApiError(
            504,
            f"The R engine took longer than {timeout:g} seconds and was stopped.",
            "engine_timeout",
        )
    if isinstance(exc, rengine.REngineBusy):
        return ApiError(503, f"The R engine is busy: {exc}", "engine_busy")
    if isinstance(exc, rengine.REngineStopped):
        return ApiError(503, f"{exc}.", "engine_stopped")
    if isinstance(exc, rengine.REngineUnavailable):
        return ApiError(503, f"This server cannot run the R engine: {exc}", "engine_unavailable")
    return ApiError(500, f"The R engine failed: {exc}", "engine_failed")


def _r_info_failure(exc: Exception) -> ApiError:
    """The answer for an error of R's version check (:func:`metacheck.rengine.info`), whose
    time limit is its own, not an R run's."""
    from metacheck import rengine

    return _r_failure(exc, rengine.INFO_TIMEOUT)


def _bridge_build() -> dict[str, Any]:
    from metacheck._version import __version__

    return {
        "bridge_version": __version__,
        "bridge_commit": (env_get("BUILD_COMMIT") or "").strip() or None,
    }


def _r_build(r_version: str = "", metacheck_version: str = "", commit: str = "") -> dict[str, Any]:
    """``engine_build`` of the R engine: the bridge, R, R metacheck, and whether R runs as a
    run user (isolated)."""
    from metacheck.rengine import isolation

    return {
        **_bridge_build(),
        "r_version": r_version or None,
        "metacheck_version": metacheck_version or None,
        "metacheck_commit": commit or None,
        "isolated": isolation().on,
    }


def _python_build() -> dict[str, Any]:
    """``engine_build`` of the Python engine: the R metacheck it follows is its parity pin."""
    from metacheck._version import UPSTREAM

    return {
        **_bridge_build(),
        "r_version": None,
        "metacheck_version": UPSTREAM["version"],
        "metacheck_commit": UPSTREAM["commit"],
        "isolated": False,
    }


#: seconds ``GET /engines?refresh=1`` (or a first look at R) waits for an R slot
R_INFO_SLOT_WAIT = 10.0
#: package R runs: max seconds waiting for an R slot, minimum seconds left of ``deadline_seconds``
#: required to start R, and margin held back from ``deadline_seconds`` for the response
PACKAGE_R_SLOT_WAIT = 60.0
PACKAGE_R_MIN_REMAINING = 60.0
PACKAGE_R_MARGIN = 15.0
#: package R runs: the least seconds a link's download gets when the deadline, less
#: :data:`PACKAGE_R_MIN_REMAINING` held back for R, leaves less (R then may not start)
PACKAGE_R_DOWNLOAD_FLOOR = 10.0


async def _watch_request(
    request: Request, stop: threading.Event, gone: asyncio.Event, *, server: bool = True
) -> None:
    """Set *stop* and *gone* when the client goes away (its body has been read by now) or, with
    *server*, the server stops its R runs (:func:`metacheck.rengine.stop_runs`)."""
    from metacheck import rengine

    try:
        while not (server and rengine.stopping()) and not await request.is_disconnected():
            await asyncio.sleep(0.5)
    except Exception as exc:  # the watch is a courtesy: a failure must not fail the request
        LOG.warning("Cannot watch the client: %s", type(exc).__name__)
        return
    stop.set()
    gone.set()


#: the most seconds a Python check waits, in all, for the rate limits of one service; one that
#: asks for more is not asked again (the longest wait docs/design/REPO_FETCH.md 5.5 allows)
SERVICE_WAIT = 60.0
_CLIENT_LEFT = "The request was stopped: the client went away."


class _ClientLeft(BaseException):
    """Raised inside a Python check whose client went away (not an ``Exception``, so that no
    module takes it for a failure of its own and goes on)."""


@contextlib.contextmanager
def _python_check(left: Callable[[], bool]) -> Iterator[None]:
    """Run a Python check: its next request, or a wait it is in, ends it once *left* says that
    the client went away (an :class:`ApiError`), and it waits at most :data:`SERVICE_WAIT` for
    a service's rate limits. It would keep one of the checks' slots until then."""
    from metacheck import http

    def check() -> None:
        if left():
            raise _ClientLeft

    try:
        with http.interruptible(check), http.longest_wait(SERVICE_WAIT):
            check()
            yield
    except _ClientLeft as exc:
        raise ApiError(503, _CLIENT_LEFT, "engine_stopped") from exc


@contextlib.contextmanager
def _stop_r_on_signals() -> Iterator[None]:
    """While the server runs, SIGTERM and SIGINT first stop its R runs
    (:func:`metacheck.rengine.stop_runs`: the runs under way end at once, a request waiting for
    an R slot is answered, and no R run starts), then go on to the server's own handler
    (uvicorn's graceful stop). Without this the graceful stop would wait for each R run to end
    at its time limit. Only in the main thread, where signals are handled (TestClient runs the
    app elsewhere), and only over a handler that is a Python function."""
    from metacheck import rengine

    if threading.current_thread() is not threading.main_thread():
        yield
        return
    chained: dict[signal.Signals, tuple[Callable[[int, FrameType | None], Any], Any]] = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous = signal.getsignal(sig)
        if not callable(previous):
            continue

        def on_signal(
            signum: int,
            frame: FrameType | None,
            previous: Callable[[int, FrameType | None], Any] = previous,
        ) -> None:
            rengine.stop_runs()  # only sets a flag: safe here
            previous(signum, frame)

        signal.signal(sig, on_signal)
        chained[sig] = (on_signal, previous)
    try:
        yield
    finally:
        for sig, (ours, previous) in chained.items():
            if signal.getsignal(sig) is ours:
                signal.signal(sig, previous)


def _checked_build(r_run: RRun) -> REngineInfo:
    """The build behind an R run: what R said when asked with no paper (``info()``), never what
    the run wrote, which code run on a stranger's file may have chosen. A run that names
    another build fails, unless R, asked again, names the run's (R changed under the server).
    Called inside the run's R slot (so it asks R itself, never through the slot)."""
    from metacheck import rengine

    ran = (r_run.r_version, r_run.metacheck_version, r_run.metacheck_commit)
    try:
        known = rengine.info()
        if (known.r_version, known.metacheck_version, known.metacheck_commit) != ran:
            known = rengine.info(refresh=True)
    except rengine.REngineError as exc:
        raise _r_info_failure(exc) from exc
    if (known.r_version, known.metacheck_version, known.metacheck_commit) != ran:
        raise ApiError(
            500,
            "The R engine failed: the run named another build of R or R metacheck than the "
            "engine's (GET /engines).",
            "engine_failed",
        )
    return known


_T = TypeVar("_T")


async def _until_ended(running: asyncio.Future[_T], stop: threading.Event | None = None) -> _T:
    """What *running* (work in a worker thread, which cannot be cancelled) returns. When this
    request is cancelled meanwhile, *stop* is set (an R run then stops) and the thread is waited
    for before the cancellation goes on: what holds an R slot gives it back only once R has
    ended, so that no other R run starts beside it."""
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        if stop is not None:
            stop.set()
        # shielded: a cancelled anyio cancel scope around this request (an app that runs this
        # one with a time limit, say) cancels its task again at every turn of the event loop,
        # which would keep the loop busy, and the thread that stops R short of the GIL, until
        # the thread had ended; a task cancelled again by hand is still waited through here
        with anyio.CancelScope(shield=True):
            while not running.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.wait({running})
        if not running.cancelled():
            running.exception()  # seen: the request is gone, nothing answers it
        raise


async def _acquire(sem: asyncio.Semaphore, wait: float | None, gone: asyncio.Event) -> bool:
    """Take *sem* within *wait* seconds (``None`` waits until free or *gone*): False when it
    did not come free in time, or the client went away first."""
    if gone.is_set():
        return False
    if not sem.locked():
        await sem.acquire()
        return True
    if wait is not None and wait <= 0:
        return False
    take = asyncio.ensure_future(sem.acquire())
    left = asyncio.ensure_future(gone.wait())
    try:
        await asyncio.wait({take, left}, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
    except BaseException:  # this request was cancelled: give back a slot it took meanwhile
        left.cancel()
        if take.done() and not take.cancelled() and take.exception() is None:
            sem.release()
        else:
            take.cancel()
        raise
    left.cancel()
    if not take.done():
        take.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await take
    return take.done() and not take.cancelled() and take.exception() is None


def _engine(mp: dict[str, Any], default: str) -> str:
    """The ``engine`` field (a 400 for one this server does not know)."""
    from metacheck.rengine import ENGINES

    value = str(mp.get("engine") or default).strip().lower()
    if value not in ENGINES:
        raise ApiError(400, f"Invalid engine: {value}. Available engines: {', '.join(ENGINES)}")
    return value


def _report_style(mp: dict[str, Any], engine: str, include_report: bool) -> str:
    """The ``report_style`` field of ``/paper/check`` (``pytacheck`` or ``checklist``)."""
    from metacheck.rengine import REPORT_STYLES

    raw = mp.get("report_style")
    value = str(raw).strip().lower() if raw is not None and str(raw).strip() else "pytacheck"
    if value not in REPORT_STYLES:
        raise ApiError(
            400,
            f"Invalid report_style: {value}. Available report styles: {', '.join(REPORT_STYLES)}",
        )
    if value == "checklist":
        if engine != "r":
            raise ApiError(
                400,
                "'report_style=checklist' renders R metacheck's checklist report: "
                "it needs engine=r.",
            )
        if not include_report:
            raise ApiError(400, "'report_style=checklist' requires report=true.")
    return value


def _r_modules() -> list[str]:
    """R metacheck's paper modules (a 503 when this server cannot run R now)."""
    from metacheck.rengine import REngineError, info

    try:
        return [m for m in info().modules if m not in _PACKAGE_ONLY_MODULES]
    except REngineError as exc:
        raise _r_info_failure(exc) from exc


def _paper_entries(chosen: Selection) -> list[tuple[Any, dict[str, Any]]]:
    """The modules of a preset that ``/paper/check`` runs: not the package-only ones and, of
    metacheck's own presets, not those that would download the data files either."""
    from metacheck.presets import lookup

    left_out = _PACKAGE_ONLY_MODULES
    if chosen.preset and lookup(chosen.preset).ref.startswith("metacheck::"):
        left_out = left_out | _DATA_FILE_MODULES
    return [
        (ref, dict(args))
        for ref, args in chosen
        if str(ref).removeprefix("metacheck::") not in left_out
    ]


def _r_selection(mp: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """``(module, args)`` for ``/paper/check`` with the R engine: modules (``all`` for every
    R paper module), else a preset, else ``report()``'s default paper modules (as plumber
    runs them). Only R's own modules run."""
    from metacheck.presets import select

    mods = _r_modules()
    entries: list[tuple[str, dict[str, Any]]]
    if mp.get("modules"):
        entries = [(m, {}) for m in parse_modules(mp["modules"], available=mods)]
    elif mp.get("preset"):
        chosen = _paper_entries(select(preset=mp["preset"], use_config=True))
        entries = [(str(ref), args) for ref, args in chosen]
    else:
        return [(m, {}) for m in default_modules(mods)]
    names = [name.removeprefix("metacheck::") for name, _ in entries]
    invalid = [n for n in names if n not in mods]
    if invalid:
        raise ApiError(
            400,
            f"Invalid modules for the R engine: {', '.join(invalid)}. "
            f"Available modules: {', '.join(mods)}",
        )
    return [(n, a) for n, (_, a) in zip(names, entries, strict=True)]


def _r_paper(paper: Any, folder: str) -> Path:
    """The paper as R reads it: the uploaded bibr JSON itself, or (a document bibr extracted
    here, or a v13 paper handed to an older R metacheck < 0.5.2.40) written via ``paper_file()``."""
    from metacheck.rengine import _is_v13_paper, _r_supports_v13, paper_file

    data, filename = _UPLOAD.get((b"", ""))
    if (
        data
        and Path(filename or "").suffix.lower() not in _SOURCE_SUFFIXES
        and not (_is_v13_paper(paper) and not _r_supports_v13())
    ):
        path = Path(folder) / "paper.json"
        path.write_bytes(data)
        return path
    return paper_file(paper, folder)


def _check_selection(mp: dict[str, Any]) -> list[tuple[Any, dict[str, Any]]]:
    """``(ref, args)`` for ``/paper/check``: modules (``all`` for every available paper
    module), else a preset, else the server's configured preset, else ``report()``'s
    default paper modules."""
    from metacheck.presets import default_preset, select

    if mp.get("modules"):
        return [(m, {}) for m in parse_modules(mp["modules"])]
    if mp.get("preset"):
        return _paper_entries(select(preset=mp["preset"], use_config=True))
    _, source = default_preset(use_config=True)
    if source != "default":  # the server's configured preset
        return _paper_entries(select(use_config=True))
    return [(m, {}) for m in default_modules()]


#: an upload is copied to disk this many bytes at a time
_UPLOAD_CHUNK = 1024 * 1024
#: what a multipart body holds beyond a file's own bytes: its headers, the boundary, a field
_FORM_SLACK = 1024 * 1024
#: the longest refusal text a data package returns (the library's sentences are short)
_PACKAGE_MESSAGE_MAX = 300
_PACKAGE_FORM = (
    "Send multipart/form-data with one 'file' (a zip or tar archive) or one 'link' "
    "(the link of a public repository)."
)
_PACKAGE_NEITHER = "Give a zip or tar archive as 'file', or the link of a repository as 'link'."
_PACKAGE_BOTH = "Give a file or a link, not both."
_PACKAGE_MANY = "Give one file or one link at a time."
_PACKAGE_NOT_LINK = "That is not the link of a repository this server can check."
_PACKAGE_LINKS_OFF = "Repository links are disabled on this server; upload an archive instead."
_PACKAGE_FETCH_NO_KEY = (
    "This server has no API key, so it does not fetch links. Set METACHECK_API_KEY to use "
    "POST /package/fetch."
)
_PACKAGE_UNREADABLE = "The archive could not be opened as a data package."
_PACKAGE_FAILED = "The package could not be checked."
_PACKAGE_FETCH_FORM = "Send form data with one 'link' (the link of a public repository)."
_PACKAGE_FETCH_MISSING = "Give the link of a repository as 'link'."
_PACKAGE_FETCH_MANY = "Give one link at a time."
_PACKAGE_FETCH_FAILED = "The repository could not be fetched."
_ARCHIVE_MEDIA_TYPES = {
    ".zip": "application/zip",
    ".tar.gz": "application/gzip",
    ".tgz": "application/gzip",
    ".tar.bz2": "application/x-bzip2",
    ".tbz2": "application/x-bzip2",
    ".tar.xz": "application/x-xz",
    ".txz": "application/x-xz",
    ".tar": "application/x-tar",
}


class _FetchStopped(Exception):
    """Raised inside ``/package/fetch`` when the client disconnects or the server stops."""


def _archive_media_type(path: Path) -> str:
    low = path.name.lower()
    for suffix, media_type in sorted(
        _ARCHIVE_MEDIA_TYPES.items(), key=lambda item: len(item[0]), reverse=True
    ):
        if low.endswith(suffix):
            return media_type
    return "application/octet-stream"


def _header_value(value: str) -> str:
    """Strip CR/LF and control characters so metadata cannot inject HTTP headers."""
    return "".join(ch for ch in value if 32 <= ord(ch) < 127)


def _package_error_code(exc: Exception) -> str:
    """Classified error code for a :class:`~metacheck.datapackage.PackageError`."""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    text = str(exc).lower()
    if any(word in text for word in ("more than", "bigger than", "zip bomb", "free space")):
        return "unpack_limit"
    if "no folder or archive found" in text:
        return "not_found"
    return "not_archive"


def _stream_temp_file(path: Path, folder: str) -> Iterator[bytes]:
    """Stream *path* in chunks and delete its temporary *folder* once done or aborted."""
    try:
        with open(path, "rb") as fh:
            while chunk := fh.read(_UPLOAD_CHUNK):
                yield chunk
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class _ScratchFileResponse(StreamingResponse):
    """Stream a file of a scratch *folder*, and remove the folder once the response ends.

    However it ends: a body that is never read (the client gone before the first byte) never
    starts the generator, whose own ``finally`` then never runs.
    """

    def __init__(
        self,
        path: Path,
        folder: str,
        *,
        media_type: str,
        headers: Mapping[str, str],
        release: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(_stream_temp_file(path, folder), media_type=media_type, headers=headers)
        self.folder = folder
        self.release = release  # the request's slot, held until the scratch copy is gone

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)
            if self.release is not None:
                self.release()


class _GuardedStreamResponse(StreamingResponse):
    """Stream NDJSON while ensuring *cleanup* runs even if the body is never iterated."""

    def __init__(
        self,
        content: Any,
        *,
        media_type: str,
        headers: Mapping[str, str],
        cleanup: Callable[[], Any],
    ) -> None:
        super().__init__(content, media_type=media_type, headers=headers)
        self._cleanup = cleanup
        self._cleaned = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            if not self._cleaned:
                self._cleaned = True
                await self._cleanup()


def _wants_ndjson(request: Request, mp: Mapping[str, Any] | None = None) -> bool:
    """Whether ``POST /paper/check`` should stream NDJSON progress events."""
    raw = request.query_params.get("stream")
    if (raw is None or not raw.strip()) and mp is not None:
        val = mp.get("stream")
        raw = val if isinstance(val, str) else None
    if raw is not None and raw.strip() != "":
        mode = raw.strip().lower()
        if mode == "ndjson":
            return True
        raise ApiError(400, f"Invalid stream format: {raw}. Supported: ndjson.")
    accept = request.headers.get("accept", "")
    for part in accept.split(","):
        media = part.split(";", 1)[0].strip().lower()
        if media in _NDJSON_MEDIA_TYPES:
            return True
    return False


def _megabytes(n: int) -> str:
    return f"{n / 1024**2:g} MB" if n >= 1024**2 else f"{n:,} bytes"


def _too_big(limit: int) -> Any:
    return _error(413, f"The package is bigger than the {_megabytes(limit)} this server checks.")


def _upload_name(filename: str | None) -> str:
    """The name an upload is kept under: its own base name when that is a plain one.

    The name only ever appears inside the temporary folder, and in the messages that name the
    archive; a name with a folder in it, a control character or an odd length gives ``upload``.
    """
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or name in (".", "..") or len(name.encode()) > 200:
        return "upload"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return "upload"
    return name


class _BodyTooLarge(Exception):
    """Raised while reading a request body that exceeds its configured size limit."""


def _paper_form_slack() -> int:
    """Multipart framing headroom for ``/paper/*`` uploads (scales cleanly in small-limit tests)."""
    return min(_FORM_SLACK, max(8192, MAX_UPLOAD_BYTES))


async def _parse_bounded_form(request: Request, max_body_bytes: int) -> Any:
    """Parse multipart form data with an early ``Content-Length`` check and an incremental cap
    on streamed bytes so oversized uploads are rejected before full ``/tmp`` spooling."""
    declared = request.headers.get("content-length", "").strip()
    if declared.isdigit() and int(declared) > max_body_bytes:
        raise _BodyTooLarge
    seen = 0
    orig_receive = request.receive

    async def capped_receive() -> Any:
        nonlocal seen
        msg = await orig_receive()
        if msg.get("type") == "http.request":
            chunk = msg.get("body") or b""
            seen += len(chunk)
            if seen > max_body_bytes:
                raise _BodyTooLarge
        return msg

    bounded = Request(request.scope, receive=capped_receive)
    return await bounded.form()


async def _store_upload(upload: Any, path: Path, limit: int) -> bool:
    """Copy *upload* to *path* a chunk at a time; ``False`` as soon as it is over *limit* bytes."""
    size = 0
    with open(path, "wb") as out:
        while chunk := await upload.read(_UPLOAD_CHUNK):
            size += len(chunk)
            if size > limit:
                return False
            out.write(chunk)
    return True


def _parse_deadline(value: Any) -> float | None:
    """The optional ``deadline_seconds`` field of ``/package/check`` (a positive finite float)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError(400, "Invalid deadline_seconds: give a positive number of seconds.")
    raw = value.strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        seconds = -1.0
    if not math.isfinite(seconds) or seconds <= 0:
        raise ApiError(400, "Invalid deadline_seconds: give a positive number of seconds.")
    return seconds


def _package_r_slot_wait(
    deadline_at: float | None, r_wait: float, *, now: float | None = None
) -> float:
    """Seconds a package R run may wait for an R slot, and for a free run user (capped at 60 s
    and ``r_wait``).

    Raises :class:`ApiError` (503 ``engine_busy``) when *deadline_at* leaves less than
    :data:`PACKAGE_R_MIN_REMAINING` seconds before R starts.
    """
    cap = min(PACKAGE_R_SLOT_WAIT, r_wait)
    if deadline_at is None:
        return cap
    remaining = deadline_at - (time.monotonic() if now is None else now)
    if remaining < PACKAGE_R_MIN_REMAINING:
        raise _too_little_left(remaining)
    return min(cap, max(0.0, remaining - PACKAGE_R_MIN_REMAINING))


def _too_little_left(remaining: float) -> ApiError:
    """503 ``engine_busy``: *remaining* seconds of the deadline are too few for an R run."""
    return ApiError(
        503,
        f"The R engine is busy: only {max(0.0, remaining):.0f} seconds left of the deadline "
        f"(at least {PACKAGE_R_MIN_REMAINING:g} needed).",
        "engine_busy",
    )


def _package_r_download_timeout(
    deadline_at: float | None, download_seconds: float, *, now: float | None = None
) -> float:
    """Seconds a package R run's link download may take.

    The hosted limit (*download_seconds*), and not the time R needs: no more than the
    deadline leaves once :data:`PACKAGE_R_MIN_REMAINING` seconds are held back for R, but at
    least :data:`PACKAGE_R_DOWNLOAD_FLOOR`. The download is held to it as every repository
    download is (name lookups, connecting, the waits before another try, response headers and
    the body all count; see :mod:`metacheck.datapackage._remote`). Behind a configured HTTPS
    proxy it holds less strictly: there a slow host can take some of R's time, and the answer
    can come after the deadline.
    Raises :class:`ApiError` (503 ``engine_busy``) when *deadline_at* leaves less than
    :data:`PACKAGE_R_MIN_REMAINING` seconds.
    """
    if deadline_at is None:
        return download_seconds
    remaining = deadline_at - (time.monotonic() if now is None else now)
    if remaining < PACKAGE_R_MIN_REMAINING:
        raise _too_little_left(remaining)
    left = max(PACKAGE_R_DOWNLOAD_FLOOR, remaining - PACKAGE_R_MIN_REMAINING)
    return min(download_seconds, left)


def _package_r_timeout(
    deadline_at: float | None, package_r_timeout: float, *, now: float | None = None
) -> float:
    """Seconds a package R run may take: ``min(package_r_timeout, remaining - 15)``.

    Raises :class:`~metacheck.rengine.REngineBusy` when *deadline_at* leaves less than
    :data:`PACKAGE_R_MIN_REMAINING` seconds (or within the :data:`PACKAGE_R_MARGIN` margin).
    """
    from metacheck.rengine import REngineBusy

    if deadline_at is None:
        return package_r_timeout
    remaining = deadline_at - (time.monotonic() if now is None else now)
    if remaining < PACKAGE_R_MIN_REMAINING or remaining <= PACKAGE_R_MARGIN:
        raise REngineBusy(
            f"only {max(0.0, remaining):.0f} seconds left of the deadline "
            f"(at least {PACKAGE_R_MIN_REMAINING:g} needed)"
        )
    return min(package_r_timeout, remaining - PACKAGE_R_MARGIN)


def _package_refusal(
    exc: Exception,
    folder: str,
    extra: Sequence[str] = (),
    *,
    fallback: str = _PACKAGE_UNREADABLE,
) -> str:
    """The text of a refusal: short, and never the folder or visitor link an upload or run used."""
    text = " ".join(str(exc).split())
    for hidden in (folder, *extra):
        if hidden and hidden in text:
            return fallback
    return text[:_PACKAGE_MESSAGE_MAX] or fallback


def _check_options(limits: Limits) -> dict[str, Any]:
    """The arguments of ``check_package`` on this server: the hosted limits, no token of this
    server, and the concepts named by rules (no classifier model is downloaded), as the hosted
    app runs a package."""
    return {
        "max_bytes": limits.unpacked,
        "max_files": limits.files,
        "max_ratio": limits.ratio,
        "max_depth": limits.depth,
        "max_download": limits.download,
        "download_timeout": limits.download_seconds,
        "credentials": False,
        "args": {"data_check": {"concepts": "rules"}},
    }


def _run_package(
    target: str,
    fallback: str,
    folder: str,
    limits: Limits,
    request_id: str,
    *,
    hidden: Sequence[str] = (),
) -> Any:
    """Check the package at *target* (an upload's copy, or a link) and answer for it.

    Runs in a worker thread, as the paper checks do: local modules are off and the run is in
    one run session. *folder* is the upload's folder (``""`` for a link), kept out of messages.
    """
    from metacheck.datapackage import PackageError, check_package
    from metacheck.datapackage._check import _stand_in_paper
    from metacheck.module import run_session, use

    try:
        with use(allow_local=False), run_session():
            chain = check_package(target, **_check_options(limits))
            name = _package_name(chain, fallback)
            report_html = _without_folders(
                _render_report_html(list(chain), _stand_in_paper(name), request_id, untrusted=True)
            )
            checks = [
                {
                    "check": str(o.module),
                    "status": str(o.traffic_light),
                    "result": _without_folders(o.summary_text),
                }
                for o in chain
            ]
    except PackageError as exc:
        return _error(400, _package_refusal(exc, folder, hidden), _package_error_code(exc))
    except Exception as exc:
        LOG.error("Package check failed (%s): %s", request_id, type(exc).__name__)
        return _error(500, _PACKAGE_FAILED)
    return _json(
        {
            "name": name,
            "checks": checks,
            "report_html": report_html,
            "engine": "python",
            "engine_build": _python_build(),
        }
    )


def _run_package_r(
    archive_path: str,
    fallback: str,
    folder: str,
    limits: Limits,
    request_id: str,
    *,
    link_name: str | None = None,
    deadline_at: float | None = None,
    package_r_timeout: float = 300.0,
    r_wait: float = 300.0,
    stop: threading.Event | None = None,
) -> Any:
    """Check the package archive at *archive_path* using R metacheck's repository modules.

    Unpacks directly into the R run folder under *limits* before handing ownership to the run
    user, runs ``run.R`` in ``repository`` mode (``repo_check``, ``code_check``, ``data_check``,
    ``codebook_check``), verifies the build, and scrubs internal folder paths from the answer.
    It waits for a free run user at most as long as for an R slot (:func:`_package_r_slot_wait`
    of *r_wait*).
    """
    from metacheck import rengine
    from metacheck.datapackage._check import _stand_in_paper
    from metacheck.datapackage._open import PackageError, unpack_package

    if rengine.stopping() or (stop is not None and stop.is_set()):
        why = "the server is stopping" if rengine.stopping() else "the client went away"
        return _error(503, f"The request was stopped: {why}.", "engine_stopped")

    scrub: list[str] = []
    chosen_name: list[str] = []
    last_timeout = [package_r_timeout]

    def _note_path(path: Path) -> None:
        scrub.append(str(path))
        with contextlib.suppress(OSError):
            scrub.append(str(path.resolve()))

    def unpacking() -> None:
        # a large archive takes a while: the server stopping, the client going away and the
        # deadline stop it as it unpacks, not only once it is unpacked
        if rengine.stopping():
            raise rengine.REngineStopped("The R run was stopped: the server is stopping")
        if stop is not None and stop.is_set():
            raise rengine.REngineStopped("The R run was stopped")
        _package_r_timeout(deadline_at, package_r_timeout)

    def prepare(pkg_dir: Path) -> tuple[Path, str]:
        _note_path(pkg_dir.parent)
        _note_path(pkg_dir)
        opened = unpack_package(archive_path, pkg_dir, check=unpacking, **limits.unpack_kwargs())
        _note_path(opened.base_dir)
        pkg_name = link_name or opened.name or fallback or "package"
        chosen_name.append(pkg_name)
        return opened.base_dir, pkg_name

    def compute_timeout() -> float:
        timeout = _package_r_timeout(deadline_at, package_r_timeout)
        last_timeout[0] = timeout
        return timeout

    try:
        # fail before touching R when the deadline already leaves too little time
        _package_r_timeout(deadline_at, package_r_timeout)
        # ensure R can run metacheck (raises REngineUnavailable -> 503 on a broken R install)
        rengine.info()
        r_run = rengine.run_repository(
            prepare,
            rengine.REPOSITORY_MODULES,
            timeout=compute_timeout,
            stop=None if stop is None else stop.is_set,
            # for a run user, as for the R slot (and no longer than the deadline leaves)
            wait=_package_r_slot_wait(deadline_at, r_wait),
        )
        known = _checked_build(r_run)
        by_name = dict(r_run.outputs)
        outputs = [by_name.pop(m) for m in rengine.REPOSITORY_MODULES if m in by_name]
        outputs.extend(by_name.values())
        name = chosen_name[0] if chosen_name else (link_name or fallback or "package")
        label = rengine.report_version(known.metacheck_version, known.r_version)
        report_html = _without_folders(
            _render_report_html(outputs, _stand_in_paper(name), request_id, label, untrusted=True),
            extra=scrub,
        )
        checks = [
            {
                "check": str(o.module),
                "status": str(o.traffic_light),
                "result": _without_folders(o.summary_text, extra=scrub),
            }
            for o in outputs
        ]
    except PackageError as exc:
        return _error(400, _package_refusal(exc, folder, scrub), _package_error_code(exc))
    except ApiError as exc:
        return _error(exc.status, _without_folders(exc.message, extra=scrub), exc.code)
    except rengine.REngineError as exc:
        # R's own error text names the files it read, in the run's folder
        failure = _r_failure(exc, last_timeout[0])
        return _error(failure.status, _without_folders(failure.message, extra=scrub), failure.code)
    except Exception as exc:
        LOG.error("Package check failed (%s): %s", request_id, type(exc).__name__)
        return _error(500, _PACKAGE_FAILED)
    return _json(
        {
            "name": name,
            "checks": checks,
            "report_html": report_html,
            "engine": "r",
            "engine_build": _r_build(
                known.r_version, known.metacheck_version, known.metacheck_commit
            ),
        }
    )


def _without_folders(text: Any, extra: Sequence[str] = ()) -> Any:
    """*text* with this server's temporary package and R run folders taken out of it.

    A module can name the folder it was given: data_check's report names each repository by its
    local path, which is the folder the package was unpacked to, and R's error text names the
    files it read. Those folders (the library's ``metacheck-package-`` folder, the upload's own,
    and an R run's folder, named in *extra* or not) are shown as ``package`` instead.
    """
    if not isinstance(text, str):
        return text
    from metacheck.rengine import isolation

    for folder in sorted({f.rstrip("/\\") for f in extra if f}, key=len, reverse=True):
        text = text.replace(folder, "package")
    bases = {tempfile.gettempdir().rstrip("/\\")}
    run_dir = isolation().run_dir
    if run_dir is not None:
        bases.add(str(run_dir).rstrip("/\\"))
    prefix = "|".join(re.escape(b) for b in sorted(bases, key=len, reverse=True))
    sep = r"[\\/]"  # a Windows path is written with backslashes, a posix one with slashes
    segment = r"[^\\/\s\"'<>]+"
    package = rf"metacheck-package-{segment}{sep}package"
    upload = rf"pytacheck-upload-{segment}"
    run = rf"metacheck-r-{segment}(?:{sep}package)?"
    return re.sub(rf"(?:{prefix}){sep}(?:{package}|{upload}|{run})", "package", text)


def _package_name(chain: Any, fallback: str) -> str:
    """The package's name from its run record; *fallback* (the file's name) if it has none."""
    package = getattr(getattr(chain, "run_record", None), "package", None) or {}
    name = package.get("name") if isinstance(package, dict) else None
    return str(name) if name else (fallback or "package")


def create_app() -> FastAPI:
    """Build the FastAPI application."""
    from starlette.concurrency import run_in_threadpool

    from metacheck import rengine
    from metacheck._version import __version__
    from metacheck.archives.api_keys import api_keys_use
    from metacheck.http import check_interrupt
    from metacheck.module import run_session, use
    from metacheck.utils import options

    key = api_key()
    engine_default = default_engine()
    _configure_llm()
    limit = max_checks()
    r_limit = max_r_runs()
    r_timeout = _seconds("R_TIMEOUT", 240.0, zero=False)
    package_r_timeout = _seconds("PACKAGE_R_TIMEOUT", 300.0, zero=False)
    r_wait = _seconds("R_SLOT_WAIT", 300.0)
    iso = rengine.isolation()
    users = rengine.run_user_count(iso)
    if iso.on and r_limit > users:
        named = (
            f"names {users} run user(s)"
            if users == len(iso.users)
            else f"names {len(iso.users)} run users, which are {users} user(s) (one uid, one user)"
        )
        raise ApiConfigError(
            f"{env_name('API_MAX_R_RUNS')} is {r_limit}, but {env_name('R_RUN_USER')} {named}: "
            "each R run at a time needs a run user of its own"
        )
    gate = _KeyGate()
    semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
        weakref.WeakKeyDictionary()
    )
    r_semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
        weakref.WeakKeyDictionary()
    )

    def semaphore(r: bool = False) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        known = r_semaphores if r else semaphores
        sem = known.get(loop)
        if sem is None:
            sem = known[loop] = asyncio.Semaphore(r_limit if r else limit)
        return sem

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        from metacheck import config as _config
        from metacheck.io.bibr import close_chewer, open_chewer

        # the keys of a server are shared by its visitors: messages about them say so
        # (plumber sets this for each /module request). Silence Rich progress bars
        # inside API workers unless the operator explicitly configured VERBOSE.
        old = options({"metacheck.keys.shared": True})
        had_verbose = "verbose" in _config._state
        prev_verbose = _config._state.get("verbose")
        if env_get("VERBOSE") is None:
            _config.verbose(False)
        open_chewer()
        rengine.allow_runs()
        # a run user belongs to one server: this one holds those no other process holds (each
        # one's lock, until it stops), and runs R, sweeps and removes run folders only for them
        await run_in_threadpool(rengine.claim_run_users)
        try:
            # an R run of a server that was killed outlives it: its run users start empty, and
            # the run folders it left (copies of strangers' papers) go
            left = await run_in_threadpool(rengine.sweep_run_users)
            if left:
                LOG.warning("Ended %d process(es) of the run users left by an earlier server", left)
            removed = await run_in_threadpool(rengine.remove_left_runs)
            if removed:
                LOG.warning("Removed %d run folder(s) left by an earlier server", removed)
            try:
                with _stop_r_on_signals():
                    yield
            finally:
                # R runs stopped (at the signal, or here for a server stopped otherwise) and no
                # process of a run user outlives the server
                await run_in_threadpool(rengine.shutdown)
        finally:
            await run_in_threadpool(close_chewer)
            # the server is done: its run users go to the next server, and this process may run
            # R again (another app, a caller of metacheck.rengine); uvicorn ends the lifespan only
            # once no request is left
            await run_in_threadpool(rengine.release_run_users)
            rengine.allow_runs()
            options(old)
            if env_get("VERBOSE") is None:
                if had_verbose:
                    _config._state["verbose"] = prev_verbose
                else:
                    _config._state.pop("verbose", None)

    app = FastAPI(
        lifespan=lifespan,
        title="metacheck API (pytacheck)",
        description=(
            "API for analyzing academic papers. Upload bibr JSON (from the bibr extraction "
            "pipeline) to extract metadata, authors, references, and run metacheck modules."
        ),
        version=__version__,
    )
    app.state.max_checks = limit
    app.state.max_r_runs = r_limit
    fetch_mode = package_fetch_mode()
    if fetch_mode == "only":  # inside the key check: a caller without the key learns nothing
        app.add_middleware(_OnlyRoutes, paths=(_OPEN_PATH, "/package/fetch"))
    if key is None:
        LOG.warning("%s is not set: the API accepts requests without a key", API_KEY_ENV)
    else:
        app.add_middleware(_BearerAuth, key=key)

    async def in_check_slot(
        request: Request, work: Callable[[], Any], *, gate_mode: str | None = None
    ) -> Any:
        """Run *work* (a Python check) in a worker thread, in one of the checks' slots.

        Acquires *gate_mode* (``"shared"`` or ``"exclusive"``) before taking a check slot so a
        custom-key request waiting behind an R run never starves Python checks. On cancellation,
        signals *left* and waits for the worker thread to finish before releasing slot and gate."""
        left, gone = threading.Event(), asyncio.Event()
        watcher = asyncio.create_task(_watch_request(request, left, gone, server=False))

        def checked() -> Any:
            try:
                with _python_check(left.is_set):
                    return work()
            except ApiError as exc:
                return _error(exc.status, exc.message, exc.code)

        slot = semaphore()
        entered_gate = False
        try:
            if gate_mode is not None:
                if not await gate.acquire_async(exclusive=(gate_mode == "exclusive"), gone=gone):
                    return _error(503, _CLIENT_LEFT, "engine_stopped")
                entered_gate = True
            if not await _acquire(slot, None, gone):
                return _error(503, _CLIENT_LEFT, "engine_stopped")
            try:
                return await _until_ended(
                    asyncio.ensure_future(
                        run_in_threadpool(contextvars.copy_context().run, checked)
                    ),
                    left,
                )
            finally:
                slot.release()
        finally:
            if entered_gate:
                gate.release(exclusive=(gate_mode == "exclusive"))
            watcher.cancel()

    def too_large(upload: Any) -> bool:
        """Whether the form parser counted more bytes than an upload may have (nothing is read)."""
        size = getattr(upload, "size", None)
        return size is not None and size > MAX_UPLOAD_BYTES

    def _paper_too_large() -> Any:
        return _error(
            413, f"File too large. Maximum size is {MAX_UPLOAD_BYTES // (1024 * 1024)}MB."
        )

    async def _parse_paper_upload(request: Request) -> tuple[bytes, str, dict[str, Any]] | Any:
        try:
            form = await _parse_bounded_form(request, MAX_UPLOAD_BYTES + _paper_form_slack())
        except _BodyTooLarge:
            return _paper_too_large()
        except Exception:
            return _error(400, "No file uploaded. Please use the 'file' field.")
        try:
            files = form.getlist("file")
            fields = {k: v for k, v in form.items() if isinstance(v, str)}
            uploads = [f for f in files if not isinstance(f, str)]
            if not uploads:
                return _error(400, "No file uploaded. Please use the 'file' field.")
            if len(uploads) > 1:
                return _error(400, "Please upload only one file at a time.")
            upload = uploads[0]
            data = b"" if too_large(upload) else await upload.read()  # type: ignore[union-attr]
            if too_large(upload) or len(data) > MAX_UPLOAD_BYTES:
                return _paper_too_large()
            filename = getattr(upload, "filename", "") or ""
            return data, filename, fields
        finally:
            await form.close()

    async def with_uploaded_paper(
        request: Request,
        endpoint: str,
        handler: Callable[[Any, dict[str, Any], str], Any],
        prevalidate: Callable[[dict[str, Any]], tuple[Any, ...] | None] | None = None,
        uses_r: Callable[[dict[str, Any]], bool] | None = None,
    ) -> Any:
        request_id = str(uuid.uuid4())
        LOG.info("Request started (%s): %s", endpoint, request_id)
        parsed = await _parse_paper_upload(request)
        if not isinstance(parsed, tuple):
            return parsed
        data, filename, fields = parsed

        def run() -> Any:
            check_interrupt()  # the client may have left while this request waited for its turn
            if prevalidate is not None:
                problem = prevalidate(fields)
                if problem is not None:
                    return _error(*problem)
            try:
                paper = _read_upload(data, filename, request_id)
            except ApiError as exc:
                return _error(exc.status, exc.message)
            _UPLOAD.set((data, filename))
            try:
                result = handler(paper, fields, request_id)
            except ApiError as exc:
                return _error(exc.status, exc.message, exc.code)
            return result if hasattr(result, "status_code") else _json(result)

        keys = _request_keys(fields) if endpoint == "module" else {}
        has_keys = any(v.strip() for v in keys.values())

        def work_python() -> Any:
            # blocking: runs in a worker thread, never with local modules, in a run session
            # (_KeyGate was already acquired before the check slot by in_check_slot)
            if not has_keys:
                with use(allow_local=False), run_session():
                    return run()
            # the sender's own keys (key_github, ...) take the place of the server's for
            # this request only: set as options, and restored when it ends.
            with use(allow_local=False), run_session():
                restore = api_keys_use(keys, shared=True)
                try:
                    return run()
                finally:
                    options(restore)

        if uses_r is None or not uses_r(fields):
            return await in_check_slot(
                request, work_python, gate_mode="exclusive" if has_keys else "shared"
            )

        def work_r() -> Any:
            with gate.shared(r=True), use(allow_local=False), run_session():
                return run()

        # the client going away, or the server stopping, stops an R run (and the wait for an
        # R slot)
        stop, gone = threading.Event(), asyncio.Event()
        watcher = asyncio.create_task(_watch_request(request, stop, gone))
        context = contextvars.copy_context()
        context.run(_STOP.set, stop)
        try:
            r_slot = semaphore(r=True)
            if not await _acquire(r_slot, r_wait, gone):
                if gone.is_set():
                    why = "the server is stopping" if rengine.stopping() else "the client went away"
                    return _error(503, f"The request was stopped: {why}.", "engine_stopped")
                return _error(
                    503,
                    f"The R engine is busy: no R run could start within {r_wait:g} seconds.",
                    "engine_busy",
                )
            try:
                # cancelled while R runs: R is stopped, and the R slot kept until it has ended
                return await _until_ended(
                    asyncio.ensure_future(run_in_threadpool(context.run, work_r)), stop
                )
            finally:
                r_slot.release()
        finally:
            watcher.cancel()

    # in the event loop, not in a worker thread: those may all be taken by checks
    @app.get("/health")
    async def health() -> Any:
        return _json({"status": "ok", "timestamp": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})

    async def r_info(refresh: bool = False) -> REngineInfo:
        """R's versions and modules (:func:`metacheck.rengine.info`). R is asked only in an R
        slot, waited for at most R_INFO_SLOT_WAIT seconds: no request starts R beside the runs."""
        if not refresh:
            known = await run_in_threadpool(rengine.known_info)
            if known is not None:
                return known
        wait = min(r_wait, R_INFO_SLOT_WAIT)
        slot = semaphore(r=True)
        if not await _acquire(slot, wait, asyncio.Event()):
            raise rengine.REngineBusy(f"no R slot came free within {wait:g} seconds")
        try:
            # cancelled while R answers: the R slot is kept until it has answered
            return await _until_ended(
                asyncio.ensure_future(run_in_threadpool(rengine.info, None, refresh=refresh))
            )
        finally:
            slot.release()

    @app.get("/engines")
    async def engines(refresh: str | None = None) -> Any:
        r: dict[str, Any] = {"available": False, "error": None, "code": None, "modules": []}
        r.update(_r_build())
        try:
            found = await r_info(parse_bool(refresh, default=False))
        except rengine.REngineError as exc:
            failure = _r_info_failure(exc)
            r.update(error=failure.message, code=failure.code)
        else:
            r.update(available=True, modules=list(found.modules))
            r.update(_r_build(found.r_version, found.metacheck_version, found.metacheck_commit))
        return _json(
            {
                "default": engine_default,
                "engines": {"python": {"available": True, **_python_build()}, "r": r},
                "limits": {
                    "max_checks": limit,
                    "max_r_runs": r_limit,
                    "r_timeout_seconds": r_timeout,
                    "package_r_timeout_seconds": package_r_timeout,
                    "r_slot_wait_seconds": r_wait,
                },
            }
        )

    @app.get("/paper/modules")
    async def modules(engine: str | None = None) -> Any:
        try:
            if _engine({"engine": engine}, engine_default) == "r":
                try:
                    mods = [m for m in (await r_info()).modules if m not in _PACKAGE_ONLY_MODULES]
                except rengine.REngineError as exc:
                    raise _r_info_failure(exc) from exc
                return _json({"modules": mods, "count": len(mods)})
        except ApiError as exc:
            return _error(exc.status, exc.message, exc.code)

        def python_modules() -> Any:
            with use(allow_local=False):
                mods = available_modules()
            return _json({"modules": mods, "count": len(mods)})

        return await run_in_threadpool(python_modules)

    @app.post("/paper/info")
    async def info(request: Request) -> Any:
        def handler(paper: Any, mp: dict[str, Any], _rid: str) -> Any:
            fields = (
                mp["fields"].split(",")
                if mp.get("fields") is not None
                else ["title", "keywords", "doi", "description"]
            )
            return info_fields(paper, fields)

        return await with_uploaded_paper(request, "info", handler)

    @app.post("/paper/authors")
    async def authors(request: Request) -> Any:
        from metacheck.papers.tables import paper_table

        return await with_uploaded_paper(
            request, "authors", lambda p, _m, _r: paper_table(p, "author")
        )

    @app.post("/paper/references")
    async def references(request: Request) -> Any:
        return await with_uploaded_paper(request, "references", lambda p, _m, _r: _table(p.bib))

    @app.post("/paper/cross-references")
    async def cross_references(request: Request) -> Any:
        return await with_uploaded_paper(
            request, "cross-references", lambda p, _m, _r: _table(p.xref)
        )

    @app.post("/paper/search")
    async def search(request: Request) -> Any:
        from metacheck.text.search import text_search

        def pre(mp: dict[str, Any]) -> tuple[int, str] | None:
            if not mp.get("pattern"):
                return 400, "Query parameter 'pattern' is required"
            return None

        def handler(paper: Any, mp: dict[str, Any], _rid: str) -> Any:
            params: dict[str, Any] = {"pattern": mp["pattern"]}
            if mp.get("return") is not None:
                params["return_"] = mp["return"]
            for r_name, py_name in (
                ("ignore.case", "ignore_case"),
                ("fixed", "fixed"),
                ("perl", "perl"),
            ):
                if mp.get(r_name) is not None:
                    params[py_name] = parse_bool(mp[r_name], default=False)
            # `section`: the section type(s) to search, comma-separated (e.g.
            # "method,results"). metacheck forwards it to text_search(), which
            # has no such argument, so every request using it failed (U2).
            target: Any = paper
            if mp.get("section"):
                from metacheck.text.search import sentence_table

                wanted = [x.strip().lower() for x in str(mp["section"]).split(",") if x.strip()]
                table, _ = sentence_table(paper, tables=True)
                types = table["section_type"].astype("string").str.lower()
                table = table.loc[types.isin(wanted).fillna(False).astype(bool)]
                target = table.reset_index(drop=True)
                # searching the references is what asking for them means
                params["include_refs"] = "references" in wanted
            try:
                return text_search(target, **params)
            except (ValueError, TypeError) as exc:
                raise ApiError(500, str(exc)) from exc

        return await with_uploaded_paper(request, "search", handler, pre)

    @app.post("/paper/module")
    async def run_module(request: Request) -> Any:
        def pre(mp: dict[str, Any]) -> tuple[int, str] | None:
            name = mp.get("name")
            if not name:
                return 400, "Module name parameter 'name' is required"
            mods = available_modules()
            if name not in mods:
                return 400, f"Module '{name}' not found. Available modules: {', '.join(mods)}"
            return None

        def handler(paper: Any, mp: dict[str, Any], _rid: str) -> Any:
            try:
                return _run_module(paper, mp["name"])
            except Exception as exc:
                raise ApiError(500, f"Error running module '{mp['name']}': {exc}") from exc

        return await with_uploaded_paper(request, "module", handler, pre)

    @app.post("/paper/check")
    async def check(request: Request) -> Any:
        from metacheck.module import ModuleError
        from metacheck.papers.tables import paper_table

        def pre(mp: dict[str, Any]) -> tuple[Any, ...] | None:
            try:
                engine = _engine(mp, engine_default)
                include_report = parse_bool(mp.get("report"), default=True)
                _report_style(mp, engine, include_report)
                if engine == "r":
                    _r_selection(mp)
                    return None
            except ApiError as exc:
                return exc.status, exc.message, exc.code
            except ModuleError as exc:
                return 400, f"Invalid preset: {exc}"
            if parse_bool(mp.get("chain"), default=False):
                return 400, "'chain' runs R metacheck's modules in a chain: it needs engine=r."
            mods = available_modules()
            invalid = [m for m in parse_modules(mp.get("modules"), available=mods) if m not in mods]
            if invalid:
                return (
                    400,
                    f"Invalid modules: {', '.join(invalid)}. Available modules: {', '.join(mods)}",
                )
            if mp.get("preset") and not mp.get("modules"):
                try:
                    _check_selection(mp)
                except ModuleError as exc:
                    return 400, f"Invalid preset: {exc}"
            return None

        def run_r(
            paper: Any,
            mp: dict[str, Any],
            report_style: str,
            on_progress: Callable[[dict[str, Any]], None] | None = None,
        ) -> tuple[list[str], RRun, str, str, Any]:
            entries = _r_selection(mp)
            names = [name for name, _ in entries]
            stop = _STOP.get(None)
            with tempfile.TemporaryDirectory(prefix="pytacheck-api-r-") as folder:
                try:
                    r_run = rengine.run(
                        _r_paper(paper, folder),
                        names,
                        args={name: args for name, args in entries if args},
                        chain=parse_bool(mp.get("chain"), default=False),
                        report_style=report_style,
                        timeout=r_timeout,
                        stop=None if stop is None else stop.is_set,
                        wait=r_wait,  # for a run user, as for the R slot
                        on_progress=on_progress,
                    )
                except rengine.REngineError as exc:
                    raise _r_failure(exc, r_timeout) from exc
            known = _checked_build(r_run)
            return (
                names,
                r_run,
                known.metacheck_version,
                rengine.report_version(known.metacheck_version, known.r_version),
                _r_build(known.r_version, known.metacheck_version, known.metacheck_commit),
            )

        def run_python(
            paper: Any,
            mp: dict[str, Any],
            on_progress: Callable[[dict[str, Any]], None] | None = None,
        ) -> tuple[list[str], Any]:
            entries = _check_selection(mp)
            names = [str(ref) for ref, _ in entries]
            return names, _run_modules(paper, entries, on_progress=on_progress)

        def build_response(
            paper: Any,
            mp: dict[str, Any],
            request_id: str,
            on_progress: Callable[[dict[str, Any]], None] | None = None,
        ) -> dict[str, Any]:
            from metacheck._version import UPSTREAM

            engine = _engine(mp, engine_default)
            include_report = parse_bool(mp.get("report"), default=True)
            report_style = _report_style(mp, engine, include_report)
            r_report_html: str | None = None
            r_report_error: str | None = None
            if engine == "r":
                names, r_run, version, label, build = run_r(
                    paper, mp, report_style, on_progress=on_progress
                )
                full = r_run.outputs
                r_report_html = r_run.report_html
                r_report_error = r_run.report_error
            else:
                (names, full), version, label = (
                    run_python(paper, mp, on_progress=on_progress),
                    UPSTREAM["version"],
                    None,
                )
                build = _python_build()
            results = {name: _serialize_module_result(o) for name, o in full.items()}
            report_style_used: str | None
            if include_report:
                if report_style == "checklist" and r_report_html:
                    report_html = r_report_html
                    report_style_used = "checklist"
                else:
                    if report_style == "checklist":
                        LOG.warning(
                            "R checklist report unavailable (%s); falling back to pytacheck layout: %s",
                            request_id,
                            r_report_error or "R returned no checklist HTML",
                        )
                    report_html = _render_report_html(list(full.values()), paper, request_id, label)
                    report_style_used = "pytacheck"
            else:
                report_html = ""
                report_style_used = None
            return {
                "metacheck_version": version,
                "engine": engine,
                "engine_build": build,
                "chain": engine == "r" and parse_bool(mp.get("chain"), default=False),
                "paper_info": info_fields(
                    paper, ["title", "keywords", "doi", "submission", "received", "accepted"]
                ),
                "authors": paper_table(paper, "author"),
                "references": _table(paper.bib),
                "cross_references": _table(paper.xref),
                "modules_run": names,
                "results": results,
                "report_html": report_html,
                # null when report=false: no page was made
                "report_style_used": report_style_used,
            }

        def handler(paper: Any, mp: dict[str, Any], request_id: str) -> Any:
            return build_response(paper, mp, request_id)

        def uses_r(mp: dict[str, Any]) -> bool:
            try:
                if _engine(mp, engine_default) != "r":
                    return False
                _report_style(mp, "r", parse_bool(mp.get("report"), default=True))
                return True
            except ApiError:
                return False  # refused before any engine runs

        try:
            early_stream = _wants_ndjson(request)
        except ApiError as exc:
            return _error(exc.status, exc.message, exc.code)
        if not early_stream and "stream" not in request.query_params:
            parsed_check = await _parse_paper_upload(request)
            if not isinstance(parsed_check, tuple):
                return parsed_check
            data, filename, fields = parsed_check
            try:
                stream_ndjson = _wants_ndjson(request, fields)
            except ApiError as exc:
                return _error(exc.status, exc.message, exc.code)
            if not stream_ndjson:
                # Re-use parsed bytes directly under the standard execution path.
                request_id = str(uuid.uuid4())
                LOG.info("Request started (%s): %s", "check", request_id)

                def run_sync() -> Any:
                    check_interrupt()  # the client may have left while this one waited its turn
                    problem = pre(fields)
                    if problem is not None:
                        return _error(*problem)
                    try:
                        paper = _read_upload(data, filename, request_id)
                    except ApiError as exc:
                        return _error(exc.status, exc.message)
                    _UPLOAD.set((data, filename))
                    try:
                        return _json(handler(paper, fields, request_id))
                    except ApiError as exc:
                        return _error(exc.status, exc.message, exc.code)

                runs_r = uses_r(fields)

                if not runs_r:

                    def work_sync_py() -> Any:
                        with use(allow_local=False), run_session():
                            return run_sync()

                    return await in_check_slot(request, work_sync_py, gate_mode="shared")

                def work_sync_r() -> Any:
                    with gate.shared(r=True), use(allow_local=False), run_session():
                        return run_sync()

                stop, gone = threading.Event(), asyncio.Event()
                watcher = asyncio.create_task(_watch_request(request, stop, gone))
                context = contextvars.copy_context()
                context.run(_STOP.set, stop)
                try:
                    r_slot = semaphore(r=True)
                    if not await _acquire(r_slot, r_wait, gone):
                        if gone.is_set():
                            why = (
                                "the server is stopping"
                                if rengine.stopping()
                                else "the client went away"
                            )
                            return _error(503, f"The request was stopped: {why}.", "engine_stopped")
                        return _error(
                            503,
                            f"The R engine is busy: no R run could start within {r_wait:g} seconds.",
                            "engine_busy",
                        )
                    try:
                        return await _until_ended(
                            asyncio.ensure_future(run_in_threadpool(context.run, work_sync_r)), stop
                        )
                    finally:
                        r_slot.release()
                finally:
                    watcher.cancel()

        else:
            parsed_check = await _parse_paper_upload(request)
            if not isinstance(parsed_check, tuple):
                return parsed_check
            data, filename, fields = parsed_check

        request_id = str(uuid.uuid4())
        LOG.info("Request started (%s): %s", "check-ndjson", request_id)
        problem = await run_in_threadpool(pre, fields)  # may ask R for its version
        if problem is not None:
            return _error(*problem)

        stop, gone = threading.Event(), asyncio.Event()
        is_r = uses_r(fields)
        watcher = asyncio.create_task(_watch_request(request, stop, gone, server=is_r))
        context = contextvars.copy_context()
        context.run(_STOP.set, stop)
        slot = semaphore(r=is_r)
        wait = r_wait if is_r else None
        entered_gate = False
        if not is_r:
            if not await gate.acquire_async(exclusive=False, gone=gone):
                watcher.cancel()
                return _error(503, _CLIENT_LEFT, "engine_stopped")
            entered_gate = True
        if not await _acquire(slot, wait, gone):
            if entered_gate:
                gate.release(exclusive=False)
            watcher.cancel()
            if gone.is_set():
                why = "the server is stopping" if rengine.stopping() else "the client went away"
                return _error(503, f"The request was stopped: {why}.", "engine_stopped")
            return _error(
                503,
                f"The R engine is busy: no R run could start within {r_wait:g} seconds.",
                "engine_busy",
            )

        def guard() -> contextlib.AbstractContextManager[None]:
            if is_r:  # R is stopped by its own stop event
                return contextlib.nullcontext()
            return _python_check(stop.is_set)

        def read() -> Any:
            with guard():
                return _read_upload(data, filename, request_id)

        released = False
        running: asyncio.Future[Any] | None = None
        handed_off = False

        def release_slot() -> None:
            nonlocal released
            if not released:
                released = True
                slot.release()
                if entered_gate:
                    gate.release(exclusive=False)

        async def cleanup() -> None:
            stop.set()
            if running is not None:
                with anyio.CancelScope(shield=True):
                    while not running.done():
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.wait({running})
                if not running.cancelled():
                    with contextlib.suppress(Exception):
                        running.exception()
            release_slot()
            watcher.cancel()

        try:
            try:
                paper = await _until_ended(
                    asyncio.ensure_future(run_in_threadpool(context.run, read)), stop
                )
            except ApiError as exc:
                return _error(exc.status, exc.message, exc.code)

            loop = asyncio.get_running_loop()
            queue: asyncio.Queue[bytes | None] = asyncio.Queue()

            def emit(payload: dict[str, Any]) -> None:
                line = orjson.dumps(_plain(payload)) + b"\n"
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(queue.put_nowait, line)

            def work_stream() -> None:
                try:
                    stream_gate = gate.shared(r=True) if is_r else contextlib.nullcontext()
                    with guard(), stream_gate, use(allow_local=False), run_session():
                        _UPLOAD.set((data, filename))
                        response = build_response(paper, fields, request_id, on_progress=emit)
                        total = len(response["modules_run"])
                        emit(
                            {
                                "event": "complete",
                                "completed": total,
                                "total": total,
                                "result": response,
                            }
                        )
                except ApiError as exc:
                    emit(
                        {
                            "event": "error",
                            "error": exc.message,
                            "code": exc.code,
                            "status": exc.status,
                        }
                    )
                except Exception as exc:
                    LOG.error(
                        "Streaming paper check failed (%s): %s", request_id, type(exc).__name__
                    )
                    emit({"event": "error", "error": "Internal server error", "status": 500})
                finally:
                    with contextlib.suppress(RuntimeError):
                        loop.call_soon_threadsafe(queue.put_nowait, None)

            running = asyncio.ensure_future(run_in_threadpool(context.run, work_stream))

            async def stream_body() -> AsyncIterator[bytes]:
                try:
                    while True:
                        chunk = await queue.get()
                        if chunk is None:
                            break
                        yield chunk
                finally:
                    await cleanup()

            handed_off = True
            return _GuardedStreamResponse(
                stream_body(),
                media_type="application/x-ndjson",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                cleanup=cleanup,
            )
        finally:
            if not handed_off:
                await cleanup()

    @app.post("/paper/check/batch")
    async def check_batch(request: Request) -> Any:
        from metacheck._version import UPSTREAM
        from metacheck.module import ModuleError
        from metacheck.papers.model import PaperList
        from metacheck.papers.tables import paper_table

        max_batch_files = 64
        request_id = str(uuid.uuid4())
        LOG.info("Request started (check/batch): %s", request_id)
        try:
            form = await _parse_bounded_form(
                request, max_batch_files * MAX_UPLOAD_BYTES + _paper_form_slack()
            )
        except _BodyTooLarge:
            return _paper_too_large()
        except Exception:
            return _error(400, "No file uploaded. Please use the 'file' field.")
        try:
            files = form.getlist("file")
            fields = {k: v for k, v in form.items() if isinstance(v, str)}
            uploads = [f for f in files if not isinstance(f, str)]
            if not uploads:
                return _error(400, "No file uploaded. Please use the 'file' field.")
            if len(uploads) > max_batch_files:
                return _error(400, f"Too many files in one batch (maximum is {max_batch_files}).")
            raw_uploads: list[tuple[bytes, str]] = []
            oversized = any(too_large(upload) for upload in uploads)  # none is read then
            for upload in uploads:
                data = b"" if oversized else await upload.read()  # type: ignore[union-attr]
                if oversized or len(data) > MAX_UPLOAD_BYTES:
                    return _paper_too_large()
                raw_uploads.append((data, getattr(upload, "filename", "") or ""))
        finally:
            await form.close()

        def work() -> Any:
            with use(allow_local=False), run_session():
                check_interrupt()  # the client may have left while this request waited its turn
                try:
                    engine = _engine(fields, engine_default)
                except ApiError as exc:
                    return _error(exc.status, exc.message, exc.code)
                if engine != "python":
                    return _error(400, "Batch checking is only supported with engine=python.")
                mods = available_modules()
                invalid = [m for m in parse_modules(fields.get("modules")) if m not in mods]
                if invalid:
                    return _error(
                        400,
                        f"Invalid modules: {', '.join(invalid)}. "
                        f"Available modules: {', '.join(mods)}",
                    )
                try:
                    entries = _check_selection(fields)
                except ModuleError as exc:
                    return _error(400, f"Invalid preset: {exc}")
                try:
                    papers = _read_uploads(raw_uploads, request_id)
                except ApiError as exc:
                    return _error(exc.status, exc.message, exc.code)
                paper_list = PaperList(papers)
                names = [str(ref) for ref, _ in entries]
                full = _run_modules(paper_list, entries)
                results = {
                    name: {
                        "module": o.module,
                        "title": o.title,
                        "table": o.table,
                        "summary_table": o.summary_table,
                        "summary_text": o.summary_text,
                        "report": _report_text(o.report),
                        "traffic_light": o.traffic_light,
                    }
                    for name, o in full.items()
                }
                include_report = parse_bool(fields.get("report"), default=True)
                if include_report:
                    report_html = _render_report_html(
                        list(full.values()), paper_list, request_id, None
                    )
                    report_style_used: str | None = _report_style({}, "python", True)
                else:
                    report_html = ""
                    report_style_used = None
                paper_entries = [
                    {
                        "paper_id": p.paper_id,
                        "paper_info": info_fields(
                            p, ["title", "keywords", "doi", "submission", "received", "accepted"]
                        ),
                        "authors": paper_table(p, "author"),
                        "references": _table(p.bib),
                        "cross_references": _table(p.xref),
                    }
                    for p in papers
                ]
                return _json(
                    {
                        "metacheck_version": UPSTREAM["version"],
                        "engine": "python",
                        "engine_build": _python_build(),
                        "paper_count": len(papers),
                        "papers": paper_entries,
                        "modules_run": names,
                        "results": results,
                        "report_html": report_html,
                        "report_style_used": report_style_used,
                    }
                )

        return await in_check_slot(request, work, gate_mode="shared")

    @app.post("/package/check")
    async def package_check(request: Request) -> Any:
        from metacheck.app import package as hosted
        from metacheck.datapackage import PackageError, is_link, parse_link
        from metacheck.datapackage._remote import _normalise, fetch_archive

        started = time.monotonic()
        request_id = str(uuid.uuid4())
        LOG.info("Request started (package check): %s", request_id)
        limits = hosted.HOSTED  # read per request, so the limits can be changed in one place
        try:
            form = await _parse_bounded_form(request, limits.download + _FORM_SLACK)
        except _BodyTooLarge:
            return _too_big(limits.download)  # refused before the body is spooled to disk
        except Exception:
            return _error(400, _PACKAGE_FORM, "invalid_request")
        try:
            engine_raw = form.get("engine")
            if engine_raw is not None and not isinstance(engine_raw, str):
                return _error(400, _PACKAGE_FORM, "invalid_request")
            try:
                engine = _engine({"engine": engine_raw}, "python")
                deadline = _parse_deadline(form.get("deadline_seconds"))
            except ApiError as exc:
                return _error(exc.status, exc.message, exc.code or "invalid_request")
            deadline_at = None if deadline is None else started + deadline
            files, fields = form.getlist("file"), form.getlist("link")
            if any(isinstance(f, str) for f in files) or any(
                not isinstance(v, str) for v in fields
            ):
                return _error(400, _PACKAGE_FORM, "invalid_request")
            uploads = [f for f in files if not isinstance(f, str)]
            links = [str(v).strip() for v in fields if str(v).strip()]
            if uploads and links:
                return _error(400, _PACKAGE_BOTH, "invalid_request")
            if len(uploads) > 1 or len(links) > 1:
                return _error(400, _PACKAGE_MANY, "invalid_request")
            if not uploads and not links:
                return _error(400, _PACKAGE_NEITHER, "invalid_request")
            if links and not package_links_enabled():
                return _error(400, _PACKAGE_LINKS_OFF, "refused_link")

            async def checked_upload_python(upload: Any) -> Any:
                name = _upload_name(getattr(upload, "filename", None))
                folder = tempfile.mkdtemp(prefix="pytacheck-upload-")
                try:
                    path = Path(folder) / name
                    if not await _store_upload(upload, path, limits.download):
                        return _too_big(limits.download)
                    await form.close()
                    return await in_check_slot(
                        request, lambda: _run_package(str(path), name, folder, limits, request_id)
                    )
                finally:
                    shutil.rmtree(folder, ignore_errors=True)

            async def checked_link_python(text: str) -> Any:
                await form.close()
                # check_package reads a value that is not a web link as a folder or archive path,
                # so the text is read the way parse_link reads it and passed on in that https form
                link = _normalise(text)
                try:
                    found = parse_link(link)
                except PackageError as exc:
                    return _error(
                        400,
                        _package_refusal(exc, "", (text, link), fallback=_PACKAGE_NOT_LINK),
                        _package_error_code(exc),
                    )
                if not is_link(link):
                    return _error(400, _PACKAGE_NOT_LINK, "refused_link")
                hidden = (text, link, found.url, found.archive_url)
                return await in_check_slot(
                    request,
                    lambda: _run_package(link, "package", "", limits, request_id, hidden=hidden),
                )

            if engine == "python":
                return (
                    await checked_upload_python(uploads[0])
                    if uploads
                    else await checked_link_python(links[0])
                )

            # -- engine == "r" --------------------------------------------------------------
            try:
                await run_in_threadpool(rengine.known_info)
            except rengine.REngineError as exc:
                failure = _r_failure(exc, package_r_timeout)
                return _error(failure.status, failure.message, failure.code)
            if rengine.stopping():
                return _error(
                    503, "The request was stopped: the server is stopping.", "engine_stopped"
                )

            stop, gone = threading.Event(), asyncio.Event()
            watcher = asyncio.create_task(_watch_request(request, stop, gone))
            folder = ""
            try:
                # fail fast if the deadline already leaves too little time for an R run
                try:
                    _package_r_slot_wait(deadline_at, r_wait)
                except ApiError as exc:
                    return _error(exc.status, exc.message, exc.code)

                if uploads:
                    upload = uploads[0]
                    fallback = _upload_name(getattr(upload, "filename", None))
                    folder = tempfile.mkdtemp(prefix="pytacheck-upload-")
                    path = Path(folder) / fallback
                    if not await _store_upload(upload, path, limits.download):
                        return _too_big(limits.download)
                    await form.close()
                    archive_path, link_name = str(path), None
                else:
                    await form.close()
                    raw_link = links[0]
                    link = _normalise(raw_link)
                    try:
                        found = parse_link(link)
                    except PackageError as exc:
                        return _error(
                            400,
                            _package_refusal(exc, "", (raw_link, link), fallback=_PACKAGE_NOT_LINK),
                            _package_error_code(exc),
                        )
                    if not is_link(link):
                        return _error(400, _PACKAGE_NOT_LINK, "refused_link")
                    folder = tempfile.mkdtemp(prefix="pytacheck-upload-")

                    def _stop_check(_fraction: float, _text: str) -> None:
                        if rengine.stopping():
                            raise rengine.REngineStopped(
                                "The R run was stopped: the server is stopping"
                            )
                        if stop.is_set():
                            raise rengine.REngineStopped("The R run was stopped")

                    # the download is this server's own work, not R's: like the Python route's, it
                    # takes one of the checks' slots, so the downloads at a time stay bounded
                    async with semaphore():
                        if gone.is_set() or stop.is_set() or rengine.stopping():
                            why = (
                                "the server is stopping"
                                if rengine.stopping()
                                else "the client went away"
                            )
                            return _error(503, f"The request was stopped: {why}.", "engine_stopped")
                        try:
                            # the download leaves the deadline's last minute to R
                            dl_timeout = _package_r_download_timeout(
                                deadline_at, limits.download_seconds
                            )
                        except ApiError as exc:
                            return _error(exc.status, exc.message, exc.code)
                        try:
                            downloaded = await run_in_threadpool(
                                fetch_archive,
                                found,
                                folder,
                                max_bytes=limits.download,
                                timeout=dl_timeout,
                                credentials=False,
                                progress=_stop_check,
                            )
                        except PackageError as exc:
                            return _error(
                                400,
                                _package_refusal(
                                    exc,
                                    folder,
                                    (raw_link, link, found.url, found.archive_url),
                                    fallback=_PACKAGE_NOT_LINK,
                                ),
                                _package_error_code(exc),
                            )
                        except rengine.REngineStopped as exc:
                            failure = _r_failure(exc, package_r_timeout)
                            return _error(failure.status, failure.message, failure.code)
                    archive_path, link_name, fallback = str(downloaded), found.name, found.name

                if gone.is_set() or stop.is_set() or rengine.stopping():
                    why = "the server is stopping" if rengine.stopping() else "the client went away"
                    return _error(503, f"The request was stopped: {why}.", "engine_stopped")

                try:
                    slot_wait = _package_r_slot_wait(deadline_at, r_wait)
                except ApiError as exc:
                    return _error(exc.status, exc.message, exc.code)

                r_slot = semaphore(r=True)
                if not await _acquire(r_slot, slot_wait, gone):
                    if gone.is_set():
                        why = (
                            "the server is stopping"
                            if rengine.stopping()
                            else "the client went away"
                        )
                        return _error(503, f"The request was stopped: {why}.", "engine_stopped")
                    return _error(
                        503,
                        f"The R engine is busy: no R run could start within {slot_wait:g} seconds.",
                        "engine_busy",
                    )
                try:
                    if gone.is_set() or stop.is_set() or rengine.stopping():
                        why = (
                            "the server is stopping"
                            if rengine.stopping()
                            else "the client went away"
                        )
                        return _error(503, f"The request was stopped: {why}.", "engine_stopped")
                    # cancelled while R runs: R is stopped, and the R slot kept until it has ended
                    return await _until_ended(
                        asyncio.ensure_future(
                            run_in_threadpool(
                                contextvars.copy_context().run,
                                _run_package_r,
                                archive_path,
                                fallback,
                                folder,
                                limits,
                                request_id,
                                link_name=link_name,
                                deadline_at=deadline_at,
                                package_r_timeout=package_r_timeout,
                                r_wait=r_wait,
                                stop=stop,
                            )
                        ),
                        stop,
                    )
                finally:
                    r_slot.release()
            finally:
                watcher.cancel()
                if folder:
                    shutil.rmtree(folder, ignore_errors=True)
        finally:
            await form.close()

    async def package_fetch(request: Request) -> Any:
        from metacheck import http
        from metacheck.app import package as hosted
        from metacheck.datapackage import PackageError, is_link, parse_link
        from metacheck.datapackage._remote import _normalise, fetch_archive_info

        if key is None:  # a download in this server's network for anyone who can reach it
            return _error(503, _PACKAGE_FETCH_NO_KEY, "no_api_key")
        request_id = str(uuid.uuid4())
        LOG.info("Request started (package fetch): %s", request_id)
        limits = hosted.HOSTED
        try:
            form = await _parse_bounded_form(request, _FORM_SLACK)
        except Exception:
            return _error(400, _PACKAGE_FETCH_FORM, "invalid_request")
        try:
            fields = form.getlist("link")
        finally:
            await form.close()
        if any(not isinstance(v, str) for v in fields):
            return _error(400, _PACKAGE_FETCH_FORM, "invalid_request")
        links = [str(v).strip() for v in fields if str(v).strip()]
        if not links:
            return _error(400, _PACKAGE_FETCH_MISSING, "invalid_request")
        if len(links) > 1:
            return _error(400, _PACKAGE_FETCH_MANY, "invalid_request")

        raw_link = links[0]
        link = _normalise(raw_link)
        try:
            found = parse_link(link)
        except PackageError as exc:
            return _error(
                400,
                _package_refusal(exc, "", (raw_link, link), fallback=_PACKAGE_NOT_LINK),
                _package_error_code(exc),
            )
        if not is_link(link):
            return _error(400, _PACKAGE_NOT_LINK, "refused_link")

        stop, gone = threading.Event(), asyncio.Event()
        watcher = asyncio.create_task(_watch_request(request, stop, gone))
        folder = ""
        handed_off = False
        slot = semaphore()
        held = False

        def release() -> None:  # once: by this handler, or by the response it hands off
            nonlocal held
            if held:
                held = False
                slot.release()

        try:
            if not await _acquire(slot, None, gone):
                why = "the server is stopping" if rengine.stopping() else "the client went away"
                return _error(503, f"The request was stopped: {why}.", "engine_stopped")
            held = True
            try:
                if gone.is_set() or stop.is_set() or rengine.stopping():
                    why = "the server is stopping" if rengine.stopping() else "the client went away"
                    return _error(503, f"The request was stopped: {why}.", "engine_stopped")
                folder = tempfile.mkdtemp(prefix="pytacheck-fetch-")

                def _check_stop() -> None:
                    if rengine.stopping() or stop.is_set():
                        raise _FetchStopped

                def _do_fetch() -> Any:
                    with http.interruptible(_check_stop):
                        return fetch_archive_info(
                            found,
                            folder,
                            max_bytes=limits.download,
                            timeout=limits.download_seconds,
                            credentials=False,
                        )

                try:
                    fetched = await run_in_threadpool(contextvars.copy_context().run, _do_fetch)
                except PackageError as exc:
                    return _error(
                        400,
                        _package_refusal(
                            exc,
                            folder,
                            (raw_link, link, found.url, found.archive_url),
                            fallback=_PACKAGE_NOT_LINK,
                        ),
                        _package_error_code(exc),
                    )
                except _FetchStopped:
                    why = "the server is stopping" if rengine.stopping() else "the client went away"
                    return _error(503, f"The request was stopped: {why}.", "engine_stopped")
                except Exception as exc:
                    LOG.error("Package fetch failed (%s): %s", request_id, type(exc).__name__)
                    return _error(500, _PACKAGE_FETCH_FAILED)

                resp_headers = {
                    "X-Package-Name": _header_value(fetched.link.name),
                    "X-Package-Host": _header_value(fetched.link.kind),
                    "X-Package-Canonical-Link": _header_value(fetched.link.url),
                    "X-Package-Size": str(fetched.size),
                    "X-Package-Filename": _header_value(fetched.path.name),
                    "Content-Length": str(fetched.size),
                }
                if fetched.ref:
                    resp_headers["X-Package-Ref"] = _header_value(fetched.ref)
                if fetched.truncated_files is not None:
                    resp_headers["X-Package-Truncated-Files"] = str(fetched.truncated_files)
                response = _ScratchFileResponse(
                    fetched.path,
                    folder,
                    media_type=_archive_media_type(fetched.path),
                    headers=resp_headers,
                    release=release,
                )
                handed_off = True
                return response
            finally:
                if not handed_off:
                    release()
        finally:
            watcher.cancel()
            if folder and not handed_off:
                shutil.rmtree(folder, ignore_errors=True)

    if fetch_mode != "off":
        app.post("/package/fetch")(package_fetch)

    return app


#: the standard fields of a module's result, in the order /paper/check gives them
_RESULT_FIELDS = (
    "module",
    "title",
    "table",
    "summary_table",
    "summary_text",
    "report",
    "traffic_light",
)


def _serialize_module_result(o: Any) -> dict[str, Any]:
    return {
        "module": o.module,
        "title": o.title,
        "table": o.table,
        "summary_table": o.summary_table,
        "summary_text": o.summary_text,
        "report": _report_text(o.report),
        "traffic_light": o.traffic_light,
    }


def _run_module(paper: Any, name: str) -> dict[str, Any]:
    """Port of plumber's ``run_module()``: one module for ``/paper/module``.

    The module is run with :func:`~metacheck.module.module_run`, as ``/paper/check`` and
    :func:`~metacheck.report.report.report` run it, and the result has the same fields as in
    ``/paper/check`` (module, title, table, summary_table, summary_text, report,
    traffic_light), followed by the module's own extra fields. The copy of the paper that
    ``module_run()`` adds is left out.
    """
    from metacheck.module import module_run

    out = module_run(paper, name)
    result = {k: out.get(k) for k in _RESULT_FIELDS}
    result["report"] = _report_text(result["report"])
    for k, v in out.results().items():
        result.setdefault(k, v)
    return result


def _run_modules(
    paper: Any,
    entries: Sequence[tuple[Any, Mapping[str, Any]]],
    *,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Port of plumber's ``run_modules()``: the modules of ``/paper/check`` in one chain.

    The modules are run with :func:`~metacheck.report.report.report_module_run`, as
    :func:`~metacheck.report.report.report` runs them: each module receives the results of
    the modules before it. ``repo_check`` goes first, so ``code_check``, ``data_check``
    and ``codebook_check`` use its file listing and do not run it again, and
    ``ethics_check`` goes last, as it reads the results of the others (R-12). A module that
    stops with an error is kept as a result with the traffic light "fail" and the section
    "general". Returns the module outputs by name, ordered by report section.
    """
    from dataclasses import replace

    from metacheck.report.report import report_module_run, report_progress

    names = [str(ref) for ref, _ in entries]
    args = {str(ref): dict(a) for ref, a in entries if a}
    first = ("repo_check", "code_check", "data_check", "codebook_check")
    last = "ethics_check"
    ordered = (
        [m for m in first if m in names]
        + [m for m in names if m not in first and m != last]
        + ([last] if last in names else [])
    )
    # a pack module's output is named by its bare name ("policy"); the results keep the
    # name it was asked for ("inst::policy")
    asked = {name.rsplit("::", 1)[-1]: name for name in ordered}

    def forward(ev: dict[str, Any]) -> None:
        if on_progress is None:
            return
        mod_name = asked.get(ev["module"], ev["module"])
        if ev["event"] == "module_start":
            on_progress(
                {
                    "event": "module_start",
                    "module": mod_name,
                    "completed": ev["completed"],
                    "total": ev["total"],
                }
            )
            return
        out = ev.get("output")
        if out is not None and not getattr(out, "section", None):
            out = replace(out, section="general")
        payload: dict[str, Any] = {
            "event": ev["event"],
            "module": mod_name,
            "status": ev.get("status") or "info",
            "completed": ev["completed"],
            "total": ev["total"],
        }
        if ev["event"] == "module_error":
            if ev.get("error"):
                payload["error"] = ev["error"]
        elif out is not None:
            payload["summary_text"] = getattr(out, "summary_text", None)
        if out is not None:
            payload["result"] = _serialize_module_result(out)
        on_progress(payload)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if on_progress is None:
            full = report_module_run(paper, ordered, args=args)
        else:
            with report_progress(forward):
                full = report_module_run(paper, ordered, args=args)
    return {
        asked.get(name, name): (out if out.section else replace(out, section="general"))
        for name, out in full.items()
    }


def _report_text(report: Any) -> Any:
    """Report blocks as JSON-safe values (tables become row lists)."""
    if isinstance(report, list):
        return [getattr(b, "data", b) for b in report]
    return report


def _render_report_html(
    outputs: list[Any],
    paper: Any,
    request_id: str,
    version: str | None = None,
    *,
    untrusted: bool = False,
) -> str:
    """The HTML report for already-computed module outputs ("" if unavailable).

    *untrusted* outputs show someone else's files (a data package's names and contents): only
    the checks' own harmless markup of them is kept
    (:func:`metacheck.report.inert.inert_report_html`).
    """
    try:
        from metacheck.report.report import render_module_outputs
    except ImportError:
        LOG.warning("report rendering unavailable (%s)", request_id)
        return ""
    try:
        if untrusted:
            from metacheck.report.inert import inert_report_html

            return inert_report_html(outputs, paper, version=version)
        return str(render_module_outputs(outputs, paper, output_format="html", version=version))
    except Exception as exc:
        LOG.warning("report render failed (%s): %s", request_id, exc)
        return ""
