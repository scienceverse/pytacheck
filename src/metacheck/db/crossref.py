"""Crossref, DataCite and OpenAlex lookups (port of ``R/db-crossref.R``)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from metacheck._r.base import as_character
from metacheck._values import field, is_missing
from metacheck.db import _utils
from metacheck.db._utils import (
    NA_character,
    NA_real,
    as_vector,
    default_email,
    paste_unlist,
    records_frame,
    resp_body_json,
    resp_content_type,
    unlist,
    url_encode,
)

if TYPE_CHECKING:
    import httpx
    import pandas as pd

__all__ = [
    "add_bib_match",
    "crossref_doi",
    "crossref_query",
    "datacite_doi",
    "datacite_query",
    "doi_csl",
    "doi_ra",
    "openalex_doi",
    "openalex_query",
]

CROSSREF_DOI_SELECT = (
    "DOI",
    "type",
    "title",
    "author",
    "container-title",
    "volume",
    "issue",
    "page",
    "URL",
    "abstract",
    "year",
    "error",
)
CROSSREF_QUERY_SELECT = (
    "DOI",
    "score",
    "type",
    "title",
    "author",
    "editor",
    "publisher",
    "container-title",
    "year",
    "volume",
    "issue",
    "page",
    "URL",
)

_BIBTYPES = {
    "journal-article": "article",
    "book": "book",
    "book-chapter": "incollection",
    "book-part": "inbook",
    "book-section": "inbook",
    "book-series": "book",
    "edited-book": "book",
    "reference-book": "book",
    "monograph": "book",
    "report": "techreport",
    "proceedings-article": "inproceedings",
    "proceedings": "proceedings",
    "conference-paper": "inproceedings",
    "conference-proceeding": "proceedings",
    "posted-content": "misc",
    "dissertation": "phdthesis",
    "thesis": "phdthesis",
    "dataset": "misc",
    "standard": "misc",
    "reference-entry": "incollection",
    "reference-work": "book",
    "report-series": "techreport",
    "other": "misc",
}


# ---------------------------------------------------------------------------
# small R helpers
# ---------------------------------------------------------------------------


def _r_length(x: Any) -> int:
    if x is None:
        return 0
    if isinstance(x, list | tuple | Mapping):
        return len(x)
    return 1


def _first(x: Any) -> Any:
    """``x[[1]]`` (a scalar is its own first element; an empty list errors)."""
    if isinstance(x, list | tuple):
        if not x:
            raise IndexError("subscript out of bounds")
        return x[0]
    if isinstance(x, Mapping):
        if not x:
            raise IndexError("subscript out of bounds")
        return next(iter(x.values()))
    return x


def _unlist_first(x: Any) -> Any:
    """``unlist(x)[[1]]`` (``NULL`` when there is nothing)."""
    values = unlist(x)
    if not values:
        return None
    if any(isinstance(v, str) for v in values):
        return as_character(values[0])
    if any(isinstance(v, float) for v in values):
        return float(values[0])
    return values[0]


def _info_value(x: Any) -> Any:
    """``if (length(i) == 1 & is.atomic(i)) i[[1]] else unlist(i) |> paste(collapse = "; ")``."""
    if x is None or isinstance(x, str | int | float | bool):
        return x
    return paste_unlist(x, collapse="; ")


def _is_paperish(x: Any) -> bool:
    from metacheck.papers.model import Paper, PaperList

    return isinstance(x, Paper | PaperList) or (
        isinstance(x, list | tuple) and len(x) > 0 and all(isinstance(p, Paper) for p in x)
    )


def _paper_dois(papers: Any) -> list[Any]:
    from metacheck.papers.tables import paper_table

    info = paper_table(papers, "info", ["doi"])
    if "doi" not in info.columns:
        return []
    return [None if is_missing(v) else v for v in info["doi"].tolist()]


_INT_MAX = 2147483647
_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\t": "\\t",
    "\r": "\\r",
    "\a": "\\a",
    "\b": "\\b",
    "\f": "\\f",
    "\v": "\\v",
}


def _deparse_str(s: str) -> str:
    """``deparse()`` of one string: quoted, with R's escapes."""
    out = []
    for ch in s:
        esc = _ESCAPES.get(ch)
        if esc is not None:
            out.append(esc)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\{ord(ch):03o}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _deparse(v: Any) -> str:
    """``deparse()`` of a parsed-JSON value (JSON integers are R integers: ``1L``)."""
    if v is None:
        return "NULL"
    if isinstance(v, str):
        return _deparse_str(v)
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        # jsonlite gives an integer when it fits, else a double
        return f"{v}L" if abs(v) <= _INT_MAX else (as_character(float(v)) or "NA")
    if isinstance(v, list | tuple):
        return "list(" + ", ".join(_deparse(e) for e in v) + ")"
    if isinstance(v, Mapping):
        inner = ", ".join(
            (f"{k} = " if _syntactic(str(k)) else f"`{k}` = ") + _deparse(e) for k, e in v.items()
        )
        return f"list({inner})"
    s = as_character(v)
    return "NA" if s is None else s


def _syntactic(name: str) -> bool:
    from metacheck._r.regex import grepl

    return bool(grepl(r"^((([[:alpha:]]|[.][._[:alpha:]])[._[:alnum:]]*)|[.])$", name))


def _deparse_chr_vector(values: Sequence[Any]) -> str:
    """``deparse()`` of a character vector held in a list cell (``c("a", "b")``)."""
    if len(values) == 0:
        return "character(0)"
    parts = ["NA" if is_missing(v) else _deparse_str(str(v)) for v in values]
    return parts[0] if len(parts) == 1 else "c(" + ", ".join(parts) + ")"


def _df_column(df: pd.DataFrame, name: str) -> list[Any] | None:
    """The column called *name* (exactly) as a list, missing cells ``None``; ``None`` if absent.

    The first of duplicate names wins, as in R.
    """
    cols = [str(c) for c in df.columns]
    if name not in cols:
        return None
    return [
        None if (not isinstance(v, list | tuple | Mapping) and is_missing(v)) else v
        for v in df.iloc[:, cols.index(name)].tolist()
    ]


def _encode_query(value: Any) -> str:
    """``utils::URLencode(x, reserved = TRUE) |> gsub("%28", "(") |> gsub("%29", ")")``.

    A list cell (several authors) is searched as its values joined with
    ``", "`` and a missing value not at all (metacheck searched the deparsed
    list, ``c("A", "B")``, and ``"NA"``; U13).
    """
    if isinstance(value, list | tuple):
        vals = [_paste_chr(e) for e in unlist(value) if not is_missing(e) and e != ""]
        value = ", ".join(vals) if vals else None
    if value is None or is_missing(value):
        # a missing field is left out of the query (metacheck searched "NA")
        return ""
    return url_encode(value, reserved=True).replace("%28", "(").replace("%29", ")")


def _nzchar(s: str) -> bool:
    return len(s) > 0


#: Minimum number of unique valid batchable DOIs before using multi-DOI
#: filter endpoints (DataCite / OpenAlex). Crossref uses ``_CROSSREF_BATCH_MIN = 5``.
_MULTI_DOI_MIN = 3
_CROSSREF_BATCH_MIN = 5
_CROSSREF_BATCH_MAX = 40
_CROSSREF_URL_MAX = 1800
_MAX_BATCH_URL_LEN = 1800

#: Official Crossref ``/works`` ``select=`` field names (verified against live Crossref API).
_CROSSREF_SELECTABLE = frozenset(
    {
        "DOI",
        "ISBN",
        "ISSN",
        "URL",
        "abstract",
        "accepted",
        "alternative-id",
        "approved",
        "archive",
        "article-number",
        "assertion",
        "author",
        "chair",
        "clinical-trial-number",
        "container-title",
        "content-created",
        "content-domain",
        "created",
        "degree",
        "deposited",
        "editor",
        "event",
        "funder",
        "group-title",
        "indexed",
        "is-referenced-by-count",
        "issn-type",
        "issue",
        "issued",
        "license",
        "link",
        "member",
        "original-title",
        "page",
        "posted",
        "prefix",
        "published",
        "published-online",
        "published-print",
        "publisher",
        "publisher-location",
        "reference",
        "references-count",
        "relation",
        "resource",
        "score",
        "short-container-title",
        "short-title",
        "standards-body",
        "subject",
        "subtitle",
        "title",
        "translator",
        "type",
        "update-policy",
        "update-to",
        "updated-by",
        "volume",
    }
)


def _is_batchable_doi(doi: str, forbidden: str) -> bool:
    """Whether *doi* is safe to embed in a multi-DOI filter query string."""
    return bool(doi) and not any(ch in forbidden or ch.isspace() for ch in doi)


def _chunk_by_length(x: Sequence[str], max_items: int, max_bytes: int) -> list[int]:
    """Port of ``.chunk_by_length()``: 1-based chunk index per item bounded by count & UTF-8 bytes."""
    chunk: list[int] = []
    k = 1
    n = 0
    total_bytes = 0
    for item in x:
        item_bytes = len(item.encode("utf-8"))
        add = item_bytes + (1 if n > 0 else 0)
        if n > 0 and (n >= max_items or total_bytes + add > max_bytes):
            k += 1
            n = 0
            total_bytes = 0
            add = item_bytes
        chunk.append(k)
        n += 1
        total_bytes += add
    return chunk


def _chunk_items(
    items: Sequence[str],
    *,
    max_items: int,
    base_len: int,
    token_fn: Any,
    sep_len: int = 1,
    max_url_len: int = _MAX_BATCH_URL_LEN,
) -> list[list[str]]:
    """Pack *items* into chunks bounded by both *max_items* and *max_url_len*."""
    chunks: list[list[str]] = []
    cur: list[str] = []
    cur_len = base_len
    for item in items:
        tok_len = len(token_fn(item))
        add_len = tok_len + (sep_len if cur else 0)
        if cur and (len(cur) >= max_items or cur_len + add_len > max_url_len):
            chunks.append(cur)
            cur = [item]
            cur_len = base_len + tok_len
        else:
            cur.append(item)
            cur_len += add_len
    if cur:
        chunks.append(cur)
    return chunks


def _crossref_api_select(select: Sequence[str]) -> list[str] | None:
    """Port of ``.crossref_api_select()``: fields for ``/works?select=``, or ``None`` for full records."""
    sel = [name for name in select if name != "error"]
    if not sel or not all(name in _CROSSREF_SELECTABLE for name in sel):
        return None
    return list(dict.fromkeys(["DOI", *sel]))


