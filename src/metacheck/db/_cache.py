"""Optional persistent on-disk cache for scholarly DOI metadata records.

Opt-in via ``options({"metacheck.doi.cache": True})`` (default ``False`` so
runs never write unexpected files to the working directory). Stored under
``<cache_root>/.metacheck_doi_cache/`` (see :mod:`metacheck.archives.cache`),
or ``options({"metacheck.doi_cache.dir": path})``. Only successful metadata
records are cached (never 404s or network errors), written atomically.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
from collections.abc import Sequence
from typing import Any

import orjson

from metacheck.archives._atomic import atomic_write

__all__ = ["doi_cache_clear", "doi_cache_dir"]

_DEFAULT_TTL_S = 30 * 24 * 3600  # 30 days
_MEM_LOCK = threading.Lock()
_MEM_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_MEM_MAX = 4096


def doi_cache_enabled() -> bool:
    from metacheck.utils import get_option

    return get_option("metacheck.doi.cache", False) is True


def doi_cache_dir() -> str:
    """Path to the persistent DOI metadata cache folder (not created until written)."""
    from metacheck.archives.cache import _metacheck_cache_subdir
    from metacheck.utils import get_option

    return _metacheck_cache_subdir(
        ".metacheck_doi_cache", override=get_option("metacheck.doi_cache.dir")
    )


def _ttl_s() -> float:
    from metacheck.utils import get_option

    val = get_option("metacheck.doi.cache_ttl", _DEFAULT_TTL_S)
    try:
        ttl = float(val)
    except (TypeError, ValueError):
        return float(_DEFAULT_TTL_S)
    return max(0.0, ttl)


def _entry_path(service: str, doi_lower: str) -> str:
    digest = hashlib.sha256(doi_lower.encode("utf-8")).hexdigest()
    return os.path.join(doi_cache_dir(), service, digest[:2], f"{digest}.json")


def doi_cache_get(
    service: str,
    doi_lower: str,
    *,
    required_fields: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    """Return a cached DOI record if ``metacheck.doi.cache`` is enabled and fresh."""
    if not doi_cache_enabled():
        return None
    ttl = _ttl_s()
    now = time.time()
    mem_key = (service, doi_lower)
    with _MEM_LOCK:
        hit = _MEM_CACHE.get(mem_key)
    entry: dict[str, Any] | None = None
    if hit is not None:
        ts, payload = hit
        if ttl == 0.0 or now - ts <= ttl:
            entry = payload
        else:
            with _MEM_LOCK:
                _MEM_CACHE.pop(mem_key, None)
    if entry is None:
        path = _entry_path(service, doi_lower)
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
            parsed = orjson.loads(raw)
        except (OSError, orjson.JSONDecodeError):
            return None
        if not isinstance(parsed, dict) or "item" not in parsed:
            return None
        ts = float(parsed.get("ts", 0.0))
        if ttl > 0.0 and now - ts > ttl:
            return None
        entry = parsed
        with _MEM_LOCK:
            if len(_MEM_CACHE) >= _MEM_MAX:
                _MEM_CACHE.clear()
            _MEM_CACHE[mem_key] = (ts, entry)
    fields = entry.get("fields")
    if (
        required_fields is not None
        and fields is not None
        and not set(required_fields).issubset(set(fields))
    ):
        return None
    item = entry.get("item")
    return item if isinstance(item, dict) else None


def doi_cache_put(
    service: str,
    doi_lower: str,
    item: dict[str, Any],
    *,
    fields: Sequence[str] | None = None,
) -> None:
    """Persist a successful DOI metadata record if ``metacheck.doi.cache`` is enabled."""
    if not doi_cache_enabled():
        return
    now = time.time()
    entry: dict[str, Any] = {
        "ts": now,
        "fields": None if fields is None else list(fields),
        "item": item,
    }
    with _MEM_LOCK:
        if len(_MEM_CACHE) >= _MEM_MAX:
            _MEM_CACHE.clear()
        _MEM_CACHE[(service, doi_lower)] = (now, entry)
    path = _entry_path(service, doi_lower)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = orjson.dumps(entry)
        with atomic_write(path) as fh:
            fh.write(payload)
    except (OSError, TypeError):
        pass


def doi_cache_clear() -> None:
    """Clear both the in-memory and on-disk DOI metadata caches."""
    with _MEM_LOCK:
        _MEM_CACHE.clear()
    shutil.rmtree(doi_cache_dir(), ignore_errors=True)
