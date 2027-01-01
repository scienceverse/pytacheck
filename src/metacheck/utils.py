"""General helpers: ports of ``R/utils.R`` and ``R/svutils-utils.R``, plus R options.

metacheck configures itself through R ``options()`` (``metacheck.osf.api``,
``metacheck.cache.dir``, ...). :func:`get_option` / :func:`options` keep the
same option names and defaults so ports can read them exactly where the R
code calls ``getOption()``; :func:`local_options` is ``withr::local_options``.

``.batch_query()`` lives in :mod:`metacheck.http`; ``email()`` and ``verbose()``
in :mod:`metacheck.config`.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import re
import socket
import threading
import time
import warnings
from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from metacheck._r import as_character, gsub, strsplit, sub, trimws
from metacheck._values import is_missing

if TYPE_CHECKING:
    import pandas as pd

__all__ = [
    "get_option",
    "left_join",
    "local_options",
    "match_arg",
    "online",
    "options",
    "path_sanitize",
    "rep_if",
]

# ---------------------------------------------------------------------------
# R options
# ---------------------------------------------------------------------------

#: metacheck's ``.onLoad()`` defaults (R/zzz.R), plus the defaults the R code
#: passes to ``getOption()`` where it matters for every caller. The default
#: ``metacheck.llm.model`` depends on the API keys set and is an option set by
#: :func:`_init_default_model` when this module loads, as ``.onLoad()`` sets it.
_DEFAULTS: dict[str, Any] = {
    "metacheck.llm_max_calls": 30,
    "metacheck.llm_max_active": 1,
    "metacheck.llm.use": False,
    "metacheck.osf.delay": 0,
    "metacheck.osf.api": "https://api.osf.io/v2",
    "metacheck.osf.api.calls": 0,
    "metacheck.osf.cache": True,
}
_options: dict[str, Any] = {}
_options_lock = threading.Lock()
_MISSING = object()
_LOCAL_OPTIONS: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "metacheck_local_options", default=None
)

#: old spellings of the Python-only options (read and set as the new name)
_OPTION_ALIASES = {
    "pytacheck.careless": "metacheck.careless",
    "pytacheck.llm.workers": "metacheck.llm.workers",
}


def _canon(name: str) -> str:
    """The name an option is stored under: an old spelling maps to its new name."""
    return _OPTION_ALIASES.get(name, name)


def get_option(name: str, default: Any = None) -> Any:
    """R ``getOption(name, default)`` over metacheck's option store."""
    name = _canon(name)
    local = _LOCAL_OPTIONS.get()
    if local is not None and name in local:
        val = local[name]
        return _DEFAULTS.get(name, default) if val is _MISSING else val
    with _options_lock:
        if name in _options:
            return _options[name]
    return _DEFAULTS.get(name, default)


def options(values: Mapping[str, Any] | None = None, /, **kwargs: Any) -> dict[str, Any]:
    """R ``options()``: set options, returning their previous values.

    Option names contain dots, so pass a mapping
    (``options({"metacheck.osf.delay": 1})``); keyword arguments are also
    accepted with every ``_`` standing for ``.`` (so a name that itself
    contains ``_`` needs the mapping). Setting a value to ``None``
    removes the option (R ``options(x = NULL)``), restoring its default.

    An old spelling (see ``_OPTION_ALIASES``) sets the same option as its new
    name; the previous values come back keyed as the caller spelled them.
    """
    new = dict(values or {})
    new.update({k.replace("_", "."): v for k, v in kwargs.items()})
    old: dict[str, Any] = {}
    local = _LOCAL_OPTIONS.get()
    updated_local: dict[str, Any] | None = None
    with _options_lock:
        for key in new:
            ck = _canon(key)
            if local is not None and ck in local:
                v = local[ck]
                old[key] = None if v is _MISSING else v
            else:
                old[key] = _options.get(ck)
        for key, value in new.items():
            ck = _canon(key)
            if local is not None and ck in local:
                if updated_local is None:
                    updated_local = dict(local)
                updated_local[ck] = _MISSING if value is None else value
            elif value is None:
                _options.pop(ck, None)
            else:
                _options[ck] = value
    if updated_local is not None:
        _LOCAL_OPTIONS.set(updated_local)
    return old


def _init_default_model() -> None:
    """metacheck's ``.onLoad()`` default model (R/zzz.R), applied when this module loads.

    The first provider whose API key is set becomes ``metacheck.llm.model``,
    unless a model is already set, so ``llm_model(None)`` can still unset it.
    Applying it here, rather than when :mod:`metacheck.llm` loads, keeps the
    option the same before and after the LLM code is first imported.
    """
    from metacheck.llm._onload import _default_model_from_env

    model = _default_model_from_env()
    if model is None:
        return
    with _options_lock:
        _options.setdefault("metacheck.llm.model", model)


@contextlib.contextmanager
def local_options(values: Mapping[str, Any]) -> Iterator[None]:
    """Temporarily set options (``withr::local_options``)."""
    old = options(values)
    try:
        yield
    finally:
        options(old)


@contextlib.contextmanager
def _context_options(values: Mapping[str, Any]) -> Iterator[None]:
    """Thread/context-isolated option overrides (for per-module ``llm`` in parallel runs)."""
    cur = _LOCAL_OPTIONS.get()
    nxt = dict(cur) if cur is not None else {}
    for k, v in values.items():
        nxt[_canon(k)] = _MISSING if v is None else v
    token = _LOCAL_OPTIONS.set(nxt)
    try:
        yield
    finally:
        _LOCAL_OPTIONS.reset(token)


