"""``pack check``: the module contract, for pack authors and store CI.

The same checks guard the built-in modules (``tests/foundation/
test_modules_contract.py`` calls :func:`metadata_issues` and
:func:`run_issues`). :func:`pack_check` checks that:

* ``pack.json`` matches the schema and naming rules (and leaves ``reviewed``
  / ``yanked`` to store maintainers);
* each module is named like its file, has a title, a description and a valid
  section keyword, and a ``<validation>`` block or ``validation=`` record
  (otherwise it warns that the module is unvalidated);
* each module runs on ``demopaper()``, ``test_paper()`` edge cases and a
  paper list without mutating them, returns a valid traffic light and a
  ``summary_table`` with one row per paper;
* network use is declared (a static scan for ``metacheck.http``, ``httpx``,
  ``requests``, ``urllib`` and ``socket``);
* presets expand, and refs to other packs' modules are qualified.

Errors mean the pack is broken (exit code 1 from the CLI); warnings are
advice.
"""

from __future__ import annotations

import ast
import copy
import functools
import importlib
import importlib.util
import os
import re
import subprocess
import sys
import warnings
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from metacheck._env import env_get, env_name
from metacheck.module import (
    CAPABILITIES,
    SECTION_LEVELS,
    TRAFFIC_LIGHTS,
    ModuleError,
    ModuleSpec,
    module_run,
    use,
)
from metacheck.packs.manifest import FIELDS, MODULE_NAME_RE, PackError, read_manifest

__all__ = [
    "CheckIssue",
    "check_papers",
    "fingerprint",
    "metadata_issues",
    "pack_check",
    "run_issues",
]

_VALIDATION_NUMBERS = ("papers", "instances", "tp", "fp", "fn", "tn")


@dataclass(frozen=True)
class CheckIssue:
    """One problem found by :func:`pack_check`."""

    level: str  # "error" or "warning"
    code: str  # e.g. "manifest", "name", "metadata", "section", "run", "mutation", "network"
    where: str  # "pack.json", "module apa_df", "preset default", ...
    message: str

    def __str__(self) -> str:
        return f"{self.level}: {self.where}: {self.message}"

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def _err(code: str, where: str, message: str) -> CheckIssue:
    return CheckIssue("error", code, where, message)


def _warn(code: str, where: str, message: str) -> CheckIssue:
    return CheckIssue("warning", code, where, message)


# ---------------------------------------------------------------------------
# Module contract (shared with the built-in module tests)
# ---------------------------------------------------------------------------


def fingerprint(paper: Any) -> Any:
    """A deep, comparable snapshot of a paper (or paper list), to detect mutation."""
    import pandas as pd

    if hasattr(paper, "names") and not hasattr(paper, "items"):
        return [fingerprint(p) for p in paper]
    return {
        k: (
            v.to_json(orient="split", default_handler=str)
            if isinstance(v, pd.DataFrame)
            else copy.deepcopy(v)
        )
        for k, v in paper.items()
    }


def check_papers() -> list[tuple[str, Any]]:
    """The papers modules must handle: the demo paper, ``test_paper()`` edge cases and a list."""
    from metacheck.papers import demopaper, test_paper
    from metacheck.papers.model import PaperList

    return [
        ("demopaper()", demopaper()),
        ("test_paper()", test_paper()),
        (
            "a short test_paper()",
            test_paper(["No findings here.", "The effect was significant, p = .03."]),
        ),
        ("a paper list", PaperList([demopaper(), test_paper()])),
    ]


