"""COI Check (port of ``inst/modules/coi_check.R``).

References (roxygen ``@references`` of the R module):

Serghiou, S., Contopoulos-Ioannidis, D. G., Boyack, K. W., Riedel, N., Wallach, J. D., &
Ioannidis, J. P. (2021). Assessment of transparency indicators across the biomedical
literature: How open is open?. PLoS biology, 19(3), e3001107. doi: 10.1371/journal.pbio.3001107

Serghiou S (2025). _rtransparent: Identifies indicators of transparency_. R package version
0.2.5, commit d0d5dfe4b6c4e519d54e341436d4263fb05d84be, <https://github.com/serghiou/rtransparent>.

The module relies on base R's ``agrep()`` / ``agrepl()`` (TRE approximate matching of a
*literal* pattern, ``max.distance = 0.1``); :class:`_Agrep` reproduces it exactly.
"""

from __future__ import annotations

import bisect
import functools
import itertools
import math
import re
from collections.abc import Callable, Sequence
from typing import Any, cast

import pandas as pd

from metacheck._r.base import paste, trimws
from metacheck._r.regex import grepl, gsub, regexec, regextract_all, strsplit
from metacheck._values import is_missing
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty
from metacheck.modules._paper_type import notice_with_bibr
from metacheck.papers.tables import paper_table
from metacheck.report import scroll_table
from metacheck.text import text_search

__all__ = ["agrep", "agrepl", "coi_check", "rtransparent_coi"]

# ---------------------------------------------------------------------------
# agrep(): TRE approximate matching of a literal pattern
# ---------------------------------------------------------------------------

# Only ASCII letters are case-folded: with ignore.case = TRUE, TRE compiles each
# (ASCII) pattern letter to its lower/upper case pair and compares text
# characters exactly, so lowering just A-Z of the text and the pattern turns a
# case-insensitive match into an exact one without changing string lengths.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


class _Agrep:
    """R ``agrepl(pattern, x, ignore.case = ignore_case)`` with the defaults.

    R's defaults are ``max.distance = 0.1`` and ``fixed = TRUE``: the pattern
    is a literal string (regex metacharacters match themselves) and a string
    matches when some substring of it is within Levenshtein distance
    ``ceiling(0.1 * nchar(pattern))`` (unit insertion/deletion/substitution
    costs) of the pattern.

    Matching is exact: the pattern is split into ``k + 1`` pieces, one of which
    must occur verbatim in any approximate match (pigeonhole), and the edit
    distance is then computed only in the windows around those occurrences,
    with Myers' bit-parallel algorithm. An exact occurrence at text position
    ``pos`` of the piece at pattern offset ``o`` places the whole match inside
    ``[pos - o - k, pos - o + m + k)``: at most ``k`` net insertions/deletions
    happen before or after the piece.
    """

    __slots__ = ("high", "icase", "k", "m", "mask", "pattern", "peq", "pieces")

    def __init__(self, pattern: str, ignore_case: bool = False) -> None:
        self.icase = ignore_case
        self.pattern = pattern.translate(_ASCII_LOWER) if ignore_case else pattern
        self.m = len(pattern)
        # R: .amatch_bounds(0.1) -> ceil(0.1 * patlen * max_cost) in amatch_regaparams()
        self.k = math.ceil(0.1 * self.m)
        n = self.k + 1
        size, extra = divmod(self.m, n)
        # piece -> its offsets in the pattern (a piece string may occur twice)
        pieces: dict[str, tuple[int, ...]] = {}
        start = 0
        for i in range(n):
            ln = size + (1 if i < extra else 0)
            if ln:
                piece = self.pattern[start : start + ln]
                pieces[piece] = (*pieces.get(piece, ()), start)
            start += ln
        self.pieces = pieces
        # bit masks for Myers' algorithm: bit i set where pattern[i] == char
        peq: dict[str, int] = {}
        for i, c in enumerate(self.pattern):
            peq[c] = peq.get(c, 0) | (1 << i)
        self.peq = peq
        self.mask = (1 << self.m) - 1
        self.high = 1 << (self.m - 1)

    def prepare(self, s: str) -> str:
        return _ascii_lower(s) if self.icase else s

    def _within(self, t: str) -> bool:
        """Whether some substring of *t* is within distance k of the pattern.

        Myers' bit-parallel approximate string matching (Hyyrö's formulation):
        ``score`` is the edit distance between the pattern and the best
        substring of *t* ending at the current character.
        """
        peq, k, mask, high = self.peq, self.k, self.mask, self.high
        pv, mv, score = mask, 0, self.m
        for c in t:
            eq = peq.get(c, 0)
            xv = eq | mv
            xh = (((eq & pv) + pv) ^ pv) | eq
            ph = mv | (~(xh | pv) & mask)
            mh = pv & xh
            if ph & high:
                score += 1
            elif mh & high:
                score -= 1
            ph = (ph << 1) & mask
            mh = (mh << 1) & mask
            pv = mh | (~(xv | ph) & mask)
            mv = ph & xv
            if score <= k:
                return True
        return False

    def match(self, s: str) -> bool:
        """``agrepl()`` for one non-missing, already :meth:`prepare`-d string."""
        if self.m <= self.k:  # a 1-character pattern: every string is within k = 1 edit
            return True
        # a match contains an exact occurrence of a piece; see the class docstring
        lead, trail = self.k, self.m + self.k
        windows: list[tuple[int, int]] = []
        for piece, offsets in self.pieces.items():
            pos = s.find(piece)
            while pos != -1:
                windows.extend((max(0, pos - o - lead), pos - o + trail) for o in offsets)
                pos = s.find(piece, pos + 1)
        if not windows:
            return False
        windows.sort()
        merged: list[list[int]] = []
        for lo, hi in windows:
            if merged and lo <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        return any(self._within(s[lo:hi]) for lo, hi in merged)

    def which(self, xs: Sequence[str | None]) -> list[int]:
        """0-based indices of the matches among already :meth:`prepare`-d strings (``None`` = NA).

        The pigeonhole prefilter runs once over the concatenated strings (C-speed
        ``str.find``), so only the few elements containing a piece are checked with
        :meth:`match`. Pieces never contain the ``"\\x00"`` separator, so a piece
        occurrence always lies inside a single element.
        """
        if self.m <= self.k:  # every non-NA string is within k edits (R: agrepl("a", "") is TRUE)
            return [i for i, s in enumerate(xs) if s is not None]
        if not xs:
            return []
        texts = ["" if s is None else s for s in xs]
        big = "\x00".join(texts)
        starts = list(itertools.accumulate((len(t) + 1 for t in texts[:-1]), initial=0))
        ends = [*starts[1:], len(big) + 1]
        candidates: set[int] = set()
        for piece in self.pieces:
            pos = big.find(piece)
            while pos != -1:
                i = bisect.bisect_right(starts, pos) - 1
                candidates.add(i)
                pos = big.find(piece, ends[i])  # one hit makes the element a candidate
        return sorted(i for i in candidates if xs[i] is not None and self.match(texts[i]))

    def __call__(self, x: Sequence[Any]) -> list[bool]:
        """``agrepl()`` over a vector; ``NA`` never matches."""
        hits = set(self.which([None if is_missing(v) else self.prepare(str(v)) for v in x]))
        return [i in hits for i in range(len(x))]


