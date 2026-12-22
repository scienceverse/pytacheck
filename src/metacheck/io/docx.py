"""Word files: the single-file XML package, Word 2003's XML and real .docx archives.

Port of ``R/import-office.R`` (Word part) and ``R/import-docx*.R`` (metacheck 0.5.2).
A paragraph's style tells a heading from text (Word's "Heading 1", "Titre 2",
"Uberschrift 3" in any language, or the outline level a style sets); a paragraph
set bold or centred by hand can be a heading too (``R/import-docx-headings.R``).
Lists, tables (merged cells repeated), links, footnotes, endnotes, figures,
equations (OMML as MathML), italics, bold, superscripts and subscripts are kept.
A .docx file's reference list is read from whichever citation manager wrote it
(Zotero, Mendeley, EndNote, Paperpile, Citavi or Word's own sources), as structured
fields, and each citation field becomes a cross-reference to the references it cites; without a
citation manager, the list under the "References" heading is parsed and the
citations are found in the text by author and year. The blocks are then read as a
paper as every format without JATS's structure is
(:func:`metacheck.io.xml_blocks._blocks_to_bibr12`).
"""

from __future__ import annotations

import base64
import binascii
import copy
import os
import posixpath
import re
import tempfile
import unicodedata
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from metacheck._json import loads as _json_loads
from metacheck._r import compile_r, grepl, gsub, strsplit, sub, trimws
from metacheck.io.jats import _blk_plain, _tei_attr, _tei_esc, _tei_squish
from metacheck.io.xml_blocks import (
    Block,
    _blk_fig,
    _blk_h,
    _blk_heading_kind,
    _blk_is_reference_entry,
    _blk_list,
    _blk_not_title,
    _blk_note,
    _blk_p,
    _blk_reference_list_end,
    _blk_table,
    _blocks_to_bibr12,
    _xml_read_plain,
)

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__: list[str] = []

Ref = dict[str, Any]


# --- searching a document without namespaces ---------------------------------


def _is_el(x: Any) -> bool:
    return x is not None and isinstance(getattr(x, "tag", None), str)


def _first(node: Any, xpath: str) -> Any:
    """xml2's ``xml_find_first()``: the first node a path finds, or ``None``."""
    if node is None:
        return None
    found = node.xpath(xpath)
    return found[0] if found else None


def _all(node: Any, xpath: str) -> list[Any]:
    """xml2's ``xml_find_all()``: the nodes a path finds ([] for a missing node)."""
    if node is None:
        return []
    return list(node.xpath(xpath))


def _attr(node: Any, name: str) -> str | None:
    """xml2's ``xml_attr()``: an attribute's value; ``None`` for a missing node or attribute."""
    if not _is_el(node):
        return None
    v = node.get(name)
    return None if v is None else str(v)


def _children(node: Any) -> list[Any]:
    """xml2's ``xml_children()``: the child elements."""
    if not _is_el(node):
        return []
    return [c for c in node if _is_el(c)]


def _xtext(node: Any) -> str | None:
    """xml2's ``xml_text()``: a node's text without comments; ``None`` for a missing node."""
    if node is None:
        return None
    if isinstance(node, str):  # an attribute's value
        return str(node)
    return "".join(
        str(t) for t in (node.xpath(".//text()[not(parent::comment())]") if _is_el(node) else [])
    )


def _lname(node: Any) -> str:
    tag: str = node.tag
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _as_int(x: str | None) -> int | None:
    """R's ``as.integer()`` of an attribute's text (NA for none or a non-number)."""
    if x is None:
        return None
    try:
        return int(float(str(x).strip()))
    except (ValueError, OverflowError):
        return None


# --- inline markup -------------------------------------------------------------


def _word_on(node: Any) -> bool | None:
    """Port of ``.word_on()``: an on/off setting (w:b) is on; ``None`` when absent.

    Word switches a setting off with "0", "false" or "off"; "none" is the value of
    an underline that is absent.
    """
    if node is None:
        return None
    return (_attr(node, "w-val") or "true") not in ("0", "false", "off", "none")


def _xref(rids: str, text: str) -> str:
    return f'<xref ref-type="bibr" rid="{_tei_attr(rids)}">{text}</xref>'


_RUN_TEXT = {"tab": " ", "br": " ", "cr": " ", "noBreakHyphen": "-", "softHyphen": "­"}


def _word_inline(node: Any, links: Mapping[str, str] | None = None) -> str:
    """Port of ``.word_inline()``: a Word paragraph's or run container's content as JATS
    inline markup.

    A citation manager's citation field (its begin marker names the references it
    cites in ``mc-rids``, set by :func:`_docx_refs_extract_all`) becomes a
    cross-reference around the text shown between its separate and end markers; a
    field inside it (a link) is counted so that its end marker does not end the
    citation.
    """
    links = links or {}
    out: list[str] = []
    cite: dict[str, Any] | None = None
    for ch in _children(node):
        nm = _lname(ch)
        if nm == "r":
            fld = _first(ch, "./fldChar")
            if fld is not None:
                ftype = _attr(fld, "w-fldCharType")
                rids = _attr(fld, "mc-rids")
                if ftype == "begin":
                    if cite is not None:
                        cite["depth"] += 1
                    elif rids is not None:
                        cite = {"rids": rids, "from": None, "depth": 0}
                elif ftype == "separate":
                    if cite is not None and cite["depth"] == 0:
                        cite["from"] = len(out)
                elif ftype == "end" and cite is not None:
                    if cite["depth"] > 0:
                        cite["depth"] -= 1
                    else:
                        if cite["from"] is not None:
                            shown = "".join(out[cite["from"] :])
                            out = [*out[: cite["from"]], _xref(cite["rids"], shown)]
                        cite = None
                continue
            pieces = []
            for k in _children(ch):
                kn = _lname(k)
                if kn == "t":
                    pieces.append(_tei_esc(_xtext(k) or ""))
                else:
                    pieces.append(_RUN_TEXT.get(kn, ""))
            txt = "".join(pieces)
            if not txt:
                continue
            rpr = _first(ch, "./rPr")
            if rpr is not None:
                va = _attr(_first(rpr, "./vertAlign"), "w-val") or ""
                if va == "superscript":
                    txt = f"<sup>{txt}</sup>"
                if va == "subscript":
                    txt = f"<sub>{txt}</sub>"
                if _word_on(_first(rpr, "./i")) is True:
                    txt = f"<italic>{txt}</italic>"
                if _word_on(_first(rpr, "./b")) is True:
                    txt = f"<bold>{txt}</bold>"
            out.append(txt)
        elif nm in ("hyperlink", "hlink"):
            inner = _word_inline(ch, links)
            rid = _attr(ch, "r-id")
            if rid is not None:
                href = links.get(rid)
            else:
                href = _attr(ch, "w-dest")
                if href is None:
                    href = _attr(ch, "dest")
            if href is not None and grepl("^(https?|ftp)://|^www\\.", href):
                out.append(f'<ext-link href="{_tei_attr(href)}">{inner}</ext-link>')
            else:
                out.append(inner)
        elif nm in ("ins", "smartTag", "fldSimple", "sdt", "sdtContent", "customXml", "moveTo"):
            inner = _word_inline(ch, links)
            # a Mendeley Cite citation: a content control that names its references
            rids = _attr(ch, "mc-rids")
            out.append(_xref(rids, inner) if rids is not None and inner else inner)
        elif nm == "oMathPara":
            for m in _all(ch, "./oMath"):
                out.append(f"<disp-formula>{_omml_to_mathml(m, 'block')}</disp-formula>")
        elif nm == "oMath":
            out.append(f"<inline-formula>{_omml_to_mathml(ch, 'inline')}</inline-formula>")
    return "".join(out)


# --- equations: OMML as MathML (R/import-docx-equations.R) ----------------------

_MATHML_NS = "http://www.w3.org/1998/Math/MathML"


def _omml_to_mathml(omath: Any, display: str = "inline") -> str:
    """Port of ``.omml_to_mathml()``: an OOXML Math node as a MathML ``<math>`` string.

    Text runs, fractions, sub- and superscripts, radicals, n-ary operators and
    delimiters are translated; any other construct passes through as its content.
    The string is the document xml2 writes (a line end after the element).
    """
    from lxml import etree

    root = etree.Element("math", nsmap={None: _MATHML_NS})  # type: ignore[dict-item]
    root.set("display", display)
    for child in _children(omath):
        _omml_node(child, root)
    return etree.tostring(root, encoding="unicode") + "\n"


def _mchild(parent: Any, tag: str, text: str | None = None) -> Any:
    from lxml import etree

    el = etree.SubElement(parent, f"{{{_MATHML_NS}}}{tag}")
    if text is not None:
        el.text = text
    return el


def _omml_node(node: Any, parent: Any) -> None:
    nm = _lname(node)
    if nm == "r":
        _omml_run(node, parent)
    elif nm == "f":
        mfrac = _mchild(parent, "mfrac")
        _omml_mrow(_first(node, "./num"), mfrac)
        _omml_mrow(_first(node, "./den"), mfrac)
    elif nm in ("sSub", "sSup", "sSubSup"):
        tag, parts = {
            "sSub": ("msub", ("e", "sub")),
            "sSup": ("msup", ("e", "sup")),
            "sSubSup": ("msubsup", ("e", "sub", "sup")),
        }[nm]
        w = _mchild(parent, tag)
        for p in parts:
            _omml_mrow(_first(node, f"./{p}"), w)
    elif nm == "rad":
        _omml_radical(node, parent)
    elif nm == "nary":
        _omml_nary(node, parent)
    elif nm == "d":
        _omml_delimiter(node, parent)
    else:
        _omml_children(node, parent)


def _omml_children(node: Any, parent: Any) -> None:
    for child in _children(node):
        _omml_node(child, parent)


def _omml_mrow(node: Any, parent: Any) -> None:
    mrow = _mchild(parent, "mrow")
    if node is not None:
        _omml_children(node, mrow)


