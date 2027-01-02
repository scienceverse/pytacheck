"""CTIS registration reader (port of ``R/prereg-ctis.R``)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd
import regex

from metacheck import _json
from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.readers import (
    _json_path,
    _prereg_get,
    _prereg_read,
    _prereg_record_row,
    _prereg_registry_fields,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_ctis_fetch",
    "_ctis_key",
    "_ctis_record_row",
    "_prereg_ctis_report",
    "ctis_info",
]

_CTIS_RE = regex.compile(r"^\d{4}-5\d{5}-\d{2}-\d{2}$")


def _ctis_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = regex.sub(r"\s", "", str(x))
    return s if _CTIS_RE.match(s) else None


def _ctis_key(x: Any) -> Any:
    """Port of ``R/prereg-ctis.R::.ctis_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _ctis_key_one(x)
    return [_ctis_key_one(v) for v in x]


def _ctis_fetch(id: str) -> dict[str, Any] | str:
    """Port of ``R/prereg-ctis.R::.ctis_fetch()``."""
    resp = _prereg_get(f"https://euclinicaltrials.eu/ctis-public-api/retrieve/{id}", "CTIS")
    if isinstance(resp, str):
        return resp
    try:
        body = _json.loads(resp.content)
    except Exception:
        return "CTIS's answer could not be read"
    # CTIS answers {} for a trial it does not have
    if not isinstance(body, dict) or body.get("ctNumber") is None:
        return "not found on CTIS"
    return body


def _ctis_record_row(record: Mapping[str, Any], fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-ctis.R::.ctis_record_row()``."""
    row = _prereg_record_row(record, fields)
    auth = record.get("authorizedApplication") if isinstance(record, Mapping) else None
    apps = auth.get("applicationInfo") if isinstance(auth, Mapping) else None
    initial = [a for a in (apps or []) if isinstance(a, Mapping) and a.get("type") == "INITIAL"]
    sub_date = initial[0].get("submissionDate") if initial else None
    row["date_registered"] = pd.Series([str(sub_date)[:10] if sub_date else None], dtype="string")
    if "date_authorised" in row.columns:
        da = row["date_authorised"].iloc[0]
        row["date_authorised"] = pd.Series(
            [None if is_missing(da) else str(da)[:10]], dtype="string"
        )

    counts = _json_path(record, "authorizedApplication.authorizedPartsII[].recruitmentSubjectCount")
    if counts:
        total = int(sum(float(c) for c in counts))
        row["sample_size"] = pd.Series([total], dtype="Int64")
    else:
        row["sample_size"] = pd.Series([None], dtype="Int64")

    part1 = auth.get("authorizedPartI") if isinstance(auth, Mapping) else None
    sponsors = part1.get("sponsors") if isinstance(part1, Mapping) else None
    sci: list[str] = []
    for s in sponsors or []:
        if not isinstance(s, Mapping):
            continue
        for c in s.get("scientificContacts") or []:
            if not isinstance(c, Mapping):
                continue
            parts = [
                str(x) for x in (c.get("functionalName"), c.get("functionalEmailAddress")) if x
            ]
            if parts:
                sci.append(", ".join(parts))
    row["contact"] = pd.Series(["\n".join(dict.fromkeys(sci)) if sci else None], dtype="string")

    eudract = auth.get("eudraCt") if isinstance(auth, Mapping) else None
    trans: bool | None = (
        bool(isinstance(eudract, Mapping) and eudract.get("isTransitioned") is True)
        if record
        else None
    )
    row["transitioned"] = pd.Series([trans], dtype="boolean")

    if trans is True:
        row["date_registered"] = pd.Series([None], dtype="string")
        return _prereg_timing(row, registered=None)
    return _prereg_timing(row)


def ctis_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from CTIS.

    Port of ``R/prereg-ctis.R::ctis_info()``.
    """
    fields = _prereg_registry_fields("ctis")

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any]:
        rec = _ctis_fetch(keys[0])
        return {keys[0]: rec if isinstance(rec, str) else _ctis_record_row(rec, fields)}

    return _prereg_read(
        id,
        id_col,
        registry="ctis",
        name="CTIS",
        key=_ctis_key,
        fetch=_fetch,
        empty=_ctis_record_row({}, fields),
        url=lambda ids: [
            None
            if i is None
            else f"https://euclinicaltrials.eu/search-for-clinical-trials/?lang=en&EUCT={i}"
            for i in ids
        ],
        batch=1,
        wait=1,
        cache=cache,
    )


def _prereg_ctis_report(ct: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-ctis.R::.prereg_ctis_report()``."""
    when: list[str] = []
    outcomes: list[str | None] = []
    regs: list[str] = []

    for i in range(len(ct)):
        trans = ct["transitioned"].iloc[i]
        prosp = ct["registered_prospectively"].iloc[i]
        days = ct["days_registered_after_start"].iloc[i]
        if not is_missing(trans) and bool(trans):
            eu_num = ct["eudract_number"].iloc[i]
            when.append(f"moved from EudraCT {eu_num}")
        elif is_missing(prosp):
            when.append("no start date")
        elif bool(prosp):
            when.append("before it started")
        else:
            when.append(f"{int(days)} days after it started")

        po = ct["primary_outcomes"].iloc[i]
        if is_missing(po):
            outcomes.append(None)
        else:
            o = str(po).replace("\n", " ")
            outcomes.append(o[:297] + "..." if len(o) > 300 else o)

        u = ct["url"].iloc[i]
        rid = ct["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = ct["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": ct["date_registered"].reset_index(drop=True),
            "study_start": ct["date_start"].reset_index(drop=True),
            "registered_when": pd.Series(when, dtype="string"),
            "sample_size": ct["sample_size"].reset_index(drop=True),
            "primary_outcomes": pd.Series(outcomes, dtype="string"),
        }
    )
    shown = pd.DataFrame(cols)
    n_ct = len(ct)
    n_moved = sum(bool(v) for v in ct["transitioned"].tolist() if not is_missing(v))
    moved_note = (
        f"{n_moved} {plural(n_moved, 'was', 'were')} moved from the EU Clinical Trials Register "
        "(EudraCT), where it was first registered: when it was registered is in its EudraCT record."
        if n_moved > 0
        else ""
    )
    intro = " ".join(
        [
            f"The study's registration{plural(n_ct)} in CTIS {plural(n_ct, 'was', 'were')} read.",
            moved_note,
            f"Compare {plural(n_ct, 'it', 'them')} with the article:",
        ]
    )
    return [intro, scroll_table(shown)]
