"""PsychArchives and other legacy DSpace installations (port of ``R/archive-psycharchives.R``).

PsychArchives (ZPID) runs DSpace, whose legacy (DSpace <= 6) REST API at
``/rest/`` lists an item's public bitstreams without downloading anything:
:func:`psycharchives_file_download` returns that listing with absolute
``file_url`` values for :func:`download_repo_files` to fetch later.
Restricted bitstreams are simply not listed by the API.

Every installation in :data:`DSPACE_LEGACY_HOSTS` exposes the same API, so
the host is derived from each URL (a bare handle with no host can only be
attributed to PsychArchives' own prefix, ``20.500.12034``);
:func:`dspace_links` finds links to any of them and
:func:`psycharchives_links` only PsychArchives ones.

This module also holds helpers shared with the ResearchBox, FSD and DSpace 7
ports: the ``*_info()`` loop over distinct URLs (:func:`_info_loop`) and the
extension / ``file_types`` columns of a file listing (:func:`_add_ext_type`).
"""

from __future__ import annotations

import functools
import re
import warnings
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

import pandas as pd

from metacheck._r import grepl, regextract, sub
from metacheck._values import field, is_missing
from metacheck.archives import _repo_tables as _tables

__all__ = [
    "DSPACE_LEGACY_HOSTS",
    "dspace_links",
    "psycharchives_file_download",
    "psycharchives_info",
    "psycharchives_links",
]

#: R ``.dspace_legacy_hosts()``'s hand-written list: installations answering the legacy
#: ``/rest/`` API.
_DSPACE_LEGACY_HOSTS_LISTED: tuple[str, ...] = (
    "www.psycharchives.org",  # PsychArchives, ZPID (Germany)
    "bonndoc.ulb.uni-bonn.de",  # bonndoc, University of Bonn (Germany)
    # dspace.ut.ee runs DSpace 7 (its /rest is DSpace 7's deprecated copy of the
    # old API), so it is listed in DSPACE7_HOSTS only; listed in both, every
    # citation of it was looked up twice (metacheck 0.3.3)
    "qsardb.org",  # QsarDB
    "repositorio-digital.cide.edu",  # CIDE (Mexico)
    "ses.library.usyd.edu.au",  # University of Sydney eScholarship (Australia)
    # added upstream 2026-10-05 (metacheck #461): /rest/test answers
    # "REST api is running."; a DSpace 5 installation
    "datastorre.stir.ac.uk",  # University of Stirling DataSTORRE (UK)
)

#: R ``.dspace_legacy_hosts()``: the hand-written list and the hosts the repository survey
#: found (metacheck #636)
DSPACE_LEGACY_HOSTS: tuple[str, ...] = (
    *_DSPACE_LEGACY_HOSTS_LISTED,
    *_tables.dspace_legacy_hosts_survey,
)

#: dc.rights values that are an access level, not a licence (PsychArchives)
_ACCESS_TERMS = re.compile(r"^(open|restricted|embargoed|closed|metadataOnly)Access$", re.I)

_HANDLE_RX = r"[0-9]{1,5}(?:\.[0-9]+){0,3}/[0-9A-Za-z.]+"


def _dspace_legacy_hosts() -> list[str]:
    """Port of R/archive-psycharchives.R::.dspace_legacy_hosts(): the known installations."""
    return list(DSPACE_LEGACY_HOSTS)


@functools.cache
def _dspace_legacy_host_regex() -> str:
    """Port of R/archive-psycharchives.R::.dspace_legacy_host_regex(): any host, as a regex."""
    return "|".join(h.replace(".", r"\.") for h in DSPACE_LEGACY_HOSTS)


def _chr_list(x: Any) -> list[str | None]:
    """``as.character(x)`` as a list (``None`` for ``NA``; ``NULL`` gives ``[]``)."""
    from metacheck._r import as_character

    if x is None:
        return []
    vals = [x] if isinstance(x, str) or not isinstance(x, Sequence | pd.Series) else list(x)
    return [None if is_missing(v) else (v if isinstance(v, str) else as_character(v)) for v in vals]


