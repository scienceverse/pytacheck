"""A stand-in ``Rscript`` for the R engine's tests: it answers as ``run.R`` would.

It reads the request ``run.R`` gets and writes a canonical result. ``FAKE_R_MODE`` says
how: ``ok`` (each module a module output whose report holds one table marker), ``error``
(the result says the paper could not be read), ``crash`` (exit without a result, a message
on stderr), ``hang`` (never ends; the version check still answers), ``orphan`` (starts a child in a session of its own and
leaves it behind), ``slow`` (``ok`` after ``FAKE_R_SLEEP`` seconds, noting its start and
end in ``FAKE_R_LOG``; ``hang`` notes its start there too), or one of the hostile ones: ``symlink`` and ``hardlink`` (the
result is a link to ``FAKE_R_SECRET``), ``fifo`` (the result is a named pipe) and
``plant`` (an ``err.txt`` link to the secret, a message on stderr, no result), ``loud`` (64 MiB on
stderr, then ``the end of R's errors``, no result) and ``scrubbed`` (``ok``, leaving ``sleep`` in
R's own process group with an environment of its own, its pid in ``FAKE_R_CHILD``).

With ``FAKE_R_CHILD`` set, ``hang`` and ``orphan`` start ``sleep`` in a session of its own
(as processx does) and write its pid there. ``FAKE_R_SEEN`` gets what the run saw: its request,
folder, ``TMPDIR`` and the variables of its environment. ``FAKE_R_METACHECK_VERSION`` is the
version it names (default 9.9.9).
"""

from __future__ import annotations

import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.rengine._fake import SECRET

FAKE = textwrap.dedent(
    """
    import json, os, subprocess, sys, time

    request, result = sys.argv[-2], sys.argv[-1]
    mode = os.environ.get("FAKE_R_MODE", "ok")
    ask = json.load(open(request, encoding="utf-8"))
    if os.environ.get("FAKE_R_SEEN") and not ask.get("info"):
        with open(os.environ["FAKE_R_SEEN"], "w") as fh:
            json.dump({"request": ask, "cwd": os.getcwd(), "tmpdir": os.environ.get("TMPDIR"),
                       "env": sorted(os.environ)}, fh)
    if ask.get("info") and mode in ("hang", "slow", "orphan"):
        mode = "ok"  # the version check answers; the run is what hangs, sleeps or leaves a child

    def child():
        if os.environ.get("FAKE_R_CHILD"):
            kid = subprocess.Popen(["sleep", "120"], start_new_session=True)
            with open(os.environ["FAKE_R_CHILD"], "w") as fh:
                fh.write(str(kid.pid))

    if mode == "crash":
        sys.stderr.write("Error in library(metacheck): there is no package called 'metacheck'\\n")
        sys.exit(1)
    if mode == "hang":
        if os.environ.get("FAKE_R_LOG"):
            with open(os.environ["FAKE_R_LOG"], "a") as fh:
                fh.write("start\\n")
        child()
        with open(os.environ["FAKE_R_PIDFILE"], "w") as fh:
            fh.write(str(os.getpid()))
        time.sleep(120)
    if mode in ("symlink", "hardlink", "fifo"):
        if mode == "symlink":
            os.symlink(os.environ["FAKE_R_SECRET"], result)
        elif mode == "hardlink":
            os.link(os.environ["FAKE_R_SECRET"], result)
        else:
            os.mkfifo(result)
        sys.exit(0)
    if mode == "plant":
        os.symlink(os.environ["FAKE_R_SECRET"], "err.txt")
        sys.stderr.write("R said no\\n")
        sys.exit(1)
    if mode == "loud":
        block = b"x" * (1 << 20)
        for _ in range(64):
            sys.stderr.buffer.write(block)
        sys.stderr.buffer.write(b"\\nthe end of R's errors\\n")
        sys.exit(1)
    if mode == "scrubbed":  # no mark in its environment, no session of its own
        kid = subprocess.Popen(["sleep", "120"], env={"PATH": "/usr/bin:/bin"})
        with open(os.environ["FAKE_R_CHILD"], "w") as fh:
            fh.write(str(kid.pid))
    if mode == "orphan":
        child()
    if mode == "slow":
        with open(os.environ["FAKE_R_LOG"], "a") as fh:
            fh.write("start\\n")
        time.sleep(float(os.environ.get("FAKE_R_SLEEP", "2")))
        with open(os.environ["FAKE_R_LOG"], "a") as fh:
            fh.write("end\\n")

    def chr(*v):
        return {"t": "chr", "v": list(v)}

    names = ["metacheck_version", "metacheck_commit", "r_version"]
    values = [chr(os.environ.get("FAKE_R_METACHECK_VERSION", "9.9.9")), chr("c0ffee" * 6 + "abcd"),
              chr("4.5.3")]
    if mode == "error":
        names.append("error")
        values.append(chr("cannot open file 'paper.json'"))
    elif ask.get("info"):
        names.append("modules")
        values.append(chr("marginal", "stat_check", "data_check"))
    else:
        outputs = []
        modules = ask.get("modules") or []
        label = (
            ask["repository"]
            if ask.get("mode") == "repository"
            else os.path.basename(ask["paper"])
        )
        for module in modules:
            outputs.append({
                "t": "module_output",
                "names": ["module", "title", "section", "table", "report", "traffic_light",
                          "summary_text", "na_replace"],
                "v": [chr(module), chr(module.title()), chr("results"),
                      {"t": "df", "nrow": 2, "names": ["text", "p"],
                       "v": [chr("a", None), {"t": "dbl", "v": [0.04, "NaN"]}]},
                      chr("Found 2.\\n<!-- pytacheck-r-table 1 -->\\nThe end."),
                      chr("yellow"), chr(f"{module} ran on " + label),
                      {"t": "lgl", "v": [None]}],
            })
        names += ["outputs", "tables"]
        values += [
            {"t": "list", "names": list(modules), "v": outputs},
            {"t": "list", "names": None, "v": [{
                "t": "list", "names": ["table", "colwidths", "maxrows", "escape", "column"],
                "v": [{"t": "df", "nrow": 1, "names": ["x"], "v": [chr("cell")]}, chr("auto"),
                      {"t": "dbl", "v": [2]}, {"t": "lgl", "v": [False]}, chr("body")],
            }]},
        ]
        if ask.get("report_style") == "checklist":
            cmode = os.environ.get("FAKE_R_CHECKLIST_MODE", "ok")
            if cmode == "ok":
                names += ["report_html", "report_seconds"]
                values += [
                    chr(
                        "<!DOCTYPE html><html><head><title>MetaCheck Report</title></head>"
                        f"<body><main class=\\"mc-main\\">Checklist for {label}</main></body></html>"
                    ),
                    {"t": "dbl", "v": [0.125]},
                ]
            elif cmode == "empty":
                names += ["report_html", "report_seconds"]
                values += [chr(""), {"t": "dbl", "v": [0.05]}]
            elif cmode == "oversize":
                cap = int(ask.get("checklist_max_bytes") or 1024)
                names += ["report_html", "report_seconds"]
                values += [
                    chr("<html><body>" + ("x" * (cap + 128)) + "</body></html>"),
                    {"t": "dbl", "v": [0.2]},
                ]
            elif cmode == "r_oversize":
                cap = int(ask.get("checklist_max_bytes") or 1024)
                names += ["report_error", "report_seconds"]
                values += [
                    chr(f"rendered checklist report ({cap + 128} bytes) exceeds cap ({cap} bytes)"),
                    {"t": "dbl", "v": [0.2]},
                ]
            elif cmode in ("fail", "missing"):
                names += ["report_error", "report_seconds"]
                values += [chr("pandoc is not available"), {"t": "dbl", "v": [0.01]}]
    with open(result, "w", encoding="utf-8") as fh:
        json.dump({"t": "list", "names": names, "v": values}, fh)
    """
)


