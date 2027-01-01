"""Words of a power analysis: which paragraphs report one (port of ``R/mod-power.R``, part 1).

The search for paragraphs, and the points their wording gives them. Measured on 1,427 paragraphs
that were read and coded by hand, and on 558 paragraphs coded by Cristian Mesquida (see the
validation of the power module).
"""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from typing import Any

from metacheck._r.regex import compile_r, strsplit

__all__ = [
    "HEADER_SIGNS",
    "SIGNS",
    "WITH_RESULT",
    "fill",
    "has",
    "number_words",
    "numbers",
    "plain",
    "points",
    "rx",
    "sentences",
    "wide_pattern",
]


@functools.cache
def rx(pattern: str, ignore_case: bool = True) -> Any:
    """A compiled PCRE pattern, which ignores case as the rules do."""
    return compile_r(pattern, ignore_case=ignore_case, perl=True)


def has(pattern: str, text: str) -> bool:
    """Whether *pattern* is in *text*, in any case (``.power_has()``)."""
    return rx(pattern).search(text) is not None


def fill(pattern: str, **parts: str) -> str:
    """Put the named *parts* in the places of a pattern that are written as ``<name>``."""
    return re.sub(r"<([a-z_0-9]+)>", lambda m: parts.get(m.group(1), m.group()), pattern)


def numbers(pattern: str, text: str) -> list[float]:
    """The first group of every match of *pattern* in *text*, as numbers (``.power_numbers()``)."""
    found = (float(m.group(1).replace(",", "")) for m in rx(pattern).finditer(text))
    return list(dict.fromkeys(found))


# Paragraphs that may be about a power analysis: wider than the word "power", so that "a 95%
# chance of detecting an effect" is found as well. The points below decide which are kept.
_WIDE = (
    "power",
    r"sample[- ]sizes?\s+(?:\w+\s+){0,4}(?:calculat|determin|estimat|justif|plann|chosen|based|requir|need|rationale)",
    r"(?:calculat|determin|estimat|justif|plann|requir|need)\w*\s+(?:\w+\s+){0,4}sample[- ]sizes?",
    r"number\s+of\s+(?:participants|subjects|patients|observations)\s+(?:\w+\s+){0,4}(?:requir|need|determin|calculat|based)",
    r"1\s*[-−–]\s*(?:β|beta)",
    r"\b(?:β|beta)\s*=\s*0?\.[0-9]",
    r"type\s+(?:ii|2)\s+error",
    r"(?:chance|probability|likelihood)\s+(?:of|to)\s+detect",
    r"minim\w+\s+detectable",
    r"smallest\s+effect\s+size\s+of\s+interest",
    r"\bsesoi\b",
    r"simulation[- ]based\s+(?:sample|design)",
)


def wide_pattern() -> str:
    """The pattern of every paragraph that is looked at (``.power_wide_pattern()``)."""
    return "|".join(_WIDE)


# A power value printed with the result of a test, as statistics programs do ("F(2, 8) = 10.73, p
# = .010, partial eta squared = .573, power = .831"): observed, and so post hoc, power. A p value
# after a test statistic, or before an eta squared, must come first, so that "alpha = .05, power =
# .80" of an a priori analysis is not read as one.
WITH_RESULT = (
    r"(?:\b[Ft]\w{0,3}\s?\([\d., ]+\)\s?=[^()]{0,25}?\bp\s?[<=>]\s?0?\.\d+|\bp\s?[<=>]\s?0?\.\d+\s?,\s?(?:partial\s+)?(?:η|eta))"
    r"[^()]{0,40}?\bpower\s*(?:=|:|reached|was|of)\s*(?:0?\.\d+|\d{2}(?:\.\d+)?\s?%)"
)

