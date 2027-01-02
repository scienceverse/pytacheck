"""The study each section and paragraph of a paper belongs to (port of ``R/study-sections.R``)."""

from __future__ import annotations

import functools
import itertools
from collections import Counter
from typing import Any, NamedTuple

import pandas as pd

from metacheck._r.regex import compile_r
from metacheck._values import as_str

__all__ = ["study_label", "study_paragraphs", "study_sections"]

# Section types that never belong to one study.
_END_TYPES = frozenset(
    {
        "references",
        "acknowledgment",
        "funding",
        "author_contributions",
        "data_availability",
        "coi",
        "abstract",
        "appendix",
    }
)
# Studies with a name and no number.
_PLAIN = ("pilot", "pretest", "preliminary", "main", "followup", "replication")


@functools.cache
def _rx(pattern: str, ignore_case: bool = True) -> Any:
    return compile_r(pattern, ignore_case=ignore_case, perl=True)


def _has(pattern: str, text: str, ignore_case: bool = True) -> bool:
    return _rx(pattern, ignore_case).search(text) is not None


# Headers ----

_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_ROMAN = {"VIII": 8, "VII": 7, "VI": 6, "IV": 4, "IX": 9, "III": 3, "II": 2, "V": 5, "I": 1}


@functools.lru_cache(maxsize=4096)
def _clean(header: str) -> str:
    """A header without its number, and with the number of a study in digits.

    "2.1 Study 1" is "Study 1"; "Study One", "Experiment II" and "Exp. 2" are written with digits
    (``.study_header_clean()``).
    """
    h = _rx(r"\s+", False).sub(" ", header).strip(" \t\r\n")
    h = _rx(r"^(?:[0-9]+(?:\.[0-9]+)*\.?|[IVX]+\.)\s+(?=\S)", False).sub("", h, count=1)
    # a header that the conversion wrote twice ("Experiment 1 Experiment 1")
    h = _rx(r"^(.{4,}?)\s+\1$", False).sub(r"\1", h, count=1)
    h = _rx(r"\bExpt?s?\.?\s*(?=[0-9IVX#])", False).sub("Experiment ", h)
    h = _rx(r"\b(stud(?:y|ies)|experiments?|pilots?)\s*(?:#|no\.?|number)\s*(?=[0-9])").sub(
        r"\1 ", h
    )
    for number, word in enumerate(_WORDS, 1):
        h = _rx(rf"\b(stud(?:y|ies)|experiments?|pilots?)\s+{word}\b").sub(rf"\1 {number}", h)
    for roman, number in _ROMAN.items():
        h = _rx(rf"\b((?i:stud(?:y|ies)|experiments?|pilots?))\s+{roman}(?=[a-b]?\b)", False).sub(
            rf"\1 {number}", h
        )
        # the later numbers of a list ("Experiments 1 and II")
        h = _rx(rf"(\b[0-9]\s*(?:,|and|&|-)\s*){roman}\b", False).sub(rf"\g<1>{number}", h)
    return str(h)


class _Named(NamedTuple):
    """The studies a header names, and the word it uses for them."""

    codes: tuple[str, ...] = ()
    word: str = ""


