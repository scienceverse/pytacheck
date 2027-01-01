"""Helpers for the ``repo_check`` module (port of ``inst/modules/repo_check.R``).

The R module is one long function; this file holds its building blocks: R
``data.frame()`` / ``dplyr`` idioms the module relies on (recycling, dropped
``NULL`` columns, ``%in%`` with ``NA``, ``duplicated()``), the link collection,
and one listing block per repository platform. Each block mirrors its R
``tryCatch()``: a failure flags every URL of that platform with the error
message in ``repo_error`` instead of aborting the module.
"""

from __future__ import annotations

import math
import re
import warnings
from collections.abc import Callable, Iterable, Mapping, Sequence, Sized
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from metacheck._r import as_character, grepl, gsub, r_sort_key, slashed, sub
from metacheck._values import is_missing

# ---------------------------------------------------------------------------
# R idioms
# ---------------------------------------------------------------------------


class RError(RuntimeError):
    """An R error whose ``conditionMessage()`` the module stores in ``repo_error``."""


def _na(x: Any) -> bool:
    return x is None or is_missing(x)


def _chr(values: Iterable[Any]) -> pd.Series:
    """A character column (R ``as.character()`` of each value, ``NA`` kept)."""
    return pd.Series([None if _na(v) else _as_chr(v) for v in values], dtype="string")


def _dbl(values: Iterable[Any]) -> pd.Series:
    """A double column (R ``as.numeric()``; non-numbers become ``NA``)."""
    return pd.Series([_as_num(v) for v in values], dtype="float64")


def _as_chr(x: Any) -> str | None:
    """R ``as.character()`` of one parsed JSON scalar."""
    if _na(x):
        return None
    if isinstance(x, str):
        return x
    if isinstance(x, bool):
        return "TRUE" if x else "FALSE"
    if isinstance(x, list | tuple):
        # as.character(list(x)) of a one-element list is the element
        return _as_chr(x[0]) if len(x) == 1 else str(x)
    return as_character(x)


def _as_num(x: Any) -> float:
    """R ``as.numeric()`` of one value (``NA`` for anything unparsable)."""
    if _na(x):
        return math.nan
    if isinstance(x, bool):
        return 1.0 if x else 0.0
    if isinstance(x, int | float):
        return float(x)
    if isinstance(x, list | tuple) and len(x) == 1:
        return _as_num(x[0])
    try:
        return float(str(x).strip())
    except ValueError:
        return math.nan


def vals(s: pd.Series | Iterable[Any]) -> list[Any]:
    """A column as a list, missing values as ``None``."""
    values = s.tolist() if isinstance(s, pd.Series) else list(s)
    return [None if _na(v) else v for v in values]


def take(df: pd.DataFrame, mask: Iterable[Any]) -> pd.DataFrame:
    """``df[mask, , drop = FALSE]`` for a logical row mask (index reset)."""
    keep = np.asarray([bool(m) for m in mask], dtype=bool)
    return df.iloc[np.flatnonzero(keep)].reset_index(drop=True)


def _col(df: pd.DataFrame, name: str) -> list[Any] | None:
    """``df$name`` as a list (``None`` when the column is absent, R's ``NULL``)."""
    if name not in df.columns:
        return None
    return [None if _na(v) else v for v in df[name].tolist()]


def r_frame(columns: Sequence[tuple[str, Any, str]], tibble: bool = False) -> pd.DataFrame:
    """R ``data.frame()`` / ``tibble()`` of ``(name, values, dtype)`` columns.

    ``None`` values (R ``NULL``) drop the column; a scalar (not a list) is a
    length-one vector. ``tibble()`` recycles length one to any size;
    ``data.frame()`` recycles a length that divides the longest one, and a
    zero-row table cannot take a length-one column (R's error).
    """
    kept = [(n, v, t) for n, v, t in columns if v is not None]

    def length(v: Any) -> int:
        return len(v) if isinstance(v, list | tuple | pd.Series) else 1

    lens = [length(v) for _, v, _ in kept]
    n = max(lens, default=0)
    if tibble:
        vec = [ln for ln in lens if ln != 1]
        n = vec[0] if vec else n
        if any(ln not in (1, n) for ln in lens):
            raise RError("Tibble columns must have compatible sizes.")
    elif any(ln != n and (ln == 0 or n % ln) for ln in lens):
        uniq = ", ".join(str(ln) for ln in dict.fromkeys(lens))
        raise RError(f"arguments imply differing number of rows: {uniq}")
    out: dict[str, pd.Series] = {}
    for name, values, dtype in kept:
        if isinstance(values, list | tuple | pd.Series):
            items = list(values)
        else:
            items = [None if isinstance(values, _NaScalar) else values]
        if items and len(items) != n:
            items = [items[i % len(items)] for i in range(n)]
        if dtype == "string":
            out[name] = _chr(items)
        elif dtype == "float64":
            out[name] = _dbl(items)
        else:
            out[name] = pd.Series(items, dtype=dtype)
    return pd.DataFrame(out)


def placeholder() -> pd.DataFrame:
    """R ``data.frame(repo_name = character(0))``, the empty listing of a platform."""
    return pd.DataFrame({"repo_name": pd.Series([], dtype="string")})


def meta_frame(repo_url: Any = (), doi: Any = (), license: Any = ()) -> pd.DataFrame:
    """A ``repo_url`` / ``doi`` / ``license`` metadata table (R ``data.frame()``)."""
    return r_frame(
        [
            ("repo_url", repo_url, "string"),
            ("doi", doi, "string"),
            ("license", license, "string"),
        ]
    )


def r_in(x: Iterable[Any], table: Iterable[Any]) -> list[bool]:
    """R ``x %in% table`` (``NA`` matches ``NA``)."""
    values = [None if _na(v) else v for v in table]
    has_na = any(v is None for v in values)
    lookup = {v for v in values if v is not None}
    return [has_na if _na(v) else v in lookup for v in x]


def unique(x: Iterable[Any]) -> list[Any]:
    """R ``unique()`` of a vector (``NA`` kept once, as ``None``)."""
    return list(dict.fromkeys(None if _na(v) else v for v in x))


def setdiff(x: Iterable[Any], y: Iterable[Any]) -> list[Any]:
    """R ``setdiff()``: unique elements of *x* not in *y*."""
    ux = unique(x)
    return [v for v, keep in zip(ux, r_in(ux, list(y)), strict=True) if not keep]


def duplicated(x: Sequence[Any]) -> list[bool]:
    """R ``duplicated()`` (``NA`` equals ``NA``)."""
    seen: set[Any] = set()
    out = []
    for v in x:
        key = ("\0na",) if _na(v) else v
        out.append(key in seen)
        seen.add(key)
    return out


def r_basename(x: Any) -> str | None:
    """R ``basename()`` of one path (trailing slashes dropped; ``NA`` kept)."""
    if _na(x):
        return None
    s = slashed(str(x)).rstrip("/")
    return s.rsplit("/", 1)[-1]


def file_ext(x: Any) -> str:
    """R ``tools::file_ext()`` of one file name."""
    if _na(x):
        return ""
    s = str(x)
    if not grepl(r"\.[[:alnum:]]+$", s):
        return ""
    return str(sub(r"^.*\.([[:alnum:]]+)$", r"\1", s))


def file_path_sans_ext(x: Any) -> str | None:
    """R ``tools::file_path_sans_ext()`` of one file name."""
    if _na(x):
        return None
    return str(sub(r"([^.]+)\.[[:alnum:]]+$", r"\1", str(x)))


def r_tolower(x: Any) -> str | None:
    return None if _na(x) else str(x).lower()


def empty_or(x: Any, y: Any) -> Any:
    """metacheck's ``x %empty_or% y``: *y* when *x* has length zero."""
    if x is None or (isinstance(x, list | tuple | dict) and len(x) == 0):
        return y
    return x


def dollar(x: Any, name: str) -> Any:
    """R ``x$name`` on parsed JSON: exact or unique partial match; error on atomics."""
    if x is None or isinstance(x, list | tuple):
        return None
    if isinstance(x, Mapping):
        if name in x:
            return x[name]
        hits = [k for k in x if isinstance(k, str) and k.startswith(name)]
        return x[hits[0]] if len(hits) == 1 else None
    raise RError("$ operator is invalid for atomic vectors")


def url_encode_reserved(url: str) -> str:
    """R ``utils::URLencode(url, reserved = TRUE)`` (an already-encoded URL is kept)."""
    if grepl("%[[:xdigit:]]{2}", url):
        return url
    ok = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
    return "".join(
        ch if ch in ok else "".join(f"%{b:02X}" for b in ch.encode("utf-8")) for ch in url
    )


def condition_message(e: BaseException) -> str:
    """R ``conditionMessage(e)`` for an error raised by a ported function."""
    if isinstance(e, KeyError) and e.args:
        return str(e.args[0])
    return str(e)


def format_object_size(x: float) -> str:
    """``utils:::format.object_size(x, units = "auto", standard = "SI", digits = 1)``."""
    from metacheck._r import r_round

    units = ("B", "kB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB", "RB", "QB")
    power = 0 if x <= 0 else min(int(math.log(x) / math.log(1000)), len(units) - 1)
    value = float(r_round(x / 1000.0**power, 1))
    return f"{as_character(value)} {units[power]}"


def size_label(x: Any) -> str:
    """A file size for the report (``"—"`` when unknown)."""
    if _na(x):
        return "—"
    v = float(x)
    if not math.isfinite(v) or v < 0:
        return "—"
    return format_object_size(v)


# ---------------------------------------------------------------------------
# repositories table
# ---------------------------------------------------------------------------

REPO_TYPES = (
    "osf",
    "github",
    "gitlab",
    "researchbox",
    "dspace",
    "dspace7",
    "zenodo",
    "dataverse",
    "figshare",
    "dryad",
    "reshare",
    "researchdata4tu",
    "mendeley",
    "dataone",
    "ldbase",
    "ckan",
    # sequence and expression archives and the Handles that lead to a repository (each row names
    # its own type), R packages on CRAN, ICPSR and openICPSR (metacheck #660), and the other
    # repositories registered at re3data.org (metacheck #755)
    "seq",
    "handle",
    "cran",
    "icpsr",
    "registry",
)

#: the types whose rows name their own repository type (R: ``handle_links_found$repo_type``)
_OWN_TYPE = ("seq", "handle", "cran", "icpsr", "registry")
#: the types that are listed, not checked: their files are not read (metacheck #660)
SET_ASIDE_TYPES = ("geo", "ena", "arrayexpress", "cran", "icpsr", "registry")

_FIGSHARE_SHARE = "private share link (figshare.com/s/...) cannot be resolved without a browser"
#: a DSpace item its host does not know (or a link that names no item)
_DSPACE_UNFOUND = "invalid or inaccessible DSpace item"


@dataclass
class Repos:
    """The module's mutable ``repos`` table (R assigns to it with ``<<-``)."""

    df: pd.DataFrame
    warnings_: list[str] = field(default_factory=list)
    #: private OSF projects and ResearchBox boxes read through a view-only or
    #: peer-review link in the paper: paper_id, repo_url (the link), project
    osf_view_only: pd.DataFrame = field(default_factory=lambda: view_only_frame())
    rb_view_only: pd.DataFrame = field(default_factory=lambda: view_only_frame())
    #: ResearchBox links without a passcode to a box ResearchBox does not show
    rb_not_public: list[str] = field(default_factory=list)
    #: R ``repo_record_type``: each DSpace, EPrints and Invenio record's own type by ``repo_url``
    #: (the first given for a url), read by the "Publications" step (metacheck #637)
    record_types: dict[str, Any] = field(default_factory=dict)
    #: the symbolic links of GitHub repositories, left out of the files (metacheck #700):
    #: repo_url, path, target (missing when it could not be read) and broken; ``None`` when none
    symlinks: pd.DataFrame | None = None
    #: Dryad datasets and LDbase projects whose host could not list every file
    #: (``files_incomplete``): named in ``partial_repos`` with the reason "listing incomplete"
    host_short_urls: list[str] = field(default_factory=list)
    #: When True (concurrent multi-platform listing), record warnings in ``warnings_``
    #: to be emitted on the main thread in deterministic order.
    defer_warnings: bool = False

    def note_incomplete(self, info: pd.DataFrame, url_col: str) -> None:
        """``host_short_urls <- c(host_short_urls, info[[url_col]][info$files_incomplete %in% TRUE])``."""
        if "files_incomplete" not in info.columns or url_col not in info.columns:
            return
        for u, inc in zip(vals(info[url_col]), vals(info["files_incomplete"]), strict=True):
            if inc is True and not _na(u):
                self.host_short_urls.append(str(u))

    def add_record_types(self, urls: Sequence[Any], types: Sequence[Any]) -> None:
        """``repo_record_type <- c(repo_record_type, setNames(types, urls))``."""
        for u, t in zip(urls, types, strict=True):
            if u is not None and not _na(u):
                self.record_types.setdefault(str(u), None if _na(t) else str(t))

    def urls(self, repo_type: str) -> list[str]:
        """``repos |> filter(repo_type == type) |> _$repo_url |> unique()``."""
        mask = (self.df["repo_type"] == repo_type).fillna(False).to_numpy(dtype=bool)
        return [u for u in unique(self.df["repo_url"][mask].tolist()) if u is not None]

    def flag(self, urls: Iterable[Any], message: str) -> None:
        """``repos$repo_error[repos$repo_url %in% urls] <- message``."""
        mask = r_in(vals(self.df["repo_url"]), list(urls))
        if any(mask):
            errors = self.df["repo_error"].copy()
            errors[np.asarray(mask, dtype=bool)] = message
            self.df = self.df.assign(repo_error=errors)

    def fill_errors(self, reasons: Mapping[Any, str]) -> None:
        """Set ``repo_error`` from *reasons* (url -> message) where none is recorded yet."""
        current = vals(self.df["repo_error"])
        new = [
            reasons[u] if _na(c) and u in reasons else c
            for u, c in zip(vals(self.df["repo_url"]), current, strict=True)
        ]
        self.df = self.df.assign(repo_error=pd.Series(new, dtype="string", index=self.df.index))

    def flag_unflagged(self, urls: Sequence[Any], message: str) -> None:
        """The error handler of the OSF / DSpace blocks: flag URLs without an error yet.

        R: ``urls[is.na(repos$repo_error[match(urls, repos$repo_url)])]`` --
        ``match()`` finds a URL's first row; a URL no longer in ``repos``
        counts as unflagged (and then flags nothing).
        """
        first: dict[Any, Any] = {}
        for u, e in zip(vals(self.df["repo_url"]), vals(self.df["repo_error"]), strict=True):
            first.setdefault(u, e)
        unflagged = [u for u in urls if _na(first.get(u))]
        self.flag(unflagged, message)

    def add(self, rows: pd.DataFrame) -> None:
        from metacheck._r import bind_rows

        self.df = bind_rows([self.df, rows]).reset_index(drop=True)

    def keep(self, mask: Sequence[bool]) -> None:
        self.df = take(self.df, mask)


