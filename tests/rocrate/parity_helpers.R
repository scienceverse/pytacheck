# R side of the parity cases of parity/cases/rocrate.yaml; tests/rocrate/parity_helpers.py is
# the Python twin. Both sides return the same names and shapes.

rc_root <- function() {
  if (exists("root", envir = globalenv(), inherits = FALSE)) get("root", envir = globalenv()) else getwd()
}

# The supplementary files of the report scenarios (as in test-publisher-supplements.R)
rc_supp <- function(kind) {
  switch(kind,
    three = data.frame(file_path = c("data.csv", "appendix.docx", "code.R"),
                       file_type = c("data", "text", "code"),
                       file_url = c("https://x.org/data.csv", NA, "https://x.org/code.R"),
                       page_url = c("https://doi.org/10.1/x", "https://doi.org/10.1/x", NA),
                       copy_of = c(NA, NA, "https://osf.io/abcde")),
    one = data.frame(file_path = "s.zip/data.csv", file_type = NA_character_,
                     file_url = NA_character_, page_url = NA_character_, copy_of = NA_character_),
    copies = data.frame(file_path = c("a.csv", "b.csv"), file_type = c("data", "data"),
                        file_url = c(NA, NA), page_url = c("https://doi.org/10.1/x", NA),
                        copy_of = c("https://osf.io/abcde", "https://osf.io/fghij")),
    stop("unknown kind"))
}

# .supplement_report() with its table as data: metacheck writes the table as an R chunk that
# builds it (pytacheck as data that becomes HTML), so the chunk's table is taken out of it.
rc_supp_report <- function(kind) {
  r <- metacheck:::.supplement_report(rc_supp(kind))
  if (is.null(r$report)) return(r)
  rep <- r$report
  chunk <- grepl("^\n```\\{(?:r|=html)\\}", rep, perl = TRUE)
  tbls <- pc_report_tables(rep[chunk])
  table <- if (length(tbls)) tbls[[length(tbls)]] else NULL
  list(summary = r$summary, report = rep[!chunk], table = table)
}

# ---- repo_file_metadata() --------------------------------------------------------------------

# The folder of a fixture: "demo" (demofile("repo")), "fair/<name>" (tests/fair/fixtures),
# "rocrate/<name>" (tests/rocrate/fixtures), "empty" (a folder holding an empty folder) or
# "addresses" (a cache folder of two repositories, see rc_addresses_listing()).
rc_fixture_dir <- function(fixture) {
  if (identical(fixture, "demo")) return(demofile("repo"))
  parts <- strsplit(fixture, "/", fixed = TRUE)[[1]]
  file.path(rc_root(), "tests", parts[1], "fixtures", paste(parts[-1], collapse = "/"))
}

rc_osf <- "https://osf.io/abcde/?view_only=0123456789abcdef"
rc_zen <- "https://zenodo.org/records/123"
rc_arc <- "https://zenodo.org/api/records/123/files/all.zip/content"

# The listing of test-repo-file-metadata.R's last test: two files of an OSF project (one in a
# storage of its own), an archive of a Zenodo record and a file unpacked from it.
rc_addresses_listing <- function() {
  data.frame(
    repo_url = c(rc_osf, rc_osf, rc_zen, rc_zen),
    file_name = c("survey.csv", "run.R", "all.zip", "inner.csv"),
    file_path = c("data/survey.csv", "code/run.R", "all.zip", "all.zip/sub/inner.csv"),
    file_url = c("https://osf.io/download/f1/?view_only=0123456789abcdef",
                 "https://raw.githubusercontent.com/u/r/main/code/run.R", rc_arc, NA),
    provider = c("osfstorage", "github", NA, NA),
    archive_url = c(NA, NA, NA, rc_arc),
    archive_member = c(NA, NA, NA, "sub/inner.csv"))
}

rc_put <- function(repo, rel, text) {
  p <- file.path(repo, rel)
  dir.create(dirname(p), recursive = TRUE, showWarnings = FALSE)
  con <- file(p, "wb")
  writeBin(charToRaw(text), con)
  close(con)
}

