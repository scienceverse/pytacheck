"""Text extractors: URLs, p-values, equations and live-data sentences.

Port of ``R/text-extractors.R`` (``extract_urls()``, ``extract_p_values()``,
``extract_eq()`` and ``.detect_live_data()``). These tables feed many modules
(``all_p_values``, ``stat_p_exact``, ``stat_p_nonsig``, ``stat_effect_size``,
``all_urls``, ``ethics_check``...), so rows, row order, columns and dtypes
follow metacheck exactly.
"""

from __future__ import annotations

import functools
import re
from typing import Any, cast

import numpy as np
import pandas as pd

from metacheck._r.base import trimws
from metacheck._r.regex import (
    compile_r,
    grepl,
    gsub,
    regextract,
    regextract_all,
    strsplit,
    sub,
)
from metacheck._values import is_missing
from metacheck.core.doc import Doc, bits
from metacheck.core.patterns import Pat, patterns
from metacheck.papers.model import Paper, PaperList
from metacheck.text.search import _check_pattern, _Search, search_doc, text_search

__all__ = ["extract_eq", "extract_p_values", "extract_urls"]

# Comparison operators recognised by extract_p_values() / extract_eq():
# = < > ~ ≈ ≠ ≤ ≥ ≪ ≫
_OPERATORS = ("=", "<", ">", "~", "≈", "≠", "≤", "≥", "≪", "≫")
_OPS = "".join(_OPERATORS)

# An e-mail address is matched whole, so that neither its local part ("k.aristovich") nor
# its domain ("gmail.com") is listed as a host name; extract_urls() drops these matches (U206)
_EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_EMAIL_RX = re.compile(_EMAIL)

# "et al." glued to the next word ("et al.Premotor") is not a host name (U158)
_URL_PATTERN = (
    r"\b(?<!\bet )"
    f"(?:{_EMAIL}|"
    r"((doi:)?(https?://)?(([\w.-]+\.[a-z]{2,})|(\d{1,3}(\.\d{1,3}){3}))(:\d+)?(/[^\s]*)?))\b"
)

# Differs from metacheck (U204, U205): "ps", "p's" and "p-values" are ways to
# write p, a minus sign may be the Unicode one (U+2212, as text from PDFs has
# it), and "x 10^-5" may be written with "×" and without "^" ("1.8 × 10 -6",
# "6.1 × 10−5", which metacheck read as p = 1.8 and p = 6.1); metacheck 0.4.4.3
# reads those too (#642)
_MINUS_SIGN = "\u2212"  # U+2212, which text from PDFs often has for "-"
_MINUS = f"-{_MINUS_SIGN}"
# GROBID reads the minus sign as A with a grave accent and the multiplication sign as A with a
# circumflex or a tilde in some PDFs ("p<2.2Â10 À16" was read as 2.2; #642)
# The minus of an exponent may also be an en or em dash (SAGE's XML writes "p = 1.5e\u20135", "p
# < 10\u20134") or the superscript minus, and the digits of the power may be superscript digits
# ("10\u207b\u00b9\u2075\u00b9"; metacheck #647)
_SCI_MINUS = f"[{_MINUS}\u2013\u2014\u00c0\u207b]"
_SCI_DIGITS = "[\\d\u2070\u00b9\u00b2\u00b3\u2074-\u2079]+"
_SCI_E = f"(e\\s*{_SCI_MINUS}{_SCI_DIGITS})?"
_SCI_10 = f"(\\s*[x\\*×\u00c2\u00c3]\\s*10\\s*\\^?\\s*{_SCI_MINUS}\\s*{_SCI_DIGITS})?"
# Eta, or a Latin letter that looks like it (U+019E, U+0220, U+0273; metacheck #748), with an
# optional squared sign: before a p, it is partial eta squared written with its subscript after
# it ("η² p = .06"), which extract_p_values() and extract_eq() do not read as a p-value
# (metacheck 0.4.3.27, #336). Mathematical bold, italic and sans-serif eta
# occur in both PDF and XML. With the squared sign, omega and epsilon are such
# effect sizes too ("ω² p = .46"); without it they are symbols ("ω p = .95").
_ETA_VARIANTS = "\u019e\u0220\u0273\U0001d6c8\U0001d702\U0001d73c\U0001d776\U0001d7b0"
_ETA = "\u03b7" + _ETA_VARIANTS
_ETA_P_PREFIX = f"(?:[{_ETA}]\\s*[\u00b22\u2082]?|[\u03c9\u03b5\u03f5]\\s*[\u00b22\u2082])\\s*"

# Names written after p, glued or after a space, hyphen or underscore, that make it a corrected
# or otherwise named p-value ("pFWE = .006", "p adj = .034", "P MCMC = 0.27", "p interaction =
# .003", "pMantel < .01"): correction methods, names of p-values and names of tests. A fixed
# list, so that "PSA (ng/ml) = 0.5" or "SD = 0" are not read as p-values (#21, #642). Not GLM:
# "p GLM < 7.1" lost its exponent. Port of ``.p_subscripts``.
_P_SUBSCRIPTS = (
    "(?i:adj(?:usted)?|corr(?:ected)?|uncorr(?:ected)?|unc|fwer?|fdr|"
    "bonf(?:erroni)?|holm|tukey|perm(?:uted|utation)?|boot|mcmc|"
    "int(?:eraction)?|trend|het(?:erogeneity)?|cluster|svc|"
    "anova|mantel|wilcox(?:on)?|mann.?whitney|mwu?|kruskal(?:.?wallis)?|kw|"
    "kolmogorov(?:.?smirnov)?|ks|fisher|binom(?:ial)?|chi.?(?:2|sq(?:uared?)?)|"
    "\u03c7\u00b2?2?|lrt|wald|log.?rank|t.?test|welch|dunn|games.?howell|"
    "spearman|pearson)(?![\\w])"
)

# The sides of a test, written after the p, in brackets or not: "p one-sided = .014", "p
# (two-tailed) = .048" (metacheck 0.4.4.26, #695). Port of ``.p_sides``.
_P_SIDES = r"(?:\(?\s*(?i:one|two|1|2)[\s-]?(?i:sided|tailed)\s*\)?\s*)"

# Numbers without a decimal point (#642): a whole first number before scientific notation
# ("p < 1e-10", "p = 5 x 10 -8"), a capital E ("p = 2.4E-08" was read as 2.4), 10 to a power with
# nothing before it ("p < 10 -15"), and a whole 0 or 1 ("p = 1")
_P_SCI_E = f"[eE]\\s*{_SCI_MINUS}{_SCI_DIGITS}"
_P_SCI_TEN = f"10\\s*\\^?\\s*{_SCI_MINUS}\\s*{_SCI_DIGITS}"
_P_SCI_X = f"[x\\*\u00d7\u00c2\u00c3]\\s*{_P_SCI_TEN}"
# what may follow a whole 0 or 1: a bracket, a semicolon, or a comma with no digit after it,
# unless the digits are a percentage ("p = 1, 95% CI"; #647); after 1 also a full stop or the end
# of the text. Not "p < 0." (the digits of "p < 0.05" were lost), "p = 1/6" or "P = 1 bar"
_P_END01 = r"\s*(?:[)\];]|,(?!\s*\d(?!\d*\s*%)))"
_P_NUMBER = (
    r"n\.?s\.?"  # ns
    r"|\d?\.\d+"  # a number with a decimal point
    # 1e-10, 5 x 10^-8, and with a decimal comma 2,0e-13
    f"|[1-9](?:,\\d+)?(?=\\s*(?:{_P_SCI_E}|{_P_SCI_X}))"
    f"|{_P_SCI_TEN}"  # 10^-15, written "10 -15"
    # a decimal comma, only after a 0 and with no second comma glued to the digits: "p = 0,037",
    # not "p = 1,000 permutations" or "p = 0,1,2" (#647)
    r"|0,\d+(?!\d*,\d)"
    f"|0(?={_P_END01})"  # p = 0
    f"|1(?={_P_END01}|\\s*\\.(?!\\s*\\d)|\\s*$)"  # p = 1
)
# A symbol standing right before a p (#351): a standing r or R, a Greek letter, a superscript 2,
# or a Delta. With "=" the p is that symbol's subscript, not a p-value: a correlation ("r p =
# .64"), a reliability factor ("R p = 3.83%"), Cronbach's alpha or a model parameter ("α p =
# .95"). With "<" or ">" the symbol marks a significance level in a note ("a p < 0.05", "α p <
# 0.05", "ΔΔ p < 0.01"), and the p is a p-value. Written against the p, a superscript 2 is
# partial eta squared whose eta was lost ("²p = 0.02"), and a Delta a change in p or a
# contingency ("Δp = .33"), whatever the comparison. After a letter, the 2 is that of a statistic
# with a p-value of its own ("χ² P = 0.0037"; metacheck reads none, U291), except in an effect
# size: omega or epsilon squared ("Ω² p = .11"; _ETA_P_PREFIX has the small letters), and R² and
# the like with the p directly after the 2 ("R²p = .11"). Port of ``.p_symbol_prefix``.
_P_SYMBOL_PREFIX = (
    "(?<![\\w.'’-])[rRΑ-Ωα-ω]\\s+"  # a standing letter
    "|(?<![\\w\u0370-\u03ff])²\\s*|(?<=[ΩΕΗ])²\\s*|(?<=[σRrn])²(?=[pP])|[Δ∆]"  # against the p
)
# a p-value with a minus: the minus (also an en dash, or GROBID's A with a grave accent) and a
# number with a decimal point (#351)
_P_SIGN = "[-−–À]"


