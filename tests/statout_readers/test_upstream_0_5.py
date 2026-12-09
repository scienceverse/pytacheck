"""metacheck 0.5.x tests of the output readers.

test-stat-tables.R S-2, S-9 and S-10, test-spv.R X-1b and test-omv.R S-11.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from metacheck.statout.mplus import export_mplus_html, import_mplus_output
from metacheck.statout.spv import _spv_table_html
from metacheck.statout.stat_output import stat_results_long
from metacheck.statout.stat_tables import _jmv_cell, _pb_varint
from metacheck.statout.stata import (
    _smcl_command_chunks,
    _smcl_render,
    export_stata_smcl_html,
    import_stata_smcl,
)

SMCL = [
    "{smcl}", "{com}. list make price in 1/3", "",
    "{txt}     {c TLC}{hline 22}{c TRC}", "     {c |} make           price {c |}",
    "     {c LT}{hline 22}{c RT}",
    "  1. {c |} {res}AMC Concord    4,099 {txt}{c |}", "  2. {c |} {res}AMC Pacer      4,749 {txt}{c |}",
    "  3. {c |} {res}AMC Spirit     3,799 {txt}{c |}", "     {c BLC}{hline 22}{c BRC}", "",
    "{com}. foreach v in a b {", "  2. display \"`v'\"", "  3. }", "{res}a", "b",
    "{com}. regress price mpg", "",
    "{txt}      Source {c |}       SS           df       MS      Number of obs   ={res}     1,234",
    "{txt}{hline 13}{c +}{hline 34}   F(1, 1232)      = {res}    20.26",
    "{txt}       Model {c |} {res} 139449474         1   139449474   {txt}Prob > F        ={res}    0.0000",
    "{txt}    Residual {c |} {res} 495615923        72  6883554.48   {txt}R-squared       ={res}    0.2196",
    "",
]  # fmt: skip


def test_stata_list_rows_thousands_and_prob_gt_f(tmp_path: Path) -> None:
    f = tmp_path / "x.smcl"
    f.write_text("\n".join(SMCL) + "\n", encoding="utf-8")
    ch = _smcl_command_chunks(_smcl_render(SMCL))
    # the rows "  1. | AMC Concord ..." were taken as lines of the command
    assert ch[0]["command"] == "list make price in 1/3"
    assert sum("AMC" in x for x in ch[0]["output"]) == 3
    # the numbered lines of a block of commands still belong to the command
    assert ch[1]["command"] == 'foreach v in a b { display "`v\'" }'
    assert ch[1]["output"] == ["a", "b"]
    long = stat_results_long(import_stata_smcl(f), source_file="x.smcl")
    assert long.loc[long["statistic"] == "obs", "value"].tolist() == ["1234"]
    assert long.loc[long["statistic"] == "F", "value"].tolist() == ["20.26"]
    assert long.loc[long["statistic"] == "p", "value"].tolist() == ["0.0000"]


def test_mplus_fixed_parameter_is_no_statistic(tmp_path: Path) -> None:
    o = tmp_path / "m.out"
    lines = [
        "Mplus VERSION 8.8", "", "INPUT INSTRUCTIONS", "", "  MODEL: f BY y1 y2;", "",
        "MODEL RESULTS", "",
        "                                                    Two-Tailed",
        "                    Estimate       S.E.  Est./S.E.    P-Value", "",
        " F        BY",
        "    Y1                 1.000      0.000    999.000    999.000",
        "    Y2                 0.832      0.093      8.946      0.000", "",
    ]  # fmt: skip
    o.write_text("\n".join(lines) + "\n", encoding="utf-8")
    long = stat_results_long(import_mplus_output(o), source_file="m.out")
    assert not (long["value"] == "999.000").any()
    assert long.loc[long["row_label"] == "F BY Y1", "value"].tolist() == ["1.000", "0.000"]
    assert long.loc[long["row_label"] == "F BY Y2", "value"].tolist() == [
        "0.832",
        "0.093",
        "8.946",
        "0.000",
    ]


MPLUS = [
    "Mplus VERSION 8.8", "", "INPUT INSTRUCTIONS", "", "  MODEL: f BY y1 y2;", "", "MODEL RESULTS", "",
    "                                                    Two-Tailed",
    "                    Estimate       S.E.  Est./S.E.    P-Value", "",
    " F        BY",
    "    Y1                 0.900      0.100      9.000      0.000",
    "    Y2                 0.832      0.093      8.946      0.000", "",
]  # fmt: skip


def test_stata_and_mplus_values_get_a_statistic_type(tmp_path: Path) -> None:
    # (S-2) a table with a `syntax` field was taken as an .spv table
    o = tmp_path / "m.out"
    o.write_text("\n".join(MPLUS) + "\n", encoding="utf-8")
    long = stat_results_long(import_mplus_output(o), source_file="m.out")
    assert len(long) == 8
    assert (long["stato_label"].str.len() > 0).all()
    assert set(long.loc[long["statistic"] == "Estimate", "stato_label"]) == {"estimate"}
    assert set(long.loc[long["statistic"] == "S.E.", "stato_label"]) == {
        "standard error of the mean"
    }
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
            "data": data,
        }
    ]
    long = stat_results_long(spv, source_file="x.spv")
    assert long["statistic"].tolist() == ["t", "df", "Sig. (2-tailed)"]
    assert long["stato_label"].tolist() == [
        "t-statistic",
        "number of degrees of freedom",
        "p-value",
    ]


def test_html_pages_escape_text(tmp_path: Path) -> None:
    # (X-1b) the pages use .stat_html_escape() and .stat_display_value()
    smcl = tmp_path / "a.smcl"
    smcl.write_text(
        "\n".join(
            [
                "{smcl}",
                "{com}. regress price mpg if price < 5000 & mpg > 20",
                "",
                "{txt}      Source {c |}       SS           df       MS      Number of obs   ={res}        74",
                "{txt}{hline 13}{c +}{hline 34}   F(1, 72)        = {res}    20.26",
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    html = Path(export_stata_smcl_html(smcl, tmp_path / "a.html")).read_text(encoding="utf-8")
    assert "price &lt; 5000 &amp; mpg &gt; 20" in html
    out = tmp_path / "m.out"
    out.write_text("\n".join(MPLUS) + "\n", encoding="utf-8")
    html = Path(export_mplus_html(out, tmp_path / "m.html")).read_text(encoding="utf-8")
    assert "0.832" in html
    df = pd.DataFrame(
        {"Statistics": ["t", "Sig. <2-tailed>"], "value": ["2.31456789", "0.026"]}, dtype="string"
    )
    df.attrs["spv_row_dims"] = []
    df.attrs["spv_col_dims"] = ["Statistics"]
    html = _spv_table_html(df)
    assert "Sig. &lt;2-tailed&gt;" in html
    assert "2.315" in html
    assert "2.31456789" not in html


def test_jamovi_negative_whole_number() -> None:
    # (S-11) -3 is stored in ten bytes as 2^64 - 3
    minus3 = bytes([0xFD, *[0xFF] * 8, 0x01])
    assert _pb_varint(minus3, 1) == {"value": -3, "pos": 11}
    assert _pb_varint(bytes([*[0xFF] * 9, 0x01]), 1)["value"] == -1
    assert _pb_varint(bytes([0x80, 0xFF, *[0xFF] * 7, 0x01]), 1)["value"] == -128
    assert _pb_varint(bytes([0xE0, 0xF2, 0xF9, *[0xFF] * 6, 0x01]), 1)["value"] == -100000
    assert _jmv_cell(bytes([0x08]) + minus3) == "-3"
    assert _pb_varint(bytes([0x00]), 1)["value"] == 0
    assert _pb_varint(bytes([0x2A]), 1)["value"] == 42
    assert _pb_varint(bytes([0xAC, 0x02]), 1)["value"] == 300
    assert _pb_varint(bytes([0x85, 0x80, 0x80, 0x80, 0x80, 0x20]), 1)["value"] == 2**40 + 5