def _dspace_legacy_parse(url: Any) -> pd.DataFrame:
    """Port of R/archive-psycharchives.R::.dspace_legacy_parse(): host and handle of URLs.

    One row per URL (``host``, ``handle``). The host is the known
    installation named in the URL (lower-cased), else PsychArchives when the
    URL carries its handle prefix ``20.500.12034``; the handle is the first
    ``<prefix>/<suffix>`` in the URL, without trailing ``.,;``.
    """
    from metacheck._r import grepl

    urls = _chr_list(url)
    n = len(urls)
    host: list[str | None] = [None] * n
    handle: list[str | None] = [None] * n
    host_rx = _dspace_legacy_host_regex()
    for i, u in enumerate(urls):
        if u is None or u == "":
            continue
        hm = regextract(host_rx, u, ignore_case=True, perl=True)
        if hm is not None:
            host[i] = hm.lower()
        elif grepl(r"20\.500\.12034/[0-9]+", u):
            host[i] = "www.psycharchives.org"
        hd = regextract(_HANDLE_RX, u, perl=True)
        if hd is not None:
            handle[i] = sub("[.,;]+$", "", hd)
    return pd.DataFrame(
        {"host": pd.Series(host, dtype="string"), "handle": pd.Series(handle, dtype="string")}
    )


def _psycharchives_handle(url: Any) -> str | None:
    """Port of R/archive-psycharchives.R::.psycharchives_handle(): the handle of a reference.

    The handle (e.g. ``"20.500.12034/17526"``) in a ``hdl.handle.net`` URL, an
    item page or a bare handle; ``None`` when there is none. Only the first
    element of a vector is used; an empty vector is an error, as in R.
    """
    parsed = _dspace_legacy_parse(url)
    if len(parsed) == 0:
        raise IndexError("subscript out of bounds")
    v = parsed["handle"].iloc[0]
    return None if is_missing(v) else str(v)


def dspace_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-psycharchives.R::dspace_links(): legacy DSpace links in papers.

    Hyperlinks from the paper's (or paper list's) ``url`` table to any host
    in :data:`DSPACE_LEGACY_HOSTS`, plus bare mentions in the text of such a
    host or of a PsychArchives handle (``20.500.12034/...``). Trailing
    slashes are stripped and duplicate rows dropped.
    """
    from metacheck.archives.dataone import _scan_links
    from metacheck.archives.dataverse import _collect_links, _url_rows

    host_regex = _dspace_legacy_host_regex()
    found_href = _url_rows(paper, host_regex)
    bare = (
        f"(?:https?://)?(?:www\\.)?(?:{host_regex})/[A-Za-z0-9/._-]+"
        r"|(?:https?://)?(?:hdl\.handle\.net/)?20\.500\.12034/[0-9]+"
    )
    literals = [*(f"{h}/" for h in DSPACE_LEGACY_HOSTS), "20.500.12034/"]
    return _collect_links(
        [found_href, _scan_links(paper, bare, literals), _dspace_legacy_doi_links(paper)]
    )


_PSYCHARCHIVES_DOI_RX = (
    r"(?:https?://)?(?:dx\.)?(?:doi\.org/)?(10\.23668/[-._;()/:A-Za-z0-9]+[A-Za-z0-9])"
)


def _dspace_legacy_doi_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-psycharchives.R::.dspace_legacy_doi_links(): PsychArchives DOIs by address.

    PsychArchives' DOIs (prefix 10.23668), each replaced by the address it is registered with when
    that is on a legacy-DSpace host (metacheck #695). A paper may give its data only as a DOI
    (``doi.org/10.23668/psycharchives.12959``), and the number in the DOI is not the item's handle:
    that DOI leads to ``www.psycharchives.org/jspui/handle/20.500.12034/8459``, so the address has
    to be looked up, as :func:`metacheck.archives.zenodo.invenio_links` does for DOIs of
    InvenioRDM installations. A DOI that leads elsewhere, that DataCite calls a publication, or
    that could not be looked up, gives no row.
    """
    from metacheck._r import bind_rows, regexec
    from metacheck.archives import _paper_urls
    from metacheck.archives.dataverse import _link_matches
    from metacheck.archives.repo_kind import _repo_doi_url

    urls = _paper_urls(paper)
    if "href" in urls.columns and len(urls) > 0:
        hit = grepl(_PSYCHARCHIVES_DOI_RX, urls["href"].tolist(), ignore_case=True, perl=True)
        in_url = urls.loc[[bool(h) for h in hit]]
    else:
        in_url = urls.iloc[0:0]
    in_text = _link_matches(paper, _PSYCHARCHIVES_DOI_RX, "10\\.23668/")
    found = bind_rows([in_url, in_text])
    if len(found) == 0 or "href" not in found.columns:
        return found
    host_regex = _dspace_legacy_host_regex()
    hrefs: list[str | None] = []
    for href in found["href"].tolist():
        groups = regexec(_PSYCHARCHIVES_DOI_RX, str(href), perl=True, ignore_case=True)
        u = _repo_doi_url(str(groups[1]))[0] if len(groups) >= 2 else None
        hrefs.append(
            u if u is not None and grepl(host_regex, u, ignore_case=True, perl=True) else None
        )
    out = found.copy()
    out["href"] = pd.Series(hrefs, index=out.index, dtype="string")
    return out[out["href"].notna()]


