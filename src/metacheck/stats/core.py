"""``stats()``: check the statistics reported in papers (port of ``R/stats.R``)."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any

import pandas as pd

from metacheck._r.regex import compile_r

__all__ = ["stats"]

_ALL_STATS = ("t", "F", "cor", "chisq", "Z", "Q")
_CHI_LETTER = "([\u03c7\u03a7Xx\uab53\U0001d712\U0001d6d8\U0001d74c])"
_CHI_SQUARED_SIGN = re.compile(_CHI_LETTER + r"(\s?)\u00b2")
_CHI_SQUARED_RAW = re.compile("(^|" + _CHI_LETTER + r"(?:\\\s)?)2")
_ETA_SQUARED_P = re.compile(r"([\u03b7\u03c9])(\s?)([2\u00b2])(\s?_?)[pP](?=\s?[<>=\u2264\u2265])")
_STATCHECK_HINT = re.compile(r"[·•∙⋅²ηω]|(?:[eE]|10)\s*[\^−–-]|[−–-][ \t]+\.?\d")
_SPACED_T_MINUS = re.compile(
    r"(\b(?:[tr]\s*\(\s*\d+(?:\.\d+)?\s*\)|[zZ])\s*=\s*)([-\u2212\u2013])([ \t]+)(?=\.?[0-9])"
)
_P_POWER = re.compile(
    r"(\bp\s*[=<>≤≥]\s*)([1-9](?:\.\d+)?)\s*(?:e|[x×*]\s*10\s*\^?)"
    r"\s*[-−–]\s*(\d{1,3})(?![\da-z]|\.\d)",
    re.I,
)


def _statcheck_text(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Prepare a sentence for statcheck while tracking exact source offsets.

    * Normalises raised decimal dots and raised-dot powers of ten.
    * Moves a space after a minus sign before it (preserving string offsets).
    * Rewrites chi-squared ``²`` as ``2`` and ``η2 p`` as ``ηp2`` (same length).
    * Expands scientific-notation p-values (``1.20e−4`` -> ``0.000120``) keeping
      trailing zeros so statcheck counts decimal places accurately, recording
      length shifts to recover the exact printed slice in ``raw``.
    """
    from metacheck.stats.helpers import _stat_numeric_text

    shifts: list[tuple[int, int]] = []

    def decimal(m: re.Match[str]) -> str:
        power = int(m[3])
        if not 1 <= power <= 307:
            return m[0]
        result = m[1] + "0." + "0" * (power - 1) + m[2].replace(".", "")
        shift = (shifts[-1][1] if shifts else 0) + len(m[0]) - len(result)
        shifts.append((m.end() - shift, shift))
        return result

    checked = _stat_numeric_text(text)
    if "\u00b2" in checked:
        checked = _CHI_SQUARED_SIGN.sub(r"\1\g<2>2", checked)
    if "\u03b7" in checked or "\u03c9" in checked:
        checked = _ETA_SQUARED_P.sub(lambda m: f"{m[1]}p{m[3]}{m[2]}{m[4]}", checked)
    # Move the space in "t(20)=− 2.00" or "z = – 1.48" before the minus (and
    # normalise en-dash to plain "-") so statcheck reads the sign without
    # changing character offsets.
    checked = _SPACED_T_MINUS.sub(r"\1\3-", checked)
    return _P_POWER.sub(decimal, checked), shifts


def _source_pos(position: int, shifts: list[tuple[int, int]]) -> int:
    """Translate a boundary in the checked sentence back to the printed one."""
    for boundary, shift in reversed(shifts):
        if boundary <= position:
            return position + shift
    return position