def _active_metacheck_options() -> dict[str, Any]:
    """Snapshot of active ``metacheck.*`` options (global + context-local overrides)."""
    with _options_lock:
        out = {k: v for k, v in _options.items() if k.startswith("metacheck.")}
    local = _LOCAL_OPTIONS.get()
    if local:
        for k, v in local.items():
            if not k.startswith("metacheck."):
                continue
            if v is _MISSING:
                out.pop(k, None)
            else:
                out[k] = v
    return out


def match_arg(arg: Any, choices: Sequence[str]) -> str:
    """R ``match.arg(arg)``: ``None`` or the full choice vector gives the first
    choice; otherwise an exact or unique partial match of *arg*."""
    if arg is None or (not isinstance(arg, str) and list(arg) == list(choices)):
        return choices[0]
    if isinstance(arg, str):
        if arg in choices:
            return arg
        hits = [c for c in choices if arg and c.startswith(arg)]
        if len(hits) == 1:
            return hits[0]
    quoted = ", ".join(f"“{c}”" for c in choices)
    raise ValueError(f"'arg' should be one of {quoted}")


# ---------------------------------------------------------------------------
# R/utils.R
# ---------------------------------------------------------------------------


def _is_list_cell(x: Any) -> bool:
    import numpy as np

    return isinstance(x, list | tuple | dict | set | np.ndarray)


def _col_chr(df: pd.DataFrame | None, col: str, default: str | None = None) -> list[str | None]:
    """Port of R/utils.R::.col_chr(): one column as character, ``nrow(df)`` long.

    A missing column gives *default* for every row; a list column is coerced
    element by element, and any element that is not exactly one value
    (``None``, empty, several values) becomes *default*.
    """
    if df is None:
        return []
    n = len(df)
    if n == 0:
        return []
    if col not in df.columns:
        return [default] * n
    values = df[col].tolist()
    if not any(_is_list_cell(v) for v in values):
        return [as_character(v) for v in values]

    def one(el: Any) -> str | None:
        if el is None:
            return default
        if _is_list_cell(el):
            items = list(el.values()) if isinstance(el, dict) else list(el)
            if len(items) != 1 or _is_list_cell(items[0]):
                return default
            el = items[0]
        try:
            return as_character(el)
        except Exception:
            return default

    return [one(v) for v in values]


def path_sanitize(
    path: Any,
    replacement: str = "_",
    remove_whitespace: bool = True,
    keep_sep: bool = True,
) -> Any:
    """Port of R/utils.R::path_sanitize(): make user-supplied file names safe.

    Removes control characters, replaces ``\\ : * ? " < > |`` (and ``/``
    unless *keep_sep*, and whitespace if *remove_whitespace*) with
    *replacement*, then condenses runs of *replacement*. Vectorised: a string
    gives a string, a sequence a list (``None`` stays ``None``).
    """
    # the replacement is escaped where it is searched for: "+" or "(" made the pattern
    # invalid, and "." replaced every character
    rep_esc = _regex_escape(replacement)
    rep_plus = f"({rep_esc})+"
    invalid = '[\\:*?"<>|]'
    sep = rep_esc if keep_sep else r"\/"
    ws = r"\s" if remove_whitespace else rep_esc
    x = trimws(path)
    x = gsub("[[:cntrl:]]", "", x)
    x = gsub(invalid, replacement, x)
    x = gsub(sep, replacement, x)
    x = gsub(ws, replacement, x)
    x = gsub(rep_plus, replacement, x)
    return trimws(x)


def _regex_escape(x: Any) -> Any:
    """Port of R/utils.R::.regex_escape(): text made safe to paste into a regular expression.

    A backslash is put before every character that has a meaning there
    (``[ ] { } ( ) + * ^ $ | \\ ? .``), so the text matches only itself. A string
    gives a string, a sequence a list (``None`` stays ``None``).
    """
    if x is None or isinstance(x, str):
        return None if x is None else _REGEX_SPECIAL.sub(r"\\\1", x)
    return [_regex_escape(v) for v in x]


_REGEX_SPECIAL = re.compile(r"([\]\[{}()+*^$|\\?.])")


# Conservative maximum ABSOLUTE path length metacheck will write to (Windows'
# MAX_PATH with a margin), and the per-component limit on all platforms.
_MAX_PATH_CHARS = 250 if os.name == "nt" else 4000
_MAX_COMPONENT_CHARS = 255


def _short_hash(s: str) -> str:
    """Polynomial rolling hash of the UTF-8 bytes, as 8 hex chars (R short_hash)."""
    m = 2147483647
    h = 0
    for b in s.encode("utf-8"):
        h = (h * 131 + b) % m
    return f"{h:08x}"


def _shorten_component(comp: str, budget: int) -> str:
    if len(comp) <= budget:
        return comp
    ext: str = sub(r"^.*(\.[A-Za-z0-9]{1,8})$", r"\1", comp)
    if ext == comp:
        ext = ""
    h = "-" + _short_hash(comp)
    keep = max(1, budget - len(h) - len(ext))
    return comp[:keep] + h + ext


def _normalize_path(path: str) -> str:
    """R ``normalizePath(mustWork = FALSE)``: resolved if it exists, else unchanged
    (apart from ``~`` expansion)."""
    path = os.path.expanduser(path)
    if os.path.exists(path):
        return os.path.realpath(path).replace("\\", "/")
    return path


_RESERVED_NAME = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])([.].*)?$", re.IGNORECASE)
_NOT_PORTABLE = re.compile('[<>:"|?*\x00-\x1f\x7f]')


