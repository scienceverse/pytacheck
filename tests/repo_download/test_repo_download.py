"""Tests for download_repo_files() and its cache (port of test-repo-download.R).

Like metacheck's tests, downloads run offline against local ``file://`` URLs;
the whole-repository zip paths, the storage retry policy and rate-limit
handling are exercised with respx.
"""

from __future__ import annotations

import io
import math
import os
import secrets
import time
import warnings
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest
import respx

from metacheck import http
from metacheck.archives import download as dlm
from metacheck.archives.download import (
    _auth_for_url,
    _download_many_parallel,
    _download_one,
    _download_zip_to_cache,
    _format_object_size,
    _is_login_page,
    _rate_limit_wait,
    _RateLimitSkipped,
    _repo_cache_path,
    _repo_cache_rel,
    _repo_cache_subdir,
    _storage_is_transient,
    _storage_request,
    _zip_timeout_for_size,
    download_repo_files,
    repo_cache_clear,
    repo_cache_dir,
    repo_cache_size,
)
from metacheck.utils import get_option, local_options

DATA = Path(__file__).resolve().parent / "data"


@pytest.fixture(autouse=True)
def _isolated_caches(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Both caches in throwaway directories; the cache notice marked as shown."""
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
    """Collect metacheck's ``message()`` output of the download module."""
    out: list[str] = []
    monkeypatch.setattr(dlm, "_message", lambda *parts: out.append("".join(map(str, parts))))
    return out


def make_dl_files(tmp_path: Path, sizes: tuple[int, ...] = (100, 100)) -> pd.DataFrame:
    """A repo_check-shaped table pointing at local source files (a fresh repo URL)."""
    repo = "https://example.org/repo-test-" + secrets.token_hex(6)
    srcs = []
    for i, size in enumerate(sizes, start=1):
        p = tmp_path / f"src{i}_{secrets.token_hex(3)}.csv"
        p.write_text("x" * size + "\n")
        srcs.append(p)
    return pd.DataFrame(
        {
            "repo_url": repo,
            "file_name": [f"f{i}.csv" for i in range(1, len(srcs) + 1)],
            "file_path": [f"data/f{i}.csv" for i in range(1, len(srcs) + 1)],
            "file_url": ["file:///" + str(p) for p in srcs],
            "file_size": [float(p.stat().st_size) for p in srcs],
            "file_location": pd.Series([None] * len(srcs), dtype="string"),
        }
    )


def located(dl: pd.DataFrame) -> int:
    return int(dl["file_location"].notna().sum())


# -- test-repo-download.R -------------------------------------------------------


def test_downloads_and_populates_file_location(tmp_path: Path) -> None:
    files = make_dl_files(tmp_path)
    dl = download_repo_files(files, max_file_size=10, max_download_size=100)
    assert dl is not None
    assert located(dl) == 2
    assert all(Path(p).exists() for p in dl["file_location"])
    assert len(dl.attrs["gated"]) == 0
    # the input is not modified
    assert files["file_location"].isna().all()
    assert ".cache_path" not in dl.columns


def test_reuses_cache_without_redownloading(tmp_path: Path) -> None:
    files = make_dl_files(tmp_path)
    dl1 = download_repo_files(files)
    files["file_url"] = "file:///nonexistent/path.csv"
    dl2 = download_repo_files(files)
    assert dl1["file_location"].tolist() == dl2["file_location"].tolist()
    assert all(Path(p).exists() for p in dl2["file_location"])


def test_file_over_per_file_cap_is_skipped(tmp_path: Path) -> None:
    files = make_dl_files(tmp_path, sizes=(50, 5000))
    cap_mb = files["file_size"].iloc[1] / (1024 * 1024) * 0.5
    dl = download_repo_files(files, max_file_size=cap_mb, max_download_size=100)
    assert located(dl) == 1
    assert len(dl.attrs["gated"]) == 0
    os_ = dl.attrs["oversize_skipped"]
    assert len(os_) == 1
    assert os_["file_name"].tolist() == ["f2.csv"]


def test_repo_over_total_cap_takes_smallest_files(tmp_path: Path) -> None:
    files = make_dl_files(tmp_path, sizes=(1000, 3000))
    small_mb = files["file_size"].iloc[0] / (1024 * 1024)
    total_mb = files["file_size"].sum() / (1024 * 1024)
    cap = (small_mb + total_mb) / 2
    with pytest.warns(UserWarning, match="per-repository budget"):
        dl = download_repo_files(files, max_file_size=100, max_download_size=cap)
    assert located(dl) == 1
    assert len(dl.attrs["gated"]) >= 1
    assert dl.attrs["gated"]["message"].str.contains("per-repository budget").all()


def test_max_files_per_repo_gates_by_count(tmp_path: Path) -> None:
    files = make_dl_files(tmp_path, sizes=(100,) * 5)
    with pytest.warns(UserWarning, match="exceeding the 3-file cap"):
        dl = download_repo_files(
            files, max_file_size=100, max_download_size=500, max_files_per_repo=3
        )
    assert located(dl) == 0
    assert len(dl.attrs["gated"]) == 1
    assert "exceeding the 3-file cap" in dl.attrs["gated"]["message"].iloc[0]

    files2 = make_dl_files(tmp_path, sizes=(100, 100))
    dl2 = download_repo_files(
        files2, max_file_size=100, max_download_size=500, max_files_per_repo=3
    )
    assert located(dl2) == 2


def test_repo_file_counts_is_the_true_count(tmp_path: Path) -> None:
    files = make_dl_files(tmp_path, sizes=(100,))
    repo = files["repo_url"].iloc[0]
    with pytest.warns(UserWarning, match="holds 4000 files"):
        dl = download_repo_files(files, max_files_per_repo=3, repo_file_counts={repo: 4000})
    assert located(dl) == 0


def test_na_size_falls_back_to_head_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = make_dl_files(tmp_path)
    files["file_size"] = math.nan
    monkeypatch.setattr(dlm, "_remote_size", lambda url: 6e9)
    dl = download_repo_files(files, max_file_size=100, max_download_size=500)
    assert located(dl) == 0
    assert len(dl.attrs["oversize_skipped"]) == 2


def test_unknown_size_is_downloaded_with_a_limit_not_gating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An unknown-size file cannot be budgeted in advance. It used to be left out without
    # any record (metacheck #583); it is downloaded with the per-file limit, and the
    # repository is not gated.
    files = make_dl_files(tmp_path)
    files["file_size"] = math.nan
    monkeypatch.setattr(dlm, "_remote_size", lambda url: math.nan)
    dl = download_repo_files(files, max_file_size=100, max_download_size=500)
    assert located(dl) == 2
    assert len(dl.attrs["gated"]) == 0


def test_real_size_probe_on_file_urls(tmp_path: Path) -> None:
    # a file:// answer has status 0, which is not a 2xx answer, so neither the HEAD nor the
    # ranged GET gives a size (as in metacheck, whose .head_size() reads only a 2xx
    # answer): the files are downloaded with a limit, not left out and not gated
    files = make_dl_files(tmp_path)
    files["file_size"] = math.nan
    dl = download_repo_files(files, max_file_size=100, max_download_size=500)
    assert located(dl) == 2
    assert len(dl.attrs["gated"]) == 0


def test_a_file_of_unknown_size_is_downloaded_with_a_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    # metacheck #583: the host gives no size either
    monkeypatch.setattr(dlm, "_remote_size", lambda *a, **k: math.nan)

    # no file_size column at all: it was left out with no record
    files = make_dl_files(tmp_path, (500, 600))
    files = files.drop(columns=["file_size"])
    dl = download_repo_files(files)
    assert all(os.path.exists(p) for p in dl["file_location"])
    assert "file_size" not in dl.columns  # the column is not added

    # over its limit: stopped, reported as over the limit, nothing left behind
    files = make_dl_files(tmp_path, (5000,))
    files["file_size"] = math.nan
    dl = download_repo_files(files, max_file_size=0.001)
    assert any("had no known size and was larger than" in m for m in messages)
    assert pd.isna(dl["file_location"].iloc[0])
    ov = dl.attrs["oversize_skipped"]
    assert len(ov) == 1
    assert ov["file_size"].iloc[0] > 0.001 * 1024 * 1024
    session = Path(get_option("metacheck.repo_cache.session_dir"))
    assert not list(session.rglob("*.part"))

    # no budget left: not downloaded, with a record
    files = make_dl_files(tmp_path, (500,))
    files["file_size"] = math.nan
    dl = download_repo_files(files, max_download_size=0)
    assert pd.isna(dl["file_location"].iloc[0])
    assert "unknown size not downloaded" in dl.attrs["gated"]["message"].iloc[0]


def test_each_file_left_out_by_a_limit_is_named_with_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # R: "each file left out by a limit is named with its reason (#699)"
    # over max_file_size
    files = make_dl_files(tmp_path, sizes=(50, 5000))
    cap_mb = files["file_size"].iloc[1] / (1024 * 1024) * 0.5
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(files, max_file_size=cap_mb, max_download_size=100)
    refused = dl.attrs["limit_refused"]
    assert len(refused) == 2
    assert pd.isna(refused.iloc[0])
    assert "per-file limit (max_file_size)" in refused.iloc[1]

    # over the budget
    files = make_dl_files(tmp_path, sizes=(1000, 3000))
    cap = (files["file_size"].iloc[0] + files["file_size"].sum()) / 2 / (1024 * 1024)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(files, max_file_size=100, max_download_size=cap)
    refused = dl.attrs["limit_refused"]
    assert pd.isna(refused.iloc[0])
    assert "budget for its repository was spent" in refused.iloc[1]

    # over max_files_per_repo
    files = make_dl_files(tmp_path, sizes=(100, 100, 100))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(files, max_files_per_repo=2)
    assert all("more than max_files_per_repo (2)" in r for r in dl.attrs["limit_refused"])

    # of unknown size and over its limit while downloading
    monkeypatch.setattr(dlm, "_remote_size", lambda *a, **k: math.nan)
    files = make_dl_files(tmp_path, (5000,))
    files["file_size"] = math.nan
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(files, max_file_size=0.001)
    assert "per-file limit" in dl.attrs["limit_refused"].iloc[0]

    # a file that is downloaded is not named
    files = make_dl_files(tmp_path, (100, 200))
    dl = download_repo_files(files)
    assert dl.attrs["limit_refused"].isna().tolist() == [True, True]


def test_the_largest_file_over_the_limit_is_given_rounded_up_to_a_tenth_of_a_mb(
    tmp_path: Path, messages: list[str]
) -> None:
    # R (#699): rounded to whole MB, a 1.4 MB file over a 1 MB limit read "(1 MB)"
    files = make_dl_files(tmp_path, (100,))
    files["file_size"] = 1.4 * 1024 * 1024
    download_repo_files(files, max_file_size=1, max_download_size=100)
    assert any("(1.4 MB)" in m for m in messages)


def test_download_capped_sends_a_prepared_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # R (#699): .download_capped() takes a prepared request (ResearchBox's POST), sent as it is
    seen: dict[str, Any] = {}

    def fake(method: str, url: str, headers: Any = None, **kw: Any) -> Any:
        seen.update(method=method, url=url, headers=headers, auth=kw["auth"], content=kw["content"])
        resp = httpx.Response(200, content=b"x" * 50)
        kw["sink"](resp)
        return resp

    monkeypatch.setattr(dlm, "_storage_request", fake)
    err, over, _ = dlm._download_capped(
        "https://researchbox.org/download_files.php",
        str(tmp_path / "a.zip"),
        max_bytes=10,
        method="POST",
        headers={"Content-Type": "application/json"},
        content=b"{}",
        auth=False,
    )
    assert over and err == "over the byte limit"
    assert seen["method"] == "POST" and seen["content"] == b"{}" and seen["auth"] is False
    assert not (tmp_path / "a.zip").exists()


def test_a_file_the_listing_says_is_empty_is_written_when_the_host_refuses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # metacheck #575, item 5: GitHub answered "HTTP 501 Not Implemented" for the empty
    # data/*/.dummy files of a repository
    def refuse(*a: Any, **k: Any) -> Any:
        raise dlm._HttpError(httpx.Response(501))

    monkeypatch.setattr(dlm, "_storage_request", refuse)
    assert (
        _download_one("https://example.org/.dummy", str(tmp_path / ".dummy"), expected_bytes=0)
        is None
    )
    assert (tmp_path / ".dummy").stat().st_size == 0
    # a file with bytes is still a failed download
    err = _download_one("https://example.org/x.csv", str(tmp_path / "x.csv"), expected_bytes=10)
    assert err is not None
    assert not (tmp_path / "x.csv").exists()


def test_failed_downloads_are_reported(tmp_path: Path, messages: list[str]) -> None:
    files = make_dl_files(tmp_path)
    files.loc[1, "file_url"] = "file:///nonexistent/never/there.csv"
    dl = download_repo_files(files, max_file_size=10, max_download_size=100)
    assert any("failed after retries" in m for m in messages)
    assert not pd.isna(dl["file_location"].iloc[0])
    assert pd.isna(dl["file_location"].iloc[1])
    fa = dl.attrs["failed"]
    assert len(fa) == 1
    assert fa["file_name"].tolist() == ["f2.csv"]
    assert fa["error"].iloc[0].startswith("Failed to perform HTTP request.")
    assert fa["file_url"].tolist() == [files["file_url"].iloc[1]]
    assert fa["paper_id"].isna().all()


def test_download_one_applies_size_scaled_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}

    def fake(method: str, url: str, **kw: Any) -> Any:
        captured.update(kw)
        raise RuntimeError("stop before any real request")

    monkeypatch.setattr(dlm, "_storage_request", fake)
    _download_one("https://example.org/a.csv", str(tmp_path / "a"), expected_bytes=1024)
    assert captured["timeout"] == 60
    _download_one(
        "https://example.org/big.csv", str(tmp_path / "b"), expected_bytes=500 * 1024 * 1024
    )
    assert captured["timeout"] == (500 * 1024 * 1024) / (200 * 1024)


