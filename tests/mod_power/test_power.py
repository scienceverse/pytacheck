"""Port of metacheck's tests/testthat/test-module-power.R (plus R-checked edge cases).

The R tests mock ``ellmer::chat()``; here ``metacheck.llm._backend.complete`` is
replaced by a :class:`FakeChat`, which answers with the JSON a provider would send. Expected values not in the R tests were
produced by running the same mocks through metacheck (R 4.5.3, pinned commit).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import httpx
import pandas as pd
import pytest
import respx

import metacheck as pc
from metacheck.module import module_list, module_run
from metacheck.modules import _power
from tests.mod_power.parity_helpers import paragraphs, report_tables
from tests.mod_power.support import (
    NO_POWER,
    Classified,
    FakeChat,
    PromptOnly,
    has,
    is_classification,
    structured_lookup,
)

POWER_TEXT = [
    "An a priori power analysis for an independent samples t-test, conducted using the "
    "pwr.t.test function from pwr (Champely, 2020), indicated that for a Cohen's d = 0.5, an "
    "alpha level of 0.05, and a desired power level of 80% required at least 64 participants "
    "in each group.",
    "A sensitivity power analysis for an independent samples t-test, conducted using the "
    "pwr.t.test function from pwr (Champely, 2020), indicated that with 64 participants in "
    "each group, and an alpha level of 0.05, a desired power level of 80% was reached for an "
    "effect size of d = 0.5.",
]
MOTH = "Our 12 participants have a lot of power to detect a moth."
SIMPLE = (
    "An a priori power analysis indicated 64 participants per group, d = 0.5, alpha = .05, "
    "power = 80%, using an unpaired t-test, run with pwr."
)
OMITTED = (
    "An a priori power analysis determined a sample size of 30 for 80% power with a medium effect "
    "size, using an unpaired t-test, run with pwr."
)
PER_GROUP = (
    "The a priori power analysis determined a sample size of 15 in each group for 80% power with "
    "a medium effect size."
)
INCOMPLETE_TEXT = [
    "An a priori power analysis for an independent samples t-test, conducted using the "
    "pwr.t.test function from pwr (Champely, 2020), indicated that for a Cohen's d = 0.5, and a "
    "desired power level of 80% required at least 64 participants in each group.",
    "A sensitivity power analysis for a paired samples t-test, conducted using G-Power, "
    "indicated that with 64 participants, an adequate power was reached for an effect size of "
    "d = 0.5.",
]
COMPLETE_ANALYSIS = {
    "power_type": "apriori",
    "statistical_test": "unpaired t-test",
    "sample_size": 128,
    "alpha_level": 0.05,
    "power": 0.8,
    "effect_size": 0.5,
    "effect_size_metric": "Cohen's d",
    "software": "pwr",
}
FENCED = (
    '```json\n[{"power_type":"apriori","statistical_test":"unpaired t-test",'
    '"statistical_test_other":null,"sample_size":128,"alpha_level":0.05,'
    '"power":0.8,"effect_size":0.5,"effect_size_metric":"Cohen\'s d",'
    '"effect_size_metric_other":null,"software":"pwr"}]\n```'
)

SUMMARY_COLUMNS = [
    "paper_id",
    "power_n",
    "power_complete",
    "power_statistical_test",
    "power_sample_size",
    "power_alpha_level",
    "power_power",
    "power_effect_size",
    "power_effect_size_metric",
    "power_software",
]

MockChat = Callable[[Any], None]


def na(x: Any) -> bool:
    return x is None or x is pd.NA or (isinstance(x, float) and math.isnan(x))


def values(s: pd.Series) -> list[Any]:
    return [None if na(v) else v for v in s.tolist()]


@pytest.fixture
def schema_served() -> Any:
    """The fallback's schema download, served locally."""
    with respx.mock(assert_all_called=False) as router:
        router.get(_power.SCHEMA_URL).mock(
            return_value=httpx.Response(200, text=_power.SCHEMA + "\n")
        )
        yield router


# -- no LLM ----------------------------------------------------------------------


