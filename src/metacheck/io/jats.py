"""Publisher XML: JATS, translated into the TEI Grobid writes.

Port of ``R/import-jats.R`` (metacheck 0.5.2). JATS (the Journal Article Tag
Suite, in all its versions and the older NLM DTDs; APA's, Taylor & Francis's and
Pensoft's variants; CERMINE's output) is translated into the TEI that Grobid
writes, and that TEI is read by :func:`metacheck.io.grobid_bibr12._grobid_to_bibr12`,
so publisher XML gets the sentence splitting, cross-references, statistics and
text repairs a PDF read by Grobid gets. What TEI has no place for (journal,
volume, pages, licence, statements and the 12.6 tables) is added afterwards
(:mod:`metacheck.io.jats_extras`).
"""

from __future__ import annotations

import copy
import html.entities
import os
import tempfile
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from metacheck._r import grepl, gsub, regextract, sub, trimws

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__: list[str] = []

# ---------------------------------------------------------------------------
# xml2-like access on lxml trees
# ---------------------------------------------------------------------------


def _is_el(x: Any) -> bool:
    """Whether *x* is an element (not a comment, PI, text or ``None``)."""
    return x is not None and hasattr(x, "tag") and isinstance(x.tag, str)


def _name(el: Any) -> str:
    """``xml2::xml_name()``: an element's local name (prefix dropped)."""
    tag: str = el.tag
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag.split(":")[-1]


def _first(node: Any, xpath: str) -> Any:
    """``.xml_first()``: the first node *xpath* finds (``None`` when none, or no node)."""
    if node is None:
        return None
    for hit in node.xpath(xpath):
        return hit
    return None


def _all(node: Any, xpath: str) -> list[Any]:
    """``.xml_all()``: every node *xpath* finds (empty for no node)."""
    if node is None:
        return []
    return list(node.xpath(xpath))


def _text(node: Any) -> str:
    """``xml2::xml_text()``: the text of a node and its descendants (no comments)."""
    if node is None:
        return ""
    if isinstance(node, str):
        return str(node)
    if not _is_el(node):
        return node.text or ""
    return "".join(node.itertext())


def _attr(node: Any, name: str) -> str | None:
    """``xml2::xml_attr()``: an attribute by its local name, in any namespace."""
    if not _is_el(node):
        return None
    v = node.get(name)
    if v is not None:
        return str(v)
    suffix = "}" + name
    for k, val in node.attrib.items():
        if k.endswith(suffix):
            return str(val)
    return None


def _children(node: Any) -> list[Any]:
    """``xml2::xml_children()``: the element children."""
    if node is None:
        return []
    return [c for c in node if _is_el(c)]


def _contents(node: Any) -> Iterator[tuple[str, Any]]:
    """``xml2::xml_contents()``: ``("text", str)`` and ``("element", el)`` in order."""
    if node is None:
        return
    if node.text:
        yield "text", node.text
    for c in node:
        yield ("element" if _is_el(c) else "other"), c
        if c.tail:
            yield "text", c.tail


def _copy(node: Any) -> Any:
    """``.xml_copy()``: a copy of an element, to change without changing the document."""
    from lxml import etree

    c = copy.deepcopy(node)
    c.tail = None
    # a document of its own, so that "//" searches stay inside the copy
    return etree.ElementTree(c).getroot()


def _remove(node: Any) -> None:
    """``xml2::xml_remove()``: unlink *node*, keeping the text that follows it."""
    if not _is_el(node):
        return
    parent = node.getparent()
    if parent is None:
        return
    tail = node.tail
    if tail:
        prev = node.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + tail
        else:
            parent.text = (parent.text or "") + tail
    parent.remove(node)


def _remove_all(nodes: Sequence[Any]) -> None:
    for n in nodes:
        _remove(n)


def _move(node: Any, place: Callable[[Any], Any]) -> None:
    """Take an element out (``xml2::xml_add_sibling()`` and ``xml_remove()``), for *place* to put elsewhere.

    The text after it stays where it is.
    """
    moved = copy.deepcopy(node)
    moved.tail = None
    place(moved)
    _remove(node)


def _unwrap(node: Any) -> None:
    """Replace an element by its child elements."""
    for child in _children(node):
        _move(child, node.addprevious)
    _remove(node)


def _path(node: Any) -> str:
    return str(node.getroottree().getpath(node))


# ---------------------------------------------------------------------------
# TEI markup
# ---------------------------------------------------------------------------


def _tei_esc(x: str) -> str:
    """Port of ``.tei_esc()``."""
    return x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _tei_attr(x: str) -> str:
    """Port of ``.tei_attr()``."""
    return _tei_esc(x).replace('"', "&quot;")


def _tei_squish(x: str | None) -> str:
    """Port of ``.tei_squish()``: runs of white space as one space, the BOM removed."""
    if x is None:
        return ""
    x = x.replace("﻿", "")
    return str(trimws(gsub("[[:space:]]+", " ", x)))


def _tei_markup_text(markup: str | None) -> str:
    """Port of ``.tei_markup_text()``: the text of TEI-style markup, without its tags."""
    from lxml import etree

    if markup is None or markup == "":
        return ""
    try:
        x = etree.fromstring(("<x>" + markup + "</x>").encode("utf-8"))
    except etree.XMLSyntaxError:
        return _tei_squish(gsub("<[^>]+>", "", markup))
    return _tei_squish(_text(x))


# ---------------------------------------------------------------------------
# MathML
# ---------------------------------------------------------------------------

_MINUS = "−"
# = < > and their relatives: le, ge, ne, approx, tilde operator, plus-minus
_MATHML_REL = ("=", "<", ">", "~", "≤", "≥", "≠", "≈", "∼", "±")


def _mathml_text(math: Any) -> str:
    """Port of ``.mathml_text()``: a MathML formula's text, spaced as it is typeset."""
    return _tei_squish(_mathml_walk(math))


def _mathml_walk(node: Any) -> str:
    """Port of ``.mathml_walk()``."""

    def walk(n: Any) -> str:
        if not _is_el(n):
            return _text(n)
        kids = _children(n)

        def k(i: int) -> str:
            return walk(kids[i - 1]) if len(kids) >= i else ""

        nm = _name(n)
        if nm == "mspace":
            return " "
        if nm == "mo":
            t = str(trimws(_text(n)))
            if t in _MATHML_REL:
                return " " + t + " "
            return ", " if t == "," else t
        if nm in ("mi", "mn", "mtext", "ms"):
            return _text(n)
        if nm == "msup":
            b, e = k(1), k(2)
            if grepl("[0-9]$", b) and grepl("^[-+0-9" + _MINUS + "]", e):
                return b + "^" + e
            return b + e
        if nm == "mfrac":
            return k(1) + "/" + k(2)
        if nm == "msqrt":
            return "sqrt(" + "".join(walk(c) for c in kids) + ")"
        if nm == "mfenced":
            op = _attr(n, "open")
            cl = _attr(n, "close")
            sep = _attr(n, "separators")
            op = "(" if op is None else op
            cl = ")" if cl is None else cl
            sep = "," if sep is None else sep
            sep = str(gsub("\\s", "", sep))[:1]
            if sep == ",":
                sep = ", "
            return op + sep.join(walk(c) for c in kids) + cl
        if nm == "semantics":
            return k(1)  # the presentation, not its annotations
        if nm in ("annotation", "annotation-xml"):
            return ""
        return "".join(walk(c) for c in kids)

    return walk(node)


def _mathml_relation(math: Any) -> list[dict[str, str]]:
    """Port of ``.mathml_relation()``: the main comparisons of a MathML formula."""
    top = math
    while True:
        kids = _children(top)
        if (len(kids) == 1 and _name(kids[0]) in ("mrow", "semantics", "mstyle")) or (
            _name(top) == "semantics" and kids
        ):
            top = kids[0]
        else:
            break
    kids = _children(top)
    mo = [str(trimws(_text(c))) if _name(c) == "mo" else "" for c in kids]
    opens = [m in ("(", "[", "{") for m in mo]
    depth = []
    d = 0
    for i, m in enumerate(mo):
        d += opens[i] - (m in (")", "]", "}"))
        depth.append(d)
    depth_before = [depth[i] - opens[i] for i in range(len(mo))]
    is_rel = [mo[i] in _MATHML_REL and depth_before[i] == 0 for i in range(len(mo))]

    def side(idx: list[int]) -> str:
        return _tei_squish("".join(_mathml_walk(kids[i]) for i in idx))

    sep = [mo[i] in (",", ";") and depth_before[i] == 0 for i in range(len(mo))]
    part = []
    c = 0
    for s in sep:
        c += s
        part.append(c)
    out: list[dict[str, str]] = []
    for p in dict.fromkeys(part):
        idx = [i for i in range(len(mo)) if part[i] == p and not sep[i]]
        at = [i for i in idx if is_rel[i]]
        if not at or at[0] == idx[0] or at[0] == idx[-1]:
            continue
        stop_at = at[1] - 1 if len(at) > 1 else idx[-1]
        out.append(
            {
                "text": _mathml_text(math),
                "lhs": side([i for i in idx if i < at[0]]),
                "comp": mo[at[0]],
                "rhs": side(list(range(at[0] + 1, stop_at + 1))),
            }
        )
    return out


