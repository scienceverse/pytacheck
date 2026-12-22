"""Port of metacheck's ``tests/testthat/test-prereg-inplasy.R``."""

from __future__ import annotations

from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck.prereg import inplasy
from metacheck.prereg.inplasy import (
    _inplasy_key,
    _inplasy_pdf_text,
    _inplasy_sections,
    _inplasy_url,
    inplasy_info,
)
from tests.httpmock import replay


def test_inplasy_info_contract() -> None:
    assert callable(inplasy_info)
    with pytest.raises(ValueError, match="id must be"):
        inplasy_info([1])

    with mock.patch.object(
        inplasy, "_inplasy_fetch", side_effect=AssertionError("no request expected")
    ):
        r = inplasy_info([])
        assert len(r) == 0
        r2 = inplasy_info("NCT01234567")
        assert r2["error"].tolist() == ["not an INPLASY number"]

    assert _inplasy_key(
        [
            "INPLASY202050001",
            "inplasy 202050001",
            "10.37766/inplasy2020.5.0001",
            "https://doi.org/10.37766/inplasy2025.10.0001",
            "INPLASY2020",
        ]
    ) == ["INPLASY202050001", "INPLASY202050001", "INPLASY202050001", "INPLASY2025100001", None]

    assert _inplasy_url(["INPLASY202050001", "INPLASY2025100001"]) == [
        "https://inplasy.com/inplasy-2020-5-0001/",
        "https://inplasy.com/inplasy-2025-10-0001/",
    ]


def test_inplasy_sections_and_columns() -> None:
    labels = [
        "Review question / Objective",
        "Main outcome(s)",
        "Conflicts of interest",
        "Review Stage at time of this submission",
        "Support",
    ]
    old = "\n".join(
        [
            "Review question / Objective: Is it safe? INTRODUCTION",
            "Review Stage at time of this\nsubmission: The review has not yet started.",
            "Review question / Objective: Is massage safe?",
            "Main outcome(s): Weekly bowel movements.",
        ]
    )
    s = _inplasy_sections(old, labels)
    assert s["Review question / Objective"] == "Is massage safe?"
    assert s["Review Stage at time of this submission"] == "The review has not yet started."
    assert s["Main outcome(s)"] == "Weekly bowel movements."

    new = "\n".join(
        [
            "Support - California Northstate University.",
            "Review Stage at time of this submission - Completed but not published.",
            "R\n eview question / Objective In patients with eating disorders?",
            "Main outcome(s) Percentage change from baseline.",
        ]
    )
    s2 = _inplasy_sections(new, labels)
    assert s2["Support"] == "California Northstate University."
    assert s2["Review Stage at time of this submission"] == "Completed but not published."
    assert s2["Review question / Objective"] == "In patients with eating disorders?"
    assert s2["Main outcome(s)"] == "Percentage change from baseline."
    assert _inplasy_sections("nothing here", labels) == {}

    # two-column page is read column by column
    page = "\n".join(f"{f'left {i}':<50}right {i}" for i in range(1, 5)) + "\n" + "x" * 70
    txt = _inplasy_pdf_text(page)
    assert "left 4\n" in txt
    assert txt.index("left 4") < txt.index("right 1")

    # narrow 2-space gutter on one line must not slice mid-word when scores tie
    narrow = "\n".join(
        [
            "    INTRODUCTION                              Condition being studied: Functional",
            "                                              constipation (FC) is a prevalent",
            "    Review question / Objective: Is massage  disease that affects a considerable",
            "    treatment effectiveness and safe for      proportion of the population.",
            "    patients?                                 Persistent FC reduces quality",
            "                                              of life and influences physical",
        ]
    )
    narrow_sec = _inplasy_sections(_inplasy_pdf_text(narrow), [*labels, "Condition being studied"])
    assert (
        narrow_sec["Review question / Objective"]
        == "Is massage treatment effectiveness and safe for patients?"
    )

    # running banner split at any point across columns must strip cleanly without eating value
    for frag in (
        "of Registered Systematic Review and Meta-analysis Protocols Title",
        "f Registered Systematic Review and Meta-analysis Protocols Title",
        "Registered Systematic Review and Meta-analysis Protocols Title",
        "tered Systematic Review and Meta-analysis Protocols Title",
        "Systematic Review and Meta-analysis Protocols Title",
    ):
        got = _inplasy_sections(f"Conflicts of interest: No. {frag}", labels)
        assert got["Conflicts of interest"] == "No."


def test_inplasy_info_reads_protocol_pdf() -> None:
    with replay("apis"):
        r = inplasy_info(["INPLASY202050001", "10.37766/inplasy2020.5.0001", "INPLASY202099999"])
    assert r["id"].tolist() == ["INPLASY202050001", "INPLASY202050001", "INPLASY202099999"]
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        "not found on INPLASY",
    ]
    assert r["url"].iloc[0] == "https://inplasy.com/inplasy-2020-5-0001/"
    assert r["title"].iloc[0].startswith("Short and long-term efficacy of massage")
    assert r["date_registered"].iloc[0] == "2020-05-01"
    assert (
        r["research_questions"].iloc[0]
        == "Is massage treatment effectiveness and safe for patients?"
    )
    assert "weekly spontaneous bowel movements" in r["primary_outcomes"].iloc[0]
    assert (
        r["statistical_tests"]
        .iloc[0]
        .startswith("Data analysis will be performed with Review Manager")
    )
    assert r["review_stage"].iloc[0] == "The review has not yet started."
    assert r["conflicts_of_interest"].iloc[0] == "No."
    assert r["contact"].iloc[0] == "Ying Tang, 894736772@qq.com"
    assert r["language_restriction"].iloc[0] == "English and Chinese."
    assert pd.isna(r["registered_prospectively"].iloc[0])


def test_prereg_check_reads_inplasy_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper("The protocol was registered on INPLASY (INPLASY202050001).")
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    report = report_text(mo)
    assert "registration on INPLASY was read" in report
    assert "The review has not yet started." in report
