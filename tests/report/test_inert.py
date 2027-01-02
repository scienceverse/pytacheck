"""metacheck.report.inert: a package's names and contents are shown in a report, never run."""

from __future__ import annotations

import gc
import re
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import ModuleOutput
from metacheck.report.blocks import ReportTable
from metacheck.report.checklist import checklist_html
from metacheck.report.inert import (
    _LT,
    _inert,
    _inert_outputs,
    _pair,
    _Tag,
    inert_markup,
    inert_report_html,
)
from metacheck.report.render import TableSlots, markdown_to_html, untrusted_markup
from metacheck.report.report import _html_page_of, _report_parts
from tests.report.page_safety import look, tabsets, wrapped

#: the page under test is the full report, unless a test makes a checklist
pytestmark = pytest.mark.usefixtures("full_report")

FENCE = "```"


def _unfiltered(outputs: list[ModuleOutput], paper: pc.Paper | None) -> str:
    """The page without the filter: what it guards against."""
    return _html_page_of(_report_parts(outputs, paper))


@pytest.mark.parametrize(
    "text",
    [
        "p < .05 and x<1",
        "no markup at all",
        "<br>",
        "<BR/>",
        "<strong>bold</strong> and <code>x &lt;- 1</code>",
        "<a href='/tmp/run/package' target='_blank'>package</a>",
        '<a href="https://osf.io/abcde/" target="_blank" rel="noopener">osf</a>',
        '<a href="#data-check">down</a>',
        '<a href="mailto:someone@example.org">mail</a>',
        "<span title='Legacy .xls format: convert to .xlsx &amp; check'>xls</span>",
        '<span class="count red zero">0</span>',
        "<details open><summary>More</summary><p>text</p></details>",
        '<img src="data:image/png;base64,iVBORw0KGgo=" alt="chart" style="max-width:100%"/>',
        '<div style="max-height:20em;overflow:auto;">x</div>',
        '<span style="color:#c00;text-decoration:line-through">x</span>',
        '<pre style="line-height:1.4">x</pre>',
        '<span title="a<b">x</span>',
        "<b><i>x</i></b> and <B>y</b>",
    ],
)
def test_the_checks_own_markup_is_kept(text: str) -> None:
    assert inert_markup(text) == text


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("<img src=x onerror=alert(1)>.csv", "&lt;img src=x onerror=alert(1)>.csv"),
        ("<script>alert(1)</script>", "&lt;script>alert(1)&lt;/script>"),
        ("<b onmouseover=alert(1)>id</b>", "&lt;b onmouseover=alert(1)>id&lt;/b>"),
        ('<a href="javascript:alert(1)">x</a>', '&lt;a href="javascript:alert(1)">x&lt;/a>'),
        (
            '<a href="jav&#x61;script:alert(1)">x</a>',
            '&lt;a href="jav&#x61;script:alert(1)">x&lt;/a>',
        ),
        ('<a href="java\tscript:alert(1)">x</a>', '&lt;a href="java\tscript:alert(1)">x&lt;/a>'),
        (
            '<a href=" JavaScript&colon;alert(1)">x</a>',
            '&lt;a href=" JavaScript&colon;alert(1)">x&lt;/a>',
        ),
        (
            '<a href="https://ok"onclick="alert(1)">x</a>',
            '&lt;a href="https://ok"onclick="alert(1)">x&lt;/a>',
        ),
        ("<a/onclick=alert(1)>x</a>", "&lt;a/onclick=alert(1)>x&lt;/a>"),
        ("<svg:x/onmouseover=alert(1)>", "&lt;svg:x/onmouseover=alert(1)>"),
        ("<!--><img src=x onerror=alert(1)>-->", "&lt;!-->&lt;img src=x onerror=alert(1)>-->"),
        ("<iframe src=https://example.org>", "&lt;iframe src=https://example.org>"),
        ('<img src="https://example.org/t.png">', '&lt;img src="https://example.org/t.png">'),
        (
            '<img src="data:image/svg+xml;base64,PHN2Zz4=">',
            '&lt;img src="data:image/svg+xml;base64,PHN2Zz4=">',
        ),
        (
            '<div style="background:url(https://example.org)">x</div>',
            '&lt;div style="background:url(https://example.org)">x&lt;/div>',
        ),
        (
            '<span style="width:expression(alert(1))">x</span>',
            '&lt;span style="width:expression(alert(1))">x&lt;/span>',
        ),
        (  # a link laid over the whole page
            '<a href="https://example.org/" style="position:fixed;top:0;left:0">x</a>',
            '&lt;a href="https://example.org/" style="position:fixed;top:0;left:0">x&lt;/a>',
        ),
        (
            '<div style="color:red;margin-top:-50em">x</div>',
            '&lt;div style="color:red;margin-top:-50em">x&lt;/div>',
        ),
        (
            "<a target=evil href=https://example.org>x</a>",
            "&lt;a target=evil href=https://example.org>x&lt;/a>",
        ),
        ("</b onclick=1>", "&lt;/b onclick=1>"),
        ("<?php ?>", "&lt;?php ?>"),
        ("<!DOCTYPE html>", "&lt;!DOCTYPE html>"),
        ("<span title='x'>" + "a" * 5000 + "<b " + "c " * 3000 + ">", None),
    ],
)
def test_any_other_tag_is_written_as_text(text: str, shown: str | None) -> None:
    got = inert_markup(text)
    if shown is not None:
        assert got == shown
    page = look(got)
    assert page.problems == [], page.problems


