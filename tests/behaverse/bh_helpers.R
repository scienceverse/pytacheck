# R side of parity/cases/sync_06124_behaverse.yaml; the Python twin is bh_helpers.py.

# the times of a Response row that metacheck leaves in the milliseconds of the file (Inquisit,
# jsPsych, E-Prime) and pytacheck converts to seconds: compared by cases of their own
BH_TIMES <- c("response_time", "stimulus_onset")

# a file in tests/behaverse/data, or one of another folder by its path in the repository
bh_path <- function(name) if (grepl("/", name)) name else file.path("tests/behaverse/data", name)

bh_no_times <- function(doc) {
  doc$Response <- lapply(doc$Response, function(r) r[setdiff(names(r), BH_TIMES)])
  doc
}

bh_docs <- function(name, study_name = "unknown", times = FALSE) {
  docs <- metacheck::convert_behaverse(bh_path(name), study_name)
  if (times) docs else lapply(docs, bh_no_times)
}

bh_eprime <- function(name) metacheck:::.bh_parse_eprime(bh_path(name))

# what print() shows of the check of a document
bh_report <- function(json) {
  doc <- jsonlite::fromJSON(json, simplifyVector = FALSE)
  capture.output(print(metacheck::behaverse_validate(doc)))
}
