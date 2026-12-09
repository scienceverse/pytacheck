"""scripts/upstream_watch.py: report the metacheck commits the parity pin does not have.

GitHub's API is replaced by a fake that answers from a table and records every
call, so the tests need no network, no git and no token.
"""

from __future__ import annotations

import base64
import copy
import importlib.util
import io
import json
import re
import sys
import urllib.error
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "upstream_watch.py"
WORKFLOW = REPO / ".github" / "workflows" / "upstream-watch.yml"

PIN = "1" * 40
HEAD = "2" * 40
MET = "3" * 40  # where a pin that is not on dev and dev last met
UP = "/repos/scienceverse/metacheck"
OWN = "scienceverse/example"
ISSUES = f"/repos/{OWN}/issues"

TOML = """\
# The metacheck commit pytacheck is verified against.
[upstream]
repository = "https://github.com/scienceverse/metacheck"
branch = "dev"
commit = "{commit}"
version = "0.5.2.26"
{extra}"""

BEFORE = {
    "DESCRIPTION": "d1",
    "R/text.R": "a1",
    "R/zzz.R": "z1",
    "R/gone.R": "g1",
    "inst/modules/stat_p.R": "m1",
    "inst/modules/power.R": "p1",
    "inst/regcheck/terms.json": "r1",
    "tests/testthat/test-text.R": "t1",
}
AFTER = {
    **{k: v for k, v in BEFORE.items() if k != "R/gone.R"},
    "DESCRIPTION": "d2",
    "R/text.R": "a2",
    "R/zzz.R": "z2",
    "R/new.R": "n1",
    "inst/modules/power.R": "p2",
    "inst/regcheck/terms.json": "r2",
    "tests/testthat/test-text.R": "t2",
}


