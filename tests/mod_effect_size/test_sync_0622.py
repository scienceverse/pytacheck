"""Changes of metacheck 0.6.1.24 to 0.6.2.30 in stat_effect_size (#957, #995)."""

from __future__ import annotations

import pytest

import metacheck as pc
from metacheck.report.blocks import ReportTable
from tests.mod_p_values.report_tables import _blocks as flatten

NO_TEST = [
    "All other zones combined had a median R t <1 in every week.",
    "The estimate was R t = 1.35 in week 3.",
    "The estimate was R t = 0.64 (95% CrI 0.54-0.77).",
    "Reliability was good (\u03b1 = .84, \u03c9 t = .85) in the sample.",
    "The scales were reliable, \u03a9 t = .74 and \u03a9\u00a0t = .71, respectively.",
    "Power was higher in this group (M t = -.31, 95% CI = [-.40, -.22]).",
    "The logarithm fell in both years (r t = \u22120.41 and r t = \u22120.38).",
    "The carrying capacity was set at N t = 1,000.",
]
IS_TEST = [
    "The groups did not differ, t < 1.",
    "The groups differed, t = 2.31.",
    "The groups differed in condition B t = 2.31, p = .03.",
    "The groups differed in condition B t = 2.31, df = 26, p = .03.",
    "One station showed an increase (L t = \u22126.6, p adj = .0003).",
    "The groups differed in condition B t(26) = 2.31.",
    "The groups differed, Student's t = 2.31.",
    "The groups differed, Welch\u2019s t = 2.31.",
    "The groups differed, Student s t = 2.31.",
    "Latency had no influence (LMM t = 0.99, N = 15).",
    "It differed at 20 \u03bcm t = -8.19.",
]


def _run(*text: str) -> pc.ModuleOutput:
    return pc.module_run(pc.test_paper(list(text)), "stat_effect_size")


def test_the_subscript_t_of_another_symbol_is_no_t_test() -> None:
    mo = _run(*NO_TEST)
    assert len(mo.table) == 0
    assert mo.traffic_light == "na"
    assert _run(*IS_TEST).table["text_id"].tolist() == list(range(1, len(IS_TEST) + 1))


def test_a_real_test_beside_a_subscript_t_stays() -> None:
    # also with the same value, or a value that begins with the same digits
    table = _run(
        "With \u03c9 t = .85, the groups differed, t = 2.31.",
        "With \u03c9 t = .8, the groups differed, t = .85.",
    ).table
    assert table["test_text"].tolist() == ["t = 2.31", "t = .85"]
    assert len(_run("With \u03c9 t = .85, the groups differed, t = .85.").table) > 0


@pytest.mark.parametrize("words", [80, 400])
def test_a_test_without_an_effect_size_is_shown_when_its_sentence_is_long(words: int) -> None:
    mo = _run("The groups " + "word " * words + "differed, t(38) = 2.35, p = .024.")
    (missing,) = [
        block.data
        for block in flatten(mo.report)
        if isinstance(block, ReportTable) and list(block.data.columns)[-1] == "Sentence"
    ]
    assert list(missing.columns) == ["Reported Test", "Sentence"]
    assert "t(38) = 2.35" in missing["Reported Test"].iloc[0] + missing["Sentence"].iloc[0]
