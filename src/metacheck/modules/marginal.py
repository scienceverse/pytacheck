"""Marginal Significance (port of ``inst/modules/marginal.R``)."""

from __future__ import annotations

from typing import Any

from metacheck._r.frames import count
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty
from metacheck.report import collapse_section, format_ref, scroll_table
from metacheck.text import text_search

# R's format_ref() (bibentry html style) of marg_ref, whose authors are person() objects.
_MARG_REF = (
    "Olsson-Collentine A, van Assen MALM, Hartgerink CHJ (2019). "
    "&ldquo;The Prevalence of Marginally Significant Results in Psychology Over Time.&rdquo; "
    "<em>Psychological Science</em>, <b>30</b>, 576&ndash;586. "
    '<a href="https://doi.org/10.1177/0956797619830326">doi:10.1177/0956797619830326</a>.'
)

# "significan..." has to follow the trigger word closely (metacheck #695, point 9)
_STAT = r"(?:statistical(?:ly)?\s+)?"
_PATTERN = "".join(
    [
        r"(?<!sub)marginal(?:ly)?\s+(?:(?:above\s+the\s+threshold\s+for|failed\s+to\s+(?:be|reach)|",
        r"and\s+probably\s+not|short\s+of|or\s+not|or\s+non-?|but\s+not|and\s+not|above|below|over|",
        r"under|outside|not)\s*)?(?:the\s+)?(?:levels?\s+of\s+)?",
        _STAT,
        r"(?:non-?)?significan\w*|",
        r"\btrend(?:s|ed|ing)?\s+(?:towards?|to)\s+",
        _STAT,
        r"significan\w*|",
        r"\b(?:a|the)\s+trend\s+(?:of|for)\s+",
        _STAT,
        r"significan\w*|",
        r"\btrend(?:-|\s)?level\s+",
        _STAT,
        r"significan\w*|\btrending\s+(?:towards?\s+)?",
        _STAT,
        r"significan\w*|",
        r"\bapproach(?:ed|ing)\s+(?:a\s+|the\s+)?(?:(?:conventional|nominal|genome-?wide|traditional)\s+)?",
        r"(?:levels?\s+of\s+)?",
        _STAT,
        r"significan\w*|",
        r"\bapproach(?:es)?\s+",
        _STAT,
        r"significance\b(?!\s+test)|",
        r"\bborderline\s+(?:of\s+)?(?:the\s+)?",
        _STAT,
        r"(?:non-?)?significan\w*|",
        r"\bborder(?:ed|ing)?\s+(?:on|at|of|to)\s+(?:the\s+)?(?:level\s+of\s+)?",
        _STAT,
        r"significan\w*|",
        r"\bborder(?:ed|ing)\s+",
        _STAT,
        r"significance\b|",
        r"\balmost\s+(?:reach(?:ed|ing)?\s+|achiev(?:ed|ing)\s+|attain(?:ed|ing)\s+)?",
        _STAT,
        r"significan\w*|",
        r"\bclose\s+to\s+(?:reaching\s+|achieving\s+|being\s+|be\s+)?(?:the\s+)?",
        _STAT,
        r"significan\w*",
    ]
)

_HANKINS = (
    "The terms this module searches for are based on the longer list in this "
    "[blog post by Matthew Hankins](https://web.archive.org/web/20251001114321/"
    "https://mchankins.wordpress.com/2013/04/21/still-not-significant-2/)."
)


@module(
    title="Marginal Significance",
    description="List all sentences that describe an effect as 'marginally significant'.",
    details="""
        The marginal module searches for sentences that match a predefined pattern (a regular expression). The list of terms is a subset of those listed in a [blog post by Matthew Hankins](https://web.archive.org/web/20251001114321/https://mchankins.wordpress.com/2013/04/21/still-not-significant-2/). The module returns all sentences that match terms describing ‘marginally significant’ results.

        "Marginally" with another word ("marginally better") is found only when the first p-value after it in its part of the sentence is one from .05 to .10, and not when the sentence calls the result not significant before that p-value. "Trend-level" is found before "significant" and before words such as "effect" or "association". Statements that say the opposite are left out: a term right after "no", "not", "not even" or "never" ("did not approach significance"), and "none of the effects approached significance".

        Some of the terms identified might not be problematic in some contexts, and there are ways to describe ‘marginal significance’ that are not detected by the module.

        <validation>In a sample of 51 papers with 87 statements, this module correctly identified 38 statements (true positives) and incorrectly flagged 22 statements (false positives). It failed to detect 27 statements. Thus, among all statements flagged by the module, 63% were genuine cases (positive predictive value). However, the module missed 42% of all true statements (false negative rate). This validation was made with an earlier, looser pattern; the pattern now requires "significant" or "significance" to follow the trigger word closely (#695), except in the forms with "marginally" and "trend-level" named above, which are newer than the validation.</validation>
    """,
    keywords=["results"],
    author=["Daniel Lakens <D.Lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def marginal(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    if paper_is_empty(paper):
        return empty_input_result(paper)
    table = text_search(paper, _PATTERN, perl=True)
    summary_table = count(table, "paper_id", name="marginal")
    n = len(table)
    # no such terms: nothing to check, so "na" (not applicable), not green
    tl = "red" if n else "na"
    none = "We found no terms related to 'marginally significant'."
    summary_text = (
        f"We found {n} sentence{'' if n == 1 else 's'} with terms related to "
        "'marginally significant'."
        if n
        else none
    )
    if tl == "na":
        report: Any = none
    else:
        report_text = (
            "You used terms related to 'marginally significant'. If *p* values above the alpha "
            "level are interpreted as an effect, the Type 1 error rate increases. If a *p* value "
            "is higher than the prespecified alpha level, it should be interpreted as a "
            "non-significant result."
        )
        guidance = [
            "For a metascientific article demonstrating the rate at which non-significant "
            "p-values are interpreted as marginally significant, see:",
            format_ref(_MARG_REF),
            _HANKINS,
        ]
        report_table = table.loc[:, ["text", "header"]].rename(
            columns={"text": "Text", "header": "Section Header"}
        )
        report = [report_text, scroll_table(report_table), collapse_section(guidance)]

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