_NUM = r"(?:0?\.\d+|\d+(?:\.\d+)?)"
# The signs of a reported power analysis, each with its points. A paragraph's points are the sum
# over the signs it shows. The points are the rounded weights of a regression on the hand-coded
# paragraphs.
_SIGNS = {
    # a power value close to the word power: "80% power", "power of .95" (any value: post-hoc and
    # sensitivity statements often report low power)
    "power_value_near": (
        4,
        (
            r"\bpower(?:ed)?\b[^.;]{0,45}?(?:\(|:|=|\bof\b|\bwas\b|\bis\b|\bat\b|>|≥|~|≈|\breached\b|\bremained\b|\bexceed\w*|\babove\b|\bhas\b|\bhad\b)"
            r"\s*(?:\w+\s+){0,2}?[(>~≈≥]?\s*(?:0?\.\d+(?!\d*\s*%)|\d{1,3}(?:\.\d+)?\s*(?:%|per\s?cent))"
            r"|\d{1,3}(?:\.\d+)?\s*(?:%|per\s?cent)\s*(?:\w+\s+){0,2}?(?:power|chance\s+(?:of|to)|probability\s+(?:of|to)|likelihood\s+(?:of|to))"
        ),
    ),
    "sensitivity": (
        3,
        r"sensitivity\s+(?:power\s+)?analys|sensitivity\s+power|minim\w+\s+detectable|smallest\s+(?:detectable\s+)?effect",
    ),
    "power_analysis": (
        3,
        r"power[- ](?:analys[ie]s|calculations?|computations?|estimat\w+|simulations?|considerations?)|\bpower\s+was\s+(?:calculated|computed|estimated|determined)",
    ),
    "posthoc": (3, r"post[- ]?hoc\s+power|observed\s+power|achieved\s+power|retrospective\s+power"),
    "power_with_result": (4, "<with_result_pattern>"),
    "power_value": (
        2,
        (
            r"\d{2}(?:\.\d+)?\s*%\s*(?:statistical\s+)?(?:power|chance\s+(?:of|to)\s+detect|probability\s+(?:of|to)\s+detect)"
            r"|power\s*(?:\([^)]{0,12}\)\s*)?(?:level\s*)?(?:=|of|was|at|is|to|set\s+(?:at|to)|:|>|≥|above|greater\s+than|exceed\w*)\s*(?:at\s+least\s+|approximately\s+|about\s+)?(?:0?\.\d+|\d{2}(?:\.\d+)?\s*%)"
            r"|1\s*[-−–]\s*(?:β|beta)"
        ),
    ),
    "detect": (2, r"to\s+detect|detecting|detectable|detection\s+of\s+(?:an?|the)\s+effect"),
    "carried_out": (
        2,
        (
            r"(?:conducted|performed|ran|run|carried\s+out|computed|calculated|used|using)\s+(?:\w+\s+){0,4}?(?:power|sample[- ]size|simulation)"
            r"|(?:power|sample[- ]size)\s+(?:analys[ie]s|calculations?)\s+(?:\([^)]*\)\s+)?(?:was|were)\s+(?:conducted|performed|run|carried|used|based)"
            r"|(?:analys[ie]s|calculations?|simulations?)\s+(?:\w+\s+){0,3}?(?:indicated|showed|revealed|suggested|determined|yielded)"
        ),
    ),
    "sample_value": (
        2,
        r"\bN\s*=\s*\d|\bn\s*=\s*\d|\d[\d,]*\s+(?:\w+[- ]){0,2}?(?:participants?|subjects?|children|students?|adults?|patients?|respondents?|individuals?|observations|dyads|pairs|athletes|players|dogs|animals)",
    ),
    "software": (
        2,
        r"\bg\s?[*∗-]?\s?power|\bpwr\b|\bsimr\b|superpower|webpower|\bpangea\b|sempower|mixedpower|morepower|\bfaux\b|\bPASS\s+\d|nquery|glimmpse|powerlmm|longpower|\bsimglm\b|pwrss|\bpower\.t\.test",
    ),
    "software_authors": (
        2,
        r"faul\s|erdfelder|champely|green\s*(?:&|and)\s*macleod|lakens\s*(?:&|and)\s*caldwell|westfall",
    ),
    "effect_words": (
        1,
        r"effect\s+sizes?|(?:small|medium|moderate|large)(?:[- ]to[- ](?:medium|moderate|large))?[- ](?:sized\s+)?effects?|sized?\s+effects?|cohen",
    ),
    "effect_value": (
        1,
        (
            r"(?:\bd[zs]?|\bf\s?(?:2|²)?|\bg|\br|ρ|η\s?p?\s?(?:2|²)?|\bR\s?(?:2|²)|\bOR|\bHR|ω\s?(?:2|²)?|δ)\s*(?:=|of|>|≥)\s*[-−]?\s?"
            "<num>"
        ),
    ),
    "alpha": (
        1,
        (
            r"(?:\balpha|α|significance\s+level|type\s+I\s+error)\s*(?:level|error|rate)?\s*(?:\(α\)\s*)?(?:(?:is|was|were)\s+)?(?:=|of|at|set\s+(?:at|to)|:)?\s*"
            "<num>"
        ),
    ),
    "sample_needed": (
        1,
        (
            r"(?:required|needed|necessary|minimum|minimal|sufficient|adequate|target(?:ed)?|planned)\s+(?:\w+\s+){0,2}?(?:sample|\bN\b|number\s+of|participants)"
            r"|(?:participants?|subjects?|sample\s+size|observations)\s+(?:\w+\s+){0,3}?(?:(?:was|were|is|are|would\s+be)\s+)?(?:required|needed|necessary|sufficient)"
            r"|(?:would|will)\s+(?:need|require)|we\s+(?:needed|required|aimed|planned)"
        ),
    ),
    "assumption": (
        1,
        r"given\s+(?:our|the|this|an?)|assuming|based\s+on\s+(?:an?|the|our|previous|prior|pilot)|expected\s+effect|pilot",
    ),
    # signs against: text about power that is not the study's own analysis
    "teaching": (
        -1,
        r"\byou(?:r)?\b|imagine|suppose|for\s+example|for\s+instance|researchers?\b|respondents?\s+(?:indicated|reported|said)|rule[s]?\s+of\s+thumb|guidelines?\s+suggest|in\s+general|typical(?:ly)?\b|\bstudies\b|\bpapers\b|\bfield\b",
    ),
    "other_studies": (
        -1,
        (
            r"(?:original|previous|prior|earlier|past|published|many|most|these|those|included|primary)\s+(?:stud(?:y|ies)|research|work|experiments?|findings)\s+(?:\w+\s+){0,4}?(?:power|underpower|sample)"
            r"|replications?\s+(?:had|have|were)|median\s+power|average\s+power|power\s+of\s+(?:the\s+)?(?:original|previous|prior|included|primary|published)|literature|meta[- ]analy"
        ),
    ),
    "other_power": (
        -2,
        (
            r"power\s+output|peak\s+power|mean\s+power|muscle|\bwatts?\b|\d\s?W\b|\bHz\b|spectral|band\s+power|theta|gamma|\beeg\b|oscillat|power\s+spectr|jump|sprint|cycling|torque"
            r"|power\s+law|explanatory\s+power|predictive\s+power|discriminat\w+\s+power|purchasing\s+power|computing\s+power|processing\s+power|social\s+power|sense\s+of\s+power"
            r"|power\s+(?:pos|condition|prime|manipulation|holders?|differen|relation|dynamic|distance|structure)|(?:high|low)[- ]power\s+(?:participants|condition|group|individuals|role)|powerful|powerless|political\s+power|in\s+power\b"
        ),
    ),
    "replication": (
        -2,
        r"original\s+(?:stud(?:y|ies)|effects?|authors?|findings?|experiments?|samples?|results?|analys[ie]s)|small[- ]telescopes?|33\s?%\s+power|replication\s+(?:stud(?:y|ies)|attempts?|projects?|success|rates?)|replications\b|replicab",
    ),
}
SIGNS = {
    name: (n, fill(pattern, num=_NUM, with_result_pattern=WITH_RESULT))
    for name, (n, pattern) in _SIGNS.items()
}

