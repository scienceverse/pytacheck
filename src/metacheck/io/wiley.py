"""Publisher XML: Wiley's WileyML, read as JATS.

Port of ``R/import-wiley.R`` (metacheck 0.5.2). Wiley delivers full text (the
text-mining links it registers with Crossref, onlinelibrary.wiley.com/doi/full-xml/)
in its own XML: a ``<component>`` whose ``<header>`` holds the journal's, the issue's
and the article's metadata and whose ``<body>`` holds the sections, the bibliography,
notes and appendices. The article is translated into JATS element by element and
read as JATS from there (:func:`metacheck.io.jats._jats_to_bibr12`).
"""

from __future__ import annotations

import copy
import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from metacheck._r import grepl, gsub, regextract, strsplit, sub, trimws
from metacheck.io.elsevier import _els_cals_to_xhtml, _elsevier_read
from metacheck.io.jats import (
    _all,
    _attr,
    _children,
    _first,
    _name,
    _remove,
    _remove_all,
    _tei_attr,
    _tei_esc,
    _tei_squish,
    _text,
    _unwrap,
    _xml_text1,
)
from metacheck.io.xml_blocks import _xml_contents_string, _xml_string, _xml_wrap

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__: list[str] = []


def _wly_id(node: Any) -> str | None:
    """Port of ``.wly_id()``: a Wiley element's id (its xml:id, else its id)."""
    v = _attr(node, "xml-id")
    return v if v is not None else _attr(node, "id")


def _wly_inner(node: Any) -> str:
    """Port of ``.wly_inner()``: an element's content as markup, without its own tags."""
    return "" if node is None else _xml_contents_string(node)


def _wly_date(tag: str, type_attr: str, dtype: str, iso: str | None) -> str:
    """Port of ``.wly_date()``: a Wiley date (2020-04-16, 2021-10) as a JATS date element."""
    if iso is None or not grepl("^[0-9]{4}", iso):
        return ""
    p = iso.split("-")
    return (
        f'<{tag} {type_attr}="{dtype}">'
        + (f"<day>{p[2]}</day>" if len(p) >= 3 else "")
        + (f"<month>{p[1]}</month>" if len(p) >= 2 else "")
        + f"<year>{p[0]}</year></{tag}>"
    )


def _parse(s: str) -> Any:
    """xml2's ``read_xml()`` of a string (blank text dropped, as its default NOBLANKS)."""
    from lxml import etree

    return etree.fromstring(
        s.encode("utf-8"), etree.XMLParser(remove_blank_text=True, resolve_entities=False)
    )


def _replace(old: Any, new: Any) -> None:
    """xml2's ``xml_replace()``: *new* in the place of *old*, the text after it kept."""
    new.tail = old.tail
    old.getparent().replace(old, new)


def _insert_first(parent: Any, tag: str) -> Any:
    """xml2's ``xml_add_child(.where = 0)``: a new first child, before any leading text."""
    from lxml import etree

    el = etree.Element(tag)
    el.tail = parent.text
    parent.text = None
    parent.insert(0, el)
    return el


def _set_text(el: Any, value: str) -> None:
    """xml2's ``xml_text<-`` of an element: its content replaced by a text."""
    for c in list(el):
        el.remove(c)
    el.text = value


def _wly_cite_year(x: Any) -> None:
    """Wiley links only a citation's year: the names written since the opening bracket
    or the last semicolon move into the citation."""
    year = _text(x)
    if not grepl("^\\s*(1[5-9]|20)[0-9]{2}[a-z]?\\s*$", year):
        return
    # the node just before the link: a text node (a tail, or the parent's text)
    prev = x.getprevious()
    if prev is None:
        holder, field = x.getparent(), "text"
    else:
        holder, field = prev, "tail"
    t = getattr(holder, field)
    if not t:
        return
    if not grepl("[(;[]", t):
        return
    names = str(sub("^.*[(;[]", "", t))
    if not grepl("[[:upper:]]", names) or len(names) > 300:
        return
    # the space after the semicolon stays in the sentence
    trimmed = str(sub("^\\s+", "", names))
    setattr(holder, field, t[: len(t) - len(names)] + names[: len(names) - len(trimmed)])
    x.text = trimmed + year


