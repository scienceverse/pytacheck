"""Upstream sync tests for metacheck 0.5.2.39 -> 0.6.1.2 (datacheck_files).

Ports the new unit tests from upstream's ``test-file_category.R``,
``test-data-read.R`` and ``test-data-checks.R`` covering:

* media files in code folders (``data_classify_files``);
* study roster parsing (``data_study_roster``, ``_data_study_roster_text``,
  ``_data_study_mentions``);
* repository-only study groups (``by_repo``, ``_data_group_label``);
* blocked LLM classifications (``_data_llm_classify``, #893);
* tables inside non-data-frame R objects in ``.rds`` and ``.RData`` (#826,
  ``_r_object_tables``, ``_r_object_table``, ``_r_object_info``,
  ``_rds_object_table``, ``RObject.is_s4``, ``NAMESPACESXP`` capture,
  compact ``row.names`` decoding, ``_STANDARD_R_PACKAGES``).
"""

from __future__ import annotations

import gzip
import math
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import metacheck as pc
from metacheck.datacheck import _files_rdata as rd
from metacheck.datacheck import files as F
from metacheck.datacheck._read_file import _file_facts_get
from metacheck.utils import local_options

# -----------------------------------------------------------------------------
# Minimal R XDR serialization writer (version 3) for R object fixtures (#826)
# -----------------------------------------------------------------------------


class _XdrWriter:
    """Writes valid R version-3 XDR streams for ``.rds`` and ``.RData`` files."""

    def __init__(self, workspace: bool = False) -> None:
        self.b = bytearray(b"RDX3\nX\n" if workspace else b"X\n")
        for v in (3, 0x040500, 0x030500):
            self.int(v)
        self.int(5)
        self.b += b"UTF-8"

    def int(self, v: int) -> None:
        self.b += struct.pack(">i", v)

    def charsxp(self, s: str) -> None:
        raw = s.encode("utf-8")
        self.int(rd.CHARSXP | (rd.UTF8_MASK << 12))
        self.int(len(raw))
        self.b += raw

    def symsxp(self, name: str) -> None:
        self.int(rd.SYMSXP)
        self.charsxp(name)

    def strsxp(
        self,
        values: list[str],
        attrs: dict[str, Callable[[], None]] | None = None,
        s4: bool = False,
    ) -> None:
        flags = rd.STRSXP | ((1 << 9) if attrs else 0) | ((0x10 << 12) if s4 else 0)
        self.int(flags)
        self.int(len(values))
        for v in values:
            self.charsxp(v)
        if attrs:
            self.attributes(attrs)

    def intsxp(
        self,
        values: list[int],
        attrs: dict[str, Callable[[], None]] | None = None,
        s4: bool = False,
    ) -> None:
        flags = rd.INTSXP | ((1 << 9) if attrs else 0) | ((0x10 << 12) if s4 else 0)
        self.int(flags)
        self.int(len(values))
        for v in values:
            self.int(v)
        if attrs:
            self.attributes(attrs)

    def realsxp(
        self,
        values: list[float],
        attrs: dict[str, Callable[[], None]] | None = None,
        s4: bool = False,
    ) -> None:
        flags = rd.REALSXP | ((1 << 9) if attrs else 0) | ((0x10 << 12) if s4 else 0)
        self.int(flags)
        self.int(len(values))
        for v in values:
            self.b += struct.pack(">d", v)
        if attrs:
            self.attributes(attrs)

    def lglsxp(
        self,
        values: list[bool],
        attrs: dict[str, Callable[[], None]] | None = None,
        s4: bool = False,
    ) -> None:
        flags = rd.LGLSXP | ((1 << 9) if attrs else 0) | ((0x10 << 12) if s4 else 0)
        self.int(flags)
        self.int(len(values))
        for v in values:
            self.int(1 if v else 0)
        if attrs:
            self.attributes(attrs)

    def vecsxp(
        self,
        items: list[Callable[[], None]],
        attrs: dict[str, Callable[[], None]] | None = None,
        s4: bool = False,
    ) -> None:
        flags = rd.VECSXP | ((1 << 9) if attrs else 0) | ((0x10 << 12) if s4 else 0)
        self.int(flags)
        self.int(len(items))
        for item in items:
            item()
        if attrs:
            self.attributes(attrs)

    def objsxp(self, attrs: dict[str, Callable[[], None]]) -> None:
        self.int(rd.OBJSXP | (1 << 9) | (0x10 << 12))
        self.attributes(attrs)

    def langsxp_call(self, fn_name: str) -> None:
        self.int(rd.LANGSXP)
        self.symsxp(fn_name)
        self.int(rd.NILVALUE_SXP)

    def namespacesxp(self, spec: list[str]) -> None:
        self.int(rd.NAMESPACESXP)
        self.int(0)  # no names
        self.int(len(spec))
        for s in spec:
            self.charsxp(s)

    def cls(self, name: str, package: str | None = None) -> None:
        if package is None:
            self.strsxp([name])
        else:
            self.strsxp([name], {"package": lambda: self.strsxp([package])})

    def data_frame(
        self,
        cols: dict[str, Callable[[], None]],
        nrow: int,
        *,
        extra_attrs: dict[str, Callable[[], None]] | None = None,
        cls_writer: Callable[[], None] | None = None,
        s4: bool = False,
    ) -> None:
        attrs: dict[str, Callable[[], None]] = {
            "names": lambda: self.strsxp(list(cols.keys())),
            "row.names": lambda: self.intsxp([rd.NA_INTEGER, -nrow]),
            "class": cls_writer or (lambda: self.strsxp(["data.frame"])),
        }
        if extra_attrs:
            attrs.update(extra_attrs)
        self.vecsxp(list(cols.values()), attrs=attrs, s4=s4)

    def attributes(self, attrs: dict[str, Callable[[], None]]) -> None:
        for tag, write in attrs.items():
            self.int(rd.LISTSXP | (1 << 10))
            self.symsxp(tag)
            write()
        self.int(rd.NILVALUE_SXP)

    def workspace(self, bindings: dict[str, Callable[[], None]]) -> bytes:
        self.attributes(bindings)
        return gzip.compress(bytes(self.b))

    def finish(self) -> bytes:
        return gzip.compress(bytes(self.b))


