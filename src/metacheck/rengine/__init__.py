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
when ``stop()`` says so, or when the process that started it is terminated.

Each run has a folder of its own (``METACHECK_R_RUN_DIR``, else the temporary folder): the
request, a copy of the paper, the runner and R's ``TMPDIR``. When a run ends, every process
it started is ended too, also those that left R's session (processx starts its children with
``setsid()``), and only then is R's result read, without following a link and only up to
:data:`RESULT_MAX_BYTES`.

Isolation (docs/R_ENGINE.md): with ``METACHECK_R_RUN_USER`` (one user per R run at a time,
separated by commas) a server that runs as root hands each run's folder to a run user and
starts the configured ``Rscript``, a wrapper that drops to that user, with only the locale,
``PATH`` and ``R_*`` variables of its environment. After the run every process of the run
user is ended. A server that runs as root without a run user refuses to run R (fail closed).
"""

from __future__ import annotations

import contextlib
import os
import re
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

from metacheck._env import env_get, env_name
from metacheck._logging import get_logger

__all__ = [
    "ENGINES",
    "RESULT_MAX_BYTES",
    "Isolation",
    "REngineBusy",
    "REngineError",
    "REngineInfo",
    "REngineStopped",
    "REngineTimeout",
    "REngineUnavailable",
    "RRun",
    "available",
    "check_isolation",
    "info",
    "isolation",
    "paper_file",
    "report_version",
    "rscript",
    "run",
    "shutdown",
    "sweep_run_users",
]

LOG = get_logger("rengine")
#: the engines a run can use; "python" is pytacheck's own modules
ENGINES = ("python", "r")
#: seconds a version check may take (R and library(metacheck) start in a few)
INFO_TIMEOUT = 60.0
#: the most bytes of R's result that are read back (a paper's result is a few hundred kB)
RESULT_MAX_BYTES = 128 * 1024 * 1024
#: the last characters of R's error output kept in an error message
_STDERR_TAIL = 2000
#: seconds the processes of a run get to be gone once they are killed
_SWEEP_SECONDS = 10.0
#: the variables an isolated run's Rscript (a wrapper that clears them again) is given
_PASSED = re.compile(r"(?:PATH|LANG|LANGUAGE|LC_[A-Z]+|TZ|R_[A-Za-z0-9_]+)\Z")
_LINUX = sys.platform.startswith("linux")
_HERE = Path(__file__).resolve().parent
RUNNER = _HERE / "run.R"
#: the files a run needs next to each other: the runner and its encoder
_BRIDGE = ("run.R", "canonical.R")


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
    run user that does not exist or is root or this process's own user (every process of a run
    user is ended after each run), or a run folder that is missing, not root's own, writable by
    others or out of the run users' reach.
    """
    iso = isolation() if iso is None else iso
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
    for name in iso.users:
        _run_user(name)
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
        if not os.stat(parent).st_mode & 0o001:
            raise REngineUnavailable(
                f"The run users cannot reach {var} ({folder}): {parent} is not open to others"
            )


def _run_user(name: str) -> _RunUser:
    import pwd  # Unix only; isolation is Linux only

    var = env_name("R_RUN_USER")
    try:
        entry = pwd.getpwnam(name)
    except KeyError:
        raise REngineUnavailable(f"The run user {name!r} ({var}) does not exist") from None
    if entry.pw_uid in {0, os.getuid(), os.geteuid()}:
        raise REngineUnavailable(
            f"The run user {name!r} ({var}) must be an unprivileged user of its own: every "
            "process of it is ended after each run"
        )
    return _RunUser(name, entry.pw_uid, entry.pw_gid)


#: the run users taken by a run of this process, and what tells a waiting run one is free
_SLOTS = threading.Condition()
_BUSY: set[str] = set()