def test_a_tag_longer_than_the_limit_is_text() -> None:
    text = "<span title='" + "x" * 5000 + "'>y</span>"
    assert inert_markup(text).startswith("&lt;span")


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("<b>x.csv", "&lt;b>x.csv"),
        ("<i>x.csv", "&lt;i>x.csv"),
        ("<b style=color:transparent>x.csv", "&lt;b style=color:transparent>x.csv"),
        ("<a href=http:evil.example>LOGIN HERE.csv", "&lt;a href=http:evil.example>LOGIN HERE.csv"),
        ("<details open>x.csv", "&lt;details open>x.csv"),
        ("</b>", "&lt;/b>"),
        ("</div></details></div>x.csv", "&lt;/div>&lt;/details>&lt;/div>x.csv"),
        # only properly nested pairs: the tag opened inside and not closed there is text
        ("<b><i>x</b></i>", "<b>&lt;i>x</b>&lt;/i>"),
        ("<ul><li>a<li>b</ul>", "<ul>&lt;li>a&lt;li>b</ul>"),
    ],
)
def test_a_tag_without_its_partner_is_text(text: str, shown: str) -> None:
    # a browser opens a tag left open again in every block after it: all of the page would be
    # bold, invisible or a link, and its tabs could not be opened
    assert inert_markup(text) == shown


def test_in_markdown_a_tags_partner_must_be_on_its_line() -> None:
    # each line of a report's text can end up in another block (a heading, a tab, a list item)
    text = "<b>a.csv\nb.csv</b>\n<strong>c.csv</strong>"
    shown = "&lt;b>a.csv\nb.csv&lt;/b>\n<strong>c.csv</strong>"
    assert _inert(text, lines=True).replace(_LT, "&lt;") == shown
    assert inert_markup(text) == text  # a table cell is one block: it holds what it opens


def test_a_tag_that_is_text_shows_its_values_as_text_too() -> None:
    # the tag is harmless, but it has no partner: written as text, the tag in its title would
    # be read as a tag
    text = "<span title='<img src=x onerror=alert(1) '>x.csv"
    got = inert_markup(text)
    assert got == "&lt;span title='&lt;img src=x onerror=alert(1) '>x.csv"
    assert look(got).problems == []


