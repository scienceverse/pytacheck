"""Tests for file categories, file types and file naming (port of test-file_category.R).

Ports ``tests/testthat/test-file_category.R`` and adds checks of the bundled
``metacheck::file_types`` table and of ``check_file_naming()`` (which has no
testthat file upstream; its behaviour is covered by the parity cases).
"""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck
from metacheck.fileinfo import check_file_naming, file_category, file_types, filetype
from metacheck.fileinfo.naming import FILE_NAMING_SEVERITY


def test_file_category_empty_vector_and_frame() -> None:
    # handle zero results and/or OSF down
    assert len(file_category(pd.DataFrame())) == 0
    assert len(file_category([])) == 0


def test_file_category_as_vector() -> None:
    contents = ["a.csv", "b.R", "codebook.xlsx", "readme.txt", "ambiguous", "file.json"]
    summary = file_category(contents)
    # .json is "data" in file_types since metacheck d52b3fd (it was listed as
    # both code and data, which file_category() left undecided)
    assert summary["file_category"].tolist() == [
        "data",
        "code",
        "codebook",
        "readme",
        pd.NA,
        "data",
    ]
    assert list(summary.columns) == ["name", "filetype", "file_category"]
    assert summary["filetype"].tolist() == ["data", "code", "data", "text", "", "data"]


def test_file_category_as_data_frame() -> None:
    contents = pd.DataFrame(
        {
            "name": ["a.csv", "b.R", "codebook.xlsx", "readme.txt", "ambiguous", "file.json"],
            "category": ["code", "data", "data", "code", "code", None],
            "filetype": ["data", "code", "data", "text", "text", "code;data"],
        }
    )
    summary = file_category(contents)
    # not currently categorising from category; an explicit "code;data"
    # filetype is still left undecided
    assert summary["file_category"].tolist() == ["data", "code", "codebook", "readme", pd.NA, pd.NA]
    # the input is not modified
    assert "file_category" not in contents.columns


def test_data_classify_files_genomic_formats() -> None:
    from metacheck.datacheck.files import data_classify_files

    contents = [
        "sample.fasta",
        "sample.fa",
        "sample.fq",
        "sample.fastq",
        "sample.fasta.gz",
        "sample.fa.gz",
        "sample.fq.gz",
        "sample.fastq.gz",
    ]
    assert data_classify_files(contents) == ["data"] * len(contents)
    assert data_classify_files("random_archive.tar.gz") == ["unknown"]
    assert data_classify_files("random.gz") == ["unknown"]
    # A single compressed file is typed as the file inside it (metacheck 0.4.4.4, #648): .dat is
    # not format-locked, but the crosswalk makes "sample.dat" data, and so "sample.dat.gz" too.
    assert data_classify_files("sample.dat.gz") == data_classify_files("sample.dat")


def test_data_classify_files_build_files_notices_stata_help_and_compressed() -> None:
    """Port of "data_classify_files types build files, notices, Stata help and compressed files"."""
    from metacheck.datacheck.files import data_classify_files
    from metacheck.fileinfo.naming import check_file_naming

    x = [
        "Makefile",
        "Dockerfile",
        "Snakefile_inflation",
        "Makefile.win",
        "postBuild",
        "NOTICE",
        "NEWS",
        "CHANGELOG",
        "asdoc.sthlp",
        "estadd.hlp",
        "scan.nii.gz",
        "trials.csv.gz",
        "ids.txt.xz",
        # not changed: a type found otherwise, an archive, an unknown format
        "makefile.txt",
        "news.md",
        "pkg.tar.gz",
        "reads.wxyz.gz",
        "newsletter",
    ]
    assert data_classify_files(x) == [
        *["code"] * 5,
        *["documentation"] * 5,
        "data",
        "data",
        "documentation",
        "documentation",
        "documentation",
        "unknown",
        "unknown",
        "unknown",
    ]
    # .bed (genomic intervals) is data in file_types, so its compressed form is too
    assert data_classify_files(["reads.bed", "reads.bed.gz"]) == ["data", "data"]
    # a compressed file in a folder is typed with its path, as the file inside
    assert data_classify_files("x.gz", "raw/x.gz") == ["unknown"]
    assert data_classify_files("trials.txt.gz", "data/trials.txt.gz") == data_classify_files(
        "trials.txt", "data/trials.txt"
    )
    # a file of an unknown type is not a naming problem
    assert len(check_file_naming("model.joblib", data_type="unknown")) == 0


def test_add_filetype() -> None:
    files = {
        "datarelease.pdf": "text",  # pdf cannot be data or code
        "my_r_code.pdf": "text",
        "data.sas": "stats",  # sas is always code
        "codebook.sas": "stats",
        "codebook.pdf": "text",
    }
    ft = filetype(list(files))
    assert ft.tolist() == list(files.values())
    assert ft.index.tolist() == list(files)


def test_edge_case_summarise() -> None:
    contents = pd.DataFrame(
        {
            "name": [
                "datarelease.pdf",
                "data.pdf",
                "my_r_code.pdf",
                "readme.xls",
                "data.sas",
                "codebook.sas",
                "readme.sas",
                "codebook.pdf",
            ],
            "category": [None, "data", None, "project", None, None, None, None],
            "classify": [None, None, None, "readme", "code", "codebook", "readme", "codebook"],
        }
    )
    contents["filetype"] = filetype(contents["name"]).tolist()
    summary = file_category(contents)
    expected = [None if pd.isna(v) else v for v in contents["classify"]]
    assert [None if pd.isna(v) else v for v in summary["file_category"]] == expected


