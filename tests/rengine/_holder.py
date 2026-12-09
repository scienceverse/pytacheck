"""Another process that holds run users, as a second server would, for the tests of the run
users' locks (one process at a time holds a run user: docs/R_ENGINE.md, Isolation).

The isolation is a stand-in: both processes pass for root servers of the run users svr (uid
4242) and svr2 (uid 4243), whose locks are real files in a run folder of the test's.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from metacheck import rengine

#: the run users of the stand-in isolation, by name
UIDS = {"svr": 4242, "svr2": 4243}

#: takes the run users' locks in a run folder, says which it holds, and keeps them until its
#: stdin is closed; with "fork" it first leaves a child that was forked, not exec'd, and that
#: outlives it
_HOLDER = """
import json, os, sys, time
from metacheck import rengine

uids = json.loads(sys.argv[1])
rengine._is_root = lambda: True
rengine._LINUX = True
rengine._check_run_dir = lambda folder: None
rengine._run_user = lambda name: rengine._RunUser(name, uids[name], 1)
held = rengine.claim_run_users()
child = 0
if sys.argv[2:] == ["fork"]:
    ready, said = os.pipe()
    child = os.fork()
    if child == 0:  # os.fork() returns here only once the fork hooks have run
        os.write(said, b"x")
        time.sleep(60)
        os._exit(0)
    os.read(ready, 1)  # the child runs: it has done what a forked child does
print(json.dumps({"held": list(held), "child": child}), flush=True)
sys.stdin.read()
os._exit(0)  # as if killed: nothing let go of by hand
"""


class Holder:
    """A process (another server) that holds what it can of the run users *users* (names,
    separated by commas) of the run folder *runs*, until :meth:`end`."""

    def __init__(self, runs: Path, users: str, *args: str) -> None:
        env = dict(os.environ, METACHECK_R_RUN_USER=users, METACHECK_R_RUN_DIR=str(runs))
        self.proc = subprocess.Popen(
            [sys.executable, "-c", _HOLDER, json.dumps(UIDS), *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
            text=True,
        )
        assert self.proc.stdout is not None
        said = json.loads(self.proc.stdout.readline())
        #: the run users it holds, and the pid of the child it forked (0: none)
        self.held: list[str] = said["held"]
        self.child: int = said["child"]

    def end(self) -> None:
        """End it (as if it were killed: it lets go of nothing by hand)."""
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        self.proc.wait(10)


def as_root_with(monkeypatch: pytest.MonkeyPatch, runs: Path, users: str) -> None:
    """This process as a root server of *users* (names separated by commas) in *runs*."""
    monkeypatch.setenv("METACHECK_R_RUN_USER", users)
    monkeypatch.setenv("METACHECK_R_RUN_DIR", str(runs))
    monkeypatch.setattr(rengine, "_is_root", lambda: True)
    monkeypatch.setattr(rengine, "_LINUX", True)
    monkeypatch.setattr(rengine, "_check_run_dir", lambda folder: None)
    monkeypatch.setattr(rengine, "_run_user", lambda name: rengine._RunUser(name, UIDS[name], 1))
