"""Port of ``upstream/metacheck/tests/testthat/test-scale-candidates.R``."""

from __future__ import annotations

import math
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from metacheck.datacheck.scale_candidates import (
    _SCALE_CANDIDATE_SOURCES,
    _common_start,
    _formula_names,
    _jaccard,
    _name_template,
    _number_pos_sets,
    _omv_formulas,
    _scale_candidate_properties,
    _scale_candidate_sets,
    _scale_candidates_pool,
    _scale_candidates_select,
    _scale_file_features,
    _scale_groups_by_rule,
    _scale_rule_probability,
    _scale_rule_signals,
    _scale_unassigned_items,
    _waves_set,
)
from metacheck.module import module_run


def test_scale_candidate_sets_proposes_sets_by_names_answers_labels_and_scores() -> None:
    nm = [
        "id",
        "bfi_1",
        "bfi_2",
        "bfi_3",
        "rt",
        "aq1x",
        "aq2x",
        "aq3x",
        "sat_home",
        "sat_work",
        "lik1",
        "lik2",
        "time1",
        "lik3",
        "bfi_mean",
    ]
    columns = pd.DataFrame(
        {
            "column_name": nm,
            "role": ["identifier", *([None] * 14)],
            "min": [1, 1, 1, 1, 200, 0, 0, 0, 1, 1, 1, 1, 0, 1, 1],
            "max": [500, 5, 5, 5, 900, 1, 1, 1, 7, 7, 4, 4, 60, 4, 5],
            "score_of": [*([None] * 14), "mean of 3 items: bfi_1 to bfi_3"],
        }
    )
    labels = pd.DataFrame(
        {
            "column_name": nm,
            "label": [
                None,
                "How much do you agree: talkative",
                "How much do you agree: reserved",
                "How much do you agree: lazy",
                *([None] * 11),
            ],
            "value_labels": [None, *(["1=no; 5=yes"] * 3), *([None] * 11)],
            "question": [None] * 15,
        }
    )
    sets = _scale_candidate_sets(nm, columns, labels)

    def of(src: str) -> list[list[str]]:
        return [list(c) for c in sets.loc[sets["source"] == src, "columns"].tolist()]

    assert ["bfi_1", "bfi_2", "bfi_3"] in of("number_any")
    assert ["aq1x", "aq2x", "aq3x"] in of("number_any")
    assert ["bfi_1", "bfi_2", "bfi_3"] in of("same_range")
    assert of("value_labels") == [["bfi_1", "bfi_2", "bfi_3"]]
    assert of("label_start") == [["bfi_1", "bfi_2", "bfi_3"]]
    assert of("pair_name") == [["sat_home", "sat_work"]]
    assert of("range_gap") == [["lik1", "lik2", "lik3"]]
    assert of("score_col") == [["bfi_1", "bfi_2", "bfi_3"]]
    assert sets.loc[sets["source"] == "score_col", "info"].tolist() == ["bfi_mean"]
    assert not any("id" in c for c in sets["columns"].tolist())


def test_scale_candidate_sets_reads_groups_scripts_and_other_files(tmp_path: Path) -> None:
    script = tmp_path / "a.R"
    script.write_text('dat$pa <- rowMeans(dat[, c("pa1", "pa2", "pa3")])\n', encoding="utf-8")
    nm = ["pa1", "pa2", "pa3", "na1", "na2", "ex_a", "ex_b", "ex_c"]
    columns = pd.DataFrame({"column_name": nm, "role": None, "min": 1, "max": 5, "score_of": None})
    sets = _scale_candidate_sets(
        nm,
        columns,
        kept={"Positive": ["pa1", "pa2", "pa3"]},
        dropped={"too few complete rows": ["na1", "na2"]},
        other=[["EX_A", "EX_B", "EX_C"], ["pa1", "zz"]],
        code_files=[script],
    )

    def of(src: str) -> list[list[str]]:
        return [list(c) for c in sets.loc[sets["source"] == src, "columns"].tolist()]

    assert of("kept") == [["pa1", "pa2", "pa3"]]
    assert sets.loc[sets["source"] == "kept", "info"].tolist() == ["Positive"]
    assert of("dropped") == [["na1", "na2"]]
    assert of("script_score") == [["pa1", "pa2", "pa3"]]
    assert of("other_file") == [["ex_a", "ex_b", "ex_c"]]


