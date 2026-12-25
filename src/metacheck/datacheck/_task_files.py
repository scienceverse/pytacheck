"""Reading the files that can hold trials (port of the reading part of ``R/task-stats.R``).

Experiment software and the authors themselves save trials in many forms: delimited text, also
with spaces between the columns, spreadsheets with several sheets, R workspaces, JSON (jsPsych,
JATOS) and MATLAB files (Psychtoolbox).
"""

from __future__ import annotations

import contextlib
import csv
import io
import math
import os
import re
import shutil
import struct
import tempfile
import warnings
import zlib
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_bool_dtype, is_numeric_dtype

from metacheck._dtypes import BOOL, FLOAT64, INT64, STRING
from metacheck._r.base import as_character, r_sort_key
from metacheck._r.regex import regexec
from metacheck._values import as_float
from metacheck.datacheck._strings import file_ext1
from metacheck.datacheck._task_roles import (
    _TASK_MAT_INDEX_COLS,
    _task_acc_name,
    _task_as_text,
    _task_rt_name,
    _without_rating,
)

#: Files that hold JSON by their names.
_TASK_JSON_EXTS = ("json", "jsonl", "ndjson")
_DELIMITED_EXTS = ("csv", "tsv", "dat", "iqdat", "txt", "tab")


def _ext(path: str) -> str:
    """The extension of a file, in lower case."""
    return file_ext1(path).lower()


def _task_at(full: str | os.PathLike[str] | Mapping[str, str], paths: Sequence[str]) -> list[str]:
    """Port of ``.task_at()``: where the files ``paths`` of a deposit are on disk.

    ``full`` is the folder they are in, or a mapping of each path to its place on disk (R: the
    attribute "where" of the folder): the files that a report has on disk lie in several folders,
    those of an unpacked archive elsewhere.
    """
    if isinstance(full, Mapping):
        return [full[p] for p in paths]
    return [os.path.join(os.fspath(full), p) for p in paths]


def _file_size(path: str) -> float:
    """The size of a file in bytes, NaN when there is none."""
    try:
        return float(os.path.getsize(path))
    except OSError:
        return math.nan


def _read_quietly(
    path: str, n_rows: float = math.inf, sheet: str | None = None
) -> pd.DataFrame | None:
    """``data_read_head()`` without its warnings: a file that cannot be read holds no trials, and
    data_check says that it cannot be read."""
    from metacheck.datacheck.files import data_read_head

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return data_read_head(path, n_rows, sheet)


# -----------------------------------------------------------------------------
# Delimited text
# -----------------------------------------------------------------------------

_SPACED_VALUE = re.compile(r'"((?:[^"\\]|\\.)*)"|(\S+)')


def _split_spaces(line: str) -> list[str]:
    """The values of a line whose columns are separated by spaces."""
    return [m[1] if m[1] is not None else m[2] for m in _SPACED_VALUE.finditer(line)]


def _task_is_space_separated(path: str) -> bool:
    """Port of ``.task_is_space_separated()``: whether the columns of a text file are separated by
    spaces.

    As ``_csv_is_space_separated()`` says, or when its first lines (up to 6) hold no other
    separator outside quotes and each row has as many values as the first line has names (at least
    3), or one more: R's ``write.table()`` starts each row with a row name that the line of names
    lacks.
    """
    from metacheck.datacheck.files import _csv_is_space_separated, _read_head_lines

    if _csv_is_space_separated(path):
        return True
    lines = [line.strip() for line in _read_head_lines(path, 20)]
    lines = [line for line in lines if line and not line.startswith("#")][:6]
    if len(lines) < 2 or any(re.search(r"[,;\t|]", re.sub('"[^"]*"', "", x)) for x in lines):
        return False
    first, *rest = (len(_split_spaces(line)) for line in lines)
    return first >= 3 and set(rest) in ({first}, {first + 1})


def _read_space_separated(path: str) -> pd.DataFrame | None:
    """The table of a text file whose columns are separated by spaces, or None."""
    from metacheck.datacheck._files_delim import _typed
    from metacheck.datacheck.files import _detect_header, _utf8_repair_df

    header = _detect_header(path, " ")
    try:
        cells = pd.read_csv(
            path,
            sep=r"\s+",
            header=0 if header else None,
            dtype=object,
            keep_default_na=False,
            encoding_errors="surrogateescape",
        )
    except (ValueError, OSError):
        return None
    # (a first value of each row that the line of names lacks is a row name: pandas' index)
    cells = cells.reset_index(drop=True).fillna("")
    names = [str(c) if header else f"V{j}" for j, c in enumerate(cells.columns, 1)]
    return _utf8_repair_df(_typed(cells, names, "."))


