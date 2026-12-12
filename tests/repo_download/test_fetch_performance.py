"""Concurrent metadata work preserves row order, gates and extracted bytes."""

import io
import math
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from metacheck.archives import download, osf, zip_peek
from metacheck.modules import _repo_check
from metacheck.utils import local_options


def test_osf_projects_overlap_but_keep_input_rows(monkeypatch):
    barrier = threading.Barrier(2)
    calls = []

    def listing(url, **kwargs):
        calls.append(url)
        barrier.wait(timeout=5)
        return pd.DataFrame({"name": [url]})

    monkeypatch.setattr(osf, "osf_info", listing)
    result = _repo_check._osf_listing(["abcde", "fghij", "abcde"], None, False)
    assert sorted(calls) == ["abcde", "fghij"]
    assert result["name"].tolist() == result["repo_name"].tolist() == ["abcde", "fghij", "abcde"]


def test_size_probes_overlap_and_duplicate_urls_share_one_probe(monkeypatch, tmp_path):
    barrier = threading.Barrier(2)
    calls = []

    def size(url):
        calls.append(url)
        barrier.wait(timeout=5)
        return 3.0

    def fetch(url, dest, **kwargs):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"abc")

    monkeypatch.setattr(download, "_remote_size", size)
    monkeypatch.setattr(download, "_download_one", fetch)
    files = pd.DataFrame(
        {
            "repo_url": ["https://example.org/project"] * 3,
            "file_url": [
                "https://files.example/a",
                "https://files.example/b",
                "https://files.example/a",
            ],
            "file_name": ["a.csv", "b.csv", "copy.csv"],
            "file_size": [math.nan] * 3,
        }
    )
    with local_options({"metacheck.repo_cache.session_dir": str(tmp_path)}):
        result = download.download_repo_files(files)
    assert sorted(calls) == ["https://files.example/a", "https://files.example/b"]
    assert result["file_name"].tolist() == files["file_name"].tolist()
    assert all(Path(p).read_bytes() == b"abc" for p in result["file_location"])
    assert files["file_size"].isna().all()


def test_refused_repository_needs_no_size_probes(monkeypatch, tmp_path):
    def forbidden(url):
        raise AssertionError("A refused repository should not make requests")

    monkeypatch.setattr(download, "_remote_size", forbidden)
    files = pd.DataFrame(
        {
            "repo_url": ["https://example.org/project"],
            "file_url": ["https://files.example/a"],
            "file_name": ["a.csv"],
            "file_size": [math.nan],
        }
    )
    with local_options({"metacheck.repo_cache.session_dir": str(tmp_path)}):
        result = download.download_repo_files(
            files, max_files_per_repo=2, repo_file_counts={"https://example.org/project": 10}
        )
    assert result["file_location"].isna().all()
    assert len(result.attrs["gated"]) == 1


def test_zip_members_reuse_valid_bytes_and_repair_corruption(monkeypatch, tmp_path):
    # Use zipfile's real size/CRC records; only the network-backed reader is mocked.
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("data.csv", b"original bytes")
    raw = archive.getvalue()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        listing = zip_peek._entry_table(zf.infolist())
    target = tmp_path / "data.csv"
    target.write_bytes(b"original bytes")
    calls = []

    def open_zip(*args, **kwargs):
        calls.append(args)
        return zipfile.ZipFile(io.BytesIO(raw)), SimpleNamespace(prefetch=lambda *args: None)

    monkeypatch.setattr(zip_peek, "zip_peek", lambda *a, **kw: listing)
    monkeypatch.setattr(zip_peek, "_open_zip", open_zip)
    first = zip_peek._zip_fetch_members("https://files.example/data.zip", dest=str(tmp_path))
    assert first["ok"].all()
    assert calls == []
    target.write_bytes(b"modified bytes")  # same length, different CRC
    repaired = zip_peek._zip_fetch_members("https://files.example/data.zip", dest=str(tmp_path))
    assert repaired["ok"].all()
    assert len(calls) == 1
    assert target.read_bytes() == b"original bytes"


