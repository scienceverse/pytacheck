"""Streaming and block-wise reading and inspection of large spreadsheets.

Port of ``R/spreadsheet_blocks.R`` and the block-wise ODS facts helpers of
``R/data_validate_helpers.R``:

* An ``.xlsx`` sheet whose uncompressed XML exceeds :func:`_xlsx_max_sheet_bytes`
  (option ``metacheck.xlsx_max_sheet_mb``, default 25 MB) is streamed row by row
  with ``lxml.etree.iterparse`` (releasing XML nodes and cell objects as each
  block passes), gathering formatting facts for ``dv_excel_inspect()`` in the
  same pass and caching them via :mod:`metacheck.datacheck._read_file`.
* An ``.ods`` or ``.fods`` workbook is streamed with ``lxml.etree.iterparse``
  for sheet names, table reading and formatting inspection so huge compressed
  ``content.xml`` files are never built as a whole XML tree in memory.
* A legacy binary ``.xls`` at or above ``metacheck.memory_guard_mb`` is read
  inside :func:`~metacheck.datacheck._memory_guard._run_memory_guarded`.
"""

from __future__ import annotations

import contextlib
import math
import os
import zipfile
from collections.abc import Iterator, Sequence
from typing import Any

import pandas as pd

from metacheck._values import as_float
from metacheck.datacheck._memory_guard import _memory_guard_needed, _run_memory_guarded
from metacheck.datacheck._read_file import _file_facts_get, _file_facts_put
from metacheck.datacheck._strings import RAW_STRING
from metacheck.utils import get_option

__all__ = [
    "_XlsxInspector",
    "_dv_ods_facts_combine",
    "_dv_ods_sheet_facts",
    "_excel_sheets_safe",
    "_ods_inspect_blocks",
    "_ods_sheets_safe",
    "_ods_xml_size",
    "_read_excel_safe",
    "_read_ods_safe",
    "_xlsx_col_letters",
    "_xlsx_col_num",
    "_xlsx_inspect_sheet",
    "_xlsx_inspector",
    "_xlsx_max_sheet_bytes",
    "_xlsx_piece_bytes",
]

_TABLE_NS = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
_OFFICE_NS = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
_STYLE_NS = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
_FO_NS = "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"


def _xlsx_max_sheet_bytes() -> float:
    """XML size threshold (bytes) above which a sheet uses block/streaming paths.

    Port of ``R/spreadsheet_blocks.R::.xlsx_max_sheet_bytes()``: option
    ``metacheck.xlsx_max_sheet_mb`` (default 25 MB).
    """
    val = get_option("metacheck.xlsx_max_sheet_mb", 25)
    mb = as_float(val) if not isinstance(val, bool) else None
    if mb is None or math.isnan(mb) or mb <= 0:
        mb = 25.0
    return float(mb) * (1024**2)