def test_download_many_parallel_applies_size_scaled_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, float] = {}

    def fake(method: str, url: str, **kw: Any) -> Any:
        captured[url] = kw["timeout"]
        raise RuntimeError("stop before any real request")

    monkeypatch.setattr(dlm, "_storage_request", fake)
    _download_many_parallel(
        ["https://example.org/a.csv", "https://example.org/big.csv"],
        [str(tmp_path / "a"), str(tmp_path / "b")],
        expected_size=[1024, 500 * 1024 * 1024],
    )
    assert captured["https://example.org/a.csv"] == 60
    assert captured["https://example.org/big.csv"] == (500 * 1024 * 1024) / (200 * 1024)


def test_cache_paths_are_stable_and_per_repo() -> None:
    a = _repo_cache_subdir("https://osf.io/abc")
    b = _repo_cache_subdir("https://osf.io/abc")
    c = _repo_cache_subdir("https://osf.io/xyz")
    assert a == b
    assert a != c
    assert a.endswith("/osf.io_abc")
    assert _repo_cache_subdir(None).endswith("/unknown")
    assert _repo_cache_rel("https://osf.io/abc", "\\sub\\x.csv") == "osf.io_abc/sub/x.csv"
    assert _repo_cache_path("https://osf.io/abc", ["a", "/b"]) == [
        f"{repo_cache_dir()}/osf.io_abc/a",
        f"{repo_cache_dir()}/osf.io_abc/b",
    ]


def test_repo_cache_clear_one_repo(tmp_path: Path, messages: list[str]) -> None:
    with local_options({"metacheck.repo_cache.dir": str(tmp_path / "cache")}):
        files = make_dl_files(tmp_path)
        dl = download_repo_files(files, max_file_size=10, max_download_size=100, cache=True)
        assert all(Path(p).exists() for p in dl["file_location"])
        before = repo_cache_size()
        assert before > 0

        freed = repo_cache_clear(files["repo_url"].iloc[0])
        assert "Cleared 1 cached repository" in messages[-1]
        assert freed > 0
        assert not Path(_repo_cache_subdir(files["repo_url"].iloc[0])).exists()
        assert not any(Path(p).exists() for p in dl["file_location"])
        assert repo_cache_clear(files["repo_url"].iloc[0], quiet=True) == 0


def test_repo_cache_clear_everything(tmp_path: Path, messages: list[str]) -> None:
    with local_options({"metacheck.repo_cache.dir": str(tmp_path / "cache")}):
        files = make_dl_files(tmp_path)
        download_repo_files(files, max_file_size=10, max_download_size=100, cache=True)
        assert repo_cache_size() > 0
        freed = repo_cache_clear()
        assert freed > 0
        assert messages[-1].startswith("Cleared the repository file cache (")
        # the root is not recreated: the downloads create their own folders
        assert not Path(repo_cache_dir()).is_dir()
        assert repo_cache_size() == 0


def test_repo_cache_clear_refuses_unredirected_cache_in_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYTACHECK_CACHE_DIR", raising=False)
    with (
        local_options({"metacheck.repo_cache.dir": None, "metacheck.cache.dir": None}),
        pytest.raises(RuntimeError, match="refused to empty the cache"),
    ):
        repo_cache_clear()


def test_format_object_size() -> None:
    assert _format_object_size(0) == "0 bytes"
    assert _format_object_size(12) == "12 bytes"
    assert _format_object_size(1536) == "1.5 Kb"
    assert _format_object_size(1048575) == "1024 Kb"
    assert _format_object_size(1048576 * 1.26) == "1.3 Mb"
    assert _format_object_size(123456789012) == "115 Gb"


def test_cache_notice_once_per_session(tmp_path: Path, messages: list[str]) -> None:
    with local_options(
        {"metacheck.repo_cache.notified": None, "metacheck.repo_cache.dir": str(tmp_path / "c")}
    ):
        files = make_dl_files(tmp_path)
        download_repo_files(files, max_file_size=10, max_download_size=100, cache=True)
        assert any("repo_cache_clear()" in m for m in messages)
        messages.clear()
        files2 = make_dl_files(tmp_path)
        download_repo_files(files2, max_file_size=10, max_download_size=100, cache=True)
        assert not any("repo_cache_clear" in m for m in messages)


def test_cache_false_uses_session_dir(tmp_path: Path, messages: list[str]) -> None:
    with local_options(
        {
            "metacheck.repo_cache.notified": None,
            "metacheck.repo_cache.dir": str(tmp_path / "persist"),
            "metacheck.repo_cache.session_dir": None,
        }
    ):
        files = make_dl_files(tmp_path)
        dl = download_repo_files(files, max_file_size=10, max_download_size=100)
        assert not any("repo_cache_clear" in m for m in messages)
        assert all(Path(p).exists() for p in dl["file_location"])
        assert repo_cache_size() == 0
        session_dir = get_option("metacheck.repo_cache.session_dir")
        assert session_dir is not None
        assert all(
            str(Path(p).resolve()).startswith(str(Path(session_dir).resolve()))
            for p in dl["file_location"]
        )


def _github_files(repo: str = "https://github.com/owner/repo-timeout") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "repo_url": [repo],
            "file_name": ["a.csv"],
            "file_path": ["a.csv"],
            "file_url": ["https://raw.githubusercontent.com/owner/repo/main/a.csv"],
            "file_size": [1024.0],
            "file_location": pd.Series([None], dtype="string"),
        }
    )


def _fill_zip(files: pd.DataFrame, row_idx: list[int], zip_url: str, **kw: Any) -> pd.DataFrame:
    files = files.copy()
    files.loc[row_idx, "file_location"] = files.loc[row_idx, ".cache_path"]
    return files


def _forbid_repo_head(monkeypatch: pytest.MonkeyPatch) -> None:
    """The archive downloads take the repository name from its URL, with no HEAD
    request to the repository's page first (metacheck d52b3fd)."""
    import metacheck.archives.github as github
    import metacheck.archives.gitlab as gitlab

    def no_head(repo: Any) -> Any:
        raise AssertionError(f"github_repo()/gitlab_repo() called for {repo}")

    monkeypatch.setattr(github, "github_repo", no_head)
    monkeypatch.setattr(gitlab, "gitlab_repo", no_head)


def test_zip_timeout_is_passed_to_zip_transport(monkeypatch: pytest.MonkeyPatch) -> None:

    seen: dict[str, Any] = {}

    def fake_zip(files: pd.DataFrame, row_idx: list[int], zip_url: str, **kw: Any) -> pd.DataFrame:
        seen.update(kw, zip_url=zip_url)
        return _fill_zip(files, row_idx, zip_url)

    # a listed (small) file size gives the archive an estimate within budget,
    # so the zip transport, which is given zip_timeout_s, runs
    _forbid_repo_head(monkeypatch)
    monkeypatch.setattr(dlm, "_download_zip_to_cache", fake_zip)
    dl = download_repo_files(
        _github_files(), max_file_size=10, max_download_size=100, zip_timeout_s=7
    )
    assert seen["timeout_s"] == 7
    assert seen["zip_url"] == "https://api.github.com/repos/owner/repo-timeout/zipball"
    assert not pd.isna(dl["file_location"].iloc[0])


def test_gitlab_archive_takes_the_project_path_without_a_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_zip(files: pd.DataFrame, row_idx: list[int], zip_url: str, **kw: Any) -> pd.DataFrame:
        seen["zip_url"] = zip_url
        return _fill_zip(files, row_idx, zip_url)

    _forbid_repo_head(monkeypatch)
    monkeypatch.setattr(dlm, "_download_zip_to_cache", fake_zip)
    files = _github_files("https://gitlab.com/group/sub/proj.git")
    files["file_url"] = ["https://gitlab.com/group/sub/proj/-/raw/main/a.csv"]
    dl = download_repo_files(files, max_file_size=10, max_download_size=100)
    assert (
        seen["zip_url"]
        == "https://gitlab.com/api/v4/projects/group%2Fsub%2Fproj/repository/archive.zip"
    )
    assert not pd.isna(dl["file_location"].iloc[0])


def test_zip_timeout_for_size() -> None:
    assert _zip_timeout_for_size(120, math.nan) == 120
    assert _zip_timeout_for_size(120, 0) == 120
    assert _zip_timeout_for_size(120, -5) == 120
    assert _zip_timeout_for_size(10, 1024) == 10
    expected = 500 * 1024 * 1024
    assert _zip_timeout_for_size(10, expected) == expected / (200 * 1024)
    assert _zip_timeout_for_size(10, expected, min_bytes_per_s=1024 * 1024) == expected / (
        1024 * 1024
    )


