"""The experimental tasks in the trial-level files, for the report (port of ``R/task-check.R``).

``codebook_check`` finds them with its scales (``extract_tasks``), ``scale_check`` reports them under
the scales, with feedback on how the files are named. The tasks themselves are found by
:func:`metacheck.datacheck._task_grouping._repo_metadata_tasks`, as for the RO-Crate.
"""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck._dtypes import BOOL, INT64, STRING, empty_frame
from metacheck._values import as_str, is_missing
from metacheck.datacheck._task_names import (
    _TASK_FOLDER_NOT_NAME_RE,
    _task_file_family,
    _task_key_column,
    _task_own_stem,
    _task_standard_names,
)
from metacheck.datacheck.task_paper import _task_paper_file_words, _task_paper_fit
from metacheck.papers.model import is_paper

Task = Mapping[str, Any]


class FoundTasks(list[dict[str, Any]]):
    """The task records of :func:`_task_check_find`.

    ``sampled``: files of the deposit were not on disk (data_check downloads three of many similar
    files): the tasks are then found, but their participants are not all there.
    """

    sampled: bool = False


def _column(df: pd.DataFrame, name: str) -> list[str | None]:
    """A column as text, all missing when the table does not have it."""
    return [as_str(v) for v in df[name].tolist()] if name in df.columns else [None] * len(df)


def _path_in_repository(path: str | None) -> str:
    return (path or "").replace("\\", "/").lstrip("/")


def _task_check_find(structure_df: pd.DataFrame | None, paper: Any = None) -> FoundTasks:
    """The tasks in the files that data_check has on disk.

    Port of ``R/task-check.R::.task_check_find()``. *structure_df* is data_check's structure (one row
    per file of the deposit: ``repo_url``, ``file_path``, ``file_location``, ``paper_id``); *paper* names
    the tasks when it is one paper. The files of each repository are looked at together, by their
    paths in the repository, so that the folders of the deposit count as they do for the RO-Crate;
    where each file is on disk is given with them, as the files of an archive that data_check
    unpacked lie elsewhere. Returns the task records, each with its ``repo_url`` and ``paper_id``.
    """
    from metacheck.datacheck._task_grouping import _repo_metadata_tasks

    tasks = FoundTasks()
    if structure_df is None or not {"file_path", "file_location"} <= set(structure_df.columns):
        return tasks
    # per repository: where each of its files is, and the paper of the first
    where: dict[str, dict[str, str]] = {}
    paper_id: dict[str, str | None] = {}
    sampled = False
    columns = ("repo_url", "file_path", "file_location", "paper_id")
    for repo, path, location, paper_of in zip(
        *(_column(structure_df, c) for c in columns), strict=True
    ):
        rel = _path_in_repository(path)
        location = (location or "").replace("\\", "/")
        if not rel or not location or not os.path.exists(location):
            sampled = True
            continue
        where.setdefault(repo or "", {}).setdefault(rel, location)
        paper_id.setdefault(repo or "", paper_of)
    for repo, files in where.items():
        try:
            found = _repo_metadata_tasks(files, list(files), summaries=False)
        except Exception:  # noqa: S112 - a report without its tasks, as in R's tryCatch
            continue
        with contextlib.suppress(Exception):  # the tasks keep the names of their files
            found = _task_standard_names(found, paper if is_paper(paper) else None)
        tasks.extend({**t, "repo_url": repo, "paper_id": paper_id[repo]} for t in found)
    tasks.sampled = bool(where) and sampled
    return tasks