def psycharchives_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-psycharchives.R::psycharchives_links(): PsychArchives links in papers.

    Hyperlinks from the paper's (or paper list's) ``url`` table mentioning
    ``psycharchives.org`` or the ``20.500.12034/`` handle prefix, plus bare
    item-page URLs and handles in the text. Trailing slashes are stripped and
    duplicate rows dropped.
    """
    from metacheck.archives.dataone import _scan_links
    from metacheck.archives.dataverse import _collect_links, _url_rows

    found_href = _url_rows(paper, r"psycharchives\.org|20\.500\.12034/")
    bare = (
        r"(?:https?://)?(?:www\.)?psycharchives\.org/[A-Za-z0-9/._-]+"
        r"|(?:https?://)?(?:hdl\.handle\.net/)?20\.500\.12034/[0-9]+"
    )
    other = _scan_links(paper, bare, ["psycharchives.org/", "20.500.12034/"])
    # a PsychArchives DOI, by the address it is registered with (#695)
    by_doi = _dspace_legacy_doi_links(paper)
    if len(by_doi) > 0 and "href" in by_doi.columns:
        by_doi = by_doi[
            [
                bool(h)
                for h in grepl(r"psycharchives\.org", by_doi["href"].tolist(), ignore_case=True)
            ]
        ]
    return _collect_links([found_href, other, by_doi])


# ---------------------------------------------------------------------------
# the *_info() loop shared by PsychArchives, ResearchBox and FSD
# ---------------------------------------------------------------------------


def _column(table: pd.DataFrame, id_col: int | str) -> str:
    """``colnames(table[id_col])``: the name of a 1-based position or a column name."""
    if isinstance(id_col, int | float) and not isinstance(id_col, bool):
        k = int(id_col)
        if not 1 <= k <= table.shape[1]:
            raise IndexError("undefined columns selected")
        return str(table.columns[k - 1])
    if id_col not in table.columns:
        raise KeyError("undefined columns selected")
    return str(id_col)


def _info_loop(
    x: Any,
    id_col: int | str,
    pb: Any,
    cache: bool,
    *,
    url_col: str,
    label: str,
    noun: str,
    cache_ns: str | None,
    one: Callable[[Any], pd.DataFrame],
    suffix: str,
    after: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
    cols: Mapping[str, str] | None = None,
    none_ok: bool = True,
    check: Callable[[list[Any]], None] | None = None,
) -> pd.DataFrame:
    """The body shared by ``psycharchives_info()``, ``rbox_info()`` and ``fsd_info()``.

    Looks each distinct non-missing URL up with *one* (every link: one that
    fails does not leave the links after it without information), applies
    *after* to the records and gives them the columns *cols* of a read record
    when none was read (R/repo-info-cache.R::.info_same_columns()), then joins
    them back onto the input rows (a table's *id_col*, or
    ``data.frame(<url_col> = x)``). Without links (``None``), the result is an
    empty table, or with *none_ok* false an error (R's ``.repo_info_table()``
    cannot make a table of no links).
    """
    from metacheck._r import as_character, bind_rows
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.dataverse import _as_values
    from metacheck.archives.info_cache import _info_same_columns
    from metacheck.utils import left_join

    with _spinner(pb, f"{label} Retrieve") as bar:
        if isinstance(x, pd.DataFrame):
            table = x
            id_col_name = _column(table, id_col)
            raw = table[id_col_name].tolist()
        elif x is None:
            if not none_ok:
                raise TypeError(f"no {label} links given (NULL)")
            # R: data.frame(<url_col> = NULL) has no columns, and is returned as is
            _tick(bar, f"No valid {label} links")
            return pd.DataFrame(index=pd.RangeIndex(0))
        else:
            id_col_name = url_col
            vals, _ = _as_values(x)
            raw = [
                v
                for v in dict.fromkeys(None if is_missing(v) else v for v in vals)
                if v is not None
            ]
            table = pd.DataFrame({url_col: _vector(raw)})

        present = [v for v in raw if not is_missing(v)]
        ids = pd.DataFrame({url_col: _vector(present)}).drop_duplicates().reset_index(drop=True)
        valid = list(dict.fromkeys(present))

        if not valid:
            _tick(bar, f"No valid {label} links")
            return table

        if check is not None:
            check(valid)
        nv = len(valid)
        _tick(bar, f"Starting {label} retrieval for {nv} {noun}{'' if nv == 1 else 's'}...")

        def _fetch_one(v: Any) -> pd.DataFrame:
            key = v if isinstance(v, str) else as_character(v)
            return cast("pd.DataFrame", _cached(cache_ns, key, cache, lambda v=v: one(v)))

        if nv > 1:
            from metacheck.archives._parallel import map_ordered

            id_info = map_ordered(_fetch_one, valid, workers=min(4, nv))
        else:
            id_info = [_fetch_one(valid[0])]

        info = bind_rows(id_info)
        if after is not None:
            info = after(info)
        info = _info_same_columns(info, cols)
        info = left_join(info, ids, by=url_col)
        data = left_join(table, info, by={id_col_name: url_col}, suffix=("", suffix))
        _tick(bar, f"...{label} retrieval complete!")
        return data


def _obj_cell(value: Any) -> pd.Series:
    """A one-row list column holding *value* (R ``obj$x <- list(value)``), e.g. a table."""
    import numpy as np

    arr = np.empty(1, dtype=object)
    arr[0] = value
    return pd.Series(arr, dtype=object)


def _url_values(x: Any) -> list[str | None]:
    """A URL argument as a list: a string or ``None`` (R's ``NA``) is one element."""
    if x is None or isinstance(x, str):
        return [x]
    return _chr_list(x)


def _vector(values: list[Any]) -> pd.Series:
    """An R vector from Python values (``string`` dtype for strings and ``None``)."""
    if all(v is None or isinstance(v, str) for v in values):
        return pd.Series(values, dtype="string")
    return pd.Series(values)


def _cached(
    ns: str | None,
    key: Any,
    cache: bool,
    fetch: Callable[..., pd.DataFrame],
    need: list[str] | None = None,
) -> Any:
    """``.repo_info_cache_get()``, else *fetch* and ``.repo_info_cache_put()`` a good result."""
    if ns is None:
        return fetch()
    from metacheck.archives.info_cache import (
        _repo_info_cache_get,
        _repo_info_cache_put,
        _repo_info_ok,
    )

    cached = _repo_info_cache_get(ns, key, need=need) if cache is True else None
    if cached is not None:
        return cached
    got = fetch()
    if cache is True and _repo_info_ok(got):
        _repo_info_cache_put(ns, key, got)
    return got


#: R: ``.psycharchives_info_cols`` (given, empty, when no item of a call could be read)
PSYCHARCHIVES_INFO_COLS: dict[str, str] = {
    "PA_title": "character",
    "PA_authors": "character",
    "PA_doi": "character",
    "PA_type": "character",
    "PA_rights": "character",
    "PA_license": "character",
    "PA_date": "character",
    "PA_abstract": "character",
    "files": "list",
}


def psycharchives_info(
    pa_url: Any, id_col: int | str = 1, pb: Any = None, cache: bool = False
) -> pd.DataFrame:
    """Port of R/archive-psycharchives.R::psycharchives_info(): look up PsychArchives items.

    *pa_url* is an item URL, handle or ``hdl.handle.net`` link, a sequence of
    them, or a table whose *id_col* (1-based position or name) holds them
    (e.g. from :func:`psycharchives_links`). Each distinct URL is looked up
    in turn (with *cache*, from the on-disk listing cache when possible),
    also after one that fails (metacheck 0.5, A2-3); the input rows are returned with
    ``PA_title``, ``PA_authors``, ``PA_doi``, ``PA_rights``, ``PA_license``,
    ``PA_date``, ``PA_abstract`` and ``files`` (or ``error``) added.
    """
    from metacheck.archives.download import _any_host_online

    def check(valid: list[Any]) -> None:
        # the hosts of the links are checked (this function serves every DSpace 6 host),
        # not psycharchives.org alone; a link without a known host is asked at PsychArchives
        hosts = [
            "www.psycharchives.org" if is_missing(h) else str(h)
            for h in _dspace_legacy_parse(valid)["host"].tolist()
        ]
        if not _any_host_online(hosts):
            raise ConnectionError(f"{', '.join(dict.fromkeys(hosts))} seems to be offline")

    return _info_loop(
        pa_url,
        id_col,
        pb,
        cache,
        url_col="pa_url",
        label="PsychArchives",
        noun="item",
        cache_ns="psycharchives",
        one=_psycharchives_info,
        suffix=".pa",
        cols=PSYCHARCHIVES_INFO_COLS,
        check=check,
    )


def _psycharchives_info(pa_url: Any, pb: Any = None) -> pd.DataFrame:
    """Port of R/archive-psycharchives.R::.psycharchives_info(): one legacy DSpace item.

    Resolves the URL's handle on its host's REST API, with the item's
    metadata and bitstreams, in one request (``?expand=metadata,bitstreams``;
    an installation that ignores ``expand`` is asked for them separately),
    and returns a one-row table: ``pa_url`` and either ``error``
    (``"unfound"``, with a warning) or ``PA_title``, ``PA_authors``,
    ``PA_doi``, ``PA_rights``, ``PA_license``, ``PA_date``, ``PA_abstract``
    and ``files`` (``name``, ``size``, ``retrieve``: the public bitstreams
    of the ``ORIGINAL`` bundle).

    ``PA_rights`` is ``dc.rights``, which holds the access level on
    PsychArchives (``"restrictedAccess"``); the licence is
    ``dc.rights.license``, else ``dc.rights.uri``, else ``dc.rights`` when it
    is not an access level (DSpace 5's datastorre.stir.ac.uk: ``"CC-BY
    4.0"``). A DSpace 5 item has a numeric ``id`` instead of a uuid.
    """
    from metacheck import http
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.dataverse import _cell, _empty_or, _field_cell, _paste

    with _spinner(pb) as bar:
        _tick(bar, f"* Retrieving info from {_paste(pa_url)}...")
        obj: dict[str, pd.Series] = {"pa_url": _cell(pa_url)}

        parsed = _dspace_legacy_parse([None] if pa_url is None else pa_url)
        if len(parsed) == 0:
            raise IndexError("subscript out of bounds")
        host_v = parsed["host"].iloc[0]
        # a handle on no known host is looked up on PsychArchives, the intent of
        # metacheck's `%||%`, which never falls back from NA (it requests
        # https://NA/rest/...: U42)
        host = "www.psycharchives.org" if is_missing(host_v) else str(host_v)
        handle_v = parsed["handle"].iloc[0]
        if is_missing(handle_v):
            warnings.warn(f"{_paste(pa_url)} is not a valid PsychArchives handle", stacklevel=2)
            obj["error"] = _cell("unfound")
            return pd.DataFrame(obj)
        handle = str(handle_v)

        item, why = _json_answer(
            f"https://{_paste(host)}/rest/handle/{handle}?expand=metadata,bitstreams"
        )
        item_id = field(item, "uuid")
        if item_id is None:
            item_id = field(item, "id")  # DSpace 5 numbers its items
        if item is None or item_id is None:
            reason = why or "unfound"
            http.unread_warning(_paste(pa_url), reason)
            obj["error"] = _cell(reason)
            return pd.DataFrame(obj)

        # R: paste0("/items/", id, ...) -- several strings for an array, which
        # httr2::request() refuses inside .psycharchives_rest()'s tryCatch (NULL)
        upath = _url_piece(item_id)
        md = field(item, "metadata")
        if md is None and upath is not None:
            meta = _psycharchives_rest(f"/items/{upath}?expand=metadata", host=_paste(host))
            md = field(meta, "metadata")
        if md is None:
            md = []

        def md_val(key: str) -> str | None:
            return _dspace_md_val(md, (key,))

        title = _empty_or(field(item, "name"), None)
        obj["PA_title"] = _field_cell(title if title is not None else md_val("dc.title"))
        obj["PA_authors"] = _cell(md_val("dc.contributor.author"))
        obj["PA_doi"] = _cell(md_val("dc.identifier.doi"))
        # what the item is (dc.type): repo_check ignores a publication (metacheck #637)
        obj["PA_type"] = _cell(md_val("dc.type"))
        rights = md_val("dc.rights")
        license_ = md_val("dc.rights.license")
        if license_ is None:
            license_ = md_val("dc.rights.uri")
        if license_ is None and rights is not None and not _dspace_access_word(rights):
            license_ = rights
        obj["PA_rights"] = _cell(rights)
        obj["PA_license"] = _cell(license_)
        obj["PA_date"] = _cell(md_val("dc.date.available"))
        obj["PA_abstract"] = _cell(md_val("dc.description.abstract"))

        bitstreams = field(item, "bitstreams")
        if bitstreams is None and upath is not None:
            bitstreams = _psycharchives_rest(
                f"/items/{upath}/bitstreams?limit=1000", host=_paste(host)
            )
        # only the ORIGINAL bundle holds what the author deposited; DSpace adds
        # LICENSE (the deposit agreement), TEXT (text extracted from PDFs) and
        # THUMBNAIL (preview images). A bitstream without a bundle is kept.
        if isinstance(bitstreams, list):
            bitstreams = [
                b
                for b in bitstreams
                if _empty_or(field(b, "bundleName"), None) in (None, "ORIGINAL")
            ]
        obj["files"] = _obj_cell(_bitstream_table(bitstreams, _paste(host)))
        return pd.DataFrame(obj)


def _bitstream_table(bitstreams: Any, host: str) -> pd.DataFrame:
    """The ``file_list`` of ``.psycharchives_info()``: ``name``, ``size``, ``retrieve``."""
    from metacheck.archives.dataverse import (
        _as_numeric,
        _elements,
        _empty_or,
        _is_empty,
    )

    # R: length(bitstreams) == 0 -> an empty table; a JSON scalar has length 1
    items = [] if _is_empty(bitstreams) else _elements(bitstreams)
    names = [_chr1(_empty_or(field(b, "name"), None)) for b in items]
    sizes = [_as_numeric(_empty_or(field(b, "sizeBytes"), None)) for b in items]
    retrieve: list[str | None] = []
    for b in items:
        link = field(b, "retrieveLink")
        if link is None:
            retrieve.append(None)
            continue
        # DSpace 6 gives the link from the server root (/rest/bitstreams/...),
        # DSpace 5 from the REST root (/bitstreams/...), which needs /rest
        link = _paste_json(link)
        retrieve.append(f"https://{host}{'' if link.startswith('/rest/') else '/rest'}{link}")
    return pd.DataFrame(
        {
            "name": pd.Series(names, dtype="string"),
            "size": pd.Series(sizes, dtype="float64"),
            "retrieve": pd.Series(retrieve, dtype="string"),
        }
    )


def _dspace_access_word(rights: str) -> bool:
    """Port of R/archive-psycharchives.R::.dspace_access_word().

    ``True`` for a ``dc.rights`` value that is one of the standard words for the
    level of access (``"openAccess"``, ``"restrictedAccess"``, ...): a statement
    about who may open the item, not a licence. Used for DSpace 6 and DSpace 7.
    """
    return _ACCESS_TERMS.match(rights) is not None


def _dspace_md_val(md: Any, keys: Sequence[str]) -> str | None:
    """Port of R/archive-psycharchives.R::.dspace_md_val(): one metadata value of an item.

    The values a DSpace item's metadata has for the first of *keys* that it has a
    value for, joined by ``"; "``; ``None`` when it has none. *md* is the item's
    metadata as either version gives it: DSpace 6 a list of entries that each name
    their ``key`` and ``value``, DSpace 7 an object by key of the entries with their
    ``value`` (so an object is always read by key, also from a DSpace 6 host).
    """
    from metacheck.archives.dataverse import _elements, _empty_or

    for key in keys:
        if isinstance(md, dict):
            entries = _elements(md.get(key))
        else:
            entries = [m for m in _elements(md) if field(m, "key") == key]
        vals = [_chr1(_empty_or(field(m, "value"), None)) for m in entries]
        vals = [v for v in vals if v is not None]
        if vals:
            return "; ".join(cast("list[str]", vals))
    return None


def _chr1(x: Any) -> str | None:
    """A ``vapply(..., character(1))`` result from parsed JSON: a string or ``NA``.

    Unlike jsonlite's simplified vectors, ``resp_body_json()`` keeps a JSON
    array as a list, so even a one-string array (``["a"]``) is R's error
    "values must be type 'character'", as are numbers and booleans.
    """
    from metacheck.archives.dataverse import _chr_elt

    if isinstance(x, list | tuple | dict):
        raise TypeError("values must be type 'character',\n but FUN(X[[1]]) result is type 'list'")
    return _chr_elt(x)


class PasteLengthError(ValueError):
    """``paste0()`` of a JSON array with several elements gives several strings."""


def _url_piece(x: Any) -> str | None:
    """:func:`_paste_json` of an id spliced into a request URL; ``None`` for an array
    of several ids (R builds several URLs, which ``httr2::request()`` refuses)."""
    try:
        return _paste_json(x)
    except PasteLengthError:
        return None


def _paste_json(x: Any) -> str:
    """``paste0()`` piece for a parsed JSON value: R's ``as.character()`` of it.

    Strings as is, numbers as R prints them, ``NULL`` as ``"NA"`` (a missing
    field, R's ``NA`` here). An array or object is an R list: empty, it is
    dropped by ``paste0()`` (``""``); with one element, that element (a
    nested array, object or ``null`` deparsed, as ``"list(1, 2)"`` or
    ``"NULL"``); with more, ``paste0()`` returns several strings, which
    every caller here fails on: :class:`PasteLengthError`.
    """
    from metacheck.archives.dataverse import _json_chr

    if isinstance(x, str):
        return x
    if isinstance(x, list | tuple | dict):
        items = list(x.values()) if isinstance(x, dict) else list(x)
        if not items:
            return ""
        if len(items) > 1:
            raise PasteLengthError(
                f"values must be length 1,\n but FUN(X[[1]]) result is length {len(items)}"
            )
        v = items[0]
        return (
            _deparse_json(v) if v is None or isinstance(v, list | tuple | dict) else _paste_json(v)
        )
    s = _json_chr(x)
    return "NA" if s is None else s


def _deparse_json(x: Any) -> str:
    """R ``deparse()`` of a parsed JSON value (as ``as.character()`` of a list shows it)."""
    from metacheck._r import grepl
    from metacheck.archives.dataverse import _json_chr

    if x is None:
        return "NULL"
    if isinstance(x, str):
        esc = x.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
        return f'"{esc}"'
    if isinstance(x, list | tuple):
        return "list(" + ", ".join(_deparse_json(v) for v in x) + ")"
    if isinstance(x, dict):
        parts = []
        for k, v in x.items():
            name = k if grepl("^((([A-Za-z]|[.][._A-Za-z])[._A-Za-z0-9]*)|[.])$", k) else f"`{k}`"
            parts.append(f"{name} = {_deparse_json(v)}")
        return "list(" + ", ".join(parts) + ")"
    s = _json_chr(x)
    return "NA" if s is None else s


def _psycharchives_rest(path: str, host: str = "www.psycharchives.org") -> Any:
    """Port of R/archive-psycharchives.R::.psycharchives_rest(): one legacy DSpace REST call.

    GETs ``https://<host>/rest<path>`` asking for JSON; returns the parsed
    body, or ``None`` on any failure or non-200 status.
    """
    return _rest_json(f"https://{host}/rest{path}")


def _rest_json(url: str) -> Any:
    """``tryCatch(request |> Accept json |> perform; 200 ? resp_body_json : NULL, error = NULL)``."""
    return _json_answer(url)[0]


def _json_answer(url: str) -> tuple[Any, str | None]:
    """Port of ``.json_answer()``: the parsed body of *url*, and why there is none.

    The reason is :func:`metacheck.http.unread_reason`'s, ``"parse_error"`` for an answer that is
    no JSON, or ``None``.
    """
    from metacheck import http

    try:
        resp = http.request("GET", url, headers={"Accept": "application/json"}, max_tries=1)
    except Exception:
        resp = None
    if resp is None or resp.status_code != 200:
        return None, http.unread_reason(resp)
    body = _resp_json(resp)
    return body, "parse_error" if body is None else None


def _resp_json(resp: Any) -> Any:
    """``tryCatch(httr2::resp_body_json(resp), error = \\(e) NULL)`` (``None`` on failure)."""
    from metacheck.archives.osf_helpers import _resp_body_json

    try:
        return _resp_body_json(resp)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# file listings
# ---------------------------------------------------------------------------


def _file_ext(names: Sequence[Any]) -> list[str]:
    """``tolower(sapply(strsplit(name, "\\\\."), last piece or ""))``."""
    from metacheck._r import strsplit

    pieces = strsplit([None if is_missing(v) else str(v) for v in names], r"\.")
    out = []
    for p in pieces:
        if p is None or len(p) < 2:
            out.append("")
        else:
            last = p[-1]
            out.append("NA" if last is None else last.lower())
    return out


def _add_ext_type(df: pd.DataFrame) -> pd.DataFrame:
    """``df$ext <- <extension>; left_join(df, metacheck::file_types, by = "ext")``.

    One row per file: an extension listed under several types takes the first
    (metacheck repeats the file once per type: U46).
    """
    from metacheck.archives.github import _file_types
    from metacheck.utils import left_join

    df = df.copy()
    df["ext"] = pd.Series(_file_ext(df["name"].tolist()), dtype="string", index=df.index)
    return left_join(df, _file_types(), by="ext").reset_index(drop=True)


_EMPTY_FILES = {
    "pa_url": "string",
    "name": "string",
    "file_url": "string",
    "file_location": "string",
    "size": "float64",
    "isdir": "boolean",
    "ext": "string",
    "type": "string",
}


def psycharchives_file_download(pa_url: Any, pb: Any = None, cache: bool = False) -> Any:
    """Port of R/archive-psycharchives.R::psycharchives_file_download(): list public files.

    Lists the public bitstreams of one or more items without downloading
    them: one row per file with ``pa_url``, ``name``, ``file_url`` (the
    bitstream's retrieve URL, fetched later by ``download_repo_files()``),
    ``file_location`` (``NA``), ``size``, ``isdir``, ``ext`` and ``type``.
    Each item's access level (``dc.rights``), licence, DOI and type (``dc.type``) are carried in
    the table's ``attrs["rights"]``, ``attrs["license"]``, ``attrs["doi"]`` and ``attrs["record_type"]``
    (``{url: value}``; R: named vectors in attributes), also for an item that
    lists no public files (a zero-row table). ``None`` when the item could not be found (or *pa_url*
    is ``None``, R's ``NA``). A sequence of URLs gives one table, aligned with
    the input. With *cache*, listings are reused from the on-disk cache.
    """
    return _psycharchives_file_lists(pa_url, pb, cache)[0]


def _psycharchives_file_lists(
    pa_url: Any, pb: Any = None, cache: bool = False
) -> tuple[Any, list[str]]:
    """:func:`psycharchives_file_download` and the URLs it could not list.

    The second value names the URLs whose item could not be found (not a
    handle, or the host does not know it), which repo_check() reports as
    inaccessible; an item without public files was found.
    """
    from metacheck._r import bind_rows
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.dataverse import _paste
    from metacheck.utils import left_join

    urls = _url_values(pa_url)
    # no link: nothing to list (metacheck stopped with "subscript out of bounds")
    if not urls:
        return None, []
    with _spinner(pb) as bar:
        if len(urls) > 1:
            unique_pa = [u for u in dict.fromkeys(urls) if u is not None]
            results = [_psycharchives_file_lists(u, pb=bar, cache=cache) for u in unique_pa]
            file_lists = [df for df, _ in results]
            unfound = [u for _, failed in results for u in failed]
            info = bind_rows(file_lists)
            orig = pd.DataFrame({"pa_url": pd.Series(urls, dtype="string")})
            if len(info) == 0:
                # every link failed, or none exposes a file: NULL, as for one failed link
                # (metacheck's join stopped on a table without columns here: U43)
                return None, unfound
            df = left_join(orig, info, by="pa_url")
            # R: unlist(lapply(file_lists, attr, "rights")) -- NULL (no attribute) if none
            for name in ("rights", "license", "doi", "record_type"):
                merged: dict[str, Any] = {}
                for fl in file_lists:
                    if fl is not None:
                        merged.update(fl.attrs.get(name) or {})
                if merged:
                    df.attrs[name] = merged
            return df, unfound

        if not urls:
            raise IndexError("subscript out of bounds")
        url = urls[0]
        _tick(bar, f"* Listing files from {_paste(url)}...")
        info = _cached(
            None if url is None else "psycharchives",
            url,
            cache,
            lambda: _psycharchives_info(url, pb=bar),
        )
        if "error" in info.columns:
            return None, [] if url is None else [url]

        def attr(col: str) -> dict[str, Any]:
            v = info[col].iloc[0] if col in info.columns and len(info) else None
            return {_paste(url): None if is_missing(v) else v}

        rights, license_, doi = attr("PA_rights"), attr("PA_license"), attr("PA_doi")
        record_type = attr("PA_type")
        file_list = info["files"].iloc[0] if "files" in info.columns and len(info) else None
        if file_list is None or len(file_list) == 0:
            empty = pd.DataFrame({k: pd.Series([], dtype=t) for k, t in _EMPTY_FILES.items()})
            empty.attrs.update(rights=rights, license=license_, doi=doi, record_type=record_type)
            return empty, []

        n = len(file_list)
        df = pd.DataFrame(
            {
                "pa_url": pd.Series([url] * n, dtype="string"),
                "name": file_list["name"].astype("string").reset_index(drop=True),
                "file_url": file_list["retrieve"].astype("string").reset_index(drop=True),
                "file_location": pd.Series([None] * n, dtype="string"),
                "size": file_list["size"].astype("float64").reset_index(drop=True),
                "isdir": pd.Series([False] * n, dtype="boolean"),
            }
        )
        df = _add_ext_type(df)
        df.attrs.update(rights=rights, license=license_, doi=doi, record_type=record_type)
        return df, []
