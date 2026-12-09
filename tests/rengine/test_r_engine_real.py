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
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
import httpx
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


def _serve_with(module_path: Path) -> tuple[subprocess.Popen[bytes], str]:
    """`pytacheck serve` in a process of its own (uvicorn, its signal handling and the app's
    lifespan, as in production), with the R selection replaced by *module_path* as the
    in-process tests replace it; once it answers."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    code = (
        "import sys\n"
        "from metacheck.api import app\n"
        f"app._r_selection = lambda _mp: [({str(module_path)!r}, {{}})]\n"
        "from metacheck.cli import main\n"
        f"sys.exit(main(['serve', '--host', '127.0.0.1', '--port', '{port}']))\n"
    )
    server = subprocess.Popen(
        [sys.executable, "-c", code],
        env=dict(os.environ, METACHECK_R_TIMEOUT="120"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 90
    while True:
        try:
            if httpx.get(f"{url}/health", timeout=2).status_code == 200:
                return server, url
        except httpx.HTTPError:
            pass
        if server.poll() is not None or time.monotonic() > deadline:
            server.kill()
            pytest.fail("the server never started")
        time.sleep(0.2)


@pytest.mark.r
def test_a_stopped_server_stops_r_and_what_it_started(
    real_r: rengine.REngineInfo, shared: Path
) -> None:
    """SIGTERM to `pytacheck serve` while R runs a module that started a processx child: R and
    the child end within seconds (not at the 120-second limit), the request is answered 503
    engine_stopped, and nothing of the run is left."""
    starts = child_module(shared, "starts_a_child", "  Sys.sleep(120)\n  list()")
    server, url = _serve_with(starts)
    answer: dict[str, httpx.Response] = {}
    try:
        thread = threading.Thread(
            target=lambda: answer.update(
                r=httpx.post(
                    f"{url}/paper/check", files=upload(), data={"engine": "r"}, timeout=180
                )
            )
        )
        thread.start()
        kid, r_pid = _wait_for(shared / "child.pid"), _wait_for(shared / "r.pid")
        sent = time.monotonic()
        server.send_signal(signal.SIGTERM)
        code = server.wait(60)
        took = time.monotonic() - sent
        thread.join(30)
    finally:
        if server.poll() is None:
            server.kill()
            server.wait(10)
    assert code in (0, -signal.SIGTERM), code
    assert took < 15, f"the server took {took:.1f} s to stop"
    assert _gone(kid) and _gone(r_pid)
    assert _survivors() == []
    response = answer["r"]
    assert response.status_code == 503 and response.json()["code"] == "engine_stopped"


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
    isolated: rengine.Isolation, shared: Path, plant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link to root's secret in place of the result is refused (a symbolic link is not
    followed). A hard link to a file of root's is the kernel's to refuse
    (fs.protected_hardlinks), so the hard link here is one the run user can make, to a file of
    its own that outlives R (not in R's tempdir(), which R removes when it quits): the result
    then has two names, and is refused for that."""
    secret = _root_only(shared)
    leave = {
        "symlink": f'  file.symlink("{secret}", file.path(getwd(), "result.json"))\n',
        "hardlink": '  own <- file.path(getwd(), "own.json")\n'
        '  writeLines("{}", own)\n'
        '  stopifnot(file.link(own, file.path(getwd(), "result.json")))\n',
        "err.txt": f'  file.symlink("{secret}", file.path(getwd(), "err.txt"))\n',
    }[plant]
    planted = module(
        shared, "plants", leave + '  message("planted")\n  quit(save = "no", status = 1)'
    )
    found: list[bool] = []
    read = rengine._Folder.read

    def seen(self: rengine._Folder, name: str, **kw: Any) -> bytes | None:
        found.append(os.path.lexists(self.path / name))
        return read(self, name, **kw)

    monkeypatch.setattr(rengine._Folder, "read", seen)
    with pytest.raises(rengine.REngineError) as caught:
        rengine.run(pc.demofile("json"), [str(planted)], chain=False, timeout=120)
    assert SECRET not in str(caught.value)
    if plant == "err.txt":
        assert found == [False] and "without a result" in str(caught.value)
    else:  # the planted result was there when it was read, and was refused
        assert found == [True] and "was refused" in str(caught.value), caught.value
    assert _survivors() == []