_INQUISIT_VERSION = re.compile(rb"Inq\.[0-9]+(\.[0-9]+)*\s*")
#: The line above the column names of a table exported from E-DataAid: the path of the E-Prime file.
_EPRIME_PATH = re.compile(r"[^\t]*\.(edat|emrg)[0-9]?\s*", re.IGNORECASE)


@contextlib.contextmanager
def _task_without_version_lines(path: str) -> Iterator[str]:
    """Port of ``.task_without_version_lines()``: the path of a copy of a text file without the
    lines with its version ("Inq.3.0.2.0") that Inquisit 3 writes at the start of each session,
    between the rows of trials; ``path`` itself when its first 50 lines hold none.

    With such a line as its second, a file is read without its line of column names. The same goes
    for a table exported from E-DataAid, which has the path of the E-Prime file above the names:
    the copy has no such line (R: U298).
    """
    from metacheck.datacheck.files import _read_head_lines

    lines: list[bytes] = []
    exported = False
    if _ext(path) in ("dat", "txt", "iqdat"):
        with contextlib.suppress(OSError), open(path, "rb") as file:
            lines = [file.readline() for _ in range(50)]
        exported = any(map(_EPRIME_PATH.fullmatch, _read_head_lines(path, 1)))
    if not exported and not any(_INQUISIT_VERSION.fullmatch(line) for line in lines):
        yield path
        return
    folder = tempfile.mkdtemp(prefix="metacheck-")
    try:
        copy = os.path.join(folder, os.path.basename(path))
        # (E-DataAid writes UTF-16)
        utf16 = bool(lines) and lines[0][:2] in (b"\xff\xfe", b"\xfe\xff")
        with open(path, "rb") as file, open(copy, "wb") as out:
            rows: Iterator[bytes] = iter(file)
            if utf16:
                text = io.TextIOWrapper(file, "utf-16", "replace", newline="")
                rows = (line.encode() for line in text)
            if exported:
                next(rows, None)
            out.writelines(line for line in rows if not _INQUISIT_VERSION.fullmatch(line))
        yield copy
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _task_read_table(path: str) -> pd.DataFrame | None:
    """Port of ``.task_read_table()``: the table of a data file, read whole with the reader of the
    data checks; a text file whose columns are separated by spaces is read with spaces as the
    separator (that reader takes it as one column)."""
    path = os.fspath(path)
    with _task_without_version_lines(path) as clean:
        if _ext(path) == "iqdat":
            from metacheck.datacheck.files import _read_delim_fast, _utf8_repair_df

            return _utf8_repair_df(_read_delim_fast(clean, "\t", header=True))
        if _ext(path) in ("csv", "txt", "dat", "tab", "table") and _task_is_space_separated(clean):
            df = _read_space_separated(clean)
            if df is not None and df.shape[1] >= 3:
                return df
        return _read_quietly(clean)


# -----------------------------------------------------------------------------
# JSON
# -----------------------------------------------------------------------------


def _leaves(value: Any) -> Iterator[str]:
    """The values in a nested JSON value, as text."""
    if isinstance(value, dict):
        value = value.values()
    elif not isinstance(value, list):
        text = as_character(value)
        if text is not None:
            yield text
        return
    for item in value:
        yield from _leaves(item)


def _typed_values(values: Sequence[Any]) -> pd.Series:
    """Parsed values as a column: numbers, true and false, or text when they differ in type."""
    types = {type(v) for v in values if v is not None}
    if types <= {bool}:
        return pd.Series(list(values), dtype=BOOL)
    if types <= {int, float}:
        whole = types == {int} and all(v is None or abs(v) < 2**63 for v in values)
        return pd.Series(list(values), dtype=INT64 if whole else FLOAT64)
    # (an array in a cell: its values as text)
    texts = [v if v is None or type(v) is str else ", ".join(_leaves(v)) or None for v in values]
    return pd.Series(texts, dtype=STRING)


