"""Tests ported from metacheck 0.5.2.26's tests/testthat/test-code_check.R (K-2 to K-10)."""

from __future__ import annotations

import gzip
import pickle
from pathlib import Path

from metacheck.codecheck.core import (
    _code_not_text,
    _code_strip_inline_comment,
    _code_strip_inline_comments,
    code_file_refs,
    code_install_packages,
    code_library_lines,
    code_library_names,
    code_line_stats,
    code_read,
    code_remove_comments,
    code_setwd,
)


def _frames_equal(a, b) -> bool:
    return a.reset_index(drop=True).equals(b.reset_index(drop=True))


def test_a_longer_name_that_ends_in_the_function_name_is_another_function() -> None:
    # K-5
    assert len(code_setwd(["my_setwd(x)", "obj.setwd(x)"])) == 0
    assert code_setwd(["my_setwd(x)", "setwd(y)"])["line"].tolist() == [2]
    assert len(code_install_packages(["my_install.packages(x)", "obj.install.packages(x)"])) == 0
    obs = code_install_packages(
        ["x <- 1", "utils::install.packages('a')", "install.packages(c('b', 'c'))"]
    )
    assert obs["install_packages_call"].tolist() == [
        "utils::install.packages('a')",
        "install.packages(c('b', 'c'))",
    ]
    assert obs["line"].tolist() == [2, 3]


def test_code_library_names_gives_the_package_not_an_argument_or_a_word_in_a_text() -> None:
    # K-3: reproducibility_check installs these names
    assert code_library_names('library(package = "lme4")', "R")["package"].tolist() == ["lme4"]
    assert code_library_names("library(help = dplyr)", "R")["package"].tolist() == []
    # a call or a namespace named inside a text is no call
    assert (
        code_library_names('message("please run library(instring) first")', "R")["package"].tolist()
        == []
    )
    obs = code_library_names('x <- xml2::xml_find_all(doc, "ancestor::sec | parent::p")', "R")
    assert obs["package"].tolist() == ["xml2"]
    # groundhog.library() takes code as a text
    obs = code_library_names('groundhog.library("library(aaa); library(bbb)", "2024-01-01")', "R")
    assert {"aaa", "bbb"} <= set(obs["package"])
    # p_load() with its packages on the following lines
    obs = code_library_names(["x <- 1", "pacman::p_load(", "  dplyr,", "  lme4)"], "R")
    assert set(obs["package"]) == {"pacman", "dplyr", "lme4"}
    assert obs.loc[obs["package"] == "dplyr", "line"].tolist() == [2]
    # Python: two statements on one line
    assert set(code_library_names("import os; import json", "Python")["package"]) == {"os", "json"}
    assert set(code_library_names("import numpy as np; x = 1", "Python")["package"]) == {"numpy"}


def test_a_block_comment_after_code_on_the_same_line_leaves_the_code() -> None:
    # K-2: the whole line was removed, so its file was not seen
    assert code_file_refs("use data2.dta /* load */", "Stata") == ["data2.dta"]
    assert code_file_refs("proc import datafile='a.csv' out=a; /* note */", "SAS") == ["a.csv"]
    assert code_file_refs("GET FILE='w.sav'. /* note */", "SPSS") == ["w.sav"]
    stata = [
        "use data2.dta /* load */",
        "/* only a comment */",
        "reg y x",
        "/* a block",
        "gen z = 1",
        "ends */",
        "sum y",
    ]
    assert code_remove_comments(stata, "Stata") == ["use data2.dta ", "reg y x", "sum y"]
    assert code_line_stats(stata, "Stata")["code_lines"] == 3
    # a block that opens after a one-line comment is still a block
    sas = ["x = 1; /* a */ /* b", "y = 2;", "c */", "z = 3;"]
    assert code_remove_comments(sas, "SAS") == ["z = 3;"]


