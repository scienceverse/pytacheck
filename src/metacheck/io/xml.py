"""XML utilities (port of ``R/svutils-xml.R``) and the xml2 idioms metacheck uses.

metacheck parses Grobid TEI with the R package xml2, which wraps libxml2;
pytacheck uses lxml, which wraps the same library, so parsing, XPath and
serialisation agree byte for byte when the same libxml2 calls are made.
This module holds the thin layer that makes the lxml calls match xml2's:

* ``xml_find_all()`` / ``xml_find_first()`` accept an element, a document,
  a node set (list) or a missing node (``None``, xml2's ``xml_missing``);
* ``xml_text()`` is ``xmlNodeGetContent`` with xml2's optional trimming;
* ``xml_attr()`` matches an attribute by *local* name (xml2 uses
  ``xmlHasProp``, so ``"id"`` finds ``xml:id``);
* ``as_character()`` is ``as.character(<xml_node>)``: ``xmlSaveTree`` with
  ``XML_SAVE_FORMAT``, without the ancestor namespace declarations lxml
  would otherwise copy onto a serialised sub-element;
* ``html_text()`` is ``xml_text(read_html(x))`` (libxml2's HTML parser).

lxml is imported lazily: ``import metacheck`` must stay fast.
"""

from __future__ import annotations

import copy
import functools
import re
import unicodedata
import warnings
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Any

import regex

from metacheck._r.regex import compile_r, gsub

if TYPE_CHECKING:
    from collections.abc import Callable

    from lxml import etree

__all__ = [
    "XmlParseError",
    "as_character",
    "html_text",
    "read_xml",
    "xml_attr",
    "xml_find_all",
    "xml_find_first",
    "xml_ns",
    "xml_text",
]

XmlLike = Any  # lxml element / element tree / list of elements / None (xml_missing)

_XML_NS = "{http://www.w3.org/XML/1998/namespace}"


# ---------------------------------------------------------------------------
# parsers (one per option set, created on first use)
# ---------------------------------------------------------------------------


@functools.cache
def _xml_parser(recover: bool = False) -> etree.XMLParser:
    """``read_xml(options = "NOBLANKS")`` with an explicit UTF-8 encoding."""
    from lxml import etree

    return etree.XMLParser(
        encoding="utf-8",
        remove_blank_text=True,
        resolve_entities=False,
        strip_cdata=False,
        no_network=True,
        recover=recover,
    )


@functools.cache
def _html_parser(noblanks: bool) -> etree.HTMLParser:
    """``read_html()``: RECOVER, NOERROR, HUGE (and NOBLANKS by default)."""
    from lxml import etree

    return etree.HTMLParser(
        encoding="utf-8",
        recover=True,
        remove_blank_text=noblanks,
        huge_tree=True,
        no_network=True,
    )


class XmlParseError(ValueError):
    """An XML document libxml2 cannot parse (message as xml2 reports it)."""


def read_xml(text: str) -> etree._ElementTree:
    """``xml2::read_xml()`` of a string (parsed as UTF-8, blank nodes dropped).

    As in xml2, only a fatal libxml2 error fails: it raises
    :class:`XmlParseError` with xml2's message for the first fatal error,
    e.g. ``"Extra content at the end of the document [5]"``. Non-fatal
    errors (a duplicated ``xml:id``, an undeclared namespace prefix, ...)
    are warnings, and the document is kept.
    """
    from lxml import etree

    data = text.encode("utf-8", "surrogateescape")
    parser = _xml_parser()
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        entries = list(parser.error_log)
        fatal = [e for e in entries if e.level >= 3]
        if fatal or not entries:
            msg = f"{fatal[0].message} [{fatal[0].type}]" if fatal else str(exc)
            raise XmlParseError(msg) from exc
        # lxml rejects any ERROR-level message; libxml2 (and xml2) keep the
        # document, which a recovering parse rebuilds unchanged
        _warn_parse_errors(entries)
        root = etree.fromstring(data, _xml_parser(recover=True))
    else:
        _warn_parse_errors(list(parser.error_log))
    if root is None:
        raise XmlParseError("Document is empty [4]")
    return root.getroottree()


def _warn_parse_errors(entries: list[Any]) -> None:
    for e in entries:
        warnings.warn(f"{e.message} [{e.type}]", stacklevel=4)


def read_html(text: str, noblanks: bool = True) -> etree._Element:
    """``xml2::read_html()`` of a string; returns the ``<html>`` root element."""
    from lxml import etree

    root = etree.fromstring(text.encode("utf-8", "surrogateescape"), _html_parser(noblanks))
    if root is None:  # an empty document
        raise ValueError("Document is empty")
    return root


# ---------------------------------------------------------------------------
# xml2 idioms
# ---------------------------------------------------------------------------


# a QName prefix in an XPath (``ns:name``, ``ns:*``); axes (``::``) excluded
_PREFIX_RX = re.compile(r"(?<![\w.:-])[A-Za-z_][\w.-]*:(?=[A-Za-z_*])")
_STRING_LITERAL_RX = re.compile(r"'[^']*'|\"[^\"]*\"")


def _make_unique(names: list[str], sep: str = "") -> list[str]:
    """R's ``make.unique(names, sep)``."""
    taken = set(names)
    firsts: set[str] = set()
    counts: dict[str, int] = {}
    out: list[str] = []
    for name in names:
        if name not in firsts:
            firsts.add(name)
            out.append(name)
            continue
        cnt = counts.get(name, 1)
        while f"{name}{sep}{cnt}" in taken:
            cnt += 1
        new = f"{name}{sep}{cnt}"
        taken.add(new)
        counts[name] = cnt + 1
        out.append(new)
    return out


def xml_ns(x: XmlLike) -> dict[str, str]:
    """``xml2::xml_ns()``: every namespace declared in the document of *x*.

    Declarations are listed stably sorted by prefix; default namespaces are
    named ``d1``, ``d2``, ... and repeated prefixes made unique as R's
    ``make.unique(sep = "")`` does (``a``, ``a1``, ...).
    """
    from lxml import etree

    if isinstance(x, list | tuple):
        return xml_ns(x[0]) if x else {}
    if x is None:
        return {}
    import io

    root = x.getroot() if isinstance(x, etree._ElementTree) else x.getroottree().getroot()
    # every element's own declarations, in document order: the root's
    # serialisation writes each element's declarations as they are
    entries: list[tuple[str, str]] = [
        (prefix or "", uri)
        for _, (prefix, uri) in etree.iterparse(
            io.BytesIO(etree.tostring(root)), events=("start-ns",), huge_tree=True
        )
    ]
    entries.sort(key=lambda e: e[0].encode("utf-8"))
    names = [p for p, _ in entries]
    k = 0
    for i, p in enumerate(names):
        if p == "":
            k += 1
            names[i] = f"d{k}"
    return dict(zip(_make_unique(names), (u for _, u in entries), strict=True))


_AUTO_NS: Any = object()


