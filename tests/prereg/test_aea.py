"""Port of metacheck's ``tests/testthat/test-prereg-aea.R``."""

from __future__ import annotations

from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck.prereg import aea
from metacheck.prereg.aea import _aea_date, _aea_key, aea_info
from tests.httpmock import replay


def test_aea_info_contract() -> None:
    assert callable(aea_info)
    with pytest.raises(ValueError, match="id must be"):
        aea_info([1])

    with mock.patch.object(aea, "_aea_fetch", side_effect=AssertionError("no request expected")):
        r = aea_info([])
        assert len(r) == 0
        r2 = aea_info("NCT01234567")
        assert r2["error"].tolist() == ["not an AEA RCT Registry number"]

    assert _aea_key(["AEARCTR-0001234", "aearctr-0001234", "AEARCTR-123"]) == [
        "AEARCTR-0001234",
        "AEARCTR-0001234",
        None,
    ]
    assert _aea_date(["July 26, 2016", "July 26, 2016,  2:47 PM EDT", "", None]) == [
        "2016-07-26",
        "2016-07-26",
        None,
        None,
    ]


def test_aea_info_reads_trial_page() -> None:
    with replay("apis"):
        r = aea_info(["AEARCTR-0001234", "AEARCTR-0000211", "AEARCTR-9999999"])
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        "not found on the AEA RCT Registry",
    ]
    assert r["url"].iloc[0] == "https://www.socialscienceregistry.org/trials/1234"
    assert r["title"].iloc[0].startswith("Behind the GATE Experiment")
    assert r["date_registered"].iloc[0] == "2016-07-26"
    assert r["date_start"].iloc[0] == "2003-09-01"
    assert bool(r["registered_prospectively"].iloc[0]) is False
    assert bool(r["registered_prospectively"].iloc[1]) is True
    assert r["days_registered_after_start"].iloc[1] == -196
    assert r["sample_size"].iloc[:2].tolist() == [4197, 3392]
    assert r["contact"].iloc[0] == "Dean Karlan, Northwestern University"
    assert r["ethics_approval"].iloc[1].startswith("MIT, Committee")
    assert pd.isna(r["ethics_approval"].iloc[0])
    assert r["analysis_plan"].iloc[:2].tolist() == ["none", "on request"]
    assert r["statistical_tests"].isna().all()
    assert "business plan" in r["primary_outcomes"].iloc[0]


def test_prereg_check_reads_aea_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper(
            "The experiment was registered in the AEA RCT Registry (AEARCTR-0001234)."
        )
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.summary_table["registered_after_start"].tolist() == [1]
    assert mo.traffic_light == "yellow"
    report = report_text(mo)
    assert "registration on the AEA RCT Registry was read" in report
    assert "4712 days after it started" in report
