"""ClinicalTrials.gov registration reader (port of ``R/prereg-ctgov.R``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pandas as pd
import regex

from metacheck import _json
from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.readers import (
    _ctgov_date,
    _ctgov_prospective,
    _json_path,
    _prereg_read,
    _prereg_record_row,
    _prereg_registry_fields,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_ctgov_date",
    "_ctgov_fetch",
    "_ctgov_prospective",
    "_json_path",
    "_prereg_ctgov_report",
    "_prereg_record_row",
    "_prereg_registry_fields",
    "ctgov_info",
]

_NCT_RE = regex.compile(r"(?i)NCT\s?\d{8}")


def _ctgov_key(x: Sequence[str | None]) -> list[str | None]:
    out: list[str | None] = []
    for item in x:
        if is_missing(item) or item is None:
            out.append(None)
            continue
        m = _NCT_RE.search(str(item))
        if m is None:
            out.append(None)
        else:
            out.append(regex.sub(r"\s", "", m.group(0)).upper())
    return out


def _ctgov_fetch(ids: Sequence[str]) -> dict[str, Any] | str:
    """Port of ``R/prereg-ctgov.R::.ctgov_fetch()``."""
    from metacheck import http

    url = (
        "https://clinicaltrials.gov/api/v2/studies?filter.ids="
        + ",".join(ids)
        + "&fields=protocolSection,documentSection,hasResults&pageSize=1000&format=json"
    )
    try:
        resp = http.request(
            "GET",
            url,
            headers={"Accept": "application/json"},
            max_tries=5,
            retry_on_failure=True,
            cache=False,
        )
    except Exception as exc:
        return f"ClinicalTrials.gov could not be reached: {exc}"
    if resp is None:
        return "ClinicalTrials.gov could not be reached: request failed"
    if resp.status_code != 200:
        return f"ClinicalTrials.gov answered with status {resp.status_code}"
    try:
        body = _json.loads(resp.content)
    except Exception:
        return "ClinicalTrials.gov's answer could not be read"
    if not isinstance(body, dict):
        return "ClinicalTrials.gov's answer could not be read"
    studies = body.get("studies") or []
    out: dict[str, Any] = {}
    for s in studies:
        if not isinstance(s, dict):
            continue
        nct_id = (s.get("protocolSection") or {}).get("identificationModule", {}).get("nctId")
        if isinstance(nct_id, str) and nct_id:
            out[nct_id] = s
    return out


def ctgov_info(nct: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from ClinicalTrials.gov.

    Port of ``R/prereg-ctgov.R::ctgov_info()``: reads registrations from a
    snapshot on this computer (``ctgov/ctgov.parquet``, of which only the
    studies asked for are read when pyarrow is installed, or
    ``ctgov/ctgov.rds``, in the folder of the option
    ``metacheck.snapshot.dir``), else from the online snapshot, else from
    ClinicalTrials.gov's API (up to 100 in one request).
    """
    fields = _prereg_registry_fields("ctgov")
    empty = _prereg_timing(_prereg_record_row({}, fields))

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any] | str:
        got = _ctgov_fetch(keys)
        if isinstance(got, str):
            return got
        return {
            k: (None if k not in got else _prereg_timing(_prereg_record_row(got[k], fields)))
            for k in keys
        }

    return _prereg_read(
        nct,
        id_col,
        registry="ctgov",
        name="ClinicalTrials.gov",
        key=_ctgov_key,
        fetch=_fetch,
        empty=empty,
        url=lambda ids: [
            None if i is None else f"https://clinicaltrials.gov/study/{i}" for i in ids
        ],
        batch=100,
        cache=cache,
    )


def _prereg_ctgov_report(ct: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-ctgov.R::.prereg_ctgov_report()``."""
    when: list[str] = []
    start: list[str | None] = []
    n_col: list[str | None] = []
    outcomes: list[str | None] = []
    regs: list[str] = []

    for i in range(len(ct)):
        prosp = ct["registered_prospectively"].iloc[i]
        d_start = ct["date_start"].iloc[i]
        d_start_type = ct["date_start_type"].iloc[i]
        days = ct["days_registered_after_start"].iloc[i]
        if is_missing(prosp):
            when.append("no start date" if is_missing(d_start) else "the month it started")
        elif bool(prosp):
            when.append("before it started")
        else:
            when.append(f"{int(days)} days after it started")

        if is_missing(d_start):
            start.append(None)
        elif not is_missing(d_start_type) and str(d_start_type) == "ESTIMATED":
            start.append(f"{d_start} (planned)")
        else:
            start.append(str(d_start))

        ss = ct["sample_size"].iloc[i]
        ss_type = ct["sample_size_type"].iloc[i]
        if is_missing(ss):
            n_col.append(None)
        else:
            lbl = (
                "(planned)"
                if (not is_missing(ss_type) and str(ss_type) == "ESTIMATED")
                else "(enrolled)"
            )
            n_col.append(f"{int(ss)} {lbl}")

        po = ct["primary_outcomes"].iloc[i]
        outcomes.append(None if is_missing(po) else str(po).replace("\n", "; "))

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
            "study_start": pd.Series(start, dtype="string"),
            "registered_when": pd.Series(when, dtype="string"),
            "sample_size": pd.Series(n_col, dtype="string"),
            "primary_outcomes": pd.Series(outcomes, dtype="string"),
            "last_changed": ct["date_last_update"].reset_index(drop=True),
        }
    )
    shown = pd.DataFrame(cols)
    n_ct = len(ct)
    intro = (
        f"The study's registration{plural(n_ct)} on ClinicalTrials.gov {plural(n_ct, 'was', 'were')} "
        "read. ClinicalTrials.gov gives the current version of a registration; a registration "
        "changed after the study started may differ from what was registered then (its history is "
        f"on its page). Compare {plural(n_ct, 'it', 'them')} with the article:"
    )
    return [intro, scroll_table(shown)]
