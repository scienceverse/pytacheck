"""Tests for groups of similar files (port of ``test-similar-files.R``, #864)."""

from __future__ import annotations

import gzip
import random
import re
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as mc
from metacheck.archives import download as dl_mod
from metacheck.archives import similar_files as sf
from metacheck.archives import zenodo
from metacheck.archives import zip_peek as zp
from metacheck.codecheck.core import _code_expand_zip
from metacheck.module import module_run
from metacheck.utils import local_options


def _similar_listing(
    n: int = 12,
    ext: str = "edf.zip",
    size: float = 2e7,
    path: str = "",
) -> pd.DataFrame:
    nm = [f"p{i:02d}.{ext}" for i in range(1, n + 1)]
    return pd.DataFrame(
        {
            "repo_url": ["https://osf.io/abcde"] * n,
            "file_name": nm,
            "file_path": [f"{path}{x}" for x in nm],
            "file_size": [float(size)] * n,
            "file_url": [f"https://files.osf.io/{x}" for x in nm],
        }
    )


def _similar_zenodo(zenodo_url: Any, **_: Any) -> pd.DataFrame:
    urls = [zenodo_url] if isinstance(zenodo_url, str) else list(zenodo_url)
    files = [
        {
            "key": f"p{i:02d}.edf.zip",
            "size": 2e7,
            "links": {
                "self": f"https://zenodo.org/api/records/8640001/files/p{i:02d}.edf.zip/content"
            },
        }
        for i in range(1, 13)
    ] + [
        {
            "key": "analysis.R",
            "size": 2000,
            "links": {"self": "https://zenodo.org/api/records/8640001/files/analysis.R/content"},
        }
    ]
    return pd.DataFrame(
        {
            "zenodo_url": urls,
            "zenodo_id": ["8640001"] * len(urls),
            "title": ["Eye-tracking data"] * len(urls),
            "resource_type": ["dataset"] * len(urls),
            "resource_subtype": [None] * len(urls),
            "doi": ["10.5281/zenodo.8640001"] * len(urls),
            "license": ["cc-by-4.0"] * len(urls),
            "files": [files for _ in urls],
        }
    )


def _similar_zenodo_csv(zenodo_url: Any, **_: Any) -> pd.DataFrame:
    urls = [zenodo_url] if isinstance(zenodo_url, str) else list(zenodo_url)
    files = [
        {
            "key": f"p{i:02d}.csv",
            "size": 2000,
            "links": {"self": f"https://zenodo.org/api/records/8640002/files/p{i:02d}.csv/content"},
        }
        for i in range(1, 13)
    ]
    return pd.DataFrame(
        {
            "zenodo_url": urls,
            "zenodo_id": ["8640002"] * len(urls),
            "title": ["Reaction times"] * len(urls),
            "resource_type": ["dataset"] * len(urls),
            "resource_subtype": [None] * len(urls),
            "doi": ["10.5281/zenodo.8640002"] * len(urls),
            "license": ["cc-by-4.0"] * len(urls),
            "files": [files for _ in urls],
        }
    )


def _similar_zenodo_zip(zenodo_url: Any, **_: Any) -> pd.DataFrame:
    urls = [zenodo_url] if isinstance(zenodo_url, str) else list(zenodo_url)
    files = [
        {
            "key": f"p{i:02d}.csv.zip",
            "size": 2e6,
            "links": {
                "self": f"https://zenodo.org/api/records/8640003/files/p{i:02d}.csv.zip/content"
            },
        }
        for i in range(1, 21)
    ]
    return pd.DataFrame(
        {
            "zenodo_url": urls,
            "zenodo_id": ["8640003"] * len(urls),
            "title": ["Reaction times"] * len(urls),
            "resource_type": ["dataset"] * len(urls),
            "resource_subtype": [None] * len(urls),
            "doi": ["10.5281/zenodo.8640003"] * len(urls),
            "license": ["cc-by-4.0"] * len(urls),
            "files": [files for _ in urls],
        }
    )


