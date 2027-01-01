"""Publisher XML: Elsevier's full-text XML, read as JATS.

Port of ``R/import-elsevier.R`` (metacheck 0.5.2). Elsevier delivers full text (its
Article Retrieval API, and the text-mining links it registers with Crossref) in its
own XML: a ``<full-text-retrieval-response>`` with the article in Elsevier's journal
article DTD (the ce:, ja: and sb: elements). The article is translated into JATS,
element by element (ce:section is a JATS ``<sec>``, ce:cross-ref an ``<xref>``,
sb:reference an ``<element-citation>``), and read as JATS from there
(:func:`metacheck.io.jats._jats_to_bibr12`).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacheck._r import grepl, gsub, regextract, strsplit
from metacheck.io.jats import (
    _all,
    _attr,
    _children,
    _copy,
    _first,
    _move,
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


def _na(x: str | None) -> str:
    """R's ``sprintf("%s", x)`` of an attribute that can be missing."""
    return "NA" if x is None else x


def _elsevier_read(path: str | os.PathLike[str]) -> Any:
    """Port of ``.elsevier_read()``: Elsevier XML with its namespace prefixes removed
    (from element names; written into attribute names, xlink:href -> xlink-href)."""
    from lxml import etree

    txt = Path(path).read_bytes().decode("utf-8", errors="replace")
    txt = str(gsub('\\sxmlns(:[A-Za-z0-9_.-]+)?="[^"]*"', "", txt, perl=True))
    txt = str(gsub("<(/?)[A-Za-z0-9_.-]+:([A-Za-z0-9_.-]+)", "<\\1\\2", txt, perl=True))
    attr_rx = "(<[^<>]*?)\\s([A-Za-z0-9_.-]+):([A-Za-z0-9_.-]+)="
    txt = str(gsub(attr_rx, "\\1 \\2-\\3=", txt, perl=True))
    for _ in range(5):
        new = str(gsub(attr_rx, "\\1 \\2-\\3=", txt, perl=True))
        if new == txt:
            break
        txt = new
    parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
    return etree.ElementTree(etree.fromstring(txt.encode("utf-8"), parser))


def _set_name(el: Any, name: str) -> None:
    el.tag = name


def _els_cals_to_xhtml(tgroup: Any) -> None:
    """Port of ``.els_cals_to_xhtml()``: a CALS table (tgroup/row/entry) as XHTML (tr/td)."""
    cols = [_attr(c, "colname") for c in _all(tgroup, "./colspec")]

    def match(x: str | None) -> int | None:
        return cols.index(x) if x is not None and x in cols else None

    for entry in _all(tgroup, ".//entry"):
        st, en = match(_attr(entry, "namest")), match(_attr(entry, "nameend"))
        if st is not None and en is not None and en > st:
            entry.set("colspan", str(en - st + 1))
        try:
            mr: int | None = int(_attr(entry, "morerows") or "")
        except ValueError:
            mr = None
        if mr is not None and mr > 0:
            entry.set("rowspan", str(mr + 1))
        _set_name(entry, "th" if _all(entry, "ancestor::thead") else "td")
    for row in _all(tgroup, ".//row"):
        _set_name(row, "tr")
    _remove_all(_all(tgroup, "./colspec | ./spanspec"))
    _set_name(tgroup, "table")


