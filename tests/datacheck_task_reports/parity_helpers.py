"""Helpers of the parity cases in parity/cases/sync_06124_task_reports.yaml (R: parity_helpers.R)."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd

import metacheck as pc
from metacheck._r.base import r_sort_key
from metacheck.datacheck import task_check, task_paper, task_summaries
from metacheck.datacheck._task_grouping import _repo_metadata_tasks

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"


def files_of(folder: Path) -> list[str]:
    paths = (p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    return sorted(paths, key=r_sort_key)


def tasks(name: str) -> list[dict[str, Any]]:
    """The task records of one set of tasks.json."""
    sets: dict[str, list[dict[str, Any]]] = json.loads((HERE / "tasks.json").read_text("utf-8"))
    return sets[name]


def pd_tasks(
    names: Sequence[str], n: Sequence[int], listed: Sequence[bool] | None = None
) -> pd.DataFrame:
    """What ``_task_paper_tasks()`` gives, for these names."""
    of_dictionary = [True] * len(names) if listed is None else list(listed)
    columns = {"name": names, "n": n, "listed": of_dictionary, "i": range(1, len(names) + 1)}
    return pd.DataFrame({k: list(v) for k, v in columns.items()})


PAPER_TASKS = pd_tasks(
    [
        "digit span task",
        "corsi task",
        "mental body rotation task",
        "visual search task",
        "oddity task",
        "risk taking task",
        "visual probe task",
    ],
    [10, 15, 11, 4, 1, 9, 8],
    [True, False, False, True, False, True, True],
)


def main_name(n: Sequence[int], **limits: float) -> str | None:
    """The one task of a paper that names three, two of them variants, in *n* sentences each."""
    names = ["Stroop task", "color-word stroop task", "digit span task"]
    main = task_paper._task_paper_main(pd_tasks(names, n), **limits)
    return None if main is None else str(main["name"])


def reference_paper_tasks() -> pd.DataFrame | None:
    paper = pc.test_paper(["Smith (2020). The Stroop task. Journal of Tasks."] * 4)
    paper.section = paper.section.assign(header="References")
    return task_paper._task_paper_tasks(paper)


def report_of(found: list[dict[str, Any]], paper_only: Sequence[str] = ()) -> dict[str, Any]:
    return task_check._task_check_report(found, paper_only)


def tables() -> list[list[str]]:
    """The tables of the files of trials among data_check's tables."""
    paths = ["stroop/sub-01.csv", "stroop/sub-02.csv", "survey.xlsx", "data/trials.csv"]
    s = structure(paths, repo_url="r").assign(source_file=[*paths[:3], "trials.csv"])
    keys = ["stroop/sub-01.csv", "survey.xlsx [items]", "trials.csv [a]", "trials.csv [b]"]
    return [task_check._task_check_tables(t, s, keys) for t in (tasks("two"), [])]


def report(name: str, paper_only: Sequence[str] = ()) -> dict[str, Any]:
    return task_check._task_check_report(tasks(name), paper_only)


def match(names: Sequence[str], files: Sequence[str], min_n: float = 2) -> list[str]:
    """The names of the paper's tasks that files are named after."""
    found = [
        task_paper._task_paper_match(n or None, [f], PAPER_TASKS, min_n)
        for n, f in zip(names, files, strict=True)
    ]
    return ["none" if at is None else str(PAPER_TASKS["name"].iloc[at]) for at in found]


def code(paths: str | Sequence[str]) -> list[str]:
    """Scripts of fixtures/code, or another file or the files of a folder."""
    if isinstance(paths, str):
        folder = Path(paths)
        return [str(folder / p) for p in files_of(folder)] if folder.is_dir() else [paths]
    return [str(FIXTURES / "code" / p) for p in paths]


def id_keys(x: Sequence[Any]) -> list[list[str | None]]:
    return [task_summaries._task_id_key(x, how) for how in ("plain", "digits", "number")]


def words(paths: str | Sequence[str]) -> dict[str, list[str]]:
    found = task_summaries._task_code_words(code(paths))
    return {"words": sorted(found.words), "groupings": sorted(found.groupings)}


def named(columns: Sequence[str], paths: Sequence[str]) -> list[bool]:
    in_code = task_summaries._task_code_words(code(paths)).words
    return [task_summaries._task_named_in_code(c, in_code) for c in columns]


def bounds(paths: str | Sequence[str], rt_names: Sequence[str] = ()) -> dict[str, Any]:
    found = task_summaries._task_code_bounds(code(paths), rt_names)
    where = found.where[["number", "file", "line"]]
    return {
        "bounds": list(found.bounds),
        "sd": list(found.sd),
        "where": where.assign(file=[os.path.basename(f) for f in where["file"]]),
    }


def code_files(folder: str | Path = FIXTURES / "code", **limits: float) -> list[str]:
    folder = Path(folder)
    found = task_summaries._task_code_files(folder, files_of(folder), **limits)  # type: ignore[arg-type]
    return [os.path.basename(p) for p in found]


def experiment(paths: Sequence[str]) -> list[bool]:
    return [task_summaries._task_code_is_experiment(p) for p in code(paths)]


def summaries(deposit: str) -> list[list[dict[str, Any]] | None]:
    """The summary columns of the tasks of a deposit."""
    folder = FIXTURES / deposit
    return [t.get("summaries") for t in _repo_metadata_tasks(folder, files_of(folder))]


def structure(
    paths: Sequence[str],
    at: Sequence[str | None] | None = None,
    repo_url: str | Sequence[str] = "https://osf.io/abcde",
    paper_id: str | Sequence[str] = "p1",
) -> pd.DataFrame:
    """data_check's structure of files: *paths* in the repository are at *at* on disk."""
    places = [None if p is None else str(FIXTURES / p) for p in (paths if at is None else at)]
    frame = pd.DataFrame({"repo_url": repo_url, "file_path": list(paths), "paper_id": paper_id})
    return frame.assign(source_file=list(paths), file_location=places).astype("string")


def repository(folder: str) -> dict[str, Any]:
    """The report on the tasks of a repository, and their summary columns."""
    paths = files_of(Path(folder))
    places = [f"{folder}/{p}" for p in paths]
    columns = {"repo_url": "https://osf.io/abcde", "file_path": paths, "paper_id": "p1"}
    found = task_check._task_check_find(pd.DataFrame({**columns, "file_location": places}))
    return {
        "report": task_check._task_check_report(found),
        "summaries": [t.get("summaries") for t in _repo_metadata_tasks(folder, paths)],
    }


def find(*args: Any, paper: Any = None, **kwargs: Any) -> dict[str, Any]:
    found = task_check._task_check_find(structure(*args, **kwargs), paper)
    return {
        "sampled": found.sampled,
        "table": task_check._task_check_table(found),
        "files": [t["files"] for t in found],
    }
