"""Tests for upstream metacheck #807 and 7aa239f1 (0.5.2.28..0.5.2.39).

Ports of the new tests in ``upstream/metacheck/tests/testthat/test-data-checks.R``:
- Ordered text answer ranking (``.col_ordered_rank()``) and expanded frequency words
- Numbered answers (``.answer_numbers()``) and non-overlapping ranges (ISSNs)
- Item batteries (``.col_answer_order()``, ``answer_set``, ``answer_order``, ``level_source``)
- Recoded copies (``.recoded_copies()``, ``.copy_how()``) and reversed items (``.reversed_items()``)
- LimeSurvey ``QUESTION[ITEM]`` prefixes (``.scale_name_prefix()``) and whole-number check
  in ``.scale_block_is_ratinglike()``
"""

from __future__ import annotations

import json
import math
from typing import Any

import numpy as np
import pandas as pd

from metacheck.datacheck.checks import (
    _answer_numbers,
    _col_answer_order,
    _col_shape_level,
    _copy_how,
    _recoded_copies,
    _reversed_items,
    _scale_block_is_ratinglike,
    _scale_name_prefix,
)
from metacheck.datacheck.columns import _col_ordered_rank, _col_ordered_text, data_col_stats


def _counts(x: list[str]) -> list[str]:
    vc = data_col_stats(None, x)["value_counts"].iloc[0]
    return list(json.loads(vc).keys())


def _vc(d: dict[str, int]) -> str:
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))


def test_frequencies_of_ordered_answers_follow_their_scale() -> None:
    x = ["Sometimes", "Never", "Every time", "Sometimes"] * 3
    assert _col_ordered_text(list(dict.fromkeys(x))) == "ordered answer words"
    assert _counts(x) == ["Never", "Sometimes", "Every time"]
    assert _counts(["Often", "Always", "Rarely", "Never", "Sometimes", "Often"] * 2) == [
        "Never",
        "Rarely",
        "Sometimes",
        "Often",
        "Always",
    ]

    # agreement by direction and strength, neutral in the middle, "don't know" after
    agree = [
        "Agree",
        "Strongly disagree",
        "Neither agree nor disagree",
        "Strongly agree",
        "Disagree",
        "Don't know",
        "Agree",
    ] * 2
    assert _counts(agree) == [
        "Strongly disagree",
        "Disagree",
        "Neither agree nor disagree",
        "Agree",
        "Strongly agree",
        "Don't know",
    ]
    assert _col_ordered_rank(
        ["somewhat agree", "agree", "somewhat disagree", "strongly agree"],
        "ordered answer words",
    ) == [4.0, 5.0, 2.0, 6.0]

    # number before the answer, and quality words
    assert _counts(["3. Good", "1. Poor", "4. Excellent", "2. Fair", "3. Good"] * 2) == [
        "1. Poor",
        "2. Fair",
        "3. Good",
        "4. Excellent",
    ]

    # ranges of numbers by their first number
    ranges = ["25-34", "65+", "under 18", "18-24", "35-64", "25-34"] * 2
    assert _counts(ranges) == ["under 18", "18-24", "25-34", "35-64", "65+"]

    # interchangeable words or unknown words: no order, most frequent first
    assert (
        _col_ordered_rank(["never", "rarely", "seldom", "always"], "ordered answer words") is None
    )
    assert _col_ordered_rank(["never", "now and then", "always"], "ordered answer words") is None
    assert _counts(["Seldom", "Never", "Rarely", "Always", "Never"] * 2) == [
        "Never",
        "Seldom",
        "Rarely",
        "Always",
    ]
    # unordered text stays frequency-sorted
    assert _counts(["red", "blue", "blue", "green"]) == ["blue", "red", "green"]


