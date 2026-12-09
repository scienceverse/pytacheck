"""Publisher XML made by PDF, OCR and typesetting tools.

Port of ``R/import-xml-text.R`` (metacheck 0.5.2): Acrobat's "Save as XML"
(``<TaggedPDF-doc>``), SciELO's markup (``<doc sps=>``), poppler's pdftohtml -xml
(``<pdf2xml>``), a printer's page description (``<Aps>``), OCR output
(``<document><page><par><line>``), a list of words (``<root><segment>``) and spreadsheets
(``<Workbook>``). Each is read as blocks; where the format only gives positions,
lines are joined into paragraphs by the space between them, and a line in a larger
font than the text is a heading.
"""

from __future__ import annotations

import math
import os
import statistics
from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from metacheck._r import grepl, strsplit, sub, trimws
from metacheck.io.jats import (
    _all,
    _attr,
    _children,
    _copy,
    _first,
    _name,
    _remove_all,
    _tei_esc,
    _tei_squish,
    _text,
    _xml_text1,
)
from metacheck.io.xml_blocks import (
    Block,
    _blk_fig,
    _blk_h,
    _blk_inline,
    _blk_list,
    _blk_p,
    _blk_plain,
    _blk_table,
    _blocks_to_bibr12,
    _xml_read_plain,
)

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__: list[str] = []


def _root(xml: Any) -> Any:
    return xml.getroot() if hasattr(xml, "getroot") else xml


# --- Acrobat's tagged PDF -------------------------------------------------------------

_TAGGED_RULES: dict[str, Any] = {
    "italic": ("i", "em"),
    "bold": ("b", "strong"),
    "skip": ("figure", "artifact"),
    "link": ("link",),
    "href": lambda n: _tei_squish(_text(n)),
    "space": ("br",),
}


def _taggedpdf_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.taggedpdf_to_bibr12()``: Acrobat's "Save as XML" as a paper."""
    root = _root(_xml_read_plain(xml_path))
    rules = _TAGGED_RULES

    def inl(n: Any) -> str:
        return _tei_squish(_blk_inline(n, rules))

    blocks: list[Block] = []

    def walk(node: Any) -> None:
        for ch in _children(node):
            nm = _name(ch)
            if nm in ("xmpmeta", "xpacket", "Artifact", "Figure", "TOC", "TOCI", "Index"):
                continue
            if grepl("^H[1-6]?$", nm) or nm == "Title":
                level = 1 if nm in ("H", "Title") else int(nm[1:])
                txt = inl(ch)
                if txt:
                    blocks.append(_blk_h(txt, level))
            elif nm in (
                "P",
                "BlockQuote",
                "Quote",
                "Note",
                "Caption",
                "Reference",
                "Code",
                "Formula",
            ):
                txt = inl(ch)
                if _blk_plain(txt):
                    blocks.append(_blk_p(txt))
            elif nm == "L":
                items = []
                for li in _all(ch, "./LI"):
                    b = _first(li, "./LBody")
                    items.append(inl(li if b is None else b))
                if items:
                    blocks.append(_blk_list([x for x in items if x]))
            elif nm == "Table":
                trs = _all(ch, ".//TR")
                rows = [[inl(c) for c in _all(r, "./TH | ./TD")] for r in trs]
                if rows:
                    head = sum(1 for r in trs if _all(r, "./TH") and not _all(r, "./TD"))
                    blocks.append(_blk_table(rows, head_rows=head))
            else:
                # Part, Sect, Art, Div, Span and other containers
                walk(ch)

    walk(root)
    creators = [_tei_squish(_text(n)) for n in _all(root, "//xmpmeta//creator//li")]
    meta: dict[str, Any] = {
        "title": _xml_text1(root, "//xmpmeta//title//li"),
        "authors": [{"literal": n} for n in creators if n],
        "version": "acrobat-tagged-pdf",
    }
    # a file name as the title (".indd", ".docx") is no title
    if grepl("\\.(indd|docx?|pdf|rtf|odt)\\s*$", meta["title"], ignore_case=True):
        meta["title"] = ""
    return _blocks_to_bibr12(xml_path, blocks, meta, "acrobat")


# --- SciELO's markup ----------------------------------------------------------------------


def _scielo_href(n: Any) -> str:
    h = _attr(n, "href")
    return h if h is not None else _tei_squish(_text(n))