def _p_pattern(negative: bool = False) -> str:
    number = f"{_P_SIGN}\\s*\\d?\\.\\d+" if negative else _P_NUMBER
    sci = "" if negative else f"\\s*({_P_SCI_E})?(\\s*{_P_SCI_X})?"  # scientific notation
    # A p right after eta takes the eta into the match, and those matches are left out
    return (
        f"(?:{_ETA_P_PREFIX}|{_P_SYMBOL_PREFIX})?"
        r"\b[pP]-?(values?|\s+value|s|['’]s)?"  # ways to write p (or P)
        f"(?:[\\s_-]?{_P_SUBSCRIPTS})?\\s*"  # pFWE, p adj
        f"{_P_SIDES}?"  # "p one-sided", "p (two-tailed)" (#695)
        f"[{_OPS}]{{1,2}}\\s*"  # 1-2 operators
        f"({number})"  # ns or valid numbers
        f"{sci}"
    )


_P_PATTERN = _p_pattern()
_P_PATTERN_NEGATIVE = _p_pattern(True)
_P_SYMBOL_START = f"^(?:{_P_SYMBOL_PREFIX})"
_P_SYMBOL_AGAINST = "^(?:²|[Δ∆](?!\\s))"

# A df-parenthetical: digits/commas/periods/whitespace, optionally with an
# "N = <number>" qualifier (see the long comment in R/text-extractors.R).
# Atomic: the run cannot contain ")", so its longest match is the only one a
# following "\)" accepts. Without the group a list that is not a df ("Items
# (1, 4, 7, 10, 13, 16, 19, 22) were ...") backtracks exponentially (54 s).
_DF_INNER = r"(?>(?:[0-9,\.\s]+|[nN]\s*=\s*[0-9]+)*)"
_GREEK = "Ͱ-Ͽ"
# Grobid writes a subscript as a word after a space ("g_av" as "g av"), which
# metacheck read as a statistic "av" (U218, fixed upstream for #448). A
# bare g or d followed by one of its own subscripts is one statistic name; any
# other two words before an operator are not ("sample size n = 40" is n, "mean
# age years = 25" is years). The g or d is a word of its own: metacheck also
# reads "and z ≤ 1.96" as "d z".
_BARE_SUBSCRIPT = f"\\b[gd]\\s+(?:av|z|rm|s)(?=\\s*[{_OPS}])"
# partial eta squared with its subscript after it, "η² p = .06", is one statistic, not
# "p = .06" (metacheck #336)
_BARE_SUBSCRIPT += f"|{_ETA_P_PREFIX}[pP](?=\\s*[{_OPS}])"
# a p with a correction or test name after a space, "p adj = .034", is one statistic: the name
# was "adj" (#642)
_BARE_SUBSCRIPT += f"|\\b[pP]s?[\\s_-]{_P_SUBSCRIPTS}(?=\\s*[{_OPS}])"
# and a p with the sides of its test, "p one-sided = .014" (#695)
_BARE_SUBSCRIPT += f"|\\b[pP]s?\\s*{_P_SIDES}(?=[{_OPS}])"
_EQ_PATTERN = (
    r"(?:(Hedge.{0,3}|Cronbach.{0,2}|Cohen.{0,2}|\d{1,2}%)\s+)?"  # common prefix
    f"(?:{_BARE_SUBSCRIPT}|"
    f"[{_GREEK}²a-zA-Z-_\\.0-9\\{{\\}}\\^\\\\]+"  # statistic name
    # after a prefix, one more short word before the operator is the
    # subscript ("Hedges' g av"); without one, "(beta = 0.74, t(260) = ...)"
    # must stay two statistics
    f"(?(1)(?:\\s+[a-zA-Z]{{1,3}}(?=\\s*[{_OPS}]))?))"
    r"\s*"
    f"(?:\\({_DF_INNER}\\))?\\s*"  # optional df-shaped parentheses
    f"[{_OPS}]{{1,3}}\\s*"  # 1-3 operators
    # A typeset en dash is a minus only at the start of the number after
    # the comparator. Keep it out of the digit class and out of intervals.
    f"((?:{_MINUS_SIGN}\\s|–\\s*(?=[0-9]|\\.[0-9]))?[0-9\\.,+\\-{_MINUS_SIGN}]*[0-9]"
    r"|\[[^\]]+\]|n\.?\s*s\.?)"
    # 10 to a power with nothing before it, "p < 10 -15", was "10": kept below only for a
    # p-value, as elsewhere "10 -15" can be a range (#642)
    f"((?<=(?<![\\d.])10)\\s*\\^?\\s*{_SCI_MINUS}\\s*{_SCI_DIGITS})?"
    # also match scientific notation, with GROBID's A-accent readings of the minus and
    # multiplication signs ("2.2Â10 À16"; #642)
    f"\\s*{_SCI_E}"
    f"{_SCI_10}"
)

_OP_RUN = f"[{_OPS}]{{1,2}}"
_OP_SPLIT = f"\\s*[{_OPS}]{{1,2}}\\s*"

# the searches of extract_urls() (every URL contains ".xx", a domain, or "d.d", an
# IPv4 address) and of extract_eq() (sentences with any operator, then each operator)
_URL = Pat.from_r(_URL_PATTERN, perl=True)
_URL_ANY = Pat.from_r(r"\.[a-z]{2}|\d\.\d", perl=True)
_OPS_ANY = Pat(f"[{_OPS}]")
_OPERATOR_PATS = patterns(_OPERATORS)

_LIVE_WORDS = (
    # participant/subject/volunteer actions
    r"(participants?|subjects?|volunteers?)\s+(were|are|had|gave|provided|completed|filled"
    r"|signed|took\s+part|participated|recruited|paid|compensated|randomly\s+assigned"
    r"|assigned\s+to|enrolled|debriefed)",
    # respondents only with strong recruitment verbs
    r"respondents?\s+(were|are)\s+(recruited|interviewed|enrolled|randomly\s+assigned"
    r"|compensated|paid|debriefed)",
    # researcher actively recruiting
    r"we\s+(recruited|enrolled|debriefed|ran\s+(participants?|subjects?))",
    # researcher collecting data from live humans
    r"we\s+collected\s+data\s+from\s+(participants?|subjects?|volunteers?|humans?|patients?"
    r"|children|students?)",
    r"we\s+conducted\s+(the\s+)?(study|survey|interview|clinical\s+trial)",
    r"were\s+recruited",
    r"were\s+enrolled",
    r"were\s+debriefed",
    r"were\s+randomis(ed|ing)",
    r"were\s+randomiz(ed|ing)",
    # consent
    r"(gave|give|given|signed|provided)\s+(written\s+|oral\s+|verbal\s+)?informed\s+consent",
    r"signed\s+(informed\s+)?consent",
    r"consent\s+was\s+obtained",
    r"informed\s+consent\s+was\s+(obtained|provided|given|collected)",
    # online recruitment platforms
    r"\bmturk\b",
    r"mechanical\s+turk",
    r"prolific\s+academic",
    r"\bprolific\b",
    r"cloudresearch",
    r"turkprime",
    r"sona\s+systems?",
    r"research\s+participation\s+scheme",
    r"(subject|participant)\s+pool",
    # student samples
    r"(undergraduate|graduate|university|college)\s+students?\s+(who|were|participated"
    r"|completed|filled|took\s+part)",
    # inclusion/exclusion criteria paired with participant/patient language
    r"(participant|patient|subject)\s+(inclusion|exclusion)\s+criteri",
    r"(inclusion|exclusion)\s+criteri.{0,60}(participants?|patients?|subjects?)",
    # "our participants" / "our subjects"
    r"our\s+(participants?|subjects?|volunteers?)",
    # animal data collection
    r"(mice|rats?|monkeys?|pigeons?|zebrafish|ferrets?|rabbits?|hamsters?|gerbils?"
    r"|guinea\s+pigs?|macaques?|marmosets?)\s+(were|had)\s+(used|housed|trained|tested"
    r"|implanted|injected|anesthetized|anaesthetized|sacrificed|perfused|killed)",
    r"were\s+(implanted|surgically\s+prepared|injected|anesthetized|anaesthetized"
    r"|sacrificed|perfused)",
)


