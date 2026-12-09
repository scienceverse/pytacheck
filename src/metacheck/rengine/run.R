# The R engine's runner: R metacheck's own checks, run on one paper, written as canonical JSON.
#
#   Rscript run.R <request.json> <result.json>
#
# The request (written by metacheck.rengine) names the paper file (a bibr JSON or a GROBID
# XML file, read with metacheck::read()), the modules, their arguments and how to run them:
#
#   chain = TRUE    report_module_run(): in order, each module seeing the earlier outputs, a
#                   failed module a "fail" output, sorted by section (what report() runs)
#   chain = FALSE   module_run() for each module on its own, a failed module the "fail"
#                   output of metacheck's plumber POST /check
#   report_style = "checklist"
#                   paper mode only: run the modules once under metacheck::report_type("checklist"),
#                   shape those exact outputs as report_module_run() returns (named list sorted by
#                   section with the paper as an attribute), then render R metacheck's static
#                   checklist HTML via metacheck::report_qmd() + rmarkdown::render() (using Pandoc
#                   on PATH, temp files inside TMPDIR). If rendering fails or exceeds
#                   checklist_max_bytes, record report_error without failing the check run so the
#                   caller can fall back to pytacheck's layout.
#   mode = "repository"
#                   no paper: test_paper() titled with `name`, running `modules` (default
#                   repo_check, code_check, data_check, codebook_check) via
#                   report_module_run() with local_path = `repository` and local_only = TRUE
#                   on the first module (what report_repository() runs)
#   info = TRUE     no paper: only the versions and the modules this installation has
#   run_user        the run user R must run as (on an isolated server), with run_uid and
#                   run_gid: R refuses to run unless each of its user ids is run_uid, each of
#                   its group ids is run_gid and none of its other groups is root's
#                   (/proc/self/status), before it reads the paper
#
# The result is canonical.R's encoding (next to this file) of a list: metacheck_version,
# metacheck_commit (the commit metacheck was installed from, its DESCRIPTION's RemoteSha, or
# ""), r_version, effective_user (the user R runs as), modules (info) or outputs (the module
# outputs, by name), tables (below), optional report_html / report_seconds / report_error (when
# report_style = "checklist"), and error (a message, when the paper could not be read or the
# run failed as a whole).
#
# scroll_table() is replaced while the modules run: instead of an R chunk holding the
# deparsed table (which only Quarto with R could render), it keeps the table and returns
# the marker "<!-- pytacheck-r-table N -->"; metacheck.rengine puts the N-th table of
# `tables` back in its place as a table block. When report_style = "checklist", the original
# scroll_table() output is also recorded so the checklist .Rmd can restore those chunks and
# render static HTML tables via knitr/rmarkdown.
local({
  args <- commandArgs(trailingOnly = TRUE)
  if (length(args) != 2) stop("usage: Rscript run.R <request.json> <result.json>")
  request <- jsonlite::fromJSON(args[[1]], simplifyVector = TRUE,
                                simplifyDataFrame = FALSE, simplifyMatrix = FALSE)
  # an isolated run runs as its run user or not at all: an Rscript wrapper that does not drop
  # to it (its user and its group, with no group of root's) would read the paper with the
  # server's rights
  running_as <- Sys.info()[["effective_user"]]
  as_run_user <- function() {
    status <- tryCatch(readLines("/proc/self/status", warn = FALSE), error = function(e) character())
    ids <- function(field) {
      line <- grep(paste0("^", field, ":"), status, value = TRUE)
      if (length(line) != 1) return(NULL)
      values <- strsplit(trimws(sub("^[^:]*:", "", line)), "[[:space:]]+")[[1]]
      suppressWarnings(as.numeric(values[nzchar(values)]))
    }
    uid <- ids("Uid")
    gid <- ids("Gid")
    groups <- ids("Groups")
    identical(running_as, request$run_user) &&
      length(request$run_uid) == 1 && length(request$run_gid) == 1 &&
      length(uid) == 4 && isTRUE(all(uid == request$run_uid)) &&
      length(gid) == 4 && isTRUE(all(gid == request$run_gid)) &&
      !is.null(groups) && !anyNA(groups) && !(0 %in% groups)
  }
  if (!is.null(request$run_user) && !as_run_user()) {
    message("R runs as ", running_as, ", not as the run user ", request$run_user, " (uid ",
            request$run_uid, ", gid ", request$run_gid, ", no group of root's): the Rscript ",
            "wrapper must drop to it")
    quit(save = "no", status = 3)
  }
  here <- dirname(normalizePath(sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE)[[1]])))
  source(file.path(here, "canonical.R"), local = TRUE)

  `%||%` <- function(x, y) if (is.null(x)) y else x
  result <- list(effective_user = running_as)
  write_result <- function() {
    json <- as.character(pc_to_json(pc_canonical(result)))
    con <- file(args[[2]], open = "wb")
    on.exit(close(con))
    writeBin(charToRaw(enc2utf8(json)), con)
  }

  tables <- list()
  table_md <- list()
  orig_scroll_table <- NULL
  want_checklist <- FALSE

  capture_table <- function(table, colwidths = "auto", maxrows = 2, escape = FALSE,
                            column = "body") {
    # as metacheck's scroll_table(): a vector is a one-column table, an empty table is ""
    if (is.atomic(table)) {
      table <- data.frame(table)
      colnames(table) <- ""
    }
    if (is.null(table) || nrow(table) == 0 || ncol(table) == 0) return("")
    idx <- length(tables) + 1L
    tables[[idx]] <<- list(
      table = table, colwidths = colwidths, maxrows = maxrows, escape = escape,
      column = column
    )
    if (want_checklist && is.function(orig_scroll_table)) {
      table_md[[idx]] <<- orig_scroll_table(
        table, colwidths = colwidths, maxrows = maxrows, escape = escape, column = column
      )
    }
    sprintf("\n<!-- pytacheck-r-table %d -->\n", idx)
  }

  restore_tables <- function(text) {
    if (!length(table_md) || !is.character(text)) return(text)
    pat <- "<!-- pytacheck-r-table ([0-9]+) -->"
    m <- gregexpr(pat, text, perl = TRUE)
    regmatches(text, m) <- lapply(regmatches(text, m), function(hits) {
      if (!length(hits)) return(hits)
      vapply(hits, function(h) {
        idx <- suppressWarnings(as.integer(sub(pat, "\\1", h, perl = TRUE)))
        if (!is.na(idx) && idx >= 1L && idx <= length(table_md)) table_md[[idx]] else h
      }, character(1), USE.NAMES = FALSE)
    })
    text
  }

  as_report_outputs <- function(outputs, paper) {
    # Match report_module_run()'s return shape (metacheck R/report.R:535-559):
    # flat module outputs sorted by section, with the paper attached as an attribute.
    shaped <- lapply(outputs, function(mo) {
      mo$paper <- NULL
      mo$prev_outputs <- NULL
      mo
    })
    section_levels <- c("general", "intro", "method", "results", "discussion", "reference")
    sections <- vapply(
      shaped,
      function(mo) {
        sec <- mo$section
        if (is.character(sec) && length(sec) >= 1L && !is.na(sec[[1]])) sec[[1]] else NA_character_
      },
      character(1)
    )
    mod_order <- order(as.integer(factor(sections, levels = section_levels)), na.last = TRUE)
    shaped <- shaped[mod_order]
    attr(shaped, "paper") <- paper
    shaped
  }

  render_checklist <- function(outputs, paper, max_bytes) {
    t0 <- proc.time()[["elapsed"]]
    tryCatch({
      if (!requireNamespace("rmarkdown", quietly = TRUE)) {
        stop("rmarkdown package is not installed")
      }
      prev_pandoc_env <- Sys.getenv("RSTUDIO_PANDOC", unset = NA)
      on.exit({
        if (is.na(prev_pandoc_env)) Sys.unsetenv("RSTUDIO_PANDOC")
        else Sys.setenv(RSTUDIO_PANDOC = prev_pandoc_env)
      }, add = TRUE)
      if (!rmarkdown::pandoc_available()) {
        pandoc_fn <- get0(".report_pandoc_dir", envir = asNamespace("metacheck"), inherits = FALSE)
        pandoc_dir <- if (is.function(pandoc_fn)) tryCatch(pandoc_fn(), error = function(e) NULL) else NULL
        if (!is.null(pandoc_dir) && nzchar(pandoc_dir)) {
          Sys.setenv(RSTUDIO_PANDOC = pandoc_dir)
        }
      }
      if (!rmarkdown::pandoc_available()) {
        stop("pandoc is not available")
      }

      checklist_outputs <- as_report_outputs(outputs, paper)
      report_text <- metacheck::report_qmd(checklist_outputs, paper)
      report_text <- restore_tables(report_text)

      render_dir <- tempfile("checklist-")
      dir.create(render_dir, recursive = TRUE, showWarnings = FALSE)
      on.exit(unlink(render_dir, recursive = TRUE, force = TRUE), add = TRUE)

      temp_input <- file.path(render_dir, "report.Rmd")
      temp_output <- file.path(render_dir, "report.html")
      con <- file(temp_input, open = "wb")
      writeBin(charToRaw(enc2utf8(paste(report_text, collapse = "\n"))), con)
      close(con)

      # _report_checklist.Rmd sets section_divs: false, so rmarkdown's Pandoc 2.9 header-attrs
      # script shim is a dead-code no-op; turning it off keeps the checklist HTML strictly JS-free.
      prev_header_attr <- getOption("rmarkdown.html_dependency.header_attr")
      options(rmarkdown.html_dependency.header_attr = FALSE)
      on.exit(options(rmarkdown.html_dependency.header_attr = prev_header_attr), add = TRUE)

      rendered <- rmarkdown::render(
        input = temp_input,
        output_file = basename(temp_output),
        output_dir = render_dir,
        intermediates_dir = render_dir,
        knit_root_dir = render_dir,
        quiet = TRUE,
        envir = new.env(parent = globalenv())
      )
      if (!file.exists(rendered)) {
        stop("rendered checklist report file was not created")
      }
      size <- as.numeric(file.info(rendered)$size)
      if (is.na(size) || size <= 0) {
        stop("rendered checklist report is empty")
      }
      if (!is.na(max_bytes) && max_bytes > 0 && size > max_bytes) {
        stop(sprintf("rendered checklist report (%.0f bytes) exceeds cap (%.0f bytes)",
                     size, max_bytes))
      }
      html <- rawToChar(readBin(rendered, what = "raw", n = size))
      Encoding(html) <- "UTF-8"
      result$report_html <<- html
      result$report_seconds <<- as.numeric(proc.time()[["elapsed"]] - t0)
    }, error = function(e) {
      result$report_error <<- conditionMessage(e)
      result$report_seconds <<- as.numeric(proc.time()[["elapsed"]] - t0)
      NULL
    })
  }

  failed <- function(module, e) {
    # metacheck's plumber POST /check: a module that fails is a "fail" output
    structure(
      list(
        module = module,
        title = module,
        table = NULL,
        summary_table = NULL,
        summary_text = "Error running module",
        report = paste0("Error running module '", module, "': ", conditionMessage(e)),
        traffic_light = "fail",
        section = "general"
      ),
      class = "metacheck_module_output"
    )
  }

  outcome <- tryCatch({
    suppressPackageStartupMessages(library(metacheck))
    result$metacheck_version <- as.character(utils::packageVersion("metacheck"))
    result$metacheck_commit <- as.character(utils::packageDescription("metacheck")$RemoteSha %||% "")
    result$r_version <- paste(R.version$major, R.version$minor, sep = ".")
    if (isTRUE(request$info)) {
      result$modules <- tools::file_path_sans_ext(
        list.files(system.file("modules", package = "metacheck"), pattern = "\\.R$")
      )
    } else if (identical(request$mode, "repository")) {
      orig_scroll_table <- get("scroll_table", envir = asNamespace("metacheck"))
      utils::assignInNamespace("scroll_table", capture_table, ns = "metacheck")
      on.exit(utils::assignInNamespace("scroll_table", orig_scroll_table, ns = "metacheck"), add = TRUE)

      repo_path <- normalizePath(request$repository, winslash = "/", mustWork = TRUE)
      modules <- as.character(unlist(request$modules))
      if (!length(modules)) {
        modules <- c("repo_check", "code_check", "data_check", "codebook_check")
      }
      margs <- request$args
      if (!is.list(margs)) margs <- list()
      first <- modules[[1]]
      margs[[first]] <- utils::modifyList(
        margs[[first]] %||% list(),
        list(local_path = repo_path, local_only = TRUE)
      )
      paper <- metacheck::test_paper()
      paper$info$title <- as.character(request$name %||% basename(repo_path))[[1]]
      outputs <- metacheck::report_module_run(paper, modules, args = margs)
      result$outputs <- unclass(outputs)[names(outputs)]
      result$tables <- tables
    } else {
      want_checklist <- identical(request$report_style, "checklist")
      checklist_max_bytes <- suppressWarnings(
        as.numeric(request$checklist_max_bytes %||% (8 * 1024 * 1024))
      )
      if (want_checklist) {
        if (!exists("report_type", envir = asNamespace("metacheck"), inherits = FALSE)) {
          result$report_error <- "metacheck does not support report_type('checklist')"
          want_checklist <- FALSE
        } else {
          prev_report_type <- metacheck::report_type()
          rt_ok <- tryCatch({
            metacheck::report_type("checklist")
            TRUE
          }, error = function(e) {
            result$report_error <<- conditionMessage(e)
            FALSE
          })
          if (rt_ok) {
            on.exit(metacheck::report_type(prev_report_type), add = TRUE)
          } else {
            want_checklist <- FALSE
          }
        }
      }

      orig_scroll_table <- get("scroll_table", envir = asNamespace("metacheck"))
      utils::assignInNamespace("scroll_table", capture_table, ns = "metacheck")
      on.exit(utils::assignInNamespace("scroll_table", orig_scroll_table, ns = "metacheck"), add = TRUE)

      paper <- metacheck::read(request$paper)
      modules <- as.character(unlist(request$modules))
      margs <- request$args
      if (!is.list(margs)) margs <- list()
      outputs <- if (isTRUE(request$chain)) {
        metacheck::report_module_run(paper, modules, args = margs)
      } else {
        out <- lapply(modules, function(module) {
          tryCatch(
            do.call(metacheck::module_run, c(list(paper = paper, module = module),
                                             margs[[module]] %||% list())),
            error = function(e) failed(module, e)
          )
        })
        names(out) <- modules
        out
      }
      result$outputs <- unclass(outputs)[names(outputs)]
      result$tables <- tables

      # Restore scroll_table before rendering the checklist report so knitr runs in-process
      # against metacheck's real scroll_table / report_table.
      utils::assignInNamespace("scroll_table", orig_scroll_table, ns = "metacheck")
      if (want_checklist) {
        render_checklist(outputs, paper, checklist_max_bytes)
      }
    }
    NULL
  }, error = function(e) conditionMessage(e))
  if (!is.null(outcome)) result$error <- outcome
  write_result()
})