_MATHML_PARTS = (
    ".//*[local-name()='mi' or local-name()='mn' or local-name()='mo' or local-name()='mtext']"
)


def _jats_math_text(node: Any) -> str:
    """Port of ``.jats_math_text()``: a formula's MathML text, else its TeX, else its text."""
    math = node if _name(node) == "math" else _first(node, ".//*[local-name()='math']")
    if math is not None:
        # Elsevier's articles of about 2002 to 2004 have a math element of their own that holds
        # running text ("F(2,84)=9.40"), not MathML
        running = any(str(t).strip() for t in _all(math, "./text()"))
        if running or _first(math, _MATHML_PARTS) is None:
            return _tei_markup_text(
                _jats_inline(math, {"bib": {}, "fig": {}, "tab": {}, "foot": {}})
            )
        return _mathml_text(math)
    tex = _first(node, ".//*[local-name()='tex-math']")
    if tex is not None:
        return _tei_squish(_text(tex))
    # a formula printed as an image: its number ("1") is not its text
    if _all(node, "./label"):
        node = _copy(node)
        _remove_all(_all(node, "./label"))
    return _tei_squish(_text(node))


# ---------------------------------------------------------------------------
# JATS inline markup and blocks
# ---------------------------------------------------------------------------

_DASHES = ("-", "‐", "‑", "‒", "–", "—", "−")
_SKIP_INLINE = frozenset(
    [
        "fn", "table-wrap", "table-wrap-group", "fig", "fig-group", "alt-text",
        "long-desc", "inline-graphic", "graphic", "object-id",
    ]
)  # fmt: skip

Ids = dict[str, dict[str, str]]


def _r_int(x: str | None) -> int | None:
    """``as.integer()`` of one string (``None`` for NA)."""
    if x is None:
        return None
    try:
        v = float(x.strip())
    except ValueError:
        return None
    if v != v or abs(v) > 2147483647:
        return None
    return int(v)


def _rids(x: str | None) -> list[str]:
    """The ids of a ``rid`` attribute (``strsplit(x, "\\s+")``; an empty piece finds nothing)."""
    return (x or "").split()


def _ids_get(ids: dict[str, str], keys: Sequence[str]) -> list[str]:
    """``unname(ids[keys])`` without the NAs."""
    return [ids[k] for k in keys if k in ids]


def _jats_inline(node: Any, ids: Ids) -> str:
    """Port of ``.jats_inline()``: a JATS element's content as TEI-style inline markup."""
    out: list[str] = []
    # a citation range ("[12-16]", linked only at 12 and 16) cites the
    # references between its ends too
    last_bib: int | None = None
    since = ""
    for kind, ch in _contents(node):
        if kind == "text":
            out.append(_tei_esc(ch))
            since += ch
            continue
        if kind != "element":
            continue
        name = _name(ch)
        if name != "xref":
            since += "x"
        if name == "xref":
            extra: list[str] = []
            if _attr(ch, "ref-type") == "bibr":
                ks = [
                    _r_int(str(sub("^b", "", t)))
                    for t in _ids_get(ids["bib"], _rids(_attr(ch, "rid")))
                ]
                kk = [k for k in ks if k is not None]
                gap = str(gsub("[][()[:space:]]", "", since))
                if kk and last_bib is not None and gap in _DASHES and min(kk) > last_bib + 1:
                    extra = [f"b{j}" for j in range(last_bib + 1, min(kk))]
                last_bib = max(kk) if kk else None
            else:
                last_bib = None
            since = ""
            piece = _jats_xref(ch, ids, extra)
        elif name in ("ext-link", "uri"):
            piece = _jats_link(ch, ids)
        elif name == "sup":
            s = _jats_inline(ch, ids)
            before = "".join(out)
            # an exponent: 10<sup>-5</sup> is 10^-5, not 10-5
            if (
                grepl("[0-9]$", before)
                and grepl("^[-+0-9" + _MINUS + "]", _tei_markup_text(s))
                and "<ref" not in s
            ):
                piece = "^" + s
            else:
                piece = s
        elif name in ("inline-formula", "disp-formula", "math"):
            # MathML straight in the text, as Elsevier writes it: its parts stand on lines of their
            # own, so its bare text is "p < . 001"
            piece = _tei_esc(_jats_math_text(ch))
        elif name == "break":
            piece = " "
        elif name in ("list-item", "title", "p") or (
            name == "institution-id" and _name(node) == "institution-wrap"
        ):
            # Structured funder names can directly follow a ROR URL or a
            # registry DOI. Neither field is part of the other.
            piece = " " + _jats_inline(ch, ids) + " "
        elif name in _SKIP_INLINE:
            # floats, footnotes and labels inside a paragraph are read on their own
            piece = ""
        else:
            piece = _jats_inline(ch, ids)
        out.append(piece)
    return "".join(out)


_XREF_TYPES = {
    "bibr": "bibr",
    "fig": "figure",
    "table": "table",
    "fn": "foot",
    "disp-formula": "formula",
}
_XREF_KEYS = {"bibr": "bib", "figure": "fig", "table": "tab", "foot": "foot"}


def _jats_xref(node: Any, ids: Ids, extra: Sequence[str] = ()) -> str:
    """Port of ``.jats_xref()``: a JATS cross-reference as Grobid's ``<ref>``."""
    text = _jats_inline(node, ids)
    tei_type = _XREF_TYPES.get(_attr(node, "ref-type") or "")
    if tei_type is None:
        return text  # a reference to an affiliation, a table note
    key = _XREF_KEYS.get(tei_type)
    target = _ids_get(ids[key], _rids(_attr(node, "rid"))) if key is not None else []
    target = [*extra, *target]
    attr = (' target="' + " ".join("#" + t for t in target) + '"') if target else ""
    return f'<ref type="{tei_type}"{attr}>{text}</ref>'


def _jats_link(node: Any, ids: Ids) -> str:
    """Port of ``.jats_link()``: a JATS link as Grobid's ``<ref type="url">``."""
    text = _jats_inline(node, ids)
    href = _jats_href(node)
    if href is None:
        return text
    return f'<ref type="url" target="{_tei_attr(href)}">{text}</ref>'


def _jats_href(node: Any) -> str | None:
    """Port of ``.jats_href()``: the web address of a JATS link, a DOI as its doi.org address."""
    href = _attr(node, "href")
    if href is None or not str(trimws(href)):
        href = _text(node)
    href = str(trimws(href))
    if grepl("^10\\.[0-9]{4,}/", href):
        href = "https://doi.org/" + href
    if not grepl("^(https?|ftp)://|^www\\.", href, ignore_case=True):
        return None
    return href


# JATS elements that hold paragraphs rather than running text
_JATS_BLOCKS = frozenset(
    [
        "p", "list", "list-item", "def-list", "def-item", "def", "disp-quote",
        "boxed-text", "statement", "speech", "verse-group", "sec", "app", "fig",
        "fig-group", "table-wrap", "table-wrap-group", "caption", "title", "label",
        "disp-formula", "disp-formula-group", "preformat", "code",
        "supplementary-material", "fn", "fn-group", "glossary", "ref-list",
        "media", "graphic", "alternatives", "permissions", "sec-meta", "kwd-group",
        "notes", "ack", "array", "chem-struct-wrap",
    ]
)  # fmt: skip
_NOT_PARAGRAPHS = frozenset(
    [
        "title", "label", "sec", "fig", "fig-group", "table-wrap",
        "table-wrap-group", "fn-group", "fn", "ref-list", "graphic",
        "media", "alternatives", "object-id", "permissions",
        "sec-meta", "kwd-group",
    ]
)  # fmt: skip


def _p(m: str) -> list[str]:
    return ["<p>" + m + "</p>"] if m else []


def _jats_paragraphs(node: Any, ids: Ids) -> list[str]:
    """Port of ``.jats_paragraphs()``: the paragraphs of a block element, as TEI ``<p>``."""
    name = _name(node)
    if name == "p":
        return _p(_tei_squish(_jats_inline(node, ids)))
    if name in _NOT_PARAGRAPHS:
        return []
    if name in ("disp-formula", "preformat", "code", "verse-line"):
        return _p(_tei_esc(_jats_math_text(node)))
    # containers: their own paragraphs, in order; an element with running
    # text, or with only inline elements, is one paragraph
    kids = _children(node)
    has_text = any(str(trimws(str(t))) for t in node.xpath("./text()"))
    if not kids or has_text or not any(_name(k) in _JATS_BLOCKS for k in kids):
        return _p(_tei_squish(_jats_inline(node, ids)))
    out: list[str] = []
    for k in kids:
        out.extend(_jats_paragraphs(k, ids))
    return out