def _ascii_lower(s: str) -> str:
    """Lower-case A-Z only (keeps the length, unlike :meth:`str.lower` on some letters)."""
    return s.lower() if s.isascii() else s.translate(_ASCII_LOWER)


def agrep(pattern: str, x: Sequence[Any], ignore_case: bool = False) -> list[int]:
    """R ``agrep(pattern, x, ignore.case = ignore_case)``: the 1-based indices of matches."""
    hits = _matcher(pattern, ignore_case)(x)
    return [i + 1 for i, h in enumerate(hits) if h]


def agrepl(pattern: str, x: Any, ignore_case: bool = False) -> Any:
    """R ``agrepl(pattern, x, ignore.case = ignore_case)`` (a scalar for a scalar)."""
    rx = _matcher(pattern, ignore_case)
    if isinstance(x, str):
        return rx.match(rx.prepare(x))
    if is_missing(x):
        return False
    return rx(list(x))


@functools.cache
def _matcher(pattern: str, ignore_case: bool) -> _Agrep:
    return _Agrep(pattern, ignore_case)


# ---------------------------------------------------------------------------
# rtransparent_coi()
# ---------------------------------------------------------------------------

_COI_INTEREST_WORDS = (
    r"conflict|competing|interest|financial|funding|funded|honorari|consult|shares|stock|"
    r"\bemploy(?:ees?|ers?|ment|ed (?:by|at))\b|\bfees?\b|\bgrants?\b(?! numbers?\b)|royalt|patent|"
    r"inventor|speaker|\badvis[eo]r|(?<!review )\bboard\b|\b(?:owns|owner|founder|paid)\b|payment"
)
_COI_NOTHING_TO_DISCLOSE = (
    r"\bno (?:\w+ ){0,3}disclosures?\b|\b(?:nothing|none) to (?:disclose|declare|report)\b"
)
_COI_DISCLOSURE_TITLE = (
    r"^\W*(?:authors?\W{0,2}s?\s+)?disclosures?(?:\s+statements?)?"
    r"\s*(?:[:.]|$|(?-i:\b(?:The|All|Both|None|No|Dr|Prof)\b))"
)
_COI_DISCLOSURE_NONE = rf"{_COI_NOTHING_TO_DISCLOSE}|\b(?:none|nothing|nil)\W*(?:[.;]|$)"

