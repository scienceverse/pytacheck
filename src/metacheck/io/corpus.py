"""Paper corpora from the scienceverse/papers repository (port of ``R/import-papers.R``).

metacheck publishes ready-converted corpora (``collabra``, ``jdm``, ...) as
``.rds`` files attached to GitHub releases. ``papers_available()`` lists
them, ``papers_load()`` downloads one and returns a :class:`PaperList`,
``papers_remove()`` deletes a cached copy and ``papers_metadata()`` fetches
a corpus's Dublin Core ``metadata.json``. Many corpora come in two versions:
one read from the publisher's XML (``joc_xml``) and one read from the PDFs by
Grobid (``joc``).

The corpora are R serialisations of paper lists, which no Python package in
our dependency set reads (pyreadr only reads data frames), so this module
reads them (``readRDS()``) with the unserializer of the data checks
(``datacheck/_files_rdata.py``) and turns ``scivrs_paper`` objects into
:class:`~metacheck.papers.Paper` objects.
"""

from __future__ import annotations

import math
import re
import shutil
import tempfile
from collections.abc import Sized
from os import PathLike
from pathlib import Path
from typing import Any, cast

import pandas as pd

from metacheck._r.base import plural, r_round
from metacheck._r.regex import sub
from metacheck.datacheck._files_rdata import NA_INTEGER, RObject, read_rds
from metacheck.io.read import _paper_repair_text

__all__ = ["papers_available", "papers_load", "papers_metadata", "papers_remove"]

DEFAULT_REPO = "scienceverse/papers"
# GitHub gives 30 releases at a time unless asked for more, and 100 at most
_PAGE_SIZE = 100


# ---------------------------------------------------------------------------
# cache + GitHub releases
# ---------------------------------------------------------------------------


def _papers_cache_dir() -> Path:
    """Port of ``R/import-papers.R::.papers_cache_dir()``.

    ``rappdirs::user_data_dir("metacheck", "scienceverse")/papers``, the folder metacheck
    used until it moved to ``tools::R_user_dir("metacheck", "data")``.
    """
    import platformdirs

    return Path(platformdirs.user_data_dir("metacheck", "scienceverse")) / "papers"


def _file_path_sans_ext(name: str) -> str:
    """``tools::file_path_sans_ext()``."""
    return cast(str, sub(r"([^.]+)\.[[:alnum:]]+$", r"\1", name))


def _release_assets_frame(rows: list[tuple[str, str, Any, str, str | None]]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "name": pd.Series([r[0] for r in rows], dtype="string"),
            "tag": pd.Series([r[1] for r in rows], dtype="string"),
            "size": pd.Series([r[2] for r in rows], dtype="Int64"),
            "download_url": pd.Series([r[3] for r in rows], dtype="string"),
            "api_url": pd.Series([r[4] for r in rows], dtype="string"),
        }
    )


def _papers_releases_page(repo: str, page: int) -> list[dict[str, Any]]:
    """Port of ``R/import-papers.R::.papers_releases_page()``: at most 100 releases of a repository."""
    from metacheck import http
    from metacheck.archives.github import _github_config

    url = f"https://api.github.com/repos/{repo}/releases?per_page={_PAGE_SIZE}&page={page}"
    try:
        # a private repository is read with the GitHub token (#369)
        resp = http.request(
            "GET", url, headers={**_github_config(), "Accept": "application/vnd.github+json"}
        )
    except Exception as exc:
        raise ConnectionError(f"Could not reach GitHub API: {exc}") from exc
    if resp is None:
        raise ConnectionError("Could not reach GitHub API: connection failed")
    if resp.status_code != 200:
        # GitHub answers 404 for a private repository it is not shown
        hint = (
            " If the repository is private, set a GitHub token with access to it "
            "(see github_pat())."
            if resp.status_code == 404
            else ""
        )
        raise RuntimeError(f"GitHub API error (status {resp.status_code}): {url}{hint}")
    return cast("list[dict[str, Any]]", resp.json())


