"""EU Clinical Trials Register (EudraCT) reader (port of ``R/prereg-euctr.R``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

import pandas as pd
import regex

from metacheck._r import plural
from metacheck._values import is_missing
from metacheck.prereg.readers import (
    _prereg_fields_row,
    _prereg_get,
    _prereg_read,
    _prereg_registry_fields,
    _prereg_timing,
)
from metacheck.report import link, scroll_table

__all__ = [
    "_euctr_fetch",
    "_euctr_key",
    "_euctr_parse",
    "_euctr_record_row",
    "_prereg_euctr_report",
    "euctr_info",
]

_EUCTR_RE = regex.compile(r"^\d{4}-\d{6}-\d{2}$")
_SUMMARY_LABELS = frozenset(
    {
        "EudraCT Number",
        "Sponsor's Protocol Code Number",
        "National Competent Authority",
        "Clinical Trial Type",
        "Trial Status",
        "Link",
        "Date on which this record was first entered in the EudraCT database",
    }
)
_ITEM_CODE_RE = regex.compile(r"^[A-Z]\.(\d+(\.\d+)*)?\s")
_ITEM_LETTER_RE = regex.compile(r"^[A-Z]\. ")
_HEADING_UPPER_RE = regex.compile(r"^[A-Z]\. [A-Z]")
_HEADING_PREFIX_RE = regex.compile(r"^[A-Z]\.")
_ISO_DATE_RE = regex.compile(r"^\d{4}-\d{2}-\d{2}$")


class _EuctrProtocol:
    """Ordered list of ``(label, value)`` pairs (preserving repeated labels like R named lists)."""

    def __init__(self, pairs: list[tuple[str, str]] | None = None) -> None:
        self._pairs: list[tuple[str, str]] = list(pairs or [])

    def append(self, key: str, val: str) -> None:
        self._pairs.append((key, val))

    def append_line(self, line: str) -> None:
        k, v = self._pairs[-1]
        self._pairs[-1] = (k, f"{v}\n{line}".strip())

    def get(self, key: str, default: str | None = None) -> str | None:
        for k, v in self._pairs:
            if k == key:
                return v
        return default

    def get_all(self, key: str) -> list[str]:
        return [v for k, v in self._pairs if k == key]

    def __getitem__(self, key: str) -> str:
        val = self.get(key)
        if val is None:
            raise KeyError(key)
        return val

    def __contains__(self, key: object) -> bool:
        return any(k == key for k, _ in self._pairs)

    def keys(self) -> list[str]:
        return [k for k, _ in self._pairs]

    def __len__(self) -> int:
        return len(self._pairs)


def _euctr_key_one(x: Any) -> str | None:
    if is_missing(x) or x is None:
        return None
    s = regex.sub(r"\s", "", str(x))
    return s if _EUCTR_RE.match(s) else None


def _euctr_key(x: Any) -> Any:
    """Port of ``R/prereg-euctr.R::.euctr_key()``."""
    if isinstance(x, str) or x is None or not isinstance(x, Sequence | pd.Series):
        return _euctr_key_one(x)
    return [_euctr_key_one(v) for v in x]


def _euctr_parse(txt: str) -> list[_EuctrProtocol]:
    """Port of ``R/prereg-euctr.R::.euctr_parse()``."""
    lines = txt.replace("\r", "").split("\n")
    starts = [idx for idx, line in enumerate(lines) if line == "Summary"]
    if not starts:
        return []
    ends = [starts[i + 1] for i in range(len(starts) - 1)] + [len(lines)]
    out: list[_EuctrProtocol] = []
    for start, end in zip(starts, ends, strict=True):
        block = lines[start + 1 : end]
        items = _EuctrProtocol()
        key: str | None = None
        for line in block:
            has_colon = ":" in line
            lab = regex.sub(r"\s+", " ", line.split(":", 1)[0].strip()) if has_colon else ""
            new_item = has_colon and (
                bool(_ITEM_CODE_RE.match(line))
                or bool(_ITEM_LETTER_RE.match(line))
                or lab in _SUMMARY_LABELS
            )
            if new_item:
                key = lab
                val = line.split(":", 1)[1].strip()
                items.append(key, val)
            elif (
                key is not None
                and line.strip() != ""
                and not _ITEM_CODE_RE.match(line)
                and not _HEADING_UPPER_RE.match(line)
            ):
                items.append_line(line)
            elif _HEADING_PREFIX_RE.match(line):
                key = None
        out.append(items)
    return out


def _euctr_fetch(keys: Sequence[str]) -> dict[str, list[_EuctrProtocol]] | str:
    """Port of ``R/prereg-euctr.R::.euctr_fetch()``."""
    protocols: list[_EuctrProtocol] = []
    query = quote(" OR ".join(keys), safe="-_.~")
    for page in range(1, 21):
        page_param = f"&page={page}" if page > 1 else ""
        url = (
            "https://www.clinicaltrialsregister.eu/ctr-search/rest/download/full"
            f"?query={query}&mode=current_page{page_param}"
        )
        resp = _prereg_get(url, "the EU Clinical Trials Register", accept="text/plain")
        if isinstance(resp, str):
            if page == 1:
                return resp
            break
        got = _euctr_parse(resp.content.decode("utf-8", "replace"))
        protocols.extend(got)
        if len(got) < 20:
            break
    want = set(keys)
    grouped: dict[str, list[_EuctrProtocol]] = {}
    for p in protocols:
        num = p.get("EudraCT Number")
        if num is not None and num in want:
            grouped.setdefault(num, []).append(p)
    return grouped


def _euctr_record_row(protocols: Sequence[_EuctrProtocol], fields: pd.DataFrame) -> pd.DataFrame:
    """Port of ``R/prereg-euctr.R::.euctr_record_row()``."""
    entered = [
        p.get("Date on which this record was first entered in the EudraCT database")
        for p in protocols
    ]
    if protocols:
        order = sorted(
            range(len(protocols)),
            key=lambda i: (entered[i] is None, entered[i] or ""),
        )
        first = protocols[order[0]]
    else:
        first = _EuctrProtocol()

    def value(path: str) -> list[str]:
        alts = [a.strip() for a in path.split("|")]
        if path.startswith("E.7.1 "):
            return [
                regex.sub(r".*\((Phase [IV]+)\)$", r"\1", a) for a in alts if first.get(a) == "Yes"
            ]
        if path == "B.5.6 E-mail":
            parts: list[str] = []
            for k in (
                "B.5.1 Name of organisation",
                "B.5.2 Functional name of contact point",
                "B.5.6 E-mail",
            ):
                v = first.get(k)
                if v:
                    parts.append(v)
            return [", ".join(parts)] if parts else []
        for p in [first, *protocols]:
            for a in alts:
                vals = [v for v in p.get_all(a) if v]
                if vals:
                    return list(dict.fromkeys(vals))
        return []

    row = _prereg_fields_row(fields, value)
    dates = sorted(d for d in entered if d)
    row["date_registered"] = pd.Series([dates[0] if dates else None], dtype="string")

    decided = sorted(
        d
        for p in protocols
        for d in p.get_all("N. Date of Competent Authority Decision")
        if _ISO_DATE_RE.match(d)
    )
    row["date_authorised"] = pd.Series([decided[0] if decided else None], dtype="string")

    if protocols:
        ms = list(dict.fromkeys(p.get("A.1 Member State Concerned") or "NA" for p in protocols))
        ms_str: str | None = "; ".join(ms)
    else:
        ms_str = None
    row["member_states"] = pd.Series([ms_str], dtype="string")
    row["protocols"] = pd.Series([len(protocols)], dtype="Int64")
    return _prereg_timing(row, start=None)


def euctr_info(id: Any, id_col: int | str = "id", cache: bool = False) -> pd.DataFrame:
    """Retrieve registrations from the EU Clinical Trials Register (EudraCT).

    Port of ``R/prereg-euctr.R::euctr_info()``.
    """
    fields = _prereg_registry_fields("euctr")

    def _fetch(keys: list[str], _given: list[list[str]]) -> dict[str, Any] | str:
        trials = _euctr_fetch(keys)
        if isinstance(trials, str):
            return trials
        return {k: _euctr_record_row(ps, fields) for k, ps in trials.items()}

    return _prereg_read(
        id,
        id_col,
        registry="euctr",
        name="EU Clinical Trials Register",
        key=_euctr_key,
        fetch=_fetch,
        empty=_euctr_record_row([], fields),
        url=lambda ids: [
            None
            if i is None
            else f"https://www.clinicaltrialsregister.eu/ctr-search/search?query=eudract_number:{i}"
            for i in ids
        ],
        batch=5,
        wait=1,
        cache=cache,
    )


def _prereg_euctr_report(eu: pd.DataFrame, list_: bool = False) -> list[Any]:
    """Port of ``R/prereg-euctr.R::.prereg_euctr_report()``."""
    outcomes: list[str | None] = []
    regs: list[str] = []
    for i in range(len(eu)):
        po = eu["primary_outcomes"].iloc[i]
        if is_missing(po):
            outcomes.append(None)
        else:
            o = str(po).replace("\n", " ")
            outcomes.append(o[:297] + "..." if len(o) > 300 else o)
        u = eu["url"].iloc[i]
        rid = eu["id"].iloc[i]
        regs.append(link(None if is_missing(u) else str(u), None if is_missing(rid) else str(rid)))

    cols: dict[str, Any] = {}
    if list_:
        cols["paper_id"] = eu["paper_id"].reset_index(drop=True)
    cols.update(
        {
            "registration": pd.Series(regs, dtype="string"),
            "registered": eu["date_registered"].reset_index(drop=True),
            "first_authorised": eu["date_authorised"].reset_index(drop=True),
            "sample_size": eu["sample_size"].reset_index(drop=True),
            "primary_outcomes": pd.Series(outcomes, dtype="string"),
            "member_states": eu["member_states"].reset_index(drop=True),
        }
    )
    shown = pd.DataFrame(cols)
    n_eu = len(eu)
    intro = (
        f"The study's registration{plural(n_eu)} on the EU Clinical Trials Register "
        f"{plural(n_eu, 'was', 'were')} read, from the protocol submitted first. The register "
        "gives no start date of a trial, so whether it was registered before it started cannot "
        f"be told from it. Compare {plural(n_eu, 'it', 'them')} with the article:"
    )
    return [intro, scroll_table(shown)]