_REPORT_WORDS = (
    "disclosed|reported|mentioned|declared|communicated|revealed|divulged|aired|voiced|expressed"
)
_PRECEDING = (
    r"^.*?(Disclosure.*conflict.*$)|^.*?(Disclosure.*compet.*$)|^.*?(Declaration of Conflict.*$)"
    r"|^.*?(Declaration of Interest.*$)|^.*?(Potential conflict.{0,1} of interest.*$)"
    r"|^.*?(Conflict.*$)|^.*?(Competing.*$)"
)
_NONE_STOP = (
    r"(^.+None\.).*$|(^.+None disclosed\.).*$|(^.+None reported\.).*$|(^.+None declared\.).*$"
    r"|(^.+None mentioned\.).*$|(^.+None aired\.).*$|(^.+None communicated\.).*$"
    # the "No." of a number is no end ("patent No. 123", "Application No. US10123456")
    r"|(^.+None revealed\.).*$|(^.+Nothing to declare\.).*$|(^.+No\.)(?!\s*[A-Z/]{0,8}\d).*$"
    r"|(^.+Nil\.).*$"
)
_AUTHORS_NO = "|".join(
    [
        r"^.*(The author.+no.*competing.+interest.*$)",
        r"^.*(The author.+no.*conflict.+interest.*$)",
        r"^.*(None of the author.+no.*competing.+interest.*$)",
        r"^.*(None of the author.+no.*conflict.+interest.*$)",
    ]
)
# R's `vals` (val1 ... val7) cut the text after the COI sentence. Their greedy
# `^.*` and `.+` get that result in R only through TRE's rules for mixing
# greedy and minimal repetitions; the lazy quantifiers here state that intent
# for any engine (the same results on the realistic COI statements).
_AUTHORS_LAST = "|".join(
    [
        r"(^.*?The author.+?no.*?competing.+?interest.*?\.) [A-Z].*$",
        r"(^.*?The author.+?no.*?conflict.+?interest.*?\.) [A-Z].*$",
        r"(^.*?All authors.+?no.*?conflict.+?interest.*?\.) [A-Z].*$",
        r"(^.*?Both authors.+?no.*?conflict.+?interest.*?\.) [A-Z].*$",
        r"(^.*?No conflicts of interest.{0,12}?\.) [A-Z].*$",
        r"(^.*?No conflicting.{0,12} interest.{0,12}?\.) [A-Z].*$",
        r"(^.*?No competing.{0,12} interest.{0,12}?\.) [A-Z].*$",
    ]
)


def _cut_after_authors(coi_text: str) -> str:
    """``gsub(paste(val1, ..., val7, sep = "|"), "\\1...\\7", coi_text)``."""
    cut: str = gsub(_AUTHORS_LAST, r"\1\2\3\4\5\6\7", coi_text)
    return cut


def _str_count(x: str, pattern: str) -> int:
    """``stringr::str_count(x, pattern)`` (ICU regex; PCRE-compatible here)."""
    return len(regextract_all(pattern, x, perl=True))


def _unique(x: list[int]) -> list[int]:
    return list(dict.fromkeys(x))