def _papers_release_assets(repo: str = DEFAULT_REPO) -> pd.DataFrame:
    """Port of ``R/import-papers.R::.papers_release_assets()``.

    One row per ``.rds`` asset of the repository's releases (``name``,
    ``tag``, ``size``, ``download_url`` and ``api_url``, the address a private
    repository's file is downloaded from with a token). Release tags follow a
    ``{corpus}-{date}`` convention; when a corpus family was re-released,
    only its most recently published release is kept. Drafts, which GitHub shows to people
    who can change the repository, are left out: not everybody can download their files. A
    table without rows when no release has an ``.rds`` asset (metacheck 0.3 returned
    ``NULL``; U18).
    """
    releases: list[dict[str, Any]] = []
    page = 1
    while True:
        new = _papers_releases_page(repo, page)
        releases += [r for r in new if r.get("draft") is not True]
        if len(new) < _PAGE_SIZE:
            break
        page += 1

    # keep the most recently published release per corpus family (sorted() keeps ties in order)
    kept: dict[str, dict[str, Any]] = {}
    for rel in sorted(releases, key=lambda r: str(r.get("published_at")), reverse=True):
        kept.setdefault(re.sub(r"-\d{4}-\d{2}-\d{2}\Z", "", rel["tag_name"]), rel)

    return _release_assets_frame(
        [
            (a["name"], rel["tag_name"], a["size"], a["browser_download_url"], a.get("url"))
            for rel in kept.values()
            for a in rel.get("assets") or []
            if str(a.get("name", "")).lower().endswith(".rds")
        ]
    )


# the end of the name of a version read from XML: joc_xml, joc_xml_publisher,
# glasgow_spn_xml_europepmc
_XML_VERSION = re.compile(r"_xml(?:_[a-z]+)?\Z")


def _papers_is_xml(name: str) -> bool:
    """Port of ``R/import-papers.R::.papers_is_xml()``: is this the full name of an XML version?"""
    return _XML_VERSION.search(name) is not None


def _papers_versions(name: str, version: str = "xml") -> list[str]:
    """Port of ``R/import-papers.R::.papers_versions()``: a corpus's versions, the preferred first.

    Only *name* itself when it is the full name of an XML version or the version from the
    PDFs is asked for. ``_xml`` comes before ``_xml_publisher``, the publisher's own version
    of the same XML, because in the open corpora it covers as many papers or more.
    """
    if version == "grobid" or _papers_is_xml(name):
        return [name]
    return [f"{name}_xml", f"{name}_xml_publisher", f"{name}_xml_europepmc", name]


def papers_available(repo: str = DEFAULT_REPO) -> pd.DataFrame:
    """Port of ``R/import-papers.R::papers_available()``: corpora that can be loaded.

    A table with the corpus ``name``, release ``tag``, ``size_mb`` and
    whether it is ``cached`` locally.
    """
    assets = _papers_release_assets(repo)
    cache_dir = _papers_cache_dir()
    names = [_file_path_sans_ext(n) for n in assets["name"]]
    return pd.DataFrame(
        {
            "name": pd.Series(names, dtype="string"),
            "tag": assets["tag"].astype("string"),
            "size_mb": pd.Series(
                [r_round(float(s) / 1e6, 1) for s in assets["size"]], dtype="float64"
            ),
            "cached": pd.Series(
                [(cache_dir / f"{n}.rds").exists() for n in names], dtype="boolean"
            ),
        }
    )


