"""metacheck.report.inert: a package's names and contents are shown in a report, never run."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import ModuleOutput
from metacheck.report.blocks import ReportTable
from metacheck.report.inert import inert_markup, inert_outputs
from metacheck.report.render import TableSlots, markdown_to_html
from metacheck.report.report import render_module_outputs
from tests.report.page_safety import look


@pytest.mark.parametrize(
    "text",
    [
        "p < .05 and x<1",
        "no markup at all",
        "<br>",
        "<BR/>",
        "</b>",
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
    ],
)
def test_the_checks_own_markup_is_kept(text: str) -> None:
    assert inert_markup(text) == text


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("<img src=x onerror=alert(1)>.csv", "&lt;img src=x onerror=alert(1)>.csv"),
        ("<script>alert(1)</script>", "&lt;script>alert(1)&lt;/script>"),
        ("<b onmouseover=alert(1)>id</b>", "&lt;b onmouseover=alert(1)>id</b>"),
        ('<a href="javascript:alert(1)">x</a>', '&lt;a href="javascript:alert(1)">x</a>'),
        ('<a href="jav&#x61;script:alert(1)">x</a>', '&lt;a href="jav&#x61;script:alert(1)">x</a>'),
        ('<a href="java\tscript:alert(1)">x</a>', '&lt;a href="java\tscript:alert(1)">x</a>'),
        (
            '<a href=" JavaScript&colon;alert(1)">x</a>',
            '&lt;a href=" JavaScript&colon;alert(1)">x</a>',
        ),
        (
            '<a href="https://ok"onclick="alert(1)">x</a>',
            '&lt;a href="https://ok"onclick="alert(1)">x</a>',
        ),
        ("<a/onclick=alert(1)>x</a>", "&lt;a/onclick=alert(1)>x</a>"),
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
            '&lt;div style="background:url(https://example.org)">x</div>',
        ),
        (
            '<span style="width:expression(alert(1))">x</span>',
            '&lt;span style="width:expression(alert(1))">x</span>',
        ),
        (  # a link laid over the whole page
            '<a href="https://example.org/" style="position:fixed;top:0;left:0">x</a>',
            '&lt;a href="https://example.org/" style="position:fixed;top:0;left:0">x</a>',
        ),
        (
            '<div style="color:red;margin-top:-50em">x</div>',
            '&lt;div style="color:red;margin-top:-50em">x</div>',
        ),
        (
            "<a target=evil href=https://example.org>x</a>",
            "&lt;a target=evil href=https://example.org>x</a>",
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
    (inert,) = inert_outputs([raw])
    assert raw.summary_text == "Found <img src=x onerror=alert(4)>.csv"
    assert raw.report[1].data.iloc[0, 0] == "<img src=x onerror=alert(1)>.csv"
    assert inert.summary_text == "Found &lt;img src=x onerror=alert(4)>.csv"
    assert inert.report[1].data.iloc[0, 0] == "&lt;img src=x onerror=alert(1)>.csv"
    assert inert.report[1].data.columns[1] == "&lt;i onclick=alert(2)>"
    assert inert.report[1].data["n"].tolist() == [1, 2, 3]
    assert pd.isna(inert.report[1].data.iloc[2, 0])


def test_a_report_of_inert_outputs_runs_nothing_and_shows_the_names() -> None:
    raw = _hostile_output()
    assert look(render_module_outputs([raw], None)).problems != []  # what this guards against
    page = look(render_module_outputs(inert_outputs([raw]), None))
    assert page.problems == []
    assert page.scripts == 1  # the page's own
    for n in (1, 4, 5, 7):
        assert f"<img src=x onerror=alert({n})>.csv" in page.text
    assert "<b onmouseover=alert(3)>id" in page.text  # (its </b> is a tag of no use)


def test_an_escaped_table_is_not_escaped_twice() -> None:
    table = ReportTable(data=pd.DataFrame({"x": ["<b>"]}), escape=True)
    raw = ModuleOutput(module="m", title="M", section="general", report=[table])
    (inert,) = inert_outputs([raw])
    assert inert.report[0] is table


def test_a_benign_packages_report_is_the_same_with_inert_outputs() -> None:
    from metacheck.datapackage import check_package
    from metacheck.module import run_session, use

    with use(allow_local=False), run_session():
        chain = list(check_package(pc.demofile("repo"), credentials=False))
    paper = None
    assert render_module_outputs(inert_outputs(chain), paper) == render_module_outputs(chain, paper)


def test_a_bracketed_span_gets_no_event_handler() -> None:
    html = markdown_to_html("[x]{onclick=alert(1) .c title=t STYLE=color:red data-k=v}")
    assert html.strip() == (
        '<p><span class="c" data-onclick="alert(1)" title="t" data-STYLE="color:red" '
        'data-k="v">x</span></p>'
    )
    assert look(html).problems == []


def test_a_table_mark_without_its_table_stays_a_comment() -> None:
    slots = TableSlots()
    assert slots.fill("<p>a</p><!--pytacheck-table-9-->") == "<p>a</p><!--pytacheck-table-9-->"


def test_a_callouts_classes_stay_in_their_attribute() -> None:
    html = markdown_to_html('::: {.callout-note ."autofocus}\nbody\n:::\n')
    assert 'class="callout callout-note &quot;autofocus"' in html
