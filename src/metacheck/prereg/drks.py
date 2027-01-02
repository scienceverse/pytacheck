"""DRKS registration reader (port of ``R/prereg-drks.R``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pandas as pd
import regex

from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.readers import (
    _prereg_fields_row,
    _prereg_get_html,
    _prereg_html_value,
    _prereg_no_record,
    _prereg_read,
    _prereg_registry_fields,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_drks_fetch",
    "_drks_key",
    "_drks_record_row",
    "_prereg_drks_report",
    "drks_info",
]

_DRKS_RE = regex.compile(r"^DRKS\d{8}$")


def _drks_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = regex.sub(r"\s", "", str(x)).upper()
    return s if _DRKS_RE.match(s) else None


def _drks_key(x: Any) -> Any:
    """Port of ``R/prereg-drks.R::.drks_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _drks_key_one(x)
    return [_drks_key_one(v) for v in x]


def _drks_fetch(id: str) -> Any:
    """Port of ``R/prereg-drks.R::.drks_fetch()``."""
    doc = _prereg_get_html(f"https://drks.de/search/en/trial/{id}", "DRKS")
    if isinstance(doc, str):
        return doc
    if not doc.xpath("//dt[normalize-space()='DRKS-ID:']"):
        # a number it does not have leads to its error page (checked 2026-12-28)
        return _prereg_no_record(doc, "DRKS", "No study data for the given DRKS ID")
    return doc


def _drks_record_row(doc: Any, fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-drks.R::.drks_record_row()``."""
    row = _prereg_fields_row(fields, lambda path: _prereg_html_value(doc, path))
    for f in ("sponsor", "contact"):
        if f in row.columns:
            v = row[f].iloc[0]
            row[f] = pd.Series(
                [None if is_missing(v) else str(v).replace("\n", ", ")], dtype="string"
            )
    ds = row["date_start"].iloc[0] if "date_start" in row.columns else None
    dsp = row["date_start_planned"].iloc[0] if "date_start_planned" in row.columns else None
    if is_missing(ds):
        ds_type = None if is_missing(dsp) else "planned"
        final_ds = None if is_missing(dsp) else str(dsp)
    else:
        ds_type = "actual"
        final_ds = str(ds)
    row["date_start_type"] = pd.Series([ds_type], dtype="string")
    row["date_start"] = pd.Series([final_ds], dtype="string")
    return _prereg_timing(row)


def drks_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from DRKS (German Clinical Trials Register).

    Port of ``R/prereg-drks.R::drks_info()``.
    """
    fields = _prereg_registry_fields("drks")

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any]:
        doc = _drks_fetch(keys[0])
        return {keys[0]: doc if isinstance(doc, str) else _drks_record_row(doc, fields)}

    return _prereg_read(
        id,
        id_col,
        registry="drks",
        name="DRKS",
        key=_drks_key,
        fetch=_fetch,
        empty=_drks_record_row(None, fields),
        url=lambda ids: [
            None if i is None else f"https://drks.de/search/en/trial/{i}" for i in ids
        ],
        batch=1,
        wait=10,
        cache=cache,
    )


def _prereg_drks_report(dr: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-drks.R::.prereg_drks_report()``."""
    when: list[str] = []
    start: list[str | None] = []
    outcomes: list[str | None] = []
    regs: list[str] = []

    for i in range(len(dr)):
        prosp = dr["registered_prospectively"].iloc[i]
        days = dr["days_registered_after_start"].iloc[i]
        if is_missing(prosp):
            when.append("no start date")
        elif bool(prosp):
            when.append("before it started")
        else:
            when.append(f"{int(days)} days after it started")

        ds = dr["date_start"].iloc[i]
        dst = dr["date_start_type"].iloc[i]
        if is_missing(ds):
            start.append(None)
        elif not is_missing(dst) and str(dst) == "planned":
            start.append(f"{ds} (planned)")
        else:
            start.append(str(ds))

        po = dr["primary_outcomes"].iloc[i]
        if is_missing(po):
            outcomes.append(None)
        else:
            o = str(po).replace("\n", " ")
            outcomes.append(o[:297] + "..." if len(o) > 300 else o)

        u = dr["url"].iloc[i]
        rid = dr["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = dr["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": dr["date_registered"].reset_index(drop=True),
            "study_start": pd.Series(start, dtype="string"),
            "registered_when": pd.Series(when, dtype="string"),
            "sample_size": dr["sample_size"].reset_index(drop=True),
            "primary_outcomes": pd.Series(outcomes, dtype="string"),
            "last_changed": dr["date_last_update"].reset_index(drop=True),
        }
    )
    shown = pd.DataFrame(cols)
    n_dr = len(dr)
    intro = (
        f"The study's registration{plural(n_dr)} on DRKS {plural(n_dr, 'was', 'were')} read. "
        "The page gives the current version of a registration; DRKS keeps the earlier versions "
        f"on the registration's page (Version History). Compare {plural(n_dr, 'it', 'them')} "
        "with the article:"
    )
    return [intro, scroll_table(shown)]