def _write_phylo_objs(tmp_path: Path) -> dict[str, Path]:
    """Build the 5 .rds fixtures mirroring upstream ``write_r_objects()``."""
    out: dict[str, Path] = {}

    # thing.rds: S4 object with no table, from missing package "notapkgxyz"
    w = _XdrWriter()
    w.objsxp({"x": lambda: w.realsxp([1.0]), "class": lambda: w.cls("Thing", "notapkgxyz")})
    out["thing"] = tmp_path / "thing.rds"
    out["thing"].write_bytes(w.finish())

    # phylo.rds: S4 object with @otu_table (S4 matrix) and @sam_data (S4 data.frame)
    w = _XdrWriter()

    def write_samples(writer: _XdrWriter = w) -> None:
        writer.data_frame(
            {
                "id": lambda: writer.strsxp(["s1", "s2", "s3"]),
                "age": lambda: writer.realsxp([31.0, 45.0, 28.0]),
            },
            nrow=3,
            extra_attrs={"note": lambda: writer.strsxp(["x"])},
            cls_writer=lambda: writer.cls("SampleData", "notapkgxyz"),
            s4=True,
        )

    def write_counts(writer: _XdrWriter = w) -> None:
        writer.intsxp(
            list(range(1, 13)),
            attrs={
                "dim": lambda: writer.intsxp([3, 4]),
                "dimnames": lambda: writer.vecsxp(
                    [
                        lambda: writer.strsxp(["s1", "s2", "s3"]),
                        lambda: writer.strsxp(["otu1", "otu2", "otu3", "otu4"]),
                    ]
                ),
                "taxa_are_rows": lambda: writer.lglsxp([False]),
                "class": lambda: writer.cls("OtuTable", "notapkgxyz"),
            },
            s4=True,
        )

    w.objsxp(
        {
            "otu_table": write_counts,
            "sam_data": write_samples,
            "class": lambda: w.cls("Phylo", "notapkgxyz"),
        }
    )
    out["phylo"] = tmp_path / "phylo.rds"
    out["phylo"].write_bytes(w.finish())

    # list.rds: plain list holding $trials (data.frame) and $note
    w = _XdrWriter()
    w.vecsxp(
        [
            lambda: w.data_frame(
                {
                    "rt": lambda: w.realsxp([300.0, 410.0]),
                    "ok": lambda: w.lglsxp([True, False]),
                },
                nrow=2,
            ),
            lambda: w.strsxp(["x"]),
        ],
        attrs={"names": lambda: w.strsxp(["trials", "note"])},
    )
    out["list"] = tmp_path / "list.rds"
    out["list"].write_bytes(w.finish())

    # matrix.rds: plain numeric 2x2 matrix with colnames c("a", "b")
    w = _XdrWriter()
    w.realsxp(
        [1.5, 2.0, 3.0, 4.0],
        attrs={
            "dim": lambda: w.intsxp([2, 2]),
            "dimnames": lambda: w.vecsxp(
                [lambda: w.int(rd.NILVALUE_SXP), lambda: w.strsxp(["a", "b"])]
            ),
        },
    )
    out["matrix"] = tmp_path / "matrix.rds"
    out["matrix"].write_bytes(w.finish())

    # model.rds: lm fitted model holding $model (data.frame) and $call (LANGSXP)
    w = _XdrWriter()
    w.vecsxp(
        [
            lambda: w.data_frame({"mpg": lambda: w.realsxp([21.0, 22.0])}, nrow=2),
            lambda: w.langsxp_call("lm"),
        ],
        attrs={
            "names": lambda: w.strsxp(["model", "call"]),
            "class": lambda: w.strsxp(["lm"]),
        },
    )
    out["model"] = tmp_path / "model.rds"
    out["model"].write_bytes(w.finish())

    return out


