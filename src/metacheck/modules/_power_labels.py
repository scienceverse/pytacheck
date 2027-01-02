"""The alpha level, the power and the effect size that a paragraph gives (``R/mod-power.R``, part 2).

One mechanism reads all three. Every number in the sentences about the power analysis gets one
label (alpha, power, type II error, effect size, sample size, or something else), from the kind of
number it is (a decimal below 1, a percentage, a whole number) and from the nearest word or symbol
that says what it is: first one standing directly before the number, then what follows the number,
then a word further back in the same part of the sentence. A number has one label only, so the
power is never also read as the effect size. Years of citations, versions of software, numbers of
studies and tables, and counts of groups, trials or simulations are set aside. Sentences that
report the result of a test and do not speak of power are left out.
"""

from __future__ import annotations

import functools
import itertools
from collections.abc import Callable
from dataclasses import dataclass, field

from metacheck.modules._power_text import fill, has, number_words, plain, rx, sentences

__all__ = ["Values", "values"]

_PERSON = r"(?:participants?|subjects?|people|persons?|individuals?|children|students?|adults?|patients?|respondents?|infants?|volunteers?|athletes?|players?|dyads?|pairs?|couples?|animals?|mice|rats|dogs|women|men|workers|users|teachers|employees|completers?|runners?|undergraduates?|adolescents?|girls|boys|speakers?|raters?|learners?|caregivers?|parents?|families|twins|females|males|controls|carriers|recruits|members|listeners?|readers?|drivers?|nurses?|clients?|veterans?|smokers?|pupils?|applicants?|mothers?|fathers?|consumers?|voters?|residents?|physicians?|managers?|customers?|observations?|cases|data\s?sets|swimmers?|cyclists?|sprinters?|footballers?|soldiers?|officers?|musicians?|dancers?|toddlers?|babies|youths?|seniors?|elders|survivors?|donors?|twins|siblings|teams?|responses)"
_COUNTED = r"(?:groups?|measurements?|predictors?|covariates?|levels?|conditions?|factors?|variables?|items|trials|sessions|blocks|studies|experiments?|repetitions|time\s?points|measures|waves|classes|sites|labs|simulations|iterations|replications|runs|years|months|weeks|days|hours|minutes|min|ms|s|seconds|points?|degrees|tests|comparisons|cells|arms|clusters|schools|stimuli|words|pictures|images|scenes|sets|times|df|kg|cm|mm|m|ml|mg|Hz|SDs?|standard\s+deviations?|percentage)"
# the symbols and names of effect sizes, with the name of the measure
_SYMBOLS = (
    (
        "partial eta squared",
        r"(?:partial\s+(?:eta|η)[- ]?(?:squared|2|²)?|η\s*(?:2|²)?\s*_?\s*p\s*(?:2|²)?|η\s*p\s*(?:2|²))",
    ),
    ("eta squared", r"(?:eta[- ]squared|η\s*(?:2|²)?)"),
    ("Hedges' g", r"(?:hedges['’]?s?\s*g|(?-i:\bg))"),
    ("Cohen's d", r"(?:cohen['’]?s?\s*d(?:[ _]?(?:z|av|rm|s))?|(?-i:\bd)(?:[ _]?(?:z|av|rm))?)"),
    ("f2", r"(?:cohen['’]?s?\s*f|(?-i:\bf))\s*(?:\^?2|²)"),
    ("Cohen's f", r"(?:cohen['’]?s?\s*f|(?-i:\bf))"),
    ("r", r"(?:\|?(?-i:\br|ρ)\|?|\brho)"),
    ("odds ratio", r"(?:odds\s+ratio(?:\s*\(OR\))?|(?-i:\bOR\b))"),
    ("hazard ratio", r"(?:hazard\s+ratio(?:\s*\(HR\))?|(?-i:\bHR\b))"),
    ("log odds", r"log[- ]odds(?:\s+ratio)?"),
    (
        "unstandardised",
        r"(?:unstandardi[sz]ed\s+(?:regression\s+)?(?:coefficient|effect|estimate|slope)s?|(?-i:\bb)(?!['′’]))",
    ),
    ("w", r"(?:cohen['’]?s?\s*w|(?-i:\bw)|ω|\bomega)"),
    ("phi", r"(?:φ|ϕ|\bphi\b)"),
    ("Cramer's V", r"cram[eé]r['’]?s?\s*V"),
    ("standardised mean difference", r"(?:standardi[sz]ed\s+mean\s+differences?|(?-i:\bSMD\b))"),
    ("RMSEA", r"(?-i:\bRMSEA\b)"),
    ("R2", r"(?-i:\bR)\s*(?:2|²)"),
    ("delta", "δ"),
    (
        "beta weight",
        r"(?:(?-i:\bb)['′’]|standardi[sz]ed\s+(?:regression\s+)?(?:coefficient|beta|β)|(?:detect\w*|effects?(?:\s+sizes?)?|SESOI(?:\s+values?)?|coefficients?|slopes?|paths?|weights?|Δ)\s*(?:\(\s*)?(?:(?!power|alpha)[\w-]+\s+){0,3}?\|?(?:β|beta\b)\|?)",
    ),
)
# what a word before a number says it is: class, pattern, largest distance to the number
_KEYS = (
    (
        "type2",
        r"(?:β|\bbeta|type\s+(?:II|2|two))[\s-]*err(?:or)?\.?(?:\s+(?:prob\w*\.?|rate))?|type\s+(?:II|2|two)\b",
        30,
    ),
    (
        "power",
        r"\bPWR\b|\bpower(?:ed)?\b|chance\s+(?:of|to)\s+(?:correctly\s+)?(?:detect|reject|find|observ)\w*|probability\s+(?:of|to)\s+(?:detect|identify|find|observ)\w*",
        32,
    ),
    (
        "alpha",
        r"\balpha\b|α|ɑ|significance(?:\s+(?:level|threshold|criterion|value))?|type\s+(?:I|1|one)\b(?:\s+error(?:\s+(?:rate|probability))?)?|false[- ]positive(?:\s+rate)?|\berror(?:\s+rate)?\s+prob\w*\.?|\balpha\s+risk|(?-i:\bp)[- ]levels?",
        40,
    ),
    ("beta", r"β|\bbeta\b", 14),
    ("pval", r"(?-i:\bp)(?:[- ]values?)?(?=\s*[<=≤>])", 4),
    (
        "other",
        r"\bdf\b|degrees\s+of\s+freedom|(?-i:\b(?:M|SD|SE|SEM|Mdn|BF|BFs|CI|ICC|AUC|Mz|SDz|MSE)\b)|(?-i:\b[tFzZ])\s*(?:\([^)]*\))?(?=\s*[=<>])|χ\s*(?:2|²)?(?:\s*\([^)]*\))?|bayes\s+factors?|λ|lambda|non-?centrality|critical\s+(?:F|t|z|values?)\b|\bage[sd]?\b|intraclass|reliab\w+|cronbach\S*(?:\s+(?:alpha|α))?|non-?sphericity(?:\s+correction)?|ε|epsilon|attrition|drop-?outs?|exclu\w+|missing|response\s+rate|confidence|interval|bounds?|range[sd]?|standard\s+deviation|variance|\bmeans?\b|allocation\s+ratio|number\s+of\s+(?:groups|measurements|predictors|covariates|tests|comparisons|simulations|iterations|samples|levels|conditions|trials|items|studies)|correlations?\s+(?:among|between|across)\b|σ\w*|μ\w*|\bversion\b|\bk\b(?=\s*=)",
        30,
    ),
    (
        "n",
        r"(?<![\w])N(?:\s+(?:required|needed))?(?=\s*(?:=|of\b|>|≥))|\bsample\s+sizes?\b|\bsample\b|\btotal\s+of\b|\bminimum\s+of\b",
        40,
    ),
    (
        "es",
        r"effect\s+sizes?(?:\s*\(\s*(?-i:F)(?=\s*=))?|\bES\b|SESOI|smallest\s+effect(?:\s+sizes?)?(?:\s+of\s+interest)?",
        26,
    ),
    ("esweak", r"\beffects?\b|\bdifferences?\b|\bcoefficients?\b|\bestimates?\b", 20),
    ("corr", r"\bcorrelations?(?:\s+coefficients?)?\b", 20),
)
_KIND = r"(?:statistical\s+|a\s+priori\s+|two-tailed\s+|one-tailed\s+|observed\s+|achieved\s+|actual\s+|estimated\s+|post[- ]hoc\s+|level\s+of\s+)*"
_TIGHT = r"^\s*(?:\([^)]{0,40}\)\s*)?\)?\s*(?:(?:ha[sd]\s+|with\s+)?(?:an?\s+)?(?:levels?|values?|rates?)\s+)?(?:(?:=|:|of|at|to|was|is|were|equal(?:s|\s+to)?|(?:was\s+|is\s+|were\s+)?(?:set|fixed)\s+(?:at|to)|≥|>=?|<=?|≤|~|≈|,|as\s+(?:small|low|large|high)\s+as|(?:greater|larger|smaller|less)\s+than|above|below|between|from|around)\s*){0,2}(?:about\s+|approximately\s+|at\s+least\s+|around\s+|roughly\s+|a\s+minimum\s+of\s+)?[(\[|~≈>≥<≤]?\s*(?:i\.e\.,?\s*)?$"
_COPULA = r"(?:\bwas|\bis|\bare|\bwere|\bbe|\bequals?|\bequal\s+to|\bto\s+equal|\babout|\bapproximately|\bthan|\bat|\bof|:|=|>|≥|~)\s*(?:about\s+|approximately\s+|only\s+|at\s+least\s+)?[(~]?\s*$"