class FakeApi:
    """GitHub's API from a table of answers, recording every call."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Any] = {}
        self.calls: list[tuple[str, str, dict[str, str] | None, dict[str, Any] | None]] = []

    def on(self, method: str, path: str, answer: Any) -> FakeApi:
        self.routes[(method, path)] = answer
        return self

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        self.calls.append((method, path, params, body))
        if (method, path) not in self.routes:
            raise AssertionError(f"unexpected call: {method} {path}")
        answer = self.routes[(method, path)]
        if isinstance(answer, Exception):
            raise answer
        return copy.deepcopy(answer)

    def paths(self) -> list[str]:
        return [path for _, path, _, _ in self.calls]

    def writes(self) -> list[tuple[str, str, dict[str, Any] | None]]:
        return [(m, p, b) for m, p, _, b in self.calls if m != "GET"]


def gh_commit(n: int, subject: str, day: str = "2026-12-08") -> dict[str, Any]:
    return {
        "sha": f"{n:040x}",
        "commit": {
            "message": f"{subject}\n\nThe details.",
            "committer": {"date": f"{day}T10:00:00Z"},
        },
    }


def gh_tree(files: dict[str, str], truncated: bool = False) -> dict[str, Any]:
    entries = [{"path": p, "type": "blob", "sha": s, "mode": "100644"} for p, s in files.items()]
    return {
        "sha": "t",
        "tree": [{"path": "R", "type": "tree", "sha": "x"}, *entries],
        "truncated": truncated,
    }


def gh_description(version: str) -> dict[str, Any]:
    text = f"Package: metacheck\nVersion: {version}\n".encode()
    return {"encoding": "base64", "content": base64.b64encode(text).decode()}


def upstream(
    api: FakeApi,
    commits: list[dict[str, Any]],
    *,
    ahead_by: int | None = None,
    behind_by: int = 0,
    status: str = "ahead",
    merge_base: str = PIN,
    before: dict[str, str] | None = None,
    after: dict[str, str] | None = None,
    files: list[dict[str, Any]] | None = None,
    truncated: bool = False,
    pinned: dict[str, str] | None = None,
    head: str = HEAD,
) -> FakeApi:
    """metacheck dev at *head*, *commits* (oldest first, as GitHub lists them) past the pin
    (whose own tree, *pinned*, is only answered when given)."""
    api.on(
        "GET",
        f"{UP}/branches/dev",
        {
            "name": "dev",
            "commit": {"sha": head, "commit": {"committer": {"date": "2026-12-09T07:13:00Z"}}},
        },
    )
    api.on(
        "GET",
        f"{UP}/compare/{PIN}...{head}",
        {
            "status": status,
            "ahead_by": len(commits) if ahead_by is None else ahead_by,
            "behind_by": behind_by,
            "total_commits": len(commits) if ahead_by is None else ahead_by,
            "html_url": f"https://github.com/scienceverse/metacheck/compare/{PIN}...{head}",
            "merge_base_commit": {"sha": merge_base},
            "commits": commits,
            "files": files
            if files is not None
            else [
                {"filename": "R/text.R", "status": "modified", "additions": 7, "deletions": 2},
                {
                    "filename": "inst/modules/power.R",
                    "status": "modified",
                    "additions": 1,
                    "deletions": 0,
                },
            ],
        },
    )
    api.on("GET", f"{UP}/git/trees/{merge_base}", gh_tree(before or BEFORE, truncated))
    api.on("GET", f"{UP}/git/trees/{head}", gh_tree(after or AFTER))
    if pinned is not None:
        api.on("GET", f"{UP}/git/trees/{PIN}", gh_tree(pinned))
    api.on("GET", f"{UP}/contents/DESCRIPTION", gh_description("0.5.2.29"))
    return api


def level(api: FakeApi) -> FakeApi:
    return api.on(
        "GET",
        f"{UP}/branches/dev",
        {
            "name": "dev",
            "commit": {"sha": PIN, "commit": {"committer": {"date": "2026-12-08T10:15:00Z"}}},
        },
    )


THREE = [
    gh_commit(1, "Change the text extractor", "2026-12-07"),
    gh_commit(2, "power: a new threshold", "2026-12-08"),
    gh_commit(3, "Merge pull request #12 from scienceverse/power", "2026-12-09"),
]


def issue(
    number: int, state: str, body: str, title: str = "old title", **extra: Any
) -> dict[str, Any]:
    return {"number": number, "state": state, "title": title, "body": body, **extra}


@pytest.fixture
def us(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    root = tmp_path / "repo"
    (root / "parity").mkdir(parents=True)
    (root / "parity" / "UPSTREAM.toml").write_text(
        TOML.format(commit=PIN, extra=""), encoding="utf-8"
    )
    (root / "porting" / "map").mkdir(parents=True)
    (root / "porting" / "map" / "text.toml").write_text(
        '[files]\n"R/text.R" = ["src/metacheck/text.py", "src/metacheck/text_more.py"]\n'
        '"inst/regcheck" = ["src/metacheck/regcheck.py"]\n',
        encoding="utf-8",
    )
    (root / "porting" / "skip.toml").write_text(
        '[skip_files]\n"R/zzz.R" = "R package hooks."\n', encoding="utf-8"
    )
    (root / "src" / "metacheck" / "modules").mkdir(parents=True)
    (root / "src" / "metacheck" / "modules" / "power.py").write_text("", encoding="utf-8")

    spec = importlib.util.spec_from_file_location("upstream_watch_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)  # its dataclasses look it up
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", root)
    monkeypatch.setattr(module, "UPSTREAM_TOML", root / "parity" / "UPSTREAM.toml")
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_REPOSITORY", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    return module


def run(us: ModuleType, api: FakeApi, tmp_path: Path, *args: str) -> tuple[int, str]:
    summary = tmp_path / "summary.md"
    code = us.main(["--summary", str(summary), "--repo", OWN, *args], api=api)
    return code, summary.read_text(encoding="utf-8") if summary.exists() else ""


def outside_code_spans(text: str) -> str:
    return re.sub(r"`[^`\n]*`", "", text)


# --- level ------------------------------------------------------------------------------


def test_level_reads_only_the_branch_head(us: ModuleType, tmp_path: Path) -> None:
    api = level(FakeApi())
    code, report = run(us, api, tmp_path)
    assert code == 0
    assert "**The parity pin is level with metacheck `dev`:**" in report
    assert "Changed files" not in report and "Commits" not in report
    assert api.paths() == [f"{UP}/branches/dev"]


def test_level_without_an_issue_opens_none(
    us: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api = level(FakeApi()).on("GET", ISSUES, [])
    code, _ = run(us, api, tmp_path, "--issue")
    assert code == 0
    assert api.writes() == []
    assert capsys.readouterr().out.strip().startswith("level: ")


def test_level_closes_the_open_tracking_issue(us: ModuleType, tmp_path: Path) -> None:
    api = level(FakeApi()).on("GET", ISSUES, [issue(5, "open", us.MARKER + "\n\nbehind")])
    api.on("PATCH", f"{ISSUES}/5", {"number": 5})
    code, _ = run(us, api, tmp_path, "--issue")
    assert code == 0
    [(method, path, body)] = api.writes()
    assert (method, path) == ("PATCH", f"{ISSUES}/5")
    assert body is not None
    assert body["state"] == "closed" and body["state_reason"] == "completed"
    assert body["body"].startswith(us.MARKER) and "level with metacheck" in body["body"]
    # no head recorded: the issue is reopened whenever the pin is behind again
    assert "upstream-watch: head" not in body["body"]


def test_a_closed_issue_stays_closed_while_level(us: ModuleType, tmp_path: Path) -> None:
    api = level(FakeApi()).on("GET", ISSUES, [issue(5, "closed", us.MARKER + "\n\nlevel")])
    assert run(us, api, tmp_path, "--issue")[0] == 0
    assert api.writes() == []


def test_a_pin_ahead_of_the_branch_is_level_with_a_note(us: ModuleType, tmp_path: Path) -> None:
    """A pull request's head as the pin: dev has nothing it lacks, the pin has more."""
    (us.UPSTREAM_TOML).write_text(
        TOML.format(commit=PIN, extra=f'pull_request = 7\nbase_commit = "{MET}"\n'),
        encoding="utf-8",
    )
    api = upstream(FakeApi(), [], ahead_by=0, behind_by=2, status="behind", merge_base=HEAD)
    api.on("GET", ISSUES, [issue(5, "open", us.MARKER + "\n\nbehind")])
    api.on("PATCH", f"{ISSUES}/5", {"number": 5})
    code, report = run(us, api, tmp_path, "--issue")
    assert code == 0
    assert "level with metacheck" in report
    assert "it has 2 commits that `dev` does not (GitHub: `behind`)" in report
    assert "`pull_request = 7`" in report
    assert f"{UP}/git/trees/{HEAD}" not in api.paths()  # nothing to list
    assert [(m, p) for m, p, _ in api.writes()] == [("PATCH", f"{ISSUES}/5")]


