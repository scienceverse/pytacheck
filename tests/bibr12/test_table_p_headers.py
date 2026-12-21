"""The same printed table can have a folded or an expanded contents grid."""

from __future__ import annotations

from copy import deepcopy

import pandas as pd
import pytest

import metacheck as pc
from metacheck.statout.match_table import _table_tests
from metacheck.text.extract import extract_p_values


def _paper(rows: list[list[str]], depth: int, html: str | None = None) -> pc.Paper:
    paper = pc.test_paper(["Results.", "Table 2. Comparisons."])
    paper.info["schema_version"] = "13.0"
    paper.table = pd.DataFrame(
        {
            "table_id": [2],
            "section_id": [1],
            "text_id": [2],
            "contents": [deepcopy(rows)],
            "header_rows": [depth],
            "html": [html],
            "caption": ["Comparisons"],
        }
    )
    return paper


@pytest.mark.parametrize("folded", [True, False])
def test_shared_and_translated_p_columns_keep_the_first_result_and_printed_names(
    folded: bool,
) -> None:
    label = "DIF test P\u2010value"
    html = (
        "<table><thead><tr><th>Item</th><th colspan='2'>DIF test P\u2010value</th>"
        "<th colspan='2'>Model</th></tr><tr><th>Item</th><th>Age group</th>"
        "<th>Education group</th><th>Odds ratio</th><th>Valor P</th></tr></thead>"
        "<tbody><tr><td>A</td><td>.32</td><td>.32</td><td>.64</td><td>&lt;.01</td></tr>"
        "<tr><td>B</td><td>.08</td><td>.43</td><td>.22</td><td>.15</td></tr></tbody></table>"
    )
    heading = [
        "Item",
        label + " / Age group",
        label + " / Education group",
        "Model / Odds ratio",
        "Model / Valor P",
    ]
    headers = (
        [heading]
        if folded
        else [
            ["Item", label, label, "Model", "Model"],
            ["Item", "Age group", "Education group", "Odds ratio", "Valor P"],
        ]
    )
    rows = [*headers, ["A", ".32", ".32", ".64", "<.01"], ["B", ".08", ".43", ".22", ".15"]]
    paper = _paper(rows, 2, html)
    values = extract_p_values(paper)
    assert values["p_value"].tolist() == [0.32, 0.32, 0.01, 0.08, 0.43, 0.15]
    assert values["p_comp"].tolist() == ["=", "=", "<", "=", "=", "="]
    assert set(values["place"]) == {"table_cell"}
    assert set(values["text_id"]) == {2}
    tests = _table_tests(paper)
    assert [row["text_id"] for row in tests] == [-2000001, -2000002]
    for row in tests:
        assert [c["family"] for c in row["components"]] == ["p", "p", "or", "p"]
        assert [c["name"] for c in row["components"]] == heading[1:]
    assert paper.table["contents"].iloc[0] == rows
    assert paper.table["header_rows"].tolist() == [2]


def test_only_explicit_p_labels_and_shared_group_headings_type_a_p_column() -> None:
    header = [
        "Age group",
        "Education group",
        "Model / Age group",
        "Model / Education group",
        "P-value / OR",
        "P-value / F",
        "P-value / 95% CI",
        "P-value / 1",
        "P-value / -",
        "P-value / Age group",
        "Other test P-value / Education group",
        "Difference in p-values / Age group",
        "Difference in p-values / Education group",
        "w- value",
        "valor pre",
        "Mean valor p",
        "p- value",
        "valor\u00a0P",
        "F",
    ]
    paper = _paper([header, [".65"] * 16 + [".12", ".21", "p = .38"]], 1)
    assert extract_p_values(paper)["p_value"].tolist() == [0.12, 0.21, 0.38]
    components = _table_tests(paper)[0]["components"]
    assert [c["name"] for c in components if c["family"] == "p"] == header[16:18]


def test_group_columns_share_the_complete_parent_and_respect_boundaries() -> None:
    headers = [
        "A / P-values / Group 1",
        "A / P-values / Group 2",
        "A / P-values / Group 3",
        "A / P-values / F",
        "A / P-values / Group 4",
        "B / P-values / Group 5",
        "",
        "P-value / Control group",
        "P-value / Control group",
    ]
    paper = _paper([headers, [".2", ".3", ".4", ".5", ".6", ".7", ".8", ".9", ".1"]], 1)
    assert extract_p_values(paper)["p_value"].tolist() == [0.2, 0.3, 0.4]
    cells = _table_tests(paper)[0]["components"]
    assert [cell["name"] for cell in cells] == headers[:4]
    assert [cell["family"] for cell in cells] == ["p", "p", "p", "F"]


