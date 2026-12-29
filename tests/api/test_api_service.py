"""The API server under several requests at once: clients that leave, keys, uploads, waits."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import types
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import orjson
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck import http, rengine
from metacheck.api import app as app_module
from metacheck.api.app import create_app
from tests.api.test_package import zip_bytes

#: a Python check of each kind: its route, its fields, whether a package is sent, and the
#: function of the server that does its work
CHECKS = {
    "info": ("/paper/info", {}, False, "_read_upload"),
    "module": ("/paper/module", {"name": "marginal", "key_github": "x"}, False, "_read_upload"),
    "check": ("/paper/check", {"modules": "marginal"}, False, "_run_modules"),
    "stream": ("/paper/check?stream=ndjson", {"modules": "marginal"}, False, "_run_modules"),
    "stream-read": ("/paper/check?stream=ndjson", {"modules": "marginal"}, False, "_read_upload"),
    "batch": ("/paper/check/batch", {"modules": "marginal"}, False, "_run_modules"),
    "package": ("/package/check", {}, True, "_run_package"),
    "link": ("/package/check", {"link": "https://github.com/o/repo"}, None, "_run_package"),
}


@pytest.fixture
def one_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server runs one check at a time."""
    monkeypatch.setenv("PYTACHECK_API_MAX_CHECKS", "1")


class Caller:
    """One request to the ASGI app, whose client goes away when *leave* is set."""

    def __init__(self, app: Any, kind: str) -> None:
        self.app = app
        self.leave = asyncio.Event()
        self.status: int | None = None
        self.body = bytearray()
        url, fields, package, _work = CHECKS[kind]
        if package:
            files: Any = {"file": ("p.zip", zip_bytes(), "application/zip")}
        elif package is None:
            files = None
        else:
            files = {"file": ("p.json", pc.demofile("json").read_bytes(), "application/json")}
        self.request = httpx.Request("POST", f"http://testserver{url}", data=fields, files=files)

    async def run(self) -> None:
        sent = False
        body = self.request.read()

        async def receive() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await self.leave.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                self.status = message["status"]
            elif message["type"] == "http.response.body":
                self.body.extend(message.get("body", b""))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": self.request.url.path,
            "raw_path": self.request.url.raw_path,
            "query_string": self.request.url.query,
            "headers": [(k.lower(), v) for k, v in self.request.headers.raw],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        await self.app(scope, receive, send)


