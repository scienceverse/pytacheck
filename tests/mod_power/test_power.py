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
from tests.mod_power.parity_helpers import paragraphs
from tests.mod_power.support import FakeChat, structured_lookup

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

MockChat = Callable[[Any], None]


def na(x: Any) -> bool:
    return x is None or x is pd.NA or (isinstance(x, float) and math.isnan(x))


def values(s: pd.Series) -> list[Any]:
    return [None if na(v) else v for v in s.tolist()]


def rejects_structured(text: str, type: Any) -> Any:
    raise RuntimeError("HTTP 400: json_validate_failed")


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

    # several power sentences in one paragraph
    paper = pc.test_paper(POWER_TEXT)
    mo = module_run(paper, "power")
    assert mo.traffic_light == "yellow"
    assert len(mo.table) == 1
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert len(mo.summary_table) == 1
    assert mo.summary_table["power_n"].tolist() == [1]
    assert na(mo.summary_table["power_complete"].iloc[0])

    # multiple paragraphs
    mo = module_run(paragraphs(POWER_TEXT, [0, 1]), "power")
    assert mo.traffic_light == "yellow"
    assert len(mo.table) == 2
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.summary_table["power_n"].tolist() == [2]
    assert na(mo.summary_table["power_complete"].iloc[0])

    # multiple papers
    papers = pc.PaperList([pc.test_paper([POWER_TEXT[0]]), pc.test_paper([POWER_TEXT[1]])])
    mo = module_run(papers, "power")
    assert mo.traffic_light == "yellow"
    assert len(mo.table) == 2
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert len(mo.summary_table) == 2
    assert mo.summary_table["power_n"].tolist() == [1, 1]
    assert all(na(v) for v in mo.summary_table["power_complete"])

    # only false positives
    mo = module_run(pc.test_paper([MOTH]), "power")
    assert mo.traffic_light == "yellow"
    assert len(mo.table) == 1
    assert mo.summary_table["power_n"].tolist() == [1]


def test_power_no_llm_output_shape(llm_off: None) -> None:
    mo = module_run(pc.demopaper(), "power")
    assert list(mo.table.columns)[-3:] == ["power_type", "complete", "power_id"]
    assert mo.table["power_type"].tolist() == ["unknown", "sensitivity", "unknown"]
    assert mo.table["power_id"].tolist() == [1, 2, 3]
    assert mo.summary_text == "We detected 3 paragraphs that may contain a power analysis."
    assert list(mo.summary_table.columns) == ["paper_id", "power_n", "power_complete"]
    assert mo.report[0].startswith("No LLM was used")
    info, text = pc.report.blocks.ReportTable, None
    tables = [b.data for b in mo.report if isinstance(b, info)]
    assert list(tables[0].columns) == ["power_id", "power_type"]
    text = tables[1]
    assert (
        text["text"]
        .iloc[1]
        .startswith("We conducted a <strong>sensitivity</strong> <strong>power</strong> analysis")
    )


def test_power_regex_classification(llm_off: None) -> None:
    texts = [
        "An a-priori power analysis showed that 50 participants give 80% power.",
        "A sensitivity power analysis showed that 50 participants give 80% power for d = 0.4.",
        "A compromise power analysis balanced alpha and beta for 50 participants.",
        "A post-hoc power analysis showed 45% power.",
        "The retrospective power was 30% for the observed effect size.",
        "An A Posteriori power analysis gave 20% power.",
        "The observed power of the test was 0.25 (small effect).",
        "Power analysis: with 2019 participants we achieve power.",  # a year is not a number
    ]
    mo = module_run(paragraphs(texts, list(range(len(texts)))), "power")
    # rows come in text_search() order (by the first power word each paragraph matched)
    by_paragraph = dict(zip(mo.table["paragraph_id"], mo.table["power_type"], strict=True))
    assert by_paragraph == {
        0: "apriori",
        1: "sensitivity",
        2: "compromise",
        3: "posthoc",
        4: "posthoc",
        5: "posthoc",
        6: "unknown",
    }
    assert any("classified as 'post-hoc'" in b for b in mo.report if isinstance(b, str))
    tables = [b.data for b in mo.report if isinstance(b, pc.report.blocks.ReportTable)]
    highlighted = tables[1]["text"].tolist()
    assert "The <strong>observed power</strong> of the test was 0.25 (small effect)." in highlighted
    assert (
        "The <strong>retrospective power</strong> was 30% for the observed effect size."
        in highlighted
    )
    assert (
        "An <strong>A Posteriori</strong> <strong>power</strong> analysis gave 20% "
        "<strong>power</strong>." in highlighted
    )


