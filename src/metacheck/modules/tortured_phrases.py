"""Tortured Phrases (port of ``inst/modules/tortured_phrases.R``)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pandas as pd

from metacheck._r.frames import count
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty
from metacheck.report import collapse_section, format_ref, scroll_table
from metacheck.text import text_search

# R's format_ref() (bibentry html style) of tortured_ref and pps_ref.
_TORTURED_REF = (
    "Cabanac G, Labbé C, Magazinov A (2021). "
    "&ldquo;Tortured phrases: A dubious writing style emerging in science. Evidence of critical "
    "issues affecting established journals.&rdquo; "
    '<a href="https://doi.org/10.48550/arXiv.2107.06751">doi:10.48550/arXiv.2107.06751</a>.'
)
_PPS_REF = (
    "Cabanac G, Labbé C, Magazinov A (2022). "
    "&ldquo;The 'Problematic Paper Screener' automatically selects suspect publications for "
    "post-publication (re)assessment.&rdquo; "
    '<a href="https://doi.org/10.48550/arXiv.2210.04895">doi:10.48550/arXiv.2210.04895</a>.'
)

_FAIL_SUMMARY = (
    "The 'tortured phrases' database could not be downloaded from the Problematic Paper "
    "Screener or from its backup, so the text was not checked."
)
_NONE_SUMMARY = "No sentences include words in the 'tortured phrases' database."
_ABOUT = (
    "The database lists odd replacements of established terms, such as 'preparation data' for "
    "'training data', which are typically produced by software that rewrites text to hide "
    "plagiarism."
)
_SNAPSHOT_SOURCE_MD = (
    "metacheck's [daily copy](https://github.com/scienceverse/snapshots) of the "
    "Problematic Paper Screener's list"
)
_FORMER_BACKUP_SOURCE_MD = (
    "its former [backup on GitHub](https://github.com/scienceverse/problematic-paper-screener-backup), "
    "as the Problematic Paper Screener could not be reached"
)


@module(
    title="Tortured Phrases",
    description=(
        "List all sentences that include words in the 'tortured phrases' database: odd "
        "replacements of established terms, such as 'preparation data' for 'training data' "
        "or 'counterfeit consciousness' for 'artificial intelligence'."
    ),
    details="""
        Tortured phrases are typically produced by software that rewrites text to hide plagiarism, and are a sign that a paper may come from a paper mill. The module searches the text of the paper, without the reference list, for the tortured phrases that the [Problematic Paper Screener](https://dbrech.irit.fr/pls/apex/f?p=9999:5::::::) (PPS) uses (see `pps_tortured()`). The list is downloaded the first time the module runs, from metacheck's [daily copy](https://github.com/scienceverse/snapshots) of the PPS's lists or, when that cannot be reached, from the PPS itself; a newer list is looked for once a day, and `pps_update()` gets it now.

        Phrases are matched as whole words within one sentence, in any letter case. Commas, slashes and brackets must be the same as in the phrase, so 'Material preparation, data collection' does not match 'preparation data'. A hyphen between the words of the phrase counts as a space ('pre-handling' matches 'pre handling'), but a phrase hyphenated to a word outside it does not match ('self-regulated learning' does not match 'regulated learning'). Some fingerprints combine phrases: they also require another phrase in the paper (AND, OR), or are not counted when another word is in the paper (NOT), such as 'surface highlights' when the paper mentions 'specular' highlights. These are applied to the whole paper.

        The PPS lists a paper when it has 5 or more different tortured phrases, or 1 or more 'obvious' ones. The PPS list does not say which phrases are obvious, and some phrases on the list are ordinary terms in some fields (such as 'feedback processing' and 'neural organization' in psychology and neuroscience). The module therefore gives a red light for 5 or more different phrases, a yellow light for 2 to 4, and a green light for 1, which is still listed in the table.

        <validation>The module was run on 10,076 papers: 4,724 published papers (BMC Oral Health, International Journal of Oral Science, Journal of Sports Science and Medicine, PLOS ONE and Frontiers in Psychology; PLOS ONE was read both from PDF and from publisher XML, with the same results) and 5,352 preprints (medRxiv, PsyArXiv, SocArXiv, EdArXiv, EcoEvoRxiv, MetaArXiv and SportRxiv). 128 papers had 1 phrase (green): all were ordinary terms in their field, such as 'feedback processing' or 'neural organization'. 3 papers had 2 phrases (yellow), of which 1 was likely real ('DDoS assault' and 'energy effectiveness', in a paper on wireless sensor networks) and 2 were ordinary uses ('Euclidean separation' with 'Mahalanobis separation'; 'discourse samples' with 'neural organization'). No paper had 5 or more (red). Before commas, hyphens and brackets were taken into account, 44 more papers had a phrase, all running across punctuation ('Material preparation, data collection'). The module took 0.03 to 0.05 seconds per paper. How many papers with tortured phrases the module finds has not yet been checked on papers flagged by the Problematic Paper Screener.</validation>
    """,
    keywords=["general"],
    requires=["network"],
    author=["Daniel Lakens <D.Lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object",
        "llm": (
            "whether this check may use the language model (TRUE or FALSE); the default "
            "copies the global setting `llm_use()`. This check calls no model itself, so "
            "the value has no effect yet"
        ),
    },
)
def tortured_phrases(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Port of ``inst/modules/tortured_phrases.R::tortured_phrases()``."""
    from metacheck.db import pps as pps_db

    # nothing to check in an empty paper or list: "na", not red or green
    if paper_is_empty(paper):
        return empty_input_result(paper)

    # table ----
    # the list is downloaded the first time it is needed
    try:
        pps = pps_db._pps_index()
    except Exception:
        return {
            "traffic_light": "fail",
            "summary_text": _FAIL_SUMMARY,
        }

    sentences = text_search(paper)
    hits = pps_db._pps_match(sentences, pps.terms, _lookup=pps.lookup)

    row_idx = [int(r) - 1 for r in hits["row"].tolist()]
    fp_idx = [int(i) - 1 for i in hits["fp_id"].tolist()]
    table = sentences.iloc[row_idx].reset_index(drop=True).copy()
    # the phrase as the sentence writes it ("DDoS assault", not "ddos assault")
    table["tortured_phrase"] = pd.Series(
        pps_db._pps_as_written(hits["term"].tolist(), table["text"].tolist()),
        dtype="string",
    )
    table["expected"] = pd.Series(
        pps.df["expected"].take(fp_idx).tolist(),
        dtype="string",
    )
    table["fingerprint"] = pd.Series(
        pps.df["fingerprint"].take(fp_idx).tolist(),
        dtype="string",
    )
    added = ["tortured_phrase", "expected", "fingerprint"]
    base_cols = [c for c in table.columns if c not in added]
    if "text" in base_cols:
        pos = base_cols.index("text") + 1
        cols = base_cols[:pos] + added + base_cols[pos:]
    else:
        cols = base_cols + added
    table = table.loc[:, cols]

    # summary_table ----
    # the number of different fingerprints, as the PPS counts them
    distinct_pf = table.loc[:, ["paper_id", "fingerprint"]].drop_duplicates()
    summary_table = count(distinct_pf, "paper_id", name="tortured_phrases")

    # traffic light ----
    n_max = int(summary_table["tortured_phrases"].max()) if len(summary_table) else 0
    # a single phrase is green: in 10,076 papers it was never a real case
    tl = "red" if n_max >= 5 else ("yellow" if n_max >= 2 else "green")

    # summary_text ----
    # sentences, not phrases: a sentence with two phrases is counted once
    n_fp = len(table.loc[:, ["fingerprint"]].drop_duplicates())
    n_sent = len(set(hits["row"].tolist()))
    found = (
        f"We found {n_sent:d} sentence{'' if n_sent == 1 else 's'} that "
        f"include{'s' if n_sent == 1 else ''} words in the 'tortured phrases' database."
    )
    summary_text = _NONE_SUMMARY if n_fp == 0 else found

    # report ----
    raw_date = pps.df.attrs.get("date")
    date_str = raw_date.isoformat() if isinstance(raw_date, dt.date) else str(raw_date)

    if n_fp == 0:
        report: Any = [
            "No sentences include words in the 'tortured phrases' database of the Problematic Paper Screener.",
            f"The database was downloaded on {date_str}.",
        ]
    else:
        contain = (
            f"{'This sentence contains' if n_sent == 1 else 'These sentences contain'} "
            f"{n_fp:d} {'' if n_fp == 1 else 'different '}phrase{'' if n_fp == 1 else 's'} "
            f"from the database{', no more than 1 per paper' if tl == 'green' and n_fp > 1 else ''}."
        )
        if tl == "red":
            tail = (
                "The Problematic Paper Screener lists papers with 5 or more such phrases as "
                "possibly problematic. Check whether the text was rewritten by such software, "
                "and use the established terms."
            )
        elif tl == "yellow":
            tail = (
                "Some phrases in the database are also ordinary terms in some fields. Check each "
                "sentence, and use the established term where the phrase replaces one."
            )
        else:
            tail = (
                "A single phrase is usually an ordinary use of the words, as some phrases in the "
                "database are ordinary terms in some fields. Check the sentence, and use the "
                "established term if the phrase replaces one."
            )
        report_text = f"{found} {contain} {_ABOUT} {tail}"

        source = str(pps.df.attrs.get("source") or "")
        if "/databases/pps/" in source:
            source_md = _SNAPSHOT_SOURCE_MD
        elif "problematic-paper-screener-backup" in source:
            source_md = _FORMER_BACKUP_SOURCE_MD
        else:
            source_md = "the Problematic Paper Screener"
        guidance = [
            "For the study that identified tortured phrases, see:",
            format_ref(_TORTURED_REF),
            "For the Problematic Paper Screener, which keeps the 'tortured phrases' database, see:",
            format_ref(_PPS_REF),
            f"The 'tortured phrases' database was downloaded on {date_str} from {source_md}. "
            "New tortured phrases can be reported on the "
            "[Fingerprints page of the Problematic Paper Screener](https://dbrech.irit.fr/pls/apex/f?p=9999:5::::::). "
            "Update the database with `pps_update()`.",
        ]

        report_table = table.loc[:, ["tortured_phrase", "expected", "text", "header"]].set_axis(
            ["Phrase in the Database", "Established Term", "Text", "Section Header"], axis=1
        )
        report = [
            report_text,
            scroll_table(report_table, maxchars=1000),
            collapse_section(guidance),
        ]

    # return list ----
    return {
        "table": table,
        "summary_table": summary_table,
        "na_replace": 0,
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
