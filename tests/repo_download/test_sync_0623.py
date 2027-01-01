"""Download order, time per paper, git and Zenodo drafts (port of test-repo-download.R, 0.6.2.30)."""

from __future__ import annotations

import base64
import io
import math
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.archives import api_keys, archive_pack, tar_peek, zenodo, zip_peek
from metacheck.archives import download as dlm
from metacheck.archives import git_download as gd
from metacheck.archives.download import _auth_for_url, download_repo_files
from metacheck.module import run_session
from metacheck.utils import local_options

LFS = "version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 5\n"


@pytest.fixture(autouse=True)
def _isolated_caches(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    base = tmp_path_factory.mktemp("repo-cache")
    with local_options(
        {
            "metacheck.repo_cache.notified": True,
            "metacheck.repo_cache.dir": str(base / "persist"),
            "metacheck.repo_cache.session_dir": str(base / "session"),
        }
    ):
        yield


@pytest.fixture
def messages(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    out: list[str] = []
    monkeypatch.setattr(dlm, "_message", lambda *parts: out.append("".join(map(str, parts))))
    return out


def make_files(tmp_path: Path, sizes: tuple[int, ...], repo: str = "r") -> pd.DataFrame:
    """A table as repo_check() gives it, of files on this computer with the *sizes* given."""
    paths = [tmp_path / f"src{i}.csv" for i in range(len(sizes))]
    for path, size in zip(paths, sizes, strict=True):
        path.write_text("x" * (size - 1) + "\n", newline="\n")
    return pd.DataFrame(
        {
            "repo_url": f"https://example.org/{repo}-{tmp_path.name}",
            "file_name": [p.name for p in paths],
            "file_path": [f"data/{p.name}" for p in paths],
            "file_url": [f"file:///{p}" for p in paths],
            "file_size": [float(s) for s in sizes],
            "file_location": pd.Series([None] * len(paths), dtype="string"),
        }
    )


def quiet(files: pd.DataFrame, **kw: Any) -> pd.DataFrame:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        got = download_repo_files(files, **kw)
    assert got is not None
    return got


def missing(dl: pd.DataFrame) -> list[bool]:
    return [bool(v) for v in dl["file_location"].isna()]


# -- time per paper --------------------------------------------------------------


def test_all_repositories_of_one_paper_share_a_time_limit_twice_that_of_one_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(url: str, dest: str, *_: Any, **__: Any) -> None:
        time.sleep(0.25)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"1")

    monkeypatch.setattr(dlm, "_download_one", slow)
    # one file in each of four repositories: every repository has time left
    files = make_files(tmp_path, (100, 100, 100, 100))

    def get(name: str, papers: list[str] | None) -> list[pd.DataFrame]:
        """The files of one run, in which each check fetches one repository."""
        rows = files.assign(repo_url=[f"https://example.org/{name}{i}" for i in range(4)])
        if papers is not None:
            rows["paper_id"] = papers
        with run_session():
            return [quiet(rows.iloc[[i]].reset_index(drop=True)) for i in range(4)]

    with local_options({"metacheck.max_download_time": 0.2 / 60}):
        got = get("r", ["p1"] * 4)
        assert [missing(dl)[0] for dl in got] == [False, False, True, True]
        for dl in got[2:]:
            assert "all repositories of one paper" in dl.attrs["limit_refused"].iloc[0]
            assert "all repositories of one paper" in dl.attrs["gated"]["message"].iloc[0]
            assert len(dl.attrs["failed"]) == 0
        # two papers have the time each; without a paper only the limit per repository holds
        assert not any(missing(dl)[0] for dl in get("s", ["p1", "p1", "p2", "p2"]))
        assert not any(missing(dl)[0] for dl in get("t", None))

        # repositories fetched at the same time take a paper's time once
        rows = files.assign(repo_url=[f"https://example.org/u{i}" for i in range(4)], paper_id="p1")
        assert not any(missing(quiet(rows)))


# -- the order within the size limit ----------------------------------------------


def test_code_and_documentation_come_first_then_tables_then_the_rest() -> None:
    names = ["a.R", "b.csv", "c.sav", "README.md", "codebook.pdf", "notes.txt", "run.iqdat"]
    names += ["out.spv", "report.html", "data.zip", "photo.png", "paper.pdf", "talk.mp4", "lib.R"]
    listing = pd.DataFrame(
        {"repo_url": "r", "file_name": names, "file_path": [*names[:-1], "renv/library/lib.R"]}
    )
    groups = dlm._budget_group(listing, 500)
    assert list(groups) == [1, 2, 2, 1, 1, 3, 3, 2, 3, 3, 0, 0, 0, 0]
    script = pd.DataFrame({"repo_url": "r", "file_name": ["task.js"], "file_path": ["task.js"]})
    assert list(dlm._budget_group(script, 500)) == [2]
    assert list(dlm._budget_group(listing.iloc[:0], 500)) == []


def test_files_of_installed_software_do_not_count_for_the_size_limit() -> None:
    listing = pd.DataFrame(
        {
            "repo_url": "https://github.com/a/b",
            "file_name": ["a.R", "index.js", "package.json", "README.md", "mod.py", "b.csv"],
            "file_path": [
                "a.R",
                "exp/node_modules/x/index.js",
                "exp/node_modules/x/package.json",
                "node_modules/README.md",
                "env/site-packages/mod.py",
                "node_modules_data/b.csv",
            ],
        }
    )
    expected = [True, False, False, False, False, True]
    assert list(dlm._budget_counted(listing)) == expected
    # also when the authors' code will be run, which needs nearly every file
    with local_options({"metacheck.download_for_run": True}):
        assert list(dlm._budget_counted(listing)) == expected
        assert list(dlm._run_download_want(listing)) == expected


def test_code_is_chosen_before_tables_and_tables_before_the_rest_whatever_their_size(
    tmp_path: Path,
) -> None:
    # the smallest files are texts, the largest is a script
    files = make_files(tmp_path, (100, 200, 3000, 4000, 9000))
    files["file_name"] = ["t1.txt", "t2.txt", "small.csv", "large.csv", "analysis.R"]
    files["file_path"] = files["file_name"]
    names = files["file_name"].tolist()

    def chosen(kb: float) -> list[str]:
        st = dlm._repo_budget(files["repo_url"][0], files, max_download_size=kb / 1024)
        keys = dlm._budget_row_key(files)
        return [n for n, key in zip(names, keys, strict=True) if key in st.pick]

    # what is left after the script holds the smallest text, not a table
    assert chosen(9) == ["t1.txt", "analysis.R"]
    # the smaller table first; the texts fill what is left
    assert chosen(12.5) == ["t1.txt", "t2.txt", "small.csv", "analysis.R"]
    assert chosen(100) == names
    # a script larger than the whole limit leaves the room to the others
    assert chosen(8) == names[:4]

    # room is kept for the script although every other file is asked for first
    dl = quiet(files.iloc[:4], max_download_size=9 / 1024, repo_listing=files)
    assert missing(dl) == [False, True, True, True]
    dl = quiet(files, max_download_size=9 / 1024, repo_listing=files)
    assert not missing(dl)[4]


# -- Zenodo drafts -----------------------------------------------------------------


def test_a_drafts_file_opens_with_the_drafts_token_and_with_that_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(zenodo._DRAFT_TOKENS, "7", "eyJ.a.b")
    monkeypatch.setenv("ZENODO_PAT", "ztok")
    monkeypatch.setattr("metacheck.archives.zenodo_upload.zenodo_pat", lambda **_: "ztok")

    def ask(url: str) -> dict[str, Any]:
        return _auth_for_url({"method": "GET", "url": url, "headers": {}})

    draft = "https://zenodo.org/api/records/7/draft/files/a.csv/content"
    req = ask(draft)
    assert req["url"] == f"{draft}?token=eyJ.a.b"
    assert "Authorization" not in req["headers"]
    assert ask(req["url"]) == req
    # a published record's file still gets the user's token
    req = ask("https://zenodo.org/api/records/8/files/a.csv/content")
    assert req["headers"]["Authorization"] == "Bearer ztok"


# -- git ---------------------------------------------------------------------------


@pytest.fixture
def git_repo(tmp_path: Path) -> Callable[[dict[str, str]], str]:
    """Makes a repository on disk from which git can fetch single files; its address."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")

    def make(files: dict[str, str]) -> str:
        folder = tmp_path / "origin"
        folder.mkdir()

        def git(*args: str) -> None:
            who = ["-c", "user.name=t", "-c", "user.email=t@example.org"]
            subprocess.run(
                ["git", "-c", "core.autocrlf=false", *who, *args],
                cwd=folder,
                check=True,
                capture_output=True,
            )

        git("init", "-q", "-b", "main")
        for name, content in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(content.encode())
        # stored as they are, whatever their .gitattributes says
        (folder / ".git" / "info").mkdir(exist_ok=True)
        (folder / ".git" / "info" / "attributes").write_text("* -text -ident !eol !filter\n")
        git("add", "-A")
        git("commit", "-q", "-m", "files")
        git("config", "uploadpack.allowFilter", "true")
        git("config", "uploadpack.allowAnySHA1InWant", "true")
        return folder.as_uri()

    return make


def test_git_brings_the_wanted_files_as_they_are_in_the_repository(
    tmp_path: Path, git_repo: Callable[[dict[str, str]], str], messages: list[str]
) -> None:
    # line endings and Git LFS are not to be changed by the repository's settings
    content = {
        ".gitattributes": "*.csv text eol=crlf\n*.bin filter=lfs\n*.txt ident\n",
        "data/a.csv": "x,y\n1,2\n",
        "data/b c.csv": "x\r\n3\r\n",
        "café/d.txt": "$Id$",
        "e.bin": LFS,
        "empty.csv": "",
        "copy.csv": "x,y\n1,2\n",
        "other.csv": "not wanted",
    }
    url = git_repo(content)
    want = [*list(content)[1:7], "gone.csv", "other.csv"]
    sizes = [float(len(content.get(name, "abc").encode())) for name in want]
    sizes[7] = 3.0  # the listed size is another: not the file that was listed
    out = tmp_path / "out"
    files = [
        gd.GitFile(name, str(out / str(i) / "f"), size)
        for i, (name, size) in enumerate(zip(want, sizes, strict=True))
    ]

    def folders() -> set[str]:
        return {n for n in os.listdir(tempfile.gettempdir()) if n.startswith("repo-git-")}

    before = folders()
    assert gd.download_with_git(files, url, protocol="file") == [True] * 6 + [False] * 2
    assert messages == []
    for file, name in zip(files[:6], want, strict=False):
        assert Path(file.dest).read_bytes() == content[name].encode()
    assert folders() == before

    # in parts, and two rows for one file
    two = [f._replace(dest=str(out / "parts" / str(i))) for i, f in enumerate(files[:6])]
    two.append(two[0]._replace(dest=str(out / "parts" / "again")))
    assert all(gd.download_with_git(two, url, "main", protocol="file", part_bytes=5))

    # git fails, or there is no time, or the protocol is not the one asked for: a message, and
    # no file
    for kw, said in (
        ({"branch": "none", "protocol": "file"}, "git failed"),
        ({"seconds": lambda: 0, "protocol": "file"}, "no time left"),
        ({}, "not allowed"),
    ):
        messages.clear()
        assert not any(gd.download_with_git(files, url, **kw))  # type: ignore[arg-type]
        assert said in messages[0]


def test_git_source_gives_the_repository_the_branch_and_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "k" * 93
    monkeypatch.setattr(api_keys, "key_use", lambda s, *_, **__: key if s == "github" else "")
    files = pd.DataFrame(
        {
            "repo_url": "https://github.com/a/b",
            "file_path": ["x/y z.csv", "w.R"],
            "file_name": ["y z.csv", "w.R"],
            "file_url": [
                f"https://raw.githubusercontent.com/a/b/main/{p}" for p in ("x/y%20z.csv", "w.R")
            ],
        }
    )
    paths = files["file_path"].tolist()
    source = gd.git_source(files)
    assert source is not None and source.header is not None
    assert (source.url, source.branch, source.paths) == ("https://github.com/a/b.git", None, paths)
    # a line break in it made GitHub refuse the request
    assert "\n" not in source.header
    sent = base64.b64decode(source.header.removeprefix("Authorization: Basic ")).decode()
    assert sent == f"x-access-token:{key}"

    # behind an OSF project, by the files' addresses
    osf = files.assign(
        repo_url="https://osf.io/abcde", file_path="github/" + files["file_path"].astype(str)
    )
    source = gd.git_source(osf)
    assert source is not None
    assert source[:2] == ("https://github.com/a/b.git", "main")
    assert source.paths == paths

    gitlab = files.assign(repo_url="https://gitlab.com/a/sub/b", file_url="u")
    assert gd.git_source(gitlab) == gd.GitSource(
        "https://gitlab.com/a/sub/b.git", None, None, paths
    )
    other = files.assign(repo_url="https://zenodo.org/records/1", file_url="u")
    assert gd.git_source(other) is None


def test_many_files_of_a_repository_too_large_for_one_archive_are_fetched_with_git(
    monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    n = 60
    names = [f"d{i:02d}.csv" for i in range(n)]
    files = pd.DataFrame(
        {
            "repo_url": "https://github.com/lab/big",
            "file_name": names,
            "file_path": [f"data/{x}" for x in names],
            "file_size": 5.0,
            "file_url": [f"https://raw.githubusercontent.com/lab/big/main/data/{x}" for x in names],
        }
    )
    # 2 GB: too large for one archive
    big = files.iloc[:1].assign(file_name="big.bin", file_path="big.bin", file_size=2e9)
    listing = pd.concat([files, big], ignore_index=True)
    by_git: list[int] = []
    one: list[str] = []

    def write(dest: str) -> None:
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"1234\n")

    def fake_git(wanted: list[gd.GitFile], *_: Any, **__: Any) -> list[bool]:
        by_git.append(len(wanted))
        for file in wanted[1:]:
            write(file.dest)
        return [False] + [True] * (len(wanted) - 1)

    def fake_one(url: str, dest: str, *_: Any, **__: Any) -> None:
        one.append(url)
        write(dest)

    monkeypatch.setattr(dlm, "download_with_git", fake_git)
    monkeypatch.setattr(dlm, "_download_one", fake_one)
    monkeypatch.setattr(
        dlm,
        "_download_many_parallel",
        lambda urls, dests, **_: [fake_one(u, d) for u, d in zip(urls, dests, strict=True)],
    )
    monkeypatch.setattr(api_keys, "key_use", lambda *_, **__: "")

    def get(rows: int, tmp: str, git: bool = True) -> pd.DataFrame:
        monkeypatch.setattr(dlm, "git_available", lambda: git)
        by_git.clear()
        one.clear()
        session = str(Path(tmp))
        with local_options({"metacheck.repo_cache.session_dir": session}):
            return quiet(files.iloc[:rows], repo_listing=listing, cache=False)

    with tempfile.TemporaryDirectory() as tmp:
        got = get(n, f"{tmp}/1")
        assert by_git == [n]
        # the one git did not bring is fetched by its address
        assert len(one) == 1
        assert not any(missing(got))
        # not for a few files, nor without git
        get(20, f"{tmp}/2")
        assert (by_git, len(one)) == ([], 20)
        get(n, f"{tmp}/3", git=False)
        assert (by_git, len(one)) == ([], n)


def test_the_time_limit_of_a_paper_can_be_lifted() -> None:
    with local_options({"metacheck.max_download_time": math.inf}):
        assert dlm._download_time_limit() * dlm._DOWNLOAD_PAPER_FACTOR == math.inf


# -- tar archives (#996) -------------------------------------------------------------------


def write_tar(path: Path, members: list[tuple[Any, ...]]) -> Path:
    """A tar of ``(name, contents)`` files and ``(name, type, target)`` links"""
    with tarfile.open(path, "w:gz" if path.suffix == ".gz" else "w") as tf:
        for name, *rest in members:
            info = tarfile.TarInfo(name)
            data = b""
            if len(rest) == 2:
                info.type, info.linkname = rest
            else:
                data = rest[0].encode()
                info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def expand_tar(path: Path) -> pd.DataFrame:
    row = pd.DataFrame(
        {
            "repo_url": ["r"],
            "file_name": [path.name],
            "file_path": [path.name],
            "file_location": [str(path)],
            "data_type": ["archive"],
        }
    )
    return zip_peek._expand_tar(str(path), row)


@pytest.mark.parametrize("archive", ["a.tar", "b.tar.gz"])
def test_files_of_a_tar_with_special_names_are_unpacked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, archive: str
) -> None:
    """files of a tar with special names are unpacked, and no name is an option (#996)"""
    monkeypatch.chdir(tmp_path)
    names = [
        *("a.csv", "\u00fcber.csv", "\u03b1.csv", "x[1].csv", "it's.csv", "-top.csv", "@at.csv"),
        *("d e/f g.csv", "$HOME.csv", "100%.csv", "--checkpoint=1.csv"),
        "--checkpoint-action=exec=touch started.csv",
    ]
    rows = expand_tar(write_tar(tmp_path / archive, [(n, f"id\n{len(n)}\n") for n in names]))
    inside = [p.removeprefix(f"{archive}/") for p in rows["file_path"]]
    assert sorted(inside) == sorted(names)
    for name, location in zip(inside, rows["file_location"], strict=True):
        assert Path(location).read_text() == f"id\n{len(name)}\n"
    assert "unpack_failed" not in rows.attrs
    assert not (tmp_path / "started.csv").exists()


@pytest.mark.parametrize("archive", ["a.tar", "b.tar.gz"])
def test_a_tar_cannot_give_files_outside_its_folder(tmp_path: Path, archive: str) -> None:
    """a tar cannot give files outside its folder, and says why a file is missing (#996)"""
    secret = tmp_path / "secret.csv"
    secret.write_text("key\nsecret\n")
    members = [
        ("a.csv", "id\n1\n"),
        ("link.csv", tarfile.SYMTYPE, str(secret)),
        ("\u03b1.csv", tarfile.SYMTYPE, "../../secret.csv"),
        ("../out.csv", "id\n1\n"),
        ("../[out].csv", "id\n1\n"),
        ("gone.csv", tarfile.SYMTYPE, "none.csv"),
    ]
    rows = expand_tar(write_tar(tmp_path / archive, members))
    assert rows["file_name"].tolist() == ["a.csv"]
    failed = rows.attrs["unpack_failed"]
    reason = dict(zip(failed["file_name"], failed["reason"], strict=True))
    assert reason == {
        "link.csv": "it is a link to a file outside the archive",
        "\u03b1.csv": "it is a link to a file outside the archive",
        "../out.csv": "its path leads outside the folder",
        "../[out].csv": "its path leads outside the folder",
        "gone.csv": "it is a link or not in the archive",
    }
    assert not list(tmp_path.rglob("*out*"))


def test_links_to_files_of_the_tar(tmp_path: Path) -> None:
    # a hard link is the same file under another name; a symbolic link is not made
    members = [
        ("before.csv", tarfile.SYMTYPE, "d/a.csv"),
        ("d/a.csv", "id\n1\n"),
        ("hard.csv", tarfile.LNKTYPE, "d/a.csv"),
    ]
    rows = expand_tar(write_tar(tmp_path / "a.tar", members))
    assert sorted(rows["file_name"]) == ["a.csv", "hard.csv"]
    assert all(Path(f).read_text() == "id\n1\n" for f in rows["file_location"])
    assert rows.attrs["unpack_failed"]["reason"].tolist() == ["it is a link or not in the archive"]


def test_no_part_of_a_file_is_kept_from_a_damaged_tar(tmp_path: Path) -> None:
    """.tar_read_members() writes only whole regular files"""
    whole = write_tar(tmp_path / "t.tar", [("a.csv", "id\n1\n"), ("big.bin", "x" * 10000)])
    cut = tmp_path / "cut.tar"
    cut.write_bytes(whole.read_bytes()[:5000])
    reason = zip_peek._untar_all(str(cut), str(tmp_path / "out"), {"a.csv", "big.bin", "none.csv"})
    assert reason == {
        "big.bin": "the archive is damaged or incomplete",
        "none.csv": "the archive is damaged or incomplete",
    }
    assert (tmp_path / "out" / "a.csv").read_text() == "id\n1\n"


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_a_tar_with_a_link_is_stored_whole(tmp_path: Path, kind: bytes) -> None:
    """a link in a tar is never followed to a place outside the archive (#996)"""
    secret = tmp_path / "secret.csv"
    secret.write_text("secret\n")
    f = write_tar(tmp_path / "file.tar", [("a.csv", "x"), ("link.csv", kind, str(secret))])
    res = archive_pack._archive_unpack_to(str(f), "file.tar", str(tmp_path / "whole"))
    assert isinstance(res, str) and "it is a link" in res
    assert not (tmp_path / "whole").exists()
    f = write_tar(tmp_path / "none.tar", [("a.csv", "x"), ("b/c.csv", "yz")])
    res = archive_pack._archive_unpack_to(str(f), "none.tar", str(tmp_path / "whole"))
    assert isinstance(res, pd.DataFrame)
    assert dict(zip(res["path"], res["size"], strict=True)) == {"a.csv": 1, "b/c.csv": 2}


def test_a_file_below_a_link_of_a_tar_stays_in_the_folder(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    f = write_tar(
        tmp_path / "folder.tar", [("f", tarfile.SYMTYPE, str(outside)), ("f/new.csv", "x")]
    )
    got = tar_peek._tar_fetch_members(str(f), "f/new.csv", str(tmp_path / "to"))
    assert got["ok"].tolist() == [True]
    assert Path(got["path"].iloc[0]).read_text() == "x"
    zip_peek._untar_all(str(f), str(tmp_path / "all"), {"f/new.csv"})
    assert list(outside.iterdir()) == []
