"""RetractionWatch database (port of ``R/db-retractionwatch.R``).

DOIs and the nature of their notices (retraction, correction, expression of
concern) from the RetractionWatch database, as distributed by Crossref.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from metacheck.db.databases import (
    _newest_database,
    user_database_path,
    write_database,
)

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["retractionwatch", "rw", "rw_date", "rw_update"]

_NAME = "retractionwatch"
_URL = "https://api.labs.crossref.org/data/retractionwatch?"
#: Crossref's copy, the fallback when the Labs API cannot be reached (#305)
_GITLAB_URL = "https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv"


_RW_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{1,4})(?!\d)")


def _use_download(internal: pd.DataFrame, external: pd.DataFrame) -> bool:
    """A downloaded copy is used when its date is later than the bundled one's and
    it includes ``retraction_date`` (copies downloaded before dates were kept lack
    ``retraction_date``, which ``ref_retraction`` reports; #716)."""
    ext_date = external.attrs.get("date")
    int_date = internal.attrs.get("date")
    return (
        "retraction_date" in external.columns
        and ext_date is not None
        and (int_date is None or ext_date > int_date)
    )


def retractionwatch() -> pd.DataFrame:
    """RetractionWatch data (port of ``retractionwatch()``).

    A data frame with columns ``doi``, ``retractionwatch`` (the nature of
    the note(s), ``;``-separated), and ``retraction_date`` (the ISO date
    ``"YYYY-MM-DD"`` of each note, ``;``-separated in the order of
    ``retractionwatch``; the earliest date when the database has several notes
    of one nature for a document). Use :func:`rw_date` to find the date it
    was downloaded and :func:`rw_update` to update it; an updated copy in the
    user data directory is used when it is newer than the bundled one and
    includes ``retraction_date``.
    Source: https://api.labs.crossref.org/data/retractionwatch, or
    https://gitlab.com/crossref/retraction-watch-data

    Rows without a DOI (``""``) are left out: joined on ``doi`` they would
    match every reference without one (metacheck keeps them; U15).
    """
    return _indexed().table.copy(deep=False)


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
    source = _newest_database(_NAME, use_external=_use_download)
    index = _INDEX
    if index is None or index.source is not source:
        table = source
        date = source.attrs.get("date")
        doi = table["doi"].astype("string").str.strip()
        blank = (doi.isna() | (doi == "")).to_numpy(dtype=bool)
        needs_strip = (doi != table["doi"]).fillna(False).to_numpy(dtype=bool)
        if blank.any() or needs_strip.any():
            table = table.loc[~blank].reset_index(drop=True)
            table["doi"] = doi.loc[~blank].reset_index(drop=True)
            table.attrs["date"] = date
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
    """The date the RetractionWatch data was downloaded (port of ``rw_date()``)."""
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
        if kind not in per_kind or (
            iso is not None and (per_kind[kind] is None or iso < per_kind[kind])
        ):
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
    """Download the newest RetractionWatch data (port of ``rw_update()``).

    The download is >50MB; it is summarised into the small ``doi`` /
    ``retractionwatch`` table, dated today, and saved in the user data
    directory, where :func:`retractionwatch` picks it up. Returns the path.

    The data come from the Crossref Labs API. Crossref is retiring that API;
    when it cannot be reached, Crossref's copy on GitLab
    (https://gitlab.com/crossref/retraction-watch-data) is used (metacheck #305).
    A download that is not the Retraction Watch CSV counts as failed: the Labs API
    answers a refused request with status 200 and an error message in JSON.
    """
    import tempfile

    from metacheck import http
    from metacheck.db._utils import default_email

    urls = [_URL + default_email(), _GITLAB_URL]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "retractionwatch.csv"
        for url in urls:
            try:
                resp = http.request("GET", url, timeout=300, max_tries=1)
            except Exception:
                resp = None  # unreachable: try the next source
            if resp is None or resp.status_code != 200:
                continue
            head = resp.content[:4096].split(b"\n", 1)[0].decode("utf-8", "replace")
            if "OriginalPaperDOI" in head and "RetractionNature" in head:
                path.write_bytes(resp.content)
                break
        else:
            raise RuntimeError(
                "Could not download the Retraction Watch data from "
                + " or ".join(u.split("?", 1)[0] for u in urls)
            )
        table = summarise_retractionwatch(path)
    return write_database(table, user_database_path(_NAME), _NAME, dt.date.today())
