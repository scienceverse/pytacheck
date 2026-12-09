"""R metacheck's checklist page (``report_style="checklist"``), put together from run.R's parts.

run.R builds the page without rendering any text as R Markdown: Pandoc turns the page's
Markdown into an HTML fragment (``report_html``), and run.R adds the style sheet of R
metacheck's template (``report_css``) and the page's title (``report_title``). Text from
the paper reaches the fragment (its title, sentences in tables and summaries), so the fragment
is sanitized here with a strict allowlist (nh3) before it becomes a page:

* no script, style element, frame, form, embedded object, SVG or MathML, and no comment;
* no event handler or other attribute outside the allowlist;
* links only to http(s), mailto and doi addresses, the page's own sections and relative
  addresses; images only as embedded PNG, JPEG, GIF or WebP data (``data:`` URIs), so
  showing the page fetches nothing;
* inline styles only from the few properties and values metacheck's tables use.

The text the modules give (what each check found and its details, which quote the paper) is
between two marks run.R makes of a nonce the paper cannot know. That text is sanitized on its
own first, so it cannot close the page's own elements, and without the classes of the template's
style sheet and the ids of the page's own sections: a paper cannot make what it says look like
one of the page's own checks, tags or counts.

The style sheet comes from the template, not from the paper; it must still be plain CSS whose
only URLs are embedded fonts or images. The page also carries a Content-Security-Policy that
allows no script and no request.

Sanitizing runs in a Python process of its own (this file, run as a script), stopped after
:data:`SANITIZE_SECONDS` and, where the system allows it, with its memory capped at
:data:`SANITIZE_MAX_BYTES`, so a page that takes too long to sanitize falls back.
"""

from __future__ import annotations

import html
import json
import re
import subprocess
import sys
from collections.abc import Callable
from typing import Any

__all__ = ["checklist_page"]

