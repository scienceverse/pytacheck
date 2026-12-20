# Convert metacheck's bundled databases (inst/databases/*.Rds) into the
# dependency-free files pytacheck ships (src/metacheck/resources/databases/).
#
# Usage (from the repository root, with the R reference installation):
#
#   Rscript scripts/convert_databases.R [<metacheck dir>] [<output dir>]
#
# Defaults: upstream/metacheck and src/metacheck/resources/databases.
#
# Each <name>.Rds data frame becomes <name>.json.gz: gzip-compressed UTF-8
# JSON of the form
#
#   {"format": 1, "name": "...", "date": "YYYY-MM-DD" | null, "nrow": n,
#    "columns": {"col": "string" | "integer" | "number" | "boolean", ...},
#    "data": {"col": [value | null, ...], ...},
#    "version": "...", "doi": "..."}        (optional: FLoRA's release)
#
# i.e. column-major values with explicit column types (the bibr schema type
# names) and the "date" attribute metacheck uses to decide whether a user's
# refreshed copy (rw_update(), FLoRA_update()) is newer. Missing values are
# JSON null. The output is deterministic (gzip header without a timestamp),
# so re-running the script on unchanged inputs gives byte-identical files.
#
# pytacheck.db.databases reads these files; rw_update() and FLoRA_update()
# write refreshed copies in the same format.

args <- commandArgs(trailingOnly = TRUE)
src <- if (length(args) >= 1) args[[1]] else "upstream/metacheck"
out <- if (length(args) >= 2) args[[2]] else "src/metacheck/resources/databases"

db_dir <- file.path(src, "inst", "databases")
if (!dir.exists(db_dir)) stop("No databases directory at ", db_dir)
dir.create(out, showWarnings = FALSE, recursive = TRUE)

col_type <- function(x) {
  if (is.factor(x)) return("string")
  switch(typeof(x),
    character = "string",
    integer = "integer",
    double = "number",
    logical = "boolean",
    stop("unsupported column type: ", typeof(x))
  )
}

col_values <- function(x) {
  if (is.factor(x)) x <- as.character(x)
  if (is.character(x)) x <- enc2utf8(x)
  # I() stops auto_unbox from turning a one-row column into a scalar
  I(x)
}

write_gz_json <- function(obj, dest) {
  json <- jsonlite::toJSON(
    obj,
    auto_unbox = TRUE, null = "null", na = "null",
    digits = NA, pretty = FALSE
  )
  con <- gzfile(dest, open = "wb", compression = 9)
  writeLines(enc2utf8(as.character(json)), con, useBytes = TRUE, sep = "")
  close(con)
  b <- readBin(dest, "raw", file.size(dest))
  b[5:8] <- as.raw(0)
  writeBin(b, dest)
}

convert_journal_names <- function(x, dest) {
  obj <- list(
    format = 1L,
    name = "journal_names",
    date = if (is.null(x$date)) NULL else format(as.Date(x$date), "%Y-%m-%d"),
    source = if (is.null(x$source)) NULL else enc2utf8(as.character(x$source)),
    titles = I(enc2utf8(as.character(x$titles))),
    acronyms = I(enc2utf8(as.character(x$acronyms)))
  )
  write_gz_json(obj, dest)
  cat(sprintf("journal_names: %d titles, %d acronyms -> %s (%s bytes)\n",
              length(x$titles), length(x$acronyms), dest, format(file.size(dest))))
}

convert_journal_successions <- function(x, dest) {
  links <- x$links
  pairs <- if (is.matrix(links) && nrow(links) > 0) {
    lapply(seq_len(nrow(links)), function(i) I(as.integer(links[i, ])))
  } else {
    list()
  }
  obj <- list(
    format = 1L,
    name = "journal_successions",
    date = if (is.null(x$date)) NULL else format(as.Date(x$date), "%Y-%m-%d"),
    source = if (is.null(x$source)) NULL else enc2utf8(as.character(x$source)),
    names = I(enc2utf8(as.character(x$names))),
    size = I(as.integer(x$size)),
    links = pairs
  )
  write_gz_json(obj, dest)
  cat(sprintf("journal_successions: %d names, %d groups, %d links -> %s (%s bytes)\n",
              length(x$names), length(x$size), length(pairs), dest, format(file.size(dest))))
}

convert_spelling_variants <- function(x, dest) {
  nms <- enc2utf8(as.character(names(x)))
  vals <- enc2utf8(as.character(unname(x)))
  variants <- stats::setNames(as.list(vals), nms)
  obj <- list(
    format = 1L,
    name = "spelling_variants",
    source = if (is.null(attr(x, "source"))) NULL else enc2utf8(as.character(attr(x, "source"))),
    variants = variants
  )
  write_gz_json(obj, dest)
  cat(sprintf("spelling_variants: %d variants -> %s (%s bytes)\n",
              length(x), dest, format(file.size(dest))))
}

convert <- function(path) {
  name <- sub("\\.Rds$", "", basename(path))
  df <- readRDS(path)
  dest <- file.path(out, paste0(name, ".json.gz"))
  if (name == "journal_names") return(convert_journal_names(df, dest))
  if (name == "journal_successions") return(convert_journal_successions(df, dest))
  if (name == "spelling_variants") return(convert_spelling_variants(df, dest))
  # key_patterns.Rds is a list, converted by scripts/convert_key_patterns.R
  if (!is.data.frame(df)) {
    message("skipping ", path, ": not a data frame")
    return(invisible(NULL))
  }
  date <- attr(df, "date")
  df_attrs <- df
  df <- as.data.frame(df, stringsAsFactors = FALSE)

  obj <- list(
    format = 1L,
    name = name,
    date = if (is.null(date)) NULL else format(as.Date(date), "%Y-%m-%d"),
    nrow = nrow(df),
    columns = lapply(df, col_type),
    data = lapply(df, col_values)
  )
  # FLoRA / Retraction Watch metadata attributes
  for (key in c("version", "doi", "source", "source_sha256")) {
    if (!is.null(attr(df_attrs, key))) obj[[key]] <- as.character(attr(df_attrs, key))
  }

  write_gz_json(obj, dest)
  cat(sprintf("%s: %d rows x %d columns -> %s (%s bytes)\n",
              name, nrow(df), ncol(df), dest, format(file.size(dest))))
}

files <- sort(list.files(db_dir, "\\.Rds$", full.names = TRUE))
for (f in files) convert(f)
