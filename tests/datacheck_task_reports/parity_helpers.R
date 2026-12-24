# Helpers of the parity cases in parity/cases/sync_06124_task_reports.yaml
# (Python: parity_helpers.py).
tr_dir <- "tests/datacheck_task_reports"

# The task records of one set of tasks.json.
tr_tasks <- function(set) {
  lapply(jsonlite::fromJSON(file.path(tr_dir, "tasks.json"), simplifyVector = FALSE)[[set]],
         function(t) lapply(t, function(v) if (is.list(v)) unlist(v) else v))
}
tr_report <- function(set, paper_only = character(0)) {
  metacheck:::.task_check_report(tr_tasks(set), paper_only)
}

# The names of the paper's tasks that files are named after.
tr_paper_tasks <- data.frame(
  name = c("digit span task", "corsi task", "mental body rotation task", "visual search task", "oddity task",
           "risk taking task", "visual probe task"),
  n = c(10L, 15L, 11L, 4L, 1L, 9L, 8L), listed = c(TRUE, FALSE, FALSE, TRUE, FALSE, TRUE, TRUE), i = 1:7)
tr_match <- function(names, files, min_n = 2) {
  unlist(Map(function(n, f) {
    at <- metacheck:::.task_paper_match(if (nzchar(n)) n, f, tr_paper_tasks, min_n)
    if (is.na(at)) "none" else tr_paper_tasks$name[at]
  }, names, files), use.names = FALSE)
}

tr_sorted <- function(x) sort(unique(as.character(x)), method = "radix")
# Scripts of fixtures/code, or another file or the files of a folder.
tr_code <- function(paths) {
  if (length(paths) == 1 && dir.exists(paths)) return(list.files(paths, full.names = TRUE, recursive = TRUE))
  if (length(paths) == 1 && file.exists(paths)) return(paths)
  file.path(tr_dir, "fixtures", "code", paths)
}
tr_words <- function(paths) {
  w <- metacheck:::.task_code_words(tr_code(paths))
  list(words = tr_sorted(w), groupings = tr_sorted(attr(w, "groupings")))
}
tr_named <- function(columns, paths) {
  metacheck:::.task_named_in_code(columns, metacheck:::.task_code_words(tr_code(paths)))
}
tr_bounds <- function(paths, rt_names = character(0)) {
  b <- metacheck:::.task_code_bounds(tr_code(paths), rt_names)
  b$where$file <- basename(b$where$file)
  b
}
tr_code_files <- function(dir = file.path(tr_dir, "fixtures", "code"), ...) {
  basename(metacheck:::.task_code_files(dir, list.files(dir, recursive = TRUE), ...))
}
tr_experiment <- function(paths) {
  vapply(tr_code(paths), metacheck:::.task_code_is_experiment, logical(1), USE.NAMES = FALSE)
}

# The summary columns of the tasks of a deposit.
tr_summaries <- function(deposit) {
  d <- file.path(tr_dir, "fixtures", deposit)
  lapply(metacheck:::.repo_metadata_tasks(d, list.files(d, recursive = TRUE)), function(t) t$summaries)
}

# data_check's structure of the files of a folder: `paths` in the repository are at `at` on disk.
tr_structure <- function(paths, at = paths, repo_url = "https://osf.io/abcde", paper_id = "p1") {
  data.frame(repo_url = repo_url, file_path = paths, paper_id = paper_id, source_file = paths,
             file_location = ifelse(is.na(at), NA_character_, file.path(tr_dir, "fixtures", at)))
}
# The report on the tasks of a repository, and their summary columns.
tr_repository <- function(dir) {
  paths <- list.files(dir, recursive = TRUE)
  found <- metacheck:::.task_check_find(data.frame(repo_url = "https://osf.io/abcde", file_path = paths,
                                                   paper_id = "p1", file_location = file.path(dir, paths)))
  list(report = metacheck:::.task_check_report(found),
       summaries = lapply(metacheck:::.repo_metadata_tasks(dir, paths), function(t) t$summaries))
}
tr_find <- function(..., paper = NULL) {
  found <- metacheck:::.task_check_find(tr_structure(...), paper)
  list(sampled = attr(found, "sampled"), table = metacheck:::.task_check_table(found),
       files = lapply(found, function(t) t$files))
}
