"""Tests for direct bibr corpus readers: JSONL(+Zstd), nested Parquet, and Parquet table dirs."""

from __future__ import annotations

import base64
import datetime as dt
import sys
import types
from pathlib import Path
from typing import Any

import orjson
import pytest

import metacheck as pc
from metacheck.io import bibr_corpus as corpus

V12_1 = Path(__file__).resolve().parents[1] / "bibr12" / "fixtures" / "bibr_12_1_full.json"


def _sample_v13(pid: str, title: str, text: str) -> dict[str, Any]:
    return {
        "paper_id": pid,
        "schema_version": "13.0",
        "source": {"file_name": f"{pid}.pdf", "sha256": "a" * 64, "input_format": "pdf"},
        "metadata": {
            "title": title,
            "title_formatted": None,
            "abstract": "Abstract text.",
            "abstract_formatted": None,
            "keywords": ["k1"],
            "doi": f"10.1234/{pid}",
            "pmid": None,
            "pmcid": None,
            "arxiv": None,
            "language": "en",
            "paper_type": "empirical",
            "article_type": None,
            "oecd_l1": "Social Sciences",
            "oecd_l2": None,
            "journal": "J",
            "volume": "1",
            "issue": None,
            "first_page": "1",
            "last_page": "5",
            "issn": None,
            "publisher": "P",
            "published": "2026",
            "published_date": "2026-01-01",
            "license": None,
            "license_url": None,
            "license_spdx": None,
            "funding_statement": None,
            "coi_statement": None,
            "ethics_statement": None,
            "data_availability": None,
        },
        "author": [
            {
                "author_id": 1,
                "given": "Jane",
                "family": "Doe",
                "suffix": None,
                "literal": None,
                "email": None,
                "corresponding": True,
                "orcid": None,
                "role": [],
                "credit_roles": [],
            }
        ],
        "affiliation": [],
        "funding": [],
        "section": [
            {
                "section_id": 1,
                "header": "Results",
                "level": 1,
                "parent_section_id": None,
                "section_type": "results",
            }
        ],
        "text": [
            {
                "text_id": 1,
                "paragraph_id": 1,
                "section_id": 1,
                "page_number": 1,
                "kind": "body",
                "text": text,
                "formatted": None,
            }
        ],
        "bib": [],
        "bib_author": [],
        "xref": [],
        "url": [],
        "figure": [],
        "table": [],
        "footnote": [],
        "equation": [
            {
                "equation_id": 1,
                "label": "1",
                "latex": "y = ax + b",
                "section_id": 1,
                "paragraph_id": 2,
                "text_id": None,
                "page_number": 1,
            }
        ],
        "stat": [
            {
                "stat_id": 1,
                "text_id": 1,
                "start": 0,
                "end": 12,
                "grp_id": 1,
                "verbatim": "t(20) = 2.50",
                "lhs": "t",
                "df": "20",
                "comp": "=",
                "rhs": "2.50",
            }
        ],
        "supplement": [],
        "subject": [],
        "contributor": [],
        "review": [],
        "review_text": [],
        "metadata_match": [],
        "affiliation_match": [],
        "funding_match": [],
        "bib_match": [],
        "extraction": {
            "producer": {"name": "bibr", "version": "1.0.0", "build_sha": None},
            "converter": None,
            "completed_at": "2026-12-13T12:00:00Z",
            "ocr": None,
            "llm": None,
            "warnings": [],
            "fields": {"title": {"state": "extracted", "source": "local", "issues": []}},
        },
    }