# -----------------------------------------------------------------------------
# Media files in code folders (R/data-files-classify.R)
# -----------------------------------------------------------------------------


def test_data_classify_files_media_not_code_in_code_folder() -> None:
    paths = [
        "ecind.famous.b code.zip/images/ah1.jpg",
        "scripts/beep.wav",
        "code/demo.mp4",
        "code/head.obj",
        "code/fonts/arial.otf",
        "code/analysis.R",
        "data/faces/ah1.jpg",
        "code/notes.txt",
    ]
    names = [p.rsplit("/", 1)[-1] for p in paths]
    assert F.data_classify_files(names, paths) == [
        "materials",
        "materials",
        "materials",
        "materials",
        "materials",
        "code",
        "data",
        "code",
    ]
    exceptions = [
        "code/case.scad",
        "code/print.gcode",
        "code/model.mod",
        "code/talk.srt",
        "code/route.gpx",
    ]
    exc_names = [p.rsplit("/", 1)[-1] for p in exceptions]
    assert F.data_classify_files(exc_names, exceptions) == ["code"] * 5


# -----------------------------------------------------------------------------
# Study roster overhaul (R/data-study-grouping.R)
# -----------------------------------------------------------------------------


def test_data_study_roster_reads_papers_own_numbered_studies_only() -> None:
    def f(*texts: str) -> list[str]:
        return F._data_study_roster_text(list(texts))

    # singular, sub-studies and pilots; a plural with a list or a range
    assert f("We report Study 1, Study 2a and a pilot (Pilot 1).") == ["ex1", "pilot1", "ex2a"]
    assert f("Studies 1, 2 and 3 used the same items.") == ["ex1", "ex2", "ex3"]
    assert f("Experiments 1a and 1b; Experiment 2") == ["ex1a", "ex1b", "ex2"]
    assert f("Experiments 1-3 validated the task.", "Experiment 4 did so again.") == [
        "ex1",
        "ex2",
        "ex3",
        "ex4",
    ]
    assert f("Studies 1 \u2013 4") == ["ex1", "ex2", "ex3", "ex4"]
    assert f("(Study 1) and (Study 2)") == ["ex1", "ex2"]
    assert f("pilot studies 1 and 2", "Pilot Study 1A was a test.") == [
        "pilot1",
        "pilot1a",
        "pilot2",
    ]
    # after a singular only the one number is a study
    assert f("In Study 1, 2 participants were excluded.") == ["ex1"]
    # numbers that are no study: text found in PsyArXiv preprints
    assert f("sellers outside the study 25% displacement") == []
    assert f("In a previous study 37 , we showed that") == []
    assert f("In that pilot 0.5 s performed better") == []
    assert f("Semantic decision experiment2.4.1. Overview") == []
    assert f("what I was required to do in this study 4.88 0.35") == []
    assert f("Risk of bias in studies 18 Present assessments") == []
    assert f("Included studies 1) intervened on grief, 2) implemented") == []
    assert f("an online study 10 weeks earlier") == []
    # a study of a cited paper
    assert f("data from study 3 in McMurtrie et al. (2024). Study 1 was ours.") == ["ex1"]
    assert f("Experiment 2 of Kosch et al. (2022) and our Experiment 1") == ["ex1"]
    assert f("(i.e., Nadarevic et al., 2021 Study 3), the two-step") == []
    assert f("from Wessler et al. (2024, Experiment 2; data") == []
    assert f("in Burnett et al.'s (1998) experiments 1 and 2") == []
    assert f("In their Experiment 2, one hundred participants") == []
    assert f("Study 1 in the lab; Study 2 in Germany") == ["ex1", "ex2"]
    # numbers continue from 1: a number standing alone is not the paper's
    assert f("Study 2 only") == []
    assert f("Experiment 1 and Experiment 2.", "see experiment 40") == ["ex1", "ex2"]
    # beyond a gap, a study named with a capital at least twice still counts
    assert f("Study 1.", "Study 3 measures.", "Study 3 tests.", "Study 4 once.") == ["ex1", "ex3"]
    assert f("Study 1.", "In study 4 the authors.", "In study 4, they.") == ["ex1"]
    # studies and experiments are one series, whatever word is asked for
    assert F._data_study_roster_text("Study 1 and Experiment 2", "experiment") == ["ex2"]
    assert F._data_study_roster_text("Study 1 and Experiment 2", "study") == ["ex1"]
    assert F._data_study_roster_text([None, ""]) == []

    # through a paper object
    paper = pc.test_paper(["Studies 1 and 2 are ours; a previous study 37 is not."])
    assert F.data_study_roster(paper) == ["ex1", "ex2"]
    paper_none = pc.test_paper(["This work has no numbered sections."])
    assert F.data_study_roster(paper_none) == []


