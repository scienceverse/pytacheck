"""WHO ICTRP snapshot reader (port of ``R/prereg-ictrp.R``)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import regex

from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.prospero import _MONTH_ABB, _prospero_text
from metacheck.prereg.readers import (
    _coerce_column,
    _prereg_fields_row,
    _prereg_read,
    _prereg_registry_fields,
    _prereg_session_env,
    _prereg_snapshot_crosswalk,
    _prereg_snapshot_manifest,
    _prereg_snapshot_online,
    _prereg_timing,
    _read_rds_frame,
)
from metacheck.prereg.registries import _prereg_numbers_in, _prereg_registries
from metacheck.report import link, scroll_table
from metacheck.utils import get_option

__all__ = [
    "_ictrp_date",
    "_ictrp_key",
    "_ictrp_online",
    "_ictrp_record_row",
    "_ictrp_registries",
    "_ictrp_snapshot",
    "_prereg_ictrp_report",
    "ictrp_info",
]

_HTML_RE = regex.compile(r"<[a-zA-Z/][^>]*>")

_FULL_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

_DATE_PATTERNS: tuple[tuple[regex.Pattern[str], str], ...] = (
    (regex.compile(r"^(\d{4})(\d{2})(\d{2})$"), "ymd"),
    (regex.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})"), "ymd"),
    (regex.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})"), "ymd"),
    (regex.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})"), "dmy"),
    (regex.compile(r"^(\d{1,2})-(\d{1,2})-(\d{4})"), "dmy"),
    (regex.compile(r"^([A-Za-z]+) (\d{1,2}), (\d{4})"), "mdy_name"),
    (regex.compile(r"^(\d{1,2}) ([A-Za-z]+) (\d{4})"), "dmy_name"),
)


def _ictrp_registries() -> pd.DataFrame:
    """Port of ``R/prereg-ictrp.R::.ictrp_registries()``."""
    reg = _prereg_registries()
    mask = (reg["read_via"] == "ictrp").fillna(False) & (reg["kind"] == "number").fillna(False)
    out = reg.loc[mask].copy().reset_index(drop=True)
    out["context"] = pd.Series([None] * len(out), dtype="string")
    return out


def _ictrp_key(x: Any) -> Any:
    """Port of ``R/prereg-ictrp.R::.ictrp_key()``."""
    scalar = isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series)
    items = [x] if scalar else list(x)
    out: list[str | None] = [None] * len(items)
    if items:
        found = _prereg_numbers_in(
            [None if is_missing(v) else str(v) for v in items], _ictrp_registries()
        )
        seen: set[int] = set()
        for idx_v, id_v in zip(found["i"].tolist(), found["id"].tolist(), strict=True):
            i = int(idx_v)
            if i not in seen:
                seen.add(i)
                out[i] = str(id_v)
    return out[0] if scalar else out


def _ictrp_snapshot() -> dict[str, Any] | None:
    """Port of ``R/prereg-ictrp.R::.ictrp_snapshot()``."""
    snap_dir = get_option("metacheck.snapshot.dir")
    if snap_dir is None or not isinstance(snap_dir, str | Path) or not str(snap_dir):
        return None
    path = Path(snap_dir).expanduser() / "ictrp" / "ictrp.rds"
    if not path.is_file():
        return None
    env = _prereg_session_env("snapshots")
    path_str = str(path)
    if env.get("ictrp_path") != path_str:
        snap = _read_rds_frame(path)
        if snap is None or not {"TrialID", "ids"} <= set(snap.columns):
            return None
        own = _ictrp_key(snap["TrialID"].tolist())
        entries: list[tuple[bool, str, int]] = []
        for row_idx, ids_v in enumerate(snap["ids"].tolist()):
            if is_missing(ids_v) or ids_v is None:
                continue
            for part in str(ids_v).split("; "):
                if not part:
                    continue
                is_own = part == own[row_idx]
                entries.append((not is_own, part, row_idx))
        entries.sort(key=lambda t: t[0])
        index_map: dict[str, int] = {}
        for _, k, r_idx in entries:
            if k not in index_map:
                index_map[k] = r_idx
        env["ictrp"] = {"table": snap, "index": index_map}
        env["ictrp_path"] = path_str
    return env.get("ictrp")


def _ictrp_online(keys: Sequence[str], empty: pd.DataFrame) -> dict[str, pd.DataFrame] | str:
    """Port of ``R/prereg-ictrp.R::.ictrp_online()``."""
    columns = list(empty.columns)
    if _prereg_snapshot_manifest() is None:
        return "no WHO ICTRP snapshot (see ?ictrp_info)"
    reg = _ictrp_registries()
    valid_regs = set(reg["registry"].tolist())
    found = _prereg_numbers_in(list(keys), reg)
    reg_for: list[str | None] = [None] * len(keys)
    seen: set[int] = set()
    for idx_v, reg_v in zip(found["i"].tolist(), found["registry"].tolist(), strict=True):
        i = int(idx_v)
        if i not in seen:
            seen.add(i)
            reg_for[i] = str(reg_v)

    out: dict[str, pd.DataFrame] = {}
    for r in dict.fromkeys(rv for rv in reg_for if rv is not None):
        k_list = [k for k, rv in zip(keys, reg_for, strict=True) if rv == r]
        got = _prereg_snapshot_online(r, k_list, None, columns)
        rest = [k for k in k_list if k not in got]
        cw = _prereg_snapshot_crosswalk(r) if rest else None
        if cw is not None and len(cw) > 0:
            rest_set = set(rest)
            seen_cw: set[str] = set()
            for cw_k, cw_reg, cw_id in zip(
                cw["key"].tolist(), cw["registry"].tolist(), cw["id"].tolist(), strict=True
            ):
                if is_missing(cw_k) or is_missing(cw_reg) or is_missing(cw_id):
                    continue
                ck = str(cw_k)
                cr = str(cw_reg)
                ci = str(cw_id)
                if ck in rest_set and cr in valid_regs and ck not in seen_cw:
                    seen_cw.add(ck)
                    rec = _prereg_snapshot_online(cr, [ci], None, columns)
                    if rec:
                        got[ck] = next(iter(rec.values()))
        for kk, row in got.items():
            row = row.copy().reset_index(drop=True)
            for col in columns:
                if col in row.columns:
                    row[col] = _coerce_column(row[col], empty[col].dtype)
                else:
                    row[col] = empty[col].copy().reset_index(drop=True)
            row = row.loc[:, columns]
            row["id"] = pd.Series([kk], dtype="string")
            out[kk] = row
    return out


def _ictrp_date_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = str(x).strip()
    if not s:
        return None
    parsed: dt.date | None = None
    for pat, kind in _DATE_PATTERNS:
        m = pat.search(s)
        if m is None:
            continue
        try:
            if kind == "ymd":
                parsed = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            elif kind == "dmy":
                parsed = dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            elif kind == "mdy_name":
                mon = _FULL_MONTHS.get(m.group(1).lower()) or _MONTH_ABB.get(m.group(1)[:3].lower())
                if mon is not None:
                    parsed = dt.date(int(m.group(3)), mon, int(m.group(2)))
            elif kind == "dmy_name":
                mon = _FULL_MONTHS.get(m.group(2).lower()) or _MONTH_ABB.get(m.group(2)[:3].lower())
                if mon is not None:
                    parsed = dt.date(int(m.group(3)), mon, int(m.group(1)))
        except ValueError:
            parsed = None
        if parsed is not None:
            break
    if parsed is None:
        return None
    res = parsed.isoformat()
    return None if res == "1900-01-01" else res


def _ictrp_date(x: Any) -> Any:
    """Port of ``R/prereg-ictrp.R::.ictrp_date()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _ictrp_date_one(x)
    return [_ictrp_date_one(v) for v in x]