#: the elements a checklist page may hold (what Pandoc's HTML and the template use)
TAGS = frozenset(
    {
        "a", "abbr", "b", "blockquote", "br", "caption", "cite", "code", "col", "colgroup",
        "dd", "del", "details", "div", "dl", "dt", "em", "footer", "h1", "h2", "h3", "h4",
        "h5", "h6", "header", "hr", "i", "img", "ins", "kbd", "li", "mark", "nav", "ol", "p",
        "pre", "q", "s", "samp", "small", "span", "strong", "sub", "summary", "sup", "table",
        "tbody", "td", "tfoot", "th", "thead", "tr", "u", "ul", "var", "wbr",
    }
)  # fmt: skip
#: elements removed with everything in them
DROPPED = frozenset(
    {
        "applet", "embed", "frame", "frameset", "iframe", "math", "noembed", "noframes",
        "noscript", "object", "plaintext", "script", "select", "style", "svg", "template",
        "textarea", "title", "xmp",
    }
)  # fmt: skip
#: the attributes each element may keep (``"*"``: every element)
ATTRIBUTES: dict[str, set[str]] = {
    "*": {"class", "id", "title", "aria-label", "style"},
    "a": {"href"},
    "img": {"src", "alt"},
    "col": {"span", "width"},
    "colgroup": {"span"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan", "scope"},
    "ol": {"start"},
    "details": {"open"},
}
#: attributes allowed only with these values
ATTRIBUTE_VALUES = {"a": {"target": {"_blank"}}}
#: the URL schemes nh3 lets through to the filter below (which allows data: only for images)
URL_SCHEMES = frozenset({"http", "https", "mailto", "doi", "data"})
#: link schemes the page may hold (and links without a scheme: sections, relative addresses)
LINK_SCHEMES = frozenset({"http", "https", "mailto", "doi"})

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
#: what browsers ignore in a URL: leading controls and spaces, tabs and newlines anywhere
_URL_IGNORED = re.compile(r"^[\x00-\x20]+|[\t\n\r]")
_IMAGE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=\s]+", re.ASCII)
_LENGTH = r"\d{1,4}(?:\.\d{1,4})?(?:px|em|rem|%)"
#: inline style properties and the values they may have
STYLES = {
    "text-align": re.compile(r"left|right|center|justify"),
    "width": re.compile(_LENGTH),
    "max-height": re.compile(_LENGTH),
    "overflow": re.compile(r"auto"),
    "color": re.compile(r"#[0-9A-Fa-f]{3,8}"),
    "text-decoration": re.compile(r"line-through|underline|none"),
    "line-height": re.compile(r"\d{1,2}(?:\.\d{1,3})?"),
    "list-style-type": re.compile(
        r"decimal|lower-alpha|upper-alpha|lower-roman|upper-roman|disc|circle|square|none"
    ),
    "vertical-align": re.compile(r"top|middle|bottom|baseline"),
}
#: a URL the template's style sheet may hold: an embedded font or image
_CSS_URL = re.compile(
    r"""url\(\s*(["']?)data:(?:font/(?:ttf|otf|woff2?)|image/(?:png|jpeg|gif|webp))"""
    r";base64,[A-Za-z0-9+/=]+\1\s*\)",
    re.IGNORECASE,
)
_CSS_BANNED = re.compile(
    r"@import|image-set|expression\s*\(|javascript:|behavior\s*:|-moz-binding", re.IGNORECASE
)
#: the marks run.R puts around the modules' text (each followed by the nonce)
OPEN_MARK = "PYTACHECKOPEN"
CLOSE_MARK = "PYTACHECKCLOSE"
#: the classes of R metacheck's checklist template (its blocks, tags and counts), taken out of
#: the modules' text also when the style sheet does not name them
TEMPLATE_CLASSES = frozenset(
    {
        "check", "check-head", "check-title", "count", "counts", "d", "decide", "done",
        "done-row", "fine", "fix", "fold", "improve", "info", "label", "logos", "masthead",
        "mc-intro", "mc-main", "meta", "more", "n", "na", "rows", "subtitle", "t", "tag",
        "tagcell", "text", "todo", "where", "zero",
    }
)  # fmt: skip
#: the ids of the template's result sections (what its counts link to), taken out of the
#: modules' text also when the page has no such section
TEMPLATE_IDS = frozenset({"fix", "improve", "decide", "info", "fine", "na"})
#: seconds sanitizing one page may take
SANITIZE_SECONDS = 20
#: the most memory (address space, bytes) the sanitizing process may use, where it can be set
SANITIZE_MAX_BYTES = 2 * 1024**3

_ID_ATTR = re.compile(r'\bid="([^"]*)"')
_CSS_CLASS = re.compile(r"\.(-?[_a-zA-Z][_a-zA-Z0-9-]*)")
_CSS_SKIPPED = re.compile(r"/\*.*?\*/|url\([^)]*\)|\{[^{}]*\}", re.DOTALL)
_NONCE = re.compile(r"[0-9a-f]{16,64}")

#: no script, no request: only the page's own inline style sheet and embedded fonts and images
CSP = (
    "default-src 'none'; img-src data:; font-src data:; style-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'"
)

#: the page around the body, as rmarkdown's html_document() template made it (theme null)
_PAGE = """<!DOCTYPE html>

<html>

<head>

<meta charset="utf-8" />
<meta name="generator" content="pandoc" />
<meta http-equiv="X-UA-Compatible" content="IE=EDGE" />
<meta http-equiv="Content-Security-Policy" content="{csp}" />

<meta name="viewport" content="width=device-width, initial-scale=1" />

<title>{title}</title>

<style type="text/css">
code{{white-space: pre-wrap;}}
span.smallcaps{{font-variant: small-caps;}}
span.underline{{text-decoration: underline;}}
div.column{{display: inline-block; vertical-align: top; width: 50%;}}
div.hanging-indent{{margin-left: 1.5em; text-indent: -1.5em;}}
ul.task-list{{list-style: none;}}
.display.math{{display: block; text-align: center; margin: 0.5rem auto;}}
</style>

</head>

<body>

<style>{css}</style>
{body}

</body>
</html>
"""


