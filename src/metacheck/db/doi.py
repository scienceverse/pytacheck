"""DOI utilities (port of ``R/doi.R``)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from metacheck._r.base import as_character, trimws
from metacheck._r.regex import compile_r
from metacheck._values import is_missing
from metacheck.db._utils import (
    NA_character,
    NA_real,
    as_vector,
    paste_unlist,
    records_frame,
    resp_body_json,
    unlist,
    url_encode,
)

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["doi_clean", "doi_lookup", "doi_resolves", "doi_valid_format"]

# glibc iswspace(): Unicode whitespace excluding NBSP (U+00A0, U+2007, U+202F) and U+0085
_TRE_SPACE = "\t\n\v\f\r \u1680\u2000-\u2006\u2008-\u200a\u2028\u2029\u205f\u3000"
_TRE_SPACE_RE = re.compile(f"[{_TRE_SPACE}]+")
_PREFIX_URL_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.IGNORECASE)
_PREFIX_DOI_RE = re.compile(rf"^doi[{_TRE_SPACE}]*:[{_TRE_SPACE}]*", re.IGNORECASE)
_EMBEDDED_DOI_RE = re.compile(r"^.*?(10\.[0-9]{3,}.*)$")
_HASH_FRAG_RE = re.compile(r"(?<!;2-)#.*$")
_TRAIL_FULL_RE = re.compile(r"/full$")
_TRAIL_PUNCT_RE = re.compile(r"[.,;:]+$")

_ENT_LT_RE = re.compile(r"&lt;", re.IGNORECASE)
_ENT_GT_RE = re.compile(r"&gt;", re.IGNORECASE)
_ENT_DASH_RE = re.compile(r"&(?:ndash|mdash|minus);", re.IGNORECASE)
_ENT_NBSP_RE = re.compile(r"&(?:nbsp|#160|#x0*a0|x0*a0);?", re.IGNORECASE)
_ENT_AMP_RE = re.compile(r"&amp;", re.IGNORECASE)

_HAS_PCT_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_PCT_RUN_RE = re.compile(r"(?:%(?!(?:0[0-9A-Fa-f]|1[0-9A-Fa-f]|20|23|25|7[Ff]))[0-9A-Fa-f]{2})+")

_VALID_DOI = (
    r"^10\.\d{3,9}/"  # 10.
    r"[-._;()/:<>\[\]+&A-Za-z0-9]*"  # valid characters (incl. SICI [], +, &)
    r"(?:[A-Za-z0-9]|(?<=;2-)#)$"  # must end in a letter/number (or SICI ";2-#")
)


def _json_chr(x: Any, default: str | None = None) -> str | None:
    """Safe scalar character extraction from parsed JSON (port of ``.json_chr()``)."""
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


def _is_scalar(x: Any) -> bool:
    return x is None or isinstance(x, str) or not hasattr(x, "__iter__")


def _like(x: Any, values: list[Any]) -> Any:
    """Return *values* shaped like the input *x* (scalar, Series or list)."""
    if _is_scalar(x) and len(values) == 1:
        return values[0]
    try:
        import pandas as pd

        if isinstance(x, pd.Series) and len(x) == len(values):
            return pd.Series(values, index=x.index, dtype=object, name=x.name)
    except ImportError:  # pragma: no cover
        pass
    return values


def _chr_values(x: Any) -> list[str | None]:
    """``x |> unlist() |> as.character()``."""
    if x is None:
        return [None]
    if _is_scalar(x):
        return [as_character(x)]
    if hasattr(x, "tolist"):
        x = x.tolist()
    out: list[str | None] = []

    def walk(v: Any) -> None:
        # a Python None inside a vector is NA (kept), unlike R's NULL
        if isinstance(v, list | tuple):
            for e in v:
                walk(e)
        elif isinstance(v, Mapping):
            for e in v.values():
                walk(e)
        else:
            out.append(None if is_missing(v) else as_character(v))

    walk(list(x))
    return out


def _decode_doi_entities(s: str) -> str:
    if "&" not in s:
        return s
    s = _ENT_LT_RE.sub("<", s)
    s = _ENT_GT_RE.sub(">", s)
    s = _ENT_DASH_RE.sub("-", s)
    s = _ENT_NBSP_RE.sub("", s)
    s = _ENT_AMP_RE.sub("&", s)
    return s


def _strip_wrapping(s: str) -> str:
    while True:
        before = s
        s = _TRAIL_PUNCT_RE.sub("", s)
        for open_c, close_c in (("(", ")"), ("<", ">"), ("[", "]")):
            if s.endswith(close_c) and s.count(close_c) > s.count(open_c):
                s = s[:-1]
        if s == before:
            break
    return s


def _decode_percent(s: str) -> str:
    if not _HAS_PCT_RE.search(s):
        return s

    def _repl(m: re.Match[str]) -> str:
        tok = m.group(0)
        try:
            return bytes.fromhex(tok.replace("%", "")).decode("utf-8")
        except ValueError:
            return tok

    s = _PCT_RUN_RE.sub(_repl, s)
    return _decode_doi_entities(s)


def _norm_dashes(s: str) -> str:
    if s.isascii():
        return s
    return "".join("-" if unicodedata.category(ch) == "Pd" else ch for ch in s)


def _clean_one(raw: str) -> str:
    # Guard invalid UTF-8 / lone surrogates just like R's validUTF8() check
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        return raw
    s = trimws(raw)
    if s is None:
        return raw
    s = _PREFIX_URL_RE.sub("", s)
    s = _PREFIX_DOI_RE.sub("", s)
    s = _EMBEDDED_DOI_RE.sub(r"\1", s)
    s = _decode_doi_entities(s)
    s = _HASH_FRAG_RE.sub("", s)
    s = _TRAIL_FULL_RE.sub("", s)
    s = _TRE_SPACE_RE.sub("", s)
    s = _strip_wrapping(s)
    s = _decode_percent(s)
    s = _norm_dashes(s)
    s = _strip_wrapping(s)
    return s


def _clean(values: list[str | None]) -> list[str | None]:
    return [None if v is None else _clean_one(v) for v in values]


def doi_clean(doi: Any) -> Any:
    """Clean DOIs (port of ``doi_clean()``).

    Removes surrounding ``doi.org`` or journal URLs, a ``doi:`` label, HTML
    entities, ``#`` section markers (preserving SICI ``;2-#``), trailing
    ``/full``, whitespace, trailing punctuation and unmatched closing brackets;
    decodes valid UTF-8 percent-encoded sequences safely and normalises Unicode
    dashes to ASCII hyphens.

    >>> doi_clean("https://doi.org/10.1038/nphys1170")
    '10.1038/nphys1170'
    """
    return _like(doi, _clean(_chr_values(doi)))


def _valid_values(values: list[Any]) -> list[bool]:
    rx = compile_r(_VALID_DOI, False, True, False)
    out = []
    for v in values:
        s = None if is_missing(v) else (v if isinstance(v, str) else as_character(v))
        out.append(s is not None and rx.search(s) is not None)
    return out


def doi_valid_format(doi: Any) -> Any:
    """Validate DOI format (port of ``doi_valid_format()``); ``NA`` is ``False``."""
    if _is_scalar(doi):
        return _valid_values([doi])[0]
    values = doi.tolist() if hasattr(doi, "tolist") else list(doi)
    return _like(doi, _valid_values(values))


def _resolves(resp: Any) -> bool | None:
    # connection failure -> NA
    if resp is None:
        return None
    status = resp.status_code
    # only 404 says that the DOI is not registered; a refusal (403), too many requests or a
    # server error says nothing about it (metacheck #974)
    if status == 404:
        return False
    if status != 200:
        return None
    try:
        body = resp_body_json(resp)
    except Exception:  # tryCatch(error = ) catches every error
        body = None
    code = body.get("responseCode") if isinstance(body, Mapping) else None
    if code is None or (isinstance(code, list | dict) and len(code) != 1):
        return None
    if isinstance(code, list | dict):  # a length-1 list compares as its element
        code = code[0] if isinstance(code, list) else next(iter(code.values()))
    if _r_equals(code, 1):
        return True
    if _r_equals(code, 100):
        return False
    if _r_equals(code, 2):
        return None
    if _r_equals(code, 200):
        return False
    return None


def _r_equals(x: Any, n: int) -> bool:
    """R's ``x == n`` for a JSON scalar (a string compares with ``as.character(n)``)."""
    if isinstance(x, str):
        return x == str(n)
    if isinstance(x, bool | int | float):
        return bool(x == n)
    return False


