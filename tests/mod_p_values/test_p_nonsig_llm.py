"""Port of metacheck's tests/testthat/test-module-stat_p_nonsig.R: the check with a model."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.llm import _backend, llm_max_calls
from metacheck.module import module_run
from metacheck.modules.stat_p_nonsig import _p_nonsig_verdict
from metacheck.utils import get_option, local_options

ABSENT = {"reported_result": "the groups did not differ", "claim_form": "absence"}
DIFFER = "The groups did not differ, p = .41."
EQUAL = "Scores did not differ significantly, p = .41, so accuracy was equal."

OPTIONS = {
    "metacheck.llm.use": True,
    "metacheck.llm.model": "groq/openai/gpt-oss-120b",
    "metacheck.llm.cache": False,
    "metacheck.llm_max_calls": 30,
}


@pytest.fixture(autouse=True)
def model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """R ``.local_nonsig_llm()``: the model is on for the test."""
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setenv("METACHECK_LLM_CACHE_DIR", str(tmp_path / "llmcache"))
    with local_options(OPTIONS):
        yield


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Any:
    """R ``.mock_nonsig_chat(lookup, seen)``: the answer of the first key that is part of the
    text, and else "the text is correct". Returns the texts that were asked about."""

    def install(lookup: Mapping[str, Any] | None = None) -> list[str]:
        seen: list[str] = []

        def complete(model: str, system: str, user: str, type: Any = None, *args: Any) -> Any:
            if type is None:
                raise RuntimeError("HTTP 400 Bad Request")
            seen.append(user)
            answer = {
                "reported_result": "did not differ significantly",
                "conclusion": "",
                "about_statistic_of_interest": True,
                "claim_form": "significance",
                "out_of_scope": False,
                "explanation": "Because.",
                "confidence": 0.97,
            }
            found = next((v for k, v in (lookup or {}).items() if k in user), {})
            if found == "error":
                raise RuntimeError("HTTP 400 Bad Request")
            return {**answer, **found}

        monkeypatch.setattr(_backend, "complete", complete)
        return seen

    return install


def check(*texts: str, **kwargs: Any) -> Any:
    return module_run(pc.test_paper(list(texts)), "stat_p_nonsig", **kwargs)


def prose(mo: Any) -> str:
    """The text of the report, with the cells of its tables."""
    return " ".join(
        b if isinstance(b, str) else " ".join(map(str, b.data.to_numpy().ravel()))
        for b in mo.report
    )


def test_without_a_model() -> None:
    with local_options({"metacheck.llm.use": False}):
        mo = check(DIFFER, "They differed, p = .01.")
    assert mo.traffic_light == "yellow"
    assert mo.table["text"].tolist() == ["p = .41"]
    assert "misinterpreted" not in mo.table
    assert mo.summary_text == (
        "We found 1 non-significant p value that should be checked for appropriate interpretation."
    )


def test_red(answers: Any) -> None:
    # no word about significance
    seen = answers({"groups did not differ": ABSENT})
    mo = check(DIFFER, "They differed, p = .01.")
    assert mo.traffic_light == "red"
    assert mo.table["flag"].tolist() == ["red"]
    assert mo.table["misinterpretation_type"].tolist() == ["nonsig_absence"]
    assert mo.summary_table["n_red_flags"].tolist() == [1]
    assert mo.summary_text == (
        "We checked 1 sentence with a nonsignificant p value. We flagged 1 that might "
        "misinterpret it."
    )
    # only the sentence with a nonsignificant p-value was sent
    assert len(seen) == 1
    text = prose(mo)
    assert "94% of sentences flagged like this were classified as misinterpretations" in text
    assert "It is possible that a flagged sentence is not a misinterpretation" in text
    assert "such as the abstract or discussion" in text


def test_the_advice_is_not_cut(answers: Any) -> None:
    answers({"groups did not differ": ABSENT})
    with local_options({"metacheck.report_max_cell_chars": 50}):
        mo = check(DIFFER)
        # the reader's option is put back
        assert get_option("metacheck.report_max_cell_chars") == 50
    advice = "or 'there was no statistically significant violation of the assumption' instead."
    assert advice in prose(mo)


def test_yellow_green_and_not_checked(answers: Any) -> None:
    answers(
        {
            "groups did not differ": ABSENT,
            "was equal": {"claim_form": "conclusion", "conclusion": "accuracy was equal"},
            "No effect was found": {
                "claim_form": "not_found",
                "reported_result": "No effect was found",
            },
        }
    )
    # a word about significance
    mo = check(EQUAL)
    assert mo.traffic_light == "yellow"
    assert mo.table["flag"].tolist() == ["yellow"]
    assert "80% of sentences flagged like this" in prose(mo)

    mo = check("No effect was found, p = .41.")
    assert mo.table["misinterpretation_type"].tolist() == ["nonsig_not_found"]
    assert "'no effect was found'" in mo.table["feedback"].iloc[0]

    # red and yellow in one paper
    mo = check(DIFFER, EQUAL)
    assert mo.traffic_light == "red"
    assert "We flagged 2 that might misinterpret it." in mo.summary_text
    text = prose(mo)
    assert 0 <= text.find("94% of sentences") < text.find("80% of sentences")

    mo = check("Scores did not differ significantly, p = .41.")
    assert mo.traffic_light == "green"
    assert mo.table["misinterpreted"].tolist() == [False]
    assert "detected no misinterpretations" in mo.summary_text
    # nothing is said about percentages that are not there
    assert "percentages in the table" not in prose(mo)
    assert "such as the abstract or discussion" in prose(mo)

    # nothing to check
    assert check("They differed, p = .01.").traffic_light == "na"


def test_the_question(answers: Any) -> None:
    seen = answers()
    mo = check(
        "A mattered (p = 4.9e-6), B did not (p = .30, 95% CI [-0.1, 0.4]) and C did not (p = .52).",
        "So B is absent.",
    )
    # one question about a sentence, and its verdict with both p-values
    assert len(seen) == 1
    assert mo.table["misinterpreted"].tolist() == [False, False]
    assert (
        "p = 4.9e-6 [significant]; p = .30 [nonsignificant]; p = .52 [nonsignificant]; 95% CI"
        in seen[0]
    )
    assert "<next_sentence>So B is absent.</next_sentence>" in seen[0]


def test_the_llm_and_seed_arguments(answers: Any) -> None:
    answers({"groups did not differ": ABSENT})
    with local_options({"metacheck.llm.use": False}):
        assert check(DIFFER).traffic_light == "yellow"
        assert check(DIFFER, llm=True).traffic_light == "red"
        assert check(DIFFER, llm=True, seed=1).traffic_light == "red"


def test_more_sentences_than_llm_max_calls(answers: Any) -> None:
    answers()
    with local_options({"metacheck.llm_max_calls": 1}):
        assert llm_max_calls() == 1
        mo = check(DIFFER, "Nor did the ages, p = .31.")
    assert mo.traffic_light == "yellow"
    assert len(mo.table) == 2
    assert "llm_max_calls(2)" in mo.summary_text


def test_failed_calls(answers: Any) -> None:
    texts = [DIFFER, "The ages did not differ significantly, p = .31."]
    answers({"p =": "error"})
    with pytest.warns(UserWarning):
        mo = check(*texts)
    assert mo.traffic_light == "yellow"
    assert "failed to run" in mo.summary_text

    # one sentence without an answer: not green
    answers({"The groups": "error"})
    with pytest.warns(UserWarning):
        mo = check(*texts)
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["n_unchecked"].tolist() == [1]
    assert "no usable answer for 1 other sentence" in mo.summary_text


@pytest.mark.parametrize(
    ("sentence", "form", "reported", "conclusion", "expected"),
    [
        # 'significant' carries over within a sentence
        (
            "There was a significant effect of A (p = .01), but no effect of B (p = .41).",
            "absence",
            "no effect of B",
            "",
            {"misinterpreted": False},
        ),
        # not without the word, nor for a claim of sameness
        (
            "There was an effect of A (p = .01), but no effect of B (p = .41).",
            "absence",
            "no effect of B",
            "",
            {"misinterpreted": True},
        ),
        (
            "A had a significant effect (p = .01), but B was similar (p = .41).",
            "absence",
            "but B was similar",
            "",
            {"misinterpreted": True, "feedback": "accuracy was similar in both groups"},
        ),
        # no evidence for a significant effect
        (
            "There was no evidence for a significant effect (p = .41).",
            "significance",
            "no evidence for a significant effect",
            "",
            {"misinterpretation_type": "p_no_evidence", "feedback": "no evidence for an effect"},
        ),
        # 'not reliably' and 'not robust' are words about significance
        (
            "Recall did not reliably differ (p = .41).",
            "absence",
            "Recall did not reliably differ",
            "",
            {"misinterpreted": False},
        ),
        (
            "There was no robust effect (p = .41).",
            "not_found",
            "There was no robust effect",
            "",
            {"misinterpreted": False},
        ),
        # not in a name, a claim of sameness, a claim of no evidence, or with a further conclusion
        (
            "The reliable group improved, the unreliable group did not (p = .41).",
            "absence",
            "the unreliable group did not",
            "",
            {"misinterpreted": True},
        ),
        (
            "Recall did not reliably differ and was similar (p = .41).",
            "absence",
            "did not reliably differ and was similar",
            "",
            {"misinterpreted": True},
        ),
        (
            "There was no evidence for a reliable effect (p = .41).",
            "absence",
            "no evidence for a reliable effect",
            "",
            {"misinterpreted": True},
        ),
        (
            "Recall did not reliably differ (p = .41), so age plays no role.",
            "conclusion",
            "did not reliably differ",
            "age plays no role",
            {"misinterpreted": True, "feedback": "Leave out conclusions"},
        ),
        # 'but not B' without a word about significance in the sentence
        (
            "Age predicted recall in A (p = .01), but not in B (p = .41).",
            "significance",
            "but not in B",
            "",
            {"misinterpreted": True, "flag": "red"},
        ),
        (
            "Age significantly predicted recall in A (p = .01), but not in B (p = .41).",
            "significance",
            "but not in B",
            "",
            {"misinterpreted": False},
        ),
        (
            "Recall was higher in A (p = .01), but not in B (n.s., p = .41).",
            "significance",
            "but not in B",
            "",
            {"misinterpreted": False},
        ),
        # "supporting" without a negation is no claim about missing support
        (
            "The test (p = .41) supports the assumption.",
            "conclusion",
            "",
            "supports the assumption",
            {"misinterpretation_type": "nonsig_absence", "feedback": "'so the assumption was met'"},
        ),
        # a trend is not judged; no answer is no verdict
        ("There was a trend (p = .07).", "absence", "a trend", "", {"misinterpreted": False}),
        ("X (p = .41).", None, None, "", {"misinterpreted": None}),
    ],
)
def test_the_rules_of_the_verdict(
    sentence: str,
    form: str | None,
    reported: str | None,
    conclusion: str,
    expected: dict[str, Any],
) -> None:
    table = pd.DataFrame(
        {
            "sentence": pd.Series([sentence], dtype="string"),
            "claim_form": pd.Series([form], dtype="string"),
            "reported_result": pd.Series([reported], dtype="string"),
            "conclusion": pd.Series([conclusion], dtype="string"),
            "about_statistic_of_interest": pd.Series([True], dtype="boolean"),
            "out_of_scope": pd.Series([False], dtype="boolean"),
        }
    )
    row = _p_nonsig_verdict(table).iloc[0]
    for name, value in expected.items():
        if name == "feedback":
            assert value in row[name]
        else:
            assert (None if pd.isna(row[name]) else row[name]) == value
