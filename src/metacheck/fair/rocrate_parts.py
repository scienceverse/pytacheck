"""Stored parts of an RO-Crate (port of ``R/rocrate-parts.R``).

An RO-Crate (``ro-crate-metadata.json``) is built from sources that take very
different amounts of time: the checks that read every data file
(``repo_check``, ``data_check``, ``codebook_check``), the list of files with
their hashes, and what is known from elsewhere (the paper, file addresses,
licences). Keeping those sources as named parts in one file allows rewriting
the crate when one part changes (e.g. a newer paper or updated crate layout)
without re-reading the repository files.

Each part file is saved in metacheck's lossless JSON encoding
(:mod:`metacheck.repro.tables`, no pickle), preserving DataFrames, ``Paper``
objects, and :class:`~metacheck.modules._codebook.OsdDefinition` attributes.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import threading
import time
import weakref
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd


class _PathLock:
    """Weakref-capable wrapper around ``threading.Lock`` (portable across Python 3.11+)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()


_REPLACE_LOCKS_GUARD = threading.Lock()
_REPLACE_LOCKS: weakref.WeakValueDictionary[str, _PathLock] = weakref.WeakValueDictionary()


def _replace_lock_for(target: str) -> _PathLock:
    key = os.path.normcase(os.path.abspath(target))
    with _REPLACE_LOCKS_GUARD:
        holder = _REPLACE_LOCKS.get(key)
        if holder is None:
            holder = _PathLock()
            _REPLACE_LOCKS[key] = holder
        return holder


__all__ = [
    "_rocrate_part",
    "_rocrate_part_set",
    "_rocrate_parts_info",
    "_rocrate_parts_new",
    "_rocrate_parts_read",
    "_rocrate_parts_save",
]


def _rocrate_parts_new(name: str | None = None) -> dict[str, Any]:
    """New, empty parts container for the crate of *name*.

    Port of ``R/rocrate-parts.R::.rocrate_parts_new()``.
    """
    return {"format": 1, "name": name, "parts": {}}


def _rocrate_parts_read(path: str | os.PathLike[str] | None) -> dict[str, Any] | None:
    """Read parts stored in *path*, or ``None`` if absent or unreadable.

    Port of ``R/rocrate-parts.R::.rocrate_parts_read()``.
    """
    from metacheck.repro.tables import _decode

    if path is None:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        parts = _decode(raw)
    except Exception:
        return None
    if not isinstance(parts, dict) or not isinstance(parts.get("parts"), dict):
        return None
    return parts


def _rocrate_parts_save(parts: Mapping[str, Any], path: str | os.PathLike[str]) -> str:
    """Atomically store *parts* in *path* via lossless JSON encoding.

    Port of ``R/rocrate-parts.R::.rocrate_parts_save()``.
    """
    from metacheck.repro.tables import _encode

    target = os.fspath(path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = _encode(dict(parts))
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent or ".",
            prefix=f".{os.path.basename(target)}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            json.dump(payload, fh, ensure_ascii=False)
            fh.flush()
        holder = _replace_lock_for(target)
        with holder.lock:
            for attempt in range(5):
                try:
                    os.replace(tmp_path, target)
                    break
                except PermissionError:
                    if sys.platform != "win32" or attempt == 4:
                        raise
                    time.sleep(0.01 * (attempt + 1))
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return target


def _rocrate_part_set(
    parts: Mapping[str, Any],
    name: str,
    value: Any,
) -> dict[str, Any]:
    """Return *parts* with part *name* set to *value* (or removed when ``None``).

    Port of ``R/rocrate-parts.R::.rocrate_part_set()``.
    """
    from metacheck import __version__

    out = dict(parts)
    inner = dict(out.get("parts") or {})
    if value is None:
        inner.pop(name, None)
    else:
        inner[name] = {
            "value": value,
            "metacheck": str(__version__),
            "made": dt.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    out["parts"] = inner
    return out


def _rocrate_part(parts: Mapping[str, Any] | None, name: str) -> Any:
    """Value of part *name*, or ``None`` when absent.

    Port of ``R/rocrate-parts.R::.rocrate_part()``.
    """
    if not isinstance(parts, Mapping):
        return None
    inner = parts.get("parts")
    if not isinstance(inner, Mapping):
        return None
    entry = inner.get(name)
    if not isinstance(entry, Mapping):
        return None
    return entry.get("value")


def _rocrate_parts_info(parts: Mapping[str, Any] | None) -> pd.DataFrame:
    """Summary table of stored parts (``part``, ``metacheck``, ``made``).

    Port of ``R/rocrate-parts.R::.rocrate_parts_info()``.
    """
    import pandas as pd

    inner = parts.get("parts") if isinstance(parts, Mapping) else None
    if not isinstance(inner, Mapping) or not inner:
        return pd.DataFrame(
            {
                "part": pd.Series([], dtype="string"),
                "metacheck": pd.Series([], dtype="string"),
                "made": pd.Series([], dtype="string"),
            }
        )
    names = list(inner.keys())

    def field_vals(f: str) -> list[Any]:
        out: list[Any] = []
        for nm in names:
            entry = inner.get(nm)
            v = entry.get(f) if isinstance(entry, Mapping) else None
            out.append(pd.NA if v is None else str(v))
        return out

    return pd.DataFrame(
        {
            "part": pd.Series(names, dtype="string"),
            "metacheck": pd.Series(field_vals("metacheck"), dtype="string"),
            "made": pd.Series(field_vals("made"), dtype="string"),
        }
    )