_PLAIN_NAME = {
    "pilot": r"pilot(?:\s+(?:study|experiment|test(?:ing)?|data))?",
    "pretest": r"pre-?(?:test(?:\s+(?:study|experiment))?|study)",
    "preliminary": r"preliminary\s+(?:study|experiment)",
    "main": r"main\s+(?:study|experiment)",
    "followup": r"follow-?up\s+(?:study|experiment)",
    "replication": r"replication\s+(?:study|experiment)",
}
_ONE = "[0-9]{1,2}[a-z]?"
_NAME = (
    r"\b(?:simulation\s+)?(?:pilot\s+)?(?:stud(?:y|ies)|experiments?|pilots?|simulations?)\s?"
    rf"{_ONE}(?:\s*(?:,|&|\band\b|-|–|—|\bto\b)\s*(?:and\s+)?"
    rf"(?:(?:stud(?:y|ies)|experiments?)\s?)?{_ONE})*"
)
_PART = (
    r"(?:general\s+|brief\s+|interim\s+|short\s+|preregistered\s+|pre-registered\s+)?"
    r"(?:materials?\s+and\s+methods?|methods?|results?|discussion|summary|overview|design|"
    r"procedure|findings|hypothes[ei]s|introduction|rationale|aims?|participants|"
    r"data\s+analys[ei]s|analys[ei]s|preregistration|conclusions?|power\s+analysis|sample)"
)
_LEAD = (
    rf"^(?:(?:studies|experiments)\s+)?(?:the\s+)?(?:{_PART}(?:\s*(?:,|and|&)\s*{_PART})*"
    r"\s*(?:[:.,(–—-]|\b(?:of|for|to|in)\b)?\s*(?:the\s+)?)?"
    r"(?:(?:online|lab|laboratory|field|preregistered|pre-registered|main|replication|conceptual"
    r"|direct|behaviou?ral|fmri|eeg)\s+)*$"
)
# a study of a cited paper ("Experiment 2 of Kosch et al. (2022)")
_CITED = r"^\s*,?\s*(?:of|in|from|by)\s+[A-Z][^.;()]{0,60}?(?:\bet al|\(?(?:19|20)[0-9]{2})"
_RANGE = r"[0-9]\s*(?:-|–|—|to\b)\s*(?:(?:stud(?:y|ies)|experiments?)\s?)?[0-9]"


@functools.lru_cache(maxsize=4096)
def _header_code(header: str) -> _Named:
    """The study a header names, as codes (``.study_header_code()``).

    The header names a study when the name stands at its start, after at most the name of a part
    ("Method Study 2", "Results of Experiment 1"), or at its end, in brackets or after a dash
    ("Method (Study 2)", "Results - Experiment 1").
    """
    h = _clean(header)
    if not h or len(h) > 200:
        return _Named()
    for code, name in _PLAIN_NAME.items():
        if _has(rf"^(?:the\s+)?{name}(?:\s+(?:methods?|results|discussion))?\s*(?:[:.–—-].*)?$", h):
            return _Named((code,), "plain")
    found = _rx(_NAME).search(h)
    if found is None:
        return _Named()
    before, after = h[: found.start()], h[found.end() :]
    at_end = _has(r"[(:–—-]\s*$", before) and _has(r"^\s*\)?\s*\.?$", after)
    if not (_has(_LEAD, before) or at_end) or _has(_CITED, after, ignore_case=False):
        return _Named()

    low = found.group().lower()
    kind = "sim" if "simulation" in low else "pilot" if "pilot" in low else "ex"
    ids = [(int(x.rstrip("abcdefghijklmnopqrstuvwxyz")), x.lstrip("0123456789")) for x in
           _rx(_ONE, False).findall(low)]  # fmt: skip
    if any(nr == 0 or nr > 30 for nr, _ in ids):
        return _Named()
    # a range between two plain numbers ("Studies 1-3")
    if (
        len(ids) == 2
        and not (ids[0][1] or ids[1][1])
        and 0 < ids[1][0] - ids[0][0] <= 8
        and _has(_RANGE, low)
    ):
        ids = [(nr, "") for nr in range(ids[0][0], ids[1][0] + 1)]
    # an overview or a comparison of several studies starts no study
    if len({nr for nr, _ in ids}) > 1 and (
        _has("overview|summary|compar|general|across|combined|pooled|meta", before)
        or _has(r"^\s*(?:compared|combined|pooled|together|taken together)", after)
    ):
        return _Named()
    codes = tuple(dict.fromkeys(f"{kind}{nr}{letter}" for nr, letter in ids))
    return _Named(codes, kind if kind != "ex" else "study" if "stud" in low else "experiment")