def test_github_archive_is_limited_to_twice_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    # metacheck #424: GitHub's zipball reports no size, so it used to be
    # downloaded with no byte limit; it is now limited like Dryad's archive

    seen: dict[str, Any] = {}

    def fake_zip(files: pd.DataFrame, row_idx: list[int], zip_url: str, **kw: Any) -> pd.DataFrame:
        seen.update(kw)
        return _fill_zip(files, row_idx, zip_url)

    _forbid_repo_head(monkeypatch)
    monkeypatch.setattr(dlm, "_download_zip_to_cache", fake_zip)
    dl = download_repo_files(
        _github_files("https://github.com/owner/repo-cap"), max_file_size=10, max_download_size=100
    )
    assert seen["max_bytes"] == 2 * 100 * 1024 * 1024
    assert not pd.isna(dl["file_location"].iloc[0])


def test_github_archive_unsized_or_too_large_is_not_used(
    monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    # no whole-repository archive reports its size, so it is estimated from
    # the listed file sizes: with none listed there is no estimate, and an
    # estimate over 2x the budget is refused; both go file by file

    def make_files(sizes: list[float], repo: str) -> pd.DataFrame:
        names = [f"{c}.csv" for c in "abc"[: len(sizes)]]
        return pd.DataFrame(
            {
                "repo_url": [repo] * len(sizes),
                "file_name": names,
                "file_path": names,
                "file_url": [
                    f"https://raw.githubusercontent.com/owner/repo/main/{n}" for n in names
                ],
                "file_size": sizes,
                "file_location": pd.Series([None] * len(sizes), dtype="string"),
            }
        )

    fallback: list[str] = []

    def no_zip(*a: Any, **k: Any) -> Any:
        raise AssertionError("the archive should not be used")

    def fake_one(url: str, dest: str, **kw: Any) -> None:
        fallback.append(url)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"\x00")

    _forbid_repo_head(monkeypatch)
    # a file whose size is unknown is sized on the spot: 1 KB lets it through
    monkeypatch.setattr(dlm, "_remote_size", lambda url: 1024.0)
    monkeypatch.setattr(dlm, "_download_zip_to_cache", no_zip)
    monkeypatch.setattr(dlm, "_download_one", fake_one)

    dl = download_repo_files(
        make_files([math.nan], "https://github.com/owner/repo-unsized"),
        max_file_size=10,
        max_download_size=100,
    )
    assert any("archive size unknown" in m for m in messages)
    assert not pd.isna(dl["file_location"].iloc[0])

    # a 0.5 MB wanted file next to a 5 MB one the per-file cap skips: the
    # archive would hold both (5.5 MB), over 2x the 1 MB budget
    dl = download_repo_files(
        make_files([0.5 * 1024 * 1024, 5 * 1024 * 1024], "https://github.com/owner/repo-big"),
        max_file_size=1,
        max_download_size=1,
    )
    assert any("exceeds 2x the 1 MB budget" in m for m in messages)
    assert not pd.isna(dl["file_location"].iloc[0])
    assert len(fallback) == 2


def _dryad_files(n: int, doi: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "repo_url": [f"https://doi.org/{doi}"] * n,
            "file_name": [f"f{i}.csv" for i in range(1, n + 1)],
            "file_path": [f"f{i}.csv" for i in range(1, n + 1)],
            "file_url": [
                f"https://datadryad.org/api/v2/files/{i}/download" for i in range(1, n + 1)
            ],
            "file_size": [1024.0] * n,
            "file_location": pd.Series([None] * n, dtype="string"),
        }
    )


def test_dryad_small_dataset_skips_zip(
    monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    import metacheck.archives.dryad as dryad

    def no_zip(*a: Any, **k: Any) -> Any:
        raise AssertionError("zip transport should not be called for a 3-file Dryad dataset")

    def fake_one(
        url: str, dest: str, skip_on_api_limit: bool = False, expected_bytes: float = math.nan
    ) -> None:
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_text("x\n")

    # the listed sizes (3 KB in total) pass the size test: the skip is the
    # file-count quota rule's
    monkeypatch.setattr(dryad, "_dryad_doi", lambda x: "10.5061/dryad.testquota1")
    monkeypatch.setattr(dlm, "_download_zip_to_cache", no_zip)
    monkeypatch.setattr(dlm, "_download_one", fake_one)
    dl = download_repo_files(
        _dryad_files(3, "10.5061/dryad.testquota1"), max_file_size=10, max_download_size=100
    )
    assert any("only 3 files wanted" in m for m in messages)
    assert dl["file_location"].notna().all()


def test_dryad_larger_dataset_uses_zip(monkeypatch: pytest.MonkeyPatch) -> None:
    import metacheck.archives.dryad as dryad

    seen: dict[str, Any] = {}

    def fake_zip(files: pd.DataFrame, row_idx: list[int], zip_url: str, **kw: Any) -> pd.DataFrame:
        seen["zip_url"] = zip_url
        return _fill_zip(files, row_idx, zip_url)

    monkeypatch.setattr(dryad, "_dryad_doi", lambda x: "10.5061/dryad.testquota2")
    monkeypatch.setattr(dlm, "_download_zip_to_cache", fake_zip)
    dl = download_repo_files(
        _dryad_files(16, "10.5061/dryad.testquota2"), max_file_size=10, max_download_size=100
    )
    assert dl["file_location"].notna().all()
    assert seen["zip_url"] == (
        "https://datadryad.org/api/v2/datasets/doi%3A10.5061%2Fdryad.testquota2/download"
    )


def test_osf_zenodo_and_dataverse_are_downloaded_file_by_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # metacheck #424: their whole-record archives never report a size, so the
    # archive route for them never ran and was removed
    files = pd.DataFrame(
        {
            "repo_url": [
                "https://osf.io/fghij",
                "https://doi.org/10.5281/zenodo.424424",
                "https://doi.org/10.7910/DVN/ABCDEF",
            ],
            "file_name": ["a.csv", "b.csv", "c.csv"],
            "file_path": ["a.csv", "b.csv", "c.csv"],
            "file_url": [
                "https://files.osf.io/v1/resources/fghij/providers/osfstorage/a.csv",
                "https://zenodo.org/api/records/424424/files/b.csv/content",
                "https://dataverse.harvard.edu/api/access/datafile/1",
            ],
            "file_size": [1024.0] * 3,
            "file_location": pd.Series([None] * 3, dtype="string"),
        }
    )

    def no_zip(*a: Any, **k: Any) -> Any:
        raise AssertionError("no archive should be requested for OSF, Zenodo or Dataverse")

    def write(dest: str) -> None:
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"\x00")

    def fake_parallel(urls: list[str], dests: list[str], *a: Any, **kw: Any) -> list[None]:
        for d in dests:
            write(d)
        return [None] * len(urls)

    monkeypatch.setattr(dlm, "_download_zip_to_cache", no_zip)
    monkeypatch.setattr(dlm, "_download_many_parallel", fake_parallel)
    monkeypatch.setattr(dlm, "_download_one", lambda url, dest, **kw: write(dest))
    dl = download_repo_files(files, max_file_size=10, max_download_size=100)
    assert dl["file_location"].notna().all()


def test_download_many_parallel_errors_and_truncation_retry(tmp_path: Path) -> None:
    d1 = tmp_path / "src.csv"
    d1.write_text("a,b\n1,2\n")
    ok_url = "file:///" + str(d1)
    bad_url = "file:///nonexistent/never/there.csv"
    dests = [str(tmp_path / "out" / "ok.csv"), str(tmp_path / "out" / "bad.csv")]
    errs = _download_many_parallel([ok_url, bad_url], dests)
    assert errs[0] is None
    assert Path(dests[0]).exists()
    assert errs[1] is not None
    assert not Path(dests[1]).exists()

    errs2 = _download_many_parallel(
        [ok_url], [str(tmp_path / "ok2.csv")], expected_size=d1.stat().st_size + 1
    )
    assert errs2[0] is not None and errs2[0].startswith("truncated (")
    assert _download_many_parallel([], []) == []
    assert _download_many_parallel([None], [str(tmp_path / "x")]) == ["bad URL"]


def test_parallel_routing_is_per_file(monkeypatch: pytest.MonkeyPatch) -> None:
    files = pd.DataFrame(
        {
            "repo_url": [
                "https://osf.io/abcde",
                "https://osf.io/abcde",
                "https://doi.org/10.5281/zenodo.123456",
            ],
            "file_name": ["a.csv", "b.csv", "c.csv"],
            "file_path": ["a.csv", "b.csv", "c.csv"],
            "file_url": [
                "https://files.osf.io/v1/resources/abcde/providers/osfstorage/a.csv",
                "https://files.osf.io/v1/resources/abcde/providers/dropbox/b.csv",
                "https://zenodo.org/api/records/123456/files/c.csv/content",
            ],
            "file_size": [1024.0] * 3,
            "file_location": pd.Series([None] * 3, dtype="string"),
        }
    )
    parallel_urls: list[str] = []
    sequential_urls: list[str] = []

    def fake_parallel(
        urls: list[str], dests: list[str], expected_size: Any = None, **kw: Any
    ) -> list[None]:
        parallel_urls.extend(urls)
        for d in dests:
            Path(d).parent.mkdir(parents=True, exist_ok=True)
            Path(d).write_bytes(b"\x00")
        return [None] * len(urls)

    def fake_one(url: str, dest: str, **kw: Any) -> None:
        sequential_urls.append(url)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"\x00")

    monkeypatch.setattr(dlm, "_download_many_parallel", fake_parallel)
    monkeypatch.setattr(dlm, "_download_one", fake_one)
    dl = download_repo_files(files, max_file_size=10, max_download_size=100)
    assert set(parallel_urls) == {files["file_url"].iloc[0], files["file_url"].iloc[2]}
    assert sequential_urls == [files["file_url"].iloc[1]]
    assert dl["file_location"].notna().all()


# rate-limit handling ------------------------------------------------------------


def mk_ratelimit_resp(
    remaining: str, reset: str, prefix: str = "ratelimit", url: str = "https://x.org/a"
) -> httpx.Response:
    return httpx.Response(
        429,
        headers={f"{prefix}-remaining": remaining, f"{prefix}-reset": reset},
        request=httpx.Request("GET", url),
    )


def test_rate_limit_wait_reads_both_header_families() -> None:
    future = str(round(time.time()) + 900)
    assert round(_rate_limit_wait(mk_ratelimit_resp("0", future, "ratelimit"))) == 900
    assert round(_rate_limit_wait(mk_ratelimit_resp("0", future, "x-ratelimit"))) == 900


def test_rate_limit_wait_na_unless_confirmed_exhausted() -> None:
    future = str(round(time.time()) + 900)
    assert math.isnan(_rate_limit_wait(mk_ratelimit_resp("5", future)))
    assert math.isnan(_rate_limit_wait(httpx.Response(429)))
    assert math.isnan(_rate_limit_wait(mk_ratelimit_resp("0", "not-a-number")))


