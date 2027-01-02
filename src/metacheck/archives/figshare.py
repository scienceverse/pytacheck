"""Figshare (port of ``R/archive-figshare.R``).

Figshare is one hosted service reached through ``api.figshare.com``, but
papers cite it under many addresses: ``*.figshare.com`` institutional
subdomains, the ``figsh.com`` root, institutions' own "vanity" domains
(:data:`FIGSHARE_VANITY_HOSTS`) and institutional DOI prefixes
(:data:`FIGSHARE_DOI_PREFIX_HOSTS`) besides the generic
``10.6084/m9.figshare.<id>``. Every function takes a ``host`` so that the
Figshare-compatible 4TU.ResearchData API (``data.4tu.nl``) can reuse it.
"""

from __future__ import annotations

import functools
import math
import os
import re
import warnings
from collections.abc import Callable
from typing import Any, cast

import pandas as pd

from metacheck._r import compile_r, grepl, trimws
from metacheck._values import field, field_or_value, is_missing
from metacheck.archives import download as _download
from metacheck.archives.dataverse import (
    _as_numeric,
    _cell,
    _chr_elt,
    _chr_values,
    _collect_links,
    _download_file_table,
    _download_many,
    _elements,
    _empty_or,
    _field_cell,
    _file_frame,
    _finish_file_table,
    _info_table,
    _json_chr,
    _link_matches,
    _list_cell,
    _paste,
    _query,
    _resp_json,
    _string_series,
    _url_encode_reserved,
    _url_rows,
)
from metacheck.utils import _meta_orcids, _meta_text

__all__ = [
    "FIGSHARE_DOI_PREFIX_HOSTS",
    "FIGSHARE_VANITY_HOSTS",
    "figshare_file_download",
    "figshare_info",
    "figshare_links",
    "figshare_pat",
]

#: R ``.figshare_vanity_hosts()``: institutions' own domains fronting figshare.com.
FIGSHARE_VANITY_HOSTS: tuple[str, ...] = (
    "aura.american.edu",  # American University Research Archive (USA)
    "books.openmonographs.org",  # Figshare-hosted monograph platform
    "indigo.uic.edu",  # University of Illinois Chicago (USA)
    "figshare.le.ac.uk",  # University of Leicester (UK)
    "drum.um.edu.mt",  # University of Malta
    "data.dtu.dk",  # Technical University of Denmark
    "dro.deakin.edu.au",  # Deakin University (Australia)
    "repository.mmu.ac.uk",  # Manchester Metropolitan University (UK)
    "figshare.unimelb.edu.au",  # University of Melbourne (Australia)
    "ore.exeter.ac.uk",  # Open Research Exeter (UK)
    "figshare.shef.ac.uk",  # University of Sheffield (UK)
    "orda.shef.ac.uk",  # University of Sheffield, ORDA (UK)
    "figshare.warwick.ac.uk",  # University of Warwick (UK)
    "rdr.ucl.ac.uk",  # University College London (UK)
    "zivahub.uct.ac.za",  # University of Cape Town (South Africa)
    "redata.arizona.edu",  # University of Arizona (USA)
    "bridges.monash.edu",  # Monash University (Australia)
    "brunel.figshare.com",  # Brunel University London (UK)
    "city.figshare.com",  # City, University of London (UK)
    "curate.curtin.edu.au",  # Curtin University (Australia)
    "tandf.figshare.com",  # Taylor & Francis (publisher instance)
    "asha.figshare.com",  # American Speech-Language-Hearing Association (publisher instance)
    "smithsonian.figshare.com",  # Smithsonian Institution (USA)
    "orcid.figshare.com",  # ORCID (publisher/org instance)
    "plus.figshare.com",  # Figshare+ (publisher-neutral instance)
    "griffith.figshare.com",  # Griffith University (Australia)
    "repository.lboro.ac.uk",  # Loughborough University (UK)
    "nhlbi.figshare.com",  # National Heart, Lung, and Blood Institute (USA)
    "arizona.figshare.com",  # University of Arizona (USA) -- separate DataCite client from redata.arizona.edu above
    "su.figshare.com",  # Stockholm University (Sweden)
    "figshare.swinburne.edu.au",  # Swinburne University of Technology (Australia)
    "ucb.figshare.com",  # University College Birmingham (UK)
    "auckland.figshare.com",  # University of Auckland (New Zealand)
    "uc.figshare.com",  # University of Cincinnati (USA)
    "figshare.manchester.ac.uk",  # University of Manchester (UK)
    "novasbe.figshare.com",  # Universidade Nova de Lisboa, NOVA SBE (Portugal)
    "figshare.uts.edu.au",  # University of Technology Sydney (Australia)
    "melbourne.figshare.com",  # University of Melbourne (Australia) -- separate DataCite client/host from figshare.unimelb.edu.au above
    # metacheck #461/#464: answer like the hosts above (the Figshare front end)
    "data.lib.vt.edu",  # VTechData, Virginia Tech (USA)
    "agdatacommons.nal.usda.gov",  # USDA Ag Data Commons (USA)
    "adelaide.figshare.com",  # University of Adelaide (Australia)
)