# Copy a fixture into base as <base>/<name> and return that path.
rc_copy <- function(fixture, base) {
  if (identical(fixture, "empty")) {
    work <- file.path(base, "empty")
    dir.create(file.path(work, "nothing"), recursive = TRUE)
    return(work)
  }
  if (identical(fixture, "addresses")) {
    work <- file.path(base, "addresses")
    osf_dir <- dirname(metacheck:::.repo_cache_rel(rc_osf, "x"))
    zen_dir <- dirname(metacheck:::.repo_cache_rel(rc_zen, "x"))
    unpacked <- file.path(zen_dir, ".archive_members",
                          paste0(basename(metacheck:::.archive_member_paths(rc_arc, rc_zen)$arc_path), ".contents"))
    rc_put(work, file.path(osf_dir, "data/survey.csv"), "a,b\n1,2\n")
    rc_put(work, file.path(osf_dir, "_storage_github/code/run.R"), "x <- 1\n")
    rc_put(work, file.path(osf_dir, "notes.txt"), "not in the list\n")
    rc_put(work, file.path(unpacked, "sub/inner.csv"), "a,b\n1,2\n")
    return(work)
  }
  src <- rc_fixture_dir(fixture)
  ok <- file.copy(src, base, recursive = TRUE)
  work <- file.path(base, basename(src))
  if (!isTRUE(ok) || !dir.exists(work)) stop("could not copy the fixture ", fixture)
  work
}

rc_json <- function(path) {
  if (!file.exists(path)) return(NULL)
  jsonlite::fromJSON(paste(readLines(path, warn = FALSE, encoding = "UTF-8"), collapse = "\n"),
                     simplifyVector = FALSE)
}

# every string with the temporary folder, today's date and the version of the package masked
rc_clean <- function(x, base) {
  if (is.character(x)) {
    for (r in unique(c(normalizePath(base, winslash = "/", mustWork = FALSE), base)))
      x <- gsub(r, "<tmp>", x, fixed = TRUE)
    x <- sub("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$", "<datetime>", x)
    x <- gsub(format(Sys.Date(), "%Y-%m-%d"), "<date>", x, fixed = TRUE)
    x <- sub("described by metacheck [^ ]+[.]$", "described by metacheck <version>.", x)
    return(x)
  }
  if (is.list(x)) {
    out <- lapply(x, rc_clean, base = base)
    names(out) <- names(x)
    return(out)
  }
  x
}

# The papers of test-repo-file-metadata.R: "authors" (a title, a DOI and two authors), "refs"
# (the demo paper with a reference list: one reference matched in Crossref, one only as read,
# one given twice and one that is the paper itself) and "refs_nodoi" (the same without a DOI).
rc_paper <- function(kind) {
  if (identical(kind, "authors")) {
    p <- test_paper("x")
    p$info$title <- "A test paper"
    p$info$doi <- "10.1234/abc"
    p$author <- data.frame(given = c("Ann", "Bob"), family = c("Lee", "Kim"),
                           email = c("ann@x.org", NA), corresponding = c(TRUE, FALSE),
                           orcid = c("0000-0001-2345-6789", NA))
    return(p)
  }
  p <- demopaper("stroop_effect")
  p$info$title <- "A paper with references"
  p$info$doi <- if (identical(kind, "refs_nodoi")) NA_character_ else "10.1234/own"
  ids <- max(p$text$text_id) + 1:4
  added <- p$text[rep(1, 4), , drop = FALSE]
  added$text_id <- ids
  added$text <- c("Bates, D. (2015). Fitting linear mixed-effects models. JSS.",
                  "Smith, A. (2020). A report.", "Bates again.", "Own, A. (2024). Ourselves.")
  p$text <- rbind(p$text, added)
  p$bib_match <- NULL
  p$bib <- data.frame(bib_id = 1:4, text_id = ids, bib_type = c("article", "techreport", "article", "article"),
                      doi = c("10.18637/JSS.V067.I01", NA, "https://doi.org/10.18637/jss.v067.i01", "10.1234/own"),
                      title = c("Fitting mixed models", "A report", "Fitting mixed models", "Ourselves"),
                      authors = c("Bates, D; Maechler, M", "Smith, A", "Bates, D", "Own, A"),
                      year = c(2015L, 2020L, 2015L, 2024L), container = c("J Stat Softw", NA, "J Stat Softw", "Journal"),
                      volume = c("67", NA, "67", NA), issue = c("1", NA, "1", NA),
                      first_page = c("1", NA, "1", NA), last_page = c("48", NA, "48", NA), url = NA)
  m <- data.frame(bib_id = 1L, service = "crossref", bib_type = "article", doi = "10.18637/jss.v067.i01",
                  title = "Fitting Linear Mixed-Effects Models Using lme4", year = 2015L,
                  container = "Journal of Statistical Software", volume = "67", issue = "1",
                  first_page = "1", last_page = "48", url = NA)
  m$authors <- list(data.frame(given = c("Douglas", "Martin"), family = c("Bates", "M\u00e4chler")))
  p$bib_match <- m
  p
}

