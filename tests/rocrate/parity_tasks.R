# R side of the parity cases of parity/cases/sync_06124_fair.yaml; tests/rocrate/parity_tasks.py is
# the Python twin. Both sides return the same names and shapes.
source("tests/rocrate/parity_helpers.R")

rt_paper <- function(sentences) if (!is.null(sentences)) test_paper(unlist(sentences))

# The tasks in the files of a fixture as they are written into the crate (the lines of the file),
# the tasks of each file, and the tasks the paper names. `only`: the files the crate has.
rt_entities <- function(fixture, paper = NULL, only = NULL) {
  dir <- rc_fixture_dir(fixture)
  files <- list.files(dir, recursive = TRUE, all.files = TRUE)
  paper <- rt_paper(paper)
  tasks <- metacheck:::.task_standard_names(metacheck:::.repo_metadata_tasks(dir, files), paper)
  rt_written(tasks, only %||% files, paper)
}

rt_written <- function(tasks, files, paper = NULL) {
  got <- metacheck:::.rocrate_tasks(tasks, metacheck:::.repo_metadata_id(unlist(files)))
  named <- metacheck:::.rocrate_paper_tasks(if (!is.null(paper)) metacheck:::.task_paper_tasks(paper))
  path <- tempfile(fileext = ".json")
  on.exit(unlink(path))
  metacheck:::.FAIR_repo_write_json(list(tasks = got$entities, named = named), path)
  list(lines = readLines(path, encoding = "UTF-8"), files = names(got$by_file),
       tasks = unname(vapply(got$by_file, paste, "", collapse = " ")))
}

# Made-up records of tasks (and names in a paper), as JSON.
rt_record <- function(json, files) rt_written(jsonlite::fromJSON(json, simplifyVector = FALSE), files)

rt_paper_tasks <- function(sentences, ...) {
  metacheck:::.rocrate_paper_tasks(metacheck:::.task_paper_tasks(rt_paper(sentences)), ...)
}

# What the crate of a fixture says about its tasks. `how`: "checks", written with the checks;
# "added", the tasks added to a description from its parts; "again", a description with tasks
# written again from its parts, without the files; "without", no tasks. `later` is the paper given
# to the second call.
rt_crate <- function(fixture, how = "checks", paper = NULL, later = NULL) {
  old <- options(metacheck.llm.use = FALSE)
  base <- tempfile("rc-")
  dir.create(base)
  on.exit({
    options(old)
    unlink(base, recursive = TRUE)
  }, add = TRUE)
  work <- rc_copy(fixture, base)
  out <- file.path(base, "out")
  parts <- file.path(base, "parts")
  run <- function(...) suppressMessages(suppressWarnings(repo_file_metadata(..., output_dir = out, quiet = TRUE)))
  run(work, paper = rt_paper(paper), parts = parts, tasks = how %in% c("checks", "again"))
  if (how == "added") run(work, paper = rt_paper(later), parts = parts, checks = FALSE, tasks = TRUE)
  if (how == "again") run(paper = rt_paper(later), parts = parts, checks = FALSE)
  graph <- rc_json(file.path(out, "ro-crate-metadata.json"))[["@graph"]]
  type <- vapply(graph, function(e) paste(unlist(e[["@type"]]), collapse = " "), "")
  files <- Filter(function(e) length(e[["metacheck:tasks"]]) > 0, graph)
  root <- graph[[which(type == "Dataset")[1]]]
  list(tasks = graph[type == "metacheck:Task"], named = root[["metacheck:tasksNamedInPaper"]],
       files = vapply(files, function(e) e[["@id"]], ""),
       file_fields = if (length(files)) names(files[[1]]),
       root_fields = names(root), order = rle(type)$values)
}

# The licence of a crate with files of the given repositories. `licence` as given.
rt_licence <- function(licence, path = character(0), repo = rep(NA_character_, length(path))) {
  files <- data.frame(path = unlist(path) %||% character(0), repo = unlist(repo) %||% character(0))
  metacheck:::.repo_metadata_licence(files, metacheck:::.repo_metadata_id(files$path), unlist(licence))
}

# repo_files_to_store() on a folder of tests/rocrate/downloads.json: a path ending in "/" is an
# empty folder, the other values are the text of the file.
rt_store <- function(name) {
  base <- tempfile("rc-")
  dir.create(base)
  on.exit(unlink(base, recursive = TRUE), add = TRUE)
  tree <- jsonlite::fromJSON("tests/rocrate/downloads.json", simplifyVector = FALSE)[[name]]
  for (path in names(tree)) if (endsWith(path, "/")) {
    dir.create(file.path(base, path), recursive = TRUE, showWarnings = FALSE)
  } else rc_put(base, path, tree[[path]])
  repo_files_to_store(base)
}
