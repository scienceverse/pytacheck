"""The Docker backend (port of the docker tests in test-reproducibility_check.R).

``docker`` itself is replaced by fakes (the ``_docker`` seam); a test with a
real daemon runs only when Docker is available.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import time
import types
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.repro import docker
from metacheck.repro.docker import (
    repro_docker_available,
    repro_install_deps_docker,
    repro_run_scripts_docker,
)


def _na(s: pd.Series) -> list[Any]:
    return [None if pd.isna(v) else v for v in s.tolist()]


def _mount(args: list[str], target: str) -> str:
    """The host side of the ``-v host:target`` mount in docker *args*."""
    for i, a in enumerate(args):
        # host:target[:ro], where a Windows host path has a drive colon of its own
        m = re.fullmatch(r"(.+):(/[^:]*)(?::ro)?", args[i + 1]) if a == "-v" else None
        if m and m.group(2) == target:
            return m.group(1)
    raise AssertionError(f"no mount for {target}: {args}")


# availability and small helpers ------------------------------------------------------


def test_docker_available_shape() -> None:
    res = repro_docker_available()
    assert set(res) == {"ok", "msg"}
    assert isinstance(res["ok"], bool)
    assert (res["msg"] == "") == res["ok"]


def test_docker_not_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docker.shutil, "which", lambda _: None)
    res = repro_docker_available()
    assert res["ok"] is False
    assert res["msg"].startswith("the 'docker' command was not found on PATH.")


def test_docker_daemon_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docker.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(docker, "_docker", lambda args, **kw: {"status": 1, "timeout": False})
    res = repro_docker_available()
    assert res == {
        "ok": False,
        "msg": "Docker does not appear to be running. Start Docker Desktop and try again.",
    }


def test_docker_daemon_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docker.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(docker, "_docker", lambda args, **kw: {"status": 0, "timeout": False})
    assert repro_docker_available() == {"ok": True, "msg": ""}


@pytest.mark.parametrize(
    ("answers", "waits", "expected"),
    [
        # a late answer earns another, longer try (#560); an answer stops the tries
        ([True, False], [15, 30], {"ok": True, "msg": ""}),
        ([True, True, False], [15, 30, 60], {"ok": True, "msg": ""}),
        (
            [True, True, True],
            [15, 30, 60],
            {
                "ok": False,
                "msg": "Docker did not answer within 60 seconds, after two shorter tries. "
                "It may be busy; try again when it has less to do.",
            },
        ),
        # a failing answer is not tried again
        (
            ["down"],
            [15],
            {
                "ok": False,
                "msg": "Docker does not appear to be running. Start Docker Desktop and try again.",
            },
        ),
    ],
)
def test_docker_available_tries_a_slow_daemon_again(
    monkeypatch: pytest.MonkeyPatch, answers: list[Any], waits: list[int], expected: dict[str, Any]
) -> None:
    seen: list[float] = []

    def fake(args: list[str], *, timeout: float, **kw: Any) -> dict[str, Any]:
        assert args == ["info"]
        late = answers[len(seen)]
        seen.append(timeout)
        if late == "down":
            return {"status": 1, "timeout": False, "stdout": ""}
        return {"status": None if late else 0, "timeout": late, "stdout": ""}

    monkeypatch.setattr(docker.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(docker, "_docker", fake)
    assert repro_docker_available() == expected
    assert seen == waits


def test_container_name() -> None:
    a, b = docker._repro_docker_container_name(), docker._repro_docker_container_name()
    assert re.fullmatch(r"repro_repro_[0-9a-f]+", a)
    assert a != b


def test_docker_stop_is_best_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def boom(args: list[str], **kw: Any) -> Any:
        seen.append(args)
        raise RuntimeError("no such container")

    monkeypatch.setattr(docker, "_docker", boom)
    assert docker._repro_docker_stop("repro_x") is None
    assert seen == [["stop", "--time", "5", "repro_x"]]


def test_resource_args() -> None:
    from metacheck.utils import local_options

    # --ulimit core=1 is always there: a crashing R writes no core file (metacheck 0.4.x)
    assert docker._repro_docker_resource_args() == ["--ulimit", "core=1"]
    with local_options({"metacheck.docker_resource_limits": {"cpus": 2, "memory_gb": 3.5}}):
        assert docker._repro_docker_resource_args() == [
            "--ulimit",
            "core=1",
            "--cpus",
            "2",
            "--memory",
            "3.5g",
        ]


def test_container_path(tmp_path: Path) -> None:
    root = tmp_path / "sb"
    (root / "a").mkdir(parents=True)
    (root / "a" / "b.R").write_text("x\n")
    assert (
        docker._repro_docker_container_path(str(root / "a" / "b.R"), str(root)) == "/sandbox/a/b.R"
    )
    assert docker._repro_docker_container_path(str(root), str(root)) == "/sandbox/"
    assert docker._repro_docker_container_path("/elsewhere/x.R", str(root)) == "/sandbox/x.R"


def test_image_for() -> None:
    assert docker._repro_docker_image_for(["4.3.1"]) == docker._REPRO_DOCKER_DEFAULT_IMAGE
    assert docker._repro_docker_image_for(["4.3.1"], True) == "rocker/r-ver:4.3.1"
    assert docker._repro_docker_image_for([], True) == "rocker/r-ver:latest"
    assert docker._repro_docker_image_for([None, "\n4.5.0"], True) == "rocker/r-ver:4.5.0"
    assert docker._repro_docker_image_for(["4.5.0 patched"], True) == "rocker/r-ver:latest"


def test_image_options() -> None:
    from metacheck.utils import local_options

    # metacheck.docker_image names another image, to try one before it is published; a
    # declared R version still wins when asked for
    with local_options({"metacheck.docker_image": "example/r:test"}):
        assert docker._repro_docker_image_for(["4.3.1"]) == "example/r:test"
        assert docker._repro_docker_image_for(["4.3.1"], True) == "rocker/r-ver:4.3.1"
    # metacheck.docker_image_py is the Python runners' default image; a given one wins
    assert docker._repro_docker_image_py() == docker._REPRO_DOCKER_DEFAULT_IMAGE_PY
    with local_options({"metacheck.docker_image_py": "example/py:test"}):
        assert docker._repro_docker_image_py() == "example/py:test"
        assert docker._repro_docker_image_py("example/py2:test") == "example/py2:test"


def test_make_names() -> None:
    assert [docker._make_names(x) for x in ["1a.R", "a b.R", ".2x", "if", "_x", None]] == [
        "X1a.R",
        "a.b.R",
        "X.2x",
        "if.",
        "X_x",
        "NA.",
    ]


# the generated install.R (issue #418) -------------------------------------------------


def test_install_script_parses_for_a_long_dependency_list(rscript: str, tmp_path: Path) -> None:
    pkgs = [
        "bayestestR", "brms", "broom", "broom.mixed", "dplyr", "ggdist", "ggh4x",
        "ggnewscale", "ggpubr", "ggridges", "janitor", "lubridate", "modelr", "moments",
        "PearsonDS", "scales", "tidybayes", "tidyverse",
    ]  # fmt: skip
    deps = pd.DataFrame(
        {"package": pkgs, "source": ["cran"] * len(pkgs), "ref": [None] * len(pkgs)}
    )
    header = docker._install_script(deps)[:3]
    assert len(header) == 3
    assert all(re.match(r"^\.repro_docker_(pkgs|srcs|refs) <- ", h) for h in header)
    script = tmp_path / "h.R"
    script.write_text(
        "\n".join(header)
        + '\ncat(identical(.repro_docker_pkgs, c("'
        + '", "'.join(pkgs)
        + '")), all(is.na(.repro_docker_refs)), length(.repro_docker_refs), "\\n")\n'
    )
    out = subprocess.run([rscript, str(script)], capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["TRUE", "TRUE", str(len(pkgs))]


def test_install_script_reports_the_unavailable_warning(rscript: str, tmp_path: Path) -> None:
    # issue #421: install.packages() only warns for a package it cannot find; the
    # script keeps that warning as the reason instead of "installed but ... not loadable"
    deps = pd.DataFrame({"package": ["zzznotapackagezzz"], "source": ["cran"], "ref": [None]})
    lines = docker._install_script(deps)
    assert any("withCallingHandlers" in ln for ln in lines)
    assert any('grep("is not available|non-zero exit status", warns' in ln for ln in lines)
    repo = tmp_path / "repo" / "src" / "contrib"
    repo.mkdir(parents=True)
    (repo / "PACKAGES").write_text("")
    lib = tmp_path / "lib"
    # run the script with the container's paths swapped for local ones
    script = "\n".join(lines)
    # forward slashes and a file URL, so a Windows path is not read as R escapes;
    # source packages, as Windows R otherwise looks for binaries the repository lacks
    script = script.replace('"/rlib"', f'"{lib.as_posix()}"')
    script = script.replace("/sandbox/", f"{tmp_path.as_posix()}/")
    script = (
        f'options(repos = c(CRAN = "{(tmp_path / "repo").as_uri()}"), pkgType = "source")\n'
        + script
    )
    path = tmp_path / "install.R"
    path.write_text(script)
    subprocess.run([rscript, str(path)], capture_output=True, text=True, check=True)
    from metacheck.datacheck._files_rdata import r_frame_to_pandas, read_rds

    out = r_frame_to_pandas(read_rds(str(tmp_path / ".install_results.rds")), subset=False)
    assert [bool(v) for v in out["installed"]] == [False]
    msg = str(next(iter(out["message"])))
    assert "zzznotapackagezzz" in msg and "is not available" in msg


def test_deparse1_escapes(rscript: str, tmp_path: Path) -> None:
    values = ['q"uo\\te', "tab\there", "é", None, "nl\nx"]
    script = tmp_path / "d.R"
    script.write_text(
        f"x <- {docker._deparse1_chr(values)}\n"
        f'cat(identical(x, c("q\\"uo\\\\te", "tab\\there", "\\u00e9", NA, "nl\\nx")), "\\n")\n',
        encoding="utf-8",
    )
    out = subprocess.run(
        [rscript, str(script)],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "LANG": "C.UTF-8"},
    )
    assert out.stdout.strip() == "TRUE"
    assert docker._deparse1_chr([None, None]) == "c(NA_character_, NA_character_)"
    assert docker._deparse1_chr([]) == "character(0)"
    assert docker._deparse1_chr(None) == "NULL"
    assert docker._deparse1_chr(["a"]) == '"a"'


# repro_install_deps_docker() with a fake docker ----------------------------------------------


DEPS = pd.DataFrame(
    {"package": ["a", "b", "c"], "source": ["cran", "bioc", "github"], "ref": [None, None, "u/c"]}
)


def test_install_deps_docker_empty(tmp_path: Path) -> None:
    out = repro_install_deps_docker(DEPS.iloc[0:0], tmp_path / "lib")
    assert len(out) == 0
    assert "category" in out.columns


def test_install_deps_docker_partial_results(
    rscript: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The container finished two packages, then timed out: the third is padded."""
    seen: dict[str, Any] = {}

    def fake(args: list[str], **kw: Any) -> dict[str, Any]:
        if args[0] == "stop":
            seen["stopped"] = args[-1]
            return {"status": 0, "timeout": False}
        seen["args"] = args
        sandbox = _mount(args, "/sandbox")
        seen["script"] = Path(sandbox, "install.R").read_text(encoding="utf-8")
        rds = Path(sandbox, ".install_results.rds")
        subprocess.run(
            [
                rscript,
                "-e",
                "saveRDS(data.frame(package = c('a', 'b'), source = c('cran', 'bioc'),"
                " installed = c(TRUE, FALSE), message = c('', 'there is no package called \\'zz\\'')),"
                f" '{rds.as_posix()}')",
            ],
            check=True,
        )
        return {"status": None, "timeout": True}

    monkeypatch.setattr(docker, "_docker", fake)
    out = repro_install_deps_docker(DEPS, tmp_path / "lib", timeout=5)
    assert out["package"].tolist() == ["a", "b", "c"]
    assert out["installed"].tolist() == [True, False, False]
    assert out["message"].tolist()[2] == "docker install timed out after 5s"
    assert out["via_archive"].tolist() == [False, False, False]
    # our own time limit says nothing about the network (R: "other")
    assert _na(out["category"]) == [None, "transitive_dependency_missing", "other"]
    assert seen["stopped"].startswith("repro_repro_")
    assert seen["script"].startswith('.repro_docker_pkgs <- c("a", "b", "c")\n')
    args = seen["args"]
    assert args[:2] == ["run", "--rm"]
    assert "--network" not in args
    assert _mount(args, "/rlib") == str(tmp_path / "lib")
    assert args[-3:] == ["rocker/r-ver:latest", "Rscript", "/sandbox/install.R"]


