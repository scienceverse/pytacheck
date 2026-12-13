"""Port of ``upstream/metacheck/tests/testthat/test-scale-reliability.R`` (plus scale datasets & rule weights)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from metacheck.datacheck.scale_items import scale_items, scale_meta, scale_scoring
from metacheck.datacheck.scale_reliability import (
    _reversed_items,
    _scale_reliability,
    _scale_versions,
)
from metacheck.datacheck.scale_rule_weights import _SCALE_RULE_WEIGHTS, _scale_rule_weights


def _items_with_reversed(n: int = 300, seed: int = 5) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    t = rng.standard_normal(n)
    lam = [0.8, 0.7, 0.6, 0.5, 0.4, 0.7]
    cols = {}
    for idx, l_val in enumerate(lam, start=1):
        noise = rng.normal(0.0, math.sqrt(1.0 - l_val * l_val), n)
        cols[f"i{idx}"] = np.rint(np.clip(3.0 + 1.2 * (l_val * t + noise), 1.0, 5.0))
    return pd.DataFrame(cols)


def test_scale_reliability_alpha_omega_and_item_rest_after_reversing() -> None:
    x = _items_with_reversed()
    stored = x.copy()
    stored["i3"] = 6.0 - stored["i3"]  # item 3 stored reversed
    stored_orig = stored.copy()

    r = _scale_reliability(stored)
    # Input DataFrame is not mutated.
    pd.testing.assert_frame_equal(stored, stored_orig)

    assert r["reversed"] == ["i3"]
    assert r["n_items"] == 6
    assert r["n_complete"] == 300
    assert "note" not in r

    # Cronbach's alpha from its definition on the correctly oriented items.
    mat = x.to_numpy(dtype=np.float64)
    k = 6
    alpha = (
        k
        / (k - 1)
        * (
            1.0
            - float(np.sum(np.var(mat, axis=0, ddof=1))) / float(np.var(mat.sum(axis=1), ddof=1))
        )
    )
    assert r["alpha"] == pytest.approx(alpha, rel=1e-12)

    corr = np.corrcoef(mat, rowvar=False)
    expected_mean_r = float(np.mean(corr[np.triu_indices(k, k=1)]))
    assert r["mean_r"] == pytest.approx(expected_mean_r, rel=1e-12)
    assert r["alpha_standardized"] == pytest.approx(
        k * expected_mean_r / (1.0 + (k - 1) * expected_mean_r), rel=1e-12
    )
    expected_rest_i1 = float(np.corrcoef(mat[:, 0], mat[:, 1:].sum(axis=1))[0, 1])
    assert r["item_rest_r"]["i1"] == pytest.approx(expected_rest_i1, rel=1e-12)

    # Item stored reversed lowers alpha_as_stored.
    assert r["alpha_as_stored"] < r["alpha"] - 0.2
    assert 0.7 < r["omega_total"] < 0.8


def test_scale_reliability_omega_recovers_exact_one_factor_model() -> None:
    # Exact population correlation matrix R = lam lam^T + diag(1 - lam^2)
    # should yield exact omega = (sum(lam))^2 / ((sum(lam))^2 + sum(1 - lam^2)).
    lam = np.array([0.85, 0.75, 0.65, 0.55, 0.45, 0.70])
    psi = 1.0 - lam * lam
    expected_omega = float(np.sum(lam) ** 2 / (np.sum(lam) ** 2 + np.sum(psi)))

    # Construct sample data whose exact sample correlation matrix equals R_pop.
    r_pop = np.outer(lam, lam) + np.diag(psi)
    rng = np.random.default_rng(42)
    raw = rng.standard_normal((500, len(lam)))
    raw -= raw.mean(axis=0)
    # Whiten raw to exact identity correlation, then multiply by Cholesky(r_pop).
    cov = np.cov(raw, rowvar=False)
    eigvals, eigvecs = np.linalg.eigh(cov)
    white = raw @ eigvecs @ np.diag(1.0 / np.sqrt(eigvals)) @ eigvecs.T
    x_exact = white @ np.linalg.cholesky(r_pop).T
    df = pd.DataFrame(x_exact, columns=[f"x{i}" for i in range(1, 7)])

    r = _scale_reliability(df)
    assert r["omega_total"] == pytest.approx(expected_omega, abs=1e-6)


def test_scale_reliability_edge_cases() -> None:
    x = _items_with_reversed()

    few = _scale_reliability(x.iloc[:5])
    assert math.isnan(few["alpha"])
    assert "fewer than 10 rows" in few["note"]
    assert few["n_complete"] == 5

    with_flat = x.copy()
    with_flat["flat"] = 3
    r_flat = _scale_reliability(with_flat)
    assert r_flat["dropped"] == ["flat"]
    assert len(r_flat["item_rest_r"]) == 6

    two = _scale_reliability(x.iloc[:, :2])
    assert not math.isnan(two["alpha"])
    assert math.isnan(two["omega_total"])  # 1-factor model requires >= 3 items

    txt = x.iloc[:, :4].copy()
    txt["i1"] = txt["i1"].astype(str)
    assert _scale_reliability(txt)["alpha"] == pytest.approx(
        _scale_reliability(x.iloc[:, :4])["alpha"], rel=1e-12
    )

    # Categorical (factor) columns use their 1-based integer codes.
    cat = x.iloc[:, :4].copy()
    cat["i1"] = pd.Categorical(cat["i1"], categories=[1.0, 2.0, 3.0, 4.0, 5.0])
    assert _scale_reliability(cat)["alpha"] == pytest.approx(
        _scale_reliability(x.iloc[:, :4])["alpha"], rel=1e-12
    )

    # Fewer than two varying items.
    const = pd.DataFrame({"a": [1] * 20, "b": [2] * 20, "c": list(range(20))})
    r_const = _scale_reliability(const)
    assert r_const["dropped"] == ["a", "b"]
    assert r_const["note"] == "fewer than two items that vary"

    # Singular correlation matrix (collinear items) yields NA omega without raising.
    collinear = x.iloc[:, :3].copy()
    collinear["i4"] = collinear["i1"] * 2.0
    r_col = _scale_reliability(collinear)
    assert not math.isnan(r_col["alpha"])
    assert math.isnan(r_col["omega_total"])

    # More than 100 items skips omega.
    rng = np.random.default_rng(7)
    big = pd.DataFrame(rng.integers(1, 6, size=(30, 105)), columns=[f"v{i}" for i in range(105)])
    r_big = _scale_reliability(big)
    assert not math.isnan(r_big["alpha"])
    assert math.isnan(r_big["omega_total"])


def test_reversed_items_helper() -> None:
    x = _items_with_reversed()
    assert not _reversed_items(x).any()
    x_rev = x.copy()
    x_rev["i2"] = 6.0 - x_rev["i2"]
    assert _reversed_items(x_rev).tolist() == [False, True, False, False, False, False]
    assert _reversed_items(x.iloc[:, :2]).tolist() == [False, False]


def test_scale_versions_detects_parallel_versions() -> None:
    x = _items_with_reversed(n=60).iloc[:, :4]
    d1 = x.rename(columns={f"i{i}": f"dk{i}" for i in range(1, 5)})
    d2 = x.rename(columns={f"i{i}": f"mb{i}" for i in range(1, 5)})
    d = pd.concat([d1, d2], axis=1)
    d.iloc[30:60, 0:4] = np.nan
    d.iloc[0:30, 4:8] = np.nan

    assert _scale_versions(d) == [
        [f"dk{i}" for i in range(1, 5)],
        [f"mb{i}" for i in range(1, 5)],
    ]
    # Unequal version sizes, too few complete rows, or complete block -> None.
    assert _scale_versions(d.iloc[:, :7]) is None
    d_sparse = d.copy()
    d_sparse.iloc[0:25, 0] = np.nan
    assert _scale_versions(d_sparse) is None
    assert _scale_versions(x) is None


def test_scale_items_datasets_and_rule_weights() -> None:
    meta = scale_meta()
    items = scale_items()
    scoring = scale_scoring()
    assert len(meta) > 1000
    assert list(meta.columns) == [
        "code",
        "name",
        "acronym",
        "collection",
        "license",
        "citation",
        "url",
        "domain",
        "n_items",
        "n_reverse",
        "languages",
        "text_ok",
    ]
    assert len(items) > 50000
    assert list(items.columns) == [
        "code",
        "item_id",
        "text",
        "dimension",
        "type",
        "reverse",
        "position",
    ]
    assert len(scoring) > 2000
    assert list(scoring.columns) == [
        "code",
        "dimension",
        "method",
        "n_items",
        "n_reverse",
        "alpha",
        "description",
    ]
    # Fresh copies returned each call (mutating one does not mutate cache).
    orig_code = meta["code"].iat[0]
    meta.loc[0, "code"] = "MUTATED"
    assert scale_meta()["code"].iat[0] == orig_code

    # Rule weights sanity checks.
    assert _scale_rule_weights is _SCALE_RULE_WEIGHTS
    assert len(_scale_rule_weights) == 48
    assert _scale_rule_weights["(Intercept)"] == pytest.approx(-6.223709)
    assert _scale_rule_weights["same_range_prop"] is None
    assert _scale_rule_weights["file_rating_share:range_gap"] == pytest.approx(-0.758385)


def test_codebook_check_adds_reliability_to_osd_record(tmp_path: object) -> None:
    from pathlib import Path

    from metacheck._r.base import r_round
    from metacheck.papers.io import test_paper
    from metacheck.report.report import report_module_run
    from metacheck.utils import local_options

    d = Path(str(tmp_path))
    x = _items_with_reversed()
    x_named = x.rename(columns={f"i{i}": f"anx_{i}" for i in range(1, 7)})
    df = x_named.copy()
    df.insert(0, "id", [f"p{i:03d}" for i in range(1, len(x) + 1)])
    df.to_csv(d / "data.csv", index=False)

    with local_options({"metacheck.llm.use": False}):
        mo = report_module_run(
            test_paper(["x"]),
            ["data_check", "codebook_check"],
            args={
                "data_check": {"local_path": str(d), "local_only": True},
                "codebook_check": {"extract_scales": True},
            },
        )
    osds = [
        o
        for o in mo["codebook_check"].scales_osd
        if "anx_1" in [it["id"] for it in o["definition"]["items"]]
    ]
    assert len(osds) == 1
    rel = osds[0]["_metacheck"]["reliability"]
    assert rel["n_items"] == 6
    assert rel["alpha"] == pytest.approx(float(r_round(_scale_reliability(x)["alpha"], 3)))
    for k in ("alpha_standardized", "omega_total", "mean_r", "item_rest_r"):
        assert k in rel


def test_osd_add_reliability_per_file() -> None:
    from metacheck._r.base import r_round
    from metacheck.modules import _codebook as cbc

    x = _items_with_reversed()
    y = _items_with_reversed(n=200, seed=9)
    osd = [
        {
            "definition": {"items": [{"id": f"i{i}"} for i in range(1, 7)]},
            "_metacheck": {"source_files": ["a.csv", "b.sav"]},
        }
    ]
    out = cbc._osd_add_reliability(osd, {"a.csv": x, "b.sav": y})
    mc = out[0]["_metacheck"]
    assert mc["reliability"]["file"] == "a.csv"
    assert mc["reliability"]["alpha"] == pytest.approx(
        float(r_round(_scale_reliability(x)["alpha"], 3))
    )
    assert list(mc["reliability_by_file"]) == ["a.csv", "b.sav"]
    assert mc["reliability_by_file"]["b.sav"]["n_complete"] == 200
    assert mc["reliability_by_file"]["b.sav"]["alpha"] == pytest.approx(
        float(r_round(_scale_reliability(y)["alpha"], 3))
    )

    one = cbc._osd_add_reliability(osd, {"a.csv": x})
    assert "reliability_by_file" not in one[0]["_metacheck"]
    assert one[0]["_metacheck"]["reliability"]["n_complete"] == 300

    assert cbc._osd_add_reliability(osd, {"c.csv": x}) == osd


def test_scale_groups_filter_drops_non_scales_unless_named_outside() -> None:
    from metacheck.modules import _codebook as cbc

    rng = np.random.default_rng(3)
    x = _items_with_reversed(n=60)
    noise = pd.DataFrame({f"a{i}": rng.integers(1, 6, size=60) for i in range(1, 4)})
    sparse = x.iloc[:, :3].rename(columns={"i1": "s1", "i2": "s2", "i3": "s3"}).copy()
    sparse.iloc[0:60:2, 0] = np.nan
    sparse.iloc[1:60:2, 1] = np.nan
    sg = pd.DataFrame(
        {
            "source_file": pd.Series(["f"] * 4, dtype="string"),
            "prefix": pd.Series(["i", "a", "s", "a2"], dtype="string"),
            "scale": pd.Series([pd.NA, pd.NA, pd.NA, "Named Scale"], dtype="string"),
            "confidence": pd.Series([pd.NA, pd.NA, pd.NA, "high"], dtype="string"),
            "scale_source": pd.Series([pd.NA, pd.NA, pd.NA, "manuscript"], dtype="string"),
            "columns": pd.Series(
                [list(x.columns), list(noise.columns), list(sparse.columns), list(noise.columns)],
                dtype=object,
            ),
        }
    )
    combined = pd.concat([x, noise, sparse], axis=1)
    r = cbc._scale_groups_filter(sg, {"f": combined})
    assert r is not None
    assert r["prefix"].tolist() == ["i", "a2"]
    dr = r.attrs["dropped"]
    assert dr["prefix"].tolist() == ["a", "s"]
    assert "alpha" in dr["reason"].iat[0]
    assert "fewer than 10 rows" in dr["reason"].iat[1]


def test_scale_number_groups_middle_trailing_and_reversal_marks() -> None:
    from metacheck.modules import _codebook as cbc

    g = cbc._scale_number_groups(
        [
            "CES.D_1_index",
            "CES.D_2_index",
            "CES.D_3_index",
            "age",
            "q_24_SNSatti",
            "q_25_SNSatti",
            "q_26_SNSatti",
            "KH1correct",
            "KH2correct",
            "KH3correct",
            "SS_1.0",
            "SS_2.0",
            "SS_3.0",
            "x1",
            "x2",
        ]
    )
    assert [x["stem"] for x in g] == ["CES.D", "SNSatti", "KH", "SS"]
    assert g[3]["cols"] == ["SS_1.0", "SS_2.0", "SS_3.0"]

    g2 = cbc._scale_number_groups([f"rf{a}_{b}" for a in range(1, 4) for b in range(1, 4)])
    assert [x["cols"] for x in g2] == [[f"rf{a}_{b}" for b in range(1, 4)] for a in range(1, 4)]

    g3 = cbc._scale_number_groups(
        [
            "SDO1",
            "SDO2",
            "SDO3R",
            "SDO4R",
            "neuro_1",
            "neuro_2",
            "neuro_3_rev",
            "R_abl1",
            "abl2",
            "abl3",
            "abl4",
            "CES.D_1_index",
            "CES.D_2_index",
            "CES.D_3_indexR",
        ]
    )
    assert [x["stem"] for x in g3] == ["SDO", "neuro", "abl", "CES.D"]
    assert g3[0]["cols"] == ["SDO1", "SDO2", "SDO3R", "SDO4R"]
    assert g3[0]["marked"] == ["SDO3R", "SDO4R"]
    assert g3[2]["cols"] == ["R_abl1", "abl2", "abl3", "abl4"]

    # Marked copy of an existing item is not joined
    g4 = cbc._scale_number_groups(["anx1", "anx2", "anx3", "anx3r"])
    assert g4[0]["cols"] == ["anx1", "anx2", "anx3"]
    assert g4[0]["marked"] == []

    # Non-mark suffix stays separate
    g5 = cbc._scale_number_groups(
        [
            "item1",
            "item2",
            "item3",
            "item4_First Click",
            "item5_First Click",
            "item6_First Click",
        ]
    )
    assert [x["cols"] for x in g5] == [
        ["item1", "item2", "item3"],
        ["item4_First Click", "item5_First Click", "item6_First Click"],
    ]

    # join_marks=False leaves marked items separate
    g6 = cbc._scale_number_groups(
        ["SDO1", "SDO2", "SDO3", "SDO4R", "SDO5R", "SDO6R"], join_marks=False
    )
    assert len(g6) == 2


def test_scale_prefix_groups_keeps_marked_items_only_when_correlated() -> None:
    from metacheck.modules import _codebook as cbc

    rng = np.random.default_rng(3)
    n = 200
    f = rng.standard_normal(n)

    def item(s: np.ndarray) -> np.ndarray:
        return np.rint(np.clip(3.0 + s + rng.standard_normal(n), 1.0, 5.0))

    d = pd.DataFrame(
        {
            "SDO1": item(f),
            "SDO2": item(f),
            "SDO3": item(f),
            "SDO4R": 6.0 - item(f),
            "SDO5R": 6.0 - item(f),
            "SDO6R": 6.0 - item(f),
        }
    )
    g = cbc._scale_prefix_groups(d)
    assert len(g) == 1
    assert next(iter(g.values()))["columns"] == list(d.columns)

    f2 = rng.standard_normal(n)
    d2 = d.copy()
    for col in ("SDO4R", "SDO5R", "SDO6R"):
        d2[col] = item(f2)
    g2 = cbc._scale_prefix_groups(d2)
    assert [v["columns"] for v in g2.values()] == [
        ["SDO1", "SDO2", "SDO3"],
        ["SDO4R", "SDO5R", "SDO6R"],
    ]


def test_scale_split_by_correlation_requires_name_or_range_difference() -> None:
    from metacheck.modules import _codebook as cbc

    rng = np.random.default_rng(2)
    n = 200

    def mk(k: int, top: int) -> list[np.ndarray]:
        f = rng.standard_normal(n)
        return [
            np.rint(np.clip((top + 1) / 2.0 + f + rng.standard_normal(n), 1.0, float(top)))
            for _ in range(k)
        ]

    # Two scales, one name pattern, different answer ranges -> split
    d = pd.DataFrame(
        dict(zip([f"q{i}" for i in range(1, 13)], [*mk(6, 5), *mk(6, 7)], strict=True))
    )
    assert cbc._scale_split_by_correlation(list(d.columns), d) == [
        [f"q{i}" for i in range(1, 7)],
        [f"q{i}" for i in range(7, 13)],
    ]

    # Two scales, one name pattern, same answer range -> left whole
    d2 = pd.DataFrame(
        dict(zip([f"q{i}" for i in range(1, 13)], [*mk(6, 5), *mk(6, 5)], strict=True))
    )
    assert len(cbc._scale_split_by_correlation(list(d2.columns), d2)) == 1

    # Same with different name patterns -> split
    d2_named = d2.copy()
    d2_named.columns = [f"anx{i}" for i in range(1, 7)] + [f"dep{i}" for i in range(1, 7)]
    assert len(cbc._scale_split_by_correlation(list(d2_named.columns), d2_named)) == 2

    # One scale with two prefixes -> left whole
    d3 = pd.DataFrame(
        dict(
            zip(
                [f"anx{i}" for i in range(1, 7)] + [f"dep{i}" for i in range(1, 7)],
                mk(12, 5),
                strict=True,
            )
        )
    )
    assert len(cbc._scale_split_by_correlation(list(d3.columns), d3)) == 1
