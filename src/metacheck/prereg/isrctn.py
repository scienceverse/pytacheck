"""ISRCTN registration reader (port of ``R/prereg-isrctn.R``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast
from urllib.parse import quote

import pandas as pd
import regex

from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.readers import (
    _prereg_fields_row,
    _prereg_get,
    _prereg_inline_history,
    _prereg_read,
    _prereg_registry_fields,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_isrctn_contacts",
    "_isrctn_fetch",
    "_isrctn_fields",
    "_isrctn_key",
    "_isrctn_record_row",
    "_prereg_isrctn_report",
    "isrctn_info",
]

_ISRCTN_RE = regex.compile(r"^(?i:ISRCTN)?\d{8}$")


def _isrctn_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = regex.sub(r"\s", "", str(x))
    if not _ISRCTN_RE.match(s):
        return None
    return regex.sub(r"^\D*", "", s)


def _isrctn_key(x: Any) -> Any:
    """Port of ``R/prereg-isrctn.R::.isrctn_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _isrctn_key_one(x)
    return [_isrctn_key_one(v) for v in x]


def _strip_xml_ns(root: Any) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.rsplit("}", 1)[-1]
        for k in list(el.attrib):
            if "}" in k:
                val = el.attrib.pop(k)
                el.attrib[k.rsplit("}", 1)[-1]] = val


def _xml_text_list(node: Any, xpath: str) -> list[str]:
    nodes = node.xpath(xpath)
    out: list[str] = []
    for item in nodes:
        txt = item if isinstance(item, str) else "".join(item.itertext())
        out.append(txt)
    return out


def _xml_first_text(node: Any, xpath: str) -> str | None:
    nodes = node.xpath(xpath)
    if not nodes:
        return None
    item = nodes[0]
    return item if isinstance(item, str) else "".join(item.itertext())


def _isrctn_fetch(keys: Sequence[str]) -> dict[str, Any] | str:
    """Port of ``R/prereg-isrctn.R::.isrctn_fetch()``."""
    query = quote(" OR ".join(keys), safe="-_.~")
    url = f"https://www.isrctn.com/api/query/format/default?q={query}&limit={2 * len(keys) + 10}"
    resp = _prereg_get(url, "ISRCTN", accept="application/xml")
    if isinstance(resp, str):
        return resp
    from lxml import etree

    try:
        doc = etree.fromstring(resp.content)
    except Exception:
        return "ISRCTN's answer could not be read"
    _strip_xml_ns(doc)
    trials = cast(list[Any], doc.xpath("//fullTrial"))
    want = set(keys)
    out: dict[str, Any] = {}
    for t in trials:
        num = _xml_first_text(t, "trial/isrctn")
        if num is not None and num in want and num not in out:
            out[num] = t
    return out


def _isrctn_contacts(trial: Any) -> list[str]:
    """Port of ``R/prereg-isrctn.R::.isrctn_contacts()``."""
    contacts = trial.xpath("contact")
    out: list[str] = []
    for cn in contacts:
        privacy = _xml_first_text(cn, "privacy")
        if privacy is not None and privacy != "Public":
            continue

        def part(p: str, _cn: Any = cn) -> str | None:
            vals = [v.strip() for v in _xml_text_list(_cn, p) if v.strip()]
            return ", ".join(vals) if vals else None

        name_parts = [
            p for p in (part("title"), part("forename"), part("surname")) if p is not None
        ]
        name = " ".join(name_parts)
        role = part("contactTypes/contactType")
        email = part("contactDetails/email")
        entry = (
            name
            + (f" ({role})" if role is not None else "")
            + (f", {email}" if email is not None else "")
        )
        if entry:
            out.append(entry)
    return out


def _isrctn_fields() -> pd.DataFrame:
    """Port of ``R/prereg-isrctn.R::.isrctn_fields()``."""
    return _prereg_registry_fields("isrctn")