def _batch_unique(urls: Sequence[str], **kwargs: Any) -> list[Any]:
    """``http.batch_query()`` asking each distinct address once (a DOI or reference given
    more than once, e.g. the same reference in several papers); the answer is given for
    every place the address occurs."""
    from metacheck import http

    unique = list(dict.fromkeys(urls))
    resps = http.batch_query(unique, **kwargs)
    by_url = dict(zip(unique, resps, strict=True))
    return [by_url[u] for u in urls]


# ---------------------------------------------------------------------------
# DataCite
# ---------------------------------------------------------------------------


def _datacite_title(x: Any) -> Any:
    """The ``title`` field of the first title object (or of the container object).

    metacheck takes ``unlist(x)[[1]]``, the object's first value: the language
    of ``{"lang": "en", "title": ...}`` or the type of a container
    ``{"type": "Series", "title": ...}`` (U12).
    """
    if not isinstance(x, Mapping | list):
        return _unlist_first(x)
    for item in [x] if isinstance(x, Mapping) else x:
        if isinstance(item, Mapping):
            title = item.get("title")
            if isinstance(title, str):
                return title
        elif isinstance(item, str):
            return item
    return None


def _datacite_row(bd: Any) -> dict[str, Any]:
    import pandas as pd

    from metacheck.db.doi import _json_chr, _json_int, _typed_value

    data_obj = bd.get("data") if isinstance(bd, Mapping) else None
    att = data_obj.get("attributes") if isinstance(data_obj, Mapping) else None
    if not isinstance(att, Mapping):
        att = {}

    # authors (preserve position and name-only organisation creators)
    creators = att.get("creators")
    authors: Any
    if isinstance(creators, list) and creators:
        author_rows: list[dict[str, Any]] = []
        for a in creators:
            if not isinstance(a, Mapping) or len(a) == 0:
                author_rows.append({"given": None, "family": None})
            else:
                fam = _json_chr(a.get("familyName"))
                giv = _json_chr(a.get("givenName"))
                if fam is None:
                    fam = _json_chr(a.get("name"))
                author_rows.append({"given": giv, "family": fam})
        authors = author_rows
    elif isinstance(creators, Mapping) and creators:
        author_rows = []
        for a in creators.values():
            if not isinstance(a, Mapping) or len(a) == 0:
                author_rows.append({"given": None, "family": None})
            else:
                fam = _json_chr(a.get("familyName"))
                giv = _json_chr(a.get("givenName"))
                if fam is None:
                    fam = _json_chr(a.get("name"))
                author_rows.append({"given": giv, "family": fam})
        authors = author_rows
    else:
        authors = pd.DataFrame(
            {"given": pd.Series([], dtype="string"), "family": pd.Series([], dtype="string")}
        )

    titles = att.get("titles")
    if isinstance(titles, list) and titles and isinstance(titles[0], Mapping):
        title_val = _json_chr(titles[0].get("title"))
    else:
        title_val = _json_chr(titles)

    cont = att.get("container")
    cont_val = _json_chr(cont.get("title")) if isinstance(cont, Mapping) else _json_chr(cont)

    dates = att.get("dates")
    if isinstance(dates, list) and dates and isinstance(dates[0], Mapping):
        date_val = _json_chr(dates[0].get("date"))
    else:
        date_val = _json_chr(dates)

    raw_types = att.get("types")
    types: Mapping[str, Any] = raw_types if isinstance(raw_types, Mapping) else {}
    pub_year = _json_int(att.get("publicationYear"))

    info = {
        "service": "datacite",
        "service_id": _json_chr(data_obj.get("id")) if isinstance(data_obj, Mapping) else None,
        "score": None,
        "doi": _json_chr(att.get("doi")),
        "bib_type": _json_chr(types.get("bibtex")),
        "title": title_val,
        "authors": None,
        "container": cont_val,
        "publisher": _json_chr(att.get("publisher")),
        "year": float(pub_year) if pub_year is not None else None,
        "date": date_val,
        "url": _json_chr(att.get("url")),
        "version": _json_chr(att.get("version")),
    }
    row = {
        k: (NA_real if k == "year" else NA_character) if v is None else _typed_value(k, v)
        for k, v in info.items()
    }
    row["score"] = float("nan")
    row["authors"] = authors
    return row


def _encode_datacite_path(s: str) -> str:
    if not s:
        return ""
    return "/".join(url_encode(p, reserved=True) for p in s.split("/"))


def datacite_doi(doi: Any) -> pd.DataFrame | None:
    """DOI info from DataCite (port of ``datacite_doi()``).

    Returns a ``bib_match``-style table (``service`` = ``"datacite"``) with
    one row per DOI; a DOI whose lookup fails gets a row of ``NA``.
    metacheck returns ``NULL`` for the whole call on any HTTP error and drops
    the row of a response that is not JSON, shifting later rows (U12).
    ``title`` and ``container`` are the ``title`` fields of the first title
    and of the container (metacheck took their first field, which can be the
    title's language or the container's type).
    """
    import pandas as pd

    values = as_vector(doi)
    if len(values) == 0:
        return pd.DataFrame(
            {
                "service": pd.Series([], dtype="string"),
                "title": pd.Series([], dtype="string"),
                "authors": pd.Series([], dtype=object),
                "doi": pd.Series([], dtype="string"),
            }
        )

    from metacheck import http
    from metacheck.db._cache import doi_cache_get, doi_cache_put
    from metacheck.db.doi import doi_clean

    cleaned = doi_clean(list(values))
    is_valid = [not is_missing(v) for v in values]
    valid_idx = [i for i, ok in enumerate(is_valid) if ok]

    bibdata: list[Any] = [None] * len(values)
    for i, ok in enumerate(is_valid):
        if not ok:
            bibdata[i] = {"doi": None}

    if valid_idx:
        unique_dois = list(dict.fromkeys(str(cleaned[i]) for i in valid_idx))
        found_by_lower: dict[str, dict[str, Any]] = {}
        todo: list[str] = []
        for d in unique_dois:
            cached = doi_cache_get("datacite", d.lower())
            if cached is not None:
                found_by_lower[d.lower()] = cached
            else:
                todo.append(d)

        batchable = [d for d in todo if _is_batchable_doi(d, ",?&#%")]
        non_batchable = [d for d in todo if not _is_batchable_doi(d, ",?&#%")]
        all_conn_failed = False

        if len(batchable) >= _MULTI_DOI_MIN:
            base = "https://api.datacite.org/dois?ids=&page[size]=50"
            chunks = _chunk_items(
                batchable,
                max_items=50,
                base_len=len(base),
                token_fn=lambda d: d,
            )
            batch_urls = [
                f"https://api.datacite.org/dois?ids={','.join(chunk)}&page[size]={len(chunk)}"
                for chunk in chunks
            ]
            # DataCite identified rate limit is 1,000 req / 5 min (~3.3 req/s).
            batch_resps = http.batch_query(
                batch_urls,
                msg="Querying DataCite",
                throttle_capacity=3,
                throttle_fill_time_s=1,
            )
            all_conn_failed = all(r is None for r in batch_resps)
            for resp in batch_resps:
                if (
                    resp is None
                    or resp.status_code >= 400
                    or resp_content_type(resp) != "application/json"
                ):
                    continue
                try:
                    body = resp_body_json(resp)
                except Exception:  # noqa: S112 - malformed batch JSON falls back per-DOI
                    continue
                items = field(body, "data")
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    ident = field(item, "id") or field(field(item, "attributes"), "doi")
                    if isinstance(ident, str) and ident:
                        wrapped = {"data": dict(item)}
                        found_by_lower[ident.lower()] = wrapped
                        doi_cache_put("datacite", ident.lower(), wrapped)

        fallback_dois = (
            non_batchable
            if all_conn_failed
            else [d for d in todo if d.lower() not in found_by_lower]
        )
        if fallback_dois:
            urls = [
                "https://api.datacite.org/dois/" + _encode_datacite_path(d) for d in fallback_dois
            ]
            resps = _batch_unique(
                urls,
                msg="Querying DataCite",
                throttle_capacity=3,
                throttle_fill_time_s=1,
            )
            for d, resp in zip(fallback_dois, resps, strict=True):
                value = None
                if (
                    resp is not None
                    and resp.status_code < 400
                    and resp_content_type(resp) == "application/json"
                ):
                    try:
                        value = resp_body_json(resp)
                    except Exception:  # not JSON: no information for this DOI
                        value = None
                if isinstance(value, Mapping):
                    rec = dict(value)
                    found_by_lower[d.lower()] = rec
                    doi_cache_put("datacite", d.lower(), rec)

        for i in valid_idx:
            bibdata[i] = found_by_lower.get(str(cleaned[i]).lower())

    rows = []
    for bd in bibdata:
        try:
            rows.append(_datacite_row(bd))
        except (IndexError, TypeError, ValueError):  # a malformed record
            rows.append(_datacite_row(None))
    return records_frame(rows)


# ---------------------------------------------------------------------------
# doi_ra, doi_csl, datacite_query
# ---------------------------------------------------------------------------


def doi_ra(doi: Any) -> pd.DataFrame:
    """Registration agency of DOIs from doi.org (port of ``doi_ra()``).

    Returns a DataFrame with columns ``doi``, ``ra`` (e.g. ``"Crossref"``,
    ``"DataCite"``) and ``exists`` (``True`` when registered, ``False`` when
    doi.org reports ``"DOI does not exist"`` or ``"Invalid DOI"``, NA when
    missing or lookup failed).
    """
    import pandas as pd

    from metacheck import http
    from metacheck.db.doi import _json_chr, doi_clean

    raw_dois = [None if is_missing(v) else as_character(v) for v in as_vector(doi)]
    n = len(raw_dois)
    cleaned = doi_clean(list(raw_dois)) if n else []
    todo = list(dict.fromkeys(str(c) for c in cleaned if c is not None and str(c) != ""))

    if not todo or not _utils.online("doi.org"):
        return pd.DataFrame(
            {
                "doi": pd.array(raw_dois, dtype="string"),
                "ra": pd.array([None] * n, dtype="string"),
                "exists": pd.array([None] * n, dtype="boolean"),
            }
        )

    by_lower: dict[str, tuple[str | None, str | None]] = {}
    for start in range(0, len(todo), 20):
        chunk = todo[start : start + 20]
        url = "https://doi.org/ra/" + ",".join(url_encode(d, reserved=True) for d in chunk)
        try:
            resp = http.request("GET", url, timeout=30.0, max_tries=2)
            j = resp_body_json(resp) if (resp is not None and resp.status_code < 400) else None
        except Exception:
            j = None
        if not isinstance(j, list) or not j:
            continue
        for entry in j:
            if not isinstance(entry, Mapping):
                continue
            r_doi = _json_chr(entry.get("DOI"))
            if r_doi is None:
                continue
            by_lower[r_doi.lower()] = (
                _json_chr(entry.get("RA")),
                _json_chr(entry.get("status")),
            )

    ra_vals: list[str | None] = []
    exists_vals: list[bool | None] = []
    for c in cleaned:
        if c is None or str(c) == "":
            ra_vals.append(None)
            exists_vals.append(None)
            continue
        ra_v, st_v = by_lower.get(str(c).lower(), (None, None))
        ra_vals.append(ra_v)
        if ra_v is not None:
            exists_vals.append(True)
        elif st_v in ("DOI does not exist", "Invalid DOI"):
            exists_vals.append(False)
        else:
            exists_vals.append(None)

    return pd.DataFrame(
        {
            "doi": pd.array(raw_dois, dtype="string"),
            "ra": pd.array(ra_vals, dtype="string"),
            "exists": pd.array(exists_vals, dtype="boolean"),
        }
    )


