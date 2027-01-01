"""Effect Sizes in t-tests and F-tests (port of ``inst/modules/stat_effect_size.R``).

The R module defines its helpers (``parse_t_stats()``, ``parse_d_stats()``,
``parse_f_stats()``, ``parse_eta_stats()``, ``classify_d_coherence()``,
``classify_f_coherence()``, ``label_lhs()``, ``build_rows()`` and
``count_coh()``) inside the module function; they are the private
``_functions`` below. The parsers return lists of tuples (one per row of the
data frame R builds) instead of small data frames, and the per-test coherence
checks run over plain lists, which keeps the module fast on large corpora.

Numbers are read and printed as R does it, not as Python's correctly rounded
conversions do: ``as.numeric()`` is ``R_strtod()`` in long double (``_num()``)
and ``as.character()``/``format()`` find the significant digits in long double
(``_format_real()``). On near-ties both differ from ``float()``/``repr()`` in
the last digit of the implied effect sizes.
"""

from __future__ import annotations

import functools
import math
import re
import unicodedata
import warnings
from collections import defaultdict, deque
from collections.abc import Iterable, Iterator, Sequence
from typing import Any, NamedTuple, cast

import pandas as pd
import regex

from metacheck._values import is_missing
from metacheck.module import module
from metacheck.stats.helpers import (
    _df_brackets,
    _stat_chi_join_text,
    _stat_decimal_point_text,
    _stat_eta_lookalike_text,
    _stat_formatted_text,
    _stat_numeric_text,
    _zero_counts,
)

# ---------------------------------------------------------------------------
# Patterns (R string literals translated to regexes; see docs/PORTING.md)
# ---------------------------------------------------------------------------

_NUM = r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)"

# parse_t_stats(): perl = TRUE
_T_PATTERN = r"\bt\s*\(\s*([0-9]+(?:\.[0-9]+)?)\s*\)\s*=\s*" + _NUM

# parse_d_stats(): perl = TRUE; a subscript may follow an underscore ("g_av",
# "d_z"), as in metacheck since afda8a2 (U218)
_D_PATTERN = (
    r"(?i)\b"
    r"(hedge(?:'|’)?s\s+g[\s_]*(?:av|z|rm|s)?|cohen(?:'|’)?s\s+d[\s_]*[zs]|cohen(?:'|’)?s\s+d|"
    r"d[\s_]*[zs]|d|g[\s_]*(?:av|z|rm|s)?)"
    r"\b\s*([=≈<>≤≥]{1,3})\s*" + _NUM
)

_D_PREFIX = re.compile(r"^(?:hedge.{0,3}s|cohen.{0,2}s)\s+", re.I)
_SUBSCRIPTED_G = re.compile(r"^(?:g[ _]?(?:av|rm|s)|gs)$")

# "eta squared" / "partial omega-squared" / "adjusted R-squared" written in words
_SQUARED_WORDS = re.compile(
    r"\b(?:(?:partial\s+)?(?:eta|omega)|(?:adjusted\s+)?R)[\s-]+squared\b", re.I
)
# what follows "t = 3" when it counts: "t = 1, ..., T", "t = 1, 2,", "t = 1...", "t = 1 to T"
_T_COUNTER_TAIL = r",\s*(?:\.\.\.|…|\d+\s*,)|\.\.\.|…|to\s+[A-Z]\b"
_T_TIME_TAIL = (
    r"(?:ms|s|secs?|seconds?|mins?|minutes?|h|hrs?|hours?|days?|weeks?|months?|years?)\b"
    r"|[×x*]\s*10"
)

# parse_f_stats(): perl = TRUE
_F_PATTERN = r"\bF\s*\(\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*\)\s*=\s*" + _NUM

# parse_eta_stats(): perl = TRUE
_ETA_SPLIT = r"\s*;\s*"
_ETA_PATTERN = r"(?i)^\s*" r"([^=≈<>≤≥;]+?)" r"\s*([=≈<>≤≥]{1,3})\s*" + _NUM + r"(%?)\s*$"

# label_lhs(): F-tests accept decimal degrees of freedom (sphericity / mixed models)
_F_DF_PATTERN = r"^\(\s*[0-9]+(?:\.[0-9]+)?\s*,\s*[0-9]+(?:\.[0-9]+)?\s*\)$"

_TOL = 0.01

# a change in R-squared or an adjusted one, written next to an R-squared (#748)
_R2_CHANGE = re.compile(r"(?i)(\u0394|\u03b4|delta|adj(usted)?)\s*r|additional variance")
# eta written as the letter n ("np2", "n2p", "np²", "n_p^2"; #748), without spaces, "_" and "^"
_N_ETA = re.compile(r"^n(p2|2p)$")
# a test value's thousands separator ("F(1, 473) = 3,193"; #748)
_THOUSANDS = r"(?<=\d),(?=\d{3}(?!\d))"
# the share of variance a model explains, in words ("accounting for 42% of the variance")
_PCT_VARIANCE = re.compile(
    r"(?i)(?:\b(?:additional|further|extra|incremental|unique|uniquely\s+\w+)\s+)?"
    r"\b\d+(?:\.\d+)?\s*%\s+of\s+(?:the\s+)?(?:total\s+)?variance\b"
    r"(?:[^.,;(]*\b(?:above|beyond)\b)?",
    re.ASCII,
)

# R's largest integer (.Machine$integer.max)
_INT_MAX = 2147483647

_TEST_KINDS = ("t-test", "F-test")

_GUIDANCE = [
    "For metascientific articles demonstrating that effect sizes are often not reported:",
    "* Peng, C.-Y. J., Chen, L.-T., Chiang, H.-M., & Chiang, Y.-C. (2013). The Impact of APA "
    "and AERA Guidelines on Effect Size Reporting. Educational Psychology Review, 25(2), "
    "157–209. doi:[10.1007/s10648-013-9218-2](https://doi.org/10.1007/s10648-013-9218-2).",
    "For educational material on reporting effect sizes:",
    "* [Guide to Effect Sizes and Confidence Intervals]"
    "(https://matthewbjane.quarto.pub/guide-to-effect-sizes-and-confidence-intervals/)",
]

_NO_TESTS = "No t-tests or F-tests were detected."


_D_COLUMNS = (
    "d_reported",
    "d_reported_text",
    "t_value",
    "df",
    "d_implied_paired_dz",
    "d_implied_paired_drm_r05",
    "d_implied_indep_equal_n",
    "d_implied_indep_unequal_min",
    "d_implied_indep_unequal_max",
    "d_implied_paired_gz",
    "d_implied_indep_equal_n_g",
    "d_implied_n",
    "d_coherence",
    "d_coherence_assumption",
    "d_coherence_note",
)

_F_COLUMNS = (
    "f_reported",
    "f_reported_text",
    "df1",
    "df2",
    "eta_implied_partial",
    "omega_implied_partial",
    "eta_coherence",
    "eta_coherence_assumption",
    "eta_coherence_note",
)

_REPORT_COLS = {
    "text": "Sentence",
    "es": "Effect Size",
    "test_text": "Reported Test",
    "test": "Test Type",
    "d_coherence": "d Coherence",
    "d_coherence_assumption": "d Assumption",
    "d_coherence_note": "d Coherence Note",
    "eta_coherence": "eta Coherence",
    "eta_coherence_assumption": "eta Assumption",
    "eta_coherence_note": "eta Coherence Note",
}


# ---------------------------------------------------------------------------
# R scalar semantics
# ---------------------------------------------------------------------------


def _tolower(s: str | None) -> str | None:
    """R ``tolower()``: one-to-one lower-casing (``towlower``)."""
    if s is None:
        return None
    if s.isascii():
        return s.lower()
    out = []
    for c in s:
        low = c.lower()
        out.append(low if len(low) == 1 else low[0])
    return "".join(out)


# ---------------------------------------------------------------------------
# as.numeric(): R_strtod() in long double
# ---------------------------------------------------------------------------
#
# R's as.numeric() of a string is R_strtod() (src/main/util.c), which reads the
# digits and scales by powers of ten in 80-bit long double (64-bit mantissa)
# before rounding to double. That double rounding is not always the correctly
# rounded result Python's float() gives: as.numeric("0.8050473192") is one ulp
# above float("0.8050473192"), which can change the 15 significant digits of
# the implied effect sizes. Long double values are ``(m, e)`` = ``m * 2**e``.

_LD_BITS = 64
_DBL_MAX_INT = int(float.fromhex("0x1.fffffffffffffp+1023"))
_LD_TEN = (10, 0)
_LD_ONE = (1, 0)


def _ld_round(
    m: int, e: int, sticky: bool = False, bits: int = _LD_BITS, emin: int | None = None
) -> tuple[int, int]:
    """Round ``m * 2**e`` (plus a nonzero tail if *sticky*) to *bits* bits, half to even."""
    if m == 0:
        return 0, 0
    shift = m.bit_length() - bits
    if emin is not None:
        shift = max(shift, emin - e)
    if shift <= 0:
        return m, e
    hi = m >> shift
    rem = m - (hi << shift)
    half = 1 << (shift - 1)
    if rem > half or (rem == half and (sticky or hi & 1)):
        hi += 1
    return hi, e + shift


