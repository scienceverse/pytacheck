"""Forensic Statistical Consistency Check (port of ``inst/modules/forensic_check.R``)."""

from __future__ import annotations

import contextlib
import math
import re
from typing import Any

import pandas as pd

from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty

__all__ = ["forensic_check"]

_BINARY_CUE_RX = re.compile(
    r"\b(?:binary|dichotomous|proportion|dummy|coded\s+0|0\s*/\s*1|0\s+(?:or|and)\s+1|"
    r"yes\s*/\s*no|pass\s*/\s*fail|female|male|gender|sex|accuracy|correct(?:ness)?|"
    r"error\s+rate|hit\s+rate)\b",
    re.IGNORECASE,
)
_SCALE_RX = re.compile(
    r"\b(-?\d+)\s*(?:to|[-–—])\s*(-?\d+)\s*(?:point\s+|[-–—]\s*point\s+)?"
    r"(?:likert\s+|rating\s+)?scale\b",
    re.IGNORECASE,
)
_N_RX = re.compile(r"\b[Nn]\s*=\s*(\d+)\b")
_MSD_RX = re.compile(
    r"(?:\bM\b|\bmean\b)\s*=\s*(-?\d+(?:\.\d+)?)"
    r"[^.;\n]{0,30}?(?:\bSD\b|\bs\.d\.\b)\s*=\s*(-?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_PM_RX = re.compile(r"(-?\d+\.\d+)\s*(?:±|\+/-)\s*(-?\d+\.\d+)")
_M_ONLY_RX = re.compile(r"(?:\bM\b|\bmean\b)\s*=\s*(-?\d+\.\d+)", re.IGNORECASE)


def _dec_places(raw: str) -> int:
    s = raw.strip()
    if "." not in s:
        return 0
    return len(s.split(".", 1)[1])


def _check_grim(
    m_val: float | None, m_dec: int, n_val: int | None, n_items: int
) -> tuple[bool, bool | None, list[int]]:
    if m_val is None or n_val is None or n_val < 1:
        return False, None, []
    g = n_val * n_items
    if g > 10**m_dec:
        return False, None, []
    half = 0.5 * (10.0 ** (-m_dec))
    lo = math.ceil((m_val - half - 1e-12) * g)
    hi = math.floor((m_val + half + 1e-12) * g)
    if lo > hi:
        return True, False, []
    valid = [k for k in range(lo, hi + 1) if abs(k / g - m_val) <= half + 1e-10]
    return True, bool(valid), valid


def _check_grimmer(
    sd_val: float | None,
    sd_dec: int | None,
    n_val: int | None,
    grim_tested: bool,
    grim_ok: bool | None,
    grim_sums: list[int],
    n_items: int,
) -> tuple[bool, bool | None]:
    if (
        sd_val is None
        or sd_dec is None
        or n_val is None
        or n_val < 2
        or n_items != 1
        or not grim_tested
    ):
        return False, None
    if sd_val < 0:
        return True, False
    if not grim_ok or not grim_sums:
        return True, False

    half_sd = 0.5 * (10.0 ** (-sd_dec))
    s_lo = max(0.0, sd_val - half_sd)
    s_hi = sd_val + half_sd

    for s_sum in grim_sums:
        q_quot, rem = divmod(s_sum, n_val)
        q_min = (n_val - rem) * (q_quot**2) + rem * ((q_quot + 1) ** 2)
        mean_sq_term = (s_sum * s_sum) / n_val
        q_lo = (n_val - 1) * (s_lo * s_lo) + mean_sq_term
        q_hi = (n_val - 1) * (s_hi * s_hi) + mean_sq_term

        int_lo = max(math.ceil(q_lo - 1e-10), q_min)
        int_hi = math.floor(q_hi + 1e-10)
        if int_lo > int_hi:
            continue

        parity = abs(s_sum) % 2
        cand = int_lo if (abs(int_lo) % 2) == parity else int_lo + 1
        if cand <= int_hi:
            cand_var = (cand - mean_sq_term) / (n_val - 1)
            if cand_var >= -1e-12 and abs(math.sqrt(max(0.0, cand_var)) - sd_val) <= half_sd + 1e-9:
                return True, True
            mid = (int_lo + int_hi) // 2
            if (abs(mid) % 2) != parity:
                mid += 1
            if int_lo <= mid <= int_hi:
                mid_sd = math.sqrt(max(0.0, (mid - mean_sq_term) / (n_val - 1)))
                if abs(mid_sd - sd_val) <= half_sd + 1e-9:
                    return True, True
    return True, False


def _check_debit(
    m_val: float | None,
    m_dec: int,
    sd_val: float | None,
    sd_dec: int | None,
    n_val: int | None,
) -> tuple[bool, bool | None]:
    if (
        m_val is None
        or sd_val is None
        or sd_dec is None
        or n_val is None
        or n_val < 2
        or m_val < 0.0
        or m_val > 1.0
        or sd_val < 0.0
    ):
        return False, None
    half_m = 0.5 * (10.0 ** (-m_dec))
    half_sd = 0.5 * (10.0 ** (-sd_dec))
    k_lo = max(0, math.ceil((m_val - half_m - 1e-12) * n_val))
    k_hi = min(n_val, math.floor((m_val + half_m + 1e-12) * n_val))
    if k_lo > k_hi:
        return True, False
    for k in range(k_lo, k_hi + 1):
        if abs(k / n_val - m_val) > half_m + 1e-10:
            continue
        sd_sample = math.sqrt((k * (n_val - k)) / (n_val * (n_val - 1)))
        if abs(sd_sample - sd_val) <= half_sd + 1e-10:
            return True, True
    return True, False


def _check_sd_range(
    m_val: float | None,
    m_dec: int,
    sd_val: float | None,
    sd_dec: int | None,
    n_val: int | None,
    lo: float | None,
    hi: float | None,
) -> tuple[bool, bool | None, str]:
    if sd_val is not None and sd_val < 0.0:
        return True, False, "Negative SD is mathematically impossible"
    if lo is None or hi is None or hi <= lo:
        return False, None, ""
    half_m = 0.5 * (10.0 ** (-m_dec))
    if m_val is not None and (m_val + half_m < lo - 1e-10 or m_val - half_m > hi + 1e-10):
        return True, False, f"Mean {m_val:g} lies outside [{lo:g}, {hi:g}] scale"
    if sd_val is None or sd_dec is None or m_val is None:
        return False, None, ""
    half_sd = 0.5 * (10.0 ** (-sd_dec))
    m_lo = max(lo, min(hi, m_val - half_m))
    m_hi = max(lo, min(hi, m_val + half_m))
    mid = (lo + hi) / 2.0
    if m_lo <= mid <= m_hi:
        m_star = mid
    elif abs(m_lo - mid) < abs(m_hi - mid):
        m_star = m_lo
    else:
        m_star = m_hi
    n_factor = (n_val / (n_val - 1)) if (n_val is not None and n_val >= 2) else 1.0
    sd_max = math.sqrt(max(0.0, n_factor * (hi - m_star) * (m_star - lo)))
    if sd_val - half_sd > sd_max + 1e-9:
        return (
            True,
            False,
            f"SD exceeds maximum possible ({sd_max:.3f}) for [{lo:g}, {hi:g}] scale",
        )
    return True, True, ""


def _extract_tuples(sent: str) -> list[tuple[str, str | None, int | None]]:
    if not sent.strip():
        return []
    n_hits: list[tuple[int, int]] = []
    for m in _N_RX.finditer(sent):
        val = int(m.group(1))
        if val >= 2:
            n_hits.append((m.start(), val))

    def nearest_n(pos: int) -> int | None:
        if not n_hits:
            return None
        for p, v in n_hits:
            if 0 <= p - pos <= 60:
                return v
        return min(n_hits, key=lambda item: abs(item[0] - pos))[1]

    out: list[tuple[str, str | None, int | None]] = [
        (m.group(1), m.group(2), nearest_n(m.start())) for m in _MSD_RX.finditer(sent)
    ]
    if not out:
        out = [(m.group(1), m.group(2), nearest_n(m.start())) for m in _PM_RX.finditer(sent)]
    if not out and n_hits:
        out = [(m.group(1), None, nearest_n(m.start())) for m in _M_ONLY_RX.finditer(sent)]
    return out


@module(
    title="Forensic Statistical Consistency Check (GRIM, GRIMMER, DEBIT, SD Range)",
    description=(
        "Extract reported (M, SD, N) summary statistics from manuscript text and test them for "
        "mathematical consistency using GRIM, GRIMMER, DEBIT, and scale-range bounds."
    ),
    details="""
        Implements four numerical consistency checks for editorial screening (metacheck #571):
        GRIM (Brown & Heathers, 2017), GRIMMER (Anaya, 2016; Allard, 2018), DEBIT
        (Heathers & Brown, 2019), and scale-bound SD range checks (Bhatia-Davis inequality).

        Treat flagged inconsistencies as prompts for manual verification of subgroup sample sizes
        and item counts.
    """,
    keywords=["results"],
    author=["Jakub Werner"],
    params={
        "paper": "a paper object or paperlist object",
        "items": "positive integer; number of scale items averaged per score for GRIM (default 1)",
        "binary": (
            "if True, apply DEBIT to every tuple with 0 <= M <= 1 even without binary wording "
            "(default False)"
        ),
        "scale_min": "optional lower bound of the measurement scale for SD-range checks",
        "scale_max": "optional upper bound of the measurement scale for SD-range checks",
    },
)
def forensic_check(
    paper: Any,
    items: int = 1,
    binary: bool = False,
    scale_min: float | None = None,
    scale_max: float | None = None,
) -> dict[str, Any]:
    """Test extracted (M, SD, N) tuples with GRIM, GRIMMER, DEBIT, and SD-range bounds."""
    from metacheck._r.base import plural
    from metacheck.papers.tables import paper_id, paper_table
    from metacheck.report import scroll_table

    if paper_is_empty(paper):
        return empty_input_result(paper)

    n_items = max(1, int(items))
    ids = [str(i) for i in paper_id(paper)]
    tx_all: pd.DataFrame | None = None
    with contextlib.suppress(Exception):
        tx_all = paper_table(paper, "text")

    rows: list[dict[str, Any]] = []
    sum_rows: list[dict[str, Any]] = []

    for pid in ids:
        sents: list[str] = []
        if isinstance(tx_all, pd.DataFrame) and len(tx_all) > 0 and "text" in tx_all.columns:
            tx_p = (
                tx_all[tx_all["paper_id"].astype(str) == pid]
                if "paper_id" in tx_all.columns
                else tx_all
            )
            sents = [str(s) for s in tx_p["text"].tolist() if isinstance(s, str) and s.strip()]

        p_rows: list[dict[str, Any]] = []
        for sent in sents:
            tups = _extract_tuples(sent)
            if not tups:
                continue

            lo = scale_min
            hi = scale_max
            if lo is None or hi is None:
                sm = _SCALE_RX.search(sent)
                if sm:
                    lo_d, hi_d = float(sm.group(1)), float(sm.group(2))
                    if hi_d > lo_d:
                        lo = lo_d if lo is None else lo
                        hi = hi_d if hi is None else hi
            is_bin_sent = binary or bool(_BINARY_CUE_RX.search(sent))

            for m_str, sd_str, n_val in tups:
                m_val = float(m_str)
                m_dec = _dec_places(m_str)
                sd_val = float(sd_str) if sd_str is not None else None
                sd_dec = _dec_places(sd_str) if sd_str is not None else None

                g_tested, g_ok, g_sums = _check_grim(m_val, m_dec, n_val, n_items)
                gr_tested, gr_ok = _check_grimmer(
                    sd_val, sd_dec, n_val, g_tested, g_ok, g_sums, n_items
                )
                if is_bin_sent and 0.0 <= m_val <= 1.0 and sd_val is not None:
                    db_tested, db_ok = _check_debit(m_val, m_dec, sd_val, sd_dec, n_val)
                else:
                    db_tested, db_ok = False, None
                sr_tested, sr_ok, sr_reason = _check_sd_range(
                    m_val, m_dec, sd_val, sd_dec, n_val, lo, hi
                )

                if not (g_tested or gr_tested or db_tested or sr_tested):
                    continue

                notes: list[str] = []
                if g_ok is False:
                    notes.append("GRIM inconsistency")
                if gr_ok is False:
                    notes.append("GRIMMER inconsistency")
                if db_ok is False:
                    notes.append("DEBIT inconsistency")
                if sr_ok is False:
                    notes.append(sr_reason)
                any_inc = bool(notes)

                p_rows.append(
                    {
                        "paper_id": pid,
                        "mean": m_val,
                        "sd": sd_val,
                        "n": n_val,
                        "mean_dec": m_dec,
                        "sd_dec": sd_dec,
                        "grim": pd.NA if g_ok is None else g_ok,
                        "grimmer": pd.NA if gr_ok is None else gr_ok,
                        "debit": pd.NA if db_ok is None else db_ok,
                        "sd_range": pd.NA if sr_ok is None else sr_ok,
                        "any_inconsistency": any_inc,
                        "note": "; ".join(notes) if any_inc else "Consistent",
                        "sentence": sent.strip()[:200],
                    }
                )

        rows.extend(p_rows)
        sum_rows.append(
            {
                "paper_id": pid,
                "n_tuples": len(p_rows),
                "n_grim_tested": sum(1 for r in p_rows if r["grim"] is not pd.NA),
                "n_grim_failed": sum(1 for r in p_rows if r["grim"] is False),
                "n_grimmer_tested": sum(1 for r in p_rows if r["grimmer"] is not pd.NA),
                "n_grimmer_failed": sum(1 for r in p_rows if r["grimmer"] is False),
                "n_debit_tested": sum(1 for r in p_rows if r["debit"] is not pd.NA),
                "n_debit_failed": sum(1 for r in p_rows if r["debit"] is False),
                "n_sd_range_failed": sum(1 for r in p_rows if r["sd_range"] is False),
                "n_inconsistent": sum(1 for r in p_rows if r["any_inconsistency"]),
            }
        )

    table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in rows], dtype="string"),
            "mean": pd.Series([r["mean"] for r in rows], dtype="float64"),
            "sd": pd.Series([r["sd"] for r in rows], dtype="float64"),
            "n": pd.Series([r["n"] for r in rows], dtype="Int64"),
            "mean_dec": pd.Series([r["mean_dec"] for r in rows], dtype="Int64"),
            "sd_dec": pd.Series([r["sd_dec"] for r in rows], dtype="Int64"),
            "grim": pd.Series([r["grim"] for r in rows], dtype="boolean"),
            "grimmer": pd.Series([r["grimmer"] for r in rows], dtype="boolean"),
            "debit": pd.Series([r["debit"] for r in rows], dtype="boolean"),
            "sd_range": pd.Series([r["sd_range"] for r in rows], dtype="boolean"),
            "any_inconsistency": pd.Series([r["any_inconsistency"] for r in rows], dtype="boolean"),
            "note": pd.Series([r["note"] for r in rows], dtype="string"),
            "sentence": pd.Series([r["sentence"] for r in rows], dtype="string"),
        }
    )
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series([r["paper_id"] for r in sum_rows], dtype="string"),
            "n_tuples": pd.Series([r["n_tuples"] for r in sum_rows], dtype="Int64"),
            "n_grim_tested": pd.Series([r["n_grim_tested"] for r in sum_rows], dtype="Int64"),
            "n_grim_failed": pd.Series([r["n_grim_failed"] for r in sum_rows], dtype="Int64"),
            "n_grimmer_tested": pd.Series([r["n_grimmer_tested"] for r in sum_rows], dtype="Int64"),
            "n_grimmer_failed": pd.Series([r["n_grimmer_failed"] for r in sum_rows], dtype="Int64"),
            "n_debit_tested": pd.Series([r["n_debit_tested"] for r in sum_rows], dtype="Int64"),
            "n_debit_failed": pd.Series([r["n_debit_failed"] for r in sum_rows], dtype="Int64"),
            "n_sd_range_failed": pd.Series(
                [r["n_sd_range_failed"] for r in sum_rows], dtype="Int64"
            ),
            "n_inconsistent": pd.Series([r["n_inconsistent"] for r in sum_rows], dtype="Int64"),
        }
    )

    n_tot = len(table)
    n_inc = int(table["any_inconsistency"].fillna(False).sum()) if n_tot else 0

    if n_tot == 0:
        tl = "na"
        summary_text = (
            "No testable (M, SD, N) summary statistics were extracted for GRIM, GRIMMER, "
            "DEBIT, or SD-range checks."
        )
        report: Any = summary_text
    elif n_inc == 0:
        tl = "green"
        summary_text = (
            f"All {n_tot} testable summary statistic{plural(n_tot)} passed forensic "
            "consistency checks (GRIM/GRIMMER/DEBIT/SD range)."
        )
        report = [
            summary_text,
            scroll_table(
                table[["mean", "sd", "n", "grim", "grimmer", "debit", "sd_range", "note"]],
                maxrows=15,
            ),
        ]
    else:
        tl = "yellow"
        summary_text = (
            f"{n_inc} of {n_tot} testable summary statistic{plural(n_tot)} showed potential "
            "numerical inconsistencies (verify sample sizes and item counts manually)."
        )
        flagged = table[table["any_inconsistency"].fillna(False)]
        report = [
            summary_text,
            scroll_table(
                flagged[
                    ["mean", "sd", "n", "grim", "grimmer", "debit", "sd_range", "note", "sentence"]
                ],
                maxrows=15,
            ),
        ]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {
            "n_tuples": 0,
            "n_grim_tested": 0,
            "n_grim_failed": 0,
            "n_grimmer_tested": 0,
            "n_grimmer_failed": 0,
            "n_debit_tested": 0,
            "n_debit_failed": 0,
            "n_sd_range_failed": 0,
            "n_inconsistent": 0,
        },
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
