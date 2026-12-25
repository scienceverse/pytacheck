# Writes the files in fixtures/ that R saves (see make_fixtures.py). Run it from the repository root:
# Rscript tests/datacheck_tasks/make_fixtures.R
args <- commandArgs(TRUE)
dir <- file.path(if (length(args)) args[1] else "tests/datacheck_tasks/fixtures", "r_files")
dir.create(dir, recursive = TRUE, showWarnings = FALSE)
set.seed(1)
one <- function(who, task = NULL, n = 24) {
  d <- data.frame(participant = who, condition = factor(rep(c("near", "far"), n / 2)),
                  rt = round(stats::rnorm(1, 600, 60) + stats::rnorm(n, 0, 50)), correct = stats::runif(n) < .9)
  if (!is.null(task)) d$task <- task
  d
}
# a data frame per participant in one workspace, each with the name of the task
anna <- one("anna", "gaze"); ben <- one("ben", "gaze"); cleo <- one("cleo", "gaze"); dev <- one("dev", "gaze")
save(anna, ben, cleo, dev, file = file.path(dir, "all.RData"))
# the same table as .csv and as .rds
both <- do.call(rbind, lapply(1:8, one))
saveRDS(both, file.path(dir, "simon.rds"))
utils::write.csv(both, file.path(dir, "simon.csv"), row.names = FALSE)
