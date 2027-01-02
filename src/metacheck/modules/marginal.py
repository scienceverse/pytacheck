"""Marginal Significance (port of ``inst/modules/marginal.R``)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck._r.frames import count
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty
from metacheck.modules._marginal import marginal_denied, marginal_flag, marginal_pattern
from metacheck.report import collapse_section, format_ref, scroll_table
from metacheck.text import text_search

# R's format_ref() (bibentry html style) of marg_ref, whose authors are person() objects.
_MARG_REF = (
    "Olsson-Collentine A, van Assen MALM, Hartgerink CHJ (2019). "
    "&ldquo;The Prevalence of Marginally Significant Results in Psychology Over Time.&rdquo; "
    "<em>Psychological Science</em>, <b>30</b>, 576&ndash;586. "
    '<a href="https://doi.org/10.1177/0956797619830326">doi:10.1177/0956797619830326</a>.'
)

_HANKINS = (
    "For the list of terms used to identify marginally significant results, see this "
    "[blog post by Matthew Hankins](https://web.archive.org/web/20251001114321/"
    "https://mchankins.wordpress.com/2013/04/21/still-not-significant-2/)."
)


_MISSES = (
    "This check can be wrong, because there are ways to describe such a result that it does not "
    "recognize. In our validation, it found 96% of the descriptions with an exact *p* value above "
    ".05 and up to .10 (231 of 240). It misses descriptions without such a *p* value more often."
)
_RED_TEXT = (
    "You described effects with a *p* value from .05 to .10 with terms related to 'marginally "
    "significant'. If *p* values above 0.05 are interpreted as an effect, you inflate the alpha "
    "level, and increase the Type 1 error rate. If a *p* value is higher than the prespecified "
    "alpha level, it should be interpreted as a non-significant result. This check can be wrong: "
    "a sentence can also be about how such results are reported, or about the results of another "
    "paper. In our validation, 98% of such sentences did describe a result as marginally "
    "significant (7,661 of 7,797)."
)
_YELLOW_TEXT = (
    "These sentences use terms related to 'marginally significant', but do not give a *p* value "
    "from .05 to .10. Please check them. This check can be wrong: a sentence can also be about "
    "how such results are reported, or about the results of another paper. In our validation, 88% "
    "of such sentences did describe a result as marginally significant (1,731 of 1,972)."
)


@module(
    title="Marginal Significance",
    description="List all sentences that describe an effect as 'marginally significant'.",
    details="""
        The marginal module searches for regular expressions that match a predefined pattern. The terms are based on those listed in a [blog post by Matthew Hankins](https://web.archive.org/web/20251001114321/https://mchankins.wordpress.com/2013/04/21/still-not-significant-2/). The module returns all sentences that match terms describing ‘marginally significant’ results.

        Terms such as "marginally significant", "approached significance", "nearly significant" and "non-significant trend" are always listed. Terms that often mean something else, such as "marginal effect", "a trend towards" and "tended to", are only listed when the first *p* value after them is from .05 to .10. Sentences that deny such a result ("no other effects approached significance") are not listed, and neither is "fell short of significance", which reports a non-significant result as such. "Tended to" is also not listed when the sentence says that this same result was not significant ("women tended to score higher, but this was not significant, p = .08"), because it can then simply describe the means.

        A listed sentence that gives a *p* value from .05 to .10 gets a red flag, and every other listed sentence a yellow flag (column `flag` of the table). The traffic light is red when at least one sentence has a red flag, and yellow when all flags are yellow.

        Some of the terms identified might not be problematic in some contexts, for example when a sentence is about the results of another paper, and there are ways to describe ‘marginal significance’ that are not detected by the module. It does not detect non-significant results that are presented as an effect without such a term ("the groups differed, p = .06").

        <validation>The module was run on 50,651 papers, in which it lists about 17,200 sentences in 8,300 papers. Of these sentences, 9,411 were read, and an estimated 94% of all listed sentences describe a result as marginally significant (positive predictive value, 95% CI 93% to 95%). Most of the others are about the reporting of such results in general, such as the legend of a table, or about the results of another paper. In a random sample of 600 sentences with an exact *p* value above .05 and up to .10, each from a different paper, 240 described the result as marginally significant, and the module found 231 of these (96%, 95% CI 93% to 98%). Descriptions without such a *p* value are missed more often: an estimated 8,000 sentences in these papers, about half of them with the word "trend", which often only describes a pattern in the data. In all 9,769 listed sentences that were read during the development of the module, 98% of those with a red flag (7,661 of 7,797) and 88% of those with a yellow flag (1,731 of 1,972) described a result as marginally significant. The sentences were coded by a large language model (Claude), not by people.</validation>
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
    found = text_search(paper, marginal_pattern(), perl=True)
    denied = [marginal_denied(text) for text in found["text"].tolist()]
    table = found.loc[[not d for d in denied]].reset_index(drop=True)
    # red with a p-value from .05 to .10 in the sentence, otherwise yellow
    table["flag"] = pd.Series(marginal_flag(table["text"].tolist()), dtype="string")
    summary_table = count(table, "paper_id", name="marginal")
    n = len(table)
    s = "" if n == 1 else "s"
    flags = set(table["flag"].tolist())
    # no such terms: nothing to check, so "na" (not applicable), not green
    tl = "red" if "red" in flags else "yellow" if n else "na"
    report: Any
    if tl == "na":
        summary_text = "No effects were described with terms related to 'marginally significant'."
        report = f"{summary_text} {_MISSES}"
    else:
        summary_text = (
            f"You described {n} effect{s} with terms related to 'marginally significant'."
            if tl == "red"
            else f"We found {n} sentence{s} with terms related to 'marginally significant' that "
            "should be checked."
        )
        guidance = [
            "For metascientific articles demonstrating the rate at which non-significant "
            "p-values are interpreted as marginally significant, see:",
            format_ref(_MARG_REF),
            _HANKINS,
        ]
        report = []
        # the text about a flag, and the table of its sentences
        for flag, text in (("red", _RED_TEXT), ("yellow", _YELLOW_TEXT)):
            if flag in flags:
                shown = table.loc[table["flag"] == flag, ["text", "header"]].rename(
                    columns={"text": "Text", "header": "Section Header"}
                )
                report += [text, scroll_table(shown, maxchars=1000)]
        report.append(collapse_section(guidance))

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
