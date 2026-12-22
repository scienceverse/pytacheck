"""Single-pass file reading and session cache for ``data_check``.

Port of ``R/data_read_file.R``: ``data_check`` reads each data file once with
:func:`_data_read_file` (all its sheets in one call) and caches what reading
learns for the session so later checks do not re-read the file:

* the first rows of a sheet as text (for ``dv_spreadsheet_offset_header()``);
* the inspection facts (colour, merges, empty rows/columns) of a large ``.xlsx``
  sheet (for ``dv_excel_inspect()``).

Files of :func:`~metacheck.datacheck._memory_guard._memory_guard_bytes` or more
are read inside a watched child process, and what that process learns is returned
and stored in the parent's cache too.
"""

from __future__ import annotations

import math
import os
import warnings
from typing import Any, cast

import pandas as pd

from metacheck.datacheck._memory_guard import (
    OutOfMemoryError,
    _memory_guard_needed,
    _run_memory_guarded,
    _warn_out_of_memory,
)

__all__ = [
    "_data_read_file",
    "_file_cache_entry",
    "_file_cache_set",
    "_file_facts_get",
    "_file_facts_put",
    "_file_key",
    "_file_scan_get",
    "_file_scan_put",
]

_file_read_cache: dict[str, dict[str, Any]] = {}


def _file_key(path: str | os.PathLike[str]) -> str:
    """Session cache key for *path*: normalized absolute path + mtime_ns."""
    abs_path = os.path.abspath(str(path))
    try:
        mtime = os.stat(abs_path).st_mtime_ns
    except OSError:
        mtime = 0
    return f"{abs_path}\x00{mtime}"


def _file_cache_entry(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Return the session cache entry for *path* (``{"scan": {}, "facts": {}}``)."""
    key = _file_key(path)
    entry = _file_read_cache.get(key)
    if entry is None:
        return {"scan": {}, "facts": {}}
    return entry


def _file_cache_set(path: str | os.PathLike[str], entry: dict[str, Any]) -> None:
    """Store *entry* in the session cache for *path*."""
    _file_read_cache[_file_key(path)] = entry


def _file_scan_put(path: str | os.PathLike[str], sheet: str | int, raw: pd.DataFrame) -> None:
    """Cache the first text rows of *sheet* (a name, or ``1`` for the first)."""
    entry = _file_cache_entry(path)
    scan = dict(entry.get("scan") or {})
    scan[str(sheet)] = raw
    _file_cache_set(path, {"scan": scan, "facts": dict(entry.get("facts") or {})})


def _file_scan_get(path: str | os.PathLike[str], sheet: str | int = 1) -> pd.DataFrame | None:
    """Retrieve the cached first text rows of *sheet*, or ``None``."""
    return cast(pd.DataFrame | None, _file_cache_entry(path).get("scan", {}).get(str(sheet)))


def _file_facts_put(path: str | os.PathLike[str], name: str, facts: dict[str, Any]) -> None:
    """Cache per-file facts (spreadsheet inspection findings or R object metadata)."""
    entry = _file_cache_entry(path)
    facts_map = dict(entry.get("facts") or {})
    facts_map[name] = facts
    _file_cache_set(path, {"scan": dict(entry.get("scan") or {}), "facts": facts_map})


def _file_facts_get(path: str | os.PathLike[str], name: str) -> dict[str, Any] | None:
    """Retrieve cached per-file facts for *name*, or ``None``."""
    return cast(dict[str, Any] | None, _file_cache_entry(path).get("facts", {}).get(name))


def _data_read_file(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read all sheets of a data file once (port of ``R/data_read_file.R::.data_read_file()``).

    Returns ``{"tables": [...], "sheets": list[str] | None, "cache": dict | None}``.
    Files at or above :func:`_memory_guard_bytes` are read inside a watched child
    process and their learned scan/facts cache is propagated back to the parent.
    """
    from metacheck.datacheck.files import _data_file_sheets, data_read_head

    path_str = str(path)
    if _memory_guard_needed(path_str):
        try:
            out = _run_memory_guarded(
                _data_read_file,
                (path_str,),
                what=os.path.basename(path_str),
            )
        except OutOfMemoryError as exc:
            _warn_out_of_memory(exc)
            return {"tables": [None], "sheets": None, "cache": None}
        except Exception as exc:
            warnings.warn(f"Could not read {os.path.basename(path_str)}: {exc}", stacklevel=2)
            return {"tables": [None], "sheets": None, "cache": None}
        if out is None:
            return {"tables": [None], "sheets": None, "cache": None}
        if out.get("cache") is not None:
            _file_cache_set(path_str, out["cache"])
        return dict(out)

    first = data_read_head(path_str, n_rows=math.inf)
    sheets = _data_file_sheets(path_str) if (first is not None and first.shape[1] > 0) else None
    tables: list[pd.DataFrame | None] = [first]
    if sheets is not None and len(sheets) >= 2:
        for sh in sheets[1:]:
            try:
                tables.append(data_read_head(path_str, n_rows=math.inf, sheet=sh))
            except Exception:
                tables.append(None)
    return {
        "tables": tables,
        "sheets": sheets if (sheets is not None and len(sheets) >= 2) else None,
        "cache": _file_cache_entry(path_str),
    }