def test_power_no_llm(llm_off: None) -> None:
    assert "power" in module_list()["name"].tolist()

    # no relevant text
    mo = module_run(pc.test_paper(["I love to power pose."]), "power")
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0
    assert len(mo.summary_table) == 1
    assert mo.summary_table["power_n"].tolist() == [0]
    assert na(mo.summary_table["power_complete"].iloc[0])

    # an a priori and a sensitivity analysis in one paragraph, each in its own sentence: a row for
    # each
    mo = module_run(pc.test_paper(POWER_TEXT), "power")
    assert mo.traffic_light == "yellow"
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.table["software"].tolist() == ["pwr", "pwr"]
    assert mo.table["alpha_level"].tolist() == ["0.05", "0.05"]
    assert mo.table["power"].tolist() == ["0.8", "0.8"]
    assert mo.summary_table["power_n"].tolist() == [2]
    # complete: the alpha level, the power and the effect size were found
    assert mo.summary_table["power_complete"].tolist() == [2]

    # multiple paragraphs
    mo = module_run(paragraphs(POWER_TEXT, [0, 1]), "power")
    assert mo.traffic_light == "yellow"
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.summary_table["power_n"].tolist() == [2]
    assert mo.summary_table["power_complete"].tolist() == [2]

    # multiple papers
    papers = pc.PaperList([pc.test_paper([POWER_TEXT[0]]), pc.test_paper([POWER_TEXT[1]])])
    mo = module_run(papers, "power")
    assert mo.traffic_light == "yellow"
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.summary_table["power_n"].tolist() == [1, 1]
    assert mo.summary_table["power_complete"].tolist() == [1, 1]

    # a sentence with the word power that reports no power analysis: its wording gives it too few
    # points to be reported without an LLM
    mo = module_run(pc.test_paper([MOTH]), "power")
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0
    assert mo.summary_table["power_n"].tolist() == [0]

    # a power analysis without the word power
    paper = pc.test_paper(
        [
            "Our final sample (N = 836) provided an 80% chance to detect effects of size d = 0.20 "
            "at an alpha level of .05, as computed with G*Power."
        ]
    )
    mo = module_run(paper, "power")
    assert mo.table["power_type"].tolist() == ["sensitivity"]
    assert mo.table["software"].tolist() == ["G*Power"]
    assert has(mo, "smallest effect size of interest")


def test_power_no_llm_output_shape(llm_off: None) -> None:
    mo = module_run(pc.demopaper(), "power")
    assert list(mo.table.columns)[-5:] == ["complete", "described", "light", "power_id", "study"]
    assert mo.table["power_type"].tolist() == ["sensitivity", "posthoc"]
    assert mo.table["light"].tolist() == ["yellow", "red"]
    assert mo.table["power_id"].tolist() == [1, 2]
    assert mo.summary_text == (
        "We found 2 power analyses. 1 was classified as post-hoc. For 1 we recommend additions."
    )
    assert list(mo.summary_table.columns) == [
        *SUMMARY_COLUMNS,
        "power_studies",
        "power_studies_without",
        "power_none_stated",
    ]
    assert mo.report[0].startswith("You chose to not use an LLM")
    values_table, text = report_tables(mo)
    assert list(values_table.columns) == [
        "power_id",
        "described",
        "power_type",
        "statistical_test",
        "sample_size",
        "sample_size_is",
        "alpha_level",
        "power",
        "effect_size",
        "effect_size_metric",
        "software",
    ]
    assert (
        text["text"]
        .iloc[0]
        .startswith("We conducted a <strong>sensitivity</strong> <strong>power</strong> analysis")
    )


def test_power_types_by_rule(llm_off: None) -> None:
    # the values of R for the same texts (metacheck 0.6.2.30)
    texts = [
        "An a-priori power analysis showed that 50 participants give 80% power.",
        "A sensitivity power analysis showed that 50 participants give 80% power for d = 0.4.",
        "A compromise power analysis balanced alpha and beta for 50 participants.",
        "A post-hoc power analysis showed 45% power.",
        "The retrospective power was 30% for the observed effect size.",
        "An A Posteriori power analysis gave 20% power.",
        "The observed power of the test was 0.25 (small effect).",
        "Power analysis: with 2019 participants we achieve power.",
    ]
    mo = module_run(paragraphs(texts, list(range(len(texts)))), "power")
    by_paragraph = dict(zip(mo.table["paragraph_id"], mo.table["power_type"], strict=True))
    # a compromise analysis has no type that the rules can read, and a year is not a sample size
    assert by_paragraph == {
        0: "apriori",
        1: "sensitivity",
        3: "posthoc",
        4: "posthoc",
        5: "posthoc",
        6: "posthoc",
    }
    assert has(mo, "a post-hoc power analysis")
    highlighted = report_tables(mo)[1]["text"].tolist()
    assert "The <strong>observed power</strong> of the test was 0.25 (small effect)." in highlighted
    assert (
        "An <strong>A Posteriori</strong> <strong>power</strong> analysis gave 20% "
        "<strong>power</strong>." in highlighted
    )


