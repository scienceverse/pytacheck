"""Markup that cannot run script, for module outputs that show a paper or someone else's files.

The checks write sentences of the paper into their reports, and a data package's checks its
file names and parts of its files (a codebook's descriptions, a script's paths). A report's
tables and markdown keep raw HTML (``scroll_table(escape = FALSE)``, as in metacheck). Before
the outputs are rendered as a page, :func:`inert_page` keeps only the tags the checks write
themselves (links, emphasis, line breaks, a ``<span title>``, a chart as a ``data:`` image)
with harmless attributes, and only as a pair opened and closed on one line of the text (in one
paragraph or heading once it is rendered), so that no tag stays open over the rest of the
page; in a table's cell, which ends what is left open in it, one may also be left open. Every
other tag, an unpaired one too, and a markdown image are written as text: a file named
``<img src=x onerror=alert(1)>.csv`` or ``<b>x.csv`` is shown under that name.
"""

from __future__ import annotations

import dataclasses
import html
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any

__all__ = ["inert_markup", "inert_report_html"]

_WS = "[ \\t\\n\\f\\r]"
_NAME = "[A-Za-z_:][-A-Za-z0-9_:.]*"
_VALUE = "(?:\"[^\"]*\"|'[^']*'|[^ \\t\\n\\f\\r\"'=<>`]+)"
_OPEN = re.compile(
    rf"<([A-Za-z][A-Za-z0-9]*)((?:{_WS}+{_NAME}(?:{_WS}*={_WS}*{_VALUE})?)*){_WS}*/?>"
)
_CLOSE = re.compile(rf"</([A-Za-z][A-Za-z0-9]*){_WS}*>")
_ATTR = re.compile(rf"({_NAME})(?:{_WS}*={_WS}*({_VALUE}))?")
#: where a browser (or markdown-it) may start a tag, a comment or a declaration
_START = re.compile(r"<(?=[A-Za-z/!?])")
#: the longest tag kept; a longer one is text
_TAG_MAX = 4096
#: a line break of markdown (a tag of a pair is kept only on the line of its partner)
_LINE = re.compile(r"\r\n|\r|\n")

#: what this module writes for a "<" that is text, and for the "[" of a markdown image ("!["),
#: until the page is rendered: then they become "&lt;" and "[" (:func:`inert_report_html`).
#: Written as "&lt;" before, a "<" in a code span or block would show as "&lt;"; these
#: characters are text in markdown, in code and in HTML alike. (Unicode noncharacters, which a
#: text never holds: one that does has them replaced first.)
_LT = "\ufdd0"
_LB = "\ufdd1"
_OURS = str.maketrans({_LT: "\ufffd", _LB: "\ufffd"})

#: the tags the checks write in their reports, and the attributes each may have (besides
#: :data:`_GLOBAL`); nothing that runs, loads or submits anything
_TAGS: dict[str, frozenset[str]] = {
    **dict.fromkeys(
        (
            "abbr",
            "b",
            "br",
            "code",
            "del",
            "div",
            "em",
            "hr",
            "i",
            "kbd",
            "li",
            "p",
            "pre",
            "s",
            "small",
            "span",
            "strong",
            "sub",
            "summary",
            "sup",
            "u",
            "ul",
            "wbr",
        ),
        frozenset(),
    ),
    "a": frozenset({"href", "target", "rel"}),
    "details": frozenset({"open"}),
    "img": frozenset({"src", "alt", "width", "height"}),
    "ol": frozenset({"start"}),
}
#: the tags that have no closing tag (each is kept on its own)
_VOID = frozenset({"br", "hr", "img", "wbr"})
_GLOBAL = frozenset({"class", "title", "lang", "dir", "style"})
_SAFE_VALUE = {
    "class": re.compile(r"[\w -]*"),
    "target": re.compile(r"_(?:blank|self|parent|top)"),
    "rel": re.compile(r"[A-Za-z -]*"),
    "width": re.compile(r"\d{1,5}%?"),
    "height": re.compile(r"\d{1,5}%?"),
    "start": re.compile(r"-?\d{1,9}"),
    "open": re.compile(r"(?:open)?", re.IGNORECASE),
    "dir": re.compile(r"ltr|rtl|auto", re.IGNORECASE),
    "lang": re.compile(r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*"),
}
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
_LINK_SCHEMES = frozenset({"http", "https", "mailto"})
_IMAGE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]*", re.IGNORECASE)
_CSS = re.compile(r"[-\w\s:;%.,#()+!]*")
_CSS_BAD = re.compile(r"url|expression|import|behavior|binding|javascript", re.IGNORECASE)
#: the style properties the checks write, and their like: none moves an element out of its
#: place (no position, margin, transform or z-index), so a style cannot lay one over the page
_CSS_PROPERTIES = frozenset(
    {
        "background-color",
        "color",
        "font-style",
        "font-weight",
        "height",
        "line-height",
        "max-height",
        "max-width",
        "overflow",
        "overflow-x",
        "overflow-y",
        "text-align",
        "text-decoration",
        "white-space",
        "width",
    }
)


