"""data_check's checks synchronised with metacheck 0.5.2.26 (from 0.4.4.40).

Mirrors the new tests of tests/testthat/test-data-checks.R for the column checks, the header
row, the numeric share of a table and trial-level files. Positions from
``_detect_header_row()`` are 0-based (R's minus one).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from metacheck.datacheck.checks import (
    _bh_is_trial_level_file,
    _detect_header_row,
    _numeric_col_fraction,
    data_check_constant,
    data_check_scale_values,
    data_promote_header_row,
)
from metacheck.datacheck.files import data_read_head


def test_a_documented_missing_data_code_does_not_widen_the_scale() -> None:
    # a codebook that lists 1 to 7 and 99 ("no answer"): a 55 was not reported,
    # because every whole number from 1 to 99 became valid
    x = [*list(range(1, 8)) * 10, 55, 99]
    for valid in ([1, 7, 99], [*range(1, 8), 99]):
        r = data_check_scale_values(x, declared=[99], valid_values=valid, infer=False)
        assert r["problem"]
        assert list(r["values"]) == [55]  # the documented 99 itself is valid
        assert (r["lower"], r["upper"]) == (1, 7)
    # also when the code is not declared as missing, but is a usual one
    r = data_check_scale_values(x, valid_values=[*range(1, 8), 99], infer=False)
    assert list(r["values"]) == [55]
    # a missing-data code that continues the scale is a scale point: 97 to 99 of a 1-99 scale
    r = data_check_scale_values(
        [*list(range(1, 100)) * 2, 150], valid_values=list(range(1, 100)), infer=False
    )
    assert list(r["values"]) == [150]
    assert (r["lower"], r["upper"]) == (1, 99)
    # codes far apart: the whole numbers between them are not written out
    r = data_check_scale_values([*list(range(1, 8)) * 10, 55], valid_values=[1, 7, 99999999])
    assert list(r["values"]) == [55]


def test_a_factor_level_that_no_value_has_is_not_a_second_value() -> None:
    r = data_check_constant(pd.Categorical(["a"] * 12, categories=["a", "b"]))
    assert r["problem"]
    assert not r["near"]
    assert "Column is constant" in r["message"]


def test_bh_is_trial_level_file_gives_the_same_answer_for_every_separator(tmp_path: Path) -> None:
    # the header line was split at commas only, so the same jsPsych data with
    # tabs or semicolons was not recognised
    df = pd.DataFrame(
        {
            "trial_type": "html-keyboard-response",
            "trial_index": [0, 1, 2],
            "time_elapsed": [1200, 2500, 3900],
            "rt": [512, 640, 498],
        }
    )
    df.to_csv(tmp_path / "js.csv", index=False)
    df.to_csv(tmp_path / "js.tsv", sep="\t", index=False)
    df.to_csv(tmp_path / "js_semicolon.csv", sep=";", decimal=",", index=False)
    df.to_csv(tmp_path / "js_tab.txt", sep="\t", index=False)
    for f in ("js.csv", "js.tsv", "js_semicolon.csv", "js_tab.txt"):
        assert _bh_is_trial_level_file(str(tmp_path / f)), f
    (tmp_path / "plain.tsv").write_text("a\tb\tc\n1\t2\t3\n", encoding="utf-8")
    assert not _bh_is_trial_level_file(str(tmp_path / "plain.tsv"))
    (tmp_path / "notes.txt").write_text(
        "The trial_type, the rt and the trial_index are described below.\n", encoding="utf-8"
    )
    assert not _bh_is_trial_level_file(str(tmp_path / "notes.txt"))


def test_numeric_col_fraction_counts_the_columns_that_hold_only_numbers() -> None:
    df = pd.DataFrame(
        {
            "a": ["1", " 2 ", ""],
            "b": ["x", "1", "2"],
            "c": ["", None, ""],
            "d": ["1e3", "-4", "3.5"],
        }
    )
    assert _numeric_col_fraction(df) == 0.5
    # a table without a text column
    assert _numeric_col_fraction(pd.DataFrame({"a": [1, 2], "b": [None, None]})) == 0.5
    assert _numeric_col_fraction(pd.DataFrame()) == 0


def _rows(*rows: list[object]) -> list[list[str]]:
    return [[str(v) for v in r] for r in rows]


def test_header_row_on_the_first_row_or_no_header() -> None:
    plain = _rows(["id", "rt", "acc"], [1, 512, 1], [2, 640, 0], [3, 498, 1])
    assert _detect_header_row(plain)["header_row"] == 0
    # a file of numbers without a header: no row of data becomes the header
    numbers = _rows([1, 1, 3, 2], [2, 1, 4, 2], [3, 2, 3, 1], [4, 2, 1, 1])
    assert _detect_header_row(numbers)["header_row"] == 0
    text = _rows(
        ["author", "design", "country"],
        ["Barry", "review", "USA"],
        ["Lee", "trial", "Korea"],
        ["Smit", "review", "NL"],
    )
    assert _detect_header_row(text)["header_row"] == 0


def test_header_row_below_a_title_or_a_banner() -> None:
    titled = _rows(
        ["Exported by lab software", "", ""],
        ["id", "rt", "acc"],
        [1, 512, 1],
        [2, 640, 0],
        [3, 498, 1],
    )
    assert _detect_header_row(titled)["header_row"] == 1
    banner = _rows(
        ["CDA", "CDA", "CDA", "CDA"],
        ["Participant", "Reject", "-100", "0"],
        [1, 0, 0.2, 0.4],
        [2, 0, 0.1, 0.3],
        [3, 1, 0.5, 0.2],
    )
    assert _detect_header_row(banner)["header_row"] == 1


def test_header_row_below_titles_of_a_table_of_text() -> None:
    text_titled = _rows(
        ["Table 1", "", "", ""],
        ["Study characteristics", "", "", ""],
        ["", "", "", ""],
        ["Author", "Design", "Level", "Country"],
        ["Barry", "review", "school", "USA"],
        ["Lee", "trial", "home", "Korea"],
        ["Smit", "review", "school", "NL"],
    )
    det = _detect_header_row(text_titled)
    assert det["header_row"] == 3
    assert det["data_row"] == 4
    assert det.get("names") is None
    # ... but not the first line of a block of notes, which names fewer columns
    # than a row below it fills
    notes = _rows(
        ["About this study", "", ""],
        ["Start", "April 2022", ""],
        ["End", "May 2023", ""],
        ["Instrument", "Source", "Translation"],
        ["Sleep", "adapted", "own"],
    )
    assert _detect_header_row(notes)["header_row"] == 0
    # ... and not when the row below the title holds a number: that is data
    text_data = _rows(
        ["Table 1", "", "", ""],
        ["Barry", "2015", "school", "USA"],
        ["Lee", "2016", "home", "Korea"],
        ["Smit", "2017", "school", "NL"],
    )
    assert _detect_header_row(text_data)["header_row"] == 0


def test_header_of_two_and_three_rows() -> None:
    two_rows = _rows(
        ["ID", "Easy", "", "", "Hard", "", ""],
        ["", "M", "SD", "N", "M", "SD", "N"],
        [1, 0.5, 0.1, 20, 0.7, 0.2, 21],
        [2, 0.4, 0.2, 22, 0.6, 0.1, 19],
        [3, 0.6, 0.1, 21, 0.8, 0.3, 20],
    )
    det = _detect_header_row(two_rows)
    assert det["header_row"] == 1
    assert det["names"] == [
        "ID",
        "Easy: M",
        "Easy: SD",
        "Easy: N",
        "Hard: M",
        "Hard: SD",
        "Hard: N",
    ]
    # a column without a name in the row of names takes the nearest label above it
    # (not the title, which names no column)
    three_rows = _rows(
        ["Results of the first task", "", "", "", "", "", ""],
        ["Participant", "Minutes", "Accuracy", "", "", "", ""],
        ["", "", "Old", "", "New", "", ""],
        ["", "", "small", "large", "small", "large", "all"],
        ["p1", 25, 0.5, 0.6, 0.7, 0.8, 0.65],
        ["p2", 31, 0.4, 0.5, 0.6, 0.7, 0.55],
        ["p3", 28, 0.6, 0.7, 0.8, 0.9, 0.75],
    )
    det = _detect_header_row(three_rows)
    assert det["header_row"] == 3
    assert det["names"] == [
        "Participant",
        "Minutes",
        "Old: small",
        "Old: large",
        "New: small",
        "New: large",
        "all",
    ]


def test_a_row_of_question_texts_between_header_and_data_is_left_out() -> None:
    labelled = _rows(
        ["pid", "", "q1", "q2"],
        ["", "choice", "How important is a?", "How important is b?"],
        [1, 2, 3, 4],
        [2, 1, 5, 4],
        [3, 2, 2, 1],
        [4, 1, 3, 3],
    )
    # the header is on the first row here: the rule leaves such a table alone
    assert _detect_header_row(labelled)["header_row"] == 0
    labelled = [["", "Ratings of the first task", "", ""], *labelled]
    det = _detect_header_row(labelled)
    assert det["header_row"] == 1
    assert det["data_row"] == 3
    assert det["names"] == ["pid", "choice", "q1", "q2"]


WANT = ["ID", "Easy: M", "Easy: SD", "Easy: N", "Hard: M", "Hard: SD", "Hard: N"]


def test_a_table_is_read_with_the_names_of_a_header_of_two_rows() -> None:
    df = pd.DataFrame(
        {
            "a": ["", "1", "2", "3"],
            "b": ["M", "0.5", "0.4", "0.6"],
            "c": ["SD", "0.1", "0.2", "0.1"],
            "d": ["N", "20", "22", "21"],
            "e": ["M", "0.7", "0.6", "0.8"],
            "f": ["SD", "0.2", "0.1", "0.3"],
            "g": ["N", "21", "19", "20"],
        }
    )
    raw = [["ID", "Easy", "", "", "Hard", "", ""], *[list(df.iloc[i]) for i in range(len(df))]]
    res = data_promote_header_row(df, raw_rows=raw)
    assert res["promoted"] == 1
    assert list(res["df"].columns) == WANT
    assert len(res["df"]) == 3
    assert all(pd.api.types.is_numeric_dtype(res["df"][c]) for c in res["df"].columns)


def test_a_workbook_is_read_with_the_names_of_a_header_of_two_rows(tmp_path: Path) -> None:
    pytest.importorskip("openpyxl")
    rows = [
        ["Results of the first study", "", "", "", "", "", ""],
        ["ID", "Easy", "", "", "Hard", "", ""],
        ["", "M", "SD", "N", "M", "SD", "N"],
    ]
    rows += [
        [str(i), str(0.5 + i / 100), "0.1", str(20 + i), str(0.7 + i / 100), "0.2", str(30 + i)]
        for i in range(1, 9)
    ]
    f = tmp_path / "two_rows.xlsx"
    pd.DataFrame(rows).to_excel(f, header=False, index=False)
    got = data_read_head(str(f), n_rows=float("inf"))
    assert got is not None
    assert list(got.columns) == WANT
    assert len(got) == 8
    # (the cells of this file are text: the values are the numbers written)
    assert [float(v) for v in got["ID"]] == [float(i) for i in range(1, 9)]
    assert [float(v) for v in got["Hard: N"]] == [float(i) for i in range(31, 39)]
