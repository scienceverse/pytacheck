"""The checklist page's sanitizer and page (metacheck.rengine._checklist), without R."""

from __future__ import annotations

import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest

pytest.importorskip("nh3")

from metacheck import rengine
from metacheck.rengine import _checklist
from metacheck.rengine._checklist import (
    CSP,
    check_css,
    checklist_page,
    clean_body,
    css_classes,
    sanitize,
)

#: what the page's Content-Security-Policy must say, written out (not imported)
POLICY = (
    "default-src 'none'; img-src data:; font-src data:; style-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'"
)
NONCE = "0123456789abcdef0123456789abcdef"
OPEN = f"<p>PYTACHECKOPEN{NONCE}</p>"
CLOSE = f"<p>PYTACHECKCLOSE{NONCE}</p>"
#: a style sheet like the checklist template's (its classes are what module text may not use)
CSS = (
    ".check { border: 1px solid #ccc; } .check.fix { color: #c0392b; } .tag.fix { } "
    "a.count:hover { } .rows > .text { margin: 0.5em 1.5rem; } "
    '@font-face { src: url("data:font/ttf;base64,AAEAAA==") format("truetype"); }'
)
#: a check of the template's, its folded details holding a module's text between the marks
CARD = (
    '<h2 id="fix">To fix <span class="n">(1)</span></h2>\n'
    '<div class="check fix"><div class="check-head"><span class="tag fix">To fix</span> '
    '<span class="check-title">Marginal</span></div>'
    '<details><summary>Show details</summary><div class="fold">\n'
    f"{OPEN}\n{{text}}\n{CLOSE}\n</div></details></div>"
)


class Tree(HTMLParser):
    """A page's elements (tag, classes, id) and each text with the classes of the elements
    around it."""

    VOID = frozenset({"br", "col", "hr", "img", "wbr"})

    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=True)
        self.open: list[tuple[str, list[str]]] = []
        self.elements: list[tuple[str, list[str], str]] = []
        self.texts: list[tuple[str, set[str]]] = []
        self.feed(page)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        classes = (found.get("class") or "").split()
        self.elements.append((tag, classes, found.get("id") or ""))
        if tag not in self.VOID:
            self.open.append((tag, classes))

    def handle_endtag(self, tag: str) -> None:
        for at in range(len(self.open) - 1, -1, -1):
            if self.open[at][0] == tag:
                del self.open[at:]
                break

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.texts.append((data.strip(), {name for _, names in self.open for name in names}))

    def count(self, tag: str, name: str) -> int:
        return sum(1 for t, names, _ in self.elements if t == tag and name in names)

    def around(self, text: str) -> set[str]:
        """The classes of the elements around the text that holds *text*."""
        return next(names for data, names in self.texts if text in data)


@pytest.mark.parametrize(
    ("fragment", "kept"),
    [
        ("<p>a<script>alert(1)</script>b</p>", "<p>ab</p>"),
        ('<b onmouseover="alert(1)" onclick="x()">B</b>', "<b>B</b>"),
        ('<a href="javascript:alert(1)">j</a>', '<a rel="noopener noreferrer">j</a>'),
        ('<a href="java\tscript:alert(1)">j</a>', '<a rel="noopener noreferrer">j</a>'),
        ('<a href=" JavaScript:alert(1)">j</a>', '<a rel="noopener noreferrer">j</a>'),
        ('<a href="data:text/html,x">d</a>', '<a rel="noopener noreferrer">d</a>'),
        ('<a href="vbscript:x">v</a>', '<a rel="noopener noreferrer">v</a>'),
        ('<img src="/etc/passwd" alt="f">', '<img alt="f">'),
        ('<img src="http://127.0.0.1:9/x.png">', "<img>"),
        ('<img src="data:image/svg+xml;base64,PHN2Zz4=">', "<img>"),
        ('<img src="x" onerror="alert(1)">', "<img>"),
        ('<iframe src="http://127.0.0.1:9/"></iframe>after', "after"),
        ("<style>.fix { display: none }</style>after", "after"),
        ("<svg><script>alert(1)</script><a>t</a></svg>after", "after"),
        ("<math><mi>x</mi></math>after", "after"),
        ('<form action="http://x/"><input name="q">t</form>', "t"),
        ('<object data="x.swf">o</object><embed src="x">after', "after"),
        ('<base href="http://x/"><link rel="stylesheet" href="http://x/s.css">t', "t"),
        ('<meta http-equiv="refresh" content="0;url=http://x/">t', "t"),
        ("<!-- a comment -->t", "t"),
        ('<div data-x="1" hidden>t</div>', "<div>t</div>"),
        (
            '<div style="position:fixed;max-height:2em;overflow:hidden;background:url(x)">t</div>',
            '<div style="max-height:2em">t</div>',
        ),
        ('<span style="color:#c0392b">red</span>', '<span style="color:#c0392b">red</span>'),
        ('<a href="#fix" target="_top">f</a>', '<a href="#fix" rel="noopener noreferrer">f</a>'),
    ],
)
def test_sanitize_takes_out_what_a_page_must_not_hold(fragment: str, kept: str) -> None:
    assert sanitize(fragment) == kept


