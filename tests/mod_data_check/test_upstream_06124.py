"""``data_check`` synchronised with metacheck 0.6.1.24: the files of installed software (#920).

Port of the new test of tests/testthat/test-data-checks.R. The sample of like files on disk is tested
in tests/repo_download/test_similar_files.py.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

import metacheck as mc
from metacheck.archives import download
from metacheck.module import ModuleOutput, module_run
from metacheck.utils import local_options

FILES = [
    "data.csv",
    "README.md",
    "node_modules/seedrandom/test/data.csv",
    "node_modules/seedrandom/README.md",
    "node_modules/seedrandom/package.json",
]


def _repo_check_output() -> ModuleOutput:
    paper = mc.test_paper(["x"])
    url = "https://raw.githubusercontent.com/a/b/HEAD/"
    table = pd.DataFrame(
        {
            "paper_id": paper.paper_id,
            "repo_url": "https://github.com/a/b",
            "file_name": [f.rsplit("/", 1)[-1] for f in FILES],
            "file_path": FILES,
            "file_url": [url + f for f in FILES],
            "file_location": pd.Series([None] * len(FILES), dtype="string"),
            "file_size": 100.0,
        }
    )
    return ModuleOutput(
        module="repo_check",
        title="Repository Check",
        section="openness",
        table=table,
        paper=paper,
        summary_table=pd.DataFrame({"paper_id": [paper.paper_id]}),
    )


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The paths of the files data_check wants to download; none is found."""
    paths: list[str] = []

    def download_nothing(files: pd.DataFrame, **_: Any) -> pd.DataFrame:
        paths.extend(files["file_path"])
        return files

    monkeypatch.setattr(download, "download_repo_files", download_nothing)
    return paths


def _run(**args: Any) -> ModuleOutput:
    with local_options({"metacheck.llm.use": False}):
        return module_run(_repo_check_output(), "data_check", **args)


def test_the_files_of_installed_software_are_not_downloaded(asked: list[str]) -> None:
    out = _run()
    assert sorted(asked) == ["README.md", "data.csv"]
    types = dict(zip(out["structure"]["file_path"], out["structure"]["data_type"], strict=True))
    assert {types[f] for f in FILES if f.startswith("node_modules")} == {"materials"}
    # only the authors' own data file is counted as not read
    assert "1 tabular data file could not be read" in out.summary_text


def test_nor_when_every_file_is_asked_for(asked: list[str]) -> None:
    _run(download="all", skip_types=[])
    assert "data.csv" in asked
    assert not any("node_modules" in f for f in asked)
