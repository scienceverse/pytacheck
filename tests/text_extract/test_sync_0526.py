"""Changes of metacheck 0.4.4.40 to 0.5.2.26 in the p-value and equation readers.

Ports the new blocks of ``test-text-extractors.R`` (#647, #736, #748).
"""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.stats.helpers import _reports_test, _sci_text
from metacheck.text import extract as ex
from tests.text_extract._sync_0526 import jats_736

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")

EN = "\u2013"


def _eq(text: list[str]) -> pd.DataFrame:
    return ex.extract_eq(pd.DataFrame({"text": text, "text_id": range(1, len(text) + 1)}))


def test_no_p_value_in_numbers_without_a_decimal_point() -> None:
    """#642, with "p = 0,05" and a superscript exponent no longer in the list (#647)."""
    txt = [
        "with p = 1/6 in a single die roll, tested",
        "pressure P = 1 bar in the test",
        "Bolded values are significant at the p < 0.",
        "the groups differed, p = 12.05",
        "the groups differed, p = 10",
        "the best model had ARIMA values p = 0, d = 0, q = 2.",
    ]
    assert len(ex.extract_p_values(txt)) == 0


def test_en_dash_and_superscript_exponents_decimal_comma_and_ci() -> None:
    """#647: an en dash or superscript exponent, a decimal comma and ", 95% CI"."""
    txt = [
        f"the effect was clear, p = 1.5e{EN}5",  # SAGE's XML writes the minus as an en dash
        f"the effect was clear, p = 2.64 \u00d7 10{EN}14",
        f"the effect was clear, p < 10{EN}4",
        "the effect was clear, p = 3e\u201415",  # an em dash
        "the effect was clear, P = 2.05 \u00d7 10\u207b\u00b9\u2075\u00b9",
        "the effect was clear, P = 2.05 \u00d7 10 -\u00b9\u2075\u00b9",
        "the groups differed (p < 1 \u00d7 10\u207b\u00b9\u2070)",
        "the groups differed, p = 0,037",  # a decimal comma
        "the groups differed, p<0,001",
        "t(20) = 1.2, p = 1, 95% CI = [0.2, 0.5]",  # a whole 1 or 0 before a percentage
        "t(20) = 9.1, P = 0, 95% CI [1.2, 2.0]",
        f"aged 10{EN}15 years, the groups differed, p = .03",
    ]
    p = ex.extract_p_values(txt)
    expected = [
        1.5e-5,
        2.64e-14,
        1e-4,
        3e-15,
        2.05e-151,
        2.05e-151,
        1e-10,
        0.037,
        0.001,
        1,
        0,
        0.03,
    ]
    assert p["p_value"].tolist() == pytest.approx(expected, rel=1e-12)
    assert p["text"].iloc[0] == f"p = 1.5e{EN}5"
    # a thousands separator, a list of orders, a second glued comma: no p-value
    no = [
        "we ran p = 1,000 permutations",
        "p = 0,1,2 were the orders",
        "the groups differed, p = 0,05,3",
        "the model used p = 1, 2 and 3",
    ]
    assert len(ex.extract_p_values(no)) == 0
    # a statistic in absolute-value bars counts as a reported test
    assert _reports_test(["|t(68)| < 2, pFDR > .2"])[0]
    assert not _reports_test(["the orders were p = 1, 2 and 3"])[0]
    # extract_eq(): the exponent belongs to a p-value; a range stays a number
    eq = _eq([f"N = 10{EN}15 years", f"p = 3e{EN}15", f"p < 10{EN}4"])
    assert eq["rhs"].tolist() == ["10", f"3e{EN}15", f"10{EN}4"]
    assert _sci_text(eq["rhs"].tolist()[1:], ten_power=True) == ["3e-15", "1e-4"]
    # a paper with such p-values has no impossible p-value
    paper = pc.test_paper(
        [
            f"The effect was clear, t(40) = 7.1, p = 4.79e{EN}8.",
            f"Also t(40) = 8.1, p = 2.64 \u00d7 10{EN}14.",
        ]
    )
    assert module_run(paper, "stat_p_exact")["traffic_light"] == "green"


def test_eta_lookalike_with_its_subscript_after_it() -> None:
    """#748: the Latin letter that looks like eta is read as eta by extract_eq()."""
    txt = [
        "F(1, 20) = 5, p = .001",
        "\u019e\u00b2p = .20",
        "\u03b7\u00b2 p = .04",
        "t(10) = 2, \u03b7\u00b2 P = .01, p = .001",
        "\u03b7 2 p = .3, p = .03",
        "\u03b7\u00b2 = .4, p = .04",
    ]
    lhs = _eq(txt)["lhs"].tolist()
    assert "\u019e\u00b2p" not in lhs
    assert "\u03b7\u00b2p" in lhs


def test_extract_eq_reads_eta_lookalikes() -> None:
    """#748."""
    eq = _eq(
        [
            "F(2, 37) = 0.63, \u019ep2 = .03",
            "partial \u02732 = 0.53",
            "\u0220p2 = .06",
        ]
    )
    assert [x for x in eq["lhs"] if x != "F"] == ["\u03b7p2", "\u03b72", "\u03b7p2"]
    # and with its subscript after it, it is no p-value (#336)
    pv = ex.extract_p_values(["F(1, 20) = 5, \u0273\u00b2p = .20", "\u0220\u00b2 p = .06, p = .03"])
    assert pv["p_value"].tolist() == [0.03]


def test_where_each_p_value_stands_and_table_cells() -> None:
    """#736: the place of each p-value, and the p-values in the cells of a table."""
    p = jats_736()
    x = ex.extract_p_values(p)
    x["text"] = x["text"].str.strip()
    x = x.sort_values(["place", "text"], kind="stable")
    assert x.loc[x["place"] == "body", "text"].tolist() == ["p < .05", "p = .042"]
    assert x.loc[x["place"] == "figure_caption", "text"].tolist() == ["p < .05"]
    assert set(x.loc[x["place"] == "table_note", "text"]) == {"p < .01", "p < .001", "p < .05"}
    # the p column's values with their own comparison, "n.s." as it is written, and a
    # p-value written out in another cell; all at the table's line
    cells = x[x["place"] == "table_cell"]
    assert set(cells["text"]) == {"p = .004", "p < .001", "p = n.s.", "p = .12"}
    assert cells["text_id"].unique().tolist() == p.table["text_id"].tolist()
    assert cells.loc[cells["text"] == "p = .004", "p_value"].tolist() == [0.004]
    assert cells.loc[cells["text"] == "p < .001", "p_comp"].tolist() == ["<"]
    # a character vector or a text table has no tables: everything is body
    assert ex.extract_p_values(["p = .03", "and p < .05"])["place"].unique().tolist() == ["body"]
    tp = pc.test_paper(["p = .03", "p < .05"])
    assert ex.extract_p_values(tp)["place"].unique().tolist() == ["body"]
