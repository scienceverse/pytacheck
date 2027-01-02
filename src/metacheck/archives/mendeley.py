"""Mendeley Data (port of ``R/archive-mendeley.R``).

Mendeley Data is one hosted service (institutional front ends share its
backend), so links are recognised by ``data.mendeley.com`` or the
``10.17632`` DOI prefix. Its public API only lists the files of a dataset's
current version, so dataset ids drop any version suffix.
"""

from __future__ import annotations

import warnings
from typing import Any

import pandas as pd

from metacheck._values import field, field_or_value, is_missing

__all__ = ["mendeley_info", "mendeley_links"]

_ID_PATTERNS = (
    r"10\.17632/([A-Za-z0-9]+)(?:\.[0-9]+)?",
    r"data\.mendeley\.com/datasets/([A-Za-z0-9]+)(?:/[0-9]+)?",
)


def mendeley_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-mendeley.R::mendeley_links(): Mendeley Data links in papers.

    Hyperlinks from the paper's (or paper list's) ``url`` table mentioning
    ``data.mendeley.com`` or ``10.17632/``, plus bare dataset URLs and DOIs in
    the text. Trailing slashes are stripped and duplicate rows dropped;
    ``mendeley_url``, ``mendeley_id`` and ``mendeley_link`` (the dataset's
    DOI URL) columns are added.
    """
    from metacheck.archives.dataone import _scan_links
    from metacheck.archives.dataverse import _collect_links, _string_series, _url_rows

    found_href = _url_rows(paper, r"data\.mendeley\.com|10\.17632/")
    bare = (
        r"(?:https?://)?data\.mendeley\.com/datasets/[A-Za-z0-9]+(?:/[0-9]+)?"
        r"|(?:https?://)?(?:doi\.org/)?10\.17632/[A-Za-z0-9]+(?:\.[0-9]+)?"
    )
    other = _scan_links(paper, bare, ["data.mendeley.com/datasets/", "10.17632/"])
    links = _collect_links([found_href, other])
    ids = [_mendeley_id_one(u) for u in links["href"].tolist()]
    links["mendeley_url"] = links["href"]
    links["mendeley_id"] = _string_series(ids)
    links["mendeley_link"] = _string_series(
        [None if i is None else f"https://doi.org/10.17632/{i}" for i in ids]
    )
    return links


def _mendeley_id_one(x: Any) -> str | None:
    from metacheck.archives.reshare import _id_one

    return _id_one(x, "^[A-Za-z0-9]+$", _ID_PATTERNS)


def _mendeley_id(mendeley_url: Any) -> Any:
    """Port of R/archive-mendeley.R::.mendeley_id(): dataset ids from URLs or DOIs.

    An alphanumeric value is an id; otherwise the id is taken from a
    ``10.17632/<id>[.<version>]`` DOI or a
    ``data.mendeley.com/datasets/<id>[/<version>]`` URL (the version is
    dropped); ``None`` where there is none. A string gives a string, a
    sequence a list.
    """
    from metacheck.archives.dataone import _map

    return _map(mendeley_url, _mendeley_id_one)


#: R: ``.mendeley_info_cols`` (given, empty, when no dataset of a call could be read)
MENDELEY_INFO_COLS: dict[str, str] = {
    "title": "character",
    "doi": "character",
    "description": "character",
    "publication_date": "character",
    "updated_date": "character",
    "authors": "list",
    "license": "character",
    "files": "list",
}


def mendeley_info(
    mendeley_url: Any, id_col: int | str = 1, pb: Any = None, cache: bool = False
) -> pd.DataFrame:
    """Port of R/archive-mendeley.R::mendeley_info(): look up Mendeley Data datasets.

    *mendeley_url* is a URL/DOI/id, a sequence of them, or a table whose
    *id_col* (1-based position or name) holds them (e.g. from
    :func:`mendeley_links`). Each dataset is fetched from the public API
    (with *cache*, from the on-disk listing cache when possible); the input
    rows are returned with ``mendeley_id`` and the dataset's ``title``,
    ``doi``, ``description``, ``publication_date``, ``updated_date``,
    ``authors``, ``license`` and ``files`` (or ``error``) added.
    """
    from metacheck.archives.reshare import _info_by_id
    from metacheck.utils import online

    if not online("data.mendeley.com"):
        raise ConnectionError("data.mendeley.com seems to be offline")
    return _info_by_id(
        mendeley_url,
        id_col,
        pb,
        cache,
        url_col="mendeley_url",
        id_name="mendeley_id",
        to_id=_mendeley_id_one,
        label="Mendeley Data",
        noun="dataset",
        cache_ns="mendeley",
        one=_mendeley_info,
        suffix=".mendeley",
        cols=MENDELEY_INFO_COLS,
    )


def _mendeley_info(mendeley_id: Any, pb: Any = None) -> pd.DataFrame:
    """Port of R/archive-mendeley.R::.mendeley_info(): one Mendeley Data dataset.

    Returns a one-row table: ``mendeley_id`` and either ``error``
    (``"unfound"``, with a warning, for an error status or a body holding only
    an error; or ``"parse_error"``) or ``title``,
    ``doi``, ``description``, ``publication_date``, ``updated_date``,
    ``authors``, ``license`` and ``files`` (the API's file records).
    """
    from metacheck import http
    from metacheck._r import trimws
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.dataverse import (
        _cell,
        _elements,
        _empty_or,
        _field_cell,
        _paste,
        _query,
    )
    from metacheck.archives.psycharchives import _obj_cell, _paste_json, _resp_json

    with _spinner(pb) as bar:
        mid = _paste(mendeley_id)
        _tick(bar, f"* Retrieving info from Mendeley Data {mid}...")
        obj: dict[str, pd.Series] = {"mendeley_id": _cell(None if is_missing(mendeley_id) else mid)}

        resp = _query(f"https://data.mendeley.com/public-api/datasets/{mid}", lambda spec: spec)
        if resp is None or resp.status_code != 200:
            # Mendeley answers 400 for a dataset that does not exist (see below)
            reason = http.unread_reason(resp, gone=(400, 404, 410))
            http.unread_warning(mid, reason)
            obj["error"] = _cell(reason)
            return pd.DataFrame(obj)

        rec = _resp_json(resp)
        if rec is None:
            obj["error"] = _cell("parse_error")
            return pd.DataFrame(obj)
        # Mendeley has also answered a missing dataset with HTTP 200 and only an
        # error in the body ({"error": {"message": "error - dataset not found"}})
        if field(rec, "error") is not None and field(rec, "id") is None:
            warnings.warn(f"{mid} could not be found", stacklevel=2)
            obj["error"] = _cell("unfound")
            return pd.DataFrame(obj)

        def author(a: Any) -> str | None:
            first = _paste_json(_empty_or(field(a, "first_name"), ""))
            last = _paste_json(_empty_or(field(a, "last_name"), ""))
            full = trimws(f"{first} {last}")
            return str(full) if full else None

        contributors = field(rec, "contributors")
        authors = (
            [author(a) for a in _elements(contributors)]
            if isinstance(contributors, list | dict)
            else []
        )

        obj["title"] = _field_cell(_empty_or(field(rec, "name"), None))
        # a plain-string `doi` is the DOI itself (metacheck's `rec$doi$id` fails on it: U34)
        doi = field_or_value(field(rec, "doi"), "id")
        obj["doi"] = _field_cell(_empty_or(doi, None))
        obj["description"] = _field_cell(_empty_or(field(rec, "description"), None))
        obj["publication_date"] = _field_cell(_empty_or(field(rec, "publish_date"), None))
        obj["updated_date"] = _field_cell(_empty_or(field(rec, "modified_on"), None))
        obj["authors"] = _obj_cell(authors)
        licence = field(rec, "data_licence")
        obj["license"] = _field_cell(
            _empty_or(
                _empty_or(
                    field_or_value(licence, "short_name"), field_or_value(licence, "full_name")
                ),
                None,
            )
        )
        files = field(rec, "files")
        obj["files"] = _obj_cell(files if files is not None else [])
        return pd.DataFrame(obj)
