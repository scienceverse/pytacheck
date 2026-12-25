"""The experimental tasks in the RO-Crate: the parts on it of test-task-stats.R, test-task-paper.R,
test-task-summaries.R and test-task-grouping.R (metacheck 0.6.1.24)."""

from __future__ import annotations

import inspect
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from metacheck.datacheck._task_grouping import _repo_metadata_tasks
from metacheck.datacheck._task_names import _task_standard_names
from metacheck.datacheck.tasks import tasks as task_dictionary
from metacheck.fair.repo_file_metadata import repo_file_metadata
from metacheck.fair.rocrate_parts import _rocrate_part, _rocrate_parts_read
from metacheck.fair.rocrate_tasks import _rocrate_paper_tasks, _rocrate_tasks
from metacheck.papers.io import demopaper
from metacheck.papers.io import test_paper as _test_paper
from tests.rocrate.parity_helpers import rc_fixture_dir

STROOP = ["Participants did a Stroop task.", "The Stroop task had 40 trials."]


@pytest.fixture(autouse=True)
def _no_llm() -> Iterator[None]:
    from metacheck.llm.core import llm_use

    old = llm_use()
    llm_use(False)
    yield
    llm_use(old)


def _graph(path: str) -> list[dict[str, Any]]:
    graph: list[dict[str, Any]] = json.loads(Path(path).read_bytes())["@graph"]
    return graph


def _tasks(path: str) -> list[dict[str, Any]]:
    return [e for e in _graph(path) if e["@type"] == "metacheck:Task"]


def _entity(path: str, entity_id: str) -> dict[str, Any]:
    return next(e for e in _graph(path) if e["@id"] == entity_id)


def test_writes_the_tasks_into_the_crate(tmp_path: Path) -> None:
    folder = rc_fixture_dir("datacheck_tasks/jspsych")
    path = repo_file_metadata(folder, tmp_path, tasks=True, quiet=True)
    (task,) = _tasks(path)
    assert task["@id"] == "#task-1"
    assert task["metacheck:numberOfParticipants"] == 12
    assert len(task["metacheck:sourceFiles"]) == 12
    assert task["metacheck:responseTime"]["unit"] == "ms"
    assert _entity(path, "stroop_001.csv")["metacheck:tasks"] == [{"@id": "#task-1"}]
    assert "metacheck:tasks" not in _entity(path, "demographics.csv")
    # without a paper, no list of the tasks it names
    assert "metacheck:tasksNamedInPaper" not in _entity(path, "./")

    # without `tasks`, no task is written
    path = repo_file_metadata(folder, tmp_path, paper=_test_paper(STROOP), quiet=True)
    assert _tasks(path) == []
    assert "metacheck:tasksNamedInPaper" not in _entity(path, "./")


def test_adds_the_tasks_to_a_description_from_its_parts(tmp_path: Path) -> None:
    folder, parts = rc_fixture_dir("datacheck_tasks/jspsych"), tmp_path / "parts"
    # the paper is given to the first call only, which stores it in the parts
    repo_file_metadata(folder, tmp_path, parts=parts, paper=demopaper("stroop_effect"), quiet=True)
    before = _rocrate_parts_read(parts)
    assert before is not None and _rocrate_part(before, "tasks") is None

    path = repo_file_metadata(folder, tmp_path, parts=parts, checks=False, tasks=True, quiet=True)
    (task,) = _tasks(path)
    assert task["metacheck:numberOfParticipants"] == 12
    assert _entity(path, "stroop_001.csv")["metacheck:tasks"] == [{"@id": "#task-1"}]
    # named from the paper the parts hold, as no paper was given now
    assert task["metacheck:standardName"] == "Stroop task"
    assert task["metacheck:nameConfidence"] == "high"
    # the parts now hold the tasks; what the checks found is as it was
    after = _rocrate_parts_read(parts)
    assert after is not None and len(_rocrate_part(after, "tasks")) == 1
    for name in ("repo_check", "data_check", "codebook_check", "files"):
        assert after["parts"][name]["made"] == before["parts"][name]["made"]

    # a later description from the parts keeps the tasks
    again = repo_file_metadata(output_dir=tmp_path, parts=parts, checks=False, quiet=True)
    assert _tasks(again) == [task]

    # the tasks need the files
    with pytest.raises(ValueError, match="needs `repo_dir`"):
        repo_file_metadata(output_dir=tmp_path, parts=parts, checks=False, tasks=True, quiet=True)
    # a run of the checks without `tasks` takes them out
    repo_file_metadata(folder, tmp_path, parts=parts, quiet=True)
    assert _rocrate_part(_rocrate_parts_read(parts), "tasks") is None


