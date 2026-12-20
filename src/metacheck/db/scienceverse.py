"""Scienceverse Database search API client (port of ``R/db-scienceverse.R``).

Queries the Datasette search API for the Scienceverse Database (studies, data
files, variables, scales, code files and references extracted from open data
repositories). Set the ``SCIENCEVERSE_API_URL`` environment variable to target
another server.
"""

from __future__ import annotations

import os
import re
import warnings
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from metacheck import _json
from metacheck._r.base import as_character
from metacheck._values import is_missing

if TYPE_CHECKING:
    import pandas as pd

__all__ = [
    "scienceverse_search",
    "scienceverse_sql",
    "scienceverse_table",
]

_SCIENCEVERSE_DEFAULT_URL = "https://metacheckserve.metacheck.src.surf-hosted.nl/scienceverse-api"
_SEARCH_TARGETS = ("variables", "scales", "studies", "code", "references")
_TABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FILTER_OP_RE = re.compile(r"__[a-z]+$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _scienceverse_api_url() -> str:
    """Port of ``.scienceverse_api_url()``: API base URL (or ``SCIENCEVERSE_API_URL``)."""
    return os.environ.get("SCIENCEVERSE_API_URL") or _SCIENCEVERSE_DEFAULT_URL


def _encode_query_params(params: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for k, v in params.items():
        if v is None:
            continue
        k_enc = quote(str(k), safe="")
        v_enc = quote(str(v), safe="")
        parts.append(f"{k_enc}={v_enc}")
    return "&".join(parts)


def _scienceverse_get(
    path: str,
    query: Mapping[str, Any] | None = None,
    api_url: str | None = None,
) -> dict[str, Any]:
    """Port of ``.scienceverse_get()``: fetch one page of JSON objects from Datasette."""
    from metacheck import http

    base = (api_url if api_url is not None else _scienceverse_api_url()).rstrip("/")
    params: dict[str, Any] = dict(query or {})
    params["_shape"] = "objects"
    params["_extra"] = "columns"
    qs = _encode_query_params(params)
    url = f"{base}/{path}?{qs}" if qs else f"{base}/{path}"

    resp = http.request(
        "GET",
        url,
        max_tries=3,
        retry_on_failure=True,
        retry_statuses=(429, 502, 503, 504),
        timeout=120.0,
    )
    body: Any = None
    if resp is not None:
        try:
            body = _json.loads(resp.content)
        except Exception:
            body = None

    if (
        resp is None
        or resp.status_code != 200
        or not isinstance(body, Mapping)
        or body.get("ok") is False
    ):
        if isinstance(body, Mapping) and body.get("error"):
            raw_msg = str(body["error"])
        elif resp is None:
            raw_msg = "connection failed"
        else:
            raw_msg = f"HTTP {resp.status_code}"
        msg = _WS_RE.sub(" ", _HTML_TAG_RE.sub("", raw_msg)).strip()
        raise RuntimeError(f"The Scienceverse Database search API: {msg}")

    nxt_raw = body.get("next")
    nxt: str | None
    if isinstance(nxt_raw, bool) or not isinstance(nxt_raw, str | int | float):
        nxt = None
    else:
        nxt = str(nxt_raw)

    raw_cols = body.get("columns") or []
    cols: list[str] = []
    seen_cols: set[str] = set()
    for c in raw_cols if isinstance(raw_cols, list) else [raw_cols]:
        cs = str(c)
        if cs not in seen_cols:
            seen_cols.add(cs)
            cols.append(cs)

    raw_rows = body.get("rows")
    rows = list(raw_rows) if isinstance(raw_rows, list) else []
    return {
        "rows": rows,
        "columns": cols,
        "truncated": body.get("truncated") is True,
        "next": nxt,
    }


def _scienceverse_df(rows: Sequence[Mapping[str, Any]], columns: Sequence[str]) -> pd.DataFrame:
    """Port of ``.scienceverse_df()``: convert API rows to a typed DataFrame."""
    import pandas as pd

    if len(rows) == 0:
        return pd.DataFrame({str(c): pd.Series([], dtype="string") for c in columns})

    row_keys: list[str] = []
    seen: set[str] = set()
    for c in columns:
        cs = str(c)
        if cs not in seen:
            seen.add(cs)
            row_keys.append(cs)
    for r in rows:
        if isinstance(r, Mapping):
            for k in r:
                ks = str(k)
                if ks not in seen:
                    seen.add(ks)
                    row_keys.append(ks)

    data: dict[str, Any] = {}
    for col in row_keys:
        vals = [r.get(col) if isinstance(r, Mapping) else None for r in rows]
        non_null = [v for v in vals if not is_missing(v)]
        if not non_null:
            data[col] = pd.array([None] * len(vals), dtype="boolean")
        elif any(isinstance(v, str) for v in non_null):
            data[col] = pd.array(
                [
                    None if is_missing(v) else (v if isinstance(v, str) else as_character(v))
                    for v in vals
                ],
                dtype="string",
            )
        elif all(isinstance(v, bool) for v in non_null):
            data[col] = pd.array(
                [None if is_missing(v) else bool(v) for v in vals], dtype="boolean"
            )
        elif all(isinstance(v, int) and not isinstance(v, bool) for v in non_null):
            data[col] = pd.array(
                [None if v is None or is_missing(v) else int(v) for v in vals], dtype="Int64"
            )
        elif all(isinstance(v, int | float) and not isinstance(v, bool) for v in non_null):
            data[col] = pd.array(
                [float("nan") if v is None or is_missing(v) else float(v) for v in vals],
                dtype="float64",
            )
        else:
            data[col] = pd.Series(vals, dtype=object).array

    return pd.DataFrame(data, columns=row_keys, index=pd.RangeIndex(len(rows)))


def scienceverse_search(q: str, what: str = "variables") -> pd.DataFrame:
    """Search the Scienceverse Database (port of ``scienceverse_search()``).

    Searches studies, variables, scales, code files or references through the
    Scienceverse Database search API. Returns at most 1,000 best matches and
    warns when results are truncated.
    """
    if not isinstance(what, str) or what not in _SEARCH_TARGETS:
        allowed = ", ".join(repr(t) for t in _SEARCH_TARGETS)
        raise ValueError(f"'what' should be one of {allowed}")
    if not isinstance(q, str):
        raise ValueError("q must be one character string")
    page = _scienceverse_get(f"scienceverse/search_{what}.json", {"q": q})
    if page["truncated"]:
        n = len(page["rows"])
        warnings.warn(
            f"More than {n} results: only the best {n} are given. Use more words, "
            "or scienceverse_table() or scienceverse_sql() for all.",
            stacklevel=2,
        )
    return _scienceverse_df(page["rows"], page["columns"])


def _filter_str(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return ",".join("" if is_missing(x) else str(x) for x in value)
    return "" if is_missing(value) else str(value)


def scienceverse_table(
    table: str,
    *args: Any,
    search: str | None = None,
    max_rows: int = 10000,
    **filters: Any,
) -> pd.DataFrame:
    """Fetch filtered rows of a Scienceverse Database table (port of ``scienceverse_table()``).

    Pass column filters as keyword arguments (e.g. ``study_id="psyarxiv-egra2_v3"``,
    ``n__gt=100``). Pages automatically in chunks of up to 1,000 rows up to *max_rows*.
    """
    if not isinstance(table, str) or not _TABLE_NAME_RE.match(table):
        raise ValueError("table must be the name of one table")
    if args:
        raise ValueError('every filter needs a column name, such as study_id = "psyarxiv-egra2_v3"')
    filter_params: dict[str, str] = {k: _filter_str(v) for k, v in filters.items()}
    if search is not None:
        filter_params["_search"] = str(search)

    rows: list[Mapping[str, Any]] = []
    columns: list[str] = []
    token: str | None = None
    while True:
        query: dict[str, Any] = dict(filter_params)
        query["_size"] = min(1000, max_rows - len(rows))
        if token is not None:
            query["_next"] = token
        page = _scienceverse_get(f"scienceverse/{table}.json", query)
        if token is None:
            col_set = set(page["columns"])
            unknown = [
                base_col
                for k in filter_params
                if k != "_search" and (base_col := _FILTER_OP_RE.sub("", k)) not in col_set
            ]
            if unknown:
                raise ValueError(
                    f"The table {table} has no column {', '.join(dict.fromkeys(unknown))}"
                )
        rows.extend(page["rows"])
        columns = page["columns"]
        token = page["next"]
        if token is None or len(page["rows"]) == 0:
            break
        if len(rows) >= max_rows:
            warnings.warn(
                f"More than {max_rows} rows match: only the first {max_rows} are given (max_rows).",
                stacklevel=2,
            )
            break
    return _scienceverse_df(rows, columns)


def scienceverse_sql(sql: str, params: Mapping[str, Any] | None = None) -> pd.DataFrame:
    """Run a read-only SQLite query against the Scienceverse Database (port of ``scienceverse_sql()``)."""
    if not isinstance(sql, str):
        raise ValueError("sql must be one character string")
    if params is None:
        param_dict: dict[str, Any] = {}
    else:
        if not isinstance(params, Mapping) or any(not isinstance(k, str) or not k for k in params):
            raise ValueError('params must be a named list, such as {"study": "psyarxiv-egra2_v3"}')
        param_dict = dict(params)
    page = _scienceverse_get("scienceverse/-/query.json", {"sql": sql, **param_dict})
    if page["truncated"]:
        n = len(page["rows"])
        warnings.warn(
            f"More than {n} rows: only the first {n} are given. Use limit and offset "
            "to get the others.",
            stacklevel=2,
        )
    return _scienceverse_df(page["rows"], page["columns"])
