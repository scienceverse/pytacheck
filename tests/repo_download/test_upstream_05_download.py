"""metacheck 0.5 changes to download_repo_files() and the address encoding.

Port of the tests metacheck 0.4.4.40 to 0.5.2.26 added to test-repo-download.R and
test-url-encoding.R: a member the archive no longer holds, the archive of a whole repository
judged from its whole listing (GitHub, GitLab, Dryad), a Dryad dataset by any address taken as a
whole archive by .run_download_want(), a host that could not list every file, and
.url_encoded().
"""

from __future__ import annotations

import secrets
import shutil
import threading
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest
import respx

from metacheck.archives import download as dlm
from metacheck.archives import zip_peek as zp
from metacheck.archives.download import (
    _repo_cache_subdir,
    _repos_not_listed_text,
    _run_download_want,
    download_repo_files,
)
from metacheck.archives.zip_peek import _url_encoded
from metacheck.utils import local_options

MB = 1024.0**2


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


def test_a_member_the_archive_no_longer_holds_is_recorded_in_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # .zip_fetch_members() gives rows only for the names it finds in the archive; a listed
    # member that was no longer there was left out without any record
    repo = "https://example.org/repo-gone-" + secrets.token_hex(6)
    files = pd.DataFrame(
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

    def nothing(url: str, names: list[str], dest: str, **kw: Any) -> pd.DataFrame:
        cols = ("name", "path", "size", "ok", "error")
        return pd.DataFrame({c: [] for c in cols})

    monkeypatch.setattr(zp, "_zip_fetch_members", nothing)
    dl = download_repo_files(files)
    assert pd.isna(dl["file_location"].iloc[0])
    fa = dl.attrs["failed"]
    assert len(fa) == 1
    assert fa["file_name"].tolist() == ["member.R"]
    assert "not found in the archive" in fa["error"].iloc[0]


def _run(
    monkeypatch: pytest.MonkeyPatch, wanted: pd.DataFrame, listing: pd.DataFrame
) -> tuple[list[str], list[str]]:
    asked: list[str] = []
    msgs: list[str] = []

    def fake_zip(df: pd.DataFrame, row_idx: list[int], zip_url: str, **kw: Any) -> pd.DataFrame:
        asked.append(zip_url)
        return df

    def fail_one(url: str, dest: str, *a: Any, **kw: Any) -> str:
        return "not downloaded in this test"

    def fail_many(urls: list[str], dests: list[str], *a: Any, **kw: Any) -> list[str]:
        return ["not downloaded in this test"] * len(urls)

    def fail_capped(url: str, dest: str, *a: Any, **kw: Any) -> tuple[str, bool, int]:
        return ("not downloaded in this test", False, 0)

    monkeypatch.setattr(dlm, "_download_zip_to_cache", fake_zip)
    monkeypatch.setattr(dlm, "_download_one", fail_one)
    monkeypatch.setattr(dlm, "_download_many_parallel", fail_many)
    monkeypatch.setattr(dlm, "_download_capped", fail_capped)
    monkeypatch.setattr(dlm, "_message", lambda *parts: msgs.append("".join(map(str, parts))))
    shutil.rmtree(_repo_cache_subdir(listing["repo_url"].iloc[0]), ignore_errors=True)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        download_repo_files(wanted.reset_index(drop=True), repo_listing=listing)
    return asked, msgs


def _big(repo: str, base: str) -> pd.DataFrame:
    x = pd.DataFrame(
        {
            "repo_url": repo,
            "file_name": ["analysis.R", *[f"img{i:03d}.tif" for i in range(1, 500)]],
            "file_path": ["analysis.R", *[f"raw/img{i:03d}.tif" for i in range(1, 500)]],
            "file_size": [2000.0, *[900 * MB / 499] * 499],
        }
    )
    x["file_url"] = base + x["file_path"]
    return x


def test_the_archive_of_a_whole_repository_is_judged_from_its_whole_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # GitHub and GitLab: 1 small script wanted of 500 files (900 MB): the whole archive was
    # requested
    gh = _big(
        "https://github.com/lab/bigrepo-d11",
        "https://raw.githubusercontent.com/lab/bigrepo-d11/main/",
    )
    asked, msgs = _run(monkeypatch, gh.iloc[[0]], gh)
    assert asked == []
    assert "the archive holds 500 files (900 MB) for 1 wanted" in msgs[0]
    gl = _big(
        "https://gitlab.com/lab/bigrepo-d11", "https://gitlab.com/lab/bigrepo-d11/-/raw/main/"
    )
    asked, _ = _run(monkeypatch, gl.iloc[[0]], gl)
    assert asked == []
    # the whole repository wanted: its archive, as before
    small = gh.iloc[:20].copy()
    small["file_size"] = 2000.0
    asked, _ = _run(monkeypatch, small, small)
    assert asked == ["https://api.github.com/repos/lab/bigrepo-d11/zipball"]
    # most of a repository wanted: its archive
    asked, _ = _run(monkeypatch, small.iloc[:15], small)
    assert len(asked) == 1
    # a few files wanted of a small repository (under 5 MB): its archive, one request and not
    # one per file; one file alone is fetched by itself
    asked, _ = _run(monkeypatch, small.iloc[:3], small)
    assert asked == ["https://api.github.com/repos/lab/bigrepo-d11/zipball"]
    asked, _ = _run(monkeypatch, small.iloc[[0]], small)
    assert asked == []
    # the same few files of a repository over 5 MB: one by one
    mid = small.copy()
    mid.loc[19, "file_size"] = 6 * MB
    asked, _ = _run(monkeypatch, mid.iloc[:3], mid)
    assert asked == []

    # Dryad: 13 files wanted of a dataset of 1,000, which "dataset holds N files for M wanted"
    # was written for and could never say
    names = [f"s{i:02d}.R" for i in range(1, 14)] + [f"scan{i:03d}.nii" for i in range(1, 988)]
    dr = pd.DataFrame(
        {
            "repo_url": "https://doi.org/10.5061/dryad.d11test01",
            "file_name": names,
            "file_size": 2000.0,
        }
    )
    dr["file_path"] = dr["file_name"]
    dr["file_url"] = [f"https://datadryad.org/api/v2/files/{i}/download" for i in range(1, 1001)]
    asked, msgs = _run(monkeypatch, dr.iloc[:13], dr)
    assert asked == []
    assert "dataset holds 1000 files for 13 wanted" in msgs[0]


def test_run_download_want_keeps_every_file_of_a_dryad_dataset_by_any_address() -> None:
    files = pd.DataFrame(
        {
            "repo_url": [
                "https://doi.org/10.5061/dryad.abc123",
                "https://doi.org/10.5061/dryad.abc123",
                "https://osf.io/abcde",
            ],
            "file_name": ["fig.png", "a.R", "fig.png"],
            "file_path": ["fig.png", "a.R", "fig.png"],
        }
    )
    # its archive brings the picture anyway; the OSF sends each file alone
    assert _run_download_want(files) == [True, True, False]


def test_a_host_that_could_not_list_every_file_is_named() -> None:
    partial = pd.DataFrame(
        {
            "repo_url": ["https://doi.org/10.5061/dryad.x1"],
            "reason": ["listing incomplete"],
            "files_listed": [12],
        }
    )
    out = _repos_not_listed_text(partial, None, [])
    assert out["report"] is not None
    text = "\n".join(out["report"])
    assert "the host could not list every file (12 files listed)" in text
    assert "the host could not list every file" in out["summary"]


def test_url_encoded_encodes_an_address_that_already_holds_an_escape_and_keeps_the_escape() -> None:
    # utils::URLencode() returned an address untouched as soon as it held one escape, so this
    # address kept its spaces
    assert (
        _url_encoded("https://x.org/files/my data/100%25 done.csv")
        == "https://x.org/files/my%20data/100%25%20done.csv"
    )
    # every other address as utils::URLencode() gives it
    plain = [
        "https://osf.io/download/abc12/",
        "https://x.org/my data.csv",
        "https://x.org/a%20b.csv",
        "https://x.org/50% done.csv",
        "https://zenodo.org/api/records/1/files/t\u00e4st (1).csv/content",
        "https://api.osf.io/v2/nodes/abcde/files/?page[size]=100&filter[name]=a#f",
        'https://x.org/a"b<c>d{e}|f^g`h.csv',
        "http://[::1]/a b",
    ]
    assert _url_encoded(plain) == [
        "https://osf.io/download/abc12/",
        "https://x.org/my%20data.csv",
        "https://x.org/a%20b.csv",
        "https://x.org/50%25%20done.csv",
        "https://zenodo.org/api/records/1/files/t%C3%A4st%20(1).csv/content",
        "https://api.osf.io/v2/nodes/abcde/files/?page[size]=100&filter[name]=a#f",
        "https://x.org/a%22b%3Cc%3Ed%7Be%7D%7Cf%5Eg%60h.csv",
        "http://[::1]/a%20b",
    ]
    # a file on disk, None and no address at all are left as they are
    assert _url_encoded(["C:/local dir/my file.zip", None]) == ["C:/local dir/my file.zip", None]
    assert _url_encoded([]) == []
    # encoding twice changes nothing
    assert _url_encoded(_url_encoded(plain)) == _url_encoded(plain)


def test_two_github_repositories_behind_osf_projects_each_get_their_own_rows_and_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the rows of the second repository were read from the list of rows still wanted after the
    # first archive had shortened it (metacheck 0.5)
    def behind(osf: str, gh: str, prefix: str) -> pd.DataFrame:
        x = pd.DataFrame(
            {
                "repo_url": osf,
                "file_name": [f"{prefix}{i:02d}.R" for i in range(1, 61)],
                "file_size": 2000.0,
                "provider": "github",
                "osf_node": osf.rsplit("/", 1)[-1],
                "storage_size": 60 * 2000.0,
                "storage_n": 60,
            }
        )
        x["file_path"] = "code/" + x["file_name"]
        x["file_url"] = f"https://raw.githubusercontent.com/{gh}/main/" + x["file_path"]
        return x

    files = pd.concat(
        [
            behind("https://osf.io/gh1d1", "lab/first", "a"),
            behind("https://osf.io/gh2d1", "lab/second", "b"),
        ],
        ignore_index=True,
    )
    files["file_location"] = pd.Series([None] * len(files), dtype="string")
    for r in files["repo_url"].unique():
        shutil.rmtree(_repo_cache_subdir(r), ignore_errors=True)
    calls: list[dict[str, Any]] = []
    calls_lock = threading.Lock()
    deliver_all = True

    def fake_zip(
        df: pd.DataFrame,
        row_idx: list[int],
        zip_url: str,
        rel_paths: list[Any] | None = None,
        **kw: Any,
    ) -> pd.DataFrame:
        with calls_lock:
            calls.append({"url": zip_url, "rows": list(row_idx), "rel": rel_paths})
        got = row_idx if deliver_all else row_idx[:30]
        df.loc[got, "file_location"] = df.loc[got, ".cache_path"]
        return df

    monkeypatch.setattr(dlm, "_download_zip_to_cache", fake_zip)
    monkeypatch.setattr(dlm, "_download_one", lambda *a, **k: "not downloaded in this test")
    monkeypatch.setattr(
        dlm, "_download_many_parallel", lambda urls, *a, **k: ["not downloaded"] * len(urls)
    )
    monkeypatch.setattr(dlm, "_message", lambda *parts: None)
    paths = files["file_path"].tolist()
    first_url = "https://api.github.com/repos/lab/first/zipball/main"
    second_url = "https://api.github.com/repos/lab/second/zipball/main"
    # every archive delivers all its rows
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        download_repo_files(files.copy(), max_file_size=10, max_download_size=100)
    assert len(calls) == 2
    by_url = {c["url"]: c for c in calls}
    assert set(by_url) == {first_url, second_url}
    assert by_url[first_url]["rows"] == list(range(0, 60))
    assert by_url[first_url]["rel"] == paths[0:60]
    assert by_url[second_url]["rows"] == list(range(60, 120))
    assert by_url[second_url]["rel"] == paths[60:120]

    # each archive delivers half of its rows
    calls.clear()
    deliver_all = False
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        download_repo_files(files.copy(), max_file_size=10, max_download_size=100)
    assert len(calls) == 2
    by_url = {c["url"]: c for c in calls}
    assert set(by_url) == {first_url, second_url}
    assert by_url[first_url]["rows"] == list(range(0, 60))
    assert by_url[first_url]["rel"] == paths[0:60]
    assert by_url[second_url]["rows"] == list(range(60, 120))
    assert by_url[second_url]["rel"] == paths[60:120]


def test_download_zip_to_cache_gives_each_row_the_file_of_its_own_path_in_the_archive(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    import zipfile

    from metacheck.archives.download import _download_zip_to_cache

    z = tmp_path / "arc.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("top/a.csv", "a,b\n")
        zf.writestr("top/sub dir/b.R", "x <- 1\n")
        zf.writestr("top/c.txt", "c\n")
        zf.writestr("top/empty.txt", "")
    # metacheck reads it from a file:// address; httpx has no such scheme, so it is served
    url = "https://example.org/arc.zip"
    router = respx.mock(assert_all_called=False)
    router.get(url).mock(return_value=httpx.Response(200, content=z.read_bytes()))
    router.start()
    request.addfinalizer(router.stop)
    files = pd.DataFrame(
        {
            "repo_url": "r",
            "file_name": ["a.csv", "b.R", "empty.txt", "missing.csv", "a.csv", None],
            "file_path": ["a.csv", "sub dir\\b.R", "/empty.txt", "missing.csv", "a.csv", "c.txt"],
            "file_location": pd.Series([None] * 6, dtype="string"),
        }
    )
    out_names = ["a.csv", "sub/b.R", "empty.txt", "missing.csv", "a2.csv", "c.txt"]
    files[".cache_path"] = [str(tmp_path / "out" / n) for n in out_names]

    # the top folder of the archive left out, as for a GitHub archive
    out = _download_zip_to_cache(files.copy(), list(range(6)), url, strip_dir=True)
    loc = out["file_location"].tolist()
    expect = files[".cache_path"].tolist()
    expect[3] = None
    assert [None if pd.isna(v) else v for v in loc] == expect
    assert Path(loc[1]).read_text().strip() == "x <- 1"
    assert Path(loc[5]).read_text().strip() == "c"
    assert Path(loc[2]).stat().st_size == 0  # an empty member is an empty file

    # each row's path in the archive given apart from its file_path
    files[".cache_path"] = [str(tmp_path / "out2" / Path(n).name) for n in out_names]
    out = _download_zip_to_cache(
        files.copy(),
        list(range(6)),
        url,
        strip_dir=False,
        rel_paths=["top/a.csv", "top/sub dir/b.R", "top/empty.txt", "nope", "top/c.txt", None],
    )
    loc = out["file_location"].tolist()
    assert [pd.isna(v) for v in loc] == [False, False, False, True, False, True]
    assert Path(loc[4]).read_text().strip() == "c"
