"""rtransparent funding-statement detection (helpers of ``inst/modules/funding_check.R``).

metacheck's ``funding_check`` module embeds a copy of the funding detector of
`rtransparent <https://github.com/serghiou/rtransparent>`_: a dictionary of
synonyms (:func:`_create_synonyms`), small pattern builders (:func:`_encase`,
:func:`_bound`, ...), the ``get_*`` sentence locators, the absence negation
(:func:`negate_absence_1`) and :func:`rtransparent_funding`, which combines them
for one paper. The rtransparent helpers the module never calls (``get_support_2``,
``get_fund_acknow_new``, ``negate_disclosure_*``, ``negate_conflict_1``,
``.where_methods_txt`` and the ``obliterate_*`` cleaners) are not ported. This
file is not a module (it starts with ``_``).

Conventions of the port:

* the patterns are built with the same string operations as R, so they are
  byte-identical to R's (``tests/mod_funding`` checks this against R), and
  run through :mod:`metacheck._r` with R's engine (PCRE unless R uses TRE);
* ``article`` is a character vector (a string or a sequence of strings);
  the ``get_*`` locators return **0-based** positions (R's ``grep()`` values
  minus one); an out-of-range position is ``NA`` when indexed, as in R, and
  :func:`rtransparent_funding` leaves it out of the statement;
* a title line gets its next line, and nothing past the end is returned
  (metacheck's ``.title_lines_with_next()`` since 0.4.x; before, R's
  ``if (!is.na(article[a + 1]))`` failed when several lines matched a title
  pattern and its ``c(a, a + 2)`` could point past the end, U103);
* for speed on paper lists, the module wraps the whole text column in an
  :class:`_Article` whose regex matches are computed once for all papers and
  shared by the per-paper views (every locator matches sentence by sentence,
  so this gives exactly R's per-paper results);
* before running a pattern, :class:`_Article` skips the sentences that lack the
  literal text every match needs (:func:`metacheck._r.regex.required_literals`,
  looked up in a word index of the column): a necessary condition only, so
  results are unchanged (``tests/mod_funding`` compares against full scans).
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from functools import cache
from typing import Any

import numpy as np

from metacheck._r.regex import casefold, grepl, gsub, required_literals
from metacheck._values import is_true

__all__ = [
    "get_acknow_1",
    "get_acknow_2",
    "get_authors_1",
    "get_authors_2",
    "get_common_1",
    "get_common_2",
    "get_common_3",
    "get_common_4",
    "get_common_5",
    "get_common_6",
    "get_common_7",
    "get_developed_1",
    "get_disclosure_1",
    "get_disclosure_2",
    "get_financial_1",
    "get_financial_2",
    "get_financial_3",
    "get_french_1",
    "get_fund_1",
    "get_fund_2",
    "get_fund_3",
    "get_fund_acknow",
    "get_grant_1",
    "get_project_acknow",
    "get_received_1",
    "get_received_2",
    "get_recipient_1",
    "get_support_1",
    "get_support_3",
    "get_support_4",
    "get_support_5",
    "get_support_6",
    "get_support_7",
    "get_support_8",
    "get_support_9",
    "get_support_10",
    "get_supported_1",
    "get_thank_1",
    "get_thank_2",
    "negate_absence_1",
    "rtransparent_funding",
]


# ---------------------------------------------------------------------------
# Character vectors with shared, lazily computed regex matches
# ---------------------------------------------------------------------------


class _Article:
    """A character vector ``texts[start:stop]`` whose regex matches are cached.

    Several articles (the papers of a table) can view one column and share
    its cache, so each pattern runs once over the whole column.
    """

    __slots__ = ("_cache", "_originals", "_stripped", "_texts", "start", "stop")

    def __init__(
        self,
        texts: list[str | None],
        start: int = 0,
        stop: int | None = None,
        cache: dict[Any, np.ndarray] | None = None,
        *,
        originals: list[str | None] | None = None,
        stripped: bool = False,
    ) -> None:
        self._texts = texts
        self._originals = texts if originals is None else originals
        self._stripped = stripped
        self.start = start
        self.stop = len(texts) if stop is None else stop
        self._cache: dict[Any, np.ndarray] = {} if cache is None else cache

    def __len__(self) -> int:
        return self.stop - self.start

    def _vocabulary(self) -> tuple[str, list[int], list[int]]:
        """An index of the column's casefolded words (whitespace-separated chunks).

        Returns the distinct words joined by NULs, where each word starts in
        that string, and a row bitmask (Python int) for each word.
        """
        vocab: Any = self._cache.get("vocabulary")
        if vocab is None:
            index: dict[str, int] = {}
            for row, text in enumerate(self._texts):
                if text is None:
                    continue
                bit = 1 << row
                folded = text.casefold() if text.isascii() else casefold(text)
                for word in folded.split():
                    prev = index.get(word)
                    index[word] = bit if prev is None else (prev | bit)
            starts: list[int] = []
            pos = 0
            for word in index:
                starts.append(pos)
                pos += len(word) + 1
            vocab = ("\0".join(index), starts, list(index.values()))
            self._cache["vocabulary"] = vocab
        return vocab  # type: ignore[no-any-return]

    def _literal_bits(self, piece: str) -> int:
        """Row bitmask of texts containing *piece* (casefolded, no whitespace)."""
        key = ("literal_bits", piece)
        bits_val: Any = self._cache.get(key)
        if bits_val is None:
            joined, starts, postings = self._vocabulary()
            n = len(starts)
            bits_val = 0
            pos = joined.find(piece)
            while pos != -1:
                k = bisect_right(starts, pos) - 1
                bits_val |= postings[k]
                if k + 1 >= n:
                    break
                pos = joined.find(piece, starts[k + 1])
            self._cache[key] = bits_val
        return int(bits_val)

    def _candidates(self, pattern: str, ignore_case: bool, perl: bool) -> int | None:
        """Row bitmask that can match *pattern* (``None``: all rows)."""
        if not perl:  # the two TRE patterns are run on every row, as before
            return None
        clauses = required_literals(pattern, perl, ignore_case)
        if not clauses:
            return None
        cand: int | None = None
        for pieces in clauses:
            m = self._literal_bits(pieces[0])
            for piece in pieces[1:]:
                m |= self._literal_bits(piece)
            cand = m if cand is None else (cand & m)
            if cand == 0:
                return 0
        return cand

    def _column_mask(self, pattern: str, ignore_case: bool, perl: bool) -> np.ndarray:
        key = (pattern, ignore_case, perl)
        mask = self._cache.get(key)
        if mask is None:
            texts = self._texts
            cand = self._candidates(pattern, ignore_case, perl)
            if cand is None:
                hits = grepl(pattern, texts, ignore_case=ignore_case, perl=perl)
                mask = np.fromiter(hits, dtype=bool, count=len(texts))
            elif cand == 0:
                mask = self._cache.get("_empty_mask")
                if mask is None:
                    mask = np.zeros(len(texts), dtype=bool)
                    self._cache["_empty_mask"] = mask
            else:
                mask = np.zeros(len(texts), dtype=bool)
                rows: list[int] = []
                x = cand
                while x:
                    lsb = x & -x
                    rows.append(lsb.bit_length() - 1)
                    x ^= lsb
                hits = grepl(pattern, [texts[i] for i in rows], ignore_case=ignore_case, perl=perl)
                for r, h in zip(rows, hits, strict=True):
                    if h:
                        mask[r] = True
            self._cache[key] = mask
        return mask

    def mask(self, pattern: str, ignore_case: bool = False, perl: bool = True) -> np.ndarray:
        """``grepl(pattern, article, ...)`` as a boolean array."""
        return self._column_mask(pattern, ignore_case, perl)[self.start : self.stop]

    def grep(self, pattern: str, ignore_case: bool = False, perl: bool = True) -> list[int]:
        """``grep(pattern, article, ...)`` (0-based positions)."""
        return np.flatnonzero(self.mask(pattern, ignore_case, perl)).tolist()

    def grepl_at(
        self, pattern: str, idx: Sequence[int], ignore_case: bool = False, perl: bool = True
    ) -> list[bool]:
        """``grepl(pattern, article[idx + 1], ...)``: ``NA`` (out of range) is ``FALSE``."""
        mask = self.mask(pattern, ignore_case, perl)
        n = len(mask)
        return [bool(mask[i]) if 0 <= i < n else False for i in idx]

    def get(self, i: int) -> str | None:
        """``article[i + 1]`` (``None`` for ``NA`` or out of range)."""
        if 0 <= i < len(self):
            return self._texts[self.start + i]
        return None

    def get_original(self, i: int) -> str | None:
        """``original[i + 1]`` before CRediT role stripping (``None`` for ``NA`` or out of range)."""
        if 0 <= i < len(self):
            return self._originals[self.start + i]
        return None

    def view(self, first: int, last: int) -> _Article:
        """``article[(first + 1):(last + 1)]`` for ``0 <= first <= last < length``."""
        return _Article(
            self._texts,
            self.start + first,
            self.start + last + 1,
            self._cache,
            originals=self._originals,
            stripped=self._stripped,
        )


def _strip_funding_acquisition(texts: list[str | None]) -> list[str | None]:
    """Strip CRediT ``"Funding acquisition"`` role phrases before searching (#719)."""
    return [
        str(gsub(r"\bfunding\s+acquisition\b", "", t, ignore_case=True, perl=True))
        if t is not None and "acquisition" in casefold(t)
        else t
        for t in texts
    ]


def _is_character(article: Any) -> bool:
    if isinstance(article, _Article | str):
        return True
    try:
        import pandas as pd

        if isinstance(article, pd.Series):
            return pd.api.types.is_string_dtype(article.dtype) or all(
                v is None or isinstance(v, str) or pd.isna(v) for v in article
            )
    except ImportError:  # pragma: no cover
        pass
    if isinstance(article, Iterable) and not isinstance(article, bytes | dict):
        values = list(article)
        return all(v is None or isinstance(v, str) for v in values)
    return False


def _stopifnot_character(article: Any) -> None:
    """R: ``stopifnot(is.character(article))``."""
    if not _is_character(article):
        raise TypeError("is.character(article) is not TRUE")


def _as_article(article: Any) -> _Article:
    _stopifnot_character(article)
    if isinstance(article, _Article):
        return article
    if isinstance(article, str):
        return _Article([article])
    texts: list[str | None] = [v if isinstance(v, str) else None for v in article]
    return _Article(texts)


def _unique(x: Iterable[int]) -> list[int]:
    return list(dict.fromkeys(x))


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


@cache
def _synonyms() -> dict[str, tuple[str, ...]]:
    s: dict[str, tuple[str, ...]] = {}

    s["txt"] = ("[a-zA-Z0-9\\s,()\\[\\]/:-]*",)  # order matters

    s["This"] = ("This", "These", "The", "Our", "All")
    s["This_singular"] = ("This", "The", "Our")
    s["These"] = ("These", "Our", "Research", "All")
    s["this"] = ("[Tt]his", "[Tt]hese", "[Tt]he", "[Oo]ur")
    s["this_singular"] = ("this", "the")
    s["these"] = ("these",)

    s["is"] = ("is", "are", "was", "were", "been")
    s["is_singular"] = ("is", "was", "have", "has")
    s["are"] = ("are", "were", "have", "had")
    s["have"] = ("have", "has", "had")
    s["is_have"] = (*s["is"], *s["have"])

    s["We"] = ("We",)

    s["by"] = ("by", "from", "within", "under")
    s["and"] = ("and", "&", "or")
    s["for"] = ("for",)
    s["of"] = ("of", "about")
    s["for_of"] = (*s["for"], *s["of"])

    s["no"] = ("[Nn]o", "[Nn]il", "[Nn]one", "[Nn]othing")
    s["No"] = ("N(?i)o(?-i)", "N(?i)il(?-i)", "N(?i)one(?-i)", "N(?i)othing(?-i)")
    s["not"] = ("not",)

    s["author"] = (
        "author(|s|\\(s\\))",
        "researcher(|s|\\(s\\))",
        "investigator(|s|\\(s\\))",
        "scientist(|s|\\(s\\))",
    )

    s["research"] = (
        "[Ww]ork(|s)", "[Rr]esearch", "[Ss]tud(y|ies)", "[Pp]roject(|s)",
        "[Tt]rial(|s)", "[Pp]ublication(|s)", "[Rr]eport(|s)", "[Pp]rogram(|s)",
        "[Pp]aper(|s)", "[Mm]anuscript(|s)", "[Aa]nalys(is|es)", "[Ii]nvestigation(|s)",
        "[Pp]rotocol(|s)", "[Cc]ohort(|s)", "[Cc]ollaboration(|s)",
    )  # fmt: skip
    s["research_strict"] = (
        "[Ww]ork(|s)", "[Rr]esearch", "[Ss]tud(y|ies)", "[Pp]roject(|s)",
        "[Tt]rial(|s)", "[Pp]rogram(|s)", "[Aa]nalys(is|es)", "[Ii]nvestigation(|s)",
        "[Pp]rotocol(|s)", "[Cc]ohort(|s)", "[Cc]ollaboration(|s)",
    )  # fmt: skip
    s["research_lower"] = (
        "work(|s)", "research", "stud(y|ies)", "project(|s)", "trial(|s)",
        "publication(|s)", "report(|s)", "program(|s)", "paper(|s)",
        "manuscript(|s)", "analys(is|es)", "investigation(|s)", "protocol(|s)",
        "cohort(|s)", "collaboration(|s)",
    )  # fmt: skip
    s["research_lower_strict"] = (
        "work(|s)", "research", "stud(y|ies)", "project(|s)", "trial(|s)",
        "program(|s)", "analys(is|es)", "investigation(|s)", "protocol(|s)",
        "cohort(|s)", "collaboration(|s)",
    )  # fmt: skip
    s["Research"] = (
        "Work(|s)", "Research", "Stud(y|ies)", "Project(|s)", "Trial(|s)",
        "Publication(|s)", "Report(|s)", "Program(|s)", "Paper(|s)",
        "Manuscript(|s)", "Analys(is|es)", "Investigation(|s)",
    )  # fmt: skip
    s["Research_strict"] = (
        "Work(|s)", "Research", "Stud(y|ies)", "Project(|s)", "Trial(|s)",
        "Program(|s)", "Analys(is|es)", "Investigation(|s)",
    )  # fmt: skip
    s["research_singular"] = (
        "[Ww]ork", "[Rr]esearch", "[Ss]tudy", "[Pp]roject", "[Tt]rial",
        "[Pp]ublication", "[Rr]eport", "[Pp]rogram", "[Pp]aper",
        "[Mm]anuscript", "[Aa]nalysis", "[Ii]nvestigation",
    )  # fmt: skip
    # metacheck's typo "[Pp]papers" is fixed (U104)
    s["researches"] = (
        "[Ww]orks", "[Ss]tudies", "[Pp]rojects", "[Tt]rials", "[Pp]ublications",
        "[Rr]eports", "[Pp]rograms", "[Pp]apers", "[Mm]anuscripts",
        "[Aa]nalyses", "[Ii]nvestigations",
    )  # fmt: skip

    s["funder"] = ("[Ff]under", "[Ss]ponsor", "[Ss]upporter")
    s["funds"] = ("[Ff]und(|s)", "[Ff]unding", "[Ss]elf-funding")
    s["funded"] = (
        "[Ff]unded", "[Ss]elf-funded", "[Ff]inanced", "[Ss]upported",
        "[Ss]ponsored", "[Rr]esourced", "[Aa]ided",
    )  # fmt: skip
    s["funding"] = (
        "[Ff]unding", "[Ff]unds", "[Ss]elf-funding", "[Ff]und support(|s)",
        "[Ss]upport", "[Ss]ponsorship", "\\b[Aa]id", "[Rr]esources",
    )  # fmt: skip
    s["funded_funding"] = (*s["funded"], *s["funding"])
    s["funding_financial"] = (*s["funding"], "[Ff]inancial")

    s["funding_title"] = (
        "F(?i)unding(?-i)", "F(?i)unding/Support(?-i)", "F(?i)unding source(|s)(?-i)",
        "S(?i)ource(|s) of funding(?-i)", "F(?i)unding source(|s) for the stud(y|ies)(?-i)",
        "F(?i)unding information(?-i)", "F(?i)unding statement(|s)(?-i)",
        "S(?i)upport statement(|s)(?-i)", "S(?i)ource(|s) of support(|s)(?-i)",
        "S(?i)ource(|s) of funding(?-i)",
        "F(?i)unding and (|potential )(conflict(|s)|competing) (|of )interest(|s)(?-i)",
    )  # fmt: skip

    # "Grant" before another word with a capital is a person or a place ("Grant
    # Smith", "Grant Island"), unless that word goes with a grant or a number
    # follows ("Grant Horizon 2020 ...")
    not_a_name = (
        r"(?! (?!(No|Nos|Nr|Numbers?|Ref|Reference|Agreement|Contract|Awards?|Holders?|Recipients?|"
        r"Programs?|Programme|Projects?|Scheme|Agency|Council|Commission|Foundation|Funds?|Funding|"
        r"Challenges?|Support|Sponsor|Sponsorship|Assistance|Aid|In|From|By)\b)"
        r"[A-Z][a-z]+\b(?!( \w+){0,3}[ -][A-Z]{0,4}[0-9]{2}))"
    )

    s["financial"] = (
        "[Ff]inancial support(|s)", "[Ff]inancial source(|s)",
        "[Ff]inancial or other support(|s)", "[Ff]inancial assistance",
        "[Ff]inancial aid(|s)", "[Ff]inancial sponsorship(|s)",
        "[Ff]inancial support(|s) and sponsorship(|s)",
        r"\b[Gg]rant support(|s)", r"\b[Gg]rant assistance", r"\b[Gg]rant aid(|s)",
        r"\b[Gg]rant sponsorship(|s)",
    )  # fmt: skip

    s["financial_title"] = (
        "F(?i)inancial support(|s)(?-i)", "F(?i)inancial source(|s)(?-i)",
        "S(?i)ource(|s) of financial support(|s)(?-i)", "F(?i)inancial or other support(|s)(?-i)",
        "F(?i)inancial assistance(?-i)", "F(?i)inancial aid(?-i)",
        "F(?i)inancial sponsorship(|s)(?-i)",
        "F(?i)inancial support(|s) and sponsorship(|s)(?-i)",
        "F(?i)inancial source(|s) for the stud(y|ies)(?-i)",
        "F(?i)inancial information(?-i)", "F(?i)inancial statement(|s)(?-i)",
        "F(?i)inanciamento(?-i)",
    )  # fmt: skip

    s["any_title"] = (
        *s["funding_title"], *s["financial_title"],
        r"\bG(?i)rants(?-i)", r"\bG(?i)rant(?-i)" + not_a_name,
        r"\bG(?i)rant sponsor(|s|ship(|s))(?-i)",
        r"\bG(?i)rant support(|s)(?-i)", r"\bG(?i)rant assistance(?-i)", r"\bG(?i)rant aid(|s)(?-i)",
    )  # fmt: skip

    s["disclosure_title"] = (
        "F(?i)unding disclosure(|s)(?-i)", "F(?i)inancial disclosure(|s)(?-i)",
        "F(?i)inancial declaration(|s)(?-i)",
        "F(?i)inancial (&|and) competing interests disclosure(|s)(?-i)",
        "F(?i)inancial (&|and) competing interests declaration(|s)(?-i)",
        "D(?i)isclosure(|s)(?-i)", "D(?i)eclaration(|s)(?-i)",
    )  # fmt: skip

    s["support"] = ("[Ss]upport(|s)", "\\b[Aa]id(|s)", "[Aa]ssistance", "[Ss]ponsorship(|s)")
    s["support_only"] = ("[Ss]upport(|s)",)
    s["Supported"] = ("Supported",)

    s["award"] = (
        r"\b[Gg]rants", r"\bgrant", r"\bGrant" + not_a_name,
        "(?<![Ss]pecialty) [Ff]ellowship(|s)", "[Aa]ward(|s|ing)",
        "(?<!Google )(?<!Semantic )Scholar(|s)", "[Ss]cholarship(|s)",
        "[Ee]ndowment(|s)", "[Ss]tipend(|s)", "[Bb]ursar(y|ies)",
    )  # fmt: skip

    s["grant_title"] = (
        "G(?i)rant(|s)(?-i)", "G(?i)rant sponsor(|s|ship(|s))(?-i)",
        "G(?i)rant support(|s)(?-i)", "G(?i)rant assistance(?-i)", "G(?i)rant aid(|s)(?-i)",
        "^[A-Z]\\w+ grant sponsor(|s|ship(|s))(?-i)",
    )  # fmt: skip

    s["funds_award_financial"] = (*s["funds"], *s["financial"], *s["award"])
    s["funding_financial_award"] = (*s["funding"], *s["financial"], *s["award"])

    s["receive"] = (
        "received", "own(|s)", "hold(|s)", "ha(s|ve)", "charged", "invent(ed|or|ors)", "declare",
    )  # fmt: skip
    s["received"] = (
        "[Rr]eceived", "[Aa]ccepted", "[Aa]cquired", "[Pp]rovided", "[Gg]ranted",
        "[Aa]warded", "[Gg]iven", "[Oo]ffered", "[Aa]llotted", "[Dd]isclosed",
        "[Dd]eclared", "[Ss]upplied", "[Pp]resented",
    )  # fmt: skip
    s["received_strict"] = (
        "[Rr]eceived", "[Aa]ccepted", "[Aa]cquired", "[Gg]iven", "[Oo]ffered",
        "[Dd]isclose(|d)", "[Dd]eclare(|d)",
    )  # fmt: skip

    s["recipient"] = ("[Rr]ecipient(|s)", "[Aa]wardee(|s)", "[Gg]rantee(|s)")

    s["provide"] = ("provid(ed|ing)", "g(ave|iving)", "award(ed|ing)")

    s["thank"] = ("[Tt]hank(|ful)", "[Aa]cknowledge", "[Dd]isclose", "[Gg]rateful")

    s["info"] = (
        "info(|rmation)\\b", "detail(|s)", "particulars", "data\\b", "material\\b",
    )  # fmt: skip

    s["acknowledge"] = (
        "acknowledge", "recognize", "disclose", "declare", "report", "appreciate",
    )  # fmt: skip
    s["acknowledged"] = (
        "acknowledged", "recognized", "disclosed", "declared", "reported", "appreciated",
    )  # fmt: skip

    # metacheck's typo "Ffoundation(|s)", which never matches, is fixed (U104)
    s["foundation"] = (
        "Foundation(|s)", "Institut(e|es|ution)", "Universit", "Universit(y|ies)",
        "Academ(y|ies)", "Ministr(y|ies)", "[Gg]overnment(|s)", "Council(|s)",
        "National", "NIH", "NSF", "HHMI", "Trust(|s)", "Association(|s)",
        "Societ(y|ies)", "College(|s)", "Commission(|s)", "Center(|s)",
        "[Oo]ffice(|s)", "[Pp]rogram(|s)", "[Aa]lliance(|s)", "[Aa]gency",
    )  # fmt: skip
    s["foundation_award"] = (*s["foundation"], *s["award"])

    # metacheck's typos "L(?i)terature" and "B(?i)ibliograpy" are fixed (U104)
    s["References"] = (
        "R(?i)eferences(?-i)", "L(?i)iterature(?-i)", "L(?i)iterature Cited(?-i)",
        "N(?i)otes and References(?-i)", "W(?i)orks Cited(?-i)", "^C(?i)itations(?-i)",
        "B(?i)ibliography(?-i)", "B(?i)ibliographic references(?-i)",
        "R(?i)eferences and recommended reading(?-i)",
    )  # fmt: skip

    s["Methods"] = (
        ".{0,4}M(?i)ethod(|s)(?-i)", ".{0,4}O(?i)nline method(|s)(?-i)",
        ".{0,4}M(?i)aterial(|s) and Method(|s)(?-i)", ".{0,4}M(?i)aterial(|s)/Method(|s)(?-i)",
        ".{0,4}M(?i)ethod(|s) and Material(|s)(?-i)", ".{0,4}M(?i)ethod(|s)/Material(|s)(?-i)",
        ".{0,4}S(?i)ubjects and method(|s)(?-i)", ".{0,4}P(?i)atients and method(|s)(?-i)",
        ".{0,4}P(?i)articipants and method(|s)(?-i)",
        ".{0,4}M(?i)ethods and preliminary analysis(?-i)",
        ".{0,4}E(?i)xperimental section(?-i)", ".{0,4}M(?i)ethodology(?-i)",
        ".{0,4}M(?i)etodologia(?-i)", ".{0,4}M(?i)etodologie(?-i)",
    )  # fmt: skip
    s["Abstract"] = ("Abstract", "Synopsis", "Summary")
    s["Introduction"] = ("Introduction", "Background")
    s["Results"] = ("Results", "Findings")
    s["Conclusion"] = ("Conclusion", "Interpretation")

    s["sources"] = ("source(|s)",)
    s["register"] = ("register",)
    s["registered"] = ("registered",)
    s["registration"] = ("registration",)
    s["registry"] = ("[Rr]egistr(y|ies)",)
    s["registered_registration"] = (*s["registered"], *s["registration"])

    s["conflict_title"] = (
        "C(?i)onflict(|s) of interest(|s)(?-i)",
        "C(?i)onflict(|s) of interest(|s) declaration(?-i)",
        "C(?i)onflicting interest(|s)(?-i)",
        "C(?i)onflicting interest(|s) declaration(?-i)",
        "C(?i)onflicting financial interest(|s)(?-i)",
        "C(?i)onflicting of interest(|s)(?-i)",
        "C(?i)onflits d'int(?-i)",
        "C(?i)onflictos de Inter(?-i)",
        "C(?i)ompeting interest(|s)(?-i)",
        "C(?i)ompeting interest(|s) declaration(?-i)",
        "C(?i)ompeting of interest(|s)(?-i)",
        "C(?i)ompeting financial interest(|s)(?-i)",
        "D(?i)eclaration of interest(|s)(?-i)",
        "D(?i)eclaration of conflicting interest(|s)(?-i)",
        "D(?i)uality of interest(|s)(?-i)",
        "S(?i)ource(|s) of bias(?-i)",
        "F(?i)unding and (|\\w+ )(conflict(|s)|competing) (|of )interest(|s)(?-i)",
    )

    s["conflict_title_strict"] = (
        "(|\\w+ )C(?i)onflict(|s) of interest(|s)(?-i)(| \\(?COI\\)?| \\w+)",
        "(|\\w+ )C(?i)onflicting interest(|s)(?-i)(| \\(?COI\\)?| \\w+)",
        "(|\\w+ )C(?i)onflicting financial interest(|s)(?-i)(| \\w+)",
        "(|\\w+ )C(?i)onflicting of interest(|s)(?-i)(| \\(?COI\\)?| \\w+)",
        "(|\\w+ )C(?i)onflits d'int(?-i)",
        "(|\\w+ )C(?i)onflictos de Inter(?-i)",
        "(|\\w+ )C(?i)ompeting interest(|s)(?-i)(| \\w+)",
        "(|\\w+ )C(?i)ompeting of interest(|s)(?-i)(| \\(?COI\\)?| \\w+)",
        "(|\\w+ )C(?i)ompeting financial interest(|s)(?-i)(| \\w+)",
        "D(?i)eclaration of interest(|s)(?-i)(| \\w+)",
        "D(?i)eclaration of conflicting interest(|s)(?-i)",
        "D(?i)uality of interest(|s)(?-i)(| \\w+)",
        "(|\\w+ )S(?i)ource(|s) of bias(?-i)(| \\w+)",
        "F(?i)unding and (|\\w+ )(conflict(|s)|competing) (|of )interest(|s)(?-i)",
    )

    s["conflict"] = (
        "[Cc]onflict(|ing)(|s)", "[Cc]ompet(e|ing)", "source(|s) of bias", "[Cc]onflits",
        "[Cc]onflictos",
    )  # fmt: skip
    s["disclose"] = (
        "disclose(|s)", "declare(|s)", "state(|s)", "disclaim(|s)", "report(|s)",
        "acknowledge(|s)",
    )  # fmt: skip
    s["disclosure"] = (
        "disclosure", "declaration", "statement", "disclaimer", "acknowledgement", "reporting",
    )  # fmt: skip

    s["disclosure_coi_title"] = (
        "F(?i)inancial disclosure(|s)(?-i)", "F(?i)inancial declaration(|s)(?-i)",
        "F(?i)inancial (&|and) competing interests disclosure(|s)(?-i)",
        "F(?i)inancial (&|and) competing interests declaration(|s)(?-i)",
        "D(?i)isclosure(|s)(?-i)", "D(?i)eclaration(|s)(?-i)",
    )  # fmt: skip

    s["no_financial_disclosure"] = (
        "[Nn]othing to (disclose|declare|report|acknowledge)",
        "[Nn]o financial disclosure(|s)",
        "[Nn]o [a-z]+ financial disclosure(|s)",
        "[Nn]o [a-z]+ [a-z]+ financial disclosure(|s)",
    )

    s["commercial"] = ("commercial(|ly)", "financial(|y)")
    s["commercial_strict"] = ("commercial(|ly)",)

    s["relationship"] = (
        "relation(|s|ship(|s))", "connection(|s)", "association(|s)", "involvement(|s)",
        "tie(|s)", "contract(|s)",
    )  # fmt: skip
    s["relationship_strict"] = (
        "relation(|s|ship(|s))", "connection(|s)", "association(|s)", "involvement(|s)",
        "tie(|s)",
    )  # fmt: skip
    s["related_adjectives"] = ("related", "connected", "associated", "involved", "tied")

    s["interests"] = ("gain(|s)", "benefit(|s)", "interest(|s)")
    s["stock"] = ("stock(|s)", "shares", "bonds")
    s["fees"] = ("fe(e|es)", "compensation", "payment", "honorari(um|a)", "sponsorship")
    s["consultant"] = (
        "consultant(|s)", "advis(or(|s)|er(|s))", "board member(|s)", "member(|s) of the board",
    )  # fmt: skip
    s["consult"] = ("consult(|s|ing)", "advise(|s)", "counsel(|s)")
    s["consult_all"] = ("consult(|s|ant(|s))", "advis(e(|s)|or(|s)|er(|s))", "counsel(|s)")
    s["speaker"] = ("speaker", "presenter", "lectur(e|es|ing)", "employee(|s)")
    s["proprietary"] = (
        "proprietary", "patent(|s)", "copyright(|s)", "license(|s)", "rights", "permit(|s)",
        "priviledge(|s)", "franchise(|s)",
    )  # fmt: skip
    s["founder"] = ("founder", "co(|-)founder", "founding member")
    s["played"] = ("played", "had")
    s["role"] = ("role", "hand", "part", "involvement")

    return s


def _create_synonyms() -> dict[str, list[str]]:
    """Port of ``.create_synonyms()``: the rtransparent synonym dictionary.

    R caches the list in ``.syn_cache``; this returns a fresh copy of the
    cached dictionary so callers can modify it (R's copy-on-modify).
    """
    return {k: list(v) for k, v in _synonyms().items()}


def _syn(name: str) -> list[str]:
    """``synonyms[[name]]`` (``NULL``, i.e. empty, for unknown names)."""
    return list(_synonyms().get(name, ()))


def _encase(x: Sequence[str]) -> str:
    """Port of ``.encase()``: one capturing group of alternatives."""
    return "(" + "|".join(x) + ")"


def _bound(x: Sequence[str], location: str = "end") -> list[str]:
    """Port of ``.bound()``: add word boundaries (vectorised like ``paste0``)."""
    if isinstance(x, str):
        x = [x]
    if location == "both":
        pre, post = "\\b[[:alnum:]]{0,1}", "\\b"
    elif location == "end":
        pre, post = "", "\\b"
    elif location == "start":
        pre, post = "\\b[[:alnum:]]{0,1}", ""
    else:
        raise ValueError("Unknown location in .bound")
    if len(x) == 0:
        # paste0() drops zero-length arguments
        return [pre + post]
    return [pre + v + post for v in x]


def _max_words(x: Any, n_max: int = 3, space_first: bool = True) -> Any:
    """Port of ``.max_words()``: allow up to *n_max* words after (before) *x*."""
    suffix = f"(?:\\s+\\w+){{0,{n_max}}}" if space_first else f"(?:\\w+\\s+){{0,{n_max}}}"
    if isinstance(x, str):
        return x + suffix
    return [v + suffix for v in x]


def _title(x: Any, within_text: bool = False) -> Any:
    """Port of ``.title()``: a section title (a whole line unless *within_text*)."""

    def one(v: str) -> str:
        return v + "(|:|\\.)" if within_text else "^" + v + "(|:|\\.)$"

    return one(x) if isinstance(x, str) else [one(v) for v in x]


def _groups(
    words: Sequence[str],
    fn: Callable[[list[str]], Any] = _bound,
    syn: dict[str, list[str]] | None = None,
) -> list[str]:
    """``lapply(lapply(synonyms[words], fn), .encase)``."""
    source = syn if syn is not None else {w: _syn(w) for w in words}
    return [_encase(fn(source.get(w, []))) for w in words]


_TXT = "[a-zA-Z0-9\\s,()\\[\\]/:-]*"  # synonyms$txt


def _joined(words: Sequence[str], sep: str = _TXT, location: str = "end") -> str:
    """``paste(unlist(lapply(lapply(synonyms[words], .bound, location), .encase)), collapse = sep)``."""
    return sep.join(_groups(words, lambda v: _bound(v, location)))


# ---------------------------------------------------------------------------
# Locators (references, acknowledgements, methods)
# ---------------------------------------------------------------------------


@cache
def _pattern_where_refs() -> str:
    # at the start of the sentence: any sentence with "References" near its end
    # was taken as the start of the reference list (U104)
    next_sentence = "((|:|\\.)|(|:|\\.) [A-Z0-9]+.*)$"
    pats = ["^\\s*" + x.removeprefix("^") + next_sentence for x in _syn("References")]
    return _encase(pats)


def _where_refs_txt(article: Any) -> list[int]:
    """Port of ``.where_refs_txt()``: the (last) reference-section line, or ``[]``."""
    art = _as_article(article)
    ref_index = art.grep(_pattern_where_refs())
    if ref_index:
        return [ref_index[-1]]
    ref_index = art.grep("^1(|\\.)\\s+[A-Z]", perl=False)
    if ref_index:
        return [ref_index[-1]]
    return []


def _where_acknows_txt(article: Any) -> list[int]:
    """Port of ``.where_acknows_txt()``: where the acknowledgements start, or ``[]``."""
    art = _as_article(article)
    acknow_index = get_acknow_2(art)
    fund_index = get_fund_2(art)
    finance_index = get_financial_1(art)
    grant_index = get_grant_1(art)

    found = [acknow_index[-1]] if acknow_index else []
    found.extend(idx[0] for idx in (fund_index, finance_index, grant_index) if idx)
    if not found:
        return []
    all_max, all_min = max(found), min(found)
    return [all_min if (all_max - all_min) <= 10 else all_max]


# ---------------------------------------------------------------------------
# Patterned builders
# ---------------------------------------------------------------------------


def _title_with_next(art: _Article, a: list[int]) -> list[int]:
    """Each title line and the line after it (skipping one empty line).

    Port of ``.title_lines_with_next()``: leaves out a follow-up line past the
    end of the article or missing (``NA``).
    """
    out = list(a)
    for i in a:
        nxt = art.get(i + 1)
        if nxt is None:
            continue
        j = i + 2 if len(nxt) == 0 else i + 1
        if art.get(j) is not None:
            out.append(j)
    return sorted(set(out))


@cache
def _patterns_support_1() -> tuple[str, str]:
    this_research = ".{0,15}".join(_groups(["This_singular", "research_singular"]))
    was_funded_by = _joined(["is_singular", "funded_funding", "by"])
    singular = _TXT.join([this_research, was_funded_by])
    plural = _joined(["These", "researches", "are", "funded_funding", "by"])
    return singular, plural


def get_support_1(article: Any) -> list[int]:
    """Port of ``get_support_1()``: "This study was funded by ..."."""
    art = _as_article(article)
    singular, plural = _patterns_support_1()
    idx = art.grep(singular)
    if idx:
        return idx
    return art.grep(plural)


@cache
def _pattern_support_3() -> str:
    research_is = " ".join(_groups(["research", "is_have"]))
    return _TXT.join([research_is, _joined(["funded", "by"])])


def get_support_3(article: Any) -> list[int]:
    """Port of ``get_support_3()``."""
    return _as_article(article).grep(_pattern_support_3())


@cache
def _pattern_support_4() -> str:
    return _joined(["funded", "by", "award"])


def get_support_4(article: Any) -> list[int]:
    """Port of ``get_support_4()``."""
    return _as_article(article).grep(_pattern_support_4())


@cache
def _pattern_support_5() -> str:
    funded_by_award = _joined(["funded", "by", "foundation"])
    start_of_sentence = "(^\\s*|(:|\\.)\\s*|[A-Z][a-zA-Z]+\\s*)"
    return str(_max_words(start_of_sentence, n_max=4, space_first=False)) + funded_by_award


def get_support_5(article: Any) -> list[int]:
    """Port of ``get_support_5()``."""
    return _as_article(article).grep(_pattern_support_5())


@cache
def _patterns_support_6() -> tuple[str, str]:
    acknowledge = _max_words(_groups(["acknowledge"]))
    support_foundation = _joined(["support_only", "foundation_award"])
    a = " ".join([*acknowledge, support_foundation])
    b = _joined(["support_only", "foundation_award", "acknowledged"])
    return a, b


def get_support_6(article: Any) -> list[int]:
    """Port of ``get_support_6()``."""
    art = _as_article(article)
    a, b = _patterns_support_6()
    return _unique([*art.grep(a), *art.grep(b)])


@cache
def _pattern_support_7() -> str:
    return _TXT.join(["Support", _encase(_syn("received")), _encase(_syn("by"))])


def get_support_7(article: Any) -> list[int]:
    """Port of ``get_support_7()``."""
    return _as_article(article).grep(_pattern_support_7())


@cache
def _pattern_support_8() -> str:
    return _joined(["foundation", "provide", "funding_financial", "for_of", "research"])


def get_support_8(article: Any) -> list[int]:
    """Port of ``get_support_8()``."""
    return _as_article(article).grep(_pattern_support_8())


@cache
def _pattern_support_9() -> str:
    foundation = _groups(["foundation"])
    # grep("upport", v, value = TRUE, invert = TRUE) (TRE)
    funded = [
        v for v, hit in zip(_syn("funded"), grepl("upport", _syn("funded")), strict=True) if not hit
    ]
    funding = [_encase(_bound(funded))]
    research = [g + ".{0,20}\\." for g in _groups(["research"])]
    return _TXT.join([*foundation, *funding, *research])


def get_support_9(article: Any) -> list[int]:
    """Port of ``get_support_9()``."""
    return _as_article(article).grep(_pattern_support_9())


@cache
def _pattern_support_10() -> str:
    return _joined(["thank", "foundation", "funding_financial", "research"])


def get_support_10(article: Any) -> list[int]:
    """Port of ``get_support_10()``."""
    return _as_article(article).grep(_pattern_support_10())


@cache
def _pattern_developed_1() -> str:
    this_research_is = _joined(["This", "research", "is"])
    by_foundation = _joined(["by", "foundation"])
    return _TXT.join([this_research_is, "developed", by_foundation])


def get_developed_1(article: Any) -> list[int]:
    """Port of ``get_developed_1()``."""
    return _as_article(article).grep(_pattern_developed_1())


@cache
def _pattern_received_1() -> str:
    return _joined(["received", "funds_award_financial", "by"], sep=" ")


def get_received_1(article: Any) -> list[int]:
    """Port of ``get_received_1()``."""
    return _as_article(article).grep(_pattern_received_1())


@cache
def _pattern_received_2() -> str:
    return _joined(["received", "funding_financial", "by", "foundation_award"])


def get_received_2(article: Any) -> list[int]:
    """Port of ``get_received_2()``."""
    return _as_article(article).grep(_pattern_received_2())


@cache
def _pattern_recipient_1() -> str:
    return _joined(["recipient", "award"])


def get_recipient_1(article: Any) -> list[int]:
    """Port of ``get_recipient_1()``."""
    return _as_article(article).grep(_pattern_recipient_1())


@cache
def _pattern_authors_1() -> str:
    return _joined(["This", "author", "funds_award_financial"])


def get_authors_1(article: Any) -> list[int]:
    """Port of ``get_authors_1()``."""
    return _as_article(article).grep(_pattern_authors_1())


@cache
def _pattern_authors_2() -> str:
    return _joined(["This", "author", "have", "no", "funding_financial_award"])


def get_authors_2(article: Any) -> list[int]:
    """Port of ``get_authors_2()``."""
    return _as_article(article).grep(_pattern_authors_2())


@cache
def _pattern_thank_1() -> str:
    syn = _create_synonyms()
    syn["financial"] = [*syn["financial"], "for supporting"]
    return _TXT.join(_groups(["We", "thank", "financial"], syn=syn))


def get_thank_1(article: Any) -> list[int]:
    """Port of ``get_thank_1()``."""
    return _as_article(article).grep(_pattern_thank_1())


@cache
def _pattern_thank_2() -> str:
    thank = _joined(["thank"])
    txt = "[a-zA-Z0-9\\s,()/:;-]*"
    return txt.join([thank, "[0-9]{5}"])


def get_thank_2(article: Any) -> list[int]:
    """Port of ``get_thank_2()``."""
    return _as_article(article).grep(_pattern_thank_2())


@cache
def _pattern_fund_1() -> str:
    funding_for = _joined(["funding_financial_award", "for"], sep=" ")
    return _TXT.join([funding_for, _joined(["research", "received"])])


def get_fund_1(article: Any) -> list[int]:
    """Port of ``get_fund_1()``."""
    return _as_article(article).grep(_pattern_fund_1())


@cache
def _patterns_title(words: str) -> tuple[str, str]:
    """The whole-line and within-text title patterns of a synonym set."""
    return (
        _encase(_title(_syn(words))),
        _encase(_title(_syn(words), within_text=True)),
    )


def _get_title(art: _Article, words: str) -> list[int]:
    line, within = _patterns_title(words)
    a = art.grep(line)
    if a:
        return _title_with_next(art, a)
    return art.grep(within)


def get_fund_2(article: Any) -> list[int]:
    """Port of ``get_fund_2()``: a "Funding" title line and the line after it."""
    return _get_title(_as_article(article), "funding_title")


@cache
def _pattern_fund_3() -> str:
    return _encase(_syn("any_title")) + " [A-Z]"


def get_fund_3(article: Any) -> list[int]:
    """Port of ``get_fund_3()``."""
    return _as_article(article).grep(_pattern_fund_3())


@cache
def _pattern_fund_acknow() -> str:
    funded_synonyms = [v for w in ("funded", "funds_award_financial") for v in _bound(_syn(w))]
    return _encase([*funded_synonyms, "NIH (|\\()(?:(R|P))[0-9]{2}", "awarded by"])


def get_fund_acknow(article: Any) -> list[int]:
    """Port of ``get_fund_acknow()``."""
    return _as_article(article).grep(_pattern_fund_acknow(), ignore_case=True)


@cache
def _pattern_supported_1() -> str:
    return _joined(["Supported", "by"], sep=" ") + " [a-zA-Z]+"


def get_supported_1(article: Any) -> list[int]:
    """Port of ``get_supported_1()``."""
    return _as_article(article).grep(_pattern_supported_1())


def get_financial_1(article: Any) -> list[int]:
    """Port of ``get_financial_1()``: a "Financial support" title line and the next line."""
    return _get_title(_as_article(article), "financial_title")


@cache
def _pattern_financial_2() -> str:
    return _joined(["financial_title", "No"], sep=" ")


def get_financial_2(article: Any) -> list[int]:
    """Port of ``get_financial_2()``."""
    return _as_article(article).grep(_pattern_financial_2())


@cache
def _pattern_financial_3() -> str:
    return _joined(["financial_title", "this", "research"])


def get_financial_3(article: Any) -> list[int]:
    """Port of ``get_financial_3()``."""
    return _as_article(article).grep(_pattern_financial_3())


@cache
def _patterns_disclosure_1() -> tuple[str, str]:
    title = _patterns_title("disclosure_title")[0]
    d_pat = "|".join(_bound(_syn("funding_financial_award")))
    return title, d_pat


def get_disclosure_1(article: Any) -> list[int]:
    """Port of ``get_disclosure_1()``: a disclosure title followed by a funding line."""
    art = _as_article(article)
    title, d_pat = _patterns_disclosure_1()
    a = art.grep(title)
    out: list[int] = []
    for ai in a:
        next_line = ai + 1
        nxt = art.get(next_line)
        if nxt is not None and len(nxt) == 0:
            next_line = ai + 2
        if art.grepl_at(d_pat, [next_line])[0]:
            out.extend([ai, next_line])
    return out


@cache
def _pattern_disclosure_2() -> str:
    disclosure = _encase(_title(_syn("disclosure_title"), within_text=True))
    funding = _encase(_bound(_syn("funding_financial_award")))
    return _TXT.join([disclosure, funding])


def get_disclosure_2(article: Any) -> list[int]:
    """Port of ``get_disclosure_2()``."""
    return _as_article(article).grep(_pattern_disclosure_2())


@cache
def _pattern_grant_1_within() -> str:
    grant = ("G(?i)rant ", "^[A-Z](?i)\\w+ grant ", "Contract grant ")
    support = [v for w in ("support", "funder") for v in _title(_syn(w), within_text=True)]
    return _encase([g + s for g in grant for s in support])


def get_grant_1(article: Any) -> list[int]:
    """Port of ``get_grant_1()``: a "Grant" title line and the next line."""
    art = _as_article(article)
    line = _patterns_title("grant_title")[0]
    a = art.grep(line)
    if a:
        return _title_with_next(art, a)
    return art.grep(_pattern_grant_1_within())


def get_french_1(article: Any) -> list[int]:
    """Port of ``get_french_1()``."""
    return _as_article(article).grep("Cette.*tude.*financ.*par", ignore_case=True)


def get_project_acknow(article: Any) -> list[int]:
    """Port of ``get_project_acknow()``."""
    return _as_article(article).grep("project (no|num)", ignore_case=True)


@cache
def _pattern_common_1() -> str:
    no_funding = _joined(["no", "funding_financial_award"], sep=" ")
    was_received = _joined(["is", "received"], sep=" ")
    return _TXT.join([no_funding, was_received])


def get_common_1(article: Any) -> list[int]:
    """Port of ``get_common_1()``."""
    return _as_article(article).grep(_pattern_common_1())


@cache
def _pattern_common_2() -> str:
    return _joined(["No", "funding_financial_award", "received"])


def get_common_2(article: Any) -> list[int]:
    """Port of ``get_common_2()``."""
    return _as_article(article).grep(_pattern_common_2())


def get_common_3(article: Any) -> list[int]:
    """Port of ``get_common_3()`` (TRE)."""
    return _as_article(article).grep("required to disclose.*disclosed none", perl=False)


@cache
def _pattern_common_4() -> str:
    no_funding = _joined(["no", "funding_financial_award"])
    for_this = _joined(["for", "this"], sep=" ")
    research = _joined(["research"], sep="|")
    return _TXT.join([no_funding, for_this, research])


def get_common_4(article: Any) -> list[int]:
    """Port of ``get_common_4()``."""
    return _as_article(article).grep(_pattern_common_4())


@cache
def _pattern_common_5() -> str:
    return _joined(["no", "sources", "funding_financial"], sep=_max_words(" ", space_first=False))


def get_common_5(article: Any) -> list[int]:
    """Port of ``get_common_5()``."""
    return _as_article(article).grep(_pattern_common_5())


@cache
def _pattern_common_6() -> str:
    money = (
        r"(grants?|funding|funds|financial (support|assistance)|sponsorship|external support"
        r"|support from any \w+)"
    )
    gap = r"(\w+\s+){0,3}"
    patterns = [
        r"\b(received?|obtained?|had|has|have|got)\s+no\s+(\w+\s+){0,2}" + money + r"\b",
        r"\b(did|does|do)\s+not\s+(receive|obtain|get|have)\s+(any\s+)?(\w+\s+){0,2}"
        + money
        + r"\b",
        r"\b(was|were|is|are)\s+not\s+(externally\s+)?(funded|financed|sponsored)\b",
        r"\bwithout\s+(any\s+)?(\w+\s+)?(funding|financial support|grants?)\b",
        r"\bno\s+(\w+\s+)?funding\s+to\s+(disclose|report|declare)\b",
        r"\bopen access funding (provided|enabled|organi[sz]ed|paid) by\b",
        # short statements of no funding (#719)
        r"\bthere\s+(is|was|are|were)\s+no\s+" + gap + r"funding\b",
        r"\bno\s+"
        + gap
        + r"funding\s+((was|were|is|are|has been|have been)\s+)?"
        + r"(involved|used|associated|attached|obtained|received|provided|available|acquired|sought|secured|required|needed)\b",
        r"\b(state|declare|report|confirm)s?\s+(that\s+)?(they\s+|he\s+|she\s+)?"
        + r"((have|has|had|received)\s+)?no\s+"
        + gap
        + r"funding\b",
        r"\bno\s+" + gap + r"sources?\s+of\s+(funding|financial support)\b",
        r"\bnot\s+(supported|funded|financed)\s+by\s+any\s+"
        + gap
        + r"(funding|grants?|funds?|funders?|agency|agencies|organi[sz]ations?|institutions?)\b",
        r"(?<!little\s)\b(and|or)\s+no\s+" + gap + r"funding\b",
        r"\b(have|has|had)\s+no\s+" + gap + r"funding\b",
        r"\bnot\s+received\s+any\s+" + gap + r"(funding|grants?|funds|financial support)\b",
    ]
    return "(" + "|".join(patterns) + ")"


def get_common_6(article: Any) -> list[int]:
    """Port of ``get_common_6()`` (#768, #719): the standard statements of no funding whose verb
    comes before "no" or that say "not" (the ICMJE "received no specific grant from any
    funding agency", MDPI's "received no external funding", Springer Nature's "did not
    receive support from any organization", "was not funded", "without external funding",
    "no funding to disclose", short no-funding phrases), and Springer Nature's "Open access
    funding provided by".
    """
    return _as_article(article).grep(_pattern_common_6(), ignore_case=True)


@cache
def _pattern_common_7() -> str:
    who = r"[^.;]{0,200}?"
    patterns = [
        r"\b(thank(s|ful)?|grateful|gratitude|acknowledge[sd]?|acknowledging|appreciate[sd]?|appreciation|indebted)\b"
        + who
        + r"\bfor\s+((its|their|his|her|the|this|generous|partial|providing|research|project|grant|financial|funding)\s+){0,4}"
        + r"(financial\s+support|(fellowship|scholarship|grant)\s+support|funding|financing|financial\s+assistance|grants?)\b",
        # thanks for "supporting this study" alone can be for help, not money
        r"\b(thank(s|ful)?|grateful|gratitude|acknowledge[sd]?|appreciation|indebted)\b"
        + who
        + r"\bfor\s+(funding|financing|financially\s+supporting)\s+(this|the|our|their|his|her)\s+"
        + r"(research|study|studies|work|project|experiments?)\b",
        r"\backnowledge[sd]?\s+((the|generous|partial|financial|funding|research)\s+){0,3}(support|funding)\s+(from|by|of|through|provided)\b",
        # "supported the project" is also said of a helper, so "supported" needs
        # "this", "our" or "the present"
        r"\b(funded|financed|sponsored)\s+(this|the|our|the present|the current)\s+(research|study|studies|work|project|investigation)\b",
        r"\bsupported\s+(this|our|the present|the current)\s+(research|study|studies|work|project|investigation)\b",
        r"\bmade\s+possible\s+(by|through|thanks to|with)\b"
        + who
        + r"\b(grants?|funds?|funding|awards?|fellowships?|scholarships?|financial support)\b",
        r"\b(funding|funds|financial\s+support|research\s+support|grant\s+support)\s+([^.;]{0,80}?\s)?"
        + r"(was|were|has been|is)\s+(also\s+|partly\s+|partially\s+|generously\s+|kindly\s+)?provided\s+by\b",
        # the sentence on the role of the funder that PLOS, eLife and medical
        # journals ask for, and Wiley's list of funders ("Grant/Award Number:")
        r"\b(funders?|sponsors?|funding\s+(sources?|body|bodies|agency|agencies|organi[sz]ations?))\s+"
        + r"(had|have|has|played|play)\s+no\s+(\w+\s+)?(role|influence|involvement|part)\b",
        r"\bgrant/award\s+numbers?\b",
    ]
    return "(" + "|".join(patterns) + ")"


def get_common_7(article: Any) -> list[int]:
    """Port of ``get_common_7()`` (#719): statements of funding in wordings the rtransparent
    patterns do not have (thanks for funding or financial support, acknowledges support from,
    funder as subject, made possible by a grant, funding was provided by, role of the funder,
    and Wiley's ``Grant/Award Number:``).
    """
    return _as_article(article).grep(_pattern_common_7(), ignore_case=True)


# ---------------------------------------------------------------------------
# Negation/predicate helpers
# ---------------------------------------------------------------------------


def _grepl_list(pattern: str, article: Any, ignore_case: bool = False) -> list[bool]:
    art = _as_article(article)
    return [bool(v) for v in art.mask(pattern, ignore_case)]


@cache
def _pattern_negate_absence_1() -> str:
    return _joined(["No", "info", "of", "funding_financial_award", "is", "received"])


def negate_absence_1(article: Any) -> list[bool]:
    """Port of ``negate_absence_1()``: "No information about funding was received"."""
    return _grepl_list(_pattern_negate_absence_1(), article)


# ---------------------------------------------------------------------------
# Acknowledgements section
# ---------------------------------------------------------------------------

_ACKNOW_1 = " ".join(
    [
        "^Acknowledg(|e)ment(|s)",
        "(of|and)",
        "([Ss]upport |\\b[Ff]unding|\\b[Ff]inancial)",
    ]
)
_ACKNOW_2 = (
    "(^A(?i)cknowledg(|e)ment(|s)(?-i))"
    + "|"
    + " ".join(
        [
            "(^Acknowledg(|e)ment(|s)",
            "(of|and)",
            "([Ss]upport |\\b[Ff]unding|\\b[Ff]inancial))",
        ]
    )
)


def get_acknow_1(article: Any) -> list[int]:
    """Port of ``get_acknow_1()``: an "Acknowledgements and funding" line and the next."""
    art = _as_article(article)
    a = art.grep(_ACKNOW_1, ignore_case=True)
    if a:
        return _title_with_next(art, a)
    return a


def get_acknow_2(article: Any) -> list[int]:
    """Port of ``get_acknow_2()``: acknowledgement title lines."""
    return _as_article(article).grep(_ACKNOW_2)


# ---------------------------------------------------------------------------
# The detector
# ---------------------------------------------------------------------------

_INDEX_ANY: tuple[Callable[[Any], list[int]], ...] = (
    get_support_1,
    # get_support_2 is commented out in R
    get_support_3,
    get_support_4,
    get_support_5,
    get_support_6,
    get_support_7,
    get_support_8,
    get_support_9,
    get_support_10,
    get_developed_1,
    get_received_1,
    get_received_2,
    get_recipient_1,
    get_authors_1,
    get_authors_2,
    get_thank_1,
    get_thank_2,
    get_fund_1,
    get_fund_2,
    get_fund_3,
    get_supported_1,
    get_financial_1,
    get_financial_2,
    get_financial_3,
    get_grant_1,
    get_french_1,
    get_common_1,
    get_common_2,
    get_common_3,
    get_common_4,
    get_common_5,
    get_common_6,
    get_common_7,
    get_acknow_1,
    get_disclosure_1,
    get_disclosure_2,
)


def rtransparent_funding(text: Any, collapse: bool = True) -> Any:
    """Port of ``rtransparent_funding()``: the funding statement of one paper's sentences.

    *text* is the character vector of a paper's sentences. Strips CRediT
    ``"Funding acquisition"`` role phrases before searching, while returning
    the original matching sentences: pasted together with ``" "`` (``""`` if
    none) when *collapse* is true, or as a list of sentences when false. A
    position past the end is left out (metacheck pastes ``"NA"``, U103).
    """
    if text is None:
        return "" if is_true(collapse) else []
    art = _as_article(text)
    if not art._stripped:
        raw = art._originals[art.start : art.stop]
        art = _Article(
            _strip_funding_acquisition(raw),
            originals=raw,
            stripped=True,
        )
    n = len(art)

    index = sorted({i for fn in _INDEX_ANY for i in fn(art)})

    # Remove potential mistakes (absence)
    if index:
        is_absent = art.grepl_at(_pattern_negate_absence_1(), index)
        index = [i for i, absent in zip(index, is_absent, strict=True) if not absent]

    # Identify potentially missed signals within Acknowledgements
    if not index:
        from_ = _where_acknows_txt(art)
        refs = _where_refs_txt(art)
        if from_ and refs:
            start = from_[0]
            to = refs[0] - 1
            diff = to - start
            if diff < 0:
                to = min(n - 1, start + 100)
                diff = to - start
            if diff <= 100:
                part = art.view(start, to)
                found = [*get_fund_acknow(part), *get_project_acknow(part)]
                index = [i + start for i in found]

    index = sorted(set(index))
    # nothing past the end or missing is pasted (metacheck pastes "NA", U103)
    matched = [v for i in index if (v := art.get_original(i)) is not None]
    if not is_true(collapse):
        return matched
    return " ".join(matched)
