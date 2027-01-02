"""The verdict, the lights and the texts of the power check.

Port of the blocks of metacheck's tests/testthat/test-module-power.R that were added with the
rules of the module (0.6.2); the rules themselves are in ``test_power_rules.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.modules import _power_classify, _power_report
from tests.mod_power.parity_helpers import paragraphs
from tests.mod_power.support import (
    NO_POWER,
    OTHER_STUDIES,
    REFERS_BACK,
    REMARK,
    SET_OUT,
    TEACHING,
    Classified,
    has,
    structured_lookup,
)

MockChat = Callable[[Any], None]

CLEAR = (
    "An a priori power analysis in G*Power indicated that 128 participants were required to detect "
    "d = 0.5 with 80% power at an alpha level of .05."
)
FULL = (
    "An a priori power analysis for an independent samples t-test, conducted in G*Power 3.1, "
    "indicated that a total sample size of 128 participants (64 per group) is required to detect "
    "an effect size of Cohen's d = 0.5 with 80% power at an alpha level of 0.05."
)
POSTHOC = "Post hoc power analysis showed that the observed power for the main effect was 47%."


def run(text: str, section: str = "method") -> Any:
    """The module on one paragraph in a section of this type."""
    return module_run(in_section(text, section), "power")


def in_section(text: str, section: str) -> Any:
    paper = pc.test_paper([text])
    paper.section = paper.section.assign(section_type=section)
    return paper


def sections(headers: list[str], types: list[str]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "section_id": pd.Series(range(1, len(headers) + 1), dtype="Int64"),
            "header": pd.Series(headers, dtype="string"),
            "section_type": pd.Series(types, dtype="string"),
        }
    )


# -- the rules and the model ---------------------------------------------------------------


def test_the_rules_go_before_the_model(llm_on: None, mock_chat: MockChat) -> None:
    # the model calls a sensitivity analysis a priori and gives no alpha or software
    answer = {
        "power_type": "apriori",
        "statistical_test": "correlation",
        "sample_size": 139,
        "sample_size_is": "total",
        "power": 0.95,
        "effect_size": 0.3,
        "effect_size_metric": "r",
    }
    mock_chat(Classified(structured_lookup({"139 participants": [answer]})))
    mo = module_run(
        pc.test_paper(
            [
                "With our final sample of 139 participants we had 95% power to detect r = .30 at "
                "an alpha level of .05, as computed with the pwr package."
            ]
        ),
        "power",
    )
    row = mo.table.iloc[0]
    assert row["power_type"] == "sensitivity"
    assert row["alpha_level"] == "0.05"
    assert row["software"] == "pwr"
    assert row["sample_size_is"] == "total"
    assert row["complete"]
    assert mo.traffic_light == "green"
    assert has(mo, "smallest effect size of interest")


def test_a_type_that_cannot_be_told(llm_on: None, mock_chat: MockChat) -> None:
    # a sample size and the power it gives: the type cannot be told, and the model does not know
    # whether the number is the total or per group
    answer = {
        "power_type": "apriori",
        "statistical_test": "paired t-test",
        "sample_size": 60,
        "sample_size_is": "unclear",
        "alpha_level": 0.05,
        "power": 0.8,
        "effect_size": 0.37,
        "effect_size_metric": "Cohen's d",
    }
    mock_chat(
        Classified(structured_lookup({"target sample size": [answer], "that 60 would": [answer]}))
    )
    mo = module_run(
        pc.test_paper(
            [
                "We preregistered a target sample size of N = 60, which provides 80% power for "
                "paired effects of dz = 0.37 at an alpha level of .05, computed in G*Power."
            ]
        ),
        "power",
    )
    row = mo.table.iloc[0]
    assert row["power_type"] == "unknown"
    # the alpha level, the power and the effect size are there; the light is yellow because the
    # type cannot be told
    assert row["complete"]
    assert row["light"] == mo.traffic_light == "yellow"
    assert row["type_unclear"]
    assert has(mo, "gives a sample size and the power it provides")
    # the rules read N = 60 as the total, so the report does not ask which it is
    assert row["sample_size_is"] == "total"

    # the rules read no number, and the model does not know what its number is: the report asks
    mo = module_run(
        pc.test_paper(
            [
                "An a priori power analysis in G*Power showed that 60 would give 80% power to "
                "detect d = 0.37 at an alpha level of .05."
            ]
        ),
        "power",
    )
    assert mo.table["sample_size_is"].tolist() == ["unclear"]
    assert has(mo, "total sample size or the sample size per group")


def test_a_clear_paragraph_of_the_method_section_is_kept(llm_on: None, mock_chat: MockChat) -> None:
    # the model sees no power analysis in a paragraph whose wording leaves no doubt
    mock_chat(Classified(structured_lookup({}), NO_POWER))
    mo = run(CLEAR)
    assert mo.table["verdict"].tolist() == ["clear"]
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert mo.table["sample_size"].tolist() == ["128"]
    # every value was found by the rules
    assert mo.traffic_light == "green"
    # the same paragraph outside the Method section: the model decides
    assert len(run(CLEAR, "discussion").table) == 0


def test_the_verdict_follows_from_the_classification(llm_on: None, mock_chat: MockChat) -> None:
    texts = [
        "We aimed for 150 participants, which gives 90% power to detect d = 0.3 according to a "
        "power analysis.",
        "The effect was smaller than the effect size of d = 0.3 that our power analysis assumed "
        "for 90% power.",
        "The original study of 40 participants had only 35% power to detect the effect size it "
        "reported.",
        "With 50 clusters the test reached 80% power for a slope of 0.3 in the power simulations.",
        "Table 2. Power analysis: 90% power to detect d = 0.3 with 150 participants at an alpha "
        "level of .05.",
    ]
    answers = {
        "We aimed for": SET_OUT,
        "smaller than": REFERS_BACK,
        "original study": OTHER_STUDIES,
        "clusters": TEACHING,
    }
    seen: list[str] = []

    def answer(question: str) -> Any:
        # the caption is not sent to the model
        seen.append(question)
        return next(value for key, value in answers.items() if key in question)

    found = {
        "power_type": "apriori",
        "sample_size": 150,
        "power": 0.9,
        "effect_size": 0.3,
        "effect_size_metric": "Cohen's d",
    }
    mock_chat(Classified(structured_lookup({"We aimed for": [found]}), answer))
    mo = module_run(paragraphs(texts, [1, 2, 3, 4, 5]), "power")
    assert mo.table["text"].tolist() == [texts[0]]
    assert mo.table["verdict"].tolist() == ["set_out"]
    assert mo.table["whose_study"].tolist() == ["own_study"]
    assert mo.table["effect_size"].tolist() == ["0.3"]
    assert len(seen) == 4


def test_a_paragraph_without_a_class_is_not_checked(llm_on: None, mock_chat: MockChat) -> None:
    def answer(question: str) -> Any:
        return {"quote": "", "explanation": ""} if "G*Power" in question else SET_OUT

    found = {"power_type": "apriori", "sample_size": 150, "power": 0.9}
    mock_chat(Classified(structured_lookup({"We aimed for": [found]}), answer))
    paper = paragraphs(
        [
            CLEAR,
            "We aimed for 150 participants, which gives 90% power to detect d = 0.3 according to "
            "a power analysis.",
        ],
        [1, 2],
    )
    mo = module_run(paper, "power")
    # its wording leaves no doubt, so it is kept with what the rules read
    assert sorted(mo.table["verdict"]) == ["set_out", "unchecked"]
    assert mo.summary_table["power_unchecked"].tolist() == [1]
    assert "1 of 2 paragraphs could not be checked by the LLM" in mo.summary_text


def test_the_facts_of_a_manuscript() -> None:
    paper = paragraphs(
        [
            "Experiment 1 tested 40 participants. The effect was significant, t(38) = 2.5, "
            "p = .017.",
            "A power analysis was run by simulation.",
            "Smith, J. (2020). A study with p < .05 and many participants.",
        ],
        [1, 2, 3],
        "p1",
    )
    paper.text = paper.text.assign(section_id=pd.Series([1, 1, 2], dtype="Int64"))
    paper.section = sections(["Method", "References"], ["method", "references"])
    potential = pd.DataFrame(
        {
            "paper_id": pd.Series(["p1", "another paper"], dtype="string"),
            "section_id": pd.Series([1, 1], dtype="Int64"),
            "paragraph_id": pd.Series([2, 2], dtype="Int64"),
        }
    )
    known, study = _power_classify.facts(paper, potential)
    # the reference list is not counted
    assert known[0].startswith("Facts about the manuscript. Title: Test Paper. p-values: 1.")
    assert (
        "Test results: 1. Mentions of participants: 1. Mentions of simulation: 1. Separate "
        "studies named in headings: 0. The paragraph is in: the only study or no study."
    ) in known[0]
    assert known[1] == "Facts about the manuscript: not available."
    assert [None if s is None or s is pd.NA else s for s in study] == [None, None]


# -- no power analysis ------------------------------------------------------------------------

NONE_STATED = (
    "No a priori power analysis was conducted; we recruited as many participants as possible."
)


def test_a_statement_that_no_power_analysis_was_done(llm_off: None) -> None:
    mo = module_run(pc.test_paper([NONE_STATED]), "power")
    assert len(mo.table) == 0
    assert mo.traffic_light == "info"
    assert "states that no power analysis was performed" in mo.summary_text
    assert mo.summary_table["power_none_stated"].tolist() == [1]
    assert has(mo, "sensitivity power analysis")

    # a paper that says so, and then reports a sensitivity analysis: the power analysis is
    # reported, the statement is not
    mo = module_run(
        pc.test_paper(
            [
                f"{NONE_STATED} A sensitivity power analysis in G*Power showed that our sample of "
                "120 participants gave 80% power to detect d = 0.26 at an alpha level of .05."
            ]
        ),
        "power",
    )
    assert len(mo.table) == 1
    assert mo.summary_table["power_none_stated"].tolist() == [0]
    assert "no power analysis was performed" not in mo.summary_text

    # a caption with a power analysis is not reported
    assert len(module_run(pc.test_paper([f"Table 2. {CLEAR}"]), "power").table) == 0

    # no statement
    mo = module_run(pc.test_paper(["I love to power pose."]), "power")
    assert mo.summary_table["power_none_stated"].tolist() == [0]
    assert mo.traffic_light == "na"


@pytest.mark.parametrize(("answer", "stated", "light"), [(TEACHING, 0, "na"), (REMARK, 1, "info")])
def test_a_statement_in_teaching_text_does_not_count(
    llm_on: None, mock_chat: MockChat, answer: dict[str, str], stated: int, light: str
) -> None:
    mock_chat(Classified(structured_lookup({}), answer))
    mo = module_run(
        pc.test_paper(
            [
                "We did not conduct a power analysis when designing the example study; entering "
                "40 for N gives 80% power to detect d = 0.63."
            ]
        ),
        "power",
    )
    assert len(mo.table) == 0
    assert mo.summary_table["power_none_stated"].tolist() == [stated]
    assert mo.traffic_light == light


# -- papers with several studies ----------------------------------------------------------------


def test_the_studies_without_a_power_analysis_are_named(llm_off: None) -> None:
    text = (
        "An a priori power analysis in G*Power showed that 128 participants were needed for 80% "
        "power to detect d = 0.5 with an alpha level of .05."
    )
    texts = [
        "We report three studies.",
        text,
        "Sixty people took part.",
        "Ninety people took part.",
        "The studies agree.",
    ]
    three = ["Introduction", "Study 1", "Study 2", "Study 3", "General Discussion"]
    types = ["intro", "method", "method", "method", "discussion"]

    def check(headers: list[str], section_ids: list[int], texts: list[str] = texts) -> Any:
        paper = paragraphs(texts, [1, 2, 3, 4, 5])
        paper.text = paper.text.assign(section_id=pd.Series(section_ids, dtype="Int64"))
        paper.section = sections(headers, types)
        return module_run(paper, "power")

    mo = check(three, [1, 2, 3, 4, 5])
    assert mo.table["study"].tolist() == ["ex1"]
    assert mo.summary_table["power_studies"].tolist() == [3]
    assert mo.summary_table["power_studies_without"].tolist() == [2]
    assert has(
        mo,
        "name 3 separate studies. We found a power analysis in the text of Study 1, and none in "
        "the text of Study 2 and Study 3.",
    )

    # a power analysis outside the text of a single study
    mo = check(three, [1, 1, 3, 4, 5])
    assert has(
        mo,
        "We found no power analysis in the text of Study 1, Study 2 and Study 3. 1 power analysis "
        "is reported in a part of the manuscript that belongs to no single study",
    )

    # a study with parts ("Study 2a", "Study 2b") is not counted next to them, and a power
    # analysis in its own text holds for each part
    mo = check(
        ["Study 1", "Study 2", "Study 2a", "Study 2b", "General Discussion"], [1, 2, 3, 4, 5]
    )
    assert mo.summary_table["power_studies"].tolist() == [3]
    assert has(
        mo,
        "We found a power analysis in the text of Study 2a and Study 2b, and none in the text of "
        "Study 1.",
    )

    # nothing is said when every study has one, or the paper has one study
    every = [*texts[:2], text, text, texts[4]]
    mo = check(three, [1, 2, 3, 4, 5], every)
    assert mo.summary_table["power_studies_without"].tolist() == [0]
    assert not has(mo, "separate studies")
    one = ["Introduction", "Method", "Results", "Discussion", "Conclusion"]
    mo = check(one, [1, 2, 3, 4, 5], every)
    assert mo.summary_table["power_studies"].isna().tolist() == [True]
    assert not has(mo, "separate studies")


# -- lights and texts --------------------------------------------------------------------------


def test_lights_without_the_model(llm_off: None) -> None:
    # every value is found: green, also without the model
    mo = run(FULL)
    assert mo.traffic_light == "green"
    assert mo.table["described"].tolist() == ["clear"]
    assert mo.table["light"].tolist() == ["green"]
    assert mo.table["complete"].tolist() == [True]
    assert mo.summary_text == (
        "We found 1 power analysis. It states the alpha level, the power and the effect size."
    )
    assert has(mo, "read a value wrongly in about 1 of 100 cases")

    # the test and the software never change the light
    mo = run(
        "An a priori power analysis indicated that a total sample size of 128 participants is "
        "required to detect an effect size of Cohen's d = 0.5 with 80% power at an alpha level of "
        "0.05."
    )
    assert mo.traffic_light == "green"
    assert has(mo, "The statistical test is not named for the power analysis.")
    assert has(mo, "The software used for the power analysis is not named.")

    # a clear power analysis without the alpha level: red, and the text only names what is missing
    no_alpha = (
        "An a priori power analysis in G*Power indicated that a total sample size of 128 "
        "participants is required to detect an effect size of Cohen's d = 0.5 with 80% power."
    )
    mo = run(no_alpha)
    assert mo.traffic_light == "red"
    assert mo.table["complete"].tolist() == [False]
    assert "The power analysis does not state the alpha level." in mo.report
    assert mo.summary_text == "We found 1 power analysis. It does not state the alpha level."

    # the same paragraph outside the Method section is described briefly
    mo = run(no_alpha, "discussion")
    assert mo.table["described"].tolist() == ["brief"]
    assert mo.traffic_light == "yellow"
    assert has(
        mo,
        "The power analysis is described briefly, and we found no alpha level. If this value is "
        "reported elsewhere",
    )

    # without the model a power or effect size that the rules do not find is yellow: the rules do
    # not read every wording
    mo = run(NO_EFFECT)
    assert mo.traffic_light == "yellow"
    assert has(
        mo,
        "We could not find the effect size of the power analysis. The rules do not read every "
        "wording, so please check that it is stated.",
    )
    assert mo.summary_text == "We found 1 power analysis. We recommend additions."


NO_EFFECT = (
    "An a priori power analysis in G*Power indicated that a total sample size of 128 participants "
    "is required for 80% power at an alpha level of 0.05."
)


def test_post_hoc_power(llm_off: None) -> None:
    # red, with the accuracy of this classification, and nothing else is asked of it
    mo = run(POSTHOC)
    assert mo.table["power_type"].tolist() == ["posthoc"]
    assert mo.traffic_light == "red"
    assert has(mo, "20 of 29 (69%)")
    assert has(mo, "difficult to detect and important to prevent")
    assert not has(mo, "described briefly")
    assert not has(mo, "We could not find")
    assert mo.summary_text == "We found 1 power analysis. It was classified as post-hoc."
    # the guidance and the wordings that are read close the report
    assert has(mo, "A power analysis can only be interpreted and repeated when it states")
    assert has(mo, "Wordings that the rules read:")
    assert has(mo, "The desired power was 80%.")


TOTAL = {"power_type": "apriori", "sample_size": 128, "sample_size_is": "total", "power": 0.8}


@pytest.mark.parametrize(
    ("text", "answer", "light", "says"),
    [
        # the model read the values and gives no effect size
        (
            NO_EFFECT,
            {**TOTAL, "alpha_level": 0.05},
            "red",
            "The power analysis does not state the effect size.",
        ),
        # several values are missing: they are named in one sentence
        (
            "An a priori power analysis in G*Power indicated that a total sample size of 128 "
            "participants is required for 80% power.",
            TOTAL,
            "red",
            "The power analysis does not state the alpha level and the effect size.",
        ),
        # an effect size without its measure
        (
            "An a priori power analysis in G*Power indicated that a total sample size of 128 "
            "participants is required to detect an effect of 0.5 with 80% power at an alpha level "
            "of 0.05.",
            {**TOTAL, "alpha_level": 0.05, "effect_size": 0.5},
            "yellow",
            "the effect size is given without its measure",
        ),
        # everything is there
        (
            FULL,
            {
                **TOTAL,
                "alpha_level": 0.05,
                "statistical_test": "independent samples t-test",
                "effect_size": 0.5,
                "effect_size_metric": "Cohen's d",
                "software": "G*Power",
            },
            "green",
            "The alpha level, the power and the effect size are stated for every power analysis.",
        ),
        # post-hoc with the model: the accuracy of the version with the model
        (POSTHOC, {"power_type": "posthoc", "power": 0.47}, "red", "24 of 40 (60%)"),
    ],
)
def test_lights_with_the_model(
    llm_on: None, mock_chat: MockChat, text: str, answer: dict[str, Any], light: str, says: str
) -> None:
    # (R's word "power analysis" is in every text)
    mock_chat(Classified(structured_lookup({"power analysis": [answer]})))
    mo = run(text)
    assert mo.traffic_light == light
    assert has(mo, says)


def test_several_values_of_one_kind_are_shown(llm_off: None) -> None:
    listed = (
        "For the ANOVAs with a medium effect size of f = .25 and α = .05, post hoc power analyses "
        "revealed a power of .78 for Study 1, .75 for Study 2, and .69 for Study 3."
    )
    mo = module_run(pc.test_paper([listed]), "power")
    assert mo.table["power"].tolist() == ["0.78, 0.75, 0.69"]


def test_none_stated_is_the_module_s_own_rule() -> None:
    assert _power_report.none_stated(NONE_STATED)
    assert not _power_report.none_stated("Many researchers do not conduct power analyses.")
