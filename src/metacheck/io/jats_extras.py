"""Publisher XML: what a JATS file declares beyond the text.

Port of ``R/import-jats-extras.R`` (metacheck 0.5.2). bibr export schema 12.6 has room
for what a publisher's XML declares and a PDF does not print in a form a parser can
rely on: dates, copyright, counts, statements, subject terms (open-science badges,
assessment terms), related articles, editors and reviewers, supplementary files,
peer reviews, funders with their registry DOIs, CRediT roles, ROR IDs, figure text
alternatives, table header rows, data citations and declared section types.
:func:`_jats_extras` reads them from the JATS document; :func:`_jats_apply_extras`
adds them to the paper :func:`metacheck.io.grobid_bibr12._grobid_to_bibr12` made from
the TEI translation (see :mod:`metacheck.io.jats`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from metacheck._r import gregexpr_all, grepl, gsub, regexec, regextract, sub, trimws
from metacheck.io.jats import (
    _IN_SUPP,
    _OWN,
    Ids,
    _all,
    _attr,
    _copy,
    _first,
    _jats_aff_text,
    _jats_head,
    _jats_href,
    _jats_inline,
    _jats_is_author,
    _jats_paragraphs,
    _jats_table_grid,
    _mathml_relation,
    _name,
    _remove_all,
    _tei_markup_text,
    _tei_squish,
    _text,
)

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__: list[str] = []


def _jats_iso_date(node: Any) -> str | None:
    """Port of ``.jats_iso_date()``: a JATS date element as ISO 8601 (YYYY, YYYY-MM, YYYY-MM-DD)."""
    if node is None:
        return None

    def get(x: str) -> str | None:
        n = _first(node, "./" + x)
        return None if n is None else str(trimws(_text(n)))

    y = get("year")
    if y is None or not grepl("^[0-9]{4}$", y):
        iso = _attr(node, "iso-8601-date")
        if iso is not None:
            hit = regextract("^[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?", iso)
            if hit is not None:
                return str(hit)
        return None
    mo = _as_int(get("month"))
    da = _as_int(get("day"))
    if mo is None or mo < 1 or mo > 12:
        return y
    if da is None or da < 1 or da > 31:
        return f"{y}-{mo:02d}"
    return f"{y}-{mo:02d}-{da:02d}"


def _as_int(x: str | None) -> int | None:
    from metacheck.io.jats import _r_int

    return _r_int(x)


def _bibr12_doi1(x: str | None) -> str | None:
    from metacheck.io.bibr12 import _bibr12_doi

    return _bibr12_doi([x])[0]


def _jats_find_doi(x: Sequence[str | None]) -> str | None:
    """Port of ``.jats_find_doi()``: a DOI anywhere in the strings, bare and lowercase."""
    for s in x:
        if s is None:
            continue
        hit = regextract('10\\.[0-9]{4,9}/[^[:space:]"<>]+', s)
        if hit is not None:
            return _bibr12_doi1(str(sub("[.,;)]+$", "", hit)))
    return None


def _jats_extra_statement(title: str | None) -> str | None:
    """Port of ``.jats_extra_statement()``: "significance", "ai", "open_practices" or ``None``."""
    if title is None:
        return None
    t = _tei_squish(str(gsub("[[:punct:]]+$", "", title))).lower()
    if not t:
        return None
    if grepl(
        "^(statement of (relevance|significance)|(public )?significance statement|"
        "(author )?impact statement|translational (relevance|significance))$",
        t,
    ):
        return "significance"
    if grepl(
        "^((use of )?(generative )?(ai|artificial intelligence)( statement| disclosure| use)?|"
        "declaration of (generative )?ai.*|generative ai statement|"
        "statement on (the use of )?(generative )?ai)$",
        t,
    ):
        return "ai"
    if grepl(
        "^(open (science )?practices( statement)?|transparency and openness( promotion)?|"
        "research transparency statement)$",
        t,
    ):
        return "open_practices"
    return None


_SEC_TYPES = {
    "intro": "intro", "introduction": "intro", "background": "intro",
    "methods": "method", "method": "method", "materials": "method",
    "materials-methods": "method", "subjects": "method", "cases": "method",
    "results": "results", "discussion": "discussion", "conclusions": "discussion",
    "conclusion": "discussion", "data-availability": "data_availability",
    "coi-statement": "coi", "author-contributions": "author_contributions",
    "financial-disclosure": "funding", "funding": "funding",
    "ethics-statement": "ethics", "acknowledgments": "acknowledgment",
    "supplementary-material": "appendix", "appendix": "appendix",
}  # fmt: skip


def _jats_sec_type(sec_type: str | None) -> str | None:
    """Port of ``.jats_sec_type()``: a JATS section type as metacheck's section type."""
    parts = [t.lower() for t in re.split(r"[|\s]+", sec_type or "") if t]
    for t in parts:
        if t in _SEC_TYPES:
            return _SEC_TYPES[t]  # "results|discussion" is a results section
    return None


def _basename(x: str) -> str:
    """R ``basename()``: trailing slashes are not part of the name."""
    return os.path.basename(x.rstrip("/"))


def _http(x: str | None) -> str | None:
    return x if x is not None and grepl("^https?://", x) else None


