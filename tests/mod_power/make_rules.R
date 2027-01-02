# Writes fixtures/rules.json: what R metacheck's rules read in every text of its own tests of
# the power check (tests/testthat/test-module-power.R). Run from the repository:
#   Rscript tests/mod_power/make_rules.R
ns <- asNamespace("metacheck")
file <- "upstream/metacheck/tests/testthat/test-module-power.R"
# every string of the test file that is a text: with a space, and longer than a label
strings <- function(x) {
  if (is.character(x)) return(x)
  if (is.call(x) || is.expression(x) || is.pairlist(x)) {
    return(unlist(lapply(as.list(x), function(y) if (missing(y)) NULL else strings(y))))
  }
  NULL
}
tests <- parse(file, encoding = "UTF-8")
is_test <- vapply(tests, function(x) is.call(x) && identical(x[[1]], quote(test_that)), logical(1))
texts <- unlist(lapply(tests[is_test], function(x) strings(x[[3]])))
texts <- unique(texts[grepl(" ", texts) & nchar(texts) > 25 & grepl("[.?!]$", texts)])
one <- function(text) {
  table <- ns$.power_rules_table(data.frame(text = text))
  keep <- setdiff(names(table), c("text", "text_id"))
  box <- jsonlite::unbox
  out <- list(
    text = box(text),
    points = box(ns$.power_points(text, NA)),
    type = box(ns$.power_rule_type(text)),
    none_stated = box(ns$.power_none_stated(text)),
    parts = box(length(ns$.power_split(text))),
    table = lapply(table[keep], as.character)
  )
  # only when they differ from the text
  plain <- ns$.power_plain(text)
  words <- ns$.power_number_words(text)
  if (plain != text) out$plain <- box(plain)
  if (words != text) out$words <- box(words)
  jsonlite::toJSON(out, na = "null", null = "null", digits = NA)
}
lines <- vapply(texts, one, character(1), USE.NAMES = FALSE)
writeLines(enc2utf8(c("[", paste0(lines, c(rep(",", length(lines) - 1), "")), "]")),
           "tests/mod_power/fixtures/rules.json", useBytes = TRUE)
message(length(texts), " texts")