def metadata_issues(spec: ModuleSpec, stem: str | None = None) -> list[CheckIssue]:
    """Metadata problems of a loaded module (*stem* is its file name)."""
    where = f"module {stem or spec.name}"
    out: list[CheckIssue] = []
    if stem is not None and spec.name != stem:
        out.append(_err("name", where, f"the module is named '{spec.name}', not like its file"))
    if not spec.title:
        out.append(_err("metadata", where, "no title"))
    if not spec.description:
        out.append(_err("metadata", where, "no description"))
    if not spec.keywords:
        out.append(
            _err(
                "section", where, f"no section: give keywords=[one of {', '.join(SECTION_LEVELS)}]"
            )
        )
    elif spec.keywords[0] not in SECTION_LEVELS:
        out.append(
            _err(
                "section",
                where,
                f"the first keyword {spec.keywords[0]!r} is not a section "
                f"({', '.join(SECTION_LEVELS)})",
            )
        )
    unknown = [r for r in spec.requires if r not in CAPABILITIES]
    if unknown:
        out.append(
            _err("requires", where, f"unknown requires {unknown}; allowed: {list(CAPABILITIES)}")
        )
    if spec.validation is not None:
        bad = [
            k
            for k in _VALIDATION_NUMBERS
            if k in spec.validation and not isinstance(spec.validation[k], int | float)
        ]
        if bad:
            out.append(_warn("validation", where, f"validation values must be numbers: {bad}"))
    elif "<validation>" not in (spec.details or ""):
        out.append(
            _warn(
                "validation",
                where,
                "unvalidated: add a <validation> block to details or a validation= record",
            )
        )
    return out


def run_issues(spec: ModuleSpec, papers: Sequence[tuple[str, Any]]) -> list[CheckIssue]:
    """Run a module on *papers* and report contract violations.

    A module that raises gives a ``"run"`` error; mutating its input a
    ``"mutation"`` error; a bad traffic light or ``summary_table`` a
    ``"traffic_light"`` / ``"summary_table"`` error.
    """
    import pandas as pd

    where = f"module {spec.name}"
    out: list[CheckIssue] = []
    captured: dict[str, Any] = {}

    @functools.wraps(spec.func)
    def capture(*args: Any, **kwargs: Any) -> Any:
        captured["raw"] = spec.func(*args, **kwargs)
        return captured["raw"]

    wrapped = replace(spec, func=capture)
    for desc, paper in papers:
        before = fingerprint(paper)
        captured.clear()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                module_run(paper, wrapped)
        except Exception as exc:
            cause = exc.__cause__ or exc
            out.append(_err("run", where, f"fails on {desc}: {type(cause).__name__}: {cause}"))
            continue
        if fingerprint(paper) != before:
            out.append(_err("mutation", where, f"changes its input paper ({desc})"))
        raw = captured.get("raw")
        if raw is not None and not isinstance(raw, dict | pd.DataFrame):
            out.append(
                _err("return", where, f"returns a {type(raw).__name__}, not a dict ({desc})")
            )
            continue
        if not isinstance(raw, dict):
            continue
        tl = raw.get("traffic_light")
        if tl is not None and tl not in TRAFFIC_LIGHTS:
            out.append(
                _err(
                    "traffic_light",
                    where,
                    f"traffic_light {tl!r} is not one of {', '.join(TRAFFIC_LIGHTS)} ({desc})",
                )
            )
        st = raw.get("summary_table")
        if st is None:
            continue
        if not isinstance(st, pd.DataFrame):
            out.append(_err("summary_table", where, f"summary_table is not a DataFrame ({desc})"))
        elif "paper_id" not in st.columns:
            out.append(_err("summary_table", where, f"summary_table has no paper_id ({desc})"))
        else:
            ids = [p.paper_id for p in paper] if hasattr(paper, "names") else [paper.paper_id]
            got = [str(x) for x in st["paper_id"].tolist()]
            if len(got) != len(set(got)):
                out.append(
                    _err("summary_table", where, f"summary_table repeats a paper_id ({desc})")
                )
            stray = sorted(set(got) - {str(i) for i in ids})
            if stray:
                out.append(
                    _err("summary_table", where, f"summary_table has unknown paper_ids {stray}")
                )
    return out


# ---------------------------------------------------------------------------
# pack check
# ---------------------------------------------------------------------------


def _file_issues(root: Path) -> list[CheckIssue]:
    from metacheck.packs.fetch import MAX_BYTES, MAX_FILES

    out: list[CheckIssue] = []
    files = total = 0
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in [*dirs, *names]:
            full = Path(folder) / name
            if full.is_symlink():
                out.append(
                    _err("files", full.relative_to(root).as_posix(), "symlinks are not allowed")
                )
        for name in names:
            full = Path(folder) / name
            if full.is_file() and not full.is_symlink():
                files += 1
                total += full.stat().st_size
    if files > MAX_FILES:
        out.append(_err("files", "pack", f"{files} files (the limit is {MAX_FILES})"))
    if total > MAX_BYTES:
        out.append(_err("files", "pack", f"{total} bytes (the limit is {MAX_BYTES})"))
    return out