def doi_resolves(doi: Any, timeout: float = 10) -> Any:
    """Check whether DOIs resolve (port of ``doi_resolves()``).

    Queries ``https://doi.org/api/handles/<doi>?type=URL``: ``True`` if the
    DOI is registered with a URL, ``False`` if it does not exist or has no
    URL (or is clearly invalid, i.e. not of the form ``10.xxx/...``, which is
    decided without a request), and ``None`` (NA) if the check failed (no answer, or any
    status other than 200 and 404) or the DOI is missing/empty.
    """
    from metacheck import http

    cleaned = _clean(_chr_values(doi))
    valid = _valid_values(cleaned)
    na_or_empty = [v is None or v == "" for v in cleaned]
    res: list[bool | None] = [
        None if na else (None if ok else False) for na, ok in zip(na_or_empty, valid, strict=True)
    ]
    needs = [i for i, (na, ok) in enumerate(zip(na_or_empty, valid, strict=True)) if not na and ok]
    if needs:
        from metacheck.db._resolver import resolver_url, resolver_works

        r_url = resolver_url()
        if r_url:
            found = resolver_works(
                [str(cleaned[i]) for i in needs], timeout=timeout, base_url=r_url
            )
            still: list[int] = []
            for i in needs:
                if str(cleaned[i]).lower() in found:
                    res[i] = True
                else:
                    still.append(i)
            needs = still
    if needs:
        urls = [
            "https://doi.org/api/handles/" + url_encode(cleaned[i], reserved=True) + "?type=URL"
            for i in needs
        ]
        unique_urls = list(dict.fromkeys(urls))
        batch_size = 500
        msg = "Checking DOIs" if len(unique_urls) > batch_size else None
        unique_resps = http.batch_query(
            unique_urls, batch_size=batch_size, msg=msg, delay=0, timeout_s=timeout
        )
        by_url = dict(zip(unique_urls, unique_resps, strict=True))
        for i, url in zip(needs, urls, strict=True):
            res[i] = _resolves(by_url[url])
    return _like(doi, res)