@contextlib.contextmanager
def _run_user_slot(
    iso: Isolation, wait: float | None, stop: Callable[[], bool] | None
) -> Iterator[_RunUser | None]:
    """A run user that no other run of this process has (``None`` without isolation): the
    sweep after a run ends every process of its user, so two runs never share one."""
    if not iso.on:
        yield None
        return
    deadline = None if wait is None else time.monotonic() + wait
    with _SLOTS:
        while True:
            free = next((name for name in iso.users if name not in _BUSY), None)
            if free is not None:
                _BUSY.add(free)
                break
            if stop is not None and stop():
                raise REngineStopped("The R run was stopped")
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                raise REngineBusy(f"Every run user ({env_name('R_RUN_USER')}) is busy")
            _SLOTS.wait(0.25 if left is None else min(0.25, left))
    try:
        yield _run_user(free)
    finally:
        with _SLOTS:
            _BUSY.discard(free)
            _SLOTS.notify_all()


#: what R answered, by ``Rscript``: its versions, or why it cannot run metacheck
_INFO: dict[str, REngineInfo | REngineUnavailable] = {}
_INFO_LOCK = threading.Lock()


def info(
    exe: str | None = None, *, refresh: bool = False, wait: float | None = INFO_TIMEOUT
) -> REngineInfo:
    """The versions and modules of the R engine (asked once per ``Rscript``, then kept, as is
    an answer that it cannot run: ``refresh`` asks again).

    Raises :class:`REngineUnavailable` when there is no ``Rscript``, R cannot load metacheck,
    or R may not run here (:func:`check_isolation`, checked at each call and never kept), and
    :class:`REngineBusy` when no run user was free within *wait* seconds.
    """
    exe = exe or rscript()
    if not exe:
        raise REngineUnavailable(
            "R was not found: install R and the metacheck R package, or set "
            "METACHECK_R_ENGINE_RSCRIPT to its Rscript"
        )
    check_isolation()
    with _INFO_LOCK:
        known = None if refresh else _INFO.get(exe)
    if isinstance(known, REngineUnavailable):
        raise known
    if known is not None:
        return known
    try:
        answer = _call({"info": True}, exe=exe, timeout=INFO_TIMEOUT, wait=wait)
    except (REngineBusy, REngineStopped):
        raise  # says nothing about R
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


def paper_file(paper: Any, folder: str | os.PathLike[str]) -> Path:
    """*paper* written as a JSON file in *folder*, for R to read: a bibr 12.0 export for a
    paper read from one, else the paper as metacheck's ``paper_write()`` saves it.

    Only needed when the paper did not come from a file R reads (a bibr JSON or a GROBID
    XML file): R reads those files themselves.
    """
    from metacheck.papers.io import paper_write

    try:
        return Path(str(paper_write(paper, "paper", folder)))
    except ValueError as exc:
        raise REngineError(f"This paper cannot be handed to R: {exc}") from exc


def run(
    paper: str | os.PathLike[str],
    modules: Sequence[str],
    *,
    args: Mapping[str, Mapping[str, Any]] | None = None,
    chain: bool = True,
    timeout: float | None = None,
    stop: Callable[[], bool] | None = None,
    exe: str | None = None,
    wait: float | None = None,
) -> RRun:
    """Run R metacheck's *modules* on the paper file *paper* (bibr JSON or GROBID XML).

    ``chain`` runs them as R's ``report_module_run()`` does (in order, each seeing the earlier
    outputs, sorted by section, as a report); without it each module runs on its own, as R's
    plumber ``POST /check`` runs them. Either way a module that fails is a ``"fail"``
    output. ``args`` are the modules' arguments by module name (JSON values). R reads a copy
    of the paper, made in the run's folder.

    Raises :class:`REngineError` when R cannot read the paper or the run fails as a whole,
    :class:`REngineTimeout` after ``timeout`` seconds, :class:`REngineStopped` as soon as
    ``stop()`` is true, and :class:`REngineBusy` when no run user was free within ``wait``
    seconds (``None``: as long as it takes).
    """
    from metacheck.rengine._decode import decode, module_output
    from metacheck.report.report import ReportOutput

    exe = exe or rscript()
    if not exe:
        info(exe)  # raises the "R was not found" error
    start = time.perf_counter()
    request = {
        "modules": list(modules),
        "args": {k: dict(v) for k, v in (args or {}).items() if k in modules},
        "chain": chain,
    }
    raw = _call(
        request, exe=str(exe), timeout=timeout, stop=stop, decoded=False, paper=paper, wait=wait
    )
    parts = _parts(raw)
    tables = [decode(t) for t in parts.get("tables", {}).get("v", [])]
    outs = parts.get("outputs") or {"names": [], "v": []}
    outputs = ReportOutput(
        (str(name), module_output(value, tables))
        for name, value in zip(outs.get("names") or [], outs.get("v") or [], strict=True)
    )
    return RRun(
        outputs=outputs,
        metacheck_version=str(decode(parts.get("metacheck_version")) or ""),
        r_version=str(decode(parts.get("r_version")) or ""),
        seconds=time.perf_counter() - start,
        metacheck_commit=str(decode(parts.get("metacheck_commit")) or ""),
    )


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
    """The environment of an R run: this one, in a UTF-8 locale (papers are UTF-8)."""
    env = dict(os.environ)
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


