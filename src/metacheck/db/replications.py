"""FORRT Library of Reproduction and Replication Attempts, FLoRA (port of ``R/db-replications.R``)."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacheck.db.databases import _newest_database, user_database_path, write_database

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["FLoRA", "FLoRA_date", "FLoRA_update"]

_NAME = "FLoRA"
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


def _use_download(internal: pd.DataFrame, external: pd.DataFrame) -> bool:
    """A downloaded copy is used when it is from the same or a later release date and has
    every built-in column (the former OSF download lacks ``title_r`` and
    ``alt_identifier_r``)."""
    ext_date = external.attrs.get("date")
    int_date = internal.attrs.get("date")
    has_cols = all(c in external.columns for c in internal.columns)
    return has_cols and ext_date is not None and (int_date is None or ext_date >= int_date)


def FLoRA() -> pd.DataFrame:
    """FORRT Library of Reproduction and Replication Attempts (port of ``FLoRA()``).

    DOIs of original studies and their replications, with columns ``doi_o``,
    ``apa_ref_o``, ``doi_r`` (may be NA when ``url_r`` is given), ``apa_ref_r``,
    ``url_r``, ``title_r``, ``alt_identifier_r`` (other identifiers of the
    replication, separated by commas: a preprint, the individual report of a study in a
    project paper, or that project paper), ``outcome`` (for a reproduction, its
    computational reproducibility and robustness outcomes), ``outcome_quote`` and
    ``type`` (replication or reproduction).

    The copy downloaded by :func:`FLoRA_update` is used instead of the built-in data when
    its release was published on the same day or later and it has every built-in column.
    ``attrs["date"]``, ``attrs["version"]`` and ``attrs["doi"]`` are the release's
    publication date, version and DOI. Source: FLoRA releases on Zenodo,
    https://doi.org/10.5281/zenodo.24461022 (all versions).
    """
    return _newest_database(_NAME, use_external=_use_download).copy(deep=False)


def FLoRA_date() -> dt.date | None:
    """The publication date of the FLoRA release :func:`FLoRA` uses (port of ``FLoRA_date()``)."""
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


def summarise_flora(csv_path: str | Path) -> pd.DataFrame:
    """Read the release's flora.csv and reduce it to the 10 columns metacheck keeps.

    The data step of ``FLoRA_update()``: every field is text, read with
    ``readr::read_csv()``'s rules (fields trimmed of spaces and tabs, ``""`` and
    ``"NA"`` are missing), then summarised as ``.FLoRA_summarise()`` does.
    """
    import pandas as pd

    raw = pd.read_csv(csv_path, dtype=str, keep_default_na=False, na_values=[], encoding="utf-8")
    for c in raw.columns:
        s = raw[c].astype("string").str.strip(" \t")
        raw[c] = s.mask(s.isin(["", "NA"]))
    return _summarise(raw)


def FLoRA_update() -> Path:
    """Download the latest FLoRA release (port of ``FLoRA_update()``).

    Downloads ``flora.csv`` from the latest FLoRA release on Zenodo
    (https://doi.org/10.5281/zenodo.24461022), checks its MD5 checksum, keeps the rows and
    columns metacheck uses and saves them, with the release's publication date, version
    and DOI, in the user data directory, where :func:`FLoRA` picks it up. Returns the path.
    """
    import hashlib
    import tempfile

    from metacheck import http
    from metacheck.db._utils import resp_body_json

    def get(url: str, **kwargs: Any) -> Any:
        # httr2::req_retry(max_tries = 3)
        resp = None
        for _ in range(3):
            resp = http.request("GET", url, **kwargs)
            if resp is not None and resp.status_code < 400:
                return resp
        status = "no answer" if resp is None else f"HTTP {resp.status_code}"
        raise RuntimeError(f"Could not download {url} ({status})")

    record = resp_body_json(get(_ZENODO_LATEST, headers={"Accept": "application/json"}))
    doi = record.get("doi")
    files = [f for f in record.get("files") or [] if f.get("key") == "flora.csv"]
    if not files:
        raise RuntimeError(f"The FLoRA release at https://doi.org/{doi} has no flora.csv")
    csv = files[0]
    resp = get(csv["links"]["self"], timeout=300)
    md5 = str(csv.get("checksum") or "").removeprefix("md5:")
    if hashlib.md5(resp.content, usedforsecurity=False).hexdigest() != md5:
        raise RuntimeError(
            f"The download of flora.csv from https://doi.org/{doi} is incomplete; try again"
        )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "flora.csv"
        path.write_bytes(resp.content)
        table = summarise_flora(path)
    meta = record.get("metadata") or {}
    table.attrs["version"] = meta.get("version")
    table.attrs["doi"] = doi
    date = dt.date.fromisoformat(str(meta["publication_date"])[:10])
    return write_database(table, user_database_path(_NAME), _NAME, date)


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