def _similar_zenodo_gz(zenodo_url: Any, **_: Any) -> pd.DataFrame:
    urls = [zenodo_url] if isinstance(zenodo_url, str) else list(zenodo_url)
    files = [
        {
            "key": f"p{i:02d}.csv.gz",
            "size": 2000,
            "links": {
                "self": f"https://zenodo.org/api/records/8640004/files/p{i:02d}.csv.gz/content"
            },
        }
        for i in range(1, 13)
    ]
    return pd.DataFrame(
        {
            "zenodo_url": urls,
            "zenodo_id": ["8640004"] * len(urls),
            "title": ["Reaction times"] * len(urls),
            "resource_type": ["dataset"] * len(urls),
            "resource_subtype": [None] * len(urls),
            "doi": ["10.5281/zenodo.8640004"] * len(urls),
            "license": ["cc-by-4.0"] * len(urls),
            "files": [files for _ in urls],
        }
    )


def _write_similar_csv(
    directory: Path,
    cols: Callable[[int], list[str]],
    n: int = 12,
) -> list[str]:
    paths: list[str] = []
    for i in range(1, n + 1):
        p = directory / f"p{i:02d}.csv"
        df = pd.DataFrame({c: list(range(1, 6)) for c in cols(i)})
        df.to_csv(p, index=False)
        paths.append(str(p))
    return paths


def test_similar_groups_by_folder_extension_and_size() -> None:
    f = pd.concat(
        [_similar_listing(12, "edf.zip"), _similar_listing(12, "asc.zip")],
        ignore_index=True,
    )
    g = sf._similar_groups(f)
    # the extension before ".zip" makes two groups
    assert len(set(g)) == 2
    assert all(x is not None for x in g)

    # fewer than 10 files: no group
    assert all(x is None for x in sf._similar_groups(_similar_listing(9)))

    # a file far from the median size is left out of the group
    f = _similar_listing(12)
    f.loc[0, "file_size"] = 1e9
    g = sf._similar_groups(f)
    assert g[0] is None
    assert all(x is not None for x in g[1:])

    # another top folder is another group
    f = pd.concat(
        [_similar_listing(12, path="s1/"), _similar_listing(12, path="s2/")],
        ignore_index=True,
    )
    assert len(set(sf._similar_groups(f))) == 2

    # a file with no extension is never grouped
    f = _similar_listing(12)
    f["file_name"] = [re.sub(r"\..*$", "", nm) for nm in f["file_name"]]
    assert all(x is None for x in sf._similar_groups(f))


def test_similar_groups_splits_on_recurring_name_words() -> None:
    # two kinds of table side by side (as in tzfsq_v4)
    f = _similar_listing(24, "csv")
    names = [f"set{i:02d}_optimal.csv" for i in range(1, 13)] + [
        f"set{i:02d}_error_util.csv" for i in range(1, 13)
    ]
    f["file_name"] = names
    f["file_path"] = names
    g = sf._similar_groups(f)
    assert len(set(g)) == 2
    assert len(set(g[:12])) == 1

    # a participant code in each name does not split the group
    rng = random.Random(1)
    alphabet = "abcdef0123456789"
    codes = ["".join(rng.choices(alphabet, k=24)) for _ in range(24)]
    f["file_name"] = [f"participant{c}.csv" for c in codes]
    f["file_path"] = f["file_name"]
    assert len(set(sf._similar_groups(f))) == 1
    assert sf._similar_name_words(["subject-001.csv", "subject-002.csv", "notes.csv"]) == [
        "subject",
        "subject",
        "",
    ]

    # a word of 2 letters standing on its own still splits
    w = sf._similar_name_words(
        [f"s{i:02d}_rt.csv" for i in range(1, 7)] + [f"s{i:02d}_acc.csv" for i in range(1, 7)]
    )
    assert len(set(w)) == 2


def test_similar_sample_adds_first_file_of_subfolders() -> None:
    paths = [f"top/a/p{i:02d}.csv" for i in range(1, 7)] + [
        f"top/b/p{i:02d}.csv" for i in range(1, 7)
    ]
    s = sf._similar_sample(list(range(12)), paths)
    # 0-based first (0), middle (5, matching R round(6.5) == 6 -> 0-based 5),
    # last (11), and first of subfolder b (6)
    assert set(s) == {0, 5, 6, 11}

    paths30 = [f"top/s{i:02d}/p.csv" for i in range(1, 31)]
    assert len(sf._similar_sample(list(range(30)), paths30)) <= 13


def test_similar_sample_opens_first_middle_last_by_path() -> None:
    # Matches R: .similar_sample(1:12, sprintf("p%02d", 12:1)) == c(12L, 7L, 1L)
    # In 0-based indices: 11, 6, 0 (p01 is at 11, p06 is at 6, p12 is at 0)
    assert sf._similar_sample(list(range(12)), [f"p{i:02d}" for i in range(12, 0, -1)]) == [
        11,
        6,
        0,
    ]
    assert sf._similar_sample([0, 1], ["a", "b"]) == [0, 1]