@dataclass
class _Key:
    """A word or symbol that says what the number after it is."""

    start: int
    end: int
    kind: str
    far: int
    name: str | None


@dataclass
class _Number:
    """A number in a sentence, with its label."""

    start: int
    end: int
    text: str
    percent: bool
    value: float
    whole: bool
    sentence: str
    masked: str
    label: str | None = None
    name: str | None = None
    per: bool = False
    at: int = 0

    @property
    def share(self) -> float:
        """The value, with a percentage as a part of one."""
        return self.value / 100 if self.percent else self.value


def _mask(x: str) -> str:
    """A sentence without what is no value of the analysis.

    Years of citations, versions of software, numbers of studies and tables become ``#``.
    """
    # a symbol between asterisks or bars: "*f*2 = 0.25", "(|dz|) of 0.23"
    x = rx(r"\*([A-Za-zα-ω]{1,2})\*", False).sub(r" \1 ", x)
    x = rx(r"\|([A-Za-zα-ω][a-z]{0,2})\|", False).sub(r" \1 ", x)
    x = rx(
        r"\(?\s*1\s*-?\s*(?:β|beta|(?-i:b)\b)(?:\s+err(?:or)?\.?\s+prob(?:ability)?\.?)?\s*\)?"
    ).sub(" PWR ", x)
    for pattern in _MASKED:
        x = rx(pattern).sub(lambda m: "#" * len(m.group()), x)
    return x


