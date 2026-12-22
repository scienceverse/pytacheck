"""Tests for the JASP (.jasp) reader (port of tests/testthat/test-jasp.R, plus extras)."""

from __future__ import annotations

import json
import re
import sqlite3
import struct
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from metacheck.statout.jasp import (
    _html_inline_images,
    _jasp_analyses_summary,
    _jasp_binary_labels,
    _url_decode,
    export_jasp_html,
    import_jasp,
)

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures" / "archives"


@pytest.fixture
def sample_jasp(fixtures_dir: Path) -> Path:
    return fixtures_dir / "formats" / "sample.jasp"


def test_import_jasp_reads_a_real_binary_format_file(sample_jasp: Path) -> None:
    r = import_jasp(sample_jasp)
    assert r["format"] == "binary"
    assert r["data"].shape == (32, 40)
    assert "Age" in r["data"].columns


def test_import_jasp_attaches_haven_style_value_labels(sample_jasp: Path) -> None:
    r = import_jasp(sample_jasp)
    col_attrs = r["data"].attrs["col_attrs"]
    assert any("labels" in a for a in col_attrs.values())


def test_import_jasp_recovers_the_stored_analyses(sample_jasp: Path) -> None:
    r = import_jasp(sample_jasp)
    assert r["analyses"] is not None
    assert len(_jasp_analyses_summary(r["analyses"])) >= 1


def test_import_jasp_errors_on_a_non_jasp_file(tmp_path: Path) -> None:
    f = tmp_path / "not.jasp"
    f.write_text("not a zip\n")
    with pytest.raises(ValueError, match=re.escape("as a .jasp (zip) archive")):
        import_jasp(f)


def make_sqlite_jasp(d: Path) -> Path:
    """The minimal SQLite-format .jasp metacheck's test builds from the schema."""
    sq = d / "internal.sqlite"
    con = sqlite3.connect(sq)
    con.execute("CREATE TABLE Columns (id INT, name TEXT, columnType TEXT, colIdx INT, title TEXT)")
    con.execute(
        "INSERT INTO Columns VALUES (1,'grp','nominal',0,'grp'),(2,'score','scale',1,'Total')"
    )
    con.execute("CREATE TABLE DataSet_1 (rowNumber INT, Column_1_INT INT, Column_2_DBL REAL)")
    con.execute("INSERT INTO DataSet_1 VALUES (0,1,1.5),(1,2,2.5),(2,1,3.5)")
    con.execute("CREATE TABLE Labels (columnId INT, value INT, ordering INT, label TEXT)")
    con.execute("INSERT INTO Labels VALUES (1,1,0,'Control'),(1,2,1,'Treatment')")
    con.execute("CREATE TABLE DataSets (dataFilePath TEXT)")
    con.execute("INSERT INTO DataSets VALUES ('orig.csv')")
    con.commit()
    con.close()
    jasp = d / "sqlite.jasp"
    with zipfile.ZipFile(jasp, "w") as zf:
        zf.write(sq, "internal.sqlite")
    return jasp


def test_import_jasp_reads_the_modern_sqlite_format(tmp_path: Path) -> None:
    r = import_jasp(make_sqlite_jasp(tmp_path))
    assert r["format"] == "sqlite"
    assert len(r["data"]) == 3
    assert r["data"]["grp"].tolist() == [1, 2, 1]
    assert r["data"]["score"].tolist() == [1.5, 2.5, 3.5]
    col_attrs = r["data"].attrs["col_attrs"]
    assert col_attrs["grp"]["labels"] == [("Control", 1.0), ("Treatment", 2.0)]
    assert col_attrs["score"]["label"] == "Total"
    assert r["data_file_path"] == "orig.csv"
    assert "analyses" not in r


def test_sqlite_fixture_types_and_missing_codes() -> None:
    r = import_jasp(FIX / "sqlite.jasp")
    df = r["data"]
    assert list(df.columns) == ["grp", "score", "rating", "weight"]
    # SQLite columns are read via CAST(... AS REAL) / numeric conversion (float64)
    assert df["grp"].dtype == "float64"
    assert df["rating"].isna().tolist() == [False, True, False]
    assert df["weight"].dtype == "float64"
    assert df["weight"].iloc[0] == 70.0
    assert pd.isna(df["weight"].iloc[1])
    assert df["weight"].iloc[2] == 80.0
    assert r["columns"]["type"].tolist() == ["nominal", "scale", "ordinal", "scale"]