def _hostile_output() -> ModuleOutput:
    table = pd.DataFrame(
        {
            "File": ["<img src=x onerror=alert(1)>.csv", "plain.csv", None],
            "<i onclick=alert(2)>": ["<b onmouseover=alert(3)>id</b>", "x", "y"],
            "n": [1, 2, 3],
        }
    )
    return ModuleOutput(
        module="data_check",
        title="Data Check",
        section="general",
        summary_text="Found <img src=x onerror=alert(4)>.csv",
        report=[
            "Files: <img src=x onerror=alert(5)>.csv",
            ReportTable(data=table, maxrows=5, note="<i onclick=alert(6)>more</i>"),
            "::: {.panel-tabset}\n\n##### <img src=x onerror=alert(7)>.csv\n\nA file.\n\n:::",
        ],
        traffic_light="yellow",
    )


def test_inert_outputs_leave_the_outputs_as_they_were() -> None:
    raw = _hostile_output()
    (inert,) = _inert_outputs([raw])
    assert raw.summary_text == "Found <img src=x onerror=alert(4)>.csv"
    assert raw.report[1].data.iloc[0, 0] == "<img src=x onerror=alert(1)>.csv"
    assert inert.summary_text == f"Found {_LT}img src=x onerror=alert(4)>.csv"
    assert inert.report[1].data.iloc[0, 0] == f"{_LT}img src=x onerror=alert(1)>.csv"
    assert inert.report[1].data.columns[1] == f"{_LT}i onclick=alert(2)>"
    assert inert.report[1].data["n"].tolist() == [1, 2, 3]
    assert pd.isna(inert.report[1].data.iloc[2, 0])


def test_a_report_of_inert_outputs_runs_nothing_and_shows_the_names() -> None:
    raw = _hostile_output()
    assert look(_unfiltered([raw], None)).problems != []  # what this guards against
    html = inert_report_html([raw], None)
    page = look(html)
    assert page.problems == []
    assert page.scripts == 1  # the page's own
    for n in (1, 4, 5, 7):
        assert f"<img src=x onerror=alert({n})>.csv" in page.text
    assert "<b onmouseover=alert(3)>id</b>" in page.text  # (its </b> has no partner either)
    assert "\ufdd0" not in html and "\ufdd1" not in html


def test_an_escaped_table_is_not_escaped_twice() -> None:
    table = ReportTable(data=pd.DataFrame({"x": ["<b>"]}), escape=True)
    raw = ModuleOutput(module="m", title="M", section="general", report=[table])
    (inert,) = _inert_outputs([raw])
    assert inert.report[0] is table


def test_a_benign_packages_report_is_the_same_with_inert_outputs() -> None:
    from metacheck.datapackage import check_package
    from metacheck.module import run_session, use

    with use(allow_local=False), run_session():
        chain = list(check_package(pc.demofile("repo"), credentials=False))
    paper = None
    assert inert_report_html(chain, paper) == _unfiltered(chain, paper)


def test_a_benign_tables_report_is_the_same_with_inert_outputs() -> None:
    from metacheck.modules._data_check import dv_issue_cell
    from metacheck.report.blocks import scroll_table

    detail = "Values look like personal information in " + "email " * 35 + "and more"
    table = pd.DataFrame(
        {
            "Column": ["email", "age"],
            "Issues": [dv_issue_cell(["pii"], [detail]), "none"],
            "Label": pd.Series([None, None], dtype="str"),
            "Note": pd.Series([None, None], dtype="string"),
        }
    )
    shown = scroll_table(table, maxrows=5)
    out = ModuleOutput(module="data_check", title="Data Check", section="general", report=[shown])
    cut = shown.data["Issues"].iloc[0]
    assert "'>" in cut and cut.endswith(
        "</span>"
    )  # HTML-aware _report_table_limits keeps <span> closed
    assert inert_report_html([out], None) == _unfiltered([out], None)


@pytest.mark.parametrize(
    "cell",
    [
        "<b style=color:transparent>x.csv",
        "<a href=https://example.org>LOGIN HERE",
        "<span title=x>y.csv",
        "<b><i>x.csv",
    ],
)
def test_a_tag_left_open_in_a_cell_ends_with_its_cell(cell: str) -> None:
    table = ReportTable(data=pd.DataFrame({"File": [cell, "b.csv"], "n": [1, 2]}), maxrows=5)
    files = _files(["a.csv", "b.csv", "c.csv", "d.csv"])
    out = ModuleOutput(
        module="data_check",
        title="Data Check",
        section="general",
        report=[table, *files.report],
        traffic_light="yellow",
    )
    html = inert_report_html([out], None)
    assert tabsets(html) == [(4, 4)]
    assert wrapped(html) == 0
    assert look(html).problems == []