def test_similar_plan_samples_subfolders_when_top_folder_disagrees() -> None:
    f = pd.concat(
        [_similar_listing(12, "csv", path="fits/a/"), _similar_listing(12, "csv", path="fits/b/")],
        ignore_index=True,
    )
    opened: list[int] = []

    def read_sigs(idx: list[int]) -> list[str]:
        opened.extend(idx)
        return ["A" if "/a/" in str(f.loc[i, "file_path"]) else "B" for i in idx]

    like = sf._similar_plan(f, list(range(len(f))), read_sigs)
    # 3 for the top folder (plus subfolder picks), none opened twice
    assert len(opened) == len(set(opened))
    assert len(opened) <= 10
    assert sum(x is not None for x in like) == 24 - len(opened)
    assert all("/a/" in str(f.loc[lk, "file_path"]) for lk in like[:12] if lk is not None)
    assert all("/b/" in str(f.loc[lk, "file_path"]) for lk in like[12:24] if lk is not None)

    # a subfolder whose files disagree is opened whole
    def read_sigs_disagree(idx: list[int]) -> list[str]:
        return ["A" if "/a/" in str(f.loc[i, "file_path"]) else f"B{i}" for i in idx]

    like2 = sf._similar_plan(f, list(range(len(f))), read_sigs_disagree)
    assert all(x is None for x in like2[12:24])
    assert sum(x is not None for x in like2[:12]) > 0


def test_zip_sample_similar_trusts_sample_only_when_it_agrees() -> None:
    f = _similar_listing(12)
    opened: list[int] = []

    def default_inside(i: int) -> list[str]:
        return [re.sub(r"\.zip$", "", str(f.loc[i, "file_name"]))]

    inside: list[Callable[[int], list[str]]] = [default_inside]

    def peek(i: int) -> pd.DataFrame:
        opened.append(i)
        names = inside[0](i)
        return pd.DataFrame({"name": names, "size": [1e8] * len(names)})

    s = sf._zip_sample_similar(f, list(range(len(f))), f["file_url"].tolist(), peek)
    assert sorted(opened) == [0, 5, 11]
    assert sum(x is not None for x in s) == 9
    assert all(x == f.loc[0, "file_url"] for x in s if x is not None)
    assert all(s[i] is None for i in (0, 5, 11))

    # a sampled zip that holds code: no file of the group is taken from the sample
    inside[0] = lambda i: ["p06.edf", "analysis.R"] if i == 5 else default_inside(i)
    assert all(
        x is None
        for x in sf._zip_sample_similar(f, list(range(len(f))), f["file_url"].tolist(), peek)
    )

    # a different number of files, or another extension
    inside[0] = lambda i: ["p12.edf", "p12b.edf"] if i == 11 else default_inside(i)
    assert all(
        x is None
        for x in sf._zip_sample_similar(f, list(range(len(f))), f["file_url"].tolist(), peek)
    )

    inside[0] = lambda i: ["p01.csv"] if i == 0 else default_inside(i)
    assert all(
        x is None
        for x in sf._zip_sample_similar(f, list(range(len(f))), f["file_url"].tolist(), peek)
    )

    # a sampled zip that could not be read
    def peek_fail(i: int) -> pd.DataFrame | None:
        if i == 5:
            return None
        return pd.DataFrame(
            {"name": [re.sub(r"\.zip$", "", str(f.loc[i, "file_name"]))], "size": [1.0]}
        )

    assert all(
        x is None
        for x in sf._zip_sample_similar(f, list(range(len(f))), f["file_url"].tolist(), peek_fail)
    )


