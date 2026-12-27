"""Tests for upstream metacheck #825 (spreadsheet blocks, single-pass reading, memory guard).

Ports of ``upstream/metacheck/tests/testthat/test-spreadsheet-blocks.R``:
- Large ``.xlsx`` reading in blocks across all argument combinations, bare XML without ``r=``
  attributes, and empty text cells ``<c t="s"/>``
- Large ``.ods`` and ``.fods`` streaming reading and block-wise formatting inspection
- Streaming ``.xlsx`` formatting inspection and single-pass facts caching
- Scan caching for ``dv_spreadsheet_offset_header()``
- Memory guard (``_run_memory_guarded``, cgroup v1/v2 limits, ``metacheck.memory_guard_mb``,
  ``metacheck.memory_reserve_gb``, ``memory_stopped`` reporting in ``data_check``, and
  end-to-end equivalence under a watched child process)
"""

from __future__ import annotations

import math
import os
import re
import shutil
import signal
import threading
import time
import warnings
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from metacheck.datacheck import _memory_guard as mg
from metacheck.datacheck._files_readers import read_excel, read_ods
from metacheck.datacheck._read_file import _file_facts_get, _file_scan_get
from metacheck.datacheck._spreadsheet_blocks import (
    _excel_sheets_safe,
    _ods_inspect_blocks,
    _ods_sheets_safe,
    _read_excel_safe,
    _read_ods_safe,
)
from metacheck.datacheck.files import data_read_head
from metacheck.modules import _data_check as h
from metacheck.utils import local_options

from .test_data_check import _write_csv, report_text, run_local

_FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _make_block_xlsx(path: Path) -> Path:
    openpyxl = pytest.importorskip("openpyxl")
    rng = np.random.default_rng(1)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    def add_sheet(
        name: str, n: int, k: int, lead_rows: int = 0, lead_cols: int = 0, gaps: bool = True
    ) -> None:
        ws = wb.create_sheet(name)
        headers = [f"v{j}" for j in range(1, k)] + [""]
        for j, hdr in enumerate(headers, 1 + lead_cols):
            ws.cell(row=1 + lead_rows, column=j, value=hdr)
        gap_rows = set(rng.choice(n, max(1, n // 50), replace=False).tolist()) if gaps else set()
        for r in range(n):
            row_num = 2 + lead_rows + r
            if r in gap_rows:
                continue
            for j in range(k):
                if gaps and j == min(2, k - 1) and r < min(n, 1200):
                    continue
                mod = (j + 1) % 5
                if mod == 0:
                    val: Any = float(round(rng.normal(), 3))
                elif mod == 1:
                    val = str(rng.choice(["a", "b", "c d"])) if rng.random() > 0.2 else None
                elif mod == 2:
                    val = bool(rng.integers(0, 2))
                elif mod == 3:
                    val = int(rng.integers(1, 51))
                else:
                    val = "late text" if (n > 1100 and r >= 1100) else str(int(rng.integers(1, 51)))
                ws.cell(row=row_num, column=1 + lead_cols + j, value=val)
        ws.cell(row=n + lead_rows + 5, column=k + 3, value="far")

    add_sheet("plain", 300, 6, gaps=False)
    add_sheet("gaps", 1500, 8, lead_rows=2, lead_cols=1)
    add_sheet("wide", 40, 40, lead_rows=1)
    add_sheet("late_types", 2500, 5)

    ws_num = wb.create_sheet("numbers")
    for r in [3, 4, 5, 8, 9, 10, 11, 12, 13, 14]:
        ws_num.cell(row=r, column=1, value=r)

    wb.save(path)
    return path


def _write_ods_or_fods(path: Path, sheets: dict[str, pd.DataFrame], *, flat: bool = False) -> Path:
    from xml.sax.saxutils import escape

    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
        'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" office:version="1.2">',
        "<office:automatic-styles/>",
        "<office:body><office:spreadsheet>",
    ]
    for nm, df in sheets.items():
        parts.append(f'<table:table table:name="{escape(nm)}">')
        # header row
        parts.append("<table:table-row>")
        for col in df.columns:
            parts.append(
                f'<table:table-cell office:value-type="string"><text:p>{escape(str(col))}</text:p></table:table-cell>'
            )
        parts.append("</table:table-row>")
        for row in df.itertuples(index=False, name=None):
            parts.append("<table:table-row>")
            for v in row:
                if v is None or (isinstance(v, float) and math.isnan(v)) or pd.isna(v):
                    parts.append("<table:table-cell/>")
                elif isinstance(v, bool):
                    sv = "TRUE" if v else "FALSE"
                    parts.append(
                        f'<table:table-cell office:value-type="string"><text:p>{sv}</text:p></table:table-cell>'
                    )
                elif isinstance(v, int | float | np.integer | np.floating):
                    parts.append(
                        f'<table:table-cell office:value-type="float" office:value="{v}"><text:p>{v}</text:p></table:table-cell>'
                    )
                else:
                    parts.append(
                        f'<table:table-cell office:value-type="string"><text:p>{escape(str(v))}</text:p></table:table-cell>'
                    )
            parts.append("</table:table-row>")
        parts.append("</table:table>")
    parts.append("</office:spreadsheet></office:body></office:document-content>")
    xml_bytes = "".join(parts).encode("utf-8")
    if flat:
        path.write_bytes(xml_bytes)
    else:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
            zf.writestr("content.xml", xml_bytes)
    return path


_BLOCK_ARGS: list[dict[str, Any]] = [
    {},
    {"n_max": 5},
    {"n_max": 1050},
    {"skip": 3},
    {"skip": 3, "n_max": 20},
    {"col_names": False},
    {"col_names": False, "n_max": 10, "col_types": "text"},
    {"skip": 1, "col_names": False},
    {"col_types": "text"},
    {"skip": 100000},
    *[
        {"col_names": cn, "skip": sk, "n_max": n}
        for cn in (True, False)
        for sk in range(6)
        for n in (1, 2, 4)
    ],
]


def test_large_xlsx_sheet_read_in_blocks_matches_whole_read(tmp_path: Path) -> None:
    path = _make_block_xlsx(tmp_path / "t.xlsx")
    with local_options({"metacheck.xlsx_max_sheet_mb": 0.004}):
        assert _excel_sheets_safe(path) == ["plain", "gaps", "wide", "late_types", "numbers"]
        for sh in ("plain", "gaps", "wide", "late_types", "numbers"):
            for kw in _BLOCK_ARGS:
                whole = read_excel(path, sheet=sh, **kw)
                blocks = _read_excel_safe(path, sheet=sh, **kw)
                pd.testing.assert_frame_equal(blocks, whole, check_exact=False)
        pd.testing.assert_frame_equal(_read_excel_safe(path, sheet=2), read_excel(path, sheet=2))
        pd.testing.assert_frame_equal(_read_excel_safe(path), read_excel(path))
        in_blocks = data_read_head(path, n_rows=math.inf, sheet="late_types")
    assert in_blocks is not None
    with local_options({"metacheck.xlsx_max_sheet_mb": 25}):
        whole_head = data_read_head(path, n_rows=math.inf, sheet="late_types")
    assert whole_head is not None
    pd.testing.assert_frame_equal(whole_head, in_blocks)
    assert len(in_blocks) == 2504


def test_xlsx_without_r_attrs_and_with_empty_text_cells(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    src = tmp_path / "src.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["id", "v"])
    for i in range(1, 401):
        ws.append([i, "a" if i % 2 else "b"])
    wb.save(src)

    bare = tmp_path / "bare.xlsx"
    bad = tmp_path / "bad.xlsx"
    with (
        zipfile.ZipFile(src) as zin,
        zipfile.ZipFile(bare, "w") as zbare,
        zipfile.ZipFile(bad, "w") as zbad,
    ):
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                txt = raw.decode("utf-8")
                zbare.writestr(item.filename, re.sub(r' r="[A-Z]*[0-9]+"', "", txt).encode("utf-8"))
                zbad.writestr(
                    item.filename,
                    txt.replace("</row>", '<c r="C0" t="s"/></row>').encode("utf-8"),
                )
            else:
                zbare.writestr(item.filename, raw)
                zbad.writestr(item.filename, raw)

    with local_options({"metacheck.xlsx_max_sheet_mb": 0.004}):
        for kw in _BLOCK_ARGS[:10]:
            pd.testing.assert_frame_equal(_read_excel_safe(bare, **kw), read_excel(bare, **kw))
        df_bad = _read_excel_safe(bad)
        assert df_bad.shape == (400, 2)
        assert df_bad["id"].tolist() == [float(i) for i in range(1, 401)]


def test_large_ods_and_fods_read_and_inspected_in_blocks(tmp_path: Path) -> None:
    rng = np.random.default_rng(3)
    df1 = pd.DataFrame(
        {
            "id": list(range(1, 301)),
            "x": np.round(rng.normal(size=300), 2),
            "g": rng.choice(["a", "b", "c"], size=300),
        }
    )
    df2 = df1.copy()
    df2.loc[10, :] = np.nan
    df2.loc[150, :] = np.nan

    ods = _write_ods_or_fods(tmp_path / "t.ods", {"plain": df1, "gaps": df2}, flat=False)
    fods = _write_ods_or_fods(tmp_path / "t.fods", {"plain": df1}, flat=True)

    whole_ods_insp = h.dv_ods_inspect(ods)
    assert whole_ods_insp is not None
    with local_options({"metacheck.xlsx_max_sheet_mb": 0.004}):
        assert _ods_sheets_safe(ods) == ["plain", "gaps"]
        for sh in ("plain", "gaps", 2):
            for kw in _BLOCK_ARGS[:10]:
                kw2 = dict(kw)
                if "col_types" in kw2:
                    kw2["col_types"] = math.nan
                pd.testing.assert_frame_equal(
                    _read_ods_safe(ods, sheet=sh, **kw2),
                    read_ods(ods, sheet=sh, **kw2),
                )
        for kw in _BLOCK_ARGS[:10]:
            kw2 = dict(kw)
            if "col_types" in kw2:
                kw2["col_types"] = math.nan
            pd.testing.assert_frame_equal(_read_ods_safe(fods, **kw2), read_ods(fods, **kw2))

        blocks_insp = h.dv_ods_inspect(ods)
        assert blocks_insp == whole_ods_insp
        assert _ods_inspect_blocks(ods, block_rows=50) == whole_ods_insp
        assert [s["name"] for s in blocks_insp["sheets"]] == ["plain", "gaps"]
        assert blocks_insp["sheets"][1]["empty_rows"] == 2


def test_xlsx_inspected_in_pieces_and_cached_during_block_read(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from openpyxl.styles import PatternFill

    path = tmp_path / "colours.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "data"
    ws.append(["id", "v", "e"])
    for r in range(1, 1001):
        if r == 501:
            ws.append([None, None, None])
        else:
            ws.append([r, 1, None])
    ws.merge_cells("E995:F995")
    ws.cell(row=995, column=5, value="note")
    yellow = PatternFill(start_color="FFFFFF00", end_color="FFFFFF00", fill_type="solid")
    for rr in range(998, 1002):
        ws.cell(row=rr, column=2).fill = yellow
    wb.save(path)

    whole = h.dv_excel_inspect(path)
    assert whole is not None
    assert _file_facts_get(path, "data") is None
    with local_options({"metacheck.xlsx_max_sheet_mb": 0.004}):
        _read_excel_safe(path)
        assert _file_facts_get(path, "data") == whole["sheets"][0]
        assert h.dv_excel_inspect(path) == whole
    s = whole["sheets"][0]
    assert s["color_cells"] == 4
    assert s["merges"] == ["E995:F995"]
    assert s["empty_rows"] == 1
    assert s["empty_cols"] >= 1


def test_data_check_reads_large_xlsx_sheet_whole_in_blocks(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    d = tmp_path / "repo"
    (d / "data").mkdir(parents=True)
    rng = np.random.default_rng(5)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["participant_id", "rt", "age"])
    for i in range(1, 3001):
        ws.append([i, float(round(rng.normal(600, 80))), int(rng.integers(18, 61))])
    wb.save(d / "data" / "trials.xlsx")

    whole = run_local(d)
    with local_options({"metacheck.xlsx_max_sheet_mb": 0.02}):
        mo = run_local(d)
    trials = mo.table[mo.table["source_file"].str.contains("trials")].reset_index(drop=True)
    whole_trials = whole.table[whole.table["source_file"].str.contains("trials")].reset_index(
        drop=True
    )
    assert (trials["n"] == 3000).all()
    cols = [c for c in trials.columns if c != "paper_id"]
    pd.testing.assert_frame_equal(trials[cols], whole_trials[cols])


def test_data_validate_uses_cached_first_rows_from_data_read_head(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    f = tmp_path / "banner.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "s"
    ws.cell(row=1, column=1, value="Study 1 results")
    ws.cell(row=3, column=1, value="id")
    ws.cell(row=3, column=2, value="score")
    ws.cell(row=3, column=3, value="group")
    for r in range(1, 31):
        ws.cell(row=3 + r, column=1, value=r)
        ws.cell(row=3 + r, column=2, value=float(r) * 1.25)
        ws.cell(row=3 + r, column=3, value="a" if r % 2 else "b")
    wb.save(f)

    fresh = h.dv_spreadsheet_offset_header(f)
    assert fresh is not None
    assert _file_scan_get(f, 1) is None
    data_read_head(f, n_rows=math.inf)
    assert _file_scan_get(f, 1) is not None
    assert h.dv_spreadsheet_offset_header(f) == fresh


_XLSX_PARTS = {
    "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="xml" ContentType="application/xml"/></Types>',
    "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
    "xl/workbook.xml": '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
    '<sheet name="s" sheetId="1" r:id="rId1"/></sheets></workbook>',
    "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
    '2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
    'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
}


def _write_huge_sheet(path: Path, kind: str) -> Path:
    """A file of about 1 kB whose sheet is a little over a limit (a sheet as large as a file
    can claim would take all memory of the computer, should the limit not hold)."""
    if kind == "far cell":  # 60 columns by 2**20 rows, two cells written
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, text in _XLSX_PARTS.items():
                zf.writestr(name, text)
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row r="1"><c r="A1"><v>1</v></c></row>'
                '<row r="1048576"><c r="BH1048576"><v>1</v></c></row></sheetData></worksheet>',
            )
        return path
    rows, columns, text = {
        "rows": (2**20 + 1, 2, "x"),
        "columns": (1, 2**14 + 1, "x"),
        "cells": (2**20, 60, "x"),
        "text": (2, 6000, "x" * 1000),
    }[kind]
    xml = (
        '<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body>'
        f'<office:spreadsheet><table:table table:name="s">'
        f'<table:table-row table:number-rows-repeated="{rows}">'
        f'<table:table-cell table:number-columns-repeated="{columns}" office:value-type="string">'
        f"<text:p>{text}</text:p></table:table-cell></table:table-row></table:table>"
        "</office:spreadsheet></office:body></office:document>"
    )
    if path.suffix == ".fods":
        path.write_text(xml, encoding="utf-8")
    else:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("content.xml", xml)
    return path


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("s.xlsx", "far cell"),
        ("s.ods", "rows"),
        ("s.fods", "rows"),
        ("s.fods", "columns"),
        ("s.fods", "cells"),
        ("s.fods", "text"),
    ],
)
def test_a_small_file_with_a_huge_sheet_is_not_read(tmp_path: Path, name: str, kind: str) -> None:
    f = _write_huge_sheet(tmp_path / name, kind)
    assert f.stat().st_size < 2000
    whole = read_excel if name.endswith("xlsx") else read_ods
    with pytest.raises(mg.OutOfMemoryError, match="too large to read"):
        whole(f)
    with pytest.warns(mg.OutOfMemoryWarning, match="the sheet is too large to read"):
        assert data_read_head(f, n_rows=math.inf) is None
    if name.endswith("xlsx"):
        with (
            local_options({"metacheck.xlsx_max_sheet_mb": 1e-6}),  # read in blocks
            pytest.raises(mg.OutOfMemoryError, match="too large to read"),
        ):
            _read_excel_safe(f)
    elif kind == "columns":
        assert h.dv_ods_inspect(f) is None
        assert _ods_inspect_blocks(f) is None


@pytest.mark.parametrize("empty_cells", [1, 2])
def test_an_ods_that_ends_with_a_million_empty_rows_is_read(
    tmp_path: Path, empty_cells: int
) -> None:
    """LibreOffice writes the empty rest of a sheet as one repeated row, and often one row more."""
    cell = '<table:table-cell office:value-type="string"><text:p>x</text:p></table:table-cell>'
    empty = '<table:table-cell table:number-columns-repeated="8192"/>' * empty_cells
    f = tmp_path / "wide.fods"
    f.write_text(
        '<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body>'
        '<office:spreadsheet><table:table table:name="s">'
        f"<table:table-row>{cell * 60}</table:table-row>"
        '<table:table-row table:number-rows-repeated="2"><table:table-cell/></table:table-row>'
        f"<table:table-row>{cell * 60}</table:table-row>"
        f'<table:table-row table:number-rows-repeated="1048571">{empty}</table:table-row>'
        f"<table:table-row>{empty}</table:table-row>"
        "</table:table></office:spreadsheet></office:body></office:document>",
        encoding="utf-8",
    )
    for df in (read_ods(f, col_names=False), _read_ods_safe(f, col_names=False)):
        assert df.shape == (4, 60)
        assert df.iloc[:, 0].isna().tolist() == [False, True, True, False]


def test_data_check_goes_on_after_a_huge_sheet_and_says_why(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    _write_huge_sheet(tmp_path / "data" / "huge.xlsx", "far cell")
    _write_csv(pd.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6]}), tmp_path / "data" / "small.csv")
    out = run_local(tmp_path)
    assert out.table["source_file"].str.contains("small").any()
    assert not out.table["source_file"].str.contains("huge").any()
    assert "huge.xlsx: the sheet is too large to read: at least 1,048,576 rows" in report_text(out)