def _ld_mul(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    return _ld_round(a[0] * b[0], a[1] + b[1])


def _ld_div(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    (ma, ea), (mb, eb) = a, b
    if ma == 0:
        return 0, 0
    k = max(0, mb.bit_length() - ma.bit_length() + _LD_BITS + 2)
    q, r = divmod(ma << k, mb)
    return _ld_round(q, ea - eb - k, sticky=r != 0)


def _ld_add_int(a: tuple[int, int], d: int) -> tuple[int, int]:
    m, e = a
    if e >= 0:
        return _ld_round((m << e) + d, 0)
    return _ld_round(m + (d << -e), e)


def _ld_pow10(n: int, op: Any, fac: tuple[int, int]) -> tuple[int, int]:
    """R's ``for (n...; n; n >>= 1, p10 *= p10) if (n & 1) fac = op(fac, p10)``."""
    p10 = _LD_TEN
    while n:
        if n & 1:
            fac = op(fac, p10)
        n >>= 1
        if n:
            p10 = _ld_mul(p10, p10)
    return fac


def _ld_pow10_exact(k: int) -> tuple[int, int]:
    """``10^k`` rounded to long double (glibc ``powl(10, k)``, assumed correctly rounded)."""
    if k >= 0:
        return _ld_round(10**k, 0)
    den = 10**-k
    s = den.bit_length() + _LD_BITS + 2
    q, r = divmod(1 << s, den)
    return _ld_round(q, -s, sticky=r != 0)


# format.c's tbl[] of powers of ten: long doubles initialised from *double*
# literals, so 1e23..1e27 are not exact
_TBL: list[tuple[int, int]] = [
    (n, -(d.bit_length() - 1)) for n, d in (float(10**k).as_integer_ratio() for k in range(28))
]


def _drop_trailing0(s: str) -> str:
    """The trailing-zero removal of R's ``EncodeRealDrop0()``."""
    dot = s.find(".")
    if dot < 0:
        return s
    end = dot + 1
    while end < len(s) and s[end].isdigit():
        end += 1
    keep = end
    while keep > dot + 1 and s[keep - 1] == "0":
        keep -= 1
    if keep == dot + 1:
        keep = dot
    return s[:keep] + s[end:]


def _format_real(x: float, digits: int, drop0: bool) -> str:
    """R ``formatReal()`` + ``EncodeReal0()`` of one double (``as.character()``/``format()``).

    R finds the significant digits (``scientific()`` in src/main/format.c) by
    scaling ``|x|`` by a power of ten in long double and rounding to an integer,
    which on near-ties is not what correctly rounded decimal conversion gives
    (``as.character(0x1.9714938037f2cp-1)`` is ``"0.79507885875862"``, not
    ``"0.795078858758619"``). Fixed notation is used when it is not wider than
    scientific (``scipen = 0``). ``as.character()`` then drops trailing zeros.
    """
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Inf" if x > 0 else "-Inf"
    if x == 0:
        return "0"
    neg = int(x < 0)
    r = -x if neg else x
    num, den = r.as_integer_ratio()
    r_ld = (num, -(den.bit_length() - 1))  # den is a power of two
    kp = math.floor(math.log10(r)) - digits + 1
    if 0 < kp <= 27:
        r_prec = _ld_div(r_ld, _TBL[kp])
    elif -27 <= kp < 0:
        r_prec = _ld_mul(r_ld, _TBL[-kp])
    elif kp == 0:
        r_prec = r_ld
    else:
        r_prec = _ld_div(r_ld, _ld_pow10_exact(kp))
    m, e = r_prec
    if (m << e if e >= 0 else m) < (10 ** (digits - 1) if e >= 0 else 10 ** (digits - 1) << -e):
        r_prec = _ld_mul(r_prec, _LD_TEN)
        kp -= 1
    # alpha = nearbyintl(r_prec): round half to even
    m, e = r_prec
    if e >= 0:
        alpha = m << e
    else:
        alpha, rem = divmod(m, 1 << -e)
        half = 1 << (-e - 1)
        if rem > half or (rem == half and alpha & 1):
            alpha += 1
    nsig = digits
    for _ in range(digits):
        if alpha % 10 == 0:
            alpha //= 10
            nsig -= 1
        else:
            break
    if nsig == 0 and digits > 0:
        nsig = 1
        kp += 1
    kpower = kp + digits - 1
    # rounding may widen the number: 9996 with 3 digits is 1e+04 in scientific
    rgt = min(max(digits - kpower, 0), 27)
    fuzz = 0.5 / float(10**rgt)
    widens = False
    if 0 < kpower <= 27:
        fm, fe = fuzz.as_integer_ratio()
        fe = -(fe.bit_length() - 1)
        tm, te = _TBL[kpower]
        # tbl[kpower] - fuzz in long double
        lm, le = _ld_round((tm << (te - fe)) - fm, fe)
        # r < lm * 2^le, exactly (r = num / 2^-r_ld[1])
        shift = r_ld[1] - le
        widens = (num << shift) < lm if shift >= 0 else num < (lm << -shift)
    left = kpower + 1 - int(widens)
    sleft = neg + (1 if left <= 0 else left)
    rgt = max(nsig - left, 0)
    if left < 0:
        sleft = 1 + neg
    w_fixed = sleft + rgt + (rgt != 0)
    e_digits = 2 if (left > 100 or left <= -99) else 1
    d = nsig - 1
    w = neg + (d > 0) + d + 4 + e_digits
    if w_fixed <= w:
        s = f"{x:.{rgt}f}".rjust(w_fixed)
    else:
        s = (f"{x:#.{d}e}" if d else f"{x:.0e}").rjust(w)
    return _drop_trailing0(s) if drop0 else s


@functools.lru_cache(maxsize=65536)
def _num(x: str) -> float:
    """R ``as.numeric()`` of a string matched by the number patterns (``R_strtod()``).

    *x* is ``[-+]?(\\d+(\\.\\d*)?|\\.\\d+)([eE][-+]?\\d+)?``. Beyond 4900 digits
    (mantissa or exponent) long double could overflow; ``float()`` is used there.
    """
    sign = -1.0 if x[:1] == "-" else 1.0
    body = x.lstrip("+-")
    mant, _, exp = body.replace("E", "e").partition("e")
    whole, _, frac = mant.partition(".")
    digits = whole + frac
    ndigits = len(digits)
    if ndigits > 4900 or len(exp.lstrip("+-")) > 4:
        return float(x)
    expn = int(exp or "0") - len(frac)
    ans = (0, 0)
    for c in digits:
        ans = _ld_add_int(_ld_mul(_LD_TEN, ans), ord(c) - 48)
    # avoid unnecessary underflow for large negative exponents
    if expn + ndigits < -300:
        for _ in range(ndigits):
            ans = _ld_div(ans, _LD_TEN)
        expn += ndigits
    if expn < -307:  # use underflow, not overflow
        ans = _ld_mul(ans, _ld_pow10(-expn, _ld_div, _LD_ONE))
    elif expn < 0:  # positive powers are exact
        ans = _ld_div(ans, _ld_pow10(-expn, _ld_mul, _LD_ONE))
    elif ans[0] != 0:
        ans = _ld_mul(ans, _ld_pow10(expn, _ld_mul, _LD_ONE))
    m, e = ans
    # explicit overflow to infinity
    if m and (m << e if e >= 0 else m) > (_DBL_MAX_INT if e >= 0 else _DBL_MAX_INT << -e):
        return sign * math.inf
    m, e = _ld_round(m, e, bits=53, emin=-1074)
    return sign * math.ldexp(m, e)


@functools.lru_cache(maxsize=65536)
def _chr(x: float) -> str:
    """R ``as.character()`` of a double (``NaN``/``Inf`` included): 15 significant digits."""
    return _format_real(x, 15, drop0=True)


def _fdiv(a: float, b: float) -> float:
    """IEEE division, as R's ``/`` (no ``ZeroDivisionError``)."""
    try:
        return a / b
    except ZeroDivisionError:
        if a == 0 or math.isnan(a):
            return math.nan
        return math.copysign(math.inf, a) * math.copysign(1.0, b)


def _le(a: float, b: float) -> bool | None:
    """R ``a <= b`` (``NA`` -> ``None``)."""
    if math.isnan(a) or math.isnan(b):
        return None
    return a <= b


def _any(values: Iterable[bool | None]) -> bool | None:
    """R ``any()``: ``TRUE`` wins, else ``NA`` if any ``NA``, else ``FALSE``."""
    na = False
    for v in values:
        if v is None:
            na = True
        elif v:
            return True
    return None if na else False


def _fits(
    reported: float,
    comp: str,
    lo: float,
    hi: float,
    tol: float,
    *,
    signed: bool = False,
) -> bool | None:
    """Whether a reported effect size agrees with the implied values ``lo``..``hi``.

    Sizes are compared as absolute values unless *signed* is True (adjusted R²).
    "=" (and "≈") agrees within *tol*; a reported bound agrees when some implied
    value is on its side ("d > 0.4" with an implied 0.55, "ηp2 < .001" with an
    implied .0002). A negative bound flips its direction ("d < -0.4" is |d| > 0.4)
    when compared as an absolute value.
    """
    if math.isnan(reported) or math.isnan(lo) or math.isnan(hi):
        return None
    upper = any(c in comp for c in "<≤≪")
    lower = any(c in comp for c in ">≥≫")
    if not signed and reported < 0 and upper != lower:
        upper, lower = lower, upper
    value = reported if signed else abs(reported)
    if upper and not lower:
        return lo <= value + tol
    if lower and not upper:
        return hi >= value - tol
    if lo == hi:  # R: abs(a - implied) <= tol
        return abs(value - lo) <= tol
    return lo - tol <= value <= hi + tol  # R: a >= min - tol & a <= max + tol


def _exact_first(stats: list[Any]) -> list[Any]:
    """A bound ("all ds < 0.20") next to an exact effect size is mostly that of other tests."""
    exact = [s for s in stats if not any(c in s.comp for c in "<>≤≥")]
    return exact if exact else stats


def _cond(x: bool | None) -> bool:
    """R ``if (x)``: an ``NA`` condition is an error."""
    if x is None:
        raise ValueError("missing value where TRUE/FALSE needed")
    return x


def _round0(x: float) -> float:
    """R ``round(x)`` (half to even; non-finite values unchanged)."""
    return x if not math.isfinite(x) else float(round(x))


def _format(x: float) -> str:
    """R ``format(x)`` of a double (7 significant digits)."""
    return _format_real(x, 7, drop0=False)


# ---------------------------------------------------------------------------
# Parsers (R: parse_t_stats(), parse_d_stats(), parse_f_stats(), parse_eta_stats())
# ---------------------------------------------------------------------------


class _TStat(NamedTuple):
    match_text: str
    t_value: float
    df: float


class _DStat(NamedTuple):
    label: str
    d_value: float
    d_text: str
    comp: str = "="


class _FStat(NamedTuple):
    match_text: str
    f_value: float
    df1: float
    df2: float


class _EtaStat(NamedTuple):
    label: str
    eta_value: float
    eta_text: str
    comp: str = "="


def _hits(pattern: str, text: str | None) -> list[list[str]]:
    """``regmatches(gregexpr())`` hits with their capture groups (``perl = TRUE``).

    Each hit is ``[match, group1, ...]`` (unmatched groups ``""``). The
    patterns cannot match the empty string, so R's ``gregexpr()`` hits are
    exactly ``finditer()``'s.
    """
    from metacheck._r.regex import compile_r

    if is_missing(text) or text == "":
        return []
    rx = compile_r(pattern, perl=True)
    return [
        [m.group(0), *(x if x is not None else "" for x in m.groups())]
        for m in rx.finditer(cast(str, text))
    ]


def _parse_t_stats(test_text: str | None) -> list[_TStat]:
    """Port of ``stat_effect_size.R::parse_t_stats()``: every ``t(df) = value``."""
    return [_TStat(g[0], _num(g[2]), _num(g[1])) for g in _hits(_T_PATTERN, test_text)]


def _parse_d_stats(es_text: str | None) -> list[_DStat]:
    """Port of ``stat_effect_size.R::parse_d_stats()``: every Cohen's d / dz and Hedges' g value."""
    from metacheck._r.base import trimws
    from metacheck._r.regex import gsub

    out = []
    for g in _hits(_D_PATTERN, es_text):
        label = gsub(r"\s+", " ", _tolower(trimws(g[1])))
        out.append(_DStat(label, _num(g[3]), g[0], g[2]))
    return out


def _parse_f_stats(test_text: str | None) -> list[_FStat]:
    """Port of ``stat_effect_size.R::parse_f_stats()``: every ``F(df1, df2) = value``."""
    return [_FStat(g[0], _num(g[3]), _num(g[1]), _num(g[2])) for g in _hits(_F_PATTERN, test_text)]


@functools.lru_cache(maxsize=4096)
def _es_name(x: str) -> str:
    """Port of ``stat_effect_size.R::es_name()``: canonical effect-size name."""
    from metacheck._r.regex import compile_r

    s = compile_r(r"[^\p{L}\p{N}]", perl=True).sub("", (_tolower(x) or "").replace("²", "2"))
    s = compile_r(r"^(?:cohen|hedge)s{0,2}(?=[dfg])", perl=True).sub("", s)
    s = re.sub(r"^betas?$", "β", s)
    s = re.sub(r"^(partial)?eta", r"\1η", s)
    s = compile_r(r"(?<=r)sq$|squared$", perl=True).sub("2", s)
    s = re.sub(r"^([dg]|ηp?2)s$", r"\1", s)
    return re.sub(r"^(?:partialηp?2|η2p)$", "ηp2", s)


@functools.lru_cache(maxsize=4096)
def _eta_label(raw_label: str) -> str:
    """The effect-size type of a ``parse_eta_stats()`` label."""
    from metacheck._r.regex import grepl

    def has(pattern: str) -> bool:
        return bool(grepl(pattern, raw_label))

    es = _es_name(raw_label)
    if has("^ξ|^bf"):
        return "non_checkable"
    if bool(grepl("^f2?$", es)):
        return "cohens_f"
    if has("ω") or has("omega"):
        # Omega squared (partial or not) depends on the total sample size N which
        # cannot yet be recovered.
        return "non_checkable"
    if es in ("r2", "varianceexplained"):
        # R-squared of a regression model, checked against its F test (metacheck #748); an
        # adjusted R-squared or a change in R-squared is not checkable
        return "r_squared"
    if has("beta|theta|zeta") or not (has("\u03b7") or has("eta")):
        return "non_checkable"
    return "partial_eta_squared" if has("partial") or has("p") else "eta_squared"


def _after_partial(sentence: str | None, lhs: str, comp: str, value: str) -> bool:
    """Whether this value follows the word "partial" in *sentence* ("partial η2 = .12")."""
    if not isinstance(sentence, str) or not lhs or not value:
        return False
    return set(_qualifiers(sentence, "partial", lhs, comp, value)) == {True}


def _parse_eta_stats(es_text: str | None, sentence: str | None = None) -> list[_EtaStat]:
    """Port of ``stat_effect_size.R::parse_eta_stats()``: labelled eta-family values."""
    from metacheck._r.base import trimws
    from metacheck._r.regex import gsub, regexec, strsplit

    if is_missing(es_text) or es_text == "":
        return []
    parts = trimws(strsplit(es_text, _ETA_SPLIT, perl=True))
    out = []
    for x in parts:
        g = regexec(_ETA_PATTERN, x, perl=True)
        if len(g) == 0:
            continue
        lhs = trimws(g[1])
        raw_label = _tolower(lhs)
        raw_label = gsub(r"\s+", "", raw_label)
        raw_label = gsub("²", "2", raw_label)
        label = _eta_label(raw_label)
        if label == "eta_squared" and _after_partial(sentence, lhs, g[2], g[3]):
            label = "partial_eta_squared"
        val = _num(g[3]) / (100.0 if g[4] == "%" else 1.0)
        out.append(_EtaStat(label, val, x, g[2]))
    return out


# ---------------------------------------------------------------------------
# Coherence checks (R: classify_d_coherence(), classify_f_coherence())
# ---------------------------------------------------------------------------


# group-size splits evaluated per block, so a huge df needs no huge arrays
_UNEQUAL_BLOCK = 1 << 20


def _unequal_d(n_total: int, abs_t: float) -> Iterator[tuple[int, Any]]:
    """R ``abs_t * sqrt(1 / n1 + 1 / n2)`` for ``n1 <- 2:(n_total - 2)``, ``n2 <- n_total - n1``.

    Yields ``(first n1, d values)`` blocks in order; the same IEEE operations as R.
    """
    import numpy as np

    for start in range(2, n_total - 1, _UNEQUAL_BLOCK):
        n = np.arange(start, min(start + _UNEQUAL_BLOCK, n_total - 1), dtype=np.float64)
        d = np.divide(1.0, n)
        np.subtract(n_total, n, out=n)
        np.divide(1.0, n, out=n)
        d += n
        np.sqrt(d, out=d)
        d *= abs_t
        yield start, d


def _classify_d_coherence(
    test: str | None, test_text: str | None, es_text: str | None, tol: float = _TOL
) -> dict[str, str | None]:
    """Port of ``stat_effect_size.R::classify_d_coherence()``.

    Checks a reported Cohen's d against the d implied by ``t(df)`` under the
    paired (dz), independent equal-n and independent unequal-n designs.
    """
    import numpy as np

    out: dict[str, str | None] = dict.fromkeys(_D_COLUMNS)

    if is_missing(test) or test != "t-test":
        return out

    t_stats = _parse_t_stats(test_text)
    if len(t_stats) == 0:
        out["d_coherence"] = "indeterminate"
        out["d_coherence_assumption"] = "none"
        out["d_coherence_note"] = "No parseable t(df)=value found."
        return out

    d_stats = _exact_first(_parse_d_stats(es_text))
    if len(d_stats) == 0:
        out["d_coherence"] = "indeterminate"
        out["d_coherence_assumption"] = "none"
        out["d_coherence_note"] = "No parseable d effect size found."
        return out

    t_value = t_stats[0].t_value
    df = t_stats[0].df
    out["t_value"] = _chr(t_value)
    out["df"] = _chr(df)

    if math.isnan(df):
        out["d_coherence"] = "indeterminate"
        out["d_coherence_assumption"] = "none"
        out["d_coherence_note"] = "Missing df for t-test."
        return out

    diff = abs(df - _round0(df))
    if _cond(None if math.isnan(diff) else diff > 1e-8):
        out["d_coherence"] = "indeterminate"
        out["d_coherence_assumption"] = "none"
        out["d_coherence_note"] = (
            "Non-integer df, as in Welch's t-test (unequal variances) or a mixed-effects "
            "model; sample sizes cannot be determined."
        )
        return out

    abs_t = abs(t_value)

    # Paired-samples dz
    d_paired_dz = abs_t / math.sqrt(df + 1)

    # Paired-samples drm assuming r = 0.5 (and then equal to dz)
    r_assumed = 0.5
    d_paired_drm = d_paired_dz * math.sqrt(2 * (1 - r_assumed))

    # Independent-samples equal-n
    d_equal = 2 * abs_t / math.sqrt(df + 2)

    out["d_implied_paired_dz"] = _chr(d_paired_dz)
    out["d_implied_paired_drm_r05"] = _chr(d_paired_drm)
    out["d_implied_indep_equal_n"] = _chr(d_equal)
    # Hedges' small-sample correction, J = 1 - 3 / (4 df - 1): Hedges' g_z for a
    # paired design (dz times J), g_s for independent groups (metacheck #695, point 10)
    hedges_j: float | None = 1 - 3 / (4 * df - 1) if math.isfinite(df) and df > 1 else None
    g_paired_z = math.nan if hedges_j is None else d_paired_dz * hedges_j
    g_equal = math.nan if hedges_j is None else d_equal * hedges_j
    if hedges_j is not None:
        out["d_implied_paired_gz"] = _chr(g_paired_z)
        out["d_implied_indep_equal_n_g"] = _chr(g_equal)

    n_total_f = df + 2
    use_unequal = (
        math.isfinite(n_total_f) and abs(n_total_f - _round0(n_total_f)) < 1e-8 and n_total_f >= 4
    )
    d_unequal_min = math.nan
    d_unequal_max = math.nan
    n_total = 0
    if use_unequal:
        n_total = int(_round0(n_total_f))
        if n_total > _INT_MAX:
            # as.integer() gives NA (with a warning) and `2:(NA - 2)` errors
            warnings.warn("NAs introduced by coercion to integer range", stacklevel=2)
            raise ValueError("NA/NaN argument")
        d_unequal_min, d_unequal_max = math.inf, -math.inf
        for _, d in _unequal_d(n_total, abs_t):
            d_unequal_min = min(d_unequal_min, float(d.min()))
            d_unequal_max = max(d_unequal_max, float(d.max()))
        out["d_implied_indep_unequal_min"] = _chr(d_unequal_min)
        out["d_implied_indep_unequal_max"] = _chr(d_unequal_max)

    abs_d = [abs(d.d_value) for d in d_stats]
    out["d_reported"] = _chr(d_stats[0].d_value)
    out["d_reported_text"] = d_stats[0].d_text

    paired_match = _any(_fits(d.d_value, d.comp, d_paired_dz, d_paired_dz, tol) for d in d_stats)
    equal_match = _any(_fits(d.d_value, d.comp, d_equal, d_equal, tol) for d in d_stats)
    unequal_match: bool | None = False
    in_range: list[bool | None] = []
    if use_unequal:
        in_range = [_fits(d.d_value, d.comp, d_unequal_min, d_unequal_max, tol) for d in d_stats]
        unequal_match = _any(in_range)
    # the same with Hedges' correction, tried after the uncorrected d
    paired_g_match: bool | None = False
    equal_g_match: bool | None = False
    unequal_g_match: bool | None = False
    if hedges_j is not None:
        paired_g_match = _any(
            _fits(d.d_value, d.comp, g_paired_z, g_paired_z, tol) for d in d_stats
        )
        equal_g_match = _any(_fits(d.d_value, d.comp, g_equal, g_equal, tol) for d in d_stats)
        if use_unequal:
            unequal_g_match = _any(
                _fits(d.d_value, d.comp, d_unequal_min * hedges_j, d_unequal_max * hedges_j, tol)
                for d in d_stats
            )

    # two groups as equal as an odd total allows
    n_equal = (
        f"n1 = n2 = {_format((df + 2) / 2)}"
        if df % 2 == 0
        else f"n1 = {_format((df + 1) / 2)}, n2 = {_format((df + 3) / 2)}"
    )

    if _cond(paired_match):
        # Within-subjects design: n = df + 1. This is obvious from the df, so it
        # is recorded but not spelled out in the note.
        out["d_coherence"] = "match_under_assumptions"
        out["d_coherence_assumption"] = "paired_dz"
        out["d_implied_n"] = f"n = {int(df + 1):d}"
        out["d_coherence_note"] = "Match under paired-samples dz assumption."
    elif _cond(equal_match):
        # Two equal-sized independent groups: N = df + 2, so n1 = n2 = (df + 2) / 2.
        out["d_coherence"] = "match_under_assumptions"
        out["d_coherence_assumption"] = "independent_equal_n"
        out["d_implied_n"] = f"{n_equal}, N = {_format(df + 2)}"
        out["d_coherence_note"] = (
            f"Match under independent-samples equal-n assumption ({out['d_implied_n']})."
        )
    elif _cond(unequal_match):
        # Report the single group-size split whose implied d is closest to the
        # reported d, so users can manually check the assumed sample sizes.
        out["d_coherence"] = "match_under_assumptions"
        out["d_coherence_assumption"] = "independent_unequal_n_range"
        matched_d = next(a for a, ok in zip(abs_d, in_range, strict=True) if ok)
        # which.min(abs(d_vals - matched_d)): the first split closest to the matched d
        n1, best_dist = 0, math.inf
        for start, d in _unequal_d(n_total, abs_t):
            dist = np.abs(d - matched_d)
            i = int(np.argmin(dist))
            if dist[i] < best_dist:
                n1, best_dist = start + i, float(dist[i])
        split = f"n1 = {n1:d}, n2 = {n_total - n1:d}, N = {n_total:d}"
        out["d_implied_n"] = split
        out["d_coherence_note"] = (
            f"Match under independent-samples unequal-n range assumption (closest split {split})."
        )
    elif _cond(paired_g_match):
        out["d_coherence"] = "match_under_assumptions"
        out["d_coherence_assumption"] = "paired_gz"
        out["d_implied_n"] = f"n = {int(df + 1):d}"
        out["d_coherence_note"] = (
            "Match under paired-samples Hedges' g_z (dz with the small-sample correction)."
        )
    elif _cond(equal_g_match):
        out["d_coherence"] = "match_under_assumptions"
        out["d_coherence_assumption"] = "independent_equal_n_g"
        out["d_implied_n"] = f"{n_equal}, N = {_format(df + 2)}"
        out["d_coherence_note"] = (
            "Match under independent-samples Hedges' g_s, equal n (d with the small-sample "
            f"correction; {n_equal})."
        )
    elif _cond(unequal_g_match):
        out["d_coherence"] = "match_under_assumptions"
        out["d_coherence_assumption"] = "independent_unequal_n_range_g"
        out["d_coherence_note"] = (
            "Match under independent-samples Hedges' g_s, unequal n range (d with the "
            "small-sample correction)."
        )
    elif _SUBSCRIPTED_G.match(_D_PREFIX.sub("", d_stats[0].label)):
        # Hedges' g_av (Cumming, 2012) also depends on the condition SDs and the
        # correlation between them, which t(df) does not give, so a correct g_av
        # can match none of the tested formulas: it cannot be verified, like
        # Welch's t above (metacheck #455). A plain g may be Hedges' (1981)
        # correction of d, which t(df) does give, so it is still checked.
        out["d_coherence"] = "indeterminate"
        out["d_coherence_assumption"] = "none"
        out["d_coherence_note"] = (
            "Hedges' g (subscripted) reported; no match under the tested formulas. "
            "g_av depends on the individual condition SDs and the true observed correlation, "
            "neither of which t(df) preserves, so a correctly-computed g_av can differ from "
            "the implied d_z/d_rm/equal-n/unequal-n values without being an error."
        )
    else:
        out["d_coherence"] = "no_match"
        out["d_coherence_assumption"] = "none"
        out["d_coherence_note"] = (
            "No match under tested assumptions (paired dz, independent equal-n, "
            "independent unequal-n range, each also with Hedges' small-sample correction). "
            f"Tolerance = {_chr(tol)}. A no-match can occur when fewer than 2 decimal places "
            "are reported."
        )

    return out


def _classify_f_coherence(
    test: str | None,
    test_text: str | None,
    es_text: str | None,
    tol: float = _TOL,
    sentence: str | None = None,
) -> dict[str, str | None]:
    """Port of ``stat_effect_size.R::classify_f_coherence()``.

    Checks a reported partial eta-squared, or the R-squared of a regression model (metacheck
    #748), against the value implied by ``F(df1, df2)``.
    """
    out: dict[str, str | None] = dict.fromkeys(_F_COLUMNS)

    if is_missing(test) or test != "F-test":
        return out

    f_stats = _parse_f_stats(test_text)
    if len(f_stats) == 0:
        out["eta_coherence"] = "indeterminate"
        out["eta_coherence_assumption"] = "none"
        out["eta_coherence_note"] = "No parseable F(df1,df2)=value found."
        return out

    f_value = f_stats[0].f_value
    df1 = f_stats[0].df1
    df2 = f_stats[0].df2
    out["f_reported"] = _chr(f_value)
    out["f_reported_text"] = f_stats[0].match_text
    out["df1"] = _chr(df1)
    out["df2"] = _chr(df2)

    if math.isnan(df1) or math.isnan(df2):
        out["eta_coherence"] = "indeterminate"
        out["eta_coherence_assumption"] = "none"
        out["eta_coherence_note"] = "Missing df1 or df2 for F-test."
        return out

    eta_implied = _fdiv(df1 * abs(f_value), df1 * abs(f_value) + df2)
    out["eta_implied_partial"] = _chr(eta_implied)
    # F(0, 0) gives 0/0: the NaN stopped the module later (U126)
    if not math.isfinite(eta_implied):
        out["eta_coherence"] = "indeterminate"
        out["eta_coherence_assumption"] = "none"
        out["eta_coherence_note"] = "The F-test's degrees of freedom do not give an eta-squared."
        return out

    omega_implied = _fdiv(df1 * (abs(f_value) - 1), df1 * abs(f_value) + df2 + 1)
    out["omega_implied_partial"] = _chr(omega_implied)

    eta_stats = _parse_eta_stats(es_text, sentence)
    if len(eta_stats) == 0:
        out["eta_coherence"] = "indeterminate"
        out["eta_coherence_assumption"] = "none"
        out["eta_coherence_note"] = "No parseable eta-squared effect size found."
        return out

    # Remove ES types not verifiable from F and dfs:
    # Cohen's f (ambiguous eta basis), ξ, BF, and similar
    cohens_f_present = any(e.label == "cohens_f" for e in eta_stats)
    # a change in R-squared, or an adjusted one, next to R-squared: the F test is then often the
    # test of the change, which R-squared does not give (metacheck #748)
    r2_change = any(
        e.label == "non_checkable" and _R2_CHANGE.search(e.eta_text) is not None for e in eta_stats
    )
    eta_stats = [e for e in eta_stats if e.label not in ("cohens_f", "non_checkable")]
    if len(eta_stats) == 0:
        out["eta_coherence"] = "indeterminate"
        out["eta_coherence_assumption"] = "none"
        out["eta_coherence_note"] = (
            "Cohen's f not checked: cannot determine whether based on eta squared or partial "
            "eta squared."
            if cohens_f_present
            else "Effect size reported but not verifiable from F and degrees of freedom alone."
        )
        return out

    # If only eta-squared (not partial) is reported, coherence cannot be assessed
    if all(e.label == "eta_squared" for e in eta_stats):
        out["eta_coherence"] = "indeterminate"
        out["eta_coherence_assumption"] = "eta_squared"
        out["eta_coherence_note"] = (
            "Eta-squared reported; cannot be reconstructed from F and dfs in factorial or "
            "repeated-measures designs."
        )
        return out

    # Evaluate coherence for partial eta squared (omega squared is labelled "non_checkable" in
    # _parse_eta_stats() and was removed above)
    eta_partial = _exact_first([e for e in eta_stats if e.label == "partial_eta_squared"])
    r_sq = _exact_first([e for e in eta_stats if e.label == "r_squared"])

    # R-squared of a regression model, when no partial eta-squared is given: for the F test of
    # the whole model it is df1 F / (df1 F + df2), the formula of partial eta-squared (#748).
    # Some authors give the adjusted one without saying so, which follows from it and the dfs.
    if len(eta_partial) == 0 and len(r_sq) > 0:
        adjusted = 1.0 - _fdiv((1.0 - eta_implied) * (df1 + df2), df2)
        out["eta_coherence_assumption"] = "r_squared"
        fits_raw = (_fits(e.eta_value, e.comp, eta_implied, eta_implied, tol) for e in r_sq)
        fits_adj = (_fits(e.eta_value, e.comp, adjusted, adjusted, tol, signed=True) for e in r_sq)
        if _cond(_any(fits_raw)):
            out["eta_coherence"] = "match_under_assumptions"
            out["eta_coherence_note"] = "Match under R-squared of the whole model from F and dfs."
        elif _any(fits_adj) is True:
            out["eta_coherence"] = "match_under_assumptions"
            out["eta_coherence_note"] = (
                "Match under adjusted R-squared of the whole model from F and dfs, "
                "although it is not called adjusted."
            )
        elif any(e.eta_value < 0 for e in r_sq):
            out["eta_coherence"] = "indeterminate"
            out["eta_coherence_note"] = (
                "An R-squared below 0 is an adjusted one, which cannot be checked from F and dfs."
            )
        elif r2_change:
            out["eta_coherence"] = "indeterminate"
            out["eta_coherence_note"] = (
                "R-squared reported next to a change in R-squared or an adjusted R-squared; "
                "the F-test may test the change, which cannot be checked from F and dfs."
            )
        else:
            out["eta_coherence"] = "no_match"
            out["eta_coherence_note"] = (
                "No match under R-squared of the whole model from F and dfs. "
                f"Tolerance = {_chr(tol)}. A no-match can occur when the R-squared belongs to "
                "another model, or when fewer than 2 decimal places are reported."
            )
        return out

    if len(eta_partial) == 0:
        out["eta_coherence"] = "indeterminate"
        out["eta_coherence_assumption"] = "none"
        out["eta_coherence_note"] = (
            "Only eta-squared (not partial) reported; cannot test coherence."
        )
        return out

    labels = {e.label for e in eta_stats}
    # kept in front of the partial-eta result below, which overwrote it (U125)
    both_note = (
        "Both eta-squared and partial eta-squared reported; "
        "coherence evaluated only for partial eta-squared."
        if "partial_eta_squared" in labels and "eta_squared" in labels
        else None
    )
    if both_note is not None:
        out["eta_coherence_note"] = both_note

    no_match_note = (
        f"Tolerance = {_chr(tol)}. A no-match can occur when fewer than 2 decimal places "
        "are reported."
    )

    # Check partial eta squared coherence
    if len(eta_partial) > 0:
        fits = (_fits(e.eta_value, e.comp, eta_implied, eta_implied, tol) for e in eta_partial)
        if _cond(_any(fits)):
            out["eta_coherence"] = "match_under_assumptions"
            out["eta_coherence_assumption"] = "partial_eta_squared"
            out["eta_coherence_note"] = "Match under partial eta-squared formula from F and dfs."
        elif abs(df1 - _round0(df1)) < 1e-8 and abs(df2 - _round0(df2)) > 1e-8:
            # a correction for sphericity gives both of them decimals and cancels
            # out of the formula
            out["eta_coherence"] = "indeterminate"
            out["eta_coherence_assumption"] = "none"
            out["eta_coherence_note"] = (
                "Whole df1 and non-integer df2 indicate Welch's ANOVA or a mixed model; "
                "partial eta-squared cannot be computed from its F and dfs."
            )
        else:
            out["eta_coherence"] = "no_match"
            out["eta_coherence_assumption"] = "partial_eta_squared"
            out["eta_coherence_note"] = (
                "No match under partial eta-squared formula from F and dfs. " + no_match_note
            )
        if both_note is not None:
            out["eta_coherence_note"] = f"{both_note} {out['eta_coherence_note']}"

    return out


# ---------------------------------------------------------------------------
# Detecting tests and effect sizes (R: label_lhs(), assign_es(), build_rows())
# ---------------------------------------------------------------------------

_R2_KIND_RX = re.compile(r"^(?:adj(?:usted)?)?(?:δ|Δ|delta)?r2(?:adj(?:usted)?)?$")
_ETA_KIND_RX = re.compile(r"^f2?$|ω|omega|η")
_D_KIND_RX = re.compile(r"^[dg](?:z|av|rm)?$")
_OTHER_ES_RX = re.compile(r"beta|theta|zeta")


def _lhs_kind(lhs: list[str | None]) -> list[str | None]:
    """``label_lhs()`` for unique ``lhs`` values, before the F-test df check."""
    from metacheck._r.regex import compile_r

    eta_word = compile_r(r"(?<!b|th|z)eta", perl=True)
    out: list[str | None] = []
    for x in lhs:
        if x is None:
            out.append(None)
            continue
        if x == "t":
            out.append("t-test")
            continue
        if x == "F":
            out.append("F")
            continue
        name = _es_name(x)
        if _R2_KIND_RX.search(name):
            out.append("es_r2")
        elif _ETA_KIND_RX.search(name) or eta_word.search(name):
            out.append("es_eta")
        elif _D_KIND_RX.search(name):
            out.append("es_d")
        elif name in ("β", "b"):
            out.append("es_b")
        elif name in ("ξ", "r") or _OTHER_ES_RX.search(name) or "cohen" in x.lower():
            out.append("es")
        else:
            out.append(None)
    return out


def _label_lhs(lhs: Sequence[str | None], df: Sequence[str | None]) -> list[str | None]:
    """Port of ``stat_effect_size.R::label_lhs()``, vectorised over ``extract_eq()`` rows."""
    from metacheck._r.regex import grepl

    lhs = [None if is_missing(x) else str(x) for x in lhs]
    df = [None if is_missing(d) else str(d) for d in df]
    uniq = list(dict.fromkeys(lhs))
    kind_of = dict(zip(uniq, _lhs_kind(uniq), strict=True))
    kinds = [kind_of[x] for x in lhs]
    f_rows = [i for i, k in enumerate(kinds) if k == "F"]
    if f_rows:
        f_dfs = [df[i] for i in f_rows]
        ok = grepl(_F_DF_PATTERN, f_dfs, perl=True)
        for i, d, good in zip(f_rows, f_dfs, ok, strict=True):
            kinds[i] = "F-test" if d is not None and good else None
    return kinds


def _rx_esc(x: str) -> str:
    return re.sub(r"([][\\^$.|?*+(){}])", r"\\\1", x)


_HAS_WORDS_IGNORE: Any = None
_HAS_WORDS_TWO: Any = None


def _has_words(x: str) -> bool:
    """Port of ``stat_effect_size.R::has_words()``."""
    global _HAS_WORDS_IGNORE, _HAS_WORDS_TWO
    if _HAS_WORDS_IGNORE is None:
        from metacheck._r.regex import compile_r

        _HAS_WORDS_IGNORE = compile_r(
            r"(?i)\b(?:and|with|or|all|both|an|of|to|ms|se|cr?i|hdi|"
            r"(?:confidence|credible) intervals?|n\.?s|"
            r"(?:one|two)[- ]?(?:tailed|sided)|bonferroni|corrected|adj(?:usted)?|"
            r"partial|generali[sz]ed|std|(?:un)?standardi[sz]ed|cohen|hedges?|eta|"
            r"omega|squared|effect sizes?)(?!\p{L})",
            perl=True,
        )
        _HAS_WORDS_TWO = compile_r(r"\p{L}{2}", perl=True)
    cleaned = _HAS_WORDS_IGNORE.sub(" ", x)
    return _HAS_WORDS_TWO.search(cleaned) is not None


def _text_before(
    sentence: str,
    kinds: list[str | None],
    printed: list[str],
    comps: list[str],
    rhss: list[str],
) -> list[str]:
    """Port of ``stat_effect_size.R::text_before()``."""
    from metacheck._r.regex import compile_r

    rest = sentence
    out: list[str] = []

    def rx_ws(x: str) -> str:
        return re.sub(r"\s+", r"\\s+", _rx_esc(x))

    for kind, pr, comp, rhs in zip(kinds, printed, comps, rhss, strict=True):
        prefix = r"(?:[\p{L}-]+\s+)?" if kind is None else ""
        q = rf"{prefix}{rx_ws(pr)}\s*(?:\([^)]*\)\s*)?{rx_ws(comp)}\s*{rx_ws(rhs)}"
        m = compile_r(q, perl=True).search(rest)
        if m is None and pr in ("\u03b7p\u00b2", "\u03c9p\u00b2"):
            # Structured-only bibr rows can normalise literal-subscript "η2 ₚ" to "ηp²".
            q_alt = (
                rf"[\u03b7\u03c9]\s*[2\u00b2]?\s*[pP\u209a]\s*[2\u00b2]?"
                rf"\s*{rx_ws(comp)}\s*{rx_ws(rhs)}"
            )
            m = compile_r(q_alt, perl=True).search(rest)
        if m is None:
            out.append("not found")
        else:
            out.append(rest[: m.start()])
            rest = rest[m.end() :]
    return out


def _find_interval(xs: Sequence[int], vec: Sequence[int]) -> list[int]:
    """R ``findInterval(xs, vec)`` (0-based count of elements in *vec* ``<= x``)."""
    import bisect

    return [bisect.bisect_right(vec, x) for x in xs]


_ALL_BOTH_GAP_RX = re.compile(r"(?i)\b(all|both)\s*$")


def _assign_es(
    sentence: str,
    kinds: list[str | None],
    lhs: list[str],
    printed: list[str],
    comps: list[str],
    rhss: list[str],
) -> list[list[int]]:
    """Port of ``stat_effect_size.R::assign_es()`` (0-based row indices within sentence)."""
    n_rows = len(kinds)
    gap = _text_before(sentence, kinds, printed, comps, rhss)
    name: list[str | None] = [
        _es_name(l_v) if (k is not None and k.startswith("es")) else None
        for k, l_v in zip(kinds, lhs, strict=True)
    ]
    own: list[list[int]] = [[] for _ in range(n_rows)]

    def apart(e_idx: int, t_idx: int | None) -> bool:
        if t_idx is None:
            return True
        lo, hi = min(e_idx, t_idx), max(e_idx, t_idx)
        if _has_words(" ".join(gap[lo + 1 : hi + 1])):
            return True
        en = name[e_idx]
        between = range(e_idx, t_idx + 1) if e_idx <= t_idx else range(t_idx, e_idx + 1)
        return any(name[j] == en for j in between if j != e_idx)

    def in_turn(a: list[int], b: list[int]) -> bool:
        return (
            len(a) == len(b)
            and all(x < y for x, y in zip(a, b, strict=True))
            and all(b[i] < a[i + 1] for i in range(len(b) - 1))
        )

    def bundles(e_list: list[int]) -> list[list[int]]:
        out: list[list[int]] = []
        for idx in e_list:
            if out and name[idx] not in [name[j] for j in out[-1]]:
                out[-1].append(idx)
            else:
                out.append([idx])
        return out

    def share(t_list: list[int], e_list: list[int]) -> None:
        if not t_list or not e_list:
            return
        f_flags = [kinds[i] == "F-test" for i in t_list]
        if any(f_flags) and not all(f_flags):
            t_f = [i for i, fl in zip(t_list, f_flags, strict=True) if fl]
            t_not = [i for i, fl in zip(t_list, f_flags, strict=True) if not fl]
            e_eta = [i for i in e_list if kinds[i] == "es_eta"]
            e_not = [i for i in e_list if kinds[i] != "es_eta"]
            share(t_f, e_eta)
            share(t_not, e_not)
            return
        b = bundles([i for i in e_list if i < t_list[0]])
        a = bundles([i for i in e_list if i > t_list[0]])
        none_n = len(t_list) - len(b) - len(a)
        for_all = len(e_list) == 1 and (
            (
                any(c in comps[e_list[0]] for c in "<>\u2264\u2265")
                and printed[e_list[0]].endswith("s")
            )
            or _ALL_BOTH_GAP_RX.search(gap[e_list[0]]) is not None
        )
        if none_n < 0 or for_all:
            at = [list(e_list) for _ in range(len(t_list))]
        else:
            at = b + [[] for _ in range(none_n)] + a
        for ti, items in zip(t_list, at, strict=True):
            own[ti].extend(items)

    p_rows = [i for i, l_v in enumerate(lhs) if l_v.lower() == "p"]

    for es_set in (("es_r2",), ("es_eta", "es_d", "es"), ("es_b",)):
        if es_set[0] == "es_r2":
            of: tuple[str, ...] = ("F-test",)
        elif es_set[0] == "es_b" and "t-test" in kinds:
            of = ("t-test",)
        else:
            of = ("t-test", "F-test")
        t_idx = [i for i, k in enumerate(kinds) if k in of]
        e_idx = [i for i, k in enumerate(kinds) if k in es_set]
        if not t_idx or not e_idx:
            continue

        def last_in(xs: list[int], es: list[int] = e_idx) -> list[int | None]:
            table: list[int | None] = [None, *xs]
            return [table[pos] for pos in _find_interval(es, xs)]

        last_t = last_in(t_idx)
        last_p = last_in(p_rows)
        before = [a if a is not None else b for a, b in zip(last_t, last_p, strict=True)]
        after_tbl: list[int | None] = [*t_idx, None]
        after = [after_tbl[pos] for pos in _find_interval(e_idx, t_idx)]
        far_before = [apart(e, b) for e, b in zip(e_idx, before, strict=True)]
        far_after = [apart(e, a) for e, a in zip(e_idx, after, strict=True)]
        to_next: list[bool | None] = [
            None if fb == fa else fb for fb, fa in zip(far_before, far_after, strict=True)
        ]

        seen_names = list(dict.fromkeys(name[i] for i in e_idx))
        for nm in seen_names:
            pos_i = [idx for idx, ei in enumerate(e_idx) if name[ei] == nm]
            es_n = [e_idx[idx] for idx in pos_i]
            if in_turn(t_idx, es_n):
                for idx in pos_i:
                    to_next[idx] = False
            if in_turn(es_n, t_idx):
                for idx in pos_i:
                    if to_next[idx] is None:
                        to_next[idx] = True

        known = [idx for idx, val in enumerate(to_next) if val is not None]
        if known:
            positions = _find_interval(list(range(len(e_idx))), known)
            resolved = [bool(to_next[known[max(1, p) - 1]]) for p in positions]
        else:
            default_next = e_idx[0] < t_idx[0] and max(t_idx) > max(e_idx)
            resolved = [default_next] * len(e_idx)

        to = [a if nxt else b for nxt, a, b in zip(resolved, after, before, strict=True)]
        # split t_idx by findInterval(t_idx, e_idx)
        buckets: dict[int, list[int]] = {}
        for ti, bucket in zip(t_idx, _find_interval(t_idx, e_idx), strict=True):
            buckets.setdefault(bucket, []).append(ti)
        for row_t in buckets.values():
            row_set = set(row_t)
            mine = [t_val in row_set for t_val in to]
            take = [
                m and not (fb and fa) for m, fb, fa in zip(mine, far_before, far_after, strict=True)
            ]
            if len(bundles([ei for ei, ok in zip(e_idx, take, strict=True) if ok])) < len(row_t):
                take = mine
            share(row_t, [ei for ei, ok in zip(e_idx, take, strict=True) if ok])

    return [sorted(items) for items in own]


def _build_rows(
    eq: pd.DataFrame,
    kinds: list[str | None],
    printed: Sequence[str | None],
    percent: Sequence[str],
    sentences: Sequence[str | None],
) -> pd.DataFrame | None:
    """Port of ``stat_effect_size.R::build_rows()`` applied to every sentence."""
    from metacheck._r.regex import gsub

    paper_ids = eq["paper_id"].tolist()
    text_ids = eq["text_id"].tolist()
    lhs = eq["lhs"].tolist()
    dfs = eq["df"].tolist()
    comps = eq["comp"].tolist()
    rhs = eq["rhs"].tolist()

    def s(x: Any) -> str:
        return "NA" if is_missing(x) else str(x)

    groups: dict[tuple[Any, Any], list[int]] = {}
    for i in range(len(kinds)):
        if is_missing(paper_ids[i]) or is_missing(text_ids[i]):
            continue  # split() drops NA groups
        groups.setdefault((paper_ids[i], text_ids[i]), []).append(i)

    out_pid: list[Any] = []
    out_tid: list[Any] = []
    out_test: list[str | None] = []
    out_text: list[str] = []
    out_es: list[str | None] = []
    for (pid, tid), rows in groups.items():
        test_pos = [pos for pos, j in enumerate(rows) if kinds[j] in _TEST_KINDS]
        if not test_pos:
            continue
        r_kinds = [kinds[j] for j in rows]
        r_lhs = [s(lhs[j]) for j in rows]
        r_printed = [s(printed[j]) for j in rows]
        r_comps = [s(comps[j]) for j in rows]
        r_rhs = [s(rhs[j]) for j in rows]
        r_text = [f"{s(lhs[j])} {s(comps[j])} {s(rhs[j])}{percent[j]}" for j in rows]
        sentence = sentences[rows[0]] or ""
        assigned = _assign_es(sentence, r_kinds, r_lhs, r_printed, r_comps, r_rhs)
        es_col: list[str | None] = [
            "; ".join(r_text[idx] for idx in assigned[pos]) if assigned[pos] else None
            for pos in test_pos
        ]
        is_f = [kinds[rows[pos]] == "F-test" for pos in test_pos]
        n_f = sum(is_f)
        # the share of variance a model explains, in words
        pct = _PCT_VARIANCE.findall(sentence)
        if pct and n_f > 0:
            ve_items: list[str] = []
            for p_str in pct:
                is_add = bool(re.match(r"^\D", p_str)) or bool(
                    re.search(r"above|beyond", p_str, re.I)
                )
                num_m = re.search(r"(\d+(?:\.\d+)?)", p_str)
                assert num_m is not None
                val = _chr(float(num_m.group(1)) / 100.0)
                prefix = "additional " if is_add else ""
                ve_items.append(f"{prefix}variance explained = {val}")
            if n_f > 1 and len(ve_items) != n_f:
                ve_items = [
                    v.replace("explained", "explained (by one of these tests)", 1) for v in ve_items
                ]
            if len(ve_items) == n_f:
                ve_iter = iter(ve_items)
                new_es: list[str | None] = []
                for e, f in zip(es_col, is_f, strict=True):
                    if f:
                        v = next(ve_iter)
                        new_es.append(v if e is None else f"{e}; {v}")
                    else:
                        new_es.append(e)
                es_col = new_es
            else:
                ve_joined = "; ".join(ve_items)
                es_col = [
                    (ve_joined if e is None else f"{e}; {ve_joined}") if f else e
                    for e, f in zip(es_col, is_f, strict=True)
                ]

        for pos in test_pos:
            j = rows[pos]
            df_part = "" if is_missing(dfs[j]) else str(dfs[j])
            value = gsub(_THOUSANDS, "", s(rhs[j]), perl=True)
            out_text.append(f"{s(lhs[j])}{df_part} {s(comps[j])} {value}")
            out_test.append(kinds[j])
        out_pid.extend([pid] * len(test_pos))
        out_tid.extend([tid] * len(test_pos))
        out_es.extend(es_col)

    if len(out_pid) == 0:
        return None
    from metacheck._dtypes import STRING as _STRING_DTYPE

    return pd.DataFrame(
        {
            "paper_id": pd.Series(out_pid, dtype=eq["paper_id"].dtype),
            "text_id": pd.Series(out_tid, dtype=eq["text_id"].dtype),
            "test": pd.Series(out_test, dtype=_STRING_DTYPE),
            "test_text": pd.Series(out_text, dtype=_STRING_DTYPE),
            "es": pd.Series(out_es, dtype=_STRING_DTYPE),
        }
    )


def _count_coh(col: Iterable[Any], value: str) -> int:
    """Port of ``stat_effect_size.R::count_coh()``: ``;``-separated occurrences of *value*."""
    n = 0
    for x in col:
        if is_missing(x):
            continue
        # trimws(): R's default whitespace "[ \t\r\n]" at both ends
        n += sum(1 for part in str(x).split(";") if part.strip(" \t\r\n") == value)
    return n


def _format_coherence_text(
    match: int, no_match: int, indet: int, test_label: str, es_label: str
) -> str | None:
    """Port of ``stat_effect_size.R::format_coherence_text()``."""
    if match + no_match + indet == 0:
        return None
    parts = []
    if match > 0:
        parts.append(f"{match:d} match{'' if match == 1 else 'es'} under assumptions")
    if no_match > 0:
        parts.append(f"{no_match:d} no match{'' if no_match == 1 else 'es'}")
    if indet > 0:
        parts.append(f"{indet:d} indeterminate case{'' if indet == 1 else 's'}")
    return (
        f"For {test_label} with a reported {es_label}, coherence checks yielded {', '.join(parts)}."
    )


def _key(x: Any) -> str:
    """One ``paste()`` part of a row key: ``NA`` is the text "NA"."""
    return "NA" if is_missing(x) else str(x)


# The names "partial" or "adjusted" may stand before (#748).
_ETA2_NAME = re.compile("(?i)^(\u03b7|eta)\\s*(2|\u00b2)$")
_R2_NAME = re.compile(r"R\^?\s*[2²]$", re.I)
_ADJUSTED_R2 = re.compile(r"R(?:_?adj(?:usted)?\^?([²2])|\^?([²2])_?adj(?:usted)?)", re.I)
_ADJ_WORD = r"adj(?:usted|\.)?"


def _qualifiers(sentence: str, word: str, lhs: str, comp: str, rhs: str) -> Iterator[bool]:
    """Which occurrences of this equation are preceded by the qualifier?

    The plain sentence can print "R2" where extract_eq read "R²" from a
    superscript. Consume even unqualified occurrences so "R² = .2, adjusted
    R² = .2" only qualifies the second, and .2 cannot match a longer .21.
    """
    if ("partial" if word == "partial" else "adj") not in sentence.lower():
        return
    between = r"[\s-]*" if word == "partial" else r"\s+"
    rhs_pat = re.sub(r"^\\-", "[-\u2212\u2013]\\\\s?", re.escape(rhs))
    pattern = (
        rf"\b(?:({word}){between})?{re.escape(lhs.replace('²', '2'))}"
        rf"\s*{re.escape(comp)}\s*{rhs_pat}(?!\d|\.\d)"
    )
    for match in re.finditer(pattern, _stat_numeric_text(sentence).replace("²", "2"), re.I):
        yield match[1] is not None


def _icu_rank(values: Sequence[Any]) -> list[int]:
    """Position of each value among R ``levels(factor(values))`` (``sort()``: ICU collation)."""
    from metacheck._r.base import r_sort_key

    levels = sorted(set(values), key=r_sort_key)
    rank = {v: i for i, v in enumerate(levels)}
    return [rank[v] for v in values]


def _string_frame(rows: list[dict[str, str | None]], columns: Sequence[str]) -> pd.DataFrame:
    from metacheck._dtypes import STRING as _STRING_DTYPE

    return pd.DataFrame(
        {c: pd.Series([r[c] for r in rows], dtype=_STRING_DTYPE) for c in columns},
    )


# ---------------------------------------------------------------------------
# The module
# ---------------------------------------------------------------------------


@module(
    title="Effect Sizes in t-tests and F-tests",
    description=(
        "The Effect Size module checks if effect sizes are correctly reported in t-tests and "
        "F-tests."
    ),
    details="""
        The Effect Size check searches for regular expressions that match typical ways in which effect sizes are reported. It subsequently checks different ways in which Cohen's d, g, and ηp2 can be computed against the reported value, and the R² of a regression model against its F test. Omega squared (ω2, ωp2) is found but not checked, because it depends on the total sample size. Eta-squared that is not partial, Cohen's f, r, b and β are also found but not checked. An effect size is found only when it is in the same sentence as the test. R² (or "42% of the variance") counts as the effect size of an F test only, not of a t test in the same sentence; an adjusted R² or a change in R² ("an additional 5% of the variance") is not checked, and neither is a percentage of the variance when it is not clear which of several F tests it belongs to. An R² that fits as an adjusted R² counts as a match. An effect size belongs to the test it stands next to, after it ("t(20) = 2.3, p = .03, d = 0.5") or before it ("b = 0.19, SE = 0.06, t(166) = 3.29"). Between two tests, it is of the one that no words separate from it, or of the first one when each test of the sentence is followed by an effect size. In a row of tests, η², ω² and Cohen's f go to the F tests and d and g to the t tests, as many effect sizes as tests go by their order, and one for all of them ("all ds < 0.20") counts for each. A test without an effect size next to it is listed as having none, and one that words separate from every test counts only for a test that has no other. Partial eta-squared that does not fit an F test with a whole first and a decimal second number of degrees of freedom is not called a mismatch, because Welch's ANOVA and mixed models do not follow the formula. An effect size given as a bound ("ηp² < .05") matches when a value computed from the test is on its side of the bound. Partial eta-squared is also read when it is written with a letter that looks like η (ƞ, Ƞ, ɳ) or as "np2" or "n2p". Degrees of freedom are also read as a subscript ("F1,97 = 7.80, p = .006") or after the value ("F = 11.12, df = 1/87, p = .001"), and a t that is a time ("t = 30 min") is no test. If effect sizes are missing, or might be incorrect, the module provides a warning. The module was validated on APA reported statistical tests, and might miss effect sizes that were reported in other reporting styles. It was validated by the Metacheck team on papers published in Psychological Science.

        This module checks the statistical results in the running text of the manuscript and in the rows of its tables. A table row is read as one line of text, in which a value below a heading that names a statistic is written as in a sentence ("β = 0.29, t = 5.25, p < .001"); see `text_search()`. An effect size in the same row, among them a regression coefficient (b or β), counts as the effect size of a test in that row. The validation below was done before tables were read.

        <validation>In a sample of 161 papers with 1469 tests, this module correctly detected 1106 reported effect sizes (true positives) and correctly identified 295 cases where no effect size was present (true negatives). However, it missed 23 that were reported (false negatives), and incorrectly identified 45 effect sizes when none were reported (false positives). Among all instances detected by the module, 96% were true cases (positive predictive value). In a validation against 221 reported Cohen's d effect sizes, it correctly indicated coherence in 218 cases (99%). In a validation against 485 partial eta-squared effect sizes, it correctly indicated coherence in 480 (99%) </validation>
    """,
    keywords=["results"],
    author=[
        "Daniel Lakens <D.Lakens@tue.nl>",
        "Lisa DeBruine <lisa.debruine@glasgow.ac.uk>",
    ],
    params={
        "paper": "a paper object or paperlist object",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def stat_effect_size(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Port of ``inst/modules/stat_effect_size.R::stat_effect_size()``."""
    import numpy as np

    from metacheck.report import collapse_section, scroll_table
    from metacheck.text import extract_eq, text_search

    # detect tests and effect sizes ----
    # extract_eq() already pulls every "name <comparator> value" out of the text,
    # so tests (t, F) and effect sizes are read from there rather than re-scanned.
    by = ["paper_id", "section_id", "paragraph_id", "text_id"]
    searched = text_search(paper, "[0-9]")
    formatted_searched = _stat_formatted_text(searched)
    text_tbl = formatted_searched.loc[:, [*by, "text"]]
    eq = _merge_structured_stats(paper, extract_eq(paper), searched)

    table: pd.DataFrame
    if len(eq) == 0:
        table = pd.DataFrame()
    else:
        # the sentence of each equation row
        sentence_of: dict[tuple[Any, Any], Any] = {}
        for pid, tid, txt in zip(
            text_tbl["paper_id"], text_tbl["text_id"], text_tbl["text"], strict=True
        ):
            sentence_of.setdefault((pid, tid), txt)
        eq_text = [
            sentence_of.get((pid, tid))
            for pid, tid in zip(eq["paper_id"], eq["text_id"], strict=True)
        ]
        eq_text = [None if is_missing(x) else str(x) for x in eq_text]
        # changed as extract_eq() changes it before reading equations, plus minus normalisation
        eq_text = _df_brackets(
            _stat_eta_lookalike_text(_stat_chi_join_text(_stat_decimal_point_text(eq_text)))
        )
        en_minus_rx = re.compile(
            r"(?<=[=<>~\u2248\u2260\u2264\u2265\u226a\u226b])(\s*)\u2013\s?(?=[\d.,])"
        )
        eq_text = [
            en_minus_rx.sub(r"\1-", re.sub("\u2212\\s?", "-", s)) if isinstance(s, str) else s
            for s in eq_text
        ]
        # the names as printed, which are changed below
        lhs_col = [None if is_missing(x) else str(x) for x in eq["lhs"]]
        printed_col = list(lhs_col)
        # "eta squared" / "adjusted R-squared" written in words
        for k, name in enumerate(lhs_col):
            if name is not None and name.lower() == "squared" and eq_text[k] is not None:
                w = _SQUARED_WORDS.search(cast(str, eq_text[k]))
                if w is not None:
                    lhs_col[k] = re.sub(r"\s+", " ", w.group(0).lower())
        # eta written as the letter n ("np2 = .95", "n2p = 0.874", "np²", "n_p^2"; #748) is
        # partial eta-squared. "n2" alone is not: it is the size of a second group.
        for k, name in enumerate(lhs_col):
            if name is not None and _N_ETA.match(
                re.sub(r"[ \t\n\r\f\v_^]", "", name.lower().replace("\u00b2", "2"))
            ):
                lhs_col[k] = "\u03b7p2"
        comps = [None if is_missing(x) else str(x) for x in eq["comp"]]
        rhss = [None if is_missing(x) else str(x) for x in eq["rhs"]]
        pids_eq = eq["paper_id"].tolist()
        tids_eq = eq["text_id"].tolist()

        def word_before(k: int, word: str) -> bool:
            sent = eq_text[k] or ""
            nm, cp, rv = lhs_col[k], comps[k], rhss[k]
            if not nm or not cp or not rv:
                return False
            pat = rf"(?i)\b{word}\s+{_rx_esc(nm)}\s*{_rx_esc(cp)}\s*{_rx_esc(rv)}(?!\d|\.\d)"
            return re.search(pat, sent) is not None

        r2_rx = r"R(?:\s*\^?[2\u00b2]|-?sq(?:uared)?)"
        eta_word_rx = re.compile(r"^(?:\u03b7|eta)[-\s^]*(?:2|\u00b2|squared)$", re.I)
        r2_exact_rx = re.compile(rf"^{r2_rx}$")
        r2_change_lhs_rx = re.compile(rf"^{r2_rx}[\W_]*change$", re.I)
        qualifiers: dict[tuple[Any, ...], Iterator[bool]] = {}

        def next_qualifier(k: int, word: str, name: str) -> bool:
            sent, cp, rv = eq_text[k], comps[k], rhss[k]
            if not sent or not cp or not rv:
                return False
            key = (pids_eq[k], tids_eq[k], word, name.lower().replace("²", "2"), cp, rv)
            if key not in qualifiers:
                qualifiers[key] = _qualifiers(sent, word, name, cp, rv)
            return next(qualifiers[key], False)

        for k, name in enumerate(lhs_col):
            if name is None:
                continue
            if adjusted := _ADJUSTED_R2.fullmatch(name):
                lhs_col[k] = f"adjusted R{adjusted[1] or adjusted[2]}"
                continue
            if eta_word_rx.match(name) and next_qualifier(k, "partial", name):
                lhs_col[k] = f"partial {name}"
            elif r2_exact_rx.match(name):
                if word_before(k, "(?:change|increase) in"):
                    lhs_col[k] = "\u0394R\u00b2"
                elif next_qualifier(k, _ADJ_WORD, name):
                    lhs_col[k] = f"adjusted {name}"
            elif (name.lower() == "change" and word_before(k, r2_rx)) or r2_change_lhs_rx.match(
                name
            ):
                lhs_col[k] = "\u0394R\u00b2"

        eq = eq.assign(lhs=pd.Series(lhs_col, index=eq.index, dtype=eq["lhs"].dtype))
        kinds = _label_lhs(eq["lhs"].tolist(), eq["df"].tolist())
        # "t = 1, ..., T" counts; "t = 30 min", "t = 1.0 × 10^7" are times
        no_df = [kind == "t-test" and is_missing(eq["df"].iloc[k]) for k, kind in enumerate(kinds)]
        whole_t = [
            no_df[k] and (rhs_k := rhss[k]) is not None and re.fullmatch(r"\d+", rhs_k) is not None
            for k in range(len(kinds))
        ]

        def followed_by(k: int, after: str) -> bool:
            rv = rhss[k]
            sent = eq_text[k] or ""
            if not rv or not sent:
                return False
            return re.search(rf"(?i)\bt\s*=\s*{_rx_esc(rv)}\s*(?:{after})", sent) is not None

        for k in range(len(kinds)):
            if (
                no_df[k]
                and (
                    (whole_t[k] and followed_by(k, _T_COUNTER_TAIL)) or followed_by(k, _T_TIME_TAIL)
                )
            ) or (no_df[k] and _is_subscript_t(eq_text[k], comps[k], rhss[k])):
                kinds[k] = None
        # nor is a t with a whole number, without degrees of freedom, in a sentence without a p
        with_p = {
            (_key(pids_eq[k]), _key(tids_eq[k]))
            for k, name in enumerate(lhs_col)
            if name is not None and name.lower() in ("p", "p-value", "pvalue")
        }
        for k in range(len(kinds)):
            if (
                whole_t[k]
                and (_key(pids_eq[k]), _key(tids_eq[k])) not in with_p
                and comps[k] not in ("<", "\u2264")
            ):
                kinds[k] = None
        # an effect size in percent ("R² = 46%")
        percent = [""] * len(kinds)
        for k, kind in enumerate(kinds):
            if kind is not None and kind.startswith("es"):
                pr, cp, rv, sent = printed_col[k], comps[k], rhss[k], eq_text[k] or ""
                if (
                    pr
                    and cp
                    and rv
                    and re.search(rf"{_rx_esc(pr)}\s*{_rx_esc(cp)}\s*{_rx_esc(rv)}\s?%", sent)
                ):
                    percent[k] = "%"

        built = _build_rows(eq, kinds, printed_col, percent, eq_text)
        if built is None:
            table = pd.DataFrame()
        else:
            table = built.merge(text_tbl, on=["paper_id", "text_id"], how="left", sort=False)
            # restore the original paper/sentence order
            paper_order = {pid: i for i, pid in enumerate(pd.unique(text_tbl["paper_id"]))}
            pids = table["paper_id"].tolist()
            pos = np.array([paper_order.get(pid, np.inf) for pid in pids], dtype="float64")
            tid = np.array(
                [np.inf if is_missing(t) else float(t) for t in table["text_id"].tolist()],
                dtype="float64",
            )
            keys: tuple[Any, ...] = (tid, pos)
            if np.isinf(pos).any():
                # Papers with no sentence matching "[0-9]" are not in paper_order: R's
                # order() puts them last and keeps ties (same text_id) in the order
                # split() built them, i.e. by the factor levels of paper_id, which
                # sort() collates with ICU (extract_eq() sorted them in the C locale).
                keys = (_icu_rank(pids), *keys)
            table = table.iloc[np.lexsort(keys)].reset_index(drop=True)

    # handle no detected t-tests or F-tests ----
    if len(table) == 0:
        return {
            "table": pd.DataFrame(),
            # one row per paper with its counts as 0 (metacheck M-12; a list of papers had a
            # table without any column), also for the papers of a text table (U269)
            "summary_table": _zero_counts(
                paper,
                ttests_with_es=0,
                ttests_without_es=0,
                Ftests_with_es=0,
                Ftests_without_es=0,
            ),
            "na_replace": 0,
            "traffic_light": "na",
            "summary_text": _NO_TESTS,
            "report": _NO_TESTS,
        }

    # Coherence checks for effect sizes in t-tests and F-tests ----
    tests = table["test"].tolist()
    test_texts = [None if is_missing(x) else x for x in table["test_text"].tolist()]
    es_list = [None if is_missing(x) else x for x in table["es"].tolist()]
    sentences = [None if is_missing(x) else x for x in table["text"].tolist()]
    rows = list(zip(tests, test_texts, es_list, sentences, strict=True))
    coherence = [_classify_d_coherence(t, tt, e) for t, tt, e, _ in rows]
    f_coherence = [_classify_f_coherence(t, tt, e, sentence=x) for t, tt, e, x in rows]
    table = pd.concat(
        [table, _string_frame(coherence, _D_COLUMNS), _string_frame(f_coherence, _F_COLUMNS)],
        axis=1,
    )

    is_t = table["test"].eq("t-test").fillna(False).to_numpy(dtype=bool)
    is_f = table["test"].eq("F-test").fillna(False).to_numpy(dtype=bool)
    no_es = table["es"].isna().to_numpy(dtype=bool)
    table_missing = table.loc[no_es]

    ## summary table ----
    summary_table = (
        pd.DataFrame(
            {
                "paper_id": table["paper_id"],
                "ttests_with_es": is_t & ~no_es,
                "ttests_without_es": is_t & no_es,
                "Ftests_with_es": is_f & ~no_es,
                "Ftests_without_es": is_f & no_es,
            }
        )
        .groupby("paper_id", sort=False, dropna=False)
        .sum()
        .reset_index()
    )

    # coherence counts (needed for traffic light and report) ----
    t_rows = table.loc[is_t & ~no_es]
    f_rows = table.loc[is_f & ~no_es]
    t_nomatch = _count_coh(t_rows["d_coherence"].tolist(), "no_match")
    f_nomatch = _count_coh(f_rows["eta_coherence"].tolist(), "no_match")
    has_nomatch = (t_nomatch + f_nomatch) > 0

    # traffic light ----
    total_n = len(table)
    noes_n = int(no_es.sum())
    if total_n == 0:
        tl = "na"
    elif noes_n == total_n or has_nomatch:
        tl = "red"
    elif noes_n > 0:
        tl = "yellow"
    else:
        tl = "green"

    # report / summary_text ----
    report: Any
    if tl == "na":
        report = _NO_TESTS
        summary_text = report
    else:
        t_match = _count_coh(t_rows["d_coherence"].tolist(), "match_under_assumptions")
        t_indet = _count_coh(t_rows["d_coherence"].tolist(), "indeterminate")
        f_match = _count_coh(f_rows["eta_coherence"].tolist(), "match_under_assumptions")
        f_indet = _count_coh(f_rows["eta_coherence"].tolist(), "indeterminate")

        coherence_text = _format_coherence_text(
            t_match, t_nomatch, t_indet, "t-tests", "effect size"
        )
        f_coherence_text = _format_coherence_text(
            f_match, f_nomatch, f_indet, "F-tests", "effect size"
        )

        n_missing = len(table_missing)
        has_missing = n_missing > 0

        # select cols for the report table
        report_table = table.loc[:, list(_REPORT_COLS)].rename(columns=_REPORT_COLS)
        detail_table = collapse_section(
            scroll_table(report_table, maxrows=5, maxchars=1000), "All detected and assessed stats"
        )
        detail = detail_table if isinstance(detail_table, list) else [detail_table]

        if not has_missing and not has_nomatch:
            summary_text = (
                "All detected t-tests and F-tests had an effect size reported in the same sentence."
            )
            report = [
                x for x in (summary_text, coherence_text, f_coherence_text) if x is not None
            ] + detail
        else:
            if has_missing:
                s = "" if n_missing == 1 else "s"
                conj = "or" if n_missing == 1 else "and/or"
                noun = "this test" if n_missing == 1 else "these tests"
                summary_text = (
                    f"We found {n_missing:d} t-test{s} {conj} F-test{s} without an effect size "
                    f"in the same sentence. Check {noun} in the table below, and consider adding "
                    "effect sizes that are not given elsewhere."
                )
                if has_nomatch:
                    summary_text += (
                        " Some reported effect sizes also appear inconsistent with the test "
                        "statistic."
                    )
                report_text = (
                    "We recommend checking the sentences below, and adding any missing effect "
                    "sizes."
                )
            else:
                summary_text = (
                    "All effect sizes were reported, but some appear inconsistent with the test "
                    "statistic. This can be because the effect size is not clearly labeled (e.g., "
                    "d, instead of d_rm), because the effect size is not reported with enough "
                    "precision (e.g., 0.3 instead of 0.32), or because the effect size is "
                    "incorrectly reported."
                )
                report_text = (
                    "All tests had effect sizes, but some effect sizes do not match the reported "
                    "test statistic."
                )
            report = [x for x in (report_text, coherence_text, f_coherence_text) if x is not None]
            if has_missing:
                # the test next to its sentence, so that a long sentence is cut around the test and
                # not before it (#957)
                missing = table_missing.loc[:, ["test_text", "text"]]
                missing.columns = ["Reported Test", "Sentence"]
                report.append(scroll_table(missing, colwidths=[0.2, 0.8], maxchars=1000))
            report.append(collapse_section(_GUIDANCE))
            report.extend(detail)

    # return a list ----
    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }


def _is_subscript_t(sentence: str | None, comp: str | None, value: str | None) -> bool:
    """Whether a "t" is the subscript of another symbol, which a converted text can hold apart.

    "R t = 1.35" (reproduction number), "\u03c9 t = .85" (omega total), "M t = .46" (#995). It
    stays a test when its degrees of freedom or p value follow ("in group B t = 2.31, p = .03"),
    and after a longer word or unit ("LMM t = 0.99"). The s of "Student's t" is no symbol, also
    when its apostrophe was lost. When the sentence holds the same value after a "t" of its own
    too, both stay.
    """
    if not sentence or not comp or not value:
        return False
    # extract_eq() writes every minus sign as a hyphen
    number = _rx_esc(value).replace("-", "[-\u2212\u2013]\\s*")
    t_value = rf"t\s*{_rx_esc(comp)}\s*{number}(?!\.?\d)"
    of_symbol = regex.findall(
        rf"(?<![^\s(\[{{,;:=])(?!s\s)\p{{L}}\s+{t_value}"
        r"(?![\s,;(]*(?:df\b|p\b[^=<>\u2264\u2265.,;]{0,12}[=<>\u2264\u2265]))",
        sentence,
    )
    return bool(of_symbol) and len(of_symbol) == len(
        regex.findall(rf"(?<![\p{{L}}\p{{N}}]){t_value}", sentence)
    )


_DASH_VARIANTS_RE = re.compile(r"[\u2010-\u2015\u2212\ufe63\uff0d]")
_VALID_TF_DF_RE = re.compile(r"\d+(?:\.\d+)?(?:,\d+(?:\.\d+)?)?")
_MOD_DF_RE = re.compile(r"\bmod\b", re.IGNORECASE)
_STACKED_SCRIPTS = re.compile(r"(η|ω|eta|omega)(?:\^?2([pg])|([pg])\^?2)")
_SIGNED_EXPONENT = re.compile(
    r"([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*[×xX*]\s*10\s*\^?\s*([+-])\s*(\d+)"
)
_DECIMAL_WITH_NOTE = re.compile(r"([+-]?\d*\.\d+)\.(\d{1,3})")
_RAISED_FRACTION = re.compile(r"[·•∙⋅]\d+")


def _norm_stat_lhs(val: Any) -> str:
    """Canonical dedup key for LHS names across plain ``stat[]`` and formatted ``extract_eq()``.

    Folds Unicode superscripts/subscripts (e.g. ``ηp²`` vs ``ηp2`` vs ``η2 p``, ``R²`` vs ``R2``,
    ``g_av`` vs ``gav``) so bibr's plain ``stat[]`` never duplicates an effect size
    already extracted with superscripts from ``text.formatted``.
    """
    if is_missing(val):
        return ""
    s = unicodedata.normalize("NFKC", str(val)).strip().lower()
    s = re.sub(r"[\s_^]+", "", s)
    # Stacked scripts can flatten either way: η² p and ηp² name the same
    # effect. Restrict the swap to known scripts, keeping η² and ηG² distinct.
    if m := _STACKED_SCRIPTS.fullmatch(s):
        return m[1] + (m[2] or m[3]) + "2"
    if _ADJUSTED_R2.fullmatch(s):
        return "r2adj"
    return s


def _norm_stat_rhs(val: Any) -> str:
    if is_missing(val):
        return ""
    s = _DASH_VARIANTS_RE.sub("-", _stat_numeric_text(str(val).strip()))
    s = re.sub(r"^\s*([-+])\s+", r"\1", s)
    # A signed exponent can flatten to "×10−3" where the formatted
    # equation reads "×10^-3". Never split an unsigned integer like 103.
    if power := _SIGNED_EXPONENT.fullmatch(s):
        return f"{power[1]}×10^{power[2]}{power[3]}"
    return re.sub(r"\s+", " ", s)


def _norm_stat_df(val: Any) -> str:
    if is_missing(val):
        return ""
    s = str(val).strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1]
    return re.sub(r"\s+", "", s)


def _rhs_extends(short: str, long: str) -> bool:
    """Whether *long* extends *short* at a non-numeric boundary (e.g. ``1.0`` vs ``1.0 × 107``)."""
    return (
        bool(short)
        and len(long) > len(short)
        and long.startswith(short)
        and long[len(short)] not in "0123456789."
    )


def _strip_decimal_notes(eq: pd.DataFrame, text_tbl: pd.DataFrame) -> pd.DataFrame:
    """Keep the decimal in 'd = 2.2.<sup>1</sup>', misread as 2.2.1.

    Require a separate raised marker after the sentence's full stop.
    Neither a decimal alone nor an unmarked dotted number is evidence.
    """
    if eq.empty or "formatted" not in text_tbl:
        return eq
    rhs = eq["rhs"].tolist()
    suspects = {
        i: m
        for i, v in enumerate(rhs)
        if isinstance(v, str) and (m := _DECIMAL_WITH_NOTE.fullmatch(v))
    }
    if not suspects:
        return eq
    formatted = {
        (_key(pid), _key(tid)): s
        for pid, tid, s in zip(
            text_tbl["paper_id"], text_tbl["text_id"], text_tbl["formatted"], strict=True
        )
        if isinstance(s, str)
    }
    for i, m in suspects.items():
        key = (_key(eq["paper_id"].iloc[i]), _key(eq["text_id"].iloc[i]))
        if formatted.get(key, "").rstrip().endswith(f"{m[1]}.<sup>{m[2]}</sup>"):
            rhs[i] = m[1]
    return eq.assign(rhs=pd.Series(rhs, index=eq.index, dtype=eq["rhs"].dtype))


def _merge_structured_stats(paper: Any, eq: pd.DataFrame, text_tbl: pd.DataFrame) -> pd.DataFrame:
    """Supplement ``extract_eq(paper)`` with bibr's structured ``stat`` / ``eq`` rows.

    Deduplicates against ``eq`` with multiplicity on ``(paper_id, text_id, lhs, df, comp, rhs)``
    (normalizing dash variants) and skips rows outside ``text_tbl`` (which already excludes
    ``section_type == "references"``).
    """
    from metacheck._r.frames import bind_rows
    from metacheck.papers.model import Paper, PaperList

    if not isinstance(paper, Paper | PaperList):
        return eq
    eq = _strip_decimal_notes(eq, text_tbl)
    papers = [paper] if isinstance(paper, Paper) else list(paper)
    sent_map: dict[tuple[str, str], str] = {}
    for pid, tid, txt in zip(
        text_tbl["paper_id"], text_tbl["text_id"], text_tbl["text"], strict=True
    ):
        sent_map.setdefault((_key(pid), _key(tid)), txt if isinstance(txt, str) else "")
    # Match occurrences one for one, keeping their offsets for the merge.
    # Searching for the RHS alone can find an earlier value with another
    # label or sign and pair a recovered test with the wrong effect size.
    available: dict[tuple[Any, ...], deque[int]] = defaultdict(deque)
    available_by_key: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    starts_by_eq: list[int | None] = [None] * len(eq)
    if len(eq):
        eq_dfs = eq["df"].tolist() if "df" in eq.columns else [None] * len(eq)
        for i, (pid, tid, l_v, d_v, c_v, r_v) in enumerate(
            zip(
                eq["paper_id"], eq["text_id"], eq["lhs"], eq_dfs, eq["comp"], eq["rhs"], strict=True
            )
        ):
            lhs_n = _norm_stat_lhs(l_v)
            df_n = _norm_stat_df(d_v)
            comp_n = "" if is_missing(c_v) else str(c_v).strip()
            rhs_n = _norm_stat_rhs(r_v)
            sig_k = (_key(pid), _key(tid), lhs_n, df_n, comp_n)
            sig = (*sig_k, rhs_n)
            if not available[sig]:
                available_by_key[sig_k].append(rhs_n)
            available[sig].append(i)
    extra_rows: list[dict[str, Any]] = []
    for p in papers:
        src = p.get("stat")
        if not isinstance(src, pd.DataFrame) or len(src) == 0:
            src = p.get("eq")
        if not isinstance(src, pd.DataFrame) or len(src) == 0:
            continue
        if not {"text_id", "lhs", "comp", "rhs"} <= set(src.columns):
            continue
        pid = str(p.paper_id)
        grp_col = (
            "grp_id"
            if "grp_id" in src.columns
            else "group_id"
            if "group_id" in src.columns
            else None
        )
        dfs = src["df"].tolist() if "df" in src.columns else [None] * len(src)
        grps = src[grp_col].tolist() if grp_col is not None else [1] * len(src)
        starts = src["start"].tolist() if "start" in src.columns else [None] * len(src)
        ends = src["end"].tolist() if "end" in src.columns else [None] * len(src)
        seen_src_offsets: set[tuple[Any, ...]] = set()
        for tid, l_v, d_v, c_v, r_v, g_v, st_v, end_v in zip(
            src["text_id"].tolist(),
            src["lhs"].tolist(),
            dfs,
            src["comp"].tolist(),
            src["rhs"].tolist(),
            grps,
            starts,
            ends,
            strict=True,
        ):
            if is_missing(tid) or is_missing(l_v) or is_missing(c_v) or is_missing(r_v):
                continue
            row_key = (_key(pid), _key(tid))
            if row_key not in sent_map:
                continue
            # Clean PDF line-wrap whitespace inside numbers (e.g. "-\r\n3.37" -> "-3.37")
            rhs_clean = re.sub(
                r"^\s*([-+\u2010-\u2015\u2212\ufe63\uff0d])\s+", r"\1", str(r_v).strip()
            )
            rhs_clean = re.sub(r"\s+", " ", rhs_clean)
            if rhs_clean.startswith("["):  # "95% CI d = [1.08, 2.03]": an interval, no effect size
                continue
            lhs_n = _norm_stat_lhs(l_v)
            df_n = _norm_stat_df(d_v)
            comp_n = str(c_v).strip()
            # Reject pseudocode / modular-arithmetic stat rows from older cached exports
            # (e.g. "if t (mod 10) == 0 then" -> lhs="t", df="mod 10").
            if comp_n == "==":
                continue
            if not is_missing(d_v) and _MOD_DF_RE.search(str(d_v)):
                continue
            if lhs_n in ("t", "f") and df_n and not _VALID_TF_DF_RE.fullmatch(df_n):
                continue
            rhs_n = _norm_stat_rhs(rhs_clean)
            # Older stat rows can stop at the raised decimal in "F = 4⋅25".
            # Only use the full reading when its printed offset, integer
            # part and parsed equation agree. A separate F = 4 is distinct.
            if not is_missing(end_v) and re.fullmatch(r"[+-]?\d+", rhs_n):
                sentence = sent_map[row_key]
                end = int(end_v)
                if tail := _RAISED_FRACTION.match(sentence, end):
                    full = _norm_stat_rhs(sentence[end - len(rhs_clean) : tail.end()])
                    if full.startswith(rhs_n + ".") and available.get(
                        (*row_key, lhs_n, df_n, comp_n, full)
                    ):
                        rhs_n = full
            # extract_eq reads the symbol without a preceding word. A
            # structured row sometimes includes it. Only match the shorter
            # form if that exact qualifier, comparison and value are printed.
            if lhs_n in ("adj.r2", "adjr2", "adjustedr2"):
                if any(_qualifiers(sent_map[row_key], _ADJ_WORD, "R2", comp_n, rhs_n)):
                    lhs_n = "r2"
            elif lhs_n in ("partialη2", "partialeta2"):
                base = lhs_n.removeprefix("partial")
                if any(_qualifiers(sent_map[row_key], "partial", base, comp_n, rhs_n)):
                    lhs_n = base
            sig_k = (*row_key, lhs_n, df_n, comp_n)
            sig = (*sig_k, rhs_n)
            if lhs_n == "r2" and not available.get(sig):
                # The subscript can lie outside the plain stat span.
                adjusted_sig = (*row_key, "r2adj", df_n, comp_n, rhs_n)
                if available.get(adjusted_sig) and _ADJUSTED_R2.search(sent_map[row_key]):
                    sig = adjusted_sig
            # Also match when extract_eq stopped at a numeric prefix (e.g. "1.0" vs "1.0 × 107")
            if not available.get(sig):
                for eq_rhs in available_by_key.get(sig_k, ()):
                    ext_sig = (*sig_k, eq_rhs)
                    if available.get(ext_sig) and (
                        _rhs_extends(eq_rhs, rhs_n) or _rhs_extends(rhs_n, eq_rhs)
                    ):
                        sig = ext_sig
                        break
            start = None if is_missing(st_v) else int(st_v)
            if start is not None:
                off_key = (*sig, start)
                if off_key in seen_src_offsets:
                    continue
                seen_src_offsets.add(off_key)
            if occurrences := available.get(sig):
                starts_by_eq[occurrences.popleft()] = start
                continue
            df_str: Any = None
            if not is_missing(d_v):
                ds = str(d_v).strip()
                df_str = ds if (ds.startswith("(") and ds.endswith(")")) else f"({ds})"
            # A mathematical italic eta (𝜂) or literal subscript (ₚ) can
            # leave only a structured reading. Give it the same display
            # as a formatted partial eta- or omega-squared.
            lhs = lhs_n[0] + "p²" if lhs_n in ("ηp2", "ωp2") else str(l_v)
            extra_rows.append(
                {
                    "text_id": tid,
                    "grp_id": 1 if is_missing(g_v) else g_v,
                    "lhs": lhs,
                    "df": df_str,
                    "comp": str(c_v),
                    "rhs": rhs_clean,
                    "paper_id": pid,
                    "_start": start,
                }
            )
    if not extra_rows:
        return eq
    add_df = pd.DataFrame(
        {
            "text_id": pd.Series([r["text_id"] for r in extra_rows], dtype="Int64"),
            "grp_id": pd.Series([r["grp_id"] for r in extra_rows], dtype="Int64"),
            "lhs": pd.Series([r["lhs"] for r in extra_rows], dtype="string"),
            "df": pd.Series([r["df"] for r in extra_rows], dtype="string"),
            "comp": pd.Series([r["comp"] for r in extra_rows], dtype="string"),
            "rhs": pd.Series([r["rhs"] for r in extra_rows], dtype="string"),
            "paper_id": pd.Series([r["paper_id"] for r in extra_rows], dtype="string"),
        }
    )
    # Order merged rows within each sentence by character offset in the sentence so
    # recovered tests pair with the right adjacent effect size (not appended out of order).
    merged = bind_rows([eq, add_df]).reset_index(drop=True) if len(eq) else add_df
    extra_starts = starts_by_eq + [r["_start"] for r in extra_rows]
    # Only insert into sentences that actually gained an extra row. The
    # order of extract_eq is authoritative: a stale structured offset
    # (often another occurrence of the same RHS) must never swap two
    # tests or effect sizes that the text already ordered.
    touched = {(_key(r["paper_id"]), _key(r["text_id"])) for r in extra_rows}
    by_sent: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, (pid, tid) in enumerate(zip(merged["paper_id"], merged["text_id"], strict=True)):
        if (key := (_key(pid), _key(tid))) in touched:
            by_sent[key].append(i)
    new_order = list(range(len(merged)))
    rhs = merged["rhs"].tolist()
    for key, idxs in by_sent.items():
        sent = _DASH_VARIANTS_RE.sub("-", sent_map.get(key, ""))
        positions: dict[int, int] = {}
        cursor = 0
        for i in idxs:
            start = extra_starts[i]
            if start is None or (i < len(eq) and start < cursor):
                needle = _norm_stat_rhs(rhs[i])
                pos = sent.find(needle, cursor if i < len(eq) else 0) if needle else -1
                start = pos if pos >= 0 else cursor if i < len(eq) else len(sent)
            positions[i] = start
            if i < len(eq):
                cursor = start + 1
        for slot, src_i in zip(idxs, sorted(idxs, key=positions.__getitem__), strict=True):
            new_order[slot] = src_i
    return merged.iloc[new_order].reset_index(drop=True)