# repo_file_metadata() on a copy of a fixture, the language model off: the RO-Crate and the
# Psych-DS description it wrote, with the temporary folder, the date and the version masked.
rc_meta <- function(fixture, url = NULL, paper = NULL, psychds = FALSE, listing = NULL, sub = NULL) {
  old <- options(metacheck.llm.use = FALSE)
  base <- tempfile("rc-")
  dir.create(base)
  on.exit({
    options(old)
    unlink(base, recursive = TRUE)
  }, add = TRUE)
  work <- rc_copy(fixture, base)
  if (identical(sub, "osf")) sub <- dirname(metacheck:::.repo_cache_rel(rc_osf, "x"))
  if (!is.null(sub)) work <- file.path(work, sub)
  if (is.character(paper)) paper <- rc_paper(paper)
  if (identical(listing, "addresses")) listing <- rc_addresses_listing()
  if (identical(listing, "addresses_first")) listing <- rc_addresses_listing()[1, ]
  out <- file.path(base, "out")
  suppressMessages(suppressWarnings(
    repo_file_metadata(work, out, url = url, paper = paper, psychds = psychds, quiet = TRUE,
                       listing = listing)))
  list(rocrate = rc_clean(rc_json(file.path(out, "ro-crate-metadata.json")), base),
       description = rc_clean(rc_json(file.path(out, "dataset_description.json")), base))
}

# Whether repo_file_metadata() fails for a wrong argument: list(error = TRUE / FALSE)
rc_meta_error <- function(kind) {
  base <- tempfile("rc-")
  dir.create(base)
  on.exit(unlink(base, recursive = TRUE), add = TRUE)
  failed <- tryCatch({
    suppressMessages(switch(kind,
      not_a_folder = repo_file_metadata(file.path(base, "none"), file.path(base, "out"), quiet = TRUE),
      bad_paper = repo_file_metadata(demofile("repo"), file.path(base, "out"), paper = "not a paper", quiet = TRUE),
      stop("unknown kind")))
    FALSE
  }, error = function(e) TRUE)
  list(error = failed)
}

# ---- the metadata cache ----------------------------------------------------------------------

# test-metadata-cache.R: the results of the three modules for the demo repository, as if read
# from a web address; one file of it in the cache of downloads; .metadata_after_module() after
# each module in `steps`. Returns the RO-Crate after each step.
rc_cache <- function(steps = c("repo_check", "data_check", "codebook_check"), cache = TRUE, option = NULL) {
  base <- tempfile("rc-")
  dir.create(base)
  old <- options(metacheck.cache.dir = base, metacheck.metadata = option, metacheck.llm.use = FALSE)
  on.exit({
    options(old)
    unlink(base, recursive = TRUE)
  }, add = TRUE)
  rm(list = ls(metacheck:::.metadata_session), envir = metacheck:::.metadata_session)
  url <- "https://example.org/some/repository"
  repo <- demofile("repo")
  args <- list(repo_check = list(local_path = repo, local_only = TRUE),
               data_check = list(local_only = TRUE), codebook_check = list(local_only = TRUE))
  ops <- suppressMessages(report_module_run(test_paper(), names(args), args = args))
  for (m in c("repo_check", "data_check")) {
    ops[[m]]$table$repo_url <- rep(url, nrow(ops[[m]]$table))
    if (is.data.frame(ops[[m]]$structure)) ops[[m]]$structure$repo_url <- rep(url, nrow(ops[[m]]$structure))
  }
  cached <- metacheck:::.repo_cache_path(url, "data/raw/stroop_raw.csv", cache = TRUE)
  dir.create(dirname(cached), recursive = TRUE)
  file.copy(file.path(repo, "data/raw/stroop_raw.csv"), cached)
  dir <- metacheck:::.metadata_repo_dir(url)
  out <- list()
  for (s in steps) {
    metacheck:::.metadata_after_module(s, ops[[s]], if (s == "codebook_check") list() else list(cache = cache))
    out[[s]] <- rc_clean(rc_json(file.path(dir, "ro-crate-metadata.json")), base)
  }
  list(dir = rc_clean(dir, base), crates = out)
}

