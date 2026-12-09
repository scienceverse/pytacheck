
# The R-made files of tests/rocrate/fixtures/archive_repo (make_repo() of test-repo-archive.R);
# run from the repository root, then tests/rocrate/make_archive_fixtures.py.
dir <- "tests/rocrate/fixtures/archive_repo"
dir.create(file.path(dir, "data"), recursive = TRUE)
dir.create(file.path(dir, "code"))
utils::write.csv(datasets::iris, file.path(dir, "data", "iris.csv"), row.names = FALSE)
saveRDS(datasets::mtcars, file.path(dir, "data", "mtcars.rds"))
cars <- datasets::cars
save(cars, file = file.path(dir, "data", "cars.RData"))
con <- gzfile(file.path(dir, "data", "notes.txt.gz"), "wb", compression = 9)
writeLines(rep("a line of text", 200), con)
close(con)
writeLines(c("x <- read.csv('data/iris.csv')", "summary(x)"), file.path(dir, "code", "analysis.R"))
writeLines("About these files", file.path(dir, "README.md"))
file.create(file.path(dir, "data", "empty.csv"))
