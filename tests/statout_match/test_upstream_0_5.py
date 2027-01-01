"""metacheck 0.5.x tests of the matcher and the table of statistic names (test-stat-tables.R).

Ported from metacheck's tests/testthat/test-stat-tables.R (S-4, S-5, S-8, S-12, S-13,
S-17a/b/c) and its fixture of 1,793 statistic names with their families.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.statout.match_reported import (
    _norm_num,
    _norm_value,
    _stat_family,
    match_reported_output,
)
from metacheck.statout.match_table import _table_typed_cells
from metacheck.statout.stato_map import (
    _STAT_VOCAB,
    _spv_stato_type_label,
    _stat_key_id,
    _stat_strip_variable,
    _stato_label_family,
    _stato_term,
    _VocabRow,
    stato_type_column,
)

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "upstream/metacheck/tests/testthat/fixtures/formats/stat_family_reference.csv"


def fam(*names: str) -> list[str | None]:
    return _stat_family(list(names))


def _tt(*components: dict[str, Any]) -> pd.DataFrame:
    tt = pd.DataFrame({"paper_id": ["p"], "test_no": [1], "text_id": [1], "sentence": ["s"]})
    tt["components"] = [list(components)]
    return tt


def _comp(name: str, comp: str, value: str, df: str | None, pos: int) -> dict[str, Any]:
    return {"name": name, "comp": comp, "value": value, "df": df, "sentence_pos": pos}


def _eq(lhs: list[str], rhs: list[str], df: list[str | None] | None = None) -> pd.DataFrame:
    n = len(lhs)
    return pd.DataFrame(
        {
            "text_id": [1.0] * n,
            "grp_id": [1.0] * n,
            "lhs": lhs,
            "df": df if df is not None else [None] * n,
            "comp": ["="] * n,
            "rhs": rhs,
            "paper_id": ["p"] * n,
        }
    )


def _out(stat: list[str], value: list[str], source: str = "a.spv") -> pd.DataFrame:
    n = len(stat)
    return pd.DataFrame(
        {"source_file": [source] * n, "analysis": ["a1"] * n, "statistic": stat, "value": value},
        dtype="string",
    )


# -- S-4 ---------------------------------------------------------------------------


def test_reported_bound_matches_a_bound_cell() -> None:
    long = pd.DataFrame(
        {
            "source_file": "a.jasp",
            "test_id": "a_a1_x",
            "analysis": "T",
            "row_label": "x",
            "statistic": ["t", "df", "p"],
            "value": ["4.512", "38", "< .001"],
        },
        dtype="string",
    )

    def reported(p: str) -> pd.DataFrame:
        return _tt(_comp("t", "=", "4.51", "(38)", 1), _comp("p", "<", p, None, 2))

    def n(p: str) -> int:
        return int(match_reported_output(reported(p), long)["n_matched"].iloc[0])

    assert n(".001") == 3
    assert n(".01") == 3
    # the cell may hold .0005, so a smaller reported bound is not shown by it
    assert n(".0001") == 2
    long.loc[2, "value"] = "0.0004"
    assert n(".001") == 3
    long.loc[2, "value"] = "0.001"
    assert n(".001") == 2


# -- S-5 ---------------------------------------------------------------------------


def test_sentence_goes_to_the_analysis_where_most_of_it_fits() -> None:
    long = pd.DataFrame(
        {
            "source_file": "a.R",
            "test_id": ["a_l10_1"] * 3 + ["a_l20_1"] * 4,
            "analysis": "t",
            "row_label": "",
            "statistic": ["t", "df", "p", "t", "df", "p", "d"],
            "value": ["2.3099", "38", "0.5120", "2.3102", "40", "0.0261", "0.7312"],
        },
        dtype="string",
    )
    tt = _tt(
        _comp("t", "=", "2.31", "(40)", 1),
        _comp("p", "=", ".026", None, 2),
        _comp("d", "=", "0.73", None, 3),
    )
    m = match_reported_output(tt, long)
    assert len(m) == 1
    assert m["n_matched"].tolist() == [4]
    assert m["found"].tolist() == [True]


# -- S-8 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "num", "dec"),
    [
        ("0,05", 0.05, 2),
        ("12,5", 12.5, 1),
        ("-,5", -0.5, 1),
        ("1.234,5", 1234.5, 1),
        ("< 0,001", 0.001, 3),
        ("\u20130.16", -0.16, 2),
        ("\u2014 .16", -0.16, 2),
        ("1,234", 1234.0, 0),
        ("1,234.5", 1234.5, 1),
        ("12,345,678", 12345678.0, 0),
        ("-0.16", -0.16, 2),
        # a minus sign or a space before a decimal comma (R gives -5, UPSTREAM_ISSUES U266)
        ("\u22120,5", -0.5, 1),
        ("\u2212 0,5", -0.5, 1),
        ("\u2212,5", -0.5, 1),
        ("\u2013 0,5", -0.5, 1),
        ("- 0,5", -0.5, 1),
        ("\u207b0,5", -0.5, 1),
        ("\u00c00,5", -0.5, 1),
        ("\u2212 0.5", -0.5, 1),
        ("\u00c00.5", -0.5, 1),
    ],
)
def test_norm_value_reads_decimal_comma_and_dashes(text: str, num: float, dec: int) -> None:
    nv = _norm_value(text)
    assert nv["num"] == pytest.approx(num)
    assert nv["dec"] == dec


def test_paper_table_cell_with_minus_sign_or_en_dash_is_read() -> None:
    cells = _table_typed_cells([["Variable", "r"], ["x", "\u22120.16"], ["y", "\u20130.25"]], "")
    assert [c["value"] for row in cells for c in row] == [-0.16, -0.25]


# -- S-12 --------------------------------------------------------------------------


def test_norm_num_reads_a_vector_as_norm_value_reads_each() -> None:
    vals = [
        "4.512", "38", "< .001", "<2e-16", ".05", "-0.3", "1,234", "1,234.5", "0,05", "1.234,5",
        "\u22120.16", "NaN", "abc", "", None, "1.8 x 10 -6", "2.2e-16", "12%", "0.05*", " > .05",
    ]  # fmt: skip
    got = _norm_num(vals)
    want = [None if v is None else _norm_value(v)["num"] for v in vals]
    assert [None if g is None or (isinstance(g, float) and math.isnan(g)) else g for g in got] == [
        None if w is None or (isinstance(w, float) and math.isnan(w)) else w for w in want
    ]
    assert _norm_num([]) == []


# -- S-13 --------------------------------------------------------------------------


def test_one_table_holds_keys_patterns_and_families() -> None:
    assert _VocabRow._fields == ("key", "pattern", "tried_on", "id", "label", "family")
    keys = [r for r in _STAT_VOCAB if r.key is not None]
    patterns = [r for r in _STAT_VOCAB if r.key is None]
    assert all(r.pattern is None and r.tried_on is None for r in keys)
    assert all(r.pattern is not None and r.id is None for r in patterns)
    assert [r.pattern for r in patterns if r.family is None] == [
        "^es\\[mann\\]$",
        "mcdonald",
        "(^|[^a-z])bic([^a-z]|$)|bayesian (information )?criterion",
        "intraclass",
    ]
    assert {r.tried_on for r in patterns} == {"as written", "without bracket"}
    assert len(_STAT_VOCAB) == 389
    assert len({r.key for r in keys}) == len(keys)
    # the keys that had a family only through the label of their type state it
    assert all(r.family is not None for r in keys if r.label in _stato_label_family)


def test_family_of_every_reference_name() -> None:
    d = pd.read_csv(REFERENCE, dtype=str, keep_default_na=False, na_values=[""], encoding="utf-8")
    assert len(d) == 1793
    want = [None if pd.isna(v) else v for v in d["family"]]
    got = _stat_family([None if pd.isna(v) else v for v in d["label"]])
    bad = [(lab, w, g) for lab, w, g in zip(d["label"], want, got, strict=True) if w != g]
    # D197: the short names of ratios are known too
    ratios = ["HR", "IRR", "RR", "exp(coef)", "hr", "rr"]
    assert sorted(bad) == [(lab, None, "or") for lab in ratios]


def test_key_lookups() -> None:
    assert _stat_key_id(["t", "ss", "no such key", None]) == [
        "STATO:0000176",
        "mcSTAT:sumOfSquares",
        None,
        None,
    ]
    assert _stato_term("STATO:0000700") == {
        "annotationValue": "p-value",
        "termSource": "STATO",
        "termAccession": "http://purl.obolibrary.org/obo/STATO_0000700",
    }
    assert _stato_term("mcSTAT:sumOfSquares")["termSource"] == "metacheck"
    assert _stat_strip_variable(
        ["mean (y)", "mean (sd)", "prob (f-statistic)", "mean", "mean of (x)", None]
    ) == ["mean", "mean (sd)", "prob (f-statistic)", "mean", "mean of (x)", None]


# -- S-17a/b/c ---------------------------------------------------------------------


def test_last_part_of_an_spss_label_says_what_the_value_is() -> None:
    assert fam(
        "t-test for Equality of Means / t",
        "t-test for Equality of Means / df",
        "t-test for Equality of Means / Mean Difference",
        "t-test for Equality of Means / Std. Error Difference",
        "t-test for Equality... / Std. Error Diff...",
        "Levene's Test for Equality of Variances / F",
    ) == ["t", "df", "meandiff", "se", "se", "F"]
    assert fam("x / stat[mann]", "x / p[hf]") == ["W", "p"]
    assert fam(
        "Chi-Square Tests / Value", "Collinearity Statistics / Tolerance", "Men / n = 23 ( P)"
    ) == ["chisq", None, None]
    assert fam("Hypothesis Test / Wald Chi-Square", "N / Missing") == ["chisq", None]


def test_wide_patterns_no_longer_misname() -> None:
    assert fam("Unstandardized B", "Unstandardized", "Standardized B", "standardized estimate") == [
        "b",
        "b",
        "beta",
        "beta",
    ]
    assert fam("Coefficient", "Coefficient of variation", "specificity", "precision") == [
        "b",
        None,
        None,
        None,
    ]
    assert fam("95% CI", "CI95%", "95%CI", "CIs", "ci", "confidence interval") == ["ci"] * 6
    assert (
        fam("Bayesian IC", "BIC", "posterior odds", "McDonald's omega", "Intraclass Correlation")
        == [None] * 5
    )
    assert fam("Lower-bound", "lower quartile") == ["ci", "ci"]
    assert fam("U", "W", "Mann-Whitney U", "stat[mann]", "Wilcoxon W") == ["W"] * 5
    assert fam("p > 0", "p > threshold") == [None, None]
    # as a formula is read, with spaces around its sign; not a posterior probability
    assert fam("Pr( > |t|)", "Pr( > F)", "p( > |t|)", "p(>|z|)", "P( > |\u03c72|)") == ["p"] * 5
    assert fam("P(>0)", "P(b > 0)") == [None, None]
    assert fam("es[mann]", "es[stud]", "es[welc]", "es") == [None, "d", "d", "d"]
    assert fam("Mean (SD)", "M (SD)", "n (%)", "Bayesian (BIC)", "Akaike (AIC)") == [None] * 5


def test_spellings_get_the_family_of_the_others() -> None:
    assert fam("R Square", "R\u00b2", "Adjusted R Square", "Adj. R-squared", "R2") == ["rsq"] * 5
    assert fam("NumDF", "numDF", "DenDF", "denDF") == ["df1", "df1", "df2", "df2"]
    assert (
        fam("lwr", "2.5 %", "asymp.LCL", "upr", "97.5 %", "asymp.UCL")
        == ["ci_lower"] * 3 + ["ci_upper"] * 3
    )
    assert fam("[95% conf. interval]", "Est./S.E.", "x / Est./S.E.") == ["ci", "z", "z"]
    assert fam("Sig.", "Sig. (2-tailed)", "pholm", "dof", "Levene Statistic", "x2") == [
        "p",
        "p",
        "p",
        "df",
        "F",
        "chisq",
    ]
    cells = _table_typed_cells(
        [
            ["Variable", "B", "Std. Error", "Sig.", "R Square", "Exact Sig. (2-sided)"],
            ["age", "0.42", "0.11", ".003", ".21", ".04"],
        ],
        "Table 1",
    )[0]
    assert [c["family"] for c in cells] == ["b", "se", "p", "rsq", "p"]


def test_type_and_family_agree() -> None:
    assert fam("mean of the differences") == ["meandiff"]
    assert stato_type_column("mean of the differences")["annotationValue"] == "mean difference"
    assert stato_type_column("mean of x")["annotationValue"] == "sample mean"
    assert (
        _spv_stato_type_label("Paired Differences / Mean")["annotationValue"] == "mean difference"
    )
    assert fam("mean (y)", "sd (y)", "length (y)", "median (rt)") == ["mean", "sd", "n", "median"]
    assert stato_type_column("Prob (F-statistic)")["annotationValue"] == "p-value"
    for h in ["Mean (SD)", "M (SE)", "Median (IQR)", "n (%)", "Mean (95% CI)"]:
        assert stato_type_column(h) == {"annotationValue": h, "termSource": "", "termAccession": ""}


@pytest.mark.parametrize(
    ("lhs", "rhs", "df", "stat", "value", "n"),
    [
        (["t", "p"], ["2.31", ".026"], ["(38)", None],
         ["t-test for Equality of Means / " + s for s in ("t", "df", "Sig. (2-tailed)")],
         ["2.312", "38", "0.0263"], 3),
        (["g", "p"], ["0.41", ".026"], None, ["Hedges_g", "p-unc"], ["0.412", "0.0263"], 2),
        (["R2", "F"], [".21", "5.32"], None, ["R Square", "Adjusted R Square", "F"],
         ["0.212", "0.187", "5.321"], 2),
        (["b", "SE", "95% CI"], ["0.42", "0.11", "[0.20, 0.64]"], None,
         ["Coef.", "Std. err.", "2.5 %", "97.5 %"], ["0.421", "0.113", "0.2", "0.642"], 4),
        (["F", "p"], ["5.32", ".012"], ["(2, 57)", None], ["NumDF", "DenDF", "F value", "Pr(>F)"],
         ["2", "57", "5.321", "0.0121"], 4),
    ],
)  # fmt: skip
def test_output_names_of_other_programs_are_matched(
    lhs: list[str],
    rhs: list[str],
    df: list[str | None] | None,
    stat: list[str],
    value: list[str],
    n: int,
) -> None:
    m = match_reported_output(_eq(lhs, rhs, df), _out(stat, value, "a.txt"))
    assert m["n_matched"].tolist() == [n]


def test_reported_u_is_found_in_r_spss_and_jamovi_output() -> None:
    for name in ["W", "Mann-Whitney U", "stat[mann]"]:
        m = match_reported_output(
            _eq(["U", "p"], ["312.5", ".012"]), _out([name, "p"], ["312.5", "0.0123"])
        )
        assert m["found"].tolist() == [True]
        assert m["n_matched"].tolist() == [2]


# -- S-3 ---------------------------------------------------------------------------


def test_common_output_names_have_their_family() -> None:
    assert fam("pearson_p.value", "spearman_p.value", "p.value", "p_value", "pvalue") == ["p"] * 5
    assert fam("mean of x", "mean in group a") == ["mean", "mean"]
    assert fam("mean of the differences", "mean difference") == ["meandiff", "meandiff"]
    assert fam("lower", "Lower Bound", "ci.lower", "lower.CL", "lb", "lowerCI") == ["ci_lower"] * 6
    assert (
        fam("upper", "Upper Bound", "ci.upper", "upper.CL", "ub", "upperCI", "ciUpp")
        == ["ci_upper"] * 7
    )
    assert fam("pearson_estimate", "mean difference", "upper limit", "lower quartile") == [
        "r",
        "meandiff",
        "ci",
        "ci",
    ]


def test_cohen_d_bounds_and_jasp_correlation_p_are_matched() -> None:
    from metacheck.statout.r_output import read_r_output
    from metacheck.statout.stat_output import stat_results_long

    cd = [
        "Cohen's d", "", "d estimate: 0.1811285 (negligible)", "95 percent confidence interval:",
        "    lower     upper ", "-0.760357  1.122614 ",
    ]  # fmt: skip
    long = stat_results_long(read_r_output(cd), source_file="c.R")
    tt = _tt(_comp("d", "=", "0.18", None, 1), _comp("95% CI", "=", "[-0.76, 1.12]", None, 2))
    assert match_reported_output(tt, long, evidence="any")["n_matched"].tolist() == [3]
    long = pd.DataFrame(
        {
            "source_file": "a.jasp",
            "test_id": "a_a1_x",
            "analysis": "Correlation",
            "row_label": "x - y",
            "statistic": ["pearson_estimate", "pearson_p.value", "sample.size"],
            "value": ["0.4512", "0.0031", "40"],
        },
        dtype="string",
    )
    m = match_reported_output(
        _tt(_comp("r", "=", ".45", None, 1), _comp("p", "=", ".003", None, 2)), long
    )
    assert m["n_matched"].tolist() == [2]
    assert m["found"].tolist() == [True]


# -- S-13 (the family and the type are read from the table) ------------------------


def test_family_of_keys_and_names_follows_the_table() -> None:
    keys = [r for r in _STAT_VOCAB if r.key is not None]
    assert _stat_family([r.key for r in keys]) == [r.family for r in keys]
    assert _stat_family([f"  {r.key.upper()} " for r in keys]) == [r.family for r in keys]
    assert fam("stat[stud]", "stat[welc]", "stat[mann]", "stat[bf]", "stat") == [
        "t",
        "t",
        "W",
        None,
        None,
    ]
    assert fam("p[hf]", "df[stud]", "es[stud]", "cil[stud]", "ciues[stud]") == [
        "p",
        "df",
        "d",
        "ci_lower",
        "ci_upper",
    ]
    assert fam(
        "Cohen's d", "95% CI", "t-test", "Pr(>F)", "Std. Error Mean", "Mean  Difference",
        "mean of the differences", "Sig. (2-tailed)", "df1", "Partial Eta Squared",
    ) == ["d", "ci", "t", "p", "se", "meandiff", "meandiff", "p", "df1", "eta2"]  # fmt: skip
    assert _stat_family([None, "", "condition", "V1"]) == [None] * 4
    assert _stat_family([]) == []


def test_type_of_every_key_is_its_row() -> None:
    keys = [r for r in _STAT_VOCAB if r.key is not None]
    for f in (stato_type_column, _spv_stato_type_label):
        typed = [f(r.key) for r in keys]
        assert [t["annotationValue"] for t in typed] == [r.label for r in keys]
        assert [t["termSource"] for t in typed] == [
            "STATO" if r.id.startswith("STATO:") else "metacheck" for r in keys
        ]
    assert stato_type_column("stat[stud]")["annotationValue"] == "t-statistic"
    assert stato_type_column("stat[mann]")["annotationValue"] == "Wilcoxon rank sum statistic"
    assert stato_type_column("p[hf]")["annotationValue"] == "p-value"
    assert stato_type_column("W", "shapiro.test")["annotationValue"] == "Shapiro-Wilk W statistic"
    assert stato_type_column("mean in group a")["annotationValue"] == "sample mean"
    assert stato_type_column("sample.size.2")["annotationValue"] == "study group population size"
    assert stato_type_column("Some Header") == {
        "annotationValue": "Some Header",
        "termSource": "",
        "termAccession": "",
    }
    assert _spv_stato_type_label("Type III Sum of Squares")["annotationValue"] == "sum of squares"
    assert (
        _spv_stato_type_label("t-test for Equality of Means / Sig. (2-tailed)")["annotationValue"]
        == "p-value"
    )
    assert (
        _spv_stato_type_label("Hypothesis Test / Wald Chi-Square")["annotationValue"]
        == "Wald statistic"
    )
    assert _spv_stato_type_label("Error(group)")["termSource"] == ""
