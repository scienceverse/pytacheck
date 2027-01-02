"""The R engine: R metacheck's checks in an Rscript subprocess, decoded into ModuleOutputs.

Most tests use the stand-in Rscript of conftest.py; those marked ``r`` run R metacheck itself
and are skipped where R cannot run it.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import stat
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck import rengine
from metacheck.module import ModuleOutput
from metacheck.rengine._decode import decode, module_output
from metacheck.report.blocks import ReportTable
from tests.rengine._fake import FAKE_COMMIT, SECRET
from tests.rengine._holder import Holder, as_root_with

ROOT = Path(__file__).resolve().parents[2]
LINUX = sys.platform.startswith("linux")


@pytest.fixture(autouse=True)
def _no_run_users_held(monkeypatch: pytest.MonkeyPatch) -> None:
    """No run user's lock is held by this process when a test starts, nor by a server of it."""
    monkeypatch.setattr(rengine, "_CLAIMED", {})
    monkeypatch.setattr(rengine, "_SERVERS", [])
    monkeypatch.setattr(rengine, "_TRIED", {})
    monkeypatch.setattr(rengine, "_FRESH", set())


def chr_(*v: object) -> dict:
    return {"t": "chr", "v": list(v)}


# -- the encoder R uses is the parity tooling's -------------------------------------


def test_the_shipped_encoder_is_the_parity_encoder() -> None:
    shipped = (ROOT / "src" / "metacheck" / "rengine" / "canonical.R").read_bytes()
    assert shipped == (ROOT / "parity" / "r" / "canonical.R").read_bytes()


# -- decoding ------------------------------------------------------------------------


def test_vectors() -> None:
    assert decode({"t": "null"}) is None
    assert decode(chr_("a")) == "a"  # R has no scalars: a vector of one is its value
    assert decode(chr_("a", None)) == ["a", None]
    assert decode({"t": "int", "v": [1, 2], "names": ["x", "y"]}) == {"x": 1, "y": 2}
    nan, inf, minus, missing = decode({"t": "dbl", "v": ["NaN", "Inf", "-Inf", None]})
    assert math.isnan(nan) and inf == math.inf and minus == -math.inf and missing is None
    assert decode({"t": "lgl", "v": [True, None]}) == [True, None]
    assert decode({"t": "list", "names": None, "v": [chr_("a"), {"t": "null"}]}) == ["a", None]


def test_frames_keep_r_types() -> None:
    df = decode(
        {
            "t": "df",
            "nrow": 2,
            "names": ["s", "n", "i", "j", "b", "l"],
            "v": [
                chr_("a", None),
                {"t": "dbl", "v": [1.5, None]},
                {"t": "int", "v": [1, None]},
                {"t": "int", "v": [1, 2]},
                {"t": "lgl", "v": [True, None]},
                {"t": "list", "names": None, "v": [chr_("x", "y"), {"t": "null"}]},
            ],
        }
    )
    assert list(df.columns) == ["s", "n", "i", "j", "b", "l"]
    assert df["s"].tolist() == ["a", None]
    assert df["n"].dtype == "float64" and math.isnan(df["n"][1])
    assert str(df["i"].dtype) == "Int64" and df["i"][1] is pd.NA
    assert df["j"].dtype == "int64"  # whole numbers stay whole numbers in the report
    assert str(df["b"].dtype) == "boolean"
    assert df["l"].tolist() == [["x", "y"], None]
    empty = decode({"t": "df", "nrow": 0, "names": [], "v": []})
    assert empty.shape == (0, 0)


def test_module_output_with_a_table_in_its_report() -> None:
    table = decode({"t": "df", "nrow": 1, "names": ["x"], "v": [chr_("cell")]})
    out = module_output(
        {
            "t": "module_output",
            "names": [
                "module",
                "title",
                "section",
                "report",
                "traffic_light",
                "summary_text",
                "summary_table",
                "na_replace",
                "paper",
            ],
            "v": [
                chr_("marginal"),
                chr_("Marginal"),
                chr_("results"),
                chr_("Intro\n<!-- pytacheck-r-table 1 -->\n", "More text"),
                chr_("red"),
                chr_("2 found"),
                {"t": "df", "nrow": 1, "names": ["paper_id"], "v": [chr_("p")]},
                {"t": "dbl", "v": [0]},
                {"t": "paper", "names": [], "v": []},
            ],
        },
        [{"table": table, "colwidths": "auto", "maxrows": 2, "escape": False, "column": "body"}],
    )
    assert isinstance(out, ModuleOutput)
    assert (out.module, out.title, out.section, out.traffic_light) == (
        "marginal",
        "Marginal",
        "results",
        "red",
    )
    intro, block, more = out.report
    assert intro == "Intro" and more == "More text"
    assert isinstance(block, ReportTable) and block.data["x"].tolist() == ["cell"]
    assert out.summary_table["paper_id"].tolist() == ["p"]
    assert out.extras == {"na_replace": 0.0}  # the paper is not an element


@pytest.mark.parametrize(("asked", "length"), [({}, 300), ({"maxchars": 1000.0}, 500)])
def test_a_table_keeps_the_cell_length_its_module_asks_for(asked: dict, length: int) -> None:
    """R metacheck's ``scroll_table(maxchars = )``; an R without it does not name one."""
    spec = {"table": pd.DataFrame({"Text": ["k" * 500]}), "colwidths": "auto", "maxrows": 2.0}
    out = module_output(
        {
            "t": "module_output",
            "names": ["module", "report"],
            "v": [chr_("m"), chr_("<!-- pytacheck-r-table 1 -->")],
        },
        [spec | asked],
    )
    (block,) = out.report
    assert block.data["Text"][0].count("k") == length


def test_a_failed_module_has_no_section() -> None:
    out = module_output(
        {
            "t": "module_output",
            "names": ["module", "title", "report", "summary_text", "traffic_light"],
            "v": [
                chr_("nope"),
                chr_("nope"),
                chr_("no such module"),
                chr_("This module failed to run"),
                chr_("fail"),
            ],
        }
    )
    assert out.section is None and out.traffic_light == "fail" and out.table is None


# -- running Rscript -----------------------------------------------------------------


def test_info(fake_r: Path) -> None:
    found = rengine.info()
    assert found.rscript == str(fake_r)
    assert (found.metacheck_version, found.r_version) == ("9.9.9", "4.5.3")
    assert found.modules == ("marginal", "stat_check", "data_check")
    assert found.metacheck_commit == FAKE_COMMIT
    assert rengine.available()


def test_no_r(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "crash")
    with pytest.raises(rengine.REngineUnavailable, match="no package called 'metacheck'"):
        rengine.info()
    monkeypatch.setenv("FAKE_R_MODE", "ok")
    assert not rengine.available()  # the answer is kept ...
    assert rengine.info(refresh=True).metacheck_version == "9.9.9"  # ... until asked again
    missing = str(fake_r.parent / "nowhere" / "Rscript")
    with pytest.raises(rengine.REngineUnavailable, match="could not be started"):
        rengine.info(missing)


def test_run(fake_r: Path) -> None:
    r_run = rengine.run(pc.demofile("json"), ["marginal", "stat_check"])
    assert list(r_run.outputs) == ["marginal", "stat_check"]
    out = r_run.outputs["stat_check"]
    assert out.summary_text == "stat_check ran on to_err_is_human.json"  # R reads the file
    assert out.table["text"].tolist() == ["a", None]
    assert [type(b) for b in out.report] == [str, ReportTable, str]
    assert r_run.metacheck_version == "9.9.9" and r_run.r_version == "4.5.3"
    assert r_run.metacheck_commit == FAKE_COMMIT
    assert "9.9.9" in rengine.report_version(r_run.metacheck_version, r_run.r_version)


def test_run_errors(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "error")
    with pytest.raises(rengine.REngineError, match="cannot open file"):
        rengine.run(pc.demofile("json"), ["marginal"])
    monkeypatch.setenv("FAKE_R_MODE", "crash")
    with pytest.raises(rengine.REngineError, match=r"exit status 1\).*no package called"):
        rengine.run(pc.demofile("json"), ["marginal"])


