"""FORRT Library of Reproduction and Replication Attempts, FLoRA (port of ``R/db-replications.R``)."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacheck.db._utils import user_data_dir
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
    _db_snapshot_bases,
    _db_snapshot_entry,
    _db_stamp,
)
from metacheck.utils import get_option

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["FLoRA", "FLoRA_date", "FLoRA_update"]

_NAME = "FLoRA"
_FORRT_URL = "https://raw.githubusercontent.com/forrtproject/flora-validation/main/output"
# the concept record of the FLoRA releases on Zenodo (all versions) answers with the
# latest version's record
_ZENODO_LATEST = "https://zenodo.org/api/records/24461022/versions/latest"
_COLUMNS = [
    "doi_o",
    "apa_ref_o",
    "doi_r",
    "apa_ref_r",
    "url_r",
    "title_r",
    "alt_identifier_r",
    "outcome",
    "outcome_quote",
    "type",
]

_flora_cache: dict[str, Any] = {}


def _file_md5(path: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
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


def _use_download(internal: pd.DataFrame, external: pd.DataFrame) -> bool:
    """A downloaded copy is used when it is from the same or a later release date and has
    every built-in column (the former OSF download lacks ``title_r`` and
    ``alt_identifier_r``)."""
    ext_date = external.attrs.get("date")
    int_date = internal.attrs.get("date")
    has_cols = all(c in external.columns for c in internal.columns)
    return has_cols and ext_date is not None and (int_date is None or ext_date >= int_date)


def _FLoRA_local_path() -> Path:
    """Port of ``.FLoRA_local_path()``: where :func:`FLoRA` keeps a downloaded copy."""
    return user_database_path(_NAME)


def _FLoRA_sources() -> list[dict[str, str]]:
    """Port of ``.FLoRA_sources()``: snapshots first, then FORRT nightly, then Zenodo."""
    return [
        *({"kind": "snapshot", "url": u} for u in _db_snapshot_bases()),
        {"kind": "forrt", "url": _FORRT_URL},
        {"kind": "zenodo", "url": _ZENODO_LATEST},
    ]


def _FLoRA_label(
    df: pd.DataFrame,
    date: dt.date | None,
    version: str | None,
    source: str | None,
    sha256: str | None,
) -> pd.DataFrame:
    """Port of ``.FLoRA_label()``: attach release metadata attributes to *df*."""
    df.attrs["date"] = date
    if version is not None:
        df.attrs["version"] = version
    if source is not None:
        df.attrs["source"] = source
    if sha256 is not None:
        df.attrs["source_sha256"] = sha256
    return df


def _FLoRA_read_csv(path: str | Path, na: Sequence[str] = ("", "NA")) -> pd.DataFrame:
    """Port of ``.FLoRA_read_csv()``: read every field as text with ``readr::read_csv`` NA rules."""
    import pandas as pd

    raw = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[], encoding="utf-8")
    na_list = list(na)
    for c in raw.columns:
        s = raw[c].astype("string").str.strip(" \t")
        if na_list:
            raw[c] = s.mask(s.isin(na_list))
        else:
            raw[c] = s
    return raw


def _FLoRA_from_snapshot(
    base: str, current: pd.DataFrame | None, columns: Sequence[str]
) -> pd.DataFrame | str | None:
    """Port of ``.FLoRA_from_snapshot()``: metacheck's daily summary in the online snapshots."""
    snap = _db_snapshot_entry(base, "flora", columns)
    if snap is None:
        return None
    entry = snap["entry"]
    sha = entry.get("sha256_source")
    if current is not None and sha is not None and current.attrs.get("source_sha256") == sha:
        return "current"
    if (dt.date.today() - snap["checked"]).days > 7:
        return "stale"
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / "flora.csv"
        if _db_fetch(f"{base}/{snap['file']['path']}", tmp) is None:
            return None
        if _file_md5(tmp) != snap["file"]["md5"]:
            return None
        df = _FLoRA_read_csv(tmp, na=("",))
    if len(df) == 0 or not all(c in df.columns for c in columns):
        return None
    return _FLoRA_label(df, snap["prepared"], entry.get("version"), entry.get("source"), sha)


