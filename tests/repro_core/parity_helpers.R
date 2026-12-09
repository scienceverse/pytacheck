# R side of the repro_core parity helpers (twins of parity_support.py).
# Sourced by the cases' `$expr` code; the parity runner's working directory
# is the repository root.

rc_repro_fixtures <- "upstream/metacheck/tests/testthat/fixtures/repro"
rc_fixtures <- "tests/repro_core/fixtures"

rc_files_df <- function(file_name, reads = NULL, writes = NULL, sources = NULL) {
  df <- data.frame(file_name = file_name)
  if (!is.null(reads)) df$reads <- reads
  if (!is.null(writes)) df$writes <- writes
  if (!is.null(sources)) df$sources <- sources
  df
}

rc_run_order_full <- function(files, extra_edges = NULL) {
  out <- repro_run_order(files, extra_edges)
  list(out, attr(out, "cycle"), attr(out, "ambiguous"), attr(out, "fuzzy_sources"))
}

rc_listing <- function(root) {
  sort(list.files(root, recursive = TRUE, all.files = TRUE, include.dirs = TRUE))
}

rc_materialize <- function(plan, structure_df) {
  root <- file.path(tempfile(), "root")
  out <- repro_materialize_layout(plan, structure_df, root)
  list(files = rc_listing(root),
       materialised = attr(out, "materialised"),
       is_root = identical(as.vector(out), root))
}

rc_unroot <- function(x, root) gsub(root, "<root>", x, fixed = TRUE)

rc_write_scripts <- function(code_text_list, rewrite_list, plan, inject_libs = NULL, ...) {
  root <- file.path(tempfile(), "root")
  dir.create(root, recursive = TRUE)
  out <- repro_write_scripts(code_text_list, rewrite_list, plan, root,
                             inject_libs = inject_libs, ...)
  written <- lapply(out$script_path, function(p) rc_unroot(readLines(p), root))
  out$script_path <- rc_unroot(out$script_path, root)
  out$run_dir <- rc_unroot(out$run_dir, root)
  list(table = out, written = written, files = rc_listing(root))
}

rc_run_scripts <- function(scripts, order = NULL, extra = NULL, lib = FALSE, ...) {
  root <- file.path(tempfile(), "root")
  dir.create(root, recursive = TRUE)
  file.copy(file.path(rc_repro_fixtures, "data.csv"), file.path(root, "data.csv"))
  names <- character(0)
  for (s in scripts) {
    src <- file.path(rc_repro_fixtures, s)
    if (!file.exists(src)) src <- file.path(rc_fixtures, "scripts", s)
    file.copy(src, file.path(root, s))
    names <- c(names, s)
  }
  for (nm in names(extra)) {
    writeLines(extra[[nm]], file.path(root, nm), sep = "")
    names <- c(names, nm)
  }
  run_tbl <- data.frame(file_name = names, script_path = file.path(root, names),
                        run_dir = root)
  lib_dir <- NULL
  if (isTRUE(lib)) {
    lib_dir <- file.path(root, "lib_x")
    dir.create(lib_dir)
  }
  out <- repro_run_scripts(run_tbl, order = order %||% names, lib_dir = lib_dir, ...)
  out$elapsed <- NULL
  # when each script ran (metacheck 0.4.4.20) varies between runs
  for (col in c("started_at", "ended_at")) out[[col]][!is.na(out[[col]])] <- "<time>"
  for (col in c("error", "stdout", "stderr")) out[[col]] <- rc_unroot(out[[col]], root)
  out$script_lines <- lapply(out$script_lines, rc_unroot, root = root)
  out
}

# repro_core_review: layout copies that must fail quietly (a target whose
# parent is a file, a directory source, a missing source) next to good ones.
rc_materialize_review <- function() {
  td <- tempfile()
  dir.create(td)
  src <- file.path(td, "src.csv")
  writeLines("a", src)
  srcdir <- file.path(td, "adir")
  dir.create(srcdir)
  plan <- data.frame(
    file_name = c("src.csv", "src2.csv", "adir", "missing.csv", "src.csv"),
    target_path = c("a", "a/b.csv", "d/dir", "m/x.csv", "e/f/g.csv"),
    original_target = c(NA, "a/c/orig.csv", NA, "m/orig.csv", ""))
  sd <- data.frame(file_name = c("src.csv", "src2.csv", "adir"),
                   file_location = c(src, src, srcdir))
  x <- rc_materialize(plan, sd)
  x$materialised$source <- rc_unroot(x$materialised$source, td)
  x
}

