"""Grobid TEI XML import (port of ``R/import-grobid.R``).

``grobid_to_bibr()`` turns a Grobid TEI XML file into a paper object as
metacheck does: the same sentence splitting (ICU sentence boundaries, as
``tidytext::unnest_sentences()`` finds them through stringi), the same text,
section and paragraph ids, header handling, table/figure/footnote rows,
bibliography parsing, cross-references, URL clean-up and equation table.
Where metacheck gets it wrong, pytacheck does not (docs/UPSTREAM_ISSUES.md
U16, U17, U28): numbers before a tag are not glued to the word before them,
nested divisions do not repeat paragraphs, back matter outside an inner
division is kept, each reference gets its own raw text (with its DOI joined
where the PDF broke it), a page range may lack an end, tables without rows,
references without text rows and URLs without a target or link text do not
fail the paper, a URL's href is printed only where its link is, the paper's
DOI comes from the header, and figure/table rows are made for figure/table
sections only. ``convert_grobid()`` is the HTTP client for a Grobid server.

The TEI is parsed with lxml, which wraps the same libxml2 as R's xml2, so
node serialisation (the ``formatted`` column, table HTML) and HTML-to-text
conversion agree byte for byte (see :mod:`metacheck.io.xml`).

Everything works on plain Python lists; DataFrames are only built for the
final paper tables.
"""

from __future__ import annotations

import functools
import itertools
import math
import os
import tempfile
import warnings
from collections.abc import Sequence
from os import PathLike
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

import pandas as pd
import regex

from metacheck._r.base import as_character as r_as_character
from metacheck._r.base import plural
from metacheck._r.regex import grepl, gsub, regextract, regextract_all, sub
from metacheck._save_path import NO_SAVE_PATH, require_save_path
from metacheck.io.xml import (
    _xml_find1_text,
    _xml_find_text,
    as_character,
    html_text,
    read_html,
    read_xml,
    xml_attr,
    xml_find_all,
    xml_find_first,
    xml_text,
)
from metacheck.log import logger
from metacheck.papers.model import Paper, PaperList, is_paper
from metacheck.papers.schema import coerce_column, table_columns

__all__ = ["convert_grobid", "grobid_to_bibr"]

PathLikeStr = str | PathLike[str]


# ---------------------------------------------------------------------------
# small R helpers
# ---------------------------------------------------------------------------


def _na(x: Any) -> bool:
    if x is None or x is pd.NA:
        return True
    return isinstance(x, float) and math.isnan(x)


def _paste(*parts: Any) -> str:
    """``paste(...)`` of scalars (``NA`` becomes ``"NA"``)."""
    return " ".join("NA" if _na(p) else str(p) for p in parts)


def _as_numeric(x: Any) -> float:
    """``as.numeric()`` of one string (``NaN`` for ``NA`` / unparsable)."""
    if _na(x):
        return math.nan
    value = coerce_column(pd.Series([x], dtype=object), "number").iloc[0]
    return float(value)


def _r_max(values: Sequence[Any]) -> float:
    """``max(c(0, x))``: ``NA`` if any value is ``NA``."""
    out = 0.0
    for v in values:
        if _na(v):
            return math.nan
        out = max(out, float(v))
    return out


def _column(values: Sequence[Any], dtype: str | type) -> pd.Series:
    vals = list(values)
    if dtype == "string":
        return pd.Series([None if _na(v) else str(v) for v in vals], dtype="string")
    if dtype == "Int64":
        return pd.Series(
            [None if _na(v) or math.isinf(float(v)) else int(v) for v in vals], dtype="Int64"
        )
    if dtype == "float64":
        return pd.Series([math.nan if _na(v) else float(v) for v in vals], dtype="float64")
    if dtype == "boolean":
        return pd.Series([None if _na(v) else bool(v) for v in vals], dtype="boolean")
    return pd.Series(vals, dtype=object)


# ---------------------------------------------------------------------------
# ICU sentence boundaries (tokenizers::tokenize_sentences)
# ---------------------------------------------------------------------------

# UAX #29 Sentence_Break classes; ICU's default sentence break iterator (used
# by stringi::stri_split_boundaries(type = "sentence")) implements these rules.
_SB_CLASSES = (
    "CR",
    "LF",
    "Extend",
    "Sep",
    "Format",
    "Sp",
    "Lower",
    "Upper",
    "OLetter",
    "Numeric",
    "ATerm",
    "SContinue",
    "STerm",
    "Close",
)
_SB_RX = regex.compile("|".join(f"(?P<{c}>\\p{{SentenceBreak={c}}})" for c in _SB_CLASSES))
_SB_TERM_RX = regex.compile(r"[\p{SentenceBreak=ATerm}\p{SentenceBreak=STerm}]")
_WHITESPACE_RX = regex.compile(r"\p{White_Space}")
_EF = frozenset(("Extend", "Format"))
_PARASEP = frozenset(("Sep", "CR", "LF"))
_SB8_STOP = frozenset(("OLetter", "Upper", "Lower", "Sep", "CR", "LF", "ATerm", "STerm"))
_SB8A_NEXT = frozenset(("SContinue", "STerm", "ATerm"))


@functools.lru_cache(maxsize=65536)
def _sb(ch: str) -> str:
    m = _SB_RX.match(ch)
    return m.lastgroup if m and m.lastgroup else "Other"


def _sentence_breaks(s: str) -> list[int]:
    """Break positions of UAX #29 rules SB5-SB11 (interior positions only).

    Breaks can only follow a terminator sequence ``SATerm Close* Sp*``
    (``Extend``/``Format`` characters absorbed, SB5); SB6-SB8a then veto
    some of them. Checked against stringi/ICU on the fixtures and fuzzing.
    """
    n = len(s)
    out: list[int] = []
    for m in _SB_TERM_RX.finditer(s):
        t = m.start()
        aterm = _sb(s[t]) == "ATerm"
        i = t + 1
        while i < n and _sb(s[i]) in _EF:
            i += 1
        if i >= n:
            continue
        nxt = _sb(s[i])
        if aterm:
            if nxt == "Numeric":  # SB6
                continue
            if nxt == "Upper":  # SB7
                j = t - 1
                while j >= 0 and _sb(s[j]) in _EF:
                    j -= 1
                if j >= 0 and _sb(s[j]) in ("Upper", "Lower"):
                    continue
        while i < n and _sb(s[i]) == "Close":  # SB9
            i += 1
            while i < n and _sb(s[i]) in _EF:
                i += 1
        while i < n and _sb(s[i]) == "Sp":  # SB10
            i += 1
            while i < n and _sb(s[i]) in _EF:
                i += 1
        if i < n and _sb(s[i]) in _PARASEP:  # SB11: break after a paragraph separator
            i += 2 if s[i] == "\r" and i + 1 < n and s[i + 1] == "\n" else 1
        if i >= n:
            continue
        if aterm:  # SB8
            j = i
            while j < n and _sb(s[j]) not in _SB8_STOP:
                j += 1
            if j < n and _sb(s[j]) == "Lower":
                continue
        if _sb(s[i]) in _SB8A_NEXT:  # SB8a
            continue
        out.append(i)
    return out


def _tokenize_sentences(x: str | None) -> list[str | None]:
    """``tokenizers::tokenize_sentences()`` for one string.

    Whitespace characters become spaces, the text is split at ICU sentence
    boundaries and every piece is trimmed; ``""`` gives no sentences and
    ``NA`` gives ``NA``.
    """
    if x is None:
        return [None]
    # stringi removes a leading byte order mark from every input string, so
    # each of the three stringi calls drops one (replace, split, trim)
    s = _WHITESPACE_RX.sub(" ", _drop_bom(x))
    s = _drop_bom(s)
    if not s:
        return []
    cuts = [0, *_sentence_breaks(s), len(s)]
    return [_drop_bom(s[a:b]).strip(" ") for a, b in itertools.pairwise(cuts) if b > a]


def _drop_bom(s: str) -> str:
    return s[1:] if s.startswith("\ufeff") else s


# ---------------------------------------------------------------------------
# .process_full_text()
# ---------------------------------------------------------------------------

_REF_KEY_RX = r"\{\{ref[0-9]+-[0-9]+\}\}"
_REF_RX = rf"<ref[^>]*/>|<ref[^>]*>(?:(?!</ref>).)*</ref>|{_REF_KEY_RX}"
_TOKEN_RX = regex.compile(r"\{\{ref(\d+)-(\d+)\}\}")
_ABBR_TAGS = r"(?:<[^<>]*>)*"


