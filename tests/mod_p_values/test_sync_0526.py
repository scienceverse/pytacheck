"""Changes of metacheck 0.4.4.40 to 0.5.2.26 in the p-value and statistics modules.

Ports the new blocks of ``test-module-stat.R`` (M-11, M-12, #736) and the changed
stat_p_exact counts ("p \u2264 .001" is precise).
"""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.stats.helpers import _p_not_test
from tests.text_extract._sync_0526 import jats_736

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


def _two_papers() -> pc.PaperList:
    p1 = pc.test_paper(["no stats"])
    p1.paper_id = "a"
    p2 = pc.test_paper(["none"])
    p2.paper_id = "b"
    return pc.PaperList([p1, p2])


def test_stat_p_exact_a_bounded_p_with_le_is_precise() -> None:
    paper = pc.test_paper(["OK p-value example; p \u2264 .001", "Bad p-value example (p > .1)"])
    tab = module_run(paper, "stat_p_exact")["table"]
    assert tab["imprecise"].tolist() == [False, True]


def test_without_tests_every_paper_has_its_counts_as_0() -> None:
    """M-12."""
    pl = _two_papers()
    st = module_run(pl, "stat_check")["summary_table"]
    assert st["paper_id"].tolist() == ["a", "b"]
    for col in ("statcheck_found", "statcheck_errors", "statcheck_decision_errors"):
        assert st[col].tolist() == [0, 0]
    # a list of papers gave a table without any column
    es = module_run(pl, "stat_effect_size")["summary_table"]
    assert es["paper_id"].tolist() == ["a", "b"]
    for col in ("ttests_with_es", "ttests_without_es", "Ftests_with_es", "Ftests_without_es"):
        assert es[col].tolist() == [0, 0]
    # the same columns as for a paper with tests
    demo = pc.demopaper()
    assert list(es.columns) == list(module_run(demo, "stat_effect_size")["summary_table"].columns)
    assert list(st.columns) == list(module_run(demo, "stat_check")["summary_table"].columns)


def test_p_value_modules_agree_about_a_sentence() -> None:
    """M-11."""
    s = (
        "The first effect was reliable, t(134) = -2.32, p = -.13, the second too"
        " (p \u2264 .001), and the third was close (p \u2248 .04), unlike the fourth (p \u2264 .05)."
    )
    p = pc.test_paper([s])
    exact = module_run(p, "stat_p_exact")
    all_p = module_run(p, "all_p_values")
    # the same p-values, the negative one too
    assert sorted(all_p["table"]["text"]) == sorted(exact["table"]["text"])
    assert len(all_p["table"]) == 4
    assert all_p["summary_table"]["p_values"].tolist() == [4]
    assert (all_p["table"]["p_value"] < 0).any()
    # "p <= .001" is precise, "p <= .05" and "p ~ .04" are not
    tab = exact["table"]
    imprecise = dict(zip(tab["text"], tab["imprecise"], strict=True))
    assert not imprecise["p \u2264 .001"]
    assert imprecise["p \u2264 .05"]
    assert next(v for k, v in imprecise.items() if "\u2248" in k)
    assert exact["summary_table"]["n_imprecise"].tolist() == [2]
    assert exact["summary_table"]["n_impossible"].tolist() == [1]


def test_legends_of_a_table_note_or_figure_caption_are_not_results() -> None:
    """#736."""
    p = jats_736()
    tab = module_run(p, "stat_p_exact")["table"]
    text = tab["text"].str.strip()
    note = tab["place"] == "table_note"
    assert tab.loc[note & (text == "p < .01"), "not_a_test"].tolist() == ["marker"]
    assert tab.loc[note & (text == "p < .05"), "not_a_test"].tolist() == ["legend"]
    assert set(tab.loc[tab["place"] == "figure_caption", "not_a_test"]) == {"legend"}
    # the imprecise p-values: the body's "differ at p < .05" is a result there, and a cell's
    # "n.s." has no value
    imprecise = tab["imprecise"].fillna(False).astype(bool)
    assert set(tab["place"][imprecise] + " " + text[imprecise]) == {
        "body p < .05",
        "table_cell p = n.s.",
    }
    assert tab.loc[tab["place"] == "table_cell", "not_a_test"].isna().all()
    # the same words in the body are not a legend
    s = [
        "Means with different subscripts differ at p < .05.",
        "Differences are significant at p < .05 for all.",
    ]
    q = pd.DataFrame(
        {"paper_id": "x", "text_id": [1, 2], "expanded": s, "text": ["p < .05", "p < .05"]}
    )
    assert _p_not_test(q) == [None, None]
    q["place"] = "table_note"
    assert _p_not_test(q) == ["legend", "legend"]
    # the all_p_values and stat_p_nonsig tables carry the place
    assert "place" in module_run(p, "all_p_values")["table"].columns
    ns = module_run(p, "stat_p_nonsig")["table"]
    assert ns["place"].isin(["body", "table_cell"]).all()