def stats(
    text: Any,
    stat: str | Iterable[str] = _ALL_STATS,
    OneTailedTests: bool = False,
    alpha: float = 0.05,
    pEqualAlphaSig: bool = True,
    pZeroError: bool = True,
    OneTailedTxt: bool = False,
    AllPValues: bool = False,
    *,
    include_tables: bool = False,
) -> pd.DataFrame:
    """Check the statistics in a paper, paper list, text table or strings (``stats()``).

    Port of ``R/stats.R::stats()``: every sentence that contains a digit is
    run through statcheck (:func:`metacheck.stats.statcheck.statcheck`, with
    the settings R passes on through ``...``). Returns statcheck's columns
    (without ``source``) followed by the columns of the matching sentence
    (``text``, ``paper_id``, ``header`` ...), or an empty DataFrame when
    nothing is found. A string or a sequence of strings gives statcheck's
    columns followed by ``text`` and ``text_id`` (the position of the string).

    Differs from metacheck (U4, D78): a sentence keeps its other results when
    statcheck stops on one of them (metacheck drops the whole sentence on the
    first error, e.g. for ``t(20) = (2.1``; since 0.4.3.7 it mutes warnings,
    so an unrelated ``p = .05-.10`` no longer drops a sentence); and the
    settings are ordinary keyword (or positional) arguments, so a misspelt
    or abbreviated name raises :class:`TypeError` (R matched unique prefixes)
    and invalid values :class:`ValueError`.
    """
    from metacheck.papers.model import Paper, PaperList
    from metacheck.stats.helpers import _stat_formatted_text
    from metacheck.stats.statcheck import _statcheck_quiet
    from metacheck.text.search import text_search

    orig_input = text
    # a character vector is searched as a text table, one row per string
    # (metacheck 0.4.3.7; it stopped with "argument is of length zero", U4)
    if isinstance(text, str):
        text = [text]
    if isinstance(text, (list, tuple)) and all(isinstance(t, str) or pd.isna(t) for t in text):
        text = pd.DataFrame(
            {"text": pd.Series(list(text), dtype="object"), "text_id": range(1, len(text) + 1)}
        )

    # lines with stats must have at least one number
    table: pd.DataFrame = text_search(text, "[0-9]")

    # Optionally scan inline reported tests inside bibr table.contents cells
    if include_tables and isinstance(orig_input, Paper | PaperList):
        cell_rows = _table_cell_stat_rows(orig_input)
        if cell_rows is not None and len(cell_rows):
            from metacheck._r.frames import bind_rows

            table = bind_rows([table, cell_rows]).reset_index(drop=True)

    # Repair statistical superscripts/subscripts from bibr's text.formatted for
    # statcheck scanning only, leaving table["text"] as the paper's original text.
    scan_table = _stat_formatted_text(table)
    texts = [None if pd.isna(t) else str(t) for t in scan_table["text"].tolist()]
    originals: dict[int, tuple[str, list[tuple[int, int]]]] = {}
    for i, sentence in enumerate(texts):
        if sentence and _STATCHECK_HINT.search(sentence):
            checked, shifts = _statcheck_text(sentence)
            if checked != sentence:
                originals[i] = sentence, shifts
                texts[i] = checked
    sources, columns = _statcheck_quiet(
        texts, stat, OneTailedTests, alpha, pEqualAlphaSig, pZeroError, OneTailedTxt, AllPValues
    )
    if not sources:
        return pd.DataFrame()
    # dplyr::left_join(checks, text, by = "source"), then drop `source`
    right = table.drop(columns=["source"], errors="ignore")
    right = right.iloc[sources].reset_index(drop=True)
    left = pd.DataFrame(columns)
    if "raw" in left:
        # Recover each occurrence in order from its checked sentence first
        # (preserving exact raised dots, spaced minuses, chi², and scientific
        # notation even when the same p appears twice with different typography).
        cursors: dict[tuple[int, str], int] = {}
        printed = table["text"].tolist()
        for i, source in enumerate(sources):
            raw = left.at[i, "raw"]
            if not isinstance(raw, str):
                continue
            if source in originals:
                sentence, shifts = originals[source]
                if sentence == printed[source]:
                    prepared = texts[source]
                    if prepared:
                        start = prepared.find(raw, cursors.get((source, raw), 0))
                        if start >= 0:
                            cursors[source, raw] = end = start + len(raw)
                            left.at[i, "raw"] = sentence[
                                _source_pos(start, shifts) : _source_pos(end, shifts)
                            ]
                            continue
            left.at[i, "raw"] = _statcheck_raw(raw, printed[source])
    dupes = [c for c in right.columns if c in left.columns]
    if dupes:
        left = left.rename(columns={c: f"{c}.x" for c in dupes})
        right = right.rename(columns={c: f"{c}.y" for c in dupes})
    return pd.concat([left, right], axis=1)


