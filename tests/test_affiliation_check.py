"""Tests for affiliation_check (#571)."""

from __future__ import annotations

import pandas as pd

from metacheck import module_run
from metacheck import test_paper as make_test_paper


def test_affiliation_check_all_partial_and_missing() -> None:
    paper = make_test_paper(text=["A paper with two authors."])
    paper.author = pd.DataFrame(
        {
            "author_id": pd.Series([1, 2], dtype="Int64"),
            "given": pd.Series(["Alice", "Bob"], dtype="string"),
            "family": pd.Series(["Smith", "Jones"], dtype="string"),
        }
    )
    paper.affiliation = pd.DataFrame(
        {
            "affiliation_id": pd.Series([1], dtype="Int64"),
            "text": pd.Series(["Eindhoven University of Technology"], dtype="string"),
            "institution": pd.Series(["Eindhoven University of Technology"], dtype="string"),
            "ror": pd.Series(["https://ror.org/02c2kyt77"], dtype="string"),
            "author_ids": pd.Series([[1, 2]], dtype=object),
        }
    )

    res_ok = module_run(paper, "affiliation_check")
    assert res_ok.traffic_light == "green"
    assert int(res_ok.summary_table.iloc[0]["n_missing_affiliation"]) == 0

    paper.affiliation["author_ids"] = pd.Series([[1]], dtype=object)
    res_part = module_run(paper, "affiliation_check")
    assert res_part.traffic_light == "yellow"
    assert int(res_part.summary_table.iloc[0]["n_missing_affiliation"]) == 1
    assert "Bob Jones" in res_part.summary_text

    paper.affiliation = paper.affiliation.iloc[0:0]
    assert module_run(paper, "affiliation_check").traffic_light == "red"
