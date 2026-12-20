"""Tests for metacheck.db.journals (port of test-db-journals.R)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from metacheck.db import journals
from metacheck.utils import local_options


def _journal_snapshot_dir(
    tmp_path: Path,
    name: str,
    *,
    titles: list[str] | None = None,
    names_df: pd.DataFrame | None = None,
    links_df: pd.DataFrame | None = None,
    version: dt.date | None = None,
    prepared: dt.date | None = None,
    checked: dt.date | None = None,
    sha: str = "sha-a",
    md5: str | None = None,
    columns: list[str] | None = None,
) -> Path:
    base = tmp_path / name
    jdir = base / "databases" / "journals"
    jdir.mkdir(parents=True, exist_ok=True)
    files = ["journal_names.csv", "journal_successions.csv", "journal_links.csv"]
    paths = [jdir / f for f in files]

    t_list = titles if titles is not None else ["IEEE Transactions on Testing", "PLOS One"]
    n_df = (
        names_df
        if names_df is not None
        else pd.DataFrame(
            {"item": ["Q1", "Q1", "Q2"], "name": ["Old Journal", "Old J Name", "New Journal"]}
        )
    )
    l_df = (
        links_df
        if links_df is not None
        else pd.DataFrame({"from": ["Q1", "Q2"], "to": ["Q2", "Q1"]})
    )
    pd.DataFrame({"title": t_list}).to_csv(paths[0], index=False)
    n_df.to_csv(paths[1], index=False)
    l_df.to_csv(paths[2], index=False)

    md5s = [hashlib.md5(p.read_bytes(), usedforsecurity=False).hexdigest() for p in paths]
    if md5 is not None:
        md5s[0] = md5

    v_day = (dt.date.today() + dt.timedelta(days=1)) if version is None else version
    p_day = v_day if prepared is None else prepared
    c_day = dt.date.today() if checked is None else checked
    manifest = {
        "databases": {
            "journals": {
                "version": v_day.isoformat(),
                "prepared_at": f"{p_day.isoformat()}T05:00:00Z",
                "checked_at": f"{c_day.isoformat()}T05:00:00Z",
                "source": "https://qlever.dev/wikidata",
                "sha256_source": sha,
                "columns": columns
                if columns is not None
                else ["title", "item", "name", "from", "to"],
                "files": [
                    {"path": f"databases/journals/{files[i]}", "md5": md5s[i]} for i in range(3)
                ],
            }
        }
    }
    (base / "databases" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return base


def _reset_journals() -> None:
    journals._journals_cache.clear()
    journals._journals_check.clear()


def test_builtin_journal_lists_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    monkeypatch.setattr(journals, "_journal_sources", lambda: [])
    _reset_journals()
    with local_options({"metacheck.journals.check": False}):
        lists = journals._journal_lists()
    assert len(lists["names"]["titles"]) > 10000
    assert "PNAS" in lists["names"]["acronyms"]
    assert isinstance(lists["names"]["date"], dt.date)
    assert sum(lists["successions"]["size"]) == len(lists["successions"]["names"])
    links = lists["successions"]["links"]
    assert isinstance(links, list)
    n_groups = len(lists["successions"]["size"])
    assert all(1 <= pair[0] <= n_groups and 1 <= pair[1] <= n_groups for pair in links)


def test_journal_lists_takes_newer_snapshot_and_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap = _journal_snapshot_dir(tmp_path, "snap")
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    monkeypatch.setattr(
        journals, "_journal_sources", lambda: [{"kind": "snapshot", "url": str(snap)}]
    )
    _reset_journals()
    with local_options({"metacheck.journals.check": 1}):
        lists = journals._journal_lists()
    assert lists["names"]["titles"] == ["IEEE Transactions on Testing", "PLOS One"]
    assert lists["names"]["acronyms"] == list(journals._JOURNAL_ACRONYMS)
    assert lists["names"]["date"] == dt.date.today() + dt.timedelta(days=1)
    assert lists["successions"]["names"] == ["Old Journal", "Old J Name", "New Journal"]
    assert lists["successions"]["size"] == [2, 1]
    assert lists["successions"]["links"] == [[1, 2], [2, 1]]
    assert journals._journal_local_path().exists()


def test_journal_lists_daily_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    snap1 = _journal_snapshot_dir(tmp_path, "s1")
    snap2 = _journal_snapshot_dir(
        tmp_path,
        "s2",
        titles=["Proceedings of the National Academy of Sciences"],
        version=dt.date.today() + dt.timedelta(days=2),
        sha="sha-b",
    )
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    _reset_journals()

    with local_options({"metacheck.journals.check": 1}):
        monkeypatch.setattr(
            journals, "_journal_sources", lambda: [{"kind": "snapshot", "url": str(snap1)}]
        )
        assert len(journals._journal_lists()["names"]["titles"]) == 2

        monkeypatch.setattr(
            journals, "_journal_sources", lambda: [{"kind": "snapshot", "url": str(snap2)}]
        )
        _reset_journals()
        assert len(journals._journal_lists()["names"]["titles"]) == 2

    with local_options({"metacheck.journals.check": 0}):
        _reset_journals()
        assert journals._journal_lists()["names"]["titles"] == [
            "Proceedings of the National Academy of Sciences"
        ]

    with local_options({"metacheck.journals.check": False}):
        _reset_journals()

        def boom() -> list[dict[str, str]]:
            raise AssertionError("not to be asked")

        monkeypatch.setattr(journals, "_journal_sources", boom)
        assert len(journals._journal_lists()["names"]["titles"]) == 1


def test_journal_lists_skips_bad_snapshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = _journal_snapshot_dir(tmp_path, "good", titles=["Good"], sha="sha-good")
    cases = {
        "missing": {"kind": "snapshot", "url": str(tmp_path / "no-such-dir")},
        "lacking": {
            "kind": "snapshot",
            "url": str(
                _journal_snapshot_dir(tmp_path, "lacking", columns=["title", "item", "name"])
            ),
        },
        "stale": {
            "kind": "snapshot",
            "url": str(
                _journal_snapshot_dir(
                    tmp_path, "stale", checked=dt.date.today() - dt.timedelta(days=10)
                )
            ),
        },
        "checksum": {
            "kind": "snapshot",
            "url": str(_journal_snapshot_dir(tmp_path, "badmd5", md5="0")),
        },
    }
    for name, bad in cases.items():
        monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / f"data_{name}"))
        monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
        monkeypatch.setattr(
            journals, "_journal_sources", lambda b=bad: [b, {"kind": "snapshot", "url": str(good)}]
        )
        _reset_journals()
        with local_options({"metacheck.journals.check": 1}):
            assert journals._journal_lists()["names"]["titles"] == ["Good"], name

    # unchanged source prepared 30 days ago but checked today is used
    unchanged = _journal_snapshot_dir(
        tmp_path,
        "unchanged",
        titles=["Unchanged"],
        prepared=dt.date.today() - dt.timedelta(days=30),
    )
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data_unchanged"))
    monkeypatch.setattr(
        journals, "_journal_sources", lambda: [{"kind": "snapshot", "url": str(unchanged)}]
    )
    _reset_journals()
    with local_options({"metacheck.journals.check": 1}):
        assert journals._journal_lists()["names"]["titles"] == ["Unchanged"]


def test_qlever_asked_only_when_copy_older_than_week(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = 0

    def fake_names_query(**_k):
        nonlocal asked
        asked += 1
        return ["Journal From QLever"]

    def fake_succ_query(**_k):
        return {
            "names": pd.DataFrame({"item": ["Q1", "Q1"], "name": ["A", "B"]}),
            "links": pd.DataFrame(
                {"from": pd.Series([], dtype="string"), "to": pd.Series([], dtype="string")}
            ),
        }

    monkeypatch.setattr(journals, "_journal_names_query", fake_names_query)
    monkeypatch.setattr(journals, "_journal_successions_query", fake_succ_query)

    recent = journals._journal_builtin()
    recent["names"]["date"] = recent["successions"]["date"] = dt.date.today() - dt.timedelta(days=3)
    assert journals._journal_from_qlever(recent) == "current"
    assert asked == 0

    old = journals._journal_builtin()
    old["names"]["date"] = old["successions"]["date"] = dt.date.today() - dt.timedelta(days=8)
    got = journals._journal_from_qlever(old)
    assert isinstance(got, dict)
    assert asked == 1
    assert got["names"]["titles"] == ["Journal From QLever"]
    assert got["successions"]["size"] == [2]
    assert journals._journal_date(got) == dt.date.today()

    # without a copy (forced), asks too
    got_forced = journals._journal_from_qlever(None)
    assert isinstance(got_forced, dict)
    assert got_forced["names"]["titles"] == ["Journal From QLever"]


def test_offline_falls_back_to_builtin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METACHECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PYTACHECK_DATA_DIR", raising=False)
    monkeypatch.setattr(
        journals,
        "_journal_sources",
        lambda: [{"kind": "snapshot", "url": str(tmp_path / "missing")}],
    )
    _reset_journals()
    with local_options({"metacheck.journals.check": 1}):
        lists = journals._journal_lists()
    assert lists["names"]["titles"] == journals._journal_builtin()["names"]["titles"]