def _statcheck_raw(raw: Any, printed: Any) -> Any:
    """statcheck's ``raw`` as the paper prints it: with its sign for the 2 of chi-squared (``raw``
    can start with that 2, as in "(\u03c7 \u00b2 (1) = ...") and with its minus."""
    if not isinstance(raw, str) or not isinstance(printed, str) or raw in printed:
        return raw
    pattern = _CHI_SQUARED_RAW.sub("\\1[2\u00b2]", re.escape(raw))
    m = re.search(pattern.replace("\\-", "[-\u2212\u2013]\\s*"), printed)
    return raw if m is None else m.group()


_INLINE_STAT_CELL = re.compile(r"[=<>\u2264\u2265]")


def _table_cell_stat_rows(paper: Any) -> pd.DataFrame | None:
    """Extract table cells that contain digits and a comparator for statcheck scanning."""
    from metacheck._values import is_missing
    from metacheck.papers.tables import paper_table
    from metacheck.statout.match_table import (
        _table_contents_depths,
        _table_effective_contents,
        _table_split_header,
    )
    from metacheck.text.extract import _cells

    tb = paper_table(paper, "table")
    if not len(tb) or not ({"contents", "html"} & set(tb.columns)):
        return None
    pids = tb["paper_id"].tolist()
    sids = tb["section_id"].tolist() if "section_id" in tb.columns else [None] * len(tb)
    tids = tb["text_id"].tolist() if "text_id" in tb.columns else [None] * len(tb)
    depths = _table_contents_depths(paper)
    rows: list[tuple[Any, Any, Any, str]] = []
    for i in range(len(tb)):
        eff = _table_effective_contents(tb, i, depths[i])
        if eff is None:
            continue
        ct, depth = eff
        pid, sid, tid = pids[i], sids[i], tids[i]
        _, data_rows = _table_split_header([_cells(r) for r in ct], depth)
        for row in data_rows:
            for val in row:
                if is_missing(val):
                    continue
                s = str(val).strip()
                if len(s) >= 8 and any(ch.isdigit() for ch in s) and _INLINE_STAT_CELL.search(s):
                    rows.append((pid, sid, tid, s))
    if not rows:
        return None
    return pd.DataFrame(
        {
            "paper_id": pd.Series([r[0] for r in rows], dtype="string"),
            "section_id": pd.Series([r[1] for r in rows], dtype="Int64"),
            "text_id": pd.Series([r[2] for r in rows], dtype="Int64"),
            "text": pd.Series([r[3] for r in rows], dtype="string"),
        }
    )


# ---------------------------------------------------------------------------
# One-sided tests, bounds and variance tests (metacheck #695, points 5 and 6)
# ---------------------------------------------------------------------------


def _decimals(s: str) -> int:
    """R ``decimals()`` of ``R/stats.R``: the number of decimals of the first number in *s*."""
    s = re.sub(r"^[^0-9.]*", "", s)
    if "." not in s:
        return 0
    return len(re.sub(r"^[^.]*\.", "", re.sub(r"[^0-9.].*$", "", s, count=1), count=1))


def _num(x: Any) -> float:
    """``suppressWarnings(as.numeric(x))``: NaN for a missing value."""
    if x is None or x is pd.NA:
        return math.nan
    try:
        return float(x)
    except (TypeError, ValueError):
        return math.nan


def _p_of(test_type: str, df1: float, df2: float, v: float) -> float:
    """The p of a statistic: two-sided for t, upper tail for F (R ``p_of()``)."""
    from metacheck.stats.statcheck import _f_upper, _t_two_sided

    if test_type == "t":
        return float(_t_two_sided(v, df2))
    return float(_f_upper(v, df1, df2))


def _raw_parts(raw: Any) -> tuple[str, str]:
    """The statistic's text and the p's text of a statcheck ``raw`` string."""
    raw = "NA" if raw is None or raw is pd.NA else str(raw)
    test_txt = re.sub(
        r"^.*?[=<>]\s*", "", re.sub(r",\s*[pP]\s*[=<>].*$", "", raw, count=1), count=1
    )
    p_txt = re.sub(r"^.*[pP]\s*[=<>]\s*", "", raw, count=1)
    return test_txt, p_txt