def test_read_jsonl_and_jsonl_zst_files_and_shard_dir(tmp_path: Path) -> None:
    assert corpus.zstd_available()
    p1 = _sample_v13("p1", "Paper One", "t(20) = 2.50, p = .021.")
    p2 = _sample_v13("p2", "Paper Two", "t(30) = 1.90, p = .067.")
    p3 = orjson.loads(V12_1.read_bytes())

    # Plain .jsonl
    plain = tmp_path / "one.jsonl"
    plain.write_bytes(orjson.dumps(p1) + b"\n")
    single = pc.read(plain)
    assert isinstance(single, pc.Paper)
    assert single.paper_id == "p1"
    assert single["stat"]["df"].tolist() == ["(20)"]

    # Zstd-compressed .jsonl.zst
    zst_file = tmp_path / "pair.jsonl.zst"
    raw = orjson.dumps(p1) + b"\n" + orjson.dumps(p2) + b"\n"
    compressed = corpus.zstd_compress(raw)
    assert corpus.is_zstd(compressed)
    zst_file.write_bytes(compressed)

    pair = pc.read(zst_file)
    assert isinstance(pair, pc.PaperList)
    assert [p.paper_id for p in pair] == ["p1", "p2"]
    assert all(pc.paper_validate(p) for p in pair)

    # Sharded .jsonl.zst directory read directly via pc.read(dir)
    shard_dir = tmp_path / "shards"
    shard_dir.mkdir()
    (shard_dir / "part-00001.jsonl.zst").write_bytes(corpus.zstd_compress(orjson.dumps(p1) + b"\n"))
    (shard_dir / "part-00002.jsonl.zst").write_bytes(corpus.zstd_compress(orjson.dumps(p3) + b"\n"))
    assert corpus.is_jsonl_shard_dir(shard_dir)
    sharded = pc.read(shard_dir)
    assert [p.paper_id for p in sharded] == ["p1", "demo"]


def _install_fake_pyarrow(
    monkeypatch: pytest.MonkeyPatch, store: dict[Path, list[dict[str, Any]]]
) -> None:
    """Minimal in-memory pyarrow.dataset / pyarrow.parquet stub backed by *store*."""

    class FakeCol:
        def __init__(self, vals: list[Any]) -> None:
            self._vals = vals

        def to_pylist(self) -> list[Any]:
            return list(self._vals)

    class FakeTable:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def to_pylist(self) -> list[dict[str, Any]]:
            return [dict(r) for r in self._rows]

        def column(self, name: str) -> FakeCol:
            return FakeCol([r.get(name) for r in self._rows])

    class FakeFilter:
        def __init__(self, name: str, allowed: set[Any]) -> None:
            self.name = name
            self.allowed = allowed

    class FakeField:
        def __init__(self, name: str) -> None:
            self.name = name

        def isin(self, values: list[Any]) -> FakeFilter:
            return FakeFilter(self.name, set(values))

    class FakeDataset:
        def __init__(self, path: Path) -> None:
            self._path = Path(path)

        def to_table(
            self,
            *,
            filter: FakeFilter | None = None,
            columns: list[str] | None = None,
        ) -> FakeTable:
            rows = list(store.get(self._path, []))
            if filter is not None:
                rows = [r for r in rows if r.get(filter.name) in filter.allowed]
            if columns is not None:
                rows = [{c: r.get(c) for c in columns} for r in rows]
            return FakeTable(rows)

    pa_mod = types.ModuleType("pyarrow")
    ds_mod = types.ModuleType("pyarrow.dataset")
    pq_mod = types.ModuleType("pyarrow.parquet")
    ds_mod.field = FakeField  # type: ignore[attr-defined]
    ds_mod.dataset = lambda src, format="parquet": FakeDataset(Path(src))  # type: ignore[attr-defined]
    pq_mod.read_table = lambda src: FakeTable(store[Path(src)])  # type: ignore[attr-defined]
    pa_mod.dataset = ds_mod  # type: ignore[attr-defined]
    pa_mod.parquet = pq_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pyarrow", pa_mod)
    monkeypatch.setitem(sys.modules, "pyarrow.dataset", ds_mod)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", pq_mod)


