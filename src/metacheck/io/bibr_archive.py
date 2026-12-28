"""Direct reader and writer for ``.bibr`` v1 archival containers (single papers and corpora).

Implements the frozen ``bibr`` Codec v1 and Container v1 specification with zero
dependency on the ``bibr`` package itself. A ``.bibr`` archive is a deterministic
``ZIP_STORED`` container holding:

* ``mimetype`` — uncompressed first member (``application/vnd.bibr.archive+zip``)
* ``papers/NNNNN.jsonl.zst`` — Zstd-compressed blocks of Codec v1 encoded papers
* ``figures/<sha256>.<ext>`` — content-addressed raw binary figure blobs
* ``index.jsonl.zst`` — Zstd-compressed paper index for O(1) ID lookup & selection
* ``manifest.json`` — format/codec versions, profile, block digests and statistics

Both single-paper ``.bibr`` files, multi-paper corpus ``.bibr`` archives, and
sharded ``bibr batch --format bibr`` output directories (``shards/part-NNNNN.bibr``)
are supported.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import io
import json
import math
import os
import re
import uuid
import zipfile
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import Any, Literal

import orjson

from metacheck.papers.io import from_bibr
from metacheck.papers.model import Paper, PaperList

__all__ = [
    "ARCHIVE_EXTENSION",
    "ARCHIVE_FORMAT_VERSION",
    "ARCHIVE_MIMETYPE",
    "CODEC_VERSION",
    "DEFAULT_ARCHIVE_COMPRESSION_LEVEL",
    "ArchiveError",
    "ArchiveIndexEntry",
    "ArchiveInspection",
    "ArchiveIntegrityError",
    "ArchiveProfile",
    "ArchiveReport",
    "archive_files",
    "canonical_json_bytes",
    "compute_content_sha256",
    "compute_export_sha256",
    "decode_paper",
    "encode_paper",
    "inspect_bibr_archive",
    "inspect_bibr_archive_bytes",
    "is_bibr_archive",
    "is_bibr_shard_dir",
    "iter_bibr_archive",
    "iter_bibr_archive_payloads",
    "list_bibr_archive_paper_ids",
    "project_paper",
    "read_bibr_archive",
    "read_bibr_archive_bytes",
    "write_bibr_archive",
]

ARCHIVE_EXTENSION = ".bibr"
ARCHIVE_MIMETYPE = "application/vnd.bibr.archive+zip"
ARCHIVE_FORMAT_VERSION = 1
CODEC_VERSION = 1
CONTENT_HASH_DOMAIN = b"bibr-content-13-v1\0"
DEFAULT_ARCHIVE_COMPRESSION_LEVEL = 19
DEFAULT_BLOCK_PAPERS = 64
DEFAULT_BLOCK_MAX_RAW_BYTES = 4 * 1024 * 1024

ArchiveProfile = Literal["full", "core"]

CORE_EXTRACTION_KEYS: tuple[str, ...] = (
    "producer",
    "converter",
    "completed_at",
    "fields",
    "validation",
    "warnings",
)

_CONTENT_HASH_EXCLUDED_ROOT_KEYS = frozenset(
    {
        "paper_id",
        "schema_version",
        "source",
        "extraction",
        "metadata_match",
        "affiliation_match",
        "funding_match",
        "bib_match",
    }
)

_INLINE_TAG_RE = re.compile(r"</?(?:i|b|sub|sup)>")
_INLINE_ENTITY_RE = re.compile(r"&(lt|gt|amp);")
_INLINE_ENTITY_MAP = {"lt": "<", "gt": ">", "amp": "&"}
_DATA_URI_RE = re.compile(r"^data:([a-zA-Z0-9.+_-]+/[a-zA-Z0-9.+_-]+);base64,(.+)$", re.DOTALL)

_MEDIA_TYPE_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/tiff": ".tif",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
    "image/wmf": ".wmf",
    "image/emf": ".emf",
}

_ROOT_TABLE_KEYS: tuple[str, ...] = (
    "author",
    "affiliation",
    "funding",
    "section",
    "text",
    "bib",
    "bib_author",
    "xref",
    "url",
    "figure",
    "table",
    "footnote",
    "equation",
    "stat",
    "supplement",
    "subject",
    "contributor",
    "review",
    "review_text",
    "metadata_match",
    "affiliation_match",
    "funding_match",
    "bib_match",
)

_EXTRACTION_TABLE_PATHS: tuple[tuple[str, ...], ...] = (
    ("pages",),
    ("float_parts",),
    ("text_regions",),
    ("regions",),
    ("warnings",),
    ("validation", "issues"),
    ("diagnostics", "section_classification"),
    ("diagnostics", "xref_tier"),
    ("diagnostics", "consolidation"),
    ("diagnostics", "verification"),
    ("settings", "models"),
)

_COL_MARKER = "$c"
_VER_KEY = "$v"
_RAW_KEY = "$raw"
_BLOBS_KEY = "$b"
_META_DERIV_KEY = "$m"
_TABLES_KEY = "$t"
_EXT_TABLES_KEY = "$et"

_FIXED_ZIP_DATE = (2026, 1, 1, 0, 0, 0)
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MAX_INDEX_RAW_BYTES = 256 * 1024 * 1024
_MAX_BLOCK_RAW_BYTES = 256 * 1024 * 1024
_MAX_FIGURE_BYTES = 128 * 1024 * 1024
_MAX_TABLE_ROWS = 2_000_000
_MAX_TABLE_CELLS = 20_000_000
_MAX_RESTORED_FIGURE_BYTES = 256 * 1024 * 1024
_DECOMPRESS_CHUNK = 1 << 20

_SHARD_RE = re.compile(r"^part-(\d+)\.bibr$", re.IGNORECASE)
_ZIP_LOCAL_MAGIC = b"PK\x03\x04"
_SAFE_MEMBER_RE = re.compile(r"^[a-zA-Z0-9._/-]+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_BATCH_META_FILES = frozenset({"run_info.json"})


def _require_sha256_hex(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_HEX_RE.fullmatch(value):
        raise ArchiveIntegrityError(
            f"Archive is missing or has malformed SHA-256 digest for {label}"
        )
    return value


class ArchiveError(ValueError):
    """Raised when a ``.bibr`` archive is malformed, unsupported, or unreadable."""


class ArchiveIntegrityError(ArchiveError):
    """Raised when a ``.bibr`` archive fails a cryptographic digest or size check."""


@dataclass(frozen=True)
class ArchiveIndexEntry:
    """One paper entry in ``index.jsonl.zst``."""

    paper_id: str
    schema_version: str
    doi: str | None
    title: str | None
    source_sha256: str | None
    export_sha256: str
    content_sha256: str
    block: int
    line: int
    raw_json_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "schema_version": self.schema_version,
            "doi": self.doi,
            "title": self.title,
            "source_sha256": self.source_sha256,
            "export_sha256": self.export_sha256,
            "content_sha256": self.content_sha256,
            "block": self.block,
            "line": self.line,
            "raw_json_bytes": self.raw_json_bytes,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ArchiveIndexEntry:
        try:
            return cls(
                paper_id=str(data["paper_id"]),
                schema_version=str(data["schema_version"]),
                doi=data.get("doi"),
                title=data.get("title"),
                source_sha256=data.get("source_sha256"),
                export_sha256=str(data["export_sha256"]),
                content_sha256=str(data["content_sha256"]),
                block=int(data["block"]),
                line=int(data["line"]),
                raw_json_bytes=int(data.get("raw_json_bytes") or 0),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ArchiveError(f"Malformed archive index entry: {exc}") from exc


@dataclass(frozen=True)
class ArchiveReport:
    """Summary returned when writing a single ``.bibr`` archive file."""

    path: Path
    papers: int
    blocks: int
    figures: int
    raw_json_bytes: int
    archive_bytes: int
    profile: ArchiveProfile
    compression_level: int

    @property
    def compression_ratio(self) -> float:
        return (self.raw_json_bytes / self.archive_bytes) if self.archive_bytes > 0 else 0.0


@dataclass(frozen=True)
class ArchiveInspection:
    """Fast manifest + index summary of a ``.bibr`` archive (no paper blocks decompressed)."""

    path: Path
    format_version: int
    codec_version: int
    profile: str
    compression_level: int
    transforms: tuple[str, ...]
    writer_name: str
    writer_version: str
    papers: int
    blocks: int
    figures: int
    archive_bytes: int
    raw_json_bytes: int
    figure_bytes: int
    entries: tuple[ArchiveIndexEntry, ...]

    @property
    def compression_ratio(self) -> float:
        return (self.raw_json_bytes / self.archive_bytes) if self.archive_bytes > 0 else 0.0


# ---------------------------------------------------------------------------
# Codec v1 (exact frozen parity with bibr/export/archive_codec.py)
# ---------------------------------------------------------------------------


def canonical_json_bytes(value: object) -> bytes:
    """Frozen canonical UTF-8 JSON bytes (sorted keys, compact, finite numbers)."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _compact_json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _json_dumps_bytes(value: object) -> bytes:
    """Fast compact UTF-8 JSON serializer preserving arbitrary-precision integers."""
    try:
        return orjson.dumps(value)
    except TypeError:
        return _compact_json_bytes(value)


def compute_export_sha256(payload: Mapping[str, Any]) -> str:
    """SHA-256 of the exact canonical JSON export."""
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _normalize_for_content_hash(value: Any) -> Any:
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if v is None or v == []:
                continue
            out[k] = _normalize_for_content_hash(v)
        return out
    if isinstance(value, list):
        return [_normalize_for_content_hash(item) for item in value]
    return value