_MASKED = (
    r"G\s?[*-]?\s?Power(?:\s*\(?(?:version\s*)?\d+(?:\.\d+)*)?|\b(?:version|v\.|ver\.)\s*\d+(?:\.\d+)*|\d+(?:\.\d+){2,}",
    r"(?<!=\s)(?<!=)\b(?:19|20)\d{2}[a-z]?\b(?!\s+(?:[\w-]+\s+){0,2}?(?:participants|subjects|people|individuals|respondents|students|adults|children|patients))",
    r"\[\d+(?:\s*[,–-]\s*\d+)*\]|\b(?:Stud(?:y|ies)|Experiments?|Exp\.|Tables?|Figures?|Fig\.|Hypothes[ie]s|Models?|Equations?|Box|Steps?|Phases?|Sections?|Appendix|Wave|Sample|Aim)\s+\d+[a-z]?(?:\s*(?:and|&|,|-|–|to)\s*\d+[a-z]?)*|\bH\d+[a-z]?\b|\d+\s*(?:\([^)]*\)\s*)?[x×]\s*\d+(?:\s*[x×]\s*\d+)*|\d+(?:\.\d+)?\s*%\s*(?:CIs?|confidence|credib)",
)
_NUMBER = (
    r"(?<![\w.,/#])-?(?:\d{1,3}(?:,\d{3})+|\d*\.\d+|\d+)(?![\w#]|,\d|\.\d{2}|\s*/\s*\d|\s*:\s*\d)"
)