def _FLoRA_from_forrt(
    base: str, current: pd.DataFrame | None, columns: Sequence[str]
) -> pd.DataFrame | str | None:
    """Port of ``.FLoRA_from_forrt()``: FORRT's nightly ``flora.csv``, summarised locally."""
    made = _db_fetch_json(f"{base}/flora_release_manifest.json")
    if not isinstance(made, Mapping):
        return None
    date = _parse_iso_date(made.get("generated_at") or "")
    if not made.get("md5") or date is None:
        return None
    sha = made.get("sha256")
    if current is not None and sha is not None and current.attrs.get("source_sha256") == sha:
        return "current"
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / "flora.csv"
        if _db_fetch(f"{base}/flora.csv", tmp) is None:
            return None
        if _file_md5(tmp) != made["md5"]:
            return None
        df = _summarise(_FLoRA_read_csv(tmp, na=("", "NA")))
    if len(df) == 0 or not all(c in df.columns for c in columns):
        return None
    return _FLoRA_label(df, date, date.isoformat(), f"{base}/flora.csv", sha)


def _FLoRA_from_zenodo(
    url: str, current: pd.DataFrame | None, columns: Sequence[str]
) -> pd.DataFrame | str | None:
    """Port of ``.FLoRA_from_zenodo()``: latest FLoRA version on Zenodo, summarised locally."""
    record = _db_fetch_json(url)
    if not isinstance(record, Mapping):
        return None
    meta = record.get("metadata")
    if not isinstance(meta, Mapping):
        return None
    date = _parse_iso_date(meta.get("publication_date") or "")
    if date is None:
        return None
    if current is not None:
        cur_date = current.attrs.get("date")
        if cur_date is not None and not (date > cur_date):
            return "current"
    files = [
        f
        for f in (record.get("files") or [])
        if isinstance(f, Mapping) and f.get("key") == "flora.csv"
    ]
    if not files:
        return None
    csv_entry = files[0]
    links = csv_entry.get("links")
    csv_url = links.get("self") if isinstance(links, Mapping) else None
    if not isinstance(csv_url, str) or not csv_url:
        return None
    md5 = str(csv_entry.get("checksum") or "").removeprefix("md5:")
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir) / "flora.csv"
        if _db_fetch(csv_url, tmp) is None:
            return None
        if _file_md5(tmp) != md5:
            return None
        df = _summarise(_FLoRA_read_csv(tmp, na=("", "NA")))
    if len(df) == 0 or not all(c in df.columns for c in columns):
        return None
    doi = record.get("doi")
    df = _FLoRA_label(
        df,
        date,
        meta.get("version"),
        f"https://doi.org/{doi}" if doi else None,
        None,
    )
    if doi is not None:
        df.attrs["doi"] = str(doi)
    return df


def _FLoRA_refresh(force: bool = False) -> pd.DataFrame | str | None:
    """Port of ``.FLoRA_refresh()``: check for a newer FLoRA at most once a day."""
    stamp = user_data_dir() / "FLoRA_checked.txt"
    if force:
        _db_stamp(stamp)
    elif not _db_check_due(stamp, get_option("metacheck.flora.check", 1), _flora_cache):
        return None

    builtin = _bundled(_NAME)
    local_path = _FLoRA_local_path()
    local: pd.DataFrame | None = None
    if local_path.exists():
        try:
            local = read_database(local_path)
        except Exception:
            local = None
    in_use = local if (local is not None and _use_download(builtin, local)) else builtin
    current = None if force else in_use
    cols = list(builtin.columns)

    for src in _FLoRA_sources():
        try:
            kind = src.get("kind")
            if kind == "snapshot":
                got = _FLoRA_from_snapshot(src["url"], current, cols)
            elif kind == "forrt":
                got = _FLoRA_from_forrt(src["url"], current, cols)
            elif kind == "zenodo":
                got = _FLoRA_from_zenodo(src["url"], current, cols)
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


def FLoRA() -> pd.DataFrame:
    """FORRT Library of Reproduction and Replication Attempts (port of ``FLoRA()``).

    DOIs of original studies and their replications, with columns ``doi_o``,
    ``apa_ref_o``, ``doi_r`` (may be NA when ``url_r`` is given), ``apa_ref_r``,
    ``url_r``, ``title_r``, ``alt_identifier_r``, ``outcome``, ``outcome_quote``
    and ``type`` (replication or reproduction).

    metacheck ships a copy and looks for a newer one at most once a day (option
    ``metacheck.flora.check``, in days; ``False`` never looks): first
    metacheck's online snapshots (EOSC, then GitHub), then FORRT's nightly
    ``flora.csv``, then the latest FLoRA release on Zenodo.
    """
    _FLoRA_refresh()
    out = _newest_database(_NAME, use_external=_use_download).copy(deep=False)
    out.attrs = dict(out.attrs)
    out.attrs.setdefault("doi", None)
    return out


def FLoRA_date() -> dt.date | None:
    """The date of the FLoRA copy :func:`FLoRA` uses (port of ``FLoRA_date()``)."""
    date: dt.date | None = FLoRA().attrs.get("date")
    return date