async def until(happened: Callable[[], bool], seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not happened():
        assert time.monotonic() < end, "it did not happen in time"
        await asyncio.sleep(0.02)


def in_time(run: Awaitable[None], seconds: float = 10) -> None:
    async def main() -> None:
        await asyncio.wait_for(run, seconds)

    asyncio.run(main())


# -- a client that goes away ---------------------------------------------------------------


@pytest.mark.parametrize("stopping", [False, True])
@pytest.mark.parametrize("kind", CHECKS)
def test_a_client_that_leaves_ends_the_wait_its_check_is_in(
    monkeypatch: pytest.MonkeyPatch, one_slot: None, kind: str, stopping: bool
) -> None:
    monkeypatch.setattr(rengine, "stopping", lambda: stopping)  # also when the server stops
    monkeypatch.delenv("PYTACHECK_NO_SLEEP")  # the wait is what this test is about
    waiting, ended = threading.Event(), threading.Event()

    def wait_for_the_service(*_args: Any, **_kwargs: Any) -> Any:
        waiting.set()
        try:
            http.sleep(20)
        except Exception:
            pytest.fail("a module would take this for a failure of its own and go on")
        finally:
            ended.set()
        raise RuntimeError("waited to the end")

    monkeypatch.setattr(app_module, CHECKS[kind][3], wait_for_the_service)

    async def main() -> None:
        caller = Caller(create_app(), kind)
        task = asyncio.create_task(caller.run())
        await until(waiting.is_set)
        caller.leave.set()
        await until(ended.is_set)
        await task
        if kind != "stream":  # its answer had begun
            assert caller.status == 503
            assert orjson.loads(caller.body)["code"] == "engine_stopped"

    in_time(main())


@pytest.mark.parametrize("kind", [k for k in CHECKS if k != "stream-read"])
def test_a_check_whose_client_left_while_it_waited_does_not_run(
    monkeypatch: pytest.MonkeyPatch, one_slot: None, kind: str
) -> None:
    running, go_on = threading.Event(), threading.Event()
    runs: list[int] = []

    def work(*_args: Any, **_kwargs: Any) -> Any:
        runs.append(1)
        running.set()
        go_on.wait(20)
        raise app_module.ApiError(400, "done")

    monkeypatch.setattr(app_module, CHECKS[kind][3], work)

    async def main() -> None:
        app = create_app()
        first, second = Caller(app, kind), Caller(app, kind)
        busy = asyncio.create_task(first.run())
        await until(running.is_set)
        task = asyncio.create_task(second.run())
        await asyncio.sleep(0.2)
        second.leave.set()
        try:
            await asyncio.wait_for(task, 5)  # while the first still has the only slot
        finally:
            go_on.set()
        assert second.status == 503
        assert "the client went away" in orjson.loads(second.body)["error"]
        await busy
        assert runs == [1]

    in_time(main())


def test_a_server_that_stops_still_answers_python_checks(
    monkeypatch: pytest.MonkeyPatch, one_slot: None
) -> None:
    """docs/R_ENGINE.md: only R's runs are stopped then."""
    monkeypatch.setattr(rengine, "stopping", lambda: True)

    async def main() -> None:
        app = create_app()
        callers = [Caller(app, kind) for kind in ("info", "check", "batch", "stream")]
        await asyncio.gather(*(c.run() for c in callers))
        assert [c.status for c in callers] == [200, 200, 200, 200]
        assert orjson.loads(callers[-1].body.splitlines()[-1])["event"] == "complete"

    in_time(main(), 60)


# -- a service's rate limit ----------------------------------------------------------------


@pytest.mark.parametrize("kind", CHECKS)
def test_a_check_waits_at_most_a_minute_for_a_rate_limit(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    skipped: list[bool] = []

    def work(*_args: Any, **_kwargs: Any) -> Any:
        now = time.time()
        skipped.extend(http.skips_wait("api.osf.io", now + s) for s in (50, 3600))
        raise app_module.ApiError(400, "done")

    monkeypatch.setattr(app_module, CHECKS[kind][3], work)
    in_time(Caller(create_app(), kind).run())
    assert skipped == [False, True]


# -- keys ----------------------------------------------------------------------------------


def test_a_request_with_its_own_keys_gets_its_turn() -> None:
    gate = app_module._KeyGate()
    first_ends, order = threading.Event(), []

    def without_keys(name: str, wait: threading.Event | None = None) -> None:
        with gate.shared():
            order.append(name)
            if wait is not None:
                wait.wait(10)

    def with_keys(name: str) -> None:
        with gate.exclusive():
            order.append(name)

    threads = []
    for target, args in (
        (without_keys, ("first", first_ends)),
        (with_keys, ("keys",)),
        (without_keys, ("second",)),
        (with_keys, ("more keys",)),
        (without_keys, ("third",)),
    ):
        threads.append(threading.Thread(target=target, args=args, daemon=True))
        threads[-1].start()
        time.sleep(0.1)
    assert order == ["first"]  # the later ones wait behind the one with keys
    first_ends.set()
    for thread in threads:
        thread.join(10)
    assert order == ["first", "keys", "second", "more keys", "third"]


def test_checks_pass_a_request_with_keys_while_r_runs() -> None:
    gate = app_module._KeyGate()
    r_ends, order = threading.Event(), []

    def r_run(name: str) -> None:
        with gate.shared(r=True):
            order.append(name)
            r_ends.wait(10)

    def with_keys() -> None:
        with gate.exclusive():
            order.append("keys")

    threads = [threading.Thread(target=r_run, args=("r",), daemon=True)]
    threads.append(threading.Thread(target=with_keys, daemon=True))
    threads.append(threading.Thread(target=r_run, args=("more r",), daemon=True))
    for thread in threads:
        thread.start()
        time.sleep(0.1)
    with gate.shared():
        assert order == ["r"]  # the next R run still waits behind the request with keys
    r_ends.set()
    for thread in threads:
        thread.join(10)
    assert order == ["r", "keys", "more r"]


def test_a_request_with_keys_whose_client_left_lets_the_others_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running, go_on = threading.Event(), threading.Event()

    def modules(*_args: Any, **_kwargs: Any) -> Any:
        running.set()
        go_on.wait(20)
        raise app_module.ApiError(400, "done")

    monkeypatch.setattr(app_module, "_run_modules", modules)

    async def main() -> None:
        app = create_app()
        busy = asyncio.create_task(Caller(app, "check").run())
        await until(running.is_set)
        with_keys, other = Caller(app, "module"), Caller(app, "info")
        waiting = asyncio.create_task(with_keys.run())
        await asyncio.sleep(0.3)
        try:
            other_task = asyncio.create_task(other.run())
            await asyncio.sleep(0.3)
            assert other.status is None  # it waits behind the one with keys
            with_keys.leave.set()
            await asyncio.wait_for(asyncio.gather(waiting, other_task), 5)
        finally:
            go_on.set()
        assert (with_keys.status, other.status) == (503, 200)
        await busy

    in_time(main(), 30)


def test_requests_without_keys_run_side_by_side() -> None:
    gate, together = app_module._KeyGate(), threading.Barrier(3)

    def without_keys() -> None:
        with gate.shared():
            together.wait(10)

    threads = [threading.Thread(target=without_keys, daemon=True) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not together.broken


# -- the event loop ------------------------------------------------------------------------


async def health(app: Any) -> int:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return (await client.get("/health")).status_code


def test_health_answers_while_every_worker_thread_is_taken() -> None:
    import anyio.to_thread

    async def main() -> None:
        app, done = create_app(), threading.Event()
        limiter = anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = 1
        busy = asyncio.create_task(anyio.to_thread.run_sync(done.wait, 20))
        try:
            await until(lambda: limiter.borrowed_tokens == 1)
            assert await asyncio.wait_for(health(app), 5) == 200
        finally:
            done.set()
            await busy

    in_time(main(), 30)


def test_a_streamed_r_check_does_not_hold_up_the_server_while_r_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked, answered = threading.Event(), threading.Event()
    in_the_meantime: list[bool] = []

    def r_modules() -> list[str]:
        asked.set()
        in_the_meantime.append(answered.wait(5))
        raise app_module.ApiError(503, "no R here", "engine_unavailable")

    monkeypatch.setattr(app_module, "_r_modules", r_modules)

    async def main() -> None:
        app = create_app()
        caller = Caller(app, "stream")
        fields = {"modules": "marginal", "engine": "r"}
        paper = {"file": ("p.json", pc.demofile("json").read_bytes(), "application/json")}
        caller.request = httpx.Request("POST", caller.request.url, data=fields, files=paper)
        task = asyncio.create_task(caller.run())
        await until(asked.is_set)
        assert await health(app) == 200
        answered.set()
        await task
        assert caller.status == 503

    in_time(main(), 30)
    assert in_the_meantime == [True]


# -- uploads -------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["/paper/info", "/paper/check", "/paper/check/batch"])
def test_an_upload_that_is_too_big_is_not_read_into_memory(
    monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    from starlette.datastructures import UploadFile

    monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 1000)

    async def read(self: Any, size: int = -1) -> bytes:
        raise AssertionError("an upload over the limit must not be read")

    monkeypatch.setattr(UploadFile, "read", read)
    r = TestClient(create_app()).post(route, files={"file": ("p.json", b" " * 1001)})
    assert r.status_code == 413
    assert "File too large" in r.json()["error"]


@pytest.fixture
def failing_bibr(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str | None]]:
    """A bibr that can read no file, and names each by its path and the code in the list."""
    from metacheck.io import bibr as bibr_io

    codes: list[str | None] = ["corrupted_file"]

    class Failed:
        ok = False

        def __init__(self, path: str) -> None:
            self.path = path
            self.error = f"cannot open {path}"
            self.error_code = codes[0]

    def chew(target: Any, **_options: Any) -> Any:
        if isinstance(target, list):
            return [Failed(t) for t in target]
        error = ValueError(f"cannot open {target} in {Path(target).parent}")
        error.error_code = codes[0]  # type: ignore[attr-defined]
        raise error

    fake = types.ModuleType("bibr")
    fake.chew = chew  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bibr", fake)
    bibr_io.bibr_available.cache_clear()
    yield codes
    bibr_io.bibr_available.cache_clear()


PAPER_ROUTES = ["/paper/info", "/paper/check", "/paper/check?stream=ndjson", "/paper/check/batch"]


@pytest.mark.parametrize("route", PAPER_ROUTES)
def test_a_document_bibr_cannot_read_is_a_400_without_the_servers_folder(
    failing_bibr: list[str | None], route: str
) -> None:
    client = TestClient(create_app(), raise_server_exceptions=False)
    r = client.post(route, files={"file": ("broken.pdf", b"%PDF-1.4")})
    assert r.status_code == 400, r.text
    error = r.json()["error"]
    assert error.startswith("Could not extract broken.pdf: ")
    assert "cannot open broken.pdf" in error
    assert "/tmp" not in error and "tmp" not in error.lower()


@pytest.mark.parametrize("code", [None, "ocr_failed"])
@pytest.mark.parametrize("route", PAPER_ROUTES)
def test_a_failure_of_the_server_is_a_500_and_its_text_is_only_logged(
    failing_bibr: list[str | None],
    caplog: pytest.LogCaptureFixture,
    route: str,
    code: str | None,
) -> None:
    failing_bibr[0] = code
    client = TestClient(create_app(), raise_server_exceptions=False)
    r = client.post(route, files={"file": ("fine.pdf", b"%PDF-1.4")})
    assert r.status_code == 500
    assert r.json()["error"] == (
        "Could not extract fine.pdf: the extraction failed on this server."
    )
    assert "cannot open" in caplog.text and "Traceback" in caplog.text
