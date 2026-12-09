"""The metadata cache (port of ``R/metadata-cache.R``).

For each repository a module has read, a folder in ``.metacheck_metadata`` (next to the other
caches) holds ``ro-crate-metadata.json``, the description of the repository's files and of the
variables in its data tables (see :func:`metacheck.fair.repo_file_metadata.repo_file_metadata`).
It is written from what the modules have just found: ``module_run()`` calls
:func:`_metadata_after_module` when repo_check, data_check or codebook_check has finished;
repo_check gives the list of files, data_check the columns of the data tables, codebook_check
their labels, and each adds its part to the same file.

It is written when the module ran with ``cache=True``, as the other lasting caches are.
``options({"metacheck.metadata": True})`` writes it also without a cache, ``False`` never. A
folder checked from the computer itself (``local_path``) gets no entry.

metacheck keeps the parts of a description beside it as ``parts.rds``; pytacheck keeps them as
typed JSON, ``parts.json`` (the codec of :mod:`metacheck.repro.tables`, never pickle: the cache
lives under the working directory).
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping
from typing import Any

import pandas as pd

from metacheck._values import is_missing

__all__ = ["metadata_cache_dir"]

# The modules whose results go into the description.
_metadata_modules = ("repo_check", "data_check", "codebook_check")

# The repositories described in this session, by their folder, and whether their files are
# in the lasting cache (codebook_check adds its labels to these).
_metadata_session: dict[str, bool] = {}

_FORMAT = "metacheck.metadata_parts"
_VERSION = 1
_PARTS = "parts.json"


def metadata_cache_dir() -> str:
    """Port of R/metadata-cache.R::metadata_cache_dir(): the location of the metadata cache.

    When repo_check, data_check or codebook_check run with ``cache=True``, metacheck keeps a
    description of each repository's files: a folder per repository with
    ``ro-crate-metadata.json``. This returns the folder those are in: ``.metacheck_metadata``
    in the working directory, next to the other caches; ``options({"metacheck.metadata.dir":
    path})`` moves it, ``options({"metacheck.cache.dir": path})`` moves every cache.
    """
    from metacheck.archives.cache import _metadata_cache_dir

    return _metadata_cache_dir()


def _metadata_repo_dir(repo_url: Any) -> str:
    """The folder of one repository in the metadata cache: the same name as its folder in the
    cache of downloaded files (``.metadata_repo_dir()``)."""
    from metacheck.archives.download import _repo_cache_subdir

    return os.path.join(
        metadata_cache_dir(), os.path.basename(str(_repo_cache_subdir(repo_url, cache=True)))
    )


def _metadata_after_module(
    module: str, results: Any, args: Mapping[str, Any] | None = None
) -> None:
    """Write or add to the descriptions of the repositories in a module's result
    (``.metadata_after_module()``). An error in here is caught: a description that cannot be
    written must not stop a check."""
    from metacheck.utils import get_option

    if module not in _metadata_modules:
        return None
    option = get_option("metacheck.metadata")
    if option is False:
        return None
    cache = (args or {}).get("cache") is True
    if module != "codebook_check" and not (cache if option is None else option is True):
        return None
    with contextlib.suppress(Exception):
        _metadata_update(module, results, cache)
    return None


def _get(results: Any, name: str) -> Any:
    if isinstance(results, Mapping):
        return results.get(name)
    getter = getattr(results, "get", None)
    if callable(getter):
        return getter(name)
    return getattr(results, name, None)


def _metadata_parts_read(d: str) -> dict[str, Any]:
    """The parts of one repository's description, as kept beside it (``.metadata_parts_read()``):
    ``url``, ``files`` (repo_check), ``licence``, ``columns`` and ``structure`` (data_check),
    ``labels`` (codebook_check), and ``hashes`` (each downloaded file's SHA-256 hash, with the
    size and time it was made for, so a file is hashed once)."""
    import orjson

    from metacheck.repro.tables import _decode

    f = os.path.join(d, _PARTS)
    if not os.path.isfile(f):
        return {}
    try:
        with open(f, "rb") as fh:
            payload = orjson.loads(fh.read())
        if payload.get("format") != _FORMAT or payload.get("version") != _VERSION:
            return {}
        value = _decode(payload["value"])
        return dict(value) if isinstance(value, Mapping) else {}
    except Exception:
        return {}


def _metadata_parts_write(d: str, parts: Mapping[str, Any]) -> None:
    import orjson

    from metacheck.archives._atomic import atomic_write
    from metacheck.repro.tables import _encode

    data = orjson.dumps({"format": _FORMAT, "version": _VERSION, "value": _encode(dict(parts))})
    with atomic_write(os.path.join(d, _PARTS)) as fh:
        fh.write(data)


def _by_repo(tbl: Any) -> dict[str, pd.DataFrame]:
    from metacheck.fair.metadata import _FAIR_repo_is_web

    if not isinstance(tbl, pd.DataFrame) or not len(tbl) or "repo_url" not in tbl.columns:
        return {}
    web = _FAIR_repo_is_web(tbl["repo_url"].tolist())
    tbl = tbl[[bool(w) for w in web]]
    out: dict[str, pd.DataFrame] = {}
    for url in sorted({str(u) for u in tbl["repo_url"].tolist()}):
        out[url] = tbl[tbl["repo_url"].astype("string") == url].reset_index(drop=True)
    return out


def _metadata_update(module: str, results: Any, cache: bool) -> None:
    """Put the result of *module* into the parts of each repository it names and write their
    descriptions again (``.metadata_update()``)."""
    if module == "codebook_check":
        labels = _get(results, "table")
        if not isinstance(labels, pd.DataFrame) or not len(labels):
            return
        for d, d_cache in list(_metadata_session.items()):
            parts = _metadata_parts_read(d)
            cols = parts.get("columns")
            if not isinstance(cols, pd.DataFrame):
                continue
            known = set(cols["source_file"].tolist()) if "source_file" in cols.columns else set()
            mine = (
                labels[labels["source_file"].isin(known)]
                if "source_file" in labels.columns
                else labels.iloc[0:0]
            )
            if not len(mine):
                continue
            parts["labels"] = mine.reset_index(drop=True)
            _metadata_write_entry(d, parts, d_cache)
        return

    if module == "repo_check":
        tables = {"files": _by_repo(_get(results, "table"))}
    else:
        tables = {
            "columns": _by_repo(_get(results, "table")),
            "structure": _by_repo(_get(results, "structure")),
        }
    urls = list(dict.fromkeys(u for t in tables.values() for u in t))
    for url in urls:
        d = _metadata_repo_dir(url)
        parts = _metadata_parts_read(d)
        parts["url"] = url
        for part, by in tables.items():
            if url in by:
                parts[part] = by[url]
        meta = _get(results, "repo_metadata")
        if module == "repo_check" and isinstance(meta, pd.DataFrame):
            lic = (
                [
                    str(x)
                    for x, u in zip(
                        meta["license"].tolist(), meta["repo_url"].tolist(), strict=True
                    )
                    if str(u) == url and not is_missing(x) and str(x) != ""
                ]
                if {"license", "repo_url"} <= set(meta.columns)
                else []
            )
            parts["licence"] = lic
        _metadata_write_entry(d, parts, cache)
        _metadata_session[d] = cache


def _metadata_write_entry(d: str, parts: dict[str, Any], cache: bool) -> None:
    """Write the description of one repository from its parts into *d*, and keep the parts
    beside it (``.metadata_write_entry()``). The list of files is repo_check's, else the one
    data_check worked from. A file in the cache of downloaded files gets its SHA-256 hash and is
    marked as stored; any other file as not stored."""
    from metacheck.archives.download import _repo_cache_path
    from metacheck.fair.repo_file_metadata import _repo_metadata_write
    from metacheck.fair.rocrate import _repo_metadata_tables
    from metacheck.repro.provenance import _sha256_file

    listed = parts.get("files")
    if not isinstance(listed, pd.DataFrame):
        listed = parts.get("structure")
    if not isinstance(listed, pd.DataFrame) or not len(listed) or "file_path" not in listed.columns:
        return
    listed = listed[listed["file_path"].notna()]
    listed = listed[~listed["file_path"].duplicated()].reset_index(drop=True)
    if not len(listed):
        return
    n = len(listed)

    def col(name: str) -> list[Any]:
        if name in listed.columns:
            return [None if is_missing(v) else v for v in listed[name].tolist()]
        return [None] * n

    url = parts.get("url")
    paths = [str(p) for p in listed["file_path"].tolist()]
    provider = col("provider")
    local = [
        str(_repo_cache_path(url, p, cache=cache, storage=s))
        for p, s in zip(paths, provider, strict=True)
    ]
    stored = [os.path.isfile(p) for p in local]

    # hash a downloaded file once: again only when its size or time changed
    size_now = [os.path.getsize(p) if s else None for p, s in zip(local, stored, strict=True)]
    time_now = [os.path.getmtime(p) if s else None for p, s in zip(local, stored, strict=True)]
    sha: list[str | None] = [None] * n
    old = parts.get("hashes")
    same = [False] * n
    if isinstance(old, pd.DataFrame) and len(old):
        by_path = {str(p): i for i, p in reversed(list(enumerate(old["path"].tolist())))}
        for i, p in enumerate(paths):
            j = by_path.get(p)
            if j is None or not stored[i]:
                continue
            if old["size"].iloc[j] == size_now[i] and old["time"].iloc[j] == time_now[i]:
                same[i] = True
                sha[i] = str(old["sha256"].iloc[j])
    todo = [i for i in range(n) if stored[i] and not same[i]]
    for i, h in zip(todo, _sha256_file([local[i] for i in todo]), strict=True):
        sha[i] = h
    keep = [i for i in range(n) if stored[i]]
    parts["hashes"] = pd.DataFrame(
        {
            "path": pd.Series([paths[i] for i in keep], dtype="string"),
            "size": pd.Series([size_now[i] for i in keep], dtype="float64"),
            "time": pd.Series([time_now[i] for i in keep], dtype="float64"),
            "sha256": pd.Series([sha[i] for i in keep], dtype="string"),
        }
    )
    listed_size = pd.to_numeric(pd.Series(col("file_size"), dtype=object), errors="coerce").tolist()
    files = pd.DataFrame(
        {
            "path": pd.Series(paths, dtype="string"),
            "size": pd.Series(
                [size_now[i] if stored[i] else listed_size[i] for i in range(n)], dtype="float64"
            ),
            "sha256": pd.Series(sha, dtype="string"),
            "type": pd.Series(col("data_type"), dtype="string"),
            "url": pd.Series(col("file_url"), dtype="string"),
            "repo": pd.Series([url] * n, dtype="string"),
            "stored": pd.Series(stored, dtype="boolean"),
            "reason": pd.Series([None] * n, dtype="string"),
        }
    )
    described = _repo_metadata_tables(
        parts.get("columns"), parts.get("structure"), parts.get("labels")
    )
    os.makedirs(d, exist_ok=True)
    _repo_metadata_write(
        d,
        os.path.basename(d),
        url,
        files,
        described["variables"],
        described["rows"],
        list(parts.get("licence") or []),
    )
    _metadata_parts_write(d, parts)