def _portable_name(x: Sequence[str | None]) -> list[str | None]:
    """Port of R/utils.R::.portable_name(): file or folder names that every system can write.

    A name that is fine on one operating system can stop a run on another: a
    colon or ``*`` cannot be written on Windows, which also drops a final dot
    or space and reserves names such as ``CON`` and ``NUL``. The same change is
    made on every system, so a result does not depend on the computer it came
    from. ``"."`` and ``".."`` are left for the caller, which refuses a path
    that leaves its folder. A name with undecodable bytes (lone surrogates) is
    read as Latin-1, as R does. ``None`` stays ``None``.
    """
    out: list[str | None] = []
    for name in x:
        if name is None:
            out.append(None)
            continue
        if any("\udc80" <= c <= "\udcff" for c in name):
            name = name.encode("utf-8", "surrogateescape").decode("latin-1")
        if name in (".", ".."):
            out.append(name)
            continue
        fixed = _NOT_PORTABLE.sub("_", name)
        fixed = re.sub("[. ]+$", "", fixed)
        if _RESERVED_NAME.match(fixed):
            fixed = "_" + fixed
        if name and not fixed:  # only dots or spaces: nothing left
            fixed = "_"
        out.append(fixed)
    return out


def _portable_path(path: Sequence[str | None]) -> list[str | None]:
    """Port of R/utils.R::.portable_path(): :func:`_portable_name` for each part of relative paths."""
    out: list[str | None] = []
    for p in path:
        if p is None:
            out.append(None)
            continue
        parts = p.replace("\\", "/").split("/")
        if parts[-1] == "":  # R's strsplit() gives no empty part after a final "/"
            parts.pop()
        out.append("/".join(str(n) for n in _portable_name(parts)))
    return out


def _url_decode(x: Sequence[str | None]) -> list[str | None]:
    """Port of R/utils.R::.url_decode(): decode ``%``-codes in each value.

    A ``%`` that does not start a two-digit hexadecimal code (``"50%"``,
    ``"a%2"``, ``"bad%zz.png"``) is kept as written (R's ``URLdecode()`` warned
    and dropped characters or stopped). A value that cannot be decoded (``%00``
    makes an embedded NUL) is returned as given. ``None`` stays ``None``. A
    result may hold undecodable bytes (``"%FF"``) as lone surrogates.
    """
    out: list[str | None] = []
    for s in x:
        if s is None or "%" not in s:
            out.append(s)
            continue
        kept = re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", s)
        raw = re.sub(
            rb"%([0-9A-Fa-f]{2})",
            lambda m: bytes([int(m.group(1), 16)]),
            kept.encode("utf-8", "surrogateescape"),
        )
        out.append(s if b"\x00" in raw else raw.decode("utf-8", "surrogateescape"))
    return out


def _pkg_name(x: str) -> str:
    """Port of ``R/utils.R::.pkg_name()``: the name of a package a pack declares.

    A module names an R package as ``pkg``, or ``owner/pkg`` when it is only on
    GitHub. A pack names a Python package as a PEP 508 requirement: ``pkg>=1``,
    or ``pkg @ git+https://github.com/owner/pkg`` for one that is only on GitHub.
    This is the distribution's name.
    """
    m = re.match(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)", x)
    return m.group(1) if m else x.strip()


def _pkg_problem(pkg: str) -> str | None:
    """Port of ``R/utils.R::.pkg_problem()``: why a Python package cannot be imported.

    ``None`` when it imports. A package can be installed and still not load (a
    compiled part built for another system, a missing library), which Python
    reports like a package that is not installed; the message tells the two apart
    and gives the reason (metacheck #620).
    """
    import importlib
    import importlib.util

    root = pkg.split(".")[0]
    try:
        importlib.import_module(pkg)
        return None
    except ImportError as exc:
        err = " ".join(str(exc).split())
        try:
            found = importlib.util.find_spec(root)
        except (ImportError, ValueError):
            found = None
        if found is None or (isinstance(exc, ModuleNotFoundError) and exc.name == root):
            return f"the Python package '{root}' is not installed"
        where = ""
        origin = found.origin or ""
        if origin and origin not in ("namespace", "built-in", "frozen"):
            where = f" (in {os.path.dirname(os.path.dirname(origin)) or origin})"
        if len(err) > 300:
            err = err[:299] + "\u2026"
        # a compiled part that does not load: built for another system
        if re.search(r"shared object|dlopen|DLL", err):
            hint = (
                "; it was probably built for another version of the operating system, "
                "and installing it again may fix this"
            )
        else:
            hint = "; installing it again may fix this"
        return (
            f"the Python package '{root}' is installed{where} but cannot be loaded on this "
            f"computer: {err}{hint}"
        )
    except Exception as exc:  # the package's own code failed while importing
        err = " ".join(str(exc).split())
        if len(err) > 300:
            err = err[:299] + "\u2026"
        return (
            f"the Python package '{root}' is installed but cannot be loaded on this computer: "
            f"{err}; installing it again may fix this"
        )


def _pkg_github_hint(x: str) -> str:
    """Port of ``R/utils.R::.pkg_github_hint()``: how to install a GitHub-only package.

    For a requirement written as a direct reference to GitHub
    (``pkg @ git+https://github.com/owner/pkg``) that is not installed, the pip
    command that installs it; ``""`` for any other requirement.
    """
    import importlib.metadata

    if not re.search(r"@\s*(?:git\+)?https?://github\.com/", x):
        return ""
    with contextlib.suppress(importlib.metadata.PackageNotFoundError):
        importlib.metadata.version(_pkg_name(x))
        return ""
    return f"; install it from GitHub with pip install '{x.strip()}'"


