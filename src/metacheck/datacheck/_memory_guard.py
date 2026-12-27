"""Reading a large file in a watched child process with a memory guard.

Port of ``R/memory_guard.R``: a reader can take many times a file's size (an old
binary ``.xls``, a ``.sav``, a compressed ``.rds``). Files of
:func:`_memory_guard_bytes` or more (option ``metacheck.memory_guard_mb``, default
50 MB) are read in a separate Python process whose system/cgroup available memory is
watched while it runs. When free memory falls below :func:`_memory_reserve_bytes`
(option ``metacheck.memory_reserve_gb``, default 10% of memory, at least 2 GB and at
most 25%), the child process is killed and :class:`OutOfMemoryError` is raised.
Smaller files are read directly with zero subprocess overhead.
"""

from __future__ import annotations

import contextlib
import ctypes
import math
import multiprocessing
import os
import pickle
import re
import subprocess
import sys
import tempfile
import threading
import warnings
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, TypeVar, cast

from metacheck._env import ENV_VARS, env_get
from metacheck._r import r_round
from metacheck._values import as_float
from metacheck.utils import get_option

if TYPE_CHECKING:
    from multiprocessing.context import BaseContext
    from multiprocessing.process import BaseProcess

_T = TypeVar("_T")

__all__ = [
    "OutOfMemoryError",
    "OutOfMemoryWarning",
    "_cgroup_dirs",
    "_cgroup_read",
    "_gb",
    "_in_memory_guard",
    "_memory_available",
    "_memory_guard_bytes",
    "_memory_guard_min_use",
    "_memory_guard_needed",
    "_memory_limit",
    "_memory_reserve_bytes",
    "_run_memory_guarded",
    "_warn_out_of_memory",
]

#: Set to True inside a child process spawned by :func:`_run_memory_guarded`.
_IN_GUARDED_CHILD: bool = False


class OutOfMemoryError(RuntimeError):
    """Raised when reading a file was stopped before the computer ran out of memory.

    Port of R's condition class ``metacheck_out_of_memory`` (error).
    """

    def __init__(
        self,
        message: str,
        *,
        file: str = "the file",
        used: float = 0.0,
        available: float = math.nan,
        reserve: float = math.nan,
    ) -> None:
        super().__init__(message)
        self.file = file
        self.used = used
        self.available = available
        self.reserve = reserve


class OutOfMemoryWarning(UserWarning):
    """Warning carrying a memory-guard stop from a reader up to ``data_check``.

    Port of R's condition class ``metacheck_out_of_memory`` (warning).
    """

    def __init__(self, message: str, *, file: str = "the file") -> None:
        super().__init__(message)
        self.file = file


def _memory_guard_bytes() -> float:
    """File size threshold (bytes) above which reading uses a watched child process.

    Port of ``R/memory_guard.R::.memory_guard_bytes()``: option
    ``metacheck.memory_guard_mb`` (default 50 MB).
    """
    mb = get_option("metacheck.memory_guard_mb", 50)
    if not isinstance(mb, int | float) or isinstance(mb, bool) or math.isnan(mb):
        mb = 50
    return float(mb) * (1024**2)


def _in_memory_guard() -> bool:
    """Whether this process is already running inside :func:`_run_memory_guarded`.

    Port of ``R/memory_guard.R::.in_memory_guard()``.
    """
    if _IN_GUARDED_CHILD:
        return True
    return "MEMORY_GUARDED" in ENV_VARS and env_get("MEMORY_GUARDED") == "1"


def _memory_guard_needed(path: Any) -> bool:
    """Whether *path* should be read in a separate watched process.

    Port of ``R/memory_guard.R::.memory_guard_needed()``: true when *path* is a
    file of at least :func:`_memory_guard_bytes` bytes and we are not already in a
    watched child process.
    """
    if not isinstance(path, str | os.PathLike) or _in_memory_guard():
        return False
    try:
        size = os.path.getsize(path)
    except OSError:
        return False
    return size >= _memory_guard_bytes()