def _numbers(sentence: str, masked: str) -> list[_Number]:
    out = []
    for m in rx(_NUMBER, False).finditer(masked):
        percent = rx(r"^\s*%", False).search(masked[m.end() : m.end() + 3]) is not None
        out.append(
            _Number(
                start=m.start(),
                end=m.end(),
                text=m.group(),
                percent=percent,
                value=abs(float(m.group().replace(",", ""))),
                whole="." not in m.group() and not percent,
                sentence=sentence,
                masked=masked,
            )
        )
    return out


def _keys(x: str) -> list[_Key]:
    """The words and symbols of a sentence that say what a number is."""
    found = [
        _Key(m.start(), m.end(), kind, far, None)
        for kind, pattern, far in _KEYS
        for m in rx(pattern).finditer(x)
    ]
    found += [
        _Key(m.start(), m.end(), "symbol", 22, name)
        for name, pattern in _SYMBOL_BEFORE_VALUE
        for m in rx(pattern).finditer(x)
    ]
    # a longer keyword goes before a shorter one that lies inside it; their order settles ties
    found.sort(key=lambda k: (k.start, k.start - k.end))
    kept: list[_Key] = []
    for k in found:
        inside = any(
            k.start < o.end
            and k.end <= o.end
            and not (k.kind == "symbol" and o.kind in ("es", "esweak", "corr", "other"))
            for o in kept
        )
        if not inside:
            kept.append(k)
    return kept


_SYMBOL_BEFORE_VALUE = tuple(
    (
        name,
        rf"(?<![\wη]){symbol}s?(?![A-Za-z])(?=\s*(?:\([^)]{{0,12}}\)\s*)?\)?\s*"
        r"(?:=|≈|≅|~|≥|>|<|≤|of\b|at\b|was\b|is\b|equal|greater|larger|above|as\s+(?:small|low)"
        r"|between|from|,\s+of))",
    )
    for name, symbol in _SYMBOLS
)


def _fits(kind: str, n: _Number) -> bool:
    """Whether a number can be a value of this kind."""
    decimal = not n.percent and not n.whole
    if kind == "alpha":
        return (decimal and 0 < n.value <= 0.2) or (n.percent and 0 < n.value <= 20)
    if kind == "pval":
        return decimal and n.value <= 0.2
    if kind == "power":
        return (decimal and 0.05 < n.value <= 1) or (n.percent and 5 < n.value <= 100)
    if kind in ("beta", "type2"):
        return (decimal and n.value < 1) or (n.percent and n.value < 100)
    if kind == "n":
        return n.whole and n.value >= 4
    return kind in ("symbol", "es", "esweak", "other")


def _in_parentheses(x: str) -> str | None:
    """The symbol of an effect size in parentheses at the start: "(f) that could be detected"."""
    return next((name for name, symbol in _SYMBOLS if has(rf"^\s*\(\s*{symbol}s?\s*\)", x)), None)


def _at_end(x: str) -> str | None:
    """The name or symbol of an effect size at the end: "a Cohen's d" before "effect size"."""
    return next((name for name, symbol in _SYMBOLS if has(rf"(?<![\wη]){symbol}\s*$", x)), None)


