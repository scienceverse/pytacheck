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
one is left. The run users belong to one process: two servers, or uvicorn's workers, must not
share them. A server that runs as root without a run user refuses to run R (fail closed).
Without isolation R gets this process's environment, less the server's own keys.
"""

from __future__ import annotations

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
    "info",
    "isolation",
    "known_info",
    "paper_file",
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
#: the most bytes of R's result that are read back (a paper's result is a few hundred kB)
RESULT_MAX_BYTES = 128 * 1024 * 1024
#: default maximum UTF-8 byte size of an R checklist HTML report (8 MiB)
CHECKLIST_MAX_BYTES = 8 * 1024 * 1024
#: the last characters of R's error output kept in an error message
_STDERR_TAIL = 2000
#: the most bytes of R's error output kept while R runs (it is read from a pipe as R writes)
_ERRORS_KEPT = 64 * 1024
#: the start of the name of each run's folder
_RUN_PREFIX = "metacheck-r-"
#: the settings that are the server's own keys: R never gets them, isolated or not
_SERVER_ONLY = ("API_KEY", "APP_TOKENS")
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
    #: rendered checklist HTML when requested and successful, else None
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
    run user that does not exist, is root, is in root's group or is this process's own user
    (every process of a run user is ended before and after each run), two names of one user, or
    a run folder that is missing, not root's own, writable by others or out of the run users'
    reach.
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
    if entry.pw_uid in {0, os.getuid(), os.geteuid()} or entry.pw_gid == 0:
        raise REngineUnavailable(
            f"The run user {name!r} ({var}) must be an unprivileged user of its own, not in "
            "root's group: every process of it is ended before and after each run"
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


def _hold(name: str, held: bool = True) -> None:
    with _SLOTS:
        if held:
            _HELD.add(name)
        else:
            _HELD.discard(name)


@contextlib.contextmanager
def _run_user_slot(
    iso: Isolation, wait: float | None, stop: Callable[[], bool] | None
) -> Iterator[_RunUser | None]:
    """A run user that no other run of this process has (``None`` without isolation): the
    sweep after a run ends every process of its user, so two runs never share one. A user
    that is held (:data:`_HELD`) is taken only when no other is free."""
    if not iso.on:
        yield None
        return
    deadline = None if wait is None else time.monotonic() + wait
    with _SLOTS:
        while True:
            if _stopping:
                raise REngineStopped(_STOPPED)
            free = [name for name in iso.users if name not in _BUSY]
            if free:
                taken = next((name for name in free if name not in _HELD), free[0])
                _BUSY.add(taken)
                break
            if stop is not None and stop():
                raise REngineStopped("The R run was stopped")
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                raise REngineBusy(f"Every run user ({env_name('R_RUN_USER')}) is busy")
            _SLOTS.wait(0.25 if left is None else min(0.25, left))
    try:
        yield _run_user(taken)
    finally:
        with _SLOTS:
            _BUSY.discard(taken)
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
        raise _no_rscript()
    check_isolation()
    if not refresh:
        known = _kept(exe)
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


def _decode_run(raw: dict[str, Any], start: float, *, report_max_bytes: int | None = None) -> RRun:
    from metacheck.rengine._decode import decode, module_output
    from metacheck.report.report import ReportOutput

    parts = _parts(raw)
    tables = [decode(t) for t in parts.get("tables", {}).get("v", [])]
    outs = parts.get("outputs") or {"names": [], "v": []}
    outputs = ReportOutput(
        (str(name), module_output(value, tables))
        for name, value in zip(outs.get("names") or [], outs.get("v") or [], strict=True)
    )
    raw_html = decode(parts["report_html"]) if "report_html" in parts else None
    raw_error = decode(parts["report_error"]) if "report_error" in parts else None
    raw_secs = decode(parts["report_seconds"]) if "report_seconds" in parts else None

    report_html = raw_html if isinstance(raw_html, str) and raw_html.strip() else None
    report_error = str(raw_error) if isinstance(raw_error, str) and raw_error.strip() else None
    report_seconds: float | None = None
    if isinstance(raw_secs, int | float) and not isinstance(raw_secs, bool):
        secs = float(raw_secs)
        if math.isfinite(secs) and secs >= 0:
            report_seconds = secs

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
) -> RRun:
    """Run R metacheck's *modules* on the paper file *paper* (bibr JSON or GROBID XML).

    ``chain`` runs them as R's ``report_module_run()`` does (in order, each seeing the earlier
    outputs, sorted by section, as a report); without it each module runs on its own, as R's
    plumber ``POST /check`` runs them. Either way a module that fails is a ``"fail"``
    output. ``args`` are the modules' arguments by module name (JSON values). R reads a copy
    of the paper, made in the run's folder.

    With ``report_style="checklist"``, the modules run once under
    ``metacheck::report_type("checklist")`` and ``run.R`` renders R metacheck's static
    checklist HTML report from those exact outputs (up to *report_max_bytes*, defaulting to
    :func:`checklist_max_bytes`). Rendering errors or oversized output populate
    :attr:`RRun.report_error` without failing the check run.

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
    if style == "checklist":
        cap = report_max_bytes if report_max_bytes is not None else checklist_max_bytes()
        request["report_style"] = "checklist"
        request["checklist_max_bytes"] = cap
    raw = _call(
        request, exe=str(exe), timeout=timeout, stop=stop, decoded=False, paper=paper, wait=wait
    )
    return _decode_run(raw, start, report_max_bytes=cap)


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
    raw = _call(
        request,
        exe=str(exe),
        timeout=timeout,
        stop=stop,
        decoded=False,
        prepare_repository=_prepare,
        wait=wait,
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


class _Folder:
    """A run's folder: made by this process, handed to the run user, then read back without
    following a link. Inputs go in before the handover; after the run only R's result is read."""

    def __init__(self, base: Path | None) -> None:
        self.path = Path(tempfile.mkdtemp(prefix=_RUN_PREFIX, dir=base))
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
        folder = _Folder(iso.run_dir)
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
    timeout: float | Callable[[], float] | None,
    stop: Callable[[], bool] | None,
    paper: str | os.PathLike[str] | None,
    prepare_repository: Callable[[Path], tuple[Path, str]] | None,
    user: _RunUser | None,
) -> bytes:
    """Fill *folder*, hand it over, run R in it, end everything R started; R's result."""
    ask = dict(request)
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
    errors = _ErrorTail(proc.stderr)  # type: ignore[arg-type]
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
        raise REngineError("A process the R run started could not be ended")
    owner = user.uid if user is not None else (os.geteuid() if hasattr(os, "geteuid") else None)
    data = folder.read("result.json", owner=owner, limit=RESULT_MAX_BYTES)
    if data is None:
        tail = errors.text()
        raise REngineError(
            f"R ended without a result (exit status {proc.returncode})"
            + (f": {tail}" if tail else "")
        )
    return data


