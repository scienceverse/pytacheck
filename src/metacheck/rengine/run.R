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
# outputs, by name), tables (below), and error (a message, when the paper could not be read or
# the run failed as a whole).
#
# scroll_table() is replaced while the modules run: instead of an R chunk holding the
# deparsed table (which only Quarto with R could render), it keeps the table and returns
# the marker "<!-- pytacheck-r-table N -->"; metacheck.rengine puts the N-th table of
# `tables` back in its place as a table block.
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
  capture_table <- function(table, colwidths = "auto", maxrows = 2, escape = FALSE,
                            column = "body") {
    # as metacheck's scroll_table(): a vector is a one-column table, an empty table is ""
    if (is.atomic(table)) {
      table <- data.frame(table)
      colnames(table) <- ""
    }
    if (is.null(table) || nrow(table) == 0 || ncol(table) == 0) return("")
    tables[[length(tables) + 1]] <<- list(
      table = table, colwidths = colwidths, maxrows = maxrows, escape = escape,
      column = column
    )
    sprintf("\n<!-- pytacheck-r-table %d -->\n", length(tables))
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
      utils::assignInNamespace("scroll_table", capture_table, ns = "metacheck")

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
      utils::assignInNamespace("scroll_table", capture_table, ns = "metacheck")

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
    }
    NULL
  }, error = function(e) conditionMessage(e))
  if (!is.null(outcome)) result$error <- outcome
  write_result()
})
