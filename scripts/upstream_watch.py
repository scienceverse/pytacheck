"""Watch metacheck upstream: report the commits the parity pin does not have yet.

    python3 scripts/upstream_watch.py                         # print the report
    python3 scripts/upstream_watch.py --summary FILE          # append it to FILE instead
    python3 scripts/upstream_watch.py --summary FILE --issue  # and keep the tracking issue

pytacheck is compared with the metacheck commit pinned in parity/UPSTREAM.toml.
This script asks GitHub's API how far the pinned branch (``dev``) has moved past
that commit and writes a Markdown report: the commits, the changed module files
(``inst/modules/``) and R helpers (``R/``) with their Python homes from
porting/map/*.toml (or the porting/skip.toml entry that leaves them out, or else the
Python modules porting/symbols.json assigns the file's functions to), and the
other changed files. It only reports: it changes no file and ports nothing;
porting stays a reviewed change (docs/PORTING.md). It needs only the standard
library, so it runs without ``uv sync``.

It reads public data, so it also runs without a token (GitHub then allows 60
requests an hour); ``GITHUB_TOKEN`` (or ``GH_TOKEN``) is used when set.

``--issue`` keeps one issue of ``GITHUB_REPOSITORY`` (or ``--repo``) up to date:
opened while the branch has commits the pin lacks; its text refreshed when they
change; closed once the pin has caught up. A closed issue is reopened only when the
branch has moved since the text it was closed with (while the pin is behind, the
line after MARKER records the branch head), so an issue a person closes stays
closed until upstream moves again. The issue is the one labelled ``upstream-watch`` whose text starts with
MARKER; the token needs ``issues: write``. .github/workflows/upstream-watch.yml
runs this weekly; it keeps the issue only when the repository says so.

How the API is used:

* the branch head is read once, and every later call names that commit, so a
  push during the run cannot mix two states;
* the counts come from the comparison (``ahead_by``, ``behind_by``), which lists
  at most 250 commits (the most recent) and 300 files; the changed files are
  taken from the two commits' trees instead, which list every file (the
  comparison's list is the fallback when GitHub cuts a tree short, and the
  report says so);
* the comparison counts lines for its first files only (at most 300, fewer when
  the changes are large) and gives 0 added and 0 removed for the rest: those
  files are shown with no count, not as unchanged;
* when the pin is not on the branch (``diverged``), the pin's tree is also
  compared with the head's, file by file, so a rewritten branch is told apart
  from new work;
* commit subjects and file names are upstream text shown in a public issue:
  they are put in code spans, so ``#123``, ``owner/repo#123`` or ``@name`` link to
  nothing and notify nobody, and authors are left out.

Exit status: 0 the report was written (whether or not the pin is behind), 2 an
error (the API, the pin, the arguments). After an error before the report, no
issue is touched, so an open issue keeps its last text. An error that repeats week
after week usually means the pin cannot be compared with the branch any more: its
commit is gone from GitHub, or the branch was rewritten and shares no history with
it (GitHub answers 404); the error says so, and the pin needs a look.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM_TOML = ROOT / "parity" / "UPSTREAM.toml"
API_URL = "https://api.github.com"
LABEL = "upstream-watch"
LABEL_COLOR = "c5def5"
LABEL_DESCRIPTION = "metacheck has commits the parity pin does not have (scripts/upstream_watch.py)"
#: the first line of the tracking issue's text: with the label, how the issue is found
MARKER = "<!-- upstream-watch: tracking issue, kept up to date by scripts/upstream_watch.py -->"
#: the second line while the pin is behind: the branch head the text describes (an
#: issue closed with it is reopened only when the branch has moved past it)
HEAD_LINE = "<!-- upstream-watch: head {head} -->"
HEAD_SEEN = re.compile(r"^<!-- upstream-watch: head ([0-9a-f]{40}) -->$", re.MULTILINE)
#: GitHub keeps at most 65,536 characters of an issue's text and 1 MiB of a job summary
ISSUE_MAX_CHARS = 65_000
SUMMARY_MAX_CHARS = 500_000
#: how many commits and other files are listed, largest first, until the report fits
LIST_LIMITS = (100, 50, 20, 5)
MAX_SUBJECT_CHARS = 120
MAX_HOMES = 3
SHA = re.compile(r"\A[0-9a-f]{40}\Z")
MODULE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
GITHUB_REPO = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?")


class WatchError(Exception):
    """An error that stops the watch (exit status 2)."""


class ApiError(WatchError):
    def __init__(self, method: str, path: str, status: int | None, message: str) -> None:
        self.status = status
        where = f"HTTP {status}" if status is not None else "no answer"
        super().__init__(f"GitHub API {method} {path}: {where}: {message}")


class Api(Protocol):
    def request(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any: ...


class GitHub:
    """GitHub's REST API, with the standard library."""

    def __init__(self, token: str | None = None, url: str = API_URL, timeout: float = 30) -> None:
        self.token = token
        self.url = url.rstrip("/")
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        url = self.url + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "pytacheck-upstream-watch")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            try:
                message = str(json.loads(text).get("message") or text)
            except (ValueError, AttributeError):
                message = text
            raise ApiError(method, path, e.code, message[:300]) from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise ApiError(method, path, None, str(getattr(e, "reason", e))) from None
        return json.loads(raw) if raw else None


