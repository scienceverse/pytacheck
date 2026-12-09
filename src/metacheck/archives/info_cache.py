"""On-disk cache of repository LISTING results (port of ``R/repo-info-cache.R``).

Off by default; the ``cache`` argument of the archive ``*_info()`` functions
turns it on. When on, they store each repository's listing (metadata + file list)
and reuse it on a later call instead of re-querying the host, so restarting
an interrupted corpus run does not re-spend a host's API quota.

metacheck stores entries with ``saveRDS()`` as ``<key>.rds``; pytacheck
stores versioned, typed JSON as ``<key>.json`` (the codec of
:mod:`metacheck.repro.tables`, never pickle: the cache lives under the working
directory, so a cloned project could plant a file there). Legacy ``.pkl``
entries are never loaded; :func:`repo_info_cache_clear` removes them.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from metacheck._r import as_character, gsub
from metacheck._values import is_missing

__all__ = ["repo_info_cache_clear"]

_SUFFIX = ".json"
_LEGACY_SUFFIX = ".pkl"  # older pytacheck versions; removed by clear(), never read
_FORMAT = "metacheck.repo_info_cache"
#: read as well: entries written up to RENAME-3 (0.4.0a1 included). The entries hold
#: the saved-table codec's dataclass types, so this id changes with that format's.
_OLD_FORMAT = "pytacheck.repo_info_cache"
_VERSION = 1


def repo_info_cache_clear() -> int:
    """Port of R/repo-info-cache.R::repo_info_cache_clear(): delete all cached listings.

    Returns the number of entries removed.
    """
    root = Path(_repo_info_cache_dir())
    # the folder is not created by a lookup (CRAN: nothing is written unasked)
    files = (
        [f for f in root.iterdir() if f.is_file() and f.name.endswith((_SUFFIX, _LEGACY_SUFFIX))]
        if root.is_dir()
        else []
    )
    for f in files:
        f.unlink(missing_ok=True)
    return len(files)


def _repo_info_cache_dir() -> str:
    """Port of R/repo-info-cache.R::.repo_info_cache_dir(): ``.metacheck_repo_info_cache``.

    ``options({"metacheck.repo_info_cache.dir": path})`` relocates just this cache.
    """
    from metacheck.archives.cache import _metacheck_cache_subdir
    from metacheck.utils import get_option

    return _metacheck_cache_subdir(
        ".metacheck_repo_info_cache", override=get_option("metacheck.repo_info_cache.dir")
    )


def _repo_info_cache_key(host: str, id: Any) -> str:
    """Port of R/repo-info-cache.R::.repo_info_cache_key(): filesystem-safe key."""
    ident = "unknown" if id is None else ("NA" if is_missing(id) else as_character(id))
    key = f"{host}_{ident}"
    key = gsub("[^A-Za-z0-9._-]+", "_", key)
    key = gsub("^_+|_+$", "", key)
    if key == "":
        key = f"{host}_unknown"
    return key


def _repo_info_cache_path(host: str, id: Any) -> str:
    """Port of R/repo-info-cache.R::.repo_info_cache_path()."""
    return os.path.join(_repo_info_cache_dir(), _repo_info_cache_key(host, id) + _SUFFIX)


def _repo_info_cache_get(host: str, id: Any, need: Sequence[str] | None = None) -> Any:
    """Port of R/repo-info-cache.R::.repo_info_cache_get(): a cached value, or ``None``.

    *need* names columns a stored table must have: one stored before a column was added to the
    host's record (e.g. ``related``, #634) is not reused, so the host is asked again and the new
    answer is stored.
    """
    import orjson
    import pandas as pd

    from metacheck.repro.tables import _decode

    path = _repo_info_cache_path(host, id)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as fh:
            payload = orjson.loads(fh.read())
        if (
            not isinstance(payload, dict)
            or payload.get("format") not in (_FORMAT, _OLD_FORMAT)
            or payload.get("version") != _VERSION
        ):
            return None
        value = _decode(payload["value"])
    except Exception:
        return None
    if need and isinstance(value, pd.DataFrame) and not all(c in value.columns for c in need):
        return None
    return value


def _repo_info_cache_put(host: str, id: Any, value: Any) -> Any:
    """Port of R/repo-info-cache.R::.repo_info_cache_put(): store a value (errors ignored)."""
    import orjson

    from metacheck.repro.tables import _encode

    # a caching miss is never worse than the uncached behaviour
    with contextlib.suppress(Exception):
        data = orjson.dumps({"format": _FORMAT, "version": _VERSION, "value": _encode(value)})
        path = _repo_info_cache_path(host, id)
        from metacheck.archives._atomic import atomic_write

        os.makedirs(os.path.dirname(path), exist_ok=True)  # R: dir.create() at each write
        with atomic_write(path) as fh:
            fh.write(data)
    return value


def _repo_info_ok(value: Any) -> bool:
    """Port of R/repo-info-cache.R::.repo_info_ok(): is a listing worth caching?

    Only a data frame with no ``error`` column, or an all-missing one. A one-row listing
    without a title, a DOI and any file is not kept either: a platform's answer without the
    record's fields was saved as an empty repository, and every later run read it so
    (metacheck #711); a real record has at least one of them.
    """
    import pandas as pd

    if value is None or not isinstance(value, pd.DataFrame):
        return False
    if "error" in value.columns and not bool(value["error"].isna().all()):
        return False
    if len(value) == 1 and all(c in value.columns for c in ("title", "doi", "files")):

        def no_text(x: Any) -> bool:
            if x is None:
                return True
            if isinstance(x, list | tuple | pd.Series):
                x = list(x)
                return len(x) == 0 or all(is_missing(v) or str(v) == "" for v in x)
            return is_missing(x) or str(x) == ""

        files = value["files"].iloc[0]
        if files is None:
            no_files = True
        elif hasattr(files, "__len__") and not isinstance(files, str):
            no_files = len(files) == 0
        else:
            no_files = is_missing(files)
        if no_text(value["title"].iloc[0]) and no_text(value["doi"].iloc[0]) and no_files:
            return False
    return True


def _repo_info_list_ok(value: Any) -> bool:
    """Port of R/repo-info-cache.R::.repo_info_list_ok(): a list result not marked ``gated``."""
    import pandas as pd

    if isinstance(value, pd.DataFrame):
        if "gated" not in value.columns or len(value) != 1:
            return True
        return value["gated"].iloc[0] is not True and not (
            not is_missing(value["gated"].iloc[0]) and bool(value["gated"].iloc[0]) is True
        )
    if isinstance(value, dict):
        gated = value.get("gated")
        if isinstance(gated, list | tuple):
            gated = gated[0] if len(gated) == 1 else None
        return gated is not True
    return isinstance(value, list | tuple)


# ---------------------------------------------------------------------------
# the shape of an *_info() result (R/repo-info-cache.R)
# ---------------------------------------------------------------------------


def _info_error_col(info: Any) -> Any:
    """Port of R/repo-info-cache.R::.info_error_col(): ``error`` is always a column.

    NA for a record that was read; the single-record functions add ``error``
    only after a failure, so a call in which nothing failed had no such column.
    """
    import pandas as pd

    if isinstance(info, pd.DataFrame) and "error" not in info.columns:
        info = info.copy()
        info["error"] = pd.Series([None] * len(info), dtype="string", index=info.index)
    return info


#: pandas dtypes of the kinds .info_same_columns() names
_KIND_DTYPES = {
    "character": "string",
    "numeric": "float64",
    "integer": "Int64",
    "logical": "boolean",
}


def _info_same_columns(info: Any, cols: Mapping[str, str] | None) -> Any:
    """Port of R/repo-info-cache.R::.info_same_columns(): a read record's columns, also empty.

    *cols* names the columns a read record has and the kind of each
    ("character", "numeric", "integer", "logical" or "list"). Only a table in
    which no record was read (every ``error`` set) is changed: the missing
    columns are added, empty, and ``error`` is moved last.
    """
    import pandas as pd

    if cols is None or not isinstance(info, pd.DataFrame) or len(info) == 0:
        return info
    if "error" not in info.columns or bool(info["error"].isna().any()):
        return info
    missing = [c for c in cols if c not in info.columns]
    if not missing:
        return info
    info = info.copy()
    for col in missing:
        kind = cols[col]
        if kind == "list":
            info[col] = pd.Series([None] * len(info), dtype=object, index=info.index)
        else:
            info[col] = pd.Series([None] * len(info), dtype=_KIND_DTYPES[kind], index=info.index)
    order = [c for c in info.columns if c != "error"] + ["error"]
    return info.loc[:, order]


def _info_title_col(info: Any, old: str) -> Any:
    """Port of R/repo-info-cache.R::.info_title_col(): the title also in ``title``.

    rbox_info(), aspredicted_info() and fsd_info() give the title in ``title``,
    as the other *_info() functions do, and keep it in the column it had
    before (*old*: "RB_title", "AP_title", "FSD_title") for now. A record
    stored before ``title`` existed has the old column only, so ``title`` is
    filled from it; records without either column (failed lookups) get neither.
    """
    import pandas as pd

    if not isinstance(info, pd.DataFrame) or not any(c in info.columns for c in ("title", old)):
        return info
    info = info.copy()
    if "title" not in info.columns:
        info["title"] = info[old]
    if old not in info.columns:
        info[old] = info["title"]
    fill = info["title"].isna() & info[old].notna()
    if bool(fill.any()):
        info.loc[fill, "title"] = info.loc[fill, old]
    return info


def _info_links_input_text(x: Any, id_col: int | str, name: str) -> dict[str, Any]:
    """Port of ``R/repo-info-cache.R::.info_links_input_text()`` (with ``.info_links_input()``).

    What :func:`~metacheck.archives.ckan.ckan_info`, ``cran_info()`` and ``icpsr_info()`` are
    given: a vector of links, or a table with the links in column *id_col*. Returns ``table``
    (the table to join the records to: for a vector one column *name*, each link once, without
    missing or empty links), ``id_col_name`` (its column of links) and ``valid`` (the distinct
    links to look up, none empty). A table keeps every row; the rows without a link get no record.
    """
    import pandas as pd

    from metacheck.archives.dataverse import _chr_values
    from metacheck.archives.psycharchives import _column

    if isinstance(x, pd.DataFrame):
        table = x
        id_col_name = _column(x, id_col)
        raw = table[id_col_name].tolist()
    else:
        values, _ = _chr_values(x)
        raw = [u for u in dict.fromkeys(v for v in values if not is_missing(v)) if u != ""]
        id_col_name = name
        table = pd.DataFrame({name: pd.Series(raw, dtype="string")})
    valid = [
        u for u in dict.fromkeys(str(as_character(v)) for v in raw if not is_missing(v)) if u != ""
    ]
    return {"table": table, "id_col_name": id_col_name, "valid": valid}


def _info_links_join(input: Mapping[str, Any], info: Any, name: str, suffix: str) -> Any:
    """Port of ``R/repo-info-cache.R::.info_links_join()``: the table of
    :func:`_info_links_input_text` with the records *info* joined to it by the link (metacheck
    0.5, A1-19c); a column both have gets *suffix* in the records."""
    from metacheck.utils import left_join

    return left_join(input["table"], info, by={input["id_col_name"]: name}, suffix=("", suffix))