def _style(value: str) -> str | None:
    """An inline style with only the allowed properties and values (``None``: none left)."""
    kept = []
    for declaration in value.split(";"):
        name, sep, val = declaration.partition(":")
        name, val = name.strip().lower(), val.strip()
        pattern = STYLES.get(name)
        if sep and pattern is not None and pattern.fullmatch(val):
            kept.append(f"{name}:{val}")
    return ";".join(kept) or None


def _attribute(tag: str, attribute: str, value: str) -> str | None:
    """nh3's attribute filter: links, image sources and inline styles (``None`` drops it)."""
    if attribute == "href":
        scheme = _SCHEME.match(_URL_IGNORED.sub("", value))
        return value if scheme is None or scheme.group(1).lower() in LINK_SCHEMES else None
    if attribute == "src":
        return value if tag == "img" and _IMAGE.fullmatch(value.strip()) else None
    if attribute == "style":
        return _style(value)
    return value


def _not_the_template(
    classes: frozenset[str], ids: frozenset[str]
) -> Callable[[str, str, str], str | None]:
    """The attribute filter for the modules' text: :func:`_attribute`, and no class of
    *classes* and no id of *ids* (both compared without case)."""

    def keep(tag: str, attribute: str, value: str) -> str | None:
        if attribute == "class":
            kept = [name for name in value.split() if name.lower() not in classes]
            return " ".join(kept) or None
        if attribute == "id" and value.strip().lower() in ids:
            return None
        return _attribute(tag, attribute, value)

    return keep


def sanitize(
    fragment: str, attribute_filter: Callable[[str, str, str], str | None] = _attribute
) -> str:
    """The HTML fragment with only what a checklist page may hold (see the module's notes)."""
    try:
        import nh3
    except ImportError as exc:  # pragma: no cover - nh3 comes with the api and r extras
        raise ValueError(
            "the checklist page needs the nh3 package (pip install 'metacheck[api]')"
        ) from exc
    return nh3.clean(
        fragment,
        tags=set(TAGS),
        clean_content_tags=set(DROPPED),
        attributes={tag: set(names) for tag, names in ATTRIBUTES.items()},
        tag_attribute_values={
            tag: {name: set(values) for name, values in allowed.items()}
            for tag, allowed in ATTRIBUTE_VALUES.items()
        },
        attribute_filter=attribute_filter,
        url_schemes=set(URL_SCHEMES),
        strip_comments=True,
        link_rel="noopener noreferrer",
    )


def css_classes(css: str) -> frozenset[str]:
    """The classes a style sheet's selectors name (lower case)."""
    return frozenset(name.lower() for name in _CSS_CLASS.findall(_CSS_SKIPPED.sub(" ", css)))


def split_marked(fragment: str, nonce: str) -> list[tuple[bool, str]]:
    """The fragment in pieces, in order: ``(True, text)`` for what is between a pair of the
    nonce's marks (the modules' text), ``(False, html)`` for the rest (the template's). The
    marks are taken out (with the paragraph Pandoc makes of each). A ValueError when the marks
    do not come in pairs."""
    if not _NONCE.fullmatch(nonce):
        raise ValueError("the checklist nonce is not a hexadecimal string")
    mark = re.compile(
        rf"<p>\s*({OPEN_MARK}|{CLOSE_MARK}){nonce}\s*</p>|({OPEN_MARK}|{CLOSE_MARK}){nonce}"
    )
    pieces: list[tuple[bool, str]] = []
    inside = False
    at = 0
    for found in mark.finditer(fragment):
        opens = (found.group(1) or found.group(2)) == OPEN_MARK
        if opens == inside:
            raise ValueError("the marks of the modules' text on the checklist page do not pair")
        pieces.append((inside, fragment[at : found.start()]))
        inside = opens
        at = found.end()
    if inside:
        raise ValueError("the marks of the modules' text on the checklist page do not pair")
    pieces.append((False, fragment[at:]))
    return [(module, text) for module, text in pieces if text]


