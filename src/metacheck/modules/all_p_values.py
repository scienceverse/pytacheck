"""List All P-Values (port of ``inst/modules/all_p_values.R``)."""

from __future__ import annotations

from typing import Any

from metacheck._r.frames import bind_rows, count
from metacheck.module import module
from metacheck.report import scroll_table

_EXPLAN = (
    "This will catch most comparators like =<>~≈≠≤≥≪≫ and most versions of scientific "
    "notation like 5.0 x 10^-2, 5.0e-2, 5E-2 or 10^-15, and a p with a correction name such as "
    "pFWE or p adj. If you find any formats that are not correctly handled by this function, "
    "please contact debruine@gmail.com."
)


@module(
    title="List All P-Values",
    description=(
        "List detected p-values from text and structured tables with their document locations."
    ),
    details=r"""
        Note that this will not catch p-values reported like "the p-value is 0.03" because that results in a ton of false positives when papers discuss p-value thresholds. If you need to detect text like that, use `text_search()` function and a custom pattern like "\\bp(-| )?values?\\s+.{1,20}\\s+[0-9\\.]+"

        This will catch most comparators like =<>~≈≠≤≥≪≫ and most versions of scientific notation like 5.0 x 10^-2, 5.0e-2, 5E-2 or 10^-15, and a p with a correction name such as pFWE or p adj. If you find any formats that are not correctly handled by this function, please contact the author.

        A p-value written with a minus (e.g., 'p = -.13'), which no p-value can be, is listed too.

        The module reads prose and structured tables. A cell can contain an explicit p-value or a number under a recognised p heading. For rows with `place = "table_cell"`, `text_id` points to the caption. Check the original row, column and adjustment label. One printed cell spanning several rows can produce multiple entries, and a missing caption link can hide a table.

        A value inferred from an adjusted column can appear as plain p with a missing `p_name`. Count these rows as detections. The count alone cannot establish how many distinct tests the paper reports.
    """,
    keywords=["results"],
    author=["Lisa DeBruine <lisa.debruine@glasgow.ac.uk>"],
    params={
        "paper": "a paper object or paperlist object",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def all_p_values(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Port of ``inst/modules/all_p_values.R::all_p_values()``."""
    from metacheck.text.expand import text_expand
    from metacheck.text.extract import _p_extract, extract_p_values

    # is its own function now
    p = extract_p_values(paper)
    # p-values written with a minus ("p = -.13") are listed too, as stat_p_exact lists them
    # (metacheck M-11)
    p = bind_rows([p, _p_extract(paper, negative=True)])

    # summary_table ----
    summary_table = count(p, "paper_id", name="p_values")

    # traffic_light ----
    n = len(p)
    tl = "info" if n else "na"

    # summary_text ----
    summary_text = f"We found {n:d} p-value{'' if n == 1 else 's'}"

    # report ----
    report_table = text_expand(p, paper).loc[:, ["text", "expanded"]]
    report_table.columns = ["Text", "Sentence"]
    report_table_code = scroll_table(report_table, colwidths=["5em", None])
    report = [report_table_code, _EXPLAN]

    # return a list ----
    return {
        "table": p,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