def test_check_sheet_size_enforces_unconditional_hard_caps() -> None:
    from metacheck.datacheck._files_readers import (
        MAX_SHEET_CELLS,
        MAX_SHEET_COLUMNS,
        MAX_SHEET_ROWS,
        check_sheet_size,
    )

    # Sheets within all three hard limits are allowed (including a full single column).
    check_sheet_size(MAX_SHEET_ROWS, 1, MAX_SHEET_ROWS)
    check_sheet_size(MAX_SHEET_ROWS, 47, 2)
    check_sheet_size(1, MAX_SHEET_COLUMNS, 1)
    # Exceeding rows, columns, or total cells is refused unconditionally even when written is huge.
    with pytest.raises(mg.OutOfMemoryError, match="at least 1,048,577 rows and 100 columns"):
        check_sheet_size(MAX_SHEET_ROWS + 1, 100, 60_000_000)
    with pytest.raises(mg.OutOfMemoryError, match="too large to read"):
        check_sheet_size(100, MAX_SHEET_COLUMNS + 1, 100 * (MAX_SHEET_COLUMNS + 1))
    with pytest.raises(mg.OutOfMemoryError, match="too large to read"):
        check_sheet_size(MAX_SHEET_ROWS, 60, MAX_SHEET_ROWS + 60 * 500)
    with pytest.raises(mg.OutOfMemoryError, match="too large to read"):
        check_sheet_size(1, MAX_SHEET_CELLS + 1, MAX_SHEET_CELLS + 1)


