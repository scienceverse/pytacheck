"""The R engine behind the REST API: its time limit, its R slot, the client going away, a
stopping server, fail-closed isolation and provenance (with the stand-in Rscript)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
import httpx
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck import rengine
from metacheck._version import UPSTREAM, __version__
from metacheck.api.app import ApiConfigError, create_app
from tests.rengine._fake import FAKE_COMMIT

LINUX = sys.platform.startswith("linux")


def upload() -> dict:
    return {"file": ("paper.json", pc.demofile("json").read_bytes(), "application/json")}


def r_check(client: TestClient, **fields: str) -> httpx.Response:
    return client.post(
        "/paper/check", files=upload(), data={"engine": "r", "modules": "marginal", **fields}
    )


def _gone(pidfile: Path) -> bool:
    pid = int(pidfile.read_text())
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"


def _wait_for(path: Path, text: str = "", seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists() or text not in path.read_text() or not path.read_text().strip():
        assert time.monotonic() < deadline, f"{path.name} never said {text!r}"
        time.sleep(0.05)


@pytest.fixture
def r_env(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    return fake_r


def test_a_run_past_its_time_limit_is_a_504(r_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METACHECK_R_TIMEOUT", "1")
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    if LINUX:
        monkeypatch.setenv("FAKE_R_CHILD", str(r_env.parent / "child"))
    client = TestClient(create_app())
    start = time.monotonic()
    r = r_check(client)
    assert r.status_code == 504, r.text
    assert r.json() == {
        "error": "The R engine took longer than 1 seconds and was stopped.",
        "code": "engine_timeout",
    }
    assert time.monotonic() - start < 20
    assert _gone(r_env.parent / "pid")
    if LINUX:  # what R started in a session of its own is gone too
        assert _gone(r_env.parent / "child")


def test_a_busy_r_slot_is_a_503_and_python_keeps_its_slots(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "4")
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "0.5")
    monkeypatch.setenv("METACHECK_API_MAX_CHECKS", "1")
    with TestClient(create_app()) as client:
        first: dict[str, httpx.Response] = {}
        thread = threading.Thread(target=lambda: first.update(r=r_check(client)))
        thread.start()
        _wait_for(log, "start")
        busy = r_check(client)
        assert busy.status_code == 503
        assert busy.json()["code"] == "engine_busy"
        # the one check slot is free: R runs in an R slot of its own
        python = client.post(
            "/paper/check", files=upload(), data={"engine": "python", "modules": "marginal"}
        )
        assert python.status_code == 200
        assert "end" not in log.read_text()  # while R still ran
        thread.join(30)
    assert first["r"].status_code == 200


def test_r_runs_one_at_a_time(r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "1")
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    answers: list[int] = []
    with TestClient(create_app()) as client:
        client.get("/paper/modules", params={"engine": "r"})
        threads = [
            threading.Thread(target=lambda: answers.append(r_check(client).status_code))
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    assert answers == [200, 200]
    assert log.read_text().split() == ["start", "end", "start", "end"]


def _asgi_check() -> tuple[dict[str, Any], bytes]:
    """The ASGI scope and body of an ``engine=r`` check of the demo paper."""
    request = httpx.Request(
        "POST",
        "http://test/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal"},
    )
    body = request.read()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/paper/check",
        "raw_path": b"/paper/check",
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in request.headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }
    return scope, body


def _leaving_client(body: bytes, leave: Callable[[], bool]) -> Callable[[], Any]:
    """An ASGI ``receive`` that sends *body*, then the client's going away once *leave()*."""
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        while not leave():
            await asyncio.sleep(0.05)
        return {"type": "http.disconnect"}

    return receive


def _statuses(sent: list[dict[str, Any]]) -> list[int]:
    return [m["status"] for m in sent if m["type"] == "http.response.start"]


def test_the_client_going_away_stops_r(r_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    pidfile = r_env.parent / "pid"
    app = create_app()
    scope, body = _asgi_check()
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    start = time.monotonic()
    receive = _leaving_client(body, pidfile.exists)  # the client leaves once R runs
    asyncio.run(asyncio.wait_for(app(scope, receive, send), 60))
    assert time.monotonic() - start < 30
    assert _gone(pidfile)
    assert _statuses(sent) == [503]


def test_a_client_gone_while_waiting_for_the_r_slot_leaves_it_free(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "3")
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "20")
    app = create_app()
    with TestClient(app) as client:
        first: dict[str, httpx.Response] = {}
        thread = threading.Thread(target=lambda: first.update(r=r_check(client)))
        thread.start()
        _wait_for(log, "start")
        # a second request waits for the R slot, and its client leaves after half a second
        scope, body = _asgi_check()
        sent: list[dict[str, Any]] = []

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        left_at = time.monotonic() + 0.5
        receive = _leaving_client(body, lambda: time.monotonic() > left_at)
        client.portal.call(app, scope, receive, send)  # type: ignore[union-attr]
        assert _statuses(sent) == [503]
        answer = json.loads(b"".join(m.get("body", b"") for m in sent if "body" in m))
        assert answer["code"] == "engine_stopped"
        assert "end" not in log.read_text()  # it was answered while the first still ran
        thread.join(30)
        assert first["r"].status_code == 200
        # the slot is free again: the request that left neither kept it nor gave back one
        # it never had
        assert r_check(client).status_code == 200
    assert log.read_text().split() == ["start", "end", "start", "end"]


