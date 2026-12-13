"""Funding Check (port of ``inst/modules/funding_check.R``).

The rtransparent helpers the module embeds live in
:mod:`metacheck.modules._funding`.

References (R ``@references``):

* Serghiou, S., Contopoulos-Ioannidis, D. G., Boyack, K. W., Riedel, N.,
  Wallach, J. D., & Ioannidis, J. P. (2021). Assessment of transparency
  indicators across the biomedical literature: How open is open?. PLoS
  biology, 19(3), e3001107. doi: 10.1371/journal.pbio.3001107
* Serghiou S (2025). *rtransparent: Identifies indicators of transparency*.
  R package version 0.2.5, commit d0d5dfe4b6c4e519d54e341436d4263fb05d84be,
  <https://github.com/serghiou/rtransparent>.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty

REFERENCES = (
    "Serghiou, S., Contopoulos-Ioannidis, D. G., Boyack, K. W., Riedel, N., Wallach, J. D., "
    "& Ioannidis, J. P. (2021). Assessment of transparency indicators across the biomedical "
    "literature: How open is open?. PLoS biology, 19(3), e3001107. "
    "doi: 10.1371/journal.pbio.3001107",
    "Serghiou S (2025). _rtransparent: Identifies indicators of transparency_. R package "
    "version 0.2.5, commit d0d5dfe4b6c4e519d54e341436d4263fb05d84be, "
    "<https://github.com/serghiou/rtransparent>.",
)

_FOUND_INTRO = "The following funding statement was detected:"
_FOUND_SUMMARY = "A funding statement was detected."
_NONE_REPORT = "No funding statement was detected. Consider adding one."
_NONE_SUMMARY = "No funding statement was detected."


def _funding_table(sentences: pd.DataFrame) -> pd.DataFrame:
    """``summarise(text = rtransparent_funding(text), .by = paper_id) |> filter(...)``.

    Every paper's sentences view one shared column, so each detector pattern
    runs once over all papers (see :class:`metacheck.modules._funding._Article`).
    """
    from metacheck.modules._funding import _Article, rtransparent_funding

    ids = sentences["paper_id"]
    codes, uniques = pd.factorize(ids, use_na_sentinel=False)
    order = codes.argsort(kind="stable")
    texts_col = sentences["text"].tolist()
    texts: list[str | None] = [
        t if isinstance(t, str) else None for t in (texts_col[i] for i in order)
    ]
    counts = np.bincount(codes, minlength=len(uniques)).tolist()
    cache: dict[Any, Any] = {}
    start = 0
    found: list[str] = []
    for n in counts:
        found.append(rtransparent_funding(_Article(texts, start, start + n, cache)))
        start += n
    table = pd.DataFrame(
        {
            "paper_id": pd.Series(list(uniques), dtype="string"),
            "text": pd.Series(found, dtype="string"),
        }
    )
    keep = table["text"].notna() & (table["text"].str.len() > 0)
    return table.loc[keep.fillna(False).astype(bool).to_numpy()].reset_index(drop=True)


def _funding_declared(paper: Any) -> pd.DataFrame:
    """Port of ``inst/modules/funding_check.R::.funding_declared()``: the funders a paper declares.

    The rows of the paper's ``funding`` table that name a funder (``paper_id``, ``funder``,
    ``funder_doi`` and ``award_ids``, a list of strings per row). A paper read from Grobid's
    TEI has no such table.
    """
    from metacheck.papers.tables import paper_table

    cols = {
        "paper_id": pd.Series([], dtype="string"),
        "funder": pd.Series([], dtype="string"),
        "funder_doi": pd.Series([], dtype="string"),
        "award_ids": pd.Series([], dtype=object),
    }
    try:
        f = paper_table(paper, "funding")
    except (TypeError, ValueError, KeyError):
        return pd.DataFrame(cols)
    if (
        not isinstance(f, pd.DataFrame)
        or not len(f)
        or not {"paper_id", "funder"} <= set(f.columns)
    ):
        return pd.DataFrame(cols)
    keep = [isinstance(v, str) and v != "" for v in f["funder"].tolist()]
    f = f.loc[keep]
    if not len(f):
        return pd.DataFrame(cols)
    n = len(f)
    dois = f["funder_doi"].tolist() if "funder_doi" in f.columns else [None] * n
    awards = f["award_ids"].tolist() if "award_ids" in f.columns else [[]] * n

    def _ids(a: Any) -> list[str]:
        if a is None or isinstance(a, float):
            return []
        vals = [a] if isinstance(a, str) else list(a)
        return [str(v) for v in vals if isinstance(v, str | int) and str(v) != ""]

    return pd.DataFrame(
        {
            "paper_id": pd.Series([str(p) for p in f["paper_id"]], dtype="string"),
            "funder": pd.Series(f["funder"].tolist(), dtype="string"),
            "funder_doi": pd.Series(
                [d if isinstance(d, str) else None for d in dois], dtype="string"
            ),
            "award_ids": pd.Series([_ids(a) for a in awards], dtype=object),
        }
    )


def _funding_overinclusive(paper: Any) -> pd.DataFrame:
    """Port of ``inst/modules/funding_check.R::.funding_overinclusive()``.

    The looser search of ``overinclusive = TRUE``: the sentences with both a funding and a
    study term; when a paper has such sentences in a funding, annex or acknowledgment
    section, only those.
    """
    from metacheck.text import text_search

    found = text_search(text_search(paper, list(PATTERN_FUND)), list(PATTERN_STUDY))
    likely = found["section_type"].isin(LIKELY_SECTION).fillna(False).astype(bool)
    groups = found["paper_id"].astype(object).where(found["paper_id"].notna(), None)
    any_likely = likely.groupby(groups.tolist(), sort=False, dropna=False).transform("any")
    keep = (~any_likely.astype(bool)) | likely
    table = found.loc[keep.to_numpy(), ["paper_id", "text"]].reset_index(drop=True)
    return pd.DataFrame(table.astype({"paper_id": "string", "text": "string"}))


PATTERN_FUND = ("funder", "funded", "funding", "financed", "support")
PATTERN_STUDY = (
    "work",
    "study",
    "studies",
    "research",
    "manuscript",
    "collaboration",
    "paper",
    "article",
    "project",
    "program",
    "grant",
    "award",
    "fellowship",
    "scholarship",
    "stipend",
    # other common words
    "none",
    "author",
    "declare",
    "thank",
    "acknowledge",
)
# if more than 1 per ID, favour those in specific sections; metacheck's section type is
# "acknowledgment": with only the British spelling, acknowledgment sections were not
# favoured (U105, fixed upstream)
LIKELY_SECTION = ("funding", "annex", "acknowledgement", "acknowledgment")


def _funders_block(funders: pd.DataFrame) -> list[Any]:
    from metacheck._r.base import plural
    from metacheck.report import scroll_table

    shown = pd.DataFrame(
        {
            "Funder": funders["funder"].tolist(),
            "Funder Registry": [
                ""
                if not isinstance(d, str)
                else f"<a href='https://doi.org/{d}' target='_blank'>{d}</a>"
                for d in funders["funder_doi"].tolist()
            ],
            "Award numbers": [", ".join(a) for a in funders["award_ids"].tolist()],
        }
    )
    n = len(funders)
    return [f"The article's metadata names {n} funder{plural(n)}:", scroll_table(shown, maxrows=10)]


@module(
    title="Funding Check",
    description="Identify and extract funding statements.",
    details="""
        The Funding Check module uses regular expressions to check sentences for words related to funding statements. It will return the sentences in which the funding statement was found.

        The funders an article declares, in a paper read from a publisher's XML or converted by bibr, count as a funding statement: each funder is listed with its DOI in the Crossref Funder Registry and its award numbers (`funders`; `summary_table$funder_n` and `award_n`).

        A notice about another article (a correction, an addendum, a retraction or an expression of concern, from the article type a publisher's XML declares) has no funding of its own: its light is "na", also when it contains funding text, since that text is about the article the notice concerns.

        With `overinclusive = TRUE` the sentence search is looser: every sentence with a word for funding ("funded", "support", ...) and a word for the work or the people ("study", "grant", "thank", ...) is returned; when a paper has such sentences in a funding, annex or acknowledgment section, only those are kept. This gives more false positives, but is less likely to miss a statement. (Until version 0.5.1 this was the separate module `funding_check_oi`.)

        The function incorporates code from [rtransparent](https://github.com/serghiou/rtransparent), which is no longer maintained. For their validation, see [the paper](https://doi.org/10.1371/journal.pbio.3001107).
    """,
    keywords=["general"],
    author=["Daniel Lakens <d.lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object",
        "overinclusive": "use the looser search, which returns more text but is less likely to miss a statement",
    },
)
def funding_check(paper: Any, overinclusive: bool = False) -> dict[str, Any]:
    """Port of ``inst/modules/funding_check.R::funding_check()``.

    Runs the rtransparent funding detector
    (:func:`metacheck.modules._funding.rtransparent_funding`) on each paper's sentences
    (references excluded), or the looser search with *overinclusive*, and adds the funders
    the article declares.
    """
    from metacheck._r.base import plural
    from metacheck.modules._statements import with_bibr_statements
    from metacheck.papers.tables import _paper_notice, paper_id
    from metacheck.report import scroll_table
    from metacheck.text import text_search

    if paper_is_empty(paper):
        return empty_input_result(paper)
    if overinclusive is True:
        # the looser search: every sentence with a funding and a study term
        table = _funding_overinclusive(paper)
    else:
        sentences = text_search(paper)
        table = _funding_table(sentences.loc[:, ["paper_id", "text"]])
    in_text = set(table["paper_id"].dropna().astype(str))
    # the funders the article declares (a paper read from a publisher's XML or converted
    # by bibr): they count as a funding statement
    funders = _funding_declared(paper)
    # D84: a paper the expressions found nothing in and that declares no funders gets
    # bibr's statement, which is declared metadata, not text the search found
    table = with_bibr_statements(
        table, paper, "funding_statement", skip=set(funders["paper_id"].astype(str))
    )
    from_bibr = set(table["paper_id"].dropna().astype(str)) - in_text

    ids = [str(i) for i in paper_id(paper)]
    in_meta = set(funders["paper_id"].astype(str)) | from_bibr
    fid = funders["paper_id"].astype(str).tolist()
    awards = funders["award_ids"].tolist()
    notice = _paper_notice(paper)
    from metacheck._dtypes import BOOL as _BOOL_DTYPE
    from metacheck._dtypes import INT64 as _INT64_DTYPE
    from metacheck._dtypes import STRING as _STRING_DTYPE

    summary_table = pd.DataFrame(
        {
            "paper_id": pd.Series(ids, dtype=_STRING_DTYPE),
            "funding_found": pd.Series(
                [i in in_text or i in in_meta for i in ids], dtype=_BOOL_DTYPE
            ),
            # where the answer is from: the sentence found ("text"), the funders the
            # article declares ("metadata"), or "both"; NA when neither
            "funding_source": pd.Series(
                [
                    "both"
                    if i in in_text and i in in_meta
                    else "metadata"
                    if i in in_meta
                    else "text"
                    if i in in_text
                    else None
                    for i in ids
                ],
                dtype=_STRING_DTYPE,
            ),
            "funder_n": pd.Series([fid.count(i) for i in ids], dtype=_INT64_DTYPE),
            "award_n": pd.Series(
                [sum(len(a) for p, a in zip(fid, awards, strict=True) if p == i) for i in ids],
                dtype=_INT64_DTYPE,
            ),
            "notice": pd.Series([notice.get(i) for i in ids], dtype=_STRING_DTYPE),
        }
    )

    # A notice about another article (a correction, a retraction) reports no study, so it has
    # no funding of its own: "na" without a statement, and "na" with funding text too, as that
    # text is the funding of the article the notice is about. In a list each paper is a notice
    # or not: the light and the report are those of the papers that are not notices, and "na"
    # when every paper is one.
    is_notice = [notice.get(i) is not None for i in ids]
    all_notice = all(is_notice)
    counted = set(ids) if all_notice else {i for i, n in zip(ids, is_notice, strict=True) if not n}
    table_shown = table[table["paper_id"].astype(str).isin(counted)]
    funders_shown = funders[funders["paper_id"].astype(str).isin(counted)]

    tl = "green" if len(table_shown) or len(funders_shown) else "red"
    report_funders = _funders_block(funders_shown) if len(funders_shown) else []
    if len(table_shown):
        report: Any = [_FOUND_INTRO, scroll_table(table_shown["text"].tolist()), *report_funders]
        summary_text = _FOUND_SUMMARY
    elif len(funders_shown):
        report = [
            "No funding statement was detected in the text, but the article's metadata names its funders.",
            *report_funders,
        ]
        summary_text = "The article's metadata names its funders; no funding statement was detected in the text."
    else:
        report = _NONE_REPORT
        summary_text = _NONE_SUMMARY
    if all_notice:
        kind = notice.get(ids[0]) if ids else None
        if tl == "red":
            summary_text = (
                f"No funding statement was detected; this is {kind}, where none is expected."
                if len(ids) == 1
                else f"No funding statement was detected; all {len(ids)} papers are notices "
                "about another article, where none is expected."
            )
            report = summary_text
        else:
            summary_text = (
                f"This is {kind}: the funding it names is that of the article it is about, "
                "so it is not checked."
                if len(ids) == 1
                else f"All {len(ids)} papers are notices about another article: the funding they "
                "name is that of the articles they are about, so it is not checked."
            )
            report = [summary_text, *(report if isinstance(report, list) else [report])]
        tl = "na"
    elif any(is_notice):
        k = sum(is_notice)
        notices = ", ".join(i for i, n in zip(ids, is_notice, strict=True) if n)
        report = [
            *(report if isinstance(report, list) else [report]),
            f"Not counted: {k} paper{plural(k)} {plural(k, 'is', 'are')} a notice about another "
            f"article (a correction, a retraction), where no funding statement is expected ({notices}).",
        ]

    return {
        "table": table,
        # the funders the article declares: paper_id, funder, funder_doi (its DOI in the
        # Crossref Funder Registry) and award_ids
        "funders": funders,
        "summary_table": summary_table,
        "na_replace": {"funding_found": False},
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