def _omml_kind(ch: str) -> str:
    if "0" <= ch <= "9":
        return "mn"
    if ("A" <= ch <= "Z") or ("a" <= ch <= "z"):
        return "mi"
    return "mo"


def _omml_run(r: Any, parent: Any) -> None:
    """A text run as mi/mn/mo tokens, one per run of characters of the same kind."""
    text = "".join(_xtext(t) or "" for t in _all(r, ".//t"))
    if not text:
        return
    start = 0
    for i in range(1, len(text) + 1):
        if i == len(text) or _omml_kind(text[i]) != _omml_kind(text[start]):
            _mchild(parent, _omml_kind(text[start]), text[start:i])
            start = i


def _omml_radical(rad: Any, parent: Any) -> None:
    deg_hide = _first(rad, "./radPr/degHide")
    hidden = deg_hide is not None and _attr(deg_hide, "m-val") not in ("0", "false")
    deg = _first(rad, "./deg")
    # a plain square root's degree box is blank even when degHide is absent or false
    if not hidden:
        hidden = deg is None or not str(trimws(_xtext(deg) or ""))
    base = _first(rad, "./e")
    if hidden:
        sq = _mchild(parent, "msqrt")
        if base is not None:
            _omml_children(base, sq)
    else:
        root = _mchild(parent, "mroot")
        _omml_mrow(base, root)
        _omml_mrow(deg, root)


def _omml_nary(nary: Any, parent: Any) -> None:
    chr_node = _first(nary, "./naryPr/chr")
    op = "∫" if chr_node is None else (_attr(chr_node, "m-val") or "NA")
    sub_node = _first(nary, "./sub")
    sup_node = _first(nary, "./sup")
    mrow = _mchild(parent, "mrow")
    if sub_node is not None and sup_node is not None:
        w = _mchild(mrow, "msubsup")
        _mchild(w, "mo", op)
        _omml_mrow(sub_node, w)
        _omml_mrow(sup_node, w)
    elif sub_node is not None:
        w = _mchild(mrow, "msub")
        _mchild(w, "mo", op)
        _omml_mrow(sub_node, w)
    elif sup_node is not None:
        w = _mchild(mrow, "msup")
        _mchild(w, "mo", op)
        _omml_mrow(sup_node, w)
    else:
        _mchild(mrow, "mo", op)
    e = _first(nary, "./e")
    if e is not None:
        _omml_children(e, mrow)


def _omml_delimiter(d: Any, parent: Any) -> None:
    beg = _attr(_first(d, "./dPr/begChr"), "m-val")
    end = _attr(_first(d, "./dPr/endChr"), "m-val")
    mrow = _mchild(parent, "mrow")
    _mchild(mrow, "mo", "(" if beg is None else beg)
    for e in _all(d, "./e"):
        _omml_mrow(e, mrow)
    _mchild(mrow, "mo", ")" if end is None else end)


# --- headings made by hand (R/import-docx-headings.R) ----------------------------

Traits = dict[str, dict[str, bool]]


def _word_style_traits(st: Sequence[Any]) -> Traits:
    """Port of ``.word_style_traits()``: the bold and centred setting of each style.

    A style without a setting of its own takes that of the style it is based on.
    """
    if not st:
        return {"bold": {}, "center": {}}
    ids = [_attr(s, "w-styleId") or "" for s in st]
    based = [_attr(_first(s, "./basedOn"), "w-val") or "" for s in st]
    own_bold = [_word_on(_first(s, "./rPr/b")) for s in st]
    jc = [_attr(_first(s, "./pPr/jc"), "w-val") or "" for s in st]
    own_center: list[bool | None] = [(j == "center") if j else None for j in jc]

    def inherit(own: list[bool | None]) -> dict[str, bool]:
        out = list(own)
        for i in range(len(ids)):
            k = i
            steps = 0
            while out[i] is None and based[k] and steps < 20:
                k2 = ids.index(based[k]) if based[k] in ids else None
                if k2 is None:
                    break
                k = k2
                out[i] = own[k]
                steps += 1
        res: dict[str, bool] = {}
        for sid, v in zip(ids, out, strict=True):
            res.setdefault(sid, bool(v))
        return res

    return {"bold": inherit(own_bold), "center": inherit(own_center)}


def _word_bold_or_centred(p: Any, traits: Traits) -> str:
    """Port of ``.word_bold_or_centred()``: "centred", "bold", or "" for neither."""
    sid = _attr(_first(p, "./pPr/pStyle"), "w-val") or ""

    def style_is(which: str, sid: str) -> bool:
        return bool(sid) and traits[which].get(sid) is True

    jc = _attr(_first(p, "./pPr/jc"), "w-val") or ""
    if (jc == "center") if jc else style_is("center", sid):
        return "centred"
    runs = _all(p, ".//r[t[normalize-space(.) != '']]")
    if not runs:
        return ""
    for r in runs:
        bold = _word_on(_first(r, "./rPr/b"))
        if bold is None:
            rs = _attr(_first(r, "./rPr/rStyle"), "w-val") or ""
            bold = True if style_is("bold", rs) else style_is("bold", sid)
        if not bold:
            return ""
    return "bold"


_WORD_CAPTION_START = (
    "^(supplementa(ry|l)\\s+)?(fig(ure)?|table|tabla|tabela|tableau|tabelle|tabel|"
    "figura|abbildung|figuur)(?![[:alpha:]])"
)
_WORD_REFERENCE_ENTRY = (
    "\\((1[6-9]|20)\\d{2}[a-z]?(,[^)]{0,30})?\\)\\s*[.,]"
    "|\\b(1[6-9]|20)\\d{2}\\s*;\\s*\\d"
    "|\\b10\\.\\d{4,9}/|https?://|\\bwww\\."
)


def _word_reads_as_heading(plain: str) -> bool:
    """Port of ``.word_reads_as_heading()``: a short text with the shape of a heading.

    At most 20 words and 200 characters, with a letter; not ending in a comma,
    semicolon or colon; a full stop at the end only when it is at most six words;
    not a caption and not a reference entry.
    """
    plain = str(trimws(plain))
    words = strsplit(plain, "\\s+")
    n = len(plain)
    if not n or n > 200 or len(words) > 20:
        return False
    if not grepl("[[:alpha:]]", plain):
        return False
    last = plain[-1]
    if last in (",", ";", ":"):
        return False
    if last == "." and len(words) > 6:
        return False
    if grepl(_WORD_CAPTION_START, plain, ignore_case=True, perl=True):
        return False
    return not grepl(_WORD_REFERENCE_ENTRY, plain, ignore_case=True, perl=True)


# Headings a manuscript's body starts with: bold or centred lines above the first
# of them are its title page (title, authors, affiliations)
_WORD_BODY_OPENERS = (
    "abstract", "summary", "introduction", "background", "keywords", "key words",
    "method", "methods", "significance statement", "public significance statement",
)  # fmt: skip
# Labels of the parts of a title page, which stay headings
_WORD_TITLE_PAGE_LABELS = (
    "affiliations", "author affiliations", "authors and affiliations",
    "author information", "author note", "authors", "corresponding author",
    "correspondence", "highlights", "running head",
)  # fmt: skip


def _word_heading_key(text: str) -> str:
    """Port of ``.word_heading_key()``: a heading's text in lower case, without its
    number and closing mark."""
    t = _tei_squish(_blk_plain(text)).lower()
    t = str(sub("^[0-9]+(\\.[0-9]+)*\\.?\\s*", "", t))
    return str(sub("[.:]+$", "", str(trimws(t))))


def _word_hand_headings(blocks: list[Block]) -> list[Block]:
    """Port of ``.word_hand_headings()``: which headings made by hand stay headings.

    A bold or centred line above the first "Abstract" or "Introduction" is part of
    the title page, and is text unless it is a title page's label; the first of
    them is the title when no paragraph has a title style. Under a line that only
    names a table or figure it is that table's title; after the references heading
    a line with a year is a reference. A heading that stays is one level below the
    last heading with a heading style above it.
    """
    blocks = [dict(b) for b in blocks]
    # a paragraph in the title style is the title only at the top of the document
    in_body = False
    for i, b in enumerate(blocks):
        if b["type"] == "title":
            if in_body or _blk_heading_kind(b["text"]) is not None:
                blocks[i] = _blk_h(b["text"], 1)
                in_body = True
        elif b["type"] in ("h", "p", "list", "table"):
            in_body = True

    is_hand = [b.get("hand") is not None for b in blocks]
    if not any(is_hand):
        return blocks

    def demote(i: int) -> None:
        blocks[i] = _blk_p(blocks[i]["text"])
        is_hand[i] = False

    key = [_word_heading_key(b["text"]) if b["type"] in ("h", "p") else "" for b in blocks]
    has_title = any(b["type"] == "title" for b in blocks)

    # the title page (also "Abstract" and "Keywords" in the other known languages)
    other_language = [
        bool(key[i])
        and len(key[i]) < 60
        and _blk_heading_kind(blocks[i]["text"]) in ("abstract", "keywords")
        for i in range(len(blocks))
    ]
    opener = next(
        (i for i in range(len(blocks)) if key[i] in _WORD_BODY_OPENERS or other_language[i]), None
    )
    first = next(i for i, b in enumerate(blocks) if b["type"] in ("h", "p"))
    if (
        not has_title
        and is_hand[first]
        and opener != first
        and not _blk_not_title(_blk_plain(blocks[first]["text"]))
    ):
        blocks[first] = {"type": "title", "text": blocks[first]["text"]}
        is_hand[first] = False
    if opener is not None and opener > 0:
        for i in [i for i in range(len(blocks)) if is_hand[i] and i < opener]:
            if key[i] not in _WORD_TITLE_PAGE_LABELS:
                demote(i)

    # a table's or figure's title, and entries of the reference list
    caption_line = _WORD_CAPTION_START + "\\s*S?[0-9]+[a-z]?\\.?\\s*$"
    in_refs = False
    for i in range(len(blocks)):
        b = blocks[i]
        if b["type"] == "h" and not is_hand[i]:
            in_refs = _blk_heading_kind(b["text"]) == "references"
        if not is_hand[i]:
            continue
        if _blk_heading_kind(b["text"]) == "references":
            in_refs = True
            continue
        prev = _blk_plain(blocks[i - 1]["text"]) if i > 0 and blocks[i - 1]["type"] == "p" else ""
        if grepl(caption_line, prev, ignore_case=True, perl=True) or (
            in_refs and grepl("\\b(1[6-9]|20)\\d{2}\\b", _blk_plain(b["text"]))
        ):
            demote(i)

    # levels
    styled = 0
    for i, b in enumerate(blocks):
        if b["type"] != "h":
            continue
        if is_hand[i]:
            b["level"] = styled + 1
        else:
            styled = b["level"]
        b.pop("hand", None)
    return blocks