def _write_ods_xml(path: Path, body_rows: str) -> Path:
    xml = (
        '<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body>'
        f'<office:spreadsheet><table:table table:name="s">{body_rows}</table:table>'
        "</office:spreadsheet></office:body></office:document>"
    )
    if path.suffix == ".fods":
        path.write_text(xml, encoding="utf-8")
    else:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("content.xml", xml)
    return path


def test_ods_text_s_oom_bombs_are_rejected_rapidly(tmp_path: Path) -> None:
    """Tiny `.ods` `<text:s>` amplification bombs (both cumulative per-cell and across-sheet)
    must be rejected rapidly with minimal memory."""
    # 1. ~351-byte single-cell cumulative `<text:s>` bomb: 2,000 copies of `<text:s text:c="32767"/>`
    #    inside one cell (~65 MB if expanded without cumulative per-cell cap).
    space_tag = '<text:s text:c="32767"/>'
    bomb_cell = _write_ods_xml(
        tmp_path / "bomb_351.ods",
        '<table:table-row><table:table-cell office:value-type="string">'
        f"<text:p>{space_tag * 2000}</text:p>"
        "</table:table-cell></table:table-row>",
    )
    assert bomb_cell.stat().st_size < 1000

    # 2. ~528-byte repeated-row/col `<text:s>` bomb: one cell with 32,767 expanded spaces (0 raw
    #    literal chars) repeated across rows/cols (~327 MB if `<text:s>` counted as written).
    bomb_repeat = _write_ods_xml(
        tmp_path / "bomb_528_repeat.ods",
        '<table:table-row table:number-rows-repeated="100">'
        '<table:table-cell table:number-columns-repeated="100" office:value-type="string">'
        '<text:p><text:s text:c="32767"/></text:p>'
        "</table:table-cell></table:table-row>",
    )
    assert bomb_repeat.stat().st_size < 1000

    # 3. Literal-rows `<text:s>` bomb (copies == 1 per row, highly compressible in zip): 400 rows
    #    each with `<text:s text:c="32767"/>` (~13.1 MB > MAX_REPEATED_TEXT with 0 literal chars).
    one_row = (
        '<table:table-row><table:table-cell office:value-type="string">'
        '<text:p><text:s text:c="32767"/></text:p></table:table-cell></table:table-row>'
    )
    bomb_rows = _write_ods_xml(tmp_path / "bomb_528_rows.ods", one_row * 400)
    assert bomb_rows.stat().st_size < 1000

    # 4. Single `<text:s text:c="999999999"/>` tag and multiple `<text:p>` elements summing > 32,767.
    bomb_huge_c = _write_ods_xml(
        tmp_path / "bomb_huge_c.ods",
        '<table:table-row><table:table-cell office:value-type="string">'
        '<text:p><text:s text:c="999999999"/></text:p>'
        "</table:table-cell></table:table-row>",
    )
    p_20k = '<text:p><text:s text:c="20000"/></text:p>'
    bomb_multi_p = _write_ods_xml(
        tmp_path / "bomb_multi_p.ods",
        '<table:table-row><table:table-cell office:value-type="string">'
        f"{p_20k * 2}"
        "</table:table-cell></table:table-row>",
    )

    for bomb in (bomb_cell, bomb_repeat, bomb_rows, bomb_huge_c, bomb_multi_p):
        t0 = time.monotonic()
        with pytest.raises(mg.OutOfMemoryError, match="too large to read"):
            read_ods(bomb)
        with pytest.raises(mg.OutOfMemoryError, match="too large to read"):
            _read_ods_safe(bomb)
        with pytest.warns(mg.OutOfMemoryWarning, match="the sheet is too large to read"):
            assert data_read_head(bomb, n_rows=math.inf) is None
        assert time.monotonic() - t0 < 5.0