def _make_abbr_rule(
    abbr: str, before: str, start: str = r"(?<![\p{L}\p{N}.])"
) -> regex.Pattern[str]:
    return regex.compile(
        rf"{start}((?:{abbr}){_ABBR_TAGS})\.(?={_ABBR_TAGS}\s+{_ABBR_TAGS}(?:{before}))"
    )


_ABBR_STOP_RULES = (
    _make_abbr_rule(r"[Vv]s|[Ee]\.g|[Ii]\.e|[Cc]f|[Vv]iz|[Aa]pprox", r"\S"),
    _make_abbr_rule(
        r"[Ff]igs?|[Ee]qs?|[Rr]efs?|[Ee]xps?|Tabs?|[Cc]h|[Cc]haps?|"
        r"[Pp]aras?|[Nn]os?|[Nn]rs?|pp|v|[Vv]er|ca",
        r"[0-9]",
    ),
    _make_abbr_rule(
        r"[Ff]igs?|Tabs?",
        r"S[0-9]",
        r"(?<![\p{L}\p{N}.])(?<!S[0-9] )(?<!S[0-9][0-9] )",
    ),
    _make_abbr_rule(r"et al", r"[0-9]{4}|\((?:19|20)[0-9]{2}|\[[0-9]"),
    _make_abbr_rule(
        r"[Ss]\.[Dd]|[Ss]\.[Ee]|[Ss]\.[Ee]\.[Mm]|[Dd]\.[Ff]",
        r"[0-9.=\u00b1]|&[lg]t;|\([Nn]\s*=",
    ),
    _make_abbr_rule(r"[Cc]at|[Nn]o|[Ll]ot", r"#"),
    _make_abbr_rule(r"[Ww]t|[Aa]t|[Vv]ol|[Mm]ol", r"%"),
    _make_abbr_rule(r"[\p{L}\p{N}]", r"[=\u00b1]", ""),
)

_INITIAL_STOP_WORDS = (
    "The|This|These|Those|We|Our|For|In|To|However|When|Because|Thus|Therefore|"
    "While|Although|Both|Each|It|They|There|After|If|From|With|As|All|"
    "Participants|At|On|By"
)
_HIDE_INITIALS_RX = regex.compile(
    rf"(?:(?<=[\p{{L}}\p{{N}}]\s)|(?<=\b[A-Z]\.))[A-Z]\."
    rf"(?=(?:<[^<>]*>)*\s+(?:{_INITIAL_STOP_WORDS})\s)(*SKIP)(*F)|\b([A-Z])\."
)


def _hide_abbr_stops(xs: list[Any]) -> list[Any]:
    """Port of ``R/import-grobid.R::.hide_abbr_stops()``."""
    out: list[Any] = []
    for s in xs:
        if isinstance(s, str):
            for pat in _ABBR_STOP_RULES:
                s = pat.sub(r"\1{{DOT}}", s)
        out.append(s)
    return out


def _hide_initials(xs: list[Any]) -> list[Any]:
    """Port of ``R/import-grobid.R::.hide_initials()``."""
    return [_HIDE_INITIALS_RX.sub(r"\1$%", s) if isinstance(s, str) else s for s in xs]


_COLORDER = ("text", "section", "header", "div", "p", "formatted")
# a heading that names the reference list ("References", "7. REFERENCES", "R E F E R E N C E S",
# "6 | References"), without its tags and spaces: metacheck's .ref_list_header_rx (U289) with more
# names ("References cited", "Notes and references", ...) and a closing "." or ":" (U351)
_REF_LIST_HEADING = (
    r"^([0-9]+|[ivx]+)?[.:|]?(references?(list|cited|andnotes)?|notesandreferences|"
    r"(cited|listof|selected|bibliographic(al)?)references?|bibliography|"
    r"literaturecited|citedliterature|workscited)[.:]?$"
)
# headings that come after the reference list, not in it: "Appendix A", "Supplementary analyses",
# "Study 2", "Funding", "Figure captions"
_AFTER_REF_LIST_HEADING = (
    r"^([0-9]+|[ivx]+)?[.:|]?(appendi(x|ces)|annex|(online|electronic)?supp(lement|orting)|"
    r"additional(analys|material|file|result|information)|(study|experiment)[0-9]|"
    r"(figure|table)s?([0-9]|captions?|legends?|$)|(foot)?notes?$|funding|acknowledge?ments?|"
    r"(data|code|materials?)(and\w+)?availability|availabilityof|authors?.?contributions?|"
    r"(declarations?|conflicts?)of|competinginterests?|ethic|openpractices)"
)


def _series_list(s: pd.Series) -> list[Any]:
    return [None if _na(v) else v for v in s.tolist()]


def _pull_and_split(cols: dict[str, list[Any]]) -> dict[str, list[Any]]:
    """The sentence-splitting part of ``.process_full_text()``."""
    fmt: list[Any] = cols["formatted"]
    fmt = _hide_initials(fmt)  # J. Smith (put back later)
    fmt = gsub(r"\bp\.\s+(\d)", r"p$% \1", fmt)  # p. # (put back later)
    fmt = gsub("^<p>", "", fmt)
    fmt = gsub("</p>$", "", fmt)
    fmt = gsub("^<figDesc>", "", fmt)
    fmt = gsub("</figDesc>$", "", fmt)
    fmt = _hide_abbr_stops(fmt)  # vs., e.g., Fig. 2 (put back later)
    fmt = [None if f is None else sub("[\t\r\n ]+$", "", sub("^[\t\r\n ]+", "", f)) for f in fmt]

    # protect inline <ref> elements from the sentence splitter: each row replaces
    # its own refs in place with unique {{ref<i>-<j>}} tokens
    pull_refs: list[list[str]] = regextract_all(_REF_RX, fmt, perl=True)
    tokens: dict[tuple[str, str], str] = {}
    for i, refs in enumerate(pull_refs, 1):
        if not refs:
            continue
        s = fmt[i - 1]
        if s is None:
            continue
        it = iter(refs)
        j = 0

        def _repl(_m: Any, _i: int = i, _it: Any = it) -> str:
            nonlocal j
            j += 1
            url = next(_it)
            tokens[(str(_i), str(j))] = url.replace("{{DOT}}", ".")
            return f"{{{{ref{_i}-{j}}}}}"

        fmt[i - 1] = regex.sub(_REF_RX, _repl, s)

    # unnest_sentences(): one row per sentence, other columns repeated
    names = list(cols)
    out: dict[str, list[Any]] = {c: [] for c in names}
    for k, f in enumerate(fmt):
        sentences = _tokenize_sentences(f)
        for c in names:
            if c == "formatted":
                out[c].extend(
                    [s.replace("{{DOT}}", ".") if isinstance(s, str) else s for s in sentences]
                )
            else:
                out[c].extend([cols[c][k]] * len(sentences))

    # return refs
    if tokens:
        out["formatted"] = [
            f if f is None or "{{ref" not in f else _restore_refs(f, tokens)
            for f in out["formatted"]
        ]
    return out


def _restore_refs(s: str, tokens: dict[tuple[str, str], str]) -> str:
    """R's ``for (i) for (j) fmt <- sub(token_ij, ref_ij, fmt, fixed = TRUE)`` for one sentence.

    Each token's *first* occurrence is replaced, token by token in (i, j)
    order. When every token occurs once and no restored ref contains a
    token, that is one pass of a regex substitution.
    """
    found = [(m.group(1), m.group(2)) for m in _TOKEN_RX.finditer(s)]
    present = [k for k in found if k in tokens]
    if not present:
        return s
    if len(set(present)) == len(present) and not any("{{ref" in tokens[k] for k in present):

        def restore(m: regex.Match[str]) -> str:
            return tokens.get((m.group(1), m.group(2)), m.group(0))

        return _TOKEN_RX.sub(restore, s)
    for key, url in tokens.items():  # insertion order is R's (i, j) loop order
        tok = f"{{{{ref{key[0]}-{key[1]}}}}}"
        if tok in s:
            s = s.replace(tok, url, 1)
    return s


def _html_to_text(x: str | None) -> str:
    """``xml_text(read_html(paste("<p>", x, "<p>"))) |> trimws()`` (``x`` on error)."""
    src = _paste("<p>", x, "<p>")
    try:
        text = html_text(src)
    except Exception:
        return "NA" if x is None else x
    return cast(str, sub("[\t\r\n ]+$", "", sub("^[\t\r\n ]+", "", text)))