def _task_check_tables(
    tasks: Sequence[Task], structure_df: pd.DataFrame | None, keys: Iterable[str]
) -> list[str]:
    """The tables among *keys* that belong to the files of the tasks, versions included.

    Port of ``R/task-check.R::.task_check_tables()``. *keys* are the names of data_check's previews: a
    file's ``source_file``, or "file [sheet]" for a file with several tables; *structure_df* ties a
    file's path in its repository to its ``source_file``. These are the files of trials, which the
    search for scales leaves out.
    """
    if (
        not tasks
        or structure_df is None
        or not {"file_path", "source_file"} <= set(structure_df.columns)
    ):
        return []
    held = {
        (as_str(t.get("repo_url")) or "", f)
        for t in tasks
        for f in (*t["files"], *(t.get("versions") or ()))
    }
    columns = ("repo_url", "file_path", "source_file")
    sources = {
        source
        for repo, path, source in zip(*(_column(structure_df, c) for c in columns), strict=True)
        if source is not None and (repo or "", _path_in_repository(path)) in held
    }
    return [k for k in keys if k in sources or re.sub(r" \[[^]]*\]$", "", k) in sources]


def _standard_name(t: Task) -> str | None:
    """The task's name in the dictionary, when more than the paper alone gives it that name."""
    name = as_str(t.get("standard_name"))
    return None if t.get("standard_name_confidence") == "low" else name


def _named_after_paper_task(t: Task) -> bool:
    """Whether the files are named after the task the paper names (``name_in_paper``), not only the
    paper says that the study is about it."""
    name = as_str(t.get("name_in_paper"))
    if name is None or t.get("standard_name_confidence") == "low":
        return False
    return _task_paper_fit(_task_paper_file_words(t.get("name"), t["files"]), name) > 0


def _task_check_named(t: Task) -> bool:
    """Whether the names of its files or folders say which task it is.

    Port of ``R/task-check.R::.task_check_named()``: a name is left when the words for an experiment, a
    session or a version of the data are taken away, the name is one of the dictionary of tasks with
    medium or high confidence, or the files are named after a task of the paper.
    """
    return _standard_name(t) is not None or bool(_task_own_stem(t)) or _named_after_paper_task(t)


def _task_check_folder(t: Task) -> str:
    """The folder of a task's files, without the folders of participants (and of data in general)."""
    parts = os.path.dirname(t["files"][0]).split("/")
    while parts and re.search(_TASK_FOLDER_NOT_NAME_RE, parts[-1].lower()):
        parts.pop()
    return "/".join(parts)


def _and_more(items: Sequence[str], at_most: int) -> str:
    text = "; ".join(items[:at_most])
    more = len(items) - at_most
    return f"{text} and {more} more" if more > 0 else text


def _task_check_feedback(tasks: Sequence[Task], max_files: int = 5) -> pd.DataFrame:
    """What the files of the tasks do not say by their names, one row per finding.

    Port of ``R/task-check.R::.task_check_feedback()``. Columns: ``kind``; ``task``, its number in
    *tasks*, counted from 1 (the first of the tasks of a "split by name"); ``files``, those it is about
    ("; " between, at most *max_files*):

    * ``"no name"``: the names of the files and folders do not say which task;
    * ``"split by name"``: tasks in one folder with the same response-time and accuracy columns, kept
      apart only by the names of their files or of their programs (also where a column of the files
      gives that name): possibly one task. One finding for the tasks together, each with its name and
      first file. Tasks that each have a standard name of their own are different tasks, and are no
      finding;
    * ``"same trials"``: other files hold the same trials (versions);
    * ``"by a column"``: the file holds several tasks or experiments, told apart by a column.

    The first two are problems of naming; the other two are told so that the authors can check that
    they are meant.
    """
    rows: list[tuple[str, int, str]] = []

    def some(files: Iterable[str]) -> str:
        return _and_more(list(dict.fromkeys(map(os.path.basename, files))), max_files)

    def called(t: Task) -> str:
        return t.get("name") or _task_file_family(t["files"][0])

    rows += [
        ("no name", k, some(t["files"])) for k, t in enumerate(tasks, 1) if not _task_check_named(t)
    ]

    beside: dict[tuple[str, ...], list[int]] = {}
    by_column: dict[tuple[str, str], list[int]] = {}
    for k, t in enumerate(tasks, 1):
        repo = as_str(t.get("repo_url")) or ""
        columns = (t.get("response_time_column"), t.get("accuracy_column"))
        beside.setdefault(
            (repo, _task_check_folder(t), *map(_task_key_column, columns)), []
        ).append(k)
        if (t.get("name_source") or "").startswith("the column "):
            by_column.setdefault((repo, t["files"][0]), []).append(k)
    for at in beside.values():
        group = [tasks[k - 1] for k in at]
        # (several tables of one file are named by their sheets, not their files; the same name in
        # folders beside each other is the task run again)
        if len({t["files"][0] for t in group}) < 2 or len({called(t).lower() for t in group}) < 2:
            continue
        standard = [_standard_name(t) for t in group]
        if None not in standard and len({(s or "").lower() for s in standard}) == len(standard):
            continue
        each = [f"`{called(t)}` ({os.path.basename(t['files'][0])})" for t in group]
        rows.append(("split by name", at[0], _and_more(each, 8)))

    rows += [
        ("same trials", k, some(t["versions"])) for k, t in enumerate(tasks, 1) if t.get("versions")
    ]
    rows += [
        ("by a column", at[0], some(tasks[at[0] - 1]["files"]))
        for at in by_column.values()
        if len(at) > 1
    ]
    kinds, numbers, files = zip(*rows, strict=True) if rows else ((), (), ())
    return pd.DataFrame(
        {
            "kind": pd.array(list(kinds), dtype=STRING),
            "task": pd.array(list(numbers), dtype=INT64),
            "files": pd.array(list(files), dtype=STRING),
        }
    )


