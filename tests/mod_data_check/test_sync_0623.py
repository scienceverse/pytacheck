"""data_check after metacheck 0.6.2.30 (port of test-data-read.R and test-data-checks.R)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

import metacheck as pc
from metacheck.datacheck._checks_format import _bh_is_trial_level_file
from metacheck.datacheck._read_file import _data_read_file
from metacheck.datacheck._task_files import _task_file_columns
from metacheck.datacheck.files import _is_one_line_text, data_read_head, txt_classify_content
from metacheck.module import module_run
from metacheck.report.blocks import ReportTable

TEXT = "once upon a time there was a café in the old town " * 3000


def check(folder: Path) -> Any:
    paper = pc.test_paper("Data are shared.")
    return module_run(paper, "data_check", local_path=str(folder), local_only=True)


def test_a_long_text_on_one_line_is_not_read_as_a_table(tmp_path: Path) -> None:
    def write(name: str, content: str) -> str:
        path = tmp_path / name
        path.write_text(content, encoding="utf-8", newline="")
        return str(path)

    book = write("book.txt", TEXT)
    assert _is_one_line_text(book)
    assert data_read_head(book) is None
    assert _data_read_file(book)["tables"][0] is None
    assert txt_classify_content(book) is None
    assert not _bh_is_trial_level_file(book)
    assert _task_file_columns(book) == []

    # a line break or a separator near the start: read as before
    assert not _is_one_line_text(write("two.txt", f"text\n{TEXT}"))
    n = range(1, 12001)
    lines = [",".join(f"column_{i}" for i in n), ",".join(map(str, n)), ""]
    wide = write("wide.csv", "\n".join(lines))
    assert Path(wide).stat().st_size > 100_000
    assert not _is_one_line_text(wide)
    head = data_read_head(wide)
    assert head is not None and head.shape[1] == 12000
    # UTF-16: a null byte in each separator
    (tmp_path / "utf16.csv").write_bytes(("a b," * 40_000).encode("utf-16-be"))
    assert not _is_one_line_text(str(tmp_path / "utf16.csv"))

    # a small file, another format, a missing file
    assert not _is_one_line_text(write("small.txt", "one line of text"))
    assert not _is_one_line_text(write("book.md", TEXT))
    assert not _is_one_line_text("no_such_file.txt")
    assert not _is_one_line_text(None)


def test_a_long_text_on_one_line_is_reported_as_no_table(tmp_path: Path) -> None:
    (tmp_path / "corpus.dat").write_text("once upon a time there was a cat " * 5000)
    scores = pd.DataFrame({"id": range(1, 6), "score": [2, 4, 3, 5, 1]})
    scores.to_csv(tmp_path / "scores.csv", index=False)
    mo = check(tmp_path)
    row = mo["structure"].set_index("file_name").loc["corpus.dat"]
    assert not row["tabular_usable"]
    assert "one long text on a single line" in row["non_tabular_reason"]
    assert set(mo.table["source_file"]) == {"scores.csv"}


def test_the_report_shows_the_first_20_rows_of_each_data_file(tmp_path: Path) -> None:
    # each value occurs once, so a value found in the report shows that row
    for n in (20, 60):
        rows = range(1, n + 1)
        frame = pd.DataFrame({"trial": [f"t{n}x{i}x" for i in rows], "rt": [500 + i for i in rows]})
        frame.to_csv(tmp_path / f"rows{n}.csv", index=False)
    mo = check(tmp_path)
    shown: list[Any] = []
    said: list[str] = []

    def walk(x: Any) -> None:
        if isinstance(x, ReportTable):
            shown.append(x.data)
        elif isinstance(x, str):
            said.append(x)
        elif isinstance(x, list | tuple):
            for item in x:
                walk(item)

    walk(mo.report)
    previews = [t["trial"].tolist() for t in shown if "trial" in t.columns]
    assert sorted(map(len, previews)) == [20, 20]
    assert {rows[-1] for rows in previews} == {"t60x20x", "t20x20x"}
    # a file of 20 rows is shown whole, without a note
    assert [x for x in said if "Showing the first" in x] == ["*Showing the first 20 of 60 rows.*"]
    # the output keeps every row
    assert sorted(len(t) for t in mo["previews"].values()) == [20, 60]