def _xpath(node: Any, xpath: str, namespaces: Any = _AUTO_NS) -> list[Any]:
    """Evaluate *xpath* as xml2's ``xpath_search()`` does.

    The document's namespaces are registered (``ns = xml_ns(x)``) unless *namespaces*
    gives them (``{}``: none, so a path with a prefix finds nothing), and an invalid
    expression gives a warning and no nodes instead of an error.
    """
    from lxml import etree

    ns = None
    if namespaces is not _AUTO_NS:
        ns = {k: v for k, v in (namespaces or {}).items() if k != "xml"} or None
    elif _PREFIX_RX.search(_STRING_LITERAL_RX.sub("''", xpath)):
        ns = {k: v for k, v in xml_ns(node).items() if k != "xml"} or None
    try:
        res = node.xpath(xpath, namespaces=ns)
    except etree.XPathError as exc:
        entries = list(getattr(exc, "error_log", []) or [])
        msg = entries[-1].message if entries else str(exc)
        code = entries[-1].type if entries else 0
        warnings.warn(f"{msg} [{code}]", stacklevel=3)
        return []
    return res if isinstance(res, list) else [res]


def xml_find_all(x: XmlLike, xpath: str, ns: Any = _AUTO_NS) -> list[Any]:
    """``xml2::xml_find_all()``: matching nodes, in document order, without duplicates.

    *ns* are the namespaces the xpath's prefixes refer to (xml2's ``ns``); by default those
    of the document (``xml_ns(x)``).
    """
    if x is None:
        return []
    if isinstance(x, list | tuple):
        if len(x) == 1:
            return xml_find_all(x[0], xpath, ns)
        out: list[Any] = []
        seen: set[int] = set()
        for node in x:
            for hit in xml_find_all(node, xpath, ns):
                if id(hit) not in seen:
                    seen.add(id(hit))
                    out.append(hit)
        return out
    return _xpath(x, xpath, ns)


def xml_find_first(x: XmlLike, xpath: str) -> Any:
    """``xml2::xml_find_first()``: the first match or ``None`` (missing).

    For a node set (list), a list of the first match of every node.
    """
    if x is None:
        return None
    if isinstance(x, list | tuple):
        return [xml_find_first(n, xpath) for n in x]
    hits = _xpath(x, xpath)
    return hits[0] if hits else None


def _node_text(node: Any) -> str:
    from lxml import etree

    if isinstance(node, str):  # an XPath string result
        return str(node)
    if isinstance(node, etree._ElementTree):
        node = node.getroot()
    return etree.tostring(node, method="text", encoding="unicode", with_tail=False)


@functools.cache
def _rx(pattern: str) -> regex.Pattern[str]:
    """A compiled TRE pattern (greedy matching equals leftmost-longest for these)."""
    return compile_r(pattern, posix=False)


def _trim_text(s: str) -> str:
    """xml2's ``trim_text()``: strip ``[[:space:]\\u00a0]`` from both ends."""
    s = _rx("^[[:space:]\u00a0]+").sub("", s, count=1)
    return _rx("[[:space:]\u00a0]+$").sub("", s, count=1)


def xml_text(x: XmlLike, trim: bool = False) -> Any:
    """``xml2::xml_text()``: ``None`` for a missing node, a list for a node set."""
    if isinstance(x, list | tuple):
        return [xml_text(n, trim) for n in x]
    if x is None:
        return None
    text = _node_text(x)
    return _trim_text(text) if trim else text


def xml_attr(x: XmlLike, attr: str) -> Any:
    """``xml2::xml_attr()``: the first attribute with this local name (``None`` if absent)."""
    if isinstance(x, list | tuple):
        return [xml_attr(n, attr) for n in x]
    if x is None or not hasattr(x, "attrib"):
        return None
    for key, value in x.attrib.items():
        local = key.rsplit("}", 1)[-1] if key.startswith("{") else key
        if local == attr:
            return value
    return None


def as_character(x: XmlLike) -> Any:
    """``as.character()`` of an xml2 node: the node serialised with formatting.

    A missing node gives ``None`` (``NA``); a list gives a list. A document
    gives the XML declaration plus the formatted tree, as ``xmlSaveDoc``.
    """
    from lxml import etree

    if isinstance(x, list | tuple):
        return [as_character(n) for n in x]
    if x is None:
        return None
    if isinstance(x, str):
        return x
    if isinstance(x, etree._ElementTree):
        body = etree.tostring(x, encoding="unicode", pretty_print=True)
        return '<?xml version="1.0" encoding="UTF-8"?>\n' + body
    parent = x.getparent()
    if parent is None:
        out = etree.tostring(x, encoding="unicode", pretty_print=True, with_tail=False)
        return out[:-1] if out.endswith("\n") else out
    # lxml copies every ancestor namespace declaration onto a serialised
    # sub-element; libxml2's xmlNodeDump (xml2) writes only the node's own
    # declarations. A copy carries the node's own declarations plus the
    # ancestor ones its subtree uses (appended after them); the latter are
    # removed from the start tag again.
    node = copy.deepcopy(x)
    out = etree.tostring(node, encoding="unicode", pretty_print=True, with_tail=False)
    if out.endswith("\n"):
        out = out[:-1]
    parent_ns = parent.nsmap
    added = [
        (prefix, uri)
        for prefix, uri in node.nsmap.items()
        if parent_ns.get(prefix) == uri and x.nsmap.get(prefix) == uri
    ]
    if added:
        out = _drop_ns_decls(out, added)
    return out


def _drop_ns_decls(out: str, decls: list[tuple[str | None, str]]) -> str:
    """Remove namespace declarations from the first start tag of serialised XML."""
    end = out.find(">")
    if end < 0:
        return out
    tag = out[:end]
    for prefix, uri in decls:
        name = "xmlns" if prefix is None else f"xmlns:{prefix}"
        esc = uri.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        for quoted in (f'"{esc}"', f"'{esc}'"):
            decl = f" {name}={quoted}"
            if decl in tag:
                tag = tag.replace(decl, "", 1)
                break
    return tag + out[end:]


def html_text(text: str, noblanks: bool = False) -> str:
    """``xml2::xml_text(xml2::read_html(text))`` (the text of the ``<html>`` root)."""
    return _node_text(read_html(text, noblanks))


# ---------------------------------------------------------------------------
# R/svutils-xml.R
# ---------------------------------------------------------------------------


def _xml_find_text(
    xml: XmlLike, xpath: str, join: str | None = None, ns: dict[str, str] | None = None
) -> Any:
    """Port of ``R/svutils-xml.R::.xml_find_text()``.

    The trimmed text of every node matching *xpath*, with runs of spaces
    collapsed; joined with *join* when given (a string), otherwise a list
    (``[""]`` when nothing matches). *ns* are the namespaces the xpath's prefixes refer
    to; by default none, which is right for paths without a prefix: a path with a prefix
    (``//common:path``) needs ``ns=xml_ns(xml)``.
    """
    nodes = xml_find_all(xml, xpath, {} if ns is None else ns)
    spaces = _rx(" +")
    text: list[str] = [spaces.sub(" ", xml_text(n, trim=True)) for n in nodes]
    if join is not None:
        return join.join(text)
    if not text:
        text = [""]
    return text


