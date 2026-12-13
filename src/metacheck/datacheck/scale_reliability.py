"""Scale reliability and parallel-version detection (port of ``R/scale-reliability.R``).

Used by ``codebook_check`` to compute Cronbach's alpha, standardised alpha,
McDonald's omega total, mean inter-item correlation, item-rest correlations,
reverse-keyed items, and to detect parallel versions of an item block answered
by disjoint subsets of respondents.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np
    import pandas as pd

__all__ = ["_reversed_items", "_scale_reliability", "_scale_versions"]


def _to_numeric_array(col: pd.Series[Any]) -> np.ndarray[Any, np.dtype[np.float64]]:
    """Coerce one column to float64 as ``.scale_reliability()`` does in R.

    Factors (``Categorical``) become their 1-based integer codes
    (``as.vector(unclass(x))``); numeric columns keep their values; logical
    columns become all ``NaN`` (``as.numeric(as.character(TRUE))`` is ``NA``);
    text and object columns are parsed with R's number grammar.
    """
    import numpy as np
    import pandas as pd

    from metacheck._values import as_float, is_missing

    dtype = col.dtype
    if isinstance(dtype, pd.CategoricalDtype):
        codes = np.asarray(col.cat.codes.to_numpy(dtype=np.float64), dtype=np.float64)
        out = np.where(codes < 0, np.nan, codes + 1.0)
        return np.asarray(out, dtype=np.float64)
    if pd.api.types.is_bool_dtype(dtype):
        return np.full(len(col), np.nan, dtype=np.float64)
    if pd.api.types.is_numeric_dtype(dtype):
        return np.asarray(col.to_numpy(dtype=np.float64, na_value=np.nan), dtype=np.float64)
    vals: list[float] = []
    for v in col:
        if is_missing(v) or isinstance(v, bool | np.bool_):
            vals.append(math.nan)
        else:
            f = as_float(v)
            vals.append(math.nan if f is None else f)
    return np.asarray(vals, dtype=np.float64)


def _reversed_items(
    items: np.ndarray[Any, Any] | pd.DataFrame,
) -> np.ndarray[Any, np.dtype[np.bool_]]:
    """Items correlating negatively with the rest of a block.

    Port of ``R/data-facets.R::.reversed_items()``: the sign of each item's
    loading on the first principal component of their correlation matrix,
    oriented so the majority load positively. Returns an all-``False`` boolean
    array when fewer than 3 items are present or any item has zero/non-finite
    standard deviation.
    """
    import numpy as np
    import pandas as pd

    if isinstance(items, pd.DataFrame):
        if items.shape[1] == 0:
            return np.zeros(0, dtype=bool)
        x = np.column_stack([_to_numeric_array(items.iloc[:, j]) for j in range(items.shape[1])])
    else:
        x = np.asarray(items, dtype=np.float64)
    if x.ndim != 2:
        raise ValueError("items must be two-dimensional")
    n, k = x.shape
    none = np.zeros(k, dtype=bool)
    if k < 3 or n < 2:
        return none
    with np.errstate(invalid="ignore"):
        sds = np.std(x, axis=0, ddof=1)
    if not np.all(np.isfinite(sds)) or np.any(sds == 0):
        return none
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.corrcoef(x, rowvar=False)
    if np.any(np.isnan(r)):
        return none
    r = 0.5 * (r + r.T)
    _, vecs = np.linalg.eigh(r)
    v = vecs[:, -1]
    if int(np.sum(v > 0)) < int(np.sum(v < 0)):
        v = -v
    return np.asarray(v < 0, dtype=bool)


def _omega_total_ml(r: np.ndarray[Any, np.dtype[np.float64]], lower: float = 0.005) -> float | None:
    """McDonald's omega total from a 1-factor ML model on correlation matrix *r*.

    Reproduces R's ``stats::factanal(covmat = R, factors = 1)`` (Joreskog 1967
    concentrated maximum-likelihood objective minimised over uniquenesses
    ``psi`` in ``[lower, 1]`` with L-BFGS-B and analytical gradient), returning
    ``(sum(loadings))^2 / ((sum(loadings))^2 + sum(uniquenesses))`` or ``None``
    when the model cannot be fitted (e.g. singular or non-positive-definite *r*).
    """
    import numpy as np
    from scipy.optimize import minimize

    p = r.shape[0]
    if p < 3 or not np.all(np.isfinite(r)):
        return None
    rmat = 0.5 * (r + r.T)
    try:
        eig_r = np.linalg.eigvalsh(rmat)
        if not np.all(np.isfinite(eig_r)) or float(eig_r[0]) <= 1e-12:
            return None
        r_inv = np.linalg.inv(rmat)
    except np.linalg.LinAlgError:
        return None

    diag_inv = np.diag(r_inv)
    if not np.all(np.isfinite(diag_inv)) or np.any(diag_inv <= 0):
        return None
    start = np.clip((1.0 - 0.5 / p) / diag_inv, lower, 1.0)

    def fn_and_gr(
        psi: np.ndarray[Any, np.dtype[np.float64]],
    ) -> tuple[float, np.ndarray[Any, np.dtype[np.float64]]]:
        inv_sqrt_psi = 1.0 / np.sqrt(psi)
        sstar = (rmat * inv_sqrt_psi[:, None]) * inv_sqrt_psi[None, :]
        sstar = 0.5 * (sstar + sstar.T)
        evals, evecs = np.linalg.eigh(sstar)
        if not np.all(np.isfinite(evals)) or float(evals[0]) <= 0.0:
            return 1e12, np.zeros_like(psi)
        if float(evals[-1]) > 1.0:
            rest = evals[:-1]
            val = float(np.sum(rest - np.log(rest) - 1.0))
            lam = np.sqrt(psi) * math.sqrt(float(evals[-1]) - 1.0) * evecs[:, -1]
        else:
            val = float(np.sum(evals - np.log(evals) - 1.0))
            lam = np.zeros(p, dtype=np.float64)
        gr = (psi + lam * lam - 1.0) / (psi * psi)
        return val, gr

    try:
        res = minimize(
            fn_and_gr,
            start,
            jac=True,
            method="L-BFGS-B",
            bounds=[(lower, 1.0)] * p,
            options={"ftol": 1e-12, "gtol": 1e-10, "maxiter": 1000},
        )
    except Exception:
        return None

    psi = np.asarray(res.x, dtype=np.float64)
    if not np.all(np.isfinite(psi)) or np.any(psi <= 0):
        return None
    inv_sqrt_psi = 1.0 / np.sqrt(psi)
    sstar = (rmat * inv_sqrt_psi[:, None]) * inv_sqrt_psi[None, :]
    sstar = 0.5 * (sstar + sstar.T)
    try:
        evals, evecs = np.linalg.eigh(sstar)
    except np.linalg.LinAlgError:
        return None
    top = max(float(evals[-1]) - 1.0, 0.0)
    lam = np.sqrt(psi) * math.sqrt(top) * evecs[:, -1]
    l_sum = float(np.sum(lam))
    denom = l_sum * l_sum + float(np.sum(psi))
    if denom <= 0.0 or not math.isfinite(denom):
        return None
    return (l_sum * l_sum) / denom


def _scale_reliability(
    items: pd.DataFrame | Mapping[str, Any], min_rows: int = 10
) -> dict[str, Any]:
    """Reliability of the items of one scale.

    Port of ``R/scale-reliability.R::.scale_reliability()``. Computed on
    complete rows after reversing items that load negatively on the first
    principal component of the correlation matrix (:func:`_reversed_items`).
    Returns a dict with ``n_items``, ``n_complete``, ``alpha``,
    ``alpha_standardized``, ``omega_total``, ``mean_r``, ``alpha_as_stored``,
    ``reversed``, ``item_rest_r``, ``dropped``, and (when nothing could be
    computed) ``note``.
    """
    import numpy as np
    import pandas as pd

    df = items if isinstance(items, pd.DataFrame) else pd.DataFrame(items)
    col_names = [str(c) for c in df.columns]
    n_items = len(col_names)
    out: dict[str, Any] = {
        "n_items": n_items,
        "n_complete": 0,
        "alpha": math.nan,
        "alpha_standardized": math.nan,
        "omega_total": math.nan,
        "mean_r": math.nan,
        "alpha_as_stored": math.nan,
        "reversed": [],
        "item_rest_r": None,
        "dropped": [],
    }
    if n_items == 0 or len(df) == 0:
        if min_rows > 0:
            out["note"] = f"fewer than {int(min_rows)} rows with a value for every item"
        else:
            out["note"] = "fewer than two items that vary"
        return out

    x = np.column_stack([_to_numeric_array(df.iloc[:, j]) for j in range(n_items)])
    complete_mask = ~np.isnan(x).any(axis=1)
    x = x[complete_mask]
    n_complete = int(x.shape[0])
    out["n_complete"] = n_complete
    if n_complete < min_rows:
        out["note"] = f"fewer than {int(min_rows)} rows with a value for every item"
        return out

    if n_complete < 2:
        varies = np.zeros(n_items, dtype=bool)
    else:
        with np.errstate(invalid="ignore"):
            col_vars = np.var(x, axis=0, ddof=1)
        varies = np.isfinite(col_vars) & (col_vars > 0)

    out["dropped"] = [col_names[j] for j in range(n_items) if not varies[j]]
    kept_names = [col_names[j] for j in range(n_items) if varies[j]]
    x = x[:, varies]
    k = x.shape[1]
    if k < 2:
        out["note"] = "fewer than two items that vary"
        return out

    def alpha_of(m: np.ndarray[Any, np.dtype[np.float64]]) -> float:
        with np.errstate(divide="ignore", invalid="ignore"):
            sum_var = float(np.sum(np.var(m, axis=0, ddof=1)))
            tot_var = float(np.var(np.sum(m, axis=1), ddof=1))
            return float(k / (k - 1) * (1.0 - sum_var / tot_var))

    out["alpha_as_stored"] = alpha_of(x)
    rev = _reversed_items(x)
    if bool(np.any(rev)):
        lo_hi = float(np.min(x)) + float(np.max(x))
        x = x.copy()
        x[:, rev] = lo_hi - x[:, rev]
        out["reversed"] = [kept_names[j] for j in range(k) if rev[j]]

    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.corrcoef(x, rowvar=False)
        out["alpha"] = alpha_of(x)
        iu = np.triu_indices(k, k=1)
        mean_r = float(np.mean(r[iu]))
        out["mean_r"] = mean_r
        out["alpha_standardized"] = float(k * mean_r / (1.0 + (k - 1) * mean_r))
        item_rest: dict[str, float] = {}
        for j in range(k):
            rest_sum = np.sum(np.delete(x, j, axis=1), axis=1)
            c = np.corrcoef(x[:, j], rest_sum)[0, 1]
            item_rest[kept_names[j]] = float(c)
        out["item_rest_r"] = item_rest

    if 3 <= k <= 100:
        omega = _omega_total_ml(r)
        if omega is not None:
            out["omega_total"] = omega
    return out


def _scale_versions(
    items: pd.DataFrame | Mapping[str, Any], min_rows: int = 10, max_items: int = 200
) -> list[list[str]] | None:
    """Parallel versions of a block of items answered by different respondents.

    Port of ``R/scale-reliability.R::.scale_versions()``. Two items belong to
    the same version when at least half of the respondents of the item with
    fewer respondents answered both. Returns a list of column-name lists (one per
    version) when this yields at least two equal-sized versions of at least two
    items each with at least *min_rows* complete rows; otherwise ``None``.
    """
    import numpy as np
    import pandas as pd

    df = items if isinstance(items, pd.DataFrame) else pd.DataFrame(items)
    k = df.shape[1]
    if k < 4 or k > max_items:
        return None
    col_names = [str(c) for c in df.columns]
    n = len(df)
    a_bool = np.zeros((n, k), dtype=bool)
    for j in range(k):
        col = df.iloc[:, j]
        # R treats list-columns as all NA
        if col.dtype == object and any(isinstance(v, list | dict) for v in col):
            continue
        a_bool[:, j] = ~pd.isna(col).to_numpy(dtype=bool)

    a_int = a_bool.astype(np.int64)
    n_resp = a_int.sum(axis=0)
    if bool(np.any(n_resp == 0)):
        return None

    both = a_int.T @ a_int
    link = both >= 0.5 * np.minimum.outer(n_resp, n_resp)

    grp = np.arange(k, dtype=np.int64)
    while True:
        new_grp = np.array([int(grp[link[i]].min()) for i in range(k)], dtype=np.int64)
        if np.array_equal(new_grp, grp):
            break
        grp = new_grp

    groups_idx: dict[int, list[int]] = {}
    for j, g in enumerate(grp.tolist()):
        groups_idx.setdefault(g, []).append(j)
    parts_idx = [groups_idx[g] for g in sorted(groups_idx)]
    if len(parts_idx) < 2 or len({len(p) for p in parts_idx}) != 1 or len(parts_idx[0]) < 2:
        return None

    for idxs in parts_idx:
        n_comp = int(np.sum(np.all(a_bool[:, idxs], axis=1)))
        if n_comp < min_rows:
            return None
    return [[col_names[j] for j in idxs] for idxs in parts_idx]
