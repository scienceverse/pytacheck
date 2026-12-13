"""The R engine: R metacheck's own checks on a paper, shown with pytacheck's report.

The checks run in R metacheck, in an ``Rscript`` subprocess per run (``run.R`` next to this
file). Its module outputs come back as canonical JSON (``canonical.R``, the parity tooling's
encoder) and become :class:`~metacheck.module.ModuleOutput` objects, so pytacheck's report
renderer shows them as it shows its own. Reading the paper stays shared: R reads the same
bibr JSON or GROBID XML file that pytacheck read.

Nothing here needs a Python package beyond pytacheck's own; ``pip install "metacheck[r]"``
only names the choice. What it needs is R with the metacheck R package installed:

* ``METACHECK_R_ENGINE_RSCRIPT``: the ``Rscript`` to use (else ``METACHECK_RSCRIPT``, else
  the first ``Rscript`` on ``PATH``);
* ``pytacheck r-engine`` says whether it works, and which versions it found.

A run is a separate process: R's start and ``library(metacheck)`` cost a few seconds, an R
error or crash cannot take the caller down, and a run is ended cleanly at its time limit,
when ``stop()`` says so, when :func:`stop_runs` says the server is stopping, or when the
process that started it is terminated.

Each run has a folder of its own (``METACHECK_R_RUN_DIR``, else the temporary folder): the
request, a copy of the paper (in ``paper/``, under its own name), the runner and R's
``TMPDIR``. When a run ends, every process it started is ended too, also those that left R's
session (processx starts its children with ``setsid()``), and only then is R's result read,
without following a link and only up to :data:`RESULT_MAX_BYTES`. R's error output is read
from a pipe, of which only the end is kept.

Isolation (docs/R_ENGINE.md): with ``METACHECK_R_RUN_USER`` (one user per R run at a time,
separated by commas) a server that runs as root hands each run's folder to a run user and
starts the configured ``Rscript``, a wrapper that drops to that user, with only the locale,
``PATH`` and ``R_*`` variables of its environment. Before and after each run every process
of the run user is ended, all at once (``kill(-1)`` as that user), and no run starts while
one is left. A run user belongs to one process at a time, by a lock file of its own in the run
folder (``flock``): a server takes it when it starts and keeps it while it runs, any other
caller for the length of a run, and a run user another process holds is neither run as nor
swept. A server that runs as root without a run user refuses to run R (fail closed).
Without isolation R gets this process's environment, less the server's own keys.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import orjson

from metacheck._env import env_get, env_name, env_names
from metacheck._logging import get_logger

__all__ = [
    "CHECKLIST_MAX_BYTES",
    "CHECKLIST_SECONDS",
    "ENGINES",
    "REPORT_STYLES",
    "REPOSITORY_MODULES",
    "RESULT_MAX_BYTES",
    "Isolation",
    "REngineBusy",
    "REngineError",
    "REngineInfo",
    "REngineStopped",
    "REngineTimeout",
    "REngineUnavailable",
    "RRun",
    "allow_runs",
    "available",
    "check_isolation",
    "checklist_max_bytes",
    "claim_run_users",
    "info",
    "isolation",
    "known_info",
    "paper_file",
    "release_run_users",
    "remove_left_runs",
    "report_version",
    "rscript",
    "run",
    "run_repository",
    "run_user_count",
    "shutdown",
    "stop_runs",
    "stopping",
    "sweep_run_users",
]

LOG = get_logger("rengine")
#: the engines a run can use; "python" is pytacheck's own modules
ENGINES = ("python", "r")
#: the report styles a paper check run can request ("checklist" renders R metacheck's own page)
REPORT_STYLES = ("pytacheck", "checklist")
#: the repository modules run for a data package (what R's ``report_repository()`` runs)
REPOSITORY_MODULES = ("repo_check", "code_check", "data_check", "codebook_check")
#: seconds a version check may take (R and library(metacheck) start in a few)
INFO_TIMEOUT = 60.0
#: the most bytes of R's result that are read back (a paper's result is a few hundred kB; the
#: result is parsed in this process, as root on an isolated server, so the cap stays small)
RESULT_MAX_BYTES = 16 * 1024 * 1024
#: default maximum UTF-8 byte size of an R checklist HTML report (8 MiB)
CHECKLIST_MAX_BYTES = 8 * 1024 * 1024
#: the most seconds Pandoc may take to make an R checklist page (also bounded by what is left
#: of the run's time limit): a page that takes longer falls back to pytacheck's layout
CHECKLIST_SECONDS = 30
#: the last characters of R's error output kept in an error message
_STDERR_TAIL = 2000
#: the most bytes of R's error output kept while R runs (it is read from a pipe as R writes)
_ERRORS_KEPT = 64 * 1024
#: the start of the name of each run's folder (for a run user, then its uid: _run_prefix)
_RUN_PREFIX = "metacheck-r-"
#: the settings that are the server's own keys: R never gets them, isolated or not
_SERVER_ONLY = ("API_KEY", "APP_TOKENS")
#: seconds the processes of a run get to be gone once they are killed
_SWEEP_SECONDS = 10.0
#: seconds the helper that signals every process of a run user (with that user's uid) may take
_HELPER_SECONDS = 5.0
#: seconds it may take when it is tried again, once a process of the user has stopped it
_HELPER_RETRY_SECONDS = 1.0
#: seconds the processes of a run user are stopped and killed from here (:func:`_stop_then_kill`)
#: before the helper is tried again
_FALLBACK_SECONDS = 1.0
#: the variables an isolated run's Rscript (a wrapper that clears them again) is given
_PASSED = re.compile(r"(?:PATH|LANG|LANGUAGE|LC_[A-Z]+|TZ|R_[A-Za-z0-9_]+)\Z")
_LINUX = sys.platform.startswith("linux")
_HERE = Path(__file__).resolve().parent
RUNNER = _HERE / "run.R"
#: the files a run needs next to each other: the runner and its encoder
_BRIDGE = ("run.R", "canonical.R")
#: structured per-module progress line prefix written by run.R on stderr when progress=TRUE
_PROGRESS_PREFIX = b"PYTACHECK_PROGRESS "
_PROGRESS_EVENTS = frozenset({"module_start", "module_complete", "module_error"})


class REngineError(RuntimeError):
    """The R engine could not run the checks (the message says why)."""


class REngineUnavailable(REngineError):
    """No R, or no metacheck R package, to run the checks with; or R would run unisolated as
    root (see :func:`check_isolation`)."""


class REngineTimeout(REngineError):
    """The R run took longer than its time limit and was ended."""


class REngineStopped(REngineError):
    """The R run was stopped (``stop()`` said so, or the server is stopping)."""


class REngineBusy(REngineError):
    """Every run user was busy for longer than the run could wait."""


class _NotEnded(REngineError):
    """A process an R run started could not be ended (its run user is held meanwhile)."""


class _NotHeld(REngineUnavailable):
    """Another process holds every run user this one could run R as (never kept: it may end,
    and a server takes a run user once it is free: :func:`_reclaim`)."""


class _Unanswered(REngineUnavailable):
    """R did not answer its version check: it took longer than :data:`INFO_TIMEOUT`, or left a
    process that could not be ended. Kept until *until* (:func:`time.monotonic`), so that an R
    that hangs is not started again by every request, and then asked again (it may only have
    been slow)."""

    def __init__(self, message: str, until: float) -> None:
        super().__init__(message)
        self.until = until


@dataclass(frozen=True)
class REngineInfo:
    """What the R engine runs with."""

    rscript: str
    r_version: str
    metacheck_version: str
    #: the modules this R metacheck has (its ``inst/modules``)
    modules: tuple[str, ...]
    #: the commit R metacheck was installed from (``RemoteSha`` of its DESCRIPTION), or ""
    metacheck_commit: str = ""


@dataclass
class RRun:
    """The module outputs of one R run, by module, in the order R gave them."""

    outputs: Any  # metacheck.report.report.ReportOutput
    metacheck_version: str
    r_version: str
    seconds: float
    metacheck_commit: str = ""
    #: the checklist page (sanitized) when requested and built, else None
    report_html: str | None = None
    #: warning/reason when checklist rendering failed or exceeded the size cap, else None
    report_error: str | None = None
    #: seconds spent rendering the checklist report in R, if attempted
    report_seconds: float | None = None


@dataclass(frozen=True)
class Isolation:
    """How R runs are kept apart from this process.

    ``users`` are the run users (``METACHECK_R_RUN_USER``, separated by commas), one for each
    R run at a time; ``run_dir`` is where the runs' folders are made (``METACHECK_R_RUN_DIR``).
    Without run users R runs as this process's user.
    """

    users: tuple[str, ...] = ()
    run_dir: Path | None = None

    @property
    def on(self) -> bool:
        """Whether R runs as a run user."""
        return bool(self.users)


@dataclass(frozen=True)
class _RunUser:
    name: str
    uid: int
    gid: int


def rscript() -> str | None:
    """The ``Rscript`` of the R engine, or ``None`` when there is none."""
    return env_get("R_ENGINE_RSCRIPT") or env_get("RSCRIPT") or shutil.which("Rscript")


def checklist_max_bytes() -> int:
    """Maximum UTF-8 byte size of an R checklist HTML report (``METACHECK_R_CHECKLIST_MAX_BYTES``,
    default 8 MiB). Non-positive or invalid values fall back to the default with a warning."""
    raw = (env_get("R_CHECKLIST_MAX_BYTES") or "").strip()
    if not raw:
        return CHECKLIST_MAX_BYTES
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0:
        LOG.warning(
            "%s is not a positive number of bytes; %d is used",
            env_name("R_CHECKLIST_MAX_BYTES"),
            CHECKLIST_MAX_BYTES,
        )
        return CHECKLIST_MAX_BYTES
    return value


def isolation() -> Isolation:
    """The isolation configured in the environment (read at each call)."""
    names = (env_get("R_RUN_USER") or "").split(",")
    users = tuple(dict.fromkeys(name.strip() for name in names if name.strip()))
    folder = (env_get("R_RUN_DIR") or "").strip()
    return Isolation(users, Path(folder) if folder else None)


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def check_isolation(iso: Isolation | None = None) -> Isolation:
    """*iso* (default: :func:`isolation`), once R may run with it.

    Fails closed: raises :class:`REngineUnavailable` when this process runs as root and no run
    user is set (R would read strangers' files as root), and when run users are set but cannot
    be used: not on Linux, not running as root (only root hands a folder to another user), a
    run user that does not exist, is root, is in root's group, is this process's own user, is
    the system's shared ``nobody`` (every process of a run user is ended before and after each
    run) or is in its group 65534 (the group of the helper that ends them), two names of one
    user, a run folder that is missing, not root's own, writable by others, inside a folder
    another user may change or out of the run users' reach; and, in a server that holds its run
    users (:func:`claim_run_users`), when it holds none of them (another process holds each
    one: checked at each call, as the rest).
    """
    iso = _check_settings(isolation() if iso is None else iso)
    if iso.on:
        users = [_run_user(name) for name in iso.users]
        with _SLOTS:
            if _SERVERS and not any(user.uid in _CLAIMED for user in users):
                _reclaim(users, iso.run_dir)
                if not any(user.uid in _CLAIMED for user in users):
                    raise _NotHeld(
                        f"This server holds none of its run users ({env_name('R_RUN_USER')}): "
                        "another process holds each of them; it takes one once that process has "
                        "let go of it (docs/R_ENGINE.md, Isolation)"
                    )
    return iso


def _check_settings(iso: Isolation) -> Isolation:
    """*iso*, once its settings are usable (:func:`check_isolation`, but for the run users
    this process holds)."""
    users_var, dir_var = env_name("R_RUN_USER"), env_name("R_RUN_DIR")
    if not iso.on:
        if _is_root():
            raise REngineUnavailable(
                f"R would run as root: set {users_var} to an unprivileged user to run R as, "
                f"and {dir_var} (docs/R_ENGINE.md, Isolation)"
            )
        return iso
    if not _LINUX:
        raise REngineUnavailable(f"{users_var} needs Linux")
    if not _is_root():
        raise REngineUnavailable(
            f"{users_var} needs this server to run as root, to hand each run's folder to the run user"
        )
    if iso.run_dir is None:
        raise REngineUnavailable(
            f"{users_var} needs {dir_var}: a folder of root's, writable only by root and open "
            "to others (mode 0711), for the runs' folders"
        )
    _check_run_dir(iso.run_dir)
    seen: dict[int, str] = {}
    for name in iso.users:
        user = _run_user(name)
        if user.uid in seen:
            raise REngineUnavailable(
                f"The run users {seen[user.uid]!r} and {name!r} ({users_var}) are one user "
                f"(uid {user.uid}): each R run at a time needs a user of its own"
            )
        seen[user.uid] = name
    return iso


def _check_run_dir(folder: Path) -> None:
    var = env_name("R_RUN_DIR")
    if not folder.is_absolute():
        raise REngineUnavailable(f"{var} must be an absolute path")
    try:
        os.mkdir(folder, 0o711)
    except FileExistsError:
        pass
    except OSError as exc:
        raise REngineUnavailable(f"{var} ({folder}) could not be made: {exc.strerror}") from exc
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode):
        raise REngineUnavailable(f"{var} ({folder}) is not a folder (a link is not followed)")
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise REngineUnavailable(f"{var} ({folder}) must belong to root and be writable only by it")
    for parent in (folder, *folder.parents):
        found = os.stat(parent)
        if not found.st_mode & 0o001:
            raise REngineUnavailable(
                f"The run users cannot reach {var} ({folder}): {parent} is not open to others"
            )
        # no one else may rename or replace a folder on the way (a sticky folder, as /tmp,
        # lets no one move what is not theirs)
        if parent != folder and (
            found.st_uid not in (0, os.geteuid())
            or (found.st_mode & 0o022 and not found.st_mode & stat.S_ISVTX)
        ):
            raise REngineUnavailable(
                f"{var} ({folder}) is inside {parent}, which another user may change: each "
                "folder on the way must belong to root and be writable only by it"
            )


#: the uid and gid of the system's shared unprivileged user (nobody, nogroup)
_NOBODY = 65534


def _run_user(name: str) -> _RunUser:
    import pwd  # Unix only; isolation is Linux only

    var = env_name("R_RUN_USER")
    try:
        entry = pwd.getpwnam(name)
    except KeyError:
        raise REngineUnavailable(f"The run user {name!r} ({var}) does not exist") from None
    if entry.pw_uid in {0, os.getuid(), os.geteuid()} or entry.pw_gid == 0:
        raise REngineUnavailable(
            f"The run user {name!r} ({var}) must be an unprivileged user of its own, not in "
            "root's group: every process of it is ended before and after each run"
        )
    if name == "nobody" or _NOBODY in (entry.pw_uid, entry.pw_gid):
        raise REngineUnavailable(
            f"The run user {name!r} ({var}) is the system's shared user: every process of a run "
            "user is ended before and after each run, so it must be a user of its own"
        )
    if _NOBODY in os.getgrouplist(name, entry.pw_gid):
        raise REngineUnavailable(
            f"The run user {name!r} ({var}) is in the group {_NOBODY} (nogroup), in which the "
            "helper that ends a run user's processes runs so that none of them can trace it: "
            "a run user must not be in that group"
        )
    return _RunUser(name, entry.pw_uid, entry.pw_gid)


def run_user_count(iso: Isolation | None = None) -> int:
    """How many users the run users of *iso* (default: :func:`isolation`) are: names of one
    uid count once. A name that is no user counts as one (:func:`check_isolation` refuses it)."""
    iso = isolation() if iso is None else iso
    try:
        import pwd
    except ImportError:  # not Unix: isolation is refused anyway
        return len(iso.users)
    found: set[int | str] = set()
    for name in iso.users:
        try:
            found.add(pwd.getpwnam(name).pw_uid)
        except KeyError:
            found.add(name)
    return len(found)


#: the run users taken by a run of this process, and what tells a waiting run one is free
_SLOTS = threading.Condition()
_BUSY: set[str] = set()
#: the run users a process of which could not be ended: taken last, and a run starts as one
#: only once it has no process left (checked before every run)
_HELD: set[str] = set()
#: the run users this process holds, by uid: the descriptor of the lock file it holds open, and
#: how many holders of this process share it (servers, runs); the lock goes with the last one
_CLAIMED: dict[int, list[int]] = {}
#: the uids each server of this process holds (:func:`claim_run_users`): while there is one,
#: runs run only as the run users it holds
_SERVERS: list[tuple[int, ...]] = []
#: the name of a run user's lock file in the run folder (by uid: a run user is its uid)
_LOCK_NAME = "run-user-{uid}.lock"
#: seconds between two tries of a server to take a run user another process held (:func:`_reclaim`)
_RECLAIM_SECONDS = 5.0
#: when a server of this process last tried to take each run user it does not hold, by uid
_TRIED: dict[int, float] = {}
#: the run users a server of this process took while it ran, by uid, whose run folders left by
#: the process that held them before are still to be removed (before their first run)
_FRESH: set[int] = set()


def _hold(name: str, held: bool = True) -> None:
    with _SLOTS:
        if held:
            _HELD.add(name)
        else:
            _HELD.discard(name)


def _claim(user: _RunUser, run_dir: Path | None) -> int | None:
    """Take the lock of *user* in *run_dir* for this process (or count one more holder of it,
    when this process has it): ``None`` once held, else the pid of the process that holds it
    (0 when that is not known). Called under :data:`_SLOTS`.

    The lock is an ``flock`` on a file of root's in the run folder, which only root may write
    to, so no run user can take or replace it. It belongs to the open file: the kernel lets it
    go when the process ends, however it ends, and a process R or a helper starts never has it
    (the file is closed on exec, and in a forked child: :func:`_forget_claims`).
    """
    known = _CLAIMED.get(user.uid)
    if known is not None:
        known[1] += 1
        return None
    if run_dir is None:
        raise REngineUnavailable(f"{env_name('R_RUN_USER')} needs {env_name('R_RUN_DIR')}")
    import fcntl  # Unix only; isolation is Linux only

    name = _LOCK_NAME.format(uid=user.uid)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        folder = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
        try:
            fd = os.open(name, flags, 0o600, dir_fd=folder)
        finally:
            os.close(folder)
    except OSError as exc:
        LOG.error("Cannot open the lock of the run user %s (%s): %s", user.name, name, exc)
        return 0
    try:
        found = os.fstat(fd)
        if not stat.S_ISREG(found.st_mode) or found.st_uid != os.geteuid():
            raise OSError(f"{name} is not a plain file of this server's user")
        if found.st_mode & 0o077:
            # another user may have opened it, and may hold the lock through it: made private
            # here, and taken only at a later try (and only if no one holds it then)
            os.fchmod(fd, 0o600)
            raise OSError(
                f"{name} could be opened by other users (mode {stat.S_IMODE(found.st_mode):04o}): "
                "it is made private (0600) and taken at a later try"
            )
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        holder = os.pread(fd, 32, 0).decode("ascii", errors="replace").strip()
        os.close(fd)
        return int(holder) if holder.isdigit() else 0
    except OSError as exc:
        os.close(fd)
        LOG.error("Cannot take the lock of the run user %s (%s): %s", user.name, name, exc)
        return 0
    # who holds it, for the log of a process that cannot take it
    with contextlib.suppress(OSError):
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"{os.getpid()}\n".encode(), 0)
    _CLAIMED[user.uid] = [fd, 1]
    return None


def _unclaim(uid: int) -> None:
    """One holder of this process fewer for the run user *uid*; the last lets go of its lock.
    Called under :data:`_SLOTS`."""
    known = _CLAIMED.get(uid)
    if known is None:
        return
    known[1] -= 1
    if known[1] <= 0:
        del _CLAIMED[uid]
        with contextlib.suppress(OSError):
            os.ftruncate(known[0], 0)
        with contextlib.suppress(OSError):
            os.close(known[0])  # lets go of the lock


def _forget_claims() -> None:
    """In a child forked from this process (and not exec'd): close its copies of the lock
    files, so that a child that outlives this process does not keep the next server from its
    run users. Closing a copy lets go of nothing: the parent's descriptor still holds the lock."""
    for fd, _holders in _CLAIMED.values():
        with contextlib.suppress(OSError):
            os.close(fd)
    _CLAIMED.clear()
    _SERVERS.clear()
    _TRIED.clear()
    _FRESH.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_claims)