@pytest.mark.parametrize("fixture", ["rocrate/unnamed_task", "rocrate/experiment"])
def test_the_tasks_are_named_from_the_paper_given_last(fixture: str, tmp_path: Path) -> None:
    """A description that is written again with another paper is the one a full run with that paper
    gives, also when the first run had no paper or one that names another task."""
    folder, parts = rc_fixture_dir(fixture), tmp_path / "parts"
    flanker = _test_paper(
        ["An Eriksen flanker task was used.", "The Eriksen flanker task was short."]
    )
    stroop = _test_paper(STROOP)
    fresh = {
        name: _tasks(repo_file_metadata(folder, tmp_path, paper=p, tasks=True, quiet=True))
        for name, p in {"stroop": stroop, "flanker": flanker, "none": None}.items()
    }
    assert fresh["flanker"] != fresh["none"]
    repo_file_metadata(folder, tmp_path, parts=parts, tasks=True, quiet=True)
    for name, p in {"stroop": stroop, "flanker": flanker}.items():
        path = repo_file_metadata(
            output_dir=tmp_path, paper=p, parts=parts, checks=False, quiet=True
        )
        assert _tasks(path) == fresh[name]


def test_the_tasks_a_paper_names() -> None:
    names = task_dictionary()["name"].tolist()
    found = pd.DataFrame(
        {
            "name": ["Stroop task", "metabites task", "odd task"],
            "n": [3, 2, 1],
            "listed": [True, False, False],
            "i": pd.array([names.index("Stroop task") + 1, pd.NA, pd.NA], dtype="Int64"),
        }
    )
    listed = _rocrate_paper_tasks(found)
    assert listed is not None
    assert [t["name"] for t in listed] == ["Stroop task", "metabites task"]
    assert listed[0]["metacheck:inTaskList"] is True
    assert "cognitiveatlas" in listed[0]["sameAs"]
    assert listed[1]["metacheck:sentences"] == 2
    assert "sameAs" not in listed[1]
    assert len(_rocrate_paper_tasks(found, max=1) or []) == 1
    assert _rocrate_paper_tasks(None) is None
    assert _rocrate_paper_tasks(found.iloc[2:]) is None


def test_the_tasks_a_paper_names_are_in_the_crate(tmp_path: Path) -> None:
    folder = rc_fixture_dir("rocrate/unnamed_task")
    path = repo_file_metadata(folder, tmp_path, paper=_test_paper(STROOP), tasks=True, quiet=True)
    assert _entity(path, "./")["metacheck:tasksNamedInPaper"][0]["name"] == "Stroop task"
    assert _tasks(path)[0]["metacheck:standardName"] == "Stroop task"


def test_a_task_the_files_do_not_name_gets_the_name_in_the_paper() -> None:
    unnamed = [{"name": "data", "files": ["data/s1.csv"]}]
    paper = _test_paper([*STROOP, "Response times in the Stroop task were analysed."])
    entities, _ = _rocrate_tasks(_task_standard_names(unnamed, paper), ["data/s1.csv"])
    assert entities[0]["metacheck:nameInPaper"] == "Stroop task"
    assert entities[0]["metacheck:nameConfidence"] == "low"