def test_repo_check_online_listings_overlap_and_preserve_order(monkeypatch):
    import warnings

    from metacheck.archives import figshare, zenodo
    from metacheck.modules import repo_check as rc_mod

    barrier = threading.Barrier(2)

    def fake_zenodo(urls, **kwargs):
        barrier.wait(timeout=5)
        warnings.warn("zenodo-warning", stacklevel=1)
        return pd.DataFrame(
            {
                "zenodo_url": pd.Series(list(urls), dtype="string"),
                "zenodo_id": pd.Series(["111"], dtype="string"),
                "title": pd.Series(["Zen Title"], dtype="string"),
                "files": [
                    [{"key": "z.csv", "size": 10, "links": {"self": "https://zenodo.org/z.csv"}}]
                ],
                "error": pd.Series([None], dtype="string"),
            }
        )

    def fake_figshare(urls, **kwargs):
        barrier.wait(timeout=5)
        warnings.warn("figshare-warning", stacklevel=1)
        return pd.DataFrame(
            {
                "figshare_url": pd.Series(list(urls), dtype="string"),
                "figshare_id": pd.Series(["222"], dtype="string"),
                "title": pd.Series(["Fig Title"], dtype="string"),
                "files": [
                    [
                        {
                            "name": "f.csv",
                            "size": 12,
                            "download_url": "https://api.figshare.com/f.csv",
                        }
                    ]
                ],
                "error": pd.Series([None], dtype="string"),
            }
        )

    monkeypatch.setattr(zenodo, "zenodo_info", fake_zenodo)
    monkeypatch.setattr(figshare, "figshare_info", fake_figshare)
    repos = _repo_check.Repos(
        pd.DataFrame(
            {
                "paper_id": pd.Series(["p1", "p1"], dtype="string"),
                "repo_url": pd.Series(
                    [
                        "https://zenodo.org/records/111",
                        "https://figshare.com/articles/dataset/x/222",
                    ],
                    dtype="string",
                ),
                "repo_type": pd.Series(["zenodo", "figshare"], dtype="string"),
                "section": pd.Series(["methods", "methods"], dtype="string"),
                "text_id": pd.Series(["t1", "t2"], dtype="string"),
                "repo_error": pd.Series([None, None], dtype="string"),
                "gated": pd.Series([False, False], dtype="boolean"),
            }
        )
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        files, meta = rc_mod._online_listings(
            repos, osf_license=False, cache=False, bar=None, first_pid=lambda: "p1"
        )

    keys = [k for k, df in files if len(df) > 0]
    assert keys == ["zenodo", "figshare"]
    meta_keys = [k for k, df in meta if len(df) > 0]
    assert meta_keys == ["zenodo", "figshare"]
    msgs = [str(w.message) for w in caught]
    assert sorted(msgs) == ["figshare-warning", "zenodo-warning"]


def test_repo_check_peek_zips_overlap_and_preserve_order(monkeypatch):
    from metacheck.modules import repo_check as rc_mod

    barrier = threading.Barrier(2)

    def fake_peek(url, **kwargs):
        barrier.wait(timeout=5)
        tag = url.rsplit("/", 1)[-1].removesuffix(".zip")
        return pd.DataFrame(
            {
                "name": pd.Series([f"{tag}.csv"], dtype="string"),
                "size": pd.Series([100.0], dtype="float64"),
                "compressed_size": pd.Series([50.0], dtype="float64"),
                "is_dir": pd.Series([False], dtype="boolean"),
            }
        )

    monkeypatch.setattr(zip_peek, "zip_peek", fake_peek)
    files = pd.DataFrame(
        {
            "paper_id": pd.Series(["p1", "p1"], dtype="string"),
            "repo_url": pd.Series(["https://osf.io/abc12"] * 2, dtype="string"),
            "repo_type": pd.Series(["osf"] * 2, dtype="string"),
            "file_name": pd.Series(["a.zip", "b.zip"], dtype="string"),
            "file_path": pd.Series(["a.zip", "b.zip"], dtype="string"),
            "file_url": pd.Series(
                ["https://files.osf.io/a.zip", "https://files.osf.io/b.zip"], dtype="string"
            ),
            "file_size": pd.Series([200.0, 200.0], dtype="float64"),
            "file_restricted": pd.Series([False, False], dtype="boolean"),
            "provider": pd.Series(["osfstorage", "osfstorage"], dtype="string"),
        }
    )
    out, _tars = rc_mod._peek_zips(files, cache=False)
    assert out["file_name"].tolist() == ["a.csv", "b.csv"]


def test_download_repo_files_overlaps_throttled_known_size_files(monkeypatch, tmp_path):
    barrier = threading.Barrier(2)

    def fake_one(url, dest, **kwargs):
        barrier.wait(timeout=5)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"12345")
        return None

    monkeypatch.setattr(download, "_download_one", fake_one)
    files = pd.DataFrame(
        {
            "repo_url": pd.Series(
                [
                    "https://figshare.com/articles/dataset/x/1",
                    "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/1",
                ],
                dtype="string",
            ),
            "file_url": pd.Series(
                ["https://api.figshare.com/f1", "https://dataverse.harvard.edu/f2"], dtype="string"
            ),
            "file_name": pd.Series(["a.csv", "b.csv"], dtype="string"),
            "file_size": pd.Series([5.0, 5.0], dtype="float64"),
        }
    )
    with local_options({"metacheck.repo_cache.session_dir": str(tmp_path)}):
        out = download.download_repo_files(files)
    assert out["file_location"].notna().all()
    assert [Path(p).read_bytes() for p in out["file_location"]] == [b"12345", b"12345"]


