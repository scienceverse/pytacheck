"""The bibr option: address lookup, key handling and the plain errors, against a fake server."""

from __future__ import annotations

import logging
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import orjson
import pytest
import respx

import metacheck as pc
from metacheck.app import bibr, run, ui
from metacheck.io.convert import SERVERS_URL

BIBR = "https://bibr.example.test"
OTHER = "https://other.example.test"
KEY = "test-key-1234567890"
#: the page's choice for a data package, which these tests never use
PACKAGE_PRESET = "datapackage::default"
FIXTURES = Path(__file__).resolve().parents[1] / "bibr12" / "fixtures"


def _list(*entries: dict[str, str]) -> httpx.Response:
    return httpx.Response(200, json=list(entries))


GROBID = {"id": "g", "service": "grobid", "url": "https://grobid.example.test"}
#: the list entry of each kind of bibr service: bibr serve (or the hosted service in front of
#: it), and the platform, which R metacheck reaches with the key in SCIVRS_API_KEY
LISTED = {
    "bibr": {"id": "b", "service": "bibr", "url": BIBR},
    "scivrs": {"id": "p", "service": "bibr", "url": BIBR, "api_key": "SCIVRS_API_KEY"},
}


def _pdf(tmp_path: Path) -> Path:
    pdf = tmp_path / "Some Paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 not really")
    return pdf


class FakeBibr:
    """A bibr service answering with ``result`` bytes: the job API of bibr serve
    (``protocol="bibr"``), or the job queue of the platform (``"scivrs"``)."""

    def __init__(
        self, router: respx.MockRouter, result: bytes | None = None, protocol: str = "bibr"
    ) -> None:
        self.result = (
            result if result is not None else (FIXTURES / "bibr_12_1_full.json").read_bytes()
        )
        self.jobs = "/papers/jobs" if protocol == "bibr" else "/jobs"
        if protocol == "bibr":
            self.submit = httpx.Response(
                202, json={"job_id": "j1", "status": "queued", "status_url": "/papers/jobs/j1"}
            )
            self.status = httpx.Response(200, json={"job_id": "j1", "status": "succeeded"})
        else:
            self.submit = httpx.Response(200, json={"job_id": "j1"})
            self.status = httpx.Response(200, json={"status": "complete"})
        self.requests: list[httpx.Request] = []
        router.route(host="bibr.example.test").mock(side_effect=self)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "POST" and path == self.jobs:
            if isinstance(self.submit, Exception):
                raise self.submit
            return self.submit
        if path == f"{self.jobs}/j1":
            return self.status
        if path == f"{self.jobs}/j1/result":
            return httpx.Response(200, content=self.result)
        return httpx.Response(404)


@pytest.fixture
def router() -> Any:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(SERVERS_URL).mock(return_value=_list(GROBID, LISTED["bibr"]))
        yield mock


@pytest.fixture(params=["bibr", "scivrs"])
def server(request: pytest.FixtureRequest, router: respx.MockRouter) -> FakeBibr:
    """The service of the list, of each kind: a test that uses it runs against both."""
    router.get(SERVERS_URL).mock(return_value=_list(GROBID, LISTED[request.param]))
    return FakeBibr(router, protocol=request.param)


def check(tmp_path: Path, key: str = KEY) -> run.Analysis:
    return run.check_paper(_pdf(tmp_path), workdir=tmp_path, pdf="bibr", bibr_key=key)


def test_a_pdf_goes_to_bibr_and_the_answer_is_checked(server: FakeBibr, tmp_path: Path) -> None:
    analysis = check(tmp_path)
    assert analysis.rows
    assert all(not r.result.startswith("Failed") for r in analysis.rows)
    assert analysis.name == "Some Paper"
    submit = server.requests[0]
    assert submit.method == "POST" and str(submit.url) == f"{BIBR}{server.jobs}"
    assert submit.headers["authorization"] == f"Bearer {KEY}"
    assert b"%PDF-1.4" in submit.read()
    assert all(r.url.host == "bibr.example.test" for r in server.requests)


