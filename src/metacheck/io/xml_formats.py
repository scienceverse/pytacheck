"""Publisher XML in other formats: DocBook, BITS, OpenDocument, web pages, OJS exports,
journals' own formats, PDFs saved as .xml and text a server printed before the XML.

Ports of ``R/import-docbook.R``, ``R/import-bits.R``, ``R/import-office.R`` (OpenDocument),
``R/import-html.R``, ``R/import-ojs.R`` and ``R/import-xml-generic.R`` (metacheck 0.5.2).
BITS is rearranged into one JATS article; the others are read as blocks
(:mod:`metacheck.io.xml_blocks`).
"""

from __future__ import annotations

import base64
import os
import tempfile
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from metacheck._r import grepl, gsub, regextract, strsplit, sub, trimws
from metacheck.io.jats import (
    _all,
    _attr,
    _children,
    _copy,
    _first,
    _name,
    _remove_all,
    _tei_attr,
    _tei_esc,
    _tei_squish,
    _text,
    _xml_read_publisher,
    _xml_text1,
    _xml_text_utf8,
)
from metacheck.io.xml_blocks import (
    Block,
    _blk_fig,
    _blk_h,
    _blk_heading_kind,
    _blk_inline,
    _blk_list,
    _blk_note,
    _blk_p,
    _blk_plain,
    _blk_ref,
    _blk_table,
    _blocks_to_bibr12,
    _xml_contents_string,
    _xml_read_plain,
    _xml_string,
)

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__: list[str] = []


def _root(xml: Any) -> Any:
    return xml.getroot() if hasattr(xml, "getroot") else xml


def _texts(nodes: Sequence[Any]) -> list[str]:
    return [_tei_squish(_text(n)) for n in nodes]


# --- DocBook (R/import-docbook.R) -------------------------------------------------------


def _docbook_href(n: Any) -> str | None:
    h = _attr(n, "url")
    return h if h is not None else _attr(n, "xlink-href")


_DOCBOOK_RULES: dict[str, Any] = {
    "italic": ("emphasis", "citetitle", "foreignphrase", "firstterm", "wordasword"),
    "bold": ("strong",),
    "sup": ("superscript",),
    "sub": ("subscript",),
    "link": ("ulink", "link"),
    "href": _docbook_href,
    "skip": ("footnote", "inlinegraphic", "inlinemediaobject", "anchor", "indexterm", "remark"),
    "space": ("sbr", "lineannotation"),
}


def _docbook_inline(node: Any) -> str:
    """Port of ``.docbook_inline()``: DocBook's inline markup, emphasis role="bold" as bold."""
    if node is None:
        return ""
    for e in _all(node, ".//emphasis[@role='bold' or @role='strong']"):
        e.tag = "strong"
    return _tei_squish(_blk_inline(node, _DOCBOOK_RULES))


_DOCBOOK_SECTIONS = (
    "sect1", "sect2", "sect3", "sect4", "sect5", "section", "simplesect",
    "appendix", "chapter", "preface", "partintro", "refsect1", "refsect2",
)  # fmt: skip
_DOCBOOK_BLOCK_KIDS = (
    "itemizedlist", "orderedlist", "variablelist", "table", "informaltable",
    "figure", "informalfigure", "blockquote", "programlisting", "literallayout",
    "screen", "para", "simpara", "formalpara", "note", "tip", "warning",
    "important", "caution", "equation", "informalequation", "example",
)  # fmt: skip
_DOCBOOK_IGNORED = (
    "title", "subtitle", "titleabbrev", "info", "articleinfo", "sectioninfo",
    "sect1info", "sect2info", "indexterm", "anchor", "remark",
)  # fmt: skip


