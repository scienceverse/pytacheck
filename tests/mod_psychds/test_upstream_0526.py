"""psychds_check and psychds_file_plan() synchronised with metacheck 0.5.2.26 (from 0.4.4.40).

Mirrors the new tests of tests/testthat/test-psychds-file-plan.R (K-7, K-14, the files
that stay at the top of a dataset).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pandas.testing import assert_frame_equal

import metacheck as pc
from metacheck.datacheck.psychds import psychds_file_plan
from metacheck.module import module_run
from metacheck.modules.psychds_check import psychds_tree_html
from metacheck.utils import local_options


def test_the_tree_is_drawn_when_a_file_has_neither_name_nor_path() -> None:
    nodes = pd.DataFrame(
        {
            "path": ["data/a.csv", None, "", "README"],
            "status": ["present", "present", "present", "missing"],
            "note": "",
        }
    )
    # stopped with "subscript out of bounds" (K-7)
    tree = psychds_tree_html(nodes)
    assert "a.csv" in tree
    assert "README" in tree
    assert psychds_tree_html(nodes.iloc[1:3]) == ""


def test_psychds_check_returns_the_plan_with_a_missing_file_name_taken_from_the_path(
    tmp_path: Path,
) -> None:
    (tmp_path / "data").mkdir()
    pd.DataFrame({"id": range(1, 6), "x": range(1, 6)}).to_csv(
        tmp_path / "data" / "s1.csv", index=False
    )
    (tmp_path / "analysis.R").write_text("x <- 1\n", encoding="utf-8")
    with local_options({"metacheck.llm.use": False}):
        dc = module_run(
            pc.test_paper(["x"]), "data_check", local_path=str(tmp_path), local_only=True
        )
        st = dc.structure.copy()
        i = st.index[st["file_name"] == "analysis.R"][0]
        st.loc[i, "file_name"] = None
        dc.structure = st
        assert pd.isna(dc.structure.loc[i, "file_name"])
        mo = module_run(dc, "psychds_check")
    pos = list(st.index).index(i)
    # the module built the table a second time, with the name still missing (K-14)
    assert mo.table["file_name"].iloc[pos] == "analysis.R"
    plan = psychds_file_plan(st, dc["group_no_evidence"])["table"]
    assert_frame_equal(
        mo.table.reset_index(drop=True), plan.reset_index(drop=True), check_dtype=False
    )


def test_psychds_file_plan_leaves_dataset_description_and_renv_lock_at_the_top() -> None:
    # the repository's own description went to data/ and renv.lock to analysis/
    paths = [
        "dataset_description.json",
        "renv.lock",
        "raw.csv",
        "analysis.R",
        "old/dataset_description.json",
    ]
    s = pd.DataFrame(
        {
            "paper_id": "p",
            "file_name": [p.split("/")[-1] for p in paths],
            "file_path": paths,
            "data_type": ["data", "code", "data", "code", "data"],
        }
    )
    plan = psychds_file_plan(s, False)["table"]
    assert plan["target_path"].tolist()[:2] == ["dataset_description.json", "renv.lock"]
    assert plan["status"].tolist()[:2] == ["present", "present"]
    assert not plan["convert"].iloc[:2].any()
    # one in a subfolder is not the dataset's own, and is placed as before
    assert plan["target_path"].iloc[4] == "data/old/dataset_description.json"
    # the other files are placed as they are without those two
    rest = psychds_file_plan(s.iloc[2:4].reset_index(drop=True), False)["table"]
    assert plan["target_path"].tolist()[2:4] == rest["target_path"].tolist()


def test_only_the_changes_file_at_the_top_of_the_repository_goes_to_the_root() -> None:
    # upstream's rule for the files that stay at the top: a copy in a subfolder is not
    # the dataset's own (psychds_check.review.ext_edge agrees with R since 0.5.2)
    s = pd.DataFrame(
        {
            "paper_id": "p",
            "file_name": ["CHANGES", "CHANGES", "Changes.txt"],
            "file_path": ["CHANGES", "old/CHANGES", "a/Changes.txt"],
            "data_type": ["documentation"] * 3,
        }
    )
    plan = psychds_file_plan(s, False)["table"]
    assert plan["target_path"].tolist() == [
        "CHANGES",
        "documentation/old/CHANGES",
        "documentation/a/Changes.txt",
    ]
