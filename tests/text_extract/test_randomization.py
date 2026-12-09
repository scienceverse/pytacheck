"""randomization_sentences() (port of metacheck's test-randomization.R, 0.5.2)."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.text import randomization_sentences


def test_randomization_sentences_exists() -> None:
    assert callable(randomization_sentences)
    assert randomization_sentences.__doc__
    with pytest.raises(TypeError):
        randomization_sentences(1.5)


def test_finds_randomised_skips_negations_and_keeps_assignment_next_to_random_effects() -> None:
    """U85."""
    s = [
        "Participants were randomised to two groups.",
        "The study was not randomized.",
        "Participants were randomly assigned to conditions, and the model had random intercepts.",
        "We used random effects for items.",
    ]
    r = randomization_sentences(pc.test_paper(s))
    assert r["text"].tolist() == [s[0], s[2]]
    # the columns of text_search()
    assert {"text", "text_id", "paper_id"} <= set(r.columns)


def test_leaves_out_sampling_and_a_randomized_order() -> None:
    s = [
        "We drew a random sample of 200 students.",
        "The order of the trials was randomized.",
        "Each participant was allocated at random.",
        "Participants were randomly allocated to one of two arms.",
    ]
    assert randomization_sentences(pc.test_paper(s))["text"].tolist() == [s[3]]


def test_no_rows_without_such_sentences_and_a_paper_list() -> None:
    none = randomization_sentences(pc.test_paper(["We studied mood."]))
    assert isinstance(none, pd.DataFrame)
    assert len(none) == 0

    p1 = pc.test_paper(["Participants were randomly assigned to conditions."])
    p1.paper_id = "p1"
    p2 = pc.test_paper(["We studied mood."])
    p2.paper_id = "p2"
    both = randomization_sentences(pc.PaperList([p1, p2]))
    assert both["paper_id"].tolist() == ["p1"]


def test_a_randomised_order_and_more_negations_are_left_out() -> None:
    """U85, the part metacheck 0.5.2 did not take over: R keeps all of these but the last."""
    s = [
        "The order of the trials was randomised.",
        "Participants were not randomly assigned.",
        "Children were not assigned at random.",
        "There was no randomization.",
        "Results may reflect a lack of random assignment.",
        "The study was never randomized.",
    ]
    assert len(randomization_sentences(pc.test_paper(s))) == 0
