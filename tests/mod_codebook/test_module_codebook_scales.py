"""Port of ``upstream/metacheck/tests/testthat/test-module-codebook_scales.R``."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from metacheck.datacheck._checks_blocks import (
    _detect_scale_blocks,
    _scale_block_is_ratinglike,
    _scale_name_prefix,
)
from metacheck.datacheck.scale_items import scale_meta
from metacheck.datacheck.scales import scales
from metacheck.module import module_run
from metacheck.modules import _codebook as cbc
from metacheck.papers.io import test_paper as _test_paper


def test_scale_paper_context_retrieves_naming_sentences_and_corroborates() -> None:
    p = _test_paper(
        [
            "Affect was measured with the 20-item Positive and Negative Affect Schedule (PANAS).",
            "Participants rated how interested and enthusiastic they felt.",
            "Self-esteem was assessed using the Rosenberg scale.",
        ]
    )
    ctx = cbc._scale_paper_context(
        p,
        prefixes=["panas"] * 10,
        labels=["Interested", "Distressed", "Excited", "Enthusiastic", "Proud"],
    )
    assert any("PANAS" in s for s in ctx)
    assert any("enthusiastic" in s.lower() for s in ctx)

    assert cbc._scale_name_in_text("Positive and Negative Affect Schedule (PANAS)", ctx) is True
    assert cbc._scale_name_in_text("Rosenberg Self-Esteem Scale", ctx) is False

    assert cbc._scale_paper_context(_test_paper([]), prefixes=["q", "v"], labels=[None]) == []


def test_scale_block_detection_groups_items_and_splits_by_prefix() -> None:
    rng = np.random.default_rng(2)
    df = pd.DataFrame(
        rng.integers(1, 6, size=(30, 14)),
        columns=[f"panas_{i}" for i in range(1, 9)] + [f"rse_{i}" for i in range(1, 7)],
    )
    blocks = _detect_scale_blocks(df)
    assert len(blocks) == 2
    assert [len(b) for b in blocks] == [8, 6]

    df2 = pd.DataFrame(rng.integers(1, 6, size=(30, 4)), columns=[f"x_{i}" for i in range(1, 5)])
    assert len(_detect_scale_blocks(df2)) == 1
    df3 = pd.DataFrame(rng.integers(1, 6, size=(30, 3)), columns=[f"y_{i}" for i in range(1, 4)])
    assert len(_detect_scale_blocks(df3)) == 1
    df4 = pd.DataFrame(rng.integers(1, 6, size=(30, 2)), columns=[f"z_{i}" for i in range(1, 3)])
    assert len(_detect_scale_blocks(df4)) == 0


def test_scale_block_detection_reads_limesurvey_names(tmp_path: Path) -> None:
    assert _scale_name_prefix(
        ["SUPPORT[UTIL01]", "SUPPORT[QUAL02]", "Zeitraum[LEC1]", "bfi_1", "RSE10"]
    ) == ["support", "support", "zeitraum", "bfi", "rse"]

    rng = np.random.default_rng(3)
    cols = [f"SURV[SURV0{i}]" for i in range(1, 6)] + [f"INTR[INTR0{i}]" for i in range(1, 4)]
    df = pd.DataFrame(rng.integers(1, 8, size=(40, 8)), columns=cols)
    blocks = _detect_scale_blocks(df)
    assert [[cols[j] for j in b] for b in blocks] == [cols[:5], cols[5:8]]

    df["Surveillance"] = df.iloc[:, :5].mean(axis=1)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    df.to_csv(data_dir / "lime.csv", index=False)
    mo = module_run(_test_paper(["x"]), "data_check", local_path=str(tmp_path), local_only=True)
    row = mo.table[mo.table["column_name"] == "Surveillance"]
    assert row["score_of"].iat[0] == "mean of 5 items: SURV[SURV01] to SURV[SURV05]"


def test_rating_like_block_holds_whole_numbers_not_model_parameters() -> None:
    cd = pd.DataFrame(
        {
            "source_file": ["f.csv"] * 9,
            "column_name": [f"q{i}" for i in range(1, 4)]
            + [f"drift_{i}" for i in range(1, 4)]
            + [f"yn{i}" for i in range(1, 4)],
            "min": [1, 1, 1, 0.89, 0.03, 0.10, None, None, None],
            "max": [7, 7, 7, 2.34, 3.26, 3.56, None, None, None],
            "whole": [True, True, True, False, False, False, None, None, None],
        }
    )
    assert _scale_block_is_ratinglike(["q1", "q2", "q3"], "f.csv", cd) is True
    assert _scale_block_is_ratinglike(["drift_1", "drift_2", "drift_3"], "f.csv", cd) is False
    assert _scale_block_is_ratinglike(["q1", "q2", "q3", "drift_1"], "f.csv", cd) is True


def test_paper_text_scan_finds_named_instruments_and_ignores_unrelated_text() -> None:
    p = _test_paper(
        [
            "We administered the 20-item PANAS and the Rosenberg Self-Esteem Scale.",
            "Personality was measured with the HEXACO inventory.",
        ]
    )
    hits = cbc._scan_paper_for_scales(p)
    for expected in (
        "Positive and Negative Affect Schedule",
        "Rosenberg Self-Esteem Scale",
        "HEXACO Personality Inventory",
    ):
        assert expected in hits

    none = _test_paper(["We recorded reaction times.", "No surveys were used."])
    assert cbc._scan_paper_for_scales(none) == []
    assert cbc._scan_paper_for_scales(None) == []

    acr = _test_paper(["Stress was indexed by the PSS."])
    assert "Perceived Stress Scale" in cbc._scan_paper_for_scales(acr)


def test_dictionary_instrument_resolves_to_reference_items_and_scoring() -> None:
    sc = scales()
    meta = scale_meta()
    code = cbc._scale_ref_code_cb("IPIP Need for Cognition Scale", sc)
    assert code == "IPIP-NFC"
    ref = cbc._scale_reference_cb(code)
    assert ref is not None
    assert int(ref["meta"]["n_items"].iat[0]) == 10
    assert len(ref["items"]) == 10
    assert int(ref["items"]["reverse"].sum()) == 4
    assert all(float(a) == 0.93 for a in ref["scoring"]["alpha"].tolist())

    coded = [c for c in sc["code"].dropna().astype(str).tolist() if c]
    meta_codes = set(meta["code"].dropna().astype(str).tolist())
    assert all(c in meta_codes for c in coded)

    assert cbc._scale_ref_code_cb("Positive and Negative Affect Schedule", sc) is None
    assert cbc._scale_ref_code_cb("Not A Real Scale", sc) is None
    assert cbc._scale_reference_cb(None) is None