# --- the pin and the porting maps ------------------------------------------------------


@dataclass(frozen=True)
class Pin:
    """parity/UPSTREAM.toml: the metacheck commit pytacheck is compared with."""

    repository: str  # owner/name on GitHub
    branch: str
    commit: str
    version: str
    pull_request: int | None = None


def read_pin(path: Path | None = None) -> Pin:
    path = path or UPSTREAM_TOML
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))["upstream"]
        url, branch, commit = str(data["repository"]), str(data["branch"]), str(data["commit"])
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError) as e:
        raise WatchError(f"cannot read the pin from {path}: {e!r}") from None
    m = GITHUB_REPO.fullmatch(url)
    if not m:
        raise WatchError(f"{path}: repository is not a GitHub repository: {url!r}")
    if not SHA.match(commit):
        raise WatchError(f"{path}: commit is not a full commit hash: {commit!r}")
    number = data.get("pull_request")
    return Pin(
        repository=m.group(1),
        branch=branch,
        commit=commit,
        version=str(data.get("version", "unknown")),
        pull_request=int(number) if number is not None else None,
    )


@dataclass
class PortingMap:
    """Where each upstream file lives in Python (porting/map/*.toml [files]), the
    upstream files and folders that are not ported (porting/skip.toml [skip_files]),
    and, for files neither names, the Python files that porting/symbols.json assigns
    the file's functions to."""

    root: Path
    files: dict[str, list[str]] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    symbols: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path | None = None) -> PortingMap:
        root = root or ROOT
        files: dict[str, list[str]] = {}
        for toml in sorted((root / "porting" / "map").glob("*.toml")):
            data = tomllib.loads(toml.read_text(encoding="utf-8"))
            for upstream, py in data.get("files", {}).items():
                homes = files.setdefault(str(upstream), [])
                for p in py if isinstance(py, list) else [py]:
                    if str(p) not in homes:
                        homes.append(str(p))
        skipped: dict[str, str] = {}
        skip = root / "porting" / "skip.toml"
        if skip.is_file():
            data = tomllib.loads(skip.read_text(encoding="utf-8"))
            skipped = {str(k): str(v) for k, v in data.get("skip_files", {}).items()}
        return cls(root, files, skipped, _symbol_homes(root))

    def homes(self, path: str) -> list[str]:
        """The Python files of an upstream file: by the file or its nearest mapped folder,
        a module file by its name, else (unless it is skipped) by its functions."""
        key = _nearest(self.files, path)
        if key is not None:
            return self.files[key]
        if path.startswith("inst/modules/") and path.endswith(".R"):
            module = f"src/metacheck/modules/{Path(path).stem}.py"
            if (self.root / module).is_file():
                return [module]
        if self.is_skipped(path):
            return []
        return self.symbols.get(path, [])

    def is_skipped(self, path: str) -> bool:
        return _nearest(self.skipped, path) is not None