def test_power_duplicate_paragraph_text(llm_off: None) -> None:
    text = "We had 95% power to detect our effect."
    mo = module_run(paragraphs([text, text], [0, 1]), "power")
    tables = report_tables(mo)
    assert tables[0]["power_id"].tolist() == [1, 2]
    assert tables[1]["power_id"].tolist() == ["1;2"]


def test_power_does_not_call_llm_without_candidates(llm_on: None, mock_chat: MockChat) -> None:
    mock_chat(FakeChat())  # any call would fail
    mo = module_run(pc.test_paper(["I love to power pose."]), "power")
    assert mo.traffic_light == "na"
    assert mo.summary_text == "No power analyses were detected."


# -- with LLM (structured) ------------------------------------------------------------


def test_power_llm_false_positive(llm_on: None, mock_chat: MockChat) -> None:
    mock_chat(Classified(structured_lookup({}), NO_POWER))
    mo = module_run(pc.test_paper([MOTH]), "power")
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0
    assert mo.summary_table["power_n"].tolist() == [0]


def test_power_llm_only_some_values(llm_on: None, mock_chat: MockChat) -> None:
    mock_chat(
        Classified(
            structured_lookup(
                {"sample size of 15": [{"power_type": "apriori", "sample_size": 30, "power": 0.8}]}
            )
        )
    )
    mo = module_run(pc.test_paper([PER_GROUP]), "power")
    assert mo.traffic_light == "yellow"  # yellow, not red (#695, point 2)
    assert len(mo.table) == 1
    # the values are text
    assert values(mo.table["sample_size"]) == ["30"]
    assert values(mo.table["power"]) == ["0.8"]
    assert values(mo.table["effect_size"]) == [None]
    assert values(mo.table["alpha_level"]) == [None]
    assert mo.table["complete"].tolist() == [False]


def test_power_llm_two_analyses_in_one_paragraph(llm_on: None, mock_chat: MockChat) -> None:
    # the example from the prompt
    paper = pc.test_paper(
        [
            "An a priori power analysis was conducted to estimate the sample size required to "
            "achieve 80% power to detect a Cohen's d of 0.2 using an unpaired t-test at an alpha "
            "level of 0.05. This required a total sample size of 300 participants. A second a "
            "priori power analysis was conducted to estimate the required sample size for a "
            "secondary outcome. To achieve 80% power to detect a Cohen's f of 0.1 using a "
            "one-way ANOVA, a sample size of 350 was required. The a priori power analyses were "
            "conducted with G*Power."
        ]
    )
    first = {
        **COMPLETE_ANALYSIS,
        "sample_size": 300,
        "effect_size": 0.2,
        "software": "G*Power",
    }
    second = {
        "power_type": "apriori",
        "statistical_test": "1-way ANOVA",
        "sample_size": 350,
        "power": 0.8,
        "effect_size": 0.1,
        "effect_size_metric": "Cohen's f",
        "software": "G*Power",
    }
    mock_chat(Classified(structured_lookup({"A second a priori power analysis": [first, second]})))
    mo = module_run(paper, "power")
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test", "1-way ANOVA"]
    assert values(mo.table["sample_size"]) == ["300", "350"]
    # the alpha level is read by rule as well: the one alpha level of the paragraph holds for each
    # of its power analyses
    assert values(mo.table["alpha_level"]) == ["0.05", "0.05"]
    assert values(mo.table["power"]) == ["0.8", "0.8"]
    assert values(mo.table["effect_size"]) == ["0.2", "0.1"]
    assert mo.table["effect_size_metric"].tolist() == ["Cohen's d", "Cohen's f"]
    assert mo.table["software"].tolist() == ["G*Power", "G*Power"]
    assert mo.table["complete"].tolist() == [True, True]


def test_power_llm_several_sentences_in_one_paragraph(llm_on: None, mock_chat: MockChat) -> None:
    # one call, whose array holds both analyses
    paper = pc.test_paper(
        [
            POWER_TEXT[0],
            "A sensitivity power analysis for an independent samples t-test, conducted using "
            "G*Power, indicated that with 64 participants in each group, and an alpha level of "
            "0.05, power of 0.91 was reached for an effect size of d = 0.5.",
        ]
    )
    sensitivity = {
        **COMPLETE_ANALYSIS,
        "power_type": "sensitivity",
        "power": 0.91,
        "software": "G*Power",
    }
    mock_chat(
        Classified(
            structured_lookup({"pwr.t.test function from pwr": [COMPLETE_ANALYSIS, sensitivity]})
        )
    )
    mo = module_run(paper, "power")
    assert mo.traffic_light == "green"
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test", "unpaired t-test"]
    assert values(mo.table["sample_size"]) == ["128", "128"]
    assert values(mo.table["alpha_level"]) == ["0.05", "0.05"]
    assert values(mo.table["power"]) == ["0.8", "0.91"]
    assert values(mo.table["effect_size"]) == ["0.5", "0.5"]
    assert mo.table["effect_size_metric"].tolist() == ["Cohen's d", "Cohen's d"]
    assert mo.table["software"].tolist() == ["pwr", "G*Power"]
    assert mo.summary_table["power_n"].tolist() == [2]
    assert mo.summary_table["power_complete"].tolist() == [2]