_NOT_A_NAME = (
    r"^(?:the|this|our|a|an)\s+(?:study|experiment)|\b(?:present|current|case|previous|prior"
    r"|future|pilot|original|overview|limitations|aims?|goals?|purpose|design|rationale|summary"
    r"|of|in|for|to|and)\b"
)


def _is_name(header: str) -> bool:
    """A header that names a study without a number (``.study_header_name()``).

    One to three words and then "study" or "experiment": "Tone detection experiment".
    """
    h = _rx(r"^(?:methods?|results|discussion)\s+").sub("", _clean(header), count=1)
    return _has(r"^(?:[A-Za-z][\w-]*\s+){1,4}(?:study|experiment)\.?$", h) and not _has(
        _NOT_A_NAME, h
    )


# Headers of sections about the whole paper (.study_header_general()).
_GENERAL = (
    r"^(?:general|overall|joint|combined|pooled|integrated|integrative)\s+"
    r"(?:discussion|methods?|procedure|results|conclusions?|analys[ei]s|summary|introduction)\b"
    r"|^(?:overview|summary)\s+of\s+(?:the\s+)?(?:present\s+|current\s+)?(?:studies|experiments|research)\b"
    r"|^the\s+(?:present|current)\s+(?:studies|research|experiments|work|investigation)\b"
    r"|\b(?:internal|mini|small-scale|within-paper|single-paper|pooled|combined|integrative)\s+(?:meta-?analy|analys)"
    r"|\bmeta-?analy\w+\s+(?:across|of)\s+(?:all\s+|the\s+)?(?:studies|experiments)\b"
    r"|\b(?:across|between|comparing|comparison\s+of)\s+(?:all\s+|the\s+)?(?:studies|experiments)\b"
    r"|\bcross-(?:experiment|study)\b"
    r"|^(?:references?|bibliography|acknowledge?ments?|funding|author\s+(?:note|contributions?)|"
    r"data\s+availability|open\s+practices\s+statement|declarations?|conflicts?\s+of|competing\s+interests?|"
    r"appendi(?:x|ces)|supplement(?:ary|al)?\b|notes?$|footnotes?$|constraints\s+on\s+generality)"
)
# Headers that close the paper only when no study follows them (.study_header_weak()).
_WEAK = (
    r"^(?:conclusions?|concluding\s+(?:remarks|comments)|limitations?|implications|"
    r"future\s+(?:directions|research|work)|strengths\s+and\s+limitations|"
    r"theoretical\s+implications|practical\s+implications|summary\s+and\s+conclusions?)\b"
)
_CLOSING = r"^(?:general\s+|overall\s+|interim\s+|brief\s+)?discussion\b|^summary\b|^conclusions?\b"
_ENDS = r"^(?:interim\s+|brief\s+|short\s+)?(?:discussion|conclusions?)\b"
_WHOLE = r"^(?:general|overall|joint)\s+(?:discussion|conclusions?)\b"
_PART_HEADER = (
    r"^(?:general\s+)?(?:materials?\s+and\s+methods?|methods?|results?|discussion|"
    r"results\s+and\s+discussion|participants|procedure|materials?|measures|design|"
    r"data\s+analys[ei]s|statistical\s+analys[ei]s|analys[ei]s)\.?$"
)
# a comparison of studies inside a study ("Experiments 1 and 2 compared")
_COMPARED = (
    r"\b(?:stud(?:y|ies)|experiments?)\s+[0-9]+[a-z]?\s*(?:,|and|&|vs\.?|versus|-|–)\s*"
    r"(?:(?:study|experiment)\s+)?[0-9]"
)


