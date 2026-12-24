"""Provenance of module runs: which module, from which pack, at which commit.

:func:`module_provenance` builds the dict stored in
``ModuleOutput.run_provenance`` (alias ``.provenance``) on every
:func:`metacheck.module.module_run`::

    {"id": "psych::apa_df", "name": "apa_df", "pack": "psych", "version": "1.2.0",
     "trust": "store", "reviewed": "2026-09-01",
     "source": {"github": "janedoe/pytacheck-psych", "rev": "<40 hex>"},
     "sha256": "<module file sha256>", "modified": false,
     "args": {"strict": true}, "requires": []}

It is a plain attribute, never part of ``keys()``, ``results()`` or the
parity encoding. Built-in runs never import :mod:`metacheck.packs`.
"""

from __future__ import annotations

import hashlib
import inspect
import math
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from metacheck.module import ModuleSpec

__all__ = [
    "RUN_SCHEMA",
    "RUN_SCHEMAS",
    "ModuleChain",
    "RunRecord",
    "bind_args",
    "builtin_source",
    "file_sha256",
    "json_safe",
    "module_identity",
    "module_provenance",
    "rerun",
    "run_modules",
]

_sha_cache: dict[str, tuple[tuple[int, int, int], str]] = {}
#: Files modified less than this long ago are not cached: rewritten again within
#: the same tick of the filesystem clock (a few ms; 2 s on FAT), a file keeps its
#: mtime, size and inode, and the cache would serve the old hash (git's "racily
#: clean" entries).
_RACY_NS = 3_000_000_000