# ---- the compact archive -----------------------------------------------------------------------

# repo_archive_pack() of a fixture folder, then repo_archive_unpack(): the list of contents as
# returned and as written, the files of the archive with their sizes, the result of the restore
# and the restored files with their hashes. `cache`: repo_cache_archive() of a cache holding the
# fixture twice, run twice (the second run finds both finished).
# (xz unless asked otherwise: the default, zstd, needs a package neither side may have)
rc_archive <- function(fixture = "rocrate/archive_repo", ..., compression = "xz", metadata = FALSE,
                       cache = FALSE) {
  base <- tempfile("rc-")
  dir.create(base)
  on.exit(unlink(base, recursive = TRUE), add = TRUE)
  repo <- rc_fixture_dir(fixture)
  arc <- file.path(base, "archive")
  if (cache) {
    dir.create(file.path(base, "cache"))
    for (r in c("osf.io_abcde", "zenodo.org_1")) {
      dir.create(file.path(base, "cache", r))
      file.copy(list.files(repo, full.names = TRUE, all.files = TRUE, no.. = TRUE),
                file.path(base, "cache", r), recursive = TRUE)
    }
    first <- suppressMessages(repo_cache_archive(arc, cache_dir = file.path(base, "cache"), quiet = TRUE, compression = compression, ...))
    again <- suppressMessages(repo_cache_archive(arc, cache_dir = file.path(base, "cache"), quiet = TRUE, compression = compression, ...))
    return(list(first = first, again = again,
                files = sort(list.files(arc, recursive = TRUE, all.files = TRUE))))
  }
  x <- suppressMessages(repo_archive_pack(repo, arc, quiet = TRUE, metadata = metadata, compression = compression, ...))
  dest <- file.path(base, "restored")
  res <- suppressMessages(repo_archive_unpack(arc, dest, quiet = TRUE))
  files <- sort(list.files(arc, all.files = TRUE, no.. = TRUE))
  restored <- sort(list.files(dest, recursive = TRUE, all.files = TRUE))
  out <- list(contents = x, tsv = readLines(file.path(arc, "contents.tsv"), encoding = "UTF-8"),
              files = files, # (the size of each file but the compressed blocks, where xz builds differ by a few
              # bytes, and the description, which names the version of metacheck)
              sizes = unname(file.size(file.path(arc, files[!grepl("^block_|^ro-crate", files)]))),
              unpack = res, restored = restored,
              restored_sha256 = unname(metacheck:::.sha256_file(file.path(dest, restored))))
  if (metadata) out$rocrate <- rc_clean(rc_json(file.path(arc, "ro-crate-metadata.json")), base)
  out
}

# R/repo-files.R: .repo_standard_files() on a Figshare *_info() table. "all_error": both records
# failed (an error, no files); "one_read": one failed, one read with two files.
rc_std_files <- function(kind) {
  info <- data.frame(figshare_url = c("https://figshare.com/articles/dataset/a/1",
                                      "https://figshare.com/articles/dataset/b/2"),
                     error = c("HTTP 404", "HTTP 404"))
  info$files <- list(NULL, NULL)
  if (kind == "one_read") {
    info$error[2] <- NA_character_
    info$files[[2]] <- list(
      list(name = "data.csv", size = 120, download_url = "https://ndownloader.figshare.com/files/11"),
      list(name = "analysis.R", size = 30, download_url = "https://ndownloader.figshare.com/files/12"))
  }
  metacheck:::.repo_standard_files(info, "figshare_url", "figshare")
}