def _join_wrapped_links(text: str) -> str:
    """*text* without the line-wrap spaces Grobid leaves in DOIs and URLs (``_repair_links``)."""
    from metacheck.io.read import _repair_links

    return cast(str, _repair_links(text))


def _process_columns(cols: dict[str, list[Any]]) -> dict[str, list[Any]]:
    """``.process_full_text()`` on column lists (the non-empty branch)."""
    ft = _pull_and_split(cols)
    formatted: list[Any] = ft["formatted"]
    # GROBID's PDF-to-text extraction sometimes re-flows a PDF column/line-wrap boundary as a
    # literal space instead of removing it, splitting a URL right where it happened to wrap
    # (metacheck #411, #458, U219). The same repair now runs for every paper, however it was
    # read (see metacheck.io.read._repair_links()); here it runs before the links' own text is
    # replaced by their address below, as it always did.
    from metacheck.io.read import _repair_links

    text = _repair_links([_html_to_text(f) for f in formatted])

    # return initials and page
    formatted = gsub(r"\b([A-Z])\$%", r"\1\.", formatted)
    text = gsub(r"\b([A-Z])\$%", r"\1\.", text)
    formatted = gsub(r"\bp\$%", r"p\.", formatted)
    text = gsub(r"\bp\$%", r"p\.", text)
    ft["formatted"] = formatted
    ft["text"] = text

    # merge sentence fragments: a sentence without end punctuation followed by
    # one that does not start with a capital (backwards, so chains merge)
    n = len(text)
    ends = grepl(r"[\.\?\!\"]$", text)
    caps = grepl("^[A-Z]", text)
    merge = [x for x in range(n - 1) if not ends[x] and not caps[x + 1]]
    if merge:
        removed = [False] * n
        for x in reversed(merge):
            text[x] = _paste(text[x], text[x + 1])
            formatted[x] = _paste(formatted[x], formatted[x + 1])
            removed[x + 1] = True
        ft = {c: [v for v, r in zip(vals, removed, strict=True) if not r] for c, vals in ft.items()}
        text, formatted = ft["text"], ft["formatted"]

    # remove redundant formatted
    ft["formatted"] = [
        None if f is not None and t is not None and f == t else f
        for f, t in zip(formatted, text, strict=True)
    ]
    return ft


def _classify(ft: dict[str, list[Any]]) -> dict[str, list[Any]]:
    """The header classification part of ``.process_full_text()``."""
    n = len(ft["text"])
    section_in = ft["section"]
    back = [not _na(s) for s in section_in]
    headers = ft["header"]
    nospace = gsub(r"\s", "", headers)

    def match(pattern: str) -> list[bool]:
        return cast("list[bool]", grepl(pattern, nospace, ignore_case=True))

    abstract = match("abstract")
    intro = match("intro")
    method = match("method|material")
    results = match("result")
    discussion = match("discuss")
    # the whole heading has to name the list: "Leadership style preferences" and "Reference
    # group" were taken for it, and so was every section after them without a type (U289)
    bare = gsub(r"<[^>]+>|\s", "", headers)
    references = cast("list[bool]", grepl(_REF_LIST_HEADING, bare, ignore_case=True))
    section: list[Any] = [None] * n
    for label, hits in (
        ("abstract", abstract),
        ("intro", intro),
        ("method", method),
        ("discussion", discussion),
        ("results", results),
        ("references", references),
    ):
        for k in range(n):
            if hits[k]:
                section[k] = label
    for k in range(n):
        # the heading of the reference list keeps its type when Grobid found no reference list
        # and put its lines in a back section of another type
        if back[k] and not references[k]:
            s = section_in[k]
            section[k] = s if isinstance(s, str) else r_as_character(s)

    # beginning sections after abstract with no header labelled intro
    non_blanks = [k for k in range(n) if section[k] is not None and section[k] != "abstract"]
    if non_blanks:
        for k in range(non_blanks[0]):
            if not abstract[k]:
                section[k] = "intro"

    # unlabelled sections in the first paragraph that start with Figure/Table
    div = ft["div"]
    p = ft["p"]
    text = ft["text"]
    no_header = [None if h is None else h[:4] == "[div" for h in headers]
    for label, pattern in (("figure", r"^Figure\s*\d+"), ("table", r"^Table\s*\d+")):
        hits = grepl(pattern, text)
        # every div with a qualifying sentence (metacheck matches against a
        # one-column tibble, which only works when exactly one sentence
        # qualifies; U17)
        targets = {
            r_as_character(div[k])
            for k in range(n)
            if not _na(p[k]) and p[k] == 1 and no_header[k] and hits[k] and not _na(div[k])
        }
        for k in range(n):
            if not _na(div[k]) and r_as_character(div[k]) in targets:
                section[k] = label

    # assume sections are the same class as previous if unclassified; an appendix after the
    # reference list is not a part of the list (metacheck reads it as one)
    after_refs = cast("list[bool]", grepl(_AFTER_REF_LIST_HEADING, bare, ignore_case=True))
    for i in range(1, n):
        if abstract[i] or abstract[i - 1] or section[i] is not None:
            continue
        if not (after_refs[i] and section[i - 1] == "references"):
            section[i] = section[i - 1]

    ft = dict(ft)
    ft["section"] = section
    blank_divs = grepl(r"\[div-\d+\]", text)
    keep = [k for k in range(n) if not blank_divs[k]]
    return {c: [ft[c][k] for k in keep] for c in _COLORDER}


def _process_full_text_columns(cols: dict[str, list[Any]] | None) -> dict[str, list[Any]]:
    if cols is not None and len(cols.get("formatted", [])) > 0:
        ft = _process_columns(cols)
    else:
        ft = {c: [] for c in ("header", "text", "formatted", "section", "div", "p")}
    return _classify(ft)


def _process_full_text(full_text: pd.DataFrame | None) -> pd.DataFrame:
    """Port of ``R/import-grobid.R::.process_full_text()``.

    Splits the ``formatted`` column (TEI paragraphs) into sentences, derives
    the plain ``text``, merges sentence fragments, classifies sections from
    their headers and drops placeholder rows. Returns a table with the
    columns ``text, section, header, div, p, formatted``.
    """
    cols = None
    dtypes: dict[str, Any] = {}
    if full_text is not None and len(full_text) > 0:
        missing = [c for c in _COLORDER if c not in full_text.columns and c != "text"]
        if missing:
            raise KeyError(f"Can't subset columns that don't exist: {missing}")
        cols = {c: _series_list(full_text[c]) for c in full_text.columns}
        dtypes = {c: full_text[c].dtype for c in ("div", "p")}
    ft = _process_full_text_columns(cols)

    def num(values: list[Any], dtype: Any) -> pd.Series:
        if dtype is not None and pd.api.types.is_integer_dtype(dtype):
            return _column(values, "Int64")
        return _column(values, "float64")

    return pd.DataFrame(
        {
            "text": _column(ft["text"], "string"),
            "section": _column(ft["section"], "string"),
            "header": _column(ft["header"], "string"),
            "div": num(ft["div"], dtypes.get("div")),
            "p": num(ft["p"], dtypes.get("p", "Int64")),
            "formatted": _column(ft["formatted"], "string"),
        }
    )


# ---------------------------------------------------------------------------
# .tei_text()
# ---------------------------------------------------------------------------


def _nearest_div(node: Any) -> Any:
    for a in node.iterancestors():
        if a.tag == "div":
            return a
    return None


def _own(nodes: Sequence[Any], div: Any) -> list[Any]:
    """The *nodes* whose nearest enclosing ``<div>`` is *div*."""
    return [n for n in nodes if _nearest_div(n) is div]


