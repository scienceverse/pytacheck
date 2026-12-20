# R parity helpers for tortured_phrases and db-pps (parity/cases/mod_tortured_phrases.yaml).

tp_fixture_csv <- function() {
  file.path(root, "tests", "mod_tortured_phrases", "fixtures", "pps_sample.csv")
}

tp_seed_pps <- function(source_kind = "pps", date_str = "2026-04-01") {
  d <- tempfile("pps_r_")
  dir.create(d, recursive = TRUE, showWarnings = FALSE)
  Sys.setenv(R_USER_DATA_DIR = d)
  data_dir <- tools::R_user_dir("metacheck", "data")
  dir.create(data_dir, recursive = TRUE, showWarnings = FALSE)
  df <- metacheck:::.pps_read_csv(tp_fixture_csv())
  attr(df, "date") <- as.Date(date_str)
  urls <- c(
    pps = metacheck:::.pps_tortured_url,
    snapshot = "https://raw.githubusercontent.com/scienceverse/snapshots/data/databases/pps/tortured.csv",
    backup = "https://raw.githubusercontent.com/scienceverse/problematic-paper-screener-backup/main/data/tortured.csv"
  )
  attr(df, "source") <- urls[[source_kind]]
  saveRDS(df, file.path(data_dir, "pps_tortured.Rds"), compress = "xz")
  rm(list = ls(metacheck:::.pps_cache, all.names = TRUE), envir = metacheck:::.pps_cache)
  invisible(df)
}

tp_paper <- function(texts, id = "p1", source_kind = "pps") {
  tp_seed_pps(source_kind = source_kind)
  p <- test_paper(texts)
  if (nrow(p$info) > 0) p$info$paper_id <- id
  if (nrow(p$text) > 0) p$text$paper_id <- id
  p
}

tp_paperlist <- function(papers_spec, source_kind = "pps") {
  tp_seed_pps(source_kind = source_kind)
  ps <- lapply(names(papers_spec), function(id) {
    p <- test_paper(papers_spec[[id]])
    p$info$paper_id <- id
    p$text$paper_id <- id
    p
  })
  do.call(paperlist, ps)
}

tp_report_tables <- function(texts, id = "p1", source_kind = "pps") {
  p <- tp_paper(texts, id = id, source_kind = source_kind)
  mo <- module_run(p, "tortured_phrases")
  pc_report_tables(mo$report)
}
