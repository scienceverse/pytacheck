# Print the httptest2 mock file names of the requests peer_review makes for a DOI
# (used to write the synthetic recordings in tests/mod_peer_review/mocks).
suppressMessages(library(metacheck))
args <- commandArgs(TRUE)
doi <- args[[1]]
q <- function(url, ...) {
  req <- metacheck:::.mc_request(url) |> httr2::req_url_query(..., mailto = email())
  cat(req$url, "\n  ", httptest2::build_mock_url(req), "\n")
}
forms <- unique(c(doi, tolower(doi), toupper(doi)))
q("https://api.crossref.org/works",
  filter = paste0("type:peer-review,relation.type:is-review-of,", paste0("relation.object:", forms, collapse = ",")),
  rows = 100)
q(paste0("https://api.crossref.org/works/", utils::URLencode(doi, reserved = TRUE)))
if (length(args) > 1) q("https://api.crossref.org/works",
  filter = paste0("type:peer-review,", paste0("doi:", strsplit(args[[2]], ",")[[1]], collapse = ",")), rows = 100)
base <- "https://www.ebi.ac.uk/europepmc/webservices/rest/"
req <- metacheck:::.mc_request(paste0(base, "search")) |>
  httr2::req_url_query(query = paste0("DOI:", dQuote(doi, FALSE)), format = "json", resultType = "lite")
cat(req$url, "\n  ", httptest2::build_mock_url(req), "\n")
