"""RetractionWatch database (port of ``R/db-retractionwatch.R``).

DOIs and the nature of their notices (retraction, correction, expression of
concern) from the RetractionWatch database, as distributed by Crossref.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import tempfile
from collections.abc import Hashable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from metacheck.db._utils import default_email, user_data_dir
from metacheck.db.databases import (
    _bundled,
    _newest_database,
    read_database,
    user_database_path,
    write_database,
)
from metacheck.db.online import (
    _db_check_due,
    _db_fetch,
    _db_fetch_json,
    _db_head,
    _db_snapshot_bases,
    _db_snapshot_entry,
    _db_stamp,
)
from metacheck.utils import get_option

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["retractionwatch", "rw", "rw_date", "rw_update"]

_NAME = "retractionwatch"
_URL = "https://api.labs.crossref.org/data/retractionwatch?"
_LABS_URL = "https://api.labs.crossref.org/data/retractionwatch"
_GITLAB_REPO = "https://gitlab.com/crossref/retraction-watch-data"
_GITLAB_API = "https://gitlab.com/api/v4/projects/crossref%2Fretraction-watch-data"
#: Crossref's copy, the fallback when the Labs API cannot be reached (#305)
_GITLAB_URL = "https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv"

_RW_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{1,4})(?!\d)")
_rw_cache_check: dict[str, Any] = {}


def _file_digest(path: Path, algo: str) -> str:
    h = hashlib.new(algo) if algo != "md5" else hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_iso_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _rw_usable(local: Any, builtin: pd.DataFrame) -> bool:
    """Port of ``.rw_usable()``: a downloaded copy is used when it is from the same
    or a later date than the built-in one and has every built-in column."""
    import pandas as pd

    if not isinstance(local, pd.DataFrame):
        return False
    ext_date = local.attrs.get("date")
    int_date = builtin.attrs.get("date")
    return (
        all(c in local.columns for c in builtin.columns)
        and ext_date is not None
        and (int_date is None or ext_date >= int_date)
    )


def _use_download(internal: pd.DataFrame, external: pd.DataFrame) -> bool:
    return _rw_usable(external, internal)


def _rw_local_path() -> Path:
    """Port of ``.rw_local_path()``: where :func:`retractionwatch` keeps a downloaded copy."""
    return user_database_path(_NAME)


def _rw_sources() -> list[dict[str, str]]:
    """Port of ``.rw_sources()``: snapshots first, then GitLab, then Crossref Labs API."""
    return [
        *({"kind": "snapshot", "url": u} for u in _db_snapshot_bases()),
        {"kind": "gitlab", "url": _GITLAB_REPO, "api": _GITLAB_API},
        {"kind": "labs", "url": _LABS_URL},
    ]


def _rw_label(
    df: pd.DataFrame, date: dt.date | None, source: str | None, sha256: str | None
) -> pd.DataFrame:
    """Port of ``.rw_label()``: attach date, source and source_sha256 attributes."""
    df.attrs["date"] = date
    if source is not None:
        df.attrs["source"] = source
    if sha256 is not None:
        df.attrs["source_sha256"] = sha256
    return df


def _rw_read_raw(path: str | Path) -> pd.DataFrame | None:
    """Port of ``.rw_read_raw()``: read and summarise Crossref's raw CSV, or ``None``."""
    p = Path(path)
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            header = fh.readline()
    except OSError:
        return None
    if not header or not all(
        col in header for col in ("OriginalPaperDOI", "RetractionNature", "RetractionDate")
    ):
        return None
    try:
        df = summarise_retractionwatch(p)
    except Exception:
        return None
    return df if len(df) > 0 else None


def _rw_from_snapshot(
    base: str, current: pd.DataFrame | None, columns: Sequence[str]
) -> pd.DataFrame | str | None:
    """Port of ``.rw_from_snapshot()``: metacheck's daily summary in the online snapshots."""
    import pandas as pd

    snap = _db_snapshot_entry(base, "retractionwatch", columns)
    if snap is None:
        return None
    entry = snap["entry"]
    sha = entry.get("sha256_source")
    if current is not None and sha is not None and current.attrs.get("source_sha256") == sha:
        return "current"
    if (dt.date.today() - snap["checked"]).days > 7:
        return "stale"
    date = _parse_iso_date(entry.get("version") or "")
    if date is None:
        return None
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / "retractionwatch.csv"
        if _db_fetch(f"{base}/{snap['file']['path']}", tmp) is None:
            return None
        if _file_digest(tmp, "md5") != snap["file"]["md5"]:
            return None
        df = pd.read_csv(tmp, dtype=str, keep_default_na=False, na_values=[], encoding="utf-8")
    for col in df.columns:
        df[col] = df[col].astype("string")
    if len(df) == 0 or not all(c in df.columns for c in columns):
        return None
    return _rw_label(df, date, entry.get("source"), sha)