def _unquoted(raw: str | None) -> str:
    if raw is None:
        return ""
    if raw[:1] in ('"', "'"):
        raw = raw[1:-1]
    # a browser reads character references in an attribute; and ignores control characters
    # and spaces in a link's scheme (``java\tscript:``)
    return html.unescape(raw)


def _safe_style(value: str) -> bool:
    if _CSS.fullmatch(value) is None or _CSS_BAD.search(value) is not None:
        return False
    for declaration in value.split(";"):
        prop, colon, _ = declaration.partition(":")
        if declaration.strip() and (not colon or prop.strip().lower() not in _CSS_PROPERTIES):
            return False
    return True


def _safe_attr(tag: str, name: str, raw: str | None) -> bool:
    if name not in _GLOBAL and name not in _TAGS[tag]:
        return False
    value = _unquoted(raw)
    if name == "title":
        return True
    if name == "href":
        compact = re.sub(r"[\x00-\x20\x7f]", "", value)
        scheme = _SCHEME.match(compact)
        return scheme is None or scheme.group(1).lower() in _LINK_SCHEMES
    if name == "src":
        return _IMAGE.fullmatch(re.sub(r"\s", "", value)) is not None
    if name == "alt":
        return True
    if name == "style":
        return _safe_style(value)
    check = _SAFE_VALUE.get(name)
    return check is not None and check.fullmatch(value) is not None


@dataclasses.dataclass
class _Tag:
    """A harmless tag of the text: where it is, its name, and whether it opens or closes."""

    start: int
    end: int
    name: str
    closing: bool
    kept: bool = False


def _harmless(text: str, start: int) -> _Tag | None:
    """The harmless tag at *start* of *text*, or None if there is none."""
    end = text.find(">", start + 1, start + _TAG_MAX)
    if end < 0:
        return None
    closing = _CLOSE.fullmatch(text, start, end + 1)
    if closing is not None:
        name = closing.group(1).lower()
        return _Tag(start, end + 1, name, True) if name in _TAGS else None
    opening = _OPEN.fullmatch(text, start, end + 1)
    if opening is None:
        return None
    name = opening.group(1).lower()
    if name not in _TAGS:
        return None
    for attr in _ATTR.finditer(opening.group(2)):
        if not _safe_attr(name, attr.group(1).lower(), attr.group(2)):
            return None
    return _Tag(start, end + 1, name, False)


def _pair(tags: list[_Tag], text: str, lines: bool, cell: bool = False) -> None:
    """Mark the tags that are kept: each void one, and each other one whose partner closes or
    opens it on the same line (all of *text* when not *lines*), properly nested. A closing tag
    with no open partner, and a tag left open when its line ends, are not kept; but in a
    table's *cell*, a tag still open at its end is: the cell ends it (the report's own cut of
    a long cell can leave a check's ``<span title>`` open).

    The work is linear in the tags: a closing tag looks for its partner only when a tag of its
    name is open, so it passes over no tag that it does not close."""
    open_tags: list[_Tag] = []
    open_names: Counter[str] = Counter()  # how many tags of each name open_tags holds
    after = 0
    for tag in tags:
        if lines and _LINE.search(text, after, tag.start):
            open_tags.clear()  # what is still open is not kept
            open_names.clear()
        after = tag.end
        if tag.closing:
            if open_names[tag.name]:  # else it closes nothing
                k = len(open_tags) - 1
                while open_tags[k].name != tag.name:
                    k -= 1
                open_tags[k].kept = tag.kept = True
                open_names.subtract(t.name for t in open_tags[k:])
                del open_tags[k:]  # those opened after it and still open are not kept
        elif tag.name in _VOID:
            tag.kept = True
        else:
            open_tags.append(tag)
            open_names[tag.name] += 1
    if cell:
        for tag in open_tags:
            tag.kept = True


def _inert(text: str, lines: bool, cell: bool = False) -> str:
    """*text* with only its harmless tags that pair up kept (see :func:`_pair`); the "<" of
    every other tag, comment or declaration (also those inside it) is :data:`_LT`."""
    text = text.translate(_OURS)
    if lines:  # a markdown image would load its address: "![" is text
        text = text.replace("![", "!" + _LB)
    if "<" not in text:
        return text
    tags: list[_Tag] = []
    others: list[int] = []
    pos = 0
    for found in _START.finditer(text):
        start = found.start()
        if start < pos:  # inside a harmless tag (a "<" in an attribute's value)
            continue
        tag = _harmless(text, start)
        if tag is None:
            others.append(start)
            pos = start + 1
        else:
            tags.append(tag)
            pos = tag.end
    _pair(tags, text, lines, cell)
    out = list(text)
    for start in others:
        out[start] = _LT
    for tag in tags:
        if not tag.kept:  # every "<" of the tag: one in a value would start a tag once it is text
            for i in range(tag.start, tag.end):
                if out[i] == "<":
                    out[i] = _LT
    return "".join(out)