# --- behind: the report --------------------------------------------------------------------


def test_the_report_lists_commits_and_files_with_their_python_homes(
    us: ModuleType, tmp_path: Path
) -> None:
    code, report = run(us, upstream(FakeApi(), THREE), tmp_path)
    assert code == 0
    assert "**metacheck `dev` has 3 commits that the parity pin does not have.**" in report
    assert "| `dev` head |" in report and "`0.5.2.29`" in report and "`0.5.2.26`" in report
    assert f"compare/{PIN}...{HEAD}" in report
    # module files: changed ones only, the Python module found by name
    assert (
        "| modified | `inst/modules/power.R` | `src/metacheck/modules/power.py` | +1 -0 |" in report
    )
    assert "stat_p.R" not in report
    # R helpers: mapped, skipped, new and removed
    assert "#### R helpers (`R/`): 4" in report
    assert (
        "| modified | `R/text.R` | `src/metacheck/text.py`, `src/metacheck/text_more.py` | +7 -2 |"
        in report
    )
    assert "| modified | `R/zzz.R` | not ported (porting/skip.toml) |" in report
    assert "| added | `R/new.R` | (new) |" in report
    assert "| removed | `R/gone.R` | (not mapped) |" in report
    # other files: a mapped folder, and nothing to say about the rest
    assert "| modified | `inst/regcheck/terms.json` | `src/metacheck/regcheck.py` |" in report
    assert "| modified | `tests/testthat/test-text.R` |  |" in report
    assert (
        "1 module file(s) (`inst/modules/`), 4 R helper file(s) (`R/`) and 3 other file(s)"
        in report
    )
    # commits newest first, first line only
    first, second, third = (report.index(f"{n:040x}") for n in (3, 2, 1))
    assert first < second < third
    assert "2026-12-09 `Merge pull request #12 from scienceverse/power`" in report
    assert "The details." not in report


def test_counts_come_from_the_comparison_not_from_the_listed_commits(
    us: ModuleType, tmp_path: Path
) -> None:
    listed = [gh_commit(n, f"change {n}") for n in range(1, 251)]  # GitHub's cap
    code, report = run(us, upstream(FakeApi(), listed, ahead_by=400), tmp_path)
    assert code == 0
    assert "has 400 commits that the parity pin does not have" in report
    assert "GitHub lists the 250 most recent of the 400 commits" in report
    assert "### Commits: 400, newest first (100 listed)" in report
    assert f"{250:040x}" in report and f"{150:040x}" not in report


def test_a_tree_cut_short_falls_back_to_the_comparison_files(
    us: ModuleType, tmp_path: Path
) -> None:
    files = [
        {"filename": "R/text.R", "status": "modified", "additions": 1, "deletions": 1},
        {"filename": "R/renamed.R", "status": "renamed", "additions": 0, "deletions": 0},
    ]
    code, report = run(us, upstream(FakeApi(), THREE, files=files, truncated=True), tmp_path)
    assert code == 0
    assert "GitHub cut a file tree short" in report and "(2 listed)" in report
    assert "| modified | `R/renamed.R` |" in report
    assert "R/new.R" not in report  # only what the comparison lists


def test_a_pin_off_the_branch_lists_the_branch_changes_since_they_met(
    us: ModuleType, tmp_path: Path
) -> None:
    (us.UPSTREAM_TOML).write_text(
        TOML.format(commit=PIN, extra=f'pull_request = 7\nbase_commit = "{MET}"\n'),
        encoding="utf-8",
    )
    pinned = {**BEFORE, "R/pr.R": "x"}  # the pull request's own change
    api = upstream(FakeApi(), THREE, behind_by=2, status="diverged", merge_base=MET, pinned=pinned)
    code, report = run(us, api, tmp_path)
    assert code == 0
    # the changed files run from where the two met; the pin's tree is read only to
    # compare it with the head file by file
    trees = [p for p in api.paths() if "/git/trees/" in p]
    assert trees == [f"{UP}/git/trees/{MET}", f"{UP}/git/trees/{HEAD}", f"{UP}/git/trees/{PIN}"]
    assert "| added | `R/pr.R`" not in report and "| removed | `R/pr.R`" not in report
    assert (
        "The pin is not on `dev`: it has 2 commits that `dev` does not (GitHub: `diverged`)"
        in report
    )
    assert f"since `{MET[:10]}`" in report
    assert "has 3 commits that the parity pin does not have" in report
    assert "the pin and the `dev` head differ in 9 files (the pin's own changes included)" in report