@pytest.mark.skipif(not LINUX, reason="a run's processes are found in /proc")
def test_a_stopping_server_leaves_no_r_behind(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SIGTERM to `pytacheck serve`: the R run in flight ends at its time limit and is
    answered, and nothing it started outlives the server."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    kid = tmp_path / "child"
    env = dict(os.environ, FAKE_R_MODE="hang", FAKE_R_CHILD=str(kid), METACHECK_R_TIMEOUT="3")
    server = subprocess.Popen(
        [sys.executable, "-m", "metacheck", "serve", "--host", "127.0.0.1", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 60
        while True:
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(f"{url}/health", timeout=2).status_code == 200:
                    break
            assert server.poll() is None and time.monotonic() < deadline, "the server never started"
            time.sleep(0.2)
        answer: dict[str, httpx.Response] = {}

        def check() -> None:
            answer["r"] = httpx.post(
                f"{url}/paper/check",
                files=upload(),
                data={"engine": "r", "modules": "marginal"},
                timeout=60,
            )

        thread = threading.Thread(target=check)
        thread.start()
        _wait_for(r_env.parent / "pid")
        _wait_for(kid)
        server.send_signal(signal.SIGTERM)
        # uvicorn ends by the signal it caught, once its requests are answered
        assert server.wait(30) in (0, -signal.SIGTERM)
        thread.join(30)
    finally:
        if server.poll() is None:
            server.kill()
            server.wait(10)
    assert answer["r"].status_code == 504
    assert _gone(r_env.parent / "pid") and _gone(kid)


def test_engine_build_and_chain(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    monkeypatch.setenv("METACHECK_BUILD_COMMIT", "1234567890abcdef1234567890abcdef12345678")
    client = TestClient(create_app())
    body = r_check(client).json()
    assert body["engine_build"] == {
        "bridge_version": __version__,
        "bridge_commit": "1234567890abcdef1234567890abcdef12345678",
        "r_version": "4.5.3",
        "metacheck_version": "9.9.9",
        "metacheck_commit": FAKE_COMMIT,
        "isolated": False,
    }
    assert body["chain"] is False and json.loads(seen.read_text())["request"]["chain"] is False
    chained = r_check(client, chain="true").json()
    assert chained["chain"] is True and json.loads(seen.read_text())["request"]["chain"] is True
    python = client.post("/paper/check", files=upload(), data={"modules": "marginal"}).json()
    assert python["engine_build"] == {
        "bridge_version": __version__,
        "bridge_commit": "1234567890abcdef1234567890abcdef12345678",
        "r_version": None,
        "metacheck_version": UPSTREAM["version"],
        "metacheck_commit": UPSTREAM["commit"],
        "isolated": False,
    }
    refused = client.post("/paper/check", files=upload(), data={"chain": "true"})
    assert refused.status_code == 400 and "needs engine=r" in refused.json()["error"]


def test_engines(r_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METACHECK_R_TIMEOUT", "120")
    client = TestClient(create_app())
    body = client.get("/engines").json()
    assert body["default"] == "python"
    assert body["limits"] == {
        "max_checks": os.cpu_count() or 1,
        "max_r_runs": 1,
        "r_timeout_seconds": 120.0,
        "r_slot_wait_seconds": 300.0,
    }
    r = body["engines"]["r"]
    assert r["available"] is True and r["error"] is None
    assert r["modules"] == ["marginal", "stat_check", "data_check"]
    assert r["metacheck_commit"] == FAKE_COMMIT and r["isolated"] is False
    assert body["engines"]["python"]["metacheck_version"] == UPSTREAM["version"]
    # R broke: the answer is kept until asked again
    monkeypatch.setenv("FAKE_R_MODE", "crash")
    assert client.get("/engines").json()["engines"]["r"]["available"] is True
    broken = client.get("/engines", params={"refresh": "1"}).json()["engines"]["r"]
    assert broken["available"] is False and broken["code"] == "engine_unavailable"
    assert "no package called 'metacheck'" in broken["error"]
    # and mended: "R unavailable" is not kept for the life of the server either
    monkeypatch.setenv("FAKE_R_MODE", "ok")
    assert client.get("/engines").json()["engines"]["r"]["available"] is False
    assert client.get("/engines", params={"refresh": "1"}).json()["engines"]["r"]["available"]


def test_root_without_a_run_user_refuses_r(r_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rengine, "_is_root", lambda: True)
    client = TestClient(create_app())
    r = r_check(client)
    assert r.status_code == 503 and r.json()["code"] == "engine_unavailable"
    assert "R would run as root" in r.json()["error"]
    monkeypatch.setenv("METACHECK_API_ENGINE", "r")
    with pytest.raises(ApiConfigError, match="R would run as root"):
        create_app()


def test_each_r_slot_needs_a_run_user_of_its_own(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METACHECK_R_RUN_USER", "svr")
    monkeypatch.setenv("METACHECK_API_MAX_R_RUNS", "2")
    with pytest.raises(ApiConfigError, match="names 1 run user"):
        create_app()