# -----------------------------------------------------------------------------
# Repository-only groups (by_repo, _data_group_label)
# -----------------------------------------------------------------------------


def test_data_group_llm_marks_repo_only_groups() -> None:
    def one_label_per_group(grp: pd.DataFrame) -> None:
        lab = F._data_group_label(grp["group"], grp["by_repo"])
        by_g: dict[str, set[str]] = {}
        for g, lb in zip(grp["group"], lab, strict=True):
            by_g.setdefault(str(g), set()).add(str(lb))
        assert all(len(v) == 1 for v in by_g.values())

    files = pd.DataFrame(
        {
            "repo_url": ["https://osf.io/aaaaa"] * 2 + ["https://osf.io/bbbbb"] * 2,
            "file_name": ["meta.R", "SOM.docx", "plan.docx", "ah1.jpg"],
            "file_path": ["meta.R", "SOM.docx", "plan.docx", "images/ah1.jpg"],
            "data_type": ["code", "documentation", "documentation", "materials"],
        }
    )
    paper = pc.test_paper(["In Study 1, we ran a meta-analysis."])
    grp = F.data_group_llm(files, paper=paper)
    assert grp is not None
    assert grp["group"].tolist() == ["ex1", "ex1", "ex2", "ex2"]
    assert grp["by_repo"].tolist() == [True, True, True, True]
    assert F._data_group_label(grp["group"], grp["by_repo"]) == [
        "repo 1",
        "repo 1",
        "repo 2",
        "repo 2",
    ]
    assert F._data_group_label("ex1", True) == "repo 1"
    assert F._data_group_label("ex1", False) == "ex1"
    one_label_per_group(grp)
    assert grp.attrs["roster_check"]["extra"] == []
    assert grp.attrs["roster_check"]["missing"] == []

    # paper naming no study
    paper0 = pc.test_paper(["We ran a meta-analysis."])
    assert F.data_study_roster(paper0) == []
    grp0 = F.data_group_llm(files, paper=paper0)
    assert grp0 is not None
    assert F._data_group_label(grp0["group"], grp0["by_repo"]) == [
        "repo 1",
        "repo 1",
        "repo 2",
        "repo 2",
    ]
    assert grp0.attrs["roster_check"]["extra"] == []

    # a path naming a study makes its whole group that study
    files2 = files.copy()
    files2.loc[2, "file_path"] = "Study 2/plan.docx"
    grp2 = F.data_group_llm(files2, paper=paper)
    assert grp2 is not None
    assert grp2["group"].tolist() == ["ex1", "ex1", "ex2", "ex2"]
    assert F._data_group_label(grp2["group"], grp2["by_repo"]) == [
        "repo 1",
        "repo 1",
        "ex2",
        "ex2",
    ]
    one_label_per_group(grp2)

    # repo group is excluded from roster comparison
    files4 = files.copy()
    files4.loc[0, "file_path"] = "Study 1/meta.R"
    grp4 = F.data_group_llm(files4, paper=paper)
    assert grp4 is not None
    assert F._data_group_label(grp4["group"], grp4["by_repo"]) == [
        "ex1",
        "ex1",
        "repo 2",
        "repo 2",
    ]
    assert grp4.attrs["roster_check"]["extra"] == []
    assert grp4.attrs["roster_check"]["missing"] == []

    # Study 3 in a path is extra; Study 1 is not called missing while a repo group remains
    files5 = files.copy()
    files5.loc[2, "file_path"] = "Study 3/plan.docx"
    grp5 = F.data_group_llm(files5, paper=paper)
    assert grp5 is not None
    assert F._data_group_label(grp5["group"], grp5["by_repo"]) == [
        "repo 1",
        "repo 1",
        "ex3",
        "repo 2",
    ]
    assert grp5.attrs["roster_check"]["extra"] == ["ex3"]
    assert grp5.attrs["roster_check"]["missing"] == []

    # a file without a repo that falls into a group does not change its label
    files3 = pd.concat(
        [
            files,
            pd.DataFrame(
                {
                    "repo_url": [None],
                    "file_name": ["notes.docx"],
                    "file_path": ["notes.docx"],
                    "data_type": ["documentation"],
                }
            ),
        ],
        ignore_index=True,
    )
    grp3 = F.data_group_llm(files3, paper=paper)
    assert grp3 is not None
    assert grp3["group"].iloc[4] == "ex1"
    assert F._data_group_label(grp3["group"], grp3["by_repo"]) == [
        "repo 1",
        "repo 1",
        "repo 2",
        "repo 2",
        "repo 1",
    ]
    one_label_per_group(grp3)

    # two studies in the paper: repo groups stay repo 1 / repo 2
    paper2 = pc.test_paper(["Study 1 is a meta-analysis and Study 2 an experiment."])
    grp_two = F.data_group_llm(files, paper=paper2)
    assert grp_two is not None
    assert F._data_group_label(grp_two["group"], grp_two["by_repo"]) == [
        "repo 1",
        "repo 1",
        "repo 2",
        "repo 2",
    ]
    assert grp_two.attrs["roster_check"]["extra"] == []
    assert grp_two.attrs["roster_check"]["missing"] == []