# -- a name in a report's tabs, summary and code -------------------------------------------


def _files(names: list[str]) -> ModuleOutput:
    """A module that shows files as the package checks do: a tab and a code block for each,
    and their names in the summary."""
    tabs = "\n\n".join(f"##### {n}\n\nThe file {n}.\n\n{FENCE}\n{n}\n{FENCE}" for n in names)
    return ModuleOutput(
        module="data_check",
        title="Data Check",
        section="general",
        summary_text="Found " + ", ".join(names),
        report=[f"::: {{.panel-tabset}}\n\n{tabs}\n\n:::"],
        traffic_light="yellow",
    )


@pytest.mark.parametrize(
    "name",
    [
        "<b>x.csv",
        "<i>x.csv",
        "<b style=color:transparent>x.csv",
        "<a href=http:evil.example>LOGIN HERE.csv",
        "<div style=color:red>x.csv",
        "</div></div>x.csv",
        # markdown makes the partner text: a code span, a backslash
        "<b style=color:transparent>x `</b>`.csv",
        "<b style=color:transparent>x \\</b>.csv",
    ],
)
def test_a_tag_left_open_in_a_name_does_not_take_in_the_page(name: str) -> None:
    names = ["a.csv", name, "b.csv", "c.csv"]
    raw = _unfiltered([_files(names)], None)
    assert tabsets(raw) != [(4, 4)] or wrapped(raw) > 0  # what this guards against
    html = inert_report_html([_files(names)], None)
    assert tabsets(html) == [(4, 4)]  # each tab can be opened, as without the name
    assert wrapped(html) == 0
    assert look(html).problems == []
    assert len(re.findall(r"<b[ >]", html)) == html.count("</b>")


def test_a_tag_left_open_in_raw_html_does_not_take_in_the_page() -> None:
    # alone on its line, a tag is a block of raw HTML, whose tags markdown leaves as they are
    out = _files(["a.csv", "b.csv"])
    out.report = ["Files:\n\n- <b style=color:transparent>\n- a.csv\n\n" + out.report[0]]
    assert wrapped(_unfiltered([out], None)) > 0  # what this guards against
    html = inert_report_html([out], None)
    assert tabsets(html) == [(2, 2)]
    assert wrapped(html) == 0


def test_a_markdown_image_in_a_name_loads_nothing() -> None:
    name = "![i](http:evil.example).csv"
    assert "<img" in _unfiltered([_files(["a.csv", name])], None)  # without
    html = inert_report_html([_files(["a.csv", name])], None)
    page = look(html)
    assert page.problems == []
    assert "<img" not in html.split("<body", 1)[1]
    # the tab, its text and code, and the summary (in the list and the module's section)
    assert page.text.count(name) == 5


def test_a_chart_the_checks_draw_stays() -> None:
    chart = '<img src="data:image/png;base64,iVBORw0KGgo=" alt="chart" style="max-width:100%"/>'
    out = ModuleOutput(module="m", title="M", section="general", report=[chart])
    assert chart in inert_report_html([out], None)


def test_a_name_in_a_code_block_is_shown_as_it_is() -> None:
    name = "<img src=x onerror=XSSa>.csv"
    html = inert_report_html([_files(["a.csv", name])], None)
    assert "<code>&lt;img src=x onerror=XSSa&gt;.csv\n</code>" in html
    assert "&amp;lt;" not in html
    assert look(html).text.count(name) == 5


# -- values that are not text ----------------------------------------------------------------

HOSTILE = "<img src=x onerror=alert(1)>"