def _symbol_homes(root: Path) -> dict[str, list[str]]:
    """porting/symbols.json as upstream file -> the Python files its functions are
    assigned to, the file with the most functions first; a module with no file in
    src/ yet is left out."""
    path = root / "porting" / "symbols.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise WatchError(f"cannot read {path}: {e}") from None
    if not isinstance(data, dict):
        raise WatchError(f"{path}: not a table of functions")
    counts: dict[str, Counter[str]] = {}
    for entry in data.values():
        if not isinstance(entry, dict):
            continue
        upstream, target = entry.get("file"), entry.get("python")
        if not upstream or not isinstance(target, str):
            continue
        module = target.split(":", 1)[0]
        if ":" in target and MODULE.fullmatch(module):
            counts.setdefault(str(upstream), Counter())[module] += 1
    homes: dict[str, list[str]] = {}
    for upstream, modules in counts.items():
        found = []
        for module, _ in sorted(modules.items(), key=lambda m: (-m[1], m[0])):
            base = "src/" + module.replace(".", "/")
            for candidate in (base + ".py", base + "/__init__.py"):
                if (root / candidate).is_file():
                    if candidate not in found:
                        found.append(candidate)
                    break
        if found:
            homes[upstream] = found
    return homes


def _nearest(table: dict[str, Any], path: str) -> str | None:
    """The longest key of *table* that is *path* or a folder above it."""
    best = None
    for key in table:
        k = key.rstrip("/")
        if (path == k or path.startswith(k + "/")) and (best is None or len(k) > len(best)):
            best = key
    return best


# --- what upstream has ---------------------------------------------------------------


@dataclass(frozen=True)
class Commit:
    sha: str
    date: str  # YYYY-MM-DD, when it was committed
    subject: str


@dataclass(frozen=True)
class Changed:
    status: str  # added, removed or modified
    path: str
    additions: int | None = None
    deletions: int | None = None


@dataclass
class State:
    """The pinned branch's head compared with the pin."""

    pin: Pin
    head: str
    head_version: str
    head_date: str
    status: str  # GitHub's: identical, ahead, behind or diverged
    ahead_by: int  # commits on the branch that the pin does not have
    behind_by: int  # commits of the pin that are not on the branch
    merge_base: str
    compare_url: str = ""
    commits: list[Commit] = field(default_factory=list)  # newest first
    changed: list[Changed] = field(default_factory=list)
    files_from_compare: bool = False  # a tree was cut short: GitHub's capped file list
    #: when the pin is not on the branch: how many files differ between the pin and the
    #: head (None: not compared)
    pin_differs: int | None = None

    @property
    def behind(self) -> bool:
        """Whether the branch has commits the pin does not have."""
        return self.ahead_by > 0


def fetch_state(api: Api, pin: Pin) -> State:
    repo = f"/repos/{pin.repository}"
    branch = api.request("GET", f"{repo}/branches/{urllib.parse.quote(pin.branch, safe='')}")
    head = str(branch["commit"]["sha"])
    head_date = _day(branch["commit"]["commit"]["committer"]["date"])
    if head == pin.commit:
        return State(pin, head, pin.version, head_date, "identical", 0, 0, head)
    try:
        cmp = api.request("GET", f"{repo}/compare/{pin.commit}...{head}")
    except ApiError as e:
        if e.status != 404:
            raise
        raise WatchError(
            f"{e}. The pin cannot be compared with {pin.branch}: its commit may be gone "
            f"from GitHub, or {pin.branch} was rewritten and shares no history with it. "
            "Check parity/UPSTREAM.toml; until then every run fails like this and the "
            "tracking issue keeps its last text."
        ) from None
    merge_base = str(cmp["merge_base_commit"]["sha"])
    state = State(
        pin=pin,
        head=head,
        head_version=description_version(api, repo, head),
        head_date=head_date,
        status=str(cmp["status"]),
        ahead_by=int(cmp["ahead_by"]),
        behind_by=int(cmp["behind_by"]),
        merge_base=merge_base,
        compare_url=str(cmp.get("html_url") or ""),
        commits=[
            Commit(
                str(c["sha"]), _day(c["commit"]["committer"]["date"]), str(c["commit"]["message"])
            )
            for c in reversed(cmp.get("commits") or [])
        ],
    )
    if state.behind:
        listed = {str(f["filename"]): _counts(f) for f in cmp.get("files") or []}
        # the changes the branch made since the two last met: the pin itself, unless
        # the pin is not on the branch (a pull request's head, a rewritten branch)
        before, cut_before = tree(api, repo, merge_base)
        after, cut_after = tree(api, repo, head)
        if cut_before or cut_after:
            state.files_from_compare = True
            state.changed = [
                Changed(_status(str(f["status"])), str(f["filename"]), *listed[str(f["filename"])])
                for f in cmp.get("files") or []
            ]
        else:
            state.changed = [
                Changed(status, path, *listed.get(path, (None, None)))
                for status, path in diff_trees(before, after)
            ]
        if state.behind_by and not cut_after:
            # the pin is not on the branch: is anything left to port, file by file?
            # (a rewritten branch counts every commit again, but may hold the pin's files)
            pinned, cut_pin = tree(api, repo, pin.commit)
            if not cut_pin:
                state.pin_differs = len(diff_trees(pinned, after))
    return state