def test_rate_limit_wait_clamps_past_reset() -> None:
    past = str(round(time.time()) - 60)
    assert _rate_limit_wait(mk_ratelimit_resp("0", past)) == 0


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Collect what metacheck.http announces (``utils.message``) and the seconds it sleeps."""
    out: list[str] = []
    monkeypatch.setattr("metacheck.utils.message", lambda *parts: out.append("".join(parts)))
    return out


def test_storage_request_waits_out_a_confirmed_reset_and_remembers_it(
    waits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    monkeypatch.setattr(http, "sleep", slept.append)
    reset = str(round(time.time()) + 900)
    limited = httpx.Response(429, headers={"ratelimit-remaining": "0", "ratelimit-reset": reset})
    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://after-a.invalid/x").mock(
            side_effect=[limited, httpx.Response(200, content=b"ok")]
        )
        resp = _storage_request("GET", "https://after-a.invalid/x")
    assert resp.status_code == 200 and route.call_count == 2
    assert len(slept) == 1 and 890 < slept[0] <= 901  # the host's own reset, not a backoff
    assert (
        len(waits) == 1 and "Rate limit reached from after-a.invalid; waiting 15.0 min" in waits[0]
    )
    assert http.host_reset_at("after-a.invalid") is not None  # later requests wait up front


def test_storage_request_waits_for_a_known_reset_before_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slept: list[float] = []
    monkeypatch.setattr(http, "sleep", slept.append)
    http._record_reset("test-ratelimit-wait.invalid", time.time() + 30)
    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://test-ratelimit-wait.invalid/x").respond(200, content=b"ok")
        assert _storage_request("GET", "https://test-ratelimit-wait.invalid/x").status_code == 200
    assert slept and 25 < slept[0] <= 30
    assert route.call_count == 1


def test_a_known_rate_limit_is_skipped_when_asked_to(tmp_path: Path) -> None:
    host = "test-ratelimit-skip.invalid"
    http._record_reset(host, time.time() + 30)
    with respx.mock(assert_all_called=False) as router:
        route = router.get(f"https://{host}/x").respond(200, content=b"ok")
        with pytest.raises(_RateLimitSkipped):
            _storage_request("GET", f"https://{host}/x", skip_on_api_limit=True)
        with http.skip_on_api_limit():  # the block counts like the argument
            with pytest.raises(_RateLimitSkipped):
                _storage_request("GET", f"https://{host}/x")
        err = _download_one(f"https://{host}/x", str(tmp_path / "x"), skip_on_api_limit=True)
    assert err == "API rate limit exhausted: known rate-limited host, skip_on_api_limit"
    assert route.call_count == 0
    assert not (tmp_path / "x").exists()


def test_storage_is_transient() -> None:
    for status in (403, 429, 500, 502, 503, 504):
        assert _storage_is_transient(httpx.Response(status)) is True
    for status in (200, 206, 301, 401, 404, 416):
        assert _storage_is_transient(httpx.Response(status)) is False


def test_skip_on_api_limit_is_recorded_in_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = make_dl_files(tmp_path)
    monkeypatch.setattr(
        dlm,
        "_download_one",
        lambda *a, **k: "API rate limit exhausted: HTTP 429 Too Many Requests.",
    )
    dl = download_repo_files(files, max_file_size=10, max_download_size=100, skip_on_api_limit=True)
    fa = dl.attrs["failed"]
    assert len(fa) == len(files)
    assert fa["error"].str.startswith("API rate limit exhausted:").all()


# -- the storage request policy over HTTP (respx) ---------------------------------


def test_storage_request_retries_transient_statuses() -> None:
    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://store.example.org/f").mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(403),
                httpx.Response(200, content=b"ok"),
            ]
        )
        resp = _storage_request("GET", "https://store.example.org/f")
    assert resp.status_code == 200 and route.call_count == 3

    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://store.example.org/g").mock(return_value=httpx.Response(503))
        resp = _storage_request("GET", "https://store.example.org/g")
    assert resp.status_code == 503 and route.call_count == 5  # max_tries = 5

    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://store.example.org/h").mock(return_value=httpx.Response(404))
        assert _storage_request("GET", "https://store.example.org/h").status_code == 404
    assert route.call_count == 1


def test_storage_request_gives_up_on_exhausted_quota_when_skipping(messages: list[str]) -> None:
    reset = str(round(time.time()) + 3600)
    limited = httpx.Response(429, headers={"ratelimit-remaining": "0", "ratelimit-reset": reset})
    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://quota.example.org/f").mock(return_value=limited)
        resp = _storage_request("GET", "https://quota.example.org/f", skip_on_api_limit=True)
    assert resp.status_code == 429 and route.call_count == 1
    with respx.mock(assert_all_called=False) as router:
        router.get("https://quota2.example.org/f").mock(return_value=limited)
        err = _download_one(
            "https://quota2.example.org/f", "/tmp/pc-never-written", skip_on_api_limit=True
        )
    assert err == "API rate limit exhausted: HTTP 429 Too Many Requests."


def test_storage_request_connection_failures_raise() -> None:
    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://down.example.org/f").mock(
            side_effect=httpx.ConnectError("refused")
        )
        with pytest.raises(dlm._RequestError, match="Failed to perform HTTP request"):
            _storage_request("GET", "https://down.example.org/f")
    assert route.call_count == 5


def test_download_one_statuses_and_login_page(tmp_path: Path) -> None:
    login = (DATA / "login.html").read_bytes()
    with respx.mock(assert_all_called=False) as router:
        router.get("https://osf.example.org/ok").mock(
            return_value=httpx.Response(200, content=b"a,b\n1,2\n")
        )
        router.get("https://osf.example.org/missing").mock(
            return_value=httpx.Response(404, content=b"nope")
        )
        router.get("https://osf.example.org/private").mock(
            return_value=httpx.Response(200, content=login)
        )
        router.get("https://osf.example.org/empty").mock(
            return_value=httpx.Response(200, content=b"")
        )
        assert _download_one("https://osf.example.org/ok", str(tmp_path / "ok.csv")) is None
        assert (tmp_path / "ok.csv").read_bytes() == b"a,b\n1,2\n"
        assert (
            _download_one("https://osf.example.org/missing", str(tmp_path / "m.csv"))
            == "HTTP 404 Not Found."
        )
        assert not (tmp_path / "m.csv").exists()
        err = _download_one("https://osf.example.org/private", str(tmp_path / "p.csv"))
        assert err == "not authorised (the OSF returned a sign-in page; see ?osf_pat)"
        assert not (tmp_path / "p.csv").exists()
        assert (
            _download_one("https://osf.example.org/empty", str(tmp_path / "e.csv"))
            == "empty response"
        )


def test_run_download_want_leaves_out_media_from_hosts_that_send_files_one_by_one() -> None:
    # metacheck #568
    names = ["a.R", "x.csv", "model.stan", "fig.png", "song.wav", "paper.pdf", "fig.png", "lib.R"]
    files = pd.DataFrame(
        {
            "file_name": names,
            "file_path": [*names[:7], "renv/library/lib.R"],
            "repo_url": ["https://zenodo.org/records/1"] * 6
            + ["https://github.com/a/b", "https://zenodo.org/records/1"],
        }
    )
    assert dlm._run_download_want(files) == [True, True, True, False, False, False, True, False]
    assert dlm._run_download_want(files.iloc[:0]) == []
    assert dlm._run_download_want(None) == []


def test_download_for_run_follows_the_option() -> None:
    assert dlm._download_for_run() is False
    with local_options({"metacheck.download_for_run": True}):
        assert dlm._download_for_run() is True
    with local_options({"metacheck.download_for_run": "yes"}):
        assert dlm._download_for_run() is False


def test_dataverse_guestbook_hint_names_a_guestbook_and_nothing_else() -> None:
    def answer(txt: str) -> httpx.Response:
        return httpx.Response(400, content=txt.encode())

    assert "guestbook form" in dlm._dataverse_guestbook_hint(
        answer(
            '{"status":"ERROR","message":"You may not download this file without the '
            'required Guestbook response for guestbookID 270."}'
        )
    )
    assert dlm._dataverse_guestbook_hint(answer('{"status":"ERROR","message":"Bad request"}')) == ""
    assert dlm._dataverse_guestbook_hint(httpx.Response(400)) == ""


def test_a_download_refused_for_a_guestbook_says_so(tmp_path: Path) -> None:
    url = "https://dataverse.example.org/api/access/datafile/1"
    body = b'{"status":"ERROR","message":"... required Guestbook response for guestbookID 1."}'
    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(return_value=httpx.Response(400, content=body))
        err = _download_one(url, str(tmp_path / "a.csv"))
        assert err is not None
        assert err.startswith("HTTP 400 Bad Request.")
        assert err.endswith(
            "(the depositor requires a guestbook form to be filled in before download)"
        )
        router.get(url).mock(return_value=httpx.Response(400, content=b"nope"))
        assert _download_one(url, str(tmp_path / "b.csv")) == "HTTP 400 Bad Request."
    assert not (tmp_path / "a.csv").exists()


def test_is_login_page(tmp_path: Path) -> None:
    assert _is_login_page(str(DATA / "login.html")) is True
    assert _is_login_page(str(DATA / "page.html")) is False
    assert _is_login_page(str(DATA / "binary.dat")) is False
    assert _is_login_page(str(tmp_path / "missing.html")) is False


@pytest.fixture
def osf_key_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """The OSF key check answers "accepted" and the file-server lookup leaves an address alone."""
    from metacheck.archives import osf_helpers

    monkeypatch.setattr(osf_helpers, "_osf_key_check", lambda key: True)
    monkeypatch.setattr(dlm, "_osf_file_server_url", lambda url, pat: url)


def test_auth_for_url_hosts(monkeypatch: pytest.MonkeyPatch, osf_key_ok: None) -> None:
    monkeypatch.setenv("OSF_PAT", "osf-token")
    spec = _auth_for_url({"method": "GET", "url": "https://osf.io/download/abcde/", "headers": {}})
    assert spec["headers"]["Authorization"] == "Bearer osf-token"
    assert "unrestricted_auth" not in spec
    monkeypatch.delenv("OSF_PAT")
    with local_options({"metacheck.osf.pat": None}):
        spec = _auth_for_url(
            {"method": "GET", "url": "https://osf.io/download/abcde/", "headers": {}}
        )
    assert "Authorization" not in spec["headers"]
    spec = _auth_for_url({"method": "GET", "url": "https://example.org/x", "headers": {"A": "b"}})
    assert spec == {"method": "GET", "url": "https://example.org/x", "headers": {"A": "b"}}
    spec = _auth_for_url({"method": "GET", "url": "https://data.4tu.nl/file/1", "headers": {}})
    assert spec["headers"]["User-Agent"] == "metacheck"
    spec = _auth_for_url(
        {"method": "GET", "url": "https://reshare.ukdataservice.ac.uk/1/x", "headers": {}}
    )
    assert spec["headers"]["User-Agent"] == "metacheck"


@pytest.mark.parametrize(
    "url",
    [
        "https://raw.githubusercontent.com/someone/osf.io/main/d.csv",
        "https://attacker.example/osf.io/data.csv",
        "https://osf.io.attacker.example/d.csv",
        "https://notosf.io/d.csv",
    ],
)
def test_the_osf_token_goes_to_osf_hosts_only(
    monkeypatch: pytest.MonkeyPatch, osf_key_ok: None, url: str
) -> None:
    monkeypatch.setenv("OSF_PAT", "osf-token")
    spec = _auth_for_url({"method": "GET", "url": url, "headers": {}})
    assert "Authorization" not in spec["headers"] and "unrestricted_auth" not in spec
    for host in ("osf.io", "files.osf.io", "files.de-1.osf.io", "api.osf.io"):
        spec = _auth_for_url({"method": "GET", "url": f"https://{host}/x", "headers": {}})
        assert spec["headers"]["Authorization"] == "Bearer osf-token"


def test_an_osf_download_address_goes_straight_to_the_file_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck.archives import osf_helpers

    monkeypatch.setenv("OSF_PAT", "osf-token")
    monkeypatch.setattr(osf_helpers, "_osf_key_check", lambda key: True)
    with respx.mock(assert_all_called=True) as router:
        route = router.get("https://osf.io/download/abcde/").mock(
            return_value=httpx.Response(
                302, headers={"Location": "https://files.de-1.osf.io/v1/resources/x/abcde"}
            )
        )
        spec = _auth_for_url(
            {"method": "GET", "url": "https://osf.io/download/abcde/", "headers": {}}
        )
    assert route.calls[0].request.headers["Authorization"] == "Bearer osf-token"
    assert spec["url"] == "https://files.de-1.osf.io/v1/resources/x/abcde"
    assert spec["headers"]["Authorization"] == "Bearer osf-token"
    # a redirect that leaves the OSF, no redirect, and a failed request leave the address alone
    dlm._OSF_FILE_SERVER_MEMO.clear()  # the address above is remembered now
    for response in (
        httpx.Response(302, headers={"Location": "https://cloud.example/blob?sig=1"}),
        httpx.Response(200, content=b"x"),
        httpx.Response(500),
    ):
        with respx.mock() as router:
            router.get("https://osf.io/download/abcde/").mock(return_value=response)
            assert (
                dlm._osf_file_server_url("https://osf.io/download/abcde/", "osf-token")
                == "https://osf.io/download/abcde/"
            )
    # the file servers and the API are not asked
    assert dlm._osf_file_server_url("https://files.osf.io/v1/x", "t") == "https://files.osf.io/v1/x"


def test_unrestricted_auth_keeps_token_across_redirect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OSF_PAT", "osf-token")
    seen: list[str | None] = []

    def storage(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, content=b"private bytes")

    with respx.mock(assert_all_called=False) as router:
        router.get("https://osf.io/download/abcde/").mock(
            return_value=httpx.Response(
                302, headers={"Location": "https://files.de-1.osf.io/v1/abcde"}
            )
        )
        router.get("https://files.de-1.osf.io/v1/abcde").mock(side_effect=storage)
        assert _download_one("https://osf.io/download/abcde/", str(tmp_path / "f.bin")) is None
    assert seen == ["Bearer osf-token"]
    assert (tmp_path / "f.bin").read_bytes() == b"private bytes"


def test_other_hosts_do_not_send_their_token_to_a_redirect_target(tmp_path: Path) -> None:
    # the other direction: only the OSF and Zenodo token travels (unrestricted_auth);
    # httpx drops an Authorization header when a redirect leaves the host
    seen: list[str | None] = []

    def storage(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, content=b"bytes")

    with respx.mock(assert_all_called=False) as router:
        router.get("https://data.example.org/file/1").mock(
            return_value=httpx.Response(302, headers={"Location": "https://cdn.example.net/f1"})
        )
        router.get("https://cdn.example.net/f1").mock(side_effect=storage)
        _storage_request(
            "GET",
            "https://data.example.org/file/1",
            {"Authorization": "token secret"},
            path=str(tmp_path / "f.bin"),
        )
    assert seen == [None]
    assert (tmp_path / "f.bin").read_bytes() == b"bytes"


# -- whole-repository zips over HTTP (respx) ---------------------------------------


def _zip_bytes(members: dict[str, bytes], top: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(top + name, data)
    return buf.getvalue()


def _cache_files(tmp_path: Path, paths: list[str]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "repo_url": ["https://github.com/o/r"] * len(paths),
            "file_name": [Path(p).name for p in paths],
            "file_path": paths,
            "file_url": ["u"] * len(paths),
            "file_location": pd.Series([None] * len(paths), dtype=object),
            ".cache_path": [str(tmp_path / "cache" / p) for p in paths],
        }
    )


def test_download_zip_to_cache_extracts_selected_rows(tmp_path: Path) -> None:
    data = _zip_bytes({"a.csv": b"1\n", "sub/b.R": b"x <- 1\n", "c.txt": b""}, top="o-r-sha/")
    files = _cache_files(tmp_path, ["a.csv", "sub/b.R", "missing.csv", "c.txt"])
    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.github.com/repos/o/r/zipball").mock(
            return_value=httpx.Response(200, content=data)
        )
        out = _download_zip_to_cache(
            files, [0, 1, 2, 3], "https://api.github.com/repos/o/r/zipball", strip_dir=True
        )
    cache = files[".cache_path"].tolist()
    # an empty member is an empty file, as the archive states (metacheck #575, item 5)
    assert out["file_location"].tolist() == [cache[0], cache[1], None, cache[3]]
    assert Path(cache[3]).read_bytes() == b""
    assert not Path(cache[2]).exists()  # not in the zip
    assert Path(out["file_location"].iloc[1]).read_bytes() == b"x <- 1\n"
    assert files["file_location"].isna().all()  # input untouched


def test_download_zip_to_cache_caps_and_failures(tmp_path: Path, messages: list[str]) -> None:
    data = _zip_bytes({"a.csv": bytes(range(256)) * 400})
    files = _cache_files(tmp_path, ["a.csv"])
    url = "https://zip.example.org/archive.zip"
    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(return_value=httpx.Response(200, content=data))
        out = _download_zip_to_cache(files, [0], url, max_bytes=10)
    assert out["file_location"].isna().all()
    assert (
        messages[-1]
        == f"Zip download failed ({url}): archive exceeded the 0 MB cap during download and was aborted"
    )

    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(return_value=httpx.Response(200, content=b"not a zip"))
        assert _download_zip_to_cache(files, [0], url)["file_location"].isna().all()

    reset = str(round(time.time()) + 30)
    limited = httpx.Response(
        429, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}
    )
    with respx.mock(assert_all_called=False) as router:
        route = router.get(url).mock(
            side_effect=[limited, httpx.Response(200, content=_zip_bytes({"a.csv": b"1\n"}))]
        )
        out = _download_zip_to_cache(files, [0], url)
    assert route.call_count == 2 and not pd.isna(out["file_location"].iloc[0])
    http._host_reset.clear()  # the reset it waited for would have passed (sleeping is off)
    with respx.mock(assert_all_called=False) as router:
        route = router.get(url).mock(return_value=limited)
        out = _download_zip_to_cache(files, [0], url, skip_on_api_limit=True)
    assert route.call_count == 1 and out["file_location"].isna().all()


def test_download_repo_files_github_zip_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    data = _zip_bytes({"README.md": b"# r\n", "code/run.R": b"1\n"}, top="o-r-abc123/")
    files = pd.DataFrame(
        {
            "repo_url": ["https://github.com/o/r"] * 2,
            "file_name": ["README.md", "run.R"],
            "file_path": ["README.md", "code/run.R"],
            "file_url": ["https://raw.example.org/README.md", "https://raw.example.org/code/run.R"],
            "file_size": [4.0, 2.0],
        }
    )
    _forbid_repo_head(monkeypatch)
    with respx.mock(assert_all_called=False) as router:
        router.head("https://api.github.com/repos/o/r/zipball").mock(
            return_value=httpx.Response(200)
        )
        router.get("https://api.github.com/repos/o/r/zipball").mock(
            return_value=httpx.Response(200, content=data)
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # no transport-size warnings expected
            dl = download_repo_files(files)
    assert dl["file_location"].notna().all()
    assert Path(dl["file_location"].iloc[1]).read_bytes() == b"1\n"
    assert dl.attrs["failed"].empty


def test_empty_and_null_input() -> None:
    assert download_repo_files(None) is None
    empty = pd.DataFrame({"repo_url": [], "file_url": []})
    assert download_repo_files(empty) is empty


def test_archive_member_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import metacheck.archives.zip_peek as zp

    calls: list[tuple[str, list[str]]] = []

    def fake_fetch(
        url: str, names: list[str], dest: str, verify: bool = True, **kw: Any
    ) -> pd.DataFrame:
        calls.append((url, list(names)))
        paths = []
        for n in names:
            p = Path(dest) / n
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
            paths.append(str(p))
        return pd.DataFrame(
            {"name": names, "path": paths, "size": [1.0] * len(names), "ok": [True] * len(names)}
        )

    monkeypatch.setattr(zp, "_zip_fetch_members", fake_fetch)
    files = pd.DataFrame(
        {
            "repo_url": ["https://osf.io/abcde"] * 3,
            "file_name": ["a.csv", "b.csv", "huge.csv"],
            "file_path": ["x.zip/a.csv", "x.zip/b.csv", "x.zip/huge.csv"],
            "file_url": [None, None, None],
            "file_size": [10.0, 20.0, 5e9],
            "archive_url": ["https://files.example.org/x.zip"] * 3,
            "archive_member": ["a.csv", "dir/b.csv", "huge.csv"],
        }
    )
    dl = download_repo_files(files)
    assert calls == [("https://files.example.org/x.zip", ["a.csv", "dir/b.csv"])]
    assert dl["file_location"].notna().tolist() == [True, True, False]
    loc = dl["file_location"].iloc[0].replace(os.sep, "/")
    assert "/.archive_members/files.example.org_x.zip.contents/" in loc
    assert dl.attrs["oversize_skipped"]["file_name"].tolist() == ["huge.csv"]


def test_archive_members_may_take_the_whole_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # metacheck #471 / d52b3fd: the budget, the archive's own size from repo_check's
    # listing and where the archive is kept go to the member fetch; Dryad counts
    # requests only, every other host weighs requests against bytes
    import metacheck.archives.zip_peek as zp

    seen: list[dict[str, Any]] = []

    def fake_fetch(url: str, names: list[str], dest: str, **kw: Any) -> pd.DataFrame:
        seen.append({"url": url, "dest": dest, **kw})
        return pd.DataFrame(
            {"name": names, "path": [None] * len(names), "size": [1.0] * len(names),
             "ok": [False] * len(names), "error": ["x"] * len(names)}
        )  # fmt: skip

    monkeypatch.setattr(zp, "_zip_fetch_members", fake_fetch)
    for arc in ("https://datadryad.org/api/v2/files/9/download", "https://zenodo.org/x.zip"):
        files = pd.DataFrame(
            {
                "repo_url": ["https://example.org/repo-" + secrets.token_hex(4)],
                "file_name": ["a.csv"],
                "file_path": ["x.zip/a.csv"],
                "file_url": [None],
                "file_size": [10.0],
                "archive_url": [arc],
                "archive_member": ["a.csv"],
                "archive_size": [12345.0],
            }
        )
        download_repo_files(files, max_download_size=2)
    dryad, zenodo = seen
    assert dryad["request_bytes"] == math.inf and zenodo["request_bytes"] == 1048576
    # a whole copy may use what is left of the repository's budget after its 10-byte member (#698)
    assert dryad["max_whole_bytes"] == 2 * 1048576 - 10
    assert dryad["size"] == 12345.0
    # kept beside its members' folder, so a restarted run does not ask for it again
    assert dryad["dest"] == dryad["archive_path"] + ".contents"

    # the whole copy is a file like any other: held to max_file_size too (#699)
    seen.clear()
    for arc in ("https://datadryad.org/api/v2/files/9/download", "https://zenodo.org/x.zip"):
        files = pd.DataFrame(
            {
                "repo_url": ["https://example.org/repo-" + secrets.token_hex(4)],
                "file_name": ["a.csv"],
                "file_path": ["x.zip/a.csv"],
                "file_url": [None],
                "file_size": [10.0],
                "archive_url": [arc],
                "archive_member": ["a.csv"],
                "archive_size": [12345.0],
            }
        )
        download_repo_files(files, max_file_size=2, max_download_size=10)
    assert [s_["max_whole_bytes"] for s_ in seen] == [2 * 1048576, 2 * 1048576]


def test_dryad_archive_members_come_from_one_download(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in ("a.csv", "b.csv", "c.csv"):
            zf.writestr(name, f"{name}\n1,2\n")
        zf.writestr("big.bin", os.urandom(200_000), compress_type=zipfile.ZIP_STORED)
    data = buf.getvalue()
    arc = "https://datadryad.org/api/v2/files/" + secrets.token_hex(4) + "/download"
    calls: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range")
        calls.append(rng)
        if rng is None:
            return httpx.Response(200, content=data)
        a, b = (int(v) for v in rng.removeprefix("bytes=").split("-"))
        return httpx.Response(206, content=data[a : b + 1])

    files = pd.DataFrame(
        {
            "repo_url": ["https://datadryad.org/dataset/doi:10.5061/dryad." + secrets.token_hex(4)]
            * 3,
            "file_name": ["a.csv", "b.csv", "c.csv"],
            "file_path": ["all.zip/a.csv", "all.zip/b.csv", "all.zip/c.csv"],
            "file_url": [None] * 3,
            "file_size": [10.0] * 3,
            "archive_url": [arc] * 3,
            "archive_member": ["a.csv", "b.csv", "c.csv"],
            "archive_size": [float(len(data))] * 3,
        }
    )
    with respx.mock(assert_all_called=False) as router:
        router.route(url=arc).mock(side_effect=handler)
        dl = download_repo_files(files)
    # the listing (no HEAD: the size is known) and then the archive, once
    assert calls == [f"bytes={len(data) - 131072}-{len(data) - 1}", None]
    assert dl["file_location"].notna().all()
    assert Path(dl["file_location"].iloc[1]).read_bytes() == b"b.csv\n1,2\n"
    kept = Path(dl["file_location"].iloc[0]).parent
    assert kept.name.endswith(".zip.contents") or kept.name.endswith(".contents")
    assert Path(str(kept).removesuffix(".contents")).read_bytes() == data


# -- #429: archive-member failures are recorded --------------------------------


def _archive_member_files() -> pd.DataFrame:
    repo = "https://example.org/repo-test-" + secrets.token_hex(6)
    return pd.DataFrame(
        {
            "repo_url": [repo],
            "file_name": ["member.R"],
            "file_path": ["data/member.R"],
            "file_url": pd.Series([None], dtype="string"),
            "file_size": [100.0],
            "file_location": pd.Series([None], dtype="string"),
            "archive_url": [repo + "/archive.zip"],
            "archive_member": ["member.R"],
            "paper_id": ["p.1"],
        }
    )


def test_failed_archive_member_fetch_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    import metacheck.archives.zip_peek as zp

    def boom(url: str, names: list[str], dest: str, **kw: Any) -> Any:
        raise RuntimeError("simulated network failure")

    monkeypatch.setattr(zp, "_zip_fetch_members", boom)
    dl = download_repo_files(_archive_member_files())
    assert pd.isna(dl["file_location"].iloc[0])
    fa = dl.attrs["failed"]
    assert len(fa) == 1
    assert "simulated network failure" in fa["error"].iloc[0]
    assert fa["file_name"].tolist() == ["member.R"]
    assert fa["paper_id"].tolist() == ["p.1"]


def test_member_not_ok_is_recorded_with_its_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    import metacheck.archives.zip_peek as zp

    def not_ok(url: str, names: list[str], dest: str, **kw: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "name": names,
                "path": [None] * len(names),
                "size": [100.0] * len(names),
                "ok": [False] * len(names),
                "error": ["CRC32 mismatch (corrupt download)"] * len(names),
            }
        )

    monkeypatch.setattr(zp, "_zip_fetch_members", not_ok)
    dl = download_repo_files(_archive_member_files())
    assert pd.isna(dl["file_location"].iloc[0])
    fa = dl.attrs["failed"]
    assert len(fa) == 1
    assert "CRC32 mismatch" in fa["error"].iloc[0]


def test_member_fetched_fills_file_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import metacheck.archives.zip_peek as zp

    extracted = tmp_path / "member.R"
    extracted.write_text("ok\n")

    def ok(url: str, names: list[str], dest: str, **kw: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "name": names,
                "path": [str(extracted)] * len(names),
                "size": [100.0] * len(names),
                "ok": [True] * len(names),
                "error": [None] * len(names),
            }
        )

    monkeypatch.setattr(zp, "_zip_fetch_members", ok)
    dl = download_repo_files(_archive_member_files())
    assert dl["file_location"].iloc[0] == str(extracted)
    assert len(dl.attrs["failed"]) == 0


# -- #699: one choice of files per repository for the whole run ----------------


def test_omit_for_size_keeps_the_smallest_files_that_fit() -> None:
    from metacheck.archives.dataverse import _omit_for_size

    class Pb:
        def tick(self, *args: Any, **kwargs: Any) -> None:
            return None

    mb = 1024 * 1024
    size = [4 * mb, 1 * mb, 3 * mb, 2 * mb, math.nan, 30 * mb]
    name = ["d", "a", "c", "b", "unknown", "big"]
    exempt = [False, False, False, False, False, True]

    def omitted(max_file_size: float, max_download_size: float) -> list[str]:
        om = _omit_for_size(size, name, exempt, max_file_size, max_download_size, Pb())
        return [n for n, o in zip(name, om, strict=True) if o]

    # budget 6 MB: a (1) + b (2) + c (3) fit, d (4) does not
    assert omitted(10, 6) == ["d"]
    # budget 4.5 MB: a + b; the unknown size and the exempt zip are kept
    assert sorted(omitted(10, 4.5)) == ["c", "d"]
    # over max_file_size: left out whatever the budget; exempt and unknown sizes kept
    assert omitted(3.5, math.inf) == ["d"]


def test_a_long_path_is_shortened_below_the_repositorys_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Under a long folder, a path over the length limit had every folder name over 40
    # characters shortened, the repository's own folder included: the files of an archive went
    # to a second folder beside it, which the repository's budget (counting its own folder) did
    # not see. (The 250-character limit is Windows' only: set here as it is there.)
    from metacheck import utils
    from metacheck.archives.download import _archive_member_paths

    root = (tmp_path / ("d" * 40)).as_posix()
    # a limit that leaves 140 characters below the folder, whatever the length of the
    # temporary folder of the machine
    limit = len(os.path.abspath(root)) + 140
    monkeypatch.setattr(utils, "_MAX_PATH_CHARS", limit)
    with local_options({"metacheck.repo_cache.session_dir": root}):
        repo = "https://github.com/someone/a-repository-name-of-more-than-forty-characters"
        sub = _repo_cache_subdir(repo, cache=False).replace("\\", "/")
        assert len(Path(sub).name) > 40
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            arc, dest = _archive_member_paths(
                "https://raw.githubusercontent.com/someone/"
                + "x" * 60
                + "/main/archives/bundle.zip",
                repo,
                cache=False,
            )
        assert arc.replace("\\", "/").startswith(sub + "/")
        assert dest.replace("\\", "/").startswith(sub + "/")
        assert len(os.path.abspath(dest)) <= limit


def test_a_repository_over_max_files_per_repo_has_no_files_fetched_from_its_archives_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On Lakens/metacheck-download-test (41 files, max_files_per_repo = 20) the repository was
    # reported as "skipped entirely" while the scripts in its zip and tar were fetched: a call
    # given only the archive rows counted 2 files.
    import metacheck.archives.zip_peek as zp

    files = _archive_member_files()
    other = make_dl_files(tmp_path, sizes=(100, 100, 100))
    other["repo_url"] = files["repo_url"].iloc[0]
    other["archive_url"] = pd.Series([None] * 3, dtype="string")
    other["archive_member"] = pd.Series([None] * 3, dtype="string")
    other["paper_id"] = "p.1"
    listing = pd.concat([files, other[list(files.columns)]], ignore_index=True)
    called: list[bool] = []

    def refused(*args: Any, **kwargs: Any) -> Any:
        called.append(True)
        raise AssertionError("must not be called")

    monkeypatch.setattr(zp, "_zip_fetch_members", refused)
    with (
        pytest.warns(UserWarning, match="holds 4 files, exceeding the 3-file cap"),
        warnings.catch_warnings(),
    ):
        dl = download_repo_files(files, repo_listing=listing, max_files_per_repo=3)
    assert not called
    assert pd.isna(dl["file_location"].iloc[0])
    assert "more than max_files_per_repo (3)" in dl.attrs["limit_refused"].iloc[0]
    assert len(dl.attrs["gated"]) == 1

    # within the limit, the member is fetched as before
    monkeypatch.setattr(zp, "_zip_fetch_members", lambda *a, **k: called.append(True))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        download_repo_files(files, repo_listing=listing, max_files_per_repo=4)
    assert called


def test_one_choice_of_files_per_repository_holds_across_calls_in_any_order(
    tmp_path: Path,
) -> None:
    mb = 1024 * 1024
    files = make_dl_files(tmp_path, sizes=(3000, 3000, 3000, 500))
    files["file_name"] = ["d1.csv", "d2.csv", "d3.csv", "analysis.R"]
    files["file_path"] = ["x/" + n for n in files["file_name"]]
    # the three data files fit the budget, but not with the script as well
    budget = (files["file_size"].iloc[:3].sum() + 10) / mb
    folder = _repo_cache_subdir(files["repo_url"].iloc[0], cache=False)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        # data_check first, asking for the data files only: the script's place is kept, so the
        # largest data file is left out
        dl1 = download_repo_files(files.iloc[:3], max_download_size=budget, repo_listing=files)
        assert dl1["file_location"].isna().tolist() == [False, False, True]
        assert "budget for its repository" in dl1.attrs["limit_refused"].iloc[2]

        # code_check next: the script still fits
        dl2 = download_repo_files(files.iloc[[3]], max_download_size=budget, repo_listing=files)
        assert dl2["file_location"].notna().all()

        # asking again for everything adds nothing; the folder stays within the budget
        dl3 = download_repo_files(files, max_download_size=budget, repo_listing=files)
        assert pd.isna(dl3["file_location"].iloc[2])
        assert dlm._repo_disk_bytes(folder) <= budget * mb

        # without the listing, the first call took all three data files, and the script did
        # not fit afterwards
        files2 = make_dl_files(tmp_path, sizes=(3000, 3000, 3000, 500))
        files2["file_name"] = files["file_name"]
        files2["file_path"] = files["file_path"]
        dl4 = download_repo_files(files2.iloc[:3], max_download_size=budget)
        assert dl4["file_location"].notna().all()
        dl5 = download_repo_files(files2.iloc[[3]], max_download_size=budget)
        assert dl5["file_location"].isna().all()


def test_what_a_repositorys_folder_already_holds_counts_for_its_budget(tmp_path: Path) -> None:
    files = make_dl_files(tmp_path, sizes=(1000,))
    folder = Path(_repo_cache_subdir(files["repo_url"].iloc[0], cache=False))
    folder.mkdir(parents=True)
    (folder / "from_an_earlier_call.bin").write_bytes(bytes(5000))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(files, max_download_size=5500 / 1024**2)
    assert dl["file_location"].isna().all()
    dl = download_repo_files(files, max_download_size=7000 / 1024**2)
    assert dl["file_location"].notna().all()


def test_repo_disk_bytes_counts_an_archive_and_the_files_unpacked_from_it(
    tmp_path: Path,
) -> None:
    # both are on disk: osf.io/nugzb held 61 MB under a 50 MB budget when the files unpacked
    # from a 7.1 MB zip were left out
    (tmp_path / "a.zip").write_bytes(bytes(100))
    (tmp_path / "a.zip.contents" / "sub").mkdir(parents=True)
    (tmp_path / "a.zip.contents" / "sub" / "x.csv").write_bytes(bytes(1000))
    # members fetched one by one, without a copy of their archive, count
    (tmp_path / ".archive_members" / "b.zip.contents").mkdir(parents=True)
    (tmp_path / ".archive_members" / "b.zip.contents" / "y.csv").write_bytes(bytes(50))
    assert dlm._repo_disk_bytes(str(tmp_path)) == 1150
    assert dlm._repo_disk_bytes(str(tmp_path / "absent")) == 0


def test_files_of_unknown_size_together_stay_within_what_is_left_of_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dlm, "_remote_size", lambda *a, **k: math.nan, raising=False)
    files = make_dl_files(tmp_path, sizes=(3000, 3000))
    files["file_size"] = math.nan
    # each one alone fits the budget, both together do not
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(files, max_download_size=4000 / 1024**2)
    assert int(dl["file_location"].notna().sum()) == 1
    refused = [v for v in dl.attrs["limit_refused"].tolist() if not pd.isna(v)]
    assert len(refused) == 1 and "budget for its repository" in refused[0]


def test_budget_counted_counts_the_kinds_of_files_the_checks_download() -> None:
    names = [
        "a.R", "b.csv", "c.sav", "README.md", "codebook.pdf", "notes.txt", "run.iqdat",
        "out.spv", "report.html", "data.zip", "photo.png", "paper.pdf", "talk.mp4", "lib.R",
    ]  # fmt: skip
    listing = pd.DataFrame(
        {
            "repo_url": "r",
            "file_name": names,
            "file_path": [*names[:-1], "renv/library/lib.R"],
        }
    )
    assert dlm._budget_counted(listing) == [True] * 10 + [False] * 4
    assert dlm._budget_counted(listing.iloc[0:0]) == []


# -- Per-repository time limits, priority, session budget cache (#839, #890) --


def test_time_limits_are_read_from_their_options() -> None:
    with local_options({"metacheck.max_download_time": None, "metacheck.max_read_time": None}):
        assert dlm._download_time_limit() == 15 * 60
        assert dlm._read_time_limit() == 15 * 60
    with local_options({"metacheck.max_download_time": 2, "metacheck.max_read_time": 0.5}):
        assert dlm._download_time_limit() == 120
        assert dlm._read_time_limit() == 30
    with local_options(
        {"metacheck.max_download_time": math.inf, "metacheck.max_read_time": math.inf}
    ):
        assert dlm._download_time_limit() == math.inf
        assert dlm._read_time_limit() == math.inf
    # nonsense falls back to the default
    with local_options({"metacheck.max_download_time": "soon", "metacheck.max_read_time": -1}):
        assert dlm._download_time_limit() == 15 * 60
        assert dlm._read_time_limit() == 15 * 60


def test_files_are_left_out_once_repo_time_is_used_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    n_asked = [0]

    def slow_one(
        url: str,
        dest: str,
        skip_on_api_limit: bool = False,
        expected_bytes: float = math.nan,
    ) -> None:
        n_asked[0] += 1
        time.sleep(0.2)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        Path(dest).write_bytes(b"\x00")
        return None

    monkeypatch.setattr(dlm, "_download_one", slow_one)
    files = make_dl_files(tmp_path, sizes=(100, 100, 100))
    with (
        local_options({"metacheck.max_download_time": 0.05 / 60}),
        warnings.catch_warnings(),
    ):
        warnings.simplefilter("ignore")
        dl = download_repo_files(files, max_file_size=10, max_download_size=100)
    err_out = capsys.readouterr().err
    assert "2 files not downloaded, because the 0 minutes for downloading" in err_out
    assert n_asked[0] == 1
    assert int(dl["file_location"].notna().sum()) == 1
    refused = [v for v in dl.attrs["limit_refused"].tolist() if not pd.isna(v)]
    assert sum("metacheck.max_download_time" in v for v in refused) == 2
    assert len(dl.attrs["failed"]) == 0
    assert any("metacheck.max_download_time" in str(m) for m in dl.attrs["gated"]["message"])

    # no limit: every file is asked for
    n_asked[0] = 0
    files2 = make_dl_files(tmp_path, sizes=(100, 100, 100))
    with local_options({"metacheck.max_download_time": math.inf}):
        dl2 = download_repo_files(files2, max_file_size=10, max_download_size=100)
    assert n_asked[0] == 3
    assert int(dl2["file_location"].notna().sum()) == 3
    assert len(dl2.attrs["gated"]) == 0


def test_checks_of_one_run_share_repo_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    from metacheck.module import run_session

    n_asked = [0]

    def slow_one(
        url: str,
        dest: str,
        skip_on_api_limit: bool = False,
        expected_bytes: float = math.nan,
    ) -> None:
        n_asked[0] += 1
        time.sleep(0.2)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        Path(dest).write_bytes(b"\x00")
        return None

    monkeypatch.setattr(dlm, "_download_one", slow_one)
    files = make_dl_files(tmp_path, sizes=(100, 100))
    other = make_dl_files(tmp_path, sizes=(100,))
    with (
        local_options({"metacheck.max_download_time": 0.05 / 60}),
        warnings.catch_warnings(),
        run_session(),
    ):
        warnings.simplefilter("ignore")
        dl1 = download_repo_files(files.iloc[[0]], max_file_size=10, max_download_size=100)
        # the second call of the run finds the repository's time used up
        dl2 = download_repo_files(files.iloc[[1]], max_file_size=10, max_download_size=100)
        # another repository has its own time
        dl3 = download_repo_files(other, max_file_size=10, max_download_size=100)
    assert pd.notna(dl1["file_location"].iloc[0])
    assert pd.isna(dl2["file_location"].iloc[0])
    assert "metacheck.max_download_time" in str(dl2.attrs["limit_refused"].iloc[0])
    assert pd.notna(dl3["file_location"].iloc[0])
    assert n_asked[0] == 2


def test_report_module_run_shares_download_clock_without_outer_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct report_module_run() must enter run_session() so modules share the download clock."""
    from metacheck.module import module
    from metacheck.papers.io import test_paper
    from metacheck.report.report import report_module_run

    n_asked = [0]

    def slow_one(
        url: str,
        dest: str,
        skip_on_api_limit: bool = False,
        expected_bytes: float = math.nan,
    ) -> None:
        n_asked[0] += 1
        time.sleep(0.2)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        Path(dest).write_bytes(b"\x00")
        return None

    monkeypatch.setattr(dlm, "_download_one", slow_one)
    files = make_dl_files(tmp_path, sizes=(100, 100))
    dl_results: list[pd.DataFrame] = []

    @module(title="DL1", description="First downloader")
    def dl_mod_one(paper: Any) -> dict[str, Any]:
        dl_results.append(
            download_repo_files(files.iloc[[0]], max_file_size=10, max_download_size=100)
        )
        return {"traffic_light": "green", "summary_text": "one"}

    @module(title="DL2", description="Second downloader")
    def dl_mod_two(paper: Any) -> dict[str, Any]:
        dl_results.append(
            download_repo_files(files.iloc[[1]], max_file_size=10, max_download_size=100)
        )
        return {"traffic_light": "green", "summary_text": "two"}

    with (
        local_options({"metacheck.max_download_time": 0.05 / 60}),
        warnings.catch_warnings(),
    ):
        warnings.simplefilter("ignore")
        report_module_run(test_paper(["x"]), [dl_mod_one, dl_mod_two])

    assert len(dl_results) == 2
    assert pd.notna(dl_results[0]["file_location"].iloc[0])
    assert pd.isna(dl_results[1]["file_location"].iloc[0])
    assert "metacheck.max_download_time" in str(dl_results[1].attrs["limit_refused"].iloc[0])
    assert n_asked[0] == 1