def _manifest_issues(manifest: dict[str, Any]) -> list[CheckIssue]:
    from metacheck.packs.install import _requires_ok, missing_dependencies

    out = [
        _err("manifest", "pack.json", f"'{key}' is set by store maintainers, not in pack.json")
        for key in ("reviewed", "yanked")
        if key in manifest
    ]
    if not manifest.get("version"):
        out.append(_warn("manifest", "pack.json", "no version"))
    if not manifest.get("license"):
        out.append(
            _warn(
                "license",
                "pack.json",
                "no license: the official store asks for an OSI-approved licence",
            )
        )
    if not manifest.get("title") or not manifest.get("description"):
        out.append(_warn("manifest", "pack.json", "add a title and a description"))
    unknown = [f for f in manifest.get("fields", []) if f not in FIELDS]
    if unknown:
        out.append(_warn("manifest", "pack.json", f"fields outside the vocabulary: {unknown}"))
    requires = manifest.get("requires") or {}
    if {_norm(n) for n in requires} >= {"metacheck", "pytacheck"}:
        out.append(
            _warn(
                "requires",
                "pack.json",
                "requires names both metacheck and pytacheck; only metacheck is checked",
            )
        )
    unmet = _requires_ok(requires)
    if unmet:
        out.append(_warn("requires", "pack.json", f"requires {unmet}, which is not installed"))
    missing = missing_dependencies(manifest.get("dependencies"))
    if missing:
        out.append(
            _warn(
                "dependencies",
                "pack.json",
                f"missing dependencies: pip install {' '.join(missing)}",
            )
        )
    return out


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _helper(name: str, helpers: Mapping[str, str]) -> str | None:
    """What a first-party helper import needs (``network`` or ``llm``), or None."""
    for prefix, need in helpers.items():
        if name == prefix or name.startswith(prefix + "."):
            return need
    return None


def _static_issues(root: Path, name: str, meta: dict[str, Any] | None) -> list[CheckIssue]:
    from metacheck.packs.scan import HELPER_MODULES, network_imports, scan_file

    where = f"module {name}"
    out: list[CheckIssue] = []
    scan = scan_file(root / f"{name}.py", f"{name}.py")
    if scan.error:
        return [_err("syntax", where, scan.error)]
    if meta is None:
        return [_err("metadata", where, "no @module(...) decorator found")]
    requires = set(meta.get("requires") or [])
    net = network_imports(scan)
    if net and "network" not in requires:
        out.append(
            _err(
                "network",
                where,
                f"imports {', '.join(net)} but does not declare requires=['network']",
            )
        )
    helpers = [i for i in scan.imports if _helper(i, HELPER_MODULES) == "network"]
    if helpers and "network" not in requires:
        out.append(
            _warn(
                "network",
                where,
                f"uses {', '.join(helpers)}, which queries online services: "
                "declare requires=['network'] if it does",
            )
        )
    llm = [i for i in scan.imports if _helper(i, HELPER_MODULES) == "llm"]
    if llm and "llm" not in requires:
        out.append(_warn("llm", where, f"uses {', '.join(llm)}: declare requires=['llm']"))
    return out


def _preset_issues(pack: Any) -> list[CheckIssue]:
    from metacheck.module import _builtin_names
    from metacheck.presets import _declared_builtin, expand, label

    out: list[CheckIssue] = []
    builtin = set(_builtin_names()) | set(_declared_builtin())
    for pname, body in pack.presets.items():
        where = f"preset {pname}"
        refs = [*body.get("modules", ()), *body.get("replace", {}).values()]
        for ref in refs:
            if "::" in ref or ref.endswith(".py") or "/" in ref:
                continue
            if not pack.has_module(ref) and ref not in builtin:
                out.append(
                    _warn(
                        "preset",
                        where,
                        f"'{ref}' is not a module of this pack or of metacheck: "
                        f"qualify another pack's module as 'pack::{label(ref)}'",
                    )
                )
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                expand(f"{pack.name}::{pname}")
        except ModuleError as exc:
            text = str(exc)
            if "no active pack named" in text:
                out.append(
                    _warn("preset", where, f"cannot be checked here: {text.splitlines()[0]}")
                )
            else:
                out.append(_err("preset", where, text))
            continue
        out.extend(_warn("preset", where, str(w.message)) for w in caught)
    return out


