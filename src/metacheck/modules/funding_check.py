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

import math
import re
from typing import Any

import numpy as np
import pandas as pd

from metacheck._values import is_missing
from metacheck.module import module
from metacheck.modules._empty import empty_input_result, paper_is_empty
from metacheck.modules._paper_type import notice_with_bibr

REFERENCES = (
    "Serghiou, S., Contopoulos-Ioannidis, D. G., Boyack, K. W., Riedel, N., Wallach, J. D., "
    "& Ioannidis, J. P. (2021). Assessment of transparency indicators across the biomedical "
    "literature: How open is open?. PLoS biology, 19(3), e3001107. "
    "doi: 10.1371/journal.pbio.3001107",
    "Serghiou S (2025). _rtransparent: Identifies indicators of transparency_. R package "
    "version 0.2.5, commit d0d5dfe4b6c4e519d54e341436d4263fb05d84be, "
    "<https://github.com/serghiou/rtransparent>.",
)

_FOUND_INTRO = "The following text about funding was detected:"
_FOUND_SUMMARY = "A funding statement was detected."
_NONE_REPORT = "No funding statement was detected. Consider adding one."
_NONE_SUMMARY = "No funding statement was detected."


def _funding_sentences(paper: Any) -> pd.DataFrame:
    """Keep a contributor named Grant from matching the detector's 'Grant X' heading."""
    from metacheck.papers.tables import paper_table
    from metacheck.text import text_search

    text: pd.DataFrame = text_search(paper)
    if "section_type" not in text:
        return text
    suspect = text["section_type"].isin(["title", "author_contributions"]) & text[
        "text"
    ].str.contains(r"\bGrant [A-Z]", na=False)
    if not suspect.any():
        return text
    authors = paper_table(paper, "author")
    if not {"paper_id", "given", "family"} <= set(authors):
        return text
    text = text.copy()
    for row in authors.itertuples():
        name = f"{row.given} {row.family}"
        if "Grant " not in name or any(
            is_missing(part) or not str(part).strip() for part in (row.given, row.family)
        ):
            continue
        for i, t in text.loc[suspect & (text["paper_id"] == row.paper_id), "text"].items():
            if name not in t:
                continue
            rest = re.sub(r"\bfunding\s+acquisition\b", "", t.replace(name, ""), flags=re.I)
            if not re.search(
                r"\b(fund|grant|financ|award|support|sponsor|scholarship|fellowship|contract)|\d{3}",
                rest,
                re.I,
            ):
                # Keep the position so neighbouring title lines still refer to the same rows.
                text.at[i, "text"] = ""
    return text