_PERSON_AFTER = fill(
    r"^\s*(?:(?!per\b|each\b|of\b|to\b|and\b|or\b)[\w-]+\s+){0,2}?<person>\b", person=_PERSON
)
_COUNTED_AFTER = fill(
    r"^\s*-?(?:(?!per\b|each\b|of\b|to\b|and\b|or\b)[\w-]+\s+){0,1}?<counted>\b", counted=_COUNTED
)
_POWER_AFTER = fill(
    (
        r"^\s*%?\s*\)?\s*(?:\([^)]{0,60}\)\s*)?<kind>"
        r"(?:power\b|chance\s+(?:of|to)\s+(?:correctly\s+)?(?:detect|reject|find|observ|identif)|probability\s+(?:of|to)\s+(?:detect|identif|find|observ))"
    ),
    kind=_KIND,
)
_ALPHA_AFTER = r"^\s*%?\s*(?:\(\s*)?(?:two-(?:sided|tailed)\s+|one-(?:sided|tailed)\s+)?(?:alpha\b|α|significance\b|criterion\s+(?:of|for)\s+(?:statistical\s+)?significance|type\s+I\b|level\s+of\s+significance)"
_OTHER_AFTER = r"^\s*%?\s*(?:for\s+(?:the\s+)?)?(?:correlations?\s+(?:among|between|across)|of\s+(?:the\s+)?variance|SDs?\b|standard\s+deviations?|attrition|drop|more\b|response)"
_NEEDED_AFTER = r"^\s*(?:\w+\s+)?(?:(?:was|were|is|are|would\s+be|will\s+be)\s+)?(?:needed|required|necessary|sufficient)\b"
_PER_AFTER = r"^\s*(?:[\w-]+\s+){0,3}?(?:per|in\s+each|for\s+each|each)\b|^\s*/\s?group"


def _key_before(
    n: _Number, keys: list[_Key], left_edge: int, after: str
) -> tuple[str, str | None, bool] | None:
    """The nearest word or symbol before a number, within its reach: kind, measure, how near."""
    y = n.masked
    before = [k for k in keys if left_edge < k.end <= n.start and n.start - k.end <= k.far]
    for k in sorted(before, key=lambda k: -k.end):
        gap, kind, name = y[k.end : n.start], k.kind, k.name
        if kind == "corr":
            kind, name = "esweak", "r"
        near = has(_TIGHT, gap)
        if not _fits(kind, n):
            continue
        # another symbol stands between them ("effect size, m = 3")
        if (
            kind != "symbol"
            and rx(r"(?<![A-Za-z])[A-Za-z]{1,2}\s*=\s*$", False).search(gap)
            and not rx(r"(?<![A-Za-z])(?:[Nn]|of|is|at|to)\s*=\s*$", False).search(gap)
        ):
            continue
        if kind in ("symbol", "es", "esweak") and n.whole and (not near or n.value > 5):
            continue
        if kind == "other" and not near and len(gap) > 14:
            continue
        if kind == "power" and has(
            "detect|effect|differen|correl|alpha|α|sample|signific|analys|calculat", gap
        ):
            continue
        if kind in ("alpha", "n") and has("power|effect|β|beta", gap):
            continue
        if (
            kind == "n"
            and has(r"\b(?:in|from|with|and|for|the)\s*$", gap)
            and not has(r"sample\s+sizes?\s+for", y[k.start : n.start + 1])
        ):
            continue
        if kind == "esweak" and not near:
            continue
        if kind == "esweak" and n.percent:
            power = [p.end for p in keys if p.kind == "power" and left_edge < p.end <= k.start]
            if power and has(
                r"^\s*(?:for|of|to\s+detect)\s+(?:th\w+|an?|each|our)\s+(?:[\w-]+\s+){0,3}$",
                y[max(power) : k.start],
            ):
                continue
        # the symbol in parentheses after the words: "the smallest effect size (f) that was .12"
        if kind in ("es", "esweak") and name is None:
            name = _in_parentheses(y[k.end : k.end + 30])
        # the name before the words ("a Cohen's d effect size of 0.16") or in parentheses after the
        # value ("an effect size of 0.40 (Cohen's f)")
        if kind == "es" and name is None:
            name = _at_end(y[max(0, k.start - 30) : k.start])
        if kind in ("es", "esweak") and name is None:
            name = _in_parentheses(rx(r"^\s*%?", False).sub("", after, count=1))
        if kind == "pval" and rx(r"\d\s*\]?\)?\s*,\s*$", False).search(
            y[max(0, k.start - 6) : k.start]
        ):
            kind = "other"
        return kind, name, near
    return None