def _xlsx_piece_bytes(max_bytes: float) -> int:
    """Chunk size for reading XML pieces (port of ``.xlsx_piece_bytes()``)."""
    return max(1024, min(1024**2, int(max_bytes) // 4))


def _xlsx_col_num(letters: Sequence[str] | str) -> Any:
    """Spreadsheet column letters to 1-based column numbers (``"AB"`` -> ``28``)."""
    if isinstance(letters, str):
        n = 0
        for ch in letters.upper():
            if "A" <= ch <= "Z":
                n = n * 26 + (ord(ch) - 64)
        return n
    return [_xlsx_col_num(s) for s in letters]


def _xlsx_col_letters(num: Sequence[int] | int) -> Any:
    """1-based column numbers to spreadsheet letters (``28`` -> ``"AB"``)."""
    if isinstance(num, int):
        n = num
        s = ""
        while n > 0:
            r = (n - 1) % 26
            s = chr(65 + r) + s
            n = (n - 1) // 26
        return s
    return [_xlsx_col_letters(int(n)) for n in num]


def _clear_element(node: Any) -> None:
    """Free *node* and its preceding siblings during ``lxml.etree.iterparse``."""
    node.clear()
    parent = node.getparent()
    if parent is not None:
        while node.getprevious() is not None:
            del parent[0]


def _fast_int(s: str | None) -> int | None:
    if s is None:
        return None
    if s.isascii() and s.isdigit():
        val = int(s)
        return val if val < 2**31 else None
    f = as_float(s)
    if f is None or math.isnan(f) or math.isinf(f) or abs(f) >= 2**31:
        return None
    return int(f)


def _attr_local(node: Any, name: str) -> str | None:
    attrib = node.attrib
    v = attrib.get(name)
    if v is not None:
        return str(v)
    if any(k[:1] == "{" for k in attrib):
        for k, val in attrib.items():
            local = k.rsplit("}", 1)[-1] if k.startswith("{") else k
            if local == name:
                return str(val)
    return None


def _parse_cell_ref_1based(ref: str) -> tuple[int | None, int | None]:
    """Parse an A1 cell reference into 1-based ``(row, col)``, or ``(None, None)``."""
    i = 0
    n = len(ref)
    col = 0
    while i < n and ("A" <= ref[i] <= "Z" or "a" <= ref[i] <= "z"):
        ch = ref[i].upper()
        col = col * 26 + (ord(ch) - 64)
        i += 1
    if col == 0 or i == n:
        return None, None
    digits = ref[i:]
    if not (digits.isascii() and digits.isdigit()):
        return None, None
    return int(digits), col


class _XlsxInspector:
    """Streaming accumulator for ``.xlsx`` sheet formatting facts.

    Port of ``R/spreadsheet_blocks.R::.xlsx_inspector()``.
    """

    def __init__(self, colored_styles: Sequence[int]) -> None:
        self._styles: set[int] | None = set(colored_styles) if colored_styles else None
        self._color_cells: int = 0
        self._merges: list[str] = []
        self._all_cols: set[int] = set()
        self._value_rows: set[int] = set()
        self._hdr_row: int | None = None
        self._col_min_row: dict[int, int] = {}
        self._col_max_row: dict[int, int] = {}

    def add_cell(self, row: int, col: int, has_value: bool, style: int | None) -> None:
        if self._styles is not None and style is not None and style in self._styles:
            self._color_cells += 1
        self._all_cols.add(col)
        if has_value:
            self._value_rows.add(row)
            if self._hdr_row is None or row < self._hdr_row:
                self._hdr_row = row
            prev_min = self._col_min_row.get(col)
            if prev_min is None or row < prev_min:
                self._col_min_row[col] = row
            prev_max = self._col_max_row.get(col)
            if prev_max is None or row > prev_max:
                self._col_max_row[col] = row

    def add_merge(self, ref: str) -> None:
        self._merges.append(ref)

    def add(self, cells: pd.DataFrame) -> None:
        """Ingest a DataFrame of ``(row, col, value, s)`` rows."""
        if len(cells) == 0:
            return
        rows = cells["row"].tolist()
        cols = cells["col"].tolist()
        vals = cells["value"].tolist()
        styles = cells["s"].tolist()
        for r, c, v, s in zip(rows, cols, vals, styles, strict=True):
            st = None if (s is None or (isinstance(s, float) and math.isnan(s))) else int(s)
            self.add_cell(int(r), int(c), bool(v), st)

    def result(self, name: str | None) -> dict[str, Any]:
        empty_rows = 0
        if len(self._value_rows) > 1:
            empty_rows = (max(self._value_rows) - min(self._value_rows) + 1) - len(self._value_rows)
        empty_cols = 0
        if self._hdr_row is not None:
            hdr_cols = {c for c, r in self._col_min_row.items() if r == self._hdr_row}
            body_cols = {c for c, r in self._col_max_row.items() if r > self._hdr_row}
            empty_cols = len((self._all_cols - hdr_cols) | (hdr_cols - body_cols))
        return {
            "name": name,
            "color_cells": int(self._color_cells),
            "merges": list(self._merges),
            "empty_rows": int(empty_rows),
            "empty_cols": int(empty_cols),
        }


def _xlsx_inspector(colored_styles: Sequence[int]) -> _XlsxInspector:
    """Create a streaming ``.xlsx`` sheet inspector (port of ``.xlsx_inspector()``)."""
    return _XlsxInspector(colored_styles)


def _cell_has_value(c_node: Any, v_tag: str | None, is_tag: str | None) -> bool:
    """Whether an ``.xlsx`` ``<c>`` element holds a non-empty value (``<v>`` or ``<is>``)."""
    for ch in c_node:
        ct = ch.tag
        if ct == is_tag:
            return True
        if ct == v_tag:
            if ch.text:
                return True
            continue
        if isinstance(ct, str):
            loc = ct.rsplit("}", 1)[-1]
            if loc == "is":
                return True
            if loc == "v" and ch.text:
                return True
    return False


def _xlsx_inspect_sheet(
    zipfile_path: str | os.PathLike[str],
    member: str,
    name: str | None,
    colored_styles: Sequence[int],
) -> dict[str, Any]:
    """Stream-inspect one worksheet XML member of an ``.xlsx`` zip archive.

    Port of ``R/spreadsheet_blocks.R::.xlsx_inspect_sheet()``: uses
    ``lxml.etree.iterparse`` directly on the zip stream so a large sheet is never
    loaded into memory whole.
    """
    from lxml import etree

    blank: dict[str, Any] = {
        "name": name,
        "color_cells": 0,
        "merges": [],
        "empty_rows": 0,
        "empty_cols": 0,
    }
    ins = _XlsxInspector(colored_styles)
    c_tag: str | None = None
    v_tag: str | None = None
    is_tag: str | None = None
    row_tag: str | None = None
    row_num = 0

    try:
        with zipfile.ZipFile(str(zipfile_path)) as zf, zf.open(member) as fh:
            for _ev, node in etree.iterparse(
                fh,
                events=("end",),
                tag=("{*}row", "{*}mergeCell"),
                resolve_entities=False,
                huge_tree=True,
                no_network=True,
            ):
                tag = node.tag
                if row_tag is None and (tag == "row" or tag.endswith("}row")):
                    ns = tag[:-3]
                    row_tag = tag
                    c_tag = ns + "c"
                    v_tag = ns + "v"
                    is_tag = ns + "is"
                if tag == row_tag or tag == "row" or tag.endswith("}row"):
                    r_attr = node.get("r")
                    if r_attr:
                        parsed_r = _fast_int(r_attr)
                        row_num = parsed_r if parsed_r is not None else row_num + 1
                    else:
                        row_num += 1
                    col_num = 0
                    for c in node:
                        if c.tag != c_tag and (
                            not isinstance(c.tag, str) or c.tag.rsplit("}", 1)[-1] != "c"
                        ):
                            continue
                        ref = c.get("r")
                        if ref:
                            cr, cc = _parse_cell_ref_1based(ref)
                            if cr is not None and cc is not None:
                                cell_r, cell_c = cr, cc
                                col_num = cc
                            else:
                                col_num += 1
                                cell_r, cell_c = row_num, col_num
                        else:
                            col_num += 1
                            cell_r, cell_c = row_num, col_num
                        s_val = _fast_int(c.get("s"))
                        ins.add_cell(cell_r, cell_c, _cell_has_value(c, v_tag, is_tag), s_val)
                    _clear_element(node)
                else:
                    ref_m = _attr_local(node, "ref")
                    if ref_m is not None:
                        ins.add_merge(ref_m)
                    _clear_element(node)
    except Exception:
        return blank
    return ins.result(name)


def _read_xlsx_sheet_blocks(
    book: Any,
    index: int,
    *,
    path: str,
    col_names: bool = True,
    col_types: str | None = None,
    skip: int = 0,
    n_max: float = math.inf,
    name_repair: str = "unique",
) -> pd.DataFrame:
    """Stream-read a large ``.xlsx`` sheet in blocks with bounded memory.

    Produces the exact same DataFrame as ``_files_readers.read_excel()`` (same
    extent, header row, ``guess_max`` type inference, coercions and name repair),
    and caches formatting inspection facts when doing a full read (``skip=0``,
    ``n_max=inf``).
    """
    from lxml import etree

    from metacheck.datacheck._files_readers import (
        CELL_BLANK,
        CELL_DATE,
        CELL_LOGICAL,
        CELL_NUMERIC,
        CELL_TEXT,
        _atoi,
        _col_ref,
        _local,
        _trim,
        check_sheet_size,
        vec_as_names_unique,
    )
    from metacheck.datacheck._files_time import posixct_series

    if index >= len(book.sheet_names):
        raise ValueError(
            f"Can't retrieve sheet in position {index + 1}, only "
            f"{len(book.sheet_names)} sheet(s) found."
        )
    target = book.targets.get(book.sheet_ids[index] or "")
    if target is None:
        raise ValueError(f"`{book.sheet_ids[index]}` not found")

    n_read = n_max + 1 if col_names else n_max
    if n_read == 0:
        return pd.DataFrame()

    sheet_name = book.sheet_names[index]
    also_inspect = (
        skip == 0 and not math.isfinite(n_max) and _file_facts_get(path, sheet_name) is None
    )
    inspector: _XlsxInspector | None = None
    if also_inspect:
        from metacheck.modules._data_check import dv_excel_colored_styles

        styles_part = book.parts.get("styles")
        styles_bytes = None
        if styles_part and styles_part in book.zf.namelist():
            try:
                styles_bytes = book.zf.read(styles_part)
            except Exception:
                styles_bytes = None
        inspector = _XlsxInspector(dv_excel_colored_styles(styles_bytes))

    guess_max = int(min(1000, n_max)) if math.isfinite(n_max) else 1000
    min_row = skip
    max_row = -1 if not math.isfinite(n_read) else int(skip + n_read - 1)
    needs_check = max_row >= 0

    first_row: int | None = None
    base: int | None = None
    min_col: int | None = None
    max_col: int | None = None
    last_row: int = -1
    header_cells: dict[int, str | None] = {}

    # Phase 1 buffers only the first `guess_max` data rows; Phase 2 converts cells
    # directly into typed per-column sparse lists and releases _Cell objects at once.
    guessing = col_types != "text"
    guess_cells: list[Any] = []
    col_type_rank: dict[int, int] = {}
    types_map: dict[int, int] = {}
    col_rows: dict[int, list[int]] = {}
    col_vals: dict[int, list[Any]] = {}

    def _emit_cell(cell: Any, col_t: int) -> None:
        assert base is not None
        off = cell.row - base
        if col_t == CELL_LOGICAL:
            val: Any = cell.as_logical(False)
        elif col_t == CELL_DATE:
            val = cell.as_date(False, book.is1904)
        elif col_t == CELL_NUMERIC:
            val = cell.as_double(False)
        else:
            val = cell.as_text(False)
        if val is None:
            return
        rows_lst = col_rows.get(cell.col)
        if rows_lst is None:
            col_rows[cell.col] = [off]
            col_vals[cell.col] = [val]
        else:
            rows_lst.append(off)
            col_vals[cell.col].append(val)

    def _finish_guessing() -> None:
        nonlocal guessing, guess_cells
        if not guessing:
            return
        guessing = False
        for c_idx, rank in col_type_rank.items():
            types_map[c_idx] = CELL_LOGICAL if rank in (0, CELL_BLANK) else rank
        for cell in guess_cells:
            _emit_cell(cell, types_map.get(cell.col, CELL_LOGICAL))
        guess_cells = []

    c_tag: str | None = None
    v_tag: str | None = None
    is_tag: str | None = None
    row_tag: str | None = None
    stop_data = False

    with book.zf.open(target) as fh:
        i = 0
        for _event, node in etree.iterparse(
            fh,
            events=("end",),
            tag=("{*}row", "{*}mergeCell"),
            resolve_entities=False,
            huge_tree=True,
            no_network=True,
        ):
            tag = node.tag
            if row_tag is None and (tag == "row" or tag.endswith("}row")):
                ns = tag[:-3]
                row_tag = tag
                c_tag = ns + "c"
                v_tag = ns + "v"
                is_tag = ns + "is"
            if tag != row_tag and tag != "row" and not tag.endswith("}row"):
                if inspector is not None:
                    ref_m = _attr_local(node, "ref")
                    if ref_m is not None:
                        inspector.add_merge(ref_m)
                _clear_element(node)
                continue

            r_attr = node.get("r")
            if r_attr:
                i = int(r_attr) - 1 if r_attr.isascii() and r_attr.isdigit() else _atoi(r_attr) - 1
            j = 0
            for c in node:
                if c.tag != c_tag and _local(c.tag) != "c":
                    continue
                ref = c.get("r")
                cell_i, cell_j = i, j
                if ref:
                    cr, cc = _parse_cell_ref_1based(ref)
                    if cr is not None and cc is not None:
                        cell_i, cell_j = cr - 1, cc - 1
                        j = cell_j
                    else:
                        ri, cj = _col_ref(ref)
                        if ri >= 0 and cj >= 0:
                            cell_i, cell_j = ri, cj
                            j = cj
                if inspector is not None:
                    inspector.add_cell(
                        cell_i + 1,
                        cell_j + 1,
                        _cell_has_value(c, v_tag, is_tag),
                        _fast_int(c.get("s")),
                    )
                if not stop_data and len(c) and cell_i >= min_row:
                    if needs_check:
                        if cell_i > min_row:
                            max_row = cell_i + max_row - min_row
                            min_row = cell_i
                        needs_check = False
                    if max_row >= 0 and cell_i > max_row:
                        stop_data = True
                    else:
                        cell = book._cell(c, cell_i, cell_j, v_tag, is_tag)
                        if first_row is None:
                            first_row = cell.row
                            base = first_row + (1 if col_names else 0)
                        if min_col is None or cell.col < min_col:
                            min_col = cell.col
                        if max_col is None or cell.col > max_col:
                            max_col = cell.col
                        if cell.row > last_row:
                            last_row = cell.row
                        if col_names and cell.row == first_row:
                            header_cells[cell.col] = cell.as_text(False)
                        else:
                            assert base is not None
                            off = cell.row - base
                            if col_types == "text":
                                _emit_cell(cell, CELL_TEXT)
                            elif guessing:
                                if off >= guess_max:
                                    _finish_guessing()
                                    _emit_cell(cell, types_map.get(cell.col, CELL_LOGICAL))
                                else:
                                    prev_t = col_type_rank.get(cell.col, 0)
                                    if prev_t != CELL_TEXT and cell.kind > prev_t:
                                        col_type_rank[cell.col] = cell.kind
                                    guess_cells.append(cell)
                            else:
                                _emit_cell(cell, types_map.get(cell.col, CELL_LOGICAL))
                j += 1
            i += 1
            _clear_element(node)
            if stop_data and inspector is None:
                break

    if inspector is not None:
        _file_facts_put(path, sheet_name, inspector.result(sheet_name))

    if first_row is None or min_col is None or max_col is None:
        return pd.DataFrame()
    assert base is not None

    if guessing:
        _finish_guessing()
    written = len(header_cells) + sum(len(v) for v in col_vals.values())
    check_sheet_size(last_row - first_row + 1, max_col - min_col + 1, written)

    has_body = last_row >= base
    n = 0 if not has_body else last_row - base + 1

    series: list[pd.Series] = []
    for abs_col in range(min_col, max_col + 1):
        t = CELL_TEXT if col_types == "text" else types_map.get(abs_col, CELL_LOGICAL)
        rows_lst = col_rows.get(abs_col)
        vals_lst = col_vals.get(abs_col)
        if t == CELL_LOGICAL:
            col_arr: list[Any] = [None] * n
            if rows_lst and vals_lst:
                for off, v in zip(rows_lst, vals_lst, strict=True):
                    col_arr[off] = v
            series.append(pd.Series(col_arr, dtype="boolean"))
        elif t == CELL_NUMERIC:
            num_arr = [math.nan] * n
            if rows_lst and vals_lst:
                for off, v in zip(rows_lst, vals_lst, strict=True):
                    num_arr[off] = v
            series.append(pd.Series(num_arr, dtype="float64"))
        elif t == CELL_DATE:
            date_arr = [math.nan] * n
            if rows_lst and vals_lst:
                for off, v in zip(rows_lst, vals_lst, strict=True):
                    date_arr[off] = v
            series.append(posixct_series(date_arr))
        else:
            txt_arr: list[Any] = [None] * n
            if rows_lst and vals_lst:
                for off, v in zip(rows_lst, vals_lst, strict=True):
                    txt_arr[off] = v
            series.append(pd.Series(txt_arr, dtype=RAW_STRING))

    out = pd.DataFrame(dict(enumerate(series)))
    names = [
        header_cells.get(abs_col) if col_names else "" for abs_col in range(min_col, max_col + 1)
    ]
    trimmed = [None if nm is None else _trim(nm) for nm in names]
    final = (
        vec_as_names_unique(trimmed)
        if name_repair == "unique"
        else ["" if nm is None else nm for nm in trimmed]
    )
    out.columns = pd.Index(final, dtype=object)
    return out


def _read_excel_safe(
    path: str | os.PathLike[str],
    sheet: str | int | None = None,
    col_names: bool = True,
    col_types: str | None = None,
    skip: int = 0,
    n_max: float = math.inf,
    name_repair: str = "unique",
) -> pd.DataFrame:
    """Safe ``read_excel()`` using block streaming for large ``.xlsx`` sheets and
    the memory guard for large binary ``.xls`` files.

    Port of ``R/spreadsheet_blocks.R::.read_excel_safe()``.
    """
    from metacheck.datacheck._files_readers import (
        _open_excel_book,
        _sheet_index,
        _XlsxBook,
        read_excel,
    )

    path_str = str(path)
    if path_str.lower().endswith(".xls") and _memory_guard_needed(path_str):
        return _run_memory_guarded(
            read_excel,
            (path_str,),
            {
                "sheet": sheet,
                "col_names": col_names,
                "col_types": col_types,
                "skip": skip,
                "n_max": n_max,
                "name_repair": name_repair,
            },
            what=os.path.basename(path_str),
        )
    if not path_str.lower().endswith(".xlsx"):
        return read_excel(
            path_str,
            sheet=sheet,
            col_names=col_names,
            col_types=col_types,
            skip=skip,
            n_max=n_max,
            name_repair=name_repair,
        )
    book, close_after = _open_excel_book(path_str)
    try:
        if isinstance(book, _XlsxBook):
            index = _sheet_index(book.sheet_names, sheet)
            target = book.targets.get(book.sheet_ids[index] or "")
            if target is not None and book.zf.getinfo(target).file_size > _xlsx_max_sheet_bytes():
                return _read_xlsx_sheet_blocks(
                    book,
                    index,
                    path=path_str,
                    col_names=col_names,
                    col_types=col_types,
                    skip=skip,
                    n_max=n_max,
                    name_repair=name_repair,
                )
    finally:
        if close_after and isinstance(book, _XlsxBook):
            book.close()
    return read_excel(
        path_str,
        sheet=sheet,
        col_names=col_names,
        col_types=col_types,
        skip=skip,
        n_max=n_max,
        name_repair=name_repair,
    )


def _excel_sheets_raw(path: str) -> list[str]:
    from metacheck.datacheck._files_readers import _open_excel_book, _XlsBook, _XlsxBook

    book, close_after = _open_excel_book(path)
    try:
        return [str(s) for s in book.sheet_names]
    finally:
        if close_after:
            if isinstance(book, _XlsxBook):
                book.close()
            elif isinstance(book, _XlsBook):
                book.book.release_resources()


def _excel_sheets_safe(path: str | os.PathLike[str]) -> list[str]:
    """Sheet names of an ``.xlsx`` or ``.xls`` workbook (memory-guarded for large ``.xls``).

    Port of ``R/spreadsheet_blocks.R::.excel_sheets_safe()``.
    """
    path_str = str(path)
    if path_str.lower().endswith(".xls") and _memory_guard_needed(path_str):
        return _run_memory_guarded(_excel_sheets_raw, (path_str,), what=os.path.basename(path_str))
    return _excel_sheets_raw(path_str)


# -----------------------------------------------------------------------------
# OpenDocument (.ods / .fods) streaming reading and inspection
# -----------------------------------------------------------------------------


def _ods_xml_size(path: str | os.PathLike[str]) -> float | None:
    """Uncompressed size of an OpenDocument spreadsheet's XML, or ``None``.

    Port of ``R/spreadsheet_blocks.R::.ods_xml_size()``.
    """
    path_str = str(path)
    if path_str.lower().endswith(".fods"):
        try:
            return float(os.path.getsize(path_str))
        except OSError:
            return None
    try:
        with zipfile.ZipFile(path_str) as zf:
            for info in zf.infolist():
                if info.filename.replace("\\", "/") == "content.xml":
                    return float(info.file_size)
    except Exception:
        return None
    return None


@contextlib.contextmanager
def _ods_open_xml(path: str) -> Iterator[Any]:
    if path.lower().endswith(".fods"):
        with open(path, "rb") as fh:
            yield fh
    else:
        with zipfile.ZipFile(path) as zf:
            names = {n.replace("\\", "/"): n for n in zf.namelist()}
            if "content.xml" not in names:
                raise ValueError(f"{path} is not a correct ODS file")
            with zf.open(names["content.xml"]) as fh:
                yield fh


def _ods_sheets_safe(path: str | os.PathLike[str]) -> list[str]:
    """Sheet names of an ``.ods`` / ``.fods`` workbook using streaming XML parsing.

    Port of ``R/spreadsheet_blocks.R::.ods_sheets_safe()``.
    """
    from lxml import etree

    path_str = str(path)
    table_tag = f"{{{_TABLE_NS}}}table"
    row_tag = f"{{{_TABLE_NS}}}table-row"
    name_attr = f"{{{_TABLE_NS}}}name"
    sheet_names: list[str] = []
    depth_in_spreadsheet = 0
    spreadsheet_tag = f"{{{_OFFICE_NS}}}spreadsheet"

    with _ods_open_xml(path_str) as fh:
        for ev, node in etree.iterparse(
            fh,
            events=("start", "end"),
            tag=(spreadsheet_tag, table_tag, row_tag),
            resolve_entities=False,
            huge_tree=True,
            no_network=True,
        ):
            tag = node.tag
            if tag == spreadsheet_tag:
                depth_in_spreadsheet += 1 if ev == "start" else -1
            elif tag == table_tag:
                if ev == "start" and depth_in_spreadsheet > 0:
                    parent = node.getparent()
                    if parent is not None and parent.tag == spreadsheet_tag:
                        sheet_names.append(node.get(name_attr) or "")
                elif ev == "end":
                    _clear_element(node)
            elif ev == "end":
                _clear_element(node)
    return sheet_names


def _ods_stream_strings(
    path: str,
    start_row: int,
    stop_row: int,
    sheet_arg: str | int | None = None,
) -> list[list[str]]:
    """Streaming equivalent of ``_files_readers._ods_strings()`` with O(1) XML memory."""
    from lxml import etree

    from metacheck.datacheck._files_readers import (
        _has_content,
        _local,
        _ods_cell_value_measured,
        check_repeated_text,
        check_sheet_size,
    )

    spreadsheet_tag = f"{{{_OFFICE_NS}}}spreadsheet"
    table_tag = f"{{{_TABLE_NS}}}table"
    row_tag = f"{{{_TABLE_NS}}}table-row"
    name_attr = f"{{{_TABLE_NS}}}name"
    rep_r_attr = f"{{{_TABLE_NS}}}number-rows-repeated"
    rep_c_attr = f"{{{_TABLE_NS}}}number-columns-repeated"

    start_row = max(start_row, 1)
    want_idx = (
        0 if sheet_arg is None else (int(sheet_arg) - 1 if isinstance(sheet_arg, int) else None)
    )
    want_name = sheet_arg if isinstance(sheet_arg, str) else None
    if want_idx is not None and want_idx < 0:
        raise ValueError("`sheet` is out of range")

    sheet_count = 0
    found_sheet = False
    in_target = False
    in_spreadsheet = False
    rows: list[list[str]] = []
    cur_row = 1
    first_row_seen = False
    width = written = 0
    text = repeated = 0

    with _ods_open_xml(path) as fh:
        for ev, node in etree.iterparse(
            fh,
            events=("start", "end"),
            tag=(spreadsheet_tag, table_tag, row_tag),
            resolve_entities=False,
            huge_tree=True,
            no_network=True,
        ):
            tag = node.tag
            if tag == spreadsheet_tag:
                in_spreadsheet = ev == "start"
                continue
            if tag == table_tag:
                if ev == "start" and in_spreadsheet:
                    parent = node.getparent()
                    if parent is not None and parent.tag == spreadsheet_tag:
                        nm = node.get(name_attr) or ""
                        if (want_idx is not None and sheet_count == want_idx) or (
                            want_name is not None and nm == want_name
                        ):
                            in_target = True
                            found_sheet = True
                        sheet_count += 1
                elif ev == "end":
                    _clear_element(node)
                    if in_target:
                        break
                continue
            # table-row
            if ev == "end":
                if in_target:
                    if stop_row >= 1 and cur_row > stop_row:
                        _clear_element(node)
                        continue
                    if not first_row_seen:
                        first_row_seen = True
                        if not any(_local(c.tag) == "table-cell" for c in node):
                            in_target = False
                            _clear_element(node)
                            continue
                    rep = max(0, int(node.get(rep_r_attr, "1")))
                    if rep == 0:
                        _clear_element(node)
                        continue
                    if not any(len(c) for c in node):
                        cur_row += rep
                        _clear_element(node)
                        continue
                    cell_children = [
                        c for c in node if _local(c.tag) in ("table-cell", "covered-table-cell")
                    ]
                    last_filled = max(
                        (idx for idx, c in enumerate(cell_children) if _has_content(c)),
                        default=-1,
                    )
                    lo = max(cur_row, start_row)
                    hi = cur_row + rep - 1
                    if stop_row >= 1:
                        hi = min(hi, stop_row)
                    if last_filled < 0 or lo > hi:
                        cur_row += rep
                    else:
                        # Compute cell text once for the <table-row>, then reuse across rep.
                        need = hi - start_row + 1
                        check_sheet_size(need, max(width, 1), written)
                        cells_txt: list[str] = []
                        row_text = 0
                        for cell in cell_children[: last_filled + 1]:
                            crep = max(0, int(cell.get(rep_c_attr, "1")))
                            if crep == 0:
                                continue
                            filled = _has_content(cell)
                            written += filled
                            check_sheet_size(1, len(cells_txt) + crep, written)
                            val, raw_len = _ods_cell_value_measured(cell)
                            text += raw_len
                            row_text += len(val) * crep
                            check_repeated_text(repeated + row_text, text)
                            cells_txt.extend([val] * crep)
                        if cells_txt:
                            width = max(width, len(cells_txt))
                            check_sheet_size(need, width, written)
                            repeated += row_text * (hi - lo + 1)
                            check_repeated_text(repeated, text)
                            if len(rows) < need:
                                rows.extend([[] for _ in range(need - len(rows))])
                            for r_idx in range(lo, hi + 1):
                                rows[r_idx - start_row] = list(cells_txt)
                        cur_row += rep
                _clear_element(node)

    if not found_sheet:
        if sheet_count == 0:
            return []
        if want_name is not None:
            raise ValueError(f"Sheet '{want_name}' not found")
        raise ValueError("`sheet` is out of range")

    if not rows:
        return []
    last_non_empty = -1
    for idx, r in enumerate(rows):
        if r:
            last_non_empty = idx
    if last_non_empty < 0:
        return []
    rows = rows[: last_non_empty + 1]
    if width == 0:
        return []
    return [r + [""] * (width - len(r)) for r in rows]


def _read_ods_safe(
    path: str | os.PathLike[str],
    sheet: str | int | None = 1,
    col_names: bool = True,
    col_types: Any = None,
    skip: int = 0,
    n_max: float = math.inf,
    name_repair: str = "unique",
) -> pd.DataFrame:
    """Streaming ``read_ods()`` for ``.ods`` and ``.fods`` files of any size.

    Port of ``R/spreadsheet_blocks.R::.read_ods_safe()``.
    """
    from metacheck.datacheck._files_readers import _minty_convert, vec_as_names_unique

    path_str = str(path)
    stop_row = -1 if not math.isfinite(n_max) else int(n_max) + 1
    grid = _ods_stream_strings(path_str, skip + 1, stop_row, sheet)
    if not grid:
        return pd.DataFrame()
    if len(grid) == 1 and col_names:
        names = list(grid[0])
        final = vec_as_names_unique(names) if name_repair == "unique" else names
        final = [s.strip() for s in final]
        if name_repair == "unique":
            final = vec_as_names_unique(final)
        out = pd.DataFrame({j: pd.Series([], dtype=RAW_STRING) for j in range(len(final))})
        out.columns = pd.Index(final, dtype=object)
        return out
    header = grid[0] if col_names else [""] * len(grid[0])
    data = grid[1:] if col_names else grid
    names = vec_as_names_unique(header) if name_repair == "unique" else list(header)
    cols = [[r[j] for r in data] for j in range(len(header))]
    na_col_types = col_types is not None and (
        col_types is pd.NA or (isinstance(col_types, float) and math.isnan(col_types))
    )
    if na_col_types or not data:
        series = [pd.Series(c, dtype=RAW_STRING) for c in cols]
    else:
        guess_max = int(min(1000, n_max)) if math.isfinite(n_max) else 1000
        series = [_minty_convert(c, guess_max) for c in cols]
    names = [s.strip() for s in names]
    if name_repair == "unique":
        names = vec_as_names_unique(names)
    out = pd.DataFrame(dict(enumerate(series)))
    out.columns = pd.Index(names, dtype=object)
    return out


def _dv_ods_sheet_facts(
    rows_or_tbl: Any, colored: Sequence[str], offset: int = 0
) -> dict[str, Any]:
    """Extract block-combinable formatting facts from an ODS ``<table:table>`` or row list.

    Port of ``R/data_validate_helpers.R::.dv_ods_sheet_facts()``. Raises ``OutOfMemoryError``
    for a sheet with more columns than are read (``_files_readers.check_sheet_size()``).
    """
    from metacheck.datacheck._files_readers import check_sheet_size

    none: dict[str, Any] = {
        "color_cells": 0,
        "merges": [],
        "pop": [],
        "first_cols": [],
        "first_rep": 1,
        "body_cols": [],
        "max_col": 0,
    }
    if isinstance(rows_or_tbl, list | tuple):
        rows = list(rows_or_tbl)
    else:
        rows = rows_or_tbl.xpath("./*[local-name()='table-row']")
    if not rows:
        return none

    def int_attr(node: Any, name: str, default: int = 1) -> int:
        v = _fast_int(_attr_local(node, name))
        return default if v is None or v < 1 else v

    colored_set = set(colored)
    color_cells = 0
    merges: list[str] = []
    pop: list[tuple[int, int]] = []
    first_cols_set: set[int] = set()
    first_rep = 1
    body_cols_set: set[int] = set()
    max_col = 0
    has_first = False
    written = 0
    r = offset

    for row in rows:
        rep_r = int_attr(row, "number-rows-repeated")
        row_pop_cols: list[int] = []
        cc = 0
        for cell in row:
            tag = cell.tag if isinstance(cell.tag, str) else ""
            loc = tag.rsplit("}", 1)[-1]
            if loc not in ("table-cell", "covered-table-cell"):
                continue
            rep_c = int_attr(cell, "number-columns-repeated")
            vt = _attr_local(cell, "value-type")
            txt = "".join(cell.itertext()).strip(" \t\r\n")
            populated = (vt is not None and vt != "") or txt != ""
            span_c = rep_c if populated else min(rep_c, 1024)
            if populated:
                written += 1
                check_sheet_size(1, cc + span_c, written)
                row_pop_cols.extend(range(cc + 1, cc + span_c + 1))
                if cc + span_c > max_col:
                    max_col = cc + span_c
            sn = _attr_local(cell, "style-name")
            if sn is not None and sn in colored_set:
                color_cells += span_c * rep_r
            sc = _fast_int(_attr_local(cell, "number-columns-spanned")) or 1
            sr = _fast_int(_attr_local(cell, "number-rows-spanned")) or 1
            if sc > 1 or sr > 1:
                merges.append(
                    f"{_xlsx_col_letters(cc + 1)}{r + 1:d}:{_xlsx_col_letters(cc + sc)}{r + sr:d}"
                )
            cc += span_c
        if row_pop_cols:
            pop.append((r, rep_r))
            if not has_first:
                has_first = True
                first_cols_set.update(row_pop_cols)
                first_rep = rep_r
            else:
                body_cols_set.update(row_pop_cols)
        r += rep_r

    return {
        "color_cells": color_cells,
        "merges": merges,
        "pop": pop,
        "first_cols": sorted(first_cols_set),
        "first_rep": first_rep,
        "body_cols": sorted(body_cols_set),
        "max_col": max_col,
    }


def _dv_ods_facts_combine(facts: Sequence[dict[str, Any]], name: str) -> dict[str, Any]:
    """Combine block-level ODS facts into a single sheet inspection result.

    Port of ``R/data_validate_helpers.R::.dv_ods_facts_combine()``.
    """
    color_cells = sum(int(f["color_cells"]) for f in facts)
    merges: list[str] = []
    for f in facts:
        merges.extend(f["merges"])
    empty_rows = 0
    empty_cols = 0
    with_pop = [f for f in facts if f["pop"]]
    if with_pop:
        pop_all: list[tuple[int, int]] = []
        for f in with_pop:
            pop_all.extend(f["pop"])
        n_pop = sum(n for _, n in pop_all)
        if n_pop > 1:
            last_start, last_n = pop_all[-1]
            first_start = pop_all[0][0]
            empty_rows = int((last_start + last_n) - first_start - n_pop)
        f1 = with_pop[0]
        hdr_cols = set(f1["first_cols"])
        body_cols = set(f1["body_cols"])
        if f1["first_rep"] > 1:
            body_cols.update(hdr_cols)
        for f in with_pop[1:]:
            body_cols.update(f["first_cols"])
            body_cols.update(f["body_cols"])
        max_c = max(int(f["max_col"]) for f in with_pop)
        all_cols = set(range(1, max_c + 1))
        empty_cols = len((all_cols - hdr_cols) | (hdr_cols - body_cols))
    return {
        "name": name,
        "color_cells": int(color_cells),
        "merges": merges,
        "empty_rows": int(empty_rows),
        "empty_cols": int(empty_cols),
    }


def _ods_inspect_blocks(
    path: str | os.PathLike[str], block_rows: int = 500
) -> dict[str, Any] | None:
    """Stream-inspect every sheet of an ``.ods`` / ``.fods`` workbook in row blocks.

    Port of ``R/spreadsheet_blocks.R::.ods_inspect_blocks()``.
    """
    from lxml import etree

    path_str = str(path)
    style_tag = f"{{{_STYLE_NS}}}style"
    spreadsheet_tag = f"{{{_OFFICE_NS}}}spreadsheet"
    table_tag = f"{{{_TABLE_NS}}}table"
    row_tag = f"{{{_TABLE_NS}}}table-row"
    rep_r_attr = f"{{{_TABLE_NS}}}number-rows-repeated"

    colored: list[str] = []
    sheets: list[dict[str, Any]] = []
    in_spreadsheet = False
    cur_name: str | None = None
    cur_facts: list[dict[str, Any]] = []
    cur_offset = 0
    pending_rows: list[Any] = []
    sheet_idx = 0

    def flush() -> None:
        nonlocal cur_offset, pending_rows
        if not pending_rows:
            return
        cur_facts.append(_dv_ods_sheet_facts(pending_rows, colored, cur_offset))
        for rnode in pending_rows:
            rep = _fast_int(rnode.get(rep_r_attr))
            cur_offset += rep if (rep is not None and rep >= 1) else 1
            _clear_element(rnode)
        pending_rows = []

    try:
        with _ods_open_xml(path_str) as fh:
            for ev, node in etree.iterparse(
                fh,
                events=("start", "end"),
                tag=(style_tag, spreadsheet_tag, table_tag, row_tag),
                resolve_entities=False,
                huge_tree=True,
                no_network=True,
            ):
                tag = node.tag
                if tag == style_tag and ev == "end":
                    if _attr_local(node, "family") == "table-cell":
                        nm = _attr_local(node, "name")
                        if nm:
                            for ch in node:
                                cloc = ch.tag.rsplit("}", 1)[-1] if isinstance(ch.tag, str) else ""
                                if cloc == "table-cell-properties":
                                    bg = _attr_local(ch, "background-color")
                                    if bg and bg.lower() not in (
                                        "transparent",
                                        "none",
                                        "#ffffff",
                                        "#fff",
                                        "#000000",
                                        "#000",
                                    ):
                                        colored.append(nm)
                                    break
                    _clear_element(node)
                elif tag == spreadsheet_tag:
                    in_spreadsheet = ev == "start"
                elif tag == table_tag:
                    if ev == "start" and in_spreadsheet:
                        parent = node.getparent()
                        if parent is not None and parent.tag == spreadsheet_tag:
                            sheet_idx += 1
                            nm_t = _attr_local(node, "name")
                            cur_name = nm_t if nm_t else f"Sheet{sheet_idx}"
                            cur_facts = []
                            cur_offset = 0
                            pending_rows = []
                    elif ev == "end" and cur_name is not None:
                        flush()
                        sheets.append(_dv_ods_facts_combine(cur_facts, cur_name))
                        cur_name = None
                        _clear_element(node)
                elif tag == row_tag and ev == "end":
                    if cur_name is not None:
                        pending_rows.append(node)
                        if len(pending_rows) >= block_rows:
                            flush()
                    else:
                        _clear_element(node)
    except Exception:
        return None
    return {"sheets": sheets}
