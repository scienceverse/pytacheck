"""Cached pandas 3.0 ExtensionDtype singletons and empty DataFrame templates.

In pandas 3.0, passing the string literal ``"string"`` to ``pd.Series()`` or
``pd.array()`` constructs a fresh ``StringDtype()``, which calls
``pd.get_option("mode.string_storage")`` -> ``_select_options()`` -> ``re.search()``
against every registered pandas option (~50 regexes per call). Reusing one cached
``pd.StringDtype()`` instance eliminates tens of thousands of regex calls per paper
with identical dtypes and behaviour.
"""

from __future__ import annotations

import functools
from typing import Any

import numpy as np
import pandas as pd

__all__ = [
    "BOOL",
    "FLOAT64",
    "INT64",
    "STRING",
    "empty_frame",
]

STRING: pd.StringDtype = pd.StringDtype()
INT64: pd.Int64Dtype = pd.Int64Dtype()
BOOL: pd.BooleanDtype = pd.BooleanDtype()
FLOAT64: np.dtype[Any] = np.dtype("float64")

_BY_NAME: dict[Any, Any] = {
    "string": STRING,
    "Int64": INT64,
    "boolean": BOOL,
    "float64": FLOAT64,
}


def resolve_dtype(dtype: Any) -> Any:
    """Return the cached singleton dtype for common nullable pandas dtype names."""
    if isinstance(dtype, str):
        return _BY_NAME.get(dtype, dtype)
    return dtype


@functools.cache
def _empty_template(spec: tuple[tuple[str, Any], ...]) -> pd.DataFrame:
    return pd.DataFrame({name: pd.Series([], dtype=resolve_dtype(dt)) for name, dt in spec})


def empty_frame(spec: tuple[tuple[str, Any], ...]) -> pd.DataFrame:
    """Return a fresh shallow copy of a cached zero-row typed DataFrame.

    Under pandas 3.0 Copy-on-Write, ``copy(deep=False)`` is O(1) and safe to
    mutate without affecting the cached template.
    """
    return _empty_template(spec).copy(deep=False)
