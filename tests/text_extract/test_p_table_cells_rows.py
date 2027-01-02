"""Regression tests for row-oriented table p-value extraction and .p_table_cells() R parity."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.text.extract import _p_ends_name, extract_p_values


def _paper_with_table(
    contents: list[list[str]],
    *,
    caption: str = "Table 1. Results.",
    has_caption: bool = True,
    body_text: str = "Results are summarised in Table 1.",
) -> pc.Paper:
    text_rows = [
        {"text_id": 1, "paragraph_id": 1, "section_id": 1, "kind": "body", "text": body_text},
    ]
    tid: int | None = None
    if has_caption:
        tid = 2
        text_rows.append(
            {
                "text_id": 2,
                "paragraph_id": 2,
                "section_id": 1,
                "kind": "caption",
                "text": caption,
            }
        )
    return pc.Paper(
        "tbl_p_test",
        info=pd.DataFrame([{"paper_id": "tbl_p_test", "schema_version": "13.0"}]),
        section=pd.DataFrame([{"section_id": 1, "header": "Results", "section_type": "results"}]),
        text=pd.DataFrame(text_rows),
        table=pd.DataFrame(
            [
                {
                    "table_id": 1,
                    "label": "1",
                    "section_id": 1,
                    "text_id": tid,
                    "caption": caption if has_caption else None,
                    "header_rows": 1,
                    "contents": contents,
                }
            ]
        ),
    )


def test_row_oriented_p_values_correlation_table_triggers_red_for_exact_zeros() -> None:
    """Port of R .p_table_cells() row-oriented extraction (10.3389_fpsyg.2026.1855029 Table 4)."""
    contents = [
        ["Scales", "Statistic", "1", "2", "3"],
        ["1. PM", "r", "–", "", ""],
        ["1. PM", "p", "", "", ""],
        ["2. SM", "r", "0.36**", "–", ""],
        ["2. SM", "p", "0.000", "", ""],
        ["3. SA", "r", "−0.19**", "−0.02", "–"],
        ["3. SA", "p", "0.000", "0.58", "–"],
    ]
    paper = _paper_with_table(
        contents, caption="TABLE 4 Pearson correlation coefficients between variables."
    )
    pv = extract_p_values(paper)
    assert pv["place"].tolist() == ["table_cell", "table_cell", "table_cell"]
    assert pv["p_value"].tolist() == pytest.approx([0.0, 0.0, 0.58])

    res = module_run(paper, "stat_p_exact")
    assert res.traffic_light == "red"
    assert res.summary_table is not None
    assert int(res.summary_table["n_zero"].iloc[0]) == 2
    assert len(res.table) == 3


def test_row_oriented_labeled_p_value_rows_and_decimal_commas() -> None:
    """Row labels such as 'p-value (two-tailed)' and 'P-valuec (between groups)'."""
    p_peerj = _paper_with_table(
        [
            ["Statistic", "Value"],
            ["t-value", "8.257"],
            ["p-value (two-tailed)", "<0.001"],
        ]
    )
    out1 = extract_p_values(p_peerj)
    assert out1["p_comp"].tolist() == ["<"]
    assert out1["p_value"].tolist() == pytest.approx([0.001])

    p_heliyon = _paper_with_table(
        [
            ["Site", "Chao1", "Shannon", "Simpson"],
            ["RY", "590.17±142.56", "6.09±0.39", "0.95±0.01"],
            ["P-valuec (between groups)", "0,02", "<0.01", "1.00"],
        ]
    )
    out2 = extract_p_values(p_heliyon)
    assert out2["p_comp"].tolist() == ["=", "<", "="]
    assert out2["p_value"].tolist() == pytest.approx([0.02, 0.01, 1.0])


def test_row_oriented_guards_phosphorus_words_out_of_range_and_captionless() -> None:
    # Bare "P" (phosphorus), bare "p" with text cells, and out-of-range numbers are skipped.
    paper = _paper_with_table(
        [
            ["Measure", "Col1", "Col2"],
            ["P", "0.12", "0.34"],
            ["p", "Dropout rate", "0.30"],
            ["p", "0.05", "12.40"],
            ["Sig.", "0.02", "0.31"],
        ]
    )
    out = extract_p_values(paper)
    assert out["p_value"].tolist() == pytest.approx([0.02, 0.31])

    # Captionless table (text_id=None) must not trigger row-oriented extraction.
    no_cap = _paper_with_table(
        [
            ["Scales", "Statistic", "1"],
            ["2. SM", "p", "0.000"],
        ],
        has_caption=False,
    )
    assert len(extract_p_values(no_cap)) == 0


def test_p_ends_name_and_spanned_cell_deduplication() -> None:
    assert _p_ends_name("Holm-adjusted p") is True
    assert _p_ends_name("Holm-ad- justed P") is True
    assert _p_ends_name("Model 1 p") is True
    assert _p_ends_name("Raw P") is True
    assert _p_ends_name("log10 p") is False
    assert _p_ends_name("Soil P") is False
    assert _p_ends_name("Grou p") is False

    # Column header matched by _p_ends_name + spanned duplicate row skipped via same_row.
    paper = _paper_with_table(
        [
            ["Term", "Holm-adjusted p"],
            ["Age", "0.012"],
            ["Age", "0.012"],
            ["Sex", "0.450"],
        ]
    )
    out = extract_p_values(paper)
    assert out["p_value"].tolist() == pytest.approx([0.012, 0.45])


def test_unlinked_cells_need_evidence_for_a_bare_p() -> None:
    paper = _paper_with_table(
        [
            ["Term", "t", "p", "Result"],
            ["A", "2.40", ".025", ""],
            ["B", "", ".40", "t(18) = 2.45, p = .025"],
            ["C", "unknown", ".60", "p < .001"],
            ["D", "", ".70", "Threshold p < .05"],
        ],
        has_caption=False,
    )
    paper.table = paper.table.drop(columns=["text_id"])
    out = extract_p_values(paper)
    assert out["p_value"].tolist() == [0.025, 0.025, 0.001]
    assert out["p_comp"].tolist() == ["=", "=", "<"]
    assert out["text_id"].isna().all()


def test_unlinked_summary_needs_an_explicit_p_value_heading() -> None:
    paper = _paper_with_table(
        [
            [
                "Bin",
                "p",
                "Group value",
                "−log10 P value",
                "Change in p-value",
                "Threshold P value",
                "Two-sided P value threshold",
            ],
            ["Low", "0.25", "0.48", "0.30", "0.12", "0.05", "0.025"],
            ["High", "0.75", "0.52", "0.60", "0.17", "0.05", "0.025"],
        ],
        has_caption=False,
    )
    assert extract_p_values(paper).empty


def test_qualified_p_value_headings_stand_alone() -> None:
    paper = _paper_with_table(
        [
            ["Bin", "One-tailed p-value", "Exact P value", "Raw p-values", "Unadjusted p-value"],
            ["A", ".025", "<.001", ".03", ".04"],
        ],
        has_caption=False,
    )
    found = extract_p_values(paper)
    assert found["p_value"].tolist() == [0.025, 0.001, 0.03, 0.04]
    assert found["p_comp"].tolist() == ["=", "<", "=", "="]


def test_an_unlinked_cell_does_not_expand_to_unrelated_prose_without_ids() -> None:
    paper = _paper_with_table(
        [["Term", "P-value"], ["A", ".025"]], has_caption=False, body_text="Elsewhere, p = .025."
    )
    paper.text = paper.text.assign(text_id=None, paragraph_id=None)
    paper.section = paper.section.iloc[:0]
    out = pc.text_expand(extract_p_values(paper), paper)
    assert out["place"].tolist() == ["body", "table_cell"]
    assert out["expanded"].tolist() == ["Elsewhere, p = .025.", "p = .025"]


def test_identical_values_under_a_shared_heading_in_distinct_tables() -> None:
    paper = _paper_with_table(
        [["Item", "P-value / Linear", "P-value / Quadratic"], ["A", ".04", ".04"]],
        has_caption=False,
        body_text="Elsewhere, p = .04.",
    )
    paper.table = pd.concat(
        [paper.table, paper.table.assign(table_id=2, label="2")], ignore_index=True
    )
    out = extract_p_values(paper)
    assert out["place"].tolist() == ["body"] + ["table_cell"] * 4
    assert out["p_value"].tolist() == [0.04] * 5