def _record_columns(records: Sequence[Any], prefix: str = "") -> dict[str, pd.Series]:
    """The columns of an array of JSON objects; a member that is itself an object becomes columns
    ("response.key")."""
    out: dict[str, pd.Series] = {}
    for key in dict.fromkeys(k for r in records if r for k in r):
        values = [r.get(key) if r else None for r in records]
        if all(v is None or isinstance(v, dict) for v in values) and any(
            v is not None for v in values
        ):
            out.update(_record_columns(values, f"{prefix}{key}."))
        else:
            out[prefix + key] = _typed_values(values)
    return out


def _task_json_frame(x: Any, depth: int = 0) -> pd.DataFrame | None:
    """Port of ``.task_json_frame()``: the table in the parsed JSON ``x``, or None."""
    if not isinstance(x, list | dict) or not x:
        return None
    if isinstance(x, list) and all(r is None or isinstance(r, dict) for r in x):
        columns = _record_columns(x)
        return pd.DataFrame(columns) if columns else None
    if depth > 2:
        return None
    children = x.values() if isinstance(x, dict) else x
    parts = [p for p in (_task_json_frame(c, depth + 1) for c in children) if p is not None]
    if not parts:
        return None
    if isinstance(x, dict):  # its member with the most rows
        return max(parts, key=len)
    # an array of arrays: the rows of each (a participant, a session), numbered
    return _task_bind([p.assign(json_record=i) for i, p in enumerate(parts, 1)])


def _task_json_table(path: str, max_bytes: float = 50 * 1024**2) -> pd.DataFrame | None:
    """Port of ``.task_json_table()``: the table of trials a JSON file holds, or None.

    An array of objects (as jsPsych saves its data), one object or one array per line (JSON lines,
    as JATOS saves one participant per line), or an object with such an array among its members. A
    member that is itself an object becomes columns ("response.key"); a member that is an array
    becomes text. A file of more than ``max_bytes`` is not read.
    """
    from metacheck._json import loads

    if not _file_size(path) <= max_bytes:
        return None
    with open(path, "rb") as file:
        text = file.read().decode("utf-8-sig", "replace")
    if not text.strip():
        return None
    try:
        parsed = loads(text)
    except ValueError:
        # (one value per line)
        lines = [re.sub(r",\s*$", "", line) for line in text.splitlines() if line.strip()]
        if len(lines) < 2:
            return None
        try:
            parsed = loads(f"[{','.join(lines)}]")
        except ValueError:
            return None
    return _task_json_frame(parsed)


# -----------------------------------------------------------------------------
# MATLAB
# -----------------------------------------------------------------------------


def _mat_column(value: Any) -> np.ndarray | None:
    """The value of a field of a MATLAB structure as one column or one matrix, or None."""

    def unwrap(v: Any) -> Any:
        while isinstance(v, np.ndarray) and v.dtype == object and v.size == 1:
            v = v.flat[0]
        return v

    value = unwrap(value)
    if not isinstance(value, np.ndarray) or value.dtype.names:
        return None
    if value.dtype == object:  # a cell array, each cell one value
        cells = [unwrap(v) for v in value.ravel(order="F")]
        if not all(isinstance(v, np.ndarray) and not v.dtype.names and v.size <= 1 for v in cells):
            return None
        out = np.empty(len(cells), dtype=object)
        out[:] = [v.flat[0].item() if v.size else None for v in cells]
        return out
    if value.dtype.kind == "U" or min(value.shape, default=0) == 1:
        return value.ravel(order="F")
    return value if value.ndim == 2 else None


def _task_mat_frame(s: Any, min_rows: int = 10) -> pd.DataFrame | None:
    """Port of ``.task_mat_frame()``: the table in one structure of a MATLAB file, or None."""
    fields = getattr(getattr(s, "dtype", None), "names", None)
    if not fields:
        return None
    if s.size == 1:
        columns = {f: _mat_column(s.flat[0][f]) for f in fields}
    else:
        # a structure array: one element per trial, each field one value
        rows = s.ravel(order="F")
        columns = {
            f: _mat_column(np.fromiter((r[f] for r in rows), object, len(rows))) for f in fields
        }
    found = {f: v for f, v in columns.items() if v is not None}
    shapes = Counter(v.shape for v in found.values() if v.size >= min_rows)
    if not shapes:
        return None
    shape = max(shapes, key=lambda k: (shapes[k], math.prod(k)))
    found = {f: v for f, v in found.items() if v.shape == shape}
    if len(found) < 2:
        return None
    if len(shape) == 2:  # the cells of each matrix are the rows, numbered
        rows, columns_ = np.indices(shape) + 1
        found = {**dict(zip(_TASK_MAT_INDEX_COLS, (rows, columns_), strict=True)), **found}
    return pd.DataFrame({f: _typed_values(v.ravel(order="F").tolist()) for f, v in found.items()})