def _fits_range(comp: Any, rp: float, d_p: int, p_rng: tuple[float, float]) -> bool | None:
    """Whether the reported p (``comp`` ``rp``) agrees with the range of possible p-values."""
    if math.isnan(p_rng[0]) or math.isnan(p_rng[1]):
        return None
    if comp == "<":
        return p_rng[0] < rp
    if comp == ">":
        return p_rng[1] > rp
    half_p = 0.5 * 10.0 ** -max(d_p, 1)
    return p_rng[0] <= rp + half_p and p_rng[1] >= rp - half_p


_VAR_SENTENCE = (
    r"\b(?:equal(?:ity)?|homogene\w*|equality)\s+(?:of\s+)?variances?\b"
    r"|\bvariances?\s+(?:were|was|are|is)\s+(?:not\s+)?(?:equal|homogene)"
    r"|\bvariance\s+ratio\b|\bvar\.test\b"
)


_ONE_SIDED_RX = (
    r"\bone[- ]?(?:tailed|sided)\b|\bdirectional\s+(?:tests?|hypothes[ie]s|predictions?)\b|"
    r"\b(?:tests?|hypothes[ie]s)\s+(?:were|was)\s+directional\b"
)
_ONE_SIDED_SCANNER: Any = None


def _one_sided_scanner() -> Any:
    global _ONE_SIDED_SCANNER
    if _ONE_SIDED_SCANNER is None:
        from metacheck._scan import MultiScanner

        _ONE_SIDED_SCANNER = MultiScanner(
            (
                "one-tailed",
                "one tailed",
                "onetailed",
                "one-sided",
                "one sided",
                "onesided",
                "directional",
            ),
            ignore_case=True,
        )
    return _ONE_SIDED_SCANNER


def _stat_bound_or_variance_fits(table: pd.DataFrame) -> list[bool | None]:
    """Port of ``.stat_bound_or_variance_fits()`` of ``R/stats.R``.

    For statcheck's rows (t- and F-tests): whether the reported p fits when
    statcheck's reading of the test is too strict, within the rounding of the
    statistic and the p. A statistic written with "<" or ">" is a bound, and an
    F-test for equal variances reports a two-sided p, twice statcheck's. ``None``
    (``NA``) where neither applies.
    """
    n = len(table)
    out: list[bool | None] = [None] * n
    if not n:
        return out
    rx = compile_r(_VAR_SENTENCE, ignore_case=True, perl=True)
    tt_col = table["test_type"].tolist()
    df1_col = table["df1"].tolist()
    df2_col = table["df2"].tolist()
    tv_col = table["test_value"].tolist()
    rp_col = table["reported_p"].tolist()
    tcomp_col = table["test_comp"].tolist() if "test_comp" in table.columns else ["="] * n
    text_col = table["text"].tolist() if "text" in table.columns else [""] * n
    raw_col = table["raw"].tolist()
    pcomp_col = table["p_comp"].tolist()
    for i in range(n):
        test_type = tt_col[i]
        df1 = _num(df1_col[i])
        df2 = _num(df2_col[i])
        tv = abs(_num(tv_col[i]))
        rp = _num(rp_col[i])
        if (
            math.isnan(tv)
            or math.isnan(rp)
            or math.isnan(df2)
            or test_type not in ("t", "F")
            or (test_type == "F" and math.isnan(df1))
        ):
            continue
        tcomp_raw = tcomp_col[i]
        tcomp = (
            None
            if (tcomp_raw is None or tcomp_raw is pd.NA or pd.isna(tcomp_raw))
            else str(tcomp_raw)
        )
        bound = tcomp in ("<", ">")
        text_raw = text_col[i]
        variance = (
            test_type == "F"
            and rx.search(
                "NA"
                if (text_raw is None or text_raw is pd.NA or pd.isna(text_raw))
                else str(text_raw)
            )
            is not None
        )
        if not bound and not variance:
            continue
        test_txt, p_txt = _raw_parts(raw_col[i])
        d_t, d_p = _decimals(test_txt), _decimals(p_txt)
        half_t = 0.5 * 10.0**-d_t
        # the statistic's possible values
        if tcomp == "<":
            rng = (0.0, tv + half_t)
        elif tcomp == ">":
            rng = (max(0.0, tv - half_t), math.inf)
        else:
            rng = (max(0.0, tv - half_t), tv + half_t)
        ps = [_p_of(test_type, df1, df2, rng[0]), _p_of(test_type, df1, df2, rng[1])]
        p_rng = (min(ps), max(ps)) if not any(math.isnan(p) for p in ps) else (math.nan, math.nan)
        if variance:
            p_rng = (min(1.0, 2 * p_rng[0]), min(1.0, 2 * p_rng[1]))
        comp_raw = pcomp_col[i]
        out[i] = _fits_range(
            None if (comp_raw is None or comp_raw is pd.NA or pd.isna(comp_raw)) else str(comp_raw),
            rp,
            d_p,
            p_rng,
        )
    return out


