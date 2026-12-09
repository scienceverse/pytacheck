"""Port of tests/testthat/test-metadata-cache.R."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.archives import metadata_cache as M


@pytest.fixture
def cache_root(tmp_path: Path):
    from metacheck.utils import local_options

    M._metadata_session.clear()
    with local_options({"metacheck.cache.dir": str(tmp_path), "metacheck.metadata": None}):
        yield tmp_path
    M._metadata_session.clear()


def _web_results(url: str) -> dict[str, dict[str, Any]]:
    from metacheck.papers.io import demofile, test_paper
    from metacheck.report.report import report_module_run

    repo = str(demofile("repo"))
    args = {
        "repo_check": {"local_path": repo, "local_only": True},
        "data_check": {"local_only": True},
        "codebook_check": {"local_only": True},
    }
    ops = report_module_run(test_paper(), list(args), args=args)
    out: dict[str, dict[str, Any]] = {}
    for m in args:
        d: dict[str, Any] = {"table": ops[m].table.copy()}
        for k in ("structure", "repo_metadata"):
            v = ops[m].get(k)
            if isinstance(v, pd.DataFrame):
                d[k] = v.copy()
        if m != "codebook_check":
            d["table"]["repo_url"] = url
            if "structure" in d:
                d["structure"]["repo_url"] = url
        out[m] = d
    return out


def _graph(d: str) -> dict[str, Any]:
    with open(os.path.join(d, "ro-crate-metadata.json"), encoding="utf-8") as fh:
        return {e["@id"]: e for e in json.load(fh)["@graph"]}


def _put_cached(url: str) -> str:
    from metacheck.archives.download import _repo_cache_path
    from metacheck.papers.io import demofile

    cached = str(_repo_cache_path(url, "data/raw/stroop_raw.csv", cache=True))
    os.makedirs(os.path.dirname(cached), exist_ok=True)
    shutil.copy(os.path.join(str(demofile("repo")), "data/raw/stroop_raw.csv"), cached)
    return cached


def test_each_module_adds_its_part(cache_root: Path) -> None:
    from metacheck.archives.download import _repo_cache_subdir
    from metacheck.repro.provenance import _sha256_file

    url = "https://example.org/some/repository"
    ops = _web_results(url)
    d = M._metadata_repo_dir(url)
    assert os.path.dirname(d) == M.metadata_cache_dir()
    assert os.path.basename(os.path.dirname(d)) == ".metacheck_metadata"
    assert os.path.basename(d) == os.path.basename(str(_repo_cache_subdir(url, cache=True)))
    cached = _put_cached(url)

    M._metadata_after_module("repo_check", ops["repo_check"], {"cache": True})
    g = _graph(d)
    assert g["./"]["url"] == url
    assert {e["@id"] for e in g["./"]["hasPart"]} == set(ops["repo_check"]["table"]["file_path"])
    csv = g["data/raw/stroop_raw.csv"]
    assert csv["metacheck:stored"] is True
    assert csv["sha256"] == _sha256_file(cached)[0]
    assert csv["contentSize"] == str(os.path.getsize(cached))
    other = g["data/stroop_data.csv"]
    assert other["metacheck:stored"] is False
    assert "sha256" not in other
    assert other["metacheck:dataType"] == "data"
    assert not any(e.get("@type") == "PropertyValue" for e in g.values())

    M._metadata_after_module("data_check", ops["data_check"], {"cache": True})
    g = _graph(d)
    variables = [e for e in g.values() if e.get("@type") == "PropertyValue"]
    assert len(variables) == len(ops["data_check"]["table"])
    assert g["data/raw/stroop_raw.csv"]["caseQuantity"] == 131
    assert not any("description" in v for v in variables)

    M._metadata_after_module("codebook_check", ops["codebook_check"], {})
    g = _graph(d)
    variables = [e for e in g.values() if e.get("@type") == "PropertyValue"]
    labelled = int(ops["codebook_check"]["table"]["label_status"].isin(["labelled", "llm"]).sum())
    assert labelled > 0
    assert sum("description" in v for v in variables) == labelled


def test_a_downloaded_file_is_hashed_once(cache_root: Path) -> None:
    from metacheck.repro.provenance import _sha256_file

    url = "https://example.org/another/repository"
    ops = _web_results(url)
    cached = _put_cached(url)
    M._metadata_after_module("repo_check", ops["repo_check"], {"cache": True})
    d = M._metadata_repo_dir(url)
    parts = M._metadata_parts_read(d)
    parts["hashes"]["sha256"] = "kept"
    M._metadata_parts_write(d, parts)
    M._metadata_after_module("data_check", ops["data_check"], {"cache": True})
    assert _graph(d)["data/raw/stroop_raw.csv"]["sha256"] == "kept"
    with open(cached, "a", encoding="utf-8") as fh:
        fh.write("1,2,3\n")
    os.utime(cached, (1, 1))
    M._metadata_after_module("data_check", ops["data_check"], {"cache": True})
    assert _graph(d)["data/raw/stroop_raw.csv"]["sha256"] == _sha256_file(cached)[0]


def test_written_only_when_asked_for(cache_root: Path) -> None:
    from metacheck.utils import local_options

    url = "https://example.org/third/repository"
    ops = _web_results(url)
    d = M._metadata_repo_dir(url)
    M._metadata_after_module("repo_check", ops["repo_check"], {"cache": False})
    M._metadata_after_module("data_check", ops["data_check"], {})
    M._metadata_after_module("codebook_check", ops["codebook_check"], {})
    assert not os.path.isdir(M.metadata_cache_dir())
    with local_options({"metacheck.metadata": False}):
        M._metadata_after_module("repo_check", ops["repo_check"], {"cache": True})
        M._metadata_after_module("codebook_check", ops["codebook_check"], {})
    assert not os.path.isdir(M.metadata_cache_dir())
    with local_options({"metacheck.metadata": True}):
        M._metadata_after_module("repo_check", ops["repo_check"], {})
    assert os.path.isfile(os.path.join(d, "ro-crate-metadata.json"))
    assert (
        M._metadata_after_module("power", {"table": ops["repo_check"]["table"]}, {"cache": True})
        is None
    )


def test_a_local_folder_and_a_failure_write_nothing(cache_root: Path, tmp_path_factory) -> None:
    from metacheck.module import module_run
    from metacheck.papers.io import demofile, test_paper

    repo = tmp_path_factory.mktemp("repo") / "r"
    shutil.copytree(str(demofile("repo")), repo)
    before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
    module_run(test_paper(), "repo_check", local_path=str(repo), local_only=True, cache=True)
    assert sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*")) == before
    meta = M.metadata_cache_dir()
    assert not os.path.isdir(meta) or not os.listdir(meta)
    bad = {"table": pd.DataFrame({"repo_url": ["https://example.org/x"], "file_path": [None]})}
    M._metadata_after_module("repo_check", bad, {"cache": True})
    M._metadata_after_module("data_check", {"table": "not a table"}, {"cache": True})