def file_sha256(path: str | os.PathLike[str]) -> str:
    """The sha256 hex digest of a file, cached against its ``(mtime_ns, size, inode)``."""
    key = os.fspath(path)
    now = time.time_ns()  # before the stat: later writes get a later mtime
    st = os.stat(key)
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    hit = _sha_cache.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    h = hashlib.sha256()
    with open(key, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if now - st.st_mtime_ns >= _RACY_NS:
        _sha_cache[key] = (sig, digest)
    return digest


def builtin_source() -> dict[str, str]:
    """Provenance ``source`` of built-in modules."""
    from metacheck._version import UPSTREAM, __version__

    return {
        "builtin": f"pytacheck {__version__}",
        "upstream": f"{UPSTREAM['version']}@{UPSTREAM['commit'][:10]}",
    }


def _summary(value: Any) -> str | None:
    """A short stand-in for a large object (a DataFrame, an array, a paper), not its repr."""
    shape = getattr(value, "shape", None)
    if isinstance(shape, tuple) and all(isinstance(n, int) for n in shape):
        return f"<{type(value).__name__} {'x'.join(map(str, shape))}>"
    from metacheck.papers.model import Paper, PaperList

    if isinstance(value, Paper):
        return f"<Paper {value.paper_id}>"
    if isinstance(value, PaperList):
        return f"<PaperList of {len(value)}>"
    return None


def json_safe(value: Any) -> Any:
    """*value* as JSON data; anything that is not JSON is stored as its ``repr``.

    Large objects (DataFrames, arrays, papers) are summarised as their type and
    shape instead, so provenance stays cheap to build.
    """
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if isinstance(value, list | tuple):
        return [json_safe(v) for v in value]
    if isinstance(value, Mapping) and all(isinstance(k, str) for k in value):
        return {k: json_safe(v) for k, v in value.items()}
    summary = _summary(value)
    if summary is not None:
        return summary
    text = repr(value)
    return text if len(text) <= 1000 else text[:997] + "..."


@lru_cache(maxsize=512)
def _signature(func: Callable[..., Any]) -> inspect.Signature | None:
    try:
        return inspect.signature(func)
    except (TypeError, ValueError):
        return None


def bind_args(
    func: Callable[..., Any], paper: Any, kwargs: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The effective arguments of ``func(paper, **kwargs)`` (defaults applied, paper left out).

    ``None`` when the call does not bind (the call itself will then raise).
    """
    sig = _signature(func)
    if sig is None:
        return None
    try:
        bound = sig.bind(paper, **kwargs)
    except TypeError:
        return None
    bound.apply_defaults()
    out: dict[str, Any] = {}
    for i, (name, value) in enumerate(bound.arguments.items()):
        kind = sig.parameters[name].kind
        if i == 0 and kind is not inspect.Parameter.VAR_KEYWORD:
            continue  # the paper
        if kind is inspect.Parameter.VAR_KEYWORD:
            out.update(value)
        elif kind is inspect.Parameter.VAR_POSITIONAL:
            if value:
                out[name] = list(value)
        else:
            out[name] = value
    return out


def _sha(spec: ModuleSpec) -> str | None:
    if not spec.path:
        return None
    try:
        return file_sha256(spec.path)
    except OSError:
        return None


def _is_pack_module(spec: ModuleSpec) -> bool:
    modname = getattr(spec.func, "__module__", None) or ""
    from metacheck.module import PACK_ROOTS

    return bool(spec.pack) or modname.startswith(tuple(r + "." for r in PACK_ROOTS))


def module_provenance(spec: ModuleSpec, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The provenance record of one run of *spec* with effective arguments *args*."""
    pack: str | None = None
    version: str | None = None
    trust = "local"
    reviewed: str | None = None
    modified = False
    sha = _sha(spec)
    if spec.pack == "metacheck":
        from metacheck._version import __version__

        pack, version, trust, source = "metacheck", __version__, "builtin", builtin_source()
    elif _is_pack_module(spec):
        from metacheck.packs.registry import integrity, pack_for_spec

        found = pack_for_spec(spec)
        pack = found.name if found is not None else spec.pack
        source = {}
        if found is not None:
            version, trust, reviewed = found.version, found.trust, found.reviewed
            source = dict(found.source)
            modified = bool(integrity(found))
    else:
        # not in a pack: a pip-installed plugin (legacy entry point) or local code
        modname = getattr(spec.func, "__module__", None) or ""
        parts = set(Path(spec.path).parts) if spec.path else set()
        trust = "dist" if parts & {"site-packages", "dist-packages"} else "local"
        source = {"path": spec.path} if spec.path else {"module": modname}
    return {
        "id": f"{pack}::{spec.name}" if pack else spec.name,
        "name": spec.name,
        "pack": pack,
        "version": version,
        "trust": trust,
        "reviewed": reviewed,
        "source": source,
        "sha256": sha,
        "modified": modified,
        "args": json_safe(dict(args or {})),
        "requires": list(spec.requires),
    }


def module_identity(spec: ModuleSpec, provenance: Mapping[str, Any]) -> tuple[Any, ...]:
    """What makes two runs of a module the same code: pack, rev, file hash and function.

    The function object itself is part of it: two functions can share a name
    and a source file (a factory, a redefinition in a notebook) and still
    differ. Only a module file loaded by path (re-executed on every call, as
    R's ``source()``) is identified by its file hash alone, since its function
    is new each time.
    """
    source = provenance.get("source") or {}
    rev = source.get("rev") if isinstance(source, Mapping) else None
    sha = provenance.get("sha256")
    modname = getattr(spec.func, "__module__", None) or ""
    code: Any = (sha, spec.func)
    if sha and modname.startswith("pytacheck_user_module_"):
        code = (sha, getattr(spec.func, "__qualname__", spec.name))
    return (provenance.get("pack"), rev or provenance.get("version"), code, spec.name)


# ---------------------------------------------------------------------------
# Run records (metacheck.run/2), running a selection, and reruns
# ---------------------------------------------------------------------------

#: the schema id written
RUN_SCHEMA = "metacheck.run/2"
#: older schema ids, still read (and upgraded to :data:`RUN_SCHEMA`)
LEGACY_RUN_SCHEMAS = ("pytacheck.run/1",)
#: every schema id read; test ``record["schema"] in RUN_SCHEMAS``
RUN_SCHEMAS = (RUN_SCHEMA, *LEGACY_RUN_SCHEMAS)
#: keys of the older schema -> their names now
_LEGACY_RUN_KEYS = {"pytacheck": "version", "metacheck": "r_reference"}
#: ``id`` of the ``<script type="application/json">`` that embeds a record in HTML reports
RUN_SCRIPT_ID = "metacheck-run"
#: every script ``id`` read (the first is written)
_RUN_SCRIPT_IDS = (RUN_SCRIPT_ID, "pytacheck-run")
_RUN_SCRIPT_RE = re.compile(
    r'<script[^>]*id="(?:' + "|".join(map(re.escape, _RUN_SCRIPT_IDS)) + r')"[^>]*>(.*?)</script>',
    re.DOTALL,
)
_FAILED_TEXT = "This module failed to run"


def _utc_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _paper_ids(papers: Any) -> list[str]:
    from metacheck.papers.model import Paper, PaperList

    if isinstance(papers, Paper):
        return [str(papers.paper_id)]
    if isinstance(papers, PaperList):
        return [str(n) for n in papers.names]
    if isinstance(papers, list | tuple):
        return [i for p in papers for i in _paper_ids(p)]
    return []


def _environment() -> dict[str, Any]:
    env: dict[str, Any] = {}
    try:
        from metacheck.io.bibr import bibr_version

        env["bibr"] = bibr_version()
    except Exception:  # pragma: no cover - bibr probing must never break a record
        env["bibr"] = None
    return env


@dataclass
class RunRecord:
    """What ran, from where, with which arguments (``metacheck.run/2``).

    Built by :func:`run_modules` (and the CLI, API and reports) from the
    provenance of every module that ran. It is JSON: :meth:`write` /
    :meth:`read` a file, :meth:`to_html` embeds it in a report as
    ``<script type="application/json" id="metacheck-run">``, and
    :func:`rerun` replays it. ``version`` is this package's version and
    ``r_reference`` the R metacheck release and commit it is compared against.
    Records of the older schema are read too, and keys a record does not
    know are ignored. A run on a data package (``metacheck package``) has no
    papers; ``package`` then holds its ``name``, ``source`` and whether it was
    an ``archive``.
    """

    created: str
    version: str
    r_reference: dict[str, str]
    python: str
    platform: str
    preset: str | None = None
    preset_source: str | None = None
    offline: bool = False
    dropped: list[str] = field(default_factory=list)
    papers: list[str] = field(default_factory=list)
    modules: list[dict[str, Any]] = field(default_factory=list)
    environment: dict[str, Any] = field(default_factory=dict)
    schema: str = RUN_SCHEMA
    package: dict[str, Any] | None = None

    @classmethod
    def build(
        cls,
        outputs: Any = (),
        *,
        selection: Any = None,
        papers: Any = None,
    ) -> RunRecord:
        """A record for module *outputs* (a list, or a mapping such as a report's).

        *selection* (a :class:`metacheck.presets.Selection`) supplies the
        preset, where it came from, ``offline`` and the dropped modules.
        """
        import platform as _platform
        import sys

        from metacheck._version import UPSTREAM, __version__

        items = list(outputs.values()) if isinstance(outputs, Mapping) else list(outputs)
        modules = []
        for out in items:
            prov = getattr(out, "run_provenance", None)
            entry = dict(prov) if isinstance(prov, Mapping) else {}
            label = str(getattr(out, "module", "") or entry.get("name") or "")
            entry.setdefault("id", label)
            entry.setdefault("name", label)
            if "status" not in entry:
                failed = (
                    prov is None
                    and getattr(out, "traffic_light", None) == "fail"
                    and getattr(out, "summary_text", None) == _FAILED_TEXT
                )
                entry["status"] = "fail" if failed else "ok"
                if failed:
                    entry["error"] = str(getattr(out, "report", "") or "")
            if label and label != entry["name"]:
                entry["label"] = label
            modules.append(json_safe(entry))
        if papers is None:
            papers = next(
                (getattr(o, "paper", None) for o in items if getattr(o, "paper", None) is not None),
                None,
            )
        return cls(
            created=_utc_now(),
            version=__version__,
            r_reference={"version": UPSTREAM["version"], "commit": UPSTREAM["commit"][:10]},
            python=_platform.python_version(),
            platform=sys.platform,
            preset=getattr(selection, "preset", None),
            preset_source=getattr(selection, "source", None),
            offline=bool(getattr(selection, "offline", False)),
            dropped=[str(d) for d in getattr(selection, "dropped", []) or []],
            papers=_paper_ids(papers),
            modules=modules,
            environment=_environment(),
        )

    @property
    def pytacheck(self) -> str:
        """:attr:`version`, under the name 0.4.0a1 used (read only)."""
        return self.version

    @property
    def metacheck(self) -> dict[str, str]:
        """:attr:`r_reference`, under the name 0.4.0a1 used (read only)."""
        return self.r_reference

    def to_dict(self) -> dict[str, Any]:
        """The record as JSON data (key order as in the spec)."""
        return {
            "schema": RUN_SCHEMA,  # never an older id over the new keys
            "created": self.created,
            "version": self.version,
            "r_reference": dict(self.r_reference),
            "python": self.python,
            "platform": self.platform,
            "preset": self.preset,
            "preset_source": self.preset_source,
            "offline": self.offline,
            "dropped": list(self.dropped),
            "papers": list(self.papers),
            "modules": [dict(m) for m in self.modules],
            "environment": dict(self.environment),
            **({"package": dict(self.package)} if self.package else {}),
        }

    def to_json(self, indent: int | None = 2) -> str:
        import json

        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    def write(self, path: str | os.PathLike[str]) -> Path:
        """Write the record as JSON; returns the path."""
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(self.to_json() + "\n", encoding="utf-8")
        return out

    def to_html(self) -> str:
        """The record as an HTML ``<script type="application/json" id="metacheck-run">``."""
        body = self.to_json(indent=None).replace("</", "<\\/")
        return f'<script type="application/json" id="{RUN_SCRIPT_ID}">{body}</script>'

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunRecord:
        """A record from its JSON data; an older schema is upgraded, unknown keys are ignored."""
        from metacheck.module import ModuleError

        schema = data.get("schema") if isinstance(data, Mapping) else None
        if not isinstance(schema, str) or schema not in RUN_SCHEMAS:
            raise ModuleError(
                "Not a metacheck run record (schema metacheck.run/2 or pytacheck.run/1)"
            )
        if schema != RUN_SCHEMA:
            data = dict(data)
            for old, new in _LEGACY_RUN_KEYS.items():
                if old in data:
                    value = data.pop(old)
                    data.setdefault(new, value)  # a key already under its new name wins
            data["schema"] = RUN_SCHEMA
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})

    @classmethod
    def from_html(cls, html: str) -> RunRecord:
        """The record embedded in an HTML report."""
        import json

        from metacheck.module import ModuleError

        m = _RUN_SCRIPT_RE.search(html)
        if m is None:
            raise ModuleError("This HTML file has no embedded metacheck run record")
        return cls.from_dict(json.loads(m.group(1).replace("<\\/", "</")))

    @classmethod
    def read(cls, source: Any) -> RunRecord:
        """A record from a file (JSON, or an HTML report embedding one), JSON text or a dict."""
        import json

        if isinstance(source, RunRecord):
            return source
        if isinstance(source, Mapping):
            return cls.from_dict(source)
        text = str(source)
        if not text.lstrip().startswith(("{", "<")):
            text = Path(source).read_text(encoding="utf-8")
        if text.lstrip().startswith("<"):
            return cls.from_html(text)
        return cls.from_dict(json.loads(text))