_SCIELO_RULES: dict[str, Any] = {
    "italic": ("italic", "i", "em"),
    "bold": ("bold", "b"),
    "sup": ("sup",),
    "sub": ("sub",),
    "link": ("uri", "a", "ext-link"),
    "href": _scielo_href,
    "skip": ("label", "graphic"),
    "space": ("br",),
}


def _scielo_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.scielo_to_bibr12()``: a file in SciELO's markup (``<doc sps=...>``)."""
    root = _root(_xml_read_plain(xml_path))

    def inl(n: Any) -> str:
        return _tei_squish(_blk_inline(n, _SCIELO_RULES))

    m1 = _xml_text1
    blocks: list[Block] = []

    def walk(node: Any, depth: int) -> None:
        for ch in _children(node):
            nm = _name(ch).lower()
            if nm in ("sec", "subsec"):
                t = _first(ch, "./sectitle")
                if t is not None:
                    blocks.append(_blk_h(inl(t), depth + 1))
                walk(ch, depth + 1)
            elif nm == "sectitle":
                continue
            elif nm == "p":
                txt = inl(ch)
                if _blk_plain(txt):
                    blocks.append(_blk_p(txt))
            elif nm == "list":
                items = [inl(li) for li in _all(ch, "./li")]
                if items:
                    blocks.append(_blk_list(items))
            elif nm in ("tabwrap", "table"):
                rows = [[inl(c) for c in _all(r, "./td | ./th")] for r in _all(ch, ".//tr")]
                cap = _first(ch, ".//caption")
                blocks.append(
                    _blk_table(rows, "" if cap is None else inl(cap), len(_all(ch, ".//thead/tr")))
                )
            elif nm in ("figgrp", "fig"):
                cap = _first(ch, ".//caption")
                if cap is not None:
                    blocks.append(_blk_fig(inl(cap)))
            else:
                walk(ch, depth)

    body = _first(root, ".//xmlbody")
    walk(root if body is None else body, 0)
    refs = []
    for r in _all(root, ".//refs/ref | .//ref[not(ancestor::refs)]"):
        tmp = _copy(r)
        _remove_all(_all(tmp, "./label"))
        refs.append(inl(tmp))
    lang = _attr(root, "language") or ""
    abs_nodes = _all(root, ".//xmlabstr | .//abstract")
    main = [n for n in abs_nodes if _attr(n, "language") in (lang, None)] or abs_nodes
    abstract: list[str] = []
    if main:
        ps = _all(main[0], ".//p")
        abstract = [inl(p) for p in ps] if ps else [inl(main[0])]
    kw_groups = _all(root, ".//kwdgrp")
    kg = [g for g in kw_groups if _attr(g, "language") in (lang, None)] or kw_groups
    aff: dict[str, str] = {}
    for a in _all(root, ".//normaff | .//aff"):
        t = m1(a, "./orgname")
        if t:
            v = str(sub("(, )+$", "", ", ".join([t, m1(a, "./city"), m1(a, "./country")])))
        else:
            v = _tei_squish(_text(a))
        aff.setdefault(_attr(a, "id") or "NA", v)
    authors = []
    for a in _all(root, ".//authors/pauthor | .//author[fname]"):
        rid = strsplit(_attr(a, "rid") or "", "\\s+")
        orcid = _attr(a, "authorid")
        authors.append(
            {
                "given": m1(a, "./fname"),
                "family": m1(a, "./surname"),
                "orcid": orcid if orcid is not None else m1(a, "./authorid"),
                "affs": [aff[r] for r in rid if r in aff],
            }
        )

    def at(a: str) -> str:
        return _attr(root, a) or ""

    date = at("dateiso")
    if grepl("^[0-9]{8}$", date):
        date = f"{date[:4]}-{date[4:6]}-{date[6:8]}"
    date = str(sub("-00(-00)?$", "", date))
    t = _first(root, ".//doctitle")
    meta = {
        "title_markup": None if t is None else inl(t),
        "authors": authors,
        "abstract": [a for a in abstract if _blk_plain(a)],
        "keywords": [_tei_squish(_text(k)) for k in _all(kg[0], ".//kwd")] if kg else [],
        "doi": m1(root, ".//doi"),
        "journal": at("jtitle"),
        "issn": at("eissn") or at("issn"),
        "publisher": at("pubname"),
        "volume": at("volid"),
        "issue": at("issueno"),
        "fpage": at("fpage"),
        "lpage": at("lpage"),
        "date": date,
        "language": lang,
        "license_url": at("license"),
        "refs": [r for r in refs if r],
        "version": "scielo-sps-" + at("sps"),
    }
    return _blocks_to_bibr12(xml_path, blocks, meta, "scielo")