@pytest.fixture
def fake_r(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A stand-in Rscript, made the R engine's, with nothing remembered about R.

    R runs unisolated, as whoever runs the tests (also as root: the stand-in tests the bridge;
    isolation has tests of its own).
    """
    if sys.platform == "win32":
        pytest.skip("the stand-in Rscript is a script with a #! line")
    from metacheck import rengine

    script = tmp_path / "Rscript"
    script.write_text(f"#!{sys.executable}\n{FAKE}", encoding="utf-8")
    script.chmod(0o755)
    secret = tmp_path / "secret"
    secret.write_text(SECRET, encoding="utf-8")
    monkeypatch.setenv("METACHECK_R_ENGINE_RSCRIPT", str(script))
    monkeypatch.setenv("FAKE_R_MODE", "ok")
    monkeypatch.setenv("FAKE_R_PIDFILE", str(tmp_path / "pid"))
    monkeypatch.setenv("FAKE_R_SECRET", str(secret))
    for name in (
        "R_RUN_USER",
        "R_RUN_DIR",
        "R_TIMEOUT",
        "PACKAGE_R_TIMEOUT",
        "R_SLOT_WAIT",
        "R_CHECKLIST_MAX_BYTES",
        "API_MAX_R_RUNS",
    ):
        monkeypatch.delenv(f"METACHECK_{name}", raising=False)
    monkeypatch.delenv("FAKE_R_CHECKLIST_MODE", raising=False)
    monkeypatch.setattr(rengine, "_INFO", {})
    monkeypatch.setattr(rengine, "_HELD", set())
    monkeypatch.setattr(rengine, "_is_root", lambda: False)
    yield script