def _import_failure(label: str, exc: BaseException, dependencies: Sequence[str] = ()) -> str | None:
    """The message for a module whose import failed because a package it needs is missing.

    Port of the package-problem part of ``R/module.R::module_run()``: a package that
    is not installed is told apart from one that is installed but cannot be loaded
    (with the reason), and a package a pack declares as a dependency says how to
    install it (``pip install``; a GitHub-only package written as a direct
    reference gets the command for it). ``None`` when *exc* is not about a package.
    """
    if not isinstance(exc, ImportError) or not getattr(exc, "name", None):
        return None
    problem = _pkg_problem(str(exc.name))
    if problem is None:  # it imports now: the failure was in the module's own code
        return None
    root = str(exc.name).split(".")[0]
    want = re.sub(r"[-_.]+", "-", root).lower()
    hint = ""
    for dep in dependencies:
        if re.sub(r"[-_.]+", "-", _pkg_name(dep)).lower() == want:
            hint = _pkg_github_hint(dep) or f"; install it with pip install '{dep.strip()}'"
            break
    else:
        if problem.endswith("is not installed") and dependencies:
            hint = "; the pack declares: " + ", ".join(dependencies)
    return f"The module '{label}' cannot run: {problem}{hint}."


_WEB_ADDRESS = re.compile(r"(^|[^A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]+://")


def _is_web_address(x: Any) -> Any:
    """Port of ``.is_web_address()``: TRUE for a web address, a scheme of at least two
    letters before "://" ("http", "https", "ftp", "s3", "file"), at the start of ``x`` or
    after a character that cannot belong to a scheme (``url("https://...")``). A Windows
    drive written with a double slash ("C://folder/data.csv") is a path, not a web address:
    taken for one, a file the deposit lacks was not counted missing (metacheck 0.4.4.37, #723).
    A string (or ``None``) gives a bool, a sequence a list of them, as R's vector."""
    if x is None or isinstance(x, str):
        return x is not None and _WEB_ADDRESS.search(x) is not None
    return [_is_web_address(v if isinstance(v, str) else None) for v in x]


def _lfs_pointer_size(paths: Sequence[str | None]) -> list[float]:
    """Port of ``.lfs_pointer_size()``: the size a Git LFS pointer states, for each file.

    ``-1`` when the pointer states no size, NaN when the file is no such pointer. A repository
    that keeps a file in Git LFS holds a small text file in its place ("version
    https://git-lfs.github.com/spec/v1", "oid sha256:...", "size 734003200"), and so do
    GitHub's archives and a Zenodo copy made from one: the file itself was never deposited
    (#568, #700).
    """
    out: list[float] = []
    for p in paths:
        val = float("nan")
        try:
            if (
                p is not None
                and not is_missing(p)
                and os.path.isfile(p)
                and os.path.getsize(p) < 1024
            ):
                with open(p, "rb") as fh:
                    raw = fh.read(1024)
                lines = raw.decode("utf-8", "replace").splitlines()[:3]
                if lines and lines[0].startswith("version https://git-lfs.github.com/spec/"):
                    stated = [
                        m.group(1) for ln in lines if (m := re.fullmatch(r"size ([0-9]+)", ln))
                    ]
                    # a pointer that states no size is still a pointer
                    val = float(stated[0]) if stated else -1.0
        except OSError:
            pass
        out.append(val)
    return out


def _lfs_pointer_text(
    names: Sequence[str], sizes: Sequence[float | None]
) -> tuple[list[str] | None, str | None]:
    """Port of ``.lfs_pointer_text()``: the report section and summary sentence for the files
    that are Git LFS pointers (:func:`_lfs_pointer_size`), for data_check and code_check.

    *names* are the files' paths in the repository, *sizes* the sizes their pointers state.
    Returns ``(report, summary)``, both ``None`` when there are none.
    """
    from metacheck.llm.cap_prompt import _cap_size_str

    if not len(names):
        return None, None
    n = len(names)
    sent = (
        f"{n} file{'' if n == 1 else 's'} {'is' if n == 1 else 'are'} a Git LFS pointer: the "
        "repository holds a small text file in place of the file itself, which was not "
        f"deposited, so the checks did not see {'it' if n == 1 else 'them'}"
    )
    items = []
    for nm, sz in zip(names, sizes, strict=True):
        stated = (
            "" if sz is None or sz != sz or sz < 0 else f" (the file itself is {_cap_size_str(sz)})"
        )
        items.append(f"- `{nm}`{stated}")
    return ["#### Files kept in Git LFS", sent + ":", "", *items], sent + "."