def _funding_table(sentences: pd.DataFrame, *, collapse: bool = True) -> pd.DataFrame:
    """``summarise(text = rtransparent_funding(text), .by = paper_id) |> filter(...)``
    (or ``reframe(..., collapse = FALSE)`` when *collapse* is false).

    Every paper's sentences view one shared column, so each detector pattern
    runs once over all papers (see :class:`metacheck.modules._funding._Article`).
    """
    from metacheck.modules._funding import (
        _Article,
        _strip_funding_acquisition,
        rtransparent_funding,
    )

    ids = sentences["paper_id"]
    codes, uniques = pd.factorize(ids, use_na_sentinel=False)
    order = codes.argsort(kind="stable")
    texts_col = sentences["text"].tolist()
    raw_texts: list[str | None] = [
        t if isinstance(t, str) else None for t in (texts_col[i] for i in order)
    ]
    stripped_texts = _strip_funding_acquisition(raw_texts)
    counts = np.bincount(codes, minlength=len(uniques)).tolist()
    cache: dict[Any, Any] = {}
    start = 0
    if collapse:
        found: list[str] = []
        for n in counts:
            art = _Article(
                stripped_texts,
                start,
                start + n,
                cache,
                originals=raw_texts,
                stripped=True,
            )
            found.append(rtransparent_funding(art, collapse=True))
            start += n
        table = pd.DataFrame(
            {
                "paper_id": pd.Series(list(uniques), dtype="string"),
                "text": pd.Series(found, dtype="string"),
            }
        )
    else:
        out_ids: list[Any] = []
        out_texts: list[str] = []
        for uid, n in zip(uniques, counts, strict=True):
            art = _Article(
                stripped_texts,
                start,
                start + n,
                cache,
                originals=raw_texts,
                stripped=True,
            )
            for s in rtransparent_funding(art, collapse=False):
                out_ids.append(uid)
                out_texts.append(s)
            start += n
        table = pd.DataFrame(
            {
                "paper_id": pd.Series(out_ids, dtype="string"),
                "text": pd.Series(out_texts, dtype="string"),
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

    # Enrich missing funder_doi from bibr's funding_match (funder_doi or ROR service_id)
    fm_doi: dict[tuple[str, Any], str] = {}
    if "funding_id" in f.columns:
        try:
            fm = paper_table(paper, "funding_match")
        except (TypeError, ValueError, KeyError):
            fm = None
        if (
            isinstance(fm, pd.DataFrame)
            and len(fm)
            and {"paper_id", "funding_id"} <= set(fm.columns)
        ):
            fm_fdois = fm["funder_doi"].tolist() if "funder_doi" in fm.columns else [None] * len(fm)
            fm_sids = fm["service_id"].tolist() if "service_id" in fm.columns else [None] * len(fm)
            for pid_m, fid_m, fd_m, sid_m in zip(
                fm["paper_id"].tolist(), fm["funding_id"].tolist(), fm_fdois, fm_sids, strict=True
            ):
                key = (str(pid_m), fid_m)
                if key in fm_doi:
                    continue
                if isinstance(fd_m, str) and fd_m.strip():
                    fm_doi[key] = fd_m.strip()
                elif isinstance(sid_m, str) and sid_m.strip():
                    fm_doi[key] = sid_m.strip()
        if fm_doi:
            dois = [
                d if isinstance(d, str) and d.strip() else fm_doi.get((str(pid_v), fid_v))
                for pid_v, fid_v, d in zip(
                    f["paper_id"].tolist(), f["funding_id"].tolist(), dois, strict=True
                )
            ]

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


def _funding_declared_statement(paper: Any) -> pd.DataFrame:
    """Port of ``R/mod-funding_check.R::.funding_declared_statement()``.

    The funding statement an article declares: one ``paper_id``/``text`` row per paper whose
    ``info`` table has a non-blank ``funding_statement`` (a paper read from a publisher's XML
    or converted by bibr).
    """
    from metacheck.papers.tables import paper_table

    empty = pd.DataFrame(
        {"paper_id": pd.Series([], dtype="string"), "text": pd.Series([], dtype="string")}
    )
    try:
        info = paper_table(paper, "info")
    except (TypeError, ValueError, KeyError):
        return empty
    if not isinstance(info, pd.DataFrame) or not {"paper_id", "funding_statement"} <= set(
        info.columns
    ):
        return empty
    pids = info["paper_id"].tolist()
    stmts = info["funding_statement"].tolist()
    out_pids: list[str] = []
    out_texts: list[str] = []
    for pid, stmt in zip(pids, stmts, strict=True):
        if not is_missing(stmt) and str(stmt).strip() != "":
            out_pids.append(str(pid))
            out_texts.append(str(stmt))
    if not out_pids:
        return empty
    return pd.DataFrame(
        {
            "paper_id": pd.Series(out_pids, dtype="string"),
            "text": pd.Series(out_texts, dtype="string"),
        }
    )


_MATCHED_COLS: tuple[tuple[str, Any], ...] = (
    ("paper_id", "string"),
    ("service", "string"),
    ("score", "Float64"),
    ("funder", "string"),
    ("funder_doi", "string"),
    ("award_ids", object),
)


def _funding_matched(paper: Any, wanted: set[str]) -> pd.DataFrame:
    """Port of ``.funding_matched()``: the funders in the record bibr matched to a paper.

    For the papers in *wanted*, which declare no funding themselves. Only the best matched record
    that names any funder counts. These funders are kept apart from the paper's own, because the
    record can describe a different version (#861).
    """
    from collections.abc import Mapping

    from metacheck.papers.tables import _own_info_matches, as_paper_list

    def words(*values: Any) -> str | None:
        """The first value with words, with single spaces."""
        return next((" ".join(v.split()) for v in values if isinstance(v, str) and v.strip()), None)

    rows: list[dict[str, Any]] = []
    for p in as_paper_list(paper):
        pid = str(p.paper_id)
        for match in _own_info_matches(p) if pid in wanted else ():
            entries = match.get("funder")
            found = []
            for entry in entries if isinstance(entries, list | tuple) else ():
                if not isinstance(entry, Mapping):
                    continue
                name = words(entry.get("name"), entry.get("funder"))
                if name is None:
                    continue
                awards = entry.get("award_ids") or entry.get("award") or []
                found.append(
                    {
                        "paper_id": pid,
                        "service": words(match.get("service")),
                        "score": match["score"],
                        "funder": name,
                        "funder_doi": words(entry.get("funder_doi"), entry.get("doi")),
                        "award_ids": [
                            str(a)
                            for a in ([awards] if isinstance(awards, str) else awards)
                            if isinstance(a, str | int) and str(a).strip()
                        ],
                    }
                )
            if found:
                rows.extend(found)
                break
    return pd.DataFrame({c: pd.Series([r[c] for r in rows], dtype=t) for c, t in _MATCHED_COLS})


def _funding_section_fallback(paper: Any, skip: set[str]) -> pd.DataFrame:
    """Fallback sentences from ``section.section_type == 'funding'`` for papers in neither text nor metadata."""
    from metacheck.papers.tables import paper_table

    empty = pd.DataFrame(
        {"paper_id": pd.Series([], dtype="string"), "text": pd.Series([], dtype="string")}
    )
    try:
        sec = paper_table(paper, "section")
    except (TypeError, ValueError, KeyError):
        return empty
    if (
        not isinstance(sec, pd.DataFrame)
        or not len(sec)
        or not {"paper_id", "section_id", "section_type"} <= set(sec.columns)
    ):
        return empty
    is_fund = (
        (sec["section_type"].astype("string").str.lower() == "funding")
        & (~sec["paper_id"].astype(str).isin(skip))
    ).fillna(False)
    fund_sec = sec.loc[is_fund.to_numpy(dtype=bool)]
    if not len(fund_sec):
        return empty
    try:
        tx = paper_table(paper, "text")
    except (TypeError, ValueError, KeyError):
        return empty
    if (
        not isinstance(tx, pd.DataFrame)
        or not len(tx)
        or not {"paper_id", "section_id", "text"} <= set(tx.columns)
    ):
        return empty
    sids_by_pid: dict[str, set[Any]] = {}
    for pid, sid in zip(
        fund_sec["paper_id"].tolist(), fund_sec["section_id"].tolist(), strict=True
    ):
        sids_by_pid.setdefault(str(pid), set()).add(sid)
    rows: list[tuple[str, str]] = []
    for pid, sids in sids_by_pid.items():
        mask = ((tx["paper_id"].astype(str) == pid) & tx["section_id"].isin(sids)).fillna(False)
        hit = tx.loc[mask.to_numpy(dtype=bool), "text"]
        parts = [str(t).strip() for t in hit.tolist() if isinstance(t, str) and t.strip()]
        if parts:
            rows.append((pid, " ".join(parts)))
    return pd.DataFrame(
        {
            "paper_id": pd.Series([r[0] for r in rows], dtype="string"),
            "text": pd.Series([r[1] for r in rows], dtype="string"),
        }
    )


_FUND_HEAD_PART = (
    r"(?:(?:declaration|statement|disclosure|sources?|roleofthe)of)?"
    r"(?:funding|financialsupport|financialdisclosures?|funders?|grantsupport)"
    r"(?:sources?|information|statements?|details|disclosures?|declarations?)?"
)
_OTHER_HEAD_PART = (
    r"(?:(?:declarations?|statements?|disclosures?)of)?"
    r"(?:conflicts?of(?:competing)?interests?|(?:competing|conflicting)interests?|"
    r"acknowledge?ments?|disclosures?|declarations?|authors?notes?|"
    r"authors?contributions?|dataavailability|openpractices|ethics|ethicalapproval)"
    r"(?:statements?)?"
)
_HEAD_PART = f"(?:{_FUND_HEAD_PART}|{_OTHER_HEAD_PART})"
_ONLY_FUND_RE = re.compile(f"^{_FUND_HEAD_PART}$")
_COMBINED_PARTS_RE = re.compile(f"^{_HEAD_PART}(?:and{_HEAD_PART})*$")
_HAS_FUND_RE = re.compile(_FUND_HEAD_PART)
_COMBINED_BODY_PATTERN = (
    r"\b(fund\w*|grants?|financed|financial(ly)?\s+support\w*|sponsor\w*|"
    r"awards?|awarded|fellowships?|scholarships?|stipends?)\b|"
    r"\bsupported\s+(in\s+part\s+)?(by|through|from)\b|"
    r"^\W*(none|nothing|n/?a|not applicable)\b[^.]{0,15}\.?$"
)


def _funding_section_statement(paper: Any) -> pd.DataFrame:
    """Port of ``R/mod-funding_check.R::.funding_section_statement()``.

    The statement of each paper with a section whose heading names funding (alone or with
    other statements such as "Conflict of Interest and Funding"): the heading and the
    section's first paragraph (``text``) and that paragraph alone (``body``), per section
    (``paper_id``, ``text``, ``body``). Headings are compared without spaces, as PDF reading
    often splits their letters (``"F U N D I N G"``).
    """
    from metacheck._r.regex import grepl
    from metacheck.papers.tables import paper_table

    none = pd.DataFrame(
        {
            "paper_id": pd.Series([], dtype="string"),
            "text": pd.Series([], dtype="string"),
            "body": pd.Series([], dtype="string"),
        }
    )
    try:
        sec = paper_table(paper, "section")
    except Exception:
        return none
    if (
        not isinstance(sec, pd.DataFrame)
        or not len(sec)
        or not {"header", "section_id"} <= set(sec.columns)
    ):
        return none

    headers = sec["header"].tolist()
    head_flat = ["" if is_missing(h) else re.sub(r"[^a-z]", "", str(h).lower()) for h in headers]
    only_fund = [_ONLY_FUND_RE.search(f) is not None for f in head_flat]
    combined = [
        (not of)
        and (_COMBINED_PARTS_RE.search(f) is not None)
        and (_HAS_FUND_RE.search(f) is not None)
        for of, f in zip(only_fund, head_flat, strict=True)
    ]
    keep = [i for i, (of, cb) in enumerate(zip(only_fund, combined, strict=True)) if of or cb]
    if not keep:
        return none

    tx = paper_table(paper, "text")
    tx_pid = tx["paper_id"].tolist()
    tx_sec = tx["section_id"].tolist()
    tx_text = tx["text"].tolist()
    tx_par = tx["paragraph_id"].tolist() if "paragraph_id" in tx.columns else None

    sec_pids = sec["paper_id"].tolist()
    sec_ids = sec["section_id"].tolist()

    out_pids: list[str] = []
    out_texts: list[str] = []
    out_bodies: list[str] = []
    for i in keep:
        pid = sec_pids[i]
        sid = sec_ids[i]
        sid_missing = is_missing(sid)
        rows = [
            j
            for j in range(len(tx))
            if tx_pid[j] == pid
            and (
                is_missing(tx_sec[j])
                if sid_missing
                else (not is_missing(tx_sec[j]) and tx_sec[j] == sid)
            )
        ]
        # the section's first paragraph only: the reading often lets the section
        # run on into a publisher's notice or an appendix (see coi_check)
        if tx_par is not None and rows:
            pars = [
                tx_par[j]
                for j in rows
                if not is_missing(tx_par[j])
                and not (isinstance(tx_par[j], float) and not math.isfinite(tx_par[j]))
            ]
            if pars:
                first_par = min(pars)
                rows = [j for j in rows if not is_missing(tx_par[j]) and tx_par[j] == first_par]
        body = " ".join(str(tx_text[j]) for j in rows if not is_missing(tx_text[j])).strip()
        if not body:
            continue
        if combined[i] and not grepl(_COMBINED_BODY_PATTERN, body, ignore_case=True, perl=True):
            continue
        head = "" if is_missing(headers[i]) else str(headers[i]).strip()
        out_pids.append(str(pid))
        out_texts.append(f"{head} {body}".strip())
        out_bodies.append(body)

    if not out_pids:
        return none
    return pd.DataFrame(
        {
            "paper_id": pd.Series(out_pids, dtype="string"),
            "text": pd.Series(out_texts, dtype="string"),
            "body": pd.Series(out_bodies, dtype="string"),
        }
    )


def _funding_overinclusive(paper: Any) -> pd.DataFrame:
    """Port of ``R/mod-funding_check.R::.funding_overinclusive()``.

    The looser search of ``overinclusive = TRUE``: the sentences with both a funding and a
    study term; when a paper has such sentences in a funding, annex or acknowledgment
    section, only those.
    """
    from metacheck.text import text_search

    found = text_search(
        text_search(paper, "|".join(PATTERN_FUND), perl=True),
        list(PATTERN_STUDY),
    )
    likely = found["section_type"].isin(LIKELY_SECTION).fillna(False).astype(bool)
    groups = found["paper_id"].astype(object).where(found["paper_id"].notna(), None)
    any_likely = likely.groupby(groups.tolist(), sort=False, dropna=False).transform("any")
    keep = (~any_likely.astype(bool)) | likely
    table = found.loc[keep.to_numpy(), ["paper_id", "text"]].reset_index(drop=True)
    return pd.DataFrame(table.astype({"paper_id": "string", "text": "string"}))


PATTERN_FUND = (
    "funder",
    "funded",
    "funding(?! acquisition)",
    "financed",
    "supported (in part |partly |partially |jointly |financially |generously )?(by|from|through)",
    "support (from|through)",
    # "the support of the city", not "in support of the hypothesis"; "support
    # for" only with the work or money ("support for MP was provided by a grant")
    "(?<!in )support of",
    "support (of|for) (this|the|our|the present|the current) (work|study|studies|research|project|manuscript|paper|article)",
    r"support for ([^.;]|\b[A-Z][.]){0,100}\b(funds?|funding|grants?|awards?|fellowships?|scholarships?|stipends?)\b",
    "financial(ly)? support",
    "(fellowship|scholarship|grant) support",
    "sponsored by",
)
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
                else f"<a href='{d}' target='_blank'>{d}</a>"
                if d.startswith(("http://", "https://"))
                else f"<a href='https://doi.org/{d}' target='_blank'>{d}</a>"
                for d in funders["funder_doi"].tolist()
            ],
            "Award numbers": [", ".join(a) for a in funders["award_ids"].tolist()],
        }
    )
    n = int(funders["funder"].nunique())
    return [
        f"{n} funder{plural(n)} named in the article's metadata or read from its text:",
        scroll_table(shown, maxrows=10),
    ]


