"""Module tests ported from metacheck 0.5.2.26's test-module-code_check.R (round 2)."""

from __future__ import annotations

import warnings
from pathlib import Path

from metacheck.module import module_run


def test_code_check_counts_packages_and_the_pinned_environment_without_a_paper(
    tmp_path: Path,
) -> None:
    # without a paper the paper_id is missing, and R's split() dropped that group (K-1)
    (tmp_path / "analysis.R").write_text("library(dplyr)\nlibrary(lme4)\nx <- 1\n")
    (tmp_path / "renv.lock").write_text(
        '{"R": {"Version": "4.3.1"}, "Packages": {"dplyr": {"Package": "dplyr", '
        '"Version": "1.1.4", "Source": "Repository"}}}\n'
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mo = module_run(None, "code_check", local_path=str(tmp_path), local_only=True)
    assert mo.summary_table["code_packages_n"].tolist() == [2]
    assert mo.summary_table["code_version_pinned"].tolist() == [True]