def extract_urls(paper: Any) -> pd.DataFrame:
    """Extract URLs (port of ``R/text-extractors.R::extract_urls()``).

    Returns a :func:`~metacheck.text.text_search` ``return="match"`` table with
    one row per URL-like string (URLs starting with ``http``, ``doi:``, bare
    domains or IPv4 addresses) found in *paper* (a paper, paper list or
    text table).
    """
    _check_pattern(_URL.src, _URL.icase, _URL.perl, _URL.fixed)
    doc, is_vector = search_doc(paper, tables=True)
    s = _Search(doc, is_vector, False)
    if not is_vector and "text" not in doc.missing:
        # every URL match contains a match of _URL_ANY, so only those rows are searched
        s.within = doc.mask(_URL_ANY, 0, s.within)
    urls = s.finish(s.search(_URL, "match", False, False))
    if not isinstance(urls, pd.DataFrame) or "text" not in urls.columns:
        return cast(pd.DataFrame, urls)  # character input: the search result as it is
    is_email = urls["text"].map(lambda t: isinstance(t, str) and _EMAIL_RX.fullmatch(t) is not None)
    return urls.loc[~is_email.to_numpy(dtype=bool)].reset_index(drop=True)


def _p_name(text: Any) -> list[str | None]:
    """Port of ``.p_name()``: the correction or test name after the p of each p-value.

    As ``extract_p_values()`` matched it ("FWE" in "pFWE < .05", "adj" in "p adj = .03");
    ``NA`` for a plain p (#642).
    """
    rx = compile_r(
        f"^[pP](?:-?values?|\\s+value|s|['\u2019]s)?[\\s_-]?({_P_SUBSCRIPTS}).*$", perl=True
    )
    out: list[str | None] = []
    for t in text:
        m = None if is_missing(t) else rx.search(str(t).strip())
        out.append(m.group(1) if m else None)
    return out


def extract_p_values(paper: Any) -> pd.DataFrame:
    """List all p-values in the text (port of ``extract_p_values()``).

    Returns the matched text (e.g. ``"p = 0.04"``) with its document location,
    plus ``p_comp`` (the comparator), ``p_value`` (the number; ``NaN`` for
    ``"n.s."``) and ``p_name`` (the correction or test name after the p, as in
    ``"pFWE = .006"`` or ``"p adj = .034"``; ``NA`` for a plain p). Text such as "the p-value is
    0.03" is deliberately not matched; scientific notation (``5.0 x 10^-2``, ``5.0e-2``,
    ``5E-2``, ``10^-15``) and the comparators ``= < > ~ ≈ ≠ ≤ ≥ ≪ ≫`` are. A p-value written as a
    whole 0 or 1 is found only after "=", "~" or "≈", when a bracket, a semicolon or a comma
    follows it, and when its sentence reports a test (metacheck 0.4.4.3, #642). A "p" that is the
    subscript of another symbol is not a p-value ("r p = .64", "²p = .02", "Δp = .33"), nor is a
    value outside 0 to 1 with a unit, a logarithm or in a ratio ("P = 2.9 µm", "-log10 P = 7.5",
    "Ca/P = 1.67"), and a p-value written with a minus ("p = -.22") is not returned: no p-value
    is negative (`stat_p_exact` lists those as impossible; 0.4.4.5, #351). A raised dot between
    two digits is a decimal point ("p = 0·0079"; #648). Strings are searched as a text table
    (metacheck fails on a character vector; U150).
    """
    return _p_extract(paper)


def _negated(text: str) -> float | None:
    """``-as.numeric(text)``: ``NA`` stays ``NA``."""
    from metacheck._values import as_float

    x = as_float(text)
    return None if x is None else -x


