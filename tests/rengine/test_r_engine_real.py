"""The R engine with R metacheck itself (marked ``r``), and its isolation (marked ``r_root``).

``r``: R with the metacheck R package (``pytacheck r-engine`` says whether they run). They run
unisolated as any user, or as root with a run user. ``r_root``: as root, with a run user
(``METACHECK_R_RUN_USER``, ``METACHECK_R_RUN_DIR``) and an ``Rscript`` that drops to it
(``ci/r-engine/Rscript-isolated``, or a server's own wrapper). The r-engine CI job runs both in
``ci/r-engine``'s image with METACHECK_REQUIRE_R=1, where a skip fails (docs/R_ENGINE.md).

Test modules are R files in a folder every user may read, given to R by path; the API's check of
module names is replaced for them, so that the request goes through every other step.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

import metacheck as pc
from metacheck import rengine
from metacheck._version import __version__
from metacheck.api import app as api_app
from metacheck.api.app import create_app

#: the six modules the Platform runs
SIX = ["power", "marginal", "stat_check", "stat_effect_size", "stat_p_exact", "stat_p_nonsig"]
#: R's answer for the six on the demo paper, recorded with the R metacheck it names
#: (ci/r-engine/record-answer.sh)
ANSWER = Path(__file__).resolve().parent / "data" / "r_six_modules.json"
SECRET = "TOP-SECRET-r-root"


def upload() -> dict:
    return {"file": ("paper.json", pc.demofile("json").read_bytes(), "application/json")}


@pytest.fixture
def real_r(monkeypatch: pytest.MonkeyPatch) -> rengine.REngineInfo:
    monkeypatch.delenv("METACHECK_API_ENGINE", raising=False)
    monkeypatch.setattr(rengine, "_INFO", {})
    try:
        return rengine.info()
    except rengine.REngineError as exc:
        pytest.skip(f"R metacheck cannot run here: {exc}")


@pytest.fixture
def shared() -> Iterator[Path]:
    """A folder every user may read and write: R, as the run user, writes what it saw there."""
    folder = Path(tempfile.mkdtemp(prefix="pytacheck-r-test-"))
    folder.chmod(0o777)
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


def module(folder: Path, name: str, body: str) -> Path:
    """An R metacheck module file *name* whose function runs *body*."""
    path = folder / f"{name}.R"
    path.write_text(
        f"#' {name}\n#'\n#' @description\n#' A module of the R engine's tests.\n#'\n"
        f"#' @keywords general\n#'\n#' @param paper a paper object\n#'\n#' @returns a list\n"
        f"{name} <- function(paper) {{\n{body}\n}}\n",
        encoding="utf-8",
    )
    path.chmod(0o644)
    return path


def child_module(folder: Path, name: str, then: str) -> Path:
    """A module that notes R's pid, starts ``sleep`` with processx (which calls setsid()),
    notes its pid, then runs *then*."""
    return module(
        folder,
        name,
        f'  writeLines(as.character(Sys.getpid()), "{folder}/r.pid")\n'
        '  kid <- processx::process$new("sleep", "120", cleanup = FALSE)\n'
        f'  writeLines(as.character(kid$get_pid()), "{folder}/child.pid")\n'
        f"{then}",
    )


def _pid(path: Path) -> int | None:
    text = path.read_text().strip() if path.exists() else ""
    return int(text) if text.isdigit() else None


def _gone(pid: int) -> bool:
    return rengine._gone(rengine._stat_fields(pid))


def _survivors() -> list[int]:
    """Live processes of R runs: those with a run's mark, and those of the run users."""
    found = []
    for pid in rengine._pids():
        try:
            environ = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            continue
        marked = any(v.startswith(b"METACHECK_R_RUN_ID=") for v in environ.split(b"\0"))
        if marked and pid != os.getpid() and not _gone(pid):
            found.append(pid)
    for name in rengine.isolation().users:
        found += rengine._of_user(rengine._run_user(name).uid)
    return found


def _wait_for(path: Path, seconds: float = 90) -> int:
    deadline = time.monotonic() + seconds
    while (pid := _pid(path)) is None:
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.05)
    return pid


# -- the API with R metacheck ---------------------------------------------------------


