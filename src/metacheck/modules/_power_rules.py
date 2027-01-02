"""What rules read in a paragraph about a power analysis (port of ``R/mod-power.R``, part 3).

The sample size, the statistical test, the type of the analysis and the software; and the table of
power analyses, with and without the answers of a language model.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple

import pandas as pd

from metacheck._r.regex import strsplit
from metacheck._values import as_float, as_str
from metacheck.modules._power import (
    _POWER_TEST_RULES,
    _power_canonical,
    _power_software_rules,
)
from metacheck.modules._power_labels import values
from metacheck.modules._power_text import (
    WITH_RESULT,
    fill,
    has,
    number_words,
    numbers,
    one,
    plain,
    rx,
    sentences,
)

__all__ = ["apply_rules", "rule_n", "rule_software", "rule_test", "rule_type", "rules_table"]

# ---------------------------------------------------------------------------
# the sample size
# ---------------------------------------------------------------------------

_UNIT = r"(?:participants?|subjects?|people|persons?|individuals?|children|students?|adults?|patients?|respondents?|observations?|infants?|volunteers?|athletes?|players?|dyads?|pairs?|couples?|cases?|animals?|mice|rats|dogs|women|men|workers|users|teachers|employees|trials|data\s?points|samples|completers?|data\s?sets|responses|surveys|runners?|undergraduates?|adolescents?|girls|boys|speakers?|raters?|learners?|caregivers?|parents?|families|twins|females|males|controls|carriers|recruits|members|listeners?|readers?|drivers?|nurses?|clients?|veterans?|smokers?|pupils?)"
_INT = r"(\d{1,3}(?:,\d{3})+|\d{1,6})(?![\d.,]*\d|\s*%)"
_PER = r"(?:per|in\s+each|for\s+each|each)\s+(?:\w+[- ]){0,2}?(?:group|condition|cell|arm|sample|experiment|study|cohort|block|sex|gender|site|country|lab|class|level|age)|per\s+(?:group|condition|cell|arm)|/\s?group|\bn\s*=\s*\d+\s+(?:per|each)|\beach\s+group"
# "26 individuals per between-subjects cell would be sufficient"
_PER_UNIT = r"(?:\s+(?:per|in\s+each|for\s+each)\s+[\w-]+(?:\s+[\w-]+)?)?"
_ABOUT = r"(?:at\s+least\s+|approximately\s+|about\s+|around\s+|roughly\s+|a\s+minimum\s+(?:number\s+|sample\s+)?of\s+|a\s+total\s+(?:number\s+)?of\s+|only\s+|minimally\s+|~\s*)?"
# a number of extra, recruited or excluded participants is not the sample size
_SKIP = r"(?:additional|another|extra|more|further|recruited|excluded|oversampl\w+|dropped|removed|invited|enrolled)\s+(?:\w+\s+){0,2}?$"
_GIVES = r"(?:(?:would|will|was|were|are|is|to)\s+(?:be\s+)?(?:required|needed|necessary|sufficient|enough|provide|give|yield|achieve|have|allow|afford|permit|enable|offer|ensure)|(?:provide[sd]?|gives?|gave|yield(?:s|ed)?|afford(?:s|ed)?|ha[sd]|allow(?:s|ed)?|permit(?:s|ted)?|enable[sd]?|achieve[sd]?|offer(?:s|ed)?|ensure[sd]?)\s)"
# "participants were required to complete two sessions" is not a sample size
_NEEDED = r"(?:(?:would|will)\s+(?:be\s+)?(?:considered\s+)?(?:required|needed|necessary|sufficient|enough|suffice)|(?:had\s+to|must|should)\s+be\s+(?:tested|recruited|included|collected)|(?:was|were)\s+(?:determined|deemed|considered)\s+(?:to\s+be\s+)?(?:needed|required|necessary|sufficient|adequate|appropriate)|(?:was|were|are|is)\s+(?:required|needed|necessary|sufficient|essential|estimated)(?!\s+to\s+(?!detect|achieve|reach|obtain|have|ensure|provide|yield|find|observe|test|power)\w))"
_KIND = "(?:required|needed|necessary|minimum|minimal|estimated|projected|calculated|target(?:ed)?|planned|suggested|recommended)"
_N_STRONG = (
    (
        "<kind>"
        r"\s+(?:total\s+|final\s+|required\s+|minimum\s+)?(?:sample\s+size|sample|size|N\b|number\s+of\s+"
        "<unit>"
        r")\s*(?:[\w.%]+\s+){0,8}?(?:of|=|was|is|:|would\s+be|to\s+be|equal\s+to|\()\s*(?:(?:therefore\s+|thus\s+)?(?:estimated|calculated|computed|determined)\s+(?:in|as|at|to\s+be)\s+)?"
        r"<about>(?:N\s*[=>≥]\s*)?<int>"
    ),
    # "sample size required = 10", "an N of 809 would be required" and with what it is needed for
    # in between: "the sample size needed to achieve the predicted effect was approximately 24"
    (
        r"sample\s+size\s+(?:required|needed)(?:\s+(?:to|for)\s+(?:[^.;]|\.\d){1,120}?)?\s*(?:=|:|was|is|would\s+be)\s*"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
    # "which required a minimum of 15 participants", "requires a sample of N = 351", "indicated a
    # requirement of 45 participants"
    (
        r"\brequir(?:e|es|ed|ing)\s+(?:an?\s+|the\s+)?(?:total\s+|minimum\s+|minimal\s+)?sample(?:\s+size)?\s+of\s+"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
    (
        r"(?:which|this|that|it|calculation|analys[ie]s|test|effect)\s+(?:would\s+|will\s+)?requir(?:e|es|ed)\s+"
        r"<about><int>\s+(?:\w+[- ]){0,2}?<unit>"
    ),
    r"requirement\s+of\s+<about><int>",
    # "we needed a sample size of 90 participants", "we would need to recruit 273 participants",
    # "we should recruit 310 participants"
    (
        r"\b(?:we|one)\s+(?:would\s+|will\s+|should\s+)?need(?:ed)?\s+(?:to\s+(?:collect|recruit|test|include)\s+)?(?:a\s+(?:total\s+|minimum\s+)?sample\s+(?:size\s+)?of\s+)?"
        r"<about>(?:N\s*=\s*)?<int>(?=\s+(?:(?:\w+[- ]){0,2}?<unit>"
        r"|per\b|in\s+each|to\b|for\b)|\s*[.,;(])"
    ),
    (
        r"\bwe\s+should\s+(?:recruit|collect|test|include)\s+<about><int>\s+(?:\w+[- ]){0,2}?"
        "<unit>"
    ),
    # "the total sample size suggested was n = 115", "requiring 64 participants", "the analysis
    # gave as output a sample size of 15"
    (
        r"sample\s+size\s+(?:suggested|estimated|calculated|recommended|indicated)\s+(?:was|is)\s+"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
    r"\brequiring\s+<about><int>\s+(?:\w+[- ]){0,2}?<unit>",
    (
        r"(?:gave|returned|produced)\s+(?:as\s+(?:an?\s+)?(?:output|result)\s+)?a\s+(?:\w+\s+){0,2}?sample(?:\s+size)?\s+of\s+"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
    r"calculated?\s+(?:the|a)\s+sample\s+size\s+of\s+<about><int>",
    # what it is needed for stands between: "the required sample size to achieve 90% power with
    # equivalence bounds of -.20 and .20 is 267"
    (
        "<kind>"
        r"\s+(?:total\s+|required\s+|minimum\s+)?(?:sub)?sample\s+size\s+(?:to|for)\s+(?:[^.;]|\.\d){1,160}?\s(?:was|is|would\s+be)\s+"
        r"<about>(?:N\s*=\s*)?<int>(?=\s*(?:[.,;(]|$)|\s+<unit>)"
    ),
    # "a total sample size of 236 would be required", "a sample size of 19 participants was deemed
    # appropriate"
    (
        r"sample\s+(?:size\s+)?of\s+<about>(?:N\s*=\s*)?<int>\s+(?:(?:\w+[- ]){0,2}?<unit>"
        r"<per_unit>\s+)?(?:\([^)]*\)\s+)?<needed>"
    ),
    # "our target, based on a priori power analyses, was 35", "until the target number (160) was
    # reached", "the sample should include approximately 34 participants"
    r"\btarget(?:\s+sample(?:\s+size)?)?,[^.;]{0,60}?,\s+(?:was|is)\s+<about><int>",
    r"(?:target|required|planned)\s+number\s*\(\s*<int>\s*\)",
    (
        r"sample\s+(?:size\s+)?(?:\([^)]*\)\s+)?(?:should|must|needed\s+to|had\s+to|would\s+need\s+to)\s+(?:include|comprise|consist\s+of|contain|be)\s+"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
    r"\ban?\s+N\s+of\s+<int>\s+<needed>",
    # the analysis gave the number: "which suggested the total sample size of 1046", "indicated a
    # sample of 64", "resulting in a total sample size of 172", "indicating 28 participants",
    # "yielding n = 34"
    (
        r"(?:indicat|suggest|reveal|recommend|yield|result)(?:ed|ing|s)\s+(?:in\s+|to\s+)?(?:that\s+)?(?:an?\s+|the\s+)?(?:\w+\s+){0,2}?sample(?:\s+size)?\s+of\s+"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
    r"(?:indicat|suggest|reveal|recommend|yield)ing\s+<about><int>\s+(?:\w+[- ]){0,2}?<unit>",
    r"(?:yield(?:ed|ing|s)|result(?:ed|ing|s)\s+in)\s+(?:to\s+)?(?:an?\s+)?N\s*=\s*<int>",
    (
        r"\bwe\s+needed\s+(?:to\s+(?:collect|recruit|test|include)\s+)?<about><int>"
        r"\s+(?:\w+[- ]){0,2}?<unit>"
    ),
    (
        r"\b(?:study|analysis|design|experiment)\s+required\s+<about><int>\s+(?:\w+[- ]){0,2}?"
        "<unit>"
    ),
    (
        r"(?:indicated|suggested|showed|revealed|determined|estimated|recommended|yielded|calculated)\s+(?:that\s+)?(?:we\s+(?:would\s+)?(?:need(?:ed)?|required?)\s+(?:to\s+(?:collect|recruit|test|include)\s+)?)?"
        r"<about>(?:a\s+(?:total\s+|minimum\s+|target\s+)?(?:sample\s+(?:size\s+)?)?of\s+)?<about>"
        r"(?:N\s*=\s*)?<int>\s+(?:\w+[- ]){0,2}?<unit>"
    ),
    (
        r"sample\s+(?:size\s+)?of\s+<about>(?:N\s*=\s*)?<int>\s+(?:(?:\w+[- ]){0,2}?<unit>"
        "<per_unit>"
        r"\s+)?(?:\([^)]*\)\s+)?(?:was|is|were)\s+(?:suggested|determined|required|needed|calculated|selected|chosen|estimated|recommended|sufficient|adequate|considered\s+(?:adequate|sufficient)|found\s+to\s+be|predetermined)"
    ),
    r"\b<about><int>\s+(?:\w+[- ]){0,2}?<unit><per_unit>\s+(?:\([^)]*\)\s+)?<needed>",
    (
        r"(?:would|will)\s+(?:require|need)\s+(?:a\s+(?:total\s+|minimum\s+)?sample\s+(?:size\s+)?of\s+)?"
        r"<about><int>\s+(?:\w+[- ]){0,2}?<unit>"
    ),
    (
        r"(?:indicated|suggested|showed|revealed|determined|estimated|recommended|yielded|calculated)\s+(?:that\s+)?an?\s+(?:\w+\s+){0,2}?sample(?:\s+size)?\s+of\s+"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
)
_N_WEAK = (
    # "with the final sample size of 17, the study could detect ..."
    (
        r"(?:final|given|current|obtained|actual|achieved|available|analysis|analytic|effective|proposed|planned)\s+(?:effective\s+|analysis\s+)?(?:sample(?:\s+size)?|(?<=proposed\s|planned\s)N\b)\s*(?:of|was|=|:)?\s*\(?(?:N\s*=\s*)?"
        r"<int>(?![\d.,]*\d)(?!\s*%)"
    ),
    # "a sample size of 40 in each group would enable us to", "is about 0.88 when N = 600",
    # "(based on alpha = .05, df = 34, and N = 162)"
    r"sample\s+(?:size\s+)?of\s+<about>(?:N\s*=\s*)?<int>\s+(?:per|in\s+each)\s+\w+\s+<gives>",
    r"\b(?:when|at|given)\s+N\s*=\s*<int>",
    r"\((?:[^()]{0,80}?(?:alpha|α|power|β)[^()]{0,80}[,;]\s*)and\s+N\s*=\s*<int>\s*\)",
    (
        r"sample\s+(?:size\s+)?of\s+<about>(?:N\s*=\s*)?<int>\s+(?:\w+[- ]){0,2}?(?:<unit>"
        r"\s+)?(?:\([^)]*\)\s+)?<gives_notare>"
    ),
    r"\b<about><int>\s+(?:\w+[- ]){0,2}?<unit><per_unit>\s+(?:\([^)]*\)\s+)?<gives2>",
    r"\bN\s*=\s*<int>\s*,?\s+(?:\w+\s+){0,1}?<gives2>",
    r"\bwith\s+(?:a\s+(?:total\s+)?sample\s+(?:size\s+)?of\s+|N\s*=\s*)<int>",
    # "given a power of .80, a total sample size of 382 students, and ..."
    r"\btotal\s+sample(?:\s+size)?\s+of\s+<about>(?:N\s*=\s*)?<int>",
    # in a list of the values of the analysis: "(n = 324, alpha = .05, 1 - beta = 0.90)"
    r"\((?:[^()]{0,60}[,;]\s*)?N\s*=\s*<int>\s*[,;][^()]{0,60}?(?:alpha|α|power|β)",
    r"\((?:[^()]{0,60}?(?:alpha|α|power|β)[^()]{0,60}[,;]\s*)N\s*=\s*<int>\s*[,;)]",
    r"\bwith\s+<about><int>\s+(?:\w+[- ]){0,2}?<unit>",
    # "sample size = 505", "a sample size of 35 could detect the effects", "given the sample size
    # (N = 152)"
    r"sample\s+size\s*=\s*<int>",
    (
        r"sample\s+(?:size\s+)?of\s+<about>(?:N\s*=\s*)?<int>\s+(?:(?:\w+[- ]){0,2}?<unit>"
        r"\s+)?(?:could|can|would|will)\s+(?:reliably\s+)?detect"
    ),
    (
        r"(?:given|with)\s+(?:the|our|this|a)\s+(?:\w+\s+){0,2}?sample\s+sizes?\s+(?:of\s+(?:\w+\s+){1,3}?)?\(\s*N\s*=\s*"
        "<int>"
    ),
    (
        r"(?:aimed|planned|intended|preregistered|pre-registered|goal\s+was|aim\s+was(?:\s+set)?|sought|attempted|decided|targeted)\s+(?:to\s+(?:recruit|collect|test|achieve|enrol+|include|sample)\s+|for\s+)?(?:data\s+from\s+)?(?:an?\s+)?(?:\w+\s+){0,2}?(?:sample\s+(?:size\s+)?of\s+|target\s+of\s+)?"
        r"<about>(?:N\s*=\s*)?<int>(?:\s+(?:\w+[- ]){0,2}?<unit>|\s+(?:in\s+order\s+)?to\s+detect)"
    ),
)
_N_TOTAL = (
    r"\(<about>(?:N\s*=\s*)?<int>\s+(?:in\s+)?total\)",
    (
        r"total\s+(?:of|sample\s+(?:size\s+)?(?:of|=))\s*<about>(?:N\s*=\s*)?<int>"
        r"\s+(?:\w+[- ]){0,2}?<unit>"
    ),
    r"<int>\s+<unit>\s+(?:in\s+)?total\b",
    r"total\s+N\s*=\s*<int>",
    # "a minimum of 100 participants (50 per group)"
    (
        r"<int>\s+(?:\w+[- ]){0,2}?<unit>"
        r"\s+\(\s*(?:i\.e\.,?\s*)?(?:n\s*=\s*)?\d+\s+(?:per|in\s+each|each)\b"
    ),
    r"\((?:total\s+)?N\s*=\s*<int>\)",
    r"yielding\s+a\s+total\s+sample(?:\s+size)?\s+of\s+<int>",
    r"\(total\s+(?:of\s+)?<int>(?:\s+<unit>)?\)",
)


def _patterns(*patterns: str) -> tuple[str, ...]:
    parts = {
        "unit": _UNIT,
        "int": _INT,
        "per_unit": _PER_UNIT,
        "about": _ABOUT,
        "gives": _GIVES,
        "gives2": _GIVES.replace("|ha[sd]", "", 1),
        "gives_notare": _GIVES.replace("|are", "", 1),
        "needed": _NEEDED,
        "kind": _KIND,
    }
    return tuple(fill(p, **parts) for p in patterns)


_STRONG = _patterns(*_N_STRONG)
_WEAK = _patterns(*_N_WEAK)
_TOTAL = _patterns(*_N_TOTAL)
(_FINAL, _THIS_SAMPLE) = _patterns(
    (
        r"final\s+(?:\w+\s+){0,3}?(?:sample|data\s?set)\s+(?:\w+\s+){0,4}?(?:of|was|=|\()\s*(?:N\s*=\s*)?"
        "<int>"
    ),
    (
        r"(?:this|our)\s+(?:sample\s+size|number|sample)\s+(?:\([^)]*\)\s+)?(?:\w+\s+){0,4}?(?:(?:was|were|is)\s+(?:determined|defined|chosen|selected|based|calculated|decided|set)|"
        "<gives2>)"
        r"|which\s+(?:gave|gives|provided|yielded|afforded)\s+(?:us\s+)?[\w%.]+\s+(?:\w+\s+)?power"
        r"|sufficient\s+sample\s+size\s+to\s+achieve\s+(?:a\s+)?power"
    ),
)
_STATED = _patterns(
    (
        r"(?:recruited|analy[sz]ed|tested|collected\s+data\s+from|sampled|enrolled)\s+(?:data\s+from\s+)?(?:a\s+total\s+of\s+)?"
        r"<int>\s+(?:[\w-]+,?\s+){0,4}?<unit>"
    ),
    (
        r"(?:^|[.!?]\s+|\ba\s+total\s+of\s+|\ba\s+group\s+of\s+)(?:N\s*=\s*)?<int>"
        r"\s+(?:[\w-]+,?\s+){0,4}?<unit>"
        r"\s+(?:\([^)]*\)\s+)?(?:[\w-]+\s+){0,6}?(?:participated|were\s+(?:tested|recruited|included|enrolled)|took\s+part|completed|volunteered)"
    ),
)
# the sample is said, in the same sentence, to follow from the analysis: "on the basis of this
# analysis, we aimed to collect data from 800 participants", "the sample size was set at 360
# participants based on power analyses", "based on the power analysis, we recruited 1700
# respondents"
_BASIS = r"(?:based\s+on|on\s+the\s+basis\s+of|according\s+to|following)\s+(?:an?\s+|the\s+|our\s+)?(?:\w+\s+){0,3}?(?:power\s+analys[ie]s|power\s+calculations?|sample\s+size\s+calculations?|th(?:is|ese)\s+(?:analys[ie]s|calculations?)|simulations?)"
_PLANNED = _patterns(
    (
        r"(?:aimed|planned|intended|preregistered|pre-registered|goal\s+was|aim\s+was(?:\s+set)?|sought|decided|targeted)\s+(?:to\s+(?:recruit|collect|test|achieve|enrol+|include|sample|run|have)\s+|for\s+)?(?:data\s+from\s+)?(?:an?\s+)?(?:\w+\s+){0,2}?(?:sample\s+(?:size\s+)?of\s+|target\s+of\s+)?"
        r"<about>(?:N\s*=\s*)?<int>\s+(?:\w+[- ]){0,2}?<unit>"
    ),
    (
        r"\bwe\s+will\s+(?:recruit|collect|test|include|enrol+)\s+<about><int>\s+(?:\w+[- ]){0,2}?"
        "<unit>"
    ),
    (
        r"(?:set|chose|decided\s+on|settled\s+on)\s+(?:the\s+|a\s+|our\s+)?(?:target\s+)?sample\s+size\s+(?:at|of|to|as)\s+"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
    (
        r"sample\s+size[^.;]{0,120}?\b(?:was|were)\s+(?:set|fixed|chosen)\s+(?:at|to\s+be|to|as)\s+"
        r"<about>(?:N\s*=\s*)?<int>"
    ),
    r"\btarget\s+(?:minimum\s+)?(?:of|to|was)\s+<about><int>\s+(?:\w+[- ]){0,2}?<unit>",
)
_THEREFORE = (
    r"^(?:we\s+)?(?:therefore|thus|accordingly|hence|consequently)\b|\bwe\s+(?:therefore|thus)\b"
)
_RECRUITED = _patterns(
    (
        r"(?:recruited|collected|tested|included|enrolled)\s+(?:data\s+from\s+)?(?:a\s+total\s+of\s+)?"
        r"<int>\s+(?:[\w-]+,?\s+){0,4}?<unit>"
    ),
    (
        r"\b<int>\s+(?:[\w-]+,?\s+){0,4}?<unit>"
        r"\s+(?:\([^)]*\)\s+)?were\s+(?:recruited|tested|included|enrolled)"
    ),
)
_REMAINING = _patterns(
    (
        r"(?:left|leaving|resulting\s+in|yielding)\s+(?:us\s+with\s+)?(?:an?\s+)?(?:total\s+|final\s+)?(?:\w+\s+){0,2}?(?:sample\s+|data\s?set\s+)?(?:of\s+)?"
        r"<int>\s+(?:\w+[- ]){0,2}?<unit>"
    ),
    r"(?:on|of)\s+the\s+remaining\s+<int>\s+<unit>",
    (
        r"sample\s+(?:\w+\s+)?(?:consisted\s+of|comprised|included|contained)\s+(?:data\s+(?:of|from)\s+)?"
        r"<int>\s+(?:[\w-]+,?\s+){0,4}?<unit>"
    ),
)
_PARTICIPANTS = _patterns(
    r"\b(?:participants|subjects)\s+were\s+<int>\s+(?:[\w-]+,?\s+){0,4}?<unit>",
    r"\b(?:participants|subjects)\s+\(N\s*=\s*<int>",
)


class SampleSize(NamedTuple):
    """The sample size of a power analysis.

    ``status``: ``value`` (one total sample size, in ``value``), ``per_group`` (only a number per
    group, condition or cell, in ``per_group`` when there is one), ``several`` (more than one
    candidate) or ``none``.
    """

    value: float | None = None
    status: str = "none"
    per_group: float | None = None


def _stated_sizes(x: str) -> list[float]:
    """The numbers of one sentence that are said to be needed, or to be what the analysis gave."""
    out = []
    about_power = has("power|detect|sensitiv", x)
    for pattern in (*_STRONG, *_WEAK) if about_power else _STRONG:
        for m in rx(pattern).finditer(x):
            if has(_SKIP, x[max(0, m.start() - 40) : m.start()]) and not has(
                "^(?:required|needed|with|sample|N)", x[m.start() : m.start() + 11]
            ):
                continue
            # the second number of a range ("between 160-200 individuals") is not one sample size
            at = m.start(1)
            if has(r"\d\s?-$", x[max(0, at - 3) : at]):
                continue
            out.append(float(m.group(1).replace(",", "")))
    return [v for v in dict.fromkeys(out) if v >= 4]


def _every(patterns: Iterable[str], texts: Sequence[str]) -> list[float]:
    found = (v for p in patterns for x in texts for v in numbers(p, x))
    return [v for v in dict.fromkeys(found) if v >= 4]


@functools.lru_cache(maxsize=4096)
def _sizes(text: str) -> tuple[SampleSize, tuple[float, ...]]:
    """The sample size of a paragraph, and every candidate for it."""
    every = [number_words(s) for s in sentences(plain(text))]
    total: list[float] = []
    per_group: list[float] = []
    explicit: list[float] = []
    for x in every:
        sizes = _stated_sizes(x)
        if not sizes:
            continue
        # "this study (N = 300) was sufficiently powered" is the sample that was collected, not
        # the outcome of the analysis
        outcome = rx(
            r"(?:this|our|the\s+(?:present|current))\s+(?:study|sample|experiment)\s*\(N\s*=\s*[\d,]+\)"
        ).sub(" ", x)
        said_total = _every(_TOTAL, [outcome])
        explicit += said_total
        if has(_PER, x):
            per_group += [v for v in sizes if v not in said_total]
        else:
            total += sizes
    total, per_group, explicit = (list(dict.fromkeys(v)) for v in (total, per_group, explicit))
    candidates = tuple(dict.fromkeys([*explicit, *total, *per_group]))
    if len(explicit) == 1:
        found = SampleSize(explicit[0], "value")
    elif not candidates:
        found = SampleSize(*_from_the_sample(every))
    elif len(total) == 1 and not (per_group or explicit):
        found = SampleSize(total[0], "value")
    elif per_group and not total:
        found = SampleSize(None, "per_group", one(per_group))
    else:
        found = SampleSize(None, "several")
    return found, candidates


def _from_the_sample(every: list[str]) -> tuple[float | None, str]:
    """The sample size where no sentence says that it is the outcome of the analysis."""
    text = " ".join(every)

    def value(sizes: Iterable[float]) -> float | None:
        return one([v for v in dict.fromkeys(sizes) if v >= 4])

    # a sentence about the power of "this sample" or "our final sample", and one final sample in
    # the paragraph: that sample
    refers = has(
        r"(?:this|our|the\s+final|the\s+current|the\s+present)\s+(?:final\s+)?sample(?:\s+size)?\s+(?:\w+\s+){0,3}?(?:[\w%.>~-]+\s+){0,5}?(?:power|detect|sensitiv)|sensitivity\s+(?:power\s+)?analys[ie]s\s+(?:\([^)]*\)\s+)?(?:\w+\s+){0,6}?(?:this|our|the\s+final)\s+sample",
        text,
    )
    final = numbers(_FINAL, text)
    if refers and one(final) is not None and final[0] >= 4:
        return final[0], "value"
    # the power analysis is about "this sample size" or "this number", or the sample is said to
    # follow from a power analysis, and the paragraph states one number of participants: that one
    stated = [*_every(_STATED, [text]), *final]
    follows = [s for s in every if has(_BASIS, s) or has(_THEREFORE, s)]
    found = value(stated) if refers or has(_THIS_SAMPLE, text) else None
    if found is None:
        found = value(_every(_PLANNED, [s for s in every if has(_BASIS, s)]))
    if found is None:
        # also "we therefore recruited 104 participants"
        found = value(_every(_RECRUITED, follows))
    if found is None and rule_type(text) in ("sensitivity", "posthoc"):
        # a sensitivity or post hoc analysis is about the sample that was collected: the final
        # sample when the paragraph states one, or else the one number of participants it states
        found = value([*final, *_every(_REMAINING, every)])
        if found is None:
            found = value([*stated, *_every((*_RECRUITED, *_PARTICIPANTS), every)])
    return (None, "none") if found is None else (found, "value")


def rule_n(text: str) -> SampleSize:
    """The sample size of the power analysis in one paragraph (``.power_rule_n()``).

    A number counts when it is said to be needed, or to be the sample size that the analysis gave,
    in any sentence of the paragraph; a number that is said to give the power counts only in a
    sentence about power.
    """
    return _sizes(text)[0]


# ---------------------------------------------------------------------------
# the statistical test
# ---------------------------------------------------------------------------

_TESTS = (
    r"(?:[\w-]+\s+){0,3}t[- ]?tests?(?:\s+for\s+(?:in)?dependent\s+(?:samples|means)|[^.;]{0,30}?two\s+(?:in)?dependent\s+means)?|\btwo\s+(?:in)?dependent\s+means\b|(?:[\w-]+\s+){0,3}\(?(?:pwr|power)\.t\.test",
    r"(?:[\w-]+,?\s+|\d\s*(?:\([^)]*\)\s*)?[x×]\s*|\d\s*\([^)]*\)\s*|\([^)]{0,40}\)\s*){0,6}(?:M?ANOVA|analysis\s+of\s+variance)(?:\s*\(ANOVA\))?(?:[^.;]{0,40}?within\s*-?\s*between\s+interactions?|\s+\([^)]{0,30}between[- ]subjects?[^)]{0,60}within[- ]subjects?[^)]{0,30}\)|\s+with\s+[^.;]{0,60}?between[- ]subjects?\s+factor[^.;]{0,60}?within[- ]subjects?\s+factor)?|within\s*-?\s*between\s+interactions?[^.;]{0,80}?(?:ANOVA|analysis\s+of\s+variance)",
    r"(?:[\w-]+\s+){0,2}regressions?",
    r"chi[- ]?squared?|χ\s*(?:2|²)",
    # the word alone is too common ("intraclass correlation", "the correlation among repeated
    # measures")
    r"(?:pearson|spearman|bivariate|point[- ]biserial)(?:['’]s)?\s+(?:product[- ]moment\s+)?correlations?|\bcorrelation\s+analys[ie]s|(?:detect|power\s+analysis\s+for)[^.;]{0,150}?\ba\s+correlation\s+(?:between|of)\b|(?<!difference\sin\s)(?<!between\s)correlations?\s+(?:coefficients?\s+)?(?:of\s+)?(?:\|?r\|?|ρ)\s*(?:=|>|≥)|detect\s+(?:an?\s+|any\s+)?(?:\w+\s+){0,2}?correlations?\b|\bcorrelation\s+tests?\b|(?:one|two)[- ](?:tailed|sided)\s+(?:\w+\s+){0,3}?correlations?|point[- ]biserial\s+r\b",
)


def rule_test(text: str) -> str | None:
    """The statistical test of the power analysis in one paragraph (``.power_rule_test()``).

    The one known test that is named in the sentences about power or sample size; ``None`` when
    none or more than one is named there.
    """
    found: list[list[str]] = [[] for _ in _TESTS]
    for s in sentences(text):
        if not has("power|detect|sample[- ]size|sensitiv", s):
            continue
        x = plain(rx(r"[\u00a0\u2000-\u200a\u202f]", False).sub(" ", s))
        # "assuming a default correlation of r = .05 among the measures" is an input, not the test
        x = rx(r"assum\w+\s+(?:an?\s+)?(?:\w+\s+){0,2}?correlations?").sub("assumed", x)
        for hits, pattern in zip(found, _TESTS, strict=True):
            hits += [m.group() for m in rx(pattern).finditer(x)]
    # two kinds of test named (a t test and a regression): which one the power analysis is for
    # cannot be told
    if sum(map(bool, found[:4])) > 1:
        return None
    hits = [h for kind in found for h in kind]
    # "the difference between two dependent means" is G*Power's name of a t test
    hits = [rx(r"^(two\s)").sub(r"t-test \1", h) for h in hits]
    hits = [rx(r"(?:pwr|power)\.t\.test").sub("t-test", h, count=1) for h in hits]
    hits = [rx(r"point[- ]biserial\s+r$").sub("point-biserial correlation", h) for h in hits]
    tests = set(_power_canonical(hits, _POWER_TEST_RULES)) - {"other", None}
    # "the correlation among repeated measures" next to an ANOVA or t test is an input of the
    # analysis, not its test
    if len(tests) > 1:
        tests.discard("correlation")
    return tests.pop() if len(tests) == 1 else None


# ---------------------------------------------------------------------------
# the type
# ---------------------------------------------------------------------------

_HAVE = r"(?:provide[sd]?|gave|gives?|yield(?:s|ed)?|afford(?:s|ed)?|ha[sd]|have|offer(?:s|ed)?|allow(?:s|ed|ing)?|giving|providing|yielding|achieve[sd]?|ensure[sd]?|result(?:s|ed)?\s+in)"
_PEOPLE = "(?:participants?|subjects?|children|observers?|students?|people|adults?|patients?|respondents?|individuals?|infants?|dyads?|pairs?|cases|animals?|mice|rats|dogs)"
_ANALYSIS = r"(?:power\s+(?:analys[ie]s|calculations?|simulations?|estimations?)|sample[- ]size\s+(?:calculations?|estimations?|analys[ie]s|determination)|simulations?|g\s?\*?\s?power)"
_NAMED_SENSITIVITY = (
    r"sensitivity\s+(?:power\s+)?analys|sensitivity\s+power|power\s+sensitivity|minim\w+\s+detectable"
    r"|smallest\s+(?:detectable\s+)?effect(?:\s+sizes?)?\s+(?:\w+\s+){0,4}?(?:could|can|detect)|smallest\s+effect\s+(?:size\s+)?(?:we|that)\s+(?:could|can)"
    r"|minim\w+\s+effect\s+sizes?\s+(?!of\s+interest)(?:required|needed|that|we|detectable)|power\s+only\s+(?:near|for|to|when|if|at)"
)
_NOT_A_PRIORI = (
    # "not determined a priori" is not a sign of an a priori analysis
    r"(?:\bnot?|\bnever|\bwithout|n't|\binstead\s+of|\brather\s+than)\s+(?:[\w-]+,?\s+){0,10}?a[- ]?priori",
    # "an a priori sample size estimation could not be performed", "an a priori power calculation
    # was not performed"
    r"a[- ]?priori\s+(?:[\w-]+\s+){0,8}?(?:(?:could|can|did|was|were|had|has|have)\s+not|couldn['’]t|wasn['’]t)\b",
    # "determined a priori based on available funding" is not a power analysis
    r"a[- ]?priori,?\s+(?:based\s+on|by|according\s+to|given)\s+(?:\w+\s+){0,3}?(?:funding|resources?|budget|feasib\w+|availab\w+|practical\w*|convenience)",
)
_SUFFICIENT = r"(?:this|our|the|current|present|final|obtained)\s+(?:\w+\s+){0,2}?sample(?:\s+sizes?)?\s+(?:is|was|were|would\s+be)\s+(?:sufficient|adequate|large\s+enough)"
_DERIVED = fill(
    (
        "<analysis>"
        r"\s+(?:\([^)]*\)\s+)?(?:\w+\s+){0,6}?(?:indicated|showed|revealed|suggested|determined|recommended|yielded|estimated)\s+(?:that\s+)?(?:\w+\s+){0,8}?(?:need|requir|necessary|suffic|minimum|would\s+(?:yield|provide|give|have|allow|afford|achieve|be\s+(?:enough|adequate)))"
        r"|sample\s+sizes?\s+(?:of\s+\S+\s+(?:\w+\s+){0,4}?|(?:\w+\s+){0,2}?)(?:was|were|is)\s+(?:\w+\s+)?(?:determined|pre-?determined|selected|calculated|computed|estimated|chosen|planned|justified|derived|based)\s+(?:\w+\s+){0,6}?(?:power|simulation|g\s?\*?\s?power|(?:ability\s+)?to\s+detect)"
        r"|(?:determine|calculate|compute|estimate|plan(?:ne)?|justify|justifie)d?\s+(?:the\s+|our\s+|a\s+)?(?:\w+\s+){0,2}?sample\s+sizes?|(?:required|needed|necessary|minimum|minimal)\s+(?:total\s+)?(?:sample|N\b|number\s+of)"
        r"|(?:were|was|are|is|would\s+be|will\s+be)\s+(?:needed|required|necessary)|(?:would|will)\s+(?:need|require)|we\s+(?:needed|required)|to\s+power\s+(?:this|the|our)"
        r"|\bwe\s+(?:estimated|calculated|determined)\s+that\s+(?:with\s+)?(?:a\s+)?(?:\w+\s+){0,4}?\d|minimum\s+of\s+\d"
        # "we determined the ideal number of participants", "a power analysis
        # ... indicated a sample of 64", "which suggested the total sample size of
        # 1046", "yielding n = 34", "52 participants had to be tested"
        r"|(?:determine|calculate|estimate)[ds]?\s+(?:the\s+)?(?:\w+\s+){0,2}?number\s+of\s+(?:\w+\s+)?"
        "<people>"
        r"|(?:indicat|suggest|recommend|yield)(?:ed|ing|s)\s+(?:to\s+)?(?:an?\s+|the\s+)?(?:total\s+|minimum\s+|required\s+)?(?:sample(?:\s+size)?\s+of|N\s*=)\s*\d"
        r"|had\s+to\s+be\s+(?:tested|recruited|included)|sample\s+sizes?\s+(?:was|were)\s+(?:calculated|estimated|computed)|(?:was|were|is)\s+essential\s+to"
        # the sample follows from a power analysis: "on the basis of the same
        # power analysis ..., we sought to recruit", "was chosen on the basis of
        # a power analysis", "we chose this sample size to yield 80% power"
        r"|(?:on\s+the\s+basis\s+of|based\s+on)\s+(?:\w+\s+){0,4}?(?:power\s+(?:analys[ie]s|calculations?)|sample\s+size\s+(?:calculations?|estimations?))[^.;]{0,160}?(?:recruit|sample|collect|test|includ|aimed)"
        # "we targeted recruitment of approximately 150 participants so that the
        # study would have 80% power", "the number of required participants",
        # "a power analysis was conducted prior to data collection", "the sample
        # sizes were based on previous studies and on a power analysis"
        r"|so\s+that\s+(?:the\s+study|we|it)\s+would\s+have\s+(?:[\w%.]+\s+){0,3}?power|targeted\s+(?:a\s+|the\s+)?recruitment"
        r"|number\s+of\s+(?:required|needed|necessary)\s+<people>"
        r"|power\s+analys[ie]s\s+(?:was|were)\s+(?:conducted|performed|run|carried\s+out|done)\s+(?:prior\s+to|before)\s+(?:data\s+collection|recruit\w*|the\s+study|collecting|testing)"
        r"|sample\s+sizes?\s+(?:was|were|is)\s+(?:\([^)]*\)|[^.;(]){0,160}?based\s+on\s+(?:an?\s+|the\s+)?(?:\w+\s+){0,2}?power\s+analys"
        # "we aimed for a minimum of 28 participants per group based on rough
        # power estimates", "was set at 360 participants based on power
        # analyses", "was determined so that there was an 80% chance of detecting"
        r"|aimed\s+(?:for|to\s+\w+)\s+[^.;]{0,80}?based\s+on\s+(?:\w+\s+){0,3}?power|(?:set|fixed|chosen|determined)\s+(?:at|to|as)\s+[\w,]+\s+(?:\w+\s+)?based\s+on\s+(?:\w+\s+){0,3}?power\s+analys"
        r"|sample\s+sizes?\s+(?:was|were|is)\s+(?:determined|chosen|selected|set|calculated)\s+so\s+that"
        r"|(?:chosen|selected|recruited|determined)\s+(?:on\s+the\s+basis\s+of|based\s+on)\s+(?:\w+\s+){0,3}?power\s+(?:analys|calculation)"
        r"|(?:chose|selected)\s+(?:this|our|the|a)\s+sample\s+sizes?"
        r"|sample\s+sizes?\s+of\s+\S+\s+(?:\w+\s+){0,2}?(?:was|were|is)\s+(?:determined|calculated|estimated|required|needed)(?!\s+(?:by|based|on|from|according|in|as))|sample\s+sizes?\s+(?:sufficient|needed|required|necessary)\s+(?:for|to)\b"
    ),
    analysis=_ANALYSIS,
    people=_PEOPLE,
)
_PLANNED_SAMPLE = r"(?:chose|selected|planned|determined|set)\s+(?:this|our|the)\s+sample\s+sizes?\s+(?:\w+\s+){0,3}?to\b|to\s+be\s+able\s+to\s+detect|would\s+be\s+able\s+to\s+detect|so\s+that\s+we\s+(?:could|can)\s+detect|(?:target(?:ed)?|planned|required|estimated)\s+sample"
_FIXED = fill(
    (
        r"(?:this|our|the\s+(?:final|current|present|resulting|obtained|achieved|available|actual|analy[sz]ed)|current|final|achieved|present)\s+(?:\w+\s+){0,2}?(?:sample(?:\s+sizes?)?|N\b|data\s?set)\s+(?:\([^)]*\)\s+)?(?:\w+\s+){0,3}?"
        r"<have>\s+(?:[\w%.>~]+\s+){0,6}?(?:power|sensitiv|detect)"
        r"|given\s+(?:our|the|this)\s+(?:\w+\s+){0,2}?sample|(?:with|for)\s+(?:our|this|the\s+(?:final|current|present|obtained|achieved|available))\s+(?:\w+\s+){0,2}?sample|\bwe\s+(?:had|have|achieved)\s+(?:\w+\s+){0,6}?power\s+to\s+detect"
        r"|(?:study|design|sample|analysis|we)\s+(?:was|were|is|are)\s+(?:\w+\s+){0,2}?powered\s+(?:at\s+[\w.%]+\s+)?to\s+detect|(?:effects?|differences?|correlations?)\s+(?:sizes?\s+)?as\s+small\s+as|(?:could|can|able\s+to)\s+(?:reliably\s+)?detect"
        r"|based\s+on\s+(?:our|the\s+(?:final|current|available))\s+sample(?:\s+size)?\b|(?:a\s+)?sample\s+of\s+this\s+size"
        r"|(?:this|our|the\s+(?:final|current|present|resulting|obtained|achieved|available|actual|analy[sz]ed))\s+(?:\w+\s+){0,2}?sample(?:\s+sizes?)?\s+(?:\w+\s+){0,4}?(?:is|was|were)\s+(?:sufficient(?:ly\s+(?:large|powered))?|large\s+enough|adequate(?:ly\s+powered)?|well\s+powered)\s+to\s+detect"
        r"|(?<!that the )(?<!that our )(?:study|design|experiment|sample|analys[ie]s|\bit)\s+(?:had|has|have|retained|detects?)\s+(?:[\w%.>~()-]+\s+){0,6}?(?:power|sensitivity)\s+to\s+detect|design\s+detects\s+effects"
        r"|(?:study|design|sample|analysis|we)\s+(?:was|were|is|are)\s+(?:\w+\s+){0,2}?powered\s+to\s+(?:find|observe)|with\s+the\s+observed\s+sample\s+size"
        r"|(?:final|current|present|resulting|obtained|achieved|available|actual|analy[sz]ed)\s+(?:\w+\s+){0,2}?sample\s+sizes?\s+(?:was|of|=)\s*[\d,]+,?\s+"
        r"<have>\s+(?:[\w%.>~-]+\s+){0,6}?power|allowed\s+us\s+to\s+detect"
    ),
    have=_HAVE,
)
_CONSTRAINT = r"(?:limited|determined|constrained|dictated|set)\s+by\s+(?:\w+\s+){0,4}?(?:resources?|budget|funding|time|availab\w+|feasib\w+|practical\w*|pool)|as\s+many\s+(?:\w+\s+){0,2}?as\s+(?:possible|we\s+could)|resource\s+constraints?|rule\s+of\s+thumb"
_POST = (
    r"post[- ]?hoc\s+(?:statistical\s+)?power|observed\s+(?:statistical\s+)?power|achieved\s+power|retrospective\s+power|a\s+posteriori\s+power|\bpower\s*=\s*0?\.\d+\s*[,;)\]]"
    r"|power\s+to\s+detect\s+(?:the|an?)\s+(?:\w+\s+){0,3}?(?:observed|obtained)\s+effect|of\s+the\s+observed\s+(?:magnitude|size)"
)
_POST_NAMED = r"observed\s+(?:statistical\s+)?power|observed\s+(?:magnitude|size|effect)|post[- ]?hoc\s+(?:statistical\s+)?power|achieved\s+power|retrospective"
_GIVES_POWER = fill(
    (
        r"(?:sample\s+sizes?(?:\s+of\s+\S+)?|\bN\s*=\s*\d[\d,]*|\d[\d,]*\s+(?:\w+[- ]){0,2}?"
        "<people>"
        r"(?:\s+(?:per|in\s+each)\s+\w+)?)\s*(?:\([^)]*\))?,?\s+(?:which\s+|that\s+|this\s+)?(?:would\s+|will\s+|should\s+)?"
        "<have>"
        r"\s+(?:us\s+)?(?:\w+\s+){0,6}?(?:(?:\d+(?:\.\d+)?\s*%|0?\.\d+|sufficient|adequate|enough|high|good)\s+){0,2}(?:statistical\s+)?(?:power|chance)"
    ),
    have=_HAVE,
    people=_PEOPLE,
)
_AIMED = r"(?:in\s+order\s+)?to\s+(?:achieve|obtain|reach|attain|ensure)\s+(?:\w+\s+){0,3}?(?:\d+(?:\.\d+)?\s*%|0?\.\d+)?\s*(?:statistical\s+)?power|aimed\s+(?:for|to)|target(?:ed|ing)?\s+(?:an?\s+)?(?:total\s+|final\s+|minimum\s+)?(?:sample|N\b)|planned\s+(?:sample|N\b)|stopping\s+rule|preregistered\s+(?:sample|power|target)|planned\s+to\s+(?:recruit|collect|test)|(?:our\s+)?goal\s+was\s+to\s+(?:achieve|recruit|collect|reach|obtain|have|attain)|\baim\s+was\s+(?:set\s+)?to\s+(?:achieve|recruit|collect|reach|obtain|have|attain)"
_POST_HOC_POWER = r"post[- ]?hoc\s+(?:statistical\s+)?power"
_DETECTS = r"to\s+detect\s+(?:(?:an?\s+)?(?:small|medium|moderate|large|minim)[\w-]*\s+(?:\w+\s+){0,2}?effects?|effects\b|an?\s+effect\s+(?:size\s+)?(?:of|as)\b)"
_OBSERVED = r"observed\s+(?:power|magnitude|size|effect)|achieved\s+power|retrospective"


@functools.lru_cache(maxsize=4096)
def rule_type(text: str) -> str:
    """The type of the power analysis in one paragraph, from its wording (``.power_rule_type()``).

    ``apriori`` (the analysis gave the sample size), ``sensitivity`` (the sample was there first:
    which effect can it detect, or how much power does it give for an assumed effect), ``posthoc``
    (power for the effect the study itself observed), ``unclear`` (a sample size and the power it
    gives, and nothing that says which came first), ``several`` (signs of more than one type) or
    ``none``.
    """
    # "a minimum of twelve participants"
    text = number_words(re.sub("(?i)sample-size", "sample size", plain(text)))
    # a pointer to something reported elsewhere: "(see OSF for the sensitivity power analysis)"
    text = rx(r"\(\s*see\s+[^()]*\)").sub(" ", text)
    named_sensitivity = has(_NAMED_SENSITIVITY, text)
    not_negated = text
    for pattern in _NOT_A_PRIORI:
        not_negated = rx(pattern).sub(" ", not_negated)
    # the paragraph says that no a priori analysis was done
    denied = not_negated != text
    named_apriori = has("a[- ]?priori", not_negated)
    # the analysis gave the sample size. "The current sample size is sufficient to detect" says
    # what the sample that is there can do, not that the analysis gave the sample size.
    derived = has(_DERIVED, rx(_SUFFICIENT).sub(" ", text))
    # the sample was there first. A sample that was chosen or planned to give the power is not a
    # sample that was there first. That the sample was set by what was at hand is a remark next to
    # an analysis that gave a sample size, not a second analysis.
    fixed = has(_FIXED, rx(_PLANNED_SAMPLE).sub(" ", text)) or (
        not derived and has(_CONSTRAINT, text)
    )
    with_result = has(WITH_RESULT, text)
    if not named_apriori and not derived:
        # called post hoc, but about the effects that can be detected and not the effect that was
        # observed: by what was done, a sensitivity analysis
        if (
            not with_result
            and has(_POST_HOC_POWER, text)
            and has(_DETECTS, text)
            and not has(_OBSERVED, text)
        ):
            return "sensitivity"
        if not named_sensitivity and (with_result or (has(_POST, text) and has(_POST_NAMED, text))):
            return "posthoc"
    apriori = named_apriori or derived
    sensitivity = named_sensitivity or fixed
    if apriori and sensitivity:
        # both types are named, and not as one analysis ("an a priori sensitivity analysis"): the
        # paragraph reports more than one
        if (
            named_sensitivity
            and not derived
            and (
                has(r"a[- ]?priori\s+(?:power\s+)?sensitivity", text)
                or not has(
                    r"sensitivity\s+(?:power\s+)?analys|sensitivity\s+power|power\s+sensitivity",
                    text,
                )
            )
        ):
            return "sensitivity"
        return "several"
    if apriori:
        return "apriori"
    if sensitivity:
        return "sensitivity"
    # a sample size, and the power it gives; a sensitivity analysis when the paragraph says that
    # no a priori analysis was done
    if has(_GIVES_POWER, text):
        return "sensitivity" if denied else "unclear"
    if has(_POST, text):
        return "posthoc"
    return "apriori" if has(_AIMED, text) else "none"


# ---------------------------------------------------------------------------
# the software
# ---------------------------------------------------------------------------

# a name that is also an ordinary word counts only as it is written here
_AS_WRITTEN = {
    "PASS": r"\bPASS\b|\bNCSS\b|[Pp]ower\s+[Aa]nalysis\s+and\s+[Ss]ample\s+[Ss]ize\s+software",
    "SAS": r"\bSAS\b|PROC\s+POWER",
    "PINT": r"\bPINT\b|\bPinT\b",
    "PROPER": r"\bPROPER\b",
    "PASSED": r"\bPASSED\b",
    "odr": r"\bodr\b",
    "pamm": r"\bpamm\b",
    "samplesize": r"\bsamplesize\b",
    "findn": r"\bfindn\b",
    "samplex": r"\bsamplex\b",
    "mpower": r"\bmpower\b",
    "Spower": r"\bSpower\b",
    "depower": r"\bdepower\b",
    "Morepower": r"\bMore[- ]?Power\b|\bMOREpower\b|\bMorepower\b",
}
# a general statistics program counts only in a sentence about power or sample size, not where it
# is named for the analysis of the data (the same holds for MATLAB, a Shiny app and "a calculator")
_STATISTICS = ("SPSS", "jamovi", "JASP", "Stata", "SAS")
_GENERAL = {
    *_STATISTICS,
    "Minitab",
    "Statistica",
    "MedCalc",
    "Epi Info",
    "MATLAB",
    "Shiny app",
    "calculator",
    "Mplus",
}


def rule_software(text: str) -> str | None:
    """The software of the power analysis named in one paragraph (``.power_rule_software()``).

    A named tool goes before "simulation", and G*Power before a general statistics program named
    next to it. ``None`` when no name is found, the names joined by ", " when there are more.
    """
    every = strsplit(text, r"(?<=[.?!])\s+", perl=True)
    about_power = [s for s in every if has("power|sample[- ]sizes?", s)]
    found = []
    for name, pattern in _power_software_rules():
        if name in found:
            continue
        where = about_power if name in _GENERAL else [text]
        if name in _AS_WRITTEN:
            pattern = _AS_WRITTEN[name]
        else:
            where = [s.lower() for s in where]
        if any(rx(pattern, False).search(s) for s in where):
            found.append(name)
    # a named program says more than "a calculator" or "a simulation"
    for vague in (("simulation",), ("calculator", "Shiny app")):
        if any(name not in vague for name in found):
            found = [name for name in found if name not in vague]
    if "G*Power" in found:
        found = [name for name in found if name not in _STATISTICS]
    return ", ".join(found) or None


# ---------------------------------------------------------------------------
# all values of a paragraph
# ---------------------------------------------------------------------------

_KNOWN_MEASURES = (
    "partial eta squared",
    "eta squared",
    "Hedges' g",
    "Cohen's d",
    "Cohen's f",
    "unstandardised",
)
#: the four values, which the table gives as text
VALUES = ("sample_size", "alpha_level", "power", "effect_size")
TYPES = ("apriori", "sensitivity", "posthoc")


class Read(NamedTuple):
    """What the rules read in one paragraph (a row of ``.power_rules_read()``)."""

    type: str
    alpha_level: float | None
    power: float | None
    n: SampleSize
    effect_size: float | None
    #: the measure of the effect size as the rule knows it, and as one of the known measures or
    #: "other"; missing when no symbol is written
    measure_name: str | None
    measure: str | None
    test: str | None
    software: str | None
    #: for each of the four values, all of them where the text gives more than one, so that the
    #: rules cannot give "the" value: they are reported, not missing
    several: dict[str, str | None]


def number_text(v: float) -> str:
    """A number as it is written in the table: "0.8", "128", "0.0125"."""
    return (
        f"{v:.0f}"
        if abs(v) >= 1e6
        else f"{v:.7g}"
        if abs(v) >= 1e-4 or not v
        else f"{v:.10f}".rstrip("0")
    )


def value_text(value: Any, several: str | None = None) -> str | None:
    """One value of the table as text (``.power_value_text()``).

    The one number, or, where the text gives several and no single one can be told, all of them
    ("0.78, 0.75, 0.69"). The four values (sample size, alpha level, power, effect size) are text
    for that reason.
    """
    if isinstance(value, str):
        return value
    number = as_float(value)
    return several if number is None else number_text(number)


@functools.lru_cache(maxsize=4096)
def read(text: str) -> Read:
    """What the rules read in one paragraph."""
    found = values(text)
    size, sizes = _sizes(text)
    every = dict(zip(VALUES, (sizes, found.alpha, found.power, found.effect_size), strict=True))
    effects = found.effect_size
    name = None
    if len(found.measures) == 1 and not (len(effects) > 1 and found.unnamed):
        name = found.measures[0]
    return Read(
        type=rule_type(text),
        alpha_level=one(found.alpha),
        power=one(found.power),
        n=size,
        effect_size=one(effects),
        measure_name=name,
        measure=name if name is None or name in _KNOWN_MEASURES else "other",
        test=rule_test(text),
        software=rule_software(text),
        several={
            kind: ", ".join(map(number_text, v)) if len({abs(x) for x in v}) > 1 else None
            for kind, v in every.items()
        },
    )


# ---------------------------------------------------------------------------
# the table of power analyses
# ---------------------------------------------------------------------------

_FURTHER = r"\b(?:second|another|additional|further|separate)\s+(?:\w+[- ]?){0,3}?(?:power|sensitivity)\s+(?:analys[ie]s|calculations?|simulations?)|sensitivity\s+(?:power\s+)?analys[ie]s\s+(?:\w+\s+){0,6}?further\b|\b(?:also|additionally)\s+(?:conducted|ran|performed|computed|calculated|carried\s+out)\s+an?\s+(?:\w+[- ]?){0,4}?power\s+(?:analys[ie]s|calculation|simulation)"
_GIVEN = r"^(?:\d{1,2}\s)?with\s+(?:(?:the|a|our|this)\s+)?(?:(?:given|final|current|actual|obtained|achieved|available)\s+)?(?:sample(?:\s+size)?\s+(?:of\s+)?)?(?:n\s*=\s*)?\d+"
_NAMED = r"a[- ]?priori|sensitivity\s+(?:power\s+)?analys|post[- ]?hoc|(?:observed|achieved|retrospective)\s+power"


def _gives_a_value(text: str) -> bool:
    found = values(text)
    return bool(found.power or found.effect_size or _sizes(text)[1])


def _starts_another(before: str, sentence: str) -> bool:
    """Whether a sentence starts another power analysis than the one in the sentences before it."""
    # the part so far must itself give a value of a power analysis
    if not has("power|detect|sensitiv", sentence) or not _gives_a_value(before):
        return False
    # the type of one sentence counts only when the sentence names it
    here = rule_type(sentence) if has(_NAMED, sentence) else "none"
    so_far = rule_type(before)
    if here in TYPES and so_far in TYPES and here != so_far:
        return True
    # a sensitivity or post hoc analysis with its own numbers, after an analysis whose type the
    # rules cannot tell
    if here in ("sensitivity", "posthoc") and so_far not in TYPES and _gives_a_value(sentence):
        return True
    return has(_FURTHER, sentence) or (has(_GIVEN, sentence) and bool(_sizes(before)[1]))


def split_analyses(text: str) -> list[str]:
    """The parts of one paragraph that each set out a power analysis of their own.

    Cut at sentence boundaries. A new part starts at a sentence that

    - names a type that differs from the type of the part so far, or gives the sample that was
      obtained ("An a priori power analysis gave N = 28. With the given sample of 17, the study
      could detect ..."), or
    - announces a further power analysis ("a second power analysis").

    (Tried and dropped in metacheck: a new part at another effect size. Authors often list
    scenarios of one analysis that way.) Power analyses that are listed inside one sentence ("78%
    for Study 1, 75% for Study 2") are not parted: the paragraph then gives several values
    (``.power_split()``).
    """
    # a footnote number may stand before the sentence: "... design. 2 Post-hoc power ..."
    every = strsplit(text, r"(?<=[.!?])\s+(?=[A-Z(]|\d{1,2}\s[A-Z])", perl=True)
    every = [s for s in (s.strip(" \t\r\n") for s in every) if s]
    parts: list[list[str]] = []
    for s in every:
        if not parts or _starts_another(" ".join(parts[-1]), s):
            parts.append([])
        parts[-1].append(s)
    return [text] if len(parts) < 2 else [" ".join(part) for part in parts]


def _column(values: Iterable[Any], dtype: str = "string") -> pd.Series:
    return pd.Series(list(values), dtype=dtype)


def rules_table(potential_power: pd.DataFrame) -> pd.DataFrame:
    """The table of power analyses when no language model is used (``.power_rules_table()``).

    One row per part of a paragraph that sets out its own power analysis, with what the rules read;
    ``text`` stays the whole paragraph.
    """
    rows, found = [], []
    for i, text in enumerate(potential_power["text"].tolist()):
        whole = read(text)
        for part in split_analyses(text):
            r = read(part)
            # a part without an alpha level or software of its own gets that of the paragraph,
            # when the paragraph gives one
            if r.alpha_level is None:
                r = r._replace(alpha_level=whole.alpha_level)
            if r.software is None:
                r = r._replace(software=whole.software)
            rows.append(i)
            found.append(r)
    table = potential_power.iloc[rows].reset_index(drop=True)
    # only a number per group: that number, marked "per group"
    sizes = [r.n.per_group if r.n.status == "per_group" else r.n.value for r in found]
    table["power_type"] = _column(r.type if r.type in TYPES else "unknown" for r in found)
    # a sample size and the power it gives, and nothing that says which came first
    table["type_unclear"] = _column((r.type == "unclear" for r in found), "boolean")
    table["statistical_test"] = _column(r.test for r in found)
    table["sample_size_is"] = _column(
        None if n is None else _what_n_is(r.n.status, None)
        for n, r in zip(sizes, found, strict=True)
    )
    table["sample_size"] = _column(
        value_text(n, r.several["sample_size"]) for n, r in zip(sizes, found, strict=True)
    )
    for col in VALUES[1:]:
        table[col] = _column(value_text(getattr(r, col), r.several[col]) for r in found)
    table["effect_size_metric"] = _column(r.measure for r in found)
    # a measure outside the known ones keeps its name ("odds ratio", "hazard ratio")
    table["effect_size_metric_other"] = _column(
        r.measure_name if r.measure == "other" else None for r in found
    )
    table["software"] = _column(r.software for r in found)
    table["complete"] = _column((None for _ in found), "boolean")
    return table


def _what_n_is(status: str, model_says: str | None) -> str | None:
    """What kind of number the sample size is: total, per group or unclear (``.power_n_is()``).

    The rule's total first, then what the model says about its own number, then the rule's "only a
    number per group".
    """
    if status == "value":
        return "total"
    if model_says:
        says = model_says.lower()
        if re.search("per|each|cell|condition|arm", says):
            return "per group"
        return "unclear" if re.search("unclear|unknown", says) else "total"
    return "per group" if status == "per_group" else None


def apply_rules(table: pd.DataFrame) -> pd.DataFrame:
    """Put what the rules read into the model's table (``.power_apply_rules()``).

    In a paragraph with one power analysis the rule's answer replaces the model's wherever the rule
    gives one: there the rules were right more often than the model (type: 383 of 425 against 305;
    sample size: 124 of 126 against 119). In a paragraph with several power analyses the rules
    cannot tell which value belongs to which analysis, so the model's answers stay. The software is
    read from the text.
    """
    table = table.reset_index(drop=True)
    texts = [str(t) for t in table["text"].tolist()]
    papers = table["paper_id"].tolist() if "paper_id" in table else [None] * len(table)
    times: dict[tuple[Any, str], int] = {}
    for key in zip(papers, texts, strict=True):
        times[key] = times.get(key, 0) + 1

    def column(name: str) -> list[Any]:
        if name not in table:
            return [None] * len(table)
        return [None if pd.isna(v) else v for v in table[name].tolist()]

    answers = {
        name: column(name)
        for name in (
            "power_type",
            "statistical_test",
            "effect_size_metric",
            "effect_size_metric_other",
            "sample_size_is",
            "software",
            *VALUES,
        )
    }
    unclear = [False] * len(table)
    for i, text in enumerate(texts):
        rule = read(text)
        row = {name: answer[i] for name, answer in answers.items()}
        for name in VALUES:
            row[name] = as_float(row[name])
        single = times[papers[i], text] == 1
        unclear[i] = single and rule.type == "unclear"
        if unclear[i]:
            row["power_type"] = "unknown"
        elif single and rule.type in TYPES:
            row["power_type"] = rule.type
        # the alpha level: the model's answer stays, and the rule's answer fills in where the model
        # gave none, also in a paragraph with several power analyses, where the one alpha level of
        # the paragraph (none when the paragraph gives two) holds for each analysis
        if row["alpha_level"] is None:
            row["alpha_level"] = rule.alpha_level
        if single:
            if rule.power is not None:
                row["power"] = rule.power
            # effect size, its measure and the test: the same, the model's answer stays
            if row["effect_size"] is None:
                row["effect_size"] = rule.effect_size
            if row["statistical_test"] is None:
                row["statistical_test"] = rule.test
            if (
                row["effect_size_metric"] is None
                and rule.measure is not None
                and row["effect_size"] is not None
                and rule.effect_size is not None
                and abs(abs(row["effect_size"]) - abs(rule.effect_size)) < 1e-6
            ):
                row["effect_size_metric"] = rule.measure
                if rule.measure == "other":
                    row["effect_size_metric_other"] = rule.measure_name
        status = rule.n.status if single else "none"
        if status == "value":
            row["sample_size"] = rule.n.value
        elif status == "per_group" and row["sample_size"] is None:
            # the model gave no number and the text has one number per group
            row["sample_size"] = rule.n.per_group
        # a number is given, the model did not say what it is: taken as the total
        row["sample_size_is"] = (
            None
            if row["sample_size"] is None
            else _what_n_is(status, as_str(row["sample_size_is"])) or "total"
        )
        # software: the names in the text. When a paragraph with several power analyses names
        # several, the model's answer says which belongs to which.
        named = (rule.software or "").split(", ")
        if len(named) < 2 or row["software"] not in named:
            row["software"] = rule.software
        # the four values as text. In a paragraph with one power analysis, a value that neither the
        # model nor the rule could give as one number is given as all the values the rules read.
        for name in VALUES:
            row[name] = value_text(row[name], rule.several[name] if single else None)
        for name, answer in answers.items():
            answer[i] = row[name]
    for name, answer in answers.items():
        if name != "effect_size_metric_other" or name in table:
            table[name] = _column(answer)
    table["type_unclear"] = _column(unclear, "boolean")
    return table.drop(columns="software_other", errors="ignore")