_TABLE_COLUMNS = (
    ("paper_id", STRING),
    ("repo_url", STRING),
    ("name", STRING),
    ("name_source", STRING),
    ("standard_name", STRING),
    ("confidence", STRING),
    ("name_in_paper", STRING),
    ("software", STRING),
    ("first_file", STRING),
    ("n_files", INT64),
    ("n_version_files", INT64),
    ("response_time_column", STRING),
    ("accuracy_column", STRING),
    ("phases", STRING),
    ("named", BOOL),
)


def _task_check_table(tasks: Sequence[Task]) -> pd.DataFrame:
    """One row per task, for the module's output (port of ``R/task-check.R::.task_check_table()``)."""
    if not tasks:
        return empty_frame(_TABLE_COLUMNS)
    rows = [
        {
            **{name: as_str(t.get(name)) for name, _ in _TABLE_COLUMNS},
            "confidence": as_str(t.get("standard_name_confidence")),
            "first_file": t["files"][0],
            "n_files": len(set(t["files"])),
            "n_version_files": len(set(t.get("versions") or ())),
            "phases": "; ".join(t["phases"]) if t.get("phases") else None,
            "named": _task_check_named(t),
        }
        for t in tasks
    ]
    return pd.DataFrame(
        {name: pd.array([r[name] for r in rows], dtype=dtype) for name, dtype in _TABLE_COLUMNS}
    )


#: The texts of the feedback on file names, by kind of finding (:func:`_task_check_feedback`): what was
#: seen, and what the authors can do.
_TASK_CHECK_TEXTS = {
    "no name": (
        "**The names of these files do not say which task they hold.**",
        "We found trials of a task in them, but neither the file names nor the folder names tell "
        "which task it is. Put the name of the task, as the paper calls it, in the file name or in "
        "the name of the folder, for example `stroop_sub-01.csv` or `stroop/sub-01.csv`.",
    ),
    "split by name": (
        "**These files lie in one folder and have the same columns, but their names differ, so we "
        "describe them as separate tasks (each name with its first file).**",
        "If they are one task (for example its blocks, its conditions, or the versions of the "
        "program that ran it), give them one shared name and put what differs behind it: "
        "`nback_block-1_sub-01.csv`, `nback_block-2_sub-01.csv`. If they are different tasks, give "
        "each the name of its task.",
    ),
    "same trials": (
        "**These files hold the same trials as the files of a task above.**",
        "We describe the task once, from the file with the most trials. Say in the file names which "
        "version each is, for example `stroop_raw.csv` and `stroop_after-exclusions.csv`, and keep "
        "the raw and the processed data in folders of their own (`data/raw`, `data/processed`).",
    ),
    "by a column": (
        "**These files hold several tasks or experiments, which only a column tells apart.**",
        "That is fine for reading the data, but nobody can see it from the file name. Name the "
        "tasks or experiments in the file name (`exp1-exp2_stroop.csv`), or store one file for each.",
    ),
}