_RELATIONS = {
    "corrected-article": "corrects",
    "retracted-article": "retracts",
    "preprint": "preprint",
    "companion": "companion",
    "commentary-article": "comments_on",
    "commentary": "comments_on",
    "article-commented-on": "comments_on",
    "reply-to": "replies_to",
    "in-reply-to": "replies_to",
    "peer-review-report": "peer_review",
    "peer-reviewed-article": "peer_review",
    "object-of-concern": "expression_of_concern_for",
}
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
)}  # fmt: skip
_MONTHS_FULL = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1
)}  # fmt: skip


def _letter_date(d: str | None) -> str | None:
    """``format(as.Date(d, format = "%d %b %Y"), "%Y-%m-%d")`` (a month's name in full or short)."""
    import datetime

    if d is None:
        return None
    m = re.match(r"\s*(\d{1,2})\s*([A-Za-z]+)\s*(\d{4})", d)
    if m is None:
        return None
    word = m.group(2).lower()
    mo = _MONTHS_FULL.get(word) or _MONTHS.get(word)
    if mo is None:
        return None
    try:
        return datetime.date(int(m.group(3)), mo, int(m.group(1))).isoformat()
    except ValueError:
        return None


def _jats_extras(art: Any, ids: Ids) -> dict[str, Any]:
    """Port of ``.jats_extras()``: read what a JATS article declares beyond its text."""
    own = _OWN
    front = _first(art, "./front")
    meta = _first(front, "./article-meta")

    def m1(node: Any, xpath: str) -> str | None:
        n = _first(node, xpath)
        if n is None:
            return None
        x = _tei_squish(_text(n))
        return x if x else None

    def int1(node: Any, xpath: str) -> int | None:
        n = _first(node, xpath)
        if n is None:
            return None
        v = _attr(n, "count")
        if v is None:
            v = _text(n)
        return _as_int(re.sub(r"[^0-9]", "", v))

    def text_of(node: Any, drop: str = "./title | ./label | ./caption/title") -> str:
        tmp = _copy(node)
        _remove_all(_all(tmp, drop))
        ps = [p for k in tmp if _is_el(k) for p in _jats_paragraphs(k, ids)]
        if not ps:
            ps = ["<p>" + _tei_squish(_jats_inline(tmp, ids)) + "</p>"]
        txt = [_tei_markup_text(p) for p in ps]
        return " ".join(t for t in txt if t)

    def na_empty(x: str | None) -> str | None:
        return x if x else None

    # metadata ----
    dates = _all(meta, "./history/date")
    dtype = [(_attr(d, "date-type") or "").lower() or None for d in dates]

    def date_of(types: Sequence[str]) -> str | None:
        d = [x for x, t in zip(dates, dtype, strict=True) if t in types]
        return _jats_iso_date(d[-1]) if d else None

    counts = _first(meta, "./counts")
    at = _attr(art, "article-type")
    md: dict[str, Any] = {
        "article_type": na_empty(at.lower() if at is not None else None),
        "received_date": date_of(["received"]),
        "revised_date": date_of(["rev-recd", "revised"]),
        "accepted_date": date_of(["accepted"]),
        "copyright_statement": m1(meta, "./permissions/copyright-statement"),
        "copyright_holder": m1(meta, "./permissions/copyright-holder"),
        "copyright_year": _as_int(m1(meta, "./permissions/copyright-year")),
        "word_count": None if counts is None else int1(counts, "./word-count"),
        "figure_count": None if counts is None else int1(counts, "./fig-count"),
        "table_count": None if counts is None else int1(counts, "./table-count"),
        "ref_count": None if counts is None else int1(counts, "./ref-count"),
        "page_count": None if counts is None else int1(counts, "./page-count"),
        "significance_statement": None,
        "ai_statement": None,
        "open_practices_statement": None,
    }
    # statements by their heading: sections, notes, footnotes, boxed text, named fields
    for h in _all(art, "(//sec | //notes | //fn | //boxed-text)" + own):
        type_ = _jats_extra_statement(m1(h, "./title | ./label | ./caption/title | ./caption/p[1]"))
        if type_ is None:
            continue
        key = type_ + "_statement"
        if md[key] is not None:
            continue
        txt = text_of(h, "./title | ./label | ./caption")
        if txt:
            md[key] = txt
    for cm in _all(meta, ".//custom-meta"):
        type_ = _jats_extra_statement(m1(cm, "./meta-name"))
        if type_ is not None and md[type_ + "_statement"] is None:
            md[type_ + "_statement"] = m1(cm, "./meta-value")

    # subject terms ----
    subj: list[dict[str, Any]] = []

    def add_subj(scheme: str, term: str | None, code: str | None = None) -> None:
        if term:
            subj.append({"scheme": scheme, "term": term, "code": code})

    for g in _all(meta, ".//article-categories//subj-group"):
        gt = _attr(g, "subj-group-type")
        type_ = "heading" if gt is None else gt.lower()
        for s in _all(g, "./subject"):
            add_subj(type_, _tei_squish(_text(s)))
        for cs in _all(g, "./compound-subject"):
            code = m1(cs, "./compound-subject-part[@content-type='code']")
            label = m1(cs, "./compound-subject-part[@content-type='label']")
            # (metacheck stops on a badge without a code: NA in if())
            badge = type_ == "article-features" and bool(
                grepl("^(open-data|open-materials|prereg|preregist)", code or "")
            )
            add_subj(
                "open-science-badge" if badge else type_, code if label is None else label, code
            )
    # typed keyword groups, and eLife's assessment terms
    groups = _all(meta, ".//kwd-group[@kwd-group-type]") + _all(
        art,
        "//sub-article//kwd-group[@kwd-group-type='claim-importance' or "
        "@kwd-group-type='evidence-strength']",
    )
    for g in groups:
        type_ = (_attr(g, "kwd-group-type") or "").lower()
        if type_ in ("author", "author-keywords", "author-generated", "abbreviations"):
            continue
        scheme = {
            "claim-importance": "assessment-importance",
            "evidence-strength": "assessment-strength",
        }.get(type_, type_)
        for k in _all(g, "./kwd"):
            add_subj(scheme, _tei_squish(_text(k)))

    # related works ----
    rel: list[dict[str, Any]] = []
    for r in _all(meta, "./related-article | ./related-object"):
        href = _attr(r, "href")
        # a related object can give its address as its source id (SAGE, from 2025)
        if href is None and (_attr(r, "source-id-type") or "").lower() in ("url", "uri", "doi"):
            href = _attr(r, "source-id")
        type_ = _attr(r, "related-article-type")
        if type_ is None:
            type_ = _attr(r, "source-type")
        if type_ is None:
            type_ = _attr(r, "link-type")
        relation = _RELATIONS.get((type_ or "").lower(), "other")
        # the web address of a peer review history holds the DOI of the article
        # reviewed: only a DOI link gives the review's DOI
        href_doi = href
        if (
            relation == "peer_review"
            and href is not None
            and not grepl("^(doi:|10\\.|https?://(dx\\.)?doi\\.org/)", href, ignore_case=True)
        ):
            href_doi = None
        rel.append(
            {
                "relation": relation,
                "doi": _jats_find_doi([href_doi, _attr(r, "object-id"), _text(r)]),
                "url": _http(href),
                "title": m1(r, ".//article-title"),
            }
        )
    for ev in _all(meta, "./pub-history/event"):
        for su in _all(ev, "./self-uri"):
            if _attr(su, "content-type") in ("preprint", "reviewed-preprint"):
                href = _attr(su, "href")
                rel.append(
                    {
                        "relation": "preprint",
                        "doi": _jats_find_doi([href]),
                        "url": _http(href),
                        "title": None,
                    }
                )
    seen: set[tuple[Any, ...]] = set()
    uniq = []
    for r in rel:
        k = (r["relation"], r["doi"], r["url"])
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    rel = uniq

    # contributors who are not authors, and peer reviews ----
    contrib: list[dict[str, Any]] = []

    def add_contrib(cb: Any) -> int:
        nm = _first(cb, "./name | ./string-name")
        collab = m1(cb, "./collab")
        roles = [_tei_squish(_text(r)) for r in _all(cb, "./role")]
        type_ = _attr(cb, "contrib-type")
        if type_ is None:  # Europe PMC types the group, not the person
            type_ = _attr(cb.getparent(), "content-type")
        if not roles and type_ is not None and type_ != "author":
            roles = [str(gsub("[_-]", " ", type_))]
        orcid = m1(cb, "./contrib-id[@contrib-id-type='orcid']")
        if orcid is not None:
            orcid = "https://orcid.org/" + str(
                sub("^.*?([0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]).*$", "\\1", orcid)
            )
        aff = m1(cb, ".//aff | ./xref[@ref-type='aff']")
        affn = _first(cb, ".//aff")
        if affn is not None:
            aff = _jats_aff_text(affn)
        given = None if nm is None else m1(nm, "./given-names")
        family = None if nm is None else m1(nm, "./surname")
        # a person named twice is one contributor with both roles
        if family is not None:
            for i, c in enumerate(contrib):
                if c["family"] == family and c["given"] == given:
                    c["role"] = list(dict.fromkeys([*c["role"], *roles]))
                    return i + 1
        contrib.append(
            {
                "given": given,
                "family": family,
                "literal": collab,
                "orcid": orcid,
                "role": list(dict.fromkeys(roles)),
                "affiliation": aff,
            }
        )
        return len(contrib)

    people = _all(meta, ".//contrib-group/contrib")
    is_author = _jats_is_author(people)
    for cb, a in zip(people, is_author, strict=True):
        if not a:
            add_contrib(cb)
    # Frontiers and Pensoft name their editors and reviewers in a note
    for fn in _all(meta, ".//author-notes/fn[@custom-type or @fn-type='edited-by']"):
        t = _tei_squish(_text(fn))
        role = "Reviewer" if grepl("^reviewed by", t, ignore_case=True) else "Editor"
        contrib.append(
            {
                "given": None,
                "family": None,
                "literal": str(sub("^[^:]*:\\s*", "", t)),
                "orcid": None,
                "role": [role],
                "affiliation": None,
            }
        )

    review: list[dict[str, Any]] = []
    review_text: list[dict[str, Any]] = []

    def type_of_review(sa: Any) -> str:
        at = (_attr(sa, "article-type") or "").lower()
        su = (_attr(sa, "specific-use") or "").lower()
        title = (m1(sa, "./front-stub//article-title | ./front//article-title") or "").lower()
        if su == "acceptance-letter" or "acceptance letter" in title:
            return "acceptance_letter"
        if at in ("author-comment", "reply", "author-response") or "author response" in title:
            return "author_response"
        if (
            "decision" in su
            or at in ("decision-letter", "aggregated-review-documents")
            or "decision letter" in title
        ):
            return "decision_letter"
        if at in ("referee-report", "reviewer-report"):
            return "referee_report"
        if at == "editor-report" and "assessment" in title:
            return "assessment"
        if at == "editor-report":
            return "editor_report"
        return "other"

    for sa in _all(art, "//sub-article | //response"):
        # a sub-article is a peer review document only when its type says so
        if (
            _name(sa) == "sub-article"
            and type_of_review(sa) == "other"
            and not grepl(
                "review|report|decision|comment|respon|reply|letter",
                (_attr(sa, "article-type") or "").lower(),
            )
        ):
            continue
        stub = _first(sa, "./front-stub | ./front")
        title = m1(stub, ".//article-title")
        rnd = None
        if title is not None:
            hit = regexec("^.*?decision letter\\s*([0-9]+)", title.lower())
            rnd = _as_int(hit[1]) if hit else _as_int(title.lower())
        date = _jats_iso_date(_first(stub, ".//pub-date"))
        if date is None:
            date = _letter_date(
                m1(
                    sa,
                    ".//named-content[@content-type='letter-date' or "
                    "@content-type='author-response-date']",
                )
            )
        rtype = type_of_review(sa)
        cids = (
            []
            if rtype == "author_response"
            else [add_contrib(c) for c in _all(stub, ".//contrib-group/contrib")]
        )
        body = _first(sa, "./body")
        ps = [] if body is None else [_tei_markup_text(p) for p in _jats_paragraphs(body, ids)]
        ps = [p for p in ps if p]
        review.append(
            {
                "review_type": rtype,
                "title": title,
                "round": None if rnd is None else rnd + 1,
                "date": date,
                # Europe PMC gives a sub-article a <front> with its own <article-meta>
                "doi": _bibr12_doi1(
                    m1(
                        stub,
                        "./article-id[@pub-id-type='doi'] | "
                        "./article-meta/article-id[@pub-id-type='doi']",
                    )
                ),
                "url": None,
                "contributor_ids": cids,
            }
        )
        review_text.extend(
            {"review_id": len(review), "paragraph_id": k, "text": p} for k, p in enumerate(ps, 1)
        )
    # reviews the article only links to
    review.extend(
        {
            "review_type": "other",
            "title": r["title"],
            "round": None,
            "date": None,
            "doi": r["doi"],
            "url": r["url"],
            "contributor_ids": [],
        }
        for r in rel
        if r["relation"] == "peer_review"
    )

    # supplementary files ----
    supp = []
    for s in _all(art, "//supplementary-material" + own):
        media = _first(s, ".//media | .//inline-supplementary-material")
        href = _attr(s, "href")
        if href is None:
            href = _attr(media, "href")
        mt = _attr(s, "mimetype")
        if mt is None:
            mt = _attr(media, "mimetype")
        st = _attr(s, "mime-subtype")
        if st is None:
            st = _attr(media, "mime-subtype")
        cap = _first(s, "./caption")
        if href is None:
            file_name = None
        elif not grepl("^https?://", href):
            file_name = _basename(href)
        else:
            file_name = _basename(str(sub("[?#].*$", "", href)))
        supp.append(
            {
                "label": m1(s, "./label"),
                "caption": None if cap is None else na_empty(_tei_squish(_text(cap))),
                "doi": _jats_find_doi([m1(s, ".//object-id[@pub-id-type='doi']"), href]),
                "url": _http(href),
                "file_name": file_name,
                "media_type": f"{mt}/{st}" if mt is not None and st is not None else None,
            }
        )

    # funding ----
    funding = []
    for g in _all(meta, "./funding-group/award-group"):
        src = _first(g, "./funding-source")
        name_node = _first(src, ".//institution")
        if src is None:
            funder = ""
        elif name_node is not None:
            funder = _tei_squish(_text(name_node))
        else:
            tmp = _copy(src)
            _remove_all(_all(tmp, ".//institution-id"))
            funder = _tei_squish(_text(tmp))
        ids_txt = [_text(x) for x in _all(src, ".//institution-id")] + [_attr(src, "href")]
        fdoi = _jats_find_doi(ids_txt)
        if fdoi is not None and not fdoi.startswith("10.13039/"):
            fdoi = None
        awards = [_tei_squish(_text(a)) for a in _all(g, "./award-id")]
        recips = []
        for p in _all(g, "./principal-award-recipient"):
            nm = _first(p, "./name | ./string-name")
            if nm is None:
                recips.append(_tei_squish(_text(p)))
            else:
                recips.append(
                    " ".join(
                        x for x in (m1(nm, "./given-names"), m1(nm, "./surname")) if x is not None
                    )
                )
        if funder:
            funding.append(
                {
                    "funder": funder,
                    "award_ids": [a for a in awards if a],
                    "funder_doi": fdoi,
                    "recipients": [r for r in recips if r],
                }
            )

    # per author, per affiliation, per float, per reference ----
    author_roles = []
    for cb, a in zip(people, is_author, strict=True):
        if not a or _first(cb, "./name | ./string-name | ./name-alternatives/name") is None:
            continue
        rs = _all(cb, "./role")
        role_names = [_tei_squish(_text(x)) for x in rs]
        uri = [_attr(x, "vocab-term-identifier") for x in rs] + [
            _attr(x, "content-type") for x in rs
        ]
        terms = [
            str(sub("^.*/contributor-roles/([a-z-]+)/?$", "\\1", u))
            for u in uri
            if u is not None and grepl("credit.*contributor-roles", u)
        ]
        author_roles.append(
            {
                "role": [r for r in role_names if r],
                "credit": list(
                    dict.fromkeys(f"https://credit.niso.org/contributor-roles/{t}/" for t in terms)
                ),
                "corresponding": _attr(cb, "corresp") == "yes",
            }
        )
    aff_ror: dict[str, str | None] = {}
    for a in _all(art, "//aff[not(ancestor::ref-list)]" + own):
        r = m1(a, ".//institution-id[@institution-id-type='ror' or @institution-id-type='ROR']")
        if r is not None:
            r = str(sub("^(https?://)?(www\\.)?ror\\.org/", "", r))
            r = "https://ror.org/" + r if grepl("^0[a-z0-9]{6}[0-9]{2}$", r) else None
        aff_ror.setdefault(_jats_aff_text(a), r)

    figs = _all(art, "//fig" + _IN_SUPP + own)
    fig_alt = [m1(f, ".//alt-text") for f in figs]
    fig_image_file = []
    for f in figs:
        g = _first(f, ".//graphic | .//inline-graphic")
        href = _attr(g, "href")
        fig_image_file.append(_basename(str(sub("[?#].*$", "", href))) if href else None)
    tabs = _all(art, "//table-wrap" + _IN_SUPP + own)
    table_grid: list[list[list[str]] | None] = []
    for tw in tabs:
        t = _first(tw, ".//table")
        n_head = len(_all(t, ".//thead/tr")) if t is not None else 0
        if t is None or not n_head:
            table_grid.append(None)
            continue
        rows = _jats_table_grid(t, ids)
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        head = []
        for ci in range(width):
            parts = list(dict.fromkeys(r[ci] for r in rows[:n_head] if r[ci]))
            head.append(" / ".join(parts))
        table_grid.append([head, *rows[n_head:]])
    # the links in a table's cells
    table_links = []
    for tw in tabs:
        links = _all(tw, ".//table//ext-link | .//table//uri")
        hrefs = [_jats_href(x) for x in links]
        texts = [_tei_squish(_text(x)) for x in links]
        seen_h: set[str | None] = set()
        keep_h, keep_t = [], []
        for h, t in zip(hrefs, texts, strict=True):
            dup = h in seen_h
            seen_h.add(h)
            if h is not None and not dup:
                keep_h.append(h)
                keep_t.append(t)
        table_links.append({"href": keep_h, "link_text": keep_t})
    refs = _all(art, "//ref-list//ref" + own)
    bib_relation = []
    bib_kind = []
    bib_pmid = []
    bib_url = []
    for r in refs:
        su = " ".join(
            _attr(x, "specific-use") or "NA" for x in _all(r, ".//*[@specific-use]")
        ).lower()
        bib_relation.append(
            "supplements" if grepl("issupplementedby|is-supplemented-by", su) else None
        )
        cit = _first(r, ".//element-citation | .//mixed-citation | .//citation | .//nlm-citation")
        pub_type = _attr(cit, "publication-type")
        if pub_type is None:
            pub_type = _attr(cit, "citation-type") or ""
        bib_kind.append(_BIB_KINDS.get(pub_type.lower()))
        pmid = m1(r, ".//pub-id[@pub-id-type='pmid']")
        bib_pmid.append(pmid if pmid is not None and grepl("^[0-9]+$", pmid) else None)
        links = _all(r, ".//ext-link | .//uri")
        hrefs = [_attr(x, "href") for x in links] + [_text(x) for x in links]
        rtext = _text(r)
        printed = [
            rtext[s - 1 : s - 1 + n]
            for s, n in gregexpr_all('(https?|ftp)://[^[:space:]<>"]+', rtext)
        ]
        cand = [str(trimws(h)) for h in [*(h for h in hrefs if h is not None), *printed]]
        cand = [str(sub("[.,;:)\\]]+$", "", h, perl=True)) for h in cand]
        cand = [
            h
            for h in cand
            if grepl("^(https?|ftp)://", h, ignore_case=True)
            and not grepl("^https?://(dx\\.)?doi\\.org/", h, ignore_case=True)
        ]
        bib_url.append(cand[0] if cand else None)

    # statistics written as MathML formulas: their main comparison ----
    maths = _all(
        art,
        "//*[local-name()='math'][not(ancestor::sub-article) and not(ancestor::response) "
        "and not(ancestor::ref-list)]",
    )
    formulas = [f for m in maths for f in _mathml_relation(m)]

    # declared section types, by heading as the paper prints it ----
    sec_types: list[tuple[str, str]] = []
    for s in _all(art, "//body//sec[@sec-type]" + own):
        st = _jats_sec_type(_attr(s, "sec-type"))
        h = _jats_head(s, ids)
        name = f"{h['n']} {h['head']}" if h["n"] else h["head"]
        if st is not None and name:
            sec_types.append((name, st))

    return {
        "metadata": md,
        "subject": subj,
        "related": rel,
        "contributor": contrib,
        "supplement": supp,
        "review": review,
        "review_text": review_text,
        "funding": funding,
        "author_roles": author_roles,
        "aff_ror": aff_ror,
        "fig_alt": fig_alt,
        "fig_image_file": fig_image_file,
        "table_grid": table_grid,
        "table_links": table_links,
        "bib_relation": bib_relation,
        "bib_url": bib_url,
        "bib_pmid": bib_pmid,
        "bib_kind": bib_kind,
        "formulas": formulas,
        "sec_types": sec_types,
    }