def papers_load(
    name: str,
    repo: str = DEFAULT_REPO,
    cache: bool = False,
    overwrite: bool = False,
    version: str = "xml",
) -> Any:
    """Port of ``R/import-papers.R::papers_load()``: download and load a paper corpus.

    Many corpora come in two versions: one read from the publisher's full-text XML and one
    read from the PDFs, converted by Grobid. The XML holds the text as the publisher wrote
    it, so ``papers_load("joc")`` loads the XML version (``joc_xml``) when there is one, and
    otherwise the version from the PDFs. The XML version can hold fewer papers, because not
    every paper has XML; ``version="grobid"`` gives the version from the PDFs. A full name,
    such as ``"joc_xml_publisher"``, always loads that version.

    The corpus ``.rds`` is downloaded to a temporary file and read; with ``cache=True`` it
    is kept in the user data directory and reused by later calls unless ``overwrite=True``.
    A corpus of which only the version from the PDFs is cached is looked up online first, to
    see whether there is an XML version; the cached one is used when there is none or GitHub
    cannot be reached.
    """
    if version not in ("xml", "grobid"):
        raise ValueError('version must be "xml" or "grobid"')
    if version == "grobid" and _papers_is_xml(name):
        raise ValueError(
            f"'{name}' is a version read from XML; use version=\"grobid\" with the name of the "
            f"corpus, '{_XML_VERSION.sub('', name)}'."
        )
    wanted = _papers_versions(name, version)
    cache_dir = _papers_cache_dir()
    cached = (
        [n for n in wanted if (cache_dir / f"{n}.rds").exists()] if cache and not overwrite else []
    )
    if wanted[0] in cached:
        return _papers_load_cached(wanted[0], cache_dir)

    try:
        assets = _papers_release_assets(repo)
    except Exception as exc:
        if not cached:
            raise
        _message(f"Could not look for an XML version of {name}: {exc}")
        return _papers_load_cached(cached[0], cache_dir)

    names = [_file_path_sans_ext(n) for n in assets["name"]]
    found = next((n for n in wanted if n in names), None)
    if found is None:
        if cached:  # a corpus that is cached but not (or no longer) in this repository
            return _papers_load_cached(cached[0], cache_dir)
        hint = (
            f"'{name}' has no version from PDFs, only from XML. "
            if any(n in names for n in _papers_versions(name))
            else ""
        )
        available = ", ".join(names) or "none"
        raise ValueError(f"'{name}' not found in releases of {repo}. {hint}Available: {available}")
    if found in cached:
        return _papers_load_cached(found, cache_dir)

    entry = assets.iloc[names.index(found)]
    size_mb = r_round(float(entry["size"]) / 1e6, 1)
    _message(f"Downloading {found} ({_format_mb(size_mb)} MB) ...")
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / f"{found}.rds"
        _download_asset(entry, tmp)
        if cache:
            cache_path = cache_dir / tmp.name
            cache_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tmp, cache_path)
            _message(f"Cached to {cache_path}")
        _message(f"Loading {found} ...")
        papers = _paper_repair_text(_read_rds(tmp))
    other = None
    if found != name and name in names:  # there is also a version from the PDFs
        elsewhere = "" if repo == DEFAULT_REPO else f', repo="{repo}"'
        other = f'papers_load("{name}"{elsewhere}, version="grobid")'
    _papers_version_message(found, papers, other)
    return papers


def _download_asset(entry: pd.Series, path: Path) -> None:
    """Download a release's file, a row of :func:`_papers_release_assets`, to *path*."""
    from metacheck import http
    from metacheck.archives.api_keys import key_use
    from metacheck.archives.github import _github_config, _github_key_check

    # A private repository's file can only be downloaded through the API, with the
    # token (#369); GitHub then sends the request on to where the file is stored,
    # and the token is not sent there.
    token = key_use("github", check=_github_key_check)
    headers: dict[str, str] = {}
    if token and not pd.isna(entry["api_url"]):
        url = str(entry["api_url"])
        headers = {**_github_config(), "Accept": "application/octet-stream"}
    else:
        url = str(entry["download_url"])
    try:
        with http.client().stream(
            "GET", url, headers=headers, follow_redirects=True, timeout=None
        ) as resp:
            status = resp.status_code
            if status == 200:
                with path.open("wb") as fh:
                    for chunk in resp.iter_bytes():
                        fh.write(chunk)
    except Exception as exc:
        raise ConnectionError(f"Download failed: {exc}") from exc
    if status != 200:
        raise RuntimeError(f"Download failed (status {status}): {url}")


def _papers_load_cached(name: str, cache_dir: Path) -> Any:
    """Port of ``R/import-papers.R::.papers_load_cached()``."""
    _message(f"Loading cached {name} ...")
    # a corpus saved before the repair of split links (see _repair_links())
    papers = _paper_repair_text(_read_rds(cache_dir / f"{name}.rds"))
    _papers_version_message(name, papers)
    return papers


def _papers_version_message(name: str, papers: Any, other: str | None = None) -> None:
    """Port of ``R/import-papers.R::.papers_version_message()``: say which version was loaded.

    *other* is the call that gives the version from the PDFs, when there is one and the XML
    version was not asked for by its full name.
    """
    n = len(papers) if isinstance(papers, Sized) else 1  # a file can hold a single paper
    source = ", read from the publisher's XML" if _papers_is_xml(name) else ""
    hint = f" The version from the PDFs can hold more papers: {other}." if other else ""
    _message(f"Loaded {name}: {n} paper{plural(n)}{source}.{hint}")