def test_download_repo_files_overlaps_disjoint_whole_repo_zips(monkeypatch, tmp_path):
    barrier = threading.Barrier(2)

    def fake_zip(df, rows, zip_url, **kwargs):
        barrier.wait(timeout=5)
        out = df if kwargs.get("_inplace") else df.copy()
        loc = int(out.columns.get_loc("file_location"))
        for i in rows:
            dest = str(out[".cache_path"].iat[i])
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(b"zipped")
            out.iat[i, loc] = dest
        return out

    monkeypatch.setattr(download, "_download_zip_to_cache", fake_zip)
    files = pd.DataFrame(
        {
            "repo_url": pd.Series(
                ["https://github.com/o/r1", "https://github.com/o/r2"], dtype="string"
            ),
            "file_url": pd.Series(
                [
                    "https://raw.githubusercontent.com/o/r1/main/a.csv",
                    "https://raw.githubusercontent.com/o/r2/main/b.csv",
                ],
                dtype="string",
            ),
            "file_name": pd.Series(["a.csv", "b.csv"], dtype="string"),
            "file_path": pd.Series(["a.csv", "b.csv"], dtype="string"),
            "file_size": pd.Series([6.0, 6.0], dtype="float64"),
        }
    )
    with local_options({"metacheck.repo_cache.session_dir": str(tmp_path)}):
        out = download.download_repo_files(files)
    assert out["file_location"].notna().all()
    assert [Path(p).read_bytes() for p in out["file_location"]] == [b"zipped", b"zipped"]


def test_peer_review_overlaps_sources_and_papers(monkeypatch):
    import metacheck as pc
    from metacheck.db import peer_review as db_pr
    from metacheck.db import pubpeer as db_pp
    from metacheck.modules import peer_review as mod_pr

    src_barrier = threading.Barrier(4)

    def fake_cr(doi):
        src_barrier.wait(timeout=5)
        return pd.DataFrame(
            {
                "doi": pd.Series([f"10.1/pr.{doi}"], dtype="string"),
                "review_type": pd.Series(["referee-report"], dtype="string"),
                "stage": pd.Series(["pre-publication"], dtype="string"),
                "round": pd.Series([1], dtype="Int64"),
                "date": pd.Series(["2024-01-01"], dtype="string"),
                "reviewer": pd.Series([None], dtype="string"),
                "title": pd.Series(["Report"], dtype="string"),
                "url": pd.Series(["https://reviews.example/1"], dtype="string"),
            }
        )

    def fake_epmc(doi):
        src_barrier.wait(timeout=5)
        return None

    def fake_pp(dois):
        return pd.DataFrame(
            {
                "doi": pd.Series(list(dois), dtype="string"),
                "total_comments": pd.Series([0.0] * len(dois), dtype="float64"),
                "url": pd.Series([None] * len(dois), dtype="string"),
                "users": pd.Series([None] * len(dois), dtype="string"),
            }
        )

    monkeypatch.setattr(db_pr, "crossref_peer_reviews", fake_cr)
    monkeypatch.setattr(db_pr, "_europepmc_peer_reviews", fake_epmc)
    monkeypatch.setattr(db_pp, "pubpeer_comments", fake_pp)

    papers = []
    for pid in ("p1", "p2"):
        p = pc.test_paper("Methods text.")
        p.paper_id = pid
        p.info = pd.DataFrame(
            {
                "paper_id": pd.Series([pid], dtype="string"),
                "doi": pd.Series([f"10.1234/{pid}"], dtype="string"),
            }
        )
        papers.append(p)

    out = mod_pr.peer_review(pc.PaperList(papers))
    assert out["summary_table"]["paper_id"].tolist() == ["p1", "p2"]