def view_only_frame(
    paper_id: Iterable[Any] = (), repo_url: Iterable[Any] = (), project: Iterable[Any] = ()
) -> pd.DataFrame:
    """The ``view_only`` table: paper_id, repo_url (the link) and project (its plain address)."""
    return pd.DataFrame(
        {
            "paper_id": pd.Series(list(paper_id), dtype="string"),
            "repo_url": pd.Series(list(repo_url), dtype="string"),
            "project": pd.Series(list(project), dtype="string"),
        }
    )


def repo_rows(paper_id: Any, repo_url: Any, repo_type: str, repo_error: Any) -> pd.DataFrame:
    """``data.frame(paper_id, repo_url, repo_type, repo_error)``."""
    return r_frame(
        [
            ("paper_id", paper_id, "string"),
            ("repo_url", repo_url, "string"),
            ("repo_type", repo_type, "string"),
            ("repo_error", repo_error, "string"),
        ]
    )


def _own_core(h: Any) -> str | None:
    """Port of ``.own_core()`` (R/repo-ownership.R): an address without its scheme, ``dx.``,
    ``www.``, trailing slashes and white space, in small letters."""
    if not isinstance(h, str):
        return None
    h = re.sub(r"/+$", "", h)
    h = re.sub(r"^https?://(dx\.)?(www\.)?", "", h)
    return re.sub(r"\s", "", h).lower()


def _repository_finders() -> dict[str, Callable[[Any], pd.DataFrame]]:
    """Port of ``.repository_finders`` (R/repository-links.R): the repositories metacheck reads,
    as the functions that find their links in a paper, in one list (repo_check and
    open_practices use it). The name of each is the ``repo_type`` its links get; those in
    :data:`_OWN_TYPE` give each link its own ``repo_type``."""
    from metacheck.archives.ckan import ckan_links
    from metacheck.archives.cran import cran_links
    from metacheck.archives.dataone import dataone_links
    from metacheck.archives.dataverse import dataverse_links
    from metacheck.archives.dryad import dryad_links
    from metacheck.archives.dspace7 import dspace7_links
    from metacheck.archives.figshare import figshare_links
    from metacheck.archives.fourtu import researchdata4tu_links
    from metacheck.archives.github import github_links
    from metacheck.archives.gitlab import gitlab_links
    from metacheck.archives.handle import handle_links
    from metacheck.archives.icpsr import icpsr_links
    from metacheck.archives.ldbase import ldbase_links
    from metacheck.archives.mendeley import mendeley_links
    from metacheck.archives.osf import osf_links
    from metacheck.archives.psycharchives import dspace_links
    from metacheck.archives.registry import registry_links
    from metacheck.archives.researchbox import rbox_links
    from metacheck.archives.reshare import eprints_links
    from metacheck.archives.seq import seq_archive_links
    from metacheck.archives.zenodo import invenio_links

    def osf(paper: Any) -> pd.DataFrame:
        found = osf_links(paper)
        if "href" in found.columns:
            # not the badge links of Psychological Science
            found = take(found, [not v for v in grepl("tvyxz", vals(found["href"]))])
        return found

    return {
        "osf": osf,
        "github": github_links,
        "gitlab": gitlab_links,
        "researchbox": rbox_links,
        "dspace": dspace_links,
        "dspace7": dspace7_links,
        # Zenodo and the other Invenio installations (metacheck #636)
        "zenodo": invenio_links,
        "dataverse": dataverse_links,
        "figshare": figshare_links,
        "dryad": dryad_links,
        # ReShare and the other EPrints repositories (metacheck #637)
        "reshare": eprints_links,
        "researchdata4tu": researchdata4tu_links,
        "mendeley": mendeley_links,
        "dataone": dataone_links,
        "ldbase": ldbase_links,
        # CKAN data portals (metacheck #637)
        "ckan": ckan_links,
        # GEO, the INSDC archives (BioProject, SRA, ENA, DDBJ) and ArrayExpress, mostly named by
        # accession number; each row names its archive (metacheck #660)
        "seq": seq_archive_links,
        # a deposit cited by its Handle, as the address the Handle leads to, when that is a
        # repository read here (metacheck #660, #466)
        "handle": handle_links,
        # R packages on CRAN, the paper's own or ones it uses (metacheck #478, #660)
        "cran": cran_links,
        # replication packages at ICPSR and openICPSR, with the AEA Data and Code Repository
        "icpsr": icpsr_links,
        # the other repositories registered at re3data.org, by link or by name: listed, not
        # read (metacheck #755, #660)
        "registry": registry_links,
    }


_EMPTY_LINK_SPEC = (("paper_id", "string"), ("href", "string"), ("repo_type", "string"))
_EMPTY_REPO_LINKS_SPEC = (
    ("paper_id", "string"),
    ("repo_url", "string"),
    ("repo_type", "string"),
    ("repo_error", "string"),
)

# Master C Aho-Corasick prefilter for _repository_links(): maps each finder name to
# a lossless tuple of required ASCII substrings (case-insensitive). A finder whose
# group ID does not hit in the paper's text or URLs is guaranteed to find 0 links.
_REPO_MASTER_PREFILTER: tuple[Any, dict[str, int], dict[str, Any]] | None = None
_REPO_EMPTY_SCHEMAS: dict[str, tuple[tuple[str, Any], ...]] = {}
_REPO_ALWAYS_RUN = frozenset({"seq", "handle", "registry"})


def _get_repo_master_prefilter() -> tuple[Any, dict[str, int], dict[str, Any]]:
    global _REPO_MASTER_PREFILTER
    if _REPO_MASTER_PREFILTER is not None:
        return _REPO_MASTER_PREFILTER

    from metacheck._scan import MultiScanner
    from metacheck.archives import _repo_tables as _tables
    from metacheck.archives.ckan import CKAN_HOSTS, _ckan_doi_prefixes_all, ckan_links
    from metacheck.archives.cran import cran_links
    from metacheck.archives.dataone import DATAONE_HOSTS, dataone_links
    from metacheck.archives.dataverse import (
        DATAVERSE_DOI_PREFIX_HOSTS,
        DATAVERSE_HOSTS,
        dataverse_links,
    )
    from metacheck.archives.dryad import DRYAD_DOI_PREFIXES, dryad_links
    from metacheck.archives.dspace7 import DSPACE7_HOSTS, _dspace7_doi_prefixes, dspace7_links
    from metacheck.archives.figshare import (
        FIGSHARE_DOI_PREFIX_HOSTS,
        FIGSHARE_VANITY_HOSTS,
        figshare_links,
    )
    from metacheck.archives.fourtu import researchdata4tu_links
    from metacheck.archives.github import github_links
    from metacheck.archives.gitlab import gitlab_links
    from metacheck.archives.icpsr import icpsr_links
    from metacheck.archives.ldbase import ldbase_links
    from metacheck.archives.mendeley import mendeley_links
    from metacheck.archives.osf import osf_links
    from metacheck.archives.psycharchives import DSPACE_LEGACY_HOSTS, dspace_links
    from metacheck.archives.researchbox import rbox_links
    from metacheck.archives.reshare import EPRINTS_HOSTS, _eprints_doi_prefixes, eprints_links
    from metacheck.archives.zenodo import INVENIO_HOSTS, invenio_links

    by_finder: dict[str, tuple[str, ...]] = {
        "osf": ("osf.io",),
        "github": ("github",),
        "gitlab": ("gitlab",),
        "researchbox": ("researchbox.org",),
        "dspace": (*DSPACE_LEGACY_HOSTS, "20.500.12034/", "10.23668/"),
        "dspace7": (*DSPACE7_HOSTS, *(f"{p}/" for p in _dspace7_doi_prefixes())),
        "zenodo": (
            *INVENIO_HOSTS,
            "10.5281/",
            "10.25592/",
            *(f"{p}/" for p in _tables.invenio_doi_prefixes),
        ),
        "dataverse": (
            *DATAVERSE_HOSTS,
            *(f"{p}/" for ps in DATAVERSE_DOI_PREFIX_HOSTS.values() for p in ps),
        ),
        "figshare": (
            "figshare.com",
            "figsh.com",
            *FIGSHARE_VANITY_HOSTS,
            "10.6084",
            *FIGSHARE_DOI_PREFIX_HOSTS,
        ),
        "dryad": ("datadryad.org", *(f"{p}/" for p in DRYAD_DOI_PREFIXES)),
        "reshare": (*EPRINTS_HOSTS, "10.5255/ukda-sn", *(f"{p}/" for p in _eprints_doi_prefixes())),
        "researchdata4tu": ("data.4tu.nl", "10.4121/"),
        "mendeley": ("data.mendeley.com", "10.17632/"),
        "dataone": (
            *(str(h["host"]) for h in DATAONE_HOSTS),
            *(f"{h['doi_prefix']}/" for h in DATAONE_HOSTS if h["doi_prefix"]),
            "knb.",
        ),
        "ldbase": ("ldbase.org", "10.33009/"),
        "ckan": (*CKAN_HOSTS, *(f"{p}/" for p in _ckan_doi_prefixes_all())),
        "cran": ("cran.r-project.org/", "10.32614/cran.package."),
        "icpsr": ("10.3886/", "openicpsr.org/", "icpsr.umich.edu/"),
    }
    orig_fns: dict[str, Any] = {
        "osf": osf_links,
        "github": github_links,
        "gitlab": gitlab_links,
        "researchbox": rbox_links,
        "dspace": dspace_links,
        "dspace7": dspace7_links,
        "zenodo": invenio_links,
        "dataverse": dataverse_links,
        "figshare": figshare_links,
        "dryad": dryad_links,
        "reshare": eprints_links,
        "researchdata4tu": researchdata4tu_links,
        "mendeley": mendeley_links,
        "dataone": dataone_links,
        "ldbase": ldbase_links,
        "ckan": ckan_links,
        "cran": cran_links,
        "icpsr": icpsr_links,
    }
    patterns: list[str] = []
    groups: list[int] = []
    name_to_gid: dict[str, int] = {}
    for gid, (fname, lits) in enumerate(by_finder.items()):
        name_to_gid[fname] = gid
        for lit in dict.fromkeys(pat.casefold() for pat in lits if pat):
            patterns.append(lit)
            groups.append(gid)
    scanner = MultiScanner(patterns, ignore_case=True, groups=groups)
    _REPO_MASTER_PREFILTER = (scanner, name_to_gid, orig_fns)
    return _REPO_MASTER_PREFILTER


def _scan_active_repo_finders(paper: Any) -> tuple[set[int], dict[str, int], dict[str, Any]] | None:
    """Single-pass C Aho-Corasick scan over *paper*'s text and URLs for all finders.

    Returns ``None`` when the prefilter cannot be safely applied (non-Paper input,
    duplicate text columns, missing url href column, or pure-Python fallback disabled).
    """
    from metacheck._r.regex import fold
    from metacheck._scan import c_scanner_enabled
    from metacheck.archives import _paper_urls
    from metacheck.core.doc import Doc
    from metacheck.papers.model import Paper
    from metacheck.text.table_text import with_table_lines

    if not c_scanner_enabled() or not isinstance(paper, Paper):
        return None
    raw_text = paper._tables.get("text")
    if isinstance(raw_text, pd.DataFrame) and (raw_text.columns == "text").sum() > 1:
        return None
    doc = Doc.of(paper, tables=with_table_lines)
    if "text" in doc.missing:
        return None
    urls = _paper_urls(paper)
    if "href" not in urls.columns:
        return None
    scanner, name_to_gid, orig_fns = _get_repo_master_prefilter()
    scan_inputs: list[str | None] = [t if (t is None or t.isascii()) else fold(t) for t in doc.text]
    if len(urls):
        for h in urls["href"].tolist():
            if isinstance(h, str) and h:
                cleaned = re.sub(r"\s", "", h) if any(c.isspace() for c in h) else h
                scan_inputs.append(cleaned if cleaned.isascii() else fold(cleaned))
    active = set(scanner.find_any(scan_inputs, use_groups=True))
    return active, name_to_gid, orig_fns


