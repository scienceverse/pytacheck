"""PROSPERO registration reader (port of ``R/prereg-prospero.R``)."""

from __future__ import annotations

import base64
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast

import pandas as pd
import regex

from metacheck import _json
from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.readers import (
    _prereg_get,
    _prereg_read,
    _prereg_registry_fields,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_prereg_prospero_report",
    "_prospero_date",
    "_prospero_fetch",
    "_prospero_fields",
    "_prospero_key",
    "_prospero_record_row",
    "_prospero_sections",
    "_prospero_stage",
    "_prospero_text",
    "prospero_info",
]

_MONTH_ABB = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_BLOCK_TAG_RE = regex.compile(r"(?i)</p>|<br\s*/?>|</li>|</h\d>|</tr>")
_STAGE_ROW_RE = regex.compile(
    r'<td class="preview-caption">.*?</td>\s*<td class="[^"]*">.*?</td>\s*<td class="[^"]*">',
    regex.DOTALL,
)
_STAGE_CAPTION_RE = regex.compile(r'<td class="preview-caption">(.*?)</td>', regex.DOTALL)
_STAGE_CELL_RE = regex.compile(r'<td class="[^"]*preview-(?:green|blank)[^"]*">')
_PROSPERO_DATE_RE = regex.compile(r"(\d{1,2}) ([A-Za-z]+) (\d{4})")
_CRD_FULL_RE = regex.compile(r"^CRD4\d{10,13}$")
_REC_ONLY_RE = regex.compile(r"^(?i:PROSPERO\s*record\s*)?\d+$")
_CRD_FIND_RE = regex.compile(r"CRD4\d{10,13}")
#: PROSPERO opened in February 2011: an earlier date ("01 January 1900") is a placeholder
_PROSPERO_OPENED = "2011-01-01"


def _prospero_text(h: Any) -> str | None:
    """Port of ``R/prereg-prospero.R::.prospero_text()``."""
    if is_missing(h) or h is None or not str(h).strip():
        return None
    s = _BLOCK_TAG_RE.sub("\n", str(h))
    try:
        from lxml import html as lxml_html

        el = lxml_html.fromstring(f"<div>{s}</div>")
        txt = "".join(cast(Iterable[str], el.itertext()))
    except Exception:
        txt = regex.sub(r"<[^>]+>", " ", s)
    txt = regex.sub(r"[ \t\r\u00a0]+", " ", txt)
    txt = regex.sub(r" *\n[ \n]*", "\n", txt)
    txt = txt.strip()
    return txt if txt else None


def _prospero_stage(h: Any) -> str | None:
    """Port of ``R/prereg-prospero.R::.prospero_stage()``."""
    if is_missing(h) or h is None:
        return None
    s = str(h)
    rows = _STAGE_ROW_RE.findall(s)
    if not rows:
        return None
    stages: list[str] = []
    for r in rows:
        cm = _STAGE_CAPTION_RE.search(r)
        if cm is None:
            continue
        caption = cm.group(1)
        classes = _STAGE_CELL_RE.findall(r)
        ticked = ["preview-green" in c for c in classes]
        if len(ticked) < 2:
            continue
        if ticked[1]:
            stages.append(f"{caption} completed")
        elif ticked[0]:
            stages.append(f"{caption} started")
    return "; ".join(stages) if stages else "not started"


def _prospero_date_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    m = _PROSPERO_DATE_RE.search(str(x))
    if m is None:
        return None
    mon = _MONTH_ABB.get(m.group(2)[:3].lower())
    if mon is None:
        return None
    return f"{m.group(3)}-{mon:02d}-{int(m.group(1)):02d}"


def _prospero_date(x: Any) -> Any:
    """Port of ``R/prereg-prospero.R::.prospero_date()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _prospero_date_one(x)
    return [_prospero_date_one(v) for v in x]


def _prospero_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = str(x)
    if _CRD_FULL_RE.match(s):
        num = s[8:]
    elif _REC_ONLY_RE.match(s):
        num = regex.sub(r"^\D*", "", s)
    else:
        return None
    if not regex.fullmatch(r"\d+", num):
        return None
    try:
        return str(int(num))
    except ValueError:
        return None


def _prospero_key(x: Any) -> Any:
    """Port of ``R/prereg-prospero.R::.prospero_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _prospero_key_one(x)
    return [_prospero_key_one(v) for v in x]


