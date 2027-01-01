"""The cells of a paper's tables as text (port of ``test-table-text.R``)."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.statout.match_reported import match_reported_output
from metacheck.text.extract import extract_eq, extract_p_values
from metacheck.text.extract_tests import extract_tests
from metacheck.text.table_text import Cell, is_table_line, table_cells, table_lines

REGRESSION = [
    ["Predictor", "b (SE)", "\u03b2", "t", "p"],
    ["Conflict", "0.41 (0.08)", "0.29", "5.25", "< .001"],
    ["Negative events", "0.01 (0.09)", "0.01", "0.11", ".91"],
]
WRITTEN = [
    ["Measure", "Group A", "Group B", "Difference"],
    ["Accuracy", "0.81", "0.74", "t(21) = 2.28, p = .025, d = 0.48"],
    ["Speed", "512", "530", "t(21) = 0.40, p = .69"],
]
CONFLICT = "Conflict, 0.41 (0.08), \u03b2 = 0.29, t = 5.25, p < .001"


def _paper(rows: list[list[str]], paper_id: str | None = None) -> pc.Paper:
    p = pc.test_paper(["Results of the study.", "Table 1. Models."])
    p.table = pd.DataFrame(
        {
            "table_id": pd.Series([1], dtype="Int64"),
            "section_id": pd.Series([1], dtype="Int64"),
            "text_id": pd.Series([2], dtype="Int64"),
            "header_rows": pd.Series([1], dtype="Int64"),
            "html": pd.Series([None], dtype="string"),
            "caption": pd.Series(["Models"], dtype="string"),
            "contents": pd.Series([rows], dtype=object),
        }
    )
    if paper_id:
        p.paper_id = paper_id
    return p


def _cells(rows: list[list[str]]) -> list[Cell]:
    return table_cells(_paper(rows))


def _lines(*rows: list[str]) -> list[str]:
    return table_lines(_paper(list(rows)))["text"].tolist()


def test_each_cell_has_the_heading_of_its_column() -> None:
    cells = _cells(REGRESSION)
    assert [(c.row, c.col) for c in cells] == [(r, c) for r in (1, 2) for c in range(1, 6)]
    assert [c.header for c in cells[:5]] == REGRESSION[0]
    assert [c.family for c in cells if c.col == 5] == ["p", "p"]
    assert [c.family for c in cells if c.col == 1] == [None, None]
    assert {c.text_id for c in cells} == {2}


def test_empty_cells_and_tables_without_rows() -> None:
    rows = [["Predictor", "t", "p"], ["Conflict", "", "< .001"]]
    assert [c.cell for c in _cells(rows)] == ["Conflict", "< .001"]
    assert _cells(rows[:1]) == []
    assert len(table_lines(_paper(rows[:1]))) == 0
    none = pc.test_paper("A paper without a table.")
    none["table"] = None
    assert table_cells(none) == []
    assert len(table_lines(none)) == 0


def test_a_row_is_one_line() -> None:
    lines = table_lines(_paper(REGRESSION))
    assert lines["text"].tolist() == [
        CONFLICT,
        "Negative events, 0.01 (0.09), \u03b2 = 0.01, t = 0.11, p = .91",
    ]
    assert lines["cells"].iloc[0] == "Conflict | 0.41 (0.08) | 0.29 | 5.25 | < .001"
    assert lines["text_id"].tolist() == [1_000_010_001, 1_000_010_002]
    assert lines["paragraph_id"].tolist() == lines["text_id"].tolist()
    assert [is_table_line(i) for i in (*lines["text_id"], 2, None)] == [True, True, False, False]
    assert set(lines["place"]) == {"table_cell"}
    assert set(lines["table_text_id"]) == {2}


@pytest.mark.parametrize(
    ("rows", "want"),
    [
        # more than one value, a marker, or a count
        (
            [
                ["Item", "p", "d", "Sig."],
                ["A", "0", "0.52**", "n.s."],
                ["B", "note", "0.18a", ".03"],
            ],
            ["A, 0, d = 0.52, p = n.s.", "B, note, d = 0.18, p = .03"],
        ),
        # a statistic headed in words is written with its symbol
        (
            [
                ["Effect", "t-value", "F ratio", "Z score", "Chi-square", "Sig."],
                ["Conflict", "5.25", "27.56", "2.10", "4.41", ".03"],
            ],
            ["Conflict, t = 5.25, F = 27.56, z = 2.10, \u03c72 = 4.41, p = .03"],
        ),
        (
            [["Effect", "t", "Cohen's d"], ["Conflict", "5.25", "0.76"]],
            ["Conflict, t = 5.25, Cohen's d = 0.76"],
        ),
        # degrees of freedom in the heading, or in a cell of their own
        (
            [["Effect", "t(48)", "F(1, 30)", "p"], ["Conflict", "5.25", "4.20", ".001"]],
            ["Conflict, t(48) = 5.25, F(1, 30) = 4.20, p = .001"],
        ),
        (
            [["Effect", "t", "df", "p"], ["Conflict", "0.70", "262.99", ".48"]],
            ["Conflict, t(262.99) = 0.70, p = .48"],
        ),
        (
            [["Effect", "Chi-square", "df", "Sig."], ["Model", "9.61", "2", ".008"]],
            ["Model, \u03c72(2) = 9.61, p = .008"],
        ),
        (
            [["Effect", "F", "df", "p"], ["Group", "4.20", "1, 30", ".049"]],
            ["Group, F(1, 30) = 4.20, p = .049"],
        ),
        (
            [["Effect", "NumDF", "DenDF", "F"], ["Group", "1", "30", "4.20"]],
            ["Group, F(1, 30) = 4.20"],
        ),
        # one value only is left as it stands
        (
            [["Effect", "F", "df", "p"], ["Group", "4.20", "1", ".049"]],
            ["Group, F = 4.20, df = 1, p = .049"],
        ),
        # several tests in a row: a cell for each, or no telling whose it is
        (
            [["Effect", "A / t", "A / df", "B / t", "B / df"], ["C", "2.10", "48", "3.00", "47"]],
            ["C, t(48) = 2.10, t(47) = 3.00"],
        ),
        (
            [["Effect", "A / t", "B / t", "df"], ["C", "2.10", "3.00", "47"]],
            ["C, t = 2.10, t = 3.00, df = 47"],
        ),
        # an F test takes its second degrees of freedom from the Error row below it
        (
            [
                ["Effect", "df", "MS", "F", "p"],
                ["Group", "1", "3.2", "4.20", ".049"],
                ["Error", "30", "0.8", "", ""],
                ["Time", "2", "1.2", "3.10", ".05"],
                ["Residuals", "60", "0.4", "", ""],
            ],
            [
                "Group, 3.2, F(1, 30) = 4.20, p = .049",
                "Error, df = 30, 0.8",
                "Time, 1.2, F(2, 60) = 3.10, p = .05",
                "Residuals, df = 60, 0.4",
            ],
        ),
        # in brackets, below a heading that says so
        (
            [["Effect", "t (df)", "F (df)"], ["Conflict", "5.25 (48)", "4.20 (1, 30)"]],
            ["Conflict, t(48) = 5.25, F(1, 30) = 4.20"],
        ),
        ([["Effect", "t"], ["Conflict", "5.25 (48)"]], ["Conflict, 5.25 (48)"]),
        # a heading across the table is written once; equal numbers are no heading
        (
            [["Effect", "t", "p"], ["Between subjects"] * 3, ["C", "5.25", ".003"], ["12"] * 3],
            ["Between subjects", "C, t = 5.25, p = .003", "12, t = 12, 12"],
        ),
        # Elsevier's star and a raised dot as decimal point
        (
            [
                ["Effect", "t", "p"],
                ["A", "5.25 \u204e\u204e", ".003 \u204e"],
                ["B", "2\u00b710", "0\u00b704"],
            ],
            ["A, t = 5.25, p = .003", "B, t = 2.10, p = 0.04"],
        ),
        # the fit of a model below its coefficients is no coefficient (only in Python)
        (
            [
                ["", "b", "t"],
                ["Age", "0.20", "2.10"],
                ["Adj. R\u00b2", "0.82", "0.71"],
                ["N", "106", "98"],
            ],
            ["Age, b = 0.20, t = 2.10", "Adj. R\u00b2, 0.82, 0.71", "N, 106, 98"],
        ),
        ([["", "b", "t"], ["N", "0.20", "2.10"]], ["N, b = 0.20, t = 2.10"]),
    ],
)
def test_how_a_row_is_written(rows: list[list[str]], want: list[str]) -> None:
    assert _lines(*rows) == want


def test_a_list_of_papers_and_the_row_as_it_stands() -> None:
    lines = table_lines(pc.PaperList([_paper(REGRESSION, "a"), _paper(WRITTEN, "b")]))
    assert lines["paper_id"].tolist() == ["a", "a", "b", "b"]
    assert lines["text"].iloc[2] == "Accuracy, 0.81, 0.74, t(21) = 2.28, p = .025, d = 0.48"
    joined = table_lines(_paper([["Effect", "t", "df"], ["Conflict", "0.70", "26"]]))
    assert joined["cells"].tolist() == ["Conflict | 0.70 | 26"]


def test_text_search_reads_the_rows() -> None:
    p = _paper(REGRESSION)
    (found,) = pc.text_search(p, "Conflict").to_dict("records")
    assert (found["text"], found["place"]) == (CONFLICT, "table_cell")
    assert (found["table_id"], found["text_id"]) == (1, 1_000_010_001)
    assert len(pc.text_search(p, "Conflict", tables=False)) == 0
    assert "place" not in pc.text_search(p, "Results", tables=False).columns
    places = ["body", "table_note", "table_cell", "table_cell"]
    assert pc.text_search(p)["place"].tolist() == places
    matches = pc.text_search(p, "t = [0-9.]+", return_="match")
    assert matches["text"].tolist() == ["t = 5.25", "t = 0.11"]
    # a table row is a paragraph of its own
    (found,) = pc.text_search(p, "events", return_="paragraph").to_dict("records")
    assert found["text"].startswith("Negative events")
    assert found["paragraph_id"] == 1_000_010_002


def test_text_tables_are_searched_as_before() -> None:
    assert pc.text_search(["one test", "two"], "test") == ["one test"]
    found = pc.text_search(pd.DataFrame({"text": ["one test", "two"], "text_id": [1, 2]}), "test")
    assert found["text"].tolist() == ["one test"]
    assert "place" not in found.columns


@pytest.mark.parametrize("options", [{}, {"expand_to": "paragraph"}])
def test_text_expand_gives_the_row(options: dict[str, Any]) -> None:
    p = _paper(REGRESSION)
    found = pc.text_search(p, "Negative events")
    assert pc.text_expand(found, p, **options)["expanded"].tolist() == found["text"].tolist()


def test_equations_tests_and_p_values() -> None:
    p = _paper(WRITTEN)
    eq = extract_eq(p)
    assert eq["lhs"].tolist() == ["t", "p", "d", "t", "p"]
    assert set(eq["text_id"]) == {1_000_010_001, 1_000_010_002}
    assert len(extract_eq(p, tables=False)) == 0

    tests = extract_tests(p)
    assert tests["reported"].tolist() == [
        "t(21) = 2.28, p = .025, d = 0.48",
        "t(21) = 0.40, p = .69",
    ]
    assert len(extract_tests(p, tables=False)) == 0

    values = extract_p_values(p)  # listed once, at the caption
    assert values["p_value"].tolist() == [0.025, 0.69]
    assert set(values["place"]) == {"table_cell"}
    assert set(values["text_id"]) == {2}


def test_modules_read_the_tests_in_a_table() -> None:
    es = pc.module_run(_paper(WRITTEN), "stat_effect_size")
    assert es.table["test_text"].tolist() == ["t(21) = 2.28", "t(21) = 0.40"]
    assert es.table["es"].iloc[0] == "d = 0.48"
    assert pd.isna(es.table["es"].iloc[1])
    assert len(pc.module_run(_paper(WRITTEN), "stat_check").table) == 2
    # b or beta in the same row is the effect size of a test in that row
    es = pc.module_run(_paper(REGRESSION), "stat_effect_size")
    assert es.table["es"].tolist() == ["\u03b2 = 0.29", "\u03b2 = 0.01"]


def test_a_row_is_matched_once_with_the_output_of_an_analysis() -> None:
    out = pd.DataFrame(
        {
            "source_file": "analysis.R",
            "analysis": "t.test",
            "result_id": "r1",
            "name": ["t", "df", "p"],
            "value": ["2.28", "21", "0.025"],
        }
    )
    found = match_reported_output(_paper(WRITTEN), out, include_tables=True)
    assert (found["text_id"] == -1_000_001).sum() == 1
    assert (found["text_id"] < 0).all()
    assert len(match_reported_output(_paper(WRITTEN), out, include_tables=False)) == 0