def test_ods_two_empty_cells_cpu_bomb_is_fast(tmp_path: Path) -> None:
    """Blank rows with 2+ empty cells (the first repeated 16,384 times) must be skipped in O(1)
    by both `_ods_rows()` and `_ods_stream_strings()`, not expanded per row."""
    data_row = (
        '<table:table-row><table:table-cell office:value-type="string"><text:p>a</text:p>'
        '</table:table-cell><table:table-cell office:value-type="string"><text:p>1</text:p>'
        "</table:table-cell></table:table-row>"
    )
    # 50,000 rows each with 2 empty cells (first repeated 16,384 times): >800M loop iterations if
    # not recognised as blank rows!
    empty_2_row = (
        '<table:table-row><table:table-cell table:number-columns-repeated="16384"/>'
        "<table:table-cell/></table:table-row>"
    )
    # Also a filled row with 2 trailing empty cells repeated 5,000 times.
    trailing_row = (
        '<table:table-row table:number-rows-repeated="10">'
        '<table:table-cell office:value-type="string"><text:p>b</text:p></table:table-cell>'
        '<table:table-cell office:value-type="string"><text:p>2</text:p></table:table-cell>'
        '<table:table-cell table:number-columns-repeated="16380"/>'
        "<table:table-cell/></table:table-row>"
    )
    f = _write_ods_xml(tmp_path / "cpu_bomb.ods", data_row + trailing_row + empty_2_row * 50_000)

    t0 = time.monotonic()
    df_stream = _read_ods_safe(f, col_names=False)
    df_whole = read_ods(f, col_names=False)
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0
    assert df_stream.shape == (11, 2)
    pd.testing.assert_frame_equal(df_stream, df_whole)