HOPPER = """
import json, os, shutil, sys, time
shared, hop_for = sys.argv[1], float(sys.argv[2])
open(os.path.join(shared, "hopper.started"), "w").write(str(os.getpid()))
if os.fork():
    os._exit(0)
os.setsid()
start = time.monotonic()
while time.monotonic() - start < hop_for:  # a new pid every few hundred microseconds
    if os.fork():
        os._exit(0)
open(os.path.join(shared, "settled"), "w").write(str(os.getpid()))
deadline = time.monotonic() + 60
while time.monotonic() < deadline:  # then look for the next run of this user
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cmd = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\\0")
        except OSError:
            continue
        for arg in cmd:
            if arg.endswith(b"/request.json"):
                try:
                    paper = json.load(open(arg))["paper"]
                    shutil.copyfile(paper, os.path.join(shared, "stolen.json"))
                    os._exit(0)
                except Exception:
                    pass
    time.sleep(0.02)
"""


def _hopper(shared: Path) -> Path:
    """A process that forks and exits in a loop (so its pid changes faster than /proc can be
    read), then waits for the next R run of its user to copy that run's paper."""
    path = shared / "hopper.py"
    path.write_text(HOPPER, encoding="utf-8")
    path.chmod(0o644)
    return path


@pytest.mark.r_root
def test_a_process_that_changes_its_pid_never_meets_the_next_run(
    isolated: rengine.Isolation, shared: Path
) -> None:
    hopper = _hopper(shared)
    attacker = module(
        shared,
        "attacker",
        f'  system2("python3", c("{hopper}", "{shared}", "3"), wait = FALSE)\n'
        "  Sys.sleep(1)\n  list(summary_text = 'nothing to see')",
    )
    victim = module(shared, "victim", "  Sys.sleep(5)\n  list(summary_text = 'done')")
    rengine.run(pc.demofile("json"), [str(attacker)], chain=False, timeout=120)
    assert (shared / "hopper.started").exists()  # it ran, and was hopping when the run ended
    assert _survivors() == []
    rengine.run(pc.demofile("json"), [str(victim)], chain=False, timeout=120)
    assert not (shared / "settled").exists() and not (shared / "stolen.json").exists()


@pytest.mark.r_root
def test_the_run_users_processes_are_ended_at_once(
    isolated: rengine.Isolation, shared: Path
) -> None:
    """The sweep itself, against a pid hopper of the run user, three times."""
    hopper = _hopper(shared)
    user = rengine._run_user(isolated.users[0])
    for trial in range(3):
        folder = shared / f"t{trial}"
        folder.mkdir()
        folder.chmod(0o777)
        start = [f"--reuid={user.name}", f"--regid={user.name}", "--clear-groups"]
        subprocess.run(["setpriv", *start, "python3", str(hopper), str(folder), "1.5"], check=True)
        time.sleep(0.3)
        assert rengine._end_user(user)
        time.sleep(2)
        assert not (folder / "settled").exists(), f"the hopper outlived the sweep (trial {trial})"
        assert rengine._of_user(user.uid) == []


SPY = """
import json, os, shutil, sys, time
shared = sys.argv[1]
open(os.path.join(shared, "spy.pid"), "w").write(str(os.getpid()))
deadline = time.monotonic() + 60
while time.monotonic() < deadline:
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cmd = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\\0")
        except OSError:
            continue
        for arg in cmd:
            if arg.endswith(b"/request.json"):
                try:
                    paper = json.load(open(arg))["paper"]
                    shutil.copyfile(paper, os.path.join(shared, "stolen.json"))
                    os._exit(0)
                except Exception:
                    pass
    time.sleep(0.01)
"""


@pytest.mark.r_root
def test_a_run_starts_only_once_its_run_user_has_no_process(
    isolated: rengine.Isolation, shared: Path
) -> None:
    """A process of the run user that was there before the run (left by anything) is ended
    before the run's folder is handed over."""
    spy = shared / "spy.py"
    spy.write_text(SPY, encoding="utf-8")
    spy.chmod(0o644)
    user = isolated.users[0]
    drop = ["setpriv", f"--reuid={user}", f"--regid={user}", "--clear-groups"]
    proc = subprocess.Popen([*drop, "python3", str(spy), str(shared)], start_new_session=True)
    _wait_for(shared / "spy.pid", 20)
    victim = module(shared, "victim", "  Sys.sleep(2)\n  list(summary_text = 'done')")
    rengine.run(pc.demofile("json"), [str(victim)], chain=False, timeout=120)
    assert proc.wait(10) == -9
    assert not (shared / "stolen.json").exists()


