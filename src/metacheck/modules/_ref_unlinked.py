"""Unlinked citation and reference matching helpers (port of ``R/mod-ref_consistency.R``).

Before ``ref_consistency()`` reports a citation or reference without a link,
these helpers search for its other half by authors and year or by number
(metacheck #716, point 12), and exclude non-citation spans (dates, personal
communications, undated stubs).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Any

import pandas as pd

from metacheck._r.regex import compile_r
from metacheck._values import is_missing

_MONTHS = (
    r"Jan(?:uary|\.)?|Feb(?:ruary|\.)?|Mar(?:ch|\.)?|Apr(?:il|\.)?|May|"
    r"June?|July?|Aug(?:ust|\.)?|Sept?(?:ember|\.)?|Oct(?:ober|\.)?|"
    r"Nov(?:ember|\.)?|Dec(?:ember|\.)?"
)
_REF_UNDATED = (
    r"(?i:\bn\.\s?d\b|\bno date\b|\bundated\b|\bin press\b|\bforthcoming\b|"
    r"\bsubmitted\b|\bsubm\.|\bin prep|\b(?:under|in) review\b|\baccepted\b|\bunpublished\b)"
)
_REF_UNDATED_RX = compile_r(_REF_UNDATED, perl=True)
_IS_NUM_RX = compile_r(r"^[\[(]?\s*[0-9]{1,3}(?:[\s,;-]+[0-9]{1,3})*[\s,;-]*[\])]?$", perl=True)
_ONE_NUM_RX = compile_r(r"^[\[(]?[0-9]{1,3}[\])]?$", perl=True)
_DATE_CITE_RX = compile_r(
    rf"^\W*(?:to )?(?:(?:{_MONTHS}) [0-9]{{1,2}}|[0-9]{{1,2}} (?:{_MONTHS})),?\s?[0-9]{{4}}(?![0-9])",
    perl=True,
)
_YEAR_RX = compile_r(
    r"(?<![0-9])(?<![0-9]\.)(?<![0-9]-[0-9]{1,2}-)(?:1[5-9]|20)[0-9]{2}(?![0-9]|/[0-9]|-[0-9]{1,2}-)",
    perl=True,
)
_REF_COL_RX = compile_r(
    r"^\W*(?:refs?|references?|citations?|sources?)\b", ignore_case=True, perl=True
)
_NUM_EXTRACT_RX = compile_r(r"\[[^][]*\]|\b(?:[A-Z][a-z]+|al\.?) \([^()]*\)", perl=True)

_DASH_TO_HYPHEN = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
    }
)


def _ref_plain(val: Any) -> str:
    """Port of ``.ref_plain()``: strip Latin accents and normalise dashes."""
    if is_missing(val):
        return ""
    s = str(val).translate(_DASH_TO_HYPHEN)
    # Latin-ASCII approximate folding matching stringi::stri_trans_general("Latin-ASCII")
    nfd = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in nfd if not unicodedata.combining(ch))


def _ref_authors(who: str) -> list[str | None]:
    """Port of ``.ref_authors()``."""
    if (
        compile_r(r"^[^,;&]+,\s*[A-Z][\w.'-]*(?:\s+[\w.'-]+)*$", perl=True).search(who)
        and re.search(r",.*[a-z]", who)
        and not compile_r(r"(?:^[A-Z]|\s[A-Z]{1,3})\b.*,|\band\b", perl=True).search(who)
    ):
        return [compile_r(r"^(.+?),\s*(.+)$", perl=True).sub(r"\2 \1", who)]
    surnames = ";" in who
    if surnames:
        parts = [compile_r(r"^([,\s]*[^,]*).*$", perl=True).sub(r"\1", p) for p in who.split(";")]
    else:
        cleaned = re.sub(r"\([^()]*\)", " ", who)
        parts = compile_r(r",|&|\band\b|\bet al\b", perl=True).split(cleaned)
    parts = [re.sub(r"^[,\s]+", "", p).strip() for p in parts]
    parts = [p for i, p in enumerate(parts) if p or i == 0]
    together = [re.fullmatch(r"[A-Z]{2,3}", p) is not None for p in parts]
    initials = [
        (not surnames)
        and (tog or compile_r(r"^(?:[A-Z][. -]+)*[A-Z]\.?$", perl=True).search(p) is not None)
        for p, tog in zip(parts, together, strict=True)
    ]
    for i, tog in enumerate(together):
        if tog:
            initials[i] = initials[i] and i > 0 and not initials[i - 1]
    initials = [
        ini or compile_r(r"^(?:[JS]r|I[Ii]+)\b", perl=True).search(p) is not None
        for p, ini in zip(parts, initials, strict=True)
    ]
    parts = [compile_r(r"^(?:[A-Z]{1,2}\.[- ]*)+", perl=True).sub("", p) for p in parts]
    parts = [
        compile_r(
            r"(?<=[A-Za-z][a-z])\s+[A-Z]{1,3}\b.*$|(?<=[A-Z]{2})\s+[A-Z]{1,2}$", perl=True
        ).sub("", p)
        for p in parts
    ]
    is_name = [re.search(r"[A-Za-z]{2}", p) is not None for p in parts]
    if not is_name or not is_name[0]:
        return []
    out: list[str | None] = [
        p for p, ok, ini in zip(parts, is_name, initials, strict=True) if ok and not ini
    ]
    if re.search(r"\bet al\b", who):
        out.append(None)
    return out


def _ref_name_pattern(first: str | None, who: str) -> str:
    """Port of ``.ref_name_pattern()`` for a single reference."""
    if not first:
        return ""
    last = re.sub(r"^.*\s", "", first)
    names = [first]
    if not re.fullmatch(r"[A-Z]{0,2}", last) and last not in names:
        names.append(last)
    whole: list[str] = []
    if not re.search(r"(?:^|\s)[A-Z](?:\s|$)", first):
        whole.append(first)
    if not re.search(r"\b[A-Z]{1,3}\b", who):
        whole.append(who)
    short_cand = [re.sub(r"[^A-Z]", "", w) for w in whole] + [re.sub(r"\s.*$", "", first)]
    short = list(dict.fromkeys(s for s in short_cand if re.fullmatch(r"[A-Z]{3,12}", s)))
    if not names and not short:
        return ""
    esc_list: list[str] = []
    for nm in names:
        esc = re.sub(r"([][\\^$.|?*+(){}])", r"\\\1", nm)
        esc = re.sub(r"[\s-]+", r"[\\s-]+", esc)
        if nm and nm[0].isupper():
            esc_list.append(f"{esc[0]}(?i:{esc[1:]})")
        else:
            esc_list.append(f"(?i:{esc})")
    alts = "|".join([*esc_list, *short])
    return (
        r"(?<![A-Za-z])(?<![a-z.] & )(?<![a-z.], & )(?<![a-z.] and )(?<![a-z.], and )"
        rf"(?:{alts})(?![A-Za-z])\)?"
    )


def _ref_citation_pattern(name: str, year: str | None, letter: str | None) -> str:
    """Port of ``.ref_citation_pattern()`` for a single reference."""
    if not name:
        return ""
    between = (
        r"(?:[\s,.&:]|'s?(?:\s[a-z]+){0,3}(?=\s*\()|'s?|\b[A-Z][A-Za-z'-]*|"
        r"\b(?:and|et|al|colleagues|others|co-?workers|manuscript|of|for|the|de|den|der|di|da|dos|van|von|zu|y|und)\b|"
        rf"\((?![^0-9()]*{_REF_UNDATED})[^0-9()]*\)|\[[^0-9\[\]]*\])*+\(?\s*"
        r"(?:[0-9]{4}(?:[\s,;&/]|and\b|[a-z]\b)*+)*"
    )
    end = r"(?![A-Za-z0-9])"
    before = (
        ""
        if year is None
        else (
            rf"|\b[Ii]n {year},?\s+{name}"
            r"(?:\s+(?:et al|(?:and|&) (?:colleagues|[A-Z][A-Za-z'-]+)))?+"
            r"(?![\s.,]*\(?[12][0-9]{3})"
        )
    )
    if year is None:
        y = _REF_UNDATED
    elif letter is None:
        y = rf"{year}[a-z]?{end}"
    else:
        y = rf"{year}(?:(?:[a-z],\s*)*{re.escape(letter)})?{end}"
    return f"{name}{between}{y}{before}"


def _ref_same_authors(others: str, authors: list[str | None]) -> bool:
    """Port of ``.ref_same_authors()``."""
    et_al = re.search(r"\bal\b", others) is not None
    and_others = re.search(r"\b(?:colleagues|others|co-?workers)\b", others) is not None
    if any(a is None for a in authors):
        return et_al or and_others
    auth_parts = [re.split(r"[^a-z']+", (a or "").lower()) for a in authors]
    cited = [
        m.lower()
        for m in compile_r(r"(?<![A-Za-z'])[A-Z][A-Za-z']*[a-z][A-Za-z']*", perl=True).findall(
            others
        )
    ]
    at: list[int | None] = []
    for c in cited:
        found: int | None = None
        for idx, parts in enumerate(auth_parts[1:], start=1):
            if c in parts:
                found = idx
                break
        at.append(found)
    first_prefix = set(auth_parts[0][:-1]) if auth_parts and len(auth_parts[0]) > 1 else set()
    at = [x for x, c in zip(at, cited, strict=True) if not (x is None and c in first_prefix)]
    if any(x is None for x in at):
        return False
    nums = [int(x) for x in at if x is not None]
    if nums != sorted(nums):
        return False
    uniq = list(dict.fromkeys(nums))
    n = len(uniq)
    if uniq != list(range(1, n + 1)):
        return False
    if et_al:
        return len(authors) > 2
    if and_others:
        return len(authors) > 1
    return len(authors) == n + 1


def _ref_cited_until(
    pattern_rx: Any, name_rx: Any, authors: list[str | None], texts: Sequence[str]
) -> list[list[int]]:
    """Port of ``.ref_cited_until()`` (returns 1-based end positions matching R)."""
    date_rx = compile_r(rf"^(?:{_MONTHS})\s+[0-9]", perl=True)
    printed_rx = compile_r(r"(?<![A-Za-z'])[A-Z]{1,2}(?![A-Za-z'])", perl=True)
    double_rx = compile_r(r"[A-Z][A-Za-z']*['-]$", perl=True)
    strip_rx = compile_r(r"^[Ii]n |\([^0-9()]*\)|\[[^\]]*\]|'s\b|'(?![A-Za-z])", perl=True)
    out: list[list[int]] = []
    for s in texts:
        ends: list[int] = []
        for m in pattern_rx.finditer(s):
            cite = m.group(0)
            others = strip_rx.sub(" ", name_rx.sub("", cite, count=1))
            whole = bool(re.match(r"^[A-Z]{3,}\b", cite)) and not bool(
                re.search(r"[a-z]{2}", others)
            )
            same = whole or _ref_same_authors(others, authors)
            printed = printed_rx.search(others) is not None
            before = s[: m.start()]
            is_date = date_rx.search(cite) is not None and not bool(re.search(r"[(;]\s*$", before))
            is_double = double_rx.search(before) is not None
            if same and not printed and not is_date and not is_double:
                ends.append(m.end())  # 1-based inclusive end == 0-based exclusive end
        out.append(ends)
    return out


def _ref_is_number(x: str) -> bool:
    return _IS_NUM_RX.search(x) is not None


def _ref_numbers(xs: Sequence[str], n: int | None = None) -> set[int]:
    """Port of ``.ref_numbers()``."""
    out: set[int] = set()
    for raw in xs:
        s = re.sub(r"\s*-[-\s]*", "-", re.sub(r"[\[\]()]", " ", raw)).strip()
        if not s:
            continue
        chunks = [c for c in re.split(r"[,;\s]+", s) if c]
        parts = [[p for p in c.split("-") if p] for c in chunks]
        flat = [p for sub in parts for p in sub]
        if n is not None and any(p.startswith("0") or int(p) > n for p in flat):
            continue
        for sub in parts:
            if not sub:
                continue
            nums = [int(p) for p in sub]
            if nums == sorted(nums):
                out.update(range(nums[0], nums[-1] + 1))
            elif len(nums) == 2:
                out.update(nums)
    return out


def _ref_cited_numbers(
    contents: Sequence[str],
    texts: Sequence[str],
    cells: list[tuple[str, str]],
    n: int,
) -> set[int]:
    """Port of ``.ref_cited_numbers()``."""
    one = r"[0-9]{1,3}"
    more = rf"{one}(?:\s?[,;-]\s?{one})+"
    joined = "\n".join(texts)
    cell_texts = [t for t, _ in cells]

    def _find(form: str, items: Sequence[str]) -> list[str]:
        rx = compile_r(form, perl=True)
        res: list[str] = []
        for item in items:
            res.extend(m.group(0) for m in rx.finditer(item))
        return res

    square = (
        (sum("[" in c or "]" in c for c in contents) / len(contents) > 0.5) if contents else False
    )
    paren = (
        (sum("(" in c or ")" in c for c in contents) / len(contents) > 0.5) if contents else False
    )
    if square or paren:
        b0, b1 = (r"\[\s*", r"\s*\]") if square else (r"(?<![A-Za-z])\(\s*", r"\s*\)")
        behind = (
            r"(?<=\b19[0-9]{2} |\b20[0-9]{2} "
            + (
                r"|[A-Za-z]-[0-9] |[A-Za-z]-[0-9]{2} |[A-Za-z][0-9] |[A-Za-z][0-9]{2} "
                if square
                else ""
            )
            + ")"
        )
        b0 = r"(?<!\b[Ee]q\.|\b[Ee]q\. |\b[Ee]qs\. |\b[Ee]quation |\b[Ee]quations )" + b0
        form = (
            rf"(?:(?<![0-9%=:])(?<![0-9%=:] )|{behind})(?:{b0}{one}{b1}|"
            rf"(?<!CI )(?<!IQR )(?i)(?<!range )(?<!age )(?<!aged )(?<!years )(?<!scale )(?-i){b0}{more}{b1})"
        )
        found = _find(form, [joined, *cell_texts])
        if square:
            found.extend(_find(rf"(?<!=)(?<!= ){b0}{one}{b1}", [joined]))
    else:
        end = r"(?![0-9A-Za-z%]|[.,][0-9])"
        form = (
            r"(?<=[a-z]{3}|[a-z][.,)])(?<!\blog)(?<!able)(?<![Ff]igure)(?<!\b[Ff]ig\.)"
            r"(?<!\b[Nn]o\.)(?<!\b[Ee]q\.)(?<!\bp\.|\bpp\.)"
            rf"(?:{more}|{one}){end}"
        )
        start = rf"(?m)^{more}(?=$|\s+[A-Z(])"
        found = [*contents, *_find(form, [joined, *cell_texts]), *_find(start, [joined])]

    in_col = [t for t, h in cells if _REF_COL_RX.search(h) and _ref_is_number(t)]
    return _ref_numbers([*found, *in_col], n)


def _ref_table_cells(paper: Any) -> list[tuple[str, str]]:
    """Port of ``.ref_table_cells()`` (with HTML table fallback)."""
    from metacheck.papers.tables import paper_table
    from metacheck.statout.match_table import _table_effective_contents

    tb = paper_table(paper, "table")
    if not len(tb):
        return []
    out: list[tuple[str, str]] = []
    for i in range(len(tb)):
        eff = _table_effective_contents(tb, i)
        if eff is None:
            continue
        ct, _ = eff
        hdr = [_ref_plain(c) for c in ct[0]]
        for row in ct[1:]:
            for ci, cell in enumerate(row):
                h = hdr[ci] if ci < len(hdr) else ""
                out.append((_ref_plain(cell), h))
    return out


def _ref_places(
    contents: Sequence[str], sentences: Sequence[str], text_ids: Sequence[Any]
) -> list[int | None]:
    """Port of ``.ref_places()`` (1-based start positions matching R)."""
    at: list[int | None] = [None] * len(contents)
    by_tid: dict[Any, list[int]] = {}
    for i, (c, tid) in enumerate(zip(contents, text_ids, strict=True)):
        if c:
            by_tid.setdefault(tid, []).append(i)
    for idxs in by_tid.values():
        start_from = 0
        for i in idxs:
            s = sentences[i]
            pos = s.find(contents[i], start_from)
            if pos < 0:
                pos = s.find(contents[i])
            if pos < 0:
                continue
            at[i] = pos + 1  # 1-based
            start_from = pos + len(contents[i])
    return at


def ref_unlinked(
    paper: Any,
    rows: pd.DataFrame,
    missing: Sequence[bool],
    xrefs: pd.DataFrame,
) -> list[str]:
    """Port of ``R/mod-ref_consistency.R::.ref_unlinked()``."""
    from metacheck.papers.tables import paper_table, ref_table
    from metacheck.stats.core import _non_ref_text_rows

    n_rows = len(rows)
    out = ["report"] * n_rows
    if n_rows == 0:
        return out

    bib = paper_table(paper, "bib")
    if not len(bib):
        bib = pd.DataFrame({"bib_id": pd.Series([], dtype="Int64")})

    def _bcol(name: str) -> list[str]:
        if name not in bib.columns:
            return [""] * len(bib)
        return ["" if is_missing(v) else str(v) for v in bib[name].tolist()]

    who_a = [_ref_plain(v) for v in _bcol("authors")]
    who_e = [_ref_plain(v) for v in _bcol("editors")]
    who = [a if a.strip() else e for a, e in zip(who_a, who_e, strict=True)]
    authors = [_ref_authors(w) for w in who]
    first = [a[0] if a else None for a in authors]
    years_bib = [
        (m.group(0) if (m := re.search(r"[12][0-9]{3}", y)) else None) for y in _bcol("year")
    ]
    refs = ref_table(paper)
    ref_map = {
        bid: _ref_plain(txt)
        for bid, txt in zip(refs["bib_id"].tolist(), refs["text"].tolist(), strict=True)
    }
    bib_ids = bib["bib_id"].tolist()
    letters_raw = [v if v else None for v in _bcol("year_suffix")]
    letters: list[str | None] = []
    for bid, yr, let in zip(bib_ids, years_bib, letters_raw, strict=True):
        if let is None and yr is not None:
            m = re.search(rf"\b{yr}([a-z])\b", ref_map.get(bid, ""))
            letters.append(m.group(1) if m else None)
        else:
            letters.append(let)

    name_pats = [_ref_name_pattern(f, w) for f, w in zip(first, who, strict=True)]
    cite_pats = [
        _ref_citation_pattern(nm, yr, let)
        for nm, yr, let in zip(name_pats, years_bib, letters, strict=True)
    ]
    name_rxs = [compile_r(p, perl=True) if p else None for p in name_pats]
    cite_rxs = [compile_r(p, perl=True) if p else None for p in cite_pats]

    contents = [_ref_plain(v).strip() for v in xrefs["contents"].tolist()]
    is_num = [_ref_is_number(c) for c in contents]
    bib_id_set = set(bib_ids)
    xref_bids = xrefs["bib_id"].tolist()
    linked = [b in bib_id_set for b in xref_bids]
    by_number = bool(contents) and (sum(is_num) / len(contents) > 0.5)

    tx_all = paper_table(paper, "text")
    tx_map = (
        {
            tid: _ref_plain(txt)
            for tid, txt in zip(tx_all["text_id"].tolist(), tx_all["text"].tolist(), strict=True)
        }
        if len(tx_all) and {"text_id", "text"} <= set(tx_all.columns)
        else {}
    )
    xref_tids = xrefs["text_id"].tolist()
    sentences = [tx_map.get(tid, "") for tid in xref_tids]
    from_pos = _ref_places(contents, sentences, xref_tids)
    placed = [p is not None for p in from_pos]
    for xi in range(len(contents)):
        if not placed[xi]:
            sentences[xi] = contents[xi]
            from_pos[xi] = 1
    to_pos = [(from_pos[xi] or 1) + len(contents[xi]) - 1 for xi in range(len(contents))]

    # Numbered bibliography numbering
    numbers_bib: list[float] = []
    if by_number:
        one_idx = [
            xi for xi in range(len(contents)) if linked[xi] and _ONE_NUM_RX.search(contents[xi])
        ]
        one_bids: list[float] = []
        one_shifts: list[float] = []
        for xi in one_idx:
            try:
                bid_num = float(xref_bids[xi])
                c_num = float(re.sub(r"[^0-9]", "", contents[xi]))
                one_bids.append(bid_num)
                one_shifts.append(bid_num - c_num)
            except (TypeError, ValueError):
                continue
        for bid in bib_ids:
            try:
                bf = float(bid)
            except (TypeError, ValueError):
                numbers_bib.append(float("nan"))
                continue
            if not one_bids:
                numbers_bib.append(bf)
            else:
                nearest = min(range(len(one_bids)), key=lambda k: abs(one_bids[k] - bf))
                numbers_bib.append(bf - one_shifts[nearest])

    # ---- citations (missing from bib) ----
    row_xrefs = rows["xref"].tolist()
    row_bids = rows["bib_id"].tolist()
    years_open: dict[int, list[str | None]] = {}
    for i in range(n_rows):
        if not missing[i]:
            continue
        xi = int(row_xrefs[i]) - 1  # 1-based row index into xrefs
        cite = contents[xi]
        if by_number:
            if is_num[xi]:
                cand = [cite]
            else:
                cand = [re.sub(r"^[^[(]*", "", m.group(0)) for m in _NUM_EXTRACT_RX.finditer(cite)]
            nums = _ref_numbers([c for c in cand if _ref_is_number(c)])
            if nums:
                if all(float(num) in numbers_bib for num in nums):
                    out[i] = "found"
                continue
        is_date = _DATE_CITE_RX.search(cite) is not None
        ys: list[str | None] = list(dict.fromkeys(m.group(0) for m in _YEAR_RX.finditer(cite)))
        if (
            is_date
            or re.search(r"personal communication", cite, re.IGNORECASE)
            or (not ys and _REF_UNDATED_RX.search(cite) is None)
        ):
            out[i] = "not a citation"
        else:
            years_open[i] = ys if ys else [None]  # [None] = undated ("in press", "n.d.")

    if years_open:
        all_open_years = {y for ys in years_open.values() for y in ys}
        for j in range(len(bib_ids)):
            crx = cite_rxs[j]
            nrx = name_rxs[j]
            yr_j = years_bib[j]
            if crx is None or nrx is None or yr_j not in all_open_years:
                continue
            cand_i = [i for i, ys in years_open.items() if yr_j in ys]
            matched_i = [i for i in cand_i if crx.search(sentences[int(row_xrefs[i]) - 1])]
            if not matched_i:
                continue
            ends_list = _ref_cited_until(
                crx, nrx, authors[j], [sentences[int(row_xrefs[i]) - 1] for i in matched_i]
            )
            for i, ends in zip(matched_i, ends_list, strict=True):
                xi = int(row_xrefs[i]) - 1
                f_p = from_pos[xi] or 1
                t_p = to_pos[xi]
                if any(f_p <= e <= t_p for e in ends):
                    years_open[i] = [y for y in years_open[i] if y != yr_j]

        for i, ys in years_open.items():
            if len(ys) == 0:
                out[i] = "found"
            elif ys == [None]:
                xi = int(row_xrefs[i]) - 1
                says = _REF_UNDATED_RX.sub("", contents[xi])
                if not re.search(r"[A-Z][a-z]", says):
                    out[i] = "not a citation"

    if all(missing):
        return out

    # ---- references (extra: uncited in text) ----
    tx = _non_ref_text_rows(paper)
    bib_tids = (
        {t for t in bib["text_id"].tolist() if not is_missing(t)}
        if "text_id" in bib.columns
        else set()
    )
    if isinstance(tx, pd.DataFrame) and len(tx) and "text_id" in tx.columns and bib_tids:
        tx = tx.loc[~tx["text_id"].isin(bib_tids)].reset_index(drop=True)
    texts = (
        [_ref_plain(t) for t in tx["text"].tolist()]
        if isinstance(tx, pd.DataFrame) and len(tx) and "text" in tx.columns
        else []
    )
    tx_tids = (
        tx["text_id"].tolist()
        if isinstance(tx, pd.DataFrame) and len(tx) and "text_id" in tx.columns
        else []
    )
    cells = _ref_table_cells(paper)
    cited_nums: set[int] = set()
    if by_number and numbers_bib:
        max_n = (
            int(max(v for v in numbers_bib if v == v)) if any(v == v for v in numbers_bib) else 0
        )
        cited_nums = _ref_cited_numbers(
            [c for c, flag in zip(contents, is_num, strict=True) if flag], texts, cells, max_n
        )
    all_texts = [*texts, *(t for t, _ in cells)]
    bib_pos = {str(bid): j for j, bid in enumerate(bib_ids) if not is_missing(bid)}

    for i in range(n_rows):
        if missing[i]:
            continue
        at = bib_pos.get(str(row_bids[i])) if not is_missing(row_bids[i]) else None
        if at is None:
            continue
        j = at
        if by_number and j < len(numbers_bib) and numbers_bib[j] >= 1:
            if int(numbers_bib[j]) in cited_nums:
                out[i] = "found"
            continue
        if not name_pats[j]:
            out[i] = "unread"
            continue
        crx = cite_rxs[j]
        nrx = name_rxs[j]
        if crx is not None and nrx is not None:
            for k, txt_k in enumerate(all_texts):
                if not crx.search(txt_k):
                    continue
                ends = _ref_cited_until(crx, nrx, authors[j], [txt_k])[0]
                if ends and k < len(tx_tids):
                    tid_k = tx_tids[k]
                    for xi in range(len(contents)):
                        if not (linked[xi] and placed[xi] and xref_tids[xi] == tid_k):
                            continue
                        if xref_bids[xi] == row_bids[i]:
                            continue
                        other = bib_pos.get(xref_bids[xi])
                        if other is None or cite_rxs[other] is None or name_rxs[other] is None:
                            continue
                        f_p = from_pos[xi] or 1
                        t_p = to_pos[xi]
                        if not any(f_p <= e <= t_p for e in ends):
                            continue
                        theirs = _ref_cited_until(
                            cite_rxs[other], name_rxs[other], authors[other], [txt_k]
                        )[0]
                        claimed = {e for e in theirs if f_p <= e <= t_p}
                        ends = [e for e in ends if e not in claimed]
                if ends:
                    out[i] = "found"
                    break
        if out[i] != "found" and years_bib[j] is None:
            out[i] = "unread"

    return out