def _tei_text_columns(xml: Any) -> dict[str, list[Any]]:
    header: list[Any] = []
    formatted: list[Any] = []
    div: list[Any] = []
    section: list[Any] = []

    def add(h: Any, f: Sequence[Any], d: Any, s: Any) -> None:
        header.extend([h] * len(f))
        formatted.extend(f)
        div.extend([d] * len(f))
        section.extend([s] * len(f))

    ## abstract
    add("Abstract", as_character(xml_find_all(xml, ".//abstract //p")), 0.0, "abstract")

    ## body: the divs of the body text (a div in a caption or a note, as Grobid's
    ## sentence segmentation writes them, is read with it)
    divs = [
        d
        for d in xml_find_all(xml, "//text //body //div")
        if not any(a.tag in ("figDesc", "note") for a in d.iterancestors())
    ]
    for i, d in enumerate(divs, 1):
        # a div's own head and paragraphs, not those of a div nested in it
        # (metacheck repeats a nested div's paragraphs in the outer div; U17)
        heads = _own(xml_find_all(d, ".//head"), d)
        h = as_character(heads[0]) if heads else f"[div-{i:02d}]"
        ps = _own(xml_find_all(d, ".//p"), d)
        add(h, as_character(ps) if ps else [h], float(i), None)

    ## back matter
    back = xml_find_all(xml, "//back //div")
    types: list[str] = []
    for t in xml_attr(back, "type"):
        if t is not None and t != "references" and t not in types:
            types.append(t)
    back_rows: list[tuple[Any, int, Any, str]] | None = None
    read: set[Any] = set()  # a typed div inside another is read once, with the outer one
    for t in types:
        # the divs inside a typed div, and the typed div itself when it holds
        # paragraphs of its own (metacheck drops those; U17)
        typed = f"//back //div[@type='{t}']"
        bdivs = [
            d
            for d in xml_find_all(xml, f"{typed} | {typed} //div")
            if d not in read and (d.get("type") != t or _own(xml_find_all(d, ".//p"), d))
        ]
        read.update(bdivs)
        if not bdivs:
            continue
        back_rows = back_rows or []
        for d in bdivs:
            heads = _own(xml_find_all(d, ".//head"), d)
            h = as_character(heads[0]) if heads else None
            for k, node in enumerate(_own(xml_find_all(d, ".//p"), d), 1):
                back_rows.append((h, k, as_character(node), t))
    if back_rows is not None:
        # number the back-matter divs after the body divs (one per first <p>)
        cur: float | None = None
        nxt = float(len(divs) + 1)
        for h, k, f, t in back_rows:
            if k == 1:
                cur = nxt
                nxt += 1
            add(h, [f], cur, t)

    # Figures, tables and footnotes are not read here: .grobid_to_bibr12(), the only caller,
    # takes them out of the document first and reads them itself.
    keep = [k for k, f in enumerate(formatted) if f is not None]
    return {
        "header": [header[k] for k in keep],
        "formatted": [formatted[k] for k in keep],
        "div": [div[k] for k in keep],
        "section": [section[k] for k in keep],
        # number the paragraphs
        "p": list(range(1, len(keep) + 1)),
    }


def _tei_text_table(xml: Any) -> dict[str, list[Any]]:
    """``.tei_text()`` as column lists (before building the data frame)."""
    ft = _process_full_text_columns(_tei_text_columns(xml))
    n = len(ft["text"])
    return {
        "text": ft["text"],
        "text_id": list(range(1, n + 1)),
        "paragraph_id": ft["p"],
        "section_id": ft["div"],
        "page_number": [None] * n,
        "header": ft["header"],
        "section_type": ft["section"],
        "formatted": ft["formatted"],
    }


def _tei_text(xml: Any) -> pd.DataFrame:
    """Port of ``R/import-grobid.R::.tei_text()``: the full text table of a TEI document.

    One row per sentence, with columns ``text, text_id, paragraph_id,
    section_id, page_number, header, section_type, formatted``.
    """
    ft = _tei_text_table(xml)
    return pd.DataFrame(
        {
            "text": _column(ft["text"], "string"),
            "text_id": _column(ft["text_id"], "Int64"),
            "paragraph_id": _column(ft["paragraph_id"], "Int64"),
            "section_id": _column(ft["section_id"], "float64"),
            "page_number": _column(ft["page_number"], "Int64"),
            "header": _column(ft["header"], "string"),
            "section_type": _column(ft["section_type"], "string"),
            "formatted": _column(ft["formatted"], "string"),
        }
    )


# ---------------------------------------------------------------------------
# authors, xrefs, urls
# ---------------------------------------------------------------------------


def _tei_authors(xml: Any, all_affiliations: bool = False) -> pd.DataFrame:
    """Port of ``R/import-grobid.R::.tei_authors()``: the author table.

    With *all_affiliations*, the column ``affiliations`` holds every affiliation of each
    author, as a list (``affiliation`` is the first one).
    """
    nodes = xml_find_all(xml, "//sourceDesc //author[persName]")
    if not nodes:
        return pd.DataFrame()
    rows = []
    for i, a in enumerate(nodes, 1):
        rows.append(
            (
                i,
                _xml_find1_text(a, ".//forename"),
                _xml_find1_text(a, ".//surname"),
                _xml_find1_text(a, ".//affiliation"),
                _xml_find1_text(a, ".//email"),
                xml_attr(a, "role") == "corresp",
                _xml_find1_text(a, ".//idno[@type='ORCID']"),
            )
        )
    out = pd.DataFrame(
        {
            "author_id": _column([r[0] for r in rows], "Int64"),
            "given": _column([r[1] for r in rows], "string"),
            "family": _column([r[2] for r in rows], "string"),
            "affiliation": _column([r[3] for r in rows], "string"),
            "email": _column([r[4] for r in rows], "string"),
            "corresponding": _column([r[5] for r in rows], "boolean"),
            "orcid": _column([r[6] for r in rows], "string"),
            "role": pd.Series([[] for _ in rows], dtype=object),
        }
    )
    if all_affiliations:
        affs = [[a for a in _xml_find_text(n, ".//affiliation") if a] for n in nodes]
        out["affiliations"] = pd.Series(affs, dtype=object)
    return out


_REF_TAG_RX = regex.compile(r"<ref", regex.IGNORECASE)


def _html_refs(formatted: Sequence[Any], xpath: str) -> list[tuple[int, Any]]:
    """``read_html(paste0("<p>", f, "</p>")) |> xml_find_all(xpath)`` per row."""
    out: list[tuple[int, Any]] = []
    for k, f in enumerate(formatted):
        if f is None or not _REF_TAG_RX.search(f):
            continue
        root = read_html(f"<p>{f}</p>", noblanks=True)
        out.extend((k, node) for node in cast("list[Any]", root.xpath(xpath)))
    return out


def _printed_before(node: Any, contents: Any, squish: bool = False) -> int | None:
    """How often the row of *node* prints *contents* before *node* (``None`` for no contents).

    With *squish*, the text is compared with its whitespace squished (as the
    12.0 conversion prints it). Both are compared without the line-wrap spaces
    in links, as the text prints them (:func:`_join_wrapped_links`).
    """
    if contents is None or contents == "":
        return None
    before = "".join(node.xpath("preceding::text()"))
    if squish:
        before = regex.sub(r"\s+", " ", before)
    return _join_wrapped_links(before.lstrip()).count(_join_wrapped_links(contents))


# the punctuation a link text can print around a URL: "(osf.io/abc)", "osf.io/abc;"
_URL_LEAD = "([<"
_URL_TRAIL = ".,;:)]>"


