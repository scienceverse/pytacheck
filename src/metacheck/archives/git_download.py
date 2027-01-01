"""Many files of a GitHub or GitLab repository with git (port of R's ``.download_git_to_cache()``).

One request per file is about one file a second: of the 10,000 files wanted from a repository too
large for one archive, the time limit left out most, while git sent them in under 20 seconds.
Git first gets the newest version of the repository without the content of any file
(``--filter=blob:none``), then the content of the wanted files.

The repository's own settings are not followed: nothing in it is run, no line endings are
converted, no Git LFS file or submodule is fetched (as with a file's raw address). The files are
written under temporary names, so a name this computer does not allow, or two names that differ
only in capitals, cause no mistake.
"""

from __future__ import annotations

import base64
import contextlib
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from itertools import accumulate, groupby
from pathlib import Path
from typing import Any, NamedTuple

import pandas as pd

from metacheck._values import as_str

#: fewer files are fetched one by one
GIT_DOWNLOAD_MIN = 50
#: what is asked for at a time, so that what arrived is kept when the time is up
_PART_BYTES = 100 * 1024**2


class GitFile(NamedTuple):
    """A file wanted from a repository: its path there, where to put it, and its listed size."""

    path: str
    dest: str
    size: float  # nan when it is not known


class GitSource(NamedTuple):
    """Where git gets a repository, and the path of each file in it."""

    url: str
    branch: str | None  # None for the default one
    header: str | None  # a header with a key
    paths: list[str]


class _GitError(Exception):
    """git failed; the message is its own."""


def git_available() -> bool:
    """Whether files can be fetched with git (``options(metacheck.use_git = FALSE)`` for never)."""
    from metacheck.utils import get_option

    return get_option("metacheck.use_git", True) is True and shutil.which("git") is not None


def git_source(files: pd.DataFrame) -> GitSource | None:
    """Where git gets the repository the rows of *files* are in; ``None`` for any other host than
    GitHub and GitLab.

    A key is sent as git expects it, as the password of a fixed user name.
    """
    from metacheck.archives.api_keys import key_use
    from metacheck.archives.download import _github_raw_parts, _names_and_paths, _url_host_is
    from metacheck.archives.github import _github_key_check, _github_repo_name
    from metacheck.archives.gitlab import _gitlab_key_check, _gitlab_repo_path

    def header(user: str, service: str, check: Callable[[str], bool | None]) -> str | None:
        try:
            key = key_use(service, check=check)
        except Exception:
            return None
        if not key:
            return None
        return "Authorization: Basic " + base64.b64encode(f"{user}:{key}".encode()).decode()

    def name_of(read: Callable[[Any], str | None]) -> str | None:
        try:
            return read(repo)
        except Exception:
            return None

    repo = as_str(files["repo_url"].iloc[0]) or ""
    address = repo if re.match("https?://", repo) else f"https://{repo}"
    names, paths = _names_and_paths(files)
    own = [p or n or "" for p, n in zip(paths, names, strict=True)]
    if _url_host_is(address, "gitlab.com"):
        name = name_of(_gitlab_repo_path)
        if name is None:
            return None
        key = header("oauth2", "gitlab", _gitlab_key_check)
        return GitSource(f"https://gitlab.com/{name}.git", None, key, own)
    branch = None
    if _url_host_is(address, "github.com"):
        name = name_of(_github_repo_name)
    else:
        # the address of each file names the repository, also of one behind an OSF project; such
        # a file's path is the one in its address
        raw = _github_raw_parts(files["file_url"])
        name, branch = as_str(raw["repo"].iloc[0]), as_str(raw["ref"].iloc[0])
        own = [as_str(p) or "" for p in raw["path"]]
    if name is None:
        return None
    key = header("x-access-token", "github", _github_key_check)
    return GitSource(f"https://github.com/{name}.git", branch, key, own)


def _git_env(settings: dict[str, str], protocol: str) -> dict[str, str]:
    """The environment git runs in. A key goes here, as other users can read a program's arguments."""
    env = os.environ | {
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_ALLOW_PROTOCOL": protocol,
        "GIT_CONFIG_COUNT": str(len(settings)),
    }
    for i, (key, value) in enumerate(settings.items()):
        env |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value}
    return env


def _run(args: list[str], folder: Path, env: dict[str, str], given: bytes, limit: float) -> bytes:
    """What git prints. It and what it started are ended after *limit* seconds."""
    if limit <= 0:
        raise _GitError("no time left")
    proc = subprocess.Popen(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=folder,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=sys.platform != "win32",
    )
    try:
        out, err = proc.communicate(given, timeout=None if math.isinf(limit) else limit)
    except subprocess.TimeoutExpired:
        raise _GitError(f"git took longer than {math.ceil(limit)} seconds") from None
    finally:
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                if sys.platform == "win32":
                    proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
    if proc.returncode:
        said = [x for x in err.decode("utf-8", "replace").splitlines() if x.strip()]
        raise _GitError(said[-1] if said else "git failed")
    return out


def _delete(folder: str) -> None:
    """Delete a folder of git's, whose files are read-only."""

    def writable(remove: Callable[[str], Any], path: str, _: Any) -> None:
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IWRITE)
            remove(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=writable)
    else:
        shutil.rmtree(folder, onerror=writable)