class ModuleChain(list):  # type: ignore[type-arg]
    """The outputs of :func:`run_modules`, in run order, with the run record.

    ``last`` is the final output (its ``summary_table`` combines every
    module's), ``paper`` the input and ``run_record`` the :class:`RunRecord`.
    """

    def __init__(
        self,
        outputs: Any = (),
        *,
        paper: Any = None,
        selection: Any = None,
        run_record: RunRecord | None = None,
    ) -> None:
        super().__init__(outputs)
        self.paper = paper
        self.selection = selection
        self.run_record = run_record

    @property
    def last(self) -> Any:
        return self[-1] if self else None

    @property
    def summary_table(self) -> Any:
        return self[-1].summary_table if self else None

    def outputs(self) -> dict[str, Any]:
        """Outputs by label (R's ``report_module_run()`` list, before sorting)."""
        return {o.module: o for o in self}

    @property
    def files(self) -> dict[str, str | bytes]:
        """The files the modules handed back, by file name (``{}`` when none did).

        Each value is the file's content: ``str`` (text, to be written as UTF-8) or
        ``bytes``. See :func:`metacheck.module.module_files`; a name that clashes
        with an earlier module's file gets the module's name in front.
        """
        from metacheck.module import module_files

        return module_files(self)


def _entries(selection: Any) -> list[tuple[Any, dict[str, Any]]]:
    if selection is None:
        from metacheck.presets import select

        return list(select())
    if isinstance(selection, str | os.PathLike) or callable(selection):
        return [(os.fspath(selection) if isinstance(selection, os.PathLike) else selection, {})]
    out = []
    for item in selection:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], Mapping):
            out.append((item[0], dict(item[1])))
        else:
            out.append((item, {}))
    return out