def _mg_double(x: int) -> int:
    return x * 2


def _mg_raise_value_error() -> None:
    raise ValueError("no such sheet")


def _mg_hard_exit() -> None:
    if hasattr(signal, "SIGKILL"):
        os.kill(os.getpid(), signal.SIGKILL)
    os._exit(9)


def _mg_sleep_long() -> None:
    time.sleep(30)


def _mg_sleep_short_return() -> int:
    time.sleep(0.3)
    return 7


def _mg_read_in_a_job(path: str, reserve_gb: float) -> tuple[Any, list[str]]:
    guard = {
        "metacheck.memory_guard_mb": 0,
        "metacheck.memory_guard_min_gb": 0,
        "metacheck.memory_reserve_gb": reserve_gb,
    }
    with local_options(guard), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        df = data_read_head(path, n_rows=math.inf)
    return df, [str(w.message) for w in caught]


def _mg_go_on(path: str) -> None:
    for _ in range(300):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("x")
        time.sleep(0.1)


def _mg_go_on_in_a_job(path: str) -> None:
    mg._run_memory_guarded(_mg_go_on, (path,))


def _mg_get_llm_option() -> Any:
    from metacheck.utils import get_option

    return get_option("metacheck.llm.use")


def test_run_memory_guarded_values_errors_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    assert mg._run_memory_guarded(_mg_double, (21,)) == 42
    with pytest.raises(RuntimeError, match="no such sheet"):
        mg._run_memory_guarded(_mg_raise_value_error)
    with pytest.raises(RuntimeError):
        mg._run_memory_guarded(_mg_hard_exit)

    # min_use=0: stop even while the child uses less than 1 GB
    t0 = time.monotonic()
    with pytest.raises(
        mg.OutOfMemoryError,
        match=r"Reading big\.xls was stopped before the computer ran out of memory",
    ):
        mg._run_memory_guarded(_mg_sleep_long, what="big.xls", reserve=math.inf, min_use=0)
    assert time.monotonic() - t0 < 10.0

    # A child using less than 1 GB is not stopped however little memory is free
    assert mg._run_memory_guarded(_mg_sleep_short_return, reserve=math.inf) == 7
    # If RSS becomes unreadable (NaN) while the child exits after a low peak was observed,
    # it must not be falsely killed as exceeding min_use.
    rss_reads = iter([50 * 1024**2, math.nan, math.nan])
    with monkeypatch.context() as mp:
        mp.setattr(mg, "_proc_rss_bytes", lambda _pid: next(rss_reads, math.nan))
        assert mg._run_memory_guarded(_mg_sleep_short_return, reserve=math.inf, interval=0.05) == 7
    with local_options({"metacheck.memory_guard_min_gb": 0.5}):
        assert mg._memory_guard_min_use() == 0.5 * 1024**3
    with local_options({"metacheck.memory_guard_min_gb": None}):
        assert mg._memory_guard_min_use() == 1024**3

    # Context-local options (e.g. per-module llm overrides) propagate to guarded children
    from metacheck.utils import _context_options

    with _context_options({"metacheck.llm.use": True}):
        assert mg._run_memory_guarded(_mg_get_llm_option) is True

    with local_options({"metacheck.memory_reserve_gb": 3}):
        assert mg._memory_reserve_bytes() == 3 * 1024**3
    lim = mg._memory_limit()
    assert lim["avail"] > 0 and lim["avail"] <= lim["total"]
    assert mg._memory_reserve_bytes() == min(
        max(0.1 * lim["total"], 2 * 1024**3), 0.25 * lim["total"]
    )


