"""Local RegCheck server helpers (port of ``R/regcheck-local.R``).

metacheck bundles RegCheck's Python code in ``inst/regcheck/``, with a small
server of its own (``local_server.py``) that uses models in Ollama; these
functions start it via Docker (recommended, no Python setup needed) or in a
dedicated Python virtual environment. pytacheck ships the same app as ``regcheck_app.tar.gz`` (built
from metacheck's ``inst/regcheck`` with :func:`_build_app_archive`) and
unpacks it into the user data directory on first use, so the virtual
environment never lives inside the installed package.

Regenerate the archive after an upstream change with::

    python -c "from metacheck.db.regcheck_local import _build_app_archive; \\
        _build_app_archive('upstream/metacheck/inst/regcheck')"
"""

from __future__ import annotations

import atexit
import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any

from metacheck.db._utils import message, user_data_dir

__all__ = ["regcheck_setup_local", "regcheck_start_local", "regcheck_stop_local"]

_ARCHIVE = "regcheck_app.tar.gz"
_DEFAULT_TOKEN = "metacheck-local"  # noqa: S105 - public token of the local server
_EMBEDDING_MODEL = "nomic-embed-text-v2-moe"
_state: dict[str, Any] = {}


def _archive_bytes() -> bytes:
    from importlib import resources

    return resources.files("metacheck.db").joinpath(_ARCHIVE).read_bytes()


def _regcheck_app_dir() -> Path:
    """The RegCheck app directory (port of ``.regcheck_app_dir()``).

    ``REGCHECK_APP_DIR`` points at an existing checkout; otherwise the
    bundled app is unpacked (once per app version) into
    ``<user data dir>/regcheck/app-<hash>``.
    """
    override = os.environ.get("REGCHECK_APP_DIR")
    if override:
        return Path(override)
    raw = _archive_bytes()
    digest = hashlib.sha256(raw).hexdigest()[:12]
    target = user_data_dir() / "regcheck" / f"app-{digest}"
    if not (target / "local_server.py").exists():
        tmp = target.with_name(target.name + ".partial")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
            try:
                tar.extractall(tmp, filter="data")
            except TypeError:  # Python < 3.11.4: no extraction filters (our own archive)
                tar.extractall(tmp)  # noqa: S202
        shutil.rmtree(target, ignore_errors=True)
        tmp.rename(target)
    return target


def _regcheck_venv_dir() -> Path:
    """The app's Python virtual environment (port of ``.regcheck_venv_dir()``)."""
    return _regcheck_app_dir() / ".venv"


def _build_app_archive(
    src: str | os.PathLike[str], dest: str | os.PathLike[str] | None = None
) -> Path:
    """Pack metacheck's ``inst/regcheck`` into the bundled, reproducible archive."""
    src_path = Path(src)
    dest_path = Path(dest) if dest else Path(__file__).with_name(_ARCHIVE)
    files = sorted(
        (
            p
            for p in src_path.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and ".venv" not in p.parts
        ),
        key=lambda p: p.relative_to(src_path).parts,  # case-sensitive on Windows too
    )
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for p in files:
            info = tarfile.TarInfo(p.relative_to(src_path).as_posix())
            data = p.read_bytes()
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    import gzip

    gz = bytearray(gzip.compress(buf.getvalue(), compresslevel=9, mtime=0))
    gz[9] = 3  # header OS byte: Unix, whatever the platform or Python version writes
    dest_path.write_bytes(bytes(gz))
    return dest_path


def _venv_bin(venv: Path, name: str) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / (f"{name}.exe")
    return venv / "bin" / name