def _named_studies(headers: list[str], end: list[bool]) -> tuple[list[tuple[str, ...]], list[str]]:
    """The studies each header names, and the word it uses for them."""
    found = [_header_code(h) for h in headers]
    named, word = [f.codes for f in found], [f.word for f in found]
    # a paper that numbers studies and, inside them, experiments (or the other way round): the
    # word that comes first names the studies
    if "study" in word and "experiment" in word:
        inner = "experiment" if word.index("study") < word.index("experiment") else "study"
        named = [() if w == inner else c for c, w in zip(named, word, strict=True)]
    # a header in the end matter (an appendix) starts no study
    named = [() if e else c for c, e in zip(named, end, strict=True)]
    # studies with a name in place of a number ("Behavioral Experiment", "Registered Study"): two
    # or more such headers, in a paper without numbered studies, are the studies in their order
    if not {"study", "experiment"} & set(word):
        at = [i for i, h in enumerate(headers) if not end[i] and not named[i] and _is_name(h)]
        names = [_clean(headers[i]).lower() for i in at]
        # each name once: names that come back are parts of one study ("Lab experiment" and "Web
        # experiment" under each step of the method)
        if len(names) >= 2 and len(set(names)) == len(names):
            for number, i in enumerate(at, 1):
                named[i], word[i] = (f"ex{number}",), "name"
    # a pilot, a pretest or a main study is a study of its own only in a paper with two or more
    # studies; a follow-up or a replication implies a first one
    codes = {code for c in named for code in c}
    if len(codes) < 2 and not codes & {"followup", "replication"}:
        named = [() if w == "plain" else c for c, w in zip(named, word, strict=True)]
    return named, word


def _top_headers(headers: list[str], starts: list[bool], part: list[bool]) -> list[bool]:
    """Headers at the level of the study headers, which end a study.

    In capitals when the study headers are in capitals and other headers are not, or with a
    section number that is as short as theirs ("5 Discussion" after "4 Study 2").
    """
    top = [False] * len(headers)
    caps = [_has("[A-Z]", h, False) and not _has("[a-z]", h, False) for h in headers]
    if all(c for c, s in zip(caps, starts, strict=True) if s) and any(
        h and not c and not s for h, c, s in zip(headers, caps, starts, strict=True)
    ):
        top = [c and not s for c, s in zip(caps, starts, strict=True)]
    numbers = [_rx(r"^\s*[0-9]+(?:\.[0-9]+)*\.?(?=\s)", False).search(h) for h in headers]
    depth = [None if m is None else m.group().removesuffix(".").count(".") for m in numbers]
    of_studies = [d for d, s in zip(depth, starts, strict=True) if s and d is not None]
    if of_studies:
        least = min(of_studies)
        for i, d in enumerate(depth):
            if d is not None and not starts[i]:
                top[i] = top[i] or d < least or (least == 0 and d == 0 and not part[i])
    return top


def _number(code: str) -> int | None:
    found = _rx(r"^ex(\d+)", False).match(code)
    return None if found is None else int(found.group(1))


def _values(table: pd.DataFrame, column: str) -> list[Any]:
    """The values of a column with ``None`` where they are missing (or the column is)."""
    if column not in table:
        return [None] * len(table)
    return [None if pd.isna(v) else v for v in table[column].tolist()]


def _frame(section: pd.DataFrame, study: list[str | None], how: list[str]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "section_id": section["section_id"].reset_index(drop=True),
            "header": section["header"].reset_index(drop=True),
            "study": pd.Series(study, dtype="string"),
            "how": pd.Series(how, dtype="string"),
        }
    )