_CSL_TYPES: dict[str, str] = {
    "article-journal": "article",
    "book": "book",
    "chapter": "incollection",
    "paper-conference": "inproceedings",
    "report": "techreport",
    "thesis": "phdthesis",
    "entry-encyclopedia": "incollection",
    "entry-dictionary": "incollection",
}
_VALID_BIB_TYPES = frozenset(_CSL_TYPES.values()) | {"inbook", "proceedings"}


def doi_csl(doi: Any) -> pd.DataFrame:
    """CSL JSON record of DOIs from doi.org (port of ``doi_csl()``).

    Returns a DataFrame with columns ``doi``, ``title``, ``year``, ``container``,
    ``bib_type`` and ``authors`` (each cell a DataFrame with ``given`` and
    ``family`` string columns).
    """
    import pandas as pd

    from metacheck import _json, http
    from metacheck.db.doi import _json_chr, _json_int, doi_clean

    raw_dois = as_vector(doi)
    n = len(raw_dois)
    empty_authors = lambda: pd.DataFrame(  # noqa: E731
        {"given": pd.Series([], dtype="string"), "family": pd.Series([], dtype="string")}
    )

    out_doi: list[str | None] = [None] * n
    out_title: list[str | None] = [None] * n
    out_year: list[int | None] = [None] * n
    out_container: list[str | None] = [None] * n
    out_bib_type: list[str | None] = [None] * n
    out_authors: list[pd.DataFrame] = [empty_authors() for _ in range(n)]

    cleaned = doi_clean(list(raw_dois)) if n else []
    todo = [i for i, c in enumerate(cleaned) if c is not None and str(c) != ""]

    if todo and _utils.online("doi.org"):
        urls = ["https://doi.org/" + url_encode(str(cleaned[i]), reserved=True) for i in todo]
        resps = http.batch_query(
            urls,
            msg=None,
            accept="application/vnd.citationstyles.csl+json",
            max_tries=2,
            timeout_s=30,
        )
        for j, i in enumerate(todo):
            resp = resps[j]
            if resp is None or resp.status_code >= 400:
                continue
            try:
                rec = _json.loads(resp.content)
            except Exception:  # noqa: S112 - malformed JSON body skipped like R's tryCatch
                continue
            if not isinstance(rec, Mapping):
                continue
            title_val = _json_chr(rec.get("title"))
            if title_val is None or title_val == "":
                continue
            out_doi[i] = _json_chr(rec.get("DOI"))
            out_title[i] = title_val
            issued = rec.get("issued")
            dp = issued.get("date-parts") if isinstance(issued, Mapping) else None
            if isinstance(dp, list) and dp and isinstance(dp[0], list) and dp[0]:
                out_year[i] = _json_int(dp[0][0])
            out_container[i] = _json_chr(rec.get("container-title"))
            raw_type = _json_chr(rec.get("type"))
            if raw_type is not None and raw_type in _CSL_TYPES:
                conv_type: str | None = _CSL_TYPES[raw_type]
            else:
                conv_type = _bibtype_convert(raw_type) if raw_type is not None else None
            out_bib_type[i] = conv_type if conv_type in _VALID_BIB_TYPES else "misc"

            raw_authors = rec.get("author")
            if isinstance(raw_authors, list) and raw_authors:
                givs: list[str | None] = []
                fams: list[str | None] = []
                for a in raw_authors:
                    if not isinstance(a, Mapping):
                        givs.append(None)
                        fams.append(None)
                    else:
                        givs.append(_json_chr(a.get("given")))
                        fam = _json_chr(a.get("family"))
                        if fam is None:
                            fam = _json_chr(a.get("literal"))
                        if fam is None:
                            fam = _json_chr(a.get("name"))
                        fams.append(fam)
                out_authors[i] = pd.DataFrame(
                    {
                        "given": pd.array(givs, dtype="string"),
                        "family": pd.array(fams, dtype="string"),
                    }
                )

    import numpy as np

    arr = np.empty(n, dtype=object)
    for i, df_a in enumerate(out_authors):
        arr[i] = df_a
    return pd.DataFrame(
        {
            "doi": pd.array(out_doi, dtype="string"),
            "title": pd.array(out_title, dtype="string"),
            "year": pd.array(out_year, dtype="Int64"),
            "container": pd.array(out_container, dtype="string"),
            "bib_type": pd.array(out_bib_type, dtype="string"),
            "authors": pd.Series(arr, dtype=object).array,
        }
    )


def datacite_query(title: Any, n: int = 5) -> pd.DataFrame:
    """Search DataCite by title (port of ``datacite_query()``).

    Returns a DataFrame with columns ``query`` (1-based index into *title*),
    ``doi``, ``title``, ``year``, ``authors`` (``"Family, Given; ..."``),
    ``type`` (``resourceTypeGeneral``) and ``error``.
    """
    import pandas as pd
    import regex

    from metacheck import http
    from metacheck.db.doi import _json_chr, _json_int

    def empty_df() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "query": pd.Series([], dtype="Int64"),
                "doi": pd.Series([], dtype="string"),
                "title": pd.Series([], dtype="string"),
                "year": pd.Series([], dtype="Int64"),
                "authors": pd.Series([], dtype="string"),
                "type": pd.Series([], dtype="string"),
                "error": pd.Series([], dtype="boolean"),
            }
        )

    titles = as_vector(title)
    non_alnum = regex.compile(r"[^\p{L}\p{N} ]")
    words: list[list[str]] = []
    for x in titles:
        if is_missing(x):
            words.append([])
            continue
        cleaned = non_alnum.sub(" ", str(x).lower())
        words.append([w for w in cleaned.split() if len(w) >= 2])

    todo = [i for i, ws in enumerate(words) if ws]
    if not todo:
        return empty_df()

    if not _utils.online("api.datacite.org"):
        return pd.DataFrame(
            {
                "query": pd.array([i + 1 for i in todo], dtype="Int64"),
                "doi": pd.array([None] * len(todo), dtype="string"),
                "title": pd.array([None] * len(todo), dtype="string"),
                "year": pd.array([None] * len(todo), dtype="Int64"),
                "authors": pd.array([None] * len(todo), dtype="string"),
                "type": pd.array([None] * len(todo), dtype="string"),
                "error": pd.array([True] * len(todo), dtype="boolean"),
            }
        )

    urls = [
        f"https://api.datacite.org/dois?sort=relevance&page[size]={int(n)}"
        "&fields[dois]=titles,publicationYear,creators,types&query="
        + url_encode(f"titles.title:({' OR '.join(words[i])})", reserved=True)
        for i in todo
    ]
    resps = http.batch_query(urls, msg=None)

    rows: list[dict[str, Any]] = []
    for j, orig_i in enumerate(todo):
        q_idx = orig_i + 1
        resp = resps[j]
        failed = resp is None or resp.status_code >= 400
        data: Any = None
        if not failed:
            try:
                body = resp_body_json(resp)
                data = body.get("data") if isinstance(body, Mapping) else None
            except Exception:
                data = None
        if failed or not isinstance(data, list):
            rows.append(
                {
                    "query": q_idx,
                    "doi": None,
                    "title": None,
                    "year": None,
                    "authors": None,
                    "type": None,
                    "error": True,
                }
            )
            continue
        valid_hits = [d for d in data if isinstance(d, Mapping)]
        if not valid_hits:
            continue
        for d in valid_hits:
            raw_att = d.get("attributes")
            att: Mapping[str, Any] = raw_att if isinstance(raw_att, Mapping) else {}
            t_list = att.get("titles")
            t_val = (
                _json_chr(t_list[0].get("title"))
                if (isinstance(t_list, list) and t_list and isinstance(t_list[0], Mapping))
                else None
            )
            y_val = _json_int(att.get("publicationYear"))
            creators = att.get("creators")
            if isinstance(creators, list) and creators:
                c_parts: list[str] = []
                for a in creators:
                    if not isinstance(a, Mapping):
                        c_parts.append("")
                        continue
                    fam = _json_chr(a.get("familyName"), "") or ""
                    if not fam:
                        c_parts.append(_json_chr(a.get("name"), "") or "")
                        continue
                    giv = _json_chr(a.get("givenName"), "") or ""
                    c_parts.append(f"{fam}, {giv}" if giv else fam)
                auth_str = "; ".join(c_parts)
            else:
                auth_str = ""
            raw_types = att.get("types")
            types: Mapping[str, Any] = raw_types if isinstance(raw_types, Mapping) else {}
            rows.append(
                {
                    "query": q_idx,
                    "doi": _json_chr(d.get("id")),
                    "title": t_val,
                    "year": y_val,
                    "authors": auth_str,
                    "type": _json_chr(types.get("resourceTypeGeneral")),
                    "error": False,
                }
            )

    if not rows:
        return empty_df()
    return pd.DataFrame(
        {
            "query": pd.array([r["query"] for r in rows], dtype="Int64"),
            "doi": pd.array([r["doi"] for r in rows], dtype="string"),
            "title": pd.array([r["title"] for r in rows], dtype="string"),
            "year": pd.array([r["year"] for r in rows], dtype="Int64"),
            "authors": pd.array([r["authors"] for r in rows], dtype="string"),
            "type": pd.array([r["type"] for r in rows], dtype="string"),
            "error": pd.array([r["error"] for r in rows], dtype="boolean"),
        }
    )


# ---------------------------------------------------------------------------
# Bibtex types
# ---------------------------------------------------------------------------