def _printed_url(link_text: str, href: str) -> tuple[str, int, int] | None:
    """What to print for a link: the text and where the URL is in it (``None``: leave it).

    * A link text that prints the URL or part of it (``https:// osf.io/abc``,
      ``osf  .io/abc;``, ``osf.io``) is the href, with the punctuation around
      the link text kept (``https://osf.io/abc;``).
      A ``doi:`` link text is a URL too (``doi:10.1234/abc`` is
      ``https://doi.org/10.1234/abc``).
    * A link in words that prints the whole URL among them
      (``OSF (https://osf.io/abc)``) keeps its words, without the stray spaces
      in the URL; the href is not printed a second time.
    * Any other link in words (``the GitHub repo``, ``code``, ``OSF``: no
      ``.`` or ``/``) keeps its words, with the href printed after them.
    * A relative link that Grobid resolved against its own files
      (``file://localhost/opt/grobid/grobid-home/tmp/osf.io/abc``) is printed
      as the paper prints it, without the stray spaces (``osf.io/abc``), and
      a relative link in words is left alone.
    """
    s = regex.sub(r"\s", "", link_text)
    core = s.lstrip(_URL_LEAD)
    lead = s[: len(s) - len(core)]
    stripped = core.rstrip(_URL_TRAIL)
    trail = core[len(stripped) :]
    printed = regex.sub(r"(?i)^(https?://|doi:)", "", stripped).lower()
    url_like = printed != "" and ("." in printed or "/" in printed)
    if regex.match(r"(?i)file:", href):
        if not url_like or not href.lower().endswith(printed):
            return None
        return f"{lead}{stripped}{trail}", len(lead), len(lead) + len(stripped)
    target = regex.sub(r"(?i)^https?://", "", href).lower()
    at = target.find(printed) if url_like else -1
    if at < 0 and url_like and "%" in target:
        # the link can encode a sign that the paper prints ("%26" for "&")
        plain, printed_plain = unquote(target), unquote(printed)
        if printed_plain in plain:
            target, printed = plain, printed_plain
            at = target.find(printed)
    after = target[at + len(printed) :] if at >= 0 else ""
    if at < 0 and url_like and regex.search(r"(?<=\S)[-\u2010]\s|\u00ad", link_text):
        # PDF line breaks can insert a discretionary hyphen ("Sup- plementary", "3bil- lion"):
        # match against target treating each hyphen before whitespace as optional
        raw = link_text.lstrip(_URL_LEAD + " \t\r\n").rstrip(_URL_TRAIL + " \t\r\n")
        raw = regex.sub(r"(?i)^(?:https?\s*:\s*//|doi\s*:)\s*", "", raw)
        parts = [
            regex.sub(r"\s+", "", p) for p in regex.split(r"(?:(?<=\S)[-\u2010]\s+|\u00ad\s*)", raw)
        ]
        if any(parts):
            m = regex.search("-?".join(regex.escape(p.lower()) for p in parts), target)
            if m is not None:
                at = m.start()
                after = target[m.end() :]
    if at < 0:
        return _url_in_words(link_text, target) or (
            f"{link_text} {href}",
            len(link_text) + 1,
            len(link_text) + 1 + len(href),
        )
    # punctuation the href prints itself right after that part stays with it
    k = 0
    while k < len(trail) and k < len(after) and trail[k].lower() == after[k]:
        k += 1
    return f"{lead}{href}{trail[k:]}", len(lead), len(lead) + len(href)


def _url_in_words(link_text: str, target: str) -> tuple[str, int, int] | None:
    """*link_text* with the URL *target* (no scheme) it prints among other words, cleaned.

    ``None`` when it does not print the whole URL.
    """
    url = regex.sub(r"^www\.", "", target.rstrip("/"))
    if "." not in url and "/" not in url:
        return None
    pattern = (
        r"(?i)(?<![\w.-])(?:https?://\s*)?(?:www\.\s*)?"
        + r"\s*".join(regex.escape(c) for c in url)
        + r"/?(?![\w/-])"
    )
    m = regex.search(pattern, link_text)
    if m is None:
        return None
    printed = regex.sub(r"\s", "", m.group())
    out = link_text[: m.start()] + printed + link_text[m.end() :]
    return out, m.start(), m.start() + len(printed)


def _prints_url(link_text: str, href: str) -> bool:
    """Whether *link_text* prints (part of) the URL *href* (``osf  .io/abc``, not ``OSF``)."""
    out = _printed_url(link_text, href)
    return out is not None and out[0] != f"{link_text} {href}"


def _nth(text: str, sub_: str, n: int) -> int:
    """Where the *n*-th (0-based, non-overlapping) printing of *sub_* in *text* starts (-1: none)."""
    at = text.find(sub_)
    for _ in range(n):
        if at < 0:
            break
        at = text.find(sub_, at + len(sub_))
    return at


def _print_hrefs(
    text: Sequence[Any],
    text_ids: Sequence[Any],
    link_text: Sequence[Any],
    href: Sequence[Any],
    url_text_ids: Sequence[Any],
    occurrence: Sequence[Any] | None = None,
) -> list[Any]:
    """The text rows with each URL's (cleaned) href printed where its link is.

    See :func:`_print_hrefs_at`, which also says where each URL is printed.
    """
    return _print_hrefs_at(text, text_ids, link_text, href, url_text_ids, occurrence)[0]


def _print_hrefs_at(
    text: Sequence[Any],
    text_ids: Sequence[Any],
    link_text: Sequence[Any],
    href: Sequence[Any],
    url_text_ids: Sequence[Any],
    occurrence: Sequence[Any] | None = None,
) -> tuple[list[Any], list[str | None]]:
    """The text rows with each URL printed where its link is, and the URL each prints.

    Each link is handled in the row its ``<ref type="url">`` is in, at its own
    printing of the link text (*occurrence* counts the printings before it;
    without it, the first one after the links handled before it): see
    :func:`_printed_url` for what is printed. The second list has the URL
    printed for each link (``None`` when the text was left alone), to find it
    in the row.

    metacheck replaces every occurrence of each link text in every row by the
    href, one URL after another: a short link text (``Fig``, ``osf``) is also
    replaced inside other words, other rows (references, captions) and
    earlier replacements (``https://https://osf.io/q2.io/q2``), the words of a
    link Grobid drew around a whole sentence are lost (with the statistics in
    it), a URL without a target turns every row printing its link text into
    NA and an empty link text fails the paper (U17, U28). URLs without a
    target or link text are left alone.
    """
    out = list(text)
    shown: list[str | None] = [None] * len(href)
    row_of = {tid: k for k, tid in enumerate(text_ids) if not _na(tid)}
    links: dict[int, list[int]] = {}
    for i, tid in enumerate(url_text_ids):
        k = None if _na(tid) else row_of.get(tid)
        if k is not None and out[k] is not None:
            links.setdefault(k, []).append(i)
    for k, idx in links.items():
        # the sentence as the link texts below print it (the readers repair it before, so this
        # leaves it as it is there)
        t = _join_wrapped_links(out[k])
        pieces: list[str] = []
        pos = 0
        for i in idx:
            lt, h = link_text[i], href[i]
            if _na(lt) or not lt or _na(h) or not h:
                continue
            # as the text prints it, without the line-wrap spaces Grobid left in it
            lt = _join_wrapped_links(lt)
            n = None if occurrence is None else occurrence[i]
            at = -1 if n is None else _nth(t, lt, n)
            if at < pos:  # not where it was counted: the next printing
                at = t.find(lt, pos)
            if at < 0:
                continue
            printed = _printed_url(lt, h)
            if printed is None:
                continue
            new, start, end = printed
            pieces.append(t[pos:at])
            pieces.append(new)
            shown[i] = new[start:end]
            pos = at + len(lt)
        pieces.append(t[pos:])
        out[k] = "".join(pieces)
    return out, shown


# ---------------------------------------------------------------------------
# bibliography
# ---------------------------------------------------------------------------


def _persons(ref: Any, xpath: str) -> str:
    names = []
    for a in xml_find_all(ref, xpath):
        forename = _xml_find_text(a, ".//forename", join=" ")
        surname = _xml_find_text(a, ".//surname", join=" ")
        names.append(f"{surname}, {forename}")
    return "; ".join(names)


def _xml2bib(ref: Any) -> dict[str, Any]:
    """Port of ``R/import-grobid.R::.xml2bib()``: one ``<biblStruct>`` as a named list."""
    b: dict[str, Any] = {"bib_type": "misc"}
    b["doi"] = _xml_find1_text(ref, ".//idno[@type='DOI']")
    b["title"] = _xml_find1_text(ref, ".//title[@level='a']")
    b["authors"] = _persons(ref, ".//author //persName")
    b["editors"] = _persons(ref, ".//editor //persName")
    b["journal"] = _xml_find1_text(ref, ".//title[@level='j']")
    b["booktitle"] = _xml_find1_text(ref, ".//title[@level='m']")

    imprint = xml_find_first(ref, ".//imprint")
    b["publisher"] = _xml_find1_text(imprint, ".//publisher")
    b["year"] = _xml_find1_text(imprint, ".//date[@type='published']")
    b["volume"] = _xml_find1_text(imprint, ".//biblScope[@unit='volume']")
    b["issue"] = _xml_find1_text(imprint, ".//biblScope[@unit='issue']")
    page_unit = xml_find_first(imprint, ".//biblScope[@unit='page']")
    if page_unit is not None:
        pages = xml_text(page_unit)
        if pages == "":
            # a page range in the attributes; either end may be missing
            # (metacheck fails the whole paper then; U17)
            attrs = {
                (k.rsplit("}", 1)[-1] if k.startswith("{") else k): v
                for k, v in reversed(page_unit.attrib.items())
            }
            if "from" in attrs:
                b["first_page"] = attrs["from"]
            if "to" in attrs:
                b["last_page"] = attrs["to"]
        else:
            b["pages"] = pages
            b["first_page"] = pages

    if b["journal"] != "":
        b["bib_type"] = "article"
        b["container"] = b["journal"]
        if b.get("year") is None or b["year"] == "":
            # skip raw_reference notes, which contain DOIs ("10.1007/...") and other
            # numbers that are not publication years
            note = xml_text(xml_find_first(ref, ".//note[not(@type='raw_reference')]"))
            b["year"] = note if note else "no year"
    elif b["booktitle"] != "":
        if b.get("title") is None or b["title"] == "":
            b["bib_type"] = "book"
            b["title"] = b["booktitle"]
        else:
            b["bib_type"] = "incollection"
            b["container"] = b["booktitle"]

    for key in ("booktitle", "journal", "pages"):
        b.pop(key, None)
    return b