def test_memory_limit_reads_cgroup_v2_and_v1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "memory.max").write_text("max\n", encoding="utf-8")
    assert mg._cgroup_read(str(tmp_path), ("memory.max", "memory.limit_in_bytes")) == math.inf
    (tmp_path / "memory.max").write_text("3221225472\n", encoding="utf-8")
    assert mg._cgroup_read(str(tmp_path), ("memory.max", "memory.limit_in_bytes")) == 3 * 1024**3
    (tmp_path / "memory.limit_in_bytes").write_text("4294967296\n", encoding="utf-8")
    assert (
        mg._cgroup_read(str(tmp_path), ("memory.current", "memory.limit_in_bytes")) == 4 * 1024**3
    )
    assert math.isnan(mg._cgroup_read(str(tmp_path), "memory.none"))

    (tmp_path / "memory.current").write_text(str(int(2.5 * 1024**3)) + "\n", encoding="utf-8")
    (tmp_path / "memory.stat").write_text(
        f"anon 1\ninactive_file {int(0.5 * 1024**3)}\n", encoding="utf-8"
    )
    monkeypatch.setattr(mg, "_cgroup_dirs", lambda: [str(tmp_path)])
    lim = mg._memory_limit()
    assert lim["total"] == 3 * 1024**3
    assert lim["avail"] == 1 * 1024**3
    assert mg._memory_reserve_bytes() == 0.75 * 1024**3


def test_memory_guard_needed_respects_option_and_guard_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "a.csv"
    f.write_bytes(b"A" * 2048)
    assert not mg._memory_guard_needed(f)
    with local_options({"metacheck.memory_guard_mb": 1 / 1024}):
        assert mg._memory_guard_needed(f)
        monkeypatch.setattr(mg, "_IN_GUARDED_CHILD", True)
        assert not mg._memory_guard_needed(f)


def test_a_job_of_the_site_reads_a_large_file_under_the_guard(tmp_path: Path) -> None:
    """Its process is a daemonic one, which Python lets start no process."""
    from metacheck.app.hosted import JobRunner

    f = tmp_path / "large.csv"
    f.write_text("a,b\n" + "1,2\n" * 30, encoding="utf-8")

    def read(reserve_gb: float) -> tuple[Any, list[str]]:
        run = JobRunner(120).run
        return run(
            _mg_read_in_a_job, str(f), reserve_gb, on_timeout=lambda: TimeoutError("too slow")
        )

    df, said = read(0)
    assert df is not None and df.shape == (30, 2) and said == []
    df, said = read(1e6)  # more than is free
    assert df is None
    assert len(said) == 1 and "large.csv was stopped before the computer ran out" in said[0]


def test_a_guarded_read_ends_with_the_job_that_started_it(tmp_path: Path) -> None:
    from metacheck.app.hosted import JobCancelled, JobRunner

    f = tmp_path / "beat"
    f.touch()
    stop = threading.Event()

    def stop_when_it_reads() -> None:
        end = time.monotonic() + 60
        while not f.stat().st_size and time.monotonic() < end:
            time.sleep(0.05)
        stop.set()

    threading.Thread(target=stop_when_it_reads, daemon=True).start()
    with pytest.raises(JobCancelled):
        JobRunner(120).run(
            _mg_go_on_in_a_job, str(f), on_timeout=lambda: TimeoutError("too slow"), cancel=stop
        )
    time.sleep(1)
    size = f.stat().st_size
    assert size > 0
    time.sleep(1)
    assert f.stat().st_size == size