def _xml_find1_text(xml: XmlLike, xpath: str) -> str:
    """Port of ``R/svutils-xml.R::.xml_find1_text()``: the first match's text (or ``""``)."""
    return str(_xml_find_text(xml, xpath)[0])


# Operators a number is glued to ("XX  2 = ?" -> "XX2 = ?", as in extract_eq()).
# The clean-up runs on the raw XML text, where a literal "<" is always markup (a
# "<" in the text is written "&lt;"), so "<" is left out: metacheck's class
# includes it, which glued every number printed before a tag to the word before
# it ("Smith et al., 2015</ref>" -> "Smith et al.,2015", "Study 2</head>" ->
# "Study2", "p = .27.</p>" -> "p =.27."; U16).
_OPERATORS = "=>~\u2248\u2260\u2264\u2265\u226a\u226b"

# The TEI clean-up replacements of .xml_read_grobid(), in order: (TRE pattern,
# replacement). Patterns are the R regexes after string-literal unescaping.
_GROBID_FIXES: tuple[tuple[str, str], ...] = (
    ("\\s+([\u00b20-9.]+\\s*[" + _OPERATORS + "])", "\\1"),
    # a stray space before a full stop preceding a tag ("Fig. 1 . </p>",
    # "... Ni 2+ . <ref>"), matching R's .xml_read_grobid()
    ("\\s+\\.(\\s*<)", ".\\1"),
    ("r\\s*p\\s*2", "rp\u00b2"),
    # omega (metacheck writes "\u03C" for U+03C9, which R reads as "<" and so
    # never fixes omega; U16)
    ("\u03c9\\s*p\\s*[2\u00b2]", "\u03c9p\u00b2"),
    ("\u03b7\\s*p\\s*[2\u00b2]", "\u03b7p\u00b2"),
    ("\u03b7\\s*G\\s*[2\u00b2]", "\u03b7G\u00b2"),
    ("\u03b7\\s*[2\u00b2]", "\u03b7\u00b2"),
    ("\u03c4\\s*[2\u00b2]", "\u03c4\u00b2"),
    ("\\br\\s*[2\u00b2](\\s*[=><])", "r\u00b2\\1"),
    ("\\bR\\s*[2\u00b2]\\s+M\\b", "R\u00b2M"),
    ("\\bR\\s*[2\u00b2]\\b", "R\u00b2"),
    ("\\bI\\s*[2\u00b2]\\b", "I\u00b2"),
    ("\u03a7\\s*[2\u00b2]", "\u03a7\u00b2"),
    ("\\bf\\s*[2\u00b2](\\s*[=><])", "f\u00b2\\1"),
    ("\u03a7[2\u00b2]\\s*\\((\\s*\\d+)\\s*\\)", "\u03a7\u00b2(\\1)"),
    ("\\br\\s*\\((\\s*\\d+)\\s*\\)", "r(\\1)"),
    ("\\bd\\s+z\\b", "dz"),
    # Hedges' g_z (metacheck writes "\\bd\\g+z\\b", which matches "dgz"; U16)
    ("\\bg\\s+z\\b", "gz"),
    ("\\bBF\\s+([10]{2})\\b", "BF\\1"),
    ("(\\d\\.)\\s+(\\d)", "\\1\\2"),
    ("\\b[Ff]ig\\. (\\D?\\d)", "Fig \\1"),
    ("\\b[Ff]igure\\. (\\d)", "Figure \\1"),
    ("\\b[Tt]ab\\. (\\d)", "Tab \\1"),
    ("\\b[Tt]able\\. (\\d)", "Table \\1"),
)


# Until March 2021 APA's journals, and some others, print operators, stars and Greek letters in the
# font "Mathematical Pi", which names its glyphs by number: "H11021" is "<". Grobid takes the last
# four digits of the name for the code of a character, so "p < .001" is read as "p \u03fd .001"
# (U+03FD is 1021) and no check sees the p-value (U281). The numbers below give the printed sign
# back. Each was looked up on printed pages. Of the capital Greek letters eight were; the others
# follow from their order, which is the alphabet's. Alpha and Beta are left out, as their numbers
# are those of angle brackets. "<" and ">" are written as in raw XML.
_PI_GLYPHS = {
    **{9000 + n: letter for n, letter in enumerate("ΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ", 3)},
    **dict(zip((9251, 9252, 9253, 9254, 9280), "αβγδϵ", strict=True)),
    **dict(
        zip((11001, 11002, 11003, 11004, 11005, 11006), "+\u2212\u00d7\u00f7=\u00b1", strict=True)
    ),
    **dict(zip((11009, 11011, 11015, 11032, 11033), "\u221e~\u2248\u2032\u2033", strict=True)),
    **{11021: "&lt;", 11022: "&gt;", 11341: "|", 11349: "\u2264", 11350: "\u2265"},
    **{11545: "+", 11546: "\u2212", 11549: "=", 11569: "*", 18546: "\u25a0", 20678: "\u2208"},
    **dict(zip((20844, 20848, 20857, 20858), "\u221a\u222b\u221a\u2211", strict=True)),
    **dict(zip((20849, 20850, 20851, 20852, 20873, 20874, 20875, 20876), "()[]()[]", strict=True)),
}
_PI_CHARACTERS: dict[int, str | None] = {
    number % 10000: sign for number, sign in _PI_GLYPHS.items()
}
# A star's number is that of an Arabic letter, so Grobid writes marks of right-to-left text around
# it. They hid the star of a note ("* p < .05").
_PI_CHARACTERS |= dict.fromkeys((0x202A, 0x202B, 0x202C))
# PCRE2 (*UCP) character classes: \w has superscripts and fractions (No), which regex's \w leaves out,
# and leaves out spacing and enclosing marks (Mc, Me) and some symbols, which regex's \w has. \s
# includes U+180E.
_W_INNER = r"\p{L}\p{N}\p{Mn}\p{Pc}"
_W = rf"[{_W_INNER}]"
_WB_L = rf"(?<!{_W})"  # \b before a word character
_WB_R = rf"(?!{_W})"  # \b after a word character
_WS_INNER = r"\s\u180e"
_WS = rf"[{_WS_INNER}]"

# a file has the font when "=", "<" or ">" from it stands before a number
_GAP = rf"[{_WS_INNER}\u202a-\u202c]*+"
_PI_FONT = regex.compile(rf"[\u03ed\u03fd\u03fe]{_GAP}(?:[\u03ea-]{_GAP})?\.?\d")