def _join_doi(text: str, doi: Any) -> str:
    """*text* with the spaces removed from the reference's own DOI where it prints it.

    Grobid's raw reference text keeps the line breaks of the PDF as spaces,
    also inside a DOI (``https://doi.org/10.1037/0022- 3514.91.2.295``). A
    DOI has no spaces, so where the text prints the DOI Grobid parsed for the
    reference (``<idno type="DOI">``) with spaces in it, they are removed.
    (metacheck's clean-up of numbers before a tag happened to join the part of
    a DOI on the last line of a reference; see U16.)
    """
    if not text or _na(doi) or not doi or " " not in text:
        return text
    d = str(doi)
    if (
        d.isascii()
        and text.isascii()
        and not any(c.isspace() for c in d)
        and "\t" not in text
        and "\n" not in text
        and "\r" not in text
        and "\f" not in text
        and "\v" not in text
    ):
        tl = text.lower()
        dl = d.lower()
        compact = tl.replace(" ", "")
        pos = compact.find(dl)
        if pos == -1:
            return text
        end_c = pos + len(dl) - 1
        non_space = 0
        start = -1
        end = -1
        for i, ch in enumerate(text):
            if ch != " ":
                if non_space == pos:
                    start = i
                if non_space == end_c:
                    end = i + 1
                    break
                non_space += 1
        part = text[start:end]
        if " " not in part:
            return text
        return text[:start] + part.replace(" ", "") + text[end:]
    pattern = r"\s*".join(regex.escape(c) for c in d)
    m = regex.search(pattern, text, flags=regex.IGNORECASE)
    if m is None or " " not in m.group():
        return text
    return text[: m.start()] + m.group().replace(" ", "") + text[m.end() :]


def _tei_bib_columns(xml: Any) -> dict[str, list[Any]]:
    refs = xml_find_all(xml, "//listBibl //biblStruct")
    if not refs:
        return {"bib_id": [], "bib_text": []}
    records = [_xml2bib(r) for r in refs]
    names: list[str] = []
    for r in records:
        for k in r:
            if k not in names:
                names.append(k)
    cols: dict[str, list[Any]] = {k: [r.get(k) for r in records] for k in names}

    ids = gsub("b", "", xml_attr(refs, "id"))
    cols["bib_id"] = list(coerce_column(pd.Series(ids, dtype=object), "integer"))

    # each reference's own raw text ("" without one): metacheck collects the
    # notes of all references at once, so one missing note fails the paper
    # (or, with a single note, gives its text to every reference; U17)
    raw = [_xml_find_text(r, ".//note[@type='raw_reference']")[0] for r in refs]
    raw = [sub("[\t\r\n ]+$", "", sub("^[\t\r\n ]+", "", t)) for t in gsub(r"\s+", " ", raw)]
    cols["bib_text"] = [_join_doi(t, d) for t, d in zip(raw, cols["doi"], strict=True)]

    # extract first plausible publication year from string, ignoring DOI
    # prefixes such as "10.1007/..."
    cleaned_years = gsub(r"10\.\d{3,9}/\S+", " ", cols["year"], perl=True)
    year = regextract(r"\b(1[5-9]\d{2}|20\d{2})[a-z]?\b", cleaned_years, perl=True)
    digits = gsub(r"\D", "", year)
    cols["year"] = list(coerce_column(pd.Series(digits, dtype=object), "integer"))
    cols["year_suffix"] = gsub(r"\d", "", year)
    return cols


def _tei_bib(xml: Any) -> pd.DataFrame:
    """Port of ``R/import-grobid.R::.tei_bib()``: the bibliography table."""
    return _bib_frame(_tei_bib_columns(xml))


def _bib_frame(cols: dict[str, list[Any]]) -> pd.DataFrame:
    types = dict(table_columns("bib"))
    data: dict[str, pd.Series] = {}
    for name, values in cols.items():
        typ = types.get(name, "string")
        if name == "bib_id" and not values:
            typ = "string"  # R: bib_id = character(0) when there are no refs
        dtype = {"integer": "Int64", "number": "float64", "boolean": "boolean"}.get(typ, "string")
        data[name] = _column(values, dtype)
    return pd.DataFrame(data)


# ---------------------------------------------------------------------------
# tables
# ---------------------------------------------------------------------------


def _is_data_shaped(g: list[str]) -> bool:
    nz = [c for c in g if c != ""]
    if not nz:
        return False
    is_ordinal = grepl(r"^[0-9]{1,2}\.?$", nz)
    looks_numeric = [
        a or b or c == "-"
        for a, b, c in zip(grepl("^[<>]?[-+]?[.0-9]", nz), grepl(r"^\[.*\]$", nz), nz, strict=True)
    ]
    n_non_ord = sum(not o for o in is_ordinal)
    if n_non_ord == 0:
        return False
    numeric = sum(ln and not o for ln, o in zip(looks_numeric, is_ordinal, strict=True))
    return numeric / n_non_ord >= 0.5 and sum(is_ordinal) / len(nz) < 0.5


def _tei_table_contents(tab_node: Any) -> list[list[str]] | None:
    """Port of ``R/import-grobid.R::.tei_table_contents()``.

    The rows of a Grobid ``<table>`` as ``[header, *data_rows]``: spanning
    cells (``cols``) are repeated across their columns, ragged rows padded
    with ``""``, and leading header-like rows folded into one header
    (joined with ``" / "``). ``None`` when the node is missing or empty.
    """
    if tab_node is None:
        return None
    rows = xml_find_all(tab_node, ".//row")
    if not rows:
        return None
    grids: list[list[str]] = []
    for row in rows:
        cells = xml_find_all(row, ".//cell")
        grid: list[str] = []
        for cell in cells:
            txt = gsub(r"\s+", " ", xml_text(cell, trim=True))
            span_attr = xml_attr(cell, "cols")
            span: Any = pd.NA
            if span_attr is not None:
                span = coerce_column(pd.Series([span_attr], dtype=object), "integer").iloc[0]
            n = 1 if _na(span) or int(span) < 1 else int(span)
            grid.extend([txt] * n)
        grids.append(grid)
    width = max(len(g) for g in grids)
    if width == 0:
        return None
    grids = [g + [""] * (width - len(g)) for g in grids]

    header_end = 1
    for i, g in enumerate(grids, 1):
        if _is_data_shaped(g):
            header_end = i - 1
            break
        header_end = i
    header_end = max(header_end, 1)
    if header_end == 1:
        header = grids[0]
    else:
        header = []
        for ci in range(width):
            parts = [g[ci] for g in grids[:header_end] if g[ci] != ""]
            header.append(" / ".join(parts))
    return [header, *grids[header_end:]]


# ---------------------------------------------------------------------------
# .grobid_to_bibr()
# ---------------------------------------------------------------------------


@functools.cache
def _header_text(h: Any) -> Any:
    if h is None:
        return None
    doc = read_xml(f"<p>{h}</p>")
    head = xml_find_first(doc, "//head")
    if head is None:
        return xml_text(doc)
    text = xml_text(head)
    n = xml_attr(head, "n")
    return text if n is None else f"{n} {text}"


def _count_sections(
    section_id: list[Any], header: list[Any], section_type: list[Any]
) -> list[tuple[Any, Any, Any]]:
    """Distinct ``(section_id, header, section_type)`` as ``dplyr::count()`` sorts them."""
    keys = list(dict.fromkeys(zip(section_id, header, section_type, strict=True)))

    def key(k: tuple[Any, Any, Any]) -> tuple[Any, ...]:
        sid, h, st = k
        return (
            _na(sid),
            0.0 if _na(sid) else float(sid),
            h is None,
            "" if h is None else h,
            st is None,
            "" if st is None else st,
        )

    return sorted(keys, key=key)