def papers_remove(name: str) -> bool:
    """Port of ``R/import-papers.R::papers_remove()``: delete a cached corpus.

    With the name of a corpus (``"joc"``) all its cached versions are deleted, also those
    read from XML; with the full name of an XML version (``"joc_xml"``) only that version.
    Returns ``True`` if something was deleted, ``False`` if nothing was cached.
    """
    cache_dir = _papers_cache_dir()
    cached = [n for n in _papers_versions(name) if (cache_dir / f"{n}.rds").exists()]
    if not cached:
        _message(f"'{name}' is not cached; nothing to remove.")
        return False
    for n in cached:
        (cache_dir / f"{n}.rds").unlink()
    _message(f"Removed cached corpus: {', '.join(cached)}")
    return True


def papers_metadata(name: str, repo: str = DEFAULT_REPO) -> dict[str, Any]:
    """Port of ``R/import-papers.R::papers_metadata()``: a corpus's Dublin Core metadata.

    Colons in the top-level ``dc:field`` names become underscores
    (``dc:title`` -> ``dc_title``).
    """
    from metacheck import http
    from metacheck.archives.github import _github_config

    url = f"https://raw.githubusercontent.com/{repo}/main/{name}/metadata.json"
    try:
        resp = http.request("GET", url, headers=_github_config())
    except Exception as exc:
        raise ConnectionError(f"Could not reach GitHub: {exc}") from exc
    if resp is None:
        raise ConnectionError("Could not reach GitHub: connection failed")
    if resp.status_code == 404:
        avail = ", ".join(str(n) for n in papers_available(repo)["name"])
        raise ValueError(f"No metadata.json found for '{name}' in {repo}. Available: {avail}")
    if resp.status_code != 200:
        raise RuntimeError(f"GitHub error (status {resp.status_code}): {url}")
    import orjson

    meta = orjson.loads(resp.content)
    return {k.replace(":", "_"): v for k, v in meta.items()}


def _format_mb(x: float) -> str:
    from metacheck._r.base import as_character

    return str(as_character(x))


def _message(msg: str) -> None:
    from metacheck.config import verbose

    if verbose():
        from rich.console import Console

        Console(stderr=True).print(msg, markup=False, highlight=False)


# ---------------------------------------------------------------------------
# readRDS()
# ---------------------------------------------------------------------------


def _text(s: str | None) -> str | None:
    """A string as Python text: bytes that are not UTF-8 become U+FFFD."""
    if s is None or s.isascii():
        return s
    return s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _values(obj: RObject) -> list[Any]:
    """The elements of a vector as Python values.

    NA integers and logicals are ``None``, a double keeps NaN, and text is
    cleaned with :func:`_text`.
    """
    t = obj.type
    if t == 10:
        return [None if v == NA_INTEGER else bool(v) for v in obj.value.tolist()]
    if t == 13:
        return [None if v == NA_INTEGER else v for v in obj.value.tolist()]
    if t in (14, 15):
        return list(obj.value.tolist())
    if t == 16:
        return [_text(v) for v in obj.value]
    return list(obj.value)


def _dates(obj: RObject) -> list[Any] | None:
    """``Date`` / ``POSIXct`` vectors as ``datetime`` values (``None`` if neither)."""
    import datetime as dt

    classes = obj.classes
    if obj.type not in (13, 14) or not ({"Date", "POSIXct"} & set(classes)):
        return None
    out: list[Any] = []
    for v in _values(obj):
        if v is None or (isinstance(v, float) and not math.isfinite(v)):
            out.append(None)
        elif "Date" in classes:
            out.append(dt.date(1970, 1, 1) + dt.timedelta(days=math.floor(v)))
        else:
            out.append(pd.Timestamp(v, unit="s", tz="UTC"))
    return out


def _vector_series(obj: RObject) -> pd.Series:
    t = obj.type
    dates = _dates(obj)
    if dates is not None:
        if "POSIXct" in obj.classes:
            return pd.Series(pd.to_datetime(dates, utc=True))
        return pd.Series(dates, dtype=object)
    values = _values(obj)
    if t == 13 and "factor" in obj.classes:
        levels = _values(obj.attrs["levels"])
        return pd.Series([None if v is None else levels[v - 1] for v in values], dtype="string")
    if t == 16:
        return pd.Series(values, dtype="string")
    if t == 13:
        return pd.Series(values, dtype="Int64")
    if t == 10:
        return pd.Series(values, dtype="boolean")
    if t == 14:
        return pd.Series(values, dtype="float64")
    return pd.Series([_to_python(v) for v in obj.value], dtype=object)


