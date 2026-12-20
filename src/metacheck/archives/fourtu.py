"""4TU.ResearchData (port of ``R/archive-4tu.R``).

4TU.ResearchData runs Djehuty, a backward-compatible implementation of the
Figshare v2 API, so this module holds link detection and id extraction
(``10.4121`` DOIs and ``data.4tu.nl`` URLs; the uuid of a legacy
``10.4121/uuid:`` DOI is resolved to the article's numeric id through doi.org's
handle API) and thin wrappers around the Figshare port called with
``host = "data.4tu.nl"``.
"""

from __future__ import annotations

import os
from typing import Any

import pandas as pd

from metacheck._values import is_missing

__all__ = [
    "researchdata4tu_file_download",
    "researchdata4tu_info",
    "researchdata4tu_links",
    "researchdata4tu_pat",
]

_HOST = "data.4tu.nl"

# the bare uuid comes before the numeric id: metacheck tries 10.4121/([0-9]+)
# first, so 10.4121/7f866e02-... gave the id "7" (U41)
_ID_PATTERNS = (
    r"10\.4121/uuid:([0-9a-f-]{36})",
    r"10\.4121/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    r"data\.4tu\.nl/datasets/([0-9a-f-]{36})",
    # Guard the end of a numeric DOI (with an atomic version suffix) so neither
    # a truncated hex UUID starting with digits ("10.4121/6ec9e536-afd3-") nor
    # a malformed version suffix ("10.4121/123.v1-extra", "10.4121/123.vXYZ")
    # falls back to a prefix numeric ID
    r"10\.4121/([0-9]+)(?>\.v[0-9]+)?(?![0-9a-z_-])(?!\.v)",
    # figshare-style article URLs: articles/<id>, articles/_/<id>/<version> and
    # articles/<type>/<title>/<id>/<version> (metacheck knows only the dataset type)
    r"data\.4tu\.nl/articles/(?:_/|[a-z_]+/[^/?#\s]+/)?([0-9]+)(?![^/?#\s])",
)


def researchdata4tu_links(paper: Any) -> pd.DataFrame:
    """Port of R/archive-4tu.R::researchdata4tu_links(): 4TU.ResearchData links in papers.

    Hyperlinks from the paper's (or paper list's) ``url`` table mentioning
    ``data.4tu.nl`` or ``10.4121/``, plus bare article/dataset URLs and DOIs
    in the text. Trailing slashes are stripped and duplicate rows dropped;
    ``researchdata4tu_url`` and ``researchdata4tu_id`` columns are added.
    """
    from metacheck.archives.dataone import _scan_links
    from metacheck.archives.dataverse import _collect_links, _string_series, _url_rows

    found_href = _url_rows(paper, r"data\.4tu\.nl|10\.4121/")
    bare = (
        r"(?:https?://)?(?:www\.)?data\.4tu\.nl/(?:articles|datasets)/"
        r"[A-Za-z0-9/_.-]*"
        r"|(?:https?://)?(?:doi\.org/)?10\.4121/(?:uuid:)?(?>[A-Za-z0-9-]+)(?>\.v[0-9]+)?(?![A-Za-z0-9_-])(?!\.v)"
    )
    other = _scan_links(paper, bare, ["data.4tu.nl/", "10.4121/"])
    links = _collect_links([found_href, other])
    links["researchdata4tu_url"] = links["href"]
    links["researchdata4tu_id"] = _string_series(
        [_researchdata4tu_id_one(u) for u in links["href"].tolist()]
    )
    return links


#: An id as it is: digits, or a bare uuid (metacheck takes only digits, so a
#: uuid it resolved itself is not an id the second time round: U41).
_BARE_ID = "^([0-9]+|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})$"


def _researchdata4tu_id_one(x: Any) -> str | None:
    from metacheck.archives.reshare import _id_one

    return _id_one(x, _BARE_ID, _ID_PATTERNS)


def _researchdata4tu_id(researchdata4tu_url: Any) -> Any:
    """Port of R/archive-4tu.R::.researchdata4tu_id(): article ids from URLs or DOIs.

    A digits-only value or a bare uuid is an id; otherwise the numeric id or uuid is taken
    from a ``10.4121`` DOI (the version suffix is dropped) or a
    ``data.4tu.nl`` URL; ``None`` where there is none. A string gives a
    string, a sequence a list.
    """
    from metacheck.archives.dataone import _map

    return _map(researchdata4tu_url, _researchdata4tu_id_one)


_UUID = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
#: the numeric id at the end of a data.4tu.nl article URL
#: (".../articles/_/12675218/1", ".../articles/dataset/<name>/12675218")
_ARTICLE_ID = r"data\.4tu\.nl/articles/.*?([0-9]+)(?:/[0-9]+)?/?$"


