"""Markup that cannot run script, for module outputs that show someone else's files.

A data package's checks write its file names and parts of its files (a codebook's
descriptions, a script's paths) into their reports, and a report's tables and markdown keep
raw HTML (``scroll_table(escape = FALSE)``, as in metacheck). Before such outputs are
rendered as a page for others, :func:`inert_outputs` keeps only the tags the checks write
themselves (links, emphasis, line breaks, a ``<span title>``, a chart as a ``data:`` image)
with harmless attributes, and writes every other tag as text: a file named
``<img src=x onerror=alert(1)>.csv`` is shown under that name, as text.
"""

from __future__ import annotations

import dataclasses
import html
import re
from collections.abc import Iterable
from typing import Any

__all__ = ["inert_markup", "inert_outputs"]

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


def _kept(text: str, start: int) -> int:
    """The end of the harmless tag at *start* of *text*, or -1 if there is none."""
    end = text.find(">", start + 1, start + _TAG_MAX)
    if end < 0:
        return -1
    closing = _CLOSE.fullmatch(text, start, end + 1)
    if closing is not None:
        return end + 1 if closing.group(1).lower() in _TAGS else -1
    opening = _OPEN.fullmatch(text, start, end + 1)
    if opening is None:
        return -1
    tag = opening.group(1).lower()
    if tag not in _TAGS:
        return -1
    for attr in _ATTR.finditer(opening.group(2)):
        if not _safe_attr(tag, attr.group(1).lower(), attr.group(2)):
            return -1
    return end + 1


def inert_markup(text: str) -> str:
    """*text* with every tag that is not a harmless one of the checks' own written as text.

    A harmless tag is kept as it is; the ``<`` of any other tag, comment or declaration
    becomes ``&lt;``, so the browser shows it instead of reading it. A ``<`` that starts
    none of them (``p < .05``) is left alone.
    """
    if "<" not in text:
        return text
    out: list[str] = []
    pos = 0
    for found in _START.finditer(text):
        start = found.start()
        if start < pos:  # inside a tag that was kept (a "<" in an attribute's value)
            continue
        end = _kept(text, start)
        if end < 0:
            out.append(text[pos:start])
            out.append("&lt;")
            pos = start + 1
        else:
            out.append(text[pos:end])
            pos = end
    out.append(text[pos:])
    return "".join(out)


def _inert_value(value: Any) -> Any:
    if isinstance(value, str):
        return inert_markup(value)
    if isinstance(value, list | tuple):
        return type(value)(_inert_value(v) for v in value)
    return value


def _inert_table(table: Any) -> Any:
    if table.escape is True:  # escaped when it is rendered
        return table
    data = table.data.copy()
    data.columns = [inert_markup(c) if isinstance(c, str) else c for c in data.columns]
    for i in range(data.shape[1]):
        column = data.iloc[:, i]
        if column.dtype == object or str(column.dtype) in ("string", "str"):
            data.isetitem(i, column.map(_inert_value, na_action="ignore"))
    note = inert_markup(table.note) if isinstance(table.note, str) else table.note
    return dataclasses.replace(table, data=data, note=note)


def _inert_report(report: Any) -> Any:
    from metacheck.report.blocks import ReportTable

    if isinstance(report, str):
        return inert_markup(report)
    if isinstance(report, ReportTable):
        return _inert_table(report)
    if isinstance(report, list | tuple):
        return [_inert_report(r) for r in report]
    return report


def inert_outputs(outputs: Iterable[Any]) -> list[Any]:
    """Copies of the module *outputs* whose rendered parts (title, summary, report text and
    tables) keep only harmless markup (:func:`inert_markup`); the outputs are not changed."""
    return [
        dataclasses.replace(
            mo,
            title=_inert_value(mo.title),
            summary_text=_inert_value(mo.summary_text),
            report=_inert_report(mo.report),
        )
        for mo in outputs
    ]
