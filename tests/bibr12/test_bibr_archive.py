"""Tests for ``.bibr`` v1 archival format and Parquet 13.x extension-field preservation."""

from __future__ import annotations

import base64
import copy
import json
import zipfile
from pathlib import Path
from typing import Any

import orjson
import pytest

import metacheck as pc
from metacheck.io.bibr_archive import (
    ArchiveError,
    ArchiveIntegrityError,
    canonical_json_bytes,
    compute_content_sha256,
    compute_export_sha256,
    decode_paper,
    encode_paper,
    inspect_bibr_archive,
    is_bibr_archive,
    is_bibr_shard_dir,
    iter_bibr_archive,
    iter_bibr_archive_payloads,
    list_bibr_archive_paper_ids,
    read_bibr_archive,
    read_bibr_archive_bytes,
    write_bibr_archive,
)
from metacheck.io.bibr_corpus import (
    _normalize_nested_row,
    _reconstruct_paper_dict,
    list_corpus_paper_ids,
    read_corpus,
    resolve_corpus_source,
)

FIXTURES = Path(__file__).parent / "fixtures"
V13_FULL = FIXTURES / "bibr_13_0_full.json"
V13_XML = FIXTURES / "bibr_13_0_publisher_xml.json"

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)
_TINY_PNG_URI = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii")