# signs in the heading of the paragraph's section
HEADER_SIGNS = (
    (1, r"power|sample\s+size|participants|sampling|sample$|subjects"),
    (1, "method|participant|sample|design|procedure|subject|power|statistic|analys|material|data"),
)


def points(text: str, header: str | None) -> int:
    """How strongely the wording of a paragraph says that it reports a power analysis.

    Of the study itself: text about other studies and about other kinds of power loses points
    (``.power_points()``).
    """
    text = squeeze(text)
    total = sum(n for n, pattern in SIGNS.values() if has(pattern, text))
    return total + sum(n for n, pattern in HEADER_SIGNS if has(pattern, header or ""))


def squeeze(text: str) -> str:
    """Runs of white space as one space."""
    return re.sub(r"[ \t\n\r\f\v]+", " ", text)


# Letters of mathematical type (the italic d, z, alpha and beta that some publishers use in
# formulas) as plain letters.
_ITALIC = {
    **{0x1D434 + i: chr(ord("A") + i) for i in range(26)},
    **{0x1D44E + i: chr(ord("a") + i) for i in range(26) if i != 7},
    **dict(zip((0x1D6FC, 0x1D6FD, 0x1D6FF, 0x1D702, 0x1D70C), "αβδηρ", strict=True)),
}
# letters that look like eta and are printed for it, the typographic minus sign and the dash
_LOOKALIKE = {**dict.fromkeys(map(ord, "ƞɳŋ"), "η"), ord("−"): "-", ord("–"): "-"}