def test_binary_fixture_without_analyses() -> None:
    r = import_jasp(FIX / "binary.jasp")
    assert list(r) == ["data", "columns", "format", "data_file_path"]
    df = r["data"]
    assert df["id"].tolist() == [7, 8]
    assert pd.isna(df["rt"].iloc[1])
    assert df.attrs["col_attrs"]["rt"] == {"label": "Reaction time"}
    # value labels only: no variable label is invented from them (R's
    # attr(x, "label") partially matches "labels", U145)
    assert df.attrs["col_attrs"]["cond"] == {"labels": [("A", 1.0), ("B", 2.0)]}
    assert "id" not in df.attrs["col_attrs"]
    assert r["data_file_path"] == "C:/data/study.csv"


def test_import_jasp_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=re.escape("File not found")):
        import_jasp(tmp_path / "none.jasp")
    other = tmp_path / "x.txt"
    other.write_text("x")
    with pytest.raises(ValueError, match=re.escape("Not a .jasp file")):
        import_jasp(other)
    with pytest.raises(ValueError, match=re.escape("Unrecognised .jasp")):
        import_jasp(FIX / "nodata.jasp")


def test_jasp_binary_labels_falls_back_to_xdata() -> None:
    xdat = {"g": {"labels": [[1, "a"], ["2", "b"], ["x", "bad"], [4, ""]]}}
    assert _jasp_binary_labels({"name": "g", "labels": []}, xdat) == [("a", 1.0), ("b", 2.0)]
    assert _jasp_binary_labels({"name": "h"}, xdat) == []
    assert _jasp_binary_labels({"name": "g", "labels": [[3, "own"]]}, xdat) == [("own", 3.0)]
    # repeated codes and labels are kept (R's named vector), a JSON null entry is an error
    assert _jasp_binary_labels({"labels": [[1, "one"], [1, "uno"]]}, {}) == [
        ("one", 1.0),
        ("uno", 1.0),
    ]
    assert _jasp_binary_labels({"labels": [[-9, "Missing"], [-8, "Missing"]]}, {}) == [
        ("Missing", -9.0),
        ("Missing", -8.0),
    ]
    with pytest.raises(ValueError, match="values must be length 1"):
        _jasp_binary_labels({"labels": [[1, None]]}, {})


def test_jasp_analyses_summary_shapes() -> None:
    assert _jasp_analyses_summary(None) == []
    nested = {"analyses": [{"title": "T-Test", "module": "jasp"}, {"name": "anova"}, {}]}
    assert _jasp_analyses_summary(nested) == [
        "1. T-Test  [module: jasp]",
        "2. anova",
        "3. analysis",
    ]
    # names match exactly ("titles" is not "title": D81), and scalars
    assert _jasp_analyses_summary([{"titles": "x"}, "plain", 2.5, True]) == [
        "1. analysis",
        "2. plain",
        "3. 2.5",
        "4. TRUE",
    ]


def test_export_jasp_html_inlines_images(tmp_path: Path) -> None:
    out = export_jasp_html(FIX / "binary.jasp", tmp_path / "out.html")
    html = Path(out).read_text()
    assert "data:image/gif;base64," in html
    assert html.endswith("\n")
    default = tmp_path / "copy.JASP"
    default.write_bytes((FIX / "binary.jasp").read_bytes())
    assert export_jasp_html(default) == str(tmp_path / "copy.html")


def test_html_inline_images_every_occurrence(tmp_path: Path) -> None:
    # U148: a plot shown twice is inlined twice (R's sub() only the first)
    (tmp_path / "a b").mkdir()
    (tmp_path / "a b" / "p.png").write_bytes(b"png")
    html = '<img src="a%20b/p.png"><img src="a%20b/p.png"><img src="//x.org/p.png">'
    out = _html_inline_images(html, str(tmp_path))
    assert out.count("data:image/png;base64,cG5n") == 2
    assert 'src="a%20b/p.png"' not in out
    assert 'src="//x.org/p.png"' in out
    assert _url_decode("a%20b+c%2F") == "a b+c/"


def test_jasp_json_fixture_roundtrip(tmp_path: Path) -> None:
    meta = {"dataSet": {"rowCount": 2, "fields": [{"name": "x", "measureType": "Continuous"}]}}
    f = tmp_path / "m.jasp"
    with zipfile.ZipFile(f, "w") as zf:
        zf.writestr("metadata.json", json.dumps(meta))
        zf.writestr("data.bin", struct.pack("<2d", 1.0, float("nan")))
        zf.writestr("analyses.json", "{not json")
    r = import_jasp(f)
    assert r["data"]["x"].tolist()[0] == 1.0
    assert "analyses" not in r  # unparsable analyses.json -> NULL -> not set