def _label(found: list[_Number], keys: list[_Key]) -> None:
    """Give each number of a sentence the label that the words around it say."""
    for i, n in enumerate(found):
        y = n.masked
        after = y[n.end : n.end + 60]
        left_edge = max(found[i - 1].end if i else 0, y.rfind(";", 0, n.start + 1) + 1)
        n.per = n.whole and has(_PER_AFTER, after)
        # a range or a list: the label of the number before
        if i and rx(r"^\s*%?\s*(?:-|–|to|and|or)\s*$", False).search(y[left_edge : n.start]):
            last = found[i - 1]
            if (
                last.label in ("symbol", "es", "esweak", "other")
                and n.percent == last.percent
                and n.whole == last.whole
            ):
                n.label, n.name = last.label, last.name
                continue
        # a whole number that counts something
        if n.whole and n.value >= 4 and has(_PERSON_AFTER, after):
            n.label = "n"
            continue
        if n.whole and has(_COUNTED_AFTER, after):
            n.label = "other"
            continue
        key = _key_before(n, keys, left_edge, after)
        if key is not None and key[2]:
            n.label, n.name = key[:2]
        # what stands just after the number
        elif _fits("power", n) and has(_POWER_AFTER, after):
            n.label = "power"
        elif _fits("alpha", n) and has(_ALPHA_AFTER, after):
            n.label = "alpha"
        elif has(_OTHER_AFTER, after):
            n.label = "other"
        elif key is not None:
            n.label, n.name = key[:2]
        elif n.whole and n.value >= 4 and (n.per or has(_NEEDED_AFTER, after)):
            n.label = "n"


def _label_ranges(found: list[_Number]) -> None:
    """A range of sample sizes: its start counts.

    "41 to 67 subjects", "between 25 and 30 participants".
    """
    for last, n in itertools.pairwise(found):
        if not (n.whole and last.whole and n.label == "n" and last.label in (None, "n")):
            continue
        if not 4 <= last.value < n.value:
            continue
        between = n.masked[last.end : n.start]
        if rx(r"^\s*(?:-|–|to)\s*$", False).search(between) or (
            rx(r"^\s*and\s*$", False).search(between)
            and has(r"between\s+(?:N\s*=\s*)?$", n.masked[: last.start])
        ):
            last.label, last.per, n.label = "n", n.per, "other"


def _label_lists(found: list[_Number], keys: list[_Key]) -> None:
    """Values set side by side."""
    # "a power and an alpha level of 0.80 and 0.05, respectively": the words in their order
    for last, n in itertools.pairwise(found):
        if rx(r"^\s*%?\s*\)?,?\s*respectively", False).search(n.masked[n.end : n.end + 20]) and rx(
            r"^\s*%?\s*,?\s*and\s*$", False
        ).search(n.masked[last.end : n.start]):
            named = [
                k
                for k in keys
                if k.end <= last.start and k.kind in ("power", "alpha", "symbol", "es", "n")
            ][-2:]
            if len(named) == 2:
                for k, number in zip(named, (last, n), strict=True):
                    if _fits(k.kind, number):
                        number.label, number.name = k.kind, k.name
    # "a power of .78 for Study 1, .75 for Study 2, and .69 for Study 3"
    for last, n in itertools.pairwise(found):
        if (
            n.label is None
            and last.label in ("power", "alpha", "symbol", "es")
            and n.percent == last.percent
            and n.whole == last.whole
            and _fits(last.label, n)
        ):
            between = rx(
                r"^\s*%?\s*(for|in|at|with|when)\b[^;]{1,40}?,\s*(?:and\s+)?$", False
            ).search(n.masked[last.end : n.start])
            if between and rx(rf"^\s*%?\s*{between.group(1)}\b", False).search(
                n.masked[n.end : n.end + 12]
            ):
                n.label, n.name = last.label, last.name