def _safe_write_path(path: str | None, root: str | None = None) -> str | None:
    """Port of R/utils.R::.safe_write_path(): shorten an over-long path.

    Over-long components (or, when the absolute path exceeds the platform
    limit, the longest components) are truncated and suffixed with a short
    hash of the original so the result stays unique; the leaf keeps its
    extension. Every part is first made portable (:func:`_portable_name`). Warns when a
    path was shortened (or is still too long).

    *root*, when given, is a folder whose names are kept (a repository's download folder): only
    the part of the path below it is shortened, unless that is not enough (metacheck #699).
    """
    if path is None or is_missing(path) or not isinstance(path, str) or path == "":
        return path

    parts: list[str] = [p if p is not None else "NA" for p in strsplit(path, r"[/\\]")]
    # every part is made portable; the drive of an absolute Windows path keeps its colon
    portable = _portable_name(parts)
    parts = [
        p if i == 0 and re.match("^[A-Za-z]:$", p) else str(q)
        for i, (p, q) in enumerate(zip(parts, portable, strict=True))
    ]
    changed = False

    new_parts = []
    for p in parts:
        if p and len(p) > _MAX_COMPONENT_CHARS:
            changed = True
            new_parts.append(_shorten_component(p, _MAX_COMPONENT_CHARS))
        else:
            new_parts.append(p)
    parts = new_parts

    long_comp, min_comp = 40, 16

    def abs_len() -> int:
        joined = "/".join(parts)
        try:
            return len(_normalize_path(joined))
        except OSError:
            return len(joined)

    # The folders of `root` are kept as they are, when the path lies below it: a repository's
    # folder shortened like any other put the files taken out of its archives in a second
    # folder beside it (github.com_Lakens_metacheck-dow-2eda7281 next to
    # github.com_Lakens_metacheck-download-test), where the repository's download budget, which
    # counts its own folder, did not see them (#699). Only when the path cannot be made short
    # enough below `root` are the folders of `root` shortened as well.
    n_fixed = 0
    if isinstance(root, str) and root != "":
        rp: list[str] = [p if p is not None else "NA" for p in strsplit(root, r"[/\\]")]
        rp_portable = _portable_name(rp)
        rp = [
            p if i == 0 and re.match("^[A-Za-z]:$", p) else str(q)
            for i, (p, q) in enumerate(zip(rp, rp_portable, strict=True))
        ]
        if len(rp) < len(parts) and parts[: len(rp)] == rp:
            n_fixed = len(rp)

    def shorten(free: list[bool]) -> None:
        nonlocal changed
        for j in range(len(parts)):
            if free[j] and len(parts[j]) > long_comp:
                parts[j] = _shorten_component(parts[j], long_comp)
                changed = True
        # Still over (very deep tree of moderate components): tighten the longest.
        while abs_len() > _MAX_PATH_CHARS and any(free):
            j = max((k for k in range(len(parts)) if free[k]), key=lambda k: (len(parts[k]), -k))
            if len(parts[j]) <= min_comp:
                break
            parts[j] = _shorten_component(parts[j], len(parts[j]) - 1)
            changed = True

    if abs_len() > _MAX_PATH_CHARS:
        shorten([k >= n_fixed for k in range(len(parts))])
        if abs_len() > _MAX_PATH_CHARS and n_fixed > 0:
            shorten([True] * len(parts))
    new_path = "/".join(parts)

    if abs_len() > _MAX_PATH_CHARS:
        warnings.warn(
            f"Path is still too long after shortening and the write may fail: {new_path} "
            f"(absolute length {abs_len()} > {_MAX_PATH_CHARS}). This usually means a very "
            "deeply nested output/repo tree; use a shorter output directory or a path "
            "outside OneDrive.",
            stacklevel=2,
        )
    elif changed:
        warnings.warn(
            "Path too long for the filesystem; shortened it (a hash keeps it unique). "
            f"Original: {path} -> {new_path}. Deeply nested repos or very long names on "
            "OneDrive/Windows hit the ~260-character limit.",
            stacklevel=2,
        )
    return new_path


# ---------------------------------------------------------------------------
# R/svutils-utils.R
# ---------------------------------------------------------------------------


def _r_in(value: Any, table: Sequence[Any]) -> bool:
    """R ``value %in% table`` for a single value (NA matches NA; str vs number
    compares as character, as ``match()`` coerces)."""
    if is_missing(value):
        return any(is_missing(t) for t in table)
    for t in table:
        if is_missing(t):
            continue
        if isinstance(value, str) != isinstance(t, str):
            if as_character(value) == as_character(t):
                return True
        elif value == t:
            return True
    return False


def rep_if(x: Any, y: Any, replace: Any = None) -> Any:
    """Port of R/svutils-utils.R::rep_if(): replace ``None`` (or values in *replace*).

    For each ``x[i]`` that is ``None`` or in *replace*, use ``y[i]`` (*y* is
    recycled to the length of *x*). Returns a list.
    """
    xs = list(x) if not isinstance(x, str) else [x]
    ys = list(y) if isinstance(y, list | tuple | range) else [y]
    table = (
        []
        if replace is None
        else (list(replace) if isinstance(replace, list | tuple) else [replace])
    )
    if not xs:
        return []
    if not ys:
        raise ValueError("attempt to replicate an object of type 'NULL'")
    out = []
    for i, xi in enumerate(xs):
        yi = ys[i % len(ys)]
        out.append(yi if xi is None or _r_in(xi, table) else xi)
    return out


_DNS_CACHE_LOCK = threading.Lock()
_DNS_CACHE: dict[str, float] = {}
_DNS_CACHE_TTL_S = 60.0
_ORIG_GETADDRINFO = socket.getaddrinfo