def _names(obj: RObject) -> list[str] | None:
    names = obj.attrs.get("names")
    return _values(names) if isinstance(names, RObject) else None


def _data_frame(obj: RObject) -> pd.DataFrame:
    names = _names(obj) or [f"V{i + 1}" for i in range(len(obj.value))]
    nrow = 0
    rn = obj.attrs.get("row.names")
    if isinstance(rn, RObject):
        if rn.type == 13 and len(rn.value) == 2 and rn.value[0] == NA_INTEGER:  # c(NA, -n)
            nrow = abs(int(rn.value[1]))
        else:
            nrow = len(rn.value)
    cols: dict[str, pd.Series] = {}
    for name, col in zip(names, obj.value, strict=True):
        if isinstance(col, RObject) and col.type in (10, 13, 14, 16):
            cols[name] = _vector_series(col)
        elif isinstance(col, RObject) and col.type == 19 and "data.frame" not in col.classes:
            cols[name] = pd.Series([_cell(v) for v in col.value], dtype=object)
        else:
            cols[name] = pd.Series([_to_python(col)] * nrow, dtype=object)
    if not cols:
        return pd.DataFrame(index=range(nrow))
    return pd.DataFrame(cols)


def _cell(v: Any) -> Any:
    """A list-column cell: vectors become Python lists (``NULL`` -> ``None``)."""
    if isinstance(v, RObject) and v.type in (10, 13, 14, 16) and not v.attrs.get("class"):
        return _values(v)
    return _to_python(v)


def _paper(obj: RObject) -> Any:
    from metacheck.papers.io import coerce_paper
    from metacheck.papers.model import Paper

    names = _names(obj) or []
    elements = dict(zip(names, obj.value, strict=True))
    pid = elements.get("paper_id")
    paper_id = _values(pid)[0] if isinstance(pid, RObject) and len(pid) else None
    p = Paper(paper_id)
    for name in [n for n in names if n != "paper_id"]:
        p[name] = _to_python(elements[name])
    return coerce_paper(p)


def _to_python(obj: Any) -> Any:
    """Convert an unserialised R value into pytacheck/pandas/Python objects."""
    if not isinstance(obj, RObject):
        return obj
    classes = obj.classes
    if obj.type == 19:
        if "data.frame" in classes:
            return _data_frame(obj)
        if "scivrs_paper" in classes:
            return _paper(obj)
        items = [_to_python(v) for v in obj.value]
        if "scivrs_paperlist" in classes:
            from metacheck.papers.model import Paper, PaperList

            if all(isinstance(i, Paper) for i in items):
                return PaperList(items)
        names = _names(obj)
        if names is not None:
            return dict(zip(names, items, strict=True))
        return items
    if obj.type in (10, 13, 14, 16):
        if "factor" in classes:
            return list(_vector_series(obj))
        dates = _dates(obj)
        values = _values(obj) if dates is None else dates
        dim = obj.attrs.get("dim")
        if isinstance(dim, RObject) and len(dim.value) >= 2 and dates is None:
            import numpy as np  # a matrix / array: column-major, like R

            return np.array(values, dtype=object if obj.type == 16 else None).reshape(
                [int(d) for d in dim.value], order="F"
            )
        names = _names(obj)
        if names is not None:  # a named vector: a Series indexed by the names
            series = _vector_series(obj)
            series.index = pd.Index(names)
            return series
        return list(values)
    if obj.type == 15:  # complex
        return _values(obj)
    if obj.type == 24:  # raw
        return bytes(obj.value)
    if obj.type == 2:
        return {k: _to_python(v) for k, v in obj.value}
    return obj


def _read_rds(file: str | PathLike[str]) -> Any:
    """``readRDS()``: read an R serialisation file into Python objects.

    Paper lists and papers become :class:`~metacheck.papers.PaperList` /
    :class:`~metacheck.papers.Paper`, data frames become DataFrames, named
    lists dicts and vectors lists. The file is read by the unserializer of the
    data checks (:func:`metacheck.datacheck._files_rdata.read_rds`: XDR, binary
    and ASCII streams, gzip, bzip2 or xz compression).
    """
    return _to_python(read_rds(Path(file)))
