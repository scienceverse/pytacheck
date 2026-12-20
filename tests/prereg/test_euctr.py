"""Port of metacheck's ``tests/testthat/test-prereg-euctr.R``."""

from __future__ import annotations

from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck.prereg import euctr
from metacheck.prereg.euctr import _euctr_key, _euctr_parse, _euctr_record_row, euctr_info
from metacheck.prereg.readers import _prereg_registry_fields
from tests.httpmock import replay


def test_euctr_info_contract() -> None:
    assert callable(euctr_info)
    with pytest.raises(ValueError, match="id must be"):
        euctr_info([1])

    with mock.patch.object(
        euctr, "_euctr_fetch", side_effect=AssertionError("no request expected")
    ):
        r = euctr_info([])
        assert len(r) == 0
        r2 = euctr_info("NCT01234567")
        assert r2["error"].tolist() == ["not a EU Clinical Trials Register number"]

    assert _euctr_key(
        ["2015-001314-10", " 2015-001314-10", "2015-00131-10", "2023-507164-39-00"]
    ) == ["2015-001314-10", "2015-001314-10", None, None]


def test_euctr_parse_and_record_row() -> None:
    txt = "\n".join(
        [
            "This file contains full details.",
            "",
            "Summary",
            "EudraCT Number: 2015-001314-10",
            "Date on which this record was first entered in the EudraCT database: 2016-10-10",
            "",
            "A. Protocol Information",
            "A.1 Member State Concerned: Portugal - INFARMED",
            "E.5 End points",
            "E.5.1 Primary end point(s): 1- Change in NC",
            "2- Change in NPS",
            "E.5.1.1 Timepoint(s) of evaluation of this end point: Week 24",
            "F.4.1 In the member state: 18",
            "",
            "Summary",
            "EudraCT Number: 2015-001314-10",
            "Date on which this record was first entered in the EudraCT database: 2016-09-14",
            "A.1 Member State Concerned: Sweden - MPA",
            "E.5.1 Primary end point(s): 1- Change in NC",
            "F.4.2.2 In the whole clinical trial: 720",
            "N. Date of Competent Authority Decision: 2016-11-03",
        ]
    )
    p = _euctr_parse(txt)
    assert len(p) == 2
    assert p[0]["E.5.1 Primary end point(s)"] == "1- Change in NC\n2- Change in NPS"
    assert "E.5 End points" not in p[0]

    r = _euctr_record_row(p, _prereg_registry_fields("euctr"))
    assert r["date_registered"].iloc[0] == "2016-09-14"
    assert r["primary_outcomes"].iloc[0] == "1- Change in NC"
    assert r["sample_size"].iloc[0] == 720
    assert r["primary_outcomes_time_frame"].iloc[0] == "Week 24"
    assert r["date_authorised"].iloc[0] == "2016-11-03"
    assert r["member_states"].iloc[0] == "Portugal - INFARMED; Sweden - MPA"
    assert pd.isna(r["registered_prospectively"].iloc[0])
    assert _euctr_parse("nothing") == []


def test_euctr_info_reads_several_trials_in_one_request() -> None:
    n = 0
    orig_fetch = euctr._euctr_fetch

    def spy_fetch(keys: list[str]) -> object:
        nonlocal n
        n += 1
        return orig_fetch(keys)

    with replay("apis"), mock.patch.object(euctr, "_euctr_fetch", side_effect=spy_fetch):
        r = euctr_info(["2015-001314-10", "2012-002776-14", "2099-999999-99", "foo"])
    assert n == 1
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        "not found on EU Clinical Trials Register",
        "not a EU Clinical Trials Register number",
    ]
    assert (
        r["url"].iloc[0]
        == "https://www.clinicaltrialsregister.eu/ctr-search/search?query=eudract_number:2015-001314-10"
    )
    assert "Dupilumab" in r["title"].iloc[0]
    assert r["date_registered"].iloc[:2].tolist() == ["2016-09-14", "2012-11-06"]
    assert r["date_authorised"].iloc[:2].tolist() == ["2016-11-03", "2013-03-15"]
    assert r["sample_size"].iloc[:2].tolist() == [720, 400]
    assert r["phases"].iloc[:2].tolist() == ["Phase III", "Phase IV"]
    assert r["protocols"].iloc[:2].tolist() == [4, 3]
    assert r["acronym"].iloc[0] == "SINUS-52"
    assert "@" in r["contact"].iloc[0]
    assert r["registered_prospectively"].isna().all()


def test_prereg_check_reads_euctr_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper(
            "The trial was registered in the EU Clinical Trials Register (EudraCT 2015-001314-10)."
        )
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.summary_table["registered_after_start"].tolist() == [0]
    assert mo.registration_info["id"].tolist() == ["2015-001314-10"]
    report = report_text(mo)
    assert "registration on the EU Clinical Trials Register was read" in report
