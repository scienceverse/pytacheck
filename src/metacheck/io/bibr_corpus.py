"""Direct readers for ``bibr`` corpus archive formats: Parquet tables, nested Parquet, and JSONL(+Zstd).

``bibr batch`` writes three high-throughput corpus layouts:

* **Multi-table Zstd Parquet directories** (default): either flat
  (``paper.parquet``, ``text.parquet``, ...) or chunk-sharded
  (``paper/part-00001.parquet``, ``text/part-00001.parquet``, ...).
* **Sharded JSONL+Zstd** (``part-00001.jsonl.zst`` or plain ``.jsonl``).
* **Single-file nested Parquet** (``corpus.parquet``, one row per paper, also
  returned by ``POST /papers/jobs/results`` with ``format="parquet"``).

Reading ``.jsonl`` and ``.jsonl.zst`` uses Python 3.14's stdlib
:mod:`compression.zstd` (falling back to optional ``zstandard`` on older
Pythons) and :mod:`orjson`, with zero extra dependencies. Parquet reading
imports optional ``pyarrow`` lazily.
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

from metacheck.papers.io import from_bibr
from metacheck.papers.model import Paper, PaperList

__all__ = [
    "is_jsonl_shard_dir",
    "is_parquet_corpus_dir",
    "is_zstd",
    "iter_jsonl",
    "list_parquet_paper_ids",
    "read_jsonl",
    "read_nested_parquet",
    "read_parquet_corpus",
    "zstd_available",
    "zstd_compress",
    "zstd_decompress",
]

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_PART_FILE_RE = re.compile(r"^part-(\d+)\.parquet$")
_PAPER_TABLE = "paper"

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
    except ImportError:
        try:
            import zstandard  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            return False
    return True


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
    except ImportError as exc:
        raise ImportError(
            "Reading Zstandard-compressed bibr files requires Python 3.14+ or `pip install zstandard`."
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
    except ImportError as exc:
        raise ImportError(
            "Writing Zstandard-compressed data requires Python 3.14+ or `pip install zstandard`."
        ) from exc


# ---------------------------------------------------------------------------
# Sharded JSONL / JSONL+Zstd
# ---------------------------------------------------------------------------


def is_jsonl_shard_dir(path: str | PathLike[str]) -> bool:
    """Whether *path* is a directory of ``.jsonl`` / ``.jsonl.zst`` shards (and no plain paper files)."""
    target = Path(path)
    if not target.is_dir():
        return False
    has_jsonl = False
    for entry in target.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        low = entry.name.lower()
        if low.endswith((".json", ".xml", ".docx")):
            return False
        if low.endswith((".jsonl", ".jsonl.zst")):
            has_jsonl = True
    return has_jsonl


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


def iter_jsonl(
    path_or_dir: str | PathLike[str], *, include_images: bool = False
) -> Iterator[Paper]:
    """Stream :class:`~metacheck.papers.Paper` objects from a ``.jsonl`` / ``.jsonl.zst`` file or shard dir."""
    target = Path(path_or_dir)
    if target.is_dir():
        files = sorted(
            p
            for p in target.iterdir()
            if p.is_file()
            and not p.name.startswith(".")
            and p.name.lower().endswith((".jsonl.zst", ".jsonl"))
        )
        for fp in files:
            for payload in _iter_jsonl_dicts(fp):
                yield from_bibr(payload, include_images=include_images)
        return
    for payload in _iter_jsonl_dicts(target):
        yield from_bibr(payload, include_images=include_images)


def read_jsonl(path_or_dir: str | PathLike[str], *, include_images: bool = False) -> PaperList:
    """Read all papers from a ``.jsonl`` / ``.jsonl.zst`` file or shard directory."""
    return PaperList(list(iter_jsonl(path_or_dir, include_images=include_images)))


# ---------------------------------------------------------------------------
# Parquet helpers (lazy pyarrow import)
# ---------------------------------------------------------------------------


def _import_pyarrow() -> tuple[Any, Any]:
    try:
        import pyarrow.dataset as ds  # type: ignore[import-not-found]
        import pyarrow.parquet as pq  # type: ignore[import-not-found]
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


def is_parquet_corpus_dir(path: str | PathLike[str]) -> bool:
    """Whether *path* is a ``bibr batch`` Parquet tables directory (flat or chunk-sharded)."""
    target = Path(path)
    return target.is_dir() and _table_source_path(target, _PAPER_TABLE) is not None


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
    return payload


def list_parquet_paper_ids(tables_dir: str | PathLike[str]) -> list[str]:
    """Return every distinct ``paper_id`` in a ``bibr batch`` Parquet tables directory."""
    ds_mod, _ = _import_pyarrow()
    root = Path(tables_dir)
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
    """Read papers from a ``bibr batch`` Parquet tables directory (flat or chunk-sharded).

    *paper_ids* pushes a ``paper_id`` filter down into PyArrow Dataset scans so
    reading a subset from a large corpus avoids scanning unrelated row groups.
    """
    ds_mod, _ = _import_pyarrow()
    root = Path(tables_dir)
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


def read_nested_parquet(path: str | PathLike[str], *, include_images: bool = False) -> PaperList:
    """Read a single-file nested ``bibr`` Parquet archive (one row per paper)."""
    _, pq_mod = _import_pyarrow()
    table = pq_mod.read_table(Path(path))
    papers: list[Paper] = []
    for row in table.to_pylist():
        extraction_raw = row.pop("extraction_json", None)
        row["extraction"] = (
            orjson.loads(extraction_raw) if isinstance(extraction_raw, str) else None
        )
        for key in _CONTENT_ARRAY_TABLES:
            items = row.get(key)
            if items is None:
                row[key] = []
            elif key in ("bib_match", "metadata_match"):
                row[key] = [
                    _clean_match_row(dict(item)) for item in items if isinstance(item, Mapping)
                ]
        papers.append(from_bibr(row, include_images=include_images))
    return PaperList(papers)