def test_repo_check_opens_3_of_12_similar_zips_and_lists_others_as_their_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peeked: list[str] = []
    code_in_middle = [False]

    def fake_zip_peek(url: str, **_: Any) -> pd.DataFrame:
        peeked.append(url)
        base = url.rsplit("/", 2)[-2]
        nm = [re.sub(r"\.zip$", "", base)]
        if code_in_middle[0] and "p06" in url:
            nm.append("plot.R")
        return pd.DataFrame({"name": nm, "size": [1e8] * len(nm)})

    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: True)
    monkeypatch.setattr(zenodo, "zenodo_info", _similar_zenodo)
    monkeypatch.setattr(zp, "zip_peek", fake_zip_peek)
    zp._ZIP_PEEK_CACHE.clear()

    paper = mc.test_paper(["The data are at https://doi.org/10.5281/zenodo.8640001"])
    mo = module_run(paper, "repo_check", references=False)
    tbl = mo["table"]
    assert len(set(peeked)) == 3
    # the 3 sampled zips are replaced by their files
    assert set(tbl.loc[tbl["archive_url"].notna(), "file_name"].tolist()) == {
        "p01.edf",
        "p06.edf",
        "p12.edf",
    }
    # the 9 others stay one row each, named after the sampled zip they are like
    sim = tbl[tbl["similar_to"].notna()]
    assert len(sim) == 9
    assert all("p01.edf.zip" in str(u) for u in sim["similar_to"])
    assert all(t == "data" for t in sim["data_type"])
    assert all(k == "data" for k in sim["file_kind"])
    assert mo["summary_table"]["files_zip"].iloc[0] == 0
    assert any("ZIP Files Not Opened" in str(x) for x in mo["report"])
    assert "9 ZIP files were not opened" in mo["summary_text"]

    # a sampled zip that also holds code: every zip is opened, as before
    peeked.clear()
    code_in_middle[0] = True
    zp._ZIP_PEEK_CACHE.clear()
    mo2 = module_run(paper, "repo_check", references=False)
    assert len(set(peeked)) == 12
    assert "similar_to" not in mo2["table"].columns
    assert "not opened" not in mo2["summary_text"]


def test_option_sample_similar_false_opens_every_zip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peeked: list[str] = []

    def fake_zip_peek(url: str, **_: Any) -> pd.DataFrame:
        peeked.append(url)
        base = url.rsplit("/", 2)[-2]
        return pd.DataFrame({"name": [re.sub(r"\.zip$", "", base)], "size": [1e8]})

    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: True)
    monkeypatch.setattr(zenodo, "zenodo_info", _similar_zenodo)
    monkeypatch.setattr(zp, "zip_peek", fake_zip_peek)
    zp._ZIP_PEEK_CACHE.clear()

    paper = mc.test_paper(["The data are at https://doi.org/10.5281/zenodo.8640001"])
    with local_options({"metacheck.sample_similar": False}):
        mo = module_run(paper, "repo_check", references=False)
    assert len(set(peeked)) == 12
    assert "similar_to" not in mo["table"].columns


def test_data_sample_similar_reads_3_of_12_and_trusts_when_columns_agree(
    tmp_path: Path,
) -> None:
    d1 = tmp_path / "same"
    d1.mkdir()
    paths = _write_similar_csv(d1, lambda _: ["id", "rt", "acc"])
    f = _similar_listing(12, "csv", size=2000)
    fetched: list[int] = []

    def fetch(idx: list[int]) -> list[str]:
        fetched.extend(idx)
        return [paths[i] for i in idx]

    s = sf._data_sample_similar(f, list(range(len(f))), fetch)
    assert sorted(fetched) == [0, 5, 11]
    assert sum(x is not None for x in s["similar_to"]) == 9
    assert all(x == f.loc[0, "file_url"] for x in s["similar_to"] if x is not None)
    assert [s["location"][i] for i in (0, 5, 11)] == [paths[i] for i in (0, 5, 11)]

    # other columns in one sampled file: none is taken from the sample
    d2 = tmp_path / "diff"
    d2.mkdir()
    paths2 = _write_similar_csv(d2, lambda i: ["id", "rt"] if i == 12 else ["id", "rt", "acc"])
    s2 = sf._data_sample_similar(f, list(range(len(f))), lambda idx: [paths2[i] for i in idx])
    assert all(x is None for x in s2["similar_to"])

    # a sampled file that could not be downloaded
    s3 = sf._data_sample_similar(
        f,
        list(range(len(f))),
        lambda idx: [None if i == 5 else paths[i] for i in idx],
    )
    assert all(x is None for x in s3["similar_to"])