def _paper_link_cache_key(paper: Any, except_: frozenset[str]) -> Any:
    from metacheck.papers.model import Paper, PaperList

    if isinstance(paper, Paper):
        return ("_repository_links", id(paper), paper._generation, except_)
    if isinstance(paper, PaperList):
        return ("_repository_links", tuple((id(p), p._generation) for p in paper), except_)
    return None


def _repository_links(paper: Any, except_: Sequence[str] = ()) -> dict[str, pd.DataFrame]:
    """Port of ``.repository_links()`` (R/repository-links.R): the repository links of a paper,
    one table per finder (at least ``paper_id``, ``href`` and ``repo_type``).

    A finder in :data:`_OWN_TYPE` that fails gives no links instead of stopping the check. A
    link another finder found is that finder's, not the registry's: the registry leaves out the
    hosts the other finders read, but a repository can register more than one address.
    """
    from metacheck._dtypes import STRING as _STRING_DTYPE
    from metacheck._dtypes import empty_frame
    from metacheck.archives import osf as _osf_mod
    from metacheck.core.scope import derived_cache

    exc_set = frozenset(except_)
    cache = derived_cache()
    cache_key = _paper_link_cache_key(paper, exc_set) if cache is not None else None
    if cache is not None and cache_key is not None:
        hit = cache.get(cache_key)
        if hit is not None:
            return {k: df.copy(deep=False) for k, df in hit.items()}  # type: ignore[attr-defined]

    prefilter = _scan_active_repo_finders(paper)
    out: dict[str, pd.DataFrame] = {}
    for name, finder in _repository_finders().items():
        if name in exc_set:
            continue
        if prefilter is not None and name not in _REPO_ALWAYS_RUN:
            active, name_to_gid, orig_fns = prefilter
            gid = name_to_gid.get(name)
            is_unpatched = (
                (_osf_mod.osf_links is orig_fns["osf"])
                if name == "osf"
                else (finder is orig_fns.get(name))
            )
            if (
                gid is not None
                and gid not in active
                and is_unpatched
                and name in _REPO_EMPTY_SCHEMAS
            ):
                out[name] = empty_frame(_REPO_EMPTY_SCHEMAS[name])
                continue
        if name in _OWN_TYPE:
            try:
                out[name] = finder(paper)
            except Exception:  # R: tryCatch(..., error = \(e) empty)
                out[name] = empty_frame(_EMPTY_LINK_SPEC)
        else:
            found = finder(paper).copy(deep=False)
            if found.columns.is_unique and "repo_type" not in found.columns:
                cols = {c: found[c] for c in found.columns}
                cols["repo_type"] = pd.Series(
                    [name] * len(found), index=found.index, dtype=_STRING_DTYPE
                )
                found = pd.DataFrame(cols, index=found.index)
            else:
                found["repo_type"] = pd.Series(
                    [name] * len(found), index=found.index, dtype=_STRING_DTYPE
                )
            out[name] = found
        if (
            prefilter is not None
            and name not in _REPO_ALWAYS_RUN
            and name not in _REPO_EMPTY_SCHEMAS
            and isinstance(out[name], pd.DataFrame)
            and len(out[name]) == 0
            and out[name].columns.is_unique
        ):
            _REPO_EMPTY_SCHEMAS[name] = tuple((str(c), d) for c, d in out[name].dtypes.items())
    reg = out.get("registry")
    if isinstance(reg, pd.DataFrame) and len(reg):
        others = {
            f"{pid} {_own_core(h)}"
            for name, df in out.items()
            if name != "registry"
            and isinstance(df, pd.DataFrame)
            and len(df)
            and {"paper_id", "href"} <= set(df.columns)
            for pid, h in zip(vals(df["paper_id"]), vals(df["href"]), strict=True)
        }
        keep = [
            f"{pid} {_own_core(h)}" not in others
            for pid, h in zip(vals(reg["paper_id"]), vals(reg["href"]), strict=True)
        ]
        out["registry"] = take(reg, keep)
    if cache is not None and cache_key is not None:
        cache[cache_key] = out
        return {k: df.copy(deep=False) for k, df in out.items()}
    return out


def collect_links(paper: Any) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]]:
    """Every repository link of the paper(s): ``paper_id``, ``repo_url``, ``repo_type``.

    Also returns ``figshare_links()`` (its ``figshare_unsupported`` flags private share
    links) and every finder's table (:func:`_repository_links`).
    """
    from metacheck._dtypes import STRING as _STRING_DTYPE
    from metacheck._r import bind_rows

    found = _repository_links(paper)
    parts = []
    for repo_type in REPO_TYPES:
        df = found[repo_type]
        missing = [c for c in ("paper_id", "href") if c not in df.columns]
        if missing:
            raise RError("undefined columns selected")
        if len(df) == 0:
            continue
        types = (
            _chr(vals(df["repo_type"]))
            if repo_type in _OWN_TYPE
            else pd.Series([repo_type] * len(df), dtype=_STRING_DTYPE)
        )
        parts.append(
            pd.DataFrame(
                {
                    "paper_id": _chr(vals(df["paper_id"])),
                    "href": _chr(vals(df["href"])),
                    "repo_type": types,
                }
            )
        )
    if not parts:
        return empty_links(), found["figshare"], found
    repos = bind_rows(parts).drop_duplicates().reset_index(drop=True)
    repos = repos.rename(columns={"href": "repo_url"})
    # The punctuation that ends a sentence is not part of an address: taken along
    # ("https://doi.org/10.5063/f1mc8x92."), it made one repository into two, each
    # listing the same files, or one that could not be found.
    repos["repo_url"] = pd.Series(
        sub(r"[.,;:]+$", "", vals(repos["repo_url"])), dtype=_STRING_DTYPE
    )
    repos = repos.drop_duplicates().reset_index(drop=True)
    repos["repo_error"] = pd.Series([None] * len(repos), dtype=_STRING_DTYPE)
    return repos, found["figshare"], found


def empty_links() -> pd.DataFrame:
    """The ``repos`` table of ``local_only = TRUE`` (no online links)."""
    from metacheck._dtypes import empty_frame

    return empty_frame(_EMPTY_REPO_LINKS_SPEC)


def flag_figshare_share_links(repos: Repos, fs_links: pd.DataFrame | None) -> None:
    """Private Figshare share links (``figshare.com/s/...``) cannot be resolved."""
    if fs_links is None or "figshare_unsupported" not in fs_links.columns:
        return
    # R: `figshare_unsupported %in% TRUE`
    unsupported = [(not _na(v)) and bool(v) for v in fs_links["figshare_unsupported"]]
    if any(unsupported):
        urls = [h for h, u in zip(vals(fs_links["href"]), unsupported, strict=True) if u]
        repos.flag(urls, _FIGSHARE_SHARE)


# ---------------------------------------------------------------------------
# file listings
# ---------------------------------------------------------------------------

_FILE_COLS = ("repo_url", "file_name", "file_path", "file_url", "file_location", "file_size")
#: the repository's own total size in bytes, where its listing reports one
#: (Dryad's storageSize); download_repo_files() sizes a whole-repository
#: archive with it rather than by summing the rows it is given
_REPO_SIZE = "repo_size"
#: whether a file is listed but served only on request (Dataverse); download_repo_files()
#: does not ask for such a file
_RESTRICTED = "file_restricted"


def _typed_files(rows: dict[str, list[Any]]) -> pd.DataFrame:
    """The listing table of one API platform, before its file types are joined."""
    return r_frame(
        [
            ("repo_url", rows["repo_url"], "string"),
            ("file_name", rows["file_name"], "string"),
            ("file_path", rows["file_path"], "string"),
            ("file_url", rows["file_url"], "string"),
            ("file_location", rows["file_location"], "string"),
            ("file_size", rows["file_size"], "float64"),
            (_REPO_SIZE, rows.get(_REPO_SIZE), "float64"),
            (_RESTRICTED, rows.get(_RESTRICTED), "boolean"),
        ]
    )


def join_file_types(files: pd.DataFrame) -> pd.DataFrame:
    """Add ``file_type`` from the file extension (``left_join(file_types, by = "ext")``).

    One row per file. ``file_types`` lists each extension once (metacheck
    d52b3fd); at the pin 27 were listed twice and R's join repeated such a
    file once per type (UPSTREAM_ISSUES U46). The first type is still taken,
    should the table ever list one twice again.
    """
    out = files.reset_index(drop=True)
    if len(out) == 0:
        out = out.copy()
        out["file_type"] = pd.Series([], dtype="string")
        return out
    types = [t[0] for t in _ext_types(vals(out["file_name"]))]
    out = out.copy()
    out["file_type"] = pd.Series(types, dtype="string")
    return out


def _ext_types(names: Sequence[Any]) -> list[list[str | None]]:
    """The ``file_types`` types of each file name's extension, in table order
    (``[None]`` for none)."""
    from metacheck.fileinfo.types import ext_rows

    bases = [r_basename(v) for v in names]
    ext: list[str | None] = [None if b is None else r_tolower(sub(r"^.*\.", "", b)) for b in bases]
    no_ext = [(not _na(n)) and not grepl(r"\.", b) for n, b in zip(names, bases, strict=True)]
    ext = [None if ne else e for e, ne in zip(ext, no_ext, strict=True)]
    lookup = ext_rows()
    return [
        [None if _na(t) else t for _, t in lookup[e]] if e is not None and e in lookup else [None]
        for e in ext
    ]


def _file_rows(
    info: pd.DataFrame,
    url_col: str,
    row_fn: Callable[[dict[str, Any], Any], dict[str, Any]],
) -> pd.DataFrame:
    """The R per-record/per-file ``lapply()`` over an ``*_info()`` table's ``files``.

    ``row_fn(record, f)`` gives one file's fields, where *record* holds the
    record's other columns (``info$<col>[[i]]``, read once per record, not
    once per file) and is shared by the record's files. Records without
    files add nothing. The result is typed like R's ``bind_rows()`` of the
    per-file data frames (a zero-column table when no record has files).
    """
    rows: dict[str, list[Any]] = {k: [] for k in _FILE_COLS}
    extras: dict[str, list[Any]] = {_REPO_SIZE: [], _RESTRICTED: []}
    has_extra: dict[str, bool] = {_REPO_SIZE: False, _RESTRICTED: False}
    any_rows = False
    others = [c for c in info.columns if c != "files"]
    columns = {c: info[c].tolist() for c in others}
    for i, files_i in enumerate(info["files"].tolist()):
        if not isinstance(files_i, list | tuple | dict):
            if not _na(files_i):
                # an atomic value: R's lapply() visits it, `f$x` then errors
                raise RError("$ operator is invalid for atomic vectors")
            continue
        if len(files_i) == 0:
            continue
        if url_col not in columns:
            raise RError("subscript out of bounds")  # R: info$<url_col>[[i]] of NULL
        record = {c: columns[c][i] for c in others}
        repo_url = _as_chr(record[url_col])
        elements = list(files_i.values()) if isinstance(files_i, dict) else list(files_i)
        for f in elements:
            if f is not None and not isinstance(f, Mapping | list | tuple):
                raise RError("$ operator is invalid for atomic vectors")
            row = row_fn(record, f)
            row.setdefault("repo_url", repo_url)
            for k in _FILE_COLS:
                rows[k].append(row.get(k))
            for k in extras:
                extras[k].append(row.get(k))
                has_extra[k] = has_extra[k] or k in row
            any_rows = True
    if not any_rows:
        return pd.DataFrame()
    for k, present in has_extra.items():
        if present:
            rows[k] = extras[k]
    return _typed_files(rows)


# the services whose records that could not be read have no `files` (R/repo-files.R)
_GOT_FILES = frozenset(
    {"dataverse", "figshare", "researchdata4tu", "dryad", "reshare", "mendeley", "dataone"}
)


def _no_files(f: Any) -> bool:
    """R `is.null(f) || NROW(f) == 0` for one record's `files`."""
    if f is None or (isinstance(f, float) and f != f):
        return True
    if isinstance(f, pd.DataFrame | list | tuple | dict):
        return len(f) == 0
    return False


def _repo_standard_files(
    info: pd.DataFrame,
    url_col: str,
    row_fn: Callable[[dict[str, Any], Any], dict[str, Any]],
) -> pd.DataFrame:
    """Port of ``.repo_standard_files()`` (R/repo-files.R): the file listing of an
    ``*_info()`` table, typed and with its ``file_type`` column.

    A table without rows or without ``files``, and (metacheck 0.5.2) a Dataverse, Figshare,
    4TU, Dryad, ReShare, Mendeley or DataONE table in which every record failed (each has
    an error and no files), give the platform's empty listing (``repo_name`` only), so
    that repo_check's empty tables keep the order of their columns.
    """
    if len(info) == 0 or "files" not in info.columns:
        return placeholder()
    if (
        url_col.removesuffix("_url") in _GOT_FILES
        and "error" in info.columns
        and not any(_na(e) for e in info["error"].tolist())
        and all(_no_files(f) for f in info["files"].tolist())
    ):
        return placeholder()
    return _typed_listing(_file_rows(info, url_col, row_fn))


def _typed_listing(files: pd.DataFrame) -> pd.DataFrame:
    """``if (nrow(x) > 0) <join file types> else x$file_type <- character(0)``."""
    if len(files) > 0:
        return join_file_types(files)
    out = files.copy()
    out["file_type"] = pd.Series([], dtype="string")
    return out


@dataclass
class Listing:
    """One platform's contribution: its files and (optional) repository metadata."""

    files: pd.DataFrame = field(default_factory=placeholder)
    meta: pd.DataFrame = field(default_factory=meta_frame)


def _quiet(fn: Callable[[], Any]) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return fn()


# -- OSF --------------------------------------------------------------------