def _is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return (
        isinstance(test, ast.Attribute)
        and test.attr == "TYPE_CHECKING"
        and isinstance(test.value, ast.Name)
    )


def _handles_import_error(handlers: Sequence[ast.ExceptHandler]) -> bool:
    for h in handlers:
        if h.type is None:
            return True
        names: list[str] = []
        if isinstance(h.type, ast.Name):
            names.append(h.type.id)
        elif isinstance(h.type, ast.Tuple):
            names.extend(e.id for e in h.type.elts if isinstance(e, ast.Name))
        if set(names) & {"ImportError", "ModuleNotFoundError", "Exception"}:
            return True
    return False


def _iter_runtime_imports(node: ast.AST) -> Iterable[ast.Import | ast.ImportFrom]:
    """Yield every ``import`` / ``from ... import`` executed at runtime (incl. function bodies).

    Skips ``if TYPE_CHECKING:`` blocks and ``try: ... except ImportError:`` optional fallbacks.
    """
    if isinstance(node, ast.If) and _is_type_checking_guard(node):
        for stmt in node.orelse:
            yield from _iter_runtime_imports(stmt)
        return
    if isinstance(node, ast.Try) and _handles_import_error(node.handlers):
        for branch in (*node.handlers, *node.orelse, *node.finalbody):
            yield from _iter_runtime_imports(branch)
        return
    if isinstance(node, ast.Import | ast.ImportFrom):
        yield node
        return
    for child in ast.iter_child_nodes(node):
        yield from _iter_runtime_imports(child)


def _defined_top_level_names(path: Path) -> set[str] | None:
    """Names bound at module scope in *path* (for static local-import verification)."""
    try:
        tree = ast.parse(path.read_bytes(), filename=path.name)
    except (OSError, SyntaxError, ValueError):
        return None
    names: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(stmt.name)
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name):
                    names.add(tgt.id)
                elif isinstance(tgt, ast.Tuple | ast.List):
                    names.update(e.id for e in tgt.elts if isinstance(e, ast.Name))
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            names.add(stmt.target.id)
        elif isinstance(stmt, ast.Import | ast.ImportFrom):
            for a in stmt.names:
                if a.name == "*":
                    return None  # wildcard re-export; cannot prove absence statically
                names.add(a.asname or a.name.split(".")[0])
    return names


def _resolve_local_target(root: Path, rel_file: Path, level: int, mod: str | None) -> Path | None:
    """Resolve a pack-local relative or top-level module name to a file/package under *root*."""
    if level > 0:
        base = rel_file.parent
        for _ in range(level - 1):
            base = base.parent
        parts = mod.split(".") if mod else []
    else:
        if not mod:
            return None
        base = Path()
        parts = mod.split(".")
    target = (root / base).joinpath(*parts)
    if (target.with_suffix(".py")).is_file():
        return target.with_suffix(".py")
    if (target / "__init__.py").is_file():
        return target / "__init__.py"
    return None


def _check_first_party_import(
    rel: str, mod_name: str, symbols: Sequence[str] | None = None
) -> list[CheckIssue]:
    """Verify a ``metacheck.*`` / ``pytacheck.*`` module and every imported symbol exist."""
    out: list[CheckIssue] = []
    try:
        mod = importlib.import_module(mod_name)
    except Exception as exc:
        return [_err("import", rel, f"cannot import '{mod_name}': {type(exc).__name__}: {exc}")]
    for sym in symbols or ():
        if sym == "*":
            continue
        if hasattr(mod, sym):
            continue
        try:
            importlib.import_module(f"{mod_name}.{sym}")
        except Exception:
            out.append(_err("import", rel, f"cannot import '{sym}' from '{mod_name}'"))
    return out


