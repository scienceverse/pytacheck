# Runs the R side of the parity cases that replay LLM replies, and asks a local
# server (tests/llm/record_replies.py) for the reply to each request. The reply
# is filed under the name that httptest2 gives the request, which only R can
# compute.
#
#   Rscript tests/llm/record_replies.R CASES.yaml MOCK_DIR PORT
suppressPackageStartupMessages({
  library(metacheck)
  library(testthat)
})
source("parity/r/helpers.R")
args <- commandArgs(trailingOnly = TRUE)
cases <- yaml::read_yaml(args[1])$cases
server <- paste0("http://127.0.0.1:", args[3])
options(metacheck.cache.dir = tempfile("cache"))

ask <- function(req) {
  body <- httptest2:::get_string_request_body(req)
  h <- curl::new_handle(noproxy = "127.0.0.1")
  curl::handle_setheaders(h,
    "x-mock-path" = httptest2::build_mock_url(req), "x-url" = req$url,
    "content-type" = "application/json"
  )
  curl::handle_setopt(h, copypostfields = enc2utf8(body))
  res <- curl::curl_fetch_memory(server, handle = h)
  httr2::response(
    status_code = res$status_code, url = req$url, method = "POST",
    headers = list("content-type" = "application/json"), body = res$content
  )
}

for (case in cases) {
  if (!identical(case$mock_dir, args[2])) next
  error <- tryCatch(
    {
      httr2::with_mocked_responses(ask, suppressWarnings(suppressMessages(
        eval(parse(text = case$args$x[["$expr"]]$r), new.env())
      )))
      NULL
    },
    error = conditionMessage
  )
  cat(case$id, if (is.null(error)) "" else paste(": error in R:", error), "\n")
}