def test_power_duplicate_paragraph_text(llm_off: None) -> None:
    text = "We had 95% power to detect our effect."
    mo = module_run(paragraphs([text, text], [0, 1]), "power")
    tables = [b.data for b in mo.report if isinstance(b, pc.report.blocks.ReportTable)]
    assert tables[0]["power_id"].tolist() == [1, 2]
    assert tables[1]["power_id"].tolist() == ["1;2"]


def test_power_does_not_call_llm_without_candidates(llm_on: None, mock_chat: MockChat) -> None:
    mock_chat(FakeChat())  # any call would fail
    mo = module_run(pc.test_paper(["I love to power pose."]), "power")
    assert mo.traffic_light == "na"
    assert mo.summary_text == "No power analyses were detected."


# -- with LLM (structured) ------------------------------------------------------------


def test_power_with_llm_structured(llm_on: None, mock_chat: MockChat) -> None:
    # only false positives
    mock_chat(structured_lookup({}))
    mo = module_run(pc.test_paper([MOTH]), "power")
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0
    assert mo.summary_table["power_n"].tolist() == [0]

    # only some info
    paper = pc.test_paper(
        [
            "The a priori power analysis determined a sample size of 15 in each group for 80% "
            "power with a medium effect size."
        ]
    )
    mock_chat(
        structured_lookup(
            {
                "sample size of 15": {
                    "power_analyses": [{"power_type": "apriori", "sample_size": 30, "power": 0.8}]
                }
            }
        )
    )
    mo = module_run(paper, "power")
    assert mo.traffic_light == "yellow"
    assert len(mo.table) == 1
    assert values(mo.table["sample_size"]) == [30]
    assert values(mo.table["power"]) == [0.8]
    assert values(mo.table["effect_size"]) == [None]
    assert values(mo.table["alpha_level"]) == [None]
    assert mo.table["complete"].tolist() == [False]

    # the example from the prompt: two power analyses in one paragraph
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
    mock_chat(
        structured_lookup(
            {
                "A second a priori power analysis": {
                    "power_analyses": [
                        {
                            "power_type": "apriori",
                            "statistical_test": "unpaired t-test",
                            "sample_size": 300,
                            "alpha_level": 0.05,
                            "power": 0.8,
                            "effect_size": 0.2,
                            "effect_size_metric": "Cohen's d",
                            "software": "G*Power",
                        },
                        {
                            "power_type": "apriori",
                            "statistical_test": "1-way ANOVA",
                            "sample_size": 350,
                            "power": 0.8,
                            "effect_size": 0.1,
                            "effect_size_metric": "Cohen's f",
                            "software": "G*Power",
                        },
                    ]
                }
            }
        )
    )
    mo = module_run(paper, "power")
    assert mo.traffic_light == "yellow"
    assert len(mo.table) == 2
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test", "1-way ANOVA"]
    assert values(mo.table["sample_size"]) == [300, 350]
    assert values(mo.table["alpha_level"]) == [0.05, None]
    assert values(mo.table["power"]) == [0.8, 0.8]
    assert values(mo.table["effect_size"]) == [0.2, 0.1]
    assert mo.table["effect_size_metric"].tolist() == ["Cohen's d", "Cohen's f"]
    assert mo.table["software"].tolist() == ["G*Power", "G*Power"]
    assert mo.table["complete"].tolist() == [True, False]

    # no relevant text
    mo = module_run(pc.test_paper(["I love to power pose."]), "power")
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0
    assert mo.summary_table["power_n"].tolist() == [0]
    assert na(mo.summary_table["power_complete"].iloc[0])

    # several power sentences in one paragraph: one call, two analyses
    power_text = [
        POWER_TEXT[0],
        "A sensitivity power analysis for an independent samples t-test, conducted using "
        "G*Power, indicated that with 64 participants in each group, and an alpha level of 0.05, "
        "power of 0.91 was reached for an effect size of d = 0.5.",
    ]
    mock_chat(
        structured_lookup(
            {
                "pwr.t.test function from pwr": {
                    "power_analyses": [
                        {**COMPLETE_ANALYSIS},
                        {
                            **COMPLETE_ANALYSIS,
                            "power_type": "sensitivity",
                            "power": 0.91,
                            "software": "G*Power",
                        },
                    ]
                }
            }
        )
    )
    mo = module_run(pc.test_paper(power_text), "power")
    assert mo.traffic_light == "green"
    assert len(mo.table) == 2
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test", "unpaired t-test"]
    assert values(mo.table["sample_size"]) == [128, 128]
    assert values(mo.table["alpha_level"]) == [0.05, 0.05]
    assert values(mo.table["power"]) == [0.8, 0.91]
    assert values(mo.table["effect_size"]) == [0.5, 0.5]
    assert mo.table["effect_size_metric"].tolist() == ["Cohen's d", "Cohen's d"]
    assert mo.table["software"].tolist() == ["pwr", "G*Power"]
    assert mo.summary_table["power_n"].tolist() == [2]
    assert mo.summary_table["power_complete"].tolist() == [2]
    assert "All essential information could be detected." in mo.report

    # incomplete power
    power_text = [
        "An a priori power analysis for an independent samples t-test, conducted using the "
        "pwr.t.test function from pwr (Champely, 2020), indicated that for a Cohen's d = 0.5, "
        "and a desired power level of 80% required at least 64 participants in each group.",
        "A sensitivity power analysis for a paired samples t-test, conducted using G-Power, "
        "indicated that with 64 participants, an adequate power was reached for an effect size "
        "of d = 0.5.",
    ]
    apriori_incomplete = {
        "power_type": "apriori",
        "statistical_test": "unpaired t-test",
        "sample_size": 128,
        "power": 0.8,
        "effect_size": 0.5,
        "effect_size_metric": "Cohen's d",
        "software": "pwr",
    }
    sensitivity_incomplete = {
        "power_type": "sensitivity",
        "statistical_test": "paired t-test",
        "sample_size": 64,
        "effect_size": 0.5,
        "effect_size_metric": "Cohen's d",
        "software": "G*Power",
    }
    mock_chat(
        structured_lookup(
            {
                "for a Cohen's d = 0.5, and a desired power": {
                    "power_analyses": [apriori_incomplete, sensitivity_incomplete]
                }
            }
        )
    )
    mo = module_run(pc.test_paper(power_text), "power")

    def check_incomplete(mo: Any, n_papers: int) -> None:
        assert mo.traffic_light == "yellow"
        assert len(mo.table) == 2
        assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
        assert mo.table["statistical_test"].tolist() == ["unpaired t-test", "paired t-test"]
        assert values(mo.table["sample_size"]) == [128, 64]
        assert values(mo.table["alpha_level"]) == [None, None]
        assert values(mo.table["power"]) == [0.8, None]
        assert values(mo.table["effect_size"]) == [0.5, 0.5]
        assert mo.table["effect_size_metric"].tolist() == ["Cohen's d", "Cohen's d"]
        assert mo.table["software"].tolist() == ["pwr", "G*Power"]
        assert len(mo.summary_table) == n_papers
        assert mo.summary_table["power_n"].tolist() == [2 // n_papers] * n_papers
        assert mo.summary_table["power_complete"].tolist() == [0] * n_papers

    check_incomplete(mo, 1)

    # multiple papers: each paper's text is its own call
    papers = pc.PaperList([pc.test_paper([power_text[0]]), pc.test_paper([power_text[1]])])
    mock_chat(
        structured_lookup(
            {
                "for a Cohen's d = 0.5, and a desired power": {
                    "power_analyses": [apriori_incomplete]
                },
                "paired samples t-test": {"power_analyses": [sensitivity_incomplete]},
            }
        )
    )
    check_incomplete(module_run(papers, "power"), 2)


def test_power_model_attribution_and_no_fallback_notice(llm_on: None, mock_chat: MockChat) -> None:
    from metacheck.llm import llm_model
    from metacheck.utils import local_options

    test_model = "groq/llama-3.3-70b-versatile"
    with local_options({"metacheck.llm.model": test_model}):
        assert llm_model() == test_model
        mock_chat(
            structured_lookup(
                {"64 participants per group": {"power_analyses": [COMPLETE_ANALYSIS]}}
            )
        )
        mo = module_run(pc.test_paper([SIMPLE]), "power")
    assert len(mo.table) == 1
    prose = [b for b in mo.report if isinstance(b, str)]
    assert any(test_model in b for b in prose)
    assert not any("prompt-based extraction" in b for b in prose)
    assert prose[0] == (
        f"We used the LLM model '{test_model}' to check the contents of 1 paragraph that "
        "contained words suggesting they might contain power analyses."
    )


def test_power_falls_back_to_prompt_fenced_extraction(
    llm_on: None, mock_chat: MockChat, schema_served: Any
) -> None:
    mock_chat(FakeChat(chat_structured=rejects_structured, chat=lambda text: FENCED))
    with pytest.warns(UserWarning):
        mo = module_run(pc.test_paper([SIMPLE]), "power")
    assert len(mo.table) == 1
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test"]
    assert values(mo.table["sample_size"]) == [128]
    assert values(mo.table["power"]) == [0.8]
    assert any("prompt-based extraction" in b for b in mo.report if isinstance(b, str))
    # R: the table keeps llm()'s answer column; everything was extracted -> green
    assert "answer" in mo.table.columns
    assert mo.traffic_light == "green"
    assert mo.table["complete"].tolist() == [True]
    # U108: the bundled schema is used; metacheck downloads it with readLines()
    assert schema_served.calls.call_count == 0


def test_power_fallback_prompt_includes_schema(
    llm_on: None, monkeypatch: pytest.MonkeyPatch, schema_served: Any
) -> None:
    from metacheck.llm import _backend

    prompts: list[str] = []
    fake = FakeChat(chat_structured=rejects_structured, chat=lambda text: FENCED)

    def complete(model: str, system: str, user: str, *args: Any, **kwargs: Any) -> Any:
        prompts.append(system)
        return fake.complete(model, system, user, *args, **kwargs)

    monkeypatch.setattr(_backend, "complete", complete)
    with pytest.warns(UserWarning):
        module_run(pc.test_paper([SIMPLE]), "power")
    assert prompts[0] == _power._STRUCTURED_PROMPT
    assert prompts[-1] == _power._PREFACE + "\n\n" + _power.SCHEMA


def test_power_fallback_json_expand_details(
    llm_on: None, mock_chat: MockChat, schema_served: Any
) -> None:
    # R (mocked ellmer::chat): "none" rows and unparsable answers are dropped; a JSON
    # "text" key collides with the paragraph text and becomes "text.power"
    def chat(text: str) -> str:
        if "a priori" in text:
            return (
                '```json\n[{"text": "x", "power_type":"apriori","sample_size":128, '
                '"power": 0.8}, {"power_type":"posthoc","sample_size":null}]\n```'
            )
        if "sensitivity" in text:
            return "not json at all"
        return '```json\n[{"power_type":"none"}]\n```'

    paper = paragraphs(
        [
            "An a priori power analysis indicated 64 participants per group, d = 0.5, "
            "alpha = .05, power = 80%.",
            "A sensitivity power analysis showed 80% power for d = 0.4.",
            "We did not run a power analysis but had 90% power in 2 studies.",
        ],
        [0, 1, 2],
    )
    mock_chat(FakeChat(chat_structured=rejects_structured, chat=chat))
    with pytest.warns(UserWarning):
        mo = module_run(paper, "power")
    # U108: every field is a column (NA when no reply gave it); metacheck's any_of()
    # skips missing fields, so the first analysis counted as complete. The "other"
    # columns follow the canonicalised ones (metacheck 0.4).
    # after the text table's own columns (with section_type since metacheck 0.5.2)
    cols = list(mo.table.columns)
    assert cols[:10] == [
        "text",
        "text_id",
        "paragraph_id",
        "section_id",
        "page_number",
        "formatted",
        "kind",
        "paper_id",
        "header",
        "section_type",
    ]
    assert cols[10:] == [
        "answer",
        "text.power",
        "power_type",
        "sample_size",
        "power",
        "error",
        "statistical_test",
        "alpha_level",
        "effect_size",
        "effect_size_metric",
        "software",
        "complete",
        "statistical_test_other",
        "effect_size_metric_other",
        "software_other",
        "power_id",
    ]
    assert mo.table["power_type"].tolist() == ["apriori", "posthoc"]
    assert values(mo.table["text.power"]) == ["x", None]
    assert mo.table["complete"].tolist() == [False, False]
    assert mo.traffic_light == "yellow"
    # the unparsable reply is reported as unchecked (#475)
    assert mo.summary_text == (
        "We detected 2 potential power analyses. 1 of 3 paragraphs could not be checked by "
        "the LLM, so power analyses in it are not counted. Re-run the check, or check it manually."
    )
    assert list(mo.summary_table.columns) == [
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
        "power_unchecked",
    ]
    assert mo.summary_table.iloc[0, 1:].tolist() == [2, 0, 0, 1, 0, 1, 0, 0, 0, 1]
    prose = [b for b in mo.report if isinstance(b, str)]
    assert prose[0].startswith("1 of 3 paragraphs could not be checked by the LLM")
    assert prose[1].startswith(
        "We used the LLM model 'groq/llama-3.3-70b-versatile' to check the contents of 3 paragraphs"
    )
    assert (
        "Some essential information could not be detected: statistical_test, sample_size, "
        "alpha_level, power, effect_size, effect_size_metric, software"
    ) in prose
    assert any("classified as 'post-hoc'" in b for b in prose)


def test_power_reports_failed_llm_check(
    llm_on: None, mock_chat: MockChat, schema_served: Any
) -> None:
    def refused(text: str) -> str:
        raise RuntimeError("connection refused")

    mock_chat(FakeChat(chat_structured=rejects_structured, chat=refused))
    paper = pc.test_paper(
        [
            "An a priori power analysis determined a sample size of 30 for 80% power with a "
            "medium effect size, using an unpaired t-test, run with pwr."
        ]
    )
    with pytest.warns(UserWarning):
        mo = module_run(paper, "power")
    assert len(mo.table) == 0
    assert mo.traffic_light == "na"
    assert "failed to run" in mo.summary_text
    assert "No power analyses were detected" not in mo.summary_text
    # R: the empty table keeps llm()'s and json_expand()'s error columns (U108: and
    # has every extracted field)
    assert list(mo.table.columns)[-16:] == [
        "answer",
        "error",
        "error_msg",
        "error.power",
        "power_type",
        "statistical_test",
        "sample_size",
        "alpha_level",
        "power",
        "effect_size",
        "effect_size_metric",
        "software",
        "complete",
        "statistical_test_other",
        "effect_size_metric_other",
        "software_other",
    ]
    assert mo.summary_table["power_n"].tolist() == [0]


def test_power_fallback_mixed_errors_drop_the_failed_row(
    llm_on: None, mock_chat: MockChat, schema_served: Any
) -> None:
    # U108/U19: metacheck's llm() cannot bind an errored row (answer = NA) with an
    # ellmer_output answer ("Can't combine ..."), so a fallback where only some
    # calls fail stops the module; pytacheck drops the failed row
    def chat(text: str) -> str:
        if "a priori" in text:
            raise RuntimeError("boom")
        return '```json\n[{"power_type":"unknown"}]\n```'

    paper = paragraphs(
        [
            "An a priori power analysis indicated 64 participants per group, d = 0.5.",
            "A sensitivity power analysis showed 80% power for d = 0.4.",
        ],
        [0, 1],
    )
    mock_chat(FakeChat(chat_structured=rejects_structured, chat=chat))
    with pytest.warns(UserWarning):
        mo = module_run(paper, "power")
    assert mo.table["power_type"].tolist() == ["unknown"]


def test_power_fallback_schema_unreachable(llm_on: None, mock_chat: MockChat) -> None:
    # U108: metacheck's readLines() of the schema URL errors offline, so the module
    # errors; the bundled schema needs no connection
    mock_chat(FakeChat(chat_structured=rejects_structured, chat=lambda text: FENCED))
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


def test_power_genuine_negative_result(llm_on: None, mock_chat: MockChat) -> None:
    mock_chat(FakeChat(chat_structured=lambda text, type: {"power_analyses": []}))
    mo = module_run(pc.test_paper([MOTH]), "power")
    assert len(mo.table) == 0
    assert mo.summary_text == "No power analyses were detected."
    assert mo.traffic_light == "na"
    assert mo.summary_table["power_n"].tolist() == [0]


def test_power_empty_result_across_all_paragraphs(llm_on: None, mock_chat: MockChat) -> None:
    mock_chat(FakeChat(chat_structured=lambda text, type: {"power_analyses": []}))
    paper = paragraphs(
        [
            "An a priori power analysis indicated 64 participants per group, d = 0.5.",
            "A sensitivity power analysis showed 80% power for d = 0.4.",
        ],
        [0, 1],
    )
    mo = module_run(paper, "power")
    assert mo.traffic_light == "na"
    assert len(mo.table) == 0
    assert mo.summary_table["power_n"].tolist() == [0]
    # R: every llm_cols column is in the empty table (the schema's columns, in its order)
    columns = [c for c in mo.table.columns if c in (*_power.LLM_COLS, "complete")]
    assert columns == [*_power.LLM_COLS, "complete"]


def test_power_structured_tibble_shape(llm_on: None, mock_chat: MockChat) -> None:
    # the provider's JSON; llm() converts it to the tibble ellmer gives (enums as factors)
    reply = {
        "power_analyses": [
            {
                "power_type": "apriori",
                "statistical_test": "unpaired t-test",
                "statistical_test_other": None,
                "sample_size": 64,
                "alpha_level": 0.05,
                "power": 0.8,
                "effect_size": 0.5,
                "effect_size_metric": "Cohen's d",
                "effect_size_metric_other": None,
                "software": "G*Power",
            }
        ]
    }
    mock_chat(FakeChat(chat_structured=lambda text, type: reply))
    paper = pc.test_paper(
        [
            "An a priori power analysis using G*Power indicated 64 participants per group were "
            "needed to detect a Cohen's d = 0.5 with 80% power at an alpha level of .05, using an "
            "independent samples t-test."
        ]
    )
    mo = module_run(paper, "power")
    assert len(mo.table) == 1
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test"]
    assert values(mo.table["sample_size"]) == [64]
    assert values(mo.table["alpha_level"]) == [0.05]
    assert values(mo.table["power"]) == [0.8]
    assert values(mo.table["effect_size"]) == [0.5]
    assert mo.table["effect_size_metric"].tolist() == ["Cohen's d"]
    assert mo.table["software"].tolist() == ["G*Power"]
    assert mo.table["complete"].tolist() == [True]
    # enum-typed columns come back as plain character, not factor
    for col in ("power_type", "statistical_test", "effect_size_metric", "software"):
        assert isinstance(mo.table[col].dtype, pd.StringDtype)
    assert mo.traffic_light == "green"


def test_power_structured_omitted_key(llm_on: None, mock_chat: MockChat) -> None:
    analysis = {k: v for k, v in COMPLETE_ANALYSIS.items() if k != "alpha_level"}
    analysis["sample_size"] = 30
    mock_chat(FakeChat(chat_structured=lambda text, type: {"power_analyses": [analysis]}))
    paper = pc.test_paper(
        [
            "An a priori power analysis determined a sample size of 30 for 80% power with a "
            "medium effect size, using an unpaired t-test, run with pwr."
        ]
    )
    mo = module_run(paper, "power")
    assert "alpha_level" in mo.table.columns
    assert na(mo.table["alpha_level"].iloc[0])
    assert mo.table["complete"].tolist() == [False]
    assert mo.traffic_light == "yellow"


def test_power_structured_only_some_keys(llm_on: None, mock_chat: MockChat) -> None:
    # the reply names two fields; the table has every field of the schema (a missing one is NA),
    # in the schema's order, and the report lists the missing llm_cols in llm_cols order
    mock_chat(
        FakeChat(
            chat_structured=lambda text, type: {
                "power_analyses": [{"power_type": "apriori", "sample_size": 30}]
            }
        )
    )
    mo = module_run(pc.test_paper([SIMPLE]), "power")
    # after the text table's own columns (with section_type since metacheck 0.5.2)
    cols = list(mo.table.columns)
    assert cols[:10] == [
        "text",
        "text_id",
        "paragraph_id",
        "section_id",
        "page_number",
        "formatted",
        "kind",
        "paper_id",
        "header",
        "section_type",
    ]
    assert cols[10:] == [
        "power_type",
        "statistical_test",
        "sample_size",
        "alpha_level",
        "power",
        "effect_size",
        "effect_size_metric",
        "software",
        "statistical_test_other",
        "effect_size_metric_other",
        "software_other",
        "complete",
        "power_id",
    ]
    assert (
        "Some essential information could not be detected: statistical_test, alpha_level, "
        "power, effect_size, effect_size_metric, software"
    ) in mo.report
    assert mo.summary_table.iloc[0, 1:].tolist() == [
        1,
        0,
        0,
        1,
        0,
        0,
        0,
        0,
        0,
        0,
    ]  # power_unchecked: 0


def test_power_structured_partial_failure(llm_on: None, mock_chat: MockChat) -> None:
    def reply(text: str, type: Any) -> Any:
        if "64 participants per group" in text:
            return {"power_analyses": [COMPLETE_ANALYSIS]}
        raise RuntimeError("HTTP 400: json_validate_failed")

    mock_chat(FakeChat(chat_structured=reply))
    paper = paragraphs(
        [SIMPLE, "A different paragraph that always errors during structured extraction."],
        [0, 1],
    )
    # (as in R, the second paragraph has no number, so it is never sent)
    mo = module_run(paper, "power")
    assert len(mo.table) == 1
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert not any("prompt-based extraction" in b for b in mo.report if isinstance(b, str))

    # a failing paragraph that is sent: its row is dropped, the others are kept
    paper = paragraphs(
        [
            SIMPLE,
            "A sensitivity power analysis showed 80% power for d = 0.4 with 100 participants, "
            "but this paragraph always errors during structured extraction.",
        ],
        [0, 1],
    )
    with pytest.warns(UserWarning, match="1 of 2 LLM extractions failed"):
        mo = module_run(paper, "power")
    assert len(mo.table) == 1
    assert mo.table["power_type"].tolist() == ["apriori"]
    assert ".error" not in mo.table.columns
    # the paragraph that failed is reported, not dropped without a word (#475)
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["power_unchecked"].tolist() == [1]
    assert "1 of 2 paragraphs could not be checked by the LLM" in mo.summary_text
    prose = [b for b in mo.report if isinstance(b, str)]
    assert prose[0].startswith("1 of 2 paragraphs could not be checked by the LLM")
    assert any("2 paragraphs" in b for b in prose)
    assert not any("prompt-based extraction" in b for b in prose)


def test_power_with_ollama_structured(llm_on: None, mock_chat: MockChat) -> None:
    power_text = [
        "An a priori power analysis for an independent samples t-test, conducted using the "
        "pwr.t.test function from pwr (Champely, 2020), indicated that for a Cohen's d = 0.5, "
        "and a desired power level of 80% required at least 64 participants in each group.",
        "A sensitivity power analysis for a paired samples t-test, conducted using G-Power, "
        "indicated that with 64 participants, an adequate power was reached for an effect size "
        "of d = 0.5.",
    ]
    papers = pc.PaperList([pc.test_paper([power_text[0]]), pc.test_paper([power_text[1]])])
    mock_chat(
        structured_lookup(
            {
                "for a Cohen's d = 0.5, and a desired power": {
                    "power_analyses": [
                        {
                            "power_type": "apriori",
                            "statistical_test": "unpaired t-test",
                            "sample_size": 128,
                            "power": 0.8,
                            "effect_size": 0.5,
                            "effect_size_metric": "Cohen's d",
                            "software": "pwr",
                        }
                    ]
                },
                "paired samples t-test": {
                    "power_analyses": [
                        {
                            "power_type": "sensitivity",
                            "statistical_test": "paired t-test",
                            "sample_size": 64,
                            "effect_size": 0.5,
                            "effect_size_metric": "Cohen's d",
                            "software": "G*Power",
                        }
                    ]
                },
            }
        )
    )
    from metacheck.utils import local_options

    with local_options({"metacheck.llm.model": "ollama/qwen2.5:3b"}):
        mo = module_run(papers, "power")
    assert mo.traffic_light == "yellow"
    assert len(mo.table) == 2
    assert mo.table["power_type"].tolist() == ["apriori", "sensitivity"]
    assert mo.table["statistical_test"].tolist() == ["unpaired t-test", "paired t-test"]
    assert values(mo.table["sample_size"]) == [128, 64]
    assert values(mo.table["alpha_level"]) == [None, None]
    assert values(mo.table["power"]) == [0.8, None]
    assert values(mo.table["effect_size"]) == [0.5, 0.5]
    assert mo.table["effect_size_metric"].tolist() == ["Cohen's d", "Cohen's d"]
    assert mo.table["software"].tolist() == ["pwr", "G*Power"]
    assert len(mo.summary_table) == 2
    assert mo.summary_table["power_n"].tolist() == [1, 1]
    assert mo.summary_table["power_complete"].tolist() == [0, 0]


def test_power_seed_is_sent(llm_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck.llm import _backend

    seen: list[Any] = []
    fake = FakeChat(chat_structured=lambda text, type: {"power_analyses": []})

    def complete(
        model: str,
        system: str,
        user: str,
        type: Any = None,
        params: Any = None,
        api_args: Any = None,
    ) -> Any:
        seen.append(params)
        return fake.complete(model, system, user, type, params, api_args)

    monkeypatch.setattr(_backend, "complete", complete)
    module_run(pc.test_paper([SIMPLE]), "power", seed=42)
    assert seen[0]["seed"] == 42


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
    assert mo.summary_table.columns.tolist() == ["paper_id", "power_n", "power_complete"]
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
        ["An A PRİORİ power analysis required 50 participants.", SIMPLE], [1, 2], "p1"
    )
    mo = module_run(paper, "power")
    texts = [b.data for b in mo.report if hasattr(b, "data")][1]["text"].tolist()
    assert texts[0] == (
        "An <strong>A PRİORİ</strong> <strong>power</strong> analysis required 50 participants."
    )
    assert texts[1].startswith("An <strong>a priori</strong> <strong>power</strong> analysis")


def test_help_text_without_metacheck_typos() -> None:
    # U83: metacheck's help says "uses uses" and "LMM" for LLM
    info = pc.module_info("power")
    assert "This module uses regular expressions" in info.description
    assert "large language model (LLM)" in info.description
    assert "uses uses" not in info.description
    assert "LMM" not in info.description and "LMM" not in info.details