def _prospero_fetch(id: str) -> dict[str, Any] | str:
    """Port of ``R/prereg-prospero.R::.prospero_fetch()``."""
    url = f"https://www.crd.york.ac.uk/PROSPERO/api/view/{id}/0/0"
    ts_ms = str(round(time.time() * 1000)).encode("ascii")
    token = base64.b64encode(ts_ms).decode("ascii")
    resp = _prereg_get(url, "PROSPERO", headers={"prospero-auth-token": token})
    if isinstance(resp, str):
        return resp
    try:
        body = _json.loads(resp.content)
    except Exception:
        return "PROSPERO's answer could not be read"
    if not isinstance(body, dict):
        return "PROSPERO's answer could not be read"
    if not body.get("json"):
        return "not found on PROSPERO"
    return body


def _prospero_sections(body: Mapping[str, Any]) -> dict[str, dict[str, list[str | None]]]:
    """Port of ``R/prereg-prospero.R::.prospero_sections()``."""
    secs: dict[str, dict[str, list[str | None]]] = {}
    for b in body.get("json") or []:
        if not isinstance(b, Mapping):
            continue
        for cnt in b.get("blockcontent") or []:
            if not isinstance(cnt, Mapping):
                continue
            key = cnt.get("TemplateSection") or ""
            ph = cnt.get("PublishedHTML") or []
            versions: list[str | None] = []
            htmls: list[str | None] = []
            for p in ph:
                if not isinstance(p, Mapping):
                    continue
                vid = p.get("VersionID")
                mvid = p.get("MinorVersionID")
                v_str = f"{'NA' if vid is None else vid}.{'NA' if mvid is None else mvid}"
                versions.append(v_str)
                raw_h = p.get("PublishedHTML")
                htmls.append(None if raw_h is None else str(raw_h))
            secs[str(key)] = {"version": versions, "html": htmls}
    return secs


def _prospero_fields() -> pd.DataFrame:
    """Port of ``R/prereg-prospero.R::.prospero_fields()``."""
    return _prereg_registry_fields("prospero")