def download_with_git(
    wanted: Sequence[GitFile],
    url: str,
    branch: str | None = None,
    header: str | None = None,
    *,
    timeout_s: float = 120,
    seconds: Callable[[], float] = lambda: math.inf,
    part_bytes: float = _PART_BYTES,
    protocol: str = "https",
) -> list[bool]:
    """Fetch the *wanted* files of the repository at *url*: whether each is now in its place.

    A file that did not arrive with its listed size is not, and neither is any file when git
    fails; these are left for the file-by-file download. ``seconds()`` is the time left.
    """
    from metacheck.archives.download import _message

    got = [False] * len(wanted)
    folder = tempfile.mkdtemp(prefix="repo-git-")
    try:
        for i in _fetched(
            wanted, url, branch, header, Path(folder), timeout_s, seconds, part_bytes, protocol
        ):
            got[i] = True
    except (_GitError, OSError) as err:
        _message(f"Download with git failed ({url}): {str(err).splitlines()[0]}")
    finally:
        _delete(folder)
    return got


def _fetched(
    wanted: Sequence[GitFile],
    url: str,
    branch: str | None,
    header: str | None,
    folder: Path,
    timeout_s: float,
    seconds: Callable[[], float],
    part_bytes: float,
    protocol: str,
) -> Any:
    """The positions in *wanted* of the files that arrived, as they do."""
    from metacheck.archives.download import _zip_timeout_for_size

    settings = {
        "core.longpaths": "true",
        "core.symlinks": "false",
        "core.autocrlf": "false",
        "core.hooksPath": str(folder / "none"),
        "credential.helper": "",
        "gc.auto": "0",
        "maintenance.auto": "false",
        "advice.detachedHead": "false",
    }
    if header is not None:  # only to the host of the repository
        host = re.sub("^(https?://[^/]+)/.*$", r"\1", url)
        settings[f"http.{host}/.extraHeader"] = header
    env = _git_env(settings, protocol)
    repo = folder / "r"

    def git(*args: str, cwd: Path = repo, given: bytes = b"", size: float = 0.0) -> bytes:
        limit = min(_zip_timeout_for_size(timeout_s, size), seconds())
        return _run(list(args), cwd, env, given, limit)

    options = ["--quiet", "--depth", "1", "--filter=blob:none", "--no-checkout", "--no-tags"]
    options += ["--single-branch", "--template=", *(["--branch", branch] if branch else [])]
    git("clone", *options, "--", url, str(repo), cwd=folder)
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("* -text -ident !eol !filter !working-tree-encoding\n")
    # "100644 blob <id>\t<path>"; not a symbolic link (120000) or submodule
    ids = {
        m[2]: m[1]
        for entry in git("ls-tree", "-r", "-z", "HEAD").split(b"\0")
        if (m := re.fullmatch(rb"100[0-7]{3} blob ([0-9a-f]+)\t(.*)", entry, re.DOTALL))
    }
    names = [os.fsencode(w.path.replace("\\", "/").lstrip("/")) for w in wanted]
    todo = [i for i, name in enumerate(names) if name in ids]
    if not todo:
        raise _GitError("none of the files are in the repository")
    git("read-tree", "HEAD")
    sizes = [0.0 if math.isnan(wanted[i].size) else wanted[i].size for i in todo]
    part_of = dict(zip(todo, (total // part_bytes for total in accumulate(sizes)), strict=True))
    for _, group in groupby(todo, key=part_of.__getitem__):
        part = list(group)
        size = sum(s for i, s in zip(todo, sizes, strict=True) if part_of[i] == part_of[part[0]])
        here = list(dict.fromkeys(names[i] for i in part))
        git(
            *("-c", "fetch.negotiationAlgorithm=noop", "fetch", "--quiet", "origin", "--no-tags"),
            *("--no-write-fetch-head", "--recurse-submodules=no", "--filter=blob:none", "--stdin"),
            given=b"".join(ids[name] + b"\n" for name in here),
            size=size,
        )
        # prints "<temporary name>\t<path>" for each file
        made = git(
            *("checkout-index", "--temp", "-z", "--stdin"),
            given=b"".join(name + b"\0" for name in here),
            size=size,
        )
        temporary = {
            path: repo / os.fsdecode(name)
            for name, _, path in (entry.partition(b"\t") for entry in made.split(b"\0") if entry)
        }
        last = {names[i]: i for i in part}  # two rows can be the same file
        for i in part:
            source = temporary.get(names[i])
            if source is not None and _place(source, wanted[i], move=last[names[i]] == i):
                yield i
        for source in temporary.values():
            source.unlink(missing_ok=True)


def _place(source: Path, file: GitFile, move: bool) -> bool:
    """Put a fetched file in its place, by way of ``<dest>.part``, when it has its listed size."""
    from metacheck.archives.download import _dir_create

    if not source.is_file() or source.stat().st_size != (
        source.stat().st_size if math.isnan(file.size) else file.size
    ):
        return False
    half = f"{file.dest}.part"
    try:
        _dir_create(os.path.dirname(file.dest))
        if move:  # faster than copying thousands of files
            shutil.move(source, half)
        else:
            shutil.copyfile(source, half)
        os.replace(half, file.dest)
    except OSError:
        return False
    return True