def _els_boxes(art: Any, body: Any, floats: Any) -> None:
    """Port of ``.els_boxes()``: Elsevier's boxes in the text, in the form of a JATS box.

    A box stands among the floats, and ``<float-anchor>`` marks its place in the text. It goes
    after the paragraph with its first anchor, or at the end of the text when it has none. A figure
    or table inside a box joins the other floats.
    """
    if body is None:
        return
    for box in _all(floats, "./textbox"):
        box_id = _attr(box, "id")
        anchor = next(
            (a for a in _all(body, ".//float-anchor") if _attr(a, "refid") == box_id), None
        )
        if anchor is not None:
            paragraph = _all(anchor, "ancestor::*[self::para or self::display]")
            _move(box, (paragraph[0] if paragraph else anchor).addnext)
        elif (end := _first(body, "./sections")) is not None:
            _move(box, end.append)
    if floats is not None:
        for f in _all(art, ".//textbox//figure | .//textbox//table[caption or label]"):
            _move(f, floats.append)
    for box in _all(art, ".//textbox"):
        # the caption is the box's title
        caption = _first(box, "./caption")
        if caption is not None:
            title = _tei_squish(_text(caption))
            for c in _children(caption):
                _remove(c)
            _add_child(caption, "title").text = title
        # its paragraphs and sections stand in it directly
        while (wrapper := _first(box, "./textbox-body | ./sections")) is not None:
            _unwrap(wrapper)


def _add_child(parent: Any, name: str) -> Any:
    from lxml import etree

    return etree.SubElement(parent, name)


def _els_rename(art: Any, kind: Mapping[str, str]) -> None:
    """Port of ``.els_rename()``: Elsevier's body elements renamed to JATS's, in place."""

    def ren(xpath: str, name: str) -> None:
        for n in _all(art, xpath):
            _set_name(n, name)

    # formulas: displayed ones in <display>, the rest inline
    for f in _all(art, ".//formula"):
        parent = f.getparent()
        disp = parent is not None and _name(parent) == "display"
        _set_name(f, "disp-formula" if disp else "inline-formula")
    # cross-references: JATS names the kind of target
    for x in _all(art, ".//cross-ref | .//cross-refs"):
        refid = _attr(x, "refid")
        rid = ["NA"] if refid is None else strsplit(refid, "\\s+")
        types = [kind[r] for r in rid if r in kind]
        _set_name(x, "xref")
        x.set("rid", " ".join(rid))
        if types:
            x.set("ref-type", types[0])
    for x in _all(art, ".//inter-ref"):
        _set_name(x, "ext-link")
        x.set("href", _na(_attr(x, "xlink-href")))
    # a non-breaking or thin space element is a space
    for x in _all(art, ".//hsp | .//vsp"):
        _set_name(x, "x")
        for c in list(x):
            x.remove(c)
        x.text = " "
    _remove_all(_all(art, ".//float-anchor | .//e-component | .//alt-text"))
    for tg in _all(art, ".//tgroup"):
        _els_cals_to_xhtml(tg)
    ren(".//section", "sec")
    ren(".//section-title", "title")
    ren(".//para | .//simple-para | .//note-para", "p")
    ren(".//inf", "sub")
    ren(".//small-caps", "sc")
    ren(".//footnote | .//table-footnote", "fn")
    ren(".//display | .//enunciation | .//textbox-body", "x")
    ren(".//textbox", "boxed-text")


_ART_TYPES = {
    "fla": "research-article",
    "rev": "review-article",
    "sco": "brief-report",
    "edi": "editorial",
    "err": "correction",
    "dis": "discussion",
}


