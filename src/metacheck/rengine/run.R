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
#                   paper mode only: run the modules once under metacheck::report_type("checklist")
#                   and build R metacheck's checklist page from those exact outputs (see
#                   render_checklist() below). If building it fails, takes Pandoc longer than
#                   checklist_seconds (or than what is left of time_limit, the seconds the
#                   caller gives the whole run) or exceeds checklist_max_bytes, record
#                   report_error without failing the check run so the caller can fall back to
#                   pytacheck's layout. checklist_nonce, when given, marks where the modules'
#                   own text is on the page (see render_checklist()).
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
# outputs, by name), tables (below), optional report_html / report_css / report_title /
# report_seconds / report_error (when report_style = "checklist"), and error (a message, when
# the paper could not be read or the run failed as a whole).
#
# scroll_table() is replaced while the modules run: instead of an R chunk holding the
# deparsed table (which only Quarto with R could render), it keeps the table and returns
# the marker "<!-- pytacheck-r-table N -->"; metacheck.rengine puts the N-th table of
# `tables` back in its place as a table block. The checklist page puts each table back as
# the static HTML table metacheck::report_table() makes of it (render_checklist()).
#
# The checklist page is built without rendering any text as R Markdown: metacheck::report_qmd()
# only assembles the page's Markdown (with placeholders for the paper's title and DOI, so the
# page's header holds no paper text), the tables are made here as above, and Pandoc turns the
# Markdown into an HTML fragment in --sandbox mode, with no template and no resource embedded
# or fetched, within a time and a memory limit. The title and DOI are put back HTML-escaped.
# The text the modules give (what was found and the details, which quote the paper) is put
# between two marks made of the caller's nonce, which the paper cannot know; metacheck.rengine
# sanitizes the fragment, takes the template's classes and ids out of what is between the
# marks, and builds the page around it with the template's style sheet (report_css) and title
# (report_title).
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
  scalar_chr <- function(x, default = NULL) {
    if (is.null(x)) return(default)
    vals <- as.character(unlist(x, use.names = FALSE))
    vals <- vals[!is.na(vals) & nzchar(vals)]
    if (!length(vals)) default else paste(vals, collapse = " ")
  }
  emit_progress <- function(payload) {
    if (!isTRUE(request$progress)) return(invisible(NULL))
    tryCatch({
      line <- paste0(
        "PYTACHECK_PROGRESS ",
        as.character(jsonlite::toJSON(payload, auto_unbox = TRUE, null = "null"))
      )
      cat(line, "\n", sep = "", file = stderr())
      flush(stderr())
    }, error = function(e) NULL)
    invisible(NULL)
  }
  with_module_progress <- function(modules, expr) {
    if (!isTRUE(request$progress)) return(force(expr))
    ns <- asNamespace("metacheck")
    orig_module_run <- get("module_run", envir = ns, inherits = FALSE)
    total <- length(modules)
    idx <- 0L
    depth <- 0L
    wrapped <- function(paper, module, ...) {
      top <- depth == 0L
      mod_name <- scalar_chr(module, "")
      if (top) {
        idx <<- idx + 1L
        emit_progress(list(
          event = "module_start",
          module = mod_name,
          completed = idx - 1L,
          total = total
        ))
      }
      depth <<- depth + 1L
      err_msg <- NULL
      res <- NULL
      on.exit({
        depth <<- depth - 1L
        if (top) {
          if (!is.null(err_msg)) {
            emit_progress(list(
              event = "module_error",
              module = mod_name,
              status = "fail",
              completed = idx,
              total = total,
              error = err_msg
            ))
          } else {
            tl <- if (is.list(res)) scalar_chr(res$traffic_light, "info") else "info"
            st <- if (is.list(res)) scalar_chr(res$summary_text, NULL) else NULL
            emit_progress(list(
              event = "module_complete",
              module = mod_name,
              status = tl,
              completed = idx,
              total = total,
              summary_text = st
            ))
          }
        }
      }, add = TRUE)
      res <- tryCatch(
        orig_module_run(paper = paper, module = module, ...),
        error = function(e) {
          err_msg <<- conditionMessage(e)
          stop(e)
        }
      )
      res
    }
    utils::assignInNamespace("module_run", wrapped, ns = "metacheck")
    on.exit(utils::assignInNamespace("module_run", orig_module_run, ns = "metacheck"), add = TRUE)
    force(expr)
  }
  result <- list(effective_user = running_as)
  write_result <- function() {
    json <- as.character(pc_to_json(pc_canonical(result)))
    con <- file(args[[2]], open = "wb")
    on.exit(close(con))
    writeBin(charToRaw(enc2utf8(json)), con)
  }

  tables <- list()

  # maxchars: since metacheck 0.6.1.37. The dots take an argument a later metacheck adds: the
  # table is then shown without what it asks for, instead of the module failing.
  capture_table <- function(table, colwidths = "auto", maxrows = 2, escape = FALSE,
                            column = "body", maxchars = NULL, ...) {
    # as metacheck's scroll_table(): a vector is a one-column table, an empty table is ""
    if (is.atomic(table)) {
      table <- data.frame(table)
      colnames(table) <- ""
    }
    if (is.null(table) || nrow(table) == 0 || ncol(table) == 0) return("")
    tables[[length(tables) + 1]] <<- list(
      table = table, colwidths = colwidths, maxrows = maxrows, escape = escape,
      column = column, maxchars = maxchars
    )
    sprintf("\n<!-- pytacheck-r-table %d -->\n", length(tables))
  }

  # The static HTML of the N-th captured table, as the R chunk scroll_table() writes would
  # show it in a checklist report, but made by calling metacheck::report_table() on the table
  # itself. The same limits apply (rows, columns and characters a report shows, with the line
  # saying what is left out).
  table_html <- function(entry) {
    table <- entry$table
    n_cols <- ncol(table)
    note <- NULL
    limits <- get0(".report_table_limits", envir = asNamespace("metacheck"), inherits = FALSE)
    if (is.function(limits)) {
      limited <- if ("max_chars" %in% names(formals(limits))) {
        limits(table, entry$maxchars)
      } else {
        limits(table)
      }
      table <- limited$table
      note <- limited$note
    }
    colwidths <- entry$colwidths
    if (ncol(table) < n_cols && length(colwidths) > ncol(table)) {
      colwidths <- colwidths[seq_len(ncol(table))]
    }
    for (j in seq_along(table)) {
      if (is.factor(table[[j]])) table[[j]] <- as.character(table[[j]])
      if (is.character(table[[j]])) table[[j]] <- gsub("\n", "<br>", table[[j]])
    }
    html <- as.character(unclass(metacheck::report_table(
      table, colwidths, entry$maxrows, isTRUE(entry$escape)
    )))
    paste(c(html, if (!is.null(note)) c("", note)), collapse = "\n")
  }

  put_tables_back <- function(text) {
    pat <- "<!-- pytacheck-r-table ([0-9]+) -->"
    m <- gregexpr(pat, text, perl = TRUE)
    regmatches(text, m) <- lapply(regmatches(text, m), function(hits) {
      vapply(hits, function(h) {
        idx <- suppressWarnings(as.integer(sub(pat, "\\1", h, perl = TRUE)))
        if (!is.na(idx) && idx >= 1L && idx <= length(tables)) table_html(tables[[idx]]) else ""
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

  html_escape <- function(x) {
    x <- gsub("&", "&amp;", x, fixed = TRUE)
    x <- gsub("<", "&lt;", x, fixed = TRUE)
    x <- gsub(">", "&gt;", x, fixed = TRUE)
    x <- gsub("\"", "&quot;", x, fixed = TRUE)
    gsub("'", "&#39;", x, fixed = TRUE)
  }

  # Pandoc on PATH, else the copy metacheck's report() would use (Quarto's) or RSTUDIO_PANDOC's
  find_pandoc <- function() {
    exe <- unname(Sys.which("pandoc")[[1]])
    if (nzchar(exe)) return(exe)
    dirs <- Sys.getenv("RSTUDIO_PANDOC")
    pandoc_dir <- get0(".report_pandoc_dir", envir = asNamespace("metacheck"), inherits = FALSE)
    if (is.function(pandoc_dir)) {
      dirs <- c(tryCatch(pandoc_dir(), error = function(e) NULL), dirs)
    }
    for (dir in dirs[nzchar(dirs)]) {
      for (name in c("pandoc", "pandoc.exe")) {
        if (file.exists(file.path(dir, name))) return(file.path(dir, name))
      }
    }
    stop("pandoc is not available")
  }

  # The one match of a pattern in the page's head (the template), else an error: the head is
  # R metacheck's template, so anything else means a layout this runner does not know.
  one_match <- function(pattern, text) {
    m <- gregexpr(pattern, text, perl = TRUE)[[1]]
    if (length(m) != 1 || m[[1]] < 0) stop("unexpected checklist report layout")
    regmatches(text, list(m))[[1]]
  }

  # The text of a module's output, between the two marks made of the caller's nonce (an empty
  # text stays empty, so report_qmd() leaves out what it leaves out without the marks). Marks
  # on lines of their own are paragraphs of their own: they change nothing around them.
  between_marks <- function(x, nonce) {
    x <- as.character(x)
    some <- !is.na(x) & nzchar(x)
    x[some] <- paste0("PYTACHECKOPEN", nonce, "\n\n", x[some], "\n\nPYTACHECKCLOSE", nonce)
    x
  }

  # While report_qmd() runs, the helpers that hand it the modules' text put that text between
  # the marks: what each check found, what to do, why, its note and its details
  # (.checklist_checks()), a module's own section and full report (.checklist_module_sections())
  # and the repository's file tree (.checklist_file_tree()). The helpers themselves are R
  # metacheck's, called as they are: only their result (or the outputs given to them) is
  # changed. An R metacheck without them gives an error, so the page falls back rather than
  # being built without the marks.
  mark_module_text <- function(nonce) {
    ns <- asNamespace("metacheck")
    hooks <- c(".checklist_checks", ".checklist_module_sections", ".checklist_file_tree")
    if (!all(vapply(hooks, exists, logical(1), envir = ns, inherits = FALSE))) {
      stop("unexpected checklist report layout")
    }
    originals <- mget(hooks, envir = ns)
    utils::assignInNamespace(".checklist_checks", function(module_output) {
      checks <- originals[[".checklist_checks"]](module_output)
      for (col in intersect(c("found", "todo", "why", "note", "details"), names(checks))) {
        checks[[col]] <- between_marks(checks[[col]], nonce)
      }
      checks
    }, ns = "metacheck")
    utils::assignInNamespace(".checklist_module_sections", function(module_output) {
      originals[[".checklist_module_sections"]](lapply(module_output, function(mo) {
        if (length(mo$checklist_section)) {
          mo$checklist_section <- between_marks(paste(mo$checklist_section, collapse = "\n\n"), nonce)
        }
        mo$report <- between_marks(paste(mo$report %||% "", collapse = "\n\n"), nonce)
        mo
      }))
    }, ns = "metacheck")
    utils::assignInNamespace(".checklist_file_tree", function(module_output) {
      tree <- originals[[".checklist_file_tree"]](module_output)
      if (is.null(tree)) NULL else between_marks(tree, nonce)
    }, ns = "metacheck")
    function() {
      for (hook in hooks) utils::assignInNamespace(hook, originals[[hook]], ns = "metacheck")
    }
  }

  # R metacheck's checklist page (report_type("checklist")), built without rendering any text
  # as R Markdown: see the notes at the top of this file. Sets report_html (the page's body as
  # an HTML fragment, not sanitized yet), report_css (the template's style sheet), report_title
  # (the page's title, plain text) and report_seconds, or report_error. Pandoc gets at most
  # `seconds`, and no more than what is left of `time_limit` (the seconds the caller gives the
  # whole run, NA: none) less a margin for writing the result, so a slow page falls back
  # instead of ending the whole run.
  render_checklist <- function(outputs, paper, max_bytes, seconds, time_limit, nonce) {
    t0 <- proc.time()[["elapsed"]]
    tryCatch({
      pandoc <- find_pandoc()
      if (!grepl("^[0-9a-f]{0,64}$", nonce)) stop("the checklist nonce is not a hexadecimal string")

      # report_qmd() reads only the title and the DOI of the paper; it gets placeholders for
      # them, so the page's head (YAML, style sheet, masthead) holds no text from the paper
      first <- function(x) {
        x <- as.character(unlist(x))
        if (length(x) == 0 || is.na(x[[1]])) "" else enc2utf8(x[[1]])
      }
      title <- first(paper$info$title)
      doi <- first(paper$info$doi)
      title_mark <- "PYTACHECKCHECKLISTPAPERTITLE"
      doi_mark <- "PYTACHECKCHECKLISTPAPERDOI"
      stub <- list(info = data.frame(
        title = if (nzchar(title)) title_mark else "",
        doi = if (nzchar(doi)) doi_mark else "",
        stringsAsFactors = FALSE
      ))
      shaped <- as_report_outputs(outputs, paper)
      if (nzchar(nonce)) {
        # a module's intro is shown as it is (report_qmd() reads it straight from the output)
        for (i in seq_along(shaped)) {
          if (length(shaped[[i]]$intro)) shaped[[i]]$intro <- between_marks(shaped[[i]]$intro, nonce)
        }
        restore <- mark_module_text(nonce)
        on.exit(restore(), add = TRUE)
      }
      text <- enc2utf8(paste(metacheck::report_qmd(shaped, stub), collapse = "\n"))
      if (nzchar(nonce)) {
        restore()
        restore <- function() NULL
      }

      # the head ends where the template's setup chunk starts (older metacheck) or
      # right after </header> before ::: {.mc-main} (metacheck >= 0.5.2.39, which
      # removed the R setup chunk when tables became static HTML / #854)
      setup <- "```{r, include=FALSE}\nmetacheck::report_type(\"checklist\")\n```"
      at <- regexpr(setup, text, fixed = TRUE)
      if (at >= 0) {
        head <- substr(text, 1L, at - 1L)
        body <- substr(text, at + nchar(setup), nchar(text))
      } else {
        bat <- regexpr("</header>[ \t]*\r?\n\r?\n::: \\{\\.mc-main\\}", text, perl = TRUE)
        if (bat < 0) stop("unexpected checklist report layout")
        head_end <- bat + nchar("</header>") - 1L
        head <- substr(text, 1L, head_end)
        body <- substr(text, head_end + 1L, nchar(text))
      }
      if (grepl(title_mark, body, fixed = TRUE) || grepl(doi_mark, body, fixed = TRUE)) {
        stop("unexpected checklist report layout")
      }

      css <- sub("(?s)^<style>(.*)</style>$", "\\1", one_match("(?s)<style>.*?</style>", head),
                 perl = TRUE)
      masthead <- one_match("(?s)<header class=\"masthead\">.*?</header>", head)
      masthead <- gsub(title_mark, html_escape(title), masthead, fixed = TRUE)
      masthead <- gsub(doi_mark, html_escape(doi), masthead, fixed = TRUE)
      page_title <- one_match("(?m)^pagetitle: \"(.*)\"$", head)
      page_title <- sub("(?s)^pagetitle: \"(.*)\"$", "\\1", page_title, perl = TRUE)
      page_title <- gsub("\\\\(.)", "\\1", page_title, perl = TRUE)
      page_title <- gsub(title_mark, title, page_title, fixed = TRUE)

      render_dir <- tempfile("checklist-")
      dir.create(render_dir, recursive = TRUE, showWarnings = FALSE)
      on.exit(unlink(render_dir, recursive = TRUE, force = TRUE), add = TRUE)
      input <- file.path(render_dir, "body.md")
      output <- file.path(render_dir, "body.html")
      messages <- file.path(render_dir, "pandoc.log")
      con <- file(input, open = "wb")
      writeBin(charToRaw(enc2utf8(put_tables_back(body))), con)
      close(con)

      # Markdown to an HTML fragment as rmarkdown::html_document() reads it (the template's
      # md_extensions), with no YAML metadata, no template, no filter and nothing embedded:
      # --sandbox keeps Pandoc from reading or fetching anything but the input. Text cannot
      # define LaTeX macros or make footnotes (Pandoc moves them to the end of the page, away
      # from the marks), Pandoc's heap is capped (+RTS -M) and it is stopped after `budget`
      # seconds, so a slow conversion falls back instead of holding the R slot.
      budget <- seconds
      if (!is.na(time_limit)) budget <- min(budget, time_limit - proc.time()[["elapsed"]] - 15)
      budget <- floor(budget)
      if (is.na(budget) || budget < 1) stop("no time is left to build the checklist report")
      status <- suppressWarnings(system2(pandoc, shQuote(c(
        "+RTS", "-M512m", "-RTS",
        "--sandbox",
        "--from",
        paste0("markdown+autolink_bare_uris+tex_math_single_backslash+fenced_divs+header_attributes",
               "+bracketed_spans-yaml_metadata_block-latex_macros-footnotes-inline_notes"),
        "--to", "html4",
        "--no-highlight",
        "--email-obfuscation=none",
        "--output", output,
        input
      )), stdout = messages, stderr = messages, timeout = budget))
      if (identical(as.integer(status), 124L)) {
        stop(sprintf("pandoc took longer than %d seconds", as.integer(budget)))
      }
      if (!identical(as.integer(status), 0L) || !file.exists(output)) {
        said <- if (file.exists(messages)) readLines(messages, warn = FALSE) else character(0)
        stop(sprintf("pandoc failed (status %s): %s", status,
                     paste(utils::tail(said, 5), collapse = " ")))
      }
      size <- as.numeric(file.info(output)$size)
      if (is.na(size) || size <= 0) stop("the checklist report is empty")
      size <- size + nchar(masthead, type = "bytes") + nchar(css, type = "bytes")
      if (!is.na(max_bytes) && max_bytes > 0 && size > max_bytes) {
        stop(sprintf("rendered checklist report (%.0f bytes) exceeds cap (%.0f bytes)",
                     size, max_bytes))
      }
      html <- rawToChar(readBin(output, what = "raw", n = file.info(output)$size))
      Encoding(html) <- "UTF-8"
      result$report_html <<- paste(masthead, html, sep = "\n")
      result$report_css <<- css
      result$report_title <<- page_title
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
      outputs <- with_module_progress(
        modules,
        metacheck::report_module_run(paper, modules, args = margs)
      )
      result$outputs <- unclass(outputs)[names(outputs)]
      result$tables <- tables
    } else {
      want_checklist <- identical(request$report_style, "checklist")
      checklist_max_bytes <- suppressWarnings(
        as.numeric(request$checklist_max_bytes %||% (8 * 1024 * 1024))
      )
      checklist_seconds <- suppressWarnings(as.numeric(request$checklist_seconds %||% 30)[[1]])
      if (is.na(checklist_seconds) || checklist_seconds <= 0) checklist_seconds <- 30
      time_limit <- suppressWarnings(as.numeric(request$time_limit %||% NA)[[1]])
      checklist_nonce <- as.character(request$checklist_nonce %||% "")[[1]]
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
        with_module_progress(
          modules,
          metacheck::report_module_run(paper, modules, args = margs)
        )
      } else {
        total <- length(modules)
        out <- vector("list", total)
        for (i in seq_along(modules)) {
          module <- modules[[i]]
          emit_progress(list(
            event = "module_start",
            module = module,
            completed = i - 1L,
            total = total
          ))
          err_msg <- NULL
          mo <- tryCatch(
            do.call(metacheck::module_run, c(list(paper = paper, module = module),
                                             margs[[module]] %||% list())),
            error = function(e) {
              err_msg <<- conditionMessage(e)
              failed(module, e)
            }
          )
          out[[i]] <- mo
          if (!is.null(err_msg)) {
            emit_progress(list(
              event = "module_error",
              module = module,
              status = "fail",
              completed = i,
              total = total,
              error = err_msg
            ))
          } else {
            tl <- if (is.list(mo)) scalar_chr(mo$traffic_light, "info") else "info"
            st <- if (is.list(mo)) scalar_chr(mo$summary_text, NULL) else NULL
            emit_progress(list(
              event = "module_complete",
              module = module,
              status = tl,
              completed = i,
              total = total,
              summary_text = st
            ))
          }
        }
        names(out) <- modules
        out
      }
      result$outputs <- unclass(outputs)[names(outputs)]
      result$tables <- tables

      # scroll_table() stays replaced while the checklist page is assembled: a table that
      # report_qmd() itself shows becomes a placeholder too, put back as static HTML
      if (want_checklist) {
        render_checklist(outputs, paper, checklist_max_bytes, checklist_seconds, time_limit,
                         checklist_nonce)
      }
    }
    NULL
  }, error = function(e) conditionMessage(e))
  if (!is.null(outcome)) result$error <- outcome
  write_result()
})