# --- the body ---------------------------------------------------------------------

_HEADING_STYLE = "^(heading|titre|.berschrift|t.tulo|kop|titolo|nadpis|otsikko|rubrik)\\s*([1-9])$"
_TITLE_STYLE = "(^|[ _.])(article )?(title|titre|titel|titulo|titolo)$"


def _ascii_translit(x: str) -> str:
    """iconv's ASCII//TRANSLIT with ``sub = ""``, for a style name ("título" -> "titulo")."""
    return unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode("ascii")


def _word_heading_level(
    p: Any, styles: Mapping[str, str], outline: Mapping[str, int]
) -> int | None:
    ppr = _first(p, "./pPr")
    lvl = _as_int(_attr(_first(ppr, "./outlineLvl"), "w-val"))
    if lvl is not None and lvl < 9:
        return lvl + 1
    sid = _attr(_first(ppr, "./pStyle"), "w-val") or ""
    if not sid:
        return None
    if sid in outline:
        return outline[sid] + 1
    name = styles.get(sid)
    if name is None:
        name = sid.lower()
    m = compile_r(_HEADING_STYLE).search(name)
    if m:
        return int(m.group(2))
    # a journal template's title style ("MDPI_1.2 title", "Article Title"), not a
    # part's own labelled heading ("Abstract Title", Quarto's docx)
    if not grepl("^abstract", name) and grepl(_TITLE_STYLE, _ascii_translit(name)):
        return 0
    if name in ("title", "titre", "titel", "titulo", "título", "titolo"):
        return 0
    return None


def _word_hand_heading(p: Any, txt: str, styles: Mapping[str, str], traits: Traits) -> str:
    sid = _attr(_first(p, "./pPr/pStyle"), "w-val") or ""
    name = styles.get(sid)
    if (name if name is not None else sid.lower()).startswith("toc"):
        return ""
    # not a picture or an equation set on a line of its own
    if _all(p, ".//*[local-name()='blip' or local-name()='imagedata' or local-name()='oMath']"):
        return ""
    return _word_bold_or_centred(p, traits) if _word_reads_as_heading(_blk_plain(txt)) else ""


def _word_blocks(
    body: Any,
    styles: Mapping[str, str],
    outline: Mapping[str, int],
    links: Mapping[str, str],
    traits: Traits | None = None,
) -> list[Block]:
    """Port of ``.word_blocks()``: the blocks of a Word document body.

    *styles*: style id -> style name (lower case); *outline*: style id -> outline
    level (0 = heading 1); *traits*: the bold and centred setting of each style, to
    find headings made by hand (``None``: headings with a heading style only).
    """
    blocks: list[Block] = []
    pending: list[str] = []

    def end_list() -> None:
        if pending:
            blocks.append(_blk_list(list(pending)))
        pending.clear()

    for ch in _children(body):
        nm = _lname(ch)
        if nm == "p":
            txt = _tei_squish(_word_inline(ch, links))
            if not _blk_plain(txt):
                continue
            lvl = _word_heading_level(ch, styles, outline)
            is_list = _first(ch, "./pPr/numPr | ./pPr/listPr") is not None
            cue = ""
            if lvl is not None and len(_blk_plain(txt)) < 300:
                end_list()
                blocks.append({"type": "title", "text": txt} if lvl == 0 else _blk_h(txt, lvl))
            elif is_list:
                pending.append(txt)
            elif traits is not None and (cue := _word_hand_heading(ch, txt, styles, traits)):
                # a heading made by hand: bold throughout or centred
                end_list()
                blocks.append({**_blk_h(txt, 1), "hand": cue})
            else:
                end_list()
                blocks.append(_blk_p(txt))
        elif nm == "tbl":
            end_list()
            # merged cells are repeated; a table inside a cell is part of that cell's text
            rows = _docx_table_grid(ch, links)
            if rows:
                blocks.append(_blk_table(rows))
        elif nm in ("sdt", "sdtContent", "customXml", "sect", "subSection"):
            end_list()
            inner = _first(ch, "./sdtContent") if nm == "sdt" else ch
            blocks.extend(_word_blocks(inner, styles, outline, links, traits))
    end_list()
    return blocks


def _docx_table_grid(tbl: Any, links: Mapping[str, str]) -> list[list[str]]:
    """Port of ``.docx_table_grid()``: a table's merged cells expanded into a grid.

    A column merge (gridSpan) repeats a cell's text in every column it spans, a row
    merge (vMerge) repeats the cell above it, and gridBefore/gridAfter are empty
    columns.
    """

    def int_attr(node: Any, xpath: str) -> int:
        n = _first(node, xpath)
        if n is None:
            return 0
        v = _as_int(_attr(n, "w-val"))
        return 0 if v is None else v

    rows: list[list[tuple[str, bool]]] = []
    for tr in _all(tbl, "./tr"):
        before = int_attr(tr, "./trPr/gridBefore")
        after = int_attr(tr, "./trPr/gridAfter")
        cells: list[tuple[str, bool]] = [("", False)] * max(before, 0)
        for tc in _all(tr, "./tc"):
            text = _tei_squish(" ".join(_word_inline(p, links) for p in _all(tc, ".//p")))
            span_node = _first(tc, ".//gridSpan")
            span = 1 if span_node is None else (_as_int(_attr(span_node, "w-val")) or 1)
            vm = _first(tc, ".//vMerge")
            continues = vm is not None and _attr(vm, "w-val") in (None, "continue")
            cells.extend([(text, continues)] * max(span, 1))
        cells.extend([("", False)] * max(after, 0))
        rows.append(cells)
    # a vMerge continuation cell repeats the cell above it in the same column
    for r in range(1, len(rows)):
        for c in range(len(rows[r])):
            if rows[r][c][1] and c < len(rows[r - 1]):
                rows[r][c] = (rows[r - 1][c][0], True)
    return [[t for t, _ in row] for row in rows]


def _word_styles(st: Sequence[Any]) -> tuple[dict[str, str], dict[str, int]]:
    """The name (lower case) and outline level of each style, by its id."""
    styles: dict[str, str] = {}
    outline: dict[str, int] = {}
    for s in st:
        sid = _attr(s, "w-styleId") or ""
        styles.setdefault(sid, (_attr(_first(s, "./name"), "w-val") or "").lower())
        lvl = _as_int(_attr(_first(s, "./pPr/outlineLvl"), "w-val"))
        if lvl is not None and lvl < 9:
            outline.setdefault(sid, lvl)
    return styles, outline


# --- a Word XML file (single-file package, or Word 2003) ---------------------------------


def _word_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.word_to_bibr12()``: a Word XML file (single-file package, or Word 2003)."""
    xml = _xml_read_plain(xml_path)
    root = xml.getroot()

    def part(name: str) -> Any:
        return _first(root, f"//part[@pkg-name='{name}' or @name='{name}']/xmlData")

    doc = part("/word/document.xml")
    styles_node = part("/word/styles.xml")
    if doc is None:
        # Word 2003: one document with its styles
        doc = root
        styles_node = _first(doc, ".//styles")
    body = _first(doc, ".//body")
    if body is None:
        raise ValueError("the Word file has no body")
    st = _all(styles_node, ".//style")
    styles, outline = _word_styles(st)
    rels = _all(
        root,
        "//part[contains(@pkg-name, 'document.xml.rels') or contains(@name, 'document.xml.rels')]//Relationship",
    )
    links: dict[str, str] = {}
    for r in rels:
        links.setdefault(_attr(r, "Id") or "NA", _attr(r, "Target") or "")
    blocks = _word_hand_headings(_word_blocks(body, styles, outline, links, _word_style_traits(st)))
    # footnotes and endnotes
    fn_part = part("/word/footnotes.xml")
    notes = (
        _all(body, ".//footnote") if fn_part is None else _all(fn_part, ".//footnote[not(@w-type)]")
    )
    for n in notes:
        txt = _tei_squish(" ".join(_word_inline(p, links) for p in _all(n, ".//p")))
        if _blk_plain(txt):
            blocks.append(_blk_note(txt, _attr(n, "w-id") or ""))
    title, blocks = _take_title(blocks, part("/docProps/core.xml"))
    meta = {"title_markup": title or None, "version": "word"}
    return _blocks_to_bibr12(xml_path, blocks, meta, "word")


def _take_title(blocks: list[Block], core: Any) -> tuple[str, list[Block]]:
    """The title: a paragraph in the "Title" style, else the document properties' title."""
    titles = [b for b in blocks if b["type"] == "title"]
    title = titles[0]["text"] if titles else ""
    blocks = [b for b in blocks if b["type"] != "title"]
    if not title and core is not None:
        t = _xtext(_first(core, ".//title"))
        # a template's own title ("Type of the Paper (Article, Review...)") is none
        if t is not None and not grepl("\\.(docx?|indd)$", t) and not _blk_not_title(t):
            title = _tei_esc(_tei_squish(t))
    return title, blocks


# --- a .docx archive: its parts (R/import-docx-unzip.R) ------------------------------------


