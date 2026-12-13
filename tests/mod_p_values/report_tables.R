# R side of the report-table parity cases (parity/cases/mod_p_values_review.yaml).
# tests/mod_p_values/report_tables.py is the Python twin.
#
# The report prose comparison masks the R code chunks that scroll_table()
# writes, so the *data* of a module's report tables is otherwise never
# compared. This recovers each chunk's table (deparsed R data) and its
# report_table() arguments from the module's report.

mp_report_tables <- function(paper, module) {
  mo <- module_run(paper, module)
  pc_report_tables(mo$report, with_args = TRUE)
}