def _bibtype_convert(type: Any) -> Any:
    """Convert Crossref/DOI types to BibTeX types (port of ``.bibtype_convert()``).

    Unknown types are returned unchanged and ``NA`` stays ``NA``.
    """
    if type is None:
        return None
    if isinstance(type, str):
        return _BIBTYPES.get(type, type)
    try:
        import pandas as pd

        if isinstance(type, pd.Series):
            return pd.Series(
                [None if is_missing(t) else _BIBTYPES.get(t, t) for t in type.tolist()],
                index=type.index,
                dtype="string",
            )
    except ImportError:  # pragma: no cover
        pass
    return [None if is_missing(t) else _BIBTYPES.get(t, t) for t in type]


# ---------------------------------------------------------------------------
# Crossref
# ---------------------------------------------------------------------------


def _date_year(parts: Any) -> tuple[bool, Any]:
    """``length(dp) & length(dp[[1]])`` and ``dp[[1]][[1]]`` for ``date-parts``."""
    n = _r_length(parts)
    inner = None if n == 0 else _first(parts)
    if n == 0:
        return False, None
    if _r_length(inner) == 0:
        return False, None
    return True, _first(inner)


def _author_records(authors: Any) -> list[dict[str, Any]]:
    """Extract author rows with ``given``, ``family``, ``ORCID`` (matching R/db-crossref.R)."""
    from metacheck.db.doi import _json_chr

    cols = ("given", "family", "ORCID")
    if not isinstance(authors, list | tuple | Mapping) or not authors:
        return []
    items = list(authors.values()) if isinstance(authors, Mapping) else list(authors)
    rows: list[dict[str, Any]] = []
    for a in items:
        if not isinstance(a, Mapping):
            rows.append({"given": None, "family": None, "ORCID": None})
        else:
            rows.append({c: _json_chr(a.get(c)) for c in cols})
    return rows


# ---------------------------------------------------------------------------
# data.frame() of parsed JSON (the naming and row-count rules of base R)
# ---------------------------------------------------------------------------

#: A data frame as ``(columns, nrow)``; columns are ``(name, value)`` pairs and
#: names may repeat (``data.frame(check.names = FALSE)`` allows it).
_Frame = tuple[list[tuple[str, Any]], int]


def _as_data_frame(x: Any) -> tuple[list[tuple[str | None, Any]], int, bool]:
    """``as.data.frame(x, optional = TRUE)`` of a parsed-JSON value.

    Returns the columns, the row count and whether the columns are named (a
    list becomes a named data frame; an atomic value one unnamed column).
    """
    if x is None:
        return [], 0, False
    if isinstance(x, Mapping):
        cols, n = _data_frame([(None if k == "" else str(k), v) for k, v in x.items()])
        return list(cols), n, True
    if isinstance(x, list | tuple):
        cols, n = _data_frame([(None, v) for v in x])
        return list(cols), n, True
    return [(None, x)], 1, False


def _data_frame(args: Sequence[tuple[str | None, Any]]) -> _Frame:
    """``data.frame(..., check.names = FALSE)`` of parsed-JSON arguments.

    Reproduces how base R names the columns of list arguments (``b.k``,
    ``b."q"``, an inner name alone for a one-column list, a deparsed value
    for an unnamed scalar) and its ``arguments imply differing number of
    rows`` error (a ``NULL`` or empty list next to a value).
    """
    cols: list[tuple[str, Any]] = []
    nrows: list[int] = []
    for argname, obj in args:
        sub, nr, named = _as_data_frame(obj)
        nrows.append(nr)
        if len(sub) > 1:
            names = [str(n) for n, _ in sub]
            if argname is not None:
                names = [f"{argname}.{n}" for n in names]
        elif len(sub) == 1:
            if named:
                names = [str(sub[0][0])]
            elif argname is None:
                names = [_deparse(obj)]
            else:
                names = [argname]
        else:
            names = []
        cols.extend(zip(names, (v for _, v in sub), strict=True))
    nr = max(nrows, default=0)
    for n in nrows:
        if n < nr and not (n > 0 and nr % n == 0):
            unique = list(dict.fromkeys(nrows))
            raise ValueError(
                "arguments imply differing number of rows: " + ", ".join(str(u) for u in unique)
            )
    return cols, nr


def _repair_unique(names: Sequence[str]) -> list[str]:
    """``vctrs::vec_as_names(repair = "unique")``, as ``dplyr::bind_rows()`` applies it."""
    from metacheck._r.regex import grepl, sub

    stripped: list[str] = sub(r"(\.\.\.[0-9]+)+$", "", list(names))
    dots = grepl(r"^(\.\.\.|\.\.[0-9]+)$", stripped)
    counts: dict[str, int] = {}
    for n in stripped:
        counts[n] = counts.get(n, 0) + 1
    return [
        f"...{i}" if dot else (f"{n}...{i}" if (n == "" or counts[n] > 1) else n)
        for i, (n, dot) in enumerate(zip(stripped, dots, strict=True), start=1)
    ]


def _frame_record(frame: _Frame) -> dict[str, Any] | None:
    """One parsed row as ``bind_rows()`` sees it (names repaired); ``None`` for 0 rows."""
    cols, nrow = frame
    if nrow == 0:
        return None
    names = [n for n, _ in cols]
    if len(set(names)) != len(names):
        names = _repair_unique(names)
    return dict(zip(names, (v for _, v in cols), strict=True))


def _frame_df(frame: _Frame) -> pd.DataFrame:
    """A parsed frame as a DataFrame (duplicate column names are kept, as in R)."""
    import pandas as pd

    cols, nrow = frame
    if nrow == 0:
        return pd.DataFrame(index=pd.RangeIndex(0))
    record = {str(i): v for i, (_, v) in enumerate(cols)}
    df = records_frame([record])
    df.columns = [n for n, _ in cols]
    return df


def _parse_item(item: Mapping[str, Any], select: Sequence[str]) -> _Frame:
    """``.crossref_parse_item()`` as a :data:`_Frame` (0 or 1 rows)."""
    item = dict(item)

    # item$title <- item$title[[1]]  (NULL removes it)
    for key in ("title", "container-title"):
        value = field(item, key)
        first = _first(value) if _r_length(value) else None
        if first is None:
            item.pop(key, None)
        else:
            item[key] = first

    ok, year = _date_year(
        field(field(field(item, "journal-issue"), "published-print"), "date-parts")
    )
    if not ok:
        ok, year = _date_year(field(field(item, "published"), "date-parts"))
    if ok:
        if year is None:
            item.pop("year", None)  # `item$year <- NULL`
        else:
            item["year"] = year
    item.pop("published", None)

    authors = _author_records(field(item, "author"))
    item.pop("author", None)

    # A JSON null leaves a field of length zero, which stopped metacheck's data.frame()
    # ("differing number of rows: 1, 0"), and a list-valued field gave deparsed column names;
    # metacheck 0.4.3.7 leaves empty fields out and joins a list into one text (U13)
    vals: list[tuple[str, Any]] = []
    for name in dict.fromkeys(select):
        if name not in item or item[name] is None or _r_length(item[name]) == 0:
            continue
        v = item[name]
        if isinstance(v, list | tuple | Mapping):
            v = "; ".join(_paste_chr(e) for e in _unlist(v))
        vals.append((name, v))
    if vals:
        cols, nrow = _data_frame(vals)
    else:
        cols, nrow = [("DOI", NA_character)], 1
    if "author" in select and authors:
        cols = [*cols, ("author", authors)]
    return cols, nrow


def _crossref_parse_item(
    item: Mapping[str, Any], select: Sequence[str] = CROSSREF_DOI_SELECT
) -> pd.DataFrame:
    """Parse a Crossref work into a one-row data frame (port of ``.crossref_parse_item()``).

    Titles and container titles are reduced to their first element, ``year``
    comes from the print issue date (else the published date), and authors
    become a table (``given``, ``family``, ``ORCID``) in an ``author`` cell.
    A field holding a list (or several values) becomes one text joined with ``"; "``;
    empty fields are left out, and when nothing is selected the row holds a missing DOI.
    """
    return _frame_df(_parse_item(item, list(select)))


def _query_parse_records(
    items: Any, min_score: float, select: Sequence[str]
) -> list[dict[str, Any]]:
    if not isinstance(items, list | tuple | Mapping) or not items:
        return [{"DOI": NA_character}]
    item_list = list(items.values()) if isinstance(items, Mapping) else list(items)
    scores: list[float | None] = []
    for it in item_list:
        if not isinstance(it, Mapping):
            scores.append(None)
            continue
        s = it.get("score")
        if isinstance(s, list | tuple):
            s = s[0] if s else None
        if s is None or isinstance(s, bool | Mapping | list | tuple):
            scores.append(None)
            continue
        try:
            scores.append(float(s))
        except (TypeError, ValueError):
            scores.append(None)

    kept = [
        it for it, sc in zip(item_list, scores, strict=True) if sc is not None and sc >= min_score
    ]
    if not kept:
        return [{"DOI": NA_character}]

    records: list[dict[str, Any]] = []
    for it in kept:
        try:
            rec = _frame_record(_parse_item(it, list(select)))
        except Exception:
            rec = None
        if rec is not None:
            records.append(rec)
    if not records:
        return [{"DOI": NA_character}]

    names: dict[str, None] = {}
    for r in records:
        for k in r:
            names.setdefault(k, None)
    cols = [c for c in dict.fromkeys(select) if c in names]
    return [{c: r.get(c) for c in cols} for r in records]


def _crossref_query_parse(items: Any, min_score: float, select: Sequence[str]) -> pd.DataFrame:
    """Parse Crossref query items into a table (port of ``.crossref_query_parse()``).

    Items scoring below *min_score* are dropped; with none left the result is
    a single row with ``DOI`` = ``NA``.
    """
    import pandas as pd

    records = _query_parse_records(items, min_score, select)
    if not records:
        return pd.DataFrame(index=pd.RangeIndex(0))
    return records_frame(records)


def _crossref_doi_one(
    doi: Any, resp: httpx.Response | None, select: Sequence[str]
) -> dict[str, Any] | None:
    """One DOI's row of ``crossref_doi()`` (``None``: a 0-row result, dropped by ``bind_rows()``)."""
    try:
        if resp is None:
            return {"DOI": doi, "error": "connection error"}
        if resp.status_code >= 400:
            return {"DOI": doi, "error": f"HTTP {resp.status_code}"}
        item = resp_body_json(resp)
        # a reply without a "status" is not a work: its message-type is the
        # error, as for any other status (D81)
        if field(item, "status") != "ok":
            err = field(field(item, "body"), "message-type")
            return {"DOI": doi, "error": "unknown" if err is None else err}
        message = field(item, "message")
        return _frame_record(_parse_item(message if isinstance(message, Mapping) else {}, select))
    except Exception as exc:  # tryCatch(error = ) catches every error
        return {"DOI": doi, "error": str(exc)}