def rtransparent_coi(splitted: Sequence[Any]) -> str:
    """Port of ``rtransparent_coi()`` (``inst/modules/coi_check.R``).

    Extract a conflict of interest statement from the sentences of one paper,
    adapted from rtransparent. Returns ``""`` when none is found. Indices are
    1-based, as in R. A short COI heading that is the last sentence is
    returned as it is (metacheck stops there, U97).
    """
    splitted = [None if is_missing(s) else str(s) for s in splitted]
    n = len(splitted)

    def at(i: int) -> str | None:
        """``splitted[i]`` (1-based; out of range is ``NA``)."""
        return splitted[i - 1] if 1 <= i <= n else None

    def sel(idx: Sequence[int]) -> list[str | None]:
        return [at(i) for i in idx]

    # agrep(<pattern>, splitted, ignore.case = T), lower-casing each sentence once
    lowered = [None if s is None else _ascii_lower(s) for s in splitted]

    def agrep_i(pattern: str) -> list[int]:
        return [i + 1 for i in _matcher(pattern, True).which(lowered)]

    is_conflict = agrep_i("conflict of interest")
    is_conflicts = agrep_i("conflicts of interest")
    is_competing = agrep_i("competing interest")
    is_disclosure = agrep_i("disclosure")
    is_finance = agrep_i("competing financial interest")
    is_declare = agrep_i("declaration of interest")
    is_dual = agrep_i("duality of interest")

    # Exclude financial disclosures
    if is_disclosure:
        fin = grepl("financial disclosure", sel(is_disclosure), ignore_case=True)
        is_disclosure = [i for i, f in zip(is_disclosure, fin, strict=True) if not f]

    # Exclude mentions of COI that are not COI
    the_conflicts = _unique(is_conflict + is_conflicts + is_competing)
    if the_conflicts:
        kept: list[int] = []
        for j in the_conflicts:
            s = at(j)
            is_capital = (
                agrepl("Conflict", s)
                or agrepl("CONFLICT", s)
                or agrepl("Compet", s)
                or agrepl("COMPET", s)
            )
            # agrep() uses fixed = TRUE: these "regexes" are literal strings
            is_no = agrepl("no.{0,20}conflict", s, ignore_case=True)
            is_author = agrepl("author", s, ignore_case=True)
            is_punctuation = agrepl("interest.{0,1}[.:;,]", s, ignore_case=True)
            is_report = grepl(_REPORT_WORDS, s, ignore_case=True)
            if is_capital or is_no or is_punctuation or is_report or is_author:
                kept.append(j)
        the_conflicts = kept

    index = sorted(_unique(the_conflicts + is_disclosure + is_finance + is_declare + is_dual))

    # Try to protect from mentions of words in other sections of text
    if len(index) > 1:
        a = grepl("interest.{0,1}:|Disclosure.{0,1}:", sel(index), ignore_case=True)
        first = next((i for i, hit in enumerate(a) if hit), None)
        if first is not None:
            cut = index[first]
            index = [i for i in index if i >= cut]

    # If in point form, sections are missed when they do not include the keywords.
    if (
        len(index) > 1
        and any(b - a > 1 for a, b in itertools.pairwise(index))
        and max(index) - min(index) < 10  # Safeguard
    ):
        index = list(range(min(index), max(index) + 1))

    coi_text: str = paste(sel(index), collapse=" ")

    # Identify text that may have been missed because it was in a new line.
    # A heading that is the last sentence has nothing to add (metacheck stops
    # on `if (nchar(NA) == 0)`), and sentences past the end are not pasted as
    # a literal "NA" (U97).
    if len(index) == 1:
        no_stop_words = gsub(" of ", " ", coi_text, ignore_case=True)
        nxt = at(index[0] + 1)
        if (
            len(strsplit(no_stop_words, " ")) < 4
            and not grepl("no", at(index[0]), ignore_case=True)
            and nxt is not None
        ):
            second = index[0] + 2 if len(nxt) == 0 else index[0] + 1
            index = [index[0], second]
            new_str = at(second)
            if new_str is not None:
                new_str = gsub("^.+(None.*$)", r"\1", new_str)
                if grepl(r"^.*\.$", new_str):  # make sure this is a whole sentence
                    coi_text = paste(coi_text, new_str)
                else:
                    parts = [coi_text, new_str, at(second + 1)]
                    coi_text = " ".join(x for x in parts if x is not None)

    # Exclude other mentions of disclosure that are not disclosures of interest
    if is_disclosure and not the_conflicts:
        is_capital = grepl("Disclos|DISCLOS", coi_text)
        is_no = grepl("None|Nothing|No|Nil", coi_text) or grepl("NONE|NOTHING|NO|NIL", coi_text)
        is_punctuation = grepl("disclosure.{0,1}[.:;,]", coi_text, ignore_case=True)
        is_author = grepl("Author.{0,2} [dD]isclo", coi_text)
        # Port of R mod-coi_check.R is_statement: reject study-topic mentions such as
        # "Disclosure = Depth of self-disclosure..." unless accompanied by a COI title,
        # nothing-to-disclose phrasing, or author + interest words.
        is_statement = (
            bool(is_finance or is_declare or is_dual)
            or bool(grepl(_COI_DISCLOSURE_TITLE, coi_text, ignore_case=True, perl=True))
            or bool(grepl(_COI_DISCLOSURE_NONE, coi_text, ignore_case=True, perl=True))
            or (
                bool(grepl(r"\b(?:authors?|drs?)\b", coi_text, ignore_case=True, perl=True))
                and bool(grepl(_COI_INTEREST_WORDS, coi_text, ignore_case=True, perl=True))
            )
        )
        if not (is_capital or is_no or is_punctuation or is_author) or not is_statement:
            index = []
            coi_text = ""

    # Remove preceding text that is not relevant
    coi_text = gsub(_PRECEDING, r"\1\2\3\4\5\6\7", coi_text)

    # Capture disclosures that do not contain "conflict" but are relevant
    if grepl("disclosure", coi_text, ignore_case=True):
        val = "^.*conflict.*disclosure.*$|^.*compet.*disclosure.*$"
        if not grepl(val, coi_text, ignore_case=True):
            coi_text = gsub(r"^.*?(Disclosure.*$)", r"\1", coi_text)

    # If only None/No/Nothing appear, stop after the fullstop. metacheck's
    # replacement keeps only groups 1-4 of the 11 alternatives, so a match of a
    # later one ("Nil.", "No.", "Nothing to declare.", ...) emptied the text and
    # lost the statement (U95); keep the group that matched.
    m = regexec(_NONE_STOP, coi_text, ignore_case=True)
    if m:
        coi_text = next((g for g in m[1:] if g), "")

    # Correct statements with repeating sentences
    new = strsplit(coi_text, r"\. {0,1}")
    if len(new) > 1 and all(s in new[:i] for i, s in enumerate(new) if i > 0):
        coi_text = new[0] + "."

    # If 'The authors declare no competing financial interests' appears, extract.
    if grepl(_AUTHORS_NO, coi_text):
        new_n = _str_count(coi_text, "[cC]ompeting|[cC]onflict")
        if new_n == 1 and not (is_disclosure or is_declare or is_dual):
            coi_text = gsub(_AUTHORS_NO, r"\1\2\3\4\5\6", coi_text)
        # Do not extract info after the last such sentence, if such info exists.
        if _str_count(coi_text, "author") < 2:
            coi_text = _cut_after_authors(coi_text)

    return str(trimws(coi_text))


# ---------------------------------------------------------------------------
# a section headed as a conflict of interest, and a short statement for the report
# ---------------------------------------------------------------------------