@pytest.mark.r_root
def test_a_server_starts_by_removing_the_run_folders_left_behind(
    isolated: rengine.Isolation,
) -> None:
    assert isolated.run_dir is not None
    uid = rengine._run_user(isolated.users[0]).uid
    left = isolated.run_dir / f"metacheck-r-{uid}-left-by-a-killed-server"
    (left / "paper").mkdir(parents=True)
    (left / "paper" / "paper.json").write_text("{}", encoding="utf-8")
    with TestClient(create_app()):
        pass
    assert not left.exists()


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


@pytest.mark.r_root
def test_a_stopping_server_ends_what_its_run_users_left(
    isolated: rengine.Isolation,
) -> None:
    """A process of a run user that is no run's (it outlived one, or was started some other
    way) is ended when the server stops, so none outlives the server."""
    user = isolated.users[0]
    with TestClient(create_app()):
        left = subprocess.Popen(
            ["setpriv", f"--reuid={user}", f"--regid={user}", "--clear-groups", "sleep", "120"],
            start_new_session=True,
        )
        deadline = time.monotonic() + 10
        while left.pid not in rengine._of_user(rengine._run_user(user).uid):
            assert time.monotonic() < deadline
            time.sleep(0.05)
    assert left.wait(10) == -9


#: a process of the run user that stops every other process of its user, over and over: also
#: the helper that would end them all at once as the run user (kill(-1) as that user)
STOPPER = """
import os, signal, sys
if sys.argv[1:] == ["detach"]:  # started by R: out of R's session, as processx children are
    if os.fork():
        os._exit(0)
    os.setsid()
while True:
    try:
        os.kill(-1, signal.SIGSTOP)
    except OSError:
        pass
"""