_BIB_KINDS = {
    "data": "dataset",
    "dataset": "dataset",
    "database": "dataset",
    "software": "software",
    "preprint": "preprint",
    "thesis": "thesis",
    "report": "report",
    "confproc": "conference_paper",
    "conference": "conference_paper",
}


def _is_el(x: Any) -> bool:
    return x is not None and hasattr(x, "tag") and isinstance(x.tag, str)


def _rows(lst: Sequence[dict[str, Any]], tbl: str) -> Any:
    """A 12.x table of *lst*'s records, numbered from 1 in its first column."""
    from metacheck.io.bibr12 import BIBR12_COLS, _bibr12_df

    cols = BIBR12_COLS[tbl]
    names = list(cols)
    columns: dict[str, list[Any]] = {c: [r.get(c) for r in lst] for c in names}
    columns[names[0]] = list(range(1, len(lst) + 1))
    return _bibr12_df(columns, cols, n=len(lst))


def _jats_apply_extras(paper: Paper, ex: dict[str, Any]) -> Paper:
    """Port of ``.jats_apply_extras()``: add what :func:`_jats_extras` read; the paper becomes 12.6."""
    import pandas as pd

    from metacheck.papers.io import coerce_paper

    info = paper.info.copy()
    for col, v in ex["metadata"].items():
        if v is not None:
            info[col] = pd.Series([v], index=info.index)
        elif col not in info.columns:
            info[col] = pd.Series([None], index=info.index, dtype=object)
    paper.info = info
    for tbl in ("subject", "related", "contributor", "supplement", "review", "review_text"):
        paper[tbl] = _rows(ex[tbl], tbl)
    if ex["funding"]:
        paper["funding"] = _rows(ex["funding"], "funding")

    # authors: roles, CRediT roles and corresponding status, in byline order
    author = paper["author"]
    n = min(len(author), len(ex["author_roles"]))
    if n:
        author = author.copy()
        role = list(author["role"]) if "role" in author.columns else [None] * len(author)
        credit = (
            list(author["credit_roles"])
            if "credit_roles" in author.columns
            else [None] * len(author)
        )
        corr = list(author["corresponding"])
        for i in range(n):
            ar = ex["author_roles"][i]
            role[i] = list(ar["role"])
            credit[i] = [
                c
                for c in ar["credit"]
                if grepl("^https://credit\\.niso\\.org/contributor-roles/[a-z-]+/$", c)
            ]
            corr[i] = ar["corresponding"]
        author["role"] = pd.Series(role, index=author.index, dtype=object)
        author["credit_roles"] = pd.Series(credit, index=author.index, dtype=object)
        author["corresponding"] = pd.Series(corr, index=author.index, dtype="boolean")
        paper["author"] = author
    # affiliations: the ROR ID declared for the same text
    aff = paper["affiliation"]
    if len(aff):
        aff = aff.copy()
        aff["ror"] = pd.Series(
            [ex["aff_ror"].get(t) for t in aff["text"]], index=aff.index, dtype="string"
        )
        paper["affiliation"] = aff
    # figures and tables are in the same order as in the file
    fig = paper["figure"]
    if len(fig) == len(ex["fig_alt"]) or len(fig) == len(ex["fig_image_file"]):
        fig = fig.copy()
        if len(fig) == len(ex["fig_alt"]):
            fig["alt_text"] = pd.Series(ex["fig_alt"], index=fig.index, dtype="string")
        if len(fig) == len(ex["fig_image_file"]):
            fig["image_file"] = pd.Series(ex["fig_image_file"], index=fig.index, dtype="string")
        paper["figure"] = fig
    tab = paper["table"]
    if len(tab) == len(ex["table_grid"]) and any(g is not None for g in ex["table_grid"]):
        tab = tab.copy()
        contents = list(tab["contents"])
        header_rows = (
            list(tab["header_rows"]) if "header_rows" in tab.columns else [None] * len(tab)
        )
        for i, g in enumerate(ex["table_grid"]):
            if g is None:
                continue
            # the header rows the file marks, joined per column
            contents[i] = g
            header_rows[i] = 1
        tab["contents"] = pd.Series(contents, index=tab.index, dtype=object)
        tab["header_rows"] = pd.Series(header_rows, index=tab.index, dtype="Int64")
        paper["table"] = tab
    bib = paper["bib"]
    nb = len(bib)
    if nb and (
        nb == len(ex["bib_relation"]) or nb == len(ex["bib_url"]) or nb == len(ex["bib_pmid"])
    ):
        bib = bib.copy()
        if nb == len(ex["bib_relation"]):
            bib["relation"] = pd.Series(ex["bib_relation"], index=bib.index, dtype="string")
        if nb == len(ex["bib_url"]):
            bib["url"] = pd.Series(ex["bib_url"], index=bib.index, dtype="string")
        if nb == len(ex["bib_pmid"]):
            bib["pmid"] = pd.Series(ex["bib_pmid"], index=bib.index, dtype="string")
        if nb == len(ex["bib_kind"]):
            kinds = list(bib["bib_type"])
            for i, k in enumerate(ex["bib_kind"]):
                if k is not None:
                    kinds[i] = k
            bib["bib_type"] = pd.Series(kinds, index=bib.index, dtype="string")
        paper["bib"] = bib
    paper = _text_links(paper)
    if len(paper["table"]) == len(ex["table_links"]):
        paper = _table_links(paper, ex["table_links"])
    paper = _mathml_eq(paper, ex["formulas"])
    # section types the publisher declares, for a heading that names one
    # section; statements keep the type their heading gave them
    section = paper["section"]
    if ex["sec_types"] and len(section):
        hdr = list(section["header"])
        types = list(section["section_type"])
        keep = (
            "abstract", "references", "acknowledgment", "funding", "coi",
            "data_availability", "author_contributions", "ethics",
        )  # fmt: skip
        changed = False
        for h in dict.fromkeys(name for name, _ in ex["sec_types"]):
            at = [i for i, x in enumerate(hdr) if isinstance(x, str) and x == h]
            if len(at) != 1 or (isinstance(types[at[0]], str) and types[at[0]] in keep):
                continue
            ts = list(dict.fromkeys(t for name, t in ex["sec_types"] if name == h))
            if len(ts) == 1:
                types[at[0]] = ts[0]
                changed = True
        if changed:
            section = section.copy()
            section["section_type"] = pd.Series(types, index=section.index, dtype="string")
            paper["section"] = section
    info = paper.info.copy()
    info["schema_version"] = pd.Series(["12.6"], index=info.index, dtype="string")
    paper.info = info
    return coerce_paper(paper)