def _task_check_line(t: Task) -> str:
    """The line of the report about one task: its name, its files, columns and phases."""
    name, source = t.get("name"), t.get("name_source") or "the files"
    from_files = f" (`{name}`, from {source})" if name else ""
    only_paper = " (the task the paper names; the files do not name it)"
    if standard := as_str(t.get("standard_name")):
        title = f"**{standard}**" + (from_files if _standard_name(t) else only_paper)
    elif in_paper := as_str(t.get("name_in_paper")):
        title = f"**{in_paper}**" + (from_files if _named_after_paper_task(t) else only_paper)
    elif name and _task_check_named(t):
        title = f"`{name}` (from {source})"
    else:
        title = "a task that its files do not name"
    line = f"- {title}: `{os.path.basename(t['files'][0])}`"
    if more := len(set(t["files"])) - 1:
        line += f" and {more} more file{'' if more == 1 else 's'}"
    columns = [
        f"{measure} `{column}`"
        for measure, column in (
            ("response time", t.get("response_time_column")),
            ("accuracy", t.get("accuracy_column")),
        )
        if not is_missing(column)
    ]
    if columns:
        line += f"; {', '.join(columns)}"
    if t.get("phases"):
        line += f"; phases: {', '.join(t['phases'])}"
    return line


def _task_check_report(
    tasks: Sequence[Task],
    paper_only: Collection[str] = (),
    max_tasks: int = 15,
    max_findings: int = 10,
) -> dict[str, Any]:
    """The lines of the report about the tasks, with the feedback on file names.

    Port of ``R/task-check.R::.task_check_report()``. *paper_only* are the tasks the paper names that no
    file could be tied to; at most *max_tasks* tasks and *max_findings* findings of a kind are listed.
    No counts of participants or trials: in a report not every file of a task is on disk. Returns
    ``lines``, ``feedback`` (:func:`_task_check_feedback`), ``table`` (:func:`_task_check_table`) and
    ``problems``, the number of findings on naming that the authors can act on ("no name" and "split by
    name").
    """
    feedback = _task_check_feedback(tasks)

    def first(items: list[str], n: int, one: str, several: str) -> list[str]:
        more = len(items) - n
        return [*items[:n], *([f"- and {more} more {one if more == 1 else several}"] * (more > 0))]

    lines: list[str] = []
    if tasks:
        lines.append(
            f"We found {len(tasks)} experimental task{'' if len(tasks) == 1 else 's'} in the "
            "trial-level data files (one row per trial, with a response time or an accuracy column):"
        )
        lines += first([_task_check_line(t) for t in tasks], max_tasks, "task", "tasks")
        for kind, (seen, advice) in _TASK_CHECK_TEXTS.items():
            files = feedback.loc[feedback["kind"] == kind, "files"].tolist()
            if files:
                found = first(
                    [f"- {f}" for f in files], max_findings, "set of files", "sets of files"
                )
                lines += [seen, advice, *found]
    if paper_only:
        one = len(paper_only) == 1
        lines.append(
            f"**{len(paper_only)} task{'' if one else 's'} named in the manuscript "
            f"{'has' if one else 'have'} no matching data.** The trial-level data may not be shared, "
            "may be in a file we could not read, or the files and columns may not carry the name of "
            "the task:"
        )
        lines += [f"- {name}" for name in paper_only]
    return {
        "lines": ["#### Tasks", *lines] if lines else [],
        "feedback": feedback,
        "table": _task_check_table(tasks),
        "problems": int(feedback["kind"].isin(["no name", "split by name"]).sum()),
    }
