"""Direct readers for ``bibr`` corpus archive formats: ``.bibr`` archives, Parquet tables, nested Parquet, and JSONL(+Zstd).

``bibr`` writes four corpus layouts:

* **``.bibr`` v1 archives** (single paper, multi-paper corpus, or sharded
  ``shards/part-00001.bibr`` from ``bibr batch --format bibr``).
* **Multi-table Zstd Parquet directories** (default): either flat
  (``paper.parquet``, ``text.parquet``, ...) or chunk-sharded
  (``paper/part-00001.parquet``, ``text/part-00001.parquet``, ...).
* **Sharded JSONL+Zstd** (``part-00001.jsonl.zst`` or plain ``.jsonl``).
* **Single-file nested Parquet** (``corpus.parquet``, one row per paper, also
  returned by ``POST /papers/jobs/results`` with ``format="parquet"``).

Reading ``.bibr``, ``.jsonl`` and ``.jsonl.zst`` uses Python 3.14's stdlib
:mod:`compression.zstd` (falling back to optional ``zstandard`` or ``pyarrow``
on older Pythons) and :mod:`orjson`, with zero extra dependencies. Parquet
reading imports optional ``pyarrow`` lazily.
"""

from __future__ import annotations

import base64
import datetime as dt
import re
from collections.abc import Iterator, Mapping, Sequence
from os import PathLike
from pathlib import Path
from typing import Any

import orjson

from metacheck._values import is_missing
from metacheck.papers.io import from_bibr
from metacheck.papers.model import Paper, PaperList

__all__ = [
    "inspect_bibr_archive",
    "is_bibr_archive",
    "is_bibr_shard_dir",
    "is_jsonl_shard_dir",
    "is_parquet_corpus_dir",
    "is_zstd",
    "iter_bibr_archive",
    "iter_jsonl",
    "list_bibr_corpus",
    "list_corpus_paper_ids",
    "list_parquet_paper_ids",
    "read_bibr_archive",
    "read_bibr_corpus",
    "read_corpus",
    "read_jsonl",
    "read_nested_parquet",
    "read_parquet_corpus",
    "resolve_corpus_source",
    "write_bibr_archive",
    "write_bibr_jsonl",
    "write_jsonl_corpus",
    "zstd_available",
    "zstd_compress",
    "zstd_decompress",
]

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_PART_FILE_RE = re.compile(r"^part-(\d+)\.parquet$")
_SHARD_JSONL_RE = re.compile(r"^part-(\d+)\.jsonl(?:\.zst)?$")
_PAPER_TABLE = "paper"
_BATCH_LEDGER_FILES = frozenset({"outcomes.jsonl", "runs.jsonl"})
_BATCH_META_FILES = frozenset({"run_info.json"})

_SOURCE_FIELDS: tuple[str, ...] = ("file_name", "sha256", "input_format")
_METADATA_FIELDS: tuple[str, ...] = (
    "title",
    "title_formatted",
    "abstract",
    "abstract_formatted",
    "keywords",
    "doi",
    "pmid",
    "pmcid",
    "arxiv",
    "language",
    "paper_type",
    "article_type",
    "oecd_l1",
    "oecd_l2",
    "journal",
    "volume",
    "issue",
    "first_page",
    "last_page",
    "issn",
    "publisher",
    "published",
    "published_date",
    "license",
    "license_url",
    "license_spdx",
    "funding_statement",
    "coi_statement",
    "ethics_statement",
    "data_availability",
)
_CONTENT_ARRAY_TABLES: tuple[str, ...] = (
    "author",
    "affiliation",
    "funding",
    "text",
    "section",
    "url",
    "bib",
    "bib_author",
    "xref",
    "figure",
    "table",
    "footnote",
    "supplement",
    "subject",
    "contributor",
    "review",
    "review_text",
    "equation",
    "stat",
    "metadata_match",
    "affiliation_match",
    "funding_match",
    "bib_match",
)
_EXTRACTION_TABLES: tuple[str, ...] = (
    "extraction_pages",
    "extraction_float_parts",
    "extraction_text_regions",
    "extraction_section_classification",
    "extraction_xref_tier",
    "extraction_consolidation",
    "extraction_verification",
    "extraction_fields",
    "extraction_validation_issues",
    "extraction_warnings",
)


# ---------------------------------------------------------------------------
# Zstandard compression (Python 3.14 stdlib compression.zstd, else zstandard)
# ---------------------------------------------------------------------------


def is_zstd(data: bytes | bytearray | memoryview) -> bool:
    """Whether *data* starts with the Zstandard frame magic number."""
    return len(data) >= 4 and bytes(data[:4]) == _ZSTD_MAGIC


def zstd_available() -> bool:
    """Whether Zstandard compression/decompression is available in this runtime."""
    try:
        from compression import zstd  # type: ignore[import-not-found]  # noqa: F401

        return True
    except ImportError:
        pass
    try:
        import zstandard  # type: ignore[import-not-found]  # noqa: F401

        return True
    except ImportError:
        pass
    try:
        import pyarrow as pa  # type: ignore[import-not-found, import-untyped]

        pa.Codec("zstd")
        return True
    except Exception:
        return False


