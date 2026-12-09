"""Module tests ported from metacheck 0.5.2.26's test-module-reproducibility_check.R (round 2)."""

from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.repro import python as rpython

pytestmark = pytest.mark.filterwarnings("ignore::metacheck.core.errors.PytacheckWarning")


def test_a_python_file_other_files_import_is_not_run_on_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # it was run on its own and its result then discarded (P2-2)
    (tmp_path / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "main.py").write_text("import helper\nprint(helper.VALUE)\n", encoding="utf-8")
    (tmp_path / "data.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    started: list[str] = []
    run_scripts = rpython.repro_run_scripts_py

    def spy(run_tbl: pd.DataFrame, *args: Any, **kwargs: Any) -> pd.DataFrame:
        started.extend(run_tbl["file_name"].tolist())
        return run_scripts(run_tbl, *args, **kwargs)

    monkeypatch.setattr(rpython, "repro_run_scripts_py", spy)
    mo = module_run(
        pc.test_paper(),
        "reproducibility_check",
        local_path=str(tmp_path),
        execute=True,
        sandbox="process",
    )
    assert started == ["main.py"]
    rr = mo.get("run_results").set_index("file_name")["outcome"]
    assert rr["main.py"] == "ran_ok"
    assert rr["helper.py"] == "run_by_import"


def test_a_python_script_that_needs_a_person_is_not_counted_as_failed_on_an_undefined_name(
    tmp_path: Path,
) -> None:
    # asks for input, which gives an EOFError, and stops on a NameError while handling it;
    # it kept its kind of error (P2-5), and the Python report did not name it (P2-16)
    (tmp_path / "asks.py").write_text(
        "try:\n    answer = input('Which file? ')\nexcept EOFError:\n    print(no_such_name)\n",
        encoding="utf-8",
    )
    (tmp_path / "data.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mo = module_run(
            pc.test_paper(),
            "reproducibility_check",
            local_path=str(tmp_path),
            execute=True,
            sandbox="process",
            timeout=60,
        )
    rr = mo.get("run_results")
    assert rr["outcome"].tolist() == ["needs_a_person"]
    assert rr["error_type"].isna().all()
    report = "\n".join(str(x) for x in mo.report)
    assert "failed on an undefined name" not in report
    assert "**1 script needs a person** to answer a question or use an app" in report
    assert "asks.py. Reading the answer from a file or an argument, with a default" in report


def test_a_python_package_is_still_installed_when_a_folder_of_the_deposit_has_its_name(
    tmp_path: Path,
) -> None:
    # matplotlib/main.py made "matplotlib" one of the repository's own modules (P2-8)
    (tmp_path / "matplotlib").mkdir()
    (tmp_path / "matplotlib" / "main.py").write_text(
        "import matplotlib.pyplot as plt\nprint(1)\n", encoding="utf-8"
    )
    (tmp_path / "data.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mo = module_run(pc.test_paper(), "reproducibility_check", local_path=str(tmp_path))
    assert mo.summary_table["repro_deps"].tolist() == [1]


def test_stata_logs_and_mplus_output_give_their_result_tables(tmp_path: Path) -> None:
    # the three kinds of output files are read by one function (P2-21)
    (tmp_path / "log.smcl").write_text(
        "\n".join(
            [
                "{smcl}",
                "{com}. summarize congruent incongruent",
                "",
                "{txt}    Variable {c |}        Obs        Mean    Std. dev.       Min        Max",
                "{hline 13}{c +}{hline 57}",
                "{space 3}congruent {c |}{res}        131    15.10411    4.118164      8.63     27.226",
                "{txt}{space 1}incongruent {c |}{res}        131    23.00398    4.783391    13.556     38.891",
                "{txt}",
            ]
        )
        + "\n"
    )
    (tmp_path / "model.out").write_text(
        "\n".join(
            [
                "Mplus VERSION 8.8",
                "",
                "INPUT INSTRUCTIONS",
                "",
                "  MODEL: incongruent ON congruent;",
                "",
                "MODEL RESULTS",
                "",
                "                                                    Two-Tailed",
                "                    Estimate       S.E.  Est./S.E.    P-Value",
                "",
                " INCONGRUENT ON",
                "    CONGRUENT          0.432      0.093      4.645      0.000",
                "",
            ]
        )
        + "\n"
    )
    # these two give no tables: a log without commands, and a file that only has the
    # extension of Mplus output
    (tmp_path / "empty.smcl").write_text("{smcl}\n")
    (tmp_path / "other.out").write_text("not output of Mplus\n")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mo = module_run(
            pc.test_paper(), "reproducibility_check", local_path=str(tmp_path), local_only=True
        )
    so = mo.get("stat_output")
    assert [s["file"] for s in so] == ["log.smcl", "model.out"]
    assert all(s["n_tables"] > 0 and len(s["long"]) > 0 for s in so)
    report = "\n".join(str(x) for x in mo.report)
    assert "1 Stata output log (\u0060.smcl\u0060) is present" in report
    assert "1 Mplus output file (\u0060.out\u0060) is present" in report


def test_modifications_list_only_the_paths_that_were_changed(tmp_path: Path) -> None:
    # a path that works as written got a row whose new path was the old one (E-14)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "scores.csv").write_text('"a"\n1\n2\n3\n')
    (tmp_path / "data" / "other.csv").write_text('"b"\n1\n2\n3\n')
    (tmp_path / "analysis.R").write_text(
        'd <- read.csv("data/scores.csv")\n'
        'e <- read.csv("C:/Users/author/project/data/other.csv")\n'
    )
    (tmp_path / "analysis.py").write_text(
        "import pandas as pd\n"
        'd = pd.read_csv("data/scores.csv")\n'
        'e = pd.read_csv("C:/Users/author/project/data/other.csv")\n'
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mo = module_run(
            pc.test_paper(), "reproducibility_check", local_path=str(tmp_path), local_only=True
        )
    mods = mo.get("modifications")
    rw = mods[mods["change_type"] == "path_rewrite"]
    assert set(rw["file_name"]) == {"analysis.R", "analysis.py"}
    assert rw["detail"].unique().tolist() == [
        '"C:/Users/author/project/data/other.csv" -> "data/other.csv"'
    ]
    assert len(rw) == int(mo.table["paths_rewritten"].sum())