@pytest.mark.parametrize("truncated", [False, True])
def test_files_github_did_not_count_have_no_line_count(
    us: ModuleType, tmp_path: Path, truncated: bool
) -> None:
    """Past its first files the comparison gives 0 added and 0 removed: not a count."""
    files = [
        {"filename": "R/text.R", "status": "modified", "additions": 7, "deletions": 2},
        {"filename": "R/zzz.R", "status": "modified", "additions": 0, "deletions": 5},
        {"filename": "DESCRIPTION", "status": "modified", "additions": 3, "deletions": 0},
        # GitHub's own cut: counted as nothing, no patch
        {"filename": "inst/modules/power.R", "status": "modified", "additions": 0, "deletions": 0},
        {"filename": "R/new.R", "status": "added", "additions": 0, "deletions": 0, "changes": 0},
    ]
    api = upstream(FakeApi(), THREE, files=files, truncated=truncated)
    code, report = run(us, api, tmp_path)
    assert code == 0
    assert "+0 -0" not in report
    assert "| modified | `inst/modules/power.R` | `src/metacheck/modules/power.py` |  |" in report
    assert "| added | `R/new.R` | (new) |  |" in report
    # real counts, also one-sided ones, are kept
    assert "`src/metacheck/text_more.py` | +7 -2 |" in report
    assert "| modified | `R/zzz.R` | not ported (porting/skip.toml) | +0 -5 |" in report
    assert "| modified | `DESCRIPTION` |  | +3 -0 |" in report
    uncounted = 2 if truncated else 5  # the tree diff also finds files the comparison skips
    changed = 5 if truncated else 8
    assert f"{uncounted} of the {changed} changed files have no line count" in report
    assert "No count does not mean a small change." in report


def test_all_counted_files_need_no_note(us: ModuleType, tmp_path: Path) -> None:
    files = [
        {"filename": p, "status": "modified", "additions": 1, "deletions": 1}
        for p in ("DESCRIPTION", "R/text.R")
    ]
    after = {**BEFORE, "DESCRIPTION": "d2", "R/text.R": "a2"}
    code, report = run(us, upstream(FakeApi(), THREE, files=files, after=after), tmp_path)
    assert code == 0
    assert "+1 -1" in report and "no line count" not in report


def test_a_rewritten_branch_with_the_pins_files_says_nothing_is_left(
    us: ModuleType, tmp_path: Path
) -> None:
    """A force-push: every commit is new to GitHub, but the head holds the pin's files."""
    many = [gh_commit(n, f"rewritten {n}") for n in range(1, 251)]
    api = upstream(
        FakeApi(),
        many,
        ahead_by=389,
        behind_by=389,
        status="diverged",
        merge_base=MET,
        pinned=AFTER,
    )
    code, report = run(us, api, tmp_path)
    assert code == 0
    assert "has 389 commits that the parity pin does not have" in report
    assert (
        "File by file, the pin and the `dev` head are the same: no file differs. `dev` was "
        "probably rewritten, so nothing is left to port, and the pin can move to "
        f"`{HEAD[:10]}`." in report
    )


def test_a_pin_tree_cut_short_is_not_compared_file_by_file(us: ModuleType, tmp_path: Path) -> None:
    api = upstream(FakeApi(), THREE, behind_by=2, status="diverged", merge_base=MET)
    api.on("GET", f"{UP}/git/trees/{PIN}", gh_tree(AFTER, truncated=True))
    code, report = run(us, api, tmp_path)
    assert code == 0
    assert f"{UP}/git/trees/{PIN}" in api.paths()
    assert "File by file" not in report


def test_upstream_text_links_and_notifies_nobody(us: ModuleType, tmp_path: Path) -> None:
    subject = "Fix `x` for @someone, see #805 and other/repo#9 | done"
    files = [{"filename": "R/a|b @x #1.R", "status": "added", "additions": 1, "deletions": 0}]
    after = {**AFTER, "R/a|b @x #1.R": "q"}
    api = upstream(FakeApi(), [gh_commit(1, subject)], after=after, files=files)
    code, report = run(us, api, tmp_path)
    assert code == 0
    assert "`Fix 'x' for @someone, see #805 and other/repo#9 | done`" in report
    assert "`R/a\\|b @x #1.R`" in report  # a table cell: the bar is escaped
    rest = outside_code_spans(report)
    for mention in ("@someone", "#805", "repo#9", "@x", "#1"):
        assert mention not in rest


def _symbols(root: Path, entries: dict[str, tuple[str, str]]) -> None:
    """porting/symbols.json: R function -> (its upstream file, its Python home)."""
    data = {
        name: {"file": upstream, "line": 1, "python": target}
        for name, (upstream, target) in entries.items()
    }
    (root / "porting" / "symbols.json").write_text(json.dumps(data), encoding="utf-8")