def test_the_standard_name_has_the_page_of_the_task() -> None:
    records = [{"name": n, "files": [f"d/{n}.csv"]} for n in ("DFStroop", "dotprobe", "xyz")]
    entities, _ = _rocrate_tasks(_task_standard_names(records), [])
    assert entities[0]["metacheck:standardName"] == "Stroop task"
    assert "cognitiveatlas" in entities[0]["sameAs"]
    # not in the Cognitive Atlas: no address
    assert entities[1]["metacheck:standardName"] == "dot-probe task"
    assert "sameAs" not in entities[1]
    assert "metacheck:standardName" not in entities[2]


def test_the_crate_says_how_many_files_were_read() -> None:
    folder = rc_fixture_dir("datacheck_tasks/jspsych")
    files = [f"stroop_{i:03d}.csv" for i in range(1, 13)]
    # no more tables are kept once the task has `max_rows` rows of trials
    found = _repo_metadata_tasks(folder, files, summaries=False, max_rows=100)
    entities, tasks_of = _rocrate_tasks(found, files)
    assert entities[0]["metacheck:numberOfFiles"] == 12
    assert entities[0]["metacheck:numberOfFilesRead"] == found[0]["files_read"] < 12
    assert set(tasks_of) == set(files)
    entities, _ = _rocrate_tasks(_repo_metadata_tasks(folder, files, summaries=False), files)
    assert "metacheck:numberOfFilesRead" not in entities[0]


def test_the_program_is_linked_when_the_crate_has_it() -> None:
    folder = rc_fixture_dir("datacheck_tasks/psychopy")
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    found = _repo_metadata_tasks(folder, files, summaries=False)
    entities, _ = _rocrate_tasks(found, files)
    assert entities[0]["metacheck:program"] == {"@id": "gaze.psyexp"}
    entities, _ = _rocrate_tasks(found, found[0]["files"])
    assert "metacheck:program" not in entities[0]


def test_the_versions_the_phases_and_the_summary_columns(tmp_path: Path) -> None:
    record = {
        "name": "memory",
        "files": ["raw/trials.csv"],
        "versions": ["processed/clean one.csv", "gone.csv"],
        "phases": ["learning", "test"],
        "participants": 8,
    }
    (entity,), _ = _rocrate_tasks([record], ["raw/trials.csv", "processed/clean%20one.csv"])
    assert entity["metacheck:versionFiles"] == [{"@id": "processed/clean%20one.csv"}]
    assert entity["metacheck:phases"] == ["learning", "test"]

    path = repo_file_metadata(
        rc_fixture_dir("rocrate/experiment"), tmp_path, tasks=True, quiet=True
    )
    (task,) = _tasks(path)
    assert task["metacheck:versionFiles"] == [{"@id": "data/flanker_clean.csv"}]
    columns = {c["name"]: c for c in task["metacheck:summaryColumns"]}
    assert list(columns) == ["rt_congruent", "rt_incongruent"]
    c = columns["rt_congruent"]
    assert c["metacheck:sourceFile"] == {"@id": "results/participant%20means.csv"}
    assert c["metacheck:participantVariable"] == "participant"
    assert c["metacheck:measure"] == "response time"
    assert c["metacheck:condition"] == "congruency == 'congruent'"
    assert c["metacheck:trialExclusion"] == "response times 200 to 1500 ms"
    assert c["metacheck:exclusionInCode"] == ["analysis.R:2"]
    assert c["metacheck:agreement"] == 1
    assert c["metacheck:numberOfParticipants"] == 10


def test_codebook_check_does_not_look_for_the_tasks_as_well(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """repo_file_metadata() finds the tasks itself."""
    import metacheck.modules.codebook_check as codebook
    import metacheck.report.report as report
    from metacheck.fair.repo_file_metadata import _repo_metadata_run_checks

    if "extract_tasks" not in inspect.signature(codebook.codebook_check).parameters:
        pytest.skip("codebook_check does not look for tasks yet")
    given: dict[str, Any] = {}
    monkeypatch.setattr(report, "report_module_run", lambda *_, args: given.update(args))
    _repo_metadata_run_checks("x", scales=True)
    assert given["codebook_check"]["extract_tasks"] is False
