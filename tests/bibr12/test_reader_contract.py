"""bibr's example export, and what every program that reads it has to find in it.

The paper is invented. It has a table with two printed header rows, a table printed on two
pages, and two references without a row in the text.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.papers.tables import ref_table
from metacheck.report.blocks import ReportTable
from metacheck.statout.match_table import _table_contents_depths, _table_split_header, _table_tests
from metacheck.text.extract import extract_p_values

FIXTURES = Path(__file__).resolve().parent / "fixtures"
# Both files are unchanged copies from bibr's commit f5080334 (scienceverse/bibr#363), where
# they are valid/ and expected/reader_contract.json in tests/fixtures/schema_conformance
EXAMPLE = FIXTURES / "reader_contract.json"
EXPECTED = json.loads((FIXTURES / "reader_contract_expected.json").read_text(encoding="utf-8"))


def _p_values(found: pd.DataFrame) -> list[dict[str, Any]]:
    return [
        {"comparison": comp, "value": value}
        for comp, value in zip(found["p_comp"], found["p_value"], strict=True)
    ]


def test_tables_and_p_values() -> None:
    paper = pc.read(EXAMPLE)
    tables = paper.table
    found = extract_p_values(paper)
    in_table = found["place"] == "table_cell"
    assert _p_values(found[~in_table]) == EXPECTED["text_p_values"]
    depths = _table_contents_depths(paper)
    for table, depth, expected in zip(tables.itertuples(), depths, EXPECTED["tables"], strict=True):
        assert (table.table_id, table.label) == (expected["table_id"], expected["label"])
        header, rows = _table_split_header(table.contents, depth)
        assert header == expected["header"]
        assert len(rows) == expected["data_rows"]
        cells = found[in_table & (found["text_id"] == table.text_id)]
        assert _p_values(cells) == expected["p_values"]
    # each data row has statistics, and no data row is taken for a header
    assert len(_table_tests(paper)) == sum(t["data_rows"] for t in EXPECTED["tables"])


def test_references() -> None:
    paper = pc.read(EXAMPLE)
    references = EXPECTED["references"]
    refs = ref_table(paper)
    assert refs["bib_id"].tolist() == [r["bib_id"] for r in references]
    assert [None if pd.isna(d) else d for d in refs["doi"]] == [r["doi"] for r in references]
    assert refs["text"].notna().tolist() == [r["has_text_row"] for r in references]
    # reference 2 has a DOI and no row in the text: its DOI is checked
    retraction = module_run(paper, "ref_retraction")
    assert "We checked 2 of 3 references; 1 had no DOI." in retraction.report

    # reference 2 is cited, and its citation is not reported as missing from the references.
    # Only reference 3 is reported, because it is not cited, by what the export has of it
    out = module_run(paper, "ref_consistency")
    assert out.summary_table["n_missing"].tolist() == [EXPECTED["citations_without_reference"]]
    not_cited = {r["bib_id"] for r in references} - set(EXPECTED["cited_bib_ids"])
    assert out.table["bib_id"].tolist() == sorted(not_cited)
    (shown,) = (b.data for b in out.report if isinstance(b, ReportTable))
    assert shown["reference or sentence"].tolist() == ["Marmotte, E. (1998)."]


def test_ref_accuracy_shows_the_details_of_a_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("metacheck.utils.online", lambda *_a, **_k: False)
    out = module_run(pc.read(EXAMPLE), "ref_accuracy")
    tables = [b.data for b in out.report if isinstance(b, ReportTable)]
    cells = [c for t in tables for c in t.astype(object).to_numpy().ravel().tolist()]
    # what the export has of reference 3, and no "NA" for the title and journal it does not have
    assert "Marmotte, E. (1998)." in cells
    assert not any("NA" in str(c).split() for c in cells)
