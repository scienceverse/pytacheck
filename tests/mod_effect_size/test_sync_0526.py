"""Changes of metacheck 0.4.4.40 to 0.5.2.26 in stat_effect_size.

Ports the new blocks of ``test-module-stat_effect_size.R`` (#748).
"""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


def _table(text: list[str]) -> pd.DataFrame:
    return module_run(pc.test_paper(text), "stat_effect_size")["table"]


def test_eta_lookalikes_r_squared_of_an_f_test_and_t_as_a_count() -> None:
    """#748."""
    txt = [
        "F(2, 37) = 0.63, \u019ep2 = .03, p = .95.",
        "F(1, 65) = 4.22, p = .04, \u0220p2 = .06.",
        "F(21, 41) = 2.20, p < 0.05, partial \u02732 = 0.53.",
        "F(1,10) = 200.56, p < .001, np2 = .95.",
        "F(1,10) = 69.510, p < 0.001, n2p = 0.874.",
        "The model was significant, R\u00b2 = 0.64, F(3,95) = 55.22, p < .001.",
        "F (3, 40) = 9.83, p < 0.001), accounting for 42% of the variance.",
        "At baseline (t = 0) values were stable.",
        "The groups differed, t = 3, p = .01.",
        "In groups of n1 = 20 and n2 = 22, t(40) = 2.1, p = .04, d = 0.65.",
        "The prediction error differed from zero, t(30) = 2.5, p = .02, R\u00b2 = .40.",
        "R\u00b2 = .30, \u0394R\u00b2 = .05, F(1, 95) = 6.8, p = .01.",
        "R\u00b2 = .90, F(2, 50) = 3.1, p = .05.",
    ]
    t = _table(txt)
    ids = t["text_id"]

    def col(name: str, i: int) -> list[object]:
        return t.loc[ids == i, name].tolist()

    # look-alike letters and n read as eta, and checked
    assert t.loc[ids.isin([1, 2]), "es"].tolist() == ["\u03b7p2 = .03", "\u03b7p2 = .06"]
    assert col("es", 3) == ["partial \u03b72 = 0.53"]
    assert t.loc[ids.isin([4, 5]), "es"].tolist() == ["\u03b7p2 = .95", "\u03b7p2 = 0.874"]
    for i in range(1, 6):
        assert col("eta_coherence", i) == ["match_under_assumptions"], i
    # R-squared, and the share of variance in words, for an F test
    assert col("eta_coherence", 6) == ["match_under_assumptions"]
    assert col("eta_coherence_assumption", 6) == ["r_squared"]
    assert col("es", 7) == ["variance explained = 0.42"]
    assert col("eta_coherence", 7) == ["match_under_assumptions"]
    # a count is no test; a t with a p value is, here without an effect size
    assert 8 not in ids.tolist()
    assert pd.isna(col("es", 9)[0])
    # n2, the size of a group, is no effect size
    assert col("es", 10) == ["d = 0.65"]
    # R-squared next to a t test belongs to another result
    assert pd.isna(col("es", 11)[0])
    # next to a change in R-squared the F test may test the change
    assert col("eta_coherence", 12) == ["indeterminate"]
    assert col("eta_coherence", 13) == ["no_match"]


def test_r_squared_goes_with_the_f_test_only() -> None:
    b = _table(["F(1, 30) = 5.2, p = .03, R\u00b2 = .15, and t(28) = 2.2, p = .04."])
    assert b["es"].iloc[0] == "R\u00b2 = .15"
    assert pd.isna(b["es"].iloc[1])


def test_adjusted_r_squared_thousands_separator_and_t_below_1() -> None:
    """An adjusted R-squared keeps its word and is not checked as R-squared; an F value with a
    thousands separator is read whole; "t < 1" is a test."""
    b = _table(
        [
            "sitting, F(11, 67) = 9.31, p < 0.001, adjusted R\u00b2 = 0.54.",
            "The model explained 87.1% of the variance, F(1, 473) = 3,193, p < .001, R\u00b2 = .87.",
            "There was no difference, t < 1.",
        ]
    )
    assert b["es"].iloc[0] == "adjusted R\u00b2 = 0.54"
    assert b["eta_coherence"].iloc[:2].tolist() == ["indeterminate", "match_under_assumptions"]
    assert b["test_text"].iloc[1] == "F(1, 473) = 3193"
    assert b["test_text"].iloc[2] == "t < 1"


def test_adjusted_r2_and_partial_eta2_keep_modifier_with_formatted_superscripts() -> None:
    """Plain text with ASCII '2' and formatted text with '<sup>2</sup>' keep 'adjusted'/'partial'."""
    p = pc.test_paper(
        [
            "Model 1: R2 = 0.2270; Adjusted R2 = 0.2262; F(1, 1006) = 295.351, p < .001.",
            "Model 2: F(11, 67) = 9.31, p < 0.001, Adjusted R2 = 0.54.",
            "Interaction: F(1, 48) = 5.68, p = .021, partial \u03b72 = .11.",
        ]
    )
    p.text["formatted"] = [
        "Model 1: R<sup>2</sup> = 0.2270; Adjusted R<sup>2</sup> = 0.2262; "
        "<i>F</i>(1, 1006) = 295.351, <i>p</i> &lt; .001.",
        "Model 2: <i>F</i>(11, 67) = 9.31, <i>p</i> &lt; 0.001, Adjusted R<sup>2</sup> = 0.54.",
        "Interaction: <i>F</i>(1, 48) = 5.68, <i>p</i> = .021, partial \u03b7<sup>2</sup> = .11.",
    ]
    b = module_run(p, "stat_effect_size")["table"]
    assert b["es"].iloc[0] == "R\u00b2 = 0.2270; adjusted R\u00b2 = 0.2262"
    assert b["es"].iloc[1] == "adjusted R\u00b2 = 0.54"
    assert b["eta_coherence"].iloc[1] == "indeterminate"
    assert b["es"].iloc[2] == "partial \u03b7\u00b2 = .11"
    assert b["eta_coherence"].iloc[2] == "match_under_assumptions"


@pytest.mark.parametrize("minus", ["-", "\u2212", "\u2013", "\u2212 "])
@pytest.mark.parametrize("r2", ["R\u00b2", "R2"])
def test_negative_adjusted_r2_keeps_its_word_with_every_minus(minus: str, r2: str) -> None:
    b = module_run(
        pc.test_paper(
            f"The model did not fit, F(3, 40) = 0.72, p = .55, adjusted {r2} = {minus}.02."
        ),
        "stat_effect_size",
    )
    assert b.traffic_light == "green"
    assert b.table["es"].tolist() == [f"adjusted {r2} = -.02"]
    assert b.table["eta_coherence"].tolist() == ["indeterminate"]


def test_partial_joined_to_eta_squared_by_a_hyphen_with_formatted_superscripts() -> None:
    plain = "They differed, F(1, 48) = 5.68, p = .021, partial - \u03b72 = .11."
    p = pc.test_paper([plain])
    want = module_run(p, "stat_effect_size").table
    p = pc.test_paper([plain])
    p.text["formatted"] = [plain.replace("\u03b72", "\u03b7<sup>2</sup>")]
    got = module_run(p, "stat_effect_size").table
    assert got["eta_coherence"].tolist() == want["eta_coherence"].tolist()
    assert got["eta_coherence_note"].tolist() == want["eta_coherence_note"].tolist()