def _isrctn_record_row(trial: Any, fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-isrctn.R::.isrctn_record_row()``."""
    valid = fields.loc[fields["path"].notna()].reset_index(drop=True)
    registered: dict[str, list[str]] = {}
    changed_paths: list[str] = []

    def value(path: str) -> list[str]:
        if trial is None:
            return []
        if path == "contact":
            return _isrctn_contacts(trial)
        vals = [v for v in _xml_text_list(trial, path) if v.strip()]
        hists = [_prereg_inline_history(v) for v in vals]
        registered[path] = [str(h["registered"]) for h in hists if h["registered"] is not None]
        if any(h["changed"] for h in hists):
            changed_paths.append(path)
        return [str(h["current"]) for h in hists if h["current"] is not None]

    row = _prereg_fields_row(valid, value)
    for f in (
        "date_registered",
        "date_start",
        "date_recruitment_end",
        "date_completion",
        "date_last_update",
    ):
        if f in row.columns:
            v = row[f].iloc[0]
            row[f] = pd.Series([None if is_missing(v) else str(v)[:10]], dtype="string")

    num = None if trial is None else _xml_first_text(trial, "trial/isrctn")
    row["id"] = pd.Series([f"ISRCTN{num}" if num else None], dtype="string")

    field_to_path = {
        str(f): str(p) for f, p in zip(valid["field"].tolist(), valid["path"].tolist(), strict=True)
    }

    def first_text(field_name: str) -> str | None:
        p = field_to_path.get(field_name)
        vals = registered.get(p, []) if p is not None else []
        cleaned = [v.strip() for v in vals if v.strip()]
        return "\n".join(cleaned) if cleaned else None

    row["research_questions_registered"] = pd.Series(
        [first_text("research_questions")], dtype="string"
    )
    row["primary_outcomes_registered"] = pd.Series([first_text("primary_outcomes")], dtype="string")
    changed_set = set(changed_paths)
    changed_fields = list(
        dict.fromkeys(
            str(f)
            for f, p in zip(valid["field"].tolist(), valid["path"].tolist(), strict=True)
            if str(p) in changed_set
        )
    )
    row["changed_since_registration"] = pd.Series(
        ["; ".join(changed_fields) if changed_fields else None], dtype="string"
    )
    return _prereg_timing(row)


def isrctn_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from ISRCTN.

    Port of ``R/prereg-isrctn.R::isrctn_info()``.
    """
    fields = _isrctn_fields()

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any] | str:
        trials = _isrctn_fetch(keys)
        if isinstance(trials, str):
            return trials
        return {k: _isrctn_record_row(t, fields) for k, t in trials.items()}

    return _prereg_read(
        id,
        id_col,
        registry="isrctn",
        name="ISRCTN",
        key=_isrctn_key,
        fetch=_fetch,
        empty=_isrctn_record_row(None, fields),
        url=lambda ids: [None if i is None else f"https://www.isrctn.com/{i}" for i in ids],
        batch=40,
        wait=1,
        cache=cache,
    )


def _prereg_isrctn_report(ir: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-isrctn.R::.prereg_isrctn_report()``."""
    when: list[str] = []
    changed: list[str] = []
    outcomes: list[str | None] = []
    regs: list[str] = []

    for i in range(len(ir)):
        prosp = ir["registered_prospectively"].iloc[i]
        days = ir["days_registered_after_start"].iloc[i]
        if is_missing(prosp):
            when.append("no start date")
        elif bool(prosp):
            when.append("before recruitment started")
        else:
            when.append(f"{int(days)} days after recruitment started")

        ch = ir["changed_since_registration"].iloc[i]
        changed.append("nothing" if is_missing(ch) else str(ch).replace("_", " "))

        po = ir["primary_outcomes_registered"].iloc[i]
        if is_missing(po):
            outcomes.append(None)
        else:
            o = str(po).replace("\n", " ")
            outcomes.append(o[:297] + "..." if len(o) > 300 else o)

        u = ir["url"].iloc[i]
        rid = ir["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = ir["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": ir["date_registered"].reset_index(drop=True),
            "recruitment_start": ir["date_start"].reset_index(drop=True),
            "registered_when": pd.Series(when, dtype="string"),
            "sample_size": ir["sample_size"].reset_index(drop=True),
            "changed_since": pd.Series(changed, dtype="string"),
            "primary_outcomes_registered": pd.Series(outcomes, dtype="string"),
        }
    )
    shown = pd.DataFrame(cols)
    n_out = sum(
        bool(regex.search(r"\bprimary_outcomes\b", str(v)))
        for v in ir["changed_since_registration"].tolist()
        if not is_missing(v)
    )
    n_ir = len(ir)
    note = (
        f"For {n_out}, the primary outcomes were changed after registration: "
        "compare the outcomes the article reports with the registered ones."
        if n_out > 0
        else ""
    )
    intro = " ".join(
        [
            f"The study's registration{plural(n_ir)} on ISRCTN {plural(n_ir, 'was', 'were')} read. "
            "ISRCTN keeps the earlier text of a changed item in the registration; the primary "
            "outcomes shown are those first registered.",
            note,
            f"Compare {plural(n_ir, 'it', 'them')} with the article:",
        ]
    )
    return [intro, scroll_table(shown)]
