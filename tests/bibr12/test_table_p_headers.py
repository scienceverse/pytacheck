"""The same printed table can have a folded or an expanded contents grid."""

from __future__ import annotations

from copy import deepcopy

import pandas as pd
import pytest

import metacheck as pc
from metacheck.statout.match_table import _ci_p_parts, _table_header_families, _table_tests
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


@pytest.mark.parametrize(
    ("header", "families"),
    [
        # a hyphen that ends the spanner does not join it to the slash
        (["Pre- / Adj.p", "Post – / P‑value"], ["p", "p"]),
        # equal neighbours are typed alike once the heading covers two different groups
        (["P-value / Control group"] * 2 + ["P-value / Treatment group"], ["p"] * 3),
        (["P-value / Group 1", "P-value / Group 2", "P-value / Group 2"], ["p"] * 3),
        (["P-value / Group 2", "P-value / Group 2"], [None, None]),
        (["P-value / Group 9", "P-value / Group 10", "P-value / Group 11a"], ["p"] * 3),
        (["P-value / Group ii", "P-value / Group iii"], ["p", "p"]),
        (["P-value / Group mean", "P-value / Group size"], [None, None]),
        (["Adj.p / Age group", "Adj.p / Education group"], ["p", "p"]),
        (["Valores p / Group A", "Valores p / Group B"], ["p", "p"]),
        (["Model 1 / p / Group A", "Model 1 / p / Group B"], ["p", "p"]),
        (["Model 1 / p / Group A", "Model 2 / p / Group B"], [None, None]),
    ],
)
def test_a_shared_p_heading_types_all_of_its_group_columns_or_none(
    header: list[str], families: list[str | None]
) -> None:
    assert _table_header_families(["Item", *header])[1:] == families


@pytest.mark.parametrize(
    ("cell", "parts"),
    [
        ("0–.52 .74", ("0", ".52", ".74")),
        ("-2 – 5 .03", ("-2", "5", ".03")),
        ("–2.52 – –1.60 .04", ("-2.52", "-1.60", ".04")),
        ("−2.52–1.60 < .001", ("-2.52", "1.60", "< .001")),
        (".13–.52 1.2e-4", (".13", ".52", "1.2e-4")),
        (".13–.52 3 × 10−5*", (".13", ".52", "3 × 10-5")),
        (".13–.52 ≤ .01", (".13", ".52", "≤ .01")),
        ("5 – 2 .03", None),
        ("1-2 3", None),
        ("2–5.03", None),
        ("0–.52", None),
    ],
)
def test_an_interval_with_a_p_value_is_split_as_printed(
    cell: str, parts: tuple[str, str, str] | None
) -> None:
    assert _ci_p_parts(cell) == parts


@pytest.mark.parametrize("label", ["95% CI p", "95% CI, Adj.p", "CI and p-value", "95%CI Adj. p"])
def test_both_readers_split_a_column_of_intervals_and_p_values(label: str) -> None:
    paper = _paper([["Effect", label], ["X", "-2 – 5 ≤ .01"], ["Y", ".13–.52 1.2e-4"]], 1)
    values = extract_p_values(paper)
    assert values["p_value"].tolist() == [0.01, 0.00012]
    assert values["p_comp"].tolist() == ["≤", "="]
    cells = [cell for test in _table_tests(paper) for cell in test["components"]]
    assert [cell["value"] for cell in cells] == [-2, 5, 0.01, 0.13, 0.52, 0.00012]
    assert [cell["censored"] for cell in cells] == ["", "", "<", "", "", ""]


def test_the_headings_of_a_later_panel_hold_no_values() -> None:
    rows = [
        ["Effect", "A / F", "A / Adj.p", "B / F", "B / Adj.p"],
        ["X", ".31", ".43", ".52", ".43"],
        ["Panel 2", "0.5s", "0.5s", "0.8s", "0.8s"],
        ["Effect", "Adj.p", "F", "Adj.p", "F"],
        ["Y", ".43", ".34", "<.01", ".51"],
    ]
    paper = _paper(rows, 1)
    assert extract_p_values(paper)["p_value"].tolist() == [0.43, 0.43, 0.43, 0.01]
    assert [test["text_id"] for test in _table_tests(paper)] == [-2000001, -2000004]


@pytest.mark.parametrize("rows_before", [0, 1])
@pytest.mark.parametrize(
    ("header", "spanners", "leaves"),
    [
        # the same label with other spaces and hyphens
        ("A / F|A / Adj.\u00a0p|B / F|B / Adj.\u00a0p", "C|C|D|D", "Adj. p|F|Adj. p|F"),
        ("A / F|A / p‑value|B / F|B / p‑value", "C|C|D|D", "p - value|F|p-value|F"),
        # intervals and p-values in one column
        ("A / F|A / 95% CI p|B / F|B / 95% CI p", "C|C|D|D", "95% CI p|F|95% CI p|F"),
        # a column with a spanner of its own, and columns without one
        ("Size / N|A / F|A / p|B / F|B / p", "Size|C|C|D|D", "N|p|F|p|F"),
        ("N|A / F|A / p|B / F|B / p", "N|C|C|D|D", "N|p|F|p|F"),
        ("Level|A / F|A / p|B / F|B / p", "|C|C|D|D", "Level|p|F|p|F"),
        ("|A / F|A / p|B / F|B / p", "|C|C|D|D", "|p|F|p|F"),
    ],
)
def test_a_later_panel_is_found_in_its_usual_layouts(
    header: str, spanners: str, leaves: str, rows_before: int
) -> None:
    names = leaves.split("|")
    cells = {"F": "7.31", "95% CI p": ".13–.52 .24", "N": "40", "Level": "low", "": "low"}
    rows = [
        ["Effect", *header.split("|")],
        *[["X", *[".62"] * len(names)]] * rows_before,
        ["Panel 2", *spanners.split("|")],
        ["Effect", *names],
        ["Y", *(cells.get(name, ".24") for name in names)],
    ]
    paper = _paper(rows, 1)
    assert extract_p_values(paper)["p_value"].tolist()[-2:] == [0.24, 0.24]
    last = _table_tests(paper)[-1]
    assert last["text_id"] == -2000003 - rows_before
    typed = [cell for cell in last["components"] if cell["family"] in ("p", "F")]
    assert [(cell["name"][:4], cell["family"], cell["value"]) for cell in typed] == [
        ("C / ", "p", 0.24),
        ("C / ", "F", 7.31),
        ("D / ", "p", 0.24),
        ("D / ", "F", 7.31),
    ]


def test_row_labels_under_a_blank_panel_heading_are_not_values() -> None:
    rows = [
        ["Predictor", "A / b", "A / p", "B / b", "B / p"],
        ["", "C", "C", "D", "D"],
        ["", "p", "b", "p", "b"],
        ["50%", ".24", "1.31", ".17", "2.42"],
    ]
    paper = _paper(rows, 1)
    paper.table["caption"] = ["Correlates of growth"]
    (test,) = _table_tests(paper)
    assert [cell["family"] for cell in test["components"]] == ["p", "b", "p", "b"]


def test_one_spanner_over_the_whole_table_does_not_switch_columns() -> None:
    rows = [
        ["Effect", "A / F", "A / p", "B / F", "B / p"],
        ["Panel 2", "C", "C", "C", "C"],
        ["Effect", "p", "F", "p", "F"],
        ["Y", ".34", ".17", ".51", ".18"],
    ]
    assert extract_p_values(_paper(rows, 1))["p_value"].tolist() == [0.17, 0.18]