def _prospero_record_row(body: Mapping[str, Any], fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-prospero.R::.prospero_record_row()``."""
    valid = fields.loc[fields["path"].notna()].reset_index(drop=True)
    secs = _prospero_sections(body)
    all_vers = list(
        dict.fromkeys(
            v for s in secs.values() for v in s["version"] if v is not None and "NA" not in v
        )
    )

    def _ver_key(v: str) -> float:
        parts = v.split(".")
        return float(parts[0]) * 1e4 + float(parts[1])

    versions = sorted(all_vers, key=_ver_key)
    first = versions[0] if versions else None
    current = versions[-1] if versions else None

    def html_of(sec_key: str, version: str | None) -> str | None:
        s = secs.get(sec_key)
        if s is None or not s["html"]:
            return None
        if version is not None:
            for v, h in zip(s["version"], s["html"], strict=True):
                if v == version:
                    return h
        return s["html"][0]

    rec_raw = body.get("record")
    rec: Mapping[str, Any] = rec_raw if isinstance(rec_raw, Mapping) else {}

    def value(path: str, version: str | None) -> str | None:
        if path.startswith("record."):
            v = rec.get(path[7:])
            if v is None or str(v) == "":
                return None
            return str(v)
        h = html_of(path, version)
        if path == "TemplateReviewStage":
            return _prospero_stage(h)
        return _prospero_text(h)

    cols: dict[str, pd.Series] = {}
    for path_v, field_v in zip(valid["path"].tolist(), valid["field"].tolist(), strict=True):
        cols[str(field_v)] = pd.Series([value(str(path_v), current)], dtype="string")
    row = pd.DataFrame(cols)

    for f in ("date_registered", "date_first_posted"):
        if f in row.columns:
            row[f] = pd.Series([_prospero_date_one(row[f].iloc[0])], dtype="string")

    # A record is registered on the day it was first submitted. Older records do not show that
    # day, or show a later one than the day they were published, which is then taken.
    days = [
        str(row[f].iloc[0])
        for f in ("date_registered", "date_first_posted")
        if f in row.columns and not is_missing(row[f].iloc[0])
    ]
    row["date_registered"] = pd.Series(
        [min((d for d in days if d >= _PROSPERO_OPENED), default=None)], dtype="string"
    )

    timeline_raw = row["review_timeline"].iloc[0] if "review_timeline" in row.columns else None
    timeline = "" if is_missing(timeline_raw) else str(timeline_raw)
    if "Start date:" in timeline:
        s_part = regex.sub(r".*Start date:\s*([^.]*).*", r"\1", timeline, flags=regex.DOTALL)
        d_start = _prospero_date_one(s_part)
    else:
        d_start = None
    if "End date:" in timeline:
        e_part = regex.sub(r".*End date:\s*([^.]*).*", r"\1", timeline, flags=regex.DOTALL)
        d_end = _prospero_date_one(e_part)
    else:
        d_end = None
    row["date_start"] = pd.Series([d_start], dtype="string")
    row["date_end"] = pd.Series([d_end], dtype="string")

    cite = f"{html_of('TemplateProsperoFullCitation', current) or ''} {html_of('TemplateProsperoCitation', current) or ''}"
    crd_m = _CRD_FIND_RE.search(cite)
    row["id"] = pd.Series([crd_m.group(0) if crd_m else None], dtype="string")
    row["versions"] = pd.Series([len(versions)], dtype="Int64")
    row["version_current"] = pd.Series([current], dtype="string")

    stage_reg = value("TemplateReviewStage", first)
    row["review_stage_at_registration"] = pd.Series([stage_reg], dtype="string")
    de_started: bool | None = None if stage_reg is None else ("Data extraction" in stage_reg)
    row["data_extraction_started_at_registration"] = pd.Series([de_started], dtype="boolean")
    row["primary_outcomes_registered"] = pd.Series(
        [value("TemplateOutcomesMain", first)], dtype="string"
    )

    skip_cmp = {
        "date_registered",
        "date_first_posted",
        "review_stage",
        "revision_note",
        "review_timeline",
    }
    changed: list[str] = []
    for path_v, field_v in zip(valid["path"].tolist(), valid["field"].tolist(), strict=True):
        fname = str(field_v)
        if fname in skip_cmp:
            continue
        a = regex.sub(r"\s+", " ", value(str(path_v), first) or "")
        b = regex.sub(r"\s+", " ", value(str(path_v), current) or "")
        if a != b:
            changed.append(fname)
    row["changed_since_registration"] = pd.Series(
        ["; ".join(changed) if changed else None], dtype="string"
    )

    row = _prereg_timing(row)
    if de_started is not None:
        row["registered_prospectively"] = pd.Series([not de_started], dtype="boolean")
    return row


def prospero_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from PROSPERO.

    Port of ``R/prereg-prospero.R::prospero_info()``. Reviews are read from the snapshot on this
    computer (``prospero/prospero.parquet``, of which only the reviews asked for are read when
    pyarrow is installed, or ``prospero/prospero.rds``, in the folder of the option
    ``metacheck.snapshot.dir``), else from the online snapshot, else from PROSPERO itself.

    ``date_registered`` is the day the review was first submitted; when PROSPERO shows no such
    day, or one before it opened in 2011, the day the record was published.
    """
    fields = _prospero_fields()

    def _norm(xs: Sequence[str | None]) -> list[str | None]:
        out: list[str | None] = []
        for x in xs:
            if is_missing(x) or x is None:
                out.append(None)
            else:
                s = regex.sub(r"\s", "", str(x))
                out.append(regex.sub(r"^(?i)crd", "CRD", s))
        return out

    def _key(xs: Sequence[str | None]) -> list[str | None]:
        return cast(list[str | None], _prospero_key(_norm(xs)))

    def _fetch(keys: list[str], given: list[list[str]]) -> dict[str, Any]:
        g = _norm(given[0])
        crds = [x for x in g if x is not None and x.startswith("CRD4")]
        query_id = crds[0] if crds else keys[0]
        body = _prospero_fetch(query_id)
        return {keys[0]: body if isinstance(body, str) else _prospero_record_row(body, fields)}

    def _snapshot_id(given: list[str]) -> str | None:
        # the files are named by the start of the CRD number, which a record number does not tell
        return next((g for g in _norm(given) if g is not None and _CRD_FULL_RE.match(g)), None)

    def _url(ids: Sequence[str | None]) -> list[str | None]:
        return [
            f"https://www.crd.york.ac.uk/PROSPERO/view/{i}"
            if (i is not None and i.startswith("CRD4"))
            else None
            for i in ids
        ]

    return _prereg_read(
        id,
        id_col,
        registry="prospero",
        name="PROSPERO",
        key=_key,
        fetch=_fetch,
        empty=_prospero_record_row({"record": {}, "json": []}, fields),
        url=_url,
        batch=1,
        wait=0.5,
        cache=cache,
        snapshot_id=_snapshot_id,
    )


def _prereg_prospero_report(pr: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-prospero.R::.prereg_prospero_report()``."""
    when: list[str] = []
    changed: list[str] = []
    outcomes: list[str | None] = []
    regs: list[str] = []

    for i in range(len(pr)):
        days = pr["days_registered_after_start"].iloc[i]
        if is_missing(days):
            when.append("no start date")
        elif int(days) <= 0:
            when.append("before it started")
        else:
            when.append(f"{int(days)} days after it started")

        vers = pr["versions"].iloc[i]
        ch = pr["changed_since_registration"].iloc[i]
        if not is_missing(vers) and int(vers) <= 1:
            changed.append("one version")
        elif is_missing(ch):
            changed.append("nothing")
        else:
            changed.append(str(ch).replace("_", " "))

        po = pr["primary_outcomes_registered"].iloc[i]
        if is_missing(po):
            outcomes.append(None)
        else:
            o = str(po).replace("\n", " ")
            outcomes.append(o[:297] + "..." if len(o) > 300 else o)

        u = pr["url"].iloc[i]
        rid = pr["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = pr["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": pr["date_registered"].reset_index(drop=True),
            "review_start": pr["date_start"].reset_index(drop=True),
            "registered_when": pd.Series(when, dtype="string"),
            "stage_when_registered": pr["review_stage_at_registration"].reset_index(drop=True),
            "changed_since": pd.Series(changed, dtype="string"),
            "main_outcomes_registered": pd.Series(outcomes, dtype="string"),
        }
    )
    shown = pd.DataFrame(cols)

    n_extract = sum(
        bool(v) for v in pr["data_extraction_started_at_registration"].tolist() if not is_missing(v)
    )
    n_out = sum(
        bool(regex.search(r"\bprimary_outcomes\b", str(v)))
        for v in pr["changed_since_registration"].tolist()
        if not is_missing(v)
    )
    notes: list[str] = []
    if n_extract > 0:
        notes.append(
            f"For {n_extract}, data extraction had started when the review was registered; "
            "PROSPERO registers a review before data extraction starts."
        )
    if n_out > 0:
        notes.append(
            f"For {n_out}, the main outcomes were changed after registration: "
            "compare the outcomes the article reports with the registered ones."
        )
    n_pr = len(pr)
    intro = " ".join(
        [
            f"The review's registration{plural(n_pr)} on PROSPERO {plural(n_pr, 'was', 'were')} read. "
            "PROSPERO keeps every version of a registration; the stage of the review and the main "
            "outcomes are those of the first version, as registered.",
            " ".join(notes),
            f"Compare {plural(n_pr, 'it', 'them')} with the article:",
        ]
    )
    return [intro, scroll_table(shown)]