# .repro_cran_archive_install() with the Archive listing request mocked: what
# readLines() does for a 404 (a warning with the status, then an error), for an
# unreachable host (an error without a 404 status) and for a listing without
# tarballs. The install step itself is never reached.
rc_archive_install <- function(mode) {
  rl <- switch(mode,
    not_found = function(con, ...) {
      warning(sprintf("cannot open URL '%s': HTTP status was '404 Not Found'", con), call. = FALSE)
      stop(sprintf("cannot open the connection to '%s'", con), call. = FALSE)
    },
    server_error = function(con, ...) {
      warning(sprintf("cannot open URL '%s': HTTP status was '503 Service Unavailable'", con), call. = FALSE)
      stop(sprintf("cannot open the connection to '%s'", con), call. = FALSE)
    },
    unreachable = function(con, ...) {
      warning(sprintf("URL '%s': status was 'Could not resolve host'", con), call. = FALSE)
      stop(sprintf("cannot open the connection to '%s'", con), call. = FALSE)
    },
    no_tarballs = function(con, ...) c("<html>", "nothing here", "</html>"))
  testthat::with_mocked_bindings(
    metacheck:::.repro_cran_archive_install("somepkg", tempfile(), tempfile()),
    readLines = rl, .package = "base")
}

# The install.R script repro_install_deps_docker() writes: the script is
# captured where it is written, and the container is never started.
rc_docker_install_script <- function(install_deps) {
  captured <- NULL
  testthat::with_mocked_bindings(
    testthat::with_mocked_bindings(
      suppressWarnings(repro_install_deps_docker(install_deps, tempfile(), timeout = 1)),
      writeLines = function(text, con, ...) { captured <<- text; invisible() },
      .package = "base"),
    # the library volume is looked up first (`docker volume inspect`); say it is there
    run = function(command, args = character(0), ...) {
      if (identical(args[1], "volume")) return(list(status = 0L, stdout = "", stderr = ""))
      stop("docker is not started in this case")
    },
    process = list(new = function(...) stop("docker is not started in this case")),
    .package = "processx")
  captured
}

# The deposit's own copies of packages and their copy for the Docker install (#588);
# twin of parity_support.deposit_packages().
rc_deposit_packages <- function() {
  root <- file.path(tempfile(), "root")
  pkg <- file.path(root, "rel.zip/owner-mypkg-1a2b")
  dir.create(file.path(pkg, "R"), recursive = TRUE)
  writeLines(c("Package: mypkg", "Version: 1.0.0"), file.path(pkg, "DESCRIPTION"))
  writeLines("f <- function() 1", file.path(pkg, "R/f.R"))
  writeLines("x", file.path(pkg, "big_data.csv"))
  dir.create(file.path(root, "_archive"))
  for (v in c("0.2.0", "0.10.1", "0.9"))
    file.create(file.path(root, "_archive", paste0("lay_", v, ".tar.gz")))
  dir.create(file.path(root, "renv/library/other"), recursive = TRUE)
  writeLines(c("Package: other", "Version: 2.0", "Built: R 4.3.1; ; 2023-01-01; unix"),
             file.path(root, "renv/library/other/DESCRIPTION"))
  found <- metacheck:::.repro_deposit_packages(root, c("mypkg", "lay", "other", "notthere"))
  box <- file.path(tempfile(), "box")
  dir.create(box, recursive = TRUE)
  inside <- metacheck:::.repro_copy_deposit_packages(found, box)
  list(found = as.list(rc_unroot(found, root)), inside = as.list(inside), files = rc_listing(box),
       none = length(metacheck:::.repro_deposit_packages(root, "notthere")),
       no_root = length(metacheck:::.repro_deposit_packages(NULL, "mypkg")))
}

