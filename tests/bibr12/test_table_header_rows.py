"""Tables with several header rows (port of test-table-header-rows.R).

Since export schema 12.7, bibr joins these rows in the first row of ``contents``, and
``header_rows`` counts the rows they take in ``html``; in older files it counts rows of
``contents``. bibr's example export is read in test_reader_contract.py.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.statout.match_table import (
    _table_contents_depths,
    _table_split_header,
    _table_tests,
)
from metacheck.stats.core import _table_cell_stat_rows
from metacheck.text.extract import extract_p_values
from tests.httpmock import UPSTREAM_TESTS

JOINED = [["Item", "Unadjusted / b", "Unadjusted / p", "Adjusted / b", "Adjusted / p"]]
PRINTED = [
    ["Item", "Unadjusted", "Unadjusted", "Adjusted", "Adjusted"],
    ["Item", "b", "p", "b", "p"],
]
RESULTS = [["A", "0.64", "<.001", "0.52", ".032"], ["B", "0.22", ".150", "0.18", ".210"]]


def _paper(
    rows: list[list[str]], header_rows: Any, version: Any = "13.0", html: str | None = None
) -> pc.Paper:
    p = pc.test_paper(["Results.", "Table 2. Comparisons."])
    info = p.info.copy()
    info["schema_version"] = [version]
    p.info = info
    p.table = pd.DataFrame(
        {
            "table_id": pd.Series([2], dtype="Int64"),
            "section_id": pd.Series([1], dtype="Int64"),
            "text_id": pd.Series([2], dtype="Int64"),
            "header_rows": pd.Series([header_rows], dtype="Int64"),
            "html": pd.Series([html], dtype="string"),
            "caption": pd.Series(["Comparisons"], dtype="string"),
            "contents": pd.Series([rows], dtype=object),
        }
    )
    return p


@pytest.mark.parametrize(
    ("rows", "version"),
    [(JOINED + RESULTS, "13.0"), (PRINTED + RESULTS, "12.6"), (PRINTED + RESULTS, "12.6.1")],
)
def test_a_joined_header_and_a_grid_with_every_header_row_give_the_same_cells(
    rows: list[list[str]], version: str
) -> None:
    p = _paper(rows, 2, version)
    values = extract_p_values(p)
    assert values["p_value"].tolist() == [0.001, 0.032, 0.15, 0.21]
    assert values["p_comp"].tolist() == ["<", "=", "=", "="]
    assert set(values["place"]) == {"table_cell"}

    tests = _table_tests(p)
    assert [t["text_id"] for t in tests] == [-2000001, -2000002]
    for test in tests:
        assert [c["family"] for c in test["components"]] == ["b", "p", "b", "p"]
        assert [c["name"] for c in test["components"]] == JOINED[0][1:]


@pytest.mark.parametrize("version", ["12.7", "12.10", "13.0"])
def test_each_paper_of_a_list_goes_by_its_own_schema_version(version: str) -> None:
    old = _paper([*PRINTED, RESULTS[0]], 2, "12.6")
    new = _paper(JOINED + RESULTS, 2, version)
    none = pc.test_paper("A paper without a table.")
    for p in (old, new, none):  # also under the same id
        p.paper_id = "same"
    first, both = [0.001, 0.032], [0.001, 0.032, 0.15, 0.21]
    assert extract_p_values(pc.PaperList([old, none, new]))["p_value"].tolist() == first + both
    assert extract_p_values(pc.PaperList([new, old]))["p_value"].tolist() == both + first
    assert _table_contents_depths(pc.PaperList([old, none, new])) == [2, 1]


@pytest.mark.parametrize("version", [None, "", "dev", "12.6-beta"])
def test_an_unknown_schema_version_has_one_header_row(version: str | None) -> None:
    assert _table_contents_depths(_paper(PRINTED + RESULTS, 2, version)) == [1]


def test_a_missing_number_of_header_rows_is_one() -> None:
    values = extract_p_values(_paper(JOINED + RESULTS, None, "12.6"))
    assert values["p_value"].tolist() == [0.001, 0.032, 0.15, 0.21]


def test_a_joined_header_is_one_row_also_when_html_has_as_many_rows_as_contents() -> None:
    # bibr reads a row whose <tr> the text recognition left out
    html = (
        '<table><tr><td rowspan="2">Item</td><td colspan="2">Unadjusted</td>'
        '<td colspan="2">Adjusted</td></tr><tr><td>b</td><td>p</td><td>b</td><td>p</td></tr>'
        "<tr><td>A</td><td>0.64</td><td>&lt;.001</td><td>0.52</td><td>.032</td></tr>"
        "<td>B</td><td>0.22</td><td>.150</td><td>0.18</td><td>.210</td></tr></table>"
    )
    p = _paper(JOINED + RESULTS, 2, html=html)
    assert extract_p_values(p)["p_value"].tolist() == [0.001, 0.032, 0.15, 0.21]
    assert len(_table_tests(p)) == 2


def test_a_test_written_out_in_the_first_row_below_a_joined_header_is_read() -> None:
    rows = [["Item", "Model / Test"], ["A", "t(20) = 2.50, p = .021"], ["B", "0.3"]]
    html = "<table><tr></tr><tr></tr><tr></tr></table>"
    cells = _table_cell_stat_rows(_paper(rows, 2, html=html))
    assert cells is not None
    assert cells["text"].tolist() == ["t(20) = 2.50, p = .021"]


def test_metacheck_s_12_6_example_keeps_its_two_header_rows() -> None:
    p = pc.read(UPSTREAM_TESTS / "fixtures" / "bibr12" / "publisher_xml_full_12_6.json")
    (depth,) = _table_contents_depths(p)
    header, rows = _table_split_header(p.table["contents"].iloc[0], depth)
    assert header == ["Group", "M / (SD)"]
    assert rows == [["A", "3.1"]]
