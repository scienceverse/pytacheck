"""PreclinicalTrials.eu registration reader (port of ``R/prereg-pcte.R``)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd
import regex

from metacheck import _json
from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.prospero import _prospero_text
from metacheck.prereg.readers import (
    _prereg_fields_row,
    _prereg_get,
    _prereg_read,
    _prereg_registry_fields,
    _prereg_session_env,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_pcte_fetch",
    "_pcte_key",
    "_pcte_record_row",
    "_pcte_text",
    "_prereg_pcte_report",
    "pcte_info",
]

_PCTE_RE = regex.compile(r"^PCTE\d{7}$")
_HTML_TAG_RE = regex.compile(r"<[a-z]")


def _pcte_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = regex.sub(r"\s", "", str(x)).upper()
    return s if _PCTE_RE.match(s) else None


def _pcte_key(x: Any) -> Any:
    """Port of ``R/prereg-pcte.R::.pcte_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _pcte_key_one(x)
    return [_pcte_key_one(v) for v in x]


def _pcte_fetch() -> dict[str, Any] | str:
    """Port of ``R/prereg-pcte.R::.pcte_fetch()``."""
    resp = _prereg_get("https://preclinicaltrials.eu/api/protocols", "PreclinicalTrials.eu")
    if isinstance(resp, str):
        return resp
    try:
        body = _json.loads(resp.content)
    except Exception:
        return "PreclinicalTrials.eu's answer could not be read"
    if not isinstance(body, dict) or body.get("protocols") is None:
        return "PreclinicalTrials.eu's answer could not be read"
    out: dict[str, Any] = {}
    for p in body["protocols"]:
        if isinstance(p, dict):
            pid = p.get("pct_id")
            if isinstance(pid, str) and pid:
                out[pid] = p
    return out