def crossref_doi(doi: Any, select: Sequence[str] = CROSSREF_DOI_SELECT) -> pd.DataFrame:
    """Crossref info from DOIs (port of ``crossref_doi()``).

    *doi* may be a DOI, a list of DOIs, or a paper / paper list (their
    ``info$doi``). Queries ``api.crossref.org/works/<doi>`` politely
    (10 requests/s) and returns one row per DOI with the *select* fields;
    malformed DOIs get ``error = "malformed"``, failed lookups an ``error``
    message (e.g. ``"Not Found"`` or ``"HTTP 404"``).
    """
    import pandas as pd

    if _is_paperish(doi):
        values = _paper_dois(doi)
        if not values:
            return pd.DataFrame()
    else:
        values = as_vector(doi)
        if len(values) == 0:
            return pd.DataFrame()
        if all(is_missing(v) for v in values):
            return records_frame([{"DOI": None} for _ in values])

    is_default_select = select is CROSSREF_DOI_SELECT
    select = list(select)

    from metacheck import http
    from metacheck.db._cache import doi_cache_get, doi_cache_put
    from metacheck.db._resolver import (
        can_satisfy_crossref,
        candidate_to_crossref_item,
        resolver_url,
        resolver_works,
    )
    from metacheck.db.doi import doi_clean, doi_valid_format

    r_url = resolver_url()
    use_resolver = bool(
        r_url
        and (
            can_satisfy_crossref(select, allow_optional_abstract=is_default_select)
            or (
                can_satisfy_crossref(select, allow_optional_abstract=True)
                and not _utils.online("api.crossref.org")
            )
        )
    )
    if not use_resolver and not _utils.online("api.crossref.org"):
        return records_frame([{"DOI": v, "error": "offline"} for v in values])

    cleaned = doi_clean(list(values))
    valid = doi_valid_format(cleaned)
    valid_idx = [i for i, ok in enumerate(valid) if ok]

    results: list[dict[str, Any] | None] = [{"DOI": v, "error": "malformed"} for v in values]
    if valid_idx:
        email = default_email()
        api_select = _crossref_api_select(select)
        unique_dois = list(dict.fromkeys(str(cleaned[i]) for i in valid_idx))
        found_items: dict[str, dict[str, Any]] = {}
        todo: list[str] = []
        for d in unique_dois:
            cached = doi_cache_get("crossref", d.lower(), required_fields=api_select)
            if cached is not None:
                found_items[d.lower()] = cached
            else:
                todo.append(d)

        if use_resolver and todo:
            resolved = resolver_works(todo, sources="crossref", base_url=r_url)
            still_todo: list[str] = []
            for d in todo:
                cand = resolved.get(d.lower())
                if cand is not None:
                    rec = candidate_to_crossref_item(cand)
                    found_items[d.lower()] = rec
                    cached_fields = [f for f in select if f != "abstract" or "abstract" in rec]
                    doi_cache_put("crossref", d.lower(), rec, fields=cached_fields)
                else:
                    still_todo.append(d)
            todo = still_todo

        if todo and use_resolver and not _utils.online("api.crossref.org"):
            for i in valid_idx:
                key = str(cleaned[i]).lower()
                item = found_items.get(key)
                if item is not None:
                    try:
                        results[i] = _frame_record(_parse_item(item, select))
                    except Exception as exc:
                        results[i] = {"DOI": values[i], "error": str(exc)}
                else:
                    results[i] = {"DOI": values[i], "error": "offline"}
            for i, v in enumerate(values):
                if is_missing(v):
                    results[i] = {"DOI": NA_character}
            return records_frame([r for r in results if r is not None])

        # 5 or more DOIs are asked for together, up to 40 in one request and
        # at most 1800 bytes (/works?filter=doi:a,doi:b), unless "score" is
        # requested (Crossref returns 0 on the list route vs 1 on single-DOI).
        all_conn_failed = False

        if len(todo) >= _CROSSREF_BATCH_MIN and "score" not in select:
            sel_qs = f"&select={','.join(api_select)}" if api_select is not None else ""
            enc_tokens = [f"doi:{url_encode(d, reserved=True)}" for d in todo]
            prefix = f"https://api.crossref.org/works?filter=&rows={_CROSSREF_BATCH_MAX}&mailto={email}{sel_qs}"
            chunk_ids = _chunk_by_length(
                enc_tokens, _CROSSREF_BATCH_MAX, _CROSSREF_URL_MAX - len(prefix.encode("utf-8"))
            )
            grouped: dict[int, list[str]] = {}
            for cid, tok in zip(chunk_ids, enc_tokens, strict=True):
                grouped.setdefault(cid, []).append(tok)
            batch_urls = [
                f"https://api.crossref.org/works?filter={','.join(ch)}&rows={len(ch)}&mailto={email}{sel_qs}"
                for ch in grouped.values()
            ]
            batch_resps = http.batch_query(
                batch_urls,
                msg="Querying CrossRef by DOI",
                throttle_capacity=3,
                throttle_fill_time_s=1,
            )
            all_conn_failed = all(r is None for r in batch_resps)
            for resp in batch_resps:
                if resp is None or resp.status_code >= 400:
                    continue
                try:
                    body = resp_body_json(resp)
                except Exception:  # noqa: S112 - malformed batch JSON falls back per-DOI
                    continue
                if field(body, "status") != "ok":
                    continue
                items = field(field(body, "message"), "items")
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    item_doi = field(item, "DOI")
                    if isinstance(item_doi, str) and item_doi:
                        rec = dict(item)
                        found_items[item_doi.lower()] = rec
                        doi_cache_put("crossref", item_doi.lower(), rec, fields=api_select)

        fallback_dois = [] if all_conn_failed else [d for d in todo if d.lower() not in found_items]
        fallback_by_lower: dict[str, Any] = {}
        if fallback_dois:
            urls = [
                f"https://api.crossref.org/works/{url_encode(d, reserved=True)}?mailto={email}"
                for d in fallback_dois
            ]
            # api.crossref.org single-record lookup: polite pool allows 10 req/s. The
            # production host, as crossref_query() uses and online() checks: the
            # experimental api.labs.crossref.org mirror metacheck queried has no
            # service guarantee (D88, metacheck #446)
            resps = _batch_unique(
                urls,
                msg="Querying CrossRef by DOI",
                throttle_capacity=10,
                throttle_fill_time_s=1,
            )
            for d, resp in zip(fallback_dois, resps, strict=True):
                fallback_by_lower[d.lower()] = resp
                if resp is not None and resp.status_code < 400:
                    try:
                        body = resp_body_json(resp)
                    except Exception:
                        body = None
                    if field(body, "status") == "ok":
                        msg_obj = field(body, "message")
                        if isinstance(msg_obj, Mapping):
                            doi_cache_put("crossref", d.lower(), dict(msg_obj), fields=None)

        for i in valid_idx:
            key = str(cleaned[i]).lower()
            item = found_items.get(key)
            if item is not None:
                try:
                    results[i] = _frame_record(_parse_item(item, select))
                except Exception as exc:
                    results[i] = {"DOI": values[i], "error": str(exc)}
            elif all_conn_failed and key not in fallback_by_lower:
                results[i] = {"DOI": values[i], "error": "connection error"}
            else:
                results[i] = _crossref_doi_one(values[i], fallback_by_lower.get(key), select)
    for i, v in enumerate(values):
        if is_missing(v):
            results[i] = {"DOI": NA_character}
    return records_frame([r for r in results if r is not None])


def _is_cell_list(v: Any) -> bool:
    return isinstance(v, list | tuple)


def _ref_text(row: Mapping[str, Any]) -> str:
    """The ``ref`` text crossref_query() records for a data-frame reference.

    Its non-blank fields joined with ``"; "`` (a list cell's values with
    ``", "``). metacheck joined them with a literal backslash-n and deparsed
    list cells (``list(c("A", "B"))``; U13).
    """
    parts = []
    for v in row.values():
        if _is_cell_list(v):
            vals = [_paste_chr(e) for e in v if not is_missing(e) and e != ""]
            if vals:
                parts.append(", ".join(vals))
        elif not (is_missing(v) or v == ""):
            parts.append(_paste_chr(v))
    return "; ".join(parts)


def _unlist(v: Any) -> list[Any]:
    """The leaves of a parsed-JSON value, in order (``unlist()``), with booleans as numbers
    when no leaf is text and some are numbers."""
    leaves: list[Any] = []

    def walk(x: Any) -> None:
        if x is None:
            return
        if isinstance(x, Mapping):
            for e in x.values():
                walk(e)
        elif isinstance(x, list | tuple):
            for e in x:
                walk(e)
        elif isinstance(x, int) and not isinstance(x, bool) and abs(x) > 2147483647:
            leaves.append(float(x))  # a JSON number beyond R's integer range is a double
        else:
            leaves.append(x)

    walk(v)
    if (
        any(isinstance(e, bool) for e in leaves)
        and any(isinstance(e, int | float) and not isinstance(e, bool) for e in leaves)
        and not any(isinstance(e, str) for e in leaves)
    ):
        leaves = [int(e) if isinstance(e, bool) else e for e in leaves]
    return leaves


def _paste_chr(v: Any) -> str:
    """``paste()`` of one value: ``as.character()``, with ``NA`` as ``"NA"``."""
    s = None if is_missing(v) else as_character(v)
    return "NA" if s is None else s


def _query_url(ref: Any, rows: int, email: str) -> str:
    base = f"https://api.crossref.org/works?mailto={email}&rows={int(rows):d}&sort=score"
    if isinstance(ref, Mapping):
        title = _encode_query(ref.get("title"))
        author = _encode_query(ref.get("author"))
        container = _encode_query(ref.get("container"))
        url = base
        if _nzchar(title):
            url = f"{url}&query.title={title}"
        if _nzchar(author):
            url = f"{url}&query.author={author}"
        if _nzchar(container):
            url = f"{url}&query.container-title={container}"
        return url
    return f"{base}&query.bibliographic={_encode_query(ref)}"


