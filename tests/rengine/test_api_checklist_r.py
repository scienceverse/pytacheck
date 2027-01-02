"""``report_style=checklist`` on ``POST /paper/check`` (fake R and real R)."""

from __future__ import annotations

import base64
import http.server
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import types
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck import rengine
from metacheck.api.app import create_app
from metacheck.rengine import _checklist
from metacheck.rengine._checklist import CSP

SIX = ["power", "marginal", "stat_check", "stat_effect_size", "stat_p_exact", "stat_p_nonsig"]
ANSWER = Path(__file__).resolve().parent / "data" / "r_six_modules.json"
#: elements no checklist page may hold
UNSAFE_TAGS = {
    "script", "iframe", "frame", "object", "embed", "form", "input", "svg", "math", "link",
    "base", "template", "noscript", "textarea",
}  # fmt: skip


class Page(HTMLParser):
    """What a page holds: its elements, their attributes, its text and its style elements."""

    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: set[str] = set()
        self.attrs: list[tuple[str, str, str]] = []
        self.styles = 0
        self.text: list[str] = []
        self.feed(page)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.add(tag)
        self.styles += tag == "style"
        self.attrs += [(tag, name, value or "") for name, value in attrs]

    def handle_data(self, data: str) -> None:
        self.text.append(data)

    def assert_safe(self) -> None:
        """No script or frame, no event handler, links and images that fetch nothing."""
        assert self.tags & UNSAFE_TAGS == set()
        assert self.styles == 2  # the page's own and the template's
        for tag, name, value in self.attrs:
            assert not name.startswith("on"), (tag, name, value)
            low = value.strip().lower()
            if name == "href":
                assert not low.startswith(("javascript:", "vbscript:", "data:")), value
            if name == "src":
                assert tag == "img" and low.startswith(
                    ("data:image/png;", "data:image/jpeg;", "data:image/gif;", "data:image/webp;")
                ), value
            if name == "style":
                assert "url(" not in low and "position" not in low, value
        assert ("meta", "content", CSP) in self.attrs


class Classes(HTMLParser):
    """A page's elements (tag and classes), its ids, and each text with the classes of the
    elements around it."""

    VOID = frozenset({"br", "col", "hr", "img", "wbr", "meta", "input"})

    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=True)
        self.open: list[tuple[str, list[str]]] = []
        self.elements: list[tuple[str, list[str]]] = []
        self.ids: list[str] = []
        self.texts: list[tuple[str, set[str]]] = []
        self.feed(page)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        classes = (found.get("class") or "").split()
        self.elements.append((tag, classes))
        if found.get("id"):
            self.ids.append(str(found["id"]))
        if tag not in self.VOID:
            self.open.append((tag, classes))

    def handle_endtag(self, tag: str) -> None:
        for at in range(len(self.open) - 1, -1, -1):
            if self.open[at][0] == tag:
                del self.open[at:]
                break

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.texts.append((data, {name for _, names in self.open for name in names}))

    def count(self, tag: str, name: str) -> int:
        return sum(1 for t, names in self.elements if t == tag and name in names)

    def around(self, text: str) -> set[str]:
        """The classes of the elements around the (first) text that holds *text*."""
        return next(names for data, names in self.texts if text in data)


def upload() -> dict:
    return {"file": ("paper.json", pc.demofile("json").read_bytes(), "application/json")}


@pytest.fixture
def client(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    return TestClient(create_app())


@pytest.fixture
def real_r(monkeypatch: pytest.MonkeyPatch) -> rengine.REngineInfo:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    monkeypatch.setattr(rengine, "_INFO", {})
    try:
        return rengine.info()
    except rengine.REngineError as exc:
        pytest.skip(f"R metacheck cannot run here: {exc}")


@pytest.fixture
def isolated(real_r: rengine.REngineInfo) -> rengine.Isolation:
    iso = rengine.isolation()
    if not (iso.on and rengine._is_root()):
        pytest.skip(
            "needs root, METACHECK_R_RUN_USER, METACHECK_R_RUN_DIR and an Rscript that drops to "
            "the run user (ci/r-engine/run-tests.sh)"
        )
    return iso


# -- validation (fake R / Python) -----------------------------------------------------


def test_checklist_validation_rejects_python_engine(client: TestClient) -> None:
    r = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "python", "modules": "marginal", "report_style": "checklist"},
    )
    assert r.status_code == 400
    assert "engine=r" in r.json()["error"]

    # default engine is python: also rejected
    r_default = client.post(
        "/paper/check",
        files=upload(),
        data={"modules": "marginal", "report_style": "checklist"},
    )
    assert r_default.status_code == 400
    assert "engine=r" in r_default.json()["error"]