def zstd_decompress(data: bytes | bytearray | memoryview) -> bytes:
    """Decompress a Zstandard-compressed payload."""
    try:
        from compression import zstd  # type: ignore[import-not-found]

        return bytes(zstd.decompress(data))
    except ImportError:
        pass
    try:
        import zstandard  # type: ignore[import-not-found]

        dctx = zstandard.ZstdDecompressor()
        with dctx.stream_reader(bytes(data)) as reader:
            return bytes(reader.read())
    except ImportError:
        pass
    try:
        import pyarrow as pa  # type: ignore[import-not-found, import-untyped]

        with pa.CompressedInputStream(pa.BufferReader(bytes(data)), "zstd") as stream:
            return bytes(stream.readall())
    except ImportError as exc:
        raise ImportError(
            "Reading Zstandard-compressed bibr files requires Python 3.14+, pyarrow, or `pip install zstandard`."
        ) from exc


def zstd_compress(data: bytes | bytearray | memoryview, *, level: int = 3) -> bytes:
    """Compress *data* with Zstandard."""
    try:
        from compression import zstd  # type: ignore[import-not-found]

        return bytes(zstd.compress(data, level=level))
    except ImportError:
        pass
    try:
        import zstandard  # type: ignore[import-not-found]

        return bytes(zstandard.ZstdCompressor(level=level).compress(bytes(data)))
    except ImportError:
        pass
    try:
        import pyarrow as pa  # type: ignore[import-not-found, import-untyped]

        return bytes(pa.Codec("zstd", compression_level=level).compress(bytes(data), asbytes=True))
    except ImportError as exc:
        raise ImportError(
            "Writing Zstandard-compressed data requires Python 3.14+, pyarrow, or `pip install zstandard`."
        ) from exc


# ---------------------------------------------------------------------------
# Sharded JSONL / JSONL+Zstd & corpus layout detection
# ---------------------------------------------------------------------------


def _has_plain_paper_files(target: Path) -> bool:
    """Whether *target* directly holds per-paper JSON/XML/DOCX files (ignoring ``run_info.json``)."""
    for entry in target.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        low = entry.name.lower()
        if low in _BATCH_META_FILES:
            continue
        if low.endswith((".json", ".xml", ".docx")):
            return True
    return False


def _jsonl_shard_files(target: Path) -> list[Path]:
    """Return sorted paper JSONL / JSONL+Zstd files in *target*, excluding batch ledger logs."""
    files = [
        p
        for p in target.iterdir()
        if p.is_file()
        and not p.name.startswith(".")
        and p.name.lower() not in _BATCH_LEDGER_FILES
        and p.name.lower().endswith((".jsonl.zst", ".jsonl"))
    ]
    return sorted(
        files,
        key=lambda p: (
            int(match.group(1)) if (match := _SHARD_JSONL_RE.match(p.name)) else 0,
            p.name,
        ),
    )


def resolve_corpus_source(path: str | PathLike[str]) -> tuple[str, Path] | None:
    """Resolve *path* to ``('bibr', path)``, ``('parquet', tables_dir)``, ``('nested_parquet', file)``, or ``('jsonl', path_or_dir)``.

    Matches ``bibr export-json`` layout discovery: accepts a ``bibr batch``
    output directory (resolving ``<out>/tables/`` or ``<out>/shards/``), a
    direct ``tables/`` or ``shards/`` directory, a single ``.bibr`` archive,
    a single nested ``.parquet`` archive, or a single ``.jsonl`` / ``.jsonl.zst``
    shard.
    """
    from metacheck.io.bibr_archive import archive_files, is_bibr_archive

    target = Path(path)
    if not target.exists():
        return None
    if target.is_file():
        low = target.name.lower()
        if low.endswith(".bibr") or is_bibr_archive(target):
            return ("bibr", target)
        if low.endswith(".parquet"):
            return ("nested_parquet", target)
        if low.endswith((".jsonl.zst", ".jsonl")):
            return ("jsonl", target)
        return None
    if not target.is_dir():
        return None
    if _table_source_path(target, _PAPER_TABLE) is not None:
        return ("parquet", target)
    tables_sub = target / "tables"
    if tables_sub.is_dir() and _table_source_path(tables_sub, _PAPER_TABLE) is not None:
        return ("parquet", tables_sub)
    shards_sub = target / "shards"
    if shards_sub.is_dir():
        if archive_files(shards_sub):
            return ("bibr", shards_sub)
        if _jsonl_shard_files(shards_sub):
            return ("jsonl", shards_sub)
    if archive_files(target):
        return ("bibr", target)
    if _jsonl_shard_files(target):
        return ("jsonl", target)
    return None


def is_jsonl_shard_dir(path: str | PathLike[str]) -> bool:
    """Whether *path* is a JSONL/JSONL+Zstd shard directory or ``bibr batch --format jsonl-zst`` dir."""
    target = Path(path)
    if not target.is_dir() or _has_plain_paper_files(target):
        return False
    shards_sub = target / "shards"
    if shards_sub.is_dir() and _jsonl_shard_files(shards_sub):
        return True
    return bool(_jsonl_shard_files(target))


def _iter_jsonl_dicts(path: Path) -> Iterator[dict[str, Any]]:
    raw = path.read_bytes()
    if is_zstd(raw) or path.name.lower().endswith(".zst"):
        raw = zstd_decompress(raw)
    for lineno, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        payload = orjson.loads(stripped)
        if not isinstance(payload, dict):
            raise ValueError(
                f"{path}:{lineno}: expected a JSON object, got {type(payload).__name__}"
            )
        yield payload