class _NaScalar:
    """A length-one ``NA`` for :func:`r_frame` (recycled like R's ``NA_character_``)."""

    def __repr__(self) -> str:
        return "NA"


NA_SCALAR: Any = _NaScalar()


def _osf_full_listings(info: pd.DataFrame, cut: list[Any]) -> list[Any]:
    """The links whose listing holds whole storages (metacheck #679).

    The linked item is a project, component or registration (not a single file or folder), listed
    with its contents and in full (*cut*: the links whose listing stopped short). Only their
    files count towards a storage's size and number of files, which decide whether its archive is
    fetched (:func:`metacheck.archives.download._osf_storage_totals`).
    """
    if not {"osf_url", "osf_type", "repo_name"} <= set(info.columns):
        return []
    top = [
        (not _na(u)) and u == r and t in ("nodes", "registrations")
        for u, r, t in zip(
            vals(info["osf_url"]), vals(info["repo_name"]), vals(info["osf_type"]), strict=True
        )
    ]
    return setdiff(unique(r for r, k in zip(vals(info["repo_name"]), top, strict=True) if k), cut)


def _osf_file_frame(
    files: pd.DataFrame,
    repo_url: list[Any],
    full_urls: list[Any] | None = None,
    reg_source: list[Any] | None = None,
) -> pd.DataFrame:
    """The OSF ``data.frame()`` of listed files (``provider`` kept for downloads).

    ``provider`` and ``osf_node`` are R's ``.col_chr(osf_file_list, ...)``: a missing column is
    one ``NA`` per row (``%||% NA_character_`` gave a single ``NA``, and R's row-count error on 0
    rows: metacheck #679). ``storage_listed`` marks the files that come from a listing of whole
    storages (*full_urls*); it is dropped after the storage totals are made. ``reg_source``
    (given for the files of the first listing) is the registration a file was listed from, when
    it was put under its project: the choice between a project and its registration (#695).
    """
    n = len(files)
    path = _col(files, "path")
    provider = _col(files, "provider")
    node = _col(files, "project")
    listed_from = vals(files["repo_name"]) if "repo_name" in files.columns else [None] * n
    full = set(full_urls or [])
    extra = [] if reg_source is None else [("reg_source", reg_source, "string")]
    return r_frame(
        [
            ("repo_url", repo_url, "string"),
            ("file_name", _col(files, "name"), "string"),
            ("file_path", None if path is None else list(gsub("^/+", "", path)), "string"),
            ("file_url", _col(files, "download_url"), "string"),
            ("file_location", [None] * n, "string"),
            ("file_size", _col(files, "size"), "float64"),
            ("file_type", _col(files, "filetype"), "string"),
            ("provider", [None] * n if provider is None else provider, "string"),
            # the component the file is stored in: its storage is downloaded as one zip per
            # component (metacheck #675)
            ("osf_node", [None] * n if node is None else node, "string"),
            ("storage_listed", [r in full for r in listed_from], "bool"),
            *extra,
        ]
    )


def _osf_files(info: pd.DataFrame) -> pd.DataFrame:
    """The listed files that are not marked private (``public`` ``FALSE``), per row.

    ``filter(kind == "file", !(public %in% FALSE))``; metacheck tested the
    whole column at once until 0.4 (``!isFALSE(public)``), which left a
    private file out only when it was the listing's one row (U123).
    """
    if "public" not in info.columns:
        raise RError(
            "ℹ In argument: `!(public %in% FALSE)`.\nCaused by error:\n! object 'public' not found"
        )
    kind = vals(info["kind"])
    public = vals(info["public"])
    keep = [
        (not _na(k)) and k == "file" and p is not False for k, p in zip(kind, public, strict=True)
    ]
    return take(info, keep)


def _osf_listing(
    urls: list[str],
    pb: Any,
    cache: bool,
    max_requests: float = math.inf,
    records_only: bool = False,
) -> pd.DataFrame:
    """``lapply(urls, osf_info(x, recursive = !records_only)) |> bind_rows()`` with ``repo_name``."""
    from metacheck._r import bind_rows
    from metacheck.archives._parallel import map_ordered
    from metacheck.archives.osf import osf_info
    from metacheck.http import _request_session

    unique_urls = list(dict.fromkeys(urls))
    with _request_session():
        listings = map_ordered(
            lambda x: osf_info(
                x, recursive=not records_only, pb=pb, cache=cache, max_requests=max_requests
            ),
            unique_urls,
        )
    by_url = dict(zip(unique_urls, listings, strict=True))
    parts = []
    for x in urls:
        f = by_url[x]
        f = f.copy()
        f["repo_name"] = pd.Series([x] * len(f), dtype="string")
        parts.append(f)
    return bind_rows(parts)


