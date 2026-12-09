"""metacheck 0.5.x tests of the long table and the JSON document (test-stat-tables.R).

S-6 (one line per echoed statement), S-12 (a combined df cell) and S-14 (the JSON
document is built from the rows of the long table).
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck.statout.r_output import read_r_output
from metacheck.statout.stat_output import (
    stat_output_json,
    stat_output_validate,
    stat_results_long,
)


def _json_values(doc: dict[str, Any]) -> pd.DataFrame:
    rows = [
        {
            "result_id": v["result_id"],
            "statistic": v["statistic"],
            "stato_label": v["stato_label"],
            "stato_iri": v["stato_iri"],
            "value": v["value_text"],
        }
        for a in doc["analyses"]
        for r in a["results"]
        for v in r["values"].values()
    ]
    return pd.DataFrame(rows)


def _anova() -> list[dict[str, Any]]:
    data = pd.DataFrame(
        [["a", "2, 560", "3.1", "1"], ["b", "1, 280", "4.2", "2"]],
        columns=["Effect", "df", "F", "F"],
        dtype="string",
    )
    return [
        {
            "analysis": "Anova",
            "title": "Anova",
            "line": 2,
            "line_seq": 1,
            "call_fn": "aov_car",
            "data": data,
        }
    ]


def test_same_statement_on_several_lines_keeps_each_line() -> None:
    code = ["a <- rnorm(20)", "t.test(a)", "a <- a + 5", "t.test(a)", "a <- a + 5", "t.test(a)"]
    out = [
        "> a <- rnorm(20)", "> t.test(a)", "t = 0.82578, df = 19, p-value = 0.4192",
        "> a <- a + 5", "> t.test(a)", "t = 21.95, df = 19, p-value = 5.6e-15",
        "> a <- a + 5", "> t.test(a)", "t = 43.07, df = 19, p-value < 2.2e-16",
    ]  # fmt: skip
    long = stat_results_long(read_r_output(out, "s.R", code_lines=code), source_file="s.R")
    assert long.loc[long["statistic"] == "t", "test_id"].nunique() == 3


def test_combined_df_cell_and_repeated_header_keep_their_form() -> None:
    long = stat_results_long(_anova(), "p", "a.R")
    assert long["statistic"].tolist() == ["df1", "df2", "F", "F"] * 2
    assert long["value"].tolist() == ["2", "560", "3.1", "1", "1", "280", "4.2", "2"]
    assert not long["result_id"].duplicated().any()
    assert long["test_id"].nunique() == 2


def test_json_document_holds_the_rows_of_the_long_table() -> None:
    tb = _anova()
    doc = stat_output_json(tb, "p", "a.R")
    long = stat_results_long(tb, "p", "a.R")
    got = _json_values(doc)
    want = long[["result_id", "statistic", "stato_label", "stato_iri", "value"]]
    assert got.astype(object).values.tolist() == want.astype(object).values.tolist()
    row1 = doc["analyses"][0]["results"][0]
    assert row1["result_id"] == "a_r_l2_1_r1"
    assert row1["test_id"] == long["test_id"].iloc[0]
    assert row1["row_label"] == "a"
    assert list(row1["values"]) == ["df_df1", "df_df2", "f_1", "f_2"]
    assert [v["value"] for v in row1["values"].values()] == [2, 560, 3.1, 1]
    assert row1["values"]["df_df2"]["stato_label"] == "denominator degrees of freedom"
    assert row1["values"]["df_df2"]["result_id"] == "a_r_l2_1_r1_df_df2"
    assert stat_output_validate(doc)["valid"]


def test_json_document_leaves_out_what_the_long_table_leaves_out() -> None:
    tb = [
        {
            "analysis": "a",
            "title": None,
            "data": pd.DataFrame(
                {"grp": ["Human", "AI"], "V1": ["1", "2"], "M": ["3.36", "4.08"]}, dtype="string"
            ),
        },
        {
            "analysis": "b",
            "title": None,
            "data": pd.DataFrame(
                {"V1": ["5", "7"], "t": ["2.1", "3.3"], "0.61": ["1", "2"]}, dtype="string"
            ),
        },
    ]
    v = _json_values(stat_output_json(tb))
    assert v["statistic"].tolist() == ["M", "M", "t", "t"]
    assert v["value"].tolist() == ["3.36", "4.08", "2.1", "3.3"]
    big = pd.DataFrame(
        {
            "V1": [str(i) for i in range(1, 26)],
            "subjID": [str(i % 5 + 1) for i in range(25)],
            "gain": [str(i / 10) for i in range(1, 26)],
        },
        dtype="string",
    )
    assert stat_output_json([{"analysis": "d", "title": None, "data": big}]) is None
    big["t"] = "2.1"
    doc = stat_output_json([{"analysis": "d", "title": None, "data": big}])
    assert len(doc["analyses"][0]["results"]) == 25
    assert list(doc["analyses"][0]["results"][0]["values"]) == ["subjid", "gain", "t"]
    tb = [
        {
            "analysis": "x",
            "title": "x",
            "table_index": 1,
            "data": pd.DataFrame(
                {"term": ["a"], "t": ["2.10"], "p": ["< .001"], "BF10": ["Inf"]}, dtype="string"
            ),
        }
    ]
    vals = stat_output_json(tb, source_file="x.omv")["analyses"][0]["results"][0]["values"]
    assert vals["t"]["value"] == 2.1
    assert vals["t"]["value_text"] == "2.10"
    assert vals["p"]["value"] == "< .001"
    assert vals["bf10"]["value"] == "Inf"
    assert stat_output_json([]) is None
    assert stat_output_json([{"analysis": "none", "title": None, "data": None}]) is None


def test_spv_table_values_have_the_name_and_type_of_their_cell() -> None:
    data = pd.DataFrame(
        {
            "Statistics": ["t", "df", "Sig. (2-tailed)"],
            "Variables": ["score"] * 3,
            "value": ["2.31", "40", "0.026"],
        },
        dtype="string",
    )
    data.attrs["spv_row_dims"] = ["Variables"]
    data.attrs["spv_col_dims"] = ["Statistics"]
    spv = [
        {
            "analysis": "T-Test",
            "title": "One-Sample Test",
            "syntax": "T-TEST.",
            "is_chart": False,
            "table_index": 1,
            "data": data,
        },
        {
            "analysis": "Graph",
            "title": "Scatter",
            "is_chart": True,
            "table_index": 2,
            "data": pd.DataFrame({"x": [1.0, 2.0], "y": [2.0, 3.0]}),
        },
    ]
    doc = stat_output_json(spv, paper_id="p", source_file="x.spv")
    assert doc["source_format"] == "SPSS"
    assert len(doc["analyses"]) == 1
    assert doc["analyses"][0]["table_title"] == "One-Sample Test"
    v = _json_values(doc)
    assert v["statistic"].tolist() == ["t", "df", "Sig. (2-tailed)"]
    assert v["stato_label"].tolist() == ["t-statistic", "number of degrees of freedom", "p-value"]
    assert doc["analyses"][0]["results"][2]["row_label"] == "score"