def _docx_rels_by_type(rels_path: str, owner_dir: str) -> dict[str, str]:
    """Port of ``.docx_rels_by_type()``: a ``.rels`` part's targets, by relationship type."""
    if not os.path.isfile(rels_path):
        return {}
    out: dict[str, str] = {}
    for r in _all(_xml_read_plain(rels_path).getroot(), ".//Relationship"):
        rtype = str(sub("^.*/relationships/", "", _attr(r, "Type") or "NA"))
        target = _attr(r, "Target")
        if target is None:
            continue
        if target.startswith("/"):
            resolved = target[1:]
        else:
            resolved = target if owner_dir == "." else posixpath.join(owner_dir, target)
        out.setdefault(rtype, resolved)
    return out


def _docx_read_parts(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Port of ``.docx_read_parts()``: the parts of a .docx file the reader needs.

    The main document part is found through the package's root relationships, and
    the parts it depends on (styles, footnotes, endnotes) through its own; each
    falls back to the conventional path.
    """
    with tempfile.TemporaryDirectory(prefix="docx") as tmp:
        with zipfile.ZipFile(path) as z:
            z.extractall(tmp)

        def read_part(rel: str | None) -> Any:
            if rel is None:
                return None
            full = os.path.join(tmp, rel)
            if not os.path.isfile(full):
                return None
            return _xml_read_plain(full).getroot()

        root_rels = _docx_rels_by_type(os.path.join(tmp, "_rels", ".rels"), ".")
        doc_path = root_rels.get("officeDocument", "word/document.xml")
        doc_dir = posixpath.dirname(doc_path) or "."
        rels_file = posixpath.join(doc_dir, "_rels", posixpath.basename(doc_path) + ".rels")
        doc_rels = _docx_rels_by_type(os.path.join(tmp, rels_file), doc_dir)

        custom_xml: dict[str, Any] = {}
        custom_dir = os.path.join(tmp, "customXml")
        if os.path.isdir(custom_dir):
            for f in sorted(os.listdir(custom_dir)):
                if compile_r("^item[0-9]+\\.xml$").search(f):
                    custom_xml[f] = _xml_read_plain(os.path.join(custom_dir, f)).getroot()

        rels: dict[str, str] = {}
        if doc_rels:
            # re-read with ids (not just by type), for the links .word_inline() resolves
            for r in _all(read_part(rels_file), ".//Relationship"):
                rels.setdefault(_attr(r, "Id") or "NA", _attr(r, "Target") or "NA")

        return {
            "document": read_part(doc_path),
            "styles": read_part(doc_rels.get("styles", "word/styles.xml")),
            "footnotes": read_part(doc_rels.get("footnotes", "word/footnotes.xml")),
            "endnotes": read_part(doc_rels.get("endnotes", "word/endnotes.xml")),
            "core_props": read_part("docProps/core.xml"),
            "custom_xml": custom_xml,
            "rels": rels,
        }


# --- the bibliography, figures and notes (R/import-docx-sections.R, -footnotes.R) ----------


def _docx_starts_bibliography(p: Any) -> bool:
    """Port of ``.docx_starts_bibliography()``: a paragraph that starts a rendered
    bibliography field (Zotero, Mendeley, EndNote, Paperpile, Citavi or Word's own)."""
    instr = "".join(_xtext(n) or "" for n in _all(p, ".//instrText"))
    if not instr:
        return False
    return bool(
        grepl("ADDIN\\s+ZOTERO_BIBL", instr)
        or grepl("ADDIN\\s+(Mendeley\\s+)?Bibliography", instr, ignore_case=True)
        or grepl("ADDIN\\s+EN\\.REFLIST", instr)
        or grepl("ADDIN\\s+paperpile_bibliography", instr)
        or grepl("ADDIN\\s+CITAVI\\.?\\s?BIBLIOGRAPHY", instr, ignore_case=True)
        or grepl("^\\s*BIBLIOGRAPHY\\b", instr)
    )


def _docx_bibliography_rows(ps: Sequence[Any]) -> list[int]:
    """Port of ``.docx_bibliography_rows()``: the positions of the rendered
    bibliography's paragraphs, from the one that starts the field to the one where
    as many fields have closed as were opened (else to the end)."""
    starts = [_docx_starts_bibliography(p) for p in ps]
    if not any(starts):
        return []
    start = starts.index(True)
    depth = 0
    opened = False
    for i in range(start, len(ps)):
        types = [_attr(f, "w-fldCharType") for f in _all(ps[i], ".//fldChar")]
        opened = opened or "begin" in types
        depth += types.count("begin") - types.count("end")
        if opened and depth <= 0:
            return list(range(start, i + 1))
    return list(range(start, len(ps)))


def _docx_strip_bibliography(body: Any) -> Any:
    """Port of ``.docx_strip_bibliography()``: a copy of the body without the rendered
    bibliography's paragraphs."""
    body = copy.deepcopy(body)
    ps = _all(body, "./p")
    for i in _docx_bibliography_rows(ps):
        p = ps[i]
        parent = p.getparent()
        if p.tail:
            prev = p.getprevious()
            if prev is not None:
                prev.tail = (prev.tail or "") + p.tail
            else:
                parent.text = (parent.text or "") + p.tail
        parent.remove(p)
    return body


def _docx_is_caption(p: Any, caption_style_id: str | None) -> bool:
    if not caption_style_id:
        return False
    return _attr(_first(p, "./pPr/pStyle"), "w-val") == caption_style_id


def _docx_style_id_for_name(styles_xml: Any, name: str) -> str | None:
    """Port of ``.docx_style_id_for_name()``: the id of the style with this English name."""
    for n in _all(styles_xml, ".//style/name"):
        if (_attr(n, "w-val") or "").lower() == name.lower():
            return _attr(n.getparent(), "w-styleId")
    return None


def _docx_body_blocks(
    body: Any,
    styles: Mapping[str, str],
    outline: Mapping[str, int],
    links: Mapping[str, str],
    caption_style_id: str | None,
    traits: Traits | None = None,
) -> list[Block]:
    """Port of ``.docx_body_blocks()``: the body's blocks, and its figures (a paragraph
    with an image, captioned by the next paragraph in the "Caption" style), at the end."""
    blocks = _word_hand_headings(_word_blocks(body, styles, outline, links, traits))
    ps = _all(body, "./p")
    figs: list[Block] = []
    for i, p in enumerate(ps):
        if not _all(p, ".//*[local-name()='blip' or local-name()='imagedata']"):
            continue
        caption = ""
        if i + 1 < len(ps) and _docx_is_caption(ps[i + 1], caption_style_id):
            caption = _tei_squish(_word_inline(ps[i + 1], links))
        figs.append(_blk_fig(caption))
    return blocks + figs


def _docx_reference_blocks(blocks: Sequence[Block]) -> list[int]:
    """Port of ``.docx_reference_blocks()``: the positions of the entries under the
    references heading (to the next heading of the same or a higher level), ending
    at the last entry that looks like a reference."""
    for i, b in enumerate(blocks):
        if b["type"] != "h" or _blk_heading_kind(b["text"]) != "references":
            continue
        at = []
        for j in range(i + 1, len(blocks)):
            bj = blocks[j]
            if bj["type"] == "h" and bj["level"] <= b["level"]:
                break
            if bj["type"] in ("p", "list"):
                at.append(j)
        # the list ends at its last entry that looks like a reference: figure
        # captions or the authors' statements after it are not references
        # (`_blk_reference_list_end()`); with no such entry, all is kept as before
        end = _blk_reference_list_end(
            [blocks[k]["items"] if blocks[k]["type"] == "list" else blocks[k]["text"] for k in at]
        )
        if end > 0:
            at = at[:end]
        return at
    return []


def _docx_note_blocks(footnotes: Any, endnotes: Any, links: Mapping[str, str]) -> list[Block]:
    """Port of ``.docx_note_blocks()``: footnotes and endnotes (ids below 1 are Word's
    separators)."""
    out: list[Block] = []
    for part, tag in ((footnotes, "footnote"), (endnotes, "endnote")):
        for n in _all(part, f".//{tag}[not(@w-type)]"):
            nid = _as_int(_attr(n, "w-id"))
            if nid is None or nid < 1:
                continue
            txt = _tei_squish(" ".join(_word_inline(p, links) for p in _all(n, ".//p")))
            if _blk_plain(txt):
                out.append(_blk_note(txt, str(nid)))
    return out


# --- references from a citation manager (R/import-docx-refs*.R) -------------------------


def _json_extract_first_object(text: str) -> str | None:
    """Port of ``.json_extract_first_object()``: the first brace-balanced ``{...}``."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _json(text: str | None) -> Any:
    if text is None:
        return None
    try:
        return _json_loads(text)
    except (ValueError, TypeError):
        return None


def _str(x: Any) -> str | None:
    """A JSON value as R's character: None stays missing, a number its digits."""
    if x is None:
        return None
    if isinstance(x, bool):
        return "TRUE" if x else "FALSE"
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    if isinstance(x, list | dict):
        return None
    return str(x)


_DASH = "[–—-]"


def _docx_pages_split(pages: str | None) -> dict[str, str | None]:
    """Port of ``.docx_pages_split()``: a page range as its first and last page."""
    if not pages:
        return {"fpage": None, "lpage": None}
    parts = [str(trimws(p)) for p in strsplit(pages, _DASH)]
    return {"fpage": parts[0] if parts else None, "lpage": parts[1] if len(parts) > 1 else None}


def _docx_regmatches_first(text: str, pattern: str) -> dict[str, str | None] | None:
    """Port of ``.docx_regmatches_first()``: the named groups of a PCRE match (an empty
    or unmatched group is missing)."""
    m = compile_r(pattern, perl=True).search(text)
    if m is None:
        return None
    return {k: (v if v else None) for k, v in m.groupdict().items()}


_PUBLICATION_TYPES = {
    "article-journal": "article-journal", "journal-article": "article-journal",
    "journal article": "article-journal", "journalarticle": "article-journal",
    "article": "article-journal", "journal": "article-journal",
    "book": "book", "book-section": "book", "book section": "book",
    "booksection": "book", "chapter": "book",
    # Citavi's chapter and edited book; BibTeX's names for a chapter
    "contribution": "book", "bookedited": "book", "inbook": "book", "incollection": "book",
    "thesis": "thesis", "report": "report", "webpage": "website",
    "web page": "website", "website": "website",
}  # fmt: skip


def _docx_publication_type(raw: str | None) -> str | None:
    """Port of ``.docx_publication_type()``: a citation manager's type as JATS's."""
    if not raw:
        return None
    return _PUBLICATION_TYPES.get(str(trimws(raw)).lower())


def _docx_ref_to_element_citation(ref: Mapping[str, Any], rid: str) -> str:
    """Port of ``.docx_ref_to_element_citation()``: a reference as a JATS ``<ref>`` with an
    ``<element-citation>`` (the vocabulary :func:`metacheck.io.jats._jats_bibl` reads)."""
    esc = _tei_esc

    def wrap(tag: str, x: Any) -> str:
        x = _str(x)
        return f"<{tag}>{esc(x)}</{tag}>" if x else ""

    authors = []
    for a in ref.get("authors") or []:
        fam, giv, lit = a.get("family"), a.get("given"), a.get("literal")
        if fam:
            authors.append(f"<name>{wrap('surname', fam)}{wrap('given-names', giv or '')}</name>")
        elif lit:
            authors.append(f"<string-name>{esc(lit)}</string-name>")
    ptype = _docx_publication_type(ref.get("publication_type"))
    doi, url = ref.get("doi"), ref.get("url")
    pages = (
        wrap("fpage", ref["fpage"]) + wrap("lpage", ref.get("lpage"))
        if ref.get("fpage") is not None
        else ""
    )
    return (
        f'<ref id="{_tei_attr(rid)}"><element-citation'
        + (f' publication-type="{ptype}"' if ptype is not None else "")
        + ">"
        + (
            '<person-group person-group-type="author">' + "".join(authors) + "</person-group>"
            if authors
            else ""
        )
        + wrap("article-title", ref.get("title"))
        + wrap("source", ref.get("source"))
        + wrap("year", ref.get("year"))
        + wrap("volume", ref.get("volume"))
        + wrap("issue", ref.get("issue"))
        + pages
        + (f'<pub-id pub-id-type="doi">{esc(doi)}</pub-id>' if doi else "")
        + (f'<ext-link href="{_tei_attr(url)}">{esc(url)}</ext-link>' if url else "")
        + "</element-citation></ref>"
    )


def _docx_find_fields(document: Any) -> list[dict[str, Any]]:
    """Port of ``.docx_find_fields()``: the complex fields of a document, each with its
    instruction text (all its instruction runs) and its begin marker."""
    fields: list[dict[str, Any]] = []
    state = "outside"
    instr: list[str] = []
    begin: Any = None
    for run in _all(document, ".//r"):
        fld = _first(run, "./fldChar")
        it = _first(run, "./instrText")
        if fld is not None:
            ftype = _attr(fld, "w-fldCharType")
            if ftype == "begin":
                state, instr, begin = "instr", [], fld
            elif ftype == "separate":
                state = "result"
            elif ftype == "end":
                if state in ("instr", "result") and instr:
                    fields.append({"instr": "".join(instr), "begin_node": begin})
                state, instr, begin = "outside", [], None
            continue
        if state == "instr" and it is not None:
            instr.append(_xtext(it) or "")
    return fields


def _b64(text: str) -> bytes | None:
    try:
        return base64.b64decode("".join(text.split()), validate=False)
    except (binascii.Error, ValueError):
        return None


def _docx_field_data_text(begin: Any) -> str | None:
    """Port of ``.docx_field_data_text()``: the base64 data of a field's begin marker."""
    fd = _first(begin, "./fldData")
    if fd is None:
        return None
    raw = _b64(_xtext(fd) or "")
    return None if raw is None else raw.decode("utf-8", errors="replace")


def _zotero_parse_citation(instr: str) -> Any:
    """Port of ``.zotero_parse_citation()``: a Zotero citation field's CSL-JSON."""
    if not grepl("ADDIN\\s+ZOTERO_ITEM\\s+CSL_CITATION", instr):
        return None
    return _json(
        _json_extract_first_object(str(sub(".*ADDIN\\s+ZOTERO_ITEM\\s+CSL_CITATION", "", instr)))
    )


def _mendeley_parse_legacy_citation(instr: str) -> Any:
    """Port of ``.mendeley_parse_legacy_citation()``: a legacy Mendeley field's CSL-JSON."""
    if not grepl("ADDIN\\s+(Mendeley\\s+Citation\\{[^}]*\\}\\s+)?CSL_CITATION", instr):
        return None
    return _json(_json_extract_first_object(str(sub(".*CSL_CITATION", "", instr))))


def _mendeley_parse_sdt_citation(sdt: Any) -> Any:
    """Port of ``.mendeley_parse_sdt_citation()``: a Mendeley Cite content control's JSON."""
    tag = _attr(_first(sdt, ".//tag"), "w-val")
    if tag is None or not tag.startswith("MENDELEY_CITATION_v3_"):
        return None
    raw = _b64(tag[len("MENDELEY_CITATION_v3_") :])
    if raw is None:
        return None
    return _json(raw.decode("utf-8", errors="replace"))


def _zotero_csl_to_ref(item: Any) -> Ref:
    """Port of ``.zotero_csl_to_ref()``: one CSL-JSON ``itemData`` as a reference."""
    item = item if isinstance(item, dict) else {}
    authors = [
        {
            "family": _str(a.get("family")),
            "given": _str(a.get("given")),
            "literal": _str(a.get("literal")),
        }
        for a in item.get("author") or []
        if isinstance(a, dict)
    ]
    issued = item.get("issued")
    parts = issued.get("date-parts") if isinstance(issued, dict) else None
    year = _str(parts[0][0]) if parts and isinstance(parts[0], list) and parts[0] else None
    pages = _docx_pages_split(_str(item.get("page")))
    source = item.get("container-title")
    if source is None:
        source = item.get("publisher")
    return {
        "authors": authors,
        "title": _str(item.get("title")),
        "source": _str(source),
        "year": year,
        "volume": _str(item.get("volume")),
        "issue": _str(item.get("issue")),
        "fpage": pages["fpage"],
        "lpage": pages["lpage"],
        "doi": _str(item.get("DOI")),
        "publication_type": _str(item.get("type")),
        "url": _str(item.get("URL")),
    }


def _endnote_parse_citation(instr: str, begin: Any = None) -> Any:
    """Port of ``.endnote_parse_citation()``: an EndNote field's ``<EndNote>`` payload."""
    from lxml import etree

    if not grepl("ADDIN\\s+EN\\.(JS\\.)?CITE", instr):
        return None
    xml_text = None
    at = instr.find("<EndNote>")
    if at >= 0:
        xml_text = instr[at:]
        end = xml_text.find("</EndNote>")
        if end >= 0:
            xml_text = xml_text[: end + len("</EndNote>")]
    if xml_text is None and begin is not None:
        decoded = _docx_field_data_text(begin)
        if decoded is not None and "<EndNote>" in decoded:
            xml_text = decoded
    if xml_text is None:
        return None
    try:
        return etree.fromstring(xml_text.encode("utf-8"), etree.XMLParser(resolve_entities=False))
    except etree.XMLSyntaxError:
        return None


def _endnote_record_to_ref(record: Any) -> Ref:
    """Port of ``.endnote_record_to_ref()``: one EndNote ``<record>`` as a reference."""
    authors = []
    for a in _all(record, ".//contributors/authors/author"):
        parts = strsplit(_xtext(a) or "", ",\\s*")
        authors.append(
            {
                "family": parts[0] if parts else None,
                "given": parts[1] if len(parts) > 1 else None,
                "literal": None,
            }
        )

    def text1(xpath: str) -> str | None:
        return _xtext(_first(record, xpath))

    pages = _docx_pages_split(text1(".//pages"))
    return {
        "authors": authors,
        "title": text1(".//titles/title"),
        "source": text1(".//titles/secondary-title"),
        "year": text1(".//dates/year"),
        "volume": text1(".//volume"),
        "issue": text1(".//number"),
        "fpage": pages["fpage"],
        "lpage": pages["lpage"],
        "doi": text1(".//electronic-resource-num"),
        "publication_type": text1(".//ref-type/@name"),
        "url": text1(".//urls/related-urls/url"),
    }


_PAPERPILE_DATA_RE = compile_r("<data>([^<]*)</data>")
_CITAVI_PLACEHOLDER_RE = compile_r("ADDIN\\s+CitaviPlaceholder\\{([^}]*)\\}", perl=True)
_CITAVI_YEAR_RE = compile_r("[12][0-9]{3}")
_CITAVI_OS_RE = compile_r("<os>[^<]*</os>")


def _paperpile_parse_citation(instr: str) -> list[Any] | None:
    """Port of ``R/import-docx-refs-paperpile.R::.paperpile_parse_citation()``.

    Parse a Paperpile Word add-in citation field (zlib/gzip-compressed,
    base64-encoded JSON inside ``<data>...</data>``).
    """
    if not grepl("ADDIN\\s+paperpile_citation", instr):
        return None
    m = _PAPERPILE_DATA_RE.search(instr)
    if m is None:
        return None
    raw = _b64(m.group(1))
    if raw is None:
        return None
    try:
        decompressed = zlib.decompress(raw, zlib.MAX_WBITS | 32)
        text = decompressed.decode("utf-8")
    except (zlib.error, UnicodeDecodeError):
        return None
    items = _json(text)
    if not isinstance(items, list) or not items:
        return None
    return items


def _paperpile_item_to_ref(item: Any) -> Ref:
    """Port of ``R/import-docx-refs-paperpile.R::.paperpile_item_to_ref()``.

    Convert one Paperpile reference item into the reference dict shape used by
    :func:`_zotero_csl_to_ref`.
    """
    item = item if isinstance(item, dict) else {}

    def s(x: Any) -> str | None:
        if isinstance(x, list) and x:
            x = x[0]
        v = _str(x)
        return v if v else None

    authors = [
        {
            "family": s(a.get("last")),
            "given": s(a.get("first")),
            "literal": s(a.get("collective")),
        }
        for a in (item.get("author") or [])
        if isinstance(a, dict)
    ]
    pages = _docx_pages_split(s(item.get("pages")))
    published = item.get("published")
    year = s(published.get("year")) if isinstance(published, dict) else None
    raw_pubtype = s(item.get("pubtype"))
    pubtype = None if raw_pubtype is None else str(sub("^PP_", "", raw_pubtype)).lower()
    return {
        "authors": authors,
        "title": s(item.get("title")),
        "source": (
            s(item.get("journalfull"))
            or s(item.get("journal"))
            or s(item.get("booktitle"))
            or s(item.get("publisher"))
        ),
        "year": year,
        "volume": s(item.get("volume")),
        "issue": s(item.get("issue")) or s(item.get("number")),
        "fpage": pages["fpage"],
        "lpage": pages["lpage"],
        "doi": s(item.get("doi")),
        "publication_type": pubtype,
        "url": s(item.get("url")),
    }


def _citavi_resolve_refs(x: Any) -> Any:
    """Port of ``R/import-docx-refs-citavi.R::.citavi_resolve_refs()``.

    Replace each ``{"$ref": id}`` object in Citavi's JSON with the object
    carrying ``"$id": id``.
    """
    seen: dict[str, Any] = {}

    def collect(o: Any) -> None:
        if isinstance(o, dict):
            oid = o.get("$id")
            if isinstance(oid, str):
                seen[oid] = o
            for ch in o.values():
                collect(ch)
        elif isinstance(o, list):
            for ch in o:
                collect(ch)

    collect(x)

    def resolve(o: Any, depth: int = 0) -> Any:
        if depth > 20:
            return o
        if isinstance(o, dict):
            ref = o.get("$ref")
            if isinstance(ref, str) and ref in seen:
                return resolve(seen[ref], depth + 1)
            return {k: resolve(v, depth + 1) for k, v in o.items()}
        if isinstance(o, list):
            return [resolve(ch, depth + 1) for ch in o]
        return o

    return resolve(x)


def _citavi_parse_citation(instr: str) -> list[Any] | None:
    """Port of ``R/import-docx-refs-citavi.R::.citavi_parse_citation()``.

    Parse a Citavi citation field (base64-encoded JSON inside
    ``ADDIN CitaviPlaceholder{...}``) and return its resolved ``Reference``
    objects.
    """
    m = _CITAVI_PLACEHOLDER_RE.search(instr)
    if m is None:
        return None
    raw = _b64(m.group(1))
    if raw is None:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    x = _json(text)
    if not isinstance(x, dict) or not x.get("Entries"):
        return None
    x = _citavi_resolve_refs(x)
    entries = x.get("Entries") or []
    refs = [e.get("Reference") for e in entries if isinstance(e, dict)]
    refs = [r for r in refs if isinstance(r, dict)]
    return refs if refs else None


def _citavi_reference_to_ref(r: Any) -> Ref:
    """Port of ``R/import-docx-refs-citavi.R::.citavi_reference_to_ref()``.

    Convert one Citavi ``Reference`` object into the reference dict shape used
    by :func:`_zotero_csl_to_ref`.
    """
    r = r if isinstance(r, dict) else {}

    def s(x: Any) -> str | None:
        v = _str(x)
        if v is None:
            return None
        t = str(trimws(v))
        return t if t else None

    parent = r.get("ParentReference")
    if not isinstance(parent, dict):
        parent = {}

    def person(a: Mapping[str, Any]) -> dict[str, str | None]:
        given = str(trimws(f"{s(a.get('FirstName')) or ''} {s(a.get('MiddleName')) or ''}"))
        return {
            "family": s(a.get("LastName")),
            "given": given or None,
            "literal": None,
        }

    authors = [person(a) for a in (r.get("Authors") or []) if isinstance(a, dict)]

    def year_of(x: str | None) -> str | None:
        if not x:
            return None
        ym = _CITAVI_YEAR_RE.search(x)
        return ym.group(0) if ym else None

    year = year_of(s(r.get("YearResolved")) or s(r.get("Year"))) or year_of(
        s(parent.get("YearResolved")) or s(parent.get("Year"))
    )

    pr = s(r.get("PageRange"))
    os_matches = _CITAVI_OS_RE.findall(pr) if pr is not None else []
    page_str = str(gsub("</?os>", "", os_matches[-1])) if os_matches else pr
    pages = _docx_pages_split(page_str)

    periodical = r.get("Periodical")
    per_name = s(periodical.get("Name")) if isinstance(periodical, dict) else None
    raw_pubs = parent.get("Publishers") or r.get("Publishers") or []
    publishers = [p for p in raw_pubs if isinstance(p, dict)]
    pub_name = s(publishers[0].get("Name")) if publishers else None

    return {
        "authors": authors,
        "title": s(r.get("Title")),
        "source": per_name or s(parent.get("Title")) or pub_name,
        "year": year,
        "volume": s(r.get("Volume")),
        "issue": s(r.get("Number")),
        "fpage": pages["fpage"],
        "lpage": pages["lpage"],
        "doi": s(r.get("Doi")) or s(parent.get("Doi")),
        "publication_type": s(r.get("ReferenceType")),
        "url": None,
    }


def _word_native_source_to_ref(source: Any) -> Ref:
    def text1(xpath: str) -> str | None:
        return _xtext(_first(source, xpath))

    authors = [
        {
            "family": _xtext(_first(p, "./*[local-name()='Last']")),
            "given": _xtext(_first(p, "./*[local-name()='First']")),
            "literal": None,
        }
        for p in _all(source, ".//*[local-name()='Author']//*[local-name()='Person']")
    ]
    pages = _docx_pages_split(text1(".//*[local-name()='Pages']"))
    return {
        "authors": authors,
        "title": text1(".//*[local-name()='Title']"),
        "source": text1(".//*[local-name()='JournalName']"),
        "year": text1(".//*[local-name()='Year']"),
        "volume": text1(".//*[local-name()='Volume']"),
        "issue": None,
        "fpage": pages["fpage"],
        "lpage": pages["lpage"],
        "doi": None,
        "url": None,
        "publication_type": text1(".//*[local-name()='SourceType']"),
    }


def _word_native_extract_refs(custom_xml: Mapping[str, Any]) -> list[Ref]:
    """Port of ``.word_native_extract_refs()``: Word's own sources (customXml parts)."""
    return [
        _word_native_source_to_ref(s)
        for doc in custom_xml.values()
        for s in _all(doc, ".//*[local-name()='Source']")
    ]


def _ref_flat(r: Mapping[str, Any]) -> str:
    """R's ``paste(unlist(r), collapse = "|")`` of a reference."""
    vals: list[str] = []
    for k, v in r.items():
        if k == "authors":
            for a in v or []:
                vals.extend(
                    "NA" if a.get(x) is None else str(a.get(x))
                    for x in ("family", "given", "literal")
                )
        elif isinstance(v, bool):
            vals.append("TRUE" if v else "FALSE")
        else:
            vals.append("NA" if v is None else str(v))
    return "|".join(vals)


def _docx_ref_keys(refs: Sequence[Mapping[str, Any]]) -> list[str]:
    """Port of ``.docx_ref_keys()``: the key that tells one work from another (the DOI,
    else the title and year, else everything read of it)."""
    keys = []
    for r in refs:
        doi = r.get("doi") or ""
        title = str(trimws(r.get("title") or "")).lower()
        if doi:
            keys.append("doi:" + doi.lower())
        elif title:
            keys.append(f"ty:{title}|{r.get('year') or ''}")
        else:
            keys.append("all:" + _ref_flat(r))
    return keys


def _docx_refs_deduplicate(refs: Sequence[Ref]) -> list[Ref]:
    """Port of ``.docx_refs_deduplicate()``: each work once (the same work cited more than
    once is extracted once per citation): by DOI, else title and year, else everything
    read of it (two works without a title are one only when all else is the same)."""
    seen: set[str] = set()
    kept: list[Ref] = []
    for r, k in zip(refs, _docx_ref_keys(refs), strict=True):
        if k not in seen:
            seen.add(k)
            kept.append(r)
    return kept


_REF_KNOWN_ALPHA4_RE = compile_r("[[:alpha:]]{4,}")
_REF_KNOWN_NUM_PREFIX_RE = compile_r("^\\s*\\[?[0-9]+[].)]?\\s*")


def _docx_ref_known(typed: Sequence[Ref], known: Sequence[Ref]) -> list[bool]:
    """Port of ``R/import-docx-refs-extract.R::.docx_ref_known()``.

    Which references of a typed reference list (:func:`_fallback_parse_reference_list`)
    a citation manager already has in *known*.
    """
    if not typed:
        return []

    def norm(x: Any) -> str:
        return re.sub(r"[^a-z0-9]", "", ("" if x is None else str(x)).lower())

    def words(x: Any) -> set[str]:
        return set(_REF_KNOWN_ALPHA4_RE.findall(("" if x is None else str(x)).lower()))

    def first_family(r: Mapping[str, Any]) -> str:
        authors = r.get("authors") or []
        if not authors:
            return ""
        a = authors[0]
        return norm(a.get("family") or a.get("literal") or "")

    k_doi = [str(r.get("doi") or "").lower() for r in known]
    k_doi_set = {d for d in k_doi if d}
    k_title = [norm(r.get("title")) for r in known]
    k_words = [words(r.get("title")) for r in known]
    k_family = [first_family(r) for r in known]
    k_year = [str(r.get("year") or "")[:4] for r in known]

    out: list[bool] = []
    for t in typed:
        raw = str(t.get("raw_text") or "").lower()
        doi = str(t.get("doi") or "").lower()
        if doi and doi in k_doi_set:
            out.append(True)
            continue
        if any(d and d in raw for d in k_doi):
            out.append(True)
            continue
        title = norm(t.get("title"))
        if len(title) >= 15 and any(
            len(kt) >= 15 and (kt.startswith(title[:40]) or title.startswith(kt[:40]))
            for kt in k_title
        ):
            out.append(True)
            continue
        raw_norm = norm(raw)
        if not title and any(len(kt) >= 15 and kt[:40] in raw_norm for kt in k_title):
            out.append(True)
            continue
        # a short title ("OSF", "Suicide"), often of a web page the parser
        # could not split: the entry begins with the reference's author or
        # title, holds its title, and its year when it has one
        raw_n = norm(_REF_KNOWN_NUM_PREFIX_RE.sub("", raw, count=1))
        if any(
            len(kt) >= 3
            and (raw_n.startswith(kt) or (len(kf) >= 3 and raw_n.startswith(kf)))
            and (kt in raw_n)
            and (not ky or ky in raw)
            for kt, kf, ky in zip(k_title, k_family, k_year, strict=True)
        ):
            out.append(True)
            continue
        family = first_family(t)
        year = str(t.get("year") or "")[:4]
        if not family or not year:
            out.append(False)
            continue
        tw = words(t.get("title"))
        matched = False
        for i, (kf, ky) in enumerate(zip(k_family, k_year, strict=True)):
            if kf == family and ky == year:
                kw = k_words[i]
                if not kw or not tw or len(kw & tw) / min(len(kw), len(tw)) >= 0.5:
                    matched = True
                    break
        out.append(matched)
    return out


def _docx_refs_extract_all(
    document: Any,
    custom_xml: Mapping[str, Any] | None = None,
    bibliography_lines: Sequence[str] = (),
    notes: Sequence[Any] = (),
) -> list[Ref]:
    """Port of ``.docx_refs_extract_all()``: every reference a document declares.

    Each citation field's begin marker (or Mendeley Cite's content control) is
    given an attribute ``mc-rids`` naming the references it cites (``"r1 r3"``), for
    :func:`_word_inline` to write the cross-reference. Also inspects footnotes and
    endnotes passed via *notes*. Without a citation manager, the rendered
    bibliography's lines are parsed.
    """
    docs = [document, *(n for n in notes if n is not None)]
    fields = [f for d in docs for f in _docx_find_fields(d)]
    cites: list[tuple[Any, list[Ref]]] = []
    native = False

    def csl_refs(csl: Any) -> list[Ref]:
        items = csl.get("citationItems") if isinstance(csl, dict) else None
        if items is None:
            return []
        return [
            _zotero_csl_to_ref(it.get("itemData") if isinstance(it, dict) else None) for it in items
        ]

    for f in fields:
        csl = _zotero_parse_citation(f["instr"])
        if csl is not None:
            cites.append((f["begin_node"], csl_refs(csl)))
            continue
        csl = _mendeley_parse_legacy_citation(f["instr"])
        if csl is not None:
            cites.append((f["begin_node"], csl_refs(csl)))
            continue
        en = _endnote_parse_citation(f["instr"], f["begin_node"])
        if en is not None:
            cites.append(
                (f["begin_node"], [_endnote_record_to_ref(r) for r in _all(en, ".//Cite/record")])
            )
            continue
        items = _paperpile_parse_citation(f["instr"])
        if items is not None:
            cites.append((f["begin_node"], [_paperpile_item_to_ref(it) for it in items]))
            continue
        references = _citavi_parse_citation(f["instr"])
        if references is not None:
            cites.append((f["begin_node"], [_citavi_reference_to_ref(r) for r in references]))
            continue
        if grepl("^\\s*CITATION\\b", f["instr"]):
            native = True
    for d in docs:
        for sdt in _all(d, ".//sdt"):
            csl = _mendeley_parse_sdt_citation(sdt)
            if csl is not None:
                cites.append((sdt, csl_refs(csl)))

    refs = [r for _, rs in cites for r in rs]
    if native:
        refs.extend(_word_native_extract_refs(custom_xml or {}))
    kept = _docx_refs_deduplicate(refs)
    seen = {k: i + 1 for i, k in enumerate(_docx_ref_keys(kept))}
    # which of the kept references each citation cites (#767)
    for node, rs in cites:
        rid = list(dict.fromkeys(seen[k] for k in _docx_ref_keys(rs) if k in seen))
        if rid and node is not None:
            node.set("mc-rids", " ".join(f"r{i}" for i in rid))
    if not kept and bibliography_lines:
        kept = _fallback_parse_reference_list(bibliography_lines)
    return kept


# --- references from the rendered text (R/import-docx-refs-fallback.R) ------------------


def _fallback_parse_reference_list(lines: Sequence[str]) -> list[Ref]:
    return [_fallback_parse_one_reference(x) for x in lines]


_FALLBACK_LINK = "(?:^|\\s)(?<link>(?:https?://|doi:\\s*)\\S+?)[.,;]*\\s*$"
_FALLBACK_REF = (
    "^(?<authors>.+?)\\((?<year>\\d{4}[a-z]?)\\)\\.\\s*"
    "(?<title>.+?)"
    "(?:\\.\\s*(?<source>[^,]+?(?:,(?!\\s*\\d)[^,]+?)*))?"
    "(?:,\\s*(?<volume>\\d+)(?:\\((?<issue>[^)]+)\\))?)?"
    "(?:,\\s*(?<fpage>\\d+)(?:[-‐‑‒–—](?<lpage>\\d+))?)?\\.?\\s*$"
)


def _fallback_parse_one_reference(line: str) -> Ref:
    """Port of ``.fallback_parse_one_reference()``: one rendered reference, as
    ``Family, G. (Year). Title. Source, Volume(Issue), fpage-lpage. link``; only its raw
    text when it has another shape."""
    line = str(trimws(line))
    doi = _fallback_extract_doi(line)
    link = _docx_regmatches_first(line, _FALLBACK_LINK)
    rest = line
    url = None
    if link is not None:
        rest = str(
            trimws(sub("(?:^|\\s)(?:https?://|doi:\\s*)\\S+?[.,;]*\\s*$", "", line, perl=True))
        )
        if doi is None:
            url = link["link"]
    m = _docx_regmatches_first(rest, _FALLBACK_REF)
    if m is None:
        return {
            "authors": [], "title": None, "source": None, "year": None, "volume": None, "issue": None,
            "fpage": None, "lpage": None, "doi": doi, "url": url, "publication_type": None,
            "low_confidence": True, "raw_text": line,
        }  # fmt: skip
    title = None if m["title"] is None else str(trimws(m["title"]))
    source = None if m["source"] is None else str(trimws(m["source"]))
    # A title that ends in a question or exclamation mark has no full stop
    # after it (APA), so the journal follows it directly and the pattern above
    # read both as the title (#858). When no source was found and the reference
    # has a volume or a first page (an article), the title ends at its last "?"
    # or "!" that more text follows.
    if (
        (source is None or source == "")
        and title is not None
        and (m["volume"] is not None or m["fpage"] is not None)
    ):
        q = compile_r(r'[?!]["\'\u201d]?\s+(?=\S)(?!.*[?!]["\'\u201d]?\s+\S)', perl=True).search(
            title
        )
        if q is not None:
            cut = q.end()
            source = str(trimws(title[cut:]))
            title = str(trimws(title[:cut]))
    return {
        "authors": _fallback_split_authors(m["authors"] or ""),
        "title": title,
        "source": source,
        "year": m["year"],
        "volume": m["volume"],
        "issue": m["issue"],
        "fpage": m["fpage"],
        "lpage": m["lpage"],
        "doi": doi,
        "url": url,
        "publication_type": None,
        "low_confidence": True,
        "raw_text": line,
    }


def _fallback_extract_doi(line: str) -> str | None:
    m = _docx_regmatches_first(
        line, "(?:https?://(?:dx\\.)?doi\\.org/|doi:\\s*)(?<doi>10\\.\\S+?)\\.?\\s*$"
    )
    if m is None or m["doi"] is None:
        return None
    return str(sub("[.,;]+$", "", m["doi"]))


def _fallback_split_authors(text: str) -> list[dict[str, str | None]]:
    """Port of ``.fallback_split_authors()``: "Family, G. N., & Family2, A." as names."""
    text = str(trimws(sub("\\s*,?\\s*$", "", text)))

    def one(family: str | None, given: str | None) -> dict[str, str | None]:
        return {"family": family, "given": given, "literal": None}

    out = []
    for p in strsplit(text, ",\\s*&\\s*|\\s*&\\s*|;\\s*"):
        bits = strsplit(str(trimws(p)), ",\\s*")
        if len(bits) < 2:
            out.append(one(bits[0] if bits else None, None))
            continue
        out.extend(one(bits[i], bits[i + 1]) for i in range(0, len(bits) - 1, 2))
        if len(bits) % 2 == 1:
            out.append(one(bits[-1], None))
    return out


# --- citations found by author and year (R/import-docx-xref.R) ---------------------------


def _docx_cite_author_year(blocks: list[Block], refs: Sequence[Ref]) -> list[Block]:
    """Port of ``.docx_cite_author_year()``: author-year citations in paragraphs and list
    items wrapped in cross-references to the references they name."""
    family = [
        ((r.get("authors") or [{}])[0].get("family") if r.get("authors") else None) for r in refs
    ]
    year = [_str(r.get("year")) for r in refs]
    ok = [
        bool(f) and y is not None and bool(grepl("^[0-9]{4}[a-z]?$", y))
        for f, y in zip(family, year, strict=True)
    ]
    if not any(ok):
        return blocks
    rid = [f"r{i}" for i, k in enumerate(ok, 1) if k]
    fam = [_tei_esc(str(f)) for f, k in zip(family, ok, strict=True) if k]
    yr = [str(y) for y, k in zip(year, ok, strict=True) if k]
    name_re = [
        "(?<![[:alpha:]])" + str(gsub("([][{}()+*^$|\\\\?.])", "\\\\\\1", f)) + "(?![[:alpha:]])"
        for f in fam
    ]
    year_re = [f"(?<![0-9]){y}(?![0-9a-z])" for y in yr]
    out = []
    for b in blocks:
        if b["type"] == "p" and isinstance(b.get("text"), str):
            b = {**b, "text": _docx_cite_text(b["text"], rid, name_re, year_re)}
        elif b["type"] == "list":
            b = {**b, "items": [_docx_cite_text(t, rid, name_re, year_re) for t in b["items"]]}
        out.append(b)
    return out


_BRACKET_CITE = "\\(([^()]*?(?<![0-9])[12][0-9]{3}[a-z]?(?![0-9])[^()]*)\\)"


def _docx_cite_text(
    text: str, rid: Sequence[str], name_re: Sequence[str], year_re: Sequence[str]
) -> str:
    """Port of ``.docx_cite_text()``: the author-year citations of one text as
    cross-references (in brackets, with every reference each piece names; in the
    sentence, "Name (2001)"); a citation inside another match is left to it."""
    names = [compile_r(p, perl=True) for p in name_re]
    years = [compile_r(p, perl=True) for p in year_re]
    found: list[tuple[int, int, str]] = []  # 0-based start, end (exclusive), rids
    for m in compile_r(_BRACKET_CITE, perl=True).finditer(text):
        inner = m.group(1)
        pieces = strsplit(str(gsub("&(amp|lt|gt|quot|apos|#[0-9]+);", " ", inner)), ";", fixed=True)
        hits: list[str] = []
        for piece in pieces:
            hits.extend(
                rid[j]
                for j in range(len(rid))
                if names[j].search(piece) is not None and years[j].search(piece) is not None
            )
        if hits:
            found.append((m.start(1), m.end(1), " ".join(dict.fromkeys(hits))))
    for j in range(len(rid)):
        pat = (
            name_re[j]
            + "(?:\\s+et\\s+al\\.?|\\s*,?\\s*(?:&amp;|and)\\s+[^\\s(,;]+)?\\s*\\("
            + year_re[j]
            + "\\)"
        )
        found.extend((m.start(), m.end(), rid[j]) for m in compile_r(pat, perl=True).finditer(text))
    if not found:
        return text
    found.sort(key=lambda f: (f[0], -f[1]))
    # one match inside or across another: the first and longest stays
    kept = []
    last_end = -1
    for f in found:
        if f[0] < last_end:
            continue
        kept.append(f)
        last_end = f[1]
    out = []
    pos = 0
    for s, e, rids in kept:
        wrapped = _docx_xref_wrap(text, s, e, rids)
        if wrapped is None:
            continue
        out.append(text[pos:s])
        out.append(wrapped)
        pos = e
    return "".join(out) + text[pos:]


_XREF_TAG_RE = compile_r("<(/?)([A-Za-z][-A-Za-z0-9:]*)(?:\\s[^>]*)?(/?)>", perl=True)
_XREF_LEAD_CLOSE_RE = compile_r("^</[^>]+>")
_XREF_TRAIL_OPEN_RE = compile_r("<[A-Za-z][^>]*[^/]>$|<[A-Za-z]>$")


def _docx_xref_wrap(text: str, start: int, end: int, rids: str) -> str | None:
    """Port of ``R/import-docx-xref.R::.docx_xref_wrap()``.

    Wrap ``text[start:end]`` (0-based half-open indices) in ``<xref ref-type="bibr">``
    without crossing inline markup tags such as ``<bold>``, ``<italic>``, or
    ``<ext-link>``. Returns ``None`` if *start* or *end* falls inside a tag or the
    inline markup cannot be balanced.
    """

    def inside_tag(upto: int) -> bool:
        s = text[:upto]
        lt = s.rfind("<")
        return lt >= 0 and ">" not in s[lt:]

    if inside_tag(start) or inside_tag(end):
        return None

    def tags_of(s: str) -> list[tuple[str, str, str]]:
        res: list[tuple[str, str, str]] = []
        for m in _XREF_TAG_RE.finditer(s):
            tag = m.group(0)
            name = m.group(2)
            if tag.startswith("</"):
                kind = "close"
            elif tag.endswith("/>"):
                kind = "empty"
            else:
                kind = "open"
            res.append((tag, name, kind))
        return res

    # a closing tag at the start, or an opening tag at the end, is left out
    span = text[start:end]
    lead_out = ""
    trail_out = ""
    while True:
        lm = _XREF_LEAD_CLOSE_RE.search(span)
        tm = _XREF_TRAIL_OPEN_RE.search(span)
        if lm is None and tm is None:
            break
        if lm is not None:
            lead = lm.group(0)
            start += len(lead)
            lead_out += lead
            span = span[len(lead) :]
        if tm is not None:
            trail = tm.group(0)
            if span.endswith(trail):
                end -= len(trail)
                trail_out = trail + trail_out
                span = span[: -len(trail)]

    if not str(trimws(gsub("<[^>]*>", "", span))):
        return None

    # the elements the citation closes (opened before it) and leaves open
    closes: list[str] = []
    stack: list[tuple[str, str]] = []
    for tag, name, kind in tags_of(span):
        if kind == "open":
            stack.append((tag, name))
        elif kind == "close":
            if stack and stack[-1][1] == name:
                stack.pop()
            elif stack:
                return None
            else:
                closes.append(name)

    # the elements open where the citation starts, innermost last
    before: list[tuple[str, str]] = []
    for tag, name, kind in tags_of(text[:start]):
        if kind == "open":
            before.append((tag, name))
        elif kind == "close" and before and before[-1][1] == name:
            before.pop()

    reopen: list[str] = []
    if closes:
        if len(closes) > len(before):
            return None
        outer = list(reversed(before[-len(closes) :]))
        if [name for _, name in outer] != closes:
            return None
        # closed before the cross-reference, opened again inside it
        reopen = [tag for tag, _ in reversed(outer)]

    def close_tags(names: Sequence[str]) -> str:
        return "".join(f"</{nm}>" for nm in names)

    return (
        lead_out
        + close_tags(closes)
        + f'<xref ref-type="bibr" rid="{rids}">'
        + "".join(reopen)
        + span
        + close_tags([nm for _, nm in reversed(stack)])
        + "</xref>"
        + "".join(tag for tag, _ in stack)
        + trail_out
    )


# --- a .docx file (R/import-docx.R) -----------------------------------------------------


def _docx_to_bibr12(xml_path: str | os.PathLike[str]) -> Paper:
    """Port of ``.docx_to_bibr12()``: a real .docx file (a ZIP archive) as a paper.

    Authors come from the document properties (dc:creator, names separated by
    semicolons): nothing in the body names them structurally.
    """
    parts = _docx_read_parts(xml_path)
    if parts["document"] is None:
        raise ValueError("the Word file has no word/document.xml")
    body = _first(parts["document"], ".//body")
    if body is None:
        raise ValueError("the Word file has no body")
    st = _all(parts["styles"], ".//style")
    styles, outline = _word_styles(st)
    links = parts["rels"]
    caption_style_id = _docx_style_id_for_name(parts["styles"], "Caption")

    # the rendered bibliography's lines, for the fallback parser, as plain text
    ps = _all(body, "./p")
    bib_lines = [_tei_squish(_word_inline(ps[i], links)) for i in _docx_bibliography_rows(ps)]
    bib_lines = [_blk_plain(x) for x in bib_lines if x]

    # the references, read before the body is copied: each citation field is marked
    # with the references it cites, and the copy keeps the marks (#767)
    refs = _docx_refs_extract_all(
        parts["document"],
        parts["custom_xml"],
        bib_lines,
        notes=[parts["footnotes"], parts["endnotes"]],
    )

    stripped = _docx_strip_bibliography(body)
    blocks = _docx_body_blocks(
        stripped, styles, outline, links, caption_style_id, _word_style_traits(st)
    )
    blocks += _docx_note_blocks(parts["footnotes"], parts["endnotes"], links)

    # no citation manager: the paragraphs under the "References" heading, parsed
    # (#766), and the citations found in the text by author and year (#767)
    at = _docx_reference_blocks(blocks)
    lines = [
        x
        for i in at
        for x in (blocks[i]["items"] if blocks[i]["type"] == "list" else [blocks[i]["text"]])
    ]
    if not refs:
        if lines:
            refs = _fallback_parse_reference_list([_blk_plain(x) for x in lines])
            at_set = set(at)
            blocks = [b for i, b in enumerate(blocks) if i not in at_set]
    elif lines and not any(r.get("low_confidence") is True for r in refs):
        # a citation manager's references, and a reference list under the
        # "References" heading that no bibliography field marks (Mendeley Cite's
        # and EndNote's content control, or a list typed by hand next to Zotero's
        # citations): add only entries the manager does not already have (#832)
        plain = [_blk_plain(x) for x in lines]
        is_ref = _blk_is_reference_entry(plain)
        if sum(is_ref) / len(is_ref) >= 0.5:
            typed = _fallback_parse_reference_list(
                [p for p, ok in zip(plain, is_ref, strict=True) if ok]
            )
            known_mask = _docx_ref_known(typed, refs)
            refs = [*refs, *(t for t, k in zip(typed, known_mask, strict=True) if not k)]
            at_set = set(at)
            blocks = [b for i, b in enumerate(blocks) if i not in at_set]
    if refs and all(r.get("low_confidence") is True for r in refs):
        blocks = _docx_cite_author_year(blocks, refs)
    extra_refs = [_docx_ref_to_element_citation(r, f"r{i}") for i, r in enumerate(refs, 1)]

    title, blocks = _take_title(blocks, parts["core_props"])

    authors: list[dict[str, str]] = []
    if parts["core_props"] is not None:
        creator = _xtext(_first(parts["core_props"], ".//creator"))
        if creator is not None and str(trimws(creator)):
            names = [str(trimws(n)) for n in creator.split(";")]
            authors = [{"literal": n} for n in names if n]

    meta = {
        "title_markup": title or None,
        "version": "docx",
        "authors": authors,
        "extra_refs": extra_refs,
    }
    # a Word file is not a publisher's XML (open_practices reads badges only from those)
    return _blocks_to_bibr12(xml_path, blocks, meta, "word_docx", input_format="docx")