def _label_left_over(found: list[_Number], keys: list[_Key]) -> None:
    """What is left, after a word further back in the sentence.

    "Observed power for the analysis was .98", "the required sample size to ... would be 202".
    """
    for kind in ("power", "n", "es"):
        words = ("es", "symbol") if kind == "es" else (kind,)
        labels = ("es", "symbol", "esweak") if kind == "es" else (kind,)
        ends = [k.end for k in keys if k.kind in words]
        if not ends or (kind != "n" and any(n.label in labels for n in found)):
            continue
        start = min(ends)
        other = {"alpha", "other", "type2", "beta"}
        other |= {"power": {"symbol", "n"}, "n": {"symbol", "power"}, "es": {"power"}}[kind]
        for i, n in enumerate(found):
            if n.label is not None or n.start < start:
                continue
            left_edge = max(start, found[i - 1].end if i else 0)
            if (
                not _fits(kind, n)
                or not has(_COPULA, n.masked[left_edge : n.start])
                or any(k.kind in other and k.start >= left_edge and k.end <= n.start for k in keys)
            ):
                continue
            if kind == "es":
                names = [k.name for k in keys if k.kind == "symbol" and k.end <= n.start]
                n.name = names[-1] if names else _in_parentheses(n.masked[start : start + 30])
            n.label = kind
            break


def _sentence(x: str) -> list[_Number]:
    """The numbers of one sentence with their labels."""
    masked = _mask(x)
    found = _numbers(x, masked)
    if not found:
        return []
    keys = _keys(masked)
    found = [n for n in found if not any(k.start <= n.start and k.end >= n.end for k in keys)]
    _label(found, keys)
    _label_ranges(found)
    _label_lists(found, keys)
    _label_left_over(found, keys)
    return found


_RESULT = r"\b(?:[tFzr]|χ\s*(?:2|²)?)\s*\(\s*\d[^)]{0,14}\)\s*[=<>]"
_ABOUT = r"power|detect|sensitiv|sample[- ]sizes?|a[- ]?priori|requir|needed|effect\s+sizes?|alpha|α|1\s*-\s*(?:β|beta)|SESOI|smallest\s+effect|(?:anticipat|expect|assum)\w+\s+(?:an?\s+)?(?:\w+[- ]){0,6}?effect|significance\s+(?:level|threshold|criterion)|level\s+of\s+significance|type\s+(?:I|1|one|II|2|two)\s+(?:\([^)]*\)\s+)?(?:and\s+type\s+\w+\s+(?:\([^)]*\)\s+)?)?error"
# a sentence that the next one points back to ("to detect such an effect", "assuming this effect
# size")
_POINTS_BACK = r"\b(?:this|these|that|those|such(?:\s+an?)?)\s+(?:[\w-]+\s+)?(?:effects?|values?|estimates?|correlations?|differences?)\b"


def _labelled(text: str) -> list[_Number]:
    """The labelled numbers in the sentences of a paragraph that are about the power analysis."""
    text = plain(rx("[\u200b-\u200d\u2060\ufeff]", False).sub("", text))
    every = [number_words(s) for s in sentences(text)]
    every = [s for s in every if not has(_RESULT, s) or has("power", s)]
    about = [has(_ABOUT, s) for s in every]
    back = [a and has(_POINTS_BACK, s) for a, s in zip(about, every, strict=True)]
    used = [s for i, s in enumerate(every) if about[i] or (i + 1 < len(every) and back[i + 1])]
    out = []
    for at, s in enumerate(used):
        for n in _sentence(s):
            n.at = at
            out.append(n)
    return out


@dataclass
class Values:
    """The values that a paragraph gives for its power analysis, each value once."""

    alpha: list[float] = field(default_factory=list)
    power: list[float] = field(default_factory=list)
    effect_size: list[float] = field(default_factory=list)
    #: the measures that are named, and whether an effect size stands without one
    measures: list[str] = field(default_factory=list)
    unnamed: bool = False


def _unique(found: list[_Number], value: Callable[[_Number], float]) -> list[float]:
    return list(dict.fromkeys(round(value(n), 6) for n in found))


def _power_of(n: _Number) -> float | None:
    """The power that a number gives: itself, or one minus a type II error."""
    share = n.share
    with_alpha = has(r"alpha|α|ɑ|type\s+I\b", n.sentence)
    if n.label == "power":
        return share
    if n.label == "type2":
        return 1 - share if share < 0.5 else None
    if n.label == "beta":
        if share < 0.5:
            return 1 - share if with_alpha else None
        if with_alpha or round(share, 2) in (0.8, 0.85, 0.9, 0.95, 0.99):
            return share
    return None