def test_numbers_in_answers_give_their_order() -> None:
    assert _answer_numbers(["2 = soms", "1 = nooit", "3 = vaak"]) == [2.0, 1.0, 3.0]
    assert _answer_numbers(["3. Vaak", "1) Nooit", "2 - Soms", "Don't know"]) == [
        3.0,
        1.0,
        2.0,
        math.inf,
    ]
    assert _answer_numbers(["Altijd (4)", "Nooit (1)", "Soms (2)"]) == [4.0, 1.0, 2.0]
    assert _answer_numbers(["1 = nooit", "soms", "3 = vaak"]) is None
    assert _answer_numbers(["1 = nooit", "1 = soms", "3 = vaak"]) is None
    assert _answer_numbers(["1 = a", "2 = b"]) is None
    assert _answer_numbers(["NA", "1", "5", "4", "2", "3"]) == [math.inf, 1.0, 5.0, 4.0, 2.0, 3.0]


def test_cases_found_in_real_preprints() -> None:
    # ISSNs overlap and are not ranges of numbers
    assert _col_ordered_text(["1932-6203", "1545-7885", "1549-1676", "1553-7358"]) is None
    assert _col_ordered_text(["0-10", "10-20", "20-30"]) == "ranges of numbers"
    # "No, never" and "Not at all satisfied"
    assert _counts(
        ["Always", "Most of the time", "Some of the time", "No, never", "Always"] * 2
    ) == [
        "No, never",
        "Some of the time",
        "Most of the time",
        "Always",
    ]
    assert _counts(
        [
            "Satisfied",
            "Extremely Satisfied",
            "Somewhat satisfied",
            "Not at all satisfied",
            "Satisfied",
        ]
        * 2
    ) == [
        "Not at all satisfied",
        "Somewhat satisfied",
        "Satisfied",
        "Extremely Satisfied",
    ]
    # yes/no with a blank is no battery of 3 answers
    vc = '{"(blank)":4,"N":10,"Y":6}'
    cols = pd.DataFrame(
        {
            "source_file": ["s.csv"] * 4,
            "sheet": [None] * 4,
            "representation": ["text"] * 4,
            "column_name": [f"x{i}" for i in range(1, 5)],
            "value_counts": [vc] * 4,
            "ordered_text": [None] * 4,
        }
    )
    assert _col_answer_order(cols)["answer_set"].isna().all()


def test_order_of_text_answers_from_codes_numbers_and_batteries() -> None:
    nl = _vc({"Soms": 9, "Altijd": 3, "Nooit": 5, "Vaak": 7})
    cols = pd.DataFrame(
        {
            "source_file": ["s.csv"] * 11,
            "sheet": [None] * 11,
            "representation": ["text"] * 6 + ["numeric"] + ["text"] * 4,
            "column_name": [
                "q1",
                "q2",
                "q3",
                "r1",
                "r2",
                "r3",
                "c1_code",
                "c1",
                "c2",
                "c3",
                "cat",
            ],
            "value_counts": [
                nl,
                _vc({"Vaak": 4, "Nooit": 6, "Soms": 1, "Altijd": 2}),
                nl,
                *[_vc({"3 = vaak": 1, "1 = nooit": 2, "2 = soms": 3})] * 3,
                None,
                *[_vc({"Eens": 5, "Oneens": 2, "Helemaal eens": 1, "Helemaal oneens": 3})] * 3,
                _vc({"2. Biology": 4, "1. Psychology": 9, "3. Economics": 2}),
            ],
            "ordered_text": [None] * 11,
            "labels_from": [None] * 6 + ["c1"] + [None] * 4,
            "paired_labels": [None] * 6
            + [
                _vc(
                    {
                        "1": "Helemaal oneens",
                        "2": "Oneens",
                        "3": "Eens",
                        "4": "Helemaal eens",
                    }
                )
            ]
            + [None] * 4,
        }
    )
    out = _col_answer_order(cols)

    def order_of(i: int) -> list[str]:
        return list(json.loads(out["value_counts"].iloc[i]).keys())

    # battery without an order: shared order by pooled frequency, not ordinal
    assert order_of(0) == ["Soms", "Vaak", "Nooit", "Altijd"]
    assert order_of(1) == order_of(0)
    assert out["answer_set"].iloc[0:3].tolist() == [3, 3, 3]
    assert out["ordered_text"].iloc[0:3].isna().all()
    # numbered answers in a battery: ordered and ordinal
    assert order_of(3) == ["1 = nooit", "2 = soms", "3 = vaak"]
    assert out["ordered_text"].iloc[3] == "numbers in the answers, the same answers as 3 columns"
    # paired column codes propagate across the battery
    assert order_of(8) == ["Helemaal oneens", "Oneens", "Eens", "Helemaal eens"]
    assert out["answer_order"].iloc[8] == "the codes of column c1_code"
    assert str(out["ordered_text"].iloc[9]).startswith("the codes of column c1_code")
    # numbered categories outside a battery: ordered, not ordinal
    assert order_of(10) == ["1. Psychology", "2. Biology", "3. Economics"]
    assert pd.isna(out["ordered_text"].iloc[10])

    # measurement level & evidence
    in_df = out.copy()
    in_df["n"] = 100
    in_df["n_unique"] = 4
    in_df["quality"] = None
    in_df["role"] = "measure"
    in_df["measurement_level"] = [
        "nominal" if r == "text" else None for r in in_df["representation"]
    ]
    in_df["min"] = math.nan
    in_df["max"] = math.nan
    lv = _col_shape_level(in_df)
    assert [lv["measurement_level"].iloc[i] for i in (0, 3, 7, 10)] == [
        "nominal",
        "ordinal",
        "ordinal",
        "nominal",
    ]
    assert lv["level_source"].iloc[0] == "the same answers as 3 columns, order unknown"


