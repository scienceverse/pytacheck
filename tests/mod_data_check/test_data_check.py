"""Tests of the Data Check module (port of ``inst/modules/data_check.R``).

Ports the module-level tests of metacheck's ``tests/testthat/test-data-checks.R``
(which run ``module_run(test_paper("x"), "data_check", local_path = d,
local_only = TRUE)``). Here each fixture directory is listed as a synthetic
``repo_check`` output (:func:`run_dir`), so the tests do not depend on the
``repo_check`` port; the ``local_path`` variants run the real pipeline when
``repo_check`` is available. The parity cases (``parity/cases/mod_data_check.yaml``)
compare the complete outputs with R.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.modules import _data_check as h
from metacheck.report import ReportTable
from metacheck.utils import local_options

from . import helpers as dc

REPOS = dc.REPOS


# -----------------------------------------------------------------------------
# helpers
# -----------------------------------------------------------------------------


def _dir_table(path: Path, pid: str = "p1") -> pd.DataFrame:
    """A repo_check-like listing of every file under *path* (``local_path`` style)."""
    files = sorted(p for p in path.rglob("*") if p.is_file())
    return pd.DataFrame(
        {
            "paper_id": pd.Series([pid] * len(files), dtype="string"),
            "repo_name": pd.Series([path.name] * len(files), dtype="string"),
            "repo_url": pd.Series([str(path)] * len(files), dtype="string"),
            "file_name": pd.Series([f.name for f in files], dtype="string"),
            "file_path": pd.Series([f.relative_to(path).as_posix() for f in files], dtype="string"),
            "file_url": pd.Series([None] * len(files), dtype="string"),
            "file_location": pd.Series([str(f) for f in files], dtype="string"),
            "file_size": pd.Series([float(f.stat().st_size) for f in files], dtype="float64"),
        }
    )


def _repo_output(table: pd.DataFrame, paper: Any = None) -> Any:
    from metacheck.module import ModuleOutput

    if paper is None:
        paper = pc.test_paper(["x"])
        paper.paper_id = "p1"
    return ModuleOutput(
        module="repo_check",
        title="Repository Check",
        section="general",
        table=table,
        summary_table=pd.DataFrame({"paper_id": pd.Series([paper.paper_id], dtype="string")}),
        paper=paper,
    )


def run_dir(path: Path, careless_pkg: bool = True, **kwargs: Any) -> Any:
    """data_check on every file under *path* (the testthat ``local_path`` runs)."""
    with local_options({"metacheck.llm.use": False, "metacheck.careless": careless_pkg}):
        return module_run(_repo_output(_dir_table(path)), "data_check", **kwargs)


def run_local(path: Path, careless_pkg: bool = True, **kwargs: Any) -> Any:
    """The testthat call itself: ``module_run(test_paper("x"), "data_check", local_path = d)``."""
    pytest.importorskip("metacheck.modules.repo_check")
    paper = pc.test_paper(["x"])
    with local_options({"metacheck.llm.use": False, "metacheck.careless": careless_pkg}):
        return module_run(paper, "data_check", local_path=str(path), local_only=True, **kwargs)


def report_text(out: Any) -> str:
    return "\n".join(b for b in out.report if isinstance(b, str))


def _write_csv(df: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    return path


def make_careless_survey(
    prefix: str = "panas",
    n_items: int = 10,
    n_ok: int = 50,
    levels: tuple[int, ...] = (2, 3, 4),
    seed: int = 1,
) -> pd.DataFrame:
    """``make_careless_survey()``: varied respondents, a straightliner and an alternator."""
    rng = np.random.default_rng(seed)
    items = rng.choice(levels, size=(n_ok, n_items))
    straight = np.full((1, n_items), int(np.median(levels)))
    alternating = np.resize([min(levels), max(levels)], (1, n_items))
    data = np.vstack([items, straight, alternating])
    df = pd.DataFrame(data, columns=[f"{prefix}_{i}" for i in range(1, n_items + 1)])
    df.insert(0, "participant_id", range(1, n_ok + 3))
    return df


# -----------------------------------------------------------------------------
# column facets (test-data-checks.R)
# -----------------------------------------------------------------------------


def _demo_repo(tmp_path: Path) -> Path:
    rng = np.random.default_rng(3)
    _write_csv(
        pd.DataFrame(
            {
                "id": range(1, 21),
                "age": rng.integers(18, 66, 20),
                "gender": rng.choice(["Male", "Female"], 20),
                "race": rng.choice(["White", "Black", "Asian", "Other"], 20),
                "score": rng.normal(size=20),
            }
        ),
        tmp_path / "demo_repo" / "data" / "study.csv",
    )
    return tmp_path / "demo_repo"


def _check_demographics(mo: Any) -> None:
    for col in ("representation", "measurement_level", "concept", "role"):
        assert col in mo.table.columns
    sem = dict(zip(mo.table["column_name"], mo.table["concept"], strict=True))
    assert sem["age"] == "age"
    assert sem["gender"] == "gender"
    assert sem["race"] == "race"
    assert pd.isna(sem["score"])
    arow = mo.table[mo.table["column_name"] == "age"].iloc[0]
    assert arow["representation"] == "numeric"
    assert arow["measurement_level"] == "ratio"
    assert arow["unit"] == "years"
    irow = mo.table[mo.table["column_name"] == "id"].iloc[0]
    assert irow["role"] == "identifier"


def test_tags_demographic_columns_in_its_table(tmp_path: Path) -> None:
    _check_demographics(run_dir(_demo_repo(tmp_path)))


def test_tags_demographic_columns_local_path(tmp_path: Path) -> None:
    _check_demographics(run_local(_demo_repo(tmp_path)))


def _qualtrics_repo(tmp_path: Path) -> Path:
    def q(*vals: Any) -> str:
        return ",".join(f'"{v}"' for v in vals)

    rng = np.random.default_rng(5)
    lines = [
        q(
            "StartDate",
            "Status",
            "Progress",
            "Duration (in seconds)",
            "Finished",
            "ResponseId",
            "Q1",
        ),
        q(
            "Start Date",
            "Response Type",
            "Progress",
            "Duration (in seconds)",
            "Finished",
            "Response ID",
            "How happy?",
        ),
        q(
            '{""ImportId"":""startDate""}',
            '{""ImportId"":""status""}',
            '{""ImportId"":""progress""}',
            '{""ImportId"":""duration""}',
            '{""ImportId"":""finished""}',
            '{""ImportId"":""_recordId""}',
            '{""ImportId"":""QID1""}',
        ),
    ]
    for i in range(1, 21):
        lines.append(
            q(
                f"2021-05-{i:02d} 10:00:00",
                0,
                100,
                int(rng.integers(200, 901)),
                1,
                f"R_abc{i:05d}",
                int(rng.integers(1, 6)),
            )
        )
    d = tmp_path / "q_tag_repo"
    (d / "data").mkdir(parents=True)
    (d / "data" / "survey.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


def _check_qualtrics(mo: Any) -> None:
    sem = dict(zip(mo.table["column_name"], mo.table["concept"], strict=True))
    assert sem["Duration (in seconds)"] == "qualtrics_duration"
    assert sem["Status"] == "qualtrics_status"
    assert sem["Finished"] == "qualtrics_finished"
    q1 = sem["Q1"]
    assert pd.isna(q1) or not str(q1).startswith("qualtrics_")


def test_tags_qualtrics_metadata_columns(tmp_path: Path) -> None:
    mo = run_dir(_qualtrics_repo(tmp_path))
    _check_qualtrics(mo)
    assert mo.table["is_qualtrics"].all()
    assert len(mo.qualtrics) == 1
    assert "#### Qualtrics Survey Metadata" in report_text(mo)


def test_tags_qualtrics_metadata_columns_local_path(tmp_path: Path) -> None:
    _check_qualtrics(run_local(_qualtrics_repo(tmp_path)))


# -----------------------------------------------------------------------------
# .RData sharing recommendation
# -----------------------------------------------------------------------------


def test_recommends_sharing_data_when_rdata_holds_no_data() -> None:
    mo = run_dir(REPOS / "rdata")
    assert "R workspace file" in mo.summary_text
    assert "analysis_workspace.RData" in mo.summary_text


def test_does_not_flag_rdata_holding_a_data_frame(tmp_path: Path) -> None:
    d = tmp_path / "rdata_ok" / "data"
    d.mkdir(parents=True)
    shutil.copy(REPOS / "rdata" / "data" / "clean_data.RData", d)
    mo = run_dir(tmp_path / "rdata_ok")
    assert "R workspace file" not in mo.summary_text
    assert list(mo.table["column_name"]) == ["id", "score"]


# -----------------------------------------------------------------------------
# careless responding
# -----------------------------------------------------------------------------


def test_flags_a_straightliner_but_not_an_alternating_responder(tmp_path: Path) -> None:
    _write_csv(make_careless_survey(), tmp_path / "dc_careless" / "data" / "survey.csv")
    mo = run_dir(tmp_path / "dc_careless", careless=True)
    assert "careless" in list(mo.keys())
    assert not mo.careless["respondent"].duplicated().any()
    hit = mo.careless[mo.careless["respondent"] == "51"]
    assert len(hit) == 1
    assert hit["max_longstring"].iloc[0] == 10
    assert "same answer 10 times in a row" in hit["threshold"].iloc[0]
    assert "52" not in set(mo.careless["respondent"])
    assert (mo.careless["reasons"] == "straightlining").all()


def test_screens_for_careless_responding_only_with_careless_true(tmp_path: Path) -> None:
    _write_csv(make_careless_survey(), tmp_path / "repo" / "data" / "survey.csv")
    mo = run_dir(tmp_path / "repo")
    assert len(mo.careless) == 0
    assert "careless" not in report_text(mo).lower()
    on = run_dir(tmp_path / "repo", careless=True)
    assert "51" in set(on.careless["respondent"])
    assert "Careless Responding" in report_text(on)


def test_does_not_screen_scale_blocks_below_the_item_minimum(tmp_path: Path) -> None:
    flat = pd.DataFrame(
        {"participant_id": range(1, 41), "q_1": [3] * 40, "q_2": [3] * 40, "q_3": [3] * 40}
    )
    _write_csv(flat, tmp_path / "dc_shortblock" / "data" / "survey.csv")
    mo = run_dir(tmp_path / "dc_shortblock", careless=True)
    assert len(mo.careless) == 0


def test_reports_careless_coverage_limits_when_nothing_is_flagged(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    items = pd.DataFrame(
        rng.integers(1, 6, size=(40, 10)), columns=[f"panas_{i}" for i in range(1, 11)]
    )
    items["panas_1"] = [1, 5] * 20
    items.insert(0, "participant_id", range(1, 41))
    _write_csv(items, tmp_path / "dc_clean" / "data" / "survey.csv")
    rp = report_text(run_dir(tmp_path / "dc_clean", careless=True))
    assert "#### Careless Responding" in rp
    assert "What this does not cover" in rp
    assert "not evidence that a dataset is free of careless responding" in rp


def test_careless_scale_blocks_split_by_variable_name_prefix(tmp_path: Path) -> None:
    s1 = make_careless_survey("panas", n_items=8, n_ok=40, levels=(1, 2, 3, 4, 5), seed=2)
    s2 = make_careless_survey("rse", n_items=6, n_ok=40, levels=(1, 2, 3, 4, 5), seed=3)
    wide = pd.concat([s1, s2.drop(columns="participant_id")], axis=1)
    _write_csv(wide, tmp_path / "dc_two_scales" / "data" / "survey.csv")
    mo = run_dir(tmp_path / "dc_two_scales", careless=True)
    scales = {s for x in mo.careless["scales"] for s in x.split("; ")}
    assert any(s.startswith("panas") for s in scales)
    assert any(s.startswith("rse") for s in scales)


def test_does_not_run_careless_without_an_id_or_a_scale_block(tmp_path: Path) -> None:
    s = make_careless_survey().drop(columns="participant_id")
    _write_csv(s, tmp_path / "dc_noid" / "data" / "survey.csv")
    assert len(run_dir(tmp_path / "dc_noid", careless=True).careless) == 0

    rng = np.random.default_rng(11)
    _write_csv(
        pd.DataFrame(
            {"id": range(1, 41), "rt": rng.normal(500, 50, 40), "age": rng.integers(18, 66, 40)}
        ),
        tmp_path / "dc_nonsurvey" / "data" / "d.csv",
    )
    assert len(run_dir(tmp_path / "dc_nonsurvey", careless=True).careless) == 0


def test_careless_without_the_indices_reports_the_skip(tmp_path: Path) -> None:
    """metacheck without the ``careless`` package: the opportunity is reported."""
    _write_csv(make_careless_survey(), tmp_path / "dc_careless" / "data" / "survey.csv")
    mo = run_dir(tmp_path / "dc_careless", careless_pkg=False, careless=True)
    assert len(mo.careless) == 0
    assert "careless-response checks were skipped" in report_text(mo)
    assert mo.traffic_light == "green"


def test_longstring_and_irv_match_the_careless_package() -> None:
    rows = [[1.0, 2.0, None], [1.0, 3.0, None], [1.0, 3.0, 5.0]]
    cols = [[r[j] for r in rows] for j in range(3)]  # rows of the careless test data
    assert h._longstring(cols) == [3.0, 2.0, 1.0]
    irv = h._irv([[1.0, 1.0, 1.0], [2.0, 3.0, 3.0]])
    assert irv[0] == 0
    assert math.isclose(irv[1], 0.5773502691896258)
    assert math.isnan(h._irv([[1.0, None, None]])[0])


# -----------------------------------------------------------------------------
# spreadsheet formatting (merged from the former spreadsheet_check)
# -----------------------------------------------------------------------------


def make_excel_repo(tmp_path: Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill

    d = tmp_path / "xl_fix"
    (d / "data").mkdir(parents=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["id", "grp", "empty", "val"])
    for i, g, v in zip([1, 2, 3, 4], ["a", "b", "a", "b"], [10, 20, 30, 40], strict=True):
        ws.append([i, g, None, v])
    ws.cell(row=2, column=4).fill = PatternFill("solid", fgColor="FFFFCC00")
    ws.cell(row=3, column=4).fill = PatternFill("solid", fgColor="FF00CCFF")
    ws.merge_cells(start_row=7, start_column=1, end_row=7, end_column=2)
    wb.save(d / "data" / "messy.xlsx")
    wb = Workbook()
    ws = wb.active
    ws.append(["id", "score"])
    for i, s in zip([1, 2, 3], [1.1, 2.2, 3.3], strict=True):
        ws.append([i, s])
    wb.save(d / "data" / "clean.xlsx")
    return d


def test_flags_spreadsheet_colour_merges_and_empty_columns(tmp_path: Path) -> None:
    mo = run_dir(make_excel_repo(tmp_path))
    assert mo.traffic_light == "yellow"
    st = mo.summary_table
    assert st["spreadsheet_file_n"].iloc[0] == 2
    assert st["spreadsheet_flagged_file_n"].iloc[0] == 1
    sheet_finds = mo.findings[mo.findings["column"].isna()]
    assert sheet_finds["check"].str.contains("Colour").any()
    assert sheet_finds["check"].str.contains("Merged").any()
    assert sheet_finds["check"].str.contains("Empty or unnamed").any()
    assert any("examined 2 spreadsheet files" in b for b in mo.report if isinstance(b, str))


def test_spreadsheet_checks_are_clean_when_excel_files_are_clean(tmp_path: Path) -> None:
    from openpyxl import Workbook

    d = tmp_path / "xl_clean"
    (d / "data").mkdir(parents=True)
    wb = Workbook()
    ws = wb.active
    ws.append(["id", "score"])
    for i, s in zip([1, 2, 3], [1.1, 2.2, 3.3], strict=True):
        ws.append([i, s])
    wb.save(d / "data" / "clean.xlsx")
    mo = run_dir(d)
    assert mo.summary_table["spreadsheet_file_n"].iloc[0] == 1
    assert mo.summary_table["spreadsheet_flagged_file_n"].iloc[0] == 0
    checks = mo.findings.loc[mo.findings["column"].isna(), "check"]
    assert not checks.str.contains("Colour|Merged|Empty").any()


_ODS_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    "<office:document-content"
    ' xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
    ' xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"'
    ' xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"'
    ' xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"'
    ' xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"'
    ' office:version="1.2">'
)


def _write_ods(path: Path, content_xml: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"'
        ' manifest:version="1.2">'
        '<manifest:file-entry manifest:full-path="/" '
        'manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("META-INF/manifest.xml", manifest)
        z.writestr("content.xml", content_xml)
    return path


def test_flags_colour_and_merges_in_ods_files(tmp_path: Path) -> None:
    messy = (
        _ODS_HEADER + "<office:automatic-styles>"
        '<style:style style:name="ceRed" style:family="table-cell">'
        '<style:table-cell-properties fo:background-color="#ff0000"/></style:style>'
        '<style:style style:name="ceWhite" style:family="table-cell">'
        '<style:table-cell-properties fo:background-color="#ffffff"/></style:style>'
        "</office:automatic-styles>"
        '<office:body><office:spreadsheet><table:table table:name="Data">'
        "<table:table-row>"
        '<table:table-cell table:number-columns-spanned="2" table:number-rows-spanned="1" '
        'office:value-type="string"><text:p>banner</text:p></table:table-cell>'
        "<table:covered-table-cell/>"
        '<table:table-cell office:value-type="string"><text:p>val</text:p></table:table-cell>'
        "</table:table-row><table:table-row>"
        '<table:table-cell table:style-name="ceRed" office:value-type="float" office:value="1">'
        "<text:p>1</text:p></table:table-cell>"
        '<table:table-cell table:style-name="ceWhite" office:value-type="float" office:value="2">'
        "<text:p>2</text:p></table:table-cell>"
        '<table:table-cell office:value-type="float" office:value="3"><text:p>3</text:p>'
        "</table:table-cell></table:table-row>"
        '<table:table-row table:number-rows-repeated="3">'
        '<table:table-cell table:number-columns-repeated="3"/></table:table-row>'
        "<table:table-row>"
        '<table:table-cell office:value-type="float" office:value="9"><text:p>9</text:p>'
        '</table:table-cell><table:table-cell table:number-columns-repeated="2"/>'
        "</table:table-row>"
        "</table:table></office:spreadsheet></office:body></office:document-content>"
    )
    d = tmp_path / "ods_fix"
    _write_ods(d / "data" / "messy.ods", messy)
    mo = run_dir(d)
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["spreadsheet_file_n"].iloc[0] == 1
    assert mo.summary_table["spreadsheet_flagged_file_n"].iloc[0] == 1
    sheet_finds = mo.findings[mo.findings["column"].isna()]
    assert sheet_finds["check"].str.contains("Colour").any()
    assert sheet_finds["check"].str.contains("Merged").any()
    assert sheet_finds["detail"].str.contains("A1:B1").any()
    assert any("examined 1 spreadsheet file " in b for b in mo.report if isinstance(b, str))
    # the three blank rows are ONE row element: the repeat counter is expanded
    insp = h.dv_ods_inspect(d / "data" / "messy.ods")
    assert insp["sheets"][0]["empty_rows"] == 3
    assert insp["sheets"][0]["color_cells"] == 1


def test_spreadsheet_checks_are_clean_for_a_clean_ods_file(tmp_path: Path) -> None:
    clean = (
        _ODS_HEADER + '<office:body><office:spreadsheet><table:table table:name="Data">'
        "<table:table-row>"
        '<table:table-cell office:value-type="string"><text:p>id</text:p></table:table-cell>'
        '<table:table-cell office:value-type="string"><text:p>score</text:p></table:table-cell>'
        "</table:table-row><table:table-row>"
        '<table:table-cell office:value-type="float" office:value="1"><text:p>1</text:p>'
        '</table:table-cell><table:table-cell office:value-type="float" office:value="1.1">'
        "<text:p>1.1</text:p></table:table-cell></table:table-row><table:table-row>"
        '<table:table-cell office:value-type="float" office:value="2"><text:p>2</text:p>'
        '</table:table-cell><table:table-cell office:value-type="float" office:value="2.2">'
        "<text:p>2.2</text:p></table:table-cell></table:table-row>"
        "</table:table></office:spreadsheet></office:body></office:document-content>"
    )
    d = tmp_path / "ods_clean"
    _write_ods(d / "data" / "clean.ods", clean)
    mo = run_dir(d)
    assert mo.summary_table["spreadsheet_flagged_file_n"].iloc[0] == 0


# -----------------------------------------------------------------------------
# module paths and outputs
# -----------------------------------------------------------------------------


def test_no_files() -> None:
    mo = dc.dc_run("none")
    assert mo.traffic_light == "na"
    assert mo.summary_text == "We found no files to analyse."
    assert len(mo.table) == 0 and len(mo.structure) == 0


def test_no_readable_tabular_data_keeps_the_whole_result() -> None:
    # U98: metacheck's early exit returned only the validation half (no
    # summary_text or report, dv_* keys no report shows, a one-row summary)
    mo = dc.dc_run("nodata")
    assert mo.traffic_light == "na"
    assert mo.summary_text.startswith("\n-  We classified 3 files: 1 code, 2 documentation.")
    assert mo.summary_text.endswith("We found no readable tabular data files to validate.")
    assert "dv_summary_text" not in list(mo.keys())
    assert len(mo.table) == 0 and len(mo.findings) == 0
    assert mo.summary_table.columns.tolist()[:4] == [
        "paper_id", "data_file_n", "column_n", "empty_col_n",
    ]  # fmt: skip
    # tabular files that were not downloaded make the light yellow, as they
    # do next to a readable file
    mo = dc.dc_run("nolocal_only")
    assert mo.traffic_light == "yellow"
    assert "could not be read because they were not downloaded" in mo.summary_text


def test_unreadable_spreadsheet_is_attributed_to_its_own_paper() -> None:
    # U98: R's early exit put the spreadsheet counts on the first paper
    mo = dc.dc_run("review_broken_list")
    st = mo.summary_table.set_index("paper_id")
    assert st.loc["p1", "spreadsheet_file_n"] == 0
    assert st.loc["p2", "spreadsheet_file_n"] == 1
    assert st.loc["p2", "spreadsheet_flagged_file_n"] == 1
    assert mo.traffic_light == "yellow"
    assert "#### Spreadsheet Formatting" in [b for b in mo.report if isinstance(b, str)]
    assert list(mo.findings["source_file"]) == ["broken.xlsx"]


def test_extracted_count_is_the_files_read() -> None:
    # U99: unreadable, empty and workspace-only files are not "extracted from"
    mo = dc.dc_run("nontabular")
    assert "We found 4 tabular data files and extracted 2 columns from 1 of them." in (
        mo.summary_text
    )
    mo = dc.dc_run("rdata")
    assert "extracted 4 columns from 2 of them." in mo.summary_text


def test_listing_without_repo_url() -> None:
    # U100: local files without repo_url (R fails building the column table)
    mo = dc.dc_run("nourl")
    assert mo.table["repo_url"].isna().all()
    assert list(mo.table["column_name"]) == ["id", "age", "gender", "score"]


def test_study_group_model_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    # U99: the study-group pass's model is used when the file-type pass made
    # no call (R reads grp$model, a column that does not exist)
    from metacheck.datacheck import files as F
    from metacheck.modules import data_check as D

    def fake_group(files: pd.DataFrame, **_: Any) -> pd.DataFrame:
        out = pd.DataFrame({"group": pd.Series(["ex1"] * len(files), dtype="string")})
        out["referenced_by"] = pd.Series([None] * len(files), dtype=object)
        out.attrs["model"] = "mock/group"
        return out

    monkeypatch.setattr(F, "data_group_llm", fake_group)
    files = pd.DataFrame({"file_name": ["study.csv"], "file_path": ["data/study.csv"]})
    state = D._classify(files, None, "m", {}, use_llm=False)
    assert state["llm_model_used"] == "mock/group"


def test_traffic_lights() -> None:
    assert dc.dc_run("basic").traffic_light == "green"
    assert dc.dc_run("yellow").traffic_light == "yellow"
    assert dc.dc_run("flags").traffic_light == "red"
    assert dc.dc_run("nolocal").traffic_light == "yellow"


def test_output_elements_and_structure_columns() -> None:
    mo = dc.dc_run("basic")
    for k in ("findings", "careless", "demographics", "qualtrics", "structure", "previews",
              "gated_repos", "manifest_path", "group_no_evidence", "na_replace"):  # fmt: skip
        assert k in list(mo.keys())
    for col in ("data_type", "doc_role", "data_format", "group", "referenced_by",
                "tabular_usable", "non_tabular_reason"):  # fmt: skip
        assert col in mo.structure.columns
    assert list(mo.previews) == ["study.csv"]
    assert list(mo.table.columns[:7]) == [
        "paper_id", "repo_url", "source_file", "sheet", "group", "column_name", "representation",
    ]  # fmt: skip
    assert "ambiguous" not in mo.table.columns and "is_numeric" not in mo.table.columns
    assert mo.summary_table.columns.tolist()[:4] == [
        "paper_id", "data_file_n", "column_n", "empty_col_n",
    ]  # fmt: skip


def test_does_not_mutate_the_repo_check_output() -> None:
    prev = dc.dc_prev("flags")
    before = prev.table.copy(deep=True)
    dc.dc_run("flags", prev=prev)
    pd.testing.assert_frame_equal(prev.table, before)


def test_paper_list_summary_table_is_per_paper() -> None:
    mo = dc.dc_run("paperlist")
    st = mo.summary_table.set_index("paper_id")
    assert list(st.index) == ["p1", "p2", "p3"]
    assert st.loc["p1", "data_file_n"] == 1 and st.loc["p1", "column_n"] == 4
    assert st.loc["p2", "column_n"] == 12
    assert st.loc["p3", "data_file_n"] == 0  # na_replace
    assert st.loc["p2", "flagged_n"] > 0 and st.loc["p1", "flagged_n"] == 0


def test_download_argument() -> None:
    with pytest.raises(pc.module.ModuleError, match="should be one of"):
        dc.dc_run("basic", download="bogus")
    a = dc.dc_run("nolocal_urls", download="none")
    b = dc.dc_run("nolocal_urls", download=False)
    assert a.summary_text == b.summary_text


def test_archives_are_expanded() -> None:
    mo = dc.dc_run("archives", peek_zips=True)
    names = mo.structure["file_name"].tolist()
    assert "bundle.zip" not in names and "results.tar.gz" not in names
    assert {"trials.csv", "codebook.txt", "summary.csv", "extra.csv"} <= set(names)
    assert "face01.png" not in names  # materials are left in the archive
    paths = dict(zip(mo.structure["file_name"], mo.structure["file_path"], strict=True))
    assert paths["trials.csv"] == "bundle.zip/inner/trials.csv"
    # without peek_zips a zip is not expanded (tar/gz always are)
    names2 = dc.dc_run("archives", peek_zips=False).structure["file_name"].tolist()
    assert "bundle.zip" in names2 and "summary.csv" in names2
    # peek_zips is on by default (metacheck issue #424): the same rows as peek_zips = TRUE
    assert dc.dc_run("archives").structure["file_name"].tolist() == names


def test_downloads_file_urls() -> None:
    mo = dc.dc_run("download")
    locs = dict(zip(mo.structure["file_name"], mo.structure["file_location"], strict=True))
    assert locs["study.csv"] == "<cache>/osf.io_abcde/data/study.csv"
    assert pd.isna(locs["analysis.R"])  # code is not fetched under download = "data"
    assert list(mo.table["column_name"]) == ["id", "age", "gender", "score"]


def test_llm_passes_use_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck.datacheck import files as dc_files

    monkeypatch.setattr(dc_files, "_data_llm_classify", lambda: True)
    mo = dc.dc_run("llm", llm="basic")
    types = dict(zip(mo.structure["file_name"], mo.structure["data_type"], strict=True))
    assert types["notes.xyz"] == "documentation"
    concept = dict(zip(mo.table["column_name"], mo.table["concept"], strict=True))
    assert concept["q3"] == "reaction_time"
    assert any(
        isinstance(b, str) and b.startswith("LLM model 'mock/dc' reviewed ambiguous cases (1 file")
        for b in mo.report
    )


def test_manifest_is_written(tmp_path: Path) -> None:
    mo = dc.dc_run("basic", manifest=str(tmp_path))
    paths = mo.manifest_path
    assert paths and all(Path(p).exists() for p in paths)
    m = json.loads(Path(paths[0]).read_text(encoding="utf-8"))
    names = {f["file_name"] for f in m["files"]}
    assert "study.csv" in names

    none = dc.dc_run("none", manifest=str(tmp_path / "none"))
    assert none.manifest_path and Path(none.manifest_path[0]).exists()


def test_distribution_figure_without_matplotlib(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(h, "plotting_available", lambda: False)
    mo = dc.dc_run("basic", plot_distributions=True)
    assert "*Install the `matplotlib` package to see the distribution histograms.*" in mo.report
    assert "#### Distributions" not in report_text(dc.dc_run("basic"))


def test_distribution_figure(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("matplotlib")
    mo = dc.dc_run("basic", plot_distributions=True, max_facets=1)
    txt = report_text(mo)
    assert "#### Distributions" in txt
    assert '<img src="data:image/png;base64,' in txt
    # id, age and score are numeric with at least 4 distinct values (R: plot_specs)
    assert "Showing the first 1 of 3 numeric columns" in txt
    assert "Set `max_facets = 3` to plot them all." in txt


def test_distribution_figure_render_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def fail(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("matplotlib"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail)
    specs = [{"file": "a.csv", "col": "x", "values": [1, 2, 3, 4], "lower": None, "upper": None}]
    assert h.data_validate_dist_facets(specs) == "*Distribution figure could not be rendered.*"
    assert h.data_validate_dist_facets([]) is None


def test_report_tables() -> None:
    tables = dc.dc_run_tables("flags")
    issues = [t for t in tables if list(t.columns) == ["File", "Column", "Issues"]]
    assert len(issues) == 1
    assert issues[0]["Issues"].str.contains("<span title='").all()


# -----------------------------------------------------------------------------
# bibr export schema 12.x papers
# -----------------------------------------------------------------------------


def _same(a: Any, b: Any) -> None:
    ra, rb = a.results(), b.results()
    assert ra.keys() == rb.keys()
    for key in ra:
        va, vb = ra[key], rb[key]
        if isinstance(va, pd.DataFrame):
            pd.testing.assert_frame_equal(va, vb)
        elif isinstance(va, list):
            assert len(va) == len(vb), key
            for x, y in zip(va, vb, strict=True):
                if isinstance(x, ReportTable):
                    pd.testing.assert_frame_equal(x.data, y.data)
                else:
                    assert x == y, key
        elif isinstance(va, dict):
            assert va.keys() == vb.keys(), key
        else:
            assert va == vb, key


def test_bibr12_paper_matches_its_legacy_reading(tmp_path: Path) -> None:
    """A native 12.x paper and the same paper written/read as legacy JSON agree."""
    paper12 = pc.read(dc.ROOT / "tests" / "fixtures" / "bibr_v12_full.json")
    legacy_file = pc.paper_write(paper12, "legacy", tmp_path, schema_version=None)
    legacy = pc.read(legacy_file)
    assert pc.paper_id(paper12) == pc.paper_id(legacy) == ["demo"]
    for name in ("bibr12", "groups", "careless_two"):
        a = dc.dc_run(name, paper=paper12, careless=True)
        b = dc.dc_run(name, paper=legacy, careless=True)
        _same(a, b)


def test_bibr12_parity_golden_agrees_with_the_legacy_golden() -> None:
    """R gives the 12.x paper the same data_check result as a test paper."""

    def golden(cid: str) -> dict[str, Any]:
        g = json.loads(
            (dc.ROOT / "parity" / "golden" / "mod_data_check" / f"{cid}.json").read_text(
                encoding="utf-8"
            )
        )
        return dict(zip(g["value"]["names"], g["value"]["v"], strict=True))

    a, b = golden("data_check.bibr12"), golden("data_check.basic")
    for name in ("traffic_light", "summary_text", "report", "findings", "careless"):
        assert a[name] == b[name], name


# -----------------------------------------------------------------------------
# helpers
# -----------------------------------------------------------------------------


def test_pad_uses_display_width() -> None:
    # formatC(x, width = -(9 + 2)) pads by display width: "📊 data" is 7
    # columns wide (an emoji is two), "❓ unknown" 10
    assert h._pad(["\U0001f4ca data", "❓ unknown"]) == ["\U0001f4ca data    ", "❓ unknown "]


def test_issue_cell_merges_pii_checks() -> None:
    cell = h.dv_issue_cell(
        ["Personal info (values)", "Personal info (column name)"],
        ["Values look like emails.", "Name suggests email."],
    )
    assert cell.count("<span") == 1
    assert (
        "Personally Identifying Information — Values look like emails; Name suggests email" in cell
    )


def test_excel_inspect_handles_missing_files(tmp_path: Path) -> None:
    assert h.dv_excel_inspect(tmp_path / "nope.xlsx") is None
    assert h.dv_ods_inspect(tmp_path / "nope.ods") is None
    bad = tmp_path / "bad.ods"
    bad.write_text("not a zip")
    assert h.dv_ods_inspect(bad) is None


def test_careless_available_option() -> None:
    with local_options({"pytacheck.careless": False}):
        assert h._careless_available() is False
    assert h._careless_available() is True


def test_fixture_listing_is_current() -> None:
    """scenarios.json lists every fixture file (regenerate with make_cases.py)."""
    sc = json.loads((dc.HERE / "scenarios.json").read_text(encoding="utf-8"))
    for repo in sc["basic"]["repos"]:
        listed = set(repo["files"])
        on_disk = {
            p.relative_to(REPOS / repo["dir"]).as_posix()
            for p in (REPOS / repo["dir"]).rglob("*")
            if p.is_file()
        }
        assert listed == on_disk
    assert os.path.isdir(REPOS / "careless")


# -----------------------------------------------------------------------------
# review fixes
# -----------------------------------------------------------------------------


def test_pad_counts_r_format_widths() -> None:
    # R's format() counts a tab as 2 (its escape "\t"), a C0 control as 4, a
    # backslash as 2, a soft hyphen as 1 and U+1F7F0 (newer than R's width
    # table) as 1
    assert h._disp_width("a\tb") == 4
    assert h._disp_width("a\x01b") == 6
    assert h._disp_width("­x") == 2
    assert h._disp_width("x\U0001f7f0") == 2
    assert h._disp_width("a\\b") == 4
    assert h._disp_width("é日") == 3
    assert h._pad(["a\tb", "abcdef"], extra=2) == ["a\tb    ", "abcdef  "]


def test_integer64_columns_print_as_exact_integers() -> None:
    # fread types integers beyond 32 bits as bit64::integer64, whose
    # as.character() never switches to scientific notation
    out = dc.dc_run("review_types")
    tbl = out.table
    big = tbl.loc[(tbl["source_file"] == "types.csv") & (tbl["column_name"] == "big")]
    assert big["sample_values"].tolist() == ["100000 | 200000 | 300000 | 123456789012 | 1"]
    df = pd.DataFrame({"x": pd.Series([100000, None, 400000000000], dtype="Int64")})
    df.attrs["col_attrs"] = {"x": {"class": "integer64"}}
    assert h.col_chr(df, 0) == ["100000", None, "400000000000"]
    df.attrs = {}
    assert h.col_chr(df, 0) == ["1e+05", None, "4e+11"]


def test_careless_respondent_ids_from_an_integer64_column() -> None:
    out = dc.dc_run("review_int64", careless=True)
    assert out["careless"]["respondent"].tolist() == ["100000000004", "100000000020"]


def test_peek_zips_needs_a_single_true() -> None:
    # isTRUE(peek_zips): a truthy non-logical value does not open the zips
    with_true = dc.dc_run("archives", peek_zips=True)
    with_one = dc.dc_run("archives", peek_zips=1)
    names_true = set(with_true["structure"]["file_name"].tolist())
    names_one = set(with_one["structure"]["file_name"].tolist())
    assert "bundle.zip" not in names_true
    assert "bundle.zip" in names_one


def test_stats_frame_matches_bind_rows() -> None:
    from metacheck._r import bind_rows
    from metacheck.datacheck.columns import _col_stats, _stats_frame, data_col_stats

    cols = [
        pd.Series([1.0, 2.0, None]),
        pd.Series(["a", "b", None], dtype="string"),
        pd.Series([], dtype="float64"),
        pd.DataFrame({"a": [1, 2]}),
    ]
    fast = _stats_frame([_col_stats(c, c) for c in cols])
    ref = bind_rows([data_col_stats(c, c) for c in cols]).reset_index(drop=True)
    pd.testing.assert_frame_equal(fast, ref)


def test_zip_peek_reasons_stay_with_their_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # U99: expanding an archive drops its row and appends its contents; the
    # zip-peek reasons must follow (R keeps the old positions, so the manifest
    # could give the reason to another file)
    import metacheck.archives.zip_peek as zp
    from metacheck.modules import data_check as D

    monkeypatch.setattr(
        zp,
        "zip_decision",
        lambda url, skip_types=None, cache=False, skip_on_api_limit=False, size=None: {
            "worth": False,
            "reason": "no data",
        },
    )
    tar = tmp_path / "results.tar.gz"  # expanded next to itself: keep it out of the fixtures
    shutil.copy(REPOS / "archives" / "results.tar.gz", tar)
    files = pd.DataFrame(
        {
            "file_name": ["results.tar.gz", "stimuli.zip"],
            "file_path": ["results.tar.gz", "stimuli.zip"],
            "file_url": [None, "https://example.org/stimuli.zip"],
            "file_location": [str(tar), None],
            "data_type": ["unknown", "unknown"],
            "doc_role": [None, None],
            "data_format": [None, None],
        }
    )
    dl = D._download(files, "all", None, True, 100, 500, math.inf, False, False)
    names = dl["all_files"]["file_name"].tolist()
    assert "results.tar.gz" not in names
    reasons = dict(zip(names, dl["zip_peek_reason"], strict=True))
    assert reasons["stimuli.zip"] == "zip skipped: no data"
    assert sum(r is not None for r in reasons.values()) == 1


def test_unopened_archive_is_fetched(monkeypatch: pytest.MonkeyPatch) -> None:
    # metacheck e4b74e1 (#456): an archive not yet opened is typed "unknown", so
    # under download = "data" it was never wanted; keep_archive must turn it on
    # (R's `want & (... | keep_archive)` could only narrow `want`)
    import metacheck.archives.download as dl_mod
    from metacheck.modules import data_check as D

    fetched: list[str] = []

    def fake_download(files: pd.DataFrame, **kwargs: Any) -> pd.DataFrame:
        fetched.extend(files["file_name"].tolist())
        out = files.copy()
        out["file_location"] = None
        return out

    monkeypatch.setattr(dl_mod, "download_repo_files", fake_download)
    files = pd.DataFrame(
        {
            "file_name": ["results.tar.gz", "notes.pdf", "stimuli.png", "data.csv"],
            "file_path": ["results.tar.gz", "notes.pdf", "stimuli.png", "data.csv"],
            "file_url": [f"https://example.org/{n}" for n in ("a", "b", "c", "d")],
            "file_location": [None] * 4,
            "data_type": ["unknown", "unknown", "materials", "data"],
            "doc_role": [None] * 4,
            "data_format": [None, None, None, "tabular"],
        }
    )
    dl = D._download(files.copy(), "data", None, False, 100, 500, math.inf, False, False)
    assert dl["want"] == [True, False, False, True]
    assert fetched == ["results.tar.gz", "data.csv"]
    # with download = "none" nothing is wanted, archives included
    fetched.clear()
    dl = D._download(files.copy(), "none", None, False, 100, 500, math.inf, False, False)
    assert dl["want"] == [False] * 4
    assert fetched == []


def test_an_archive_in_a_renv_folder_is_not_fetched_nor_unpacked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # metacheck 0.4.4.29: renv/library/ holds installed R packages, not data; unpacking
    # renv_0.17.3.tar.gz stopped on a path past the Windows limit of 260 characters
    import metacheck.archives.download as dl_mod
    from metacheck.modules import data_check as D

    fetched: list[str] = []

    def fake_download(files: pd.DataFrame, **kwargs: Any) -> pd.DataFrame:
        fetched.extend(files["file_name"].tolist())
        out = files.copy()
        out["file_location"] = None
        return out

    monkeypatch.setattr(dl_mod, "download_repo_files", fake_download)
    files = pd.DataFrame(
        {
            "file_name": ["renv_0.17.3.tar.gz", "results.tar.gz"],
            "file_path": ["renv/library/renv_0.17.3.tar.gz", "results.tar.gz"],
            "file_url": ["https://example.org/a", "https://example.org/b"],
            "file_location": [None, None],
            "data_type": ["unknown", "unknown"],
            "doc_role": [None, None],
            "data_format": [None, None],
        }
    )
    dl = D._download(files.copy(), "data", None, False, 100, 500, math.inf, False, False)
    assert dl["want"] == [False, True]
    assert fetched == ["results.tar.gz"]

    # one already on disk is left as it is, not unpacked
    tar = tmp_path / "renv_0.17.3.tar.gz"
    shutil.copy(REPOS / "archives" / "results.tar.gz", tar)
    on_disk = files.copy()
    on_disk["file_location"] = [str(tar), None]
    dl = D._download(on_disk, "data", None, False, 100, 500, math.inf, False, False)
    assert "renv_0.17.3.tar.gz" in dl["all_files"]["file_name"].tolist()


def test_an_archive_unpacks_within_what_is_left_of_the_repositorys_budget(
    tmp_path: Path,
) -> None:
    # metacheck 0.4.4.29 (#699): the budget saw only the archive's packed size, and the files
    # unpacked from it were not limited. Each archive is unpacked within what is left, and
    # the repository is named among those over their budget
    import warnings

    from metacheck.archives.download import _repo_cache_subdir
    from metacheck.modules import data_check as D

    repo = "https://example.org/repo-699-budget"
    with local_options(
        {
            "metacheck.repo_cache.notified": True,
            "metacheck.repo_cache.session_dir": str(tmp_path / "session"),
        }
    ):
        folder = Path(_repo_cache_subdir(repo, cache=False))
        folder.mkdir(parents=True)
        z = folder / "bundle.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("a.csv", "a,b\n1,2\n")
            zf.writestr("b.csv", "a,b\n3,4\n")
        files = pd.DataFrame(
            {
                "repo_url": [repo],
                "file_name": ["bundle.zip"],
                "file_path": ["bundle.zip"],
                "file_url": [f"{repo}/bundle.zip"],
                "file_location": [str(z)],
                "file_size": [float(z.stat().st_size)],
                "data_type": ["unknown"],
                "doc_role": [None],
                "data_format": [None],
            }
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            # a budget the folder already fills: no file may be unpacked
            dl = D._download(files.copy(), "all", None, True, 100, 1e-5, math.inf, False, False)
        gated = dl["gated_repos"]
        assert gated is not None and gated["repo_url"].tolist() == [repo]
        msg = gated["message"].iloc[0]
        assert "per-repository budget: unpacked the smallest files from bundle.zip" in msg
        assert "2 files omitted" in msg
        assert any("per-repository budget" in str(w.message) for w in caught)
        assert not (Path(str(z) + ".contents") / "a.csv").exists()
        assert dl["all_files"]["file_location"].isna().all()

        # a budget with room: both files are unpacked and nothing is reported
        dl = D._download(files.copy(), "all", None, True, 100, 500, math.inf, False, False)
        assert dl["gated_repos"] is None
        assert sorted(dl["all_files"]["file_name"]) == ["a.csv", "b.csv"]


def test_peek_zips_default_and_forwarded_keywords(monkeypatch: pytest.MonkeyPatch) -> None:
    """peek_zips defaults to TRUE; cache and skip_on_api_limit reach the zip peek (issue #427)."""
    import inspect

    import metacheck.archives.zip_peek as zp
    from metacheck.modules import data_check as D

    assert inspect.signature(D.data_check).parameters["peek_zips"].default is True
    seen: dict[str, object] = {}

    def fake(
        url: str,
        skip_types: object = None,
        cache: bool = False,
        skip_on_api_limit: bool = False,
        size: object = None,
    ):
        seen.update(cache=cache, skip_on_api_limit=skip_on_api_limit, size=size)
        return {"worth": False, "reason": "no data"}

    monkeypatch.setattr(zp, "zip_decision", fake)
    files = pd.DataFrame(
        {
            "file_name": ["stimuli.zip"],
            "file_path": ["stimuli.zip"],
            "file_url": ["https://example.org/stimuli.zip"],
            "file_location": [None],
            "file_size": [4096.0],
            "data_type": ["unknown"],
            "doc_role": [None],
            "data_format": [None],
        }
    )
    D._download(files, "all", None, True, 100, 500, math.inf, True, True)
    # the listed size saves the peek a HEAD request (metacheck d52b3fd)
    assert seen == {"cache": True, "skip_on_api_limit": True, "size": 4096.0}


# -----------------------------------------------------------------------------
# counts of one (UPSTREAM_ISSUES U82) and empty input (U79)
# -----------------------------------------------------------------------------


def test_careless_counts_of_one_are_singular(tmp_path: Path) -> None:
    # metacheck: "1 distinct respondent were flagged", "1 file contain survey data"
    _write_csv(make_careless_survey(), tmp_path / "dc_careless" / "data" / "survey.csv")
    assert "1 distinct respondent was flagged for **straightlining**" in report_text(
        run_dir(tmp_path / "dc_careless", careless=True)
    )
    skipped = report_text(run_dir(tmp_path / "dc_careless", careless_pkg=False, careless=True))
    assert "1 file contains survey data with an identifier" in skipped


def test_spreadsheet_counts_of_one_are_singular(tmp_path: Path) -> None:
    # metacheck: "1 merged range (A7:B7) break", "1 column is empty or have a blank header"
    details = set(run_dir(make_excel_repo(tmp_path)).findings["detail"].dropna())
    assert "1 merged range (A7:B7) breaks the rectangular grid." in details
    assert "1 column is empty or has a blank header." in details
    assert any(d.startswith("2 cells have a fill colour") for d in details)


def test_one_colour_coded_cell_is_singular(tmp_path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill

    wb = Workbook()
    ws = wb.active
    ws.append(["id", "val"])
    ws.append([1, 2])
    ws.cell(row=2, column=2).fill = PatternFill("solid", fgColor="FFFFCC00")
    wb.save(tmp_path / "one.xlsx")
    found = h.dv_spreadsheet_findings(
        pd.DataFrame({"file_name": ["one.xlsx"], "file_location": [str(tmp_path / "one.xlsx")]})
    )
    assert found["findings"]["detail"].tolist() == [
        "1 cell has a fill colour; if the colour carries information, it is lost on CSV export."
    ]


def test_one_qualtrics_preview_row_is_singular(tmp_path: Path) -> None:
    # metacheck: "(1 row look like previews/unfinished responses to review)"
    d = _qualtrics_repo(tmp_path)
    survey = d / "data" / "survey.csv"
    lines = survey.read_text(encoding="utf-8").splitlines()
    cells = lines[3].split(",")
    cells[1] = '"1"'  # the first response is a survey preview (Status 1)
    lines[3] = ",".join(cells)
    survey.write_text("\n".join(lines) + "\n", encoding="utf-8")
    text = run_dir(d).summary_text
    assert "(1 row looks like a preview or unfinished response to review)" in text


@pytest.mark.parametrize("empty", [pc.paper, lambda: pc.PaperList([])], ids=["paper", "list"])
def test_empty_paper_gives_the_na_result(empty: Any) -> None:
    # metacheck's repo_check stops on paper() and paperlist()
    paper = empty()
    mo = module_run(paper, "data_check")
    assert mo.traffic_light == "na"
    assert mo.summary_text == "We found no files to analyse."
    ids = [] if isinstance(paper, pc.PaperList) else [paper.paper_id]
    assert mo.summary_table["paper_id"].tolist() == ids


def test_brief_report_leaves_out_study_groups_and_demographics(tmp_path: Path) -> None:
    # a brief report is about what to improve: how the files were grouped into
    # studies, and which columns hold demographics, stay in the full report
    # (metacheck 98105f6; pytacheck drops them when rendering, D128)
    from metacheck.report.report import _summary_row

    pd.DataFrame({
        "id": range(1, 7), "Age": [21, 25, 30, 22, 28, 35],
        "Gender": ["Male", "female", "Female", "male", "Male", "Female"],
        "score": [1.2, 3.4, 2.2, 4.1, 3.3, 2.8],
    }).to_csv(tmp_path / "study1_data.csv", index=False)  # fmt: skip
    (tmp_path / "README.md").write_text("Data for study 1.\n")
    mo = run_local(tmp_path)
    full = _summary_row(mo, brief=False)
    assert "study group" in full.items and "demographic column" in full.items
    brief = _summary_row(mo, brief=True)
    assert "study group" not in brief.items and "did not get an answer" not in brief.items
    assert "demographic" not in brief.items
    assert "We found 1 tabular data file" in brief.items
    assert brief.items.count("\n-  ") == full.items.count("\n-  ") - 1


def test_brief_summary_drops_the_unanswered_study_group_sentence() -> None:
    from metacheck.report.brief import _brief_summary_text

    text = (
        "\n-  We found 2 files."
        "\n-  We grouped the files into 2 study groups (ex1, ex2), plus 1 collection-level "
        "file (README/ro-crate metadata)."
        "\n-  The study-group step did not get an answer for 3 files (the model request "
        "failed); they were grouped by the fallback rules instead. All columns are named."
        " We detected demographic columns for Age, Gender."
    )
    assert _brief_summary_text("data_check", text) == (
        "\n-  We found 2 files. All columns are named."
    )
    assert _brief_summary_text("repo_check", text) == text
