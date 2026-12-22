"""Port of metacheck's ``tests/testthat/test-prereg-prospero.R``."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck import utils
from metacheck.archives.info_cache import _repo_info_cache_path
from metacheck.prereg import prospero
from metacheck.prereg.prospero import (
    _prospero_date,
    _prospero_key,
    _prospero_stage,
    _prospero_text,
    prospero_info,
)
from metacheck.prereg.readers import _prereg_registry_fields, _prereg_session_clear
from metacheck.prereg.registries import registration_ids
from tests.httpmock import replay


def test_prospero_info_contract() -> None:
    assert callable(prospero_info)
    with pytest.raises(ValueError, match="id must be"):
        prospero_info([1])

    with mock.patch.object(
        prospero, "_prospero_fetch", side_effect=AssertionError("no request expected")
    ):
        r = prospero_info([])
        assert len(r) == 0
        assert list(r.columns[:2]) == ["id", "url"]
        assert list(r.columns[-3:]) == [
            "registered_prospectively",
            "days_registered_after_start",
            "error",
        ]
        r2 = prospero_info("NCT01234567")
        assert r2["error"].tolist() == ["not a PROSPERO number"]
        assert pd.isna(r2["url"].iloc[0])


def test_prospero_helpers() -> None:
    assert _prospero_key(
        ["CRD42018089581", "PROSPERO record 89581", "CRD420251000000", "89581", "foo"]
    ) == ["89581", "89581", "1000000", "89581", None]
    assert _prospero_date(["12 February 2018", "02 May 2016", "1 dec 2020", "", None]) == [
        "2018-02-12",
        "2016-05-02",
        "2020-12-01",
        None,
        None,
    ]
    assert _prospero_text("<p>One &amp; two</p><ul><li>a</li><li>b</li></ul>") == "One & two\na\nb"
    assert _prospero_text("<p> </p>") is None

    stage = (
        '<table><tr class="preview-row"><td class="preview-caption">Pilot work</td>'
        '<td class="preview-border preview-green">&check;&nbsp;</td><td class="preview-green">&check;</td></tr>'
        '<tr class="preview-row"><td class="preview-caption">Formal searching/study identification</td>'
        '<td class="preview-border preview-green">&check;&nbsp;</td><td class="preview-blank"></td></tr>'
        '<tr class="preview-row"><td class="preview-caption">Data extraction or receipt of IP</td>'
        '<td class="preview-border preview-blank">&nbsp;</td><td class="preview-blank"></td></tr></table>'
    )
    assert (
        _prospero_stage(stage)
        == "Pilot work completed; Formal searching/study identification started"
    )
    assert _prospero_stage(stage.replace("preview-green", "preview-blank")) == "not started"


def test_prospero_fields_table() -> None:
    f = _prereg_registry_fields("prospero")
    assert {
        "title",
        "primary_outcomes",
        "statistical_tests",
        "date_registered",
        "review_stage",
    } <= set(f["field"])
    assert f.loc[f["field"] == "review_team", "path"].iloc[0] == "TemplateReviewTeam"
    assert f.loc[f["field"] == "contact", "path"].iloc[0] == "TemplateNamedContact"


def test_prospero_info_reads_every_version_in_one_request() -> None:
    with replay("apis"):
        r = prospero_info(
            ["CRD42016034040", "CRD 42016034040", "PROSPERO record 88609", "CRD420251000000", "foo"]
        )
    assert len(r) == 5
    assert r["id"].tolist() == [
        "CRD42016034040",
        "CRD42016034040",
        "CRD42018088609",
        "CRD420251000000",
        "foo",
    ]
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        None,
        "not found on PROSPERO",
        "not a PROSPERO number",
    ]
    assert r["url"].iloc[0] == "https://www.crd.york.ac.uk/PROSPERO/view/CRD42016034040"
    assert r["title"].iloc[0].startswith("Gabapentinoids")
    assert r["versions"].iloc[0] == 3
    assert r["version_current"].iloc[0] == "1.2"
    assert r["primary_outcomes_registered"].iloc[0].startswith("Pain Relief")
    assert r["primary_outcomes"].iloc[0].startswith("Pain relief and safety")
    assert "primary_outcomes" in r["changed_since_registration"].iloc[0]
    assert (
        r["review_stage_at_registration"].iloc[0]
        == "Pilot work started; Formal searching/study identification started"
    )
    assert bool(r["data_extraction_started_at_registration"].iloc[0]) is False
    assert r["date_registered"].iloc[0] == "2016-02-04"
    assert r["date_start"].iloc[0] == "2015-12-01"
    assert r["days_registered_after_start"].iloc[0] == 65
    assert bool(r["registered_prospectively"].iloc[0]) is True

    assert "@" in r["contact"].iloc[2]
    assert r["versions"].iloc[2] == 1
    assert pd.isna(r["changed_since_registration"].iloc[2])
    assert bool(r["data_extraction_started_at_registration"].iloc[2]) is True
    assert bool(r["registered_prospectively"].iloc[2]) is False

    with mock.patch.object(
        prospero, "_prospero_fetch", side_effect=AssertionError("no request expected")
    ):
        assert prospero_info("CRD42016034040")["title"].iloc[0] == r["title"].iloc[0]


def test_prospero_info_by_record_number_table_and_cache(tmp_path: Path) -> None:
    with utils.local_options({"metacheck.repo_info_cache.dir": str(tmp_path)}), replay("apis"):
        p = pc.test_paper(
            [
                "The review protocol is at https://www.crd.york.ac.uk/PROSPERO/display_record.php?RecordID=88609.",
                "The trial was registered as NCT01234567.",
            ]
        )
        regs = registration_ids(p)
        r = prospero_info(regs, cache=True)
        assert len(r) == 1
        assert {"paper_id", "role", "title"} <= set(r.columns)
        assert r["url"].iloc[0] == "https://www.crd.york.ac.uk/PROSPERO/view/CRD42018088609"
        assert Path(_repo_info_cache_path("prospero", "88609")).exists()

        _prereg_session_clear()
        with mock.patch.object(
            prospero, "_prospero_fetch", side_effect=AssertionError("no request expected")
        ):
            assert (
                prospero_info("CRD42018088609", cache=True)["title"].iloc[0] == r["title"].iloc[0]
            )


def test_prospero_record_link_and_crd_are_one_registration() -> None:
    p = pc.test_paper(
        [
            "The review was registered in PROSPERO (CRD42016034040).",
            "See https://www.crd.york.ac.uk/PROSPERO/display_record.php?RecordID=34040 for the protocol.",
        ]
    )
    r = registration_ids(p)
    assert r["id"].tolist() == ["CRD42016034040"]


def test_prereg_check_reads_prospero_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper(
            [
                "The review was registered in PROSPERO (CRD42016034040).",
                "See https://www.crd.york.ac.uk/PROSPERO/display_record.php?RecordID=34040 for the protocol.",
            ]
        )
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.summary_table["registered_after_start"].tolist() == [0]
    assert mo.traffic_light == "info"
    assert mo.registration_info["id"].tolist() == ["CRD42016034040"]
    report = report_text(mo)
    assert "registration on PROSPERO was read" in report
    assert "the main outcomes were changed after registration" in report
    assert "65 days after it started" in report