def _empty_eq() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "text_id": _column([], "Int64"),
            "grp_id": _column([], "Int64"),
            "lhs": _column([], "string"),
            "df": _column([], "string"),
            "comp": _column([], "string"),
            "rhs": _column([], "string"),
        }
    )


def _extract_eq(paper: Paper) -> pd.DataFrame:
    try:
        from metacheck.text.extract import extract_eq
    except ImportError:  # pragma: no cover - until metacheck.text.extract is ported
        warnings.warn(
            "metacheck.text.extract.extract_eq() is not available; the eq table is empty",
            stacklevel=3,
        )
        return _empty_eq()
    eq = extract_eq(paper)
    if eq is None:
        return _empty_eq()
    eq = eq.copy()
    if "paper_id" in eq.columns:
        del eq["paper_id"]
    return eq.reset_index(drop=True)


def _grobid_to_bibr(xml_path: PathLikeStr, schema_version: Any = None) -> Paper:
    """Port of ``R/import-grobid.R::.grobid_to_bibr()``: one TEI XML file to a paper.

    Grobid's output is read in bibr export schema 12.x form, with the same tables and columns
    as a publisher's XML (:func:`metacheck.io.grobid_bibr12._grobid_to_bibr12`).
    ``schema_version`` is ``None`` or ``"12.0"``, which mean the same.
    """
    from metacheck.io.grobid_bibr12 import _grobid_to_bibr12

    return _grobid_to_bibr12(xml_path, "12.0" if schema_version is None else schema_version)


# ---------------------------------------------------------------------------
# grobid_to_bibr()
# ---------------------------------------------------------------------------


def _list_files(path: PathLikeStr, pattern: str, recursive: bool = False) -> list[str]:
    """``list.files(path, pattern, full.names = TRUE, ignore.case = TRUE)`` (sorted).

    See :func:`metacheck.io._files.list_files`: names starting with a dot are
    skipped (and hidden directories are not searched); without *recursive*,
    directories whose name matches are listed too, as in R.
    """
    from metacheck.io._files import list_files

    return list_files(path, pattern, recursive=recursive, ignore_case=True)


def _read_tei_or_publisher_xml(xml_path: PathLikeStr, schema_version: Any) -> Paper:
    """One XML file as ``grobid_to_bibr()`` reads it: Grobid's TEI, else as ``read()`` does.

    Any XML that is not Grobid's TEI (a publisher's XML) is read as :func:`metacheck.read`
    reads it; read as Grobid TEI it gave a paper with almost no text.
    """
    from metacheck.io.read import _read_xml_fulltext, _xml_format_of

    fmt = _xml_format_of(xml_path)
    if fmt is not None and fmt != "tei":
        return _read_xml_fulltext(os.fspath(xml_path))
    return _grobid_to_bibr(xml_path, schema_version)


def grobid_to_bibr(
    xml_path: PathLikeStr | Sequence[PathLikeStr],
    save_path: PathLikeStr | None = NO_SAVE_PATH,
    crossref_lookup: bool = False,
    schema_version: str | None = "12.0",
) -> Any:
    """Port of ``R/import-grobid.R::grobid_to_bibr()``: convert Grobid TEI XML to papers.

    Parameters
    ----------
    xml_path:
        A TEI XML file, a list of them, or a directory of ``.xml`` files.
    save_path:
        Directory to save the JSON files in (there is no default folder); ``None``
        returns paper objects instead.
    crossref_lookup:
        Whether to add a ``bib_match`` table from CrossRef.
    schema_version:
        ``None`` or ``"12.0"`` (the default), which mean the same: the papers are in bibr
        export schema 12.x form and are saved as bibr 12.0 files (see
        :func:`metacheck.paper_write`). Their source is the PDF Grobid read when it is next to
        the XML (``published.pdf`` for ``published.pdf.tei.xml`` or ``published.xml``),
        else the XML file. A publisher's full-text XML (JATS, Elsevier, ...) is converted as
        :func:`metacheck.read` reads it.

    Returns
    -------
    With ``save_path=None``: a :class:`Paper` for one file, else a
    :class:`PaperList` (failed files dropped). Otherwise the saved JSON
    path(s) (``None`` for files that failed).
    """
    if schema_version is not None and (
        not isinstance(schema_version, str) or schema_version != "12.0"
    ):
        raise ValueError('schema_version must be None or "12.0"')
    require_save_path(save_path)  # there is no default folder

    if isinstance(xml_path, str | PathLike):
        paths: list[PathLikeStr] = [xml_path]
    elif isinstance(xml_path, Sequence):
        paths = list(xml_path)
    else:
        raise TypeError("invalid filename argument")
    if len(paths) == 1 and Path(paths[0]).is_dir():
        paths = list(_list_files(paths[0], r"\.xml$"))

    from metacheck import http

    do_crossref = crossref_lookup is True or (  # isTRUE(crossref_lookup)
        type(crossref_lookup).__name__ == "bool_" and bool(crossref_lookup)
    )
    errors = 0
    results: list[Any] = []
    chunk_size = 10 if (do_crossref and len(paths) > 1) else 1
    with http._request_session():
        for start in range(0, len(paths), chunk_size):
            chunk_paths = paths[start : start + chunk_size]
            parsed: list[Paper | None] = []
            valid_idx: list[int] = []
            for k, xp in enumerate(chunk_paths):
                try:
                    p: Paper | None = _read_tei_or_publisher_xml(xp, schema_version)
                except Exception as exc:
                    errors += 1
                    logger("grobid_to_bibr", {"xml_path": os.fspath(xp), "error": str(exc)})
                    p = None
                parsed.append(p)
                if is_paper(p):
                    valid_idx.append(k)

            if do_crossref and valid_idx:
                from metacheck.db.crossref import add_bib_match

                if len(valid_idx) == 1:
                    k0 = valid_idx[0]
                    parsed[k0] = add_bib_match(parsed[k0])
                else:
                    orig_ids: list[str | None] = []
                    tmp_papers: list[Paper] = []
                    for m, k in enumerate(valid_idx):
                        pm = cast(Paper, parsed[k])
                        orig_ids.append(pm.paper_id)
                        tmp_id = f".__mc_grobid_{m}__"
                        pm.paper_id = tmp_id
                        if "paper_id" in pm.info.columns:
                            pm.info = pm.info.copy()
                            pm.info["paper_id"] = tmp_id
                        tmp_papers.append(pm)
                    matched = add_bib_match(PaperList(tmp_papers))
                    for m, k in enumerate(valid_idx):
                        pm = matched[m]
                        pm.paper_id = orig_ids[m]
                        if "paper_id" in pm.info.columns:
                            pm.info = pm.info.copy()
                            pm.info["paper_id"] = orig_ids[m]
                        parsed[k] = pm

            for xp, p in zip(chunk_paths, parsed, strict=True):
                if not is_paper(p):
                    results.append(None)
                    continue
                if save_path is None:
                    results.append(p)
                    continue
                from metacheck.papers.io import paper_write

                file_name = gsub(r"\.xml$", "", Path(xp).name)
                # the paper is in bibr 12.x form, written as 12.0
                results.append(str(paper_write(cast(Paper, p), file_name, save_path, "12.0")))

    if errors > 0:
        e = "" if errors == 1 else f"1:{errors}"
        warnings.warn(
            f"There {plural(errors, 'was', 'were')} {errors} error{plural(errors)}; "
            f"use lastlog({e})",
            stacklevel=2,
        )

    if save_path is not None:
        return results[0] if len(paths) == 1 else results
    if len(results) > 1:
        return PaperList([r for r in results if r is not None])
    if not results:
        raise IndexError("subscript out of bounds")
    return results[0]


# ---------------------------------------------------------------------------
# Grobid server
# ---------------------------------------------------------------------------