def regcheck_setup_local(python: str | None = None) -> Path:
    """Set up the local RegCheck server's Python environment (port of ``regcheck_setup_local()``).

    Creates a virtual environment for the bundled RegCheck app and installs its
    dependencies. Only needed for ``regcheck_start_local(method="python")``; with Docker use
    :func:`regcheck_start_local` directly.

    Requires Python 3.12+ and Ollama (https://ollama.com/download) with
    ``ollama pull llama3.2`` and ``ollama pull nomic-embed-text-v2-moe``.
    Returns the path to the virtual environment.
    """
    app_dir = _regcheck_app_dir()
    venv_dir = _regcheck_venv_dir()

    python = python or shutil.which("python3") or shutil.which("python")
    if not python:
        raise RuntimeError(
            "Python 3.12+ not found. Install it from https://www.python.org/downloads/ "
            "and ensure it is on your PATH."
        )
    try:
        ver = subprocess.run(  # noqa: S603 - trusted arguments
            [python, "--version"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        ver = ""
    ver = ver.removeprefix("Python").strip()
    numbers = re.match(r"(\d+)\.(\d+)", ver)
    if numbers is None or (int(numbers[1]), int(numbers[2])) < (3, 12):
        raise RuntimeError(
            f"RegCheck needs Python 3.12 or later, but {python} is version {ver}.\n"
            "Give the path to a later version in `python`."
        )
    message(f"Using Python: {python} ({ver})")

    if not venv_dir.exists():
        message("Creating Python virtual environment...")
        venv_cmd = [python, "-m", "venv", str(venv_dir)]
        if subprocess.run(venv_cmd, check=False).returncode != 0:  # noqa: S603
            raise RuntimeError("Failed to create virtual environment.")
    else:
        message("Virtual environment already exists, skipping creation.")

    pip = _venv_bin(venv_dir, "pip")
    message("Installing Python dependencies (this may take a few minutes)...")
    req_file = app_dir / "requirements.txt"
    if (
        subprocess.run(  # noqa: S603 - trusted arguments
            [str(pip), "install", "-r", str(req_file), "--quiet"], check=False
        ).returncode
        != 0
    ):
        raise RuntimeError("pip install failed.")

    message("\nSetup complete. Start the server with regcheck_start_local().")
    return venv_dir


def _ollama_models(base_url: str) -> list[dict[str, Any]]:
    """Models pulled in Ollama with their size and capabilities (``ellmer::models_ollama()``)."""
    from metacheck import http
    from metacheck.db._utils import resp_body_json

    base = base_url.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    resp = http.request("GET", f"{base}/api/tags", max_tries=1)
    if resp is None or resp.status_code >= 400:
        raise ConnectionError("Ollama is not running")
    models = []
    for m in resp_body_json(resp).get("models", []):
        name = m.get("name") or m.get("model")
        show = http.request("POST", f"{base}/api/show", json={"model": name}, max_tries=1)
        caps: list[str] = []
        if show is not None and show.status_code < 400:
            caps = list(resp_body_json(show).get("capabilities") or [])
        models.append({"id": name, "size": m.get("size") or 0, "capabilities": caps})
    return models


def _regcheck_ollama_models(
    ollama_url: str, model: str | None = None, embedding_model: str | None = None
) -> tuple[str, str]:
    """The language and embedding model to use (port of ``.regcheck_ollama_models()``).

    Both are checked against the models in Ollama: RegCheck cannot compare anything
    without an embedding model, and said so only in the explanation of every dimension.
    """
    try:
        models = _ollama_models(ollama_url)
    except Exception:
        models = []
    if not models:
        raise RuntimeError(
            f"Ollama is not running at {ollama_url} or has no models pulled.\n"
            "Start Ollama and pull a language model, e.g.:\n"
            "  ollama pull llama3.2"
        )

    def name(model_id: str) -> str:
        # Ollama gives the tag "latest" to a model pulled without a tag
        return model_id.removesuffix(":latest")

    def pick(wanted: str | None, found: list[dict[str, Any]], what: str, example: str) -> str:
        if wanted is not None:
            if name(wanted) in {name(m["id"]) for m in models}:
                return wanted
            raise RuntimeError(
                f"The model {wanted} is not in Ollama. Pull it with:\n  ollama pull {wanted}"
            )
        if not found:
            raise RuntimeError(
                f"No {what} model found in Ollama. Pull one, e.g.:\n  ollama pull {example}"
            )
        chosen = str(max(found, key=lambda m: m["size"])["id"])
        message(f"Auto-selected Ollama {what} model: {chosen}")
        return chosen

    # not a model that only reads text from images, however large
    lm = [m for m in models if "completion" in m["capabilities"] and "ocr" not in m["id"].lower()]
    em = [m for m in models if "embedding" in m["capabilities"]]
    em = [m for m in em if name(m["id"]) == _EMBEDDING_MODEL] or em
    return (
        pick(model, lm, "language", "llama3.2"),
        pick(embedding_model, em, "embedding", _EMBEDDING_MODEL),
    )


def _server_up(url: str) -> bool:
    from metacheck import http

    try:
        http.client().get(url, timeout=2)  # any HTTP response means it is up
    except Exception:
        return False
    return True


def regcheck_start_local(
    method: str | list[str] = ("docker", "python"),  # type: ignore[assignment]
    model: str | None = None,
    embedding_model: str | None = None,
    port: int = 8000,
) -> subprocess.Popen[bytes]:
    """Start the local RegCheck server (port of ``regcheck_start_local()``).

    Runs the bundled RegCheck app in the background, via Docker
    (``method="docker"``, recommended; the first run builds the image) or
    the virtual environment made by :func:`regcheck_setup_local`
    (``method="python"``), at ``http://localhost:<port>``. Ollama must be
    running with two models pulled: a language model (*model*, default the
    largest, except models with "ocr" in their name) and an embedding model, with
    which RegCheck finds the relevant passages (*embedding_model*, default
    ``nomic-embed-text-v2-moe`` if you have it, else the largest). Returns the
    server process; stop it with :func:`regcheck_stop_local`.

    To use Ollama on another computer, set ``OLLAMA_BASE_URL`` to its address
    (default ``http://localhost:11434``). The texts of the paper and the
    preregistration are then sent to that computer.

    Ollama silently drops the part of a question that does not fit in the model's
    context window, which is only 4,096 tokens by default on a computer with little
    video memory. RegCheck's questions are long: set ``OLLAMA_CONTEXT_LENGTH`` of the
    Ollama server to at least 32768 if your hardware allows it.

    The server has a fixed API token, which
    :func:`~metacheck.db.regcheck.regcheck_compare` uses by itself, and can be reached
    only from your own computer.
    """
    from metacheck.utils import match_arg

    choices = ("docker", "python")
    if not isinstance(method, str) and list(method) != list(choices) and len(list(method)) != 1:
        raise ValueError("'arg' must be of length 1")
    if not isinstance(method, str) and len(list(method)) == 1:
        method = next(iter(method))
    method = match_arg(method, choices)  # partial matching, like match.arg()

    app_dir = _regcheck_app_dir()
    ollama_url = (os.environ.get("OLLAMA_BASE_URL") or "http://localhost:11434").rstrip("/")
    model, embedding_model = _regcheck_ollama_models(ollama_url, model, embedding_model)
    shown = f"(model: {model}, embedding model: {embedding_model})"
    env = {**os.environ, "OLLAMA_MODEL": model, "OLLAMA_EMBEDDING_MODEL": embedding_model}
    if method == "docker":
        docker = shutil.which("docker")
        if not docker:
            raise RuntimeError(
                "Docker not found. Install it from https://www.docker.com/get-started/"
            )
        message(f"Starting local RegCheck server via Docker at http://localhost:{port} {shown} ...")
        message("(First run will build the image -- this takes a few minutes.)")
        cmd = [docker, "compose", "up", "--build", "--force-recreate"]
        # the bundled compose file publishes ${REGCHECK_PORT:-8000} (metacheck 3cd8c202, U14)
        env["REGCHECK_PORT"] = str(int(port))
        # inside Docker, localhost is the container itself
        env["REGCHECK_OLLAMA_URL"] = re.sub(
            r"^(https?://)(localhost|127\.0\.0\.1)(?=[:/]|$)", r"\1host.docker.internal", ollama_url
        )
    else:
        venv_dir = _regcheck_venv_dir()
        if not venv_dir.exists():
            raise RuntimeError("Virtual environment not found. Run regcheck_setup_local() first.")
        uvicorn = _venv_bin(venv_dir, "uvicorn")
        message(f"Starting local RegCheck server (Python) at http://localhost:{port} {shown} ...")
        env |= {"OLLAMA_BASE_URL": ollama_url, "REGCHECK_API_TOKEN": _DEFAULT_TOKEN}
        cmd = [
            str(uvicorn),
            "local_server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]

    log_path = app_dir / "regcheck-server.log"
    log = log_path.open("wb")
    proc = subprocess.Popen(cmd, cwd=app_dir, env=env, stdout=log, stderr=subprocess.STDOUT)  # noqa: S603
    log.close()
    atexit.register(_terminate, proc)

    message("Waiting for RegCheck server to become ready")
    server_url = f"http://localhost:{port}"
    deadline = time.monotonic() + 600
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            output = log_path.read_text(encoding="utf-8", errors="replace")[-5000:]
            raise RuntimeError(f"RegCheck server failed to start.\n{output}")
        if _server_up(server_url):
            ready = True
            break
        time.sleep(3)
    if not ready:
        _terminate(proc)
        raise RuntimeError("RegCheck server did not become ready within 10 minutes.")

    message(
        f"RegCheck server running (PID {proc.pid}). Stop it with regcheck_stop_local().\n"
        f"Its messages are in {log_path}"
    )
    _state.update(proc=proc, method=method)
    return proc


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def regcheck_stop_local() -> None:
    """Stop the local RegCheck server started by :func:`regcheck_start_local`.

    With Docker this also removes the container of the server (not its image).
    """
    proc = _state.get("proc")
    if proc is None or proc.poll() is not None:
        message("No local RegCheck server appears to be running.")
        return None
    if _state.get("method") == "docker":
        # the container keeps running when only the process that started it is ended
        subprocess.run(["docker", "compose", "down"], cwd=_regcheck_app_dir(), check=False)  # noqa: S607
    _terminate(proc)
    _state.clear()
    message("Local RegCheck server stopped.")
    return None
