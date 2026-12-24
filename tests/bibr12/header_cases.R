# Papers with one table of several header rows, for the parity cases of
# parity/cases/sync_06124_reading.yaml. The tables are in fixtures/header_tables.json; the
# Python twin is tests/bibr12/header_cases.py.

header_paper <- function(name, id = name) {
  spec <- jsonlite::read_json("tests/bibr12/fixtures/header_tables.json")[[name]]
  or_na <- function(x, na) if (is.null(x)) na else x
  caption <- or_na(spec$caption, "Comparisons")
  p <- metacheck::test_paper(c("Results are in the table.", paste0("Table 2. ", caption)))
  p$paper_id <- id
  p$info$schema_version <- or_na(spec$version, NA_character_)
  if (is.null(spec$contents)) {
    p["table"] <- list(NULL)
    return(p)
  }
  p$table <- data.frame(table_id = 2L, section_id = 1L, text_id = 2L,
                        header_rows = or_na(spec$header_rows, NA_integer_),
                        html = or_na(spec$html, NA_character_), caption = caption)
  p$table$contents <- list(lapply(spec$contents, unlist))
  p
}

# papers of different schema versions under one id
header_papers <- function(names) do.call(metacheck::paperlist, lapply(names, header_paper, id = "same"))
