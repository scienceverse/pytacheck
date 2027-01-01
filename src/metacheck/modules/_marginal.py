"""The terms of the marginal module, and the sentences that deny them (port of ``R/mod-marginal.R``).

The terms were chosen by reading samples of sentences from 50,651 papers in 34 collections, and
are based on the blog post by Matthew Hankins. Many of his terms are left out, because they
mostly mean something else in papers ("weakly significant", "potentially significant") or
report a non-significant result as such ("fell short of significance").
"""

from __future__ import annotations

import functools
from typing import Any

from metacheck._r.regex import compile_r, grepl, gsub, sub

__all__ = ["marginal_denied", "marginal_flag", "marginal_pattern"]


def _p_follows() -> str:
    """The first p-value after a term is from .05 to .10 (``.marginal_p_follows()``).

    A p after a squared sign is that of a partial eta squared.
    """
    p = r"(?<!²)(?<!²\s)\bp(?:s|[-\s]*values?|[-_]?(?:adj|corr|fdr|fwe|bonf|holm|tukey))?\s*"
    any_p = p + r"(?:=|<|>|≤|≥|of|was)\s*0?\s?\.\s?\d"
    between = r"(?:0[6-9]\d*|05\d*[1-9]\d*|10*)(?!\d)"
    # not "* p < .10", which only explains a symbol
    no_star = r"(?<![*∗⁎†‡+#])(?<![*∗⁎†‡+#]\s)"
    # in the same sentence: a caption is one text, with the p-value of something else
    new_sentence = r"(?-i:(?:\w{4}|\))\.\s+[A-Z])"
    return (
        f"(?:(?!{any_p}|{new_sentence}).)*?{no_star}{p}"
        rf"(?:(?:=|≤|of|was)\s*0?\s?\.\s?(?:050*(?!\d)|{between})|<\s*0?\s?\.\s?{between})"
    )


