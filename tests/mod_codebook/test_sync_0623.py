"""Scales in deposits with very many files, after metacheck 0.6.2.23 (port of
test-scale-candidates.R and test-scale-evidence.R)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from metacheck.datacheck import scale_candidates
from metacheck.datacheck.scale_candidates import _scale_groups_by_rule
from metacheck.datacheck.scale_evidence import (
    _code_score_statements,
    _code_statement_columns,
    _code_statements_for,
)
from metacheck.module import module_run


def test_only_statements_that_give_fewer_than_two_columns_are_left_out(tmp_path: Path) -> None:
    (tmp_path / "a.R").write_text(
        "\n".join(
            [
                'items <- c("rse1", "rse2")',
                "psych::alpha(dat[, items])",
                "dat$tot <- dat$a1 + dat$a2",
                "dat$One <- dat$a1 + dat$zz",
                'dat$b <- rowMeans(select(dat, starts_with("bsc")))',
                'dat$p <- rowMeans(dat[, paste0("pp", 1:3)])',
                "dat$same <- dat$Q1 + dat$q1",
            ]
        )
    )
    (tmp_path / "b.sps").write_text("COMPUTE hz = MEAN(h1 TO h3).\n")
    st = _code_score_statements([tmp_path / "a.R", tmp_path / "b.sps"])
    sets = st.attrs["sets"]
    taken = 0
    for nm in (
        ["RSE1", "rse2"],
        ["a1", "A2", "b"],
        ["a1", "tot"],
        ["bsc_x", "bsc_y"],
        ["pp1", "pp3"],
        ["Q1", "q1"],
        ["h1", "h2", "h3"],
        ["none", "of"],
        [],
    ):
        uses = {
            i for i in range(len(st)) if len(_code_statement_columns(st.iloc[i], nm, sets)) >= 2
        }
        assert uses <= set(_code_statements_for(st, nm))
        taken += len(uses)
    assert taken >= 6
    # a name that no statement has leaves those with a range or a stem
    assert 0 < len(_code_statements_for(st, ["none"])) < len(st)
    assert _code_statements_for(st.iloc[:0], ["a1"]) == []
    assert _code_statements_for(None, ["a1"]) == []


def test_the_properties_of_copies_of_a_table_are_worked_out_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = np.random.default_rng(3)
    f = rng.standard_normal(40)

    def answers() -> Any:
        return np.clip(np.rint(3 + f + rng.normal(0, 0.6, 40)), 1, 5).astype(int)

    frame = pd.DataFrame({"id": range(1, 41), **{k: answers() for k in ("b1", "b2", "b3")}})
    frame.to_csv(tmp_path / "x.csv", index=False)
    m = module_run(None, "data_check", local_path=str(tmp_path), local_only=True)
    # the same table under three names, and one with other values in one column
    files = ["x.csv", "copy.csv", "again.csv", "other.csv"]
    preview = m["previews"]["x.csv"]
    previews = {name: preview.copy() for name in files}
    previews["other.csv"]["b3"] = previews["other.csv"]["b3"].tolist()[::-1]
    table = pd.concat([m["table"].assign(source_file=name) for name in files], ignore_index=True)
    weights = {"(Intercept)": -2.0, "number_any": 4.0}

    asked: list[str] = []
    real = scale_candidates._scale_candidate_properties

    def properties(cands: Any, columns: Any, *args: Any) -> Any:
        asked.append(columns["source_file"].iloc[0])
        return real(cands, columns, *args)

    monkeypatch.setattr(scale_candidates, "_scale_candidate_properties", properties)
    res = _scale_groups_by_rule(None, None, previews, table, weights=weights)
    assert asked == ["x.csv", "other.csv"]
    assert res["source_file"].tolist() == files
    # each copy has the outcome it has on its own
    for name in files:
        one = _scale_groups_by_rule(None, None, {name: previews[name]}, table, weights=weights)
        both = res[res["source_file"] == name].reset_index(drop=True)
        both.attrs, one.attrs = {}, {}
        pd.testing.assert_frame_equal(both, one)