class _ErrorTail:
    """R's error output, read from its pipe while R runs; only the last :data:`_ERRORS_KEPT`
    bytes are kept, however much R writes."""

    def __init__(self, stream: IO[bytes]) -> None:
        self._data = bytearray()
        self._lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._drain, args=(stream,), name="rengine-stderr", daemon=True
        )
        self._thread.start()

    def _drain(self, stream: IO[bytes]) -> None:
        try:
            fd = stream.fileno()
            while chunk := os.read(fd, 1 << 16):
                with self._lock:
                    self._data += chunk
                    if len(self._data) > 2 * _ERRORS_KEPT:
                        del self._data[:-_ERRORS_KEPT]
        except (OSError, ValueError):
            pass
        finally:
            # closed only here: a process that outlived the run may still hold the pipe, and
            # its descriptor must not be reused while this thread reads it
            with contextlib.suppress(OSError):
                stream.close()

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
# Only then does /proc show whether they have ended.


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


#: what ends every process of a run user at once: POSIX sh's kill, as the run user
_KILL_ALL = ("/bin/sh", "-c", "kill -s KILL -- -1")


def _kill_all_of(user: _RunUser) -> bool:
    """Send SIGKILL to every process of *user* at once (``kill(-1)`` as the user); False
    when it could not be sent. Only as root, and never as root or this process's own user:
    there, ``kill(-1)`` would end every process of the machine or of this server."""
    me = (os.getuid(), os.geteuid()) if hasattr(os, "geteuid") else (None, None)
    if not _LINUX or me[1] != 0 or user.uid == 0 or user.uid in me:
        return False
    try:
        done = subprocess.run(  # noqa: S603 - a fixed command, as the run user
            _KILL_ALL,
            user=user.uid,
            group=user.gid,
            extra_groups=[],
            env={"PATH": "/usr/bin:/bin"},
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.error("Cannot signal the processes of the run user %s: %s", user.name, exc)
        return False
    return done.returncode in (0, 1)  # 1: there was nothing to signal


def _end_user(user: _RunUser, within: float = _SWEEP_SECONDS) -> bool:
    """End every process of *user*; False if one outlived *within* seconds, or they could not
    be signalled. They are signalled all at once first, so none can start another process, and
    /proc then only shows whether they have ended."""
    deadline = time.monotonic() + within
    while True:
        if not _kill_all_of(user):
            return False
        if not _of_user(user.uid):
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
        if _end_user(user):
            _hold(name, False)
        else:
            _hold(name)
            LOG.error("A process of the run user %s could not be ended", name)
    return found


def remove_left_runs() -> int:
    """Remove the run folders a server that was killed left in ``METACHECK_R_RUN_DIR`` (each
    holds a copy of a stranger's paper); the number removed. For a server that starts, with run
    users: their run folder belongs to it alone. Without run users, run folders may be in a
    folder other processes share, and they are left alone."""
    iso = isolation()
    if not (iso.on and iso.run_dir is not None and _LINUX and _is_root()):
        return 0
    try:
        entries = list(os.scandir(iso.run_dir))
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if entry.name.startswith(_RUN_PREFIX) and entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)  # never follows a link (Linux)
            removed += 1
    return removed


def shutdown(wait: float = 15.0) -> int:
    """Stop every R run of this process (:func:`stop_runs`), wait up to *wait* seconds for
    them to end, then end every process of the run users (what a server does when it stops);
    the number of run users' processes that were left. R runs stay stopped."""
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