def _docbook_blocks(node: Any, depth: int = 0) -> list[Block]:
    """Port of ``.docbook_blocks()``: the blocks of a DocBook element."""
    blocks: list[Block] = []
    for ch in _children(node):
        nm = _name(ch)
        if nm in _DOCBOOK_IGNORED:
            continue
        if nm in _DOCBOOK_SECTIONS:
            t = _first(ch, "./title | ./info/title")
            if t is not None:
                blocks.append(_blk_h(_docbook_inline(t), depth + 1))
            blocks.extend(_docbook_blocks(ch, depth + 1))
        elif nm in ("bibliography", "bibliodiv", "bibliolist"):
            t = _first(ch, "./title")
            blocks.append(_blk_h("References" if t is None else _docbook_inline(t), depth + 1))
            entries = _all(
                ch,
                ".//bibliomixed | .//biblioentry | "
                ".//bibliomisc[not(ancestor::biblioentry) and not(ancestor::bibliomixed)]",
            )
            blocks.extend(_blk_ref(_docbook_inline(e)) for e in entries)
        elif nm in ("para", "simpara"):
            # footnotes are notes; lists or tables inside a paragraph are blocks
            for fn in _all(ch, ".//footnote"):
                txt = " ".join(_docbook_inline(p) for p in _all(fn, ".//para | .//simpara"))
                blocks.append(_blk_note(txt, _attr(fn, "label") or ""))
            if any(_name(k) in _DOCBOOK_BLOCK_KIDS for k in _children(ch)):
                tmp = _copy(ch)
                _remove_all(_all(tmp, " | ".join(f"./{k}" for k in _DOCBOOK_BLOCK_KIDS)))
                txt = _docbook_inline(tmp)
                if _blk_plain(txt):
                    blocks.append(_blk_p(txt))
                blocks.extend(_docbook_blocks(ch, depth))
            else:
                txt = _docbook_inline(ch)
                if _blk_plain(txt):
                    blocks.append(_blk_p(txt))
        elif nm == "formalpara":
            t = _first(ch, "./title")
            p = _first(ch, "./para")
            blocks.append(
                _blk_p(
                    (f"<bold>{_docbook_inline(t)}</bold> " if t is not None else "")
                    + (_docbook_inline(p) if p is not None else "")
                )
            )
        elif nm in ("itemizedlist", "orderedlist"):
            items = []
            for li in _all(ch, "./listitem"):
                ps = _all(li, ".//para | .//simpara")
                items.append(
                    " ".join(_docbook_inline(p) for p in ps) if ps else _docbook_inline(li)
                )
            if items:
                blocks.append(_blk_list(items, ordered=nm == "orderedlist"))
        elif nm == "variablelist":
            items = [
                _docbook_inline(_first(v, "./term"))
                + ": "
                + " ".join(_docbook_inline(p) for p in _all(v, "./listitem//para"))
                for v in _all(ch, "./varlistentry")
            ]
            if items:
                blocks.append(_blk_list(items))
        elif nm in ("table", "informaltable"):
            rows = [
                [_docbook_inline(c) for c in _all(r, "./entry | ./td | ./th")]
                for r in _all(ch, ".//row | .//tr")
            ]
            n_head = len(_all(ch, ".//thead/row | .//thead/tr"))
            t = _first(ch, "./title | ./caption")
            blocks.append(_blk_table(rows, "" if t is None else _docbook_inline(t), n_head))
        elif nm in ("figure", "informalfigure"):
            t = _first(ch, "./title | .//caption")
            if t is not None:
                blocks.append(_blk_fig(_docbook_inline(t)))
        elif nm in ("programlisting", "literallayout", "screen"):
            blocks.append(_blk_p(_tei_esc(_tei_squish(_text(ch)))))
        elif nm == "footnote":
            blocks.append(_blk_note(_docbook_inline(ch)))
        else:
            # other containers (blockquote, note, example, an unnamed wrapper)
            blocks.extend(_docbook_blocks(ch, depth))
    return blocks


