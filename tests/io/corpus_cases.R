# Every way to load and remove the corpora of a made-up repository, for the parity cases
# papers_load.versions, papers_load.said.* and papers_remove.versions
# (parity/cases/sync_06124_reading.yaml).
#
# The Python twin is tests/io/corpus_cases.py. A downloaded corpus holds two "papers" (or as many
# as corpus_message() asks for): the name of its file. A cached one holds "cached <name>" twice.
# The call that a message shows (papers_load("joc", version = "grobid")) is written without
# spaces around "=", as in Python.

corpus_files <- c("joc", "joc_xml", "joc_xml_publisher", "jdm", "hssc_xml",
                  "glasgow", "glasgow_xml_europepmc")
corpus_names <- c("joc", "jdm", "hssc", "glasgow", "old", "nope", "joc_xml", "joc_xml_publisher",
                  "glasgow_xml_europepmc", "old_xml")
corpus_cached <- c("", "joc", "joc joc_xml", "joc_xml_publisher", "jdm hssc_xml", "old",
                   "old old_xml_publisher", "glasgow glasgow_xml_europepmc")

corpus_fill <- function(dir, cached) {
  unlink(list.files(dir, full.names = TRUE))
  for (name in strsplit(cached, " ")[[1]]) {
    saveRDS(as.list(rep(paste("cached", name), 2)), file.path(dir, paste0(name, ".rds")))
  }
}

corpus_said <- function(expr, dir) {
  old <- metacheck::verbose()
  metacheck::verbose(TRUE)
  on.exit(metacheck::verbose(old))
  said <- character(0)
  value <- withCallingHandlers(tryCatch(expr, error = function(e) NULL), message = function(m) {
    said <<- c(said, sub("\n$", "", conditionMessage(m)))
    invokeRestart("muffleMessage")
  })
  said <- gsub(' = "grobid"', '="grobid"', gsub(dir, "<dir>", said, fixed = TRUE), fixed = TRUE)
  list(value = value, said = paste(said, collapse = "\n"))
}

# The made-up repository; `offline()` says whether it can be reached. The mocks last as long as
# the function that called this one.
corpus_repository <- function(dir, offline = function() FALSE, papers = 2, env = parent.frame()) {
  assets <- data.frame(name = paste0(corpus_files, ".rds"), tag = "x-2026-01-01", size = 1e6,
                       download_url = paste0("https://example.org/", corpus_files, ".rds"),
                       api_url = NA_character_)
  testthat::local_mocked_bindings(
    .papers_cache_dir = function() dir,
    .papers_release_assets = function(repo) {
      if (offline()) stop("Could not reach GitHub API: offline")
      assets
    }, .package = "metacheck", .env = env)
  testthat::local_mocked_bindings(
    req_perform = function(req, path = NULL, ...) {
      saveRDS(as.list(rep(sub("\\.rds$", "", basename(req$url)), papers)), path)
      httr2::response(200, url = req$url)
    }, .package = "httr2", .env = env)
}

# What papers_load("joc") says for a corpus of so many papers in this repository
corpus_message <- function(papers, repo) {
  dir <- tempfile("corpus_")
  dir.create(dir)
  corpus_repository(dir, papers = papers)
  corpus_said(metacheck::papers_load("joc", repo = repo), dir)$said
}

corpus_loads <- function() {
  dir <- tempfile("corpus_")
  dir.create(dir)
  offline <- FALSE
  corpus_repository(dir, offline = function() offline)
  grid <- expand.grid(offline = c(FALSE, TRUE), how = c("download", "cache", "overwrite"),
                      cached = corpus_cached, version = c("xml", "grobid"), name = corpus_names,
                      stringsAsFactors = FALSE)
  out <- lapply(seq_len(nrow(grid)), function(i) {
    offline <<- grid$offline[[i]]
    corpus_fill(dir, grid$cached[[i]])
    got <- corpus_said(
      metacheck::papers_load(grid$name[[i]], cache = grid$how[[i]] != "download",
                             overwrite = grid$how[[i]] == "overwrite", version = grid$version[[i]]),
      dir)
    data.frame(loaded = if (is.null(got$value)) NA_character_ else got$value[[1]],
               kept = paste(sort(tools::file_path_sans_ext(list.files(dir)), method = "radix"), collapse = " "),
               said = got$said)
  })
  cbind(grid[c("name", "version", "cached", "how", "offline")], do.call(rbind, out))
}

corpus_removes <- function() {
  dir <- tempfile("corpus_")
  dir.create(dir)
  testthat::local_mocked_bindings(.papers_cache_dir = function() dir, .package = "metacheck")
  grid <- expand.grid(cached = corpus_cached, name = corpus_names, stringsAsFactors = FALSE)
  out <- lapply(seq_len(nrow(grid)), function(i) {
    corpus_fill(dir, grid$cached[[i]])
    got <- corpus_said(metacheck::papers_remove(grid$name[[i]]), dir)
    data.frame(removed = got$value,
               kept = paste(sort(tools::file_path_sans_ext(list.files(dir)), method = "radix"), collapse = " "),
               said = got$said)
  })
  cbind(grid[c("name", "cached")], do.call(rbind, out))
}