def _cell_as_str(v: Any) -> str | None:
    if is_missing(v) or v is None:
        return None
    if isinstance(v, pd.Timestamp | dt.datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return str(v)


def _ictrp_record_row(record: Any, fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-ictrp.R::.ictrp_record_row()``."""
    is_df = isinstance(record, pd.DataFrame)

    def value(path: str) -> list[str]:
        if is_df:
            if path not in record.columns or len(record) == 0:
                return []
            s = _cell_as_str(record[path].iloc[0])
            return [s] if s is not None else []
        if isinstance(record, Mapping):
            s = _cell_as_str(record.get(path))
            return [s] if s is not None else []
        return []

    row = _prereg_fields_row(fields, value)
    row["ictrp_id"] = row["id"].copy()

    for f in (
        "primary_outcomes",
        "secondary_outcomes",
        "interventions",
        "conditions",
        "eligibility_criteria",
        "exclusion_criteria",
        "design",
    ):
        if f in row.columns:
            v = row[f].iloc[0]
            if not is_missing(v) and _HTML_RE.search(str(v)):
                row[f] = pd.Series([_prospero_text(str(v))], dtype="string")

    dr = (
        _ictrp_date_one(row["date_registered"].iloc[0])
        if "date_registered" in row.columns
        else None
    )
    if dr is None:
        alt_dr = value("Date_registration")
        if alt_dr:
            dr = _ictrp_date_one(alt_dr[0])
    if dr == "1990-01-01":
        dr = None
    row["date_registered"] = pd.Series([dr], dtype="string")

    ds = _ictrp_date_one(row["date_start"].iloc[0]) if "date_start" in row.columns else None
    row["date_start"] = pd.Series([ds], dtype="string")

    ea_d = (
        _ictrp_date_one(row["ethics_approval_date"].iloc[0])
        if "ethics_approval_date" in row.columns
        else None
    )
    row["ethics_approval_date"] = pd.Series([ea_d], dtype="string")

    def part(path: str) -> str | None:
        raw_vals = value(path)
        items: list[str] = []
        for rv in raw_vals:
            for piece in rv.split(";"):
                s = piece.strip()
                if s and s != "Selecteer" and s not in items:
                    items.append(s)
        return "; ".join(items) if items else None

    name_parts = [p for p in (part("Contact_Firstname"), part("Contact_Lastname")) if p]
    name = " ".join(name_parts)
    contact_parts = [
        p for p in (name or None, part("Contact_Affiliation"), part("Contact_Email")) if p
    ]
    row["contact"] = pd.Series(
        [", ".join(contact_parts) if contact_parts else None], dtype="string"
    )

    row = _prereg_timing(row)
    prosp = row["registered_prospectively"].iloc[0]
    p_who = row["prospective_who"].iloc[0] if "prospective_who" in row.columns else None
    if is_missing(prosp) and not is_missing(p_who):
        row["registered_prospectively"] = pd.Series([str(p_who).lower() == "yes"], dtype="boolean")
    return row


def ictrp_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:  # noqa: ARG001
    """Retrieve registrations from a WHO ICTRP snapshot (local or online).

    Port of ``R/prereg-ictrp.R::ictrp_info()``.
    """
    fields = _prereg_registry_fields("ictrp")
    empty = _ictrp_record_row({}, fields)

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any] | str:
        snap = _ictrp_snapshot()
        if snap is None:
            return _ictrp_online(keys, empty)
        tbl: pd.DataFrame = snap["table"]
        index: dict[str, int] = snap["index"]
        out: dict[str, Any] = {}
        for k in keys:
            r_idx = index.get(k)
            if r_idx is None:
                out[k] = None
            else:
                row = _ictrp_record_row(tbl.iloc[[r_idx]], fields)
                row["id"] = pd.Series([k], dtype="string")
                out[k] = row
        return out

    info = _prereg_read(
        id,
        id_col,
        registry="ictrp",
        name="WHO ICTRP",
        key=_ictrp_key,
        fetch=_fetch,
        empty=empty,
        url=lambda ids: [
            None if i is None else f"https://trialsearch.who.int/Trial2.aspx?TrialID={i}"
            for i in ids
        ],
        batch=10000,
        cache=False,
    )
    if "registry_url" in info.columns and len(info) > 0:
        urls = [
            str(ru) if not is_missing(ru) else (None if is_missing(u) else str(u))
            for u, ru in zip(info["url"].tolist(), info["registry_url"].tolist(), strict=True)
        ]
        info["url"] = pd.Series(urls, dtype="string")
    return info


def _prereg_ictrp_report(ic: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-ictrp.R::.prereg_ictrp_report()``."""
    when: list[str] = []
    outcomes: list[str | None] = []
    regs: list[str] = []

    for i in range(len(ic)):
        prosp = ic["registered_prospectively"].iloc[i]
        days = ic["days_registered_after_start"].iloc[i]
        if is_missing(prosp):
            when.append("no start date")
        elif bool(prosp):
            when.append("before it started")
        elif is_missing(days):
            when.append("after it started (WHO)")
        else:
            when.append(f"{int(days)} days after it started")

        po = ic["primary_outcomes"].iloc[i]
        outcomes.append(None if is_missing(po) else str(po).replace("\n", "; "))

        u = ic["url"].iloc[i]
        rid = ic["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = ic["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registry": ic["source_register"].reset_index(drop=True),
            "registered": ic["date_registered"].reset_index(drop=True),
            "study_start": ic["date_start"].reset_index(drop=True),
            "registered_when": pd.Series(when, dtype="string"),
            "sample_size": ic["sample_size"].reset_index(drop=True),
            "primary_outcomes": pd.Series(outcomes, dtype="string"),
        }
    )
    shown = pd.DataFrame(cols)
    processed = list(
        dict.fromkeys(str(v)[:10] for v in ic["date_processed"].tolist() if not is_missing(v))
    )
    proc_note = f" (data processed by WHO ICTRP on {', '.join(processed)})" if processed else ""
    n_ic = len(ic)
    intro = (
        f"The study's registration{plural(n_ic)} {plural(n_ic, 'was', 'were')} read from the "
        f"WHO International Clinical Trials Registry Platform (ICTRP){proc_note}, which gives the "
        "current version of a registration in the items of the WHO Trial Registration Data Set. "
        f"Compare {plural(n_ic, 'it', 'them')} with the article:"
    )
    return [intro, scroll_table(shown)]