_MAT_MI_MATRIX = 14
_MAT_MI_COMPRESSED = 15
#: Maximum total uncompressed MAT v5 payload bytes read before refusing a potential zip bomb.
_MAT_MAX_UNCOMPRESSED_BYTES = 200 * 1024**2


def _mat_v5_uncompressed_bytes(path: str, max_bytes: float) -> int | None:
    """Inspect a MAT-file Level 5 stream's top-level elements without loading arrays into memory.

    Returns total uncompressed payload bytes across top-level elements (``0`` for non-v5 files such
    as MAT v4 or HDF5/v7.3), or ``None`` if the file exceeds *max_bytes* (e.g. a zlib decompression
    bomb) or contains a corrupt compressed block.
    """
    try:
        file_size = os.path.getsize(path)
        with open(path, "rb") as fh:
            header = fh.read(128)
            if len(header) < 128 or 0 in header[:4]:
                return 0
            endian_tag = header[126:128]
            if endian_tag == b"IM":
                endian = "<"
                major = header[125]
            elif endian_tag == b"MI":
                endian = ">"
                major = header[124]
            else:
                return 0
            if major != 1:  # v7.3 (HDF5) or unknown version
                return 0

            total = 0
            pos = 128
            while pos + 8 <= file_size:
                fh.seek(pos)
                tag = fh.read(8)
                if len(tag) < 8:
                    break
                raw_type, byte_count = struct.unpack(endian + "II", tag)
                if raw_type >> 16:  # Small Data Element (<= 4 bytes inline)
                    total += raw_type >> 16
                    if total > max_bytes:
                        return None
                    pos += 8
                    continue
                if byte_count == 0:
                    pos += 8
                    continue
                if raw_type == _MAT_MI_COMPRESSED:
                    remaining = min(byte_count, file_size - (pos + 8))
                    decomp = zlib.decompressobj()
                    head = bytearray()
                    checked_inner = False
                    elem_bytes = 0
                    while remaining > 0:
                        chunk = fh.read(min(65536, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        data = chunk
                        while data:
                            out = decomp.decompress(data, 65536)
                            if not checked_inner and len(head) < 8:
                                head.extend(out[: 8 - len(head)])
                                if len(head) == 8:
                                    checked_inner = True
                                    inner_type, inner_bytes = struct.unpack(endian + "II", head)
                                    if (
                                        inner_type == _MAT_MI_MATRIX
                                        and total + 8 + inner_bytes > max_bytes
                                    ):
                                        return None
                            elem_bytes += len(out)
                            if total + elem_bytes > max_bytes:
                                return None
                            nxt = decomp.unconsumed_tail
                            if not out and nxt == data:
                                break
                            data = nxt
                    tail = decomp.flush()
                    elem_bytes += len(tail)
                    if total + elem_bytes > max_bytes:
                        return None
                    total += elem_bytes
                    pos += 8 + byte_count
                else:
                    total += 8 + byte_count
                    if total > max_bytes:
                        return None
                    pos += 8 + ((byte_count + 7) & ~7)
            return total
    except (OSError, zlib.error, struct.error):
        return None


def _load_mat_frames(path: str, min_rows: int) -> dict[str, pd.DataFrame] | None:
    """Load a MAT file via ``scipy.io.loadmat`` and extract trial tables."""
    from scipy.io import loadmat

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            variables = loadmat(path)
    except Exception:  # no MATLAB file, a damaged one, or one of version 7.3
        return None
    frames = {
        name: _task_mat_frame(value, min_rows)
        for name, value in variables.items()
        if not name.startswith("__")
    }
    return {name: frame for name, frame in frames.items() if frame is not None}


def _task_mat_frames(
    path: str,
    min_rows: int = 10,
    max_bytes: float = 50 * 1024**2,
    max_uncompressed_bytes: float = _MAT_MAX_UNCOMPRESSED_BYTES,
) -> dict[str, pd.DataFrame] | None:
    """Port of ``.task_mat_frames()``: the tables of trials a MATLAB file holds, by the names of its
    variables, or None when it cannot be read.

    A structure is a table when its fields hold one value per trial: lists of the same length (the
    most common one, of at least ``min_rows``), or matrices of the same size, as Psychtoolbox
    programs keep blocks by trials (the cells of each matrix are the rows, numbered in ``mat_row``
    and ``mat_column``); so is a structure array with one element per trial. A matrix outside a
    structure has no column names and is not read. Files up to MATLAB version 7 are read (not 7.3).
    A file of more than ``max_bytes`` on disk, or whose MAT v5 uncompressed payload exceeds
    ``max_uncompressed_bytes``, is not read.
    """
    if not _file_size(path) <= max_bytes:
        return None
    uncompressed = _mat_v5_uncompressed_bytes(path, max_uncompressed_bytes)
    if uncompressed is None:
        return None
    from metacheck.datacheck._memory_guard import (
        _in_memory_guard,
        _memory_guard_bytes,
        _memory_guard_needed,
        _run_memory_guarded,
    )

    if _memory_guard_needed(path) or (
        uncompressed >= _memory_guard_bytes() and not _in_memory_guard()
    ):
        try:
            return _run_memory_guarded(
                _load_mat_frames, (path, min_rows), what=os.path.basename(path)
            )
        except Exception:
            return None
    return _load_mat_frames(path, min_rows)


# -----------------------------------------------------------------------------
# Any file
# -----------------------------------------------------------------------------


def _workspace_frames(path: str) -> dict[str, pd.DataFrame]:
    """The data frames of an R workspace, by name."""
    from metacheck.datacheck._files_rdata import (
        RObject,
        is_data_frame,
        r_frame_to_pandas,
        read_rdata,
    )
    from metacheck.datacheck.files import _utf8_repair_df

    objects = {
        name: obj
        for name, obj in read_rdata(path)
        if not name.startswith(".") and isinstance(obj, RObject) and is_data_frame(obj)
    }
    frames = {
        name: _utf8_repair_df(r_frame_to_pandas(objects[name], subset=False, plain=True))
        for name in sorted(objects, key=r_sort_key)
    }
    return {name: frame for name, frame in frames.items() if frame is not None}


def _task_file_frames(
    path: str, max_tables: int = 30, min_tables: int = 2
) -> dict[str, pd.DataFrame] | None:
    """Port of ``.task_file_frames()``: the tables of a file that can hold several, by name.

    The sheets of a spreadsheet and the data frames of an R workspace (.RData, .rda, or an .rds
    made with ``save()``), of which the reader of the data checks reads one (the first sheet, the
    largest data frame). None for a file of another kind, with one sheet or data frame, or that
    cannot be read: its one table is read by ``_task_file_tables()``. At most ``max_tables``
    tables; a sheet of notes is left out. With ``min_tables`` 1, the one data frame of an R
    workspace is returned too, so that the workspace is read once; so are the table of a JSON file
    (also a text file that holds JSON) and the tables of a MATLAB file, which no other reader reads.
    """
    from metacheck.datacheck._checks_format import _text_holds_json
    from metacheck.datacheck._memory_guard import _memory_guard_needed, _run_memory_guarded
    from metacheck.datacheck.files import _data_file_sheets, _rds_is_workspace, _sheet_is_notes

    ext = _ext(path)
    frames: Mapping[str, pd.DataFrame | None] | None
    if ext in ("xlsx", "xls"):
        sheets = _data_file_sheets(path) or []
        sheets = [s for s, notes in zip(sheets, _sheet_is_notes(sheets), strict=True) if not notes]
        if len(sheets) < 2:
            return None
        frames = {s: _read_quietly(path, sheet=s) for s in sheets[:max_tables]}
    elif ext in ("rdata", "rda") or (ext == "rds" and _rds_is_workspace(path)):
        try:
            if _memory_guard_needed(path):
                frames = _run_memory_guarded(
                    _workspace_frames, (path,), what=os.path.basename(path)
                )
            else:
                frames = _workspace_frames(path)
        except Exception:  # no workspace, a damaged one, or too large for the memory
            return None
    elif ext == "mat":
        frames = _task_mat_frames(path)
    elif min_tables <= 1 and (ext in _TASK_JSON_EXTS or _text_holds_json([path])[0]):
        frames = {"json": _task_json_table(path)}
    else:
        return None
    if frames is None or len(frames) < min_tables:
        return None
    found = {
        name: frame
        for name, frame in list(frames.items())[:max_tables]
        if frame is not None and frame.size
    }
    return found or None


def _task_columns_screen(columns: Sequence[str]) -> bool:
    """Port of ``.task_columns_screen()``: whether a file with these column names can be a table of
    trials: one of them is a response time or an accuracy by its name."""
    low = {str(c).lower() for c in columns}
    return (
        any(_task_rt_name(columns))
        # (the response time of a rating, as _task_roles() takes it)
        or any(_task_rt_name([_without_rating(str(c)) for c in columns]))
        or any(_task_acc_name(columns))
        or any(regexec("^correct_[a-z0-9_]*response$", c) for c in low)
        or {"sender", "ended_on", "duration"} <= low
    )


def _first_line_names(path: str) -> list[str]:
    """The column names in the first line of a delimited text file."""
    from metacheck.datacheck.files import _read_head_lines

    lines = _read_head_lines(path, 2)
    if lines and _EPRIME_PATH.fullmatch(lines[0]):
        lines = lines[1:]
    line = lines[0] if lines else ""
    if not line.strip():
        return []
    sep = "\t" if _ext(path) == "iqdat" else max(",\t;", key=line.count)
    names = next(csv.reader([line], delimiter=sep), [])
    # (columns separated by spaces)
    if len(names) == 1 and _ext(path) != "iqdat" and _task_is_space_separated(path):
        names = _split_spaces(line)
    return [n.strip() for n in names]


def _task_file_columns(path: str) -> list[str]:
    """Port of ``.task_file_columns()``: the column names of a data file, read from as little of it
    as its format allows; empty when it cannot be read.

    Of a delimited text file its first line, and when that names no response time and no accuracy,
    the names the reader of the data checks finds: a title, a comment, a blank line or (in a table
    exported from E-DataAid) the path of a file can stand above them (R: U298).
    """
    names: list[str] = []
    if _ext(path) in _DELIMITED_EXTS:
        with contextlib.suppress(OSError, csv.Error):
            names = _first_line_names(path)
        if _ext(path) == "iqdat" or _task_columns_screen(names):
            return names
    df = _read_quietly(path, n_rows=5)
    return names if df is None or not df.shape[1] else [str(c) for c in df.columns]


def _task_other_tables(
    full: str | os.PathLike[str] | Mapping[str, str],
    paths: Sequence[str],
    trial_files: Iterable[str],
    max_files: int = 200,
    max_bytes: float = 20 * 1024**2,
    max_rows: float = 1e5,
) -> dict[str, pd.DataFrame]:
    """Port of ``.task_other_tables()``: the tables of a deposit that are not files of trials
    (``trial_files``), read whole, by path: at most ``max_files`` files of at most ``max_bytes``
    each, and of at most ``max_rows`` rows."""
    from metacheck.datacheck._checks_format import _text_holds_json
    from metacheck.datacheck.files import _READABLE_EXTENSIONS

    trials = set(trial_files)
    others = [
        p for p in dict.fromkeys(paths) if p not in trials and _ext(p) in _READABLE_EXTENSIONS
    ]
    places = [
        (p, at)
        for p, at in zip(others, _task_at(full, others), strict=True)
        if 0 < _file_size(at) <= max_bytes
    ][:max_files]
    out: dict[str, pd.DataFrame] = {}
    for (path, at), json in zip(places, _text_holds_json([at for _, at in places]), strict=True):
        if json:
            continue
        try:
            df = _task_read_table(at)
        except Exception:  # a file that cannot be read has no summaries of the trials
            df = None
        if df is not None and 0 < len(df) <= max_rows:
            out[path] = df
    return out


# -----------------------------------------------------------------------------
# Tables of several files
# -----------------------------------------------------------------------------


def _kind(column: pd.Series) -> str:
    """Whether a column holds numbers, true and false, text, or something else (dates)."""
    if is_bool_dtype(column.dtype):
        return "boolean"
    if is_numeric_dtype(column.dtype):
        return "number"
    return "text" if isinstance(column.dtype, pd.StringDtype) else "other"


def _task_bind(tables: Sequence[pd.DataFrame]) -> pd.DataFrame:
    """Port of ``.task_bind()``: tables of files of one task as one table: the columns of all of
    them, missing where a file does not have a column, and text where one file has numbers and
    another text."""
    if len(tables) == 1:
        return tables[0]
    names = list(dict.fromkeys(name for table in tables for name in table.columns))
    # (a column without any value in a file has no type of its own)
    tables = [table.loc[:, table.notna().any().to_numpy(dtype=bool)] for table in tables]
    kinds: dict[str, set[str]] = {}
    for table in tables:
        for name in table.columns:
            kinds.setdefault(name, set()).add(_kind(table[name]))
    mixed = {name for name, found in kinds.items() if len(found) > 1}
    if mixed:
        tables = [
            table.assign(
                **{name: _task_as_text(table[name]) for name in table.columns if name in mixed}
            )
            for table in tables
        ]
    out = pd.concat([table.reset_index(drop=True) for table in tables], ignore_index=True)
    return out.reindex(columns=names)


# -----------------------------------------------------------------------------
# PsychoPy
# -----------------------------------------------------------------------------

#: The time stamp that ends the name PsychoPy gives the files of a session
#: ("01_stroop_2026-03-06_15h07.09.142", older: "01_stroop_2020_May_19_1620").
_PSYCHOPY_SESSION = re.compile(
    r"^.*?_[0-9]{4}[-_](?:[0-9]{2}|[A-Za-z]{3})[-_][0-9]{2}_[0-9]{2}h?[0-9]{2}"
    r"(?:[.][0-9]{2}[.][0-9]{3})?"
)


def _task_session_forms(paths: Sequence[str]) -> list[int | None]:
    """Port of ``.task_session_forms()``: for each file that is another form of a PsychoPy session,
    the position (from 0) of the session's .csv, else None.

    PsychoPy saves a session in several forms under one name: a .csv with every trial, a workbook
    with a sheet per loop ("<name>.xlsx") and a file per loop ("<name>_trials.csv").
    """
    sessions: list[tuple[str, str] | None] = []
    main: dict[tuple[str, str], int] = {}
    whole = set()
    for i, path in enumerate(paths):
        stem = os.path.splitext(os.path.basename(path))[0]
        found = _PSYCHOPY_SESSION.match(stem)
        session = (os.path.dirname(path), found[0]) if found else None
        sessions.append(session)
        if session and found and found[0] == stem and _ext(path) == "csv":
            main.setdefault(session, i)
            whole.add(i)
    return [main.get(s) if s and i not in whole else None for i, s in enumerate(sessions)]


_CONDITION_KEY = re.compile(r"""[{,] ?['"]([^'"]+)['"]: """)


def _task_psychopy_program(path: str) -> dict[str, Any] | None:
    """Port of ``.task_psychopy_program()``: what a PsychoPy Builder program (.psyexp, an XML file)
    declares, or None for a file that cannot be read.

    The experiment's ``name`` (its "expName" setting, else the file's name) and its ``loops``, a
    table with one row per loop: ``name``, ``repetitions`` (nReps), ``trials`` (whether PsychoPy
    counts its rounds as trials), ``conditions_file``, and ``variables``, the names of the columns
    of the loop's conditions, separated by a tab.
    """
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
    try:
        doc = etree.parse(path, parser)
    except (OSError, etree.XMLSyntaxError):
        return None

    def param(node: Any, name: str) -> str | None:
        found: Any = node.xpath("./Param[@name=$name]", name=name)
        return found[0].get("val") if found else None

    settings = next(doc.iter("Settings"), None)
    name = None if settings is None else param(settings, "expName")
    loops: Any = doc.xpath("//Flow/LoopInitiator")
    return {
        "name": name or os.path.splitext(os.path.basename(path))[0],
        "loops": pd.DataFrame(
            {
                "name": pd.Series([loop.get("name") for loop in loops], dtype=STRING),
                "repetitions": pd.Series(
                    [as_float(param(loop, "nReps")) for loop in loops], dtype=FLOAT64
                ),
                "trials": pd.Series(
                    [param(loop, "isTrials") == "True" for loop in loops], dtype=BOOL
                ),
                "conditions_file": pd.Series(
                    [param(loop, "conditionsFile") for loop in loops], dtype=STRING
                ),
                # (the conditions are written as Python dictionaries: {'gaze': 'a.png'})
                "variables": pd.Series(
                    [
                        "\t".join(
                            dict.fromkeys(_CONDITION_KEY.findall(param(loop, "conditions") or ""))
                        )
                        for loop in loops
                    ],
                    dtype=STRING,
                ),
            }
        ),
    }
