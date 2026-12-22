# Companion to llm_prompts.py. Only the Python parent consumes stdout, which
# includes fixture text. Load the requested R sources, even with an older
# installed package. The real llm() stays disabled throughout.
args <- commandArgs(trailingOnly = TRUE)
root <- args[[1]]
pkgload::load_all(root, helpers = FALSE, quiet = TRUE)
llm_use(FALSE)
calls <- list()
capture <- function(text, system_prompt, type = NULL, text_col, ...) {
  stage <- if (is.null(type)) "fallback" else task
  for (user in unique(stats::na.omit(text[[text_col]]))) {
    calls[[length(calls) + 1L]] <<- list(stage, id, system_prompt, user)
  }
  # Force the power helper down its fallback path too, counted separately.
  if (!is.null(type)) return(NULL)
  transform(text, answer = '[{"power_type":"none"}]')
}

# Shadow the provider only inside copies of these prompt builders.
offline <- function(fn) {
  environment(fn) <- list2env(list(llm = capture, llm_use = function() TRUE),
                             parent = environment(fn))
  fn
}
power_prompts <- offline(.power_llm_extract)
scales <- offline(.identify_scales_text_llm)
prefix <- offline(.identify_scales_prefix_llm)
naming <- offline(.scale_names_llm)
match_vars <- offline(codebook_match_llm)

preview <- as.data.frame(setNames(rep(list(1:10), 6), paste0("Survey", 1:6)))
unknown <- 0L
for (id in args[-1]) {
  paper <- read(file.path(root, id))
  candidates <- module_run(paper, "power")$table
  if (nrow(candidates)) {
    unknown <- unknown + sum(candidates$power_type == "unknown")
    task <- "power"
    power_prompts(candidates, 8675309)
  }
  task <- "scales"
  scales(paper, NULL, list())
  task <- "prefix"
  groups <- prefix(list("survey.csv" = preview), NULL, paper, NULL, list())
  task <- "naming"
  naming(groups, NULL, NULL, paper, NULL, list())
}

for (n in c(50, 200, 300, 301)) {
  task <- id <- paste0("match-", n)
  columns <- data.frame(paper_id = "p", column_name = sprintf("mood_%03d", seq_len(n)),
                        label_status = "unlabelled", codebook_variable = NA_character_)
  variables <- data.frame(paper_id = "p", codebook_variable = sprintf("affect%03d", seq_len(n)),
                          label = "Affect")
  result <- match_vars(columns, NULL, variables, NULL, list())
  stopifnot((length(result$gates) > 0) == (n == 301))
}
cat(jsonlite::toJSON(list(unknown = unknown, calls = calls), auto_unbox = TRUE))
