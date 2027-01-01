"""The ``pytacheck`` command line.

Examples::

    pytacheck init                                   # pick field presets, install their packs
    pytacheck modules                                # list built-in modules
    pytacheck modules --all                          # ... and every active pack's (pack::name)
    pytacheck presets                                # list presets; `presets REF --as-r` for R
    pytacheck run paper.json                         # the configured preset (or metacheck's default)
    pytacheck run paper.json -m all_p_values -m marginal
    pytacheck run paper.json --preset psych -a power.seed=1 --record run.json
    pytacheck run paper.pdf -m marginal --json       # PDFs need metacheck[bibr]
    pytacheck report paper.json -o report.html
    pytacheck package my_data_folder                 # check a data package (a folder or a zip), no paper
    pytacheck package my_data.zip -o package.html    # ... and write the report
    pytacheck rerun run.json paper.json              # replay a run record
    pytacheck pack search trial --field medicine     # browse the store
    pytacheck pack install clinical_trials           # shows a consent card first
    pytacheck pack new mypack && pytacheck pack check mypack
    pytacheck store build . --check                  # store CI
    pytacheck read paper.pdf -o paper.json           # extract with bibr, save JSON
    pytacheck serve --port 8000                      # REST API (metacheck[api])
    pytacheck serve --port 8001 --engine r           # ... checks by R metacheck (metacheck[r])
    pytacheck site                                   # the demo website and its /api (metacheck[api])
    pytacheck r-engine                               # can R metacheck run here? which versions?
    pytacheck app                                    # the local app in your browser (metacheck[app])
    pytacheck version

Selection flags (run, report, package): ``-m`` modules (in order), ``--preset``,
``-a MOD.KEY=VALUE`` (one module) or ``-a KEY=VALUE`` (every selected module
that accepts KEY), ``--offline`` (skip network/LLM modules). See docs/MODULES.md.
"""

from __future__ import annotations

import argparse
import inspect
import sys
import warnings
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _parse_value(text: str) -> Any:
    import orjson

    try:
        return orjson.loads(text)
    except orjson.JSONDecodeError:
        return text


