"""Papers with one table of several header rows, for the parity cases of
parity/cases/sync_06124_reading.yaml.

The tables are in fixtures/header_tables.json; the R twin is tests/bibr12/header_cases.R.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

import metacheck as pc

TABLES = Path(__file__).resolve().parent / "fixtures" / "header_tables.json"


def header_paper(name: str, id: str | None = None) -> pc.Paper:
    spec = json.loads(TABLES.read_text(encoding="utf-8"))[name]
    caption = spec.get("caption", "Comparisons")
    p = pc.test_paper(["Results are in the table.", f"Table 2. {caption}"])
    p.paper_id = id or name
    info = p.info.copy()
    info["schema_version"] = pd.Series([spec["version"]], dtype="string")
    p.info = info
    if "contents" not in spec:
        p.table = None
        return p
    p.table = pd.DataFrame(
        {
            "table_id": pd.Series([2], dtype="Int64"),
            "section_id": pd.Series([1], dtype="Int64"),
            "text_id": pd.Series([2], dtype="Int64"),
            "header_rows": pd.Series([spec["header_rows"]], dtype="Int64"),
            "html": pd.Series([spec["html"]], dtype="string"),
            "caption": pd.Series([caption], dtype="string"),
            "contents": pd.Series([spec["contents"]], dtype=object),
        }
    )
    return p


def header_papers(names: list[str]) -> pc.PaperList:
    """Papers of different schema versions under one id."""
    return pc.PaperList([header_paper(name, id="same") for name in names])