def test_data_llm_classify_blocks_group_llm_even_when_llm_use_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("llm() must not be called")

    monkeypatch.setattr(F, "_llm", boom)
    monkeypatch.setattr(F, "_llm_classify_batched", boom)
    with local_options({"metacheck.llm.use": True}):
        assert F._data_llm_classify() is False
        files = pd.DataFrame(
            {
                "file_name": ["data.csv", "analysis.R", "stimulus1.png", "notes.txt"],
                "file_path": ["data.csv", "analysis.R", "materials/stimulus1.png", "notes.txt"],
                "data_type": ["data", "code", "materials", "documentation"],
            }
        )
        grp = F.data_group_llm(files)
        assert grp is not None
        assert grp.attrs["unresolved"] == []
        assert grp["group"].notna().all()


# -----------------------------------------------------------------------------
# R objects that are not data frames (#826)
# -----------------------------------------------------------------------------


def test_standard_r_packages_and_row_names_len() -> None:
    assert len(rd._STANDARD_R_PACKAGES) == 31  # 14 base + 15 recommended + .GlobalEnv + ""
    assert {"base", "stats", "methods", "MASS", "Matrix", "survival", ".GlobalEnv", ""} <= (
        rd._STANDARD_R_PACKAGES
    )
    assert "phyloseq" not in rd._STANDARD_R_PACKAGES

    compact = rd.RObject(rd.INTSXP, np.array([rd.NA_INTEGER, -42], dtype=np.int32))
    assert rd._row_names_len(compact) == 42
    explicit = rd.RObject(rd.STRSXP, ["a", "b", "c"])
    assert rd._row_names_len(explicit) == 3
    zero = rd.RObject(rd.INTSXP, np.array([rd.NA_INTEGER, 0], dtype=np.int32))
    assert rd._row_names_len(zero) == 0


