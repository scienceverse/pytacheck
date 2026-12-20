"""Port of metacheck's ``tests/testthat/test-prereg-drks.R``."""

from __future__ import annotations

from unittest import mock

import pandas as pd
import pytest
from lxml import html as lxml_html

import metacheck as pc
from metacheck.prereg import drks
from metacheck.prereg.drks import _drks_key, drks_info
from metacheck.prereg.readers import _prereg_html_value, _prereg_registry_fields
from tests.httpmock import replay


def test_drks_info_contract() -> None:
    assert callable(drks_info)
    with pytest.raises(ValueError, match="id must be"):
        drks_info([1])

    with mock.patch.object(drks, "_drks_fetch", side_effect=AssertionError("no request expected")):
        r = drks_info([])
        assert len(r) == 0
        assert list(r.columns[:2]) == ["id", "url"]
        r2 = drks_info("NCT01234567")
        assert r2["error"].tolist() == ["not a DRKS number"]

    assert _drks_key(["DRKS00023505", "drks 00023505", "DRKS0002350", "foo"]) == [
        "DRKS00023505",
        "DRKS00023505",
        None,
        None,
    ]


def test_drks_fields_table() -> None:
    f = _prereg_registry_fields("drks")
    assert {
        "title",
        "primary_outcomes",
        "date_registered",
        "date_start",
        "sample_size",
        "registration_type",
        "contact",
    } <= set(f["field"])
    assert "Primary outcome:" in f.loc[f["field"] == "primary_outcomes", "path"].iloc[0]


def test_html_empty_item_left_out() -> None:
    doc = lxml_html.fromstring("<dl><dt>A:</dt><dd>No Entry</dd><dt>B:</dt><dd> 12 </dd></dl>")
    assert _prereg_html_value(doc, "//dt[.='A:']/following-sibling::dd[1]") == []
    assert _prereg_html_value(doc, "//dt[.='B:']/following-sibling::dd[1]") == ["12"]
    assert _prereg_html_value(None, "//dd") == []


def test_drks_info_reads_trial_page() -> None:
    with replay("apis"):
        r = drks_info(["DRKS00023505", "DRKS 00023505", "DRKS00000000", "foo"])
    assert r["id"].tolist() == ["DRKS00023505", "DRKS00023505", "DRKS00000000", "foo"]
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        "not found on DRKS",
        "not a DRKS number",
    ]
    assert r["url"].iloc[0] == "https://drks.de/search/en/trial/DRKS00023505"
    assert r["title"].iloc[0].startswith("Randomized controlled trial to test the")
    assert r["date_registered"].iloc[0] == "2020-11-03"
    assert r["date_start"].iloc[0] == "2021-03-01"
    assert r["date_start_type"].iloc[0] == "actual"
    assert r["registration_type"].iloc[0] == "Prospective"
    assert bool(r["registered_prospectively"].iloc[0]) is True
    assert r["days_registered_after_start"].iloc[0] == -118
    assert r["sample_size"].iloc[0] == 532
    assert r["status"].iloc[0] == "Recruiting complete, study complete"
    assert "Hopkins Symptom Checklist" in r["primary_outcomes"].iloc[0]
    assert r["conditions"].iloc[0] == "psychological distress\nfunctional impairment"
    assert "Sebastian Burchert, Schwendenerstr. 27" in r["contact"].iloc[0]
    assert pd.isna(r["documents"].iloc[0])

    with mock.patch.object(drks, "_drks_fetch", side_effect=AssertionError("no request expected")):
        assert drks_info("DRKS00023505")["title"].iloc[0] == r["title"].iloc[0]


def test_prereg_check_reads_drks_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper(
            "The trial was registered in the German Clinical Trials Register (DRKS00023505)."
        )
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.summary_table["registered_after_start"].tolist() == [0]
    assert mo.traffic_light == "info"
    assert mo.registration_info["id"].tolist() == ["DRKS00023505"]
    report = report_text(mo)
    assert "registration on DRKS was read" in report
    assert "before it started" in report
