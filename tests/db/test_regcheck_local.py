"""Tests for the local RegCheck server helpers (R/regcheck-local.R); processes mocked."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from metacheck.db import regcheck_local as rl


def test_bundled_app_matches_upstream(upstream_dir: Path, tmp_path: Path) -> None:
    """The bundled archive is metacheck's inst/regcheck, byte for byte."""
    rebuilt = rl._build_app_archive(upstream_dir / "inst" / "regcheck", tmp_path / "app.tar.gz")
    assert rebuilt.read_bytes() == rl._archive_bytes()


def test_app_dir_is_unpacked_once(tmp_path: Path) -> None:
    app = rl._regcheck_app_dir()
    assert app.parent == tmp_path / "data" / "regcheck"
    for name in ("Dockerfile", "LICENSE", "docker-compose.yml", "local_server.py", "UPSTREAM"):
        assert (app / name).exists()
    marker = app / "marker"
    marker.write_text("x")
    assert rl._regcheck_app_dir() == app
    assert marker.exists()  # not re-extracted
    assert rl._regcheck_venv_dir() == app / ".venv"


def test_app_dir_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REGCHECK_APP_DIR", str(tmp_path / "custom"))
    assert rl._regcheck_app_dir() == tmp_path / "custom"


def test_setup_local(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append([str(c) for c in cmd])
        if cmd[1:3] == ["-m", "venv"]:
            Path(cmd[3]).mkdir(parents=True)
        return subprocess.CompletedProcess(cmd, 0, stdout=version, stderr="")

    version = "Python 3.11.9\n"

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match=r"needs Python 3\.12 or later.* is version 3\.11\.9"):
        rl.regcheck_setup_local(python="/usr/bin/python3")
    version = "Python 3.14.0rc1\n"
    calls.clear()
    venv = rl.regcheck_setup_local(python="/usr/bin/python3")
    assert venv == rl._regcheck_venv_dir()
    assert calls[1] == ["/usr/bin/python3", "-m", "venv", str(venv)]
    assert calls[2][1:3] == ["install", "-r"]
    assert calls[2][3].endswith("requirements.txt")
    assert len(calls) == 3

    # a failing pip install is an error
    def failing(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, int("install" in cmd), stdout=version, stderr="")

    monkeypatch.setattr(subprocess, "run", failing)
    with pytest.raises(RuntimeError, match="pip install failed"):
        rl.regcheck_setup_local(python="/usr/bin/python3")


class FakeProc:
    pid = 4242

    def __init__(self) -> None:
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode or 0

    def kill(self) -> None:
        self.returncode = -9


def _ollama_router(router: respx.MockRouter, sizes: dict[str, int] | None = None) -> None:
    if sizes is None:
        sizes = {"llama3.2:latest": 2000, "big-embed:latest": 9000, "mistral:latest": 4000}
    router.get("http://localhost:11434/api/tags").mock(
        return_value=httpx.Response(
            200, json={"models": [{"name": name, "size": size} for name, size in sizes.items()]}
        )
    )

    def show(request: httpx.Request) -> httpx.Response:
        import json

        name = json.loads(request.content)["model"]
        caps = ["embedding"] if "embed" in name or "bge" in name else ["completion", "tools"]
        return httpx.Response(200, json={"capabilities": caps})

    router.post("http://localhost:11434/api/show").mock(side_effect=show)


def test_start_and_stop_local_python(monkeypatch: pytest.MonkeyPatch) -> None:
    rl._regcheck_venv_dir().mkdir(parents=True)
    started: dict[str, Any] = {}
    monkeypatch.setenv("REGCHECK_API_TOKEN", "rc_live_secret")

    def fake_popen(cmd: list[str], **kwargs: Any) -> FakeProc:
        started["cmd"] = cmd
        started.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(rl, "_server_up", lambda url: url == "http://localhost:8123")
    with respx.mock() as router:
        _ollama_router(router)
        proc = rl.regcheck_start_local(method="python", port=8123)
    assert started["cmd"][1:] == [
        "local_server:app",
        "--host",
        "127.0.0.1",
        "--port",
        "8123",
    ]
    assert Path(started["cmd"][0]).stem == "uvicorn"  # uvicorn.exe on Windows
    # the largest *language* model is selected, embeddings are skipped
    assert started["env"]["OLLAMA_MODEL"] == "mistral:latest"
    assert started["env"]["REGCHECK_API_TOKEN"] == "metacheck-local"
    assert started["env"]["OLLAMA_EMBEDDING_MODEL"] == "big-embed:latest"
    assert started["env"]["OLLAMA_BASE_URL"] == "http://localhost:11434"
    # the key of the session stays what it was
    assert os.environ["REGCHECK_API_TOKEN"] == "rc_live_secret"
    assert started["cwd"] == rl._regcheck_app_dir()

    rl.regcheck_stop_local()
    assert proc.poll() is not None
    rl.regcheck_stop_local()  # nothing running: just a message


