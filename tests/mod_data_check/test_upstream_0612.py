"""Tests for upstream metacheck 0.5.2.39 -> 0.6.1.2 ``data_check`` changes.

Ports of upstream testthat tests in:
- ``tests/testthat/test-data-checks.R``:
  - R files whose table lies inside an S4/list object or that need a missing package (#826, #843)
  - Blocked LLM classifications in ``data_check`` even with ``llm=True`` (#893)
  - Reading time limit ``metacheck.max_read_time`` (#839)
- ``tests/testthat/test-similar-files.R``:
  - Sampling 3 of 12 similar CSV files (#864)
  - Sampling 3 of the zips ``repo_check`` left as ``similar_to`` (#864)
  - Sampling 3 of 12 similar ``.csv.gz`` files (#864)
  - Skipping ``similar_to`` zips whose sampled zip holds nothing ``data_check`` reads (#864)
  - Incremental per-archive unpacking budget (#699, #839)
- Plus coverage of ``data_check``'s new ``llm`` parameter, ``group_by_repo`` column,
  ``download_failed`` / ``download_oversize`` return fields, and the ``empty()`` report
  section for R object files.
"""

from __future__ import annotations

import gzip
import math
import re
import struct
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as mc
from metacheck.archives import download as dl_mod
from metacheck.archives import zenodo as zenodo_mod
from metacheck.archives import zip_peek as zp_mod
from metacheck.datacheck import _files_rdata as rd
from metacheck.datacheck import files as files_mod
from metacheck.module import module_run
from metacheck.utils import local_options

from .test_data_check import _write_csv, report_text, run_local


class _XdrWriter:
    """Minimal R version-3 XDR serializer for ``.rds`` test fixtures."""

    def __init__(self) -> None:
        self.buf = bytearray(b"X\n")
        for v in (3, 0x040500, 0x030500):
            self.int(v)
        self.int(5)
        self.buf += b"UTF-8"

    def int(self, v: int) -> None:
        self.buf += struct.pack(">i", v)

    def charsxp(self, s: str) -> None:
        raw = s.encode("utf-8")
        self.int(rd.CHARSXP | (64 << 12))
        self.int(len(raw))
        self.buf += raw

    def symsxp(self, name: str) -> None:
        self.int(rd.SYMSXP)
        self.charsxp(name)

    def attributes(self, attrs: dict[str, Callable[[], None]]) -> None:
        for tag, write_val in attrs.items():
            self.int(rd.LISTSXP | (1 << 10))
            self.symsxp(tag)
            write_val()
        self.int(rd.NILVALUE_SXP)

    def strsxp(
        self,
        values: list[str],
        attrs: dict[str, Callable[[], None]] | None = None,
    ) -> None:
        self.int(rd.STRSXP | ((1 << 9) if attrs else 0))
        self.int(len(values))
        for v in values:
            self.charsxp(v)
        if attrs:
            self.attributes(attrs)

    def intsxp(self, values: list[int]) -> None:
        self.int(rd.INTSXP)
        self.int(len(values))
        for v in values:
            self.int(v)

    def realsxp(self, values: list[float]) -> None:
        self.int(rd.REALSXP)
        self.int(len(values))
        for v in values:
            self.buf += struct.pack(">d", v)

    def cls(self, name: str, package: str | None = None) -> None:
        attrs = {"package": (lambda: self.strsxp([package]))} if package else None
        self.strsxp([name], attrs=attrs)

    def vecsxp(
        self,
        items: list[Callable[[], None]],
        attrs: dict[str, Callable[[], None]] | None = None,
        *,
        is_obj: bool = False,
    ) -> None:
        flags = rd.VECSXP | ((1 << 9) if attrs else 0) | ((1 << 8) if is_obj else 0)
        self.int(flags)
        self.int(len(items))
        for fn in items:
            fn()
        if attrs:
            self.attributes(attrs)

    def objsxp(self, attrs: dict[str, Callable[[], None]]) -> None:
        self.int(rd.OBJSXP | (1 << 9) | (1 << 8) | (0x10 << 12))
        self.attributes(attrs)

    def langsxp_call(self, fn_name: str) -> None:
        self.int(rd.LANGSXP)
        self.symsxp(fn_name)
        self.int(rd.NILVALUE_SXP)

    def data_frame(self, cols: dict[str, Callable[[], None]], nrow: int) -> None:
        self.vecsxp(
            list(cols.values()),
            attrs={
                "names": lambda: self.strsxp(list(cols.keys())),
                "row.names": lambda: self.intsxp([rd.NA_INTEGER, -nrow]),
                "class": lambda: self.strsxp(["data.frame"]),
            },
            is_obj=True,
        )

    def finish(self) -> bytes:
        return gzip.compress(bytes(self.buf))