def _p_extract(paper: Any, negative: bool = False) -> pd.DataFrame:
    """Port of ``.p_extract()``: the p-values of a paper, as :func:`extract_p_values` returns them.

    With *negative* true, only the p-values written with a minus ("p = -.22"), which no p-value
    can be: the minus of a statistic copied into it, or a typing error (#351). These have the
    value of the number with its minus, and only those from -1 to 0 are kept, the numbers that
    are a p-value without it.
    """
    from metacheck._dtypes import FLOAT64 as _FLOAT64_DTYPE
    from metacheck._dtypes import STRING as _STRING_DTYPE
    from metacheck._values import as_float
    from metacheck.core.doc import _DERIVED_LOCK, _derived
    from metacheck.core.scope import trusted_token
    from metacheck.papers.model import Paper
    from metacheck.stats.helpers import (
        _TEST_STAT_PATTERN,
        _p_clause,
        _p_not_a_value,
        _reports_test,
        _sci_text,
        _stat_decimal_point,
        _stat_formatted_text,
    )

    cache_key: tuple[str, bool] | None = None
    tok = trusted_token() if isinstance(paper, Paper) else None
    if tok is not None and isinstance(paper, Paper):
        cache_key = ("p_extract", bool(negative))
        hit = _derived(paper).get(cache_key)
        if hit is not None and hit[0] is tok and hit[1] == paper._generation:
            return hit[2].copy(deep=False)  # type: ignore[no-any-return]

    table = _strings_table(paper)
    # "p = 0·0079" in the style of The Lancet (#648), plus bibr text.formatted superscripts
    table = _stat_decimal_point(_stat_formatted_text(table))
    pattern = _P_PATTERN_NEGATIVE if negative else _P_PATTERN
    # (without the rows of the tables as lines of text: the p-values in the cells are read
    # below, by _p_table_cells())
    p = text_search(table, pattern, return_="match", perl=True, ignore_case=False, tables=False)
    if not isinstance(p, pd.DataFrame):  # pragma: no cover - strings became a table
        raise TypeError("$ operator is invalid for atomic vectors")
    # where each p-value stands, and the p-values in the cells of the tables, which are no
    # sentence of the text (metacheck #736)
    p["place"] = pd.Series(_p_place(p, paper), index=p.index, dtype=_STRING_DTYPE)
    cells = _p_table_cells(paper, pattern, negative=negative)
    if cells is not None:
        p = _bind_cells(p, cells)
    # In sentences and table cells the p in "𝜂2 p = .06" or "ω² p = .46" belongs to eta/omega (#336).
    eta = grepl(f"^{_ETA_P_PREFIX}[pP]", p["text"].tolist(), perl=True)
    p = p.loc[[not e for e in eta]].copy()
    p = p.reset_index(drop=True)
    texts = [None if pd.isna(t) else str(t) for t in p["text"].tolist()]
    comps = list(regextract(_OP_RUN, texts, perl=True))

    # a symbol before the p: its subscript with "=", or a note's marker (see _P_SYMBOL_PREFIX);
    # a marker leaves the match (#351)
    has_sym = grepl(_P_SYMBOL_START, texts, perl=True)
    if any(has_sym):
        sym_len = [
            (m.end() if (m := compile_r(_P_SYMBOL_START, perl=True).search(t or "")) else 0)
            for t in texts
        ]
        against = grepl(_P_SYMBOL_AGAINST, texts, perl=True)
        drop = [
            h and (ag or comps[i] in ("=", "==", "\u2248", "~"))
            for i, (h, ag) in enumerate(zip(has_sym, against, strict=True))
        ]
        texts = [
            t if not h or t is None else t[n:]
            for t, h, n in zip(texts, has_sym, sym_len, strict=True)
        ]
        p = p.copy()
        p["text"] = pd.Series(texts, index=p.index, dtype=p["text"].dtype)
        keep = [not d for d in drop]
        p = p.loc[keep]
        texts = [t for t, k in zip(texts, keep, strict=True) if k]
        comps = [c for c, k in zip(comps, keep, strict=True) if k]
    split = strsplit(texts, _OP_SPLIT)
    values: list[str | None] = []
    for parts in split:
        if len(parts) < 2:
            raise IndexError("subscript out of bounds")
        values.append(parts[1])
    p = p.copy()
    if negative:
        num = [
            _negated(sub(f"^{_P_SIGN}\\s*", "", v, perl=True)) if v is not None else None
            for v in values
        ]
        p["p_value"] = pd.Series(num, index=p.index, dtype="float64")
    else:
        # the one reader of written scientific notation, shared with the matcher's _norm_value();
        # a decimal comma is a decimal point (#647), also when white space follows it inside a
        # sentence ("p = 0,037 was found"; metacheck reads only a value at the end, U268)
        values = _sci_text(
            [None if v is None else _decimal_comma(v) for v in values], ten_power=True
        )
        p["p_value"] = pd.Series([as_float(v) for v in values], index=p.index, dtype=_FLOAT64_DTYPE)
    p["p_comp"] = pd.Series(comps, index=p.index, dtype=_STRING_DTYPE)
    # the name after the p: a raw and a corrected p-value of one table are two rows
    p["p_name"] = pd.Series(_p_name(texts), index=p.index, dtype=_STRING_DTYPE)
    # the columns of the table as metacheck gives them: p_comp, p_value, p_name
    p = p[
        [c for c in p.columns if c not in ("p_comp", "p_value", "p_name")]
        + ["p_comp", "p_value", "p_name"]
    ]

    # the sentence of each row in `rows`, from the sentences with a match: text_expand()
    # rebuilt the text table of a whole paper list for a few sentences, and took 13 of 14
    # seconds for 1,000 papers
    sent_cache: list[pd.DataFrame] = []

    def sentence_of(rows: list[int]) -> list[Any]:
        if not sent_cache:
            sent_cache.append(
                text_search(
                    table, pattern, return_="sentence", perl=True, ignore_case=False, tables=False
                )
            )
        sent = sent_cache[0]
        by = [
            c
            for c in ("paper_id", "section_id", "paragraph_id", "text_id")
            if c in p.columns and c in sent.columns
        ]
        keys: dict[tuple[Any, ...], int] = {}
        for j in range(len(sent)):
            keys.setdefault(tuple(_key_part(sent[c].iloc[j]) for c in by), j)
        out: list[Any] = []
        for i in rows:
            jj = keys.get(tuple(_key_part(p[c].iloc[i]) for c in by)) if by else None
            out.append(None if jj is None else sent["text"].iloc[jj])
        return out

    # "A p value < ..." often introduces a threshold or a legend. Require
    # a statistic in the same clause for a bound with this spaced label.
    # Exact reports ("p value = ...") can stand on their own.
    bound = [
        i
        for i, (label, comp, place) in enumerate(
            zip(p["text"], p["p_comp"], p["place"], strict=True)
        )
        if place != "table_cell"
        and comp not in ("=", "==", "≈", "~")
        and re.match(r"^[pP]\s+value\b", label)
    ]
    if bound:
        clauses = _p_clause(p.iloc[bound].assign(expanded=sentence_of(bound)))
        test = compile_r(_TEST_STAT_PATTERN, perl=True)
        drop = [
            i
            for i, before, after in zip(bound, clauses["before"], clauses["after"], strict=True)
            if not test.search(f"{before} {after}")
        ]
        p = p.drop(index=p.index[drop]).reset_index(drop=True)

    # A value below 0 or above 1 is not a p-value when a unit follows it, a logarithm comes
    # before it, or the p is part of a name or a formula ("P = 2.9 µm", "-log10 P = 7.5", "Ca/P
    # = 1.67"; _p_not_a_value(); #351)
    # (a table cell has no sentence: its value stands as written)
    pv = p["p_value"].to_numpy(dtype="float64")
    in_cell = (p["place"] == "table_cell").to_numpy(dtype=bool)
    odd = ~np.isnan(pv) & ((pv < 0) | (pv > 1)) & ~in_cell
    if odd.any():
        # every p-value of those sentences, so _p_clause() counts their places
        pids = p["paper_id"].tolist() if "paper_id" in p.columns else [None] * len(p)
        tids = p["text_id"].tolist() if "text_id" in p.columns else [None] * len(p)
        key = [f"{_key_part(a)}\r{_key_part(b)}" for a, b in zip(pids, tids, strict=True)]
        odd_keys = {k for k, o in zip(key, odd, strict=True) if o}
        in_sent = [i for i, k in enumerate(key) if k in odd_keys]
        q = p.iloc[in_sent].copy()
        q["expanded"] = pd.Series(sentence_of(in_sent), index=q.index, dtype="object")
        cl = _p_clause(q)
        why = _p_not_a_value(cl["before"].tolist(), cl["after"].tolist())
        drop_rows = {i for i, w in zip(in_sent, why, strict=True) if w is not None and odd[i]}
        keep = [i not in drop_rows for i in range(len(p))]
        p = p.loc[keep].reset_index(drop=True)
    if negative:
        p = p.loc[p["p_value"].notna() & (p["p_value"] >= -1)].reset_index(drop=True)
        if cache_key is not None and isinstance(paper, Paper):
            with _DERIVED_LOCK:
                _derived(paper)[cache_key] = (tok, paper._generation, p)
            return p.copy(deep=False)
        return p

    # A whole 0 or 1 is a p-value only after "=", "≈" or "~" ("0 < p < 1" bounds a probability,
    # and "p < 1" says nothing), and only when its sentence reports a test: "p = 1" is
    # otherwise often a probability or a model parameter ("with p = 1", "ARIMA values p = 0")
    texts = [None if pd.isna(t) else str(t) for t in p["text"].tolist()]
    comps = p["p_comp"].tolist()
    places = p["place"].tolist()
    whole = [
        w and pl != "table_cell"
        for w, pl in zip(grepl(f"[{_OPS}]\\s*[01]$", trimws(texts)), places, strict=True)
    ]
    if any(whole):
        idx = [i for i, w in enumerate(whole) if w]
        ok = [comps[i] in ("=", "==", "\u2248", "~") for i in idx]
        sentence = sentence_of(idx)
        zero = [p["p_value"].iloc[i] == 0 for i in idx]
        reports = _reports_test(sentence, zero)
        drop_idx = {i for i, k, r in zip(idx, ok, reports, strict=True) if not (k and r)}
        p = p.loc[[i not in drop_idx for i in range(len(p))]].reset_index(drop=True)

    # "n.s." without a p, after a test statistic: "F(1, 47) = 0.02, n.s." (#949)
    ns = _p_ns_alone(table)
    if ns is not None:
        ns["place"] = pd.Series(_p_place(ns, paper), index=ns.index, dtype=_STRING_DTYPE)
        ns["p_comp"] = pd.Series(["="] * len(ns), index=ns.index, dtype=_STRING_DTYPE)
        ns["p_value"] = pd.Series([None] * len(ns), index=ns.index, dtype=_FLOAT64_DTYPE)
        ns["p_name"] = pd.Series([None] * len(ns), index=ns.index, dtype=_STRING_DTYPE)
        p = _bind_cells(p, ns[[c for c in ns.columns if c in p.columns]])
    if cache_key is not None and isinstance(paper, Paper):
        with _DERIVED_LOCK:
            _derived(paper)[cache_key] = (tok, paper._generation, p)
        return p.copy(deep=False)
    return p


_DECIMAL_COMMA = re.compile(r"^(\d),(\d+)", re.ASCII)


