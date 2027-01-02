"""A table split after twelve tests, with or without a caption for either piece."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck.statout.match_reported import match_reported_output
from metacheck.statout.match_table import _table_tests
from metacheck.text.extract_tests import extract_tests
from metacheck.text.table_text import table_lines


def _read(
    tmp_path: Path,
    links: tuple[int | None, ...],
    *,
    heading: str = "P-value",
    ids: tuple[int | None, ...] = (1, 2),
) -> pc.Paper:
    # The body and two independent tests report the same value.
    rows = [
        [f"Term {i}", f"2.{i:02}", "18", ".025" if i in (1, 13) else f".{i:03}"]
        for i in range(1, 16)
    ]
    parts = [rows] if len(links) == 1 else [rows[:12], rows[12:]]
    tables: list[dict[str, object]] = [
        {
            "table_id": ids[i],
            "label": "1",
            "section_id": 1,
            "text_id": link,
            "header_rows": 1,
            "contents": [["Term", "t", "df", heading], *part],
        }
        for i, (link, part) in enumerate(zip(links, parts, strict=True))
    ]
    return _read_tables(tmp_path, tables)


def _read_tables(tmp_path: Path, tables: list[dict[str, object]]) -> pc.Paper:
    body = {
        "text_id": 1,
        "paragraph_id": 1,
        "section_id": 1,
        "kind": "body",
        "text": "In the text, t(18) = 2.45, p = .025.",
    }
    captions = [
        {"text_id": i, "paragraph_id": i, "kind": "caption", "text": f"Table 1, part {i - 1}."}
        for i in (2, 3)
        if any(t["text_id"] == i for t in tables)
    ]
    export = {
        "schema_version": "13.0",
        "paper_id": "split",
        "section": [{"section_id": 1, "header": "Results", "section_type": "results"}],
        "text": [body, *captions],
        "table": tables,
    }
    path = tmp_path / "split.json"
    path.write_text(json.dumps(export), encoding="utf-8")
    paper = pc.read(path)
    assert isinstance(paper, pc.Paper)
    return paper


@pytest.mark.parametrize(
    "links", [(None, 3), (2, None), (2, 3), (2, 2), (None, None), (2,), (None,)]
)
@pytest.mark.parametrize("heading", ["P-value", "p"])
def test_each_cell_once_with_or_without_caption(
    tmp_path: Path, links: tuple[int | None, ...], heading: str
) -> None:
    paper = _read(tmp_path, links, heading=heading)
    found = pc.extract_p_values(paper)
    assert found["place"].tolist() == ["body"] + ["table_cell"] * 15
    assert found["p_value"].tolist() == [
        0.025,
        0.025,
        *[i / 1000 for i in range(2, 13)],
        0.025,
        0.014,
        0.015,
    ]
    cells = found.iloc[1:]
    assert cells["text_id"].tolist() == [links[0] or pd.NA] * 12 + [links[-1] or pd.NA] * 3
    assert cells.loc[cells["text_id"].isna(), ["paragraph_id", "page_number"]].isna().all().all()
    summary = pc.module_run(paper, "all_p_values").summary_table
    assert summary is not None
    assert summary["p_values"].tolist() == [16]
    assert len(pc.module_run(paper, "stat_p_exact").table) == 16


def test_qualified_p_value_heading_spans_both_header_rows(tmp_path: Path) -> None:
    # Schema 13 folds a shared heading with " / ", but a heading spanning
    # both rows appears only once. Neither summary column is a test statistic.
    groups = ["Summary / East", "Summary / West"]
    first = [
        ["Table 1. Comparisons", *groups, "Two-sided exact P value", "Notes"],
        ["First group", "", "", "", ""],
        ["A", "8 (40%)", "12 (60%)", "0.025", ""],
        ["B", "15 (75%)", "3 (15%)", "<0.001", ""],
        ["C", "7 (35%)", "9 (45%)", "0.54", ""],
    ]
    second = [["", *groups, "P value"], ["D", "2 (10%)", "16 (80%)", "<0.001"]]
    paper = _read_tables(
        tmp_path,
        [
            {"table_id": 1, "section_id": 1, "text_id": None, "header_rows": 2, "contents": first},
            {"table_id": 2, "section_id": 1, "text_id": 2, "header_rows": 2, "contents": second},
        ],
    )
    assert len(_table_tests(paper)) == 4
    found = pc.module_run(paper, "stat_p_exact").table
    assert found["place"].tolist() == ["body"] + ["table_cell"] * 4
    assert found["p_value"].tolist() == [0.025, 0.025, 0.001, 0.54, 0.001]
    assert found["p_comp"].tolist() == ["=", "=", "<", "=", "<"]
    assert found["text_id"].tolist() == [1, pd.NA, pd.NA, pd.NA, 2]
    assert found.iloc[1:4][["paragraph_id", "page_number"]].isna().all().all()


@pytest.mark.parametrize("ids", [(1, 1), (None, 1), (None, None)])
def test_independent_tests_keep_their_own_rows(tmp_path: Path, ids: tuple[int | None, ...]) -> None:
    paper = _read(tmp_path, (None, 3), ids=ids)
    assert len(pc.extract_p_values(paper)) == 16
    lines = table_lines(paper)
    assert len(lines) == 15
    assert lines["text_id"].is_unique
    assert lines["table_id"].tolist() == [ids[0] or pd.NA] * 12 + [ids[1] or pd.NA] * 3
    assert lines["table_text_id"].isna().sum() == 12
    tests = extract_tests(paper)
    assert len(tests) == 16
    assert tests.set_index("text_id")["sentence"].to_dict() == {
        1: paper.text["text"].iloc[0],
        **lines.set_index("text_id")["text"].to_dict(),
    }
    assert len(pc.module_run(paper, "stat_check").table) == 16
    # Matching sees both typed cells and text lines for the same row.
    typed = [test["text_id"] for test in _table_tests(paper)]
    assert len(set(typed)) == 15
    matched = match_reported_output(paper, pd.DataFrame(), include_tables=True)
    assert matched.attrs["summary"]["n_tests"] == 16