def _counts(f: dict[str, Any]) -> tuple[int | None, int | None]:
    """A compared file's added and removed lines; (None, None) when GitHub gave no count.

    The comparison counts lines for its first files only and gives 0 and 0 for the
    rest, so 0 and 0 is read as "not counted" (it is also what a binary file, an
    empty file or a rename without changes gets)."""
    added, removed = f.get("additions"), f.get("deletions")
    if not isinstance(added, int) or not isinstance(removed, int) or added == removed == 0:
        return None, None
    return added, removed


def tree(api: Api, repo: str, commit: str) -> tuple[dict[str, str], bool]:
    """A commit's files (path -> blob hash), and whether GitHub cut the list short."""
    data = api.request("GET", f"{repo}/git/trees/{commit}", {"recursive": "1"})
    files = {str(e["path"]): str(e["sha"]) for e in data["tree"] if e.get("type") == "blob"}
    return files, bool(data.get("truncated"))


def diff_trees(before: dict[str, str], after: dict[str, str]) -> list[tuple[str, str]]:
    out = []
    for path in sorted(before.keys() | after.keys()):
        if path not in before:
            out.append(("added", path))
        elif path not in after:
            out.append(("removed", path))
        elif before[path] != after[path]:
            out.append(("modified", path))
    return out


def description_version(api: Api, repo: str, commit: str) -> str:
    data = api.request("GET", f"{repo}/contents/DESCRIPTION", {"ref": commit})
    try:
        text = base64.b64decode(data["content"]).decode("utf-8", "replace")
    except (KeyError, TypeError, ValueError):
        return "unknown"
    m = re.search(r"^Version:\s*(\S+)", text, re.MULTILINE)
    return m.group(1) if m else "unknown"


def _day(timestamp: Any) -> str:
    return str(timestamp or "")[:10]


def _status(github_status: str) -> str:
    """A comparison's file status in the tree diff's words (a rename is listed as modified)."""
    return {"added": "added", "removed": "removed"}.get(github_status, "modified")


# --- the report --------------------------------------------------------------------------


def code(text: str, limit: int = MAX_SUBJECT_CHARS) -> str:
    """Upstream text as a code span: GitHub links and notifies nothing in it."""
    text = " ".join(text.replace("`", "'").split())
    if len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return f"`{text}`" if text else "(empty)"


def cell(text: str) -> str:
    """Text for a table cell: a | would end the cell, even in a code span."""
    return text.replace("|", "\\|")


def title(state: State) -> str:
    pin, branch = state.pin, state.pin.branch
    if state.behind:
        s = "" if state.ahead_by == 1 else "s"
        return (
            f"metacheck {branch} has {state.ahead_by} commit{s} past the parity pin "
            f"({pin.version} at {pin.commit[:10]}; {branch} is at {state.head_version})"
        )
    return f"The parity pin is level with metacheck {branch} ({pin.version} at {pin.commit[:10]})"


