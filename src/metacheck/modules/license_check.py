"""License Check: under which license the paper is published.

A pytacheck module (metacheck has no counterpart). It is a small cascade: bibr's
``info.license_spdx``, then its ``info.license_url`` and ``info.license`` text,
then the paper's sentences that name a Creative Commons license.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from metacheck.module import module
from metacheck.papers.model import Paper

# creativecommons.org/licenses/by-nc-sa/4.0, creativecommons.org/publicdomain/zero/1.0
_CC_URL = re.compile(
    r"creativecommons\.org/(?:licenses/(?P<kind>by(?:-(?:nc|sa|nd)){0,2})"
    r"|publicdomain/(?P<pd>zero|mark))/(?P<version>\d(?:\.\d)?)?",
    re.IGNORECASE,
)
# "CC BY 4.0", "CC-BY-NC-ND 4.0", "CC0 1.0", "Creative Commons Attribution 4.0"
_CC_NAME = re.compile(
    r"\bCC[- ]?(?P<kind>BY(?:[- ](?:NC|SA|ND)){0,2}|0(?![.,][0-9]))\b(?:[- ](?P<version>\d\.\d))?",
    re.IGNORECASE,
)
_CC_WORDS = re.compile(
    r"Creative Commons (?P<words>Attribution(?:(?:[- ]|, )(?:Non[- ]?Commercial|Share[- ]?Alike|"
    r"No[- ]?Deriv(?:atives|s)?)){0,2})(?: License)?(?:,? (?:version )?(?P<version>\d\.\d))?",
    re.IGNORECASE,
)
_WORD_CODES = (("commercial", "NC"), ("share", "SA"), ("deriv", "ND"))
_RESERVED = re.compile(r"all rights reserved", re.IGNORECASE)
# a sentence worth parsing for a license
_MENTION = re.compile(
    r"creative ?commons|\bCC[- \u2010-\u2015]?(?:BY|0)\b|all rights reserved", re.IGNORECASE
)
_DASH_NORM = re.compile(r"\s*[-\u2010-\u2015\u2212]+\s*")

# whether each sentence is about the license of the article itself, not of its
# data, a figure, a map, a questionnaire or its accepted manuscript
_LICENSE_OTHER = (
    r"\b(?:data(?! mining)|datasets?|codes?|scripts?|software|fig(?:ures?|s)?|images?|photo\w*|"
    r"map(?:s|ping)?|openstreetmap|stimuli|materials|questionnaires?|scales?|items|supplement\w*|"
    r"accepted manuscript|reprinted|reproduced|republished|redrawn|adapted|modified|igo)\b"
)
_LICENSE_ARTICLE = (
    r"(?<!\bin )(?<!\bfor )(?<!\bwith )(?<!\bciting )\bthis (?:is an? )?(?:open[- ]access )?"
    r"(?:article|paper|work|publication|preprint|manuscript)\b|"
    r"\b(?:the (?:article|paper)|this (?:document|contribution|review|report|chapter|letter|study)) is "
    r"(?:published|licen[cs]ed|distributed)\b|\barticle content\b|"
    r"\b(?:este|cet|dieser|dieses|questo) (?:\S+ ){0,3}(?:art[\u00edi]culo|artigo|article|artikel|articolo|werk)\b|"
    r"\bopen[- ]access article|\bre-?use (?:permitted|allowed)|"
    r"\bpermits (?:unrestricted )?use, (?:sharing, adaptation, )?distribution|"
    r"\bit is made available under\b"
)
_LICENSE_START = (
    r"^\W{0,3}(?:copyright\b|\u00a9|all rights reserved\b|the author\(s\) [0-9]{4}\b|open access\b|"
    r"licen[cs]e:|"
    r"(?:published|distributed|licen[cs]ed|available) under\b|"
    r"published (?:on|by) .{1,80}?\b(?:under|open access)\b|"
    r"(?:see|to view a copy of this licen[cs]e,? visit) https?://creativecommons|"
    r"weitere details zur lizenz\b)"
)
_RX_OTHER = re.compile(_LICENSE_OTHER, re.IGNORECASE | re.DOTALL)
_RX_START = re.compile(_LICENSE_START, re.IGNORECASE | re.DOTALL)
_RX_ARTICLE_FIRST = re.compile(
    rf"^(?:(?!{_LICENSE_OTHER}).)*?(?:{_LICENSE_ARTICLE})", re.IGNORECASE | re.DOTALL
)


def _license_of_article(sentence: str) -> bool:
    """Port of ``.license_of_article()``."""
    return bool(_RX_ARTICLE_FIRST.search(sentence)) or (
        bool(_RX_START.search(sentence)) and not bool(_RX_OTHER.search(sentence))
    )


#: licenses that let anyone reuse the paper, also commercially
OPEN = ("CC-BY", "CC-BY-SA", "CC0", "PDDL", "ODC-BY")


def _spdx(kind: str, version: str | None) -> str:
    kind = kind.upper().replace(" ", "-")
    base = "CC0" if kind in ("0", "ZERO") else f"CC-{kind}"
    return f"{base}-{version}" if version else base


def _from_text(text: str) -> str | None:
    """The SPDX ID of the Creative Commons license *text* names, if any."""
    s = _DASH_NORM.sub("-", text)
    m = _CC_URL.search(s)
    if m:
        if m["pd"]:
            return "CC0-1.0" if m["pd"].lower() == "zero" else "CC-PDM-1.0"
        return _spdx(m["kind"], m["version"])
    m = _CC_NAME.search(s)
    if m:
        return _spdx(m["kind"], m["version"])
    m = _CC_WORDS.search(s)
    if m:
        words = m["words"].lower()
        codes = [code for word, code in _WORD_CODES if word in words]
        return _spdx("-".join(["BY", *codes]), m["version"])
    if _RESERVED.search(s):
        return "all-rights-reserved"
    return None


def _kind(spdx: str | None) -> str | None:
    """``"open"``, ``"restricted"`` (non-commercial, no derivatives or all rights
    reserved) or ``"other"``."""
    if spdx is None:
        return None
    up = spdx.upper()
    if up == "ALL-RIGHTS-RESERVED" or re.search(r"-(NC|ND)\b", up):
        return "restricted"
    if any(up == o or up.startswith(o + "-") for o in OPEN) or up == "CC-PDM-1.0":
        return "open"
    return "other"


def _words(value: Any) -> str | None:
    """*value* with single spaces, or ``None`` when it has no words."""
    return " ".join(value.split()) if isinstance(value, str) and value.strip() else None


def _info(paper: Paper, field: str) -> str | None:
    info = paper.get("info")
    if not isinstance(info, pd.DataFrame) or field not in info.columns or not len(info):
        return None
    return _words(info[field].iloc[0])


def _paper_row(paper: Paper) -> dict[str, Any]:
    from metacheck.papers.tables import _own_info_matches
    from metacheck.text.search import text_search

    url, text = _info(paper, "license_url"), _info(paper, "license")
    spdx = _info(paper, "license_spdx")
    if spdx is None:
        spdx = next((f for f in (_from_text(c) for c in (url, text) if c) if f), None)
    found_by: str | None = "bibr"
    statement = text or url or spdx
    if spdx is None:
        # bibr 12.6 copyright_statement (e.g. "All rights reserved" or CC notice)
        cp = _info(paper, "copyright_statement")
        if cp:
            spdx = _from_text(cp)
            if spdx:
                statement = cp
    if spdx is None:
        # Hyperlinked Creative Commons badge / icon in the url table
        u = paper.get("url")
        if isinstance(u, pd.DataFrame) and "href" in u.columns:
            for href in u["href"].dropna().astype(str):
                cand = _from_text(href) if "creativecommons.org" in href.lower() else None
                if cand:
                    spdx = cand
                    url = url or href
                    found_by = "url"
                    statement = href
                    break
    if spdx is None:
        # cascade: bibr found no license, so look for one in the text
        found_by = statement = None
        sents = [
            s.replace("\u00a0", " ")
            for s in text_search(paper)["text"].dropna().astype(str).tolist()
        ]
        own = [s for s in sents if _MENTION.search(s) and _license_of_article(s)]
        got = [_from_text(s) for s in own]
        # a Creative Commons license before "all rights reserved"
        pick = next(
            (i for i, g in enumerate(got) if g not in (None, "all-rights-reserved")),
            next((i for i, g in enumerate(got) if g == "all-rights-reserved"), None),
        )
        if pick is not None:
            spdx = got[pick]
            found_by = "text"
            statement = own[pick]
        url = None
    if spdx is None:
        # The record bibr matched to the paper (Crossref, OpenAlex), last: a preprint can have
        # another license than the version of record, and even "all rights reserved" in the
        # document goes first.
        for match in _own_info_matches(paper):
            m_url, m_spdx = _words(match.get("license_url")), _words(match.get("license_spdx"))
            spdx = m_spdx or (_from_text(m_url) if m_url else None)
            if spdx:
                url, statement, found_by = m_url, m_url or spdx, "match"
                break
    if spdx == "all-rights-reserved":
        spdx = None
    return {
        "license": spdx,
        "license_kind": _kind(spdx) if spdx else ("restricted" if found_by else None),
        "license_url": url,
        "statement": statement,
        "found_by": found_by,
    }


@module(
    title="License",
    description="Check under which license the paper is published.",
    details="""
        Reads the license bibr extracted from the document (its SPDX identifier,
        link or statement) and, when there is none, looks for a Creative Commons
        license named in the text ("CC BY 4.0", a creativecommons.org link,
        "Creative Commons Attribution License"). An open license (CC BY, CC BY-SA,
        CC0) is green; a license that forbids commercial reuse or derivatives,
        or "all rights reserved", is yellow; no license found is na.

        Only when neither source identifies a license does the check use a record
        bibr matched to the paper. The paper and record must have the same valid
        DOI after normalization and the match score must be between 0.99 and 1
        inclusive. A matched license gets an informational light because the
        version of record may have a different license from the checked document.
        Both `table` and `summary_table` mark this source with `found_by = "match"`.
        The `open` column describes the license from the indicated source.
    """,
    keywords=["general"],
    author=["Jakub Werner <jakub@jakubwerner.com>"],
    params={
        "paper": "a paper object or paperlist object",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`. This check calls no model itself, so the value has no effect yet",
    },
)
def license_check(paper: Any, llm: bool | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Find the license of *paper* (a paper or paper list).

    ``table`` has one row per paper with a license: ``license`` (an SPDX
    identifier such as ``CC-BY-4.0``; missing for "all rights reserved"),
    ``license_kind`` (``"open"``, ``"restricted"`` or ``"other"``),
    ``license_url``, ``statement`` and ``found_by`` (``"bibr"``: the license
    bibr extracted; ``"url"``: a link in the paper; ``"text"``: a sentence of the
    paper; ``"match"``: the record bibr matched to the paper). The summary table
    has ``license``, ``open`` and ``found_by`` per paper. The traffic light is ``"na"``
    without a license, ``"green"`` for an open one, ``"info"`` for one that only
    the matched record gives, ``"yellow"`` otherwise, and ``"info"`` for several
    papers.
    """
    from metacheck._r.base import plural
    from metacheck.papers.model import PaperList

    papers = list(paper) if isinstance(paper, PaperList) else [paper]
    rows = [{**_paper_row(p), "paper_id": p.paper_id} for p in papers]
    cols = ["license", "license_kind", "license_url", "statement", "found_by", "paper_id"]
    every = pd.DataFrame(rows, columns=cols).astype("string")
    table = every.loc[every["found_by"].notna().to_numpy(dtype=bool)].reset_index(drop=True)
    summary_table = pd.DataFrame(
        {
            "paper_id": every["paper_id"],
            "license": every["license"],
            "open": pd.array(
                [None if k is pd.NA else k == "open" for k in every["license_kind"]],
                dtype="boolean",
            ),
            "found_by": every["found_by"],
        }
    )

    report: Any = ""
    if len(papers) > 1:
        tl = "info" if len(table) else "na"
        matched = summary_table["found_by"].eq("match").fillna(False)
        n_open = int((summary_table["open"].fillna(False) & ~matched).sum())
        n_matched, n_missing = int(matched.sum()), len(papers) - len(table)
        if n_matched:
            summary_text = (
                f"An open license was found in {n_open} of {len(papers)} papers. For {n_matched} "
                f"paper{plural(n_matched)}, only a matched record gives a license, which may differ "
                "from the document's license."
            )
            if n_missing:
                summary_text += f" No license was found for {n_missing} paper{plural(n_missing)}."
            report = summary_text
        else:
            summary_text = (
                f"{n_open} of {len(papers)} papers have an open license; "
                f"for {n_missing} we found no license of the paper that this check knows."
            )
    elif not len(table):
        tl, summary_text = "na", "We found no license of the paper that this check knows."
    else:
        row = table.iloc[0]
        name = row["license"] if row["license"] is not pd.NA else "All rights reserved"
        kind = row["license_kind"]
        if row["found_by"] == "match":
            tl = "info"
            summary_text = f"The matched record lists {name}. The checked document may have a different license."
        elif kind == "open":
            tl, summary_text = "green", f"The paper has an open license: {name}."
        elif kind == "restricted":
            tl = "yellow"
            summary_text = f"The paper's license restricts reuse: {name}."
            report = summary_text + (
                " A license with NC does not allow commercial reuse, one with ND does not "
                'allow sharing changed or translated versions, and "all rights reserved" '
                "allows little reuse without permission; consider CC BY, if you can choose "
                "the license."
            )
        else:
            tl, summary_text = (
                "yellow",
                f"This check does not know the paper's license ({name}), so look up whether it allows reuse.",
            )
        report = report or summary_text

    return {
        "table": table,
        "summary_table": summary_table,
        "traffic_light": tl,
        "summary_text": summary_text,
        "report": report,
    }