def _cgroup_dirs() -> list[str]:
    """Memory cgroup directories for this process and its parents (Linux only).

    Port of ``R/memory_guard.R::.cgroup_dirs()``: supports cgroup v2 (``0::/path``)
    and cgroup v1 (the ``memory`` controller).
    """
    if not os.path.isfile("/proc/self/cgroup"):
        return []
    try:
        with open("/proc/self/cgroup", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    if not lines:
        return []
    v1 = [ln for ln in lines if re.match(r"^[0-9]+:([^:]*,)?memory(,[^:]*)?:", ln)]
    if v1:
        root = "/sys/fs/cgroup/memory"
        rel = re.sub(r"^[^:]*:[^:]*:", "", v1[0])
    else:
        v2 = [ln for ln in lines if ln.startswith("0::")]
        if not v2:
            return []
        root = "/sys/fs/cgroup"
        rel = v2[0][3:]
    parts = [p for p in rel.split("/") if p]
    dirs = [root] + [os.path.join(root, *parts[: i + 1]) for i in range(len(parts))]
    return [d for d in dirs if os.path.isdir(d)]


def _cgroup_read(directory: str, files: Sequence[str] | str) -> float:
    """Read a numeric limit/usage from the first existing file in *directory*.

    Port of ``R/memory_guard.R::.cgroup_read()``: ``"max"`` returns ``math.inf``,
    absent or unreadable files return ``math.nan``.
    """
    names = [files] if isinstance(files, str) else list(files)
    for name in names:
        fpath = os.path.join(directory, name)
        if not os.path.isfile(fpath):
            continue
        try:
            with open(fpath, encoding="utf-8", errors="replace") as fh:
                v = fh.readline().strip()
        except OSError:
            v = ""
        if v == "max":
            return math.inf
        num = as_float(v)
        return math.nan if num is None else float(num)
    return math.nan


def _system_memory() -> tuple[float, float]:
    """System ``(total, avail)`` memory in bytes, or ``(nan, nan)`` when unavailable."""
    if os.path.isfile("/proc/meminfo"):
        info: dict[str, float] = {}
        try:
            with open("/proc/meminfo", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) >= 2:
                        key = parts[0].rstrip(":")
                        val = as_float(parts[1])
                        if val is not None and not math.isnan(val):
                            info[key] = float(val) * 1024.0
        except OSError:
            info = {}
        total = info.get("MemTotal", math.nan)
        avail = info.get("MemAvailable", math.nan)
        if math.isnan(avail) and "MemFree" in info:
            avail = info["MemFree"] + info.get("Buffers", 0.0) + info.get("Cached", 0.0)
        return total, avail
    if sys.platform == "win32":
        try:

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            windll = getattr(ctypes, "windll", None)
            if windll is not None and windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return float(stat.ullTotalPhys), float(stat.ullAvailPhys)
        except (OSError, ValueError, AttributeError):
            return math.nan, math.nan
        return math.nan, math.nan
    total = math.nan
    avail = math.nan
    if hasattr(os, "sysconf"):
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if pages > 0 and page_size > 0:
                total = float(pages * page_size)
        except (ValueError, OSError):
            pass
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["/usr/bin/vm_stat"],
                capture_output=True,
                text=True,
                check=False,
                timeout=2,
            )
            if proc.returncode == 0 and proc.stdout:
                m_ps = re.search(r"page size of (\d+) bytes", proc.stdout)
                vm_page = int(m_ps.group(1)) if m_ps else os.sysconf("SC_PAGE_SIZE")
                counts: dict[str, int] = {}
                for line in proc.stdout.splitlines():
                    m_kv = re.match(r"^([^:]+):\s*(\d+)", line.strip())
                    if m_kv:
                        counts[m_kv.group(1).strip().lower()] = int(m_kv.group(2))
                avail_pages = counts.get("pages free", 0) + counts.get("pages inactive", 0)
                if avail_pages > 0 and vm_page > 0:
                    avail = float(avail_pages * vm_page)
                    if not math.isnan(total):
                        avail = min(avail, total)
        except (OSError, ValueError, subprocess.SubprocessError):
            avail = math.nan
    return total, avail