@pytest.mark.parametrize(
    "cell",
    [
        [HOSTILE, "x"],
        np.array([HOSTILE, "x"]),
        {"name": HOSTILE},
        pd.DataFrame({"x": [HOSTILE]}),
        ("<b>", "x"),
    ],
    ids=["list", "array", "dict", "frame", "tuple"],
)
def test_a_cell_that_is_not_text_is_filtered_as_it_is_shown(cell: object) -> None:
    data = pd.DataFrame({"file": ["a.csv"], "what": [None]}).astype(object)
    data.at[0, "what"] = cell
    out = ModuleOutput(
        module="m", title="M", section="general", report=[ReportTable(data=data, maxrows=5)]
    )
    assert look(inert_report_html([out], None)).problems == []


def test_a_categorical_column_is_filtered() -> None:
    data = pd.DataFrame({"file": pd.Categorical([HOSTILE, "a.csv"]), "n": [1, 2]})
    out = ModuleOutput(
        module="m", title="M", section="general", report=[ReportTable(data=data, maxrows=5)]
    )
    assert look(_unfiltered([out], None)).problems != []
    page = look(inert_report_html([out], None))
    assert page.problems == []
    assert HOSTILE in page.text


@pytest.mark.parametrize("field", ["summary_text", "report"])
@pytest.mark.parametrize(
    "value",
    [{HOSTILE: 1, "b": 2}, [HOSTILE, "<b>x"], np.array([HOSTILE])],
    ids=["dict", "list", "array"],
)
def test_a_summary_or_report_that_is_not_text_is_filtered(field: str, value: object) -> None:
    out = ModuleOutput(module="m", title="M", section="general", traffic_light="yellow")
    setattr(out, field, value)
    assert look(inert_report_html([out], None)).problems == []


def test_a_title_is_filtered() -> None:
    out = ModuleOutput(module="m", title=f"Check {HOSTILE} <b>", section="general", report="x")
    assert look(_unfiltered([out], None)).problems != []
    html = inert_report_html([out], None)
    assert look(html).problems == []
    assert wrapped(html) == 0


# -- the renderer ---------------------------------------------------------------------------


def test_a_bracketed_span_gets_no_event_handler() -> None:
    html = markdown_to_html("[x]{onclick=alert(1) .c title=t STYLE=color:red data-k=v}")
    assert html.strip() == (
        '<p><span class="c" data-onclick="alert(1)" title="t" data-STYLE="color:red" '
        'data-k="v">x</span></p>'
    )
    assert look(html).problems == []


def test_a_table_mark_without_its_table_stays_a_comment() -> None:
    slots = TableSlots()
    slots(ReportTable(data=pd.DataFrame({"x": [1]})))
    html = slots.fill("<p>a</p><!--pytacheck-table-0--><!--pytacheck-table-9-->")
    assert html.startswith("<p>a</p><div")
    assert html.endswith("</div><!--pytacheck-table-9-->")


def test_a_callouts_classes_stay_in_their_attribute() -> None:
    html = markdown_to_html('::: {.callout-note ."autofocus}\nbody\n:::\n')
    assert 'class="callout callout-note &quot;autofocus"' in html


def test_inline_tags_are_paired_only_for_untrusted_text() -> None:
    from metacheck.report.render import untrusted_markup

    text = "a <b>b `</b>`"
    assert "<b>b" in markdown_to_html(text)  # a paper's report is as it was
    with untrusted_markup():
        assert "&lt;b&gt;b" in markdown_to_html(text)
    assert "<b>b" in markdown_to_html(text)


class _Name(str):
    """A tag's name that counts how often it is compared with another."""

    compared = 0

    def __eq__(self, other: object) -> bool:
        _Name.compared += 1
        return str.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        _Name.compared += 1
        return str.__ne__(self, other)

    __hash__ = str.__hash__


N = 2_000