# --- text with positions: pdf2xml and printer page descriptions -------------------


def _num(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return math.nan


def _nan(x: float) -> bool:
    return x != x


def _median(xs: Sequence[float]) -> float:
    v = [x for x in xs if not _nan(x)]
    return statistics.median(v) if v else math.nan


def _r_round(x: float) -> float:
    return x if _nan(x) else float(round(x))


def _join_lines(lines: Sequence[str]) -> str:
    """Lines joined with a space, a word broken at the end of a line joined again."""
    txt = lines[0]
    for p in lines[1:]:
        if grepl("[[:alpha:]]-$", txt) and grepl("^[[:lower:]]", p):
            txt = str(sub("-$", "", txt)) + p
        else:
            txt = f"{txt} {p}"
    return txt


def _positions_to_blocks(d: list[dict[str, Any]]) -> list[Block]:
    """Port of ``.positions_to_blocks()``: text pieces with their position (``page``, ``x``,
    ``y`` from the top, ``w``, ``size``, ``text``) joined into lines and paragraphs; a short
    line in a font larger than the text's is a heading."""
    d = [r for r in d if str(trimws(r["text"])) and not _nan(r["y"])]
    if not d:
        return []

    def nan_last(v: float) -> tuple[int, float]:
        return (1, 0.0) if _nan(v) else (0, v)

    d = sorted(d, key=lambda r: (r["page"], nan_last(r["y"]), nan_last(r["x"])))
    tol = max(1.0, _median([r["size"] for r in d]) * 0.4)
    line = 0
    last_page: Any = -1
    last_y = -math.inf
    for r in d:
        if r["page"] != last_page or abs(r["y"] - last_y) > tol:
            line += 1
        r["line"] = line
        last_page, last_y = r["page"], r["y"]
    lines = []
    for k in range(1, line + 1):
        ls = sorted((r for r in d if r["line"] == k), key=lambda r: nan_last(r["x"]))
        txt = ls[0]["text"]
        for j in range(1, len(ls)):
            gap = ls[j]["x"] - (ls[j - 1]["x"] + ls[j - 1]["w"])
            sep = (
                " "
                if _nan(gap)
                or gap > 0.2 * ls[j]["size"]
                or grepl("\\s$", txt)
                or grepl("^\\s", ls[j]["text"])
                else ""
            )
            txt = txt + sep + ls[j]["text"]
        sizes = [r["size"] for r in ls]
        lines.append(
            {
                "page": ls[0]["page"],
                "y": sum(r["y"] for r in ls) / len(ls),
                "size": math.nan if any(_nan(s) for s in sizes) else max(sizes),
                "text": _tei_squish(txt),
            }
        )
    lines.sort(key=lambda r: (r["page"], r["y"]))
    counts = Counter(_r_round(r["size"]) for r in lines if not _nan(r["size"]))
    body_size = (
        min(s for s, n in counts.items() if n == max(counts.values())) if counts else math.nan
    )
    blocks: list[Block] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            blocks.append(_blk_p(_tei_esc(_tei_squish(_join_lines(para)))))
        para.clear()

    prev = None
    for ln in lines:
        heading = _r_round(ln["size"]) >= body_size + 2 and len(ln["text"]) < 150
        gap = 0 if prev is None or prev["page"] != ln["page"] else ln["y"] - prev["y"]
        if heading:
            flush()
            blocks.append(_blk_h(_tei_esc(ln["text"]), 1))
        else:
            if prev is not None and (
                gap > 1.8 * ln["size"] or abs(_r_round(ln["size"]) - _r_round(prev["size"])) >= 2
            ):
                flush()
            para.append(ln["text"])
        prev = ln
    flush()
    return blocks


def _fill_median(d: list[dict[str, Any]], key: str) -> None:
    m = _median([r[key] for r in d])
    for r in d:
        if _nan(r[key]):
            r[key] = m


def _pdf2xml_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.pdf2xml_to_bibr12()``: poppler's pdftohtml -xml output as a paper."""
    root = _root(_xml_read_plain(xml_path))
    font_size: dict[str, float] = {}
    for f in _all(root, "//fontspec"):
        font_size.setdefault(_attr(f, "id") or "NA", _num(_attr(f, "size")))
    d: list[dict[str, Any]] = []
    for k, page in enumerate(_all(root, "//page"), 1):
        d.extend(
            {
                "page": k,
                "x": _num(_attr(t, "left")),
                "y": _num(_attr(t, "top")),
                "w": _num(_attr(t, "width")),
                "size": font_size.get(_attr(t, "font") or "NA", math.nan),
                "text": _text(t),
            }
            for t in _all(page, ".//text")
        )
    if not d:
        raise ValueError("the pdf2xml file holds no text")
    _fill_median(d, "size")
    return _blocks_to_bibr12(xml_path, _positions_to_blocks(d), {"version": "pdf2xml"}, "pdf2xml")


def _aps_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.aps_to_bibr12()``: a printer's page description (``<Aps>`` glyph runs)."""
    root = _root(_xml_read_plain(xml_path))
    d: list[dict[str, Any]] = []
    for k, page in enumerate(_all(root, "//Page"), 1):
        for g in _all(page, ".//Glyphs"):
            tr = (_attr(g, "RenderTransform") or "").split()
            text_node = _first(g, "./Text")
            d.append(
                {
                    "page": k,
                    "x": _num(tr[4]) if len(tr) > 4 else math.nan,
                    "y": _num(tr[5]) if len(tr) > 5 else math.nan,
                    "w": _num(_attr(_first(g, "./Size"), "Width")),
                    "size": _num(_attr(_first(g, "./Font"), "SizePoints")),
                    "text": "NA" if text_node is None else _text(text_node),
                }
            )
    if not d:
        raise ValueError("the page description holds no text")
    _fill_median(d, "size")
    for r in d:
        if _nan(r["w"]):
            r["w"] = 0.0
    return _blocks_to_bibr12(xml_path, _positions_to_blocks(d), {"version": "aps"}, "aps")


# --- OCR lines, word lists, spreadsheets -------------------------------------------


def _ocr_lines_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.ocr_lines_to_bibr12()``: OCR output (``<document><page><par><line>``)."""
    root = _root(_xml_read_plain(xml_path))
    blocks = []
    for p in _all(root, "//par"):
        lines = [x for x in (_tei_squish(_text(n)) for n in _all(p, ".//line | .//row")) if x]
        if lines:
            blocks.append(_blk_p(_tei_esc(_join_lines(lines))))
    return _blocks_to_bibr12(xml_path, blocks, {"version": "ocr"}, "ocr")


_PART_SPLIT = (
    "(?<=[.!?])\\s+(?=(Abstract|ABSTRACT|Introduction|INTRODUCTION|Methods?|METHODS?|Results|RESULTS|"
    "Discussion|DISCUSSION|Conclusions?|CONCLUSIONS?|References|REFERENCES)\\b)"
)


def _segments_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.segments_to_bibr12()``: a list of words (``<root><segment>``), split at the
    part names a paper prints."""
    root = _root(_xml_read_plain(xml_path))
    txt = _tei_squish(" ".join(_text(s) for s in _all(root, "//segment")))
    if not txt:
        raise ValueError("the file holds no words")
    blocks = [_blk_p(_tei_esc(p)) for p in strsplit(txt, _PART_SPLIT, perl=True)]
    return _blocks_to_bibr12(xml_path, blocks, {"version": "segments"}, "segments")


_SHEET_RULES: dict[str, Any] = {"italic": ("i",), "bold": ("b",), "sup": ("sup",), "sub": ("sub",)}


def _spreadsheet_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.spreadsheet_to_bibr12()``: a spreadsheet a typesetting system wrote an
    article into (``<Workbook>``): each cell's text, split at its line breaks."""
    from lxml import etree

    root = _root(_xml_read_plain(xml_path))
    blocks = []
    for cell in _all(root, "//Cell/Data"):
        for b in _all(cell, ".//br"):
            x = etree.Element("x")
            x.text = "@@PARA@@"
            x.tail = b.tail
            b.getparent().replace(b, x)
        for p in _blk_inline(cell, _SHEET_RULES).split("@@PARA@@"):
            p = _tei_squish(p)
            if _blk_plain(p):
                blocks.append(_blk_p(p))
    t = _first(root, "//DocumentProperties/Title")
    title = None if t is None else _text(t)
    if title is None or grepl("\\.(indd|docx?|pdf)\\s*$", title, ignore_case=True):
        title = ""
    return _blocks_to_bibr12(
        xml_path, blocks, {"title": title, "version": "spreadsheet"}, "spreadsheet"
    )