def _non_ref_text_rows(paper: Any) -> pd.DataFrame:
    """Port of ``.non_ref_text_rows()`` of ``R/stats.R``.

    Manuscript text rows excluding the reference list (``section_type == "references"``
    or ``text.kind == "reference"`` in bibr 13.x). Used where cited paper titles in
    the bibliography should not count as statements by the paper itself.
    """
    from metacheck._values import is_missing
    from metacheck.papers.tables import paper_table

    tx = paper_table(paper, "text")
    if not isinstance(tx, pd.DataFrame) or len(tx) == 0:
        return tx
    is_ref = [False] * len(tx)
    if "kind" in tx.columns:
        for i, k in enumerate(tx["kind"].tolist()):
            if not is_missing(k) and str(k).lower() == "reference":
                is_ref[i] = True
    if "section_id" in tx.columns:
        try:
            sec = paper_table(paper, "section", cols=["section_id", "section_type"])
        except Exception:
            sec = None
        if (
            isinstance(sec, pd.DataFrame)
            and len(sec)
            and {"section_id", "section_type"} <= set(sec.columns)
        ):
            ref_sections: set[tuple[str, str]] = set()
            for pid, sid, stype in zip(
                sec["paper_id"].tolist(),
                sec["section_id"].tolist(),
                sec["section_type"].tolist(),
                strict=True,
            ):
                if not is_missing(stype) and str(stype).lower() == "references":
                    ref_sections.add(
                        (
                            "NA" if is_missing(pid) else str(pid),
                            "NA" if is_missing(sid) else str(sid),
                        )
                    )
            if ref_sections:
                for i, (pid, sid) in enumerate(
                    zip(tx["paper_id"].tolist(), tx["section_id"].tolist(), strict=True)
                ):
                    key = (
                        "NA" if is_missing(pid) else str(pid),
                        "NA" if is_missing(sid) else str(sid),
                    )
                    if key in ref_sections:
                        is_ref[i] = True
    if not any(is_ref):
        return tx
    return tx.loc[[not r for r in is_ref]].reset_index(drop=True)


