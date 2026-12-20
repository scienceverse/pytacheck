"""Ports of test-db-retractionwatch.R and test-db-replications.R, plus the
bundled-database loader, refresh and update tests."""

from __future__ import annotations

import datetime as dt
import gzip
import os
import re
import time
from pathlib import Path

import httpx
import orjson
import pandas as pd
import pytest
import respx

from metacheck.db import databases, replications, retractionwatch
from tests.db.conftest import DATA

# retractionwatch -----------------------------------------------------------------


def test_retractionwatch_defaults() -> None:
    rw = retractionwatch.retractionwatch()
    assert list(rw.columns) == ["doi", "retractionwatch", "retraction_date"]
    assert len(rw) >= 44784
    assert str(rw["doi"].dtype) == "string"
    pd.testing.assert_frame_equal(rw, retractionwatch.rw())
    assert retractionwatch.rw_date() == rw.attrs["date"]
    assert isinstance(retractionwatch.rw_date(), dt.date)


def test_retractionwatch_has_no_blank_doi() -> None:
    # U15: metacheck keeps the notice whose DOI is "", so joins on doi matched
    # every reference without a DOI
    rw = retractionwatch.retractionwatch()
    doi = rw["doi"]
    assert not (doi.isna() | (doi.str.strip() == "")).any()


def test_retractionwatch_returns_independent_copies() -> None:
    a = retractionwatch.retractionwatch()
    a.loc[0, "doi"] = "changed"
    a["extra"] = 1
    b = retractionwatch.retractionwatch()
    assert b.loc[0, "doi"] != "changed"
    assert "extra" not in b.columns


def test_retractionwatch_lookup() -> None:
    rw = retractionwatch.retractionwatch()
    hit = rw[rw["doi"] == "10.1177/0956797614520714"]
    assert hit["retractionwatch"].tolist() == ["Retraction"]


# FLoRA ------------------------------------------------------------------------------


def test_flora() -> None:
    f = replications.FLoRA()
    assert len(f) >= 2800  # might get larger in the future
    assert list(f.columns) == [
        "doi_o",
        "apa_ref_o",
        "doi_r",
        "apa_ref_r",
        "url_r",
        "title_r",
        "alt_identifier_r",
        "outcome",
        "outcome_quote",
        "type",
    ]
    d = replications.FLoRA_date()
    assert re.match(r"\d{4}-\d{2}-\d{2}", d.isoformat())
    assert f.attrs["date"] == d
    # names the version (the day FORRT prepared it, or a Zenodo version) and where it comes from
    assert re.match(r"^\d{4}[.-]\d{2}[.-]\d+$", f.attrs["version"])
    assert re.match(r"^https://", f.attrs["source"])
    # a reproduction has an outcome (the release leaves outcome empty for it)
    assert f.loc[f["type"] == "reproduction", "outcome"].notna().all()


def test_flora_summarise_keeps_usable_rows_and_combines_reproduction_outcomes() -> None:
    raw = pd.DataFrame(
        {
            "doi_o": ["10.1/a", "10.1/b", None, "10.1/d", "10.1/a"],
            "apa_ref_o": "Ref O",
            "doi_r": ["10.2/a", None, "10.2/c", None, "10.2/a"],
            "apa_ref_r": "Ref R",
            "url_r": [None, "https://osf.io/abcde/", None, None, None],
            "title_r": "Title R",
            "alt_identifier_r": [
                "10.31234/osf.io/abcde",
                None,
                None,
                None,
                "10.31234/osf.io/abcde",
            ],
            "outcome": ["successful", None, "failed", "failed", "successful"],
            "outcome_quote": ["q", None, "q", "q", "q"],
            "type": ["replication", "reproduction", "replication", "replication", "replication"],
            "outcome_computation": [None, "computationally reproducible", None, None, None],
            "outcome_computational_quote": [None, "same numbers", None, None, None],
            "outcome_robustness": [None, "not checked", None, None, None],
            "outcome_robustness_quote": None,
            "source": "FReD",
        }
    )
    f = replications._summarise(raw)
    # no original DOI, no replication DOI or URL, and a duplicate are left out
    assert f["doi_o"].tolist() == ["10.1/a", "10.1/b"]
    assert f["outcome"].tolist() == [
        "successful",
        "computationally reproducible, robustness not checked",
    ]
    assert f["outcome_quote"].tolist()[1] == "Computational reproducibility: same numbers"