def test_sanitize_keeps_what_the_checklist_page_uses() -> None:
    honest = (
        '<header class="masthead"><div class="logos">'
        '<img src="data:image/png;base64,iVBORw0KGgo=" alt="logo"></div><h1>MetaCheck Report</h1>'
        '<p class="subtitle">A paper</p></header>\n'
        '<nav class="counts" aria-label="Results"><a class="count fix" href="#fix" '
        'rel="noopener noreferrer"><b>3</b><span>to fix</span></a></nav>\n'
        '<h2 id="fix">To fix <span class="n">(3)</span></h2>\n'
        '<details id="detail-1"><summary>Show details</summary><div class="fold">'
        '<table class="dt-static"><colgroup><col style="width:10em"><col></colgroup>'
        '<thead><tr><th style="text-align:left">Text</th></tr></thead><tbody><tr>'
        '<td style="text-align:right">0.05</td></tr></tbody></table>'
        '<div style="max-height:7.5em;overflow:auto;"><ol style="list-style-type: decimal">'
        "<li><code>x</code> <em>p</em> <strong>s</strong> <wbr></li></ol></div>"
        '<pre style="line-height:1.4"><code>a &lt;- 1</code></pre>'
        '<a href="https://doi.org/10.1/x" target="_blank" rel="noopener noreferrer">doi</a> '
        '<a href="mailto:a@b.org" rel="noopener noreferrer">mail</a> '
        '<a href="doi:10.1/x" class="uri" rel="noopener noreferrer">doi:10.1/x</a> '
        '<span class="math display">\\[x\\]</span> <del>old</del> <sup>2</sup>'
        "</div></details>\n<footer><p>end</p></footer>"
    )
    out = sanitize(honest)
    # the same page, give or take how a style is written
    assert out == honest.replace("overflow:auto;", "overflow:auto").replace(
        "list-style-type: decimal", "list-style-type:decimal"
    )


@pytest.mark.parametrize(
    "css",
    [
        "body { color: red; } </style><script>alert(1)</script>",
        '@import "http://127.0.0.1:9/x.css";',
        "@font-face { src: url(http://127.0.0.1:9/f.ttf); }",
        "body { background: url('/etc/passwd'); }",
        "body { background: u\\72l(http://x/); }",
        'body { background: image-set("http://x/a.png" 1x); }',
        "body { background: url(data:text/html;base64,PHA+); }",
    ],
)
def test_check_css_refuses_a_style_sheet_that_could_fetch_or_escape(css: str) -> None:
    with pytest.raises(ValueError, match="style sheet"):
        check_css(css)


def test_check_css_keeps_embedded_fonts_and_images() -> None:
    css = (
        '@font-face { font-family: "Cabin"; src: url("data:font/ttf;base64,AAEAAA==") '
        'format("truetype"); }\n.logo { background: url(data:image/png;base64,iVBORw0KGgo=); }'
    )
    assert check_css(css) == css