def _url_key(x: str) -> str:
    return str(sub("/+$", "", str(sub("^(https?|ftp)://", "", x)))).lower()


def _add_urls(paper: Paper, add: list[dict[str, Any]]) -> Paper:
    """The url rows of *add* after the paper's, ordered by text and position, renumbered."""
    import pandas as pd

    from metacheck.io.bibr12 import BIBR12_COLS, _bibr12_df

    if not add:
        return paper
    cols = BIBR12_COLS["url"]
    new = _bibr12_df({c: [a.get(c) for a in add] for c in cols}, cols, n=len(add))
    old = paper["url"]
    url = pd.concat([old, new.reindex(columns=old.columns)], ignore_index=True)
    for c in old.columns:
        url[c] = url[c].astype(old[c].dtype)
    url = url.sort_values(["text_id", "start"], kind="stable", na_position="last").reset_index(
        drop=True
    )
    url["url_id"] = pd.Series(range(1, len(url) + 1), dtype=url["url_id"].dtype)
    paper["url"] = url
    return paper


def _table_links(paper: Paper, links: Sequence[dict[str, list[str]]]) -> Paper:
    """Port of ``.table_links()``: the links in the cells of tables, added to the url table.

    A link in a table belongs to no sentence: its row has the table's own place in
    the text (its caption) and no position.
    """
    from metacheck._values import is_missing

    url = paper["url"]
    known = {
        f"{t} {_url_key(h)}"
        for t, h in zip(url["text_id"], url["href"], strict=True)
        if not is_missing(h)
    }
    add: list[dict[str, Any]] = []
    tids = list(paper["table"]["text_id"])
    for i, lk in enumerate(links):
        tid = tids[i]
        if is_missing(tid):
            continue
        for h, txt in zip(lk["href"], lk["link_text"], strict=True):
            key = f"{tid} {_url_key(h)}"
            if key in known:
                continue
            known.add(key)
            add.append(
                {
                    "href": h,
                    "link_text": None if not txt or _url_key(txt) == _url_key(h) else txt,
                    "text_id": tid,
                    "start": None,
                    "end": None,
                }
            )
    return _add_urls(paper, add)