@pytest.mark.parametrize(
    ("text", "lines", "kept"),
    [
        # no closing tag has an open partner
        ("<b>" * N + "</i>" * N, False, ["b"] * N),
        # a pair closes a tag opened inside it, which no later closing tag may find
        ("<b>" * N + "<u><i></u>" + "</i>" * N, False, ["b"] * N + ["u", "u"]),
        # the line break ends what was open, which no later closing tag may find
        ("<i>\n" + "<b>" * N + "</i>" * N, True, []),
    ],
    ids=["no partner", "closed inside a pair", "closed by a line break"],
)
def test_pairing_compares_each_tag_with_only_a_few_others(
    text: str, lines: bool, kept: list[str]
) -> None:
    # a search of every open tag for each closing tag would make N * N comparisons
    tags = [
        _Tag(m.start(), m.end(), _Name(m.group(2)), m.group(1) == "/")
        for m in re.finditer(r"<(/?)([a-z]+)>", text)
    ]
    _Name.compared = 0
    _pair(tags, text, lines, cell=not lines)
    assert _Name.compared <= 10 * len(tags)
    assert [t.name for t in tags if t.kept] == kept


def _cpu_seconds(work: Callable[[], object], tries: int = 3) -> float:
    """The least CPU time that this thread spends on *work*, of *tries* runs of it.

    The thread's CPU time, not wall time nor the whole process's: a busy host, and other threads
    of the test process, must not fail a complexity check. The garbage collector is off while
    *work* runs, as a full collection costs time in proportion to all the objects of the process,
    not to the work measured.
    """
    enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        took = []
        for _ in range(tries):
            start = time.thread_time()
            work()
            took.append(time.thread_time() - start)
    finally:
        if enabled:
            gc.enable()
    return min(took)


def _paired_in_markdown(text: str, tries: int = 3) -> tuple[float, list[str]]:
    """The CPU time that pairing the inline tags of *text* takes, and the tags it keeps."""
    from metacheck.report.render import _markdown, _paired_html_rule

    # parsed before the time is taken, once for each run (a run changes the tokens); outside
    # untrusted_markup(), the rule pairs nothing
    states = [SimpleNamespace(tokens=_markdown().parse(text)) for _ in range(tries)]
    pending = iter(states)
    with untrusted_markup():
        took = _cpu_seconds(lambda: _paired_html_rule(next(pending)), tries)
    children = [c for t in states[0].tokens if t.type == "inline" for c in t.children or []]
    return took, [c.content for c in children if c.type == "html_inline"]


MANY = 20_000


@pytest.mark.parametrize(
    ("hostile", "kept"),
    [
        ("<b>" * MANY + "</i>" * MANY, []),
        ("<b>" * MANY + "<u><i></u>" + "</i>" * MANY, ["<u>", "</u>"]),
    ],
    ids=["no partner", "closed inside a pair"],
)
def test_markdowns_inline_tags_are_paired_in_linear_time(hostile: str, kept: list[str]) -> None:
    took, left = _paired_in_markdown(hostile)
    usual, _ = _paired_in_markdown("<b></b>" * MANY)
    assert took < 4 * usual + 0.5
    assert left == kept


def test_a_csv_headers_tags_without_partners_cost_no_more_than_paired_ones() -> None:
    # the report shows a CSV's column names uncut: a zip of a few hundred bytes can hold a
    # header of tens of thousands of tags
    def page(name: str) -> str:
        table = ReportTable(data=pd.DataFrame({"id": [1], name: [2]}))
        out = ModuleOutput(
            module="data_check", title="Data Check", section="general", report=[table]
        )
        return inert_report_html([out], None)

    hostile = "<b>" * MANY + "</i>" * MANY
    took = _cpu_seconds(lambda: page(hostile))
    assert took < 4 * _cpu_seconds(lambda: page("<b></b>" * MANY)) + 0.5
    assert page(hostile).count("&lt;/i>") == MANY  # shown as text


@pytest.mark.parametrize("kind", ["full", "simple", "checklist"])
def test_the_text_of_a_paper_cannot_change_its_report(tmp_path: Path, kind: str) -> None:
    tags = "<script>hide()</script> <img src=x onerror=hide()> <b>p < .05</b>"
    paper = pc.test_paper([f"The authors declare a conflict of interest. {tags}"])
    page = tmp_path / "report.html"
    modules = ["coi_check"]
    pc.report(paper, modules=modules, output_file=page, output_format="html", report_type=kind)
    html = page.read_text(encoding="utf-8")
    assert look(html).problems == []
    assert "<script>hide" not in html
    assert "hide()" in look(html).text
    assert "<b>p < .05</b>" in html


