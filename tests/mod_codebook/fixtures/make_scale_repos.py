"""Write the small deposits of ``repos_scales/`` (scales and tasks in one run, similar files on disk).

Run from the repository root: ``python tests/mod_codebook/fixtures/make_scale_repos.py``. The numbers
are made up; the same ones come out every time.
"""

from __future__ import annotations

import csv
import random
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent / "repos_scales"
CONDITIONS = ("congruent", "incongruent")
Column = Callable[[random.Random], Any]


def table(path: str, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    out = ROOT / path
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def trials(path: str, seed: int, n: int = 40, **extra: Column) -> None:
    """A file of trials of participant *seed*, with further columns *extra*."""
    r = random.Random(seed)
    rows = []
    for i in range(1, n + 1):
        rt = r.randint(350, 900) + (50 if i % 2 else 0)
        correct = 1 if r.random() < 0.9 else 0
        more = [f(r) for f in extra.values()]
        rows.append([seed, i, CONDITIONS[i % 2], rt, correct, *more])
    table(path, ["participant", "trial", "condition", "rt", "correct", *extra], rows)


def ratings(path: str, seed: int, *scales: str, n: int = 60, k: int = 7) -> None:
    """A survey of *n* people with *k* items of each of *scales*, on 5 points."""
    r = random.Random(seed)
    rows = []
    for person in range(1, n + 1):
        row = [person]
        for _ in scales:
            trait = r.gauss(0, 1)
            row += [max(1, min(5, round(3 + trait + r.gauss(0, 0.7)))) for _ in range(k)]
        rows.append(row)
    table(path, ["id", *(f"{s}{i}" for s in scales for i in range(1, k + 1))], rows)


def points(low: int, high: int) -> Column:
    return lambda r: r.randint(low, high)


def main() -> None:
    # neither a scale nor a task
    r = random.Random(5)
    body = [[i, round(r.gauss(170, 10)), r.randint(18, 70)] for i in range(1, 31)]
    table("none/data/body.csv", ["id", "height", "age"], body)
    # averages per condition: only the names of the columns tell the task, in three files
    head = ["id", *(f"stroop_{m}_{c}" for m in ("rt", "acc") for c in CONDITIONS)]
    for k in range(1, 4):
        r = random.Random(k)
        rows = []
        for i in range(1, 31):
            rt = [r.randint(400, 700), r.randint(450, 800)]
            rows.append([i, *rt, round(r.random(), 2), round(r.random(), 2)])
        table(f"means/data/exp{k}_means.csv", head, rows)
    # one file per participant, named after the task; the same without a name in one file
    for k in range(1, 7):
        trials(f"stroop/data/stroop_sub-{k:02d}.csv", k)
    trials("unnamed/data/all.csv", 1, n=60)
    # five ratings after each trial
    happy = {f"happy_{j}": points(1, 5) for j in range(1, 6)}
    for k in range(1, 4):
        trials(f"esm/data/esm_sub-{k:02d}.csv", k, **happy)
    # a survey beside a task; the same with a survey and files of trials that nothing names
    ratings("both/data/survey.csv", 11, "dass_")
    for k in range(1, 5):
        trials(f"both/data/flanker/flanker_{k:02d}.csv", k)
    ratings("poor/data/answers.csv", 6, "xq_")
    trials("poor/data/log.csv", 3, n=50)
    # files of one folder that only their names keep apart
    for k in range(1, 4):
        trials(f"split/data/taskA_s{k}.csv", k)
        trials(f"split/data/taskB_s{k}.csv", 10 + k)
    # raw and cleaned files with the same trials
    for k in range(1, 5):
        for folder in ("raw", "clean"):
            trials(f"versions/{folder}/simon_{k:02d}.csv", k, n=60)
    # two studies with a task each, one with two scales
    tired = {"tired_1": points(1, 7), "tired_2": points(1, 7)}
    for k in range(1, 4):
        trials(f"studies/study1/antisaccade_{k:02d}.csv", k, **tired)
        trials(f"studies/study2/gonogo_{k:02d}.csv", 20 + k)
    ratings("studies/study1/questionnaire.csv", 8, "PSS_", "STAI_")
    # twelve participants with a folder each and two kinds of file
    for k in range(1, 13):
        trials(f"many/p{k:02d}/simon.csv", k, n=20)
        r = random.Random(100 + k)
        rows = [[k, i, r.randint(1, 5)] for i in range(1, 9)]
        table(f"many/p{k:02d}/ratings.csv", ["id", "item", "answer"], rows)
    # twelve files of trials, of which one is much larger and one has a column more
    for k in range(1, 13):
        more: dict[str, Column] = {"note": lambda _: "x"} if k == 7 else {}
        trials(f"mixed/data/nback_{k:02d}.csv", k, n=200 if k == 3 else 20, **more)
    # twelve waves of one survey in one folder
    for k in range(1, 13):
        ratings(f"waves/data/wave_{k:02d}.csv", k, "swls_", n=30, k=5)
    # the files of installed software beside the data
    ratings("software/data/survey.csv", 3, "dass_")
    table("software/node_modules/seedrandom/test/data.csv", ["a", "b"], [[1, 2], [3, 4]])
    table("software/web/node_modules/x/values.csv", ["q1", "q2"], [[1, 2], [3, 4]])


if __name__ == "__main__":
    sys.exit(main())