def crossref_query(
    ref: Any,
    min_score: float = 50,
    rows: int = 1,
    select: Sequence[str] = CROSSREF_QUERY_SELECT,
) -> pd.DataFrame:
    """Look up references in Crossref (port of ``crossref_query()``).

    *ref* can be a text reference (or a list of them), a data frame of
    references with ``title``, ``authors``/``author`` and
    ``container``/``journal``/``booktitle`` columns (the structured
    ``query.title`` / ``query.author`` / ``query.container-title`` search is
    used), or a paper (its ``bib`` table). Matches scoring below *min_score*
    are dropped; unmatched references get ``DOI`` = ``NA``. Search queries
    are throttled to 3 requests/s (Crossref's polite pool).
    """
    import pandas as pd

    from metacheck.papers.model import Paper

    if isinstance(ref, Paper):
        ref = ref.bib
    if ref is None:
        return pd.DataFrame()

    refs: list[Any]
    if isinstance(ref, pd.DataFrame):
        if ref.shape[1] == 0:
            return pd.DataFrame()
        title = _df_column(ref, "title")
        author = _df_column(ref, "authors")
        if author is None:
            author = _df_column(ref, "author")
        container = _df_column(ref, "container")
        if container is None:
            container = _df_column(ref, "journal")
        if container is None:
            container = _df_column(ref, "booktitle")
        # a table without author or container columns is searched by what it
        # has (metacheck's data.frame(title =, author = NULL) failed; U13)
        found = {"title": title, "author": author, "container": container}
        cols: dict[str, list[Any]] = {k: v for k, v in found.items() if v is not None}
        if "title" not in cols or len(ref) == 0:
            return pd.DataFrame()
        refs = [{k: v[i] for k, v in cols.items()} for i in range(len(ref))]
    else:
        refs = as_vector(ref)
        if len(refs) == 0:
            return pd.DataFrame()

    texts = [_ref_text(r) if isinstance(r, Mapping) else r for r in refs]
    select_list = list(select)

    from metacheck.db._resolver import (
        can_satisfy_crossref,
        candidate_to_crossref_item,
        resolver_search,
        resolver_url,
        score_candidate,
    )

    r_url = resolver_url()
    use_resolver = bool(r_url and can_satisfy_crossref(select_list))
    asked = [i for i, t in enumerate(texts) if not (is_missing(t) or t == "")]
    resolver_hits: dict[int, list[dict[str, Any]]] = {}
    if use_resolver and asked:
        q_inputs = [refs[i] for i in asked]
        r_res = resolver_search(q_inputs, limit=max(5, int(rows)), base_url=r_url)
        if r_res is not None:
            for orig_i, cands in zip(asked, r_res, strict=True):
                if cands is None:
                    continue
                scored_items: list[dict[str, Any]] = []
                for cand in cands:
                    sc = score_candidate(refs[orig_i], cand)
                    scored_items.append(candidate_to_crossref_item(cand, score=sc))
                scored_items.sort(key=lambda it: float(it.get("score") or 0.0), reverse=True)
                top = [it for it in scored_items if float(it.get("score") or 0.0) >= min_score]
                if top:
                    resolver_hits[orig_i] = top[: max(1, int(rows))]

    remaining_asked = [i for i in asked if i not in resolver_hits]
    if remaining_asked and not _utils.online("api.crossref.org"):
        if not resolver_hits:
            # one row per reference; text references keep their text in `ref`, as when online
            if isinstance(ref, pd.DataFrame):
                return records_frame([{"DOI": NA_character, "error": "offline"} for _ in texts])
            return records_frame(
                [
                    {
                        "ref": None if is_missing(t) else _paste_chr(t),
                        "DOI": NA_character,
                        "error": "offline",
                    }
                    for t in texts
                ]
            )
    elif not asked and not use_resolver and not _utils.online("api.crossref.org"):
        if isinstance(ref, pd.DataFrame):
            return records_frame([{"DOI": NA_character, "error": "offline"} for _ in texts])
        return records_frame(
            [
                {
                    "ref": None if is_missing(t) else _paste_chr(t),
                    "DOI": NA_character,
                    "error": "offline",
                }
                for t in texts
            ]
        )

    email = default_email()
    # a reference without text is not searched (metacheck searched "NA")
    is_cr_online = _utils.online("api.crossref.org") if remaining_asked else False
    urls = [_query_url(refs[i], rows, email) for i in remaining_asked] if is_cr_online else []
    # api.crossref.org list/search (query.*) endpoint: polite pool allows only 3 req/s
    got = (
        _batch_unique(urls, msg="Querying CrossRef", throttle_capacity=3, throttle_fill_time_s=1)
        if urls
        else []
    )
    resps: list[Any] = [None] * len(texts)
    for i, r in zip(remaining_asked, got, strict=True):
        resps[i] = r
    skipped = set(range(len(texts))) - set(asked)

    records: list[dict[str, Any]] = []
    for k, (text, resp) in enumerate(zip(texts, resps, strict=True)):
        base = {"ref": NA_character if is_missing(text) else as_character(text)}
        if k in skipped:
            records.append({**base, "DOI": NA_character})
            continue
        if k in resolver_hits:
            parsed = _query_parse_records(resolver_hits[k], min_score, select_list)
            records.extend({**p, "ref": base["ref"]} for p in parsed)
            continue
        if not is_cr_online:
            records.append({**base, "DOI": NA_character, "error": "offline"})
            continue
        try:
            if resp is None or resp.status_code >= 400:
                records.append({**base, "DOI": NA_character, "error": "request failed"})
                continue
            j = resp_body_json(resp)
            status = field(j, "status")
            if status is None or isinstance(status, list | Mapping):
                raise ValueError("argument is of length zero")
            if status != "ok":
                msg = field(field(j, "body"), "message")
                records.append(
                    {**base, "DOI": NA_character, "error": "unknown" if msg is None else msg}
                )
                continue
            parsed = _query_parse_records(
                field(field(j, "message"), "items"), min_score, select_list
            )
            if not parsed:  # `x$ref <- r$ref` on a 0-row table
                raise ValueError("replacement has 1 row, data has 0")
            records.extend({**p, "ref": base["ref"]} for p in parsed)
        except Exception as exc:  # tryCatch(error = ) catches every error
            records.append({**base, "DOI": NA_character, "error": str(exc)})
    return records_frame(records)


# ---------------------------------------------------------------------------
# add_bib_match
# ---------------------------------------------------------------------------


def _separate_page(page: Any) -> tuple[Any, Any]:
    """``tidyr::separate(page, c("first_page", "last_page"), sep = "-", extra = "merge")``."""
    if page is None or is_missing(page):
        return None, None
    s = as_character(page) or ""
    first, sep, rest = s.partition("-")
    return first, (rest if sep else None)