_INTEREST_HEADING = (
    # the ligature "fl" is often read as "f" or lost: "Conficts of Interest"
    r"con(?:fl|f|l)?icts?of(?:competing)?interests?|competinginterests?|"
    r"declarationsof(?:conflicting)?interests?|declarationof(?:conflicting)?interests?|"
    r"dualit(?:y|ies)ofinterests?"
)
_COI_HEADING = re.compile(
    _INTEREST_HEADING + r"|^disclosures?(?:statement)?$|^statementofinterests?$|"
    r"^authors?disclosures?(?:statement)?$|^potentialconflicts$|^relationshipsandactivities$|"
    r"^interessenkonflikte?$"
)
_COI_BARE = re.compile(rf"(?:{_INTEREST_HEADING})(?:statement)?")
_COI_DISCLOSURE = re.compile(r"^disclosures?(?:statement)?$")
# about interests, or that there is nothing to disclose ("The authors report no relevant
# disclosures.", in Neurology and its sister journals; "None."; not "None of the experiments was
# preregistered.") (U287)
_COI_ABOUT_INTERESTS = re.compile(
    r"conflict|competing|interest|financial|funding|funded|honorari|consult|employ|shares|stock|"
    r"\bno (?:\w+ ){0,3}disclosures?\b|\b(?:nothing|none) to (?:disclose|declare|report)\b|"
    r"^\W*(?:none|nil|nothing)(?: (?:declared|disclosed|reported|stated))?\s*(?:$|[.;,(]|for\b|by\b)|"
    r"\bnone of (?:us\b|(?:the |these )?(?:\w+ )?authors?\b)",
    re.IGNORECASE,
)
# more words of such a statement, for a section whose heading does not say what it is
_COI_MORE_INTERESTS = re.compile(
    r"patent|royalt|\bfees?\b|advisory|speaker|inventor", re.IGNORECASE
)
# the words of a heading at the start of a paragraph
_COI_RUN_IN = re.compile(
    r"^\W*(?:declarations? of interests?|(?:declarations? of )?(?:potential )?"
    r"(?:con(?:fl|f|l)?icts? of|competing|conflicting)\s+(?:financial )?interests?)\b",
    re.IGNORECASE,
)


def _flat_heading(h: Any) -> str | None:
    """``gsub("[^a-z]", "", tolower(h))``: a heading as its lower-case ASCII letters only."""
    if is_missing(h):
        return None
    return re.sub(r"[^a-z]", "", str(h).lower())


def _coi_section_rows(
    paper: Any, sec: pd.DataFrame, counts: Callable[[str, str], bool]
) -> pd.DataFrame:
    """The heading and the first paragraph of each section of *sec* that *counts* (called with the
    heading as :func:`_flat_heading` gives it, and the paragraph), one row per paper."""
    none = pd.DataFrame(
        {"paper_id": pd.Series([], dtype="string"), "text": pd.Series([], dtype="string")}
    )
    if len(sec) == 0:
        return none
    tx = paper_table(paper, "text")
    tx_pid = tx["paper_id"].tolist()
    tx_sec = tx["section_id"].tolist()
    tx_text = tx["text"].tolist()
    tx_par = tx["paragraph_id"].tolist() if "paragraph_id" in tx.columns else None
    out: list[tuple[str, str]] = []
    for pid, sid, header in zip(
        sec["paper_id"].tolist(), sec["section_id"].tolist(), sec["header"].tolist(), strict=True
    ):
        # R `%in%`: a missing section id matches a missing one
        sid_missing = is_missing(sid)
        rows = [
            i
            for i in range(len(tx))
            if tx_pid[i] == pid
            and (
                is_missing(tx_sec[i])
                if sid_missing
                else (not is_missing(tx_sec[i]) and tx_sec[i] == sid)
            )
        ]
        # the section's first paragraph only: the reading often lets the section run on into a
        # publisher's notice or an appendix's tables (up to 8,592 characters in Ecology and
        # Evolution)
        if tx_par is not None and rows:
            pars = [tx_par[i] for i in rows if not is_missing(tx_par[i])]
            if pars:
                first = min(pars)
                rows = [i for i in rows if not is_missing(tx_par[i]) and tx_par[i] == first]
        body = [tx_text[i] for i in rows]
        head = "" if is_missing(header) else str(header).strip()
        if not any(not is_missing(b) and str(b).strip() for b in body):
            flat_head = _flat_heading(head) or ""
            # A front-page pointer sometimes precedes the actual declaration.
            if (
                re.search(r"\bsee\s+page\s+\d+\.?$", head, re.I)
                and _COI_BARE.fullmatch(flat_head.removesuffix("seepage"))
                and (sec["paper_id"] == pid).sum() > 1
            ):
                continue
            # Columns or footnotes can detach the answer from a bare heading.
            # Require the declared statement verbatim in this paper's text.
            if _COI_BARE.fullmatch(flat_head):
                declared = _coi_declared(paper)
                printed = {t for p, t in zip(tx_pid, tx_text, strict=True) if p == pid}
                body = [
                    t
                    for t in declared.loc[declared["paper_id"] == str(pid), "text"]
                    if t in printed and re.search(_INTEREST_HEADING, _flat_heading(t) or "")
                ]
        if not counts(
            _flat_heading(head) or "", " ".join("NA" if is_missing(b) else str(b) for b in body)
        ):
            continue
        txt = " ".join(([head] if head else []) + [str(b) for b in body if not is_missing(b)])
        txt = txt.strip()
        if txt:
            out.append((str(pid), txt))
    if not out:
        return none
    # stats::aggregate(text ~ paper_id, FUN = paste(collapse = " ")): one row per paper, in the
    # order of the paper ids
    agg: dict[str, list[str]] = {}
    for pid, txt in out:
        agg.setdefault(pid, []).append(txt)
    ids = sorted(agg)
    return pd.DataFrame(
        {
            "paper_id": pd.Series(ids, dtype="string"),
            "text": pd.Series([" ".join(agg[i]) for i in ids], dtype="string"),
        }
    )