def _decimal_comma(value: str) -> str:
    """A p-value written with a decimal comma (``0,037``, ``2,0e-13``) as one with a point (#647).

    The value is trimmed first: the match of a p-value inside a sentence keeps the white space
    after it (U268).
    """
    value = value.strip()
    return _DECIMAL_COMMA.sub(r"\1.\2", value, count=1)


def _p_place(p: pd.DataFrame, paper: Any) -> list[str]:
    """Where each p-value stands (port of ``.p_place()``, metacheck #736).

    "body", "figure_caption" or "table_note" (a table's caption and notes, one line of the
    text). A figure's or table's line is its ``text_id``; a paper read before 12.x (an older
    bibr file) has only its ``section_id``. A text table or strings have no figures or tables:
    every p-value is in the body.
    """
    from metacheck.papers.model import Paper, PaperList
    from metacheck.papers.tables import paper_table

    place = ["body"] * len(p)
    if not len(p) or not isinstance(paper, Paper | PaperList):
        return place
    pids = p["paper_id"].tolist() if "paper_id" in p.columns else [None] * len(p)
    tids = p["text_id"].tolist() if "text_id" in p.columns else [None] * len(p)
    sids = p["section_id"].tolist() if "section_id" in p.columns else None
    kinds = p["kind"].tolist() if "kind" in p.columns else None
    # In bibr 12+/13+ exports, a captionless table/figure (text_id=None) carries the
    # enclosing prose section's section_id (e.g. "results"); never let the pre-12.x
    # section_id fallback relabel body prose sections as table_note / figure_caption.
    _FLOAT_SECTION_TYPES = {"table", "figure", "foot", "footnote"}
    non_float_sections: set[tuple[str, str]] = set()
    secs = paper_table(paper, "section")
    if len(secs) and {"paper_id", "section_id", "section_type"} <= set(secs.columns):
        for spid, ssid, stype in zip(
            secs["paper_id"].tolist(),
            secs["section_id"].tolist(),
            secs["section_type"].tolist(),
            strict=True,
        ):
            if (
                not is_missing(ssid)
                and not is_missing(stype)
                and str(stype).strip().lower() not in _FLOAT_SECTION_TYPES
            ):
                non_float_sections.add((_key_part(spid), _key_part(ssid)))

    def mark(rows: pd.DataFrame, label: str) -> None:
        if not len(rows):
            return
        rp = rows["paper_id"].tolist()
        rt = rows["text_id"].tolist() if "text_id" in rows.columns else [None] * len(rows)
        rs = rows["section_id"].tolist() if "section_id" in rows.columns else [None] * len(rows)
        by_text = {
            (_key_part(a), _key_part(b)) for a, b in zip(rp, rt, strict=True) if not is_missing(b)
        }
        by_section = {
            (_key_part(a), _key_part(s))
            for a, b, s in zip(rp, rt, rs, strict=True)
            if is_missing(b)
            and not is_missing(s)
            and (_key_part(a), _key_part(s)) not in non_float_sections
        }
        for i in range(len(p)):
            if place[i] != "body":
                continue
            pid = _key_part(pids[i]) if "paper_id" in p.columns else _only_paper(rp)
            at = (pid, _key_part(tids[i])) in by_text
            if not at and by_section and sids is not None:
                # Schema 13 can identify prose even when the section type is missing.
                if kinds is not None and isinstance(kinds[i], str) and kinds[i] == "body":
                    continue
                at = (pid, _key_part(sids[i])) in by_section
            if at:
                place[i] = label

    mark(paper_table(paper, "table"), "table_note")
    mark(paper_table(paper, "figure"), "figure_caption")
    # bibr 12.x footnote table and v13 text.kind == "footnote"
    fn = paper_table(paper, "footnote")
    if len(fn):
        mark(fn, "footnote")
    tx = paper_table(paper, "text")
    if len(tx) and "kind" in tx.columns:
        fn_tx = tx.loc[tx["kind"].astype("string") == "footnote"]
        if len(fn_tx):
            mark(fn_tx, "footnote")
    return place


def _only_paper(paper_ids: list[Any]) -> str:
    """The paper of a single paper's figures or tables (its search result has no ``paper_id``)."""
    return _key_part(paper_ids[0]) if paper_ids else "NA"


# a p-value in a cell of a p-value column: the cell's own comparison and its number (#736)
_P_VALUE_LABEL = r"p\s*[-‐‑–−]?\s*values?"
# A qualified heading such as "Two-sided exact P value" must name the value
# itself. Searching anywhere also matches "Group value" and "Change in p-value".
_P_VALUE_HEADER = re.compile(
    rf"^(?:adjusted\s+)?{_P_VALUE_LABEL}\b"
    rf"|^{_P_SIDES}?(?:(?:exact|raw|(?:un)?adjusted)\s+)?{_P_VALUE_LABEL}\s*$",
    re.I,
)
_TRAILING_COMP = re.compile(r"(?:^|\s)([<>≤≥])$")
_CELL_SIGNS = str.maketrans("﹤﹥＜＞", "<><>")
_CELL_COMP = "[<>=~\u2248\u2264\u2265]{1,2}"
# A whole numeric cell can have a space after the sign in "1.3e− 04".
_CELL_E = rf"[eE]\s*{_SCI_MINUS}\s*{_SCI_DIGITS}"
_CELL_NUMBER = (
    rf"(?:0?\.\d+|0,\d+|1\.0+|\d\.?\d*\s*(?:{_CELL_E}|{_P_SCI_X})|{_P_SCI_TEN}|(?i:n\.?s\.?))"
)
_CELL_VALUE = rf"^\s*({_CELL_COMP})?\s*({_CELL_NUMBER})\s*[*∗⁎†‡§a-z\p{{Lm}}]*\s*$"


_CELL_VALUE_NEGATIVE = f"^\\s*({_CELL_COMP})?\\s*({_P_SIGN}\\s*(?:0?\\.\\d+|1\\.0+))\\s*[*\u2217\u204e\u2020\u2021\u00a7a-z]*\\s*$"

_HYPHEN_BREAK = re.compile(r"(?<=[a-z])- (?=[a-z])")
_P_ENDS_TEST = compile_r(
    rf"[A-Za-z]{{2}}[.)]?\s+(?:\d+\s+)?p$|"
    rf"(?:^|[\s-])(?:(?i:raw|exact|unadjusted|b?lrt)|{_P_SUBSCRIPTS})[\s-]*[pP]$",
    perl=True,
)
_P_ENDS_EXCLUDE = compile_r(
    r"\b(?:log(?:10|2)?|eta|omega|epsilon|difficulty|proportion)\b|(?:grou|shi|ste)\s+p$",
    ignore_case=True,
    perl=True,
)
_ALPHA2_START = re.compile(r"^[A-Za-z]{2}")
_NON_NUM_STRIP = re.compile("[^\\d.,eE\u2212\u2013-]")
_WORDS3_RX = re.compile(r"[A-Za-z]{3}")


def _p_ends_name(name: Any) -> bool:
    """Whether a column or row label ends in a ``p`` that names p-values (port of ``.p_ends_name()``)."""
    if is_missing(name):
        return False
    s = _HYPHEN_BREAK.sub("", sub("^.* / ", "", str(name)))
    return _P_ENDS_TEST.search(s) is not None and _P_ENDS_EXCLUDE.search(s) is None


def _no_p(cells: list[str], cell_value_rx: Any) -> bool:
    """Whether *cells* contains a number outside [0, 1] that cannot be a p-value (port of R ``no_p``)."""
    for c in cells:
        if cell_value_rx.search(c) is not None or _ALPHA2_START.search(c) is not None:
            continue
        cleaned = (
            _NON_NUM_STRIP.sub("", c)
            .replace("\u2212", "-")
            .replace("\u2013", "-")
            .replace(",", ".")
        )
        if not cleaned:
            continue
        try:
            val = float(cleaned)
        except ValueError:
            continue
        if val < 0.0 or val > 1.0:
            return True
    return False


