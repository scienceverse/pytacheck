# Helpers for the parity cases in parity/cases/sync_06124_refs.yaml: papers whose
# references are not linked to the text, and what the reports show of them.
# The Python twin is tests/mod_ref_db/without_text.py.
#
#   source(file.path(root, "tests/mod_ref_db/without_text.R"))
#   shown(unlinked(demopaper()))

source(file.path(root, "tests/mod_ref_db/helpers.R"))

fixture <- function(...) {
  read(file.path(root, "upstream/metacheck/tests/testthat/fixtures", c(...)))
}

# A paper without the link between these references and its text (default: all of
# them), as a bibr export gives a reference it could not match to the text.
unlinked <- function(p, bib_id = p$bib$bib_id) {
  p$bib$text_id[p$bib$bib_id %in% bib_id] <- NA
  p
}

# Each reference as the report of a reference check shows it.
shown <- function(p) {
  refs <- ref_table(p)
  data.frame(paper_id = refs$paper_id, bib_id = refs$bib_id,
             shown = metacheck:::.ref_shown(refs$text, refs, p))
}

# A paper whose references have no text, with these columns in its bib table.
listed <- function(..., id = "listed", text = "Body.") {
  p <- test_paper(text)
  p$paper_id <- id
  p$bib <- data.frame(...)
  p$bib$bib_id <- seq_len(nrow(p$bib))
  p$bib$text_id <- NA_integer_
  p
}

# References with different parts of their details, down to none.
partly_known <- function(id = "partly") {
  listed(
    doi = c("10.1/a", "https://doi.org/10.1/b", NA, NA, "10.1/e", NA),
    authors = c("Smith, J.", "Smith, J.", "The Archive", NA, "", NA),
    year = c(2016L, NA, 2015L, 2014L, NA, NA),
    title = c("A title?", "Another title.", NA, NA, NA, NA),
    container = c("Journal", NA, NA, "Book", NA, NA),
    id = id
  )
}

# Details as PDF files give them: line breaks, end marks, quotes, tags, other
# scripts, and DOIs with an address, a label or a full stop.
odd_details <- function() {
  listed(
    doi = c("doi: 10.1000/ABC.", "https://dx.doi.org/10.1000/x y", "n/a", " ", "10.1000/(a)b)"),
    authors = c("  Müller, K. ", "O\u2019Brien, T.; Lee, S et al", "李, 明", "Anonymous,", "WHO"),
    year = c("2019a", "in press", "n.d.", "", "1998"),
    title = c("What\n  works?", "Is it \u201creal\u201d?\u201d", "Wait!", "<i>E. coli</i> at p < .05", "Part 1:"),
    container = c("J. Test.", "Proc.  of\tTests", NA, "NA", "Bulletin (WHO)")
  )
}

# The demo paper with one more reference, which has no text and no DOI: the
# replication that FLoRA has of the paper's second reference, by these details.
cites_replication <- function(title, authors, container = "Evolutionary Psychology", text = NA) {
  p <- demopaper()
  cited <- p$bib[1, ]
  cited$bib_id <- 6L
  cited$text_id <- NA
  cited$doi <- NA
  cited$title <- title
  cited$authors <- authors
  cited$container <- container
  cited$year <- 2019L
  if (!is.na(text)) {
    row <- p$text[p$text$text_id == p$bib$text_id[1], ]
    row$text_id <- max(p$text$text_id) + 1L
    row$text <- text
    p$text <- rbind(p$text, row)
    cited$text_id <- row$text_id
  }
  p$bib <- rbind(p$bib, cited)
  p
}

# The title and the first author of that replication in FLoRA.
the_replication <- function() {
  f <- FLoRA()
  f <- f[f$doi_o %in% "10.1037/0003-066x.54.6.408", ]
  list(title = f$title_r[[1]], ref = f$apa_ref_r[[1]], n = nrow(f))
}

# A paper with matched records for its references (`bib_match`).
matched <- function(p, bib_id, doi, service = "crossref") {
  p$bib_match <- data.frame(bib_id = as.integer(bib_id), service = service, doi = doi)
  p
}

# Module outputs of a chain, by the data of their report tables.
report_tables_of <- function(p, modules) {
  out <- p
  for (m in modules) {
    out <- testthat::with_mocked_bindings(
      module_run(out, m),
      online = function(...) FALSE,
      .package = "metacheck"
    )
  }
  pc_report_tables(out$report)
}