def _write_r_object_fixtures(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)

    # thing.rds: S4 object of class Thing (package notapkgxyz) with no table
    w = _XdrWriter()
    w.objsxp(
        {
            "x": lambda: w.realsxp([1.0]),
            "class": lambda: w.cls("Thing", "notapkgxyz"),
        }
    )
    (data_dir / "thing.rds").write_bytes(w.finish())

    # holder.rds: S4 object of class Holder (package notapkgxyz) holding @samples data.frame
    w = _XdrWriter()
    w.objsxp(
        {
            "samples": lambda: w.data_frame(
                {
                    "id": lambda: w.intsxp([1, 2, 3, 4]),
                    "age": lambda: w.realsxp([20.0, 31.0, 45.0, 28.0]),
                },
                nrow=4,
            ),
            "class": lambda: w.cls("Holder", "notapkgxyz"),
        }
    )
    (data_dir / "holder.rds").write_bytes(w.finish())

    # model.rds: lm fitted model holding $model data.frame and $call LANGSXP
    w = _XdrWriter()
    w.vecsxp(
        [
            lambda: w.data_frame(
                {
                    "mpg": lambda: w.realsxp([21.0, 22.8, 21.4]),
                    "wt": lambda: w.realsxp([2.62, 2.875, 2.32]),
                },
                nrow=3,
            ),
            lambda: w.langsxp_call("lm"),
        ],
        attrs={
            "names": lambda: w.strsxp(["model", "call"]),
            "class": lambda: w.strsxp(["lm"]),
        },
        is_obj=True,
    )
    (data_dir / "model.rds").write_bytes(w.finish())


# -----------------------------------------------------------------------------
# #826 / #843: R files whose table lies inside an object or need a missing pkg
# -----------------------------------------------------------------------------


def test_data_check_reports_r_object_tables_and_missing_packages(tmp_path: Path) -> None:
    """Port of test-data-checks.R: thing.rds, holder.rds, model.rds, study.csv."""
    d = tmp_path / "repo"
    _write_r_object_fixtures(d / "data")
    _write_csv(
        pd.DataFrame({"id": [1, 2, 3, 4, 5], "x": [2, 4, 3, 5, 1]}),
        d / "data" / "study.csv",
    )

    with local_options({"metacheck.llm.use": False}):
        mo = module_run(mc.test_paper("x"), "data_check", local_path=d, local_only=True)

    # The table inside holder.rds was extracted
    assert "holder.rds" in set(mo.table["source_file"].tolist())
    holder_cols = set(mo.table.loc[mo.table["source_file"] == "holder.rds", "column_name"].tolist())
    assert holder_cols == {"id", "age"}

    findings = mo.get("findings")
    assert isinstance(findings, pd.DataFrame)
    f = findings[findings["column"].isna()]

    holder_f = f[f["source_file"] == "holder.rds"]
    assert holder_f["check"].tolist() == ["Table inside an R object"]
    assert "`@samples`" in str(holder_f["detail"].iloc[0])
    assert "notapkgxyz, which was not installed" in str(holder_f["detail"].iloc[0])

    thing_f = f[f["source_file"] == "thing.rds"]
    assert thing_f["check"].tolist() == ["File needs an R package"]

    # A saved model gets the workspace sharing recommendation, not a finding
    assert "model.rds" not in set(f["source_file"].tolist())

    st = str(mo.summary_text)
    assert "R workspace file" in st
    assert "model.rds" in st
    assert "1 R file could not be checked" in st
    assert "1 R file holds an R object, not a table" in st
    assert mo.traffic_light == "yellow"

    # not_read_reason for RO-Crate (metacheck:notRead)
    struct_df = mo.get("structure")
    assert isinstance(struct_df, pd.DataFrame)
    why = dict(
        zip(struct_df["file_name"].tolist(), struct_df["not_read_reason"].tolist(), strict=True)
    )
    assert str(why["thing.rds"]).startswith(
        "it holds an object of class Thing from the R package notapkgxyz, which was not installed"
    )
    assert why["model.rds"] == "it holds no table, only an object of class lm"
    assert pd.isna(why["holder.rds"])
    assert pd.isna(why["study.csv"])

    # Main return includes download_failed and download_oversize
    assert "download_failed" in mo.extras
    assert "download_oversize" in mo.extras