def _rw_from_gitlab(repo: str, api: str, current: pd.DataFrame | None) -> pd.DataFrame | str | None:
    """Port of ``.rw_from_gitlab()``: Crossref's file on GitLab, summarised locally."""
    h = _db_head(f"{api}/repository/files/retraction_watch.csv?ref=main")
    if not isinstance(h, Mapping):
        return None
    sha = h.get("x-gitlab-content-sha256")
    commit = h.get("x-gitlab-last-commit-id")
    if not sha or not commit:
        return None
    if current is not None and current.attrs.get("source_sha256") == sha:
        return "current"
    info = _db_fetch_json(f"{api}/repository/commits/{commit}")
    if not isinstance(info, Mapping):
        return None
    date = _parse_iso_date(info.get("committed_date") or "")
    if date is None:
        return None
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / "retraction_watch.csv"
        if _db_fetch(f"{repo}/-/raw/{commit}/retraction_watch.csv", tmp) is None:
            return None
        if _file_digest(tmp, "sha256") != sha:
            return None
        df = _rw_read_raw(tmp)
    if df is None:
        return None
    return _rw_label(df, date, f"{repo}/-/blob/{commit}/retraction_watch.csv", sha)


def _rw_from_labs(url: str, current: pd.DataFrame | None) -> pd.DataFrame | str | None:
    """Port of ``.rw_from_labs()``: Crossref Labs API fallback when copy in use is >7 days old."""
    if current is not None:
        cur_date = current.attrs.get("date")
        if cur_date is not None and (dt.date.today() - cur_date).days <= 7:
            return "current"
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / "retraction_watch.csv"
        if _db_fetch(f"{url}?{default_email()}", tmp) is None:
            return None
        df = _rw_read_raw(tmp)
    if df is None:
        return None
    return _rw_label(df, dt.date.today(), url, None)


def _rw_refresh(force: bool = False) -> pd.DataFrame | str | None:
    """Port of ``.rw_refresh()``: check for a newer Retraction Watch copy at most once a day."""
    stamp = user_data_dir() / "retractionwatch_checked.txt"
    if force:
        _db_stamp(stamp)
    elif not _db_check_due(stamp, get_option("metacheck.rw.check", 1), _rw_cache_check):
        return None

    builtin = _bundled(_NAME)
    local_path = _rw_local_path()
    local: pd.DataFrame | None = None
    if local_path.exists():
        try:
            local = read_database(local_path)
        except Exception:
            local = None
    in_use = local if (local is not None and _rw_usable(local, builtin)) else builtin
    current = None if force else in_use
    cols = list(builtin.columns)

    for src in _rw_sources():
        try:
            kind = src.get("kind")
            if kind == "snapshot":
                got = _rw_from_snapshot(src["url"], current, cols)
            elif kind == "gitlab":
                got = _rw_from_gitlab(src["url"], src["api"], current)
            elif kind == "labs":
                got = _rw_from_labs(src["url"], current)
            else:
                got = None
        except Exception:
            got = None
        if got is None:
            continue
        if isinstance(got, str):
            if got == "current":
                return "current"
            continue
        if not force:
            got_date = got.attrs.get("date")
            in_use_date = in_use.attrs.get("date")
            if got_date is None or (in_use_date is not None and got_date < in_use_date):
                return "current"
        write_database(got, local_path, _NAME, got.attrs.get("date"))
        return got
    return None


def retractionwatch() -> pd.DataFrame:
    """RetractionWatch data (port of ``retractionwatch()``).

    A data frame with columns ``doi``, ``retractionwatch`` (the nature of
    the note(s), ``;``-separated), and ``retraction_date`` (the ISO date
    ``"YYYY-MM-DD"`` of each note, ``;``-separated in the order of
    ``retractionwatch``; the earliest date when the database has several notes
    of one nature for a document). metacheck ships a copy and looks for a newer
    one at most once a day (option ``metacheck.rw.check``, in days; ``False``
    never looks): first metacheck's online snapshots (EOSC, then GitHub), then
    Crossref's file on GitLab, then the Crossref Labs API.
    """
    out = _indexed().table.copy(deep=False)
    out.attrs = dict(_indexed().table.attrs)
    return out


class _Index(NamedTuple):
    source: pd.DataFrame  # the newest database frame
    table: pd.DataFrame  # it without blank DOIs
    dois: list[str]  # each row's DOI in lower case
    rows: dict[str, list[int]]  # the rows of each lower-case DOI


# made once per database file rather than once per call; replaced as a whole, so
# a thread never sees the table of one file with the rows of another
_INDEX: _Index | None = None


def _indexed() -> _Index:
    global _INDEX
    _rw_refresh()
    source = _newest_database(_NAME, use_external=_use_download)
    index = _INDEX
    if index is None or index.source is not source:
        table = source
        attrs: dict[Hashable, Any] = {
            k: source.attrs[k] for k in ("date", "source", "source_sha256") if k in source.attrs
        }
        doi = table["doi"].astype("string").str.strip()
        blank = (doi.isna() | (doi == "")).to_numpy(dtype=bool)
        needs_strip = (doi != table["doi"]).fillna(False).to_numpy(dtype=bool)
        if blank.any() or needs_strip.any():
            table = table.loc[~blank].reset_index(drop=True)
            table["doi"] = doi.loc[~blank].reset_index(drop=True)
            table.attrs = dict(attrs)
        dois = [str(d).lower() for d in table["doi"].tolist()]
        rows: dict[str, list[int]] = {}
        for i, d in enumerate(dois):
            rows.setdefault(d, []).append(i)
        index = _INDEX = _Index(source, table, dois, rows)
    return index