def _p_table_cells(paper: Any, pattern: str, *, negative: bool = False) -> pd.DataFrame | None:
    """The p-values in the cells of a paper's tables (port of ``.p_table_cells()``, #736).

    A p-value written out in a cell ("p = .03"), found with *pattern*, and the value in a column
    whose header names a p-value (a header of the family "p", as the readers of statistical
    output type it), written as "p = .03" or "p < .001" with the cell's own comparison. A bare 0
    or 1 is left out: in a p column it is as often a count. Each row has place "table_cell"
    and the caption's ``text_id`` if there is one. An unlinked cell keeps its missing ID.
    """
    from metacheck.papers.model import Paper, PaperList
    from metacheck.papers.tables import paper_table
    from metacheck.statout.match_table import (
        _table_contents_depths,
        _table_effective_contents,
        _table_header_family,
        _table_split_header,
    )
    from metacheck.stats.helpers import _TEST_STAT_PATTERN, _stat_numeric_text
    from metacheck.text.table_text import _SYMBOL, VALUE_RX, _heading_family

    if not isinstance(paper, Paper | PaperList):
        return None
    tb = paper_table(paper, "table")
    if not len(tb) or not ({"contents", "html"} & set(tb.columns)):
        return None
    cell_value_rx = compile_r(_CELL_VALUE, perl=True)
    cell_rx = compile_r(_CELL_VALUE_NEGATIVE, perl=True) if negative else cell_value_rx
    hit_rx = compile_r(pattern, perl=True)
    test_rx = compile_r(_TEST_STAT_PATTERN, perl=True)
    tx = paper_table(paper, "text")
    tx_lookup: dict[tuple[Any, Any], tuple[Any, Any]] = {}
    if len(tx) and {"paper_id", "text_id"} <= set(tx.columns):
        tx_sids = tx["section_id"].tolist() if "section_id" in tx.columns else [None] * len(tx)
        tx_pids = tx["paragraph_id"].tolist() if "paragraph_id" in tx.columns else [None] * len(tx)
        for p_v, t_v, s_v, par_v in zip(
            tx["paper_id"].tolist(), tx["text_id"].tolist(), tx_sids, tx_pids, strict=True
        ):
            if not is_missing(t_v):
                tx_lookup.setdefault((str(p_v), t_v), (s_v, par_v))
    sids = tb["section_id"].tolist() if "section_id" in tb.columns else [None] * len(tb)
    tids = tb["text_id"].tolist() if "text_id" in tb.columns else [None] * len(tb)
    pids = tb["paper_id"].tolist()
    depths = _table_contents_depths(paper)
    rows: list[tuple[Any, Any, Any, Any, str]] = []
    for i in range(len(tb)):
        eff = _table_effective_contents(tb, i, depths[i])
        if eff is None:
            continue
        ct, depth = eff
        tid, sid, pid = tids[i], sids[i], pids[i]
        tx_info = None if is_missing(tid) else tx_lookup.get((str(pid), tid))
        sec_id = tx_info[0] if tx_info is not None else sid
        para_id = tx_info[1] if tx_info is not None else None
        hdr_cells, data_rows = _table_split_header(ct, depth)
        if not data_rows:
            continue
        # Normalise Lancet raised dots, fullwidth/small comparators and whitespace once per row.
        norm_rows = [
            [
                _stat_numeric_text(
                    ("" if is_missing(v) else str(v)).strip(" \t\r\n").translate(_CELL_SIGNS)
                )
                for v in row
            ]
            for row in data_rows
        ]
        # A PDF can break the heading at the hyphen ("P- value"). Without a caption
        # a bare "p" can mean a probability. Require a test statistic in the same row
        # before treating it as a p-value. An explicit p-value heading stands alone.
        no_caption = is_missing(tid)
        fam = [_heading_family(h) for h in hdr_cells]
        explicit = {
            k
            for k, h in enumerate(hdr_cells)
            if h
            and (
                _P_VALUE_HEADER.match(h.rpartition(" / ")[2])
                or (fam[k] == "p" and _P_VALUE_HEADER.match(h))
            )
        }
        test_cols = [k for k, f in enumerate(fam) if f in _SYMBOL]
        p_cols = explicit | {k for k, f in enumerate(fam) if f == "p"}
        if not no_caption:
            for k, (f, h) in enumerate(zip(fam, hdr_cells, strict=True)):
                if f is None and _p_ends_name(h):
                    col_cells = [r[k] if k < len(r) else "" for r in norm_rows]
                    if not _no_p(col_cells, cell_value_rx):
                        p_cols.add(k)
        above: list[str] = []
        previous: dict[int, str] = {}
        for row in norm_rows:
            pending: dict[int, str] = {}
            p_col = p_cols
            if no_caption and not any(k < len(row) and VALUE_RX.search(row[k]) for k in test_cols):
                p_col = explicit
            # Row-oriented p-values ("p | .92 | .80 | .41", "2. SM | p | 0.000",
            # "Anxiety | Sig. | .02 | .31"). Exclude bare "P" (phosphorus) and a
            # bare "p" followed by text cells ("p | Dropout rate | 0.3").
            label = row[:2]
            lbl_fam = _table_header_family(label)
            at_lbl: int | None = None
            for idx, (lbl, f) in enumerate(zip(label, lbl_fam, strict=True)):
                if lbl != "P" and (f == "p" or _p_ends_name(lbl)):
                    at_lbl = idx
                    break
            if not no_caption and at_lbl is not None:
                rest = row[at_lbl + 1 :]
                p_row = not _no_p(rest, cell_value_rx) and not (
                    label[at_lbl] == "p" and any(_WORDS3_RX.search(c) for c in rest)
                )
            else:
                p_row = False
            for k, cell in enumerate(row):
                if not cell:
                    continue
                # A cell spanning several columns or rows is repeated in the export:
                # skip a cell whose prefix from col 0 through k duplicates the row above.
                same_row = (
                    k > 0 and k < len(above) and any(row[:k]) and row[: k + 1] == above[: k + 1]
                )
                if same_row:
                    continue
                # In a narrow column the comparison can wrap above its value.
                # Only carry it to the very next row of that column.
                if k in p_col and (tail := _TRAILING_COMP.search(cell)):
                    pending[k] = tail[1]
                    cell = cell[: tail.start()].strip(" \t\r\n")
                    if not cell:
                        continue
                in_p_pos = k in p_col or (p_row and at_lbl is not None and k > at_lbl)
                m = cell_rx.search(cell) if in_p_pos else None
                if m is not None:
                    op = m.group(1) or (
                        "="
                        if m.group(2)[0] in "nN"
                        else (previous.get(k, "=") if k in p_col else "=")
                    )
                    rows.append((pid, sec_id, para_id, tid, f"p {op} {m.group(2)}"))
                else:
                    hits = [h.group(0) for h in hit_rx.finditer(cell)]
                    if hits:
                        # Without a caption, take a written p-value on its own or with
                        # a test, leaving out mentions in prose such as a table legend.
                        if no_caption and cell != hits[0] and not test_rx.search(cell):
                            continue
                        left_same = k > 0 and cell == row[k - 1]
                        above_same = k < len(above) and cell == above[k]
                        if (left_same or above_same) and len(cell) > len(hits[0]) + 10:
                            continue
                        rows.extend((pid, sec_id, para_id, tid, h) for h in hits)
            above = row
            previous = pending
    if not rows:
        return None
    return pd.DataFrame(
        {
            "paper_id": pd.Series([r[0] for r in rows], dtype="string"),
            "section_id": pd.Series([r[1] for r in rows], dtype="Int64"),
            "paragraph_id": pd.Series([r[2] for r in rows], dtype="Int64"),
            "text_id": pd.Series([r[3] for r in rows], dtype="Int64"),
            "text": pd.Series([r[4] for r in rows], dtype="string"),
            "place": pd.Series(["table_cell"] * len(rows), dtype="string"),
        }
    )