def _paper_says_one_sided(paper: Any) -> pd.Series:
    """Port of ``.paper_says_one_sided()`` of ``R/stats.R``.

    Whether a paper says its tests are one-sided anywhere in its text (excluding
    the reference list), as a boolean Series by ``paper_id``: statcheck reads one
    sentence at a time.
    """
    from metacheck.core.doc import Doc
    from metacheck.papers.model import Paper

    rx = compile_r(_ONE_SIDED_RX, ignore_case=True, perl=True)
    scanner = _one_sided_scanner()
    if isinstance(paper, Paper):
        raw_text = paper._tables.get("text")
        if not (isinstance(raw_text, pd.DataFrame) and (raw_text.columns == "text").sum() > 1):
            doc = Doc.of(paper)
            if "text" not in doc.missing:
                if doc.n == 0:
                    return pd.Series([], dtype=bool, index=pd.Index([], dtype=object))
                sec_types = doc.section_type
                kinds = doc.values("kind") if "kind" in doc.columns else None

                def _is_ref_row(idx: int) -> bool:
                    st = sec_types[idx]
                    if isinstance(st, str) and st.lower() == "references":
                        return True
                    if kinds is not None:
                        kv = kinds[idx]
                        if isinstance(kv, str) and kv.lower() == "reference":
                            return True
                    return False

                if all(_is_ref_row(i) for i in range(doc.n)):
                    return pd.Series([], dtype=bool, index=pd.Index([], dtype=object))
                cand = scanner.row_hits(doc.text)
                hit = any(
                    rx.search(doc.text[i]) is not None
                    for i in cand
                    if doc.text[i] is not None and not _is_ref_row(i)
                )
                pid = doc.paper_id
                if pid is None or pd.isna(pid):
                    return pd.Series([], dtype=bool, index=pd.Index([], dtype=object))
                return pd.Series([hit], index=pd.Index([pid], name="paper_id"), dtype=bool)
    tx = _non_ref_text_rows(paper)
    if not isinstance(tx, pd.DataFrame) or len(tx) == 0 or "text" not in tx.columns:
        return pd.Series([], dtype=bool, index=pd.Index([], dtype=object))
    raw_texts = [None if pd.isna(t) else str(t) for t in tx["text"].tolist()]
    cand = scanner.row_hits(raw_texts)
    pids = tx["paper_id"].tolist()
    says = [False] * len(raw_texts)
    for i in cand:
        t = raw_texts[i]
        if t is not None and rx.search(t) is not None:
            says[i] = True
    frame = pd.DataFrame({"paper_id": pids, "says": says})
    out = frame.groupby("paper_id", sort=True, dropna=True)["says"].any()
    return out.astype(bool)


def _stat_one_sided_fits(table: pd.DataFrame) -> list[bool | None]:
    """Port of ``.stat_one_sided_fits()`` of ``R/stats.R``.

    For statcheck's rows (t-tests, and F-tests with one degree of freedom in the
    numerator, which are a t squared): whether the reported p fits a one-sided
    test in either direction, within the rounding of the statistic and the p:
    half the two-sided p, or 1 minus that half for an effect against the
    predicted direction. ``None`` (``NA``) where it does not apply.
    """
    n = len(table)
    out: list[bool | None] = [None] * n
    if not n:
        return out
    tt_col = table["test_type"].tolist()
    df1_col = table["df1"].tolist()
    df2_col = table["df2"].tolist()
    tv_col = table["test_value"].tolist()
    rp_col = table["reported_p"].tolist()
    raw_col = table["raw"].tolist()
    pcomp_col = table["p_comp"].tolist()
    for i in range(n):
        test_type = tt_col[i]
        df1 = _num(df1_col[i])
        df2 = _num(df2_col[i])
        tv = abs(_num(tv_col[i]))
        rp = _num(rp_col[i])
        if (
            math.isnan(tv)
            or math.isnan(rp)
            or math.isnan(df2)
            or not (test_type == "t" or (test_type == "F" and df1 == 1))
        ):
            continue
        test_txt, p_txt = _raw_parts(raw_col[i])
        d_t, d_p = _decimals(test_txt), _decimals(p_txt)
        # the statistic's possible values, given its rounding, and the two-sided p
        lo = max(0.0, tv - 0.5 * 10.0**-d_t)
        hi = tv + 0.5 * 10.0**-d_t
        p2 = [_p_of(test_type, 1.0, df2, v) for v in (hi, lo)]
        ranges = [(p2[0] / 2, p2[1] / 2), (1 - p2[1] / 2, 1 - p2[0] / 2)]
        comp_raw = pcomp_col[i]
        comp = (
            None if (comp_raw is None or comp_raw is pd.NA or pd.isna(comp_raw)) else str(comp_raw)
        )
        fits = [_fits_range(comp, rp, d_p, r) for r in ranges]
        out[i] = _r_any(fits)
    return out


def _r_any(values: Iterable[bool | None]) -> bool | None:
    """R ``any()``: ``TRUE`` wins, else ``NA`` if any ``NA``, else ``FALSE``."""
    na = False
    for v in values:
        if v is None:
            na = True
        elif v:
            return True
    return None if na else False