def _docbook_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.docbook_to_bibr12()``: a DocBook file as a paper."""
    root = _root(_xml_read_plain(xml_path))
    info = _first(root, "./info | ./articleinfo | ./bookinfo")
    m1 = _xml_text1
    title = m1(root, "./title") or m1(info, "./title")
    authors = []
    for a in _all(info, ".//author"):
        surname = m1(a, ".//surname")
        authors.append(
            {
                "given": m1(a, ".//firstname | .//givenname"),
                "family": surname,
                "literal": "" if surname else m1(a, "./personname | ."),
                "email": m1(a, ".//email"),
                "affs": _texts(_all(a, ".//affiliation")),
            }
        )
    abstract = [_docbook_inline(p) for p in _all(info, "./abstract//para | ./abstract//simpara")]
    meta = {
        "title": title,
        "subtitle": m1(info, "./subtitle"),
        "authors": authors,
        "abstract": [a for a in abstract if a],
        "keywords": _texts(_all(info, ".//keyword")),
        "doi": m1(info, ".//biblioid[@class='doi'] | .//biblioid[contains(., '10.')]"),
        "date": m1(info, "./pubdate | ./date"),
        "language": _attr(root, "lang") or _attr(root, "xml-lang") or "",
        "version": "docbook-" + (_attr(root, "version") or "4"),
    }
    return _blocks_to_bibr12(xml_path, _docbook_blocks(root), meta, "docbook")


# --- BITS (R/import-bits.R) ---------------------------------------------------------


def _bits_to_jats(xml: Any) -> str:
    """Port of ``.bits_to_jats()``: a BITS book or chapter rearranged into one JATS article."""
    root = _root(xml)
    book_meta = _first(root, ".//book-meta")
    parts = _all(root, ".//book-part[not(ancestor::book-part)]")
    part_meta = (
        _first(parts[0], "./book-part-meta")
        if len(parts) == 1
        else _first(root, "./book-part-meta")
    )
    meta_is_book = part_meta is None
    meta = book_meta if meta_is_book else part_meta

    def strs(nodes: Sequence[Any]) -> str:
        return "".join(_xml_string(n) for n in nodes)

    def inner(node: Any) -> str:
        return "" if node is None else _xml_contents_string(node)

    # the chapters' ids are kept apart: the same reference id in two chapters
    if len(parts) > 1:
        for k, p in enumerate(parts, 1):
            for n in _all(p, ".//*[@id]"):
                n.set("id", f"p{k}-{n.get('id')}")
            for n in _all(p, ".//*[@rid]"):
                n.set("rid", " ".join(f"p{k}-{r}" for r in strsplit(n.get("rid"), "\\s+")))

    def part_body(p: Any) -> str:
        b = _first(p, "./body | ./named-book-part-body")
        sub_parts = _all(p, "./body/book-part | ./book-part")
        _remove_all(_all(b, "./book-part"))
        return ("" if b is None else inner(b)) + "".join(part_sec(s) for s in sub_parts)

    def part_sec(p: Any) -> str:
        t = _first(p, "./book-part-meta/title-group/title")
        lab = _first(p, "./book-part-meta/title-group/label")
        return f"<sec>{'' if lab is None else _xml_string(lab)}<title>{inner(t)}</title>{part_body(p)}</sec>"

    body = part_body(parts[0]) if len(parts) == 1 else "".join(part_sec(p) for p in parts)
    book_body = _first(root, "./book-body")
    if not parts and book_body is not None:
        body = inner(book_body)

    # back: references, appendices, acknowledgements, notes ----
    backs = _all(root, ".//back | .//book-back")
    refs = _all(root, ".//ref-list//ref")
    others = [_xml_string(k) for b in backs for k in _all(b, "./*[not(self::ref-list)]")]

    # front: the chapter's (or the book's) metadata ----
    title_node = _first(meta, "./title-group/title")
    if title_node is None:
        title_node = _first(book_meta, "./book-title-group/book-title")
    subtitle = _first(meta, "./title-group/subtitle")
    if subtitle is None and meta_is_book:
        subtitle = _first(book_meta, "./book-title-group/subtitle")
    doi_node = _first(
        meta,
        "./book-part-id[@book-part-id-type='doi'] | ./book-id[@book-id-type='doi'] | ./book-id[@pub-id-type='doi']",
    )
    if doi_node is None:
        doi_node = _first(
            book_meta, "./book-id[@book-id-type='doi'] | ./book-id[@pub-id-type='doi']"
        )
    contribs = _first(meta, "./contrib-group")
    if contribs is None:
        contribs = _first(book_meta, "./contrib-group")

    def pick(xpath: str) -> str:
        n = _first(meta, xpath)
        if n is None:
            n = _first(book_meta, xpath)
        return "" if n is None else _xml_string(n)

    bt = _first(book_meta, "./book-title-group/book-title")
    front = (
        "<front><journal-meta><journal-title-group>"
        # the book a chapter is in, in the place of the journal
        + (
            f"<journal-title>{_tei_esc(_text(bt))}</journal-title>"
            if not meta_is_book and bt is not None
            else ""
        )
        + "</journal-title-group>"
        + pick("./publisher")
        + "</journal-meta><article-meta>"
        + (
            f'<article-id pub-id-type="doi">{_tei_esc(_tei_squish(_text(doi_node)))}</article-id>'
            if doi_node is not None
            else ""
        )
        + f"<title-group><article-title>{inner(title_node)}</article-title>"
        + (f"<subtitle>{inner(subtitle)}</subtitle>" if subtitle is not None else "")
        + "</title-group>"
        + ("" if contribs is None else _xml_string(contribs))
        + strs(_all(meta, "./aff"))
        + pick("./pub-date")
        + pick("./volume")
        + pick("./fpage")
        + pick("./lpage")
        + pick("./permissions")
        + strs(_all(meta, "./abstract"))
        + strs(_all(meta, "./kwd-group"))
        + pick("./funding-group")
        + "</article-meta></front>"
    )
    version = _attr(root, "dtd-version") or "unknown"
    lang = _attr(root, "lang")
    return (
        f'<article dtd-version="bits-{_tei_attr(version)}"'
        + (f' xml:lang="{_tei_attr(lang)}"' if lang is not None else "")
        + ">"
        + front
        + f"<body>{body}</body><back>"
        + "".join(others)
        + f"<ref-list>{strs(refs)}</ref-list></back></article>"
    )


def _bits_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.bits_to_bibr12()``: a BITS file as a paper."""
    from lxml import etree

    from metacheck.io.jats import _jats_to_bibr12
    from metacheck.io.xml import _strip_default_namespaces

    jats = _bits_to_jats(_xml_read_publisher(xml_path))
    # the copied elements keep their xlink: and mml: prefixes
    jats = str(
        sub(
            "^<article ",
            '<article xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:mml="http://www.w3.org/1998/Math/MathML" ',
            jats,
        )
    )
    parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
    xml = etree.ElementTree(etree.fromstring(jats.encode("utf-8"), parser))
    _strip_default_namespaces(xml)
    return _jats_to_bibr12(xml_path, xml=xml, input_format="xml", producer="bits")


# --- OpenDocument (R/import-office.R) ------------------------------------------------