_CONVENTION = r"rule[- ]of[- ]thumb|convention(?!al\s+(?:level|alpha|power))|classified|benchmarks?|=\s*(?:small|medium|large)\b|(?:is|as)\s+(?:a\s+)?(?:small|medium|large|trivial)\b"
_OWN_ANALYSIS = r"detect|requir|needed|\d\s*%\s+power|power\s+(?:of|=)"
_RESTATES = r"equivalent|correspond|convert|i\.e\.|which\s+is|that\s+is|\bor\b|derived|based\s+on|^\s*[,;]?\s*\(?\s*$"
_EARLIER = r"\b(?:reported|found|obtained|observed|rang(?:ed|ing)|meta-?analy\w+|original|previous|prior|earlier|pilot)\b|et\s+al\."
_OWN_POWER = r"detect|sensitiv|\d\s*%\s+power|power\s+(?:of|=)"


def _effect_sizes(found: list[_Number]) -> list[_Number]:
    """The effect sizes of the analysis itself."""
    # conventions ("f = .25 is a medium effect by Cohen's rule of thumb") are not
    out = [n for n in found if not has(_CONVENTION, n.sentence) or has(_OWN_ANALYSIS, n.sentence)]
    # a second value that restates the first in another measure: "f = .31, which is equivalent to
    # eta squared = .09"
    out = [
        n
        for i, n in enumerate(out)
        if i == 0
        or n.at != out[i - 1].at
        or n.name == out[i - 1].name
        or not has(_RESTATES, n.sentence[out[i - 1].end : n.start])
    ]
    # effect sizes that earlier studies found are set aside when the paragraph gives another one
    earlier = [has(_EARLIER, n.sentence) and not has(_OWN_POWER, n.sentence) for n in out]
    if not all(earlier):
        out = [n for n, e in zip(out, earlier, strict=True) if not e]
    # next to an effect size for an analysis of variance, an r is the correlation among the
    # repeated measures
    names = {n.name for n in out}
    if "r" in names and names & {"Cohen's f", "f2", "partial eta squared", "eta squared"}:
        out = [n for n in out if n.name != "r"]
    return out


@functools.lru_cache(maxsize=4096)
def values(text: str) -> Values:
    """The alpha level, the power and the effect size of a paragraph (``.power_label_values()``)."""
    found = _labelled(text)
    out = Values(alpha=_unique([n for n in found if n.label == "alpha"], lambda n: n.share))
    # without a named alpha level, a p value in a sentence about the planning ("to detect d = 0.5
    # at p < .05"), and not one of a result ("was significant, p < .05")
    if not out.alpha:
        planning = [
            n
            for n in found
            if n.label == "pval"
            and round(n.share, 6) in (0.05, 0.01, 0.005, 0.001)
            and has("power|detect|requir|needed|sample[- ]sizes?", n.sentence)
            and not has(
                r"signific\w*\s*[,;(]?\s*\(?\s*p\s*[<=≤]\s*$",
                n.masked[max(0, n.start - 40) : n.start],
            )
        ]
        out.alpha = _unique(planning, lambda n: n.share)
    effects = []
    powers = []
    for n in found:
        power = _power_of(n)
        if power is not None:
            powers.append(round(round(power, 6), 4))
        elif n.label == "beta":
            # a beta that is not the power or the type II error is a regression weight
            n.name = "beta weight"
        if n.label in ("symbol", "es", "esweak") or (n.label == "beta" and power is None):
            effects.append(n)
    out.power = list(dict.fromkeys(powers))
    effects = _effect_sizes(effects)
    signed: dict[float, float] = {}
    for n in effects:
        signed.setdefault(round(n.share, 6), float(n.text.replace(",", "")))
    out.effect_size = list(signed.values())
    out.measures = list(dict.fromkeys(n.name for n in effects if n.name is not None))
    out.unnamed = any(n.name is None for n in effects)
    return out
