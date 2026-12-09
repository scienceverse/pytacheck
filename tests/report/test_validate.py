"""Port of tests/testthat/test-validate.R."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from metacheck.module import ModuleError
from metacheck.validate import AccuracyMeasures, accuracy, validate


def test_accuracy():
    exp = [True, False] * 50
    obs = [not v if i < 20 else v for i, v in enumerate(exp)]
    a = accuracy(exp, obs)
    assert isinstance(a, AccuracyMeasures)
    assert a.hits == 40
    assert a.misses == 10
    assert a.false_alarms == 10
    assert a.correct_rejections == 40
    assert a.accuracy == pytest.approx(0.8)
    assert a.sensitivity == pytest.approx(0.8)
    assert a.specificity == pytest.approx(0.8)
    assert round(a.d_prime, 2) == 1.68
    assert a.beta == pytest.approx(1)
    assert list(a) == [
        "hits",
        "misses",
        "false_alarms",
        "correct_rejections",
        "accuracy",
        "sensitivity",
        "specificity",
        "d_prime",
        "beta",
    ]


def test_accuracy_extremes():
    a = accuracy([True, True, False, False], [True, True, False, False])
    # the proportions of the counts; d_prime uses the adjusted rates, so it stays finite
    assert a.sensitivity == 1
    assert a.specificity == 1
    assert math.isfinite(a.d_prime)
    # no expected positives: the hit rate is NaN, and so is the sensitivity
    a = accuracy([False, False], [False, True])
    assert math.isnan(a.sensitivity) and a.d_prime is None
    # NA in the input propagates
    a = accuracy([True, None], [True, True])
    assert a.hits is None and a.accuracy is None


def test_accuracy_proportions():
    # test-validate.R (C-3): sensitivity and specificity are proportions of the counts
    a = accuracy([True, False, False, False, False], [True, True, False, False, False])
    assert (a.hits, a.misses, a.false_alarms, a.correct_rejections) == (1, 0, 1, 3)
    assert a.sensitivity == 1
    assert a.specificity == pytest.approx(0.75)
    # d-prime still uses the adjusted hit rate
    from statistics import NormalDist

    assert a.d_prime == pytest.approx(NormalDist().inv_cdf(0.5) - NormalDist().inv_cdf(0.25))


def test_validate_one_paper_per_id():
    # test-validate.R (C-8): two rows with the same id are one paper
    gt = pd.DataFrame({"paper_id": ["a", "a", "b"], "text": ["p < .05", "p = 0.034", "p > .10"]})
    v = validate(gt, "stat_p_exact")
    assert v["paper_id"].tolist() == ["a", "a", "b"]
    assert v["p_comp"].tolist() == ["<", "=", ">"]


def test_validate_errors():
    with pytest.raises(TypeError):
        validate()  # type: ignore[call-arg]
    with pytest.raises(ModuleError):
        validate(["p < .05"], "notamodule")


def test_validate_no_ground_truth():
    text = ["It was marginally significant.", "Nothing.", "A trend toward significance."]
    v = validate(text, "marginal")
    assert v["paper_id"].tolist() == ["1", "2", "3"]
    assert v["text"].tolist() == text
    assert v["text_id"].isna().tolist() == [False, True, False]
    assert not any(c.endswith(".valid") for c in v.columns)


def test_validate_with_ground_truth():
    gt = pd.DataFrame(
        {
            "paper_id": ["1", "2", "3"],
            "text": ["It was marginally significant.", "Nothing.", "A trend toward significance."],
            "header": ["Test", "Test", "Intro"],
        }
    )
    v = validate(gt, "marginal")
    for col in ("header.gt", "header.mod", "header.valid"):
        assert col in v.columns
    assert v["header.valid"].tolist() == [True, pd.NA, False]


def test_validate_stat_p_exact():
    """The R test uses stat_p_exact; run it when that module is available."""
    from metacheck.module import module_find

    try:
        module_find("stat_p_exact")
    except ModuleError:
        pytest.skip("stat_p_exact is not ported yet")
    text = ["p < .05", "p = 0.034", "p > .10"]
    v = validate(text, "stat_p_exact")
    assert v["imprecise"].tolist() == [True, False, True]
    assert v["p_comp"].tolist() == ["<", "=", ">"]
    gt = pd.DataFrame({"paper_id": ["1", "2", "3"], "text": text, "p_comp": ["<", "=", ">"]})
    v = validate(gt, "stat_p_exact")
    assert {"p_comp.gt", "p_comp.mod", "p_comp.valid"} <= set(v.columns)
    assert v["p_comp.valid"].tolist() == [True, True, True]


def test_validate_full_join_keeps_unmatched(test_module):
    gt = pd.DataFrame(
        {
            "paper_id": ["1", "2"],
            "text": ["It was significant.", "Not in the paper."],
            "flag": [True, True],
        }
    )
    v = validate(gt, test_module("rp_validate_mod"))
    # gt rows first (with their matches), then the module's unmatched rows
    assert v["paper_id"].tolist() == ["1", "2", "zzz"]
    assert v["flag.valid"].tolist() == [True, False, pd.NA]
    assert v["text"].tolist()[-1] == "an extra row"