def make_modern_sqlite_jasp(d: Path) -> Path:
    """JASP >= 0.17 SQLite layout where _INT holds internal label keys, _DBL and
    Labels.originalValueJson hold the data values (port of test-jasp.R)."""
    sq = d / "internal.sqlite"
    con = sqlite3.connect(sq)
    con.execute("CREATE TABLE Columns (id INT, name TEXT, columnType TEXT, colIdx INT, title TEXT)")
    con.execute(
        "INSERT INTO Columns VALUES (1,'item','ordinal',0,''),(2,'gender','nominal',1,''),"
        "(3,'score','scale',2,''),(4,'agree','ordinal',3,'')"
    )
    con.execute(
        "CREATE TABLE DataSet_1 (rowNumber INT, Column_1_DBL REAL, Column_1_INT INT,"
        "Column_2_DBL REAL, Column_2_INT INT, Column_3_DBL REAL, Column_3_INT INT,"
        "Column_4_DBL REAL, Column_4_INT INT)"
    )
    con.execute(
        "INSERT INTO DataSet_1 VALUES"
        "(0, 4.0, 1, 'nan', 1, 1.5, NULL, 1.0, 2),"
        "(1, 5.0, 2, 'nan', 2, 2.5, NULL, 2.0, 1),"
        "(2, 1.0, 5, 'nan', 1, 3.5, NULL, NULL, -2147483648)"
    )
    con.execute(
        "CREATE TABLE Labels (id INT, columnId INT, value INT, ordering INT,"
        "label TEXT, originalValueJson TEXT)"
    )
    con.execute(
        "INSERT INTO Labels VALUES"
        "(1,1,5,0,'1.0','1.0\n'),(2,1,4,1,'','2.0\n'),(3,1,1,2,'4','4.0\n'),(4,1,2,3,'','5.0\n'),"
        "(5,2,1,0,'Female','\"Female\"\n'),(6,2,2,1,'','\"Male\"\n'),"
        "(7,4,2,0,'disagree','1.0\n'),(8,4,1,1,'agree','2.0\n')"
    )
    con.execute("CREATE TABLE DataSets (dataFilePath TEXT)")
    con.execute("INSERT INTO DataSets VALUES ('orig.csv')")
    con.commit()
    con.close()
    jasp = d / "modern.jasp"
    with zipfile.ZipFile(jasp, "w") as zf:
        zf.write(sq, "internal.sqlite")
    return jasp


def test_import_jasp_reads_the_data_values_not_jasps_label_keys(tmp_path: Path) -> None:
    """Port of test-jasp.R: 'import_jasp reads the data values, not JASP's label keys'."""
    r = import_jasp(make_modern_sqlite_jasp(tmp_path))
    df = r["data"]
    col_attrs = df.attrs["col_attrs"]
    # numbers come from _DBL; JASP's "1.0"-style placeholders are not labels
    assert df["item"].tolist() == [4.0, 5.0, 1.0]
    assert "item" not in col_attrs
    # real labels are keyed on the data value; missing stays missing
    assert df["agree"].iloc[:2].tolist() == [1.0, 2.0]
    assert pd.isna(df["agree"].iloc[2])
    assert col_attrs["agree"]["labels"] == [("disagree", 1.0), ("agree", 2.0)]
    # text values keep the key as code, labelled with the text (or its label)
    assert df["gender"].tolist() == [1.0, 2.0, 1.0]
    assert col_attrs["gender"]["labels"] == [("Female", 1.0), ("Male", 2.0)]
    assert df["score"].tolist() == [1.5, 2.5, 3.5]