@functools.cache
def marginal_pattern() -> str:
    """The pattern of all terms (``.marginal_pattern()``)."""
    stat = r"(?:statistical(?:ly)?[-\s]+)?"
    sig = r"(?:non-?|in)?signi(?:fi|ﬁ)can\w*"
    # words that can stand before "significance": "reach the conventional level of"
    level = (
        r"(?:(?:the|a|an|any|be|being|to|of|for|reach(?:ed|ing)?|achiev(?:e|ed|ing)"
        r"|attain(?:ed|ing)?|meet(?:ing)?|"
        r"conventional|traditional|standard|accepted|acceptable|usual|nominal|formal|two-tailed|"
        r"threshold|criterion|cut-?off|levels?|limits?|boundary|margin)\s+){0,6}"
    )
    near = "|".join(
        [
            r"\bclose\s+to(?=\s+(?:reaching|attaining|achieving|conventional|traditional|standard|the))",
            r"\bnear(?:ly|ing|ed|s)?",
            r"\b(?:verge|brink|cusp|edge|fringes?|margins?)\s+of",
            r"\bverg(?:ed|es|ing)\s+on",
            r"\b(?:just|narrowly|barely|slightly|closely|only)\s+(?:short\s+of|shy\s+of|miss(?:ed|es|ing)|"
            r"fail(?:ed|s|ing)|escaped|outside(?:\s+of)?|above|beyond)",
            r"(?:\bnot|n't)\s+quite",
        ]
    )
    # "significan..." has to follow the trigger word closely (#695, point 9): the pattern allowed
    # up to five words between them, so "approach is a significant contribution", "almost
    # certainly significant", "trends were significant" and "margins had significantly" were found
    words = [
        r"(?<!sub)marginal(?:ly)?[-\s]+(?:(?:above\s+the\s+threshold\s+for|failed\s+to\s+(?:be|reach)|"
        r"and\s+probably\s+not|short\s+of|or\s+not|or\s+non-?|but\s+not|and\s+not|above|below|over|"
        rf"under|outside|not)\s*)?(?:the\s+)?(?:levels?\s+of\s+)?{stat}(?:non-?)?significan\w*",
        # "(marginally) significant"
        r"\(marginal(?:ly)?\)\s+significan\w*",
        rf"\btrend(?:s|ed|ing)?\s+(?:towards?|to)\s+{stat}significan\w*",
        rf"\b(?:a|the)\s+trend\s+(?:of|for)\s+{stat}significan\w*",
        rf"\btrend(?:-|\s)?level\s+{stat}significan\w*",
        rf"\btrending[-\s]+(?:towards?\s+)?{stat}significan\w*",
        r"\bapproach(?:ed|ing)\s+(?:a\s+|the\s+)?(?:(?:conventional|nominal|genome-?wide|traditional)\s+)?"
        rf"(?:levels?\s+of\s+)?{stat}significan\w*",
        r"\bapproach(?:es)?\s+(?:(?:the\s+)?(?:conventional|nominal|traditional|standard|accepted)\s+"
        rf"(?:levels?\s+of\s+)?)?{stat}significance\b(?!\s+test)",
        # "approached, but did not reach, significance"
        r"\bapproach(?:e[ds]|ing)?,?\s+(?:or\s+reach(?:ed|ing)?|(?:but|yet|although|though|without)\s+[^.;]{0,30}?"
        rf"\b(?:reach|achiev|attain|me[et]t|cross|surpass)\w*),?\s+{level}{stat}significan\w*",
        rf"\bapproached,?\s+but\s+(?:was|were|did)?\s*not\s+{stat}significan\w*",
        rf"\bborderline[-\s]+(?:of\s+)?(?:the\s+)?{stat}(?:non-?)?significan\w*",
        rf"\bborder(?:ed|ing)?\s+(?:on|at|of|to)\s+(?:the\s+)?(?:level\s+of\s+)?{stat}significan\w*",
        rf"\bborder(?:ed|ing)\s+{stat}significance\b",
        rf"\balmost[-\s]+(?:reach(?:ed|ing)?\s+|achiev(?:ed|ing)\s+|attain(?:ed|ing)\s+)?{stat}significan\w*",
        rf"\bclose[-\s]+to[-\s]+(?:reaching\s+|achieving\s+|being\s+|be\s+)?(?:the\s+)?{stat}significan\w*",
        rf"(?:{near})[-\s]+{level}{stat}{sig}",
        # not "tended to be significantly larger"
        rf"\btend(?:ency|encies|ed|ing)\s+(?:towards?|to)\s+(?:be\s+)?{stat}significan(?:ce|t)\b(?=\s*[.,;()])",
        r"\bnon-?\s?significant\)?\s+(?:(?!linear|quadratic|cubic)\w+\s+)?"
        r"(?:trends?\s+(?:towards?|for|to|in\s+the)|tendenc(?:y|ies))\b",
        r"\bnon-?\s?significant\)?\s+trend\b",
        rf"\b(?:just|barely)\s+(?:not|non-?)\s*{stat}significan\w*",
        r"\bmarginally\s+(?:\w+ly\s+)?(?:associated|correlated|predict(?:s|ed|ing)?|interact(?:s|ed|ing)?|moderated|mediated)\b",
        # words of a statistical test, so that "marginal" does not mean "small"
        r"(?<!sub)(?<!average\s)\b(?:marginal|borderline)\s+(?:(?:two|three|four|[234])-way\s+)?"
        r"(?:main\s+effects?|simple\s+effects?|interactions?)\b(?!\s+components?)",
        r"\b(?:effects?|interactions?|differences?|contrasts?|correlations?|associations?)(?!\s+sizes?)\s+(?:\w+\s+){0,6}?"
        r"(?:was|were|being)\s+(?:(?:only|also|again|just|at\s+best|statistically)\s+)?"
        r"(?:marginal|borderline)\b(?!\s+(?:in|to|for|compared|given)\b)",
    ]
    # words that mean many other things ("marginal effect" in economics): only when the first
    # p-value after them is from .05 to .10
    with_p = [
        r"(?<!sub)(?<!average\s)\bmarginal(?:ly)?\b(?!\s*(?:=|(?:\([^)]*\)\s*)?and\s+conditional))"
        r"(?!\s+(?:means?|r2|r²|distributions?|likelihood|posterior|homogeneity|estimated\s+means?)\b)",
        r"\bborderline\b(?!\s+(?:personality|disorder|cases?|patients?))",
        # not a "linear trend" or a "trend over time" that is tested
        r"(?<!linear\s)(?<!quadratic\s)(?<!cubic\s)(?<!time\s)(?<!temporal\s)(?<!significant\s)(?<!general\s)"
        r"(?<!overall\s)(?<!for\s)\btrends?\b(?!\s+(?:analys|tests?|lines?|over|(?:was|were)\s+significant))",
        r"\btrend(?:ed|ing)\s+(?:towards?|to|in)\b",
        r"\btrending\b",
        r"\btrend[-\s]level\b",
        # not "their tendency to share", which is what was measured
        r"\btended\s+(?:to|towards?|for|\()",
        r"\b(?:a|only|slight|weak|clear|statistical|similar)\s+tendency\b(?!\s+(?:to|for|towards?)\b)",
        r"(?<!\bthe\s)(?<!\btheir\s)(?<!\bhis\s)(?<!\bher\s)(?<!\bits\s)(?<!\bour\s)(?<!['’]\s)"
        r"(?<!\bgeneral\s)(?<!\bgreater\s)\btendency\s+(?:to|towards?|for)\b",
        r"\b(?:was|show(?:ed|s)?)\s+the\s+tendency\s+(?:to|towards?|for)\b",
        r"\bmiss(?:ed|es)\s+(?:[\w-]+\s+){0,5}?significance\b",
    ]
    return "|".join([*words, f"(?:{'|'.join(with_p)}){_p_follows()}"])