def claim_run_users() -> tuple[str, ...]:
    """For a server that starts: take the lock of each run user no other process holds, and
    keep them until :func:`release_run_users` (or until this process ends); the names held.

    While a server of this process holds them, its runs run only as the run users it holds, and
    :func:`sweep_run_users` and :func:`remove_left_runs` touch only those: a run user another
    server holds (one that shares the run folder) is skipped, with an error in the log, and
    taken once that process has let go of it (:func:`_reclaim`: tried again when a run needs a
    run user, at most every few seconds). A server that holds none cannot run R meanwhile
    (:func:`check_isolation` says so; the API answers 503 ``engine_unavailable``) and runs
    Python's checks as before. Without isolation, not as root or not on Linux it holds nothing
    (and needs nothing).
    """
    iso = isolation()
    taken: list[tuple[str, int]] = []
    if iso.on and _LINUX and _is_root():
        try:
            _check_settings(iso)
            users = [_run_user(name) for name in iso.users]
        except REngineUnavailable:
            users = []  # every R run says why
        with _SLOTS:
            for user in users:
                holder = _claim(user, iso.run_dir)
                if holder is None:
                    taken.append((user.name, user.uid))
                else:
                    LOG.error(
                        "The run user %s (%s) is held by another process%s: this server does not "
                        "run R as it, nor end its processes, until that process lets go of it",
                        user.name,
                        env_name("R_RUN_USER"),
                        f" (taken by pid {holder})" if holder else "",
                    )
        if users and not taken:
            LOG.error(
                "This server holds none of its run users (%s): the R engine is unavailable "
                "(engine=r is a 503 engine_unavailable); Python's checks run",
                env_name("R_RUN_USER"),
            )
    with _SLOTS:
        _SERVERS.append(tuple(uid for _name, uid in taken))
    return tuple(name for name, _uid in taken)


