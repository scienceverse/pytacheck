"""Port of metacheck's ``tests/testthat/test-prereg-pcte.R``."""

from __future__ import annotations

from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck.prereg import pcte
from metacheck.prereg.pcte import _pcte_key, _pcte_text, pcte_info
from metacheck.prereg.readers import _prereg_session_clear
from tests.httpmock import replay


def test_pcte_info_contract() -> None:
    assert callable(pcte_info)
    with pytest.raises(ValueError, match="id must be"):
        pcte_info([1])

    with mock.patch.object(pcte, "_pcte_fetch", side_effect=AssertionError("no request expected")):
        r = pcte_info([])
        assert len(r) == 0
        r2 = pcte_info("NCT01234567")
        assert r2["error"].tolist() == ["not a PreclinicalTrials.eu number"]

    assert _pcte_key(["PCTE0000405", "pcte 0000405", "PCTE405"]) == [
        "PCTE0000405",
        "PCTE0000405",
        None,
    ]


def test_pcte_text() -> None:
    assert _pcte_text("<p>Male <b>Wistar</b> rats</p>") == ["Male Wistar rats"]
    assert _pcte_text(["investigator_driven", "other"]) == ["investigator_driven", "other"]
    assert _pcte_text([{"type": "control", "number": "12"}]) == ["control, 12"]
    assert _pcte_text("computer_generated") == ["computer generated"]
    assert _pcte_text(None) == []


def test_pcte_info_reads_all_protocols_in_one_request() -> None:
    n = 0
    orig_fetch = pcte._pcte_fetch

    def spy_fetch() -> object:
        nonlocal n
        n += 1
        return orig_fetch()

    with replay("apis"), mock.patch.object(pcte, "_pcte_fetch", side_effect=spy_fetch):
        r = pcte_info(["PCTE0000687", "PCTE0000405", "PCTE9999999"])
        assert n == 1
        assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
            None,
            None,
            "not found on PreclinicalTrials.eu",
        ]
        assert r["url"].iloc[0] == "https://preclinicaltrials.eu/database/PCTE0000687"
        assert r["date_registered"].iloc[0] == "2026-02-16"
        assert r["date_start_registered"].iloc[0] == "2026-02-02"
        assert r["date_start"].iloc[0] == "2026-03-02"
        assert bool(r["registered_prospectively"].iloc[0]) is False
        assert r["days_registered_after_start"].iloc[0] == 14
        assert "primary_outcomes" in r["changed_since_registration"].iloc[0]
        assert r["primary_outcomes"].iloc[0] != r["primary_outcomes_registered"].iloc[0]
        assert r["sample_size"].iloc[:2].tolist() == [9, 70]
        assert r["revisions"].iloc[:2].tolist() == [1, 1]

        # another call reuses session cache
        assert pcte_info("PCTE0000405")["title"].iloc[0] == r["title"].iloc[1]
        assert n == 1
        _prereg_session_clear()
        assert len(pcte_info("PCTE0000405")) == 1
        assert n == 2


def test_prereg_check_reads_pcte_registration() -> None:
    with replay("apis"):
        p = pc.test_paper(
            "The study protocol was registered at PreclinicalTrials.eu (PCTE0000687)."
        )
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.summary_table["registered_after_start"].tolist() == [1]
    report = "\n".join(str(b) for b in mo.report)
    assert "registration on PreclinicalTrials.eu was read" in report
    assert "the primary readout parameter was changed after registration" in report