def test_a_checklist_shows_the_names_of_files_and_checks_as_text() -> None:
    name = "<img src=x onerror=hide()>.csv"
    checks = pd.DataFrame({"status": ["fix"], "title": ["Names"], "found": [f"Found {name}"]})
    out = ModuleOutput(
        module="data_check",
        title="Data Check",
        section="general",
        report=[f"The file {name}."],
        traffic_light="yellow",
        extras={"checks": checks, "intro": f"About {name}", "checklist_section": f"More on {name}"},
    )
    for given in ([out], {"data_check": out}, out):
        html = checklist_html(given)
        assert look(html).problems == []
        assert look(html).text.count(name) == 4  # and in the module's own report


_ALL_REPORT_TYPES = ("full", "brief", "simple", "simple_brief", "checklist")
_LIVE_ONERROR_RE = re.compile(r"<[^>]*\bonerror\s*=", re.IGNORECASE)


def _assert_safe_report(html: str, kind: str, *, extra_scripts: int = 0) -> None:
    page = look(html)
    expected_scripts = (1 if kind in ("full", "brief") else 0) + extra_scripts
    assert page.problems == [], f"{kind}: {page.problems}"
    assert page.scripts == expected_scripts, f"{kind}: got {page.scripts} scripts"
    assert "<script>alert" not in html
    assert _LIVE_ONERROR_RE.search(html) is None
    assert "\ufdd0" not in html and "\ufdd1" not in html and "\ufffd" not in html


@pytest.mark.parametrize("kind", _ALL_REPORT_TYPES)
@pytest.mark.parametrize(
    "bad_title",
    [
        'A"\n---\n<script>alert(1)</script>\n',
        "</style><script>alert(1)</script><style>",
        "Title\n\n![tracker](https://evil.example/track.png)",
        "<img src=x onerror=alert(1)>",
    ],
    ids=["yaml-breakout", "style-breakout", "blank-line-md-img", "img-onerror"],
)
def test_paper_title_cannot_inject_into_any_report(kind: str, bad_title: str) -> None:
    from metacheck.report.report import report_html

    paper = pc.test_paper(["The authors declare a conflict of interest."])
    paper.info = paper.info.assign(title=pd.Series([bad_title], dtype="string"))
    out = ModuleOutput(
        module="coi_check",
        title="COI Check",
        section="general",
        traffic_light="yellow",
        summary_text="Found a statement.",
        report=["Found a statement."],
    )
    html = report_html([out], paper, report_type=kind)
    _assert_safe_report(html, kind)


@pytest.mark.parametrize("kind", _ALL_REPORT_TYPES)
def test_paper_doi_cannot_inject_into_any_report(kind: str) -> None:
    from metacheck.report.report import report_html

    bad_doi = "10.1234/x)<script>alert(1)</script>('<img src=x onerror=alert(1)>"
    paper = pc.test_paper(["Hello."])
    paper.info = paper.info.assign(doi=pd.Series([bad_doi], dtype="string"))
    out = ModuleOutput(
        module="coi_check",
        title="COI Check",
        section="general",
        traffic_light="yellow",
        summary_text="Found.",
        report=["Found."],
    )
    html = report_html([out], paper, report_type=kind)
    _assert_safe_report(html, kind)
    # Normal DOI remains untouched and linked cleanly in non-checklist reports
    clean = pc.test_paper(["Hello."])
    clean.info = clean.info.assign(doi=pd.Series(["10.1177/0956797613520608"], dtype="string"))
    clean_html = report_html([out], clean, report_type=kind)
    _assert_safe_report(clean_html, kind)
    assert "10.1177/0956797613520608" in clean_html


