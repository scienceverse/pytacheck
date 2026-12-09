"""The paper's Python scripts run with the user's Python, not pytacheck's own virtual environment.

``uv run`` and an activated environment put pytacheck's own ``bin`` first on ``PATH``, where
R's ``.repro_find_python()`` would find the deposit an interpreter with pytacheck's
dependencies installed (a ``google`` namespace package made ``from google.colab import drive``
fail as ``No module named 'google.colab'`` instead of ``'google'``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from metacheck.repro import python as rpy

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="shell-script interpreters")


def _shim(folder: Path, name: str, code: int = 0) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / name
    exe.write_text(f"#!/bin/sh\nexit {code}\n")
    exe.chmod(0o755)
    return exe


@pytest.fixture
def venv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A fake own virtual environment holding ``python`` and ``python3``, made from *base*."""
    own = tmp_path / "venv" / "bin"
    _shim(own, "python")
    _shim(own, "python3")
    base = _shim(tmp_path / "base" / "bin", "python3.12")
    monkeypatch.setattr(rpy, "_own_venv_scripts", lambda: str(own))
    monkeypatch.setattr(sys, "_base_executable", str(base), raising=False)
    monkeypatch.setenv("VIRTUAL_ENV", str(own.parent))
    return own


def test_own_venv_is_skipped_for_the_next_python_on_path(
    venv: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    user = _shim(tmp_path / "user", "python3")
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv), str(user.parent)]))
    assert rpy._repro_find_python() == str(user)
    assert rpy._python() == str(user)


def test_own_venv_alone_gives_the_interpreter_it_was_made_from(
    venv: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(venv))
    assert rpy._repro_find_python() == str(tmp_path / "base" / "bin" / "python3.12")


def test_no_python_anywhere_gives_an_empty_string(
    venv: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # the base interpreter is not a fallback when the own environment held no candidate
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert rpy._repro_find_python() == ""
    assert rpy._python() is None


def test_a_path_is_used_as_given(venv: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(venv))
    assert rpy._repro_find_python(str(venv / "python")) == str(venv / "python")


def test_the_scripts_environment_leaves_the_own_venv_out(
    venv: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv), str(tmp_path / "user")]))
    env = rpy._scripts_env()
    assert "VIRTUAL_ENV" not in env
    assert env["PATH"] == str(tmp_path / "user")


def test_outside_a_venv_path_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(rpy, "_own_venv_scripts", lambda: None)
    user = _shim(tmp_path / "user", "python3")
    monkeypatch.setenv("PATH", str(user.parent))
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere")
    assert rpy._repro_find_python() == str(user)
    assert rpy._scripts_env()["VIRTUAL_ENV"] == "/somewhere"


def test_the_running_venv_is_not_the_python_found() -> None:
    """In pytacheck's own virtual environment the interpreter found is never its own."""
    own = rpy._own_venv_scripts()
    exe = rpy._repro_find_python()
    if own is None or not exe:
        pytest.skip("not run from a virtual environment, or no Python found")
    assert not rpy._same_dir(os.path.dirname(exe), own)