_ODF_SKIP = (
    "note", "bookmark", "bookmark-start", "bookmark-end", "soft-page-break", "sequence-decls", "tracked-changes",
)  # fmt: skip
_ODF_RULES: dict[str, Any] = {
    "link": ("a",),
    "href": lambda n: _attr(n, "xlink-href"),
    "skip": _ODF_SKIP,
    "space": ("s", "tab", "line-break"),
}
_ODF_NOT_TEXT = (
    "meta", "styles", "automatic-styles", "master-styles", "font-face-decls",
    "settings", "scripts", "sequence-decls", "tracked-changes", "forms",
)  # fmt: skip


def _odf_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.odf_to_bibr12()``: an OpenDocument XML file (flat .fodt, content.xml)."""
    xml = _xml_read_plain(xml_path)
    root = _root(xml)

    def inl(n: Any) -> str:
        return _tei_squish(_blk_inline(n, _ODF_RULES))

    blocks: list[Block] = []

    def walk(node: Any) -> None:
        for ch in _children(node):
            nm = _name(ch)
            if nm == "h":
                try:
                    lvl = int(_attr(ch, "text-outline-level") or "1")
                except ValueError:
                    lvl = 1
                txt = inl(ch)
                if _blk_plain(txt):
                    blocks.append(_blk_h(txt, lvl))
            elif nm == "p":
                for n in _all(ch, ".//note"):
                    body = _first(n, "./note-body")
                    blocks.append(
                        _blk_note(
                            "" if body is None else inl(body),
                            _tei_squish(_text(_first(n, "./note-citation"))),
                        )
                    )
                txt = inl(ch)
                if _blk_plain(txt):
                    blocks.append(_blk_p(txt))
            elif nm == "list":
                items = [
                    " ".join(inl(x) for x in _all(li, ".//p | .//h"))
                    for li in _all(ch, "./list-item")
                ]
                items = [x for x in items if x]
                if items:
                    blocks.append(_blk_list(items))
            elif nm == "table":
                rows = [
                    [" ".join(inl(p) for p in _all(c, ".//p")) for c in _all(r, "./table-cell")]
                    for r in _all(ch, ".//table-row")
                ]
                if rows:
                    blocks.append(
                        _blk_table(rows, head_rows=len(_all(ch, ".//table-header-rows/table-row")))
                    )
            elif nm not in _ODF_NOT_TEXT:
                walk(ch)

    body = _first(root, "//body")
    walk(root if body is None else body)
    t = _first(root, "//meta/title")
    title = None if t is None else _text(t)
    meta = {
        "title": "" if title is None or grepl("\\.(docx?|odt)$", title) else title,
        "version": "odf-" + (_attr(root, "office-version") or "unknown"),
    }
    return _blocks_to_bibr12(xml_path, blocks, meta, "opendocument")


# --- journals' own formats (R/import-xml-generic.R) -------------------------------------

_GENERIC_NAMES = (
    ("title", "^(title|titulo|tituno|titlee|titleen|articletitle|doctitle|titre|titel|titoloarticolo|titulodoartigo|titleart)$"),
    ("other_title", "^(subtitle|subtitulo|titdos|tittres|titlef|titulof|titletranslated|transtitle|alttitle)$"),
    ("author", "^(author|autor|authors|autores|authorname|nombre|nombreautor|creator|auteur|autore)$"),
    ("affiliation", "^(affiliation|afiliacion|filiacion|univer|universidad|institution|institucion|aff|affil|instituicao)$"),
    ("orcid", "^(orcid|orcidid)$"),
    ("email", "^(email|correo|mail|correoelectronico)$"),
    ("doi", "^(doi)$"),
    ("abstract", "^(abstract|abstracts|resumen|resumo|summary|resume|abstracte|abstracten|zusammenfassung)$"),
    ("keywords", "^(keywords|keyword|palabrasclave|palavraschave|kwd|kwdgroup|motscles|descriptores|keywordse)$"),
    ("heading", "^(heading|head|h[1-6]|sectiontitle|sectitle|titulo[0-9]|tit[0-9]|apartado|seccion|epigrafe|subtit[0-9]?|intertitulo|titulosecao)$"),
    ("references", "^(references|reference|referencias|referencia|bibliografia|bibliography|refs|ref|citation|citations|biblio|referencesitem|referenciasbibliograficas)$"),
    ("journal", "^(journal|revista|journaltitle|nombrerevista)$"),
    ("issn", "^(issn|eissn|pissn)$"),
    ("year", "^(year|anio|ano|annee|jahr)$"),
    ("volume", "^(vol|volume|volumen)$"),
    ("issue", "^(issue|no|numero|number)$"),
    ("skip", "^(script|style|head|meta|link|cabecera|header|footer|copyrightinfo|url|http|pais|organismo)$"),
)  # fmt: skip


def _generic_key(name: str) -> str:
    """Port of ``.generic_key()``: an element name in lower case, without accents and
    other characters."""
    n = str(sub("^.*:", "", name))
    n = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode("ascii").lower()
    return str(gsub("[^a-z0-9]", "", n))


def _generic_kind(name: str) -> str:
    """Port of ``.generic_kind()``: the part of an article an element names, or "text"."""
    k = _generic_key(name)
    for n, rx in _GENERIC_NAMES:
        if grepl(rx, k):
            return n
    return "text"


def _generic_href(n: Any) -> str:
    for a in ("href", "xlink-href", "url"):
        h = _attr(n, a)
        if h is not None:
            return h
    return _tei_squish(_text(n))


_GENERIC_RULES: dict[str, Any] = {
    "italic": ("i", "em", "italic", "emphasis", "cursiva"),
    "bold": ("b", "strong", "bold", "negrita"),
    "sup": ("sup", "superscript"),
    "sub": ("sub", "subscript"),
    "link": ("a", "ext-link", "ulink", "link", "uri"),
    "href": _generic_href,
    "skip": ("script", "style"),
    "space": ("br", "line"),
}


def _generic_xml_to_bibr12(
    fp: str | os.PathLike[str], fmt: Mapping[str, Any] | None = None
) -> Paper:
    """Port of ``.generic_xml_to_bibr12()``: an XML file in a journal's own format.

    An element with text of its own is one unit: a paragraph, or the title, an
    author, an affiliation, the abstract, the keywords, a heading or a reference
    when its name says so. A file whose text is too short to be an article stops.
    """
    from metacheck.io.jats import _xml_format

    fmt = dict(fmt) if fmt is not None else _xml_format(fp)
    try:
        xml = _xml_read_plain(fp)
    except Exception:
        xml = None

    def not_read(why: str) -> None:
        doctype = fmt.get("doctype")
        raise ValueError(
            f"not an XML format metacheck reads: its first element is <{fmt.get('root')}>"
            + (f" and its DOCTYPE {doctype}" if doctype is not None else "")
            + f"; {why}"
        )

    if xml is None:
        not_read("it could not be parsed")
    root = _root(xml)
    meta: dict[str, Any] = {
        "title": "",
        "authors": [],
        "abstract": [],
        "keywords": [],
        "refs": [],
        "version": "own-" + (fmt.get("root") or "unknown"),
    }
    blocks: list[Block] = []
    units = root.xpath(
        "//*[text()[normalize-space()]][not(ancestor::*[text()[normalize-space()]])]"
    )
    for u in units:
        kind = _generic_kind(_name(u))
        # the unit's own name, else its parent's ("<abstract><content>")
        if kind == "text":
            for a in reversed(list(u.iterancestors())):
                k = _generic_kind(_name(a))
                if k in ("abstract", "references", "keywords", "author", "affiliation", "skip"):
                    kind = k
        txt = _tei_squish(_blk_inline(u, _GENERIC_RULES))
        plain = _blk_plain(txt)
        if not plain or kind == "skip":
            continue
        authors = meta["authors"]
        if kind == "title":
            if not meta["title"]:
                meta["title"] = plain
            else:
                blocks.append(_blk_h(txt, 1))
        elif kind == "other_title":
            pass
        elif kind == "author":
            # several names in one element, separated by commas or semicolons
            nms = [str(trimws(n)) for n in strsplit(plain, "\\s*[;,]\\s*|\\s+(and|y|e|et)\\s+")]
            for n in nms:
                if grepl("\\s", n) and len(n) < 80:
                    authors.append({"literal": n, "affs": []})
        elif kind == "affiliation":
            if authors:
                authors[-1]["affs"] = [*authors[-1]["affs"], plain]
        elif kind == "orcid":
            o = regextract("[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9Xx]", plain)
            if authors and o is not None:
                authors[-1]["orcid"] = "https://orcid.org/" + o.upper()
        elif kind == "email":
            if authors:
                authors[-1]["email"] = plain
        elif kind == "doi":
            d = regextract("10\\.[0-9]{4,9}/[^[:space:]]+", plain)
            if d is not None and "doi" not in meta:
                meta["doi"] = str(sub("[.,;]+$", "", d))
        elif kind == "abstract":
            meta["abstract"].append(
                str(
                    sub("^(abstract|resumen|resumo|summary)\\s*[:.]\\s*", "", txt, ignore_case=True)
                )
            )
        elif kind == "keywords":
            meta["keywords"].extend(
                str(trimws(k))
                for k in strsplit(str(sub("^[^:]{0,30}:\\s*", "", plain)), "\\s*[;,]\\s*")
            )
        elif kind == "heading":
            blocks.append(_blk_h(txt, 1))
        elif kind == "references":
            blocks.append(_blk_ref(txt))
        elif kind == "journal":
            if "journal" not in meta and len(plain) < 200:
                meta["journal"] = plain
            else:
                blocks.append(_blk_p(txt))
        elif kind == "issn":
            if "issn" not in meta:
                meta["issn"] = regextract("[0-9]{4}-[0-9]{3}[0-9Xx]", plain)
        elif kind == "year":
            if "date" not in meta and grepl("^(1[89]|20)[0-9]{2}$", plain):
                meta["date"] = plain
        elif kind in ("volume", "issue"):
            if kind not in meta and len(plain) < 20:
                meta[kind] = plain
        else:
            blocks.append(_blk_p(txt))
    texts = [_blk_plain(b.get("text") or "") for b in blocks] + [
        _blk_plain(" ".join(meta["abstract"]))
    ]
    words = sum(len(strsplit(t, "\\s+")) for t in texts)
    if words < 100:
        not_read("it holds no article text")
    return _blocks_to_bibr12(fp, blocks, meta, "xml")


def _pdf_to_bibr12(pdf_path: str | os.PathLike[str], name: str | None = None) -> Paper:
    """Port of ``.pdf_to_bibr12()``: a PDF (saved with an .xml name, or inside an OJS
    export) read with Grobid."""
    from metacheck.io.grobid import convert_grobid
    from metacheck.io.grobid_bibr12 import _grobid_to_bibr12

    name = name or os.path.basename(pdf_path)
    with tempfile.TemporaryDirectory(prefix="pdfxml") as d:
        pdf = os.path.join(d, str(sub("\\.[^.]*$", "", name)) + ".pdf")
        Path(pdf).write_bytes(Path(pdf_path).read_bytes())
        out = os.path.join(d, "grobid")
        os.mkdir(out)
        tei = convert_grobid(pdf, out)
        paper = _grobid_to_bibr12(tei)
    info = paper.info.copy()
    info["file_name"] = name
    paper.info = info
    return paper


def _xml_without_prefix(fp: str | os.PathLike[str], reader: Callable[[str], Paper]) -> Paper:
    """Port of ``.xml_without_prefix()``: a file read without the text a server printed
    before its XML declaration."""
    txt = _xml_text_utf8(fp)
    at = txt.find("<?xml")
    if at < 0:
        raise ValueError("no XML in the file")
    with tempfile.TemporaryDirectory(prefix="xmlclean") as d:
        clean = os.path.join(d, os.path.basename(fp))
        Path(clean).write_text(txt[at:] + "\n", encoding="utf-8")
        paper = reader(clean)
    info = paper.info.copy()
    info["file_name"] = os.path.basename(fp)
    paper.info = info
    return paper


# --- web pages (R/import-html.R) ----------------------------------------------------

_HTML_SKIP = (
    "head", "script", "style", "nav", "footer", "aside", "form", "noscript", "iframe",
    "button", "select", "svg", "template", "header", "menu",
)  # fmt: skip
_HTML_BLOCKS = (
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "figure", "div",
    "section", "article", "blockquote", "pre", "dl", "main",
)  # fmt: skip


def _html_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.html_to_bibr12()``: a web page as a paper.

    Headings, paragraphs, lists, tables and figure captions are blocks; the
    metadata comes from the citation_* and Dublin Core meta tags. A short page
    that says it is an error stops with what it says.
    """
    from lxml import etree

    txt = _xml_text_utf8(xml_path)
    parser = etree.HTMLParser(recover=True, huge_tree=True)
    doc = etree.fromstring(txt.encode("utf-8"), parser)
    if doc is None:
        raise ValueError("the web page holds no article text")
    html = doc.getroottree()
    body = _first(doc, "//body")
    if body is None:
        body = doc
    page_text = _tei_squish(_text(body))
    if len(page_text) < 2000 and grepl(
        "\\b(404|403|500|not found|forbidden|access denied|error|no encontrad|n\u00e3o encontrad|unauthori[sz]ed)\\b",
        page_text,
        ignore_case=True,
    ):
        raise ValueError(f"an error page from a web server, not an article: {page_text[:150]}")

    def meta_tag(names: Sequence[str]) -> list[str]:
        v: list[str] = []
        for n in names:
            xp = (
                "//meta[translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')="
                f"'{n.lower()}']"
            )
            v.extend(
                str(c)
                for m in cast("list[Any]", html.xpath(xp))
                if (c := m.get("content")) is not None
            )
        return [_tei_squish(x) for x in v if str(trimws(x))]

    def one(names: Sequence[str]) -> str:
        v = meta_tag(names)
        return v[0] if v else ""

    def inl(n: Any) -> str:
        return "" if n is None else _tei_squish(_blk_inline(n, _GENERIC_RULES))

    blocks: list[Block] = []

    def walk(node: Any) -> None:
        for ch in _children(node):
            nm = _name(ch).lower()
            if nm in _HTML_SKIP:
                continue
            cls = (_attr(ch, "class") or "").lower()
            if grepl("\\b(navbar|menu|breadcrumb|sidebar|footer|cookie|share|toolbar)\\b", cls):
                continue
            if grepl("^h[1-6]$", nm):
                t = inl(ch)
                if _blk_plain(t):
                    blocks.append(_blk_h(t, int(nm[1:])))
            elif nm in ("p", "blockquote", "pre", "address"):
                t = inl(ch)
                if _blk_plain(t):
                    blocks.append(_blk_p(t))
            elif nm in ("ul", "ol"):
                items = [x for x in (inl(li) for li in _all(ch, "./li")) if x]
                if items:
                    blocks.append(_blk_list(items, ordered=nm == "ol"))
            elif nm == "dl":
                items = [
                    f"{inl(d)}: {inl(_first(d, 'following-sibling::dd[1]'))}"
                    for d in _all(ch, "./dt")
                ]
                if items:
                    blocks.append(_blk_list(items))
            elif nm == "table":
                rows = [[inl(c) for c in _all(r, "./td | ./th")] for r in _all(ch, ".//tr")]
                cap = _first(ch, "./caption")
                blocks.append(
                    _blk_table(rows, "" if cap is None else inl(cap), len(_all(ch, ".//thead/tr")))
                )
            elif nm == "figure":
                cap = _first(ch, ".//figcaption")
                if cap is not None:
                    blocks.append(_blk_fig(inl(cap)))
            else:
                # a container: its own text (written without <p>) is a paragraph
                kids = [_name(k).lower() for k in _children(ch)]
                own = [str(s) for s in ch.xpath("./text()")]
                if any(str(trimws(s)) for s in own) and not any(k in _HTML_BLOCKS for k in kids):
                    t = inl(ch)
                    if _blk_plain(t):
                        blocks.append(_blk_p(t))
                else:
                    walk(ch)

    walk(body)
    authors = []
    for a in dict.fromkeys(meta_tag(["citation_author", "DC.Creator.PersonalName", "dc.creator"])):
        # "Family, Given" as citation_author writes it
        if "," in a:
            authors.append(
                {
                    "family": str(trimws(sub(",.*$", "", a))),
                    "given": str(trimws(sub("^[^,]*,", "", a))),
                }
            )
        else:
            authors.append({"literal": a})
    abstract = one(["citation_abstract", "DC.Description", "dc.description"])
    keywords = [
        str(trimws(k))
        for x in meta_tag(["citation_keywords", "DC.Subject"])
        for k in strsplit(x, ";")
    ]
    meta: dict[str, Any] = {
        "title": one(["citation_title", "DC.Title", "dc.title"]),
        "authors": authors,
        "doi": one(["citation_doi", "DC.Identifier.DOI", "dc.identifier.doi"]),
        "journal": one(["citation_journal_title", "DC.Source", "dc.source"]),
        "issn": one(["citation_issn", "DC.Source.ISSN"]),
        "volume": one(["citation_volume", "DC.Source.Volume"]),
        "issue": one(["citation_issue", "DC.Source.Issue"]),
        "fpage": one(["citation_firstpage"]),
        "lpage": one(["citation_lastpage"]),
        "date": one(
            ["citation_publication_date", "citation_date", "DC.Date.issued", "dc.date"]
        ).replace("/", "-"),
        "language": one(["citation_language", "DC.Language"]),
        "publisher": one(["citation_publisher", "DC.Publisher"]),
        "abstract": [_tei_esc(abstract)] if len(abstract) > 100 else [],
        "keywords": list(dict.fromkeys(keywords)),
        "refs": [_tei_esc(r) for r in meta_tag(["citation_reference"])],
        "version": "html",
    }
    if not meta["title"]:
        t = _first(doc, "//head/title")
        if t is not None:
            meta["title"] = _tei_squish(_text(t))
    # the references the page lists as meta tags replace those in its text
    if meta["refs"]:
        in_refs = False
        kept = []
        for b in blocks:
            if b["type"] == "h":
                in_refs = _blk_heading_kind(b["text"]) == "references"
            if not in_refs:
                kept.append(b)
        blocks = kept
    if not blocks and not meta["abstract"]:
        raise ValueError("the web page holds no article text")
    return _blocks_to_bibr12(xml_path, blocks, meta, "html")