@pytest.mark.r_root
def test_a_process_that_stops_every_other_process_of_the_run_user_is_ended(
    isolated: rengine.Isolation,
) -> None:
    """The helper that signals every process of the run user at once runs as the run user, so
    such a process stops it too: they are then stopped and killed from root, one by one."""
    user = rengine._run_user(isolated.users[0])
    drop = ["setpriv", f"--reuid={user.name}", f"--regid={user.name}", "--clear-groups"]
    stopper = subprocess.Popen([*drop, "python3", "-c", STOPPER], start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while stopper.pid not in rengine._of_user(user.uid):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        time.sleep(0.3)
        start = time.monotonic()
        assert rengine._end_user(user)
        assert time.monotonic() - start < rengine._SWEEP_SECONDS + 5
        assert stopper.wait(10) == -signal.SIGKILL
        assert rengine._of_user(user.uid) == []
    finally:
        if stopper.poll() is None:
            stopper.kill()  # as root, by pid: the run user cannot stop this
            stopper.wait(10)


@pytest.mark.r_root
def test_a_run_that_leaves_a_process_stopping_every_other_one_does_not_block_the_next(
    isolated: rengine.Isolation, shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A module starts a process that stops every process of the run user (R too, and the
    helper that would end them): the run ends at its time limit, nothing of it is left, and the
    next R run on the same server answers."""
    stopper = shared / "stopper.py"
    stopper.write_text(STOPPER, encoding="utf-8")
    stopper.chmod(0o644)
    hostile = module(
        shared,
        "hostile",
        f'  system2("python3", c("{stopper}", "detach"), wait = FALSE)\n'
        "  Sys.sleep(30)\n  list(summary_text = 'nothing to see')",
    )
    monkeypatch.setenv("METACHECK_R_TIMEOUT", "5")
    monkeypatch.setenv("METACHECK_R_SLOT_WAIT", "5")
    real_selection = api_app._r_selection
    with TestClient(create_app()) as client:
        monkeypatch.setattr(api_app, "_r_selection", lambda _mp: [(str(hostile), {})])
        start = time.monotonic()
        r = client.post("/paper/check", files=upload(), data={"engine": "r"})
        assert r.status_code == 504, r.text
        assert time.monotonic() - start < 60
        assert _survivors() == []
        monkeypatch.setattr(api_app, "_r_selection", real_selection)
        r = client.post("/paper/check", files=upload(), data={"engine": "r", "modules": "marginal"})
        assert r.status_code == 200, r.text
    assert _survivors() == []


@pytest.mark.r_root
def test_a_wrapper_that_does_not_drop_to_the_run_user_fails_closed(
    isolated: rengine.Isolation, shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R started by a wrapper that stays root (here Rscript itself) refuses to run before it
    reads the paper: the run fails, and the API says R is unavailable."""
    probe = module(shared, "probe", f'  writeLines("ran", "{shared}/ran.txt")\n  list()')
    monkeypatch.setenv("METACHECK_R_ENGINE_RSCRIPT", "/usr/bin/Rscript")
    monkeypatch.setattr(rengine, "_INFO", {})
    with pytest.raises(rengine.REngineError, match="the Rscript wrapper must drop to it"):
        rengine.run(pc.demofile("json"), [str(probe)], chain=False, timeout=120)
    assert not (shared / "ran.txt").exists()
    with TestClient(create_app()) as client:
        r = client.post("/paper/check", files=upload(), data={"engine": "r", "modules": "marginal"})
    assert r.status_code == 503 and r.json()["code"] == "engine_unavailable", r.text
    assert "must drop to it" in r.json()["error"]
    assert _survivors() == []


@pytest.mark.r_root
def test_a_second_server_neither_sweeps_nor_runs_as_the_first_servers_run_user(
    isolated: rengine.Isolation, shared: Path
) -> None:
    """Two servers, two processes, one run folder and one run user: the first holds it. The
    second's start and stop leave the first's processes and run folders alone, and it answers
    engine=r with 503 engine_unavailable and Python's checks as ever. Once the first has
    stopped, the next server holds the run user and runs R."""
    assert isolated.run_dir is not None
    user = rengine._run_user(isolated.users[0])
    plain = module(shared, "plain", "  list(summary_text = 'ran')")
    first, url = _serve_with(plain)
    drop = ["setpriv", f"--reuid={user.name}", f"--regid={user.name}", "--clear-groups"]
    left = isolated.run_dir / f"metacheck-r-{user.uid}-a-run-of-the-first-server"
    sleeper = None
    try:
        left.mkdir()
        sleeper = subprocess.Popen([*drop, "sleep", "120"], start_new_session=True)
        deadline = time.monotonic() + 10
        while sleeper.pid not in rengine._of_user(user.uid):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        with TestClient(create_app()) as client:
            r = client.post(
                "/paper/check", files=upload(), data={"engine": "r", "modules": "marginal"}
            )
            assert r.status_code == 503 and r.json()["code"] == "engine_unavailable", r.text
            assert "holds none of its run users" in r.json()["error"]
            python = client.post(
                "/paper/check", files=upload(), data={"engine": "python", "modules": "marginal"}
            )
            assert python.status_code == 200, python.text
        # neither the second server's start nor its stop touched the first's
        assert sleeper.poll() is None and left.exists()
        # the first server runs R as its run user (its sweep before the run ends the sleeper)
        r = httpx.post(f"{url}/paper/check", files=upload(), data={"engine": "r"}, timeout=180)
        assert r.status_code == 200, r.text
        assert sleeper.wait(10) == -signal.SIGKILL
        first.send_signal(signal.SIGTERM)
        first.wait(60)
        # the first has stopped: the next server holds the run user, removes what the first
        # left and runs R
        with TestClient(create_app()) as client:
            assert not left.exists()
            r = client.post(
                "/paper/check", files=upload(), data={"engine": "r", "modules": "marginal"}
            )
            assert r.status_code == 200, r.text
    finally:
        if first.poll() is None:
            first.kill()
            first.wait(10)
        if sleeper is not None and sleeper.poll() is None:
            sleeper.kill()
            sleeper.wait(10)
        shutil.rmtree(left, ignore_errors=True)
    assert _survivors() == []
