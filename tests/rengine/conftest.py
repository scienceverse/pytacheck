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
R's own process group with an environment of its own, its pid in ``FAKE_R_CHILD``). ``echo`` is
``ok`` for a package that shows it as R metacheck's checks do: its files' names in the summary,
the report's text and its tab headings, and their names and contents in the report's table.
``error_path`` and ``crash_path`` are ``error`` and ``crash`` with a message that names a file in
the run's folder (the version check answers).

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
    if ask.get("info") and mode in ("hang", "slow", "orphan", "error_path", "crash_path"):
        mode = "ok"  # the version check answers; the run is what hangs, sleeps or leaves a child

    def child():
        if os.environ.get("FAKE_R_CHILD"):
            kid = subprocess.Popen(["sleep", "120"], start_new_session=True)
            with open(os.environ["FAKE_R_CHILD"], "w") as fh:
                fh.write(str(kid.pid))

    if mode == "crash":
        sys.stderr.write("Error in library(metacheck): there is no package called 'metacheck'\\n")
        sys.exit(1)
    if mode == "crash_path":  # R's own error names a file in the run's folder
        missing = os.path.join(os.getcwd(), "package", "missing.csv")
        sys.stderr.write("Error in file(con, 'r') : cannot open file '" + missing + "'\\n")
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
    elif mode == "error_path":
        missing = os.path.join(ask.get("repository") or os.getcwd(), "data", "missing.csv")
        names.append("error")
        values.append(chr("cannot open file '" + missing + "' (in " + os.getcwd() + ")"))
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
        report = "Found 2.\\n<!-- pytacheck-r-table 1 -->\\nThe end."
        table = {"t": "df", "nrow": 1, "names": ["x"], "v": [chr("cell")]}
        if mode == "echo" and ask.get("mode") == "repository":
            # what R metacheck's repository checks do with a package: its file names and
            # what its files say, in the text, a heading and a table of the report
            files, texts = [], []
            for folder, dirs, found in os.walk(ask["repository"]):
                dirs.sort()
                for name in sorted(found):
                    path = os.path.join(folder, name)
                    files.append(os.path.relpath(path, ask["repository"]))
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        texts.append(fh.read(2000))
            label = ", ".join(files)
            report = (
                "Files: " + label + "\\n<!-- pytacheck-r-table 1 -->\\n::: {.panel-tabset}\\n"
                + "".join("##### " + f + "\\n\\nA file.\\n\\n" for f in files) + ":::\\n"
            )
            table = {"t": "df", "nrow": len(files), "names": ["File", "Content"],
                     "v": [chr(*files), chr(*texts)]}
        fail_mod = os.environ.get("FAKE_R_ERROR_MODULE", "") if mode == "module_error" else ""
        total = len(modules)
        for idx, module in enumerate(modules):
            if ask.get("progress"):
                sys.stderr.write(
                    "PYTACHECK_PROGRESS "
                    + json.dumps({"event": "module_start", "module": module, "completed": idx, "total": total})
                    + "\\n"
                )
                sys.stderr.flush()
            if module == fail_mod:
                outputs.append({
                    "t": "module_output",
                    "names": ["module", "title", "section", "table", "report", "traffic_light",
                              "summary_text", "na_replace"],
                    "v": [chr(module), chr(module), chr("general"), {"t": "null"},
                          chr(f"Error running module '{module}': boom"), chr("fail"),
                          chr("Error running module"), {"t": "lgl", "v": [None]}],
                })
                if ask.get("progress"):
                    sys.stderr.write(
                        "PYTACHECK_PROGRESS "
                        + json.dumps({
                            "event": "module_error",
                            "module": module,
                            "status": "fail",
                            "completed": idx + 1,
                            "total": total,
                            "error": "boom",
                        })
                        + "\\n"
                    )
                    sys.stderr.flush()
                continue
            outputs.append({
                "t": "module_output",
                "names": ["module", "title", "section", "table", "report", "traffic_light",
                          "summary_text", "na_replace"],
                "v": [chr(module), chr(module.title()), chr("results"),
                      {"t": "df", "nrow": 2, "names": ["text", "p"],
                       "v": [chr("a", None), {"t": "dbl", "v": [0.04, "NaN"]}]},
                      chr(report), chr("yellow"), chr(f"{module} ran on " + label),
                      {"t": "lgl", "v": [None]}],
            })
            if ask.get("progress"):
                sys.stderr.write(
                    "PYTACHECK_PROGRESS "
                    + json.dumps({
                        "event": "module_complete",
                        "module": module,
                        "status": "yellow",
                        "completed": idx + 1,
                        "total": total,
                        "summary_text": f"{module} ran on " + label,
                    })
                    + "\\n"
                )
                sys.stderr.flush()
        names += ["outputs", "tables"]
        values += [
            {"t": "list", "names": list(modules), "v": outputs},
            {"t": "list", "names": None, "v": [{
                "t": "list", "names": ["table", "colwidths", "maxrows", "escape", "column"],
                "v": [table, chr("auto"), {"t": "dbl", "v": [2]}, {"t": "lgl", "v": [False]},
                      chr("body")],
            }]},
        ]
        if ask.get("report_style") == "checklist":
            cmode = os.environ.get("FAKE_R_CHECKLIST_MODE", "ok")
            css = "body { color: #262624; }"
            title = "MetaCheck Report: To Err is Human"
            body = (
                '<header class="masthead"><h1>MetaCheck Report</h1></header>\\n'
                f'<div class="mc-main">\\n<p>Checklist for {label}</p>\\n</div>'
            )
            if cmode == "untrusted":  # what a paper's text could put in the fragment
                title = "T </title><script>alert(0)</script>"
                body += (
                    '<p>a <script>alert(1)</script> <b onmouseover="alert(4)">B</b>'
                    ' <a href="javascript:alert(3)">c</a> <a href="#fix">fix</a>'
                    ' <img src="/etc/passwd" alt="f"> <img src="http://127.0.0.1:9/x.png">'
                    ' <img src="data:image/png;base64,iVBORw0KGgo=" alt="logo">'
                    ' <img src="data:image/svg+xml;base64,PHN2Zz4=" alt="svg"></p>'
                    '<iframe src="http://127.0.0.1:9/if">frame</iframe>'
                    '<style>.fix { display: none }</style><!-- comment -->'
                    '<div style="position:fixed;max-height:2em;overflow:auto">d</div>'
                    '<svg><script>alert(5)</script></svg><form action="http://127.0.0.1:9/f">'
                    '<input name="q"></form>'
                )
            elif cmode in ("spoof", "unpaired"):
                # a paper's text in a module's details, between the marks of the request's
                # nonce: it closes the template's elements and adds a check of its own
                nonce = ask.get("checklist_nonce") or ""
                close = "" if cmode == "unpaired" else f"<p>PYTACHECKCLOSE{nonce}</p>"
                body += (
                    '\\n<div class="check fix"><div class="check-head"><span class="tag fix">'
                    'To fix</span> <span class="check-title">Marginal</span></div>'
                    '<details><summary>Show details</summary><div class="fold">\\n'
                    f'<p>PYTACHECKOPEN{nonce}</p>\\n<table class="dt-static"><tr><td>a '
                    '</td></tr></table></div></details></div><div class="check fix">'
                    '<div class="check-head"><span class="tag fix">To fix</span> '
                    '<span class="check-title">SPOOFED</span></div></div>'
                    '<h2 id="fix">SPOOFID</h2><a class="uri" href="https://example.org/">'
                    'https://example.org/</a><table><tr><td>\\n'
                    f'{close}\\n</div></details></div>'
                )
            elif cmode == "unsafe_css":
                css = "body { color: red; } </style><script>alert(1)</script>"
            elif cmode == "remote_css":
                css = "@font-face { src: url(http://127.0.0.1:9/f.ttf); }"
            elif cmode == "oversize":
                body = "<p>" + ("x" * (int(ask.get("checklist_max_bytes") or 1024) + 128)) + "</p>"
            if cmode in ("ok", "untrusted", "spoof", "unpaired", "unsafe_css", "remote_css",
                         "oversize"):
                names += ["report_html", "report_css", "report_title", "report_seconds"]
                values += [chr(body), chr(css), chr(title), {"t": "dbl", "v": [0.125]}]
            elif cmode == "empty":
                names += ["report_html", "report_css", "report_title", "report_seconds"]
                values += [chr(""), chr(css), chr(title), {"t": "dbl", "v": [0.05]}]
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
    monkeypatch.setattr(rengine, "_CLAIMED", {})
    monkeypatch.setattr(rengine, "_SERVERS", [])
    monkeypatch.setattr(rengine, "_TRIED", {})
    monkeypatch.setattr(rengine, "_FRESH", set())
    monkeypatch.setattr(rengine, "_is_root", lambda: False)
    yield script
