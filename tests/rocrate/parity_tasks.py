"""Python side of the parity cases of ``parity/cases/sync_06124_fair.yaml`` (R: parity_tasks.R)."""

from __future__ import annotations

import itertools
import json
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from metacheck.archives.store import repo_files_to_store
from metacheck.datacheck._task_grouping import _repo_metadata_tasks
from metacheck.datacheck._task_names import _task_standard_names
from metacheck.datacheck.task_paper import _task_paper_tasks
from metacheck.fair.metadata import _FAIR_repo_write_json
from metacheck.fair.repo_file_metadata import _repo_metadata_licence, repo_file_metadata
from metacheck.fair.rocrate import _repo_metadata_id
from metacheck.fair.rocrate_tasks import _rocrate_paper_tasks, _rocrate_tasks
from metacheck.llm.core import llm_use
from metacheck.papers.io import test_paper
from tests.rocrate.parity_helpers import rc_copy, rc_fixture_dir

DOWNLOADS = Path(__file__).parent / "downloads.json"


def rt_paper(sentences: Sequence[str] | None) -> Any:
    return None if sentences is None else test_paper(list(sentences))


def rt_entities(
    fixture: str, paper: Sequence[str] | None = None, only: Sequence[str] | None = None
) -> dict[str, Any]:
    """The tasks in the files of a fixture as they are written into the crate (the lines of the
    file), the tasks of each file, and the tasks the paper names. *only*: the files the crate has."""
    folder = rc_fixture_dir(fixture)
    files = [p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()]
    text = rt_paper(paper)
    tasks = _task_standard_names(_repo_metadata_tasks(str(folder), files), text)
    return rt_written(tasks, files if only is None else only, text)


def rt_written(
    tasks: Sequence[Mapping[str, Any]], files: Sequence[str], paper: Any = None
) -> dict[str, Any]:
    entities, tasks_of = _rocrate_tasks(tasks, _repo_metadata_id(list(files)))
    named = _rocrate_paper_tasks(None if paper is None else _task_paper_tasks(paper))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "tasks.json"
        _FAIR_repo_write_json({"tasks": entities, "named": named}, str(path))
        lines = path.read_text(encoding="utf-8").splitlines()
    return {
        "lines": lines,
        "files": list(tasks_of),
        "tasks": [" ".join(ids) for ids in tasks_of.values()],
    }


def rt_record(records: str, files: Sequence[str]) -> dict[str, Any]:
    """Made-up records of tasks, as JSON."""
    return rt_written(json.loads(records), files)


def rt_paper_tasks(sentences: Sequence[str], **limits: int) -> list[dict[str, Any]] | None:
    return _rocrate_paper_tasks(_task_paper_tasks(rt_paper(sentences)), **limits)


def rt_crate(
    fixture: str,
    how: str = "checks",
    paper: Sequence[str] | None = None,
    later: Sequence[str] | None = None,
) -> dict[str, Any]:
    """What the crate of a fixture says about its tasks (see the R twin)."""
    old = llm_use()
    llm_use(False)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            work, out, parts = rc_copy(fixture, base), base / "out", base / "parts"
            repo_file_metadata(
                work,
                out,
                paper=rt_paper(paper),
                parts=parts,
                tasks=how in ("checks", "again"),
                quiet=True,
            )
            if how == "added":
                repo_file_metadata(
                    work,
                    out,
                    paper=rt_paper(later),
                    parts=parts,
                    checks=False,
                    tasks=True,
                    quiet=True,
                )
            elif how == "again":
                repo_file_metadata(
                    output_dir=out, paper=rt_paper(later), parts=parts, checks=False, quiet=True
                )
            graph = json.loads((out / "ro-crate-metadata.json").read_bytes())["@graph"]
    finally:
        llm_use(old)
    types = [t if isinstance(t := e["@type"], str) else " ".join(t) for e in graph]
    files = [e for e in graph if e.get("metacheck:tasks")]
    root = graph[types.index("Dataset")]
    return {
        "tasks": [e for e in graph if e["@type"] == "metacheck:Task"],
        "named": root.get("metacheck:tasksNamedInPaper"),
        "files": [e["@id"] for e in files],
        "file_fields": list(files[0]) if files else None,
        "root_fields": list(root),
        "order": [t for t, _ in itertools.groupby(types)],
    }


def rt_licence(
    licence: Any, path: Sequence[str] = (), repo: Sequence[str | None] | None = None
) -> Any:
    """The licence of a crate with files of the given repositories."""
    repos = [None] * len(path) if repo is None else list(repo)
    files = pd.DataFrame(
        {"path": pd.array(list(path), dtype="string"), "repo": pd.array(repos, dtype="string")}
    )
    return _repo_metadata_licence(files, _repo_metadata_id(list(path)), licence)


def rt_downloads(name: str, folder: Path) -> Path:
    """Make a folder of ``downloads.json``: a path ending in "/" is an empty folder, the other
    values are the text of the file."""
    tree = json.loads(DOWNLOADS.read_text(encoding="utf-8"))[name]
    for path, text in tree.items():
        at = folder / path
        if path.endswith("/"):
            at.mkdir(parents=True, exist_ok=True)
        else:
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_bytes(text.encode("utf-8"))
    return folder


def rt_store(name: str) -> pd.DataFrame:
    """``repo_files_to_store()`` on a folder of ``downloads.json``."""
    with tempfile.TemporaryDirectory() as tmp:
        return repo_files_to_store(rt_downloads(name, Path(tmp)))
