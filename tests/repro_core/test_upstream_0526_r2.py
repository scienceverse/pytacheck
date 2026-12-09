"""Tests ported from metacheck 0.5.2.26's tests/testthat/test-reproducibility_check.R (round 2).

P-1, P-3, P-4, P-10, P-12, P2-1, P2-6, P2-7, P2-8, P2-9, P2-10 and the other changes of
0.4.4.41 to 0.5.2.26 that the first round of this port left out.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from metacheck.repro import core, docker, layout, outcomes, python, section


def test_dependencies_read_a_url_or_github_source_with_a_dot_a_branch_slash_or_a_subfolder() -> (
    None
):
    # data.table_1.14.0.tar.gz was read as "data", rstudio/gt@feature/x as "x" and
    # dmlc/xgboost/R-package as "R-package", so the package stayed "cran" (P-3)
    code = [
        "library(data.table)",
        "library(gt)",
        "library(xgboost)",
        'install.packages("https://example.org/src/contrib/data.table_1.14.0.tar.gz")',
        "remotes::install_github('rstudio/gt@feature/x')",
        "remotes::install_github('dmlc/xgboost/R-package')",
    ]
    deps = core.repro_dependencies(code).set_index("package")
    assert deps.loc["data.table", "source"] == "url"
    assert deps.loc["gt", "source"] == "github"
    assert deps.loc["gt", "ref"] == "rstudio/gt@feature/x"
    assert deps.loc["xgboost", "source"] == "github"


def test_dependencies_read_a_github_package_of_groundhog() -> None:
    code = [
        "library(groundhog)",
        'groundhog.library("github::crsh/papaja", "2023-01-01")',
        "library(papaja)",
        'groundhog.library("rstudio/gt", "2023-01-01")',
        "library(gt)",
    ]
    deps = core.repro_dependencies(code).set_index("package")
    assert deps.loc["papaja", "ref"] == "crsh/papaja"
    assert deps.loc["gt", "source"] == "github"
    assert deps.loc["groundhog", "source"] == "cran"


def test_materialize_layout_writes_nothing_outside_its_folder(tmp_path: Path) -> None:
    # a target path with ".." was written above root when its file had a source (P-4)
    src = tmp_path / "src.csv"
    src.write_text("a,b\n1,2\n")
    structure_df = pd.DataFrame(
        {"file_name": ["in.csv", "out.csv"], "file_location": [str(src)] * 2}
    )
    plan = pd.DataFrame(
        {
            "file_name": ["in.csv", "out.csv"],
            "target_path": ["data/in.csv", "../../outside.csv"],
            "original_target": [None, "../../outside2.csv"],
        }
    )
    top = tmp_path / "top"
    root = top / "a" / "b" / "root"
    out = core.repro_materialize_layout(plan, structure_df, root)
    assert (root / "data" / "in.csv").exists()
    assert list(top.rglob("*outside*")) == []
    done = out.attrs["materialised"]
    assert done["ok"][done["target_path"] == "data/in.csv"].tolist() == [True]
    assert done["ok"][done["target_path"].str.contains("outside")].tolist() == [False, False]


def test_lfs_stopped_does_not_read_the_installed_packages(tmp_path: Path) -> None:
    # the files of the packages installed for the run (in _lib outside Docker) were all
    # read, as only _rlib was left out (P-10)
    pointer = "version https://git-lfs.github.com/spec/v1\noid sha256:" + "a" * 64 + "\nsize 123\n"
    (tmp_path / "_lib" / "pkg").mkdir(parents=True)
    (tmp_path / "_lib" / "pkg" / "something.rds").write_text(pointer)
    res = pd.DataFrame(
        {
            "file_name": ["a.R"],
            "outcome": ["errored"],
            "error": ["Error in readRDS(f) : something.rds unknown input format"],
        }
    )
    assert layout._repro_lfs_stopped(res, tmp_path) == {}
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "something.rds").write_text(pointer)
    assert layout._repro_lfs_stopped(res, tmp_path) == {"a.R": ["something.rds"]}


def test_run_counts_and_the_table_by_repository_count_the_same_scripts() -> None:
    # a Docker failure, an unread file and files that were only inspected are not
    # scripts with a result of their own in either place (P-12)
    tb = pd.DataFrame(
        {
            "repo_name": ["a", "a", "a", "a", "b", "b", "b", "b"],
            "outcome": [
                "ran_ok",
                "errored",
                "docker_failed",
                "not_read",
                "ran_ok",
                "static_defines_functions",
                "static_empty",
                "run_by_source",
            ],
            "error": "",
            "stderr": "",
        }
    )
    assert outcomes._repro_run_counts(tb)["repro_scripts_n"].tolist() == [3]
    out = outcomes._repro_by_repository(tb)
    assert out is not None
    assert out[0] == "#### Results by repository"
    frame = out[1].data
    assert frame["Scripts"].tolist() == [2, 1]
    assert frame["Ran to the end"].tolist() == [1, 1]


def test_run_scripts_py_records_a_script_stopped_at_its_time_limit_as_timed_out(
    tmp_path: Path,
) -> None:
    # outside Docker such a script was "errored" with processx's message (P2-1)
    script = tmp_path / "slow.py"
    script.write_text("import time\nprint('start', flush=True)\ntime.sleep(30)\n")
    run_tbl = pd.DataFrame(
        {"file_name": ["slow.py"], "script_path": [str(script)], "run_dir": [str(tmp_path)]}
    )
    out = python.repro_run_scripts_py(
        run_tbl, order="slow.py", python_bin=sys.executable, timeout=2
    )
    assert out["outcome"].tolist() == ["timed_out"]
    assert out["error"].tolist() == ["timed out after 2s"]
    assert out["error_type"].tolist() == ["timeout"]
    assert out["stdout"].tolist() == ["start"]
    # stopped by the time left for all scripts together, not by its own limit
    out = python.repro_run_scripts_py(
        run_tbl, order="slow.py", python_bin=sys.executable, timeout=600, deadline=time.time() + 2
    )
    assert out["outcome"].tolist() == ["timed_out"]
    assert out["error_type"].tolist() == ["deadline"]


def test_pip_error_text_with_a_backslash_or_a_tab_is_kept_on_one_line() -> None:
    # line ends, tabs and carriage returns become spaces, other control characters are
    # removed (P2-6, .repro_py_docker_err_line())
    txt = (
        "ERROR: Failed building wheel for foo\n"
        '  File "C:\\temp\\setup.py", line 3\r\n'
        "\tgcc: error: unrecognized option\x01\n"
    )
    out = docker._pip_error_text(txt)
    assert 'File "C:\\temp\\setup.py", line 3' in out
    assert "gcc: error: unrecognized option" in out
    assert not any(ord(c) < 32 for c in out)


def test_a_requirements_install_from_a_repository_keeps_its_package_name() -> None:
    # "git+https://...#egg=maad" gave the package "git", and "_" did not equal "-" (P2-7)
    manifest = [
        "git+https://github.com/scikit-maad/scikit-maad.git#egg=maad",
        "scikit_learn==1.0.2",
        "ruamel_yaml==0.17",
        "numpy==1.26",
        "https://example.org/noname.whl",
        "pkg @ https://example.org/pkg.whl",
    ]
    pins = python._repro_py_manifest_pins(manifest)
    assert pins["package"].tolist() == ["maad", "scikit-learn", "ruamel-yaml", "numpy", "pkg"]
    deps = python.repro_dependencies_py(
        ["import sklearn", "import maad", "import numpy", "import ruamel.yaml"], manifest
    ).set_index("package")
    assert deps.loc["scikit-learn", "ref"] == "scikit_learn==1.0.2"
    assert deps.loc["maad", "ref"] == manifest[0]
    assert deps.loc["ruamel.yaml", "ref"] == "ruamel_yaml==0.17"
    assert deps.loc["numpy", "ref"] == "numpy==1.26"


def test_py_local_modules_counts_a_folder_only_when_it_is_a_package_or_imported_through() -> None:
    # a folder that only has a package's name is no module of the repository (P2-8)
    f = python._repro_py_local_modules
    got = f([["import helper", "import matplotlib.pyplot as plt"], ["import numpy as np"]],
            ["matplotlib/main.py", "matplotlib/helper.py"])  # fmt: skip
    assert set(got) == {"main", "helper"}
    # imported through: from utils import helpers, import src.utils.helpers
    got = f([["from utils import helpers"], ["import numpy"]], ["run.py", "utils/helpers.py"])
    assert set(got) == {"run", "helpers", "utils"}
    got = f(
        [["import src.utils.helpers as h"], ["import numpy"]], ["run.py", "src\\utils\\helpers.py"]
    )
    assert set(got) == {"run", "helpers", "src", "utils"}
    # a package: the folder holds __init__.py
    got = f([["import mypkg"], ["from .core import f"], ["x = 1"]],
            ["run.py", "mypkg/__init__.py", "mypkg/core.py"])  # fmt: skip
    assert set(got) == {"run", "core", "mypkg"}


def test_advice_reads_the_files_a_script_writes_from_a_list_column() -> None:
    # the module gives them as a list column; with two or more files the advice "a script
    # needs a file that another script should have made" was lost (P2-9)
    rr = pd.DataFrame(
        {
            "error": [
                "Error in readRDS(f) : cannot open file 'fullfit_M2.rds': No such file",
                None,
            ],
            "stderr": [None, None],
            "reason": ["file", None],
        }
    )
    tbl = pd.DataFrame({"file_name": ["a.R", "b.R"]})
    tbl["writes"] = pd.Series([[], ["clean.csv", "fullfit_%s.rds"]], dtype=object)
    adv = "\n".join(
        map(str, section._repro_advice(tbl, rr, ["errored", "ran_ok"], mi=pd.DataFrame()))
    )
    assert (
        "<code>a.R</code> needs <code>fullfit&#95;M2.rds</code>, which <code>b.R</code> makes."
        in adv
    )


def test_stopping_the_concurrent_check_stops_its_workers() -> None:
    # the workers kept running when the function was stopped (P2-10)
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    from metacheck.modules import _reproducibility as h

    pool = ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn"))
    futures = [pool.submit(time.sleep, 120) for _ in range(3)]
    deadline = time.time() + 60
    while not any(f.running() for f in futures) and time.time() < deadline:
        time.sleep(0.1)
    procs = list(pool._processes.values())
    assert procs
    t0 = time.time()
    h._stop_workers(pool)
    assert all(not p.is_alive() for p in procs)
    assert time.time() - t0 < 30
    assert futures[2].cancelled() or futures[2].done()


def test_an_interrupted_concurrent_check_stops_its_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck.modules import _reproducibility as h

    stopped: list[object] = []

    class Pool:
        def __enter__(self) -> Pool:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def interrupted(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(h, "_run_batch", interrupted)
    monkeypatch.setattr(h, "_stop_workers", stopped.append)
    papers = SimpleNamespace(names=["p1", "p2"])
    with pytest.raises(KeyboardInterrupt):
        h._reproducibility_check_batch(papers, 2, None, executor=lambda w: Pool())
    assert len(stopped) == 1


def test_software_detection_corrections_of_p2_11() -> None:
    from metacheck.repro.software import _repro_software_kind, _repro_sw_chain, _sw_reads_paper_data
    from tests.repro_core.test_software import _io, sw_files, sw_kind

    # a conf.py in one repository says nothing about docs/ in another repository
    two = pd.concat(
        [
            sw_files(["docs/conf.py", "setup.py"], "tool"),
            sw_files(["docs/analysis.py", "data.csv"], "paper"),
        ],
        ignore_index=True,
    )
    out = _repro_software_kind(["docs/analysis.py"], [["x = 1"]], two, ["paper"])
    assert pd.isna(out["kind"].iloc[0])
    out = _repro_software_kind(["docs/theme.py"], [["x = 1"]], two, ["tool"])
    assert out["kind"].iloc[0] == "docs"
    # the whole name counts, not the end of a longer one
    assert not _sw_reads_paper_data(["d <- read.csv('mydata.csv')"], {"csv": ["data.csv"]})
    assert _sw_reads_paper_data(["d <- read.csv('../data/data.csv')"], {"csv": ["data.csv"]})
    assert _sw_reads_paper_data(
        ["d = pd.read_csv(path + 'data (1).csv')"], {"csv": ["data (1).csv"]}
    )
    # a Python script a program wrote is searched for what Python reads with
    py = ["# Generated by Cython, do not edit", "with open('counts.txt') as f:", "    d = f.read()"]
    out = sw_kind(["analysis/norm.py"], ["analysis/norm.py", "analysis/counts.txt"], code=[py])
    assert pd.isna(out["kind"].iloc[0])
    # "it runs ..." also when the imported script's name holds a folder
    x4 = _io(
        **{
            "examples/run.py": {"reads": [], "writes": []},
            "examples/fig3.py": {"reads": [], "writes": []},
        }
    )
    ch = _repro_sw_chain(
        ["unlinked", None],
        x4["file_name"].tolist(),
        x4,
        imported={"examples/fig3.py": ["examples/run.py"]},
        links=[None, "names_results"],
    )
    assert ch[0] == "it runs examples/fig3.py"


def test_install_error_rows_give_every_package_as_not_installed() -> None:
    # P2-16
    deps = pd.DataFrame({"package": ["a", "b"], "source": "cran", "ref": [None, None]})
    out = core._repro_install_error_rows(deps, "no Docker")
    assert list(out.columns) == list(core._install_frame([]).columns)
    assert out["installed"].tolist() == [False, False]
    assert out["category"].tolist() == ["install_error", "install_error"]
    assert out["message"].tolist() == ["the installation stopped on our side: no Docker"] * 2


def test_install_deps_py_notes_a_pinned_version_it_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # outside Docker too (P2-16)
    import subprocess

    asked: list[str] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        asked.append(cmd[-1])
        # the pinned version does not install, the current one does
        status = 1 if "==" in cmd[-1] else 0
        return subprocess.CompletedProcess(cmd, status, "", "no such version")

    monkeypatch.setattr(python, "_repro_find_python", lambda *a: "python")
    monkeypatch.setattr(python.subprocess, "run", fake_run)
    deps = pd.DataFrame(
        {
            "package": ["numpy", "pandas", "nosuch"],
            "source": "pypi",
            "ref": ["numpy==1.0.0", None, None],
        }
    )
    out = python.repro_install_deps_py(deps, tmp_path)
    assert asked == ["numpy==1.0.0", "numpy", "pandas", "nosuch"]
    assert out["installed"].tolist() == [True, True, True]
    assert out["version_note"].tolist() == [
        "the pinned version numpy==1.0.0 could not be installed, so the current one was",
        "",
        "",
    ]
    assert "version_note" in python.repro_install_deps_py(pd.DataFrame(), tmp_path).columns


def test_a_python_error_of_no_known_kind_is_runtime() -> None:
    # as for R (P2-16; it was NA)
    assert python._classify_py_error("Killed", [])[1] == "runtime"
    assert python._classify_py_error("ValueError: bad", [])[1] == "ValueError"


def test_checklist_section_names_the_missing_package_in_every_form() -> None:
    # and says when no script was started (P2-17)
    tb = pd.DataFrame(
        {
            "file_name": ["a.R"],
            "run_order": [1],
            "outcome": ["dependency_unavailable"],
            "not_runnable_reason": [None],
            "unresolved_inputs": [None],
            "setwd_removed": [0],
        }
    )

    def row_for(error: str | None, stderr: str) -> str:
        rr = pd.DataFrame(
            {
                "file_name": ["a.R"],
                "outcome": ["dependency_unavailable"],
                "stderr": [stderr],
                "error": [error],
            }
        )
        return str(section._repro_checklist_section(tb, rr, install_missing=True))

    assert "It needs the R package ecodeal," in row_for("there is no package called 'ecodeal'", "")
    assert "It needs the R package see," in row_for(
        None, "Error: Package `see` required for this function to work.\nExecution halted"
    )
    assert "It needs the R package rnaturalearthdata," in row_for(
        None, "Error: The rnaturalearthdata package needs to be installed.\nExecution halted"
    )
    assert "It needs the R package broom.helpers," in row_for(
        None,
        'Error in `f()`:\n! The package "broom.helpers" (>= 1.20.0) is required.\nExecution halted',
    )
    # no script was started: the opening sentence does not say they were run
    tb2 = pd.DataFrame(
        {
            "file_name": ["a.R", "c.py"],
            "run_order": [1, 2],
            "outcome": ["skipped_missing_inputs"] * 2,
            "not_runnable_reason": [None, None],
            "unresolved_inputs": ["data.csv", "x.csv"],
            "setwd_removed": [0, 0],
        }
    )
    rr2 = pd.DataFrame(
        {
            "file_name": tb2["file_name"],
            "outcome": tb2["outcome"],
            "stderr": [None, None],
            "error": [None, None],
        }
    )
    out = str(section._repro_checklist_section(tb2, rr2))
    assert "We started none of the paper's 1 R script and 1 Python script" in out
    assert "We ran the paper's" not in out


def test_patterns_built_from_deposit_text_are_escaped() -> None:
    # "README (v1.2)" has the "extension" "2)", which made the pattern invalid; a function
    # defined as "[.myclass" or %||% did too, or matched any "(" (0.4.4.41)
    from metacheck.repro.runsupport import _repro_function_users
    from metacheck.repro.software import _name_regex

    sd = pd.DataFrame(
        {
            "file_name": ["README (v1.2)", "x.wav"],
            "file_location": [None, None],
            "file_url": ["https://zenodo.org/f/1", "https://zenodo.org/f/2"],
            "file_size": [10, 10],
        }
    )
    assert layout._repro_named_files(sd, ['f <- list.files(pattern = "\\.wav$")']) == [False, True]
    code = {
        "f.R": ["`%||%` <- function(a, b) if (is.null(a)) b else a"],
        "u.R": ["y <- g(1)"],
    }
    assert _repro_function_users("f.R", ["%||%"], code) == []
    # unescaped, "%||%" held an empty alternative, which matched any "(" after a space
    code["u.R"] = ["y <- (1 + 2)"]
    assert _repro_function_users("f.R", ["%||%"], code) == []
    code["u.R"] = ["y <- my.fun(1)"]
    assert _repro_function_users("f.R", ["my.fun"], code) == ["u.R"]
    assert _name_regex("?x_{a}.csv") is not None


def test_run_scripts_reads_a_scripts_own_error_about_a_time_out_as_an_error(
    rscript: str, tmp_path: Path
) -> None:
    # the words "timed out" in the script's own error message made the outcome timed_out,
    # as if the script had run past the time limit (P-1)
    (tmp_path / "own_message.R").write_text('stop("the request to the server timed out")\n')
    (tmp_path / "too_slow.R").write_text("Sys.sleep(60)\n")

    def tbl(name: str) -> pd.DataFrame:
        return pd.DataFrame(
            {"file_name": [name], "script_path": [str(tmp_path / name)], "run_dir": [str(tmp_path)]}
        )

    out = core.repro_run_scripts(tbl("own_message.R"), order=["own_message.R"], timeout=60)
    assert out["outcome"].tolist() == ["errored"]
    assert out["error_type"].tolist() == ["runtime"]
    assert "the request to the server timed out" in out["error"].iloc[0]
    # a script that does run past the limit is still timed_out
    slow = core.repro_run_scripts(tbl("too_slow.R"), order=["too_slow.R"], timeout=5)
    assert slow["outcome"].tolist() == ["timed_out"]


def test_py_error_class_reads_why_a_python_script_stopped() -> None:
    # P2-20 (one function for both Python runners); P2-16: no known kind is "runtime"
    from metacheck.repro.python import _classify_py_error

    out = _classify_py_error("Traceback\n  File x\nNameError: name 'd' is not defined\n", [])
    assert out[:3] == ("NameError: name 'd' is not defined", "undefined_variable", "d")
    # Python 2 writes the module without quotes; the pip name is what was installed
    out = _classify_py_error("ImportError: No module named sklearn.linear_model", ["scikit-learn"])
    assert out[1] == "dependency_unavailable" and out[3] is True
    assert _classify_py_error("ValueError: bad", [])[1] == "ValueError"
    assert _classify_py_error("Killed", [])[1] == "runtime"