def test_filetype_quirks() -> None:
    # unknown extensions give NA (metacheck 0.5); the name's last "." part is the extension
    ft = filetype(["noext", "x.", "a.R.", "b.json", "c.JSON", "d.İNİ", None])
    assert [None if pd.isna(v) else v for v in ft] == [
        None,
        None,
        "code",
        "data",
        "data",
        "config",
        None,
    ]
    with pytest.raises(IndexError):
        filetype([""])
    assert len(filetype([])) == 0


def test_file_category_compound_types() -> None:
    # a name ending in two known extensions (fq.gz and gz) has a compound type
    out = file_category(
        ["x.jasp", "sample.fq.gz", "c.tar.gz", "x.json", "run.sh", "x.sps", "page.html"]
    )
    assert out["filetype"].tolist() == [
        "data",
        "data;archive",
        "archive",
        "data",
        "code",
        "stats",
        "web",
    ]
    assert [None if v is pd.NA else v for v in out["file_category"]] == [
        "data",
        "data",
        None,
        "data",
        "code",
        "code",
        None,
    ]


def test_file_category_null_and_errors() -> None:
    assert file_category(None) == {"filetype": [], "file_category": []}
    with pytest.raises(ValueError, match="replacement has 0 rows"):
        file_category(pd.DataFrame({"x": ["code", "data"]}))


def test_file_types_table() -> None:
    ft = file_types()
    assert list(ft.columns) == ["ext", "type"]
    # one type per extension (metacheck d52b3fd: 27 extensions were listed twice)
    assert len(ft) == 486
    assert not ft["ext"].duplicated().any()
    assert str(ft["ext"].dtype) == "string"
    types = dict(zip(ft["ext"], ft["type"], strict=True))
    for ext in ("json", "rds", "por", "jasp"):
        assert types[ext] == "data"
    for ext in ("sh", "bash", "bat", "js", "jsx", "ts", "tsx", "php", "asp", "jsp", "inc"):
        assert types[ext] == "code"
    assert types["html"] == types["htm"] == "web"
    assert types["3ds"] == "3D"
    assert types["yuv"] == "video"
    assert set(ft["type"]) == {
        "3D",
        "archive",
        "audio",
        "book",
        "code",
        "config",
        "data",
        "exec",
        "experiment",
        "font",
        "image",
        "reference",
        "slide",
        "stats",
        "survey",
        "text",
        "typesetting",
        "video",
        "web",
    }
    # a fresh copy each time
    ft.loc[0, "type"] = "changed"
    assert file_types().loc[0, "type"] != "changed"


def test_bundled_data_loader() -> None:
    from metacheck.resources.data import load_data

    ft = load_data("file_types")
    assert ft.shape == (486, 2)
    assert ft["ext"].iloc[0] == "1.ada"


def test_top_level_exports() -> None:
    assert metacheck.file_category is file_category
    assert metacheck.filetype is filetype
    assert metacheck.check_file_naming is check_file_naming


def test_check_file_naming_rules() -> None:
    out = check_file_naming(
        ["my file.csv", "data_2.csv", "data_11.csv", "résumé.txt", "x_20231301.csv", "ok.R"],
        data_type=["data", "data", "data", "documentation", "unknown", "code"],
    )
    assert list(out.columns) == ["file_name", "rule", "severity", "detail"]
    rules = list(zip(out["file_name"], out["rule"], strict=True))
    assert ("my file.csv", "spaces") in rules
    assert ("résumé.txt", "special-characters") in rules
    assert ("résumé.txt", "diacritics") in rules
    # a file of an unknown type is not a naming problem (#648)
    assert ("x_20231301.csv", "unclassifiable") not in rules
    assert ("data_2.csv", "zero-padding") in rules
    assert "ok.R" not in out["file_name"].tolist()
    assert set(out["severity"]) <= {"bad", "suggestion"}
    assert out.loc[out["rule"] == "zero-padding", "severity"].tolist() == ["suggestion"]
    assert FILE_NAMING_SEVERITY["path-length-255"] == "bad"


def test_check_file_naming_has_no_date_rule() -> None:
    # metacheck 8c1f6c1 (#462): an 8-digit run is not checked as a YYYYMMDD
    # date, so a long numeric ID is not reported as invalid dates
    out = check_file_naming(
        ["sample_1234567890123456.csv", "x_20231301.csv"], data_type=["data", "data"]
    )
    assert len(out) == 0
    assert "date-format" not in FILE_NAMING_SEVERITY


def test_check_file_naming_clean_and_empty() -> None:
    out = check_file_naming(["analysis.R", "data.csv"])
    assert len(out) == 0
    assert list(out.columns) == ["file_name", "rule", "severity", "detail"]
    assert len(check_file_naming([])) == 0


def test_check_file_naming_path_lengths() -> None:
    long_path = "d" * 101 + "/" + "f" * 160
    out = check_file_naming(["x.R"], file_path=[long_path])
    assert out["rule"].tolist() == [
        "path-length-255",
        "path-length-228",
        "directory-length-100",
        "filename-length-50",
    ]
    assert out["detail"].tolist()[0] == "The path is 262 characters, over the 255-character limit"
    assert out["detail"].tolist()[3] == "The file name is 160 characters, over the recommended 50"
    # a file without a name has nothing to check (U122)
    assert check_file_naming(["a.R", None]).empty


def test_is_readme_name() -> None:
    from metacheck.fileinfo.category import is_readme_name

    assert is_readme_name(
        ["README", "Read_me.txt", "DataReadMe.md", "read.me.txt", "spread.means.csv"]
    ) == [
        True,
        True,
        True,
        True,
        False,
    ]
