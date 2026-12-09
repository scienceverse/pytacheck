"""Preregistration Timeline Check (port of ``inst/modules/prereg_dates.R``)."""

from __future__ import annotations

import calendar
import contextlib
import datetime as dt
import re
from typing import Any

import pandas as pd

from metacheck.module import get_prev_outputs, module
from metacheck.modules._empty import empty_input_result, paper_is_empty

__all__ = ["prereg_dates"]

_MONTHS: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_MONTH_RX = "|".join(_MONTHS)
_ISO_RX = re.compile(r"\b((?:19|20)\d{2})-(0?[1-9]|1[0-2])-(0?[1-9]|[12]\d|3[01])\b")
_MDY_RX = re.compile(
    rf"\b({_MONTH_RX})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+((?:19|20)\d{{2}})\b", re.IGNORECASE
)
_DMY_RX = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_RX})\.?\s*,?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_MY_RX = re.compile(rf"\b({_MONTH_RX})\.?\s+((?:19|20)\d{{2}})\b", re.IGNORECASE)

_PREREG_CUE = re.compile(
    r"\b(?:pre-?regist(?:er(?:ed|ing)?|ration)|aspredicted|"
    r"registered\s+(?:on|at|in|via)\s+(?:osf|aspredicted|clinicaltrials|prospero))\b",
    re.IGNORECASE,
)
_DATA_CUE = re.compile(
    r"(?:\bdata\s+(?:were|was|collection)\b|\bcollected\s+(?:between|from|in|on|during)\b|"
    r"\bparticipants\s+were\s+(?:recruited|tested|sampled|enrolled)\b|"
    r"\b(?:recruitment|data\s+collection|testing|fieldwork)\s+"
    r"(?:took\s+place|occurred|ran|began|started|was\s+conducted)\b|"
    r"\bsurvey\s+was\s+(?:fielded|administered|conducted)\b)",
    re.IGNORECASE,
)
_ETHICS_CUE = re.compile(
    r"(?:\bethic(?:s|al)\s+(?:approval|committee|board|clearance|review)\b|"
    r"\b(?:IRB|institutional\s+review\s+board)\b|"
    r"\bapproved\s+by\s+(?:the\s+)?(?:local\s+)?(?:ethics|irb|committee)\b)",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RX = re.compile(r"(?:;|,\s+(?:and|while|whereas|but)\b)", re.IGNORECASE)


def _extract_dates(text: str) -> list[tuple[int, dt.date, dt.date, str]]:
    if not text.strip():
        return []
    used = [False] * len(text)
    hits: list[tuple[int, dt.date, dt.date, str]] = []

    def add(start: int, end: int, d_s: dt.date, d_e: dt.date, prec: str) -> None:
        if any(used[start:end]):
            return
        for i in range(start, end):
            used[i] = True
        hits.append((start, d_s, d_e, prec))

    for m in _ISO_RX.finditer(text):
        with contextlib.suppress(ValueError):
            d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            add(m.start(), m.end(), d, d, "day")

    for m in _MDY_RX.finditer(text):
        with contextlib.suppress(ValueError):
            d = dt.date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
            add(m.start(), m.end(), d, d, "day")

    for m in _DMY_RX.finditer(text):
        with contextlib.suppress(ValueError):
            d = dt.date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
            add(m.start(), m.end(), d, d, "day")

    for m in _MY_RX.finditer(text):
        with contextlib.suppress(ValueError):
            y, mo = int(m.group(2)), _MONTHS[m.group(1).lower()]
            last_day = calendar.monthrange(y, mo)[1]
            add(m.start(), m.end(), dt.date(y, mo, 1), dt.date(y, mo, last_day), "month")

    hits.sort(key=lambda h: h[0])
    return hits


@module(
    title="Preregistration Timeline Check",
    description=(
        "Compare preregistration dates against reported data collection and ethics approval "
        "dates to verify prospective preregistration."
    ),
    details="""
        Compares preregistration dates (from a chained `prereg_check` table and/or manuscript text)
        against data collection and ethics/IRB approval dates extracted from manuscript text
        (metacheck #571).
    """,
    keywords=["method"],
    author=["Jakub Werner"],
    params={"paper": "a paper object or paperlist object"},
)
def prereg_dates(paper: Any) -> dict[str, Any]:
    """Compare preregistration, data collection, and ethics approval dates."""
    from metacheck.papers.tables import paper_id, paper_table
    from metacheck.report import scroll_table

    if paper_is_empty(paper):
        return empty_input_result(paper)

    ids = [str(i) for i in paper_id(paper)]
    tx_all: pd.DataFrame | None = None
    with contextlib.suppress(Exception):
        tx_all = paper_table(paper, "text")
    prev_prereg = get_prev_outputs("prereg_check", "table")

    rows: list[dict[str, Any]] = []
    sum_rows: list[dict[str, Any]] = []

    for pid in ids:
        events: list[dict[str, Any]] = []

        def add_event(
            ev_type: str,
            d_s: dt.date,
            d_e: dt.date,
            prec: str,
            src: str,
            excerpt: str,
            _pid: str = pid,
            _events: list[dict[str, Any]] = events,
        ) -> None:
            _events.append(
                {
                    "paper_id": _pid,
                    "event_type": ev_type,
                    "date_start": d_s.isoformat(),
                    "date_end": d_e.isoformat(),
                    "precision": prec,
                    "source": src,
                    "excerpt": excerpt.strip()[:200],
                    "_ds": d_s,
                    "_de": d_e,
                }
            )

        if isinstance(prev_prereg, pd.DataFrame) and len(prev_prereg) > 0:
            sub = (
                prev_prereg[prev_prereg["paper_id"].astype(str) == pid]
                if "paper_id" in prev_prereg.columns
                else prev_prereg
            )
            for dc in ("date_registered", "registered", "created", "date"):
                if dc not in sub.columns:
                    continue
                for v in sub[dc].tolist():
                    if not isinstance(v, str) or not v.strip():
                        continue
                    for _, ds, de, prec in _extract_dates(v):
                        add_event("preregistration", ds, de, prec, "prereg_check", v)

        sents: list[str] = []
        if isinstance(tx_all, pd.DataFrame) and len(tx_all) > 0 and "text" in tx_all.columns:
            tx_p = (
                tx_all[tx_all["paper_id"].astype(str) == pid]
                if "paper_id" in tx_all.columns
                else tx_all
            )
            sents = [str(s) for s in tx_p["text"].tolist() if isinstance(s, str) and s.strip()]

        for sent in sents:
            ds_hits = _extract_dates(sent)
            if not ds_hits:
                continue
            is_pre = bool(_PREREG_CUE.search(sent))
            is_dat = bool(_DATA_CUE.search(sent))
            is_eth = bool(_ETHICS_CUE.search(sent))
            n_cues = int(is_pre) + int(is_dat) + int(is_eth)
            if n_cues == 0:
                continue
            if n_cues == 1:
                ev_t = (
                    "preregistration"
                    if is_pre
                    else ("data_collection" if is_dat else "ethics_approval")
                )
                if ev_t == "data_collection" and len(ds_hits) >= 2:
                    add_event(
                        ev_t,
                        min(h[1] for h in ds_hits),
                        max(h[2] for h in ds_hits),
                        "day" if all(h[3] == "day" for h in ds_hits) else "month",
                        "text",
                        sent,
                    )
                else:
                    for _, ds, de, prec in ds_hits:
                        add_event(ev_t, ds, de, prec, "text", sent)
            else:
                for clause in _CLAUSE_SPLIT_RX.split(sent):
                    chits = _extract_dates(clause)
                    if not chits:
                        continue
                    if _PREREG_CUE.search(clause):
                        for _, ds, de, prec in chits:
                            add_event("preregistration", ds, de, prec, "text", clause)
                    elif _DATA_CUE.search(clause):
                        add_event(
                            "data_collection",
                            min(h[1] for h in chits),
                            max(h[2] for h in chits),
                            "day" if all(h[3] == "day" for h in chits) else "month",
                            "text",
                            clause,
                        )
                    elif _ETHICS_CUE.search(clause):
                        for _, ds, de, prec in chits:
                            add_event("ethics_approval", ds, de, prec, "text", clause)

        rows.extend(events)
        pre_ev = [e for e in events if e["event_type"] == "preregistration"]
        dat_ev = [e for e in events if e["event_type"] == "data_collection"]
        eth_ev = [e for e in events if e["event_type"] == "ethics_approval"]

        pre_s: dt.date | None = min((e["_ds"] for e in pre_ev), default=None)
        pre_e: dt.date | None = min((e["_de"] for e in pre_ev), default=None)
        dat_s: dt.date | None = min((e["_ds"] for e in dat_ev), default=None)
        dat_e: dt.date | None = max((e["_de"] for e in dat_ev), default=None)
        eth_s: dt.date | None = min((e["_ds"] for e in eth_ev), default=None)

        if pre_s is None or pre_e is None or dat_s is None or dat_e is None:
            status = "insufficient_dates"
        elif pre_e <= dat_s:
            status = "prospective"
        elif pre_s > dat_e:
            status = "retrospective_after"
        elif pre_s > dat_s:
            status = "retrospective_during"
        else:
            status = "ambiguous_same_period"

        eth_after: Any = pd.NA
        if eth_s is not None and dat_e is not None:
            eth_after = eth_s > dat_e
        elif eth_s is not None and dat_s is not None:
            eth_after = eth_s > dat_s

        sum_rows.append(
            {
                "paper_id": pid,
                "prereg_date": pre_s.isoformat() if pre_s else None,
                "data_collection_start": dat_s.isoformat() if dat_s else None,
                "data_collection_end": dat_e.isoformat() if dat_e else None,
                "ethics_date": eth_s.isoformat() if eth_s else None,
                "timeline_status": status,
                "ethics_after_data": eth_after,
            }
        )

    table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in rows], dtype="string"),
            "event_type": pd.Series([r["event_type"] for r in rows], dtype="string"),
            "date_start": pd.Series([r["date_start"] for r in rows], dtype="string"),
            "date_end": pd.Series([r["date_end"] for r in rows], dtype="string"),
            "precision": pd.Series([r["precision"] for r in rows], dtype="string"),
            "source": pd.Series([r["source"] for r in rows], dtype="string"),
            "excerpt": pd.Series([r["excerpt"] for r in rows], dtype="string"),
        }
    )
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in sum_rows], dtype="string"),
            "prereg_date": pd.Series([r["prereg_date"] for r in sum_rows], dtype="string"),
            "data_collection_start": pd.Series(
                [r["data_collection_start"] for r in sum_rows], dtype="string"
            ),
            "data_collection_end": pd.Series(
                [r["data_collection_end"] for r in sum_rows], dtype="string"
            ),
            "ethics_date": pd.Series([r["ethics_date"] for r in sum_rows], dtype="string"),
            "timeline_status": pd.Series([r["timeline_status"] for r in sum_rows], dtype="string"),
            "ethics_after_data": pd.Series(
                [r["ethics_after_data"] for r in sum_rows], dtype="boolean"
            ),
        }
    )

    statuses = set(summary_table["timeline_status"].tolist())
    eth_flag = (
        bool(summary_table["ethics_after_data"].fillna(False).any())
        if len(summary_table)
        else False
    )

    if "retrospective_after" in statuses:
        tl = "red"
        summary_text = (
            "Preregistration date is after the end of reported data collection "
            "(retrospective registration)."
        )
    elif "retrospective_during" in statuses or eth_flag:
        tl = "yellow"
        bits: list[str] = []
        if "retrospective_during" in statuses:
            bits.append("preregistration date falls after the start of data collection")
        if eth_flag:
            bits.append("ethics approval date falls after data collection began")
        summary_text = f"Timeline warning: {'; '.join(bits)}."
    elif "ambiguous_same_period" in statuses:
        tl = "yellow"
        summary_text = (
            "Preregistration and data collection occurred in the same month; exact day-level "
            "dates are needed to confirm prospective registration."
        )
    elif "prospective" in statuses:
        tl = "green"
        summary_text = "Preregistration date precedes reported data collection (prospective)."
    else:
        tl = "na"
        summary_text = (
            "Could not compare preregistration and data collection timelines (one or both dates "
            "were not found in the manuscript)."
        )

    report: Any = (
        [
            summary_text,
            scroll_table(
                table[["event_type", "date_start", "date_end", "precision", "source", "excerpt"]],
                maxrows=15,
            ),
        ]
        if len(table) > 0
        else summary_text
    )

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {},
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