def test_import_jasp_reads_fields_that_mix_numbers_and_text(tmp_path: Path) -> None:
    """Port of test-jasp.R: 'import_jasp reads fields that mix numbers and text'."""
    sq = tmp_path / "internal.sqlite"
    con = sqlite3.connect(sq)
    con.execute("CREATE TABLE Columns (id INT, name TEXT, columnType TEXT, colIdx INT, title TEXT)")
    con.execute(
        "INSERT INTO Columns VALUES (1,'rating','scale',0,''),(2,'veg','nominal',1,''),"
        "(3,'lat','scale',2,''),(4,'done','nominal',3,'')"
    )
    con.execute(
        "CREATE TABLE DataSet_1 (rowNumber INT, Column_1_DBL REAL, Column_1_INT INT,"
        "Column_2_DBL REAL, Column_2_INT INT, Column_3_DBL REAL, Column_3_INT INT,"
        "Column_4_DBL REAL, Column_4_INT INT)"
    )
    con.execute(
        "INSERT INTO DataSet_1 VALUES"
        "(0, 'nan', -1, 'nan', -1, 'nan', -1, 'nan', 0),"
        "(1, 6.0, -1, 1.0, -1, 48.1535, -1, 0.0, 1),"
        "(2, 5.0, -1, 2.0, -1, '48.2169', -1, 1.0, 2)"
    )
    con.execute(
        "CREATE TABLE Labels (id INT, columnId INT, value INT, ordering INT,"
        "label TEXT, originalValueJson TEXT)"
    )
    con.execute(
        "INSERT INTO Labels VALUES (1,4,1,0,'0','0.0\n'),(2,4,2,1,'1','1.0\n'),"
        "(3,4,0,2,'WAHR','\"WAHR\"\n')"
    )
    con.execute("CREATE TABLE DataSets (dataFilePath TEXT)")
    con.execute("INSERT INTO DataSets VALUES ('orig.csv')")
    con.commit()
    con.close()
    jasp = tmp_path / "mixed.jasp"
    with zipfile.ZipFile(jasp, "w") as zf:
        zf.write(sq, "internal.sqlite")

    r = import_jasp(jasp)
    df = r["data"]
    # 'nan' is missing, not 0
    assert pd.isna(df["rating"].iloc[0])
    assert df["rating"].iloc[1:].tolist() == [6.0, 5.0]
    # _INT of -1 is "no label": the values come from _DBL
    assert pd.isna(df["veg"].iloc[0])
    assert df["veg"].iloc[1:].tolist() == [1.0, 2.0]
    # a number stored as text is still a number
    assert df["lat"].dtype == "float64"
    assert pd.isna(df["lat"].iloc[0])
    assert df["lat"].iloc[1:].tolist() == [48.1535, 48.2169]
    # a field with a text value keeps JASP's key as code, labelled with the value
    assert df["done"].tolist() == [0.0, 1.0, 2.0]
    assert df.attrs["col_attrs"]["done"]["labels"] == [("0", 1.0), ("1", 2.0), ("WAHR", 0.0)]


def test_import_jasp_recovers_numbers_via_labels_and_keeps_explicit_neg1_key(
    tmp_path: Path,
) -> None:
    """Covers key_num recovery when _DBL is absent and -1 kept when it is a real label key."""
    sq = tmp_path / "internal.sqlite"
    con = sqlite3.connect(sq)
    con.execute("CREATE TABLE Columns (id INT, name TEXT, columnType TEXT, colIdx INT, title TEXT)")
    con.execute("INSERT INTO Columns VALUES (1,'mapped','ordinal',0,''),(2,'neg','nominal',1,'')")
    con.execute("CREATE TABLE DataSet_1 (rowNumber INT, Column_1_INT INT, Column_2_INT INT)")
    con.execute("INSERT INTO DataSet_1 VALUES (0, 2, -1), (1, 1, 0), (2, -2147483648, -1)")
    con.execute(
        "CREATE TABLE Labels (id INT, columnId INT, value INT, ordering INT,"
        "label TEXT, originalValueJson TEXT)"
    )
    con.execute(
        "INSERT INTO Labels VALUES "
        "(1,1,2,0,'low','10.0\n'),(2,1,1,1,'high','20.0\n'),"
        "(3,2,-1,0,'Missing','\"Missing\"\n'),(4,2,0,1,'Valid','\"Valid\"\n')"
    )
    con.commit()
    con.close()
    jasp = tmp_path / "keys.jasp"
    with zipfile.ZipFile(jasp, "w") as zf:
        zf.write(sq, "internal.sqlite")

    r = import_jasp(jasp)
    df = r["data"]
    assert df["mapped"].iloc[:2].tolist() == [10.0, 20.0]
    assert pd.isna(df["mapped"].iloc[2])
    assert df.attrs["col_attrs"]["mapped"]["labels"] == [("low", 10.0), ("high", 20.0)]
    assert df["neg"].tolist() == [-1.0, 0.0, -1.0]
    assert df.attrs["col_attrs"]["neg"]["labels"] == [("Missing", -1.0), ("Valid", 0.0)]


def test_read_archive_json_drops_truncated_utf8(tmp_path: Path) -> None:
    """Port of test-jasp.R: .read_archive_json drops a character JASP cut in half."""
    from metacheck.statout.jasp import _read_archive_json

    f = tmp_path / "cut.json"
    f.write_bytes(b'{"a": "dok\xc5\x82adnie", "b": "najbli\xc5"}')
    with pytest.raises(UnicodeDecodeError):
        f.read_text(encoding="utf-8")
    j = _read_archive_json(f)
    assert j["a"] == "dokładnie"
    assert j["b"] == "najbli"
    # also works from raw bytes and binary streams (e.g. zipfile.ZipFile.open)
    with open(f, "rb") as fh:
        assert _read_archive_json(fh) == j
    assert _read_archive_json(f.read_bytes()) == j