def _gone(pidfile: Path) -> bool:
    pid = int(pidfile.read_text())
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    # A zombie or dying process (Z/X/x) is gone too (not our direct child, so
    # unreaped), and if /proc/<pid>/stat vanishes between kill(0) and open(), or
    # between open() and read() (ESRCH), the kernel has already finished reaping it.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return True
    fields = stat.rsplit(")", 1)[-1].split()
    return not fields or fields[0] in ("Z", "X", "x")


def test_a_run_ends_at_its_time_limit(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    start = time.monotonic()
    with pytest.raises(rengine.REngineTimeout):
        # long enough for the stand-in to start and write its pid, also on a busy macOS runner
        rengine.run(pc.demofile("json"), ["marginal"], timeout=5)
    assert time.monotonic() - start < 20
    assert _gone(fake_r.parent / "pid")


def test_a_run_ends_when_stopped(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    pidfile = fake_r.parent / "pid"
    with pytest.raises(rengine.REngineStopped):
        rengine.run(pc.demofile("json"), ["marginal"], stop=pidfile.exists)
    assert _gone(pidfile)


def _wait_for(path: Path, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists() or not path.read_text().strip():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.05)


def test_a_killed_process_is_waited_for_until_it_has_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    """A killed process drops out of what is looked for (its environment goes with its memory)
    a moment before it has ended: the sweep waits until /proc shows it gone."""
    states = iter(["S", "S", "R", "R", "Z"])  # when killed, then exiting, then a zombie
    seen: list[str] = []
    found = [[4242]]
    killed: list[int] = []

    def stat(_pid: int) -> list[str]:
        seen.append(next(states, "Z"))
        return [seen[-1], *["0"] * 18, "777"]

    monkeypatch.setattr(rengine, "_stat_fields", stat)
    monkeypatch.setattr(rengine, "_kill", lambda pid, start=None: killed.append(pid))
    monkeypatch.setattr(rengine.time, "sleep", lambda _s: None)
    assert rengine._sweep(lambda: found.pop() if found else [], within=60)
    assert killed == [4242] and seen == ["S", "S", "R", "R", "Z"]

    # a pid that a newer process has taken is not waited for
    found = [[4242]]
    starts = iter(["777", "999"])
    monkeypatch.setattr(rengine, "_stat_fields", lambda _pid: ["S", *["0"] * 18, next(starts)])
    assert rengine._sweep(lambda: found.pop() if found else [], within=60)


@pytest.mark.skipif(not LINUX, reason="a run's processes are found in /proc")
def test_a_descendant_killed_at_the_end_of_a_run_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R's descendants are killed before the sweep, which may no longer find them by their mark
    (their environment goes before they have ended): the run waits for them all the same."""
    states = iter(["S", "R", "R", "Z"])  # killed, still exiting, then a zombie
    reads: list[int] = []

    def stat(pid: int) -> list[str]:
        reads.append(pid)
        return [next(states, "Z"), *["0"] * 18, "777"]

    class Proc:
        pid = 1

        def poll(self) -> None:
            return None

    monkeypatch.setattr(rengine, "_descendants", lambda _root: [(4242, "777")])
    monkeypatch.setattr(rengine, "_end", lambda _proc: None)
    monkeypatch.setattr(rengine, "_kill", lambda _pid, _start=None: None)
    monkeypatch.setattr(rengine, "_marked", lambda _mark: [])  # its environment is gone
    monkeypatch.setattr(rengine, "_stat_fields", stat)
    monkeypatch.setattr(rengine.time, "sleep", lambda _s: None)
    assert rengine._end_run(Proc(), b"METACHECK_R_RUN_ID=x", None)  # type: ignore[arg-type]
    assert reads == [4242] * 4  # looked at until it showed as a zombie


@pytest.mark.skipif(not LINUX, reason="a run's processes are found in /proc")
def test_a_child_in_a_session_of_its_own_ends_with_the_run(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """processx starts its children with setsid(): ending R's process group misses them."""
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    kid = fake_r.parent / "child"
    monkeypatch.setenv("FAKE_R_CHILD", str(kid))
    with pytest.raises(rengine.REngineTimeout):
        rengine.run(pc.demofile("json"), ["marginal"], timeout=2)
    assert _gone(fake_r.parent / "pid") and _gone(kid)


@pytest.mark.skipif(not LINUX, reason="a run's processes are found in /proc")
def test_a_child_left_behind_is_ended_after_the_run(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "orphan")
    kid = fake_r.parent / "child"
    monkeypatch.setenv("FAKE_R_CHILD", str(kid))
    r_run = rengine.run(pc.demofile("json"), ["marginal"])
    assert list(r_run.outputs) == ["marginal"]
    assert _gone(kid)


def test_a_run_has_a_folder_of_its_own(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(runs))
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    rengine.run(pc.demofile("json"), ["marginal"], chain=False)
    got = json.loads(seen.read_text(encoding="utf-8"))
    folder = Path(got["cwd"]).resolve()
    assert folder.parent == runs.resolve() and folder.name.startswith("metacheck-r-")
    assert Path(got["tmpdir"]).resolve() == folder / "tmp"  # R's temporary files go with it
    # R reads a copy of the paper, under its own name (R takes a paper's id from it), in a
    # folder of its own
    assert Path(got["request"]["paper"]).resolve() == folder / "paper" / "to_err_is_human.json"
    assert got["request"]["chain"] is False
    assert "METACHECK_R_RUN_ID" in got["env"]  # the mark that finds the run's processes
    assert list(runs.iterdir()) == []  # and the folder is gone


@pytest.mark.parametrize("mode", ["symlink", "hardlink", "fifo"])
def test_a_result_that_is_not_a_plain_file_is_refused(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    """R can leave a link to a file only root may read, or a pipe, where its result goes."""
    monkeypatch.setenv("FAKE_R_MODE", mode)
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(tmp_path))  # a hard link stays on one disk
    start = time.monotonic()
    with pytest.raises(rengine.REngineError, match="was refused") as caught:
        rengine.run(pc.demofile("json"), ["marginal"])
    assert SECRET not in str(caught.value)
    assert time.monotonic() - start < 30  # a pipe is not waited on


def test_a_result_over_the_limit_is_refused(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rengine, "RESULT_MAX_BYTES", 100)
    with pytest.raises(rengine.REngineError, match="larger than 100 bytes"):
        rengine.run(pc.demofile("json"), ["marginal"])


def test_the_error_output_is_never_read_from_the_runs_folder(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "plant")  # err.txt: a link to the secret
    with pytest.raises(rengine.REngineError, match="R said no") as caught:
        rengine.run(pc.demofile("json"), ["marginal"])
    assert SECRET not in str(caught.value)


def test_root_without_a_run_user_does_not_run_r(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rengine, "_is_root", lambda: True)
    with pytest.raises(rengine.REngineUnavailable, match="R would run as root"):
        rengine.run(pc.demofile("json"), ["marginal"])
    with pytest.raises(rengine.REngineUnavailable, match="METACHECK_R_RUN_USER"):
        rengine.info()
    monkeypatch.setattr(rengine, "_is_root", lambda: False)
    assert rengine.info().metacheck_version == "9.9.9"  # the refusal was not kept


def test_a_run_user_needs_a_server_running_as_root(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("METACHECK_R_RUN_USER", "nobody")
    with pytest.raises(
        rengine.REngineUnavailable, match=r"needs (Linux|this server to run as root)"
    ):
        rengine.run(pc.demofile("json"), ["marginal"])


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_a_run_user_is_an_unprivileged_user_of_its_own() -> None:
    import pwd

    for name in ("root", pwd.getpwuid(os.getuid()).pw_name):
        with pytest.raises(rengine.REngineUnavailable, match="unprivileged user of its own"):
            rengine._run_user(name)
    with pytest.raises(rengine.REngineUnavailable, match="does not exist"):
        rengine._run_user("no-such-user-for-pytacheck")


def test_an_isolated_run_gets_no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTACHECK_API_KEY", "k" * 40)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_example")
    monkeypatch.setenv("R_MAX_VSIZE", "1536M")
    env = rengine._run_env(rengine._RunUser("svr", 4242, 4242), Path("/runs/x/tmp"), "abc")
    allowed = r"PATH|LANG|LANGUAGE|LC_[A-Z]+|TZ|R_\w+|TMPDIR|METACHECK_R_RUN_(?:USER|ID)"
    assert [k for k in env if not re.fullmatch(allowed, k)] == []
    assert env["METACHECK_R_RUN_USER"] == "svr" and env["TMPDIR"] == str(Path("/runs/x/tmp"))
    assert env["R_MAX_VSIZE"] == "1536M" and env["METACHECK_R_RUN_ID"] == "abc"
    # without a run user R gets this environment (R reads the same keys), but never the
    # server's own keys
    monkeypatch.setenv("METACHECK_API_KEY", "m" * 40)
    monkeypatch.setenv("METACHECK_APP_TOKENS", "token")
    plain = rengine._run_env(None, Path("/runs/x/tmp"), "abc")
    assert "GITHUB_TOKEN" in plain
    assert not {"PYTACHECK_API_KEY", "METACHECK_API_KEY", "METACHECK_APP_TOKENS"} & set(plain)


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_two_runs_never_share_a_run_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(rengine, "_run_user", lambda name: rengine._RunUser(name, len(name), 1))
    one = rengine.Isolation(("svr",), tmp_path)
    with rengine._run_user_slot(one, None, None) as user:
        assert user is not None and user.name == "svr"
        with pytest.raises(rengine.REngineBusy), rengine._run_user_slot(one, 0.3, None):
            pass
    two = rengine.Isolation(("svr", "svr2"), tmp_path)
    with rengine._run_user_slot(two, None, None) as a, rengine._run_user_slot(two, 0.3, None) as b:
        assert {a.name, b.name} == {"svr", "svr2"}  # type: ignore[union-attr]
    with rengine._run_user_slot(one, 0, None) as user:  # free again
        assert user is not None


def test_shutdown_stops_the_runs(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    pidfile = fake_r.parent / "pid"
    errors: list[Exception] = []

    def go() -> None:
        try:
            rengine.run(pc.demofile("json"), ["marginal"])
        except rengine.REngineError as exc:
            errors.append(exc)

    thread = threading.Thread(target=go)
    thread.start()
    _wait_for(pidfile)
    rengine.shutdown(wait=10)
    thread.join(10)
    assert [type(e) for e in errors] == [rengine.REngineStopped]
    assert "the server is stopping" in str(errors[0])
    assert _gone(pidfile)


def test_stop_runs_stops_a_run_at_once_and_starts_no_more(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a server does at SIGTERM: the run under way ends now, not at its time limit, and
    no run starts until runs are allowed again."""
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    pidfile = fake_r.parent / "pid"
    errors: list[Exception] = []

    def go() -> None:
        try:
            rengine.run(pc.demofile("json"), ["marginal"], timeout=120)
        except rengine.REngineError as exc:
            errors.append(exc)

    thread = threading.Thread(target=go)
    thread.start()
    _wait_for(pidfile)
    start = time.monotonic()
    rengine.stop_runs()
    thread.join(10)
    assert time.monotonic() - start < 5
    assert [type(e) for e in errors] == [rengine.REngineStopped]
    assert "the server is stopping" in str(errors[0]) and _gone(pidfile)
    monkeypatch.setenv("FAKE_R_MODE", "ok")
    with pytest.raises(rengine.REngineStopped, match="the server is stopping"):
        rengine.run(pc.demofile("json"), ["marginal"])
    rengine.allow_runs()
    assert list(rengine.run(pc.demofile("json"), ["marginal"]).outputs) == ["marginal"]


@pytest.mark.parametrize("name", ["tmp", "bridge", "request.json", "result.json"])
def test_a_paper_named_like_the_runs_own_files(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    """The copy keeps the paper's name, in a folder of its own: no name clashes with the
    run's own files, and R is never told to read its own request as the paper."""
    source = tmp_path / "in" / name
    source.parent.mkdir()
    source.write_bytes(pc.demofile("json").read_bytes())
    seen = tmp_path / "seen.json"
    monkeypatch.setenv("FAKE_R_SEEN", str(seen))
    r_run = rengine.run(source, ["marginal"])
    assert r_run.outputs["marginal"].summary_text == f"marginal ran on {name}"
    paper = Path(json.loads(seen.read_text())["request"]["paper"])
    assert (paper.parent.name, paper.name) == ("paper", name)


def test_r_error_output_is_read_from_a_pipe_and_capped(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "loud")  # 64 MiB on stderr
    kept: list[int] = []
    real = rengine._ErrorTail.text

    def text(self: rengine._ErrorTail, wait: float = 2.0) -> str:
        out = real(self, wait)
        kept.append(len(self._data))
        return out

    monkeypatch.setattr(rengine._ErrorTail, "text", text)
    with pytest.raises(rengine.REngineError, match="the end of R's errors") as caught:
        rengine.run(pc.demofile("json"), ["marginal"])
    assert len(str(caught.value)) < 3 * rengine._STDERR_TAIL
    assert kept and kept[0] <= 2 * rengine._ERRORS_KEPT


def test_the_error_tail_keeps_only_the_end() -> None:
    read, write = os.pipe()
    with os.fdopen(read, "rb") as stream, os.fdopen(write, "wb") as out:
        tail = rengine._ErrorTail(stream)
        for i in range(200):
            out.write(b"%06d" % i * 2000)
        out.write(b"\nlast words")
        out.close()
        assert tail.text().endswith("last words")
        assert len(tail._data) <= 2 * rengine._ERRORS_KEPT


@pytest.mark.skipif(not LINUX, reason="a run's processes are found in /proc")
def test_a_child_in_rs_group_without_the_mark_ends_with_the_run(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R's process group is ended also when R has ended by itself."""
    monkeypatch.setenv("FAKE_R_MODE", "scrubbed")
    kid = fake_r.parent / "child"
    monkeypatch.setenv("FAKE_R_CHILD", str(kid))
    rengine.run(pc.demofile("json"), ["marginal"])
    _wait_for(kid)
    assert _gone(kid)


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_kill_all_is_never_sent_as_root_or_as_this_user() -> None:
    """kill(-1) as root would end every process of the machine, as this process's user every
    process of this server: refused before anything runs (and never as anyone but root)."""
    for uid in (0, os.getuid()):
        assert rengine._kill_all_of(rengine._RunUser("svr", uid, uid)) is False


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_two_names_of_one_user_are_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import pwd

    def getpwnam(name: str) -> object:
        if name not in ("svr", "svr2", "svr3"):
            raise KeyError(name)
        uid = 4243 if name == "svr3" else 4242
        return type("Entry", (), {"pw_uid": uid, "pw_gid": uid})()

    monkeypatch.setattr(pwd, "getpwnam", getpwnam)
    monkeypatch.setattr(rengine, "_is_root", lambda: True)
    monkeypatch.setattr(rengine, "_LINUX", True)
    monkeypatch.setattr(rengine, "_check_run_dir", lambda folder: None)
    two = rengine.Isolation(("svr", "svr2"), tmp_path)
    with pytest.raises(rengine.REngineUnavailable, match=r"'svr' and 'svr2' .* are one user"):
        rengine.check_isolation(two)
    assert rengine.run_user_count(two) == 1
    assert rengine.run_user_count(rengine.Isolation(("svr", "svr3", "nobody-here"))) == 3
    assert rengine.check_isolation(rengine.Isolation(("svr", "svr3"), tmp_path)).users


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_a_run_user_in_roots_group_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import pwd

    monkeypatch.setattr(
        pwd, "getpwnam", lambda name: type("Entry", (), {"pw_uid": 4242, "pw_gid": 0})()
    )
    with pytest.raises(rengine.REngineUnavailable, match="not in root's group"):
        rengine._run_user("svr")


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_a_held_run_user_is_taken_last(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(rengine, "_run_user", lambda name: rengine._RunUser(name, len(name), 1))
    monkeypatch.setattr(rengine, "_HELD", {"svr"})
    two = rengine.Isolation(("svr", "svr2"), tmp_path)
    with rengine._run_user_slot(two, None, None) as first:
        assert first is not None and first.name == "svr2"
        with rengine._run_user_slot(two, None, None) as second:  # the only one free
            assert second is not None and second.name == "svr"


def test_no_run_starts_while_its_run_user_has_a_process(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A run user a process of which could not be ended gets no run's folder (it would see
    the paper): the run is refused, and the user is held until it has no process."""
    runs = tmp_path / "runs"
    runs.mkdir()
    iso = rengine.Isolation(("svr",), runs)
    monkeypatch.setattr(rengine, "check_isolation", lambda iso_=None: iso)
    monkeypatch.setattr(rengine, "_run_user", lambda name: rengine._RunUser(name, 4242, 4242))
    monkeypatch.setattr(rengine, "_end_user", lambda user, within=0: False)
    with pytest.raises(rengine.REngineBusy, match="still has a process"):
        rengine.run(pc.demofile("json"), ["marginal"])
    assert {"svr"} == rengine._HELD
    assert [p.name for p in runs.iterdir()] == ["run-user-4242.lock"]  # no run folder
    with pytest.raises(rengine.REngineBusy):  # not kept as "R unavailable"
        rengine.info(refresh=True)
    monkeypatch.setattr(rengine, "_end_user", lambda user, within=0: True)
    ran: list[str] = []
    monkeypatch.setattr(rengine, "_run_in", lambda folder, request, **kw: ran.append("run") or b"")
    with pytest.raises(rengine.REngineError, match="could not be read"):
        rengine.run(pc.demofile("json"), ["marginal"])
    assert ran == ["run"] and not rengine._HELD


def test_a_starting_server_removes_the_run_folders_left_behind(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only those of the run users it holds: another server's may be its runs under way."""
    left = tmp_path / "metacheck-r-4242-abc123"
    (left / "paper").mkdir(parents=True)
    (left / "paper" / "paper.json").write_text("{}")
    (tmp_path / "metacheck-r-4242-file").write_text("not a run folder")
    (tmp_path / "metacheck-r-4243-def456").mkdir()  # a run of a server that holds svr2
    (tmp_path / "metacheck-r-ghi789").mkdir()  # not a run user's
    (tmp_path / "other").mkdir()
    monkeypatch.setattr(rengine, "isolation", lambda: rengine.Isolation(("svr", "svr2"), tmp_path))
    monkeypatch.setattr(rengine, "_is_root", lambda: True)
    monkeypatch.setattr(rengine, "_LINUX", True)
    monkeypatch.setattr(
        rengine, "_run_user", lambda name: rengine._RunUser(name, 4239 + len(name), 1)
    )
    monkeypatch.setattr(rengine, "_CLAIMED", {})
    assert rengine.remove_left_runs() == 0  # it holds none of them
    monkeypatch.setattr(rengine, "_CLAIMED", {4242: [-1, 1]})  # svr
    assert rengine.remove_left_runs() == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "metacheck-r-4242-file",
        "metacheck-r-4243-def456",
        "metacheck-r-ghi789",
        "other",
    ]
    # without run users the folder may be shared: nothing is removed
    (tmp_path / "metacheck-r-4242-xyz").mkdir()
    monkeypatch.setattr(rengine, "isolation", lambda: rengine.Isolation((), tmp_path))
    assert rengine.remove_left_runs() == 0 and (tmp_path / "metacheck-r-4242-xyz").exists()


def test_the_r_engine_command_names_the_commit(
    fake_r: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from metacheck import cli

    assert cli.cmd_r_engine(None) == 0  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert f"metacheck commit: {FAKE_COMMIT}" in out and "isolated: no" in out


def test_paper_file(tmp_path: Path) -> None:
    path = rengine.paper_file(pc.demopaper(), tmp_path)
    assert path.name == "paper.json"
    assert pc.read(path).info["title"].tolist() == pc.demopaper().info["title"].tolist()


# -- R metacheck itself --------------------------------------------------------------


@pytest.mark.r
def test_r_metacheck_on_the_demo_paper() -> None:
    if not rengine.available():
        pytest.skip("R with the metacheck R package is not available")
    from metacheck.report.report import render_module_outputs

    r_run = rengine.run(pc.demofile("json"), ["stat_check", "marginal", "no_such_module"])
    assert list(r_run.outputs)[-1] == "no_such_module"
    assert r_run.outputs["no_such_module"].traffic_light == "fail"
    marginal = r_run.outputs["marginal"]
    assert marginal.traffic_light == "yellow" and marginal.section == "results"
    assert any(isinstance(b, ReportTable) for b in marginal.report)
    page = render_module_outputs(r_run.outputs, pc.demopaper(), version="R test")
    assert "```{r}" not in page and "pytacheck-r-table" not in page
    assert "R test" in page


@pytest.mark.r
def test_r_reads_the_papers_pytacheck_writes(tmp_path: Path) -> None:
    if not rengine.available():
        pytest.skip("R with the metacheck R package is not available")
    r_run = rengine.run(rengine.paper_file(pc.demopaper(), tmp_path), ["marginal"])
    assert r_run.outputs["marginal"].traffic_light == "yellow"


# -- ending a run user's processes when the helper cannot -------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_kill_all_is_never_sent_as_this_process_s_own_user_even_as_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    monkeypatch.setattr(rengine, "_LINUX", True)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "getuid", lambda: 4242)  # root by its effective uid only
    ran: list[object] = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(os, "kill", lambda pid, sig: ran.append((pid, sig)))
    user = rengine._RunUser("svr", 4242, 4242)
    assert rengine._kill_all_of(user) is False
    rengine._stop_then_kill(user, time.monotonic() + 1)
    assert rengine._end_user(user, within=1) is False
    assert ran == []


def test_a_helper_that_never_starts_its_command_is_not_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    let_go = threading.Event()
    monkeypatch.setattr(rengine, "_may_end", lambda user: True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: let_go.wait(30))  # stopped pre-exec
    start = time.monotonic()
    try:
        assert rengine._kill_all_of(rengine._RunUser("svr", 4242, 4242), timeout=0.2) is False
    finally:
        let_go.set()
    assert time.monotonic() - start < 5


def _fake_processes(
    monkeypatch: pytest.MonkeyPatch,
    table: dict[int, str],
    after: Callable[[int, int], None] = lambda pid, sig: None,
) -> list[str]:
    """*table*, pid -> state, as the processes of one run user; the signals sent to them, as
    ``"STOP 11"``. SIGSTOP stops a process, SIGKILL ends it, and then *after(pid, signal)*
    lets the processes of the user answer (start one, resume one)."""
    import signal

    sent: list[str] = []

    def of_user(uid: int) -> list[int]:
        return sorted(table)

    def stat_fields(pid: int) -> list[str] | None:
        return None if pid not in table else [table[pid]] + ["0"] * 18 + [f"start{pid}"]

    def kill(pid: int, sig: int) -> None:
        sent.append(f"{signal.Signals(sig).name[3:]} {pid}")
        if sig == signal.SIGSTOP and pid in table:
            table[pid] = "T"
        elif sig == signal.SIGKILL:
            table.pop(pid, None)
        after(pid, sig)

    monkeypatch.setattr(rengine, "_of_user", of_user)
    monkeypatch.setattr(rengine, "_stat_fields", stat_fields)
    monkeypatch.setattr(os, "kill", kill)
    monkeypatch.setattr(rengine, "_may_end", lambda user: True)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    return sent


def _helper_stopped(times: int) -> tuple[Callable[..., bool], list[float]]:
    """A helper (:func:`rengine._kill_all_of`) that a process of the user stops *times* times
    (it does not end in time), then ends having sent kill(-1), which here reaches nothing: what
    it would have reached was ended from here; and the timeouts it was given."""
    tries: list[float] = []

    def helper(user: rengine._RunUser, timeout: float = 0) -> bool:
        tries.append(timeout)
        return len(tries) > times

    return helper, tries


def _stopped_before_killed(sent: list[str]) -> None:
    for line in sent:
        if line.startswith("KILL"):
            pid = line.split()[1]
            assert f"STOP {pid}" in sent[: sent.index(line)], sent


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP is a Unix signal")
def test_a_stopped_helper_hands_over_to_stopping_and_killing_from_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Process 11 starts process 12 as it is stopped (a fork that was under way): 12 is found,
    stopped and killed too, and each process is stopped before it is killed."""
    import signal

    table = {11: "R", 13: "S"}

    def fork_under_way(pid: int, sig: int) -> None:
        if pid == 11 and sig == signal.SIGSTOP and 12 not in table and "KILL 12" not in sent:
            table[12] = "R"

    sent = _fake_processes(monkeypatch, table, fork_under_way)
    helper, tries = _helper_stopped(1)
    monkeypatch.setattr(rengine, "_kill_all_of", helper)
    monkeypatch.setattr(rengine, "_FALLBACK_SECONDS", 0.2)
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=5)
    assert table == {}
    assert sorted(s for s in sent if s.startswith("KILL")) == ["KILL 11", "KILL 12", "KILL 13"]
    _stopped_before_killed(sent)
    assert len(tries) == 2  # the user counts as free only once the helper got through


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP is a Unix signal")
def test_processes_that_resume_each_other_are_ended_from_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Processes of the run user that resume each other by pid (SIGCONT), while one of them
    keeps the helper stopped: they are stopped one at a time, so a look never finds them all
    stopped; each pass kills every one it stopped, and a killed process cannot be resumed."""
    table = {21: "R", 22: "R", 23: "R"}

    def resume_each_other(_pid: int, _sig: int) -> None:
        if any(state == "R" for state in table.values()):
            for other, state in table.items():
                if state == "T":
                    table[other] = "R"

    sent = _fake_processes(monkeypatch, table, resume_each_other)
    helper, tries = _helper_stopped(1)
    monkeypatch.setattr(rengine, "_kill_all_of", helper)
    monkeypatch.setattr(rengine, "_FALLBACK_SECONDS", 0.2)
    start = time.monotonic()
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=3)
    assert table == {} and time.monotonic() - start < 2
    assert sorted(s for s in sent if s.startswith("KILL")) == ["KILL 21", "KILL 22", "KILL 23"]
    _stopped_before_killed(sent)
    assert len(tries) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP is a Unix signal")
def test_a_user_whose_helper_is_always_stopped_never_counts_as_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A process that keeps changing its pid is missed by every look at /proc, and when it also
    stops the helper, stopping and killing from here finds nothing: the user still has it, so
    it never counts as free (the next stranger's run would start beside it); only a helper that
    got through, and reached every process of the user at once, can show that none is left."""
    sent = _fake_processes(monkeypatch, {})  # every look finds nothing
    helper, tries = _helper_stopped(sys.maxsize)
    monkeypatch.setattr(rengine, "_kill_all_of", helper)
    monkeypatch.setattr(rengine, "_FALLBACK_SECONDS", 0.01)
    start = time.monotonic()
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=0.5) is False
    assert time.monotonic() - start >= 0.5
    assert len(tries) > 1 and sent == []  # the helper was tried again; nothing was found
    helper, tries = _helper_stopped(3)
    monkeypatch.setattr(rengine, "_kill_all_of", helper)
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=5) is True
    assert len(tries) == 4  # free once the helper got through, and not before


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_a_user_counts_as_free_only_once_a_look_after_the_helper_finds_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A process the helper's kill(-1) reached can take a while to go (one stuck in the kernel
    may still hold files of an earlier run's folder): the run user counts as free only once a
    look at /proc after a helper that got through finds none of its processes, and not at all
    while one is still there when the time is up."""
    looks: list[int] = []
    tries: list[float] = []
    stays = {"looks": 3}

    def of_user(uid: int) -> list[int]:
        looks.append(uid)
        return [61] if len(looks) <= stays["looks"] else []

    def helper(user: rengine._RunUser, timeout: float = 0) -> bool:
        tries.append(timeout)
        return True  # it got through every time

    monkeypatch.setattr(rengine, "_may_end", lambda user: True)
    monkeypatch.setattr(rengine, "_of_user", of_user)
    monkeypatch.setattr(rengine, "_kill_all_of", helper)
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=5) is True
    assert len(looks) == 4 and len(tries) == 4  # free at the first look that found none
    looks.clear()
    tries.clear()
    stays["looks"] = sys.maxsize
    start = time.monotonic()
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=0.3) is False
    assert time.monotonic() - start >= 0.3 and len(tries) > 1 and len(looks) == len(tries)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP is a Unix signal")
def test_a_helper_that_fails_at_once_is_tried_again_only_after_a_moment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A helper that fails at once (a setpriv that refuses its options) is not started again
    and again (each try logs an error): stopping and killing from here takes its whole moment
    between two tries, also when it finds nothing."""
    _fake_processes(monkeypatch, {})
    helper, tries = _helper_stopped(sys.maxsize)
    monkeypatch.setattr(rengine, "_kill_all_of", helper)
    monkeypatch.setattr(rengine, "_FALLBACK_SECONDS", 0.1)
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=0.5) is False
    assert 2 <= len(tries) <= 7, len(tries)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP is a Unix signal")
def test_the_helper_is_tried_again_after_stopping_and_killing_from_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A process that keeps changing its pid (each one killed has started the next) outruns
    stopping and killing one pid at a time: the helper, which signals every process of the
    user at once, is tried again after a moment, and ends it."""
    import signal

    table = {31: "R"}

    def next_pid(pid: int, sig: int) -> None:
        if sig == signal.SIGKILL and not table:
            table[pid + 1] = "R"

    sent = _fake_processes(monkeypatch, table, next_pid)
    tries: list[float] = []

    def helper(user: rengine._RunUser, timeout: float = 0) -> bool:
        tries.append(timeout)
        if len(tries) == 1:
            return False  # stopped by a process of the user
        table.clear()
        return True

    monkeypatch.setattr(rengine, "_kill_all_of", helper)
    monkeypatch.setattr(rengine, "_FALLBACK_SECONDS", 0.05)
    start = time.monotonic()
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=8)
    assert time.monotonic() - start < 4
    assert tries == [rengine._HELPER_SECONDS, rengine._HELPER_RETRY_SECONDS]
    assert any(s.startswith("KILL") for s in sent)  # the fallback ran in between


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP is a Unix signal")
def test_stopping_and_killing_from_here_signals_only_a_process_whose_start_it_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A process listed as the run user's that is gone when its start is read may have left its
    pid to a newer process, of anyone: it gets no signal."""
    looks: list[int] = []
    sent: list[str] = []

    def of_user(uid: int) -> list[int]:
        looks.append(uid)
        return [41] if len(looks) == 1 else []  # it ended between two reads of /proc

    monkeypatch.setattr(rengine, "_of_user", of_user)
    monkeypatch.setattr(rengine, "_stat_fields", lambda pid: None)
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append(f"{sig} {pid}"))
    monkeypatch.setattr(rengine, "_may_end", lambda user: True)
    rengine._stop_then_kill(rengine._RunUser("svr", 4242, 4242), time.monotonic() + 0.2)
    assert sent == []


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
@pytest.mark.parametrize("setpriv", ["/usr/bin/setpriv", None])
def test_the_helper_drops_to_the_run_user_in_a_group_of_its_own_only_once_it_runs(
    monkeypatch: pytest.MonkeyPatch, setpriv: str | None
) -> None:
    """With setpriv the helper starts as root and drops to the run user only once it runs, so
    it never holds this process's descriptors (a run user's lock) as a process the run user
    could stop; without it, Python drops to the user in the child. Either way it takes the run
    user's uid (its kill(-1) reaches the processes of that uid) but neither the run user's group
    nor root's: a process of the run user could otherwise trace it and change what it does."""
    import shutil
    import subprocess

    ran: list[tuple[list[str], dict]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        ran.append((command, kwargs))
        return subprocess.CompletedProcess(command, 10)

    monkeypatch.setattr(rengine, "_may_end", lambda user: True)
    monkeypatch.setattr(shutil, "which", lambda name, path=None: setpriv)
    monkeypatch.setattr(subprocess, "run", run)
    user = rengine._RunUser("svr", 4242, 4243)
    assert rengine._kill_all_of(user, timeout=1) is True
    [(command, kwargs)] = ran
    assert rengine._HELPER_GID == 65534 and rengine._HELPER_GID not in (user.gid, 0)
    if setpriv:
        assert command == [
            "/usr/bin/setpriv",
            "--reuid=4242",
            "--regid=65534",
            "--clear-groups",
            "--",
            "/bin/sh",
            "-c",
            "kill -s KILL -- -1; exit $((10 + $?))",
        ]
        assert not {"user", "group", "extra_groups"} & set(kwargs)
    else:
        assert command == ["/bin/sh", "-c", "kill -s KILL -- -1; exit $((10 + $?))"]
        assert (kwargs["user"], kwargs["group"], kwargs["extra_groups"]) == (4242, 65534, [])


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
@pytest.mark.parametrize(
    ("status", "ran"),
    [
        (10, True),
        (11, True),
        (0, False),
        (1, False),
        (2, False),
        (12, False),
        (127, False),
        (-9, False),
    ],
)
def test_only_a_helper_that_says_kill_ran_has_signalled_the_run_user(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int, ran: bool
) -> None:
    """kill finding nothing to signal exits 1, and so does a setpriv that refuses an option
    before it runs anything: the helper exits with 10 plus kill's status, so only 10 and 11 say
    that kill ran; any other status is a helper that failed."""
    import shutil
    import subprocess

    monkeypatch.setattr(rengine, "_may_end", lambda user: True)
    monkeypatch.setattr(shutil, "which", lambda name, path=None: "/usr/bin/setpriv")
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kw: subprocess.CompletedProcess(command, status)
    )
    with caplog.at_level("ERROR", logger="pytacheck.rengine"):
        assert rengine._kill_all_of(rengine._RunUser("svr", 4242, 4242), timeout=1) is ran
    failed = f"the helper /usr/bin/setpriv exited with status {status} before kill ran"
    assert (failed in caplog.text) is not ran


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP is a Unix signal")
@pytest.mark.parametrize("seen", [True, False], ids=["a process a look finds", "none found"])
def test_a_helper_that_fails_before_kill_runs_hands_over_to_stopping_and_killing_from_here(
    monkeypatch: pytest.MonkeyPatch, seen: bool
) -> None:
    """A setpriv that refuses its options exits 1 before kill runs: the processes of the user
    are then stopped and killed from here, and the user never counts as free, also when no look
    finds a process (one that keeps changing its pid is missed by every look)."""
    import shutil
    import subprocess

    table = {51: "S"} if seen else {}
    sent = _fake_processes(monkeypatch, table)
    monkeypatch.setattr(shutil, "which", lambda name, path=None: "/usr/bin/setpriv")
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kw: subprocess.CompletedProcess(command, 1)
    )
    monkeypatch.setattr(rengine, "_FALLBACK_SECONDS", 0.01)
    assert rengine._end_user(rengine._RunUser("svr", 4242, 4242), within=0.3) is False
    assert table == {}
    assert sent == (["STOP 51", "KILL 51"] if seen else [])


def test_a_helper_that_cannot_be_started_hands_over_to_stopping_and_killing_from_here(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import subprocess

    def cannot(*_args: object, **_kwargs: object) -> None:
        raise OSError("no /bin/sh")

    monkeypatch.setattr(rengine, "_may_end", lambda user: True)
    monkeypatch.setattr(subprocess, "run", cannot)
    with caplog.at_level("ERROR", logger="pytacheck.rengine"):
        assert rengine._kill_all_of(rengine._RunUser("svr", 4242, 4242), timeout=1) is False
    assert "Cannot signal the processes of the run user svr at once: no /bin/sh" in caplog.text


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_result_that_names_another_user_than_the_run_user_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """R's result names the user R ran as, which run.R checks first: one that names another
    user (a wrapper that did not drop, and an R that did not check) is not R's run."""
    as_root_with(monkeypatch, tmp_path, "svr")
    monkeypatch.setattr(rengine, "_end_user", lambda user, within=0: True)
    intruder = _AS_SVR.replace(b'"svr"', b'"root"')
    monkeypatch.setattr(rengine, "_run_in", lambda folder, request, **kw: intruder)
    with pytest.raises(rengine.REngineUnavailable, match="R did not run as the run user 'svr'"):
        rengine._call({"info": True}, exe="/usr/bin/Rscript-of-the-test")
    monkeypatch.setattr(rengine, "_run_in", lambda folder, request, **kw: _AS_SVR)
    assert rengine._call({"info": True}, exe="/usr/bin/Rscript-of-the-test") == {
        "effective_user": "svr"
    }


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_r_is_told_the_run_users_uid_and_gid(
    fake_r: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """run.R refuses to run unless its user and group ids are the run user's (and none of its
    groups is root's): the request names them."""
    monkeypatch.setattr(rengine._Folder, "hand_over", lambda self, user: None)
    monkeypatch.setattr(rengine, "_end_user", lambda user, within=0: True)
    folder = rengine._Folder(tmp_path, rengine._RunUser("svr", 4242, 4243))
    try:
        with pytest.raises(rengine.REngineError):  # the stand-in is not the run user
            rengine._run_in(
                folder,
                {"info": True},
                exe=str(fake_r),
                timeout=30,
                stop=None,
                paper=None,
                prepare_repository=None,
                user=rengine._RunUser("svr", 4242, 4243),
            )
        request = json.loads((folder.path / "request.json").read_text())
    finally:
        folder.remove()
    assert request == {"info": True, "run_user": "svr", "run_uid": 4242, "run_gid": 4243}


def test_the_sweep_counts_the_processes_it_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    left = {"svr": [7, 8, 9], "svr2": [5, 6]}
    monkeypatch.setattr(rengine, "isolation", lambda: rengine.Isolation(("svr", "svr2"), None))
    monkeypatch.setattr(rengine, "_is_root", lambda: True)
    monkeypatch.setattr(rengine, "_LINUX", True)
    monkeypatch.setattr(rengine, "_run_user", lambda name: rengine._RunUser(name, len(name), 1))
    monkeypatch.setattr(rengine, "_of_user", lambda uid: left["svr" if uid == 3 else "svr2"])

    def end(user: rengine._RunUser, within: float = 0) -> bool:
        if user.name == "svr":
            left["svr"] = []
            return True
        left["svr2"] = [6]  # one of them could not be ended
        return False

    monkeypatch.setattr(rengine, "_end_user", end)
    monkeypatch.setattr(rengine, "_HELD", set())
    monkeypatch.setattr(rengine, "_CLAIMED", {3: [-1, 1], 4: [-1, 1]})  # it holds both
    assert rengine.sweep_run_users() == 4
    assert {"svr2"} == rengine._HELD


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (
            rengine.REngineTimeout("The R run took longer than 60 seconds"),
            "R did not answer its version check within 60 seconds",
        ),
        (
            rengine._NotEnded("A process the R run started could not be ended"),
            "R left a process that could not be ended when its version was checked",
        ),
    ],
)
def test_a_version_check_r_did_not_answer_is_kept_only_for_a_moment(
    monkeypatch: pytest.MonkeyPatch, failure: rengine.REngineError, said: str
) -> None:
    """R unavailable, as a failure of R is, but kept only for a moment (R may only have been
    slow), so that an R that hangs is not started again by every caller meanwhile."""
    exe = "/usr/bin/Rscript-of-the-test"
    monkeypatch.setattr(rengine, "rscript", lambda: exe)
    monkeypatch.setattr(rengine, "check_isolation", lambda iso=None: rengine.Isolation((), None))
    monkeypatch.setattr(rengine, "_INFO", {})
    monkeypatch.setattr(rengine, "INFO_TIMEOUT", 60.0)
    asked: list[dict] = []

    def fail(request: dict, **_kwargs: object) -> dict:
        asked.append(request)
        raise failure

    monkeypatch.setattr(rengine, "_call", fail)
    for _ in range(2):  # the second is the kept answer: R is not started again
        with pytest.raises(rengine.REngineUnavailable, match=said) as caught:
            rengine.info()
        assert "asked again after 60 seconds" in str(caught.value)
        with pytest.raises(rengine.REngineUnavailable, match=said):
            rengine.known_info()
    assert len(asked) == 1
    with pytest.raises(rengine.REngineUnavailable, match=said):
        rengine.info(refresh=True)  # asks again at once
    assert len(asked) == 2
    rengine._INFO[exe].until = time.monotonic() - 1  # type: ignore[union-attr]  # a minute later
    assert rengine.known_info() is None  # R has to be asked again
    with pytest.raises(rengine.REngineUnavailable, match=said):
        rengine.info()
    assert len(asked) == 3
    # a good answer replaces it
    monkeypatch.setattr(rengine, "_call", lambda request, **kw: {"r_version": "4.5.3"})
    assert rengine.info(refresh=True).r_version == "4.5.3"
    assert rengine.known_info() is not None


def test_the_result_r_writes_is_read_up_to_16_mib() -> None:
    assert rengine.RESULT_MAX_BYTES == 16 * 1024 * 1024


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
@pytest.mark.parametrize(
    ("name", "uid", "gid"),
    [
        ("nobody", 4242, 4242),
        ("shared", 65534, 65534),
        ("shared", 65534, 4242),
        ("shared", 4242, 65534),
    ],
    ids=["by name", "its uid and group", "its uid", "its group"],
)
def test_the_system_s_shared_user_is_refused(
    monkeypatch: pytest.MonkeyPatch, name: str, uid: int, gid: int
) -> None:
    import pwd

    monkeypatch.setattr(
        pwd, "getpwnam", lambda _name: type("Entry", (), {"pw_uid": uid, "pw_gid": gid})()
    )
    with pytest.raises(rengine.REngineUnavailable, match="shared user"):
        rengine._run_user(name)


@pytest.mark.skipif(sys.platform == "win32", reason="run users are Unix users")
def test_a_run_user_in_the_helper_s_group_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The helper that ends a run user's processes runs in the group 65534, so that none of them
    can trace it: a run user listed in that group (which it could take as its own, with newgrp)
    is refused; one in other groups is taken."""
    import pwd

    monkeypatch.setattr(
        pwd, "getpwnam", lambda _name: type("Entry", (), {"pw_uid": 4242, "pw_gid": 4242})()
    )
    monkeypatch.setattr(os, "getgrouplist", lambda _name, gid: [gid, 27, 65534])
    with pytest.raises(rengine.REngineUnavailable, match="in the group 65534"):
        rengine._run_user("svr")
    monkeypatch.setattr(os, "getgrouplist", lambda _name, gid: [gid, 27])
    assert rengine._run_user("svr") == rengine._RunUser("svr", 4242, 4242)


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
@pytest.mark.parametrize(
    ("mode", "owner", "refused"),
    [
        (0o40755, 0, False),
        (0o41777, 0, False),  # sticky, as /tmp: no one moves what is not theirs
        (0o40777, 0, True),
        (0o40775, 0, True),
        (0o40755, 4243, True),  # another user's folder
    ],
)
def test_the_folders_on_the_way_to_the_run_folder_belong_to_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: int, owner: int, refused: bool
) -> None:
    runs = tmp_path / "runs"
    real_stat = os.stat

    def stat_of(path: object, *args: object, **kwargs: object) -> os.stat_result:
        found = real_stat(path, *args, **kwargs)  # type: ignore[arg-type]
        if Path(str(path)) == runs:
            return found
        # every folder on the way open to others and root's, but the one under test
        if Path(str(path)) == tmp_path:
            return os.stat_result((mode, *found[1:4], owner, *found[5:]))
        return os.stat_result((0o40755, *found[1:4], 0, *found[5:]))

    monkeypatch.setattr(os, "stat", stat_of)
    if refused:
        with pytest.raises(rengine.REngineUnavailable, match="another user may change"):
            rengine._check_run_dir(runs)
    else:
        rengine._check_run_dir(runs)


# -- a run user belongs to one process at a time (a lock in the run folder) -------------------


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_second_server_neither_sweeps_nor_runs_as_the_first_servers_run_users(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Two servers, two processes, one run folder: the second skips the run user the first
    holds (and says so), its sweeps and clean-up leave that user alone, and its runs run only
    as the run user it holds."""
    first = Holder(tmp_path, "svr")
    try:
        assert first.held == ["svr"]
        as_root_with(monkeypatch, tmp_path, "svr,svr2")
        swept: list[str] = []
        monkeypatch.setattr(
            rengine, "_end_user", lambda user, within=0: not swept.append(user.name)
        )
        monkeypatch.setattr(rengine, "_of_user", lambda uid: [])
        for uid in (4242, 4243):
            (tmp_path / f"metacheck-r-{uid}-left").mkdir()
        with caplog.at_level("ERROR", logger="pytacheck.rengine"):
            assert rengine.claim_run_users() == ("svr2",)
        assert (
            f"The run user svr (METACHECK_R_RUN_USER) is held by another process (taken by pid "
            f"{first.proc.pid}): this server does not run R as it, nor end its processes"
        ) in caplog.text
        rengine.sweep_run_users()
        assert swept == ["svr2"]
        assert rengine.remove_left_runs() == 1
        assert (tmp_path / "metacheck-r-4242-left").exists()  # may be a run of the first's
        iso = rengine.check_isolation()
        with rengine._run_user_slot(iso, None, None) as user:
            assert user is not None and user.name == "svr2"
            # svr is free, but not this server's: a second run waits for svr2
            with pytest.raises(rengine.REngineBusy), rengine._run_user_slot(iso, 0.3, None):
                pass
        rengine.shutdown(wait=0)  # a server that stops
        rengine.allow_runs()
        assert swept == ["svr2", "svr2"]
        rengine.release_run_users()
    finally:
        first.end()
    # the first server has ended (its lock went with it): the next one holds both
    swept.clear()
    assert rengine.claim_run_users() == ("svr", "svr2")
    rengine.sweep_run_users()
    assert swept == ["svr", "svr2"]
    rengine.release_run_users()
    assert rengine._CLAIMED == {} and rengine._SERVERS == []


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_server_that_holds_no_run_user_cannot_run_r(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    first = Holder(tmp_path, "svr")
    try:
        as_root_with(monkeypatch, tmp_path, "svr")
        monkeypatch.setattr(rengine, "rscript", lambda: "/usr/bin/Rscript-of-the-test")
        monkeypatch.setattr(rengine, "_INFO", {})
        with caplog.at_level("ERROR", logger="pytacheck.rengine"):
            assert rengine.claim_run_users() == ()
        assert "This server holds none of its run users (METACHECK_R_RUN_USER)" in caplog.text
        with pytest.raises(rengine.REngineUnavailable, match="holds none of its run users"):
            rengine.check_isolation()
        with pytest.raises(rengine.REngineUnavailable, match="holds none of its run users"):
            rengine.info()
        assert rengine._INFO == {}  # not kept: the other server may stop
        rengine.release_run_users()
        # not a server: a run takes a run user for itself, and none is free
        with pytest.raises(rengine.REngineUnavailable, match="Another process holds every run"):
            rengine.info()
        assert rengine._INFO == {}
    finally:
        first.end()


#: R's result for a run as svr that names its user (as run.R writes it)
_AS_SVR = b'{"t": "list", "names": ["effective_user"], "v": [{"t": "chr", "v": ["svr"]}]}'


def _lock_taken(runs: Path, uid: int = 4242) -> bool:
    """Whether another holder of the run user's lock (another open file, as another process
    would have) is refused."""
    import fcntl

    fd = os.open(runs / f"run-user-{uid}.lock", os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_server_takes_a_run_user_once_the_process_that_held_it_has_let_go(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A run user another process held when the server started (a server still stopping, a
    run outside a server) is taken once that process has let go of it, at most every few
    seconds: the server then runs R as it, removes the run folders the other process left of
    it (only those) before its first run, and keeps it until it stops."""
    first = Holder(tmp_path, "svr")
    as_root_with(monkeypatch, tmp_path, "svr")
    try:
        assert rengine.claim_run_users() == ()
        with pytest.raises(rengine.REngineUnavailable, match="holds none of its run users"):
            rengine.check_isolation()
    finally:
        first.end()
    # tried a moment ago: not again yet
    with pytest.raises(rengine.REngineUnavailable, match="holds none of its run users"):
        rengine.check_isolation()
    left = tmp_path / "metacheck-r-4242-left"
    left.mkdir()
    other = tmp_path / "metacheck-r-4243-a-run-under-way"
    other.mkdir()
    monkeypatch.setattr(rengine, "_RECLAIM_SECONDS", 0.0)
    with caplog.at_level("WARNING", logger="pytacheck.rengine"):
        rengine.check_isolation()
    assert "The run user svr (METACHECK_R_RUN_USER) is free now" in caplog.text
    assert _lock_taken(tmp_path) and left.exists()
    monkeypatch.setattr(rengine, "_end_user", lambda user, within=0: True)
    seen: list[list[str]] = []

    def run_in(folder: rengine._Folder, request: dict, **kw: object) -> bytes:
        seen.append(sorted(p.name for p in tmp_path.iterdir() if p != folder.path))
        return _AS_SVR

    monkeypatch.setattr(rengine, "_run_in", run_in)
    rengine._call({"info": True}, exe="/usr/bin/Rscript-of-the-test")
    rengine._call({"info": True}, exe="/usr/bin/Rscript-of-the-test")
    # what the other process left of svr went before the first run; another user's run stays
    assert seen == [["metacheck-r-4243-a-run-under-way", "run-user-4242.lock"]] * 2
    assert _lock_taken(tmp_path)  # the server's until it stops
    rengine.release_run_users()
    assert not _lock_taken(tmp_path) and rengine._CLAIMED == {} and rengine._SERVERS == []


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_server_runs_more_runs_at_a_time_once_a_run_user_is_free(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two run users, one held by another process when the server started: once that process
    has let go of it, a second run at a time takes it instead of waiting."""
    first = Holder(tmp_path, "svr")
    as_root_with(monkeypatch, tmp_path, "svr,svr2")
    try:
        assert rengine.claim_run_users() == ("svr2",)
    finally:
        first.end()
    monkeypatch.setattr(rengine, "_RECLAIM_SECONDS", 0.0)
    iso = rengine.check_isolation()
    with rengine._run_user_slot(iso, None, None) as a, rengine._run_user_slot(iso, 0.3, None) as b:
        assert {a.name, b.name} == {"svr", "svr2"}  # type: ignore[union-attr]
    rengine.release_run_users()
    assert rengine._CLAIMED == {}


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_server_runs_r_only_as_the_run_users_it_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A run user another process held when the server started, and has let go of since, is
    not taken for a single run: the server takes it for itself at its next try (which also
    removes what the other process left), and runs R only as the run users it holds."""
    first = Holder(tmp_path, "svr")
    as_root_with(monkeypatch, tmp_path, "svr,svr2")
    try:
        assert rengine.claim_run_users() == ("svr2",)
    finally:
        first.end()
    monkeypatch.setattr(rengine, "_RECLAIM_SECONDS", 3600.0)
    rengine._TRIED[4242] = time.monotonic()  # tried a moment ago, while it was still held
    iso = rengine.check_isolation()
    with rengine._run_user_slot(iso, None, None) as user:
        assert user is not None and user.name == "svr2"
        with pytest.raises(rengine.REngineBusy), rengine._run_user_slot(iso, 0.3, None):
            pass
        assert not _lock_taken(tmp_path) and 4242 not in rengine._CLAIMED
    rengine.release_run_users()
    assert rengine._CLAIMED == {}


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_run_outside_a_server_holds_its_run_user_while_it_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    as_root_with(monkeypatch, tmp_path, "svr")
    iso = rengine.check_isolation()
    with rengine._run_user_slot(iso, None, None) as user:
        assert user is not None and user.name == "svr"
        assert _lock_taken(tmp_path)
        assert (tmp_path / "run-user-4242.lock").read_text() == f"{os.getpid()}\n"
    assert not _lock_taken(tmp_path) and rengine._CLAIMED == {}
    # a server's run users stay held after its runs, until it stops
    assert rengine.claim_run_users() == ("svr",)
    with rengine._run_user_slot(iso, None, None):
        pass
    assert _lock_taken(tmp_path)
    rengine.release_run_users()
    assert not _lock_taken(tmp_path) and rengine._CLAIMED == {}


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_child_forked_by_a_server_does_not_keep_its_run_users(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A child forked (not exec'd) has copies of the server's open files: it closes those of
    the locks, so that it does not keep them from the next server once the server has ended."""
    first = Holder(tmp_path, "svr", "fork")
    try:
        assert first.held == ["svr"] and first.child > 0
        first.end()  # the server ends; its forked child still runs
        assert rengine._stat_fields(first.child) is not None
        as_root_with(monkeypatch, tmp_path, "svr")
        assert rengine.claim_run_users() == ("svr",)
        rengine.release_run_users()
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(first.child, 9)


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_lock_others_could_open_is_made_private_and_taken_only_later(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A lock file others may read (made by hand, say): a process of the run user could have
    opened it and hold the lock through it, so it is made private, and taken at a later try."""
    as_root_with(monkeypatch, tmp_path, "svr")
    lock = tmp_path / "run-user-4242.lock"
    lock.write_text("")
    lock.chmod(0o644)
    with caplog.at_level("ERROR", logger="pytacheck.rengine"):
        assert rengine.claim_run_users() == ()
    assert "could be opened by other users (mode 0644)" in caplog.text
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    rengine.release_run_users()
    assert rengine.claim_run_users() == ("svr",)
    rengine.release_run_users()


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
@pytest.mark.parametrize("lock", ["another user's", "a pipe"])
def test_a_lock_that_is_not_a_plain_file_of_this_servers_user_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, lock: str
) -> None:
    as_root_with(monkeypatch, tmp_path, "svr")
    path = tmp_path / "run-user-4242.lock"
    if lock == "a pipe":
        os.mkfifo(path, 0o600)
    else:
        path.write_text("")
        path.chmod(0o600)
        me = os.geteuid()
        monkeypatch.setattr(os, "geteuid", lambda: me + 1)  # the file is not this user's
    with caplog.at_level("ERROR", logger="pytacheck.rengine"):
        assert rengine.claim_run_users() == ()
    assert "is not a plain file of this server's user" in caplog.text
    rengine.release_run_users()


@pytest.mark.skipif(not LINUX, reason="isolation is Linux only")
def test_a_lock_that_is_not_a_plain_file_is_not_followed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    as_root_with(monkeypatch, tmp_path, "svr")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("")
    (tmp_path / "run-user-4242.lock").symlink_to(elsewhere)
    with caplog.at_level("ERROR", logger="pytacheck.rengine"):
        assert rengine.claim_run_users() == ()
    assert "Cannot open the lock of the run user svr" in caplog.text
    assert elsewhere.read_text() == ""
    rengine.release_run_users()
