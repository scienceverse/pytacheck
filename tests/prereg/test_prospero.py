"""Port of metacheck's ``tests/testthat/test-prereg-prospero.R``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from metacheck import utils
from metacheck.archives.info_cache import _repo_info_cache_path
from metacheck.prereg import prospero
from metacheck.prereg.prospero import (
    _prospero_date,
    _prospero_fields,
    _prospero_key,
    _prospero_record_row,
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


def _record(**sections: str) -> dict[str, Any]:
    """PROSPERO's answer for a record with one version, from ``{section: HTML}``."""
    content = [
        {
            "TemplateSection": f"Template{name}",
            "PublishedHTML": [{"VersionID": 1, "MinorVersionID": 0, "PublishedHTML": html}],
        }
        for name, html in sections.items()
    ]
    return {"record": {}, "json": [{"blockcontent": content}]}


def test_id_from_a_citation_with_characters_outside_the_basic_plane() -> None:
    # bold mathematical letters in an author's name (CRD420261338806)
    cite = (
        "<p><span>\U0001d403\U0001d422\U0001d427</span>. A review. PROSPERO 2026 CRD420261338806 "
        'Available from: <a href="https://www.crd.york.ac.uk/PROSPERO/view/CRD420261338806">link</a></p>'
    )
    row = _prospero_record_row(_record(ProsperoFullCitation=cite), _prospero_fields())
    assert row["id"].tolist() == ["CRD420261338806"]


@pytest.mark.parametrize(
    ("submitted", "published", "start", "registered", "days"),
    [
        # CRD42016047186
        (
            "The record has not been submitted",
            "29 November 2016",
            "01 September 2016",
            "2016-11-29",
            89,
        ),
        # CRD42018038040
        ("01 January 1900", "22 May 2018", "18 February 2018", "2018-05-22", 93),
        # CRD42016034040
        ("09 December 2018", "04 February 2016", "01 December 2015", "2016-02-04", 65),
        ("12 February 2018", "14 March 2018", "01 March 2018", "2018-02-12", -17),
        # the day of publication may be a placeholder as well
        ("12 March 2018", "01 January 1900", "01 March 2018", "2018-03-12", 11),
        ("01 January 1900", "01 January 1900", "01 March 2018", None, None),
        ("The record has not been submitted", "", "01 March 2018", None, None),
        ("31 December 2010", "03 January 2011", "02 January 2011", "2011-01-03", 1),
        ("01 January 2011", "03 January 2011", "02 January 2011", "2011-01-01", -1),
    ],
)
def test_date_of_registration(
    submitted: str, published: str, start: str, registered: str | None, days: int | None
) -> None:
    body = _record(
        FirstSubmitted=f"<p>{submitted}</p>",
        FirstPublished=f"<p>{published}</p>",
        ReviewTimeline=f"<p>Start date: {start}. End date: 30 January 2019</p>",
    )
    row = _prospero_record_row(body, _prospero_fields()).iloc[0]
    assert (None if pd.isna(row["date_registered"]) else row["date_registered"]) == registered
    assert (
        None if pd.isna(row["days_registered_after_start"]) else row["days_registered_after_start"]
    ) == days
    assert pd.isna(row["registered_prospectively"]) == (days is None)
    # what PROSPERO shows as the day of publication stays
    assert pd.isna(row["date_first_posted"]) == (published == "")


def test_review_is_read_from_the_online_snapshot_by_its_crd_number(tmp_path: Path) -> None:
    pytest.importorskip("pyarrow")
    # the files are named by the start of the CRD number, the key is the record number
    folder = tmp_path / "registries" / "prospero"
    folder.mkdir(parents=True)
    pd.DataFrame(
        {
            "id": ["CRD42018088609", "CRD42018088700"],
            "title": ["An online review", "Another online review"],
            "date_registered": ["2018-02-12", "2018-03-01"],
            "registry": "prospero",
            "snapshot_date": "2026-12-21",
        }
    ).to_parquet(folder / "CRD42018088.parquet", index=False)
    files = [{"path": "registries/prospero/CRD42018088.parquet", "records": 2}]
    entry = {"registry": "prospero", "prefix_length": 11, "files": files}
    (tmp_path / "registries" / "manifest.json").write_text(
        json.dumps({"topic": "registries", "registries": {"prospero": entry}}), encoding="utf-8"
    )
    asked: list[str] = []

    def fetch(id: str) -> str:
        asked.append(id)
        return "not found on PROSPERO"

    with (
        utils.local_options({"metacheck.snapshot.url": str(tmp_path)}),
        mock.patch.object(prospero, "_prospero_fetch", fetch),
    ):
        r = prospero_info(["crd 42018088609", "CRD42018088700", "CRD42018088999", "12345"])
        assert r["title"].tolist()[:2] == ["An online review", "Another online review"]
        assert r["date_registered"].iloc[0] == "2018-02-12"
        # only the review that is not in the file, and the record number alone, are asked for
        assert asked == ["CRD42018088999", "12345"]
        assert r["error"].isna().tolist() == [True, True, False, False]
        assert set(r["error"].iloc[2:]) == {"not found on PROSPERO"}

        # a record number is found when the CRD number is given as well
        asked.clear()
        _prereg_session_clear()
        r = prospero_info(["PROSPERO record 88609", "CRD42018088609"])
        assert r["title"].tolist() == ["An online review"] * 2
        assert asked == []