def _failed_output(
    paper: Any, op: Any, ref: Any, label: str, args: Mapping[str, Any], exc: Exception
) -> Any:
    """R's ``report_module_run()`` error handler: a ``fail`` output that keeps the chain."""
    from dataclasses import replace

    import pandas as pd

    from metacheck.module import ModuleOutput, module_find
    from metacheck.papers.model import PaperList

    prev: dict[str, Any] = {}
    if isinstance(op, ModuleOutput):
        prev = dict(op.prev_outputs or {})
        prev[op.module] = replace(op, prev_outputs={}, paper=None)
        summary_table = op.summary_table
    else:
        summary_table = None
    if summary_table is None:
        ids = paper.names if isinstance(paper, PaperList) else [getattr(paper, "paper_id", None)]
        summary_table = pd.DataFrame({"paper_id": pd.Series(ids, dtype="string")})
    try:
        prov: dict[str, Any] = module_provenance(module_find(ref), args)
    except Exception:
        prov = {"id": str(ref), "name": label, "pack": None, "args": json_safe(dict(args))}
    prov["status"] = "fail"
    prov["error"] = str(exc)
    return ModuleOutput(
        module=label,
        title=label,
        section=None,  # type: ignore[arg-type]  # R's failed output has no section
        table=None,
        report=str(exc),
        traffic_light="fail",
        summary_text=_FAILED_TEXT,
        summary_table=summary_table,
        paper=paper,
        prev_outputs=prev,
        run_provenance=prov,
    )