#: R ``.figshare_doi_prefix_hosts()``: institutional DOI prefix -> Figshare host.
FIGSHARE_DOI_PREFIX_HOSTS: dict[str, str] = {
    "10.17633": "brunel.figshare.com",
    "10.25383": "city.figshare.com",
    "10.25917": "curate.curtin.edu.au",
    "10.26187": "dro.deakin.edu.au",
    "10.60809": "drum.um.edu.mt",
    "10.23641": "asha.figshare.com",
    "10.25573": "smithsonian.figshare.com",
    "10.23640": "orcid.figshare.com",
    "10.25452": "plus.figshare.com",
    "10.57831": "griffith.figshare.com",
    "10.17028": "repository.lboro.ac.uk",
    "10.26174": "repository.lboro.ac.uk",
    "10.23634": "repository.mmu.ac.uk",
    "10.25858": "repository.mmu.ac.uk",
    "10.83056": "repository.mmu.ac.uk",
    "10.25444": "nhlbi.figshare.com",
    "10.24378": "ore.exeter.ac.uk",
    "10.15131": "orda.shef.ac.uk",
    "10.25422": "arizona.figshare.com",
    "10.17045": "su.figshare.com",
    "10.25916": "figshare.swinburne.edu.au",
    "10.83399": "ucb.figshare.com",
    "10.17608": "auckland.figshare.com",
    "10.25375": "zivahub.uct.ac.za",
    "10.60696": "uc.figshare.com",
    "10.48420": "figshare.manchester.ac.uk",
    "10.82444": "figshare.warwick.ac.uk",
    "10.60580": "novasbe.figshare.com",
    "10.71741": "figshare.uts.edu.au",
    "10.26180": "bridges.monash.edu",
    "10.26188": "melbourne.figshare.com",
    # metacheck #461/#464
    "10.5522": "rdr.ucl.ac.uk",  # UCL (host listed above; its prefix was missing)
    "10.7294": "data.lib.vt.edu",  # VTechData -- not Dryad, although close to its prefixes
    "10.15482": "agdatacommons.nal.usda.gov",  # USDA Ag Data Commons
    "10.25909": "adelaide.figshare.com",  # University of Adelaide
}

#: R ``.figshare_doi_lookup_prefixes()``: prefixes whose DOI suffix never holds the
#: article id (a handle-style code, 10.7294/WSDX-AJ44, or an unrelated accession
#: number, 10.15482/USDA.ADC/1402049 -> article 24852405). They are left out of
#: the digit pattern of :func:`_figshare_id`, which would read a wrong id from
#: them, and are resolved through the API's DOI lookup instead (metacheck #465).
_FIGSHARE_DOI_LOOKUP_PREFIXES: tuple[str, ...] = ("10.7294", "10.15482")

#: R ``.figshare_doi_lookup_fallback_prefixes()``: the prefixes above plus
#: Adelaide's, whose DOIs are mostly the numeric article id (10.25909/33113177)
#: but in older records an opaque hex code (10.25909/5b581a5a151da -> article
#: 6859511). A hex DOI matches no id pattern, so it falls through to the lookup.
_FIGSHARE_DOI_LOOKUP_FALLBACK_PREFIXES: tuple[str, ...] = (
    *_FIGSHARE_DOI_LOOKUP_PREFIXES,
    "10.25909",
)


def _figshare_vanity_hosts() -> list[str]:
    """Port of R/archive-figshare.R::.figshare_vanity_hosts()."""
    return list(FIGSHARE_VANITY_HOSTS)


def _figshare_doi_prefix_hosts() -> dict[str, str]:
    """Port of R/archive-figshare.R::.figshare_doi_prefix_hosts(): prefix -> host."""
    return dict(FIGSHARE_DOI_PREFIX_HOSTS)


@functools.cache
def _figshare_host_regex() -> str:
    """Port of R/archive-figshare.R::.figshare_host_regex(): any recognised Figshare host."""
    vanity = "|".join(h.replace(".", r"\.") for h in FIGSHARE_VANITY_HOSTS)
    return f"figshare\\.com|figsh\\.com|{vanity}"


@functools.cache
def _figshare_prefilter() -> str:
    """A cheap pattern every bare-mention match contains (see ``_link_matches()``).

    Each branch of ``figshare_links()``'s pattern only adds optional parts
    around a core its matches always contain: a host (whose last label is
    preceded by a dot) followed by ``/articles/`` (etc.), or
    ``10.<digits>/<id char>`` for 10.6084 (which covers
    ``10.6084/m9.figshare.<id>``) and the institutional prefixes. Each
    alternative starts with a literal, so scanning sentences for it is fast.
    """
    hosts = ("figshare.com", "figsh.com", *FIGSHARE_VANITY_HOSTS)
    labels = "|".join(sorted({h.rsplit(".", 1)[1] for h in hosts}))
    digits = "|".join(p.split(".", 1)[1] for p in ("10.6084", *FIGSHARE_DOI_PREFIX_HOSTS))
    return (
        f"\\.(?:{labels})/(?:articles|ndownloader|projects|collections|s)/"
        f"|10\\.(?:{digits})/[A-Za-z0-9._-]"
    )


def _escape_prefixes(prefixes: Any) -> str:
    return "|".join(p.replace(".", r"\.") for p in prefixes)


@functools.cache
def _doi_prefix_regex() -> str:
    """10.6084 and every institutional prefix, as a regex alternation."""
    return _escape_prefixes(("10.6084", *FIGSHARE_DOI_PREFIX_HOSTS))