def release_run_users() -> None:
    """For a server that has stopped (after :func:`shutdown`): let go of the run users
    :func:`claim_run_users` took, and those it took later (:func:`_reclaim`)."""
    with _SLOTS:
        if _SERVERS:
            for uid in _SERVERS.pop():
                _unclaim(uid)
                _FRESH.discard(uid)
        _SLOTS.notify_all()


def _reclaim(users: Sequence[_RunUser], run_dir: Path | None) -> None:
    """For a server of this process: try again to take each run user of *users* it does not
    hold, at most every :data:`_RECLAIM_SECONDS` seconds (another process held it when the
    server started, and may have let go of it since: a server that was stopping, a run outside
    a server). A run user taken here is the server's until it stops, as one it took when it
    started; the run folders the other process left of it are removed before its first run
    (:func:`_remove_runs_left_of`). Called under :data:`_SLOTS`; takes no lock that waits."""
    if not _SERVERS:
        return
    now = time.monotonic()
    for user in users:
        tried = _TRIED.get(user.uid)
        if user.uid in _CLAIMED or (tried is not None and now - tried < _RECLAIM_SECONDS):
            continue
        _TRIED[user.uid] = now
        if _claim(user, run_dir) is None:
            _SERVERS[-1] = (*_SERVERS[-1], user.uid)
            _FRESH.add(user.uid)
            LOG.warning(
                "The run user %s (%s) is free now: this server holds it, and runs R as it",
                user.name,
                env_name("R_RUN_USER"),
            )


def _remove_runs_left_of(user: _RunUser, run_dir: Path | None) -> None:
    """Once, for a run user a server took while it ran (:func:`_reclaim`), before the first run
    as it (its processes have been ended): remove the run folders the process that held it
    before left (copies of strangers' papers)."""
    with _SLOTS:
        if user.uid not in _FRESH:
            return
        _FRESH.discard(user.uid)
    removed = _remove_runs(run_dir, (_run_prefix(user.uid),))
    if removed:
        LOG.warning("Removed %d run folder(s) of the run user %s left behind", removed, user.name)


def _holds(uid: int) -> bool:
    with _SLOTS:
        return uid in _CLAIMED


@contextlib.contextmanager
def _run_user_slot(
    iso: Isolation, wait: float | None, stop: Callable[[], bool] | None
) -> Iterator[_RunUser | None]:
    """A run user that no other run of this process has (``None`` without isolation): the
    sweep after a run ends every process of its user, so two runs never share one. A user
    that is held (:data:`_HELD`) is taken only when no other is free.

    Only a run user this process holds is taken: in a server, one it took when it started
    (:func:`claim_run_users`); elsewhere, one whose lock this run takes for itself and lets go
    of when it ends. Raises :class:`REngineUnavailable` when another process holds every one
    of them (and none is busy with a run of this process, which could be waited for)."""
    if not iso.on:
        yield None
        return
    users = [_run_user(name) for name in iso.users]
    deadline = None if wait is None else time.monotonic() + wait
    with _SLOTS:
        while True:
            if _stopping:
                raise REngineStopped(_STOPPED)
            taken, own = _take(users, iso.run_dir)
            if taken is not None:
                break
            if not any(user.name in _BUSY for user in users):
                raise _NotHeld(
                    f"Another process holds every run user ({env_name('R_RUN_USER')}): R runs "
                    "only as a run user no other process holds (docs/R_ENGINE.md, Isolation)"
                )
            if stop is not None and stop():
                raise REngineStopped("The R run was stopped")
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                raise REngineBusy(f"Every run user ({env_name('R_RUN_USER')}) is busy")
            _SLOTS.wait(0.25 if left is None else min(0.25, left))
    try:
        yield taken
    finally:
        with _SLOTS:
            _BUSY.discard(taken.name)
            if own:
                _unclaim(taken.uid)
            _SLOTS.notify_all()


def _take(users: list[_RunUser], run_dir: Path | None) -> tuple[_RunUser | None, bool]:
    """A free run user this process holds, marked busy, and whether this run took its lock for
    itself (no server of this process holds the run users); a held user (:data:`_HELD`) last.
    A server first tries again to take those another process held (:func:`_reclaim`). Called
    under :data:`_SLOTS`."""
    free = [user for user in users if user.name not in _BUSY]
    _reclaim(free, run_dir)  # a server: one another process held may be free now
    for user in sorted(free, key=lambda user: user.name in _HELD):
        if _SERVERS:
            if user.uid not in _CLAIMED:
                continue  # not this server's
            own = False
        elif _claim(user, run_dir) is None:
            own = True
        else:
            continue  # another process holds it
        _BUSY.add(user.name)
        return user, own
    return None, False


#: what R answered, by ``Rscript``: its versions, or why it cannot run metacheck
_INFO: dict[str, REngineInfo | REngineUnavailable] = {}
_INFO_LOCK = threading.Lock()
#: seconds a version check R did not answer is kept as "R unavailable" (:class:`_Unanswered`)
_UNANSWERED_KEPT = 60.0