@functools.cache
def _ns_alone_patterns() -> tuple[tuple[Any, ...], Any]:
    """The patterns of :func:`_p_ns_alone`: "n.s." after a statistic, and a p-value before it."""
    from metacheck.stats.helpers import _TEST_STAT_HEAD

    g = _GREEK
    ns = r"(?:[nN]\.\s?[sS]\.?+|ns|NS)(?!\w)"
    comp = "[=<>\u2264\u2265\u00bc]"
    value = "[-\u2212\u00c0]?\\s*(?:\\d+(?:,\\d{3})*(?:\\.\\d+)?|\\.\\d+)"
    # "Fs < 1, ns", "all ts(19) < 1.5, ns", "F's < 1, ns"
    plural = (
        f"(?<![\\w{g}-])(?:[tFzZrUWHQBbd]|\u03b2|\u03c7\\s?[\u00b22])[0-9]{{0,2}}['\u2019]?s\\s*"
        r"(?:\([^()]{0,40}\)|\[[^\]\[]{0,40}\])?\s*"
        f"{comp}\\s*[-\u2212\u00c0]?\\s*"
    )
    stat = f"(?:{_TEST_STAT_HEAD}|{plural})(?:\\d+(?:\\.\\d+)?|\\.\\d+)"
    # at most three other values between them: "MSE = 133,716"
    item = (
        r"(?:\s*[,;]\s*(?!(?:[A-Za-z]+\s+){0,3}[pP]s?\b)[^\s,;()=<>][^,;()=<>]{0,18}"
        f"{comp}\\s*(?:{value}|\\[[^\\]\\[]{{0,30}}\\]))"
    )
    # no exact p-value of the same result directly after it. The full stop of "n.s." is matched
    # with ?+ in `ns`: given up, it would hide the p-value in "n.s. (p > 0.25)", and the result
    # would count twice
    no_p_after = (
        r"(?!\s*[,;(]?\s*(?:(?:all|both|with)\s+){0,2}[pP]s?\s*[=<>"
        "\u2264\u2265"
        r"]\s*\d*\.\d)"
    )
    # after a comma, a semicolon or a bracket: "F(1, 27) = 1.78, ns"
    mark = f"{stat}{item}{{0,3}}\\s*[)\\]]?\\s*[,;(\\[]\\s*\\K{ns}{no_p_after}"
    # after a space, written with full stops: "B = -0.08 n.s."
    dots = f"{stat}\\s+\\K[nN]\\.\\s?[sS]\\.?+(?!\\w){no_p_after}"
    # after a space, when the statistic has degrees of freedom: "t(115) = 0.58 ns". Without
    # them "ns" can be nanoseconds ("T2 = 1.62 ns")
    df = (
        f"(?<![\\w{g}-])(?:t|F|z|Z|r|\u03c7\\s?[\u00b22\u2082]?|X\\s?[2\u00b2]|H|U|W|Q)"
        "[0-9]{0,4}(?:['\u2019]?s)?\\s*"
        r"(?:\([^()]{0,40}\)|\[[^\]\[]{0,40}\])\s*\|?\s*"
        f"{comp}\\s*{value}\\s+\\K{ns}{no_p_after}"
    )
    # an exact p-value of the same result before it: "p = 0.47, d = 0.01, ns"
    p_before = (
        "(?<!\\w)[pP]s?\\s*[=<>\u2264\u2265]\\s*\\d*\\.\\d+"
        "(?:\\s*[,;]\\s*(?!(?:[A-Za-z]+\\s+){0,3}(?:t|F|z|Z|r|H|U|W|Q|\u03b2|\u03c7|X)[0-9]{0,2}"
        "(?:['\u2019]?s)?\\b)[^\\s,;()=<>][^,;()=<>]{0,18}[=<>]\\s*"
        f"{value}){{1,3}}\\s*[,;]\\s*$"
    )
    return tuple(compile_r(x, perl=True) for x in (mark, dots, df)), compile_r(p_before, perl=True)


_NS_WORD = r"(?<!\w)(?:[nN]\.\s?[sS]|ns|NS)(?!\w)"


def _p_ns_alone(table: Any) -> pd.DataFrame | None:
    """The nonsignificant results written without a p (port of ``.p_ns_alone()``, #949).

    "n.s.", "ns" or "NS" after a test statistic with its value: "F(1, 47) = 0.02, n.s.". Each
    is a row with the ``text`` "p = n.s.", as :func:`_p_table_cells` writes a cell with "n.s.";
    ``None`` when there is none. The plural names ("all Fs < 1, ns") are here and not in
    ``_TEST_STAT_HEAD``, which other checks use too.
    """
    sent = text_search(
        table, _NS_WORD, return_="sentence", perl=True, ignore_case=False, tables=False
    )
    if not len(sent):
        return None
    after_stat, p_before = _ns_alone_patterns()
    rows: list[int] = []
    for i, text in enumerate(sent["text"].tolist()):
        at = {m.start() for rx in after_stat for m in rx.finditer(text)}
        rows += [i] * sum(p_before.search(text[:k]) is None for k in at)
    if not rows:
        return None
    out: pd.DataFrame = sent.iloc[rows].reset_index(drop=True)
    out["text"] = pd.Series(["p = n.s."] * len(out), dtype="string")
    return out


def _bind_cells(p: pd.DataFrame, cells: pd.DataFrame) -> pd.DataFrame:
    """``dplyr::bind_rows(p, cells)``: the cells' rows after the text's, new columns after."""
    from metacheck._r.frames import bind_rows

    return bind_rows([p, cells])


def _key_part(x: Any) -> str:
    """One ``paste()`` part of a row key: ``NA`` is the text "NA"."""
    return "NA" if is_missing(x) else str(x)


def _empty_eq() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "text_id": pd.Series([], dtype="Int64"),
            "grp_id": pd.Series([], dtype="Int64"),
            "lhs": pd.Series([], dtype="string"),
            "df": pd.Series([], dtype="string"),
            "comp": pd.Series([], dtype="string"),
            "rhs": pd.Series([], dtype="string"),
            "paper_id": pd.Series([], dtype="string"),
        }
    )


def _sort_key(x: Any) -> tuple[int, Any]:
    """``dplyr::arrange()`` key: C-locale strings / numbers, ``NA`` last."""
    if is_missing(x):
        return (1, 0)
    return (0, x)


def _strings_table(paper: Any) -> Any:
    """A string or a sequence of strings as a text table, one row per string (other input unchanged).

    The strings are numbered ``text_id`` 1, 2, ... (``data.frame(text = paper,
    text_id = seq_along(paper))``).
    """
    if isinstance(paper, str):
        paper = [paper]
    if isinstance(paper, list | tuple) and all(isinstance(x, str) for x in paper):
        return pd.DataFrame(
            {
                "text": pd.Series(list(paper), dtype="string"),
                "text_id": pd.Series(range(1, len(paper) + 1), dtype="Int64"),
            }
        )
    return paper


def extract_eq(paper: Any, tables: bool = True) -> pd.DataFrame:
    """List all equations in the text (port of ``extract_eq()``).

    This is metacheck's canonical extractor for reported statistics: one row
    per ``name (df) <op> value`` fragment, with the columns ``text_id``,
    ``grp_id`` (the sentence group: the rank of the sentence's ``text_id``
    within its paper), ``lhs``, ``df`` (e.g. ``"(2, 57)"`` or ``NA``), ``comp``,
    ``rhs`` and ``paper_id``, sorted by ``paper_id``, ``text_id`` and
    ``grp_id``. *paper* can also be a text table or strings (numbered
    ``text_id`` 1, 2, ...; ``text_id`` and ``paper_id`` are ``NA`` when a table
    has none).

    With *tables*, the equations in the cells of the paper's tables are listed too, each table
    row read as one line of text (:func:`~metacheck.text.text_search`); such a row has a
    ``text_id`` of 1,000,000,000 or more.
    """
    from metacheck.stats.helpers import (
        _stat_chi_join,
        _stat_decimal_point,
        _stat_df_brackets,
        _stat_eta_lookalike,
        _stat_formatted_text,
    )

    table = _strings_table(paper)
    whole: Doc | None = None
    if tables and isinstance(table, Paper | PaperList):
        whole = search_doc(table, tables=True)[0]
        table = whole.base_frame()
    source = table
    # "p = 0·0079" in the style of The Lancet (#648), and "χ 2 (10) = 9.61": the chi joined to
    # its 2 (#351)
    # "ƞp2 = .03": a letter that looks like eta read as eta (#748)
    # "F1,97 = 393.17" read as "F(1, 97) = 393.17" (#569)
    # plus bibr text.formatted superscripts/subscripts (10^-4, ηp², R², g_av)
    table = _stat_df_brackets(
        _stat_eta_lookalike(_stat_chi_join(_stat_decimal_point(_stat_formatted_text(table))))
    )
    if whole is not None and table is source:
        doc = whole
    elif isinstance(table, pd.DataFrame):
        doc = Doc.from_frame(table.copy(deep=False))
    else:
        doc = search_doc(table)[0]
    if "text" in doc.missing:  # its first column is searched instead, as text_search() does
        return _eq_of_table(doc.base_frame())
    return eq_table(doc)


