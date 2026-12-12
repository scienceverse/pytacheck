"""Per-module progress streaming for the R engine (rengine + POST /paper/check?stream=ndjson)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import orjson
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck import rengine
from metacheck.api.app import create_app


def upload() -> dict:
    return {"file": ("paper.json", pc.demofile("json").read_bytes(), "application/json")}


def _parse_ndjson(body: bytes) -> list[dict[str, Any]]:
    return [orjson.loads(line) for line in body.splitlines() if line.strip()]


def test_rengine_run_emits_progress_and_strips_lines_from_error_tail(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    events: list[dict[str, Any]] = []

    r_run = rengine.run(
        pc.demofile("json"),
        ["marginal", "stat_check"],
        chain=False,
        on_progress=events.append,
    )
    assert list(r_run.outputs) == ["marginal", "stat_check"]
    assert orjson.loads(seen.read_bytes())["request"]["progress"] is True
    assert [(e["event"], e["module"], e["completed"], e["total"]) for e in events] == [
        ("module_start", "marginal", 0, 2),
        ("module_complete", "marginal", 1, 2),
        ("module_start", "stat_check", 1, 2),
        ("module_complete", "stat_check", 2, 2),
    ]
    assert events[1]["status"] == "yellow"
    assert events[1]["summary_text"] == "marginal ran on to_err_is_human.json"


def test_rengine_run_module_error_progress(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "module_error")
    monkeypatch.setenv("FAKE_R_ERROR_MODULE", "stat_check")
    events: list[dict[str, Any]] = []

    r_run = rengine.run(
        pc.demofile("json"),
        ["marginal", "stat_check"],
        chain=False,
        on_progress=events.append,
    )
    assert r_run.outputs["stat_check"].traffic_light == "fail"
    assert [(e["event"], e["module"], e["completed"], e["total"]) for e in events] == [
        ("module_start", "marginal", 0, 2),
        ("module_complete", "marginal", 1, 2),
        ("module_start", "stat_check", 1, 2),
        ("module_error", "stat_check", 2, 2),
    ]
    assert events[3]["status"] == "fail"
    assert events[3]["error"] == "boom"


def test_rengine_repository_progress(fake_r: Path, tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "README.md").write_text("hi\n", encoding="utf-8")
    events: list[dict[str, Any]] = []

    r_run = rengine.run_repository(pkg, ["repo_check", "data_check"], on_progress=events.append)
    assert list(r_run.outputs) == ["repo_check", "data_check"]
    assert [(e["event"], e["module"]) for e in events] == [
        ("module_start", "repo_check"),
        ("module_complete", "repo_check"),
        ("module_start", "data_check"),
        ("module_complete", "data_check"),
    ]


def test_error_tail_parses_split_lines_rejects_bogus_and_caps_loud_stderr() -> None:
    events: list[dict[str, Any]] = []
    read, write = os.pipe()
    with os.fdopen(read, "rb") as stream, os.fdopen(write, "wb") as out:
        tail = rengine._ErrorTail(
            stream,
            on_progress=events.append,
            allowed_modules=frozenset({"marginal"}),
        )
        # Split progress line across writes.
        line = b'PYTACHECK_PROGRESS {"event":"module_start","module":"marginal","completed":0,"total":1}\n'
        out.write(line[:12])
        out.flush()
        out.write(line[12:])
        # Forged / disallowed module and malformed JSON stay out of events.
        out.write(
            b'PYTACHECK_PROGRESS {"event":"module_start","module":"evil","completed":0,"total":1}\n'
        )
        out.write(b"PYTACHECK_PROGRESS {not-json\n")
        out.write(
            b'PYTACHECK_PROGRESS {"event":"module_start","module":"marginal","completed":true,"total":1}\n'
        )
        # 64 MiB un-newlined stderr must stay bounded in memory.
        block = b"x" * (1 << 20)
        for _ in range(4):
            out.write(block)
        out.write(b"\nreal error line\n")
        out.close()

        tail_text = tail.text()
        assert len(tail._data) <= 2 * rengine._ERRORS_KEPT
        assert "real error line" in tail_text
        assert "PYTACHECK_PROGRESS" not in tail_text or "evil" in tail_text

    assert events == [{"event": "module_start", "module": "marginal", "completed": 0, "total": 1}]


def test_api_r_engine_ndjson_streaming_and_package_exclusion(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    client = TestClient(create_app())

    for pkg_mod in ("data_check", "code_check"):
        r_bad = client.post(
            "/paper/check?stream=ndjson",
            files=upload(),
            data={"engine": "r", "modules": pkg_mod},
        )
        assert r_bad.status_code == 400
        assert f"Invalid modules for the R engine: {pkg_mod}" in r_bad.json()["error"]

    plain = client.post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal,stat_check"},
    ).json()

    r = client.post(
        "/paper/check?stream=ndjson",
        files=upload(),
        data={"engine": "r", "modules": "marginal,stat_check"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/x-ndjson")
    events = _parse_ndjson(r.content)
    assert [(e["event"], e.get("module"), e["completed"], e["total"]) for e in events] == [
        ("module_start", "marginal", 0, 2),
        ("module_complete", "marginal", 1, 2),
        ("module_start", "stat_check", 1, 2),
        ("module_complete", "stat_check", 2, 2),
        ("complete", None, 2, 2),
    ]
    assert events[-1]["result"] == plain


def test_api_r_engine_ndjson_midstream_failure_emits_error_event(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    client = TestClient(create_app())
    client.get("/paper/modules", params={"engine": "r"})
    monkeypatch.setenv("FAKE_R_MODE", "error")

    r = client.post(
        "/paper/check?stream=ndjson",
        files=upload(),
        data={"engine": "r", "modules": "marginal"},
    )
    assert r.status_code == 200
    events = _parse_ndjson(r.content)
    assert len(events) == 1
    assert events[0]["event"] == "error"
    assert events[0]["code"] == "engine_failed"
    assert events[0]["status"] == 500
    assert "cannot open file" in events[0]["error"]


def test_api_ndjson_abandoned_stream_still_releases_slot(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the ASGI caller drops mid-stream, R is stopped and the R slot is freed."""
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "1")
    app = create_app()

    async def main() -> None:
        import httpx

        req = httpx.Request(
            "POST",
            "http://test/paper/check?stream=ndjson",
            files=upload(),
            data={"engine": "r", "modules": "marginal"},
        )
        body = req.read()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/paper/check",
            "raw_path": b"/paper/check",
            "query_string": b"stream=ndjson",
            "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in req.headers.items()],
            "client": ("127.0.0.1", 50000),
            "server": ("test", 80),
        }
        delivered = False
        done = asyncio.Event()

        async def receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(msg: dict[str, Any]) -> None:
            if msg["type"] == "http.response.body" and msg.get("body"):
                done.set()
                raise RuntimeError("client disconnected mid-stream")

        with pytest.raises(RuntimeError, match="client disconnected"):
            await app(scope, receive, send)

    asyncio.run(main())
    monkeypatch.setenv("FAKE_R_MODE", "ok")
    # Next request acquires the R slot immediately.
    r = TestClient(app).post(
        "/paper/check",
        files=upload(),
        data={"engine": "r", "modules": "marginal"},
    )
    assert r.status_code == 200