_P_BLOCKS = (
    "list", "disp-quote", "disp-formula", "statement", "code", "boxed-text", "tabular", "tabularFixed", "figure",
)  # fmt: skip


def _wly_rename(node: Any, kind: Mapping[str, str]) -> None:
    """Port of ``.wly_rename()``: Wiley's text elements renamed to JATS's, in place."""
    from lxml import etree

    def ren(xpath: str, name: str) -> None:
        for n in _all(node, xpath):
            n.tag = name

    # links to an element of the article are cross-references, the others web links
    for x in _all(node, ".//link"):
        href = _attr(x, "href") or ""
        if href.startswith("#"):
            rid = href[1:]
            x.tag = "xref"
            x.set("rid", rid)
            if "href" in x.attrib:
                del x.attrib["href"]
            if rid in kind:
                x.set("ref-type", kind[rid])
        else:
            x.tag = "ext-link"
    ren(".//url", "ext-link")
    for x in _all(node, ".//xref[@ref-type='bibr'][not(*)]"):
        _wly_cite_year(x)
    # formulas: MathML in the text is an inline formula
    for m in _all(node, ".//math[not(ancestor::displayedItem)]"):
        wrapper = etree.Element("inline-formula")
        wrapper.tail = m.tail
        m.tail = None
        m.addprevious(wrapper)
        wrapper.append(m)
    ren(".//displayedItem", "disp-formula")
    _remove_all(
        _all(
            node,
            ".//blockFixed[@type='graphic'] | .//mediaResourceGroup | "
            ".//mediaResource[not(parent::supportingInfoItem)]",
        )
    )
    ren(".//blockFixed", "disp-quote")
    ren(".//inlineGraphic", "inline-graphic")
    ren(".//i | .//fi", "italic")
    ren(".//b", "bold")
    ren(".//fc | .//sc", "sc")
    # a line of lineated text (program code, an address) ends with a space
    for line in _all(node, ".//lineatedText/line"):
        sp = etree.SubElement(line, "x")
        sp.text = " "
    ren(".//lineatedText | .//line", "x")
    ren(".//computerCode", "code")
    for lst in _all(node, ".//list"):
        lst.set("list-type", "bullet" if _attr(lst, "style") == "bulleted" else "order")
    ren(".//listItem", "list-item")
    # a hypothesis or proposition: its name ("H1.1") starts its first paragraph
    for ms in _all(node, ".//mathStatement"):
        t = _first(ms, "./title")
        p = _first(ms, "./p")
        if t is not None and p is not None:
            _replace(p, _parse(f"<p><bold>{_tei_esc(_xml_text1(t))}</bold> {_wly_inner(p)}</p>"))
            _remove(t)
        ms.tag = "statement"
    # a box: its title is the caption; its sections are parts of the box
    for f in _all(node, ".//feature"):
        title = _first(f, "./titleGroup/title[@type='main'] | ./title[@type='main']")
        _remove_all(_all(f, "./titleGroup | ./title"))
        if title is not None:
            cap = _insert_first(f, "caption")
            tt = etree.SubElement(cap, "title")
            tt.text = _xml_text1(title)
        ren(".//feature//section", "x")
        f.tag = "boxed-text"
    # a paragraph that only holds a list, quotation or formula is that block
    for p in _all(node, ".//p"):
        kids = _children(p)
        txt = [str(s) for s in p.xpath("./text()")]
        if (
            kids
            and all(_name(k) in _P_BLOCKS for k in kids)
            and not any(str(trimws(s)) for s in txt)
        ):
            p.tag = "x"
    _remove_all(_all(node, ".//p[@onlyChannels='print']"))


def _wly_figure(f: Any) -> str:
    """Port of ``.wly_figure()``: a Wiley figure as a JATS ``<fig>`` string."""
    cap = _first(f, "./caption")
    if cap is None:
        cap_xml = ""
    elif _all(cap, "./p"):
        cap_xml = _xml_string(cap)
    else:
        cap_xml = f"<caption><p>{_wly_inner(cap)}</p></caption>"
    label = _xml_text1(f, "./label")
    return (
        f'<fig id="{_tei_attr(_wly_id(f) or "")}">'
        + (f"<label>{_tei_esc(label)}</label>" if label else "")
        + f"{cap_xml}</fig>"
    )