@pytest.mark.r
def test_paper_check_runs_the_six_modules_in_r(real_r: rengine.REngineInfo) -> None:
    client = TestClient(create_app())
    r = client.post("/paper/check", files=upload(), data={"engine": "r", "modules": ",".join(SIX)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "r" and body["modules_run"] == SIX and body["chain"] is False
    build = body["engine_build"]
    assert build["bridge_version"] == __version__
    assert re.fullmatch(r"4\.\d+\.\d+", build["r_version"])
    assert build["metacheck_version"] == body["metacheck_version"] == real_r.metacheck_version
    assert re.fullmatch(r"[0-9a-f]{40}", build["metacheck_commit"] or ""), (
        "R metacheck does not name its commit (RemoteSha in its DESCRIPTION)"
    )
    assert build["isolated"] is rengine.isolation().on
    page = body["report_html"]
    assert "```{r" not in page and "pytacheck-r-table" not in page
    answer = {
        name: {
            "traffic_light": body["results"][name]["traffic_light"],
            "summary_text": body["results"][name]["summary_text"],
            "rows": len(body["results"][name]["table"] or []),
        }
        for name in SIX
    }
    assert all(a["traffic_light"] != "fail" for a in answer.values()), answer
    record = os.environ.get("METACHECK_R_RECORD")
    if record:  # ci/r-engine/record-answer.sh
        recorded = {
            "metacheck_commit": build["metacheck_commit"],
            "metacheck_version": build["metacheck_version"],
            "paper": "to_err_is_human.json (pytacheck's demo paper)",
            "results": answer,
        }
        Path(record).write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")
        return
    recorded = json.loads(ANSWER.read_text(encoding="utf-8"))
    if recorded["metacheck_commit"] != build["metacheck_commit"]:
        pytest.skip(
            f"the answer was recorded with R metacheck {recorded['metacheck_commit'][:12]}, this "
            f"R runs {build['metacheck_commit'][:12]}: record it again (ci/r-engine/record-answer.sh)"
        )
    assert answer == recorded["results"]


@pytest.mark.r
def test_a_slow_module_is_a_504_at_a_2_second_limit(
    real_r: rengine.REngineInfo, shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleepy = child_module(shared, "sleepy", "  Sys.sleep(120)\n  list(summary_text = 'woke')")
    monkeypatch.setattr(api_app, "_r_selection", lambda _mp: [(str(sleepy), {})])
    monkeypatch.setenv("METACHECK_R_TIMEOUT", "2")
    client = TestClient(create_app())
    start = time.monotonic()
    r = client.post("/paper/check", files=upload(), data={"engine": "r"})
    assert r.status_code == 504, r.text
    assert r.json()["code"] == "engine_timeout"
    assert time.monotonic() - start < 30
    assert _survivors() == []
    # R got as far as the module (loading metacheck takes well under a second) and started
    # the child; both are gone
    for name in ("r.pid", "child.pid"):
        pid = _pid(shared / name)
        assert pid is not None, f"R never reached the module in 2 seconds ({name})"
        assert _gone(pid)


@pytest.mark.r
def test_a_processx_child_ends_with_a_stopped_run(
    real_r: rengine.REngineInfo, shared: Path
) -> None:
    starts = child_module(shared, "starts_a_child", "  Sys.sleep(120)\n  list()")
    sessions: dict[str, str] = {}

    def stop() -> bool:
        kid, r_pid = _pid(shared / "child.pid"), _pid(shared / "r.pid")
        if kid is None or r_pid is None:
            return False
        sessions["r"] = (rengine._stat_fields(r_pid) or ["", "", "", "?r"])[3]
        sessions["child"] = (rengine._stat_fields(kid) or ["", "", "", "?child"])[3]
        return True

    with pytest.raises(rengine.REngineStopped):
        rengine.run(pc.demofile("json"), [str(starts)], chain=False, timeout=120, stop=stop)
    # the child has a session of its own: ending R's process group alone would miss it
    assert sessions["child"] != sessions["r"]
    assert _gone(_wait_for(shared / "child.pid")) and _gone(_wait_for(shared / "r.pid"))
    assert _survivors() == []


@pytest.mark.r
def test_a_processx_child_left_behind_ends_with_the_run(
    real_r: rengine.REngineInfo, shared: Path
) -> None:
    leaves = child_module(shared, "leaves_a_child", "  list(summary_text = 'left a child')")
    r_run = rengine.run(pc.demofile("json"), [str(leaves)], chain=False, timeout=120)
    assert r_run.outputs[str(leaves)].summary_text == "left a child"
    assert _gone(_wait_for(shared / "child.pid"))
    assert _survivors() == []


@pytest.mark.r
def test_a_stopping_server_stops_r_and_what_it_started(
    real_r: rengine.REngineInfo, shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    starts = child_module(shared, "starts_a_child", "  Sys.sleep(120)\n  list()")
    monkeypatch.setattr(api_app, "_r_selection", lambda _mp: [(str(starts), {})])
    answer: dict[str, object] = {}
    with TestClient(create_app()) as client:

        def check() -> None:
            answer["r"] = client.post("/paper/check", files=upload(), data={"engine": "r"})

        thread = threading.Thread(target=check)
        thread.start()
        kid = _wait_for(shared / "child.pid")
    # leaving the block stops the server: its lifespan stops the run and its run users
    thread.join(60)
    assert _gone(kid) and _gone(_wait_for(shared / "r.pid"))
    assert _survivors() == []
    response = answer["r"]
    assert response.status_code == 503 and response.json()["code"] == "engine_stopped"  # type: ignore[attr-defined]


# -- isolation (as root, with a run user and its wrapper) ------------------------------


@pytest.fixture
def isolated(real_r: rengine.REngineInfo) -> rengine.Isolation:
    iso = rengine.isolation()
    if not (iso.on and rengine._is_root()):
        pytest.skip(
            "needs root, METACHECK_R_RUN_USER, METACHECK_R_RUN_DIR and an Rscript that drops to "
            "the run user (ci/r-engine/run-tests.sh)"
        )
    return iso


def _root_only(folder: Path) -> Path:
    secret = folder / "secret.txt"
    secret.write_text(SECRET, encoding="utf-8")
    secret.chmod(0o600)
    return secret


@pytest.mark.r_root
def test_r_runs_as_the_run_user_without_network_keys_or_root_files(
    isolated: rengine.Isolation, shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = _root_only(shared)
    monkeypatch.setenv("PYTACHECK_API_KEY", "k" * 40)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        probe = module(
            shared,
            "probe",
            "  no <- function(e) 'refused'\n"
            f'  secret <- tryCatch(readLines("{secret}"), error = no, warning = no)\n'
            "  net <- tryCatch({\n"
            f'    con <- socketConnection("127.0.0.1", {port}, timeout = 3); close(con); "reached"\n'
            "  }, error = no, warning = no)\n"
            '  writeLines(c(Sys.info()[["effective_user"]], secret[[1]], net,\n'
            '               Sys.getenv("PYTACHECK_API_KEY", "none"), Sys.getenv("TMPDIR"),\n'
            "               getwd(), file.info(getwd())$uname),\n"
            f'             "{shared}/probe.txt")\n'
            "  list(summary_text = 'probed')",
        )
        rengine.run(pc.demofile("json"), [str(probe)], chain=False, timeout=120)
    user, read, net, key, tmpdir, cwd, owner = (shared / "probe.txt").read_text().splitlines()
    assert user in isolated.users and owner == user
    assert read == "refused"  # a file only root may read
    assert net == "refused"  # loopback, where the server's forwards listen
    assert key == "none"  # the server's keys stay with the server
    assert tmpdir == f"{cwd}/tmp" and Path(cwd).parent == isolated.run_dir
    assert _survivors() == []


@pytest.mark.r_root
@pytest.mark.parametrize("plant", ["symlink", "hardlink", "err.txt"])
def test_root_refuses_what_r_leaves_in_place_of_its_result(
    isolated: rengine.Isolation, shared: Path, plant: str
) -> None:
    secret = _root_only(shared)
    leave = {
        "symlink": f'  file.symlink("{secret}", file.path(getwd(), "result.json"))\n',
        "hardlink": f'  suppressWarnings(file.link("{secret}", file.path(getwd(), "result.json")))\n',
        "err.txt": f'  file.symlink("{secret}", file.path(getwd(), "err.txt"))\n',
    }[plant]
    planted = module(
        shared, "plants", leave + '  message("planted")\n  quit(save = "no", status = 1)'
    )
    with pytest.raises(rengine.REngineError) as caught:
        rengine.run(pc.demofile("json"), [str(planted)], chain=False, timeout=120)
    assert SECRET not in str(caught.value)
    if plant == "symlink":
        assert "was refused" in str(caught.value)
    assert _survivors() == []


@pytest.mark.r_root
def test_a_server_starts_by_ending_what_its_run_users_left(
    isolated: rengine.Isolation,
) -> None:
    user = isolated.users[0]
    left = subprocess.Popen(
        ["setpriv", f"--reuid={user}", f"--regid={user}", "--clear-groups", "sleep", "120"],
        start_new_session=True,
    )
    deadline = time.monotonic() + 10
    while left.pid not in rengine._of_user(rengine._run_user(user).uid):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    with TestClient(create_app()):
        pass
    assert left.wait(10) == -9