_TEXT_LINK = (
    "(?<![\\w@/.:-])("
    '(?:https?|ftp)://[^\\s<>"]+'
    '|www\\.[a-z0-9-]+(?:\\.[a-z0-9-]+)*\\.[a-z]{2,}(?:/[^\\s<>"]*)?'
    '|(?:[a-z0-9-]+\\.)+[a-z]{2,}/[^\\s<>"]+'
    ")"
)


def _text_links(paper: Paper) -> Paper:
    """Port of ``.text_links()``: web addresses printed as plain text, added to the url table.

    An address is added when it starts with a scheme, with "www.", or is a domain
    followed by a path ("osf.io/b4cgq"); the sentence's punctuation and a closing
    bracket the address did not open are not part of it. The reference list is
    left out.
    """
    from metacheck._values import is_missing

    tx = paper["text"]
    if not len(tx):
        return paper
    sec = paper["section"]
    refs = {
        s
        for s, t in zip(sec["section_id"], sec["section_type"], strict=True)
        if not is_missing(t) and t == "references"
    }
    url = paper["url"]
    known = {
        f"{t} {_url_key(h)}"
        for t, h in zip(url["text_id"], url["href"], strict=True)
        if not is_missing(h)
    }
    add: list[dict[str, Any]] = []
    for txt, tid, sid in zip(tx["text"], tx["text_id"], tx["section_id"], strict=True):
        if not is_missing(sid) and sid in refs:
            continue
        if is_missing(txt):
            continue
        for start1, length in gregexpr_all(_TEXT_LINK, txt, perl=True, ignore_case=True):
            h = txt[start1 - 1 : start1 - 1 + length]
            while True:
                new = str(sub("[.,;:!?'\"’”]+$", "", h, perl=True))
                if grepl("[)\\]]$", new, perl=True) and len(re.findall(r"[)\]]", new)) > len(
                    re.findall(r"[(\[]", new)
                ):
                    new = new[:-1]
                if new == h:
                    break
                h = new
            if not grepl("[a-z0-9]", h, ignore_case=True):
                continue
            key = f"{tid} {_url_key(h)}"
            if key in known:
                continue
            known.add(key)
            start = start1 - 1
            add.append(
                {
                    "href": h if grepl("^(https?|ftp)://", h, ignore_case=True) else "https://" + h,
                    "link_text": None,
                    "text_id": tid,
                    "start": start,
                    "end": start + len(h),
                }
            )
    return _add_urls(paper, add)