def _rx(pattern: str) -> Any:
    return compile_r(pattern, ignore_case=True, perl=True)


def marginal_denied(text: str) -> bool:
    """Whether every term in a text is denied (``.marginal_denied()``).

    "No other effects approached significance", "was not even marginally significant".
    """
    found = list(_rx(marginal_pattern()).finditer(text))
    return bool(found) and all(
        _term_denied(text[: m.start()], m.group()) or _tend_not_sig(text, m.start()) for m in found
    )


# a term inside brackets is not denied by the words before the bracket, except in "no
# significant (or near-significant) effects"
_CLAUSE_START = (
    r"^.*(?:\((?!or\s)|[;:.,]\s|\b(?:but|although|though|however|while|whereas|except"
    r"|other\s+than|yet|only)\b)"
)
# "none of the interactions approached significance", not "effects that were not significant
# approached significance"
_NEARLY = (
    r"^(?:approach|clos|near|verg|brink|cusp|edge|fringe|margins?\s+of"
    r"|border\w*\s+(?:on|at|of|to)|almost)"
)
# not the name of a condition ("the no-task condition")
_NO = (
    r"\b(?:(?<!\bfor\s)(?<!\bthe\s)(?<!\ba\s)(?:none|no)(?!-)|neither|nor|never|nothing|nowhere"
    r"|without(?=\s+(?:\S+\s+){0,3}$)|fail(?:ed|s|ing)?\s+to|far\s+from)\b|"
    r"(?:(?<!\bor\s)\bnot|n['’]t)\b(?!\s+(?:only|just|merely|simply|(?:statistically\s+)?significant))"
)
# the other terms can follow a denial of something else ("there was no main effect and a
# marginally significant interaction")
_NOT_EVEN = (
    r"\b(?:not|not\s+even|none\s+(?:was|were)\s+even|or\s+even|never|no\s+longer|(?:no|not|neither)\b.{0,40}\b"
    r"significant\s+n?or)\s+$|\b(?:no|none|never|nor|neither)\b.{0,80}\beven\s+$|"
    r"\b(?:not|never|none|neither|nor|no|fail(?:ed|s|ing)?\s+to)\b.{0,60}\breach(?:ed|es|ing)?\s+"
    r"(?:the\s+)?(?:level\s+of\s+)?$|"
    r"\bno\s+longer\s+an?\s+$|"
    # "no reliable tendency to"
    r"\b(?:no|without|nor|neither)\s+(?:(?:an?|any|other|reliable|significant|clear|overall|consistent|further)\s+)*$"
)


def _term_denied(before: str, term: str) -> bool:
    """Whether the words before a term deny it, only looking at its own clause."""
    before = gsub(r"\([^()]*\)", "", before)
    clause = sub(_CLAUSE_START, "", before, ignore_case=True, perl=True)
    nearly = _rx(_NEARLY).search(term) is not None
    return (nearly and _rx(_NO).search(clause) is not None) or _rx(_NOT_EVEN).search(
        clause
    ) is not None


