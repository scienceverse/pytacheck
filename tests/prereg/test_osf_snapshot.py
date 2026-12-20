"""Port of metacheck's ``tests/testthat/test-prereg-osf-snapshot.R``."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from metacheck import utils
from metacheck.archives import osf
from metacheck.archives.osf import (
    _osf_lookup,
    _osf_snapshot_registration,
    _osf_snapshot_schema,
    osf_cache_clear,
)
from metacheck.modules._prereg import osf_prereg_extract
from metacheck.prereg.readers import _prereg_session_clear, _prereg_session_env


def _osf_online_snapshot(root: Path) -> Path:
    (root / "registries" / "osf").mkdir(parents=True, exist_ok=True)
    schema = {
        "blocks": [
            {"block_type": "question-label", "display_text": "Hypotheses"},
            {"block_type": "long-text-input", "registration_response_key": "q1"},
            {"block_type": "question-label", "display_text": "Sample size"},
            {"block_type": "long-text-input", "registration_response_key": "q2"},
        ]
    }
    rows = pd.DataFrame(
        {
            "id": ["ab123", "ab456", "ab789"],
            "title": [
                "A registered study",
                "A withdrawn study",
                "A study the OSF no longer lists",
            ],
            "template_name": ["A made-up template"] * 3,
            "template_id": ["template0001"] * 3,
            "status": ["public", "withdrawn", "public"],
            "listed_by_osf": [True, True, False],
            "date_created": ["2021-03-01T10:00:00.000000"] * 3,
            "date_modified": ["2021-03-02T10:00:00.000000"] * 3,
            "date_registered": ["2021-03-01"] * 3,
            "embargo_end_date": pd.Series([None, None, None], dtype="string"),
            "ia_url": pd.Series([None, None, None], dtype="string"),
            "responses_json": pd.Series(
                ['{"7-1":"We predict an effect.","7-3":"120 participants"}', None, '{"7-1":"x"}'],
                dtype="string",
            ),
            "a_column_not_needed": ["left out when the file is read"] * 3,
            "registry": ["osf"] * 3,
            "snapshot_date": ["2026-12-19"] * 3,
        }
    )
    pq.write_table(
        pa.Table.from_pandas(rows, preserve_index=False),
        root / "registries" / "osf" / "ab.parquet",
    )
    pq.write_table(
        pa.Table.from_pandas(rows.iloc[0:0], preserve_index=False),
        root / "registries" / "osf" / "cd.parquet",
    )
    templates = pd.DataFrame(
        {
            "template_id": ["template0001"],
            "template_name": ["A made-up template"],
            "template_version": ["1"],
            "schema_json": [json.dumps(schema)],
        }
    )
    pq.write_table(
        pa.Table.from_pandas(templates, preserve_index=False),
        root / "registries" / "osf_templates.parquet",
    )
    manifest = {
        "topic": "registries",
        "registries": {
            "osf": {
                "registry": "osf",
                "prefix_length": 2,
                "files": [
                    {"path": "registries/osf/ab.parquet", "records": 3},
                    {"path": "registries/osf/cd.parquet", "records": 0},
                ],
            }
        },
        "tables": {
            "osf_templates": {
                "path": "registries/osf_templates.parquet",
                "records": 1,
            }
        },
    }
    (root / "registries" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


@contextlib.contextmanager
def _local_osf_snapshot(root: Path) -> Iterator[list[str]]:
    snap_dir = _osf_online_snapshot(root)
    asked: list[str] = []

    def fake_one_page(url: str, *a: object, **k: object) -> dict[str, object]:
        asked.append(url)
        return {
            "data": {
                "id": "zz999",
                "type": "nodes",
                "embeds": {"registrations": {"data": []}},
            }
        }

    _prereg_session_clear()
    osf_cache_clear()
    with (
        utils.local_options(
            {
                "metacheck.snapshot.url": str(snap_dir),
                "metacheck.osf.delay": 0,
                "metacheck.osf.cache": False,
            }
        ),
        mock.patch.object(osf, "_osf_get_one_page", side_effect=fake_one_page),
        mock.patch(
            "metacheck.modules._prereg.fetch_schema_json",
            side_effect=AssertionError("a template was asked from the OSF"),
        ),
    ):
        try:
            yield asked
        finally:
            _prereg_session_clear()
            osf_cache_clear()


def test_registration_in_snapshot_is_read_without_asking_osf(tmp_path: Path) -> None:
    with _local_osf_snapshot(tmp_path) as asked:
        r = _osf_lookup("https://osf.io/AB123/")
        assert r["type"] == "registrations"
        assert r["info"]["id"] == "ab123"
        assert asked == []

        x = osf_prereg_extract(r["info"])
        assert x["title"].values == ("A registered study",)  # type: ignore[union-attr]
        assert x["template_name"].values == ("A made-up template",)  # type: ignore[union-attr]
        assert x["link"].values == ("https://osf.io/ab123",)  # type: ignore[union-attr]
        assert x["date_registered"].values == ("2021-03-01",)  # type: ignore[union-attr]
        assert x["research_questions"].values == ("We predict an effect.",)  # type: ignore[union-attr]
        assert x["sample_size_text"].values == ("120 participants",)  # type: ignore[union-attr]
        assert x["sample_size"].values == (None,)  # type: ignore[union-attr]
        assert asked == []

        # only needed columns kept from file
        env = _prereg_session_env("snapshots_online")
        assert "a_column_not_needed" not in env["registries/osf/ab.parquet"].columns


def test_withdrawn_registration_in_snapshot(tmp_path: Path) -> None:
    with _local_osf_snapshot(tmp_path) as asked:
        r = _osf_lookup("ab456")
        assert r["type"] == "registrations"
        assert r["info"]["attributes"]["withdrawn"] is True
        assert osf_prereg_extract(r["info"])["description"].values == ("WITHDRAWN",)  # type: ignore[union-attr]
        assert asked == []


def test_osf_is_asked_for_what_snapshot_lacks(tmp_path: Path) -> None:
    with _local_osf_snapshot(tmp_path) as asked:
        for ident in (
            "ab999",
            "xy123",
            "ab789",
            "https://osf.io/ab123/?view_only=0123456789abcdef0123456789abcdef",
        ):
            asked.clear()
            r = _osf_lookup(ident)
            assert r["type"] == "nodes", ident
            assert len(asked) == 1, ident
        assert _osf_snapshot_registration("not an id") is None


def test_osf_is_asked_when_snapshots_are_off(tmp_path: Path) -> None:
    with _local_osf_snapshot(tmp_path) as asked:
        with utils.local_options({"metacheck.snapshot.url": False}):
            assert _osf_lookup("ab123")["type"] == "nodes"
            assert len(asked) == 1
            assert _osf_snapshot_schema("template0001") is None


def test_only_last_read_files_kept_in_session(tmp_path: Path) -> None:
    with _local_osf_snapshot(tmp_path), utils.local_options({"metacheck.snapshot.files": 1}):
        env = _prereg_session_env("snapshots_online")
        assert _osf_snapshot_registration("ab123") is not None
        assert isinstance(env.get("registries/osf/ab.parquet"), pd.DataFrame)
        assert _osf_snapshot_registration("cd123") is None
        assert env.get("registries/osf/ab.parquet") is None
        assert env.get("kept_files") == ["registries/osf/cd.parquet"]
        # read again when needed
        rec = _osf_snapshot_registration("ab123")
        assert rec is not None
        assert rec["attributes"]["title"] == "A registered study"


def test_template_not_in_snapshot(tmp_path: Path) -> None:
    with _local_osf_snapshot(tmp_path):
        assert _osf_snapshot_schema("another_template") is None
        schema = _osf_snapshot_schema("template0001")
        assert schema is not None
        assert list(schema.keys()) == ["blocks"]


def test_concurrent_snapshot_manifest_init_waits_for_first_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent cold-cache callers must wait for manifest fetch rather than seeing False."""
    import threading

    from metacheck.prereg import readers

    with _local_osf_snapshot(tmp_path):
        readers._prereg_session_clear()
        real_file = readers._prereg_snapshot_file
        started = threading.Event()
        release = threading.Event()
        fetches: list[str] = []

        def slow_file(base: str, rel: str, quick: bool = False) -> bytes | None:
            if rel == "registries/manifest.json":
                fetches.append(base)
                started.set()
                release.wait(timeout=5)
            return real_file(base, rel, quick=quick)

        monkeypatch.setattr(readers, "_prereg_snapshot_file", slow_file)
        results: list[dict[str, Any] | None] = [None, None]

        def worker(idx: int) -> None:
            results[idx] = readers._prereg_snapshot_manifest()

        t1 = threading.Thread(target=worker, args=(0,))
        t2 = threading.Thread(target=worker, args=(1,))
        t1.start()
        assert started.wait(timeout=5)
        t2.start()
        # Let t2 reach the lock before releasing t1's fetch
        threading.Event().wait(0.05)
        release.set()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert not t1.is_alive() and not t2.is_alive()
        assert isinstance(results[0], dict)
        assert results[1] == results[0]
        assert len(fetches) == 1


