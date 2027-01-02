"""AEA RCT Registry reader (port of ``R/prereg-aea.R``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pandas as pd
import regex

from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.prospero import _MONTH_ABB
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
    "_aea_date",
    "_aea_fetch",
    "_aea_key",
    "_aea_record_row",
    "_prereg_aea_report",
    "aea_info",
]

_AEA_RE = regex.compile(r"^AEARCTR-\d{7}$")
_AEA_DATE_RE = regex.compile(r"([A-Za-z]+) (\d{1,2}), (\d{4})")


def _aea_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = regex.sub(r"\s", "", str(x)).upper()
    return s if _AEA_RE.match(s) else None


def _aea_key(x: Any) -> Any:
    """Port of ``R/prereg-aea.R::.aea_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _aea_key_one(x)
    return [_aea_key_one(v) for v in x]


def _aea_fetch(id: str) -> Any:
    """Port of ``R/prereg-aea.R::.aea_fetch()``."""
    num = int(regex.sub(r"^AEARCTR-", "", id))
    doc = _prereg_get_html(
        f"https://www.socialscienceregistry.org/trials/{num}", "the AEA RCT Registry"
    )
    if isinstance(doc, str):
        return doc
    if not doc.xpath("//div[@class='field-label'][normalize-space()='RCT ID']"):
        # a number it does not have leads to the home page, with or without the words "Trial not
        # found." (checked 2026-12-28)
        return _prereg_no_record(
            doc,
            "the AEA RCT Registry",
            r"Trial not found|currently lists\s+[0-9,]+\s+studies",
        )
    return doc


def _aea_date_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    m = _AEA_DATE_RE.search(str(x))
    if m is None:
        return None
    mon = _MONTH_ABB.get(m.group(1)[:3].lower())
    if mon is None:
        return None
    return f"{m.group(3)}-{mon:02d}-{int(m.group(2)):02d}"


def _aea_date(x: Any) -> Any:
    """Port of ``R/prereg-aea.R::.aea_date()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _aea_date_one(x)
    return [_aea_date_one(v) for v in x]


def _aea_record_row(doc: Any, fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-aea.R::.aea_record_row()``."""
    row = _prereg_fields_row(fields, lambda path: _prereg_html_value(doc, path))
    for f in ("date_registered", "date_first_posted"):
        if f in row.columns:
            row[f] = pd.Series([_aea_date_one(row[f].iloc[0])], dtype="string")
    if "contact" in row.columns:
        v = row["contact"].iloc[0]
        row["contact"] = pd.Series(
            [None if is_missing(v) else str(v).replace("\n", ", ")], dtype="string"
        )
    st = row["statistical_tests"].iloc[0] if "statistical_tests" in row.columns else None
    if is_missing(st):
        plan = "none"
    elif "unavailable to the public" in str(st):
        plan = "on request"
        row["statistical_tests"] = pd.Series([None], dtype="string")
    else:
        plan = "public"
    row["analysis_plan"] = pd.Series([plan], dtype="string")
    return _prereg_timing(row)


def aea_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from the AEA RCT Registry.

    Port of ``R/prereg-aea.R::aea_info()``.
    """
    fields = _prereg_registry_fields("aea")

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any]:
        doc = _aea_fetch(keys[0])
        return {keys[0]: doc if isinstance(doc, str) else _aea_record_row(doc, fields)}

    def _url(ids: Sequence[str | None]) -> list[str | None]:
        out: list[str | None] = []
        for i in ids:
            if i is None:
                out.append(None)
                continue
            try:
                num = int(regex.sub(r"^AEARCTR-", "", i))
                out.append(f"https://www.socialscienceregistry.org/trials/{num}")
            except ValueError:
                out.append(None)
        return out

    return _prereg_read(
        id,
        id_col,
        registry="aea",
        name="AEA RCT Registry",
        key=_aea_key,
        fetch=_fetch,
        empty=_aea_record_row(None, fields),
        url=_url,
        batch=1,
        wait=1,
        cache=cache,
    )


def _prereg_aea_report(ae: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-aea.R::.prereg_aea_report()``."""
    when: list[str] = []
    outcomes: list[str | None] = []
    regs: list[str] = []

    for i in range(len(ae)):
        prosp = ae["registered_prospectively"].iloc[i]
        days = ae["days_registered_after_start"].iloc[i]
        if is_missing(prosp):
            when.append("no start date")
        elif bool(prosp):
            when.append("before it started")
        else:
            when.append(f"{int(days)} days after it started")

        po = ae["primary_outcomes"].iloc[i]
        if is_missing(po):
            outcomes.append(None)
        else:
            o = str(po).replace("\n", " ")
            outcomes.append(o[:297] + "..." if len(o) > 300 else o)

        u = ae["url"].iloc[i]
        rid = ae["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = ae["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": ae["date_registered"].reset_index(drop=True),
            "study_start": ae["date_start"].reset_index(drop=True),
            "registered_when": pd.Series(when, dtype="string"),
            "sample_size": ae["sample_size"].reset_index(drop=True),
            "primary_outcomes": pd.Series(outcomes, dtype="string"),
            "analysis_plan": ae["analysis_plan"].reset_index(drop=True),
        }
    )
    shown = pd.DataFrame(cols)
    n_ae = len(ae)
    intro = (
        f"The study's registration{plural(n_ae)} on the AEA RCT Registry "
        f"{plural(n_ae, 'was', 'were')} read. The page gives the current version of a "
        "registration; the registry keeps the earlier versions (the registration's history). "
        f"Compare {plural(n_ae, 'it', 'them')} with the article:"
    )
    return [intro, scroll_table(shown)]