def test_data_check_downloads_and_reads_3_of_12_similar_csvs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d1 = tmp_path / "csv_same"
    d1.mkdir()
    _write_similar_csv(d1, lambda _: ["id", "rt", "acc"])
    loc_dir = [d1]
    downloaded: list[str] = []

    def fake_dl(files: pd.DataFrame, **_: Any) -> pd.DataFrame:
        out = files.copy()
        downloaded.extend(out["file_name"].tolist())
        out["file_location"] = [str(loc_dir[0] / nm) for nm in out["file_name"]]
        return out

    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: True)
    monkeypatch.setattr(zenodo, "zenodo_info", _similar_zenodo_csv)
    monkeypatch.setattr(dl_mod, "download_repo_files", fake_dl)

    paper = mc.test_paper(["The data are at https://doi.org/10.5281/zenodo.8640002"])
    mo = module_run(paper, "data_check")
    assert set(downloaded) == {"p01.csv", "p06.csv", "p12.csv"}
    assert mo["structure"]["similar_to"].notna().sum() == 9
    assert "9 data files were not read" in mo["summary_text"]
    assert "could not be read because" not in mo["summary_text"]
    assert set(mo["table"]["source_file"].dropna().unique()) == {"p01.csv", "p06.csv", "p12.csv"}

    # every file is downloaded when the sampled files differ; of a larger group on disk with the
    # same columns 3 are read in full, and so is the one that differs
    monkeypatch.setattr("metacheck.modules.data_check._FEW_FILES", 10)
    downloaded.clear()
    d2 = tmp_path / "csv_diff"
    d2.mkdir()
    _write_similar_csv(d2, lambda i: ["id", "rt"] if i == 6 else ["id", "rt", "acc"])
    loc_dir[0] = d2
    mo2 = module_run(paper, "data_check")
    assert len(set(downloaded)) == 12
    assert mo2["structure"]["similar_to"].notna().sum() == 8
    assert set(mo2["table"]["source_file"]) == {"p01.csv", "p06.csv", "p07.csv", "p12.csv"}


def _participant_folders(directory: Path) -> pd.DataFrame:
    """12 participants in a folder each, with a table of trials and a table of ratings."""
    for i in range(1, 13):
        folder = directory / f"p{i:02d}"
        folder.mkdir(parents=True)
        trials = pd.DataFrame({"id": i, "rt": range(1, 6), "acc": 1})
        trials.to_csv(folder / "trials.csv", index=False)
        ratings = pd.DataFrame({"id": i, "item": range(1, 6), "answer": 3})
        ratings.to_csv(folder / ("ratings.csv" if i <= 9 else "other.csv"), index=False)
    rel = sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*.csv"))
    return pd.DataFrame(
        {
            "file_name": [p.rsplit("/", 1)[-1] for p in rel],
            "file_path": rel,
            "file_location": [str(directory / p) for p in rel],
            "file_url": pd.Series([None] * len(rel), dtype="string"),
        }
    )


def test_of_many_files_on_disk_with_the_same_columns_3_are_read_in_full(tmp_path: Path) -> None:
    files = _participant_folders(tmp_path)
    is_trials = files["file_name"] == "trials.csv"
    like = pd.Series(sf._data_similar_on_disk(files, range(len(files))), dtype="string")
    # the tables of trials: the first, middle and last are read
    read = files.loc[is_trials & like.isna(), "file_path"].tolist()
    assert read == ["p01/trials.csv", "p06/trials.csv", "p12/trials.csv"]
    assert set(like[is_trials].dropna()) == {"p01/trials.csv"}
    # the 12 tables of ratings have the same columns too, whatever their names
    assert like[~is_trials].isna().sum() == 3
    # fewer than 10 alike: all are read
    trial_rows = [i for i, t in enumerate(is_trials) if t]
    assert sf._data_similar_on_disk(files, trial_rows[:9]) == [None] * len(files)
    # a file of another size is read
    big = pd.DataFrame({"id": 1, "rt": range(1, 5001), "acc": 1})
    big.to_csv(tmp_path / "p01" / "trials.csv", index=False)
    like = pd.Series(sf._data_similar_on_disk(files, trial_rows), dtype="string")
    assert like[is_trials].isna().sum() == 4