def figshare_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-figshare.R::figshare_links(): Figshare links in papers.

    Hyperlinks from the paper's (or paper list's) ``url`` table mentioning a
    Figshare host or DOI prefix, plus bare mentions in the text (article,
    download, project, collection and share URLs; ``10.6084/m9.figshare.<id>`` and
    institutional DOIs). Trailing slashes are stripped and duplicate rows
    dropped; ``figshare_url``, ``figshare_id`` and ``figshare_unsupported``
    (a private share link, which cannot be resolved) are added.
    """
    host_regex = _figshare_host_regex()
    doi_prefix_regex = _doi_prefix_regex()
    found_href = _url_rows(paper, f"{host_regex}|{doi_prefix_regex}")
    fs_bare_regex = (
        f"(?:https?://)?(?:[a-z0-9.-]+\\.)?(?:{host_regex})"
        "/(?:articles|ndownloader|projects|collections|s)/[A-Za-z0-9/_.-]*"
        "|(?:https?://)?(?:doi\\.org/)?10\\.6084/m9\\.figshare\\.[0-9]+(?:\\.v[0-9]+)?"
        # an institution's DOI can have a "/" in its suffix (UCL's 10.5522/04/14484084.v1, Ag Data
        # Commons' 10.15482/USDA.ADC/1529590), which cut the link at its second "/" before (#634)
        f"|(?:https?://)?(?:doi\\.org/)?(?:{doi_prefix_regex})/[A-Za-z0-9._-]+"
        "(?:/[A-Za-z0-9._-]+)?(?:\\.v[0-9]+)?"
    )
    other_fs = _link_matches(paper, fs_bare_regex, _figshare_prefilter())

    links = _collect_links([found_href, other_fs])
    links["figshare_url"] = links["href"]
    links["figshare_id"] = _string_series(_figshare_id(links["figshare_url"].tolist()))
    share = grepl(r"figshare\.com/s/[A-Za-z0-9]+", links["figshare_url"].tolist(), ignore_case=True)
    links["figshare_unsupported"] = pd.Series(
        [
            bool(s) and is_missing(i)
            for s, i in zip(share, links["figshare_id"].tolist(), strict=True)
        ],
        dtype=bool,
    )
    return links


@functools.cache
def _figshare_id_patterns() -> tuple[Any, ...]:
    host_regex = _figshare_host_regex()
    inst_prefix_regex = _escape_prefixes(
        p for p in FIGSHARE_DOI_PREFIX_HOSTS if p not in _FIGSHARE_DOI_LOOKUP_PREFIXES
    )
    patterns = (
        r"10\.6084/m9\.figshare\.([0-9]+)",
        f"(?:{host_regex})/articles/(?:dataset|[a-z]+)/[^/]+/([0-9]+)",
        f"(?:{host_regex})/articles/[^/]+/([0-9]+)",
        f"(?:{host_regex})/articles/([0-9]+)",
        # ndownloader.figshare.com/files/<n> is not read: <n> is the number of a file, not of
        # an article (metacheck 0.5). Such a link is a Figshare link that could not be resolved.
        # any number of sub-prefix segments before the id ("uct.", "k6.auckland.",
        # "shef.data.", UCL's "04/"); a letter after the digits means a hex code
        # (Adelaide's 5b581a5a151da), not an id whose first digits could be taken
        f"(?:{inst_prefix_regex})/(?:[a-z0-9]+[./])*([0-9]+)(?:\\.v[0-9]+)?(?:[^0-9a-z]|$)",
    )
    return tuple(compile_r(p, ignore_case=True, perl=True) for p in patterns)


def _figshare_id_one(url: str | None) -> str | None:
    if url is None:
        return None
    url = trimws(url)
    if url == "":
        return None
    if grepl("^[0-9]+$", url):
        return url
    for rx in _figshare_id_patterns():
        m = rx.search(url)
        if m is not None:
            return cast("str", m.group(1))
    return None


def _figshare_id(figshare_url: Any) -> Any:
    """Port of R/archive-figshare.R::.figshare_id(): article IDs from URLs or DOIs.

    Recognises bare numeric IDs, ``10.6084/m9.figshare.<id>[.vN]`` DOIs,
    ``/articles/[type/][slug/]<id>`` URLs on any Figshare host and institutional
    DOIs (the last all-digit segment). Project and share URLs, and a file's
    ``ndownloader.figshare.com/files/<n>`` (the number of a file, not of an
    article), have no article ID (``None``).
    A string gives a string, a sequence a list.
    """
    vals, scalar = _chr_values(figshare_url)
    out = [_figshare_id_one(v) for v in vals]
    return out[0] if scalar else out


@functools.cache
def _doi_lookup_rx() -> Any:
    prefixes = _escape_prefixes(_FIGSHARE_DOI_LOOKUP_FALLBACK_PREFIXES)
    return compile_r(
        f"((?:{prefixes})/[A-Za-z0-9._/-]+?)(?:\\.v[0-9]+)?(?:[^A-Za-z0-9._/-]|$)",
        ignore_case=True,
        perl=True,
    )


def _figshare_doi_lookup_doi(figshare_url: str | None) -> str | None:
    """Port of R/archive-figshare.R::.figshare_doi_lookup_doi(): the DOI to look up.

    The bare DOI (without a ``.vN`` version) in a URL or DOI under one of the
    prefixes whose article id must be looked up, e.g. ``10.7294/WSDX-AJ44``
    from ``https://doi.org/10.7294/WSDX-AJ44``; ``None`` for anything else.
    """
    if figshare_url is None or is_missing(figshare_url):
        return None
    m = _doi_lookup_rx().search(str(figshare_url))
    return cast("str", m.group(1)) if m is not None else None


def _figshare_doi_lookup(
    doi: str, host: str = "api.figshare.com", pb: Any = None, why: list[str] | None = None
) -> str | None:
    """Port of R/archive-figshare.R::.figshare_doi_lookup(): an article id from its DOI.

    Asks *host*'s ``/v2/articles?doi=<doi>`` (no token needed for a public
    article) and returns the first match's id, or ``None``. When the API did not
    answer, or refused, the reason is added to *why*.
    """
    from metacheck import http
    from metacheck.archives import _spinner, _tick

    with _spinner(pb) as bar:
        _tick(bar, f"* Resolving Figshare article id for DOI {doi}...")
        api_url = f"https://{host}/v2/articles?doi={_url_encode_reserved(doi)}"
        resp = _query(api_url, lambda req: _figshare_headers(req, host=host))
        if resp is None or resp.status_code != 200:
            if why is not None:
                why.append(http.unread_reason(resp))
            return None
        rec = _resp_json(resp)
        if not isinstance(rec, list) or not rec:
            return None
        return _json_chr(_empty_or(field(rec[0], "id"), None))


@functools.cache
def _project_rx() -> Any:
    return compile_r(
        f"(?:{_figshare_host_regex()})/projects/[^/]+/([0-9]+)/?$", ignore_case=True, perl=True
    )


def _figshare_project_id(figshare_url: Any) -> Any:
    """Port of R/archive-figshare.R::.figshare_project_id(): project IDs from project URLs.

    The trailing number of a ``<figshare host>/projects/<name>/<id>`` URL, else
    ``None``. A string gives a string, a sequence a list.
    """
    vals, scalar = _chr_values(figshare_url)
    rx = _project_rx()
    out: list[str | None] = []
    for v in vals:
        s = None if v is None else trimws(v)
        m = rx.search(s) if s else None
        out.append(m.group(1) if m else None)
    return out[0] if scalar else out


@functools.cache
def _collection_rxs() -> tuple[Any, Any]:
    return (
        compile_r(
            f"(?:{_figshare_host_regex()})/collections/[^/]+/([0-9]+)/?$",
            ignore_case=True,
            perl=True,
        ),
        compile_r(r"10\.6084/m9\.figshare\.c\.([0-9]+)", ignore_case=True, perl=True),
    )


def _figshare_collection_id(figshare_url: Any) -> Any:
    """Port of R/archive-figshare.R::.figshare_collection_id(): collection IDs.

    The trailing number of a ``<figshare host>/collections/<name>/<id>`` URL,
    or the ``<id>`` of a collection DOI ``10.6084/m9.figshare.c.<id>``; else
    ``None``. A string gives a string, a sequence a list.
    """
    vals, scalar = _chr_values(figshare_url)
    out: list[str | None] = []
    for v in vals:
        s = None if v is None else trimws(v)
        found = None
        if s:
            for rx in _collection_rxs():
                m = rx.search(s)
                if m is not None:
                    found = cast("str", m.group(1))
                    break
        out.append(found)
    return out[0] if scalar else out


def _figshare_group_articles(
    kind: str,
    group_id: Any,
    host: str = "api.figshare.com",
    pb: Any = None,
    why: list[str] | None = None,
) -> list[str]:
    """Port of R/archive-figshare.R::.figshare_group_articles() (metacheck 0.5, A2-14): the
    article IDs of a project (*kind* "project") or a collection ("collection").

    Pages through the public ``/v2/<kind>s/<id>/articles`` endpoint (100 per page) and
    returns the unique article IDs; warns when the project or collection cannot be read, and
    adds the reason (:func:`metacheck.http.unread_reason`) to *why*.
    (``.figshare_project_articles()`` and ``.figshare_collection_articles()`` before.)
    """
    return _bundle_articles(f"{kind}s", kind, group_id, host, pb, why)


def _bundle_articles(
    path: str, label: str, bundle_id: Any, host: str, pb: Any, why: list[str] | None = None
) -> list[str]:
    """The article IDs of a project or collection (``/v2/<path>/<id>/articles``)."""
    from metacheck import http
    from metacheck.archives import _spinner

    with _spinner(pb):
        all_ids: list[str] = []
        page = 1
        while True:
            api_url = (
                f"https://{host}/v2/{path}/{_paste(bundle_id)}/articles?page={page}&page_size=100"
            )
            resp = _query(api_url, lambda req: _figshare_headers(req, host=host))
            if resp is None or resp.status_code != 200:
                if not all_ids:
                    reason = http.unread_reason(resp)
                    http.unread_warning(
                        f"Figshare {label} {_paste(bundle_id)}", reason, host, stacklevel=3
                    )
                    if why is not None:
                        why.append(reason)
                break
            rec = _resp_json(resp)
            if rec is None or (isinstance(rec, list | dict) and len(rec) == 0):
                break
            items = _elements(rec)
            ids = [_json_chr(_empty_or(field(a, "id"), None)) for a in items]
            all_ids.extend(i for i in ids if i is not None)
            if len(items) < 100:
                break
            page += 1
        return list(dict.fromkeys(all_ids))


def _figshare_related(rec: Any) -> str | None:
    """The works a record belongs to: its ``resource_doi`` and ``related_materials``."""
    rd = _empty_or(field(rec, "resource_doi"), "")
    v: list[str] = []
    if rd not in ("", None):
        v.append(f"IsSupplementTo:{rd}")
    for m in _elements(_empty_or(field(rec, "related_materials"), [])):
        i = _empty_or(field(m, "identifier"), "")
        if i not in ("", None):
            v.append(f"{_empty_or(field(m, 'relation'), 'related')}:{i}")
    return " | ".join(dict.fromkeys(v)) if v else None


#: R: ``.figshare_info_cols``, the columns of an article that was read and their kinds (also
#: given, empty, when no article of a call could be read; .info_same_columns())
FIGSHARE_INFO_COLS: dict[str, str] = {
    "title": "character",
    "doi": "character",
    "publication_date": "character",
    "updated_date": "character",
    "authors": "list",
    "orcids": "character",
    "resource_type": "character",
    "description": "character",
    "related": "character",
    "license": "character",
    "files": "list",
}


def figshare_info(
    figshare_url: Any,
    id_col: int | str = 1,
    host: str = "api.figshare.com",
    pb: Any = None,
    cache: bool = False,
) -> pd.DataFrame:
    """Port of R/archive-figshare.R::figshare_info(): look up Figshare articles.

    *figshare_url* is a URL/DOI/ID, a sequence of them, or a table whose
    *id_col* (1-based position or name) holds them (e.g. from
    :func:`figshare_links`). A project or collection URL is expanded into one
    row per article it contains. Each article is fetched from *host*'s API (with
    *cache*, from the on-disk listing cache when possible); the input rows
    are returned with ``figshare_id`` and the article's ``title``, ``doi``,
    ``publication_date``, ``updated_date``, ``authors``, ``license`` and
    ``files`` (or ``error``) added.
    """
    from metacheck._r import as_character, bind_rows
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.info_cache import (
        _info_error_col,
        _info_same_columns,
        _repo_info_cache_get,
        _repo_info_cache_put,
        _repo_info_ok,
    )
    from metacheck.utils import left_join, online

    if not online(host):
        raise ConnectionError(f"{host} seems to be offline")

    if not isinstance(figshare_url, pd.DataFrame) and figshare_url is not None:
        # a vector of links is read as text (R: as.character()), so a numeric id is "18093368"
        vals = list(figshare_url) if isinstance(figshare_url, list | tuple | pd.Series) else None
        if vals is not None:
            figshare_url = [
                v if isinstance(v, str) or is_missing(v) else as_character(v) for v in vals
            ]
        elif not isinstance(figshare_url, str) and not is_missing(figshare_url):
            figshare_url = as_character(figshare_url)

    with _spinner(pb, "Figshare Retrieve") as bar:
        table = _info_table(figshare_url, id_col, "figshare_url", ("figshare_id",))
        urls = table["figshare_url"].tolist()
        ids = pd.DataFrame(
            {
                "figshare_url": table["figshare_url"].to_numpy(),
                "figshare_id": _string_series(_figshare_id(urls)),
            }
        )
        if all(isinstance(v, str) or is_missing(v) for v in urls):
            ids["figshare_url"] = ids["figshare_url"].astype("string")
        ids = ids.drop_duplicates()
        ids = ids[ids["figshare_url"].notna().to_numpy()].reset_index(drop=True)

        # why a link's articles could not be looked up, by link: such a link has no record of its
        # own to carry the reason (#974)
        unread: dict[str, str] = {}

        def finish(data: pd.DataFrame) -> pd.DataFrame:
            if not unread:
                return data
            data = _info_error_col(data)
            data["error"] = pd.Series(
                [
                    unread.get(u) if is_missing(e) and is_missing(i) else e
                    for u, i, e in zip(
                        data["figshare_url"], data["figshare_id"], data["error"], strict=True
                    )
                ],
                index=data.index,
                dtype="string",
            )
            return data

        # a project or collection URL has no article id of its own: it becomes
        # one row per article it contains (projects first, then collections)
        ids = _expand_bundles(
            ids,
            _figshare_project_id,
            functools.partial(_figshare_group_articles, "project"),
            host,
            bar,
            unread,
        )
        ids = _expand_bundles(
            ids,
            _figshare_collection_id,
            functools.partial(_figshare_group_articles, "collection"),
            host,
            bar,
            unread,
        )
        # a DOI whose suffix holds no article id (VTechData, USDA Ag Data
        # Commons, Adelaide's hex codes) is looked up through the API
        ids = _expand_bundles(
            ids,
            lambda urls: [_figshare_doi_lookup_doi(u) for u in urls],
            _doi_lookup_articles,
            host,
            bar,
            unread,
        )

        valid_ids = list(dict.fromkeys(v for v in ids["figshare_id"].tolist() if not is_missing(v)))
        if not valid_ids:
            _tick(bar, "No valid Figshare links")
            return finish(left_join(table, ids, by="figshare_url"))

        nv = len(valid_ids)
        _tick(bar, f"Starting Figshare retrieval for {nv} article{'' if nv == 1 else 's'}...")
        from metacheck.archives._parallel import map_ordered

        def _fetch_one(fid: Any) -> Any:
            ckey = f"{host} {fid}"
            cached = (
                _repo_info_cache_get("figshare", ckey, need=["related"]) if cache is True else None
            )
            if cached is not None:
                return cached
            got = _figshare_info(fid, host=host, pb=bar)
            if cache is True and _repo_info_ok(got):
                _repo_info_cache_put("figshare", ckey, got)
            return got

        id_info = map_ordered(_fetch_one, valid_ids)

        info = _info_error_col(bind_rows(id_info))
        info = _info_same_columns(info, FIGSHARE_INFO_COLS)
        data = left_join(table, ids, by="figshare_url")
        data = finish(left_join(data, info, by="figshare_id", suffix=("", ".figshare")))
        _tick(bar, "...Figshare retrieval complete!")
        return data


def _doi_lookup_articles(
    doi: str, host: str = "api.figshare.com", pb: Any = None, why: list[str] | None = None
) -> list[str]:
    """:func:`_figshare_doi_lookup` as a one-article (or empty) list for :func:`_expand_bundles`."""
    fid = _figshare_doi_lookup(doi, host=host, pb=pb, why=why)
    return [] if fid is None else [fid]


def _expand_bundles(
    ids: pd.DataFrame,
    bundle_id: Callable[[Any], Any],
    articles: Callable[..., list[str]],
    host: str,
    bar: Any,
    unread: dict[str, str],
) -> pd.DataFrame:
    """Replace the id-less rows of project (or collection) URLs by their articles.

    *ids* has ``figshare_url`` and ``figshare_id``; each row without an id
    whose URL *bundle_id* recognises becomes one row per article *articles*
    lists for it. A URL listing no articles keeps its id-less row; when they could not be
    looked up, *unread* gets the reason.
    """
    from metacheck._r import bind_rows

    unresolved = ids["figshare_id"].isna().to_numpy()
    if not unresolved.any():
        return ids
    urls = ids["figshare_url"][unresolved].tolist()
    rows = []
    for url, bid in zip(urls, bundle_id(urls), strict=True):
        if bid is None:
            continue
        why: list[str] = []
        article_ids = articles(bid, host=host, pb=bar, why=why)
        if why:
            unread[url] = why[0]
        if article_ids:
            rows.append((url, article_ids))
    if not rows:
        return ids
    expanded = list(dict.fromkeys(url for url, _ in rows))
    drop = ids["figshare_url"].isin(expanded).to_numpy() & ids["figshare_id"].isna().to_numpy()
    extra = pd.DataFrame(
        {
            "figshare_url": [url for url, arts in rows for _ in arts],
            "figshare_id": _string_series([a for _, arts in rows for a in arts]),
        }
    ).astype({"figshare_url": ids["figshare_url"].dtype})
    return bind_rows([ids[~drop], extra]).drop_duplicates().reset_index(drop=True)


def _figshare_info(
    figshare_id: Any, host: str = "api.figshare.com", pb: Any = None
) -> pd.DataFrame:
    """Port of R/archive-figshare.R::.figshare_info(): one article.

    Returns a one-row table: ``figshare_id`` and either ``error``
    (``"unfound"``, with a warning, ``"parse_error"``, or ``"empty_response"``, with a warning: a
    200 answer without the record's title, DOI and files) or the article's metadata and ``files``.
    """
    from metacheck import http
    from metacheck.archives import _spinner, _tick

    with _spinner(pb) as bar:
        _tick(bar, f"* Retrieving info from Figshare article {_paste(figshare_id)}...")
        fid = _json_chr(figshare_id) if not isinstance(figshare_id, str) else figshare_id
        obj: dict[str, pd.Series] = {"figshare_id": _cell(fid)}
        api_url = f"https://{host}/v2/articles/{_paste(figshare_id)}"
        resp = _query(api_url, lambda req: _figshare_headers(req, host=host))
        if resp is None or resp.status_code != 200:
            reason = http.unread_reason(resp)
            http.unread_warning(_paste(figshare_id), reason, host)
            obj["error"] = _cell(reason)
            return pd.DataFrame(obj)
        rec = _resp_json(resp)
        if rec is None:
            obj["error"] = _cell("parse_error")
            return pd.DataFrame(obj)
        # A 200 answer without the record's title, DOI and files is a failed lookup, not an empty
        # record: 4TU answered so for 10.4121/14199176 on 2026-11-20, the empty listing was saved
        # in the cache, and the paper had no data or code in every later run, while the record has
        # 6 files (metacheck #711)
        rec_files = field(rec, "files")
        if (
            not _empty_or(field(rec, "title"), "")
            and not _empty_or(field(rec, "doi"), "")
            and not (rec_files is not None and len(rec_files) > 0)
        ):
            warnings.warn(
                f"{_paste(figshare_id)}: {host} answered without the record's title, DOI or files",
                stacklevel=2,
            )
            obj["error"] = _cell("empty_response")
            return pd.DataFrame(obj)

        authors_field = field(rec, "authors")
        authors = (
            [_chr_elt(_empty_or(field(a, "full_name"), None)) for a in _elements(authors_field)]
            if isinstance(authors_field, list | dict)
            else []
        )
        files = field(rec, "files")
        obj["title"] = _field_cell(_empty_or(field(rec, "title"), None))
        obj["doi"] = _field_cell(_empty_or(field(rec, "doi"), None))
        obj["publication_date"] = _field_cell(_empty_or(field(rec, "published_date"), None))
        obj["updated_date"] = _field_cell(_empty_or(field(rec, "modified_date"), None))
        obj["authors"] = _list_cell(authors)
        # who made it (ORCID iDs), what kind of record it is ("dataset", "software", "preprint",
        # "journal contribution"), what it says, and the article it belongs to (resource_doi):
        # they tell the paper's own deposit from one it reuses (#634), and come in this same
        # answer
        obj["orcids"] = _cell(
            _meta_orcids([field(a, "orcid_id") for a in _elements(authors_field or [])])
        )
        obj["resource_type"] = _cell(_empty_or(field(rec, "defined_type_name"), None))
        obj["description"] = _cell(_meta_text(_empty_or(field(rec, "description"), "")))
        obj["related"] = _cell(_figshare_related(rec))
        # a plain-string licence is the licence name (metacheck's `license$name`
        # fails on it: U34)
        licence = field_or_value(field(rec, "license"), "name")
        obj["license"] = _field_cell(_empty_or(licence, None))
        obj["files"] = _list_cell(_article_files(rec, files, figshare_id, host))
        return pd.DataFrame(obj)


def _article_files(rec: Any, files: Any, figshare_id: Any, host: str) -> Any:
    """An article's file entries, complete and each with its ``path``.

    Figshare documents the article's ``files`` as "up to 10" files; when the
    listed sizes add up to less than the article's ``size`` (the total of all
    its files), the full list comes from the paged files endpoint. Each entry
    gets ``path``: its folder from the article's ``folder_structure`` (file id
    -> folder) and its name, so that files in folders keep their place and
    same-named files in different folders stay apart. A listing given as an
    object keeps its keys.
    """
    if not isinstance(files, list | dict):
        return [] if files is None else files
    entries = _elements(files)
    sizes = (_as_numeric(_empty_or(field(f, "size"), None)) for f in entries)
    listed = sum(n for n in sizes if not math.isnan(n))
    total = _as_numeric(_empty_or(field(rec, "size"), None))
    if not math.isnan(total) and listed < total:
        everything = _figshare_article_files(figshare_id, host=host)
        if everything is not None and len(everything) > len(entries):
            files = everything
    folders = field(rec, "folder_structure")
    if not isinstance(folders, dict):
        folders = {}

    def with_path(f: Any) -> Any:
        if not isinstance(f, dict):
            return f
        folder = folders.get(_json_chr(_empty_or(field(f, "id"), None)) or "")
        return {**f, "path": _repo_file_path(_empty_or(field(f, "name"), None), folder)}

    if isinstance(files, dict):
        return {k: with_path(f) for k, f in files.items()}
    return [with_path(f) for f in files]


def _repo_file_path(name: Any, folder: Any = "") -> str | None:
    """Port of R/archive-figshare.R::.repo_file_path(): ``<folder>/<name>``.

    Just the name when the folder is empty or missing. The folder becomes part
    of a path written to disk, so its "", "." and ".." segments are dropped.
    """
    if not isinstance(name, str):
        return None
    folder = folder if isinstance(folder, str) else ""
    parts = [p for p in re.split(r"[/\\]", folder) if p not in ("", ".", "..")]
    return "/".join([*parts, name])


def _figshare_article_files(
    figshare_id: Any,
    host: str = "api.figshare.com",
    page_size: int = 1000,
    max_pages: int = 50,
) -> list[Any] | None:
    """Port of R/archive-figshare.R::.figshare_article_files(): every file of an article.

    Pages through ``/v2/articles/<id>/files`` (a page shorter than
    *page_size* is the last), a second apart as Figshare asks. ``None`` when
    the endpoint cannot be read at all.
    """
    from metacheck import http

    out: list[Any] = []
    for page in range(1, max_pages + 1):
        if page > 1:
            http.sleep(1)
        api_url = (
            f"https://{host}/v2/articles/{_paste(figshare_id)}/files"
            f"?page={page}&page_size={page_size}"
        )
        resp = _query(api_url, lambda req: _figshare_headers(req, host=host))
        batch = _resp_json(resp) if resp is not None and resp.status_code == 200 else None
        if not isinstance(batch, list):
            return out or None
        out.extend(batch)
        if len(batch) < page_size:
            break
    return out


def _figshare_headers(req: dict[str, Any], host: str = "api.figshare.com") -> dict[str, Any]:  # noqa: ARG001
    """Port of R/archive-figshare.R::.figshare_headers(): Figshare request headers.

    Adds ``User-Agent: metacheck`` and, when a token is set
    (:func:`figshare_pat`), ``Authorization: token <pat>`` to a request spec.
    *host* is accepted for a uniform signature (R does not use it either).
    """
    spec = dict(req)
    headers = dict(spec.get("headers") or {})
    headers["User-Agent"] = "metacheck"
    try:
        pat = figshare_pat()
    except Exception:
        pat = ""
    if pat:
        headers["Authorization"] = f"token {pat}"
    spec["headers"] = headers
    return spec


def figshare_pat(pat: str | None = None) -> str:
    """Port of R/archive-figshare.R::figshare_pat(): get or set a Figshare API token.

    Without *pat*, returns the token set this session, else the
    ``FIGSHARE_PAT`` environment variable, else ``""``. A token is optional:
    it unlocks private articles, but does not raise any request limit (Figshare
    documents no automatic rate limiting and asks for at most one request a
    second either way).
    """
    return _figshare_pat(pat)


def _figshare_pat(pat: Any = None) -> str:
    """Port of R/archive-figshare.R::.figshare_pat()."""
    from metacheck.utils import get_option, options

    if pat is None:
        value = get_option("metacheck.figshare.pat")
        return value if value is not None else os.environ.get("FIGSHARE_PAT", "")
    if not isinstance(pat, str):
        raise ValueError("Set figshare_pat with a single string containing your Figshare token")
    options({"metacheck.figshare.pat": pat})
    return pat


_FILE_COLUMNS = (
    "folder",
    "figshare_id",
    "id",
    "key",
    "path",
    "size",
    "size_on_disk",
    "checksum",
    "checksum_ok",
    "self",
    "downloaded",
    "extracted",
)


def figshare_file_download(
    figshare_id: Any,
    download_to: str = ".",
    max_file_size: float | None = 100,
    max_download_size: float | None = 500,
    unzip_types: Any = None,
    host: str = "api.figshare.com",
    pb: Any = None,
) -> pd.DataFrame | None:
    """Port of R/archive-figshare.R::figshare_file_download(): download an article's files.

    *figshare_id* is an article ID, URL or DOI, or a sequence of them. Creates
    a ``figshare_<id>`` folder under *download_to* (``_1``, ``_2``... when it
    exists) and downloads each file into it. Files over *max_file_size* MB
    (default 100) are skipped, and the largest files are left out until the total
    is under *max_download_size* MB (default 500; ``None``/``inf``: no limit), so
    the smallest are kept while they fit, as in
    :func:`~metacheck.archives.download.download_repo_files`. Zips are downloaded
    whole unless *unzip_types* names file categories to extract from them.
    Returns the file table (``None`` when the article lists no files);
    files left out by the size limits have ``downloaded = False`` (when all
    are, no folder is made and ``folder`` is missing), and files that did
    not arrive intact have ``downloaded = False`` and are warned about.
    """
    from metacheck.archives import _spinner, _tick

    if host == "data.4tu.nl":
        # 4TU ids (numeric or uuid) resolve as 4TU ids: .figshare_id() knows no
        # uuid, so metacheck silently downloads nothing for one (U41)
        from metacheck.archives.fourtu import _researchdata4tu_id

        resolved = _researchdata4tu_id(figshare_id)
    else:
        resolved = _figshare_id(figshare_id)
    ids = list(dict.fromkeys(i for i in _as_list(resolved) if i is not None))
    if not ids:
        return None

    with _spinner(pb, "Figshare File Download") as bar:
        if len(ids) > 1:
            n = len(ids)
            return _download_many(
                ids,
                lambda x: figshare_file_download(
                    x,
                    download_to=download_to,
                    max_file_size=max_file_size,
                    max_download_size=max_download_size,
                    unzip_types=unzip_types,
                    host=host,
                    pb=bar,
                ),
                lambda x: x,
                bar,
                f"Starting downloads for {n} Figshare article{'' if n == 1 else 's'}...\n",
                f"...Completed downloads for {n} Figshare article{'' if n == 1 else 's'}",
            )

        fid = ids[0]
        _tick(bar, f"Starting retrieval for Figshare article {fid}")
        contents = _figshare_info(fid, host=host, pb=bar)
        files_list: Any = []
        if "files" in contents.columns and len(contents) > 0:
            files_list = contents["files"].iloc[0]
        if files_list is None or len(files_list) == 0:
            _tick(bar, f"- {fid} contained no files")
            return None

        rows = [
            {
                "id": _json_chr(_empty_or(field(x, "id"), None)),
                "key": _empty_or(field(x, "name"), None),
                "size": _as_numeric(_empty_or(field(x, "size"), None)),
                "checksum": _empty_or(field(x, "computed_md5"), None),
                "self": _empty_or(field(x, "download_url"), None),
                # saved under its folder in the article (the bare name for a
                # top-level file, or for an entry cached before paths existed)
                "rel": _empty_or(field(x, "path"), _empty_or(field(x, "name"), None)),
            }
            for x in _elements(files_list)
        ]
        files = _file_frame(rows, typed=False)
        files["rel"] = _string_series([r["rel"] for r in rows])
        if len(files) == 0:
            from metacheck.archives import _message

            _message("- ", fid, " contained no files")
            return None

        done = _download_file_table(
            files,
            ident=fid,
            folder_name=f"figshare_{fid}",
            download_to=download_to,
            max_file_size=max_file_size,
            max_download_size=max_download_size,
            unzip_types=unzip_types,
            pb=bar,
            headers=_figshare_headers,
            zip_members=lambda *a, **k: _download._archive_zip_members(*a, **k),
            verify=lambda f, to: _download._archive_verify_downloads(f, to),
            what="Figshare article",
        )
        if done is None:
            return None
        files, folder = done
        return _finish_file_table(files, folder, {"figshare_id": fid}, _FILE_COLUMNS)


def _as_list(x: Any) -> list[Any]:
    return x if isinstance(x, list) else [x]
