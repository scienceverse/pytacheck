"""Data-quality checks on single columns (private; see :mod:`metacheck.datacheck.checks`).

Port of ``R/data_check_helpers.R``: ``data_check_scale_values()`` through
``data_check_colname_collisions()``.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import numpy as np

from metacheck._r.base import plural, r_sort_key, signif
from metacheck._r.regex import grepl, gsub, regextract_all
from metacheck._values import as_float, as_str
from metacheck.datacheck._kinds import (
    CATEGORICAL,
    LOGICAL,
    NUMERIC,
    TEXT,
    WS,
    as_numbers,
    as_text,
    column,
    is_integer,
    kind,
    trimmed_counts,
)

__all__ = [
    "_DATA_MISSING_SENTINELS",
    "data_check_case_issues",
    "data_check_colname",
    "data_check_colname_collisions",
    "data_check_constant",
    "data_check_design_name",
    "data_check_empty",
    "data_check_numeric_in_text",
    "data_check_outliers",
    "data_check_scale_values",
    "data_check_spss_filter",
    "data_check_whitespace",
]

#: R: .data_missing_sentinels -- numeric codes commonly used for missing data
#: (defined next to data_check_scale_values() in R/data_check_helpers.R).
_DATA_MISSING_SENTINELS: tuple[float, ...] = (
    # 9x-block (don't know / refused / not applicable)
    97, 98, 99,
    997, 998, 999,
    9997, 9998, 9999,
    99997, 99998, 99999,
    # repeated-digit 8- and 7-families
    88, 888, 8888, 88888,
    77, 777, 7777, 77777,
    # extreme repeated placeholders at wide field widths
    999999, 888888, 777777, 99999999,
    # the two attested negative codings
    -99, -999,
)  # fmt: skip


def _num(v: float) -> str:
    """``as.character()`` of one number."""
    return as_str(v) or "NaN"


def _finite_numbers(x: Any) -> list[float]:
    """``as.numeric(x)`` without NA, NaN and infinities."""
    a = as_numbers(x)
    return a[np.isfinite(a)].tolist()  # type: ignore[no-any-return]


def _mean(flags: list[bool]) -> float:
    return sum(flags) / len(flags) if flags else math.nan


def data_check_scale_values(
    x: Any,
    sentinels: Any = _DATA_MISSING_SENTINELS,
    declared: Any = None,
    valid_values: Any = None,
    valid_range: Any = None,
    n_max: int = 10,
    min_ground_truth_coverage: float = 0.5,
    infer: bool = True,
) -> dict[str, Any]:
    """Flag values that fall outside a rating scale's valid range.

    Port of ``R/data_check_helpers.R::data_check_scale_values()``. Returns a
    dict with ``problem``, ``message``, ``values`` (the out-of-scale values),
    ``lower``/``upper`` (the valid range) and ``classes`` (``"missing"``,
    ``"typo:<intended>"`` or ``"unexplained"`` per value). Ground truth
    (*valid_values* / *valid_range*) is used only when it covers at least
    *min_ground_truth_coverage* of the data; otherwise the range is inferred
    with ``.detect_likert_scale()``, or, with ``infer=False``, nothing is flagged for the column
    (``codebook_check`` reports only values outside a range the authors documented).
    """
    none: dict[str, Any] = {
        "problem": False,
        "message": "",
        "values": None,
        "lower": math.nan,
        "upper": math.nan,
        "classes": [],
    }
    col = column(x)
    if kind(col) != NUMERIC:
        return none
    xv: list[Any] = _finite_numbers(col)
    if not xv:
        return none
    if is_integer(col):
        xv = [int(e) for e in xv]

    declared_num = set(_finite_numbers(declared)) if declared is not None else set()
    sentinel_set = set(_finite_numbers(sentinels)) if sentinels is not None else set()

    # -- the valid range: ground truth, else an inferred scale --
    valid_set: list[Any] | None
    lo: Any = None
    hi: Any = None
    interval = False  # the valid values are the interval [lo, hi]
    contiguous = False  # the valid values are every whole number from lo to hi
    extra: set[Any] = set()  # documented codes for missing data: valid, not scale points
    if valid_values is not None and len(column(valid_values)) > 0:
        vv = sorted(set(_finite_numbers(valid_values)))
        if not vv:
            return none
        # A documented code for missing data (99 = "no answer") is a valid value but not a
        # point of the scale: among the scale points, "1, 7, 99" became the scale 1-99 as
        # soon as one value lay between 7 and 99. Such a code is declared as missing or is a
        # sentinel, and does not continue the run of whole numbers of the other codes.
        miss_like = [v in declared_num or v in sentinel_set for v in vv]
        run: list[int] = []
        for k, v in enumerate(vv):
            run.append(0 if k == 0 else run[-1] + (v - vv[k - 1] != 1))
        point_runs = {r for r, m in zip(run, miss_like, strict=True) if not m}
        detached = [m and r not in point_runs for r, m in zip(run, miss_like, strict=True)]
        if any(detached) and sum(not d for d in detached) >= 2:
            extra = {v for v, d in zip(vv, detached, strict=True) if d}
            vv = [v for v, d in zip(vv, detached, strict=True) if not d]
        # Some codebooks carry only the labelled anchors of a rating scale (1/9 for 1-9):
        # interior whole numbers in the data make the scale every whole number between.
        vv_int = all(f == round(f) for f in vv)
        if vv_int and len(vv) >= 2 and (vv[-1] - vv[0]) >= 2:
            vv_set = set(vv)
            contiguous = any(
                vv[0] < e < vv[-1] and e not in vv_set and e not in extra
                for e in {e for e in xv if e == round(e)}
            )
        valid_set = vv
        lo = min(valid_set)
        hi = max(valid_set)
        if not contiguous:
            contiguous = (
                vv_int
                and len(valid_set) >= 2
                and all(b - a == 1 for a, b in itertools.pairwise(valid_set))
            )
        # For contiguous non-negative rating scales, anchor a sparsely observed floor to
        # the natural start (0 when 0 is observed, otherwise 1).
        if contiguous and lo >= 0:
            natural_floor = 0 if any(e == 0 for e in xv) else 1
            if natural_floor < lo <= natural_floor + 2:
                lo = natural_floor
    elif valid_range is not None and _finite_pair(valid_range):
        vr = as_numbers(valid_range).tolist()
        lo = min(vr)
        hi = max(vr)
        # A range with whole-number bounds is a rating scale (its integer levels);
        # fractional bounds describe a continuous interval (R's lo:hi made 1.5, 2.5, ...,
        # and its "%d" stopped on them, U55).
        interval = lo != round(lo) or hi != round(hi)
        contiguous = not interval
        valid_set = [lo, hi]
    else:
        valid_set = None

    def in_scale(e: Any) -> bool:
        # the whole numbers from lo to hi are not written out (lo:hi for the codes 1, 7
        # and 99999999 took 42 seconds in R)
        if interval:
            ok = lo <= e <= hi
        elif contiguous:
            ok = lo <= e <= hi and e == round(e)
        else:
            ok = e in valid_set  # type: ignore[operator]
        return ok or e in extra

    # -- ground truth must explain most of the data --
    if valid_set is not None and _mean([in_scale(e) for e in xv]) < min_ground_truth_coverage:
        valid_set = None
        interval = False
        extra = set()

    if valid_set is None and infer is not True:
        return none
    if valid_set is None:
        sc = _likert_scale(xv)
        if sc is None:
            return none
        lo = sc["lo"]
        hi = sc["hi"]
        interval = False
        contiguous = True
        valid_set = [lo, hi]

    out = sorted({e for e in xv if not in_scale(e)})
    if not out:
        return {
            "problem": False,
            "message": "",
            "values": None,
            "lower": lo,
            "upper": hi,
            "classes": [],
        }

    # .scale_typo_of(): an int e (integer column) takes R's integer path there
    from metacheck.datacheck.columns import _scale_typo_of

    def classify(e: Any) -> str:
        if e in declared_num:
            return "missing"
        if e in sentinel_set:
            return "missing"
        typo = _scale_typo_of(e, lo, hi)
        if typo is not None and typo == typo:
            return "typo:" + _num(typo)
        return "unexplained"

    classes = [classify(e) for e in out]

    def describe(e: Any, cls: str) -> str:
        s = _num(e)
        if cls == "missing":
            return f"{s} (looks like a missing-data code -> recode to NA)"
        if cls.startswith("typo:"):
            return f"{s} (looks like a typo of {cls[5:]})"
        return f"{s} (outside the scale, cause unclear)"

    n_show = min(len(out), int(n_max))
    parts = [describe(out[i], classes[i]) for i in range(n_show)]
    msg = (
        f"{len(out)} value{plural(len(out))} outside the {_bound(lo)}-{_bound(hi)} scale: "
        + ", ".join(parts)
        + (", ..." if len(out) > n_max else "")
    )
    return {
        "problem": True,
        "message": msg,
        "values": out,
        "lower": lo,
        "upper": hi,
        "classes": classes,
    }


def _bound(v: Any) -> str:
    """A scale bound in a message: ``%d`` for a whole number, else its decimal
    form (R's ``sprintf("%d")`` fails on a fractional ground-truth bound)."""
    if isinstance(v, int) or (v == v and not math.isinf(v) and v == round(v)):
        return str(int(v))
    return _num(v)


def _likert_scale(xv: list[Any]) -> Any:
    """``.detect_likert_scale(xv)`` for finite *xv*, skipping the call when its
    own opening checks already return ``NULL``: fewer than 20 values, a
    non-integer value, or fewer than 2 / more than 23 distinct levels (counted
    only when every value is in R's integer range, as ``as.integer()`` turns
    the others into ``NA``, which ``sort(unique())`` then drops)."""
    if len(xv) < 20:
        return None
    u = set(xv)
    if any(e != round(e) for e in u):
        return None
    if all(abs(e) <= 2147483647 for e in u) and not 2 <= len(u) <= 23:
        return None
    from metacheck.datacheck.files import _detect_likert_scale

    return _detect_likert_scale(xv)


def _finite_pair(valid_range: Any) -> bool:
    """``length(valid_range) == 2 && all(is.finite(valid_range))``."""
    col = column(valid_range)
    if len(col) != 2 or kind(col) not in (NUMERIC, LOGICAL):
        return False
    return bool(np.isfinite(as_numbers(col)).all())


def data_check_outliers(x: Any, k: float = 1.5, n_max: int = 10) -> dict[str, Any]:
    """Flag Tukey (IQR) outliers in a numeric vector.

    Port of ``R/data_check_helpers.R::data_check_outliers()``: values below
    ``Q1 - k * IQR`` or above ``Q3 + k * IQR`` (type-7 quantiles).
    """
    none: dict[str, Any] = {
        "problem": False,
        "message": "",
        "values": None,
        "lower": math.nan,
        "upper": math.nan,
    }
    col = column(x)
    if kind(col) != NUMERIC:
        return none
    a = as_numbers(col)
    a = a[~np.isnan(a)]
    if a.size < 4:
        return none
    srt = np.sort(a)
    q1, q3 = _quantile7(srt, 0.25), _quantile7(srt, 0.75)
    iqr = q3 - q1
    # Both quartiles the same infinity (c(1, Inf, Inf, Inf)): Inf - Inf is NaN,
    # which is "no spread" just like iqr == 0 (R fails on it in `if`).
    if iqr != iqr or iqr == 0:
        return none
    lower = q1 - k * iqr
    upper = q3 + k * iqr
    out: list[Any] = list(dict.fromkeys(a[(a < lower) | (a > upper)].tolist()))  # unique()
    if is_integer(col):
        out = [int(e) for e in out]
    if not out:
        return {"problem": False, "message": "", "values": None, "lower": lower, "upper": upper}
    shown = sorted(out)[: int(n_max)]
    shown_txt = ", ".join(_signif4(e) for e in shown)
    msg = (
        f"{len(out)} outlier value{plural(len(out))} outside "
        f"[{lower:.3g}, {upper:.3g}]: {shown_txt}" + (", ..." if len(out) > n_max else "")
    )
    return {"problem": True, "message": msg, "values": out, "lower": lower, "upper": upper}


def _quantile7(a: np.ndarray, p: float) -> float:
    """``quantile(a, p, type = 7)`` of sorted *a*, with R's arithmetic.

    (numpy's ``method="linear"`` interpolates differently, which moves a
    reported bound in its last digit, and gives NaN next to an infinity.)
    """
    h = (a.size - 1) * p
    lo = int(h)
    q = float(a[lo])
    if h > lo and a[lo + 1] != q:
        q = (1 - (h - lo)) * q + (h - lo) * float(a[lo + 1])
    return q


def _signif4(e: float) -> str:
    f = float(e)
    return _num(float(signif(f, 4)) if math.isfinite(f) else f)


def _doubles_may_collide(values: Any) -> bool:
    """Could two of these distinct doubles print alike under ``as.character()``?

    Only values within a relative 1e-14 of each other can share 15 significant
    digits, so the (vectorised) check is exact in the "no" direction.
    """
    u = np.sort(np.asarray(values, dtype="float64"))
    u = u[np.isfinite(u)]
    if u.size < 2:
        return False
    scale = np.maximum(np.abs(u[:-1]), np.abs(u[1:]))
    return bool(np.any(np.diff(u) <= 1e-14 * scale))


def data_check_constant(x: Any, threshold: float = 0.99) -> dict[str, Any]:
    """Flag a constant or near-constant column.

    Port of ``R/data_check_helpers.R::data_check_constant()``: the column is
    constant when it has one distinct non-missing value, near-constant
    (``near = True``) when the most common value covers at least *threshold*.
    Values are counted like ``table(x)``: a categorical's levels include the
    unused ones, doubles that print alike are one level, and of tied levels
    the first in sort order is reported.
    """
    col = column(x).dropna()
    n = len(col)
    if n == 0:
        return {"problem": False, "message": "", "values": None, "near": False}
    k = kind(col)
    counts = col.value_counts(sort=False)
    if k == CATEGORICAL:
        # a level that no value has does not count (R: droplevels())
        counts = counts.reindex(col.cat.categories, fill_value=0)
        counts = counts[counts > 0]
    elif k == NUMERIC and not is_integer(col) and _doubles_may_collide(counts.index):
        counts = counts.sort_index()
        counts = counts.groupby(as_text(counts.index), sort=False).sum()
        k = CATEGORICAL  # the levels are now labels, in numeric order
    top_count = int(counts.max())
    tied: list[Any] = [v for v, c in counts.items() if c == top_count]
    if k == CATEGORICAL:
        first = tied[0]
    elif k == TEXT:
        first = min(tied, key=lambda v: r_sort_key(as_text([v])[0]))
    else:
        first = min(tied)
    label = as_text([first])[0]
    if len(counts) == 1:
        return {
            "problem": True,
            "message": f'Column is constant: every value is "{label}".',
            "values": label,
            "near": False,
        }
    if top_count / n >= threshold:
        return {
            "problem": True,
            "message": f'Near-constant: {100 * top_count / n:.0f}% of values are "{label}".',
            "values": label,
            "near": True,
        }
    return {"problem": False, "message": "", "values": None, "near": False}


def data_check_empty(x: Any) -> dict[str, Any]:
    """Flag a column with no observed values (all NA, or blank text).

    Port of ``R/data_check_helpers.R::data_check_empty()``.
    """
    none: dict[str, Any] = {"problem": False, "message": "", "values": None}
    col = column(x)
    n = len(col)
    if n == 0:
        return none
    if kind(col) == NUMERIC:
        filled = bool(col.notna().any())
    else:
        filled = any(s is not None and s.strip(WS) for s in as_text(col))
    if filled:
        return none
    return {
        "problem": True,
        "message": f"Column is empty: all {n} value{plural(n)} {'is' if n == 1 else 'are'} missing.",
        "values": None,
    }


_DESIGN_NAME_RE = (
    r"(?i)(^|[._ -])(cond(ition)?|grp|group|treat(ment)?|arm|dose|manip(ulation)?"
    r"|intervention)([._ -]|[0-9]|$)"
)


def data_check_design_name(col: Any) -> Any:
    """Does a column name look like an experimental design variable?

    Port of ``R/data_check_helpers.R::data_check_design_name()``
    (vectorised like ``grepl()``: a string gives a bool, a list a list).
    """
    return grepl(_DESIGN_NAME_RE, col, perl=True)


_SPSS_ALL = (
    'SPSS "Select Cases" filter variable: every row is selected (value 1), so the file '
    "appears to have been saved after deleting unselected cases -- the shared data are a "
    "pre-filtered subset of what was collected."
)


def data_check_spss_filter(col: Any, x: Any) -> dict[str, Any]:
    """Flag an SPSS "Select Cases" filter variable (``filter_$``).

    Port of ``R/data_check_helpers.R::data_check_spss_filter()``; ``values``
    is ``{"selected": n, "total": n}``.
    """
    none: dict[str, Any] = {"problem": False, "message": "", "values": None}
    if col is None:  # grepl(p, NA) is FALSE
        return none
    cols = as_text(col)
    if not cols:
        raise ValueError("argument is of length zero")
    if len(cols) > 1:
        raise ValueError("the condition has length > 1")
    if not grepl(r"(?i)^filter_[$._]?$", cols[0], perl=True):
        return none
    a = as_numbers(x)
    v = a[~np.isnan(a)]
    if not v.size:
        return none
    n_sel = int((v == 1).sum())
    if n_sel == len(v):
        msg = _SPSS_ALL
    else:
        msg = (
            f'SPSS "Select Cases" filter variable: {n_sel} of {len(v)} rows are selected '
            "(value 1). The reported analyses likely used only the selected rows; re-apply "
            "this filter to reproduce them."
        )
    return {"problem": True, "message": msg, "values": {"selected": n_sel, "total": len(v)}}


def data_check_case_issues(x: Any) -> dict[str, Any]:
    """Flag categorical levels that differ only by letter case ("Male"/"male").

    Port of ``R/data_check_helpers.R::data_check_case_issues()``.
    """
    none: dict[str, Any] = {"problem": False, "message": "", "values": None}
    col = column(x)
    if kind(col) == NUMERIC:
        return none
    xs = list(dict.fromkeys(s for s in as_text(col) if s is not None and s.strip(WS)))
    if not xs:
        return none
    lower = [s.lower() for s in xs]
    seen: set[str | None] = set()
    dup: list[str | None] = []
    for low in lower:
        if low in seen:
            dup.append(low)
        else:
            seen.add(low)
    if not dup:
        return none
    groups = [
        "/".join(s for s, low in zip(xs, lower, strict=True) if low == d)
        for d in dict.fromkeys(dup)
    ]
    return {
        "problem": True,
        "message": "Categories differing only by case: " + "; ".join(groups),
        "values": groups,
    }


def data_check_whitespace(x: Any) -> dict[str, Any]:
    """Flag values with leading or trailing whitespace.

    Port of ``R/data_check_helpers.R::data_check_whitespace()``.
    """
    none: dict[str, Any] = {"problem": False, "message": "", "values": None}
    col = column(x)
    if kind(col) == NUMERIC:
        return none
    padded = list(
        dict.fromkeys(s for s in as_text(col) if s is not None and (t := s.strip(WS)) != s and t)
    )
    if not padded:
        return none
    shown = ", ".join(f'"{s}"' for s in padded[:10])
    return {
        "problem": True,
        "message": f"{len(padded)} value{plural(len(padded))} with leading/trailing whitespace: {shown}",
        "values": padded,
    }


def data_check_numeric_in_text(x: Any, threshold: float = 0.8, n_max: int = 10) -> dict[str, Any]:
    """Flag a mostly-numeric column stored as text.

    Port of ``R/data_check_helpers.R::data_check_numeric_in_text()``: at least
    *threshold* (but not all) of the non-empty values parse as numbers, with
    comma decimals accepted.
    """
    none: dict[str, Any] = {"problem": False, "message": "", "values": None}
    col = column(x)
    if kind(col) == NUMERIC:
        return none
    counts = trimmed_counts(col)
    n_total = counts.total()
    if n_total < 5:
        return none
    bad = [s for s in counts if (f := as_float(s.replace(",", "."))) is None or f != f]
    frac_num = (n_total - sum(counts[s] for s in bad)) / n_total
    if frac_num < threshold or frac_num >= 1:
        return none
    shown = ", ".join(f'"{s}"' for s in bad[: int(n_max)])
    return {
        "problem": True,
        "message": (
            f"Column is {math.floor(100 * frac_num):d}% numeric but {len(bad)} "
            f"value{plural(len(bad))} cannot be parsed: {shown}"
        ),
        "values": bad,
    }


_ILLEGAL_RE = r'[<>:"/\\|?*]'


def data_check_colname(col_name: Any, max_chars: int = 64) -> dict[str, Any]:
    """Flag a problematic column name (file-illegal/control characters, padding, length).

    Port of ``R/data_check_helpers.R::data_check_colname()``.
    """
    none: dict[str, Any] = {"problem": False, "message": "", "values": None}
    nms = as_text(col_name)
    if len(nms) != 1 or nms[0] is None:
        return none
    nm = nms[0]
    illegal = regextract_all(_ILLEGAL_RE, nm)
    ctrl = regextract_all("[[:cntrl:]]", nm)
    issues: list[str] = []
    if illegal:
        quoted = ", ".join(dict.fromkeys(f'"{c}"' for c in illegal))
        issues.append(f"characters not allowed in file names ({quoted})")
    if ctrl:
        issues.append(f"{len(ctrl)} control character{plural(len(ctrl))} (tab/newline)")
    if nm != nm.strip(WS):
        issues.append("leading/trailing whitespace")
    if len(nm) > max_chars:
        issues.append(
            f"a length of {len(nm)} characters (SPSS allows at most 64, SAS and Stata 32, "
            "so this name cannot be imported there without renaming)"
        )
    if not issues:
        return none
    bad_chars = list(dict.fromkeys([*illegal, *ctrl]))
    return {
        "problem": True,
        "message": (
            f"Column name has {'; '.join(issues)}. Such names break when reused as file names "
            "or in code; prefer short names of letters, digits and underscores."
            + (
                " A name like this can also mean the file's header was not parsed as intended."
                if bad_chars
                else ""
            )
        ),
        "values": bad_chars if bad_chars else None,
    }


class _NamedMessages(Mapping[str, str]):
    """An R named list of messages: a name repeats once per column that has it.

    ``x[name]`` is the first match (R's ``x[[name]]``); iterating yields every
    name in order, repeats included, and :meth:`items` every message.
    """

    def __init__(self, names: Sequence[str], values: Sequence[str]) -> None:
        self._names = list(names)
        self._values = list(values)
        self._first: dict[str, int] = {}
        for i, n in enumerate(self._names):
            self._first.setdefault(n, i)

    def __getitem__(self, key: str) -> str:
        i = self._first.get(key) if isinstance(key, str) else None
        if i is None:
            raise KeyError(key)
        return self._values[i]

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._first

    def __iter__(self) -> Iterator[str]:
        return iter(list(self._names))

    def __len__(self) -> int:
        return len(self._names)

    def keys(self) -> list[str]:  # type: ignore[override]
        return list(self._names)

    def values(self) -> list[str]:  # type: ignore[override]
        return list(self._values)

    def items(self) -> list[tuple[str, str]]:  # type: ignore[override]
        return list(zip(self._names, self._values, strict=True))

    def __repr__(self) -> str:
        return f"_NamedMessages({self.items()!r})"


def data_check_colname_collisions(col_names: Any) -> Mapping[str, str]:
    """Flag column names that collide once special characters are replaced by ``_``.

    Port of ``R/data_check_helpers.R::data_check_colname_collisions()``:
    returns a mapping from each colliding column to a message (empty when all
    names stay distinct). Like R's named list it holds one element per
    colliding column, so a name that two columns share appears twice
    (iterating gives every name; ``x[name]`` is the first match). A blank
    (``""``) name collides like any other (metacheck's ``setNames()`` fix of
    U56, which R stored where no lookup by name could read it back).
    """
    nms = as_text(col_names)
    keys = gsub(r"[^\p{L}\p{N}]", "_", nms, perl=True)
    seen: set[str | None] = set()
    dups: list[str | None] = []
    for k in keys:
        if k in seen:
            dups.append(k)
        else:
            seen.add(k)
    names: list[str] = []
    values: list[str] = []
    for k in dict.fromkeys(dups):
        if k is None:
            continue
        idx = [i for i, kk in enumerate(keys) if kk == k]
        members = [nms[i] for i in idx]
        for i in idx:
            me = nms[i]
            others = list(dict.fromkeys(m for m in members if m != me))
            if not others:
                n_same = sum(1 for m in members if m == me) - 1
                desc = f"{n_same} other identically named column{plural(n_same)}"
            else:
                desc = ", ".join(f'"{o}"' for o in others[:5])
            names.append(me)  # type: ignore[arg-type]
            values.append(
                f'Column name becomes "{k}" when special characters are replaced, the same as '
                f"{desc}: tools that sanitize names (R's make.names(), SPSS/SAS/Stata import, "
                "codebook section links) cannot tell these columns apart."
            )
    return _NamedMessages(names, values)