def test_scale_candidate_sets_reads_jamovi_formulas(tmp_path: Path) -> None:
    omv = tmp_path / "data.omv"
    with zipfile.ZipFile(omv, "w") as zf:
        zf.writestr(
            "metadata.json",
            '{"dataSet": {"fields": [{"name": "NA_mean", "formula": "MEAN(na1, na2, `na 3`)"},'
            ' {"name": "x", "formula": ""}]}}',
        )
    nm = ["na1", "na2", "na 3", "x"]
    columns = pd.DataFrame({"column_name": nm, "role": None, "min": 1, "max": 5, "score_of": None})
    sets = _scale_candidate_sets(nm, columns, omv_files=[omv])
    assert [list(c) for c in sets.loc[sets["source"] == "omv_formula", "columns"].tolist()] == [
        ["na1", "na2", "na 3"]
    ]
    assert _omv_formulas(tmp_path / "missing.omv") == []


def test_scale_candidates_pool_pools_overlapping_sets_and_records_sources() -> None:
    sets = pd.DataFrame(
        {
            "source": pd.Series(["number_any", "kept", "same_range", "score_col"], dtype="string"),
            "info": pd.Series([pd.NA, "Mood", pd.NA, "m_mean"], dtype="string"),
            "columns": pd.Series(
                [
                    [f"m{i}" for i in range(1, 6)],
                    [f"m{i}" for i in range(1, 6)],
                    [f"m{i}" for i in range(1, 5)],
                    ["m1", "m2"],
                ],
                dtype=object,
            ),
        }
    )
    pc = _scale_candidates_pool(sets)
    assert len(pc) == 2
    assert pc["columns"].tolist() == [[f"m{i}" for i in range(1, 6)], ["m1", "m2"]]
    assert pc["kept"].tolist() == [True, False]
    assert pc["same_range"].tolist() == [True, False]
    assert pc["number_any"].tolist() == [True, False]
    assert pc["score_col"].tolist() == [False, True]
    assert pc["info_kept"].iat[0] == "Mood" and pd.isna(pc["info_kept"].iat[1])
    assert pd.isna(pc["info_score_col"].iat[0]) and pc["info_score_col"].iat[1] == "m_mean"
    assert all(src in pc.columns for src in _SCALE_CANDIDATE_SOURCES)


def test_name_helpers_of_candidate_step() -> None:
    assert _name_template(["bfi_12", "q3a", "age", "123"]) == ["bfi_#", "q#a", None, None]
    assert _number_pos_sets(["t1_q1", "t1_q2", "t2_q1", "t3_q1", "x"]) == [
        ["t1_q1", "t2_q1", "t3_q1"]
    ]
    assert _jaccard(["a", "b"], ["b", "c"]) == pytest.approx(1.0 / 3.0)
    assert _jaccard([], []) == 0.0
    assert _formula_names("MEAN(a, `b c`) + d.e") == ["b c", "MEAN", "a", "d.e"]