def test_many_files_are_fetched_in_priority_groups(
    monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    groups: list[list[str]] = []

    def fake_parallel(
        urls: list[str],
        dests: list[str],
        sizes: list[float],
        skip_on_api_limit: bool = False,
    ) -> list[None]:
        groups.append(list(urls))
        time.sleep(0.2)
        for d in dests:
            os.makedirs(os.path.dirname(d), exist_ok=True)
            Path(d).write_bytes(b"\x00")
        return [None] * len(urls)

    monkeypatch.setattr(dlm, "_download_many_parallel", fake_parallel)
    repo = "https://osf.io/tmlmt"
    names = [f"img{i:03d}.png" for i in range(1, 120)] + ["analysis.R"]
    urls = [f"https://osf.io/download/img{i:03d}/" for i in range(1, 120)] + [
        "https://osf.io/download/script/"
    ]
    files = pd.DataFrame(
        {
            "repo_url": repo,
            "file_name": names,
            "file_path": names,
            "file_url": urls,
            # the script is the largest, so by size alone it would be fetched last
            "file_size": [100.0] * 119 + [5000.0],
            "file_location": pd.Series([None] * 120, dtype="string"),
            "provider": "osfstorage",
        }
    )
    with (
        local_options({"metacheck.max_download_time": 0.05 / 60}),
        warnings.catch_warnings(),
    ):
        warnings.simplefilter("ignore")
        dl = download_repo_files(files, max_file_size=10, max_download_size=100)
    # one group of 50, then the time is used up
    assert len(groups) == 1
    assert len(groups[0]) == 50
    assert "https://osf.io/download/script/" in groups[0]
    assert int(dl["file_location"].notna().sum()) == 50
    script_loc = dl.loc[dl["file_name"] == "analysis.R", "file_location"].iloc[0]
    assert pd.notna(script_loc)
    refused = [v for v in dl.attrs["limit_refused"].tolist() if not pd.isna(v)]
    assert sum("metacheck.max_download_time" in v for v in refused) == 70


def test_download_priority_orders_code_and_docs_then_tables_then_rest() -> None:
    files = pd.DataFrame(
        {
            "repo_url": "https://example.org/prio",
            "file_name": [
                "photo.png",
                "data.csv",
                "analysis.R",
                "README.md",
                "codebook.xlsx",
                "movie.mp4",
            ],
            "file_path": [
                "stim/photo.png",
                "data/data.csv",
                "analysis.R",
                "README.md",
                "codebook.xlsx",
                "movie.mp4",
            ],
        }
    )
    assert dlm._download_priority(files) == [3, 2, 1, 1, 1, 3]
    assert dlm._download_priority(files.iloc[0:0]) == []


def test_hundreds_of_files_wanted_from_github_take_the_archive(
    monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    from metacheck.archives import github as gh

    def make_files(n: int, repo: str) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "repo_url": repo,
                "file_name": [f"f{i:04d}.csv" for i in range(1, n + 1)],
                "file_path": [f"data/f{i:04d}.csv" for i in range(1, n + 1)],
                "file_url": [
                    f"https://raw.githubusercontent.com/owner/repo/main/data/f{i:04d}.csv"
                    for i in range(1, n + 1)
                ],
                "file_size": [1024.0] * n,
                "file_location": pd.Series([None] * n, dtype="string"),
            }
        )

    def listing_of(files: pd.DataFrame) -> pd.DataFrame:
        extra = pd.DataFrame(
            {
                "repo_url": [files["repo_url"].iloc[0]],
                "file_name": ["big.bin"],
                "file_path": ["big.bin"],
                "file_url": ["https://raw.githubusercontent.com/owner/repo/main/big.bin"],
                "file_size": [50.0 * 1024 * 1024],
                "file_location": pd.Series([None], dtype="string"),
            }
        )
        return pd.concat([files, extra], ignore_index=True)

    archive_n = [0]
    one_n = [0]

    def fake_zip(
        files: pd.DataFrame,
        row_idx: list[int],
        *_: Any,
        **__: Any,
    ) -> pd.DataFrame:
        archive_n[0] += 1
        out = files.copy()
        for r in row_idx:
            out.loc[r, "file_location"] = out.loc[r, ".cache_path"]
        return out

    def fake_one(
        url: str,
        dest: str,
        skip_on_api_limit: bool = False,
        expected_bytes: float = math.nan,
    ) -> None:
        one_n[0] += 1
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        Path(dest).write_bytes(b"\x00")
        return None

    monkeypatch.setattr(gh, "github_repo", lambda repo: "owner/repo")
    monkeypatch.setattr(dlm, "_download_zip_to_cache", fake_zip)
    monkeypatch.setattr(dlm, "_download_one", fake_one)

    files501 = make_files(501, "https://github.com/owner/repo-many")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(
            files501,
            max_file_size=10,
            max_download_size=100,
            repo_listing=listing_of(files501),
        )
    assert archive_n[0] == 1
    assert one_n[0] == 0
    assert int(dl["file_location"].notna().sum()) == 501

    # 60 files wanted: one request each, as before
    files60 = make_files(60, "https://github.com/owner/repo-some")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl2 = download_repo_files(
            files60,
            max_file_size=10,
            max_download_size=100,
            repo_listing=listing_of(files60),
        )
    assert archive_n[0] == 1
    assert one_n[0] == 60
    assert int(dl2["file_location"].notna().sum()) == 60


