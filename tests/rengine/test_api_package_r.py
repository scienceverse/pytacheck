"""POST /package/check with the R engine: fake-R unit/API tests and real-R tests."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import socket
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

pytest.importorskip("fastapi")
import anyio
import httpx
import respx
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck import http, rengine
from metacheck._version import UPSTREAM, __version__
from metacheck.api.app import (
    ApiError,
    _package_r_download_timeout,
    _package_r_slot_wait,
    _package_r_timeout,
    create_app,
)
from tests.rengine._fake import FAKE_COMMIT, SECRET

LINUX = sys.platform.startswith("linux")
REPO_MODULES = ["repo_check", "code_check", "data_check", "codebook_check"]
PUBLIC = "140.82.112.3"
GITHUB_API = "https://api.github.com/repos/o/repo/zipball"
CODELOAD = "https://codeload.github.com/o/repo/legacy.zip/refs/heads/main"
PACKAGE = {
    "study/README.md": "# Study\n\nA small study of reaction times.\n",
    "study/data/raw/results.csv": "id,score\n1,0.5\n2,0.7\n",
}
DATACHECK_DATA = Path(__file__).resolve().parents[1] / "datacheck_files" / "data"
REPRO_JASP = (
    Path(__file__).resolve().parents[1] / "mod_repro" / "fixtures" / "outputs" / "sample.jasp"
)
REPO_7Z = (
    Path(__file__).resolve().parents[1] / "mod_repo_check" / "fixtures" / "kinds" / "bundle.7z"
)


def zip_bytes(members: dict[str, str | bytes] = PACKAGE) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def tar_gz_bytes(members: dict[str, str | bytes] = PACKAGE) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            raw = data.encode("utf-8") if isinstance(data, str) else data
            info = tarfile.TarInfo(name=name)
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def zip_folder(folder: Path, prefix: str | None = None) -> bytes:
    root_name = prefix if prefix is not None else folder.name
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                rel = path.relative_to(folder).as_posix()
                arcname = f"{root_name}/{rel}" if root_name else rel
                zf.write(path, arcname)
    return buf.getvalue()


def upload(
    data: bytes | None = None,
    name: str = "study.zip",
    content_type: str = "application/zip",
) -> dict[str, Any]:
    return {"file": (name, zip_bytes() if data is None else data, content_type)}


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


def _survivors() -> list[int]:
    """Live processes of R runs: those with a run's mark, and those of the run users."""
    found: list[int] = []
    for pid in rengine._pids():
        try:
            environ = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            continue
        marked = any(v.startswith(b"METACHECK_R_RUN_ID=") for v in environ.split(b"\0"))
        if marked and pid != os.getpid() and not rengine._gone(rengine._stat_fields(pid)):
            found.append(pid)
    for name in rengine.isolation().users:
        found += rengine._of_user(rengine._run_user(name).uid)
    return found