def _researchdata4tu_resolve_uuid(uuid: str) -> str:
    """Port of R/archive-4tu.R::.researchdata4tu_resolve_uuid(): a uuid's numeric id.

    The uuid of a legacy ``10.4121/uuid:<uuid>`` DOI is not an id
    data.4tu.nl's ``v2/articles/<id>`` accepts ("This resource does not
    exist."), so it is resolved to the numeric id in the URL the DOI is
    registered to, read from doi.org's handle API
    (``https://data.4tu.nl/articles/_/12675218/1``) without loading that
    page. The uuid itself when that fails.
    """
    from metacheck._r import regexec
    from metacheck.archives.dspace7 import _handle_registered_url

    resolved, _ = _handle_registered_url(f"10.4121/uuid:{uuid}")
    if resolved is None:
        return uuid
    groups = regexec(_ARTICLE_ID, resolved, perl=True, ignore_case=True)
    return str(groups[1]) if len(groups) >= 2 else uuid


def _resolve_if_uuid(x: Any, source: Any) -> Any:
    """An id as it is; the uuid of a ``uuid:`` DOI (*source*) resolved by
    :func:`_researchdata4tu_resolve_uuid`.

    A bare uuid (``10.4121/<uuid>``, ``data.4tu.nl/datasets/<uuid>``) is the
    record's own uuid, which ``v2/articles/<uuid>`` accepts as it is; the
    DOI built from it (``10.4121/uuid:<uuid>``) does not exist.
    """
    from metacheck._r import grepl

    if is_missing(x) or not grepl(_UUID, str(x), ignore_case=True):
        return x
    if is_missing(source) or "uuid:" not in str(source).lower():
        return x
    return _researchdata4tu_resolve_uuid(str(x))


def researchdata4tu_info(
    researchdata4tu_url: Any, id_col: int | str = 1, pb: Any = None, cache: bool = False
) -> pd.DataFrame:
    """Port of R/archive-4tu.R::researchdata4tu_info(): look up 4TU.ResearchData articles.

    See :func:`_researchdata4tu_info_all`. The requests send the 4TU.ResearchData token
    (:func:`researchdata4tu_pat`), never the Figshare one: ``_figshare_info()`` sends the token
    ``figshare_pat()`` returns, so it is set to the 4TU token for the call, as in
    :func:`researchdata4tu_file_download` (metacheck 0.5, A2-2).
    """
    from metacheck.utils import local_options

    with local_options({"metacheck.figshare.pat": _researchdata4tu_pat()}):
        return _researchdata4tu_info_all(researchdata4tu_url, id_col=id_col, pb=pb, cache=cache)


def _researchdata4tu_info_all(
    researchdata4tu_url: Any, id_col: int | str = 1, pb: Any = None, cache: bool = False
) -> pd.DataFrame:
    """The body of :func:`researchdata4tu_info`.

    *researchdata4tu_url* is a URL/DOI/id, a sequence of them, or a table
    whose *id_col* (1-based position or name) holds them (e.g. from
    :func:`researchdata4tu_links`). Each
    article is fetched from ``data.4tu.nl``'s Figshare-compatible API (with
    *cache*, from the on-disk listing cache shared with
    ``figshare_info(host = "data.4tu.nl")``); the rows are returned with
    ``researchdata4tu_id`` and the article's ``title``, ``doi``,
    ``publication_date``, ``updated_date``, ``authors``, ``license`` and
    ``files`` (or ``error``) added.
    """
    from metacheck._r import bind_rows
    from metacheck.archives import _spinner, _tick
    from metacheck.archives.dataverse import _info_table, _string_series
    from metacheck.archives.figshare import _figshare_info
    from metacheck.archives.psycharchives import _cached
    from metacheck.utils import left_join, online

    if researchdata4tu_url is None:
        # R: data.frame(researchdata4tu_url = NULL) has no columns, so the final
        # left_join() by "researchdata4tu_url" fails (after the online() check)
        if not online(_HOST):
            raise ConnectionError("data.4tu.nl seems to be offline")
        raise ValueError(
            "Join columns in `x` must be present in the data.\n"
            "✖ Problem with `researchdata4tu_url`."
        )
    # a table keeps its columns and a vector is de-duplicated without NA, as in
    # the other *_info() functions (metacheck keeps only the id column of a
    # table, and a vector with an NA fails: U33)
    table = _info_table(researchdata4tu_url, id_col, "researchdata4tu_url", ("researchdata4tu_id",))
    raw = [None if is_missing(v) else v for v in table["researchdata4tu_url"].tolist()]

    if not online(_HOST):
        raise ConnectionError("data.4tu.nl seems to be offline")

    with _spinner(pb, "4TU.ResearchData Retrieve") as bar:
        ids = pd.DataFrame(
            {
                "researchdata4tu_url": table["researchdata4tu_url"].to_numpy(),
                "researchdata4tu_id": _string_series([_researchdata4tu_id_one(u) for u in raw]),
            }
        ).astype({"researchdata4tu_url": table["researchdata4tu_url"].dtype})
        ids = ids.drop_duplicates()
        ids = ids[ids["researchdata4tu_url"].notna().to_numpy()].reset_index(drop=True)
        # the uuid of a uuid: DOI is not an id v2/articles/<id> accepts:
        # resolved to the article's numeric id first, so the joins and cache
        # keys use it
        ids["researchdata4tu_id"] = _string_series(
            [
                _resolve_if_uuid(v, u)
                for v, u in zip(
                    ids["researchdata4tu_id"].tolist(),
                    ids["researchdata4tu_url"].tolist(),
                    strict=True,
                )
            ]
        )
        valid = list(
            dict.fromkeys(v for v in ids["researchdata4tu_id"].tolist() if not is_missing(v))
        )

        if not valid:
            _tick(bar, "No valid 4TU.ResearchData links")
            return left_join(table, ids, by="researchdata4tu_url")

        nv = len(valid)
        _tick(
            bar,
            f"Starting 4TU.ResearchData retrieval for {nv} article{'' if nv == 1 else 's'}...",
        )

        def _fetch_one(v: str) -> Any:
            return _cached(
                "figshare",
                f"{_HOST} {v}",
                cache,
                lambda: _figshare_info(v, host=_HOST, pb=bar),
                need=["related"],
            )

        if len(valid) > 1:
            from metacheck.archives._parallel import map_ordered

            id_info = map_ordered(_fetch_one, valid)
        else:
            id_info = [_fetch_one(v) for v in valid]
        from metacheck.archives.figshare import FIGSHARE_INFO_COLS
        from metacheck.archives.info_cache import _info_same_columns

        info = bind_rows(id_info).rename(columns={"figshare_id": "researchdata4tu_id"})
        # when no article was read, the columns of a read article, empty
        info = _info_same_columns(info, FIGSHARE_INFO_COLS)
        data = left_join(table, ids, by="researchdata4tu_url")
        data = left_join(data, info, by="researchdata4tu_id", suffix=("", ".researchdata4tu"))
        _tick(bar, "...4TU.ResearchData retrieval complete!")
        return data


