"""codebook_check synchronised with metacheck 0.5.2.26 (from 0.4.4.40).

Mirrors the new tests of tests/testthat/test-module-codebook_check.R (K-1, K-8, K-15).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import metacheck as pc
from metacheck.module import module_run
from metacheck.modules import _codebook as cbc
from metacheck.utils import local_options


def _found(name: str, acronym: str | None, text: str) -> bool:
    return re.search(cbc._scale_text_pattern(name, acronym), text, flags=re.IGNORECASE) is not None


def test_an_acronym_that_is_also_an_ordinary_word_is_matched_only_in_its_capitals() -> None:
    # BRIEF, TOLD, FAST and BIAS matched "brief", "told", "fast" and "bias"
    txt = "We told participants to be brief; investigating bias was fast."
    brief = "Behavior Rating Inventory of Executive Function"
    assert not _found(brief, "BRIEF", txt)
    assert not _found("Test of Language Development", "TOLD", txt)
    assert _found(brief, "BRIEF", "Parents filled in the BRIEF.")
    # the name in any capitals, as whole words
    assert _found("Grit Scale", None, "the grit scale was used")
    assert not _found("Grit Scale", None, "the integrit scales")
    # a name with a colon, brackets or a dash matches its own text
    for nm in (
        "Conners 3: Parent Rating Scale",
        "Beck Depression Inventory (Second Edition)",
        "Trail-Making Test",
        "Raven's Advanced Progressive Matrices",
    ):
        assert _found(nm, None, f"we used the {nm} here"), nm
    # every name of the two dictionaries matches itself
    for d in (cbc._scale_dictionary(), cbc._task_dictionary()):
        misses = [
            nm
            for nm, ac in zip(d["name"], d["acronym"], strict=True)
            if not _found(nm, None if pd.isna(ac) else ac, f"we used the {nm} here")
        ]
        assert misses == []


def test_counts_the_unused_variables_of_a_local_folder_checked_without_a_paper(
    tmp_path: Path,
) -> None:
    pd.DataFrame({"id": range(1, 9), "age": [21, 34, 25, 40, 30, 28, 33, 22]}).to_csv(
        tmp_path / "study_data.csv", index=False
    )
    pd.DataFrame(
        {
            "variable": ["id", "age", "height"],
            "description": ["Participant number", "Age in years", "Height in cm"],
        }
    ).to_csv(tmp_path / "codebook.csv", index=False)
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(None, "codebook_check", local_path=str(tmp_path), local_only=True)
    # paper_id is NA: split() dropped the NA group, so every variable was unused (K-1)
    assert mo.summary_table["unused_var_n"].tolist() == [1]


def test_a_column_matched_in_two_batches_is_matched_and_counted_once(monkeypatch: Any) -> None:
    calls = 0

    def fake_llm(**_: Any) -> pd.DataFrame:
        nonlocal calls
        calls += 1
        # 60 variables are sent in two batches of 50 and 10; one answer for each
        r = pd.DataFrame(
            {
                "column_name": ["anx_tot"],
                "codebook_variable": ["var001" if calls == 1 else "var055"],
            }
        )
        r.attrs["llm"] = {"model": "fake"}
        return r

    monkeypatch.setattr(cbc, "_llm", fake_llm)
    labels_df = pd.DataFrame(
        {
            "paper_id": ["p"],
            "source_file": ["d.csv"],
            "column_name": ["anx_tot"],
            "label": pd.Series([None], dtype="string"),
            "codebook_variable": pd.Series([None], dtype="string"),
            "label_source": pd.Series([None], dtype="string"),
            "label_status": ["unlabelled"],
            "label_method": pd.Series([None], dtype="string"),
        }
    )
    cb = pd.DataFrame(
        {
            "paper_id": "p",
            "codebook_variable": [f"var{i:03d}" for i in range(1, 61)],
            "label": [f"label {i}" for i in range(1, 61)],
            "codebook_source": "cb.csv",
        }
    )
    out = cbc.codebook_match_llm(labels_df, pd.DataFrame(), cb, model="x", params={})
    assert calls == 2
    assert out["n_matched"] == 1
    assert out["labels_df"]["codebook_variable"].tolist() == ["var001"]


def test_the_summary_table_counts_the_column_groups_the_report_counts(tmp_path: Path) -> None:
    # three scales in one file: the table said 1 block and 0 without a name, the report
    # 3 column groups, 1 of them matched (K-15). Items of each scale share a latent factor
    # (upstream updated this test in 7aa239f1 because random answers have alpha < .3).
    rng = np.random.default_rng(4)
    cols_data: dict[str, Any] = {"id": list(range(1, 101))}
    for s in ("panas", "bfi", "rse"):
        f = rng.standard_normal(100)
        for i in range(1, 11):
            cols_data[f"{s}_{i:02d}"] = np.clip(
                np.rint(3.0 + f + rng.standard_normal(100)), 1, 5
            ).astype(int)
    pd.DataFrame(cols_data).to_csv(tmp_path / "study_data.csv", index=False)
    paper = pc.test_paper(["x"])
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(
            paper, "codebook_check", local_path=str(tmp_path), local_only=True, extract_scales=True
        )
        rep = " ".join(b for b in mo.report if isinstance(b, str))
        assert "We detected 3 column groups" in rep
        m = re.search(r"look like scales; ([0-9]+) (was|were) matched", rep)
        assert m is not None
        n_named = int(m.group(1))
        assert mo.summary_table["scale_blocks_n"].tolist() == [3]
        assert mo.summary_table["scale_unnamed_n"].tolist() == [3 - n_named]
        # without scale detection the counts stay 0
        mo = module_run(paper, "codebook_check", local_path=str(tmp_path), local_only=True)
    assert mo.summary_table["scale_blocks_n"].tolist() == [0]
    assert mo.summary_table["scale_unnamed_n"].tolist() == [0]


def test_a_codebook_sheet_inside_a_data_workbook_counts_as_a_codebook_source(
    tmp_path: Path,
) -> None:
    path = tmp_path / "model_data_with_dictionary.xlsx"
    with pd.ExcelWriter(path) as w:
        pd.DataFrame(
            {"id": range(1, 9), "age": [21, 34, 25, 40, 30, 28, 33, 22], "score": range(8)}
        ).to_excel(w, sheet_name="Data", index=False)
        pd.DataFrame(
            {
                "Variable_Name": ["id", "age", "score"],
                "Description": ["Participant number", "Age in years", "Mean rating of the task"],
                "Type": ["integer", "numeric", "numeric"],
            }
        ).to_excel(w, sheet_name="Data_Dictionary", index=False)
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(None, "codebook_check", local_path=str(tmp_path), local_only=True)
    rep = "\n".join(b for b in mo.report if isinstance(b, str))
    # it was "0 codebook sources" (K-15)
    assert "We examined 1 codebook/README/label source and" in rep
