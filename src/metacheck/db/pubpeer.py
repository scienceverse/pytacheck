"""PubPeer comments (port of ``R/db-pubpeer.R``)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from metacheck._r.base import as_character, trimws
from metacheck._values import field, is_missing
from metacheck.db._utils import as_vector, records_frame, resp_body_json, unlist

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["pubpeer_comments"]

_URL = "https://pubpeer.com/v3/publications?devkey=PubPeerZotero"
# busy or server errors PubPeer is asked again after
_TRANSIENT = (408, 429, 500, 502, 503, 504)


def _request_body(dois: list[str]) -> str:
    """``toJSON(list(dois = I(dois)), auto_unbox = TRUE)``: always an array, one DOI too
    (metacheck 3cd8c202: ``auto_unbox`` sent a single DOI as a string, U14)."""
    return json.dumps({"dois": dois}, ensure_ascii=False, separators=(",", ":"))


def _feedback_record(fb: Any) -> dict[str, Any]:
    users = field(fb, "users")
    user_list = (
        unlist(users) if isinstance(users, list | dict) else ([] if users is None else [users])
    )
    trimmed = trimws([u if isinstance(u, str) else str(u) for u in user_list])
    rec = {
        "doi": field(fb, "id"),
        "total_comments": field(fb, "total_comments"),
        "url": field(fb, "url"),
        "users": ", ".join(trimmed),
    }
    return {k: v for k, v in rec.items() if v is not None}


def pubpeer_comments(doi: Any) -> pd.DataFrame | None:
    """Get PubPeer comments for DOIs (port of ``pubpeer_comments()``).

    Returns one row per DOI (in input order) with ``doi``,
    ``total_comments`` (0 when PubPeer has none), ``url`` and ``users``, or
    ``None`` when the request fails (after 3 tries for a connection failure or a
    busy or server error).

    Differs from metacheck (U14): no DOIs give an empty table, and feedback
    without an ``id`` or a DOI PubPeer reports twice no longer fail the call
    (the first feedback for a DOI is used).
    """
    import pandas as pd

    from metacheck import http
    from metacheck.utils import get_option

    values = as_vector(doi)
    if not values:
        return pd.DataFrame(
            {
                "doi": pd.array([], dtype="string"),
                "total_comments": pd.array([], dtype="float64"),
                "url": pd.array([], dtype="string"),
                "users": pd.array([], dtype="string"),
            }
        )
    lower = [None if is_missing(v) else str(as_character(v)).lower() for v in values]
    url = str(get_option("metacheck.pubpeer.url", _URL) or _URL)
    use_sess = http._REQUEST_MEMO.get() is not None and http._is_real_transport(url)

    if use_sess:
        uniq = list(dict.fromkeys(d for d in lower if d is not None))
        need = [d for d in uniq if http._session_pubpeer_get(d) is None]
        if need:
            chunks = [need[start : start + 200] for start in range(0, len(need), 200)]

            def _fetch_chunk(chunk: list[str]) -> tuple[list[str], Any]:
                body = _request_body(chunk)
                resp = http.request(
                    "POST",
                    url,
                    content=body.encode("utf-8"),
                    headers={"Content-Type": "application/json;charset=UTF-8"},
                    max_tries=3,
                    retry_statuses=_TRANSIENT,
                    retry_on_failure=True,
                )
                return chunk, resp

            if len(chunks) > 1:
                from metacheck.archives._parallel import map_ordered

                fetched = map_ordered(_fetch_chunk, chunks, workers=min(4, len(chunks)))
            else:
                fetched = [_fetch_chunk(chunks[0])]

            for chunk, resp in fetched:
                if resp is None or resp.status_code != 200:
                    return None
                data = resp_body_json(resp)
                feedbacks = field(data, "feedbacks") or []
                if isinstance(feedbacks, dict):
                    feedbacks = list(feedbacks.values())
                pp_fb = [_feedback_record(fb) for fb in feedbacks]
                pp_fb = [r for r in pp_fb if r and r.get("doi") is not None]
                by_doi: dict[str, dict[str, Any]] = {}
                for r in pp_fb:
                    dk = str(r["doi"]).lower()
                    if dk not in by_doi:
                        by_doi[dk] = {
                            "total_comments": float(r.get("total_comments", 0.0)),
                            "url": r.get("url"),
                            "users": r.get("users"),
                        }
                entries = {
                    d: by_doi.get(d, {"total_comments": 0.0, "url": None, "users": None})
                    for d in chunk
                }
                http._session_pubpeer_put(entries)
        tc_list: list[float] = []
        url_list: list[Any] = []
        users_list: list[Any] = []
        for d in lower:
            hit = http._session_pubpeer_get(d) if d is not None else None
            if hit is None:
                tc_list.append(0.0)
                url_list.append(None)
                users_list.append(None)
            else:
                tc_list.append(float(hit["total_comments"]))
                url_list.append(hit["url"])
                users_list.append(hit["users"])
        return pd.DataFrame(
            {
                "doi": pd.array(
                    [None if is_missing(v) else str(as_character(v)) for v in values],
                    dtype="string",
                ),
                "total_comments": pd.array(tc_list, dtype="float64"),
                "url": pd.array(url_list, dtype="string"),
                "users": pd.array(users_list, dtype="string"),
            }
        )

    body = _request_body([d for d in lower if d is not None])

    # PubPeer is asked up to 3 times when it does not answer or answers with a busy or
    # server error: a single failed request made ref_pubpeer fail although PubPeer
    # answered the same DOIs later (metacheck 0.4.4.41). No answer at all gives None,
    # as an error answer does.
    resp = http.request(
        "POST",
        url,
        content=body.encode("utf-8"),
        headers={"Content-Type": "application/json;charset=UTF-8"},
        max_tries=3,
        retry_statuses=_TRANSIENT,
        retry_on_failure=True,
    )
    if resp is None or resp.status_code != 200:
        return None  # Request failed

    data = resp_body_json(resp)
    feedbacks = field(data, "feedbacks") or []
    if isinstance(feedbacks, dict):
        feedbacks = list(feedbacks.values())
    pp_fb = [_feedback_record(fb) for fb in feedbacks]
    # feedback without an id cannot be matched to a DOI
    pp_fb = [r for r in pp_fb if r and r.get("doi") is not None]

    if not pp_fb:
        return pd.DataFrame(
            {
                "doi": pd.array(lower, dtype="string"),
                "total_comments": pd.array([0.0] * len(values), dtype="float64"),
                "url": pd.array([None] * len(values), dtype="string"),
                "users": pd.array([None] * len(values), dtype="string"),
            }
        )

    # data.frame(doi = tolower(doi)) |> left_join(pp_fb, by = "doi")
    fb_frame = records_frame(pp_fb)
    fb_cols = [c for c in fb_frame.columns if c != "doi"]
    fb_values = {c: fb_frame[c].tolist() for c in fb_cols}
    first: dict[Any, int] = {}
    i: int | None
    for i, d in enumerate(fb_frame["doi"].tolist()):
        first.setdefault(None if is_missing(d) else str(d).lower(), i)
    rows: list[dict[str, Any]] = []
    for d in lower:
        i = first.get(d) if d is not None else None
        rows.append(
            {"doi": d} if i is None else {"doi": d, **{c: fb_values[c][i] for c in fb_cols}}
        )
    for row, original in zip(rows, values, strict=True):
        row["doi"] = None if is_missing(original) else original
        for c in fb_cols:
            if c in row and is_missing(row[c]):
                row[c] = None
    out = records_frame(rows, columns=["doi", *fb_cols])
    for col in ("total_comments", "url", "users"):  # the columns of a result
        if col not in out.columns:
            out[col] = pd.array(
                [None] * len(out), dtype="float64" if col == "total_comments" else "string"
            )
    if "total_comments" in out.columns:
        tc = out["total_comments"]
        if tc.isna().any():
            out["total_comments"] = tc.astype("float64").fillna(0.0)
    return out
