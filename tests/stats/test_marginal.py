"""Port of the marginal test of metacheck's tests/testthat/test-module-stat.R (#695, point 9)."""

from __future__ import annotations

import metacheck as pc
from metacheck.module import module_run


def test_marginal_significan_close_after_the_trigger_word() -> None:
    txt = [
        "It was marginally non-significant (p = .07).",
        "A trend-level significance was found.",
        "Results approached conventional levels of significance.",
        "This approach is a significant contribution.",
        "The trend was significant.",
        "There was almost no significant change.",
        "The margins had significantly more cover.",
    ]
    found = module_run(pc.test_paper(txt), "marginal").table["text"].tolist()
    assert found == txt[:3]


def test_marginal_forms_and_exclusions() -> None:
    txt = [
        "The effect was marginally statistically significant.",
        "A submarginal significance was seen.",
        "The result bordered on significance.",
        "Scores trended towards significance.",
        "It approaches significance tests.",
        "Almost reaching significance, the effect was small.",
    ]
    found = module_run(pc.test_paper(txt), "marginal").table["text"].tolist()
    assert found == [txt[0], txt[2], txt[3], txt[5]]


OTHER_TERMS = [
    "The effect was close to significance.",
    "The effect just missed significance.",
    "This was not quite significant.",
    "The effect was on the verge of significance.",
    "We found two (marginally) significant effects.",
    "There was a non-significant trend towards more errors.",
    "There was a (non-significant) trend towards more errors.",
    "There was a non-significant tendency to make more errors.",
    "The effect approached, but did not reach, significance.",
    "The effect approaches conventional levels of significance.",
    "The effect neared significance.",
    "The effect was just not significant.",
    "Age was marginally associated with accuracy.",
    "There was a marginal three-way interaction.",
    "The interaction between age and group was only marginal.",
]
# the first p-value after the term is from .05 to .10
WITH_P = [
    "There was a marginal effect of age, F(1, 30) = 3.20, p = .07.",
    "Women scored marginally higher, t(40) = 1.80, p < .10.",
    "There was a trend towards more errors, p = 0.051.",
    "Women tended to score higher, p = .08.",
    "Women tended (p = .08) to score higher.",
    "Only a statistical trend was found, p = .08.",
    "The interaction was trending, p = .06.",
    "The effect missed significance, p = .06.",
]
# reported as not significant, no p-value, another one, or first another one; what was measured,
# a tested trend, a note about symbols, a p-value in the next sentence of a caption
NOT_MARGINAL = [
    "The effect fell short of significance (p = .06).",
    "The effect was not significant (p = .06).",
    "The marginal effect of income was large.",
    "There was a marginal effect of age, p = .012.",
    "There was a marginal effect of age, p < .05.",
    "Women tended to score higher, p = .03.",
    "The effect missed significance, p = .40.",
    "The marginal effect of income is 0.4, p < .001, and that of age 0.1, p = .07.",
    "There was a marginal effect, F(1, 3) = 2.00, \u03b7\u00b2 p = 0.06, p = .20.",
    "The marginal means differed, p = .06.",
    "The average marginal effects differed, p = .06.",
    "The groups differed in their tendency to share news, p = .06.",
    "The linear trend was tested, p = .06.",
    "The table shows marginal effects. * p < .10, ** p < .05.",
    "Figure 1 shows the marginal effects of income. Age was not significant, p = .06.",
]
RED = [
    "The effect was marginally significant (p = .065).",
    "The effect was marginally significant, p < .10.",
    "The effect approached significance, p = 0.05.",
    "The effect approached significance, p \u2264 .10.",
    "With a p-value of .08, age was marginally significant.",
]
YELLOW = [
    "The effect was marginally significant.",
    "The effect approached significance (p = 0.34).",
    "The effect was marginally significant, p < .05.",
    "The effect was marginally significant, p = .012.",
    "The effect was marginally significant, p = .105.",
]


def _run(*text: str) -> tuple[pc.ModuleOutput, str]:
    mo = module_run(pc.test_paper(list(text)), "marginal")
    return mo, str(mo.report)


def test_marginal_other_terms_and_terms_that_need_a_p_value() -> None:
    found = [*OTHER_TERMS, *WITH_P]
    assert _run(*found, *NOT_MARGINAL)[0].table["text"].tolist() == found


def test_marginal_flags() -> None:
    mo, report = _run(*RED)
    assert mo.table["flag"].tolist() == ["red"] * 5
    assert mo.traffic_light == "red"
    assert "98% of such sentences" in report
    assert "Please check them" not in report

    mo, report = _run(*YELLOW)
    assert mo.table["flag"].tolist() == ["yellow"] * 5
    assert mo.traffic_light == "yellow"
    assert "5 sentences" in mo.summary_text
    assert "88% of such sentences" in report
    assert "98% of such sentences" not in report

    # both: red, with each group under its own text
    mo, report = _run(YELLOW[0], RED[0])
    assert mo.table["flag"].tolist() == ["yellow", "red"]
    assert mo.traffic_light == "red"
    assert report.index("98% of such sentences") < report.index("88% of such sentences")
    # every outcome says that the check can be wrong, with the validation result
    assert report.count("can be wrong") == 2
    assert "96% of" in _run("This effect is absent.")[1].split("can be wrong")[1]