def test_adjusted_p_columns_stay_distinct_from_estimates_and_notes() -> None:
    header = [
        "Model / Adj.p",
        "Adj.\u00a0P",
        "Adjusted P",
        "Adjusted p\u2011value",
        "p.adj",
        "Adj. odds ratio",
        "Adj. R²",
        "Adjusted coefficient",
        "Adjusted probability",
        "Threshold for Adj.p",
        "Adj.p for comparison",
        "FDR adjustment",
        "95% CI",
    ]
    paper = _paper([header, [".14", "<.01", ">.05", ".14", ".23"] + [".66"] * 8], 1)
    values = extract_p_values(paper)
    assert values["p_value"].tolist() == [0.14, 0.01, 0.05, 0.14, 0.23]
    assert values["p_comp"].tolist() == ["=", "<", ">", "=", "="]
    cells = _table_tests(paper)[0]["components"]
    assert [c["name"] for c in cells if c["family"] == "p"] == header[:5]


def test_merged_interval_requires_both_labels_and_three_separate_values() -> None:
    header = ["A / 95% CI Adj.p", "B / CI Adjusted P", "C / 95% CI", "D / Odds ratio"]
    rows = [
        header,
        [".13–.52 .74", "-2.52 – -1.60 < .01*", ".21–.45 .81", ".24"],
        [".50–.36 .92", ".45 .88", ".12", ".17"],
        [".21–.47", ".22–.77.82", "", ""],
        [".25–.81 2.24", ".21–.72 .86 .37", "", ""],
        [".26–.73", "0.61", "", ""],
        [".10–.31 .74", ".20–.71 >.05", "", ""],
    ]
    paper = _paper(rows, 1)
    values = extract_p_values(paper)
    assert values["p_value"].tolist() == [0.74, 0.01, 0.74, 0.05]
    assert values["p_comp"].tolist() == ["=", "<", "=", ">"]
    cells = _table_tests(paper)[0]["components"]
    assert [c["family"] for c in cells[:6]] == ["ci_lower", "ci_upper", "p"] * 2
    assert [c["value"] for c in cells[:6]] == [0.13, 0.52, 0.74, -2.52, -1.60, 0.01]
    assert [cells[2]["name"], cells[5]["name"]] == header[:2]
    assert cells[5]["censored"] == "<"
    assert paper.table["contents"].iloc[0] == rows


def test_repeated_panel_headings_keep_duplicate_values_and_row_positions() -> None:
    rows = [
        ["Effect", "A / F", "A / Adj.p", "B / F", "B / Adj.p"],
        ["X", ".31", ".43", ".52", ".43"],
        ["Panel 2", "C", "C", "D", "D"],
        ["Effect", "Adj.p", "F", "Adj.p", "F"],
        ["Y", ".43", ".34", ">.05", ".51"],
    ]
    paper = _paper(rows, 1)
    assert extract_p_values(paper)["p_value"].tolist() == [0.43, 0.43, 0.43, 0.05]
    tests = _table_tests(paper)
    assert [r["text_id"] for r in tests] == [-2000001, -2000004]
    assert [c["name"] for c in tests[1]["components"]] == [
        "C / Adj.p",
        "C / F",
        "D / Adj.p",
        "D / F",
    ]
    assert [c["family"] for c in tests[1]["components"]] == ["p", "F", "p", "F"]
    assert paper.table["contents"].iloc[0] == rows


def test_partial_or_numeric_panel_headings_cannot_switch_columns() -> None:
    rows = [
        ["Effect", "A / F", "A / p", "B / F", "B / p"],
        ["X", ".31", ".43", ".52", ".43"],
        ["Note", "C", "C", "D", "D"],
        ["Reminder", "p", "F", "p", ""],
        ["Y", ".34", ".17", ".51", ".18"],
        ["Z", ".21", ".21", ".23", ".23"],
        ["Note", "p", "F", "p", "F"],
        ["W", ".24", ".19", ".56", ".29"],
    ]
    assert extract_p_values(_paper(rows, 1))["p_value"].tolist() == [
        0.43,
        0.43,
        0.17,
        0.18,
        0.21,
        0.23,
        0.19,
        0.29,
    ]