def inert_markup(text: str) -> str:
    """The HTML *text* with every tag that is not a harmless one of the checks' own written
    as text.

    A harmless tag is kept as it is when its partner closes (or opens) it in *text*, properly
    nested (``<br>`` and the like need none); the ``<`` of any other tag, comment or
    declaration becomes ``&lt;``, so the browser shows it instead of reading it. A ``<``
    that starts none of them (``p < .05``) is left alone.
    """
    return _inert(text, lines=False).replace(_LT, "&lt;")


def _cell(value: Any) -> Any:
    """A table cell as it is shown (a number as it is), with only harmless markup."""
    import numpy as np

    from metacheck.report.render import _cell_text

    if value is None or isinstance(value, bool | int | float | np.bool_ | np.number):
        return value
    # a list, an array, a dict, a frame...: as the table shows it, which is what is filtered
    return _inert(value if isinstance(value, str) else _cell_text(value), lines=False, cell=True)


def _inert_table(table: Any) -> Any:
    import pandas as pd

    if table.escape is True:  # escaped when it is rendered
        return table
    data = table.data.copy()
    data.columns = [
        c if isinstance(c, bool | int | float) else _inert(str(c), lines=False, cell=True)
        for c in data.columns
    ]
    for i in range(data.shape[1]):
        column = data.iloc[:, i]
        dtype = column.dtype
        if pd.api.types.is_numeric_dtype(dtype) or pd.api.types.is_datetime64_any_dtype(dtype):
            continue  # holds no text (a bool is a number here; a category of texts is not)
        cells = column.astype(object).map(_cell, na_action="ignore")
        # map() guesses a dtype: a text column of only missing values would turn into numbers
        text = pd.api.types.is_string_dtype(dtype) and not isinstance(dtype, pd.CategoricalDtype)
        data.isetitem(i, cells.astype(dtype if text else object))
    note = table.note if table.note is None else _markdown_text(table.note)
    return dataclasses.replace(table, data=data, note=note)


def _markdown_text(value: Any) -> str:
    return _inert(value if isinstance(value, str) else str(value), lines=True)


def _blocks(value: Any) -> Any:
    """A summary or report as the report reads it: a text, or a list of texts and tables."""
    from metacheck.report.blocks import ReportTable
    from metacheck.report.report import _flatten

    if value is None:
        return None
    if isinstance(value, str):
        return _markdown_text(value)
    if isinstance(value, ReportTable):
        return _inert_table(value)
    # a list, a dict (its names), an array...: the blocks the report takes from it
    return [_blocks(b) for b in _flatten(value)]


def _inert_checks(checks: Any) -> Any:
    """A module's ``checks`` table, whose cells a checklist report shows as markdown."""
    import pandas as pd

    if not isinstance(checks, pd.DataFrame):
        return checks
    return checks.astype(object).map(
        lambda v: v if pd.api.types.is_scalar(v) and pd.isna(v) else _blocks(v)
    )


def _inert_outputs(outputs: Iterable[Any]) -> list[Any]:
    """Copies of the module *outputs* whose rendered parts (title, summary, report text and
    tables, and what only a checklist report shows) keep only harmless markup; the outputs are
    not changed. Their text holds :data:`_LT` and :data:`_LB` until the page is rendered
    (:func:`inert_page`)."""
    return [_inert_output(mo) for mo in outputs]


def _inert_output(mo: Any) -> Any:
    shown: dict[str, Callable[[Any], Any]] = {
        "title": lambda v: v if v is None else _markdown_text(v),
        "summary_text": _blocks,
        "report": _blocks,
        "intro": _blocks,
        "checklist_section": _blocks,
        "checks": _inert_checks,
    }
    if isinstance(mo, Mapping):  # one output given as a dict (checklist_html())
        return {k: shown[k](v) if k in shown else v for k, v in mo.items()}
    fields = {k: shown[k](getattr(mo, k)) for k in ("title", "summary_text", "report")}
    extras = {k: shown[k](v) if k in shown else v for k, v in mo.extras.items()}
    return dataclasses.replace(mo, **fields, extras=extras)


def inert_report_html(outputs: Iterable[Any], paper: Any, *, version: str | None = None) -> str:
    """The HTML report of module *outputs* that show someone else's files
    (:func:`~metacheck.report.report.report_html` filters every report)."""
    from metacheck.report.report import render_module_outputs

    return render_module_outputs(outputs, paper, output_format="html", version=version)


def inert_blocks(value: Any) -> Any:
    """In a page that :func:`inert_page` makes: *value* with only harmless markup, for a part
    that the page itself makes of file names. Elsewhere *value* as it is."""
    from metacheck.report.render import renders_untrusted

    return _blocks(value) if renders_untrusted() else value


def inert_page(outputs: Iterable[Any], render: Callable[[list[Any]], str]) -> str:
    """The page that *render* makes of module *outputs*, with only the checks' own harmless
    markup of them kept (see the module's description)."""
    from metacheck.report.render import untrusted_markup

    with untrusted_markup():
        page = render(_inert_outputs(outputs))
    return page.replace(_LT, "&lt;").replace(_LB, "[")