@pytest.mark.parametrize("reader", ["python", "c"])
def test_data_read_head_reads_table_inside_s4_r_object(
    reader: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if reader == "c" and rd._rdata_c is None:
        pytest.skip("the C reader is not built")
    monkeypatch.setenv("METACHECK_RDS_READER", reader)
    files = _write_phylo_objs(tmp_path)

    df = F.data_read_head(files["phylo"], n_rows=math.inf)
    assert df is not None
    assert list(df.columns) == ["id", "age"]
    assert df["age"].tolist() == [31.0, 45.0, 28.0]
    info = _file_facts_get(files["phylo"], "r_object")
    assert info is not None
    assert info["class"] == "Phylo"
    assert info["package"] == "notapkgxyz"
    assert info["missing"] == ["notapkgxyz"]
    assert info["where"] == "@sam_data"
    assert info["n_tables"] == 2
    assert info["inside"] is True

    df2 = F.data_read_head(files["phylo"], n_rows=2)
    assert df2 is not None and len(df2) == 2

    # S4 object with no table -> None, metadata kept
    assert F.data_read_head(files["thing"], n_rows=math.inf) is None
    info_t = _file_facts_get(files["thing"], "r_object")
    assert info_t is not None
    assert info_t["where"] is None
    assert info_t["missing"] == ["notapkgxyz"]
    assert info_t["n_tables"] == 0


@pytest.mark.parametrize("reader", ["python", "c"])
def test_data_read_head_reads_list_matrix_skips_model_and_plain_df(
    reader: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if reader == "c" and rd._rdata_c is None:
        pytest.skip("the C reader is not built")
    monkeypatch.setenv("METACHECK_RDS_READER", reader)
    files = _write_phylo_objs(tmp_path)

    # plain list holding a data frame
    df_list = F.data_read_head(files["list"], n_rows=math.inf)
    assert df_list is not None
    assert list(df_list.columns) == ["rt", "ok"]
    info_l = _file_facts_get(files["list"], "r_object")
    assert info_l is not None
    assert info_l["where"] == "trials"
    assert info_l["class"] is None
    assert info_l["missing"] == []

    # plain matrix
    df_mat = F.data_read_head(files["matrix"], n_rows=math.inf)
    assert df_mat is not None
    assert list(df_mat.columns) == ["a", "b"]
    assert df_mat["a"].tolist() == [1.5, 2.0]
    assert df_mat["b"].tolist() == [3.0, 4.0]
    info_m = _file_facts_get(files["matrix"], "r_object")
    assert info_m is not None and info_m["kind"] == "matrix"

    # fitted model: table inside is not taken for shared data
    assert F.data_read_head(files["model"], n_rows=math.inf) is None
    info_mod = _file_facts_get(files["model"], "r_object")
    assert info_mod is not None
    assert info_mod["class"] == "lm"
    assert info_mod["where"] is None

    # plain data.frame saved directly -> no r_object metadata recorded
    w = _XdrWriter()
    w.data_frame({"x": lambda: w.intsxp([1, 2])}, nrow=2)
    plain = tmp_path / "plain.rds"
    plain.write_bytes(w.finish())
    df_plain = F.data_read_head(plain, n_rows=math.inf)
    assert df_plain is not None and df_plain["x"].tolist() == [1, 2]
    assert _file_facts_get(plain, "r_object") is None


@pytest.mark.parametrize("reader", ["python", "c"])
def test_namespacesxp_captured_as_missing_package_for_rds(
    reader: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if reader == "c" and rd._rdata_c is None:
        pytest.skip("the C reader is not built")
    monkeypatch.setenv("METACHECK_RDS_READER", reader)

    # An S3 object referencing both a standard namespace ("stats") and a non-standard
    # package namespace ("glmmTMB") inside a list element.
    w = _XdrWriter()
    w.vecsxp(
        [
            lambda: w.namespacesxp(["stats", "4.5.3"]),
            lambda: w.namespacesxp(["glmmTMB", "1.1.9"]),
        ],
        attrs={"names": lambda: w.strsxp(["s", "g"]), "class": lambda: w.strsxp(["custom_obj"])},
    )
    path = tmp_path / "ns_obj.rds"
    path.write_bytes(w.finish())

    ns: list[str] = []
    rd.read_rds(path, namespaces=ns)
    assert ns == ["stats", "glmmTMB"]

    assert F.data_read_head(path, n_rows=math.inf) is None
    info = _file_facts_get(path, "r_object")
    assert info is not None
    assert info["class"] == "custom_obj"
    assert info["missing"] == ["glmmTMB"]


def test_r_object_tables_ranking_limits_models_and_bad_column() -> None:
    df10 = rd.RObject(
        rd.VECSXP,
        [rd.RObject(rd.INTSXP, np.arange(1, 11, dtype=np.int32))],
        {
            "names": rd.RObject(rd.STRSXP, ["p"]),
            "row.names": rd.RObject(rd.INTSXP, np.array([rd.NA_INTEGER, -10], dtype=np.int32)),
            "class": rd.RObject(rd.STRSXP, ["data.frame"]),
        },
    )
    mat100 = rd.RObject(
        rd.INTSXP,
        np.arange(1, 101, dtype=np.int32),
        {"dim": rd.RObject(rd.INTSXP, np.array([10, 10], dtype=np.int32))},
    )
    df2 = rd.RObject(
        rd.VECSXP,
        [rd.RObject(rd.INTSXP, np.array([1, 2], dtype=np.int32))],
        {
            "names": rd.RObject(rd.STRSXP, ["q"]),
            "row.names": rd.RObject(rd.INTSXP, np.array([rd.NA_INTEGER, -2], dtype=np.int32)),
            "class": rd.RObject(rd.STRSXP, ["data.frame"]),
        },
    )
    x = {"a": [df10, mat100], "b": df2}
    found = F._r_object_tables(x)
    assert [t["where"] for t in found["tables"]] == ["$a[[1]]", "$b", "$a[[2]]"]

    found_ws = F._r_object_tables(x, top=1)
    assert found_ws["tables"][0]["where"] == "$b"
    assert len(F._r_object_tables(x, max_depth=1)["tables"]) == 1
    assert len(F._r_object_tables(x, max_nodes=2)["tables"]) == 0

    # environments, functions, calls skipped; models recorded not searched
    lm_obj = rd.RObject(
        rd.VECSXP,
        [df10],
        {"names": rd.RObject(rd.STRSXP, ["model"]), "class": rd.RObject(rd.STRSXP, ["lm"])},
    )
    y = {
        "e": rd.RObject(rd.ENVSXP),
        "f": rd.RObject(rd.CLOSXP),
        "q": rd.RObject(rd.LANGSXP),
        "m": lm_obj,
    }
    found_y = F._r_object_tables(y)
    assert found_y["tables"] == []
    assert found_y["models"] == [{"where": "$m", "depth": 1}]

    # column with wrong length is dropped
    bad = rd.RObject(
        rd.VECSXP,
        [
            rd.RObject(rd.INTSXP, np.array([1, 2, 3], dtype=np.int32)),
            rd.RObject(rd.INTSXP, np.array([1, 2], dtype=np.int32)),
        ],
        {
            "names": rd.RObject(rd.STRSXP, ["a", "b"]),
            "row.names": rd.RObject(rd.INTSXP, np.array([rd.NA_INTEGER, -3], dtype=np.int32)),
            "class": rd.RObject(rd.STRSXP, ["data.frame"]),
        },
    )
    tbl = F._r_object_table(F._r_object_tables([bad])["tables"][0])
    assert tbl is not None
    assert list(tbl.columns) == ["a"]


@pytest.mark.parametrize("reader", ["python", "c"])
def test_data_read_head_reads_table_inside_rdata_workspace_object(
    reader: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if reader == "c" and rd._rdata_c is None:
        pytest.skip("the C reader is not built")
    monkeypatch.setenv("METACHECK_RDS_READER", reader)

    # ws.RData: results (list with 2x2 df) and phylo (S4 with 3x2 SampleData + 3x4 OtuTable)
    w = _XdrWriter(workspace=True)
    ws_bytes = w.workspace(
        {
            "results": lambda: w.vecsxp(
                [
                    lambda: w.data_frame(
                        {
                            "rt": lambda: w.realsxp([300.0, 410.0]),
                            "ok": lambda: w.lglsxp([True, False]),
                        },
                        nrow=2,
                    ),
                    lambda: w.strsxp(["x"]),
                ],
                attrs={"names": lambda: w.strsxp(["trials", "note"])},
            ),
            "phylo": lambda: w.objsxp(
                {
                    "sam_data": lambda: w.data_frame(
                        {
                            "id": lambda: w.strsxp(["s1", "s2", "s3"]),
                            "age": lambda: w.realsxp([31.0, 45.0, 28.0]),
                        },
                        nrow=3,
                        cls_writer=lambda: w.cls("SampleData", "notapkgxyz"),
                        s4=True,
                    ),
                    "class": lambda: w.cls("Phylo", "notapkgxyz"),
                }
            ),
        }
    )
    ws = tmp_path / "ws.RData"
    ws.write_bytes(ws_bytes)

    df = F.data_read_head(ws, n_rows=math.inf)
    assert df is not None
    assert list(df.columns) == ["id", "age"]
    info = _file_facts_get(ws, "r_object")
    assert info is not None
    assert info["where"] == "phylo@sam_data"
    assert info["workspace"] is True
    assert info["inside"] is True
    assert info["missing"] == ["notapkgxyz"]

    # ws2.RData: top-level data frame beats a larger nested table
    w2 = _XdrWriter(workspace=True)
    ws2_bytes = w2.workspace(
        {
            "small": lambda: w2.data_frame({"id": lambda: w2.intsxp([1, 2, 3])}, nrow=3),
            "big": lambda: w2.vecsxp(
                [
                    lambda: w2.data_frame(
                        {
                            "x": lambda: w2.intsxp(list(range(1, 101))),
                            "y": lambda: w2.intsxp(list(range(1, 101))),
                        },
                        nrow=100,
                    )
                ],
                attrs={"names": lambda: w2.strsxp(["d"])},
            ),
        }
    )
    ws2 = tmp_path / "ws2.RData"
    ws2.write_bytes(ws2_bytes)
    df2 = F.data_read_head(ws2, n_rows=math.inf)
    assert df2 is not None
    assert list(df2.columns) == ["id"]
    info2 = _file_facts_get(ws2, "r_object")
    assert info2 is not None
    assert info2["inside"] is False