def _summarise(raw: pd.DataFrame) -> pd.DataFrame:
    """Port of ``.FLoRA_summarise()``: the release's flora.csv reduced to the 10 columns
    metacheck uses.

    Keeps rows with a DOI for the original study and a DOI or URL for the replication. The
    release leaves ``outcome`` and ``outcome_quote`` empty for a reproduction, which
    has a computational reproducibility and a robustness outcome instead; these are combined
    into ``outcome`` ("computationally reproducible, robustness not checked") and
    ``outcome_quote``.
    """
    import pandas as pd

    from metacheck._values import is_missing

    n = len(raw)

    def col(name: str) -> list[Any]:
        if name not in raw.columns:
            return [None] * n
        return [None if is_missing(v) or v == "" else str(v) for v in raw[name].tolist()]

    def paste(values: list[Any], sep: str) -> str | None:
        kept = [v for v in values if v is not None]
        return sep.join(kept) if kept else None

    outcome, quote, types = col("outcome"), col("outcome_quote"), col("type")
    comp, rob = col("outcome_computation"), col("outcome_robustness")
    comp_q, rob_q = col("outcome_computational_quote"), col("outcome_robustness_quote")
    for i in range(n):
        if types[i] != "reproduction" or outcome[i] is not None:
            continue
        c = "computation not checked" if comp[i] == "not checked" else comp[i]
        r = "robustness not checked" if rob[i] == "not checked" else rob[i]
        outcome[i] = paste([c, r], ", ")
        quote[i] = paste(
            [
                None if comp_q[i] is None else f"Computational reproducibility: {comp_q[i]}",
                None if rob_q[i] is None else f"Robustness: {rob_q[i]}",
            ],
            "\n\n",
        )

    data = {c: col(c) for c in _COLUMNS}
    data["outcome"], data["outcome_quote"] = outcome, quote
    flora = pd.DataFrame({c: pd.array(v, dtype="string") for c, v in data.items()})

    # Remove rows without doi for original study, and without doi or url for replication
    rows = flora["doi_o"].notna() & (flora["doi_r"].notna() | flora["url_r"].notna())
    return flora.loc[rows.to_numpy(dtype=bool)].drop_duplicates().reset_index(drop=True)


_FLoRA_summarise = _summarise


def summarise_flora(csv_path: str | Path) -> pd.DataFrame:
    """Read the release's flora.csv and reduce it to the 10 columns metacheck keeps.

    The data step of ``FLoRA_update()``: every field is text, read with
    ``readr::read_csv()``'s rules (fields trimmed of spaces and tabs, ``""`` and
    ``"NA"`` are missing), then summarised as ``.FLoRA_summarise()`` does.
    """
    return _summarise(_FLoRA_read_csv(csv_path, na=("", "NA")))


def FLoRA_update() -> Path:
    """Download the latest FLoRA copy now (port of ``FLoRA_update()``).

    Looks in the same order as :func:`FLoRA` (metacheck's online snapshots,
    FORRT's repository, Zenodo) and keeps the copy in the user data directory,
    even when it is not newer than the one in use. Returns its path.
    """
    got = _FLoRA_refresh(force=True)
    if got is None or isinstance(got, str):
        raise RuntimeError(
            "FLoRA could not be downloaded from metacheck's snapshots, FORRT's repository "
            "or Zenodo; check the internet connection and try again"
        )
    return _FLoRA_local_path()


_YEAR_DATE_RE = re.compile(r"^((?:1[5-9]|20)[0-9]{2})(?:-|\Z)")
_YEAR_BRACKETS_RE = re.compile(r"\(((?:1[5-9]|20)[0-9]{2})[a-z]?[,)]")


def _ref_replication_year(x: Any, in_brackets: bool = False) -> list[int | None]:
    """Port of ``R/db-replications.R::.ref_replication_year()``.

    Extract the year from ISO-style dates (``"2022-01-06"``, ``"2015-05"``,
    ``"2005"``) or, with ``in_brackets=True``, the first year written in
    brackets of an APA-style reference (``"Nauts, S., ... (2014). ..."``).
    Returns a list of integers with ``None`` where there is no year.
    """
    from metacheck._values import is_missing

    if isinstance(x, str) or not hasattr(x, "__iter__"):
        values: list[Any] = [x]
    elif hasattr(x, "tolist"):
        values = x.tolist()
    else:
        values = list(x)

    pat = _YEAR_BRACKETS_RE if in_brackets else _YEAR_DATE_RE
    out: list[int | None] = []
    for v in values:
        if is_missing(v):
            out.append(None)
            continue
        m = pat.search(str(v))
        out.append(int(m.group(1)) if m else None)
    return out
