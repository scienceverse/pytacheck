# Helpers of the parity cases in parity/cases/sync_06124_scales.yaml (Python: scale_parity.py).
sp_repos <- "tests/mod_codebook/fixtures/repos_scales"

# What codebook_check gives scale_check: sets of columns named "scales" (NA: a set without a name),
# tasks in files of trials (NA: files that do not name their task), tasks that only the paper names,
# columns in the data files, files with the columns of a task, and files with rating columns left over.
# The first set, task and file are those of the first of "papers", and so on.
sp_result <- function(scales = character(0), tasks = character(0), paper_only = character(0),
                      columns = 2, task_files = 0, left = 0, papers = "p1") {
  of <- function(n) papers[(seq_len(n) - 1) %% length(papers) + 1]
  n <- length(scales)
  groups <- if (n) {
    g <- data.frame(paper_id = of(n), source_file = "survey.csv", prefix = c("dass", "q", "swls")[seq_len(n)],
                    n_columns = 7L, scale = scales, confidence = ifelse(is.na(scales), NA, "high"),
                    scale_source = ifelse(is.na(scales), NA, "dictionary"))
    g$columns <- lapply(g$prefix, function(p) paste0(p, "_", 1:7))
    g
  }
  unassigned <- metacheck:::.scale_unassigned_items(NULL, NULL)
  if (left) {
    unassigned <- data.frame(paper_id = of(left), source_file = sprintf("extra%d.csv", seq_len(left)), n = 6L)
    unassigned$columns <- rep(list(paste0("v", 1:6)), left)
  }
  records <- lapply(seq_along(tasks), function(i) {
    folder <- if (is.na(tasks[i])) "data" else tolower(tasks[i])
    t <- list(files = sprintf("%s%d/s%d.csv", folder, i, 1:3), response_time_column = "rt",
              accuracy_column = "correct", repo_url = paste0("https://osf.io/abc", i), paper_id = of(i)[i])
    if (!is.na(tasks[i])) t <- c(t, list(name = tolower(tasks[i]), name_source = "the names of the files",
                                         standard_name = paste(tasks[i], "task"), standard_name_confidence = "high"))
    t
  })
  found <- metacheck:::.task_check_report(records, paper_only)
  p <- paperlist(lapply(papers, function(id) {
    p <- test_paper("x")
    p$paper_id <- id
    p
  }))
  out <- metacheck:::.scale_check_result(if (length(papers) == 1) p[[1]] else p, list(
    scale_groups = groups, scale_unassigned = unassigned, scale_report = if (n) c("#### Scales", "The sets."),
    table = data.frame(column_name = sprintf("c%d", seq_len(columns))), task_files_n = task_files,
    tasks = found$table, task_feedback = found$feedback, task_report = found$lines,
    task_problems_n = found$problems))
  out[c("table", "tasks", "task_feedback", "summary_table", "traffic_light", "report", "summary_text")]
}

# The three modules of a report in one run.
sp_run <- function(repo, text, codebook = NULL) {
  args <- list(data_check = list(local_path = file.path(sp_repos, repo), local_only = TRUE),
               scale_check = list(local_path = file.path(sp_repos, repo), local_only = TRUE))
  args$codebook_check <- codebook
  p <- test_paper(text)
  p$paper_id <- "p1"
  ops <- metacheck:::report_module_run(p, c("data_check", "codebook_check", "scale_check"), args)
  lapply(ops[c("codebook_check", "scale_check")], function(o) {
    list(traffic_light = o$traffic_light, summary_text = o$summary_text, summary_table = o$summary_table,
         headings = grep("^####", unlist(o$report), value = TRUE))
  })
}

# data_check of a deposit that reads every file, which pytacheck does when they are few and small.
sp_every_file <- function(repo) {
  old <- options(metacheck.sample_similar = FALSE)
  on.exit(options(old))
  o <- module_run(test_paper("x"), "data_check", local_path = file.path(sp_repos, repo), local_only = TRUE)
  o[c("table", "summary_table", "traffic_light", "summary_text")]
}

# Which files of a deposit are taken to be like another one, for one or more papers that share it.
sp_similar <- function(repo, papers = "p1", rows = NULL, ...) {
  dir <- file.path(sp_repos, repo)
  path <- list.files(dir, recursive = TRUE)
  files <- do.call(rbind, lapply(papers, function(id)
    data.frame(paper_id = id, repo_url = "https://osf.io/abcde", file_name = basename(path), file_path = path,
               file_location = file.path(dir, path), file_url = NA_character_)))
  like <- metacheck:::.data_similar_on_disk(files, rows %||% seq_len(nrow(files)), ...)
  files$similar_to <- like
  files[c("paper_id", "file_path", "similar_to")]
}

sp_code <- c('dat$act <- rowmeans(dat[, c("act1_1", "act1_2")])', "x = df.item1.mean()", "y <- foo.bar..baz",
             "theta_mu[1] <- item10 + item_1.", "compute hz = mean(h1 to h3).", "a. <- 2", "df['my col'] = 1")
# Whether the code uses each name, also with a line of 20,000 letters as in compressed JavaScript.
sp_uses <- function(names, compressed = FALSE) {
  lines <- c(sp_code, if (compressed) strrep("a", 20000))
  index <- metacheck:::.code_name_index(lines)
  vapply(names, function(x) metacheck:::.code_uses_name(x, index, paste(lines, collapse = "\n")), logical(1),
         USE.NAMES = FALSE)
}

# Which column is the mean or the sum of the items of the survey, as stored or with one item reversed.
sp_scores <- function(kind, decimals = NULL, wrong = 0) {
  items <- as.matrix(utils::read.csv(file.path(sp_repos, "both/data/survey.csv"))[-1])
  y <- if (kind == "sum") rowSums(items) else rowMeans(items)
  if (!is.null(decimals)) y <- round(y, decimals)
  y[seq_len(wrong)] <- 99
  if (kind == "reversed") items[, 3] <- 6 - items[, 3]
  others <- cbind(age = seq_len(nrow(items)), score = y, half = y / 2)
  metacheck:::.stored_score_of(items, others, c(0, decimals %||% 7, 7))
}

# How many variables the RO-Crate of a folder gives for each of its tables.
sp_crate <- function(repo) {
  dir <- file.path(tempfile("crate"), repo)
  dir.create(dir, recursive = TRUE)
  file.copy(list.files(file.path(sp_repos, repo), full.names = TRUE), dir, recursive = TRUE)
  out <- file.path(dirname(dir), "metadata")
  utils::capture.output(suppressMessages(repo_file_metadata(dir, output_dir = out, quiet = TRUE)))
  crate <- list.files(out, "crate.*json$", recursive = TRUE, full.names = TRUE)[1]
  graph <- jsonlite::fromJSON(crate, simplifyVector = FALSE)[["@graph"]]
  files <- Filter(function(e) grepl("[.]csv$", e[["@id"]]), graph)
  n <- vapply(files, function(e) length(e[["metacheck:variables"]]), integer(1))
  names(n) <- vapply(files, function(e) e[["@id"]], character(1))
  n[order(names(n), method = "radix")]
}