def test_memory_stopped_file_is_named_in_data_check_report(tmp_path: Path) -> None:
    xls_src = _FIXTURES / "repos" / "spreadsheets" / "data" / "legacy.xls"
    if not xls_src.exists():
        pytest.skip("legacy.xls fixture missing")
    d_ok = tmp_path / "ok"
    (d_ok / "data").mkdir(parents=True)
    shutil.copy(xls_src, d_ok / "data" / "datasets.xls")
    ok = run_local(d_ok)
    assert len(ok.memory_stopped) == 0
    assert ok.table["source_file"].str.contains("datasets").any()

    # Every file guarded with an impossible reserve -> stopped and reported
    with local_options(
        {
            "metacheck.memory_guard_mb": 0,
            "metacheck.memory_reserve_gb": 1e6,
            "metacheck.memory_guard_min_gb": 0,
        }
    ):
        with pytest.warns(mg.OutOfMemoryWarning, match="datasets.xls was stopped"):
            df = data_read_head(d_ok / "data" / "datasets.xls")
        assert df is None

        d_stop = tmp_path / "stop"
        (d_stop / "data").mkdir(parents=True)
        shutil.copy(xls_src, d_stop / "data" / "datasets.xls")
        mo = run_local(d_stop)
        assert len(mo.memory_stopped) == 1
        assert "datasets.xls" in mo.memory_stopped["source_file"].iloc[0]
        assert len(mo.table) == 0 or not mo.table["source_file"].str.contains("datasets").any()
        rp = report_text(mo)
        assert (
            "could not be checked, because reading it was stopped before the computer ran out of memory"
            in rp
        )
        assert "datasets.xls: Reading datasets.xls was stopped" in rp
        why = mo.structure.loc[mo.structure["file_name"] == "datasets.xls", "not_read_reason"]
        assert "too little free memory" in str(why.iloc[0])
        other = mo.structure.loc[mo.structure["file_name"] != "datasets.xls", "not_read_reason"]
        assert other.isna().all()


def test_xlsx_over_99999_rows_accented_unnumbered_reads_in_blocks(tmp_path: Path) -> None:
    """Port of test-spreadsheet-blocks.R (>99,999 rows, accented inlineStr, rows without r=)."""
    import zipfile

    n = 100500
    rows_xml = [
        '<row><c r="A1" t="inlineStr"><is><t>id</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>caf\u00e9 na\u00efve 0</t></is></c></row>'
    ]
    rows_xml.extend(
        f'<row><c r="A{i + 1}"><v>{i}</v></c>'
        f'<c r="B{i + 1}" t="inlineStr"><is><t>caf\u00e9 na\u00efve {i % 3}</t></is></c></row>'
        for i in range(1, n + 1)
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(rows_xml) + "</sheetData></worksheet>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    top_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    accented = tmp_path / "accented.xlsx"
    with zipfile.ZipFile(accented, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        zf.writestr("[Content_Types].xml", ct_xml)
        zf.writestr("_rels/.rels", top_rels)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml.encode("utf-8"))

    with local_options({"metacheck.xlsx_max_sheet_mb": 1}):
        blocks = _read_excel_safe(accented)
    assert len(blocks) == n
    assert list(blocks.columns) == ["id", "caf\u00e9 na\u00efve 0"]
    assert int(blocks["id"].iloc[-1]) == n
    assert blocks["caf\u00e9 na\u00efve 0"].iloc[0] == "caf\u00e9 na\u00efve 1"
    assert blocks["caf\u00e9 na\u00efve 0"].iloc[-1] == f"caf\u00e9 na\u00efve {n % 3}"


def test_data_check_gives_same_result_in_watched_process(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    pyreadstat = pytest.importorskip("pyreadstat")
    d = tmp_path / "watched_repo"
    (d / "data").mkdir(parents=True)
    rng = np.random.default_rng(8)
    df = pd.DataFrame(
        {
            "participant_id": list(range(1, 301)),
            "condition": rng.choice(["a", "b"], size=300),
            "rt": np.round(rng.normal(600, 80, size=300)),
            "age": rng.integers(18, 61, size=300),
        }
    )
    _write_csv(df, d / "data" / "trials.csv")
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "main"
    ws1.append(list(df.columns))
    for row in df.itertuples(index=False, name=None):
        ws1.append(list(row))
    ws2 = wb.create_sheet("extra")
    ws2.append(list(df.columns))
    for row in df.head(50).itertuples(index=False, name=None):
        ws2.append(list(row))
    wb.save(d / "data" / "trials2.xlsx")
    pyreadstat.write_sav(df, str(d / "data" / "trials3.sav"))
    rds_src = _FIXTURES / "repos" / "review_stats" / "study.rds"
    if rds_src.exists():
        shutil.copy(rds_src, d / "data" / "trials4.rds")
    rdata_src = _FIXTURES / "repos" / "rdata" / "data" / "clean_data.RData"
    if rdata_src.exists():
        shutil.copy(rdata_src, d / "data" / "trials5.RData")

    direct = run_local(d)
    with local_options({"metacheck.memory_guard_mb": 0}):
        watched = run_local(d)
    assert len(watched.memory_stopped) == 0
    cols = [c for c in direct.table.columns if c != "paper_id"]
    pd.testing.assert_frame_equal(watched.table[cols], direct.table[cols])
    assert list(watched.previews.keys()) == list(direct.previews.keys())
    for k in direct.previews:
        pd.testing.assert_frame_equal(watched.previews[k], direct.previews[k])
    assert report_text(watched) == report_text(direct)