def online(url: str = "google.com", tries: int = 3, wait: float = 1) -> bool:
    """Port of R/svutils-utils.R::online(): does the URL's host resolve in DNS?

    A missing scheme is fine; the lookup is retried *tries* times, *wait*
    seconds apart, before reporting the host as unreachable. Positive results
    are cached briefly when using the real system resolver (bypassed whenever
    ``socket.getaddrinfo`` is monkeypatched in tests).
    """
    from metacheck import http

    s = str(url)
    host = s.split("://", 1)[1] if "://" in s else s
    host = host.split("/", 1)[0]
    getaddrinfo = socket.getaddrinfo
    use_cache = getaddrinfo is _ORIG_GETADDRINFO
    cache_key = host.lower()
    if use_cache:
        now = time.monotonic()
        with _DNS_CACHE_LOCK:
            exp = _DNS_CACHE.get(cache_key)
            if exp is not None and exp > now:
                return True
    for i in range(1, tries + 1):
        try:
            if getaddrinfo(host, None):
                if use_cache:
                    with _DNS_CACHE_LOCK:
                        if len(_DNS_CACHE) > 256:
                            _DNS_CACHE.clear()
                        _DNS_CACHE[cache_key] = time.monotonic() + _DNS_CACHE_TTL_S
                return True
        except (OSError, UnicodeError):
            pass
        if i < tries:
            http.sleep(wait)
    return False


# ---------------------------------------------------------------------------
# dplyr helpers shared by the archive *_info() functions
# ---------------------------------------------------------------------------


def left_join(
    x: pd.DataFrame,
    y: pd.DataFrame,
    by: str | Sequence[str] | Mapping[str, str],
    suffix: tuple[str, str] = (".x", ".y"),
) -> pd.DataFrame:
    """``dplyr::left_join(x, y, by, suffix)`` with dplyr's semantics.

    Keeps every row of *x* in order (a row matching several rows of *y* is
    repeated), matches ``NA`` keys to ``NA`` keys, keeps *x*'s key columns
    (dropping *y*'s), and suffixes non-key columns present in both tables. A
    mapping ``{x_col: y_col}`` joins differently-named keys (R's
    ``by = c(x_col = "y_col")``).
    """
    import pandas as pd

    if isinstance(by, str):
        pairs = [(by, by)]
    elif isinstance(by, Mapping):
        pairs = list(by.items())
    else:
        pairs = [(b, b) for b in by]
    xkeys = [a for a, _ in pairs]
    ykeys = [b for _, b in pairs]

    def key_tuple(row: Sequence[Any]) -> tuple[Any, ...]:
        return tuple("\x00NA" if is_missing(v) else _norm_key(v) for v in row)

    y_index: dict[tuple[Any, ...], list[int]] = {}
    ykey_rows = zip(*(y[k].tolist() for k in ykeys), strict=True) if len(y) else iter(())
    for j, row in enumerate(ykey_rows):
        y_index.setdefault(key_tuple(row), []).append(j)

    xi: list[int] = []
    yi: list[int | None] = []
    xkey_rows = zip(*(x[k].tolist() for k in xkeys), strict=True) if len(x) else iter(())
    for i, row in enumerate(xkey_rows):
        hits = y_index.get(key_tuple(row))
        if hits:
            for j in hits:
                xi.append(i)
                yi.append(j)
        else:
            xi.append(i)
            yi.append(None)

    left = x.iloc[xi].reset_index(drop=True)
    yrest = [c for c in y.columns if c not in ykeys]
    xcols = list(x.columns)
    out_cols: dict[str, pd.Series] = {}
    for c in xcols:
        name = c
        if c in yrest and c not in xkeys:
            name = c + suffix[0]
        out_cols[name] = left[c]
    ysel = [j if j is not None else -1 for j in yi]
    has_missing = any(j is None for j in yi)
    for c in yrest:
        name = c + suffix[1] if (c in xcols) else c
        col = y[c]
        if len(y) == 0 or has_missing:
            values = (
                [col.iloc[j] if j >= 0 else None for j in ysel] if len(y) else [None] * len(ysel)
            )
            out_cols[name] = pd.Series(values, dtype=_nullable_dtype(col.dtype))
        else:
            # pandas-stubs omits list[int] from Series.iloc's accepted keys
            out_cols[name] = col.iloc[ysel].reset_index(drop=True)  # type: ignore[call-overload]
    return pd.DataFrame(out_cols, index=pd.RangeIndex(len(xi)))


def _norm_key(v: Any) -> Any:
    """Join keys: R joins integer and double keys numerically."""
    if isinstance(v, bool):
        return v
    if isinstance(v, int | float):
        return float(v)
    try:
        import numpy as np

        if isinstance(v, np.integer | np.floating):
            return float(v)
    except ImportError:  # pragma: no cover
        pass
    return v


def _nullable_dtype(dtype: Any) -> Any:
    import pandas as pd

    from metacheck._dtypes import BOOL, FLOAT64, INT64, STRING

    if pd.api.types.is_bool_dtype(dtype):
        return BOOL
    if pd.api.types.is_integer_dtype(dtype):
        return INT64
    if pd.api.types.is_float_dtype(dtype):
        return FLOAT64
    if pd.api.types.is_string_dtype(dtype) and not pd.api.types.is_object_dtype(dtype):
        return STRING
    return object


# ---------------------------------------------------------------------------
# Messages and progress bars (ports of R/svutils-message.R, R/svutils-pb.R;
# owned by the report port)
# ---------------------------------------------------------------------------

#: Set inside :func:`suppress_messages` (a context variable, so a block that
#: silences messages in one thread or task does not silence another).
_SUPPRESS_MESSAGES: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pytacheck_suppress_messages", default=False
)


@contextlib.contextmanager
def suppress_messages() -> Iterator[None]:
    """R's ``suppressMessages()`` for :func:`message`: silence messages in the block.

    Only messages are silenced (warnings and progress bars are not, as in R),
    and only in the current thread or task, unlike switching ``verbose()``
    off, which is global.
    """
    token = _SUPPRESS_MESSAGES.set(True)
    try:
        yield
    finally:
        _SUPPRESS_MESSAGES.reset(token)