def render(state: State, ported: PortingMap, limit: int) -> str:
    """The report as Markdown, listing at most *limit* commits and other files."""
    pin, branch = state.pin, state.pin.branch
    web = f"https://github.com/{pin.repository}"
    out = ["## metacheck upstream watch", ""]
    if state.behind:
        s = "" if state.ahead_by == 1 else "s"
        out.append(
            f"**metacheck `{branch}` has {state.ahead_by} commit{s} that the parity pin "
            "does not have.** They are not ported or compared yet."
        )
    else:
        out.append(
            f"**The parity pin is level with metacheck `{branch}`:** "
            f"`{branch}` has no commit the pin does not have."
        )
    out += [
        "",
        "| | commit | version | committed |",
        "|---|---|---|---|",
        f"| parity pin (`parity/UPSTREAM.toml`) | [`{pin.commit[:10]}`]({web}/commit/{pin.commit}) "
        f"| {cell(code(pin.version, 40))} | |",
        f"| `{branch}` head | [`{state.head[:10]}`]({web}/commit/{state.head}) "
        f"| {cell(code(state.head_version, 40))} | {state.head_date} |",
        "",
    ]
    if state.compare_url:
        out += [f"[The comparison on GitHub]({state.compare_url})", ""]
    notes = _notes(state)
    if notes:
        out += [*(f"- {n}" for n in notes), ""]
    if state.behind:
        out += _files(state, ported, limit)
        out += _commits(state, limit)
    out += [
        "---",
        "",
        "This report only detects: nothing is ported or changed by it. A port moves "
        "`parity/UPSTREAM.toml` and the `upstream/metacheck` submodule and "
        "regenerates the goldens with R (docs/PORTING.md, docs/PARITY.md).",
        "",
    ]
    return "\n".join(out)


def _notes(state: State) -> list[str]:
    pin, branch = state.pin, state.pin.branch
    notes = []
    if pin.pull_request is not None:
        notes.append(
            f"The pin follows a metacheck pull request (`pull_request = {pin.pull_request}` "
            f"in parity/UPSTREAM.toml): `{branch}` commits it does not contain count as "
            "new until it is merged."
        )
    if state.behind_by:
        s = "" if state.behind_by == 1 else "s"
        notes.append(
            f"The pin is not on `{branch}`: it has {state.behind_by} commit{s} that "
            f"`{branch}` does not (GitHub: `{state.status}`). The changed files are "
            f"`{branch}`'s changes since `{state.merge_base[:10]}`, where the two last met."
        )
    if state.pin_differs == 0:
        notes.append(
            f"File by file, the pin and the `{branch}` head are the same: no file differs. "
            f"`{branch}` was probably rewritten, so nothing is left to port, and the pin "
            f"can move to `{state.head[:10]}`."
        )
    elif state.pin_differs is not None:
        s = "" if state.pin_differs == 1 else "s"
        notes.append(
            f"File by file, the pin and the `{branch}` head differ in {state.pin_differs} "
            f"file{s} (the pin's own changes included). After a rewrite of `{branch}` the "
            "commits and files below can be many more than what is left to port."
        )
    if state.behind and len(state.commits) < state.ahead_by:
        notes.append(
            f"GitHub lists the {len(state.commits)} most recent of the {state.ahead_by} "
            "commits; the comparison shows them all."
        )
    if state.files_from_compare:
        notes.append(
            "GitHub cut a file tree short, so the changed files come from the comparison, "
            f"which lists at most 300 files ({len(state.changed)} listed): the lists may be "
            "incomplete."
        )
    uncounted = sum(1 for c in state.changed if c.additions is None or c.deletions is None)
    if state.behind and uncounted:
        notes.append(
            f"{uncounted} of the {len(state.changed)} changed files have no line count: "
            "GitHub's comparison counts lines for its first files only (at most 300, fewer "
            "when the changes are large), and none for a binary or empty file. No count "
            "does not mean a small change."
        )
    return notes


def _lines(c: Changed) -> str:
    if c.additions is None or c.deletions is None:
        return ""
    return f"+{c.additions} -{c.deletions}"


def _python(c: Changed, ported: PortingMap) -> str:
    homes = ported.homes(c.path)
    if homes:
        shown = ", ".join(f"`{h}`" for h in homes[:MAX_HOMES])
        return shown + (f" and {len(homes) - MAX_HOMES} more" if len(homes) > MAX_HOMES else "")
    if ported.is_skipped(c.path):
        return "not ported (porting/skip.toml)"
    if not c.path.startswith(("R/", "inst/modules/")):
        return ""
    return "(new)" if c.status == "added" else "(not mapped)"