def compute_content_sha256(payload: Mapping[str, Any]) -> str:
    """Deterministic SHA-256 of the paper's extracted semantic content."""
    semantic: dict[str, Any] = {}
    for k, v in payload.items():
        if k in _CONTENT_HASH_EXCLUDED_ROOT_KEYS:
            continue
        if k == "figure" and isinstance(v, list):
            cleaned_figs = []
            for fig in v:
                if isinstance(fig, Mapping):
                    cleaned_figs.append({fk: fv for fk, fv in fig.items() if fk != "image"})
                else:
                    cleaned_figs.append(fig)
            semantic[k] = cleaned_figs
        else:
            semantic[k] = v
    normalized = _normalize_for_content_hash(semantic)
    return hashlib.sha256(CONTENT_HASH_DOMAIN + canonical_json_bytes(normalized)).hexdigest()


def _strip_inline_markup(formatted: str) -> str:
    stripped = _INLINE_TAG_RE.sub("", formatted)
    return _INLINE_ENTITY_RE.sub(lambda m: _INLINE_ENTITY_MAP[m.group(1)], stripped)


def _escape_html_cell(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _render_canonical_table_html(contents: list[list[str]], variant: int) -> str:
    if not contents:
        return "<table></table>"
    if variant == 0:
        head = "<tr>" + "".join(f"<th>{_escape_html_cell(c)}</th>" for c in contents[0]) + "</tr>"
        body = "".join(
            "<tr>" + "".join(f"<td>{_escape_html_cell(c)}</td>" for c in row) + "</tr>"
            for row in contents[1:]
        )
        return f"<table><thead>{head}</thead><tbody>{body}</tbody></table>"
    if variant == 1:
        head = "<tr>" + "".join(f"<th>{_escape_html_cell(c)}</th>" for c in contents[0]) + "</tr>"
        body = "".join(
            "<tr>" + "".join(f"<td>{_escape_html_cell(c)}</td>" for c in row) + "</tr>"
            for row in contents[1:]
        )
        return f"<table>{head}{body}</table>"
    if variant == 2:
        body = "".join(
            "<tr>" + "".join(f"<td>{_escape_html_cell(c)}</td>" for c in row) + "</tr>"
            for row in contents
        )
        return f"<table>{body}</table>"
    raise ValueError(f"Unsupported canonical table HTML variant: {variant!r}")


def _match_canonical_table_html(html_str: Any, contents: Any) -> int | None:
    if not isinstance(html_str, str) or not isinstance(contents, list) or not contents:
        return None
    if not all(isinstance(r, list) and all(isinstance(c, str) for c in r) for r in contents):
        return None
    for variant in (0, 1, 2):
        if _render_canonical_table_html(contents, variant) == html_str:
            return variant
    return None


def _exact_eq(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        if math.isnan(a) or math.isnan(b):
            return False
        if a == 0.0 and b == 0.0:
            return math.copysign(1.0, a) == math.copysign(1.0, b)
        return bool(a == b)
    if isinstance(a, list):
        return len(a) == len(b) and all(_exact_eq(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_exact_eq(a[k], b[k]) for k in a)
    return bool(a == b)


def _scalar_key(value: Any) -> tuple[Any, ...] | None:
    if value is None or isinstance(value, bool | int | str):
        return (type(value), value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value == 0.0:
            return (float, math.copysign(1.0, value), 0.0)
        return (float, value)
    return None


def _encode_value_list(vals: list[Any]) -> list[Any]:
    n = len(vals)
    if n == 0:
        return ["v", []]
    first = vals[0]
    if all(_exact_eq(v, first) for v in vals[1:]):
        return ["c", first]
    if (
        n >= 2
        and all(type(v) is int for v in vals)
        and all(vals[i] == first + i for i in range(1, n))
    ):
        return ["seq", first]
    if n >= 4:
        keys = [_scalar_key(v) for v in vals]
        if all(k is not None for k in keys):
            counts = Counter(keys)
            mode_key, mode_count = counts.most_common(1)[0]
            if mode_count >= n * 0.75:
                first_mode_idx = keys.index(mode_key)
                default_val = vals[first_mode_idx]
                indices = [i for i, k in enumerate(keys) if k != mode_key]
                overrides = [vals[i] for i in indices]
                sparse = ["sp", default_val, indices, overrides]
                if len(_compact_json_bytes(sparse)) < len(_compact_json_bytes(["v", vals])):
                    return sparse
    return ["v", vals]


def _validate_indices(
    indices: Any,
    n: int,
    label: str,
    *,
    require_unique: bool = True,
) -> list[int]:
    if not isinstance(indices, list):
        raise ValueError(f"Invalid {label}: expected a list of integer indices")
    if require_unique and len(indices) > n:
        raise ValueError(f"Invalid {label}: index count ({len(indices)}) exceeds row count ({n})")
    out: list[int] = []
    seen: set[int] = set()
    for idx in indices:
        if type(idx) is not int or idx < 0 or idx >= n:
            raise ValueError(f"Invalid {label}: index {idx!r} out of range 0..{n - 1}")
        if require_unique:
            if idx in seen:
                raise ValueError(f"Duplicate index {idx} in {label}")
            seen.add(idx)
        out.append(idx)
    return out


def _decode_value_list(spec: Any, n: int) -> list[Any]:
    if not isinstance(spec, list) or len(spec) < 2:
        raise ValueError("Malformed column encoding specification")
    tag = spec[0]
    if tag == "v":
        vals = spec[1]
        if not isinstance(vals, list) or len(vals) != n:
            raise ValueError(f"Column length mismatch: expected {n}, got {type(vals).__name__}")
        return list(vals)
    if tag == "c":
        val = spec[1]
        if isinstance(val, dict | list):
            return [copy.deepcopy(val) for _ in range(n)]
        return [val] * n
    if tag == "seq":
        start = spec[1]
        if type(start) is not int:
            raise ValueError(f"Invalid seq start: {start!r}")
        return list(range(start, start + n))
    if tag == "sp":
        if len(spec) < 4:
            raise ValueError("Malformed sparse column encoding")
        default_val, raw_indices, overrides = spec[1], spec[2], spec[3]
        indices = _validate_indices(raw_indices, n, "sparse column indices", require_unique=True)
        if not isinstance(overrides, list) or len(indices) != len(overrides):
            raise ValueError("Sparse column index/value length mismatch")
        if isinstance(default_val, dict | list):
            out = [copy.deepcopy(default_val) for _ in range(n)]
        else:
            out = [default_val] * n
        for idx, ov in zip(indices, overrides, strict=True):
            out[idx] = ov
        return out
    raise ValueError(f"Unknown column encoding tag: {tag!r}")


def _encode_column(rows: list[dict[str, Any]], key: str) -> list[Any]:
    present_idx = [i for i, row in enumerate(rows) if key in row]
    if len(present_idx) == len(rows):
        return _encode_value_list([row[key] for row in rows])
    present_vals = [rows[i][key] for i in present_idx]
    return ["opt", present_idx, _encode_value_list(present_vals)]


def _try_derive_column(
    rows: list[dict[str, Any]],
    table_name: str,
    col_name: str,
    text_by_id: Mapping[int, str],
) -> list[Any] | None:
    n = len(rows)
    if not all(col_name in r for r in rows):
        return None

    if table_name == "text" and col_name == "text" and all("formatted" in r for r in rows):
        matched: list[int] = []
        remaining: list[Any] = []
        for i, row in enumerate(rows):
            fmt = row["formatted"]
            txt = row["text"]
            if type(fmt) is str and type(txt) is str and _strip_inline_markup(fmt) == txt:
                matched.append(i)
            else:
                remaining.append(txt)
        if matched:
            idx_enc: Any = True if len(matched) == n else matched
            return ["dfmt", "formatted", idx_enc, remaining]
        return None

    if (
        table_name in ("figure", "table", "supplement")
        and col_name == "caption"
        and all("text_id" in r for r in rows)
    ):
        matched = []
        remaining = []
        for i, row in enumerate(rows):
            tid = row["text_id"]
            cap = row["caption"]
            if (
                type(tid) is int
                and tid in text_by_id
                and type(cap) is str
                and text_by_id[tid] == cap
            ):
                matched.append(i)
            else:
                remaining.append(cap)
        if matched:
            idx_enc = True if len(matched) == n else matched
            return ["dref", "text_id", idx_enc, remaining]
        return None

    if (
        (table_name == "xref" and col_name == "contents")
        or (table_name == "stat" and col_name == "verbatim")
        or (table_name == "url" and col_name == "link_text")
    ) and all("text_id" in r and "start" in r and "end" in r for r in rows):
        matched = []
        remaining = []
        for i, row in enumerate(rows):
            tid, start, end = row["text_id"], row["start"], row["end"]
            val = row[col_name]
            if (
                type(tid) is int
                and tid in text_by_id
                and type(start) is int
                and type(end) is int
                and 0 <= start <= end <= len(text_by_id[tid])
                and type(val) is str
                and text_by_id[tid][start:end] == val
            ):
                matched.append(i)
            else:
                remaining.append(val)
        if matched:
            idx_enc = True if len(matched) == n else matched
            return ["dslice", "text_id", "start", "end", idx_enc, remaining]
        return None

    if table_name == "table" and col_name == "html" and all("contents" in r for r in rows):
        matched = []
        variants: list[int] = []
        remaining = []
        for i, row in enumerate(rows):
            variant = _match_canonical_table_html(row["html"], row["contents"])
            if variant is not None:
                matched.append(i)
                variants.append(variant)
            else:
                remaining.append(row["html"])
        if matched:
            idx_enc = True if len(matched) == n else matched
            return ["dhtml", "contents", idx_enc, _encode_value_list(variants), remaining]
        return None

    return None


def _encode_table(
    rows: list[Any],
    table_name: str,
    text_by_id: Mapping[int, str],
) -> dict[str, Any] | None:
    if not rows or not all(isinstance(r, dict) for r in rows):
        return None

    keys: list[str] = []
    seen_keys: set[str] = set()
    for row in rows:
        for k in row:
            if k not in seen_keys:
                seen_keys.add(k)
                keys.append(k)

    encoded_cols: dict[str, list[Any]] = {}
    for k in keys:
        base_col = _encode_column(rows, k)
        derived = _try_derive_column(rows, table_name, k, text_by_id)
        if derived is not None and len(_compact_json_bytes(derived)) < len(
            _compact_json_bytes(base_col)
        ):
            encoded_cols[k] = derived
        else:
            encoded_cols[k] = base_col

    candidate = {_COL_MARKER: 1, "n": len(rows), "k": keys, "d": encoded_cols}
    if len(_compact_json_bytes(candidate)) < len(_compact_json_bytes(rows)):
        return candidate
    return None


def _decode_table(
    spec: Any,
    text_by_id: Mapping[int, str],
    *,
    cell_budget: list[int] | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(spec, Mapping):
        raise ValueError("Malformed columnar table specification")
    marker = spec.get(_COL_MARKER)
    if type(marker) is not int or marker != 1:
        raise ValueError(f"Invalid columnar marker: {marker!r}")
    n = spec.get("n")
    if type(n) is not int or n < 0 or n > _MAX_TABLE_ROWS:
        raise ValueError(f"Invalid columnar row count: {n!r}")
    raw_keys = spec.get("k")
    if not isinstance(raw_keys, list) or not all(isinstance(k, str) for k in raw_keys):
        raise ValueError("Invalid columnar key list")
    if len(set(raw_keys)) != len(raw_keys):
        raise ValueError("Duplicate column key in columnar table")
    keys: list[str] = raw_keys
    cols = spec.get("d")
    if not isinstance(cols, Mapping):
        raise ValueError("Invalid columnar data object")

    cells = n * max(1, len(keys))
    if cells > _MAX_TABLE_CELLS:
        raise ValueError(f"Columnar table exceeds decoded cell limit ({_MAX_TABLE_CELLS})")
    if cell_budget is not None:
        cell_budget[0] += cells
        if cell_budget[0] > cell_budget[1]:
            raise ValueError(f"Archive paper exceeds decoded cell budget ({cell_budget[1]})")

    if n == 0:
        return []
    if not keys:
        return [{} for _ in range(n)]

    decoded_cols: dict[str, list[Any]] = {}
    present_masks: dict[str, set[int]] = {}
    deferred: list[tuple[str, list[Any]]] = []

    for k in keys:
        if k not in cols:
            raise ValueError(f"Columnar table is missing column {k!r}")
        col_spec = cols[k]
        if not isinstance(col_spec, list) or not col_spec:
            raise ValueError(f"Malformed column spec for {k!r}")
        tag = col_spec[0]
        if tag in ("dfmt", "dref", "dslice", "dhtml"):
            deferred.append((k, col_spec))
        elif tag == "opt":
            if len(col_spec) < 3:
                raise ValueError(f"Malformed opt column {k!r}")
            p_idx = _validate_indices(col_spec[1], n, f"opt indices for {k}", require_unique=True)
            p_vals = _decode_value_list(col_spec[2], len(p_idx))
            col_arr: list[Any] = [None] * n
            for idx, val in zip(p_idx, p_vals, strict=True):
                col_arr[idx] = val
            decoded_cols[k] = col_arr
            present_masks[k] = set(p_idx)
        else:
            decoded_cols[k] = _decode_value_list(col_spec, n)

    for k, col_spec in deferred:
        tag = col_spec[0]
        if tag == "dfmt":
            if len(col_spec) < 4:
                raise ValueError(f"Malformed dfmt column {k!r}")
            src_col, idx_enc, remaining = col_spec[1], col_spec[2], col_spec[3]
            if not isinstance(src_col, str) or src_col not in decoded_cols:
                raise ValueError(f"Missing dfmt source column {src_col!r}")
            src_vals = decoded_cols[src_col]
            matched_set = (
                set(range(n))
                if idx_enc is True
                else set(_validate_indices(idx_enc, n, "dfmt indices", require_unique=True))
            )
            if not isinstance(remaining, list) or len(remaining) != n - len(matched_set):
                raise ValueError("dfmt remaining value count mismatch")
            rem_it = iter(remaining)
            out_col: list[Any] = []
            for i in range(n):
                if i in matched_set:
                    sv = src_vals[i]
                    if type(sv) is not str:
                        raise ValueError("dfmt source value must be a string")
                    out_col.append(_strip_inline_markup(sv))
                else:
                    out_col.append(next(rem_it))
            decoded_cols[k] = out_col
        elif tag == "dref":
            if len(col_spec) < 4:
                raise ValueError(f"Malformed dref column {k!r}")
            id_col, idx_enc, remaining = col_spec[1], col_spec[2], col_spec[3]
            if not isinstance(id_col, str) or id_col not in decoded_cols:
                raise ValueError(f"Missing dref id column {id_col!r}")
            id_vals = decoded_cols[id_col]
            matched_set = (
                set(range(n))
                if idx_enc is True
                else set(_validate_indices(idx_enc, n, "dref indices", require_unique=True))
            )
            if not isinstance(remaining, list) or len(remaining) != n - len(matched_set):
                raise ValueError("dref remaining value count mismatch")
            rem_it = iter(remaining)
            out_col = []
            for i in range(n):
                if i in matched_set:
                    tid = id_vals[i]
                    if type(tid) is not int or tid not in text_by_id:
                        raise ValueError(f"dref references missing text_id {tid!r}")
                    out_col.append(text_by_id[tid])
                else:
                    out_col.append(next(rem_it))
            decoded_cols[k] = out_col
        elif tag == "dslice":
            if len(col_spec) < 6:
                raise ValueError(f"Malformed dslice column {k!r}")
            id_col, start_col, end_col, idx_enc, remaining = (
                col_spec[1],
                col_spec[2],
                col_spec[3],
                col_spec[4],
                col_spec[5],
            )
            if not (
                isinstance(id_col, str)
                and isinstance(start_col, str)
                and isinstance(end_col, str)
                and id_col in decoded_cols
                and start_col in decoded_cols
                and end_col in decoded_cols
            ):
                raise ValueError("Missing dslice source column")
            id_vals = decoded_cols[id_col]
            starts = decoded_cols[start_col]
            ends = decoded_cols[end_col]
            matched_set = (
                set(range(n))
                if idx_enc is True
                else set(_validate_indices(idx_enc, n, "dslice indices", require_unique=True))
            )
            if not isinstance(remaining, list) or len(remaining) != n - len(matched_set):
                raise ValueError("dslice remaining value count mismatch")
            rem_it = iter(remaining)
            out_col = []
            for i in range(n):
                if i in matched_set:
                    tid = id_vals[i]
                    st, en = starts[i], ends[i]
                    if type(tid) is not int or tid not in text_by_id:
                        raise ValueError(f"dslice references missing text_id {tid!r}")
                    txt = text_by_id[tid]
                    if (
                        type(st) is not int
                        or type(en) is not int
                        or not (0 <= st <= en <= len(txt))
                    ):
                        raise ValueError(f"Invalid dslice bounds ({st!r}, {en!r})")
                    out_col.append(txt[st:en])
                else:
                    out_col.append(next(rem_it))
            decoded_cols[k] = out_col
        elif tag == "dhtml":
            if len(col_spec) < 5:
                raise ValueError(f"Malformed dhtml column {k!r}")
            contents_col, idx_enc, var_spec, remaining = (
                col_spec[1],
                col_spec[2],
                col_spec[3],
                col_spec[4],
            )
            if not isinstance(contents_col, str) or contents_col not in decoded_cols:
                raise ValueError(f"Missing dhtml contents column {contents_col!r}")
            contents_vals = decoded_cols[contents_col]
            matched_list = (
                list(range(n))
                if idx_enc is True
                else _validate_indices(idx_enc, n, "dhtml indices", require_unique=True)
            )
            variants = _decode_value_list(var_spec, len(matched_list))
            if not isinstance(remaining, list) or len(remaining) != n - len(matched_list):
                raise ValueError("dhtml remaining value count mismatch")
            var_by_idx: dict[int, int] = {}
            for idx, v in zip(matched_list, variants, strict=True):
                if type(v) is not int or v not in (0, 1, 2):
                    raise ValueError(f"Invalid dhtml variant: {v!r}")
                var_by_idx[idx] = v
            rem_it = iter(remaining)
            out_col = []
            for i in range(n):
                if i in var_by_idx:
                    out_col.append(_render_canonical_table_html(contents_vals[i], var_by_idx[i]))
                else:
                    out_col.append(next(rem_it))
            decoded_cols[k] = out_col
        else:
            raise ValueError(f"Unknown derived column tag: {tag!r}")

    rows: list[dict[str, Any]] = []
    for i in range(n):
        row: dict[str, Any] = {}
        for k in keys:
            mask = present_masks.get(k)
            if mask is not None and i not in mask:
                continue
            row[k] = decoded_cols[k][i]
        rows.append(row)
    return rows


def _build_unambiguous_text_map(text_rows: Any) -> dict[int, str]:
    if not isinstance(text_rows, list):
        return {}
    mapping: dict[int, str] = {}
    duplicates: set[int] = set()
    for row in text_rows:
        if not isinstance(row, Mapping):
            continue
        tid = row.get("text_id")
        txt = row.get("text")
        if type(tid) is int and type(txt) is str:
            if tid in mapping or tid in duplicates:
                mapping.pop(tid, None)
                duplicates.add(tid)
            else:
                mapping[tid] = txt
    return mapping


def _extract_reversible_figure_blobs(
    figures: Any,
    blobs: dict[str, bytes],
) -> tuple[list[Any], list[list[Any]]]:
    if not isinstance(figures, list):
        return figures, []
    updated: list[Any] = []
    refs: list[list[Any]] = []
    for idx, row in enumerate(figures):
        if not isinstance(row, dict):
            updated.append(row)
            continue
        uri = row.get("image")
        if type(uri) is str:
            match = _DATA_URI_RE.match(uri)
            if match:
                media_type, b64_part = match.group(1), match.group(2)
                try:
                    raw = base64.b64decode(b64_part, validate=True)
                except (binascii.Error, ValueError):
                    raw = None
                if raw is not None:
                    reencoded = base64.b64encode(raw).decode("ascii")
                    if f"data:{media_type};base64,{reencoded}" == uri:
                        digest = hashlib.sha256(raw).hexdigest()
                        ext = _MEDIA_TYPE_EXT.get(media_type.lower(), ".bin")
                        blob_name = f"figures/{digest}{ext}"
                        blobs.setdefault(blob_name, raw)
                        refs.append([idx, blob_name, media_type])
                        cloned = dict(row)
                        cloned["image"] = None
                        updated.append(cloned)
                        continue
        updated.append(row)
    return updated, refs


def _get_nested(root: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = root
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _set_nested(root: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    node: Any = root
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value


def project_paper(
    payload: Mapping[str, Any],
    *,
    profile: ArchiveProfile = "full",
    drop_table_html: bool = False,
) -> dict[str, Any]:
    """Project a paper export dict to ``full`` (lossless) or ``core`` profile."""
    if profile not in ("full", "core"):
        raise ValueError(f"Unsupported archive profile {profile!r}; choose 'full' or 'core'")
    if profile == "full" and not drop_table_html:
        return dict(payload)

    projected = copy.deepcopy(dict(payload))
    if profile == "core":
        extraction = projected.get("extraction")
        if isinstance(extraction, dict):
            projected["extraction"] = {
                k: extraction[k] for k in CORE_EXTRACTION_KEYS if k in extraction
            }
    if drop_table_html and isinstance(projected.get("table"), list):
        for row in projected["table"]:
            if isinstance(row, dict) and "html" in row:
                row["html"] = None
    return projected


def encode_paper(
    payload: Mapping[str, Any],
    blobs: dict[str, bytes] | None = None,
    *,
    verify_roundtrip: bool = True,
) -> dict[str, Any]:
    """Encode one bibr export dict into its reversible Codec v1 representation."""
    if any(
        k in payload
        for k in (_VER_KEY, _RAW_KEY, _BLOBS_KEY, _META_DERIV_KEY, _TABLES_KEY, _EXT_TABLES_KEY)
    ):
        return {_VER_KEY: CODEC_VERSION, _RAW_KEY: dict(payload)}

    staged_blobs: dict[str, bytes] = {}
    doc = copy.deepcopy(dict(payload))

    blob_refs: list[list[Any]] = []
    if blobs is not None and isinstance(doc.get("figure"), list):
        doc["figure"], blob_refs = _extract_reversible_figure_blobs(doc["figure"], staged_blobs)

    text_by_id = _build_unambiguous_text_map(doc.get("text"))

    meta_derivs: list[str] = []
    metadata = doc.get("metadata")
    if isinstance(metadata, dict):
        for plain_key, fmt_key in (
            ("title", "title_formatted"),
            ("abstract", "abstract_formatted"),
        ):
            plain_val = metadata.get(plain_key)
            fmt_val = metadata.get(fmt_key)
            if (
                plain_key in metadata
                and type(plain_val) is str
                and type(fmt_val) is str
                and _strip_inline_markup(fmt_val) == plain_val
            ):
                del metadata[plain_key]
                meta_derivs.append(f"{plain_key}:fmt")

        if "abstract" in metadata and type(metadata["abstract"]) is str:
            text_rows = doc.get("text")
            if isinstance(text_rows, list):
                abs_parts = [
                    r["text"]
                    for r in text_rows
                    if isinstance(r, Mapping)
                    and r.get("kind") == "abstract"
                    and type(r.get("text")) is str
                ]
                if abs_parts and " ".join(abs_parts) == metadata["abstract"]:
                    del metadata["abstract"]
                    meta_derivs.append("abstract:join")

    encoded_root_tables: list[str] = []
    for tname in _ROOT_TABLE_KEYS:
        rows = doc.get(tname)
        if isinstance(rows, list):
            col_enc = _encode_table(rows, tname, text_by_id)
            if col_enc is not None:
                doc[tname] = col_enc
                encoded_root_tables.append(tname)

    encoded_ext_tables: list[list[str]] = []
    extraction = doc.get("extraction")
    if isinstance(extraction, dict):
        for path in _EXTRACTION_TABLE_PATHS:
            rows = _get_nested(extraction, path)
            if isinstance(rows, list):
                col_enc = _encode_table(rows, ".".join(path), text_by_id)
                if col_enc is not None:
                    _set_nested(extraction, path, col_enc)
                    encoded_ext_tables.append(list(path))

    record: dict[str, Any] = {_VER_KEY: CODEC_VERSION, "p": doc}
    if encoded_root_tables:
        record[_TABLES_KEY] = encoded_root_tables
    if encoded_ext_tables:
        record[_EXT_TABLES_KEY] = encoded_ext_tables
    if meta_derivs:
        record[_META_DERIV_KEY] = meta_derivs
    if blob_refs:
        record[_BLOBS_KEY] = blob_refs

    if verify_roundtrip:
        try:
            decoded = decode_paper(record, blobs=staged_blobs)
            if canonical_json_bytes(decoded) != canonical_json_bytes(payload):
                return {_VER_KEY: CODEC_VERSION, _RAW_KEY: dict(payload)}
        except Exception:
            return {_VER_KEY: CODEC_VERSION, _RAW_KEY: dict(payload)}

    if blobs is not None and staged_blobs:
        blobs.update(staged_blobs)
    return record


def decode_paper(
    record: Mapping[str, Any],
    blobs: Mapping[str, bytes] | None = None,
    *,
    restore_images: bool = True,
    max_cells: int = _MAX_TABLE_CELLS,
) -> dict[str, Any]:
    """Decode one Codec v1 archive record back into the exact bibr export dict."""
    version = record.get(_VER_KEY)
    if type(version) is not int or version != CODEC_VERSION:
        raise ArchiveError(f"Unsupported archive codec version: {version!r}")

    if _RAW_KEY in record:
        raw = record[_RAW_KEY]
        if not isinstance(raw, dict):
            raise ArchiveError("Archive raw payload must be a JSON object")
        return copy.deepcopy(raw)

    raw_doc = record.get("p")
    if not isinstance(raw_doc, dict):
        raise ArchiveError("Archive payload 'p' must be a JSON object")
    doc = copy.deepcopy(raw_doc)

    encoded_root_tables: list[str] = list(record.get(_TABLES_KEY) or ())
    if not all(isinstance(t, str) and t for t in encoded_root_tables):
        raise ArchiveError("Invalid $t table list")
    encoded_ext_tables: list[list[str]] = list(record.get(_EXT_TABLES_KEY) or ())
    meta_derivs: list[str] = list(record.get(_META_DERIV_KEY) or ())
    blob_refs: list[Any] = list(record.get(_BLOBS_KEY) or ())

    cell_budget = [0, max_cells]

    if "text" in encoded_root_tables:
        doc["text"] = _decode_table(doc.get("text"), {}, cell_budget=cell_budget)
    text_by_id = _build_unambiguous_text_map(doc.get("text"))

    for tname in encoded_root_tables:
        if tname == "text":
            continue
        doc[tname] = _decode_table(doc.get(tname), text_by_id, cell_budget=cell_budget)

    extraction = doc.get("extraction")
    if isinstance(extraction, dict):
        for path_list in encoded_ext_tables:
            if (
                not isinstance(path_list, list)
                or not path_list
                or not all(isinstance(p, str) and p for p in path_list)
            ):
                raise ArchiveError("Malformed $et path entry")
            path = tuple(path_list)
            spec = _get_nested(extraction, path)
            _set_nested(extraction, path, _decode_table(spec, text_by_id, cell_budget=cell_budget))

    metadata = doc.get("metadata")
    if isinstance(metadata, dict):
        for rule in meta_derivs:
            if rule == "title:fmt":
                tf = metadata.get("title_formatted")
                if type(tf) is not str:
                    raise ArchiveError("title:fmt requires string title_formatted")
                metadata["title"] = _strip_inline_markup(tf)
            elif rule == "abstract:fmt":
                af = metadata.get("abstract_formatted")
                if type(af) is not str:
                    raise ArchiveError("abstract:fmt requires string abstract_formatted")
                metadata["abstract"] = _strip_inline_markup(af)
            elif rule == "abstract:join":
                text_rows = doc.get("text") or []
                metadata["abstract"] = " ".join(
                    r["text"]
                    for r in text_rows
                    if isinstance(r, Mapping)
                    and r.get("kind") == "abstract"
                    and type(r.get("text")) is str
                )
            else:
                raise ArchiveError(f"Unknown metadata derivation rule: {rule!r}")

    if blob_refs and restore_images:
        if blobs is None:
            raise ArchiveError(
                "Archive record references figure blobs, but no blob store was given"
            )
        figures = doc.get("figure")
        if not isinstance(figures, list):
            raise ArchiveError("Archive record references figure blobs, but 'figure' is not a list")
        seen_fig_rows: set[int] = set()
        restored_bytes = 0
        for ref in blob_refs:
            if not isinstance(ref, list) or len(ref) != 3:
                raise ArchiveError("Malformed $b blob reference")
            row_idx, blob_name, media_type = ref
            if type(row_idx) is not int or not (0 <= row_idx < len(figures)):
                raise ArchiveError(f"Invalid $b figure row index: {row_idx!r}")
            if row_idx in seen_fig_rows:
                raise ArchiveError(f"Duplicate $b figure row index: {row_idx}")
            seen_fig_rows.add(row_idx)
            if not isinstance(blob_name, str) or not isinstance(media_type, str):
                raise ArchiveError("Malformed $b blob reference types")
            if not isinstance(figures[row_idx], dict):
                raise ArchiveError(f"Figure row {row_idx} is not a JSON object")
            if blob_name not in blobs:
                raise ArchiveIntegrityError(f"Missing figure blob in archive: {blob_name!r}")
            raw_bytes = blobs[blob_name]
            est_b64 = ((len(raw_bytes) + 2) // 3) * 4 + len(media_type) + 16
            restored_bytes += est_b64
            if restored_bytes > _MAX_RESTORED_FIGURE_BYTES:
                raise ArchiveError(
                    f"Restored figure data URIs exceed limit ({_MAX_RESTORED_FIGURE_BYTES} bytes)"
                )
            b64 = base64.b64encode(raw_bytes).decode("ascii")
            figures[row_idx]["image"] = f"data:{media_type};base64,{b64}"

    return doc


# ---------------------------------------------------------------------------
# Container v1 helpers (ZIP_STORED + bounded Zstd decompression)
# ---------------------------------------------------------------------------


def _make_zipinfo(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=name, date_time=_FIXED_ZIP_DATE)
    info.compress_type = zipfile.ZIP_STORED
    info.create_system = 3
    info.external_attr = 0o644 << 16
    return info


def _validate_member_name(name: str) -> None:
    if (
        not name
        or name.startswith("/")
        or ".." in name.split("/")
        or "\\" in name
        or not _SAFE_MEMBER_RE.fullmatch(name)
    ):
        raise ArchiveError(f"Unsafe archive member name: {name!r}")


def _read_stored_member(zf: zipfile.ZipFile, name: str, *, max_bytes: int) -> bytes:
    _validate_member_name(name)
    try:
        info = zf.getinfo(name)
    except KeyError:
        raise ArchiveError(f"Archive is missing required member {name!r}") from None
    if info.compress_type != zipfile.ZIP_STORED:
        raise ArchiveError(
            f"Archive member {name!r} uses unsupported ZIP compression method {info.compress_type}"
        )
    if info.file_size > max_bytes:
        raise ArchiveError(f"Archive member {name!r} exceeds size cap ({max_bytes} bytes)")
    with zf.open(info, "r") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ArchiveError(f"Archive member {name!r} exceeded {max_bytes} bytes while reading")
    return data


def _read_stream_capped(stream: Any, limit: int, label: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(_DECOMPRESS_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise ArchiveIntegrityError(
                f"Archive {label} exceeded decompressed size limit ({limit} bytes)"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _zstd_decompress_capped(
    data: bytes,
    *,
    max_bytes: int,
    expected_raw_bytes: int | None = None,
    expected_raw_sha256: str | None = None,
    label: str = "frame",
) -> bytes:
    if expected_raw_bytes is not None and (
        type(expected_raw_bytes) is not int
        or expected_raw_bytes < 0
        or expected_raw_bytes > max_bytes
    ):
        raise ArchiveIntegrityError(
            f"Archive {label} declares invalid raw_bytes: {expected_raw_bytes!r}"
        )
    limit = max_bytes if expected_raw_bytes is None else min(max_bytes, expected_raw_bytes)
    raw: bytes | None = None

    try:
        from compression import zstd  # type: ignore[import-not-found]
    except ImportError:
        zstd = None

    if zstd is not None:
        try:
            with zstd.open(io.BytesIO(data), "rb") as stream:
                raw = _read_stream_capped(stream, limit, label)
        except ArchiveIntegrityError:
            raise
        except Exception as exc:
            raise ArchiveIntegrityError(f"Failed to decompress archive {label}: {exc}") from exc
    else:
        try:
            import zstandard  # type: ignore[import-not-found]
        except ImportError:
            zstandard = None
        if zstandard is not None:
            try:
                dctx = zstandard.ZstdDecompressor()
                with dctx.stream_reader(io.BytesIO(data)) as stream:
                    raw = _read_stream_capped(stream, limit, label)
            except ArchiveIntegrityError:
                raise
            except Exception as exc:
                raise ArchiveIntegrityError(f"Failed to decompress archive {label}: {exc}") from exc
        else:
            try:
                import pyarrow as pa  # type: ignore[import-not-found, import-untyped]
            except ImportError as exc:
                raise ImportError(
                    "Reading .bibr archives requires Python 3.14+, pyarrow, or `pip install zstandard`."
                ) from exc
            try:
                with pa.CompressedInputStream(pa.BufferReader(data), "zstd") as stream:
                    raw = _read_stream_capped(stream, limit, label)
            except ArchiveIntegrityError:
                raise
            except Exception as exc:
                raise ArchiveIntegrityError(f"Failed to decompress archive {label}: {exc}") from exc

    assert raw is not None
    if expected_raw_bytes is not None and len(raw) != expected_raw_bytes:
        raise ArchiveIntegrityError(
            f"Archive {label} size mismatch: expected {expected_raw_bytes} B, got {len(raw)} B"
        )
    if expected_raw_sha256 is not None:
        actual = hashlib.sha256(raw).hexdigest()
        if actual != expected_raw_sha256:
            raise ArchiveIntegrityError(
                f"Archive {label} SHA-256 mismatch: expected {expected_raw_sha256}, got {actual}"
            )
    return raw


def is_bibr_archive(source: str | PathLike[str] | bytes | bytearray | memoryview) -> bool:
    """Return True if *source* (path or raw bytes) is a valid ``.bibr`` archive container."""
    try:
        if isinstance(source, bytes | bytearray | memoryview):
            raw = bytes(source)
            if len(raw) < 30 or raw[:4] != _ZIP_LOCAL_MAGIC:
                return False
            stream: Any = io.BytesIO(raw)
        else:
            path = Path(source)
            if not path.is_file():
                return False
            with path.open("rb") as fh:
                if fh.read(4) != _ZIP_LOCAL_MAGIC:
                    return False
            stream = path
        with zipfile.ZipFile(stream, "r") as zf:
            infos = zf.infolist()
            if not infos or infos[0].filename != "mimetype":
                return False
            if infos[0].compress_type != zipfile.ZIP_STORED or infos[0].file_size > 256:
                return False
            mime = zf.read(infos[0]).decode("ascii", errors="strict").strip()
            return mime == ARCHIVE_MIMETYPE
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError):
        return False


def archive_files(directory: str | PathLike[str]) -> list[Path]:
    """Order numbered ``part-NNNNN.bibr`` shards numerically, then any other ``*.bibr`` files."""
    target = Path(directory)

    def order(path: Path) -> tuple[str, int, str]:
        match = _SHARD_RE.fullmatch(path.name)
        return ("part-", int(match[1]), path.name) if match else (path.name, 0, path.name)

    return sorted(
        (
            p
            for p in target.iterdir()
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() == ARCHIVE_EXTENSION
        ),
        key=order,
    )


def _has_plain_paper_files(target: Path) -> bool:
    for entry in target.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        low = entry.name.lower()
        if low in _BATCH_META_FILES:
            continue
        if low.endswith((".json", ".xml", ".docx")):
            return True
        if low.endswith(ARCHIVE_EXTENSION) and not _SHARD_RE.fullmatch(entry.name):
            return True
    return False


def _part_archive_files(directory: Path) -> list[Path]:
    return [p for p in archive_files(directory) if _SHARD_RE.fullmatch(p.name)]


def is_bibr_shard_dir(path: str | PathLike[str]) -> bool:
    """Whether *path* is a ``.bibr`` shard directory or ``bibr batch --format bibr`` output dir."""
    target = Path(path)
    if not target.is_dir() or _has_plain_paper_files(target):
        return False
    shards_sub = target / "shards"
    if shards_sub.is_dir() and archive_files(shards_sub):
        return True
    return bool(_part_archive_files(target))


def _resolve_archive_paths(path_or_dir: str | PathLike[str]) -> list[Path]:
    target = Path(path_or_dir)
    if target.is_dir():
        shards_sub = target / "shards"
        direct = archive_files(target)
        if shards_sub.is_dir() and archive_files(shards_sub) and not direct:
            return archive_files(shards_sub)
        return direct
    return [target]


# ---------------------------------------------------------------------------
# Readers & inspection
# ---------------------------------------------------------------------------


def _open_archive_manifest_and_index(
    zf: zipfile.ZipFile, *, verify: bool = True
) -> tuple[dict[str, Any], list[ArchiveIndexEntry]]:
    infos = zf.infolist()
    if not infos or infos[0].filename != "mimetype":
        raise ArchiveError("Not a valid .bibr archive (missing leading 'mimetype' member)")
    seen_names: set[str] = set()
    for info in infos:
        _validate_member_name(info.filename)
        if info.filename in seen_names:
            raise ArchiveError(f"Duplicate ZIP member in archive: {info.filename!r}")
        seen_names.add(info.filename)
    mime = (
        _read_stored_member(zf, "mimetype", max_bytes=256).decode("ascii", errors="strict").strip()
    )
    if mime != ARCHIVE_MIMETYPE:
        raise ArchiveError(f"Not a valid .bibr archive (unexpected mimetype {mime!r})")

    manifest_raw = _read_stored_member(zf, "manifest.json", max_bytes=_MAX_MANIFEST_BYTES)
    try:
        manifest = orjson.loads(manifest_raw)
    except ValueError as exc:
        raise ArchiveError(f"Malformed manifest.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ArchiveError("manifest.json must be a JSON object")
    if manifest.get("format") != "bibr-archive":
        raise ArchiveError(f"Unsupported archive format: {manifest.get('format')!r}")
    fmt_ver = manifest.get("format_version")
    if type(fmt_ver) is not int or fmt_ver != ARCHIVE_FORMAT_VERSION:
        raise ArchiveError(f"Unsupported archive format_version: {fmt_ver!r}")
    cdc_ver = manifest.get("codec_version")
    if type(cdc_ver) is not int or cdc_ver != CODEC_VERSION:
        raise ArchiveError(f"Unsupported archive codec_version: {cdc_ver!r}")

    idx_meta = manifest.get("index")
    if not isinstance(idx_meta, dict):
        raise ArchiveError("manifest.json is missing 'index' descriptor")
    idx_name = str(idx_meta.get("name", "index.jsonl.zst"))
    idx_zstd = _read_stored_member(zf, idx_name, max_bytes=_MAX_INDEX_RAW_BYTES)
    if verify:
        expected_z = _require_sha256_hex(idx_meta.get("zstd_sha256"), "index zstd")
        actual_z = hashlib.sha256(idx_zstd).hexdigest()
        if actual_z != expected_z:
            raise ArchiveIntegrityError("Archive index Zstd SHA-256 mismatch")

    expected_idx_raw_sha = (
        _require_sha256_hex(idx_meta.get("raw_sha256"), "index") if verify else None
    )
    idx_raw = _zstd_decompress_capped(
        idx_zstd,
        max_bytes=_MAX_INDEX_RAW_BYTES,
        expected_raw_bytes=idx_meta.get("raw_bytes"),
        expected_raw_sha256=expected_idx_raw_sha,
        label="index",
    )
    entries: list[ArchiveIndexEntry] = []
    for line in idx_raw.splitlines():
        if not line.strip():
            continue
        entry = ArchiveIndexEntry.from_dict(orjson.loads(line))
        if verify:
            _require_sha256_hex(entry.export_sha256, f"paper {entry.paper_id!r} export")
        entries.append(entry)
    declared_papers = manifest.get("papers")
    if declared_papers is not None and (
        type(declared_papers) is not int or declared_papers != len(entries)
    ):
        raise ArchiveIntegrityError(
            f"Manifest paper count mismatch: declared {declared_papers!r}, index has {len(entries)}"
        )
    return manifest, entries


def _read_block_lines(
    zf: zipfile.ZipFile,
    block_meta: Mapping[str, Any],
    *,
    verify: bool = True,
) -> list[bytes]:
    name = str(block_meta["name"])
    comp = _read_stored_member(zf, name, max_bytes=_MAX_BLOCK_RAW_BYTES)
    if verify:
        expected_z = _require_sha256_hex(block_meta.get("zstd_sha256"), f"block {name!r} zstd")
        actual_z = hashlib.sha256(comp).hexdigest()
        if actual_z != expected_z:
            raise ArchiveIntegrityError(f"Archive block {name!r} Zstd SHA-256 mismatch")
    expected_raw_sha = (
        _require_sha256_hex(block_meta.get("raw_sha256"), f"block {name!r}") if verify else None
    )
    raw = _zstd_decompress_capped(
        comp,
        max_bytes=_MAX_BLOCK_RAW_BYTES,
        expected_raw_bytes=block_meta.get("raw_bytes"),
        expected_raw_sha256=expected_raw_sha,
        label=name,
    )
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    expected_papers = block_meta.get("papers")
    if expected_papers is not None and len(lines) != expected_papers:
        raise ArchiveIntegrityError(
            f"Archive block {name!r} line count mismatch: expected {expected_papers}, got {len(lines)}"
        )
    return lines


def _load_referenced_blobs(
    zf: zipfile.ZipFile,
    record: Mapping[str, Any],
    figures_meta: Mapping[str, Any],
    cache: dict[str, bytes],
    *,
    verify: bool = True,
) -> dict[str, bytes]:
    blob_refs = record.get(_BLOBS_KEY)
    if not blob_refs:
        return {}
    if not isinstance(blob_refs, list):
        raise ArchiveError("Malformed $b blob reference list")
    needed: dict[str, bytes] = {}
    for ref in blob_refs:
        if not isinstance(ref, list) or len(ref) != 3 or not isinstance(ref[1], str):
            raise ArchiveError("Malformed $b blob reference")
        blob_name = ref[1]
        if blob_name in cache:
            needed[blob_name] = cache[blob_name]
            continue
        raw = _read_stored_member(zf, blob_name, max_bytes=_MAX_FIGURE_BYTES)
        if verify:
            expected_meta = figures_meta.get(blob_name)
            if not isinstance(expected_meta, Mapping):
                raise ArchiveIntegrityError(f"Figure blob {blob_name!r} missing from manifest.json")
            expected_sha = _require_sha256_hex(expected_meta.get("sha256"), f"figure {blob_name!r}")
            if hashlib.sha256(raw).hexdigest() != expected_sha:
                raise ArchiveIntegrityError(f"Figure blob {blob_name!r} SHA-256 mismatch")
        cache[blob_name] = raw
        needed[blob_name] = raw
    return needed


def _decode_and_verify(
    zf: zipfile.ZipFile,
    line: bytes,
    entry: ArchiveIndexEntry,
    figures_meta: Mapping[str, Any],
    blob_cache: dict[str, bytes],
    *,
    verify: bool = True,
    include_images: bool = True,
) -> dict[str, Any]:
    record = json.loads(line)
    if not isinstance(record, dict):
        raise ArchiveError(f"Malformed encoded paper record for {entry.paper_id!r}")
    need_blobs = verify or include_images
    blobs = (
        _load_referenced_blobs(zf, record, figures_meta, blob_cache, verify=verify)
        if need_blobs
        else {}
    )
    entry_max_cells = _MAX_TABLE_CELLS
    if entry.raw_json_bytes > 0:
        entry_max_cells = min(_MAX_TABLE_CELLS, max(10_000, entry.raw_json_bytes * 2))
    try:
        decoded = decode_paper(
            record,
            blobs=blobs,
            restore_images=need_blobs,
            max_cells=entry_max_cells,
        )
    except ArchiveError:
        raise
    except (ValueError, KeyError, TypeError) as exc:
        raise ArchiveError(f"Failed to decode paper {entry.paper_id!r}: {exc}") from exc
    if str(decoded.get("paper_id")) != entry.paper_id:
        raise ArchiveIntegrityError(
            f"Decoded paper_id {decoded.get('paper_id')!r} does not match index entry {entry.paper_id!r}"
        )
    if verify:
        actual_sha = compute_export_sha256(decoded)
        if actual_sha != entry.export_sha256:
            raise ArchiveIntegrityError(
                f"Export SHA-256 mismatch for paper {entry.paper_id!r}: "
                f"expected {entry.export_sha256}, got {actual_sha}"
            )
    if not include_images and need_blobs and record.get(_BLOBS_KEY):
        figs = decoded.get("figure")
        if isinstance(figs, list):
            for fig in figs:
                if isinstance(fig, dict) and "image" in fig:
                    fig["image"] = None
    return decoded


def _build_inspection(
    path: Path,
    archive_bytes: int,
    manifest: Mapping[str, Any],
    entries: list[ArchiveIndexEntry],
) -> ArchiveInspection:
    figures_meta = manifest.get("figures") or {}
    figure_bytes = sum(
        int(v.get("bytes") or 0) for v in figures_meta.values() if isinstance(v, Mapping)
    )
    raw_writer = manifest.get("writer")
    writer: Mapping[str, Any] = raw_writer if isinstance(raw_writer, Mapping) else {}
    return ArchiveInspection(
        path=path,
        format_version=int(manifest["format_version"]),
        codec_version=int(manifest["codec_version"]),
        profile=str(manifest.get("profile") or "full"),
        compression_level=int(
            manifest.get("compression_level") or DEFAULT_ARCHIVE_COMPRESSION_LEVEL
        ),
        transforms=tuple(str(t) for t in (manifest.get("transforms") or ())),
        writer_name=str(writer.get("name") or "?"),
        writer_version=str(writer.get("version") or "?"),
        papers=len(entries),
        blocks=len(manifest.get("blocks") or ()),
        figures=len(figures_meta),
        archive_bytes=archive_bytes,
        raw_json_bytes=int(manifest.get("raw_json_bytes") or 0),
        figure_bytes=figure_bytes,
        entries=tuple(entries),
    )


def inspect_bibr_archive(path: str | PathLike[str]) -> ArchiveInspection:
    """Inspect a ``.bibr`` archive's manifest and index without decompressing paper blocks."""
    target = Path(path)
    archive_bytes = target.stat().st_size
    try:
        with zipfile.ZipFile(target, "r") as zf:
            manifest, entries = _open_archive_manifest_and_index(zf, verify=True)
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"{target} is not a valid .bibr archive: {exc}") from exc
    return _build_inspection(target, archive_bytes, manifest, entries)


def inspect_bibr_archive_bytes(
    data: bytes | bytearray | memoryview,
    *,
    name: str = "<bytes>",
) -> ArchiveInspection:
    """Inspect in-memory ``.bibr`` archive bytes without decompressing paper blocks."""
    raw = bytes(data)
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            manifest, entries = _open_archive_manifest_and_index(zf, verify=True)
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"Invalid .bibr archive bytes: {exc}") from exc
    return _build_inspection(Path(name), len(raw), manifest, entries)


def list_bibr_archive_paper_ids(path_or_dir: str | PathLike[str]) -> list[str]:
    """Return distinct ``paper_id`` values in corpus order without decompressing paper blocks."""
    seen: dict[str, None] = {}
    for fp in _resolve_archive_paths(path_or_dir):
        info = inspect_bibr_archive(fp)
        for entry in info.entries:
            if entry.paper_id:
                seen[entry.paper_id] = None
    return list(seen)


def _iter_single_zip_payloads(
    zf: zipfile.ZipFile,
    *,
    wanted_set: set[str] | None = None,
    verify: bool = True,
    include_images: bool = True,
) -> Iterator[dict[str, Any]]:
    manifest, entries = _open_archive_manifest_and_index(zf, verify=verify)
    blocks_meta = manifest.get("blocks") or []
    figures_meta = manifest.get("figures") or {}

    by_block: dict[int, list[ArchiveIndexEntry]] = {}
    for entry in entries:
        if wanted_set is None or entry.paper_id in wanted_set:
            by_block.setdefault(entry.block, []).append(entry)

    for block_idx, block_entries in sorted(by_block.items()):
        if block_idx < 0 or block_idx >= len(blocks_meta):
            raise ArchiveError(f"Index references missing block {block_idx}")
        lines = _read_block_lines(zf, blocks_meta[block_idx], verify=verify)
        blob_cache: dict[str, bytes] = {}
        for entry in block_entries:
            if entry.line < 0 or entry.line >= len(lines):
                raise ArchiveError(
                    f"Index references missing line {entry.line} in block {block_idx}"
                )
            yield _decode_and_verify(
                zf,
                lines[entry.line],
                entry,
                figures_meta,
                blob_cache,
                verify=verify,
                include_images=include_images,
            )


def iter_bibr_archive_payloads(
    path_or_dir: str | PathLike[str],
    *,
    paper_ids: Sequence[str] | None = None,
    verify: bool = True,
    include_images: bool = True,
    deduplicate: bool = True,
) -> Iterator[dict[str, Any]]:
    """Yield decoded bibr export dicts from a ``.bibr`` archive file or shard directory.

    When *paper_ids* is provided, only the Zstd blocks holding those papers are
    decompressed. When *deduplicate* is True across multi-shard directories,
    later shards win while preserving first-seen (or requested) order.
    """
    paths = _resolve_archive_paths(path_or_dir)
    if not paths:
        return
    wanted_list = [str(pid) for pid in paper_ids] if paper_ids is not None else None
    wanted_set = set(wanted_list) if wanted_list is not None else None

    if len(paths) == 1 and wanted_list is None and not deduplicate:
        try:
            with zipfile.ZipFile(paths[0], "r") as zf:
                yield from _iter_single_zip_payloads(
                    zf, verify=verify, include_images=include_images
                )
        except zipfile.BadZipFile as exc:
            raise ArchiveError(f"{paths[0]} is not a valid .bibr archive: {exc}") from exc
        return

    if not deduplicate:
        collected: list[dict[str, Any]] = []
        for fp in paths:
            try:
                with zipfile.ZipFile(fp, "r") as zf:
                    collected.extend(
                        _iter_single_zip_payloads(
                            zf,
                            wanted_set=wanted_set,
                            verify=verify,
                            include_images=include_images,
                        )
                    )
            except zipfile.BadZipFile as exc:
                raise ArchiveError(f"{fp} is not a valid .bibr archive: {exc}") from exc
        if wanted_list is not None:
            order_map = {pid: i for i, pid in enumerate(wanted_list)}
            collected.sort(
                key=lambda p: order_map.get(str(p.get("paper_id") or ""), len(order_map))
            )
        yield from collected
        return

    # Single archive with no duplicate paper_ids can stream directly unless reordering by paper_ids.
    if len(paths) == 1 and wanted_list is None:
        seen_single: set[str] = set()
        buffered: list[dict[str, Any]] = []
        has_dup = False
        try:
            with zipfile.ZipFile(paths[0], "r") as zf:
                _, idx_entries = _open_archive_manifest_and_index(zf, verify=False)
                for e in idx_entries:
                    if e.paper_id in seen_single:
                        has_dup = True
                        break
                    seen_single.add(e.paper_id)
                if not has_dup:
                    yield from _iter_single_zip_payloads(
                        zf, verify=verify, include_images=include_images
                    )
                    return
                buffered.extend(
                    _iter_single_zip_payloads(zf, verify=verify, include_images=include_images)
                )
        except zipfile.BadZipFile as exc:
            raise ArchiveError(f"{paths[0]} is not a valid .bibr archive: {exc}") from exc
        by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for p in buffered:
            pid = str(p.get("paper_id") or "")
            if pid not in by_id:
                order.append(pid)
            by_id[pid] = p
        for pid in order:
            yield by_id[pid]
        return

    # Multi-shard or requested paper_ids: deduplicate (latest shard wins) in first-seen/requested order.
    by_id = {}
    order = []
    for fp in paths:
        try:
            with zipfile.ZipFile(fp, "r") as zf:
                for p in _iter_single_zip_payloads(
                    zf,
                    wanted_set=wanted_set,
                    verify=verify,
                    include_images=include_images,
                ):
                    pid = str(p.get("paper_id") or "")
                    if pid not in by_id:
                        order.append(pid)
                    by_id[pid] = p
        except zipfile.BadZipFile as exc:
            raise ArchiveError(f"{fp} is not a valid .bibr archive: {exc}") from exc
    if wanted_list is not None:
        for pid in wanted_list:
            if pid in by_id:
                yield by_id[pid]
        return
    for pid in order:
        yield by_id[pid]


def iter_bibr_archive(
    path_or_dir: str | PathLike[str],
    *,
    paper_ids: Sequence[str] | None = None,
    include_images: bool = False,
    verify: bool = True,
    deduplicate: bool = True,
) -> Iterator[Paper]:
    """Stream :class:`~metacheck.papers.Paper` objects from a ``.bibr`` archive or shard directory."""
    for payload in iter_bibr_archive_payloads(
        path_or_dir,
        paper_ids=paper_ids,
        verify=verify,
        include_images=include_images,
        deduplicate=deduplicate,
    ):
        yield from_bibr(payload, include_images=include_images)


def read_bibr_archive(
    path_or_dir: str | PathLike[str],
    *,
    paper_ids: Sequence[str] | None = None,
    include_images: bool = False,
    verify: bool = True,
    deduplicate: bool = True,
) -> PaperList:
    """Read papers from a ``.bibr`` archive file, shard directory, or ``bibr batch --format bibr`` dir."""
    return PaperList(
        list(
            iter_bibr_archive(
                path_or_dir,
                paper_ids=paper_ids,
                include_images=include_images,
                verify=verify,
                deduplicate=deduplicate,
            )
        )
    )


def read_bibr_archive_bytes(
    data: bytes | bytearray | memoryview,
    *,
    paper_ids: Sequence[str] | None = None,
    include_images: bool = False,
    verify: bool = True,
) -> PaperList:
    """Read papers directly from in-memory ``.bibr`` archive bytes."""
    wanted_list = [str(pid) for pid in paper_ids] if paper_ids is not None else None
    wanted_set = set(wanted_list) if wanted_list is not None else None
    try:
        with zipfile.ZipFile(io.BytesIO(bytes(data)), "r") as zf:
            payloads = list(
                _iter_single_zip_payloads(
                    zf,
                    wanted_set=wanted_set,
                    verify=verify,
                    include_images=include_images,
                )
            )
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"Invalid .bibr archive bytes: {exc}") from exc
    if wanted_list is not None:
        by_id = {str(p.get("paper_id") or ""): p for p in payloads}
        payloads = [by_id[pid] for pid in wanted_list if pid in by_id]
    return PaperList([from_bibr(p, include_images=include_images) for p in payloads])


def verify_single_paper_archive_bytes(data: bytes | bytearray | memoryview) -> ArchiveInspection:
    """Verify container, manifest, index, single-paper count, and cryptographic paper digest."""
    raw = bytes(data)
    insp = inspect_bibr_archive_bytes(raw)
    if insp.papers != 1:
        raise ArchiveError(f"Expected a single-paper .bibr archive, got {insp.papers} papers")
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            payloads = list(
                _iter_single_zip_payloads(
                    zf,
                    wanted_set=None,
                    verify=True,
                    include_images=True,
                )
            )
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"Invalid .bibr archive bytes: {exc}") from exc
    if len(payloads) != 1:
        raise ArchiveIntegrityError(f"Archive declared 1 paper but decoded {len(payloads)} papers")
    return insp


# ---------------------------------------------------------------------------
# Writer (atomic ZIP_STORED .bibr v1 container)
# ---------------------------------------------------------------------------


def _paper_or_dict_to_payload(
    item: Paper | Mapping[str, Any], *, schema_version: str
) -> dict[str, Any]:
    if isinstance(item, Paper):
        from metacheck.io.bibr12 import _json_default, _paper_to_bibr12, is_bibr12

        if schema_version == "auto":
            if is_bibr12(item):
                sv = str(item.info["schema_version"].iloc[0])
                target = "12.0" if sv.startswith("12.") else "13.0"
            else:
                target = "13.0"
            raw = _paper_to_bibr12(item, target_version=target, allow_minor=True)
        else:
            raw = _paper_to_bibr12(item, target_version=schema_version, allow_minor=True)
        # Round-trip through JSON so pandas/numpy/NA values become pure JSON scalars.
        try:
            dumped = orjson.dumps(
                raw,
                default=_json_default,
                option=orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_NON_STR_KEYS,
            )
        except TypeError:
            dumped = json.dumps(
                raw,
                default=_json_default,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        normalized: dict[str, Any] = json.loads(dumped)
        return normalized
    if isinstance(item, Mapping):
        result: dict[str, Any] = json.loads(_json_dumps_bytes(dict(item)))
        return result
    raise TypeError(f"Expected Paper or dict, got {type(item).__name__}")


def _write_single_archive(
    payloads: Sequence[dict[str, Any]],
    out_path: Path,
    *,
    profile: ArchiveProfile,
    compression_level: int,
    drop_table_html: bool,
    block_papers: int = DEFAULT_BLOCK_PAPERS,
    block_max_raw_bytes: int = DEFAULT_BLOCK_MAX_RAW_BYTES,
    allow_duplicate_ids: bool = False,
) -> Path:
    from metacheck._version import __version__
    from metacheck.io.bibr_corpus import zstd_compress

    if out_path.is_dir():
        raise IsADirectoryError(f"Output archive path is an existing directory: {out_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.parent / f".bibr-{uuid.uuid4().hex[:12]}.tmp"

    seen_ids: set[str] = set()
    entries: list[ArchiveIndexEntry] = []
    blocks_meta: list[dict[str, Any]] = []
    written_blobs: dict[str, tuple[int, str]] = {}
    block_lines: list[bytes] = []
    block_raw_bytes = 0
    total_raw_json_bytes = 0

    def flush_block(zf: zipfile.ZipFile) -> None:
        nonlocal block_raw_bytes
        if not block_lines:
            return
        block_idx = len(blocks_meta)
        block_name = f"papers/{block_idx:05d}.jsonl.zst"
        raw = b"".join(block_lines)
        if len(raw) > _MAX_BLOCK_RAW_BYTES:
            raise ArchiveError(
                f"Archive block {block_name!r} exceeds maximum block size ({_MAX_BLOCK_RAW_BYTES} bytes)"
            )
        raw_sha256 = hashlib.sha256(raw).hexdigest()
        compressed = zstd_compress(raw, level=compression_level)
        zstd_sha256 = hashlib.sha256(compressed).hexdigest()
        zf.writestr(_make_zipinfo(block_name), compressed)
        blocks_meta.append(
            {
                "index": block_idx,
                "name": block_name,
                "papers": len(block_lines),
                "raw_bytes": len(raw),
                "compressed_bytes": len(compressed),
                "raw_sha256": raw_sha256,
                "zstd_sha256": zstd_sha256,
            }
        )
        block_lines.clear()
        block_raw_bytes = 0

    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
            zf.writestr(_make_zipinfo("mimetype"), ARCHIVE_MIMETYPE.encode("ascii"))

            for payload in payloads:
                if (
                    not isinstance(payload.get("schema_version"), str)
                    or not payload["schema_version"]
                ):
                    raise ValueError("Cannot archive payload without root schema_version")
                if not isinstance(payload.get("paper_id"), str) or not payload["paper_id"]:
                    raise ValueError("Cannot archive payload without paper_id")
                paper_id = str(payload["paper_id"])
                if not allow_duplicate_ids and paper_id in seen_ids:
                    raise ValueError(f"Duplicate paper_id {paper_id!r} in archive {out_path}")

                projected = project_paper(payload, profile=profile, drop_table_html=drop_table_html)
                raw_json_len = len(_json_dumps_bytes(projected))
                export_sha256 = compute_export_sha256(projected)
                content_sha256 = compute_content_sha256(projected)

                paper_blobs: dict[str, bytes] = {}
                encoded = encode_paper(projected, blobs=paper_blobs, verify_roundtrip=True)
                line = _json_dumps_bytes(encoded) + b"\n"

                if block_lines and (
                    len(block_lines) >= block_papers
                    or block_raw_bytes + len(line) > block_max_raw_bytes
                ):
                    flush_block(zf)

                for blob_name, raw_bytes in sorted(paper_blobs.items()):
                    if blob_name not in written_blobs:
                        if len(raw_bytes) > _MAX_FIGURE_BYTES:
                            raise ArchiveError(
                                f"Figure blob {blob_name!r} exceeds maximum size ({_MAX_FIGURE_BYTES} bytes)"
                            )
                        blob_sha = hashlib.sha256(raw_bytes).hexdigest()
                        zf.writestr(_make_zipinfo(blob_name), raw_bytes)
                        written_blobs[blob_name] = (len(raw_bytes), blob_sha)

                block_idx = len(blocks_meta)
                line_idx = len(block_lines)
                block_lines.append(line)
                block_raw_bytes += len(line)
                total_raw_json_bytes += raw_json_len
                seen_ids.add(paper_id)

                raw_meta = projected.get("metadata")
                meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
                raw_src = projected.get("source")
                src: Mapping[str, Any] = raw_src if isinstance(raw_src, Mapping) else {}
                entries.append(
                    ArchiveIndexEntry(
                        paper_id=paper_id,
                        schema_version=str(projected["schema_version"]),
                        doi=meta.get("doi") if isinstance(meta.get("doi"), str) else None,
                        title=meta.get("title") if isinstance(meta.get("title"), str) else None,
                        source_sha256=src.get("sha256")
                        if isinstance(src.get("sha256"), str)
                        else None,
                        export_sha256=export_sha256,
                        content_sha256=content_sha256,
                        block=block_idx,
                        line=line_idx,
                        raw_json_bytes=raw_json_len,
                    )
                )

                if len(block_lines) >= block_papers or block_raw_bytes >= block_max_raw_bytes:
                    flush_block(zf)

            flush_block(zf)

            index_raw = b"".join(_json_dumps_bytes(e.to_dict()) + b"\n" for e in entries)
            index_raw_sha256 = hashlib.sha256(index_raw).hexdigest()
            index_zstd = zstd_compress(index_raw, level=compression_level)
            index_zstd_sha256 = hashlib.sha256(index_zstd).hexdigest()
            zf.writestr(_make_zipinfo("index.jsonl.zst"), index_zstd)

            transforms: list[str] = []
            if drop_table_html:
                transforms.append("drop_table_html")

            manifest = {
                "format": "bibr-archive",
                "format_version": ARCHIVE_FORMAT_VERSION,
                "codec_version": CODEC_VERSION,
                "profile": profile,
                "transforms": transforms,
                "compression": "zstd",
                "compression_level": compression_level,
                "writer": {"name": "pytacheck", "version": __version__},
                "papers": len(entries),
                "raw_json_bytes": total_raw_json_bytes,
                "index": {
                    "name": "index.jsonl.zst",
                    "raw_bytes": len(index_raw),
                    "compressed_bytes": len(index_zstd),
                    "raw_sha256": index_raw_sha256,
                    "zstd_sha256": index_zstd_sha256,
                },
                "blocks": blocks_meta,
                "figures": {
                    name: {"bytes": size, "sha256": sha}
                    for name, (size, sha) in sorted(written_blobs.items())
                },
            }
            zf.writestr(_make_zipinfo("manifest.json"), canonical_json_bytes(manifest))

        os.replace(tmp_path, out_path)
        return out_path
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _next_shard_index(out_dir: Path) -> int:
    if not out_dir.is_dir():
        return 1
    nums = [
        int(match[1])
        for p in _part_archive_files(out_dir)
        if (match := _SHARD_RE.fullmatch(p.name))
    ]
    return (max(nums) + 1) if nums else 1


def write_bibr_archive(
    papers: Paper | PaperList | Sequence[Paper] | Mapping[str, Any] | Sequence[Mapping[str, Any]],
    path: str | PathLike[str],
    *,
    schema_version: str = "13.0",
    profile: ArchiveProfile = "full",
    compression_level: int = DEFAULT_ARCHIVE_COMPRESSION_LEVEL,
    drop_table_html: bool = False,
    shard_size: int | None = None,
) -> Path | list[Path]:
    """Write one or more papers into a ``.bibr`` v1 archive (single file or ``part-NNNNN.bibr`` shards).

    Produces deterministic, Zstd-compressed ``.bibr`` archives fully compatible
    with ``bibr`` 0.10.0+ and R ``metacheck``.
    """
    if schema_version not in ("auto", "12.0", "13.0"):
        raise ValueError('schema_version must be "auto", "12.0", or "13.0"')
    if profile not in ("full", "core"):
        raise ValueError(f"Unsupported archive profile {profile!r}; choose 'full' or 'core'")
    if type(compression_level) is not int or not 1 <= compression_level <= 22:
        raise ValueError(
            f"compression_level must be an integer in 1..22, got {compression_level!r}"
        )

    if isinstance(papers, Paper | Mapping):
        items: list[Paper | Mapping[str, Any]] = [papers]
    else:
        items = list(papers)
    payloads = [_paper_or_dict_to_payload(item, schema_version=schema_version) for item in items]

    dest = Path(path)
    if shard_size is not None:
        if type(shard_size) is not int or shard_size < 1:
            raise ValueError(f"shard_size must be a positive integer, got {shard_size!r}")
        if dest.exists() and not dest.is_dir():
            raise ValueError(f"shard_size requires a directory path, not an existing file: {dest}")
        dest.mkdir(parents=True, exist_ok=True)
        next_idx = _next_shard_index(dest)
        written: list[Path] = []
        for offset, start in enumerate(range(0, len(payloads), shard_size)):
            shard_path = dest / f"part-{next_idx + offset:05d}.bibr"
            _write_single_archive(
                payloads[start : start + shard_size],
                shard_path,
                profile=profile,
                compression_level=compression_level,
                drop_table_html=drop_table_html,
                allow_duplicate_ids=True,
            )
            written.append(shard_path)
        return written

    return _write_single_archive(
        payloads,
        dest,
        profile=profile,
        compression_level=compression_level,
        drop_table_html=drop_table_html,
    )