def test_budget_is_not_worked_out_for_files_already_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = make_dl_files(tmp_path, sizes=(100, 100, 100))
    dl1 = download_repo_files(files, max_file_size=10, max_download_size=100)
    assert int(dl1["file_location"].notna().sum()) == 3

    def forbid_budget(*_: Any, **__: Any) -> None:
        raise AssertionError("the budget should not be worked out")

    monkeypatch.setattr(dlm, "_repo_budget", forbid_budget)
    dl2 = download_repo_files(
        files.iloc[1:3],
        max_file_size=10,
        max_download_size=100,
        repo_listing=files,
    )
    assert dl2["file_location"].tolist() == dl1["file_location"].iloc[1:3].tolist()
    assert len(dl2.attrs["gated"]) == 0


def test_budget_place_caches_within_run_session() -> None:
    from metacheck.module import run_session

    n = [0]

    def make() -> str:
        n[0] += 1
        return "a/place"

    assert dlm._budget_place("key", make) == "a/place"
    assert dlm._budget_place("key", make) == "a/place"
    assert n[0] == 2
    with run_session():
        assert dlm._budget_place("key", make) == "a/place"
        assert dlm._budget_place("key", make) == "a/place"
        assert dlm._budget_place("other", make) == "a/place"
    assert n[0] == 4
    # a place that cannot be used (None) is kept as well
    m = [0]
    with run_session():
        for _ in range(2):
            assert dlm._budget_place("gone", lambda: (m.__setitem__(0, m[0] + 1), None)[1]) is None
    assert m[0] == 1


