"""What a report page lets run: the checks of the tests whose packages hold markup.

A report page runs its own script (pagination, tabs, the colour toggle) and nothing else: no
element has an event handler, no link or image runs or loads script, and no frame, object or
form is on the page. :func:`look` reads a page and lists what breaks that, with the text a
reader sees. :func:`tabsets` builds the page's tree as a browser does, to see that markup in a
name cannot take in the rest of the page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

#: elements a report never has: they load or submit something
_NEVER = frozenset({"iframe", "frame", "object", "embed", "form", "base", "link", "svg", "math"})
_URL_ATTRS = frozenset({"href", "src", "action", "formaction", "xlink:href", "srcset", "poster"})


@dataclass
class Page:
    problems: list[str] = field(default_factory=list)
    scripts: int = 0
    text: str = ""
    links: list[str] = field(default_factory=list)


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.page = Page()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        page = self.page
        if tag == "script":
            page.scripts += 1
        if tag in _NEVER:
            page.problems.append(f"<{tag}>")
        for name, value in attrs:
            if name.startswith("on"):
                page.problems.append(f"<{tag} {name}={value!r}>")
            if name in _URL_ATTRS and value is not None:
                url = re.sub(r"[\x00-\x20]", "", value).lower()
                if url.startswith(("javascript:", "vbscript:", "data:text", "data:application")):
                    page.problems.append(f"<{tag} {name}={value!r}>")
            if name == "style" and value and re.search(r"url|expression", value, re.I):
                page.problems.append(f"<{tag} style={value!r}>")
        if tag == "img":
            src = dict(attrs).get("src") or ""
            if not src.startswith("data:image/"):
                page.problems.append(f"<img src={src!r}>")
        if tag == "a":
            page.links.append(dict(attrs).get("href") or "")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def look(html: str) -> Page:
    """What the page *html* would run, load or show (see the module's description)."""
    reader = _Reader()
    reader.feed(html)
    reader.close()
    reader.page.text = "".join(reader.parts)
    return reader.page


def _classes(element: Any) -> list[str]:
    return str(element.get("class") or "").split()


def tabsets(html: str) -> list[tuple[int, int]]:
    """For each tabset of the page, as a browser builds its tree (html5lib): the tab buttons
    and the tab panes that the page's script finds, the direct children of the tabset's
    ``.tab-nav`` and of the tabset (a pane that markup took in is in neither count)."""
    import html5lib

    tree = html5lib.parse(html, namespaceHTMLElements=False)
    found = []
    for tabset in tree.iter():
        if "panel-tabset" not in _classes(tabset):
            continue
        navs = [child for child in tabset if "tab-nav" in _classes(child)]
        buttons = sum("tab-btn" in _classes(b) for nav in navs for b in nav)
        panes = sum("tab-pane" in _classes(child) for child in tabset)
        found.append((buttons, panes))
    return found


def wrapped(html: str, tags: tuple[str, ...] = ("a", "b", "code", "em", "i", "s", "span")) -> int:
    """How many tab panes and tables of the page, as a browser builds its tree, are inside an
    element that a name or a text could have opened (one of *tags*)."""
    import html5lib

    tree = html5lib.parse(html, namespaceHTMLElements=False)
    parents = {child: parent for parent in tree.iter() for child in parent}
    count = 0
    for element in tree.iter():
        if element.tag != "table" and "tab-pane" not in _classes(element):
            continue
        up = parents.get(element)
        while up is not None:
            if up.tag in tags:
                count += 1
                break
            up = parents.get(up)
    return count
