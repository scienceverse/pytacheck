# Helpers of the parity cases in parity/cases/sync_06124_tasks.yaml (Python: parity_helpers.py).
tk_dir <- "tests/datacheck_tasks/fixtures"
tk_files <- function(deposit) list.files(file.path(tk_dir, deposit), recursive = TRUE, all.files = TRUE)

# The tasks in the files of a deposit, without their summaries in other tables.
tk_tasks <- function(deposit, ..., files = tk_files(deposit)) {
  metacheck:::.repo_metadata_tasks(file.path(tk_dir, deposit), files, summaries = FALSE, ...)
}

# What a data file holds: the roles of its columns, and of each table its rows and participants and
# the sums of the response times and right answers.
tk_file <- function(file, frame = NULL) {
  at <- file.path(tk_dir, file)
  res <- metacheck:::.task_file_tables(at, if (!is.null(frame)) metacheck:::.task_file_frames(at, min_tables = 1L)[[frame]])
  if (is.null(res)) return(NULL)
  list(software = res$software, label_source = res$label_source, phases = as.character(res$phases),
       error = isTRUE(attr(res$roles, "error")), roles = as.list(res$roles),
       tables = lapply(res$tables, function(t) list(
         rows = nrow(t), participants = length(unique(stats::na.omit(t$.participant))),
         rt = sum(t$.rt, na.rm = TRUE), correct = sum(t$.correct, na.rm = TRUE))))
}

# The column names of a file, and whether it can hold trials by them.
tk_columns <- function(file) {
  names <- metacheck:::.task_file_columns(file.path(tk_dir, file))
  list(columns = names, trials = metacheck:::.task_columns_screen(names))
}

tk_each <- function(f, x) unname(vapply(x, function(v) f(v) %||% "none", ""))
tk_shared <- function(...) tk_each(metacheck:::.task_name_from_files, list(...))
tk_matches <- function(re, x) unname(grepl(re, tolower(x), perl = TRUE))

# The standard name of a task from its name and files, with the text of a paper.
tk_standard <- function(name, files, paper = "") {
  metacheck:::.task_standard_name(name, files, paper)
}

# The roles of the columns of a made-up table of 6 participants with 20 trials.
tk_roles <- function(columns) {
  k <- 0:119
  v <- list(who = k %/% 20 + 1, code = letters[k %/% 20 + 1], rt = 400 + (k * 37) %% 300, right = as.integer(k %% 7 != 0),
            wrong = as.integer(k %% 7 == 0), row = k, cond = c("a", "b")[k %% 2 + 1], key = c("f", "j")[k %% 3 %/% 2 + 1],
            turn = k %% 6 + 1, rating = (k * 5) %% 7)
  d <- as.data.frame(stats::setNames(v[unname(columns)], names(columns)), check.names = FALSE)
  as.list(metacheck:::.task_roles(d))
}

# Which made-up tables are versions of others: each is participants, the first number of its response
# times, how many of the 30 per participant it has, and what is written before the participant's code.
tk_versions <- function(tables, stems = NULL) {
  one <- function(t) {
    who <- rep(seq_len(t[[1]]), each = 30); k <- rep(seq_len(30), t[[1]])
    d <- data.frame(.participant = paste0(t[[4]], who), .rt = 300 + (t[[2]] + who * 7919 + k * 104729) %% 60013 / 100, .correct = k %% 4 != 0)
    d[k <= t[[3]], ]
  }
  got <- metacheck:::.task_versions(lapply(tables, one), stems = stems)
  list(of = got$of, also = lapply(got$also, as.integer))
}