def _run_entries_parallel(
    paper: Any,
    entries: list[tuple[Any, dict[str, Any]]],
    labels: list[str],
    workers: int,
) -> list[Any]:
    """Run ``run_modules()`` entries over the module DAG, assembling outputs in input order."""
    import warnings
    from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
    from contextvars import copy_context
    from dataclasses import replace

    import pandas as pd

    from metacheck.core.errors import StaleDocumentError
    from metacheck.core.scope import running_module
    from metacheck.module import ModuleOutput, module_find, module_run
    from metacheck.papers.ids import resolve
    from metacheck.papers.model import Paper, PaperList
    from metacheck.report.report import _merge_summary_table, _module_dag

    refs = [ref for ref, _ in entries]
    n = len(entries)
    deps = _module_dag(refs, labels)
    dependents: list[list[int]] = [[] for _ in range(n)]
    remaining: list[set[int]] = []
    for i, d in enumerate(deps):
        remaining.append(set(d))
        for j in d:
            dependents[j].append(i)

    if isinstance(paper, PaperList):
        run_paper: Any = resolve(paper)
        base_summary = pd.DataFrame({"paper_id": pd.Series(run_paper.names, dtype="string")})
    elif isinstance(paper, Paper):
        run_paper = paper
        base_summary = pd.DataFrame({"paper_id": pd.Series([run_paper.paper_id], dtype="string")})
    elif isinstance(paper, list | tuple) and all(isinstance(p, Paper) for p in paper):
        run_paper = resolve(PaperList(paper))
        base_summary = pd.DataFrame({"paper_id": pd.Series(run_paper.names, dtype="string")})
    elif isinstance(paper, pd.DataFrame):
        run_paper = paper
        base_summary = (
            pd.DataFrame(
                {"paper_id": run_paper["paper_id"].astype("string").reset_index(drop=True)}
            )
            if "paper_id" in run_paper.columns
            else pd.DataFrame()
        )
    else:
        run_paper = paper
        base_summary = pd.DataFrame(
            {"paper_id": pd.Series([getattr(run_paper, "paper_id", None)], dtype="string")}
        )

    completed: list[Any] = [None] * n
    failed_exc: list[Exception | None] = [None] * n

    def _exec_one(
        idx: int, inp: Any, ref: Any, label: str, mod_args: dict[str, Any]
    ) -> tuple[int, Any, Exception | None]:
        try:
            with running_module(label):
                return idx, module_run(inp, ref, **mod_args), None
        except StaleDocumentError:
            raise
        except Exception as exc:
            return idx, None, exc

    def _input_for(idx: int) -> Any:
        u = deps[idx]
        if not u:
            return run_paper
        prev_map: dict[str, Any] = {}
        for j in u[:-1]:
            mo = completed[j]
            prev_map[mo.module] = replace(mo, paper=None, summary_table=None, prev_outputs={})
        last_mo = completed[u[-1]]
        return replace(
            last_mo,
            paper=run_paper,
            summary_table=base_summary.copy(),
            prev_outputs=prev_map,
        )

    in_flight: dict[Future[tuple[int, Any, Exception | None]], int] = {}
    with ThreadPoolExecutor(max_workers=min(workers, n)) as pool:

        def _submit(idx: int) -> None:
            ref, mod_args = entries[idx]
            ctx = copy_context()
            fut = pool.submit(
                ctx.run, _exec_one, idx, _input_for(idx), ref, labels[idx], dict(mod_args)
            )
            in_flight[fut] = idx

        for i in range(n):
            if not remaining[i]:
                _submit(i)

        while in_flight:
            done_futs, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for fut in done_futs:
                i = in_flight.pop(fut)
                try:
                    _, out, exc = fut.result()
                except StaleDocumentError:
                    for pending in in_flight:
                        pending.cancel()
                    raise
                if exc is not None:
                    failed_exc[i] = exc
                    ref, mod_args = entries[i]
                    completed[i] = _failed_output(run_paper, None, ref, labels[i], mod_args, exc)
                else:
                    completed[i] = out
                for dep_i in dependents[i]:
                    remaining[dep_i].discard(i)
                    if not remaining[dep_i]:
                        _submit(dep_i)

    # Assemble outputs & summary_table in exact input order matching serial execution.
    outputs: list[Any] = []
    prev_mo: Any = None
    prev_map_acc: dict[str, Any] = {}
    for i in range(n):
        ref, mod_args = entries[i]
        label = labels[i]
        mo = completed[i]
        exc = failed_exc[i]
        if exc is not None:
            warnings.warn(f"Error in {label}", stacklevel=3)
            op = _failed_output(paper, prev_mo, ref, label, mod_args, exc)
            if isinstance(prev_mo, ModuleOutput):
                prev_map_acc[prev_mo.module] = replace(prev_mo, prev_outputs={}, paper=None)
            outputs.append(op)
            prev_mo = op
            continue

        if prev_mo is None:
            outputs.append(mo)
            prev_mo = mo
            continue

        cur_st = (
            prev_mo.summary_table
            if getattr(prev_mo, "summary_table", None) is not None
            else pd.DataFrame({"paper_id": pd.Series([], dtype="string")})
        )
        mod_st = getattr(mo, "summary_table", None)
        extra_cols = (
            [c for c in mod_st.columns if c != "paper_id"]
            if isinstance(mod_st, pd.DataFrame) and "paper_id" in mod_st.columns
            else []
        )
        if extra_cols:
            if "paper_id" not in cur_st.columns:
                warnings.warn(f"Error in {label}", stacklevel=3)
                op = _failed_output(
                    paper,
                    prev_mo,
                    ref,
                    label,
                    mod_args,
                    ValueError("Join columns in `x` must be present in the data."),
                )
                outputs.append(op)
                prev_mo = op
                continue
            spec = module_find(ref)
            suffix = "." + (Path(spec.path).stem if spec.path else spec.name)
            cur_st = _merge_summary_table(cur_st, mod_st, suffix)
        prev_map_acc[prev_mo.module] = replace(
            prev_mo, paper=None, summary_table=None, prev_outputs={}
        )
        assembled = replace(mo, summary_table=cur_st, prev_outputs=dict(prev_map_acc))
        outputs.append(assembled)
        prev_mo = assembled
    return outputs