def clean_body(fragment: str, css: str, nonce: str | None = None) -> str:
    """The page's body from run.R's fragment: with *nonce*, each piece of the modules' text is
    sanitized on its own, without the template's classes (:data:`TEMPLATE_CLASSES` and those
    the style sheet names) and ids (:data:`TEMPLATE_IDS` and those of the template's own
    pieces); then the whole is sanitized."""
    if not nonce:
        return sanitize(fragment)
    pieces = split_marked(fragment, nonce)
    template = "".join(text for module, text in pieces if not module)
    classes = TEMPLATE_CLASSES | css_classes(css)
    ids = TEMPLATE_IDS | {value.strip().lower() for value in _ID_ATTR.findall(template)}
    keep = _not_the_template(classes, frozenset(ids))
    return sanitize("".join(sanitize(text, keep) if module else text for module, text in pieces))


def _bounded_clean_body(fragment: str, css: str, nonce: str | None) -> str:
    """:func:`clean_body` in a Python process of its own, stopped after
    :data:`SANITIZE_SECONDS` (a ValueError then, or when it fails)."""
    request = json.dumps({"fragment": fragment, "css": css, "nonce": nonce}).encode("utf-8")
    try:
        done = subprocess.run(  # noqa: S603 - this file, run by this Python
            [sys.executable, "-I", __file__],
            input=request,
            capture_output=True,
            timeout=SANITIZE_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(
            f"sanitizing the checklist page took longer than {SANITIZE_SECONDS} seconds"
        ) from exc
    except OSError as exc:
        raise ValueError(f"the checklist page could not be sanitized: {exc}") from exc
    try:
        answer = json.loads(done.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        answer = None
    if done.returncode != 0 or not isinstance(answer, dict):
        said = done.stderr.decode("utf-8", errors="replace").strip()[-500:]
        raise ValueError(
            f"sanitizing the checklist page failed (exit {done.returncode}): {said}".rstrip(": ")
        )
    if not isinstance(answer.get("body"), str):
        raise ValueError(str(answer.get("error") or "the checklist page could not be sanitized"))
    return str(answer["body"])


def check_css(css: str) -> str:
    """The template's style sheet, or a ValueError when it is not plain CSS whose only URLs
    are embedded fonts and images (it could then end the style element or fetch something)."""
    if "<" in css or "\\" in css or _CSS_BANNED.search(css):
        raise ValueError("the checklist page's style sheet is not plain CSS")
    if len(re.findall(r"url\(", css, re.IGNORECASE)) != len(_CSS_URL.findall(css)):
        raise ValueError("the checklist page's style sheet refers to something outside the page")
    return css


def checklist_page(fragment: Any, css: Any, title: Any, nonce: str | None = None) -> str:
    """The checklist page from run.R's parts: the sanitized body fragment (see
    :func:`clean_body`; *nonce* is the one run.R made its marks of), the checked style
    sheet and the escaped title in the page of rmarkdown's template, with a policy that
    allows no script and no request. A ValueError when a part is missing or unsafe, or
    sanitizing takes too long."""
    if not isinstance(fragment, str) or not fragment.strip():
        raise ValueError("R returned no checklist page")
    if not isinstance(css, str) or not isinstance(title, str):
        raise ValueError("R returned an incomplete checklist page")
    css = check_css(css)
    body = _bounded_clean_body(fragment, css, nonce)
    return _PAGE.format(
        csp=CSP,
        title=html.escape(" ".join(title.split())),
        css=css,
        body=body,
    )


def _main() -> None:
    """Run as a script (by :func:`_bounded_clean_body`): read ``{"fragment", "css", "nonce"}``
    as JSON from stdin, write ``{"body"}`` (or ``{"error"}``) as JSON to stdout."""
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (SANITIZE_MAX_BYTES, SANITIZE_MAX_BYTES))
    except (ImportError, ValueError, OSError):  # not on this system, or a lower limit is set
        pass
    request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    try:
        answer = {"body": clean_body(request["fragment"], request["css"], request.get("nonce"))}
    except ValueError as exc:
        answer = {"error": str(exc)}
    sys.stdout.buffer.write(json.dumps(answer).encode("utf-8"))


if __name__ == "__main__":
    _main()