def list_osf(
    repos: Repos,
    osf_urls: list[str],
    osf_paper_id: Any,
    pb: Any,
    cache: bool,
    max_requests: float = 50,
    cut_urls: list[str] | None = None,
    short_urls: list[str] | None = None,
    osf_out: dict[str, Any] | None = None,
    records_only: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The OSF block: list files, follow registrations to their source projects.

    *osf_out* receives the OSF's answer for the links (``"info"``, for their descriptions) and
    each registration's source project (``"reg_parent"``, registration address -> project
    address). With *records_only* (the lookup of the deposits cited in the reference list) a
    project is read as its record alone, without its components and folders.

    A project whose listing stopped at *max_requests* is added to *cut_urls*, with the project
    a registration of it was registered from; one part of whose listing the OSF refused, also
    when asked again, is added to *short_urls* in the same way (metacheck #681).

    Returns the files and the licence of each OSF repository left in ``repos``
    (resolved from ``license_id`` in the records already read, with no extra
    request).
    """
    osf_state = osf_out if osf_out is not None else {}
    osf_files_df = placeholder()
    reg_pairs: list[tuple[Any, str]] = []
    if osf_urls:
        osf_files_df = _list_osf_files(
            repos,
            osf_urls,
            osf_paper_id,
            pb,
            cache,
            reg_pairs,
            max_requests,
            cut_urls if cut_urls is not None else [],
            short_urls if short_urls is not None else [],
            osf_state,
            records_only,
        )
    meta = _osf_license_meta(repos, reg_pairs, osf_state)
    # each OSF storage's listed size and number of files, which decide whether it is downloaded
    # as one archive (metacheck #675)
    # (only from listings of whole storages, #679)
    from metacheck.archives.download import _osf_storage_totals

    complete = (
        [v is True for v in vals(osf_files_df["storage_listed"])]
        if "storage_listed" in osf_files_df.columns
        else [False] * len(osf_files_df)
    )
    out = _osf_storage_totals(osf_files_df, complete=complete)
    if "storage_listed" in out.columns:
        out = out.drop(columns="storage_listed")
    return out, meta


def _resolve_osf_license_names(ids: list[str | None]) -> list[str | None]:
    """Resolve OSF licence IDs to names via ``metacheck.archives.osf_metadata._osf_license_name``."""
    if not ids:
        return []
    try:
        from metacheck.archives.osf_metadata import _osf_license_name
    except ImportError:
        return [None] * len(ids)
    try:
        res = _osf_license_name(ids)
    except TypeError:
        out: list[str | None] = []
        for lic_id in ids:
            try:
                val = _osf_license_name(lic_id)
            except Exception:
                val = None
            out.append(None if _na(val) else str(val))
        return out
    except Exception:
        return [None] * len(ids)
    if isinstance(res, list | tuple):
        return [None if _na(v) else str(v) for v in res]
    if res is None and any(x is not None for x in ids):
        out = []
        for lic_id in ids:
            try:
                val = _osf_license_name(lic_id)
            except Exception:
                val = None
            out.append(None if _na(val) else str(val))
        return out
    return [None if _na(res) else str(res)] * len(ids)


def _osf_license_meta(
    repos: Repos, reg_pairs: list[tuple[Any, str]], osf_out: Mapping[str, Any]
) -> pd.DataFrame:
    """The licence of each OSF repository left in *repos*, from ``license_id`` in its record.

    Done after the registration -> source project resolution (metacheck #486): a
    cited registration has been replaced there by the project it was registered
    from, which is where the files are listed from, so that project's licence is
    the one used, and its metadata row joins to the paper. A source project that
    is closed or has no licence set takes its registration's licence, which
    covers the same files.
    """
    from metacheck._r import bind_rows
    from metacheck.archives.osf import osf_check_id
    from metacheck.utils import _col_chr

    mask = (repos.df["repo_type"] == "osf").fillna(False).to_numpy(dtype=bool)
    urls = [u for u in unique(repos.df["repo_url"][mask].tolist()) if u is not None]
    if not urls:
        return meta_frame()

    parts = [
        df
        for key in ("info", "parent_info")
        if isinstance((df := osf_out.get(key)), pd.DataFrame) and len(df) > 0
    ]
    recs = bind_rows(parts).reset_index(drop=True) if parts else pd.DataFrame()
    rec_lic: dict[str, str] = {}
    if len(recs) > 0:
        otypes = _col_chr(recs, "osf_type")
        lic_col = _col_chr(recs, "license_id")
        oid_col = _col_chr(recs, "osf_id")
        for ot, lid, oid in zip(otypes, lic_col, oid_col, strict=True):
            if (
                ot in ("nodes", "registrations", "preprints")
                and lid is not None
                and oid is not None
            ):
                bare = re.sub(r"[?/].*$", "", oid, flags=re.S).lower()
                rec_lic.setdefault(bare, lid)

    def lic_id_of(url: str) -> str | None:
        checked = osf_check_id([url])
        oid = checked[0] if checked else None
        if oid is None or _na(oid):
            return None
        return rec_lic.get(re.sub(r"[?/].*$", "", str(oid), flags=re.S).lower())

    lic_ids: list[str | None] = []
    for url in urls:
        lic = lic_id_of(url)
        for reg in [name for name, parent in reg_pairs if parent == url]:
            if lic is not None:
                break
            lic = lic_id_of(reg)
        lic_ids.append(lic)
    licenses = _resolve_osf_license_names(lic_ids)
    return meta_frame(urls, NA_SCALAR, licenses)


_OSF_FAILED_TYPES = ("unfound", "error", "too many requests")


def _osf_view_only(repos: Repos, osf_info_df: pd.DataFrame, otypes: list[Any]) -> None:
    """Name a private OSF project read through a view-only link, once.

    The OSF lists its files through the link and says the project is not public
    (``public`` False on its node). The paper's plain link to the same project is
    then not a repository that could not be checked, and is left out; the project
    is named as private instead, as the authors can now make it public.
    """
    if "osf_id" in osf_info_df.columns:
        # The same holds for any page the key opens, also a registration (a preregistration
        # shared with a view-only link): the plain link the paper also gives is not a repository
        # that could not be checked (#648: osf.io/kpngh and osf.io/4vtjq in q7pnw_v3 were
        # "private").
        ids = vals(osf_info_df["osf_id"])
        urls = vals(osf_info_df["osf_url"])
        opened = {
            re.sub(r"[?/].*$", "", i, flags=re.S)
            for t, i in zip(otypes, ids, strict=True)
            if not _na(i)
            and "view_only=" in i
            and not _na(t)
            and t not in ("private", *_OSF_FAILED_TYPES)
        }
        plain_all = {
            u
            for t, i, u in zip(otypes, ids, urls, strict=True)
            if t == "private" and not _na(i) and re.sub(r"[?/].*$", "", i, flags=re.S) in opened
        }
        if plain_all:
            repos.keep([u not in plain_all for u in vals(repos.df["repo_url"])])
    if not {"osf_id", "public"} <= set(osf_info_df.columns):
        return
    osf_id = vals(osf_info_df["osf_id"])
    public = vals(osf_info_df["public"])
    names = vals(osf_info_df["repo_name"])
    ourls = vals(osf_info_df["osf_url"])
    in_repos = set(vals(repos.df["repo_url"]))
    seen: set[Any] = set()
    vo: list[tuple[Any, str]] = []  # (repo_name, project id)
    for t, p, i, name in zip(otypes, public, osf_id, names, strict=True):
        if t == "nodes" and p is False and not _na(i) and "view_only=" in i and name not in seen:
            seen.add(name)
            if name in in_repos:
                vo.append((name, re.sub(r"[?/].*$", "", i, flags=re.S)))
    if not vo:
        return
    vo_ids = {i for _, i in vo}
    plain = {
        u
        for t, i, u in zip(otypes, osf_id, ourls, strict=True)
        if t == "private" and not _na(i) and re.sub(r"[?/].*$", "", i, flags=re.S) in vo_ids
    }
    repos.keep([u not in plain for u in vals(repos.df["repo_url"])])
    first_paper: dict[Any, Any] = {}
    for pid, u in zip(vals(repos.df["paper_id"]), vals(repos.df["repo_url"]), strict=True):
        first_paper.setdefault(u, pid)
    repos.osf_view_only = view_only_frame(
        [first_paper.get(n) for n, _ in vo],
        [n for n, _ in vo],
        [f"https://osf.io/{i}" for _, i in vo],
    )


def _list_osf_files(
    repos: Repos,
    osf_urls: list[str],
    osf_paper_id: Any,
    pb: Any,
    cache: bool,
    reg_pairs: list[tuple[Any, str]],
    max_requests: float = 50,
    cut_urls: list[str] | None = None,
    short_urls: list[str] | None = None,
    osf_out: dict[str, Any] | None = None,
    records_only: bool = False,
) -> pd.DataFrame:
    from metacheck._r import bind_rows

    if osf_out is None:
        osf_out = {}
    if cut_urls is None:
        cut_urls = []
    if short_urls is None:
        short_urls = []
    osf_files_df = placeholder()
    try:
        osf_info_df = _quiet(lambda: _osf_listing(osf_urls, pb, cache, max_requests, records_only))
        osf_out["info"] = osf_info_df
        cut_urls.extend(_cut_urls(osf_info_df))
        short_urls.extend(_short_urls(osf_info_df))

        # a link OSF does not know (an invalid id) has no osf_type: when no
        # link resolved there is no osf_type column at all
        otypes = (
            vals(osf_info_df["osf_type"])
            if "osf_type" in osf_info_df.columns
            else [None] * len(osf_info_df)
        )
        ourls = vals(osf_info_df["osf_url"])

        # Opened with a view-only key, a registration does not say which project it was
        # registered from (the OSF hides it, as an anonymous key hides who made the page). A
        # public registration says it without the key, so it is asked once more without it
        # (#648: q7pnw_v3's "osf.io/ujdep/?view_only=..." came from the closed project ke24d,
        # which was reported only while the link was also found without its key).
        if "parent" in osf_info_df.columns and "osf_id" in osf_info_df.columns:
            parents = vals(osf_info_df["parent"])
            osf_ids = vals(osf_info_df["osf_id"])
            keyed_reg = [
                k
                for k, (t, par, i) in enumerate(zip(otypes, parents, osf_ids, strict=True))
                if t == "registrations" and _na(par) and not _na(i) and "view_only=" in i
            ]
            changed = False
            for rid in unique(re.sub(r"[?/].*$", "", osf_ids[k], flags=re.S) for k in keyed_reg):
                from metacheck.archives.osf import osf_info

                def ask(rid: str = rid) -> pd.DataFrame:
                    return osf_info(f"https://osf.io/{rid}", recursive=False, pb=pb, cache=cache)

                try:
                    plain_info: pd.DataFrame | None = _quiet(ask)
                except Exception:
                    plain_info = None
                found = None
                if isinstance(plain_info, pd.DataFrame) and "parent" in plain_info.columns:
                    ok = [x for x in vals(plain_info["parent"]) if not _na(x)]
                    found = ok[0] if ok else None
                if found is not None:
                    for k in keyed_reg:
                        if re.sub(r"[?/].*$", "", osf_ids[k], flags=re.S) == rid:
                            parents[k] = found
                            changed = True
            if changed:
                osf_info_df = osf_info_df.copy()
                osf_info_df["parent"] = pd.Series(
                    parents, index=osf_info_df.index, dtype=osf_info_df["parent"].dtype
                )
                osf_out["info"] = osf_info_df

        # registration URL -> the project it was registered from (R: a named vector)
        if "parent" in osf_info_df.columns:
            for t, parent, url in zip(otypes, vals(osf_info_df["parent"]), ourls, strict=True):
                if t == "registrations" and not _na(parent) and not _na(url):
                    reg_pairs.append((url, f"https://osf.io/{parent}"))

        # the project as the paper links it, when it does, in whatever form: mp20233960 linked
        # 10.17605/OSF.IO/62NXB and its registration 9NZQG, whose files went under
        # "https://osf.io/62nxb", so the project was listed twice (metacheck #695, point 27)
        if reg_pairs:
            from metacheck.archives.link_versions import _repo_link_same_key

            link_keys = _repo_link_same_key(osf_urls)
            first_at: dict[str, int] = {}
            for at, key in enumerate(link_keys):
                first_at.setdefault(key, at)
            reg_pairs[:] = [
                (name, osf_urls[first_at[pk]] if pk in first_at else parent)
                for (name, parent), pk in zip(
                    reg_pairs, _repo_link_same_key([par for _, par in reg_pairs]), strict=True
                )
            ]

        # R: reg_url_to_parent[file_repo_url] -- a name matches its first entry
        reg_map: dict[Any, str] = {}
        for name, parent in reg_pairs:
            reg_map.setdefault(name, parent)

        if "kind" in osf_info_df.columns:
            # files found via a registration belong to the project it was registered from
            file_list = _osf_files(osf_info_df)
            listed_from = vals(file_list["repo_name"])
            file_repo_url = [reg_map.get(u, u) for u in listed_from]
            osf_files_df = _osf_file_frame(
                file_list,
                file_repo_url,
                [] if records_only else _osf_full_listings(osf_info_df, [*cut_urls, *short_urls]),
                # the registration a file was listed from, when it was put under the project
                [u if u in reg_map else None for u in listed_from],
            )

        # A link the OSF could not look up ("unfound", "error", "too many
        # requests") is kept, with its reason, instead of being removed with the
        # registrations (metacheck #501): during an OSF outage every OSF link was
        # dropped, so the paper read as linking no repository at all.
        failed_types = _OSF_FAILED_TYPES
        # a link whose id is not a valid OSF id gets no osf_type (U122)
        invalid = {u for t, u in zip(otypes, ourls, strict=True) if _na(t) and u in set(osf_urls)}
        repos.fill_errors(dict.fromkeys(invalid, "not a valid OSF link"))
        if "osf_type" in osf_info_df.columns:
            from metacheck.utils import _col_chr

            failed_rows = [
                i
                for i, (t, u) in enumerate(zip(otypes, ourls, strict=True))
                if t in failed_types and u in set(osf_urls)
            ]
            if failed_rows:
                why = _col_chr(osf_info_df, "error")
                reasons: dict[Any, str] = {}
                for i in failed_rows:
                    reasons.setdefault(ourls[i], why[i] or "the OSF could not look this link up")
                repos.fill_errors(reasons)

        # which paper links which OSF address, before the registrations are removed: the
        # project a registration was made from belongs to the paper that links the registration
        osf_linked = list(
            dict.fromkeys(
                (None if _na(p) else p, u)
                for p, u, t in zip(
                    vals(repos.df["paper_id"]),
                    vals(repos.df["repo_url"]),
                    vals(repos.df["repo_type"]),
                    strict=True,
                )
                if t == "osf"
            )
        )

        def linked_pairs() -> set[tuple[Any, Any]]:
            return {
                (None if _na(p) else p, u)
                for p, u in zip(vals(repos.df["paper_id"]), vals(repos.df["repo_url"]), strict=True)
            }

        # registrations (and anything that is not a node/file) are never the
        # storage location
        to_remove = [
            u
            for t, u in zip(otypes, ourls, strict=True)
            if not _na(t) and t not in ("nodes", "files", "private", *failed_types)
        ]
        repos.keep([not v for v in r_in(vals(repos.df["repo_url"]), to_remove)])

        private = [u for t, u in zip(otypes, ourls, strict=True) if t == "private"]
        if private:
            repos.flag(private, "private")

        _osf_view_only(repos, osf_info_df, otypes)

        # follow registrations back to their origin project
        parent_urls_all = unique(p for _, p in reg_pairs)
        parent_urls_new = setdiff(parent_urls_all, osf_urls)
        closed_parent_urls: list[Any] = []
        if parent_urls_new:
            parent_info = _quiet(
                lambda: _osf_listing(parent_urls_new, pb, cache, max_requests, records_only)
            )
            osf_out["parent_info"] = parent_info
            cut_urls.extend(_cut_urls(parent_info))
            short_urls.extend(_short_urls(parent_info))
            if "kind" in parent_info.columns:
                parent_files = _osf_files(parent_info)
                if len(parent_files) > 0:
                    osf_files_df = bind_rows(
                        [
                            osf_files_df,
                            _osf_file_frame(
                                parent_files,
                                vals(parent_files["repo_name"]),
                                _osf_full_listings(parent_info, [*cut_urls, *short_urls]),
                            ),
                        ]
                    )
            # a parent OSF cannot list (no osf_type) counts as closed
            p_urls = vals(parent_info["osf_url"])
            p_types = (
                vals(parent_info["osf_type"])
                if "osf_type" in parent_info.columns
                else [None] * len(p_urls)
            )
            p_in = r_in(p_urls, parent_urls_new)
            closed_parent_urls = unique(
                u
                for u, t, isin in zip(p_urls, p_types, p_in, strict=True)
                if isin and (_na(t) or t == "private")
            )
            closed_parent_urls = unique([*closed_parent_urls, *setdiff(parent_urls_new, p_urls)])

        # A project and a registration made from it, both with files under the project's
        # address: a registration is a frozen copy of the project, and listing both repeated
        # their files. Of the project's own files and each registration's, the group with the
        # most files is kept; on a tie the project, which is the later state (#695, point 27).
        if reg_pairs and len(osf_files_df) > 0 and "reg_source" in osf_files_df.columns:
            drop = [False] * len(osf_files_df)
            f_repo = vals(osf_files_df["repo_url"])
            f_src = vals(osf_files_df["reg_source"])
            for p in unique(par for _, par in reg_pairs):
                rows = [i for i, u in enumerate(f_repo) if u == p]
                if not rows:
                    continue
                group = ["" if _na(f_src[i]) else f_src[i] for i in rows]
                counts: dict[str, int] = {}
                for g in group:
                    counts[g] = counts.get(g, 0) + 1
                if len(counts) < 2:
                    continue
                top = max(counts.values())
                keep_names = sorted((g for g, c in counts.items() if c == top), key=r_sort_key)
                keep = "" if "" in keep_names else keep_names[0]
                for i, g in zip(rows, group, strict=True):
                    if g != keep:
                        drop[i] = True
            osf_files_df = take(osf_files_df, [not d for d in drop])
        if "reg_source" in osf_files_df.columns:
            osf_files_df = osf_files_df.drop(columns="reg_source")

        # Every parent needs a repos row for each paper that links one of its registrations
        # (metacheck 0.5.2; it went to the first paper with an OSF link): closed ones flagged,
        # public ones plain.
        if reg_pairs:
            have = linked_pairs()
            via = [
                (p, u, par)
                for p, u in osf_linked
                for reg, par in reg_pairs
                if reg == u and (p, par) not in have
            ]
            if via:
                # the registration(s) each paper's files came from, for the report
                regs: dict[tuple[Any, Any], list[str]] = {}
                for p, u, par in via:
                    regs.setdefault((p, par), []).append(u)
                new = list(regs)
                file_urls = vals(osf_files_df["repo_url"]) if "repo_url" in osf_files_df else []
                has_files = r_in([par for _, par in new], file_urls)
                is_closed = r_in([par for _, par in new], closed_parent_urls)
                errors: list[str | None] = []
                for pair, hf, closed in zip(new, has_files, is_closed, strict=True):
                    if closed and hf:
                        errors.append(
                            "closed registration source (files retrieved from registration: "
                            f"{', '.join(regs[pair])})"
                        )
                    elif closed:
                        errors.append("closed registration source")
                    else:
                        errors.append(None)
                repos.add(repo_rows([p for p, _ in new], [par for _, par in new], "osf", errors))

        # Registrations with no parent keep their own URL for their files: that URL gets a
        # repos row back, for each paper that links it.
        if "repo_url" in osf_files_df.columns:
            fr = set(vals(osf_files_df["repo_url"]))
            have = linked_pairs()
            orphan = [(p, u) for p, u in osf_linked if u in fr and (p, u) not in have]
            if orphan:
                repos.add(
                    repo_rows([p for p, _ in orphan], [u for _, u in orphan], "osf", NA_SCALAR)
                )
    except Exception as e:
        msg = condition_message(e)
        # a link removed above (a registration, to be replaced by its source
        # project) comes back with the error, holding the files already listed
        # for it: R's handler finds nothing left to flag, and the paper
        # reported "no repositories found" (UPSTREAM_ISSUES U122)
        # (only registrations: a link removed as no storage location at all,
        # such as a user page, stays removed)
        present = set(vals(repos.df["repo_url"]))
        registrations = {reg for reg, _ in reg_pairs}
        lost = [u for u in unique(osf_urls) if u not in present and u in registrations]
        if lost:
            repos.add(repo_rows(osf_paper_id, lost, "osf", msg))
            back: dict[str, Any] = {}
            for reg, parent in reg_pairs:
                back.setdefault(parent, reg)
            if back and "repo_url" in osf_files_df.columns and len(osf_files_df) > 0:
                present = set(vals(repos.df["repo_url"]))
                moved = [
                    u if u in present else back.get(u, u) for u in vals(osf_files_df["repo_url"])
                ]
                osf_files_df = osf_files_df.assign(
                    repo_url=pd.Series(moved, index=osf_files_df.index, dtype="string")
                )
        repos.flag_unflagged(osf_urls, msg)
    # A registration's files are kept under the project it was registered from, so that project
    # counts as listed in part as well.
    reg_map_final: dict[Any, str] = {}
    for name, parent in reg_pairs:
        reg_map_final.setdefault(name, parent)
    osf_out["reg_parent"] = reg_map_final
    cut_urls[:] = unique([*cut_urls, *(reg_map_final[u] for u in cut_urls if u in reg_map_final)])
    short_urls[:] = unique(
        [*short_urls, *(reg_map_final[u] for u in short_urls if u in reg_map_final)]
    )
    return osf_files_df


def _cut_urls(listing: pd.DataFrame) -> list[str]:
    """The ``repo_name`` of the OSF listings that stopped at their request limit."""
    if "listing_cut" not in listing.columns or "repo_name" not in listing.columns:
        return []
    cut = listing["listing_cut"].fillna(False).to_numpy(dtype=bool)
    return unique(u for u, c in zip(vals(listing["repo_name"]), cut, strict=True) if c)


def _short_urls(listing: pd.DataFrame) -> list[str]:
    """The ``repo_name`` of the OSF listings part of which the OSF refused (``listing_short``)."""
    if "listing_short" not in listing.columns or "repo_name" not in listing.columns:
        return []
    short = listing["listing_short"].fillna(False).to_numpy(dtype=bool)
    return unique(u for u, c in zip(vals(listing["repo_name"]), short, strict=True) if c)


# -- GitHub / GitLab ----------------------------------------------------------


def list_git(
    repos: Repos,
    urls: list[str],
    host: str,
    cache: bool,
    pb: Any = None,
    records_only: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The GitHub / GitLab block: the whole tree of each repository, its licence and README.

    For GitHub also the repository's own description, from the same metadata request (title,
    owner and the name the account gives itself, dates, topics, stars, forks), for whose
    repository it is (metacheck #634). The README's text is one plain file request per listed
    repository (not the rate-limited API), not made with *records_only*.
    """
    from metacheck._r import bind_rows
    from metacheck.archives import _tick
    from metacheck.archives.info_cache import (
        _repo_info_cache_get,
        _repo_info_cache_put,
        _repo_info_list_ok,
    )

    if host == "github":
        from metacheck.archives.github import github_tree_files as tree_files
    else:
        from metacheck.archives.gitlab import gitlab_tree_files as tree_files

    files_df = placeholder()
    if not urls:
        return files_df, meta_frame()

    from metacheck.archives.link_versions import _repo_link_unhyphenated

    if host == "github":
        from metacheck.archives.github import github_repo as exists
    else:
        from metacheck.archives.gitlab import gitlab_repo as exists
    invalid = f"invalid or inaccessible {'GitHub' if host == 'github' else 'GitLab'} repository"

    from metacheck.archives._parallel import map_ordered

    def _fetch_git(url: str) -> Any:
        cached = _repo_info_cache_get(host, url) if cache is True else None
        # a GitHub listing stored before the repository's own description was kept (`info`)
        # is asked for again
        if cached is not None and (host != "github" or cached.get("info") is not None):
            return cached
        try:
            result = tree_files(url)
        except Exception as e:
            result = {
                "gated": True,
                "reason": condition_message(e),
                "files": None,
                "default_branch": None,
            }
            if host == "gitlab":
                result["license"] = None
        # A repository that does not exist may have a hyphen a line break added
        # ("Betha-nyL/DeepKoopman"): the form without it is listed instead, and `repo_url`
        # names it (archives/link_versions.py).
        if result.get("reason") == invalid:
            alt = _repo_link_unhyphenated(url, exists)
            if alt is not None:
                try:
                    alt_result = tree_files(alt)
                except Exception:
                    alt_result = None
                if alt_result is not None and alt_result.get("gated") is not True:
                    result = {**alt_result, "repo_url": alt}
        if cache is True and _repo_info_list_ok(result):
            _repo_info_cache_put(host, url, result)
        return result

    results: dict[str, Any] = dict(zip(urls, map_ordered(_fetch_git, urls), strict=True))

    # the links found without a hyphen take the place of the links as written
    moved = {u: r["repo_url"] for u, r in results.items() if not _na(r.get("repo_url"))}
    if moved:
        repos.df = (
            repos.df.assign(
                repo_url=pd.Series(
                    [moved.get(u, u) for u in vals(repos.df["repo_url"])],
                    dtype="string",
                    index=repos.df.index,
                )
            )
            .drop_duplicates()
            .reset_index(drop=True)
        )
        results = {moved.get(u, u): r for u, r in results.items()}
        urls = unique(moved.get(u, u) for u in urls)

    for url in urls:
        r = results[url]
        if r.get("gated") is True:
            reason = r.get("reason")
            repos.flag([url], reason)
            warn_msg = f"Repository {url} was not listed: {reason}."
            if repos.defer_warnings:
                repos.warnings_.append(warn_msg)
            else:
                warnings.warn(warn_msg, stacklevel=3)
            label = "GitHub" if host == "github" else "GitLab"
            _tick(pb, f"Skipping {label} repo ({reason}): {url}")

    # symbolic links, left out of the files (#700); GitLab's are added to GitHub's
    link_frames = [
        pd.concat(
            [pd.DataFrame({"repo_url": pd.Series([u] * len(lk), dtype="string")}), lk], axis=1
        )
        for u, r in results.items()
        if (lk := r.get("links")) is not None and len(lk) > 0
    ]
    if link_frames:
        before = [] if repos.symlinks is None else [repos.symlinks]
        repos.symlinks = bind_rows([*before, *link_frames]).reset_index(drop=True)

    good = [
        r.get("files")
        for r in results.values()
        if r.get("gated") is not True and r.get("files") is not None
    ]
    if good:
        file_list = bind_rows(good)
        types = _col(file_list, "type")
        if types is None:
            file_list = file_list.iloc[0:0]
        else:
            # a file of no known type stays in (`!(type %in% "dir")`); only folders go
            file_list = take(file_list, [t is None or t != "dir" for t in types])
        if len(file_list) > 0:
            files_df = r_frame(
                [
                    ("repo_url", _col(file_list, "repo"), "string"),
                    ("file_name", _col(file_list, "name"), "string"),
                    ("file_path", _col(file_list, "path"), "string"),
                    ("file_url", _col(file_list, "download_url"), "string"),
                    ("file_location", NA_SCALAR, "string"),
                    ("file_size", _col(file_list, "size"), "float64"),
                    ("file_type", _col(file_list, "type"), "string"),
                ],
                tibble=True,
            )

    licenses = [empty_or(results[u].get("license"), None) for u in urls]
    return files_df, _git_meta(results, urls, host, licenses, cache, records_only)


def _git_meta(
    results: Mapping[str, Any],
    urls: list[str],
    host: str,
    licenses: list[Any],
    cache: bool,
    records_only: bool,
) -> pd.DataFrame:
    """The GitHub / GitLab rows of ``repo_metadata``."""
    from metacheck.archives._parallel import map_ordered
    from metacheck.archives.ownership import _repo_readme_from_listing

    def readme(r: Mapping[str, Any]) -> str | None:
        if r.get("gated") is True or records_only:
            return None
        try:
            return _repo_readme_from_listing(r.get("files"))
        except Exception:
            return None

    readmes = map_ordered(lambda u: readme(results[u]), urls)
    cols: list[tuple[str, Any, str]] = [
        ("repo_url", urls, "string"),
        ("doi", NA_SCALAR, "string"),
        ("license", licenses, "string"),
        ("readme", readmes, "string"),
    ]
    if host == "github":
        from metacheck.archives.github import _github_owner_names

        def info(name: str) -> list[str | None]:
            out = []
            for u in urls:
                v = (results[u].get("info") or {}).get(name)
                if isinstance(v, list | tuple):
                    v = v[0] if v else None
                out.append(None if _na(v) else _as_chr(v))
            return out

        def as_int(values: list[str | None]) -> list[Any]:
            out: list[Any] = []
            for v in values:
                try:
                    out.append(None if v is None else int(float(v)))
                except ValueError:
                    out.append(None)
            return out

        owners = info("owner")
        cols += [
            ("title", info("full_name"), "string"),
            ("creators", owners, "string"),
            ("published", info("created"), "string"),
            ("updated", info("pushed"), "string"),
            ("description", info("description"), "string"),
            ("keywords", info("topics"), "string"),
            ("homepage", info("homepage"), "string"),
            ("owner_type", info("owner_type"), "string"),
            # the name the account gives itself, for whose repository it is (#634)
            ("owner_name", _github_owner_names(owners, cache=cache), "string"),
            ("stars", as_int(info("stars")), "Int64"),
            ("forks", as_int(info("forks")), "Int64"),
            (
                "is_fork",
                [{"TRUE": True, "FALSE": False}.get(v or "") for v in info("fork")],
                "boolean",
            ),
        ]
    return r_frame(cols)


# -- ResearchBox, DSpace --------------------------------------------------------


def _filter_not_dir(df: pd.DataFrame) -> pd.DataFrame:
    """``dplyr::filter(!isdir)`` (``NA`` rows dropped)."""
    if "isdir" not in df.columns:
        raise RError("ℹ In argument: `!isdir`.\nCaused by error:\n! object 'isdir' not found")
    keep = [(not _na(v)) and not bool(v) for v in vals(df["isdir"])]
    return take(df, keep)


def list_researchbox(
    repos: Repos,
    urls: list[str],
    pb: Any,
    cache: bool = False,
    max_file_size: float = 100,
    max_download_size: float = 500,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The ResearchBox block (the box is downloaded and unzipped to list it).

    Returns the files and the licence of each box that was downloaded (one
    ``box_meta`` request per box; a box that could not be downloaded is not
    asked about again). ResearchBox puts every box under CC BY 4.0, but names
    it in each box's metadata since 2026-10. The download limits apply to the boxes too (#699).
    """
    from metacheck.archives.researchbox import (
        _rbox_box_meta,
        _rbox_code,
        _rbox_id,
        rbox_file_download,
    )

    files_df = placeholder()
    meta = meta_frame()
    if not urls:
        return files_df, meta
    try:
        # the download limits apply to the boxes too (#699)
        rb = rbox_file_download(
            urls,
            pb=pb,
            cache=cache,
            max_file_size=max_file_size,
            max_download_size=max_download_size,
        )
        if rb is None:
            raise RError("no applicable method for 'filter' applied to an object of class \"NULL\"")
        # Each box that could not be retrieved (refused, removed, ResearchBox's
        # hourly limit) gets its own reason. Only a failure of every box was
        # reported before; one failed box among several lost its files silently.
        failed = rb.attrs.get("failed")
        if failed is not None and len(failed) > 0:
            reasons: dict[Any, str] = {}
            for u, e, n in zip(
                vals(failed["rb_url"]), vals(failed["error"]), vals(failed["name"]), strict=True
            ):
                if _na(n):
                    # a box the download limits left out was served, but not downloaded
                    over = not _na(e) and re.search("download budget|download limits", e)
                    reasons.setdefault(
                        u,
                        f"The box was not downloaded: {e}"
                        if over
                        else f"ResearchBox did not serve the box: {e}",
                    )
            repos.fill_errors(reasons)
            # the API answers "does not exist or is not public"; the web page asks
            # for a captcha. A link with its passcode that fails this way is not a
            # box readers were meant to open without it.
            repos.rb_not_public = unique(
                u
                for u, e, n in zip(
                    vals(failed["rb_url"]), vals(failed["error"]), vals(failed["name"]), strict=True
                )
                if _na(n)
                and not _na(e)
                and re.search(
                    "does not exist or is not public|not public: ResearchBox asks for a captcha", e
                )
                and _rbox_code(u) is None
            )
        rb = _filter_not_dir(rb)
        names = _col(rb, "name")
        files_df = r_frame(
            [
                ("repo_url", _col(rb, "rb_url"), "string"),
                ("file_name", None if names is None else [r_basename(n) for n in names], "string"),
                ("file_path", names, "string"),
                ("file_url", _col(rb, "rb_url"), "string"),
                ("file_location", _col(rb, "file_location"), "string"),
                ("file_size", _col(rb, "size"), "float64"),
                ("file_type", _col(rb, "type"), "string"),
            ]
        )
    except Exception as e:
        repos.flag(urls, condition_message(e))

    errored = [
        u
        for u, e in zip(vals(repos.df["repo_url"]), vals(repos.df["repo_error"]), strict=True)
        if not _na(e)
    ]
    rb_ok = setdiff(urls, errored)
    if rb_ok:
        licenses: list[str | None] = []
        statuses: list[str | None] = []
        for u in rb_ok:
            try:
                m = _rbox_box_meta(u, cache=cache)
                licenses.append(_as_chr(m["RB_license"].iloc[0]))
                statuses.append(_as_chr(m["RB_status"].iloc[0]))
            except Exception:
                licenses.append(None)
                statuses.append(None)
        meta = meta_frame(rb_ok, NA_SCALAR, licenses)
        # A box read through its peer-review link is private unless ResearchBox says
        # it is public; without a key the status is not known, and the passcode in
        # the link shows it is a link meant for peer review.
        rb_vo = [
            u
            for u, s in zip(rb_ok, statuses, strict=True)
            if _rbox_code(u) is not None and s != "public"
        ]
        if rb_vo:
            keys: dict[Any, Any] = {}
            for pid, u in zip(vals(repos.df["paper_id"]), vals(repos.df["repo_url"]), strict=True):
                if u in rb_vo:
                    keys.setdefault((pid, u), None)
            rows = list(keys)
            repos.rb_view_only = view_only_frame(
                [p for p, _ in rows],
                [u for _, u in rows],
                [f"https://researchbox.org/{_rbox_id(u)}" for _, u in rows],
            )
    return files_df, meta


def _named_lookup(named: Mapping[str, Any] | None, keys: Sequence[str]) -> list[Any] | None:
    """``unname(x[keys])`` for an R named vector (``None`` when *x* is ``NULL``)."""
    if not named:
        return None
    return [named.get(k) for k in keys]


def _add_record_types(repos: Repos, named: Mapping[str, Any] | None) -> None:
    """``repo_record_type <- c(repo_record_type, attr(file_list, "record_type"))``."""
    if named:
        repos.add_record_types(list(named.keys()), list(named.values()))


def list_dspace(
    repos: Repos, urls: list[str], pb: Any, cache: bool
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The legacy DSpace block (PsychArchives and other DSpace 5/6 hosts)."""
    from metacheck.archives.psycharchives import _psycharchives_file_lists

    files_df = placeholder()
    meta = meta_frame()
    if not urls:
        return files_df, meta
    try:
        # psycharchives_file_download(), and the items it could not find
        pa, unfound = _psycharchives_file_lists(urls, pb=pb, cache=cache)
        # an item that could not be found is reported like other failed
        # repositories; R leaves it unflagged (or, when every item of several
        # failed, stores its join error: UPSTREAM_ISSUES U43)
        if unfound:
            repos.flag(unfound, _DSPACE_UNFOUND)
        attrs = pa.attrs if isinstance(pa, pd.DataFrame) else {}
        _add_record_types(repos, attrs.get("record_type"))
        rights = attrs.get("rights") or None
        if rights:
            restricted = [
                k
                for k, v in rights.items()
                if not _na(v) and grepl("restricted|embargo", str(v), ignore_case=True)
            ]
            if restricted:
                repos.flag(restricted, "restricted access")
        # the licence is dc.rights.license / dc.rights.uri; dc.rights is the
        # access level ("restrictedAccess"), which metacheck reported as the
        # licence before 0.3.3
        doi = attrs.get("doi") or None
        license_ = attrs.get("license") or None
        if rights or doi or license_:
            meta = r_frame(
                [
                    ("repo_url", urls, "string"),
                    ("doi", _named_lookup(doi, urls), "string"),
                    ("license", _named_lookup(license_, urls), "string"),
                ]
            )
        if pa is not None and len(pa) > 0:
            pa = _filter_not_dir(pa)
            names = _col(pa, "name")
            files_df = r_frame(
                [
                    ("repo_url", _col(pa, "pa_url"), "string"),
                    ("file_name", names, "string"),
                    ("file_path", names, "string"),
                    ("file_url", _col(pa, "file_url"), "string"),
                    ("file_location", _col(pa, "file_location"), "string"),
                    ("file_size", _col(pa, "size"), "float64"),
                    ("file_type", _col(pa, "type"), "string"),
                ]
            )
    except Exception as e:
        repos.flag_unflagged(urls, condition_message(e))
    return files_df, meta


def list_dspace7(repos: Repos, urls: list[str], pb: Any) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The DSpace 7+ block: its files, and each item's DOI and licence."""
    from metacheck.archives.dspace7 import _dspace7_file_lists

    files_df = placeholder()
    meta = meta_frame()
    if not urls:
        return files_df, meta
    try:
        # dspace7_file_download(), and the items it could not find (an item
        # without files was found): reported like other failed repositories;
        # R leaves them unflagged, or stores its join error when every item of
        # several could not be found (UPSTREAM_ISSUES U43)
        ds, unfound = _dspace7_file_lists(urls, pb=pb)
        if unfound:
            repos.flag(unfound, _DSPACE_UNFOUND)
        # the items' DOI and licence, carried in the listing's attrs
        attrs = ds.attrs if isinstance(ds, pd.DataFrame) else {}
        _add_record_types(repos, attrs.get("record_type"))
        doi = attrs.get("doi") or None
        license_ = attrs.get("license") or None
        if doi or license_:
            meta = r_frame(
                [
                    ("repo_url", urls, "string"),
                    ("doi", _named_lookup(doi, urls), "string"),
                    ("license", _named_lookup(license_, urls), "string"),
                ]
            )
        if ds is not None and len(ds) > 0:
            ds = _filter_not_dir(ds)
            names = _col(ds, "name")
            files_df = r_frame(
                [
                    ("repo_url", _col(ds, "dspace7_url"), "string"),
                    ("file_name", names, "string"),
                    ("file_path", names, "string"),
                    ("file_url", _col(ds, "file_url"), "string"),
                    ("file_location", _col(ds, "file_location"), "string"),
                    ("file_size", _col(ds, "size"), "float64"),
                    ("file_type", _col(ds, "type"), "string"),
                ]
            )
    except Exception as e:
        repos.flag(urls, condition_message(e))
    return files_df, meta


# -- data repositories with a JSON file list ------------------------------------


def _meta_scalar(v: Any) -> str | None:
    """``as.character(v)`` of a cell that must hold one value (``None`` otherwise)."""
    if isinstance(v, list | tuple):
        if len(v) != 1:
            return None
        v = v[0]
    if isinstance(v, Mapping | pd.DataFrame | list | tuple) or _na(v):
        return None
    return _as_chr(v)


def _meta_people(x: Any) -> str | None:
    """Port of ``.meta_people()`` (R/utils.R): people as ``"Name; Name"``.

    A person may be a name, or a record with ``name``, ``full_name``, ``fullName``, or
    ``firstName`` and ``lastName`` (Zenodo, Dryad, Dataverse and Figshare differ).
    """
    if x is None or (isinstance(x, Sized) and not isinstance(x, str) and len(x) == 0):
        return None
    if not isinstance(x, list | tuple | Mapping | pd.DataFrame) and _na(x):
        return None

    def one(p: Any) -> str | None:
        if p is None:
            return None
        if isinstance(p, list | tuple):
            if any(isinstance(e, Mapping | list | tuple) for e in p):
                return None
            return " ".join(str(_as_chr(e)) for e in p if not _na(e))
        if not isinstance(p, Mapping):
            return None if _na(p) else _as_chr(p)
        nm = next((p[k] for k in ("name", "full_name", "fullName") if p.get(k) is not None), None)
        if nm is None and (p.get("firstName") is not None or p.get("lastName") is not None):
            nm = f"{p.get('firstName') or ''} {p.get('lastName') or ''}"
        if nm is None:
            return None
        parts = nm if isinstance(nm, list | tuple) else [nm]
        return " ".join("NA" if _na(e) else str(_as_chr(e)) for e in parts)

    if isinstance(x, pd.DataFrame):
        v = [
            one({k: (None if _na(c) else c) for k, c in row.items()})
            for row in x.to_dict("records")
        ]
    elif isinstance(x, Mapping):
        v = [one(p) for p in x.values()]
    elif isinstance(x, list | tuple):
        v = [one(p) for p in x]
    else:
        v = [_as_chr(x)]
    out = [s.strip() for s in v if s is not None]
    out = [s for s in out if s]
    return "; ".join(dict.fromkeys(out)) if out else None


def _meta_col(df: pd.DataFrame, cols: Sequence[str], fun: Callable[[Any], Any]) -> list[str | None]:
    """Port of ``.meta_col()`` (R/utils.R): one text value per row from the first of *cols*.

    *fun* turns one cell into one string; a cell it cannot read (an error, no value, an empty
    string) is ``None``.
    """
    n = len(df)
    col = next((c for c in cols if c in df.columns), None)
    if col is None:
        return [None] * n
    out: list[str | None] = []
    for v in df[col].tolist():
        try:
            got = fun(v)
        except Exception:
            got = None
        out.append(None if got is None or _na(got) or got == "" else str(got))
    return out


def _meta_from(info: pd.DataFrame, url_col: str) -> pd.DataFrame:
    """``meta_rows()``: each record's repo_url, doi, licence and own description.

    A missing column (a listing without doi or license, such as the table of
    links that all failed) is ``NA``; a bare ``as.character(NULL)`` would make
    ``data.frame()`` fail and the block report that for every link in place of
    each link's real reason (metacheck #476; UPSTREAM_ISSUES U122).

    The deposit's own description is kept too (title, creators and their ORCID iDs, date,
    description, keywords, type, related works, the submitting institute): the ``*_info()``
    functions fetch it in the request that lists the files, and it tells the paper's own deposit
    from one it reuses (metacheck #634). A platform whose table lacks a field gets NA there.
    """
    from metacheck.utils import _col_chr, _meta_orcids, _meta_text

    def date10(v: Any) -> str | None:
        s = _meta_scalar(v)
        return None if s is None else s[:10]

    columns = [
        ("repo_url", _col_chr(info, url_col)),
        ("doi", _col_chr(info, "doi")),
        ("license", _col_chr(info, "license")),
        ("title", _meta_col(info, ("title", "name"), lambda v: _meta_text(v, 300))),
        ("creators", _meta_col(info, ("creators", "authors"), _meta_people)),
        ("creator_orcids", _meta_col(info, ("orcids", "creators", "authors"), _meta_orcids)),
        ("published", _meta_col(info, ("publication_date", "date_created"), date10)),
        ("description", _meta_col(info, ("description",), _meta_text)),
        ("keywords", _meta_col(info, ("keywords", "tags"), _meta_people)),
        # the record's type ("dataset", "software", "preprint") and the works it names
        # ("isSupplementTo:<the article's DOI>"), from the same answer
        ("resource_type", _meta_col(info, ("resource_type",), _meta_scalar)),
        ("resource_subtype", _meta_col(info, ("resource_subtype",), _meta_scalar)),
        ("related", _meta_col(info, ("related",), _meta_scalar)),
        # the institute that submitted it (sequence archives, metacheck #660)
        (
            "organisation",
            _meta_col(info, ("organisation", "center_name"), lambda v: _meta_text(v, 300)),
        ),
    ]
    return r_frame([(name, values, "string") for name, values in columns])


def link_errors(repos: Repos, info: pd.DataFrame, url_col: str) -> None:
    """``link_errors()``: each link's own reason from an ``*_info()`` table.

    "unfound", "parse_error" and the like are written to ``repo_error``, so a
    link that could not be looked up is reported in ``gated_repos`` rather than
    dropped without a word (metacheck #476). A reason already recorded is kept.
    """
    from metacheck.utils import _col_chr

    err = _col_chr(info, "error")
    urls = _col_chr(info, url_col)
    pairs = [(u, e) for u, e in zip(urls, err, strict=True) if e is not None]
    if not pairs:
        return
    first: dict[Any, str] = {}
    for u, e in pairs:
        first.setdefault(u, e)
    repos.fill_errors(first)


def _api_listing(
    repos: Repos,
    urls: list[str],
    info_fn: Callable[[], pd.DataFrame],
    url_col: str,
    row_fn: Callable[[dict[str, Any], Any], dict[str, Any]],
    record_type_col: str | None = None,
    info_out: dict[str, Any] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The shared shape of the Zenodo, Dataverse, Figshare, Dryad, ReShare,
    4TU.ResearchData, Mendeley Data, DataONE and LDbase blocks.

    *record_type_col* names the column of the info table holding each record's own type
    (Zenodo's ``resource_type``, ReShare's ``record_type``), kept for the "Publications" step.
    *info_out*, when given, receives the info table under *url_col*.
    """
    from metacheck.utils import _col_chr

    files_df = placeholder()
    meta = meta_frame()
    if not urls:
        return files_df, meta
    try:
        info = info_fn()
        if info_out is not None:
            info_out[url_col] = info
        if len(info) > 0 and record_type_col is not None and record_type_col in info.columns:
            repos.add_record_types(_col_chr(info, url_col), _col_chr(info, record_type_col))
        if len(info) > 0:
            meta = _meta_from(info, url_col)
            link_errors(repos, info, url_col)
            # a Dryad dataset whose listing Dryad could not give in full
            if url_col == "dryad_url":
                repos.note_incomplete(info, url_col)
        if len(info) > 0 and "files" in info.columns:
            files_df = _repo_standard_files(info, url_col, row_fn)
            if "file_restricted" in files_df.columns and not any(
                v is True for v in vals(files_df["file_restricted"])
            ):
                files_df = files_df.drop(columns="file_restricted")
    except Exception as e:
        # an informative error already recorded (e.g. a Figshare private share
        # link) is kept
        repos.flag_unflagged(urls, condition_message(e))
    return files_df, meta


def list_ldbase(
    repos: Repos, urls: list[str], pb: Any, cache: bool
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The LDbase block: no API, ``ldbase_info()`` reads the public pages.

    A project lists every item in its hierarchy, each item's file in a folder
    named after the item. Pages give no file sizes; ``download_repo_files()``
    asks the host for them when it needs them.
    """
    from metacheck._r import bind_rows
    from metacheck.archives.ldbase import ldbase_info

    files_df = placeholder()
    meta = meta_frame()
    if not urls:
        return files_df, meta
    try:
        info = _quiet(lambda: ldbase_info(urls, pb=pb, cache=cache))
        if len(info) > 0:
            meta = _meta_from(info, "ldbase_url")
            link_errors(repos, info, "ldbase_url")
            # a project some of whose items could not be read
            repos.note_incomplete(info, "ldbase_url")
        if len(info) > 0 and "files" in info.columns:
            parts = []
            url_col = vals(info["ldbase_url"])
            for i, files_i in enumerate(info["files"].tolist()):
                if not isinstance(files_i, pd.DataFrame) or len(files_i) == 0:
                    continue
                n = len(files_i)
                parts.append(
                    r_frame(
                        [
                            ("repo_url", _as_chr(url_col[i]), "string"),
                            ("file_name", vals(files_i["file_name"]), "string"),
                            ("file_path", vals(files_i["file_path"]), "string"),
                            ("file_url", vals(files_i["file_url"]), "string"),
                            ("file_location", [None] * n, "string"),
                            ("file_size", [None] * n, "float64"),
                        ]
                    )
                )
            files_df = _typed_listing(bind_rows(parts) if parts else pd.DataFrame())
    except Exception as e:
        repos.flag_unflagged(urls, condition_message(e))
    return files_df, meta


_DEPOSIT_TYPES = ("data", "code", "stats", "archive")


def drop_publications(
    repos: Repos,
    files: list[tuple[str, pd.DataFrame]],
    metas: list[tuple[str, pd.DataFrame]],
    out: dict[str, Any] | None = None,
    cache: bool = False,
    skip_on_api_limit: bool = False,
) -> tuple[list[pd.DataFrame], list[pd.DataFrame]]:
    """The "Publications" step (metacheck #636, #637): a paper, book or thesis is not a deposit.

    A DSpace, EPrints, Zenodo or other Invenio record whose own type says it is a publication
    (:func:`metacheck.archives.repo_kind._repo_publication_type`) and that holds no data or code
    file (data, code, a statistics file or an archive) is ignored with its files. A record that
    gives no type is ignored only when it lists files and none of them is data or code. A record
    whose type says publication, and whose only file that may hold data is a zip (three at most),
    is read inside first (one range request per zip, :func:`~metacheck.archives.zip_peek.zip_peek`
    with *cache* and *skip_on_api_limit*, also when ``peek_zips`` is FALSE): a report's zipped
    citation file is no data; a zip that cannot be read keeps the record a deposit. *files*
    and *metas* are ``(platform, table)`` pairs; only the four institutional platforms'
    tables are filtered. Returns the tables, in order.

    *out*, when given, receives what the ownership step needs to say what each publication is
    (metacheck #634): ``"urls"`` (the links ignored), ``"meta"`` and ``"files"`` (their records
    and files; ``None`` when there are none).
    """
    from metacheck.archives.repo_kind import _repo_publication_type

    inst = ("dspace", "dspace7", "reshare", "zenodo")
    mask = repos.df["repo_type"].isin(inst).fillna(False).to_numpy(dtype=bool)
    inst_urls = [u for u in unique(repos.df["repo_url"][mask].tolist()) if u is not None]
    drop: set[str] = set()
    if inst_urls:
        tables = [f for name, f in files if name in inst and "repo_url" in f.columns]
        kinds = []
        for u in inst_urls:
            ks: list[Any] = []
            for f in tables:
                hit = r_in(vals(f["repo_url"]), [u])
                ks.extend(t for t, h in zip(vals(f["file_type"]), hit, strict=True) if h)
            kinds.append(ks)
        is_pub = _repo_publication_type([repos.record_types.get(u) for u in inst_urls])
        for j, pub in enumerate(is_pub):
            if pub is True:
                kinds[j] = _publication_zip_kinds(
                    inst_urls[j], kinds[j], tables, cache, skip_on_api_limit
                )
        for u, pub, ks in zip(inst_urls, is_pub, kinds, strict=True):
            no_data = not any(k in _DEPOSIT_TYPES for k in ks)
            listed = len(ks) > 0
            if (pub is True and no_data) or (pub is None and listed and no_data):
                drop.add(u)
    if out is not None:
        from metacheck._r import bind_rows

        pub_urls = [u for u in inst_urls if u in drop]
        out["urls"] = pub_urls
        out["meta"] = out["files"] = None
        if pub_urls:

            def keep_pub(df: pd.DataFrame) -> pd.DataFrame | None:
                if "repo_url" not in df.columns:
                    return None
                return df[df["repo_url"].isin(pub_urls).fillna(False)].reset_index(drop=True)

            # in R's order: DSpace, DSpace 7, ReShare, Zenodo
            meta_of = {name: m for name, m in metas if name in inst}
            files_of = {name: f for name, f in files if name in inst}
            out["meta"] = bind_rows(
                [
                    m
                    for name in inst
                    if name in meta_of and (m := keep_pub(meta_of[name])) is not None
                ]
            ).reset_index(drop=True)
            inst_files = bind_rows([files_of[name] for name in inst if name in files_of])
            out["files"] = keep_pub(inst_files)
    if drop:
        repos.df = repos.df[~repos.df["repo_url"].isin(drop).fillna(False)].reset_index(drop=True)

    def cut(name: str, df: pd.DataFrame) -> pd.DataFrame:
        if drop and name in inst and "repo_url" in df.columns:
            return df[~df["repo_url"].isin(drop).fillna(False)].reset_index(drop=True)
        return df

    return [cut(n, f) for n, f in files], [cut(n, m) for n, m in metas]


def _publication_zip_kinds(
    url: str,
    kinds: list[Any],
    tables: list[pd.DataFrame],
    cache: bool,
    skip_on_api_limit: bool,
) -> list[Any]:
    """The file types of a publication's record with its zips read inside (metacheck #636).

    Only when the record's files that may hold data are all archives, at most three zips with a
    ``file_url``: each is read with one range request; the archives' rows are replaced by their
    members' types (a member without a known extension has a missing type). A zip that cannot
    be read leaves *kinds* as they are.
    """
    from metacheck._r import bind_rows
    from metacheck.archives import zip_peek as zp
    from metacheck.archives.github import _file_types_table

    if "archive" not in kinds or any(k in ("data", "code", "stats") for k in kinds):
        return kinds
    inst_files = bind_rows(tables) if tables else pd.DataFrame()
    if not len(inst_files) or "file_type" not in inst_files.columns:
        return kinds
    hit = [
        h and t == "archive"
        for h, t in zip(
            r_in(vals(inst_files["repo_url"]), [url]), vals(inst_files["file_type"]), strict=True
        )
    ]
    d = take(inst_files, hit).reset_index(drop=True)
    names = vals(d["file_name"]) if "file_name" in d.columns else [None] * len(d)
    if not len(d) or len(d) > 3 or not all(zp._is_zip(names)) or "file_url" not in d.columns:
        return kinds
    table = _file_types_table()
    type_of = dict(zip(vals(table["ext"]), vals(table["type"]), strict=True))
    sizes = vals(d["file_size"]) if "file_size" in d.columns else [None] * len(d)
    inner: list[list[Any] | None] = []
    for u, s in zip(vals(d["file_url"]), sizes, strict=True):
        try:
            pk = zp.zip_peek(u, cache=cache, skip_on_api_limit=skip_on_api_limit, size=s)
        except Exception:
            pk = None
        if not isinstance(pk, pd.DataFrame) or not len(pk):
            inner.append(None)
            continue
        exts = zp._file_ext([str(n).lower() for n in vals(pk["name"])])
        inner.append([type_of.get(e) for e in exts])
    if inner and all(i is not None for i in inner):
        return [k for k in kinds if k != "archive"] + [t for i in inner if i for t in i]
    return kinds


def list_ckan(
    repos: Repos, urls: list[str], pb: Any, cache: bool
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The CKAN block (metacheck #637): ``ckan_info()`` reads each dataset's record, one request.

    The files are the resources the portal holds itself, with their sizes; a resource that
    only links to another website is not listed.
    """
    from metacheck._r import bind_rows
    from metacheck.archives.ckan import ckan_info

    files_df = placeholder()
    meta = meta_frame()
    if not urls:
        return files_df, meta
    try:
        info = _quiet(lambda: ckan_info(urls, pb=pb, cache=cache))
        if len(info) > 0:
            meta = _meta_from(info, "ckan_url")
            link_errors(repos, info, "ckan_url")
        if len(info) > 0 and "files" in info.columns:
            parts = []
            url_col = vals(info["ckan_url"])
            for i, files_i in enumerate(info["files"].tolist()):
                if not isinstance(files_i, pd.DataFrame) or len(files_i) == 0:
                    continue
                n = len(files_i)
                parts.append(
                    r_frame(
                        [
                            ("repo_url", _as_chr(url_col[i]), "string"),
                            ("file_name", vals(files_i["file_name"]), "string"),
                            ("file_path", vals(files_i["file_path"]), "string"),
                            ("file_url", vals(files_i["file_url"]), "string"),
                            ("file_location", [None] * n, "string"),
                            ("file_size", vals(files_i["file_size"]), "float64"),
                        ]
                    )
                )
            files_df = _typed_listing(bind_rows(parts) if parts else pd.DataFrame())
    except Exception as e:
        repos.flag_unflagged(urls, condition_message(e))
    return files_df, meta


def _f(f: Any, *path: str) -> Any:
    for name in path:
        f = dollar(f, name)
    return f


def _row(name: Any, file_url: Any, size: Any) -> dict[str, Any]:
    chr_name = _as_chr(empty_or(name, None))
    return {
        "file_name": chr_name,
        "file_path": chr_name,
        "file_url": file_url,
        "file_location": None,
        "file_size": _as_num(empty_or(size, None)),
    }


def zenodo_row(_record: dict[str, Any], f: Any) -> dict[str, Any]:
    links = dollar(f, "links")
    file_url = None
    if links is not None:
        self_ = dollar(links, "self")
        if not (self_ is None or (isinstance(self_, list | tuple) and len(self_) == 0)):
            file_url = _as_chr(self_)
    return _row(dollar(f, "key"), file_url, dollar(f, "size"))


def dataverse_row(record: dict[str, Any], f: Any) -> dict[str, Any]:
    from metacheck.archives.dataverse import _dataverse_file_entry

    if "dataverse_host" not in record:
        raise RError("subscript out of bounds")  # R: .dv_info$dataverse_host[[i]] of NULL
    host = _as_chr(record["dataverse_host"])
    # name, size and URL; a file Dataverse converted on upload (a .tab made from
    # a .sav) as it was uploaded (metacheck #582), the same as dataverse_file_download()
    fe = _dataverse_file_entry(f, "NA" if host is None else host)
    row = _row(fe["name"], fe["url"], fe["size"])
    # file_path holds the file's folder within the dataset (A2-4)
    path = fe.get("path")
    if not _na(path):
        row["file_path"] = _as_chr(path)
    # a restricted file is listed but served only on request (the host answers 403)
    row[_RESTRICTED] = dollar(f, "restricted") is True
    return row


def figshare_row(_record: dict[str, Any], f: Any) -> dict[str, Any]:
    row = _row(
        dollar(f, "name"), _as_chr(empty_or(dollar(f, "download_url"), None)), dollar(f, "size")
    )
    # the file's folder in the article, where Figshare gives one (folder_structure)
    path = _as_chr(empty_or(dollar(f, "path"), None))
    if path is not None:
        row["file_path"] = path
    return row


def dryad_row(record: dict[str, Any], f: Any) -> dict[str, Any]:
    href = empty_or(_f(f, "_links", "stash:download", "href"), None)
    file_url = None if _na(href) else "https://datadryad.org" + _as_chr(href)  # type: ignore[operator]
    row = _row(dollar(f, "path"), file_url, dollar(f, "size"))
    # the dataset's own total (storageSize), which download_repo_files()
    # prefers to summing the listed files when it sizes the dataset's zip
    row[_REPO_SIZE] = _as_num(record.get("storage_size"))
    return row


def reshare_row(_record: dict[str, Any], f: Any) -> dict[str, Any]:
    uri = empty_or(dollar(f, "uri"), None)
    file_url = None if _na(uri) else sub("^http://", "https://", _as_chr(uri))
    return _row(dollar(f, "filename"), file_url, dollar(f, "filesize"))


def mendeley_row(_record: dict[str, Any], f: Any) -> dict[str, Any]:
    cd = dollar(f, "content_details")
    if cd is None:
        cd = {}
    return _row(
        dollar(f, "filename"),
        _as_chr(empty_or(dollar(cd, "download_url"), None)),
        dollar(cd, "size"),
    )


def dataone_row(record: dict[str, Any], f: Any) -> dict[str, Any]:
    if "dataone_host" not in record:
        raise RError("subscript out of bounds")  # R: .dataone_info_tbl$dataone_host[[i]] of NULL
    host = record["dataone_host"]
    if "\0api_base" not in record:
        # R: for (h in .dataone_hosts()) if (identical(h$host, host)) api_base <- h$api_base
        # (once per record: the record is shared by its files)
        from metacheck.archives.dataone import _dataone_hosts

        api = None
        for h in _dataone_hosts():
            if h.get("host") == host and not _na(host):
                api = h.get("api_base")
        record["\0api_base"] = api
    api_base = record["\0api_base"]
    pid = dollar(f, "pid")
    file_url = None
    has_pid = not (pid is None or (isinstance(pid, list | tuple) and len(pid) == 0))
    if api_base is not None and has_pid and not _na(pid):
        file_url = f"https://{host}{api_base}object/{url_encode_reserved(_as_chr(pid) or '')}"
    return _row(dollar(f, "key"), file_url, dollar(f, "size"))


# ---------------------------------------------------------------------------
# local files
# ---------------------------------------------------------------------------


def list_local(local_path: Any) -> pd.DataFrame:
    """``local_files(local_path, recursive = TRUE)`` with repository-relative paths."""
    import os

    from metacheck.archives.local import local_files

    df = local_files(local_path, recursive=True)
    if len(df) == 0:
        return df
    locs = vals(df["file_location"])
    roots = vals(df["repo_url"])
    names = vals(df["file_name"])
    paths = []
    for loc, root, name in zip(locs, roots, names, strict=True):
        if _na(loc) or loc == "" or _na(root) or root == "":
            paths.append(name)
            continue
        loc_norm = os.path.realpath(os.path.expanduser(str(loc)))
        root_norm = os.path.realpath(os.path.expanduser(str(root)))
        prefix = os.path.join(root_norm, "")
        if loc_norm.startswith(prefix):
            rel = slashed(loc_norm[len(prefix) :])  # R: "/" on every platform
        elif loc_norm == root_norm:
            rel = r_basename(loc_norm) or ""
        else:
            rel = name
        paths.append(name if rel == "" else rel)
    out = df.copy()
    out["file_path"] = pd.Series(paths, dtype="string")
    # a file file_category() cannot place (most extensions: .zip, .tar.gz,
    # .txt, .pdf, images) takes its type from the extension, as the files of
    # an online repository do, when the extension has one type; R leaves it
    # NA, so a local archive was not counted as one (UPSTREAM_ISSUES U123).
    # file_types lists each extension once since metacheck d52b3fd (.json and
    # .rds: data, .html: web); one listed twice would stay unclassified.
    if "file_type" in out.columns:
        by_ext = [t[0] if len(t) == 1 else None for t in _ext_types(vals(out["file_name"]))]
        out["file_type"] = pd.Series(
            [e if _na(t) else t for t, e in zip(vals(out["file_type"]), by_ext, strict=True)],
            dtype="string",
        )
    return out
