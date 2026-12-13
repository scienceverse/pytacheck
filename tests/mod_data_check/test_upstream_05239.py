"""Tests for upstream metacheck 7aa239f1 and #825 data_check / careless helpers.

Ports of:
- ``test-data-checks.R``: recoded copies & reversed-item scale scores in CSV and SPSS ``.sav``
- ``test-data-validate-helpers.R``: vectorised ``.longstring()``
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from metacheck.modules import _data_check as h

from .test_data_check import _write_csv, run_local


def test_data_check_finds_recoded_copies_and_reversed_scores(tmp_path: Path) -> None:
    rng = np.random.default_rng(11)
    n = 80
    trait = rng.normal(size=n)
    key = [1, -1, 1, -1, -1, 1, 1]  # items 2, 4 and 5 reversed
    items = np.column_stack(
        [np.clip(np.round(3 + s * trait + rng.normal(0, 0.7, n)), 1, 5) for s in key]
    ).astype(int)
    scored = items.copy()
    for j, s in enumerate(key):
        if s < 0:
            scored[:, j] = 6 - scored[:, j]

    data: dict[str, object] = {"id": [f"p{i:02d}" for i in range(1, n + 1)]}
    for j in range(7):
        data[f"bsc{j + 1}"] = items[:, j]
    data["bscr2"] = 6 - items[:, 1]
    data["bscr4"] = 6 - items[:, 3]
    data["bscr5"] = 6 - items[:, 4]
    data["bsc_mean"] = np.round(scored.mean(axis=1), 2)
    data["group"] = rng.integers(1, 4, size=n)
    data["session"] = rng.integers(1, 4, size=n)
    data["group_c"] = np.asarray(data["group"]) - 2
    labels = ["never", "rarely", "sometimes", "often", "always"]
    data["bsc1_text"] = [labels[v - 1] for v in items[:, 0]]
    dat = pd.DataFrame(data)

    d = tmp_path / "csv_repo"
    _write_csv(dat, d / "scales.csv")
    cols = run_local(d).table

    def get(v: str, what: str) -> object:
        val = cols.loc[cols["column_name"] == v, what].iloc[0]
        return None if pd.isna(val) else val

    assert get("bscr2", "copy_of") == "bsc2"
    assert get("bscr2", "copy_how") == "reversed: 6 - x"
    assert get("group_c", "copy_of") == "group"
    assert get("group_c", "copy_how") == "shifted: x - 2"
    assert get("bsc2", "copy_of") is None
    assert get("session", "copy_of") is None
    assert get("bsc1_text", "copy_of") == "bsc1"
    assert str(get("bsc1_text", "copy_how")).startswith("labels: 1 = never, 2 = rarely")
    assert (
        get("bsc_mean", "score_of")
        == "mean of 7 items, 3 reversed (bsc2, bsc4, bsc5): bsc1 to bsc7"
    )

    # Same in an SPSS .sav file with haven_labelled numeric items
    pyreadstat = pytest.importorskip("pyreadstat")
    d2 = tmp_path / "sav_repo"
    d2.mkdir()
    sav_cols = ["id", *[f"bsc{i}" for i in range(1, 8)], "bscr2", "bscr4", "bscr5", "bsc_mean"]
    sav = dat[sav_cols].copy()
    for c in sav_cols[1:-1]:
        sav[c] = sav[c].astype("float64")
    val_labels = {c: {1.0: "never", 5.0: "always"} for c in sav_cols[1:-1]}
    pyreadstat.write_sav(sav, str(d2 / "scales.sav"), variable_value_labels=val_labels)
    cols2 = run_local(d2).table
    assert cols2.loc[cols2["column_name"] == "bscr4", "copy_of"].iloc[0] == "bsc4"
    assert (
        cols2.loc[cols2["column_name"] == "bsc_mean", "score_of"].iloc[0]
        == "mean of 7 items, 3 reversed (bsc2, bsc4, bsc5): bsc1 to bsc7"
    )


def test_longstring_matches_row_wise_runs_with_missing_answers() -> None:
    rng = np.random.default_rng(3)
    choices = np.array([1.0, 2.0, 3.0, np.nan])
    probs = [0.4, 0.3, 0.2, 0.1]
    for k in (1, 2, 5, 25):
        mat = rng.choice(choices, size=(500, k), p=probs)
        df = pd.DataFrame(mat)
        rows = [[None if np.isnan(v) else float(v) for v in row] for row in mat.tolist()]
        expected = [int(v) for v in h._longstring(rows)]
        assert h.longstring(df) == expected

    df_small = pd.DataFrame(
        {"a": [1.0, np.nan, np.nan], "b": [1.0, np.nan, 2.0], "c": [1.0, 2.0, 2.0]}
    )
    assert h.longstring(df_small) == [3, 1, 2]
    assert (
        h.longstring(
            pd.DataFrame({"a": pd.Series([], dtype="float64"), "b": pd.Series([], dtype="float64")})
        )
        == []
    )