def info(
    exe: str | None = None, *, refresh: bool = False, wait: float | None = INFO_TIMEOUT
) -> REngineInfo:
    """The versions and modules of the R engine (asked once per ``Rscript``, then kept, as is
    an answer that it cannot run: ``refresh`` asks again).

    Raises :class:`REngineUnavailable` when there is no ``Rscript``, R cannot load metacheck,
    R did not answer within :data:`INFO_TIMEOUT` seconds or left a process that could not be
    ended (kept for :data:`_UNANSWERED_KEPT` seconds only), or R may not run here
    (:func:`check_isolation`, checked at each call and never kept); :class:`REngineBusy` when no
    run user was free within *wait* seconds, and :class:`REngineStopped` when the runs were
    stopped (:func:`stop_runs`).
    """
    exe = exe or rscript()
    if not exe:
        raise _no_rscript()
    check_isolation()
    if not refresh:
        known = _kept(exe)
        if known is not None:
            return known
    try:
        answer = _call({"info": True}, exe=exe, timeout=INFO_TIMEOUT, wait=wait)
    except (REngineBusy, REngineStopped, _NotHeld):
        raise  # says nothing about R: asked again next time
    except (REngineTimeout, _NotEnded) as exc:
        why = (
            f"did not answer its version check within {INFO_TIMEOUT:g} seconds"
            if isinstance(exc, REngineTimeout)
            else "left a process that could not be ended when its version was checked"
        )
        unanswered = _Unanswered(
            f"R {why} (it is asked again after {_UNANSWERED_KEPT:g} seconds)",
            time.monotonic() + _UNANSWERED_KEPT,
        )
        with _INFO_LOCK:
            _INFO[exe] = unanswered
        raise unanswered from exc
    except REngineError as exc:
        failed = exc if isinstance(exc, REngineUnavailable) else None
        if failed is None:
            failed = REngineUnavailable(f"R cannot run metacheck: {exc}")
            failed.__cause__ = exc
        with _INFO_LOCK:
            _INFO[exe] = failed
        raise failed  # noqa: B904 - the cause is set above (or it is this error)
    found = REngineInfo(
        rscript=exe,
        r_version=str(answer.get("r_version") or ""),
        metacheck_version=str(answer.get("metacheck_version") or ""),
        modules=tuple(_strings(answer.get("modules"))),
        metacheck_commit=str(answer.get("metacheck_commit") or ""),
    )
    with _INFO_LOCK:
        _INFO[exe] = found
    return found


def known_info(exe: str | None = None) -> REngineInfo | None:
    """What :func:`info` answers without starting R: the answer it kept (a kept failure is
    raised), or ``None`` when R has to be asked. Raises :class:`REngineUnavailable` as
    :func:`info` does when there is no ``Rscript`` or R may not run here."""
    exe = exe or rscript()
    if not exe:
        raise _no_rscript()
    check_isolation()
    return _kept(exe)


def _kept(exe: str) -> REngineInfo | None:
    with _INFO_LOCK:
        known = _INFO.get(exe)
        if isinstance(known, _Unanswered) and time.monotonic() >= known.until:
            del _INFO[exe]  # asked again
            known = None
    if isinstance(known, REngineUnavailable):
        raise known
    return known


def _no_rscript() -> REngineUnavailable:
    return REngineUnavailable(
        "R was not found: install R and the metacheck R package, or set "
        "METACHECK_R_ENGINE_RSCRIPT to its Rscript"
    )


def available(exe: str | None = None) -> bool:
    """Whether the R engine can run (R found, and it loads metacheck)."""
    try:
        info(exe)
    except REngineError:
        return False
    return True


def report_version(metacheck_version: str, r_version: str) -> str:
    """How a report made from an R run names the versions behind it."""
    from metacheck._version import __version__

    return f"{metacheck_version} (R metacheck on R {r_version}; report by pytacheck {__version__})"


def _r_supports_v13(exe: str | None = None) -> bool:
    """Whether the installed R metacheck natively reads bibr export schema 13.x (>= 0.5.2.40)."""
    try:
        ver_str = info(exe).metacheck_version
    except Exception:
        return False
    parts = [int(p) for p in re.findall(r"\d+", ver_str or "")]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4]) >= (0, 5, 2, 40)


def _is_v13_paper(paper: Any) -> bool:
    info_tbl = paper.get("info") if hasattr(paper, "get") else None
    if (
        info_tbl is None
        or "schema_version" not in getattr(info_tbl, "columns", ())
        or not len(info_tbl)
    ):
        return False
    sv = info_tbl["schema_version"].iloc[0]
    return isinstance(sv, str) and sv.startswith("13.")


def paper_file(paper: Any, folder: str | os.PathLike[str], *, exe: str | None = None) -> Path:
    """*paper* written as a JSON file in *folder*, for R to read: a bibr 12.0/13.0 export for a
    paper read from one, else the paper as metacheck's ``paper_write()`` saves it.

    When *paper* uses bibr schema 13.x and the installed R metacheck predates 0.5.2.40,
    writes a 12.0 compatibility export (preserving mirrored ``eq`` statistics and v12
    ``xref_type`` names) so older R engines can still check v13 papers.
    """
    from metacheck.io.bibr12 import write_bibr12
    from metacheck.papers.io import paper_write

    try:
        if _is_v13_paper(paper) and not _r_supports_v13(exe):
            save_dir = Path(folder).resolve()
            save_dir.mkdir(parents=True, exist_ok=True)
            return write_bibr12(
                paper, save_dir / "paper.json", target_version="12.0", allow_downgrade=True
            )
        return Path(str(paper_write(paper, "paper", folder)))
    except ValueError as exc:
        raise REngineError(f"This paper cannot be handed to R: {exc}") from exc


def _decode_run(
    raw: dict[str, Any],
    start: float,
    *,
    checklist: bool = False,
    report_max_bytes: int | None = None,
    nonce: str | None = None,
) -> RRun:
    from metacheck.rengine._checklist import checklist_page
    from metacheck.rengine._decode import decode, module_output
    from metacheck.report.report import ReportOutput

    parts = _parts(raw)
    tables = [decode(t) for t in parts.get("tables", {}).get("v", [])]
    outs = parts.get("outputs") or {"names": [], "v": []}
    outputs = ReportOutput(
        (str(name), module_output(value, tables))
        for name, value in zip(outs.get("names") or [], outs.get("v") or [], strict=True)
    )

    def part(name: str) -> Any:
        return decode(parts[name]) if name in parts else None

    raw_error = part("report_error")
    raw_secs = part("report_seconds")
    report_error = str(raw_error) if isinstance(raw_error, str) and raw_error.strip() else None
    report_seconds: float | None = None
    if isinstance(raw_secs, int | float) and not isinstance(raw_secs, bool):
        secs = float(raw_secs)
        if math.isfinite(secs) and secs >= 0:
            report_seconds = secs

    # the checklist page is only ever handed on sanitized (metacheck.rengine._checklist)
    report_html: str | None = None
    if checklist and report_error is None:
        try:
            report_html = checklist_page(
                part("report_html"), part("report_css"), part("report_title"), nonce=nonce
            )
        except ValueError as exc:
            report_error = str(exc)

    if report_html is not None and report_max_bytes is not None:
        html_bytes = len(report_html.encode("utf-8"))
        if html_bytes > report_max_bytes:
            report_html = None
            report_error = (
                f"rendered checklist report ({html_bytes} bytes) exceeds cap "
                f"({report_max_bytes} bytes)"
            )

    return RRun(
        outputs=outputs,
        metacheck_version=str(decode(parts.get("metacheck_version")) or ""),
        r_version=str(decode(parts.get("r_version")) or ""),
        seconds=time.perf_counter() - start,
        metacheck_commit=str(decode(parts.get("metacheck_commit")) or ""),
        report_html=report_html,
        report_error=report_error,
        report_seconds=report_seconds,
    )


def _copy_tree_no_symlinks(src: Path, dst: Path) -> None:
    """Copy regular files and directories from *src* into *dst*, skipping symlinks and specials."""
    for entry in os.scandir(src):
        if entry.is_symlink():
            continue
        target = dst / entry.name
        if entry.is_dir(follow_symlinks=False):
            target.mkdir(exist_ok=True)
            _copy_tree_no_symlinks(Path(entry.path), target)
        elif entry.is_file(follow_symlinks=False):
            shutil.copyfile(entry.path, target)


