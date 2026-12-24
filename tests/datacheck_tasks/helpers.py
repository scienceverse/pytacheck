"""Made-up trials for the tests of the tasks in a repository."""

from __future__ import annotations

import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from metacheck.datacheck._task_grouping import _repo_metadata_tasks


def files_of(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def tasks_in(
    folder: Path, paths: Sequence[str] | None = None, **limits: Any
) -> list[dict[str, Any]]:
    """The tasks in a folder, without their summaries in other tables."""
    paths = files_of(folder) if paths is None else paths
    return _repo_metadata_tasks(folder, paths, summaries=False, **limits)


def save(df: pd.DataFrame, path: Path, **options: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, **options)


def one_file(who: Any, n: int = 40, rng: np.random.Generator | None = None) -> pd.DataFrame:
    """The trials of one participant: three of four are right, half of them in each condition."""
    rng = rng or np.random.default_rng(zlib.crc32(str(who).encode()))
    return pd.DataFrame(
        {
            "participant": who,
            "rt": rng.integers(300, 900, n),
            "correct": np.tile([1, 1, 1, 0], n // 4),
            "condition": np.tile(["a", "b"], n // 2),
        }
    )


def stroop_session(rng: np.random.Generator, seconds: bool = False) -> pd.DataFrame:
    """A jsPsych session of a participant with a speed and a Stroop effect of their own: a page of
    instructions, 4 practice trials and 40 test trials, half congruent, 4 of the 44 wrong."""
    speed, effect = 500 + 60 * rng.normal(), 80 + 40 * rng.normal()
    condition = np.tile(["congruent", "incongruent"], 22)
    rt = speed + np.where(condition == "incongruent", effect, 0) + rng.normal(0, 15, 44)
    trials = pd.DataFrame(
        {
            "trial_type": "html-keyboard-response",
            "trial_index": np.arange(2, 46),
            "time_elapsed": np.cumsum(rt) + 3000,
            "rt": rt / 1000 if seconds else rt,
            "stimulus": [f"<p>WORD{k % 4}</p>" for k in range(44)],
            "response": np.repeat(["f", "j"], 22),
            "correct": rng.permutation(["true"] * 40 + ["false"] * 4),
            "congruency": condition,
            "phase": np.repeat(["practice", "test"], [4, 40]),
        }
    )
    intro = {"trial_type": "instructions", "trial_index": 1, "time_elapsed": 3000, "rt": 2800}
    return pd.concat([pd.DataFrame([intro]), trials], ignore_index=True)


def stroop_files(
    folder: Path, n: int = 20, seed: int = 3, seconds: bool = False
) -> list[pd.DataFrame]:
    """A file per participant ("stroop_001.csv"), and their tables."""
    rng = np.random.default_rng(seed)
    sessions = [stroop_session(rng, seconds) for _ in range(n)]
    for p, session in enumerate(sessions, 1):
        save(session, folder / f"stroop_{p:03d}.csv")
    return sessions


def stroop_table(n: int = 20, seed: int = 3) -> pd.DataFrame:
    """The same as one table with a participant column."""
    rng = np.random.default_rng(seed)
    tables = [stroop_session(rng).assign(participant=f"p{p:02d}") for p in range(1, n + 1)]
    return pd.concat(tables, ignore_index=True)


def standard(who: Any, rt: Any, correct: Any = None) -> pd.DataFrame:
    """A task table with the standard columns that tell versions apart."""
    return pd.DataFrame(
        {
            ".participant": pd.Series(who).astype(str).astype("string"),
            ".rt": pd.Series(rt, index=range(len(who)), dtype="float64"),
            ".correct": pd.Series(correct, index=range(len(who)), dtype="boolean"),
        }
    )
