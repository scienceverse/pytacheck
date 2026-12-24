"""code_check synchronised with metacheck 0.6.1.24 (R/code_check.R at d3f3679f): files of installed
software are not fetched one by one (metacheck #920).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.codecheck.core import (
    _code_expand_html,
    _code_predownload,
    _code_version_pin_check,
    _in_installed_software_rows,
)
from metacheck.module import module_run
from tests.mod_code.helpers import dir_listing, fake_repo_check, report_text

INSTALLED = Path(__file__).parents[1] / "mod_code" / "fixtures" / "installed"
FILES = [
    "analysis.py",
    "README.md",
    "report.html",
    "node_modules/seedrandom/README.md",
    "node_modules/seedrandom/coverage/lcov-report/index.html",
    "lib/site-packages/numpy/readme.txt",
]


def listing(files: list[str]) -> pd.DataFrame:
    """The files of one GitHub repository, none of them on this machine."""
    return pd.DataFrame(
        {
            "paper_id": "p1",
            "repo_url": "https://github.com/a/b",
            "file_name": [f.rpartition("/")[2] for f in files],
            "file_path": files,
            "file_url": [f"https://raw.githubusercontent.com/a/b/HEAD/{f}" for f in files],
            "file_location": None,
            "file_size": 100.0,
        }
    )


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The paths of the files that are asked for; no file is fetched."""
    import metacheck.archives.download as dl

    paths: list[str] = []

    def download_repo_files(files: pd.DataFrame, **_: Any) -> pd.DataFrame:
        paths.extend(files["file_path"].tolist())
        return files

    def download_one(url: str, *_: Any, **__: Any) -> tuple[str, bool, int]:
        paths.append(url.partition("/HEAD/")[2])
        return "HTTP 404", False, 0

    monkeypatch.setattr(dl, "download_repo_files", download_repo_files)
    monkeypatch.setattr(dl, "_download_capped", download_one)
    return paths


def test_code_check_does_not_download_files_of_installed_software_one_by_one(
    asked: list[str],
) -> None:
    """code_check does not download files of installed software one by one (#920)"""
    module_run(fake_repo_check(listing(FILES)), "code_check")
    assert {"analysis.py", "README.md", "report.html"} <= set(asked)
    assert not [p for p in asked if "node_modules" in p or "site-packages" in p]


def test_each_step_leaves_out_the_files_of_installed_software(asked: list[str]) -> None:
    files = listing(FILES)
    files["language"] = ["Python", None, None, None, None, None]
    limits = {"max_file_size": 100, "max_download_size": 500, "cache": False}
    _code_predownload(files, **limits)
    assert asked == ["analysis.py", "report.html"]
    asked.clear()
    _code_expand_html(files, **limits)
    assert set(asked) == {"report.html"}
    asked.clear()
    _code_version_pin_check(files, max_files_per_repo=math.inf)
    assert set(asked) == {"README.md"}


def test_installed_software_rows() -> None:
    files = pd.DataFrame(
        {
            "file_path": [
                "node_modules/x/README.md",
                "web\\node_modules\\x\\index.html",
                "env/lib/python3.11/site-packages/numpy/setup.py",
                "code/node_modules.R",
                None,
                "",
                None,
            ],
            "file_name": ["README.md"] * 4 + ["node_modules/x/a.js", "site-packages/b.py", None],
        }
    )
    assert _in_installed_software_rows(files) == [True, True, True, False, True, True, False]
    assert _in_installed_software_rows(files.iloc[0:0]) == []
    # a listing without paths
    assert _in_installed_software_rows(files[["file_name"]]) == [False] * 4 + [True, True, False]


def test_the_package_list_of_an_installed_package_is_not_the_authors() -> None:
    files = dir_listing(INSTALLED)
    assert "node_modules/node-gyp/gyp/pyproject.toml" in files["file_path"].tolist()
    pin = _code_version_pin_check(files)
    assert pin["python_files"] == []
    assert not pin["python_pinned"]
    assert pin["r_versions"] == ["4.3.1"]  # of README.md, not of rpy2's
    own = files.assign(file_path=files["file_path"].str.replace("node_modules/", "tools/"))
    assert _code_version_pin_check(own)["python_files"] == ["pyproject.toml"]

    mo = module_run(fake_repo_check(files), "code_check")
    says = "The repository lists the Python packages the code needs in `pyproject.toml`"
    assert says not in report_text(mo)
    assert says in report_text(module_run(fake_repo_check(own), "code_check"))