def test_start_local_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    started: dict[str, Any] = {}

    def fake_popen(cmd: list[str], **kwargs: Any) -> FakeProc:
        started["cmd"] = cmd
        started["env"] = kwargs.get("env")
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(rl.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(rl, "_server_up", lambda url: True)
    monkeypatch.setattr(rl, "_regcheck_ollama_models", lambda _url, *_models: ("m", "e"))
    stopped: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_k: stopped.append(cmd))
    rl.regcheck_start_local(model="llama3.2")
    assert started["cmd"] == ["/usr/bin/docker", "compose", "up", "--build", "--force-recreate"]
    assert started["env"]["REGCHECK_PORT"] == "8000"
    # inside Docker, localhost is the container itself
    assert started["env"]["REGCHECK_OLLAMA_URL"] == "http://host.docker.internal:11434"
    rl.regcheck_stop_local()
    # the container keeps running when only the process that started it is ended
    assert stopped == [["docker", "compose", "down"]]
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost.lab:1/")
    # U14: the compose file publishes the port in REGCHECK_PORT (metacheck ignored `port`)
    rl.regcheck_start_local(model="llama3.2", port=8123)
    assert started["cmd"] == ["/usr/bin/docker", "compose", "up", "--build", "--force-recreate"]
    assert started["env"]["REGCHECK_PORT"] == "8123"
    assert started["env"]["REGCHECK_OLLAMA_URL"] == "http://localhost.lab:1"
    rl.regcheck_stop_local()


def test_ollama_models_are_checked_and_chosen() -> None:
    sizes = {"glm-ocr": 9, "small": 1, "big": 5, "bge-m3": 2}

    def choose(*wanted: str) -> tuple[str, str]:
        with respx.mock() as router:
            _ollama_router(router, sizes)
            return rl._regcheck_ollama_models("http://localhost:11434", *wanted)

    # not a model that only reads images, however large
    assert choose() == ("big", "bge-m3")
    assert choose("small:latest")[0] == "small:latest"
    with pytest.raises(RuntimeError, match="ollama pull absent"):
        choose("absent")

    sizes["nomic-embed-text-v2-moe:latest"] = 1
    assert choose()[1] == "nomic-embed-text-v2-moe:latest"

    sizes = {"glm-ocr": 9, "small": 1}
    with pytest.raises(RuntimeError, match="ollama pull nomic-embed-text-v2-moe"):
        choose()
    del sizes["small"]
    with pytest.raises(RuntimeError, match="No language model"):
        choose()


def test_start_local_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="should be one of"):
        rl.regcheck_start_local(method="conda", model="m")
    with respx.mock() as router:
        router.get("http://localhost:11434/api/tags").mock(side_effect=httpx.ConnectError("x"))
        with pytest.raises(RuntimeError, match="Ollama is not running at http://localhost:11434"):
            rl.regcheck_start_local()
    monkeypatch.setattr(rl, "_regcheck_ollama_models", lambda _url, *_models: ("m", "e"))
    with pytest.raises(RuntimeError, match="regcheck_setup_local"):
        rl.regcheck_start_local(method="python", model="m")
    monkeypatch.setattr(rl.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="Docker not found"):
        rl.regcheck_start_local(method="docker", model="m")


def test_start_local_process_dies(monkeypatch: pytest.MonkeyPatch) -> None:
    rl._regcheck_venv_dir().mkdir(parents=True)

    def dead(cmd: list[str], **kwargs: Any) -> FakeProc:
        kwargs["stdout"].write(b"boom: cannot bind")
        proc = FakeProc()
        proc.returncode = 1
        return proc

    monkeypatch.setattr(subprocess, "Popen", dead)
    monkeypatch.setattr(rl, "_regcheck_ollama_models", lambda _url, *_models: ("m", "e"))
    monkeypatch.setattr(rl, "_server_up", lambda url: False)
    with pytest.raises(RuntimeError, match="failed to start"):
        rl.regcheck_start_local(method="python", model="m")