# The other lower-case letters of the font have numbers that are no character, so Grobid leaves them
# out: "partial \u03b72 = .11" is read as "partial 2 = .11". Chi and eta squared are put back where
# they nearly always stand: before degrees of freedom, and after "partial" or a p-value. In 893
# articles compared with their PDFs, 12 of about 3,900 are another letter in print (omega, rho or G
# squared, in three articles).
_COMPARE = rf"{_WS}*+(?:=|&lt;|&gt;|\u2264|\u2265){_WS}*+"
_LETTER = r"(?!_)[\p{L}\p{Nl}\p{No}\p{Mn}\p{Pc}]"  # PCRE2 (*UCP) [^\W\d_]
# no letter before it, as in "G 2 (1) = 5.1"
_ALONE = rf"(?<!G{_WS})(?<!{_WB_L}{_LETTER}{_WS})(?<![{_W_INNER}.)\]])"
_DF = (
    rf"(?={_WS}*+\({_WS}*+\d++(?:{_WS}*+,{_WS}*+[Nn]{_WS}*+={_WS}*+[\d,]++)?{_WS}*+\)"
    rf"{_COMPARE}\.?\d)"
)
_SHARE = rf"(?={_COMPARE}0?\.\d)"  # a share of variance is below 1
_PI_DROPPED_HEAD = tuple(
    (regex.compile(pattern), replacement)
    for pattern, replacement in (
        (rf"{_ALONE}2{_DF}", "\u03c72"),
        (rf"\u0394{_WS}*+2{_DF}", "\u0394\u03c72"),
        (rf"{_ALONE}2(?={_WS}*+/{_WS}*+df{_WB_R})", "\u03c72"),
        (rf"({_WB_L}[Pp]artial{_WS}++)2{_SHARE}", "\\1\u03b72"),
    )
)
# "p 2 = .11" is partial eta squared, unless the file has "p1 = .002, p2 = .004": two p-values
_PI_EFFECT_G = (regex.compile(rf"{_ALONE}(G){_WS}?2{_SHARE}"), "\u03b7\\g<1>2")
_PI_EFFECT_PG = (regex.compile(rf"{_ALONE}([pG]){_WS}?2{_SHARE}"), "\u03b7\\g<1>2")
# also without a comma, or the 2 would become a digit of the p-value
_PI_AFTER_P = (
    regex.compile(rf"({_WB_L}p{_COMPARE}0?\.\d++(?:{_WS}*+[,;]{_WS}*+|{_WS}++))2{_SHARE}"),
    "\\1\u03b72",
)
_P1 = regex.compile(rf"{_WB_L}p{_WS}?1{_COMPARE}(?:0?\.\d|1\.0++(?!\d))")

# In some articles (mostly Elsevier's), "=" is read as one quarter ("p \u00bc .81"). It is put
# back in the whole file when it stands between a statistic and a number somewhere in it. "6 \u00bc"
# stays, as that is how "\u2260" is read, but not when the 6 ends a longer number and a number follows
# ("F 1, 106 \u00bc 20.9"). "\u00bc of" stays too. This runs before the rules below, which look for "=".
_QUARTER_STAT = regex.compile(
    rf"(?:{_WB_L}(?:[pPtTFrRnNdMbBzZ]|S[DE]|df)|[\u03b1-\u03c9]|\))"
    rf"{_WS}*+\u00bc{_WS}*+(?:[\u00c0\u2212-]{_WS}*+)?[.:]?\d"
)
_QUARTER_EQ = regex.compile(
    rf"(?<!6)(?<!6{_WS})\u00bc(?!{_WS}++of{_WB_R})"
    rf"|(?<=[\d.,]6{_WS}?)\u00bc(?={_WS}*+(?:[\u00c0\u2212-]{_WS}*+)?[.:]?\d)"
)
# In some of these files the decimal point is read as a colon ("p \u00bc 0:042"). It is put back in
# numbers after a comparison when the file has such a p-value or "= 0:8"; in other files "= 2:1" can
# be a ratio and "= 12:30" a time.
_COLON_POINT = regex.compile(rf"{_WB_L}[pP]{_COMPARE}0?:\d|={_WS}*+0:\d")
# ("n = 8:8:8" is no number, and "= :40" one only after the name of a statistic)
_COLON_NUMBER = regex.compile(
    rf"({_COMPARE}(?:[\u00c0\u2212-]{_WS}*+)?\d++"
    rf"|{_WB_L}(?:[pPtFrdMbz\u03b2]|S[DE])(?:\s?(?:\u00f0[\d.,;:\s]+\u00de|\(?\d[\d.,;:\s]*\)?))?"
    rf"{_COMPARE}):(?=\d++(?!:))"
)