def _memory_limit() -> dict[str, float]:
    """Total and available memory (bytes) respecting any Linux cgroup limit.

    Port of ``R/memory_guard.R::.memory_limit()``: returns
    ``{"total": <bytes>, "avail": <bytes>}``.
    """
    total, avail = _system_memory()
    for g in _cgroup_dirs():
        lim = _cgroup_read(g, ("memory.max", "memory.limit_in_bytes"))
        used = _cgroup_read(g, ("memory.current", "memory.usage_in_bytes"))
        if math.isnan(lim) or math.isnan(used) or lim >= 2**60:
            continue
        inactive = 0.0
        stat_path = os.path.join(g, "memory.stat")
        if os.path.isfile(stat_path):
            try:
                with open(stat_path, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if line.startswith(("inactive_file ", "total_inactive_file ")):
                            val = as_float(line.rsplit(" ", 1)[-1].strip())
                            if val is not None and not math.isnan(val):
                                inactive = float(val)
                            break
            except OSError:
                pass
        free = lim - used + inactive
        total = lim if math.isnan(total) else min(total, lim)
        avail = free if math.isnan(avail) else min(avail, free)
    return {"total": total, "avail": avail}


def _memory_available() -> float:
    """Available memory in bytes (``math.nan`` when unavailable).

    Port of ``R/memory_guard.R::.memory_available()``.
    """
    return _memory_limit()["avail"]


def _memory_reserve_bytes() -> float:
    """Memory (bytes) that reading must leave free.

    Port of ``R/memory_guard.R::.memory_reserve_bytes()``: option
    ``metacheck.memory_reserve_gb`` (in GB), or 10% of total memory, at least 2 GB
    and at most 25% of total memory.
    """
    gb = get_option("metacheck.memory_reserve_gb")
    if isinstance(gb, int | float) and not isinstance(gb, bool) and not math.isnan(gb):
        return float(gb) * (1024**3)
    total = _memory_limit()["total"]
    if math.isnan(total):
        return float(2 * 1024**3)
    return min(max(0.1 * total, float(2 * 1024**3)), 0.25 * total)


def _gb(bytes_val: float) -> str:
    """Format *bytes_val* in gigabytes to one decimal place (``R/memory_guard.R::.gb()``)."""
    if math.isinf(bytes_val):
        return "Inf" if bytes_val > 0 else "-Inf"
    if math.isnan(bytes_val):
        return "NA"
    val = float(r_round(bytes_val / (1024**3), 1))
    return f"{val:,.1f}"


def _warn_out_of_memory(exc: OutOfMemoryError) -> None:
    """Emit :class:`OutOfMemoryWarning` for *exc* (``R/memory_guard.R::.warn_out_of_memory()``)."""
    warnings.warn(OutOfMemoryWarning(str(exc), file=exc.file), stacklevel=2)


def _proc_rss_bytes(pid: int | None) -> float:
    """Resident set size of *pid* in bytes on Linux/macOS/Windows, or ``math.nan``."""
    if pid is None:
        return math.nan
    status = f"/proc/{pid}/status"
    if os.path.isfile(status):
        try:
            with open(status, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            val = as_float(parts[1])
                            if val is not None and not math.isnan(val):
                                return float(val) * 1024.0
                        break
        except OSError:
            pass
        return math.nan
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                ["/bin/ps", "-o", "rss=", "-p", str(int(pid))],
                capture_output=True,
                text=True,
                check=False,
                timeout=2,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                val = as_float(proc.stdout.strip())
                if val is not None and not math.isnan(val):
                    return float(val) * 1024.0
        except (OSError, ValueError, subprocess.SubprocessError):
            return math.nan
        return math.nan
    if sys.platform == "win32":
        try:

            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            win_dll = getattr(ctypes, "WinDLL", None)
            if win_dll is not None:
                k32 = win_dll("kernel32")
                k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
                k32.OpenProcess.restype = ctypes.c_void_p
                k32.K32GetProcessMemoryInfo.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                ]
                k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                k32.CloseHandle.restype = ctypes.c_int
                # PROCESS_QUERY_LIMITED_INFORMATION (0x1000)
                handle = k32.OpenProcess(0x1000, 0, int(pid))
                if handle:
                    try:
                        pmc = _PROCESS_MEMORY_COUNTERS()
                        pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
                        if k32.K32GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                            return float(pmc.WorkingSetSize)
                    finally:
                        k32.CloseHandle(handle)
        except (OSError, ValueError, AttributeError):
            return math.nan
    return math.nan


def _memory_guard_min_use() -> float:
    """Memory (bytes) a watched child must use before a low-memory stop triggers.

    Port of ``R/memory_guard.R::.memory_guard_min_use()``: option
    ``metacheck.memory_guard_min_gb`` (in GB), 1 GB by default. Stopping a small
    child when other programs filled memory frees too little to matter.
    """
    gb = get_option("metacheck.memory_guard_min_gb", 1)
    if not isinstance(gb, int | float) or isinstance(gb, bool) or math.isnan(gb):
        gb = 1
    return float(gb) * (1024**3)


def _active_metacheck_options() -> dict[str, Any]:
    """Snapshot of active ``metacheck.*`` options to pass into a child process."""
    from metacheck.utils import _active_metacheck_options as active_opts

    return active_opts()


def _oom_message(what: str, peak: float, avail: float, reserve: float) -> str:
    return (
        f"Reading {what} was stopped before the computer ran out of memory: it had "
        f"taken {_gb(peak)} GB, and {_gb(avail)} GB were left free (reading leaves "
        f"{_gb(reserve)} GB free, option `metacheck.memory_reserve_gb`)"
    )


def _end_with_parent(out_path: str) -> None:
    """End this process when the one that watches it is gone (a job of the site that was
    stopped): nothing else would stop a read that takes too much memory."""
    parent = multiprocessing.parent_process()
    if parent is not None:
        parent.join()
        with contextlib.suppress(OSError):
            os.unlink(out_path)
        os._exit(1)


def _start(proc: BaseProcess) -> None:
    """Start *proc*, also from a daemonic process (a job of the site or of the hosted app).
    Python lets those start none, as nothing would end it; :func:`_end_with_parent` does."""
    me = multiprocessing.current_process()
    if not me.daemon:
        proc.start()
        return
    me.daemon = False
    try:
        proc.start()
    finally:
        me.daemon = True


def _guarded_worker(
    fun: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    opts: dict[str, Any],
    out_path: str,
) -> None:
    """Child process entry point for :func:`_run_memory_guarded`."""
    global _IN_GUARDED_CHILD
    _IN_GUARDED_CHILD = True
    threading.Thread(target=_end_with_parent, args=(out_path,), daemon=True).start()
    from metacheck.utils import options

    if opts:
        options(opts)
    caught: list[tuple[str, bool, str]] = []
    try:
        with warnings.catch_warnings(record=True) as wlist:
            warnings.simplefilter("always")
            value = fun(*args, **kwargs)
        for w in wlist:
            is_oom = isinstance(w.message, OutOfMemoryWarning)
            wfile = getattr(w.message, "file", "the file") if is_oom else ""
            caught.append((str(w.message), is_oom, wfile))
        payload: tuple[str, Any, list[tuple[str, bool, str]]] = ("ok", value, caught)
    except OutOfMemoryError as exc:
        payload = (
            "oom",
            {
                "message": str(exc),
                "file": exc.file,
                "used": exc.used,
                "available": exc.available,
                "reserve": exc.reserve,
            },
            caught,
        )
    except Exception as exc:
        payload = (
            "err",
            f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
            caught,
        )
    with open(out_path, "wb") as fh:
        pickle.dump(payload, fh, protocol=pickle.HIGHEST_PROTOCOL)


def _run_memory_guarded(
    fun: Callable[..., _T],
    args: Sequence[Any] = (),
    kwargs: Mapping[str, Any] | None = None,
    *,
    what: str = "the file",
    reserve: float | None = None,
    interval: float = 0.2,
    min_use: float | None = None,
) -> _T:
    """Run ``fun(*args, **kwargs)`` in a separate watched process.

    Port of ``R/memory_guard.R::.run_memory_guarded()``: watches available system /
    cgroup memory every *interval* seconds and kills the child process with
    :class:`OutOfMemoryError` if free memory drops below *reserve* bytes while the
    process uses at least *min_use* bytes (default :func:`_memory_guard_min_use`).
    Already inside a watched process, runs *fun* directly.
    """
    kw = dict(kwargs or {})
    if _in_memory_guard():
        return fun(*args, **kw)

    reserve_bytes = _memory_reserve_bytes() if reserve is None else float(reserve)
    min_use_bytes = _memory_guard_min_use() if min_use is None else float(min_use)
    avail0 = _memory_available()
    # Gate the pre-spawn check on min_use_bytes <= 0: when min_use is positive (1 GB
    # by default), a small child must not be stopped just because free memory is low.
    if min_use_bytes <= 0 and not math.isnan(avail0) and avail0 < reserve_bytes:
        raise OutOfMemoryError(
            _oom_message(what, 0.0, avail0, reserve_bytes),
            file=what,
            used=0.0,
            available=avail0,
            reserve=reserve_bytes,
        )

    opts = _active_metacheck_options()
    # Prefer a clean 'spawn' process for picklable callables (all production callers);
    # fall back to 'fork' on POSIX for local closures/lambdas (e.g. unit tests).
    can_pickle = True
    try:
        pickle.dumps((fun, tuple(args), kw, opts))
    except Exception:
        can_pickle = False

    ctx: BaseContext
    if can_pickle:
        ctx = multiprocessing.get_context("spawn")
    elif sys.platform != "win32":
        ctx = multiprocessing.get_context("fork")
    else:
        return fun(*args, **kw)

    fd, out_path = tempfile.mkstemp(prefix="mc_guard_", suffix=".pkl")
    os.close(fd)
    proc = ctx.Process(target=_guarded_worker, args=(fun, tuple(args), kw, opts, out_path))
    peak = 0.0
    try:
        _start(proc)
        while True:
            proc.join(timeout=interval)
            if not proc.is_alive():
                break
            used = _proc_rss_bytes(proc.pid)
            if not math.isnan(used) and used > peak:
                peak = used
            elif math.isnan(used):
                # An exiting/zombie child loses its VmRSS line before join()
                # reaps it: re-check liveness before treating RSS as unknown,
                # and fall back to the last measured peak when available.
                proc.join(timeout=0)
                if not proc.is_alive():
                    break
                if peak > 0.0:
                    used = peak
            avail = _memory_available()
            # (a process whose memory could not be read counts as using enough)
            if (
                not math.isnan(avail)
                and avail < reserve_bytes
                and (math.isnan(used) or used >= min_use_bytes)
            ):
                proc.kill()
                proc.join()
                raise OutOfMemoryError(
                    _oom_message(what, peak, avail, reserve_bytes),
                    file=what,
                    used=peak,
                    available=avail,
                    reserve=reserve_bytes,
                )
        if proc.exitcode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            raise RuntimeError(
                f"Child process reading {what} exited unexpectedly (exit code {proc.exitcode})"
            )
        with open(out_path, "rb") as fh:
            status, payload, warns = pickle.load(fh)  # noqa: S301 - our own temp file
        for msg, is_oom, wfile in warns:
            if is_oom:
                warnings.warn(OutOfMemoryWarning(msg, file=wfile), stacklevel=2)
            else:
                warnings.warn(msg, stacklevel=2)
        if status == "oom":
            raise OutOfMemoryError(
                payload["message"],
                file=payload["file"],
                used=payload["used"],
                available=payload["available"],
                reserve=payload["reserve"],
            )
        if status == "err":
            raise RuntimeError(payload)
        return cast(_T, payload)
    finally:
        if proc.is_alive():
            proc.kill()
            proc.join()
        try:
            os.unlink(out_path)
        except OSError:
            pass