def message(*args: Any, domain: Any = None, appendLF: bool = True) -> None:  # noqa: ARG001
    """Port of metacheck's ``message()``: print a message unless ``verbose()`` is off.

    Like R's ``message()`` the parts are pasted together without separators
    and written to stderr; on a terminal the text is green, so it reads as
    information rather than a warning. ``domain`` is accepted for R
    compatibility (no translation). Nothing is printed inside
    :func:`suppress_messages`.
    """
    import sys

    from metacheck.config import verbose

    if _SUPPRESS_MESSAGES.get() or not verbose():
        return

    def part(a: Any) -> str:
        # R pastes each argument's elements with no separator (NULL gives nothing)
        if a is None:
            return ""
        if isinstance(a, str):
            return a
        if isinstance(a, list | tuple):
            return "".join(part(x) if x is not None else "NA" for x in a)
        value = as_character(a)
        return "NA" if value is None else str(value)

    text = "".join(part(a) for a in args)
    stream = sys.stderr
    try:
        interactive = stream.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if interactive:
        text = f"\033[32m{text}\033[39m"
    stream.write(text + ("\n" if appendLF else ""))
    stream.flush()


# ---------------------------------------------------------------------------
# Progress bars
# ---------------------------------------------------------------------------

# the layout words of R's progress package that callers put in a format; the
# rest of the format is the bar's text
_LAYOUT = re.compile(
    r"\s*(?:\[:bar\]|\(:spin\)|:current/:total"
    r"|:(?:bar|spin|current|total|elapsedfull|elapsed|eta|percent|rate|tick_rate|bytes)\b)"
)
_TOKEN = re.compile(r":([A-Za-z_]\w*)")
_progress_lock = threading.RLock()
_progress: Any = None  # the shared rich.progress.Progress while a bar is open
_open_bars = 0
_progress_atexit = False


_PROGRESS_REFRESH_INTERVAL = 0.1
_progress_last_refresh: float = 0.0


def _shared_progress(*, auto_refresh: bool = False) -> Any:
    """The one live display on stderr, started for the first bar (rich allows only one).

    Deterministic bars drive refreshes on ``tick()`` (throttled to 10 Hz) without
    spawning Rich's background refresh thread, avoiding ~150+ ms of thread start/join
    teardown overhead on fast runs. Indeterminate spinners keep ``auto_refresh=True``.
    """
    global _progress, _progress_atexit, _progress_last_refresh
    if _progress is None:
        import atexit
        import sys

        from rich.console import Console
        from rich.progress import (
            BarColumn,
            MofNCompleteColumn,
            Progress,
            ProgressColumn,
            SpinnerColumn,
            TextColumn,
            TimeElapsedColumn,
        )
        from rich.text import Text

        class Only(ProgressColumn):
            """A column shown for tasks with a known total (or, with ``known=False``, without)."""

            def __init__(self, column: ProgressColumn, known: bool) -> None:
                super().__init__()
                self.column, self.known = column, known

            def render(self, task: Any) -> Any:
                if (task.total is not None) == self.known:
                    return self.column.render(task)
                return Text("")

        _progress = Progress(
            Only(SpinnerColumn(), False),
            TextColumn("{task.description}", markup=False),
            Only(BarColumn(), True),
            Only(MofNCompleteColumn(), True),
            Only(TimeElapsedColumn(), True),
            console=Console(file=sys.stderr, force_jupyter=False),
            transient=True,
            auto_refresh=auto_refresh,
        )
        _progress.start()
        _progress_last_refresh = time.monotonic()
        if not _progress_atexit:
            atexit.register(_stop_progress)
            _progress_atexit = True
    return _progress


def _stop_progress() -> None:
    global _progress
    with _progress_lock:
        if _progress is not None:
            _progress.stop()
            _progress = None


class ProgressBar:
    """A progress bar on stderr (``rich.progress``), as :func:`pb` makes it.

    The words of the *format* that name a layout (``:bar``, ``:current/:total``,
    ``:elapsedfull``, ``:spin``) are not read: a bar with a known *total* shows a
    bar, the count and the elapsed time, and one without (``None`` or NaN) a
    spinner. What is left of the format is the text, and its ``:name`` tokens
    are filled from the *tokens* given to :meth:`tick`. The bar is drawn only
    on a terminal and only with ``show=True``; bars open at the same time share
    one display. A bar finishes when it reaches its total or is terminated, and
    ticking a finished bar does nothing.
    """

    def __init__(
        self, total: float | None, format: str = "[:bar] :current/:total", show: bool = True
    ):
        if total is not None and not total >= 0 and total == total:
            raise ValueError("`total` must be a non-negative number or NA")
        self.total = None if total is None or total != total else total
        self.text = _LAYOUT.sub("", format).strip()
        self.current: float = 0
        self.finished = False
        self._tokens: dict[str, Any] = {}
        self._task: Any = None
        if show:
            import sys

            global _open_bars
            with _progress_lock:
                # while a display is live, sys.stderr is rich's proxy for it
                try:
                    interactive = _progress is not None or sys.stderr.isatty()
                except (AttributeError, ValueError):
                    interactive = False
                if interactive:
                    self._task = _shared_progress(auto_refresh=self.total is None).add_task(
                        self._text(), total=self.total
                    )
                    _open_bars += 1

    def _text(self) -> str:
        return _TOKEN.sub(lambda m: str(self._tokens.get(m[1], "")), self.text)

    def tick(self, len: float = 1, tokens: Mapping[str, Any] | None = None) -> None:
        """Advance the bar by *len* ticks (0 just redraws, e.g. with new *tokens*)."""
        global _progress_last_refresh
        if self.finished:
            return
        if tokens:
            self._tokens.update(tokens)
        self.current += len
        if self._task is not None:
            with _progress_lock:
                _progress.update(
                    self._task, completed=self.current, description=self._text(), refresh=False
                )
                now = time.monotonic()
                if now - _progress_last_refresh >= _PROGRESS_REFRESH_INTERVAL:
                    _progress.refresh()
                    _progress_last_refresh = now
        if self.total is not None and self.current >= self.total:
            self.terminate()

    def update(self, ratio: float, tokens: Mapping[str, Any] | None = None) -> None:
        """Set the progress to *ratio* of the total."""
        if self.total is None:
            raise RuntimeError("Cannot update a progress bar with an unknown total")
        self.tick(ratio * self.total - self.current, tokens)

    def message(self, msg: str) -> None:
        """Print *msg* above the bar."""
        if self._task is not None and not self.finished:
            with _progress_lock:
                _progress.console.print(str(msg), markup=False, highlight=False)

    def terminate(self) -> None:
        """Finish the bar and take it off the display."""
        if self.finished:
            return
        self.finished = True
        if self._task is not None:
            global _open_bars
            with _progress_lock:
                _progress.remove_task(self._task)
                _open_bars -= 1
                if _open_bars == 0:
                    _stop_progress()