def test_read_parquet_corpus_sharded_dedup_images_and_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "corpus_tables"
    for name in (
        "paper",
        "text",
        "section",
        "stat",
        "equation",
        "bib_author",
        "figure",
        "figure_image",
        "extraction_fields",
        "extraction_warnings",
    ):
        (root / name).mkdir(parents=True)

    store: dict[Path, list[dict[str, Any]]] = {}

    def put(table: str, part: str, rows: list[dict[str, Any]]) -> None:
        p = root / table / part
        p.write_bytes(b"PAR1")
        store[p] = rows

    # Shard 1 writes p1 (old version) and p2; Shard 2 overwrites p1 (simulating --force resume)
    put(
        "paper",
        "part-00001.parquet",
        [
            {
                "paper_id": "p1",
                "schema_version": "13.0",
                "file_name": "p1.pdf",
                "sha256": "a" * 64,
                "input_format": "pdf",
                "title": "Old Title",
                "keywords": ["old"],
                "paper_type": "review",
                "paper_type_confidence": 0.55,
                "producer": "bibr",
                "producer_version": "1.0.0",
                "completed_at": dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC),
                "validation_errors": 0,
                "validation_warnings": 1,
                "validation_blocking": 0,
                "validation_promotable": True,
                "extraction_extra_json": orjson.dumps({"_present": ["diagnostics"]}).decode(),
            },
            {
                "paper_id": "p2",
                "schema_version": "13.0",
                "file_name": "p2.pdf",
                "sha256": "b" * 64,
                "input_format": "pdf",
                "title": "Paper Two",
                "keywords": ["k2"],
                "paper_type": "empirical",
                "paper_type_confidence": 0.94,
                "producer": "bibr",
                "producer_version": "1.0.0",
                "completed_at": dt.datetime(2026, 12, 13, 12, 1, tzinfo=dt.UTC),
            },
        ],
    )
    put(
        "paper",
        "part-00002.parquet",
        [
            {
                "paper_id": "p1",
                "schema_version": "13.0",
                "file_name": "p1.pdf",
                "sha256": "a" * 64,
                "input_format": "pdf",
                "title": "Updated Title",
                "keywords": ["new"],
                "paper_type": "empirical",
                "paper_type_confidence": 0.88,
                "producer": "bibr",
                "producer_version": "1.0.0",
                "completed_at": dt.datetime(2026, 12, 13, 12, 5, tzinfo=dt.UTC),
            }
        ],
    )
    put(
        "section",
        "part-00001.parquet",
        [
            {
                "paper_id": "p1",
                "section_id": 1,
                "header": "Results",
                "level": 1,
                "parent_section_id": None,
                "section_type": "results",
            },
            {
                "paper_id": "p2",
                "section_id": 1,
                "header": "Intro",
                "level": 1,
                "parent_section_id": None,
                "section_type": "intro",
            },
        ],
    )
    put(
        "text",
        "part-00001.parquet",
        [
            {
                "paper_id": "p1",
                "text_id": 1,
                "paragraph_id": 1,
                "section_id": 1,
                "page_number": 1,
                "kind": "body",
                "text": "Old text.",
                "formatted": None,
            },
            {
                "paper_id": "p2",
                "text_id": 1,
                "paragraph_id": 1,
                "section_id": 1,
                "page_number": 1,
                "kind": "body",
                "text": "Body two.",
                "formatted": None,
            },
        ],
    )
    put(
        "text",
        "part-00002.parquet",
        [
            {
                "paper_id": "p1",
                "text_id": 1,
                "paragraph_id": 1,
                "section_id": 1,
                "page_number": 1,
                "kind": "body",
                "text": "Updated body, t(28) = 2.10, p = .045.",
                "formatted": None,
            },
        ],
    )
    put(
        "stat",
        "part-00002.parquet",
        [
            {
                "paper_id": "p1",
                "stat_id": 1,
                "text_id": 1,
                "start": 14,
                "end": 26,
                "grp_id": 1,
                "verbatim": "t(28) = 2.10",
                "lhs": "t",
                "df": "28",
                "comp": "=",
                "rhs": "2.10",
            },
        ],
    )
    put(
        "equation",
        "part-00002.parquet",
        [
            {
                "paper_id": "p1",
                "equation_id": 1,
                "label": "1",
                "latex": "x^2",
                "section_id": 1,
                "paragraph_id": 2,
                "text_id": None,
                "page_number": 1,
            },
        ],
    )
    put(
        "figure",
        "part-00002.parquet",
        [
            {
                "paper_id": "p1",
                "figure_id": 1,
                "label": "1",
                "section_id": 1,
                "text_id": None,
                "image": None,
                "caption": "Plot",
                "page_number": 1,
            },
        ],
    )
    img_bytes = b"\x89PNGfake"
    put(
        "figure_image",
        "part-00002.parquet",
        [{"paper_id": "p1", "figure_id": 1, "media_type": "image/png", "image_bytes": img_bytes}],
    )
    put(
        "extraction_fields",
        "part-00002.parquet",
        [
            {
                "paper_id": "p1",
                "field": "title",
                "state": "extracted",
                "source": "local",
                "issues": [],
                "rule": "extracted",
            }
        ],
    )
    put(
        "extraction_warnings",
        "part-00002.parquet",
        [{"paper_id": "p1", "code": "TEST_WARN", "message": "ok"}],
    )

    _install_fake_pyarrow(monkeypatch, store)
    assert corpus.is_parquet_corpus_dir(root)
    assert corpus.list_parquet_paper_ids(root) == ["p1", "p2"]

    # Direct pc.read(corpus_dir) reads all papers with shard dedup
    plist = pc.read(root)
    assert isinstance(plist, pc.PaperList)
    assert [p.paper_id for p in plist] == ["p1", "p2"]
    p1 = plist[0]
    assert pc.paper_validate(p1)
    assert p1.title == "Updated Title"
    assert p1.text["text"].tolist() == ["Updated body, t(28) = 2.10, p = .045."]
    assert p1["stat"]["df"].tolist() == ["(28)"]
    assert p1["eq"]["df"].tolist() == ["(28)"]
    assert p1["equation"]["latex"].tolist() == ["x^2"]
    assert p1.extraction["diagnostics"]["paper_classification"]["paper_type_confidence"] == 0.88
    assert p1.extraction["fields"]["title"]["state"] == "extracted"
    assert p1["figure"]["image"].isna().all()  # image bytes omitted unless include_images=True

    # Subset pushdown + include_images=True attaches figure_image as data URI
    subset = corpus.read_parquet_corpus(root, paper_ids=["p1"], include_images=True)
    assert len(subset) == 1
    expected_uri = "data:image/png;base64," + base64.b64encode(img_bytes).decode("ascii")
    assert subset[0]["figure"]["image"].tolist() == [expected_uri]