def test_data_similar_on_disk_sums_only_filtered_group_sizes(tmp_path: Path) -> None:
    """A single size outlier must not inflate the group's byte sum and force sampling on small CSVs."""
    files = _participant_folders(tmp_path)
    files = files[files["file_name"] == "trials.csv"].reset_index(drop=True)
    # Add a 13th file with identical columns whose size far exceeds both the median and all_bytes.
    outlier_dir = tmp_path / "p13"
    outlier_dir.mkdir()
    outlier_path = outlier_dir / "trials.csv"
    pd.DataFrame({"id": 13, "rt": range(1, 7001), "acc": 1}).to_csv(outlier_path, index=False)
    assert outlier_path.stat().st_size > 50_000
    extra = pd.DataFrame(
        {
            "file_name": ["trials.csv"],
            "file_path": ["p13/trials.csv"],
            "file_location": [str(outlier_path)],
            "file_url": pd.Series([None], dtype="string"),
        }
    )
    all_files = pd.concat([files, extra], ignore_index=True)

    # The 12 small files stay under all_bytes=50_000 once the outlier is excluded,
    # so all 13 files must be read in full rather than sampling 3 of the 12.
    small_total = sum(Path(p).stat().st_size for p in files["file_location"])
    assert small_total < 50_000 < outlier_path.stat().st_size
    like = sf._data_similar_on_disk(all_files, range(len(all_files)), all_of=30, all_bytes=50_000)
    assert like == [None] * len(all_files)

    # When the 12 small files themselves exceed all_bytes, they are sampled while the outlier is read.
    sampled = sf._data_similar_on_disk(
        all_files, range(len(all_files)), all_of=30, all_bytes=small_total - 1
    )
    assert sum(x is not None for x in sampled) == 9
    assert sampled[-1] is None


def test_files_on_disk_are_sampled_per_paper_and_repository(tmp_path: Path) -> None:
    files = _participant_folders(tmp_path)
    files = files[files["file_name"] == "trials.csv"].reset_index(drop=True)
    files["repo_url"] = "https://osf.io/abcde"
    # two papers that share a repository: each keeps the files that are read for it
    both = pd.concat([files.assign(paper_id="a"), files.assign(paper_id="b")], ignore_index=True)
    like = sf._data_similar_on_disk(both, range(len(both)))
    assert [sum(x is None for x in like[:12]), sum(x is None for x in like[12:])] == [3, 3]
    # and 6 files in each of two repositories are not 12 that are alike
    files["repo_url"] = ["https://osf.io/abcde"] * 6 + ["https://osf.io/fghij"] * 6
    assert sf._data_similar_on_disk(files, range(len(files))) == [None] * len(files)
    # the address of the file read is its URL when it has one
    files["repo_url"] = "https://osf.io/abcde"
    files["file_url"] = [f"https://osf.io/download/{i}" for i in range(12)]
    like = sf._data_similar_on_disk(files, range(len(files)))
    assert {x for x in like if x is not None} == {"https://osf.io/download/0"}


def test_data_check_reads_3_of_many_like_files_of_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _participant_folders(tmp_path)
    paper = mc.test_paper(["x"])
    # a few small files are all read
    mo = module_run(paper, "data_check", local_path=str(tmp_path), local_only=True)
    assert "similar_to" not in mo["structure"].columns
    assert "not read in full" not in mo["summary_text"]
    monkeypatch.setattr("metacheck.modules.data_check._FEW_FILES", 10)
    mo = module_run(paper, "data_check", local_path=str(tmp_path), local_only=True)
    assert mo["structure"]["similar_to"].notna().sum() == 18
    assert "18 data files were not read in full. They belong to 2 groups of" in mo["summary_text"]
    assert "could not be read" not in mo["summary_text"]
    report = [str(x) for x in mo["report"]]
    assert any("Not every file was read in full: 18 files belong" in x for x in report)
    # every file is read with the option off
    with local_options({"metacheck.sample_similar": False}):
        mo = module_run(paper, "data_check", local_path=str(tmp_path), local_only=True)
    assert "similar_to" not in mo["structure"].columns
    assert len(mo["table"].drop_duplicates(["source_file", "column_name"])) >= 6
    assert "not read in full" not in mo["summary_text"]


