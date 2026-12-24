# R side of the cases with snapshots in parity/cases/sync_06124_registries.yaml
# (made-up tables in tests/prereg/snapshots; Python side: parity_support.py).
#
#   source(file.path(root, "tests/prereg/replay.R"))
#   prereg_local(ctgov_info("NCT99999901"))

# `expr` with the snapshots a user has on their computer. No registry is
# asked: `asked` gives the numbers that would be.
prereg_local <- function(expr, asked = TRUE) {
  metacheck:::.prereg_session_clear()
  on.exit(metacheck:::.prereg_session_clear())
  withr::local_options(metacheck.snapshot.dir = file.path(root, "tests", "prereg", "snapshots", "local"),
                       metacheck.prereg.wait = 0)
  .prereg_not_asked(expr, asked)
}

# `expr` with the online snapshots. Reading a file of them needs the arrow
# package, which the reference R does not have, so the tables are R data files
# there; `files` gives the ones that were read.
prereg_online <- function(expr) {
  metacheck:::.prereg_session_clear()
  on.exit(metacheck:::.prereg_session_clear())
  withr::local_options(metacheck.snapshot.dir = NULL, metacheck.prereg.wait = 0)
  dir <- file.path(root, "tests", "prereg", "snapshots", "online")
  files <- character(0)
  got <- testthat::with_mocked_bindings(
    .prereg_not_asked(expr, TRUE),
    .prereg_snapshot_manifest = function() jsonlite::read_json(file.path(dir, "registries", "manifest.json")),
    .prereg_snapshot_part = function(rel, key = identity, file_columns = NULL) {
      files <<- c(files, rel)
      tab <- readRDS(file.path(dir, sub("[.]parquet$", ".rds", rel)))
      tab$key <- key(tab$id)
      tab
    },
    .package = "metacheck")
  c(got, list(files = files))
}

.prereg_not_asked <- function(expr, asked) {
  ids <- character(0)
  info <- testthat::with_mocked_bindings(
    expr,
    .prospero_fetch = function(id) { ids <<- c(ids, id); "not found on PROSPERO" },
    .ctgov_fetch = function(ids_b) { ids <<- c(ids, ids_b); list() },
    .package = "metacheck")
  if (asked) list(info = info, asked = ids) else info
}

# test papers from a named vector: id = text
prereg_papers <- function(texts) {
  papers <- lapply(names(texts), \(id) { p <- test_paper(texts[[id]]); p$paper_id <- id; p })
  if (length(papers) == 1) papers[[1]] else do.call(paperlist, papers)
}
