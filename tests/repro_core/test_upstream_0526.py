"""Tests ported from metacheck 0.5.2.26's tests/testthat/test-reproducibility_check.R."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from metacheck.repro import core
from metacheck.repro.core import _repro_classify_install_message
from metacheck.repro.docker import _repro_elsewhere_not_reached
from metacheck.repro.layout import (
    _repro_place_from_deposit,
    _repro_placed_text,
    _repro_sandbox_names,
    _repro_slash_rows,
)


def _empty_rw() -> pd.DataFrame:
    return core._rewrite_frame([])


def test_apply_rewrites_replaces_a_call_written_over_several_lines() -> None:
    def rewrite(code: list[str]) -> list[str | None]:
        refs = core._repro_format_call_refs(code)
        rw = pd.DataFrame(
            {
                "ref": refs["call_text"],
                "matched": True,
                "ambiguous": False,
                "target": "data/x.csv",
                "is_call": True,
            }
        )
        return core._repro_apply_rewrites(code, rw)

    assert rewrite(['d <- read.csv(sprintf("C:/Users/me/proj/%s/x.csv",', "  sub))", "y <- 2"]) == [
        'd <- read.csv("data/x.csv")',
        "",
        "y <- 2",
    ]
    # with a comment and an empty line inside the call
    code = [
        'd <- read.csv(sprintf("C:/Users/me/proj/%s/x.csv", # the folder',
        "",
        "  # the name",
        "  sub))",
        "y <- 2",
    ]
    assert rewrite(code) == ['d <- read.csv("data/x.csv")', "", "", "", "y <- 2"]
    # what follows the call on its last line stays on the line of the new path
    code = ['d <- sprintf("C:/Users/me/proj/%s/x.csv",', "  sub) |> read.csv()", "y <- 2"]
    assert rewrite(code) == ['d <- "data/x.csv" |> read.csv()', "", "y <- 2"]
    # a call on one line, twice in the script
    code = [
        'a <- read.csv(sprintf("C:/p/%s/x.csv", sub))',
        'b <- read.csv(sprintf("C:/p/%s/x.csv", sub))',
    ]
    assert rewrite(code) == ['a <- read.csv("data/x.csv")', 'b <- read.csv("data/x.csv")']


def test_run_order_orders_file_names_with_a_number_of_more_than_nine_digits() -> None:
    names = ["run_20240131120000.R", "run_20230131120000.R", "notes.R"]
    files = pd.DataFrame({"file_name": names})
    for col in ("reads", "writes", "sources"):
        files[col] = [[], [], []]
    out = core.repro_run_order(files)
    order = dict(zip(out["file_name"], out["order"], strict=True))
    assert order["run_20230131120000.R"] < order["run_20240131120000.R"] < order["notes.R"]


def test_write_scripts_redirects_a_write_call_that_has_a_comment_inside_it(tmp_path: Path) -> None:
    code = {
        "analysis.R": ["write.csv(x, # the table", '  "C:/Users/me/results/out.csv")', "y <- 2"]
    }
    plan = pd.DataFrame({"file_name": ["analysis.R"], "target_path": ["analysis.R"]})
    out = core.repro_write_scripts(code, {"analysis.R": _empty_rw()}, plan, tmp_path)
    written = Path(out["script_path"].iloc[0]).read_text(encoding="utf-8").split("\n")
    assert "output/out.csv" in "\n".join(written)
    assert not any("C:/Users/me/results" in x for x in written)
    assert "y <- 2" in written


def test_redirect_writes_takes_a_variable_for_a_path_only_when_it_is_given_one() -> None:
    code = [
        'processed_data <- read.csv("../data/raw.csv")',
        "processed_data$z <- processed_data$x + processed_data$y",
        'write.csv(processed_data, "../data/clean.csv", row.names = FALSE)',
    ]
    res = core._repro_redirect_writes(code, "R")
    assert res["replacement"].tolist() == [
        'write.csv(processed_data, "{{REPRO_OUTPUT}}clean.csv", row.names = FALSE)'
    ]
    assert res["target"].tolist() == ["../data/clean.csv"]
    # a quoted string or a built path still makes a path variable
    res = core._repro_redirect_writes(
        [
            'out <- "results/a.csv"',
            'f <- paste0("results/", id, ".rds")',
            "write.csv(d, out)",
            "saveRDS(d, f)",
        ],
        "R",
    )
    assert res["redirected_name"].tolist() == ["out.csv", "f.rds"]
    assert res["target"].isna().all()
    res = core._repro_redirect_writes(
        ['df = pd.read_csv("../data/raw.csv")', 'df.to_csv("../data/clean.csv")'], "Python"
    )
    assert res["replacement"].tolist() == ['to_csv("{{REPRO_OUTPUT}}clean.csv")']


def test_write_leaves_counts_a_relative_write_from_the_scripts_folder() -> None:
    wr = core._repro_redirect_writes(
        [
            'write.csv(d, "../data/clean.csv")',
            'write.csv(d, "../../elsewhere.csv")',
            'write.csv(d, "C:/Users/a/x.csv")',
            'write.csv(d, "~/x.csv")',
            'write.csv(d, "out/x.csv")',
            'ggsave(paste0("../figs/", n, ".png"))',
            'ggsave(paste0("../../figs/", n, ".png"))',
        ],
        "R",
    )
    assert core._repro_write_leaves(wr, "code") == [False, True, True, True, False, False, True]
    assert core._repro_write_leaves(wr, ".") == [True, True, True, True, False, True, True]
    assert core._repro_write_leaves(wr, "a/b") == [False, False, True, True, False, False, False]


def test_write_scripts_keeps_a_write_to_dotdot_inside_the_package(tmp_path: Path) -> None:
    code = {
        "clean.R": [
            'd <- read.csv("../data/raw.csv")',
            'write.csv(d, "../data/clean.csv", row.names = FALSE)',
            'write.csv(d, "../../elsewhere.csv")',
            'saveRDS(d, "/home/author/d.rds")',
        ]
    }
    rw = {"clean.R": core.repro_rewrite_paths(code["clean.R"], "clean.R", None)}
    out = core.repro_write_scripts(
        code,
        rw,
        None,
        tmp_path,
        writes_in_place=True,
        script_paths=["code/clean.R"],
        run_dirs=["code"],
    )
    txt = (tmp_path / "code" / "clean.R").read_text(encoding="utf-8").split("\n")
    assert txt[1] == 'write.csv(d, "../data/clean.csv", row.names = FALSE)'
    assert txt[2] == 'write.csv(d, "../output/elsewhere.csv")'
    assert txt[3] == 'saveRDS(d, "../output/d.rds")'
    assert out["writes_redirected"].tolist() == [
        "../../elsewhere.csv -> ../output/elsewhere.csv; /home/author/d.rds -> ../output/d.rds"
    ]
    rows = _repro_slash_rows(out)
    assert rows is not None
    assert rows["change_type"].tolist() == ["write_redirected", "write_redirected"]
    assert rows["detail"].tolist() == [
        "../../elsewhere.csv -> ../output/elsewhere.csv",
        "/home/author/d.rds -> ../output/d.rds",
    ]
    # a write at the top of a package is judged from there
    core.repro_write_scripts(code, rw, None, tmp_path, writes_in_place=True)
    top = (tmp_path / "clean.R").read_text(encoding="utf-8").split("\n")
    assert top[1].startswith('write.csv(d, "output/clean.csv"')


def test_a_path_the_deposit_holds_whole_under_one_folder_brings_its_top_folder(
    tmp_path: Path,
) -> None:
    root = tmp_path
    for i in (1, 2, 3):
        (root / "zip/Data" / f"net{i}").mkdir(parents=True)
        (root / "zip/Data" / f"net{i}" / "M_inc.csv").write_text(f"net{i}\n", encoding="utf-8")
    (root / "zip/Data/readme.txt").write_text("x\n", encoding="utf-8")
    (root / "zip/code").mkdir()
    before = _repro_sandbox_names(root)
    res = pd.DataFrame(
        {
            "file_name": ["loop.R"],
            "outcome": ["errored"],
            "stderr": [""],
            "error": ["cannot open file 'Data/net1/M_inc.csv': No such file or directory"],
        }
    )
    run_tbl = pd.DataFrame({"file_name": ["loop.R"], "run_dir": [str(root / "zip/code")]})
    placed = _repro_place_from_deposit(res, run_tbl, root, before)
    assert placed["from"].tolist() == ["zip/Data/net1/M_inc.csv", "zip/Data/"]
    assert placed["to"].tolist() == ["zip/code/Data/net1/M_inc.csv", "zip/code/Data/"]
    assert placed["file"].tolist() == ["M_inc.csv", "Data/"]
    assert (root / "zip/code/Data/net2/M_inc.csv").read_text(encoding="utf-8").strip() == "net2"
    assert (root / "zip/code/Data/readme.txt").exists()
    txt = _repro_placed_text(placed)
    assert "the folder `zip/Data/` to `zip/code/Data/`" in txt
    assert "copied it there" in txt
    # nothing left to copy the second time
    assert len(_repro_place_from_deposit(res, run_tbl, root, before)) == 0
    # over the cap: the file alone
    import shutil

    shutil.rmtree(root / "zip/code/Data")
    capped = _repro_place_from_deposit(res, run_tbl, root, before, folder_cap=3)
    assert capped["file"].tolist() == ["M_inc.csv"]
    shutil.rmtree(root / "zip/code/Data")
    res["error"] = "cannot open file 'M_inc.csv': No such file or directory"
    assert len(_repro_place_from_deposit(res, run_tbl, root, before)) == 0
    (root / "zip/only.csv").write_text("x\n", encoding="utf-8")
    before = _repro_sandbox_names(root)
    res["error"] = "cannot open file 'input/only.csv': No such file or directory"
    one = _repro_place_from_deposit(res, run_tbl, root, before)
    assert one["to"].tolist() == ["zip/code/input/only.csv"]


def test_a_cran_package_the_second_pass_did_not_reach_says_so() -> None:
    tbl = pd.DataFrame(
        {
            "package": ["Smisc", "jnsa9", "sp", "fine", "far", "later"],
            "source": ["cran"] * 5 + ["github"],
            "installed": [False, False, False, True, False, False],
            "message": [
                "package 'Smisc' is not available for this version of R",
                "package 'jnsa9' is not available; found nowhere else: not on Bioconductor",
                "compilation failed",
                "",
                "package 'far' is not available",
                "cannot open URL",
            ],
            "elsewhere": ["not tried", "round 2", "not tried", "not tried", "round 1", "not tried"],
        }
    )
    out = _repro_elsewhere_not_reached(tbl, {"status": None, "timeout": True}, 300)
    assert "elsewhere" not in out.columns
    msg = out["message"].tolist()
    assert msg[0].endswith(
        "is not available for this version of R; not tried on Bioconductor, in the CRAN Archive "
        "or elsewhere: the install's time limit of 300 s was reached first"
    )
    assert (
        "; the search on Bioconductor, in the CRAN Archive and elsewhere was cut off: the "
        "install's time limit of 300 s" in msg[4]
    )
    assert [msg[i] for i in (1, 2, 3, 5)] == [tbl["message"][i] for i in (1, 2, 3, 5)]
    assert _repro_classify_install_message(msg[0]) == _repro_classify_install_message(
        tbl["message"][0]
    )
    done = _repro_elsewhere_not_reached(tbl, {"status": 0, "timeout": False}, 300)
    assert done["message"].tolist() == tbl["message"].tolist()
    assert "elsewhere" not in done.columns
    assert (
        "the install could not be started"
        in _repro_elsewhere_not_reached(tbl, None, 300)["message"].iloc[0]
    )
    stopped = _repro_elsewhere_not_reached(tbl, {"status": 137, "timeout": False}, 300)
    assert "the install stopped first (status 137)" in stopped["message"].iloc[0]
    no_col = tbl.drop(columns=["elsewhere"])
    assert _repro_elsewhere_not_reached(no_col, {"status": None, "timeout": True}, 300).equals(
        no_col
    )
    padded = pd.concat(
        [
            tbl.iloc[[0]],
            pd.DataFrame(
                {
                    "package": ["zz"],
                    "source": ["cran"],
                    "installed": [False],
                    "message": ["docker install timed out after 300s"],
                    "elsewhere": [None],
                }
            ),
        ],
        ignore_index=True,
    )
    got = _repro_elsewhere_not_reached(padded, {"status": None, "timeout": True}, 300)
    assert got["message"].iloc[1] == "docker install timed out after 300s"