# ---------------------------------------------------------------------------
# doi_lookup
# ---------------------------------------------------------------------------


def _info_value(x: Any) -> Any:
    """``if (length(i) == 1 & is.atomic(i)) i[[1]] else unlist(i) |> paste(collapse = "; ")``."""
    if x is None or isinstance(x, str | int | float | bool):
        return x
    return paste_unlist(x, collapse="; ")


def _author_name(a: Any) -> str:
    """One author as ``family, given`` (matching R/doi.R).

    An organisation has a ``name`` or ``literal`` instead of ``family``; when
    ``family`` is missing, returns ``""`` even if ``given`` is present.
    """
    if not isinstance(a, Mapping):
        return ""
    fam = _json_chr(a.get("family"), "") or ""
    if not fam:
        fam = _json_chr(a.get("name"), "") or ""
    if not fam:
        fam = _json_chr(a.get("literal"), "") or ""
    giv = _json_chr(a.get("given"), "") or ""
    return f"{fam}, {giv}" if (giv and fam) else fam


def _lookup_row(bd: Any) -> dict[str, Any]:
    if not isinstance(bd, Mapping):
        bd = {}

    first_page: Any = None
    last_page: Any = None
    page_val = _json_chr(bd.get("page"))
    if page_val is not None and page_val != "":
        pages = page_val.split("-")
        first_page = pages[0]
        if len(pages) > 1:
            last_page = pages[1]

    raw_authors = bd.get("author")
    if isinstance(raw_authors, list | tuple) and raw_authors:
        authors = "; ".join(_author_name(a) for a in raw_authors)
    elif isinstance(raw_authors, Mapping) and raw_authors:
        authors = "; ".join(_author_name(a) for a in raw_authors.values())
    else:
        authors = ""

    published = bd.get("published")
    pub_dp = published.get("date-parts") if isinstance(published, Mapping) else None
    year: Any = None
    if (
        isinstance(pub_dp, list)
        and pub_dp
        and isinstance(pub_dp[0], list)
        and pub_dp[0]
        and pub_dp[0][0] is not None
    ):
        yr_int = _json_int(pub_dp[0][0])
        if yr_int is not None:
            year = float(yr_int)

    raw_doi = bd.get("DOI") if bd.get("DOI") is not None else bd.get("doi")
    info = {
        "doi": _json_chr(raw_doi),
        "type": _json_chr(bd.get("type")),
        "title": _json_chr(bd.get("title")),
        "container": _json_chr(bd.get("container-title")),
        "year": year,
        "author": authors,
        "volume": _json_chr(bd.get("volume")),
        "issue": _json_chr(bd.get("issue")),
        "first_page": first_page,
        "last_page": last_page,
        "editor": bd.get("editor"),
        "publisher": _json_chr(bd.get("publisher")),
        "url": _json_chr(bd.get("URL")),
    }
    return {
        k: (NA_real if k == "year" else NA_character) if v is None else _typed_value(k, v)
        for k, v in info.items()
    }