# One folder several scripts stopped on: made once, each runs again (#590); twin of
# parity_support.failed_folders().
rc_failed_folders <- function() {
  root <- file.path(tempfile(), "root")
  dir.create(file.path(root, "code"), recursive = TRUE)
  res <- data.frame(file_name = c("f1.R", "f2.R", "f3.R"), outcome = "errored", stderr = "",
                    error = "Error in `ggsave()`:\n! Cannot find directory 'Figures/'.")
  run_tbl <- data.frame(file_name = res$file_name, run_dir = file.path(root, "code"))
  made <- metacheck:::.repro_make_failed_write_folders(res, run_tbl, root)
  dir.create(file.path(root, "code", "Other"))
  res$error <- "Error in `ggsave()`:\n! Cannot find directory 'Other/'."
  again <- metacheck:::.repro_make_failed_write_folders(res, run_tbl, root)
  list(made = made, text = metacheck:::.repro_folders_made_text(made), again = nrow(again),
       folder = dir.exists(file.path(root, "code", "Figures")))
}

# Of several different files of one name, the one in the folders the path names (#590);
# twin of parity_support.place_by_tail().
rc_place_by_tail <- function() {
  root <- file.path(tempfile(), "root")
  for (d in c("zip/output/ADMIXTURE/popmap", "zip/output/RAxML", "code"))
    dir.create(file.path(root, d), recursive = TRUE)
  writeLines("A", file.path(root, "zip/output/ADMIXTURE/popmap/popmap_Cm.txt"))
  writeLines("B", file.path(root, "zip/output/RAxML/popmap_Cm.txt"))
  before <- metacheck:::.repro_sandbox_names(root)
  res <- data.frame(file_name = "plot.R", outcome = "errored", stderr = "",
                    error = "cannot open file 'output/ADMIXTURE/popmap/popmap_Cm.txt': No such file or directory")
  run_tbl <- data.frame(file_name = "plot.R", run_dir = file.path(root, "code"))
  placed <- metacheck:::.repro_place_from_deposit(res, run_tbl, root, before)
  copy <- readLines(file.path(root, "code/output/ADMIXTURE/popmap/popmap_Cm.txt"))
  res$error <- "cannot open file 'other/popmap_Cm.txt': No such file or directory"
  list(placed = placed, copy = copy,
       none = nrow(metacheck:::.repro_place_from_deposit(res, run_tbl, root, before)),
       tail = metacheck:::.repro_path_tail_match("output/RAxML/popmap_HC.txt",
                c("x/output/RAxML/popmap_HC.txt", "y/popmap_HC.txt")))
}

# The recorded versions of a run and what the install did (#652); twin of
# parity_support.recorded_report().
rc_recorded_report <- function(kind) {
  rec <- list(deps = data.frame(package = c("a", "b", "c", "d"), source = c("cran", "cran", "cran", "bioc"),
                                ref = NA_character_, base = FALSE, version = c("1.0", "2.0", NA, "3.0"),
                                recorded_from = "renv.lock"),
              kept_with_r = data.frame(package = "Matrix", version = "1.5-1"), dates = character(0),
              date_failed = FALSE)
  res <- data.frame(package = c("a", "b", "c", "d"), source = "cran", installed = c(TRUE, TRUE, TRUE, FALSE),
                    message = c("", "", "", "no such package"), version_recorded = c("1.0", "2.0", NA, "3.0"),
                    version_installed = c("1.0", "2.5", "9.9", NA),
                    version_note = c("", "could not build", "", ""))
  vp <- list(r_versions = "4.3.1",
             renv_packages = data.frame(file_name = "renv.lock", package = "a", version = "1.0", source = "Repository"),
             session_packages = NULL, pin_dates = NULL)
  declared <- FALSE
  if (kind == "snapshot") rec$snapshot_date <- "2025-11-18"
  if (kind %in% c("no_build", "no_build_declared", "no_build_shared")) {
    res$version_note[1:2] <- "the recorded version does not build on R 4.6.1: error: 'Rf_allocSExp' was not declared"
    res$version_installed[1] <- "1.5"
  }
  if (kind == "no_build_declared") declared <- TRUE
  if (kind == "requirements")
    rec$requirements <- list(
      replaced = data.frame(package = c("knitr", "rmarkdown"), from = c("1.50", "2.29"), to = c("1.46", "2.20"),
                            needs = "xfun", has = "0.52"),
      unmet = data.frame(package = "quarto", needs = "xfun", required = "0.53", has = "0.52"))
  # the heading and the paragraph (the table is a widget of its own)
  run <- function() metacheck:::.repro_recorded_report(rec, res, vp, "docker", declared)[1:2]
  if (kind == "no_build_shared") withr::with_options(list(metacheck.keys.shared = TRUE), run()) else run()
}

