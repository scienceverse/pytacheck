"""Research-data archives: finding repository links in papers and querying them.

Ports of metacheck's ``R/archive-*.R``, ``R/repo-*.R`` and ``R/cache.R``.
Each archive has a ``<host>_links(paper)`` function that finds its links in a
paper's URL table (and, for some hosts, bare mentions in the text) and a
``<host>_info()`` function that queries the host's API through
:mod:`metacheck.http`.

Public names are resolved lazily so importing this package stays cheap.
Shared private helpers used by every archive port live here:
:func:`_message` (metacheck's ``message()``), :func:`_tick` (a progress
bar's ``pb$tick(0, list(what = ...))``) and :func:`_spinner` (the
``if (is.null(pb)) pb <- pb(NA, "(:spin) :what")`` idiom).
"""

from __future__ import annotations

import contextlib
import importlib
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd

# public name -> defining module
_EXPORTS: dict[str, str] = {
    "aspredicted_info": "metacheck.archives.aspredicted",
    "aspredicted_links": "metacheck.archives.aspredicted",
    "local_files": "metacheck.archives.local",
    "metacheck_cache_info": "metacheck.archives.cache",
    "osf_api_check": "metacheck.archives.osf",
    "osf_cache_clear": "metacheck.archives.osf",
    "osf_check_id": "metacheck.archives.osf",
    "osf_delay": "metacheck.archives.osf",
    "osf_file_download": "metacheck.archives.osf",
    "osf_get_all_pages": "metacheck.archives.osf",
    "osf_info": "metacheck.archives.osf",
    "osf_links": "metacheck.archives.osf",
    "osf_pat": "metacheck.archives.osf_helpers",
    "osf_preprint_list": "metacheck.archives.osf",
    "osf_type": "metacheck.archives.osf",
    "osf_user_projects": "metacheck.archives.osf_helpers",
    "repo_info_cache_clear": "metacheck.archives.info_cache",
    "zip_peek_cache_clear": "metacheck.archives.zip_peek_cache",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module 'metacheck.archives' has no attribute {name!r}")
    value = getattr(importlib.import_module(target), name)
    globals()[name] = value
    return value


def _message(*parts: Any) -> None:
    """metacheck's ``message()``: informational output, silent unless verbose."""
    report_message: Callable[..., None] | None
    try:
        from metacheck.utils import message as report_message  # added by the report port
    except ImportError:
        report_message = None
    if report_message is not None:
        report_message(*parts)
        return
    from metacheck.config import verbose

    if verbose():
        print("".join("NA" if p is None else str(p) for p in parts), file=sys.stderr)


_PAPER_LINK_COLS = ("href", "link_text", "text_id")

_REPO_HOSTS: tuple[str, ...] = (
    "osf.io",
    "github.com",
    "gitlab.com",
    "researchbox.org",
    "zenodo.org",
    "figshare.com",
    "figsh.com",
    "datadryad.org",
    "dataverse.org",
    "dataverse.harvard.edu",
    "dataverse.nl",
    "data.mendeley.com",
    "data.4tu.nl",
    "ldbase.org",
    "openicpsr.org",
    "icpsr.umich.edu",
    "psycharchives.org",
    "reshare.ukdataservice.ac.uk",
    "ukdataservice.ac.uk",
    "ukbiobank.ac.uk",
    "kaggle.com",
    "clinicalstudydatarequest.com",
    "ourworldindata.org",
    "hdl.handle.net",
)
_REPO_HOSTS_SET = frozenset(_REPO_HOSTS)
_REPO_HOST_SUFFIXES = tuple("." + h for h in _REPO_HOSTS)
_REPO_DOI_PREFIX_RX = re.compile(
    r"^(?:10\.17605/|10\.5281/|10\.25592/|10\.6084/|10\.5061/|"
    r"10\.7910/dvn/|10\.17632/|10\.4121/|10\.33009/|10\.3886/|"
    r"10\.23668/|20\.500\.12034/|10\.5255/ukda-sn)"
)
_BARE_DOI_PREFIX_RX = re.compile(r"^(?:10|20)\.\d{4,9}/")
_STRIP_DOI_RESOLVER_RX = re.compile(r"^(?:https?://)?(?:(?:dx\.)?doi\.org/)?", re.IGNORECASE)
_STRIP_DOI_PREFIX_RX = re.compile(r"^doi:\s*", re.IGNORECASE)
_HTTP_SCHEME_RX = re.compile(r"^https?://", re.IGNORECASE)


def _is_repo_address(values: Sequence[Any]) -> list[bool]:
    """Port of ``R/mod-open_practices.R::.is_repo_address()``: offline check whether each URL
    or DOI points to a recognised open repository."""
    from metacheck._values import is_missing

    n = len(values)
    if not n:
        return []
    out = [False] * n
    rem_idx: list[int] = []
    rem_urls: list[str] = []
    for i, raw in enumerate(values):
        if raw is None or is_missing(raw):
            continue
        s = str(raw).strip().lower()
        if not s or "tvyxz" in s:
            continue
        bare = _STRIP_DOI_RESOLVER_RX.sub("", _STRIP_DOI_PREFIX_RX.sub("", s))
        bare = bare.rstrip("/")
        if bare.startswith("www."):
            bare = bare[4:]
        if _REPO_DOI_PREFIX_RX.match(bare):
            out[i] = True
            continue
        if _BARE_DOI_PREFIX_RX.match(bare):
            continue
        host = re.split(r"[/?#]", bare, maxsplit=1)[0]
        host = re.sub(r":\d+$", "", host)
        if not host:
            continue
        if (
            host in _REPO_HOSTS_SET
            or host.endswith(_REPO_HOST_SUFFIXES)
            or host.startswith("dataverse.")
        ):
            out[i] = True
            continue
        if "." in host:
            rem_idx.append(i)
            rem_urls.append("https://" + bare)
    if rem_idx:
        with contextlib.suppress(Exception):
            from metacheck.archives.registry import _registry_match_hosts

            hits = _registry_match_hosts(rem_urls)
            for idx, hit in zip(rem_idx, hits, strict=True):
                if hit is not None:
                    out[idx] = True
    return out


def _norm_link_key(value: Any) -> str:
    s = str(value).strip().lower()
    s = re.sub(r"^(?:https?://)?(?:www\.)?", "", s)
    return s.rstrip("/.")


def _supplement_repo_links(paper: Any, urls: pd.DataFrame) -> pd.DataFrame:
    """Non-duplicate repository links surfaced in ``paper$supplement`` (``url`` / ``doi``)."""
    import pandas as pd

    from metacheck._values import is_missing
    from metacheck.papers.tables import paper_id, paper_table

    try:
        supp = paper_table(paper, "supplement")
    except Exception:
        return urls
    if not isinstance(supp, pd.DataFrame) or not len(supp):
        return urls
    has_url = "url" in supp.columns
    has_doi = "doi" in supp.columns
    if not has_url and not has_doi:
        return urls

    n = len(supp)
    s_url = supp["url"].tolist() if has_url else [None] * n
    s_doi = supp["doi"].tolist() if has_doi else [None] * n
    default_pid = str(paper_id(paper)[0]) if len(paper_id(paper)) else ""
    s_pid = (
        [default_pid if is_missing(v) else str(v) for v in supp["paper_id"].tolist()]
        if "paper_id" in supp.columns
        else [default_pid] * n
    )
    s_lbl = supp["label"].tolist() if "label" in supp.columns else [None] * n
    s_tid = supp["text_id"].tolist() if "text_id" in supp.columns else [None] * n

    u_flags = _is_repo_address(s_url)
    d_flags = _is_repo_address(s_doi)

    art_by_pid: dict[str, str] = {}
    with contextlib.suppress(Exception):
        info = paper_table(paper, "info")
        if isinstance(info, pd.DataFrame) and {"paper_id", "doi"} <= set(info.columns):
            for pid, doi in zip(info["paper_id"].tolist(), info["doi"].tolist(), strict=True):
                if not is_missing(pid) and not is_missing(doi):
                    norm_art = _STRIP_DOI_RESOLVER_RX.sub("", str(doi).strip().lower())
                    if len(norm_art) > 6:
                        art_by_pid[str(pid)] = norm_art

    existing: set[tuple[str, str]] = set()
    if len(urls) and "href" in urls.columns:
        upids = (
            ["" if is_missing(v) else str(v) for v in urls["paper_id"].tolist()]
            if "paper_id" in urls.columns
            else [default_pid] * len(urls)
        )
        for pid, h in zip(upids, urls["href"].tolist(), strict=True):
            if not is_missing(h):
                existing.add((pid, _norm_link_key(h)))

    add_href: list[str] = []
    add_lbl: list[Any] = []
    add_tid: list[Any] = []
    add_pid: list[str] = []
    seen: set[tuple[str, str]] = set()
    for j in range(n):
        href: str | None = None
        if u_flags[j] and not is_missing(s_url[j]) and _HTTP_SCHEME_RX.match(str(s_url[j]).strip()):
            href = str(s_url[j]).strip()
        elif d_flags[j] and not is_missing(s_doi[j]):
            d = _STRIP_DOI_RESOLVER_RX.sub(
                "", _STRIP_DOI_PREFIX_RX.sub("", str(s_doi[j]).strip())
            )
            if d:
                href = "https://doi.org/" + d
        if not href:
            continue
        pid = s_pid[j]
        art = art_by_pid.get(pid)
        if art and art in href.lower():
            continue
        ckey = (pid, _norm_link_key(href))
        if ckey in existing or ckey in seen:
            continue
        seen.add(ckey)
        add_href.append(href)
        add_lbl.append(None if is_missing(s_lbl[j]) else str(s_lbl[j]))
        tid_val = s_tid[j]
        if is_missing(tid_val):
            add_tid.append(pd.NA)
        else:
            try:
                add_tid.append(int(tid_val))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                add_tid.append(pd.NA)
        add_pid.append(pid)

    if not add_href:
        return urls
    add_cols: dict[str, Any] = {
        "href": pd.Series(add_href, dtype="string"),
        "link_text": pd.Series(add_lbl, dtype="string"),
        "text_id": pd.Series(add_tid, dtype="Int64"),
        "paper_id": pd.Series(add_pid, dtype="string"),
    }
    add_df = pd.DataFrame({c: add_cols[c] for c in urls.columns if c in add_cols})
    if not len(urls):
        return add_df
    return pd.concat([urls, add_df], ignore_index=True)


def _paper_urls(paper: Any) -> pd.DataFrame:
    """Port of R/paper.R::.paper_links(): the links marked in a paper.

    ``paper_table(paper, "url", c("href", "link_text", "text_id"))``: the
    address first and without ``url_id``, ``start`` and ``end``, which differ
    between a marked link and the same address found in the text (so a link
    that is both was listed twice by the ``*_links()`` finders, and a function
    reading the address from the first column read the row number). Also
    surfaces non-duplicate repository links from ``paper$supplement``.

    Typed also for an empty paper list: metacheck 0.4.3.7 gives an empty paper
    list the same typed, empty tables as an empty paper (U79).
    """
    import pandas as pd

    from metacheck.core.scope import derived_cache
    from metacheck.papers.model import Paper, PaperList
    from metacheck.papers.tables import empty_paper_table, paper_table

    cache = derived_cache()
    key: Any = None
    if cache is not None:
        if isinstance(paper, Paper):
            key = ("_paper_urls", id(paper), paper._generation)
        elif isinstance(paper, PaperList):
            key = ("_paper_urls", tuple((id(p), p._generation) for p in paper))
        if key is not None:
            hit = cache.get(key)
            if isinstance(hit, pd.DataFrame):
                return hit.copy(deep=False)

    urls = paper_table(paper, "url")
    if "href" not in urls.columns and len(urls) == 0:
        urls = empty_paper_table("url")
    keep = [c for c in (*_PAPER_LINK_COLS, "paper_id") if c in urls.columns]
    out = _supplement_repo_links(paper, urls.loc[:, keep])
    if cache is not None and key is not None:
        cache[key] = out
        return out.copy(deep=False)
    return out


def _tick(pb: Any, what: str) -> None:
    """``pb$tick(0, list(what = what))`` on a progress bar, if one was passed."""
    if pb is not None and hasattr(pb, "tick"):
        with contextlib.suppress(Exception):  # a progress display must never break a run
            pb.tick(0, {"what": what})


@contextlib.contextmanager
def _spinner(pb: Any, what: str | None = None) -> Iterator[Any]:
    """Use *pb*, or (R: ``if (is.null(pb))``) a new ``(:spin) :what`` spinner.

    A spinner made here shows *what* first and is terminated on exit
    (R: ``on.exit(pb$terminate())``); a bar passed in is left running.
    """
    if pb is not None:
        yield pb
        return
    try:
        from metacheck.utils import pb as make_pb

        bar = make_pb(None, "(:spin) :what")
    except Exception:  # a progress display must never break a run
        yield None
        return
    try:
        if what is not None:
            _tick(bar, what)
        yield bar
    finally:
        with contextlib.suppress(Exception):
            bar.terminate()
