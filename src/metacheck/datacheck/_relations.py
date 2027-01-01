"""The shape of a column's values, and what the columns of a table say about each other.

Port of ``.col_shape_level()``, ``.table_relations()`` and ``.item_runs()`` of
``R/data_check_helpers.R`` (metacheck 0.5.2): data_check describes a column in three
layers by how certain each is -- the facts of its values (``data_col_stats()``), the
``shape`` derived from them alone, and a ``measurement_level`` set only as far as there
is evidence (``level_source``) -- and finds codes paired with a text column, scores of
item blocks and the unit of each table.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

from metacheck._json import loads as json_loads
from metacheck._r import format_num, r_round, r_sort_key, signif
from metacheck._r.regex import grepl, regexec
from metacheck._values import as_float, is_missing
from metacheck.datacheck._kinds import NUMERIC, as_text, column, kind

__all__ = [
    "_answer_neutral",
    "_answer_numbers",
    "_col_answer_order",
    "_col_shape_level",
    "_copy_how",
    "_item_runs",
    "_recoded_copies",
    "_reorder_value_counts",
    "_reversed_items",
    "_table_relations",
]

#: R: .shape_min_values -- fewer values say little about a column's shape
_SHAPE_MIN_VALUES = 30
#: R: .design_min_each -- each value of a design column occurs this often
_DESIGN_MIN_EACH = 4
#: R: .scale_run_min -- neighbouring columns with one range that count as rating items
_SCALE_RUN_MIN = 4
#: R: .value_counts_max / .value_counts_nchar
_VALUE_COUNTS_MAX = 20
_VALUE_COUNTS_NCHAR = 40
#: R: .answer_set_min_cols / .answer_set_max_values
_ANSWER_SET_MIN_COLS = 3
_ANSWER_SET_MAX_VALUES = 10
#: R: .pair_min_values, .score_tolerance, .score_min_share, .score_max_pairs, .unit_distinct_share
_PAIR_MIN_VALUES = 3
_SCORE_TOLERANCE = 0.006
_SCORE_MIN_SHARE = 0.95
_SCORE_MAX_PAIRS = 300
_UNIT_DISTINCT_SHARE = 0.95
#: R: .unnamed_col_re / .unnamed_table_share -- names a reader made up
_UNNAMED_COL_RE = r"^(\.\.\.\d+|col_\d+|V\d+|X(\.\d+)?|Unnamed.*|)$"
_UNNAMED_TABLE_SHARE = 0.5


def _item_runs(key: Sequence[Any], min_items: int) -> list[list[int]]:
    """The runs of neighbouring columns with the same *key* (0-based positions).

    Port of ``.item_runs()``: one run per stretch of at least *min_items* columns
    with one key; a ``None`` key (not an item), or a change of key, ends a run.
    """
    runs: list[list[int]] = []
    start = 0
    for j in range(1, len(key) + 1):
        if j == len(key) or key[j] is None or key[j - 1] is None or key[j] != key[j - 1]:
            if key[start] is not None and j - start >= min_items:
                runs.append(list(range(start, j)))
            start = j
    return runs


def _num(v: Any) -> float:
    return math.nan if is_missing(v) else float(v)


def _col(cols: pd.DataFrame, name: str) -> list[Any]:
    if name not in cols.columns:
        return [None] * len(cols)
    return [None if is_missing(v) else v for v in cols[name].tolist()]


def _col_shape_level(cols: pd.DataFrame) -> pd.DataFrame:
    """The shape of each column's values, and the level and role that follow.

    Port of ``.col_shape_level()``: adds ``shape`` and ``level_source`` to data_check's
    table of columns and completes ``measurement_level`` (never missing: "unknown",
    "empty" and "constant" where the values do not decide), ``role`` ("design",
    "identifier") and ``concept`` ("id", "scale_score", "likert").
    """
    if not isinstance(cols, pd.DataFrame) or len(cols) == 0:
        return cols
    m = len(cols)
    n = [_num(v) for v in _col(cols, "n")]
    k = [_num(v) for v in _col(cols, "n_unique")]
    lo = [_num(v) for v in _col(cols, "min")]
    hi = [_num(v) for v in _col(cols, "max")]
    whole = [v is True or v == True for v in _col(cols, "whole")]  # noqa: E712 - numpy bools
    all_diff = [v is True or v == True for v in _col(cols, "all_different")]  # noqa: E712
    equal = [v is True or v == True for v in _col(cols, "equal_counts")]  # noqa: E712
    free = [v is True or v == True for v in _col(cols, "free_text")]  # noqa: E712
    rep = _col(cols, "representation")
    quality = _col(cols, "quality")
    number = [r == "numeric" and lo[i] == lo[i] for i, r in enumerate(rep)]

    shape: list[str] = []
    for i in range(m):
        ki, ni = k[i], n[i]
        if quality[i] == "empty" or ni == 0:
            s = "empty"
        elif ki == 1:
            s = "constant"
        elif rep[i] == "datetime":
            s = "date or time"
        elif ni < _SHAPE_MIN_VALUES:
            s = "too few values"
        # every value differs: text, or whole numbers without gaps (a row number)
        elif (
            all_diff[i]
            and not free[i]
            and (not number[i] or (whole[i] and hi[i] - lo[i] + 1 == ni))
        ):
            s = "all different"
        elif free[i]:
            s = "free text"
        elif ki == 2:
            s = "two values"
        elif not number[i] and ki <= _VALUE_COUNTS_MAX:
            s = "few categories"
        elif not number[i]:
            s = "many categories"
        elif whole[i] and ki <= _VALUE_COUNTS_MAX:
            s = "few whole numbers"
        elif lo[i] < 0:
            s = "signed numbers"
        elif whole[i]:
            s = "whole numbers"
        elif hi[i] <= 1:
            s = "zero to one"
        else:
            s = "non-negative numbers"
        shape.append(s)

    role = _col(cols, "role")
    has_concept = "concept" in cols.columns
    concept = _col(cols, "concept")
    measure = [r == "measure" or r is None for r in role]
    design = [
        measure[i] and equal[i] and ki == ki and ki >= 2 and n[i] / ki >= _DESIGN_MIN_EACH
        and shape[i] != "free text"
        for i, ki in enumerate(k)
    ]  # fmt: skip
    identifier = [measure[i] and shape[i] == "all different" for i in range(m)]
    role = ["design" if d else "identifier" if idf else r for r, d, idf in zip(role, design, identifier, strict=True)]  # fmt: skip
    if has_concept:
        concept = ["id" if idf and c is None else c for c, idf in zip(concept, identifier, strict=True)]  # fmt: skip

    # Rating items by their place in the table: a run of neighbouring columns of a few
    # whole numbers with the same lowest (0 or 1) and highest value.
    src = _col(cols, "source_file")
    sheet = _col(cols, "sheet")
    key = [
        (src[i], sheet[i], lo[i], hi[i])
        if shape[i] == "few whole numbers" and lo[i] in (0, 1) and hi[i] - lo[i] <= 10
        and k[i] >= 3 and not design[i]
        else None
        for i in range(m)
    ]  # fmt: skip
    in_run = [False] * m
    for run in _item_runs(key, _SCALE_RUN_MIN):
        for j in run:
            in_run[j] = True

    level = _col(cols, "measurement_level")
    level = ["nominal" if idf else lv for lv, idf in zip(level, identifier, strict=True)]
    score_of = _col(cols, "score_of")
    labels_from = _col(cols, "labels_from")
    is_score = [s is not None and not idf for s, idf in zip(score_of, identifier, strict=True)]
    is_paired = [
        labels_from[i] is not None and not identifier[i] and not is_score[i]
        and (level[i] is None or level[i] not in ("ordinal", "interval", "ratio"))
        for i in range(m)
    ]  # fmt: skip
    level = ["continuous" if s else lv for lv, s in zip(level, is_score, strict=True)]
    level = ["nominal" if p else lv for lv, p in zip(level, is_paired, strict=True)]
    if has_concept:
        concept = ["scale_score" if s and c is None else c for c, s in zip(concept, is_score, strict=True)]  # fmt: skip
    by_run = [r and lv is None for r, lv in zip(in_run, level, strict=True)]
    level = ["ordinal" if b else lv for lv, b in zip(level, by_run, strict=True)]
    ordered = _col(cols, "ordered_text")
    is_ordered = [
        ordered[i] is not None and not identifier[i] and rep[i] == "text"
        and (level[i] is None or level[i] == "nominal")
        for i in range(m)
    ]  # fmt: skip
    level = ["ordinal" if o else lv for lv, o in zip(level, is_ordered, strict=True)]
    if has_concept:
        concept = ["likert" if b and c is None else c for c, b in zip(concept, by_run, strict=True)]  # fmt: skip
    level = ["unknown" if lv is None else lv for lv in level]
    # a column without values, or with one value, has no level to tell
    level = [
        "empty" if s == "empty" else "constant" if s == "constant" else lv
        for lv, s in zip(level, shape, strict=True)
    ]

    answer_set = _col(cols, "answer_set")

    def source(i: int) -> str:
        lv = level[i]
        if lv in ("unknown", "empty", "constant"):
            return "none"
        if is_score[i]:
            return "equals the mean or sum of items"
        if is_paired[i]:
            return "pairs one to one with a text column"
        if lv == "interval":
            return "stored as a date"
        if lv == "ratio":
            return "concept"
        if by_run[i]:
            return "neighbouring columns with the same range"
        if is_ordered[i]:
            return str(ordered[i])
        if lv == "ordinal":
            return "numbered items with the same range"
        if lv == "continuous":
            return "numbers with decimals or many values"
        if role[i] == "identifier":
            return "identifier"
        if concept[i] in ("gender", "race", "accuracy", "condition"):
            return "concept"
        if k[i] == 2:
            return "two values"
        if answer_set[i] is not None:
            return f"the same answers as {int(answer_set[i])} columns, order unknown"
        return "text"

    out = cols.copy()
    out["shape"] = pd.Series(shape, dtype="string", index=out.index)
    out["role"] = pd.Series(role, dtype="string", index=out.index)
    if has_concept:
        out["concept"] = pd.Series(concept, dtype="string", index=out.index)
    out["measurement_level"] = pd.Series(level, dtype="string", index=out.index)
    out["level_source"] = pd.Series([source(i) for i in range(m)], dtype="string", index=out.index)
    return out


_NEUTRAL_EXTRA = frozenset({"(blank)", "na", "nan", "null", "."})
_ANS_LEAD_RE = r"^\(?(-?\d+)\s*[).:=\p{Pd}]?\s+\D"
_ANS_TRAIL_RE = r"^\D.*[(\[]\s*(-?\d+)\s*[)\]]$"
_ANS_PLAIN_RE = r"^-?\d+([.,]\d+)?$"


def _answer_neutral(v: Sequence[str | None] | str) -> list[bool]:
    """Answers that are no point of a scale: neutral, blank, or written-out NA.

    Port of ``R/data-facets.R::.answer_neutral()``.
    """
    from metacheck.datacheck.columns import _ORDERED_NEUTRAL_RE

    vals = [v] if isinstance(v, str) else list(v)
    low = ["" if is_missing(s) else str(s).strip(" \t\r\n").lower() for s in vals]
    matched = grepl(_ORDERED_NEUTRAL_RE, low, perl=True)
    return [bool(m) or s in _NEUTRAL_EXTRA for m, s in zip(matched, low, strict=True)]


def _reorder_value_counts(vc: str | None, order: Sequence[str]) -> str | None:
    """The values of a ``value_counts`` JSON in a new order.

    Port of ``R/data-facets.R::.reorder_value_counts()``: keys in *order* come first
    (in *order*'s order), remaining keys follow in their previous order.
    """
    if vc is None or is_missing(vc):
        return vc
    try:
        freq = json_loads(str(vc))
    except Exception:
        return vc
    if not isinstance(freq, dict) or not freq:
        return vc
    order_keys = [k for k in dict.fromkeys(order) if k in freq]
    order_set = set(order_keys)
    rest = [k for k in freq if k not in order_set]
    reordered = {k: freq[k] for k in (*order_keys, *rest)}
    try:
        return json.dumps(reordered, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return vc


def _answer_numbers(keys: Sequence[str | None]) -> list[float] | None:
    """The number each answer carries (``"1 = Never"``, ``"Always (4)"``), or ``None``.

    Port of ``R/data-facets.R::.answer_numbers()``: returns one number per answer
    (``math.inf`` for neutral answers), or ``None`` when fewer than 3 non-neutral
    answers remain, any non-neutral answer has no number, or two share a number.
    """
    v = ["" if is_missing(s) else str(s).strip(" \t\r\n") for s in keys]
    neutral = _answer_neutral(v)
    nums: list[float | None] = []
    for s in v:
        m: str | None = None
        if grepl(_ANS_PLAIN_RE, s):
            m = s.replace(",", ".", 1)
        else:
            lead = regexec(_ANS_LEAD_RE, s, perl=True)
            if len(lead) == 2:
                m = lead[1]
            else:
                trail = regexec(_ANS_TRAIL_RE, s, perl=True)
                if len(trail) == 2:
                    m = trail[1]
        val = as_float(m)
        nums.append(None if val is None or math.isnan(val) else val)
    got = [num for num, neu in zip(nums, neutral, strict=True) if not neu]
    if len(got) < 3 or any(g is None for g in got) or len(set(got)) != len(got):
        return None
    return [math.inf if neu else float(num) for num, neu in zip(nums, neutral, strict=True)]  # type: ignore[arg-type]


def _col_answer_order(cols: pd.DataFrame) -> pd.DataFrame:
    """The order of the answers of text columns, from the evidence of the table.

    Port of ``R/data-facets.R::.col_answer_order()``: orders ``value_counts`` from
    paired numeric codes, numbers in the answers, known ordered words, and item
    batteries (at least 3 columns of one table with the same 3-10 answers), and
    adds ``answer_set`` and ``answer_order``.
    """
    if not isinstance(cols, pd.DataFrame) or len(cols) == 0:
        return cols
    m = len(cols)
    vc = _col(cols, "value_counts")
    ordered = _col(cols, "ordered_text")
    rep = _col(cols, "representation")
    is_text = [r == "text" for r in rep]
    src = _col(cols, "source_file")
    sheet = _col(cols, "sheet")
    table = [
        f"{'' if s is None else s}|{'' if sh is None else sh}"
        for s, sh in zip(src, sheet, strict=True)
    ]
    answer_set: list[int | None] = [None] * m
    how: list[str | None] = [None] * m

    keys: list[list[str]] = []
    for i in range(m):
        if not is_text[i] or vc[i] is None:
            keys.append([])
            continue
        try:
            parsed = json_loads(str(vc[i]))
            keys.append(list(parsed.keys()) if isinstance(parsed, dict) else [])
        except Exception:
            keys.append([])
    k = [sum(not neu for neu in _answer_neutral(ks)) if ks else 0 for ks in keys]
    order_of: list[list[str] | None] = [None] * m

    # 1. the codes of a number column that pairs with this column
    labels_from = _col(cols, "labels_from")
    paired = _col(cols, "paired_labels")
    name = _col(cols, "column_name")
    for a in range(m):
        if labels_from[a] is None or paired[a] is None:
            continue
        b = next(
            (
                idx
                for idx in range(m)
                if table[idx] == table[a] and name[idx] == labels_from[a] and is_text[idx]
            ),
            None,
        )
        if b is None or k[b] < 3:
            continue
        try:
            lab = json_loads(str(paired[a]))
        except (ValueError, TypeError):
            continue
        if not isinstance(lab, dict) or not lab:
            continue
        codes = [as_float(ck) for ck in lab]
        if any(c is None or math.isnan(c) for c in codes):
            continue
        items = list(lab.values())
        ord_idx = sorted(range(len(codes)), key=lambda idx: float(codes[idx]))  # type: ignore[arg-type]
        order_of[b] = [str(items[idx]) for idx in ord_idx]
        how[b] = f"the codes of column {name[a]}"

    # 2. numbers in the answers (not ranges of numbers, which have their order)
    for i in range(m):
        if k[i] >= 3 and how[i] is None and ordered[i] != "ranges of numbers":
            num = _answer_numbers(keys[i])
            if num is None:
                continue
            ord_idx = sorted(range(len(num)), key=lambda idx: num[idx])
            order_of[i] = [keys[i][idx] for idx in ord_idx]
            how[i] = "numbers in the answers"

    # the answer words .col_ordered_rank() placed are already in order
    for i in range(m):
        if ordered[i] is not None and how[i] is None and k[i] >= 3:
            order_of[i] = list(keys[i])
            how[i] = str(ordered[i])

    # 3. batteries: columns of one table with the same set of answers
    set_key: list[str | None] = []
    for i in range(m):
        if k[i] < 3 or k[i] > _ANSWER_SET_MAX_VALUES:
            set_key.append(None)
            continue
        low = [s.strip(" \t\r\n").lower() for s in keys[i]]
        non_neu = [s for s, neu in zip(low, _answer_neutral(low), strict=True) if not neu]
        set_key.append("\r".join([table[i], *sorted(non_neu)]))

    seen_sets: set[str] = set()
    for s in set_key:
        if s is None or s in seen_sets:
            continue
        seen_sets.add(s)
        members = [i for i, sk in enumerate(set_key) if sk == s]
        if len(members) < _ANSWER_SET_MIN_COLS:
            continue
        for idx in members:
            answer_set[idx] = len(members)
        known = [idx for idx in members if how[idx] is not None]
        if known:
            ref_list = [a.strip(" \t\r\n").lower() for a in (order_of[known[0]] or [])]
            pos = {a: idx for idx, a in enumerate(ref_list)}
            for idx in members:
                if idx in known:
                    continue
                order_of[idx] = sorted(
                    keys[idx], key=lambda a: pos.get(a.strip(" \t\r\n").lower(), len(ref_list))
                )
                how[idx] = how[known[0]]
        else:
            # no order known: one order for all the columns of the battery, by how
            # often each answer occurs in all of them, so they can be compared
            total: dict[str, float] = {}
            for idx in members:
                try:
                    f = json_loads(str(vc[idx]))
                except Exception:
                    f = {}
                if isinstance(f, dict):
                    for a, cnt in f.items():
                        key = str(a).strip(" \t\r\n").lower()
                        total[key] = total.get(key, 0.0) + float(cnt)
            ref = sorted(total.keys(), key=lambda a: -total[a])
            pos = {a: idx for idx, a in enumerate(ref)}
            for idx in members:
                ord_keys = sorted(
                    keys[idx], key=lambda a: pos.get(a.strip(" \t\r\n").lower(), len(ref))
                )
                vc[idx] = _reorder_value_counts(vc[idx], ord_keys)
        # a numbered or coded battery is a rating scale
        for idx in members:
            h_val = how[idx]
            if h_val is not None and (
                h_val == "numbers in the answers" or h_val.startswith("the codes of column")
            ):
                ordered[idx] = f"{h_val}, the same answers as {len(members)} columns"

    for i in range(m):
        ord_i = order_of[i]
        if how[i] is not None and ord_i is not None:
            vc[i] = _reorder_value_counts(vc[i], ord_i)

    out = cols.copy()
    out["value_counts"] = pd.Series(vc, dtype="string", index=out.index)
    out["ordered_text"] = pd.Series(ordered, dtype="string", index=out.index)
    out["answer_set"] = pd.Series(answer_set, dtype="Int64", index=out.index)
    out["answer_order"] = pd.Series(how, dtype="string", index=out.index)
    return out


def _plain(x: pd.Series) -> bool:
    from metacheck.datacheck.columns import _plain_number

    return _plain_number(x)


def _codes(x: pd.Series) -> np.ndarray:
    """``match(x, unique(x))``: each value's place among the distinct values (NA is a value)."""
    codes, _ = pd.factorize(x, use_na_sentinel=False)
    return codes.astype("int64") + 1


def _join(g: np.ndarray, v: np.ndarray) -> np.ndarray:
    key: np.ndarray = g * (int(v.max()) + 1) + v
    codes, _ = pd.factorize(key)
    return codes.astype("int64") + 1


def _number_text(v: Any) -> str:
    return as_text(pd.Series([v]))[0] or "NA"


def _unclass_haven_labelled(df: pd.DataFrame) -> pd.DataFrame:
    """Return *df* (shallow copy if needed) with ``haven_labelled`` classes stripped.

    Numbers with value labels (SPSS and Stata files read by haven) are the numbers they
    store: stripping the class lets ``_plain_number()`` recognise them in relations.
    """
    from metacheck.datacheck._colattrs import ColAttrs, col_attrs_at

    col_attrs = df.attrs.get("col_attrs")
    if not isinstance(col_attrs, Mapping):
        return df
    per: list[dict[str, Any]] = []
    changed = False
    for j in range(df.shape[1]):
        a = dict(col_attrs_at(df, j))
        cls = a.get("class")
        cls_list = (
            [cls] if isinstance(cls, str) else list(cls) if isinstance(cls, list | tuple) else []
        )
        if "haven_labelled" in cls_list:
            a.pop("class", None)
            changed = True
        per.append(a)
    if not changed:
        return df
    out = df.copy(deep=False)
    out.attrs = dict(df.attrs)
    out.attrs["col_attrs"] = ColAttrs(list(df.columns), per)
    return out


def _copy_how(x: Any, y: Any) -> str:
    """How column *y* recodes column *x* (port of ``R/data-facets.R::.copy_how()``)."""
    sx = column(x)
    sy = column(y)
    both = (sx.notna() & sy.notna()).to_numpy()
    sx = sx.iloc[np.flatnonzero(both)]
    sy = sy.iloc[np.flatnonzero(both)]
    x_num = kind(sx) == NUMERIC
    y_num = kind(sy) == NUMERIC

    def fmt_num(v: float) -> str:
        val = 0.0 if v == 0.0 else float(v)
        return format_num(signif(val, 6))

    def fmt_val(v: Any, is_num: bool) -> str:
        if is_num:
            return fmt_num(float(v))
        return ("" if v is None else str(v))[:_VALUE_COUNTS_NCHAR]

    if not x_num or not y_num:
        xv = sx.to_numpy(dtype="float64").tolist() if x_num else [s or "" for s in as_text(sx)]
        yv = sy.to_numpy(dtype="float64").tolist() if y_num else [s or "" for s in as_text(sy)]
        pairs: dict[Any, Any] = {}
        for a, b in zip(xv, yv, strict=True):
            pairs.setdefault(a, b)
        ux = sorted(pairs.keys()) if x_num else sorted(pairs.keys(), key=r_sort_key)
        shown = ux[:_VALUE_COUNTS_MAX]
        prefix = "labels: " if x_num else "recoded: "
        body = ", ".join(f"{fmt_val(a, x_num)} = {fmt_val(pairs[a], y_num)}" for a in shown)
        return f"{prefix}{body}{', ...' if len(ux) > len(shown) else ''}"

    xa = sx.to_numpy(dtype="float64")
    ya = sy.to_numpy(dtype="float64")
    s_vals = np.unique(np.array([r_round(v, 8) for v in (xa + ya).tolist()], dtype="float64"))
    if s_vals.size == 1:
        return f"reversed: {fmt_num(float(s_vals[0]))} - x"
    d_vals = np.unique(np.array([r_round(v, 8) for v in (ya - xa).tolist()], dtype="float64"))
    if d_vals.size == 1:
        d0 = float(d_vals[0])
        if d0 == 0.0:
            return "identical"
        return f"shifted: x {'-' if d0 < 0 else '+'} {fmt_num(abs(d0))}"
    pairs_n: dict[float, float] = {}
    for a, b in zip(xa.tolist(), ya.tolist(), strict=True):
        pairs_n.setdefault(a, b)
    ux_n = sorted(pairs_n.keys())
    uy_n = [pairs_n[a] for a in ux_n]
    b_slope = (uy_n[-1] - uy_n[0]) / (ux_n[-1] - ux_n[0])
    a_int = uy_n[0] - b_slope * ux_n[0]
    if all(abs(a_int + b_slope * u - v) < 1e-8 for u, v in zip(ux_n, uy_n, strict=True)):
        return f"linear: {fmt_num(a_int)} {'-' if b_slope < 0 else '+'} {fmt_num(abs(b_slope))} x"
    shown_n = ux_n[:_VALUE_COUNTS_MAX]
    body_n = ", ".join(f"{fmt_num(u)} = {fmt_num(pairs_n[u])}" for u in shown_n)
    return f"recoded: {body_n}{', ...' if len(ux_n) > len(shown_n) else ''}"


def _recoded_copies(
    df: pd.DataFrame, ok: Sequence[bool], k: Sequence[Any], n_row: int
) -> pd.DataFrame:
    """Columns that are one-to-one recoded copies of another column.

    Port of ``R/data-facets.R::.recoded_copies()``: returns a DataFrame with
    ``copy_of`` and ``copy_how`` (``None`` for non-copies).
    """
    p = df.shape[1]
    copy_of: list[str | None] = [None] * p
    copy_how: list[str | None] = [None] * p

    def _frame() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "copy_of": pd.Series(copy_of, dtype="string"),
                "copy_how": pd.Series(copy_how, dtype="string"),
            }
        )

    n_present = [int(df.iloc[:, j].notna().sum()) for j in range(p)]
    cc = [
        j
        for j in range(p)
        if bool(ok[j])
        and not is_missing(k[j])
        and float(k[j]) >= _PAIR_MIN_VALUES
        and n_present[j] >= _SHAPE_MIN_VALUES
        and float(k[j]) <= n_present[j] / 2
    ]
    if len(cc) < 2 or n_row < _SHAPE_MIN_VALUES:
        return _frame()

    groups: dict[bytes, list[int]] = {}
    for j in cc:
        key = _codes(df.iloc[:, j]).tobytes()
        groups.setdefault(key, []).append(j)

    nm = [str(c) for c in df.columns]
    norm = [re.sub(r"[^a-z0-9]", "", s.lower()) for s in nm]

    def tagged(y: str, x: str) -> bool:
        d = len(y) - len(x)
        if d < 1 or d > 10:
            return False
        for i in range(len(x) + 1):
            cut = y[i : i + d]
            if any("a" <= ch <= "z" for ch in cut) and y[:i] + y[i + d :] == x:
                return True
        return False

    for cols in groups.values():
        if len(cols) < 2:
            continue
        num = [kind(df.iloc[:, j]) == NUMERIC for j in cols]
        is_copy = [any(tagged(norm[a], norm[b]) for b in cols if b != a) for a in cols]
        if any(num):
            is_copy = [ic or not n for ic, n in zip(is_copy, num, strict=True)]
        orig = next((c for c, ic in zip(cols, is_copy, strict=True) if not ic), cols[0])
        for j in cols:
            if j == orig:
                continue
            copy_of[j] = nm[orig]
            copy_how[j] = _copy_how(df.iloc[:, orig], df.iloc[:, j])
    return _frame()