def _code_import_issues(root: Path, *, skip_syntax_stems: set[str] | None = None) -> list[CheckIssue]:
    """Verify syntax, first-party imports/symbols, and local imports across ALL ``.py`` files."""
    from metacheck.packs.scan import FIRST_PARTY

    out: list[CheckIssue] = []
    skip_dirs = {".git", "__pycache__", ".pytest_cache"}
    top_local = {
        p.stem
        for p in root.iterdir()
        if (p.is_file() and p.suffix == ".py")
        or (p.is_dir() and not p.name.startswith(".") and (p / "__init__.py").is_file())
    }
    py_files: list[Path] = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs)
        for name in sorted(names):
            if name.endswith(".py"):
                full = Path(folder) / name
                if not full.is_symlink():
                    py_files.append(full)

    seen_errors: set[tuple[str, str, str]] = set()

    def _add(issue: CheckIssue) -> None:
        key = (issue.code, issue.where, issue.message)
        if key not in seen_errors:
            seen_errors.add(key)
            out.append(issue)

    for full in py_files:
        rel_path = full.relative_to(root)
        rel = rel_path.as_posix()
        try:
            tree = ast.parse(full.read_bytes(), filename=rel)
        except (OSError, SyntaxError, ValueError) as exc:
            if skip_syntax_stems and rel_path.parent == Path() and full.stem in skip_syntax_stems:
                continue
            _add(_err("syntax", rel, f"{type(exc).__name__}: {exc}"))
            continue

        for node in _iter_runtime_imports(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in FIRST_PARTY:
                        for iss in _check_first_party_import(rel, alias.name):
                            _add(iss)
            elif isinstance(node, ast.ImportFrom):
                if node.module == "__future__":
                    continue
                if node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    if top in FIRST_PARTY:
                        syms = [a.name for a in node.names]
                        for iss in _check_first_party_import(rel, node.module, syms):
                            _add(iss)
                        continue
                    if top in top_local:
                        target = _resolve_local_target(root, rel_path, 0, node.module)
                        if target is None:
                            _add(_err("import", rel, f"cannot find pack module '{node.module}'"))
                            continue
                        defined = _defined_top_level_names(target)
                        if defined is not None:
                            pkg_dir = target.parent if target.name == "__init__.py" else None
                            for a in node.names:
                                if a.name == "*" or a.name in defined:
                                    continue
                                if pkg_dir is not None and (
                                    (pkg_dir / f"{a.name}.py").is_file()
                                    or (pkg_dir / a.name / "__init__.py").is_file()
                                ):
                                    continue
                                _add(
                                    _err(
                                        "import",
                                        rel,
                                        f"cannot import '{a.name}' from '{node.module}'",
                                    )
                                )
                elif node.level > 0:
                    if not node.module:
                        for a in node.names:
                            if a.name == "*":
                                continue
                            if _resolve_local_target(root, rel_path, node.level, a.name) is None:
                                mod_desc = "." * node.level
                                _add(
                                    _err(
                                        "import",
                                        rel,
                                        f"cannot import '{a.name}' from '{mod_desc}'",
                                    )
                                )
                        continue
                    target = _resolve_local_target(root, rel_path, node.level, node.module)
                    if target is None:
                        mod_desc = "." * node.level + node.module
                        _add(_err("import", rel, f"cannot resolve relative import '{mod_desc}'"))
                        continue
                    defined = _defined_top_level_names(target)
                    if defined is not None:
                        pkg_dir = target.parent if target.name == "__init__.py" else None
                        for a in node.names:
                            if a.name == "*" or a.name in defined:
                                continue
                            if pkg_dir is not None and (
                                (pkg_dir / f"{a.name}.py").is_file()
                                or (pkg_dir / a.name / "__init__.py").is_file()
                            ):
                                continue
                            mod_desc = "." * node.level + node.module
                            _add(_err("import", rel, f"cannot import '{a.name}' from '{mod_desc}'"))
    return out


def _test_issues(root: Path) -> list[CheckIssue]:
    """Run the pack's ``tests/`` suite with pytest when test files exist."""
    # Guard against recursion when a pack's own test suite invokes pack_check()
    if env_get("PACK_CHECK_TESTS"):
        return []
    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        return []
    test_files = [
        p
        for p in tests_dir.rglob("*.py")
        if "__pycache__" not in p.parts
        and not p.is_symlink()
        and (p.name.startswith("test_") or p.name.endswith("_test.py"))
    ]
    if not test_files:
        return []
    if importlib.util.find_spec("pytest") is None:
        return [_warn("tests", "tests/", "pytest is not installed; skipping pack tests")]
    env = dict(os.environ)
    env[env_name("PACK_CHECK_TESTS")] = str(root)
    env.setdefault(env_name("CONCEPTS"), "llm")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{root}{os.pathsep}{existing_pp}" if existing_pp else str(root)
    try:
        res = subprocess.run(  # noqa: S603 - local pack test verification
            [sys.executable, "-m", "pytest", "-q", "--tb=short", "--no-header", str(tests_dir)],
            cwd=str(root),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [_err("tests", "tests/", "pack tests timed out after 180 s")]
    except OSError as exc:
        return [_err("tests", "tests/", f"could not run pytest: {exc}")]
    # exit 0 = all passed; exit 5 = no tests collected (e.g. helper-only stub file)
    if res.returncode in (0, 5):
        return []
    tail = "\n".join(
        line
        for line in (res.stdout + "\n" + res.stderr).splitlines()
        if line.strip()
    )[-600:]
    return [_err("tests", "tests/", f"pack tests failed (exit {res.returncode}): {tail}")]


def pack_check(
    path: str | os.PathLike[str] = ".",
    *,
    run: bool = True,
    papers: Iterable[tuple[str, Any]] | None = None,
    on_module: Callable[[str], None] | None = None,
    run_tests: bool = True,
) -> list[CheckIssue]:
    """Check a pack folder; returns the issues found (errors and warnings).

    ``run=False`` skips running the modules and pack tests, while still
    checking manifests, files, syntax, static imports/symbols across all
    ``.py`` files (including ``_*.py`` helpers, lazy imports, and ``tests/``),
    module loading, metadata, and presets. Modules that require ``network`` or
    ``llm`` are not executed (a warning says so), though their imports and
    symbols are still verified.
    """
    from metacheck.packs.registry import _path_pack, load_module, overlay
    from metacheck.packs.scan import module_metadata

    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        return [_err("files", str(root), "not a folder")]
    issues = _file_issues(root)
    try:
        manifest = read_manifest(root)
    except PackError as exc:
        return [*issues, _err("manifest", "pack.json", str(exc))]
    issues += _manifest_issues(manifest)
    for p in sorted(root.glob("*.py")):
        stem = p.stem
        if not p.name.startswith("_") and not MODULE_NAME_RE.fullmatch(stem):
            issues.append(
                _warn("name", p.name, "not a valid module name, so the loader ignores this file")
            )
    try:
        pack = _path_pack(manifest["name"], {"path": str(root)}, "pack check")
    except PackError as exc:
        return [*issues, _err("manifest", "pack.json", str(exc))]
    syntax_stems: set[str] = set()
    test_papers = list(papers) if papers is not None else None
    with use(allow_local=True), overlay(pack):
        for mod in pack.modules():
            if on_module is not None:
                on_module(mod)
            meta = module_metadata(root / f"{mod}.py")
            static = _static_issues(root, mod, meta)
            issues += static
            if any(i.code == "syntax" for i in static):
                syntax_stems.add(mod)
            if any(i.code in ("syntax", "metadata") for i in static):
                continue
            try:
                spec = load_module(pack, mod)
            except ModuleError as exc:
                issues.append(_err("import", f"module {mod}", str(exc)))
                continue
            issues += metadata_issues(spec, mod)
            if not run:
                continue
            needs = sorted(set(spec.requires) & {"network", "llm"})
            if needs:
                issues.append(
                    _warn("run", f"module {mod}", f"not run: it requires {', '.join(needs)}")
                )
                continue
            if test_papers is None:
                test_papers = check_papers()
            issues += run_issues(spec, test_papers)
        issues += _code_import_issues(root, skip_syntax_stems=syntax_stems)
        issues += _preset_issues(pack)
    if run and run_tests:
        issues += _test_issues(root)
    return issues