def _jats_head(node: Any, ids: Ids) -> dict[str, str]:
    """Port of ``.jats_head()``: a section title as plain text, with its label as ``n``."""
    title = _first(node, "./title | ./caption/title")
    label = _first(node, "./label")
    head = "" if title is None else _tei_markup_text(_jats_inline(title, ids))
    n = "" if label is None else _tei_squish(_text(label))
    # "1." is written n="1", as Grobid writes it
    return {"head": head, "n": str(sub("[.:]+$", "", n))}


def _div(head: str = "", n: str = "", ps: Sequence[str] = ()) -> dict[str, Any]:
    return {"head": head, "n": n, "ps": list(ps)}


def _jats_flatten(node: Any, ids: Ids, head: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Port of ``.jats_flatten()``: nested JATS sections as Grobid's flat divs."""
    divs: list[dict[str, Any]] = []
    cur = _div((head or {}).get("head", ""), (head or {}).get("n", ""))
    pushed = False

    def flush() -> None:
        nonlocal pushed
        if cur["ps"] or (not pushed and cur["head"]):
            divs.append(_div(cur["head"], cur["n"], cur["ps"]))
            pushed = True
        cur["ps"] = []

    for ch in _children(node):
        name = _name(ch)
        if name in ("sec", "app") or (name == "boxed-text" and _all(ch, "./sec")):
            # a box with sections of its own: read as a section under the box's title
            flush()
            divs.extend(_jats_flatten(ch, ids, _jats_head(ch, ids)))
        else:
            cur["ps"].extend(_jats_paragraphs(ch, ids))
    flush()
    return divs


def _tei_divs(divs: Sequence[dict[str, Any]], type_: str | None = None) -> str:
    """Port of ``.tei_divs()``: Grobid TEI for a list of divs."""
    out = []
    t = "" if type_ is None else f' type="{type_}"'
    for d in divs:
        n = f' n="{_tei_attr(d["n"])}"' if d["n"] else ""
        head = f"<head{n}>{_tei_esc(d['head'])}</head>" if d["head"] else ""
        out.append(f"<div{t}>{head}{''.join(d['ps'])}</div>")
    return "\n".join(out)


def _jats_back_type(declared: str | None, title: str | None) -> str:
    """Port of ``.jats_back_type()``: the type of a back-matter statement, as Grobid names it."""
    key = f"{declared or ''} {title or ''}".lower()
    if grepl("conflict|competing|\\bcoi\\b|declaration of interest", key):
        return "conflict"
    if grepl("\\bfund|financ|supported-by|\\bgrant", key):
        return "funding"
    # transparency together with openness, or of the research: "Transparency"
    # alone is Psychological Science's section for the editors and contributions
    if grepl(
        "availab|open practice|open data|data.?sharing|data.?access|"
        "transparency and open|openness and transparen|research transparen",
        key,
    ):
        return "availability"
    if grepl("contribut|^con\\b|credit", key):
        return "contribution"
    if grepl("ethic|consent|institutional review", key):
        return "ethics"
    if grepl("acknowledg", key):
        return "acknowledgement"
    return "annex"


_STATEMENT_HEADINGS = (
    (
        "conflict",
        "^(declarations? of (competing|conflicting) interests?( statement)?|(statement of )?competing interests?( statement)?|conflicts? of interests?( statement)?|disclosure statement|disclosures?)$",
    ),
    (
        "funding",
        "^(funding( sources?| information| statement| details)?|financial (support|disclosure)|sources? of funding|role of the funding source)$",
    ),
    (
        "availability",
        "^((research )?data( and (code|materials?|software))? availability( statement)?|availability of (data|code|materials?)( and (code|materials?|data))?|data (sharing|access)( statement)?|open (practices|data|science)( statement)?|transparency and openness)$",
    ),
    (
        "contribution",
        "^((credit )?author(s'?|ship)? contributions?( statement)?|credit authorship contribution statement|credit author statement|contributions)$",
    ),
    (
        "ethics",
        "^(ethic(s|al)( approval| statement| considerations| declarations?)?|ethics approval and consent to participate|statement of ethics|informed consent)$",
    ),
    ("acknowledgement", "^acknowledge?ments?$"),
)


def _statement_heading(title: str | None) -> str | None:
    """Port of ``.statement_heading()``: the statement a whole heading names, or ``None``."""
    t = _tei_squish(str(gsub("[[:punct:]]+$", "", title or ""))).lower()
    t = t.replace("’", "'")
    for n, pattern in _STATEMENT_HEADINGS:
        if grepl(pattern, t):
            return n
    return None


def _place_spans(pending: dict[int, list[Any]], out: dict[int, str], col: int) -> int:
    """Fill the cells a row span from a row above covers, from column *col* on."""
    while col in pending:
        p = pending[col]
        out[col] = p[0]
        p[1] -= 1
        if p[1] <= 0:
            del pending[col]
        col += 1
    return col


def _jats_cals_tables(xml: Any) -> None:
    """Port of ``.jats_cals_tables()``: make the CALS tables of a JATS file XHTML tables, in place.

    JATS allows two table models: XHTML (``table``/``tr``/``td``), which most publishers use, and
    the OASIS Exchange (CALS) model (``oasis:table``/``oasis:tgroup``/``oasis:row``/
    ``oasis:entry``), which Taylor & Francis uses. The cells are read from ``tr`` and ``td``, so a
    table in the second model was read without any cell. Each ``tgroup`` becomes an XHTML table
    inside its ``oasis:table``, where the reader finds it as the table of its ``table-wrap``.
    """
    from lxml import etree

    from metacheck.io.elsevier import _els_cals_to_xhtml

    for tgroup in _all(xml, "//table-wrap//*[local-name()='tgroup']"):
        for el in tgroup.iter():
            if _is_el(el):
                el.tag = etree.QName(el).localname
        _els_cals_to_xhtml(tgroup)


def _jats_table_grid(table: Any, ids: Ids) -> list[list[str]]:
    """Port of ``.jats_table_grid()``: table cells, with row and column spans filled in."""
    if table is None:
        return []
    grid: list[list[str]] = []
    pending: dict[int, list[Any]] = {}  # column -> [text, rows left], for row spans
    for row in _all(table, ".//tr"):
        out: dict[int, str] = {}
        col = 1
        for cell in _all(row, "./th | ./td"):
            col = _place_spans(pending, out, col)
            # a cell of text alone needs no markup made and read back
            if _children(cell):
                text = _tei_markup_text(_jats_inline(cell, ids))
            else:
                text = _tei_squish(_text(cell))
            cs = _r_int(_attr(cell, "colspan"))
            rs = _r_int(_attr(cell, "rowspan"))
            cs = 1 if cs is None or cs < 1 else cs
            rs = 1 if rs is None or rs < 1 else rs
            for _ in range(cs):
                out[col] = text
                if rs > 1:
                    pending[col] = [text, rs - 1]
                col += 1
        _place_spans(pending, out, col)
        width = max(out) if out else 0
        grid.append([out.get(i, "") for i in range(1, width + 1)])
    return grid


def _jats_table_tei(table: Any, ids: Ids) -> str:
    """Port of ``.jats_table_tei()``: a table as TEI ``<table>`` markup ("" without rows)."""
    grid = _jats_table_grid(table, ids)
    if not grid:
        return ""
    rows = ["<row>" + "".join(f"<cell>{_tei_esc(g)}</cell>" for g in r) + "</row>" for r in grid]
    return "<table>" + "".join(rows) + "</table>"


_RUNNING = frozenset(
    [
        "italic", "bold", "sub", "sup", "sc", "underline", "monospace",
        "roman", "sans-serif", "strike", "overline", "styled-content",
        "x", "i", "b",
    ]
)  # fmt: skip
_FORMULA = frozenset(["inline-formula", "disp-formula", "math", "tex-math"])


def _jats_spaced_text(node: Any) -> str:
    """Port of ``.jats_spaced_text()``: a space between tagged parts that touch (#744)."""
    out: list[str] = []
    prev_part = False
    for kind, ch in _contents(node):
        if kind == "element":
            name = _name(ch)
            formula = name in _FORMULA
            part = not formula and name not in _RUNNING
            if part and prev_part:
                out.append(" ")
            out.append(_text(ch) if formula else _jats_spaced_text(ch))
            prev_part = part
        elif kind == "text":
            out.append(ch)
            prev_part = False
    return "".join(out)


def _jats_fn_titles(art: Any) -> Any:
    """Port of ``.jats_fn_titles()``: the bold first words of a statement footnote as its title.

    PubMed Central writes SAGE's footnote titles as the bold first words of the
    paragraph (#745). Changes the document in place.
    """
    from lxml import etree

    from metacheck.io.jats_extras import _jats_extra_statement

    fns = _all(
        art,
        "//fn[not(ancestor::table-wrap-foot) and not(ancestor::table-wrap)]"
        "[not(./label) and not(./title)]",
    )
    for f in fns:
        b = _first(
            f,
            "./p[1]/*[1][self::bold or self::italic]"
            "[not(preceding-sibling::text()[normalize-space()])]",
        )
        if b is None:
            continue
        lab = _tei_squish(_text(b))
        after = b.tail  # the text node right after the bold words, if any
        colon_after = bool(after) and grepl("^\\s*:", after)
        if not grepl(":$", lab) and not colon_after:
            continue
        lab = _tei_squish(str(sub(":$", "", lab)))
        if not lab:
            continue
        # a footnote of type "other" at the end of the article is kept under its label
        back_other = (_attr(f, "fn-type") or "").lower() == "other" and bool(
            _all(f, "ancestor::fn-group[parent::back]")
        )
        if (
            not back_other
            and _jats_back_type("", lab) == "annex"
            and _jats_extra_statement(lab) is None
        ):
            continue
        if colon_after:
            b.tail = str(sub("^\\s*:", "", after))
        _remove(b)
        t = etree.Element("title")
        t.text = lab
        # xml_add_child(.where = 0): before the footnote's own leading text
        t.tail = f.text
        f.text = None
        f.insert(0, t)
    return art


def _blk_plain(markup: str) -> str:
    """Port of ``.blk_plain()`` (R/import-xml-blocks.R): plain text of JATS inline markup."""
    x = str(gsub("<[^>]+>", "", markup))
    x = x.replace("&gt;", ">").replace("&lt;", "<")
    return _tei_squish(x.replace("&amp;", "&"))


def _jats_bibl(ref: Any, id_: str) -> str:
    """Port of ``.jats_bibl()``: a JATS reference as Grobid's ``<biblStruct>``."""
    cit = _first(ref, ".//element-citation | .//mixed-citation | .//citation | .//nlm-citation")
    if cit is None:
        cit = ref
    # "citation-type" is the attribute's name in the older NLM files
    ptype = _attr(cit, "publication-type")
    if ptype is None:
        ptype = _attr(cit, "citation-type") or ""
    ptype = ptype.lower()

    def one(xpath: str) -> str:
        n = _first(cit, xpath)
        return "" if n is None else _tei_squish(_text(n))

    def persons(xpath: str) -> list[str]:
        out = []
        for p in _all(cit, xpath):
            if _name(p) == "collab":
                out.append(
                    f"<persName><surname>{_tei_esc(_tei_squish(_text(p)))}</surname></persName>"
                )
                continue
            s = _first(p, "./surname")
            g = _first(p, "./given-names")
            sur = "" if s is None else _tei_squish(_text(s))
            giv = "" if g is None else _tei_squish(_text(g))
            if not sur:
                sur = _tei_squish(_text(p))
            out.append(
                f"<persName><forename>{_tei_esc(giv)}</forename>"
                f"<surname>{_tei_esc(sur)}</surname></persName>"
            )
        return out

    authors = persons(
        "./person-group[@person-group-type='author' or not(@person-group-type)]"
        "/*[self::name or self::string-name or self::collab]"
    )
    if not authors:
        authors = persons("./name | ./string-name | ./collab")
    editors = persons(
        "./person-group[@person-group-type='editor']/*[self::name or self::string-name or self::collab]"
    )

    title = one("./article-title")
    chapter = one("./chapter-title")
    if not title:
        title = chapter
    if not title:
        title = one("./data-title")
    source = one("./source")
    year = one("./year")
    if not year:
        year = one("./date/year")
    if not year:
        # a reference printed as plain text: the year in parentheses, else the
        # first year-shaped number
        txt = _tei_squish(_text(cit))
        y = regextract("\\((1[89]|20)[0-9]{2}[a-z]?\\)", txt)
        if y is None:
            y = regextract("\\b(1[89]|20)[0-9]{2}[a-z]?\\b", txt)
        if y is not None:
            year = str(gsub("[()]", "", y))
    volume = one("./volume")
    issue = one("./issue")
    fpage = one("./fpage")
    lpage = one("./lpage")
    if not fpage:
        fpage = one("./elocation-id")
    publisher = one("./publisher-name")
    doi = one(".//pub-id[@pub-id-type='doi'] | .//object-id[@pub-id-type='doi']")
    if not doi:
        links = _all(cit, ".//ext-link | .//uri")
        hrefs = [_attr(x, "href") for x in links] + [_text(x) for x in links]
        for h in hrefs:
            hit = None if h is None else regextract("10\\.[0-9]{4,}/[^[:space:]]+", h)
            if hit is not None:
                doi = str(hit)
                break
    # "article-journal" is the CSL type value (Pandoc/Quarto's JATS writer)
    is_journal = ptype in (
        "journal",
        "article",
        "periodical",
        "article-journal",
        "journal-article",
    ) or (not ptype and bool(volume) and bool(source) and not chapter)
    level = "j" if is_journal else "m"

    # the reference as printed
    raw = _tei_squish(_jats_spaced_text(cit))
    printed = _first(ref, "./mixed-citation[@specific-use='source-text']")
    if printed is not None:
        raw = _tei_squish(_text(printed))
    elif _name(cit) == "element-citation":
        names_txt = [
            _blk_plain(a.replace("</forename><surname>", "</forename> <surname>")) for a in authors
        ]
        pages = "-".join(p for p in (fpage, lpage) if p)
        vol = volume + (f"({issue})" if issue else "")
        parts = [
            ", ".join(names_txt),
            f"({year})" if year else "",
            title,
            ", ".join(p for p in (source, vol, pages) if p),
            publisher,
            f"https://doi.org/{doi}" if doi else "",
        ]
        parts = [p for p in parts if p]
        if parts:
            raw = ". ".join(str(sub("\\.$", "", p)) for p in parts)

    imprint = (
        (f"<publisher>{_tei_esc(publisher)}</publisher>" if publisher else "")
        + (f'<date type="published">{_tei_esc(year)}</date>' if year else "")
        + (f'<biblScope unit="volume">{_tei_esc(volume)}</biblScope>' if volume else "")
        + (f'<biblScope unit="issue">{_tei_esc(issue)}</biblScope>' if issue else "")
    )
    if fpage or lpage:
        imprint += (
            '<biblScope unit="page"'
            + (f' from="{_tei_attr(fpage)}"' if fpage else "")
            + (f' to="{_tei_attr(lpage)}"' if lpage else "")
            + "/>"
        )

    def wrap(tag: str, xs: list[str]) -> str:
        # paste0("<author>", character(0), "</author>", collapse = "") is "<author></author>"
        return "".join(f"<{tag}>{x}</{tag}>" for x in xs) if xs else f"<{tag}></{tag}>"

    analytic = ""
    if chapter or (is_journal and title) or (title and source):
        analytic = f'<analytic><title level="a">{_tei_esc(title)}</title>{wrap("author", authors)}</analytic>'
    monogr_title = source if analytic else (title or source)
    monogr_authors = "" if analytic or not authors else wrap("author", authors)
    monogr = (
        "<monogr>"
        + (f'<title level="{level}">{_tei_esc(monogr_title)}</title>' if monogr_title else "")
        + monogr_authors
        + wrap("editor", editors)
        + f"<imprint>{imprint}</imprint></monogr>"
    )
    if not editors:
        monogr = monogr.replace("<editor></editor>", "", 1)
    idno = f'<idno type="DOI">{_tei_esc(doi)}</idno>' if doi else ""
    return (
        f'<biblStruct xml:id="{id_}">{analytic}{monogr}{idno}'
        f'<note type="raw_reference">{_tei_esc(raw)}</note></biblStruct>'
    )


def _jats_is_author(contribs: Sequence[Any]) -> list[bool]:
    """Port of ``.jats_is_author()``: contributors of their own type "author" or none, outside
    a group of editors or reviewers (Europe PMC types the group, not the person)."""
    out = []
    for cb in contribs:
        own = _attr(cb, "contrib-type")
        g = cb.getparent()
        group = f"{_attr(g, 'content-type') or ''} {_attr(g, 'contrib-type') or ''}".lower()
        out.append(
            (own is None or own.lower() == "author") and not grepl("editor|review|referee", group)
        )
    return out


_AFF_PARTS = frozenset(
    ["institution", "institution-wrap", "addr-line", "city", "state", "country", "postal-code"]
)


def _jats_aff_text(aff: Any) -> str:
    """Port of ``.jats_aff_text()``: the text of an affiliation, without its label."""
    aff = _copy(aff)
    # the institution's identifiers (ROR, Ringgold) are not part of its name
    _remove_all(_all(aff, ".//label | .//sup[not(ancestor::institution)] | .//institution-id"))
    parts = _children(aff)
    named = [p for p in parts if _name(p) in _AFF_PARTS]
    if named and len(named) == len(parts):
        txt = [_tei_squish(_text(n)) for n in named]
        return ", ".join(t for t in txt if t)
    return _tei_squish(_text(aff))


def _xml_text1(node: Any, xpath: str = ".") -> str:
    """Port of ``.xml_text1()``: the squished text of the first node found; "" when absent."""
    if node is None:
        return ""
    n = _first(node, xpath)
    return "" if n is None else _tei_squish(_text(n))


def _article(xml: Any) -> Any:
    """The ``<article>``: at the root, or inside efetch's ``<pmc-articleset>`` (#741)."""
    art = _first(xml, "/article")
    if art is None:
        art = _first(xml, "//article")
    if art is None:
        art = xml.getroot() if hasattr(xml, "getroot") else xml
    return art


_OWN = "[not(ancestor::sub-article) and not(ancestor::response)]"
_IN_SUPP = "[not(ancestor::supplementary-material)]"
#: the types of the notes about the authors and editors
_PERSON_NOTES = (
    *("corresp", "bio", "equal", "present-address", "current-aff", "deceased", "edited-by"),
)
#: the notes of an article, also those about the authors, whatever they say (#972): the
#: correspondence address (not the one inside an affiliation, which is read with it) and the
#: biographies, which stand with the authors in the header or at the end of the article
_NOTES = (
    "//fn[not(ancestor::table-wrap-foot) and not(ancestor::table-wrap)]",
    "//corresp[not(ancestor::fn) and not(ancestor::aff)]",
    "//bio[not(ancestor::fn)]",
    "//author-notes/note",
)
_FLOAT_LABEL = "^(fig(ure)?|tab(le)?|scheme|chart|plate|box)\\.?"


def _jats_to_tei(xml: Any) -> dict[str, Any]:
    """Port of ``.jats_to_tei()``: translate a JATS article into the TEI Grobid writes.

    *xml* is the JATS document (default namespaces stripped); it is changed in
    place (statement sections move out of the body). Returns ``{"tei": str,
    "meta": dict}``: the TEI document and the metadata TEI has no place for.
    """
    art = _article(xml)
    front = _first(art, "./front")
    meta_node = _first(front, "./article-meta")
    journal_node = _first(front, "./journal-meta")
    body = _first(art, "./body")
    back = _first(art, "./back")
    m1 = _xml_text1

    # ids: JATS id -> TEI id, for cross-references (the article itself, not
    # its sub-articles) ----
    figs = _all(art, "//fig" + _IN_SUPP + _OWN)
    tabs = _all(art, "//table-wrap" + _IN_SUPP + _OWN)
    refs = _all(art, "//ref-list//ref" + _OWN)
    fns = _all(art, " | ".join(xpath + _OWN for xpath in _NOTES))
    nf = len(fns)
    is_about = [_name(f) in ("corresp", "bio") for f in fns]
    fn_type = [
        _name(f) if about else None if (t := _attr(f, "fn-type")) is None else t.lower()
        for f, about in zip(fns, is_about, strict=True)
    ]
    fn_label = [m1(f, "./label | ./title") for f in fns]
    in_notes = [
        bool(_all(f, "ancestor::author-notes | ancestor::fn-group[parent::back]")) for f in fns
    ]
    # a statement only by the type the publisher declares or by its label
    fn_stmt_type: list[str | None] = []
    for t, lab in zip(fn_type, fn_label, strict=True):
        b = _jats_back_type(t, lab)
        fn_stmt_type.append(None if b == "annex" else b)
    # a footnote without type or label in a group under a statement's heading
    # is that statement, under that heading (Europe PMC's eLife back matter)
    group_head = [
        m1(f, "ancestor::fn-group[1]/title | ancestor::fn-group[1]/parent::sec/title") for f in fns
    ]
    group_type = [_statement_heading(h) for h in group_head]
    by_group = [
        fn_type[i] is None and not fn_label[i] and not in_notes[i] and group_type[i] is not None
        for i in range(nf)
    ]
    for i in range(nf):
        if by_group[i]:
            fn_stmt_type[i] = group_type[i]
            fn_label[i] = group_head[i]
    # a labelled footnote in a section at the end of the article
    in_back_sec = [bool(_all(f, "ancestor::fn-group[ancestor::back]")) for f in fns]
    is_stmt = [
        fn_stmt_type[i] is not None
        and (in_notes[i] or in_back_sec[i] or fn_type[i] is not None or by_group[i])
        and fn_type[i] not in _PERSON_NOTES
        for i in range(nf)
    ]
    # at the end of the article "other" is any footnote without a type of its own: under a label in
    # words it is a section of the back matter, else a footnote of the text
    in_back = [bool(_all(f, "ancestor::fn-group[parent::back]")) for f in fns]
    is_annex = [
        in_back[i]
        and fn_type[i] == "other"
        and not is_stmt[i]
        and grepl("[[:alpha:]]{3}", fn_label[i])
        for i in range(nf)
    ]
    # Every other note is a footnote of the text, with the publisher's type (`paper.footnote.type`),
    # also a note about an author or editor: the link to the authors' files can stand there. The
    # editors and reviewers they name are contributors too (see _jats_extras()). A correspondence
    # address or biography without words (a photograph) is left out.
    is_note = [
        not is_stmt[i] and not is_annex[i] and not (is_about[i] and not _tei_squish(_text(fns[i])))
        for i in range(nf)
    ]
    # the section that held only such statements is left out where it stands
    seen: set[str] = set()
    for i in range(nf):
        if not (by_group[i] and is_stmt[i]):
            continue
        sec = _first(fns[i], "ancestor::fn-group[1]/parent::sec")
        if sec is None:
            continue
        key = _path(sec)
        if key in seen:
            continue
        seen.add(key)
        other = _all(
            sec,
            "./*[not(self::title or self::label or self::fn-group)] | "
            "./fn-group/*[not(self::title or self::fn)] | "
            "./fn-group/fn[@fn-type or label or title]",
        )
        if not other:
            _remove(sec)

    def id_map(nodes: Sequence[Any], prefix: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for i, n in enumerate(nodes):
            jid = _attr(n, "id")
            if jid is None:
                # APA puts a reference's id on its citation, not on <ref>
                jid = _attr(_first(n, "./*[@id]"), "id")
            if jid is not None and jid not in out:
                out[jid] = f"{prefix}{i}"
        return out

    ids: Ids = {
        "bib": id_map(refs, "b"),
        "fig": id_map(figs, "fig_"),
        "tab": id_map(tabs, "tab_"),
        "foot": id_map([f for f, n in zip(fns, is_note, strict=True) if n], "foot_"),
    }

    # header: title, authors, DOI, keywords, abstract ----
    title = m1(meta_node, "./title-group/article-title")
    subtitle = m1(meta_node, "./title-group/subtitle")
    if subtitle:
        title = str(sub("[:.]$", "", title)) + ": " + subtitle
    doi = m1(meta_node, "./article-id[@pub-id-type='doi']")

    affs = _all(art, "//aff[not(ancestor::ref-list)]" + _OWN)
    aff_text: dict[str, str] = {}
    for a in affs:
        aid = _attr(a, "id")
        if aid is not None and aid not in aff_text:
            aff_text[aid] = _jats_aff_text(a)
    corresp_email = m1(meta_node, ".//author-notes//email | .//corresp//email")
    contribs = _all(meta_node, ".//contrib-group/contrib")
    contribs = [c for c, a in zip(contribs, _jats_is_author(contribs), strict=True) if a]
    authors = []
    for cb in contribs:
        nm = _first(cb, "./name | ./string-name | ./name-alternatives/name")
        if nm is None:
            continue  # a group author
        given = m1(nm, "./given-names")
        family = m1(nm, "./surname")
        if not family:
            family = _tei_squish(_text(nm))
        email = m1(cb, ".//email")
        if not email and _attr(cb, "corresp") == "yes":
            email = corresp_email
        orcid = m1(cb, "./contrib-id[@contrib-id-type='orcid']")
        # a link to the affiliation, or (APA) the author's own rid attribute
        rid = [_attr(x, "rid") for x in _all(cb, "./xref[@ref-type='aff']")] + [_attr(cb, "rid")]
        rids = [r for x in rid if x is not None for r in x.split()]
        aff = [aff_text[r] for r in rids if r in aff_text]
        own_aff = _first(cb, "./aff")
        if not aff and own_aff is not None:
            aff = [_jats_aff_text(own_aff)]
        if not aff and len(affs) == 1:
            aff = [_jats_aff_text(affs[0])]
        affs_tei = "".join(f"<affiliation>{_tei_esc(a)}</affiliation>" for a in aff) or (
            "<affiliation></affiliation>"
        )
        authors.append(
            "<author><persName>"
            f'<forename type="first">{_tei_esc(given)}</forename>'
            f"<surname>{_tei_esc(family)}</surname>"
            "</persName>"
            + (f"<email>{_tei_esc(email)}</email>" if email else "")
            + (f'<idno type="ORCID">{_tei_esc(orcid)}</idno>' if orcid else "")
            + affs_tei
            + "</author>"
        )

    # the authors' keywords: a typed group holds subject terms (see jats_extras)
    kwd = _all(
        meta_node,
        ".//kwd-group[not(@kwd-group-type) or @kwd-group-type='author' or "
        "@kwd-group-type='author-keywords' or @kwd-group-type='author-generated']/kwd",
    )
    keywords = [_tei_squish(_text(k)) for k in kwd]
    abstracts = _all(meta_node, "./abstract")
    if len(abstracts) > 1:
        plain = [a for a in abstracts if _attr(a, "abstract-type") is None]
        abstracts = plain if plain else abstracts[:1]
    abstract_ps: list[str] = []
    for a in abstracts:
        # Quarto writes an abstract of one paragraph as bare text, without <p>
        if _all(a, "./text()[normalize-space()]"):
            tmp = _copy(a)
            _remove_all(_all(tmp, "./title | ./label"))
            abstract_ps.extend(_jats_paragraphs(tmp, ids))
            continue
        for d in _jats_flatten(a, ids):
            abstract_ps.extend(d["ps"])

    # body: top-level sections that are statements by their heading go to the
    # back matter ----
    body_stmts: list[tuple[str, list[dict[str, Any]]]] = []
    if body is not None:
        for s in _all(body, "./sec"):
            st = _statement_heading(_jats_head(s, ids)["head"])
            if st is None:
                continue
            body_stmts.append((st, _jats_flatten(s, ids, _jats_head(s, ids))))
            _remove(s)
    body_divs = [] if body is None else _jats_flatten(body, ids)

    # floats ----
    def caption_markup(node: Any) -> str:
        cap = _first(node, "./caption")
        if cap is None:
            return ""
        parts = [_tei_squish(_jats_inline(k, ids)) for k in _children(cap)]
        return " ".join(p for p in parts if p)

    def foot_text(parent: Any) -> list[str]:
        out: list[str] = []
        for k in _children(parent):
            nm = _name(k)
            ps = _all(k, "./p") if nm == "fn" else []
            if nm == "fn-group":
                out.extend(foot_text(k))
            elif nm == "fn" and ps:
                # each note with its label, the marker of a significance note (#736)
                lab = _tei_squish(_jats_inline(_first(k, "./label"), ids))
                out.append(" ".join([lab, *(_tei_squish(_jats_inline(p, ids)) for p in ps)]))
            else:
                out.append(_tei_squish(_jats_inline(k, ids)))
        return out

    def float_tei(node: Any, i: int, is_table: bool) -> str:
        label = m1(node, "./label")
        number = _tei_squish(str(sub(_FLOAT_LABEL, "", label, ignore_case=True)))
        number = str(sub("[.:]$", "", number))
        desc = caption_markup(node)
        if is_table:
            foot = [str(trimws(x)) for t in _all(node, "./table-wrap-foot") for x in foot_text(t)]
            if foot:
                desc = " ".join([desc, *(x for x in foot if x)])
        head = str(sub("[.:]$", "", label))
        # APA labels a float with its number only ("1")
        if grepl("^[A-Z]?[0-9]", head):
            head = ("Table " if is_table else "Figure ") + head
        # a table with a label and no caption: the label is its line in the text
        if is_table and not desc and head:
            desc = _tei_esc(head)
        table = _jats_table_tei(_first(node, ".//table"), ids) if is_table else ""
        ttype, tid = (' type="table"', "tab_") if is_table else ("", "fig_")
        return (
            f'<figure{ttype} xml:id="{tid}{i}">'
            f"<head>{_tei_esc(head)}</head><label>{_tei_esc(number)}</label>"
            f"<figDesc>{desc}</figDesc>{table}</figure>"
        )

    fig_tei = [float_tei(f, i, False) for i, f in enumerate(figs)]
    tab_tei = [float_tei(t, i, True) for i, t in enumerate(tabs)]

    def without_label(node: Any) -> Any:
        tmp = _copy(node)
        _remove_all(_all(tmp, "./label | ./title"))
        return tmp

    notes = [f for f, n in zip(fns, is_note, strict=True) if n]
    note_types = [t for t, n in zip(fn_type, is_note, strict=True) if n]
    note_tei = []
    for i, nt in enumerate(notes):
        lab = m1(nt, "./label")
        n_attr = f' n="{_tei_attr(lab)}"' if lab else ""
        # the words of its title stand before its text
        head = m1(nt, "./title")
        if head[-1:].isalnum():
            head += ":"
        kind = note_types[i]
        if kind is None and (custom := _attr(nt, "custom-type")) is not None:
            kind = custom.lower()
        type_attr = "" if kind is None else f' type="{_tei_attr(kind)}"'
        words = f"{_tei_esc(head)} {_jats_inline(without_label(nt), ids)}"
        note_tei.append(
            f'<note place="foot"{n_attr}{type_attr} xml:id="foot_{i}">{_tei_squish(words)}</note>'
        )

    # back matter: statements, acknowledgements, appendices ----
    back_divs: dict[str, list[dict[str, Any]]] = {}

    def add_back(type_: str, divs: list[dict[str, Any]]) -> None:
        if divs:
            back_divs.setdefault(type_, []).extend(divs)

    def back_section(node: Any) -> None:
        # a section inside with a type of its own is read under that type (#753)
        h = _jats_head(node, ids)
        declared = _attr(node, "sec-type" if _name(node) == "sec" else "notes-type")
        type_ = _jats_back_type(declared, h["head"])
        kids = _all(node, "./sec")
        kid_type = [_jats_back_type(_attr(k, "sec-type"), _jats_head(k, ids)["head"]) for k in kids]
        own = [t not in ("annex", type_) for t in kid_type]
        if any(own):
            rest = _copy(node)
            rest_kids = _all(rest, "./sec")
            _remove_all([k for k, o in zip(rest_kids, own, strict=True) if o])
            add_back(type_, _jats_flatten(rest, ids, h))
            for k, o in zip(kids, own, strict=True):
                if o:
                    back_section(k)
        else:
            add_back(type_, _jats_flatten(node, ids, h))

    if back is not None:
        for ch in _children(back):
            name = _name(ch)
            if name == "ack":
                h = _jats_head(ch, ids)
                if not h["head"]:
                    h["head"] = "Acknowledgments"
                add_back("acknowledgement", _jats_flatten(ch, ids, h))
            elif name == "app-group":
                add_back("annex", _jats_flatten(ch, ids))
            elif name == "app":
                add_back("annex", _jats_flatten(ch, ids, _jats_head(ch, ids)))
            elif name in ("sec", "notes"):
                back_section(ch)
    for st, divs in body_stmts:
        add_back(st, divs)
    # paragraphs written straight into the author notes: an "Author Note"
    if meta_node is not None:
        ps = [p for an in _all(meta_node, "./author-notes/p") for p in _jats_paragraphs(an, ids)]
        if ps:
            add_back("acknowledgement", [_div("Author Note", "", ps)])
    # statements in the front matter: the funding statement, and named fields
    if meta_node is not None:
        for fs in _all(meta_node, ".//funding-group/funding-statement"):
            ps = _jats_paragraphs(fs, ids)
            if not ps:
                ps = ["<p>" + _tei_squish(_jats_inline(fs, ids)) + "</p>"]
            add_back("funding", [_div("Funding", "", ps)])
        for cm in _all(meta_node, ".//custom-meta"):
            name = m1(cm, "./meta-name")
            type_ = _jats_back_type(_attr(cm, "id"), name)
            value = _first(cm, "./meta-value")
            if type_ == "annex" or value is None:
                continue
            m = _tei_squish(_jats_inline(value, ids))
            # a value of one word is a setting, not a statement (#753)
            if not grepl("[[:space:]]", _tei_squish(_text(value))):
                continue
            if m:
                add_back(type_, [_div(name, "", ["<p>" + m + "</p>"])])
    last_group = ""
    for i in range(nf):
        if not (is_stmt[i] or is_annex[i]):
            continue
        lab = fn_label[i]
        tmp = without_label(fns[i])
        ps = [p for k in _children(tmp) for p in _jats_paragraphs(k, ids)]
        if not ps and _tei_squish(_text(tmp)):
            ps = ["<p>" + _tei_squish(_jats_inline(tmp, ids)) + "</p>"]
        type_ = "annex" if is_annex[i] else str(fn_stmt_type[i])
        # the statements of one group under one heading are one section
        have = back_divs.get(type_, [])
        if by_group[i] and have and last_group == f"{type_} {lab}":
            have[-1]["ps"].extend(ps)
        else:
            add_back(type_, [_div(lab, "", ps)])
        last_group = f"{type_} {lab}" if by_group[i] else ""
    back_tei = [f'<div type="{t}">{_tei_divs(d)}</div>' for t, d in back_divs.items()]

    bibl = [_jats_bibl(r, f"b{i}") for i, r in enumerate(refs)]

    # the metadata TEI has no place for ----
    def pub_date() -> tuple[str | None, str | None]:
        dates = _all(meta_node, "./pub-date")
        if not dates:
            return None, None
        types = [f"{_attr(d, 'pub-type') or 'NA'} {_attr(d, 'date-type') or 'NA'}" for d in dates]
        order = sorted(
            range(len(dates)),
            key=lambda i: (not grepl("epub", types[i]), not grepl("ppub|pub", types[i])),
        )
        d = dates[order[0]]
        y = m1(d, "./year")
        mo = _r_int(m1(d, "./month"))
        da = _r_int(m1(d, "./day"))
        if not y:
            iso = None
        elif mo is None:
            iso = y
        elif da is None:
            iso = f"{y}-{mo:02d}"
        else:
            iso = f"{y}-{mo:02d}-{da:02d}"
        return iso, (y or None)

    pd_iso, pd_year = pub_date()
    license_ = _first(meta_node, ".//permissions/license")
    license_url = _attr(license_, "href") or ""
    # <ali:license_ref> keeps its prefix: found by its local name (#743)
    if not license_url:
        license_url = m1(meta_node, ".//permissions//*[local-name()='license_ref']")
    # Europe PMC gives the licence only as a link in its text
    if not license_url:
        links = [
            _jats_href(x)
            for x in _all(
                meta_node, ".//permissions/license//ext-link | .//permissions/license//uri"
            )
        ]
        cc = [
            x
            for x in links
            if x is not None
            and grepl("creativecommons\\.org/(licenses|publicdomain)/", x, ignore_case=True)
        ]
        if cc:
            license_url = cc[0]

    def stmt_text(type_: str) -> str:
        ps = [p for d in back_divs.get(type_, []) for p in d["ps"]]
        return " ".join(_tei_markup_text(p) for p in ps)

    issn = m1(journal_node, "./issn[@pub-type='epub'] | ./issn[@publication-format='electronic']")
    if not issn:
        issn = m1(journal_node, "./issn")

    def na(x: str | None) -> str | None:
        return x if x else None

    fpage = m1(meta_node, "./fpage")
    meta: dict[str, Any] = {
        "journal": na(m1(journal_node, ".//journal-title")),
        "volume": na(m1(meta_node, "./volume")),
        "issue": na(m1(meta_node, "./issue")),
        "first_page": na(fpage if fpage else m1(meta_node, "./elocation-id")),
        "last_page": na(m1(meta_node, "./lpage")),
        "issn": na(issn),
        "publisher": na(m1(journal_node, ".//publisher-name")),
        "published": na(pd_year),
        "published_date": na(pd_iso),
        "license": na(m1(meta_node, ".//permissions/license")),
        "license_url": na(license_url),
        "pmid": na(m1(meta_node, "./article-id[@pub-id-type='pmid']")),
        "pmcid": na(m1(meta_node, "./article-id[@pub-id-type='pmc' or @pub-id-type='pmcid']")),
        "language": na(_attr(art, "lang")),
        "funding_statement": na(stmt_text("funding")),
        "coi_statement": na(stmt_text("conflict")),
        "ethics_statement": na(stmt_text("ethics")),
        "data_availability": na(stmt_text("availability")),
        "dtd_version": na(_attr(art, "dtd-version")),
    }
    if meta["pmcid"] is not None and not meta["pmcid"].startswith("PMC"):
        meta["pmcid"] = "PMC" + meta["pmcid"]

    # the TEI document ----
    abstract_tei = (
        "<abstract><div>" + "".join(abstract_ps) + "</div></abstract>" if abstract_ps else ""
    )
    keyword_tei = (
        "<textClass><keywords>"
        + "".join(f"<term>{_tei_esc(k)}</term>" for k in keywords)
        + "</keywords></textClass>"
        if keywords
        else ""
    )
    version = meta["dtd_version"] or "unknown"
    tei = (
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc>'
        f'<titleStmt><title level="a" type="main">{_tei_esc(title)}</title></titleStmt>'
        f"<sourceDesc><biblStruct><analytic>{''.join(authors)}</analytic>"
        "<monogr><imprint/></monogr>"
        + (f'<idno type="DOI">{_tei_esc(doi)}</idno>' if doi else "")
        + "</biblStruct></sourceDesc></fileDesc>"
        f'<encodingDesc><appInfo><application ident="jats" version="{_tei_attr(version)}"/>'
        "</appInfo></encodingDesc>"
        f"<profileDesc>{keyword_tei}{abstract_tei}</profileDesc></teiHeader>"
        "<text><body>\n"
        + _tei_divs(body_divs)
        + "\n"
        + "\n".join(fig_tei)
        + "\n"
        + "\n".join(tab_tei)
        + "\n"
        + "\n".join(note_tei)
        + "\n</body><back>\n"
        + "\n".join(back_tei)
        + '<div type="references"><listBibl>'
        + "\n".join(bibl)
        + "</listBibl></div></back></text></TEI>"
    )
    return {"tei": tei, "meta": meta}


# ---------------------------------------------------------------------------
# reading the file
# ---------------------------------------------------------------------------

_BINARY = (
    ("png", "89504e47"),
    ("jpeg", "ffd8ff"),
    ("gif", "47494638"),
    ("zip archive", "504b0304"),
    ("gzip", "1f8b"),
    ("Word 97-2003 or Excel file", "d0cf11e0"),
)
_HTML_ROOTS = frozenset(
    [
        "html", "head", "body", "h1", "h2", "h3", "h4", "h5", "h6", "div",
        "p", "br", "title", "meta", "link", "script", "span", "center", "pre",
    ]
)  # fmt: skip


def _xml_format(path: str | os.PathLike[str]) -> dict[str, str | None]:
    """Port of ``.xml_format()``: recognise the format of an XML full-text file.

    Reads the start of the file: its first element, its namespace and DOCTYPE line,
    and the elements near the start that tell formats with the same first element
    apart. Returns ``{"format", "root", "doctype"}`` (see :func:`read_xml_fulltext`).
    """
    with open(path, "rb") as fh:
        raw = fh.read(50000)
    is_pdf = raw[:5] == b"%PDF-"
    hexs = raw[:4].hex()
    for name, sig in _BINARY:
        if hexs.startswith(sig):
            return {"format": "not_xml", "root": name, "doctype": None}
    raw = raw.replace(b"\x00", b"")  # UTF-16: keep the ASCII characters
    txt = raw.decode("utf-8", "ignore")
    # the byte order mark, and comments, which can hold "<" and ">"
    txt = txt.removeprefix("\ufeff")
    txt = str(gsub("<!--.*?-->", "", txt, perl=True))
    doctype = regextract("<!DOCTYPE[^>]*>", txt)
    tags = [t for t in _tag_rx().findall(txt) if not t.startswith(("<?", "<!"))]
    root = str(sub("^<([^[:space:]>/]+).*$", "\\1", tags[0])) if tags else None
    local = str(sub("^.*:", "", root or ""))
    first = tags[0] if tags else ""
    dt = doctype or ""

    def has(pattern: str) -> bool:
        return bool(grepl(pattern, txt, perl=True))

    # text before the XML declaration (a PHP notice an OJS server printed)
    junk = bool(grepl("\\S", sub("<\\?xml.*$", "", txt))) and has("<\\?xml")
    if is_pdf:
        fmt = "pdf"
    elif junk:
        fmt = "junk_prefix"
    elif root is None:
        fmt = "unknown"
    elif local in ("TEI", "teiCorpus"):
        fmt = "tei"
    elif local == "full-text-retrieval-response":
        fmt = "elsevier"
    elif local == "component" and "http://www.wiley.com/namespaces/wiley" in first:
        fmt = "wiley"
    elif "DocBook" in dt or "docbook.org/ns/docbook" in first:
        fmt = "docbook"
    elif grepl("PKP|OJS", dt) or "pkp.sfu.ca" in first:
        fmt = "ojs"
    elif local in ("book", "book-part-wrapper", "book-part"):
        fmt = "bits"
    elif local in ("article", "pmc-articleset"):
        fmt = "jats"
    elif local == "doc" and grepl("\\ssps=", first):
        fmt = "scielo_sps"
    elif local == "TaggedPDF-doc":
        fmt = "taggedpdf"
    elif local in ("package", "wordDocument") or (local == "document" and root.startswith("w:")):
        fmt = "word"
    elif local in ("document", "document-content") and first.startswith("<office:"):
        fmt = "odf"
    elif local in ("ArticleSet", "PubmedArticleSet"):
        fmt = "pubmed"
    elif local == "doi_batch":
        fmt = "crossref"
    elif local == "records" and has("doaj"):
        fmt = "doaj"
    elif local == "xml" and has("<records>\\s*<record>") and has("<ref-type"):
        fmt = "endnote"
    elif local == "XML" and has("<ISCJOURNAL"):
        fmt = "isc"
    elif local == "pdf2xml":
        fmt = "pdf2xml"
    elif local == "document" and has("<page[\\s>]") and has("<line[\\s>]"):
        fmt = "ocr_lines"
    elif local == "root" and has("<segment[\\s>]"):
        fmt = "segments"
    elif local == "Aps":
        fmt = "aps"
    elif local == "Workbook":
        fmt = "spreadsheet"
    elif local.lower() in ("error", "service-error", "errors", "fault"):
        fmt = "error_response"
    elif local.lower() in _HTML_ROOTS or grepl("<!DOCTYPE html", dt, ignore_case=True):
        fmt = "html"
    else:
        fmt = "unknown"
    return {"format": fmt, "root": root, "doctype": doctype}


def _tag_rx() -> Any:
    import re

    return re.compile(r"<[^>]+>")


def _xml_text_utf8(path: str | os.PathLike[str]) -> str:
    """Port of ``.xml_text_utf8()`` (R/import-xml-blocks.R): a text file as UTF-8."""
    raw = Path(path).read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        enc = "utf-16-le" if raw[:1] == b"\xff" else "utf-16-be"
        return raw[2:].decode(enc, "replace")
    raw = raw.removeprefix(b"\xef\xbb\xbf").replace(b"\x00", b"")
    head = raw[:2000].decode("latin-1")
    decl = regextract("^\\s*<\\?xml[^>]*encoding\\s*=\\s*[\"']([^\"']+)", head)
    enc = str(sub("^.*[\"']", "", decl)).upper() if decl is not None else "UTF-8"
    if enc in ("UTF-8", "UTF8", "US-ASCII", "ASCII"):
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            # a file that says UTF-8 and is not: read it as Windows-1252
            return raw.decode("cp1252", "replace").replace("\ufffd", "?")
    try:
        return raw.decode(enc, "replace").replace("\ufffd", "?")
    except LookupError as e:
        raise ValueError("the file's text could not be read in any encoding") from e


_PROTECTED = (
    "html", "head", "body", "title", "p", "meta", "link", "base", "style", "script",
    "caption", "label", "object", "source", "map", "form", "select", "option",
    "button", "input", "frame", "iframe", "noscript", "template", "col", "colgroup",
    "address", "list", "li", "dd", "dt", "a", "font", "center",
)  # fmt: skip


def _xml_parse_lenient(txt: str) -> Any:
    """Port of ``.xml_parse_lenient()``: parse broken XML with the HTML parser.

    Names the HTML parser treats as a web page's are renamed before parsing and
    back after; element names come out in lower case. Returns an element tree whose
    root is the file's first element (several are put under ``<document>``).
    """
    from lxml import etree

    pat = "<(/?)(" + "|".join(_PROTECTED) + ")(?=[\\s/>])"
    txt = str(gsub(pat, "<\\1xprot-\\2", txt, perl=True, ignore_case=True))
    parser = etree.HTMLParser(recover=True, huge_tree=True, remove_blank_text=True)
    doc = etree.fromstring(txt.encode("utf-8"), parser)
    if doc is None:
        raise ValueError("the file could not be parsed as XML")
    for n in doc.iter():
        if isinstance(n.tag, str) and n.tag.startswith("xprot-"):
            n.tag = n.tag[len("xprot-") :]
    top: list[Any] = list(cast("list[Any]", doc.xpath("/html/body/*")))
    if not top:
        raise ValueError("the file could not be parsed as XML")
    if len(top) == 1:
        el = copy.deepcopy(top[0])
        el.tail = None
        return etree.ElementTree(el)
    root = etree.Element("document")
    for t in top:
        c = copy.deepcopy(t)
        root.append(c)
    return etree.ElementTree(root)


def _xml_read_publisher(path: str | os.PathLike[str]) -> Any:
    """Port of ``.xml_read_publisher()``: read an XML file that may use named entities.

    The DTD is not loaded, so an entity such as ``&mdash;`` that it defines is
    undefined: such a file (or one that does not parse) is read again from its
    text, repaired: in UTF-8, without the control characters XML does not allow,
    a bare "&" written "&amp;", and HTML's named entities as characters. A file
    still broken is read by the lenient HTML parser. Default namespaces are
    stripped.
    """
    from lxml import etree

    from metacheck.io.xml import _strip_default_namespaces

    def quiet_read(src: Any) -> tuple[Any, bool]:
        parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
        if isinstance(src, bytes):
            tree = etree.ElementTree(etree.fromstring(src, parser))
        else:
            tree = etree.parse(os.fspath(src), parser)
        undefined = any(
            grepl("Entity '.*' not defined", e.message) for e in parser.error_log
        ) or any(isinstance(el, etree._Entity) for el in tree.getroot().iter(etree.Entity))
        return tree, undefined

    try:
        tree, undefined = quiet_read(path)
    except (etree.XMLSyntaxError, ValueError):
        tree, undefined = None, True
    if tree is None or undefined:
        txt = _xml_text_utf8(path)
        txt = str(sub("encoding=[\"'][^\"']+[\"']", 'encoding="UTF-8"', txt))
        txt = str(gsub("[\\x01-\\x08\\x0B\\x0C\\x0E-\\x1F]", "", txt, perl=True))
        txt = str(gsub("&(?!#?[A-Za-z0-9]+;)", "&amp;", txt, perl=True))
        ents = dict.fromkeys(_ENTITY_RX().findall(txt))
        for e in ents:
            if e in ("&amp;", "&lt;", "&gt;", "&quot;", "&apos;"):
                continue
            cp = html.entities.name2codepoint.get(e[1:-1])
            # as a character reference, so a "<" or "&" stays text
            txt = txt.replace(e, f"&#{cp};" if cp is not None else "")
        try:
            tree, _ = quiet_read(txt.encode("utf-8"))
        except (etree.XMLSyntaxError, ValueError):
            # without namespaces, as the XML parser reads them
            t = str(sub("^\\s*<\\?xml[^>]*\\?>", "", txt, perl=True))
            t = str(gsub("\\sxlink:", " ", t, perl=True))
            t = str(gsub("<(/?)mml:", "<\\1", t, perl=True))
            tree = _xml_parse_lenient(t)
    _strip_default_namespaces(tree)
    return tree


def _ENTITY_RX() -> Any:
    import re

    return re.compile(r"&[A-Za-z][A-Za-z0-9]*;")


# ---------------------------------------------------------------------------
# the paper
# ---------------------------------------------------------------------------


def _jats_to_bibr12(
    xml_path: str | os.PathLike[str],
    xml: Any = None,
    input_format: str = "jats",
    producer: str = "jats",
) -> Paper:
    """Port of ``.jats_to_bibr12()``: a JATS XML file as a paper (bibr export schema 12.6).

    Translates the file into Grobid's TEI (:func:`_jats_to_tei`), reads that with
    :func:`metacheck.io.grobid_bibr12._grobid_to_bibr12` (without the repairs of numbers
    a PDF needs), and adds what TEI has no place for: the journal, volume, issue,
    pages, ISSN, publisher, publication date, licence, PubMed ids, language and
    statements, and the 12.6 tables (:func:`metacheck.io.jats_extras._jats_apply_extras`).
    *xml* is the JATS document when it is not read from *xml_path* (the Elsevier,
    Wiley and BITS readers and the readers of blocks pass their translation).
    """
    import pandas as pd

    from metacheck.io.bibr12 import _bibr12_sha256
    from metacheck.io.grobid_bibr12 import _grobid_to_bibr12
    from metacheck.io.jats_extras import _jats_apply_extras, _jats_extras
    from metacheck.io.xml import _plain_signs_all

    xml_path = os.fspath(xml_path)
    if xml is None:
        xml = _xml_read_publisher(xml_path)
    _jats_cals_tables(xml)
    art = _article(xml)
    no_ids: Ids = {"bib": {}, "fig": {}, "tab": {}, "foot": {}}
    # PubMed Central's statement footnotes get their title back (#745)
    _jats_fn_titles(art)
    # what does not pass _xml_read_grobid() gets ordinary spaces and signs here
    extras = _plain_signs_all(_jats_extras(art, no_ids))
    conv = _jats_to_tei(xml)
    conv["meta"] = _plain_signs_all(conv["meta"])

    # the TEI under the same file name, so the paper keeps its id
    with tempfile.TemporaryDirectory(prefix="jats") as d:
        tei_path = os.path.join(d, os.path.basename(xml_path))
        Path(tei_path).write_text(conv["tei"] + "\n", encoding="utf-8")
        paper = _grobid_to_bibr12(tei_path, pdf_repairs=False)

    # the source is the JATS file, not the temporary TEI
    info = paper.info.copy()
    sha = _bibr12_sha256(xml_path)
    info["file_name"] = pd.Series([os.path.basename(xml_path)], dtype="string", index=info.index)
    info["sha256"] = pd.Series([sha], dtype="string", index=info.index)
    info["file_hash"] = pd.Series(
        [None if sha is None else sha[:16]], dtype="string", index=info.index
    )
    info["input_format"] = pd.Series([input_format], dtype="string", index=info.index)
    for col, v in conv["meta"].items():
        if col in info.columns and v is not None:
            info[col] = pd.Series([v], dtype=info[col].dtype, index=info.index)
    paper.info = info
    ex = dict(paper["extraction"] or {})
    ex["warnings"] = [
        w for w in (ex.get("warnings") or []) if w.get("code") != "METACHECK_SOURCE_IS_TEI"
    ]
    ex["producer"] = {
        "name": producer,
        "version": conv["meta"]["dtd_version"] or "unknown",
        "build_sha": None,
    }
    paper["extraction"] = ex
    return _jats_apply_extras(paper, extras)
