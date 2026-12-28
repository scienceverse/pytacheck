"""Tests for ``metacheck validate`` (VAL-RUN / GT-GATE)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from metacheck.cli import main
from metacheck.status import validate_registry
from metacheck.val_runner import run_ground_truth, wilson_interval


def test_wilson_interval_bounds() -> None:
    lo, hi = wilson_interval(90, 100)
    assert lo is not None and hi is not None
    assert 0.82 < lo < 0.84
    assert 0.94 < hi < 0.95
    assert wilson_interval(0, 0) == (None, None)
    lo0, hi0 = wilson_interval(0, 10)
    assert lo0 == 0.0 and hi0 is not None and hi0 > 0.0
    lo1, hi1 = wilson_interval(10, 10)
    assert hi1 == 1.0 and lo1 is not None and lo1 < 1.0


def test_run_ground_truth_sentence_level_and_evidence_schema() -> None:
    gt = pd.DataFrame(
        {
            "paper_id": ["p1", "p1", "p2", "p2"],
            "field": ["psychology", "psychology", "economics", "economics"],
            "text": [
                "The difference was marginally significant (p = .07).",
                "The difference was statistically significant (p = .01).",
                "There was a trend toward significance (p = .08).",
                "Participants completed the survey in five minutes.",
            ],
            "expected": [True, False, True, False],
        }
    )
    res = run_ground_truth("marginal", gt, gate=True, min_ppv=0.9, min_sensitivity=0.9)
    assert res.counts == {"tp": 2, "fp": 0, "fn": 0, "tn": 2}
    assert res.metrics["ppv"] == 1.0
    assert res.metrics["sensitivity"] == 1.0
    assert res.metrics["specificity"] == 1.0
    assert res.metrics["f1"] == 1.0
    assert res.gate is not None and res.gate.passed
    assert set(res.by_field) == {"psychology", "economics"}

    # Evidence record conforms to the validation registry schema
    reg = {
        "schema": 1,
        "provisional": False,
        "registry_commit": "a" * 40,
        "team_packs": ["metacheck"],
        "modules": {"metacheck::marginal": {"evidence": [dict(res.evidence)]}},
        "withdrawn": {},
    }
    validated = validate_registry(reg)
    assert validated["modules"]["metacheck::marginal"]["evidence"][0]["counts"] == {
        "tp": 2,
        "fp": 0,
        "fn": 0,
        "tn": 2,
    }


def test_run_ground_truth_full_paper_v13_and_gate_failure(tmp_path: Path) -> None:
    gt_path = tmp_path / "gt.csv"
    gt_path.write_text(
        "paper_id,paper_path,expected\n"
        "v13_full,upstream/metacheck/tests/testthat/fixtures/bibr12/v13_full.json,true\n"
        "v13_pub,upstream/metacheck/tests/testthat/fixtures/bibr12/v13_publisher_xml.json,true\n",
        encoding="utf-8",
    )
    res = run_ground_truth(
        "license_check",
        gt_path,
        unit_key="paper_id",
        gate=True,
        min_sensitivity=0.9,
    )
    # v13_full has CC-BY-4.0 (TP); v13_publisher_xml has no license (FN) -> sensitivity=0.5 < 0.9
    assert res.counts == {"tp": 1, "fp": 0, "fn": 1, "tn": 0}
    assert res.metrics["ppv"] == 1.0
    assert res.metrics["sensitivity"] == pytest.approx(0.5)
    assert res.gate is not None and not res.gate.passed
    assert any("Sensitivity" in r for r in res.gate.reasons)


def test_cli_validate_command_pass_and_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gt_path = tmp_path / "pilot.jsonl"
    rows = [
        {
            "paper_id": "p1",
            "text": "The effect was marginally significant, p = .07.",
            "expected": True,
        },
        {
            "paper_id": "p1",
            "text": "The effect was not significant, p = .40.",
            "expected": False,
        },
    ]
    gt_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    out_json = tmp_path / "evidence.json"

    rc = main(["validate", "marginal", str(gt_path), "--gate", "--json", "-o", str(out_json)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {"tp": 1, "fp": 0, "fn": 0, "tn": 1}
    assert payload["gate"]["passed"] is True
    assert out_json.is_file()

    # Now fail gate with impossible floor when there's a false negative
    gt_bad = tmp_path / "pilot_bad.jsonl"
    gt_bad.write_text(
        json.dumps({"paper_id": "p1", "text": "Plain neutral sentence.", "expected": True}) + "\n",
        encoding="utf-8",
    )
    rc_fail = main(["validate", "marginal", str(gt_bad), "--gate", "--min-sensitivity", "0.8"])
    assert rc_fail == 1
