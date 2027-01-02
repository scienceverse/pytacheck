"""Power Analysis Check (port of ``inst/modules/power.R``)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from metacheck._r import gsub, plural
from metacheck._values import as_str, is_missing
from metacheck.module import module
from metacheck.modules import _power_report
from metacheck.modules._empty import per_paper_table
from metacheck.modules._power import LLM_COLS, _power_llm_extract, _power_unchecked
from metacheck.modules._power_classify import (
    classify,
    facts,
    is_caption,
    studies_of,
    verdict,
)
from metacheck.modules._power_rules import VALUES, apply_rules, rules_table, value_text
from metacheck.modules._power_text import points, wide_pattern
from metacheck.report import collapse_section, scroll_table
from metacheck.text import text_search
from metacheck.text.study_sections import study_label

# With 3 points or more a paragraph is worth asking the model about: this keeps 98% of the reported
# power analyses. With 8 points or more the wording alone says that it reports one (right in 94%),
# so such a paragraph is kept without the model, and also when the model finds none.
_POINTS_ASK = 3
_POINTS_SURE = 8

# important terms highlighted in the report's text table
_HIGHLIGHT = (
    r"(power|a[- ]?priori|sensitivity|a[- ]?posteriori|post[- ]?hoc|observed power"
    r"|retrospective power)"
)

_LLM_FAILED_TEXT = (
    "The LLM check for power analyses failed to run; no results could be extracted. This is "
    "not the same as finding no power analyses -- please check manually or re-run the check."
)
_NO_LLM_TEXT = (
    "You chose to not use an LLM, so the power analyses were found from their wording alone and "
    "their values were read by fixed rules. The rules do not read every wording: a value that is "
    "missing below may be stated in the paper in words that the rules do not recognise. Where a "
    "paragraph gives several values of one kind, all of them are shown."
)
_NONE_STATED_TEXT = (
    "Not every study needs an a-priori power analysis, but readers do need to know how the sample "
    "size was decided, and which effect sizes the study could detect. Consider reporting a "
    "sensitivity power analysis for the sample that was collected, and comparing the effect size "
    "that could be detected with a [smallest effect size of interest](https://lakens.github.io/"
    "statistical_inferences/09-equivalencetest.html#sec-sesoi). Other ways to justify a sample "
    "size are described in this [chapter on sample size justification](https://lakens.github.io/"
    "statistical_inferences/08-samplesizejustification.html)."
)
_GREEN_TEXT = {
    True: "The alpha level, the power and the effect size are stated for every power analysis.",
    False: "The alpha level, the power and the effect size were found for every power analysis. "
    "These values were read by fixed rules, which read a value wrongly in about 1 of 100 cases, "
    "so please compare the table below with your manuscript.",
}


def _keys(table: pd.DataFrame) -> list[tuple[Any, str]]:
    """What tells one paragraph of one paper from another (``.power_key()``)."""
    return list(zip(map(as_str, table["paper_id"].tolist()), table["text"].tolist(), strict=True))


def _bind(a: pd.DataFrame, b: pd.DataFrame) -> pd.DataFrame:
    """The rows of *a* and then *b*; a column without any value takes the type of the other."""
    a, b = a.copy(), b.copy()
    for col in a.columns.intersection(b.columns):
        if a[col].isna().all():
            a[col] = pd.Series([pd.NA] * len(a), index=a.index, dtype=b[col].dtype)
        elif b[col].isna().all():
            b[col] = pd.Series([pd.NA] * len(b), index=b.index, dtype=a[col].dtype)
    return pd.concat([a, b], ignore_index=True)


def _read_values(reported: pd.DataFrame, seed: Any) -> tuple[pd.DataFrame, pd.DataFrame, bool]:
    """The values of the reported paragraphs, read by the model and the rules.

    Returns the table of power analyses, the paragraphs the model could not read per paper, and
    whether the provider gave structured output.
    """
    to_read = reported.loc[(reported["verdict"] != "unchecked").fillna(True)]
    structured = True
    unchecked = _power_unchecked(to_read.iloc[:0], [])
    if len(to_read):
        extraction = _power_llm_extract(to_read.reset_index(drop=True), seed)
        structured = extraction["structured"]
        unchecked = extraction["unchecked"]
        # the rules' answers go before the model's where the rules give one
        table = apply_rules(extraction["table"])
    else:
        table = apply_rules(to_read)
    table["read_by"] = pd.Series(["model"] * len(table), dtype="string")

    # A paragraph that reports a power analysis for which the second call gave no values (it found
    # none to read, or failed), and a paragraph that the model could not classify while its wording
    # says that it reports one: kept, with what the rules read.
    done = set(_keys(table))
    rest = reported.loc[[key not in done for key in _keys(reported)]]
    if len(rest):
        add = rules_table(rest)
        add["read_by"] = pd.Series(["rules"] * len(add), dtype="string")
        # the four values are text in both
        for col in VALUES:
            table[col] = pd.Series([value_text(v) for v in table[col].tolist()], dtype="string")
        table = _bind(table, add)
    return table, unchecked, structured


def _add_up(*tables: pd.DataFrame) -> pd.DataFrame:
    """The number of unchecked paragraphs of each paper, over two calls."""
    counts: dict[str, int] = {}
    for table in tables:
        for paper, n in zip(
            table["paper_id"].tolist(), table["power_unchecked"].tolist(), strict=True
        ):
            counts[paper] = counts.get(paper, 0) + int(n)
    return pd.DataFrame(
        {
            "paper_id": pd.Series(list(counts), dtype="string"),
            "power_unchecked": pd.Series(list(counts.values()), dtype="Int64"),
        }
    )


def _summary_table(table: pd.DataFrame) -> pd.DataFrame:
    """Per paper the number of power analyses, and how many state each value."""
    counts = pd.DataFrame(
        {
            "paper_id": table["paper_id"],
            "power_n": 1,
            "power_complete": table["complete"].astype("Int64"),
            **{f"power_{c}": table[c].notna().astype("Int64") for c in LLM_COLS[1:]},
        }
    )
    summary = counts.groupby("paper_id", sort=False, dropna=False).sum().reset_index()
    return summary.astype({c: "Int64" for c in summary.columns if c != "paper_id"})


def _detected_report(
    table: pd.DataFrame, judged: list[_power_report.Judged], use_llm: bool
) -> tuple[list[Any], list[Any]]:
    """The parts of the report about the power analyses found: before and after the studies."""
    info_cols = ["described", *LLM_COLS]
    info_cols.insert(info_cols.index("sample_size") + 1, "sample_size_is")
    # the study a power analysis belongs to, in a paper with separate studies
    if table["study"].notna().any():
        info_cols.insert(0, "study")
    info = table[[c for c in ("power_id", *info_cols) if c in table]].copy()
    if "study" in info:
        info["study"] = pd.Series(
            [None if is_missing(s) else study_label(s) for s in info["study"].tolist()],
            index=info.index,
            dtype="string",
        )
    by_text: dict[str, list[str]] = {}
    for text, power_id in zip(table["text"].tolist(), table["power_id"].tolist(), strict=True):
        by_text.setdefault(text, []).append(str(power_id))
    texts = pd.DataFrame(
        {
            "power_id": [";".join(ids) for ids in by_text.values()],
            # highlight important terms in text
            "text": gsub(_HIGHLIGHT, r"<strong>\1</strong>", list(by_text), ignore_case=True),
        }
    )
    if len(table) == 1:
        # power_id not needed for a single power analysis
        info, texts = info.drop(columns="power_id"), texts.drop(columns="power_id")

    red, yellow, recommend = _power_report.findings(judged, use_llm)
    green = [_GREEN_TEXT[use_llm]] if all(j.light == "green" for j in judged) else []
    return (
        [*green, scroll_table(info, maxrows=5)],
        [
            *red,
            *yellow,
            *recommend,
            # the full paragraphs (#936)
            scroll_table(texts, maxrows=5, maxchars=10000),
            *_power_report.guidance(use_llm),
        ],
    )


def _nothing_report(none_stated: pd.DataFrame, summary_text: str, use_llm: bool) -> list[Any]:
    """The report when no power analysis was found."""
    guidance = collapse_section(_power_report.guidance(use_llm))
    if not len(none_stated):
        return [summary_text, guidance]
    # the paragraphs, with the words that say so in bold
    texts = gsub(
        f"({_power_report.NONE_PATTERN})",
        r"<strong>\1</strong>",
        list(dict.fromkeys(none_stated["text"].tolist())),
        perl=True,
        ignore_case=True,
    )
    return [
        summary_text,
        _NONE_STATED_TEXT,
        scroll_table(pd.DataFrame({"text": texts}), maxrows=5, maxchars=10000),
        guidance,
    ]


@module(
    title="Power Analysis Check",
    description="""
        This module searches for paragraphs in which the authors set out a statistical power analysis for their own study, and reads the type of power analysis, the alpha level, the power, the sample size, the effect size and its measure, the statistical test and the software from the text. If specified by the user, it also uses a large language model (LLM) to decide which paragraphs set out a power analysis, and to read the values that the rules could not read.
    """,
    details="""
        A power analysis is counted where the authors set it out for their own study: an a-priori, sensitivity or post-hoc power analysis, also when some of its values are missing or are given elsewhere (a supplement, a preregistration, an earlier study of the same paper). Not counted are later references to the power analysis (in the Results or Discussion, in the caption of a table or figure), remarks about power without a calculation, the power of other people's studies, and power in papers about statistical methods or in teaching examples.

        The Power Analysis Check module gives each paragraph points for words that occur in reports of power analyses (a power value next to the word 'power', 'power analysis', 'to detect', a sample size, software such as G*Power), and takes points away for words that point to something else (physical power, the power of an original study, teaching text). The caption or note of a table or figure is never counted. Without an LLM, paragraphs with 8 points or more are reported.

        With an LLM, the model classifies each paragraph with 3 points or more: whose study the power is about (the authors' own study, other studies, a methods paper or example), and what the paragraph does (it sets the power analysis out, refers back to it, or only remarks on power). A paragraph is reported when it sets out a power analysis of the authors' own study. Before the paragraph the model reads its heading and a few facts about the manuscript that are counted by rules: the title, the number of p-values and test results, how often the text speaks of participants and of simulations, how many separate studies the headings name, and the study the paragraph is in. A paragraph in the Method section whose wording leaves no doubt (10 points or more, a type that the rules can read, and at least two of the values) is reported whatever the model answers. The model is then asked for the values of the reported paragraphs.

        The values are read from the text by rules where the wording leaves no doubt. The software always comes from the rules. With an LLM, the model's answer is used for the type, the power and the sample size where the rules give none, and for the alpha level, the effect size, its measure and the statistical test, where the rules only fill in what the model did not give. The sample size, alpha level, power and effect size are text columns: a paragraph that gives several values of one kind that cannot be told apart ('a power of .78 for Study 1, .75 for Study 2') gets all of them ('0.78, 0.75'), and `as.numeric()` gives the number of a single value. Without an LLM, a paragraph is parted into several power analyses when a later sentence names another type, gives the sample that was obtained, or announces a further analysis. A power analysis for which the sample size was derived is 'a-priori'. A power analysis for a sample size that was already fixed is a 'sensitivity' analysis, whether it reports the effect size that can be detected or the power for an assumed effect size. Only power for the effect size that the study itself observed is 'post-hoc', which is rarely useful. A statement that only gives a sample size and the power it provides cannot be classified, and the module asks the authors to state the type.

        In a paper with separate studies or experiments, the table names the study that each power analysis belongs to, from the headings of the paper, and the report names the studies in whose text no power analysis was found (`power_studies` and `power_studies_without` in the summary table). When no power analysis is found and the paper states that none was performed, the module reports that statement.

        Each power analysis gets its own light (column `light`), and the paper gets the most serious one. Red: a power analysis that is set out clearly (in the Method section, with a type the rules can read and at least two of its values; column `described` says 'clear' or 'brief') and does not state the alpha level, the power or the effect size, and a power analysis that is classified as post-hoc. Without an LLM only a missing alpha level is red, because a power or an effect size that the rules do not find is often stated in words they do not read. Yellow: a power or effect size that the rules alone did not find, a briefly described power analysis without one of the three values, a sample size that was not found or of which it is unclear whether it is the total or per group, an effect size without its measure, and a type that cannot be told. Green: none of these. A missing statistical test or software gives a recommendation and never changes the light. `complete` says whether the alpha level, the power and the effect size were all found.

        The module can miss power analyses, report text that is not a power analysis, or read a value wrongly. The LLM sees one paragraph at a time, not the rest of the paper.

        <validation>On 500 paragraphs from 7 collections of articles and preprints that were not used to build the module, weighted by how often such paragraphs occur: with an LLM (gpt-oss:120b), 94% of the reported paragraphs set out a power analysis (12 of 209 did not) and 97% of the power analyses were found (197 of 204); without an LLM, 90% and 88%. Whether a paragraph sets out a power analysis was judged by automated readers, with instructions that agreed with the coding of 60 paragraphs by one of the authors in 93%. In paragraphs with one power analysis, the rules were right in 401 of the 441 types they named (91%). The reading of the values was last checked on 106 reported paragraphs with one power analysis, from 600 papers that were not used to write the rules (psychology, neuroscience and sport science journals, and preprints). There the module with an LLM gave the same value as an automated reader for 80 of 100 types (80%), 54 of 57 alpha levels (95%), 89 of 91 power values (98%), 82 of 89 sample sizes (92%), 67 of 70 effect sizes (96%), 40 of 41 effect size measures (98%) and 19 of the 20 statistical tests that the paragraph names (95%), and named the same software in 64 of 66 paragraphs. Without an LLM the rules gave the same value for 70 types (70%), 53 alpha levels (93%), 78 power values (86%), 57 sample sizes (64%), 51 effect sizes (73%), 32 measures (78%) and 16 tests (80%); where the rules give no single value the module shows none, or all the values the paragraph gives, and they gave a value other than the reader's for 8 types, 1 power value, 3 sample sizes and 1 effect size. On the paragraphs that were used to write the rules these shares are higher (the sample size without an LLM: 73% instead of 64%), so only figures from unused papers are given here. In 75 papers with several studies, automated readers found no power analysis either in 109 of the 116 studies in whose text the module found none (94%).</validation>
    """,
    keywords=["method"],
    requires=["llm"],
    author=[
        "Lisa DeBruine <lisa.debruine@glasgow.ac.uk>",
        "Daniel Lakens <d.lakens@tue.nl>",
        "Cristian Mesquida <c.mesquida.caldentey@tue.nl>",
    ],
    params={
        "paper": "a paper object or paperlist object",
        "seed": "a seed for the LLM",
        "llm": "whether this check may use the language model (TRUE or FALSE). The default copies the global setting `llm_use()`; give TRUE or FALSE to set it for this check only. A check that this check starts itself gets the same value",
    },
)
def power(paper: Any, seed: Any = 8675309, llm: bool | None = None) -> dict[str, Any]:
    """Port of ``inst/modules/power.R::power()``."""
    from metacheck.llm import llm_model, llm_use
    from metacheck.module import _module_llm_set

    use_llm = llm_use() if llm is None else bool(_module_llm_set(llm))

    # find potential power analyses ----

    # paragraphs that may be about a power analysis, with the points that their wording gives them
    candidates = text_search(paper, wide_pattern(), return_="paragraph", perl=True)
    headers = [as_str(h) for h in candidates["header"].tolist()]
    texts = candidates["text"].tolist()
    candidates["points"] = pd.Series(
        [points(t, h) for t, h in zip(texts, headers, strict=True)], dtype="Int64"
    )
    # the caption or note of a table or figure never sets out a power analysis
    enough = _POINTS_ASK if use_llm else _POINTS_SURE
    potential_power = candidates.loc[
        [
            n >= enough and not is_caption(t, h)
            for t, h, n in zip(texts, headers, candidates["points"].tolist(), strict=True)
        ]
    ].reset_index(drop=True)
    n_potential = len(potential_power)

    llm_failed = False
    unchecked: pd.DataFrame | None = None  # paragraphs the LLM could not check, per paper (#475)
    # paragraphs that the model says are not about the study itself
    not_own: set[tuple[Any, str]] = set()
    report_text: list[str] = []

    if n_potential and use_llm:
        ## use LLM ----

        # First the model classifies each paragraph: whose study the power is about, and whether
        # the paragraph sets the power analysis out or only refers to it. The verdict follows from
        # its answers by rule. Then the values are read, only in the paragraphs that report a power
        # analysis.
        known, study = facts(paper, potential_power)
        potential_power["study"] = pd.Series(study, dtype="string")
        classified = classify(potential_power, known, seed)
        if classified is None:
            # no paragraph got an answer: the check is reported as failed
            llm_failed = True
            model, structured = llm_model(), True
            unchecked = _power_unchecked(potential_power, [True] * n_potential)
            table = apply_rules(potential_power.iloc[:0])
        else:
            model, structured = classified.model, classified.structured
            checked = classified.table
            checked["verdict"] = pd.Series(verdict(checked, _POINTS_SURE), dtype="string")
            other = checked["whose_study"].isin(["other_studies", "methods_or_example"])
            not_own = set(_keys(checked.loc[other]))
            reported = checked.loc[checked["verdict"].notna()].drop(columns="unanswered")
            table, not_read, values_structured = _read_values(reported.reset_index(drop=True), seed)
            structured = structured and values_structured
            # a paragraph whose values the model could not read is still reported, with what the
            # rules read, and counted as not checked
            unchecked = _add_up(_power_unchecked(checked, checked["unanswered"].tolist()), not_read)
        report_text = [
            "We searched for paragraphs whose wording suggests a power analysis, and used the LLM "
            f"model '{model}' to check {n_potential} paragraph{plural(n_potential)}: whether the "
            "paragraph sets out a power analysis of the study itself, and not one of other "
            "studies, an example, or a later reference to the power analysis. The values of each "
            "power analysis were read from the text by the model and by fixed rules."
        ]
        if not structured:
            report_text.append(
                "(The provider does not support structured outputs for this schema; used "
                "prompt-based extraction instead.)"
            )
    elif n_potential:
        ## use the rules alone ----
        table = rules_table(potential_power)
        table["read_by"] = pd.Series(["rules"] * len(table), dtype="string")
        report_text = [_NO_LLM_TEXT]
    else:
        table = potential_power

    # a statement that no power analysis was done ----
    # Only in a paper for which no power analysis is reported, and not in a paragraph that the
    # model says is about other studies or is teaching text.
    with_power = set(table["paper_id"].tolist())
    none_stated = candidates.loc[
        [
            not llm_failed
            and key[0] not in with_power
            and key not in not_own
            and _power_report.none_stated(key[1])
            for key in _keys(candidates)
        ]
    ]

    # generate report ----
    studies: dict[str, _power_report.Studies] = {}
    report: list[Any]
    if not len(table):
        ## no power detected ----
        if llm_failed:
            tl, summary_text = "na", _LLM_FAILED_TEXT
        elif len(none_stated):
            tl = "info"
            summary_text = (
                "No power analyses were detected. The manuscript states that no power analysis was "
                "performed."
            )
        else:
            tl, summary_text = "na", "No power analyses were detected."
        report = _nothing_report(none_stated, summary_text, use_llm)
        summary_table = per_paper_table(paper, power_n=0, power_complete=pd.NA).astype(
            {"power_n": "Int64", "power_complete": "Int64"}
        )
    else:
        ## power detected ----
        judged = _power_report.judge(table)
        table = table.drop(columns="read_by")
        table["described"] = pd.Series(
            ["clear" if j.clear else "brief" for j in judged], dtype="string"
        )
        table["light"] = pd.Series([j.light for j in judged], dtype="string")
        table["complete"] = pd.Series([j.complete for j in judged], dtype="boolean")
        table["power_id"] = pd.Series(range(1, len(table) + 1), dtype="Int64")
        if "study" not in table:
            table["study"] = pd.Series(studies_of(paper, table), dtype="string")
        # the most serious light of the power analyses
        lights = {j.light for j in judged}
        tl = next(light for light in ("red", "yellow", "green") if light in lights)
        summary_text = _power_report.summary(judged)
        summary_table = _summary_table(table)
        studies = _power_report.per_study(paper, table)
        before, after = _detected_report(table, judged, use_llm)
        # the studies without a power analysis, when there is one paper
        per_study = [_power_report.per_study_text(s) for s in studies.values()]
        report = [
            *report_text,
            *before,
            *([per_study[0]] if len(per_study) == 1 and per_study[0] else []),
            *after,
        ]

    # the number of separate studies, and of studies without a power analysis, in papers with
    # several studies and a reported power analysis
    ids = summary_table["paper_id"].tolist()
    summary_table["power_studies"] = pd.Series(
        [len(studies[i].named) if i in studies else None for i in ids], dtype="Int64"
    )
    summary_table["power_studies_without"] = pd.Series(
        [len(studies[i].without) if i in studies else None for i in ids], dtype="Int64"
    )
    # papers that say that no power analysis was done, and report none
    stated = set(none_stated["paper_id"].tolist())
    summary_table["power_none_stated"] = pd.Series([int(i in stated) for i in ids], dtype="Int64")

    # paragraphs the LLM could not check ----
    # Reported rather than dropped without a word (#475): a power analysis in such a paragraph is
    # not counted, so the counts above are too low. When every paragraph failed, the summary already
    # says the check failed. power_unchecked lets a corpus run find these papers and re-run them.
    if unchecked is not None:
        # an outer join: a paper whose every paragraph failed has no other row here
        summary_table = summary_table.merge(unchecked, on="paper_id", how="outer", sort=False)
        summary_table["power_unchecked"] = (
            summary_table["power_unchecked"].fillna(0).astype("Int64")
        )
        n_unchecked = int(unchecked["power_unchecked"].sum())
        if n_unchecked > 0 and not llm_failed:
            them = plural(n_unchecked, "it", "them")
            msg = (
                f"{n_unchecked} of {n_potential} paragraph{plural(n_potential)} could not be "
                f"checked by the LLM. A power analysis in {them} is only counted when the wording "
                "alone leaves no doubt, and then without its statistical test and effect size. "
                f"Re-run the check, or check {them} manually."
            )
            summary_text = f"{summary_text} {msg}"
            report = [msg, *report]
            if tl in ("green", "na"):
                tl = "yellow"

    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": {"power_n": 0, "power_unchecked": 0, "power_none_stated": 0},
        "traffic_light": tl,
        "report": report,
        "summary_text": summary_text,
    }