def test_recoded_copies_copy_how_and_reversed_items() -> None:
    rng = np.random.default_rng(11)
    # page timers empty in the same rows and distinct on every present row are not copies
    t1 = np.concatenate([np.round(rng.uniform(1, 60, 40), 3), np.full(120, np.nan)])
    t2 = np.concatenate([t1[:40] + np.round(rng.uniform(0, 5, 40), 3), np.full(120, np.nan)])
    rc = _recoded_copies(
        pd.DataFrame({"Q3_First_Click": t1, "Q3_Last_Click": t2}),
        [True, True],
        [40, 40],
        160,
    )
    assert rc["copy_of"].isna().all()

    assert _copy_how([1, 2, 3, 4, 5], [2, 4, 6, 8, 10]) == "linear: 0 + 2 x"
    assert _copy_how([1, 2, 3], [0, 1, 1.5]) == "recoded: 1 = 0, 2 = 1, 3 = 1.5"
    assert _copy_how([1, 2, None], [1, 2, 3]) == "identical"

    trait = rng.normal(size=80)
    key = [1, -1, 1, -1, -1, 1, 1]
    mat = np.column_stack(
        [np.clip(np.round(3 + s * trait + rng.normal(0, 0.7, 80)), 1, 5) for s in key]
    )
    assert _reversed_items(mat) == [False, True, False, True, True, False, False]


def test_limesurvey_prefix_and_whole_number_ratinglike() -> None:
    assert _scale_name_prefix("SUPPORT[UTIL01]") == "support"
    assert _scale_name_prefix("SUPPORT[QUAL01]") == "support"
    assert _scale_name_prefix(["BFI_1", "SUPPORT[A1]"]) == ["bfi", "support"]

    cols: dict[str, Any] = {
        "source_file": ["d.csv"] * 4,
        "column_name": ["p1", "p2", "p3", "p4"],
        "min": [0.9, 1.0, 0.8, 1.1],
        "max": [3.6, 3.5, 3.2, 3.8],
        "whole": [False, False, True, True],
    }
    assert not _scale_block_is_ratinglike(["p1", "p2", "p3", "p4"], "d.csv", pd.DataFrame(cols))
    cols["whole"] = [False, True, True, True]
    assert _scale_block_is_ratinglike(["p1", "p2", "p3", "p4"], "d.csv", pd.DataFrame(cols))