def _elsevier_to_jats(xml: Any) -> str:
    """Port of ``.elsevier_to_jats()``: an Elsevier full-text response as a JATS string."""
    root = xml.getroot() if hasattr(xml, "getroot") else xml
    core = _first(root, "//coredata")
    art = _first(root, "//serial-item/*[1] | //nonserial-item/*[1]")
    if art is None:
        raise ValueError("the Elsevier XML has no article text (originalText), only its metadata")
    # a short article (an editorial, a correction) has a simple-head and -tail
    head = _first(art, "./head | ./simple-head | ./book-review-head")
    body = _first(art, "./body")
    tail = _first(art, "./tail | ./simple-tail")
    floats = _first(art, "./floats")
    esc = _tei_esc
    wrap = _xml_wrap

    # the kind of each id a cross-reference can point to
    kind: dict[str, str] = {}
    for xpath, t in (
        (".//bib-reference", "bibr"),
        (".//figure", "fig"),
        (".//table", "table"),
        (".//footnote", "fn"),
        (".//formula", "disp-formula"),
    ):
        for n in _all(art, xpath):
            i = _attr(n, "id")
            if i is not None:
                kind.setdefault(i, t)

    # authors and affiliations (before renaming) ----
    contribs: list[str] = []
    affs: list[str] = []
    for g in _all(head, "./author-group"):
        group_affs = [_attr(a, "id") for a in _all(g, "./affiliation")]
        for a in _all(g, "./affiliation"):
            txt = _xml_text1(a, "./textfn")
            if not txt:
                tmp = _copy(a)
                _remove_all(_all(tmp, "./label"))
                txt = _tei_squish(_text(tmp))
            affs.append(f'<aff id="{_tei_attr(_na(_attr(a, "id")))}">{esc(txt)}</aff>')
        for au in _all(g, "./author"):
            rid = [
                r
                for c in _all(au, "./cross-ref")
                if (v := _attr(c, "refid")) is not None
                for r in strsplit(v, "\\s+")
            ]
            # an author who points to none of the group's affiliations has them all
            if not any(r in group_affs for r in rid):
                rid += [x for x in group_affs if x is not None]
            orcid = _attr(au, "orcid")
            email = _xml_text1(au, "./e-address[@type='email' or not(@type)]")
            roles = []
            for r in _all(au, "./contributor-role"):
                uri = _attr(r, "role")
                vocab = f' vocab-term-identifier="{_tei_attr(uri)}"' if uri is not None else ""
                roles.append(f"<role{vocab}>{esc(_tei_squish(_text(r)))}</role>")
            contribs.append(
                '<contrib contrib-type="author"><name>'
                + wrap("surname", _xml_text1(au, "./surname"))
                + wrap("given-names", _xml_text1(au, "./given-name"))
                + "</name>"
                + (
                    f'<contrib-id contrib-id-type="orcid">{esc(orcid)}</contrib-id>'
                    if orcid
                    else ""
                )
                + wrap("email", email)
                + "".join(roles)
                + "".join(f'<xref ref-type="aff" rid="{_tei_attr(r)}"/>' for r in rid)
                + "</contrib>"
            )

    # references (before renaming) ----
    refs = [_els_reference(b) for b in _all(art, ".//bib-reference")]

    # abstract and keywords (before renaming) ----
    abstracts = _all(head, "./abstract")
    cls = [_attr(a, "class") for a in abstracts]
    main = [a for a, c in zip(abstracts, cls, strict=True) if c in ("author", None)]
    if not main:
        main = [
            a
            for a, c in zip(abstracts, cls, strict=True)
            if c not in ("author-highlights", "graphical", "teaser")
        ]
    kwd = [
        wrap("kwd", _tei_squish(_text(k)))
        for k in _all(head, "./keywords[not(@class) or @class='keyword']/keyword")
    ]
    # other keyword groups (JEL codes) are subject terms
    other_kwd = []
    for g in _all(head, "./keywords[@class and not(@class='keyword')]"):
        terms = "".join(wrap("kwd", _tei_squish(_text(k))) for k in _all(g, "./keyword"))
        other_kwd.append(
            f'<kwd-group kwd-group-type="{_tei_attr(_na(_attr(g, "class")).lower())}">{terms}</kwd-group>'
        )

    # dates, copyright, handling editor, funders (before renaming) ----
    def date_xml(name: str, dtype: str) -> str:
        d = _all(head, f"./{name}")
        if not d:
            return ""
        last = d[-1]  # the last revision
        y = _attr(last, "year")
        if y is None:
            return ""
        day, month = _attr(last, "day"), _attr(last, "month")
        return (
            f'<date date-type="{dtype}">'
            + (wrap("day", day) if day is not None else "")
            + (wrap("month", month) if month is not None else "")
            + f"<year>{esc(y)}</year></date>"
        )

    history = date_xml("date-received", "received") + date_xml("date-revised", "rev-recd")
    history += date_xml("date-accepted", "accepted")
    if history:
        history = f"<history>{history}</history>"
    cr = _first(art, "./item-info/copyright")
    copyright_xml = (
        wrap("copyright-statement", _xml_text1(core, "./copyright"))
        + (
            wrap("copyright-year", _attr(cr, "year") or "")
            if cr is not None and _attr(cr, "year") is not None
            else ""
        )
        + (wrap("copyright-holder", _tei_squish(_text(cr))) if cr is not None else "")
    )
    header_notes = []
    for m in _all(head, "./miscellaneous"):
        t = _tei_squish(_text(m))
        if t:
            editor = grepl("^(handling|associate|action|guest)? ?editor", t, ignore_case=True)
            fn_type = "edited-by" if editor else "other"
            header_notes.append(f'<fn fn-type="{fn_type}"><p>{esc(t)}</p></fn>')
    funders = []
    for f in _all(root, "//funding-list/funding"):
        name = _xml_text1(f, "./funding-agency") or _xml_text1(f, "./funding-agency-matched-string")
        if not name:
            continue
        # SciVal's funder ids are the Crossref Funder Registry's
        fid = regextract("[0-9]{9,}$", _xml_text1(f, "./funding-agency-id"))
        awards = "".join(wrap("award-id", _tei_squish(_text(a))) for a in _all(f, "./funding-id"))
        inst_id = (
            f'<institution-id institution-id-type="doi">10.13039/{fid}</institution-id>'
            if fid
            else ""
        )
        funders.append(
            "<award-group><funding-source><institution-wrap>"
            f"<institution>{esc(name)}</institution>{inst_id}</institution-wrap></funding-source>"
            f"{awards}</award-group>"
        )
    funding_xml = f"<funding-group>{''.join(funders)}</funding-group>" if funders else ""

    # declared section roles become JATS section types
    for s in _all(art, ".//section[@role]"):
        s.set("sec-type", _attr(s, "role") or "")
    # supplementary components: their label and description, before the renaming
    # drops them from the text
    supp = []
    for e in _all(art, ".//e-component"):
        alt = _xml_text1(e, "./alt-text")
        cap = f"<caption><p>{esc(alt)}</p></caption>" if alt else ""
        supp.append(
            f"<supplementary-material>{wrap('label', _xml_text1(e, './label'))}{cap}</supplementary-material>"
        )

    # the article's own elements, renamed to JATS ----
    _els_boxes(art, body, floats)
    _els_rename(art, kind)
    for a in main:
        _remove_all(_all(a, "./title"))  # "Abstract"
        for s in _all(a, "./abstract-sec"):
            _set_name(s, "sec")
    abstract = (
        "<abstract>" + "".join(_xml_string(c) for c in _children(main[0])) + "</abstract>"
        if main
        else ""
    )

    # the notes about the authors and the article: footnotes to the title, correspondence,
    # footnotes to the authors ----
    # (a correspondence may repeat its text as a tagged address: only the text)
    corresp = [
        f"<corresp>{wrap('label', _xml_text1(n, './label'))}{esc(_xml_text1(n, './text'))}</corresp>"
        for n in _all(head, "./author-group/correspondence")
    ]
    for n in _all(head, "./article-footnote"):
        _set_name(n, "fn")
    author_fns = [_xml_string(n) for n in _all(head, "./fn | ./author-group/fn")]
    author_notes = "".join([*corresp, *author_fns, *header_notes])

    # statements and back matter
    back: list[str] = []
    for n in _all(tail, "./biography"):
        _set_name(n, "bio")
        back.append(_xml_string(n))
    for xpath, stype in (
        (".//data-availability", "data-availability"),
        (".//conflict-of-interest", "COI-statement"),
    ):
        for n in _all(art, xpath):
            _set_name(n, "sec")
            n.set("sec-type", stype)
            back.append(_xml_string(n))
    for a in _all(art, ".//acknowledgment"):
        _set_name(a, "ack")
        back.append(_xml_string(a))
    for ap in _all(art, ".//appendices"):
        for s in _all(ap, "./sec"):
            _set_name(s, "app")
        _set_name(ap, "app-group")
        back.append(_xml_string(ap))
    sections = "" if body is None else "\n".join(_xml_string(n) for n in _all(body, "./sections/*"))

    # floats ----
    float_jats = []
    for f in _children(floats):
        name = _name(f)
        fid_attr = _tei_attr(_na(_attr(f, "id")))
        label = _xml_text1(f, "./label")
        capn = _first(f, "./caption")
        cap = (
            ""
            if capn is None
            else "<caption>" + "".join(_xml_string(c) for c in _children(capn)) + "</caption>"
        )
        if name == "figure":
            float_jats.append(f'<fig id="{fid_attr}">{wrap("label", label)}{cap}</fig>')
        elif name == "table":
            tab = _first(f, "./table")
            foot_nodes = _all(f, "./legend | ./fn")
            foot = ""
            if foot_nodes:
                for x in foot_nodes:
                    _set_name(x, "fn")
                foot = (
                    "<table-wrap-foot>"
                    + "".join(_xml_string(x) for x in foot_nodes)
                    + "</table-wrap-foot>"
                )
            float_jats.append(
                f'<table-wrap id="{fid_attr}">{wrap("label", label)}{cap}'
                + ("" if tab is None else _xml_string(tab))
                + f"{foot}</table-wrap>"
            )
        else:
            float_jats.append("")

    # metadata ----
    def ct(name: str) -> str:
        return _xml_text1(core, f"./{name}")

    doi = ct("doi")
    date = ct("coverDate")
    lic = _xml_text1(core, "./openaccessUserLicense")
    pmid = _xml_text1(root, "//pubmed-id")
    issn = ct("issn")
    if grepl("^[0-9]{7}[0-9Xx]$", issn):
        issn = f"{issn[:4]}-{issn[4:8]}"
    pub_date = ""
    if grepl("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", date):
        pub_date = (
            f'<pub-date pub-type="ppub"><day>{date[8:10]}</day><month>{date[5:7]}</month>'
            f"<year>{date[:4]}</year></pub-date>"
        )
    title_node = _first(head, "./title")
    title = esc(ct("title")) if title_node is None else _xml_contents_string(title_node)
    front = (
        "<front><journal-meta><journal-title-group>"
        + wrap("journal-title", ct("publicationName"))
        + "</journal-title-group>"
        + (f'<issn pub-type="epub">{esc(issn)}</issn>' if issn else "")
        + "<publisher>"
        + wrap("publisher-name", ct("publisher"))
        + "</publisher></journal-meta><article-meta>"
        + (f'<article-id pub-id-type="doi">{esc(doi)}</article-id>' if doi else "")
        + (f'<article-id pub-id-type="pmid">{esc(pmid)}</article-id>' if pmid else "")
        + f"<title-group><article-title>{title}</article-title></title-group>"
        + "<contrib-group>"
        + "".join(contribs)
        + "</contrib-group>"
        + "".join(affs)
        + (f"<author-notes>{author_notes}</author-notes>" if author_notes else "")
        + pub_date
        + wrap("volume", ct("volume"))
        + wrap("issue", ct("issueIdentifier"))
        + wrap("fpage", ct("startingPage"))
        + wrap("lpage", ct("endingPage"))
        + history
        + "<permissions>"
        + copyright_xml
        + (f'<license href="{_tei_attr(lic)}"/>' if lic else "")
        + "</permissions>"
        + abstract
        + (f"<kwd-group>{''.join(kwd)}</kwd-group>" if kwd else "")
        + "".join(other_kwd)
        + funding_xml
        + "</article-meta></front>"
    )
    version = _attr(art, "version")
    sub_type = _attr(art, "docsubtype")
    art_type = None if sub_type is None else _ART_TYPES.get(sub_type, sub_type)
    return (
        f'<article dtd-version="{_tei_attr(version if version is not None else "unknown")}"'
        + (f' article-type="{_tei_attr(art_type)}"' if art_type is not None else "")
        + ">"
        + front
        + f"<body>{sections}</body>"
        + "<back>"
        + "\n".join(back)
        + "<ref-list>"
        + "\n".join(refs)
        + "</ref-list></back>"
        + "<floats-group>"
        + "\n".join(float_jats)
        + "\n".join(supp)
        + "</floats-group></article>"
    )