def eq_table(doc: Doc, *, normalise: bool = False) -> pd.DataFrame:
    """:func:`extract_eq` of the sentences of *doc* (a paper's, or a table's).

    metacheck searches the sentences that have an operator (``text_search()``
    with the list of operators: pattern by pattern, references skipped), then
    the statistics in the text that search returned (cleaned once). The source
    sentence of each statistic is its row, so no sentence is dropped as a
    duplicate. A sentence without a statistic gives no row, so the statistics
    are extracted without first detecting them (``text_search()`` did both).
    """
    texts = doc.text
    by_op: list[list[int]] = [[] for _ in _OPERATORS]
    ops = _OPERATORS
    for i in bits(doc.body):
        s = texts[i]
        if not s:
            continue
        for op_idx, op in enumerate(ops):
            if op in s:
                by_op[op_idx].append(i)
                break
    rows = [i for bucket in by_op for i in bucket]
    if not rows:
        return _empty_eq()
    stage = doc.stage_text(rows, 1)
    if normalise:
        from metacheck.stats.helpers import (
            _df_brackets,
            _stat_chi_join_text,
            _stat_decimal_point_text,
            _stat_eta_lookalike_text,
        )

        stage = _df_brackets(
            _stat_eta_lookalike_text(_stat_chi_join_text(_stat_decimal_point_text(stage)))
        )
    hits = regextract_all(_EQ_PATTERN, stage, True, True)
    source = [i for i, h in zip(rows, hits, strict=True) for _ in h]
    if not source:
        return _empty_eq()
    pids = doc.values("paper_id")
    return _eq_frame(
        [h for each in hits for h in each],
        doc.take_series("text_id", source),
        doc.take_series("paper_id", source),
        [None if is_missing(pids[i]) else pids[i] for i in source],
    )


def _eq_of_table(table: pd.DataFrame) -> pd.DataFrame:
    """:func:`extract_eq` of a table without a ``text`` column, searched as metacheck does."""
    eq = text_search(table, list(_OPERATORS))
    eq = text_search(eq, _EQ_PATTERN, return_="match", perl=True, ignore_case=True)
    if not isinstance(eq, pd.DataFrame):  # pragma: no cover - strings became a table
        raise TypeError("argument is of length zero")
    if len(eq) == 0:
        return _empty_eq()
    return _eq_frame(
        [str(t) for t in eq["text"].tolist()],
        eq["text_id"].reset_index(drop=True),
        eq["paper_id"].reset_index(drop=True),
        [None if is_missing(v) else v for v in eq["paper_id"].tolist()],
    )


_TEN_POWER = compile_r(
    f"^10(?=\\s|\\^|[\u2212\u2013\u2014\u00c0\u207b])\\s*\\^?\\s*{_SCI_MINUS}\\s*{_SCI_DIGITS}$",
    perl=True,
)


def _sub_ten(v: str) -> str:
    """A value "10 -15" (10 to a power, also with a dash or superscripts) read as "10"."""
    return "10" if _TEN_POWER.search(v) else v


_DF_PAREN_RX = compile_r(r"(?:\([^)]*\))", perl=True)
_WS_COLLAPSE_RX = re.compile(r"\s+")
_IS_P_LHS_RX = compile_r(
    f"^[pP](?:s|-?values?|['\u2019]s)?(?:[\\s_-]?{_P_SUBSCRIPTS})?$", perl=True
)
_SINGLE_DIGIT_RX = re.compile(r"^[0-9]$")


def _eq_frame(
    texts: list[str],
    text_id: pd.Series,
    paper_id: pd.Series,
    paper_ids: list[Any],
) -> pd.DataFrame:
    """The eq table of the statistics *texts*, found in sentences *text_id* of papers *paper_ids*."""
    from metacheck._dtypes import FLOAT64 as _FLOAT64_DTYPE
    from metacheck._dtypes import STRING as _STRING_DTYPE

    df_rx = _DF_PAREN_RX
    dfs: list[str | None] = []
    for i, t in enumerate(texts):
        if "(" not in t:
            dfs.append(None)
            continue
        m = df_rx.search(t)
        if m is None:
            dfs.append(None)
            continue
        dfs.append(m.group(0))
        texts[i] = _WS_COLLAPSE_RX.sub(" ", t.replace(m.group(0), "", 1))

    comps = regextract(_OP_RUN, texts, perl=True)
    if any(c is None for c in comps):
        raise IndexError("subscript out of bounds")
    lhs: list[str] = []
    rhs: list[str] = []
    for parts in strsplit(texts, _OP_SPLIT):
        if len(parts) < 2:
            raise IndexError("subscript out of bounds")
        lhs.append(parts[0])
        rhs.append(parts[1])
    lhs = trimws(lhs)
    rhs = trimws(rhs)
    # a Unicode minus becomes "-", without the space a leading one may have
    # ("− 0.12" gives "-0.12"); metacheck matched no such value (U205). So does a
    # leading en dash (U290).
    rhs = gsub(f"^(?:{_MINUS_SIGN}\\s?|–\\s*)", "-", rhs, perl=True)
    rhs = gsub(_MINUS_SIGN, "-", rhs, fixed=True)
    # "10 -15" is 10 to a power only for a p-value; for another statistic the value stays "10",
    # as before (#642)
    is_p_rx = _IS_P_LHS_RX
    rhs = [
        v if (isinstance(name, str) and is_p_rx.search(name) is not None) else _sub_ten(v)
        for name, v in zip(lhs, rhs, strict=True)
    ]

    # set group equal to sentence for now: each sentence is numbered within its
    # own paper, by the rank of its text_id among the paper's text_ids (a missing
    # one last); 0.4.x, metacheck U10
    tid_list = text_id.tolist()
    ranks: dict[Any, dict[Any, int]] = {}
    by_paper: dict[Any, list[Any]] = {}
    for pid, tid in zip(paper_ids, tid_list, strict=True):
        by_paper.setdefault(pid, []).append(None if is_missing(tid) else tid)
    for pid, tids in by_paper.items():
        present = sorted({t for t in tids if t is not None})
        order = present + ([None] if None in tids else [])
        ranks[pid] = {t: i + 1 for i, t in enumerate(order)}
    grp: list[float] = [
        float(ranks[pid][None if is_missing(tid) else tid])
        for pid, tid in zip(paper_ids, tid_list, strict=True)
    ]

    out = pd.DataFrame(
        {
            "text_id": text_id,
            "grp_id": pd.Series(grp, dtype=_FLOAT64_DTYPE),
            "lhs": pd.Series(lhs, dtype=_STRING_DTYPE),
            "df": pd.Series(dfs, dtype=_STRING_DTYPE),
            "comp": pd.Series(comps, dtype=_STRING_DTYPE),
            "rhs": pd.Series(rhs, dtype=_STRING_DTYPE),
            "paper_id": paper_id,
        }
    )
    single_digit = _SINGLE_DIGIT_RX
    keep = [not (isinstance(name, str) and single_digit.match(name) is not None) for name in lhs]
    if not all(keep):
        out = out.loc[keep]
    pids = out["paper_id"].tolist()
    tids = out["text_id"].tolist()
    gids = out["grp_id"].tolist()
    order = sorted(
        range(len(out)),
        key=lambda i: (_sort_key(pids[i]), _sort_key(tids[i]), _sort_key(gids[i])),
    )
    return out.iloc[order].reset_index(drop=True)


def _detect_live_data(paper: Any) -> pd.DataFrame:
    """Sentences indicating live data collection (was ``.detect_live_data()``).

    Searches for participant recruitment, informed consent, online
    recruitment platforms, student pools, inclusion/exclusion criteria and
    animal data collection. metacheck 0.4.4.37 removed it (``ethics_check`` now sorts a
    paper by where its data came from, ``.data_source()``, D162); pytacheck keeps it as
    its own helper for the data package (``metacheck.datapackage``), whose documents
    have no data-source rule.
    """
    return cast(pd.DataFrame, text_search(paper, list(_LIVE_WORDS)))