def test_repo_budget_gives_same_budget_within_run_session(tmp_path: Path) -> None:
    from metacheck.module import run_session

    files = make_dl_files(tmp_path, sizes=(100, 200, 300))

    def budget_dict() -> dict[str, Any]:
        b = dlm._repo_budget(files["repo_url"].iloc[0], files, max_download_size=100)
        return {"cap": b.cap, "disk": b.disk, "reserve": b.reserve, "pick": set(b.pick)}

    before = budget_dict()
    assert before["reserve"] == float(files["file_size"].sum())
    download_repo_files(
        files.iloc[0:2], max_file_size=10, max_download_size=100, repo_listing=files
    )
    plain = budget_dict()
    assert plain["reserve"] == float(files["file_size"].iloc[2])
    assert plain["disk"] == float(files["file_size"].iloc[0:2].sum())
    with run_session():
        first = budget_dict()
        again = budget_dict()
    assert first == plain
    assert again == plain


def test_archive_members_not_fetched_for_lack_of_time_are_left_out_not_failed(
    monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    from metacheck.archives import zip_peek as zp

    def make_members() -> pd.DataFrame:
        repo = "https://example.org/repo-arch-" + secrets.token_hex(6)
        return pd.DataFrame(
            {
                "repo_url": [repo],
                "file_name": ["data.csv"],
                "file_path": ["data.csv"],
                "file_url": pd.Series([None], dtype="string"),
                "file_size": [100.0],
                "file_location": pd.Series([None], dtype="string"),
                "archive_url": [f"{repo}/archive.zip"],
                "archive_member": ["data.csv"],
                "paper_id": ["p.1"],
            }
        )

    def timed_out(url: str, names: list[str], dest: str, **_: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "name": names,
                "path": pd.Series([None] * len(names), dtype="string"),
                "size": [100.0] * len(names),
                "ok": [False] * len(names),
                "error": [dlm._DOWNLOAD_TIME_ERROR] * len(names),
            }
        )

    monkeypatch.setattr(zp, "_zip_fetch_members", timed_out)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(make_members())
    assert pd.isna(dl["file_location"].iloc[0])
    assert len(dl.attrs["failed"]) == 0
    assert "metacheck.max_download_time" in str(dl.attrs["limit_refused"].iloc[0])
    assert "1 file not downloaded" in str(dl.attrs["gated"]["message"].iloc[0])

    # with no time left, the archive is not asked for at all
    def forbid(*_: Any, **__: Any) -> None:
        raise AssertionError("the archive should not be asked for")

    monkeypatch.setattr(zp, "_zip_fetch_members", forbid)
    with (
        local_options({"metacheck.max_download_time": 0}),
        warnings.catch_warnings(),
    ):
        warnings.simplefilter("ignore")
        dl2 = download_repo_files(make_members())
    assert pd.isna(dl2["file_location"].iloc[0])
    assert len(dl2.attrs["failed"]) == 0
    assert "metacheck.max_download_time" in str(dl2.attrs["limit_refused"].iloc[0])