def _url_with_path(api_url: str, path: str) -> str:
    """``httr2::req_url_path(request(api_url), path)``: replace the URL path."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(api_url)
    if not parts.scheme:
        return api_url.rstrip("/") + path
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _grobid_isalive(api_url: str, error: bool = True) -> bool:
    """Port of ``R/import-grobid.R::.grobid_isalive()``: is a Grobid server up?"""
    from metacheck import http

    url = _url_with_path(api_url, "/api/isalive")
    failure = None
    try:
        resp = http.request("GET", url, max_tries=3, retry_statuses=(429, 503), timeout=15)
    except Exception as exc:
        resp, failure = None, str(exc)
    if resp is None:
        if error:
            reason = failure or "Could not connect to server"
            raise ConnectionError(
                "Connection to the GROBID server failed! Please check your connection "
                f"or the URL: {api_url} ({reason})"
            )
        return False
    status = resp.status_code
    if status != 200 and error:
        raise RuntimeError(
            f"GROBID server does not appear up and running on the provided URL. Status: {status}"
        )
    return status == 200


def _reason(status: int) -> str:
    """``stop(httr2::resp_status_desc(resp))``: the message (``"NA"`` if unknown)."""
    from metacheck.io.bibr_convert import _status_desc

    return _status_desc(status) or "NA"


def _convert_grobid_single(
    pdf_path: str,
    save_path: PathLikeStr | Sequence[PathLikeStr] | None,
    api_url: str,
    start_page: int,
    end_page: int,
    consolidate_citations: int,
    consolidate_header: int,
    consolidate_funders: int,
) -> Any:
    pdf = Path(pdf_path)
    from metacheck import http

    # the multipart fields, in the order httr2 sends them
    fields: list[tuple[str, Any]] = [
        ("input", (pdf.name, pdf.read_bytes(), "application/pdf")),
        ("start", (None, r_as_character(start_page))),
        ("end", (None, r_as_character(end_page))),
        ("consolidateCitations", (None, r_as_character(consolidate_citations))),
        ("consolidateHeader", (None, r_as_character(consolidate_header))),
        ("consolidateFunders", (None, r_as_character(consolidate_funders))),
        ("includeRawCitations", (None, "1")),
    ]
    try:
        resp = http.request(
            "POST",
            _url_with_path(api_url, "/api/processFulltextDocument"),
            max_tries=1,
            files=fields,
            timeout=180,
        )
    except Exception as exc:  # invalid URL etc.
        raise ConnectionError(f"Failed to perform HTTP request: {exc}") from exc
    if resp is None:
        raise ConnectionError(f"Failed to perform HTTP request to {api_url}")
    if resp.status_code >= 400:
        raise RuntimeError(_reason(resp.status_code))
    content = resp.content

    if save_path is None:
        return _read_grobid_reply(pdf, content)
    if Path(cast(PathLikeStr, save_path)).is_dir():
        base = sub(r"\.pdf", "", pdf.name, ignore_case=True) + ".xml"
        save_file = os.path.join(os.fspath(cast(PathLikeStr, save_path)), base)
    else:
        sp = os.fspath(cast(PathLikeStr, save_path))
        Path(sp).parent.mkdir(parents=True, exist_ok=True)
        save_file = sub(r"\.xml", "", sp, ignore_case=True) + ".xml"

    Path(save_file).write_bytes(content)
    return save_file


def convert_grobid(
    file_path: PathLikeStr | Sequence[PathLikeStr],
    save_path: PathLikeStr | Sequence[PathLikeStr] | None = NO_SAVE_PATH,
    api_url: str | None = None,
    start_page: int = -1,
    end_page: int = -1,
    consolidate_citations: int = 0,
    consolidate_header: int = 0,
    consolidate_funders: int = 0,
) -> Any:
    """Port of ``R/import-grobid.R::convert_grobid()``: convert PDF(s) to Grobid TEI XML.

    Sends each PDF to a Grobid server and saves the TEI XML. Without an
    ``api_url`` the server is the GDPR-compliant one of Eindhoven University of
    Technology (``https://grobid.hti.ieis.tue.nl``) or, when that does not answer, the
    first Grobid server on this computer or in metacheck's online list that does.
    There is no default ``save_path`` (a folder or file name).
    With ``save_path=None`` the XML is read and a paper object returned (its
    source is the PDF: file name, SHA-256 and ``paper_id``; metacheck reads a
    randomly named temporary file). Several files (or a directory) give a list
    of XML paths, ``None`` for failures.
    """
    paths: list[str] = (
        [os.fspath(file_path)]
        if isinstance(file_path, str | PathLike)
        else [os.fspath(f) for f in file_path]
    )
    if not all(Path(f).exists() for f in paths):
        raise FileNotFoundError("Files do not exist")
    # no server given: the TU/e server, or else the first Grobid server of the online list that
    # answers (see convert._convert_candidates())
    if api_url is None:
        from metacheck.io.convert import TUE_GROBID_URL, _grobid_first_alive

        api_url = _grobid_first_alive(TUE_GROBID_URL)

    _grobid_isalive(api_url)

    # before any file is sent to the server: there is no default folder
    require_save_path(save_path)

    if len(paths) > 1:
        if save_path is None:
            raise ValueError("Converting several files needs a folder in `save_path`.")
        if isinstance(save_path, str | PathLike):
            Path(save_path).mkdir(exist_ok=True)
            save_paths: list[Any] = [os.fspath(save_path)] * len(paths)
        else:
            save_paths = [os.fspath(s) for s in save_path]
        if len(save_paths) != len(paths):
            raise ValueError(
                "The argument save_path must be a single directory name or a vector of file "
                "names with the same length as the number of files to convert."
            )
        from metacheck.archives._parallel import map_ordered

        def _convert_one(pair: tuple[str, str]) -> tuple[str | None, str]:
            pdf_path, sp = pair
            try:
                xml = _convert_grobid_single(
                    pdf_path,
                    sp,
                    api_url,
                    start_page,
                    end_page,
                    consolidate_citations,
                    consolidate_header,
                    consolidate_funders,
                )
                return xml, ""
            except Exception as exc:
                logger("convert_grobid", {"error": str(exc)})
                return None, str(exc)

        pairs = list(zip(paths, save_paths, strict=True))
        got = map_ordered(_convert_one, pairs, workers=min(3, len(pairs)))
        xmls = [x for x, _ in got]
        messages = [m for _, m in got]
        errors = [x is None or not Path(x).exists() for x in xmls]
        if any(errors):
            detail = "\n".join(
                f" * {f}: {m}" for f, m, e in zip(paths, messages, errors, strict=True) if e
            )
            warnings.warn(
                f"{sum(errors)} of {len(xmls)} files did not convert: \n{detail}", stacklevel=2
            )
            xmls = [None if e else x for x, e in zip(xmls, errors, strict=True)]
        from metacheck.io.convert import _message

        n_total = len(xmls)
        _message(
            f"{n_total - sum(errors)} out of {n_total} PDF file{plural(n_total)} "
            "successfully converted to Grobid TEI XML."
        )
        return xmls

    if Path(paths[0]).is_dir():
        # names ending in .pdf (in any case): "notes.pdf.txt" is not a PDF
        pdfs = _list_files(paths[0], r"\.pdf$", recursive=True)
        if not pdfs:
            warnings.warn(f"There are no PDF files in the directory {paths[0]}", stacklevel=2)
            return []
        # the page and consolidation arguments reach each file
        return convert_grobid(
            pdfs,
            save_path,
            api_url,
            start_page,
            end_page,
            consolidate_citations,
            consolidate_header,
            consolidate_funders,
        )

    return _convert_grobid_single(
        paths[0],
        save_path,
        api_url,
        start_page,
        end_page,
        consolidate_citations,
        consolidate_header,
        consolidate_funders,
    )


def _read_grobid_reply(pdf: Path, content: bytes) -> Any:
    """``read()`` of a Grobid TEI reply for *pdf* (``convert_grobid(save_path = NULL)``).

    The TEI is saved as ``<pdf name>.tei.xml`` in a temporary folder, with a
    symbolic link to (or a copy of) the PDF next to it, as Grobid's own
    clients save it; the folder is removed afterwards.
    """
    import shutil

    from metacheck.io.read import read

    tmpdir = tempfile.mkdtemp(prefix="pytacheck-grobid-")
    try:
        link = os.path.join(tmpdir, pdf.name)
        try:
            os.symlink(os.path.abspath(pdf), link)
        except OSError:  # no symbolic links (Windows without the privilege)
            shutil.copyfile(pdf, link)
        save_file = os.path.join(tmpdir, pdf.name + ".tei.xml")
        Path(save_file).write_bytes(content)
        return read(save_file)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