class _Folder:
    """A run's folder: made by this process, handed to the run user, then read back without
    following a link. Inputs go in before the handover; after the run only R's result is read."""

    def __init__(self, base: Path | None) -> None:
        self.path = Path(tempfile.mkdtemp(prefix="metacheck-r-", dir=base))
        self.fd: int | None = None
        if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY"):
            flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
            self.fd = os.open(self.path, flags)

    def hand_over(self, user: _RunUser) -> None:
        """Give the folder and what this process wrote in it to *user*, never through a link."""
        for entry in os.scandir(self.path):
            os.chown(entry.path, user.uid, user.gid, follow_symlinks=False)
            if entry.is_dir(follow_symlinks=False):
                for inner in os.scandir(entry.path):
                    os.chown(inner.path, user.uid, user.gid, follow_symlinks=False)
        os.chown(self.path, user.uid, user.gid, follow_symlinks=False)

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
    timeout: float | None = None,
    stop: Callable[[], bool] | None = None,
    decoded: bool = True,
    paper: str | os.PathLike[str] | None = None,
    wait: float | None = None,
) -> dict[str, Any]:
    """Run ``run.R`` on *request* (with a copy of *paper* as its paper); its result list
    (decoded, or as canonical JSON)."""
    from metacheck.rengine._decode import decode

    iso = check_isolation()
    with _run_user_slot(iso, wait, stop) as user:
        folder = _Folder(iso.run_dir)
        try:
            data = _run_in(
                folder, request, exe=exe, timeout=timeout, stop=stop, paper=paper, user=user
            )
        finally:
            folder.remove()
    try:
        raw: dict[str, Any] = orjson.loads(data)
        parts = _parts(raw)
    except (orjson.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
        raise REngineError("R's result could not be read") from exc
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
    timeout: float | None,
    stop: Callable[[], bool] | None,
    paper: str | os.PathLike[str] | None,
    user: _RunUser | None,
) -> bytes:
    """Fill *folder*, hand it over, run R in it, end everything R started; R's result."""
    ask = dict(request)
    if paper is not None:
        source = Path(paper).resolve()
        target = folder.path / source.name
        try:
            shutil.copyfile(source, target)
        except OSError as exc:
            raise REngineError(f"The paper could not be handed to R: {exc.strerror}") from exc
        ask["paper"] = str(target)
    (folder.path / "request.json").write_bytes(orjson.dumps(ask))
    bridge = folder.path / "bridge"  # not the run's own folder, where R also looks for modules
    bridge.mkdir()
    for name in _BRIDGE:
        shutil.copyfile(_HERE / name, bridge / name)
    tmp = folder.path / "tmp"
    tmp.mkdir()
    if user is not None:
        folder.hand_over(user)
    marker = uuid.uuid4().hex
    command = [
        exe,
        "--no-save",
        "--no-restore",
        str(bridge / "run.R"),
        str(folder.path / "request.json"),
        str(folder.path / "result.json"),
    ]
    # R's error output goes to a file without a name: R cannot put anything in its place
    with tempfile.TemporaryFile() as errors:
        try:
            proc = subprocess.Popen(  # noqa: S603 - the configured Rscript, our own script
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                cwd=folder.path,
                env=_run_env(user, tmp, marker),
                **_own_group(),
            )
        except OSError as exc:
            raise REngineUnavailable(f"R could not be started ({exe}): {exc}") from exc
        mark = f"{env_name('R_RUN_ID')}={marker}".encode()
        cancel = threading.Event()
        with _ACTIVE_LOCK:
            _ACTIVE.add(cancel)
        try:
            with _ended_with_parent(lambda: _end_run(proc, mark, user)):
                try:
                    _wait(proc, timeout, stop, cancel)
                finally:
                    ended = _end_run(proc, mark, user)
        finally:
            with _ACTIVE_LOCK:
                _ACTIVE.discard(cancel)
        if not ended:
            raise REngineError("A process the R run started could not be ended")
        owner = user.uid if user is not None else (os.geteuid() if hasattr(os, "geteuid") else None)
        data = folder.read("result.json", owner=owner, limit=RESULT_MAX_BYTES)
        if data is None:
            tail = _tail(errors)
            raise REngineError(
                f"R ended without a result (exit status {proc.returncode})"
                + (f": {tail}" if tail else "")
            )
    return data