def test_checklist_explicit_title_subtitle_and_repository_cannot_inject() -> None:
    out = ModuleOutput(
        module="coi_check",
        title="COI Check",
        section="general",
        traffic_light="yellow",
        summary_text="Found.",
        report=["Found."],
    )
    bad_sub = "Sub\n---\n<script>alert(1)</script>\n<img src=x onerror=alert(1)>"
    bad_title = "{{META}}\n---\n<script>alert(1)</script><img src=x onerror=alert(1)>"
    bad_repo = "repo\n\n![tracker](https://evil.example/track.png)<script>alert(1)</script>"

    for html in (
        checklist_html([out], subtitle=bad_sub),
        checklist_html([out], title=bad_title, subtitle=bad_sub),
        checklist_html([out], repository=bad_repo),
    ):
        _assert_safe_report(html, "checklist")


@pytest.mark.parametrize("kind", _ALL_REPORT_TYPES)
def test_extraction_banner_metadata_cannot_inject_into_any_report(kind: str) -> None:
    from metacheck.report.report import report_html

    paper = pc.test_paper(["Hello."])
    paper.info = paper.info.assign(
        language=pd.Series(
            ["<script>alert(1)</script><img src=x onerror=alert(1)>"], dtype="string"
        )
    )
    paper["extraction"] = {
        "warnings": [
            {
                "code": "OCR_FAILED",
                "message": "<img src=x onerror=alert(1)>\n:::\n![x](https://evil.example/a.png)",
            }
        ],
        "fields": {"<script>alert(2)</script>": {"state": "failed"}},
    }
    out = ModuleOutput(
        module="coi_check",
        title="COI Check",
        section="general",
        traffic_light="yellow",
        summary_text="Found.",
        report=["Found."],
    )
    html = report_html([out], paper, report_type=kind)
    _assert_safe_report(html, kind)


@pytest.mark.parametrize("kind", _ALL_REPORT_TYPES)
def test_brief_report_tables_cannot_inject_html_or_markdown_images(kind: str) -> None:
    from metacheck.report.report import report_html

    esc_tbl = ReportTable(
        data=pd.DataFrame(
            {
                "File": [
                    "<script>alert(1)</script><img src=x onerror=alert(1)>",
                    ["<script>alert(2)</script>"],
                ],
                "Status": ["bad", "bad"],
            }
        ),
        escape=True,
    )
    raw_tbl = ReportTable(
        data=pd.DataFrame(
            {"File": ["![tracker](https://evil.example/track.png)"], "Status": ["bad"]}
        ),
        escape=False,
    )
    out = ModuleOutput(
        module="m",
        title="M",
        section="general",
        traffic_light="yellow",
        summary_text="Found.",
        report=[esc_tbl, raw_tbl],
    )
    html = report_html([out], None, report_type=kind)
    _assert_safe_report(html, kind)


def test_checklist_file_tree_from_data_check_report_is_not_double_filtered() -> None:
    name = "<img src=x onerror=alert(1)>.csv"
    dc = ModuleOutput(
        module="data_check",
        title="Data Check",
        section="general",
        traffic_light="yellow",
        summary_text="Files.",
        report=["Intro.", "#### Data Tree", f"File {name}"],
    )
    html = checklist_html([dc])
    _assert_safe_report(html, "checklist")
    assert name in look(html).text


def test_include_highlights_escapes_script_close_and_html_comments() -> None:
    import json

    from metacheck.report.report import report_html

    payload_text = "</script><!--<script>alert(1)</script>"
    paper = pc.test_paper([f"The effect was marginally significant (p = .07) {payload_text}."])
    paper["text"] = paper["text"].assign(page_number=pd.Series([1], dtype="Int64"))
    paper["extraction"] = {
        "pages": [{"page_number": 1, "width": 600.0, "height": 800.0}],
        "text_regions": [
            {
                "text_id": 1,
                "page_number": 1,
                "bbox": [0.0, 0.0, 100.0, 100.0],
                "region_type": "text",
            }
        ],
    }
    mo = pc.module_run(paper, "marginal")
    html = report_html([mo], paper, include_highlights=True)
    _assert_safe_report(html, "full", extra_scripts=1)
    m = re.search(
        r'<script type="application/json" id="mc-pdf-highlights">(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert m is not None
    assert "</script>" not in m.group(1) and "<!--" not in m.group(1)
    assert payload_text in json.loads(m.group(1))[0]["snippet"]
