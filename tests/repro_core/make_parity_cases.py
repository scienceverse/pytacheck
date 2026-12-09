"""Generate ``parity/cases/repro_core.yaml``.

Run ``python tests/repro_core/make_parity_cases.py``, then
``python -m parity generate --area repro_core``. Cases that need files, a
sandbox or R on the Python side go through ``parity_support.run`` (Python)
and ``parity_helpers.R`` (R).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

OUT = Path(__file__).resolve().parents[2] / "parity" / "cases" / "repro_core.yaml"
RUN = "tests.repro_core.parity_support.run"
CORE = "metacheck.repro.core"
DOCKER = "metacheck.repro.docker"
TABLES = "metacheck.repro.tables"
HELPERS = 'source("tests/repro_core/parity_helpers.R", local = TRUE)'


class Dumper(yaml.SafeDumper):
    pass


def _str(d: yaml.SafeDumper, s: str) -> yaml.Node:
    return d.represent_scalar("tag:yaml.org,2002:str", s, style='"')


Dumper.add_representer(str, _str)

cases: list[dict[str, Any]] = []


def chr_(*xs: Any) -> dict[str, Any]:
    return {"$chr": list(xs)}


def case(id_: str, r: str, py: str, args: dict[str, Any], **kw: Any) -> None:
    cases.append({"id": id_, "r": r, "py": py, "args": args, **kw})


def expr(id_: str, r_code: str, py_code: str, **kw: Any) -> None:
    """A case computed by R code (with the helpers) and a Python ``lambda m: ...``."""
    cases.append(
        {
            "id": id_,
            "r": "identity",
            "py": RUN,
            "args": {"x": {"$expr": {"r": f"{{ {HELPERS}; {r_code} }}", "py": py_code}}},
            **kw,
        }
    )


# ---------------------------------------------------------------------------
# repro_dependencies()
# ---------------------------------------------------------------------------


def deps(id_: str, code: Any, **args: Any) -> None:
    case(
        f"repro_dependencies.{id_}",
        "repro_dependencies",
        f"{CORE}.repro_dependencies",
        {"code_text": code, **args},
    )


deps("library_require", chr_("library(dplyr)", "require(ggplot2)"))
deps("namespace_base", "x <- stats::sd(1:10)")
deps("base_and_cran", chr_("library(stats)", "library(dplyr)"))
deps("github_ref", chr_("library(ggplot2)", "remotes::install_github('tidyverse/ggplot2@v3.4.0')"))
deps(
    "url_source",
    chr_(
        "library(pkgname)",
        'install.packages("https://example.org/src/contrib/pkgname_1.0.tar.gz")',
    ),
)
deps(
    "pooled_github_over_cran",
    {"$list": [chr_("library(ggplot2)", "remotes::install_github('tidyverse/ggplot2')")]},
)
deps(
    "pooled_files",
    {
        "$list": [
            chr_("library(dplyr)", "library(lattice)", "x <- grid::unit(1, 'npc')"),
            chr_("library(ggplot2)", "remotes::install_github('tidyverse/ggplot2@main')"),
            chr_("library(ggplot2)", "library(edgeR)", "library(zzz)", "library(Matrix)"),
            chr_("# nothing here"),
            chr_("library(pkgname)", "install.packages('https://x.org/pkgname_2.1.tar.gz')"),
            chr_("library(pkgname)", "library(Abc)", "library(abc)"),
        ]
    },
)
deps("null", {"$null": True})
deps("python_lang", "library(dplyr)", lang="Python")
deps("empty", {"$chr": []})
deps("no_packages", chr_("x <- 1", "y <- x + 2"))
deps("bioc", chr_("library(edgeR)", "library(dplyr)"))
deps("bioc_github", chr_("library(edgeR)", "remotes::install_github('Bioconductor/edgeR')"))
# issue #421: a package-list variable is resolved to its literal names, or dropped
deps(
    "loop_variable",
    chr_(
        'list.packages <- c("activity", "bbmle")',
        "for (req.lib in list.packages) {",
        "  if (!require(req.lib, character.only = TRUE)) install.packages(req.lib)",
        "}",
    ),
)
deps(
    "loop_variable_unresolved",
    chr_(
        "for (req.lib in list.packages) {",
        "  if (!require(req.lib, character.only = TRUE)) install.packages(req.lib)",
        "}",
        "library(dplyr)",
    ),
)
deps(
    "lapply_variable",
    chr_(
        'pkgs <- c("psych", "car")',
        "invisible(lapply(pkgs, library, character.only = TRUE))",
        "pacman::p_load(char = pkgs)",
    ),
)
deps(
    "mixed",
    chr_(
        "# library(commented)",
        "pacman::p_load(tidyr, purrr)",
        'suppressPackageStartupMessages(library("lme4"))',
        "if (!requireNamespace('car', quietly = TRUE)) install.packages('car')",
        "library(lattice); library(Matrix)",
        "devtools::install_github(\"user/mypkg@v0.1\", upgrade = 'never')",
        "library(mypkg)",
        "x <- utils::head(mtcars)",
        "library(tools)",
    ),
)
deps(
    "two_github_refs",
    chr_(
        "remotes::install_github('a/foo')",
        "remotes::install_github('b/foo@dev')",
        "library(foo)",
        "install.packages('http://x.org/src/foo_1.2.tar.gz')",
    ),
)

# ---------------------------------------------------------------------------
# .repro_format_call_refs() / .repro_simple_string_vars() / .repro_redirect_writes()
# ---------------------------------------------------------------------------


def fcr(id_: str, code: Any) -> None:
    case(
        f"repro_format_call_refs.{id_}",
        "metacheck:::.repro_format_call_refs",
        f"{CORE}._repro_format_call_refs",
        {"code_text": code},
    )


fcr("sprintf_resolved", chr_('wd <- "exp1"', 'd <- read.csv(sprintf("%s_data.csv", wd))'))
fcr(
    "sprintf_two_vars",
    chr_(
        'wd <- "/Users/me/proj"',
        "wd_data <- 'data'",
        'wd_data <- "raw"   # reassigned',
        'x <- read_csv(sprintf("%s/%s/x.csv", wd, wd_data))',
    ),
)
fcr("unresolved_var", chr_('x <- read.csv(paste0(dir_var, "/scores.csv"))'))
fcr("paste_first_quoted", chr_('x <- read.csv(paste0("data/", "scores.csv", sep = ""))'))
fcr("file_path", chr_('base <- "raw"', 'y <- readRDS(file.path("%s/m.rds", base))'))
fcr("format_spec_skipped", chr_('cat(sprintf("%.2e", est))', 'cat(sprintf("%05.2f", x), "\\n")'))
fcr("no_trailing_args", chr_('d <- read.csv(sprintf("Exp1A_Data.txt"))'))
fcr("nested_parens", chr_('d <- read.csv(sprintf("%s.csv", paste0(a, b)))'))
fcr("unbalanced", chr_('d <- read.csv(sprintf("%s.csv", wd'))
fcr(
    "count_mismatch",
    chr_('wd <- "a"', 'd <- read.csv(sprintf("%s/%s.csv", wd))', 'e <- sprintf("%d.csv", wd)'),
)
fcr(
    "multi_line_and_comments",
    chr_(
        "# sprintf('%s.csv', commented)",
        'dir <- "d"',
        "x <- read.csv(",
        '  sprintf("%s/one.csv",',
        "          dir))",
        'y <- paste("no extension here", dir)',
        "z <- paste0('it''s.csv', dir)",
    ),
)
fcr("escaped_quote", chr_('p <- "q"', 'read.csv(sprintf("a\\"b%s.csv", p))'))
fcr("empty", {"$chr": []})
fcr("null", {"$null": True})
fcr("backslash_value", chr_('wd <- "C:\\\\data"', 'read.csv(sprintf("%s/x.csv", wd))'))

case(
    "repro_simple_string_vars.basic",
    "metacheck:::.repro_simple_string_vars",
    f"{CORE}._repro_simple_string_vars",
    {
        "code_text": chr_(
            'a <- "one"',
            "b = 'two'",
            'a <<- "three"',
            'c <- paste0("x", "y")',
            '  d <- "indented"',
            'e <- "esc\\"aped"',
            ".f <- 'dot'",
            'b <- "four"  ',
        )
    },
)
case(
    "repro_simple_string_vars.none",
    "metacheck:::.repro_simple_string_vars",
    f"{CORE}._repro_simple_string_vars",
    {"code_text": chr_("x <- 1", "y <- f()")},
)


def rw(id_: str, code: Any) -> None:
    case(
        f"repro_redirect_writes.{id_}",
        "metacheck:::.repro_redirect_writes",
        f"{CORE}._repro_redirect_writes",
        {"code_text": code},
    )


rw("literal", chr_('write.csv(x, "results/out.csv")'))
rw("named_arg", chr_('write.csv(x, file = "../Data/Cleaned/x.csv", row.names = FALSE)'))
rw(
    "variable",
    chr_(
        'cleaned_file_name <- paste0("../Data/Cleaned/task_level_", Sys.Date(), ".csv")',
        "write.csv(cleaned_file_name, x = df)",
        "saveRDS(model, file = out_rds)",
        'out_rds <- "models/m.rds"',
    ),
)
rw(
    "inline_pipe",
    chr_(
        "df %>%",
        '  write.csv(paste0("dir/", Sys.Date(), ".csv"), row.names = FALSE)',
        'ggsave(filename = file.path("figs", "fig1.png"), plot = p)',
    ),
)
rw(
    "no_target",
    chr_(
        "write.csv(x, path)",
        "save.image()",
        'writeLines("hello")',
        'export(d, "notes")',
        "fwrite(dt, f(x))",
    ),
)
rw(
    "several",
    chr_(
        'save(a, b, file = "ab.RData")',
        "save.image('ws.RData')",
        'write_csv(res, "C:\\\\out\\\\res.csv")',
        'writexl::write_xlsx(list(a = d), "t.xlsx")',
        "# write.csv(x, 'commented.csv')",
        'fwrite(dt, "big.csv.gz")',
        'data.table::fwrite(dt, sprintf("%s.tsv", nm))',
    ),
)
rw("unbalanced", chr_('write.csv(x, "a.csv"'))
rw("empty", {"$chr": []})
rw("none", chr_("x <- 1"))

# ---------------------------------------------------------------------------
# repro_rewrite_paths()
# ---------------------------------------------------------------------------


def rp(id_: str, code: Any, file_name: str, plan: Any, **args: Any) -> None:
    case(
        f"repro_rewrite_paths.{id_}",
        "repro_rewrite_paths",
        f"{CORE}.repro_rewrite_paths",
        {"code_text": code, "file_name": file_name, "plan": plan, **args},
    )


PLAN_1 = {
    "$df": {
        "file_name": ["demographics.csv"],
        "target_path": ["study-ex1/data/study-demographics_data.csv"],
        "current_path": ["ex1/demographics.csv"],
    }
}
PLAN_2 = {
    "$df": {
        "file_name": ["demographics.csv", "demographics.csv"],
        "target_path": [
            "study-ex1/data/study-demographics_data.csv",
            "study-ex2/data/study-demographics_data.csv",
        ],
        "current_path": ["ex1/demographics.csv", "ex2/demographics.csv"],
    }
}
rp("single_match", 'd <- read.csv("data/demographics.csv")', "ex1/analysis.R", PLAN_1)
rp(
    "unmatched",
    'd <- read.csv("data/not_in_plan.csv")',
    "ex1/analysis.R",
    {"$df": {"file_name": ["scores.csv"], "target_path": ["study-ex1/data/scores_data.csv"]}},
)
rp("study_group", 'd <- read.csv("demographics.csv")', "ex2/analysis.R", PLAN_2)
rp("still_ambiguous", 'd <- read.csv("demographics.csv")', "shared/analysis.R", PLAN_2)
rp("ref_names_group", 'd <- read.csv("Study2/demographics.csv")', "shared/analysis.R", PLAN_2)
rp(
    "same_target_twice",
    'd <- read.csv("demographics.csv")',
    "ex1/analysis.R",
    {
        "$df": {
            "file_name": ["demographics.csv", "demographics.csv"],
            "target_path": [
                "study-ex1/data/study-demographics_data.csv",
                "study-ex1/data/study-demographics_data.csv",
            ],
        }
    },
)
PLAN_CONV = {
    "$df": {
        "file_name": ["math.dta", "survey.sav"],
        "target_path": ["study-ex1/data/study-math_data.csv", "data/survey_data.csv"],
        "original_target": ["study-ex1/data/math.dta", None],
    }
}
rp("original_target", 'd <- haven::read_dta("math.dta")', "ex1/analysis.R", PLAN_CONV)
rp(
    "original_target_na",
    chr_('s <- haven::read_sav("survey.sav")', 'm <- read.csv("MATH.DTA")'),
    "analysis.R",
    PLAN_CONV,
)
rp(
    "sprintf_call",
    chr_('wd <- "exp1"', 'd <- read.csv(sprintf("%s_data.csv", wd))'),
    "ex1/analysis.R",
    {"$df": {"file_name": ["exp1_data.csv"], "target_path": ["study-ex1/data/exp1_data.csv"]}},
)
rp(
    "calls_mixed",
    chr_(
        'wd <- "raw"',
        'a <- read.csv(paste0(wd, "/demographics.csv"))',
        'b <- read.csv(sprintf("%s/unknown.csv", other))',
        'c <- read.csv(file.path("%s/scores.csv", wd))',
        'd <- read.csv("scores.csv")',
        'e <- read.csv("data\\\\Demographics.CSV")',
    ),
    "ex2/analysis.R",
    {
        "$df": {
            "file_name": ["demographics.csv", "demographics.csv", "scores.csv", "x.csv"],
            "target_path": [
                "study-ex1/data/study-demographics_data.csv",
                "study-ex2/data/study-demographics_data.csv",
                "data/scores_data.csv",
                None,
            ],
        }
    },
)
# the file string is not the first argument, with arguments after it: a
# runtime-built path whose whole call is rewritten (UPSTREAM_ISSUES U133;
# metacheck rewrites only the literal, giving "raw/<target>")
rp(
    "paste_sep_call",
    chr_('wd <- "raw"', 'd <- read.csv(paste(wd, "demographics.csv", sep = "/"))'),
    "ex1/analysis.R",
    PLAN_1,
)
rp(
    "na_and_empty_targets",
    chr_('a <- read.csv("x.csv")', 'b <- read.csv("y.csv")'),
    "analysis.R",
    {"$df": {"file_name": ["x.csv", "y.csv", "y.csv"], "target_path": [None, "", "data/y.csv"]}},
)
rp(
    "python_lang",
    'read.csv("a.csv")',
    "x.py",
    {"$df": {"file_name": ["a.csv"], "target_path": ["data/a.csv"]}},
    lang="Python",
)
rp("no_plan", 'read.csv("a.csv")', "x.R", {"$null": True})
rp("plan_missing_cols", 'read.csv("a.csv")', "x.R", {"$df": {"file_name": ["a.csv"]}})
rp("no_refs", "x <- 1", "x.R", PLAN_1)
expr(
    "repro_rewrite_paths.mirror_collapse",
    'repro_rewrite_paths(\'d <- read.csv("demographics.csv")\', "ex1/analysis.R",'
    ' data.frame(file_name = rep("demographics.csv", 3),'
    ' target_path = c("study-ex1/data/study-demographics_data.csv",'
    ' "study-ex3/data/study-demographics_data.csv", "study-ex1/data/study-demographics_data.csv")),'
    " structure_df = data.frame(file_name = c('a/demographics.csv', 'b/demographics.csv', 'c/demographics.csv'),"
    " file_location = file.path(rc_fixtures, c('mirror/a/demographics.csv', 'mirror/b/demographics.csv',"
    " 'mirror/c/demographics.csv'))))",
    "lambda m: m.core.repro_rewrite_paths('d <- read.csv(\"demographics.csv\")', 'ex1/analysis.R',"
    " m.pd.DataFrame({'file_name': ['demographics.csv'] * 3,"
    " 'target_path': ['study-ex1/data/study-demographics_data.csv',"
    " 'study-ex3/data/study-demographics_data.csv', 'study-ex1/data/study-demographics_data.csv']}),"
    " structure_df=m.pd.DataFrame({'file_name': ['a/demographics.csv', 'b/demographics.csv', 'c/demographics.csv'],"
    " 'file_location': ['tests/repro_core/fixtures/mirror/' + x for x in"
    " ['a/demographics.csv', 'b/demographics.csv', 'c/demographics.csv']]}))",
)
expr(
    "repro_rewrite_paths.mirror_tie",
    'repro_rewrite_paths(\'d <- read.csv("demographics.csv")\', "shared/analysis.R",'
    ' data.frame(file_name = c("a/demographics.csv", "b/demographics.csv"),'
    ' target_path = c("study-ex3/data/d.csv", "study-ex2/data/d.csv")),'
    " structure_df = data.frame(file_name = c('a/demographics.csv', 'b/demographics.csv'),"
    " file_location = file.path(rc_fixtures, c('mirror/a/demographics.csv', 'mirror/b/demographics.csv'))))",
    "lambda m: m.core.repro_rewrite_paths('d <- read.csv(\"demographics.csv\")', 'shared/analysis.R',"
    " m.pd.DataFrame({'file_name': ['a/demographics.csv', 'b/demographics.csv'],"
    " 'target_path': ['study-ex3/data/d.csv', 'study-ex2/data/d.csv']}),"
    " structure_df=m.pd.DataFrame({'file_name': ['a/demographics.csv', 'b/demographics.csv'],"
    " 'file_location': ['tests/repro_core/fixtures/mirror/a/demographics.csv',"
    " 'tests/repro_core/fixtures/mirror/b/demographics.csv']}))",
)

# ---------------------------------------------------------------------------
# repro_run_order()
# ---------------------------------------------------------------------------


def ro(
    id_: str, names: list[str], reads: Any, writes: Any, sources: Any, edges: Any = None
) -> None:
    def r_list(xs: Any) -> str:
        if xs is None:
            return "NULL"
        items = []
        for x in xs:
            if isinstance(x, str):
                items.append(f'"{x}"')
            elif not x:
                items.append("character(0)")
            else:
                items.append("c(" + ", ".join(f'"{v}"' for v in x) + ")")
        return "list(" + ", ".join(items) + ")"

    def py_list(xs: Any) -> str:
        return "None" if xs is None else repr([[x] if isinstance(x, str) else list(x) for x in xs])

    r_names = "c(" + ", ".join(f'"{n}"' for n in names) + ")"
    r_edges = (
        "NULL" if edges is None else "list(" + ", ".join(f'c("{a}", "{b}")' for a, b in edges) + ")"
    )
    expr(
        f"repro_run_order.{id_}",
        f"rc_run_order_full(rc_files_df({r_names}, {r_list(reads)}, {r_list(writes)},"
        f" {r_list(sources)}), {r_edges})",
        f"lambda m: m.run_order_full(m.files_df({names!r}, {py_list(reads)}, {py_list(writes)},"
        f" {py_list(sources)}), {edges!r})",
    )


E: list[str] = []
ro("read_after_write", ["analysis.R", "prep.R"], ["clean.csv", E], [E, "clean.csv"], [E, E])
ro("source_edge", ["main.R", "helper.R"], [E, E], [E, E], ["helper.R", E])
ro("numeric_prefix", ["1_analysis.R", "0_prep.R"], [E, E], [E, E], [E, E])
ro(
    "digit_runs",
    ["Exp2_1_import.R", "Exp1_02_preprocessing.R", "Exp1_2_models.R", "readme.R"],
    [E] * 4,
    [E] * 4,
    [E] * 4,
)
ro("cycle", ["a.R", "b.R"], ["b_out.csv", "a_out.csv"], ["a_out.csv", "b_out.csv"], [E, E])
ro(
    "cycle_partial",
    ["a.R", "b.R", "c.R", "d.R"],
    ["b_out.csv", "a_out.csv", E, "c.csv"],
    ["a_out.csv", "b_out.csv", "c.csv", E],
    [E, E, E, E],
)
ro("ambiguous", ["a.R", "b.R"], [E, E], [E, E], [E, E])
ro("solo", ["solo.R"], [E], [E], [E])
ro(
    "extra_edges",
    ["a.R", "b.R"],
    [E, E],
    [E, E],
    [E, E],
    [("b.R", "a.R"), ("a.R", "a.R"), ("zz.R", "a.R")],
)
ro(
    "fuzzy_source",
    ["201 - Analysis.R", "103 - Data Prep.R"],
    [E, E],
    [E, E],
    ["001 - data prep.R", E],
)
ro("exact_source", ["main.R", "helper.R"], [E, E], [E, E], ["helper.R", E])
ro(
    "ambiguous_fuzzy",
    ["main.R", "01_prep.R", "02_prep.R"],
    [E, E, E],
    [E, E, E],
    ["00_prep.R", E, E],
)
ro(
    "complex",
    ["R/c.R", "b.R", "R/a_b.R", "a.R", "a-b.R", "x/b.R", "big_20240823120000.R", "Z.R"],
    [["mid.csv", "RAW.CSV"], E, E, "final.csv", E, E, E, E],
    [E, "mid.csv", E, E, "final.csv", E, ["raw.csv", "final.csv"], E],
    [E, E, "b.r", E, E, "missing.R", E, "B.R"],
)
expr(
    "repro_run_order.no_io_columns",
    'rc_run_order_full(data.frame(file_name = c("2.R", "10.R", "b.R", "a.R")))',
    "lambda m: m.run_order_full(m.pd.DataFrame({'file_name': ['2.R', '10.R', 'b.R', 'a.R']}))",
)
case(
    "repro_run_order.empty",
    "repro_run_order",
    f"{CORE}.repro_run_order",
    {"files": {"$df": {"file_name": []}}},
)
case(
    "repro_run_order.null", "repro_run_order", f"{CORE}.repro_run_order", {"files": {"$null": True}}
)

case(
    "repro_normalize_basename.vector",
    "metacheck:::.repro_normalize_basename",
    f"{CORE}._repro_normalize_basename",
    {
        "b": chr_(
            "001 - data prep.R",
            "103 - Data Prep.R",
            "12.analysis_v2.Rmd",
            "noext",
            "2024_01_15 final.r",
            ".hidden.R",
            "a.tar.gz",
        )
    },
)

# ---------------------------------------------------------------------------
# repro_file_io() / repro_defined_vars()
# ---------------------------------------------------------------------------


def fio(id_: str, code_list: Any) -> None:
    case(
        f"repro_file_io.{id_}",
        "repro_file_io",
        f"{CORE}.repro_file_io",
        {"code_text_list": code_list},
    )


fio(
    "reads_writes",
    {
        "prep.R": chr_('dat <- read.csv("raw.csv")', 'write.csv(dat, "clean.csv")'),
        "analysis.R": chr_('dat <- read.csv("clean.csv")'),
    },
)
fio("source", {"main.R": chr_('source("helper.R")')})
fio("empty", {"$list": []})
fio(
    "mixed",
    {
        "a.R": chr_(
            "# read.csv('commented.csv')",
            'x <- readRDS("cache/model.rds")',
            'saveRDS(x, "cache/model.rds")',
            'source("R/Utils.R")',
            'source("R/Utils.R")',
            'd <- readxl::read_excel("Data\\\\Survey.xlsx")',
            'ggsave("fig.png", p)',
            'load("ws.RData"); save(x, file = "ws.RData")',
            'd2 <- read.csv("Survey.xlsx")',
        ),
        "b.R": chr_("x <- 1"),
        "c.R": chr_('WRITE.CSV(d, "upper.csv")', 'data.table::fwrite(d, "f.csv")'),
    },
)
fio("unnamed", {"$list": [chr_('read.csv("a.csv")'), chr_('write.csv(x, "a.csv")')]})


def dv(id_: str, code_list: Any) -> None:
    case(
        f"repro_defined_vars.{id_}",
        "repro_defined_vars",
        f"{CORE}.repro_defined_vars",
        {"code_text_list": code_list},
    )


dv("basic", {"a.R": chr_("x <- 1", "  y <- 2", "assign('z', 3)")})
dv(
    "variety",
    {
        "a.R": chr_(
            "x_1 = 5",
            "x_1 == 5",
            ".hidden <<- TRUE",
            'assign("dq", 1)',
            '  assign("indented", 2)',
            "f <- function() {",
            "  inner <- 1",
            "}",
            "# c <- 3",
            "x_1 <- 6",
            "1bad <- 2",
            "a.b<-3",
        ),
        "b.R": chr_("print(1)"),
    },
)
dv("empty", {"$list": []})

# ---------------------------------------------------------------------------
# repro_missing_inputs()
# ---------------------------------------------------------------------------


def mi(id_: str, refs: Any, structure_df: Any = None, skipped: Any = None) -> None:
    args: dict[str, Any] = {
        "refs": refs,
        "plan": {"$null": True},
        "structure_df": structure_df if structure_df is not None else {"$null": True},
    }
    if skipped is not None:
        args["skipped"] = skipped
    case(
        f"repro_missing_inputs.{id_}", "repro_missing_inputs", f"{CORE}.repro_missing_inputs", args
    )


mi("absent", "missing.csv")
mi("withheld", "big.csv", skipped={"$df": {"file_name": ["big.csv"], "file_size": [209715200]}})
mi(
    "withheld_no_size",
    chr_("big.csv", "huge.csv"),
    skipped={"$df": {"file_name": ["x/big.csv", "huge.csv"], "file_size": [None, "abc"]}},
)
mi("withheld_missing_size_col", "big.csv", skipped={"$df": {"file_name": ["big.csv"]}})
mi(
    "not_downloaded",
    "notdl.csv",
    structure_df={"$df": {"file_name": ["notdl.csv"], "file_location": [None]}},
)
mi(
    "similar",
    chr_(
        "data/Data.csv",
        "scores_v1.csv",
        "x.csv",
        "abcd.csv",
        "Data\\\\Survey.CSV",
        "demographics.csv",
        "notes.txt",
    ),
    structure_df={
        "$df": {
            "file_name": [
                "dir/data.xlsx",
                "scores_v2.csv",
                "y.csv",
                "abce.csv",
                "survey.csv",
                "demographix.csv",
                "notes2.txt",
            ],
            "file_location": [None, "", None, None, None, None, None],
        }
    },
)
mi("empty", {"$chr": []})
expr(
    "repro_missing_inputs.present",
    'repro_missing_inputs(c("demographics.csv", "gone.csv", "DEMOGRAPHICS.csv"), plan = NULL,'
    " structure_df = data.frame(file_name = c('study/demographics.csv', 'gone.csv'),"
    " file_location = c(file.path(rc_fixtures, 'layout/demographics.csv'), file.path(rc_fixtures, 'layout/gone.csv'))))",
    "lambda m: m.core.repro_missing_inputs(['demographics.csv', 'gone.csv', 'DEMOGRAPHICS.csv'], plan=None,"
    " structure_df=m.pd.DataFrame({'file_name': ['study/demographics.csv', 'gone.csv'],"
    " 'file_location': ['tests/repro_core/fixtures/layout/demographics.csv',"
    " 'tests/repro_core/fixtures/layout/gone.csv']}))",
)

# ---------------------------------------------------------------------------
# .repro_content_sniff() / .repro_is_jags_model()
# ---------------------------------------------------------------------------


def sniff(id_: str, code: Any) -> None:
    case(
        f"repro_content_sniff.{id_}",
        "metacheck:::.repro_content_sniff",
        f"{CORE}._repro_content_sniff",
        {"code_text": code},
    )


sniff("json", '{"x":{"material":"phong","data":[1,2,3]}}')
sniff("html_doctype", chr_("<!DOCTYPE html>", "<html><body>hi</body></html>"))
sniff("html_tag", chr_("  <HTML lang='en'>", "</html>"))
sniff("xml", chr_('<?xml version="1.0"?>', "<root></root>"))
sniff("r_block", chr_("{", "  x <- 1", "  y <- 2", "}", "print(x + y)"))
sniff("empty", {"$chr": []})
sniff("null", {"$null": True})
sniff("blank", chr_("   ", ""))
sniff("json_array", chr_("[", '  {"a": "}"},', '  {"b": "\\"q\\""}', "]", "   "))
sniff("json_small_tail", chr_('{"a": 1}', "#x"))
sniff("json_long_tail", chr_('{"a": 1}', "x <- 2"))
sniff("unclosed", chr_('{"a": [1, 2'))


def jags(id_: str, code: Any, **args: Any) -> None:
    case(
        f"repro_is_jags_model.{id_}",
        "metacheck:::.repro_is_jags_model",
        f"{CORE}._repro_is_jags_model",
        {"code_text": code, **args},
    )


jags("model_block", chr_("model {", "  psi ~ dlogis(0, 1)", "}"))
jags("model_after_comments", chr_("# JAGS model", "", "  model{", "}"))
jags("path_component", "x <- 1", file_name="study1/jags_script/conditional_model.R")
jags("path_windows", "x <- 1", file_name="study1\\BUGS_SCRIPT\\m.R")
jags(
    "calling_reference",
    "psi ~ dlogis(0,1)",
    file_name="model_def.R",
    other_code_text={"$list": [chr_('m <- rjags::jags.model(file = "model_def.R", data = d)')]},
)
jags(
    "calling_reference_r2jags",
    "psi ~ dlogis(0,1)",
    file_name="models/m1.txt",
    other_code_text={
        "$list": [
            chr_("x <- 1"),
            chr_(
                "fit <- R2jags::jags(data, inits, params, 'jags/m1.txt')",
                "fit2 <- run.jags('other.txt')",
            ),
        ]
    },
)
jags(
    "not_referenced",
    "psi ~ dlogis(0,1)",
    file_name="model_def.R",
    other_code_text={"$list": [chr_('# jags.model("model_def.R")', 'jags.model("other.R")')]},
)
jags("ordinary", chr_("x <- 1", "y <- 2"), file_name="analysis.R")
jags("empty", {"$chr": []})

# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

case("repro_bioc_packages", "metacheck:::.repro_bioc_packages", f"{CORE}._repro_bioc_packages", {})
case("repro_common_pkgs", "metacheck:::.repro_common_pkgs", f"{CORE}._repro_common_pkgs", {})
# .repro_base_packages() depends on the R installation: tested in test_static.py
MSGS = [
    "installation of package 'x' had non-zero exit status",
    "configure: error: libxml2 not found",
    "make: *** [x.o] Error 1",
    "g++: fatal error",
    "Could not resolve host: cloud.r-project.org",
    "Timeout was reached: [cran] Operation timed out",
    "Couldn't connect to server",
    "there is no package called 'Rcpp'",
    "dependency 'abc' is not available for package 'xyz'",
    "package 'foo' is not available for this version of R",
    "package 'foo' was built under R version 4.6.0",
    "installed but package 'foo' is not loadable",
    "",
    None,
    "HTTP error 404. Not Found",
    # issue #421: the install step's own "not available" warning, and with the
    # CRAN Archive retry's result appended
    "package 'list.packages' is not available for this version of R",
    "package 'list.packages' is not available for this version of R"
    " (CRAN Archive retry also failed: package not found in the CRAN Archive)",
    "package 'x' is not available for this version of R"
    " (CRAN Archive retry also failed: could not reach the CRAN Archive listing)",
    "package not found in the CRAN Archive",
    # metacheck 0.5.2.26 (#652, point 2): a library of the operating system is missing;
    # our own time limit for installing in Docker; a package found nowhere (#389)
    "installation of package 'magick' had non-zero exit status: Magick++.h: No such file or directory",
    "ERROR: configuration failed for package 'tesseract'\n"
    "Package 'tesseract' was not found in the pkg-config search path",
    "No package 'libgit2' found\nconfigure: error: ...",
    "unable to load shared object '/lib/R/library/sf/libs/sf.so': libgdal.so.34: cannot open"
    " shared object file: No such file or directory",
    "fatal error: jq.h: No such file or directory\ncompilation terminated.",
    "/usr/bin/ld: cannot find -lgsl: No such file or directory",
    "configure: error: failed to find the GDAL library",
    "error: 'Rf_allocSExp' was not declared in this scope\nmake: *** [foo.o] Error 1\n"
    "ERROR: compilation failed for package 'foo'",
    "docker install timed out after 600s",
    "package 'x' is not available for this version of R; found nowhere else: Bioconductor, R-universe",
]
for i, msg in enumerate(MSGS):
    case(
        f"repro_classify_install_message.{i:02d}",
        "metacheck:::.repro_classify_install_message",
        f"{CORE}._repro_classify_install_message",
        {"msg": msg if msg is not None else {"$NA": True}},
    )


# .repro_not_loadable_msg(): the message for a package that cannot be loaded after
# its install step (issue #421)
NOT_AVAILABLE = "package 'list.packages' is not available for this version of R"
for id_, warnings in [
    ("not_available", chr_("other warning", NOT_AVAILABLE)),
    ("not_available_twice", chr_(NOT_AVAILABLE, NOT_AVAILABLE)),
    (
        "two_unavailable",
        chr_(NOT_AVAILABLE, "unrelated", "package 'b' is not available (for R version 4.5.3)"),
    ),
    ("no_warnings", chr_()),
    ("other_warnings", chr_("installation of package 'x' had non-zero exit status")),
    ("null_warnings", {"$null": True}),
]:
    case(
        f"repro_not_loadable_msg.{id_}",
        "metacheck:::.repro_not_loadable_msg",
        f"{CORE}._repro_not_loadable_msg",
        {"pkg": "list.packages", "warnings": warnings},
    )

# .repro_cran_archive_install(): a 404 on the Archive listing means the package is not
# there, not that CRAN cannot be reached (issue #421); the request is mocked on both sides
for mode in ("not_found", "server_error", "unreachable", "no_tarballs"):
    expr(
        f"repro_cran_archive_install.{mode}",
        f"rc_archive_install('{mode}')",
        f"lambda m: m.archive_install('{mode}')",
    )


def fep(id_: str, name: str, cands: list[str]) -> None:
    cands_r = "character(0)" if not cands else "c(" + ", ".join(f'"{c}"' for c in cands) + ")"
    expr(
        f"repro_find_export_pkg.{id_}",
        f'metacheck:::.repro_find_export_pkg("{name}", {cands_r})',
        f"lambda m: (m.need_r(), m.core._repro_find_export_pkg({name!r}, {cands!r}))[1]",
    )


fep("unique", "test_that", ["testthat", "dplyr"])
fep("none", "not_a_real_exported_name_xyz", ["testthat", "dplyr"])
fep("empty", "test_that", [])
fep("ambiguous", "%>%", ["dplyr", "magrittr"])
fep("not_installed", "mutate", ["notapkg_xyz123", "dplyr", "", "dplyr"])

# ---------------------------------------------------------------------------
# repro_materialize_layout() / repro_write_scripts()
# ---------------------------------------------------------------------------

L = "tests/repro_core/fixtures/layout"
expr(
    "repro_materialize_layout.copies",
    "rc_materialize(data.frame(file_name = c('demographics.csv', 'sub/scores.csv', 'missing.csv', 'x.zip'),"
    " target_path = c('study-ex1/data/study-demographics_data.csv', 'data/scores_data.csv', 'data/missing.csv', NA)),"
    f" data.frame(file_name = c('demographics.csv', 'other/SCORES.csv', 'x.zip'), file_location = c('{L}/demographics.csv', '{L}/scores.csv', '{L}/x.zip')))",
    "lambda m: m.materialize(m.pd.DataFrame({'file_name': ['demographics.csv', 'sub/scores.csv', 'missing.csv', 'x.zip'],"
    " 'target_path': ['study-ex1/data/study-demographics_data.csv', 'data/scores_data.csv', 'data/missing.csv', None]}),"
    f" m.pd.DataFrame({{'file_name': ['demographics.csv', 'other/SCORES.csv', 'x.zip'], 'file_location': ['{L}/demographics.csv', '{L}/scores.csv', '{L}/x.zip']}}))",
)
expr(
    "repro_materialize_layout.original_target",
    "rc_materialize(data.frame(file_name = c('math.dta', 'scores.csv'),"
    " target_path = c('study-ex1/data/study-math_data.csv', 'data/scores.csv'),"
    " original_target = c('study-ex1/data/math.dta', NA)),"
    f" data.frame(file_name = c('math.dta', 'scores.csv'), file_location = c('{L}/math.dta', '{L}/scores.csv')))",
    "lambda m: m.materialize(m.pd.DataFrame({'file_name': ['math.dta', 'scores.csv'],"
    " 'target_path': ['study-ex1/data/study-math_data.csv', 'data/scores.csv'],"
    " 'original_target': ['study-ex1/data/math.dta', None]}),"
    f" m.pd.DataFrame({{'file_name': ['math.dta', 'scores.csv'], 'file_location': ['{L}/math.dta', '{L}/scores.csv']}}))",
)
expr(
    "repro_materialize_layout.no_plan",
    "rc_materialize(NULL, NULL)",
    "lambda m: m.materialize(None, None)",
)
expr(
    "repro_materialize_layout.source_not_found",
    "rc_materialize(data.frame(file_name = 'demographics.csv', target_path = 'data/demographics.csv'),"
    " data.frame(file_name = 'demographics.csv', file_location = NA_character_))",
    "lambda m: m.materialize(m.pd.DataFrame({'file_name': ['demographics.csv'], 'target_path': ['data/demographics.csv']}),"
    " m.pd.DataFrame({'file_name': ['demographics.csv'], 'file_location': [None]}))",
)

EMPTY_RW_R = (
    "data.frame(ref = character(0), basename = character(0), matched = logical(0),"
    " target = character(0), ambiguous = logical(0), n_candidates = integer(0), is_call = logical(0))"
)
EMPTY_RW_PY = "m.core._rewrite_frame([])"


def ws(id_: str, r_args: str, py_args: str) -> None:
    expr(
        f"repro_write_scripts.{id_}",
        f"rc_write_scripts({r_args})",
        f"lambda m: m.write_scripts({py_args})",
    )


ws(
    "literal_rewrite",
    "list(analysis.R = 'd <- read.csv(\"data/demographics.csv\")'),"
    " list(analysis.R = data.frame(ref = 'data/demographics.csv', basename = 'demographics.csv',"
    " matched = TRUE, target = 'study-ex1/data/study-demographics_data.csv', ambiguous = FALSE,"
    " n_candidates = 1L, is_call = FALSE)),"
    " data.frame(file_name = 'analysis.R', target_path = 'analysis.R')",
    "{'analysis.R': 'd <- read.csv(\"data/demographics.csv\")'},"
    " {'analysis.R': m.core._rewrite_frame([('data/demographics.csv', 'demographics.csv', True,"
    " 'study-ex1/data/study-demographics_data.csv', False, 1, False)])},"
    " m.pd.DataFrame({'file_name': ['analysis.R'], 'target_path': ['analysis.R']})",
)
ws(
    "setwd",
    f"list(analysis.R = c('setwd(\"/Users/author/project\")', 'x <- 1', '  setwd(dir)', 'y <- 2 # setwd(\"z\")')), list(analysis.R = {EMPTY_RW_R}),"
    " data.frame(file_name = 'analysis.R', target_path = 'analysis.R')",
    f"{{'analysis.R': ['setwd(\"/Users/author/project\")', 'x <- 1', '  setwd(dir)', 'y <- 2 # setwd(\"z\")']}}, {{'analysis.R': {EMPTY_RW_PY}}},"
    " m.pd.DataFrame({'file_name': ['analysis.R'], 'target_path': ['analysis.R']})",
)
ws(
    "write_redirect",
    f"list(analysis.R = c('write.csv(x, \"results/out.csv\")', 'd %>%', '  write.csv(paste0(\"dir/\", Sys.Date(), \".csv\"))', '')),"
    f" list(analysis.R = {EMPTY_RW_R}), data.frame(file_name = 'analysis.R', target_path = 'code/analysis.R')",
    f"{{'analysis.R': ['write.csv(x, \"results/out.csv\")', 'd %>%', '  write.csv(paste0(\"dir/\", Sys.Date(), \".csv\"))', '']}},"
    f" {{'analysis.R': {EMPTY_RW_PY}}}, m.pd.DataFrame({{'file_name': ['analysis.R'], 'target_path': ['code/analysis.R']}})",
)
ws(
    "font_family",
    f"list(plot.R = c('theme_few(base_family = \"Times New Roman\")', 'text(1, 1, family=\\'Arial\\')')), list(plot.R = {EMPTY_RW_R}),"
    " data.frame(file_name = 'plot.R', target_path = 'plot.R')",
    f"{{'plot.R': ['theme_few(base_family = \"Times New Roman\")', \"text(1, 1, family='Arial')\"]}}, {{'plot.R': {EMPTY_RW_PY}}},"
    " m.pd.DataFrame({'file_name': ['plot.R'], 'target_path': ['plot.R']})",
)
ws(
    "no_plan_target",
    f"list(`sub/orphan.R` = 'x <- 1'), list(`sub/orphan.R` = {EMPTY_RW_R}), NULL",
    f"{{'sub/orphan.R': 'x <- 1'}}, {{'sub/orphan.R': {EMPTY_RW_PY}}}, None",
)
ws(
    "inject_libs",
    f"list(uses_testthat.R = 'test_that(\"x\", {'{'} expect_true(TRUE) {'}'})', plain.R = 'x <- 1'),"
    f" list(uses_testthat.R = {EMPTY_RW_R}), data.frame(file_name = 'uses_testthat.R', target_path = 'uses_testthat.R'),"
    " inject_libs = c(uses_testthat.R = 'testthat', other.R = 'dplyr')",
    f"{{'uses_testthat.R': 'test_that(\"x\", {{ expect_true(TRUE) }})', 'plain.R': 'x <- 1'}},"
    f" {{'uses_testthat.R': {EMPTY_RW_PY}}}, m.pd.DataFrame({{'file_name': ['uses_testthat.R'], 'target_path': ['uses_testthat.R']}}),"
    " inject_libs={'uses_testthat.R': 'testthat', 'other.R': 'dplyr'}",
)
ws(
    "call_and_ambiguous",
    "list(`ex1/a.R` = c('wd <- \"exp1\"', 'd <- read.csv(sprintf(\"%s_data.csv\", wd))', 'e <- read.csv(\"demo.csv\")', 'f <- read.csv(\"demo.csv\")')),"
    " list(`ex1/a.R` = data.frame(ref = c('sprintf(\"%s_data.csv\", wd)', 'demo.csv', 'x.csv'),"
    " basename = c('exp1_data.csv', 'demo.csv', 'x.csv'), matched = c(TRUE, TRUE, FALSE),"
    " target = c('data/exp1_data.csv', NA, NA), ambiguous = c(FALSE, TRUE, FALSE),"
    " n_candidates = c(1L, 2L, 0L), is_call = c(TRUE, FALSE, FALSE))),"
    " data.frame(file_name = c('ex1/a.R', 'b.R'), target_path = c('study-ex1/code/a.R', NA))",
    "{'ex1/a.R': ['wd <- \"exp1\"', 'd <- read.csv(sprintf(\"%s_data.csv\", wd))', 'e <- read.csv(\"demo.csv\")', 'f <- read.csv(\"demo.csv\")']},"
    " {'ex1/a.R': m.core._rewrite_frame([('sprintf(\"%s_data.csv\", wd)', 'exp1_data.csv', True, 'data/exp1_data.csv', False, 1, True),"
    " ('demo.csv', 'demo.csv', True, None, True, 2, False), ('x.csv', 'x.csv', False, None, False, 0, False)])},"
    " m.pd.DataFrame({'file_name': ['ex1/a.R', 'b.R'], 'target_path': ['study-ex1/code/a.R', None]})",
)

ws(
    "lib_loc",
    f"list(libloc.R = c('library(hydroGOF, lib.loc = \"C:/Users/me/R/win-library/4.0\")', 'x <- 1', 'library(mypkg, lib.loc = \"lib\")')),"
    f" list(libloc.R = {EMPTY_RW_R}), data.frame(file_name = 'libloc.R', target_path = 'libloc.R')",
    f"{{'libloc.R': ['library(hydroGOF, lib.loc = \"C:/Users/me/R/win-library/4.0\")', 'x <- 1', 'library(mypkg, lib.loc = \"lib\")']}},"
    f" {{'libloc.R': {EMPTY_RW_PY}}}, m.pd.DataFrame({{'file_name': ['libloc.R'], 'target_path': ['libloc.R']}})",
)

# ---------------------------------------------------------------------------
# helpers of upstream 0.4.3.28 (#591, #594, #598, #615, #620)
# ---------------------------------------------------------------------------

deps(
    "commented_install_address",
    chr_(
        '# install.packages("embryogrowth")',
        '# install.packages("http://www.ese.u-psud.fr/epc/conservation/CRAN/embryogrowth.tar.gz", repos=NULL, type="source")',
        "#devtools::install_github('someone/HelpersMG')",
        "library(embryogrowth); library(HelpersMG)",
        'remotes::install_github("user/mypkg")  # this one is used',
        "library(mypkg)",
    ),
)


def _py(module: str, fn: str, call_args: str) -> str:
    return f"lambda m: __import__('metacheck.repro.{module}', fromlist=['_'])._{fn}({call_args})"


_LIB_LOC_LINES = (
    "'library(hydroGOF, lib.loc = \"C:/Users/me/Documents/R/win-library/4.0\")',"
    " \"suppressPackageStartupMessages(require(sp, lib.loc='/home/me/R/x86_64'))\","
    ' \'requireNamespace("raster", lib.loc = "~/Rlibs", quietly = TRUE)\','
    " 'library(mypkg, lib.loc = \"lib\")', '# library(y, lib.loc = \"C:/z\")', 'library(dplyr)'"
)
expr(
    "drop_author_lib_loc",
    f"{{ x <- metacheck:::.repro_drop_author_lib_loc(c({_LIB_LOC_LINES})); list(txt = x$txt, paths = x$paths) }}",
    "lambda m: (lambda r: {'txt': r[0], 'paths': r[1]})("
    f"m.core._repro_drop_author_lib_loc([{_LIB_LOC_LINES}]))",
)
for _id, _ref, _msgs in (
    ("url", "http://a.org/p.tar.gz", "c('x', \"cannot open URL 'http://a.org/p.tar.gz'\")"),
    ("http_404", "u/r", "'HTTP error 404.\\n  Not Found'"),
    ("other_failure", "u/r", "c('non-zero exit status', 'compilation failed')"),
):
    expr(
        f"download_failed_msg.{_id}",
        f"metacheck:::.repro_download_failed_msg('{_ref}', {_msgs})",
        f"lambda m: m.core._repro_download_failed_msg('{_ref}', {_msgs.replace('c(', '[').replace(')', ']', 1) if _msgs.startswith('c(') else '[' + _msgs + ']'})",
    )
for _id, _msg in (
    (
        "excel_file",
        "Error in saveWorkbook(wb, paste0(wdoutputs, filename, \\\".xlsx\\\")) :\\n  cannot create file './outputs/Butterfly.xlsx', reason 'No such file or directory'",
    ),
    ("ggsave_dir", "Error in `ggsave()`:\\n! Cannot find directory '/sandbox/SERDP/5_figs/final'."),
    (
        "png_device",
        "Error in png(\\\"figs/a.png\\\") : unable to start png() device\\nIn addition: Warning message:\\ncannot open file 'figs/a.png': No such file or directory",
    ),
    (
        "python_open",
        "Traceback (most recent call last):\\n  File \\\"a.py\\\", line 3, in <module>\\n    with open('out/res.txt', 'w') as f:\\nFileNotFoundError: [Errno 2] No such file or directory: 'out/res.txt'",
    ),
    (
        "python_read",
        "Traceback (most recent call last):\\n  File \\\"a.py\\\", line 3, in <module>\\n    df = pd.read_csv('data/x.csv')\\nFileNotFoundError: [Errno 2] No such file or directory: 'data/x.csv'",
    ),
    (
        "r_read",
        "Error in file(file, \\\"rt\\\") : cannot open the connection\\nIn addition: Warning message:\\ncannot open file 'data/x.csv': No such file or directory",
    ),
):
    expr(
        f"write_failed_folders.{_id}",
        f'metacheck:::.repro_write_failed_folders("{_msg}")',
        _py("layout", "repro_write_failed_folders", f'"{_msg}"'),
    )
for _id, _oc, _err, _extra in (
    (
        "errored",
        "errored",
        "Loading required package: x\\nError in f() : 0 arguments passed\\nCalls: source\\nExecution halted",
        "",
    ),
    (
        "missing_package",
        "dependency_unavailable",
        "Error in library(lme4) : there is no package called 'lme4'\\nExecution halted",
        "",
    ),
    ("timed_out", "timed_out", "timed out after 3600s", ""),
    ("no_message", "errored", "killed\\nthe script stopped without a message", ""),
    ("ran_ok", "ran_ok", "x", ""),
):
    expr(
        f"error_message.{_id}",
        f"metacheck:::.repro_error_message('{_oc}', \"{_err}\")",
        f"lambda m: __import__('metacheck.repro.outcomes', fromlist=['_'])._repro_error_message(['{_oc}'], [\"{_err}\"])",
    )
expr(
    "error_message.python",
    "metacheck:::.repro_error_message('errored', \"Traceback (most recent call last):\\n  File 'a.py', line 3\\nNameError: name 'x' is not defined\", python = TRUE)",
    "lambda m: __import__('metacheck.repro.outcomes', fromlist=['_'])._repro_error_message(['errored'], [\"Traceback (most recent call last):\\n  File 'a.py', line 3\\nNameError: name 'x' is not defined\"], python=True)",
)
expr(
    "read_failed_msg",
    "metacheck:::.repro_read_failed_msg(c(NA, \"cannot open URL 'https://x.org/a.R': HTTP status was 404\"))",
    "lambda m: __import__('metacheck.repro.outcomes', fromlist=['_'])._repro_read_failed_msg([None, \"cannot open URL 'https://x.org/a.R': HTTP status was 404\"])",
)

# ---------------------------------------------------------------------------
# repro_run_scripts() (runs R on both sides)
# ---------------------------------------------------------------------------


def rs(id_: str, scripts: list[str], order: list[str] | None = None, **kw: Any) -> None:
    r_scripts = "c(" + ", ".join(f'"{s}"' for s in scripts) + ")"
    r_order = "NULL" if order is None else "c(" + ", ".join(f'"{s}"' for s in order) + ")"
    r_kw = "".join(f", {k} = {v[0]}" for k, v in kw.items())
    py_kw = "".join(f", {k}={v[1]}" for k, v in kw.items())
    expr(
        f"repro_run_scripts.{id_}",
        f"rc_run_scripts({r_scripts}, order = {r_order}{r_kw})",
        f"lambda m: m.run_scripts({scripts!r}, order={order!r}{py_kw})",
    )


rs("ok", ["ok.R"], timeout=("60", "60"))
rs("errors", ["errors.R"], timeout=("60", "60"))
rs("undefined_var", ["undefined_var.R", "undefined_fn.R"], timeout=("60", "60"))
rs("model_object", ["model_object.R"], timeout=("60", "60"))
rs("many_tests", ["many_tests.R"], timeout=("60", "60"))
rs(
    "skip_and_parse",
    ["ok.R", "errors.R", "missing_input.R"],
    skip=('"errors.R"', "['errors.R']"),
    parses=("c(ok.R = TRUE, missing_input.R = FALSE)", "{'ok.R': True, 'missing_input.R': False}"),
)
rs(
    "chain_order",
    ["reads_written.R", "writes_then_reads.R", "bad_setwd.R"],
    order=["writes_then_reads.R", "zzz.R", "reads_written.R"],
    timeout=("60", "60"),
)
rs("missing_input", ["missing_input.R", "setwd_fail.R"], timeout=("60", "60"))
rs("edge_errors", ["parse_err.R", "quit0.R", "quit3.R", "nocall.R", "multi.R", "comment_only.R"])
rs("warn_err", ["warn_err.R"])
rs("nopkg_failed_dep", ["nopkg.R"], failed_deps=('"notapkg_xyz"', "['notapkg_xyz']"))
rs("lib_dir", ["libpath.R"], lib=("TRUE", "True"))
# 10 s, not less: R must start and reach the first cat() before the limit, and a
# busy CI host can take over 3 s to start R (sleep.R sleeps 60 s either way)
rs("timeout", ["sleep.R"], timeout=("10", "10"))
case(
    "repro_run_scripts.empty",
    "repro_run_scripts",
    f"{CORE}.repro_run_scripts",
    {"run_tbl": {"$df": {}}, "order": {"$chr": []}},
)
case(
    "repro_run_scripts.null",
    "repro_run_scripts",
    f"{CORE}.repro_run_scripts",
    {"run_tbl": {"$null": True}, "order": {"$chr": []}},
)

# ---------------------------------------------------------------------------
# repro_install_deps() (no network: empty input, packages already installed)
# ---------------------------------------------------------------------------

case(
    "repro_install_deps.empty",
    "repro_install_deps",
    f"{CORE}.repro_install_deps",
    {"install_deps": {"$null": True}, "lib_dir": "unused"},
)
expr(
    "repro_install_deps.main_lib_skip",
    "repro_install_deps(data.frame(package = c('stats', 'utils'), source = 'cran', ref = NA),"
    " lib_dir = tempfile('lib'), cran_to_main_lib = TRUE)",
    "lambda m: (m.need_r(), m.tmp(lambda d: m.core.repro_install_deps(m.pd.DataFrame({'package': ['stats', 'utils'],"
    " 'source': ['cran', 'cran'], 'ref': [None, None]}), d + '/lib', cran_to_main_lib=True)))[1]",
)

# ---------------------------------------------------------------------------
# Docker backend (pure helpers; no Docker needed)
# ---------------------------------------------------------------------------

for id_, versions, use in [
    ("default", "c('4.3.1')", False),
    ("declared", "c('4.3.1')", True),
    ("none_declared", "character(0)", True),
    ("newline", "c(NA, '\\n4.5.0 patched', '\\n4.5.0')", True),
    ("two_part", "c(' 4.2 ')", True),
]:
    py_versions = {
        "c('4.3.1')": "['4.3.1']",
        "character(0)": "[]",
        "c(NA, '\\n4.5.0 patched', '\\n4.5.0')": "[None, '\\n4.5.0 patched', '\\n4.5.0']",
        "c(' 4.2 ')": "[' 4.2 ']",
    }[versions]
    expr(
        f"repro_docker_image_for.{id_}",
        f"metacheck:::.repro_docker_image_for({versions}, use_declared_version = {'TRUE' if use else 'FALSE'})",
        f"lambda m: m.docker._repro_docker_image_for({py_versions}, use_declared_version={use})",
    )
for id_, host, root in [
    ("inside", "/nonexistent_mc/sandbox/a/b.R", "/nonexistent_mc/sandbox"),
    ("root_itself", "/nonexistent_mc/sandbox", "/nonexistent_mc/sandbox"),
    ("outside", "/elsewhere_mc/x/run.R", "/nonexistent_mc/sandbox"),
    ("trailing_slash_root", "/nonexistent_mc/sandbox/c.R", "/nonexistent_mc/sandbox/"),
]:
    case(
        f"repro_docker_container_path.{id_}",
        "metacheck:::.repro_docker_container_path",
        f"{DOCKER}._repro_docker_container_path",
        {"host_path": host, "sandbox_root": root},
    )
case(
    "repro_docker_resource_args.unset",
    "metacheck:::.repro_docker_resource_args",
    f"{DOCKER}._repro_docker_resource_args",
    {},
)
expr(
    "repro_docker_resource_args.set",
    "withr::with_options(list(metacheck.docker_resource_limits = list(cpus = 2, memory_gb = 3.5)),"
    " metacheck:::.repro_docker_resource_args())",
    "lambda m: m.with_options({'metacheck.docker_resource_limits': {'cpus': 2, 'memory_gb': 3.5}},"
    " m.docker._repro_docker_resource_args)",
)
case(
    "repro_install_deps_docker.empty",
    "repro_install_deps_docker",
    f"{DOCKER}.repro_install_deps_docker",
    {"install_deps": {"$df": {"package": []}}, "lib_dir": "unused"},
)
# the install.R the container runs (its warning capture is issue #421)
for id_, pkgs, srcs, refs in [
    ("cran", ["dplyr", "list.packages"], ["cran", "cran"], [None, None]),
    (
        "mixed",
        ["edgeR", "mypkg", "tarpkg"],
        ["bioc", "github", "url"],
        [None, "u/mypkg", "http://x/t.tar.gz"],
    ),
]:
    r_ref = "c(" + ", ".join("NA_character_" if r is None else f"'{r}'" for r in refs) + ")"
    r_pkgs = "c(" + ", ".join(f"'{p}'" for p in pkgs) + ")"
    r_srcs = "c(" + ", ".join(f"'{s}'" for s in srcs) + ")"
    expr(
        f"repro_install_deps_docker.script.{id_}",
        f"rc_docker_install_script(data.frame(package = {r_pkgs}, source = {r_srcs}, ref = {r_ref}))",
        f"lambda m: m.docker._install_script(m.pd.DataFrame({{'package': {pkgs!r},"
        f" 'source': {srcs!r}, 'ref': {refs!r}}}))",
    )
case(
    "repro_run_scripts_docker.empty",
    "repro_run_scripts_docker",
    f"{DOCKER}.repro_run_scripts_docker",
    {"run_tbl": {"$null": True}, "order": {"$chr": []}, "sandbox_root": "/nonexistent_mc"},
)

# ---------------------------------------------------------------------------
# module tables
# ---------------------------------------------------------------------------

T = "tests/repro_core/fixtures/tables_rds"
for module, element in [
    ("all_p_values", "table"),
    ("all_p_values", "summary_table"),
    ("marginal", "table"),
    ("marginal", "report"),
    ("not_a_module", "table"),
]:
    case(
        f"collect_module_tables.rds.{module}.{element}",
        "metacheck:::collect_module_tables",
        f"{TABLES}.collect_module_tables",
        {"results_dir": {"$file": T}, "module": module, "element": element},
    )
case(
    "collect_module_tables.no_files",
    "metacheck:::collect_module_tables",
    f"{TABLES}.collect_module_tables",
    {"results_dir": {"$file": "tests/repro_core/fixtures/scripts"}, "module": "marginal"},
)
expr(
    "load_module_tables.rds",
    f"(function(x) list(x, names(x$prev_outputs), x$prev_outputs$marginal$table, x$prev_outputs$marginal$traffic_light))"
    f"(metacheck:::.load_module_tables('{T}', 'to_err_is_human', demopaper()))",
    f"lambda m: (lambda x: [x, list(x.prev_outputs), x.prev_outputs['marginal'].table,"
    f" x.prev_outputs['marginal'].traffic_light])(m.tables._load_module_tables('{T}', 'to_err_is_human', m.pc.demopaper()))",
)
case(
    "load_module_tables.missing",
    "metacheck:::.load_module_tables",
    f"{TABLES}._load_module_tables",
    {"results_dir": {"$file": T}, "paper_id": "no_such_paper", "paper": {"$null": True}},
)
# a round trip on each side: capture a chain, then collect / reload it
CHAIN_R = "suppressWarnings(report_module_run({paper}, c('marginal', 'all_p_values')))"
CHAIN_PY = "m.pc.report_module_run({paper}, ['marginal', 'all_p_values'])"
for pid, r_paper, py_paper in [
    ("demo", "demopaper()", "m.pc.demopaper()"),
    (
        "psychsci",
        "read('upstream/metacheck/tests/testthat/fixtures/psychsci/0956797613520608.json')",
        "m.pc.read('upstream/metacheck/tests/testthat/fixtures/psychsci/0956797613520608.json')",
    ),
]:
    expr(
        f"capture_module_tables.roundtrip.{pid}",
        "(function() { d <- tempfile(); chain <- "
        + CHAIN_R.format(paper=r_paper)
        + "; p <- metacheck:::capture_module_tables(chain, d);"
        " x <- metacheck:::.load_module_tables(d, sub('[.]rds$', '', basename(p)), NULL);"
        " list(collect_all = metacheck:::collect_module_tables(d, 'all_p_values'),"
        " collect_sum = metacheck:::collect_module_tables(d, 'all_p_values', 'summary_table'),"
        " loaded = x, prev = names(x$prev_outputs), marginal = x$prev_outputs$marginal) })()",
        "lambda m: m.tmp(lambda d: (lambda chain: (lambda p: (lambda x:"
        " {'collect_all': m.tables.collect_module_tables(d, 'all_p_values'),"
        " 'collect_sum': m.tables.collect_module_tables(d, 'all_p_values', 'summary_table'),"
        " 'loaded': x, 'prev': list(x.prev_outputs), 'marginal': x.prev_outputs['marginal']})"
        "(m.tables._load_module_tables(d, __import__('os').path.basename(p)[:-5], None)))"
        "(m.tables.capture_module_tables(chain, d)))(" + CHAIN_PY.format(paper=py_paper) + "))",
    )
expr(
    "capture_module_tables.paper_id_arg",
    "(function() { d <- tempfile(); chain <- "
    + CHAIN_R.format(paper="demopaper()")
    + "; p1 <- metacheck:::capture_module_tables(chain, d, paper_id = 'given');"
    " p2 <- metacheck:::capture_module_tables(list(), d);"
    " sort(sub('[.]rds$', '', list.files(d))) })()",
    "lambda m: m.tmp(lambda d: (lambda chain: [m.tables.capture_module_tables(chain, d, paper_id='given'),"
    " m.tables.capture_module_tables([], d), sorted(f[:-5] for f in __import__('os').listdir(d))][2])"
    "(" + CHAIN_PY.format(paper="m.pc.demopaper()") + "))",
)

# ---------------------------------------------------------------------------
# metacheck 0.4.4.4 to 0.4.4.6 (#648, #649): paths, archives, reasons, light, wording
# ---------------------------------------------------------------------------

# a document is written as <name>.<ext> and the code taken out of it runs from that file
ws(
    "document_qmd",
    "list(`analysis/report.qmd` = 'x <- 1'), list(`analysis/report.qmd` = " + EMPTY_RW_R + "),"
    " data.frame(file_name = 'analysis/report.qmd', target_path = 'analysis/report.qmd')",
    "{'analysis/report.qmd': 'x <- 1'}, {'analysis/report.qmd': " + EMPTY_RW_PY + "},"
    " m.pd.DataFrame({'file_name': ['analysis/report.qmd'], 'target_path': ['analysis/report.qmd']})",
)

# a text joined to a folder stays as written; a direct read in the same script is pointed to the file
expr(
    "repro_apply_rewrites.joined_and_direct",
    "{ plan <- data.frame(file_name = c('x.csv', 'm.R'), target_path = c('data/x.csv', 'scripts/m.R'));"
    " code2 <- c('d <- read.csv(file.path(dir, \"x.csv\"))', 'e <- read.csv(\"x.csv\")');"
    " rw2 <- metacheck:::.repro_keep_working_refs(repro_rewrite_paths(code2, 'm.R', plan,"
    " script_path = 'scripts/m.R'), plan, 'scripts/m.R', '.');"
    " metacheck:::.repro_apply_rewrites(code2, rw2) }",
    "lambda m: (lambda plan, code2: m.core._repro_apply_rewrites(code2,"
    " m.layout._repro_keep_working_refs(m.core.repro_rewrite_paths(code2, 'm.R', plan,"
    " script_path='scripts/m.R'), plan, 'scripts/m.R', '.')))"
    "(m.pd.DataFrame({'file_name': ['x.csv', 'm.R'], 'target_path': ['data/x.csv', 'scripts/m.R']}),"
    " ['d <- read.csv(file.path(dir, \"x.csv\"))', 'e <- read.csv(\"x.csv\")'])",
)

# the tiny deposit of the paths test: each script as written and as it is rewritten
expr(
    "repro_rewrite_preview.repro_paths",
    "{ x <- metacheck:::.repro_rewrite_preview('tests/repro_core/fixtures/repro_paths');"
    " x[order(x$lang, x$file_name), ] }",
    "lambda m: (lambda x: x.sort_values(['lang', 'file_name'], kind='stable').reset_index(drop=True))"
    "(m.layout._repro_rewrite_preview('tests/repro_core/fixtures/repro_paths'))",
)

# where the files of an archive are once it is unpacked
expr(
    "repro_unpacked_paths.archives",
    "metacheck:::.repro_unpacked_paths(c('behaviour_data.zip/behaviour_data/p01.json',"
    " 'd/loose.zip/a.csv', 'd/loose.zip/sub/b.csv', 'raw/s3_raw.json.gz/s3_raw.json',"
    " 'Data.tar.gz/Data/x.csv', 'outer.zip/top/inner.zip/q.csv', 'outer.zip/top/r.csv',"
    " 'dup.zip/a.csv', 'dup/a.csv', 'plain.csv', NA))",
    "lambda m: m.layout._repro_unpacked_paths(['behaviour_data.zip/behaviour_data/p01.json',"
    " 'd/loose.zip/a.csv', 'd/loose.zip/sub/b.csv', 'raw/s3_raw.json.gz/s3_raw.json',"
    " 'Data.tar.gz/Data/x.csv', 'outer.zip/top/inner.zip/q.csv', 'outer.zip/top/r.csv',"
    " 'dup.zip/a.csv', 'dup/a.csv', 'plain.csv', None])",
)
expr(
    "repro_unpack_archives.gz_on_disk",
    "{ d <- tempfile(); dir.create(d); gz <- file.path(d, 'res.nii.gz'); writeLines('x', gz);"
    " s <- data.frame(file_name = 'res.nii', file_path = 'templates/res.nii.gz/res.nii',"
    " file_location = file.path(d, 'res.nii'), archive_file_path = 'templates/res.nii.gz',"
    " archive_file_location = gz);"
    " code <- data.frame(file_name = 'a.R', file_path = 'code/a.R');"
    " up <- metacheck:::.repro_unpack_archives(s, code);"
    " list(up$structure_df$file_path, up$structure_df$file_path_deposit, up$code_tbl$file_path,"
    " up$archives$file_name, up$archives$file_path, basename(up$archives$file_location)) }",
    "lambda m: m.tmp(lambda d: (lambda gz: (lambda up: [up['structure_df']['file_path'].tolist(),"
    " up['structure_df']['file_path_deposit'].tolist(), up['code_tbl']['file_path'].tolist(),"
    " up['archives']['file_name'].tolist(), up['archives']['file_path'].tolist(),"
    " [__import__('os').path.basename(x) for x in up['archives']['file_location'].tolist()]])"
    "(m.layout._repro_unpack_archives(m.pd.DataFrame({'file_name': ['res.nii'],"
    " 'file_path': ['templates/res.nii.gz/res.nii'], 'file_location': [d + '/res.nii'],"
    " 'archive_file_path': ['templates/res.nii.gz'], 'archive_file_location': [gz]}),"
    " m.pd.DataFrame({'file_name': ['a.R'], 'file_path': ['code/a.R']}))))"
    "((lambda p: (open(p, 'w').write('x\\n'), p)[1])(d + '/res.nii.gz')))",
)
_ARCH_S2 = (
    "file_name = 'p01.json', file_path = 'behaviour_data/p01.json',"
    " file_path_deposit = 'behaviour_data.zip/behaviour_data/p01.json'"
)
_ARCH_S2_PY = (
    "m.pd.DataFrame({'file_name': ['p01.json'], 'file_path': ['behaviour_data/p01.json'],"
    " 'file_path_deposit': ['behaviour_data.zip/behaviour_data/p01.json']})"
)
expr(
    "repro_archive_text.cases",
    f"{{ s2 <- data.frame({_ARCH_S2});"
    " list(metacheck:::.repro_archive_text(s2, \"f <- Sys.glob('behaviour_data/*.json')\"),"
    " metacheck:::.repro_archive_text(s2, \"unzip('behaviour_data.zip'); f <- Sys.glob('behaviour_data/*.json')\"),"
    " metacheck:::.repro_archive_text(s2, \"x <- read.csv('other.csv')\")) }",
    f"lambda m: (lambda s2: [m.layout._repro_archive_text(s2, [[\"f <- Sys.glob('behaviour_data/*.json')\"]]),"
    " m.layout._repro_archive_text(s2, [[\"unzip('behaviour_data.zip'); f <- Sys.glob('behaviour_data/*.json')\"]]),"
    " m.layout._repro_archive_text(s2, [[\"x <- read.csv('other.csv')\"]])])"
    f"({_ARCH_S2_PY})",
)

# why a script stopped
_REASON_MSGS = [
    "Error in read_experiment(1) : Data file not found: ../data/expt1all.csv",
    "Error in eval(e, envir = env) : file not found: 'new/wiener_marginal.cpp'",
    'Error: Cannot open "data/x.shp"; The file doesn\'t seem to exist.',
    "Error in `ggsave()`: ! Cannot find directory 'out/plots'.",
    "Error in check(ti) : model file(s) not found in /sandbox: models/a.jags",
    "Error in `select()`: ! Can't select columns that don't exist.",
    "Error in `require_package()`: ! Please install the 'cmdstanr' package.",
    'Error in check_pkg_installed(x) : The package "broom.helpers" (>= 1.20.0) is required.',
    "Error in find_chrome() : Cannot find Chromium or Google Chrome",
    "Error: python3 is required when rerun_text_analysis is TRUE.",
    "LEVELS_DB is not set. Set it to the path of the study DuckDB database",
    "ValueError: ANTHROPIC_API_KEY environment variable is required",
    "openai.OpenAIError: Missing credentials. Please pass an `api_key`",
    "Error in library(x) : there is no package called 'x'",
    "Error in file(file, \"rt\") : cannot open file 'a.csv': No such file or directory",
]


def _rchr(xs: list[str]) -> str:
    return (
        "c("
        + ", ".join(repr(x) if '"' not in x else '"' + x.replace('"', '\\"') + '"' for x in xs)
        + ")"
    )


def _pyl(xs: list[str]) -> str:
    return repr(xs)


expr(
    "repro_failure_reason.settings_and_more",
    f"metacheck:::.repro_failure_reason(rep('errored', {len(_REASON_MSGS)}), {_rchr(_REASON_MSGS)})",
    f"lambda m: m.outcomes._repro_failure_reason(['errored'] * {len(_REASON_MSGS)}, {_pyl(_REASON_MSGS)})",
)
_OPEN_MSGS = [
    "Error in f(1) : Data file not found: ../data/expt1all.csv",
    "Error in eval(e) : file not found: 'new/w.cpp'",
    "OSError: unable to open file (unable to open file: name = 'res/a.h5', errno = 2)",
    "Error in `ggsave()`: ! Cannot find directory `out/plots`.",
    "FileNotFoundError: data/raw/x.csv",
]
expr(
    "repro_unopened_files.more_ways",
    f"metacheck:::.repro_unopened_files({_rchr(_OPEN_MSGS)})",
    f"lambda m: m.outcomes._repro_unopened_files({_pyl(_OPEN_MSGS)})",
)
expr(
    "repro_unopened_files.read_spss_quotes",
    "metacheck:::.repro_unopened_files(\"Error in read.spss(x) : unable to open file: 'No such file or directory'\")",
    "lambda m: m.outcomes._repro_unopened_files(\"Error in read.spss(x) : unable to open file: 'No such file or directory'\")",
)
expr(
    "repro_missing_program.python_needed",
    "metacheck:::.repro_missing_program(c('Error: python3 is required when rerun_text_analysis is TRUE.',"
    " 'Error in find_chrome() : Cannot find Chromium or Google Chrome', 'Error: pandoc not found'))",
    "lambda m: m.outcomes._repro_missing_program(['Error: python3 is required when rerun_text_analysis is TRUE.',"
    " 'Error in find_chrome() : Cannot find Chromium or Google Chrome', 'Error: pandoc not found'])",
)
expr(
    "repro_needs_arguments.own_messages",
    '{ py <- list("import argparse\\np = argparse.ArgumentParser()");'
    " c(metacheck:::.repro_needs_arguments(py, 'analysis.py: error: one of --synthetic / --real is required', 'Python'),"
    " metacheck:::.repro_needs_arguments(py, 'FATAL: --units is required (or use --selftest)', 'Python'),"
    " metacheck:::.repro_needs_arguments(list('a <- commandArgs(TRUE)'),"
    " 'Error: Provide the file index as the first command-line argument.', 'R'),"
    " metacheck:::.repro_needs_arguments(list('x <- 1'), 'Error: Provide the first command-line argument.', 'R')) }",
    "lambda m: (lambda py: [m.outcomes._repro_needs_arguments(py, 'analysis.py: error: one of --synthetic / --real is required', 'Python')[0],"
    " m.outcomes._repro_needs_arguments(py, 'FATAL: --units is required (or use --selftest)', 'Python')[0],"
    " m.outcomes._repro_needs_arguments(['a <- commandArgs(TRUE)'],"
    " 'Error: Provide the file index as the first command-line argument.', 'R')[0],"
    " m.outcomes._repro_needs_arguments(['x <- 1'], 'Error: Provide the first command-line argument.', 'R')[0]])"
    "(['import argparse\\np = argparse.ArgumentParser()'])",
)

# the light after a run, and the sentences on what was installed
_RR_R = "function(o, reason = NA_character_) data.frame(outcome = o, reason = reason)"
_RR_PY = (
    "lambda o, reason=None: m.pd.DataFrame({'outcome': m.pd.array(o, dtype='string'),"
    " 'reason': m.pd.array(reason or [None] * len(o), dtype='string')})"
)
expr(
    "repro_run_light.cases",
    f"{{ rr <- {_RR_R}; list("
    " metacheck:::.repro_run_light('green', rr(c('ran_ok', 'errored'), c(NA, 'file'))),"
    " metacheck:::.repro_run_light('green', rr(c('ran_ok', 'timed_out'))),"
    " metacheck:::.repro_run_light('green', rr(c('ran_ok', 'errored'), c(NA, 'settings'))),"
    " metacheck:::.repro_run_light('green', rr(c('ran_ok', 'errored'), c(NA, 'environment'))),"
    " metacheck:::.repro_run_light('green', rr(c('not_analysis', 'dependency_unavailable'))),"
    " metacheck:::.repro_run_light('green', rr('ran_ok')),"
    " metacheck:::.repro_run_light('green', rr(c('ran_ok', 'skipped_time_limit'))),"
    " metacheck:::.repro_run_light('yellow', rr('errored', 'file')),"
    " metacheck:::.repro_run_light('red', rr('timed_out'))) }",
    f"lambda m: (lambda rr: [m.outcomes._repro_run_light('green', rr(['ran_ok', 'errored'], [None, 'file'])),"
    " m.outcomes._repro_run_light('green', rr(['ran_ok', 'timed_out'])),"
    " m.outcomes._repro_run_light('green', rr(['ran_ok', 'errored'], [None, 'settings'])),"
    " m.outcomes._repro_run_light('green', rr(['ran_ok', 'errored'], [None, 'environment'])),"
    " m.outcomes._repro_run_light('green', rr(['not_analysis', 'dependency_unavailable'])),"
    " m.outcomes._repro_run_light('green', rr(['ran_ok'])),"
    " m.outcomes._repro_run_light('green', rr(['ran_ok', 'skipped_time_limit'])),"
    " m.outcomes._repro_run_light('yellow', rr(['errored'], ['file'])),"
    " m.outcomes._repro_run_light('red', rr(['timed_out']))])"
    f"({_RR_PY})",
)
expr(
    "repro_install_sentence.cases",
    "{ ir <- data.frame(package = c('a', 'b', 'c'), installed = c(TRUE, FALSE, TRUE));"
    " list(metacheck:::.repro_install_sentence(ir), metacheck:::.repro_install_sentence(ir[2, ], pip = TRUE),"
    " metacheck:::.repro_install_sentence(ir[c(1, 3), ])) }",
    "lambda m: (lambda ir: [m.outcomes._repro_install_sentence(ir),"
    " m.outcomes._repro_install_sentence(ir.iloc[[1]].reset_index(drop=True), pip=True),"
    " m.outcomes._repro_install_sentence(ir.iloc[[0, 2]].reset_index(drop=True))])"
    "(m.pd.DataFrame({'package': ['a', 'b', 'c'], 'installed': [True, False, True]}))",
)

# the recorded R version a Docker run used (#649)
_REC_R = (
    "{ recorded <- list(deps = data.frame(package = c('a', 'b', 'c'), source = 'cran',"
    " version = c('1.0', '2.0', NA), base = FALSE, stringsAsFactors = FALSE),"
    " kept_with_r = data.frame(package = character(0), version = character(0)),"
    " dates = character(0), date_failed = FALSE);"
    " results <- data.frame(package = c('a', 'b', 'c'), installed = c(TRUE, TRUE, TRUE),"
    " version_installed = c('1.0', '2.5', '9.9'));"
    " vp <- list(r_versions = '4.3.1');"
)
_REC_PY = (
    "lambda m: (lambda recorded, results, vp: [m.recorded._repro_recorded_summary(*a) for a in ["
    "(recorded, results), (recorded, results, vp, 'docker', True), (recorded, results, vp, 'docker', False),"
    " (recorded, results, vp, 'process', True),"
    " (recorded, results, {'r_versions': ['4.4.2 (x)']}, 'docker', True)]])"
    "({'deps': m.pd.DataFrame({'package': ['a', 'b', 'c'], 'source': 'cran', 'version': ['1.0', '2.0', None],"
    " 'base': False}), 'kept_with_r': m.pd.DataFrame({'package': m.pd.array([], dtype='string'),"
    " 'version': m.pd.array([], dtype='string')}), 'dates': [], 'date_failed': False},"
    " m.pd.DataFrame({'package': ['a', 'b', 'c'], 'installed': [True, True, True],"
    " 'version_installed': ['1.0', '2.5', '9.9']}), {'r_versions': ['4.3.1']})"
)
expr(
    "repro_recorded_summary.docker_declared_version",
    _REC_R + " list(metacheck:::.repro_recorded_summary(recorded, results),"
    " metacheck:::.repro_recorded_summary(recorded, results, vp, 'docker', TRUE),"
    " metacheck:::.repro_recorded_summary(recorded, results, vp, 'docker', FALSE),"
    " metacheck:::.repro_recorded_summary(recorded, results, vp, 'process', TRUE),"
    " metacheck:::.repro_recorded_summary(recorded, results, list(r_versions = '4.4.2 (x)'), 'docker', TRUE)) }",
    _REC_PY,
)

# ---------------------------------------------------------------------------
# metacheck 0.4.4.7 to 0.4.4.18 (#580, #648, #667): groups, platforms, screen calls, paths
# ---------------------------------------------------------------------------

_PLAT_MSGS = [
    "ModuleNotFoundError: No module named 'google.colab'",
    "ModuleNotFoundError: No module named 'kaggle_secrets'",
    "ModuleNotFoundError: No module named 'win32com.client'",
    'ModuleNotFoundError: No module named "ehrql"',
    "ModuleNotFoundError: No module named 'numpy'",
    "Error in library(x) : there is no package called 'x'",
    "",
    None,
]
expr(
    "repro_platform_of.cases",
    f"metacheck:::.repro_platform_of({_rchr([m for m in _PLAT_MSGS if m is not None])[:-1]}, NA_character_))",
    "lambda m: m.outcomes._repro_platform_of(" + repr(_PLAT_MSGS) + ")",
)

# the reasons new in these versions
_REASON_MSGS2 = [
    "ModuleNotFoundError: No module named 'google.colab'",
    "ModuleNotFoundError: No module named 'win32com'",
    "ImportError: attempted relative import with no known parent package",
    "Error: ANTHROPIC_API_KEY is not set",
    "KeyError: 'OPENAI_API_KEY' in os.py environ",
    "KeyError: 'name'",
    "Error in windows() : unable to start device",
    "Error in View(x) : unable to start data viewer",
    "Error in dev.print() : cannot open display",
    "Error in file(file, \"rt\") : cannot open file 'a.csv': No such file or directory",
    "Error in library(x) : there is no package called 'x'",
]
expr(
    "repro_failure_reason.platform_and_settings",
    f"metacheck:::.repro_failure_reason(rep('errored', {len(_REASON_MSGS2)}), {_rchr(_REASON_MSGS2)})",
    f"lambda m: m.outcomes._repro_failure_reason(['errored'] * {len(_REASON_MSGS2)}, {_pyl(_REASON_MSGS2)})",
)
expr(
    "repro_failure_reason.platform_not_errored",
    "metacheck:::.repro_failure_reason(c('dependency_unavailable', 'ran_ok'),"
    " c(\"ModuleNotFoundError: No module named 'google.colab'\","
    ' "ImportError: attempted relative import with no known parent package"))',
    "lambda m: m.outcomes._repro_failure_reason(['dependency_unavailable', 'ran_ok'],"
    " [\"ModuleNotFoundError: No module named 'google.colab'\","
    " 'ImportError: attempted relative import with no known parent package'])",
)

# the five groups, per outcome, reason and message
_CG = [
    ("ran_ok", None, ""),
    ("errored", "file", ""),
    ("errored", "undefined", ""),
    ("errored", "package", ""),
    ("errored", "settings", ""),
    ("errored", "internet", ""),
    ("errored", "interactive", ""),
    ("errored", "download", ""),
    ("errored", "platform", ""),
    ("dependency_unavailable", "how_to_run", ""),
    ("errored", "from_report", ""),
    ("errored", "environment", "there is no package called 'x'"),
    ("errored", "environment", "caught segfault"),
    ("errored", "environment", "pandoc not found"),
    ("errored", "environment", "unable to start device"),
    ("timed_out", None, ""),
    ("skipped_time_limit", None, ""),
    ("not_parsed", None, ""),
    ("python2", None, ""),
    ("skipped_missing_inputs", None, ""),
    ("needs_a_person", None, ""),
    ("out_of_memory", None, ""),
    ("docker_failed", None, ""),
    ("run_by_source", None, ""),
]
_CG_R = "data.frame(outcome = c({}), reason = c({}), msg = c({}), stringsAsFactors = FALSE)".format(
    ", ".join(f'"{o}"' for o, _, _ in _CG),
    ", ".join("NA_character_" if r is None else f'"{r}"' for _, r, _ in _CG),
    ", ".join(f'"{m}"' for _, _, m in _CG),
)
expr(
    "repro_check_group.cases",
    f"{{ d <- {_CG_R}; metacheck:::.repro_check_group(d$outcome, d$reason, d$msg) }}",
    "lambda m: m.outcomes._repro_check_group("
    f"{[o for o, _, _ in _CG]!r}, {[r for _, r, _ in _CG]!r}, {[x for _, _, x in _CG]!r})",
)

# the sentence on the scripts that did not run to the end, by group
_GS = [
    ("ran_ok", None),
    ("errored", "file"),
    ("errored", "undefined"),
    ("errored", "package"),
    ("timed_out", None),
    ("errored", "settings"),
    ("docker_failed", None),
    ("run_by_source", None),
]


def _gs(rows: list[tuple[str, str | None]]) -> tuple[str, str]:
    r = "data.frame(outcome = c({}), reason = c({}), stringsAsFactors = FALSE)".format(
        ", ".join(f'"{o}"' for o, _ in rows),
        ", ".join("NA_character_" if x is None else f'"{x}"' for _, x in rows),
    )
    py = f"m.pd.DataFrame({{'outcome': {[o for o, _ in rows]}, 'reason': {[x for _, x in rows]}}})"
    return r, py


for _name, _rows in [
    ("all_groups", _GS),
    ("one_group", [("ran_ok", None), ("errored", "file")]),
    ("two_groups", [("errored", "file"), ("timed_out", None)]),
    ("none", [("ran_ok", None), ("docker_failed", None)]),
]:
    _r, _py = _gs(_rows)
    expr(
        f"repro_groups_sentence.{_name}",
        f"metacheck:::.repro_groups_sentence({_r})",
        f"lambda m: m.outcomes._repro_groups_sentence({_py})",
    )
expr(
    "repro_groups_sentence.checked_column",
    "metacheck:::.repro_groups_sentence(data.frame(outcome = c('errored', 'errored', 'ran_ok'),"
    " reason = c('file', 'platform', NA), checked = c('code_error', 'not_checkable', 'ran')))",
    "lambda m: m.outcomes._repro_groups_sentence(m.pd.DataFrame({'outcome': ['errored', 'errored', 'ran_ok'],"
    " 'reason': ['file', 'platform', None], 'checked': ['code_error', 'not_checkable', 'ran']}))",
)
expr(
    "repro_groups_sentence.empty",
    "metacheck:::.repro_groups_sentence(NULL)",
    "lambda m: m.outcomes._repro_groups_sentence(None)",
)

# code recovered from a knitted report fails for what its missing chunks explain
expr(
    "repro_from_report_failed.cases",
    "metacheck:::.repro_from_report_failed(data.frame(outcome = c('errored', 'errored', 'ran_ok', 'errored'),"
    " file_name = c('a.R', 'a.R', 'a.R', 'b.R'), reason = c('file', 'package', NA, 'other')), 'a.R')",
    "lambda m: m.outcomes._repro_from_report_failed(m.pd.DataFrame({'outcome': ['errored', 'errored', 'ran_ok', 'errored'],"
    " 'file_name': ['a.R', 'a.R', 'a.R', 'b.R'], 'reason': ['file', 'package', None, 'other']}), ['a.R'])",
)

# calls that need a screen are replaced; each replacement is counted
_SCREEN = [
    "plot(x)",
    "dev.print(pdf, file = 'a.pdf')",
    "grDevices::dev.copy2pdf(file = 'b.pdf')",
    "dev.copy2eps(file = 'c.eps')",
    "savePlot('fig', type = 'png')",
    "windows(width = 7, height = 5)",
    "x11(); X11(); quartz()",
    "View(df)",
    "# dev.print(png)",
    "my.dev.print(x); obj$View(1); utils::View(df)",
    "win.graph()",
]
expr(
    "repro_replace_screen_calls.cases",
    f"metacheck:::.repro_replace_screen_calls({_rchr(_SCREEN)})",
    "lambda m: (lambda r: {'txt': r[0], 'calls': r[1]})("
    f"m.core._repro_replace_screen_calls({_pyl(_SCREEN)}))",
)
expr(
    "repro_replace_screen_calls.empty",
    "metacheck:::.repro_replace_screen_calls(character(0))",
    "lambda m: (lambda r: {'txt': r[0], 'calls': r[1]})(m.core._repro_replace_screen_calls([]))",
)
ws(
    "screen_calls",
    f"list(plot.R = c('plot(1)', 'dev.print(pdf, file = \"a.pdf\")', 'View(x)', '# windows()')),"
    f" list(plot.R = {EMPTY_RW_R}), data.frame(file_name = 'plot.R', target_path = 'plot.R')",
    f"{{'plot.R': ['plot(1)', 'dev.print(pdf, file = \"a.pdf\")', 'View(x)', '# windows()']}},"
    f" {{'plot.R': {EMPTY_RW_PY}}}, m.pd.DataFrame({{'file_name': ['plot.R'], 'target_path': ['plot.R']}})",
)

# a wildcard name keeps its pattern when the path is rewritten
expr(
    "repro_apply_rewrites.wildcard",
    "{ plan <- data.frame(file_name = c('S5_a.mat', 'm.R'), target_path = c('data/S5_a.mat', 'scripts/m.R'));"
    " code2 <- c('m <- dir(\"C:/Users/me/Data/S5*.mat\")', 'x <- load(\"S5_a.mat\")');"
    " rw2 <- repro_rewrite_paths(code2, 'm.R', plan, script_path = 'scripts/m.R');"
    " metacheck:::.repro_apply_rewrites(code2, rw2) }",
    "lambda m: (lambda plan, code2: m.core._repro_apply_rewrites(code2,"
    " m.core.repro_rewrite_paths(code2, 'm.R', plan, script_path='scripts/m.R')))"
    "(m.pd.DataFrame({'file_name': ['S5_a.mat', 'm.R'], 'target_path': ['data/S5_a.mat', 'scripts/m.R']}),"
    " ['m <- dir(\"C:/Users/me/Data/S5*.mat\")', 'x <- load(\"S5_a.mat\")'])",
)

# the data-path sentence names the paths the deposit does not hold
_FIX_R = (
    "list(`a.R` = data.frame(ref = c('d.csv', 'e.csv'), target = c('data/d.csv', NA),"
    " matched = c(TRUE, FALSE), ambiguous = FALSE, as_written = FALSE))"
)
_FIX_PY = (
    "{'a.R': m.pd.DataFrame({'ref': ['d.csv', 'e.csv'], 'target': ['data/d.csv', None],"
    " 'matched': [True, False], 'ambiguous': [False, False], 'as_written': [False, False]})}"
)
_NONE_R = (
    "list(`a.R` = data.frame(ref = character(0), target = character(0), matched = logical(0),"
    " ambiguous = logical(0), as_written = logical(0)))"
)
_NONE_PY = (
    "{'a.R': m.pd.DataFrame({'ref': m.pd.array([], dtype='string'), 'target': m.pd.array([], dtype='string'),"
    " 'matched': m.pd.array([], dtype='boolean'), 'ambiguous': m.pd.array([], dtype='boolean'),"
    " 'as_written': m.pd.array([], dtype='boolean')})}"
)
_ABS = ["gone.csv", "also_gone.csv", "gone.csv", "", None]
for _name, _lst_r, _lst_py, _extra in [
    ("fixes_with_absent", _FIX_R, _FIX_PY, ("c('x.csv')", "['x.csv']")),
    (
        "none_absent",
        _NONE_R,
        _NONE_PY,
        ("c('gone.csv', 'also_gone.csv', 'gone.csv')", repr(_ABS[:3])),
    ),
    ("none_none_absent", _NONE_R, _NONE_PY, ("character(0)", "[]")),
    (
        "more_than_ten_absent",
        _NONE_R,
        _NONE_PY,
        (
            "paste0('f', 1:12, '.csv')",
            repr([f"f{i}.csv" for i in range(1, 13)]),
        ),
    ),
]:
    expr(
        f"repro_path_fix_text.{_name}",
        f"metacheck:::.repro_path_fix_text({_lst_r}, execute = TRUE, absent = {_extra[0]})",
        f"lambda m: m.layout._repro_path_fix_text({_lst_py}, True, {_extra[1]})",
    )


# ---------------------------------------------------------------------------
# metacheck 0.4.4.30 to 0.4.4.35
# ---------------------------------------------------------------------------
def _s(x: str) -> str:
    """A string literal valid in R and in Python."""
    return json.dumps(x, ensure_ascii=False)


def _rv(xs: list[str]) -> str:
    return "c(" + ", ".join(_s(x) for x in xs) + ")"


def _rl(xss: list[list[str]]) -> str:
    return "list(" + ", ".join(_rv(x) for x in xss) + ")"


_ARG_OWN = [
    [
        "args = commandArgs(trailingOnly = T)",
        "if(length(args)!=3) {",
        '  stop("Provide (only) signal strength for the analysis", call.=F)',
        "}",
    ],
    ["args = commandArgs(trailingOnly = T)", "x <- 1", 'stop("Something else broke")'],
]
_ARG_ERR = [
    "Error: Provide (only) signal strength for the analysis\nExecution halted",
    "Error: Something else broke\nExecution halted",
]
_ARG_UN = [
    ['#args="" #init', "if(dir.exists(args[1])) x <- 1"],
    ["args <- c('a', 'b')", "f(args[3])"],
]
_ARG_ERR2 = ["Error in args[1] : object of type 'closure' is not subsettable"] * 2
expr(
    "repro_needs_arguments.own_check_and_closure",
    f"c(metacheck:::.repro_needs_arguments({_rl(_ARG_OWN)}, {_rv(_ARG_ERR)}, 'R'),"
    f" metacheck:::.repro_needs_arguments({_rl(_ARG_UN)}, {_rv(_ARG_ERR2)}, 'R'))",
    f"lambda m: m.outcomes._repro_needs_arguments({json.dumps(_ARG_OWN)}, {json.dumps(_ARG_ERR)}, 'R')"
    f" + m.outcomes._repro_needs_arguments({json.dumps(_ARG_UN)}, {json.dumps(_ARG_ERR2)}, 'R')",
)
_CHECK_MSG = "Error: Provide the first argument\nExecution halted"
_CHECK_CODE = [
    "a <- commandArgs(trailingOnly = TRUE)",
    "if (length(a) < 1) {",
    '  stop("Provide the first argument")',
    "}",
]
expr(
    "repro_stopped_at_arg_check.variety",
    f"c(metacheck:::.repro_stopped_at_arg_check({_rv(_CHECK_CODE)}, {_s(_CHECK_MSG)}),"
    f" metacheck:::.repro_stopped_at_arg_check({_rv(_CHECK_CODE)}, NA_character_),"
    f" metacheck:::.repro_stopped_at_arg_check({_rv(_CHECK_CODE)}, 'Error: ab'),"
    f" metacheck:::.repro_stopped_at_arg_check({_rv(_CHECK_CODE[:1] + _CHECK_CODE[3:])}, {_s(_CHECK_MSG)}),"
    f" metacheck:::.repro_stopped_at_arg_check({_rv(['x <- 1'])}, {_s(_CHECK_MSG)}),"
    f" metacheck:::.repro_stopped_at_arg_check(character(0), {_s(_CHECK_MSG)}))",
    f"lambda m: [m.outcomes._repro_stopped_at_arg_check({json.dumps(_CHECK_CODE)}, {_s(_CHECK_MSG)}),"
    f" m.outcomes._repro_stopped_at_arg_check({json.dumps(_CHECK_CODE)}, None),"
    f" m.outcomes._repro_stopped_at_arg_check({json.dumps(_CHECK_CODE)}, 'Error: ab'),"
    f" m.outcomes._repro_stopped_at_arg_check({json.dumps(_CHECK_CODE[:1] + _CHECK_CODE[3:])}, {_s(_CHECK_MSG)}),"
    f" m.outcomes._repro_stopped_at_arg_check(['x <- 1'], {_s(_CHECK_MSG)}),"
    f" m.outcomes._repro_stopped_at_arg_check([], {_s(_CHECK_MSG)})]",
)
_NAMED_CODE = [
    'rawdata <- read_sav("../data/rawdata.sav")',
    "x <- read_spss('Data for SPSS.sav')",
    "# notes about otherdata.sav",
]
_NAMED_FILES = ["data/RawData.sav", "other.sav", "Data for SPSS.sav", "data.sav", "otherdata.sav"]
expr(
    "repro_named_in_code.names",
    f"list(metacheck:::.repro_named_in_code({_rv(_NAMED_FILES)}, {_rv(_NAMED_CODE)}),"
    f" length(metacheck:::.repro_named_in_code(character(0), {_rv(_NAMED_CODE)})))",
    f"lambda m: [m.repmod._repro_named_in_code({json.dumps(_NAMED_FILES)}, {json.dumps(_NAMED_CODE)}),"
    f" len(m.repmod._repro_named_in_code([], {json.dumps(_NAMED_CODE)}))]",
)
_REFUSED_R = (
    "data.frame(repo_url = c('a', 'b'), n_files = c(1L, 2L),"
    " message = c('Repo a is big.', 'Repo b too.'))"
)
expr(
    "repro_no_code_text.refused",
    f"c(metacheck:::.repro_no_code_text(), metacheck:::.repro_no_code_text(' Note.', NULL),"
    f" metacheck:::.repro_no_code_text(' Note.', {_REFUSED_R}),"
    f" metacheck:::.repro_no_code_text('', {_REFUSED_R}[0, ]))",
    "lambda m: [m.repmod._repro_no_code_text(), m.repmod._repro_no_code_text(' Note.', None),"
    " m.repmod._repro_no_code_text(' Note.', m.pd.DataFrame({'repo_url': ['a', 'b'], 'n_files': [1, 2],"
    " 'message': ['Repo a is big.', 'Repo b too.']})),"
    " m.repmod._repro_no_code_text('', m.pd.DataFrame({'repo_url': ['a'], 'n_files': [1],"
    " 'message': ['x']}).iloc[0:0])]",
)
_PYCTL = {
    "calculate_FST.py": ["import genomics", "print(genomics.f())"],
    "genomics.py": ["import numpy as np", "import helper", "def f(): return np.mean([1, 2])"],
    "helper.py": ["import scipy"],
    "other.py": ["import pandas"],
}
_PYCTL_R = "list(" + ", ".join(f"{k} = {_rv(v)}" for k, v in _PYCTL.items()) + ")"
expr(
    "repro_py_with_imports.local_modules",
    f"{{ ctl <- {_PYCTL_R}; list(metacheck:::.repro_py_with_imports('calculate_FST.py', ctl, names(ctl)),"
    " metacheck:::.repro_py_with_imports('other.py', ctl, names(ctl)),"
    " metacheck:::.repro_py_with_imports(c('helper.py', 'calculate_FST.py'), ctl)) }",
    f"lambda m: (lambda ctl: [m.software._repro_py_with_imports(['calculate_FST.py'], ctl, list(ctl)),"
    " m.software._repro_py_with_imports(['other.py'], ctl, list(ctl)),"
    " m.software._repro_py_with_imports(['helper.py', 'calculate_FST.py'], ctl)])"
    f"({json.dumps(_PYCTL)})",
)
_MISSING_PKG = [
    "Error in loadNamespace(x) : there is no package called ‘foo’",
    "Error: there is no package called 'a.b'",
    "Package `performance` required for this function.",
    'Error: The package "broom.helpers" is required.',
    "The rnaturalearthdata package needs to be installed",
    'Error in read.csv("x.csv") : cannot open file',
    "Error: package 'x' is required",
    "first there is no package called 'one' then Package `two` required",
]
expr(
    "repro_missing_pkg_names.variety",
    f"c(metacheck:::.repro_missing_pkg_names({_rv(_MISSING_PKG)}),"
    " metacheck:::.repro_missing_pkg_names(NA_character_))",
    f"lambda m: m.runsupport._repro_missing_pkg_names({json.dumps(_MISSING_PKG, ensure_ascii=False)})"
    " + m.runsupport._repro_missing_pkg_names([None])",
)
expr(
    "repro_path_tail_match.variety",
    "list(metacheck:::.repro_path_tail_match('output/RAxML/popmap_HC.txt',"
    " c('x/output/RAxML/popmap_HC.txt', 'y/popmap_HC.txt')),"
    " metacheck:::.repro_path_tail_match('Out\\\\A\\\\f.txt', c('x/out/a/F.TXT', './f.txt', 'g/h.txt')),"
    " metacheck:::.repro_path_tail_match('./a.csv', 'a.csv'))",
    "lambda m: [m.layout._repro_path_tail_match('output/RAxML/popmap_HC.txt',"
    " ['x/output/RAxML/popmap_HC.txt', 'y/popmap_HC.txt']),"
    " m.layout._repro_path_tail_match('Out\\\\A\\\\f.txt', ['x/out/a/F.TXT', './f.txt', 'g/h.txt']),"
    " m.layout._repro_path_tail_match('./a.csv', ['a.csv'])]",
)
expr(
    "repro_deposit_packages.deposit_copies",
    "rc_deposit_packages()",
    "lambda m: m.deposit_packages()",
)
expr(
    "repro_make_failed_write_folders.one_folder_several_scripts",
    "rc_failed_folders()",
    "lambda m: m.failed_folders()",
)
expr(
    "repro_place_from_deposit.folders_the_path_names",
    "rc_place_by_tail()",
    "lambda m: m.place_by_tail()",
)


# metacheck 0.4.4.40 -> 0.5.2.26 (#759): a variable holds a path only when given a
# quoted string or a built path; writes out of the package counted from the run folder;
# a call over several lines with a comment in it is found in the script as written
rw(
    "sync05_data_var",
    chr_(
        'd <- read.csv("../data/raw.csv")',
        'write.csv(d, "../data/clean.csv")',
        "saveRDS(d, out)",
        'out <- file.path("res", "d.rds")',
    ),
)
_WIP_CODE_R = (
    "list(clean.R = c('d <- read.csv(\"../data/raw.csv\")', 'write.csv(d, \"../data/clean.csv\")',"
    " 'saveRDS(d, \"../../out.rds\")', 'write.csv(d, \"/Users/a/x.csv\")'))"
)
_WIP_CODE_PY = (
    "{'clean.R': ['d <- read.csv(\"../data/raw.csv\")', 'write.csv(d, \"../data/clean.csv\")',"
    " 'saveRDS(d, \"../../out.rds\")', 'write.csv(d, \"/Users/a/x.csv\")']}"
)
ws(
    "sync05_writes_in_place",
    f"{_WIP_CODE_R}, list(clean.R = {EMPTY_RW_R}),"
    " data.frame(file_name = 'clean.R', target_path = 'code/clean.R'),"
    " writes_in_place = TRUE, run_dirs = 'code'",
    f"{_WIP_CODE_PY}, {{'clean.R': {EMPTY_RW_PY}}},"
    " m.pd.DataFrame({'file_name': ['clean.R'], 'target_path': ['code/clean.R']}),"
    " writes_in_place=True, run_dirs=['code']",
)
ws(
    "sync05_call_over_lines",
    f"list(a.R = c('write.csv(d, # the table', '', '  \"out/x.csv\")', 'y <- 1')), list(a.R = {EMPTY_RW_R}),"
    " data.frame(file_name = 'a.R', target_path = 'a.R')",
    f"{{'a.R': ['write.csv(d, # the table', '', '  \"out/x.csv\")', 'y <- 1']}}, {{'a.R': {EMPTY_RW_PY}}},"
    " m.pd.DataFrame({'file_name': ['a.R'], 'target_path': ['a.R']})",
)


# .repro_elsewhere_not_reached() (#617): a CRAN package not looked for elsewhere says why
_ENR_R = (
    "data.frame(package = c('a', 'b', 'c', 'd', 'e'), source = c('cran', 'cran', 'cran', 'github', 'cran'),"
    " installed = c(FALSE, FALSE, FALSE, FALSE, TRUE),"
    " message = c('package a is not available', 'package b is not available',"
    " 'package c is not available; found nowhere else: x', 'there is no package called d', ''),"
    " elsewhere = c('not tried', 'round 1', 'round 2', 'not tried', 'not tried'))"
)
_ENR_PY = (
    "m.pd.DataFrame({'package': ['a', 'b', 'c', 'd', 'e'], 'source': ['cran', 'cran', 'cran', 'github', 'cran'],"
    " 'installed': [False, False, False, False, True],"
    " 'message': ['package a is not available', 'package b is not available',"
    " 'package c is not available; found nowhere else: x', 'there is no package called d', ''],"
    " 'elsewhere': ['not tried', 'round 1', 'round 2', 'not tried', 'not tried']})"
)
for _name, _r_res, _py_res in [
    ("timeout", "list(status = NA, timeout = TRUE)", "{'status': None, 'timeout': True}"),
    ("stopped", "list(status = 137L, timeout = FALSE)", "{'status': 137, 'timeout': False}"),
    ("ok", "list(status = 0L, timeout = FALSE)", "{'status': 0, 'timeout': False}"),
    ("not_started", "NULL", "None"),
]:
    expr(
        f"repro_elsewhere_not_reached.sync05_{_name}",
        f"metacheck:::.repro_elsewhere_not_reached({_ENR_R}, {_r_res}, 600)",
        f"lambda m: m.docker._repro_elsewhere_not_reached({_ENR_PY}, {_py_res}, 600)",
    )
# .repro_write_leaves() (#759): which writes leave the package, counted from the run folder
for _name, _run_dir in [("top", "."), ("code", "code"), ("deep", "a/b")]:
    expr(
        f"repro_write_leaves.sync05_{_name}",
        "metacheck:::.repro_write_leaves(metacheck:::.repro_redirect_writes(c("
        "'write.csv(d, \"../x.csv\")', 'write.csv(d, \"../../y.csv\")', 'saveRDS(d, \"~/z.rds\")',"
        " 'write.csv(d, \"out/w.csv\")', 'f <- paste0(\"../up/\", n, \".csv\")', 'write.csv(d, f)')),"
        f" {_run_dir!r})",
        "lambda m: m.core._repro_write_leaves(m.core._repro_redirect_writes(["
        "'write.csv(d, \"../x.csv\")', 'write.csv(d, \"../../y.csv\")', 'saveRDS(d, \"~/z.rds\")',"
        " 'write.csv(d, \"out/w.csv\")', 'f <- paste0(\"../up/\", n, \".csv\")', 'write.csv(d, f)']),"
        f" {_run_dir!r})",
    )
# .repro_placed_text() with a whole folder copied (#590)
expr(
    "repro_placed_text.sync05_folder",
    "metacheck:::.repro_placed_text(data.frame(script = c('a.R', 'a.R'), file = c('x.csv', 'site1/'),"
    " from = c('d/site1/x.csv', 'd/site1/'), to = c('code/site1/x.csv', 'code/site1/')))",
    "lambda m: m.layout._repro_placed_text(m.pd.DataFrame({'script': ['a.R', 'a.R'],"
    " 'file': ['x.csv', 'site1/'], 'from': ['d/site1/x.csv', 'd/site1/'],"
    " 'to': ['code/site1/x.csv', 'code/site1/']}))",
)
expr(
    "repro_placed_text.sync05_folder_only",
    "metacheck:::.repro_placed_text(data.frame(script = 'a.R', file = 'site1/', from = 'd/site1/',"
    " to = 'code/site1/'))",
    "lambda m: m.layout._repro_placed_text(m.pd.DataFrame({'script': ['a.R'], 'file': ['site1/'],"
    " 'from': ['d/site1/'], 'to': ['code/site1/']}))",
)


# metacheck 0.5.2.26, #652: the build whose output gives the reason, the report on a copy of
# CRAN of one date, unmet requirements, and the load check's script and results
case(
    "repro_install_error_lines.sync05_two_sections",
    "metacheck:::.repro_install_error_lines",
    f"{DOCKER}._repro_install_error_lines",
    {
        "txt": "\n".join(
            [
                "* installing *source* package 'xfun' ...",
                "foo.c:1: error: 'Rf_allocSExp' was not declared",
                "ERROR: compilation failed for package 'xfun'",
                "* installing *source* package 'xfun' ...",
                "** testing if installed package can be loaded",
                "* DONE (xfun)",
            ]
        ),
        "pkg": "xfun",
    },
)
for _kind in ["snapshot", "no_build", "no_build_declared", "no_build_shared", "requirements"]:
    expr(
        f"repro_recorded_report.sync05_{_kind}",
        f"rc_recorded_report({_kind!r})",
        f"lambda m: m.recorded_report({_kind!r})",
    )
expr(
    "repro_load_check_apply.sync05_moved_and_unmet",
    "rc_load_check_apply()",
    "lambda m: m.load_check_apply()",
)
expr(
    "repro_unmet_requirements.sync05_folders",
    "rc_unmet_requirements()",
    "lambda m: m.unmet_requirements()",
)
for _kind in ["found", "never", "unreadable", "no_dates"]:
    expr(
        f"repro_snapshot_date.sync05_{_kind}",
        f"rc_snapshot_date({_kind!r})",
        f"lambda m: m.snapshot_date({_kind!r})",
    )
case(
    "repro_load_check_lines.sync05_snapshot",
    "metacheck:::.repro_load_check_lines",
    "metacheck.repro.recorded._repro_load_check_lines",
    {
        "lib": "/rlib",
        "pkgs": chr_("knitr", "xfun"),
        "recorded": chr_("xfun"),
        "results_file": "/sandbox/results.rds",
        "snapshot_date": "2025-11-18",
    },
)
_REASON_652 = [
    "Error: namespace 'xfun' 0.52 is already loaded, but >= 0.54 is required",
    "Error in loadNamespace(j <- i[[1L]], c(lib.loc, .libPaths()), versionCheck = vI[[j]]) :\n"
    "  namespace 'scales' 1.2.1 is being loaded, but >= 1.4.0 is required",
]
expr(
    "repro_failure_reason.sync05_version_too_old",
    f"metacheck:::.repro_failure_reason(rep('errored', 2), {_rchr(_REASON_652)})",
    f"lambda m: m.outcomes._repro_failure_reason(['errored'] * 2, {_pyl(_REASON_652)})",
)


def main() -> None:
    header = (
        "# Parity cases for R/reproducibility_check.R, R/reproducibility_check_docker.R and\n"
        "# the module-table capture of R/module.R. Generated by\n"
        "# tests/repro_core/make_parity_cases.py; filesystem/R cases use\n"
        "# tests/repro_core/parity_support.py (Python) and parity_helpers.R (R).\n"
    )
    OUT.write_text(
        header
        + yaml.dump(
            {"area": "repro_core", "cases": cases},
            Dumper=Dumper,
            sort_keys=False,
            allow_unicode=True,
            width=10_000,
        ),
        encoding="utf-8",
    )
    print(f"wrote {len(cases)} cases to {OUT}")


if __name__ == "__main__":
    main()