def test_members_of_large_archive_get_priority_with_time_limit(
    monkeypatch: pytest.MonkeyPatch, messages: list[str]
) -> None:
    from metacheck.archives import zip_peek as zp

    repo = "https://example.org/repo-prio-" + secrets.token_hex(6)
    names = [f"img{i:03d}.png" for i in range(1, 119)] + ["data.csv", "analysis.R"]
    files = pd.DataFrame(
        {
            "repo_url": repo,
            "file_name": names,
            "file_path": names,
            "file_url": pd.Series([None] * 120, dtype="string"),
            "file_size": [100.0] * 120,
            "file_location": pd.Series([None] * 120, dtype="string"),
            "archive_url": f"{repo}/archive.zip",
            "archive_member": names,
            "paper_id": "p.1",
        }
    )
    given: list[dict[str, Any]] = []

    def fake_fetch(
        url: str,
        names: list[str],
        dest: str,
        *,
        priority: list[int] | None = None,
        **_: Any,
    ) -> pd.DataFrame:
        given.append({"names": list(names), "priority": priority})
        os.makedirs(dest, exist_ok=True)
        paths: list[str] = []
        for nm in names:
            p = os.path.join(dest, nm)
            Path(p).write_bytes(b"\x00" * 100)
            paths.append(p)
        return pd.DataFrame(
            {
                "name": names,
                "path": pd.Series(paths, dtype="string"),
                "size": [100.0] * len(names),
                "ok": [True] * len(names),
                "error": pd.Series([None] * len(names), dtype="string"),
            }
        )

    monkeypatch.setattr(zp, "_zip_fetch_members", fake_fetch)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        dl = download_repo_files(files)
    assert len(given) == 1
    order_of = dict(zip(given[0]["names"], given[0]["priority"], strict=True))
    assert order_of["analysis.R"] == 1
    assert order_of["data.csv"] == 2
    assert {v for k, v in order_of.items() if k.endswith(".png")} == {3}
    assert int(dl["file_location"].notna().sum()) == 120

    # without a time limit, no order is given
    given.clear()
    files2 = files.copy()
    files2["repo_url"] = "https://example.org/repo-prio-" + secrets.token_hex(6)
    files2["archive_url"] = files2["repo_url"] + "/archive.zip"
    with (
        local_options({"metacheck.max_download_time": math.inf}),
        warnings.catch_warnings(),
    ):
        warnings.simplefilter("ignore")
        dl2 = download_repo_files(files2)
    assert len(given) == 1
    assert given[0]["priority"] is None
    assert int(dl2["file_location"].notna().sum()) == 120


def test_download_failed_reason() -> None:
    assert (
        dlm._download_failed_reason(
            "Failed to perform HTTP request.\nCaused by error in `curl::curl_fetch_disk()`:\n"
            "! Timeout was reached:"
        )
        == "Timeout was reached"
    )
    assert dlm._download_failed_reason("HTTP 404 Not Found") == "HTTP 404 Not Found"
    assert dlm._download_failed_reason(["! HTTP 429 Too Many Requests:", None, ""]) == [
        "HTTP 429 Too Many Requests",
        "no reason given",
        "no reason given",
    ]
