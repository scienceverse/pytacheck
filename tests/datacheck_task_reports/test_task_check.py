"""The tasks in the report (port of metacheck's test-task-check.R, and faults of it that are fixed).

The parts of test-task-check.R that run scale_check and codebook_check belong to their tests.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.datacheck._task_files import _task_at
from metacheck.datacheck.task_check import (
    _task_check_feedback,
    _task_check_find,
    _task_check_named,
    _task_check_report,
    _task_check_table,
    _task_check_tables,
)


def task(**fields: Any) -> dict[str, Any]:
    return {
        "files": ["data/sub-01.csv"],
        "response_time_column": "rt",
        "accuracy_column": "correct",
        "repo_url": "r",
        **fields,
    }


def findings(*tasks: dict[str, Any]) -> list[tuple[Any, ...]]:
    return list(_task_check_feedback(tasks).itertuples(index=False, name=None))


NAMES = "the names of the files"


@pytest.mark.parametrize(
    ("fields", "named"),
    [
        # a name that is only "data", a name of its own, a name of the dictionary
        ({"name": "data", "name_source": NAMES}, False),
        ({}, False),
        ({"name": "episodic_choice"}, True),
        (
            {
                "name": "exp1",
                "standard_name": "Stroop task",
                "standard_name_confidence": "medium",
            },
            True,
        ),
        ({"standard_name": "Stroop task", "standard_name_confidence": "low"}, False),
        # named as the feedback asks: after the task as the paper calls it, in the folder
        ({"files": ["metabites/s1.csv"], "name_in_paper": "metabites task"}, True),
        ({"files": ["data/s1.csv"], "name_in_paper": "metabites task"}, False),
    ],
)
def test_whether_the_files_name_their_task(fields: dict[str, Any], named: bool) -> None:
    t = task(**fields)
    assert _task_check_named(t) is named
    assert _task_check_table([t])["named"].tolist() == [named]
    assert ("no name" in _task_check_feedback([t])["kind"].tolist()) is not named


def test_two_names_in_one_folder_may_be_one_task() -> None:
    assert findings() == []
    two = [
        task(name="nback-L1", files=["raw/03/03_nback-L1.csv"]),
        task(name="nback-R1", files=["raw/03/03_nback-R1.csv"]),
    ]
    split = ("split by name", 1, "`nback-L1` (03_nback-L1.csv); `nback-R1` (03_nback-R1.csv)")
    assert findings(*two) == [split]
    # also when a column of the files gives the names; not when each has a standard name of its own
    by_program = [
        t
        | {
            "name_source": "the column expName",
            "standard_name": "n-back task",
            "standard_name_confidence": "high",
        }
        for t in two
    ]
    assert findings(*by_program) == [split]
    by_program[1]["standard_name"] = "Stroop task"
    assert findings(*by_program) == []
    # the same name in two folders is the task run again
    assert (
        findings(task(name="pgng", files=["s1/pgng.csv"]), task(name="pgng", files=["s2/pgng.csv"]))
        == []
    )


def test_a_task_without_a_name_is_called_after_its_file_not_after_the_paper() -> None:
    """In R ``t$name`` is ``t$name_in_paper`` for a task without a name."""
    paper = {"name_in_paper": "Stroop task", "standard_name_confidence": "low"}
    two = [task(files=[f"raw/{n}.csv"], **paper) for n in ("aaa", "bbb")]
    assert ("split by name", 1, "`aaa` (aaa.csv); `bbb` (bbb.csv)") in findings(*two)
    assert _task_check_table(two[:1])["name"].isna().all()


def test_versions_and_tasks_that_a_column_tells_apart() -> None:
    versions = task(name="stroop", versions=["processed/a.csv", "processed/b.csv"])
    assert findings(versions) == [("same trials", 1, "a.csv; b.csv")]
    by_column = [
        task(name=n, name_source="the column task", files=["all.csv"])
        for n in ("flanker", "stroop")
    ]
    assert findings(*by_column) == [("by a column", 1, "all.csv")]
    # files with the same path in two repositories are two files
    by_column[1]["repo_url"] = "r2"
    assert findings(*by_column) == []


TASKS = [
    {
        "name": "stroop",
        "name_source": NAMES,
        "standard_name": "Stroop task",
        "standard_name_confidence": "high",
        "files": ["stroop/sub-01.csv", "stroop/sub-02.csv"],
        "response_time_column": "rt",
        "accuracy_column": "correct",
        "phases": ["practice", "test"],
        "repo_url": "r",
    },
    {"files": ["data/trials.csv"], "response_time_column": "rt", "repo_url": "r"},
]


def test_the_report_lists_the_tasks_and_the_findings_each_kind_with_its_advice() -> None:
    got = _task_check_report(TASKS, ["n-back task"])
    text = "\n".join(got["lines"])
    assert got["lines"][0] == "#### Tasks"
    assert "We found 2 experimental tasks" in text
    first = "**Stroop task** (`stroop`, from the names of the files): `sub-01.csv` and 1 more file"
    assert first in text
    assert "phases: practice, test" in text
    assert "do not say which task they hold" in text
    assert "1 task named in the manuscript has no matching data" in text
    assert "- a task that its files do not name: `trials.csv`" in text
    assert got["problems"] == 1
    assert got["table"]["named"].tolist() == [True, False]
    assert _task_check_report([])["lines"] == []


def test_long_lists_are_cut() -> None:
    def lines(n: int) -> list[str]:
        return _task_check_report([TASKS[1]] * n)["lines"]

    assert "- and 5 more tasks" in lines(20)
    assert "- and 10 more sets of files" in lines(20)
    assert "- and 1 more task" in lines(16)
    assert "- and 1 more set of files" in lines(11)


def test_a_task_named_after_the_paper_is_reported_so() -> None:
    named = task(name="mbrt", name_source=NAMES, name_in_paper="mental body rotation task")
    line = _task_check_report([named])["lines"][2]
    assert line.startswith("- **mental body rotation task** (`mbrt`, from the names of the files)")
    named = task(name="exp1", name_source=NAMES, name_in_paper="mental body rotation task")
    line = _task_check_report([named])["lines"][2]
    assert "(the task the paper names; the files do not name it)" in line


def test_the_tables_of_the_files_of_trials() -> None:
    structure = pd.DataFrame(
        {
            "repo_url": "r",
            "file_path": [
                "stroop/sub-01.csv",
                "stroop/sub-02.csv",
                "survey.xlsx",
                "data/trials.csv",
            ],
            "source_file": ["stroop/sub-01.csv", "stroop/sub-02.csv", "survey.xlsx", "trials.csv"],
        }
    )
    keys = ["stroop/sub-01.csv", "survey.xlsx [items]", "trials.csv [a]", "trials.csv [b]"]
    assert _task_check_tables(TASKS, structure, keys) == [keys[0], *keys[2:]]
    assert _task_check_tables([], structure, keys) == []


def trials(path: Path, who: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        f"{who},{300 + (k * 97 + who * 31) % 600},{int(k % 4 < 3)},{'ab'[k % 2]}" for k in range(40)
    ]
    path.write_text("\n".join(["participant,rt,correct,condition", *rows, ""]))


def test_the_files_of_a_report_are_read_from_where_they_are_on_disk(tmp_path: Path) -> None:
    trials(tmp_path / "elsewhere" / "a.csv", 1)
    trials(tmp_path / "other" / "b.csv", 2)
    structure = pd.DataFrame(
        {
            "repo_url": "r",
            "paper_id": "p",
            "file_path": [f"flanker/sub-0{k}.csv" for k in (1, 2, 3)],
            "file_location": [
                str(tmp_path / "elsewhere" / "a.csv"),
                str(tmp_path / "other" / "b.csv"),
                None,
            ],
        }
    )
    found = _task_check_find(structure)
    assert len(found) == 1
    assert found[0]["files"] == ["flanker/sub-01.csv", "flanker/sub-02.csv"]
    assert found[0]["standard_name"] == "Eriksen flanker task"
    assert (found[0]["repo_url"], found[0]["paper_id"]) == ("r", "p")
    assert found.sampled
    # a file listed twice is read where it is on disk
    twice = pd.concat([structure.assign(file_location=None), structure], ignore_index=True)
    assert _task_check_find(twice)[0]["files"] == found[0]["files"]
    # nothing on disk
    assert _task_check_find(None) == []
    nothing = _task_check_find(structure.assign(file_location=None))
    assert nothing == []
    assert not nothing.sampled
    assert [Path(p) for p in _task_at("root", ["a/b.csv"])] == [Path("root/a/b.csv")]


def test_a_paper_names_the_tasks(tmp_path: Path) -> None:
    trials(tmp_path / "s1.csv", 1)
    structure = pd.DataFrame(
        {
            "repo_url": "r",
            "paper_id": "p",
            "file_path": ["data/s1.csv"],
            "file_location": [str(tmp_path / "s1.csv")],
        }
    )
    found = _task_check_find(structure, pc.test_paper(["They did the Stroop task."] * 3))
    assert found[0]["name_in_paper"] == "Stroop task"
    assert found[0]["standard_name_confidence"] == "low"
    # (a list of papers is not one paper)
    assert _task_check_find(structure, [1])[0].get("name_in_paper") is None