def study_sections(paper: Any) -> pd.DataFrame:
    """The study each section of a paper belongs to.

    Papers that report several studies give each study its own sections ("Study 1", "Experiment
    2: ...", "Method (Study 3)"). This function reads the section headers in the order of the
    paper and gives every section the code of the study it belongs to, in the codes of
    ``data_study_roster()`` (``ex1``, ``ex2a``, ``pilot1``), or a missing value when the section
    belongs to the paper as a whole (introduction, general discussion, references).

    A header that names a study starts that study, and the sections after it belong to it until
    another study starts or a header for the whole paper follows ("General Discussion",
    "Overview of the studies", "Internal meta-analysis", the references and the statements at
    the end). After the last study, a second discussion or a conclusion is for the whole paper. A
    header that only refers to a study ("Differences from Experiment 1", "Comparison of Study 1
    and Study 2") starts nothing. When no header names a study but the text names two or more, a
    paragraph that opens with the name of a study ("Experiment 2. Participants were ...") starts
    that study.

    Returns a table with one row per section: ``section_id``, ``header``, ``study`` (the code,
    several codes joined by ``+`` for a section that reports studies together, or missing) and
    ``how`` (``header``: the header names the study; ``inherit``: the section follows such a
    header; ``text``: a paragraph names the study; ``general``: a header for the whole paper;
    ``before``: before the first study; ``between``: after the discussion of one study and
    before the next study; ``implied``: the first study, which has no header of its own, before
    the header of the second; ``none``: the paper has no separate studies).

    Port of ``R/study-sections.R::study_sections()``.
    """
    from metacheck.papers.model import is_paper

    section = paper.section if is_paper(paper) else None
    if section is None or not len(section):
        return pd.DataFrame(
            {
                "section_id": pd.Series([], dtype="int64"),
                "header": pd.Series([], dtype="string"),
                "study": pd.Series([], dtype="string"),
                "how": pd.Series([], dtype="string"),
            }
        )
    headers = [as_str(h) or "" for h in _values(section, "header")]
    types = [as_str(t) or "" for t in _values(section, "section_type")]
    ids = _values(section, "section_id")
    n = len(headers)
    end = [t in _END_TYPES for t in types]
    named, word = _named_studies(headers, end)
    if not any(named):
        # no header names a study: read the opening words of the paragraphs
        by_text = _from_paragraphs(paper, ids)
        if by_text is None:
            return _frame(section, [None] * n, ["none"] * n)
        how = [
            "text" if s else "general" if any(by_text[:i]) else "before"
            for i, s in enumerate(by_text)
        ]
        return _frame(section, by_text, how)
    study, how = _walk(headers, end, named, word)
    _joint_ending(paper, headers, ids, named, study, how)
    _implied_first(types, named, word, study, how)
    _opened_by_text(_opening_codes(paper, ids), study, how)
    return _frame(section, study, how)


