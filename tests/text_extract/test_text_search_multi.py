"""text_search() with several patterns, as R 4.5.3 / metacheck combines the results.

The parity cases ``text/text_search.vector.multi*`` and
``text/text_search.demo.multi.exclude.*`` hold R's results.
"""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc

STRINGS = ["ethics approval here", "no", "approv only", "no"]


@pytest.mark.parametrize(
    ("patterns", "expected", "expected_single"),
    [
        (["ethic", "approv"], ["ethics approval here", "approv only"], ["ethics approval here"]),
        (["ethic", "zzz"], ["ethics approval here"], ["ethics approval here"]),
        (["zzz", "yyy"], [], []),
    ],
)
def test_strings_with_several_patterns_union_deduped(
    patterns: list[str], expected: list[str], expected_single: list[str]
) -> None:
    # metacheck #811: single-pass search returns unique matching strings in order
    assert pc.text_search(STRINGS, patterns) == expected
    assert pc.text_search("ethics approval here", patterns) == expected_single


def test_strings_with_several_excluded_patterns_intersect() -> None:
    # base::intersect(x, y): unique strings of the first result in the second
    assert pc.text_search(STRINGS, ["ethic", "approv"], exclude=True) == ["no"]
    assert pc.text_search(["ethics", "ethics"], ["zz", "yy"], exclude=True) == ["ethics"]


def test_strings_with_three_excluded_patterns_intersect_all() -> None:
    # Reduce(dplyr::intersect, ...): the strings no pattern found, for any number of patterns
    assert pc.text_search(STRINGS, ["ethic", "approv", "zz"], exclude=True) == ["no"]
    assert pc.text_search(STRINGS, ["e", "o", "n", "zz"], exclude=True) == []
    assert pc.text_search(["a"], ["zz", "yy", "a"], exclude=True) == []


def test_tables_with_three_excluded_patterns_intersect_all() -> None:
    table = pd.DataFrame({"text": ["a", "b"]})
    assert len(pc.text_search(table, ["zz", "yy"], exclude=True)) == 2
    assert pc.text_search(table, ["zz", "yy", "ww", "vv"], exclude=True)["text"].tolist() == [
        "a",
        "b",
    ]
    assert pc.text_search(table, ["zz", "a", "ww"], exclude=True)["text"].tolist() == ["b"]


def test_three_or_more_excluded_patterns() -> None:
    # test-text_search.R "multiple patterns" (C-4)
    text = ["just a mango only", "apple banana", "banana", "nothing here", "apple mango only"]
    paper = pc.test_paper(text)
    out = pc.text_search(paper, ["apple", "mango", "only"], exclude=True)
    assert out["text"].tolist() == ["banana", "nothing here"]
    out = pc.text_search(paper, ["just", "mango", "only"], exclude=True)
    assert out["text"].tolist() == ["apple banana", "banana", "nothing here"]