def pb(total: float | None, format: str = "[:bar] :current/:total") -> ProgressBar:
    """Port of metacheck's ``pb()``: a progress bar that respects ``verbose()``.

    With verbosity off the bar is never drawn, but ``tick()``, ``message()`` and
    ``terminate()`` still work, so callers never need to check.
    """
    from metacheck.config import verbose

    bar = ProgressBar(total, format, show=verbose())
    bar.tick(0)
    return bar


_init_default_model()


# ---------------------------------------------------------------------------
# a deposit's descriptive fields (metacheck 0.4.4.2, #634)
# ---------------------------------------------------------------------------
#
# One text value per row of an *_info() table, for repo_check's repo_metadata: who made the
# deposit, when, under what title and description. These tell a paper's own deposit from one it
# reuses; the info functions fetch them anyway, in the request that lists the files.


def _leaves(x: Any, na: Any = "NA") -> list[Any]:
    """``unlist(x)`` as text: the scalar leaves of nested lists and dicts (``None`` dropped).

    A missing leaf (NA) is *na*.
    """
    if x is None:
        return []
    if isinstance(x, Mapping):
        return [leaf for v in x.values() for leaf in _leaves(v, na)]
    if isinstance(x, list | tuple):
        return [leaf for v in x for leaf in _leaves(v, na)]
    if is_missing(x):
        return [na]
    if isinstance(x, bool):
        return ["TRUE" if x else "FALSE"]
    return [x if isinstance(x, str) else as_character(x) or ""]


def _meta_orcids(x: Any) -> str | None:
    """Port of ``.meta_orcids()``: the ORCID iDs anywhere in a cell of people, as ``"id; id"``."""
    s = " ".join(_leaves(x))
    ids = re.findall(r"\d{4}-\d{4}-\d{4}-\d{3}[0-9X]", s)
    return "; ".join(dict.fromkeys(ids)) if ids else None


def _meta_related(items: Any, rel: str, id: str) -> str | None:
    """Port of ``.meta_related()``: a deposit's related works as ``"relation:identifier | ..."``.

    From a list of records naming each work's relation and identifier under the field names
    *rel* and *id* (Zenodo: relation/identifier; Dryad: relationship/identifier; Dataverse:
    publication type/ID). ``None`` (R ``NA``) when there is none.
    """
    if items is None or not isinstance(items, list | tuple | Mapping) or len(items) == 0:
        return None
    records = list(items.values()) if isinstance(items, Mapping) else list(items)
    out: list[str] = []
    for r in records:
        if not isinstance(r, Mapping):
            continue
        i = r.get(id)
        if isinstance(i, Mapping):
            i = i.get("value")
        elif isinstance(i, list | tuple):
            i = i[0] if (len(i) and not isinstance(i[0], Mapping | list)) else None
        if i is None or is_missing(i) or not str(i if isinstance(i, str) else as_character(i)):
            continue
        k = r.get(rel)
        if isinstance(k, Mapping):
            k = k.get("value")
        elif isinstance(k, list | tuple):
            k = k[0] if (len(k) and not isinstance(k[0], Mapping | list)) else None
        kind = (
            "related"
            if k is None or is_missing(k)
            else (k if isinstance(k, str) else as_character(k))
        )
        out.append(f"{kind}:{i if isinstance(i, str) else as_character(i)}")
    return " | ".join(dict.fromkeys(out)) if out else None


def _meta_text(x: Any, n: int = 1000) -> str | None:
    """Port of ``.meta_text()``: text without HTML tags, entities or runs of spaces (<= *n*).

    A missing value stays missing (``None``): metacheck pasted it into the text as
    "NA", so a record that could not be read had the title "NA".
    """
    leaves = _leaves(x, na=None)
    if leaves and all(v is None for v in leaves):
        return None
    s = " ".join(v for v in leaves if v is not None)
    s = gsub("<[^>]+>", " ", s)
    s = gsub("&nbsp;", " ", s, fixed=True)
    s = gsub("&[a-z]+;|&#[0-9]+;", " ", s, perl=True)
    s = trimws(gsub(r"\s+", " ", s))
    if len(s) > n:
        s = s[: n - 3] + "..."
    return str(s)