def _walk(
    headers: list[str], end: list[bool], named: list[tuple[str, ...]], word: list[str]
) -> tuple[list[str | None], list[str]]:
    """The study of each section, from the headers in their order."""
    n = len(headers)
    cleaned = [_clean(h) for h in headers]
    starts = [bool(c) for c in named]
    general = [e or _has(_GENERAL, c) for e, c in zip(end, cleaned, strict=True)]
    weak = [_has(_WEAK, c) for c in cleaned]
    closing = [_has(_CLOSING, c) for c in cleaned]
    ends = [_has(_ENDS, c) for c in cleaned]
    top = _top_headers(headers, starts, [_has(_PART_HEADER, c) for c in cleaned])
    numbered = bool({"study", "experiment"} & set(word))

    # a paper ordered by part, with the studies inside each part ("Method: Study 1, Study 2;
    # Results: Study 1, Study 2"): a study starts more than once (here: every study), and a
    # header of a part then belongs to no single study
    first_code = [c[0] if c else None for c in named]
    codes = [c for c in first_code if c]
    runs = [code for code, _ in itertools.groupby(codes)]
    by_part = len(runs) > 1 and all(times > 1 for times in Counter(runs).values())
    first_start, last_start = starts.index(True), n - 1 - starts[::-1].index(True)

    study: list[str | None] = [None] * n
    how = ["none"] * n
    current: str | None = None
    closed = False
    # the studies have a discussion each: then a discussion after the last study is its own
    own_discussion = False
    joint: tuple[str, ...] = ()
    member_part = False
    for i in range(n):
        after_first = i >= first_start
        # inside a numbered study, a pilot or a main study is a part of it
        if (
            starts[i]
            and word[i] == "plain"
            and numbered
            and current is not None
            and not closed
            and current not in _PLAIN
        ):
            study[i], how[i] = current, "inherit"
            continue
        # ordered by part: the header just before a new round of the studies ("Results" before a
        # second "Study 1") belongs to no single study
        if (
            by_part
            and not starts[i]
            and i + 1 < n
            and starts[i + 1]
            and first_code[i + 1] == codes[0]
            and codes[0] in first_code[: i + 1]
        ):
            current, how[i] = None, "general"
            continue
        if top[i] and not general[i] and (current is not None or after_first):
            if current is not None:
                current, closed = None, False
            how[i] = "general" if i > last_start else "between"
            continue
        # studies reported together and then one by one: a header of a part after the last of
        # them is again about all of them
        if (
            not starts[i]
            and len(joint) > 1
            and member_part
            and current in joint
            and _has(r"^(?:results|discussion)\b", cleaned[i])
        ):
            current = "+".join(joint)
        if not starts[i] and current is not None and not general[i] and _has(_COMPARED, cleaned[i]):
            how[i] = "general"
            continue
        if starts[i]:
            if len(named[i]) > 1:
                joint = named[i]
            elif named[i][0] not in joint:
                joint = ()
            else:
                # "Method: Experiment 1" is a part of the joint report; "Experiment 1: Ratings"
                # is a report of its own
                member_part = _has(
                    r"^(?:methods?|materials|participants|procedure|design)\b", cleaned[i]
                )
            current = "+".join(named[i])
            closed = ends[i] or _has(r"\b(?:discussion|conclusions?)\s*$", headers[i])
            study[i], how[i] = current, "header"
            continue
        if current is None:
            how[i] = (
                "before"
                if not after_first
                else "between"
                if how[max(0, i - 1)] == "between"
                else "general"
            )
            continue
        # a header for the whole paper ends the study; after the last study so do a conclusion,
        # the limitations and a second discussion
        second_discussion = (closing[i] and closed) or (
            ends[i] and not own_discussion and sum(starts) > 1 and len(set(codes)) > 1
        )
        if general[i] or (i > last_start and (weak[i] or second_discussion)):
            current, how[i] = None, "general"
            continue
        # after the discussion of a study, a section under another header stands between the
        # studies (the introduction to the next one)
        if closed and not closing[i] and i < last_start:
            how[i] = "between"
            continue
        if ends[i]:
            closed = own_discussion = True
        study[i], how[i] = current, "inherit"
    return study, how


def _joint_ending(
    paper: Any,
    headers: list[str],
    ids: list[Any],
    named: list[tuple[str, ...]],
    study: list[str | None],
    how: list[str],
) -> None:
    """Give the last discussion to the whole paper when it speaks about two or more studies.

    Only when it is the only discussion after the last study.
    """
    from metacheck.datacheck.files import _data_study_mentions

    cleaned = [_clean(h) for h in headers]
    last_start = max(i for i, c in enumerate(named) if c)
    tail = [
        i
        for i in range(last_start + 1, len(headers))
        if how[i] == "inherit" and _has(_CLOSING, cleaned[i])
    ]
    several = len({code for c in named for code in c}) > 1
    if not tail or not several or any(_has(_WHOLE, c) for c in cleaned) or paper.text is None:
        return
    text = [
        t
        for t, s in zip(_values(paper.text, "text"), _values(paper.text, "section_id"), strict=True)
        if s is not None and s == ids[tail[0]]
    ]
    if _data_study_mentions(text)["num"].nunique() > 1:
        for i in range(tail[0], len(headers)):
            if how[i] == "inherit":
                study[i], how[i] = None, "general"


