"""Port of metacheck's ``tests/testthat/test-prereg-ctis.R``."""

from __future__ import annotations

from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck.prereg import ctis
from metacheck.prereg.ctis import _ctis_key, ctis_info
from metacheck.prereg.readers import _prereg_registry_fields
from tests.httpmock import replay


def test_ctis_info_contract() -> None:
    assert callable(ctis_info)
    with pytest.raises(ValueError, match="id must be"):
        ctis_info([1])

    with mock.patch.object(ctis, "_ctis_fetch", side_effect=AssertionError("no request expected")):
        r = ctis_info([])
        assert len(r) == 0
        r2 = ctis_info("2015-001314-10")
        assert r2["error"].tolist() == ["not a CTIS number"]
        assert pd.isna(r2["transitioned"].iloc[0])

    assert _ctis_key(
        ["2023-507164-39-00", "2023-507164-39-00 ", "2015-001314-10", "2023-407164-39-00"]
    ) == ["2023-507164-39-00", "2023-507164-39-00", None, None]


def test_ctis_fields_table() -> None:
    f = _prereg_registry_fields("ctis")
    assert {
        "title",
        "primary_outcomes",
        "date_registered",
        "date_start",
        "sample_size",
        "eudract_number",
        "contact",
    } <= set(f["field"])


def test_ctis_info_reads_trials_and_transitioned() -> None:
    with replay("apis"):
        r = ctis_info(["2023-507164-39-00", "2026-527098-13-00", "2023-599999-99-00", "foo"])
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        "not found on CTIS",
        "not a CTIS number",
    ]
    assert (
        r["url"].iloc[1]
        == "https://euclinicaltrials.eu/search-for-clinical-trials/?lang=en&EUCT=2026-527098-13-00"
    )

    # submitted to CTIS before it started
    assert bool(r["transitioned"].iloc[1]) is False
    assert r["date_registered"].iloc[1] == "2026-09-16"
    assert r["date_start"].iloc[1] == "2026-12-09"
    assert bool(r["registered_prospectively"].iloc[1]) is True
    assert r["days_registered_after_start"].iloc[1] == -84
    assert r["sample_size"].iloc[1] == 17
    assert "FVC" in r["primary_outcomes"].iloc[1]
    assert "@" in r["contact"].iloc[1]

    # moved from EudraCT
    assert bool(r["transitioned"].iloc[0]) is True
    assert r["eudract_number"].iloc[0] == "2020-000233-41"
    assert pd.isna(r["date_registered"].iloc[0])
    assert pd.isna(r["registered_prospectively"].iloc[0])
    assert r["date_start"].iloc[0] == "2021-12-01"
    assert "OutPatienT InductiON" in r["title"].iloc[0]
    assert "Protocol" in r["documents"].iloc[0]


def test_prereg_check_reads_ctis_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper("The trial was registered in CTIS (EU CT 2023-507164-39-00).")
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.summary_table["registered_after_start"].tolist() == [0]
    assert mo.registration_info["id"].tolist() == ["2023-507164-39-00"]
    report = report_text(mo)
    assert "registration in CTIS was read" in report
    assert "moved from EudraCT 2020-000233-41" in report