def _resolve_jsonl_target(path_or_dir: str | PathLike[str]) -> Path:
    target = Path(path_or_dir)
    if target.is_dir():
        shards_sub = target / "shards"
        if (
            shards_sub.is_dir()
            and _jsonl_shard_files(shards_sub)
            and not _jsonl_shard_files(target)
        ):
            return shards_sub
    return target


def _iter_jsonl_payloads(path_or_dir: str | PathLike[str]) -> Iterator[dict[str, Any]]:
    target = _resolve_jsonl_target(path_or_dir)
    if target.is_dir():
        for fp in _jsonl_shard_files(target):
            yield from _iter_jsonl_dicts(fp)
        return
    yield from _iter_jsonl_dicts(target)


def _select_payloads(
    payloads: Iterator[dict[str, Any]],
    *,
    paper_ids: Sequence[str] | None = None,
    deduplicate: bool = True,
) -> list[dict[str, Any]]:
    wanted = {str(pid) for pid in paper_ids} if paper_ids is not None else None
    if not deduplicate:
        selected = [p for p in payloads if wanted is None or str(p.get("paper_id") or "") in wanted]
        if paper_ids is not None:
            order_map = {str(pid): i for i, pid in enumerate(paper_ids)}
            selected.sort(key=lambda p: order_map.get(str(p.get("paper_id") or ""), len(order_map)))
        return selected

    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    anonymous: list[dict[str, Any]] = []
    for payload in payloads:
        raw_pid = payload.get("paper_id")
        pid = str(raw_pid) if raw_pid not in (None, "") else ""
        if wanted is not None and pid not in wanted:
            continue
        if not pid:
            anonymous.append(payload)
            continue
        if pid not in by_id:
            order.append(pid)
        by_id[pid] = payload  # latest shard wins (--force re-runs)

    if paper_ids is not None:
        return [by_id[str(pid)] for pid in paper_ids if str(pid) in by_id]
    return [by_id[pid] for pid in order] + anonymous


def iter_jsonl(
    path_or_dir: str | PathLike[str], *, include_images: bool = False
) -> Iterator[Paper]:
    """Stream :class:`~metacheck.papers.Paper` objects from a ``.jsonl`` / ``.jsonl.zst`` file, shard dir, or ``bibr batch`` dir."""
    for payload in _iter_jsonl_payloads(path_or_dir):
        yield from_bibr(payload, include_images=include_images)


def read_jsonl(
    path_or_dir: str | PathLike[str],
    *,
    paper_ids: Sequence[str] | None = None,
    include_images: bool = False,
    deduplicate: bool = True,
) -> PaperList:
    """Read papers from a ``.jsonl`` / ``.jsonl.zst`` file, shard dir, or ``bibr batch`` dir.

    With ``deduplicate=True`` (default), repeated ``paper_id`` entries across
    later shards (e.g. ``bibr batch --force``) keep the newest record while
    preserving first-seen order.
    """
    selected = _select_payloads(
        _iter_jsonl_payloads(path_or_dir),
        paper_ids=paper_ids,
        deduplicate=deduplicate,
    )
    return PaperList([from_bibr(p, include_images=include_images) for p in selected])


# ---------------------------------------------------------------------------
# Parquet helpers (lazy pyarrow import)
# ---------------------------------------------------------------------------


def _import_pyarrow() -> tuple[Any, Any]:
    try:
        import pyarrow.dataset as ds  # type: ignore[import-not-found, import-untyped]
        import pyarrow.parquet as pq  # type: ignore[import-not-found, import-untyped]
    except ImportError as exc:
        raise ImportError(
            "Reading bibr Parquet files requires pyarrow: pip install pyarrow "
            '(or pip install "metacheck[bibr]")'
        ) from exc
    return ds, pq


def _table_source_path(tables_dir: Path, table_name: str) -> Path | None:
    flat = tables_dir / f"{table_name}.parquet"
    if flat.is_file():
        return flat
    part_dir = tables_dir / table_name
    if part_dir.is_dir() and any(
        p.is_file() and p.suffix == ".parquet" and not p.name.startswith(".")
        for p in part_dir.iterdir()
    ):
        return part_dir
    return None


def _resolve_parquet_dir(path: str | PathLike[str]) -> Path:
    target = Path(path)
    if target.is_dir() and _table_source_path(target, _PAPER_TABLE) is None:
        tables_sub = target / "tables"
        if tables_sub.is_dir() and _table_source_path(tables_sub, _PAPER_TABLE) is not None:
            return tables_sub
    return target


def is_parquet_corpus_dir(path: str | PathLike[str]) -> bool:
    """Whether *path* is a ``bibr batch`` Parquet tables directory (or batch output dir with ``tables/`` and no per-paper files)."""
    target = Path(path)
    if not target.is_dir():
        return False
    if _table_source_path(target, _PAPER_TABLE) is not None:
        return True
    tables_sub = target / "tables"
    return (
        not _has_plain_paper_files(target)
        and tables_sub.is_dir()
        and _table_source_path(tables_sub, _PAPER_TABLE) is not None
    )