def _wly_table(tb: Any) -> str:
    """Port of ``.wly_table()``: a Wiley table as a JATS ``<table-wrap>`` string."""
    title = _first(tb, "./titleGroup/title[@type='main'] | ./title[@type='main']")
    cap = _first(tb, "./caption")
    cap_xml = (f"<p>{_wly_inner(title)}</p>" if title is not None else "") + (
        ""
        if cap is None
        else (_wly_inner(cap) if _all(cap, "./p") else f"<p>{_wly_inner(cap)}</p>")
    )
    tables = []
    for tg in _all(tb, ".//tgroup"):
        _els_cals_to_xhtml(tg)
        tables.append(_xml_string(tg))
    notes = []
    for n in _all(tb, ".//noteGroup/note"):
        n.tag = "fn"
        notes.append(_xml_string(n))
    label = _xml_text1(tb, "./label")
    return (
        f'<table-wrap id="{_tei_attr(_wly_id(tb) or "")}">'
        + (f"<label>{_tei_esc(label)}</label>" if label else "")
        + (f"<caption>{cap_xml}</caption>" if cap_xml else "")
        + "".join(tables)
        + (f"<table-wrap-foot>{''.join(notes)}</table-wrap-foot>" if notes else "")
        + "</table-wrap>"
    )


def _wly_ref(b: Any) -> str:
    """Port of ``.wly_ref()``: a Wiley reference (bib) as a JATS ``<ref>`` string."""
    esc = _tei_esc
    wrap = _xml_wrap
    rid = _tei_attr(_wly_id(b) or "")
    cit = _first(b, "./citation")
    if cit is None:
        cit = b
    printed = _tei_squish(_text(cit))

    def one(xpath: str) -> str:
        return _xml_text1(cit, xpath)

    def person(p: Any) -> str:
        if _name(p) == "groupName":
            return wrap("collab", _tei_squish(_text(p)))
        family = f"{_xml_text1(p, './familyNamePrefix')} {_xml_text1(p, './familyName')}"
        return (
            "<name>"
            + wrap("surname", str(trimws(family)))
            + wrap("given-names", _xml_text1(p, "./givenNames"))
            + wrap("suffix", _xml_text1(p, "./nameSuffix"))
            + "</name>"
        )

    def group(xpath: str, ptype: str) -> str:
        ps = _all(cit, xpath)
        if not ps:
            return ""
        return f'<person-group person-group-type="{ptype}">{"".join(person(p) for p in ps)}</person-group>'

    ctype = _attr(cit, "type") or ""
    ptype = {"journal": "journal", "book": "book", "dataRelates": "data"}.get(ctype, "other")
    source = one("./journalTitle") or one("./bookTitle") or one("./otherTitle")
    source = source or one("./dataRepository") or one("./source")
    year = _attr(_first(cit, "./pubYear"), "year")
    if year is None:
        year = one("./pubYear")
    # the DOI: from a doi.org link, else written in the reference
    links = [h for u in _all(cit, "./url") if (h := _attr(u, "href")) is not None]
    is_doi = [bool(grepl("^https?://(dx\\.)?doi\\.org/10\\.", h, ignore_case=True)) for h in links]
    dois = [h for h, d in zip(links, is_doi, strict=True) if d]
    doi = str(sub("^https?://(dx\\.)?doi\\.org/", "", dois[0], ignore_case=True)) if dois else ""
    if not doi:
        hit = regextract("10\\.[0-9]{4,}/[^[:space:]]+", printed)
        if hit is not None:
            doi = str(sub("[.,;]+$", "", hit))
    # Wiley prints hyphens as U+2010, also inside DOIs
    doi = str(gsub("[‐‑]", "-", doi))
    urls = [h for h, d in zip(links, is_doi, strict=True) if not d]
    cit_xml = (
        f'<element-citation publication-type="{ptype}">'
        + group("./author | ./groupName", "author")
        + group("./editor", "editor")
        + wrap("article-title", one("./articleTitle"))
        + wrap("chapter-title", one("./chapterTitle"))
        + wrap("data-title", one("./dataTitle"))
        + wrap("source", source)
        + wrap("edition", one("./edition"))
        + wrap("series", one("./bookSeriesTitle"))
        + wrap("year", year)
        + wrap("volume", one("./vol"))
        + wrap("issue", one("./issue"))
        + wrap("fpage", one("./pageFirst"))
        + wrap("lpage", one("./pageLast"))
        + wrap("elocation-id", one("./eLocator"))
        + wrap("publisher-loc", one("./publisherLoc"))
        + wrap("publisher-name", one("./publisherName"))
        + (f'<pub-id pub-id-type="doi">{esc(doi)}</pub-id>' if doi else "")
        + "".join(
            f'<pub-id pub-id-type="accession">{esc(_tei_squish(_text(a)))}</pub-id>'
            for a in _all(cit, "./accessionId")
        )
        + "".join(f'<ext-link href="{_tei_attr(u)}">{esc(u)}</ext-link>' for u in urls)
        + "</element-citation>"
        + (
            f'<mixed-citation specific-use="source-text">{esc(printed)}</mixed-citation>'
            if printed
            else ""
        )
    )
    return f'<ref id="{rid}">{cit_xml}</ref>'