def test_scale_candidate_properties_describes_each_candidate() -> None:
    rng = np.random.default_rng(1)
    n = 60
    trait = rng.standard_normal(n)

    def item() -> np.ndarray:
        return np.clip(np.rint(3.0 + trait + rng.normal(0, 0.7, n)), 1.0, 5.0)

    df = pd.DataFrame(
        {
            "id": list(range(1, n + 1)),
            "m1": item(),
            "m2": item(),
            "m3": item(),
            "rt": np.rint(rng.uniform(300, 900, n)),
            "w1": item(),
            "w2": item(),
        }
    )
    df["m_mean"] = df[["m1", "m2", "m3"]].mean(axis=1)
    nm = list(df.columns)
    columns = pd.DataFrame(
        {
            "source_file": ["d.csv"] * len(nm),
            "column_name": nm,
            "role": ["identifier", *([None] * 7)],
            "min": [float(df[c].min()) for c in nm],
            "max": [float(df[c].max()) for c in nm],
            "concept": [None, "likert", "likert", "likert", None, "likert", "likert", None],
            "answer_set": [None, "1-5", "1-5", "1-5", None, "1-5", "1-5", None],
            "representation": ["numeric"] * len(nm),
            "whole": [True, True, True, True, True, True, True, False],
        }
    )
    cands = pd.DataFrame(
        {"columns": pd.Series([["m1", "m2", "m3"], ["w1", "w2"], ["m3", "rt", "w1"]], dtype=object)}
    )
    p = _scale_candidate_properties(
        cands,
        columns,
        df=df,
        code_text="dat$m <- rowmeans(dat[, c('m1', 'm2', 'm3')])",
    )
    assert p["contiguous"].tolist() == [True, True, True]
    assert p["one_template"].tolist() == [True, True, False]
    assert p["numbers_in_order"].tolist() == [True, True, False]
    assert p["share_likert"].tolist() == pytest.approx([1.0, 1.0, 2.0 / 3.0])
    assert p["share_in_code"].tolist() == pytest.approx([1.0, 0.0, 1.0 / 3.0])
    assert p["rating_like"].tolist() == [True, False, False]
    assert p["waves"].tolist() == [False, True, False]
    assert p["n_complete"].tolist() == [float(n), float(n), float(n)]
    assert p["alpha"].iat[0] > 0.7
    assert p["score_exact"].tolist() == [True, False, False]
    assert p["info_score_exact"].iat[0] == "m_mean (mean)"


def test_waves_set_and_scale_file_features() -> None:
    assert _waves_set(["IRQ_W1", "IRQ_W2", "IRQ_W3"]) is True
    assert _waves_set(["T1_mood", "T2_mood"]) is True
    assert _waves_set(["score_pre", "score_post"]) is True
    assert _waves_set(["bfi_1", "bfi_2", "bfi_3"]) is False
    assert _waves_set(["PANAS_T1_1", "PANAS_T1_2"]) is False
    assert _waves_set("single") is False

    columns = pd.DataFrame({"min": [1, 1, 18, 0], "max": [5, 5, 70, 1], "n_unique": [5, 5, 40, 2]})
    f = _scale_file_features(
        columns,
        paper_text="We used the Big Five Inventory. The scale had good alpha. Each subscale ...",
        files=["data/d.csv", "materials/Questionnaire.pdf"],
    )
    assert f == {"rating_share": 0.75, "paper_scales": True, "docs": True}
    f0 = _scale_file_features(columns)
    assert f0["paper_scales"] is False
    assert f0["docs"] is False


