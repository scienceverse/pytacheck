"""Animal Study Registry reader via DataCite metadata (port of ``R/prereg-asr.R``)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

import pandas as pd
import regex

from metacheck import _json
from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.readers import (
    _prereg_get,
    _prereg_read,
    _prereg_record_row,
    _prereg_registry_fields,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_asr_fetch",
    "_asr_key",
    "_asr_record_row",
    "_prereg_asr_report",
    "asr_info",
]

_DOI_PREFIX_RE = regex.compile(r"^(?i)(https?://(dx\.)?doi\.org/|doi:\s*)")
_ASR_RE = regex.compile(r"^10\.17590/asr\.\d{7}$")


def _asr_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = regex.sub(r"\s", "", str(x))
    s = _DOI_PREFIX_RE.sub("", s).lower()
    return s if _ASR_RE.match(s) else None


def _asr_key(x: Any) -> Any:
    """Port of ``R/prereg-asr.R::.asr_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _asr_key_one(x)
    return [_asr_key_one(v) for v in x]


def _asr_fetch(keys: Sequence[str]) -> dict[str, Any] | str:
    """Port of ``R/prereg-asr.R::.asr_fetch()``."""
    query = " OR ".join(f'doi:"{k}"' for k in keys)
    url = (
        f"https://api.datacite.org/dois?query={quote(query, safe='-_.~')}"
        f"&page%5Bsize%5D={len(keys)}"
    )
    resp = _prereg_get(url, "DataCite", accept="application/vnd.api+json")
    if isinstance(resp, str):
        return resp
    try:
        body = _json.loads(resp.content)
    except Exception:
        return "DataCite's answer could not be read"
    if not isinstance(body, dict):
        return "DataCite's answer could not be read"
    want = set(keys)
    out: dict[str, Any] = {}
    for d in body.get("data") or []:
        if not isinstance(d, Mapping):
            continue
        attrs = d.get("attributes")
        if not isinstance(attrs, Mapping):
            continue
        doi = attrs.get("doi")
        if isinstance(doi, str):
            doi_l = doi.lower()
            if doi_l in want and doi_l not in out:
                out[doi_l] = attrs
    return out


def _asr_record_row(record: Mapping[str, Any], fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-asr.R::.asr_record_row()``."""
    row = _prereg_record_row(record, fields)
    if "id" in row.columns:
        v = row["id"].iloc[0]
        row["id"] = pd.Series([None if is_missing(v) else str(v).lower()], dtype="string")

    dates = record.get("dates") or []
    created = [
        d
        for d in dates
        if isinstance(d, Mapping) and d.get("dateType") == "Created" and d.get("date")
    ]
    d_reg = str(created[0]["date"])[:10] if created else None
    row["date_registered"] = pd.Series([d_reg], dtype="string")

    people: list[str] = []
    for c in record.get("creators") or []:
        if not isinstance(c, Mapping):
            continue
        gn = c.get("givenName") or ""
        fn = c.get("familyName") or ""
        name = f"{gn} {fn}".strip()
        org = c.get("name")
        if not isinstance(org, str) or not org or not name or fn in org:
            org = None
        parts = [p for p in (name if name else c.get("name"), org) if isinstance(p, str) and p]
        if parts:
            people.append(", ".join(parts))
    row["contact"] = pd.Series(["\n".join(people) if people else None], dtype="string")
    return _prereg_timing(row, start=None)


def asr_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from the Animal Study Registry.

    Port of ``R/prereg-asr.R::asr_info()``.
    """
    fields = _prereg_registry_fields("asr")

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any] | str:
        recs = _asr_fetch(keys)
        if isinstance(recs, str):
            return recs
        return {k: _asr_record_row(r, fields) for k, r in recs.items()}

    return _prereg_read(
        id,
        id_col,
        registry="asr",
        name="Animal Study Registry",
        key=_asr_key,
        fetch=_fetch,
        empty=_asr_record_row({}, fields),
        url=lambda ids: [None if i is None else f"https://doi.org/{i}" for i in ids],
        batch=50,
        wait=1,
        cache=cache,
    )


def _prereg_asr_report(as_: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-asr.R::.prereg_asr_report()``."""
    regs = [
        link(
            None if is_missing(as_["url"].iloc[i]) else str(as_["url"].iloc[i]),
            None if is_missing(as_["id"].iloc[i]) else str(as_["id"].iloc[i]),
        )
        for i in range(len(as_))
    ]
    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = as_["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": as_["date_registered"].reset_index(drop=True),
            "title": as_["title"].reset_index(drop=True),
            "version": as_["record_version"].reset_index(drop=True),
        }
    )
    shown = pd.DataFrame(cols)
    n_as = len(as_)
    intro = (
        f"The study's registration{plural(n_as)} on the Animal Study Registry "
        f"{plural(n_as, 'was', 'were')} found. The registration itself is a PDF on the "
        "registry's site (follow the link): compare its hypotheses, outcomes and dates with "
        "the article."
    )
    return [intro, scroll_table(shown)]
