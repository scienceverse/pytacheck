"""Helpers of the parity cases in parity/cases/sync_06124_tasks.yaml (R: parity_helpers.R)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from metacheck.datacheck import _task_files, _task_names, _task_roles
from metacheck.datacheck._task_files import (
    _task_columns_screen,
    _task_file_columns,
    _task_file_frames,
)
from metacheck.datacheck._task_grouping import _repo_metadata_tasks
from metacheck.datacheck._task_tables import _task_file_tables
from metacheck.datacheck._task_versions import _task_versions

FIXTURES = Path(__file__).parent / "fixtures"


def files(deposit: str) -> list[str]:
    folder = FIXTURES / deposit
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def tasks(deposit: str, paths: Sequence[str] | None = None, **limits: Any) -> list[dict[str, Any]]:
    """The tasks in the files of a deposit, without their summaries in other tables."""
    paths = files(deposit) if paths is None else paths
    return _repo_metadata_tasks(FIXTURES / deposit, paths, summaries=False, **limits)


def file(path: str, frame: str | None = None) -> dict[str, Any] | None:
    """What a data file holds: the roles of its columns, and of each table its rows and participants
    and the sums of the response times and right answers."""
    at = str(FIXTURES / path)
    df = None if frame is None else (_task_file_frames(at, min_tables=1) or {})[frame]
    found = _task_file_tables(at, df)
    if found is None:
        return None
    return {
        "software": found.software,
        "label_source": found.label_source,
        "phases": found.phases,
        "error": found.roles.error,
        "roles": dict(found.roles),
        "tables": {
            name: {
                "rows": len(t),
                "participants": t[".participant"].nunique(),
                "rt": t[".rt"].sum(),
                "correct": int(t[".correct"].sum()),
            }
            for name, t in found.tables.items()
        },
    }


def columns(path: str) -> dict[str, Any]:
    """The column names of a file, and whether it can hold trials by them."""
    names = _task_file_columns(str(FIXTURES / path))
    return {"columns": names, "trials": _task_columns_screen(names)}


def shared(*groups: Sequence[str]) -> list[str]:
    return [_task_names._task_name_from_files(g) or "none" for g in groups]


def matches(pattern: str, texts: Sequence[str]) -> list[bool]:
    return _task_roles._matches(pattern, [t.lower() for t in texts])


def program(path: str) -> dict[str, Any] | None:
    return _task_files._task_psychopy_program(str(FIXTURES / path))


def session_forms(paths: Sequence[str]) -> list[int | None]:
    return _task_files._task_session_forms(paths)


def roles(names: Mapping[str, str]) -> dict[str, str | None]:
    """The roles of the columns of a made-up table of 6 participants with 20 trials."""
    k = np.arange(120)
    values = {
        "who": k // 20 + 1,
        "code": np.array(list("abcdef"))[k // 20],
        "rt": 400 + (k * 37) % 300,
        "right": (k % 7 != 0).astype(int),
        "wrong": (k % 7 == 0).astype(int),
        "row": k,
        "cond": np.array(["a", "b"])[k % 2],
        "key": np.array(["f", "j"])[k % 3 // 2],
        "turn": k % 6 + 1,
        "rating": k * 5 % 7,
    }
    return dict(_task_roles._task_roles(pd.DataFrame({c: values[v] for c, v in names.items()})))


def versions(
    tables: Sequence[tuple[int, int, int, str]], stems: Sequence[str] | None = None
) -> dict[str, Any]:
    """Which made-up tables are versions of others: each is participants, the first number of its
    response times, how many of the 30 per participant it has, and what is written before the
    participant's code. Positions are given from 1, as in R."""

    def one(n: int, start: int, keep: int, code: str) -> pd.DataFrame:
        who, k = np.repeat(np.arange(1, n + 1), 30), np.tile(np.arange(1, 31), n)
        d = pd.DataFrame(
            {
                ".participant": pd.Series([f"{code}{w}" for w in who], dtype="string"),
                ".rt": 300 + (start + who * 7919 + k * 104729) % 60013 / 100,
                ".correct": pd.Series(k % 4 != 0, dtype="boolean"),
            }
        )
        return d[k <= keep]

    got = _task_versions([one(*t) for t in tables], stems)
    return {"of": [i + 1 for i in got.of], "also": [[i + 1 for i in a] for a in got.also]}