def test_concurrent_different_snapshot_sources_do_not_contaminate_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent readers targeting different snapshot bases must use isolated cache partitions."""
    import threading

    from metacheck.prereg import readers

    def _make_table_snap(base: Path, val: str) -> Path:
        tdir = base / "registries" / "tables"
        tdir.mkdir(parents=True, exist_ok=True)
        rel = "registries/tables/demo.parquet"
        pq.write_table(pa.table({"v": [val]}), base / rel)
        (base / "registries" / "manifest.json").write_text(
            json.dumps({"tables": {"demo": {"path": rel}}}), encoding="utf-8"
        )
        return base

    snap_a = _make_table_snap(tmp_path / "snap_a", "from_A")
    snap_b = _make_table_snap(tmp_path / "snap_b", "from_B")

    readers._prereg_session_clear()
    real_decode = readers._read_parquet_bytes
    paused_a = threading.Event()
    b_done = threading.Event()

    def slow_decode(raw: bytes, file_columns: Any = None) -> pd.DataFrame | None:
        df = real_decode(raw, file_columns)
        if df is not None and df["v"].tolist() == ["from_A"]:
            paused_a.set()
            b_done.wait(timeout=5)
        return df

    monkeypatch.setattr(readers, "_read_parquet_bytes", slow_decode)

    out: dict[str, str | None] = {}

    def read_source(name: str, base: Path) -> None:
        with utils._context_options({"metacheck.snapshot.url": str(base)}):
            tab = readers._prereg_snapshot_table("demo")
            out[name] = None if tab is None else str(tab["v"].iloc[0])

    t_a = threading.Thread(target=read_source, args=("a", snap_a))
    t_b = threading.Thread(target=read_source, args=("b", snap_b))
    t_a.start()
    assert paused_a.wait(timeout=5)
    t_b.start()
    t_b.join(timeout=5)
    b_done.set()
    t_a.join(timeout=5)
    assert not t_a.is_alive() and not t_b.is_alive()

    assert out == {"a": "from_A", "b": "from_B"}
    # Subsequent lookups against each source return that source's cached data
    with utils._context_options({"metacheck.snapshot.url": str(snap_b)}):
        tab_b = readers._prereg_snapshot_table("demo")
        assert tab_b is not None and tab_b["v"].tolist() == ["from_B"]
    with utils._context_options({"metacheck.snapshot.url": str(snap_a)}):
        tab_a = readers._prereg_snapshot_table("demo")
        assert tab_a is not None and tab_a["v"].tolist() == ["from_A"]
    readers._prereg_session_clear()