def test_a_file_no_map_names_gets_its_functions_python_files(
    us: ModuleType, tmp_path: Path
) -> None:
    """porting/symbols.json gives a home to an R helper porting/map does not list."""
    root = us.ROOT
    for py in ("metacheck/gone.py", "metacheck/most.py", "metacheck/pkg/__init__.py"):
        (root / "src" / py).parent.mkdir(parents=True, exist_ok=True)
        (root / "src" / py).write_text("", encoding="utf-8")
    _symbols(
        root,
        {
            "gone_a": ("R/gone.R", "metacheck.pkg:gone_a"),
            "gone_b": ("R/gone.R", "metacheck.most:gone_b"),
            "gone_c": ("R/gone.R", "metacheck.most:gone_c"),
            "gone_d": ("R/gone.R", "metacheck.gone:gone_d"),
            "gone_e": ("R/gone.R", "metacheck.not_yet:gone_e"),  # no Python file yet
            "gone_f": ("R/gone.R", "(inline: `x`)"),
            "hook": ("R/zzz.R", "metacheck.gone:hook"),  # skipped: skip.toml wins
            "text": ("R/text.R", "metacheck.gone:text"),  # mapped: porting/map wins
            "elsewhere": ("", "metacheck.gone:elsewhere"),
        },
    )
    ported = us.PortingMap.load()
    # most functions first, then by name; a package is its __init__.py
    assert ported.homes("R/gone.R") == [
        "src/metacheck/most.py",
        "src/metacheck/gone.py",
        "src/metacheck/pkg/__init__.py",
    ]
    assert ported.homes("R/zzz.R") == [] and ported.is_skipped("R/zzz.R")
    assert ported.homes("R/text.R") == ["src/metacheck/text.py", "src/metacheck/text_more.py"]
    code, report = run(us, upstream(FakeApi(), THREE), tmp_path)
    assert code == 0
    assert (
        "| removed | `R/gone.R` | `src/metacheck/most.py`, `src/metacheck/gone.py`, "
        "`src/metacheck/pkg/__init__.py` |" in report
    )
    assert "| modified | `R/zzz.R` | not ported (porting/skip.toml) |" in report
    assert "(not mapped)" not in report