# In some later articles Grobid reads the keys of the signs instead: "<" is on the comma, ">" on the
# full stop, "\u2264" on "#" and "=" on "5". They are put back next to p-values and, for "<", after F
# and t. In other fonts a minus is read as "\u00c0" (the French word has a space after it), and the
# eta of a partial or generalized eta squared as "h". "h 2 p < 0.01" and "cis-h 2 p = 0.03" can be a
# heritability with its p-value, so this form counts only with "=" and without a hyphen before it.
_P = rf"([Pp](?<!{_W}[Pp])s?(?:[{_WS_INNER}-]values?)?{_WS}++)"
_P_ALONE = r"((?<![\w.-])[Pp]s?(?:[\s-]values?)?)"
_LATER_KEYS = regex.compile(rf"{_P_ALONE}(?:[,.]0?\.\d|\s*f\s*0\.\d)")
_LATER_KEYS_LT = regex.compile(rf"{_P_ALONE},(?=0?\.\d)")
_LATER_KEYS_GT = regex.compile(rf"{_P_ALONE}\.\s?(?=0?\.\d)")
_LATER_KEYS_EQ = regex.compile(rf"{_P_ALONE}\s*5\s*(?=0\.\d|1\.0+(?!\d))")
_LATER_KEYS_LE = regex.compile(rf"{_P_ALONE}\s*f\s*(?=0\.\d)")
_LATER_O_CHECK = regex.compile(rf"{_P_ALONE}\s*o\s*0\.\d")
_LATER_O_4 = regex.compile(rf"{_P_ALONE}\s*4\s*(?=0\.\d)")
_LATER_O = regex.compile(rf"{_P_ALONE}\s*o\s*(?=0\.\d)")
_LATER_BANG = regex.compile(rf"{_P_ALONE}\s*!\s*(?=0?\.\d)")
_LATER_SIGNS = tuple(
    (regex.compile(pattern), replacement)
    for pattern, replacement in (
        (rf"{_P}\.(?={_WS}*+0?\.\d)", "\\1&gt;"),
        (rf"{_P}#(?={_WS}*+0?\.\d)", "\\1\u2264"),
        (r"\u00c0(?=\.?\d)", "\u2212"),
        (rf"h(?={_WS}*+[pG]{_WS}*+2)(?<!{_W}h){_WS}*+([pG]){_WS}*+2{_SHARE}", "\u03b7\\g<1>2"),
        (
            rf"h(?={_WS}*+2{_WS}*+[pG]{_WS}*+=)(?<![-\u2010{_W_INNER}]h)"
            rf"{_WS}*+2{_WS}*+([pG])(?={_WS}*+={_WS}*+0?\.\d)",
            "\u03b7\\g<1>2",
        ),
    )
)
_PLAIN_SIGNS_RULES = (
    (regex.compile(r"[\u00A0\u1680\u2000-\u200A\u202F\u205F\u3000]"), " "),
    (regex.compile(r"[\u2010\u2011]"), "-"),
    (regex.compile(r"\u00AD"), ""),
    (regex.compile(r"\uFF1D"), "="),
    (regex.compile(r"[\u2A7D\u2266]"), "\u2264"),
    (regex.compile(r"[\u2A7E\u2267]"), "\u2265"),
)
# The letters and digits of Unicode's mathematical alphabets (bold, italic, script, double-struck and
# so on), and those of the same alphabets that Unicode keeps among the letterlike symbols (italic h,
# script and double-struck capitals).
_MATH_CODES = (
    *range(0x1D400, 0x1D800),
    *(0x2102, *range(0x210A, 0x2114), 0x2115, *range(0x2119, 0x211E), 0x2124, 0x2128, 0x212C),
    *(0x212D, *range(0x212F, 0x2132), 0x2133, 0x2134),
)
_MATH_GREEK_CODES = range(0x1D6A8, 0x1D7CC)
_MATH_PLAIN = {
    code: plain
    for code in _MATH_CODES
    if len(plain := unicodedata.normalize("NFKC", chr(code))) == 1 and plain != chr(code)
}
_MATH_LETTERS = {c: plain for c, plain in _MATH_PLAIN.items() if c not in _MATH_GREEK_CODES}
_MATH_GREEK_LETTERS = {c: plain for c, plain in _MATH_PLAIN.items() if c in _MATH_GREEK_CODES}
_OTHER_C2 = regex.compile(r"(?<=[\s\d)>])\u00C2(?=[\s\d(<])")
_OTHER_C1 = regex.compile(r"(?<=\d)\u00C1(?=\d)")
_OTHER_DF = r"(?:\s*[(\[][\d\s.,]+[)\]])"
_OTHER_FIVE_RULES = tuple(
    (regex.compile(p), r)
    for p, r in (
        (r"((?<![\w.-])(?:[nN]s?|df))(?:\s+5\s+|5)(?=[1-9][\d,]*(?!\w|\.\d))", r"\1 = "),
        (rf"((?<![\w.-])F{_OTHER_DF}?)\s+5\s+(?=\d*\.\d)", r"\1 = "),
        (rf"((?<![\w.-])F{_OTHER_DF})5(?=\d*\.\d)", r"\1 = "),
        (rf"((?<![\w.-])[tz]{_OTHER_DF}?)\s+5\s+(?=(?!2\d)\d*\.\d)", r"\1 = "),
        (rf"((?<![\w.-])[tz]{_OTHER_DF})5(?=(?!2\d)\d*\.\d)", r"\1 = "),
        (r"((?<![\w.-])(?:r|R\s?2))\s*5\s*(?=0?\.\d)", r"\1 = "),
        (r"((?<![\w.-])(?:SD|SEM?|OR|HR|RR|CI))\s*5\s*(?=(?!2\d)\d*\.\d)", r"\1 = "),
    )
)
_OTHER_MEAN_SD = regex.compile(
    r"(\b(?i:means?|average|median)\s*(?:\([^()<>]{0,20}\)\s*)?)6"
    r"(?=\s*(?:S\.?\s?[DE]|s\.?\s?[de]\.|s\.?e\.?m|standard))"
)
_OTHER_SIX_EQ = regex.compile(r"[=(\[]\s*[\u00C0\u2212-]?\d+\.\d+ 6 \d+\.\d")
_OTHER_SIX_DEC = regex.compile(r"((?<![\d.])\d+\.\d+\s)6(?=\s\d+\.\d+(?!\.?\d))")
_OTHER_SIX_INT = regex.compile(r"((?<![\d.])(?<!\d\s)\d+\s)6(?=\s\d+(?:\.\d+)?(?!\.?\d|\s\d))")
_OTHER_SIX_JOINED = tuple(
    regex.compile(rf"((?<![\d.])\d+\.\d{{{n}}})6(?=\d+\.\d{{{n}}}(?!\.?\d))") for n in (1, 2, 3)
)
_OTHER_IS = r"\s*(?:=|&lt;|&gt;|\u2264|\u2265)\s*[\u00C0\u2212-]?\s?"
_OTHER_F_TEST = regex.compile(rf"(?<!\w)[Ftr]\s?\u00F0\s?\d[\d.,;:\s]*\u00DE(?={_OTHER_IS}[.:]?\d)")
_OTHER_DF_TRANS = str.maketrans("\u00f0\u00de;:", "(),.")
_PARTIAL_GZH = regex.compile(rf"(\b[Pp]artial\s+)[gZh](?=\s*(?:[pP]\s*)?2{_SHARE})")
# If a file has "p , .05", a comma after a space or at the start of a cell is a "<" before every
# number that starts with its point (".001"), and after p, F and t. Before other numbers it can be a
# comma, as in "CaCl 2 , 0.5 mol" or "2015 , 2016". In such a file "P 5 0.04" is "P = 0.04"; in
# others it can be a row or a participant with this number.
_LATER_COMMA = regex.compile(rf"{_P},{_WS}*+0?\.\d")
_LATER_COMMA_P = regex.compile(rf"{_P},(?={_WS}*+0?\.\d)")
# metacheck's <cell[^>]*> takes quadratic time on unclosed tags, the only ones where the two differ
_LATER_COMMA_SPACE = regex.compile(rf"({_WS}|<cell[^<>]*+>),(?={_WS}*+\.\d)")
_LATER_COMMA_FT = regex.compile(
    rf"([Ft](?<!{_W}[Ft])s?(?:{_WS}*+[(\[][\d{_WS_INNER}.,]++[)\]])?{_WS}++),"
    rf"(?={_WS}*+\d{{1,3}}(?![{_W_INNER}%]|\.\d++%))"
)
_LATER_COMMA_EQ = regex.compile(rf"{_P}5(?={_WS}++0?\.\d)")