def add_bib_match(paper: Any, min_score: float = 50) -> Any:
    """Add a ``bib_match`` table from Crossref (port of ``add_bib_match()``).

    References with a valid DOI are looked up with :func:`crossref_doi`, the
    others with :func:`crossref_query`; unmatched references are left out.
    Returns a new paper / paper list with the ``bib_match`` table (the input
    is not modified).
    """
    import pandas as pd

    from metacheck.db.doi import doi_clean, doi_valid_format
    from metacheck.log import logger
    from metacheck.papers.model import Paper, PaperList, is_paper_list
    from metacheck.papers.tables import paper_table

    bib = paper_table(paper, "bib")
    if len(bib) == 0:
        return paper

    def col(name: str) -> list[Any]:
        if name not in bib.columns:
            return [None] * len(bib)
        return [
            None if (not isinstance(v, list | tuple) and is_missing(v)) else v
            for v in bib[name].tolist()
        ]

    dois = col("doi")
    has_doi = [v is True for v in doi_valid_format(doi_clean(dois))]
    paper_ids = col("paper_id")
    bib_ids = col("bib_id")

    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    from metacheck import http

    need_doi = any(has_doi)
    need_query = not all(has_doi)
    doi_vals = [d for d, h in zip(dois, has_doi, strict=True) if h] if need_doi else []
    no_mask = [not h for h in has_doi] if need_query else []

    def _run_doi() -> pd.DataFrame:
        from metacheck.db._resolver import resolver_url

        if resolver_url():
            # add_bib_match() never uses abstract; omitting it lets bibr-resolver serve 100% of DOI hits.
            doi_select = tuple(f for f in CROSSREF_DOI_SELECT if f != "abstract")
            cr_doi = crossref_doi(doi_vals, select=doi_select).copy()
        else:
            cr_doi = crossref_doi(doi_vals).copy()
        cr_doi["paper_id"] = [p for p, h in zip(paper_ids, has_doi, strict=True) if h]
        cr_doi["bib_id"] = [b for b, h in zip(bib_ids, has_doi, strict=True) if h]
        return cr_doi

    def _run_query() -> pd.DataFrame:
        cr_no = crossref_query(bib.loc[no_mask].reset_index(drop=True), min_score=min_score, rows=1)
        cr_no = cr_no.drop(columns=["ref"], errors="ignore").copy()
        cr_no["paper_id"] = [p for p, n in zip(paper_ids, no_mask, strict=True) if n]
        cr_no["bib_id"] = [b for b, n in zip(bib_ids, no_mask, strict=True) if n]
        return cr_no

    parts: list[pd.DataFrame] = []
    with http._request_session():
        if need_doi and need_query:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_doi = pool.submit(copy_context().run, _run_doi)
                f_qry = pool.submit(copy_context().run, _run_query)
                parts.append(f_doi.result())
                parts.append(f_qry.result())
        elif need_doi:
            parts.append(_run_doi())
        elif need_query:
            parts.append(_run_query())

    from metacheck._r.frames import bind_rows

    cr_data = bind_rows(parts)
    n = len(cr_data)

    def get(name: str) -> list[Any]:
        if name not in cr_data.columns:
            return [None] * n
        return [
            None if (not isinstance(v, list | tuple) and is_missing(v)) else v
            for v in cr_data[name].tolist()
        ]

    if "error" in cr_data.columns:
        errors = get("error")
        from metacheck._r.regex import grepl

        net_err_vec = [(e is not None) and (not str(e).startswith("HTTP 404")) for e in errors]
        no_answer = [
            ne and bool(x)
            for ne, x in zip(
                net_err_vec,
                grepl(
                    "offline|connection|timeout|failed|http (429|5)",
                    [None if e is None else str(e).lower() for e in errors],
                ),
                strict=True,
            )
        ]
        n_net = sum(net_err_vec)
        if n_net > 0:
            msg = (
                f"{n_net} of {n} reference lookups did not complete (no connection, or no "
                "usable answer from Crossref); the bib_match table may be incomplete. Run "
                "add_bib_match(paper, replace = FALSE) with a stable connection to look them "
                "up again."
            )
            import warnings

            warnings.warn(msg, stacklevel=2)
            logger("add_bib_match", {"network_errors": n_net, "total": n, "msg": msg})
    else:
        net_err_vec = [False] * n
        no_answer = [False] * n

    if "page" in cr_data.columns:
        pages = [_separate_page(p) for p in get("page")]
        first_page = [p[0] for p in pages]
        last_page = [p[1] for p in pages]
    else:
        first_page = get("first_page")
        last_page = get("last_page")

    authors: list[list[dict[str, Any]]] = []
    for a in get("author"):
        if not a:
            authors.append([])
            continue
        recs = list(a) if isinstance(a, list | tuple) else a.to_dict("records")
        authors.append([{"given": r.get("given"), "family": r.get("family")} for r in recs])

    from metacheck._dtypes import FLOAT64 as _FLOAT64_DTYPE
    from metacheck._dtypes import INT64 as _INT64_DTYPE
    from metacheck._dtypes import STRING as _STRING_DTYPE

    types = get("type")
    years = get("year")
    scores = get("score")
    bib_match = pd.DataFrame(
        {
            "paper_id": pd.array(get("paper_id"), dtype=_STRING_DTYPE),
            "bib_id": pd.array(get("bib_id"), dtype=_INT64_DTYPE),
            "service": pd.array(["crossref"] * n, dtype=_STRING_DTYPE),
            "service_id": pd.array([None] * n, dtype=_STRING_DTYPE),
            "score": pd.array(
                [float("nan") if s is None else float(s) for s in scores], dtype=_FLOAT64_DTYPE
            ),
            "bib_type": pd.array(_bibtype_convert(types), dtype=_STRING_DTYPE),
            "doi": pd.array(_str_list(get("DOI")), dtype=_STRING_DTYPE),
            "title": pd.array(_str_list(get("title")), dtype=_STRING_DTYPE),
            "authors": pd.Series(authors, dtype=object).array,
            "editors": pd.Series([[] for _ in range(n)], dtype=object).array,
            "publisher": pd.array(_str_list(get("publisher")), dtype=_STRING_DTYPE),
            "year": pd.array([None if y is None else int(y) for y in years], dtype=_INT64_DTYPE),
            "date": pd.array([None] * n, dtype=_STRING_DTYPE),
            "container": pd.array(_str_list(get("container-title")), dtype=_STRING_DTYPE),
            "volume": pd.array(_str_list(get("volume")), dtype=_STRING_DTYPE),
            "issue": pd.array(_str_list(get("issue")), dtype=_STRING_DTYPE),
            "first_page": pd.array(_str_list(first_page), dtype=_STRING_DTYPE),
            "last_page": pd.array(_str_list(last_page), dtype=_STRING_DTYPE),
            "edition": pd.array([None] * n, dtype=_STRING_DTYPE),
            "version": pd.array([None] * n, dtype=_STRING_DTYPE),
            "url": pd.array(_str_list(get("URL")), dtype=_STRING_DTYPE),
        },
        index=pd.RangeIndex(n),
    )

    # remove unfound, arrange(paper_id, bib_id)
    table = bib_match[bib_match["title"].notna()]
    table = table.sort_values(
        ["paper_id", "bib_id"], kind="stable", na_position="last"
    ).reset_index(drop=True)

    cr_pids = get("paper_id")
    cr_bids = get("bib_id")

    def _add_to_paper(p: Paper) -> Paper:
        pi = [i for i, p_i in enumerate(cr_pids) if p_i == p.paper_id]
        looked_up = bool(pi) and not all(no_answer[i] for i in pi)
        failed = {cr_bids[i] for i in pi if net_err_vec[i]}
        old = p.bib_match if isinstance(p.bib_match, pd.DataFrame) else None
        q = p.copy(deep=False)
        if (
            old is not None
            and pi
            and all(net_err_vec[i] for i in pi)
            and (len(old) > 0 or not looked_up)
        ):
            kept_df = old.copy()
            if failed:
                kept_df.attrs["failed_bib_ids"] = sorted(failed)
            q.bib_match = kept_df
            return q

        sub = (
            table[table["paper_id"] == p.paper_id].drop(columns=["paper_id"]).reset_index(drop=True)
        )
        doi_ids = [
            b
            for p_i, b, h in zip(paper_ids, bib_ids, has_doi, strict=True)
            if p_i == p.paper_id and h
        ]
        if old is not None and len(old) > 0 and "bib_id" in old.columns:
            new_bids = set(sub["bib_id"].tolist()) if len(sub) > 0 else set()
            kept_mask = [(b in failed) and (b not in new_bids) for b in old["bib_id"].tolist()]
            if any(kept_mask):
                kept_rows = old.loc[kept_mask].copy()
                sub = bind_rows([kept_rows, sub])
                sub = sub.sort_values("bib_id", kind="stable", na_position="last").reset_index(
                    drop=True
                )
        if looked_up:
            sub.attrs["looked_up"] = True
            sub.attrs["doi_bib_ids"] = doi_ids
        # the references whose lookup failed, also when no lookup of the paper worked (#541)
        if failed:
            sub.attrs["failed_bib_ids"] = sorted(failed)
        q.bib_match = sub
        return q

    if isinstance(paper, Paper):
        return _add_to_paper(paper)
    if is_paper_list(paper):
        papers = paper.values() if isinstance(paper, Mapping) else paper
        return PaperList([_add_to_paper(p) for p in papers])
    return paper


def _str_list(values: Sequence[Any]) -> list[str | None]:
    return [None if v is None else (v if isinstance(v, str) else as_character(v)) for v in values]


# ---------------------------------------------------------------------------
# OpenAlex
# ---------------------------------------------------------------------------


def _openalex_add_abstract(info: Any) -> Any:
    """Add ``abstract`` from ``abstract_inverted_index`` (port of ``.openalex_add_abstract()``)."""
    aii = field(info, "abstract_inverted_index")
    # an empty index ({}) has no words to put in order: no abstract is added (metacheck
    # 3cd8c202, U14)
    if aii is None or (isinstance(aii, Mapping | list | tuple) and len(aii) == 0):
        return info
    values = list(aii.values()) if isinstance(aii, Mapping) else aii
    if not isinstance(values, list):
        values = [values]
    # words <- rep(names(aii), sapply(aii, length)); order <- unname(unlist(aii))
    words = (
        [str(w) for w, pos in aii.items() for _ in range(_r_length(pos))]
        if isinstance(aii, Mapping)
        else []
    )
    positions = unlist(values)
    if not positions:
        # an index of empty position lists: an empty abstract
        out = dict(info)
        out["abstract"] = ""
        return out
    idx = sorted(range(len(positions)), key=lambda i: positions[i])  # order(): stable
    # words[order(order)]: NULL words stay NULL, an index past the end is NA
    picked = [words[i] if i < len(words) else "NA" for i in idx] if words else []
    out = dict(info)
    out["abstract"] = " ".join(picked)
    return out


def openalex_doi(doi: Any, select: Sequence[str] | None = None) -> Any:
    """OpenAlex info from DOIs (port of ``openalex_doi()``).

    Returns a list with one entry (the OpenAlex work record, with an
    ``abstract`` rebuilt from the inverted index) per DOI; missing DOIs give
    ``{"DOI": NA}``, malformed ones ``{"DOI": doi, "error": "malformed"}`` and
    DOIs OpenAlex does not know ``{"DOI": doi, "error": "not found"}``. With
    *select*, a work record keeps only those fields.

    Differs from metacheck (U12, U13): there one unknown DOI (an HTTP error)
    made the call return only that DOI's error, and *select* was ignored.
    """

    if _is_paperish(doi):
        values = _paper_dois(doi)
        if not values:
            return []
    else:
        values = as_vector(doi)
        if len(values) == 0:
            return []
        if all(is_missing(v) for v in values):
            return {"DOI": values if len(values) != 1 else values[0]}

    from metacheck import http
    from metacheck.db._cache import doi_cache_get, doi_cache_put
    from metacheck.db._resolver import (
        can_satisfy_openalex,
        candidate_to_openalex_work,
        resolver_url,
        resolver_works,
    )
    from metacheck.db.doi import doi_clean, doi_valid_format

    keep = None if select is None else list(as_vector(select))
    r_url = resolver_url()
    use_resolver = bool(
        r_url and (can_satisfy_openalex(keep) or not _utils.online("api.openalex.org"))
    )
    if not use_resolver and not _utils.online("api.openalex.org"):
        return {"DOI": values if len(values) != 1 else values[0], "error": "offline"}

    cleaned = doi_clean(list(values))
    fmt = doi_valid_format(cleaned)
    valid = [not is_missing(v) and ok for v, ok in zip(values, fmt, strict=True)]
    valid_idx = [i for i, ok in enumerate(valid) if ok]

    oa: list[Any] = [None] * len(values)
    for i, v in enumerate(values):
        if is_missing(v):
            oa[i] = {"DOI": None}
        elif not valid[i]:
            oa[i] = {"DOI": v, "error": "malformed"}

    if valid_idx:
        email = default_email()
        unique_dois = list(dict.fromkeys(str(cleaned[i]) for i in valid_idx))
        found_works: dict[str, dict[str, Any]] = {}
        todo: list[str] = []
        for d in unique_dois:
            cached = doi_cache_get("openalex", d.lower())
            if cached is not None:
                found_works[d.lower()] = cached
            else:
                todo.append(d)

        if use_resolver and todo:
            resolved = resolver_works(todo, sources="openalex,crossref", base_url=r_url)
            still_todo: list[str] = []
            for d in todo:
                cand = resolved.get(d.lower())
                if cand is not None:
                    found_works[d.lower()] = candidate_to_openalex_work(cand)
                else:
                    still_todo.append(d)
            todo = still_todo

        if todo and use_resolver and not _utils.online("api.openalex.org"):
            for i in valid_idx:
                key = str(cleaned[i]).lower()
                work = found_works.get(key)
                if work is not None:
                    oa[i] = work if keep is None else {k: work[k] for k in keep if k in work}
                else:
                    oa[i] = {"DOI": values[i], "error": "offline"}
            return oa

        # OpenAlex officially supports up to 50 pipe-delimited DOIs per filter request
        # (1 credit / $0.0001 per batched call vs 0 credits for single-DOI lookups).
        # If a batched call fails with 429 (e.g. a keyless user whose daily budget is
        # spent), fall through to free single-DOI lookups instead of marking limit_err.
        batchable = [d for d in todo if _is_batchable_doi(d, "|,?&#%")]
        non_batchable = [d for d in todo if not _is_batchable_doi(d, "|,?&#%")]
        all_conn_failed = False

        if len(batchable) >= _MULTI_DOI_MIN:
            base_len = len(f"https://api.openalex.org/works?filter=doi:&per-page=50&mailto={email}")
            chunks = _chunk_items(
                batchable,
                max_items=50,
                base_len=base_len,
                token_fn=lambda d: f"https://doi.org/{d}",
            )
            batch_urls = [
                "https://api.openalex.org/works?filter=doi:"
                + "|".join(f"https://doi.org/{d}" for d in chunk)
                + f"&per-page={len(chunk)}&mailto={email}"
                for chunk in chunks
            ]

            def _openalex_batch_req(spec: dict[str, Any]) -> dict[str, Any]:
                # Do not retry or record a host-wide reset on a 429 from the paid
                # list endpoint (which may reflect an exhausted daily search budget):
                # fall through immediately to free (0-credit) single-DOI lookups.
                spec = _openalex_headers(spec)
                spec["is_transient"] = lambda r: r.status_code in (500, 502, 503, 504)
                return spec

            batch_resps = http.batch_query(
                batch_urls,
                msg="Querying OpenAlex by DOI",
                req_func=_openalex_batch_req,
                throttle_capacity=10,
                throttle_fill_time_s=1,
            )
            all_conn_failed = all(r is None for r in batch_resps)
            for resp in batch_resps:
                if resp is None or resp.status_code >= 400:
                    continue
                try:
                    body = resp_body_json(resp)
                except Exception:  # noqa: S112 - malformed batch JSON falls back per-DOI
                    continue
                results_list = field(body, "results")
                if not isinstance(results_list, list):
                    continue
                for raw_work in results_list:
                    if not isinstance(raw_work, Mapping):
                        continue
                    wdoi = field(raw_work, "doi")
                    cdoi = doi_clean(str(wdoi)) if isinstance(wdoi, str) and wdoi else None
                    if isinstance(cdoi, str) and cdoi:
                        work = _openalex_add_abstract(raw_work)
                        if isinstance(work, Mapping):
                            rec = dict(work)
                            found_works[cdoi.lower()] = rec
                            doi_cache_put("openalex", cdoi.lower(), rec)

        fallback_dois = (
            non_batchable if all_conn_failed else [d for d in todo if d.lower() not in found_works]
        )
        fallback_by_lower: dict[str, Any] = {}
        if fallback_dois:
            urls = [
                "https://api.openalex.org/works/https://doi.org/"
                f"{url_encode(d, reserved=True)}?mailto={email}"
                for d in fallback_dois
            ]
            resps = _batch_unique(
                urls,
                msg="Querying OpenAlex by DOI",
                req_func=_openalex_headers,
                throttle_capacity=10,
                throttle_fill_time_s=1,
            )
            for d, resp in zip(fallback_dois, resps, strict=True):
                fallback_by_lower[d.lower()] = resp

        for i in valid_idx:
            key = str(cleaned[i]).lower()
            work = found_works.get(key)
            if work is not None:
                oa[i] = work if keep is None else {k: work[k] for k in keep if k in work}
                continue
            resp = fallback_by_lower.get(key)
            failed = resp is None or resp.status_code >= 400
            reason = http.unread_reason(resp) if failed else "parse_error"
            value: Any = {
                "DOI": values[i],
                "error": "not found" if reason == "unfound" else reason,
            }
            limit = _openalex_limit(resp) if failed else None
            if limit is not None:
                value = {"DOI": values[i], "error": limit}
            elif resp is not None and resp.status_code < 400:
                try:
                    parsed = _openalex_add_abstract(resp_body_json(resp))
                except Exception:  # not JSON
                    parsed = None
                if isinstance(parsed, Mapping):
                    rec = dict(parsed)
                    doi_cache_put("openalex", key, rec)
                    value = rec if keep is None else {k: rec[k] for k in keep if k in rec}
            oa[i] = value
    return oa