def _coi_section_statement(paper: Any) -> pd.DataFrame:
    """Port of ``.coi_section_statement()``: the statement of each paper with a section whose
    heading names a conflict of interest ("Conflict of Interest", "Competing interests",
    "Declaration of conflicting interests", "Duality of interest", "Disclosure"): the heading and
    the section's first paragraph, per paper (``paper_id``, ``text``); no rows when there is none.

    The heading is compared without its spaces, as the PDF reading often splits its letters
    ("co n fli c t o f i nte r e s t"). The reading's own section type "conflict" is not used: it
    also marks "Peer review", "Open practices", "Acknowledgements" and "Author contributions"
    (#695, point 19).
    """
    none = pd.DataFrame(
        {"paper_id": pd.Series([], dtype="string"), "text": pd.Series([], dtype="string")}
    )
    try:
        sec = paper_table(paper, "section")
    except Exception:
        return none
    if sec is None or len(sec) == 0 or not {"header", "section_id"} <= set(sec.columns):
        return none
    flat = [_flat_heading(h) for h in sec["header"].tolist()]
    named = [f is not None and _COI_HEADING.search(f) is not None for f in flat]

    def counts(flat: str, body: str) -> bool:
        # a heading of only "Disclosure(s)" holds other statements too ("Statement of
        # Inclusion", "Benefit Sharing" in Ecology and Evolution): it counts only when its
        # paragraph is about interests, or says that there is nothing to disclose
        return not _COI_DISCLOSURE.search(flat) or _COI_ABOUT_INTERESTS.search(body) is not None

    return _coi_section_rows(paper, sec[named], counts)


def _coi_marked_sections(paper: Any) -> pd.DataFrame:
    """The sections that Grobid or bibr marks as a conflict of interest, at times wrongly."""
    need = ["paper_id", "header", "section_id", "section_type"]
    try:
        sec = paper_table(paper, "section")
    except Exception:
        return pd.DataFrame(columns=need)
    if sec is None or not set(need) <= set(sec.columns):
        return pd.DataFrame(columns=need)
    return sec.loc[
        [isinstance(st, str) and st.lower() == "coi" for st in sec["section_type"].tolist()]
    ]


def _coi_run_in_statement(paper: Any) -> pd.DataFrame:
    """The paragraph of a marked section without a heading that starts with the words of one
    ("Competing interests A.B. has ..."), as Grobid gives a heading printed in the same line."""
    sec = _coi_marked_sections(paper)
    sec = sec.loc[[not _flat_heading(h) for h in sec["header"].tolist()]]
    return _coi_section_rows(paper, sec, lambda _, body: _COI_RUN_IN.search(body) is not None)


def _grobid_paper_ids(paper: Any) -> set[str]:
    """IDs of papers whose sections come from GROBID TEI (whose noisy ``<div type="conflict">``
    is mapped to ``section_type == "coi"``)."""
    from collections.abc import Mapping

    from metacheck.papers.tables import as_paper_list

    try:
        papers = as_paper_list(paper)
    except (TypeError, ValueError):
        return set()
    grobid: set[str] = set()
    for p in papers:
        ext = p.get("extraction")
        prod = ext.get("producer") if isinstance(ext, Mapping) else None
        prod_name = prod.get("name") if isinstance(prod, Mapping) else None
        if isinstance(prod_name, str) and prod_name.lower() == "grobid":
            grobid.add(str(p.paper_id))
            continue
        info = p.get("info")
        if isinstance(info, pd.DataFrame) and len(info) and "input_format" in info.columns:
            fmt = info["input_format"].iloc[0]
            if isinstance(fmt, str) and fmt.lower() == "tei":
                grobid.add(str(p.paper_id))
    return grobid


def _coi_section_fallback(paper: Any, skip: set[str]) -> pd.DataFrame:
    """Fallback to ``section_type == 'coi'`` for non-GROBID papers where text search,
    COI headings and declared ``info.coi_statement`` found nothing."""
    sec = _coi_marked_sections(paper)
    skip_all = skip | _grobid_paper_ids(paper)
    sec = sec.loc[[str(pid) not in skip_all for pid in sec["paper_id"].tolist()]]

    def counts(flat: str, body: str) -> bool:
        # bibr also marks other sections ("Abbreviations", "Consent to participate"), so the
        # text decides. A "Financial Disclosure" can say who paid for the study instead
        if "financialdisclosure" in flat and re.search("(?i)fund|sponsor|grant|support", body):
            return False
        return bool(_COI_ABOUT_INTERESTS.search(body) or _COI_MORE_INTERESTS.search(body))

    return _coi_section_rows(paper, sec, counts)