def _flatten_values(obj: Any, acc: list[str]) -> None:
    if obj is None:
        return
    if isinstance(obj, Mapping):
        for v in obj.values():
            _flatten_values(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            _flatten_values(v, acc)
    else:
        acc.append(str(obj))


def _pcte_text(v: Any) -> list[str]:
    """Port of ``R/prereg-pcte.R::.pcte_text()``."""
    if v is None:
        return []
    if isinstance(v, list):
        out: list[str] = []
        for x in v:
            if isinstance(x, Mapping | list):
                flat: list[str] = []
                _flatten_values(x, flat)
                joined = ", ".join(flat)
                if joined:
                    out.append(joined)
            elif x is not None:
                s = str(x)
                if s:
                    out.append(s)
        return out
    if isinstance(v, Mapping):
        flat_m: list[str] = []
        _flatten_values(v, flat_m)
        return [x for x in flat_m if x]
    if is_missing(v):
        return []
    s = str(v)
    if _HTML_TAG_RE.search(s):
        cleaned = _prospero_text(s)
        s = cleaned or ""
    if not s:
        return []
    return [s.replace("_", " ")]


def _pcte_record_row(protocol: Mapping[str, Any], fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-pcte.R::.pcte_record_row()``."""
    details: dict[str, Any] = {}
    for d in protocol.get("details") or []:
        if isinstance(d, Mapping) and "key" in d:
            details[str(d["key"])] = d.get("value")

    def value(path: str) -> list[str]:
        if path.startswith("record."):
            return _pcte_text(protocol.get(path[7:]))
        return _pcte_text(details.get(path))

    row = _prereg_fields_row(fields, value)

    revisions = sorted(
        (r for r in (protocol.get("revisions") or []) if isinstance(r, Mapping)),
        key=lambda r: str(r.get("created_at") or ""),
    )
    first_old: dict[str, Any] = {}
    for rev in revisions:
        for ch in rev.get("changes") or []:
            if isinstance(ch, Mapping) and "key" in ch:
                ck = str(ch["key"])
                if ck not in first_old:
                    first_old[ck] = ch.get("old_value")

    def registered(key_name: str, field_name: str) -> str | None:
        if key_name not in first_old:
            val = row[field_name].iloc[0] if field_name in row.columns else None
            return None if is_missing(val) else str(val)
        vs = _pcte_text(first_old[key_name])
        return "\n".join(vs) if vs else None

    row["research_questions_registered"] = pd.Series(
        [registered("hypothesis", "research_questions")], dtype="string"
    )
    row["primary_outcomes_registered"] = pd.Series(
        [registered("primary_readout_parameter", "primary_outcomes")], dtype="string"
    )
    ds_reg = registered("start_date", "date_start")
    row["date_start_registered"] = pd.Series([ds_reg], dtype="string")

    skip_paths = {"study_status", "link_to_data", "link_to_publication"}
    path_to_first_field: dict[str, str] = {}
    study_paths: list[str] = []
    for p, f in zip(fields["path"].tolist(), fields["field"].tolist(), strict=True):
        if is_missing(p):
            continue
        p_str = str(p)
        if p_str not in path_to_first_field:
            path_to_first_field[p_str] = str(f)
        if not p_str.startswith("record.") and p_str not in skip_paths and p_str not in study_paths:
            study_paths.append(p_str)

    changed = [path_to_first_field[p] for p in study_paths if p in first_old]
    row["changed_since_registration"] = pd.Series(
        ["; ".join(changed) if changed else None], dtype="string"
    )
    row["revisions"] = pd.Series([len(revisions)], dtype="Int64")
    return _prereg_timing(row, start=ds_reg)


def pcte_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from PreclinicalTrials.eu.

    Port of ``R/prereg-pcte.R::pcte_info()``.
    """
    fields = _prereg_registry_fields("pcte")

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any] | str:
        session = _prereg_session_env("pcte_all")
        all_protos = session.get("protocols")
        if all_protos is None:
            all_protos = _pcte_fetch()
            if isinstance(all_protos, str):
                return all_protos
            session["protocols"] = all_protos
        return {k: _pcte_record_row(all_protos[k], fields) for k in keys if k in all_protos}

    return _prereg_read(
        id,
        id_col,
        registry="pcte",
        name="PreclinicalTrials.eu",
        key=_pcte_key,
        fetch=_fetch,
        empty=_pcte_record_row({}, fields),
        url=lambda ids: [
            None if i is None else f"https://preclinicaltrials.eu/database/{i}" for i in ids
        ],
        batch=10000,
        cache=cache,
    )


def _prereg_pcte_report(pc: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-pcte.R::.prereg_pcte_report()``."""
    when: list[str] = []
    changed: list[str] = []
    outcomes: list[str | None] = []
    regs: list[str] = []

    for i in range(len(pc)):
        prosp = pc["registered_prospectively"].iloc[i]
        days = pc["days_registered_after_start"].iloc[i]
        if is_missing(prosp):
            when.append("no start date")
        elif bool(prosp):
            when.append("before it started")
        else:
            when.append(f"{int(days)} days after it started")

        ch = pc["changed_since_registration"].iloc[i]
        changed.append("nothing" if is_missing(ch) else str(ch).replace("_", " "))

        po = pc["primary_outcomes_registered"].iloc[i]
        if is_missing(po):
            outcomes.append(None)
        else:
            o = str(po).replace("\n", " ")
            outcomes.append(o[:297] + "..." if len(o) > 300 else o)

        u = pc["url"].iloc[i]
        rid = pc["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = pc["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": pc["date_registered"].reset_index(drop=True),
            "study_start": pc["date_start_registered"].reset_index(drop=True),
            "registered_when": pd.Series(when, dtype="string"),
            "sample_size": pc["sample_size"].reset_index(drop=True),
            "changed_since": pd.Series(changed, dtype="string"),
            "primary_outcomes_registered": pd.Series(outcomes, dtype="string"),
        }
    )
    shown = pd.DataFrame(cols)
    n_out = sum(
        bool(regex.search(r"\bprimary_outcomes\b", str(v)))
        for v in pc["changed_since_registration"].tolist()
        if not is_missing(v)
    )
    n_pc = len(pc)
    note = (
        f"For {n_out}, the primary readout parameter was changed after registration: "
        "compare the outcomes the article reports with the registered ones."
        if n_out > 0
        else ""
    )
    intro = " ".join(
        [
            f"The study's registration{plural(n_pc)} on PreclinicalTrials.eu "
            f"{plural(n_pc, 'was', 'were')} read. PreclinicalTrials.eu keeps each change to a "
            "protocol; the primary readout shown is the one first registered.",
            note,
            f"Compare {plural(n_pc, 'it', 'them')} with the article:",
        ]
    )
    return [intro, scroll_table(shown)]
