"""Program records and the time limit before a run (metacheck 0.6.1.36-0.6.2.30).

Port of the tests added to ``test-module-reproducibility_check.R``.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.archives import download
from metacheck.module import ModuleOutput, module_run
from metacheck.repro import core, layout
from tests.mod_repro.test_reproducibility_check import chain, code_tbl_row, report_text

LOG = (
    '{"type":"thread.started","thread_id":"a"}\n{"type":"item.completed","item":{"text":"done"}}\n'
)
TRIALS = '[{"trial":1,"rt":512},{"trial":2,"rt":430}]\n'


@pytest.fixture
def paper() -> pc.Paper:
    p = pc.test_paper()
    p.paper_id = "p1"
    return p


def outcomes(mo: Any) -> dict[str, str]:
    return dict(zip(mo.run_results["file_name"], mo.run_results["outcome"], strict=True))


@pytest.mark.slow
@pytest.mark.parametrize("language", ["R", "Python"])
def test_scripts_that_need_logs_left_out_are_not_run(
    rscript: str,
    paper: pc.Paper,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
) -> None:
    """execute = TRUE: of many logs three are fetched, and the scripts that need them are not run"""
    code = (
        {
            "logs.R": 'f <- list.files("runs", "events.jsonl", recursive = TRUE)\nprint(length(f))',
            "data.R": 'f <- list.files("data")\nstopifnot(length(f) == 12)',
            "other.R": "print(1 + 1)",
        }
        if language == "R"
        else {
            "logs.py": "from pathlib import Path\nprint(len(list(Path('runs').rglob('events.jsonl'))))",
            "data.py": "import os\nassert len(os.listdir('data')) == 12",
            "other.py": "print(1 + 1)",
        }
    )
    for f, text in code.items():
        (tmp_path / f).write_text(text + "\n")
    code_tbl = code_tbl_row(paper, list(code), [str(tmp_path / f) for f in code], language=language)
    paths = [
        *(f"runs/{i:02d}/events.jsonl" for i in range(1, 13)),
        *(f"data/sub-{i:02d}.json" for i in range(1, 13)),
    ]
    structure = pd.DataFrame(
        {
            "paper_id": "p1",
            "repo_url": "https://github.com/a/b",
            "file_name": [p.rpartition("/")[2] for p in paths],
            "file_path": paths,
            "file_url": [f"https://raw.githubusercontent.com/a/b/{i}" for i in range(1, 25)],
            "file_location": pd.array([None] * 24, dtype="string"),
            "file_size": 100,
        }
    )
    asked: list[list[str]] = []

    def fetch(files: pd.DataFrame, **kwargs: Any) -> pd.DataFrame:
        asked.append(files["file_path"].tolist())
        locations = []
        for p in files["file_path"]:
            f = tmp_path / "got" / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(LOG if "events" in p else TRIALS)
            locations.append(str(f))
        return files.assign(file_location=locations)

    monkeypatch.setattr(download, "download_repo_files", fetch)
    mo = module_run(
        chain(paper, code_tbl, structure),
        "reproducibility_check",
        execute=True,
        sandbox="process",
    )
    # three logs and three data files first, then the other nine data files
    assert [len(x) for x in asked] == [6, 9]
    assert not any("events" in p for p in asked[1])
    ext = "R" if language == "R" else "py"
    assert outcomes(mo) == {
        f"logs.{ext}": "not_downloaded",
        f"data.{ext}": "ran_ok",
        f"other.{ext}": "ran_ok",
    }
    assert "12 files such as events.jsonl, logs" in report_text(mo)


@pytest.fixture
def prepared(paper: pc.Paper, tmp_path: Path) -> ModuleOutput:
    """An R script and a Python script that read an image that was not downloaded"""
    code = {
        "a.R": "setwd('C:/me')\nx <- readBin('pic.png', 'raw', 10)\n",
        "b.py": "import helper\nx = open('pic.png', 'rb').read()\n",
        "helper.py": "y = 1\n",
    }
    for f, text in code.items():
        (tmp_path / f).write_text(text)
    locations = {f: str(tmp_path / f) for f in code}
    code_tbl = pd.concat(
        [
            code_tbl_row(paper, f, loc, language="R" if f == "a.R" else "Python")
            for f, loc in locations.items()
        ],
        ignore_index=True,
    )
    names = [*code, "pic.png"]
    structure = pd.DataFrame(
        {
            "paper_id": "p1",
            "file_name": names,
            "file_path": names,
            "file_location": pd.array([*locations.values(), None], dtype="string"),
            "file_url": [f"https://example.org/{f}" for f in names],
            "file_size": 10,
        }
    )
    return chain(paper, code_tbl, structure)


@pytest.mark.slow
@pytest.mark.parametrize("seconds", [300, 3600])
def test_nothing_is_prepared_with_too_little_time_left(
    rscript: str, prepared: ModuleOutput, monkeypatch: pytest.MonkeyPatch, seconds: int
) -> None:
    """with too little time left, nothing is downloaded, rewritten or written for the run

    medRxiv 2026.12.22.26371140v1: no script could start any more, but preparing 1,710 scripts and
    fetching files for them took the time of the report.
    """
    fetched: list[int] = []
    written: list[bool] = []
    write_scripts = core.repro_write_scripts

    def fetch(structure_df: pd.DataFrame, rows: list[bool], *args: Any) -> pd.DataFrame:
        fetched.append(sum(rows))
        return structure_df

    def write(*args: Any, **kwargs: Any) -> pd.DataFrame:
        written.append(kwargs.get("write", True))
        return write_scripts(*args, **kwargs)

    monkeypatch.setattr(layout, "_repro_fetch_files", fetch)
    monkeypatch.setattr(core, "repro_write_scripts", write)
    mo = module_run(
        prepared,
        "reproducibility_check",
        execute=True,
        sandbox="process",
        install_missing=False,
        timeout=60,
        total_timeout=datetime.datetime.now() + datetime.timedelta(seconds=seconds),
    )
    if seconds == 300:
        assert fetched == []
        assert written == [False, False]
        assert outcomes(mo) == {
            "a.R": "skipped_time_limit",
            "b.py": "skipped_time_limit",
            "helper.py": "run_by_import",
        }
        assert "so none of that was done" in report_text(mo)
    else:  # with time enough the file is asked for and the scripts are written
        assert fetched
        assert written and all(written)
        assert "skipped_time_limit" not in outcomes(mo).values()