def _els_reference(b: Any) -> str:
    """One Elsevier ``<bib-reference>`` as a JATS ``<ref>`` (structured, and as printed)."""
    esc = _tei_esc
    wrap = _xml_wrap
    rid = _tei_attr(_na(_attr(b, "id")))
    printed = _xml_text1(b, "./source-text")
    r = _first(b, ".//reference")
    if r is None:
        other = _xml_text1(b, ".//other-ref") or printed
        return f'<ref id="{rid}"><mixed-citation>{esc(other)}</mixed-citation></ref>'

    def persons(xpath: str, ptype: str) -> str:
        ps = _all(r, xpath)
        if not ps:
            return ""
        names = []
        for x in ps:
            if _name(x) == "collaboration":
                names.append(wrap("collab", _tei_squish(_text(x))))
            else:
                names.append(
                    "<name>"
                    + wrap("surname", _xml_text1(x, "./surname"))
                    + wrap("given-names", _xml_text1(x, "./given-name"))
                    + "</name>"
                )
        return f'<person-group person-group-type="{ptype}">{"".join(names)}</person-group>'

    host = _first(r, "./host")
    issue = _first(host, "./issue")
    book = _first(host, "./edited-book | ./book")
    is_journal = issue is not None
    title = _xml_text1(r, "./contribution/title/maintitle")
    source = (
        _xml_text1(issue, "./series/title/maintitle")
        if is_journal
        else _xml_text1(book, "./title/maintitle")
    )
    if not is_journal and not source and not title:
        source = _xml_text1(host, ".//maintitle")
    year = _xml_text1(host, ".//date")
    doi = _xml_text1(host, "./doi") or _xml_text1(r, ".//doi")
    url = _attr(_first(r, ".//inter-ref"), "xlink-href")
    ptype = "journal" if is_journal else ("book" if book is not None else "other")
    cit = (
        f'<element-citation publication-type="{ptype}">'
        + persons("./contribution/authors/author | ./contribution/authors/collaboration", "author")
        + persons(".//editors/editor", "editor")
        + (
            wrap("chapter-title", title)
            if not is_journal and book is not None and title
            else wrap("article-title", title)
        )
        + wrap("source", source)
        + wrap("year", year)
        + wrap("volume", _xml_text1(issue, "./series/volume-nr"))
        + wrap("issue", _xml_text1(issue, "./issue-nr"))
        + wrap("fpage", _xml_text1(host, "./pages/first-page"))
        + wrap("lpage", _xml_text1(host, "./pages/last-page"))
        + wrap("elocation-id", _xml_text1(host, "./article-number"))
        + wrap("publisher-name", _xml_text1(host, ".//publisher/name"))
        + (f'<pub-id pub-id-type="doi">{esc(doi)}</pub-id>' if doi else "")
        + (f'<ext-link href="{_tei_attr(url)}">{esc(url)}</ext-link>' if url else "")
        + "</element-citation>"
        # the reference as printed, for the reference text
        + (
            f'<mixed-citation specific-use="source-text">{esc(printed)}</mixed-citation>'
            if printed
            else ""
        )
    )
    return f'<ref id="{rid}">{cit}</ref>'


def _elsevier_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.elsevier_to_bibr12()``: an Elsevier full-text XML file as a paper."""
    from lxml import etree

    from metacheck.io.jats import _jats_to_bibr12

    jats = _elsevier_to_jats(_elsevier_read(xml_path))
    parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
    xml = etree.ElementTree(etree.fromstring(jats.encode("utf-8"), parser))
    return _jats_to_bibr12(xml_path, xml=xml, input_format="xml", producer="elsevier")