def _coi_short_text(x: Sequence[Any], max_sentences: int = 5, max_chars: int = 1000) -> list[Any]:
    """Port of ``.coi_short_text()``: a statement as the report shows it, its first
    *max_sentences* sentences and at most *max_chars* characters, with an ellipsis where text was
    left out. The table keeps the whole statement. The reading can let a statement run on into an
    appendix's tables (8,592 characters in Ecology and Evolution, one "sentence" of 5,977), while
    96% of statements are at most three sentences (#695, point 19).
    """
    res: list[Any] = []
    for s in x:
        if is_missing(s):
            res.append(s)
            continue
        parts = re.split(r"(?<=[.!?])\s+(?=\S)", str(s).strip())
        cut = len(parts) > max_sentences
        out = " ".join(parts[:max_sentences])
        if len(out) > max_chars:
            out = out[: max_chars - 1]
            cut = True
        if cut:
            out = out.strip() + "\u2026"
        res.append(out)
    return res


# ---------------------------------------------------------------------------
# the module
# ---------------------------------------------------------------------------


def _coi_declared(paper: Any) -> pd.DataFrame:
    """Port of ``inst/modules/coi_check.R::.coi_declared()``.

    The conflict-of-interest statement an article declares: one ``paper_id``/``text`` row
    per paper whose info table has one (a paper read from a publisher's XML).
    """
    empty = pd.DataFrame(
        {"paper_id": pd.Series([], dtype="string"), "text": pd.Series([], dtype="string")}
    )
    try:
        info = paper_table(paper, "info")
    except (TypeError, ValueError, KeyError):
        return empty
    if not isinstance(info, pd.DataFrame) or not {"paper_id", "coi_statement"} <= set(info.columns):
        return empty
    stmt = info["coi_statement"]
    has = [isinstance(s, str) and s != "" for s in stmt.tolist()]
    return pd.DataFrame(
        {
            "paper_id": pd.Series(
                [str(p) for p, h in zip(info["paper_id"], has, strict=True) if h], dtype="string"
            ),
            "text": pd.Series([s for s, h in zip(stmt, has, strict=True) if h], dtype="string"),
        }
    )


def _coi_overinclusive(paper: Any) -> pd.DataFrame:
    """Port of ``inst/modules/coi_check.R::.coi_overinclusive()``.

    The looser search of ``overinclusive = TRUE``: the sections with a word for an interest
    and a word for a conflict, one row per section.
    """
    table = text_search(paper, _OI_PATTERN_MAIN, search_header=True)
    table = text_search(table, _OI_PATTERN_INC, search_header=True)
    table = text_search(table, _OI_PATTERN_EXC, exclude=True)
    # merge the text by section/id
    return cast(pd.DataFrame, text_search(table, return_="section"))


_OI_PATTERN_MAIN = [r"\binterests?\b", r"\bCOI\b"]
_OI_PATTERN_INC = ["conflict", "compet", "disclosure", "declaration"]
# definitely exclude
_OI_PATTERN_EXC = ["financial disclosure"]