def test_data_check_empty_tables_still_reports_r_object_files(tmp_path: Path) -> None:
    """When only an unreadable R object file is present, empty() reports it with yellow light."""
    d = tmp_path / "only_r_obj"
    (d / "data").mkdir(parents=True)
    w = _XdrWriter()
    w.objsxp(
        {
            "x": lambda: w.realsxp([1.0]),
            "class": lambda: w.cls("Thing", "notapkgxyz"),
        }
    )
    (d / "data" / "thing.rds").write_bytes(w.finish())

    with local_options({"metacheck.llm.use": False}):
        mo = module_run(mc.test_paper("x"), "data_check", local_path=d, local_only=True)

    assert mo.traffic_light == "yellow"
    assert "1 R file could not be checked" in str(mo.summary_text)
    assert "#### R files that are not tables" in report_text(mo)


# -----------------------------------------------------------------------------
# #893: blocked LLM classifications + per-module llm parameter
# -----------------------------------------------------------------------------


def test_data_check_llm_classifications_blocked_even_with_llm_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port of test-data-checks.R (#893)."""
    assert files_mod._data_llm_classify() is False

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("llm() must not be called")

    monkeypatch.setattr(files_mod, "_llm", fail)
    monkeypatch.setattr(files_mod, "_llm_classify_batched", fail)

    d = tmp_path / "blocked"
    d.mkdir()
    _write_csv(pd.DataFrame({"q3": [512, 430, 655], "zz": ["a", "b", "c"]}), d / "data.csv")
    (d / "thing.zzz").write_text("x\n", encoding="utf-8")

    with local_options({"metacheck.llm.use": True}):
        mo = module_run(None, "data_check", local_path=d, llm=True, concepts="llm")

    assert "LLM" not in report_text(mo)
    assert pd.isna(mo.summary_table["llm_cols_unanswered"].iloc[0])
    assert pd.isna(mo.summary_table["llm_files_unanswered"].iloc[0])
    assert mo.llm is True


def test_data_check_sets_group_by_repo_column(tmp_path: Path) -> None:
    """Structure exposes ``group_by_repo`` matching ``data_group_llm()$by_repo``."""
    d = tmp_path / "repo"
    d.mkdir()
    _write_csv(pd.DataFrame({"id": [1, 2], "x": [3, 4]}), d / "a.csv")
    mo = run_local(d)
    st = mo.get("structure")
    assert isinstance(st, pd.DataFrame)
    assert "group_by_repo" in st.columns
    assert st["group_by_repo"].tolist() == [False]


# -----------------------------------------------------------------------------
# #839: reading time limit (metacheck.max_read_time)
# -----------------------------------------------------------------------------


def test_data_check_stops_reading_when_max_read_time_used_up(tmp_path: Path) -> None:
    """Port of test-data-checks.R (#839)."""
    d = tmp_path / "timed"
    d.mkdir()
    for i in range(1, 4):
        _write_csv(
            pd.DataFrame({"id": [1, 2, 3, 4, 5], "score": [5, 4, 3, 2, 1]}), d / f"data{i}.csv"
        )

    with local_options({"metacheck.llm.use": False}):
        all_read = module_run(mc.test_paper("x"), "data_check", local_path=d, local_only=True)
    assert len(set(all_read.table["source_file"].tolist())) == 3
    assert all_read.get("structure")["not_read_reason"].isna().all()
    assert "metacheck.max_read_time" not in report_text(all_read)

    # No time at all: the first file is read, the other two are not
    with local_options({"metacheck.llm.use": False, "metacheck.max_read_time": 0}):
        late = module_run(mc.test_paper("x"), "data_check", local_path=d, local_only=True)
    assert len(set(late.table["source_file"].tolist())) == 1
    reasons = late.get("structure")["not_read_reason"].dropna().astype(str).tolist()
    assert sum("metacheck.max_read_time" in r for r in reasons) == 2
    assert "2 data files were not read, because the 0 minutes for reading" in report_text(late)

    # Infinite limit: all 3 read
    with local_options({"metacheck.llm.use": False, "metacheck.max_read_time": math.inf}):
        unlimited = module_run(mc.test_paper("x"), "data_check", local_path=d, local_only=True)
    assert len(set(unlimited.table["source_file"].tolist())) == 3


# -----------------------------------------------------------------------------
# #864: similar files, zips, compressed files, and incremental archive budgets
# -----------------------------------------------------------------------------


def _zenodo_record(rec_id: str, file_names: list[str], size: int) -> pd.DataFrame:
    entries = [
        {
            "key": nm,
            "size": size,
            "links": {"self": f"https://zenodo.org/api/records/{rec_id}/files/{nm}/content"},
        }
        for nm in file_names
    ]
    return pd.DataFrame(
        {
            "zenodo_url": [f"https://doi.org/10.5281/zenodo.{rec_id}"],
            "zenodo_id": [rec_id],
            "title": ["Reaction times"],
            "resource_type": ["dataset"],
            "resource_subtype": [None],
            "doi": [f"10.5281/zenodo.{rec_id}"],
            "license": ["cc-by-4.0"],
            "files": [entries],
        }
    )


def _write_similar_csvs(
    folder: Path, cols_fn: Callable[[int], list[str]], n: int = 12
) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    for i in range(1, n + 1):
        p = folder / f"p{i:02d}.csv"
        df = pd.DataFrame({c: [1, 2, 3, 4, 5] for c in cols_fn(i)})
        df.to_csv(p, index=False)
        out.append(p)
    return out


def test_data_check_downloads_and_reads_3_of_12_similar_csvs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port of test-similar-files.R: 12 similar CSVs (agree vs disagree)."""
    loc_dir = tmp_path / "agree"
    _write_similar_csvs(loc_dir, lambda _i: ["id", "rt", "acc"])
    downloaded: list[str] = []

    monkeypatch.setattr(mc.utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        zenodo_mod,
        "zenodo_info",
        lambda *_a, **_k: _zenodo_record("8640002", [f"p{i:02d}.csv" for i in range(1, 13)], 2000),
    )

    def fake_download(files: pd.DataFrame, **_kw: Any) -> pd.DataFrame:
        out = files.copy()
        names = out["file_name"].tolist()
        downloaded.extend(names)
        out["file_location"] = pd.Series([str(loc_dir / nm) for nm in names], dtype="string")
        return out

    monkeypatch.setattr(dl_mod, "download_repo_files", fake_download)

    paper = mc.test_paper("The data are at https://doi.org/10.5281/zenodo.8640002")
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(paper, "data_check")

    assert set(downloaded) == {"p01.csv", "p06.csv", "p12.csv"}
    st = mo.get("structure")
    assert int(st["similar_to"].notna().sum()) == 9
    assert "9 data files were not read" in str(mo.summary_text)
    assert "could not be read because" not in str(mo.summary_text)
    assert set(mo.table["source_file"].tolist()) == {"p01.csv", "p06.csv", "p12.csv"}

    # Disagreeing sample: every file is downloaded, and read, as they are small
    downloaded.clear()
    loc_dir = tmp_path / "disagree"
    _write_similar_csvs(loc_dir, lambda i: ["id", "rt"] if i == 6 else ["id", "rt", "acc"])
    with local_options({"metacheck.llm.use": False}):
        mo2 = module_run(paper, "data_check")

    assert len(set(downloaded)) == 12
    st2 = mo2.get("structure")
    assert mo2.table["source_file"].nunique() == 12
    assert "not read in full" not in str(mo2.summary_text)
    assert "were not downloaded" not in str(mo2.summary_text)

    # of a larger group of files on disk, here 11 of the 12, 3 are read in full
    # (_data_similar_on_disk()), and so is the one that differs
    monkeypatch.setattr("metacheck.modules.data_check._FEW_FILES", 10)
    with local_options({"metacheck.llm.use": False}):
        mo2 = module_run(paper, "data_check")
    st2 = mo2.get("structure")
    assert int(st2["similar_to"].notna().sum()) == 8
    assert set(mo2.table["source_file"]) == {"p01.csv", "p06.csv", "p07.csv", "p12.csv"}
    assert "8 data files were not read in full. They belong to a group of" in str(mo2.summary_text)
    assert "Not every file was read in full: 8 files belong" in report_text(mo2)
    assert "were not downloaded" not in str(mo2.summary_text)


def test_data_check_downloads_3_of_17_similar_zips_from_repo_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port of test-similar-files.R: 20 .csv.zip files (repo_check opens 3, data_check 3 of 17)."""
    zp_mod._ZIP_PEEK_CACHE.clear()
    loc_dir = tmp_path / "agree_zips"
    loc_dir.mkdir()
    downloaded: list[str] = []

    def _cols_agree(_nm: str) -> list[str]:
        return ["id", "rt", "acc"]

    cols_fn: Callable[[str], list[str]] = _cols_agree

    monkeypatch.setattr(mc.utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        zenodo_mod,
        "zenodo_info",
        lambda *_a, **_k: _zenodo_record(
            "8640003", [f"p{i:02d}.csv.zip" for i in range(1, 21)], 2_000_000
        ),
    )

    def fake_zip_peek(url: str, **_kw: Any) -> pd.DataFrame:
        zip_nm = Path(url).parent.name
        inner = re.sub(r"\.zip$", "", zip_nm)
        return pd.DataFrame({"name": pd.Series([inner], dtype="string"), "size": [1000.0]})

    def fake_download(files: pd.DataFrame, **_kw: Any) -> pd.DataFrame:
        out = files.copy()
        locs: list[str] = []
        for nm in out["file_name"].tolist():
            downloaded.append(nm)
            p = loc_dir / nm
            df = pd.DataFrame({c: [1, 2, 3, 4, 5] for c in cols_fn(nm)})
            if nm.endswith(".zip"):
                inner = nm.removesuffix(".zip")
                with zipfile.ZipFile(p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr(inner, df.to_csv(index=False))
            else:
                df.to_csv(p, index=False)
            locs.append(str(p))
        out["file_location"] = pd.Series(locs, dtype="string")
        return out

    monkeypatch.setattr(zp_mod, "zip_peek", fake_zip_peek)
    monkeypatch.setattr(dl_mod, "download_repo_files", fake_download)

    paper = mc.test_paper("The data are at https://doi.org/10.5281/zenodo.8640003")
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(paper, "data_check")

    zips = {nm for nm in downloaded if nm.endswith(".zip")}
    assert len(zips) == 3
    assert "14 ZIP files were not downloaded" in str(mo.summary_text)
    assert len(set(mo.table["source_file"].tolist())) == 6
    assert "could not be read because" not in str(mo.summary_text)
    assert "Not every file was opened: 14 files belong" in report_text(mo)

    # Disagreeing zip: all 17 remaining zips are downloaded
    zp_mod._ZIP_PEEK_CACHE.clear()
    downloaded.clear()
    loc_dir = tmp_path / "disagree_zips"
    loc_dir.mkdir()

    def _cols_disagree_zips(nm: str) -> list[str]:
        return ["id", "rt"] if re.search(r"p(20|19|18|17|16)", nm) else ["id", "rt", "acc"]

    cols_fn = _cols_disagree_zips
    with local_options({"metacheck.llm.use": False}):
        mo2 = module_run(paper, "data_check")

    assert len({nm for nm in downloaded if nm.endswith(".zip")}) == 17
    assert "not downloaded" not in str(mo2.summary_text)
    assert "Not every file was" not in report_text(mo2)
    assert mo2.table["source_file"].nunique() == 20


def test_data_check_downloads_3_of_12_similar_gz_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port of test-similar-files.R: 12 .csv.gz files (agree vs disagree)."""
    loc_dir = tmp_path / "agree_gz"
    loc_dir.mkdir()
    downloaded: list[str] = []

    def _cols_agree(_nm: str) -> list[str]:
        return ["id", "rt", "acc"]

    cols_fn: Callable[[str], list[str]] = _cols_agree

    monkeypatch.setattr(mc.utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        zenodo_mod,
        "zenodo_info",
        lambda *_a, **_k: _zenodo_record(
            "8640004", [f"p{i:02d}.csv.gz" for i in range(1, 13)], 2000
        ),
    )

    def fake_download(files: pd.DataFrame, **_kw: Any) -> pd.DataFrame:
        out = files.copy()
        locs: list[str] = []
        for nm in out["file_name"].tolist():
            downloaded.append(nm)
            cols = cols_fn(nm)
            df = pd.DataFrame({c: [1, 2, 3, 4, 5] for c in cols})
            # Unique values per file so each gets its own MD5 archive dest folder
            df[cols[0]] = [f"{nm} {v}" for v in df[cols[0]]]
            p = loc_dir / nm
            p.write_bytes(gzip.compress(df.to_csv(index=False).encode("utf-8")))
            locs.append(str(p))
        out["file_location"] = pd.Series(locs, dtype="string")
        return out

    monkeypatch.setattr(dl_mod, "download_repo_files", fake_download)

    paper = mc.test_paper("The data are at https://doi.org/10.5281/zenodo.8640004")
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(paper, "data_check")

    assert set(downloaded) == {"p01.csv.gz", "p06.csv.gz", "p12.csv.gz"}
    assert "9 compressed files (.gz, .bz2 or .xz) were not downloaded" in str(mo.summary_text)
    assert "Not every file was opened: 9 files belong" in report_text(mo)
    assert len(set(mo.table["source_file"].tolist())) == 3
    assert "could not be read because" not in str(mo.summary_text)

    # Disagreeing sample: all 12 downloaded and read
    downloaded.clear()
    loc_dir = tmp_path / "disagree_gz"
    loc_dir.mkdir()

    def _cols_disagree_gz(nm: str) -> list[str]:
        return ["id", "rt"] if "p12" in nm else ["id", "rt", "acc"]

    cols_fn = _cols_disagree_gz
    with local_options({"metacheck.llm.use": False}):
        mo2 = module_run(paper, "data_check")

    assert len(set(downloaded)) == 12
    assert mo2.table["source_file"].nunique() == 12


def test_data_check_reads_every_one_of_a_few_small_files(tmp_path: Path) -> None:
    """The fifth of twelve waves has e-mail addresses and an age of 430."""
    for i in range(1, 13):
        d = pd.DataFrame({"id": range(1, 31), "age": [20 + k for k in range(30)], "mood": 3})
        d["mood"] += d["id"] % 4
        d["note"] = "none"
        if i == 5:
            d.loc[3, "age"] = 430
            d["note"] = [f"person{k}@example.org" for k in range(30)]
        d.to_csv(tmp_path / f"wave_{i:02d}.csv", index=False)
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(mc.test_paper("x"), "data_check", local_path=str(tmp_path), local_only=True)
    assert mo.table["source_file"].nunique() == 12
    assert mo.traffic_light != "green"
    assert "wave_05.csv" in report_text(mo)


def test_data_check_skips_similar_zips_holding_no_wanted_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port of test-similar-files.R: 12 .edf.zip files -> 0 zips downloaded, keep data_type='data'."""
    zp_mod._ZIP_PEEK_CACHE.clear()
    downloaded: list[str] = []

    monkeypatch.setattr(mc.utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        zenodo_mod,
        "zenodo_info",
        lambda *_a, **_k: _zenodo_record(
            "8640001", [f"p{i:02d}.edf.zip" for i in range(1, 13)], 20_000_000
        ),
    )

    def fake_zip_peek(url: str, **_kw: Any) -> pd.DataFrame:
        zip_nm = Path(url).parent.name
        inner = re.sub(r"\.zip$", "", zip_nm)
        return pd.DataFrame({"name": pd.Series([inner], dtype="string"), "size": [1e8]})

    def fake_download(files: pd.DataFrame, **_kw: Any) -> pd.DataFrame:
        out = files.copy()
        downloaded.extend(out["file_name"].tolist())
        out["file_location"] = pd.Series([None] * len(out), dtype="string")
        return out

    monkeypatch.setattr(zp_mod, "zip_peek", fake_zip_peek)
    monkeypatch.setattr(dl_mod, "download_repo_files", fake_download)

    paper = mc.test_paper("The data are at https://doi.org/10.5281/zenodo.8640001")
    with local_options({"metacheck.llm.use": False}):
        mo = module_run(paper, "data_check")

    assert not any(nm.endswith(".zip") for nm in downloaded)
    st = mo.get("structure")
    z = st["similar_to"].notna() & st["file_name"].str.endswith(".zip")
    assert int(z.sum()) == 9
    assert (st.loc[z, "data_type"] == "data").all()
    assert "unknown" not in str(mo.summary_text)


def test_archive_unpacking_counts_incrementally_against_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port of test-similar-files.R (#699, #839): 2 .csv.gz files under tight budget."""
    unpacked_bytes = 0
    packed_bytes = 0

    monkeypatch.setattr(mc.utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        zenodo_mod,
        "zenodo_info",
        lambda *_a, **_k: _zenodo_record("8640004", ["p01.csv.gz", "p02.csv.gz"], 2000),
    )

    def fake_download(files: pd.DataFrame, **_kw: Any) -> pd.DataFrame:
        nonlocal unpacked_bytes, packed_bytes
        out = files.copy()
        repo_dir = Path(dl_mod._repo_cache_subdir(out["repo_url"].iloc[0], cache=False))
        repo_dir.mkdir(parents=True, exist_ok=True)
        locs: list[str] = []
        csv_bytes = (
            pd.DataFrame({"id": list(range(1, 2001)), "rt": [1000 + i for i in range(1, 2001)]})
            .to_csv(index=False)
            .encode("utf-8")
        )
        unpacked_bytes = len(csv_bytes)
        gz_bytes = gzip.compress(csv_bytes)
        packed_bytes = len(gz_bytes)
        for nm in out["file_name"].tolist():
            p = repo_dir / nm
            p.write_bytes(gz_bytes)
            locs.append(str(p))
        out["file_location"] = pd.Series(locs, dtype="string")
        return out

    monkeypatch.setattr(dl_mod, "download_repo_files", fake_download)

    paper = mc.test_paper("The data are at https://doi.org/10.5281/zenodo.8640004")
    # Room for both
    with local_options(
        {
            "metacheck.llm.use": False,
            "metacheck.repo_cache.dir": str(tmp_path / "cache1"),
            "metacheck.repo_cache.session_dir": str(tmp_path / "sess1"),
        }
    ):
        mo = module_run(paper, "data_check", max_download_size=1)
    assert len(set(mo.table["source_file"].tolist())) == 2
    assert "unpacked the smallest files" not in str(mo.summary_text)

    # Room for the two packed files + one unpacked file, not both
    tight_mb = (2 * packed_bytes + 1.5 * unpacked_bytes) / (1024 * 1024)
    with local_options(
        {
            "metacheck.llm.use": False,
            "metacheck.repo_cache.dir": str(tmp_path / "cache2"),
            "metacheck.repo_cache.session_dir": str(tmp_path / "sess2"),
        }
    ):
        mo2 = module_run(paper, "data_check", max_download_size=tight_mb)
    assert len(set(mo2.table["source_file"].tolist())) == 1
    assert re.search(
        r"unpacked the smallest files from p0[12]\.csv\.gz up to the cap, 1 file omitted",
        str(mo2.summary_text),
    )
