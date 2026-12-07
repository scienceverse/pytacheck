"""The R engine: R metacheck's checks in an Rscript subprocess, decoded into ModuleOutputs.

Most tests use the stand-in Rscript of conftest.py; those marked ``r`` run R metacheck itself
and are skipped where R cannot run it.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck import rengine
from metacheck.module import ModuleOutput
from metacheck.rengine._decode import decode, module_output
from metacheck.report.blocks import ReportTable
from tests.rengine._fake import FAKE_COMMIT, SECRET

ROOT = Path(__file__).resolve().parents[2]
LINUX = sys.platform.startswith("linux")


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
    # a zombie is gone too: it was reaped by nobody only because it is not our child
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().split()[2] == "Z"


def test_a_run_ends_at_its_time_limit(fake_r: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_R_MODE", "hang")
    start = time.monotonic()
    with pytest.raises(rengine.REngineTimeout):
        rengine.run(pc.demofile("json"), ["marginal"], timeout=1)
    assert time.monotonic() - start < 10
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
    # R reads a copy of the paper, under its own name
    assert Path(got["request"]["paper"]).resolve() == folder / "to_err_is_human.json"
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
    # without a run user R gets this environment, as before (R reads the same keys)
    assert "GITHUB_TOKEN" in rengine._run_env(None, Path("/runs/x/tmp"), "abc")


def test_two_runs_never_share_a_run_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rengine, "_run_user", lambda name: rengine._RunUser(name, 4242, 4242))
    one = rengine.Isolation(("svr",), None)
    with rengine._run_user_slot(one, None, None) as user:
        assert user is not None and user.name == "svr"
        with pytest.raises(rengine.REngineBusy), rengine._run_user_slot(one, 0.3, None):
            pass
    two = rengine.Isolation(("svr", "svr2"), None)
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
    assert marginal.traffic_light == "red" and marginal.section == "results"
    assert any(isinstance(b, ReportTable) for b in marginal.report)
    page = render_module_outputs(r_run.outputs, pc.demopaper(), version="R test")
    assert "```{r}" not in page and "pytacheck-r-table" not in page
    assert "R test" in page


@pytest.mark.r
def test_r_reads_the_papers_pytacheck_writes(tmp_path: Path) -> None:
    if not rengine.available():
        pytest.skip("R with the metacheck R package is not available")
    r_run = rengine.run(rengine.paper_file(pc.demopaper(), tmp_path), ["marginal"])
    assert r_run.outputs["marginal"].traffic_light == "red"
