"""Semantic Scholar title search client (port of ``R/db-semanticscholar.R``).

Searches Semantic Scholar for works matching reference titles (especially
conference proceedings without DOIs such as ICML, NeurIPS, ICLR). Reads an
optional free API key from the ``SEMANTIC_SCHOLAR_API_KEY`` environment variable.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from metacheck._r.base import as_character
from metacheck._values import is_missing
from metacheck.db import _utils
from metacheck.db._utils import as_vector, resp_body_json, unlist, url_encode

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["semanticscholar_query"]

_PARTICLES_RE = re.compile(
    r"^(?:van|von|de|der|den|del|della|da|di|du|dos|le|la|bin|ibn)$", re.IGNORECASE
)
_ARXIV_DOI_RE = re.compile(r"^10\.48550/", re.IGNORECASE)
_ARXIV_VENUE_RE = re.compile(r"^(?:arxiv|corr)\b", re.IGNORECASE)
_REFUSED_STATUSES = frozenset({429, 500, 502, 503, 504})


def _json_chr(x: Any, default: str | None = None) -> str | None:
    """Safe scalar string extraction from parsed JSON (port of ``.json_chr()``)."""
    if x is None:
        return default
    if isinstance(x, list | tuple | Mapping):
        flat = unlist(x)
        if not flat or is_missing(flat[0]):
            return default
        val = flat[0]
    else:
        if is_missing(x):
            return default
        val = x
    s = val if isinstance(val, str) else as_character(val)
    return default if s is None else s


def _json_int(x: Any, default: int | None = None) -> int | None:
    """Safe scalar integer extraction from parsed JSON (port of ``.json_int()``)."""
    if x is None:
        return default
    if isinstance(x, list | tuple | Mapping):
        flat = unlist(x)
        if not flat or is_missing(flat[0]):
            return default
        val = flat[0]
    else:
        if is_missing(x):
            return default
        val = x
    if isinstance(val, bool):
        return int(val)
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _name_parts(name: str) -> str:
    """Format ``"Given [particle] Family"`` as ``"[particle] Family, Given"``."""
    w = name.strip().split()
    if len(w) < 2:
        return name
    k = len(w) - 1
    while k > 1 and _PARTICLES_RE.match(w[k - 1]):
        k -= 1
    return f"{' '.join(w[k:])}, {' '.join(w[:k])}"


def _empty_frame() -> pd.DataFrame:
    import pandas as pd

    return pd.DataFrame(
        {
            "query": pd.Series([], dtype="Int64"),
            "doi": pd.Series([], dtype="string"),
            "url": pd.Series([], dtype="string"),
            "title": pd.Series([], dtype="string"),
            "year": pd.Series([], dtype="Int64"),
            "authors": pd.Series([], dtype="string"),
            "venue": pd.Series([], dtype="string"),
            "type": pd.Series([], dtype="string"),
            "error": pd.Series([], dtype="boolean"),
        }
    )


def _failed_row(query_1based: int) -> dict[str, Any]:
    return {
        "query": query_1based,
        "doi": None,
        "url": None,
        "title": None,
        "year": None,
        "authors": None,
        "venue": None,
        "type": None,
        "error": True,
    }


def _refused(resp: Any) -> bool:
    if resp is None:
        return True
    status = getattr(resp, "status_code", None)
    return not isinstance(status, int) or status in _REFUSED_STATUSES


def semanticscholar_query(title: Any) -> pd.DataFrame:
    """Search Semantic Scholar by title (port of ``semanticscholar_query()``).

    Returns a DataFrame with columns ``query`` (1-based index into *title*),
    ``doi``, ``url``, ``title``, ``year``, ``authors`` (``"Family, Given"``
    separated by ``"; "``), ``venue``, ``type`` (``"Preprint"``, ``"Conference"``,
    ``"JournalArticle"``, or NA) and ``error``. Failed searches produce a row
    with ``error = True``; unmatched titles produce no row.
    """
    from metacheck import http

    titles = as_vector(title)
    todo = [i for i, t in enumerate(titles) if not is_missing(t) and str(t).strip() != ""]
    if not todo:
        return _empty_frame()
    if not _utils.online("api.semanticscholar.org"):
        failed_rows = [_failed_row(i + 1) for i in todo]
        return _rows_to_frame(failed_rows)

    urls = [
        "https://api.semanticscholar.org/graph/v1/paper/search/match?fields="
        "title,year,authors,venue,externalIds,publicationTypes,url&query="
        + url_encode(str(titles[i]), reserved=True)
        for i in todo
    ]
    key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "")

    def req_func(spec: dict[str, Any]) -> dict[str, Any]:
        if not key:
            return spec
        out = dict(spec)
        out["headers"] = {**(out.get("headers") or {}), "x-api-key": key}
        return out

    def ask(indices: list[int], every: float) -> list[Any]:
        out: list[Any] = [None] * len(indices)
        for start in range(0, len(indices), 5):
            chunk_pos = list(range(start, min(start + 5, len(indices))))
            chunk_urls = [urls[indices[p]] for p in chunk_pos]
            resps_chunk = http.batch_query(
                chunk_urls,
                msg=None,
                batch_size=len(chunk_pos),
                delay=0,
                req_func=req_func,
                throttle_capacity=1,
                throttle_fill_time_s=every,
                timeout_s=15,
                max_tries=3,
            )
            for p, r in zip(chunk_pos, resps_chunk, strict=True):
                out[p] = r
            if all(_refused(r) for r in resps_chunk):
                break
        return out

    resps = ask(list(range(len(urls))), 1.1)
    again = [j for j, r in enumerate(resps) if _refused(r)]
    if again:
        http.sleep(10)
        retried = ask(again, 3.0)
        for j, r in zip(again, retried, strict=True):
            resps[j] = r

    rows: list[dict[str, Any]] = []
    for j, orig_i in enumerate(todo):
        q_idx = orig_i + 1
        resp = resps[j]
        if resp is not None and getattr(resp, "status_code", None) == 404:
            continue
        if (
            resp is None
            or not isinstance(getattr(resp, "status_code", None), int)
            or resp.status_code >= 400
        ):
            rows.append(_failed_row(q_idx))
            continue
        try:
            body = resp_body_json(resp)
        except Exception:
            body = None
        if not isinstance(body, Mapping) or body.get("data") is None:
            rows.append(_failed_row(q_idx))
            continue
        data = body["data"]
        if not isinstance(data, list):
            rows.append(_failed_row(q_idx))
            continue
        if len(data) == 0:
            continue
        d = data[0]
        if not isinstance(d, Mapping):
            rows.append(_failed_row(q_idx))
            continue

        raw_ids = d.get("externalIds")
        ids: Mapping[str, Any] = raw_ids if isinstance(raw_ids, Mapping) else {}
        types = [str(x) for x in unlist(d.get("publicationTypes")) if x is not None]
        venue = _json_chr(d.get("venue"))
        arxiv_id = _json_chr(ids.get("ArXiv"))
        rec_doi = _json_chr(ids.get("DOI"))

        arxiv_only = (
            bool(arxiv_id)
            and (rec_doi is None or bool(_ARXIV_DOI_RE.match(rec_doi)))
            and (venue is None or venue == "" or bool(_ARXIV_VENUE_RE.match(venue)))
        )

        raw_authors = d.get("authors")
        if isinstance(raw_authors, list) and raw_authors:
            auth_parts = [
                _name_parts(_json_chr(a.get("name"), "") or "") if isinstance(a, Mapping) else ""
                for a in raw_authors
            ]
            auth_str = "; ".join(auth_parts)
        else:
            auth_str = ""

        if arxiv_only:
            rec_type: str | None = "Preprint"
        elif "Conference" in types:
            rec_type = "Conference"
        elif "JournalArticle" in types:
            rec_type = "JournalArticle"
        else:
            rec_type = None

        rows.append(
            {
                "query": q_idx,
                "doi": rec_doi,
                "url": _json_chr(d.get("url")),
                "title": _json_chr(d.get("title")),
                "year": _json_int(d.get("year")),
                "authors": auth_str,
                "venue": venue,
                "type": rec_type,
                "error": False,
            }
        )

    if not rows:
        return _empty_frame()
    return _rows_to_frame(rows)


def _rows_to_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    import pandas as pd

    return pd.DataFrame(
        {
            "query": pd.array([r["query"] for r in rows], dtype="Int64"),
            "doi": pd.array([r["doi"] for r in rows], dtype="string"),
            "url": pd.array([r["url"] for r in rows], dtype="string"),
            "title": pd.array([r["title"] for r in rows], dtype="string"),
            "year": pd.array([r["year"] for r in rows], dtype="Int64"),
            "authors": pd.array([r["authors"] for r in rows], dtype="string"),
            "venue": pd.array([r["venue"] for r in rows], dtype="string"),
            "type": pd.array([r["type"] for r in rows], dtype="string"),
            "error": pd.array([r["error"] for r in rows], dtype="boolean"),
        }
    )
