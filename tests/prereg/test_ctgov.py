"""Port of metacheck's ``tests/testthat/test-prereg-ctgov.R``."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import metacheck as pc
from metacheck import utils
from metacheck.archives.info_cache import _repo_info_cache_path
from metacheck.db.online import _db_snapshot_bases
from metacheck.prereg import ctgov, readers
from metacheck.prereg.ctgov import _ctgov_prospective, ctgov_info
from metacheck.prereg.readers import (
    _PREREG_SNAPSHOT_URL,
    _json_path,
    _prereg_record_row,
    _prereg_registry_fields,
    _prereg_session_clear,
    _prereg_session_env,
    _prereg_snapshot,
    _prereg_snapshot_file,
    _prereg_snapshot_online,
    _prereg_timing,
)
from metacheck.prereg.registries import _prereg_registries, registration_ids
from tests.fair.rds_writer import write_table_rds
from tests.httpmock import replay


def test_ctgov_info_contract() -> None:
    assert callable(ctgov_info)
    with pytest.raises(ValueError, match="id must be"):
        ctgov_info([1])

    with mock.patch.object(
        ctgov, "_ctgov_fetch", side_effect=AssertionError("no request expected")
    ):
        r = ctgov_info([])
        assert len(r) == 0
        assert list(r.columns[:2]) == ["id", "url"]
        assert list(r.columns[-3:]) == [
            "registered_prospectively",
            "days_registered_after_start",
            "error",
        ]
        r2 = ctgov_info("ISRCTN12345678")
        assert r2["error"].tolist() == ["not a ClinicalTrials.gov number"]
        assert pd.isna(r2["url"].iloc[0])


def test_fields_table() -> None:
    f = _prereg_registry_fields()
    assert list(f.columns) == ["registry", "format", "path", "label", "field", "type", "notes"]
    assert not f.duplicated(subset=["registry", "format", "field"]).any()
    assert set(f["type"].dropna()) <= {"character", "integer", "logical"}
    reg = _prereg_registries()
    known = set(reg["registry"].dropna()) | set(reg["read_via"].dropna())
    assert set(f["registry"].dropna()) <= known

    ct = _prereg_registry_fields("ctgov")
    assert {
        "id",
        "date_registered",
        "date_start",
        "sample_size",
        "primary_outcomes",
        "ethics_approval",
    } <= set(ct["field"])
    assert pd.isna(ct.loc[ct["field"] == "ethics_approval", "path"].iloc[0])


def test_reading_record_by_fields_table() -> None:
    rec = {
        "protocolSection": {
            "identificationModule": {"nctId": "NCT01234567", "briefTitle": "A trial"},
            "statusModule": {
                "studyFirstSubmitDate": "2020-01-05",
                "startDateStruct": {"date": "2020-02", "type": "ACTUAL"},
            },
            "designModule": {"enrollmentInfo": {"count": 120, "type": "ESTIMATED"}},
            "outcomesModule": {
                "primaryOutcomes": [
                    {"measure": "Pain", "timeFrame": "12 weeks"},
                    {"measure": "Function", "timeFrame": ""},
                ]
            },
        },
        "hasResults": False,
    }
    assert _json_path(rec, "protocolSection.identificationModule.nctId") == ["NCT01234567"]
    assert _json_path(rec, "protocolSection.outcomesModule.primaryOutcomes[].measure") == [
        "Pain",
        "Function",
    ]
    assert _json_path(rec, "protocolSection.nothing.here") == []

    row = _prereg_record_row(rec, _prereg_registry_fields("ctgov"))
    assert len(row) == 1
    assert row["title"].iloc[0] == "A trial"
    assert row["sample_size"].iloc[0] == 120
    assert row["sample_size_type"].iloc[0] == "ESTIMATED"
    assert row["primary_outcomes"].iloc[0] == "Pain\nFunction"
    assert row["primary_outcomes_time_frame"].iloc[0] == "12 weeks"
    assert bool(row["has_results"].iloc[0]) is False
    assert pd.isna(row["official_title"].iloc[0])
    assert "ethics_approval" not in row.columns


def test_registered_before_study_started() -> None:
    assert _ctgov_prospective("2020-01-05", "2020-02-01") is True
    assert _ctgov_prospective("2020-02-01", "2020-02-01") is True
    assert _ctgov_prospective("2020-03-05", "2020-02-01") is False
    assert _ctgov_prospective("2020-01-05", "2020-02") is True
    assert _ctgov_prospective("2020-03-01", "2020-02") is False
    assert _ctgov_prospective("2020-02-20", "2020-02") is None
    assert _ctgov_prospective("2020-02-20", None) is None
    assert _ctgov_prospective(["2020-01-05", "2020-03-05"], ["2020-02", "2020-02-01"]) == [
        True,
        False,
    ]


def test_ctgov_info_reads_records_in_one_request() -> None:
    with replay("apis"):
        r = ctgov_info(["NCT04582994", "nct 00000102", "NCT99999999", "foo", "NCT04582994"])
    assert len(r) == 5
    assert r["id"].tolist() == ["NCT04582994", "NCT00000102", "NCT99999999", "foo", "NCT04582994"]
    assert [None if pd.isna(v) else v for v in r["error"].tolist()] == [
        None,
        None,
        "not found on ClinicalTrials.gov",
        "not a ClinicalTrials.gov number",
        None,
    ]
    assert r["url"].iloc[0] == "https://clinicaltrials.gov/study/NCT04582994"
    assert r["title"].iloc[0] == "The Role of Beta Oscillation in Mental Time Travel"
    assert r["date_registered"].iloc[0] == "2020-10-04"
    assert r["date_start"].iloc[0] == "2019-02-01"
    assert r["sample_size"].iloc[0] == 30
    assert bool(r["registered_prospectively"].iloc[0]) is False
    assert r["days_registered_after_start"].iloc[0] == 611
    assert pd.isna(r["registered_prospectively"].iloc[1])
    assert r["date_registered"].iloc[1] == "1999-11-03"

    # read again from session without a request
    with mock.patch.object(
        ctgov, "_ctgov_fetch", side_effect=AssertionError("no request expected")
    ):
        assert ctgov_info("NCT04582994")["title"].iloc[0] == r["title"].iloc[0]


def test_ctgov_info_with_table_and_cache(tmp_path: Path) -> None:
    with utils.local_options({"metacheck.repo_info_cache.dir": str(tmp_path)}), replay("apis"):
        p = pc.test_paper(
            [
                "This trial was registered at ClinicalTrials.gov (NCT03052504).",
                "It is also registered as ISRCTN12345678.",
            ]
        )
        regs = registration_ids(p)
        r = ctgov_info(regs, cache=True)
        assert len(r) == 1
        assert {"paper_id", "role", "title", "registered_prospectively"} <= set(r.columns)
        assert r["id"].iloc[0] == "NCT03052504"
        assert bool(r["registered_prospectively"].iloc[0]) is False
        assert Path(_repo_info_cache_path("ctgov", "NCT03052504")).exists()

        _prereg_session_clear()
        with mock.patch.object(
            ctgov, "_ctgov_fetch", side_effect=AssertionError("no request expected")
        ):
            assert ctgov_info("NCT03052504", cache=True)["title"].iloc[0] == r["title"].iloc[0]


def test_ctgov_unreachable() -> None:
    with mock.patch.object(
        ctgov, "_ctgov_fetch", return_value="ClinicalTrials.gov could not be reached: timeout"
    ):
        r = ctgov_info(["NCT01234567", "NCT07654321"])
    assert r["error"].tolist() == ["ClinicalTrials.gov could not be reached: timeout"] * 2


def test_prereg_check_reads_ctgov_registration() -> None:
    from tests.prereg.conftest import report_text

    with replay("apis"):
        p = pc.test_paper(
            [
                "This trial was registered at ClinicalTrials.gov (NCT03052504).",
                "Earlier work (NCT00000102) found effects.",
                "It is also registered as ISRCTN12345678.",
            ]
        )
        mo = pc.module_run(p, "prereg_check")
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["registered_after_start"].tolist() == [1]
    assert "1 was registered after the study started." in mo.summary_text
    assert mo.registration_info["id"].tolist() == ["NCT03052504"]
    assert mo.registration_info["paper_id"].tolist() == mo.summary_table["paper_id"].tolist()
    report = report_text(mo)
    assert "registration on ClinicalTrials.gov was read" in report
    assert "162 days after it started" in report
    assert "1 registration in a registry that metacheck cannot read yet" in report
    assert "Congenital Adrenal" not in report


def test_local_rds_snapshot_is_read_instead_of_asking(tmp_path: Path) -> None:
    fields = _prereg_registry_fields("ctgov")
    snap = _prereg_timing(
        _prereg_record_row(
            {
                "protocolSection": {
                    "identificationModule": {
                        "nctId": "NCT99999901",
                        "briefTitle": "A snapshot trial",
                    },
                    "statusModule": {
                        "studyFirstSubmitDate": "2020-01-05",
                        "startDateStruct": {"date": "2020-02-01", "type": "ACTUAL"},
                    },
                }
            },
            fields,
        )
    )
    cols: dict[str, list[object]] = {}
    for c in snap.columns:
        v = snap[c].iloc[0]
        if pd.isna(v):
            cols[c] = [None]
        elif hasattr(v, "item"):
            cols[c] = [v.item()]
        else:
            cols[c] = [v]
    cols["url"] = ["https://clinicaltrials.gov/study/NCT99999901"]
    cols["snapshot_date"] = ["2026-12-17"]
    write_table_rds(tmp_path / "ctgov" / "ctgov.rds", cols)

    asked: list[str] = []
    with (
        utils.local_options({"metacheck.snapshot.dir": str(tmp_path)}),
        mock.patch.object(
            ctgov, "_ctgov_fetch", side_effect=lambda ids: (asked.extend(ids), {})[1]
        ),
    ):
        _prereg_session_clear()
        r = ctgov_info(["NCT99999901", "NCT99999902"])
    assert asked == ["NCT99999902"]
    assert r["title"].iloc[0] == "A snapshot trial"
    assert bool(r["registered_prospectively"].iloc[0]) is True
    assert pd.isna(r["error"].iloc[0])
    assert r["error"].iloc[1] == "not found on ClinicalTrials.gov"
    assert "snapshot_date" not in r.columns
    assert r["url"].iloc[0] == "https://clinicaltrials.gov/study/NCT99999901"

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with utils.local_options({"metacheck.snapshot.dir": str(empty_dir)}):
        assert _prereg_snapshot("ctgov", None) is None


def _ctgov_online_snapshot(root: Path) -> Path:
    (root / "registries" / "ctgov").mkdir(parents=True, exist_ok=True)
    rows = pd.DataFrame(
        {
            "id": ["NCT99999901", "NCT99999903"],
            "title": ["An online trial", "Another online trial"],
            "date_registered": ["2020-01-05", "2021-03-01"],
            "date_start": ["2020-02-01", "2021-01-01"],
            "registered_prospectively": [True, False],
            "registry": ["ctgov", "ctgov"],
            "snapshot_date": ["2026-12-17", "2026-12-17"],
        }
    )
    pq.write_table(
        pa.Table.from_pandas(rows, preserve_index=False),
        root / "registries" / "ctgov" / "NCT9999.parquet",
    )
    manifest = {
        "topic": "registries",
        "registries": {
            "ctgov": {
                "registry": "ctgov",
                "prefix_length": 7,
                "files": [{"path": "registries/ctgov/NCT9999.parquet", "records": 2}],
            }
        },
    }
    (root / "registries" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def test_online_snapshot_is_read_before_asking_ctgov(tmp_path: Path) -> None:
    snap_dir = _ctgov_online_snapshot(tmp_path)
    asked: list[str] = []
    read_files: list[str] = []
    orig_file = _prereg_snapshot_file

    def spy_file(base: str, rel: str, quick: bool = False) -> bytes | None:
        read_files.append(rel)
        return orig_file(base, rel, quick=quick)

    with (
        utils.local_options(
            {"metacheck.snapshot.dir": None, "metacheck.snapshot.url": str(snap_dir)}
        ),
        mock.patch.object(
            ctgov, "_ctgov_fetch", side_effect=lambda ids: (asked.extend(ids), {})[1]
        ),
        mock.patch.object(readers, "_prereg_snapshot_file", side_effect=spy_file),
    ):
        _prereg_session_clear()
        r = ctgov_info(["NCT99999901", "NCT99999902", "nct 99999903", "NCT01234567"])
        assert asked == ["NCT99999902", "NCT01234567"]
        assert [r["title"].iloc[0], r["title"].iloc[2]] == [
            "An online trial",
            "Another online trial",
        ]
        assert r["id"].iloc[2] == "NCT99999903"
        assert [
            bool(r["registered_prospectively"].iloc[0]),
            bool(r["registered_prospectively"].iloc[2]),
        ] == [
            True,
            False,
        ]
        assert pd.isna(r["error"].iloc[0]) and pd.isna(r["error"].iloc[2])
        assert r["error"].iloc[1] == "not found on ClinicalTrials.gov"
        assert r["url"].iloc[0] == "https://clinicaltrials.gov/study/NCT99999901"
        assert not ({"registry", "snapshot_date", "key"} & set(r.columns))
        assert read_files == ["registries/manifest.json", "registries/ctgov/NCT9999.parquet"]

        # cached file reused on second lookup after clearing ctgov record cache
        read_files.clear()
        asked.clear()
        _prereg_session_env("ctgov").clear()
        r2 = ctgov_info("NCT99999901")
        assert r2["title"].iloc[0] == "An online trial"
        assert read_files == []
        assert asked == []
        assert "sponsor" in r2.columns
        assert pd.isna(r2["sponsor"].iloc[0])


def test_online_snapshot_changes_index(tmp_path: Path) -> None:
    snap_dir = _ctgov_online_snapshot(tmp_path)
    day = snap_dir / "registries" / "ctgov" / "changes" / "2026-12-27"
    day.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.Table.from_pandas(
            pd.DataFrame(
                {
                    "id": ["NCT07000001", "NCT99999903"],
                    "title": ["A new trial", "Another online trial, changed"],
                    "registry": ["ctgov", "ctgov"],
                    "snapshot_date": ["2026-12-27", "2026-12-27"],
                }
            ),
            preserve_index=False,
        ),
        day / "NCT0.parquet",
    )
    pq.write_table(
        pa.Table.from_pandas(
            pd.DataFrame(
                {
                    "id": ["NCT07000001", "NCT99999903"],
                    "path": [
                        "registries/ctgov/changes/2026-12-27/NCT0.parquet",
                        "registries/ctgov/changes/2026-12-27/NCT0.parquet",
                    ],
                }
            ),
            preserve_index=False,
        ),
        snap_dir / "registries" / "ctgov" / "changes" / "index.parquet",
    )
    man_path = snap_dir / "registries" / "manifest.json"
    m = json.loads(man_path.read_text(encoding="utf-8"))
    m["registries"]["ctgov"]["changes"] = {
        "records": 2,
        "index": {"path": "registries/ctgov/changes/index.parquet"},
        "days": [
            {
                "date": "2026-12-27",
                "prefix_length": 4,
                "files": [{"path": "registries/ctgov/changes/2026-12-27/NCT0.parquet"}],
            }
        ],
    }
    man_path.write_text(json.dumps(m), encoding="utf-8")

    asked: list[str] = []
    read_files: list[str] = []
    orig_file = _prereg_snapshot_file

    def spy_file(base: str, rel: str, quick: bool = False) -> bytes | None:
        read_files.append(rel)
        return orig_file(base, rel, quick=quick)

    with (
        utils.local_options(
            {"metacheck.snapshot.dir": None, "metacheck.snapshot.url": str(snap_dir)}
        ),
        mock.patch.object(
            ctgov, "_ctgov_fetch", side_effect=lambda ids: (asked.extend(ids), {})[1]
        ),
        mock.patch.object(readers, "_prereg_snapshot_file", side_effect=spy_file),
    ):
        _prereg_session_clear()
        r = ctgov_info(["NCT99999901", "NCT99999903", "NCT07000001"])
        assert r["title"].tolist() == [
            "An online trial",
            "Another online trial, changed",
            "A new trial",
        ]
        assert asked == []
        assert set(read_files) == {
            "registries/manifest.json",
            "registries/ctgov/changes/index.parquet",
            "registries/ctgov/changes/2026-12-27/NCT0.parquet",
            "registries/ctgov/NCT9999.parquet",
        }

        # unreadable changes file falls back to registry file
        (day / "NCT0.parquet").unlink()
        _prereg_session_clear()
        r2 = ctgov_info(["NCT99999903", "NCT07000001"])
        assert r2["title"].iloc[0] == "Another online trial"
        assert asked == ["NCT07000001"]

        # without changes in manifest, only registry file is read
        del m["registries"]["ctgov"]["changes"]
        man_path.write_text(json.dumps(m), encoding="utf-8")
        _prereg_session_clear()
        read_files.clear()
        r3 = ctgov_info("NCT99999903")
        assert r3["title"].iloc[0] == "Another online trial"
        assert read_files == ["registries/manifest.json", "registries/ctgov/NCT9999.parquet"]


def test_without_online_snapshot_ctgov_is_asked(tmp_path: Path) -> None:
    asked: list[str] = []
    read_count = 0

    def fail_get(url: str, name: str, **kwargs: object) -> str:
        nonlocal read_count
        read_count += 1
        return "the snapshot could not be reached: timeout"

    with (
        mock.patch.object(
            ctgov, "_ctgov_fetch", side_effect=lambda ids: (asked.extend(ids), {})[1]
        ),
        mock.patch.object(readers, "_prereg_get", side_effect=fail_get),
    ):
        for off in (False, ""):
            with utils.local_options({"metacheck.snapshot.url": off}):
                ctgov_info("NCT99999901")
                assert read_count == 0

        with utils.local_options({"metacheck.snapshot.url": "https://snapshots.example.org/data/"}):
            _prereg_session_clear()
            asked.clear()
            ctgov_info("NCT99999901")
            assert asked == ["NCT99999901"]
            assert read_count == 1
            ctgov_info("NCT99999904")
            assert read_count == 1

    with utils.local_options({"metacheck.snapshot.url": str(tmp_path)}):
        _prereg_session_clear()
        assert _prereg_snapshot_online("ctgov", ["NCT99999901"], None, ["id"]) == {}
        (tmp_path / "registries").mkdir()
        (tmp_path / "registries" / "manifest.json").write_text(
            '{"registries": {"prospero": {"prefix_length": 3, "files": []}}}', encoding="utf-8"
        )
        _prereg_session_clear()
        assert _prereg_snapshot_online("ctgov", ["NCT99999901"], None, ["id"]) == {}


def test_online_snapshot_address_and_file_names(tmp_path: Path) -> None:
    urls: list[str] = []
    with mock.patch.object(
        readers,
        "_prereg_get",
        side_effect=lambda url, name, **kw: (urls.append(url), "not found on the snapshot")[1],
    ):
        assert _prereg_snapshot_file("https://example.org/data", "registries/manifest.json") is None
    assert urls == ["https://example.org/data/registries/manifest.json"]
    assert _PREREG_SNAPSHOT_URL.endswith("scienceverse/snapshots/data")

    (tmp_path / "registries" / "x").mkdir(parents=True)
    pq.write_table(
        pa.Table.from_pandas(
            pd.DataFrame({"id": ["AB/12-3"], "title": ["slash"]}), preserve_index=False
        ),
        tmp_path / "registries" / "x" / "AB_1.parquet",
    )
    (tmp_path / "registries" / "manifest.json").write_text(
        json.dumps(
            {
                "registries": {
                    "x": {
                        "prefix_length": 4,
                        "files": [{"path": "registries/x/AB_1.parquet"}],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with utils.local_options({"metacheck.snapshot.url": str(tmp_path)}):
        _prereg_session_clear()
        got = _prereg_snapshot_online("x", ["AB/12-3"], None, ["id", "title"])
        assert got["AB/12-3"]["title"].iloc[0] == "slash"


def test_online_snapshots_eosc_first_then_github() -> None:
    with utils.local_options({"metacheck.snapshot.url": None}):
        assert _db_snapshot_bases() == [
            "https://s3.eu-1.iaas.open-science-cloud.ec.europa.eu/metacheck",
            "https://raw.githubusercontent.com/scienceverse/snapshots/data",
        ]
    with utils.local_options(
        {"metacheck.snapshot.url": ["https://a.example.org/data/", "/some/folder"]}
    ):
        assert _db_snapshot_bases() == ["https://a.example.org/data", "/some/folder"]
    for off in (False, "", []):
        with utils.local_options({"metacheck.snapshot.url": off}):
            assert _db_snapshot_bases() == []


def test_registry_file_failover_between_snapshot_bases(tmp_path: Path) -> None:
    good = _ctgov_online_snapshot(tmp_path / "good")
    urls: list[str] = []
    seen_quick: list[bool] = []

    def fail_get(url: str, name: str, *, quick: bool = False, **kw: object) -> str:
        urls.append(url)
        seen_quick.append(quick)
        return "the snapshot could not be reached: timeout"

    with mock.patch.object(readers, "_prereg_get", side_effect=fail_get):
        with utils.local_options(
            {"metacheck.snapshot.url": ["https://down.example.org/data", str(good)]}
        ):
            _prereg_session_clear()
            got = _prereg_snapshot_online("ctgov", ["NCT99999901"], None, ["id", "title"])
            assert got["NCT99999901"]["title"].iloc[0] == "An online trial"
            assert urls == ["https://down.example.org/data/registries/manifest.json"]
            assert seen_quick == [True]
            env = _prereg_session_env("snapshots_online")
            assert env["base"] == str(good)
            _prereg_snapshot_online("ctgov", ["NCT99999903"], None, ["id", "title"])
            assert len(urls) == 1

    # first address has manifest but not a parquet file -> failover to second
    partial = tmp_path / "partial"
    (partial / "registries").mkdir(parents=True)
    (partial / "registries" / "manifest.json").write_bytes(
        (good / "registries" / "manifest.json").read_bytes()
    )
    with utils.local_options({"metacheck.snapshot.url": [str(partial), str(good)]}):
        _prereg_session_clear()
        got = _prereg_snapshot_online("ctgov", ["NCT99999903"], None, ["id", "title"])
        assert got["NCT99999903"]["title"].iloc[0] == "Another online trial"
        env = _prereg_session_env("snapshots_online")
        assert env["base"] == str(good)
        assert env["others"] == [str(partial)]

    empty = tmp_path / "empty"
    empty.mkdir()
    with utils.local_options({"metacheck.snapshot.url": [str(partial), str(empty)]}):
        _prereg_session_clear()
        assert _prereg_snapshot_online("ctgov", ["NCT99999901"], None, ["id"]) == {}