def test_data_check_downloads_3_of_similar_zips_and_gz(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zp._ZIP_PEEK_CACHE.clear()
    loc_dir = [tmp_path / "zips1"]
    loc_dir[0].mkdir()
    downloaded: list[str] = []
    cols_fn: list[Callable[[str], list[str]]] = [lambda _nm: ["id", "rt", "acc"]]

    def write_csv_bytes(nm: str) -> bytes:
        cl = cols_fn[0](nm)
        df = pd.DataFrame({c: list(range(1, 6)) for c in cl})
        return df.to_csv(index=False).encode("utf-8")

    def fake_zip_peek(url: str, **_: Any) -> pd.DataFrame:
        base = url.rsplit("/", 2)[-2]
        return pd.DataFrame({"name": [re.sub(r"\.zip$", "", base)], "size": [1000.0]})

    def fake_dl(files: pd.DataFrame, **_: Any) -> pd.DataFrame:
        out = files.copy()
        downloaded.extend(out["file_name"].tolist())
        locs: list[str] = []
        for nm in out["file_name"].tolist():
            p = loc_dir[0] / nm
            if nm.endswith(".zip"):
                inner = re.sub(r"\.zip$", "", nm)
                with zipfile.ZipFile(p, "w") as zf:
                    zf.writestr(inner, write_csv_bytes(nm))
            else:
                p.write_bytes(write_csv_bytes(nm))
            locs.append(str(p))
        out["file_location"] = locs
        return out

    monkeypatch.setattr("metacheck.utils.online", lambda *a, **k: True)
    monkeypatch.setattr(zenodo, "zenodo_info", _similar_zenodo_zip)
    monkeypatch.setattr(zp, "zip_peek", fake_zip_peek)
    monkeypatch.setattr(dl_mod, "download_repo_files", fake_dl)

    paper = mc.test_paper(["The data are at https://doi.org/10.5281/zenodo.8640003"])
    mo = module_run(paper, "data_check")
    zips = {nm for nm in downloaded if nm.endswith(".zip")}
    assert len(zips) == 3
    assert "14 ZIP files were not downloaded" in mo["summary_text"]
    assert len(mo["table"]["source_file"].dropna().unique()) == 6
    assert "could not be read because" not in mo["summary_text"]
    assert any("Not every file was opened: 14 files belong" in str(x) for x in mo["report"])

    # compressed .csv.gz files
    downloaded.clear()
    gz_dir = tmp_path / "gz1"
    gz_dir.mkdir()

    def fake_dl_gz(files: pd.DataFrame, **_: Any) -> pd.DataFrame:
        out = files.copy()
        downloaded.extend(out["file_name"].tolist())
        locs: list[str] = []
        for nm in out["file_name"].tolist():
            df = pd.DataFrame(
                {"id": [f"{nm} {k}" for k in range(1, 6)], "rt": range(1, 6), "acc": range(1, 6)}
            )
            p = gz_dir / nm
            with gzip.open(p, "wb") as gz:
                gz.write(df.to_csv(index=False).encode("utf-8"))
            locs.append(str(p))
        out["file_location"] = locs
        return out

    monkeypatch.setattr(zenodo, "zenodo_info", _similar_zenodo_gz)
    monkeypatch.setattr(dl_mod, "download_repo_files", fake_dl_gz)
    paper_gz = mc.test_paper(["The data are at https://doi.org/10.5281/zenodo.8640004"])
    mo_gz = module_run(paper_gz, "data_check")
    assert set(downloaded) == {"p01.csv.gz", "p06.csv.gz", "p12.csv.gz"}
    assert "9 compressed files (.gz, .bz2 or .xz) were not downloaded" in mo_gz["summary_text"]
    assert any("Not every file was opened: 9 files belong" in str(x) for x in mo_gz["report"])
    assert len(mo_gz["table"]["source_file"].dropna().unique()) == 3


def test_budget_counted_excludes_similar_to() -> None:
    f = pd.concat(
        [_similar_listing(3, "csv", size=2000), _similar_listing(3, "edf.zip", size=2e7)],
        ignore_index=True,
    )
    f["file_name"] = [f"f{i}_{nm}" for i, nm in enumerate(f["file_name"])]
    assert all(dl_mod._budget_counted(f))
    f["similar_to"] = [None, "x", "x", None, "y", "y"]
    assert dl_mod._budget_counted(f) == [True, False, False, True, False, False]


def test_code_expand_zip_skips_similar_to(monkeypatch: pytest.MonkeyPatch) -> None:
    peeked = [0]

    def fake_peek(*_: Any, **__: Any) -> None:
        peeked[0] += 1
        return None

    monkeypatch.setattr(zp, "zip_peek", fake_peek)
    f = _similar_listing(3)
    f["similar_to"] = "https://files.osf.io/p00.edf.zip"
    out = _code_expand_zip(f)
    assert peeked[0] == 0
    assert len(out) == 3

    # a zip without similar_to is opened as before
    f.loc[0, "similar_to"] = None
    _code_expand_zip(f)
    assert peeked[0] == 1
