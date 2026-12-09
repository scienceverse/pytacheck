"""Port of tests/testthat/test-repo-archive.R (the tests that need neither the sf nor the
'archive' package: pytacheck has no GDAL and stores a 7-Zip or RAR file whole)."""

from __future__ import annotations

import gzip
import io
import os
import shutil
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path

import pandas as pd
import pytest

from metacheck.archives import archive_pack as A
from metacheck.archives.archive_pack import (
    repo_archive_pack,
    repo_archive_unpack,
    repo_cache_archive,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "archive_repo"
R_MADE = ("data/iris.csv", "data/mtcars.rds", "data/cars.RData", "data/notes.txt.gz",
          "code/analysis.R", "README.md", "data/empty.csv")  # fmt: skip


def make_repo(d: Path) -> Path:
    """make_repo() of the testthat file: the R-made files (kept in the fixture), a picture and a
    sound."""
    for rel in R_MADE:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(FIXTURE / rel, d / rel)
    (d / "figure1.png").write_bytes(bytes([0x89, 0x50, 0x4E, 0x47, *range(1, 51)]))
    (d / "sound.wav").write_bytes(os.urandom(500))
    return d


def _zip(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _by_path(x: pd.DataFrame, col: str) -> dict[str, object]:
    return dict(zip(x["path"], x[col], strict=True))


def test_restores_every_stored_file_byte_for_byte(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    x = repo_archive_pack(repo, tmp_path / "archive", quiet=True)
    assert set(x["path"][~x["keep"]]) == {"figure1.png", "sound.wav"}
    assert set(x["reason"][~x["keep"]]) == {"image, sound or video"}
    form = _by_path(x, "form")
    assert form["data/mtcars.rds"] == "gzip"
    assert form["data/cars.RData"] == "gzip"
    assert form["data/notes.txt.gz"] == "gzip"
    assert form["data/iris.csv"] == "plain"
    dest = tmp_path / "dest"
    res = repo_archive_unpack(tmp_path / "archive", dest, quiet=True)
    assert res["restored"].all() and res["identical"].all()
    for rel in x["path"][x["keep"]]:
        assert (dest / rel).read_bytes() == (repo / rel).read_bytes()
    assert not (dest / "figure1.png").exists()


def test_files_are_spread_over_blocks(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    x = repo_archive_pack(repo, tmp_path / "archive", block_size=0.0001, quiet=True)
    assert x["block"].max() > 3
    assert repo_archive_unpack(tmp_path / "archive", tmp_path / "dest", quiet=True)[
        "identical"
    ].all()


def test_a_gzip_file_r_cannot_wrap_identically(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copy(FIXTURE / "odd.csv.gz", repo / "odd.csv.gz")
    content = b"some text " * 50
    assert A._gunzip_raw((repo / "odd.csv.gz").read_bytes()) == content
    x = repo_archive_pack(repo, tmp_path / "exact", rewrap="exact", quiet=True)
    assert x["form"].tolist() == ["plain"]
    assert repo_archive_unpack(tmp_path / "exact", tmp_path / "d1", quiet=True)["identical"].all()
    x2 = repo_archive_pack(repo, tmp_path / "content", quiet=True)
    assert x2["form"].tolist() == ["gzip-content"]
    res = repo_archive_unpack(tmp_path / "content", tmp_path / "d2", quiet=True)
    assert not res["identical"].iloc[0]
    assert res["content_identical"].iloc[0]
    assert gzip.decompress((tmp_path / "d2" / "odd.csv.gz").read_bytes()) == content


def test_an_archive_is_unpacked_and_its_files_stored(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    a, b = b"x\n1\n", b"y\n2\n"
    _zip(repo / "deposit.zip", {"a.csv": a, "b.csv": b, "plot.png": bytes(range(1, 61))})
    (repo / "deposit.zip.contents").mkdir()
    (repo / "deposit.zip.contents" / "a.csv").write_bytes(a)
    x = repo_archive_pack(repo, tmp_path / "archive", quiet=True)
    keep = _by_path(x, "keep")
    assert not keep["deposit.zip"]
    assert keep["deposit.zip.contents/a.csv"] and keep["deposit.zip.contents/b.csv"]
    assert not keep["deposit.zip.contents/plot.png"]
    assert (x["path"] == "deposit.zip.contents/a.csv").sum() == 1
    dest = tmp_path / "dest"
    assert repo_archive_unpack(tmp_path / "archive", dest, quiet=True)["identical"].all()
    got = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert got == ["deposit.zip.contents/a.csv", "deposit.zip.contents/b.csv"]


def test_nested_damaged_and_slashed_archives(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo)
    x = repo_archive_pack(repo, tmp_path / "archive", quiet=True, compression="xz")
    keep = _by_path(x, "keep")
    reason = _by_path(x, "reason")
    assert not keep["outer.zip"] and not keep["outer.zip.contents/inner.zip"]
    assert keep["outer.zip.contents/inner.zip.contents/inner.csv"]
    assert keep["broken.zip"] and str(reason["broken.zip"]).startswith("archive: stored whole, ")
    assert keep["slash.zip.contents/raw/data.csv"]
    assert keep["bundle.tar.contents/tables/t.csv"]
    # a 7-Zip file is stored whole (no 'archive' package)
    assert keep["box.7z"] and reason["box.7z"] == ""
    assert not A._archive_is_unpackable(str(repo / "outer.zip"), "sheet.xlsx")
    # files a program adds and installed software
    assert reason["__MACOSX/._data.csv"] == "not for a repository (operating system)"
    assert reason["Thumbs.db"] == "not for a repository (operating system)"
    assert (
        reason["node_modules/pkg/index.js"] == "installed software (a folder such as node_modules)"
    )
    # a .tif is stored only when it is a grid with coordinates
    assert keep["grid.tif"] and _by_path(x, "type")["grid.tif"] == "data"
    assert reason["photo.tif"] == "picture (.tif without coordinates)"
    # a MATLAB file with its variables decompressed, a file named NA
    assert _by_path(x, "form")["model.mat"] == "mat-content"
    back = A._archive_read_contents(str(tmp_path / "archive"))
    assert "NA" in back["path"].tolist()
    res = repo_archive_unpack(tmp_path / "archive", tmp_path / "dest", quiet=True)
    assert res["restored"].all()
    # odd.csv.gz is gzip bytes zlib does not write: the same content, compressed anew
    assert res.loc[res["path"] != "odd.csv.gz", "identical"].all()
    assert _by_path(res, "content_identical")["odd.csv.gz"]
    assert (tmp_path / "dest" / "NA").read_bytes() == (repo / "NA").read_bytes()


def test_the_strongest_xz_level_only_for_a_large_block() -> None:
    assert A._archive_xz_level(9, 1024) == 6
    assert A._archive_xz_level(9, 9 * 1024**2) == 9
    assert A._archive_xz_level(3, 1024) == 3


def test_a_matlab_file_is_restored_with_the_same_variables(tmp_path: Path) -> None:
    header = b"MATLAB 5.0 MAT-file".ljust(116, b" ") + bytes(8) + struct.pack("<H", 0x0100) + b"IM"
    inner = struct.pack("<II", 14, 64) + bytes(range(64))
    body = zlib.compress(inner, 9)  # not what zlib writes at level 6: restored with other bytes
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.mat").write_bytes(header + struct.pack("<II", 15, len(body)) + body)
    x = repo_archive_pack(repo, tmp_path / "archive", quiet=True)
    assert x["form"].tolist() == ["mat-content"]
    res = repo_archive_unpack(tmp_path / "archive", tmp_path / "dest", quiet=True)
    assert res["content_identical"].iloc[0]
    assert A._mat_recode((tmp_path / "dest" / "m.mat").read_bytes(), True) == A._mat_recode(
        (repo / "m.mat").read_bytes(), True
    )


def test_a_large_gzip_file_is_streamed(tmp_path: Path) -> None:
    content = b"0123456789" * 1000
    f = tmp_path / "big.gz"
    f.write_bytes(gzip.compress(content, compresslevel=1))
    got = A._archive_gz_stream(str(f), str(tmp_path))
    assert got is not None and got["size"] == len(content)
    assert Path(got["file"]).read_bytes() == content
    (tmp_path / "bad.gz").write_bytes(f.read_bytes()[:-4] + b"\0\0\0\0")
    assert A._archive_gz_stream(str(tmp_path / "bad.gz"), str(tmp_path)) is None


def _three(repo: Path) -> None:
    repo.mkdir()
    for f in ("a.csv", "b.csv", "c.csv"):
        (repo / f).write_text("".join(f"file {f} {i}\n" for i in range(1, 51)))


def test_a_failed_file_does_not_shift_the_others(tmp_path: Path) -> None:
    _three(tmp_path / "repo")
    x = repo_archive_pack(tmp_path / "repo", tmp_path / "archive", quiet=True)
    assert x["block"].nunique() == 1
    dest = tmp_path / "dest"
    (dest / "b.csv").mkdir(parents=True)
    res = repo_archive_unpack(tmp_path / "archive", dest, quiet=True)
    by = res.set_index("path")
    assert not by.loc["b.csv", "restored"] and not by.loc["b.csv", "identical"]
    assert by.loc["c.csv", "restored"] and by.loc["c.csv", "identical"]
    dest2 = tmp_path / "dest2"
    (dest2 / "b.csv").mkdir(parents=True)
    res2 = repo_archive_unpack(tmp_path / "archive", dest2, verify=False, quiet=True)
    assert res2["restored"].tolist() == [True, False, True]


def test_a_file_that_changes_while_packed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _three(tmp_path / "repo")

    def grow(path: str, rewrap: str, tmp_dir: str) -> None:
        if os.path.basename(path) == "b.csv":
            with open(path, "a") as fh:
                fh.write("more\n")

    monkeypatch.setattr(A, "_archive_unwrap", grow)
    with pytest.warns(UserWarning, match="changed while being packed"):
        x = repo_archive_pack(tmp_path / "repo", tmp_path / "archive", quiet=True)
    assert _by_path(x, "reason")["b.csv"] == "changed while it was packed"
    res = repo_archive_unpack(tmp_path / "archive", tmp_path / "dest", quiet=True)
    assert sorted(res["path"]) == ["a.csv", "c.csv"] and res["identical"].all()


def test_names_that_differ_only_in_case(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    tb = io.BytesIO()
    with tarfile.open(fileobj=tb, mode="w") as tf:
        for name, data in (("Axb.csv", b"x\n1\n"), ("axb.csv", b"y\n2\n3\n")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    (repo / "deposit.tar").write_bytes(tb.getvalue())
    x, tmp = A._archive_select(str(repo), str(tmp_path))
    (tmp_path / "Probe").touch()
    folds_case = (tmp_path / "probe").exists()
    if os.name == "nt":
        assert x["reason"].tolist() == ["archive: stored whole, two names differ only in case"]
    elif folds_case:
        # R folds names only on Windows (.archive_check_written()); on another disk that
        # does not tell case apart (macOS) the second name overwrote the first
        assert x["reason"].tolist() == ["archive: stored whole, not every file could be unpacked"]
    else:
        assert set(x["path"]) == {
            "deposit.tar",
            "deposit.tar.contents/Axb.csv",
            "deposit.tar.contents/axb.csv",
        }
        assert _by_path(x, "size")["deposit.tar.contents/axb.csv"] == 6
    for d in tmp:
        shutil.rmtree(d)


def test_a_path_with_backslashes_cannot_leave_the_folder(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.csv").write_text("x\n")
    arc = tmp_path / "archive"
    repo_archive_pack(repo, arc, quiet=True)
    f = arc / "contents.tsv"
    f.write_text(
        f.read_text(encoding="utf-8").replace('"a.csv"', '"..\\\\escaped.csv"'), encoding="utf-8"
    )
    assert "escaped" in A._archive_read_contents(str(arc))["path"].iloc[0]
    with pytest.raises(ValueError, match="outside the archive"):
        repo_archive_unpack(arc, tmp_path / "parent" / "restored", quiet=True)
    assert not (tmp_path / "parent" / "escaped.csv").exists()


def test_repo_cache_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "cache"
    make_repo(cache / "osf.io_abcde")
    make_repo(cache / "osf.io_fghij")
    (cache / "osf.io_klmno").mkdir()
    (cache / "osf.io_klmno" / "a.csv").write_text("x\n")
    out = tmp_path / "out"
    (out / "osf.io_abcde").mkdir(parents=True)
    (out / "osf.io_abcde" / "block_0001.zst").write_bytes(bytes(range(1, 11)))
    pack = A.repo_archive_pack

    def failing(repo_dir: str, archive_dir: str, **kw: object) -> pd.DataFrame:
        if os.path.basename(repo_dir) == "osf.io_fghij":
            raise RuntimeError("disk full")
        return pack(repo_dir, archive_dir, **kw)

    monkeypatch.setattr(A, "repo_archive_pack", failing)
    with pytest.warns(UserWarning, match="osf.io_fghij: disk full"):
        res = repo_cache_archive(out, cache_dir=cache, quiet=True)
    assert res["repo"].tolist() == ["osf.io_abcde", "osf.io_fghij", "osf.io_klmno"]
    assert res["stored"].tolist()[0] == 7 and pd.isna(res["stored"].iloc[1])
    assert res["error"].tolist()[1] == "disk full"
    assert (out / "osf.io_abcde" / "contents.tsv").exists()
    assert not (out / "osf.io_fghij").exists()
    again = repo_cache_archive(out, cache_dir=cache, repos=["osf.io_abcde"], quiet=True)
    assert again["stored"].tolist() == [7]


def test_no_room_to_unpack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _zip(repo / "deposit.zip", {"a.csv": b"x\n" * 100})
    monkeypatch.setattr(A, "_archive_free_space", lambda d: 10.0)
    x, _ = A._archive_select(str(repo), str(tmp_path))
    assert x["reason"].iloc[0].startswith("archive: stored whole, not enough room to unpack")
    monkeypatch.setattr(A, "_archive_free_space", lambda d: None)
    x2, tmp = A._archive_select(str(repo), str(tmp_path))
    assert "deposit.zip.contents/a.csv" in x2["path"].tolist()
    for d in tmp:
        shutil.rmtree(d)


def test_xz_and_zstd(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = make_repo(tmp_path / "repo")
    arc = tmp_path / "archive"
    repo_archive_pack(repo, arc, compression="xz", level=9)
    assert "block 1: " in capsys.readouterr().err
    assert sorted(os.listdir(arc)) == ["block_0001.xz", "contents.tsv"]
    assert repo_archive_unpack(arc, tmp_path / "d", quiet=True)["identical"].all()
    assert A._archive_block_file(str(arc), 1) == str(arc / "block_0001.xz")
    with pytest.raises(FileNotFoundError, match="missing"):
        A._archive_block_file(str(arc), 2)
    if A._zstandard() is None:
        arc2 = tmp_path / "archive2"
        repo_archive_pack(repo, arc2)
        assert "zstandard package is not installed" in capsys.readouterr().err
        assert sorted(os.listdir(arc2)) == ["block_0001.xz", "contents.tsv"]
        with pytest.raises(RuntimeError, match="zstandard package is needed"):
            repo_archive_pack(repo, tmp_path / "z", compression="zstd")


def test_a_folder_without_files(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    x = repo_archive_pack(tmp_path / "repo", tmp_path / "archive", quiet=True)
    assert len(x) == 0
    assert (tmp_path / "archive" / "contents.tsv").exists()
    res = repo_archive_unpack(tmp_path / "archive", tmp_path / "back", quiet=True)
    assert len(res) == 0
