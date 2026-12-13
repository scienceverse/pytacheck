"""data_check synchronised with metacheck 0.5.2.26 (from 0.4.4.40).

Mirrors the new module tests of tests/testthat/test-data-checks.R (#733, #756, #758,
DC-3, the sheets of a workbook, duplicate column names, Git LFS pointers, the shape,
level and relations of columns) and the new tests/testthat/test-data-validate-helpers.R
(the helpers of the module's data-validation part, in metacheck.modules._data_check).
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from metacheck.modules import _data_check as h

from .test_data_check import _write_csv, make_careless_survey, report_text, run_local


def _na(x: object) -> bool:
    return x is None or x is pd.NA or (isinstance(x, float) and x != x)


# -- workbooks -----------------------------------------------------------------------


def _three_sheets(path: Path) -> Path:
    """alpha, beta and gamma; gamma has an empty row."""
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for s in ("alpha", "beta", "gamma"):
        ws = wb.create_sheet(s)
        ws.append(["id", "v"])
        rows = (
            [[1, 1], [2, 2], [None, None], [4, 4]]
            if s == "gamma"
            else [[i, i] for i in range(1, 5)]
        )
        for r in rows:
            ws.append(r)
    wb.save(path)
    return path


def _reorder_first_sheet_to_sheet3(path: Path) -> None:
    """Show "gamma" (stored in sheet3.xml) first: workbook.xml lists it first and
    workbook.xml.rels maps the first sheet's relation to sheet3.xml, as openxlsx's
    worksheetOrder() writes it."""
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    wb = parts["xl/workbook.xml"].decode("utf-8")
    sheets = re.findall(r"<sheet [^>]*/>", wb)
    names = [re.search(r'name="([^"]+)"', s).group(1) for s in sheets]  # type: ignore[union-attr]
    assert names == ["alpha", "beta", "gamma"]
    ns = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    new = [
        f'<sheet {ns} name="gamma" sheetId="3" r:id="rId1"/>',
        f'<sheet {ns} name="alpha" sheetId="1" r:id="rId2"/>',
        f'<sheet {ns} name="beta" sheetId="2" r:id="rId3"/>',
    ]
    block = "".join(sheets)
    if block not in wb:  # sheets written with whitespace between them
        start, end = wb.index(sheets[0]), wb.index(sheets[-1]) + len(sheets[-1])
        block = wb[start:end]
    parts["xl/workbook.xml"] = wb.replace(block, "".join(new)).encode("utf-8")
    rels = parts["xl/_rels/workbook.xml.rels"].decode("utf-8")
    targets = {"rId1": "sheet3.xml", "rId2": "sheet1.xml", "rId3": "sheet2.xml"}

    def fix(m: re.Match[str]) -> str:
        rel = m.group(0)
        rid = re.search(r'Id="([^"]+)"', rel).group(1)  # type: ignore[union-attr]
        if rid in targets and "worksheet" in rel:
            rel = re.sub(r"sheet\d+\.xml", targets[rid], rel)
        return rel

    parts["xl/_rels/workbook.xml.rels"] = re.sub(r"<Relationship [^>]*/>", fix, rels).encode(
        "utf-8"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in parts.items():
            z.writestr(n, b)


def _twelve_sheets(path: Path) -> list[str]:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    sheets = [f"s{i:02d}" for i in range(1, 13)]
    for i, s in enumerate(sheets, 1):
        ws = wb.create_sheet(s)
        ws.append(["id", "score"])
        if s == "s02":
            rows = [[1, 3], [2, 5], [None, None], [4, 9]]
        else:
            rows = [[k, v + i] for k, v in zip(range(1, 5), (2, 4, 6, 8), strict=True)]
        for r in rows:
            ws.append(r)
    wb.save(path)
    return sheets


def test_dv_excel_inspect_gives_the_sheets_in_the_order_of_the_workbook(tmp_path: Path) -> None:
    path = _three_sheets(tmp_path / "reordered.xlsx")
    _reorder_first_sheet_to_sheet3(path)
    obs = h.dv_excel_inspect(str(path))
    assert obs is not None
    assert list(obs) == ["sheets"]
    assert [s["name"] for s in obs["sheets"]] == ["gamma", "alpha", "beta"]
    assert [s["empty_rows"] for s in obs["sheets"]] == [1, 0, 0]
    assert list(obs["sheets"][0]) == ["name", "color_cells", "merges", "empty_rows", "empty_cols"]
    # a file that is not there, or is no workbook
    assert h.dv_excel_inspect(str(tmp_path / "none.xlsx")) is None
    (tmp_path / "bad.xlsx").write_text("not a zip\n", encoding="utf-8")
    assert h.dv_excel_inspect(str(tmp_path / "bad.xlsx")) is None


def test_dv_excel_inspect_names_the_right_sheet_of_more_than_nine(tmp_path: Path) -> None:
    # sorted as text, sheet10.xml comes before sheet2.xml
    sheets = _twelve_sheets(tmp_path / "twelve.xlsx")
    obs = h.dv_excel_inspect(str(tmp_path / "twelve.xlsx"))
    assert obs is not None
    assert [s["name"] for s in obs["sheets"]] == sheets
    assert [i for i, s in enumerate(obs["sheets"], 1) if s["empty_rows"] > 0] == [2]


def test_dv_ods_inspect_counts_the_empty_rows_and_columns_of_a_sheet() -> None:
    # written by readODS::write_ods(data.frame(id = c(1, 2, NA, 4), v = .., e = NA))
    path = Path(__file__).parent / "fixtures" / "empty_row_col.ods"
    obs = h.dv_ods_inspect(str(path))
    assert obs is not None
    assert len(obs["sheets"]) == 1
    sheet = obs["sheets"][0]
    assert list(sheet) == ["name", "color_cells", "merges", "empty_rows", "empty_cols"]
    assert sheet["empty_rows"] == 1
    assert sheet["empty_cols"] == 1
    assert sheet["color_cells"] == 0
    assert h.dv_ods_inspect(str(path.with_name("none.ods"))) is None


def test_dv_ods_col_letter_gives_spreadsheet_column_letters() -> None:
    assert h.dv_ods_col_letter([1, 26, 27, 52, 703]) == ["A", "Z", "AA", "AZ", "AAA"]


def test_dv_careless_by_respondent_is_empty_when_every_flagged_row_has_no_id() -> None:
    block_df = pd.DataFrame(
        {
            "scale": "ugds (1-5, 19 items)",
            "respondent": pd.Series([None, None], dtype="string"),
            "longstring": [19, 19],
            "irv": 0.0,
            "reason": "straightlining",
            "n_items": 19,
            "straight_cut": 16,
            "scale_range": "1-5",
            "source_file": "s2.omv",
        }
    )
    obs = h.dv_careless_by_respondent(block_df)
    assert len(obs) == 0
    assert list(obs.columns) == [
        "respondent",
        "source_file",
        "n_blocks_flagged",
        "scales",
        "reasons",
        "max_longstring",
        "irv",
        "short_scale_only",
        "threshold",
    ]


def test_dv_careless_block_names_a_respondent_without_an_id_by_the_row_number() -> None:
    rng = np.random.default_rng(1)
    block = pd.DataFrame(rng.integers(1, 6, size=(40, 8)), columns=[f"V{i}" for i in range(1, 9)])
    # rows 5, 6 and 9 straightline with the same answers; 5 and 6 have no id, 9 an empty one
    block.iloc[[4, 5, 8], :] = 3
    ids: list[str | None] = [str(i) for i in range(1, 41)]
    ids[4] = ids[5] = None
    ids[8] = ""
    obs = h.dv_careless_block(block, ids, "1-5", "q")
    assert obs is not None
    assert set(obs["respondent"]) == {"row 5", "row 6", "row 9"}
    # and they stay three respondents
    obs["source_file"] = "survey.csv"
    by_resp = h.dv_careless_by_respondent(obs)
    assert set(by_resp["respondent"]) == {"row 5", "row 6", "row 9"}


# -- the module ------------------------------------------------------------------------


def _findings_rows(mo: object, check: str) -> pd.DataFrame:
    f = mo.findings  # type: ignore[attr-defined]
    return f[f["column"].isna() & (f["check"] == check)]


def test_reports_a_spreadsheet_finding_under_the_name_of_its_own_sheet(tmp_path: Path) -> None:
    # twelve sheets, only s02 has an empty row inside the data. The sheet files were
    # sorted as text (sheet1, sheet10, sheet11, sheet12, sheet2, ...)
    (tmp_path / "d" / "data").mkdir(parents=True)
    _twelve_sheets(tmp_path / "d" / "data" / "twelve.xlsx")
    mo = run_local(tmp_path / "d")
    assert _findings_rows(mo, "Empty rows")["label"].tolist() == ["s02"]


def test_names_the_sheets_of_a_workbook_whose_sheets_were_put_in_another_order(
    tmp_path: Path,
) -> None:
    (tmp_path / "d" / "data").mkdir(parents=True)
    path = _three_sheets(tmp_path / "d" / "data" / "reordered.xlsx")
    _reorder_first_sheet_to_sheet3(path)
    mo = run_local(tmp_path / "d")
    assert _findings_rows(mo, "Empty rows")["label"].tolist() == ["gamma"]


def test_a_table_with_column_names_but_no_rows_is_set_aside(tmp_path: Path) -> None:
    # a jsPsych result file read as a table: one column per field, no rows (#756)
    d = tmp_path / "d"
    d.mkdir()
    (d / "empty.csv").write_text(",".join(f"trial_{i}" for i in range(1, 2001)) + "\n")
    pd.DataFrame({"x": range(1, 21), "y": range(20, 0, -1)}).to_csv(d / "full.csv", index=False)
    mo = run_local(d)
    st = mo.structure
    empty = st[st["file_name"] == "empty.csv"].iloc[0]
    assert not empty["tabular_usable"]
    assert empty["non_tabular_reason"] == "the file has no data rows or columns"
    assert bool(st.loc[st["file_name"] == "full.csv", "tabular_usable"].iloc[0])
    assert set(mo.table["source_file"]) == {"full.csv"}


def test_names_straightliners_without_an_id_by_their_row_number(tmp_path: Path) -> None:
    # every straightliner has a missing id: grouping by id left them out (#758).
    # Rows 51 and 53 give the same answers, but are two people.
    df = make_careless_survey()
    df = pd.concat([df, df.iloc[[50]]], ignore_index=True)
    df["participant_id"] = df["participant_id"].astype("Int64")
    df.loc[[50, 52], "participant_id"] = pd.NA
    _write_csv(df, tmp_path / "d" / "data" / "survey.csv")
    mo = run_local(tmp_path / "d", careless=True)
    assert set(mo.careless["respondent"]) == {"row 51", "row 53"}
    assert (mo.careless["max_longstring"] == 10).all()


def test_counts_a_git_lfs_pointer_once_when_a_file_listing_is_set_aside(tmp_path: Path) -> None:
    # after a table that lists the other files was set aside as documentation, the
    # pointer was counted again as a file that was "not downloaded"
    d = tmp_path / "d"
    d.mkdir()
    (d / "large_data.csv").write_text(
        "version https://git-lfs.github.com/spec/v1\noid sha256:ab\nsize 734003200\n"
    )
    pd.DataFrame({"id": range(1, 13), "score": range(12, 0, -1)}).to_csv(
        d / "study1.csv", index=False
    )
    (d / "notes.txt").write_text("notes\n")
    pd.DataFrame(
        {
            "type": ["data", "data", "doc"],
            "file": ["large_data.csv", "study1.csv", "notes.txt"],
        }
    ).to_csv(d / "files.csv", index=False)
    mo = run_local(d)
    assert "1 file is a Git LFS pointer" in mo.summary_text
    assert "not downloaded" not in mo.summary_text


def _two_studies(d: Path) -> None:
    rng = np.random.default_rng(4)
    for s in (1, 2):
        _write_csv(
            pd.DataFrame(
                {
                    "participant_id": range(1, 1501),
                    "rt": np.round(rng.normal(600, 80, 1500)),
                    "age": rng.integers(18, 61, 1500),
                }
            ),
            d / "data" / f"study{s}.csv",
        )


def test_tables_beyond_max_previews_size_keep_their_first_1000_rows(tmp_path: Path) -> None:
    from metacheck.modules.data_check import _frame_mb

    d = tmp_path / "d"
    _two_studies(d)
    # by default both tables are kept whole
    mo = run_local(d)
    assert [len(p) for p in mo.previews.values()] == [1500, 1500]
    assert len(mo.previews_partial) == 0
    # room for one table and a half: the second is kept with its first 1000 rows
    one_mb = _frame_mb(next(iter(mo.previews.values())))
    mo = run_local(d, max_previews_size=1.5 * one_mb)
    assert [len(p) for p in mo.previews.values()] == [1500, 1000]
    second = list(mo.previews)[1]
    assert mo.previews_partial["source_file"].tolist() == [second]
    assert mo.previews_partial["n_rows"].tolist() == [1500]
    assert mo.previews_partial["kept_rows"].tolist() == [1000]
    # its columns are still described from all its rows
    partial = mo.table[mo.table["source_file"] == second]
    assert (partial["n"] == 1500).all()
    assert "could not be kept whole in memory" in report_text(mo)
    # with no room at all, each table keeps its first 1000 rows
    mo = run_local(d, max_previews_size=0)
    assert [len(p) for p in mo.previews.values()] == [1000, 1000]


def test_checks_both_of_two_columns_that_have_the_same_name(tmp_path: Path) -> None:
    # the second "contact" column holds e-mail addresses; the values of the first
    # column were checked twice and those of the second never
    d = tmp_path / "d"
    (d / "data").mkdir(parents=True)
    lines = ["id,contact,contact,score,age"]
    lines += [f"{i},none,person{i}@example.org,{i},{20 + i}" for i in range(1, 13)]
    (d / "data" / "d.csv").write_text("\n".join(lines) + "\n")
    mo = run_local(d)
    assert mo.table["column_name"].tolist() == ["id", "contact", "contact", "score", "age"]
    pii = mo.findings[mo.findings["check"] == "Personal info (values)"]
    assert pii["column"].tolist() == ["contact"]
    assert mo.demographics["column"].tolist() == ["age"]


def test_checks_a_trial_level_file_it_can_read_like_other_data_files(tmp_path: Path) -> None:
    # a jsPsych file was held out of every check, though nothing else read it (DC-3)
    d = tmp_path / "d"
    (d / "data").mkdir(parents=True)
    lines = ["rt,trial_type,trial_index,email"]
    lines += [
        f"{500 + i},html-keyboard-response,{i - 1},person{i}@example.org" for i in range(1, 13)
    ]
    (d / "data" / "task.csv").write_text("\n".join(lines) + "\n")
    # an Inquisit file is not read as a table: recognised, and said to be unchecked
    (d / "data" / "task.iqdat").write_text(
        "date\ttime\tsubject\tblockcode\ttrialcode\tlatency\n1\t2\t3\tb\tt\t400\n"
    )
    mo = run_local(d)
    assert mo.summary_table["data_file_n"].tolist() == [1]
    assert mo.summary_table["column_n"].tolist() == [4]
    pii = mo.findings[mo.findings["column"] == "email"]
    assert (pii["source_file"] == "task.csv").all()
    assert "Personal info (values)" in set(pii["check"])
    assert "2 trial-level data files" in mo.summary_text
    assert "they are checked like other data files" in mo.summary_text
    assert (
        "1 of them is in a format we cannot read as a table, so it was not checked"
        in mo.summary_text
    )


def test_col_shape_level_gives_the_shape_and_a_level_only_with_evidence(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    n = 40
    d = pd.DataFrame(
        {
            "pid": [f"P{i:03d}" for i in range(1, n + 1)],
            "row": range(1, n + 1),
            "rt_ms": rng.choice(np.arange(200, 2001), n, replace=False),
            "half": ["a"] * (n // 2) + ["b"] * (n // 2),
            "good": rng.integers(1, 8, n),
            "moral": rng.integers(1, 8, n),
            "kind": rng.integers(1, 8, n),
            "fair": rng.integers(1, 8, n),
            "children": rng.integers(0, 5, n),
            "score": np.round(rng.normal(size=n), 2),
        }
    )
    for v in ("good", "moral", "kind", "fair"):
        d.loc[[0, 1], v] = [1, 7]
    _write_csv(d, tmp_path / "d" / "data" / "study.csv")
    cols = run_local(tmp_path / "d").table

    def get(v: str, what: str) -> object:
        return cols.loc[cols["column_name"] == v, what].iloc[0]

    assert not cols["measurement_level"].isna().any()
    # every value differs: text, or whole numbers without gaps
    assert get("pid", "shape") == "all different"
    assert get("pid", "role") == "identifier"
    assert get("row", "role") == "identifier"
    # whole numbers that all differ but have gaps are a measure
    assert get("rt_ms", "role") == "measure"
    # every value equally often: set by the design
    assert get("half", "shape") == "two values"
    assert get("half", "role") == "design"
    # four neighbouring columns with the same range are rating items
    for v in ("good", "moral", "kind", "fair"):
        assert get(v, "shape") == "few whole numbers"
        assert get(v, "measurement_level") == "ordinal"
        assert get(v, "level_source") == "neighbouring columns with the same range"
    # a few whole numbers on their own: rating, codes or count, so unknown
    assert get("children", "measurement_level") == "unknown"
    assert get("children", "level_source") == "none"
    # decimals: interval or ratio, not known which
    assert get("score", "shape") == "signed numbers"
    assert get("score", "measurement_level") == "continuous"


def test_finds_codes_paired_with_text_scale_scores_and_the_unit_of_a_table(
    tmp_path: Path,
) -> None:
    rng = np.random.default_rng(3)
    n_p, n_t = 20, 6
    long = pd.DataFrame(
        {
            "row": range(1, n_p * n_t + 1),
            "subjID": np.repeat([f"s{i:02d}" for i in range(1, n_p + 1)], n_t),
            "age": np.repeat(rng.integers(18, 61, n_p), n_t),
            "sex": np.repeat(rng.choice(["f", "m"], n_p), n_t),
            "cnd": [1, 2, 3] * (n_p * n_t // 3),
            "cond": ["low", "middle", "high"] * (n_p * n_t // 3),
            "yes_no": [0, 1] * (n_p * n_t // 2),
            "answer": ["no", "yes"] * (n_p * n_t // 2),
            "rt": np.round(rng.uniform(300, 900, n_p * n_t)),
        }
    )
    items = pd.DataFrame(
        rng.integers(1, 6, size=(60, 4)), columns=[f"rse_{i}" for i in range(1, 5)]
    )
    wide = pd.concat(
        [pd.DataFrame({"Response.ID": [f"R_{i:03d}" for i in range(1, 61)]}), items], axis=1
    )
    wide["rse_mean"] = items.mean(axis=1).round(2)
    wide["rse_total"] = items.sum(axis=1)
    wide["other"] = np.round(rng.normal(size=60), 2)
    data = tmp_path / "d" / "data"
    _write_csv(long, data / "long.csv")
    _write_csv(wide, data / "wide.csv")
    _write_csv(wide.iloc[:10], data / "small.csv")
    # every participant answers every item: neither identifier is the unit alone
    crossed = pd.DataFrame(
        {
            "item_id": [f"word{i:02d}" for i in range(1, 13)] * 10,
            "subjID": np.repeat([f"s{i:02d}" for i in range(1, 11)], 12),
        }
    )
    crossed["frequency"] = np.tile(np.round(rng.uniform(1, 7, 12), 2), 10)
    crossed["rt"] = np.round(rng.uniform(300, 900, 120))
    _write_csv(crossed, data / "crossed.csv")
    # two participants in each group: the group's identifier repeats, and a text
    # column of codes differs in every row
    dyads = pd.DataFrame(
        {
            "label": [f"p{i:03d}" for i in range(1, 81)],
            "group_id": np.repeat([f"g{i:02d}" for i in range(1, 41)], 2),
            "comment": [f"answer number {i} of the session" for i in range(1, 81)],
            "payoff": np.round(rng.uniform(size=80), 2),
        }
    )
    _write_csv(dyads, data / "dyads.csv")
    # ... but not a column of sentences that differs in every row
    _write_csv(dyads.drop(columns="label"), data / "groups.csv")
    cols = run_local(tmp_path / "d").table
    base = cols["source_file"].map(lambda p: Path(str(p)).name)

    def get(file: str, v: str, what: str) -> object:
        return cols.loc[(base == file) & (cols["column_name"] == v), what].iloc[0]

    # codes that pair one to one with a text column are categories, with labels
    assert get("long.csv", "cnd", "labels_from") == "cond"
    assert get("long.csv", "cnd", "measurement_level") == "nominal"
    assert get("long.csv", "cnd", "level_source") == "pairs one to one with a text column"
    assert json.loads(str(get("long.csv", "cnd", "paired_labels"))) == {
        "1": "low",
        "2": "middle",
        "3": "high",
    }
    # two values pair by coincidence too often: not used
    assert _na(get("long.csv", "yes_no", "labels_from"))
    # a column that equals the mean or the sum of the items is their score
    assert get("wide.csv", "rse_mean", "score_of") == "mean of 4 items: rse_1 to rse_4"
    assert get("wide.csv", "rse_total", "score_of") == "sum of 4 items: rse_1 to rse_4"
    assert get("wide.csv", "rse_total", "measurement_level") == "continuous"
    assert get("wide.csv", "rse_total", "level_source") == "equals the mean or sum of items"
    assert _na(get("wide.csv", "other", "score_of"))
    # the unit: an identifier by its name; the row number decides nothing
    assert set(cols.loc[base == "long.csv", "table_kind"]) == {"several rows per unit"}
    assert get("long.csv", "rt", "unit_column") == "subjID"
    assert get("long.csv", "rt", "rows_per_unit") == n_t
    assert get("long.csv", "rt", "unit_evidence") == "identifier by its name"
    # two identifiers that repeat are units together, when they tell the rows apart
    assert get("crossed.csv", "rt", "table_kind") == "one row per combination of units"
    assert get("crossed.csv", "rt", "unit_column") == "item_id + subjID"
    assert get("crossed.csv", "rt", "rows_per_unit") == 1
    assert "together they tell 100% of the rows apart" in str(
        get("crossed.csv", "rt", "unit_evidence")
    )
    assert get("wide.csv", "other", "table_kind") == "one row per unit"
    assert get("wide.csv", "other", "unit_column") == "Response.ID"
    assert get("small.csv", "other", "table_kind") == "few rows"
    # a text column of codes that differs in every row comes before an identifier
    # that repeats; a column of sentences does not
    assert get("dyads.csv", "payoff", "table_kind") == "one row per unit"
    assert get("dyads.csv", "payoff", "unit_column") == "label"
    assert get("dyads.csv", "payoff", "unit_evidence") == "every value differs"
    assert get("groups.csv", "payoff", "table_kind") == "several rows per unit"
    assert get("groups.csv", "payoff", "unit_column") == "group_id"