def test_checklist_validation_rejects_report_false(client: TestClient) -> None:
    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": "marginal",
            "report": "false",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 400
    assert "report=true" in r.json()["error"]


@pytest.mark.parametrize("engine", ["python", "r"])
def test_unknown_report_style_returns_400(client: TestClient, engine: str) -> None:
    r = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": engine, "modules": "marginal", "report_style": "quarto"},
    )
    assert r.status_code == 400
    assert "Invalid report_style: quarto" in r.json()["error"]


def test_report_style_used_for_default_and_report_false(client: TestClient) -> None:
    py_with = client.post(
        "/paper/check", files=upload(), data={"engine": "python", "modules": "marginal"}
    )
    assert py_with.status_code == 200
    assert py_with.json()["report_style_used"] == "pytacheck"

    py_without = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "python", "modules": "marginal", "report": "false"},
    )
    assert py_without.status_code == 200
    assert py_without.json()["report_html"] == ""
    # present, and null: no page was made
    assert "report_style_used" in py_without.json()
    assert py_without.json()["report_style_used"] is None

    r_with = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal", "report_style": "pytacheck"},
    )
    assert r_with.status_code == 200
    assert r_with.json()["report_style_used"] == "pytacheck"

    r_without = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal", "report": "false"},
    )
    assert r_without.status_code == 200
    assert r_without.json()["report_html"] == ""
    assert "report_style_used" in r_without.json()
    assert r_without.json()["report_style_used"] is None


# -- checklist success & fallback (fake R) --------------------------------------------


def test_checklist_success_with_fake_r(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_path = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen_path))
    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "2097152")

    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": "marginal,stat_check",
            "report": "true",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report_style_used"] == "checklist"
    assert body["chain"] is False
    assert body["modules_run"] == ["marginal", "stat_check"]
    page = body["report_html"]
    assert "mc-main" in page
    assert "Checklist for paper.json" in page
    assert "<script" not in page.lower()
    # the page around run.R's fragment: its title, the template's style sheet and a policy
    # that allows no script and no request
    assert "<title>MetaCheck Report: To Err is Human</title>" in page
    assert "<style>body { color: #262624; }</style>" in page
    assert f'content="{CSP}"' in page
    # structured module outputs and table blocks stay intact
    assert body["results"]["marginal"]["table"] == [
        {"text": "a", "p": 0.04},
        {"text": None, "p": None},
    ]
    assert body["results"]["marginal"]["report"][1] == [{"x": "cell"}]

    seen = json.loads(seen_path.read_text(encoding="utf-8"))
    assert seen["request"]["report_style"] == "checklist"
    assert seen["request"]["checklist_max_bytes"] == 2097152
    assert seen["request"]["chain"] is False
    # Pandoc's time is bounded, also by what is left of the run's limit (R_TIMEOUT, 240)
    assert seen["request"]["checklist_seconds"] == rengine.CHECKLIST_SECONDS == 30
    assert seen["request"]["time_limit"] == 240
    # the marks of the modules' text: a new nonce for each run, which no paper can know
    assert re.fullmatch("[0-9a-f]{32}", seen["request"]["checklist_nonce"])