_SEC_TYPES = {
    "introduction": "intro", "materialsAndMethods": "materials|methods",
    "methods": "methods", "results": "results", "discussion": "discussion",
    "conclusions": "conclusions", "conclusion": "conclusions",
    "acknowledgments": "acknowledgments", "conflictOfInterest": "COI-statement",
    "dataAvailability": "data-availability", "dataAccess": "data-availability",
    "authorContributions": "author-contributions", "funding": "funding",
    "ethics": "ethics-statement", "transparentPeerReview": "peer-review",
}  # fmt: skip
_STMT_TYPES = (
    "acknowledgments", "COI-statement", "data-availability", "peer-review",
    "author-contributions", "funding", "ethics-statement",
)  # fmt: skip


def _wiley_to_jats(xml: Any) -> str:
    """Port of ``.wiley_to_jats()``: a Wiley XML article as a JATS string."""
    comp = xml.getroot() if hasattr(xml, "getroot") else xml
    header = _first(comp, "./header")
    body = _first(comp, "./body")
    product = _first(header, "./publicationMeta[@level='product']")
    part = _first(header, "./publicationMeta[@level='part']")
    unit = _first(header, "./publicationMeta[@level='unit']")
    cm = _first(header, "./contentMeta")
    esc = _tei_esc
    wrap = _xml_wrap
    txt = _xml_text1

    def attr1(node: Any, xpath: str, a: str) -> str | None:
        return _attr(_first(node, xpath), a)

    # the kind of each id a link can point to ----
    kind: dict[str, str] = {}
    for xpath, t in (
        ("//bib", "bibr"),
        ("//figure", "fig"),
        ("//tabular | //tabularFixed", "table"),
        ("//tabular//note | //tabularFixed//note", "table-fn"),
        ("//body//note[not(ancestor::tabular) and not(ancestor::tabularFixed)]", "fn"),
        ("//displayedItem", "disp-formula"),
        ("//section", "sec"),
        ("//supportingInfoItem", "supplementary-material"),
        ("//feature", "boxed-text"),
        ("//appendix", "app"),
    ):
        for n in _all(comp, xpath):
            i = _wly_id(n)
            if i is not None:
                kind.setdefault(i, t)

    # people and affiliations ----
    contribs = []
    for cr in _all(cm, "./creators/creator"):
        role = _attr(cr, "creatorRole") or "author"
        rid = [
            r for r in strsplit((_attr(cr, "affiliationRef") or "").replace("#", ""), "\\s+") if r
        ]
        orcid = attr1(cr, "./idGroup/id[@type='orcid']", "value")
        grp = txt(cr, "./groupName")
        if grp:
            name = wrap("collab", grp)
        else:
            family = str(
                trimws(
                    f"{txt(cr, './personName/familyNamePrefix')} {txt(cr, './personName/familyName')}"
                )
            )
            name = (
                "<name>"
                + wrap("surname", family)
                + wrap("given-names", txt(cr, "./personName/givenNames"))
                + wrap("suffix", txt(cr, "./personName/nameSuffix"))
                + "</name>"
            )
        # editor -> "Editor", guestEditor -> "Guest editor"
        role_name = ""
        if role != "author":
            r = str(gsub("([a-z])([A-Z])", "\\1 \\2", role)).lower()
            role_name = r[:1].upper() + r[1:]
        contribs.append(
            f'<contrib contrib-type="{"author" if role == "author" else "editor"}"'
            + (' corresp="yes"' if _attr(cr, "corresponding") == "yes" else "")
            + ">"
            + (
                f'<contrib-id contrib-id-type="orcid">{esc(orcid)}</contrib-id>'
                if orcid is not None
                else ""
            )
            + name
            + wrap("email", txt(cr, "./contactDetails/email"))
            + (wrap("role", role_name) if role_name else "")
            + "".join(f'<xref ref-type="aff" rid="{_tei_attr(r)}"/>' for r in rid)
            + "</contrib>"
        )
    has_editor = bool(_all(cm, "./creators/creator[@creatorRole and not(@creatorRole='author')]"))
    affs = []
    for a in _all(cm, "./affiliationGroup/affiliation"):
        parts = [_tei_squish(_text(p)) for p in _all(a, ".//*[not(*)]")]
        affs.append(
            f'<aff id="{_tei_attr(_wly_id(a) or "")}">{esc(", ".join(p for p in parts if p))}</aff>'
        )

    # notes about the article in the header ----
    author_notes: list[str] = []
    funding_stmt: list[str] = []
    corr = _first(unit, "./correspondenceTo")
    if corr is not None:
        lines = [_tei_squish(_text(x)) for x in _all(corr, ".//line")]
        lines = [x for x in lines if x and not grepl("^correspondence$", x, ignore_case=True)]
        emails = [_tei_squish(_text(e)) for e in _all(corr, ".//email")]
        # the lines hold the addresses: each is tagged where it stands
        corr_text = esc("; ".join(lines))
        for e in dict.fromkeys(esc(e) for e in emails if e):
            tagged = f"<email>{e}</email>"
            if e in corr_text:
                corr_text = corr_text.replace(e, tagged, 1)
            else:
                corr_text = f"{corr_text} {tagged}"
        author_notes.append(f"<corresp>{corr_text}</corresp>")
    for n in _all(header, "./noteGroup/note"):
        ntype = _attr(n, "type") or "other"
        ps = [x for x in (_tei_squish(_text(p)) for p in _all(n, ".//p")) if x]
        # half of these notes have their words in no paragraph
        if not ps:
            ps = [_tei_squish(_text(n))]
        if not ps[0]:
            continue
        if ntype == "funding":
            # the first paragraph is the heading "Funding information"
            if len(ps) > 1 and grepl("^funding( information)?$", ps[0], ignore_case=True):
                ps = ps[1:]
            funding_stmt.append(" ".join(ps))
        elif ntype == "handlingEditor":
            # the editor is also a creator when the file names one: then the note has a type that
            # is not read as a contributor again
            t = str(
                gsub(
                    "^\\s*handling editor\\s*:?\\s*|\\s*handling editor\\s*$",
                    "",
                    " ".join(ps),
                    ignore_case=True,
                )
            )
            fn_type = "handling-editor" if has_editor else "edited-by"
            author_notes.append(f'<fn fn-type="{fn_type}"><p>Handling Editor: {esc(t)}</p></fn>')
        else:
            fn_type = "equal" if ntype == "equal" else "other"
            author_notes.append(f'<fn fn-type="{fn_type}"><p>{esc(" ".join(ps))}</p></fn>')

    # keywords, subjects, funding, supporting information ----
    kwd_groups = []
    for g in _all(cm, "./keywordGroup"):
        gtype = _attr(g, "type")
        terms = "".join(wrap("kwd", _tei_squish(_text(k))) for k in _all(g, "./keyword"))
        gattr = (
            f' kwd-group-type="{_tei_attr(gtype)}"'
            if gtype is not None and gtype != "author"
            else ""
        )
        kwd_groups.append(f"<kwd-group{gattr}>{terms}</kwd-group>")

    def subj(stype: str, xpath: str) -> str:
        s = [x for x in (_tei_squish(_text(n)) for n in _all(unit, xpath)) if x]
        if not s:
            return ""
        return (
            f'<subj-group subj-group-type="{stype}">'
            + "".join(f"<subject>{esc(x)}</subject>" for x in s)
            + "</subj-group>"
        )

    categories = (
        subj("heading", "./titleGroup/title[@type='articleCategory']")
        + subj("toc-heading", "./titleGroup/title[starts-with(@type, 'tocHeading')]")
        + subj("subject", "./subjectInfo/subject")
    )
    awards = []
    for f in _all(cm, "./fundingInfo"):
        name = txt(f, "./fundingAgency")
        if not name:
            continue
        fdoi = attr1(f, "./fundingAgency", "funderDoi")
        ids = "".join(wrap("award-id", _tei_squish(_text(a))) for a in _all(f, "./fundingNumber"))
        inst = (
            f'<institution-id institution-id-type="doi">{esc(fdoi)}</institution-id>'
            if fdoi is not None
            else ""
        )
        awards.append(
            "<award-group><funding-source><institution-wrap>"
            f"<institution>{esc(name)}</institution>{inst}</institution-wrap></funding-source>{ids}</award-group>"
        )
    funding_xml = ""
    if awards or funding_stmt:
        stmts = funding_stmt or [""]  # paste0() of no statement still writes one element
        funding_xml = (
            "<funding-group>"
            + "".join(awards)
            + "".join(f"<funding-statement>{esc(s)}</funding-statement>" for s in stmts)
            + "</funding-group>"
        )
    supp = []
    for s in _all(cm, "./supportingInformation/supportingInfoItem"):
        href = attr1(s, "./mediaResource", "href")
        mt = strsplit(attr1(s, "./mediaResource", "mimeType") or "", "/", fixed=True)
        cap = txt(s, "./caption")
        supp.append(
            f'<supplementary-material id="{_tei_attr(_wly_id(s) or "")}"'
            + (f' href="{_tei_attr(href)}"' if href is not None else "")
            + (
                f' mimetype="{_tei_attr(mt[0])}" mime-subtype="{_tei_attr(mt[1])}"'
                if len(mt) == 2
                else ""
            )
            + ">"
            + (f"<caption><p>{esc(cap)}</p></caption>" if cap else "")
            + "</supplementary-material>"
        )

    # dates, copyright, licence, counts ----
    events = _all(unit, "./eventGroup/event")

    def ev(*types: str) -> str | None:
        d = [x for e in events if _attr(e, "type") in types if (x := _attr(e, "date")) is not None]
        return d[-1] if d else None

    history = (
        _wly_date("date", "date-type", "received", ev("manuscriptReceived"))
        + _wly_date("date", "date-type", "rev-recd", ev("manuscriptRevised"))
        + _wly_date("date", "date-type", "accepted", ev("manuscriptAccepted"))
    )
    if history:
        history = f"<history>{history}</history>"
    first_online = ev("firstOnline")
    if first_online is None:
        first_online = ev("publishedOnlineEarlyUnpaginated", "publishedOnlineFinalForm")
    pub_dates = _wly_date("pub-date", "pub-type", "epub", first_online) + _wly_date(
        "pub-date", "pub-type", "ppub", attr1(part, "./coverDate", "startDate")
    )
    copyright_ = txt(unit, "./copyright") or txt(part, "./copyright")
    cy = regextract("(1[89]|20)[0-9]{2}", copyright_)
    holder = str(sub("^.*?(1[89]|20)[0-9]{2}\\s*", "", copyright_))
    holder = str(trimws(sub("\\..*$", "", holder)))
    legal = _first(unit, "./legalStatement")
    license_ = ""
    if legal is not None:
        href = attr1(legal, ".//link | .//url", "href")
        license_ = (
            "<license"
            + (f' href="{_tei_attr(href)}"' if href is not None else "")
            + f"><license-p>{esc(_tei_squish(_text(legal)))}</license-p></license>"
        )

    def count_xml(wtype: str, jtype: str) -> str:
        n = attr1(cm, f"./countGroup/count[@type='{wtype}']", "number")
        if n is None:
            n = attr1(unit, f"./countGroup/count[@type='{wtype}']", "number")
        return "" if n is None else f'<{jtype} count="{_tei_attr(n)}"/>'

    counts = (
        count_xml("figureTotal", "fig-count")
        + count_xml("tableTotal", "table-count")
        + count_xml("referenceTotal", "ref-count")
        + count_xml("pageTotal", "page-count")
        + count_xml("wordTotal", "word-count")
    )

    # the peer review history, when the article links to it ----
    review_links = [
        h
        for n in _all(
            comp,
            "//section[@type='transparentPeerReview']//url | "
            "//section[@type='transparentPeerReview']//link[not(starts-with(@href, '#'))]",
        )
        if (h := _attr(n, "href")) is not None
    ]
    related = "".join(
        f'<related-article related-article-type="peer-review-report" href="{_tei_attr(h)}"/>'
        for h in dict.fromkeys(review_links)
    )

    # the text, renamed to JATS ----
    _wly_rename(comp, kind)
    lang = _attr(comp, "xml-lang") or _attr(comp, "lang") or "en"
    abstracts = []
    for a in _all(cm, "./abstractGroup/abstract"):
        atype = _attr(a, "type") or "main"
        alang = _attr(a, "xml-lang") or _attr(a, "lang") or lang
        _remove_all(_all(a, "./title"))
        inner = _wly_inner(a)
        if not _tei_squish(_text(a)):
            abstracts.append("")
        elif atype == "main" and alang != lang:
            abstracts.append(
                f'<trans-abstract xml:lang="{_tei_attr(alang)}">{inner}</trans-abstract>'
            )
        else:
            at = f' abstract-type="{_tei_attr(atype)}"' if atype != "main" else ""
            abstracts.append(f"<abstract{at}>{inner}</abstract>")
    # the main abstract first: the JATS reader takes the one without a type
    abstracts.sort(key=lambda x: not x.startswith("<abstract>"))

    title_node = _first(cm, "./titleGroup/title[@type='main']")
    if title_node is None:
        title_node = _first(cm, "./titleGroup/title")
    subtitle_node = _first(cm, "./titleGroup/title[@type='subtitle' or @type='sub']")

    back: list[str] = []
    notes: list[str] = []
    refs: list[str] = []
    sections = ""
    if body is not None:
        # an element around the sections (<letter>, with opening and closing sections) is no part
        # of the text's structure: its contents take its place, or the letter would be left out
        for w in _all(body, "./*[section and not(self::section or self::appendix)]"):
            _unwrap(w)
        # floats as JATS elements, in their place
        for f in _all(body, ".//figure"):
            _replace(f, _parse(_wly_figure(f)))
        for tb in _all(body, ".//tabular | .//tabularFixed"):
            _replace(tb, _parse(_wly_table(tb)))
        # notes: the text's footnotes and endnotes, read from the back matter
        for n in _all(body, ".//note[not(ancestor::table-wrap)]"):
            n.tag = "fn"
            notes.append(_xml_string(n))
        _remove_all(
            _all(body, ".//fn[not(ancestor::table-wrap)] | .//noteGroup[not(ancestor::table-wrap)]")
        )
        refs = [_wly_ref(b) for b in _all(body, ".//bibliography//bib")]
        _remove_all(_all(body, ".//bibliography"))
        # appendices
        for ap in _all(body, ".//appendix"):
            title = _first(ap, "./titleGroup/title[@type='main'] | ./title[@type='main']")
            head = "Appendix" if title is None else _tei_squish(_text(title))
            _remove_all(_all(ap, "./titleGroup | ./title"))
            for s in _all(ap, ".//section"):
                s.tag = "sec"
            ap.tag = "app"
            t = _insert_first(ap, "title")
            t.text = head
            back.append(f"<app-group>{_xml_string(ap)}</app-group>")
            _remove(ap)
        # sections, with their declared type in JATS's words
        for s in _all(body, ".//section"):
            stype = _attr(s, "type")
            s.tag = "sec"
            if stype is not None:
                s.set("sec-type", _SEC_TYPES.get(stype, stype))
            if "type" in s.attrib:
                del s.attrib["type"]
        # statements are back matter; "Open Research" only groups them
        for o in _all(body, ".//sec[@sec-type='openResearch']"):
            own_ps = _all(o, "./p")
            if own_ps:
                h = txt(o, "./title")
                back.append(
                    f'<sec sec-type="open-research"><title>{esc(h or "Open Research")}</title>'
                    + "".join(_xml_string(p) for p in own_ps)
                    + "</sec>"
                )
            for s in _all(o, "./sec"):
                c = copy.deepcopy(s)
                c.tail = None
                o.addprevious(c)
            _remove(o)
        for s in _all(body, ".//sec[@sec-type]"):
            st = _attr(s, "sec-type")
            if st not in _STMT_TYPES:
                continue
            if st == "acknowledgments":
                s.tag = "ack"
            back.append(_xml_string(s))
            _remove(s)
        sections = "\n".join(_xml_string(c) for c in _children(body))

    # metadata ----
    doi = txt(unit, "./doi")
    issn_e = txt(product, "./issn[@type='electronic']")
    issn_p = txt(product, "./issn[@type='print']")

    def num(node: Any, ntype: str) -> str:
        return txt(node, f"./numberingGroup/numbering[@type='{ntype}']")

    elocator = attr1(unit, "./idGroup/id[@type='eLocator']", "value") or ""
    unit_type = _attr(unit, "type") or ""
    category = txt(unit, "./titleGroup/title[@type='articleCategory']")
    if unit_type in ("", "article") and category:
        art_type = str(gsub("[^a-z]+", "-", category.lower()))
    else:
        art_type = str(gsub("([a-z])([A-Z])", "\\1-\\2", unit_type)).lower()
    front = (
        "<front><journal-meta><journal-title-group>"
        + wrap("journal-title", txt(product, "./titleGroup/title[@type='main']"))
        + wrap("abbrev-journal-title", txt(product, "./titleGroup/title[@type='short']"))
        + "</journal-title-group>"
        + (f'<issn pub-type="epub">{esc(issn_e)}</issn>' if issn_e else "")
        + (f'<issn pub-type="ppub">{esc(issn_p)}</issn>' if issn_p else "")
        + "</journal-meta><article-meta>"
        + (f'<article-id pub-id-type="doi">{esc(doi)}</article-id>' if doi else "")
        + (f"<article-categories>{categories}</article-categories>" if categories else "")
        + f"<title-group><article-title>{_wly_inner(title_node)}</article-title>"
        + (f"<subtitle>{_wly_inner(subtitle_node)}</subtitle>" if subtitle_node is not None else "")
        + "</title-group><contrib-group>"
        + "".join(contribs)
        + "</contrib-group>"
        + "".join(affs)
        + (f"<author-notes>{''.join(author_notes)}</author-notes>" if author_notes else "")
        + pub_dates
        + wrap("volume", num(part, "journalVolume"))
        + wrap("issue", num(part, "journalIssue"))
        + wrap("fpage", num(unit, "pageFirst"))
        + wrap("lpage", num(unit, "pageLast"))
        + wrap("elocation-id", elocator)
        + history
        + "<permissions>"
        + wrap("copyright-statement", copyright_)
        + (wrap("copyright-year", cy) if cy is not None else "")
        + (wrap("copyright-holder", holder) if holder and copyright_ else "")
        + license_
        + "</permissions>"
        + related
        + "".join(a for a in abstracts if a)
        + "".join(kwd_groups)
        + funding_xml
        + (f"<counts>{counts}</counts>" if counts else "")
        + "</article-meta></front>"
    )
    version = _attr(comp, "version") or "unknown"
    return (
        f'<article dtd-version="{_tei_attr("wileyml-" + version)}" xml:lang="{_tei_attr(lang)}"'
        + (f' article-type="{_tei_attr(art_type)}"' if art_type else "")
        + ">"
        + front
        + f"<body>{sections}</body><back>"
        + "\n".join(back)
        + (f"<fn-group>{chr(10).join(notes)}</fn-group>" if notes else "")
        + "<ref-list>"
        + "\n".join(refs)
        + "</ref-list></back><floats-group>"
        + "\n".join(supp)
        + "</floats-group></article>"
    )


def _wiley_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.wiley_to_bibr12()``: a Wiley full-text XML file as a paper."""
    from lxml import etree

    from metacheck.io.jats import _jats_to_bibr12

    jats = _wiley_to_jats(_elsevier_read(xml_path))
    parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
    xml = etree.ElementTree(etree.fromstring(jats.encode("utf-8"), parser))
    return _jats_to_bibr12(xml_path, xml=xml, input_format="xml", producer="wiley")