def _module_args(pairs: Sequence[str]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """``-a`` values: ``({module: {key: value}}, {key: value for bare keys})``."""
    per: dict[str, dict[str, Any]] = {}
    bare: dict[str, Any] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep:
            raise SystemExit(f"--arg expects [MODULE.]KEY=VALUE, got {pair!r}")
        key = key.strip()
        mod, dot, name = key.rpartition(".")
        if not name.isidentifier():
            raise SystemExit(f"--arg {pair!r}: {name!r} is not an argument name")
        if dot and mod:
            per.setdefault(mod, {})[name] = _parse_value(value)
        else:
            bare[name] = _parse_value(value)
    return per, bare


def _params(ref: Any) -> list[inspect.Parameter] | None:
    """A module's parameters after the paper, or ``None`` when it cannot be loaded."""
    from metacheck.module import ModuleError, module_find

    try:
        return list(inspect.signature(module_find(ref).func).parameters.values())[1:]
    except (ModuleError, TypeError, ValueError):
        return None


def _accepts(ref: Any, key: str) -> bool:
    params = _params(ref)
    if params is None:
        return False
    return any(p.name == key or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


class _Failure(Exception):
    """A command failed for a reason worth one line (``main`` prints it, exit 1)."""


def _read(
    paths: Sequence[str],
    *,
    bibr_options: dict[str, Any] | None = None,
    show_progress: bool = True,
) -> Any:
    from metacheck.io.bibr import CliBibrProgress
    from metacheck.io.read import SOURCE_EXTENSIONS, read

    opts = dict(bibr_options or {})
    if (
        show_progress
        and "progress" not in opts
        and sys.stderr.isatty()
        and any(Path(p).suffix.lower() in SOURCE_EXTENSIONS for p in paths)
    ):
        opts["progress"] = CliBibrProgress()
    try:
        return read(paths[0] if len(paths) == 1 else list(paths), bibr_options=opts or None)
    except (OSError, ValueError) as exc:
        raise _Failure(f"Cannot read {', '.join(paths)}: {exc}") from exc


def _err(message: str) -> int:
    from metacheck.packs.ui import console

    console().print(f"[red]error:[/] {message}", markup=True, highlight=False)
    return 1


def _escape(text: Any) -> str:
    from rich.markup import escape

    return escape("" if text is None else str(text))


def _print_table(df: Any, columns: Sequence[str], *, title: str | None = None) -> None:
    """A table on stdout: rich in a terminal, plain aligned text (never truncated) otherwise."""
    import pandas as pd

    def cell(value: Any) -> str:
        if value is None or value is pd.NA or (isinstance(value, float) and value != value):
            return ""
        return str(value)

    rows = [[cell(row.get(c)) for c in columns] for _, row in df.iterrows()]
    if not sys.stdout.isatty():
        widths = [max([len(c), *(len(r[i]) for r in rows)]) for i, c in enumerate(columns)]
        lines = [title] if title else []
        lines.extend(
            "  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)).rstrip()
            for r in [list(columns), *rows]
        )
        print("\n".join(lines))
        return
    from rich.console import Console
    from rich.table import Table

    table = Table(title=title, title_justify="left", show_edge=False, pad_edge=False)
    for col in columns:
        table.add_column(col, overflow="fold")
    for r in rows:
        table.add_row(*(_escape(v) for v in r))
    Console().print(table)


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def _selection(ns: argparse.Namespace) -> Any:
    """The modules to run for ``run`` / ``report`` (config presets apply here)."""
    from metacheck.presets import select

    per, bare = _module_args(ns.arg or [])
    sel = select(
        modules=ns.module or None,
        preset=ns.preset,
        args=per,
        use_config=True,
        offline=True if ns.offline else None,
    )
    _check_module_args(sel, per)
    return _apply_bare_args(sel, per, bare)


def _apply_bare_args(sel: Any, per: dict[str, dict[str, Any]], bare: dict[str, Any]) -> Any:
    """Give each bare ``-a KEY=VALUE`` to every selected module that accepts KEY."""
    from metacheck.presets import _entry_args

    for key, value in bare.items():
        hits = [i for i, (ref, _) in enumerate(sel) if _accepts(ref, key)]
        if not hits:
            raise SystemExit(f"-a {key}=...: none of the selected modules accepts '{key}'")
        for i in hits:
            ref, a = sel[i]
            if key not in _entry_args(ref, per):  # MODULE.KEY beats a bare KEY
                sel[i] = (ref, {**a, key: value})
    return sel


def _check_module_args(sel: Any, per: dict[str, dict[str, Any]]) -> None:
    """``-a MOD.KEY=...`` must name a selected module and one of its arguments."""
    from metacheck.presets import _qualified, label

    dropped = {label(d) for d in sel.dropped}
    for mod, keys in per.items():
        hits = [
            ref
            for ref, _ in sel
            if mod in {label(ref), ref if isinstance(ref, str) else None}
            or (isinstance(ref, str) and _qualified(ref) == mod)
        ]
        if not hits:
            if label(mod) in dropped:
                continue  # left out by --offline
            names = ", ".join(label(ref) for ref, _ in sel) or "none"
            raise SystemExit(
                f"-a {mod}.{next(iter(keys))}=...: '{mod}' is not among the selected modules "
                f"({names})"
            )
        for key in keys:
            params = [_params(ref) for ref in hits]
            known = [p for p in params if p is not None]
            if known and not any(
                q.name == key or q.kind is inspect.Parameter.VAR_KEYWORD for ps in known for q in ps
            ):
                takes = ", ".join(q.name for q in known[0]) or "no arguments"
                raise SystemExit(
                    f"-a {mod}.{key}=...: the module '{label(mod)}' has no argument '{key}' "
                    f"(it takes: {takes})"
                )


def _announce(sel: Any) -> None:
    from metacheck.packs.ui import console

    con = console()
    if sel.preset:
        con.print(f"[dim]Preset: {_escape(sel.preset)} (from {_escape(sel.source)})[/]")
    if sel.dropped:
        con.print(f"[dim]Offline: skipped {_escape(', '.join(map(str, sel.dropped)))}[/]")


def _failed(o: Any) -> bool:
    """Whether an output is a module that failed to run (not a module's own verdict)."""
    if o.run_provenance is None:  # a report's failed module has no provenance
        return bool(o.traffic_light == "fail" and o.summary_text == "This module failed to run")
    return bool(o.run_provenance.get("status") == "fail")


def _error_text(o: Any) -> str:
    """Why a module failed, in one line (with a note for metacheck modules not ported yet)."""
    from metacheck.module import _builtin_names
    from metacheck.presets import _declared_builtin

    text = str(o.report or (o.run_provenance or {}).get("error") or "").strip()
    first = text.splitlines()[0] if text else "unknown error"
    unported = o.module in _declared_builtin() and o.module not in _builtin_names()
    if unported and first.startswith("There were no modules that matched"):
        return f"metacheck's '{o.module}' is not ported to pytacheck yet"
    return first


def _has_checklist(o: Any) -> bool:
    """Whether a module returned a checklist (a table of items with a status)."""
    return hasattr(getattr(o, "extras", {}).get("checklist"), "to_dict")


def _records(df: Any) -> list[dict[str, Any]]:
    return list(df.to_dict(orient="records"))


def _print_outputs(outputs: Sequence[Any], as_json: bool, *, summary: bool = True) -> None:
    import orjson

    if as_json:
        payload = [
            {
                "module": o.module,
                "title": o.title,
                "traffic_light": o.traffic_light,
                "summary_text": o.summary_text,
                "table": (
                    o.table.to_dict(orient="records") if hasattr(o.table, "to_dict") else o.table
                ),
                **({"checklist": _records(o.extras["checklist"])} if _has_checklist(o) else {}),
                **({"error": _error_text(o)} if _failed(o) else {}),
            }
            for o in outputs
        ]
        sys.stdout.buffer.write(
            orjson.dumps(
                payload, option=orjson.OPT_INDENT_2 | orjson.OPT_SERIALIZE_NUMPY, default=str
            )
        )
        sys.stdout.write("\n")
        sys.stdout.flush()
        return
    from rich.console import Console

    console = Console()
    colours = {"red": "red", "yellow": "yellow", "green": "green", "fail": "magenta"}
    for o in outputs:
        colour = colours.get(o.traffic_light, "cyan")
        pack = (o.run_provenance or {}).get("pack")
        tag = f" [dim]\\[{_escape(pack)}][/]" if pack and pack != "metacheck" else ""
        console.print(f"[{colour}]●[/] [bold]{_escape(o.title)}[/]{tag}: {_escape(o.summary_text)}")
        if _failed(o):
            console.print(f"  [magenta]error:[/] {_escape(_error_text(o))}")
    if summary and outputs and outputs[-1].summary_table is not None:
        console.print(outputs[-1].summary_table.to_string(index=False))


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _metrics(validation: Any) -> str:
    from metacheck.packs.manifest import validation_metrics

    v = validation_metrics(validation)
    parts = []
    if "papers" in v:
        parts.append(f"{v['papers']} papers")
    if "ppv" in v:
        parts.append(f"PPV {v['ppv']}")
    if "sensitivity" in v:
        parts.append(f"sensitivity {v['sensitivity']}")
    return ", ".join(parts)


def cmd_modules(ns: argparse.Namespace) -> int:
    from metacheck.module import format_module_list, module_find, module_help, module_list

    if ns.name:
        print(module_help(ns.name))
        spec = module_find(ns.name)
        if spec.pack and spec.pack != "metacheck":
            print(f"\nPack: {spec.pack}")
        if spec.validation:
            print(f"Validation: {_metrics(spec.validation)}")
        return 0
    if not (ns.pack or ns.all):
        print(format_module_list(module_list()))
        return 0
    df = module_list(pack=ns.pack or "*")
    names, descriptions = [], []
    for name, pack, desc in zip(df["name"], df["pack"], df["description"], strict=True):
        qualified = name if pack == "metacheck" else f"{pack}::{name}"
        metrics = ""
        if pack != "metacheck":
            metrics = _metrics(module_find(qualified).validation)
        names.append(qualified)
        descriptions.append(f"{desc} ({metrics})" if metrics else desc)
    df = df.assign(name=names, description=descriptions)
    print(format_module_list(df))
    return 0


def cmd_presets(ns: argparse.Namespace) -> int:
    import orjson

    from metacheck.presets import lookup, preset, preset_as_r, preset_list

    refs = list(ns.ref or [])
    if refs and refs[0] == "show":
        refs = refs[1:]
    if not refs:
        _print_table(preset_list(), ["ref", "n_modules", "description", "defined_in"])
        return 0
    ref = refs[0]
    if ns.as_r:
        print(preset_as_r(ref))
        return 0
    entries = preset(ref)
    p = lookup(ref)
    print(f"{p.ref}: {p.description}" if p.description else p.ref)
    print(f"defined in {p.defined_in}\n")
    for i, (mod, args) in enumerate(entries, 1):
        extra = f"  {orjson.dumps(args, default=str).decode()}" if args else ""
        print(f"{i:>3}. {mod}{extra}")
    return 0


def _parse_parallel(value: str | None) -> bool | int | str | None:
    if value is None:
        return None
    low = value.strip().lower()
    if low == "auto":
        return "auto"
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off", "0"):
        return False
    try:
        n = int(low)
    except ValueError as exc:
        raise SystemExit(
            f"--parallel expects 'auto', 'on', 'off', or a positive integer, got {value!r}"
        ) from exc
    if n < 1:
        raise SystemExit(f"--parallel expects a positive integer, got {value!r}")
    return n


def cmd_run(ns: argparse.Namespace) -> int:
    from metacheck.module import run_session, use
    from metacheck.packs.ui import console
    from metacheck.provenance import run_modules

    papers = _read(ns.papers)
    sel = _selection(ns)
    _announce(sel)
    parallel = (
        False if getattr(ns, "serial", False) else _parse_parallel(getattr(ns, "parallel", None))
    )
    with use(offline=True if sel.offline else None), run_session():
        chain = run_modules(papers, sel, parallel=parallel)
    if ns.record and chain.run_record is not None:
        path = chain.run_record.write(ns.record)
        console().print(f"[dim]Run record: {_escape(path)}[/]")
    _print_outputs(list(chain), ns.json)
    return _exit_status(chain)


def _exit_status(outputs: Sequence[Any]) -> int:
    """1 when a module failed to run (after printing every result), else 0."""
    from metacheck.packs.ui import console

    failed = [o.module for o in outputs if _failed(o)]
    if not failed:
        return 0
    console().print(f"[red]{len(failed)} module(s) failed to run:[/] {_escape(', '.join(failed))}")
    return 1


def cmd_report(ns: argparse.Namespace) -> int:
    try:
        from metacheck.report import report as report_mod

        report = report_mod.report  # the port may not be complete
    except (ImportError, AttributeError):
        print(
            "report rendering is not available in this build (metacheck.report.report.report "
            "is missing)",
            file=sys.stderr,
        )
        return 2
    from metacheck.module import run_session, use
    from metacheck.packs.ui import console
    from metacheck.presets import label
    from metacheck.provenance import RunRecord

    papers = _read(ns.papers)
    sel = _selection(ns)
    _announce(sel)
    modules = [ref for ref, _ in sel]
    args = {(ref if isinstance(ref, str) else label(ref)): a for ref, a in sel if a}
    parallel = (
        False if getattr(ns, "serial", False) else _parse_parallel(getattr(ns, "parallel", None))
    )
    kwargs: dict[str, Any] = {
        "output_file": ns.output,
        "output_format": ns.format,
        "report_type": ns.report_type,
    }
    if parallel is not None:
        kwargs["parallel"] = parallel
    with use(offline=True if sel.offline else None), run_session():
        result = report(papers, modules=modules, args=args or None, **kwargs)
    if ns.record:
        outputs: Any = result
        if not hasattr(result, "paper"):  # a ReportList: record the first report
            outputs = next((r for r in result.values() if r is not None), {})
        # the report is sorted by section: record the order the modules ran in
        ordered = list(outputs.values()) if hasattr(outputs, "values") else list(outputs)
        by_label = {o.module: o for o in ordered}
        ordered = [by_label.pop(label(ref)) for ref, _ in sel if label(ref) in by_label]
        ordered += list(by_label.values())
        path = RunRecord.build(ordered, selection=sel, papers=papers).write(ns.record)
        console().print(f"[dim]Run record: {_escape(path)}[/]")
    print(result)
    return 0


def cmd_package(ns: argparse.Namespace) -> int:
    import pandas as pd

    from metacheck.datapackage import PackageError, check_package, package_selection, report_package
    from metacheck.module import ModuleFileError, check_files_directory
    from metacheck.packs.ui import console

    per, bare = _module_args(ns.arg or [])
    sel = package_selection(
        modules=ns.module or None,
        preset=ns.preset,
        args=per,
        offline=True if ns.offline else None,
    )
    _check_module_args(sel, per)
    if ns.abstract_lookup or ns.paper_doi:
        if not any(_accepts(ref, "abstract_lookup") for ref, _ in sel):
            _err(
                "--abstract-lookup and --paper-doi need the package_docs check, which is not selected"
            )
            return 2
        # the flags are bare -a arguments; MODULE.KEY=... in -a still wins
        bare.setdefault("abstract_lookup", True)
        if ns.paper_doi:
            bare.setdefault("paper_doi", ns.paper_doi)
    sel = _apply_bare_args(sel, per, bare)
    _announce(sel)
    if not sel:
        _err("No modules to run (--offline leaves out the modules that need the network or an LLM)")
        return 2
    files_dir = ns.files_dir
    if ns.force and not files_dir:
        _err("--force only goes with --files-dir (it replaces files already in that folder)")
        return 2
    # the package folder, if it is one, is never written to (an archive is only read)
    protect = [Path(ns.path).expanduser()] if Path(ns.path).expanduser().is_dir() else []
    if files_dir:
        try:  # refuse before anything runs
            check_files_directory(files_dir, protect=protect)
        except ModuleFileError as exc:
            _err(str(exc))
            return 2
    report_file = bool(ns.output or ns.format)
    try:
        if report_file:
            report = report_package(
                ns.path,
                ns.output,
                ns.format or "html",
                modules=sel,
                record=ns.record,
                report_type=ns.report_type,
            )
            outputs: list[Any] = list(report.values())
        else:
            outputs = list(check_package(ns.path, modules=sel, record=ns.record))
    except (PackageError, ValueError) as exc:  # a path that is not a package, or a bad -o
        _err(str(exc))
        return 2
    if ns.record:
        console().print(f"[dim]Run record: {_escape(ns.record)}[/]")
    if report_file:
        console().print(f"[dim]Report: {_escape(report.save_path)}[/]")
    _print_outputs(outputs, ns.json, summary=False)
    lists = [o.extras["checklist"] for o in outputs if _has_checklist(o)]
    if lists and not ns.json:
        checklist = pd.concat(lists, ignore_index=True)
        # a pack may group its items, in a "part" column
        columns = ["part"] if "part" in checklist.columns else []
        _print_table(
            checklist.fillna(""),
            [*columns, "item", "title", "status", "detail"],
            title="\nChecklist",
        )
    status = _exit_status(outputs)
    if files_dir:
        refused = _write_files(outputs, files_dir, ns.force, protect=protect)
        status = refused or status
    return status


def _write_files(
    outputs: Sequence[Any], directory: str, force: bool, *, protect: Sequence[Path]
) -> int:
    """Write the files that modules handed back into *directory*; 0, or 2 when that is refused."""
    from metacheck.module import ModuleFileError, module_files, write_module_files
    from metacheck.packs.ui import console

    files = module_files(outputs)
    if not files:
        console().print(
            f"[dim]No module handed back a file, so nothing was written to {_escape(directory)}.[/]"
        )
        return 0
    try:
        paths = write_module_files(files, directory, force=force, protect=protect)
    except ModuleFileError as exc:
        _err(str(exc))
        return 2
    for path in paths:
        console().print(f"[dim]File: {_escape(path)}[/]")
    return 0


def cmd_rerun(ns: argparse.Namespace) -> int:
    from metacheck.packs.ui import console
    from metacheck.provenance import rerun

    papers = _read(ns.papers)
    chain = rerun(
        ns.record_file, papers, install=ns.install, allow_modified=ns.allow_modified, yes=ns.yes
    )
    if ns.record and chain.run_record is not None:
        path = chain.run_record.write(ns.record)
        console().print(f"[dim]Run record: {_escape(path)}[/]")
    _print_outputs(list(chain), ns.json)
    return _exit_status(chain)


def cmd_read(ns: argparse.Namespace) -> int:
    from metacheck.papers.io import paper_write
    from metacheck.papers.model import PaperList

    bibr_opts: dict[str, Any] = {}
    if getattr(ns, "include_region_meta", False):
        bibr_opts["include_region_meta"] = True
    papers = _read(ns.papers, bibr_options=bibr_opts or None)
    out = Path(ns.output) if ns.output else Path(".")
    fmt = getattr(ns, "format", None)
    is_existing_dir = out.is_dir()
    ext = "" if is_existing_dir else out.suffix.lower()

    if fmt == "json" and ext == ".bibr":
        return _err("--format json conflicts with a .bibr output file path")
    if fmt == "bibr" and ext == ".json":
        return _err("--format bibr conflicts with a .json output file path")

    resolved_fmt = fmt or ("bibr" if ext == ".bibr" else "json")
    if resolved_fmt == "bibr":
        if ext == ".bibr":
            written = paper_write(papers, out.name, out.parent, format="bibr")
            print(written)
            return 0
        if isinstance(papers, PaperList):
            paths = paper_write(papers, save_path=out, format="bibr")
            print("\n".join(str(p) for p in paths))  # type: ignore[union-attr]
        else:
            print(paper_write(papers, None, out, format="bibr"))
        return 0

    if isinstance(papers, PaperList):
        paths = paper_write(papers, save_path=out, format="json")
        print("\n".join(str(p) for p in paths))  # type: ignore[union-attr]
    else:
        target_dir = out.parent if ext == ".json" else out
        name = out.stem if ext == ".json" else None
        print(paper_write(papers, name, target_dir, format="json"))
    return 0


def cmd_refs(ns: argparse.Namespace) -> int:
    from metacheck.papers.citations import export_references

    papers = _read(ns.papers, show_progress=ns.output is not None)
    text = export_references(
        papers,
        fmt=ns.format,
        path=ns.output,
        prefer=ns.prefer,
    )
    if ns.output:
        print(ns.output)
    else:
        sys.stdout.write(text)
    return 0


def cmd_serve(ns: argparse.Namespace) -> int:
    try:
        import uvicorn
    except ImportError:
        print('The API needs the api extra: pip install "metacheck[api]"', file=sys.stderr)
        return 2
    import os

    from metacheck._env import env_name
    from metacheck.api.app import (
        API_KEY_ENV,
        ApiConfigError,
        api_key,
        default_engine,
        is_loopback,
        llm_settings,
    )

    if ns.engine:
        # the app is built by uvicorn from a factory: the engine reaches it through the variable
        os.environ[env_name("API_ENGINE")] = ns.engine
    try:
        key = api_key()
        default_engine()
        llm_settings()
    except ApiConfigError as exc:
        raise _Failure(str(exc)) from exc
    if key is None and not is_loopback(ns.host):
        if not ns.behind_authenticating_proxy:
            raise _Failure(
                f"Refusing to serve on {ns.host} without an API key: anyone who can reach the "
                f"port could run checks. Set {API_KEY_ENV} to a random string of 32 or more "
                "characters, or serve on 127.0.0.1. If something in front of this server "
                "already authenticates every request, pass --behind-authenticating-proxy."
            )
        warnings.warn(
            f"serving on {ns.host} without an API key; "
            "every request must be authenticated in front of this server.",
            stacklevel=2,
        )
    uvicorn.run("metacheck.api.app:create_app", factory=True, host=ns.host, port=ns.port)
    return 0


def cmd_site(ns: argparse.Namespace) -> int:
    try:
        import uvicorn
    except ImportError:
        print('The site needs the api extra: pip install "metacheck[api]"', file=sys.stderr)
        return 2
    from metacheck.api.app import is_loopback
    from metacheck.web.app import create_app
    from metacheck.web.config import SiteConfig

    host = ns.host or ("0.0.0.0" if ns.public else "127.0.0.1")  # noqa: S104 - asked for with --public
    if not is_loopback(host) and not ns.public:
        raise _Failure(
            f"Refusing to serve the site on {host}: it has no sign-in, so anyone who can reach "
            "the port can run checks. Pass --public if that is what you want, or serve on "
            "127.0.0.1."
        )
    app = create_app(
        SiteConfig(run_code=ns.run_code, jobs_dir=Path(ns.jobs_dir) if ns.jobs_dir else None)
    )
    if ns.run_code and not app.state.run_code:
        print(
            "warning: --run-code was given, but Docker is not running, so repository code "
            "is not run.",
            file=sys.stderr,
        )
    print(f"Metacheck site: http://{host}:{ns.port}/  (stop it with Ctrl+C)")
    # a one-call route answers when its job ends, which can take 30 minutes: a server that stops
    # gives these calls 5 seconds, then ends their jobs with the others
    uvicorn.run(app, host=host, port=ns.port, timeout_graceful_shutdown=5)
    return 0


def cmd_r_engine(_: argparse.Namespace) -> int:
    from metacheck import rengine

    exe = rengine.rscript()
    print(f"Rscript: {exe or 'not found'}")
    try:
        found = rengine.info(exe)
    except rengine.REngineError as exc:
        print(f"The R engine cannot run: {exc}", file=sys.stderr)
        return 1
    print(f"R: {found.r_version}")
    print(f"metacheck (R): {found.metacheck_version}")
    print(f"metacheck commit: {found.metacheck_commit or 'unknown (no RemoteSha)'}")
    iso = rengine.isolation()
    print(f"isolated: {'as ' + ', '.join(iso.users) if iso.on else 'no'}")
    print(f"modules ({len(found.modules)}): {', '.join(found.modules)}")
    return 0


def cmd_app(ns: argparse.Namespace) -> int:
    from metacheck.app import main as app_main

    return app_main(ns.rest)


def cmd_validate(args: argparse.Namespace) -> int:
    import json

    from metacheck.val_runner import run_ground_truth

    per, bare = _module_args(args.arg or [])
    mod_args = {**bare, **per.get(args.module, {})}
    try:
        res = run_ground_truth(
            args.module,
            args.ground_truth,
            papers_dir=args.papers_dir,
            mode=args.mode,
            unit_key=args.unit_key,
            compare=args.compare,
            positive_col=args.positive_col,
            module_args=mod_args,
            gate=args.gate,
            min_ppv=args.min_ppv,
            min_sensitivity=args.min_sensitivity,
            tolerance=args.tolerance,
            source_name=args.source,
        )
    except (OSError, ValueError) as exc:
        raise _Failure(str(exc)) from exc

    payload = res.to_dict()
    if args.output:
        Path(args.output).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        m = res.metrics
        ppv = (
            f"{m['ppv']:.3f} [{m['ppv_ci95'][0]:.3f}, {m['ppv_ci95'][1]:.3f}]"
            if m["ppv"] is not None
            else "n/a"
        )
        sens = (
            f"{m['sensitivity']:.3f} [{m['sensitivity_ci95'][0]:.3f}, {m['sensitivity_ci95'][1]:.3f}]"
            if m["sensitivity"] is not None
            else "n/a"
        )
        print(
            f"{res.module}: papers={res.papers} unit={res.unit} "
            f"TP={m['tp']} FP={m['fp']} FN={m['fn']} TN={m['tn']} "
            f"PPV={ppv} sensitivity={sens}"
        )
        if res.gate is not None:
            if res.gate.passed:
                print("gate: PASS")
            else:
                for reason in res.gate.reasons:
                    print(f"gate: FAIL: {reason}", file=sys.stderr)
    if res.gate is not None and not res.gate.passed:
        return 1
    return 0


def cmd_version(_: argparse.Namespace) -> int:
    from metacheck._version import UPSTREAM, __version__
    from metacheck.io.bibr import bibr_version

    print(f"pytacheck {__version__}")
    pin = f"{UPSTREAM['branch']}@{UPSTREAM['commit'][:10]}"
    if UPSTREAM.get("pull_request"):
        pin += f" + #{UPSTREAM['pull_request']}"
    print(f"metacheck parity: {UPSTREAM['version']} ({pin})")
    print(f"bibr: {bibr_version() or 'not installed'}")
    return 0


# --- pack -------------------------------------------------------------------


def _scope(ns: argparse.Namespace) -> str:
    return "project" if getattr(ns, "project", False) else "user"


def _confirm(ns: argparse.Namespace, question: str) -> bool:
    from metacheck.packs import ui

    return bool(getattr(ns, "yes", False)) or ui.confirm(question)


def cmd_pack(ns: argparse.Namespace) -> int:
    import orjson

    from metacheck.packs import install as inst

    action = ns.pack_command
    if action == "list":
        _print_table(
            inst.pack_list(),
            ["name", "version", "kind", "trust", "rev", "store", "modules", "presets", "status"],
        )
        return 0
    if action == "search":
        from metacheck.packs.stores import store_search

        df = store_search(" ".join(ns.text or []), field=ns.field)
        if not len(df):
            print("No packs found.")
            return 0
        cols = ["name", "store", "version", "fields", "modules", "validation", "reviewed", "title"]
        _print_table(df, cols)
        for _, row in df[df["yanked"].notna()].iterrows():
            print(f"{row['name']} is yanked: {row['yanked']}")
        return 0
    if action == "install":
        result = inst.pack_install(ns.ref, scope=_scope(ns), yes=ns.yes)
        if isinstance(result, list):
            for p in result:
                print(f"{p.name} {p.version or ''} ({(p.rev or p.tree_sha256 or '')[:12]})")
        return 0
    if action == "remove":
        from metacheck.config import config_path

        if not _confirm(ns, f"Remove the pack '{ns.name}' from {config_path(_scope(ns))}?"):
            return _err("cancelled")
        inst.pack_remove(ns.name, scope=_scope(ns))
        return 0
    if action == "update":
        rows = inst.pack_update(ns.name, yes=ns.yes)
        for r in rows:
            if r.get("status") in ("cancelled", "error"):
                change = str(r["status"])
            elif r["updated"]:
                change = f"{str(r['from'])[:12]} -> {str(r['to'])[:12]}"
            else:
                change = "unchanged"
            print(f"{r['name']}: {change}")
        return 1 if any(r.get("status") in ("cancelled", "error") for r in rows) else 0
    if action == "show":
        info = inst.pack_show(ns.name)
        if ns.json:
            sys.stdout.buffer.write(orjson.dumps(info, option=orjson.OPT_INDENT_2, default=str))
            sys.stdout.write("\n")
            return 0
        _print_show(info)
        return 0
    if action == "new":
        from metacheck.packs.scaffold import pack_new

        root = pack_new(ns.name, ns.path)
        shown = root.as_posix()
        if not root.is_absolute() and not shown.startswith(("./", "../")):
            shown = f"./{shown}"  # a bare name would be read as a store pack
        print(f"Created {root}")
        print(
            f"Next: edit it, then `pytacheck pack check {shown}` and "
            f"`pytacheck pack install {shown}`"
        )
        return 0
    if action == "check":
        from metacheck.packs.check import pack_check

        if ns.dir.endswith(".json") and Path(ns.dir).is_file():
            from metacheck.packs.build import check_entry_file

            issues = check_entry_file(ns.dir)  # a store's packs/<name>.json: fetch, then check
        else:
            issues = pack_check(ns.dir)
        errors = [i for i in issues if i.level == "error"]
        if ns.json:
            payload = {"ok": not errors, "issues": [i.to_dict() for i in issues]}
            sys.stdout.buffer.write(orjson.dumps(payload, option=orjson.OPT_INDENT_2))
            sys.stdout.write("\n")
        else:
            for i in issues:
                print(i)
            warnings_n = len(issues) - len(errors)
            print(f"{len(errors)} error(s), {warnings_n} warning(s)")
        return 1 if errors else 0
    raise AssertionError(action)  # pragma: no cover


def _print_show(info: dict[str, Any]) -> None:
    lines = [f"{info.get('name')} {info.get('version') or ''}".strip()]
    if info.get("title"):
        lines.append(str(info["title"]))
    if info.get("description"):
        lines.append(str(info["description"]))
    lines.append("")
    keys = ("installed", "kind", "trust", "store", "reviewed", "yanked", "rev", "tree_sha256",
            "root", "defined_in", "license", "homepage")  # fmt: skip
    lines.extend(f"{k}: {info[k]}" for k in keys if info.get(k) not in (None, "", [], {}))
    if info.get("source"):
        from metacheck.packs.fetch import describe_source

        lines.append(f"source: {describe_source(info['source'])}")
    lists = ("fields", "keywords", "dependencies")
    lines.extend(f"{k}: {', '.join(map(str, info[k]))}" for k in lists if info.get(k))
    if info.get("requires"):
        lines.append("requires: " + ", ".join(f"{k} {v}" for k, v in info["requires"].items()))
    if info.get("pip"):
        lines.append(f"missing dependencies: {info['pip']}")
    if info.get("modified"):
        lines.append(f"MODIFIED after install: {', '.join(info['modified'])}")
    mods = info.get("modules") or []
    if mods:
        lines.append("\nmodules:")
        for m in mods:
            metrics = _metrics(m.get("validation"))
            caps = f" [requires {', '.join(m['requires'])}]" if m.get("requires") else ""
            extra = f" ({metrics})" if metrics else ""
            lines.append(f"* {m['name']}: {m.get('title') or ''}{caps}{extra}")
    presets = info.get("presets") or {}
    if presets:
        lines.append("\npresets:")
        lines.extend(f"* {info['name']}::{k}: {v}" for k, v in presets.items())
    print("\n".join(lines))


# --- store ------------------------------------------------------------------


def cmd_store(ns: argparse.Namespace) -> int:
    from metacheck.packs import stores

    action = ns.store_command
    if action == "list":
        _print_table(stores.store_list(), ["name", "url", "packs", "updated", "defined_in"])
        return 0
    if action == "add":
        from metacheck.config import config_path

        # refuse URLs with credentials before the prompt shows them
        url = stores.check_store_url(ns.url)
        if not _confirm(ns, f"Add the store '{ns.name}' ({url}) to {config_path()}?"):
            return _err("cancelled")
        path = stores.store_add(ns.name, ns.url)
        print(f"Added the store '{ns.name}' to {path}")
        return 0
    if action == "remove":
        from metacheck.config import config_path

        if not _confirm(ns, f"Remove the store '{ns.name}' from {config_path()}?"):
            return _err("cancelled")
        path = stores.store_remove(ns.name)
        print(f"Removed the store '{ns.name}' ({path})")
        return 0
    if action == "update":
        df = stores.store_update(ns.name)
        _print_table(df, ["name", "packs", "status", "url"])
        return 0 if (df["status"] == "ok").all() or ns.name is None else 1
    if action == "build":
        from metacheck.packs.build import store_build

        index, issues = store_build(ns.dir, check=ns.check, repo=ns.repo)
        for i in issues:
            print(i)
        errors = [i for i in issues if i.level == "error"]
        n = len(index.get("packs", []))
        if errors:
            print(f"{len(errors)} error(s): index.json was not written" if not ns.check else
                  f"{len(errors)} error(s)")  # fmt: skip
            return 1
        print(f"{n} pack(s) OK" if ns.check else f"Wrote {Path(ns.dir) / 'index.json'} ({n} packs)")
        return 0
    raise AssertionError(action)  # pragma: no cover


# --- init -------------------------------------------------------------------


def _hide_cached_index_warning() -> None:
    """Hide only "store unreachable, using its cached index" (init offers what is cached)."""
    import warnings

    warnings.filterwarnings("ignore", message=r"The store '.*' is unreachable")


def _init_choices(fields: list[str]) -> list[tuple[str, str]]:
    """``(preset ref, description)`` offered by ``init`` for the chosen fields."""
    import warnings

    from metacheck.packs.registry import builtin_pack
    from metacheck.packs.stores import store_indexes

    choices = [
        (f"metacheck::{k}", v.get("description", "")) for k, v in builtin_pack().presets.items()
    ]
    with warnings.catch_warnings():
        _hide_cached_index_warning()
        indexes, _ = store_indexes()
    wanted = set(fields)
    for index in indexes.values():
        for entry in index.get("packs", []):
            if entry.get("yanked"):
                continue
            if wanted and not wanted & set(entry.get("fields") or []):
                continue
            presets = entry.get("presets") or {}
            for name, desc in presets.items():
                if name in wanted or not {n for n in presets if n in wanted}:
                    choices.append((f"{entry['name']}::{name}", str(desc)))
    return list(dict.fromkeys(choices))


def _init_interactive(ns: argparse.Namespace) -> tuple[list[str], str]:
    import warnings

    from metacheck.packs import ui
    from metacheck.packs.manifest import FIELDS
    from metacheck.packs.stores import store_indexes

    con = ui.console()
    with warnings.catch_warnings():
        _hide_cached_index_warning()
        indexes, problems = store_indexes()
    for name, problem in problems.items():
        con.print(f"[yellow]The store '{_escape(name)}' is unavailable:[/] {_escape(problem)}")
    if not indexes:
        con.print("[yellow]Only the built-in presets can be offered.[/]")
    fields = list(dict.fromkeys(f for idx in indexes.values() for f in idx.get("fields", [])))
    fields = fields or list(FIELDS)
    con.print("\n[bold]Which fields do you work in?[/]")
    for i, f in enumerate(fields, 1):
        con.print(f"  {i:>2}. {f}")
    picked = _pick(ui.ask("Numbers, comma-separated", default="1"), fields)
    choices = _init_choices(picked)
    con.print("\n[bold]Which presets should pytacheck run by default?[/]")
    for i, (ref, desc) in enumerate(choices, 1):
        con.print(f"  {i:>2}. {_escape(ref)}  [dim]{_escape(desc)}[/]")
    refs = _pick(ui.ask("Numbers, comma-separated", default="1"), [r for r, _ in choices])
    scope = _scope(ns)
    if not ns.project:
        answer = ui.ask(
            "Save to the (u)ser config or this (p)roject's metacheck.json?", default="u"
        )
        scope = "project" if answer.strip().lower().startswith("p") else "user"
    return refs, scope


def _pick(answer: str, options: list[str]) -> list[str]:
    out = []
    for part in answer.replace(" ", ",").split(","):
        if part.strip().isdigit() and 1 <= int(part) <= len(options):
            out.append(options[int(part) - 1])
        elif part.strip() in options:
            out.append(part.strip())
    return list(dict.fromkeys(out)) or options[:1]


def _preset_pack(ref: str) -> str | None:
    """The pack a preset ref needs installed (``None`` for built-in and config presets)."""
    from metacheck.config import load_config
    from metacheck.packs.registry import builtin_pack

    pack, sep, _ = ref.partition("::")
    if sep:
        return None if pack == "metacheck" else pack
    if ref in load_config().presets or ref in builtin_pack().presets:
        return None
    return ref


def _pin_in_project(pack: str, *, yes: bool) -> None:
    """Pin *pack* in the project config: the user's pin if it has one, else from a store."""
    from metacheck.config import load_config, update_config
    from metacheck.packs.install import pack_install

    config = load_config()
    pin = config.packs.get(pack)
    scope, _where = config.source(f"packs.{pack}") or ("", "")
    if scope == "project":
        return
    if isinstance(pin, dict) and "path" not in pin and pin.get("source"):

        def edit(cfg: dict[str, Any]) -> None:
            packs = cfg.get("packs")
            if not isinstance(packs, dict):
                packs = cfg["packs"] = {}
            packs[pack] = dict(pin)

        update_config("project", edit)  # the same commit and hash as the user's pin
        return
    pack_install(pack, scope="project", yes=yes)


def cmd_init(ns: argparse.Namespace) -> int:
    from metacheck.config import config_path, update_config
    from metacheck.packs import ui
    from metacheck.packs.install import pack_install
    from metacheck.packs.registry import active_packs
    from metacheck.presets import expand

    scope = _scope(ns)
    refs = list(ns.preset or [])
    if not refs:
        if ui.interactive():
            refs, scope = _init_interactive(ns)
        elif ns.yes:
            refs = ["metacheck::default"]
        else:
            return _err(
                "pytacheck init needs --preset REF (and --yes) when it cannot ask; "
                "see `pytacheck presets` and `pytacheck pack search`"
            )
    for ref in refs:
        pack = _preset_pack(ref)
        if pack is None:
            continue
        if scope == "project":
            # the project file is the team's lock file: pin every pack it needs there,
            # even one already installed for this user (an intact install is only re-pinned)
            _pin_in_project(pack, yes=ns.yes)
        elif pack not in active_packs():
            pack_install(pack, scope=scope, yes=ns.yes)
    count = {}
    for ref in refs:
        count[ref] = len(expand(ref))
    if len(refs) == 1:
        chosen = refs[0]
        combined = None
    else:
        chosen = "mine"
        combined = {"description": "Chosen with pytacheck init", "extends": refs}
    target = config_path(scope)
    if not _confirm(ns, f"Use the preset '{chosen}' by default (write {target})?"):
        return _err("cancelled; nothing was written")

    def edit(cfg: dict[str, Any]) -> None:
        cfg["preset"] = chosen
        if combined is not None:
            presets = cfg.get("presets")
            if not isinstance(presets, dict):
                presets = cfg["presets"] = {}
            presets[chosen] = combined

    path = update_config(scope, edit)
    total = len(expand(chosen))
    print(
        f"Saved to {path}: `pytacheck run PAPER` now runs the preset '{chosen}' ({total} modules)"
    )
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


_REPORT_TYPES = ("full", "brief", "simple", "simple_brief", "checklist")


def _report_type_flag(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "-t",
        "--report-type",
        default=None,
        type=str.lower,
        choices=_REPORT_TYPES,
        help="checklist (the default): every check sorted by its result (to fix, to check, "
        "...), as a static page; full: a section for every module, as an interactive page; "
        "simple: the same as a static page with no script, safe to send by email; brief: only "
        "what needs attention, as a to-do list; simple_brief: the brief report as a static page",
    )


def _selection_flags(p: argparse.ArgumentParser, *, module_help: str) -> None:
    p.add_argument("-m", "--module", action="append", help=module_help)
    p.add_argument("--preset", default=None, help="a preset (see `pytacheck presets`)")
    p.add_argument(
        "-a",
        "--arg",
        action="append",
        help="[MODULE.]KEY=VALUE (JSON values allowed); a bare KEY goes to every module "
        "that accepts it",
    )
    p.add_argument("--offline", action="store_true", help="skip modules needing network or LLMs")
    p.add_argument("--record", default=None, metavar="FILE", help="write a run record (JSON)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pytacheck",
        description="Check research outputs for best practices.",
        epilog=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="choose default presets (and install their packs)")
    p.add_argument("--preset", action="append", help="preset ref (repeatable); skips questions")
    p.add_argument(
        "--project",
        action="store_true",
        help="write ./metacheck.json (or the pytacheck.json already there)",
    )
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("modules", help="list modules or show help for one")
    p.add_argument("name", nargs="?")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--pack", default=None, help="list one active pack's modules")
    group.add_argument("--all", action="store_true", help="list every active pack's modules")
    p.set_defaults(func=cmd_modules)

    p = sub.add_parser("presets", help="list presets or expand one")
    p.add_argument("ref", nargs="*", help="a preset ref (e.g. metacheck::default)")
    p.add_argument("--as-r", action="store_true", help="print the equivalent metacheck call")
    p.set_defaults(func=cmd_presets)

    p = sub.add_parser("run", help="run modules on papers")
    p.add_argument(
        "papers", nargs="+", help="bibr JSON, Grobid XML, PDF/DOCX (with bibr), or a directory"
    )
    _selection_flags(p, module_help="module name, pack::name or path (repeatable)")
    p.add_argument(
        "--parallel",
        default=None,
        metavar="MODE",
        help="concurrent module execution: auto (default), on, off, or worker count (e.g. 6)",
    )
    p.add_argument("--serial", action="store_true", help="disable concurrent module execution")
    p.add_argument("--json", action="store_true", help="print results as JSON")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("report", help="write a report for papers")
    p.add_argument("papers", nargs="+")
    _selection_flags(p, module_help="module (repeatable)")
    p.add_argument(
        "--parallel",
        default=None,
        metavar="MODE",
        help="concurrent module execution: auto (default), on, off, or worker count (e.g. 6)",
    )
    p.add_argument("--serial", action="store_true", help="disable concurrent module execution")
    p.add_argument("-o", "--output", default=None)
    p.add_argument("-f", "--format", default="html", choices=["html", "qmd", "md"])
    _report_type_flag(p)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser(
        "package",
        help="check a data package (a folder, an archive or a repository link), no paper needed",
        description=(
            "Check a data package: the folder (or zip or tar archive, or the link of a public "
            "repository on GitHub, GitLab, OSF or Zenodo) of data, code and documentation "
            "that comes with a paper. The checks run on this machine; an archive is "
            "extracted to a temporary folder and removed afterwards, and a link is "
            "downloaded to one first (nothing is sent but the request for it). The other "
            "exception is --abstract-lookup, which you have to ask for: it fetches the "
            "paper's abstract by its DOI, and sends nothing but the DOI. Without -o the "
            "results are printed; with -o (or -f) a report is written."
        ),
    )
    p.add_argument(
        "path",
        metavar="PATH",
        help="the package's folder, a zip or tar archive, or the link of a public repository "
        "(for example https://github.com/owner/repo or https://zenodo.org/records/1234567)",
    )
    _selection_flags(
        p,
        module_help="module name, pack::name or path (repeatable); "
        "default: the datapackage::default preset",
    )
    p.add_argument("--json", action="store_true", help="print results as JSON")
    p.add_argument("-o", "--output", default=None, help="write a report to this file")
    p.add_argument(
        "-f",
        "--format",
        default=None,
        choices=["html", "qmd", "md"],
        help="the report's format (default html); without -o the file is <name>_report.<format>",
    )
    _report_type_flag(p)
    p.add_argument(
        "--files-dir",
        default=None,
        metavar="DIR",
        help="write the files that modules hand back (such as the README draft of "
        "-m datapackage::package_readme) into this folder, which is created; it must not be "
        "the package itself or inside it",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="with --files-dir: replace files that are already in the folder "
        "(by default one that exists stops the whole write)",
    )
    p.add_argument(
        "--abstract-lookup",
        action="store_true",
        help="decide whether the research involved people (for the ethical approval and "
        "informed consent rows) from the paper's abstract, fetched online from Crossref or "
        "OpenAlex by the paper's DOI. Off by default. Only the DOI is sent: no file name, "
        "README text or other content of the package leaves this machine. A hit means "
        "people were involved; anything else leaves the rows to a person. With --offline "
        "nothing is fetched",
    )
    p.add_argument(
        "--paper-doi",
        default=None,
        metavar="DOI",
        help="the paper's DOI for --abstract-lookup (which it implies); default: the DOI on "
        "the README's line for the publication, if it has one",
    )
    p.set_defaults(func=cmd_package)

    p = sub.add_parser("rerun", help="replay a run record on papers")
    p.add_argument("record_file", metavar="RECORD")
    p.add_argument("papers", nargs="+")
    p.add_argument("--install", action="store_true", help="fetch recorded pack revisions")
    p.add_argument("--allow-modified", action="store_true", help="run modified code anyway")
    p.add_argument("--yes", action="store_true", help="do not ask before installing")
    p.add_argument("--record", default=None, metavar="FILE", help="write the new run record")
    p.add_argument("--json", action="store_true", help="print results as JSON")
    p.set_defaults(func=cmd_rerun)

    p = sub.add_parser("pack", help="install, manage and author packs")
    psub = p.add_subparsers(dest="pack_command", required=True)
    q = psub.add_parser("list", help="active and configured packs")
    q = psub.add_parser("search", help="search the stores")
    q.add_argument("text", nargs="*")
    q.add_argument("--field", default=None)
    q = psub.add_parser("install", help="install a pack (no REF: install every pin)")
    q.add_argument("ref", nargs="?", default=None)
    q.add_argument(
        "--project",
        action="store_true",
        help="pin in ./metacheck.json (or the pytacheck.json already there)",
    )
    q.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    q = psub.add_parser("remove", help="unpin a pack and delete its files")
    q.add_argument("name")
    q.add_argument("--project", action="store_true")
    q.add_argument("--yes", action="store_true")
    q = psub.add_parser("update", help="re-pin packs to their newest revision")
    q.add_argument("name", nargs="?", default=None)
    q.add_argument("--yes", action="store_true")
    q = psub.add_parser("show", help="details of a pack (active or in a store)")
    q.add_argument("name")
    q.add_argument("--json", action="store_true")
    q = psub.add_parser("new", help="create a pack folder")
    q.add_argument("name")
    q.add_argument("--path", default=".", help="parent folder (default: .)")
    q = psub.add_parser(
        "check", help="check a pack folder or a store's packs/<name>.json (exit 1 on errors)"
    )
    q.add_argument("dir", nargs="?", default=".")
    q.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("store", help="manage stores and build store indexes")
    ssub = p.add_subparsers(dest="store_command", required=True)
    q = ssub.add_parser("list", help="configured stores")
    q = ssub.add_parser("add", help="add a store")
    q.add_argument("name")
    q.add_argument("url")
    q.add_argument("--yes", action="store_true")
    q = ssub.add_parser("remove", help="remove a store")
    q.add_argument("name")
    q.add_argument("--yes", action="store_true")
    q = ssub.add_parser("update", help="fetch store indexes")
    q.add_argument("name", nargs="?", default=None)
    q = ssub.add_parser("build", help="build a store's index.json")
    q.add_argument("dir")
    q.add_argument("--check", action="store_true", help="validate only")
    q.add_argument("--repo", default=None, help="OWNER/REPO of the store on GitHub")
    p.set_defaults(func=cmd_store)

    p = sub.add_parser("read", help="read/extract papers and save bibr JSON or .bibr archives")
    p.add_argument("papers", nargs="+")
    p.add_argument("-o", "--output", default=None, help="output file or directory")
    p.add_argument(
        "-f",
        "--format",
        default=None,
        choices=["json", "bibr"],
        help="output format (default: infer from -o extension, else json)",
    )
    p.add_argument(
        "--include-region-meta",
        action="store_true",
        help="request PDF layout/bounding-box metadata (bibr include_region_meta=True)",
    )
    p.set_defaults(func=cmd_read)

    p = sub.add_parser("refs", help="export paper references to BibTeX, RIS, or CSL-JSON")
    p.add_argument("papers", nargs="+")
    p.add_argument(
        "-f",
        "--format",
        default="auto",
        choices=["auto", "bibtex", "bib", "ris", "csl-json", "csl", "json"],
        help="output format (default: infer from -o extension, else bibtex)",
    )
    p.add_argument(
        "--prefer",
        default="printed",
        choices=["printed", "record"],
        help="use printed reference fields (default) or matched registry records",
    )
    p.add_argument("-o", "--output", default=None, help="output file (default: stdout)")
    p.set_defaults(func=cmd_refs)

    p = sub.add_parser(
        "serve",
        help="run the REST API",
        description=(
            "Run the REST API. Set PYTACHECK_API_KEY (32 or more characters) and every "
            "route except /health needs 'Authorization: Bearer <key>'. Without a key the "
            "server only binds to a loopback address."
        ),
    )
    p.add_argument("--host", default="127.0.0.1", help="address to bind (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument(
        "--behind-authenticating-proxy",
        action="store_true",
        help="allow a non-loopback --host without an API key, because a proxy or gateway "
        "in front of the server authenticates every request",
    )
    p.add_argument(
        "--engine",
        choices=("python", "r"),
        default=None,
        help="the engine of a /paper/check that names none (default: METACHECK_API_ENGINE, "
        "else python, also where R is installed); r runs R metacheck's modules, python "
        "pytacheck's experimental port",
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser(
        "site",
        help="serve the demo website and its web interface (/api)",
        description=(
            "Serve a one-page website and the job-queue web interface under /api that it "
            "talks to: send a paper or a zip of a data and code folder, get a report back. "
            "It has no sign-in; put a proxy that signs people in in front of it, or keep it "
            "on 127.0.0.1. See docs/SITE.md."
        ),
    )
    p.add_argument(
        "--host",
        default=None,
        help="address to bind (default: 127.0.0.1, or 0.0.0.0 with --public)",
    )
    p.add_argument("--port", type=int, default=8080)
    p.add_argument(
        "--public",
        action="store_true",
        help="allow a non-loopback address: anyone who can reach the port can run checks",
    )
    p.add_argument(
        "--run-code",
        action="store_true",
        help="run the R and Python code of a repository in Docker's sandbox "
        "(reproducibility_check); needs a running Docker, else it stays off",
    )
    p.add_argument(
        "--jobs-dir",
        default=None,
        help="where uploads and results are kept while a job lives "
        "(default: a private temporary folder)",
    )
    p.set_defaults(func=cmd_site)

    p = sub.add_parser(
        "r-engine",
        help="check that R metacheck can run here (the R engine)",
        description=(
            "Say which Rscript the R engine uses (METACHECK_R_ENGINE_RSCRIPT, else "
            "METACHECK_RSCRIPT, else PATH), and the versions of R and the metacheck R "
            "package it runs. Exits with 1 when the R engine cannot run."
        ),
    )
    p.set_defaults(func=cmd_r_engine)

    p = sub.add_parser(
        "app",
        help="open the local app in your browser",
        add_help=False,
        description="Same as the metacheck-app command; see 'pytacheck app --help'.",
    )
    p.add_argument("rest", nargs=argparse.REMAINDER, help="passed to metacheck-app")
    p.set_defaults(func=cmd_app)

    p = sub.add_parser(
        "validate",
        help="validate a module against labelled ground truth (VAL-RUN / GT-GATE)",
    )
    p.add_argument("module", help="module name or pack::name")
    p.add_argument("ground_truth", help="CSV, TSV, JSON, or JSONL ground-truth file")
    p.add_argument("--papers-dir", default=None, help="directory containing paper JSON/XML files")
    p.add_argument(
        "--mode",
        choices=["full_paper", "sentence"],
        default=None,
        help="validation input mode: full_paper (requires real paper files) or sentence (explicit opt-in for text-only tables)",
    )
    p.add_argument("--unit-key", default="text", help="matching key column (default: text)")
    p.add_argument("--compare", default="table", help="module output table key (default: table)")
    p.add_argument(
        "--positive-col",
        default=None,
        help="optional boolean column in module output selecting positive detections",
    )
    p.add_argument("-a", "--arg", action="append", default=[], help="module argument [MOD.]KEY=VAL")
    p.add_argument("--gate", action="store_true", help="exit 1 if metrics fall below gate floors")
    p.add_argument("--min-ppv", type=float, default=None, help="explicit minimum PPV floor")
    p.add_argument(
        "--min-sensitivity", type=float, default=None, help="explicit minimum sensitivity floor"
    )
    p.add_argument(
        "--tolerance",
        type=float,
        default=0.05,
        help="allowed drop below published baseline when --gate has no explicit floors (default 0.05)",
    )
    p.add_argument("--source", default=None, help="corpus source label for the evidence record")
    p.add_argument("-o", "--output", default=None, help="write validation JSON report to file")
    p.add_argument("--json", action="store_true", help="print full validation JSON to stdout")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("version", help="show versions")
    p.set_defaults(func=cmd_version)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["app"]:  # its flags (--help, --version, ...) belong to metacheck-app
        return cmd_app(argparse.Namespace(rest=args[1:]))
    ns = build_parser().parse_args(args)
    from metacheck.config import ConfigError
    from metacheck.module import ModuleError

    with warnings.catch_warnings():
        warnings.showwarning = _show_warning  # restored on exit
        try:
            return int(ns.func(ns))
        except (ModuleError, ConfigError, _Failure) as exc:
            return _err(str(exc))


def _show_warning(message: Any, *_args: Any, **_kwargs: Any) -> None:
    from metacheck.packs.ui import console

    console().print(f"[yellow]warning:[/] {_escape(message)}")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
