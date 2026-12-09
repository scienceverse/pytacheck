"""More of tests/testthat/test-repo-archive.R (metacheck 0.5.2): which files an archive stores,
which archive members it unpacks (#756, #771), the .tif map-grid test and the files code needs."""

from __future__ import annotations

import hashlib
import shutil
import struct
import zipfile
from pathlib import Path

import pandas as pd

from metacheck.archives import archive_pack as A
from metacheck.archives.archive_pack import repo_archive_pack, repo_archive_unpack

IRIS = b'"Sepal.Length","Species"\n5.1,"setosa"\n4.9,"setosa"\n'


def _zip(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _col(x: pd.DataFrame, col: str) -> dict[str, object]:
    return dict(zip(x["path"], x[col], strict=True))


def _cleanup(tmp: list[str]) -> None:
    for d in tmp:
        shutil.rmtree(d, ignore_errors=True)


def test_what_a_program_adds_and_installed_software_are_not_stored(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _zip(
        repo / "deposit.zip",
        {
            "a.csv": IRIS,
            "__MACOSX/._a.csv": b"x\n",
            "task/node_modules/jspsych/index.js": b"x <- 1\n",
            "task/experiment.js": b"x <- 1\n",
        },
    )
    (repo / ".DS_Store").write_bytes(b"x\n")
    x, tmp = A._archive_select(str(repo), str(tmp_path))
    keep, why = _col(x, "keep"), _col(x, "reason")
    assert keep["deposit.zip.contents/a.csv"]
    assert keep["deposit.zip.contents/task/experiment.js"]
    assert not keep["deposit.zip.contents/__MACOSX/._a.csv"]
    assert str(why["deposit.zip.contents/__MACOSX/._a.csv"]).startswith("not for a repository")
    assert not keep[".DS_Store"]
    assert not keep["deposit.zip.contents/task/node_modules/jspsych/index.js"]
    assert "installed software" in str(
        why["deposit.zip.contents/task/node_modules/jspsych/index.js"]
    )
    _cleanup(tmp)

    # only a file that can be an archive by its name is opened
    assert A._archive_maybe_archive(
        [
            "a.zip",
            "b.tar.gz",
            "c.7z",
            "d.RAR",
            "README",
            "e.csv",
            "f.xlsx",
            ".archive_members/123.csv",
        ]
    ) == [True, True, True, True, True, False, False, True]
    assert A._archive_not_stored(
        [
            "__MACOSX/a.csv",
            "x/.DS_Store",
            "renv/library/R/a.R",
            "lib/site-packages/b.py",
            "data/a.csv",
        ]
    ) == [True, True, True, True, False]


def _tif(path: Path, tag: int) -> None:
    # a little-endian TIFF with one directory entry
    path.write_bytes(b"II" + bytes([42, 0, 8, 0, 0, 0, 1, 0]) + struct.pack("<H", tag) + bytes(14))


def test_a_tif_is_stored_only_when_it_is_a_grid_with_coordinates(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _tif(repo / "elevation.tif", 34735)  # GeoKey directory
    _tif(repo / "photo.tif", 256)  # image width only
    assert A._tif_is_map_grid(str(repo / "elevation.tif"))
    assert not A._tif_is_map_grid(str(repo / "photo.tif"))
    x, tmp = A._archive_select(str(repo), str(tmp_path))
    keep = _col(x, "keep")
    assert keep["elevation.tif"]
    assert not keep["photo.tif"]
    _cleanup(tmp)


def test_an_archive_keeps_what_code_needs_and_leaves_out_only_media(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "model_output" / "fits").mkdir(parents=True)
    (repo / "lib").mkdir()
    (repo / "analysis.R").write_text("x <- 1\n")
    (repo / "phyluce.conf").write_text("[paths]\n")
    (repo / "c3p0.properties").write_text("user=a\n")
    (repo / ".env").write_text("KEY=1\n")
    (repo / "rules.mk").write_text("all:\n")
    (repo / "model_output" / "fits" / ".gitkeep").write_bytes(b"")
    binary = bytes([0, 1, 2, 3, 0, 9])
    libs = ["lib/_fast.pyd", "lib/fast.so", "lib/fast.dll", "lib/tool.jar", "lib/f.mexw64"]
    media = ["plot.png", "tone.wav", "clip.mp4", "face.ttf", "part.stl"]
    for f in libs + media:
        (repo / f).write_bytes(binary)

    arc = tmp_path / "archive"
    x = repo_archive_pack(repo, arc, compression="xz", quiet=True)
    left_out = x.loc[~x["keep"].astype(bool), "path"].tolist()
    assert sorted(left_out) == sorted(media)
    assert all(str(r) for r in x.loc[~x["keep"].astype(bool), "reason"])
    kept = [
        "phyluce.conf",
        "c3p0.properties",
        ".env",
        "rules.mk",
        "model_output/fits/.gitkeep",
        *libs,
    ]
    assert x.loc[x["path"].isin(kept), "keep"].astype(bool).all()
    assert x["path"].isin(kept).sum() == len(kept)

    # restored: the folder the scripts write to exists again, the module is the same bytes
    out = tmp_path / "out"
    repo_archive_unpack(arc, out, quiet=True)
    assert (out / "model_output" / "fits").is_dir()
    md5 = lambda p: hashlib.md5(p.read_bytes()).hexdigest()  # noqa: E731
    assert md5(out / "lib" / "_fast.pyd") == md5(repo / "lib" / "_fast.pyd")
    assert not (out / "plot.png").exists()


def test_only_the_members_of_a_zip_that_may_be_stored_are_unpacked(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    png = bytes([0x89, 0x50, 0x4E, 0x47, *range(1, 41)])
    pkg = b"{}\n"
    _zip(
        repo / "deposit.zip",
        {"a.csv": IRIS, "figure.png": png, "task/node_modules/pkg/package.json": pkg},
    )
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    x, tmp = A._archive_select(str(repo), str(tmp_dir))
    # every member is listed with its size, from the zip's table of contents
    assert sorted(x["path"]) == sorted(
        [
            "deposit.zip",
            "deposit.zip.contents/a.csv",
            "deposit.zip.contents/figure.png",
            "deposit.zip.contents/task/node_modules/pkg/package.json",
        ]
    )
    size = _col(x, "size")
    assert size["deposit.zip.contents/figure.png"] == 44
    assert size["deposit.zip.contents/task/node_modules/pkg/package.json"] == len(pkg)
    assert _col(x, "keep")["deposit.zip.contents/a.csv"]
    why = _col(x, "reason")
    assert "image, sound or video" in str(why["deposit.zip.contents/figure.png"])
    assert "installed software" in str(
        why["deposit.zip.contents/task/node_modules/pkg/package.json"]
    )
    # only the data file was written to disk
    written = sorted(
        str(p.relative_to(d)) for d in map(Path, tmp) for p in d.rglob("*") if p.is_file()
    )
    assert written == ["a.csv"]
    assert pd.isna(_col(x, "source")["deposit.zip.contents/figure.png"])
    _cleanup(tmp)

    assert A._archive_member_wanted(
        ["a.csv", "b.png", "__MACOSX/._a.csv", "node_modules/x/y.js", "inner.zip", "map.tif",
         "README", "fonts/x.ttf"]
    ) == [True, False, False, False, True, True, True, False]  # fmt: skip