def _implied_first(
    types: list[str],
    named: list[tuple[str, ...]],
    word: list[str],
    study: list[str | None],
    how: list[str],
) -> None:
    """The first study has no header of its own ("Method ... Experiment 2").

    It runs from the first method section to the header of the second study.
    """
    codes = {code for c in named for code in c}
    plain_second = (
        not {"study", "experiment"} & set(word)
        and bool(codes & {"followup", "replication"})
        and not codes & {"main", "ex1"}
    )
    numbers = {_number(code) for code in codes}
    if not (plain_second or (2 in numbers and 1 not in numbers)):
        return
    first_named = min(
        i
        for i, c in enumerate(named)
        if c and (c[0][:2] == "ex" or c[0] in ("followup", "replication"))
    )
    method = [i for i in range(first_named) if types[i] == "method" and how[i] == "before"]
    for i in range(method[0], first_named) if method else ():
        if how[i] == "before":
            study[i], how[i] = "main" if plain_second else "ex1", "implied"


def _opened_by_text(opens: list[str | None], study: list[str | None], how: list[str]) -> None:
    """The next study has no header of its own.

    It starts at the section whose first sentence opens with it ("For Study 3, the sample
    comprised ...").
    """
    n = len(study)
    i = 0
    while i < n:
        here, opened = study[i], opens[i]
        if how[i] == "inherit" and here and "+" not in here and opened:
            number, following = _number(here), _number(opened)
            # not when the next header that starts a study is the header of this one
            later = next((study[j] for j in range(i + 1, n) if how[j] == "header"), None)
            if number is not None and following == number + 1 and later != opened:
                while i < n and how[i] == "inherit" and study[i] == here:
                    study[i], how[i] = opened, "text"
                    i += 1
                continue
        i += 1


_OPENING = (
    r"^\s*(?:(?:In|For|During)\s+)?(?:Study|Experiment)\s?([0-9]{1,2}[a-z]?)\b"
    r"(?!\s*(?:and|&|,|to|-|–)\s*[0-9])"
)


def _opening_codes(paper: Any, ids: list[Any]) -> list[str | None]:
    """The study that the first sentence of each section opens with (``.study_opening_code()``)."""
    out: dict[Any, str] = {}
    if paper.text is None or not len(paper.text):
        return [None] * len(ids)
    seen = set()
    for section, text in zip(
        _values(paper.text, "section_id"), _values(paper.text, "text"), strict=True
    ):
        if section not in seen:
            seen.add(section)
            found = _rx(_OPENING).search(str(text)) if text is not None else None
            if found is not None:
                out[section] = "ex" + found.group(1).lower()
    return [out.get(i) for i in ids]


_PARAGRAPH = (
    r"^\s*((?:Study|Experiment|Pilot(?:\s+Study)?)\s?[0-9]{1,2}[a-z]?)(?=\s*(?:[.:]|–|—|$))"
)


def _from_paragraphs(paper: Any, ids: list[Any]) -> list[str | None] | None:
    """The study of each section from paragraphs that open with the name of a study.

    For a paper without headers that name a study ("Experiment 2.", "Study 1: Method"), or
    ``None`` when the text does not name two studies in this way. A section takes the study that
    the last such paragraph before or in it named (``.study_from_paragraphs()``).
    """
    from metacheck.datacheck.files import data_study_roster

    if paper.text is None or not len(paper.text):
        return None
    roster = data_study_roster(paper)
    if len(roster) < 2:
        return None
    seen = set()
    named: list[tuple[Any, str]] = []
    for section, paragraph, text in zip(
        _values(paper.text, "section_id"),
        _values(paper.text, "paragraph_id"),
        _values(paper.text, "text"),
        strict=True,
    ):
        if (section, paragraph) in seen:
            continue
        seen.add((section, paragraph))
        found = _rx(_PARAGRAPH, False).search(str(text)) if text is not None else None
        if found is not None:
            low = found.group(1).lower()
            code = ("pilot" if low.startswith("pilot") else "ex") + low.lstrip(
                "abcdefghijklmnopqrstuvwxyz \t\n"
            )
            if code in roster:
                named.append((section, code))
    # a list of the studies in one section says nothing about the sections
    first_sections = {code: section for section, code in reversed(named)}
    if len(first_sections) < 2 or len(set(first_sections.values())) < 2:
        return None
    return [
        next((code for at, code in reversed(named) if at is not None and at <= section), None)
        for section in ids
    ]