def _sorted_parts(part_dir: Path) -> list[Path]:
    return sorted(
        (
            p
            for p in part_dir.iterdir()
            if p.is_file() and p.suffix == ".parquet" and not p.name.startswith(".")
        ),
        key=lambda p: (
            int(match.group(1)) if (match := _PART_FILE_RE.match(p.name)) else 0,
            p.name,
        ),
    )


def _clean_match_row(row: dict[str, Any]) -> dict[str, Any]:
    for list_key in ("author", "editor"):
        people = row.get(list_key)
        if isinstance(people, list):
            row[list_key] = [
                {k: v for k, v in person.items() if v is not None}
                for person in people
                if isinstance(person, Mapping)
            ]
    funders = row.get("funder")
    if isinstance(funders, list):
        row["funder"] = [dict(f) for f in funders if isinstance(f, Mapping)]
    return row


def _format_timestamp(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, str):
        return val
    if isinstance(val, dt.datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=dt.UTC)
        else:
            val = val.astimezone(dt.UTC)
        return str(val.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return str(val)


def _read_table_by_paper(
    ds_mod: Any,
    tables_dir: Path,
    table_name: str,
    *,
    paper_ids: Sequence[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Read *table_name* grouped by ``paper_id``, keeping the latest shard's rows per paper."""
    src = _table_source_path(tables_dir, table_name)
    if src is None:
        return {}
    filt = ds_mod.field("paper_id").isin(list(paper_ids)) if paper_ids is not None else None
    by_paper: dict[str, list[dict[str, Any]]] = {}
    if src.is_file():
        rows = ds_mod.dataset(src, format="parquet").to_table(filter=filt).to_pylist()
        for row in rows:
            pid = str(row["paper_id"])
            by_paper.setdefault(pid, []).append(row)
        return by_paper

    for part in _sorted_parts(src):
        rows = ds_mod.dataset(part, format="parquet").to_table(filter=filt).to_pylist()
        if not rows:
            continue
        shard_groups: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            pid = str(row["paper_id"])
            shard_groups.setdefault(pid, []).append(row)
        by_paper.update(shard_groups)
    return by_paper


_EXTRACTION_TABLE_PATHS: dict[str, tuple[str, ...]] = {
    "extraction_pages": ("extraction", "pages"),
    "extraction_float_parts": ("extraction", "float_parts"),
    "extraction_text_regions": ("extraction", "text_regions"),
    "extraction_section_classification": ("extraction", "diagnostics", "section_classification"),
    "extraction_xref_tier": ("extraction", "diagnostics", "xref_tier"),
    "extraction_consolidation": ("extraction", "diagnostics", "consolidation"),
    "extraction_verification": ("extraction", "diagnostics", "verification"),
    "extraction_validation_issues": ("extraction", "validation", "issues"),
    "extraction_warnings": ("extraction", "warnings"),
}


def _apply_model_extras(obj: dict[str, Any], extra: Mapping[str, Any]) -> None:
    """Restore forward-compatible 13.x unknown keys onto *obj* (matching bibr PR #427)."""
    unknown = extra.get("u")
    if isinstance(unknown, Mapping):
        obj.update(unknown)
    nested = extra.get("n")
    if isinstance(nested, Mapping):
        for field_name, sub_extra in nested.items():
            target = obj.get(field_name)
            if isinstance(target, list) and isinstance(sub_extra, Mapping):
                for idx_str, item_extra in sub_extra.items():
                    idx = int(idx_str)
                    if 0 <= idx < len(target) and isinstance(target[idx], dict):
                        _apply_model_extras(target[idx], item_extra)
            elif isinstance(target, dict) and isinstance(sub_extra, Mapping):
                _apply_model_extras(target, sub_extra)


def _apply_paper_extras(payload: dict[str, Any], extras: Mapping[str, Any]) -> None:
    """Restore forward-compatible 13.x unknown keys onto a reconstructed paper dict."""
    root_unknown = extras.get("root")
    if isinstance(root_unknown, Mapping):
        payload.update(root_unknown)

    src_extra = extras.get("source")
    if isinstance(src_extra, Mapping) and isinstance(payload.get("source"), dict):
        _apply_model_extras(payload["source"], src_extra)

    meta_extra = extras.get("metadata")
    if isinstance(meta_extra, Mapping) and isinstance(payload.get("metadata"), dict):
        _apply_model_extras(payload["metadata"], meta_extra)

    table_extras = extras.get("tables")
    if isinstance(table_extras, Mapping):
        for tname, row_map in table_extras.items():
            rows = payload.get(tname)
            if isinstance(rows, list) and isinstance(row_map, Mapping):
                for idx_str, row_extra in row_map.items():
                    idx = int(idx_str)
                    if 0 <= idx < len(rows) and isinstance(rows[idx], dict):
                        _apply_model_extras(rows[idx], row_extra)

    extraction = payload.get("extraction")
    if not isinstance(extraction, dict):
        return

    ext_nested = extras.get("ext_nested")
    if isinstance(ext_nested, Mapping):
        for key, unknown in ext_nested.items():
            if not isinstance(unknown, Mapping):
                continue
            if key == "diagnostics.paper_classification":
                diag = extraction.get("diagnostics")
                if isinstance(diag, dict) and isinstance(diag.get("paper_classification"), dict):
                    diag["paper_classification"].update(unknown)
            elif isinstance(extraction.get(key), dict):
                extraction[key].update(unknown)

    ext_fields = extras.get("ext_fields")
    if isinstance(ext_fields, Mapping) and isinstance(extraction.get("fields"), dict):
        for fname, f_extra in ext_fields.items():
            rec = extraction["fields"].get(fname)
            if isinstance(rec, dict) and isinstance(f_extra, Mapping):
                _apply_model_extras(rec, f_extra)

    ext_tables = extras.get("ext_tables")
    if isinstance(ext_tables, Mapping):
        for tname, row_map in ext_tables.items():
            path = _EXTRACTION_TABLE_PATHS.get(tname)
            if path is None or not isinstance(row_map, Mapping):
                continue
            node: Any = payload
            for part in path:
                node = node.get(part) if isinstance(node, Mapping) else None
            if isinstance(node, list):
                for idx_str, row_extra in row_map.items():
                    idx = int(idx_str)
                    if 0 <= idx < len(node) and isinstance(node[idx], dict):
                        _apply_model_extras(node[idx], row_extra)


def _reconstruct_paper_dict(
    paper_row: dict[str, Any],
    table_rows: Mapping[str, list[dict[str, Any]]],
    *,
    include_images: bool,
) -> dict[str, Any]:
    """Reassemble a bibr v13 export dict from flat/sharded Parquet rows."""
    extra_raw = paper_row.get("extraction_extra_json")
    extra: dict[str, Any] = orjson.loads(extra_raw) if isinstance(extra_raw, str) else {}
    present = set(extra.get("_present") or ())

    source = {k: paper_row.get(k) for k in _SOURCE_FIELDS}
    metadata = {k: paper_row.get(k) for k in _METADATA_FIELDS}
    if metadata.get("keywords") is None:
        metadata["keywords"] = []

    img_by_fig_id: dict[int, str] = {}
    if include_images:
        for img in table_rows.get("figure_image", ()):
            fid = img.get("figure_id")
            media = img.get("media_type")
            raw_bytes = img.get("image_bytes")
            if fid is not None and media and isinstance(raw_bytes, bytes | bytearray):
                b64 = base64.b64encode(bytes(raw_bytes)).decode("ascii")
                img_by_fig_id[int(fid)] = f"data:{media};base64,{b64}"

    payload: dict[str, Any] = {
        "paper_id": paper_row["paper_id"],
        "schema_version": paper_row.get("schema_version") or "13.0",
        "source": source,
        "metadata": metadata,
    }

    for tname in _CONTENT_ARRAY_TABLES:
        rows: list[dict[str, Any]] = []
        for raw_row in table_rows.get(tname, ()):
            clean = {k: v for k, v in raw_row.items() if k != "paper_id"}
            if tname == "figure" and include_images and clean.get("image") is None:
                fid = clean.get("figure_id")
                if fid is not None and int(fid) in img_by_fig_id:
                    clean["image"] = img_by_fig_id[int(fid)]
            if tname in ("bib_match", "metadata_match"):
                clean = _clean_match_row(clean)
            rows.append(clean)
        payload[tname] = rows

    extraction: dict[str, Any] = {
        "producer": {
            "name": paper_row.get("producer") or "bibr",
            "version": paper_row.get("producer_version") or "0.0.0",
            "build_sha": paper_row.get("producer_build_sha"),
        }
    }
    if "converter" in present or paper_row.get("converter") is not None:
        if paper_row.get("converter") is not None:
            extraction["converter"] = {
                "name": paper_row["converter"],
                "version": paper_row.get("converter_version") or "",
                "build_sha": paper_row.get("converter_build_sha"),
            }
        else:
            extraction["converter"] = None

    completed_at = extra.get("_completed_at_raw")
    if not isinstance(completed_at, str):
        completed_at = _format_timestamp(paper_row.get("completed_at"))
    if completed_at is not None:
        extraction["completed_at"] = completed_at

    if any(paper_row.get(k) is not None for k in ("ocr_backend", "ocr_model", "ocr_profile")):
        extraction["ocr"] = {
            "backend": paper_row.get("ocr_backend"),
            "model": paper_row.get("ocr_model"),
            "profile": paper_row.get("ocr_profile"),
        }
    elif "ocr" in present:
        extraction["ocr"] = None

    if any(paper_row.get(k) is not None for k in ("llm_provider", "llm_model", "llm_backend")):
        extraction["llm"] = {
            "provider": paper_row.get("llm_provider"),
            "model": paper_row.get("llm_model"),
            "backend": paper_row.get("llm_backend"),
        }
    elif "llm" in present:
        extraction["llm"] = None

    if paper_row.get("ref_seg") is not None:
        settings: dict[str, Any] = {
            "ref_seg": paper_row.get("ref_seg"),
            "ref_parse": paper_row.get("ref_parse"),
            "crossref_enrich": paper_row.get("crossref_enrich"),
            "consolidate": paper_row.get("consolidate"),
        }
        for opt_key in ("native_text_header_footer", "native_text_formula_number", "mode"):
            if paper_row.get(opt_key) is not None:
                settings[opt_key] = paper_row[opt_key]
        if "settings_models" in extra:
            settings["models"] = extra["settings_models"]
        extraction["settings"] = settings

    if paper_row.get("total_seconds") is not None or "timings_stages" in extra:
        extraction["timings"] = {
            "stages": extra.get("timings_stages"),
            "total_seconds": paper_row.get("total_seconds"),
        }
    if "usage" in extra:
        extraction["usage"] = extra["usage"]
    if paper_row.get("enrichment_complete") is not None:
        extraction["enrichment"] = {
            "complete": paper_row["enrichment_complete"],
            "refs_enriched": paper_row.get("refs_enriched") or 0,
            "refs_total": paper_row.get("refs_total") or 0,
        }
    if "identity" in extra:
        extraction["identity"] = extra["identity"]

    has_diag = (
        "diagnostics" in present
        or paper_row.get("references_complete") is not None
        or paper_row.get("text_quality") is not None
        or paper_row.get("paper_type_confidence") is not None
        or paper_row.get("oecd_confidence") is not None
        or "diagnostics_extra" in extra
    )
    if has_diag:
        diag: dict[str, Any] = {
            "text_quality": paper_row.get("text_quality"),
            "references_complete": (
                bool(paper_row["references_complete"])
                if paper_row.get("references_complete") is not None
                else True
            ),
            "ref_seg_fallback_used": bool(paper_row.get("ref_seg_fallback_used") or False),
        }
        for sub_key, tname in (
            ("section_classification", "extraction_section_classification"),
            ("xref_tier", "extraction_xref_tier"),
            ("consolidation", "extraction_consolidation"),
            ("verification", "extraction_verification"),
        ):
            raw_sub = table_rows.get(tname, ())
            if raw_sub or f"diagnostics.{sub_key}" in present:
                diag[sub_key] = [{k: v for k, v in r.items() if k != "paper_id"} for r in raw_sub]
        if (
            "diagnostics.paper_classification" in present
            or paper_row.get("paper_type_confidence") is not None
            or paper_row.get("oecd_confidence") is not None
        ):
            diag["paper_classification"] = {
                "paper_type_confidence": paper_row.get("paper_type_confidence"),
                "oecd_confidence": paper_row.get("oecd_confidence"),
            }
        if "diagnostics_extra" in extra and isinstance(extra["diagnostics_extra"], Mapping):
            diag.update(extra["diagnostics_extra"])
        extraction["diagnostics"] = diag

    raw_fields = table_rows.get("extraction_fields", ())
    if raw_fields:
        fields_dict: dict[str, Any] = {}
        for row in raw_fields:
            rec: dict[str, Any] = {
                "state": row["state"],
                "source": row.get("source"),
                "issues": list(row.get("issues") or []),
            }
            if row.get("rule") is not None:
                rec["rule"] = row["rule"]
            fields_dict[str(row["field"])] = rec
        extraction["fields"] = fields_dict

    if "qualification" in extra:
        extraction["qualification"] = extra["qualification"]

    if paper_row.get("validation_errors") is not None:
        clean_issues: list[dict[str, Any]] = []
        for raw_iss in table_rows.get("extraction_validation_issues", ()):
            iss = {k: v for k, v in raw_iss.items() if k != "paper_id"}
            for opt in ("count", "origin_stage", "evidence_ids", "blocking"):
                if iss.get(opt) is None:
                    iss.pop(opt, None)
            clean_issues.append(iss)
        extraction["validation"] = {
            "errors": paper_row["validation_errors"],
            "warnings": paper_row.get("validation_warnings") or 0,
            "blocking": paper_row.get("validation_blocking") or 0,
            "promotable": bool(paper_row.get("validation_promotable")),
            "issues": clean_issues,
        }

    extraction["warnings"] = [
        {k: v for k, v in r.items() if k != "paper_id"}
        for r in table_rows.get("extraction_warnings", ())
    ]
    for ext_key, tname in (
        ("pages", "extraction_pages"),
        ("float_parts", "extraction_float_parts"),
        ("text_regions", "extraction_text_regions"),
    ):
        raw_ext = table_rows.get(tname, ())
        if raw_ext or ext_key in present:
            extraction[ext_key] = [{k: v for k, v in r.items() if k != "paper_id"} for r in raw_ext]

    for extra_key in ("regions", "trace"):
        if extra_key in extra:
            extraction[extra_key] = extra[extra_key]
    if "unknown" in extra and isinstance(extra["unknown"], Mapping):
        extraction.update(extra["unknown"])

    payload["extraction"] = extraction

    paper_extras = extra.get("_paper_extras")
    if isinstance(paper_extras, Mapping):
        _apply_paper_extras(payload, paper_extras)
    return payload


def list_parquet_paper_ids(tables_dir: str | PathLike[str]) -> list[str]:
    """Return every distinct ``paper_id`` in a ``bibr batch`` Parquet tables or batch output directory."""
    ds_mod, _ = _import_pyarrow()
    root = _resolve_parquet_dir(tables_dir)
    src = _table_source_path(root, _PAPER_TABLE)
    if src is None:
        return []
    if src.is_file():
        col = (
            ds_mod.dataset(src, format="parquet").to_table(columns=["paper_id"]).column("paper_id")
        )
        return list(dict.fromkeys(str(v) for v in col.to_pylist()))
    seen: dict[str, None] = {}
    for part in _sorted_parts(src):
        col = (
            ds_mod.dataset(part, format="parquet").to_table(columns=["paper_id"]).column("paper_id")
        )
        for pid in col.to_pylist():
            seen[str(pid)] = None
    return list(seen)


def read_parquet_corpus(
    tables_dir: str | PathLike[str],
    *,
    paper_ids: Sequence[str] | None = None,
    include_images: bool = False,
) -> PaperList:
    """Read papers from a ``bibr batch`` Parquet tables or batch output directory (flat or chunk-sharded).

    *paper_ids* pushes a ``paper_id`` filter down into PyArrow Dataset scans so
    reading a subset from a large corpus avoids scanning unrelated row groups.
    """
    ds_mod, _ = _import_pyarrow()
    root = _resolve_parquet_dir(tables_dir)
    paper_rows_by_id = _read_table_by_paper(ds_mod, root, _PAPER_TABLE, paper_ids=paper_ids)
    if not paper_rows_by_id:
        return PaperList()

    ordered_ids = (
        [str(pid) for pid in paper_ids if str(pid) in paper_rows_by_id]
        if paper_ids is not None
        else list(paper_rows_by_id)
    )
    table_names: list[str] = [*_CONTENT_ARRAY_TABLES, *_EXTRACTION_TABLES]
    if include_images:
        table_names.append("figure_image")

    all_tables: dict[str, dict[str, list[dict[str, Any]]]] = {
        tname: _read_table_by_paper(ds_mod, root, tname, paper_ids=ordered_ids)
        for tname in table_names
    }

    papers: list[Paper] = []
    for pid in ordered_ids:
        paper_row = paper_rows_by_id[pid][-1]
        per_paper = {tname: rows_map.get(pid, []) for tname, rows_map in all_tables.items()}
        payload = _reconstruct_paper_dict(paper_row, per_paper, include_images=include_images)
        papers.append(from_bibr(payload, include_images=include_images))
    return PaperList(papers)


def _normalize_nested_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    extra_raw = out.pop("extra_json", None)
    if "extraction_json" in out:
        extraction_raw = out.pop("extraction_json", None)
        out["extraction"] = (
            orjson.loads(extraction_raw) if isinstance(extraction_raw, str | bytes) else None
        )
    else:
        for json_col in ("source", "metadata", "extraction"):
            val = out.get(json_col)
            if isinstance(val, str | bytes):
                out[json_col] = orjson.loads(val)
    for key in _CONTENT_ARRAY_TABLES:
        items = out.get(key)
        if items is None:
            out[key] = []
        elif key in ("bib_match", "metadata_match"):
            out[key] = [_clean_match_row(dict(item)) for item in items if isinstance(item, Mapping)]
    if isinstance(extra_raw, str | bytes):
        parsed_extra = orjson.loads(extra_raw)
        if isinstance(parsed_extra, Mapping):
            _apply_paper_extras(out, parsed_extra)
    return out


def read_nested_parquet(
    path: str | PathLike[str],
    *,
    paper_ids: Sequence[str] | None = None,
    include_images: bool = False,
    deduplicate: bool = True,
) -> PaperList:
    """Read a single-file nested ``bibr`` Parquet archive (one row per paper)."""
    _, pq_mod = _import_pyarrow()
    table = pq_mod.read_table(Path(path))
    rows = (_normalize_nested_row(row) for row in table.to_pylist())
    selected = _select_payloads(rows, paper_ids=paper_ids, deduplicate=deduplicate)
    return PaperList([from_bibr(row, include_images=include_images) for row in selected])


def list_corpus_paper_ids(path: str | PathLike[str]) -> list[str]:
    """Return every distinct ``paper_id`` in any ``bibr`` corpus archive (``.bibr``, Parquet, nested Parquet, or JSONL/Zstd)."""
    resolved = resolve_corpus_source(path)
    if resolved is None:
        return []
    kind, source_path = resolved
    if kind == "bibr":
        from metacheck.io.bibr_archive import list_bibr_archive_paper_ids

        return list_bibr_archive_paper_ids(source_path)
    if kind == "parquet":
        return list_parquet_paper_ids(source_path)
    if kind == "nested_parquet":
        _, pq_mod = _import_pyarrow()
        table = pq_mod.read_table(source_path, columns=["paper_id"])
        return list(
            dict.fromkeys(str(v) for v in table.column("paper_id").to_pylist() if v is not None)
        )
    seen: dict[str, None] = {}
    for payload in _iter_jsonl_payloads(source_path):
        pid = payload.get("paper_id")
        if pid not in (None, ""):
            seen[str(pid)] = None
    return list(seen)


def read_corpus(
    path: str | PathLike[str],
    *,
    paper_ids: Sequence[str] | None = None,
    include_images: bool = False,
    deduplicate: bool = True,
) -> PaperList:
    """Read any ``bibr`` corpus output: ``.bibr`` archive/shards, batch dir, ``tables/``, ``shards/``, nested ``.parquet``, or ``.jsonl(.zst)``."""
    resolved = resolve_corpus_source(path)
    if resolved is None:
        raise ValueError(
            f"No bibr archive (.bibr), Parquet tables, nested Parquet archive, or JSONL(+Zstd) shards found at {path!s}"
        )
    kind, source_path = resolved
    if kind == "bibr":
        from metacheck.io.bibr_archive import read_bibr_archive

        return read_bibr_archive(
            source_path,
            paper_ids=paper_ids,
            include_images=include_images,
            deduplicate=deduplicate,
        )
    if kind == "parquet":
        return read_parquet_corpus(source_path, paper_ids=paper_ids, include_images=include_images)
    if kind == "nested_parquet":
        return read_nested_parquet(
            source_path,
            paper_ids=paper_ids,
            include_images=include_images,
            deduplicate=deduplicate,
        )
    return read_jsonl(
        source_path,
        paper_ids=paper_ids,
        include_images=include_images,
        deduplicate=deduplicate,
    )


def write_jsonl_corpus(
    papers: Paper | PaperList | Sequence[Paper],
    path: str | PathLike[str],
    *,
    schema_version: str = "13.0",
    compress: bool | None = None,
    shard_size: int | None = None,
    compression_level: int = 3,
    sidecar: bool = False,
) -> Path | list[Path]:
    """Write *papers* as compact JSONL or Zstd-compressed ``.jsonl.zst`` (single file or shards).

    When *shard_size* is given, *path* is treated as a directory and papers are
    written into ``part-00001.jsonl.zst`` (or ``.jsonl`` when ``compress=False``)
    shards. Otherwise *path* is the destination file and compression defaults to
    ``True`` when the filename ends with ``.zst``. When ``sidecar=True`` and
    ``schema_version == "13.0"``, any populated 12.6 fields omitted by strict
    13.0 are preserved in ``<path>.v126-extras.json`` (or ``<dir>/v126-extras.json``).
    """
    from metacheck.io.bibr12 import (
        _json_default,
        _paper_to_bibr12,
        bibr12_json,
        collect_v13_dropped_126,
    )

    if schema_version not in ("12.0", "13.0"):
        raise ValueError('schema_version must be "12.0" or "13.0"')
    items = [papers] if isinstance(papers, Paper) else list(papers)
    extras_by_id: dict[str, Any] = {}
    lines: list[bytes] = []
    for p in items:
        lines.append(
            orjson.dumps(
                _paper_to_bibr12(p, target_version=schema_version, allow_minor=True),
                default=_json_default,
                option=orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_NON_STR_KEYS,
            )
            + b"\n"
        )
        if sidecar and schema_version == "13.0":
            _, extras = collect_v13_dropped_126(p)
            if extras is not None:
                extras_by_id[str(p.paper_id)] = extras
    dest = Path(path)
    if shard_size is not None:
        if shard_size < 1:
            raise ValueError(f"shard_size must be >= 1, got {shard_size}")
        use_zst = True if compress is None else bool(compress)
        dest.mkdir(parents=True, exist_ok=True)
        ext = ".jsonl.zst" if use_zst else ".jsonl"
        written: list[Path] = []
        for idx, start in enumerate(range(0, len(lines), shard_size), start=1):
            raw = b"".join(lines[start : start + shard_size])
            shard_path = dest / f"part-{idx:05d}{ext}"
            shard_path.write_bytes(zstd_compress(raw, level=compression_level) if use_zst else raw)
            written.append(shard_path)
        if sidecar and extras_by_id:
            (dest / "v126-extras.json").write_bytes(
                (bibr12_json(extras_by_id) + "\n").encode("utf-8")
            )
        return written

    use_zst = dest.name.lower().endswith(".zst") if compress is None else bool(compress)
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = b"".join(lines)
    dest.write_bytes(zstd_compress(raw, level=compression_level) if use_zst else raw)
    if sidecar and extras_by_id:
        Path(f"{dest}.v126-extras.json").write_bytes(
            (bibr12_json(extras_by_id) + "\n").encode("utf-8")
        )
    return dest


def read_bibr_corpus(
    path: str | PathLike[str],
    paper_ids: str | Sequence[str | None] | None = None,
    include_images: bool = False,
    deduplicate: bool = True,
) -> PaperList:
    """R-parity alias of :func:`read_corpus` (port of ``R/import-bibr-corpus.R::read_bibr_corpus()``)."""
    cleaned_ids: list[str] | None = None
    if paper_ids is not None:
        raw_ids = [paper_ids] if isinstance(paper_ids, str) else list(paper_ids)
        cleaned_ids = [str(pid) for pid in raw_ids if not is_missing(pid) and str(pid)]
    return read_corpus(
        path,
        paper_ids=cleaned_ids,
        include_images=include_images,
        deduplicate=deduplicate,
    )


list_bibr_corpus = list_corpus_paper_ids


def write_bibr_jsonl(
    paper: Paper | PaperList | Sequence[Paper],
    path: str | PathLike[str],
    schema_version: str = "13.0",
    compress: bool | None = None,
    shard_size: int | None = None,
    *,
    compression_level: int = 3,
    sidecar: bool = False,
) -> Path | list[Path]:
    """R-parity alias of :func:`write_jsonl_corpus` (port of ``R/export-bibr.R::write_bibr_jsonl()``)."""
    return write_jsonl_corpus(
        paper,
        path,
        schema_version=schema_version,
        compress=compress,
        shard_size=shard_size,
        compression_level=compression_level,
        sidecar=sidecar,
    )


from metacheck.io.bibr_archive import (  # noqa: E402
    inspect_bibr_archive,
    is_bibr_archive,
    is_bibr_shard_dir,
    iter_bibr_archive,
    read_bibr_archive,
    write_bibr_archive,
)