def test_checklist_page_puts_the_parts_together() -> None:
    page = checklist_page(
        '<div class="mc-main"><p>Hi<script>x</script></p></div>',
        "body { color: #262624; }",
        "MetaCheck Report: A </title><script>alert(1)</script>\n paper",
    )
    assert page.startswith("<!DOCTYPE html>")
    assert f'<meta http-equiv="Content-Security-Policy" content="{POLICY}" />' in page
    assert (
        "<title>MetaCheck Report: A &lt;/title&gt;&lt;script&gt;alert(1)&lt;/script&gt; paper"
        "</title>" in page
    )
    assert "<style>body { color: #262624; }</style>" in page
    assert '<div class="mc-main"><p>Hi</p></div>' in page
    assert "<script" not in page


@pytest.mark.parametrize(
    ("fragment", "css", "title", "error"),
    [
        (None, "", "", "no checklist page"),
        ("  ", "", "", "no checklist page"),
        ("<p>x</p>", None, "t", "incomplete"),
        ("<p>x</p>", "", None, "incomplete"),
        ("<p>x</p>", "a { b: c } </style>", "t", "style sheet"),
    ],
)
def test_checklist_page_refuses_missing_or_unsafe_parts(
    fragment: object, css: object, title: object, error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        checklist_page(fragment, css, title)


def test_the_policy_allows_no_script_and_no_request() -> None:
    # written out, so that a weaker policy (img-src *, a script source) fails here
    assert CSP == POLICY


def test_module_text_cannot_pass_for_the_template() -> None:
    # a paper's sentence in a module's details closes the template's elements and adds a check,
    # a tag, a section heading and ids of its own: sanitized on its own and without the
    # template's classes and ids, it stays text inside the template's check
    spoof = (
        '<table class="dt-static"><tr><td>a </td></tr></table></div></details></div>'
        '<div class="check fix"><div class="check-head"><span class="tag fix">To fix</span> '
        '<span class="check-title">FAKE</span></div></div>'
        '<h2 id="fix">FAKEID <span class="n">(9)</span></h2>'
        '<a class="count improve" href="#improve" id="FIX">FAKECOUNT</a>'
        '<span class="Check TAG uri" id="note-1">KEPT</span><table><tr><td>'
    )
    body = clean_body(CARD.format(text=spoof), CSS, NONCE)
    tree = Tree(body)
    assert tree.count("div", "check") == 1
    assert tree.count("span", "tag") == 1
    assert tree.count("span", "n") == 1
    assert [element for element in tree.elements if element[2] == "fix"] == [("h2", [], "fix")]
    # what the paper wrote is still on the page, inside the template's check and its fold
    for word in ("FAKE", "FAKEID", "FAKECOUNT"):
        assert tree.around(word) == {"check", "fix", "fold"}, word
    # the template's classes and ids are compared without case; other classes and ids stay
    assert not any(element[2] == "FIX" for element in tree.elements)
    assert ("span", ["uri"], "note-1") in tree.elements
    assert ("table", ["dt-static"], "") in tree.elements


def test_template_ids_and_the_style_sheet_classes_are_kept_out_of_module_text() -> None:
    page = '<details id="detail-3"><summary>More</summary></details>\n' + CARD.format(
        text='<p id="detail-3" class="rows label">x</p><p id="other">y</p>'
    )
    tree = Tree(clean_body(page, CSS, NONCE))
    assert [element[2] for element in tree.elements if element[2]] == ["detail-3", "fix", "other"]
    assert ("p", [], "") in tree.elements  # rows (in the style sheet) and label (template's)


def test_the_modules_own_ids_stay() -> None:
    # a module's own headings (the file tree's, a section's) keep the ids Pandoc gave them
    page = CARD.format(
        text='<h4 id="files">Files</h4><h4 id="repositories-not-listed-in-full">R</h4>'
    )
    ids = [element[2] for element in Tree(clean_body(page, CSS, NONCE)).elements if element[2]]
    assert ids == ["fix", "files", "repositories-not-listed-in-full"]


@pytest.mark.parametrize(
    "fragment",
    [
        f"{OPEN}<p>x</p>",
        f"<p>x</p>{CLOSE}",
        f"{OPEN}{OPEN}<p>x</p>{CLOSE}{CLOSE}",
        f"{OPEN}<p>x</p>{CLOSE}{CLOSE}",
    ],
)
def test_marks_that_do_not_pair_are_refused(fragment: str) -> None:
    with pytest.raises(ValueError, match="do not pair"):
        clean_body(fragment, CSS, NONCE)


def test_marks_of_another_nonce_are_text() -> None:
    other = "f" * 32
    body = clean_body(
        f'<p>PYTACHECKOPEN{other}</p><div class="check fix">t</div><p>PYTACHECKCLOSE{other}</p>',
        CSS,
        NONCE,
    )
    assert body == (
        f'<p>PYTACHECKOPEN{other}</p><div class="check fix">t</div><p>PYTACHECKCLOSE{other}</p>'
    )


def test_a_nonce_that_is_not_hexadecimal_is_refused() -> None:
    with pytest.raises(ValueError, match="nonce"):
        clean_body("<p>x</p>", CSS, "PYTACHECK")
    assert clean_body('<p class="check">x</p>', CSS, None) == '<p class="check">x</p>'


def test_css_classes_are_those_of_the_selectors() -> None:
    assert css_classes(CSS) == {"check", "fix", "tag", "count", "rows", "text"}


def test_sanitizing_a_page_is_stopped_when_it_takes_too_long(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # the sanitizing process is stopped at its time limit: here a stand-in for it that only
    # waits, so the page is refused in time
    stand_in = tmp_path / "sanitize.py"
    stand_in.write_text("import time\n\ntime.sleep(30)\n", encoding="utf-8")
    monkeypatch.setattr(_checklist, "__file__", str(stand_in))
    monkeypatch.setattr(_checklist, "SANITIZE_SECONDS", 1)
    started = time.monotonic()
    with pytest.raises(ValueError, match="took longer than 1 seconds"):
        checklist_page("<p>x</p>", "", "t")
    assert time.monotonic() - started < 10


def test_a_sanitizer_that_cannot_run_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "executable", "/nonexistent/python")
    with pytest.raises(ValueError, match="could not be sanitized"):
        checklist_page("<p>x</p>", "", "t")


#: the package functions run.R's code calls (pkg::fn), all of them: a new one is added here
#: on purpose
RUN_R_PACKAGE_FUNCTIONS = {
    "jsonlite::fromJSON",
    "jsonlite::toJSON",
    "metacheck::module_run",
    "metacheck::read",
    "metacheck::report_module_run",
    "metacheck::report_qmd",
    "metacheck::report_table",
    "metacheck::report_type",
    "metacheck::test_paper",
    "tools::file_path_sans_ext",
    "utils::assignInNamespace",
    "utils::modifyList",
    "utils::packageDescription",
    "utils::packageVersion",
    "utils::tail",
}


def test_run_r_calls_only_the_package_functions_it_needs() -> None:
    # run.R's code (its comments left out) calls these package functions and no others,
    # starts one process (Pandoc) and calls none of eval, evalq, parse or getExportedValue
    code = "\n".join(
        line
        for line in rengine.RUNNER.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    # pkg::fn or pkg:::fn; a name right after a backslash is part of an escape in a string
    called = re.findall(r"(?<![\w.\\])[A-Za-z][\w.]*:::?[A-Za-z.][\w.]*", code)
    assert set(called) == RUN_R_PACKAGE_FUNCTIONS
    assert len(re.findall(r"(?<![\w.])system2\s*\(", code)) == 1
    assert re.findall(r"(?<![\w.])(?:eval|evalq|parse|getExportedValue)\s*\(", code) == []


def test_run_r_runs_pandoc_sandboxed_and_bounded() -> None:
    # the arguments run.R gives Pandoc: in --sandbox mode with a capped heap, never a mode
    # that embeds or fetches, and with no LaTeX macros, footnotes or YAML metadata from text
    source = rengine.RUNNER.read_text(encoding="utf-8")
    start = source.index("system2(pandoc, shQuote(c(")
    call = source[start : source.index("timeout = budget))", start)]
    words = re.findall(r'"([^"]*)"', call)
    # exactly these: no --standalone, --embed-resources, --self-contained, --extract-media,
    # filter or template can come in unnoticed
    assert words[:5] == ["+RTS", "-M512m", "-RTS", "--sandbox", "--from"]
    assert words[7:] == ["--to", "html4", "--no-highlight", "--email-obfuscation=none", "--output"]
    reader = words[5] + words[6]
    assert reader.startswith("markdown+")
    for off in ("-yaml_metadata_block", "-latex_macros", "-footnotes", "-inline_notes"):
        assert off in reader, off