def rw_rows(dois: Iterable[Any]) -> pd.DataFrame:
    """The RetractionWatch rows of *dois*, compared ignoring case, in database order,
    with each ``doi`` in lower case (missing DOIs match nothing)."""
    import pandas as pd

    index = _indexed()
    wanted = {d.lower() for d in dois if isinstance(d, str)}
    hits = sorted(i for d in wanted for i in index.rows.get(d, ()))
    out = index.table.take(hits).reset_index(drop=True)
    return out.assign(doi=pd.Series([index.dois[i] for i in hits], dtype="string"))


#: Alias of :func:`retractionwatch` (R ``rw``).
rw = retractionwatch


def rw_date() -> dt.date | None:
    """The date of the RetractionWatch copy currently in use (port of ``rw_date()``)."""
    date: dt.date | None = retractionwatch().attrs.get("date")
    return date


def _parse_rw_date(value: Any) -> str | None:
    """Parse a RetractionWatch date (``"m/d/YYYY 0:00"``) to ISO ``"YYYY-MM-DD"``."""
    from metacheck._values import is_missing

    if is_missing(value):
        return None
    m = _RW_DATE_RE.match(str(value).strip())
    if not m:
        return None
    month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return dt.date(year, month, day).isoformat()
    except ValueError:
        return None


def _rw_summarise(x: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/db-retractionwatch.R::.rw_summarise()``.

    Reduce a Retraction Watch data frame (with ``OriginalPaperDOI``,
    ``RetractionNature``, and ``RetractionDate``) to one row per document with
    ``doi``, ``retractionwatch`` and ``retraction_date``. Natures of a document
    keep the order of first appearance; of several notes of one nature the
    earliest date is kept (``""`` when undated). Records without a DOI or a
    nature (or with ``"unavailable"``) are left out.
    """
    import pandas as pd

    from metacheck._values import is_missing

    dois = x["OriginalPaperDOI"].tolist() if "OriginalPaperDOI" in x.columns else []
    kinds = x["RetractionNature"].tolist() if "RetractionNature" in x.columns else []
    dates = x["RetractionDate"].tolist() if "RetractionDate" in x.columns else [None] * len(dois)

    by_doi: dict[str, dict[str, str | None]] = {}
    for raw_doi, raw_kind, raw_date in zip(dois, kinds, dates, strict=True):
        if is_missing(raw_doi) or is_missing(raw_kind):
            continue
        doi = str(raw_doi).strip()
        kind = str(raw_kind)
        if not doi or doi == "unavailable" or not kind:
            continue
        iso = _parse_rw_date(raw_date)
        per_kind = by_doi.setdefault(doi, {})
        if kind not in per_kind:
            per_kind[kind] = iso
        elif iso is not None:
            prev = per_kind[kind]
            if prev is None or iso < prev:
                per_kind[kind] = iso

    return pd.DataFrame(
        {
            "doi": pd.array(list(by_doi), dtype="string"),
            "retractionwatch": pd.array(
                [";".join(per_kind) for per_kind in by_doi.values()], dtype="string"
            ),
            "retraction_date": pd.array(
                [
                    ";".join("" if d is None else d for d in per_kind.values())
                    for per_kind in by_doi.values()
                ],
                dtype="string",
            ),
        }
    )


def summarise_retractionwatch(csv_path: str | Path) -> pd.DataFrame:
    """Reduce the full RetractionWatch CSV to ``doi`` / ``retractionwatch`` / ``retraction_date``.

    The data step of ``rw_update()`` (and ``data-raw/retractionwatch.R``):
    reads the CSV and delegates to :func:`_rw_summarise`.
    """
    import pandas as pd

    wanted = {"OriginalPaperDOI", "RetractionNature", "RetractionDate"}
    raw = pd.read_csv(
        csv_path,
        dtype=str,
        keep_default_na=False,
        na_values=["NA"],
        usecols=lambda c: c in wanted,
        encoding="utf-8",
        encoding_errors="replace",
    )
    return _rw_summarise(raw)


def rw_update() -> Path:
    """Download the newest RetractionWatch data now (port of ``rw_update()``).

    Looks in the same order as :func:`retractionwatch` (metacheck's online
    snapshots, Crossref's file on GitLab, the Crossref Labs API), summarises it
    into the small table and saves it in the user data directory. Returns the path.
    """
    import pandas as pd

    got = _rw_refresh(force=True)
    if not isinstance(got, pd.DataFrame):
        raise RuntimeError(
            "The Retraction Watch data could not be downloaded from metacheck's snapshots, "
            "GitLab or the Crossref Labs API; check the internet connection and try again"
        )
    return _rw_local_path()
