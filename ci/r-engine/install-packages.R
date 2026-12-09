# Installs what R metacheck needs into the library named by R_LIBS, without a compiler:
# its Imports (read from the DESCRIPTION of the metacheck source given as the first
# argument) and their dependencies, as Debian 13 binaries from the dated Posit Package
# Manager snapshot given as the second argument, plus callr and processx (data_check's
# helper processes, and the R engine's tests start a processx child).
#
#   Rscript install-packages.R <metacheck source folder> <snapshot date, YYYY-MM-DD>
#
# Package Manager serves a binary only to a client that names its R version and platform
# in its user agent, as R's own default user agent does; the line below sets it
# explicitly, so that a changed default cannot turn every package into a source build.
args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 2)
source_dir <- args[[1]]
snapshot <- args[[2]]
stopifnot(grepl("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", snapshot))
lib <- Sys.getenv("R_LIBS")
stopifnot(nzchar(lib), dir.exists(lib))

repo <- sprintf("https://packagemanager.posit.co/cran/__linux__/trixie/%s", snapshot)
options(
  repos = c(CRAN = repo),
  HTTPUserAgent = sprintf(
    "R/%s R (%s)", getRversion(),
    paste(getRversion(), R.version[["platform"]], R.version[["arch"]], R.version[["os"]])
  )
)

imports <- read.dcf(file.path(source_dir, "DESCRIPTION"), fields = "Imports")[1, 1]
imports <- trimws(sub("\\(.*", "", strsplit(gsub("\n", " ", imports), ",")[[1]]))
base <- rownames(installed.packages(priority = "base"))
wanted <- unique(c(setdiff(imports[nzchar(imports)], base), "callr", "processx"))
message("Installing ", length(wanted), " packages and their dependencies from ", repo)

# Ncpus = 1: R installs in parallel through make, and this image has no make
install.packages(wanted, lib = lib, dependencies = c("Depends", "Imports", "LinkingTo"), Ncpus = 1)

# install.packages() only warns when a package fails: every one must load
missing <- setdiff(wanted, rownames(installed.packages(lib.loc = lib)))
if (length(missing)) stop("not installed: ", paste(missing, collapse = ", "))
for (pkg in wanted) {
  if (!requireNamespace(pkg, lib.loc = lib, quietly = TRUE)) stop("cannot load ", pkg)
}
message("Installed ", nrow(installed.packages(lib.loc = lib)), " packages into ", lib)
