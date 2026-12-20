"""Port of metacheck's ``tests/testthat/test-prereg-isrctn.R``."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck import utils
from metacheck.archives.info_cache import _repo_info_cache_path
from metacheck.prereg import isrctn
from metacheck.prereg.isrctn import _isrctn_key, isrctn_info
from metacheck.prereg.readers import (
    _prereg_first_number,
    _prereg_inline_history,
    _prereg_registry_fields,
    _prereg_session_clear,
)
from metacheck.prereg.registries import registration_ids
from tests.httpmock import replay


def test_isrctn_info_contract() -> None:
    assert callable(isrctn_info)
    with pytest.raises(ValueError, match="id must be"):
        isrctn_info([1])

    with mock.patch.object(
        isrctn, "_isrctn_fetch", side_effect=AssertionError("no request expected")
    ):
        r = isrctn_info([])
        assert len(r) == 0
        assert list(r.columns[:2]) == ["id", "url"]
        assert list(r.columns[-3:]) == [
            "registered_prospectively",
            "days_registered_after_start",
            "error",
        ]
        r2 = isrctn_info("NCT01234567")
        assert r2["error"].tolist() == ["not an ISRCTN number"]
        assert pd.isna(r2["url"].iloc[0])


def test_isrctn_helpers() -> None:
    assert _isrctn_key(
        [
            "ISRCTN17573805",
            "ISRCTN 17573805",
            "isrctn17573805",
            "17573805",
            "ISRCTN1757380",
            "NCT01234567",
        ]
    ) == ["17573805", "17573805", "17573805", "17573805", None, None]

    h = _prereg_inline_history(
        "Current primary outcome measure as of 30/04/2024:\n\nPain at 6 weeks\n\n_____\n\n"
        "Previous primary outcome measure:\n\nPain at 12 weeks"
    )
    assert h == {"current": "Pain at 6 weeks", "registered": "Pain at 12 weeks", "changed": True}
    assert _prereg_inline_history("Pain at 6 weeks") == {
        "current": "Pain at 6 weeks",
        "registered": "Pain at 6 weeks",
        "changed": False,
    }

    assert _prereg_first_number("1500 (500 per arm)") == 1500
    assert _prereg_first_number("1,200 adults") == 1200
    assert _prereg_first_number("not given") is None


def test_isrctn_fields_table() -> None:
    f = _prereg_registry_fields("isrctn")
    assert {
        "title",
        "primary_outcomes",
        "date_registered",
        "date_start",
        "sample_size",
        "contact",
    } <= set(f["field"])
    assert f.loc[f["field"] == "date_registered", "path"].iloc[0] == "trial/isrctn/@dateAssigned"
    assert f.loc[f["field"] == "sample_size", "type"].iloc[0] == "integer"


def test_isrctn_info_reads_several_trials_in_one_request() -> None:
    n = 0
    orig_fetch = isrctn._isrctn_fetch

    def spy_fetch(keys: list[str]) -> object:
        nonlocal n
        n += 1
        return orig_fetch(keys)

    with replay("apis"), mock.patch.object(isrctn, "_isrctn_fetch", side_effect=spy_fetch):
        r = isrctn_info(
            ["ISRCTN17573805", "ISRCTN20141297", "ISRCTN 71674628", "ISRCTN00000000", "foo"]
        )
    assert n == 1
    assert len(r) == 5
    assert r["id"].tolist() == [
        "ISRCTN17573805",
        "ISRCTN20141297",
        "ISRCTN71674628",
        "ISRCTN00000000",
        "foo",
    ]
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        None,
        "not found on ISRCTN",
        "not an ISRCTN number",
    ]
    assert r["url"].iloc[0] == "https://www.isrctn.com/ISRCTN17573805"
    assert r["title"].iloc[0].startswith("The CIPHER study")
    assert r["date_registered"].iloc[0] == "2018-02-01"
    assert r["date_start"].iloc[0] == "2017-12-11"
    assert r["days_registered_after_start"].iloc[0] == 52
    assert bool(r["registered_prospectively"].iloc[0]) is False
    assert r["sample_size"].iloc[0] == 4000
    assert r["study_type"].iloc[0] == "Observational"

    assert "clinically confirmed PSH" in r["research_questions"].iloc[0]
    assert "radiologically confirmed PSH" in r["research_questions_registered"].iloc[0]
    assert "Previous" not in r["research_questions"].iloc[0]
    assert "primary_outcomes" in r["changed_since_registration"].iloc[0]
    assert pd.isna(r["changed_since_registration"].iloc[1])
    assert r["primary_outcomes_registered"].iloc[1] == r["primary_outcomes"].iloc[1]

    assert "Lucy Ellis (Scientific)" in r["contact"].iloc[0]
    assert "@" in r["contact"].iloc[0]
    assert "Protocol" in r["documents"].iloc[0]

    with mock.patch.object(
        isrctn, "_isrctn_fetch", side_effect=AssertionError("no request expected")
    ):
        assert isrctn_info("ISRCTN17573805")["title"].iloc[0] == r["title"].iloc[0]


def test_isrctn_info_with_table_and_cache(tmp_path: Path) -> None:
    with utils.local_options({"metacheck.repo_info_cache.dir": str(tmp_path)}), replay("apis"):
        p = pc.test_paper(
            [
                "The trial was registered as ISRCTN17573805.",
                "The review was registered in PROSPERO (CRD42016034040).",
            ]
        )
        regs = registration_ids(p)
        r = isrctn_info(regs, cache=True)
        assert len(r) == 1
        assert {"paper_id", "role", "title"} <= set(r.columns)
        assert Path(_repo_info_cache_path("isrctn", "17573805")).exists()

        _prereg_session_clear()
        with mock.patch.object(
            isrctn, "_isrctn_fetch", side_effect=AssertionError("no request expected")
        ):
            assert isrctn_info("ISRCTN17573805", cache=True)["title"].iloc[0] == r["title"].iloc[0]


def test_isrctn_error_for_all_of_a_request() -> None:
    with mock.patch.object(
        isrctn, "_isrctn_fetch", return_value="ISRCTN could not be reached: timeout"
    ):
        r = isrctn_info(["ISRCTN17573805", "ISRCTN20141297"])
    assert r["error"].tolist() == ["ISRCTN could not be reached: timeout"] * 2
    assert r["id"].tolist() == ["ISRCTN17573805", "ISRCTN20141297"]


def test_prereg_check_reads_isrctn_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper("The trial was registered as ISRCTN17573805.")
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.summary_table["registered_after_start"].tolist() == [1]
    assert mo.traffic_light == "yellow"
    assert mo.registration_info["id"].tolist() == ["ISRCTN17573805"]
    report = report_text(mo)
    assert "registration on ISRCTN was read" in report
    assert "52 days after recruitment started" in report
    assert "the primary outcomes were changed after registration" in report