def test_flora_uses_a_download_from_the_same_or_a_later_release_date() -> None:
    builtin = replications.FLoRA()
    date = builtin.attrs["date"]
    path = databases.user_database_path("FLoRA")

    stamp = [time.time_ns()]

    def save_copy(frame: pd.DataFrame, day: dt.date) -> None:
        databases.write_database(frame, path, "FLoRA", day)
        # the read cache is keyed on mtime and size: two copies of one size written
        # within the file system's timestamp resolution would read as the first
        stamp[0] += 10**9
        os.utime(path, ns=(stamp[0], stamp[0]))

    # a release from the same day or later is used
    later = builtin.iloc[:10].reset_index(drop=True)
    save_copy(later, date)
    assert len(replications.FLoRA()) == 10
    save_copy(later, date + dt.timedelta(days=1))
    assert len(replications.FLoRA()) == 10
    assert replications.FLoRA_date() == date + dt.timedelta(days=1)
    # but not an earlier one (downloaded before metacheck was updated)
    save_copy(later, date - dt.timedelta(days=1))
    assert len(replications.FLoRA()) == len(builtin)
    # nor a former OSF download (lacks columns metacheck uses, dated by download day)
    osf = later.drop(columns=["title_r", "alt_identifier_r"])
    save_copy(osf, dt.date.today() + dt.timedelta(days=1))
    assert len(replications.FLoRA()) == len(builtin)


def test_miscite() -> None:
    m = databases.miscite()
    assert list(m.columns) == ["doi", "reftext", "warning"]
    assert m["doi"].tolist() == [
        "10.1525/collabra.33267",
        "10.1016/j.jml.2012.11.001",
        "10.1371/journal.pone.0090779",
    ]
    assert m.attrs["date"] is None


# refreshed copies in the user data directory ---------------------------------------


def _write_user_copy(name: str, date: dt.date, frame: pd.DataFrame) -> Path:
    return databases.write_database(frame, databases.user_database_path(name), name, date)


def test_newer_user_copy_wins() -> None:
    frame = pd.DataFrame(
        {
            "doi": pd.array(["10.1/new"], dtype="string"),
            "retractionwatch": pd.array(["Retraction"], dtype="string"),
            "retraction_date": pd.array(["2025-01-01"], dtype="string"),
        }
    )
    _write_user_copy("retractionwatch", dt.date(2999, 1, 1), frame)
    rw = retractionwatch.retractionwatch()
    assert rw["doi"].tolist() == ["10.1/new"]
    assert retractionwatch.rw_date() == dt.date(2999, 1, 1)


def test_older_user_copy_is_ignored() -> None:
    frame = pd.DataFrame(
        {
            "doi": pd.array(["10.1/old"], dtype="string"),
            "retractionwatch": pd.array(["Retraction"], dtype="string"),
        }
    )
    _write_user_copy("retractionwatch", dt.date(2000, 1, 1), frame)
    assert len(retractionwatch.retractionwatch()) > 1
    assert retractionwatch.rw_date() > dt.date(2000, 1, 1)


def test_write_read_roundtrip(tmp_path: Path) -> None:
    frame = pd.DataFrame(
        {
            "s": pd.array(["a", None], dtype="string"),
            "i": pd.array([1, None], dtype="Int64"),
            "f": [1.5, float("nan")],
            "b": pd.array([True, None], dtype="boolean"),
        }
    )
    path = databases.write_database(frame, tmp_path / "x.json.gz", "x", dt.date(2020, 2, 3))
    obj = orjson.loads(gzip.decompress(path.read_bytes()))
    assert obj["columns"] == {"s": "string", "i": "integer", "f": "number", "b": "boolean"}
    back = databases.read_database(path)
    pd.testing.assert_frame_equal(back, frame, check_dtype=True)
    assert back.attrs["date"] == dt.date(2020, 2, 3)


