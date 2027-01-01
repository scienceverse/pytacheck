"""The metadata of deposits with many files (port of metacheck's test-repo-metadata-speed.R)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck.fair.rocrate import (
    _repo_metadata_variables,
    _rocrate_table_fields,
    _rocrate_variables,
)


def test_each_file_gets_its_own_variables() -> None:
    """Also with two files of one name, and a variable without a file."""
    files = ["a/d.csv", "b/d.csv", "a/d.csv", None]
    v = _rocrate_variables(
        [{"name": f"v{i}", "metacheck:sourceFile": f} for i, f in enumerate(files, 1)]
    )

    def ids(file: str) -> list[Any]:
        fields = _rocrate_table_fields(file, v, {})
        found = fields.get("metacheck:variables", [])
        return [x["@id"] for x in (found if isinstance(found, list) else [found])]

    assert ids(v["file"][0]) == ["#variable-1", "#variable-3"]
    assert ids(v["file"][1]) == ["#variable-2"]
    assert ids("other.csv") == []
    one = _rocrate_variables(
        [{"name": "v", "metacheck:sourceFile": f} for f in files], file_ids=[v["file"][1]]
    )
    assert one["file"] == [v["file"][1]]


def test_the_variables_of_a_file_keep_its_path_and_examples() -> None:
    cols = pd.DataFrame(
        {
            "source_file": ["d.csv", "e.csv", "f.csv"],
            "column_name": ["x", "x", "y"],
            "sample_values": ["1 | 2", "3 | 4", "5"],
        }
    )
    m = _repo_metadata_variables(cols, None, {"e.csv": "sub/e.csv", "d.csv": "d.csv"})
    assert [x["metacheck:sourceFile"] for x in m] == ["d.csv", "sub/e.csv", "f.csv"]
    assert [x["metacheck:sampleValues"] for x in m] == ["1 | 2", "3 | 4", "5"]
