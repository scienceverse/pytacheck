"""Publisher XML: formats without JATS's structure, read as blocks.

Port of ``R/import-xml-blocks.R`` (metacheck 0.5.2). Many formats hold an article
without marking its parts the way JATS does: word processors (Word, OpenDocument),
DocBook, Acrobat's "Save as XML", web pages, typesetting exports, the output of PDF
and OCR tools, and journals' own formats. Each reader turns the file into a list of
blocks (headings with their level, paragraphs, lists, tables, figures, notes,
references) and the article's metadata; :func:`_jats_from_blocks` writes these as
JATS, and the paper is read from that JATS as any JATS file is
(:func:`metacheck.io.jats._jats_to_bibr12`). Headings that name the abstract, the
keywords or the references are recognised in every language the readers met.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, overload

from metacheck._r import compile_r, grepl, gsub, regextract, strsplit, sub, trimws
from metacheck.io.jats import (
    _blk_plain,
    _contents,
    _name,
    _tei_attr,
    _tei_esc,
    _tei_squish,
    _xml_parse_lenient,
    _xml_text_utf8,
)

if TYPE_CHECKING:
    from metacheck.papers.model import Paper

__all__: list[str] = []

Block = dict[str, Any]


def _xml_wrap(tag: str, x: str) -> str:
    """Port of ``.xml_wrap()``: a text inside an element, escaped; "" for an empty text."""
    return f"<{tag}>{_tei_esc(x)}</{tag}>" if x else ""


_PLAIN_ENTITIES = {
    "nbsp": 160, "ndash": 8211, "mdash": 8212, "hellip": 8230, "lsquo": 8216,
    "rsquo": 8217, "ldquo": 8220, "rdquo": 8221, "middot": 183, "copy": 169,
    "reg": 174, "deg": 176, "plusmn": 177, "times": 215, "laquo": 171, "raquo": 187,
    "shy": 173, "eacute": 233, "aacute": 225, "iacute": 237, "oacute": 243,
    "uacute": 250, "ntilde": 241, "ccedil": 231, "atilde": 227, "otilde": 245,
    "agrave": 224, "egrave": 232, "uuml": 252, "ouml": 246, "auml": 228,
}  # fmt: skip


def _xml_string(node: Any) -> str:
    """xml2's ``as.character()`` of a node: an element as libxml2 writes it (indented
    where it holds only elements), a text node escaped."""
    from lxml import etree

    if isinstance(node, str):
        return (
            node.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\r", "&#13;")
        )
    s = etree.tostring(node, pretty_print=True, with_tail=False, encoding="unicode")
    return s[:-1] if s.endswith("\n") else s


def _xml_contents_string(node: Any) -> str:
    """The content of an element (text and elements) as xml2 writes each, joined."""
    return "".join(_xml_string(c) for _, c in _contents(node))


def _xml_read_plain(path: str | os.PathLike[str] | None, txt: str | None = None) -> Any:
    """Port of ``.xml_read_plain()``: an XML file as UTF-8, namespace prefixes removed.

    Reads a file in any encoding, removes namespace declarations and the prefixes
    of element and attribute names (w:p -> p, xlink:href -> xlink-href), and parses
    it, recovering from the errors hand-made formats contain.
    """
    from lxml import etree

    if txt is None:
        assert path is not None
        txt = _xml_text_utf8(path)
    for e, cp in _PLAIN_ENTITIES.items():
        txt = txt.replace(f"&{e};", f"&#{cp};")
    txt = str(gsub("[\\x01-\\x08\\x0B\\x0C\\x0E-\\x1F]", "", txt, perl=True))
    txt = str(
        gsub(
            "&#(x0*[0-8bcef]|x0*1[0-9a-f]|0*[0-8]|0*1[1-24-9]|0*2[0-9]|0*3[01]);",
            "",
            txt,
            perl=True,
            ignore_case=True,
        )
    )
    txt = str(sub("^\\s*<\\?xml[^>]*\\?>", "", txt, perl=True))
    txt = str(gsub("\\sxmlns(:[A-Za-z0-9_.-]+)?\\s*=\\s*(\"[^\"]*\"|'[^']*')", "", txt, perl=True))
    txt = str(gsub("<(/?)[A-Za-z0-9_.-]+:([A-Za-z0-9_.-]+)", "<\\1\\2", txt, perl=True))
    for _ in range(100):
        new = str(
            gsub(
                "(<[A-Za-z][^<>]*?)\\s([A-Za-z0-9_.-]+):([A-Za-z0-9_.-]+)\\s*=",
                "\\1 \\2-\\3=",
                txt,
                perl=True,
            )
        )
        if new == txt:
            break
        txt = new
    parser = etree.XMLParser(
        recover=True, huge_tree=True, remove_blank_text=True, resolve_entities=False
    )
    try:
        root = etree.fromstring(txt.encode("utf-8"), parser)
    except etree.XMLSyntaxError:
        root = None
    if root is not None:
        return etree.ElementTree(root)
    return _xml_parse_lenient(txt)


def _blk_inline(node: Any, rules: Mapping[str, Any]) -> str:
    """Port of ``.blk_inline()``: an element's content as JATS inline markup.

    *rules* names (lower-case local names) the elements that become ``italic``,
    ``bold``, ``sup``, ``sub`` and ``link`` (with ``href``, a function of the node giving
    the address); those in ``skip`` are left out, those in ``space`` stand for a space.
    """
    out: list[str] = []
    for kind, ch in _contents(node):
        if kind == "text":
            out.append(_tei_esc(ch))
            continue
        if kind != "element":
            continue
        nm = _name(ch).lower()
        if nm in rules.get("skip", ()):
            continue
        if nm in rules.get("space", ()):
            out.extend([" ", _blk_inline(ch, rules), " "])
            continue
        inner = _blk_inline(ch, rules)
        if nm in rules.get("italic", ()):
            piece = f"<italic>{inner}</italic>"
        elif nm in rules.get("bold", ()):
            piece = f"<bold>{inner}</bold>"
        elif nm in rules.get("sup", ()):
            piece = f"<sup>{inner}</sup>"
        elif nm in rules.get("sub", ()):
            piece = f"<sub>{inner}</sub>"
        elif nm in rules.get("link", ()) and rules.get("href") is not None:
            href = rules["href"](ch)
            if href is not None and grepl("^(https?|ftp)://|^www\\.|^10\\.[0-9]{4,}/", href):
                piece = f'<ext-link href="{_tei_attr(href)}">{inner}</ext-link>'
            else:
                piece = inner
        else:
            piece = inner
        out.append(piece)
    return "".join(out)


# Block constructors: a heading, a paragraph, a list, a table, a figure, a
# footnote, a reference. `text` is JATS inline markup.
def _blk_h(text: str, level: int = 1) -> Block:
    return {"type": "h", "text": text, "level": int(level)}


def _blk_p(text: str) -> Block:
    return {"type": "p", "text": text}


def _blk_list(items: Sequence[str], ordered: bool = False) -> Block:
    return {"type": "list", "items": list(items), "ordered": ordered}


def _blk_table(rows: Sequence[Sequence[str]], caption: str = "", head_rows: int = 0) -> Block:
    return {
        "type": "table",
        "rows": [list(r) for r in rows],
        "caption": caption,
        "head_rows": int(head_rows),
    }


def _blk_fig(caption: str) -> Block:
    return {"type": "fig", "caption": caption}


def _blk_note(text: str, label: str = "") -> Block:
    return {"type": "note", "text": text, "label": label}


def _blk_ref(text: str) -> Block:
    return {"type": "ref", "text": text}


# Headings that name a part of an article, in the languages met
_HEADING_WORDS = (
    (
        "abstract",
        "^(abstract|summary|resumen|resumo|r[e\u00e9]sum[e\u00e9]|zusammenfassung|samenvatting|riassunto|sommario|sintesi|abstrak|abstraksi|ringkasan|intisari|[o\u00f6]zet|streszczenie|abstrakt|tiivistelm[a\u00e4]|sammanfattning|sammendrag|\u0430\u043d\u043d\u043e\u0442\u0430\u0446\u0438\u044f|\u6458\u8981)$",
    ),
    (
        "keywords",
        "^(key ?words|keywords|palabras clave|palavras[- ]chave|mots[- ]cl[e\u00e9]s|schl[u\u00fc]sselw[o\u00f6]rter|trefwoorden|parole chiave|descriptores|descritores|kata kunci|anahtar (kelimeler|s[o\u00f6]zc[u\u00fc]kler)|s[l\u0142]owa kluczowe|nyckelord|\u043a\u043b\u044e\u0447\u0435\u0432\u044b\u0435 \u0441\u043b\u043e\u0432\u0430|\u5173\u952e\u8bcd)$",
    ),
    (
        "references",
        "^(references?|reference list|bibliography|literature cited|works cited|cited literature|literature|referencias( bibliogr[a\u00e1]ficas)?|refer[e\u00ea]ncias( bibliogr[a\u00e1]ficas)?|bibliograf[i\u00ed]a|bibliografia|r[e\u00e9]f[e\u00e9]rences( bibliographiques)?|literatur(verzeichnis)?|literatuur|riferimenti bibliografici|"
        "references cited|cited references|list of references|references and notes|"
        "bibliographie|quellen(verzeichnis)?|referenzen|referenties|literatuurlijst|riferimenti|"
        "daftar pustaka|daftar rujukan|daftar referensi|referensi|kepustakaan|pustaka|rujukan|"
        "kaynak[c\u00e7]a|kaynaklar|literatura|seznam literatury|bibliografie|referin[t\u021b]e|"
        "referenser|referanser|referencer|litteratur|l[a\u00e4]hteet|irodalom|hivatkoz[a\u00e1]sok|"
        "\u0431\u0438\u0431\u043b\u0438\u043e\u0433\u0440\u0430\u0444\u0438\u044f|(\u0441\u043f\u0438\u0441\u043e\u043a )?\u043b\u0438\u0442\u0435\u0440\u0430\u0442\u0443\u0440[\u0430\u044b]|"
        "\u53c2\u8003\u6587\u732e|\u53c3\u8003\u6587\u737b|\u5f15\u7528\u6587\u732e|\ucc38 ?\uace0 ?\ubb38 ?\ud5cc|\u0627\u0644\u0645\u0631\u0627\u062c\u0639|\u0645\u0646\u0627\u0628\u0639)$",
    ),
)


def _blk_heading_kind(text: str) -> str | None:
    """Port of ``.blk_heading_kind()``: "abstract", "keywords", "references", or ``None``."""
    t = _blk_plain(text).lower()
    t = _tei_squish(str(gsub("^[0-9ivx.]+\\s+|[[:punct:]]+$|^[[:punct:]]+", "", t)))
    for k, pattern in _HEADING_WORDS:
        if grepl(pattern, t):
            return k
    return None


_REF_ENTRY_CAPTION = compile_r(
    "^\\s*(fig(ure)?s?|figura|abbildung|figuur|gr[a\u00e1]fico|table|tabla|tabela|tableau|tabelle|tabel|"
    "appendix|anhang|ap[e\u00e9]ndice|annexe?|supplementary|supplemental)\\b\\.?\\s*[A-Z0-9]",
    ignore_case=True,
    perl=True,
)
_REF_ENTRY_SIGNAL = compile_r(
    "(?<![0-9])(1[6-9]|20)[0-9]{2}[a-z]?(?![0-9])|\\bn\\.\\s?d\\.|\\bin press\\b|\\bforthcoming\\b|"
    "\\b10\\.[0-9]{4,9}/",
    ignore_case=True,
    perl=True,
)
_REF_SHAPED_LABEL = compile_r(
    "^\\s*(fig(ure)?s?|figura|abbildung|figuur|gr[a\u00e1]fico|table|tabla|tabela|tableau|tabelle|tabel|"
    "appendix|anhang|ap[e\u00e9]ndice|annexe?|supplementary|supplemental|notes?|source)\\b",
    ignore_case=True,
    perl=True,
)
_REF_SHAPED_STOPS = compile_r("(?<!\\b[[:upper:]])(?<!\\bal)\\.\\s+\\S", perl=True)
_REF_SHAPED_BRACKETS = compile_r("\\([^)]+\\)|\\[[^]]+\\]", perl=True)


@overload
def _blk_is_reference_entry(text: str) -> bool: ...


@overload
def _blk_is_reference_entry(text: list[str] | tuple[str, ...]) -> list[bool]: ...


@overload
def _blk_is_reference_entry(text: Sequence[str]) -> bool | list[bool]: ...


def _blk_is_reference_entry(text: str | Sequence[str]) -> bool | list[bool]:
    """Port of ``R/import-xml-blocks.R::.blk_is_reference_entry()``.

    A reference has a year (1600 to 2099), ``"n.d."``, ``"in press"`` or
    ``"forthcoming"``, or a DOI; a figure or table caption, an appendix's or
    supplement's label does not count even with a year in it.
    """

    def one(item: str) -> bool:
        plain = _blk_plain(item)
        return _REF_ENTRY_SIGNAL.search(plain) is not None and (
            _REF_ENTRY_CAPTION.search(plain) is None
        )

    if isinstance(text, str):
        return one(text)
    return [one(item) for item in text]


@overload
def _blk_reference_shaped(text: str) -> bool: ...


@overload
def _blk_reference_shaped(text: list[str] | tuple[str, ...]) -> list[bool]: ...


@overload
def _blk_reference_shaped(text: Sequence[str]) -> bool | list[bool]: ...


def _blk_reference_shaped(text: str | Sequence[str]) -> bool | list[bool]:
    """Port of ``R/import-xml-blocks.R::.blk_reference_shaped()``.

    Whether an entry without a year is shaped like a reference: parts separated
    by full stops inside the line (two or more, or one with a part in brackets),
    excluding captions, notes and source labels.
    """

    def one(item: str) -> bool:
        if _REF_SHAPED_LABEL.search(item) is not None:
            return False
        stops = len(_REF_SHAPED_STOPS.findall(item))
        if stops >= 2:
            return True
        return stops >= 1 and _REF_SHAPED_BRACKETS.search(item) is not None

    if isinstance(text, str):
        return one(text)
    return [one(item) for item in text]


def _blk_reference_list_end(entries: Sequence[str | Sequence[str]]) -> int:
    """Port of ``R/import-xml-blocks.R::.blk_reference_list_end()``.

    Position (1-based count, so ``entries[:end]`` keeps the list) of the last
    entry that looks like a reference (:func:`_blk_is_reference_entry`),
    extended past any immediately following reference-shaped entries without a
    year (:func:`_blk_reference_shaped`), or ``0`` when no entry looks like one.
    """
    lists = [[e] if isinstance(e, str) else list(e) for e in entries]
    is_ref = [bool(items) and any(_blk_is_reference_entry(items)) for items in lists]
    if not any(is_ref):
        return 0
    end = max(i for i, ok in enumerate(is_ref) if ok) + 1
    while end < len(lists):
        plain_items = [_blk_plain(x) for x in lists[end]]
        non_empty = [x for x in plain_items if str(trimws(x))]
        if not non_empty or not _blk_reference_shaped(non_empty[0]):
            break
        end += 1
    return end


_NOT_TITLE_SECTIONS = (
    "^([0-9ivx.]+\\s+)?(introduc(tion|ci\u00f3n|cion|\u00e3o|ao|tie)|einleitung|background|antecedentes|"
    "methods?|methodology|materials? and methods|metodolog\u00eda|metodologia|m\u00e9todos?|metodos?|"
    "results?|resultados|discussion|discusi\u00f3n|discusion|discuss\u00e3o|conclusions?|conclusiones|"
    "conclus\u00f5es|conclusoes|acknowledge?ments?|agradecimientos|agradecimentos)$"
)
_NOT_TITLE_TYPES = (
    "^(original (research )?(article|paper)|research (article|paper)|review( article)?|"
    "art[i\u00ed]culo (original|de (investigaci[o\u00f3]n|revisi[o\u00f3]n))|artigo (original|de revis[a\u00e3]o)|"
    "editorial|short communication|case report|letter|commentary|ensayo|ensaio)$"
)
_NOT_TITLE_CAPTION = (
    "^(table|tabla|tabel|tabela|tableau|figure|figura|fig\\.?|gr[a\u00e1]fico|chart)\\s*[0-9]"
)
_NOT_TITLE_JOURNAL = (
    "\\b(issn|e-issn|doi|vol\\.?|volume|n\u00ba|issue)\\b|^(https?://|www\\.)|^[0-9]"
)
_NOT_TITLE_START = (
    "^(type of (the )?paper|original (research )?(article|paper)|research (article|paper)|"
    "short communication|case report|art[i\u00ed]culo original|artigo original)\\b"
)


def _blk_not_title(text: str) -> bool:
    """Port of ``.blk_not_title()``: a section's name, an article type, a caption or a
    line of the journal's details, which cannot be an article's title."""
    t = _tei_squish(str(gsub("[[:punct:]]+$", "", text))).lower()
    if _blk_heading_kind(t) is not None:
        return True
    type_start = len(t) < 60 and bool(grepl(_NOT_TITLE_START, t))
    return bool(
        grepl(_NOT_TITLE_SECTIONS, t)
        or grepl(_NOT_TITLE_TYPES, t)
        or type_start
        or grepl(_NOT_TITLE_CAPTION, t)
        or grepl(_NOT_TITLE_JOURNAL, t)
    )


# A paragraph that starts with a part's name: "Abstract: ...", "Keywords: ..."
_BLK_LEAD = "^\\s*(<[^>]+>)*\\s*(%s)\\s*(</[^>]+>)*\\s*[:.\u2014\u2013-]\\s*"


def _has_year(x: str) -> bool:
    return bool(grepl("(^|[^0-9])(1[6-9]|20)[0-9]{2}([^0-9]|$)", _blk_plain(x)))


def _subdivided(blocks: Sequence[Block], j: int, kind: str, got: bool, in_sub: bool) -> bool:
    """A reference list divided under subheadings ("Journals", "Books"): no entry
    stands under the list's own heading, and most paragraphs under the next heading
    have a year."""
    if kind != "references" or (got and not in_sub):
        return False
    if _blk_heading_kind(blocks[j]["text"]) is not None:
        return False
    k = j + 1
    under: list[str] = []
    while k < len(blocks) and blocks[k]["type"] != "h":
        if blocks[k]["type"] in ("p", "ref"):
            under.append(blocks[k]["text"])
        if blocks[k]["type"] == "list":
            under.extend(blocks[k]["items"])
        k += 1
    return bool(under) and sum(_has_year(u) for u in under) / len(under) >= 0.5


def _split_keywords(x: str) -> list[str]:
    return [str(trimws(k)) for k in strsplit(x, "[;,\u00b7]")]


def _jats_from_blocks(blocks: Sequence[Block], meta: Mapping[str, Any] | None = None) -> str:
    """Port of ``.jats_from_blocks()``: blocks and metadata written as a JATS article.

    *meta*: ``title`` (or ``title_markup``), ``subtitle``, ``authors`` (dicts with
    ``given``, ``family``, ``literal``, ``email``, ``orcid``, ``affs``), ``abstract``
    (paragraphs as markup), ``keywords``, ``doi``, ``journal``, ``issn``, ``publisher``,
    ``volume``, ``issue``, ``fpage``, ``lpage``, ``date`` (ISO 8601), ``language``,
    ``license_url``, ``article_type``, ``refs`` (references as markup), ``extra_refs``
    (``<ref>`` elements already built), ``extra_meta`` (XML for ``<article-meta>``) and
    ``version`` (the format, for the producer's version).
    """
    meta = dict(meta or {})
    esc = _tei_esc
    wrap = _xml_wrap

    def get(x: str) -> str:
        v = meta.get(x)
        if isinstance(v, list | tuple):
            v = v[0] if v else None
        return "" if v is None else str(v)

    abstract: list[str] = list(meta.get("abstract") or [])
    keywords: list[str] = list(meta.get("keywords") or [])
    refs: list[str] = list(meta.get("refs") or [])
    notes: list[str] = []
    title = meta["title_markup"] if meta.get("title_markup") is not None else esc(get("title"))

    def is_part(x: str) -> bool:
        return len(_blk_plain(x)) < 60 and _blk_heading_kind(x) is not None

    # a paragraph that is only a part's name is that part's heading
    blocks = [
        _blk_h(b["text"], 1) if b["type"] == "p" and is_part(b["text"]) else b for b in blocks
    ]
    # also when it is an item of a list ("6. References"): the list is divided there
    divided: list[Block] = []
    for b in blocks:
        items = list(b["items"]) if b["type"] == "list" else []
        part = [is_part(x) for x in items]
        if not any(part):
            divided.append(b)
            continue
        run = []
        c = 0
        for p in part:
            c += p
            run.append(c)
        for r in dict.fromkeys(run):
            these = [x for x, k in zip(items, run, strict=True) if k == r]
            if r > 0:
                divided.append(_blk_h(these[0], 1))
                these = these[1:]
            if these:
                divided.append(dict(b, items=these))
    blocks = divided

    def table_refs(b: Block) -> list[str]:
        rows = []
        for r in b["rows"]:
            r = list(r)
            if len(r) > 1 and grepl("^[[(]?[0-9]{0,3}[])]?[.]?$", str(trimws(_blk_plain(r[0])))):
                r = r[1:]
            rows.append(_tei_squish(" ".join(r)))
        rows = [r for r in rows if _blk_plain(r)]
        if rows and sum(_has_year(r) for r in rows) / len(rows) >= 0.5:
            return rows
        return []

    # the abstract, keywords and references, by their headings ----
    keep = [True] * len(blocks)
    entries: list[list[str]] = [[] for _ in range(len(blocks))]
    ab_rx = _BLK_LEAD % "abstract|summary|resumen|resumo|r\u00e9sum\u00e9|resume"
    kw_rx = (
        _BLK_LEAD
        % "key ?words|keywords|palabras clave|palavras[- ]chave|mots[- ]cl\u00e9s|descriptores|descritores"
    )
    i = 0
    n = len(blocks)
    while i < n:
        b = blocks[i]
        kind = _blk_heading_kind(b["text"]) if b["type"] == "h" else None
        if kind is not None:
            j = i + 1
            got: list[str] = []
            taken = [i]
            in_sub = False

            while j < n:
                bj = blocks[j]
                # an abstract ends at the next heading of any level
                if bj["type"] == "h" and (kind == "abstract" or bj["level"] <= b["level"]):
                    if not _subdivided(blocks, j, kind, bool(got), in_sub):
                        break
                    in_sub = True
                    taken.append(j)
                    j += 1
                    continue
                if bj["type"] in ("p", "ref"):
                    more = [bj["text"]]
                elif bj["type"] == "list":
                    more = list(bj["items"])
                elif bj["type"] == "table" and kind == "references":
                    more = table_refs(bj)
                else:
                    more = []
                got.extend(more)
                entries[j] = more
                # what is not an entry (a figure or table after the list) stays in the paper
                if more or kind != "references" or bj["type"] == "h":
                    taken.append(j)
                j += 1
            if kind == "references" and j > i + 1:
                # the list ends at its last entry that looks like a reference: what
                # follows it under the heading (figure captions, a table, the
                # authors' statements) is not a reference and stays in the paper.
                # With a citation manager's references (`extra_refs`) and no such
                # entry, nothing under the heading is a list: the manager's list
                # was taken out of the body, and what is left is other text
                under = list(range(i + 1, j))
                end = _blk_reference_list_end([entries[u] for u in under])
                if end > 0 or bool(meta.get("extra_refs")):
                    last = under[end - 1] if end > 0 else i
                    got = [x for u in under if u <= last for x in entries[u]]
                    taken = [k for k in taken if k <= last]
            if kind == "abstract" and not abstract and got:
                abstract = got
                for k in range(i, j):
                    keep[k] = False
            elif kind == "abstract" and abstract:
                pass  # a second abstract (another language) stays in the text
            elif kind == "keywords" and got:
                if not keywords:
                    keywords = _split_keywords(_blk_plain("; ".join(got)))
                for k in range(i, j):
                    keep[k] = False
            elif kind == "references":
                refs.extend(got)
                for k in taken:
                    keep[k] = False
                # a footnote placed after the list is still a footnote
                for k in range(i, j):
                    if k not in taken and blocks[k]["type"] == "note":
                        notes.append(
                            f"<fn>{wrap('label', blocks[k].get('label') or '')}<p>{blocks[k]['text']}</p></fn>"
                        )
                        keep[k] = False
            i = j
            continue
        if b["type"] == "p":
            plain = b["text"]
            if not abstract and grepl(ab_rx, plain, ignore_case=True, perl=True):
                # as plain text: the part's name can open formatting that closes after the text
                abstract = [
                    esc(_blk_plain(str(sub(ab_rx, "", plain, ignore_case=True, perl=True))))
                ]
                keep[i] = False
            elif grepl(kw_rx, plain, ignore_case=True, perl=True):
                if not keywords:
                    keywords = _split_keywords(
                        _blk_plain(str(sub(kw_rx, "", plain, ignore_case=True, perl=True)))
                    )
                keep[i] = False
        if b["type"] == "ref":
            refs.append(b["text"])
            keep[i] = False
        if b["type"] == "note":
            notes.append(f"<fn>{wrap('label', b.get('label') or '')}<p>{b['text']}</p></fn>")
            keep[i] = False
        i += 1
    blocks = [b for b, k in zip(blocks, keep, strict=True) if k]
    keywords = [k for k in keywords if k]
    # the title, when the format names none: the first heading or short
    # paragraph among the first blocks that is not a section's name, an article
    # type, a caption or a line of the journal's details
    if sum(ch.isalpha() for ch in _blk_plain(title)) < 3:
        title = ""
    if not title:
        for k in range(min(5, len(blocks))):
            b = blocks[k]
            if b["type"] not in ("h", "p"):
                continue
            t = _blk_plain(b["text"])
            if 15 <= len(t) <= 300 and not _blk_not_title(t):
                title = b["text"]
                blocks = blocks[:k] + blocks[k + 1 :]
                break

    # the body: headings open sections, nested by level ----
    out: list[str] = []
    open_: list[int] = []

    def close_to(level: float) -> None:
        while open_ and open_[-1] >= level:
            out.append("</sec>")
            open_.pop()

    def cells(tag: str, xs: Sequence[str]) -> str:
        # paste0("<td>", character(0), "</td>", collapse = "") is "<td></td>"
        return "".join(f"<{tag}>{x}</{tag}>" for x in xs) if xs else f"<{tag}></{tag}>"

    for b in blocks:
        t = b["type"]
        if t == "h":
            close_to(b["level"])
            open_.append(b["level"])
            piece = f"<sec><title>{b['text']}</title>"
        elif t == "p":
            piece = f"<p>{b['text']}</p>" if _blk_plain(b["text"]) else ""
        elif t == "list":
            items = b["items"] or [""]
            lt = "order" if b.get("ordered") is True else "bullet"
            piece = (
                f'<list list-type="{lt}">'
                + "".join(f"<list-item><p>{x}</p></list-item>" for x in items)
                + "</list>"
            )
        elif t == "table":
            rows = [cells("th" if k < b["head_rows"] else "td", r) for k, r in enumerate(b["rows"])]
            cap = _blk_plain(b["caption"])
            lab = regextract(
                "^(table|tabla|tabela|tableau|tabelle|tabel)\\s*[0-9]+", cap, ignore_case=True
            )
            piece = (
                "<table-wrap>"
                + (wrap("label", lab) if lab is not None else "")
                + (f"<caption><p>{b['caption']}</p></caption>" if b["caption"] else "")
                + "<table>"
                + "".join(f"<tr>{r}</tr>" for r in rows)
                + "</table></table-wrap>"
            )
        elif t == "fig":
            cap = _blk_plain(b["caption"])
            lab = regextract(
                "^(fig(ure)?|figura|abbildung|figuur)\\.?\\s*[0-9]+", cap, ignore_case=True
            )
            piece = (
                "<fig>"
                + (wrap("label", lab) if lab is not None else "")
                + f"<caption><p>{b['caption']}</p></caption></fig>"
            )
        else:
            piece = ""
        out.append(piece)
    close_to(float("-inf"))

    # references: a DOI or web address in a reference is its link ----
    ref_xml = []
    for k, ref in enumerate(refs, 1):
        if "<ext-link" not in ref:
            ref = str(
                gsub(
                    '((https?://(dx\\.)?doi\\.org/)?\\b10\\.[0-9]{4,9}/[^[:space:]<>"]+[^[:space:]<>".,;)])',
                    '<ext-link href="\\1">\\1</ext-link>',
                    ref,
                    perl=True,
                )
            )
        ref_xml.append(f'<ref id="r{k}"><mixed-citation>{ref}</mixed-citation></ref>')
    # references already built from a citation manager's structured fields
    ref_xml.extend(str(x) for x in (meta.get("extra_refs") or []))

    # front matter ----
    authors = list(meta.get("authors") or [])
    aff_all: list[str] = []
    for a in authors:
        for x in a.get("affs") or []:
            if x and x not in aff_all:
                aff_all.append(x)
    contribs = []
    for a in authors:

        def g(x: str, a: Mapping[str, Any] = a) -> str:
            v = a.get(x)
            if isinstance(v, list | tuple):
                v = v[0] if v else None
            return "" if v is None else str(v)

        if g("family"):
            name = f"<name>{wrap('surname', g('family'))}{wrap('given-names', g('given'))}</name>"
        elif g("literal"):
            # a name written as one string: its last word is the family name
            parts = _tei_squish(g("literal")).split(" ")
            name = f"<name>{wrap('surname', parts[-1])}{wrap('given-names', ' '.join(parts[:-1]))}</name>"
        else:
            continue
        rid = [aff_all.index(x) + 1 for x in (a.get("affs") or []) if x in aff_all]
        orcid = (
            wrap("contrib-id", g("orcid")).replace(
                "<contrib-id>", '<contrib-id contrib-id-type="orcid">', 1
            )
            if g("orcid")
            else ""
        )
        contribs.append(
            '<contrib contrib-type="author">'
            + orcid
            + name
            + wrap("email", g("email"))
            + "".join(f'<xref ref-type="aff" rid="aff{r}"/>' for r in rid)
            + "</contrib>"
        )
    affs = "".join(f'<aff id="aff{k}">{esc(x)}</aff>' for k, x in enumerate(aff_all, 1))
    date = get("date")
    pub_date = ""
    if grepl("^[0-9]{4}", date):
        ymd = date[:10].split("-")
        pub_date = (
            '<pub-date pub-type="epub">'
            + (wrap("day", ymd[2]) if len(ymd) >= 3 else "")
            + (wrap("month", ymd[1]) if len(ymd) >= 2 else "")
            + f"<year>{ymd[0]}</year></pub-date>"
        )
    doi = get("doi")
    front = (
        "<front><journal-meta><journal-title-group>"
        + wrap("journal-title", get("journal"))
        + "</journal-title-group>"
        + (f'<issn pub-type="epub">{esc(get("issn"))}</issn>' if get("issn") else "")
        + "<publisher>"
        + wrap("publisher-name", get("publisher"))
        + "</publisher></journal-meta><article-meta>"
        + (
            '<article-id pub-id-type="doi">'
            + esc(str(sub("^(https?://(dx\\.)?doi\\.org/|doi:\\s*)", "", doi, ignore_case=True)))
            + "</article-id>"
            if doi
            else ""
        )
        + f"<title-group><article-title>{title}</article-title>{wrap('subtitle', get('subtitle'))}</title-group>"
        + "<contrib-group>"
        + "".join(contribs)
        + "</contrib-group>"
        + affs
        + pub_date
        + wrap("volume", get("volume"))
        + wrap("issue", get("issue"))
        + wrap("fpage", get("fpage"))
        + wrap("lpage", get("lpage"))
        + (
            f'<permissions><license href="{_tei_attr(get("license_url"))}"/></permissions>'
            if get("license_url")
            else ""
        )
        + (
            "<abstract>" + "".join(f"<p>{x}</p>" for x in abstract) + "</abstract>"
            if abstract
            else ""
        )
        + (
            "<kwd-group>" + "".join(f"<kwd>{esc(k)}</kwd>" for k in keywords) + "</kwd-group>"
            if keywords
            else ""
        )
        + str(meta.get("extra_meta") or "")
        + "</article-meta></front>"
    )
    lang = f' xml:lang="{_tei_attr(get("language"))}"' if get("language") else ""
    atype = f' article-type="{_tei_attr(get("article_type"))}"' if get("article_type") else ""
    return (
        f'<article dtd-version="{_tei_attr(get("version"))}"{lang}{atype}>'
        + front
        + "<body>"
        + "".join(out)
        + "</body><back>"
        + ("<fn-group>" + "".join(notes) + "</fn-group>" if notes else "")
        + "<ref-list>"
        + "".join(ref_xml)
        + "</ref-list></back></article>"
    )


def _blocks_to_bibr12(
    xml_path: str | os.PathLike[str],
    blocks: Sequence[Block],
    meta: Mapping[str, Any],
    producer: str,
    input_format: str = "xml",
) -> Paper:
    """Port of ``.blocks_to_bibr12()``: blocks and metadata read as a paper (via JATS)."""
    from lxml import etree

    from metacheck.io.jats import _jats_to_bibr12

    jats = _jats_from_blocks(blocks, meta)
    parser = etree.XMLParser(huge_tree=True, resolve_entities=False)
    # the XML is metacheck's own, built from the file's text: when it is not
    # well formed, the fault is metacheck's, which the parser's message alone
    # does not say (#831)
    try:
        xml = etree.ElementTree(etree.fromstring(jats.encode("utf-8"), parser))
    except etree.XMLSyntaxError as exc:
        raise ValueError(
            f"metacheck turned the file's text into XML that is not well formed ({exc}). "
            "This is a fault in metacheck, not in the file: "
            "please report it at https://github.com/scienceverse/metacheck/issues"
        ) from exc
    return _jats_to_bibr12(xml_path, xml=xml, input_format=input_format, producer=producer)


HrefFn = Callable[[Any], "str | None"]