@module(
    title="Funding Check",
    description="Identify and extract funding statements.",
    details="""
        The Funding Check module uses regular expressions to check sentences for words related to funding statements. It will return the sentences in which the funding statement was found.

        The funders an article declares, in a paper read from a publisher's XML or converted by bibr, count as a funding statement: each funder is listed with its DOI in the Crossref Funder Registry and its award numbers (`funders`; `summary_table$funder_n` and `award_n`).

        With `use_bibr = TRUE`, a paper without a funding declaration can also show funders from a record bibr matched to the paper. The paper and record must have the same valid DOI after normalization and the match score must be between 0.99 and 1 inclusive. These funders appear separately in `matched_funders` with the service and score. They have no effect on the funding counts or traffic light because the record can describe a different version.

        A notice about another article (a correction, an addendum, a retraction or an expression of concern, from the article type a publisher's XML declares) has no funding of its own: its light is "na", also when it contains funding text, since that text is about the article the notice concerns.

        A section whose heading names funding ("Funding", "Financial support", "Conflict of Interest and Funding") is a statement too, given with its heading: the words about funding are often only in the heading, above "None." or the name of a funder. Under a heading that also names another statement, the section counts only when its first paragraph names money or says that there is nothing to state. The funding statement a publisher's XML declares (`info$funding_statement`) is used when the search finds nothing. A list of author roles with "Funding acquisition" is not a funding statement.

        With `overinclusive = TRUE` the sentence search is looser: besides what the normal search finds, every sentence with a word for funding ("funded", "funding", "supported by", "financial support", ...) and a word for the work or the people ("study", "grant", "thank", ...) is returned; when a paper has such sentences in a funding, annex or acknowledgment section, only those of them are kept. The word "support" alone is not a word for funding. This gives more false positives, but is less likely to miss a statement. (Until version 0.5.1 this was the separate module `funding_check_oi`.)

        The function incorporates code from [rtransparent](https://github.com/serghiou/rtransparent), which is no longer maintained. For their validation, see [the paper](https://doi.org/10.1371/journal.pbio.3001107).
    """,
    keywords=["general"],
    author=["Daniel Lakens <d.lakens@tue.nl>"],
    params={
        "paper": "a paper object or paperlist object",
        "overinclusive": "use the looser search, which returns more text but is less likely to miss a statement",
        "use_bibr": "whether to show the funders of a matched record for papers without a declaration, and to treat a paper that bibr classifies as a notice (`corrigendum`, `erratum`, `retraction`) as one. The declared `info$funding_statement` is used whenever the text search finds nothing, with or without this option",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def funding_check(
    paper: Any,
    overinclusive: bool = False,
    use_bibr: bool = True,
    llm: bool | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    """Port of ``inst/modules/funding_check.R::funding_check()``.

    Runs the rtransparent funding detector
    (:func:`metacheck.modules._funding.rtransparent_funding`) on each paper's sentences
    (references excluded), or the looser search with *overinclusive* (always a superset of
    the normal search), adds funding-headed sections and declared funding statements, and
    adds the funders the article declares.
    """
    from metacheck._r.base import plural
    from metacheck._r.frames import bind_rows
    from metacheck.papers.tables import _paper_notice, paper_id
    from metacheck.report import scroll_table

    if paper_is_empty(paper):
        return empty_input_result(paper)
    sentences = _funding_sentences(paper)
    if overinclusive is True:
        # the looser search: every sentence with a funding and a study term, and
        # every sentence the normal search finds, so that the looser search never
        # finds less than the normal one (#719)
        normal = _funding_table(sentences.loc[:, ["paper_id", "text"]], collapse=False)
        table = bind_rows([_funding_overinclusive(paper), normal])
        keep = table["text"].notna() & (table["text"].str.len() > 0)
        table = (
            table.loc[keep.fillna(False).astype(bool).to_numpy()]
            .drop_duplicates()
            .reset_index(drop=True)
        )
    else:
        table = _funding_table(sentences.loc[:, ["paper_id", "text"]])

    # A section whose heading names funding is the statement, with its heading
    # (see _funding_section_statement()): the same text is given once.
    from_section = _funding_section_statement(paper)
    if len(from_section):

        def _flat(x: Any) -> str:
            return "" if is_missing(x) else re.sub(r"[^a-z0-9]", "", str(x).lower())

        tbl_pids = table["paper_id"].astype("string").tolist()
        tbl_texts = table["text"].astype("string").tolist()
        by_pid: dict[str, list[str]] = {}
        for pid, txt in zip(tbl_pids, tbl_texts, strict=True):
            if not is_missing(pid) and not is_missing(txt):
                by_pid.setdefault(str(pid), []).append(str(txt))

        is_new = [
            not (
                bool(all_found := _flat(" ".join(by_pid.get(str(pid), ()))))
                and _flat(body) in all_found
            )
            for pid, body in zip(
                from_section["paper_id"].astype("string").tolist(),
                from_section["body"].astype("string").tolist(),
                strict=True,
            )
        ]
        from_section = from_section.loc[is_new].reset_index(drop=True)

        sec_bodies_by_pid: dict[str, list[str]] = {}
        for pid, body in zip(
            from_section["paper_id"].astype("string").tolist(),
            from_section["body"].astype("string").tolist(),
            strict=True,
        ):
            sec_bodies_by_pid.setdefault(str(pid), []).append(_flat(body))

        in_section = [
            any(_flat(txt) in b for b in sec_bodies_by_pid.get(str(pid), ()))
            for pid, txt in zip(tbl_pids, tbl_texts, strict=True)
        ]
        kept = table.loc[[not x for x in in_section]].reset_index(drop=True)
        table = bind_rows([kept, from_section.loc[:, ["paper_id", "text"]]]).reset_index(drop=True)

    # The statement the article declares (info.funding_statement) wins over a search that
    # found nothing (#719).
    declared = _funding_declared_statement(paper)
    from_text = set(table["paper_id"].dropna().astype(str))
    only_meta = declared[~declared["paper_id"].isin(from_text)]
    if len(only_meta):
        table = bind_rows([table, only_meta]).reset_index(drop=True)

    # the funders the article declares (a paper read from a publisher's XML or converted
    # by bibr): they count as a funding statement
    funders = _funding_declared(paper)
    # bibr section_type == "funding" fallback when text search + metadata found nothing
    have_any = set(table["paper_id"].dropna().astype(str)) | set(funders["paper_id"].astype(str))
    sec_fb = _funding_section_fallback(paper, skip=have_any)
    if len(sec_fb):
        table = bind_rows([table, sec_fb]).reset_index(drop=True)

    ids = [str(i) for i in paper_id(paper)]
    in_text = from_text | set(sec_fb["paper_id"].dropna().astype(str))
    in_meta = set(funders["paper_id"].astype(str)) | set(declared["paper_id"].astype(str))
    fid = funders["paper_id"].astype(str).tolist()
    awards = funders["award_ids"].tolist()
    notice = _paper_notice(paper)
    if use_bibr:
        notice = notice_with_bibr(paper, notice)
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
            "funder_n": pd.Series(
                [
                    len({f for p, f in zip(fid, funders["funder"].tolist(), strict=True) if p == i})
                    for i in ids
                ],
                dtype=_INT64_DTYPE,
            ),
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
        report: Any = [
            _FOUND_INTRO,
            scroll_table(table_shown["text"].tolist(), maxchars=1000),
            *report_funders,
        ]
        summary_text = (
            _FOUND_SUMMARY
            if len(counted) == 1
            else f"A funding statement was detected in "
            f"{table_shown['paper_id'].nunique()} of {len(counted)} papers."
        )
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

    no_statement = {
        i
        for i, found, n in zip(ids, summary_table["funding_found"], is_notice, strict=True)
        if not found and not n
    }
    matched_funders = _funding_matched(paper, no_statement if use_bibr else set())
    if len(matched_funders):
        service = matched_funders["service"].fillna("Unknown")
        shown = pd.DataFrame(
            {
                "Paper": matched_funders["paper_id"],
                "Source": service.replace({"crossref": "Crossref", "openalex": "OpenAlex"}),
                "Funder": matched_funders["funder"],
            }
        )
        report = [
            *(report if isinstance(report, list) else [report]),
            "These funders come from a matched record that may describe a different version of the "
            "paper. They do not count as a funding declaration in the checked document.",
            scroll_table(shown, maxrows=10, escape=True),
        ]

    return {
        "table": table,
        # the funders the article declares: paper_id, funder, funder_doi (its DOI in the
        # Crossref Funder Registry) and award_ids
        "funders": funders,
        "matched_funders": matched_funders,
        "summary_table": summary_table,
        "na_replace": {"funding_found": False},
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
