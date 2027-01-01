"""Tests for metacheck.archives.fsd (R/archive-fsd.R has no testthat file upstream)."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.archives.fsd import _fsd_ddi_xml, _fsd_info, _fsd_study_id, fsd_info, fsd_links


def test_study_ids() -> None:
    assert _fsd_study_id("https://services.fsd.tuni.fi/catalogue/FSD2653?lang=en") == "FSD2653"
    assert _fsd_study_id("https://doi.org/10.60686/t-fsd2653") == "FSD2653"
    assert _fsd_study_id("urn.fi/urn:nbn:fi:fsd:T-FSD3136") == "FSD3136"
    assert _fsd_study_id("fsd_1234567") == "FSD123456"
    assert _fsd_study_id("FSD12") is None
    assert _fsd_study_id(None) is None
    # U44: a vector gives a list aligned with it (metacheck drops non-matches
    # and fails on two ids)
    assert _fsd_study_id(["x", "FSD1234"]) == [None, "FSD1234"]
    assert _fsd_study_id(["FSD1234", "FSD5678"]) == ["FSD1234", "FSD5678"]
    assert _fsd_study_id([]) == []


def test_links() -> None:
    paper = pc.test_paper(
        ["The data (FSD2653) are at services.fsd.tuni.fi/catalogue/FSD2653/."],
        ["https://doi.org/10.60686/t-fsd2653", "https://osf.io/x"],
    )
    assert fsd_links(paper)["href"].tolist() == [
        "https://doi.org/10.60686/t-fsd2653",
        "FSD2653",
    ]


def test_ddi_record_is_namespace_stripped(mock_api: object) -> None:
    doc = _fsd_ddi_xml("FSD2653")
    assert not isinstance(doc, str)
    assert doc.tag == "codeBook"
    assert _fsd_ddi_xml("FSD9999") == "unfound"


def test_private_info(mock_api: object) -> None:
    info = _fsd_info("https://doi.org/10.60686/t-fsd2653")
    assert info["FSD_title"].iloc[0] == "Finnish National Election Study 2011"  # not the DDI's own
    assert info["FSD_doi"].iloc[0] == "10.60686/t-fsd2653"
    assert info["FSD_access"].iloc[0].startswith("The dataset is (B)")
    files = info["files"].iloc[0]
    assert files["name"].tolist() == ["daF2653_eng.sav", "daF2653_fin.por"]
    assert files["format"].tolist()[0] == "SPSS" and pd.isna(files["format"].iloc[1])
    assert files["cases"].tolist() == [1298, 12]  # as.integer() truncates
    assert files["variables"].tolist()[0] == 312 and pd.isna(files["variables"].iloc[1])

    sparse = _fsd_info("FSD1111")
    assert sparse[["FSD_title", "FSD_doi", "FSD_access"]].isna().all(axis=None)
    assert len(sparse["files"].iloc[0]) == 0

    with pytest.warns(UserWarning, match="could not be found"):
        assert _fsd_info("FSD9999")["error"].iloc[0] == "unfound"
    with pytest.warns(UserWarning, match="is not a valid FSD study reference"):
        assert _fsd_info("https://example.org")["error"].iloc[0] == "unfound"


def test_info_table_and_every_link(mock_api: object) -> None:
    info = fsd_info(["FSD2653", "https://doi.org/10.60686/t-fsd1111", None, "FSD2653"])
    assert info["fsd_url"].tolist() == ["FSD2653", "https://doi.org/10.60686/t-fsd1111"]
    # a link that fails no longer leaves the links after it without information
    # (metacheck 0.5); `title` holds what `FSD_title` holds, and `error` is always there
    with pytest.warns(UserWarning):
        both = fsd_info(["nope", "FSD2653"])
    assert both["error"].tolist()[0] == "unfound"
    assert pd.isna(both["error"].tolist()[1])
    assert both["title"].tolist()[1] == both["FSD_title"].tolist()[1]
    assert both["title"].notna().tolist() == [False, True]
    with pytest.raises(TypeError):
        fsd_info(None)


def test_info_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: False)
    with pytest.raises(ConnectionError, match="FSD"):
        fsd_info("FSD2653")
