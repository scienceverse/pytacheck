"""Module tests ported from metacheck 0.5.2.26's test-module-reproducibility_check.R (#759)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.modules import _reproducibility as h

needs_r = pytest.mark.skipif(
    shutil.which("Rscript") is None and not os.environ.get("PYTACHECK_RSCRIPT"),
    reason="Rscript not available",
)


def _project(root: Path, script: list[str]) -> None:
    (root / "code").mkdir()
    (root / "data").mkdir()
    (root / "data" / "raw.csv").write_text("x,y\n1,2\n3,4\n", encoding="utf-8")
    (root / "code" / "clean.R").write_text("\n".join(script) + "\n", encoding="utf-8")


@needs_r
def test_a_cleaning_script_in_code_writes_into_data_and_the_write_is_kept(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    _project(
        root,
        [
            'processed_data <- read.csv("../data/raw.csv")',
            "processed_data$z <- processed_data$x + processed_data$y",
            'write.csv(processed_data, "../data/clean.csv", row.names = FALSE)',
            'write.csv(processed_data, "../../outside.csv", row.names = FALSE)',
        ],
    )
    mo = module_run(
        None,
        "reproducibility_check",
        local_path=str(root),
        execute=True,
        sandbox="process",
        keep_sandbox=True,
        timeout=60,
    )
    assert mo.get("run_results")["outcome"].tolist() == ["ran_ok"]
    sandbox = Path(mo.get("sandbox"))
    lines = (sandbox / "code" / "clean.R").read_text(encoding="utf-8").split("\n")
    # the data frame stays the data frame, and the write inside the package stays
    assert lines[2:4] == [
        'write.csv(processed_data, "../data/clean.csv", row.names = FALSE)',
        'write.csv(processed_data, "../output/outside.csv", row.names = FALSE)',
    ]
    assert pd.read_csv(sandbox / "data" / "clean.csv")["z"].tolist() == [3, 7]
    assert pd.read_csv(sandbox / "output" / "outside.csv")["z"].tolist() == [3, 7]
    # the redirected write is listed, a path that stays the same is not
    mods = mo.get("modifications")
    assert mods["change_type"].tolist() == ["write_redirected"]
    assert mods["detail"].tolist() == ["../../outside.csv -> ../output/outside.csv"]


@needs_r
def test_after_repo_check_and_code_check_on_a_local_folder_the_data_reach_the_run(
    tmp_path: Path,
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    _project(
        root,
        [
            'd <- read.csv("../data/raw.csv")',
            'write.csv(d, "../data/clean.csv", row.names = FALSE)',
        ],
    )
    # data_check is run by this module: given the paper alone, it listed no files, and the
    # copy held only the script, which stopped on its first read
    chain = module_run(module_run(None, "repo_check", local_path=str(root)), "code_check")
    mo = module_run(
        chain,
        "reproducibility_check",
        execute=True,
        sandbox="process",
        keep_sandbox=True,
        timeout=60,
    )
    assert mo.get("run_results")["outcome"].tolist() == ["ran_ok"]
    sandbox = Path(mo.get("sandbox"))
    files = sorted(p.relative_to(sandbox).as_posix() for p in sandbox.rglob("*") if p.is_file())
    assert set(files) >= {"code/clean.R", "data/clean.csv", "data/raw.csv"}


def test_chain_paper_is_the_paper_alone_without_a_chain() -> None:
    p = pc.Paper()
    assert h._repro_chain_paper(p) is p
