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
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd

from metacheck._r import r_round
from metacheck._r.regex import grepl
from metacheck.datacheck._kinds import as_text

__all__ = ["_col_shape_level", "_item_runs", "_table_relations"]

#: R: .shape_min_values -- fewer values say little about a column's shape
_SHAPE_MIN_VALUES = 30
#: R: .design_min_each -- each value of a design column occurs this often
_DESIGN_MIN_EACH = 4
#: R: .scale_run_min -- neighbouring columns with one range that count as rating items
_SCALE_RUN_MIN = 4
#: R: .value_counts_max / .value_counts_nchar
_VALUE_COUNTS_MAX = 20
_VALUE_COUNTS_NCHAR = 40
#: R: .pair_min_values, .score_tolerance, .score_min_share, .unit_distinct_share
_PAIR_MIN_VALUES = 3
_SCORE_TOLERANCE = 0.006
_SCORE_MIN_SHARE = 0.95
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


def _na(v: Any) -> bool:
    return v is None or v is pd.NA or (isinstance(v, float) and math.isnan(v))


def _num(v: Any) -> float:
    return math.nan if _na(v) else float(v)


def _col(cols: pd.DataFrame, name: str) -> list[Any]:
    if name not in cols.columns:
        return [None] * len(cols)
    return [None if _na(v) else v for v in cols[name].tolist()]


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
        return "text"

    out = cols.copy()
    out["shape"] = pd.Series(shape, dtype="string", index=out.index)
    out["role"] = pd.Series(role, dtype="string", index=out.index)
    if has_concept:
        out["concept"] = pd.Series(concept, dtype="string", index=out.index)
    out["measurement_level"] = pd.Series(level, dtype="string", index=out.index)
    out["level_source"] = pd.Series([source(i) for i in range(m)], dtype="string", index=out.index)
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


def _table_relations(
    df: pd.DataFrame,
    cls: Sequence[dict[str, Any]],
    stats: Sequence[dict[str, Any]],
    blocks: Sequence[Sequence[int]] = (),
) -> pd.DataFrame:
    """What the columns of one table say about each other.

    Port of ``.table_relations()``: one row per column with ``labels_from`` and
    ``paired_labels`` (a column of a few whole numbers that pairs one to one with a
    text column holds codes of categories), ``score_of`` (a column equal to the mean
    or sum of a block of items in 95% of the rows), and, the same in every row, the
    unit of the table: ``table_kind``, ``unit_column``, ``rows_per_unit`` and
    ``unit_evidence``. *blocks* are the 0-based item blocks of the table.
    """
    p = df.shape[1]
    labels_from: list[str | None] = [None] * p
    paired: list[str | None] = [None] * p
    score_of: list[str | None] = [None] * p
    kind = "unknown"
    unit_column: str | None = None
    rows_per_unit = math.nan
    unit_evidence: str | None = None

    def frame() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "labels_from": pd.Series(labels_from, dtype="string"),
                "paired_labels": pd.Series(paired, dtype="string"),
                "score_of": pd.Series(score_of, dtype="string"),
                "table_kind": pd.Series([kind] * p, dtype="string"),
                "unit_column": pd.Series([unit_column] * p, dtype="string"),
                "rows_per_unit": pd.Series([rows_per_unit] * p, dtype="float64"),
                "unit_evidence": pd.Series([unit_evidence] * p, dtype="string"),
            }
        )

    if not p:
        return frame()
    nm = [str(c) for c in df.columns]
    unnamed = grepl(_UNNAMED_COL_RE, [s.strip(" \t\r\n") for s in nm], perl=True)
    if sum(bool(u) for u in unnamed) / p >= _UNNAMED_TABLE_SHARE:
        kind = "no column names"
        return frame()
    n_row = len(df)
    if n_row < _SHAPE_MIN_VALUES:
        kind = "few rows"
        return frame()

    def cget(field: str) -> list[Any]:
        return [None if _na(c.get(field)) else c.get(field) for c in cls]

    role = cget("role")
    rep = cget("representation")
    free = [c.get("free_text") is True for c in cls]
    n = [_num(s.get("n")) for s in stats]
    k = [_num(s.get("n_unique")) for s in stats]
    all_diff = [s.get("all_different") is True for s in stats]
    whole = [s.get("whole") is True for s in stats]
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

    # 2. a column that is the mean or the sum of a block of items
    cand = [j for j in range(p) if plain[j] and k[j] == k[j] and k[j] >= 3]
    num_cols = {j: df.iloc[:, j].to_numpy(dtype="float64", na_value=np.nan) for j in cand}

    def close_to(x: np.ndarray, t: np.ndarray) -> bool:
        ok = ~np.isnan(x)
        if ok.sum() < 10:
            return False
        return bool(np.mean(np.abs(x[ok] - t[ok]) <= _SCORE_TOLERANCE) >= _SCORE_MIN_SHARE)

    for blk in blocks:
        if not cand or not all(plain[j] for j in blk):
            continue
        items = np.column_stack(
            [df.iloc[:, j].to_numpy(dtype="float64", na_value=np.nan) for j in blk]
        )
        rows = np.flatnonzero(~np.isnan(items).any(axis=1))
        if len(rows) < 20:
            continue
        head = rows[:50]
        for how in ("mean", "sum"):
            sub = items[rows]
            target = sub.mean(axis=1) if how == "mean" else sub.sum(axis=1)
            for j in (j for j in cand if j not in blk):
                if score_of[j] is not None or not close_to(num_cols[j][head], target[: len(head)]):
                    continue
                x = num_cols[j][rows]
                if (~np.isnan(x)).sum() < 20 or not close_to(x, target):
                    continue
                xs = x[~np.isnan(x)]
                if not (len(xs) > 1 and float(np.std(xs, ddof=1)) > 0):
                    continue
                score_of[j] = f"{how} of {len(blk)} items: {nm[blk[0]]} to {nm[blk[-1]]}"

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
            kind = "several rows per unit"
            rows_per_unit = float(r_round(n[u[0]] / k[u[0]], 1))
            unit_evidence = "identifier by its name"
        else:
            kind = (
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
        kind = "one row per unit"
        unit_column = nm[u0]
        rows_per_unit = 1.0
        unit_evidence = "identifier by its name" if u0 in by_name else "every value differs"
    return frame()
