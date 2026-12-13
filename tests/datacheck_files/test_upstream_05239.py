"""Tests for upstream metacheck #806 and #808 (0.5.2.27..0.5.2.39).

Ports of the new tests in ``upstream/metacheck/tests/testthat/test-data-read.R``:
- PsychoPy headers with more fields than rows (#805 / #806)
- R ``write.table()`` tables written with row names (#631 / #808)
- ``txt_classify_content()`` recognising row-names tables and trailing empty cells
"""

from __future__ import annotations

import math
from pathlib import Path

from metacheck.datacheck.files import (
    _first_line_fields,
    _row_names_header,
    data_read_head,
    txt_classify_content,
)


def test_data_read_head_keeps_header_with_more_fields_than_rows(tmp_path: Path) -> None:
    """PsychoPy writes a header with every column and rows ending before the last columns (#805)."""
    csv = tmp_path / "psychopy.csv"
    csv.write_text(
        "\n".join(
            [
                "trial,rt,resp,key,extra1,extra2",
                "1,0.512,left,x",
                "2,0.634,right,y",
                "3,0.498,left,x",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    df = data_read_head(csv, n_rows=math.inf)
    assert df is not None
    assert list(df.columns) == ["trial", "rt", "resp", "key", "extra1", "extra2"]
    assert len(df) == 3
    assert df["rt"].tolist() == [0.512, 0.634, 0.498]
    assert df["extra2"].isna().all()
    df2 = data_read_head(csv, n_rows=2)
    assert df2 is not None
    assert list(df2.columns) == list(df.columns)
    assert len(df2) == 2
    assert _first_line_fields(csv, ",") == 6

    # a title line above a table is still not taken for the header
    title = tmp_path / "title.csv"
    title.write_text("Table 1\nid,score\n1,10\n2,12\n3,9\n", encoding="utf-8")
    df_title = data_read_head(title, n_rows=math.inf)
    assert df_title is not None
    assert list(df_title.columns) == ["id", "score"]


def test_table_written_with_row_names_keeps_its_header(tmp_path: Path) -> None:
    """R's write.table() writes row names without a header column (#631)."""
    txt = tmp_path / "rn.txt"
    txt.write_text(
        "\n".join(
            [
                '"site"\t"rich"\t"ph"',
                '"1"\t"a"\t7\t7.09',
                '"2"\t"b"\t10\t7.2',
                '"3"\t"c"\t14\t7.25',
                '"4"\t"d"\t9\t6.9',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert _row_names_header(txt, "\t") == 1
    df = data_read_head(txt, n_rows=math.inf)
    assert df is not None
    assert list(df.columns) == ["row_names", "site", "rich", "ph"]
    assert len(df) == 4
    assert df["rich"].tolist() == [7, 10, 14, 9]
    assert df["ph"].tolist() == [7.09, 7.2, 7.25, 6.9]
    assert [str(v) for v in df["row_names"].tolist()] == ["1", "2", "3", "4"]
    df2 = data_read_head(txt, n_rows=2)
    assert df2 is not None
    assert list(df2.columns) == list(df.columns)
    assert len(df2) == 2
    assert txt_classify_content(txt) == "data"

    # with commas, without quotes, and below a comment line
    csv = tmp_path / "plots.csv"
    csv.write_text(
        "\n".join(
            [
                "# plots",
                "Achmil,Dacglo,Plalan",
                "LDF1,7.75,1.7,37.1",
                "LDF2,10.2,0,65.55",
                "LDF3,3.1,2.2,40",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert _row_names_header(csv, ",") == 2
    df_csv = data_read_head(csv, n_rows=math.inf)
    assert df_csv is not None
    assert list(df_csv.columns) == ["row_names", "Achmil", "Dacglo", "Plalan"]
    assert df_csv["row_names"].tolist() == ["LDF1", "LDF2", "LDF3"]
    assert df_csv["Dacglo"].tolist() == [1.7, 0.0, 2.2]

    # not a table with row names: same width, trailing delimiter, title above header, 2 lines
    same = tmp_path / "same.csv"
    same.write_text("id,score\n1,10\n2,12\n3,9\n", encoding="utf-8")
    assert _row_names_header(same, ",") is None

    ends = tmp_path / "ends.csv"
    ends.write_text("id,score\n1,10,\n2,12,\n3,9,\n", encoding="utf-8")
    assert _row_names_header(ends, ",") is None

    title = tmp_path / "title2.csv"
    title.write_text("Table 1, results\nid,group,score\n1,a,10\n2,b,12\n", encoding="utf-8")
    assert _row_names_header(title, ",") is None

    short = tmp_path / "short.csv"
    short.write_text("a,b\nx,1,2\n", encoding="utf-8")
    assert _row_names_header(short, ",") is None


def test_txt_classify_content_recognises_rows_ending_in_empty_cells(tmp_path: Path) -> None:
    """Tables whose rows end in empty cells are recognised; code and lists are not (#631)."""
    txt = tmp_path / "trailing.txt"
    txt.write_text(
        "\n".join(
            [
                "id\tweight\tdate\tnote",
                "1\t132.0\t2018-06-28\t",
                "2\t142.9\t2018-06-29\tdead",
                "3\t120.1\t\t",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert txt_classify_content(txt) == "data"

    prose = tmp_path / "prose.txt"
    prose.write_text(
        "This file describes the data, the code, and the licence.\n"
        "Contact the authors for questions.\nThank you.\n",
        encoding="utf-8",
    )
    assert txt_classify_content(prose) is None

    code = tmp_path / "code.txt"
    code.write_text(
        "import java.io.*;\nimport javax.imageio.*;\nint n = 3;\nrun(n);\n",
        encoding="utf-8",
    )
    assert txt_classify_content(code) is None

    lst = tmp_path / "list.txt"
    lst.write_text('"Bellbird",\n"Falcon",\n"Kaka",\n"Tui",\n', encoding="utf-8")
    assert txt_classify_content(lst) is None

    head_end = tmp_path / "head_end.txt"
    head_end.write_text(
        "Selection\tView\tSpecies\t\n"
        "1\tSpectrogram 1\tWOTH\n"
        "2\tSpectrogram 1\tEATO\n"
        "3\tSpectrogram 1\tWOTH\n",
        encoding="utf-8",
    )
    assert txt_classify_content(head_end) == "data"