def run_modules(
    paper: Any,
    selection: Any = None,
    *,
    record: str | os.PathLike[str] | None = None,
    parallel: bool | int | str | None = None,
) -> ModuleChain:
    """Run a selection in order, chaining outputs, inside a run session.

    *selection* is a :class:`metacheck.presets.Selection` (from
    :func:`metacheck.presets.select`), a list of ``(ref, args)`` or of refs,
    or one ref; ``None`` runs ``select()``'s default. As in metacheck's
    ``report_module_run()``, a module that errors becomes a ``"fail"``
    output (with a warning) and the chain goes on. The result carries a
    :class:`RunRecord` as ``run_record``, also written to *record* when given.

    *parallel* controls DAG-based concurrent execution across independent
    modules (default ``"auto"``, which enables parallelism automatically when
    network- or LLM-bound modules can overlap; pass ``False`` for serial or
    ``True`` / an integer worker count to force parallelism). Identical
    metadata GET/HEAD requests are coalesced for the duration of the run.

    **Modules must not edit a paper in place.** The run reads each paper's text
    and section tables once (a paper's indexed Doc is built for the first module
    and reused by the others), so an in-place edit by one module (for example
    ``paper.text.loc[...] = ...``) is not seen by the modules after it. Copy the
    paper (``paper.copy()``) and return the copy instead. With
    ``METACHECK_CHECK_MUTATION=1`` (CI) such an edit raises
    :class:`~metacheck.core.errors.StaleDocumentError` before the next module,
    naming the one that made it.
    """
    import warnings

    from metacheck import http
    from metacheck.core.errors import StaleDocumentError
    from metacheck.core.scope import (
        check_mutation,
        mutation_check_enabled,
        running_module,
        trusted_scope,
    )
    from metacheck.module import ModuleOutput, module_run, run_session, use
    from metacheck.modules._scale_check import _scale_check_args
    from metacheck.presets import label as label_of
    from metacheck.report.report import _prefetch_pubpeer, _resolve_workers

    entries = _entries(selection)
    offline_sel = bool(getattr(selection, "offline", False))
    refs = [ref for ref, _ in entries]
    labels = [label_of(ref) for ref in refs]
    args_map = {lbl: a for lbl, (_, a) in zip(labels, entries, strict=True) if a}
    if len(set(labels)) == len(labels):
        # codebook_check finds the scales that scale_check reports, as in report_module_run()
        args_map = _scale_check_args(refs, args_map, labels)
        entries = [
            (ref, args_map.get(lbl, a)) for lbl, (ref, a) in zip(labels, entries, strict=True)
        ]
    workers = _resolve_workers(parallel, refs, labels, args_map)
    use_parallel = (
        workers > 1
        and len(entries) > 1
        and not isinstance(paper, ModuleOutput)
        and not mutation_check_enabled()
        and len(set(labels)) == len(labels)
    )
    outputs: list[Any] = []
    # a trusted scope (run_session() alone grants none): the chain does not edit
    # its papers, so each paper's Doc is built once for all the modules;
    # a request session coalesces identical metadata GET/HEAD calls across modules
    with (
        use(offline=True if offline_sel else None),
        run_session(),
        trusted_scope(),
        http._request_session(),
    ):
        _prefetch_pubpeer(paper, refs, args_map)
        if use_parallel:
            outputs = _run_entries_parallel(paper, entries, labels, workers)
        else:
            op = paper
            ran: str | None = None
            for (ref, args), label in zip(entries, labels, strict=True):
                check_mutation(ran)  # the module before edited a paper in place (CI check)
                try:
                    with running_module(label):
                        op = module_run(op, ref, **args)
                except StaleDocumentError:
                    raise
                except Exception as exc:
                    warnings.warn(f"Error in {label}", stacklevel=2)
                    op = _failed_output(paper, op, ref, label, args, exc)
                outputs.append(op)
                ran = label
            check_mutation(ran)
    chain = ModuleChain(outputs, paper=paper, selection=selection)
    chain.run_record = RunRecord.build(chain, selection=selection, papers=paper)
    if record is not None:
        chain.run_record.write(record)
    return chain