@functools.cache
def _tend_patterns() -> dict[str, Any]:
    sig = r"signi(?:fi|ﬁ)can\w*"
    not_sig = (
        r"(?:(?:not|n['’]t|never)\s+(?!only\b|differ)(?:(?!differ)[\w-]+\s+){0,6}?"
        rf"{sig}|fail(?:ed|s|ing)?\s+to\s+(?:[\w-]+\s+){{1,6}}?{sig}"
        rf"|(?:statistically\s+)?(?:non-?\s?|in){sig})"
    )
    # not "but no other effect was significant" or "but the effect of age was not"
    same = (
        r"(?:(?:it|they|this|these|that|the|such)\s+(?:(?!of\b|for\b|in\b|between\b|other\b)[\w-]+\s+){0,2}?)?"
        r"(?:(?:was|were|is|are|did|does|do|had|has|have|could)\s*)?"
    )
    # not "but non-significant by items", which is a second test
    second = r"(?!\s+(?:by|in|for|between)\b)"
    return {
        "tend": _rx(
            r"^(?:(?:a|only|slight|weak|clear|statistical|similar)\s+|(?:was|show(?:ed|s)?)\s+the\s+)?"
            r"tend(?:ed|ency)\b"
        ),
        # "tended towards significance", and a sentence that also calls it marginal
        "claim": _rx(
            r"^(?:\w+\s+){0,2}?tend\w*\s+(?:towards?|to)\s+(?:be\s+|but\b|a\s+)?"
            rf"(?:statistical(?:ly)?\s+)?(?:{sig}|(?<=but)\s)|"
            r"\b(?:marginal|borderline|approach(?:ed|ing)\b|near(?:ed|ly|ing)?\b|almost\b|verge\b"
            r"|not\s+quite\b)"
        ),
        "follows": _rx(
            r"^(?:(?!(?-i:(?:\w{4}|\))\.\s+[A-Z])).)*?\b(?:but|although|though|however|yet|albeit"
            rf"|which),?\s+{same}{not_sig}{second}"
        ),
        "precedes": _rx(
            rf"\b(?:although|though|while|albeit|but)\s+{same}{not_sig},?\s+(?:[\w-]+\s+){{0,6}}$"
        ),
        # "although women tended to score higher, this was not significant"
        "opposed": _rx(r"\b(?:although|though|while|whereas)\s[^.;,]*$"),
        "then": _rx(rf"^[^.;]*?,\s+(?=(?:this|these|the)\s){same}{not_sig}{second}"),
    }


def _tend_not_sig(text: str, at: int) -> bool:
    """Whether "tended to" or "tendency" at *at* only describes the means.

    "Women tended to score higher, but this was not significant": the term is followed (or
    directly preceded) by the statement that this same result was not significant.
    """
    before, after = text[:at], text[at:]
    rx = _tend_patterns()
    if rx["tend"].search(after) is None or rx["claim"].search(after) is not None:
        return False
    return (
        rx["follows"].search(after) is not None
        or rx["precedes"].search(before) is not None
        or (rx["opposed"].search(before) is not None and rx["then"].search(after) is not None)
    )


_FLAG_P = r"\bp(?:s|[-\s]*values?|[-_]?(?:adj|corr|fdr))?\s*"
_FLAG_EXACT = (
    _FLAG_P + r"(?:=|≤|of|was)\s*0?\s?\.\s?(?:050*(?!\d)|0[6-9]\d*|05\d*[1-9]\d*|10*(?!\d))"
)
_FLAG_BELOW = _FLAG_P + r"<\s*0?\s?\.\s?(?:0[6-9]|10)"


def marginal_flag(texts: list[str]) -> list[str]:
    """ "red" for a sentence that gives a p-value from .05 to .10, "yellow" for any other.

    Of the listed sentences that were read, 98% and 88% described a result as marginally
    significant (``.marginal_flag()``).
    """
    exact = grepl(_FLAG_EXACT, texts, ignore_case=True, perl=True)
    below = grepl(_FLAG_BELOW, texts, ignore_case=True, perl=True)
    return ["red" if e or b else "yellow" for e, b in zip(exact, below, strict=True)]