def _tail(errors: IO[bytes]) -> str:
    """The last characters of R's error output."""
    errors.flush()
    size = os.fstat(errors.fileno()).st_size
    errors.seek(max(0, size - 4 * _STDERR_TAIL))
    return errors.read().decode("utf-8", errors="replace")[-_STDERR_TAIL:].strip()


def _own_group() -> dict[str, Any]:
    """Start R in a process group of its own, so that ending it ends what it started."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _end(proc: subprocess.Popen[bytes]) -> None:
    """End R and every process of its group."""
    if proc.poll() is not None:
        return
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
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


def _kill(pid: int, start: str | None = None) -> None:
    """SIGKILL *pid* (only if it still started at *start*, when given: not a reused pid)."""
    if start is not None:
        fields = _stat_fields(pid)
        if fields is None or fields[19] != start:
            return
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)


def _sweep(find: Callable[[], list[int]], within: float = _SWEEP_SECONDS) -> bool:
    """Kill what *find* finds until it finds nothing; False if something outlived *within*."""
    deadline = time.monotonic() + within
    while True:
        pids = find()
        if not pids:
            return True
        for pid in pids:
            _kill(pid)
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _end_run(proc: subprocess.Popen[bytes], mark: bytes, user: _RunUser | None) -> bool:
    """End R and every process the run started; False when one could not be ended."""
    family = _descendants(proc.pid) if _LINUX and proc.poll() is None else []
    _end(proc)
    for pid, start in family:
        _kill(pid, start)
    if not _LINUX:
        return True
    ended = _sweep(lambda: _marked(mark))
    if user is not None:
        ended = _sweep(lambda: _of_user(user.uid)) and ended
    if not ended:
        LOG.error("A process of an R run could not be ended")
    return ended


#: one event per running R run: set, it stops the run (the server is stopping)
_ACTIVE: set[threading.Event] = set()
_ACTIVE_LOCK = threading.Lock()


def sweep_run_users() -> int:
    """End every process of the run users; the number of processes found.

    For a server starting or stopping: a run of a server that was killed outlives it, and a
    run user belongs to one server. Does nothing without isolation, or not as root.
    """
    iso = isolation()
    if not (iso.on and _LINUX and _is_root()):
        return 0
    found = 0
    for name in iso.users:
        try:
            user = _run_user(name)
        except REngineUnavailable:
            continue
        found += len(_of_user(user.uid))
        if not _sweep(lambda uid=user.uid: _of_user(uid)):  # type: ignore[misc]
            LOG.error("A process of the run user %s could not be ended", name)
    return found


def shutdown(wait: float = 15.0) -> int:
    """Stop every R run of this process, then end every process of the run users (what a
    server does when it stops); the number of run users' processes that were left."""
    with _ACTIVE_LOCK:
        runs = list(_ACTIVE)
    for cancel in runs:
        cancel.set()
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
    cancel: threading.Event,
) -> None:
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        try:
            proc.wait(0.25)
            return
        except subprocess.TimeoutExpired:
            pass
        if cancel.is_set():
            raise REngineStopped("The R run was stopped: the server is stopping")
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