def _load_v13_payload(path: Path = V13_FULL, *, paper_id: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = orjson.loads(path.read_bytes())
    if paper_id is not None:
        data["paper_id"] = paper_id
    return data


def _make_rich_payload(paper_id: str = "rich-01") -> dict[str, Any]:
    data = _load_v13_payload(V13_FULL, paper_id=paper_id)
    data["metadata"]["title"] = "Testing <i> & <x> and &lt;literal&gt;"
    data["metadata"]["title_formatted"] = (
        "Testing <i>&lt;i&gt;</i> &amp; &lt;x&gt; and &amp;lt;literal&amp;gt;"
    )
    data["metadata"]["abstract"] = "Abstract sentence one. Abstract sentence two."
    data["metadata"]["abstract_formatted"] = None
    data["metadata"]["future_meta_flag"] = {"nested": [1, 2, 3]}
    data["future_root_ext"] = "v13.2-value"
    data["text"] = [
        {
            "text_id": 1,
            "text": "Abstract sentence one.",
            "kind": "abstract",
            "paragraph_id": 1,
            "section_id": 1,
            "page_number": 1,
            "formatted": "Abstract <i>sentence</i> one.",
        },
        {
            "text_id": 2,
            "text": "Abstract sentence two.",
            "kind": "abstract",
            "paragraph_id": 1,
            "section_id": 1,
            "page_number": 1,
            "formatted": "Abstract sentence two.",
        },
        {
            "text_id": 3,
            "text": "See Smith (2020) and t(28) = 2.45, p = .021 at https://example.org.",
            "kind": "body",
            "paragraph_id": 2,
            "section_id": 2,
            "page_number": 1,
            "formatted": "See Smith (2020) and <i>t</i>(28) = 2.45, <i>p</i> = .021 at https://example.org.",
            "future_row_only": 42,
        },
        {
            "text_id": 4,
            "text": "Figure 1. Sample plot.",
            "kind": "caption",
            "paragraph_id": None,
            "section_id": None,
            "page_number": 2,
            "formatted": "<b>Figure 1.</b> Sample plot.",
        },
        {
            "text_id": 5,
            "text": "Table 1. Summary stats.",
            "kind": "caption",
            "paragraph_id": None,
            "section_id": None,
            "page_number": 2,
            "formatted": "Table 1. Summary stats.",
        },
        {
            "text_id": 6,
            "text": "Entity test: <tag> & &lt;keep&gt;",
            "kind": "body",
            "paragraph_id": 3,
            "section_id": 2,
            "page_number": 2,
            "formatted": "Entity test: &lt;tag&gt; &amp; &amp;lt;keep&amp;gt;",
        },
    ]
    data["xref"] = [
        {
            "xref_id": 1,
            "target_id": 1,
            "xref_type": "bib",
            "contents": "Smith (2020)",
            "text_id": 3,
            "start": 4,
            "end": 16,
        },
        {
            "xref_id": 2,
            "target_id": 1,
            "xref_type": "bib",
            "contents": "non-matching-override",
            "text_id": 3,
            "start": 4,
            "end": 16,
        },
    ]
    data["stat"] = [
        {
            "stat_id": 1,
            "text_id": 3,
            "start": 21,
            "end": 43,
            "grp_id": 1,
            "verbatim": "t(28) = 2.45, p = .021",
            "lhs": "t",
            "df": "28",
            "comp": "=",
            "rhs": "2.45",
        }
    ]
    data["url"] = [
        {
            "url_id": 1,
            "href": "https://example.org",
            "link_text": "https://example.org",
            "text_id": 3,
            "start": 47,
            "end": 66,
            "table_id": None,
        }
    ]
    data["figure"] = [
        {
            "figure_id": 1,
            "label": "Figure 1",
            "section_id": 2,
            "text_id": 4,
            "caption": "Figure 1. Sample plot.",
            "page_number": 2,
            "image": _TINY_PNG_URI,
            "alt_text": None,
            "image_file": None,
        },
        {
            "figure_id": 2,
            "label": "Figure 2",
            "section_id": 2,
            "text_id": 4,
            "caption": "Custom non-derived caption",
            "page_number": 2,
            # Non-canonical base64 with whitespace must remain untouched verbatim
            "image": _TINY_PNG_URI + "\n",
            "alt_text": None,
            "image_file": None,
        },
    ]
    data["table"] = [
        {
            "table_id": 1,
            "label": "Table 1",
            "section_id": 2,
            "text_id": 5,
            "caption": "Table 1. Summary stats.",
            "page_number": 2,
            "contents": [["A & B", "C < D"], ["1", "2"]],
            "html": "<table><thead><tr><th>A &amp; B</th><th>C &lt; D</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>",
            "header_rows": 1,
        }
    ]
    return data


# ── Codec v1 exact round-trip ────────────────────────────────────────────────


def test_codec_v1_lossless_roundtrip_with_all_derivations_and_extras() -> None:
    payload = _make_rich_payload("codec-rich")
    blobs: dict[str, bytes] = {}
    encoded = encode_paper(payload, blobs=blobs, verify_roundtrip=True)

    assert encoded["$v"] == 1
    assert "$raw" not in encoded
    assert len(blobs) == 1  # only canonical PNG extracted; whitespace URI stays literal
    assert "abstract:join" in encoded.get("$m", [])
    assert "title:fmt" in encoded.get("$m", [])
    assert "text" in encoded.get("$t", [])

    decoded = decode_paper(encoded, blobs=blobs)
    assert canonical_json_bytes(decoded) == canonical_json_bytes(payload)
    assert decoded["future_root_ext"] == "v13.2-value"
    assert decoded["metadata"]["future_meta_flag"] == {"nested": [1, 2, 3]}
    assert decoded["text"][2]["future_row_only"] == 42
    assert "future_row_only" not in decoded["text"][0]
    assert decoded["text"][5]["text"] == "Entity test: <tag> & &lt;keep&gt;"
    assert decoded["figure"][0]["image"] == _TINY_PNG_URI
    assert decoded["figure"][1]["image"] == _TINY_PNG_URI + "\n"


def test_codec_v1_reserved_key_collision_uses_raw_fallback() -> None:
    payload = _load_v13_payload()
    payload["$v"] = "future-user-key"
    encoded = encode_paper(payload, blobs={})
    assert "$raw" in encoded
    decoded = decode_paper(encoded, blobs={})
    assert canonical_json_bytes(decoded) == canonical_json_bytes(payload)


def test_content_sha256_invariance_across_run_metadata() -> None:
    p1 = _make_rich_payload("p1")
    p2 = copy.deepcopy(p1)
    p2["paper_id"] = "p2"
    p2["source"]["file_name"] = "renamed.pdf"
    p2["extraction"]["completed_at"] = "2099-01-01T00:00:00Z"
    p2["figure"][0]["image"] = None
    assert compute_content_sha256(p1) == compute_content_sha256(p2)
    assert compute_export_sha256(p1) != compute_export_sha256(p2)


# ── Container v1 single-paper, multi-paper, sharded & integrity ──────────────


def test_single_and_multi_paper_archive_roundtrip_and_dedup_blobs(tmp_path: Path) -> None:
    p1 = _make_rich_payload("paper-alpha")
    p2 = _make_rich_payload("paper-beta")
    p2["metadata"]["title"] = "Second Paper Title"
    p2["metadata"]["title_formatted"] = "Second Paper Title"

    single_path = tmp_path / "single.bibr"
    write_bibr_archive(p1, single_path, compression_level=6)
    assert is_bibr_archive(single_path)
    assert is_bibr_archive(single_path.read_bytes())

    insp = inspect_bibr_archive(single_path)
    assert insp.papers == 1
    assert insp.figures == 1
    assert insp.profile == "full"
    assert insp.format_version == 1
    assert insp.codec_version == 1

    # pc.read() unwraps single-paper .bibr to Paper
    loaded_single = pc.read(single_path)
    assert isinstance(loaded_single, pc.Paper)
    assert loaded_single.paper_id == "paper-alpha"
    assert loaded_single.info["title"].iloc[0] == "Testing <i> & <x> and &lt;literal&gt;"
    assert pd_isna(loaded_single["figure"]["image"].iloc[0])

    # With include_images=True, binary figure blob is restored as exact data URI
    loaded_with_img = pc.read(single_path, include_images=True)
    assert isinstance(loaded_with_img, pc.Paper)
    assert loaded_with_img["figure"]["image"].iloc[0] == _TINY_PNG_URI

    # Multi-paper archive deduplicates identical figure blobs across papers
    corpus_path = tmp_path / "corpus.bibr"
    write_bibr_archive([p1, p2], corpus_path, compression_level=6)
    insp_multi = inspect_bibr_archive(corpus_path)
    assert insp_multi.papers == 2
    assert insp_multi.figures == 1  # deduplicated by SHA-256!

    assert list_bibr_archive_paper_ids(corpus_path) == ["paper-alpha", "paper-beta"]
    assert list_corpus_paper_ids(corpus_path) == ["paper-alpha", "paper-beta"]
    assert pc.list_bibr_corpus(corpus_path) == ["paper-alpha", "paper-beta"]

    loaded_multi = pc.read(corpus_path)
    assert isinstance(loaded_multi, pc.PaperList)
    assert [p.paper_id for p in loaded_multi] == ["paper-alpha", "paper-beta"]

    # Selective paper_ids read respects requested order
    subset = read_bibr_archive(corpus_path, paper_ids=["paper-beta"])
    assert [p.paper_id for p in subset] == ["paper-beta"]
    assert subset[0].info["title"].iloc[0] == "Second Paper Title"

    # Streaming iterator works identically
    streamed = list(iter_bibr_archive(corpus_path))
    assert [p.paper_id for p in streamed] == ["paper-alpha", "paper-beta"]

    # In-memory bytes reader
    mem_papers = read_bibr_archive_bytes(corpus_path.read_bytes())
    assert [p.paper_id for p in mem_papers] == ["paper-alpha", "paper-beta"]


def test_profile_core_and_drop_table_html(tmp_path: Path) -> None:
    p1 = _make_rich_payload("core-paper")
    core_path = tmp_path / "core.bibr"
    write_bibr_archive(p1, core_path, profile="core", drop_table_html=True, compression_level=3)
    insp = inspect_bibr_archive(core_path)
    assert insp.profile == "core"
    assert insp.transforms == ("drop_table_html",)

    raw_decoded = next(iter(iter_bibr_archive_payloads(core_path)))
    assert set(raw_decoded["extraction"]).issubset(
        {"producer", "converter", "completed_at", "fields", "validation", "warnings"}
    )
    assert raw_decoded["table"][0]["html"] is None

    paper = pc.read(core_path)
    assert isinstance(paper, pc.Paper)
    assert paper.paper_id == "core-paper"
    assert len(paper["text"]) == 6


def test_sharded_batch_bibr_layout_and_deduplication(tmp_path: Path) -> None:
    batch_dir = tmp_path / "batch_out"
    shards_dir = batch_dir / "shards"
    p1 = _load_v13_payload(V13_FULL, paper_id="p-1")
    p2 = _load_v13_payload(V13_XML, paper_id="p-2")
    p1_updated = copy.deepcopy(p1)
    p1_updated["metadata"]["title"] = "Updated P1 Title"
    p1_updated["metadata"]["title_formatted"] = "Updated P1 Title"

    written = write_bibr_archive([p1, p2], shards_dir, shard_size=1, compression_level=3)
    assert isinstance(written, list) and len(written) == 2
    assert [p.name for p in written] == ["part-00001.bibr", "part-00002.bibr"]

    # Append a third shard via write_bibr_archive(..., shard_size=1) -> must append part-00003 without overwriting part-00001
    written_more = write_bibr_archive([p1_updated], shards_dir, shard_size=1, compression_level=3)
    assert isinstance(written_more, list) and [p.name for p in written_more] == ["part-00003.bibr"]
    (batch_dir / "run_info.json").write_text('{"run_id": "test-run"}\n', encoding="utf-8")

    assert is_bibr_shard_dir(batch_dir)
    assert is_bibr_shard_dir(shards_dir)
    assert resolve_corpus_source(batch_dir) == ("bibr", shards_dir)
    assert list_corpus_paper_ids(batch_dir) == ["p-1", "p-2"]

    corpus = read_corpus(batch_dir)
    assert [p.paper_id for p in corpus] == ["p-1", "p-2"]
    assert corpus[0].info["title"].iloc[0] == "Updated P1 Title"

    # pc.read(batch_dir) auto-resolves <out>/shards/*.bibr
    via_read = pc.read(batch_dir)
    assert isinstance(via_read, pc.PaperList)
    assert [p.paper_id for p in via_read] == ["p-1", "p-2"]
    assert via_read[0].info["title"].iloc[0] == "Updated P1 Title"

    # With deduplicate=False all three records are returned
    all_recs = read_bibr_archive(batch_dir, deduplicate=False)
    assert len(all_recs) == 3


def test_write_bibr_archive_from_paper_objects_and_cli(tmp_path: Path) -> None:
    p1 = pc.read(V13_FULL)
    p2 = pc.read(V13_XML)
    assert isinstance(p1, pc.Paper) and isinstance(p2, pc.Paper)

    out_path = tmp_path / "from_papers.bibr"
    write_bibr_archive(pc.PaperList([p1, p2]), out_path, compression_level=3)
    reloaded = pc.read(out_path)
    assert isinstance(reloaded, pc.PaperList)
    assert len(reloaded) == 2
    assert reloaded[0].info["title"].iloc[0] == p1.info["title"].iloc[0]

    # CLI: pytacheck read <json> -o <out.bibr>
    from metacheck.cli import main as cli_main

    cli_out = tmp_path / "cli_out.bibr"
    rc = cli_main(["read", str(V13_FULL), "-o", str(cli_out)])
    assert rc == 0
    assert is_bibr_archive(cli_out)
    assert pc.read(cli_out).info["title"].iloc[0] == p1.info["title"].iloc[0]


def test_archive_integrity_tamper_detection(tmp_path: Path) -> None:
    p1 = _make_rich_payload("tamper-01")
    archive_path = tmp_path / "orig.bibr"
    write_bibr_archive(p1, archive_path, compression_level=3)

    # Tamper with block bytes while keeping valid ZIP_STORED container
    tampered = tmp_path / "tampered.bibr"
    with (
        zipfile.ZipFile(archive_path, "r") as src,
        zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_STORED) as dst,
    ):
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename.startswith("papers/"):
                data = data[:-1] + bytes([data[-1] ^ 0xFF])
            dst.writestr(info, data)

    with pytest.raises(ArchiveIntegrityError):
        read_bibr_archive(tampered, verify=True)

    # Wrong mimetype rejected
    bad_mime = tmp_path / "bad_mime.bibr"
    with zipfile.ZipFile(bad_mime, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("mimetype", b"application/octet-stream")
    assert not is_bibr_archive(bad_mime)
    with pytest.raises(ArchiveError):
        inspect_bibr_archive(bad_mime)


# ── Web, API, App & MCP integration ──────────────────────────────────────────


def test_web_api_app_mcp_accept_bibr_archive(tmp_path: Path) -> None:
    p1 = _make_rich_payload("surface-01")
    archive_path = tmp_path / "paper.bibr"
    write_bibr_archive(p1, archive_path, compression_level=3)
    raw = archive_path.read_bytes()

    # Web uploads
    from metacheck.web.uploads import check_zip, file_kind

    assert file_kind(raw[:512], ("mimetype", "manifest.json", "index.jsonl.zst")) == "bibr"
    assert check_zip(archive_path) == "bibr"

    # API upload reader
    from metacheck.api.app import _read_upload, _read_uploads

    api_paper = _read_upload(raw, "paper.bibr", "req-1")
    assert isinstance(api_paper, pc.Paper)
    assert api_paper.paper_id == "surface-01"
    batch_papers = _read_uploads([(raw, "paper.bibr")], "req-2")
    assert len(batch_papers) == 1 and batch_papers[0].paper_id == "surface-01"

    # Gradio app classification & reader
    from metacheck.app.package import PAPER_SUFFIXES
    from metacheck.app.run import _read as app_read

    assert ".bibr" in PAPER_SUFFIXES
    app_paper, _ = app_read(archive_path, tmp_path)
    assert app_paper.paper_id == "surface-01"

    # MCP paper reader
    from metacheck.mcp import _mcp_read_paper

    mcp_paper = _mcp_read_paper(str(archive_path))
    assert mcp_paper.paper_id == "surface-01"


# ── PR #427 Parquet 13.x extension-field lossless preservation ───────────────


def test_parquet_13x_paper_extras_and_completed_at_raw() -> None:
    paper_row = {
        "paper_id": "pq-ext-1",
        "schema_version": "13.2",
        "file_name": "paper.pdf",
        "sha256": "a" * 64,
        "input_format": "pdf",
        "title": "Parquet Extras Paper",
        "producer": "bibr",
        "producer_version": "0.10.0",
        "completed_at": "2026-06-01T12:00:00Z",
        "extraction_extra_json": json.dumps(
            {
                "_completed_at_raw": "2026-06-01T14:00:00+02:00",
                "_present": ["pages"],
                "_paper_extras": {
                    "root": {"future_root": {"k": "v"}},
                    "source": {"u": {"ingest_id": "ing-9"}},
                    "metadata": {"u": {"journal_abbrev": "J. Test."}},
                    "tables": {
                        "text": {"0": {"u": {"lang_score": 0.99}}},
                        "bib_match": {
                            "0": {
                                "u": {"match_rank": 1},
                                "n": {"author": {"0": {"u": {"orcid": "0000-0001-2345-6789"}}}},
                            }
                        },
                    },
                    "ext_nested": {"producer": {"channel": "beta"}},
                    "ext_tables": {"extraction_pages": {"0": {"u": {"dpi": 300}}}},
                },
            }
        ),
    }
    table_rows = {
        "text": [{"paper_id": "pq-ext-1", "text_id": 1, "text": "Hello.", "kind": "body"}],
        "bib_match": [
            {
                "paper_id": "pq-ext-1",
                "bib_id": 1,
                "service": "crossref",
                "author": [{"given": "Ada", "family": "Lovelace"}],
            }
        ],
        "extraction_pages": [{"paper_id": "pq-ext-1", "page": 1, "width": 612.0, "height": 792.0}],
    }

    reconstructed = _reconstruct_paper_dict(paper_row, table_rows, include_images=False)
    assert reconstructed["future_root"] == {"k": "v"}
    assert reconstructed["source"]["ingest_id"] == "ing-9"
    assert reconstructed["metadata"]["journal_abbrev"] == "J. Test."
    assert reconstructed["text"][0]["lang_score"] == 0.99
    assert reconstructed["bib_match"][0]["match_rank"] == 1
    assert reconstructed["bib_match"][0]["author"][0]["orcid"] == "0000-0001-2345-6789"
    assert reconstructed["extraction"]["completed_at"] == "2026-06-01T14:00:00+02:00"
    assert reconstructed["extraction"]["producer"]["channel"] == "beta"
    assert reconstructed["extraction"]["pages"][0]["dpi"] == 300
    assert "_paper_extras" not in reconstructed["extraction"]
    assert "_completed_at_raw" not in reconstructed["extraction"]

    # Nested Parquet extra_json restoration (and backwards compatibility when absent)
    nested_row = {
        "paper_id": "pq-ext-2",
        "schema_version": "13.2",
        "source": {"file_name": "p.pdf", "sha256": "b" * 64, "input_format": "pdf"},
        "metadata": {"title": "Nested"},
        "text": [{"text_id": 1, "text": "Hi.", "kind": "body"}],
        "extraction_json": json.dumps({"producer": {"name": "bibr", "version": "0.10.0"}}),
        "extra_json": json.dumps(
            {
                "root": {"future_nested_root": 123},
                "metadata": {"u": {"extra_meta": "yes"}},
                "tables": {"text": {"0": {"u": {"custom_tag": "ok"}}}},
            }
        ),
    }
    norm = _normalize_nested_row(nested_row)
    assert "extra_json" not in norm
    assert norm["future_nested_root"] == 123
    assert norm["metadata"]["extra_meta"] == "yes"
    assert norm["text"][0]["custom_tag"] == "ok"


def test_hostile_decode_bounds_duplicate_zip_recursive_read_and_api_precheck(
    tmp_path: Path,
) -> None:
    from metacheck.api.app import ApiError, _read_bibr_archive_upload
    from metacheck.io.bibr_archive import ARCHIVE_MIMETYPE, inspect_bibr_archive_bytes
    from metacheck.mcp import _mcp_read_paper

    # 1. Columnar bomb (huge n) rejected before allocation.
    bomb = {
        "$v": 1,
        "$t": ["text"],
        "p": {"text": {"$c": 1, "n": 20_000_000, "k": ["a"], "d": {"a": ["c", 1]}}},
    }
    with pytest.raises(ValueError, match=r"row count|cell"):
        decode_paper(bomb)

    # 2. Negative, duplicate, bool, and OOB indices rejected.
    for bad_idx in ([-1], [1, 1], [True], [4]):
        bad_sp = {
            "$v": 1,
            "$t": ["text"],
            "p": {
                "text": {
                    "$c": 1,
                    "n": 4,
                    "k": ["a"],
                    "d": {"a": ["sp", 0, bad_idx, [1] * len(bad_idx)]},
                }
            },
        }
        with pytest.raises(ValueError):
            decode_paper(bad_sp)

    # 3. Negative figure row index rejected.
    bad_fig = {
        "$v": 1,
        "$b": [[-1, "figures/a.png", "image/png"]],
        "p": {"figure": [{"image": None}]},
    }
    with pytest.raises(ArchiveError, match="figure row index"):
        decode_paper(bad_fig, blobs={"figures/a.png": b"x"})

    # 4. Duplicate ZIP members rejected.
    dup_zip = tmp_path / "dup.bibr"
    with zipfile.ZipFile(dup_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("mimetype", ARCHIVE_MIMETYPE)
        zf.writestr("manifest.json", "{}")
        zf.writestr("manifest.json", "{}")
    with pytest.raises(ArchiveError, match="Duplicate ZIP member"):
        inspect_bibr_archive(dup_zip)

    # 5. Directory path refused cleanly in single-file write mode.
    p1 = _load_v13_payload(V13_FULL, paper_id="p-1")
    p2 = _load_v13_payload(V13_XML, paper_id="p-2")
    with pytest.raises(IsADirectoryError):
        write_bibr_archive(p1, tmp_path)

    # 6. Standalone .bibr in general folder does NOT hijack recursive read().
    mixed = tmp_path / "mixed"
    sub = mixed / "sub"
    sub.mkdir(parents=True)
    write_bibr_archive(p1, mixed / "standalone.bibr", compression_level=3)
    (sub / "nested.json").write_bytes(orjson.dumps(p2))
    assert not is_bibr_shard_dir(mixed)
    loaded = pc.read(mixed, recursive=True)
    assert isinstance(loaded, pc.PaperList)
    assert {p.paper_id for p in loaded} == {"p-1", "p-2"}

    # 7. Fast single-paper pre-check in API and MCP rejects multi-paper archives.
    multi_path = tmp_path / "multi.bibr"
    write_bibr_archive([p1, p2], multi_path, compression_level=3)
    insp_b = inspect_bibr_archive_bytes(multi_path.read_bytes())
    assert insp_b.papers == 2
    with pytest.raises(ApiError, match="got 2 papers"):
        _read_bibr_archive_upload(multi_path.read_bytes())
    with pytest.raises(ValueError, match="got 2 papers"):
        _mcp_read_paper(str(multi_path))


def test_paper_write_and_cli_bibr_opt_in(tmp_path: Path) -> None:
    p1 = pc.read(V13_FULL)
    p2 = pc.read(V13_XML)
    demo12 = pc.demopaper()
    assert isinstance(p1, pc.Paper) and isinstance(p2, pc.Paper)

    # 1. Default format stays JSON with case-sensitive suffix stripping preserved
    json_path = pc.paper_write(p1, "default_paper", tmp_path)
    assert isinstance(json_path, Path) and json_path.suffix == ".json"
    assert not is_bibr_archive(json_path)
    upper_json = pc.paper_write(p1, "report.JSON", tmp_path)
    assert isinstance(upper_json, Path) and upper_json.name == "report.JSON.json"

    # 2. Explicit format="bibr" on single Paper
    b_single = pc.paper_write(p1, "single_out", tmp_path, format="bibr")
    assert isinstance(b_single, Path) and b_single.name == "single_out.bibr"
    assert is_bibr_archive(b_single)
    assert pc.read(b_single).info["title"].iloc[0] == p1.info["title"].iloc[0]

    # 3. Inferred format="bibr" from .bibr extension
    b_inferred = pc.paper_write(p1, "inferred.bibr", tmp_path)
    assert isinstance(b_inferred, Path) and b_inferred.name == "inferred.bibr"
    assert is_bibr_archive(b_inferred)

    # 4. PaperList + single file_name (str OR 1-element list) writes ONE multi-paper .bibr archive
    #    and preserves each paper's native schema version independently (12.0 + 13.0 mixed!)
    mixed_list = pc.PaperList([demo12, p1])
    b_corpus = pc.paper_write(mixed_list, ["corpus.bibr"], tmp_path)
    assert isinstance(b_corpus, Path) and b_corpus.name == "corpus.bibr"
    insp_mixed = inspect_bibr_archive(b_corpus)
    assert insp_mixed.papers == 2
    assert [e.schema_version for e in insp_mixed.entries] == ["12.0", "13.0"]
    reloaded = pc.read(b_corpus)
    assert isinstance(reloaded, pc.PaperList) and len(reloaded) == 2

    # 5. PaperList + format="bibr" with file_name=None writes per-paper .bibr files
    plist = pc.PaperList([p1, p2])
    per_dir = tmp_path / "per_paper"
    b_list = pc.paper_write(plist, save_path=per_dir, format="bibr")
    assert isinstance(b_list, list) and len(b_list) == 2
    assert all(p.suffix == ".bibr" and is_bibr_archive(p) for p in b_list)

    # 6. Path traversal, Windows reserved names, filename collisions, and mismatched counts refused
    for bad_name in ("../outside", "/tmp/abs", "sub/nested", "CON", "trailing.", ".hidden"):
        with pytest.raises(ValueError, match="Invalid"):
            pc.paper_write(p1, bad_name, tmp_path, format="bibr")
    bad_paper = copy.deepcopy(p1)
    bad_paper.paper_id = "../escape"
    with pytest.raises(ValueError, match="Invalid paper_id"):
        pc.paper_write(bad_paper, save_path=tmp_path, format="bibr")
    with pytest.raises(ValueError, match="Filename collision"):
        pc.paper_write(plist, ["same", "same.json"], tmp_path, format="bibr")
    with pytest.raises(ValueError, match="expects either 1 file_name"):
        pc.paper_write(plist, ["a", "b", "c"], tmp_path, format="bibr")

    # 7. Arbitrary-precision >64-bit integer survives archive write + verified read
    bigint_doc = _load_v13_payload(V13_FULL, paper_id="bigint-paper")
    bigint_doc["bigint_ext"] = 18446744073709551617
    bigint_path = tmp_path / "bigint.bibr"
    write_bibr_archive(bigint_doc, bigint_path, compression_level=3)
    decoded_bigint = next(iter(iter_bibr_archive_payloads(bigint_path, verify=True)))
    assert decoded_bigint["bigint_ext"] == 18446744073709551617

    # 8. CLI `pytacheck read --format bibr`, conflict detection, and existing .bibr directory
    from metacheck.cli import main as cli_main

    cli_dir = tmp_path / "cli_bibr_dir"
    rc = cli_main(["read", str(V13_FULL), "-o", str(cli_dir), "--format", "bibr"])
    assert rc == 0
    written = list(cli_dir.glob("*.bibr"))
    assert len(written) == 1 and is_bibr_archive(written[0])
    assert (
        cli_main(["read", str(V13_FULL), "-o", str(tmp_path / "x.bibr"), "--format", "json"]) != 0
    )
    assert (
        cli_main(["read", str(V13_FULL), "-o", str(tmp_path / "x.json"), "--format", "bibr"]) != 0
    )
    dir_dot_bibr = tmp_path / "folder.bibr"
    dir_dot_bibr.mkdir()
    assert cli_main(["read", str(V13_FULL), "-o", str(dir_dot_bibr), "--format", "bibr"]) == 0
    assert len(list(dir_dot_bibr.glob("*.bibr"))) == 1


def test_convert_bibr_output_format_bibr(tmp_path: Path) -> None:
    import io
    import re
    import shutil

    import httpx

    from metacheck.io.bibr_archive import ARCHIVE_MIMETYPE
    from metacheck.io.bibr_convert import (
        _ARCHIVE_ACCEPT,
        _bibr_save_result,
        _decode_response_bytes,
        _output_filename,
        convert_bibr,
    )
    from tests.io.conftest import api

    # Final-extension handling preserves .xhtml, a..pdf, dotfiles
    assert _output_filename("paper.xhtml", "bibr") == "paper.bibr"
    assert _output_filename("a..pdf", "bibr") == "a..bibr"
    assert _output_filename("a.pdf", "bibr") == "a.bibr"

    # Already-decoded JSON with Content-Encoding: zstd is NOT double-decompressed
    fake_already_decoded = httpx.Response(
        200,
        content=b'{"paper_id":"x"}',
        headers={"Content-Encoding": "zstd", "Content-Type": "application/json"},
    )
    assert _decode_response_bytes(fake_already_decoded) == b'{"paper_id":"x"}'

    p1 = _load_v13_payload(V13_FULL, paper_id="srv-p1")
    p2 = _load_v13_payload(V13_XML, paper_id="srv-p2")
    arch1_path = tmp_path / "srv1.bibr"
    arch2_path = tmp_path / "srv2.bibr"
    write_bibr_archive(p1, arch1_path, compression_level=3)
    write_bibr_archive(p2, arch2_path, compression_level=3)
    arch1_bytes = arch1_path.read_bytes()
    arch2_bytes = arch2_path.read_bytes()

    pdf1 = tmp_path / "one.pdf"
    pdf2 = tmp_path / "two.pdf"
    pdf1.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n")
    shutil.copy(pdf1, pdf2)

    seen_reqs: list[httpx.Request] = []
    job_counter = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal job_counter
        seen_reqs.append(request)
        path = request.url.path
        if request.method == "POST" and path == "/papers/extract":
            # Reject ?format=bibr just like preceding bibr serve releases!
            if request.url.params.get("format") == "bibr":
                return httpx.Response(400, json={"detail": "format must be 'json' or 'parquet'"})
            if request.url.host == "legacy.example":
                return httpx.Response(
                    200, content=orjson.dumps(p1), headers={"Content-Type": "application/json"}
                )
            return httpx.Response(
                200,
                content=arch1_bytes,
                headers={"Content-Type": ARCHIVE_MIMETYPE},
            )
        if request.method == "POST" and path == "/papers/jobs":
            assert request.headers.get("accept") == "application/json"
            job_counter += 1
            return httpx.Response(202, json={"job_id": f"j{job_counter}", "status": "queued"})
        if request.method == "POST" and path == "/papers/jobs/status":
            assert request.headers.get("accept") == "application/json"
            jids = orjson.loads(request.content)["job_ids"]
            return httpx.Response(
                200,
                json={
                    "jobs": {j: {"job_id": j, "status": "succeeded"} for j in jids},
                    "missing": [],
                },
            )
        if request.method == "GET" and path == "/papers/jobs/j1/result":
            return httpx.Response(
                200, content=arch1_bytes, headers={"Content-Type": ARCHIVE_MIMETYPE}
            )
        if request.method == "GET" and path == "/papers/jobs/j2/result":
            return httpx.Response(
                200, content=arch2_bytes, headers={"Content-Type": ARCHIVE_MIMETYPE}
            )
        if request.method == "POST" and path == "/api/convert":
            return httpx.Response(
                200, content=orjson.dumps(p1), headers={"Content-Type": "application/json"}
            )
        return httpx.Response(404)

    # 1. tables + output_format="bibr" and colliding basenames rejected upfront
    with pytest.raises(ValueError, match="tables projection"):
        convert_bibr(
            pdf1,
            tmp_path / "bad",
            backend="selfhosted",
            tables=["metadata"],
            output_format="bibr",
        )
    coll_docx = tmp_path / "one.docx"
    coll_docx.write_bytes(b"PK")
    with pytest.raises(ValueError, match="Filename collision"):
        convert_bibr(
            [pdf1, coll_docx], tmp_path / "coll", backend="selfhosted", output_format="bibr"
        )

    local = re.compile(r"http://localhost:8000/.*")
    legacy_re = re.compile(r"https://legacy\.example/.*")
    surf_re = re.compile(r"https://surf\.example/api/.*")
    with api(
        "apis",
        routes={
            ("GET", local): handler,
            ("POST", local): handler,
            ("POST", legacy_re): handler,
            ("POST", surf_re): handler,
        },
    ):
        # 2. selfhosted negotiates via Accept (no ?format=bibr) and writes verified raw .bibr
        out_self = convert_bibr(pdf1, tmp_path / "self", backend="selfhosted", output_format="bibr")
        assert out_self.endswith("one.bibr")
        assert Path(out_self).read_bytes() == arch1_bytes
        extract_req = next(r for r in seen_reqs if r.url.path == "/papers/extract")
        assert "format" not in extract_req.url.params
        assert extract_req.headers.get("accept") == _ARCHIVE_ACCEPT

        # 2b. Preceding bibr serve release ignores unknown Accept, returns JSON, packed losslessly
        out_legacy = convert_bibr(
            pdf1,
            tmp_path / "legacy_bibr",
            backend="selfhosted",
            api_url="https://legacy.example",
            output_format="bibr",
        )
        assert out_legacy.endswith("one.bibr")
        assert is_bibr_archive(out_legacy)
        assert pc.read(out_legacy).paper_id == "srv-p1"

        # 3. bibr async bulk backend sends JSON Accept on submit/status and archive Accept on result
        out_bulk = convert_bibr(
            [pdf1, pdf2],
            tmp_path / "bulk_bibr",
            backend="bibr",
            api_url="http://localhost:8000",
            output_format="bibr",
        )
        assert [Path(p).name for p in out_bulk] == ["one.bibr", "two.bibr"]
        assert Path(out_bulk[0]).read_bytes() == arch1_bytes
        assert Path(out_bulk[1]).read_bytes() == arch2_bytes
        res_reqs = [r for r in seen_reqs if r.url.path.endswith("/result")]
        assert all("format" not in r.url.params for r in res_reqs)
        assert all(r.headers.get("accept") == _ARCHIVE_ACCEPT for r in res_reqs)

        # 4. surf backend returns JSON and auto-packs losslessly into .bibr
        out_surf = convert_bibr(
            pdf1,
            tmp_path / "surf_bibr",
            backend="surf",
            api_url="https://surf.example/api",
            output_format="bibr",
        )
        assert out_surf.endswith("one.bibr")
        assert is_bibr_archive(out_surf)
        assert pc.read(out_surf).paper_id == "srv-p1"

    # 5. Malformed .bibr (mimetype-only ZIP) and unsupported schema 11.0 JSON are refused
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("mimetype", ARCHIVE_MIMETYPE)
    with pytest.raises(ArchiveError):
        _bibr_save_result(buf.getvalue(), pdf1, tmp_path / "bad_zip", output_format="bibr")

    with pytest.raises(ValueError, match=r"12\.x/13\.x"):
        _bibr_save_result(
            b'{"paper_id":"old","schema_version":"11.0"}',
            pdf1,
            tmp_path / "bad_v11",
            output_format="bibr",
        )


def pd_isna(val: Any) -> bool:
    import pandas as pd

    return bool(pd.isna(val))