def test_scale_rule_signals_probability_and_select() -> None:
    data: dict[str, Any] = {
        "columns": pd.Series([["a1", "a2", "a3"], ["a3", "b1"], ["b1", "b2"]], dtype=object)
    }
    for k in _SCALE_CANDIDATE_SOURCES:
        data[k] = [False, False, False]
    data["kept"] = [True, False, False]
    data["number_any"] = [True, False, True]
    data["score_exact"] = [False, False, True]
    data["rating_like"] = [True, None, False]
    data["n_complete"] = [50.0, 50.0, math.nan]
    data["alpha"] = [0.8, 0.2, math.nan]
    data["alpha_as_stored"] = [0.8, 0.2, math.nan]
    data["mean_r_pairwise"] = [0.5, 0.1, math.nan]
    for k in (
        "contiguous",
        "one_template",
        "numbers_in_order",
        "same_range",
        "same_value_labels",
        "same_answer_set",
        "waves",
    ):
        data[k] = [False, False, False]
    data["share_likert"] = [1.0, 0.5, 0.0]
    data["share_labelled"] = [0.0, 0.0, 0.0]
    data["share_in_code"] = [math.nan, math.nan, math.nan]
    data["share_not_whole"] = [0.0, 0.0, 1.0]
    cands = pd.DataFrame(data)

    s = _scale_rule_signals(cands, {"rating_share": 0.5, "paper_scales": True, "docs": False})
    assert len(s) == 3
    assert all(pd.api.types.is_numeric_dtype(s[c].dtype) for c in s.columns)
    assert s["kept"].tolist() == [1.0, 0.0, 0.0]
    assert s["rating_like"].tolist() == [1.0, 0.0, 0.0]
    assert s["complete10"].tolist() == [1.0, 1.0, 0.0]
    assert s["alpha_6"].tolist() == [1.0, 0.0, 0.0]
    assert s["likert"].tolist() == [1.0, 0.0, 0.0]
    assert s["in_code"].tolist() == [0.0, 0.0, 0.0]
    assert s["three_plus"].tolist() == [1.0, 0.0, 0.0]
    assert s["not_whole"].tolist() == [0.0, 0.0, 1.0]
    assert s["paper_scales"].tolist() == [1.0, 1.0, 1.0]
    assert s["file_rating_share:number_any"].tolist() == [0.5, 0.0, 0.5]

    w = {"(Intercept)": -2.0, "kept": 3.0, "not_whole": -4.0, "docs": None}
    p = _scale_rule_probability(s, w)
    expected = [1.0 / (1.0 + math.exp(-lp)) for lp in (1.0, -2.0, -6.0)]
    assert p.tolist() == pytest.approx(expected)

    assert _scale_candidates_select(cands, [0.9, 0.8, 0.7], threshold=0.3) == [True, False, True]
    assert _scale_candidates_select(cands, [0.9, 0.2, 0.1]) == [True, False, False]
    assert _scale_candidates_select(cands, [math.nan, 0.4, 0.1]) == [False, True, False]