class Stages(FakeBibr):
    """A bibr serve whose job is queued, then running, then done: all its status reports."""

    def __init__(self, router: respx.MockRouter, states: tuple[str, ...]) -> None:
        super().__init__(router)
        self.states = list(states)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == f"{self.jobs}/j1":
            self.requests.append(request)
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return httpx.Response(200, json={"job_id": "j1", "status": state})
        return super().__call__(request)


def test_the_page_hears_what_bibr_reports_and_no_fraction_is_made_up(
    router: respx.MockRouter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import metacheck.http as http

    monkeypatch.setattr(http, "sleep", lambda _seconds: None)  # nothing really waits
    Stages(router, ("queued", "queued", "running", "succeeded"))
    ticks: list[tuple[float, str]] = []
    run.check_paper(
        _pdf(tmp_path),
        workdir=tmp_path,
        pdf="bibr",
        bibr_key=KEY,
        progress=lambda fraction, text: ticks.append((fraction, text)),
    )
    stages = [text for _, text in ticks]
    first_check = next(i for i, text in enumerate(stages) if text.startswith("Running check 1 of"))
    before = stages[:first_check]
    assert before == [
        "Reading the PDF",
        bibr.SUBMITTED,
        bibr.WORKING["queued"],  # told once although the job was polled twice in this state
        bibr.WORKING["running"],
        bibr.WORKING["succeeded"],
        "Reading the extracted text",
    ]
    # bibr says nothing about how far it is, so these stages have no fraction
    assert {fraction for fraction, _ in ticks[:first_check]} == {0.0}
    assert "does not report how far" in bibr.WORKING["running"]


def test_a_status_this_version_does_not_know_is_shown_as_it_is(
    router: respx.MockRouter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import metacheck.http as http

    monkeypatch.setattr(http, "sleep", lambda _seconds: None)
    Stages(router, ("starting", "succeeded"))
    ticks: list[str] = []
    run.check_paper(
        _pdf(tmp_path),
        workdir=tmp_path,
        pdf="bibr",
        bibr_key=KEY,
        progress=lambda _fraction, text: ticks.append(text),
    )
    assert "Extracting with bibr: starting" in ticks


def test_the_scivrs_queue_reports_no_status_and_still_works(
    router: respx.MockRouter, tmp_path: Path
) -> None:
    router.get(SERVERS_URL).mock(return_value=_list(GROBID, LISTED["scivrs"]))
    FakeBibr(router, protocol="scivrs")
    ticks: list[str] = []
    run.check_paper(
        _pdf(tmp_path),
        workdir=tmp_path,
        pdf="bibr",
        bibr_key=KEY,
        progress=lambda _fraction, text: ticks.append(text),
    )
    assert ticks[:3] == ["Reading the PDF", bibr.SUBMITTED, "Reading the extracted text"]


def test_the_key_goes_to_the_bibr_service_only(
    router: respx.MockRouter, server: FakeBibr, tmp_path: Path
) -> None:
    check(tmp_path)
    for call in router.calls:
        sent = KEY in "".join(str(v) for v in call.request.headers.values())
        assert sent == (call.request.url.host == "bibr.example.test")
    assert not any(c.request.url.host.startswith("grobid") for c in router.calls)


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key(server: FakeBibr, tmp_path: Path, status: int) -> None:
    server.submit = httpx.Response(status, json={"error": "no"})
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == "The bibr service did not accept this key."


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_service_that_is_down(server: FakeBibr, tmp_path: Path, status: int) -> None:
    server.submit = httpx.Response(status)
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == "The bibr service is not available right now. Use GROBID for now."


def test_a_service_that_cannot_be_reached(server: FakeBibr, tmp_path: Path) -> None:
    server.submit = httpx.ConnectError("down")  # type: ignore[assignment]
    with pytest.raises(run.UserError, match="not available right now"):
        check(tmp_path)


@pytest.mark.parametrize("status", [429])
def test_a_busy_service_is_not_the_papers_fault(
    server: FakeBibr, tmp_path: Path, status: int
) -> None:
    server.submit = httpx.Response(status)
    with pytest.raises(run.UserError, match="not available right now"):
        check(tmp_path)


def test_a_wrong_address_is_not_the_papers_fault(server: FakeBibr, tmp_path: Path) -> None:
    server.submit = httpx.Response(404)
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == bibr.NOT_FOUND


def test_an_answer_with_no_version_or_text_is_an_unreadable_format(
    router: respx.MockRouter, tmp_path: Path
) -> None:
    FakeBibr(router, orjson.dumps({"title": "x"}))
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == bibr.BAD_FORMAT


def test_a_format_this_version_cannot_read(router: respx.MockRouter, tmp_path: Path) -> None:
    FakeBibr(router, orjson.dumps({"schema_version": "99.0", "text": "x"}))
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == (
        "The bibr service sent a format this version cannot read yet. Use GROBID for now."
    )


def test_there_is_no_fallback_to_grobid(server: FakeBibr, tmp_path: Path) -> None:
    server.submit = httpx.Response(503)
    with respx.mock(assert_all_called=False) as other:
        other.route().mock(side_effect=AssertionError("GROBID must not be asked"))
        with pytest.raises(run.UserError):
            check(tmp_path)


def test_a_job_that_fails_is_a_pdf_problem(server: FakeBibr, tmp_path: Path) -> None:
    server.status = httpx.Response(200, json={"status": "failed", "stage": "parsing"})
    with pytest.raises(run.UserError, match="could not read this PDF"):
        check(tmp_path)


def test_a_key_is_needed(server: FakeBibr, tmp_path: Path) -> None:
    with pytest.raises(run.UserError) as info:
        check(tmp_path, key="")
    assert str(info.value) == "Enter your bibr key, or use GROBID."
    assert not server.requests


def test_bibr_json_and_xml_files_are_not_sent_anywhere(server: FakeBibr, tmp_path: Path) -> None:
    run.check_paper(pc.demofile("json"), workdir=tmp_path, pdf="bibr", bibr_key=KEY)
    assert not server.requests


def test_no_bibr_service_in_the_list(router: respx.MockRouter, tmp_path: Path) -> None:
    router.get(SERVERS_URL).mock(return_value=_list(GROBID))
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == "The bibr service could not be found. Use GROBID for now."


def test_a_list_that_cannot_be_read(router: respx.MockRouter, tmp_path: Path) -> None:
    router.get(SERVERS_URL).mock(side_effect=httpx.ConnectError("offline"))
    with pytest.raises(run.UserError, match="could not be found"):
        check(tmp_path)


# -- the address ---------------------------------------------------------------------


def test_the_address_comes_from_the_environment_first(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(bibr.URL_ENV, f"{OTHER}/")
    assert bibr.bibr_service() == (OTHER, "bibr")  # bibr serve, or the service in front of it
    for value, backend in (("scivrs", "scivrs"), (" SCIVRS ", "scivrs"), ("bibr", "bibr")):
        monkeypatch.setenv(bibr.BACKEND_ENV, value)
        assert bibr.bibr_service() == (OTHER, backend)
    monkeypatch.setenv(bibr.URL_ENV, "http://127.0.0.1:8000")  # this computer: plain http is fine
    assert bibr.bibr_service() == ("http://127.0.0.1:8000", "bibr")
    assert not router.calls  # the list is not even read


@pytest.mark.parametrize("backend", ["bibr", "scivrs"])
def test_the_configured_backend_is_the_one_asked(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, backend: str
) -> None:
    """bibr serve, and the hosted service in front of it, take a job at /papers/jobs; the
    platform at /jobs. Sending one the other's request gets a 404 and a wrong message."""
    router.get(SERVERS_URL).mock(side_effect=AssertionError("the list must not be read"))
    monkeypatch.setenv(bibr.URL_ENV, BIBR)
    if backend == "scivrs":
        monkeypatch.setenv(bibr.BACKEND_ENV, "scivrs")
    server = FakeBibr(router, protocol=backend)
    assert check(tmp_path).rows
    assert [r.url.path for r in server.requests] == [
        server.jobs,
        f"{server.jobs}/j1",
        f"{server.jobs}/j1/result",
    ]


@pytest.mark.parametrize("value", ["platform", "selfhosted", "auto", "papers"])
def test_a_wrong_backend_setting_says_what_to_set(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str
) -> None:
    server = FakeBibr(router)
    monkeypatch.setenv(bibr.BACKEND_ENV, value)
    assert bibr.settings_problem() == bibr.BAD_BACKEND  # without an address too: a typo
    monkeypatch.setenv(bibr.URL_ENV, BIBR)
    assert bibr.settings_problem() == bibr.BAD_BACKEND
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == bibr.BAD_BACKEND
    assert "PYTACHECK_BIBR_BACKEND is either bibr" in bibr.BAD_BACKEND
    assert not server.requests


@pytest.mark.parametrize(
    ("url", "backend", "problem"),
    [
        ("bibr.example.test", "bibr", bibr.BAD_URL),
        ("ftp://bibr.example.test", "scivrs", bibr.BAD_URL),
        ("https://", "bibr", bibr.BAD_URL),
        ("http://[::1", "bibr", bibr.BAD_URL),
        ("http://bibr.example.test", "bibr", bibr.PLAIN_HTTP),  # the key would go in clear
        ("http://bibr.example.test", "scivrs", None),  # as before
        ("http://localhost:8000", "bibr", None),
        ("http://[::1]:8000/", "bibr", None),
        (BIBR, "bibr", None),
    ],
)
def test_an_address_that_cannot_work_is_refused(
    monkeypatch: pytest.MonkeyPatch, url: str, backend: str, problem: str | None
) -> None:
    monkeypatch.setenv(bibr.URL_ENV, url)
    monkeypatch.setenv(bibr.BACKEND_ENV, backend)
    assert bibr.settings_problem() == problem


def test_a_plain_http_address_is_refused_before_anything_is_sent(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    router.route().mock(side_effect=AssertionError("nothing may be sent"))
    monkeypatch.setenv(bibr.URL_ENV, "http://bibr.example.test")
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == bibr.PLAIN_HTTP
    assert KEY not in str(info.value)


def test_the_first_bibr_entry_of_the_list_is_used_and_kept(router: respx.MockRouter) -> None:
    listing = router.get(SERVERS_URL).mock(
        return_value=_list(
            GROBID,
            {"id": "b1", "service": "bibr", "url": f"{BIBR}/"},
            {"id": "b2", "service": "bibr", "url": OTHER},
        )
    )
    assert bibr.bibr_service() == (BIBR, "bibr")
    assert bibr.bibr_service() == (BIBR, "bibr")
    assert listing.call_count == 1  # read once per process


@pytest.mark.parametrize(
    ("extra", "backend"),
    [
        ({}, "bibr"),
        ({"api_key": "SCIVRS_API_KEY"}, "scivrs"),  # the platform, as metacheck lists it now
        ({"api_key": "BIBR_API_KEY"}, "bibr"),
        ({"protocol": "scivrs"}, "scivrs"),
        ({"protocol": "bibr", "api_key": "SCIVRS_API_KEY"}, "bibr"),  # the protocol wins
        ({"protocol": " Bibr "}, "bibr"),
    ],
)
def test_the_list_entry_says_how_to_talk_to_the_service(
    router: respx.MockRouter, extra: dict[str, str], backend: str
) -> None:
    router.get(SERVERS_URL).mock(
        return_value=_list(GROBID, {"id": "b", "service": "bibr", "url": BIBR, **extra})
    )
    assert bibr.bibr_service() == (BIBR, backend)


def test_an_entry_this_version_cannot_talk_to_is_passed_over(
    router: respx.MockRouter, tmp_path: Path
) -> None:
    router.get(SERVERS_URL).mock(
        return_value=_list(
            {"id": "b1", "service": "bibr", "url": OTHER, "protocol": "bibr-v2"},
            {"id": "b2", "service": "bibr", "url": BIBR},
        )
    )
    assert bibr.bibr_service() == (BIBR, "bibr")
    bibr._forget_list()
    router.get(SERVERS_URL).mock(
        return_value=_list({"id": "b1", "service": "bibr", "url": OTHER, "protocol": "bibr-v2"})
    )
    with pytest.raises(run.UserError) as info:
        check(tmp_path)
    assert str(info.value) == bibr.NOT_FOUND


def test_an_unreadable_list_is_asked_again_next_time(router: respx.MockRouter) -> None:
    listing = router.get(SERVERS_URL).mock(side_effect=httpx.ConnectError("offline"))
    assert bibr.bibr_service() is None
    listing.mock(return_value=_list({"id": "b", "service": "bibr", "url": BIBR}))
    assert bibr.bibr_service() == (BIBR, "bibr")


def test_an_address_without_https_is_not_used_for_a_key(router: respx.MockRouter) -> None:
    router.get(SERVERS_URL).mock(
        return_value=_list(
            {"id": "b1", "service": "bibr", "url": "http://bibr.example.test"},
            {"id": "b2", "service": "bibr", "url": OTHER},
        )
    )
    assert bibr.bibr_service() == (OTHER, "bibr")


# -- the key -------------------------------------------------------------------------


def test_the_saved_key_file_is_private(tmp_path: Path) -> None:
    path = bibr.save_key(KEY)
    assert path == tmp_path / "config" / "app-keys.json"
    assert orjson.loads(path.read_bytes()) == {"bibr": KEY}
    if sys.platform != "win32":  # Windows keeps it in the private user profile folder
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert bibr.load_key() == KEY
    bibr.save_key("another-key-abcdef")  # replaced, still private
    assert bibr.load_key() == "another-key-abcdef"
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert not list(path.parent.glob("*.tmp"))
    bibr.forget_key()
    assert bibr.load_key() == "" and not path.exists()
    bibr.forget_key()  # nothing to forget is fine


def test_a_broken_key_file_is_no_key(tmp_path: Path) -> None:
    path = bibr.key_path()
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert bibr.load_key() == ""
    path.write_text('{"bibr": 5}')
    assert bibr.load_key() == ""


def test_the_key_is_never_shown_in_full() -> None:
    assert KEY not in bibr.show_key(KEY)
    assert bibr.show_key(KEY) == "…7890"
    assert bibr.show_key("short") == "…"


def test_the_environment_key_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    bibr.save_key("saved-key-abcdef")
    assert bibr.resolve_key("") == "saved-key-abcdef"
    assert bibr.resolve_key("typed-key-abcdef") == "typed-key-abcdef"
    monkeypatch.setenv(bibr.KEY_ENV, "env-key-abcdef")
    assert bibr.resolve_key("typed-key-abcdef") == "env-key-abcdef"
    assert ui.key_note() == ui.KEY_ENV_NOTE
    assert "env-key" not in ui.key_note()


def test_the_key_is_not_logged(
    server: FakeBibr, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        check(tmp_path)
        server.submit = httpx.Response(401)
        with pytest.raises(run.UserError) as info:
            check(tmp_path)
    assert KEY not in caplog.text and KEY not in str(info.value)


# -- the page ------------------------------------------------------------------------


def _handlers() -> dict[str, Any]:
    blocks = ui.build_app()
    return {fn.name: fn.fn for fn in blocks.fns.values()}


def _on_check(fns: dict[str, Any], path: Path, key: str, remember: bool) -> list[tuple[Any, ...]]:
    """Press Check: all the button's function sent, the last the results."""
    request = SimpleNamespace(session_hash="b1")
    return list(
        fns["on_check"](
            {"text": "", "files": [str(path)]},
            False,
            False,
            "bibr",
            key,
            remember,
            None,
            "",
            PACKAGE_PRESET,
            True,
            "python",
            request,
        )
    )


def test_the_privacy_text_follows_the_choice() -> None:
    assert ui.privacy_text("grobid") == ui.PRIVACY
    assert "GROBID server at TU Eindhoven" in ui.PRIVACY
    assert ui.privacy_text("bibr") == (
        "PDFs are sent to the scienceverse bibr service to be turned into text. "
        "XML and JSON files are checked on this computer."
    )
    shown = _handlers()["on_reader"]("bibr")
    assert shown[0]["visible"] is True and shown[1] == ui.PRIVACY_BIBR
    assert _handlers()["on_reader"]("grobid")[0]["visible"] is False


def test_the_choices_are_named() -> None:
    assert [label for label, _ in ui.READERS] == [
        "bibr (the scienceverse service; needs a key)",
        "GROBID (public server at TU Eindhoven)",
    ]


def test_the_hint_names_the_trade_off_under_both_readers() -> None:
    assert ui.reader_hint("bibr") == ui.READER_HINT
    assert ui.reader_hint("grobid") == f"{ui.READER_HINT} {ui.READER_FALLBACK}"
    assert "more accurate but slower" in ui.READER_HINT
    assert "faster but less accurate" in ui.READER_HINT


def test_the_fallback_hint_names_the_server_on_a_shared_server() -> None:
    assert "on this computer" in ui.reader_hint("grobid")
    assert "on this server" in ui.reader_hint("grobid", hosted=True)
    assert "this computer" not in ui.reader_hint("grobid", hosted=True)


def _start(blocks: Any) -> dict[str, Any]:
    """The reader, key box and privacy text as the page first shows them."""
    parts = {c["id"]: c for c in blocks.get_config_file()["components"]}
    radio = next(c for c in parts.values() if c["props"].get("label") == "Read PDFs with")
    group = next(c for c in parts.values() if c["type"] == "group")
    texts = [c["props"].get("value") for c in parts.values() if c["type"] == "markdown"]
    return {
        "reader": radio["props"]["value"],
        "key_box": group["props"].get("visible"),
        "texts": texts,
    }


def test_grobid_is_the_default_without_a_key_on_this_computer() -> None:
    assert ui.default_reader() == "grobid"
    first = _start(ui.build_app())
    assert first["reader"] == "grobid" and first["key_box"] is False
    assert ui.PRIVACY in first["texts"] and ui.PRIVACY_BIBR not in first["texts"]
    # bibr is not set up, so the page says that GROBID is the fallback
    assert ui.reader_hint("grobid") in first["texts"]


def test_bibr_is_the_default_where_this_computer_supplies_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(bibr.KEY_ENV, KEY)
    assert ui.default_reader() == "bibr"
    first = _start(ui.build_app())
    assert first["reader"] == "bibr" and first["key_box"] is True
    assert ui.PRIVACY_BIBR in first["texts"] and ui.PRIVACY not in first["texts"]
    assert ui.READER_HINT in first["texts"]
    assert not any(t and ui.READER_FALLBACK in t for t in first["texts"])
    assert ui.KEY_ENV_NOTE in first["texts"]  # no key to type


def test_a_remembered_key_is_saved_after_it_worked(server: FakeBibr, tmp_path: Path) -> None:
    fns = _handlers()
    steps = _on_check(fns, _pdf(tmp_path), KEY, remember=True)
    assert steps[-1][2].startswith("Ran ")
    assert bibr.load_key() == KEY
    assert "…7890" in ui.key_note() and KEY not in ui.key_note()
    assert fns["on_forget"]()[1]["visible"] is False
    assert bibr.load_key() == ""


def test_a_key_is_not_saved_unless_asked(server: FakeBibr, tmp_path: Path) -> None:
    _on_check(_handlers(), _pdf(tmp_path), KEY, remember=False)
    assert not bibr.key_path().exists()


def test_a_key_that_fails_is_not_saved(server: FakeBibr, tmp_path: Path) -> None:
    server.submit = httpx.Response(401)
    import gradio as gr

    with pytest.raises(gr.Error, match="did not accept this key"):
        _on_check(_handlers(), _pdf(tmp_path), KEY, remember=True)
    assert not bibr.key_path().exists()


def test_the_key_of_the_settings_is_used_and_never_copied(
    server: FakeBibr, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(bibr.KEY_ENV, "env-key-abcdef")
    _on_check(_handlers(), _pdf(tmp_path), "", remember=True)
    assert server.requests[0].headers["authorization"] == "Bearer env-key-abcdef"
    assert not bibr.key_path().exists()


def test_a_shared_server_never_uses_or_offers_a_saved_key(server: FakeBibr, tmp_path: Path) -> None:
    import gradio as gr

    bibr.save_key("someone-elses-key-7890")
    assert bibr.resolve_key("", remembered=False) == ""
    assert bibr.resolve_key("typed-key-abcdef", remembered=False) == "typed-key-abcdef"
    assert "7890" not in ui.key_note(False)
    blocks = ui.build_app(remember_keys=False)
    fns = {fn.name: fn.fn for fn in blocks.fns.values()}
    assert fns["on_reader"]("bibr")[3]["visible"] is False
    with pytest.raises(gr.Error, match="Enter your bibr key"):
        list(
            fns["on_check"](
                {"text": "", "files": [str(_pdf(tmp_path))]},
                False,
                False,
                "bibr",
                "",
                False,
                None,
                "",
                PACKAGE_PRESET,
                True,
                "python",
                SimpleNamespace(session_hash="b2"),
            )
        )
    assert not server.requests
    steps = list(
        fns["on_check"](
            {"text": "", "files": [str(_pdf(tmp_path))]},
            False,
            False,
            "bibr",
            "typed-key-abcdef",
            True,  # asked to remember, but this server does not
            None,
            "",
            PACKAGE_PRESET,
            True,
            "python",
            SimpleNamespace(session_hash="b2"),
        )
    )
    assert steps[-1][2].startswith("Ran ")
    assert bibr.load_key() == "someone-elses-key-7890"  # untouched


def test_the_note_and_the_forget_button_follow_a_successful_check() -> None:
    blocks = ui.build_app()
    targets = [
        [b._id for b in dep.outputs]
        for dep in blocks.fns.values()
        if dep.name == "on_reader" and dep.targets and dep.targets[0][1] == "success"
    ]
    assert targets, "on_reader must run after a check"


def test_the_page_links_scienceverse_and_the_three_repositories() -> None:
    top = ui.header("1.0")
    assert "1.0" in top and ui.INTRO in top
    for url in (
        "https://www.scienceverse.org/",
        "https://try.bibr.org/",
        "https://github.com/scienceverse/metacheck",
        "https://github.com/scienceverse/pytacheck",
        "https://github.com/scienceverse/bibr",
    ):
        assert f'href="{url}"' in top


def test_bibr_api_key_and_bibr_url_env_vars(
    router: respx.MockRouter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BIBR_API_KEY", "bibr-env-key-9876")
    assert bibr.env_key() == "bibr-env-key-9876"
    assert bibr.resolve_key("") == "bibr-env-key-9876"
    assert ui.default_reader() == "bibr"
    assert "BIBR_API_KEY" in ui.key_note()

    monkeypatch.setenv("BIBR_URL", BIBR)
    assert bibr.bibr_service() == (BIBR, "bibr")

    fake = FakeBibr(router, protocol="bibr")
    run.check_paper(_pdf(tmp_path), workdir=tmp_path, pdf="bibr", online=True)
    submit = fake.requests[0]
    assert submit.headers["authorization"] == "Bearer bibr-env-key-9876"
    body = submit.read()
    assert b'name="crossref"' in body and b"true" in body