def plain(text: str) -> str:
    """Mathematical letters as plain letters, and dashes and minus signs as a hyphen.

    So that one pattern reads all of them (``.power_plain()``).
    """
    text = text.translate(_ITALIC)
    # the German sharp s, printed for beta: "1 - ß = 0.8"
    text = rx("(?<![A-Za-zÀ-ɏ])ß(?![A-Za-zÀ-ɏ])", False).sub("β", text)
    return text.translate(_LOOKALIKE)


def sentences(text: str) -> list[str]:
    """The sentences of a paragraph (``.power_sentences()``).

    The full stop of "et al.", "e.g.", "i.e.", "vs." and "cf." does not end a sentence.
    """
    split = strsplit(
        text,
        r"(?<=[.!?])(?<!et al\.)(?<!e\.g\.)(?<!i\.e\.)(?<!vs\.)(?<!cf\.)\s+(?=[A-Z(])",
        perl=True,
    )
    return [s.strip(" \t\r\n") for s in split]


_ONES = dict(
    zip(
        ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"],
        range(1, 20),
        strict=True,
    )
)
_TENS = dict(
    zip(
        ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"],
        range(20, 100, 10),
        strict=True,
    )
)
_DIGIT = "|".join(list(_ONES)[:9])
_SMALL = f"(?:(?:{'|'.join(_TENS)})(?:[- ](?:{_DIGIT}))?|{'|'.join(reversed(_ONES))})"
_NUMBER_WORD = rf"\b(?:(?:{_DIGIT}|a)\s+hundred(?:\s+(?:and\s+)?{_SMALL})?|{_SMALL})\b"


def number_words(text: str) -> str:
    """Whole numbers written as words, from four to nine hundred ninety-nine, as digits.

    "twenty-four participants", "one hundred thirty-nine students". "one", "two" and "three" stay
    words: "one-tailed", "two groups" (``.power_number_words()``).
    """

    def digits(m: Any) -> str:
        total = 0
        for word in re.split("[- ]+", m.group().lower()):
            if word == "hundred":
                total = max(total, 1) * 100
            else:
                total += _ONES.get(word, 0) + _TENS.get(word, 0)
        return str(total) if total >= 4 else m.group()

    return rx(_NUMBER_WORD).sub(digits, text)


def one(values: Sequence[float]) -> float | None:
    """The one value, or ``None`` when the text gives none or more than one."""
    return values[0] if len(values) == 1 else None