def _unlist_named(x: Mapping[str, Any]) -> dict[str, str | None]:
    """``unlist(x)`` of a named list as ``{name: value}``, values coerced like R."""
    leaves: list[tuple[str, Any]] = []

    def walk(name: str, v: Any) -> None:
        if v is None:
            return
        if isinstance(v, Mapping):
            for k, sub in v.items():
                walk(f"{name}.{k}" if name else str(k), sub)
        elif isinstance(v, list | tuple):
            flat = [e for e in v if e is not None]
            if len(flat) == 1 and not isinstance(flat[0], list | tuple | Mapping):
                walk(name, flat[0])
            else:
                for idx, e in enumerate(flat, start=1):
                    walk(name if isinstance(e, Mapping) else f"{name}{idx}", e)
        else:
            leaves.append((name, v))

    for k, v in x.items():
        walk(str(k), v)
    out: dict[str, str | None] = {}
    for name, v in leaves:
        out.setdefault(name, as_character(v))
    return out


def _openalex_headers(req: dict[str, Any]) -> dict[str, Any]:
    """Port of R/db-crossref.R::.openalex_headers(): add the OpenAlex key (see
    :func:`metacheck.archives.api_keys.openalex_key`) to a request, when one is set and
    OpenAlex has not refused it."""
    from metacheck.archives.api_keys import key_use

    spec = dict(req)
    try:
        key = key_use("openalex", check=_openalex_key_check)
    except Exception:
        key = ""
    if key:
        spec["headers"] = {**(spec.get("headers") or {}), "Authorization": f"Bearer {key}"}
    return spec


def _openalex_key_check(key: str) -> bool | None:
    """A key OpenAlex refuses answers 401 even for a single work; a lookup by ID costs
    nothing from the budget."""
    from metacheck.archives.api_keys import key_check_request

    return key_check_request(
        "https://api.openalex.org/works/W2741809807?select=id", {"Authorization": f"Bearer {key}"}
    )


def _openalex_limit(resp: Any) -> str | None:
    """The message for a response refused because OpenAlex's budget or speed limit was
    reached (recorded, see ``key_limit_reached``), or ``None`` for any other response.
    The daily budget starts again at midnight UTC."""
    import datetime as dt

    from metacheck._values import as_int
    from metacheck.archives.api_keys import key_limit_reached

    if resp is None or getattr(resp, "status_code", None) != 429:
        return None
    wait = as_int(resp.headers.get("retry-after"))
    now = dt.datetime.now(dt.UTC)
    if wait is not None:
        until = now + dt.timedelta(seconds=wait)
    else:
        until = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(0), dt.UTC)
    return key_limit_reached("openalex", until)


def _openalex_request(url: str) -> Any:
    from metacheck import http

    # a plain req_perform(): no retry policy
    spec = _openalex_headers({"headers": {"Accept": "application/json"}})
    resp = http.request("GET", url, headers=spec["headers"], max_tries=1)
    if resp is None:
        return "offline"
    limit = _openalex_limit(resp)
    if limit is not None:
        _utils.message(limit)
        return "limit"
    try:
        return resp_body_json(resp)
    except Exception:  # tryCatch(error = ) catches every error
        return "error"


def openalex_query(
    title: str, source: Any = None, authors: Any = None, strict: bool = True
) -> pd.DataFrame | None:
    """Look up a reference in OpenAlex by title (port of ``openalex_query()``).

    Returns the single work whose title (and *source*, the journal or book)
    match exactly, as a one-row data frame; ``None`` when nothing matches or
    the match is ambiguous and *strict* is true (with ``strict=False`` the
    best candidate is returned instead). Titles with a colon are retried
    with the part before the colon when the full title finds nothing.
    """
    import pandas as pd

    del authors  # TODO upstream: fuzzy match authors
    from metacheck.db._resolver import (
        candidate_to_openalex_work,
        resolver_search,
        resolver_url,
        score_candidate,
    )

    results: Any = None
    r_url = resolver_url()
    if r_url:
        r_res = resolver_search(
            [{"title": title}], limit=10, sources="openalex,crossref", base_url=r_url
        )
        if r_res is not None and r_res[0]:
            results = [
                candidate_to_openalex_work(cand, score=score_candidate(title, cand))
                for cand in r_res[0]
            ]

    if results is None:
        fields = ",".join(
            [
                "id",
                "doi",
                "relevance_score",
                "display_name",
                "publication_year",
                "primary_location",
                "authorships",
                "type",
                "biblio",
            ]
        )
        url = (
            "https://api.openalex.org/works?filter=title.search:"
            + url_encode(title.replace(",", ""))
            + "&mailto="
            + default_email()
            + "&select="
            + fields
        )
        j = _openalex_request(url)
        if isinstance(j, str):
            return None

        results = field(j, "results")
    if results is None or len(results) == 0:
        if ":" in title:
            maintitle = title.split(":", 1)[0]
            return openalex_query(maintitle, source, None, strict)
        return None

    rows: list[dict[str, str | None]] = []
    for res in results:
        res = dict(res)
        display = field(field(field(res, "primary_location"), "source"), "display_name")
        if display is not None:
            res["source"] = display
        res.pop("primary_location", None)
        authorships = field(res, "authorships")
        names = [field(a, "raw_author_name") for a in (authorships or [])]
        if all(isinstance(nm, str | int | float | bool) for nm in names):
            res["authors"] = "; ".join(as_character(nm) or "NA" for nm in names)
        else:  # sapply() gave a list: paste() deparses NULLs as "NULL"
            res["authors"] = "; ".join(
                "NULL" if nm is None else (as_character(nm) or "NA") for nm in names
            )
        res.pop("authorships", None)
        rows.append(_unlist_named(res))

    info = records_frame(rows)
    if "relevance_score" in info.columns:
        # highest relevance first, as numbers (metacheck sorted the character
        # column unlist() made, so "9.5" came before "10.2"; U13); NA last
        from metacheck._values import as_float

        scores: list[Any] = [
            as_float(v) if isinstance(v, str) else v for v in info["relevance_score"]
        ]
        present = [i for i in range(len(info)) if not is_missing(scores[i])]
        missing = [i for i in range(len(info)) if is_missing(scores[i])]
        present = sorted(present, key=lambda i: -float(scores[i]))
        info = info.iloc[present + missing].reset_index(drop=True)

    for rq in ("display_name", "source"):
        if rq not in info.columns:
            info[rq] = pd.array([""] * len(info), dtype="string")

    def lower(values: Sequence[Any]) -> list[str | None]:
        return [None if is_missing(v) else str(v).lower() for v in values]

    t = title.lower()
    s = None if source is None or is_missing(source) else str(source).lower()
    title_match = [None if v is None else v == t for v in lower(info["display_name"].tolist())]
    source_match = [
        None if (v is None or s is None) else v == s for v in lower(info["source"].tolist())
    ]
    info["title_match"] = pd.array(title_match, dtype="boolean")
    info["source_match"] = pd.array(source_match, dtype="boolean")

    both = [bool(a) and bool(b) for a, b in zip(title_match, source_match, strict=True)]
    matches = info[both].reset_index(drop=True)
    if len(matches) == 1:
        return matches
    if len(matches) > 1:
        return None if strict else matches.iloc[:1]

    only_title = [a is True for a in title_match]
    matches = info[only_title].reset_index(drop=True)
    if len(matches) >= 1:
        return None if strict else matches.iloc[:1]
    return None if strict else info.iloc[:1]