# --- OJS exports (R/import-ojs.R) -----------------------------------------------------


def _ojs_meta(xml: Any) -> dict[str, Any]:
    """Port of ``.ojs_meta()``: the metadata of an OJS export."""
    from lxml import etree

    root = _root(xml)
    pub = _first(root, "./publication[last()]")
    src = root if pub is None else pub
    lang = _attr(root, "locale") or _attr(src, "locale") or ""

    def local1(xpath: str) -> Any:
        nodes = _all(src, xpath)
        if not nodes:
            return None
        for n in nodes:
            if _attr(n, "locale") == lang:
                return n
        return nodes[0]

    def txt(xpath: str) -> str:
        n = local1(xpath)
        return "" if n is None else _tei_squish(_text(n))

    # abstracts are HTML written as text ("&lt;p&gt;")
    def html_paras(x: str) -> list[str]:
        if not x:
            return []
        h = etree.fromstring(f"<div>{x}</div>".encode(), etree.HTMLParser())
        ps = cast("list[Any]", h.xpath("//p"))
        v = [_tei_squish(_text(p)) for p in ps] if ps else [_tei_squish(_text(h))]
        return [_tei_esc(s) for s in v if s]

    abs_node = local1("./abstract")
    authors = []
    for a in _all(src, "./author | ./authors/author"):
        affs = _texts(_all(a, "./affiliation"))[:1]
        authors.append(
            {
                "given": str(
                    trimws(
                        f"{_xml_text1(a, './givenname | ./firstname')} {_xml_text1(a, './middlename')}"
                    )
                ),
                "family": _xml_text1(a, "./familyname | ./lastname"),
                "email": _xml_text1(a, "./email"),
                "orcid": _xml_text1(a, "./orcid"),
                "affs": affs,
            }
        )
    kw = _texts(_all(src, "./keywords/keyword | ./subjects/subject"))
    kw += [str(trimws(k)) for k in strsplit(txt("./indexing/subject"), "[;,]")]
    doi = _xml_text1(src, "./id[@type='doi'] | ./id[@advice='update'][contains(., '10.')]")
    if not doi:
        doi = _xml_text1(root, "./id[@type='doi']")
    pages = strsplit(_xml_text1(src, "./pages"), "\\s*[-\u2013]\\s*")
    issue = _first(src, "./issue_identification")
    if issue is None:
        issue = _first(root, "./issue_identification")
    date = _xml_text1(src, "./date_published")
    if not date:
        date = _attr(src, "date_published") or _xml_text1(issue, "./year")
    return {
        "title": txt("./title"),
        "subtitle": txt("./subtitle"),
        "authors": authors,
        "abstract": [] if abs_node is None else html_paras(_text(abs_node)),
        "keywords": list(dict.fromkeys(k for k in kw if k)),
        "doi": doi,
        "volume": _xml_text1(issue, "./volume"),
        "issue": _xml_text1(issue, "./number"),
        "date": date,
        "fpage": pages[0] if pages else "",
        "lpage": pages[1] if len(pages) > 1 else "",
        "language": str(sub("_.*$", "", lang)),
        "refs": [_tei_esc(_tei_squish(_text(c))) for c in _all(src, "./citations/citation")],
        "version": "ojs-3"
        if grepl("pkp.sfu.ca", _attr(root, "schemaLocation") or "") or pub is not None
        else "ojs-2",
    }


