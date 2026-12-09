"""File reading, typing and naming synchronised with metacheck 0.5.2.26 (from 0.4.4.40).

Mirrors the new tests of tests/testthat/test-data-checks.R (.data_doc_role, text_peek),
test-data-read.R (the delimiter, .count_fields, the largest table of a workspace) and
test-file_category.R (filetype, check_file_naming, the new file types).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from metacheck.datacheck.files import (
    _FILE_TYPE_CROSSWALK,
    _count_fields,
    _data_doc_role,
    _sniff_delimiter,
    data_classify_files,
    data_read_head,
    text_peek,
)
from metacheck.fileinfo.category import file_category, filetype
from metacheck.fileinfo.naming import _file_naming_check_names, check_file_naming
from metacheck.fileinfo.types import file_types

DATA = Path(__file__).parent / "data"
INF = float("inf")


# -- test-data-checks.R --------------------------------------------------------------


def test_data_doc_role_follows_the_type_the_caller_gives() -> None:
    # by its name alone "notes.pdf" is documentation, in the folder "Materials"
    # it is materials: the role contradicted the type of the same file
    fn = [
        "notes.pdf",
        "protocol.pdf",
        "readme.md",
        "codebook.xlsx",
        "Data description.docx",
        "d.csv",
    ]
    fp = [
        "Materials/notes.pdf",
        "protocol.pdf",
        "readme.md",
        "codebook.xlsx",
        "Materials/Data description.docx",
        "data/d.csv",
    ]
    types = data_classify_files(fn, fp)
    assert types[0] == "materials"
    assert _data_doc_role(fn, types) == [
        None,
        "supplemental",
        "readme",
        "codebook",
        "readme",
        None,
    ]
    # without the type the files are classified by name, as before
    by_name = ["supplemental", "supplemental", "readme", "codebook", "readme", None]
    assert _data_doc_role(fn) == by_name
    assert _data_doc_role(fn, data_classify_files(fn)) == by_name


def test_text_peek_reads_a_large_utf8_file_whose_first_part_ends_inside_a_character(
    tmp_path: Path,
) -> None:
    # Russian words, two bytes for each letter: the first 65,536 bytes end after the
    # first byte of a letter, which made the whole text invalid UTF-8
    word = "".join(map(chr, [1080, 1084, 1103, 44, 1075, 1086, 1088, 1086, 1076]))
    f = tmp_path / "ru.csv"
    f.write_bytes("\n".join([word] * 7000).encode("utf-8"))
    assert text_peek(str(f), 2) == [word, word]
    # a Latin-1 file of that size is still read as Latin-1
    l1 = tmp_path / "l1.txt"
    l1.write_bytes(b"caf\xe9 notes\n" * 8000)
    assert text_peek(str(l1), 1) == ["caf\u00e9 notes"]


def test_text_peek_reads_utf16_without_a_byte_order_mark_in_either_byte_order(
    tmp_path: Path,
) -> None:
    for enc in ("utf-16-le", "utf-16-be"):
        f = tmp_path / f"{enc}.txt"
        f.write_bytes("id,name\n1,Anna\n".encode(enc))
        assert text_peek(str(f), 2) == ["id,name", "1,Anna"], enc


# -- test-data-read.R -----------------------------------------------------------------


def test_data_read_head_finds_the_delimiter_when_column_names_hold_commas(
    tmp_path: Path,
) -> None:
    # the comma was chosen because it occurs most often in the first line
    semi = tmp_path / "semi.csv"
    semi.write_text('"Age, years";"Score, raw, total";id\n23;5;1\n24;6;2\n', encoding="utf-8")
    assert _sniff_delimiter(str(semi)) == ";"
    got = data_read_head(str(semi), n_rows=INF)
    assert got is not None
    assert list(got.columns) == ["Age, years", "Score, raw, total", "id"]
    tab = tmp_path / "tab.txt"
    tab.write_text("id\tnote, long, with, commas\tcond\n1\tx\ta\n2\ty\tb\n", encoding="utf-8")
    assert _sniff_delimiter(str(tab)) == "\t"
    # a comma-separated file with semicolons inside a quoted value stays a csv
    txt = tmp_path / "txt.csv"
    txt.write_text('id,comment\n1,"well; it was fine; really"\n2,ok\n', encoding="utf-8")
    assert _sniff_delimiter(str(txt)) == ","
    # semicolons with decimal commas
    dec = tmp_path / "dec.csv"
    dec.write_text("id;rt;acc\n1;501,5;0,81\n2;503,0;0,82\n", encoding="utf-8")
    assert _sniff_delimiter(str(dec)) == ";"


def test_count_fields_counts_a_delimiter_only_outside_double_quotes() -> None:
    assert _count_fields("", ",") == 0
    assert _count_fields("a", ",") == 1
    assert _count_fields('"a,b",c', ",") == 2
    assert _count_fields('"a""b,c",d,,', ",") == 4
    assert _count_fields('caf\u00e9;"x;y";z', ";") == 3


def test_data_read_head_reads_the_largest_table_of_an_rdata_workspace() -> None:
    # the tables of a workspace have no fixed order: of the data and a two-row
    # codebook, the codebook was read and the data were not checked
    # (fixtures written by data/make_fixtures.R)
    f = DATA / "data_and_codebook.RData"
    got = data_read_head(str(f), n_rows=INF)
    assert got is not None
    assert list(got.columns) == ["id", "score"]
    head = data_read_head(str(f), n_rows=5)
    assert head is not None
    assert len(head) == 5
    got = data_read_head(str(DATA / "three_frames.RData"), n_rows=INF)
    assert got is not None
    assert list(got.columns) == ["id", "rt", "correct"]


# -- test-file_category.R -------------------------------------------------------------


def test_compressed_bed_files_are_data() -> None:
    # .bed (genomic intervals) is data in file_types, so its compressed form is too
    assert data_classify_files(["reads.bed", "reads.bed.gz"]) == ["data", "data"]
    assert data_classify_files(["reads.wxyz.gz"]) == ["unknown"]


def test_filetype_gives_na_for_a_name_without_a_known_extension() -> None:
    ft = filetype(["README", "data.csv", "x.unknownext"]).tolist()
    assert pd.isna(ft[0]) and ft[1] == "data" and pd.isna(ft[2])
    assert pd.isna(filetype(["README"]).iloc[0])
    # a file without a type is classified as before
    a = file_category(pd.DataFrame({"name": ["README"], "filetype": filetype(["README"])}))
    b = file_category(pd.DataFrame({"name": ["README"], "filetype": ["NA"]}))
    assert a["file_category"].tolist() == b["file_category"].tolist()


def test_check_file_naming_lists_the_files_in_order_each_files_rules_in_a_fixed_order() -> None:
    out = check_file_naming(
        ["my file.csv", "ok.R", "r\u00e9sum\u00e9 (2).txt", "s1.csv", "s10.csv", "t2.csv"]
    )
    assert out["file_name"].tolist() == [
        "my file.csv",
        *["r\u00e9sum\u00e9 (2).txt"] * 3,
        "s1.csv",
    ]
    assert out["rule"].tolist() == [
        "spaces",
        "spaces",
        "special-characters",
        "diacritics",
        "zero-padding",
    ]
    assert out["severity"].tolist() == ["bad"] * 4 + ["suggestion"]
    assert "pad to 2 digits" in out["detail"].iloc[4]
    assert len(check_file_naming(["clean.csv", "also_clean.R"])) == 0
    assert len(_file_naming_check_names([])) == 0


def test_check_file_naming_compares_numbering_within_one_folder_of_one_repository() -> None:
    # fig1.png in one repository was marked because another held fig10.png
    names = ["fig1.png", "fig10.png"]
    two_repos = check_file_naming(names, file_path=names, repo=["r", "s"])
    assert "zero-padding" not in two_repos["rule"].tolist()
    two_folders = check_file_naming(
        names, file_path=["study1/fig1.png", "study2/fig10.png"], repo="r"
    )
    assert "zero-padding" not in two_folders["rule"].tolist()
    # in one folder they are siblings, as before
    one_folder = check_file_naming(
        names, file_path=["study1/fig1.png", "study1/fig10.png"], repo="r"
    )
    assert one_folder.loc[one_folder["rule"] == "zero-padding", "file_name"].tolist() == [
        "fig1.png"
    ]
    # names given without folders are compared with each other, as before
    assert check_file_naming(names)["rule"].tolist() == ["zero-padding"]


def test_the_files_of_survey_programs_have_the_type_survey() -> None:
    survey = ["qsf", "lss", "lsa", "lsg", "lsq", "lsl", "sss", "mdd", "fmf", "qes", "epx"]
    assert filetype([f"study.{e}" for e in survey]).tolist() == ["survey"] * len(survey)
    assert filetype(["Study.QSF"]).tolist() == ["survey"]
    # one type per extension, so a join on the extension adds no rows
    assert not file_types()["ext"].duplicated().any()
    # in the data check a questionnaire is materials; a Qualtrics or LimeSurvey file,
    # which parse_qsf() and parse_lss() read as a codebook, is documentation
    assert data_classify_files(["study1.qsf", "study1.lss", "study1.qes"]) == [
        "documentation",
        "documentation",
        "materials",
    ]
    # .dcf is not a survey file: RStudio writes its publishing records in it
    assert pd.isna(filetype(["Document.dcf"]).iloc[0])


def test_frequent_extensions_of_research_deposits_have_a_type_the_data_check_agrees_with() -> None:
    names = [
        "map.shp",
        "map.dbf",
        "seq.fasta",
        "tree.nwk",
        "model.stan",
        "refs.bib",
        "CITATION.cff",
        "paper.sty",
        "task.psyexp",
        "task.osexp",
        "lib.so",
        ".gitattributes",
    ]
    assert filetype(names).tolist() == [
        "data",
        "data",
        "data",
        "data",
        "code",
        "reference",
        "reference",
        "typesetting",
        "experiment",
        "experiment",
        "exec",
        "config",
    ]
    ft = file_types()
    # every type has a class in the data check
    assert set(ft["type"].dropna()) <= set(_FILE_TYPE_CROSSWALK)
    # the class the data check gives is the class of the type, for the added extensions
    ext = ["shp", "fasta", "newick", "sqlite3", "stan", "pyx", "bib", "ris", "sty", "latex"]
    ext += ["psyexp", "es3", "so", "pyd", "conf"]
    type_of = dict(zip(ft["ext"], ft["type"], strict=True))
    assert data_classify_files([f"file.{e}" for e in ext]) == [
        _FILE_TYPE_CROSSWALK[type_of[e]] for e in ext
    ]