def _table(rows: list[Changed], ported: PortingMap) -> list[str]:
    out = ["| change | file | Python | lines |", "|---|---|---|---|"]
    out += [
        f"| {c.status} | {cell(code(c.path, 200))} | {cell(_python(c, ported))} | {_lines(c)} |"
        for c in rows
    ]
    return out


def _files(state: State, ported: PortingMap, limit: int) -> list[str]:
    modules = [c for c in state.changed if c.path.startswith("inst/modules/")]
    helpers = [c for c in state.changed if c.path.startswith("R/")]
    other = [c for c in state.changed if c not in modules and c not in helpers]
    out = [
        f"### Changed files: {len(state.changed)}",
        "",
        f"{len(modules)} module file(s) (`inst/modules/`), {len(helpers)} R helper file(s) "
        f"(`R/`) and {len(other)} other file(s).",
        "",
    ]
    if modules:
        out += [f"#### Module files (`inst/modules/`): {len(modules)}", ""]
        out += [*_table(modules, ported), ""]
    if helpers:
        out += [f"#### R helpers (`R/`): {len(helpers)}", ""]
        out += [*_table(helpers, ported), ""]
    if other:
        out += [f"#### Other files: {len(other)}", ""]
        out += _table(other[:limit], ported)
        rest = other[limit:]
        if rest:
            folders = Counter(c.path.split("/", 1)[0] if "/" in c.path else "." for c in rest)
            by_folder = ", ".join(f"{code(k + '/', 60)} {n}" for k, n in sorted(folders.items()))
            out += ["", f"... and {len(rest)} more, by folder: {by_folder}."]
        out.append("")
    return out


def _commits(state: State, limit: int) -> list[str]:
    web = f"https://github.com/{state.pin.repository}"
    shown = state.commits[:limit]
    head = f"### Commits: {state.ahead_by}, newest first"
    if len(shown) < state.ahead_by:
        head += f" ({len(shown)} listed)"
    out = [head, ""]
    out += [
        f"- [`{c.sha[:10]}`]({web}/commit/{c.sha}) {c.date} "
        f"{code(c.subject.splitlines()[0] if c.subject else '')}"
        for c in shown
    ]
    return [*out, ""]


def fit(make: Callable[[int], str], max_chars: int) -> str:
    """The longest report that fits in *max_chars*: shorter lists, then a cut."""
    text = ""
    for limit in LIST_LIMITS:
        text = make(limit)
        if len(text) <= max_chars:
            return text
    cut = text[: max_chars - 200]
    return cut[: cut.rfind("\n") + 1] + "\n... (cut to fit; the comparison on GitHub has it all)\n"


# --- the tracking issue -------------------------------------------------------------------


def find_issue(api: Api, repo: str) -> dict[str, Any] | None:
    """The tracking issue: labelled LABEL and starting with MARKER (the oldest open one,
    else the newest closed one)."""
    items = api.request(
        "GET", f"/repos/{repo}/issues", {"labels": LABEL, "state": "all", "per_page": "100"}
    )
    ours: list[dict[str, Any]] = [
        i
        for i in items or []
        if "pull_request" not in i and _norm(i.get("body")).startswith(MARKER)
    ]
    open_ = [i for i in ours if i.get("state") == "open"]
    if open_:
        return min(open_, key=lambda i: int(i["number"]))
    return max(ours, key=lambda i: int(i["number"])) if ours else None


def ensure_label(api: Api, repo: str) -> None:
    try:
        api.request("GET", f"/repos/{repo}/labels/{LABEL}")
    except ApiError as e:
        if e.status != 404:
            raise
        api.request(
            "POST",
            f"/repos/{repo}/labels",
            body={"name": LABEL, "color": LABEL_COLOR, "description": LABEL_DESCRIPTION},
        )


def _norm(text: Any) -> str:
    return str(text or "").replace("\r\n", "\n").strip()


def issue_body(state: State, report: str) -> str:
    """The tracking issue's text: MARKER, the head it describes while the pin is behind,
    then the report."""
    if not state.behind:
        return MARKER + "\n\n" + report
    return MARKER + "\n" + HEAD_LINE.format(head=state.head) + "\n\n" + report