def _ojs_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.ojs_to_bibr12()``: an OJS export as a paper.

    The PDF among the article's files is read by Grobid, an HTML file as a web
    page; the paper gets the export's metadata. An export without a file is its
    metadata, the abstract its only text.
    """
    from metacheck.io.xml_blocks import _blk_plain as plain

    xml = _xml_read_plain(xml_path)
    meta = _ojs_meta(xml)
    embeds = _all(_root(xml), "//embed")

    def type_of(e: Any) -> str:
        p = e.getparent()
        pp = p.getparent() if p is not None else None
        vals = [
            _attr(e, "mime_type"),
            _attr(e, "filename"),
            _attr(p, "filetype"),
            _attr(p, "filename"),
            _attr(pp, "filetype"),
        ]
        return " ".join("NA" if v is None else v for v in vals).lower()

    types = [type_of(e) for e in embeds]
    pdf = [i for i, t in enumerate(types) if "pdf" in t]
    html = [i for i, t in enumerate(types) if "html" in t]
    pick = pdf[0] if pdf else (html[0] if html else None)
    if pick is None:
        return _blocks_to_bibr12(xml_path, [], meta, "ojs")
    ext = ".pdf" if pdf else ".html"
    with tempfile.TemporaryDirectory(prefix="ojs") as d:
        f = os.path.join(d, str(sub("\\.[^.]*$", "", os.path.basename(xml_path))) + ext)
        Path(f).write_bytes(base64.b64decode("".join(_text(embeds[pick]).split())))
        paper = (
            _pdf_to_bibr12(f, os.path.basename(xml_path)) if ext == ".pdf" else _html_to_bibr12(f)
        )
    info = paper.info.copy()

    def set_(col: str, value: str | None) -> None:
        if col in info.columns and value:
            info[col] = value

    set_("title", meta["title"])
    set_("doi", str(sub("^(https?://(dx\\.)?doi\\.org/)", "", meta["doi"])))
    set_("volume", meta["volume"])
    set_("issue", meta["issue"])
    set_("first_page", meta["fpage"])
    set_("last_page", meta["lpage"])
    set_("language", meta["language"])
    if meta["keywords"] and "keywords" in info.columns:
        info["keywords"] = [list(meta["keywords"])]
    if "abstract" in info.columns and meta["abstract"]:
        ab = info["abstract"].iloc[0]
        if ab is None or (isinstance(ab, float) and ab != ab) or not str(ab):
            info["abstract"] = plain(" ".join(meta["abstract"]))
    info["file_name"] = os.path.basename(xml_path)
    info["input_format"] = "xml"
    paper.info = info
    ex = dict(paper["extraction"] or {})
    ex["producer"] = {
        "name": "ojs+" + ("grobid" if ext == ".pdf" else "html"),
        "version": meta["version"],
        "build_sha": None,
    }
    paper["extraction"] = ex
    return paper