def test_comments_removed_gives_the_same_answers() -> None:
    # K-9
    r = [
        "# library(old)",
        "library(dplyr) # load",
        "x <- read.csv('a.csv') # data",
        "y <- 'a # b'",
        "write.csv(x, 'out.csv')",
    ]
    nc = code_remove_comments(r, "R")
    assert _frames_equal(
        code_library_lines(nc, "R", comments_removed=True), code_library_lines(r, "R")
    )
    assert _frames_equal(
        code_library_names(nc, "R", comments_removed=True), code_library_names(r, "R")
    )
    assert code_file_refs(nc, "R", comments_removed=True) == code_file_refs(r, "R")
    assert code_file_refs(nc, "R", writes_only=True, comments_removed=True) == ["out.csv"]
    lines = ["x <- 1 # c", "u <- 'http://a.org/#top' # c", "no comment", "", "'it\\'s' # c"]
    assert _code_strip_inline_comments(lines, "#") == [
        _code_strip_inline_comment(x, "#") for x in lines
    ]


def test_code_file_refs_reads_stata_and_mplus_names_in_full() -> None:
    # K-4: Stata adds .dta to a name without an extension
    assert code_file_refs("use data, clear", "Stata") == ["data.dta"]
    assert code_file_refs("merge 1:1 id using other", "Stata") == ["other.dta"]
    # variables before `using` are not the file
    assert code_file_refs("use id age using big.dta", "Stata") == ["big.dta"]
    assert code_file_refs('import excel using "x.xlsx", firstrow', "Stata") == ["x.xlsx"]
    assert code_file_refs("import excel using x.xlsx", "Stata") == ["x.xlsx"]
    # a name in quotation marks may hold a space
    assert code_file_refs('use "my data", clear', "Stata") == ["my data.dta"]
    # a name that ends in a macro gets no .dta
    assert code_file_refs("use `file', clear", "Stata") == ["`file'"]
    assert code_file_refs(
        ["use wave1.dta", 'insheet using "07. Study 6 (Clean).csv", clear'], "Stata"
    ) == ["07. Study 6 (Clean).csv", "wave1.dta"]
    # Mplus: FILE IS, and a name without quotation marks
    assert code_file_refs("DATA: FILE IS ex3.1.dat;", "Mplus") == ["ex3.1.dat"]
    assert code_file_refs("DATA: FILE = ex3.1.dat;", "Mplus") == ["ex3.1.dat"]
    assert code_file_refs("TITLE: this file is about a model;", "Mplus") == []
    # the value of an argument that never names a file
    assert code_file_refs('read.csv("data.csv", na.strings = "N.A")', "R") == ["data.csv"]
    assert code_file_refs('readxl::read_excel("d.xlsx", sheet = "Sheet.1")', "R") == ["d.xlsx"]
    assert code_file_refs('pd.read_csv("d.csv", na_values="n.a", sep=";")', "Python") == ["d.csv"]


def test_text_that_code_read_reads_is_not_refused(tmp_path: Path) -> None:
    # K-6: a script that starts with "BZh", and UTF-16 without a byte order mark
    (tmp_path / "bzh.R").write_text("BZhang <- 1\nx <- 2\n", encoding="utf-8")
    (tmp_path / "utf16_nobom.do").write_bytes("* Stata\nuse a.dta\n".encode("utf-16-le"))
    assert _code_not_text(tmp_path / "bzh.R") is None
    assert _code_not_text(tmp_path / "utf16_nobom.do") is None
    assert code_read(tmp_path / "bzh.R") == ["BZhang <- 1", "x <- 2"]
    # still refused: binary data, and compressed data
    (tmp_path / "plain.R").write_bytes(
        b"X\n\x00\x00\x00\x03\x00\x04\x05\x00" + pickle.dumps(list(range(10)))
    )
    (tmp_path / "gz.R").write_bytes(gzip.compress(b"\x00\x01" * 50))
    assert "binary data" in (_code_not_text(tmp_path / "plain.R") or "")
    assert "compressed" in (_code_not_text(tmp_path / "gz.R") or "")