def sync_issue(api: Api, repo: str, state: State, head: str, body: str) -> tuple[str, int | None]:
    """Open, reopen, refresh or close the tracking issue: (what was done, its number).

    A closed issue whose text records the current branch head stays closed: someone
    closed it after reading it, and it is reopened once the branch moves. The script's
    own close (the pin level) records no head, so that issue is reopened whenever the
    pin is behind again, also after a port is reverted."""
    issue = find_issue(api, repo)
    issues = f"/repos/{repo}/issues"
    if state.behind:
        if issue is None:
            ensure_label(api, repo)
            new = api.request("POST", issues, body={"title": head, "body": body, "labels": [LABEL]})
            return "opened", int(new["number"])
        number = int(issue["number"])
        if issue.get("state") != "open":
            seen = HEAD_SEEN.search(_norm(issue.get("body")))
            if seen and seen.group(1) == state.head:
                return "left closed (closed at this head)", number
            api.request(
                "PATCH", f"{issues}/{number}", body={"state": "open", "title": head, "body": body}
            )
            return "reopened", number
        if issue.get("title") != head or _norm(issue.get("body")) != _norm(body):
            api.request("PATCH", f"{issues}/{number}", body={"title": head, "body": body})
            return "updated", number
        return "unchanged", number
    if issue is not None and issue.get("state") == "open":
        number = int(issue["number"])
        api.request(
            "PATCH",
            f"{issues}/{number}",
            body={"state": "closed", "state_reason": "completed", "title": head, "body": body},
        )
        return "closed", number
    return "none", None if issue is None else int(issue["number"])


# --- the command ---------------------------------------------------------------------------


def main(argv: list[str] | None = None, api: Api | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--summary", type=Path, help="append the report to this file")
    parser.add_argument(
        "--issue", action="store_true", help="open, refresh or close the tracking issue"
    )
    parser.add_argument(
        "--repo", help="the repository of the tracking issue (default: GITHUB_REPOSITORY)"
    )
    parser.add_argument("--pin", type=Path, help="the pin (default: parity/UPSTREAM.toml)")
    ns = parser.parse_args(argv)

    repo = ns.repo or os.environ.get("GITHUB_REPOSITORY") or ""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None
    if ns.issue and not repo:
        return _error("--issue needs --repo or GITHUB_REPOSITORY")
    if ns.issue and api is None and not token:
        return _error("--issue needs GITHUB_TOKEN (or GH_TOKEN) with issues: write")
    api = api or GitHub(token)
    try:
        state = fetch_state(api, read_pin(ns.pin))
        ported = PortingMap.load()
    except (WatchError, OSError, tomllib.TOMLDecodeError) as e:
        return _error(str(e))
    except (KeyError, TypeError, ValueError) as e:
        return _error(f"an answer from GitHub lacks what it should have: {e!r}")

    head = title(state)
    report = fit(lambda n: render(state, ported, n), SUMMARY_MAX_CHARS)
    if ns.summary:
        with ns.summary.open("a", encoding="utf-8", newline="\n") as f:
            f.write(report + "\n")
    else:
        sys.stdout.write(report + "\n")

    done = ""
    if ns.issue:
        body = fit(lambda n: issue_body(state, render(state, ported, n)), ISSUE_MAX_CHARS)
        try:
            action, number = sync_issue(api, repo, state, head, body)
        except (WatchError, KeyError, TypeError, ValueError) as e:
            return _error(f"the report is written, the tracking issue is not: {e}")
        done = f"; tracking issue: {action}" + (f" (#{number})" if number is not None else "")
    print(("behind: " if state.behind else "level: ") + head + done)
    if state.behind and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::notice title=metacheck upstream::{_escape(head)}")
    return 0


def _error(message: str) -> int:
    """Say what went wrong (on a run page also as an annotation): exit status 2."""
    print(f"error: {message}", file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::error title=metacheck upstream::{_escape(message)}")
    return 2


def _escape(message: str) -> str:
    """A workflow command's message: a line end or % would end or change it."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


if __name__ == "__main__":
    sys.exit(main())