def _refused(msg: str) -> Exception:
    """A rerun refusal (never replayed as a failed module)."""
    from metacheck.module import ModuleError

    exc = ModuleError(msg)
    exc.__pytacheck_refused__ = True  # type: ignore[attr-defined]
    return exc


def _refuse(msg: str, allow: bool) -> None:
    import warnings

    if not allow:
        raise _refused(msg + " (pass allow_modified=True / --allow-modified to run it anyway)")
    warnings.warn(msg, stacklevel=3)


def _differs(path: Path, want: str | None) -> bool:
    """Whether the file at *path* is not the recorded one (hashed, never imported)."""
    if not want:
        return False
    try:
        return file_sha256(path) != want
    except OSError:
        return True


def _rerun_pack_spec(
    entry: Mapping[str, Any], *, install: bool, yes: bool, allow_modified: bool
) -> Any:
    """The spec of a recorded pack module, verified *before* its code is imported."""
    import warnings

    from metacheck.module import ModuleError
    from metacheck.packs.manifest import PackError
    from metacheck.packs.registry import (
        _installed_pack,
        get_pack,
        install_dir,
        integrity,
        load_module,
    )

    name, pack_name = entry["name"], entry["pack"]
    source = dict(entry.get("source") or {})
    rev = source.get("rev")
    pack = None
    try:
        active = get_pack(pack_name)
        if active.kind in ("path", "dist") or not rev or active.rev == rev:
            pack = active
    except PackError:
        pass
    if pack is None and rev:
        pin = {"rev": rev, "source": {k: v for k, v in source.items() if k != "rev"}}
        if not install_dir(pack_name, pin).is_dir():
            if not install:
                raise ModuleError(
                    f"The pack '{pack_name}' at {rev[:12]} (used by {entry.get('id')}) is not "
                    "installed; rerun with install=True (--install) to fetch it"
                )
            from metacheck.packs.install import _Candidate, _install

            cand = _Candidate(
                name=pack_name,
                source=pin["source"],
                rev=rev,
                version=entry.get("version"),
                store=None,
            )
            cand.notes.append("Installed to rerun a run record; it is not pinned in config.")
            _install(cand, scope=None, yes=yes)
        pack = _installed_pack(pack_name, pin, origin="run record")
    if pack is None:
        raise ModuleError(f"The pack '{pack_name}' (used by {entry.get('id')}) is not available")
    if pack.kind == "installed":
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            bad = integrity(pack)
        if bad:
            _refuse(
                f"The installed pack '{pack_name}' was modified: {', '.join(bad)}", allow_modified
            )
    if pack.has_module(name) and _differs(pack.module_path(name), entry.get("sha256")):
        _refuse(
            f"The module file of '{entry.get('id')}' differs from the recorded one", allow_modified
        )
    return pack, load_module(pack, name)


