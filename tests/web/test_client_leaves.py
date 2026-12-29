"""A one-call route whose client goes away: its job ends, or never starts."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from metacheck.web.jobs import JobManager
from tests.web.helpers import PDF, send


async def until(condition: Callable[[], bool], seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "the condition did not come true"
        await asyncio.sleep(0.02)


async def call(app: Any, leave: asyncio.Event, name: str = "hold.pdf") -> int | None:
    """POST a PDF to /api/report; the client goes away when *leave* is set."""
    request = httpx.Request("POST", "http://testserver/api/report", files={"file": (name, PDF)})
    messages = [{"type": "http.request", "body": request.read(), "more_body": False}]
    status: list[int] = []

    async def receive() -> dict[str, Any]:
        if messages:
            return messages.pop()
        await leave.wait()
        return {"type": "http.disconnect"}

    async def answer(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            status.append(message["status"])

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/report",
        "raw_path": b"/api/report",
        "query_string": b"",
        "headers": [(k.lower(), v) for k, v in request.headers.raw],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    await app(scope, receive, answer)
    return status[0] if status else None


def test_a_job_whose_client_left_is_ended(make_client: Callable[..., TestClient]) -> None:
    client = make_client()
    manager: JobManager = client.app.state.manager  # type: ignore[attr-defined]

    async def main() -> None:
        leave = asyncio.Event()
        task = asyncio.create_task(call(client.app, leave))
        await until(lambda: manager.counts() == (1, 0))
        leave.set()
        await until(lambda: manager.counts() == (0, 0))
        await asyncio.wait_for(task, 10)
        await until(lambda: not [p for p in manager.root.iterdir() if p.is_dir()])

    asyncio.run(main())


def test_a_waiting_job_whose_client_left_never_starts(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(max_running=1)
    manager: JobManager = client.app.state.manager  # type: ignore[attr-defined]
    running = send(client, "hold.pdf").json()["id"]

    async def main() -> None:
        await until(lambda: manager.counts() == (1, 0))
        leave = asyncio.Event()
        task = asyncio.create_task(call(client.app, leave))
        await until(lambda: manager.counts() == (1, 1))
        leave.set()
        await until(lambda: manager.counts() == (1, 0))
        await asyncio.wait_for(task, 10)

    asyncio.run(main())
    assert [p.name for p in manager.root.iterdir()] == [running]


def test_a_client_that_stays_gets_the_report(make_client: Callable[..., TestClient]) -> None:
    client = make_client()
    assert asyncio.run(call(client.app, asyncio.Event(), "quick.pdf")) == 200