def researchdata4tu_pat(pat: str | None = None) -> str:
    """Port of R/archive-4tu.R::researchdata4tu_pat(): get or set a 4TU.ResearchData token.

    Without *pat*, returns the token set this session, else the
    ``RESEARCHDATA4TU_PAT`` environment variable, else ``""``. A token is
    optional (it raises rate limits and unlocks private articles); it is
    separate from :func:`figshare_pat`.
    """
    return _researchdata4tu_pat(pat)


def _researchdata4tu_pat(pat: Any = None) -> str:
    """Port of R/archive-4tu.R::.researchdata4tu_pat()."""
    from metacheck.utils import get_option, options

    opt = "metacheck.researchdata4tu.pat"
    if pat is None:
        value = get_option(opt)
        return value if value is not None else os.environ.get("RESEARCHDATA4TU_PAT", "")
    if not isinstance(pat, str):
        raise ValueError(
            "Set researchdata4tu_pat with a single string containing your 4TU.ResearchData token"
        )
    options({opt: pat})
    return pat


def researchdata4tu_file_download(
    researchdata4tu_id: Any,
    download_to: str = ".",
    max_file_size: float | None = 100,
    max_download_size: float | None = 500,
    unzip_types: Any = None,
    pb: Any = None,
) -> pd.DataFrame | None:
    """Port of R/archive-4tu.R::researchdata4tu_file_download(): download an article's files.

    :func:`figshare_file_download` with ``host = "data.4tu.nl"``, authenticated
    with :func:`researchdata4tu_pat` rather than :func:`figshare_pat`; the
    ``figshare_id`` column of the result is named ``researchdata4tu_id``.
    Articles known only by their uuid are downloaded too (metacheck at the pin
    re-resolves the ids as Figshare ids, which drops them: U41); the uuid of
    a legacy ``uuid:`` DOI by the numeric id it resolves to, as in
    :func:`researchdata4tu_info`.
    """
    from metacheck.archives.dataverse import _as_values
    from metacheck.archives.figshare import figshare_file_download
    from metacheck.utils import local_options

    sources, _ = _as_values(researchdata4tu_id)
    resolved = (_resolve_if_uuid(_researchdata4tu_id_one(v), v) for v in sources)
    ids = list(dict.fromkeys(i for i in resolved if i is not None))
    if not ids:
        return None
    with local_options({"metacheck.figshare.pat": _researchdata4tu_pat()}):
        dl = figshare_file_download(
            ids,
            download_to=download_to,
            max_file_size=max_file_size,
            max_download_size=max_download_size,
            unzip_types=unzip_types,
            pb=pb,
            host=_HOST,
        )
    if dl is not None and "figshare_id" in dl.columns:
        dl = dl.rename(columns={"figshare_id": "researchdata4tu_id"})
    return dl