def test_install_deps_docker_failed_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake(args: list[str], stdout: str | None = None, **kw: Any) -> dict[str, Any]:
        if args[0] == "stop":
            return {"status": 0, "timeout": False}
        Path(stdout or "").write_text("Unable to find image 'x'\n")
        return {"status": 125, "timeout": False}

    monkeypatch.setattr(docker, "_docker", fake)
    out = repro_install_deps_docker(DEPS.iloc[:1], tmp_path / "lib")
    assert out["message"].tolist() == [
        "docker install failed (status 125): Unable to find image 'x'"
    ]
    assert out["installed"].tolist() == [False]


def test_install_deps_docker_not_started(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stops: list[str] = []

    def fake(args: list[str], **kw: Any) -> Any:
        if args[0] == "stop":
            stops.append(args[-1])
            return {"status": 1, "timeout": False}
        return FileNotFoundError("docker")

    monkeypatch.setattr(docker, "_docker", fake)
    out = repro_install_deps_docker(DEPS.iloc[:2], tmp_path / "lib")
    assert out["message"].tolist() == ["docker run could not be started"] * 2
    assert out["category"].tolist() == ["other", "other"]
    assert len(stops) == 1


# the install's progress (.repro_install_what(), .repro_docker_run_install()) -------------------


def test_install_what_counts_the_time_so_far_and_left() -> None:
    from metacheck.repro.core import _repro_install_what

    started = time.monotonic() - 125
    assert _repro_install_what(1, 10, "dplyr", None, started) == (
        "Installing dplyr (1 of 10, 2 min so far)"
    )
    # 125 s for two packages: about 500 s for the eight left
    assert _repro_install_what(3, 10, "lme4", "1.1-35", started) == (
        "Installing lme4 1.1-35 (3 of 10, 2 min so far, about 8 min left)"
    )


def test_read_install_status_never_follows_a_link(tmp_path: Path) -> None:
    status = tmp_path / ".install_status"
    status.write_text("2\n")
    assert docker._read_install_status(str(status)) == 2
    status.write_text("two\n")
    assert docker._read_install_status(str(status)) is None
    secret = tmp_path / "secret"
    secret.write_text("7\n")
    status.unlink()
    status.symlink_to(secret)
    assert docker._read_install_status(str(status)) is None
    assert docker._read_install_status(str(tmp_path / "absent")) is None


def test_install_shows_each_package_it_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """While the container runs, the package it has started is read every second."""
    status = tmp_path / ".install_status"
    said: list[str] = []

    def fake(args: list[str], **kw: Any) -> dict[str, Any]:
        for i in ("1", "2"):
            status.write_text(i + "\n")
            time.sleep(1.4)
        return {"status": 0, "timeout": False, "stdout": ""}

    monkeypatch.setattr(docker, "_docker", fake)
    monkeypatch.setattr(docker, "_message", lambda *p: said.append("".join(map(str, p))))
    res = docker._repro_docker_run_install(
        ["run"], 60, str(tmp_path / "out"), str(status), ["a", "b"], [None, "1.0"]
    )
    assert res == {"status": 0, "timeout": False, "stdout": ""}
    assert [re.sub(r"\(.*\)", "(...)", s) for s in said] == [
        "[repro/docker]   Installing a (...)",
        "[repro/docker]   Installing b 1.0 (...)",
    ]


# repro_run_scripts_docker() with a fake docker ------------------------------------------------


def _run_tbl(root: Path, names: list[str]) -> pd.DataFrame:
    for n in names:
        (root / n).write_text("x <- 1\n")
    return pd.DataFrame(
        {
            "file_name": names,
            "script_path": [str(root / n) for n in names],
            "run_dir": [str(root)] * len(names),
        }
    )


def test_run_scripts_docker_outcomes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "sb"
    root.mkdir()
    lib = tmp_path / "lib"
    lib.mkdir()
    tbl = _run_tbl(root, ["ok.R", "undef.R", "slow.R", "nodocker.R", "skip.R", "bad.R"])
    calls: list[list[str]] = []

    def fake(
        args: list[str], stdout: str | None = None, stderr: str | None = None, **kw: Any
    ) -> Any:
        calls.append(args)
        if args[0] == "stop":
            return {"status": 0, "timeout": False}
        wrapper = args[-1]
        host_wrapper = Path(_mount(args, "/sandbox"), wrapper.removeprefix("/sandbox/"))
        assert host_wrapper.exists()
        text = host_wrapper.read_text(encoding="utf-8")
        if "ok.R" in text:
            Path(stdout or "").write_text("> x <- 1\n")
            cap = [{"analysis": "t", "method": "t", "rows": [], "line": 1, "call_text": "t"}]
            Path(_mount(args, "/sandbox"), ".capture.json").write_text(json.dumps(cap))
            return {"status": 0, "timeout": False}
        if "undef.R" in text:
            Path(stderr or "").write_text("Error in eval(e, envir = env) : object 'zz' not found\n")
            return {"status": 1, "timeout": False}
        if "slow.R" in text:
            return {"status": None, "timeout": True}
        return OSError("docker vanished")

    monkeypatch.setattr(docker, "_docker", fake)
    out = repro_run_scripts_docker(
        tbl,
        order=["ok.R", "undef.R", "slow.R", "nodocker.R"],
        sandbox_root=root,
        lib_dir=lib,
        timeout=7,
        skip=["skip.R"],
        parses={"bad.R": False},
    )
    assert out["outcome"].tolist() == [
        "ran_ok",
        "errored",
        "timed_out",
        "errored",
        "skipped_missing_inputs",
        "not_parsed",
    ]
    assert _na(out["error_type"])[:4] == [None, "undefined_variable", "timeout", "runtime"]
    assert out["undefined_var"].tolist()[1] == "zz"
    assert out["error"].tolist()[1] == "Error in eval(e, envir = env) : object 'zz' not found"
    assert out["error"].tolist()[2] == "timed out after 7s"
    assert out["error"].tolist()[3] == "docker vanished"
    assert out["captures"].iloc[0][0]["analysis"] == "t"
    assert out["script_lines"].iloc[0] == ["x <- 1"]
    run_args = calls[0]
    assert run_args[run_args.index("--network") + 1] == "none"
    assert "--read-only" in run_args
    assert f"{os.path.realpath(lib)}:/rlib:ro" in run_args
    assert next(c for c in calls if c[0] == "stop")[:3] == ["stop", "--time", "5"]
    assert not list(root.glob(".runner_*"))
    assert not (root / ".capture.json").exists()


def test_run_scripts_docker_empty() -> None:
    out = repro_run_scripts_docker(None, order=[], sandbox_root="/nonexistent_mc")
    assert len(out) == 0
    assert "captures" in out.columns


def test_run_scripts_docker_missing_root(tmp_path: Path) -> None:
    tbl = pd.DataFrame({"file_name": ["a.R"], "script_path": ["x"], "run_dir": ["x"]})
    with pytest.raises(FileNotFoundError):
        repro_run_scripts_docker(tbl, order=["a.R"], sandbox_root=tmp_path / "nope")


def test_wrapper_runs_in_r(rscript: str, tmp_path: Path) -> None:
    """The container runner (preamble + wrapper) is valid R that echoes and captures."""
    script = tmp_path / "s.R"
    script.write_text("x <- c(1, 2, 3, 4, 5)\nt.test(x, mu = 1)\n")
    cap = tmp_path / "cap.json"
    lines = docker._wrapper_lines(
        docker._repro_docker_capture_preamble(), script.as_posix(), False, cap.as_posix()
    )  # the container's paths have "/"
    wrapper = tmp_path / "w.R"
    wrapper.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = subprocess.run(
        [rscript, str(wrapper)], capture_output=True, text=True, check=True, cwd=tmp_path
    )
    assert out.stdout.startswith("> x <- c(1, 2, 3, 4, 5)\n> t.test(x, mu = 1)\n")
    caps = json.loads(cap.read_text(encoding="utf-8"))
    assert caps[0]["analysis"] == "One Sample t-test"
    assert caps[0]["line"] == 2


def test_run_scripts_docker_real(tmp_path: Path) -> None:
    """With a running Docker daemon and the rocker image, a script really runs."""
    if not repro_docker_available()["ok"]:
        pytest.skip("Docker not available")
    info = subprocess.run(
        ["docker", "info", "--format", "{{.OSType}}"], capture_output=True, text=True
    )
    if info.stdout.strip() != "linux":  # a Windows-containers daemon cannot run rocker
        pytest.skip("Docker does not run Linux containers")
    root = tmp_path / "sb"
    root.mkdir()
    (root / "a.R").write_text('cat("hello\\n")\n')
    tbl = pd.DataFrame(
        {"file_name": ["a.R"], "script_path": [str(root / "a.R")], "run_dir": [str(root)]}
    )
    out = repro_run_scripts_docker(tbl, ["a.R"], root, timeout=300)
    assert out["outcome"].tolist() == ["ran_ok"]


# metacheck 0.4.3.7: the container, the network, memory and time ------------------------------


def _env(args: list[str]) -> list[str]:
    return [args[k + 1] for k, a in enumerate(args) if a == "-e"]


def _locked_down(args: list[str]) -> None:
    """The run-phase rules pytacheck keeps (D62): none of them is relaxed."""
    assert "--read-only" in args
    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert args[args.index("--security-opt") + 1] == "no-new-privileges"
    assert args[args.index("--pids-limit") + 1] == "512"
    assert args[args.index("--user") + 1].split(":")[0] != "0"
    assert args[args.index("--ulimit") + 1] == "core=1"
    # compiled code in /tmp may run (rstan); nosuid and nodev stay
    assert args[args.index("--tmpfs") + 1] == "/tmp:exec,nosuid,nodev"


def test_run_scripts_docker_container_of_0437(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "sb"
    (root / "code").mkdir(parents=True)
    lib = tmp_path / "lib"
    lib.mkdir()
    (root / "code" / "a.R").write_text("x <- 1\n")
    tbl = pd.DataFrame(
        {
            "file_name": ["a.R"],
            "script_path": [str(root / "code" / "a.R")],
            "run_dir": [str(root / "code")],
        }
    )
    seen: dict[str, Any] = {}

    def fake(args: list[str], **kw: Any) -> Any:
        if args[0] == "run":
            seen["args"] = args
            seen["timeout"] = kw["timeout"]
            host = Path(_mount(args, "/sandbox"), args[-1].removeprefix("/sandbox/"))
            seen["wrapper"] = host.read_text(encoding="utf-8")
        return {"status": 0, "timeout": False}

    monkeypatch.setattr(docker, "_docker", fake)
    out = repro_run_scripts_docker(tbl, ["a.R"], root, lib_dir=lib, image="img", timeout=9)
    assert out["outcome"].tolist() == ["ran_ok"]
    args = seen["args"]
    _locked_down(args)
    assert args[args.index("--network") + 1] == "none"  # no internet asked for
    # the script's own folder, and PWD as a shell would set it (#568)
    assert args[args.index("-w") + 1] == "/sandbox/code"
    assert _env(args) == [
        "PWD=/sandbox/code",
        "JAVA_TOOL_OPTIONS=--add-opens=java.base/java.util=ALL-UNNAMED",
    ]
    # metacheck mounts the library writable (#575); here it stays read-only
    assert f"{os.path.realpath(lib)}:/rlib:ro" in args
    assert args[-3:] == ["img", "Rscript", "/sandbox/.runner_a.R.R"]  # no counting command
    assert seen["timeout"] == 9
    wrapper = seen["wrapper"]
    for line in [
        '  .libPaths(c("/rlib", .libPaths()))',
        '  Sys.setenv(R_LIBS = paste(.libPaths(), collapse = ":"))',
        '  Sys.setenv(XDG_CACHE_HOME = "/tmp/.cache", XDG_CONFIG_HOME = "/tmp/.config",',
        "  options(knitr.graphics.error = FALSE)",
        '  if (isTRUE(capabilities("cairo"))) options(device = function(...) '
        'grDevices::cairo_pdf("Rplots.pdf", onefile = TRUE))',
        '  attach(stand_ins, name = "metacheck:stand_ins", warn.conflicts = FALSE)',
        "    if (sink.number() > 0) {",
    ]:
        assert line + "\n" in wrapper
    # the set-up comes first, then the library, then the run
    assert (
        wrapper.index("stand_ins <- new.env()")
        < wrapper.index("R_LIBS")
        < wrapper.index("captures <- list()")
    )


def test_wrapper_without_a_library_sets_no_library_path() -> None:
    lines = docker._wrapper_lines([], "/sandbox/a.R", False, "/sandbox/.capture.json")
    assert not [x for x in lines if "/rlib" in x or "R_LIBS" in x]
    assert '    echo <- paste0(paste0("> ", txt, collapse = "\\n"), "\\n")' in lines
    # reticulate fallback to image's python3 without overriding user setting (#589)
    assert '  python <- Sys.which("python3")' in lines
    assert '  if (nzchar(python) && !nzchar(Sys.getenv("RETICULATE_PYTHON_FALLBACK")))' in lines
    assert "    Sys.setenv(RETICULATE_PYTHON_FALLBACK = unname(python))" in lines
    # capture helpers isolated inside .mc_cap_env (#814)
    assert "  .mc_cap_env <- local({" in lines
    assert any(".mc_cap_env$.r_capture_value" in ln for ln in lines)
    assert any(".mc_cap_env$.mc_write_json" in ln for ln in lines)
    # Full wrapper with real preamble parses cleanly as valid R
    from metacheck.codecheck._rparse import parse_exprs

    full_lines = docker._wrapper_lines(
        docker._repro_docker_capture_preamble(), "/sandbox/a.R", True, "/sandbox/.capture.json"
    )
    assert len(parse_exprs(full_lines)) == 2


def test_workdir(tmp_path: Path) -> None:
    root = tmp_path / "sb"
    (root / "a" / "b").mkdir(parents=True)
    assert docker._repro_docker_workdir(None, str(root)) == "/sandbox"
    assert docker._repro_docker_workdir("", str(root)) == "/sandbox"
    assert docker._repro_docker_workdir(str(root), str(root)) == "/sandbox"
    assert docker._repro_docker_workdir(str(root / "a" / "b"), str(root)) == "/sandbox/a/b"


def test_network_args_and_counted_command() -> None:
    net = {"max_file": 1.0, "max_total": 2.0, "used": {"bytes": 0}}
    assert docker._repro_docker_network_args(None) == ["--network", "none"]
    assert docker._repro_docker_network_args(net) == []
    assert docker._repro_docker_counted_cmd(["python", "/sandbox/a.py"], None) == [
        "python",
        "/sandbox/a.py",
    ]
    cmd = docker._repro_docker_counted_cmd(["python", "/sandbox/a.py"], net)
    assert cmd[:2] == ["sh", "-c"]
    assert cmd[2] == (
        'touch /tmp/.repro_t0; "$@"; s=$?; cat /sys/class/net/eth0/statistics/rx_bytes '
        "> /sandbox/.repro_received 2>/dev/null; exit $s"
    )
    assert cmd[3:] == ["sh", "python", "/sandbox/a.py"]


def test_received(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []
    answer = {"stdout": "2000000\n104857700 /sandbox/data/big.zip\n"}

    def fake(args: list[str], **kw: Any) -> Any:
        asked.append(args)
        assert kw["timeout"] == 20
        return {"status": 0, "timeout": False, **answer}

    monkeypatch.setattr(docker, "_docker", fake)
    got = docker._repro_docker_received("repro_x", 100 * 1024**2)
    assert got == {"bytes": 2e6, "file": "/sandbox/data/big.zip", "file_bytes": 104857700.0}
    assert asked[0][:5] == ["exec", "repro_x", "sh", "-c", asked[0][4]]
    assert '[ "$r" -ge 104857600 ]' in asked[0][4]
    assert "-size +102400k" in asked[0][4]
    answer["stdout"] = "512\n"
    assert docker._repro_docker_received("repro_x") == {
        "bytes": 512.0,
        "file": None,
        "file_bytes": None,
    }
    assert "find" not in asked[-1][4]  # no limit per file: no search
    answer["stdout"] = "cat: no such file\n"
    assert docker._repro_docker_received("repro_x")["bytes"] is None


def test_read_received_never_follows_a_link(tmp_path: Path) -> None:
    (tmp_path / "real").write_text("999\n")
    os.symlink(tmp_path / "real", tmp_path / "link")
    assert docker._read_received(str(tmp_path / "real")) == 999.0
    assert docker._read_received(str(tmp_path / "link")) is None
    assert docker._read_received(str(tmp_path / "absent")) is None
    if hasattr(os, "mkfifo"):  # (not on Windows)
        os.mkfifo(tmp_path / "pipe")
        assert docker._read_received(str(tmp_path / "pipe")) is None  # not waited on


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class _Proc:
    """A started ``docker run`` (the ``_docker_start`` seam) on a fake clock."""

    def __init__(self, clock: _Clock, ends_after: float = math.inf, status: int = 0) -> None:
        self.clock, self.ends_at, self.status = clock, clock.t + ends_after, status
        self.ended = False

    def end(self, status: int) -> None:
        self.ended, self.status = True, status

    def wait(self, timeout: float | None = None) -> int:
        if not self.ended:
            step = timeout or 0.0
            if self.clock.t + step >= self.ends_at:
                self.clock.t = self.ends_at
                self.ended = True
            else:
                self.clock.t += step
                raise subprocess.TimeoutExpired("docker", step)
        return self.status

    def poll(self) -> int | None:
        return self.status if self.ended else None

    def kill(self) -> None:
        self.end(-9)


def _watched_docker(
    monkeypatch: pytest.MonkeyPatch, received: list[float], **proc: Any
) -> dict[str, Any]:
    """Fake docker for a run with the internet on: what each check sees, in order."""
    clock = _Clock()
    monkeypatch.setattr(docker, "time", types.SimpleNamespace(monotonic=clock, time=time.time))
    seen: dict[str, Any] = {"runs": [], "checks": 0, "stops": 0, "procs": []}
    counts = iter(received)

    def start(args: list[str], *, stdout: str, stderr: str) -> Any:
        seen["runs"].append(args)
        Path(stdout).write_text("> download.file(u, 'big.zip')\n")
        p = _Proc(clock, **proc)
        seen["procs"].append(p)
        return p

    def fake(args: list[str], **kw: Any) -> Any:
        if args[0] == "exec":
            seen["checks"] += 1
            return {"status": 0, "timeout": False, "stdout": f"{next(counts):.0f}\n"}
        if args[0] == "stop":
            seen["stops"] += 1
            seen["procs"][-1].end(137)
            return {"status": 0, "timeout": False, "stdout": ""}
        raise AssertionError(f"with the internet on, a run is watched: {args}")

    monkeypatch.setattr(docker, "_docker_start", start)
    monkeypatch.setattr(docker, "_docker", fake)
    return seen


MB = 1024**2


def test_run_scripts_docker_net_stops_what_downloads_too_much(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "sb"
    root.mkdir()
    tbl = _run_tbl(root, ["dl.R", "next.R"])
    # the second script downloads next to nothing: it keeps its own outcome (#593)
    seen = _watched_docker(monkeypatch, [300 * MB, 600 * MB, 1, 1, 1, 1], ends_after=5)
    net = {"max_file": math.inf, "max_total": 500 * MB, "used": {"bytes": 0}}
    out = repro_run_scripts_docker(tbl, ["dl.R", "next.R"], root, image="img", net=net)
    assert out["outcome"].tolist()[0] == "download_too_large"
    assert out["outcome"].tolist()[1] != "download_too_large"
    assert out["error"].tolist()[0] == (
        "stopped: the paper's scripts downloaded 600 MB, more than the limit of 500 MB "
        "(max_download_size)"
    )
    assert out["stdout"].tolist()[0] == "> download.file(u, 'big.zip')"  # the output is kept
    assert _na(out["error_type"])[0] is None
    # the scripts share the limit: what the next one downloads is counted on top
    assert net["used"]["bytes"] == 600 * MB + 1
    assert seen["stops"] == 1
    run = seen["runs"][0]
    _locked_down(run)
    assert "--network" not in run  # the internet is on
    assert run[run.index("img") + 1 :] == [
        "sh",
        "-c",
        run[run.index("img") + 3],
        "sh",
        "Rscript",
        "/sandbox/.runner_dl.R.R",
    ]


def test_run_scripts_docker_net_stops_a_later_script_that_downloads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "sb"
    root.mkdir()
    tbl = _run_tbl(root, ["dl.R", "next.R"])
    # more than the 64 KB between two checks that counts as downloading, after the limit
    seen = _watched_docker(monkeypatch, [300 * MB, 600 * MB, 200_000])
    net = {"max_file": math.inf, "max_total": 500 * MB, "used": {"bytes": 0}}
    out = repro_run_scripts_docker(tbl, ["dl.R", "next.R"], root, image="img", net=net)
    assert out["outcome"].tolist() == ["download_too_large", "download_too_large"]
    assert all("max_download_size" in e for e in out["error"].tolist())
    assert seen["stops"] == 2


def test_run_scripts_docker_net_stops_a_file_too_large(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "sb"
    root.mkdir()
    tbl = _run_tbl(root, ["dl.R"])
    _watched_docker(monkeypatch, [])

    def fake(args: list[str], **kw: Any) -> Any:
        if args[0] == "exec":
            return {"status": 0, "timeout": False, "stdout": "2000000\n104857700 /sandbox/big.zip"}
        return {"status": 0, "timeout": False, "stdout": ""}

    monkeypatch.setattr(docker, "_docker", fake)
    net = {"max_file": 100 * MB, "max_total": 500 * MB, "used": {"bytes": 0}}
    out = repro_run_scripts_docker(tbl, ["dl.R"], root, net=net)
    assert out["error"].tolist() == [
        "stopped: it downloaded big.zip, a file of 100 MB, more than the limit of 100 MB per "
        "file (max_file_size)"
    ]


def test_run_scripts_docker_net_names_a_download_still_arriving(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "sb"
    root.mkdir()
    tbl = _run_tbl(root, ["slow.R"])
    seen = _watched_docker(monkeypatch, [1 * MB, 2 * MB, 3 * MB])
    net = {"max_file": math.inf, "max_total": math.inf, "used": {"bytes": 0}}
    out = repro_run_scripts_docker(tbl, ["slow.R"], root, timeout=5, net=net)
    assert out["outcome"].tolist() == ["timed_out"]
    assert out["error"].tolist() == [
        "timed out after 5s while a download was still arriving (3 MB received)"
    ]
    assert _na(out["error_type"]) == ["timeout"]
    assert seen["checks"] == 3  # at 2 s, 4 s and 5 s
    assert net["used"]["bytes"] == 3 * MB


def test_run_scripts_docker_net_counts_what_came_in_after_the_last_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "sb"
    root.mkdir()
    tbl = _run_tbl(root, ["a.R"])
    seen = _watched_docker(monkeypatch, [1000], ends_after=3)
    # what the container wrote when it ended
    real_start = docker._docker_start

    def start(args: list[str], *, stdout: str, stderr: str) -> Any:
        (root / ".repro_received").write_text("5000\n")
        return real_start(args, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(docker, "_docker_start", start)
    net = {"max_file": math.inf, "max_total": math.inf, "used": {"bytes": 10}}
    out = repro_run_scripts_docker(tbl, ["a.R"], root, net=net)
    assert out["outcome"].tolist() == ["ran_ok"]
    assert net["used"]["bytes"] == 10 + 5000
    assert seen["checks"] == 1
    assert not (root / ".repro_received").exists()


def test_run_scripts_docker_out_of_memory_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from metacheck.utils import local_options

    root = tmp_path / "sb"
    root.mkdir()
    tbl = _run_tbl(root, ["big.R"])
    monkeypatch.setattr(docker, "_docker", lambda args, **kw: {"status": 137, "timeout": False})
    note = (
        "\n[reproducibility_check] The script was stopped for using more than the memory "
        "limit of 4 GB that each script has here; this says nothing about the code."
    )
    with local_options({"metacheck.docker_resource_limits": {"cpus": 2, "memory_gb": 4}}):
        out = repro_run_scripts_docker(tbl, ["big.R"], root)
    assert out["stderr"].tolist() == [note]
    assert out["error"].tolist() == [note]
    assert _na(out["error_type"]) == ["runtime"]
    # without a memory limit, exit status 137 says nothing more
    assert repro_run_scripts_docker(tbl, ["big.R"], root)["stderr"].tolist() == [""]


def test_run_scripts_docker_deadline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "sb"
    root.mkdir()
    tbl = _run_tbl(root, ["a.R", "b.R"])
    limits: list[float] = []

    def fake(args: list[str], **kw: Any) -> Any:
        if args[0] == "run":
            limits.append(kw["timeout"])
            return {"status": None, "timeout": True}
        return {"status": 0, "timeout": False}

    monkeypatch.setattr(docker, "_docker", fake)
    out = repro_run_scripts_docker(tbl, ["a.R", "b.R"], root, timeout=60, deadline=time.time() + 3)
    # stopped by the time for all scripts together, not its own limit (#581)
    assert limits == [3, 3]
    assert _na(out["error_type"]) == ["deadline", "deadline"]
    assert out["error"].tolist() == ["timed out after 3s"] * 2
    out = repro_run_scripts_docker(tbl, ["a.R"], root, deadline=time.time() - 1)
    assert out["outcome"].tolist() == ["skipped_time_limit", "skipped_time_limit"]
    assert (
        out["error"].tolist() == ["not started: the time for all scripts together had run out"] * 2
    )
    assert len(limits) == 2  # no container was started


# repro_run_scripts_py_docker() and repro_install_deps_py_docker() of 0.4.3.7 ---------------------


def _py_tbl(root: Path, names: list[str], **cols: list[Any]) -> pd.DataFrame:
    for n in names:
        (root / n).parent.mkdir(parents=True, exist_ok=True)
        (root / n).write_text("x = 1\n")
    return pd.DataFrame(
        {
            "file_name": [Path(n).name for n in names],
            "script_path": [str(root / n) for n in names],
            "run_dir": [str((root / n).parent) for n in names],
            **cols,
        }
    )


def test_run_scripts_py_docker_container_of_0437(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from metacheck.repro.docker import repro_run_scripts_py_docker

    root = tmp_path / "sb"
    root.mkdir()
    lib = tmp_path / "pylib"
    lib.mkdir()
    tbl = _py_tbl(
        root,
        ["src/run.py"],
        module_folders=[".\nsrc"],
        module_root=[str(root)],
    )
    runs: list[list[str]] = []

    def fake(args: list[str], **kw: Any) -> Any:
        runs.append(args)
        return {"status": 0, "timeout": False}

    monkeypatch.setattr(docker, "_docker", fake)
    out = repro_run_scripts_py_docker(tbl, ["run.py"], root, lib_dir=lib, image="img")
    assert out["outcome"].tolist() == ["ran_ok"]
    (run,) = runs
    _locked_down(run)
    assert run[run.index("--network") + 1] == "none"
    assert run[run.index("-w") + 1] == "/sandbox/src"
    assert _env(run) == [
        "PWD=/sandbox/src",
        "HOME=/tmp",
        "NUMBA_CACHE_DIR=/tmp/numba",
        "MPLCONFIGDIR=/tmp/matplotlib",
        "XDG_CACHE_HOME=/tmp/.cache",
        "MPLBACKEND=Agg",
        "QT_QPA_PLATFORM=offscreen",
        # the repository's own modules first, then what was installed
        "PYTHONPATH=/sandbox:/sandbox/src:/pylib",
    ]
    assert f"{os.path.realpath(lib)}:/pylib:ro" in run  # read-only, unlike metacheck's (#575)
    assert run[-3:] == ["img", "python", "/sandbox/src/run.py"]
    # no library and no own modules: no PYTHONPATH
    runs.clear()
    repro_run_scripts_py_docker(_py_tbl(root, ["a.py"]), ["a.py"], root)
    assert not [e for e in _env(runs[0]) if e.startswith("PYTHONPATH")]
    assert runs[0][-3] == docker._REPRO_DOCKER_DEFAULT_IMAGE_PY
    # without an image, the option metacheck.docker_image_py names it
    from metacheck.utils import local_options

    runs.clear()
    with local_options({"metacheck.docker_image_py": "example/py:test"}):
        repro_run_scripts_py_docker(_py_tbl(root, ["a.py"]), ["a.py"], root)
    assert runs[0][-3] == "example/py:test"


def test_run_scripts_py_docker_net_deadline_and_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from metacheck.repro.docker import repro_run_scripts_py_docker
    from metacheck.utils import local_options

    root = tmp_path / "sb"
    root.mkdir()
    tbl = _py_tbl(root, ["dl.py"])
    seen = _watched_docker(monkeypatch, [2 * MB])
    net = {"max_file": math.inf, "max_total": 1 * MB, "used": {"bytes": 0}}
    out = repro_run_scripts_py_docker(tbl, ["dl.py"], root, net=net)
    assert out["outcome"].tolist() == ["download_too_large"]
    assert out["stdout"].tolist() == ["> download.file(u, 'big.zip')"]
    run = seen["runs"][0]
    assert "--network" not in run  # the internet is on
    # the counting command
    assert run[-7:-4] == [docker._REPRO_DOCKER_DEFAULT_IMAGE_PY, "sh", "-c"]
    assert run[-3:] == ["sh", "python", "/sandbox/dl.py"]

    limits: list[float] = []

    def fake(args: list[str], stderr: str | None = None, **kw: Any) -> Any:
        if args[0] != "run":
            return {"status": 0, "timeout": False}
        limits.append(kw["timeout"])
        if args[-1].endswith("m.py"):
            Path(stderr or "").write_text("Traceback\nMemoryError\n")
            return {"status": 137, "timeout": False}
        return {"status": None, "timeout": True}

    monkeypatch.setattr(docker, "_docker", fake)
    two = _py_tbl(root, ["a.py", "b.py"])
    out = repro_run_scripts_py_docker(two, ["a.py", "b.py"], root, deadline=time.time() + 3)
    # stopped by the time for all scripts together, not its own limit (#581)
    assert limits == [3, 3]
    assert _na(out["error_type"]) == ["deadline", "deadline"]
    assert out["error"].tolist() == ["timed out after 3s"] * 2
    out = repro_run_scripts_py_docker(two, ["a.py"], root, deadline=time.time() - 1)
    assert out["outcome"].tolist() == ["skipped_time_limit"] * 2
    assert len(limits) == 2  # no container was started
    with local_options({"metacheck.docker_resource_limits": {"cpus": 1, "memory_gb": 2}}):
        out = repro_run_scripts_py_docker(_py_tbl(root, ["m.py"]), ["m.py"], root)
    se = out["stderr"].tolist()[0]
    assert se.startswith("Traceback\nMemoryError\n[reproducibility_check] The script was stopped")
    assert "memory limit of 2 GB" in se
    assert out["outcome"].tolist() == ["errored"]


def _py_install_fake(
    monkeypatch: pytest.MonkeyPatch, results: str, errors: dict[int, str], ret: Any
) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def fake(args: list[str], stdout: str | None = None, **kw: Any) -> Any:
        if args[0] == "stop":
            seen["stopped"] = True
            return {"status": 0, "timeout": False}
        seen["args"] = args
        seen["timeout"] = kw["timeout"]
        sandbox = _mount(args, "/sandbox")
        seen["driver"] = Path(sandbox, "install.sh").read_text()
        seen["mode"] = os.stat(Path(sandbox, "install.sh")).st_mode & 0o777
        # the container is Linux: its files end their lines with "\n", also on Windows
        Path(sandbox, ".install_results").write_text(results, newline="\n")
        for i, text in errors.items():
            Path(sandbox, f".err_{i}.txt").write_text(text, newline="\n")
        Path(stdout or "").write_text("pip says\nno\n", newline="\n")
        return ret

    monkeypatch.setattr(docker, "_docker", fake)
    return seen


def test_install_deps_py_docker_driver_pins_failures_and_messages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from metacheck.repro.docker import repro_install_deps_py_docker

    deps = pd.DataFrame(
        {
            "package": ["numpy", "tqdm", "torch", "gone"],
            "source": ["pypi"] * 4,
            "ref": ["numpy==1.16.0", None, None, None],
        }
    )
    seen = _py_install_fake(
        monkeypatch,
        # a line the container made up, or a second one, does not count
        "1 pinned\n2 failed\n9 ok\n2 ok\n3 ok\n",
        {2: 'ERROR: No matching distribution for "tqdm"\nother\n'},
        {"status": 1, "timeout": False},
    )
    out = repro_install_deps_py_docker(deps, tmp_path / "lib", timeout=3000)
    assert out["package"].tolist() == ["numpy", "tqdm", "torch", "gone"]
    assert out["installed"].tolist() == [True, False, True, False]
    assert out["message"].tolist() == [
        "",
        # line ends become spaces (metacheck 0.5, P2-6)
        'ERROR: No matching distribution for "tqdm" other ',
        "",
        "docker install failed (status 1): pip says\nno",
    ]
    assert _na(out["version_note"]) == [
        "the pinned version numpy==1.16.0 could not be installed, so the current one was",
        None,
        None,
        None,
    ]
    assert out["via_archive"].tolist() == [False] * 4
    assert _na(out["category"]) == [None] * 4
    if os.name != "nt":  # Windows keeps only a read-only flag
        assert seen["mode"] == 0o755
    assert seen["timeout"] == 3000
    driver = seen["driver"].split("\n")
    # 900 s per requirement at most; the pinned one is tried again by its bare name, and
    # then each apart with --target
    pip = "timeout 900 pip install --quiet --prefer-binary --no-input"
    index = "--extra-index-url https://download.pytorch.org/whl/cpu"
    assert f"if {pip} --prefix /tmp/pyt_1 {index} 'numpy==1.16.0' 2> /sandbox/.err_1.txt; then" in (
        driver
    )
    assert f"elif {pip} --prefix /tmp/pyt_1 {index} 'numpy' 2>> /sandbox/.err_1.txt; then" in (
        driver
    )
    assert (
        f"elif rm -rf /tmp/pyt_t2; {pip} --target /tmp/pyt_t2 {index} 'tqdm' "
        "2>> /sandbox/.err_2.txt; then"
    ) in driver
    # tqdm has no pinned version, so no second try by its bare name
    assert not [x for x in driver if x.startswith(f"elif {pip} --prefix /tmp/pyt_2 ")]
    assert (
        "  for f in /tmp/pyt_3/lib*/python*/site-packages/* /tmp/pyt_3/lib*/python*/"
        'site-packages/.[!.]*; do [ -e "$f" ] && [ ! -e "/pylib/${f##*/}" ] && '
        'cp -r "$f" /pylib/; done; rm -rf /tmp/pyt_3'
    ) in driver
    assert driver.count("fi") == 4
    args = seen["args"]
    assert "--network" not in args  # PyPI must be reachable
    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert "HOME=/tmp" in _env(args)
    assert args[-2:] == ["sh", "/sandbox/install.sh"]


def test_install_deps_py_docker_per_package_limit() -> None:
    assert docker._py_install_per_package(9) == 120
    assert docker._py_install_per_package(601) == 301
    assert docker._py_install_per_package(10_000) == 900


def test_install_deps_py_docker_no_result_messages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from metacheck.repro.docker import repro_install_deps_py_docker

    deps = pd.DataFrame({"package": ["a", "b"], "source": ["pypi", "pypi"]})
    seen = _py_install_fake(monkeypatch, "1 ok\n", {}, {"status": None, "timeout": True})
    out = repro_install_deps_py_docker(deps, tmp_path / "lib", timeout=59.6)
    assert out["message"].tolist() == ["", "docker install timed out after 60s"]
    assert seen["stopped"]
    # a run that ended without a result for a requirement; a quote in it is quoted for sh
    a_quote = pd.DataFrame({"package": ["it"], "source": ["pypi"], "ref": ["it'x"]})
    seen = _py_install_fake(monkeypatch, "", {}, {"status": 0, "timeout": False})
    out = repro_install_deps_py_docker(a_quote, tmp_path / "lib")
    assert out["installed"].tolist() == [False]
    assert out["message"].tolist() == ["docker install failed (status 0): pip says\nno"]
    assert " 'it'\\''x' 2> /sandbox/.err_1.txt; then" in seen["driver"]
    # not started
    monkeypatch.setattr(docker, "_docker", lambda args, **kw: OSError("docker"))
    out = repro_install_deps_py_docker(deps, tmp_path / "lib")
    assert out["message"].tolist() == ["docker run could not be started"] * 2