@pytest.mark.parametrize(
    "mode", ["fail", "empty", "oversize", "r_oversize", "unsafe_css", "remote_css", "unpaired"]
)
def test_checklist_fallback_to_pytacheck_layout(
    client: TestClient,
    mode: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("FAKE_R_CHECKLIST_MODE", mode)
    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "2048")

    with caplog.at_level(logging.WARNING, logger="pytacheck.api"):
        r = client.post(
            "/paper/check",
            files=upload(),
            data={
                "engine": "r",
                "modules": "marginal,stat_check",
                "report": "true",
                "report_style": "checklist",
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report_style_used"] == "pytacheck"
    assert "<html" in body["report_html"].lower()
    assert "9.9.9 (R metacheck on R 4.5.3" in body["report_html"]
    assert body["results"]["marginal"]["table"] == [
        {"text": "a", "p": 0.04},
        {"text": None, "p": None},
    ]
    assert any("falling back to pytacheck layout" in rec.getMessage() for rec in caplog.records)


def test_checklist_page_is_sanitized_before_it_is_reported(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # paper text reaches the fragment run.R makes: what it could hold is taken out before the
    # page is reported as the checklist
    monkeypatch.setenv("FAKE_R_CHECKLIST_MODE", "untrusted")
    r = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal", "report_style": "checklist"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report_style_used"] == "checklist"
    page = body["report_html"]
    found = Page(page)
    found.assert_safe()
    shown = page.split("</head>", 1)[1]
    assert "alert(" not in shown and "127.0.0.1" not in shown and "/etc/passwd" not in shown
    assert "<!--" not in shown and "display: none" not in shown and "svg+xml" not in shown
    # what is fine stays: the logo, the link to a section, the text around what was removed
    assert ("img", "src", "data:image/png;base64,iVBORw0KGgo=") in found.attrs
    assert ("a", "href", "#fix") in found.attrs
    assert ("div", "style", "max-height:2em;overflow:auto") in found.attrs
    assert "Checklist for paper.json" in "".join(found.text)
    # the title is text, escaped
    assert "<title>T &lt;/title&gt;&lt;script&gt;alert(0)&lt;/script&gt;</title>" in page


def test_module_text_on_the_checklist_page_cannot_pass_for_the_template(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a paper's sentence in a module's details closes the template's elements and adds a
    # check, a tag, a section heading and an id of its own; between the marks of the run's
    # nonce it is sanitized on its own, without the template's classes and ids
    monkeypatch.setenv("FAKE_R_CHECKLIST_MODE", "spoof")
    r = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal", "report_style": "checklist"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["report_style_used"] == "checklist"
    tree = Classes(r.json()["report_html"].split("</head>", 1)[1])
    assert tree.count("div", "check") == 1 and tree.count("span", "tag") == 1
    assert tree.ids == []  # the paper's id="fix" is gone
    # the paper's text is still there, inside the template's check and its fold
    assert tree.around("SPOOFED") == {"check", "fix", "fold"}
    assert tree.around("SPOOFID") == {"check", "fix", "fold"}
    assert ("a", ["uri"]) in tree.elements  # a class that is not the template's stays


def test_a_refused_report_style_does_not_wait_for_the_r_slot(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # a request R would never run is refused at once, also while R is busy: it does not
    # wait for an R slot (and is not answered engine_busy)
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "4")
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "0.5")
    with TestClient(create_app()) as busy_client:
        first: dict[str, object] = {}

        def hold_the_slot() -> None:
            first["r"] = busy_client.post(
                "/paper/check", files=upload(), data={"engine": "r", "modules": "marginal"}
            )

        thread = threading.Thread(target=hold_the_slot)
        thread.start()
        deadline = time.monotonic() + 20
        while not (log.exists() and "start" in log.read_text()):
            assert time.monotonic() < deadline, "R never started"
            time.sleep(0.05)
        for fields, error in (
            ({"report": "false", "report_style": "checklist"}, "requires report=true"),
            ({"report_style": "quarto"}, "Invalid report_style: quarto"),
        ):
            r = busy_client.post(
                "/paper/check",
                files=upload(),
                data={"engine": "r", "modules": "marginal", **fields},
            )
            assert r.status_code == 400, r.text
            assert error in r.json()["error"]
        assert "end" not in log.read_text()  # answered while R still ran
        thread.join(30)
    assert getattr(first["r"], "status_code", None) == 200


def test_rengine_run_checklist_helpers(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r_run = rengine.run(
        pc.demofile("json"),
        ["marginal"],
        chain=False,
        report_style="checklist",
        report_max_bytes=4096,
    )
    assert r_run.report_html is not None and "mc-main" in r_run.report_html
    assert r_run.report_error is None
    assert r_run.report_seconds == pytest.approx(0.125)

    monkeypatch.setenv("FAKE_R_CHECKLIST_MODE", "oversize")
    over = rengine.run(
        pc.demofile("json"),
        ["marginal"],
        chain=False,
        report_style="checklist",
        report_max_bytes=1024,
    )
    assert over.report_html is None
    assert over.report_error is not None and "exceeds cap (1024 bytes)" in over.report_error

    with pytest.raises(ValueError, match="Invalid report_style"):
        rengine.run(pc.demofile("json"), ["marginal"], report_style="bogus")

    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "not-a-number")
    assert rengine.checklist_max_bytes() == rengine.CHECKLIST_MAX_BYTES
    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "-10")
    assert rengine.checklist_max_bytes() == rengine.CHECKLIST_MAX_BYTES


# -- real R checklist tests -----------------------------------------------------------


@pytest.mark.r
def test_real_r_paper_check_renders_checklist_report(
    real_r: rengine.REngineInfo, capsys: pytest.CaptureFixture[str]
) -> None:
    client = TestClient(create_app())
    t0 = time.perf_counter()
    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": ",".join(SIX),
            "report": "true",
            "report_style": "checklist",
        },
    )
    elapsed = time.perf_counter() - t0
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "r"
    assert body["chain"] is False
    assert body["modules_run"] == SIX
    assert body["report_style_used"] == "checklist"

    page = body["report_html"]
    html_bytes = len(page.encode("utf-8"))
    assert html_bytes > 0
    assert "<html" in page.lower()
    assert "mc-main" in page or 'class="counts"' in page
    assert "<table" in page.lower()
    assert "<details" in page.lower()
    assert "<script" not in page.lower()
    assert "```{r" not in page and "pytacheck-r-table" not in page
    # the run's folder (where R read its copy of the paper) is not named on the page
    assert "metacheck-r-" not in page
    # the tables are R metacheck's own static tables: a module's HTML in a cell is HTML (power
    # marks the words it found), not text, and its paragraphs, longer than the 300 characters
    # a cell has by default, are whole, as the module asks (scroll_table(maxchars = ))
    assert "<strong>power</strong>" in page and "&lt;strong&gt;" not in page
    assert "characters are cut" not in page
    assert max(len(cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", page, re.S)) > 300

    # Checks tables and lights stay intact and agree with the recorded R answer
    answer = {
        name: {
            "traffic_light": body["results"][name]["traffic_light"],
            "summary_text": body["results"][name]["summary_text"],
            "rows": len(body["results"][name]["table"] or []),
        }
        for name in SIX
    }
    assert all(a["traffic_light"] != "fail" for a in answer.values()), answer
    recorded = json.loads(ANSWER.read_text(encoding="utf-8"))
    if recorded["metacheck_commit"] == body["engine_build"]["metacheck_commit"]:
        assert answer == recorded["results"]

    # Measure standalone rengine.run() checklist render seconds as well
    r_run = rengine.run(
        pc.demofile("json"),
        SIX,
        chain=False,
        report_style="checklist",
        timeout=240,
    )
    assert r_run.report_html is not None
    assert "<script" not in r_run.report_html.lower()
    assert r_run.report_seconds is not None and r_run.report_seconds >= 0

    with capsys.disabled():
        print(
            f"\n[r-checklist] total_api_s={elapsed:.2f} "
            f"render_s={r_run.report_seconds:.2f} "
            f"html_bytes={html_bytes}"
        )


@pytest.mark.r
def test_real_r_checklist_falls_back_when_size_cap_exceeded(
    real_r: rengine.REngineInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METACHECK_R_CHECKLIST_MAX_BYTES", "128")
    client = TestClient(create_app())
    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": "marginal,stat_check",
            "report": "true",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report_style_used"] == "pytacheck"
    assert "<html" in body["report_html"].lower()
    assert "R metacheck on R" in body["report_html"]
    assert body["results"]["marginal"]["traffic_light"] != "fail"
    assert body["results"]["stat_check"]["traffic_light"] != "fail"


def events(page: str) -> list[str]:
    """A page as its elements, attributes and text, the way a browser reads them: whitespace
    collapsed, the ``rel`` the sanitizer adds to links left out, styles written one way."""

    class Events(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.seen: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            kept = sorted(
                (name, "".join((value or "").split()).rstrip(";") if name == "style" else value)
                for name, value in attrs
                if name != "rel"
            )
            self.seen.append(f"<{tag} {kept}>")

        def handle_endtag(self, tag: str) -> None:
            if tag not in {"br", "col", "hr", "img", "wbr"}:  # void: "<col />" is "<col>"
                self.seen.append(f"</{tag}>")

        def handle_data(self, data: str) -> None:
            if data.split():
                self.seen.append(" ".join(data.split()))

    parser = Events()
    parser.feed(page)
    parser.close()
    return parser.seen


@pytest.mark.r
def test_real_r_sanitizing_keeps_the_honest_checklist_page(
    real_r: rengine.REngineInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the allowlist holds everything R metacheck's page uses: on an honest paper the page
    # is the same before and after it is sanitized
    seen = spy_on_sanitizing(monkeypatch)
    r_run = rengine.run(
        pc.demofile("json"), SIX, chain=False, report_style="checklist", timeout=240
    )
    assert r_run.report_html is not None, r_run.report_error
    assert len(seen) == 1
    fragment, nonce, body = seen[0]
    # the modules' text is between the marks of the run's nonce
    assert nonce and f"PYTACHECKOPEN{nonce}" in fragment
    assert events(body) == events(unmarked(fragment, nonce))
    Page(r_run.report_html).assert_safe()


def spy_on_sanitizing(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None, str]]:
    """What each checklist page's sanitizing got (run.R's fragment and the nonce of its
    marks) and gave (the page's body)."""
    seen: list[tuple[str, str | None, str]] = []
    bounded = _checklist._bounded_clean_body

    def spy(fragment: str, css: str, nonce: str | None) -> str:
        seen.append((fragment, nonce, bounded(fragment, css, nonce)))
        return seen[-1][2]

    monkeypatch.setattr(_checklist, "_bounded_clean_body", spy)
    return seen


def unmarked(fragment: str, nonce: str) -> str:
    """run.R's fragment without the paragraphs of the marks."""
    return re.sub(rf"<p>PYTACHECK(?:OPEN|CLOSE){nonce}</p>\n?", "", fragment)


@pytest.mark.r
def test_real_r_the_marks_change_nothing_on_an_honest_page(
    real_r: rengine.REngineInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the marks around the modules' text are paragraphs of their own: without them Pandoc
    # makes the same fragment, and the page is the same
    seen = spy_on_sanitizing(monkeypatch)
    marked = rengine.run(
        pc.demofile("json"), SIX, chain=False, report_style="checklist", timeout=240
    )
    monkeypatch.setattr(rengine, "secrets", types.SimpleNamespace(token_hex=lambda n: ""))
    plain = rengine.run(
        pc.demofile("json"), SIX, chain=False, report_style="checklist", timeout=240
    )
    assert marked.report_html is not None and plain.report_html is not None
    (with_marks, nonce, _), (without_marks, no_nonce, _) = seen
    assert nonce and not no_nonce and "PYTACHECK" not in without_marks
    assert unmarked(with_marks, nonce) == without_marks
    assert events(marked.report_html) == events(plain.report_html)


@pytest.mark.r_root
def test_real_r_checklist_renders_under_isolation(isolated: rengine.Isolation) -> None:
    client = TestClient(create_app())
    r = client.post(
        "/paper/check",
        files=upload(),
        data={
            "engine": "r",
            "modules": ",".join(SIX),
            "report": "true",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine_build"]["isolated"] is True
    assert body["report_style_used"] == "checklist"
    page = body["report_html"]
    assert "<html" in page.lower()
    assert "<script" not in page.lower()
    assert "```{r" not in page and "pytacheck-r-table" not in page
    assert isolated.run_dir is not None
    assert str(isolated.run_dir) not in page and "metacheck-r-" not in page
    for name in isolated.users:
        assert rengine._of_user(rengine._run_user(name).uid) == []


# -- a paper with code and HTML in its text, on real R --------------------------------------------------------


class _Noted(http.server.BaseHTTPRequestHandler):
    seen: list[str]

    def do_GET(self) -> None:
        self.seen.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.end_headers()
        self.wfile.write(b"\x89PNG\r\n\x1a\n")

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def listener() -> Iterator[tuple[str, list[str]]]:
    """A local web server's address and the paths of the requests it got."""
    seen: list[str] = []
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), type("Noted", (_Noted,), {"seen": seen})
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()


#: the title and DOI of the paper with code and HTML (the page shows them as text)
TITLE = (
    "Title `CODETITLE` <script>alert(5)</script> <img src=x onerror=alert(6)> "
    "![t]({url}/title.png) & <b>bold</b>\n```\nFENCEDTITLE\n```\nnext"
)
DOI = "10.12345/x<b>y</b>&q\"z'w"


class Masthead(HTMLParser):
    """The text of the masthead's subtitle (the paper's title) and meta line (its DOI)."""

    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=True)
        self.inside: str | None = None
        self.text = {"subtitle": "", "meta": ""}
        self.feed(page.split("</head>", 1)[1])  # the page's body: not the head's <title>
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = (dict(attrs).get("class") or "").split()
        if tag == "p":
            self.inside = next((name for name in self.text if name in names), None)

    def handle_endtag(self, tag: str) -> None:
        if tag == "p":
            self.inside = None

    def handle_data(self, data: str) -> None:
        if self.inside:
            self.text[self.inside] += data


def paper_with_code_and_html(url: str) -> bytes:
    """The demo paper with code and HTML (a script, links and images to local files and to
    ``url``) in its title and in sentences the checks show."""
    paper = json.loads(pc.demofile("json").read_text(encoding="utf-8"))
    paper["metadata"]["title"] = TITLE.format(url=url)
    paper["metadata"]["doi"] = DOI
    payloads = {
        "On average researchers in the experimental condition found the app marginally": (
            "On average",
            "TEXTONE `CODEONE` "
            '<script>alert(1)</script> <b onmouseover="alert(4)">B</b> '
            '[c](javascript:alert(3)) <a href="javascript:alert(7)">d</a> TEXTTWO',
        ),
        "There was no effect of experience": (
            "There was",
            f"TEXTTHREE ![f](/etc/passwd) ![m]({url}/md.png) "
            f'<img src="{url}/sent.png"> <iframe src="{url}/if"></iframe> TEXTFOUR',
        ),
        "We conducted a sensitivity power analysis": (
            "We conducted",
            'TEXTFIVE\n```\nFENCEDFIVE\n```\n<img src="/etc/passwd"> TEXTSIX',
        ),
    }
    changed = 0
    for row in paper["text"]:
        for start, (after, payload) in payloads.items():
            if row["text"].startswith(start):
                row["text"] = row["text"].replace(after, f"{after} {payload}", 1)
                changed += 1
    assert changed == len(payloads)
    return json.dumps(paper).encode()


def check_paper_with_code_and_html(url: str, seen: list[str]) -> dict:
    client = TestClient(create_app())
    r = client.post(
        "/paper/check",
        files={"file": ("paper.json", paper_with_code_and_html(url), "application/json")},
        data={
            "engine": "r",
            "modules": ",".join(SIX),
            "report": "true",
            "report_style": "checklist",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    # the checklist page was built: not the fallback to pytacheck's layout
    assert body["report_style_used"] == "checklist"
    page = body["report_html"]

    # no script, frame or handler; links and images that fetch nothing
    found = Page(page)
    found.assert_safe()
    text = "".join(found.text)
    # the paper's text is on the page as text: the title and DOI in the masthead (escaped),
    # and each sentence
    masthead = Masthead(page)
    assert masthead.text["subtitle"] == TITLE.format(url=url)
    assert f"DOI {DOI}" in masthead.text["meta"]
    for word in ("TEXTONE", "TEXTTWO", "TEXTTHREE", "TEXTFOUR", "TEXTFIVE", "TEXTSIX"):
        assert word in text, word
    # code in the paper's text is shown as code, as it was written
    assert "<code>CODEONE</code>" in page and "<code>FENCEDFIVE</code>" in page

    # nothing was embedded or fetched: no local file in the page, no request to the server
    passwd = Path("/etc/passwd").read_bytes()[:12]
    assert passwd.decode() not in page
    assert base64.b64encode(passwd).decode()[:12] not in page
    assert seen == []
    return body


@pytest.mark.r
def test_real_r_paper_text_is_shown_as_text_and_fetches_nothing(
    real_r: rengine.REngineInfo, listener: tuple[str, list[str]]
) -> None:
    check_paper_with_code_and_html(*listener)


@pytest.mark.r_root
def test_real_r_paper_text_is_shown_as_text_under_isolation(
    isolated: rengine.Isolation, listener: tuple[str, list[str]]
) -> None:
    body = check_paper_with_code_and_html(*listener)
    assert body["engine_build"]["isolated"] is True


# -- Pandoc's bounds, on real R --------------------------------------------------------

#: a stand-in for Pandoc: notes its arguments, waits PANDOC_STUB_SLEEP seconds if set, and
#: writes a small page where --output says
STUB_PANDOC = """#!/bin/sh
printf '%s\\n' "$@" > "$PANDOC_STUB_ARGS"
[ -z "${PANDOC_STUB_SLEEP:-}" ] || sleep "$PANDOC_STUB_SLEEP"
out=
take=
for arg in "$@"; do
  [ -z "$take" ] || out=$arg
  take=
  [ "$arg" != "--output" ] || take=1
done
printf '<p>made by the stand-in</p>\\n' > "$out"
"""
#: how run.R reads the page's Markdown (rmarkdown's html_document, without what text could
#: use to make Pandoc read metadata, expand macros or move footnotes away)
READER = (
    "markdown+autolink_bare_uris+tex_math_single_backslash+fenced_divs+header_attributes"
    "+bracketed_spans-yaml_metadata_block-latex_macros-footnotes-inline_notes"
)


def run_r_with_a_stand_in_pandoc(
    tmp_path: Path, sleep: int | None = None, **request: object
) -> tuple[dict[str, object], list[str] | None, float]:
    """Run run.R directly (with the stand-in first on PATH) on the demo paper, the checklist
    asked for; its result's parts (strings), the stand-in's arguments and the seconds."""
    rscript = shutil.which("Rscript")
    if rscript is None:
        pytest.skip("Rscript is not on PATH")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "pandoc"
    stub.write_text(STUB_PANDOC, encoding="utf-8")
    stub.chmod(0o755)
    paper = tmp_path / "paper.json"
    paper.write_bytes(pc.demofile("json").read_bytes())
    ask = {
        "paper": str(paper),
        "modules": ["marginal"],
        "args": {},
        "chain": False,
        "report_style": "checklist",
        "checklist_max_bytes": 8 * 1024 * 1024,
        "checklist_seconds": 30,
        "checklist_nonce": "0123456789abcdef0123456789abcdef",
        **request,
    }
    (tmp_path / "request.json").write_text(json.dumps(ask), encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "PANDOC_STUB_ARGS": str(tmp_path / "args.txt"),
    }
    if sleep is not None:
        env["PANDOC_STUB_SLEEP"] = str(sleep)
    started = time.monotonic()
    subprocess.run(
        [rscript, str(rengine.RUNNER), str(tmp_path / "request.json"), str(tmp_path / "out.json")],
        env=env,
        check=True,
        timeout=300,
        capture_output=True,
    )
    seconds = time.monotonic() - started
    raw = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    parts = {
        name: value["v"][0]
        for name, value in zip(raw["names"], raw["v"], strict=True)
        if value.get("t") == "chr" and value.get("v")
    }
    args = tmp_path / "args.txt"
    return parts, args.read_text(encoding="utf-8").splitlines() if args.exists() else None, seconds


@pytest.mark.r
def test_real_r_runs_pandoc_with_these_arguments_only(
    real_r: rengine.REngineInfo, tmp_path: Path
) -> None:
    # --sandbox, a capped heap, no template, nothing embedded or fetched, and a reader that
    # takes no metadata, macros or footnotes from the text: exactly these arguments
    parts, args, _ = run_r_with_a_stand_in_pandoc(tmp_path)
    assert "report_error" not in parts
    assert "made by the stand-in" in str(parts["report_html"])
    assert args is not None
    assert args[:-3] == [
        "+RTS", "-M512m", "-RTS", "--sandbox", "--from", READER, "--to", "html4",
        "--no-highlight", "--email-obfuscation=none",
    ]  # fmt: skip
    assert args[-3] == "--output"
    assert args[-2].endswith("body.html") and args[-1].endswith("body.md")


@pytest.mark.r
def test_real_r_stops_pandoc_after_its_seconds(real_r: rengine.REngineInfo, tmp_path: Path) -> None:
    # a page Pandoc takes too long over falls back instead of holding the R slot
    parts, args, seconds = run_r_with_a_stand_in_pandoc(tmp_path, sleep=120, checklist_seconds=2)
    assert args is not None  # Pandoc was started
    assert parts.get("report_error") == "pandoc took longer than 2 seconds"
    assert "report_html" not in parts
    assert seconds < 60


@pytest.mark.r
def test_real_r_leaves_pandoc_out_when_the_run_has_no_time_left(
    real_r: rengine.REngineInfo, tmp_path: Path
) -> None:
    # what is left of the run's time limit bounds Pandoc too, so the page falls back before
    # the whole run would end in a time-out
    parts, args, _ = run_r_with_a_stand_in_pandoc(tmp_path, time_limit=10)
    assert parts.get("report_error") == "no time is left to build the checklist report"
    assert args is None


#: R metacheck's demo paper sentences the six modules show in their tables
SHOWN = (
    "On average researchers in the experimental condition found the app marginally",
    "There was no effect of experience",
    "We conducted a sensitivity power analysis",
)


def paper_with(*sentences: str) -> bytes:
    """The demo paper with *sentences* added to the sentences the six modules show."""
    paper = json.loads(pc.demofile("json").read_text(encoding="utf-8"))
    rows = [row for row in paper["text"] if row["text"].startswith(SHOWN)]
    for row, sentence in zip(rows, sentences, strict=False):
        row["text"] = row["text"].rstrip(".") + f" {sentence}."
    return json.dumps(paper).encode()


def check_checklist(paper: bytes) -> tuple[dict, float]:
    client = TestClient(create_app())
    started = time.monotonic()
    r = client.post(
        "/paper/check",
        files={"file": ("paper.json", paper, "application/json")},
        data={"engine": "r", "modules": ",".join(SIX), "report_style": "checklist"},
    )
    assert r.status_code == 200, r.text
    return r.json(), time.monotonic() - started


@pytest.mark.r
def test_real_r_a_slow_conversion_falls_back_in_time(
    real_r: rengine.REngineInfo, tmp_path: Path
) -> None:
    # Pandoc (the stand-in, waiting two minutes) gets no more than what is left of the run's
    # time limit: it is stopped, and the page falls back well before the run would time out
    parts, args, seconds = run_r_with_a_stand_in_pandoc(
        tmp_path, sleep=120, checklist_seconds=30, time_limit=40
    )
    assert args is not None  # Pandoc was started
    stopped = re.fullmatch(r"pandoc took longer than (\d+) seconds", str(parts.get("report_error")))
    assert stopped is not None, parts.get("report_error")
    assert int(stopped.group(1)) < 30  # what was left of the run's time limit
    assert "report_html" not in parts
    assert seconds < 40


@pytest.mark.r
def test_real_r_a_macro_in_the_text_is_not_expanded(real_r: rengine.REngineInfo) -> None:
    # Pandoc's reader takes no definitions from the text: a macro the text defines is not
    # expanded where the text uses it, and the page is built as usual
    body, _ = check_checklist(paper_with("<a></a> \\newcommand{\\mk}{MACROBODY} $\\mk\\mk$"))
    assert body["report_style_used"] == "checklist"
    text = "".join(Page(body["report_html"]).text)
    assert "\\mk\\mk" in text
    assert "MACROBODYMACROBODY" not in text


@pytest.mark.r
def test_real_r_paper_text_cannot_pass_for_the_template(real_r: rengine.REngineInfo) -> None:
    # sentences that close the table they are shown in and add checks, tags, a count and an
    # id of the template (in HTML and in Pandoc's own syntax) stay text in the module's
    # details: the page has the six checks of the six modules, no more
    body, _ = check_checklist(
        paper_with(
            '<a></a></td></tr></tbody></table><div class="check fix"><div class="check-head">'
            '<span class="tag fix">To fix</span> <span class="check-title">SPOOFED</span>'
            "</div></div><table><tbody><tr><td>",
            '<a></a> [To fix]{.tag .fix} [SPOOFMD]{.check-title} <span id="fix" '
            'class="count fix">SPOOFID</span>',
        )
    )
    assert body["report_style_used"] == "checklist"
    tree = Classes(body["report_html"].split("</head>", 1)[1])
    assert tree.count("div", "check") == 6
    assert tree.count("span", "tag") == 6
    assert tree.ids.count("fix") == 1
    for word in ("SPOOFED", "SPOOFMD", "SPOOFID"):
        around = tree.around(word)
        assert "fold" in around, word
        assert not around & {"tag", "check-head", "check-title", "count"}, word