# What the load check found, put in the install results (#652); twin of
# parity_support.load_check_apply().
rc_load_check_apply <- function() {
  ir <- data.frame(package = c("xfun", "knitr", "sf"), source = "cran", installed = TRUE, message = "",
                   category = NA_character_, version_recorded = c("0.52", NA, NA),
                   version_installed = c("0.52", "1.50", "1.0-1"), version_note = "")
  found <- list(set_aside = NULL,
                not_loading = data.frame(package = "sf", message = paste0(
                  "the package does not load: unable to load shared object 'sf.so': ",
                  "libgdal.so.34: cannot open shared object file: No such file or directory")),
                replaced = data.frame(package = "knitr", from = "1.50", to = "1.46", needs = "xfun", has = "0.52"),
                unmet = data.frame(package = "rmarkdown", needs = "xfun", required = "0.53", has = "0.52"))
  out <- metacheck:::.repro_load_check_apply(ir, found)
  req <- attr(out, "requirements")
  attr(out, "requirements") <- NULL
  list(out = out, requirements = req)
}

# The requirements the installed packages do not meet, from DESCRIPTION files in
# folders (#652, point 4); twin of parity_support.unmet_requirements().
rc_unmet_requirements <- function() {
  lib <- file.path(tempfile(), "lib")
  other <- file.path(tempfile(), "other")
  desc <- function(l, pkg, version, imports = NULL, depends = NULL, linking = NULL) {
    dir.create(file.path(l, pkg, "Meta"), recursive = TRUE, showWarnings = FALSE)
    writeLines(c(paste("Package:", pkg), paste("Version:", version), "Title: t", "Description: d",
                 "License: MIT", if (!is.null(imports)) paste("Imports:", imports),
                 if (!is.null(depends)) paste("Depends:", depends),
                 if (!is.null(linking)) paste("LinkingTo:", linking)), file.path(l, pkg, "DESCRIPTION"))
  }
  desc(lib, "xfun", "0.52")
  desc(lib, "knitr", "1.50", imports = "xfun (>= 0.54), evaluate (>= 0.15),\n    highr")
  desc(lib, "evaluate", "1.0.0")
  desc(lib, "rmarkdown", "2.29", depends = "R (>= 3.5)", imports = "knitr (>= 1.43), xfun (>= 0.36)")
  desc(lib, "cpp11", "0.4.0")
  desc(lib, "sf", "1.0-1", linking = "cpp11 (>= 0.4.6)")
  dir.create(file.path(lib, "notapackage"))
  desc(other, "xfun", "0.60")
  list(one = metacheck:::.repro_unmet_requirements(lib),
       two = metacheck:::.repro_unmet_requirements(c(other, lib)),
       none = is.null(metacheck:::.repro_unmet_requirements(other)),
       empty = is.null(metacheck:::.repro_unmet_requirements(file.path(tempfile(), "nothing"))))
}

# The copy of CRAN that holds every recorded version, with the lists of CRAN and
# of the copies mocked (#652); twin of parity_support.snapshot_date().
rc_snapshot_date <- function(kind) {
  versions <- c(jsonlite = "2.0.0", ggplot2 = "4.0.1", mypkg = "0.1")
  asked <- character(0)
  published <- function(v) stats::setNames(as.Date(c("2025-10-01", "2025-11-14", NA)), names(v))
  copies <- function(pkgs, date) {
    asked <<- c(asked, date)
    got <- c("2.0.0", if (kind == "never" || date < "2025-11-18") "4.0.0" else "4.0.1")
    structure(stats::setNames(got[seq_along(pkgs)], pkgs), failed = FALSE)
  }
  if (kind == "unreadable") copies <- function(pkgs, date) {
    asked <<- c(asked, date)
    structure(stats::setNames(rep(NA_character_, length(pkgs)), pkgs), failed = TRUE)
  }
  if (kind == "no_dates") published <- function(v) stats::setNames(rep(as.Date(NA), length(v)), names(v))
  date <- testthat::with_mocked_bindings(
    metacheck:::.repro_snapshot_date(versions),
    .repro_cran_published = published, .repro_date_versions = copies, .package = "metacheck")
  list(date = date, asked = asked)
}