def test_scale_groups_by_rule_keeps_likely_sets_with_group_names(tmp_path: Path) -> None:
    rng = np.random.default_rng(3)
    n = 40
    f1 = rng.standard_normal(n)
    f2 = rng.standard_normal(n)

    def lik(f: np.ndarray) -> np.ndarray:
        return np.clip(np.rint(3.0 + f + rng.normal(0, 0.6, n)), 1.0, 5.0).astype(int)

    df = pd.DataFrame(
        {
            "id": list(range(1, n + 1)),
            "a1": lik(f1),
            "a2": lik(f1),
            "a3": lik(f1),
            "a4": lik(f1),
            "b1": lik(f2),
            "b2": lik(f2),
            "b3": lik(f2),
            "rt1": np.round(rng.uniform(300, 900, n), 2),
            "rt2": np.round(rng.uniform(300, 900, n), 2),
        }
    )
    df.to_csv(tmp_path / "x.csv", index=False)
    (tmp_path / "s.R").write_text('df$b <- rowMeans(df[, c("b1", "b2", "b3")])\n', encoding="utf-8")
    m = module_run(None, "data_check", local_path=str(tmp_path), local_only=True)

    groups = pd.DataFrame(
        {
            "source_file": pd.Series(["x.csv", "x.csv"], dtype="string"),
            "prefix": pd.Series(["a", "rt"], dtype="string"),
            "scale": pd.Series(["Alpha scale", pd.NA], dtype="string"),
            "confidence": pd.Series(["high", pd.NA], dtype="string"),
            "scale_source": pd.Series(["manuscript", pd.NA], dtype="string"),
            "n_columns": pd.Series([4, 2], dtype="Int64"),
            "max_item": pd.Series([pd.NA, pd.NA], dtype="Int64"),
            "totals_only": pd.Series([False, False], dtype="boolean"),
            "columns": pd.Series([["a1", "a2", "a3", "a4"], ["rt1", "rt2"]], dtype=object),
            "note": pd.Series(["n1", "n2"], dtype="string"),
        }
    )
    kept = groups.copy()
    kept.attrs["dropped"] = pd.DataFrame(
        {
            "source_file": pd.Series([], dtype="string"),
            "prefix": pd.Series([], dtype="string"),
            "scale": pd.Series([], dtype="string"),
            "columns": pd.Series([], dtype=object),
            "n_complete": pd.Series([], dtype="Int64"),
            "alpha": pd.Series([], dtype="float64"),
            "reason": pd.Series([], dtype="string"),
        }
    )
    w = {"(Intercept)": -2.0, "kept": 3.0, "script_score": 3.0, "not_whole": -10.0}
    res = _scale_groups_by_rule(
        groups,
        kept,
        m.get("previews"),
        m.table,
        structure_df=m.get("structure"),
        weights=w,
    )
    cols = [list(c) for c in res["columns"].tolist()]
    assert ["a1", "a2", "a3", "a4"] in cols
    assert ["b1", "b2", "b3"] in cols
    assert ["rt1", "rt2"] not in cols

    a_idx = cols.index(["a1", "a2", "a3", "a4"])
    assert res["scale"].iat[a_idx] == "Alpha scale"
    assert res["scale_source"].iat[a_idx] == "manuscript"
    assert res["note"].iat[a_idx] == "n1"

    b_idx = cols.index(["b1", "b2", "b3"])
    assert pd.isna(res["scale"].iat[b_idx])
    assert res["prefix"].iat[b_idx] == "b"
    assert "script_score" in str(res["rule_sources"].iat[b_idx])
    assert all(p >= 0.3 for p in res["rule_p"].tolist())

    dr = res.attrs["dropped"]
    assert len(dr) == 1
    assert list(dr["columns"].iat[0]) == ["rt1", "rt2"]
    assert dr["reason"].iat[0] == "selection rule"

    # No groups and no tables
    none = _scale_groups_by_rule(None, None, {}, m.table, weights=w)
    assert len(none) == 0
    assert _common_start(["bfi_1", "bfi_2", "bfi_10"]) == "bfi"
    assert _common_start(["x", "y"]) == ""


def test_scale_unassigned_items_lists_rating_columns_in_no_scale() -> None:
    cdf = pd.DataFrame(
        {
            "source_file": ["x.csv"] * 9 + ["y.csv"] * 3,
            "column_name": ["id", *[f"q{i}" for i in range(1, 7)], "q6r", "mean_q", "a", "b", "c"],
            "concept": ["count", *(["likert"] * 11)],
            "role": ["identifier", *([None] * 11)],
            "copy_of": [*([None] * 7), "q6", *([None] * 4)],
            "score_of": [*([None] * 8), "mean of 6 items", *([None] * 3)],
        }
    )
    u = _scale_unassigned_items(None, cdf)
    assert u["source_file"].tolist() == ["x.csv"]
    assert list(u["columns"].iat[0]) == [f"q{i}" for i in range(1, 7)]

    sg = pd.DataFrame(
        {
            "source_file": pd.Series(["x.csv"], dtype="string"),
            "columns": pd.Series([["q1", "q2", "q3"]], dtype=object),
        }
    )
    assert len(_scale_unassigned_items(sg, cdf)) == 0
    assert _scale_unassigned_items(sg, cdf, min_cols=3)["source_file"].tolist() == [
        "x.csv",
        "y.csv",
    ]
    assert len(_scale_unassigned_items(None, None)) == 0

    lab = pd.DataFrame(
        {
            "source_file": ["x.csv", "x.csv"],
            "column_name": ["q1", "q2"],
            "label_method": ["paradata_rule", "paradata_rule"],
        }
    )
    u2 = _scale_unassigned_items(None, cdf, min_cols=3, labels_df=lab)
    assert list(u2["columns"].iat[0]) == ["q3", "q4", "q5", "q6"]