# Squared statistics whose Greek letter Grobid misreads or leaves out (.repair_squared()).
# Mathematical-alphabet eta/chi, those of the Symbol font (U+F068, U+F063) and letters that look like
# eta (as in .stat_eta_lookalike(), and \u014b). Mathematical letters can arrive doubled
# (a doubled p is an ordinary one by now).
_ETA_CHARS = "[\U0001d6c8\U0001d702\U0001d73c\U0001d776\U0001d7b0\uf068\u019e\u0220\u0273\u014b]"
_CHI_CHARS = "[\U0001d6d8\U0001d712\U0001d74c\U0001d786\U0001d7c0\uf063]"
_SUB_P = r"([pPG])\1?+"
# The eta of an APA font arrives as the symbol for a tab (U+2429); put back first so later rules
# do not add a second eta.
_TAB_ETA_2P = regex.compile(rf"\u2429{_WS}*+2{_WS}*+([pPG]){_SHARE}")
_ETA_CLEANUPS = tuple(
    (regex.compile(pattern), replacement)
    for pattern, replacement in (
        (rf"\u03b7{_WS}*+[\u02c6\u00b4]{_WS}*+(?=[pPG]{_WS}*+2)", "\u03b7"),  # with a hat
        (rf"\u03b7{_WS}*+partial{_WS}*+2{_SHARE}", "\u03b7p2"),
        (rf"\u03b7{_WS}*+P{_WS}*+2{_SHARE}", "\u03b7P2"),
    )
)
_HAS_MATH_GREEK = regex.compile(f"[{_ETA_CHARS[1:-1]}{_CHI_CHARS[1:-1]}]")
_MATH_GREEK = tuple(
    (regex.compile(pattern), replacement)
    for pattern, replacement in (
        (rf"(?<!{_ETA_CHARS}){_ETA_CHARS}++{_WS}*+2{_WS}*+{_SUB_P}{_SHARE}", "\u03b7\\g<1>2"),
        (
            rf"(?<!{_ETA_CHARS}){_ETA_CHARS}++(?={_WS}*+(?:{_SUB_P}{_WS}*+)?[2\u00b2]{_SHARE})",
            "\u03b7",
        ),
        (
            rf"(?<!{_CHI_CHARS}){_CHI_CHARS}++{_WS}*+[2\u00b2]"
            rf"(?={_WS}*+(?:\(|(?:=|&lt;|&gt;|\u2264|\u2265){_WS}*+\.?\d))",
            "\u03c72",
        ),
    )
)
_ETA_MATH_P = regex.compile(rf"\u03b7{_WS}*+pp(?={_WS}*+[2\u00b2]{_SHARE})")
# the letter after its marks: "2 p \u03b7 = .47"
_ETA_REVERSED = regex.compile(rf"(?<![{_W_INNER}.)])2{_WS}*+([pPG]){_WS}*+\u03b7{_SHARE}")

# Eta or omega after an F-test. \K leaves what stands before it untouched.
_SEP = rf"{_WS}*+(?:[,;]{_WS}*+)?"
_P_VALUE = rf"[pP](?<!{_W}[pP]){_COMPARE}[01]?\.\d++"
_MSE = rf"(?:MS[Ee]{_COMPARE}(?:[.,]*+\d)++{_SEP})?"
_NUMBER = r"(?:\d[\d,]*+(?:\.\d*+)?|\.\d++)"
# "F(1, 40)", "F 1 (1, 40)" (by participants, F 2 by items) and "F 1,40"
_F_DF = (
    rf"{_WS}*+(?:(?:[12]{_WS}*+)?[(\[]{_WS}*+\d[\d.]*+{_WS}*+,{_WS}*+\d[\d.,{_WS_INNER}]*+[)\]]"
    rf"|\d[\d.]*+{_WS}*+,{_WS}*+\d[\d.]*+)"
)
_F_TEST = rf"F(?<!{_W}F){_F_DF}{_COMPARE}{_NUMBER}{_SEP}{_MSE}"
_HAS_F_TEST = regex.compile(rf"F(?={_F_DF}{_COMPARE}\.?\d)(?<!{_W}F)")
_PARTIAL = rf"(?:[(\[]{_WS}*+)?(?:[Pp]artial{_WS}++)?"
_AFTER_F = rf"{_F_TEST}(?:{_P_VALUE}{_SEP}{_MSE})?{_PARTIAL}\K"
_AFTER_F_ANY_LETTER = regex.compile(
    rf"{_AFTER_F}[gZ\u1e90hvn]{_WS}*+(?:2{_WS}*+[pPG]|[pPG]{_WS}*+2|2){_SHARE}"
)
# Fonts that print chi as "v" print omega as "v" too; "n 2" can be a second group's size and "h2"
# a heritability, so those two are put back only right after an F-test, not elsewhere in the file.
_SQUARED_LETTERS: dict[str, tuple[regex.Pattern[str], regex.Pattern[str] | None, str]] = {
    letter: (
        regex.compile(rf"{_AFTER_F}{letter}{_WS}*+(?:2{_WS}*+([pPG])|([pPG]){_WS}*+2|2){_SHARE}"),
        None
        if letter in ("n", "h")
        else regex.compile(
            rf"{letter}(?={_WS}*+[2pPG])(?<![{_W_INNER}-]{letter})"
            rf"{_WS}*+(?:2{_WS}*+([pPG])|([pPG]){_WS}*+2|2){_SHARE}"
        ),
        ("\u03c9" if letter == "v" else "\u03b7") + r"\g<1>\g<2>2",
    )
    for letter in ("g", "Z", "\u1e90", "h", "v", "n")
}
# Without a letter, omega squared looks like eta squared, so skip files that mention omega squared,
# and put back a bare "2" only in a file that already mentions eta.
_HAS_OMEGA = regex.compile(
    rf"\u03c9{_WS}*+(?:[pPG]{_WS}*+)?[2\u00b2]|(?i:omega[{_WS_INNER}-]squared)"
)
_HAS_ETA = regex.compile(rf"\u03b7|(?i:{_WB_L}eta[{_WS_INNER}-]squared)")
# only after the p-value: right after F the 2 can belong to F's value
_AFTER_P = rf"{_F_TEST}{_P_VALUE}{_WS}*+(?:[,;]{_WS}*+{_MSE}|(?=[(\[])){_PARTIAL}\K"
_AFTER_P_SUB = regex.compile(rf"{_AFTER_P}(?:2{_WS}*+([pPG])|([pPG]){_WS}*+2){_SHARE}")
_AFTER_P_BARE = regex.compile(rf"{_AFTER_P}2{_SHARE}")
# or before it. Without a p-value after it, "2p = .036" can be a two-sided p-value.
_BEFORE_P_SUB = regex.compile(
    rf"{_F_TEST}(?<=[,;]{_WS}*+){_PARTIAL}\K2{_WS}*+([pPG])"
    rf"(?={_COMPARE}0?\.\d++{_WS}*+[,;]{_WS}*+{_MSE}{_P_VALUE})"
)
# A letter that also stands with a 1 or a 3 in the file numbers something: two paths or variables
# ("c1 = 0.35, c2 = 0.21"), or Hedges' g of two groups.
_NUMBERED = regex.compile(rf"[cvxgZ\u1e90](?={_WS}?[13]{_WS}*+=)(?<![{_W_INNER}-][cvxgZ\u1e90])")
_NUMBERED_DF = regex.compile(
    rf"[cvx](?={_WS}?1{_WS}*+\({_WS}*+\d++{_WS}*+\){_WS}*+=)(?<![{_W_INNER}-][cvx])"
)