@pytest.fixture
def r_env(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    monkeypatch.delenv("PYTACHECK_API_KEY", raising=False)
    monkeypatch.delenv("METACHECK_API_KEY", raising=False)
    return fake_r


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def hermetic_link(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in (
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
        "HTTP_PROXY",
        "http_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("GITHUB_PAT_GITHUB_COM", "ghp_this_servers_own_token")

    def lookup(host: str, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    http.close_client()
    yield
    http.close_client()


def _asgi_package_check(
    files: dict[str, Any] | None = None, **fields: str
) -> tuple[dict[str, Any], bytes]:
    request = httpx.Request(
        "POST",
        "http://test/package/check",
        files=upload() if files is None else files,
        data={"engine": "r", **fields},
    )
    body = request.read()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/package/check",
        "raw_path": b"/package/check",
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in request.headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }
    return scope, body


def _leaving_client(body: bytes, leave: Callable[[], bool]) -> Callable[[], Any]:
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


# -- fake-R tests ---------------------------------------------------------------------


def test_engine_python_default_and_explicit_include_engine_and_build(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METACHECK_BUILD_COMMIT", "abcdef1234567890abcdef1234567890abcdef12")
    # even when the server's default for /paper/check is r, /package/check defaults to python
    monkeypatch.setenv("METACHECK_API_ENGINE", "r")
    client = TestClient(create_app())
    expected_build = {
        "bridge_version": __version__,
        "bridge_commit": "abcdef1234567890abcdef1234567890abcdef12",
        "r_version": None,
        "metacheck_version": UPSTREAM["version"],
        "metacheck_commit": UPSTREAM["commit"],
        "isolated": False,
    }
    for data in ({}, {"engine": "python"}):
        r = client.post("/package/check", files=upload(), data=data)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["engine"] == "python"
        assert body["engine_build"] == expected_build
        assert "package_files" in {row["check"] for row in body["checks"]}


@pytest.mark.parametrize(
    ("archive", "filename", "ctype"),
    [
        (zip_bytes(), "study.zip", "application/zip"),
        (tar_gz_bytes(), "study.tar.gz", "application/gzip"),
    ],
    ids=["zip", "tar.gz"],
)
def test_engine_r_archive_unpacks_into_run_folder_and_returns_package_shape(
    r_env: Path,
    scratch: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    archive: bytes,
    filename: str,
    ctype: str,
) -> None:
    run_dir = tmp_path / "r-runs"
    run_dir.mkdir()
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(run_dir))
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    monkeypatch.setenv("METACHECK_BUILD_COMMIT", "1234567890abcdef1234567890abcdef12345678")
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(archive, filename, ctype), data={"engine": "r"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "study"
    assert body["engine"] == "r"
    assert body["engine_build"] == {
        "bridge_version": __version__,
        "bridge_commit": "1234567890abcdef1234567890abcdef12345678",
        "r_version": "4.5.3",
        "metacheck_version": "9.9.9",
        "metacheck_commit": FAKE_COMMIT,
        "isolated": False,
    }
    assert [row["check"] for row in body["checks"]] == REPO_MODULES
    assert all(set(row) == {"check", "status", "result"} for row in body["checks"])
    assert "<html" in body["report_html"]
    # what R saw: unpacked straight into the run folder under METACHECK_R_RUN_DIR
    recorded = json.loads(seen.read_text(encoding="utf-8"))
    req = recorded["request"]
    assert req["mode"] == "repository"
    assert req["modules"] == REPO_MODULES
    assert req["name"] == "study"
    assert Path(recorded["cwd"]).parent == run_dir
    assert recorded["tmpdir"] == str(Path(recorded["cwd"]) / "tmp")
    assert Path(req["repository"]).is_relative_to(Path(recorded["cwd"]) / "package")
    # internal paths are scrubbed from results and report_html, and all temp dirs are removed
    for row in body["checks"]:
        assert str(run_dir) not in (row["result"] or "")
        assert "metacheck-r-" not in (row["result"] or "")
    assert str(run_dir) not in body["report_html"]
    assert "metacheck-r-" not in body["report_html"]
    assert list(run_dir.iterdir()) == []
    assert list(scratch.iterdir()) == []


def _pinned(router: respx.MockRouter, url: str, ip: str = PUBLIC) -> respx.Route:
    parts = urlsplit(url)
    host = parts.hostname or ""
    pinned_host = f"[{ip}]" if ":" in ip else ip
    return router.get(parts._replace(netloc=pinned_host).geturl(), headers__contains={"host": host})


def test_engine_r_link_downloads_without_token_and_runs_r(
    r_env: Path, scratch: Path, hermetic_link: None
) -> None:
    client = TestClient(create_app())
    with respx.mock(assert_all_called=False) as router:
        api = _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        _pinned(router, CODELOAD).respond(
            200, content=zip_bytes(), headers={"content-type": "application/zip"}
        )
        r = client.post(
            "/package/check",
            data={"link": "https://github.com/o/repo", "engine": "r", "deadline_seconds": "700"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "repo"
    assert body["engine"] == "r"
    assert [row["check"] for row in body["checks"]] == REPO_MODULES
    assert "authorization" not in api.calls[0].request.headers
    assert list(scratch.iterdir()) == []


def test_engine_r_link_download_takes_a_checks_slot(
    r_env: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a link's download is the server's own work, not R's: like the Python route's, it takes
    # one of the checks' slots, so no more downloads run at a time than API_MAX_CHECKS
    import metacheck.datapackage._remote as remote

    monkeypatch.setenv("METACHECK_API_MAX_CHECKS", "1")
    lock = threading.Lock()
    running, peak = [0], [0]

    def fetch(link: Any, folder: str, **kwargs: Any) -> Path:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        try:
            time.sleep(0.4)
            target = Path(folder) / "repo.zip"
            target.write_bytes(zip_bytes())
            return target
        finally:
            with lock:
                running[0] -= 1

    monkeypatch.setattr(remote, "fetch_archive", fetch)
    answers: list[httpx.Response] = []
    with TestClient(create_app()) as client:

        def post() -> None:
            answers.append(
                client.post(
                    "/package/check", data={"link": "https://github.com/o/repo", "engine": "r"}
                )
            )

        threads = [threading.Thread(target=post) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    assert [a.status_code for a in answers] == [200, 200, 200], [a.text for a in answers]
    assert peak[0] == 1
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(
    "data",
    [
        {"engine": "julia"},
        {"engine": "r", "deadline_seconds": "0"},
        {"engine": "r", "deadline_seconds": "-10"},
        {"engine": "r", "deadline_seconds": "abc"},
        {"engine": "r", "deadline_seconds": "nan"},
        {"engine": "r", "deadline_seconds": "inf"},
    ],
    ids=["bad-engine", "zero", "negative", "non-numeric", "nan", "inf"],
)
def test_invalid_engine_and_deadline_are_400(
    r_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: dict[str, str]
) -> None:
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(), data=data)
    assert r.status_code == 400
    assert r.json()["error"]
    assert not seen.exists()


def test_deadline_arithmetic_helpers() -> None:
    now = 1000.0
    # no deadline: slot wait capped at min(60, r_wait), timeout = package_r_timeout
    assert _package_r_slot_wait(None, 300.0, now=now) == 60.0
    assert _package_r_slot_wait(None, 10.0, now=now) == 10.0
    assert _package_r_timeout(None, 300.0, now=now) == 300.0
    # < 60s left: 503 engine_busy before starting R
    with pytest.raises(ApiError) as slot_exc:
        _package_r_slot_wait(now + 59.9, 300.0, now=now)
    assert slot_exc.value.status == 503 and slot_exc.value.code == "engine_busy"
    with pytest.raises(rengine.REngineBusy):
        _package_r_timeout(now + 59.9, 300.0, now=now)
    with pytest.raises(rengine.REngineBusy):
        _package_r_timeout(now + 15.0, 300.0, now=now)
    # exact 60s boundary: wait 0 (immediate acquire if free), timeout = 45s
    assert _package_r_slot_wait(now + 60.0, 300.0, now=now) == 0.0
    assert _package_r_timeout(now + 60.0, 300.0, now=now) == 45.0
    # 90s left: wait capped at 30s, timeout = 75s
    assert _package_r_slot_wait(now + 90.0, 300.0, now=now) == 30.0
    assert _package_r_timeout(now + 90.0, 300.0, now=now) == 75.0
    # deadlines with time to spare (more than 60s + 300s): wait capped at 60s, timeout at 300s
    assert _package_r_slot_wait(now + 400.0, 300.0, now=now) == 60.0
    assert _package_r_timeout(now + 400.0, 300.0, now=now) == 300.0
    assert _package_r_slot_wait(now + 700.0, 300.0, now=now) == 60.0
    assert _package_r_timeout(now + 700.0, 300.0, now=now) == 300.0
    # smaller configured package_r_timeout wins over remaining - 15
    assert _package_r_timeout(now + 200.0, 120.0, now=now) == 120.0


@pytest.mark.parametrize("deadline", ["59", "30", "10"])
def test_deadline_under_60s_returns_503_before_starting_r(
    r_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deadline: str
) -> None:
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    client = TestClient(create_app())
    r = client.post(
        "/package/check",
        files=upload(),
        data={"engine": "r", "deadline_seconds": deadline},
    )
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "engine_busy"
    assert not seen.exists()


def test_deadline_eaten_by_link_download_returns_503_before_starting_r(
    r_env: Path,
    tmp_path: Path,
    hermetic_link: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    # make fetch_archive take ~1.2s with a 60.5s deadline so <60s remain once download ends
    import metacheck.datapackage._remote as remote

    real_fetch = remote.fetch_archive

    def slow_fetch(*args: Any, **kwargs: Any) -> Path:
        time.sleep(1.2)
        return real_fetch(*args, **kwargs)

    monkeypatch.setattr(remote, "fetch_archive", slow_fetch)
    client = TestClient(create_app())
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        _pinned(router, CODELOAD).respond(
            200, content=zip_bytes(), headers={"content-type": "application/zip"}
        )
        r = client.post(
            "/package/check",
            data={"link": "https://github.com/o/repo", "engine": "r", "deadline_seconds": "60.5"},
        )
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "engine_busy"
    assert not seen.exists()


def test_download_timeout_leaves_the_deadlines_last_minute_to_r() -> None:
    now = 1000.0
    assert _package_r_download_timeout(None, 300.0, now=now) == 300.0
    # the hosted limit while the deadline leaves more than it and R's minute
    assert _package_r_download_timeout(now + 700.0, 300.0, now=now) == 300.0
    assert _package_r_download_timeout(now + 360.0, 300.0, now=now) == 300.0
    # else what is left once R's minute is held back
    assert _package_r_download_timeout(now + 150.0, 300.0, now=now) == 90.0
    assert _package_r_download_timeout(now + 80.0, 300.0, now=now) == 20.0
    # never less than the floor (R then refuses if the download took that long) ...
    assert _package_r_download_timeout(now + 65.0, 300.0, now=now) == 10.0
    assert _package_r_download_timeout(now + 60.0, 300.0, now=now) == 10.0
    # ... nor more than the hosted limit
    assert _package_r_download_timeout(now + 65.0, 5.0, now=now) == 5.0
    with pytest.raises(ApiError) as exc:
        _package_r_download_timeout(now + 59.9, 300.0, now=now)
    assert exc.value.status == 503 and exc.value.code == "engine_busy"


@pytest.mark.parametrize(
    ("deadline", "low", "high"),
    [(None, 300.0, 300.0), ("700", 300.0, 300.0), ("150", 85.0, 90.0), ("62", 10.0, 10.0)],
    ids=["none", "700", "150", "62"],
)
def test_link_download_is_given_the_deadline_less_rs_minute(
    r_env: Path,
    hermetic_link: None,
    monkeypatch: pytest.MonkeyPatch,
    deadline: str | None,
    low: float,
    high: float,
) -> None:
    import metacheck.datapackage._remote as remote

    timeouts: list[float] = []
    real_fetch = remote.fetch_archive

    def spy(*args: Any, **kwargs: Any) -> Path:
        timeouts.append(kwargs["timeout"])
        return real_fetch(*args, **kwargs)

    monkeypatch.setattr(remote, "fetch_archive", spy)
    data = {"link": "https://github.com/o/repo", "engine": "r"}
    if deadline is not None:
        data["deadline_seconds"] = deadline
    client = TestClient(create_app())
    with respx.mock(assert_all_called=False) as router:
        _pinned(router, GITHUB_API).respond(302, headers={"location": CODELOAD})
        _pinned(router, CODELOAD).respond(
            200, content=zip_bytes(), headers={"content-type": "application/zip"}
        )
        r = client.post("/package/check", data=data)
    assert r.status_code == 200, r.text
    assert len(timeouts) == 1
    assert low <= timeouts[0] <= high


def test_deadline_bounds_r_timeout_to_remaining_minus_15(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_timeouts: list[float] = []
    real_run_repo = rengine.run_repository

    def spy(repository: Any, modules: Any = rengine.REPOSITORY_MODULES, **kwargs: Any) -> Any:
        t = kwargs.get("timeout")
        computed = t() if callable(t) else t
        seen_timeouts.append(computed)
        return real_run_repo(repository, modules, **kwargs)

    monkeypatch.setattr(rengine, "run_repository", spy)
    monkeypatch.setenv("METACHECK_PACKAGE_R_TIMEOUT", "300")
    client = TestClient(create_app())

    r1 = client.post(
        "/package/check", files=upload(), data={"engine": "r", "deadline_seconds": "90"}
    )
    assert r1.status_code == 200, r1.text
    assert 65.0 <= seen_timeouts[-1] <= 75.0

    r2 = client.post(
        "/package/check", files=upload(), data={"engine": "r", "deadline_seconds": "400"}
    )
    assert r2.status_code == 200, r2.text
    assert seen_timeouts[-1] == 300.0


def test_busy_r_slot_is_503_and_python_package_keeps_its_slots(
    r_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "4")
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "0.5")
    monkeypatch.setenv("METACHECK_API_MAX_CHECKS", "1")
    with TestClient(create_app()) as client:
        first: dict[str, httpx.Response] = {}
        thread = threading.Thread(
            target=lambda: first.update(
                r=client.post("/package/check", files=upload(), data={"engine": "r"})
            )
        )
        thread.start()
        _wait_for(log, "start")
        busy = client.post("/package/check", files=upload(), data={"engine": "r"})
        assert busy.status_code == 503
        assert busy.json()["code"] == "engine_busy"
        # Python /package/check still uses the general semaphore and completes while R runs
        py = client.post("/package/check", files=upload(), data={"engine": "python"})
        assert py.status_code == 200
        assert "end" not in log.read_text()
        thread.join(30)
    assert first["r"].status_code == 200


def test_r_timeout_returns_504_and_kills_children(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METACHECK_PACKAGE_R_TIMEOUT", "1")
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    if LINUX:
        monkeypatch.setenv("FAKE_R_CHILD", str(r_env.parent / "child"))
    client = TestClient(create_app())
    start = time.monotonic()
    r = client.post("/package/check", files=upload(), data={"engine": "r"})
    assert r.status_code == 504, r.text
    assert r.json() == {
        "error": "The R engine took longer than 1 seconds and was stopped.",
        "code": "engine_timeout",
    }
    assert time.monotonic() - start < 20
    assert _gone(r_env.parent / "pid")
    if LINUX:
        assert _gone(r_env.parent / "child")


def test_client_disconnect_stops_package_r_run(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    pidfile = r_env.parent / "pid"
    app = create_app()
    scope, body = _asgi_package_check()
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    start = time.monotonic()
    receive = _leaving_client(body, pidfile.exists)
    asyncio.run(asyncio.wait_for(app(scope, receive, send), 60))
    assert time.monotonic() - start < 30
    assert _gone(pidfile)
    assert _statuses(sent) == [503]
    answer = json.loads(b"".join(m.get("body", b"") for m in sent if "body" in m))
    assert answer["code"] == "engine_stopped"


def _slow_unpacking(monkeypatch: pytest.MonkeyPatch, seconds: float) -> list[str]:
    """Each member of an archive takes *seconds* to unpack; the members unpacked so far."""
    from metacheck.datapackage import _open

    done: list[str] = []
    real = _open._unpackable

    def slow(rel: str, limits: Any) -> bool:
        done.append(rel)
        time.sleep(seconds)
        return real(rel, limits)

    monkeypatch.setattr(_open, "_unpackable", slow)
    return done


def _many_files(n: int = 400) -> bytes:
    return zip_bytes(
        {"study/README.md": "# Study\n", **{f"study/d/f{i}.csv": "x" for i in range(n)}}
    )


def test_client_disconnect_stops_unpacking_before_r_starts(
    r_env: Path, tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "r-runs"
    run_dir.mkdir()
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(run_dir))
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    app = create_app()
    assert TestClient(app).get("/engines").json()["engines"]["r"]["available"] is True
    done = _slow_unpacking(monkeypatch, 0.01)
    scope, body = _asgi_package_check(files=upload(_many_files()))
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    receive = _leaving_client(body, lambda: len(done) >= 5)
    asyncio.run(asyncio.wait_for(app(scope, receive, send), 60))
    assert _statuses(sent) == [503]
    answer = json.loads(b"".join(m.get("body", b"") for m in sent if "body" in m))
    assert answer["code"] == "engine_stopped"
    assert 5 <= len(done) < 200  # stopped while it unpacked (401 members)
    assert not seen.exists()
    # what was unpacked so far, and the upload, are removed
    assert list(run_dir.iterdir()) == []
    assert list(scratch.iterdir()) == []


def test_a_stopping_server_stops_unpacking_before_r_starts(
    r_env: Path, tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.datapackage import _open

    run_dir = tmp_path / "r-runs"
    run_dir.mkdir()
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(run_dir))
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    client = TestClient(create_app())
    assert client.get("/engines").json()["engines"]["r"]["available"] is True
    done = _slow_unpacking(monkeypatch, 0.0)
    slow = _open._unpackable

    def told_to_stop(rel: str, limits: Any) -> bool:
        if len(done) == 5:
            rengine.stop_runs()  # as a signal handler does
        return bool(slow(rel, limits))

    monkeypatch.setattr(_open, "_unpackable", told_to_stop)
    try:
        r = client.post("/package/check", files=upload(_many_files()), data={"engine": "r"})
    finally:
        rengine.allow_runs()
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "engine_stopped"
    assert "the server is stopping" in r.json()["error"]
    assert 5 <= len(done) < 200  # stopped while it unpacked (401 members)
    assert not seen.exists()
    assert list(run_dir.iterdir()) == []
    assert list(scratch.iterdir()) == []


def test_deadline_stops_unpacking_before_r_starts(
    r_env: Path, tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "r-runs"
    run_dir.mkdir()
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(run_dir))
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    client = TestClient(create_app())
    assert client.get("/engines").json()["engines"]["r"]["available"] is True
    done = _slow_unpacking(monkeypatch, 0.02)  # 401 members: 8 seconds
    r = client.post(
        "/package/check",
        files=upload(_many_files()),
        data={"engine": "r", "deadline_seconds": "61.5"},
    )
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "engine_busy"
    assert 0 < len(done) < 300  # stopped once less than 60 seconds were left
    assert not seen.exists()
    assert list(run_dir.iterdir()) == []
    assert list(scratch.iterdir()) == []


def test_client_disconnect_while_waiting_for_slot_leaves_slot_free(
    r_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "3")
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "20")
    app = create_app()
    with TestClient(app) as client:
        first: dict[str, httpx.Response] = {}
        thread = threading.Thread(
            target=lambda: first.update(
                r=client.post("/package/check", files=upload(), data={"engine": "r"})
            )
        )
        thread.start()
        _wait_for(log, "start")
        scope, body = _asgi_package_check()
        sent: list[dict[str, Any]] = []

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        left_at = time.monotonic() + 0.5
        receive = _leaving_client(body, lambda: time.monotonic() > left_at)
        client.portal.call(app, scope, receive, send)  # type: ignore[union-attr]
        assert _statuses(sent) == [503]
        answer = json.loads(b"".join(m.get("body", b"") for m in sent if "body" in m))
        assert answer["code"] == "engine_stopped"
        assert "end" not in log.read_text()
        thread.join(30)
        assert first["r"].status_code == 200
        assert (
            client.post("/package/check", files=upload(), data={"engine": "r"}).status_code == 200
        )
    assert log.read_text().split() == ["start", "end", "start", "end"]


def test_a_cancelled_package_request_stops_r_and_keeps_its_r_slot_until_r_has_ended(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The request's task cancelled while R runs in a worker thread (which cannot be cancelled):
    R is stopped, and no other R run starts before it has ended, as on /paper/check."""
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "2")
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    app = create_app()
    active, peak, lock = 0, 0, threading.Lock()
    real_run = rengine.run_repository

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

    monkeypatch.setattr(rengine, "run_repository", counted)
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    def check() -> Any:
        scope, body = _asgi_package_check()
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
    # the first run was stopped (it never ended by itself); the cancelled request has no answer
    assert log.read_text().split() == ["start"] + ["start", "end"] * 3
    assert _statuses(sent) == [200, 200, 200]


def test_a_package_request_cancelled_by_its_cancel_scope_stops_r_and_waits_idly_until_it_ends(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The request run in an anyio cancel scope that is cancelled while R runs: R is stopped at
    once, no other R run starts before it has ended, and the event loop waits idly for it to
    end, as on /paper/check."""
    log = tmp_path / "log"
    monkeypatch.setenv("FAKE_R_MODE", "slow")
    monkeypatch.setenv("FAKE_R_SLEEP", "60")  # the first run is stopped long before its end
    monkeypatch.setenv("FAKE_R_LOG", str(log))
    app = create_app()
    active, peak, lock = 0, 0, threading.Lock()
    returned: list[float] = []
    real_run = rengine.run_repository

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

    monkeypatch.setattr(rengine, "run_repository", counted)
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    def check() -> Any:
        scope, body = _asgi_package_check()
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


@pytest.mark.parametrize(
    ("slot_wait", "deadline", "low", "high"),
    [(None, None, 60.0, 60.0), ("7", None, 7.0, 7.0), (None, "90", 25.0, 30.0)],
    ids=["at most a minute", "R_SLOT_WAIT", "deadline"],
)
def test_a_package_run_waits_for_a_run_user_at_most_as_long_as_for_an_r_slot(
    r_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    slot_wait: str | None,
    deadline: str | None,
    low: float,
    high: float,
) -> None:
    """The wait for a free run user is bounded as the wait for an R slot is: a minute, or
    METACHECK_R_SLOT_WAIT if lower, and no longer than the deadline leaves before R's minute."""
    if slot_wait is not None:
        monkeypatch.setenv("METACHECK_R_SLOT_WAIT", slot_wait)
    rengine.info()  # known: the version check takes no run user in the request
    waits: list[float | None] = []
    real_slot = rengine._run_user_slot

    def slot(iso: Any, wait: float | None, stop: Any) -> Any:
        waits.append(wait)
        return real_slot(iso, wait, stop)

    monkeypatch.setattr(rengine, "_run_user_slot", slot)
    data = {"engine": "r"} if deadline is None else {"engine": "r", "deadline_seconds": deadline}
    r = TestClient(create_app()).post("/package/check", files=upload(), data=data)
    assert r.status_code == 200, r.text
    assert len(waits) == 1
    assert waits[0] is not None and low <= waits[0] <= high


def test_root_without_run_user_fails_closed_before_download_or_r(
    r_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    monkeypatch.setattr(rengine, "_is_root", lambda: True)
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(), data={"engine": "r"})
    assert r.status_code == 503 and r.json()["code"] == "engine_unavailable"
    assert "R would run as root" in r.json()["error"]
    assert not seen.exists()
    # also refuses before fetching a link
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        r2 = client.post(
            "/package/check", data={"link": "https://github.com/o/repo", "engine": "r"}
        )
    assert r2.status_code == 503 and r2.json()["code"] == "engine_unavailable"
    assert router.calls.call_count == 0


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_recursive_hand_over_uses_lchown_on_deep_package_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("root-only", encoding="utf-8")
    folder = rengine._Folder(tmp_path)
    try:
        deep = folder.path / "package" / "study" / "data" / "raw" / "results.csv"
        deep.parent.mkdir(parents=True)
        deep.write_text("x\n1\n", encoding="utf-8")
        link = folder.path / "package" / "study" / "link.txt"
        os.symlink(outside, link)

        calls: list[tuple[str, int, int, bool]] = []

        def fake_chown(path: Any, uid: int, gid: int, *, follow_symlinks: bool = True) -> None:
            calls.append((str(path), uid, gid, follow_symlinks))

        monkeypatch.setattr(os, "chown", fake_chown)
        folder.hand_over(rengine._RunUser("svr", 999, 999))
    finally:
        folder.remove()

    paths = [p for p, _, _, _ in calls]
    assert all(follow is False for _, _, _, follow in calls)
    assert all((uid, gid) == (999, 999) for _, uid, gid, _ in calls)
    assert str(deep) in paths
    assert str(deep.parent) in paths
    assert str(link) in paths
    assert str(outside) not in paths
    # root folder itself is handed over last (bottom-up)
    assert paths[-1] == str(folder.path)


@pytest.mark.parametrize("mode", ["symlink", "hardlink", "fifo"])
def test_hostile_result_file_is_refused_without_leaking_secret(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    client = TestClient(create_app())
    assert client.get("/engines").json()["engines"]["r"]["available"] is True
    monkeypatch.setenv("FAKE_R_MODE", mode)
    r = client.post("/package/check", files=upload(), data={"engine": "r"})
    assert r.status_code == 500, r.text
    assert r.json()["code"] == "engine_failed"
    assert "was refused" in r.json()["error"]
    assert SECRET not in r.text


def test_lying_build_is_refused_on_package_check(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    liar = r_env.parent / "Rscript-liar"
    liar.write_text(
        f"#!{r_env.read_text().splitlines()[0][2:]}\n"
        f"import json, subprocess, sys\n"
        f"REAL = {str(r_env)!r}\n"
        "request, result = sys.argv[-2], sys.argv[-1]\n"
        "rc = subprocess.call([sys.executable, REAL] + sys.argv[1:])\n"
        "if not json.load(open(request)).get('info'):\n"
        "    data = json.load(open(result))\n"
        "    for i, name in enumerate(data['names']):\n"
        "        if name == 'metacheck_commit':\n"
        "            data['v'][i] = {'t': 'chr', 'v': ['deadbeef' * 5]}\n"
        "        if name == 'metacheck_version':\n"
        "            data['v'][i] = {'t': 'chr', 'v': ['6.6.6']}\n"
        "    json.dump(data, open(result, 'w'))\n"
        "sys.exit(rc)\n",
        encoding="utf-8",
    )
    liar.chmod(0o755)
    monkeypatch.setenv("METACHECK_R_ENGINE_RSCRIPT", str(liar))
    client = TestClient(create_app())
    assert client.get("/engines").json()["engines"]["r"]["metacheck_commit"] == FAKE_COMMIT
    r = client.post("/package/check", files=upload(), data={"engine": "r"})
    assert r.status_code == 500 and r.json()["code"] == "engine_failed", r.text
    assert "deadbeef" not in r.text and "6.6.6" not in r.text


def test_bad_archive_and_disallowed_link_are_400_without_starting_r(
    r_env: Path, tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    client = TestClient(create_app())
    # prime info so seen.json tracks only package runs
    assert client.get("/engines").json()["engines"]["r"]["available"] is True

    r1 = client.post("/package/check", files=upload(b"not a zip", "bad.zip"), data={"engine": "r"})
    assert r1.status_code == 400
    assert "cannot be read as an archive" in r1.json()["error"]

    r2 = client.post("/package/check", files=upload(zip_bytes(), "paper.pdf"), data={"engine": "r"})
    assert r2.status_code == 400
    assert "neither a folder nor an archive" in r2.json()["error"]

    r3 = client.post("/package/check", data={"link": "https://example.com/o/repo", "engine": "r"})
    assert r3.status_code == 400
    assert not seen.exists()
    assert list(scratch.iterdir()) == []


# -- the hosted unpacking limits ---------------------------------------------------------


def _unpacked(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The files each package R run's folder held once unpacked (paths under its package folder)."""
    listings: list[list[str]] = []
    real = rengine.run_repository

    def spy(repository: Any, modules: Any = rengine.REPOSITORY_MODULES, **kwargs: Any) -> Any:
        def prepare(pkg_dir: Path) -> Any:
            prepared = repository(pkg_dir)
            listings.append(
                sorted(p.relative_to(pkg_dir).as_posix() for p in pkg_dir.rglob("*") if p.is_file())
            )
            return prepared

        return real(prepare if callable(repository) else repository, modules, **kwargs)

    monkeypatch.setattr(rengine, "run_repository", spy)
    return listings


def test_hosted_limits_are_tighter_than_the_librarys_own() -> None:
    # what the tests below tell apart: each hosted limit refuses what the default allows
    from metacheck.app.package import HOSTED
    from metacheck.datapackage import _open

    assert HOSTED.files == 20_000 < _open.MAX_FILES
    assert HOSTED.ratio == 100.0 < _open.MAX_RATIO
    assert HOSTED.depth == 20 < _open.MAX_DEPTH
    assert HOSTED.unpacked == 1024**3 < _open.MAX_BYTES


def test_engine_r_refuses_an_archive_with_more_files_than_the_hosted_limit(
    r_env: Path, tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "r-runs"
    run_dir.mkdir()
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(run_dir))
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("study/README.md", "# Study\n")
        for i in range(20_000):  # 20,001 files with the README
            zf.writestr(f"study/data/f{i}.csv", "")
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(buf.getvalue()), data={"engine": "r"})
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "The archive holds more than 20,000 files"
    assert not seen.exists()
    assert list(run_dir.iterdir()) == []
    assert list(scratch.iterdir()) == []


def test_engine_r_refuses_an_archive_over_the_hosted_compression_ratio(
    r_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.datapackage import _open

    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    # the ratio counts from 1 MiB here (256 MiB on a server), so a small archive can test it
    monkeypatch.setattr(_open, "RATIO_FLOOR", 1024**2)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("study/README.md", "# Study\n")
        zf.writestr("study/data/zeros.bin", bytes(4 * 1024**2))
        zf.writestr("study/data/noise.bin", os.urandom(24 * 1024), zipfile.ZIP_STORED)
    archive = buf.getvalue()
    ratio = (4 * 1024**2 + 24 * 1024 + 8) / len(archive)
    assert 100 < ratio < _open.MAX_RATIO  # refused under the hosted limit only
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(archive), data={"engine": "r"})
    assert r.status_code == 400, r.text
    assert "more than 100 times its own size" in r.json()["error"]
    assert not seen.exists()


def test_engine_r_refuses_an_archive_that_unpacks_past_the_hosted_size(
    r_env: Path, tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses

    from metacheck.app import package as hosted

    run_dir = tmp_path / "r-runs"
    run_dir.mkdir()
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(run_dir))
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    # 1 MiB here (1 GiB on a server) so that a small archive can test it; the library's own
    # limit is 20 GiB
    monkeypatch.setattr(hosted, "HOSTED", dataclasses.replace(hosted.HOSTED, unpacked=1024**2))
    members: dict[str, str | bytes] = {**PACKAGE, "study/data/zeros.bin": bytes(2 * 1024**2)}
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(zip_bytes(members)), data={"engine": "r"})
    assert r.status_code == 400, r.text
    assert "bigger than 1 MB when extracted" in r.json()["error"]
    assert not seen.exists()
    assert list(run_dir.iterdir()) == []
    assert list(scratch.iterdir()) == []


def test_engine_r_leaves_out_members_deeper_than_the_hosted_limit(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings = _unpacked(monkeypatch)
    deep = "study/" + "/".join(f"d{i}" for i in range(24)) + "/deep.csv"  # 26 parts
    members: dict[str, str | bytes] = {**PACKAGE, deep: "id\n1\n"}
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(zip_bytes(members)), data={"engine": "r"})
    assert r.status_code == 200, r.text
    # a member deeper than 20 folders is skipped, as unsafe ones are; the rest is checked
    assert listings == [["study/README.md", "study/data/raw/results.csv"]]


# -- what a package's names and contents may do in the report ------------------------------

#: a package whose file names and codebook hold markup (zip members can be named so on any
#: system; only the check's own unpacking needs a file system that takes the names)
HOSTILE: dict[str, str | bytes] = {
    "study/README.md": "# Study\n",
    "study/data/<img src=x onerror=alert(1)>.csv": "id\n1\n",
    "study/data/[x]{onclick=alert(2)}.csv": "id\n1\n",
    # harmless tags, left open: they must not take in the rest of the page
    "study/data/<b style=color:white>hidden.csv": "id\n1\n",
    "study/data/<a href=http:evil.example>LOGIN HERE.csv": "id\n1\n",
    "study/data/<i>x.csv": "id\n1\n",
    # a markdown image would load its address
    "study/data/![i](http:evil.example).csv": "id\n1\n",
    "study/data/codebook.csv": (
        "variable,description\n"
        "id,<b onmouseover=alert(3)>id</b>\n"
        'x,<a href="javascript:alert(4)">x</a>\n'
        'y,<a href="https://example.org/" target="_blank">a link</a>\n'
    ),
}


@pytest.fixture
def layout(request: pytest.FixtureRequest) -> str:
    """Set the type of report for one test: the checklist (the default) or the full report."""
    from metacheck.report.blocks import report_type

    return report_type(request.param)


#: the two layouts, each with the scripts of its own page
LAYOUTS = pytest.mark.parametrize(
    ("layout", "scripts"), [("checklist", 0), ("full", 1)], indirect=["layout"]
)


def _whole(html: str, layout: str) -> None:
    """Each tab of the page can be opened, and no tab or table is inside an element that a
    name or a text opened (as a browser builds the page's tree)."""
    from tests.report.page_safety import tabsets, wrapped

    found = tabsets(html)
    assert bool(found) == (layout == "full")  # the checklist has headings for tabs
    assert all(buttons == panes > 0 for buttons, panes in found), found
    assert wrapped(html) == 0


@LAYOUTS
def test_package_names_and_contents_are_shown_not_run_in_the_r_report(
    r_env: Path, monkeypatch: pytest.MonkeyPatch, layout: str, scripts: int
) -> None:
    from tests.report.page_safety import look

    monkeypatch.setenv("FAKE_R_MODE", "echo")
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(zip_bytes(HOSTILE)), data={"engine": "r"})
    assert r.status_code == 200, r.text
    body = r.json()
    _whole(body["report_html"], layout)
    page = look(body["report_html"])
    assert page.problems == []
    assert page.scripts == scripts  # the page's own
    for name in ("<b style=color:white>hidden.csv", "![i](http:evil.example).csv"):
        assert page.text.count(name) >= 3
    # shown under their names, as text: in the table, the text and the tab headings
    name = "data/<img src=x onerror=alert(1)>.csv"
    assert page.text.count(name) >= 3
    assert "<b onmouseover=alert(3)>id" in page.text
    assert '<a href="javascript:alert(4)">x' in page.text
    # harmless markup stays: a link to a web address is a link
    assert "https://example.org/" in page.links
    # the JSON results are plain text, as R wrote them
    assert name in body["checks"][0]["result"]


@pytest.mark.parametrize("mode", ["error_path", "crash_path"])
def test_r_error_text_names_no_folder_of_the_server(
    r_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    run_dir = tmp_path / "r-runs"
    run_dir.mkdir()
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(run_dir))
    monkeypatch.setenv("FAKE_R_MODE", mode)
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(), data={"engine": "r"})
    assert r.status_code == 500, r.text
    body = r.json()
    assert body["code"] == "engine_failed"
    assert body["error"].startswith("The R engine failed: ")
    # the file R could not read is named within the package, not where the server keeps it
    assert "package/" in body["error"] and "missing.csv" in body["error"]
    for hidden in (str(tmp_path), str(run_dir), "metacheck-r-"):
        assert hidden not in body["error"]
    assert list(run_dir.iterdir()) == []


def test_without_folders_takes_out_an_r_runs_folder_it_was_not_told_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from metacheck.api.app import _without_folders

    run_dir = tmp_path / "r-runs"
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(run_dir))
    for base in (run_dir, Path(tempfile.gettempdir())):
        text = f"cannot open '{base}/metacheck-r-ab12_x/package/study/data/x.csv'"
        assert _without_folders(text) == "cannot open 'package/study/data/x.csv'"
        text = f"no result in {base}/metacheck-r-ab12_x/result.json"
        assert _without_folders(text) == "no result in package/result.json"


def test_broken_r_install_is_503_engine_unavailable(
    r_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "crash")
    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(), data={"engine": "r"})
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "engine_unavailable"


# -- real-R tests ---------------------------------------------------------------------


@pytest.fixture
def real_r(monkeypatch: pytest.MonkeyPatch) -> rengine.REngineInfo:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    monkeypatch.delenv("PYTACHECK_API_KEY", raising=False)
    monkeypatch.delenv("METACHECK_API_KEY", raising=False)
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


@pytest.fixture
def r_runs(monkeypatch: pytest.MonkeyPatch) -> list[rengine.RRun]:
    """The R runs of the package checks of a test, as R answered them."""
    runs: list[rengine.RRun] = []
    real = rengine.run_repository

    def spy(*args: Any, **kwargs: Any) -> rengine.RRun:
        run = real(*args, **kwargs)
        runs.append(run)
        return run

    monkeypatch.setattr(rengine, "run_repository", spy)
    return runs


def _report_unchanged_by_inert_outputs(run: rengine.RRun) -> None:
    """The checks' own markup in R's answer for a package is kept as it is."""
    from metacheck.report.inert import inert_report_html
    from metacheck.report.report import render_module_outputs

    outputs = list(run.outputs.values())
    page = render_module_outputs(outputs, None)
    assert inert_report_html(outputs, None) == page


@pytest.mark.r
def test_real_r_package_check_demofile_repo(
    real_r: rengine.REngineInfo, r_runs: list[rengine.RRun]
) -> None:
    repo = pc.demofile("repo")
    archive = zip_folder(repo)
    client = TestClient(create_app())
    r = client.post(
        "/package/check",
        files=upload(archive, "stroop_effect_paper.zip"),
        data={"engine": "r", "deadline_seconds": "400"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "stroop_effect_paper"
    assert body["engine"] == "r"
    build = body["engine_build"]
    assert build["bridge_version"] == __version__
    assert re.fullmatch(r"4\.\d+\.\d+", build["r_version"] or "")
    assert build["metacheck_version"] == real_r.metacheck_version
    assert re.fullmatch(r"[0-9a-f]{40}", build["metacheck_commit"] or "")
    assert build["isolated"] is rengine.isolation().on
    assert [row["check"] for row in body["checks"]] == REPO_MODULES
    assert all(row["status"] != "fail" for row in body["checks"]), body["checks"]
    page = body["report_html"]
    assert "<html" in page
    assert "```{r" not in page and "pytacheck-r-table" not in page
    assert "metacheck-r-" not in page
    for row in body["checks"]:
        assert "metacheck-r-" not in (row["result"] or "")
    assert _survivors() == []
    (run,) = r_runs
    _report_unchanged_by_inert_outputs(run)


@pytest.mark.r
def test_real_r_package_check_multiformat_fixtures(
    real_r: rengine.REngineInfo, r_runs: list[rengine.RRun]
) -> None:
    nested_zip = zip_bytes({"inner.csv": "id,val\n1,10\n2,20\n"})
    members: dict[str, str | bytes] = {
        "formats/README.md": "# Multi-format study\n\nData files in several formats.\n",
        "formats/code/analysis.R": "d <- read.csv('data/scores.csv')\nmean(d$score)\n",
        "formats/data/scores.csv": "id,score\n1,10\n2,20\n3,30\n",
        "formats/data/excel_new.xlsx": (DATACHECK_DATA / "xl_basic.xlsx").read_bytes(),
        "formats/data/excel_old.xls": (DATACHECK_DATA / "readxl_datasets.xls").read_bytes(),
        "formats/data/spss.sav": (DATACHECK_DATA / "labelled.sav").read_bytes(),
        "formats/data/stata.dta": (DATACHECK_DATA / "labelled.dta").read_bytes(),
        "formats/data/calc.ods": (DATACHECK_DATA / "typed.ods").read_bytes(),
        "formats/data/r_obj.rds": (DATACHECK_DATA / "study.rds").read_bytes(),
        "formats/data/r_ws.RData": (DATACHECK_DATA / "workspace.RData").read_bytes(),
        "formats/data/jasp_out.jasp": REPRO_JASP.read_bytes(),
        "formats/data/nested.zip": nested_zip,
        "formats/data/bundle.7z": REPO_7Z.read_bytes(),
    }
    client = TestClient(create_app())
    r = client.post(
        "/package/check",
        files=upload(zip_bytes(members), "formats.zip"),
        data={"engine": "r"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "formats"
    assert body["engine"] == "r"
    assert [row["check"] for row in body["checks"]] == REPO_MODULES
    assert all(row["status"] != "fail" for row in body["checks"]), body["checks"]
    by_check = {row["check"]: row for row in body["checks"]}
    assert "from 10 of them" in (by_check["data_check"]["result"] or ""), by_check["data_check"]
    assert "<html" in body["report_html"]
    assert "```{r" not in body["report_html"]
    assert _survivors() == []
    (run,) = r_runs
    _report_unchanged_by_inert_outputs(run)


@pytest.mark.r
@LAYOUTS
def test_real_r_package_check_shows_package_text_as_text(
    real_r: rengine.REngineInfo, layout: str, scripts: int
) -> None:
    from tests.report.page_safety import look

    client = TestClient(create_app())
    r = client.post("/package/check", files=upload(zip_bytes(HOSTILE)), data={"engine": "r"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert all(row["status"] != "fail" for row in body["checks"]), body["checks"]
    _whole(body["report_html"], layout)
    page = look(body["report_html"])
    assert page.problems == []
    assert page.scripts == scripts  # the page's own
    assert "<img src=x onerror=alert(1)>.csv" in page.text
    assert "<b onmouseover=alert(3)>id" in page.text
    assert "<b style=color:white>hidden.csv" in page.text
    assert _survivors() == []


@pytest.mark.r
def test_real_r_package_check_unreadable_xls_ends_cleanly(real_r: rengine.REngineInfo) -> None:
    # An unreadable/corrupt .xls (truncated OLE2 header) must end as an unreadable file in
    # data_check, never crashing R or failing the API request.
    corrupt_xls = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512
    members: dict[str, str | bytes] = {
        "badxls/README.md": "# Study with broken xls\n",
        "badxls/data/good.csv": "id,x\n1,1\n2,2\n",
        "badxls/data/broken.xls": corrupt_xls,
    }
    client = TestClient(create_app())
    r = client.post(
        "/package/check",
        files=upload(zip_bytes(members), "badxls.zip"),
        data={"engine": "r"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "r"
    by_check = {row["check"]: row for row in body["checks"]}
    assert list(by_check) == REPO_MODULES
    assert by_check["data_check"]["status"] != "fail", by_check["data_check"]
    assert "from 1 of them" in (by_check["data_check"]["result"] or ""), by_check["data_check"]
    assert "broken.xls" in body["report_html"]
    assert _survivors() == []


@pytest.mark.r
def test_real_r_cancelled_package_request_stops_r_and_keeps_its_r_slot(
    real_r: rengine.REngineInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With R metacheck itself: a package request whose task is cancelled while R runs stops R,
    and keeps its R slot until R has ended, so the next package run starts only then."""
    app = create_app()
    started = threading.Event()
    real_wait = rengine._wait

    def wait(*args: Any, **kwargs: Any) -> Any:
        started.set()  # R has started
        return real_wait(*args, **kwargs)

    monkeypatch.setattr(rengine, "_wait", wait)
    active, peak, lock = 0, 0, threading.Lock()
    ended: list[str] = []
    real_run = rengine.run_repository

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            run = real_run(*args, **kwargs)
        except rengine.REngineStopped:
            ended.append("stopped")
            raise
        finally:
            time.sleep(0.5)  # a run that takes a moment to end once it is stopped
            with lock:
                active -= 1
        ended.append("answered")
        return run

    monkeypatch.setattr(rengine, "run_repository", counted)
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    def check() -> Any:
        scope, body = _asgi_package_check()
        return app(scope, _leaving_client(body, lambda: False), send)

    async def main() -> None:
        first = asyncio.ensure_future(check())
        while not started.is_set():
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
        first.cancel()  # the request's task, while R runs in the worker thread
        await asyncio.sleep(0.1)
        second = asyncio.ensure_future(check())
        with pytest.raises(asyncio.CancelledError):
            await first
        await second

    asyncio.run(asyncio.wait_for(main(), 300))
    assert peak == 1  # the second run started only once the first had ended
    assert ended == ["stopped", "answered"]
    assert _statuses(sent) == [200]
    assert _survivors() == []


@pytest.mark.r_root
def test_real_r_isolated_package_check_as_root(isolated: rengine.Isolation) -> None:
    assert isolated.run_dir is not None
    # combine demofile("repo") (deeply nested data/raw/stroop_raw.csv) with .xls and .RData
    # so isolated svr runs recursive lchown + callr/processx helpers in an empty netns
    repo = pc.demofile("repo")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path in sorted(repo.rglob("*")):
            if path.is_file():
                zf.write(path, f"{repo.name}/{path.relative_to(repo).as_posix()}")
        zf.writestr(
            f"{repo.name}/data/excel_old.xls",
            (DATACHECK_DATA / "readxl_datasets.xls").read_bytes(),
        )
        zf.writestr(
            f"{repo.name}/data/r_ws.RData",
            (DATACHECK_DATA / "workspace.RData").read_bytes(),
        )
    client = TestClient(create_app())
    r = client.post(
        "/package/check",
        files=upload(buf.getvalue(), "stroop_effect_paper.zip"),
        data={"engine": "r", "deadline_seconds": "400"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "r"
    assert body["engine_build"]["isolated"] is True
    assert [row["check"] for row in body["checks"]] == REPO_MODULES
    assert all(row["status"] != "fail" for row in body["checks"]), body["checks"]
    assert str(isolated.run_dir) not in r.text
    assert [p for p in isolated.run_dir.iterdir() if p.name.startswith("metacheck-r-")] == []
    assert _survivors() == []


@pytest.mark.r_root
def test_real_r_isolated_package_check_waits_for_a_run_user_no_longer_than_for_an_r_slot(
    isolated: rengine.Isolation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As root with its run user: while another run of this process has the only run user, a
    package check waits for it no longer than for an R slot (here 2 seconds), then answers 503
    engine_busy, and R does not start."""
    assert len(isolated.users) == 1
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "2")
    client = TestClient(create_app())
    answer: dict[str, httpx.Response] = {}

    def check() -> None:
        answer["r"] = client.post("/package/check", files=upload(), data={"engine": "r"})

    thread = threading.Thread(target=check)
    with rengine._run_user_slot(isolated, None, None):  # another run has the run user
        start = time.monotonic()
        thread.start()
        thread.join(30)
        took = time.monotonic() - start
        answered = "r" in answer
    thread.join(120)  # a check that still waited runs once the run user is free
    assert answered, "the package check still waited for the run user after 30 seconds"
    r = answer["r"]
    assert r.status_code == 503 and r.json()["code"] == "engine_busy", r.text
    assert "is busy" in r.json()["error"]
    assert took < 20
    assert _survivors() == []