_EQ_COMPS = frozenset(["=", "<", ">", "~", "≈", "≠", "≤", "≥", "≪", "≫"])


def _mathml_eq(paper: Paper, formulas: Sequence[dict[str, str]]) -> Paper:
    """Port of ``.mathml_eq()``: statistics written as MathML formulas, from the formula's parts.

    The rows the text gave from inside a formula are replaced by one row per main
    comparison of the formula (see :func:`metacheck.io.jats._mathml_relation`).
    """
    import pandas as pd

    from metacheck._values import is_missing

    formulas = [f for f in formulas if f["comp"] in _EQ_COMPS and f["lhs"] and f["rhs"]]
    tx = paper["text"]
    if not formulas or not len(tx):
        return paper
    eq = paper["eq"]
    cols = list(eq.columns)
    records = eq.to_dict("records")

    def plain(x: str) -> str:
        return re.sub(r"\s+", "", x.replace("−", "-"))

    texts = list(tx["text"])
    text_ids = list(tx["text_id"])
    by_text: dict[str, list[dict[str, str]]] = {}
    for f in formulas:
        by_text.setdefault(f["text"], []).append(f)
    for text in sorted(by_text):
        fs = by_text[text]
        formula = plain(text)
        seen: set[tuple[str, str, str]] = set()
        uniq = []
        for f in fs:
            k = (f["lhs"], f["comp"], f["rhs"])
            if k not in seen:
                seen.add(k)
                uniq.append(f)
        tids = [t for t, s in zip(text_ids, texts, strict=True) if not is_missing(s) and text in s]
        for tid in tids:
            s = next(x for t, x in zip(text_ids, texts, strict=True) if t == tid)
            times = s.count(text)
            here = [i for i, r in enumerate(records) if r["text_id"] == tid]

            inside = [
                i
                for i in here
                if all(
                    is_missing(x) or plain(x) in formula
                    for x in (records[i]["lhs"], records[i]["rhs"])
                )
            ]
            if inside:
                grp = records[inside[0]]["grp_id"]
            else:
                grps = [records[i]["grp_id"] for i in here]
                grp = None if any(is_missing(g) for g in grps) else max([0, *grps]) + 1
            rows = []
            for f in uniq:
                lhs = f["lhs"]
                df = None
                parts = regexec("^(.{1,8}?)\\s*(\\([0-9.,\\s]+\\))$", lhs, perl=True)
                if len(parts) == 3:
                    lhs = parts[1]
                    df = re.sub(r"\s+", "", parts[2])
                row: dict[str, Any] = dict.fromkeys(cols)
                row.update(text_id=tid, grp_id=grp, lhs=lhs, df=df, comp=f["comp"], rhs=f["rhs"])
                rows.append(row)
            if inside:
                drop = set(inside)
                records = [r for i, r in enumerate(records) if i not in drop]
            records.extend(rows * max(1, times))
    new = pd.DataFrame(records, columns=cols) if records else eq.iloc[0:0].copy()
    for c in cols:
        new[c] = new[c].astype(eq[c].dtype)
    new = new.sort_values(["text_id", "grp_id"], kind="stable", na_position="last").reset_index(
        drop=True
    )
    if "eq_id" in new.columns:
        new["eq_id"] = pd.Series(range(1, len(new) + 1), dtype=eq["eq_id"].dtype)
    paper["eq"] = new
    return paper