def test_bundled_files_are_deterministic_gzip() -> None:
    from importlib import resources

    for name in ("FLoRA", "retractionwatch", "miscite"):
        raw = (
            resources.files("metacheck.resources.databases")
            .joinpath(f"{name}.json.gz")
            .read_bytes()
        )
        assert raw[:2] == b"\x1f\x8b"
        assert raw[4:8] == b"\x00\x00\x00\x00"  # no timestamp in the gzip header


# updates (network mocked) ----------------------------------------------------------------


def _make_rw_snapshot_dir(
    tmp_path: Path,
    name: str,
    df: pd.DataFrame,
    *,
    version: str,
    prepared: dt.date | None = None,
    sha: str = "sha-a",
    columns: list[str] | None = None,
    md5: str | None = None,
) -> Path:
    import hashlib
    import json

    base = tmp_path / name
    rw_dir = base / "databases" / "retractionwatch"
    rw_dir.mkdir(parents=True, exist_ok=True)
    csv_path = rw_dir / "retractionwatch.csv"
    df.to_csv(csv_path, index=False, na_rep="")
    p_day = dt.date.today() if prepared is None else prepared
    digest = md5 or hashlib.md5(csv_path.read_bytes(), usedforsecurity=False).hexdigest()
    manifest = {
        "databases": {
            "retractionwatch": {
                "version": version,
                "prepared_at": f"{p_day.isoformat()}T03:00:00Z",
                "source": "https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv",
                "sha256_source": sha,
                "records": len(df),
                "columns": columns if columns is not None else list(df.columns),
                "files": [{"path": "databases/retractionwatch/retractionwatch.csv", "md5": digest}],
            }
        }
    }
    (base / "databases" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return base


def _make_flora_snapshot_dir(
    tmp_path: Path,
    name: str,
    df: pd.DataFrame,
    *,
    prepared: dt.date | None = None,
    sha: str = "sha-a",
    columns: list[str] | None = None,
    md5: str | None = None,
) -> Path:
    import hashlib
    import json

    base = tmp_path / name
    f_dir = base / "databases" / "flora"
    f_dir.mkdir(parents=True, exist_ok=True)
    csv_path = f_dir / "flora.csv"
    df.to_csv(csv_path, index=False, na_rep="")
    p_day = dt.date.today() if prepared is None else prepared
    digest = md5 or hashlib.md5(csv_path.read_bytes(), usedforsecurity=False).hexdigest()
    manifest = {
        "databases": {
            "flora": {
                "version": p_day.isoformat(),
                "prepared_at": f"{p_day.isoformat()}T03:37:14+00:00",
                "source": "https://github.com/forrtproject/flora-validation/blob/x/output/flora.csv",
                "sha256_source": sha,
                "records": len(df),
                "columns": columns if columns is not None else list(df.columns),
                "files": [{"path": "databases/flora/flora.csv", "md5": digest}],
            }
        }
    }
    (base / "databases" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return base


def _make_flora_forrt_dir(
    tmp_path: Path, name: str, *, prepared: dt.date | None = None, sha: str = "sha-forrt"
) -> Path:
    import hashlib
    import json

    base = tmp_path / name
    base.mkdir(parents=True, exist_ok=True)
    raw = pd.DataFrame(
        {
            "id": ["1", "2", "3"],
            "doi_o": ["10.1/a", "10.1/b", "10.1/c"],
            "apa_ref_o": ["Ref O"] * 3,
            "doi_r": ["10.2/a", "10.2/b", None],
            "apa_ref_r": ["Ref R"] * 3,
            "url_r": [None, None, "https://osf.io/abcde/"],
            "title_r": ["Title R"] * 3,
            "alt_identifier_r": [None] * 3,
            "outcome": ["successful", "failed", None],
            "outcome_quote": ["q"] * 3,
            "type": ["replication", "replication", "reproduction"],
            "outcome_computation": [None, None, "computationally reproducible"],
            "outcome_computational_quote": [None] * 3,
            "outcome_robustness": [None, None, "not checked"],
            "outcome_robustness_quote": [None] * 3,
        }
    )
    csv_path = base / "flora.csv"
    raw.to_csv(csv_path, index=False, na_rep="NA")
    p_day = dt.date.today() if prepared is None else prepared
    manifest = {
        "generated_at": f"{p_day.isoformat()}T03:37:14+00:00",
        "sha256": sha,
        "md5": hashlib.md5(csv_path.read_bytes(), usedforsecurity=False).hexdigest(),
        "rows": 3,
    }
    (base / "flora_release_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return base


def test_rw_update(monkeypatch: pytest.MonkeyPatch) -> None:
    csv = (DATA / "retractions.csv").read_bytes()
    monkeypatch.setattr(
        retractionwatch,
        "_rw_sources",
        lambda: [{"kind": "labs", "url": retractionwatch._LABS_URL}],
    )
    with respx.mock() as router:
        route = router.get(
            url__regex=r"^https://api\.labs\.crossref\.org/data/retractionwatch\?"
        ).mock(return_value=httpx.Response(200, content=csv, headers={"content-type": "text/csv"}))
        path = retractionwatch.rw_update()
    assert route.called
    assert str(route.calls.last.request.url).endswith("?metacheck@scienceverse.org")
    assert re.search(r"retractionwatch\.json\.gz$", str(path))
    assert path.exists()
    rw = retractionwatch.retractionwatch()
    # U15: no blank DOI (it would match every reference without one); spaces trimmed
    assert rw["doi"].tolist() == ["10.1234/abc", "10.1016/j.jml.2012.11.001", "10.7777/space"]
    assert rw["retractionwatch"].tolist()[:2] == [
        "Retraction;Correction",
        "Expression of concern;Retraction",
    ]
    assert retractionwatch.rw_date() == dt.date.today()


def test_rw_update_bad_download() -> None:
    """All sources failing says so (metacheck #305)."""
    with respx.mock(assert_all_called=False) as router:
        router.head(url__regex=r"^https://gitlab\.com/").mock(return_value=httpx.Response(404))
        router.get(url__regex=r"^https://gitlab\.com/crossref/").mock(
            return_value=httpx.Response(404)
        )
        router.get(url__regex=r"^https://api\.labs\.crossref\.org/").mock(
            return_value=httpx.Response(500, json={"error": "x"})
        )
        with pytest.raises(
            RuntimeError,
            match="The Retraction Watch data could not be downloaded from metacheck's snapshots, GitLab or the Crossref Labs API",
        ):
            retractionwatch.rw_update()


def test_rw_update_falls_back_from_gitlab_to_labs_api() -> None:
    csv = (DATA / "retractions.csv").read_bytes()
    with respx.mock(assert_all_called=False) as router:
        gitlab_head = router.head(url__regex=r"^https://gitlab\.com/").mock(
            return_value=httpx.Response(500)
        )
        labs = router.get(url__regex=r"^https://api\.labs\.crossref\.org/").mock(
            return_value=httpx.Response(200, content=csv)
        )
        path = retractionwatch.rw_update()
    assert gitlab_head.called and labs.called
    assert path.exists()
    assert "10.1234/abc" in retractionwatch.retractionwatch()["doi"].tolist()


def test_rw_update_does_not_ask_labs_when_gitlab_answers() -> None:
    import hashlib

    csv = (DATA / "retractions.csv").read_bytes()
    sha256 = hashlib.sha256(csv).hexdigest()
    with respx.mock(assert_all_called=False) as router:
        router.head(url__regex=r"^https://gitlab\.com/").mock(
            return_value=httpx.Response(
                200,
                headers={
                    "x-gitlab-content-sha256": sha256,
                    "x-gitlab-last-commit-id": "commit1",
                },
            )
        )
        router.get(url__regex=r"^https://gitlab\.com/api/v4/").mock(
            return_value=httpx.Response(200, json={"committed_date": "2099-01-02T00:00:00Z"})
        )
        router.get(url__regex=r"^https://gitlab\.com/crossref/").mock(
            return_value=httpx.Response(200, content=csv)
        )
        labs = router.get(url__regex=r"^https://api\.labs\.crossref\.org/").mock(
            return_value=httpx.Response(200, content=csv)
        )
        retractionwatch.rw_update()
    assert not labs.called


def test_rw_snapshot_cascade_and_daily_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.utils import local_options

    b = databases._bundled("retractionwatch")
    later = (b.attrs["date"] + dt.timedelta(days=1)).isoformat()
    snap1 = _make_rw_snapshot_dir(tmp_path, "rw1", b.iloc[:20], version=later, sha="sha-a")
    snap2 = _make_rw_snapshot_dir(
        tmp_path,
        "rw2",
        b.iloc[:10],
        version=(b.attrs["date"] + dt.timedelta(days=2)).isoformat(),
        sha="sha-b",
    )

    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data"))
    retractionwatch._rw_cache_check.clear()
    with local_options({"metacheck.rw.check": 1}):
        monkeypatch.setattr(
            retractionwatch, "_rw_sources", lambda: [{"kind": "snapshot", "url": str(snap1)}]
        )
        r = retractionwatch.retractionwatch()
        assert len(r) == 20
        assert retractionwatch.rw_date() == b.attrs["date"] + dt.timedelta(days=1)
        assert r.attrs["source_sha256"] == "sha-a"

        # Daily check skips a second check today
        monkeypatch.setattr(
            retractionwatch, "_rw_sources", lambda: [{"kind": "snapshot", "url": str(snap2)}]
        )
        retractionwatch._rw_cache_check.clear()
        assert len(retractionwatch.retractionwatch()) == 20

    # check = 0 rechecks
    with local_options({"metacheck.rw.check": 0}):
        retractionwatch._rw_cache_check.clear()
        assert len(retractionwatch.retractionwatch()) == 10

    # Bad download JSON (Labs API error with 200) rejected by _rw_read_raw
    bad_json = tmp_path / "bad.csv"
    bad_json.write_text('{"status":"error","message":"email required"}\n', encoding="utf-8")
    assert retractionwatch._rw_read_raw(bad_json) is None


_ZENODO = "https://zenodo.org/api/records/24461022/versions/latest"
_CSV_URL = "https://zenodo.org/api/records/24477135/files/flora.csv/content"


def _zenodo_record(
    csv: bytes, key: str = "flora.csv", md5: str | None = None, pub_date: str = "2099-11-23"
) -> dict:
    import hashlib

    checksum = md5 or hashlib.md5(csv, usedforsecurity=False).hexdigest()
    return {
        "doi": "10.5281/zenodo.24477135",
        "metadata": {"publication_date": pub_date, "version": "2099.11.2"},
        "files": [{"key": key, "links": {"self": _CSV_URL}, "checksum": f"md5:{checksum}"}],
    }


def test_flora_update(monkeypatch: pytest.MonkeyPatch) -> None:
    csv = (DATA / "flora.csv").read_bytes()
    monkeypatch.setattr(
        replications, "_FLoRA_sources", lambda: [{"kind": "zenodo", "url": _ZENODO}]
    )
    with respx.mock() as router:
        router.get(_ZENODO).mock(return_value=httpx.Response(200, json=_zenodo_record(csv)))
        router.get(_CSV_URL).mock(return_value=httpx.Response(200, content=csv))
        path = replications.FLoRA_update()
    assert path.name == "FLoRA.json.gz"
    f = replications.FLoRA()
    assert f["doi_o"].tolist() == [
        "10.1037/0003-066x.54.6.408",
        "10.1002/acp.1376",
        "10.9/repro",
        "10.1177/0956797614520714",
    ]
    assert f["apa_ref_o"].tolist()[1] == "Garry, M. (2007). Eyewitness."
    assert f["title_r"].tolist()[0] == "A replication"
    assert f["alt_identifier_r"].tolist()[0] == "10.31234/osf.io/abcde, https://osf.io/xyz"
    # a reproduction's outcomes are combined
    assert f["outcome"].tolist()[2] == "computational issues, robustness not checked"
    assert f["outcome_quote"].tolist()[2] == "Robustness: not robust"
    assert replications.FLoRA_date() == dt.date(2099, 11, 23)
    assert f.attrs["version"] == "2099.11.2"
    assert f.attrs["doi"] == "10.5281/zenodo.24477135"


def test_flora_update_without_flora_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        replications, "_FLoRA_sources", lambda: [{"kind": "zenodo", "url": _ZENODO}]
    )
    with respx.mock() as router:
        router.get(_ZENODO).mock(
            return_value=httpx.Response(200, json=_zenodo_record(b"", key="flora.xlsx"))
        )
        with pytest.raises(RuntimeError, match="FLoRA could not be downloaded"):
            replications.FLoRA_update()


def test_flora_update_incomplete_download(monkeypatch: pytest.MonkeyPatch) -> None:
    csv = (DATA / "flora.csv").read_bytes()
    monkeypatch.setattr(
        replications, "_FLoRA_sources", lambda: [{"kind": "zenodo", "url": _ZENODO}]
    )
    with respx.mock() as router:
        router.get(_ZENODO).mock(
            return_value=httpx.Response(200, json=_zenodo_record(csv, md5="0" * 32))
        )
        router.get(_CSV_URL).mock(return_value=httpx.Response(200, content=csv[:-10]))
        with pytest.raises(RuntimeError, match="FLoRA could not be downloaded"):
            replications.FLoRA_update()


def test_flora_snapshot_forrt_cascade_and_daily_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.utils import local_options

    builtin = databases._bundled("FLoRA")
    tomorrow = dt.date.today() + dt.timedelta(days=1)
    snap = _make_flora_snapshot_dir(tmp_path, "f_snap", builtin.iloc[:20], prepared=tomorrow)
    forrt = _make_flora_forrt_dir(tmp_path, "f_forrt", prepared=tomorrow)

    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data1"))
    replications._flora_cache.clear()
    with local_options({"metacheck.flora.check": 1}):
        monkeypatch.setattr(
            replications, "_FLoRA_sources", lambda: [{"kind": "snapshot", "url": str(snap)}]
        )
        f = replications.FLoRA()
        assert len(f) == 20
        assert replications.FLoRA_date() == tomorrow
        assert f.attrs["source_sha256"] == "sha-a"

    # Bad/stale snapshot falls through to FORRT
    stale = _make_flora_snapshot_dir(
        tmp_path, "f_stale", builtin.iloc[:5], prepared=dt.date.today() - dt.timedelta(days=10)
    )
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data2"))
    replications._flora_cache.clear()
    with local_options({"metacheck.flora.check": 1}):
        monkeypatch.setattr(
            replications,
            "_FLoRA_sources",
            lambda: [
                {"kind": "snapshot", "url": str(stale)},
                {"kind": "forrt", "url": str(forrt)},
            ],
        )
        f2 = replications.FLoRA()
        assert len(f2) == 3
        assert f2.attrs["source_sha256"] == "sha-forrt"


def test_summarise_retractionwatch_matches_r_rules(tmp_path: Path) -> None:
    out = retractionwatch.summarise_retractionwatch(DATA / "retractions.csv")
    # "unavailable" DOIs, empty natures and NA DOIs are dropped; "" DOIs kept
    assert "unavailable" not in out["doi"].tolist()
    assert "10.5555/empty.nature" not in out["doi"].tolist()
    assert out["doi"].isna().sum() == 0


def test_offline_skips_auto_refresh_without_consuming_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.module import use
    from metacheck.utils import local_options

    builtin = databases._bundled("FLoRA")
    tomorrow = dt.date.today() + dt.timedelta(days=1)
    snap = _make_flora_snapshot_dir(tmp_path, "f_off", builtin.iloc[:15], prepared=tomorrow)
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data_off"))
    replications._flora_cache.clear()

    asked: list[str] = []

    def tracking_sources() -> list[dict[str, str]]:
        asked.append("called")
        return [{"kind": "snapshot", "url": str(snap)}]

    monkeypatch.setattr(replications, "_FLoRA_sources", tracking_sources)

    with local_options({"metacheck.flora.check": 1}):
        with use(offline=True):
            replications.FLoRA()
        # Offline must neither fetch nor consume the session/daily stamp
        assert asked == []
        assert not (tmp_path / "data_off" / "FLoRA_checked.txt").exists()
        assert replications._flora_cache.get("checked") is not True

        # A subsequent online call still refreshes
        f_online = replications.FLoRA()
        assert len(asked) == 1
        assert len(f_online) == 15
        assert (tmp_path / "data_off" / "FLoRA_checked.txt").exists()
