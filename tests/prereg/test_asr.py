"""Port of metacheck's ``tests/testthat/test-prereg-asr.R``."""

from __future__ import annotations

from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck.prereg import asr
from metacheck.prereg.asr import _asr_key, asr_info
from tests.httpmock import replay


def test_asr_info_contract() -> None:
    assert callable(asr_info)
    with pytest.raises(ValueError, match="id must be"):
        asr_info([1])

    with mock.patch.object(asr, "_asr_fetch", side_effect=AssertionError("no request expected")):
        r = asr_info([])
        assert len(r) == 0
        r2 = asr_info("10.5281/zenodo.2669586")
        assert r2["error"].tolist() == ["not an Animal Study Registry number"]

    assert _asr_key(
        [
            "10.17590/asr.0000274",
            "https://doi.org/10.17590/ASR.0000274",
            "doi: 10.17590/asr.0000274",
            "10.17590/asr.274",
        ]
    ) == ["10.17590/asr.0000274"] * 3 + [None]


def test_asr_info_reads_dois_metadata_in_one_request() -> None:
    n = 0
    orig_fetch = asr._asr_fetch

    def spy_fetch(keys: list[str]) -> object:
        nonlocal n
        n += 1
        return orig_fetch(keys)

    with replay("apis"), mock.patch.object(asr, "_asr_fetch", side_effect=spy_fetch):
        r = asr_info(["10.17590/asr.0000274", "10.17590/asr.0000300", "10.17590/asr.0000123"])
    assert n == 1
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        "not found on Animal Study Registry",
    ]
    assert r["url"].iloc[0] == "https://doi.org/10.17590/asr.0000274"
    assert r["title"].iloc[0] == "RSV-Protect"
    assert r["date_registered"].iloc[0] == "2021-11-05"
    assert r["contact"].iloc[0] == "Matthias Tenbusch, Federal Institute for Risk Assessment"
    assert r["contact"].iloc[1] == "Saad El-Din El-Gendy"
    assert "respiratory syncytial virus" in r["conditions"].iloc[0]
    assert r["registered_prospectively"].isna().all()


def test_prereg_check_names_asr_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper(
            "The study was preregistered in the Animal Study Registry (doi: 10.17590/asr.0000274)."
        )
        mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registrations_other"].tolist() == [1]
    assert mo.registration_info["title"].tolist() == ["RSV-Protect"]
    report = report_text(mo)
    assert "registration on the Animal Study Registry was found" in report