def test_a_broken_symbols_file_exits_2(
    us: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (us.ROOT / "porting" / "symbols.json").write_text("{not json", encoding="utf-8")
    code, _ = run(us, upstream(FakeApi(), THREE), tmp_path)
    assert code == 2
    assert "cannot read" in capsys.readouterr().err


def test_a_long_subject_is_shortened(us: ModuleType) -> None:
    assert us.code("word " * 100).endswith("...`")
    assert len(us.code("word " * 100)) <= us.MAX_SUBJECT_CHARS + 2


# --- behind: the tracking issue ------------------------------------------------------------


def test_behind_opens_the_issue_and_its_label(us: ModuleType, tmp_path: Path) -> None:
    api = upstream(FakeApi(), THREE).on("GET", ISSUES, [])
    api.on("GET", f"/repos/{OWN}/labels/upstream-watch", us.ApiError("GET", "x", 404, "Not Found"))
    api.on("POST", f"/repos/{OWN}/labels", {"name": "upstream-watch"})
    api.on("POST", ISSUES, {"number": 41})
    code, report = run(us, api, tmp_path, "--issue")
    assert code == 0
    (_, _, label), (_, _, created) = api.writes()
    assert label == {
        "name": "upstream-watch",
        "color": us.LABEL_COLOR,
        "description": us.LABEL_DESCRIPTION,
    }
    assert created is not None
    assert created["labels"] == ["upstream-watch"]
    assert (
        created["title"]
        == "metacheck dev has 3 commits past the parity pin (0.5.2.26 at 1111111111; dev is at 0.5.2.29)"
    )
    # the same report as the run's summary, after the marker and the head it describes
    head_line = f"<!-- upstream-watch: head {HEAD} -->"
    assert created["body"] == us.MARKER + "\n" + head_line + "\n\n" + report.removesuffix("\n")
    params = api.calls[[p for _, p, _, _ in api.calls].index(ISSUES)][2]
    assert params == {"labels": "upstream-watch", "state": "all", "per_page": "100"}


def test_an_existing_label_is_not_created_again(us: ModuleType, tmp_path: Path) -> None:
    api = upstream(FakeApi(), THREE).on("GET", ISSUES, [])
    api.on("GET", f"/repos/{OWN}/labels/upstream-watch", {"name": "upstream-watch"})
    api.on("POST", ISSUES, {"number": 41})
    assert run(us, api, tmp_path, "--issue")[0] == 0
    assert [(m, p) for m, p, _ in api.writes()] == [("POST", ISSUES)]


def _created_issue(us: ModuleType, tmp_path: Path) -> dict[str, Any]:
    api = upstream(FakeApi(), THREE).on("GET", ISSUES, [])
    api.on("GET", f"/repos/{OWN}/labels/upstream-watch", {"name": "upstream-watch"})
    api.on("POST", ISSUES, {"number": 41})
    assert run(us, api, tmp_path, "--issue")[0] == 0
    body = api.writes()[-1][2]
    assert body is not None
    return body


def test_an_unchanged_open_issue_is_not_edited(us: ModuleType, tmp_path: Path) -> None:
    created = _created_issue(us, tmp_path)
    # GitHub may hand the text back with Windows line ends
    stored = issue(41, "open", created["body"].replace("\n", "\r\n"), created["title"])
    api = upstream(FakeApi(), THREE).on("GET", ISSUES, [stored])
    code, _ = run(us, api, tmp_path, "--issue")
    assert code == 0
    assert api.writes() == []


def test_an_open_issue_is_refreshed_when_upstream_moved(
    us: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api = upstream(FakeApi(), THREE).on(
        "GET", ISSUES, [issue(41, "open", us.MARKER + "\n\n2 commits")]
    )
    api.on("PATCH", f"{ISSUES}/41", {"number": 41})
    code, _ = run(us, api, tmp_path, "--issue")
    assert code == 0
    [(method, path, body)] = api.writes()
    assert (method, path) == ("PATCH", f"{ISSUES}/41")
    assert body is not None and set(body) == {"title", "body"}
    assert "has 3 commits" in body["body"]
    assert capsys.readouterr().out.strip().endswith("tracking issue: updated (#41)")


def test_a_closed_issue_is_reopened_when_behind_again(us: ModuleType, tmp_path: Path) -> None:
    """Closed at an older head, or with no head recorded (the script's own close)."""
    older = us.MARKER + f"\n<!-- upstream-watch: head {MET} -->\n\nbehind"
    for closed in (older, us.MARKER + "\n\nlevel"):
        api = upstream(FakeApi(), THREE).on(
            "GET", ISSUES, [issue(41, "closed", closed), issue(12, "closed", us.MARKER)]
        )
        api.on("PATCH", f"{ISSUES}/41", {"number": 41})
        assert run(us, api, tmp_path, "--issue")[0] == 0
        [(method, path, body)] = api.writes()
        assert (method, path) == ("PATCH", f"{ISSUES}/41")  # the newest one
        assert body is not None and body["state"] == "open"
        assert f"<!-- upstream-watch: head {HEAD} -->" in body["body"]


def test_an_issue_closed_at_this_head_stays_closed(
    us: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Someone closed it after reading it: no reopening, and no notification, until dev
    moves again."""
    created = _created_issue(us, tmp_path)
    capsys.readouterr()
    closed = issue(41, "closed", created["body"], created["title"], state_reason="not_planned")
    api = upstream(FakeApi(), THREE).on("GET", ISSUES, [closed])
    assert run(us, api, tmp_path, "--issue")[0] == 0
    assert api.writes() == []
    assert (
        capsys.readouterr()
        .out.strip()
        .endswith("tracking issue: left closed (closed at this head) (#41)")
    )
    # one more commit on dev: reopened with the new text
    newer = "4" * 40
    moved = upstream(FakeApi(), [*THREE, gh_commit(4, "one more")], head=newer)
    moved.on("GET", ISSUES, [closed]).on("PATCH", f"{ISSUES}/41", {"number": 41})
    assert run(us, moved, tmp_path, "--issue")[0] == 0
    [(_, _, body)] = moved.writes()
    assert body is not None and body["state"] == "open"
    assert f"<!-- upstream-watch: head {newer} -->" in body["body"]


def test_the_scripts_own_close_is_reopened_when_the_pin_falls_behind(
    us: ModuleType, tmp_path: Path
) -> None:
    """A port reached dev's head and was then reverted: dev has not moved, the pin is
    behind again."""
    us.UPSTREAM_TOML.write_text(TOML.format(commit=HEAD, extra=""), encoding="utf-8")
    dev = {"sha": HEAD, "commit": {"committer": {"date": "2026-12-09T07:13:00Z"}}}
    api = FakeApi().on("GET", f"{UP}/branches/dev", {"name": "dev", "commit": dev})
    api.on("GET", ISSUES, [issue(41, "open", us.MARKER + "\n\nbehind")])
    api.on("PATCH", f"{ISSUES}/41", {"number": 41})
    assert run(us, api, tmp_path, "--issue")[0] == 0
    [(_, _, closed)] = api.writes()
    assert closed is not None and closed["state"] == "closed"
    us.UPSTREAM_TOML.write_text(TOML.format(commit=PIN, extra=""), encoding="utf-8")
    again = upstream(FakeApi(), THREE).on(
        "GET", ISSUES, [issue(41, "closed", closed["body"], closed["title"])]
    )
    again.on("PATCH", f"{ISSUES}/41", {"number": 41})
    assert run(us, again, tmp_path, "--issue")[0] == 0
    [(_, _, body)] = again.writes()
    assert body is not None and body["state"] == "open"


def test_only_the_marked_issue_counts(us: ModuleType, tmp_path: Path) -> None:
    """A labelled issue without the marker, or a pull request, is never edited."""
    others = [
        issue(3, "open", "someone else's text, labelled by hand"),
        issue(4, "open", us.MARKER + "\n\na pull request", pull_request={"url": "x"}),
        issue(6, "open", "quoting it later: " + us.MARKER),
    ]
    api = upstream(FakeApi(), THREE).on("GET", ISSUES, others)
    api.on("GET", f"/repos/{OWN}/labels/upstream-watch", {"name": "upstream-watch"})
    api.on("POST", ISSUES, {"number": 41})
    assert run(us, api, tmp_path, "--issue")[0] == 0
    assert [(m, p) for m, p, _ in api.writes()] == [("POST", ISSUES)]


def test_without_issue_nothing_is_written(us: ModuleType, tmp_path: Path) -> None:
    api = upstream(FakeApi(), THREE)
    assert run(us, api, tmp_path)[0] == 0
    assert api.writes() == []
    assert not any(p.startswith(f"/repos/{OWN}") for p in api.paths())


def test_an_oversized_report_fits_the_issue_and_keeps_its_marker(
    us: ModuleType, tmp_path: Path
) -> None:
    many = [gh_commit(n, "x" * 300) for n in range(1, 251)]
    after = {**AFTER, **{f"tests/testthat/test-{n:05}-{'y' * 150}.R": "q" for n in range(3000)}}
    api = upstream(FakeApi(), many, ahead_by=3000, after=after).on("GET", ISSUES, [])
    api.on("GET", f"/repos/{OWN}/labels/upstream-watch", {"name": "upstream-watch"})
    api.on("POST", ISSUES, {"number": 41})
    code, report = run(us, api, tmp_path, "--issue")
    assert code == 0
    body = api.writes()[-1][2]
    assert body is not None
    assert len(body["body"]) <= us.ISSUE_MAX_CHARS
    assert body["body"].startswith(us.MARKER)
    assert "R/text.R" in body["body"]  # the R helpers are always listed in full
    assert "... and " in body["body"] and "by folder: `tests/`" in body["body"]
    assert len(report) <= us.SUMMARY_MAX_CHARS


def test_fit_cuts_last(us: ModuleType) -> None:
    text = us.fit(lambda n: "line\n" * 50_000, 1_000)
    assert len(text) <= 1_000 and text.endswith("has it all)\n")
    assert us.fit(lambda n: "x" * n, 60) == "x" * 50


# --- errors -----------------------------------------------------------------------------------


def test_an_api_error_exits_2_and_touches_no_issue(
    us: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api = upstream(FakeApi(), THREE)
    api.on("GET", f"{UP}/compare/{PIN}...{HEAD}", us.ApiError("GET", "compare", 404, "Not Found"))
    code, report = run(us, api, tmp_path, "--issue")
    assert code == 2
    assert report == ""
    assert not any(p.startswith(f"/repos/{OWN}") for p in api.paths())
    assert "HTTP 404" in capsys.readouterr().err


def test_a_pin_that_cannot_be_compared_says_why(
    us: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """dev rewritten with no history in common (or the pin gone): GitHub answers 404."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    api = upstream(FakeApi(), THREE)
    gone = us.ApiError("GET", "compare", 404, "No common ancestor between a and b.\n100%")
    api.on("GET", f"{UP}/compare/{PIN}...{HEAD}", gone)
    code, report = run(us, api, tmp_path, "--issue")
    assert code == 2 and report == ""
    assert not any(p.startswith(f"/repos/{OWN}") for p in api.paths())
    out, err = capsys.readouterr()
    assert "The pin cannot be compared with dev" in err
    assert "the tracking issue keeps its last text" in err
    # on the run page, as one annotation line
    [line] = [x for x in out.splitlines() if x.startswith("::error")]
    assert line.startswith("::error title=metacheck upstream::GitHub API GET compare: HTTP 404")
    assert "%0A100%25" in line


def test_other_api_errors_get_no_pin_advice(
    us: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api = upstream(FakeApi(), THREE)
    api.on("GET", f"{UP}/compare/{PIN}...{HEAD}", us.ApiError("GET", "compare", 502, "Bad"))
    assert run(us, api, tmp_path)[0] == 2
    err = capsys.readouterr().err
    assert "HTTP 502" in err and "cannot be compared" not in err


def test_an_unexpected_answer_exits_2(us: ModuleType, tmp_path: Path) -> None:
    api = FakeApi().on("GET", f"{UP}/branches/dev", {"name": "dev"})
    assert run(us, api, tmp_path, "--issue")[0] == 2
    assert api.writes() == []


def test_an_issue_error_comes_after_the_report(
    us: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api = upstream(FakeApi(), THREE).on(
        "GET", ISSUES, us.ApiError("GET", ISSUES, 403, "Resource not accessible")
    )
    code, report = run(us, api, tmp_path, "--issue")
    assert code == 2
    assert "has 3 commits" in report
    assert "the report is written, the tracking issue is not" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ('repository = "https://gitlab.com/scienceverse/metacheck"', "not a GitHub repository"),
        ('commit = "3b373fb"', "not a full commit hash"),
    ],
)
def test_a_bad_pin_exits_2(
    us: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str], line: str, problem: str
) -> None:
    text = TOML.format(commit=PIN, extra="")
    key = line.split(" = ")[0]
    text = re.sub(rf"^{key} = .*$", line, text, flags=re.MULTILINE)
    us.UPSTREAM_TOML.write_text(text, encoding="utf-8")
    code, _ = run(us, FakeApi(), tmp_path)
    assert code == 2
    assert problem in capsys.readouterr().err


def test_issue_needs_a_repository_and_a_token(
    us: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert us.main(["--issue"]) == 2
    assert "GITHUB_REPOSITORY" in capsys.readouterr().err
    assert us.main(["--issue", "--repo", OWN]) == 2
    assert "GITHUB_TOKEN" in capsys.readouterr().err


def test_without_summary_the_report_goes_to_stdout(
    us: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert us.main([], api=level(FakeApi())) == 0
    out = capsys.readouterr().out
    assert out.startswith("## metacheck upstream watch") and out.rstrip().splitlines()[
        -1
    ].startswith("level: ")


def test_a_notice_on_the_run_page_when_behind(
    us: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert run(us, upstream(FakeApi(), THREE), tmp_path)[0] == 0
    assert (
        "::notice title=metacheck upstream::metacheck dev has 3 commits" in capsys.readouterr().out
    )


# --- the API client ---------------------------------------------------------------------------


class _Answer(io.BytesIO):
    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def test_the_client_sends_a_versioned_authorised_request(
    us: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    def urlopen(req: Any, timeout: float) -> _Answer:
        seen.append(req)
        return _Answer(b'{"number": 41}')

    monkeypatch.setattr(us.urllib.request, "urlopen", urlopen)
    answer = us.GitHub("t0ken").request(
        "POST", "/repos/o/r/issues", {"state": "all"}, {"title": "x"}
    )
    assert answer == {"number": 41}
    [req] = seen
    assert req.full_url == "https://api.github.com/repos/o/r/issues?state=all"
    assert req.get_method() == "POST"
    assert json.loads(req.data) == {"title": "x"}
    headers = {k.lower(): v for k, v in req.header_items()}
    assert headers["authorization"] == "Bearer t0ken"
    assert headers["x-github-api-version"] == "2022-11-28"
    assert headers["accept"] == "application/vnd.github+json"
    assert headers["user-agent"]


def test_the_client_sends_no_token_it_does_not_have(
    us: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    def urlopen(req: Any, timeout: float) -> _Answer:
        seen.append(req)
        return _Answer(b"[]")

    monkeypatch.setattr(us.urllib.request, "urlopen", urlopen)
    assert us.GitHub(None).request("GET", "/x") == []
    assert "authorization" not in {k.lower() for k, _ in seen[0].header_items()}


def test_the_client_turns_http_errors_into_api_errors(
    us: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    def urlopen(req: Any, timeout: float) -> Any:
        answer = io.BytesIO(b'{"message": "No commit found"}')
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), answer)

    monkeypatch.setattr(us.urllib.request, "urlopen", urlopen)
    with pytest.raises(us.ApiError, match="HTTP 404: No commit found") as e:
        us.GitHub().request("GET", "/repos/o/r/compare/a...b")
    assert e.value.status == 404


# --- this repository ----------------------------------------------------------------------------


def test_the_real_pin_and_porting_maps_load(us: ModuleType) -> None:
    pin = us.read_pin(REPO / "parity" / "UPSTREAM.toml")
    assert pin.repository == "scienceverse/metacheck" and pin.branch == "dev"
    assert re.fullmatch(r"[0-9a-f]{40}", pin.commit)
    ported = us.PortingMap.load(REPO)
    assert ported.homes("inst/modules/stat_p_nonsig.R") == [
        "src/metacheck/modules/stat_p_nonsig.py"
    ]
    assert ported.homes("R/app.R") == [] and ported.is_skipped("R/app.R")
    # no porting/map entry: the home of its functions in porting/symbols.json
    assert ported.homes("R/fair-repo-metadata.R") == ["src/metacheck/fair/metadata.py"]


def test_the_workflow_only_detects() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    wf = yaml.safe_load(text)
    triggers = wf.get("on", wf.get(True))  # YAML 1.1 reads a bare `on` as true
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert wf["permissions"] == {"contents": "read"}
    assert "secrets." not in text
    [job] = wf["jobs"].values()
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    for step in job["steps"]:
        if "uses" in step:
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
            assert step.get("with", {}).get("persist-credentials") is False
            assert "submodules" not in step.get("with", {})
        if "run" in step:
            assert "${{" not in step["run"], "pass values through env:, not into the script"
    assert "scripts/upstream_watch.py" in text


def test_the_workflow_keeps_the_issue_only_when_asked() -> None:
    """Scheduled runs write the public issue only once the repository variable is set;
    a run by hand only with its box ticked."""
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = wf.get("on", wf.get(True))
    assert triggers["workflow_dispatch"]["inputs"]["issue"]["default"] is False
    [job] = wf["jobs"].values()
    [step] = [s for s in job["steps"] if "run" in s]
    assert step["env"]["ISSUE"] == (
        "${{ (github.event_name == 'schedule' && vars.UPSTREAM_WATCH_ISSUE == 'true') "
        "|| inputs.issue }}"
    )
    assert '[ "$ISSUE" != "true" ] || args+=(--issue)' in step["run"]