def test_read_nested_parquet_via_pc_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pq_file = tmp_path / "batch.parquet"
    pq_file.write_bytes(b"PAR1")
    doc = _sample_v13("n1", "Nested Paper", "Hello nested.")
    row = {**doc, "extraction_json": orjson.dumps(doc.pop("extraction")).decode()}
    _install_fake_pyarrow(monkeypatch, {pq_file: [row]})

    paper = pc.read(pq_file)
    assert isinstance(paper, pc.Paper)
    assert paper.paper_id == "n1"
    assert paper.title == "Nested Paper"
    assert paper["equation"]["latex"].tolist() == ["y = ax + b"]
    assert paper.extraction["fields"]["title"]["state"] == "extracted"


def test_bibr_batch_output_directories_and_force_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1_old = _sample_v13("p1", "Old Title", "Old text.")
    p1_new = _sample_v13("p1", "New Title", "New text.")
    p1_new["url"] = [{"url_id": 1, "href": "https://example.org", "where": "furniture"}]
    p2 = _sample_v13("p2", "Second Paper", "Second text.")

    # 1. `bibr batch --format jsonl-zst` root dir (<out>/shards/ + run_info.json + outcomes.jsonl)
    zst_out = tmp_path / "batch_zst"
    shards_dir = zst_out / "shards"
    shards_dir.mkdir(parents=True)
    (zst_out / "run_info.json").write_text('{"run_id": "abc", "n_inputs": 2}', encoding="utf-8")
    (zst_out / "outcomes.jsonl").write_text(
        '{"paper_id": "p1", "status": "ok"}\n', encoding="utf-8"
    )
    (zst_out / "runs.jsonl").write_text('{"run_id": "abc"}\n', encoding="utf-8")
    (shards_dir / "part-00001.jsonl.zst").write_bytes(
        corpus.zstd_compress(orjson.dumps(p1_old) + b"\n" + orjson.dumps(p2) + b"\n")
    )
    (shards_dir / "part-00002.jsonl.zst").write_bytes(
        corpus.zstd_compress(orjson.dumps(p1_new) + b"\n")
    )
    assert corpus.resolve_corpus_source(zst_out) == ("jsonl", shards_dir)
    assert corpus.is_jsonl_shard_dir(zst_out)
    assert pc.list_corpus_paper_ids(zst_out) == ["p1", "p2"]

    read_zst = pc.read(zst_out)
    assert isinstance(read_zst, pc.PaperList)
    assert [p.paper_id for p in read_zst] == ["p1", "p2"]
    assert read_zst[0].title == "New Title"  # --force newest shard wins

    subset_zst = pc.read_corpus(zst_out, paper_ids=["p2"])
    assert [p.paper_id for p in subset_zst] == ["p2"]

    # 2. `bibr batch --format parquet` root dir (<out>/tables/ + run_info.json + outcomes.jsonl)
    pq_out = tmp_path / "batch_pq"
    tables_dir = pq_out / "tables"
    (tables_dir / "paper").mkdir(parents=True)
    (pq_out / "run_info.json").write_text('{"run_id": "def", "n_inputs": 1}', encoding="utf-8")
    (pq_out / "outcomes.jsonl").write_text('{"paper_id": "p1", "status": "ok"}\n', encoding="utf-8")
    part1 = tables_dir / "paper" / "part-00001.parquet"
    part1.write_bytes(b"PAR1")
    store: dict[Path, list[dict[str, Any]]] = {
        part1: [
            {
                "paper_id": "p1",
                "schema_version": "13.0",
                "file_name": "p1.pdf",
                "sha256": "a" * 64,
                "input_format": "pdf",
                "title": "Batch Parquet Title",
                "keywords": ["k1"],
                "producer": "bibr",
                "producer_version": "1.0.0",
                "completed_at": dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC),
                "extraction_extra_json": None,
            }
        ]
    }
    # JSONL round trips below can use the real pyarrow.Codec for Zstandard.
    with monkeypatch.context() as parquet:
        _install_fake_pyarrow(parquet, store)
        assert corpus.resolve_corpus_source(pq_out) == ("parquet", tables_dir)
        assert corpus.is_parquet_corpus_dir(pq_out)
        assert pc.list_corpus_paper_ids(pq_out) == ["p1"]
        read_pq = pc.read(pq_out)
        assert isinstance(read_pq, pc.Paper)
        assert read_pq.title == "Batch Parquet Title"

    # 3. `bibr batch --format json` root dir skips run_info.json without warnings
    json_out = tmp_path / "batch_json"
    json_out.mkdir()
    (json_out / "run_info.json").write_text('{"run_id": "ghi", "n_inputs": 1}', encoding="utf-8")
    (json_out / "outcomes.jsonl").write_text(
        '{"paper_id": "p2", "status": "ok"}\n', encoding="utf-8"
    )
    (json_out / "p2.json").write_bytes(orjson.dumps(p2))
    import warnings

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        read_json = pc.read(json_out)
    assert isinstance(read_json, pc.Paper)
    assert read_json.paper_id == "p2"
    # Python may collect a socket or an event loop of another test in between and warn of it.
    assert not [w for w in caught if not issubclass(w.category, ResourceWarning)]

    # 4. write_jsonl_corpus single file + sharded directory roundtrip
    out_single = tmp_path / "export.jsonl.zst"
    pc.write_jsonl_corpus(read_zst, out_single)
    roundtrip = pc.read_corpus(out_single)
    assert [p.paper_id for p in roundtrip] == ["p1", "p2"]
    assert roundtrip[0].title == "New Title"
    assert roundtrip[0].url["where"].tolist() == ["furniture"]

    out_shards = tmp_path / "export_shards"
    written = pc.write_jsonl_corpus(read_zst, out_shards, shard_size=1)
    assert isinstance(written, list) and len(written) == 2
    assert [p.paper_id for p in pc.read(out_shards)] == ["p1", "p2"]