def _typed_value(key: str, v: Any) -> Any:
    """A field of a lookup row: the year as a number, anything else as text."""
    v = _info_value(v)
    if key == "year":
        if isinstance(v, bool) or not isinstance(v, int | float | str):
            return NA_real
        try:
            return float(v)
        except ValueError:
            return NA_real
    return v if isinstance(v, str) else as_character(v)


def doi_lookup(doi: Any) -> pd.DataFrame | None:
    """Doi.org info from DOIs (port of ``doi_lookup()``).

    Retrieves citation metadata (CSL JSON via content negotiation at
    https://doi.org) and returns one row per DOI with columns ``doi``,
    ``type``, ``title``, ``container``, ``year``, ``author``, ``volume``,
    ``issue``, ``first_page``, ``last_page``, ``editor``, ``publisher`` and
    ``url``. Missing DOIs give an all-``NA`` row, DOIs whose lookup fails a row
    with only their ``doi``.
    """
    import pandas as pd

    from metacheck import http
    from metacheck.db._cache import doi_cache_get, doi_cache_put
    from metacheck.db._resolver import candidate_to_csl, resolver_url, resolver_works

    values = as_vector(doi)
    if len(values) == 0:
        from metacheck._dtypes import STRING as _STRING_DTYPE

        return pd.DataFrame({"doi": pd.Series([], dtype=_STRING_DTYPE)})

    cleaned = _clean(_chr_values(values))
    is_valid = [not is_missing(v) for v in values]
    valid_idx = [i for i, ok in enumerate(is_valid) if ok]

    bibdata: list[Any] = [None] * len(values)
    for i, ok in enumerate(is_valid):
        if not ok:
            bibdata[i] = {"doi": None}

    resolved_csl: dict[str, dict[str, Any]] = {}
    todo_idx: list[int] = []
    for i in valid_idx:
        key = str(cleaned[i]).lower()
        cached = doi_cache_get("csl", key)
        if cached is not None:
            resolved_csl[key] = cached
        else:
            todo_idx.append(i)

    r_url = resolver_url()
    if r_url and todo_idx:
        r_hits = resolver_works([str(cleaned[i]) for i in todo_idx], base_url=r_url)
        still_idx: list[int] = []
        for i in todo_idx:
            key = str(cleaned[i]).lower()
            cand = r_hits.get(key)
            if cand is not None:
                csl = candidate_to_csl(cand)
                resolved_csl[key] = csl
                doi_cache_put("csl", key, csl)
            else:
                still_idx.append(i)
        todo_idx = still_idx

    if todo_idx:
        urls = ["https://doi.org/" + url_encode(cleaned[i], reserved=True) for i in todo_idx]
        unique_urls = list(dict.fromkeys(urls))
        # polite sliding-window throttle because most lookups use crossref without email
        unique_resps = http.batch_query(
            unique_urls,
            batch_size=3,
            msg="DOI Lookup",
            throttle_capacity=5,
            throttle_fill_time_s=1,
        )
        by_url = dict(zip(unique_urls, unique_resps, strict=True))
        for i, url in zip(todo_idx, urls, strict=True):
            resp = by_url[url]
            value = None
            if resp is not None and resp.status_code < 400:
                try:
                    value = resp_body_json(resp)
                except Exception:  # not JSON: no information for this DOI
                    value = None
            if isinstance(value, Mapping):
                rec = dict(value)
                resolved_csl[str(cleaned[i]).lower()] = rec
                doi_cache_put("csl", str(cleaned[i]).lower(), rec)

    for i in valid_idx:
        key = str(cleaned[i]).lower()
        found_rec = resolved_csl.get(key)
        # a failed lookup keeps its DOI (metacheck 0.5.2: C-9)
        bibdata[i] = found_rec if isinstance(found_rec, Mapping) else {"doi": values[i]}

    rows = []
    for bd in bibdata:
        try:
            rows.append(_lookup_row(bd))
        except (IndexError, TypeError, ValueError):  # a malformed record
            rows.append(_lookup_row(None))
    return records_frame(rows)