def _rerun_local_ref(entry: Mapping[str, Any], *, allow_modified: bool, yes: bool) -> Any:
    """What to run for a recorded module outside any pack, checked before it is imported.

    A record is shareable data, so a recorded file outside the working
    directory runs only after the user agrees (or with ``yes=True``).
    """
    from metacheck.module import _allow_local, _locate
    from metacheck.packs import ui

    name = str(entry.get("name") or entry.get("id"))
    want = entry.get("sha256")
    path = (entry.get("source") or {}).get("path")
    if path and Path(path).is_file() and _allow_local():
        target = Path(path).resolve()
        if not target.is_relative_to(Path.cwd().resolve()) and not yes:
            question = f"The run record runs the module file {target}, outside this folder. Run it?"
            if not ui.confirm(question):
                raise _refused(
                    f"Not running {target} from the run record (pass yes=True / --yes to allow it)"
                )
        if _differs(target, want):
            _refuse(
                f"The module file of '{entry.get('id')}' differs from the recorded one",
                allow_modified,
            )
        return str(path)
    kind, where = _locate(name)
    file = where if kind == "file" else where[0].module_path(name) if kind == "pack" else None
    if file is not None and _differs(Path(file), want):
        _refuse(
            f"The module file of '{entry.get('id')}' differs from the recorded one", allow_modified
        )
    return name


def rerun(
    record: Any,
    paper: Any,
    *,
    install: bool = False,
    allow_modified: bool = False,
    yes: bool = False,
) -> ModuleChain:
    """Replay a run record on *paper*: the same modules, code revisions and arguments.

    Pack modules run from the recorded commit (``install=True`` fetches a
    missing one, asking first unless ``yes=True``; it is not pinned). A module
    whose file differs from the record's sha256, or an installed pack that
    was modified after install, is refused unless ``allow_modified=True``;
    files are checked before any of their code is imported. A module that
    failed in the recorded run and cannot be found now fails again (with a
    warning) instead of stopping the rerun. Built-in modules come from this
    pytacheck; a different version or file hash only warns.
    """
    import warnings

    from metacheck._version import __version__
    from metacheck.module import ModuleError, module_find
    from metacheck.presets import Selection

    rec = RunRecord.read(record)
    entries: list[tuple[Any, dict[str, Any]]] = []
    for m in rec.modules:
        name = str(m.get("name") or m.get("id"))
        args = dict(m.get("args") or {})
        pack = m.get("pack")
        want = m.get("sha256")
        try:
            if pack == "metacheck":
                spec = module_find(name)
                if m.get("version") != __version__ or (want and _sha(spec) != want):
                    warnings.warn(
                        f"The built-in module '{name}' comes from pytacheck {__version__}; "
                        f"the record used {m.get('version')}",
                        stacklevel=2,
                    )
                entries.append((name, args))
                continue
            if pack:
                _pk, spec = _rerun_pack_spec(
                    m, install=install, yes=yes, allow_modified=allow_modified
                )
                entries.append((spec, args))
            else:
                entries.append((_rerun_local_ref(m, allow_modified=allow_modified, yes=yes), args))
        except ModuleError as exc:
            if m.get("status") != "fail" or getattr(exc, "__pytacheck_refused__", False):
                raise
            # it failed in the recorded run too (e.g. a module not ported yet): fail it again
            warnings.warn(
                f"'{m.get('id') or name}' failed in the recorded run and still cannot be run: {exc}",
                stacklevel=2,
            )
            entries.append((str(m.get("id") or name), args))
    selection = Selection(
        entries,
        preset=rec.preset,
        source=f"rerun of a record created {rec.created}",
        dropped=rec.dropped,
        offline=rec.offline,
    )
    return run_modules(paper, selection)