def study_paragraphs(paper: Any) -> pd.DataFrame:
    """The study each paragraph of a paper belongs to.

    Gives every paragraph the study of its section (see :func:`study_sections`). A paragraph in a
    section that belongs to no single study, or to several studies together, takes the study that
    the paragraph itself names when it names exactly one study of the paper ("For Experiment 2,
    the sample size was ...").

    Returns a table with one row per paragraph: ``section_id``, ``paragraph_id``, ``study`` (a
    code or missing) and ``how`` (the ``how`` of :func:`study_sections`, or ``mention`` when the
    paragraph names the study).

    Port of ``R/study-sections.R::study_paragraphs()``.
    """
    from metacheck.datacheck.files import _data_study_mentions, data_study_roster
    from metacheck.papers.model import is_paper

    text = paper.text if is_paper(paper) else None
    if text is None or not len(text):
        return pd.DataFrame(
            {
                "section_id": pd.Series([], dtype="int64"),
                "paragraph_id": pd.Series([], dtype="int64"),
                "study": pd.Series([], dtype="string"),
                "how": pd.Series([], dtype="string"),
            }
        )
    sections = study_sections(paper)
    of_section = dict(
        zip(
            _values(sections, "section_id"),
            zip(_values(sections, "study"), sections["how"].tolist(), strict=True),
            strict=True,
        )
    )
    paragraphs: dict[tuple[Any, Any], list[str]] = {}
    for section, paragraph, line in zip(
        _values(text, "section_id"),
        _values(text, "paragraph_id"),
        _values(text, "text"),
        strict=True,
    ):
        paragraphs.setdefault((section, paragraph), []).append(str(line or ""))
    roster = data_study_roster(paper)
    study: list[str | None] = []
    how: list[str] = []
    for (section, _), lines in paragraphs.items():
        code, reason = of_section.get(section, (None, "none"))
        if len(roster) > 1 and (code is None or "+" in code):
            found = _data_study_mentions(" ".join(lines))
            codes = {
                f"{'pilot' if w == 'pilot' else 'ex'}{number}{letter}"
                for w, number, letter in zip(
                    found["word"], found["num"], found["letter"], strict=True
                )
            } & set(roster)
            # in a joint section only one of its own studies counts
            if code is not None:
                codes &= set(code.split("+"))
            if len(codes) == 1:
                code, reason = codes.pop(), "mention"
        study.append(code)
        how.append(reason)
    first = ~text[["section_id", "paragraph_id"]].duplicated()
    out: pd.DataFrame = text.loc[first.to_numpy(), ["section_id", "paragraph_id"]].reset_index(
        drop=True
    )
    return out.assign(study=pd.Series(study, dtype="string"), how=pd.Series(how, dtype="string"))


_LABELS = {
    "pilot": "Pilot",
    "pretest": "Pretest",
    "preliminary": "Preliminary study",
    "main": "Main study",
    "followup": "Follow-up",
    "replication": "Replication",
    "sim": "Simulation",
    "ex": "Study",
}


def study_label(code: str) -> str:
    """A study code of :func:`study_sections` in words, for a report (``.study_label()``).

    "ex1" is "Study 1", "ex2a" is "Study 2a", "ex1a+ex1b" is "Studies 1a and 1b", "pilot1" is
    "Pilot 1", "sim2" is "Simulation 2". The paper's own word (study or experiment) is not kept in
    the code, so "Study" is used for both.
    """
    parts = code.split("+")
    if len(parts) > 1 and all(_number(p) is not None for p in parts):
        ids = [p.removeprefix("ex") for p in parts]
        return f"Studies {', '.join(ids[:-1])} and {ids[-1]}"
    labels = []
    for part in parts:
        digit = _rx(r"\d", False).search(part)
        at = digit.start() if digit else len(part)
        labels.append(f"{_LABELS.get(part[:at], part[:at])} {part[at:]}".strip())
    return " and ".join(labels)