@module(
    title="COI Check",
    description="Identify and extract Conflicts of Interest (COI) statements.",
    details="""
        The COI Check module uses regular expressions to check sentences for words related to conflict of interest statements. It will return the sentences in which the conflict of interest statement was found.

        With `overinclusive = TRUE` the sentence search is looser: every section with "interest" or "COI" and one of "conflict", "compet", "disclosure" or "declaration" is returned. This gives more false positives, but is less likely to miss a statement. (Until version 0.5.1 this was the separate module `coi_check_oi`.)

        The function incorporates code from [rtransparent](https://github.com/serghiou/rtransparent), which is no longer maintained. For their validation, see [the paper](https://doi.org/10.1371/journal.pbio.3001107).
    """,
    keywords=["general"],
    author=["Daniel Lakens <d.lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object",
        "overinclusive": "use the looser search, which returns more text but is less likely to miss a statement",
        "use_bibr": "whether a paper that bibr confidently classifies as a notice (`corrigendum`, `erratum`, `retraction`) is one, for which no statement is expected",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def coi_check(
    paper: Any,
    overinclusive: bool = False,
    use_bibr: bool = True,
    llm: bool | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    """Port of ``inst/modules/coi_check.R::coi_check()``."""
    from metacheck._r.frames import bind_rows
    from metacheck.papers.tables import _paper_notice, paper_id

    if paper_is_empty(paper):
        return empty_input_result(paper)
    if overinclusive is True:
        # the looser search: every section that names an interest and a conflict
        table = _coi_overinclusive(paper)
    else:
        sentences = text_search(paper)
        paper_ids = sentences["paper_id"].astype("string")
        texts = sentences["text"].tolist()
        # dplyr::summarise(text = rtransparent_coi(text), .by = paper_id)
        groups: dict[Any, list[Any]] = {}
        for pid, txt in zip(paper_ids.tolist(), texts, strict=True):
            groups.setdefault(pid, []).append(txt)
        ids = list(groups)
        coi = [rtransparent_coi(groups[pid]) for pid in ids]
        keep = [c != "" for c in coi]
        table = pd.DataFrame(
            {
                "paper_id": pd.Series(
                    [p for p, k in zip(ids, keep, strict=True) if k], dtype="string"
                ),
                "text": pd.Series([c for c, k in zip(coi, keep, strict=True) if k], dtype="string"),
            }
        )
        # The search can leave out the end of a statement ("Others: None stated."; U293). When
        # Grobid marks its paragraph, the whole paragraph is shown if it holds what the search
        # found, or if the search found nothing. A sentence of another paragraph ("All other
        # authors report no conflicts of interest") stays.
        run_in = _coi_run_in_statement(paper)
        found_text = dict(zip(table["paper_id"].tolist(), table["text"].tolist(), strict=True))
        run_in = run_in.loc[
            [
                found_text.get(pid, "") in txt
                for pid, txt in zip(
                    run_in["paper_id"].tolist(), run_in["text"].tolist(), strict=True
                )
            ]
        ]
        if len(run_in):
            table = bind_rows([table[~table["paper_id"].isin(run_in["paper_id"])], run_in])
            table = table.reset_index(drop=True)
    # A section whose heading names a conflict of interest is the statement, with its heading
    # (see _coi_section_statement()): the words "conflict of interest" are often only in the
    # heading, above "None." or "All three authors worked at Code Ocean", which the sentence
    # search above cannot see (#695, point 19). A paper without such a section keeps the
    # sentence search's statement. The looser search keeps all it found: the section is added
    # only for a paper where it found nothing.
    from_section = _coi_section_statement(paper)
    if overinclusive is True and len(from_section):
        from_section = from_section[~from_section["paper_id"].isin(table["paper_id"])]
    if len(from_section):
        table = bind_rows([table[~table["paper_id"].isin(from_section["paper_id"])], from_section])
        table = table.reset_index(drop=True)

    # The statement the article declares (a paper read from a publisher's XML has it in
    # info.coi_statement) wins over a search that found nothing: it is the statement.
    # coi_source says where the statement is from: "text", "metadata" or "both".
    declared = _coi_declared(paper)
    from_text = set(table["paper_id"].dropna().astype(str))
    only_meta = declared[~declared["paper_id"].isin(from_text)]
    if len(only_meta):
        table = bind_rows([table, only_meta]).reset_index(drop=True)
    declared_ids = set(declared["paper_id"].astype(str))

    # Fallback to bibr's section_type == "coi" only when text search, COI headings and
    # declared info.coi_statement found nothing (GROBID papers are excluded because
    # grobid_bibr12 maps GROBID's noisy <div type="conflict"> to "coi").
    have_any = set(table["paper_id"].dropna().astype(str))
    sec_fb = _coi_section_fallback(paper, skip=have_any)
    if len(sec_fb):
        table = bind_rows([table, sec_fb]).reset_index(drop=True)
        from_text |= set(sec_fb["paper_id"].dropna().astype(str))

    tl = "green" if len(table) else "red"
    if tl == "green":
        report: Any = [
            "The following conflict of interest statement was detected.",
            scroll_table(_coi_short_text(table["text"].tolist()), maxchars=1000),
        ]
        summary_text = "A conflict of interest statement was detected."
    else:
        report = "No conflict of interest statement was detected. Consider adding one."
        summary_text = "No conflict of interest statement was detected."

    # A notice about another article (a correction, a retraction) reports no study: without a
    # statement it is "na", not red (see _paper_notice()); a list without a statement is "na"
    # when every paper is such a notice. The notice is given for every paper, so a paper
    # without a statement gets a row too.
    notice = _paper_notice(paper)
    if use_bibr:
        notice = notice_with_bibr(paper, notice)
    all_ids = [str(i) for i in paper_id(paper)]
    found = set(table["paper_id"].dropna().astype(str))
    source = [
        None
        if pid not in found
        else ("metadata" if pid not in from_text else ("both" if pid in declared_ids else "text"))
        for pid in all_ids
    ]
    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series(all_ids, dtype="string"),
            "coi_found": pd.Series([pid in found for pid in all_ids], dtype="boolean"),
            "coi_source": pd.Series(source, dtype="string"),
            "notice": pd.Series([notice.get(pid) for pid in all_ids], dtype="string"),
        }
    )
    if tl == "green" and len(summary_table) > 1:
        n_found = int(summary_table["coi_found"].fillna(False).sum())
        n_denom = int(
            (summary_table["coi_found"].fillna(False) | summary_table["notice"].isna()).sum()
        )
        summary_text = (
            f"A conflict of interest statement was detected in {n_found:d} of {n_denom:d} papers."
        )
        report[0] = summary_text
    kinds = list(notice.values())
    if tl == "red" and kinds and all(k is not None for k in kinds):
        tl = "na"
        if len(kinds) == 1:
            summary_text = (
                f"No conflict of interest statement was detected; this is {kinds[0]}, "
                "where none is expected."
            )
        else:
            summary_text = (
                f"No conflict of interest statement was detected; all {len(kinds)} papers are "
                "notices about another article, where none is expected."
            )
        report = summary_text

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {"coi_found": False},
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