@pytest.mark.parametrize(
    ("n_papers", "model"),
    [
        (1, "groq/llama-3.3-70b-versatile"),
        # each paper's text is its own call
        (2, "groq/llama-3.3-70b-versatile"),
        (2, "ollama/qwen2.5:3b"),
    ],
)
def test_power_llm_incomplete(llm_on: None, mock_chat: MockChat, n_papers: int, model: str) -> None:
    from metacheck.utils import local_options

    apriori = {k: v for k, v in COMPLETE_ANALYSIS.items() if k != "alpha_level"}
    sensitivity = {
        "power_type": "sensitivity",
        "statistical_test": "paired t-test",
        "sample_size": 64,
        "effect_size": 0.5,
        "effect_size_metric": "Cohen's d",
        "software": "G*Power",
    }
    first = "for a Cohen's d = 0.5, and a desired power"
    paper: Any
    if n_papers == 1:
        paper = pc.test_paper(INCOMPLETE_TEXT)
        lookup = {first: [apriori, sensitivity]}
    else:
        paper = pc.PaperList([pc.test_paper([text]) for text in INCOMPLETE_TEXT])
        lookup = {first: [apriori], "paired samples t-test": [sensitivity]}
    mock_chat(Classified(structured_lookup(lookup)))
    with local_options({"metacheck.llm.model": model}):
        mo = module_run(paper, "power")
    assert mo.traffic_light == "yellow"  # yellow, not red (#695, point 2)
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test", "paired t-test"]
    assert values(mo.table["sample_size"]) == ["128", "64"]
    assert values(mo.table["alpha_level"]) == [None, None]
    assert values(mo.table["power"]) == ["0.8", None]
    assert values(mo.table["effect_size"]) == ["0.5", "0.5"]
    assert mo.table["effect_size_metric"].tolist() == ["Cohen's d", "Cohen's d"]
    assert mo.table["software"].tolist() == ["pwr", "G*Power"]
    assert mo.summary_table["power_n"].tolist() == [2 // n_papers] * n_papers
    assert mo.summary_table["power_complete"].tolist() == [0] * n_papers


def test_power_model_attribution_and_no_fallback_notice(llm_on: None, mock_chat: MockChat) -> None:
    mock_chat(Classified(structured_lookup({"64 participants per group": [COMPLETE_ANALYSIS]})))
    mo = module_run(pc.test_paper([SIMPLE]), "power")
    assert len(mo.table) == 1
    assert mo.report[0].startswith(
        "We searched for paragraphs whose wording suggests a power analysis, and used the LLM "
        "model 'groq/llama-3.3-70b-versatile' to check 1 paragraph:"
    )
    assert not has(mo, "prompt-based extraction")


def test_power_asks_the_model_twice(llm_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck.llm import _backend

    asked: list[tuple[bool, str, Any]] = []
    fake = Classified(structured_lookup({"64 participants": [COMPLETE_ANALYSIS]}))

    def complete(model: str, system: str, user: str, type: Any = None, params: Any = None, *a: Any):  # type: ignore[no-untyped-def]
        asked.append((is_classification(system), user, params))
        return fake.complete(model, system, user, type, params, *a)

    monkeypatch.setattr(_backend, "complete", complete)
    module_run(pc.test_paper([SIMPLE]), "power", seed=42)
    (first, question, params), (second, text, params2) = asked
    assert (first, second) == (True, False)
    # the model gets the facts about the manuscript and the heading before the paragraph, and only
    # the paragraph when it reads the values
    assert question.startswith("Facts about the manuscript. Title: Test Paper. p-values: 0.")
    assert "Section heading: Test" in question
    assert question.endswith(SIMPLE)
    assert text == SIMPLE
    assert params["seed"] == params2["seed"] == 42


# -- with LLM (a provider without structured output) -----------------------------------


def test_power_falls_back_to_prompt_fenced_extraction(
    llm_on: None, mock_chat: MockChat, schema_served: Any
) -> None:
    fake = PromptOnly(lambda text: FENCED)
    mock_chat(fake)
    with pytest.warns(UserWarning):
        mo = module_run(pc.test_paper([SIMPLE]), "power")
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test"]
    assert values(mo.table["sample_size"]) == ["128"]
    assert values(mo.table["power"]) == ["0.8"]
    assert has(mo, "prompt-based extraction")
    assert mo.traffic_light == "green"
    assert mo.table["complete"].tolist() == [True]
    # U108: the module's own schema is used, and nothing is downloaded for it
    assert schema_served.calls.call_count == 0
    assert [is_classification(p) for p in fake.prompts] == [True, False]
    assert fake.prompts[1] == _power._PREFACE + "\n\n" + _power.SCHEMA


def test_power_fallback_a_field_no_answer_gives_is_missing(
    llm_on: None, mock_chat: MockChat
) -> None:
    # U108: any_of() skipped a field missing from every answer, which could mark the analysis
    # complete
    answer = (
        '```json\n[{"power_type":"apriori","statistical_test":"unpaired t-test",'
        '"sample_size":128,"effect_size":0.5,"effect_size_metric":"Cohen\'s d"}]\n```'
    )
    fake = PromptOnly(lambda text: answer)
    mock_chat(fake)
    paper = pc.test_paper(
        ["An a priori power analysis indicated 64 participants per group, d = 0.5."]
    )
    with pytest.warns(UserWarning):
        mo = module_run(paper, "power")
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert mo.table["complete"].tolist() == [False]  # alpha, power and software were not given
    assert any('"title": "Power Analyses"' in p for p in fake.prompts)


def test_power_fallback_json_expand_details(llm_on: None, mock_chat: MockChat) -> None:
    # an answer that is no JSON: the paragraph is kept with what the rules read, and reported as
    # not checked; a JSON "text" key does not replace the paragraph
    def chat(text: str) -> str:
        if "a priori" in text:
            return (
                '```json\n[{"text": "x", "power_type":"apriori","sample_size":128, '
                '"power": 0.8}, {"power_type":"posthoc","sample_size":null}]\n```'
            )
        return "not json at all"

    texts = [
        "An a priori power analysis indicated 64 participants per group, d = 0.5, "
        "alpha = .05, power = 80%.",
        "A sensitivity power analysis showed 80% power for d = 0.4.",
    ]
    mock_chat(PromptOnly(chat))
    with pytest.warns(UserWarning):
        mo = module_run(paragraphs(texts, [0, 1]), "power")
    assert mo.table["text"].tolist() == [texts[0], texts[0], texts[1]]
    assert values(mo.table["text.power"]) == ["x", None, None]
    # the rules' type goes before the model's, unless the model gives several analyses
    assert mo.table["power_type"].tolist() == ["apriori", "posthoc", "sensitivity"]
    assert values(mo.table["effect_size"])[2] == "0.4"
    assert mo.summary_table["power_unchecked"].tolist() == [1]
    assert mo.summary_text.endswith("Re-run the check, or check it manually.")
    assert "1 of 2 paragraphs could not be checked by the LLM" in mo.summary_text
    assert mo.report[0].startswith("1 of 2 paragraphs could not be checked by the LLM")


def test_power_reports_failed_llm_check(llm_on: None, mock_chat: MockChat) -> None:
    # neither structured output nor the prompt gets an answer: the check failed, which is not the
    # same as finding nothing
    def refused(text: str) -> Any:
        raise RuntimeError("connection refused")

    mock_chat(PromptOnly(refused, refused))
    with pytest.warns(UserWarning):
        mo = module_run(pc.test_paper([OMITTED]), "power")
    assert len(mo.table) == 0
    assert mo.traffic_light == "na"
    assert "failed to run" in mo.summary_text
    assert "No power analyses were detected" not in mo.summary_text
    assert mo.summary_table["power_n"].tolist() == [0]


def test_power_fallback_mixed_errors(llm_on: None, mock_chat: MockChat) -> None:
    # U108/U19: metacheck's llm() could not bind an errored row with an answer, so a fallback where
    # only some calls fail stopped the module; the paragraph is kept with what the rules read
    def chat(text: str) -> str:
        if "a priori" in text:
            raise RuntimeError("boom")
        return '```json\n[{"power_type":"sensitivity","power":0.8}]\n```'

    paper = paragraphs(
        [
            "An a priori power analysis indicated 64 participants per group, d = 0.5.",
            "A sensitivity power analysis showed 80% power for d = 0.4.",
        ],
        [0, 1],
    )
    mock_chat(PromptOnly(chat))
    with pytest.warns(UserWarning):
        mo = module_run(paper, "power")
    assert sorted(mo.table["power_type"]) == ["apriori", "sensitivity"]
    assert mo.summary_table["power_unchecked"].tolist() == [1]


def test_power_fallback_schema_unreachable(llm_on: None, mock_chat: MockChat) -> None:
    # U108: the bundled schema needs no connection
    mock_chat(PromptOnly(lambda text: FENCED))
    for failure in (
        {"return_value": httpx.Response(404)},
        {"side_effect": httpx.ConnectError("refused")},
    ):
        with respx.mock(assert_all_called=False) as router:
            route = router.get(_power.SCHEMA_URL).mock(**failure)
            with pytest.warns(UserWarning):
                mo = module_run(pc.test_paper([SIMPLE]), "power")
            assert route.call_count == 0
        assert mo.table["power_type"].tolist() == ["apriori"]


# -- with LLM: results that are empty, partial or odd ------------------------------------


def test_power_genuine_negative_result(llm_on: None, mock_chat: MockChat) -> None:
    # not the same as a check that failed
    mock_chat(Classified(structured_lookup({}), NO_POWER))
    paper = paragraphs([MOTH, "Our 30 children have a lot of power to detect a fly."], [0, 1])
    mo = module_run(paper, "power")
    assert len(mo.table) == 0
    assert mo.summary_text == "No power analyses were detected."
    assert mo.traffic_light == "na"
    assert mo.summary_table["power_n"].tolist() == [0]


def test_power_second_question_finds_no_values(llm_on: None, mock_chat: MockChat) -> None:
    # the model says that the paragraphs set out a power analysis, and then reads no values: they
    # are kept with what the rules read
    mock_chat(Classified(structured_lookup({})))
    mo = module_run(paragraphs(POWER_TEXT, [0, 1]), "power")
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert values(mo.table["effect_size"]) == ["0.5", "0.5"]
    assert mo.summary_table["power_unchecked"].tolist() == [0]


def test_power_structured_values_are_text(llm_on: None, mock_chat: MockChat) -> None:
    # the provider's JSON; llm() converts it to the tibble ellmer gives
    analysis = {
        **COMPLETE_ANALYSIS,
        "statistical_test_other": None,
        "sample_size": 64,
        "effect_size_metric_other": None,
        "software": "G*Power",
    }
    mock_chat(Classified(structured_lookup({"power": [analysis]})))
    paper = pc.test_paper(
        [
            "An a priori power analysis using G*Power indicated 64 participants per group were "
            "needed to detect a Cohen's d = 0.5 with 80% power at an alpha level of .05, using an "
            "independent samples t-test."
        ]
    )
    mo = module_run(paper, "power")
    expected = {
        "power_type": "apriori",
        "statistical_test": "unpaired t-test",
        "sample_size": "64",
        "alpha_level": "0.05",
        "power": "0.8",
        "effect_size": "0.5",
        "effect_size_metric": "Cohen's d",
        "software": "G*Power",
    }
    assert mo.table[list(expected)].to_dict("records") == [expected]
    assert mo.table["complete"].tolist() == [True]
    for col in expected:
        assert isinstance(mo.table[col].dtype, pd.StringDtype)


def test_power_structured_omitted_key(llm_on: None, mock_chat: MockChat) -> None:
    # a provider may leave out an optional key instead of giving null
    analysis = {k: v for k, v in COMPLETE_ANALYSIS.items() if k != "alpha_level"}
    analysis["sample_size"] = 30
    mock_chat(Classified(structured_lookup({"power": [analysis]})))
    mo = module_run(pc.test_paper([OMITTED]), "power")
    assert "alpha_level" in mo.table.columns
    assert na(mo.table["alpha_level"].iloc[0])
    assert mo.table["complete"].tolist() == [False]
    assert mo.traffic_light == "yellow"


def test_power_structured_only_some_keys(llm_on: None, mock_chat: MockChat) -> None:
    # the reply names two fields; the table has every field of the schema, and the rules fill in
    # what the paragraph says
    mock_chat(
        Classified(structured_lookup({"power": [{"power_type": "apriori", "sample_size": 30}]}))
    )
    mo = module_run(pc.test_paper([SIMPLE]), "power")
    assert set(_power.LLM_COLS) < set(mo.table.columns)
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test"]
    assert values(mo.table["alpha_level"]) == ["0.05"]
    assert mo.table["software"].tolist() == ["pwr"]
    assert mo.table["complete"].tolist() == [True]
    assert list(mo.summary_table.columns) == [
        *SUMMARY_COLUMNS,
        "power_studies",
        "power_studies_without",
        "power_none_stated",
        "power_unchecked",
    ]


def test_power_structured_partial_failure(llm_on: None, mock_chat: MockChat) -> None:
    def reply(text: str, type: Any) -> Any:
        if "64 participants per group" in text:
            return {"power_analyses": [COMPLETE_ANALYSIS]}
        raise RuntimeError("HTTP 400: json_validate_failed")

    mock_chat(Classified(FakeChat(chat_structured=reply)))
    paper = paragraphs(
        [SIMPLE, "A different paragraph that always errors during structured extraction."],
        [0, 1],
    )
    # the second paragraph is not about power, so it is never sent
    mo = module_run(paper, "power")
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert not has(mo, "prompt-based extraction")
    assert mo.summary_table["power_unchecked"].tolist() == [0]


def test_power_reports_paragraphs_the_llm_could_not_check(
    llm_on: None, mock_chat: MockChat
) -> None:
    # #475: the first paragraph's answer names software the old fixed list lacked; the second
    # paragraph's call fails, as Groq's did
    def reply(text: str, type: Any) -> Any:
        if "paired samples" in text:
            raise RuntimeError("Generated JSON does not match the expected schema")
        return {
            "power_analyses": [
                {
                    **COMPLETE_ANALYSIS,
                    "power_type": "a priori",
                    "statistical_test": "independent samples t-test",
                    "software": "POWSIM v4.1",
                }
            ]
        }

    papers = pc.PaperList(
        [
            pc.test_paper(
                [
                    "We used POWSIM v4.1 to estimate power: with 40 loci, an alpha level of 0.05 "
                    "and Cohen's d = 0.5, an a priori power analysis for an unpaired t-test gave "
                    "80% power with 128 samples."
                ]
            ),
            pc.test_paper(
                [
                    "A sensitivity power analysis for a paired samples t-test indicated that with "
                    "64 participants, an adequate power was reached for an effect size of d = 0.5."
                ]
            ),
        ]
    )
    mock_chat(Classified(FakeChat(chat_structured=reply)))
    with pytest.warns(UserWarning, match="1 of 2 LLM extractions failed"):
        mo = module_run(papers, "power")
    # the wording of the failed paragraph leaves no doubt that it reports a power analysis, so it
    # is kept with what the rules read
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test", "paired t-test"]
    assert values(mo.table["software"]) == ["POWSIM", None]
    assert mo.table["complete"].tolist() == [True, False]
    assert ".error" not in mo.table.columns
    # the failed paragraph is reported, and turns a green result yellow
    assert "1 of 2 paragraphs could not be checked by the LLM" in mo.summary_text
    assert mo.report[0].startswith("1 of 2 paragraphs could not be checked by the LLM")
    assert not has(mo, "prompt-based extraction")
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["power_unchecked"].tolist() == [0, 1]


def test_power_llm_argument(llm_off: None, mock_chat: MockChat) -> None:
    # #894: the argument sets the model for this module only
    from metacheck.llm import llm_use
    from metacheck.report import report_module_run
    from metacheck.utils import local_options

    found = [{"power_type": "apriori", "sample_size": 30, "power": 0.8}]
    mock_chat(Classified(structured_lookup({"sample size of 15": found})))
    paper = pc.test_paper([PER_GROUP])

    # the model is off globally: only llm = True asks it (without it the rules read the number per
    # group; the paragraph gives no alpha level)
    mo = module_run(paper, "power")
    assert mo.table["sample_size"].tolist() == ["15"]
    assert mo.table["sample_size_is"].tolist() == ["per group"]
    assert mo.table["complete"].tolist() == [False]
    with local_options(
        {"metacheck.llm.model": "groq/llama-3.3-70b-versatile", "metacheck.llm.cache": False}
    ):
        mo = module_run(paper, "power", llm=True)
        assert mo.table["sample_size"].tolist() == ["30"]
        assert not llm_use()

        # the model is on globally: llm = False keeps this module from asking it
        with local_options({"metacheck.llm.use": True}):
            mo = module_run(paper, "power", llm=False)
            assert mo.table["sample_size"].tolist() == ["15"]
            assert llm_use()

        # in a series, ethics_check reads the result power made with its own value
        out = report_module_run(paper, ["power", "ethics_check"], args={"power": {"llm": True}})
    assert out["power"].table["sample_size"].tolist() == ["30"]
    assert out["power"].llm is True
    assert out["ethics_check"].llm is False


def test_power_does_not_mutate_input(llm_off: None) -> None:
    paper = pc.demopaper()
    before = paper.text.copy()
    module_run(paper, "power")
    pd.testing.assert_frame_equal(paper.text, before)


def test_read_lines_url(monkeypatch: pytest.MonkeyPatch) -> None:
    with respx.mock() as router:
        router.get("https://example.org/x.json").mock(
            return_value=httpx.Response(200, content=b"a\r\nb\rc\n\nd\n")
        )
        assert _power._read_lines_url("https://example.org/x.json") == "a\nb\nc\n\nd"


def test_power_empty_paperlist(llm_off: None) -> None:
    # U79: R's `summary_table$power_n <- 0` on the 0-row summary table of an
    # empty paper list stops ("replacement has 1 row, data has 0"; parity case
    # power.review.empty_paperlist)
    mo = module_run(pc.PaperList([]), "power")
    assert mo.traffic_light == "na"
    assert mo.summary_text == "No power analyses were detected."
    assert mo.summary_table.columns.tolist() == [
        *SUMMARY_COLUMNS[:3],
        "power_studies",
        "power_studies_without",
        "power_none_stated",
    ]
    assert len(mo.summary_table) == 0


def test_power_paper_without_info(llm_off: None) -> None:
    # U79: paper() has no info row, so paper_id() is empty and R's
    # `summary_table$power_n <- 0` stops ("replacement has 1 row, data has 0")
    paper = pc.paper()
    mo = module_run(paper, "power")
    assert mo.traffic_light == "na"
    assert mo.summary_text == "No power analyses were detected."
    assert mo.summary_table["paper_id"].tolist() == [paper.paper_id]
    assert mo.summary_table["power_n"].tolist() == [0]


def test_power_empty_paper(llm_off: None) -> None:
    paper = pc.test_paper([])
    paper.paper_id = "p1"
    mo = module_run(paper, "power")
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0
    assert mo.summary_table["paper_id"].tolist() == ["p1"]
    assert mo.summary_table["power_n"].tolist() == [0]


# grepl(p, x, ignore.case = TRUE): an ASCII letter matches its ASCII other case, and
# (D29: Unicode simple case folding) U+0130/U+0131 (İ ı), U+212A (Kelvin sign) and
# U+017F (long s) match i, k and s too; R's TRE (towlower/towupper) does not fold them
@pytest.mark.parametrize(
    ("pattern", "text"),
    [
        ("i", "İ"),
        ("I", "ı"),
        ("k", "K"),
        ("s", "ſ"),
        ("[a-z]", "İ"),
        ("[a-z]", "K"),
        ("[A-Z]", "k"),
        ("[[:lower:]]", "A"),
        ("sensitivity", "SENSITIVITY"),
        ("sensitivity", "SENSİTİVİTY"),
        ("a[- ]?priori", "A PRİORİ"),
        ("post[- ]?hoc", "POſT HOC"),
    ],
)
def test_ignore_case_folds_unicode_case_variants(pattern: str, text: str) -> None:
    from metacheck._r import grepl

    assert grepl(pattern, [text], ignore_case=True) == [True]
    assert grepl(pattern, [text]) == [False]


# D29 folds case *simply*: no one-to-many folds (ß ~ ss, ﬁ ~ fi), as in R's TRE and PCRE2
@pytest.mark.parametrize(("pattern", "text"), [("ss", "ß"), ("ß", "SS"), ("fi", "ﬁ")])
@pytest.mark.parametrize("perl", [False, True])
def test_ignore_case_has_no_full_case_folding(pattern: str, text: str, perl: bool) -> None:
    from metacheck._r import grepl

    assert grepl(pattern, [text], ignore_case=True, perl=perl) == [False]


def test_tre_ignore_case_negated_bracket() -> None:
    # R: regmatches(x, gregexpr("[^a-z]+", x, ignore.case = TRUE))
    from metacheck._r import gsub, regextract_all

    x = "T+ participants: M = 0.22 s"
    assert regextract_all("[^a-z]+", [x], ignore_case=True) == [["+ ", ": ", " = 0.22 "]]
    assert gsub("[^]a-]+", "<\\0>", ["a]b-c]]--K"], ignore_case=True) == ["a]<0>-<0>]]--<0>"]


def test_power_highlight_is_case_insensitive(llm_off: None) -> None:
    # D29: İ folds to i, so "A PRİORİ" is highlighted as "a priori" (R does not
    # highlight it; parity case power.review.tricky.tables is marked c_quirk)
    paper = paragraphs(
        ["An A PRİORİ power analysis showed that 50 participants give 80% power.", SIMPLE],
        [1, 2],
        "p1",
    )
    mo = module_run(paper, "power")
    texts = sorted(report_tables(mo)[1]["text"])
    assert texts[0] == (
        "An <strong>A PRİORİ</strong> <strong>power</strong> analysis showed that 50 "
        "participants give 80% <strong>power</strong>."
    )
    assert texts[1].startswith("An <strong>a priori</strong> <strong>power</strong> analysis")