# Chi-squared: "R 2 (1) =" and "G 2 (1) =" keep their letter. Without degrees of freedom in
# brackets, put back a missing letter only before "df =", or before a value of 1 or more and a
# p-value (a value below 1 can be eta or R squared). A 2 in a list of groups stays ("1 = 12, 2 = 18,
# p = .40" and "2 = 1.8, p = .03; 3 = 2.4").
_CHI_DF = (
    rf"{_WS}*+\({_WS}*+(?!0)\d++"
    rf"(?:{_WS}*+[,;]{_WS}*+[Nn]{_WS}*+={_WS}*+[\d,{_WS_INNER}]++)?{_WS}*+\)"
)
_DF_EQUALS = rf"{_SEP}df{_WS}*+={_WS}*+\d"
_CHI_VALUE = rf"{_COMPARE}\d[\d,]*+(?:\.\d*+)?"
_CHI_RULES = (
    regex.compile(rf"[cvx](?={_WS}*+2{_CHI_DF}{_COMPARE}\.?\d)(?<![{_W_INNER}-][cvx]){_WS}*+2"),
    regex.compile(
        rf"[cvx](?={_WS}*+2(?:{_CHI_VALUE}{_SEP}[pP]{_COMPARE}[01]?\.\d|{_COMPARE}{_NUMBER}{_DF_EQUALS}))"
        rf"(?<![{_W_INNER}-][cvx]){_WS}*+2"
    ),
    regex.compile(
        rf"2(?={_CHI_DF}{_COMPARE}{_NUMBER}{_SEP}[pP]{_COMPARE}[01]?\.\d)(?<=[,;:(\[]{_WS}*+2)"
    ),
    regex.compile(
        rf"2(?={_WS}*+={_WS}*+(?:{_NUMBER}{_DF_EQUALS}|[1-9][\d,]*+(?:\.\d*+)?{_SEP}"
        rf"[pP]{_COMPARE}[01]?\.\d++(?!{_WS}*+[,;]{_WS}*+3{_WS}*+=)))"
        rf"(?<=[,;:(\[]{_WS}*+2)(?<!{_WB_L}1{_WS}*+={_WS}*+[\d.]++{_WS}*+[,;]{_WS}*+2)"
    ),
)


def _unless_numbered(letters: set[str], replacement: str) -> Callable[[regex.Match[str]], str]:
    """Put back a sign, but leave a letter that numbers something in the file.

    A letter after "partial" or before a p (the two groups of the eta patterns) numbers nothing.
    """

    def put_back(m: regex.Match[str]) -> str:
        if m[0][0] in letters and not any(m.groups()):
            return str(m[0])
        return str(m.expand(replacement))

    return put_back


def _repair_squared(text: str) -> str:
    """Put back misread eta, omega and chi (U281): ``R/svutils-xml.R::.repair_squared()`` and more."""
    if "\u2429" in text:
        text = _TAB_ETA_2P.sub("\u03b7\\g<1>2", text).replace("\u2429", "\u03b7")
    if "\u03b7" in text:
        for pattern, replacement in _ETA_CLEANUPS:
            text = pattern.sub(replacement, text)
    if _HAS_MATH_GREEK.search(text):
        for pattern, replacement in _MATH_GREEK:
            text = pattern.sub(replacement, text)
    text = _PARTIAL_GZH.sub("\\1\u03b7", text)
    if "\u03b7" in text:
        text = _ETA_MATH_P.sub("\u03b7p", text)
        text = _ETA_REVERSED.sub("\u03b7\\g<1>2", text)
    numbered = set(_NUMBERED.findall(text))
    if _HAS_F_TEST.search(text):
        if _AFTER_F_ANY_LETTER.search(text):
            for letter, (after_pat, anywhere_pat, replacement) in _SQUARED_LETTERS.items():
                if letter == "h" and "heritab" in text.lower():
                    continue
                text, n = after_pat.subn(replacement, text)
                if n and anywhere_pat is not None:
                    text = anywhere_pat.sub(_unless_numbered(numbered, replacement), text)
        if not _HAS_OMEGA.search(text):
            text = _AFTER_P_SUB.sub("\u03b7\\g<1>\\g<2>2", text)
            text = _BEFORE_P_SUB.sub("\u03b7\\g<1>2", text)
            if _HAS_ETA.search(text):
                text = _AFTER_P_BARE.sub("\u03b72", text)
    numbered_df = set(_NUMBERED_DF.findall(text))
    for pattern, keep in zip(_CHI_RULES, (numbered_df, numbered, set(), set()), strict=True):
        text = pattern.sub(_unless_numbered(keep, "\u03c72"), text)
    return text


def _plain_signs(text: str, lt: str = "&lt;", gt: str = "&gt;") -> str:
    """Write special spaces, hyphens, signs and letters as ordinary ones (``.plain_signs()``).

    Publishers print "p < .05" with no-break, thin or other special spaces, and some a full-width or
    raised sign for "<", or the slanted form of "\u2264". Some papers set their statistics in the
    letters of Unicode's mathematical alphabets: an italic "p" is then the character U+1D45D. The
    text of a paper gets the ordinary ones, so that every function that searches it needs to know
    only those. *lt* and *gt* are how "<" and ">" are written: as in raw XML, or as themselves.

    The Greek letters of the mathematical alphabets wait until the signs of a PDF are repaired
    (:func:`_plain_greek`): :func:`_repair_squared` tells a mathematical eta or chi from an
    ordinary one.
    """
    if text.isascii():
        return text
    for pat, repl in _PLAIN_SIGNS_RULES:
        text = pat.sub(repl, text)
    return text.translate({**_MATH_LETTERS, 0xFF1C: lt, 0x02C2: lt, 0xFF1E: gt, 0x02C3: gt})


def _plain_greek(text: str) -> str:
    """Write the Greek letters of the mathematical alphabets as ordinary ones."""
    return text if text.isascii() else text.translate(_MATH_GREEK_LETTERS)