def _reversed_items(items: np.ndarray) -> list[bool]:
    """Which items of a block correlate negatively with the others.

    Port of ``R/data-facets.R::.reversed_items()``: sign of each item's loading on
    the first principal component of their correlation matrix, flipped so most items
    load positively.
    """
    arr = np.asarray(items, dtype="float64")
    if arr.ndim != 2:
        return []
    n_obs, ncol = arr.shape
    none = [False] * ncol
    if ncol < 3 or n_obs < 2:
        return none
    sds = np.std(arr, axis=0, ddof=1)
    if not np.all(np.isfinite(sds)) or np.any(sds == 0):
        return none
    corr = np.corrcoef(arr, rowvar=False)
    if np.isnan(corr).any():
        return none
    _, eigvecs = np.linalg.eigh(corr)
    v = eigvecs[:, -1]  # eigh returns eigenvalues ascending; last column is PC1
    if int((v > 0).sum()) < int((v < 0).sum()):
        v = -v
    return [bool(x < 0) for x in v.tolist()]


def _table_relations(
    df: pd.DataFrame,
    cls: Sequence[dict[str, Any]],
    stats: Sequence[dict[str, Any]],
    blocks: Sequence[Sequence[int]] = (),
) -> pd.DataFrame:
    """What the columns of one table say about each other.

    Port of ``R/data-facets.R::.table_relations()``: one row per column with
    ``labels_from`` and ``paired_labels``, ``score_of``, ``copy_of``, ``copy_how``,
    and, the same in every row, the unit of the table: ``table_kind``,
    ``unit_column``, ``rows_per_unit`` and ``unit_evidence``. *blocks* are the
    0-based item blocks of the table.
    """
    from metacheck.datacheck._checks_blocks import _scale_number_groups

    p = df.shape[1]
    labels_from: list[str | None] = [None] * p
    paired: list[str | None] = [None] * p
    score_of: list[str | None] = [None] * p
    copy_of: list[str | None] = [None] * p
    copy_how: list[str | None] = [None] * p
    kind_tbl = "unknown"
    unit_column: str | None = None
    rows_per_unit = math.nan
    unit_evidence: str | None = None

    def frame() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "labels_from": pd.Series(labels_from, dtype="string"),
                "paired_labels": pd.Series(paired, dtype="string"),
                "score_of": pd.Series(score_of, dtype="string"),
                "copy_of": pd.Series(copy_of, dtype="string"),
                "copy_how": pd.Series(copy_how, dtype="string"),
                "table_kind": pd.Series([kind_tbl] * p, dtype="string"),
                "unit_column": pd.Series([unit_column] * p, dtype="string"),
                "rows_per_unit": pd.Series([rows_per_unit] * p, dtype="float64"),
                "unit_evidence": pd.Series([unit_evidence] * p, dtype="string"),
                "table_columns": pd.Series([pd.NA] * p, dtype="Int64"),
            }
        )

    if not p:
        return frame()
    nm = [str(c) for c in df.columns]
    unnamed = grepl(_UNNAMED_COL_RE, [s.strip(" \t\r\n") for s in nm], perl=True)
    if sum(bool(u) for u in unnamed) / p >= _UNNAMED_TABLE_SHARE:
        kind_tbl = "no column names"
        return frame()
    n_row = len(df)
    if n_row < _SHAPE_MIN_VALUES:
        kind_tbl = "few rows"
        return frame()

    def cget(field: str) -> list[Any]:
        return [None if is_missing(c.get(field)) else c.get(field) for c in cls]

    role = cget("role")
    rep = cget("representation")
    free = [c.get("free_text") is True for c in cls]
    n = [_num(s.get("n")) for s in stats]
    k = [_num(s.get("n_unique")) for s in stats]
    all_diff = [s.get("all_different") is True for s in stats]
    whole = [s.get("whole") is True for s in stats]
    df = _unclass_haven_labelled(df)
    plain = [_plain(df.iloc[:, j]) for j in range(p)]

    # 1. a number column that pairs one to one with a text column
    num_c = [j for j in range(p) if plain[j] and whole[j] and _PAIR_MIN_VALUES <= k[j] <= _VALUE_COUNTS_MAX]  # fmt: skip
    txt_c = [
        j for j in range(p)
        if not plain[j] and rep[j] == "text" and not free[j]
        and _PAIR_MIN_VALUES <= k[j] <= _VALUE_COUNTS_MAX
    ]  # fmt: skip
    for a in num_c:
        xa = df.iloc[:, a]
        for b in (b for b in txt_c if k[b] == k[a]):
            yb = df.iloc[:, b]
            ok = (xa.notna() & yb.notna()).to_numpy()
            if ok.sum() < _SHAPE_MIN_VALUES:
                continue
            x = xa.to_numpy(dtype="float64", na_value=np.nan)[ok]
            y = [s or "" for s in as_text(yb[ok])]
            pairs: dict[float, str] = {}
            for xv, yv in zip(x.tolist(), y, strict=True):
                pairs.setdefault(xv, yv)
            uy = list(pairs.values())
            if (
                len(pairs) != k[a]
                or len(set(uy)) != len(uy)
                or any(pairs[xv] != yv for xv, yv in zip(x.tolist(), y, strict=True))
            ):
                continue
            labels_from[a] = nm[b]
            obj = {_number_text(xv): pairs[xv][:_VALUE_COUNTS_NCHAR] for xv in sorted(pairs)}
            paired[a] = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            break

    # 1b. a column that is a recoded copy of another column
    cp = _recoded_copies(
        df,
        [(plain[j] or rep[j] == "text") and role[j] != "identifier" for j in range(p)],
        k,
        n_row,
    )
    copy_of = [None if is_missing(v) else str(v) for v in cp["copy_of"].tolist()]
    copy_how = [None if is_missing(v) else str(v) for v in cp["copy_how"].tolist()]

    # 2. a column that is the mean or the sum of a block of items, as stored or after
    # reversing negatively-loading items
    cand = [j for j in range(p) if plain[j] and k[j] == k[j] and k[j] >= 3]
    num_cols = {j: df.iloc[:, j].to_numpy(dtype="float64", na_value=np.nan) for j in cand}

    def close_to(x: np.ndarray, t: np.ndarray) -> bool:
        ok = ~np.isnan(x)
        if ok.sum() < 10:
            return False
        return bool(np.mean(np.abs(x[ok] - t[ok]) <= _SCORE_TOLERANCE) >= _SCORE_MIN_SHARE)

    in_block = {j for blk in blocks for j in blk}
    pair_ok = [
        j
        for j in range(p)
        if plain[j]
        and k[j] == k[j]
        and 2 <= k[j] <= _VALUE_COUNTS_MAX
        and role[j] != "identifier"
        and j not in in_block
    ]
    pair_groups = [
        g for g in _scale_number_groups([nm[j] for j in pair_ok], min_cols=2) if len(g["cols"]) == 2
    ][:_SCORE_MAX_PAIRS]
    pairs_idx = [[nm.index(c) for c in g["cols"]] for g in pair_groups]

    for blk in [*blocks, *pairs_idx]:
        if not cand or not all(plain[j] for j in blk):
            continue
        items = np.column_stack(
            [df.iloc[:, j].to_numpy(dtype="float64", na_value=np.nan) for j in blk]
        )
        rows = np.flatnonzero(~np.isnan(items).any(axis=1))
        if len(rows) < 20:
            continue
        head = rows[:50]
        sub = items[rows]
        span = f"{nm[blk[0]]}{' and ' if len(blk) == 2 else ' to '}{nm[blk[-1]]}"
        versions: list[tuple[np.ndarray, str]] = [(sub, "")]
        rev = _reversed_items(sub)
        if any(rev):
            flipped = sub.copy()
            lim_sum = float(flipped.min() + flipped.max())
            for col_i, is_rev in enumerate(rev):
                if is_rev:
                    flipped[:, col_i] = lim_sum - flipped[:, col_i]
            rev_names = ", ".join(nm[blk[col_i]] for col_i, is_rev in enumerate(rev) if is_rev)
            versions.append((flipped, f", {sum(rev)} reversed ({rev_names})"))
        for mat, note in versions:
            for how in ("mean", "sum"):
                target = mat.mean(axis=1) if how == "mean" else mat.sum(axis=1)
                for j in (j for j in cand if j not in blk):
                    if score_of[j] is not None or not close_to(
                        num_cols[j][head], target[: len(head)]
                    ):
                        continue
                    x = num_cols[j][rows]
                    if (~np.isnan(x)).sum() < 20 or not close_to(x, target):
                        continue
                    xs = x[~np.isnan(x)]
                    if not (len(xs) > 1 and float(np.std(xs, ddof=1)) > 0):
                        continue
                    score_of[j] = f"{how} of {len(blk)} items{note}: {span}"

    # 3. the unit of the table
    named = [
        role[j] == "identifier" and k[j] == k[j] and k[j] >= 2 and n[j] == n[j] and n[j] > 0
        and labels_from[j] is None
        for j in range(p)
    ]  # fmt: skip
    repeats = [j for j in range(p) if named[j] and k[j] >= 3 and k[j] < _UNIT_DISTINCT_SHARE * n[j]]
    differs = [j for j in range(p) if all_diff[j] and not free[j] and not plain[j] and rep[j] == "text"]  # fmt: skip
    codes = [j for j in differs if role[j] != "timestamp" and n[j] >= n_row / 2]
    codes = [
        j for j in codes
        if not any(s is not None and grepl("[[:space:]]", s) for s in as_text(df.iloc[:, j]))
    ]  # fmt: skip
    if (
        repeats
        and not codes
        and not any(named[j] and k[j] >= _UNIT_DISTINCT_SHARE * n[j] and n[j] >= n_row / 2 for j in range(p))
    ):  # fmt: skip
        ordr = sorted(repeats, key=lambda j: -k[j])
        u = [ordr[0]]
        g = _codes(df.iloc[:, u[0]])
        n_g = len(np.unique(g))
        while len(u) < 3 and n_g < _UNIT_DISTINCT_SHARE * n_row:
            rest = [j for j in ordr if j not in u]
            if not rest:
                break
            told = [len(np.unique(_join(g, _codes(df.iloc[:, j])))) for j in rest]
            if max(told) < 1.05 * n_g:
                break
            best = rest[told.index(max(told))]
            g = _join(g, _codes(df.iloc[:, best]))
            n_g = max(told)
            u.append(best)
        u.sort()
        unit_column = " + ".join(nm[j] for j in u)
        if len(u) == 1:
            kind_tbl = "several rows per unit"
            rows_per_unit = float(r_round(n[u[0]] / k[u[0]], 1))
            unit_evidence = "identifier by its name"
        else:
            kind_tbl = (
                "one row per combination of units"
                if n_g >= _UNIT_DISTINCT_SHARE * n_row
                else "several rows per unit"
            )
            rows_per_unit = float(r_round(n_row / n_g, 1))
            unit_evidence = (
                "identifiers by their names; together they tell "
                f"{math.floor(100 * n_g / n_row):d}% of the rows apart"
            )
        return frame()
    by_name = [j for j in range(p) if named[j] and k[j] >= _UNIT_DISTINCT_SHARE * n[j]]
    by_name.sort(key=lambda j: n[j] < n_row / 2)
    order = [j for j in by_name if n[j] >= n_row / 2] + (codes if repeats else differs) + by_name
    if order:
        u0 = order[0]
        kind_tbl = "one row per unit"
        unit_column = nm[u0]
        rows_per_unit = 1.0
        unit_evidence = "identifier by its name" if u0 in by_name else "every value differs"
    return frame()
