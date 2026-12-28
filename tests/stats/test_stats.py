"""Port of metacheck's tests/testthat/test-stats.R and the stat_check tests of test-module-stat.R."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.stats import stats
from metacheck.stats.statcheck import VAR_RAW

STATCHECK_COLUMNS = [
    "test_type",
    "df1",
    "df2",
    "test_comp",
    "test_value",
    "p_comp",
    "reported_p",
    "computed_p",
    "raw",
    "error",
    "decision_error",
    "one_tailed_in_txt",
    "apa_factor",
]


def test_stats_is_callable() -> None:
    assert callable(stats)
    assert "statcheck" in (stats.__doc__ or "")


def test_stats_bad_argument() -> None:
    # R: expect_error(stats(bad_arg))
    with pytest.raises(TypeError):
        stats(object())


def test_defaults() -> None:
    paper = pc.test_paper("Test (M=4.5, t(97.2) = -1.96, p = 0.152).")
    stat_table = stats(paper)
    assert isinstance(stat_table, pd.DataFrame)
    assert len(stat_table) == 1
    assert list(stat_table.columns[:13]) == STATCHECK_COLUMNS
    row = stat_table.iloc[0]
    assert row["test_type"] == "t"
    assert row["df2"] == 97.2
    assert row["test_comp"] == "="
    assert row["test_value"] == -1.96
    assert row["p_comp"] == "="
    assert row["reported_p"] == 0.152
    assert bool(row["error"]) is True
    # the sentence's own columns follow statcheck's
    assert row["text"] == "Test (M=4.5, t(97.2) = -1.96, p = 0.152)."
    assert row["paper_id"] == paper.paper_id

    # no matches
    stat_table = stats(pc.test_paper("No stats here"))
    assert stat_table.shape == (0, 0)


def test_stats_keeps_chi2_when_formatted_has_superscript() -> None:
    plain = (
        "Groups did not differ in gender χ2(3) = 2.60, p = .458 "
        "or age, F(3, 92) = 0.66, p = .580, η2 p = .02."
    )
    formatted = (
        "Groups did not differ in gender χ<sup>2</sup>(3) = 2.60, <i>p</i> = .458 "
        "or age, <i>F</i>(3, 92) = 0.66, <i>p</i> = .580, η<sup>2</sup> <i><sub>p</sub></i> = .02."
    )
    paper = pc.test_paper(plain)
    paper["text"] = paper["text"].assign(formatted=pd.Series([formatted], dtype="string"))

    st = stats(paper, OneTailedTxt=True)
    assert st["test_type"].tolist() == ["Chi2", "F"]
    assert st["apa_factor"].tolist() == [1.0, 1.0]

    sc = module_run(paper, "stat_check")
    assert sc.table["apa_factor"].tolist() == [1.0]


TEST_TEXT = pd.DataFrame(
    {
        "text": [
            "t(20) = 4.23, p = .002",
            "t(20) = 4.23, p = 0.0004",
            "(z = 1.4, p < .05)",
            "z = 1.4, p < .05",  # doesn't parse as Z; weird!
            "H = 2.2, p = .000",
        ]
    }
)


def test_statcheck_options() -> None:
    z_table = stats(TEST_TEXT, stat="Z")
    assert len(z_table) == 1

    t_table = stats(TEST_TEXT, stat="t")
    assert len(t_table) == 2
    assert t_table["error"].tolist() == [True, False]

    all_table = stats(TEST_TEXT, AllPValues=True)
    assert len(all_table) == len(TEST_TEXT)
    assert list(all_table.columns[:3]) == ["p_comp", "reported_p", "p_decimals"]


def test_invalid_statcheck_arguments_raise() -> None:
    # U4: R's tryCatch() turned statcheck()'s "unused argument" error into data.frame()
    with pytest.raises(TypeError, match="bogus"):
        stats(TEST_TEXT, bogus=1)
    with pytest.raises(TypeError, match="messages"):
        stats(TEST_TEXT, messages=True)


def test_character_vector_is_checked() -> None:
    # U4: R failed before 0.4.3.7 ("argument is of length zero"); now it searches the strings
    # as a text table
    table = stats(["t(20) = 4.23, p < .001", "no numbers", "t(20) = 4.23, p = .02"])
    assert table[VAR_RAW].tolist() == ["t(20) = 4.23, p < .001", "t(20) = 4.23, p = .02"]
    assert table["error"].tolist() == [False, True]
    assert table["text"].tolist() == ["t(20) = 4.23, p < .001", "t(20) = 4.23, p = .02"]
    assert table["text_id"].tolist() == [1, 3]
    assert stats("t(20) = 4.23, p = .002")["reported_p"].tolist() == [0.002]
    assert stats(["no numbers"]).shape == (0, 0)


def test_sentences_keep_the_results_that_can_be_checked() -> None:
    # U4: R drops every result of a sentence on the first warning or error
    paper = pc.test_paper(
        [
            "Zero df t(0) = 2.1, p = .03.",  # cannot be checked
            "Perfect r(20) = 1.00, p < .001.",  # R: sqrt() of a negative warns
            "Range t(28) = 2.20, p = .036, with p = .05-.10 elsewhere.",  # coercion warning
            "Bracket t(20) = (2.1, p = .03.",  # R: if () on two values errors
            "Both t(0) = 2.1, p = .03 and t(28) = 2.20, p = .036.",
            "Fine t(28) = 2.20, p = .036.",
        ]
    )
    table = stats(paper)
    assert table[VAR_RAW].tolist() == [
        "r(20) = 1.00, p < .001",
        "t(28) = 2.20, p = .036",
        "t(20) = (2.1, p = .03",
        "t(28) = 2.20, p = .036",
        "t(28) = 2.20, p = .036",
    ]
    assert table["error"].tolist() == [False, False, True, False, False]


def test_error_psychsci(psychsci: pc.PaperList) -> None:
    # R: stats(psychsci[100]) used to error ("missing value where TRUE/FALSE needed")
    table = stats(psychsci)
    # 45 in R; the 46th is the chi-squared test with a superscript 2 that R misses (U285)
    assert len(table) == 46
    assert set(table["test_type"]) == {"t", "F", "Chi2"}
    assert table["paper_id"].isin(psychsci.names).all()


def test_stat_check_module() -> None:
    paper = pc.test_paper(
        ["This is right: t(17.4), p = 0.137", "This is wrong: t(97.2) = -1.96, p = 0.152"]
    )
    mod_output = module_run(paper, "stat_check")
    assert mod_output.traffic_light == "red"
    assert len(mod_output.table) == 1
    assert mod_output.table["raw"].iloc[0] == "t(97.2) = -1.96, p = 0.152"
    assert mod_output.module == "stat_check"
    assert mod_output.summary_text == "1 possible error in t-tests or F-tests"

    # iteration
    paper = pc.PaperList(
        [
            pc.test_paper("This is right: t(17.4), p = 0.137"),
            pc.test_paper("This is wrong: t(97.2) = -1.96, p = 0.152"),
        ]
    )
    mod_output = module_run(paper, "stat_check")
    assert len(mod_output.table) == 1
    assert mod_output.table["paper_id"].iloc[0] == paper.names[1]
    summary = mod_output.summary_table
    assert summary["paper_id"].tolist() == paper.names
    assert summary["statcheck_found"].tolist() == [0, 1]
    assert summary["statcheck_errors"].tolist() == [0, 1]


def test_stat_check_module_lights() -> None:
    none = module_run(pc.test_paper("No statistics at all."), "stat_check")
    assert none.traffic_light == "na"
    assert none.table.shape == (0, 0)

    not_validated = module_run(pc.test_paper("Correlated r(28) = .22, p = .24."), "stat_check")
    assert not_validated.traffic_light == "na"
    assert not_validated.summary_text == "No t-tests or F-tests to check were detected"

    green = module_run(pc.test_paper("Fine: t(28) = 2.20, p = .036."), "stat_check")
    assert green.traffic_light == "green"
    assert green.summary_text == "We detected no errors in t-tests or F-tests."


def test_stat_check_does_not_mutate(demo: pc.Paper) -> None:
    before = pc.paper_table(demo, "text").copy()
    module_run(demo, "stat_check")
    pd.testing.assert_frame_equal(pc.paper_table(demo, "text"), before)


# ------------------------------------------------ test-module-stat_check.R (#695)


def test_stat_check_counts_one_sided_tests_when_the_paper_says_so() -> None:
    from metacheck.stats.core import _paper_says_one_sided, _stat_one_sided_fits

    t = pd.DataFrame(
        {
            "test_type": ["t", "t", "t", "F"],
            "df1": [None, None, None, 1],
            "df2": [507.82, 40, 40, 40],
            "test_value": [-1.93, 1.93, 1.93, 3.72],
            "p_comp": "=",
            "reported_p": [0.973, 0.03, 0.30, 0.03],
            "raw": [
                "t(507.82) = -1.93, p = .973",
                "t(40) = 1.93, p = .03",
                "t(40) = 1.93, p = .30",
                "F(1, 40) = 3.72, p = .03",
            ],
        }
    )
    # the other direction, half the two-sided p, not a wrong p, and F(1, df) as t squared
    assert _stat_one_sided_fits(t) == [True, True, False, True]
    one = pc.test_paper(
        [
            "All hypothesis tests were one-sided.",
            "The effect went the other way, t(507.82) = -1.93, p = .973.",
        ]
    )
    two = pc.test_paper("The effect went the other way, t(507.82) = -1.93, p = .973.")
    assert _paper_says_one_sided(one).tolist() == [True]
    assert module_run(one, "stat_check").traffic_light == "green"
    assert module_run(two, "stat_check").traffic_light != "green"
    # an equivalence test is left out
    tost = pc.test_paper("The equivalence test was significant, t(507.82) = 1.93, p = .973.")
    assert len(module_run(tost, "stat_check").table) == 0


def test_stats_and_stat_check_parse_unicode_le_ge_comparators() -> None:
    sentences = [
        "Follow-up confirmed t(42) = \u22122.35, p \u2264 .05.",
        "Inconsistent lower bound t(42) = \u22122.35, p \u2264 .01.",
        "Decision error t(42) = \u22121.50, p \u2264 .05.",
        "Consistent upper bound t(42) = 1.00, p \u2265 .05.",
        "Inconsistent upper bound t(42) = 3.00, p \u2265 .05.",
    ]
    st = stats(sentences)
    assert len(st) == 5
    assert st["test_type"].tolist() == ["t"] * 5
    assert st["df2"].tolist() == [42.0] * 5
    assert st["test_value"].tolist() == pytest.approx([-2.35, -2.35, -1.5, 1.0, 3.0])
    assert st["p_comp"].tolist() == ["<", "<", "<", ">", ">"]
    assert st["reported_p"].tolist() == pytest.approx([0.05, 0.01, 0.05, 0.05, 0.05])
    assert st["error"].tolist() == [False, True, True, False, True]
    assert st["decision_error"].tolist() == [False, False, True, False, True]
    assert st["raw"].tolist() == [
        "t(42) = \u22122.35, p \u2264 .05",
        "t(42) = \u22122.35, p \u2264 .01",
        "t(42) = \u22121.50, p \u2264 .05",
        "t(42) = 1.00, p \u2265 .05",
        "t(42) = 3.00, p \u2265 .05",
    ]
    sc = module_run(pc.test_paper(sentences[0]), "stat_check")
    assert sc.traffic_light == "green"
    assert len(sc.table) == 1
    assert sc.table["raw"].iloc[0] == "t(42) = \u22122.35, p \u2264 .05"


def test_stat_check_reads_a_bound_and_a_variance_tests_two_sided_p() -> None:
    from metacheck.stats.core import _stat_bound_or_variance_fits

    t = pd.DataFrame(
        {
            "test_type": ["F", "F", "F", "t"],
            "df1": [1, 20, 20, None],
            "df2": [104, 20, 20, 30],
            "test_comp": ["<", "=", "=", ">"],
            "test_value": [0.01, 1.4, 1.4, 3],
            "p_comp": ["=", "=", "=", "<"],
            "reported_p": [0.939, 0.458, 0.458, 0.01],
            "raw": [
                "F(1, 104) < 0.01, p = .939",
                "F(20, 20) = 1.40, p = .458",
                "F(20, 20) = 1.40, p = .458",
                "t(30) > 3, p < .01",
            ],
            "text": [
                "x",
                "The variances were equal, F(20, 20) = 1.40, p = .458.",
                "An effect, F(20, 20) = 1.40, p = .458.",
                "y",
            ],
        }
    )
    # a bound fits; twice the p fits only in a sentence about equal variances
    assert _stat_bound_or_variance_fits(t) == [True, True, None, True]
    green = module_run(
        pc.test_paper("There was no effect, F(1, 104) < 0.01, p = .939."), "stat_check"
    )
    assert green.traffic_light == "green"


def test_paper_says_one_sided_excludes_references_section() -> None:
    from metacheck.stats.core import _paper_says_one_sided

    def make(pid: str, body: str, ref: str) -> pc.Paper:
        p = pc.test_paper([body, ref])
        p.paper_id = pid
        p["section"] = pd.DataFrame(
            {
                "section_id": pd.array([1, 2], dtype="Int64"),
                "header": pd.array(["Methods", "References"], dtype="string"),
                "section_type": pd.array(["method", "references"], dtype="string"),
            }
        )
        p["text"] = p["text"].assign(section_id=pd.array([1, 2], dtype="Int64"))
        return p

    ref_only = make(
        "p_ref",
        "We ran a t-test.",
        "Cho, H. C. (2013). Is a two-tailed or one-tailed test appropriate?",
    )
    body_hit = make("p_body", "All hypotheses were tested using one-tailed tests.", "Other ref.")

    # Single-paper Doc path
    assert bool(_paper_says_one_sided(ref_only).loc["p_ref"]) is False
    assert bool(_paper_says_one_sided(body_hit).loc["p_body"]) is True

    # PaperList fallback path
    both = _paper_says_one_sided(pc.PaperList([ref_only, body_hit]))
    assert bool(both.loc["p_ref"]) is False
    assert bool(both.loc["p_body"]) is True


def test_stats_preserves_original_sentence_text_with_formatted_markup() -> None:
    s1 = "Symptom severity fell, t(779) = −9.42, p < .001; the effect size was small (dz = −0.34)."
    f1 = (
        "Symptom severity fell, t(779) = −9.42, <i>p</i> &lt; .001; "
        "the effect size was small (<i>d<sub>z</sub></i> = −0.34)."
    )
    s2 = "Accuracy decreased with ratio, F(4, 192) = 693.76, p < .001, η2 p = .93."
    f2 = (
        "Accuracy decreased with ratio, <i>F</i>(4, 192) = 693.76, "
        "<i>p</i> &lt; .001, <i>η<sup>2</sup> <sub>p</sub></i> = .93."
    )
    paper = pc.test_paper([s1, s2])
    paper["text"] = paper["text"].assign(formatted=pd.Series([f1, f2], dtype="string"))

    sc = module_run(paper, "stat_check")
    assert sc.table["text"].tolist() == [s1, s2]
    assert sc.table["apa_factor"].tolist() == [1.0, 1.0]


def test_stats_chi_squared_with_the_sign_and_p_after_the_2_of_eta_squared() -> None:
    # fixed in pytacheck (U285): statcheck knows the 2 only as a plain "2", and takes the end of
    # "\u03b72 p = .11" for a second p-value
    s = [
        "It differed, \u03c7\u00b2(1) = 3.20, p = .07.",
        "It differed, \u03c7 \u00b2(1, N = 90) = 3.20, p = .07.",
        "It differed, X\u00b2(1) = 3.20, p = .07.",
        "It differed, \u03c72(1) = 3.20, p = .07.",
    ]
    st = stats(s)
    assert st["test_type"].tolist() == ["Chi2"] * 4
    assert st["computed_p"].tolist() == pytest.approx([0.07363827] * 4, abs=1e-7)
    # the test is shown as the paper prints it
    assert st["raw"].tolist() == [t.removeprefix("It differed, ").rstrip(".") for t in s]
    assert st["text"].tolist() == s

    s = [
        "F(1, 48) = 5.68, p = .021, \u03b72 p = .11.",
        "F(1, 48) = 5.68, p = .021, \u03b7\u00b2p = .11.",
        "F(1, 48) = 5.68, p = .021, \u03b7p2 = .11.",
    ]
    assert stats(s)["apa_factor"].tolist() == [1.0, 1.0, 1.0]
    # a real second p-value still counts
    assert stats("F(1, 48) = 5.68, p = .021, and later p = .11.")["apa_factor"].tolist() == [0.5]


def test_stats_the_p_of_partial_omega_squared_is_no_second_p_value() -> None:
    assert stats("F(1, 48) = 5.68, p = .021, \u03c92 p = .11.")["apa_factor"].tolist() == [1.0]


def test_stats_raw_has_the_sign_of_chi_squared_after_a_space() -> None:
    # statcheck's raw starts with the 2 when no space stands before the chi
    st = stats(
        ["They differed (\u03c7 \u00b2 (1) = 5.24, p = .022) and \u03c72(2) = 22.24, p = .52."]
    )
    assert st["raw"].tolist() == ["\u00b2 (1) = 5.24, p = .022", "\u03c72(2) = 22.24, p = .52"]


@pytest.mark.parametrize("minus", ["\u2212 ", "\u2013 ", "- ", "\u2212", "-"])
def test_stats_reads_a_minus_with_a_space_after_it(minus: str) -> None:
    # U292: 10.1038/s44271-026-00549-x and metacheck's preprint.json
    s = f"It fell, t(28) = {minus}2.20, p = .036, and z = {minus}1.48, p = .139."
    st = stats([s])
    assert st["test_type"].tolist() == ["t", "Z"]
    assert st["test_value"].tolist() == [-2.2, -1.48]
    assert st["error"].tolist() == [False, False]
    assert st["raw"].tolist() == [f"t(28) = {minus}2.20, p = .036", f"z = {minus}1.48, p = .139"]
    assert st["text"].tolist() == [s, s]


def test_extract_eq_keeps_the_sign_of_chi_squared_in_papers_from_bibr() -> None:
    p = pc.test_paper("They differed, \u03c72(1) = 5.24, p = .022, R2 = .17.")
    p.text["formatted"] = pd.Series(
        [
            "They differed, \u03c7<sup>2</sup>(1) = 5.24, <i>p</i> = .022, <i>R</i><sup>2</sup> = .17."
        ],
        dtype="string",
    )
    assert pc.extract_eq(p)["lhs"].tolist() == ["\u03c7\u00b2", "p", "R\u00b2"]
    st = stats(p)
    assert st["test_type"].tolist() == ["Chi2"]
    assert st["raw"].tolist() == ["\u03c72(1) = 5.24, p = .022"]
