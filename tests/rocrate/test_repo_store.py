"""tests/testthat/test-repo-store.R (metacheck 0.6.1.13): the downloaded files to keep."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import metacheck
from metacheck.archives.store import repo_files_to_store
from tests.rocrate.parity_tasks import rt_downloads

NOT_READ = "image, sound, video or document the code does not read"


def _why(folder: Path) -> dict[str, str | None]:
    """Why each file is left out, None for a file to store."""
    x = repo_files_to_store(folder)
    assert list(x.columns) == ["path", "size", "store", "reason"]
    assert (x["reason"].isna() == x["store"]).all()
    return {
        p: None if s else str(r) for p, s, r in zip(x["path"], x["store"], x["reason"], strict=True)
    }


def test_keeps_what_the_checks_and_the_code_use(tmp_path: Path) -> None:
    why = _why(rt_downloads("every_kind", tmp_path))
    assert {p for p, reason in why.items() if reason is None} == {
        "osf.io_abcde/analysis.R",
        "osf.io_abcde/data.csv",
        "osf.io_abcde/codebook.pdf",
        "osf.io_abcde/stimuli/face1.jpg",
        "osf.io_abcde/stimuli/face2.jpg",
        "osf.io_abcde/data.zip",
        "osf.io_abcde/.archive_members/osf.io_download_x_.contents/member.csv",
        "github.com_a_b/images/design.png",
    }
    assert why["osf.io_abcde/figures/fig1.png"] == NOT_READ
    assert why["osf.io_abcde/paper.pdf"] == NOT_READ
    assert why["github.com_a_b/images/banner.png"] == NOT_READ
    assert (
        why["osf.io_abcde/data.zip.contents/inner.csv"] == "unpacked from an archive that is stored"
    )
    assert (
        why["osf.io_abcde/.archive_members/osf.io_download_x_"]
        == "a copy of an archive whose unpacked files are stored"
    )
    assert (
        why["github.com_a_b/node_modules/pkg/index.js"]
        == "installed software (a folder such as node_modules)"
    )
    assert why["github.com_a_b/__MACOSX/._data.csv"] == "not for a repository (operating system)"


def test_keeps_an_unpacked_folder_without_its_archive(tmp_path: Path) -> None:
    assert _why(rt_downloads("unpacked_alone", tmp_path)) == {"r/data.zip.contents/inner.csv": None}


def test_keeps_the_copy_of_an_archive_nothing_was_unpacked_from(tmp_path: Path) -> None:
    """The folder for its files is made before the archive is fetched, so an archive that could
    not be unpacked leaves an empty one."""
    why = _why(rt_downloads("copy_not_unpacked", tmp_path))
    assert why["osf.io_abcde/.archive_members/damaged.zip"] is None
    assert why["osf.io_abcde/.archive_members/good.zip"] is not None


def test_a_file_that_cannot_be_read_is_kept(tmp_path: Path) -> None:
    (tmp_path / "analysis.R").write_bytes(b"\x00\x01x")
    (tmp_path / "gone.py").symlink_to(tmp_path / "nowhere")
    (tmp_path / "photo.png").touch()
    assert _why(tmp_path) == {"analysis.R": None, "gone.py": None, "photo.png": NOT_READ}


def test_an_empty_folder_and_a_value_that_is_no_folder(tmp_path: Path) -> None:
    x = repo_files_to_store(os.fspath(tmp_path))
    assert len(x) == 0
    assert list(x.columns) == ["path", "size", "store", "reason"]
    for value in (tmp_path / "not_there", None, 1, [os.fspath(tmp_path)]):
        with pytest.raises(ValueError, match="must be a folder"):
            repo_files_to_store(value)  # type: ignore[arg-type]
    assert metacheck.repo_files_to_store is repo_files_to_store