def _plain_signs_all(x: Any) -> Any:
    """:func:`_plain_signs` for all texts in a value made of tables, lists and dicts.

    Also for the keys of a dict: affiliations and headings are looked up by their text.
    """
    import pandas as pd

    if isinstance(x, str):
        return _plain_greek(_plain_signs(x, "<", ">"))
    if isinstance(x, dict):
        return {_plain_signs_all(k): _plain_signs_all(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return type(x)(map(_plain_signs_all, x))
    if isinstance(x, pd.DataFrame):
        return x.assign(**{c: _plain_signs_all(x[c]) for c in x.columns})
    if isinstance(x, pd.Series) and not pd.api.types.is_numeric_dtype(x.dtype):
        return pd.Series([_plain_signs_all(v) for v in x.tolist()], index=x.index, dtype=x.dtype)
    return x


def _repair_other_signs(text: str, *, five: bool, six: bool) -> str:
    """Port of ``R/svutils-xml.R::.repair_other_signs()``."""
    if "\u00c2" in text:
        text = _OTHER_C2.sub("\u00d7", text)
    if "\u00c1" in text:
        text = _OTHER_C1.sub("\u00b7", text)
    if five:
        for pat, repl in _OTHER_FIVE_RULES:
            text = pat.sub(repl, text)
    if six and "\u00b1" not in text:
        if _OTHER_MEAN_SD.search(text) or _OTHER_SIX_EQ.search(text):
            text = _OTHER_MEAN_SD.sub("\\1\u00b1", text)
            text = _OTHER_SIX_DEC.sub("\\1\u00b1", text)
            text = _OTHER_SIX_INT.sub("\\1\u00b1", text)
        if five:
            for pat in _OTHER_SIX_JOINED:
                text = pat.sub("\\1 \u00b1 ", text)
    if "\u00f0" in text:
        text = _OTHER_F_TEST.sub(lambda m: m.group(0).translate(_OTHER_DF_TRANS), text)
    return text


def _repair_signs(text: str) -> str:
    """Put back signs Grobid misreads (U281): ``R/svutils-xml.R::.repair_signs()`` and more."""
    has_font = _PI_FONT.search(text) is not None
    if has_font:
        text = text.translate(_PI_CHARACTERS)
    spaced = _LATER_COMMA.search(text) is not None
    keys = _LATER_KEYS.search(text) is not None
    quarter = "\u00bc" in text and _QUARTER_STAT.search(text) is not None
    if quarter:
        text = _QUARTER_EQ.sub("=", text)
        if _COLON_POINT.search(text):
            text = _COLON_NUMBER.sub("\\1.", text)
    if spaced:
        text = _LATER_COMMA_P.sub("\\1&lt;", text)
        text = _LATER_COMMA_SPACE.sub("\\1&lt;", text)
        text = _LATER_COMMA_FT.sub("\\1&lt;", text)
        text = _LATER_COMMA_EQ.sub("\\1=", text)
    if keys:
        text = _LATER_KEYS_LT.sub("\\1 &lt; ", text)
        text = _LATER_KEYS_GT.sub("\\1 &gt; ", text)
        text = _LATER_KEYS_EQ.sub("\\1 = ", text)
        text = _LATER_KEYS_LE.sub("\\1 \u2264 ", text)
    elif _LATER_O_CHECK.search(text):
        text = _LATER_O_4.sub("\\1 &gt; ", text)
    text = _LATER_O.sub("\\1 \u2265 " if keys else "\\1 &lt; ", text)
    text = _LATER_BANG.sub("\\1 \u2265 ", text)
    for pattern, replacement in _LATER_SIGNS:
        text = pattern.sub(replacement, text)
    text = _repair_other_signs(text, five=keys or spaced, six=keys or spaced or quarter)
    text = _repair_squared(text)
    if not has_font:
        return text
    effect = _PI_EFFECT_G if _P1.search(text) else _PI_EFFECT_PG
    for pattern, replacement in (*_PI_DROPPED_HEAD, effect, _PI_AFTER_P):
        text = pattern.sub(replacement, text)
    return text


def _read_lines_joined(path: Path) -> str:
    """``paste(readLines(path, warn = FALSE), collapse = "\\n")``."""
    text = path.read_bytes().decode("utf-8", "surrogateescape")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text[:-1] if text.endswith("\n") else text


def _strip_default_namespaces(tree: etree._ElementTree) -> None:
    """``xml2::xml_ns_strip()``: drop every default (unprefixed) namespace.

    Elements in a default namespace lose it; prefixed namespace declarations
    stay where they are, as in xml2.
    """
    from lxml import etree

    root = tree.getroot()
    default_ns: set[str] = set()
    prefixes: set[str] = set()
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for prefix, uri in (el.nsmap or {}).items():
            if prefix is None:
                default_ns.add(uri)
            else:
                prefixes.add(prefix)
    if not default_ns:
        return
    for el in root.iter():
        tag = el.tag
        if isinstance(tag, str) and tag.startswith("{"):
            uri, local = tag[1:].split("}", 1)
            if uri in default_ns and el.prefix is None:
                el.tag = local
    etree.cleanup_namespaces(tree, keep_ns_prefixes=sorted(prefixes))


# The clean-ups that undo what reading a PDF does to numbers (spaces inside a number split by a
# line break, before a full stop that ends an element, before a number in front of a comparison):
# left out for TEI translated from a publisher's XML, whose text has none of these.
_PDF_REPAIRS = frozenset({_GROBID_FIXES[0][0], _GROBID_FIXES[1][0], "(\\d\\.)\\s+(\\d)"})
# web addresses, set aside while the text is repaired
_ADDRESS_RX = "(?:https?|ftp)://[^\\s<>\"']+"
_MARK = ("\ue000", "\ue001")


def _xml_read_grobid(path: str | PathLike[str], pdf_repairs: bool = True) -> etree._ElementTree:
    """Port of ``R/svutils-xml.R::.xml_read_grobid()``.

    Reads a Grobid/TEI XML file, applies metacheck's text fixes for common
    mangled statistics (``"XX  2 = ?"`` -> ``"XX2 = ?"``, ``"r p 2"`` ->
    ``"rp²"``, ``"Fig. 1"`` -> ``"Fig 1"``, ...) to the raw file text, parses
    it (blank text nodes dropped) and strips the TEI default namespace so
    XPath needs no prefixes.

    Web addresses are set aside while the text is repaired, so that a repair meant for a
    statistic does not change an address ("github.com/ajrp2/..." got a superscript two). With
    *pdf_repairs* false (TEI translated from a publisher's XML) the repairs of numbers a PDF
    split, and of signs it misreads (:func:`_repair_signs`), are left out.

    Differences from metacheck (bug fixes): Grobid's sentence tags (``<s>``) are unwrapped
    (U28, see :func:`_unwrap_sentences`), and more of the signs that Grobid misreads are put
    back (U281, see :func:`_repair_signs`).
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError("The XML file does not exist.")
    text = _plain_signs(gsub("(https?://)\\s+", "\\1", _read_lines_joined(p)))  # whitespace in url
    addresses: list[str] = []

    def set_aside(m: Any) -> str:
        addresses.append(m.group(0))
        return f"{_MARK[0]}{len(addresses)}{_MARK[1]}"

    text = compile_r(_ADDRESS_RX, perl=True).sub(set_aside, text)
    if pdf_repairs:
        text = _repair_signs(text)
    for pattern, replacement in _GROBID_FIXES:
        if pdf_repairs or pattern not in _PDF_REPAIRS:
            text = gsub(pattern, replacement, text)
    text = text.replace("</ref><ref", "</ref> <ref")
    if addresses:
        text = re.sub(
            f"{_MARK[0]}([0-9]+){_MARK[1]}", lambda m: addresses[int(m.group(1)) - 1], text
        )
    # the Greek letters of mathematical alphabets, after the repairs
    tree = read_xml(_plain_greek(text))
    _strip_default_namespaces(tree)
    _unwrap_sentences(tree)
    return tree


def _unwrap_sentences(tree: etree._ElementTree) -> None:
    """Drop the ``<s>`` elements of Grobid's sentence segmentation, keeping their contents.

    Grobid run with ``segmentSentences=1`` wraps every sentence in ``<s>``
    and prints no space between two of them. metacheck keeps the tags, so a
    paragraph serialised with them is indented between the sentences and its
    text is one row with runs of spaces (``"First.   Second."``), or with no
    space at all in a caption (``"First.Second."``; U28). Unwrapping them
    (with one space between two sentences) gives the paragraph Grobid prints
    without segmentation, which is split into sentences as usual.
    """
    from lxml import etree

    root = tree.getroot()
    found = False
    for s in root.iter("s"):
        found = True
        nxt = s.getnext()
        if not s.tail and nxt is not None and nxt.tag == "s":
            s.tail = " "
    if found:
        etree.strip_tags(root, "s")
