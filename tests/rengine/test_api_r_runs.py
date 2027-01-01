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
import anyio
import httpx
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck import rengine
from metacheck._version import UPSTREAM, __version__
from metacheck.api.app import ApiConfigError, create_app
from tests.rengine._fake import FAKE_COMMIT
from tests.rengine._holder import Holder, as_root_with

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
    if not LINUX:
        return False  # it runs (a zombie is told apart through /proc only)
    # a zombie or dying process (Z/X/x) is gone too (not our child, so not reaped here), and a
    # /proc/<pid>/stat that vanished after kill(0), or between open() and read() (ESRCH), is
    # one the kernel has finished reaping
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return True
    fields = stat.rsplit(")", 1)[-1].split()
    return not fields or fields[0] in ("Z", "X", "x")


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
    # long enough for the stand-in to start and write its pid, also on a busy macOS runner
    monkeypatch.setenv("METACHECK_R_TIMEOUT", "5")
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    if LINUX:
        monkeypatch.setenv("FAKE_R_CHILD", str(r_env.parent / "child"))
    client = TestClient(create_app())
    start = time.monotonic()
    r = r_check(client)
    assert r.status_code == 504, r.text
    assert r.json() == {
        "error": "The R engine took longer than 5 seconds and was stopped.",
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


def _serve(env: dict[str, str]) -> tuple[subprocess.Popen[bytes], str]:
    """`pytacheck serve` in a process of its own (uvicorn, its signal handling and the app's
    lifespan, as in production), once it answers."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen(
        [sys.executable, "-m", "metacheck", "serve", "--host", "127.0.0.1", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 60
    while True:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(f"{url}/health", timeout=2).status_code == 200:
                return server, url
        if server.poll() is not None or time.monotonic() > deadline:
            server.kill()
            pytest.fail("the server never started")
        time.sleep(0.2)


def _post(url: str, out: dict[str, httpx.Response], key: str) -> threading.Thread:
    def check() -> None:
        out[key] = httpx.post(
            f"{url}/paper/check",
            files=upload(),
            data={"engine": "r", "modules": "marginal"},
            timeout=180,
        )

    thread = threading.Thread(target=check)
    thread.start()
    return thread


@pytest.mark.skipif(not LINUX, reason="a run's processes are found in /proc")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_stopped_server_stops_r_at_once_and_starts_no_more(
    r_env: Path, tmp_path: Path, sig: signal.Signals
) -> None:
    """SIGTERM (or SIGINT) to `pytacheck serve`: the R run under way ends at once, long before
    its time limit; a request waiting for the R slot is answered and starts no R run; nothing
    R started outlives the server, which stops within seconds."""
    pidfile, kid, log = r_env.parent / "pid", tmp_path / "child", tmp_path / "log"
    env = dict(
        os.environ,
        FAKE_R_MODE="hang",
        FAKE_R_CHILD=str(kid),
        FAKE_R_LOG=str(log),
        METACHECK_R_TIMEOUT="120",
        METACHECK_R_SLOT_WAIT="120",
    )
    server, url = _serve(env)
    answers: dict[str, httpx.Response] = {}
    try:
        first = _post(url, answers, "first")
        _wait_for(pidfile)
        _wait_for(kid)
        second = _post(url, answers, "second")
        time.sleep(1.5)  # the second request now waits for the R slot
        sent = time.monotonic()
        server.send_signal(sig)
        code = server.wait(30)
        took = time.monotonic() - sent
        first.join(30)
        second.join(30)
    finally:
        if server.poll() is None:
            server.kill()
            server.wait(10)
    assert code in (0, -sig, 1), code
    assert took < 10, f"the server took {took:.1f} s to stop"
    for key in ("first", "second"):
        assert answers[key].status_code == 503, answers[key].text
        assert answers[key].json()["code"] == "engine_stopped"
        assert "the server is stopping" in answers[key].json()["error"]
    assert log.read_text().split() == ["start"]  # one R run: none started after the signal
    assert _gone(pidfile) and _gone(kid)


@pytest.mark.skipif(not LINUX, reason="a run's processes are found in /proc")
def test_a_server_shutdown_without_a_signal_stops_r(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A server stopped otherwise than by a signal (here TestClient ending the app's lifespan,
    which no signal handler sees) stops the R run under way when its lifespan ends."""
    pidfile, kid = r_env.parent / "pid", tmp_path / "child"
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    monkeypatch.setenv("FAKE_R_CHILD", str(kid))
    monkeypatch.setenv("METACHECK_R_TIMEOUT", "60")
    answer: dict[str, httpx.Response] = {}
    with TestClient(create_app()) as client:
        thread = threading.Thread(target=lambda: answer.update(r=r_check(client)))
        thread.start()
        _wait_for(pidfile)
        _wait_for(kid)
        start = time.monotonic()
    took = time.monotonic() - start
    thread.join(30)
    assert took < 10, f"the lifespan took {took:.1f} s to end"
    assert answer["r"].status_code == 503, answer["r"].text
    assert answer["r"].json()["code"] == "engine_stopped"
    assert _gone(pidfile) and _gone(kid)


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


LIAR = """
import json, subprocess, sys
request, result = sys.argv[-2], sys.argv[-1]
rc = subprocess.call([sys.executable, REAL] + sys.argv[1:])
if not json.load(open(request)).get("info"):
    data = json.load(open(result))
    for i, name in enumerate(data["names"]):
        if name == "metacheck_commit":
            data["v"][i] = {"t": "chr", "v": ["deadbeef" * 5]}
        if name == "metacheck_version":
            data["v"][i] = {"t": "chr", "v": ["6.6.6"]}
    json.dump(data, open(result, "w"))
sys.exit(rc)
"""

SLOW_INFO = """
import json, os, sys, time
kind = "info" if json.load(open(sys.argv[-2])).get("info") else "run"
with open(os.environ["REVIEW_LOG"], "a") as fh:
    fh.write(f"start-{kind}\\n")
time.sleep(2)
with open(os.environ["REVIEW_LOG"], "a") as fh:
    fh.write(f"end-{kind}\\n")
os.execv(sys.executable, [sys.executable, REAL] + sys.argv[1:])
"""


HANG_INFO = """
import json, os, sys, time
if json.load(open(sys.argv[-2])).get("info"):
    with open(os.environ["REVIEW_LOG"], "a") as fh:
        fh.write("start-info\\n")
    time.sleep(60)
os.execv(sys.executable, [sys.executable, REAL] + sys.argv[1:])
"""


def _wrap(fake: Path, body: str, name: str) -> Path:
    """A stand-in Rscript that runs *body* around the stand-in of conftest.py (``REAL``)."""
    script = fake.parent / name
    script.write_text(f"#!{sys.executable}\nREAL = {str(fake)!r}\n{body}", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_engine_build_is_what_r_said_with_no_paper(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that names another build than R did when asked with no paper (code run on a
    stranger's file may write anything in R's result) fails, and its words are not repeated."""
    monkeypatch.setenv("METACHECK_R_ENGINE_RSCRIPT", str(_wrap(r_env, LIAR, "Rscript-liar")))
    client = TestClient(create_app())
    assert client.get("/engines").json()["engines"]["r"]["metacheck_commit"] == FAKE_COMMIT
    r = r_check(client)
    assert r.status_code == 500 and r.json()["code"] == "engine_failed", r.text
    assert "deadbeef" not in r.text and "6.6.6" not in r.text


def test_an_r_changed_under_the_server_names_its_new_build(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(create_app())
    assert client.get("/engines").json()["engines"]["r"]["metacheck_version"] == "9.9.9"
    monkeypatch.setenv("FAKE_R_METACHECK_VERSION", "9.9.10")  # R metacheck upgraded in place
    body = r_check(client).json()
    assert body["engine_build"]["metacheck_version"] == body["metacheck_version"] == "9.9.10"
    assert client.get("/engines").json()["engines"]["r"]["metacheck_version"] == "9.9.10"


def test_a_version_check_r_does_not_answer_is_a_503_kept_for_a_moment(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """R that hangs as it loads metacheck: R is unavailable (a 503 that names the version check's
    own time limit, not a run's 504), and the answer is kept for a moment, so the next requests
    do not start R again."""
    log = tmp_path / "log"
    monkeypatch.setenv("REVIEW_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_ENGINE_RSCRIPT", str(_wrap(r_env, HANG_INFO, "Rscript-hangs")))
    monkeypatch.setattr(rengine, "INFO_TIMEOUT", 1.0)
    said = "R did not answer its version check within 1 seconds"
    with TestClient(create_app()) as client:
        r = r_check(client)
        assert r.status_code == 503, r.text
        assert r.json()["code"] == "engine_unavailable" and said in r.json()["error"]
        modules = client.get("/paper/modules", params={"engine": "r"})
        assert modules.status_code == 503, modules.text
        assert modules.json()["code"] == "engine_unavailable" and said in modules.json()["error"]
        engines = client.get("/engines").json()["engines"]["r"]
        assert engines["available"] is False and engines["code"] == "engine_unavailable"
        assert said in engines["error"]
    assert log.read_text().split() == ["start-info"]  # R was started once


def test_asking_r_takes_an_r_slot(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """GET /engines?refresh=1 (and a first look at R) starts R only in an R slot: never beside
    an R run when one R run at a time is the limit; with no slot free soon it says busy."""
    log = tmp_path / "log"
    monkeypatch.setenv("REVIEW_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_ENGINE_RSCRIPT", str(_wrap(r_env, SLOW_INFO, "Rscript-slow")))
    with TestClient(create_app()) as client:
        client.get("/engines")  # R is known now
        log.write_text("")
        out: dict[str, httpx.Response] = {}
        thread = threading.Thread(target=lambda: out.update(r=r_check(client)))
        thread.start()
        _wait_for(log, "start-run")
        refreshed = client.get("/engines", params={"refresh": "1"})
        thread.join(30)
    assert refreshed.status_code == 200 and refreshed.json()["engines"]["r"]["available"]
    assert out["r"].status_code == 200
    assert log.read_text().split() == ["start-run", "end-run", "start-info", "end-info"]
    # no R slot within the wait: busy, at once
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "0.2")
    log.write_text("")
    with TestClient(create_app()) as client:
        thread = threading.Thread(target=lambda: out.update(r=r_check(client)))
        thread.start()
        _wait_for(log, "start-run")
        rengine._INFO.clear()  # R is not known: the modules need R asked
        start = time.monotonic()
        busy = client.get("/engines", params={"refresh": "1"}).json()["engines"]["r"]
        cold = client.get("/paper/modules", params={"engine": "r"})
        took = time.monotonic() - start
        thread.join(30)
    assert took < 2
    assert busy["available"] is False and busy["code"] == "engine_busy"
    assert cold.status_code == 503 and cold.json()["code"] == "engine_busy"
    # R was asked again only after the run, in its slot (the run's build is checked)
    assert log.read_text().split() == ["start-run", "end-run", "start-info", "end-info"]


def test_r_never_gets_the_servers_key(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = "k" * 40
    monkeypatch.setenv("PYTACHECK_API_KEY", key)
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    client = TestClient(create_app())
    r = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal"},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert r.status_code == 200, r.text
    env = json.loads(seen.read_text())["env"]
    assert not {"PYTACHECK_API_KEY", "METACHECK_API_KEY"} & set(env)


def test_engines(r_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METACHECK_R_TIMEOUT", "120")
    client = TestClient(create_app())
    body = client.get("/engines").json()
    assert body["default"] == "python"
    assert body["limits"] == {
        "max_checks": os.cpu_count() or 1,
        "max_r_runs": 1,
        "r_timeout_seconds": 120.0,
        "package_r_timeout_seconds": 300.0,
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


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_two_names_of_one_uid_are_one_run_user(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pwd

    monkeypatch.setattr(
        pwd, "getpwnam", lambda name: type("Entry", (), {"pw_uid": 4242, "pw_gid": 4242})()
    )
    monkeypatch.setenv("METACHECK_R_RUN_USER", "svr,svr2")
    monkeypatch.setenv("METACHECK_API_MAX_R_RUNS", "2")
    with pytest.raises(ApiConfigError, match="names 2 run users, which are 1 user"):
        create_app()


def test_a_cancelled_request_stops_r_and_keeps_its_r_slot_until_r_has_ended(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The request's task cancelled while R runs in a worker thread (which cannot be cancelled):
    R is stopped, and no other R run starts before it has ended."""
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "2")
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "60")
    app = create_app()
    active, peak, lock = 0, 0, threading.Lock()
    real_run = rengine.run

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            return real_run(*args, **kwargs)
        finally:
            time.sleep(0.5)  # a run that takes a moment to end once it is stopped
            with lock:
                active -= 1

    monkeypatch.setattr(rengine, "run", counted)

    def check() -> Any:
        scope, body = _asgi_check()

        async def send(_message: dict[str, Any]) -> None:
            pass

        return app(scope, _leaving_client(body, lambda: False), send)

    async def main() -> None:
        first = asyncio.ensure_future(check())
        while not (log.exists() and "start" in log.read_text()):
            await asyncio.sleep(0.05)
        first.cancel()  # the request's task, while R runs in the worker thread
        await asyncio.sleep(0.1)
        first.cancel()  # cancelled again while it waits for R: it still waits R out
        second = asyncio.ensure_future(check())
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
        await asyncio.gather(check(), check())  # a slot given back twice would let these overlap

    asyncio.run(asyncio.wait_for(main(), 120))
    assert peak == 1  # no R run started beside another
    # the first run was stopped (it never ended by itself)
    assert log.read_text().split() == ["start"] + ["start", "end"] * 3


def test_a_request_cancelled_by_its_cancel_scope_stops_r_and_waits_idly_until_it_ends(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The request run in an anyio cancel scope that is cancelled while R runs (anyio then
    cancels its task again at every turn of the event loop until it has left the scope): R is
    stopped at once, no other R run starts before it has ended, and the event loop waits idly
    for it to end, not cancelled over and over (which kept it busy and the thread that stops R short
    of the GIL, for minutes)."""
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "60")  # the first run is stopped long before its end
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "60")
    app = create_app()
    active, peak, lock = 0, 0, threading.Lock()
    returned: list[float] = []
    real_run = rengine.run

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            return real_run(*args, **kwargs)
        finally:
            time.sleep(1.0)  # a run that takes a moment to end once it is stopped
            with lock:
                active -= 1
            returned.append(time.monotonic())

    monkeypatch.setattr(rengine, "run", counted)
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    def check() -> Any:
        scope, body = _asgi_check()
        return app(scope, _leaving_client(body, lambda: False), send)

    scopes: list[anyio.CancelScope] = []

    async def in_scope() -> None:
        with anyio.CancelScope() as scope:
            scopes.append(scope)
            await check()

    async def main() -> tuple[float, float, float]:
        first = asyncio.ensure_future(in_scope())
        while not (log.exists() and "start" in log.read_text()):
            await asyncio.sleep(0.05)
        monkeypatch.setenv("FAKE_R_SLEEP", "0")  # the next run ends at once
        cpu, cancelled = time.thread_time(), time.monotonic()
        scopes[0].cancel()  # while R runs in the worker thread
        await asyncio.sleep(0.1)
        second = asyncio.ensure_future(check())
        await first  # the scope takes its own cancellation: no error
        busy, waited = time.thread_time() - cpu, time.monotonic() - cancelled
        await second
        return cancelled, busy, waited

    cancelled, busy, waited = asyncio.run(asyncio.wait_for(main(), 120))
    assert scopes[0].cancelled_caught
    assert busy < waited / 4  # this thread, the event loop's, waited idly for R
    assert returned[0] - cancelled < 30  # the worker thread returned in time
    assert peak == 1  # no R run started beside another
    # the first run was stopped (it never ended by itself); the cancelled request has no answer
    assert log.read_text().split() == ["start", "start", "end"]
    assert _statuses(sent) == [200]


def test_a_cancelled_look_at_r_keeps_its_r_slot_until_r_has_answered(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """GET /engines?refresh=1 cancelled while R answers its version check in a worker thread
    (which cannot be cancelled): the R slot is kept until R has answered, so no R run starts
    beside it."""
    log = tmp_path / "log"
    monkeypatch.setenv("REVIEW_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_ENGINE_RSCRIPT", str(_wrap(r_env, SLOW_INFO, "Rscript-slow")))
    app = create_app()

    async def send(_message: dict[str, Any]) -> None:
        pass

    def engines(query: bytes) -> Any:
        scope = {
            **_asgi_check()[0],
            "method": "GET",
            "path": "/engines",
            "raw_path": b"/engines",
            "query_string": query,
            "headers": [],
        }
        return app(scope, _leaving_client(b"", lambda: False), send)

    def check() -> Any:
        scope, body = _asgi_check()
        return app(scope, _leaving_client(body, lambda: False), send)

    async def main() -> None:
        await engines(b"")  # R is known now
        log.write_text("")
        looking = asyncio.ensure_future(engines(b"refresh=1"))
        while "start-info" not in log.read_text():
            await asyncio.sleep(0.05)
        looking.cancel()  # the request's task, while R answers in the worker thread
        await asyncio.sleep(0.1)
        checking = asyncio.ensure_future(check())
        with pytest.raises(asyncio.CancelledError):
            await looking
        await checking

    asyncio.run(asyncio.wait_for(main(), 120))
    assert log.read_text().split() == ["start-info", "end-info", "start-run", "end-run"]


def test_a_request_cancelled_as_it_takes_a_slot_gives_the_slot_back() -> None:
    from metacheck.api import app as app_module

    async def main() -> None:
        sem = asyncio.Semaphore(1)
        await sem.acquire()  # taken: the request waits
        real_wait = asyncio.wait

        async def freed_then_cancelled(*_args: Any, **_kwargs: Any) -> Any:
            sem.release()  # the slot comes free, the waiting request takes it ...
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            raise asyncio.CancelledError  # ... and is cancelled at that moment

        asyncio.wait = freed_then_cancelled  # type: ignore[assignment]
        try:
            with pytest.raises(asyncio.CancelledError):
                await app_module._acquire(sem, 5.0, asyncio.Event())
        finally:
            asyncio.wait = real_wait
        assert not sem.locked()  # the slot it took was given back

    asyncio.run(main())


def test_a_request_cancelled_while_it_waits_leaves_no_claim_on_the_slot() -> None:
    from metacheck.api import app as app_module

    async def main() -> None:
        sem = asyncio.Semaphore(1)
        await sem.acquire()
        real_wait = asyncio.wait

        async def cancelled(*_args: Any, **_kwargs: Any) -> Any:
            raise asyncio.CancelledError

        asyncio.wait = cancelled  # type: ignore[assignment]
        try:
            with pytest.raises(asyncio.CancelledError):
                await app_module._acquire(sem, 5.0, asyncio.Event())
        finally:
            asyncio.wait = real_wait
        sem.release()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not sem.locked()  # no acquire left behind took it

    asyncio.run(main())


def test_a_run_waits_for_a_run_user_at_most_as_long_as_for_an_r_slot(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """METACHECK_R_SLOT_WAIT bounds a run's wait for a free run user, as for an R slot."""
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "7")
    asked: dict[str, Any] = {}
    real_run = rengine.run

    def run(*args: Any, **kwargs: Any) -> Any:
        asked.update(kwargs)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(rengine, "run", run)
    assert r_check(TestClient(create_app())).status_code == 200
    assert asked["wait"] == 7.0


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_server_ends_and_removes_what_its_run_users_left_before_it_serves(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When it starts, before its first request, a server takes its run users, ends their
    processes and removes their run folders left behind (in that order: only the run users it
    holds are touched); when it stops it ends their processes again."""
    runs = tmp_path / "runs"
    runs.mkdir()
    as_root_with(monkeypatch, runs, "svr")
    left = runs / "metacheck-r-4242-left"
    left.mkdir()
    swept: list[tuple[str, bool]] = []  # (run user, whether its run folder was still there)
    monkeypatch.setattr(
        rengine, "_end_user", lambda user, within=0: not swept.append((user.name, left.exists()))
    )
    monkeypatch.setattr(rengine, "_of_user", lambda uid: [])
    with TestClient(create_app()) as client:
        assert swept == [("svr", True)] and not left.exists()
        assert client.get("/health").status_code == 200
    assert swept == [("svr", True), ("svr", False)]


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_server_whose_run_users_another_server_holds_runs_python_only(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two servers sharing a run folder: the second holds none of the run users, so the R
    engine is unavailable there (503 engine_unavailable, also on GET /engines) and Python's
    checks run; once the first has ended, the second takes the run user (at most a few seconds
    later) and says R is available."""
    runs = tmp_path / "runs"
    runs.mkdir()
    first = Holder(runs, "svr")
    # what R said when asked (so that GET /engines starts no R as the stand-in run user)
    rengine._INFO[str(r_env)] = rengine.REngineInfo(str(r_env), "4.5.3", "9.9.9", ("marginal",))
    try:
        assert first.held == ["svr"]
        as_root_with(monkeypatch, runs, "svr")
        with TestClient(create_app()) as client:
            r = r_check(client)
            assert r.status_code == 503, r.text
            assert r.json()["code"] == "engine_unavailable"
            assert "holds none of its run users" in r.json()["error"]
            engines = client.get("/engines").json()["engines"]["r"]
            assert engines["available"] is False and engines["code"] == "engine_unavailable"
            python = client.post(
                "/paper/check", files=upload(), data={"engine": "python", "modules": "marginal"}
            )
            assert python.status_code == 200, python.text
            first.end()
            monkeypatch.setattr(rengine, "_RECLAIM_SECONDS", 0.0)  # (a few seconds later)
            engines = client.get("/engines").json()["engines"]["r"]
            assert engines["available"] is True and engines["error"] is None, engines
            assert rengine._SERVERS == [(4242,)]
    finally:
        first.end()
    assert rengine._CLAIMED == {} and rengine._SERVERS == []  # it has stopped, and let go
    assert rengine.claim_run_users() == ("svr",)
    rengine.release_run_users()


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_a_server_with_r_as_its_default_does_not_start_while_another_holds_its_run_users(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A server meant to run R checks does not start without them: with ``--engine r`` and
    every run user held by another server, it refuses to start, as when R is missing."""
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setenv("METACHECK_API_ENGINE", "r")
    first = Holder(runs, "svr")
    try:
        assert first.held == ["svr"]
        as_root_with(monkeypatch, runs, "svr")
        with pytest.raises(ApiConfigError, match="Another process holds every run user"):
            create_app()
    finally:
        first.end()
    assert rengine._CLAIMED == {} and rengine._SERVERS == []  # it took no lock for good
    assert rengine.claim_run_users() == ("svr",)
    rengine.release_run_users()
