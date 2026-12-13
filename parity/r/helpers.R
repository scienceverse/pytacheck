# R-side wrappers giving base-R idioms a single callable name, so parity
# cases can target them. Each has a Python counterpart in parity/pyhelpers.py.

# The value of expr, or list(error = TRUE) when it fails: the message is
# dropped, parity never compares error texts (the $catch constructor; Python:
# parity.pyhelpers.catch()). Warnings pass through.
pc_catch <- function(expr) tryCatch(expr, error = function(e) list(error = TRUE))

pc_grepl <- function(pattern, x, ignore.case = FALSE, perl = FALSE, fixed = FALSE) {
  grepl(pattern, x, ignore.case = ignore.case, perl = perl, fixed = fixed)
}
pc_gsub <- function(pattern, replacement, x, ignore.case = FALSE, perl = FALSE, fixed = FALSE) {
  gsub(pattern, replacement, x, ignore.case = ignore.case, perl = perl, fixed = fixed)
}
pc_sub <- function(pattern, replacement, x, ignore.case = FALSE, perl = FALSE, fixed = FALSE) {
  sub(pattern, replacement, x, ignore.case = ignore.case, perl = perl, fixed = fixed)
}
pc_regextract_all <- function(pattern, x, ignore.case = FALSE, perl = FALSE, fixed = FALSE) {
  regmatches(x, gregexpr(pattern, x, ignore.case = ignore.case, perl = perl, fixed = fixed))
}
pc_regextract <- function(pattern, x, ignore.case = FALSE, perl = FALSE, fixed = FALSE) {
  m <- regexpr(pattern, x, ignore.case = ignore.case, perl = perl, fixed = fixed)
  out <- rep(NA_character_, length(x))
  out[m > 0] <- regmatches(x, m)
  out
}
pc_regexec <- function(pattern, x, ignore.case = FALSE, perl = FALSE, fixed = FALSE) {
  regmatches(x, regexec(pattern, x, ignore.case = ignore.case, perl = perl, fixed = fixed))
}
pc_strsplit <- function(x, split, perl = FALSE, fixed = FALSE) {
  strsplit(x, split, perl = perl, fixed = fixed)
}
pc_as_character <- function(x) as.character(x)
pc_format_num <- function(x, digits = 7) vapply(x, function(v) format(v, digits = digits), character(1))
pc_trimws <- function(x, which = "both") trimws(x, which = which)
pc_sort <- function(x) sort(x)
pc_round <- function(x, digits = 0) round(x, digits)
pc_signif <- function(x, digits = 6) signif(x, digits)

# Capture every table passed to metacheck:::.report_table_html() (scroll_table()
# since metacheck 0.5.2.31 emits standalone ```{=html} datatables instead of
# deparsed ```{r} chunks). Keyed by the hash of the emitted HTML so
# pc_report_tables() recovers the exact typed data frames and scroll_table()
# arguments in report order without altering R's actual output.
.pc_html_key <- function(html) {
  s <- enc2utf8(as.character(html))
  digest::digest(s, algo = "sha256", serialize = FALSE)
}

.pc_html_tables <- new.env(parent = emptyenv())
local({
  ns <- asNamespace("metacheck")
  if (exists(".report_table_html", envir = ns, inherits = FALSE)) {
    orig <- get(".report_table_html", envir = ns, inherits = FALSE)
    if (!isTRUE(attr(orig, ".pc_wrapped"))) {
      wrapped <- function(table, colwidths = "auto", maxrows = 2, escape = FALSE, column = "body") {
        html <- orig(table, colwidths = colwidths, maxrows = maxrows, escape = escape, column = column)
        df <- as.data.frame(table, check.names = FALSE)
        rownames(df) <- NULL
        .pc_html_tables[[.pc_html_key(html)]] <- list(table = df, colwidths = colwidths, maxrows = maxrows, escape = escape)
        html
      }
      attr(wrapped, ".pc_wrapped") <- TRUE
      utils::assignInNamespace(".report_table_html", wrapped, "metacheck")
    }
  }
})

# Recover every scroll_table() data frame from a module's report (either new
# ```{=html} datatable blocks or legacy ```{r} chunks), in report order.
pc_report_tables <- function(rep, with_args = FALSE) {
  txt <- paste(unlist(rep, use.names = FALSE), collapse = "\n")
  out <- list()
  # new standalone HTML tables (metacheck >= 0.5.2.31)
  html_blocks <- regmatches(txt, gregexpr("(?s)```\\{=html\\}\\s*\n(<div class=\"datatables\".*?)\n```(?=\n|$)", txt, perl = TRUE))[[1]]
  if (length(html_blocks)) {
    for (b in html_blocks) {
      html <- sub("(?s)^```\\{=html\\}\\s*\n(.*?)\n```$", "\\1", b, perl = TRUE)
      entry <- .pc_html_tables[[.pc_html_key(html)]]
      if (is.null(entry)) stop("pc_report_tables: unrecorded HTML datatable block")
      out[[length(out) + 1L]] <- if (isTRUE(with_args)) entry else entry$table
    }
    return(out)
  }
  # legacy R chunks
  chunks <- regmatches(txt, gregexpr("(?s)```\\{r\\}.*?\n```", txt, perl = TRUE))[[1]]
  lapply(chunks, function(ch) {
    code <- sub("^```\\{r\\}", "", sub("```$", "", ch))
    e <- new.env()
    eval(parse(text = code)[[1]], e)
    df <- as.data.frame(e$table, check.names = FALSE)
    rownames(df) <- NULL
    if (isTRUE(with_args)) {
      call <- sub("(?s).*metacheck::report_table\\(table, (.*)\\)\n```$", "\\1", ch, perl = TRUE)
      args <- eval(parse(text = paste0("list(", call, ")")))
      list(table = df, colwidths = args[[1]], maxrows = args[[2]], escape = args[[3]])
    } else {
      df
    }
  })
}

# Mask rendered scroll_table() chunks (legacy {r} or standalone {=html}) in
# module_report() / report_qmd() strings for prose parity comparison.
pc_mask_report <- function(x) {
  x <- gsub("(?s)\n```\\{r\\}.*?\n```\n", "\n<R-CHUNK>\n", x, perl = TRUE)
  x <- gsub("(?s)\n```\\{=html\\}\n<div class=\"datatables.*?\n```\n", "\n<R-CHUNK>\n", x, perl = TRUE)
  x <- gsub("(?s)\n```\\{=html\\}\n<div class=\"dt-static-wrap\".*?\n```\n", "\n<R-CHUNK>\n", x, perl = TRUE)
  gsub("(?s)\n```\\{=html\\}\n<style>\n.*?\n</script>\n```\n$", "", x, perl = TRUE)
}