def run(
    paper: str | os.PathLike[str],
    modules: Sequence[str],
    *,
    args: Mapping[str, Mapping[str, Any]] | None = None,
    chain: bool = True,
    report_style: str = "pytacheck",
    report_max_bytes: int | None = None,
    timeout: float | None = None,
    stop: Callable[[], bool] | None = None,
    exe: str | None = None,
    wait: float | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> RRun:
    """Run R metacheck's *modules* on the paper file *paper* (bibr JSON or GROBID XML).

    ``chain`` runs them as R's ``report_module_run()`` does (in order, each seeing the earlier
    outputs, sorted by section, as a report); without it each module runs on its own, as R's
    plumber ``POST /check`` runs them. Either way a module that fails is a ``"fail"``
    output. ``args`` are the modules' arguments by module name (JSON values). R reads a copy
    of the paper, made in the run's folder.

    With ``report_style="checklist"``, the modules run once under
    ``metacheck::report_type("checklist")`` and ``run.R`` builds R metacheck's static
    checklist page from those exact outputs, without rendering the paper's text as R
    Markdown: Pandoc makes an HTML fragment (in at most :data:`CHECKLIST_SECONDS`, and in no
    more than what is left of *timeout*), which is sanitized here with a strict allowlist
    before it becomes the page (:mod:`metacheck.rengine._checklist`), up to
    *report_max_bytes* (defaulting to :func:`checklist_max_bytes`). A page that cannot be
    built in time, is unsafe or is too large populates :attr:`RRun.report_error` without
    failing the check run.

    Raises :class:`REngineError` when R cannot read the paper or the run fails as a whole,
    :class:`REngineTimeout` after ``timeout`` seconds, :class:`REngineStopped` as soon as
    ``stop()`` is true, and :class:`REngineBusy` when no run user was free within ``wait``
    seconds (``None``: as long as it takes).
    """
    style = report_style.strip().lower()
    if style not in REPORT_STYLES:
        raise ValueError(
            f"Invalid report_style: {report_style!r}. Available: {', '.join(REPORT_STYLES)}"
        )
    exe = exe or rscript()
    if not exe:
        info(exe)  # raises the "R was not found" error
    start = time.perf_counter()
    request: dict[str, Any] = {
        "modules": list(modules),
        "args": {k: dict(v) for k, v in (args or {}).items() if k in modules},
        "chain": chain,
    }
    cap: int | None = None
    nonce: str | None = None
    if style == "checklist":
        cap = report_max_bytes if report_max_bytes is not None else checklist_max_bytes()
        # run.R marks the modules' text on the page with this: a paper cannot write it
        nonce = secrets.token_hex(16)
        request["report_style"] = "checklist"
        request["checklist_max_bytes"] = cap
        request["checklist_seconds"] = CHECKLIST_SECONDS
        request["checklist_nonce"] = nonce
        if timeout is not None:
            request["time_limit"] = timeout
    if on_progress is not None:
        request["progress"] = True
    raw = _call(
        request,
        exe=str(exe),
        timeout=timeout,
        stop=stop,
        decoded=False,
        paper=paper,
        wait=wait,
        on_progress=on_progress,
    )
    return _decode_run(raw, start, checklist=cap is not None, report_max_bytes=cap, nonce=nonce)


def run_repository(
    repository: str | os.PathLike[str] | Callable[[Path], Path | tuple[Path, str]],
    modules: Sequence[str] = REPOSITORY_MODULES,
    *,
    name: str | None = None,
    args: Mapping[str, Mapping[str, Any]] | None = None,
    timeout: float | Callable[[], float] | None = None,
    stop: Callable[[], bool] | None = None,
    exe: str | None = None,
    wait: float | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> RRun:
    """Run R metacheck's repository *modules* on a local folder or archive, as
    ``metacheck::report_repository()`` does (chained, with ``local_path`` and
    ``local_only = TRUE`` on the first module, and ``metacheck::test_paper()`` as the stand-in
    paper).

    *repository* is a folder (copied into the run's folder without following symlinks), an
    archive (unpacked straight into the run's folder), or a callable ``prepare(pkg_dir)`` that
    populates ``pkg_dir`` inside the run's folder and returns ``base_dir`` (or
    ``(base_dir, package_name)``) before ownership is handed to the run user. *timeout* may be
    a callable evaluated right before R starts (so time spent unpacking counts against a
    deadline, and raising :class:`REngineBusy` stops before R starts).
    """
    exe = exe or rscript()
    if not exe:
        info(exe)  # raises the "R was not found" error
    start = time.perf_counter()

    def _prepare(pkg_dir: Path) -> tuple[Path, str]:
        if callable(repository):
            prepared = repository(pkg_dir)
            if isinstance(prepared, tuple):
                return prepared
            return prepared, name or prepared.name
        source = Path(repository).expanduser()
        if source.is_dir():
            _copy_tree_no_symlinks(source, pkg_dir)
            return pkg_dir, name or source.resolve().name
        from metacheck.datapackage._open import unpack_package

        opened = unpack_package(source, pkg_dir)
        return opened.base_dir, name or opened.name

    request: dict[str, Any] = {
        "mode": "repository",
        "modules": list(modules),
        "args": {k: dict(v) for k, v in (args or {}).items() if k in modules},
    }
    if name:
        request["name"] = name
    if on_progress is not None:
        request["progress"] = True
    raw = _call(
        request,
        exe=str(exe),
        timeout=timeout,
        stop=stop,
        decoded=False,
        prepare_repository=_prepare,
        wait=wait,
        on_progress=on_progress,
    )
    return _decode_run(raw, start)


def _strings(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def _parts(raw: dict[str, Any]) -> dict[str, Any]:
    """The elements of the result list, still encoded."""
    return dict(zip(raw.get("names") or [], raw.get("v") or [], strict=True))


def _env() -> dict[str, str]:
    """The environment of an R run: this one without the server's own keys (the API's bearer
    key, the hosted app's tokens; R reads the other keys as Python does), in a UTF-8 locale
    (papers are UTF-8)."""
    env = dict(os.environ)
    for key in _SERVER_ONLY:
        for name in env_names(key):
            env.pop(name, None)
    if sys.platform != "win32":
        locale = env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or ""
        if "utf-8" not in locale.lower() and "utf8" not in locale.lower():
            env["LC_ALL"] = env["LANG"] = "C.UTF-8"
    return env


def _run_env(user: _RunUser | None, tmp: Path, marker: str) -> dict[str, str]:
    """The environment R starts with: this one, or for a run user only the locale, ``PATH``
    and ``R_*`` (keys and secrets stay here), with R's temporary folder in the run's folder
    and the mark that finds the run's processes."""
    env = _env()
    if user is not None:
        env = {k: v for k, v in env.items() if _PASSED.match(k)}
        env[env_name("R_RUN_USER")] = user.name  # the one user this run is for
    env["TMPDIR"] = str(tmp)
    env[env_name("R_RUN_ID")] = marker
    return env


def _run_prefix(uid: int) -> str:
    """The start of the name of each folder of a run as the run user *uid*."""
    return f"{_RUN_PREFIX}{uid}-"


class _Folder:
    """A run's folder: made by this process, handed to the run user, then read back without
    following a link. Inputs go in before the handover; after the run only R's result is read."""

    def __init__(self, base: Path | None, user: _RunUser | None = None) -> None:
        # a run user's folders are named after it: a server removes only the ones it left of
        # the run users it holds (remove_left_runs)
        prefix = _RUN_PREFIX if user is None else _run_prefix(user.uid)
        self.path = Path(tempfile.mkdtemp(prefix=prefix, dir=base))
        self.fd: int | None = None
        if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY"):
            flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
            self.fd = os.open(self.path, flags)

    def hand_over(self, user: _RunUser) -> None:
        """Give the folder and everything this process wrote in it to *user*, never through a link."""
        dirs = [self.path]
        seen = [self.path]
        while dirs:
            current = dirs.pop()
            for entry in os.scandir(current):
                if entry.is_dir(follow_symlinks=False):
                    sub = Path(entry.path)
                    dirs.append(sub)
                    seen.append(sub)
                else:
                    os.chown(entry.path, user.uid, user.gid, follow_symlinks=False)
        for folder in reversed(seen):
            os.chown(folder, user.uid, user.gid, follow_symlinks=False)

    def read(self, name: str, *, owner: int | None, limit: int) -> bytes | None:
        """The file *name* of the folder, or ``None`` when there is none.

        Raises :class:`REngineError` (which never quotes the file) unless it is a regular
        file with one name, of *owner*, of at most *limit* bytes. It is opened without following
        a link and without waiting on a pipe, so a link R left in its place (to a file only root
        may read) or a FIFO is refused, not read.
        """
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_BINARY", 0)
        try:
            if self.fd is not None:
                fd = os.open(name, flags, dir_fd=self.fd)
            else:
                fd = os.open(self.path / name, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise REngineError(f"R's {name} was refused: it is not a plain file") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise REngineError(f"R's {name} was refused: it is not a plain file")
            if owner is not None and info.st_uid != owner:
                raise REngineError(f"R's {name} was refused: it does not belong to the run's user")
            if info.st_size > limit:
                raise REngineError(f"R's {name} was refused: it is larger than {limit:,} bytes")
            chunks, size = [], 0
            while size <= limit and (chunk := os.read(fd, min(1 << 20, limit + 1 - size))):
                chunks.append(chunk)
                size += len(chunk)
            if size > limit:
                raise REngineError(f"R's {name} was refused: it is larger than {limit:,} bytes")
            return b"".join(chunks)
        finally:
            os.close(fd)

    def remove(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        shutil.rmtree(self.path, ignore_errors=True)


def _call(
    request: dict[str, Any],
    *,
    exe: str,
    timeout: float | Callable[[], float] | None = None,
    stop: Callable[[], bool] | None = None,
    decoded: bool = True,
    paper: str | os.PathLike[str] | None = None,
    prepare_repository: Callable[[Path], tuple[Path, str]] | None = None,
    wait: float | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run ``run.R`` on *request* (with a copy of *paper* or an unpacked repository); its
    result list (decoded, or as canonical JSON)."""
    from metacheck.rengine._decode import decode

    iso = check_isolation()
    if _stopping:
        raise REngineStopped(_STOPPED)
    with _run_user_slot(iso, wait, stop) as user:
        # a run's folder goes only to a run user that has no process left: one that outlived
        # an earlier run would see the next stranger's paper
        if user is not None:
            if not _end_user(user):
                _hold(user.name)
                LOG.error("A process of the run user %s could not be ended", user.name)
                raise REngineBusy(
                    f"The run user {user.name!r} still has a process that could not be ended: "
                    "no R run starts as it until it has none"
                )
            _hold(user.name, False)
            _remove_runs_left_of(user, iso.run_dir)
        folder = _Folder(iso.run_dir, user)
        try:
            data = _run_in(
                folder,
                request,
                exe=exe,
                timeout=timeout,
                stop=stop,
                paper=paper,
                prepare_repository=prepare_repository,
                user=user,
                on_progress=on_progress,
            )
        finally:
            folder.remove()
    try:
        raw: dict[str, Any] = orjson.loads(data)
        parts = _parts(raw)
    except (orjson.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
        raise REngineError("R's result could not be read") from exc
    if user is not None and str(decode(parts.get("effective_user")) or "") != user.name:
        # run.R refuses to run as another user; a result that says otherwise is not R's
        raise REngineUnavailable(
            f"R did not run as the run user {user.name!r}: the Rscript wrapper must drop to it"
        )
    if "error" in parts:
        raise REngineError(str(decode(parts["error"])))
    if not decoded:
        return raw
    return {k: decode(v) for k, v in parts.items()}


def _run_in(
    folder: _Folder,
    request: dict[str, Any],
    *,
    exe: str,
    timeout: float | Callable[[], float] | None,
    stop: Callable[[], bool] | None,
    paper: str | os.PathLike[str] | None,
    prepare_repository: Callable[[Path], tuple[Path, str]] | None,
    user: _RunUser | None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> bytes:
    """Fill *folder*, hand it over, run R in it, end everything R started; R's result."""
    ask = dict(request)
    if user is not None:
        # run.R runs as this user (all its uids), with its group (all its gids) and no group of
        # root's, or not at all
        ask.update(run_user=user.name, run_uid=user.uid, run_gid=user.gid)
    if paper is not None:
        source = Path(paper).resolve()
        # in a folder of its own: the copy keeps the paper's name (R takes a paper's id from
        # it), and no name can clash with the run's own files
        papers = folder.path / "paper"
        papers.mkdir()
        target = papers / source.name
        try:
            shutil.copyfile(source, target)
        except OSError as exc:
            raise REngineError(f"The paper could not be handed to R: {exc.strerror}") from exc
        ask["paper"] = str(target)
    if prepare_repository is not None:
        pkg_root = folder.path / "package"
        pkg_root.mkdir()
        repo_target, pkg_name = prepare_repository(pkg_root)
        resolved_root = pkg_root.resolve()
        resolved_target = repo_target.resolve()
        if not resolved_target.is_relative_to(resolved_root) or not repo_target.is_dir():
            raise REngineError("The package folder could not be handed to R")
        ask["repository"] = str(repo_target)
        ask["name"] = ask.get("name") or pkg_name
    (folder.path / "request.json").write_bytes(orjson.dumps(ask))
    bridge = folder.path / "bridge"  # not the run's own folder, where R also looks for modules
    bridge.mkdir()
    for name in _BRIDGE:
        shutil.copyfile(_HERE / name, bridge / name)
    tmp = folder.path / "tmp"
    tmp.mkdir()
    if user is not None:
        folder.hand_over(user)
    if _stopping:
        raise REngineStopped(_STOPPED)
    if stop is not None and stop():
        raise REngineStopped("The R run was stopped")
    run_timeout = timeout() if callable(timeout) else timeout
    marker = uuid.uuid4().hex
    command = [
        exe,
        "--no-save",
        "--no-restore",
        str(bridge / "run.R"),
        str(folder.path / "request.json"),
        str(folder.path / "result.json"),
    ]
    # R's error output goes to a pipe, of which only the end is kept: R cannot put anything in
    # its place, nor fill this process's memory or disk with it
    try:
        proc = subprocess.Popen(  # noqa: S603 - the configured Rscript, our own script
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            cwd=folder.path,
            env=_run_env(user, tmp, marker),
            **_own_group(),
        )
    except OSError as exc:
        raise REngineUnavailable(f"R could not be started ({exe}): {exc}") from exc
    allowed_modules = (
        frozenset(str(m) for m in (request.get("modules") or ()))
        if on_progress is not None
        else None
    )
    errors = _ErrorTail(
        proc.stderr,  # type: ignore[arg-type]
        on_progress=on_progress,
        allowed_modules=allowed_modules,
    )
    mark = f"{env_name('R_RUN_ID')}={marker}".encode()
    token = object()
    with _ACTIVE_LOCK:
        _ACTIVE.add(token)
    try:
        with _ended_with_parent(lambda: _end_run(proc, mark, user)):
            try:
                _wait(proc, run_timeout, stop)
            finally:
                ended = _end_run(proc, mark, user)
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE.discard(token)
    if not ended:
        raise _NotEnded("A process the R run started could not be ended")
    if on_progress is not None:
        errors.wait()
    owner = user.uid if user is not None else (os.geteuid() if hasattr(os, "geteuid") else None)
    data = folder.read("result.json", owner=owner, limit=RESULT_MAX_BYTES)
    if data is None:
        tail = errors.text()
        raise REngineError(
            f"R ended without a result (exit status {proc.returncode})"
            + (f": {tail}" if tail else "")
        )
    return data


def _parse_progress_line(
    line: bytes, allowed_modules: frozenset[str] | None
) -> dict[str, Any] | None:
    """Parse one ``PYTACHECK_PROGRESS <json>`` line from run.R's stderr, else None."""
    if not line.startswith(_PROGRESS_PREFIX):
        return None
    raw = line[len(_PROGRESS_PREFIX) :].strip()
    if not raw:
        return None
    try:
        payload = orjson.loads(raw)
    except (orjson.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    event = payload.get("event")
    module = payload.get("module")
    completed = payload.get("completed")
    total = payload.get("total")
    if event not in _PROGRESS_EVENTS or not isinstance(module, str) or not module:
        return None
    if allowed_modules is not None and module not in allowed_modules:
        return None
    if (
        isinstance(completed, bool)
        or not isinstance(completed, int)
        or isinstance(total, bool)
        or not isinstance(total, int)
        or completed < 0
        or total < 0
    ):
        return None
    parsed: dict[str, Any] = {
        "event": event,
        "module": module,
        "completed": completed,
        "total": total,
    }
    status = payload.get("status")
    if isinstance(status, str) and status:
        parsed["status"] = status
    summary_text = payload.get("summary_text")
    if isinstance(summary_text, str):
        parsed["summary_text"] = summary_text
    error = payload.get("error")
    if isinstance(error, str) and error:
        parsed["error"] = error
    return parsed


class _ErrorTail:
    """R's error output, read from its pipe while R runs; only the last :data:`_ERRORS_KEPT`
    bytes are kept, however much R writes. When *on_progress* is set, structured
    ``PYTACHECK_PROGRESS`` lines are parsed and forwarded as they arrive."""

    def __init__(
        self,
        stream: IO[bytes],
        *,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        allowed_modules: frozenset[str] | None = None,
    ) -> None:
        self._data = bytearray()
        self._lock = threading.Lock()
        self._on_progress = on_progress
        self._allowed_modules = allowed_modules
        self._thread = threading.Thread(
            target=self._drain, args=(stream,), name="rengine-stderr", daemon=True
        )
        self._thread.start()

    def _append(self, chunk: bytes) -> None:
        with self._lock:
            self._data += chunk
            if len(self._data) > 2 * _ERRORS_KEPT:
                del self._data[:-_ERRORS_KEPT]

    def _handle_line(self, line: bytes) -> None:
        if self._on_progress is not None:
            parsed = _parse_progress_line(line, self._allowed_modules)
            if parsed is not None:
                with contextlib.suppress(Exception):
                    self._on_progress(parsed)
                return
        self._append(line + b"\n")

    def _drain(self, stream: IO[bytes]) -> None:
        try:
            fd = stream.fileno()
            if self._on_progress is None:
                while chunk := os.read(fd, 1 << 16):
                    self._append(chunk)
                return
            pending = bytearray()
            while chunk := os.read(fd, 1 << 16):
                pending += chunk
                while True:
                    nl = pending.find(b"\n")
                    if nl < 0:
                        break
                    line = bytes(pending[:nl]).rstrip(b"\r")
                    del pending[: nl + 1]
                    self._handle_line(line)
                if pending and (
                    len(pending) > _ERRORS_KEPT
                    or not (
                        _PROGRESS_PREFIX.startswith(pending) or pending.startswith(_PROGRESS_PREFIX)
                    )
                ):
                    self._append(bytes(pending))
                    pending.clear()
            if pending:
                line = bytes(pending).rstrip(b"\r")
                parsed = _parse_progress_line(line, self._allowed_modules)
                if parsed is not None:
                    with contextlib.suppress(Exception):
                        self._on_progress(parsed)
                else:
                    self._append(bytes(pending))
        except (OSError, ValueError):
            pass
        finally:
            # closed only here: a process that outlived the run may still hold the pipe, and
            # its descriptor must not be reused while this thread reads it
            with contextlib.suppress(OSError):
                stream.close()

    def wait(self, timeout: float = 2.0) -> None:
        """Wait for the stderr reader thread to finish draining the pipe."""
        self._thread.join(timeout)

    def text(self, wait: float = 2.0) -> str:
        """The last characters of R's error output (once the pipe has ended, or after *wait*
        seconds)."""
        self._thread.join(wait)
        with self._lock:
            data = bytes(self._data[-_ERRORS_KEPT:])
        return data.decode("utf-8", errors="replace")[-_STDERR_TAIL:].strip()


def _own_group() -> dict[str, Any]:
    """Start R in a process group of its own, so that ending it ends what it started."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _end(proc: subprocess.Popen[bytes]) -> None:
    """End R and every process of its group, also once R has ended: a process it started in
    its group may still run."""
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.poll() is not None:
        return
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(5)


# -- ending every process of a run (Linux: /proc) -------------------------------------
#
# Killing R's process group misses what left it: processx (callr, and data_check's helpers)
# starts each child with setsid(). So a run's processes are found three ways: R's descendants
# while R still runs, every process that carries the run's mark in its environment (what R
# starts inherits it), and, for a run user, every process of that user.
#
# A run user's processes are not looked for one by one: a process that forks and exits in a
# loop has a new pid by the time /proc is read again. They are all sent SIGKILL at once, by
# kill(-1) as the run user: the kernel signals every process of the user in one pass, and a
# fork under way when the signal comes fails, so none of them can start another process.
# Only then does /proc show whether they have ended. That helper runs with the run user's uid
# (whom a process may signal goes by uid), so a process of the user can stop or kill it: they
# are then stopped and killed from here, pass after pass (_stop_then_kill), and the helper is
# tried again. It runs in a group of its own (_HELPER_GID), so that no process of the user can
# trace it or reach into its memory, and so change what it does or the status it exits with:
# without privileges, Linux lets a process trace another only when the other's user and group
# ids are all its own. A look at /proc that finds none of them proves nothing by itself (a
# process that keeps changing its pid is missed by every look), so the run user counts as
# having no process left only right after a helper that signalled them all at once has ended.


def _pids() -> list[int]:
    try:
        return [int(name) for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return []


def _stat_fields(pid: int) -> list[str] | None:
    """The fields of ``/proc/<pid>/stat`` after the command's name (state first)."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    fields = data.rsplit(b")", 1)[-1].decode("ascii", errors="replace").split()
    return fields if len(fields) >= 20 else None


def _gone(fields: list[str] | None) -> bool:
    return fields is None or fields[0] in ("Z", "X", "x")  # a zombie has ended


def _descendants(root: int) -> list[tuple[int, str]]:
    """``(pid, start time)`` of every descendant of *root*."""
    children: dict[int, list[int]] = {}
    starts: dict[int, str] = {}
    for pid in _pids():
        fields = _stat_fields(pid)
        if fields is not None:
            children.setdefault(int(fields[1]), []).append(pid)
            starts[pid] = fields[19]
    found: list[tuple[int, str]] = []
    todo = [root]
    while todo:
        for child in children.get(todo.pop(), []):
            found.append((child, starts[child]))
            todo.append(child)
    return found


def _marked(mark: bytes) -> list[int]:
    """The live processes whose environment holds *mark* (``NAME=value``)."""
    found = []
    for pid in _pids():
        if pid == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                environ = fh.read()
        except OSError:
            continue
        if mark in environ.split(b"\0") and not _gone(_stat_fields(pid)):
            found.append(pid)
    return found


def _of_user(uid: int) -> list[int]:
    """The live processes that run as *uid* (real, effective, saved or file system uid)."""
    found = []
    for pid in _pids():
        if pid == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/status", encoding="utf-8", errors="replace") as fh:
                uids = next((line.split()[1:] for line in fh if line.startswith("Uid:")), [])
        except OSError:
            continue
        if str(uid) in uids and not _gone(_stat_fields(pid)):
            found.append(pid)
    return found


def _kill(pid: int, start: str | None = None, sig: int | None = None) -> None:
    """Send *sig* (default SIGKILL, which Windows does not have: looked up only here) to *pid*
    (only if it still started at *start*, when given: not a reused pid)."""
    if start is not None:
        fields = _stat_fields(pid)
        if fields is None or fields[19] != start:
            return
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL if sig is None else sig)


def _sweep(
    find: Callable[[], list[int]],
    within: float = _SWEEP_SECONDS,
    *,
    killed: Mapping[int, str | None] | None = None,
) -> bool:
    """Kill what *find* finds until it finds nothing and what was killed has ended; False if
    something outlived *within*.

    A killed process can drop out of what *find* reads (its environment goes with its memory)
    a moment before it has ended, so each one killed, here or before (*killed*: pid and start
    time of processes already sent SIGKILL), is waited for until ``/proc`` shows it gone
    (ended, a zombie, or its pid taken by a newer process).
    """
    deadline = time.monotonic() + within
    waiting: dict[int, str | None] = dict(killed or {})
    while True:
        pids = find()
        for pid in pids:
            if pid not in waiting:
                fields = _stat_fields(pid)
                waiting[pid] = None if fields is None else fields[19]
            _kill(pid)
        if not pids and all(_ended(pid, start) for pid, start in waiting.items()):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _ended(pid: int, start: str | None) -> bool:
    """Whether *pid*, which started at *start*, has ended (a newer process may have its pid)."""
    fields = _stat_fields(pid)
    return _gone(fields) or (fields is not None and start is not None and fields[19] != start)


#: what ends every process of a run user at once: POSIX sh's kill, with the run user's uid (in
#: the group :data:`_HELPER_GID`); it exits with 10 once kill(-1) was sent, 11 when there was
#: nothing to signal, so that any other status (setpriv or the shell failing before kill ran)
#: is never read as kill's own
_KILL_ALL = ("/bin/sh", "-c", "kill -s KILL -- -1; exit $((10 + $?))")
#: the helper's exit statuses that mean kill(-1) ran: it signalled, or found nothing to signal
_KILL_ALL_RAN = (10, 11)
#: the group the helper runs in, with no other group: the shared unprivileged group (gid 65534,
#: ``nogroup`` or ``nobody``), which is no run user's (:func:`_run_user` refuses a user in it)
#: and not root's, so that no process of a run user can trace the helper (it keeps the run
#: user's uid, by which its kill(-1) reaches every process of the user)
_HELPER_GID = _NOBODY


def _may_end(user: _RunUser) -> bool:
    """Whether this process may end every process of *user*: only as root on Linux, and never
    for root or this process's own user (that would end every process of the machine, or of
    this server)."""
    me = (os.getuid(), os.geteuid()) if hasattr(os, "geteuid") else (None, None)
    return _LINUX and me[1] == 0 and user.uid != 0 and user.uid not in me


def _kill_all_command(user: _RunUser) -> tuple[list[str], dict[str, Any]]:
    """The helper's command and how it drops to *user*'s uid, in the group :data:`_HELPER_GID`
    and no other: ``setpriv`` (util-linux), started as root, drops only once it runs, so the
    helper never holds a descriptor of this process (a run user's lock) while a process of the
    user could stop it; without ``setpriv``, Python drops in the child it forks."""
    setpriv = shutil.which("setpriv", path="/usr/bin:/bin")
    if setpriv:
        drop = [f"--reuid={user.uid}", f"--regid={_HELPER_GID}", "--clear-groups", "--"]
        return [setpriv, *drop, *_KILL_ALL], {}
    return list(_KILL_ALL), {"user": user.uid, "group": _HELPER_GID, "extra_groups": []}


def _kill_all_of(user: _RunUser, timeout: float = _HELPER_SECONDS) -> bool:
    """Send SIGKILL to every process of *user* at once (``kill(-1)`` as the user); True only
    when the helper that sends it ended and says that kill ran (:data:`_KILL_ALL_RAN`). False
    when it could not be sent (see :func:`_may_end`), the helper could not start, failed
    before kill ran (a ``setpriv`` that refused its options), or did not end within *timeout*
    seconds: a process of the user can stop or kill the helper (it runs with the user's uid),
    and :func:`_stop_then_kill` is then what ends them. It cannot change what the helper does or
    says: the helper runs in a group of its own (:data:`_HELPER_GID`), so no process of the user
    may trace it."""
    if not _may_end(user):
        return False
    box: dict[str, Any] = {}
    command, drop = _kill_all_command(user)

    def send() -> None:
        try:
            box["done"] = subprocess.run(  # noqa: S603 - a fixed command, with the run user's uid
                command,
                **drop,
                env={"PATH": "/usr/bin:/bin"},
                cwd="/",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            box["error"] = exc

    helper = threading.Thread(target=send, name="rengine-kill-all", daemon=True)
    helper.start()
    # the timeout of subprocess.run counts only once the helper has started its command, and a
    # helper stopped before that (without setpriv it has the run user's uid by then) would hold
    # this thread: it is not waited for beyond the timeout (ending the user's processes ends it)
    helper.join(timeout + 1.0)
    if helper.is_alive() or "error" in box:
        why = box.get("error") or "it did not end in time"
        LOG.error("Cannot signal the processes of the run user %s at once: %s", user.name, why)
        return False
    status = box["done"].returncode
    if status not in _KILL_ALL_RAN:
        LOG.error(
            "Cannot signal the processes of the run user %s at once: the helper %s exited "
            "with status %s before kill ran",
            user.name,
            command[0],
            status,
        )
        return False
    return True


def _stop_then_kill(user: _RunUser, deadline: float) -> None:
    """Stop and kill the processes of *user* from here, as root, pass after pass, until
    *deadline*: each pass sends SIGSTOP to every process of the user it finds (and to those a
    second look finds, started meanwhile), then SIGKILL to each of them. What ends them when the
    helper of :func:`_kill_all_of` could not (a process of the user that stops every other one
    stops the helper too). It keeps looking until *deadline* also when a look finds none, so a
    helper that fails at once is not started again and again in a tight loop.

    A stopped process cannot start another one until it is resumed, and a killed one cannot be
    resumed: processes that resume each other are gone after one pass, whatever order they are
    stopped in, and one started meanwhile is found by the next pass. Only a process whose start
    time was read is signalled, so a pid that a newer process has taken is left alone.

    It gives no verdict: a look that finds nothing does not show that none is left, as a
    process that keeps changing its pid (forks and exits in a loop) is missed by every look.
    Only the helper's ``kill(-1)``, which reaches every process of the user at once, does
    (:func:`_end_user`).
    """
    if not _may_end(user):
        return
    while True:
        found: dict[int, str] = {}
        for _look in range(2):  # the second look finds what started before the first was stopped
            for pid in _of_user(user.uid):
                fields = _stat_fields(pid)
                if pid in found or fields is None:
                    continue
                found[pid] = fields[19]
                _kill(pid, fields[19], signal.SIGSTOP)
        for pid, start in found.items():
            _kill(pid, start)
        if time.monotonic() >= deadline:
            return
        time.sleep(0.01)


def _end_user(user: _RunUser, within: float = _SWEEP_SECONDS) -> bool:
    """End every process of *user*; False if one outlived *within* seconds, or they could not
    be signalled. They are signalled all at once first, so none can start another process, and
    /proc then only shows whether they have ended. When that cannot be done (a process of the
    user stopped the helper), they are stopped and killed from here (:func:`_stop_then_kill`)
    for a moment, and then the helper is tried again (a process that keeps changing its pid
    is ended only by the helper), until none is left or *within* has passed.

    True only when a look at /proc finds none of them right after a helper that signalled them
    all at once has ended: never after stopping and killing from here alone, however empty the
    look, as a process that keeps changing its pid is missed by every look. A process that both
    keeps changing its pid and stops the helper therefore keeps the user from counting as free
    (False) for as long as it runs."""
    deadline = time.monotonic() + within
    helper = _HELPER_SECONDS
    while True:
        left = deadline - time.monotonic()
        if not _kill_all_of(user, max(0.5, min(helper, left))):
            if not _may_end(user):
                return False
            helper = _HELPER_RETRY_SECONDS
            _stop_then_kill(user, min(deadline, time.monotonic() + _FALLBACK_SECONDS))
        elif not _of_user(user.uid):
            # kill(-1) reached every process of the user at once, so none could start another:
            # a look that finds none now shows that they have ended
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _end_run(proc: subprocess.Popen[bytes], mark: bytes, user: _RunUser | None) -> bool:
    """End R and every process the run started; False when one could not be ended (its run
    user is then held: no run starts as it while it has a process)."""
    family = _descendants(proc.pid) if _LINUX and proc.poll() is None else []
    _end(proc)
    for pid, start in family:
        _kill(pid, start)
    if not _LINUX:
        return True
    ended = True
    if user is not None and not _end_user(user):
        _hold(user.name)
        ended = False
    # R's descendants were killed above: wait for them too, as they may already have left
    # what _marked reads while still exiting
    ended = _sweep(lambda: _marked(mark), killed=dict(family)) and ended
    if not ended:
        LOG.error("A process of an R run could not be ended")
    return ended


#: the R runs of this process under way (:func:`shutdown` waits for them to end)
_ACTIVE: set[object] = set()
_ACTIVE_LOCK = threading.Lock()
#: set when this process stops its R runs (:func:`stop_runs`): a plain flag, so that a
#: signal handler may set it, which each run and each wait for a run user looks at
_stopping = False
_STOPPED = "The R run was stopped: the server is stopping"


def stop_runs() -> None:
    """Stop every R run of this process at once, and start no new one until :func:`allow_runs`:
    what a server does as soon as it is told to stop. It only sets a flag (a signal handler may
    call it): each run sees it within a quarter of a second, ends R and everything R started,
    and raises :class:`REngineStopped`, as do a run that waits for a run user and one that
    would start."""
    global _stopping
    _stopping = True


def allow_runs() -> None:
    """Let R runs start again after :func:`stop_runs` (a server that starts)."""
    global _stopping
    _stopping = False


def stopping() -> bool:
    """Whether this process stops its R runs (:func:`stop_runs`)."""
    return _stopping


def sweep_run_users() -> int:
    """End every process of the run users this process holds (:func:`claim_run_users`); the
    number of processes ended.

    For a server starting or stopping: a run of a server that was killed outlives it, and a
    run user belongs to one server. A run user another process holds is left alone: its
    processes may be that server's runs. Does nothing without isolation, or not as root.
    """
    iso = isolation()
    if not (iso.on and _LINUX and _is_root()):
        return 0
    ended = 0
    for name in iso.users:
        try:
            user = _run_user(name)
        except REngineUnavailable:
            continue
        if not _holds(user.uid):
            continue
        before = set(_of_user(user.uid))
        if _end_user(user):
            _hold(name, False)
            ended += len(before)
        else:
            _hold(name)
            ended += len(before - set(_of_user(user.uid)))
            LOG.error("A process of the run user %s could not be ended", name)
    return ended


def remove_left_runs() -> int:
    """Remove the run folders a server that was killed left in ``METACHECK_R_RUN_DIR`` (each
    holds a copy of a stranger's paper); the number removed. For a server that starts, with run
    users: only the folders of the run users it holds (:func:`claim_run_users`), as those of a
    run user another server holds may be its runs under way. Without run users, run folders
    may be in a folder other processes share, and they are left alone."""
    iso = isolation()
    if not (iso.on and iso.run_dir is not None and _LINUX and _is_root()):
        return 0
    prefixes = []
    for name in iso.users:
        with contextlib.suppress(REngineUnavailable):
            user = _run_user(name)
            if _holds(user.uid):
                prefixes.append(_run_prefix(user.uid))
    return _remove_runs(iso.run_dir, prefixes)


def _remove_runs(run_dir: Path | None, prefixes: Sequence[str]) -> int:
    """Remove the run folders in *run_dir* whose names start with one of *prefixes*; the number
    removed."""
    if run_dir is None or not prefixes:
        return 0
    try:
        entries = list(os.scandir(run_dir))
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if entry.name.startswith(tuple(prefixes)) and entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)  # never follows a link (Linux)
            removed += 1
    return removed


def shutdown(wait: float = 15.0) -> int:
    """Stop every R run of this process (:func:`stop_runs`), wait up to *wait* seconds for
    them to end, then end every process of the run users it holds (what a server does when it
    stops, before :func:`release_run_users`); the number of run users' processes it ended. R
    runs stay stopped."""
    stop_runs()
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        with _ACTIVE_LOCK:
            if not _ACTIVE:
                break
        time.sleep(0.05)
    return sweep_run_users()


def _wait(
    proc: subprocess.Popen[bytes],
    timeout: float | None,
    stop: Callable[[], bool] | None,
) -> None:
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        try:
            proc.wait(0.25)
            return
        except subprocess.TimeoutExpired:
            pass
        if _stopping:
            raise REngineStopped(_STOPPED)
        if stop is not None and stop():
            raise REngineStopped("The R run was stopped")
        if deadline is not None and time.monotonic() >= deadline:
            raise REngineTimeout(f"The R run took longer than {timeout:g} seconds")


@contextlib.contextmanager
def _ended_with_parent(end: Callable[[], object]) -> Iterator[None]:
    """While R runs, a SIGTERM to this process (a hosted run ended at its time limit, or left
    by the person) ends R first: R runs in its own session, so it would outlive this one."""
    if sys.platform == "win32" or threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.getsignal(signal.SIGTERM)

    def on_term(signum: int, frame: Any) -> None:
        end()
        if callable(previous):
            previous(signum, frame)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, on_term)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
